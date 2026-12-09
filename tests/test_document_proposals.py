import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import jsonschema
import pytest

from canary import api_contract, dashboard, discussion_draft, document_proposals, mcp_server, runs
from test_author_documents import PROTOCOL
from test_compact_bundle import prepared

PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}


@pytest.fixture
def proposing(tmp_path, monkeypatch):
    registry, root = tmp_path / 'registry.json', tmp_path / 'service'
    root.mkdir()
    supervisor = SimpleNamespace(registry=registry, root=root, export_cache=None, proposals=discussion_draft.Drafts(
        root, None, 'document-proposals', document_proposals.propose, document_proposals.PROMPT_REFERENCE,
        document_proposals.FIELDS))
    sessions, replies = [], []

    def session(workspace, role, model, effort, prompt, shape, **kwargs):
        sessions.append({'material': json.loads((Path(workspace) / 'proposal-input.json').read_text()), 'prompt': prompt})
        reply = replies.pop(0)
        return reply() if callable(reply) else reply, {'model': model, 'reasoning_effort': effort, 'started_at': 't0', 'ended_at': 't1'}
    monkeypatch.setattr(document_proposals.engine, 'scientific_session', session)

    def dispatch(request):
        handler = object.__new__(dashboard.Handler)
        handler.supervisor = supervisor
        handler.server = SimpleNamespace(server_port=8789)
        handler.path = request.url.raw_path.decode()
        handler.headers = request.headers
        handler.rfile = io.BytesIO(request.content)
        handler._send = Mock()
        getattr(handler, 'do_' + request.method)()
        status, data = handler._send.call_args.args[:2]
        return httpx.Response(status, json=data)

    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    key = runs.adopt_bundle(workspace, path=registry)['key']
    with httpx.Client(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)) as client:
        document = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'protocol.md',
                                                                    'text': PROTOCOL}).json()
        yield client, key, document, replies, sessions


def finish(client, key, document, started):
    route = f"/api/runs/{key}/documents/{document['id']}/proposals/{started['id']}"
    for _ in range(200):
        receipt = client.get(route).json()
        if receipt['status'] != 'pending':
            return receipt
        __import__('time').sleep(0.01)
    raise AssertionError('The proposals did not finish')


def elements(client, key):
    report = client.get(f'/api/runs/{key}/prisma/checklist').json()
    return {f"{i['id']}:{n}": e for i in report['items'] for n, e in enumerate(i['elements'], 1)}


def test_proposals_cite_their_passages_and_count_only_once_a_person_accepts_them(proposing):
    client, key, document, replies, sessions = proposing
    searches, translation = f"{document['id']}-p0003", f"{document['id']}-p0005"
    replies.append({'answers': [
        {'element': '7:2', 'judgement': 'partial', 'text': 'No language or date limits were applied.', 'passages': [searches]},
        {'element': '8:3', 'judgement': 'reported', 'text': 'Translated with DeepL and checked by a native speaker.',
         'passages': [translation]}]})
    started = client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={})
    assert started.status_code == 202
    receipt = finish(client, key, document, started.json())
    jsonschema.validate(receipt, {'$ref': '#/components/schemas/DocumentProposals', 'components': {'schemas': api_contract.schemas()}})
    assert receipt['status'] == 'complete' and len(receipt['entries']) == 2 and receipt['document'] == document['id']
    offered = sessions[0]['material']
    assert {'7:2', '8:3'} <= {e['id'] for e in offered['elements']} and offered['document']['passages'][2]['id'] == searches
    history = client.get(f'/api/runs/{key}/review-decisions').json()
    proposed = {e['decision']['subject_id']: e for e in history['entries'] if e['id'] in receipt['entries']}
    assert proposed['prisma:7:2']['decision']['evidence'] == [searches]
    assert proposed['prisma:7:2']['decision']['proposed_by']['prompt_reference'] == document_proposals.PROMPT_REFERENCE
    assert 'Propose answers' not in json.dumps(receipt)
    before = elements(client, key)
    assert not any(p['supplier'] == 'author' for p in before['7:2']['passages'] + before['8:3']['passages'])
    questions = client.get(f'/api/runs/{key}/prisma/questions').json()
    shown = {q['element']: q for g in questions['groups'] for q in g['elements']}
    assert [a['label'] for a in shown['7:2']['answers']][-1] == 'Software proposal'
    accept, reject = proposed['prisma:7:2'], proposed['prisma:8:3']
    last = history['last_entry']
    for request_id, entry, status in (('accept', accept, 'accepted'), ('reject', reject, 'rejected')):
        last = client.post(f'/api/runs/{key}/review-decisions', json={
            'request_id': request_id, 'expected_last_entry': last, 'replaces': entry['id'], 'interface': 'dashboard',
            'decision': dict(entry['decision'], status=status, decided_by=PERSON)}).json()['last_entry']
    after = elements(client, key)
    assert [p['text'] for p in after['7:2']['passages'] if p['supplier'] == 'author'] == ['No language or date limits were applied.']
    assert after['7:2']['passages'][-1]['evidence'][1:] == [searches]
    assert not any(p['supplier'] == 'author' for p in after['8:3']['passages'])
    kept = client.get(f'/api/runs/{key}/review-decisions').json()['entries']
    assert reject['id'] in [e['id'] for e in kept]
    questions = client.get(f'/api/runs/{key}/prisma/questions').json()
    shown = {q['element']: q for g in questions['groups'] for q in g['elements']}
    assert all(a['label'] != 'Software proposal' for a in shown['8:3']['answers'])


