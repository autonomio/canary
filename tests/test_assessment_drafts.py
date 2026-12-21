import copy
import io
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import jsonschema
import pytest

from canary import api_contract, assessment_drafts, dashboard, discussion_draft, mcp_server, runs
import romyasamit_review as fixture

PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}
RESULT = 'itt_eradication-Islek'


@pytest.fixture
def drafts(tmp_path):
    root = tmp_path / 'service'
    root.mkdir()
    return discussion_draft.Drafts(root, None, 'assessment-drafts', assessment_drafts.draft,
                                   assessment_drafts.PROMPT_REFERENCE, assessment_drafts.FIELDS)


def held_open(drafts, monkeypatch):
    gate, real = threading.Event(), drafts.work

    def work(*args):
        real(*args)
        gate.wait(10)
    monkeypatch.setattr(drafts, 'work', work)
    return gate


@pytest.fixture
def drafting(tmp_path, monkeypatch, drafts):
    registry, root = tmp_path / 'registry.json', tmp_path / 'service'
    supervisor = SimpleNamespace(registry=registry, root=root, export_cache=None, assessment_drafts=drafts)
    sessions, replies = [], []

    def session(workspace, role, model, effort, prompt, shape, **kwargs):
        sessions.append({'input': __import__('json').loads((Path(workspace) / 'draft-input.json').read_text()),
                         'shape': shape, 'review': kwargs['review']})
        reply = replies.pop(0)
        return reply() if callable(reply) else reply, {'model': model, 'reasoning_effort': effort, 'started_at': 't0', 'ended_at': 't1'}
    monkeypatch.setattr(assessment_drafts.engine, 'scientific_session', session)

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
    fixture.build(workspace)
    key = runs.adopt_bundle(workspace, 'Synbiotic review', '', registry)['key']
    with httpx.Client(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)) as client:
        last = 'initial'
        for request_id, decision in fixture.decisions(workspace):
            if not decision['subject_id'].startswith(('bias:', 'certainty:', 'missing:')):
                last = client.post(f'/api/runs/{key}/review-decisions', json={
                    'request_id': request_id, 'expected_last_entry': last, 'decision': decision}).json()['last_entry']
        yield client, key, workspace, replies, sessions


def finish(client, key, started):
    for _ in range(200):
        receipt = client.get(f"/api/runs/{key}/assessment-drafts/{started['id']}").json()
        if receipt['status'] != 'pending':
            return receipt
        __import__('time').sleep(0.01)
    raise AssertionError('The draft did not finish')


def cited(value, location):
    if isinstance(value, dict):
        return {k: location if k == 'location' else cited(v, location) for k, v in value.items()}
    return [cited(v, location) for v in value] if isinstance(value, list) else value


def rob2(workspace):
    authors = next(d for r, d in fixture.decisions(workspace) if r == 'bias-Islek')['assessment']
    return cited(copy.deepcopy(authors), RESULT)


def items(client, key):
    report = client.get(f'/api/runs/{key}/prisma/checklist').json()
    return {f"{i['id']}:{n}": e for i in report['items'] for n, e in enumerate(i['elements'], 1)}


