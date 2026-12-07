import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import jsonschema
import pytest

from canary import api_contract, dashboard, discussion, discussion_draft, mcp_server, runs
from test_compact_bundle import prepared

PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}


@pytest.fixture
def drafting(tmp_path, monkeypatch):
    registry, root = tmp_path / 'registry.json', tmp_path / 'service'
    root.mkdir()
    supervisor = SimpleNamespace(registry=registry, root=root, export_cache=None,
                                 drafts=discussion_draft.Drafts(root, execution=None))
    sessions = []

    def session(workspace, role, model, effort, prompt, shape, **kwargs):
        material = (Path(workspace) / 'discussion-input.json').read_text()
        sessions.append({'role': role, 'prompt': prompt, 'material': material, **kwargs})
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        problem = kwargs['review'](reply)
        if problem and replies:
            reply = replies.pop(0)
        return reply, {'model': model, 'reasoning_effort': effort, 'started_at': 't0', 'ended_at': 't1'}
    replies: list = []
    monkeypatch.setattr(discussion_draft.engine, 'scientific_session', session)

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
    runs.adopt_bundle(workspace, path=registry)
    with httpx.Client(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)) as client:
        yield client, replies, sessions


def finish(client, started):
    route = f"/api/runs/review/discussion/drafts/{started['id']}"
    for _ in range(200):
        found = client.get(route).json()
        if found['status'] != 'pending':
            return found
        time.sleep(0.01)
    raise AssertionError('The draft did not finish')


def reply(cites, **parts):
    return {'interpretation': {'text': parts.get('interpretation', 'The trials suggest a small benefit.'), 'cites': cites},
            'limitations': parts.get('limitations', [{'kind': 'review', 'text': 'Not every search finished.', 'impact': None,
                                                      'cites': cites}]),
            'implications': {'practice': 'Consider it alongside standard care.', 'policy': None,
                             'research': 'Larger trials are needed.', 'cites': cites}}


def test_a_draft_cites_only_recorded_material_and_is_proposed_until_a_person_decides(drafting):
    client, replies, sessions = drafting
    started = client.post('/api/runs/review/discussion/drafts', json={})
    assert started.status_code == 202
    body = started.json()
    jsonschema.validate(body, {'$ref': '#/components/schemas/DiscussionDraft', 'components': {'schemas': api_contract.schemas()}})
    assert body['prompt_reference'] == discussion_draft.PROMPT_REFERENCE and 'Draft the discussion' not in str(body)
    replies.append(None)
    found = finish(client, body)
    assert found['status'] == 'failed' and found['error'].startswith('The draft was not proposed.')
    assert client.get('/api/runs/review/review-decisions').json()['entries'] == []

    material = json.loads(sessions[0]['material'])
    summary = material['executive_summary'][0]['id']
    replies.extend([reply([summary, 'C99']), reply([summary])])
    found = finish(client, client.post('/api/runs/review/discussion/drafts', json={}).json())
    assert found['status'] == 'complete', found
    assert sessions[1]['role'] == 'audit' and sessions[1]['network'] is False
    entries = client.get('/api/runs/review/review-decisions').json()['entries']
    proposal = entries[-1]
    assert proposal['id'] == found['entry'] and proposal['decision']['status'] == 'proposed'
    assert proposal['decision']['proposed_by'] == {'kind': 'software', 'name': 'Canary', 'model_version': 'gpt-6.1-sol (xhigh)',
                                                   'prompt_reference': discussion_draft.PROMPT_REFERENCE}
    assert proposal['decision']['evidence'] == [summary]
    assert proposal['decision']['discussion']['interpretation']['cites'] == [summary]
    checklist = {i['id']: i for i in client.get('/api/runs/review/prisma/checklist').json()['items']}
    assert checklist['23a']['status'] == 'missing' and checklist['abstract-10']['status'] == 'missing'
    rated = client.get('/api/runs/review/certainty').json()
    assert [p['entry_id'] for p in rated['discussion']['proposals']] == [found['entry']]
    assert rated['discussion']['current'] == []