def test_a_reply_citing_another_passage_proposes_nothing_and_answered_elements_are_not_offered(proposing):
    client, key, document, replies, sessions = proposing
    replies.append({'answers': [{'element': '7:2', 'judgement': 'reported', 'text': 'x', 'passages': ['elsewhere-p0001']}]})
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    assert receipt['status'] == 'failed' and 'not a passage of the document' in receipt['error'] and receipt['entries'] == []
    replies.append({'answers': [{'element': '7:2', 'judgement': 'reported', 'text': 'No limits.',
                                 'passages': [f"{document['id']}-p0003"]}]})
    finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    replies.append({'answers': []})
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    assert '7:2' not in {e['id'] for e in sessions[-1]['material']['elements']}
    assert receipt['entries'] == [] and receipt['note'] == 'The document answers none of the open elements.'
    assert client.post(f"/api/runs/{key}/documents/protocol-0000000000000000/proposals", json={}).status_code == 404
    assert client.get(f"/api/runs/{key}/documents/protocol-0000000000000000/proposals/{receipt['id']}").status_code == 404
    assert receipt['document'] == document['id']


def test_a_receipt_says_so_when_a_person_answered_everything_the_document_answers_meanwhile(proposing):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0003"

    def answered_meanwhile():
        last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
        client.post(f'/api/runs/{key}/prisma/answers', json={
            'request_id': 'meanwhile', 'expected_last_entry': last, 'by': {'name': 'A. Lee', 'role': 'author'},
            'interface': 'dashboard', 'answers': [{'element': '7:2', 'judgement': 'partial', 'text': 'No limits.',
                                                   'evidence': [passage]}]})
        return {'answers': [{'element': '7:2', 'judgement': 'reported', 'text': 'No limits.', 'passages': [passage]}]}
    replies.append(answered_meanwhile)
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    assert (receipt['status'], receipt['entries']) == ('complete', [])
    assert receipt['note'] == 'Every element the document answers was answered or proposed while this session ran.'


def test_the_cli_and_mcp_propose_answers(proposing, monkeypatch, capsys):
    from canary import cli, command_client
    client, key, document, replies, _ = proposing
    replies.append({'answers': []})
    transport = client._transport
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=transport, **kwargs))
    monkeypatch.setattr(command_client, 'DRAFT_POLL_SECONDS', 0.01)
    assert cli.main(['documents', key, '--propose', document['id']]) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'complete'
    tools = mcp_server.tool_catalog(api_contract.document())
    assert tools['canary_propose_document_answers']['path'] == '/api/runs/{key}/documents/{document_id}/proposals'
    assert tools['canary_document_proposals']['tool'].annotations.readOnlyHint