def test_a_drafted_bias_assessment_is_a_proposal_that_answers_nothing_until_a_person_decides_it(drafting):
    client, key, workspace, replies, sessions = drafting
    before = {k: e['status'] for k, e in items(client, key).items() if k.split(':')[0] in ('11', '18')}
    replies.append(rob2(workspace))
    started = client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT})
    assert started.status_code == 202
    jsonschema.validate(started.json(), {'$ref': '#/components/schemas/AssessmentDraft',
                                         'components': {'schemas': api_contract.schemas()}})
    receipt = finish(client, key, started.json())
    assert receipt['status'] == 'complete', receipt
    assert receipt['kind'] == 'bias' and receipt['target'] == RESULT
    assert [r['id'] for r in sessions[0]['input']['records']] == [RESULT, 'S1']
    entries = client.get(f'/api/runs/{key}/review-decisions').json()['entries']
    proposal = next(e for e in entries if e['id'] == receipt['entry'])['decision']
    assert proposal['status'] == 'proposed' and proposal['decided_by'] is None
    assert proposal['proposed_by'] == {'kind': 'software', 'name': 'Canary', 'model_version': proposal['proposed_by']['model_version'],
                                       'prompt_reference': assessment_drafts.PROMPT_REFERENCE}
    assert proposal['subject_id'] == f'bias:S1/result:{RESULT}' and proposal['evidence'] == [RESULT]
    shown = client.get(f'/api/runs/{key}/assessments').json()
    study = next(s for s in shown['studies'] if s['study_id'] == 'S1')
    assert [p['standing'] for a in study['assessments'] for p in a['proposals']] == ['proposed, not checked']
    assert {k: e['status'] for k, e in items(client, key).items() if k.split(':')[0] in ('11', '18')} == before
    last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
    accepted = dict(proposal, status='accepted', decided_by=PERSON)
    client.post(f'/api/runs/{key}/review-decisions', json={'request_id': 'accept', 'expected_last_entry': last,
                                                           'replaces': receipt['entry'], 'decision': accepted}).raise_for_status()
    decided = next(a for s in client.get(f'/api/runs/{key}/assessments').json()['studies'] if s['study_id'] == 'S1'
                   for a in s['assessments'] if a['current'])['current'][0]
    assert decided['counts_as_review_assessment'] and decided['proposer'].startswith('software Canary (')


def test_a_draft_citing_outside_its_input_or_leaving_out_a_study_is_not_proposed(drafting):
    client, key, workspace, replies, sessions = drafting
    replies.append(cited(rob2(workspace), 'elsewhere-p0001'))
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    assert receipt['status'] == 'failed' and 'It cites elsewhere-p0001, which the input does not contain' in receipt['error']
    assert sessions[0]['review'](cited(rob2(workspace), 'elsewhere-p0001')).startswith('It cites elsewhere-p0001')
    certainty = next(d for r, d in fixture.decisions(workspace) if r == 'certainty-itt_eradication')['certainty']
    replies.append(cited(dict(certainty, study_ids=['S1']), 'itt_eradication'))
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts',
                                              json={'kind': 'certainty', 'target': 'itt_eradication'}).json())
    assert receipt['status'] == 'failed' and 'It covers the studies S1; the synthesis combines S1, S2' in receipt['error']


def test_unknown_targets_kinds_and_bodies_are_refused(drafting):
    client, key, _, _, _ = drafting
    assert client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': 'nothing'}).status_code == 404
    assert client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'grade', 'target': RESULT}).status_code == 400
    assert client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias'}).status_code == 400
    assert client.get(f'/api/runs/{key}/assessment-drafts/{"0" * 32}').status_code == 404
    tools = mcp_server.tool_catalog(api_contract.document())
    assert tools['canary_draft_assessment']['path'] == '/api/runs/{key}/assessment-drafts'


def test_the_dashboard_offers_accept_edit_and_reject_on_a_draft_and_builds_each_decision(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r'''
const proposed={entry_id:'e1',status:'proposed',open:true};
assert.match(proposalActionsHtml(proposed),/data-assessment-proposal="accept" data-entry="e1">Accept/);
assert.match(proposalActionsHtml(proposed),/data-assessment-proposal="reject" data-entry="e1">Reject/);
assert.equal(proposalActionsHtml({entry_id:'e2',status:'proposed'}),'');
const decision={subject:'Certainty · Pain',subject_id:'certainty:Y1',judgement:'low',status:'proposed',reason:'Drafted.',evidence:['Y1'],
  proposed_by:{kind:'software',name:'Canary',model_version:'m',prompt_reference:'p'},decided_by:null,checked_by:null,
  certainty:{rating:{level:'low'},synthesis_id:'Y1'}};
const held={decision,last:'e1',key:'k'};
const form=mode=>({dataset:{mode,entry:'e1'},querySelector:()=>({textContent:''}),elements:{name:{value:'A. Lee'},role:{value:''},
  value:{value:JSON.stringify({rating:{level:'moderate'},synthesis_id:'Y1'})},reason:{value:'Wrong study.'}}});
const accepted=assessmentDecision(form('accept'),held);
assert.equal(accepted.replaces,'e1');
assert.equal(accepted.decision.status,'accepted');
assert.deepEqual(accepted.decision.proposed_by,decision.proposed_by);
assert.deepEqual(accepted.decision.decided_by,{kind:'person',name:'A. Lee',role:'author',identity:'self_declared'});
const edited=assessmentDecision(form('edit'),held);
assert.equal(edited.decision.status,'modified');
assert.equal(edited.decision.judgement,'moderate');
assert.equal(edited.decision.certainty.rating.level,'moderate');
const rejected=assessmentDecision(form('reject'),held);
assert.equal(rejected.decision.status,'rejected');
assert.equal(rejected.decision.reason,'Wrong study.');
assert.equal(rejected.decision.judgement,'low');
assert.match(proposalFormHtml('edit','e1',decision),/&quot;moderate&quot;|&quot;low&quot;/);
''')