def test_the_draft_inputs_name_every_citable_item_and_a_draft_citing_anything_else_is_refused():
    view = {'answer': {'question': 'Q?', 'executive_summary': [{'text': 'Six trials.', 'claim_ids': ['C1']}, {'text': ' '}, 5, 'Plain paragraph.'],
                       'claims': [{'id': 'C1', 'text': 'Synbiotics raised eradication.', 'uncertainty': 'medium'}, 'bad', {'id': 'C2'}]}}
    rated = {'syntheses': [{'synthesis_id': 'Y1', 'outcome': 'Eradication', 'certainty': {'current': [
                 {'entry_id': 'E1', 'rating': {'level': 'moderate'}, 'domains': [], 'standing': 'Decided'}]}},
                           {'synthesis_id': 'Y2', 'outcome': 'Harms', 'certainty': None}],
             'discussion': {'limitations': {'evidence': [{'text': 'S1: high risk.', 'source': 'recorded', 'entry_id': 'E2'},
                                                         {'text': 'Mine.', 'source': 'discussion', 'entry_id': None}],
                                            'review': [{'text': '2 of 3 searches did not finish.', 'source': 'canary_record',
                                                        'entry_id': None, 'path': '/coverage/search_progress/queries'}]}}}
    material = discussion_draft.inputs(view, rated)
    assert [s['id'] for s in material['executive_summary']] == ['/answer/executive_summary/0', '/answer/executive_summary/3']
    assert [c['claim_id'] for c in material['claims']] == ['C1']
    assert [c['id'] for c in material['certainty']] == ['E1']
    assert [lim['id'] for lim in material['limitations']] == ['E2', '/coverage/search_progress/queries']
    allowed = discussion_draft.citable(material)
    assert discussion_draft.problem(reply(['E1', '/answer/claims/0']), allowed) is None
    assert discussion_draft.problem(reply(['E9']), allowed) == 'The interpretation cites E9, which the input does not contain.'
    assert discussion_draft.problem(reply([]), allowed) == 'The interpretation cites nothing.'
    unsupported = reply(['E1'], limitations=[{'kind': 'evidence', 'text': 'x', 'impact': None, 'cites': ['/answer/caveats/0']}])
    assert discussion_draft.problem(unsupported, allowed) == 'Limitation 1 cites /answer/caveats/0, which the input does not contain.'
    assert discussion_draft.problem(reply(['E1'], interpretation=' '), allowed) == 'The interpretation is empty.'
    assert discussion_draft.problem('text', allowed) == 'The draft is not a JSON object.'
    decision = discussion_draft.proposal(reply(['E1', 'E1', 'E2']))
    discussion.validate(decision)
    assert decision['evidence'] == ['E1', 'E2'] and decision['discussion']['interpretation']['other_evidence'] == []


def test_a_failed_session_is_reported_and_an_agent_can_request_and_read_a_draft(drafting):
    client, replies, _ = drafting
    replies.append(RuntimeError('no connection'))
    found = finish(client, client.post('/api/runs/review/discussion/drafts', json={}).json())
    assert found == dict(found, status='failed', error='The drafting session could not complete (RuntimeError).', entry=None)
    assert client.post('/api/runs/review/discussion/drafts', json={'model': 'x'}).status_code == 400
    assert client.post('/api/runs/missing/discussion/drafts', json={}).status_code == 404
    assert client.get('/api/runs/review/discussion/drafts/' + '0' * 32).status_code == 404
    catalog = mcp_server.tool_catalog(api_contract.document())
    assert catalog['canary_draft_discussion']['path'] == '/api/runs/{key}/discussion/drafts'
    assert catalog['canary_discussion_draft']['tool'].annotations.readOnlyHint


def test_the_cli_drafts_the_discussion_and_waits_for_it(drafting, monkeypatch, capsys):
    from canary import cli, command_client
    client, replies, _ = drafting
    transport = client._transport
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=transport, **kwargs))
    monkeypatch.setattr(command_client, 'DRAFT_POLL_SECONDS', 0.01)
    replies.append(reply(['/answer/executive_summary/0']))
    assert cli.main(['discussion', 'review', '--draft']) == 0
    captured = capsys.readouterr()
    found = json.loads(captured.out)
    assert found['status'] == 'complete' and found['entry'] and 'can take several minutes' in captured.err
    assert cli.main(['discussion', 'review', '--read', found['id']]) == 0
    assert json.loads(capsys.readouterr().out) == found