def test_an_answer_replacing_a_proposal_keeps_its_proposer_and_is_accepted_only_when_unchanged(proposing):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0003"
    replies.append({'answers': [
        {'element': '7:2', 'judgement': 'partial', 'text': 'No limits.', 'passages': [passage]},
        {'element': '7:3', 'judgement': 'reported', 'text': 'A filter.', 'passages': [passage]}]})
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    history = client.get(f'/api/runs/{key}/review-decisions').json()
    first, second = receipt['entries']
    body = client.post(f'/api/runs/{key}/prisma/answers', json={
        'request_id': 'decide', 'expected_last_entry': history['last_entry'], 'by': {'name': 'A. Lee', 'role': 'author'},
        'interface': 'dashboard', 'answers': [
            {'element': '7:2', 'judgement': 'partial', 'text': 'No limits.', 'evidence': [passage], 'replaces': first},
            {'element': '7:3', 'judgement': 'partial', 'text': 'A filter, adapted.', 'evidence': [passage], 'replaces': second}]}).json()
    decided = {e['decision']['subject_id']: e['decision'] for e in client.get(f'/api/runs/{key}/review-decisions').json()['entries']
               if e['id'] in [r['entries'][0] for r in body['results']]}
    assert [(d['status'], d['proposed_by']['prompt_reference'], d['decided_by']['name']) for d in decided.values()] == [
        ('accepted', document_proposals.PROMPT_REFERENCE, 'A. Lee'), ('modified', document_proposals.PROMPT_REFERENCE, 'A. Lee')]