def test_undecided_drafts_answer_no_checklist_item_and_feed_no_rating_discussion_or_abstract(drafting):
    from canary import discussion_draft
    client, key, workspace, _, _ = drafting

    def counted():
        report = client.get(f'/api/runs/{key}/prisma/checklist').json()
        statuses = {f"{i['id']}:{n}": (e['status'], [p['text'] for p in e['passages'] if 'propos' not in p['text'].lower()])
                    for i in report['items'] for n, e in enumerate(i['elements'], 1)}
        rated = client.get(f'/api/runs/{key}/certainty').json()
        rated['assessments'] = client.get(f'/api/runs/{key}/assessments').json()
        return statuses, discussion_draft.inputs({'answer': {}}, rated), [
            [e['entry_id'] for e in (row.get('certainty') or {}).get('current') or []] for row in rated['syntheses']]
    before = counted()
    software = {'kind': 'software', 'name': 'Canary', 'model_version': 'm', 'prompt_reference': assessment_drafts.PROMPT_REFERENCE}
    last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
    for request_id in ('bias-Islek', 'certainty-itt_eradication', 'missing-itt_eradication'):
        decision = next(d for r, d in fixture.decisions(workspace) if r == request_id)
        last = client.post(f'/api/runs/{key}/review-decisions', json={
            'request_id': 'draft-' + request_id, 'expected_last_entry': last,
            'decision': dict(decision, status='proposed', proposed_by=software, decided_by=None, checked_by=None)}).json()['last_entry']
    after = counted()
    assert after == before
    assert [p['status'] for s in client.get(f'/api/runs/{key}/assessments').json()['studies'] if s['study_id'] == 'S1'
            for a in s['assessments'] for p in a['proposals']] == ['proposed']


def test_the_cli_drafts_and_reads_an_assessment_and_the_dashboard_offers_and_follows_a_draft(drafting, monkeypatch, capsys, tmp_path):
    import json
    from canary import cli, command_client
    from test_coverage_evidence_ui import run_dashboard
    client, key, workspace, replies, _ = drafting
    replies.append(rob2(workspace))
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=client._transport, **kwargs))
    monkeypatch.setattr(command_client, 'DRAFT_POLL_SECONDS', 0.01)
    assert cli.main(['assessments', key, '--draft', RESULT]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert (receipt['status'], receipt['kind'], receipt['target']) == ('complete', 'bias', RESULT)
    assert cli.main(['assessments', key, '--read-draft', receipt['id']]) == 0
    assert json.loads(capsys.readouterr().out)['entry'] == receipt['entry']
    assert cli.main(['assessments', key]) == 0
    assert 'studies' in json.loads(capsys.readouterr().out)
    run_dashboard(tmp_path, {}, r'''
S.selected='k';
assert.match(assessmentDraftHtml('certainty','Y1','Draft a certainty rating'),/data-assessment-draft="certainty" data-target="Y1">Draft a certainty rating/);
S.assessmentDrafts['k:certainty:Y1']={status:'pending'};
assert.doesNotMatch(assessmentDraftHtml('certainty','Y1','Draft'),/<button/);
assert.match(assessmentDraftHtml('certainty','Y1','Draft'),/role="status">Drafting/);
S.assessmentDrafts['k:certainty:Y1']={status:'failed',error:'It covers the studies S1.'};
assert.match(assessmentDraftHtml('certainty','Y1','Draft'),/role="alert">The draft was not made. It covers the studies S1\./);
assert.match(assessmentDraftHtml('certainty','Y1','Draft'),/<button/);
''')


def test_the_methods_appendix_names_the_drafting_software_and_says_the_drafts_are_untested(drafting):
    from canary import methods
    client, key, workspace, replies, _ = drafting
    replies.append(rob2(workspace))
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    entries = client.get(f'/api/runs/{key}/review-decisions').json()
    proposal = next(e for e in entries['entries'] if e['id'] == receipt['entry'])['decision']
    accepted = client.post(f'/api/runs/{key}/review-decisions', json={
        'request_id': 'accept', 'expected_last_entry': entries['last_entry'], 'replaces': receipt['entry'],
        'decision': dict(proposal, status='accepted', decided_by=PERSON)}).json()
    appendix = client.get(f'/api/runs/{key}/prisma/methods').json()
    drafted = [e for s in appendix['sections'] for e in s['entries'] if e['label'] == 'Drafted assessments']
    assert len(drafted) == 1
    assert drafted[0]['text'].splitlines()[1].startswith(f"Entry {accepted['last_entry']}, the risk-of-bias assessment of S1/result:{RESULT}: "
                                                         f"drafted by software Canary (")
    assert assessment_drafts.PROMPT_REFERENCE in drafted[0]['text'] and 'decided by A. Lee, author' in drafted[0]['text']
    assert drafted[0]['text'].startswith(methods.DRAFTS_UNTESTED)


def test_every_location_must_be_in_the_input_studies_come_from_the_synthesis_and_the_outcome_is_bound(tmp_path):
    from canary.dashboard import research_bundle
    workspace = tmp_path / 'r'
    workspace.mkdir()
    fixture.build(workspace)
    graph = research_bundle(workspace)['answer']
    drafted = {r: d for r, d in fixture.decisions(workspace)}
    bias = assessment_drafts.material(graph, 'bias', RESULT, {})
    reasons = cited(rob2(workspace), RESULT)
    reasons['overall']['reasons'] = [dict(r, location='NOT-IN-INPUT-p0001') for r in reasons['overall']['reasons']] or [
        {'source': 'assessor', 'text': 'Why.', 'location': 'NOT-IN-INPUT-p0001'}]
    assert assessment_drafts.problems('bias', reasons, bias) == ['It cites NOT-IN-INPUT-p0001, which the input does not contain.']
    missing = assessment_drafts.material(graph, 'missing_results', 'itt_eradication', {})
    records = cited(copy.deepcopy(drafted['missing-itt_eradication']['missing_results']), 'itt_eradication')
    records['studies'] = [{'study_id': 'S1', 'status': 'reported', 'planned': [], 'omitted': [], 'explanation': None,
                           'records': [{'id': 'r1', 'kind': 'report', 'document': 'Trial report', 'accessible': True,
                                        'location': 'https://registry.example/elsewhere'}],
                           'reported': [{'outcome': 'Eradication', 'record': 'r1', 'value': None}]}]
    assert any('https://registry.example/elsewhere' in p for p in assessment_drafts.problems('missing_results', records, missing))
    partial = dict(graph, study_results=[r for r in graph['study_results'] if r['study_id'] == 'S1'])
    rating = assessment_drafts.material(partial, 'certainty', 'itt_eradication', {})
    assert rating['studies'] == ['S1', 'S2', 'S3', 'S4', 'S5', 'S6']
    narrow = cited(dict(drafted['certainty-itt_eradication']['certainty'], study_ids=['S1']), 'itt_eradication')
    assert 'It covers the studies S1; the synthesis combines S1, S2, S3, S4, S5, S6.' in assessment_drafts.problems(
        'certainty', narrow, rating)
    gone = dict(graph, studies=[s for s in graph['studies'] if s['id'] != 'S6'])
    assert assessment_drafts.material(gone, 'certainty', 'itt_eradication', {})['not_in_table'] == ['S6']
    unrelated = cited(dict(drafted['certainty-itt_eradication']['certainty'], outcome='Unrelated mortality outcome'), 'itt_eradication')
    rating = assessment_drafts.material(graph, 'certainty', 'itt_eradication', {})
    proposed = assessment_drafts.proposal('certainty', unrelated, rating, [])
    synthesis = next(s for s in graph['syntheses'] if s['id'] == 'itt_eradication')
    assert proposed['certainty']['outcome'] == synthesis['outcome'] != 'Unrelated mortality outcome'


def test_a_study_the_input_holds_no_record_of_is_only_ever_unclear(tmp_path):
    from canary.dashboard import research_bundle
    workspace = tmp_path / 'r'
    workspace.mkdir()
    fixture.build(workspace)
    graph = research_bundle(workspace)['answer']
    gone = dict(graph, studies=[s for s in graph['studies'] if s['id'] != 'S6'])
    found = assessment_drafts.material(gone, 'missing_results', 'itt_eradication', {})
    assert found['not_in_table'] == ['S6']
    base = cited(copy.deepcopy(next(d for r, d in fixture.decisions(workspace) if r == 'missing-itt_eradication')['missing_results']),
                 'itt_eradication')
    unclear = {'status': 'unclear', 'records': [], 'planned': [], 'reported': [], 'omitted': [], 'explanation': 'No record held.'}
    honest = dict(base, studies=[dict(unclear, study_id=f'S{n}') for n in range(1, 7)])
    assert assessment_drafts.problems('missing_results', honest, found) == []
    reported = dict(unclear, study_id='S6', status='reported',
                    records=[{'id': 'r1', 'kind': 'report', 'document': 'Trial report', 'location': 'itt_eradication', 'accessible': True}],
                    reported=[{'outcome': 'Eradication', 'record': 'r1', 'value': None}])
    claimed = dict(base, studies=[*honest['studies'][:5], reported])
    assert assessment_drafts.problems('missing_results', claimed, found) == [
        'It gives S6 a status or records, though the input holds no record of them; a study it holds no record of is '
        'unclear, with no records or outcomes.']


def test_a_malformed_draft_is_named_for_the_retry_and_certainty_reads_the_decided_missing_results(drafting):
    client, key, workspace, replies, sessions = drafting
    good = rob2(workspace)
    malformed = [dict(good, overall='High'), dict(good, result='x'), cited(good, ['P1', 'P2'])]
    replies.append(malformed[0])
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    assert receipt['status'] == 'failed' and receipt['error'].startswith('The draft was not proposed. The draft does not have the required shape.')
    for reply in malformed:
        assert sessions[0]['review'](reply).startswith('The draft does not have the required shape.')
    certainty = next(d for r, d in fixture.decisions(workspace) if r == 'certainty-itt_eradication')['certainty']
    found = assessment_drafts.material(__import__('canary.dashboard', fromlist=['x']).research_bundle(workspace)['answer'],
                                       'certainty', 'itt_eradication', {})
    assert assessment_drafts.problems('certainty', dict(cited(certainty, 'itt_eradication'), study_ids=[['S1']]), found)[0] == \
        'The draft does not have the required shape.'
    last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
    missing = next(d for r, d in fixture.decisions(workspace) if r == 'missing-itt_eradication')
    last = client.post(f'/api/runs/{key}/review-decisions', json={'request_id': 'missing', 'expected_last_entry': last,
                                                                  'decision': missing}).json()['last_entry']
    replies.append(cited(certainty, 'itt_eradication'))
    finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'certainty', 'target': 'itt_eradication'}).json())
    assert [r['id'] for r in sessions[-1]['input']['records'] if r['kind'] == 'missing_results_assessment'] == [last]
    assert client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': ['bias'], 'target': RESULT}).status_code == 400