def test_the_dashboard_quotes_each_proposal_s_passage_escaped(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    document = {'id': 'protocol-0123456789abcdef', 'file_name': 'p<1>.md', 'kind': 'protocol', 'passages': 1, 'sha256': 'f' * 64,
                'text': [{'id': 'protocol-0123456789abcdef-p0001', 'page': 2, 'text': 'No <b>limits</b>.'}]}
    proposal = {'label': 'Software proposal', 'text': 'No limits <script>', 'evidence': [document['text'][0]['id']],
                'judgement': 'partial', 'entry': 'e1', 'by': 'Canary (software)'}
    run_dashboard(tmp_path, {}, f'checklistAuthor.documents=[{json.dumps(document)}];const proposal={json.dumps(proposal)};' + r'''
const shown=proposalHtml(proposal,'7:2');
assert.match(shown,/<blockquote class="checklist-quote">No &lt;b&gt;limits&lt;\/b&gt;\.<\/blockquote>/);
assert.match(shown,/p&lt;1&gt;\.md · passage 1 · page 2/);
assert.match(shown,/No limits &lt;script&gt;/);
assert.match(shown,/data-proposal="accept" data-element="7:2" data-entry="e1">/);
const unseen=proposalHtml({...proposal,evidence:['manuscript-0123456789abcdef-p0001']},'7:2');
assert.match(unseen,/data-proposal="accept" data-element="7:2" data-entry="e1" disabled>/);
assert.match(unseen,/role="alert">Cites manuscript-0123456789abcdef-p0001, whose document cannot be read now/);
assert.match(authorDocumentsHtml(checklistAuthor.documents),/data-propose-document="protocol-0123456789abcdef"/);
assert.match(authorDocumentsHtml(checklistAuthor.documents),/<span class="checklist-document-name"><strong>Protocol<\/strong> · p&lt;1&gt;\.md · 1 passage · <code class="checklist-document-hash" title="SHA-256 f{64}">f{12}<\/code><\/span><button/);
checklistAuthor.questions={edition:'e0',shared:[],groups:[{title:'Searches',elements:[]}]};
const q={element:'7:2',title:'Search limits',requirement:'Limits',judgements:['reported','partial'],answers:[proposal]};
assert.equal(elementStep(q).replaces,'e1');
assert.equal(elementStep(q,{replaces:'e9'}).replaces,'e9');
assert.equal(elementStep({...q,answers:[]}).replaces,undefined);
''')


def test_an_interrupted_proposal_session_is_called_a_session(tmp_path):
    drafts = discussion_draft.Drafts(tmp_path, None, 'document-proposals', document_proposals.propose,
                                     document_proposals.PROMPT_REFERENCE, document_proposals.FIELDS)
    folder = tmp_path / 'document-proposals' / ('a' * 32)
    folder.mkdir(parents=True)
    (folder / 'receipt.json').write_text(json.dumps({'key': 'k', 'status': 'pending', 'document': 'protocol-0123456789abcdef'}))
    assert drafts.receipt('k', 'a' * 32)['error'] == 'The service stopped before this session finished.'


def test_a_reply_with_some_bad_answers_proposes_the_good_ones_and_names_every_bad_one(proposing):
    client, key, document, replies, sessions = proposing
    good = {'element': '7:2', 'judgement': 'partial', 'text': 'No limits.', 'passages': [f"{document['id']}-p0003"]}
    bad = [{'element': '99:1', 'judgement': 'reported', 'text': 'x', 'passages': [f"{document['id']}-p0003"]},
           {'element': '8:3', 'judgement': 'reported', 'text': 'Translated.', 'passages': ['elsewhere-p0001']}]
    offered = document_proposals.material(client.get(f"/api/runs/{key}/documents/{document['id']}").json(), ['7:2', '8:3'])
    assert document_proposals.problem({'answers': [good, *bad]}, offered) == (
        'It answers 99:1, which was not offered. Its answer to 8:3 cites elsewhere-p0001, not a passage of the document.')
    replies.append({'answers': [good, *bad]})
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    assert receipt['status'] == 'complete' and len(receipt['entries']) == 1
    assert receipt['left_out'] == ['It answers 99:1, which was not offered.',
                                   'Its answer to 8:3 cites elsewhere-p0001, not a passage of the document.']
    questions = client.get(f'/api/runs/{key}/prisma/questions').json()
    proposal = next(a for g in questions['groups'] for q in g['elements'] if q['element'] == '7:2'
                    for a in q['answers'] if a['label'] == 'Software proposal')
    assert proposal['proposed_by']['kind'] == 'software' and proposal['proposed_by']['prompt_reference'] == document_proposals.PROMPT_REFERENCE


def test_an_answer_taken_meanwhile_is_named_and_an_accepted_proposal_names_its_software(proposing):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0003"

    def answered_meanwhile():
        last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
        client.post(f'/api/runs/{key}/prisma/answers', json={
            'request_id': 'meanwhile-8', 'expected_last_entry': last, 'by': {'name': 'A. Lee', 'role': 'author'},
            'interface': 'dashboard', 'answers': [{'element': '8:3', 'judgement': 'reported', 'text': 'DeepL.',
                                                   'evidence': [passage]}]})
        return {'answers': [{'element': '7:2', 'judgement': 'partial', 'text': 'No limits.', 'passages': [passage]},
                            {'element': '8:3', 'judgement': 'reported', 'text': 'Translated.', 'passages': [passage]}]}
    replies.append(answered_meanwhile)
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    assert len(receipt['entries']) == 1
    assert receipt['left_out'] == ['A person answered 8:3, or it was proposed, while this session ran.']
    history = client.get(f'/api/runs/{key}/review-decisions').json()
    client.post(f'/api/runs/{key}/prisma/answers', json={
        'request_id': 'accept', 'expected_last_entry': history['last_entry'], 'by': {'name': 'A. Lee', 'role': 'author'},
        'interface': 'dashboard', 'answers': [{'element': '7:2', 'judgement': 'partial', 'text': 'No limits.',
                                               'evidence': [passage], 'replaces': receipt['entries'][0]}]})
    shown = elements(client, key)['7:2']['passages'][-1]
    assert shown['by'] == f"A. Lee, author; proposed by Canary ({document_proposals.protocol.AUDIT_MODEL} ({document_proposals.protocol.AUDIT_EFFORT}))"


def test_a_bad_answer_does_not_shadow_a_good_one_and_a_failed_session_keeps_its_usage(proposing):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0003"
    offered = document_proposals.material(client.get(f"/api/runs/{key}/documents/{document['id']}").json(), ['7:2'])
    bad, good = ({'element': '7:2', 'judgement': 'partial', 'text': 'x', 'passages': ['elsewhere-p0001']},
                 {'element': '7:2', 'judgement': 'partial', 'text': 'No limits.', 'passages': [passage]})
    assert document_proposals.sort({'answers': [bad, good]}, offered)[0] == [good]
    replies.append({'answers': [bad]})
    receipt = finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    assert receipt['status'] == 'failed' and receipt['session'] == {'started_at': 't0', 'ended_at': 't1',
                                                                    'model': receipt['model'], 'reasoning_effort': receipt['reasoning_effort']}


def test_an_element_the_author_answers_directly_no_longer_offers_its_proposal(proposing):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0003"
    replies.append({'answers': [{'element': '7:2', 'judgement': 'partial', 'text': 'Proposed.', 'passages': [passage]}]})
    finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
    client.post(f'/api/runs/{key}/prisma/answers', json={
        'request_id': 'own', 'expected_last_entry': last, 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'dashboard',
        'answers': [{'element': '7:2', 'judgement': 'reported', 'text': 'My own answer.', 'evidence': [passage]}]})
    questions = client.get(f'/api/runs/{key}/prisma/questions').json()
    labels = next([a['label'] for a in q['answers']] for g in questions['groups'] for q in g['elements'] if q['element'] == '7:2')
    assert labels == ['Author']
    entries = client.get(f'/api/runs/{key}/review-decisions').json()['entries']
    proposal = next(e for e in entries if e['decision']['status'] == 'proposed')
    answer = next(e for e in entries if e['decision']['reason'] == 'My own answer.')
    assert answer['replaces'] == proposal['id']
    assert (answer['decision']['status'], answer['decision']['proposed_by']['kind']) == ('modified', 'software')


def test_a_shared_answer_replaces_the_open_proposals_of_its_elements(proposing):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0005"
    replies.append({'answers': [{'element': '8:3', 'judgement': 'reported', 'text': 'DeepL.', 'passages': [passage]}]})
    finish(client, key, document, client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={}).json())
    history = client.get(f'/api/runs/{key}/review-decisions').json()
    proposal = next(e['id'] for e in history['entries'] if e['decision']['status'] == 'proposed')
    saved = client.post(f'/api/runs/{key}/prisma/answers', json={
        'request_id': 'shared', 'expected_last_entry': history['last_entry'], 'by': {'name': 'A. Lee', 'role': 'author'},
        'interface': 'dashboard', 'answers': [{'question': 'translation', 'judgement': 'reported', 'text': 'DeepL, then checked.'}]}).json()
    assert saved['results'][0]['status'] == 'saved', saved
    entries = {e['id']: e for e in client.get(f'/api/runs/{key}/review-decisions').json()['entries']}
    replacing = [e for e in entries.values() if e.get('replaces') == proposal]
    assert len(replacing) == 1 and replacing[0]['subject_id'] == 'prisma:8:3'
    assert not [e for e in entries.values() if e['subject_id'] == 'prisma:9:4' and e.get('replaces')]


def test_a_malformed_answer_is_left_out_beside_good_ones_and_an_unfinished_review_proposes_nothing(proposing, monkeypatch):
    client, key, document, replies, _ = proposing
    passage = f"{document['id']}-p0003"
    offered = document_proposals.material(client.get(f"/api/runs/{key}/documents/{document['id']}").json(), ['7:2'])
    good = {'element': '7:2', 'judgement': 'partial', 'text': 'No limits.', 'passages': [passage]}
    kept, left = document_proposals.sort({'answers': [{'element': '7:2'}, good]}, offered)
    assert kept == [good] and left == ["Answer 1 does not have the required shape at $: 'judgement' is a required property"]
    real = dashboard.bundle_store.read
    monkeypatch.setattr(dashboard.bundle_store, 'read', lambda path: dict(real(path), state='running'))
    refused = client.post(f"/api/runs/{key}/documents/{document['id']}/proposals", json={})
    assert refused.status_code == 409 and refused.json()['code'] == 'proposals_unavailable'