def test_a_synthesis_draft_covers_the_studies_the_synthesis_names(tmp_path):
    from canary.dashboard import research_bundle
    workspace = tmp_path / 'r'
    workspace.mkdir()
    fixture.build(workspace)
    graph = research_bundle(workspace)['answer']
    named = dict(graph, syntheses=[dict(s, study_ids=['S1', 'S2', 'S3', 'S4', 'S5']) if s['id'] == 'itt_eradication' else s
                                   for s in graph['syntheses']])
    assert assessment_drafts.material(named, 'certainty', 'itt_eradication', {})['studies'] == ['S1', 'S2', 'S3', 'S4', 'S5']



def test_a_started_session_reads_pending_even_when_its_worker_finishes_before_the_start_returns(tmp_path, monkeypatch):
    launched, finished = threading.Event(), threading.Event()
    starter = threading.get_ident()

    def done(read, execution, directory, save):
        save(status='complete')
        finished.set()

    class Launching(threading.Thread):
        def start(self):
            super().start()
            launched.set()

    class FinishOnRelease:
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()

        def __exit__(self, *exc):
            self.lock.release()
            if threading.get_ident() == starter and launched.is_set():
                launched.clear()
                assert finished.wait(10)
    monkeypatch.setattr(discussion_draft.threading, 'Thread', Launching)
    sessions = discussion_draft.Drafts(tmp_path, None, 'eager-sessions', done)
    sessions.lock = FinishOnRelease()
    for _ in range(3):
        finished.clear()
        started = sessions.start('k', lambda: None, claim='k:one')
        assert finished.is_set()
        assert started['status'] == 'pending', started
        assert sessions.receipt('k', started['id'])['status'] == 'complete'
        assert sessions.pending('k') == []


def test_a_draft_that_reads_finished_lets_the_same_draft_start_again_while_its_worker_still_runs(drafting, drafts,
                                                                                                    monkeypatch):
    client, key, workspace, replies, _ = drafting
    gate = held_open(drafts, monkeypatch)
    try:
        replies.extend([{}, rob2(workspace)])
        body = {'kind': 'bias', 'target': RESULT}
        first = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json=body).json())
        assert first['status'] == 'failed', first
        again = client.post(f'/api/runs/{key}/assessment-drafts', json=body)
        assert again.status_code == 202, again.json()
        assert finish(client, key, again.json())['status'] == 'complete'
    finally:
        gate.set()


def test_a_draft_is_not_recorded_when_its_material_changes_a_person_decides_or_the_edition_moves(drafting, monkeypatch):
    from canary import review_history
    client, key, workspace, replies, _ = drafting
    certainty = cited(next(d for r, d in fixture.decisions(workspace) if r == 'certainty-itt_eradication')['certainty'],
                      'itt_eradication')

    def post(request_id, decision):
        last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
        return client.post(f'/api/runs/{key}/review-decisions', json={'request_id': request_id, 'expected_last_entry': last,
                                                                      'decision': decision})

    def assessed():
        post('bias-meanwhile', next(d for r, d in fixture.decisions(workspace) if r == 'bias-Islek'))
        return certainty
    replies.append(assessed)

    def start():
        return client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'certainty', 'target': 'itt_eradication'}).json()
    receipt = finish(client, key, start())
    assert receipt['status'] == 'failed' and 'changed while it was being written' in receipt['error']

    def decided():
        post('certainty-meanwhile', next(d for r, d in fixture.decisions(workspace) if r == 'certainty-itt_eradication'))
        return certainty
    replies.append(decided)
    receipt = finish(client, key, start())
    assert receipt['status'] == 'failed' and 'A person decided this' in receipt['error']

    def conflict(*args, **kwargs):
        raise review_history.ReviewConflict('newer')
    monkeypatch.setattr(assessment_drafts.review_history, 'append', conflict)
    replies.append(rob2(workspace))
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    assert receipt['status'] == 'failed' and 'A newer edition was recorded' in receipt['error']


def test_one_draft_runs_at_a_time_for_a_target_and_an_open_proposal_must_be_decided_first(drafting):
    client, key, workspace, replies, _ = drafting
    seen = {}

    def again():
        seen['second'] = client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT})
        seen['listed'] = client.get(f'/api/runs/{key}/assessment-drafts').json()
        return rob2(workspace)
    replies.append(again)
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    assert receipt['status'] == 'complete'
    assert seen['second'].status_code == 409 and seen['second'].json()['code'] == 'draft_running'
    assert [(d['kind'], d['target'], d['status']) for d in seen['listed']['drafts']] == [('bias', RESULT, 'pending')]
    opened = client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT})
    assert opened.status_code == 409 and opened.json() == {'error': 'A proposal for this awaits a decision; accept, edit or '
                                                                    'reject it first', 'code': 'proposal_open',
                                                           'entry': receipt['entry']}
    assert client.get(f'/api/runs/{key}/assessment-drafts').json()['drafts'] == []


def test_a_missing_results_draft_claims_no_search_and_a_synthesis_naming_no_studies_is_refused(tmp_path):
    from canary.dashboard import research_bundle
    workspace = tmp_path / 'r'
    workspace.mkdir()
    fixture.build(workspace)
    graph = research_bundle(workspace)['answer']
    found = assessment_drafts.material(graph, 'missing_results', 'itt_eradication', {})
    draft = cited(next(d for r, d in fixture.decisions(workspace) if r == 'missing-itt_eradication')['missing_results'],
                  'itt_eradication')
    draft = dict(draft, search={'description': 'Searched ClinicalTrials.gov', 'sources': ['ClinicalTrials.gov']},
                 access_limits=[{'record': 'r1', 'limit': 'Paywalled'}])
    proposed = assessment_drafts.proposal('missing_results', draft, found, [])['missing_results']
    assert (proposed['search'], proposed['access_limits']) == (None, [])
    unnamed = dict(graph, syntheses=[dict(s, study_ids=[]) for s in graph['syntheses']])
    with pytest.raises(ValueError, match='names no studies'):
        assessment_drafts.target(unnamed, 'certainty', 'itt_eradication')


def test_a_replaced_drafted_decision_leaves_the_appendix_and_an_edit_cites_its_own_locations(drafting, tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    client, key, workspace, replies, _ = drafting
    replies.append(rob2(workspace))
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    history = client.get(f'/api/runs/{key}/review-decisions').json()
    proposal = next(e for e in history['entries'] if e['id'] == receipt['entry'])['decision']
    accepted = client.post(f'/api/runs/{key}/review-decisions', json={
        'request_id': 'accept', 'expected_last_entry': history['last_entry'], 'replaces': receipt['entry'],
        'decision': dict(proposal, status='accepted', decided_by=PERSON)}).json()['last_entry']
    own = dict(proposal, status='modified', proposed_by=None, decided_by=PERSON, reason='Reassessed.')
    client.post(f'/api/runs/{key}/review-decisions', json={'request_id': 'own', 'expected_last_entry': accepted,
                                                           'replaces': accepted, 'decision': own}).raise_for_status()
    appendix = client.get(f'/api/runs/{key}/prisma/methods').json()
    assert not [e for s in appendix['sections'] for e in s['entries'] if e['label'] == 'Drafted assessments']
    run_dashboard(tmp_path, {}, r'''
const decision={subject:'Bias',subject_id:'bias:S1/result:R1',judgement:'Low',status:'proposed',reason:'Drafted.',evidence:['R1','S1'],
  proposed_by:{kind:'software',name:'Canary',model_version:'m',prompt_reference:'p'},decided_by:null,checked_by:null,
  assessment:{overall:{judgement:'Low'},evidence:[{location:'R1'}]}};
const form={dataset:{mode:'edit',entry:'e1'},querySelector:()=>({textContent:''}),elements:{name:{value:'A. Lee'},role:{value:''},
  value:{value:JSON.stringify({overall:{judgement:'High',reasons:[{location:'S1-p0002'}]},evidence:[{location:'S1-p0001'}]})}}};
assert.deepEqual(assessmentDecision(form,{decision,last:'e1',key:'k'}).decision.evidence,['S1-p0002','S1-p0001']);
''')


def test_simultaneous_requests_for_one_target_start_one_session(tmp_path):
    import threading
    release = threading.Event()
    calls = []

    def work(read, execution, directory, save):
        calls.append(directory.name)
        release.wait(5)
        save(status='complete')
    drafts = discussion_draft.Drafts(tmp_path, None, 'assessment-drafts', work, 'p', assessment_drafts.FIELDS)
    barrier, outcomes = threading.Barrier(8), []

    def request():
        barrier.wait()
        try:
            outcomes.append(('started', drafts.start('k', lambda: None, claim='k\nbias\nR1')['id']))
        except discussion_draft.Running as holder:
            outcomes.append(('running', holder.args[0]))
    threads = [threading.Thread(target=request) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    started = [i for kind, i in outcomes if kind == 'started']
    assert len(started) == 1 and {i for kind, i in outcomes if kind == 'running'} == set(started)
    release.set()
    for _ in range(200):
        if not drafts.active:
            break
        __import__('time').sleep(0.01)
    assert drafts.start('k', lambda: None, claim='k\nbias\nR1')['id'] not in started


def test_a_draft_finishing_after_another_proposal_on_its_subject_is_not_recorded(drafting):
    client, key, workspace, replies, _ = drafting
    software = {'kind': 'software', 'name': 'Other', 'model_version': 'm', 'prompt_reference': 'p'}

    def proposed_meanwhile():
        last = client.get(f'/api/runs/{key}/review-decisions').json()['last_entry']
        decision = next(d for r, d in fixture.decisions(workspace) if r == 'bias-Islek')
        client.post(f'/api/runs/{key}/review-decisions', json={'request_id': 'other', 'expected_last_entry': last, 'decision': dict(
            decision, status='proposed', proposed_by=software, decided_by=None, checked_by=None)}).raise_for_status()
        return rob2(workspace)
    replies.append(proposed_meanwhile)
    receipt = finish(client, key, client.post(f'/api/runs/{key}/assessment-drafts', json={'kind': 'bias', 'target': RESULT}).json())
    assert receipt['status'] == 'failed' and 'A proposal for this was recorded while the draft was being written' in receipt['error']


def test_a_draft_pins_the_study_table_edition_by_its_sha256(tmp_path):
    from canary import review_decisions
    from canary.dashboard import research_bundle
    workspace = tmp_path / 'r'
    workspace.mkdir()
    fixture.build(workspace)
    graph = dict(research_bundle(workspace)['answer'], study_table_edition={'number': 2, 'sha256': 'a' * 64})
    found = assessment_drafts.material(graph, 'bias', RESULT, {})
    assert assessment_drafts.problems('bias', rob2(workspace), found) == []
    decision = assessment_drafts.proposal('bias', rob2(workspace), found, [])
    review_decisions.validate(decision)
    assert decision['assessment']['basis'] == {'study_table_edition': 'a' * 64}


def test_a_running_draft_session_may_start_its_model_session_and_none_may_after_it_ends(tmp_path):
    import time
    server = dashboard.make_server(0, registry=tmp_path / 'registry.json', root=tmp_path / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    try:
        seen = {}
        for name in ('drafts', 'proposals', 'assessment_drafts'):
            drafts = getattr(supervisor, name)

            def work(read, execution, directory, save, name=name):
                seen[name] = (directory.name, supervisor._can_execute(directory.name))
                save(status='complete')
            drafts.work = work
            drafts.start('k', lambda: None)
        for _ in range(200):
            if len(seen) == 3 and not any(getattr(supervisor, n).active for n in seen):
                break
            time.sleep(0.01)
        assert {name: allowed for name, (_, allowed) in seen.items()} == {
            'drafts': True, 'proposals': True, 'assessment_drafts': True}
        assert not any(supervisor._can_execute(identifier) for identifier, _ in seen.values())
    finally:
        supervisor.auth.close()
        server.server_close()
