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


def test_the_dashboard_shows_a_draft_as_proposed_not_checked_beside_what_it_draws_on(tmp_path):
    from test_certainty import entry, graph, rating
    from test_coverage_evidence_ui import run_dashboard
    from canary import certainty
    drafted = discussion_draft.proposal(reply(['/answer/executive_summary/0', 'e1', '/answer/claims/0']))
    entries = [entry('e1', rating()), entry('p1', drafted)]
    rated = certainty.review(graph(), entries)
    rated['discussion'] = discussion.review(entries, rated, {'studies': []}, {}, None)
    assert [p['entry_id'] for p in rated['discussion']['proposals']] == ['p1'] and rated['discussion']['current'] == []
    run_dashboard(tmp_path, graph(binding_issues=[], studies=[]), 'S.selected="k";S.certainty.k=' + json.dumps(rated) + r''';
let panel=evidenceSummaryHtml(S.certainty.k, graph);
assert.match(panel,/No interpretation or implications decided/);
assert.match(panel,/<p class="discussion-flag">Proposed, not checked<\/p><p class="hint">software Canary \(gpt-6\.1-sol \(xhigh\), prompt canary:discussion-draft:/);
assert.match(panel,/Draws on 3 recorded items<\/summary><ul><li>Summary paragraph 1: Pain fell\.<\/li><li>Certainty of Pain: Low \(entry e1\)<\/li><li>Claim C1: /);
assert.match(panel,/data-discussion="accept" data-entry="p1">Accept<\/button><button type="button" class="btn small" data-discussion="edit" data-entry="p1">Edit<\/button><button type="button" class="btn small" data-discussion="reject" data-entry="p1">Reject/);
assert.doesNotMatch(panel,/data-discussion="draft"/);
assert.match(panel,/data-discussion="write">Write it yourself/);
assert.doesNotMatch(panel,/Draft the discussion/);
assert.doesNotMatch(panel,/Read discussion-input|Persist /);
S.discussionDrafts.k={id:"x",status:"failed",error:"The draft was not proposed. The interpretation cites E9, which the input does not contain."};
panel=evidenceSummaryHtml(S.certainty.k, graph);
assert.match(panel,/role="alert">The draft was not made\. The draft was not proposed\. The interpretation cites E9/);
S.certainty.k.discussion.proposals=[];
S.discussionDrafts.k={id:"x",status:"pending"};
panel=evidenceSummaryHtml(S.certainty.k, graph);
assert.match(panel,/Drafting the discussion\. The model session can take several minutes/);
assert.doesNotMatch(panel,/data-discussion="draft"/);
delete S.discussionDrafts.k;
assert.match(evidenceSummaryHtml(S.certainty.k, graph),/data-discussion="draft">Draft the discussion/);
assert.match(discussionFormHtml(S.certainty.k.discussion.current[0] || {}, "reject"),/Why reject it/);
''')


def decide(client, proposal, status, last, **changes):
    decided = dict(proposal['decision'], status=status, decided_by=PERSON, judgement='rejected' if status == 'rejected' else 'decided',
                   reason={'accepted': 'Accepted as drafted.', 'modified': 'Edited.', 'rejected': 'It overstates the benefit.'}[status])
    decided['discussion'] = dict(decided['discussion'], **changes)
    return client.post('/api/runs/review/review-decisions', json={'request_id': 'decide-' + status, 'expected_last_entry': last,
                                                                  'replaces': proposal['id'], 'decision': decided})


def drafted(client, replies):
    replies.append(reply(['/answer/executive_summary/0']))
    found = finish(client, client.post('/api/runs/review/discussion/drafts', json={}).json())
    edition = client.get('/api/runs/review/review-decisions').json()
    return next(e for e in edition['entries'] if e['id'] == found['entry']), edition['last_entry']


def checklist(client):
    return {f"{i['id']}:{n}": e for i in client.get('/api/runs/review/prisma/checklist').json()['items']
            for n, e in enumerate(i['elements'], 1)}


@pytest.mark.parametrize('status', ['accepted', 'modified'])
def test_a_person_s_decision_answers_items_23_and_abstract_10_and_keeps_the_proposal(drafting, status):
    client, replies, _ = drafting
    proposal, last = drafted(client, replies)
    assert {checklist(client)[k]['status'] for k in ('23a:1', '23d:1', '23d:2', 'abstract-10:1')} == {'missing'}
    changes = {'implications': dict(proposal['decision']['discussion']['implications'], policy='Guidelines could mention it.')} \
        if status == 'modified' else {}
    saved = decide(client, proposal, status, last, **changes)
    assert saved.status_code == 200, saved.json()
    found = checklist(client)
    for key in ('23a:1', '23d:1', '23d:2', 'abstract-10:1'):
        assert found[key]['passages'][-1]['supplier'] == 'author'
        assert found[key]['passages'][-1]['evidence'] == [saved.json()['last_entry']]
    assert found['23a:1']['status'] == 'partial' and found['abstract-10:1']['status'] == 'complete'
    assert found['abstract-10:1']['passages'][-1]['text'].splitlines() == [
        'The trials suggest a small benefit.', 'Implications for practice: Consider it alongside standard care.',
        *(['Implications for policy: Guidelines could mention it.'] if status == 'modified' else []),
        'Implications for future research: Larger trials are needed.']
    rated = client.get('/api/runs/review/certainty').json()['discussion']
    assert [e['status'] for e in rated['current']] == [status] and rated['current'][0]['decided_by']['name'] == 'A. Lee'
    assert [e['entry_id'] for e in rated['earlier']] == [proposal['id']] and rated['proposals'] == []


def test_rejecting_the_draft_leaves_the_discussion_unanswered(drafting):
    client, replies, _ = drafting
    proposal, last = drafted(client, replies)
    assert decide(client, proposal, 'rejected', last).status_code == 200
    found = checklist(client)
    assert {found[k]['status'] for k in ('23a:1', '23d:1', '23d:2', 'abstract-10:1')} == {'missing'}
    rated = client.get('/api/runs/review/certainty').json()['discussion']
    assert rated['current'] == [] and rated['proposals'] == [] and [e['status'] for e in rated['earlier']] == ['proposed', 'rejected']


def test_a_rating_recorded_after_the_discussion_was_decided_flags_it_and_abstract_10(drafting):
    from test_certainty import rating
    client, replies, _ = drafting
    before = client.post('/api/runs/review/review-decisions', json={'request_id': 'rating-before', 'expected_last_entry': 'initial',
                                                                    'decision': rating('Y1')}).json()['last_entry']
    proposal, last = drafted(client, replies)
    decided = decide(client, proposal, 'accepted', last).json()['last_entry']
    assert before != decided
    rated = client.get('/api/runs/review/certainty').json()['discussion']
    assert rated['look_again'] == [] and rated['changed_inputs'] == []
    assert checklist(client)['abstract-10:1']['status'] == 'complete'
    after = client.post('/api/runs/review/review-decisions', json={'request_id': 'rating-after', 'expected_last_entry': decided,
                                                                   'decision': rating('Y1', level='Very low'), }).json()['last_entry']
    rated = client.get('/api/runs/review/certainty').json()['discussion']
    reason = f'The certainty rating Y1 was recorded after the discussion draft was written (entry {after[:12]}).'
    assert f'The discussion was recorded before this changed: {reason}' in rated['look_again']
    assert rated['changed_inputs'] == [after]
    found = checklist(client)['abstract-10:1']
    assert found['status'] == 'partial'
    assert found['passages'][-1]['supplier'] == 'run' and found['passages'][-1]['evidence'] == [after]
    assert reason in found['passages'][-1]['text']
    report = client.get('/api/runs/review/prisma/checklist').json()
    assert not [link for link in report['links']['unresolved'] if link['item'] == 'abstract-10']


@pytest.mark.parametrize('damaged, reason', [
    ({'implications': {'practice': None, 'policy': None, 'research': None, 'cites': {'/secret/path': True}}},
     'The draft does not have the required shape at $.implications.cites'),
    ({'implications': {'practice': None, 'policy': None, 'research': None, 'cites': 'NOT-IN-INPUT'}},
     'The draft does not have the required shape at $.implications.cites'),
    ({'limitations': [{'kind': 'evidence', 'text': '  ', 'impact': 'This doubles the effect.', 'cites': ['E1']}]},
     'Limitation 1 has no text though it states an impact.'),
    ({'limitations': [{'text': 'No kind.', 'impact': None, 'cites': ['E1']}]}, 'The draft does not have the required shape at $.limitations[0]'),
    ({'implications': {'practice': None, 'policy': None, 'research': None}}, 'The draft does not have the required shape at $.implications'),
    ({'interpretation': {'text': 'x', 'cites': [5]}}, 'The draft does not have the required shape at $.interpretation.cites[0]')])
def test_a_draft_with_a_part_that_would_be_lost_or_misread_is_refused(damaged, reason):
    response = dict(reply(['E1']), **damaged)
    found = discussion_draft.problem(response, {'E1'})
    assert found is not None and found.startswith(reason), found


def test_a_draft_finishing_after_a_person_decided_or_meeting_a_newer_edition_is_not_proposed(drafting, monkeypatch):
    from test_certainty import noted
    client, replies, _ = drafting
    original = discussion_draft.engine.scientific_session

    def meanwhile(*args, **kwargs):
        last = client.get('/api/runs/review/review-decisions').json()['last_entry']
        client.post('/api/runs/review/review-decisions', json={'request_id': 'written', 'expected_last_entry': last,
                                                              'decision': noted()})
        return original(*args, **kwargs)
    monkeypatch.setattr(discussion_draft.engine, 'scientific_session', meanwhile)
    replies.append(reply(['/answer/executive_summary/0']))
    found = finish(client, client.post('/api/runs/review/discussion/drafts', json={}).json())
    assert found['status'] == 'failed' and found['error'].startswith('A person decided the discussion while this draft')
    assert [e['decision']['status'] for e in client.get('/api/runs/review/review-decisions').json()['entries']] == ['accepted']

    monkeypatch.setattr(discussion_draft.engine, 'scientific_session', original)

    def conflict(*args, **kwargs):
        raise discussion_draft.review_history.ReviewConflict('A newer review edition exists.')
    monkeypatch.setattr(discussion_draft.review_history, 'append', conflict)
    replies.append(reply(['/answer/executive_summary/0']))
    found = finish(client, client.post('/api/runs/review/discussion/drafts', json={}).json())
    assert found['status'] == 'failed' and found['error'].startswith('A newer edition was recorded while this draft was being saved')


def test_accepting_a_draft_that_resolves_the_written_discussion_leaves_one_current_entry(drafting):
    from test_certainty import noted
    client, replies, _ = drafting
    written = client.post('/api/runs/review/review-decisions', json={'request_id': 'w', 'expected_last_entry': 'initial',
                                                                     'decision': noted()}).json()['last_entry']
    proposal, last = drafted(client, replies)
    resolution = {'resolves': [written], 'how': 'Replaced by this discussion, decided from the panel.'}
    assert decide(client, proposal, 'accepted', last, resolution=resolution).status_code == 200
    rated = client.get('/api/runs/review/certainty').json()['discussion']
    assert [e['status'] for e in rated['current']] == ['accepted'] and not rated['disputed'] and rated['proposals'] == []
    assert checklist(client)['abstract-10:1']['status'] == 'complete'


def test_a_rejected_rating_or_assessment_does_not_flag_the_discussion():
    from test_certainty import entry, graph, noted, rating
    from canary import certainty
    rejected = dict(rating('Y1'), status='rejected')
    entries = [entry('d1', noted()), entry('r1', rejected), entry('p1', dict(rating('Y1'), status='proposed', decided_by=None,
                                                                              proposed_by=discussion_draft.proposal(reply(['E1']))['proposed_by']))]
    rated = certainty.review(graph(), entries)
    found = discussion.review(entries, rated, {'studies': []}, {}, None)
    assert found['changed_inputs'] == [] and found['look_again'] == []


def test_the_dashboard_edit_keeps_each_limitation_s_own_cites_and_a_written_discussion_replaces_the_open_draft(tmp_path):
    from test_certainty import entry, graph
    from test_coverage_evidence_ui import run_dashboard
    from canary import certainty
    drafted_reply = reply(['/answer/claims/0'], limitations=[
        {'kind': 'evidence', 'text': 'First.', 'impact': None, 'cites': ['/answer/claims/0']},
        {'kind': 'review', 'text': 'Second.', 'impact': None, 'cites': ['/answer/claims/1']}])
    entries = [entry('w1', dict(discussion_draft.proposal(drafted_reply), status='accepted', decided_by=PERSON, proposed_by=None)),
               entry('p1', discussion_draft.proposal(drafted_reply))]
    rated = certainty.review(graph(), entries)
    rated['discussion'] = discussion.review(entries, rated, {'studies': []}, {}, None)
    run_dashboard(tmp_path, graph(binding_issues=[], studies=[]), 'S.selected="k";S.certainty.k=' + json.dumps(rated) + r''';
global.localStorage={getItem:()=>null,setItem(){}};
const field=v=>({value:v,focus(){}});
const row=(original,kind,text)=>({dataset:original==null?{}:{original:String(original)},
  querySelector:s=>s==="[name=kind]"?{value:kind}:s==="[name=limit-text]"?{value:text}:{value:""}});
function form(mode, entry, rows) {
  return {dataset:{mode, ...(entry ? {entry} : {})}, elements:{name:field("A. Lee"), role:field("author"),
    interpretation:field("Edited."), practice:field("P."), policy:field(""), research:field("")},
    querySelector:()=>({textContent:""}), querySelectorAll:()=>rows};
}
const edited=discussionDecision(form("edit","p1",[row(1,"review","Second, reworded.")]),"k");
assert.deepEqual(edited.decision.discussion.limitations.map(l=>[l.text,l.cites]), [["Second, reworded.",["/answer/claims/1"]]]);
assert.deepEqual(edited.decision.evidence, ["/answer/claims/0","/answer/claims/1"]);
assert.equal(edited.replaces,"p1");
assert.deepEqual(edited.decision.discussion.resolution.resolves, ["w1"]);
const added=discussionDecision(form("edit","p1",[row(null,"evidence","New.")]),"k");
assert.deepEqual(added.decision.discussion.limitations[0].cites, undefined);
const written=discussionDecision(form("write",null,[]),"k");
assert.equal(written.replaces,"p1");
assert.equal(written.decision.status,"modified");
assert.deepEqual(written.decision.evidence,["Author statement"]);
assert.equal(written.decision.proposed_by,null);
const rejected=discussionDecision({...form("reject","p1",[]), elements:{...form("reject","p1",[]).elements, reason:field("Too strong.")}},"k");
assert.equal(rejected.decision.discussion.resolution,null);
assert.equal(rejected.replaces,"p1");
''')


def test_a_draft_whose_material_changes_while_it_is_written_is_not_proposed(drafting, monkeypatch):
    client, replies, _ = drafting
    original, reads = discussion_draft.inputs, []

    def changing(view, rated):
        found = original(view, rated)
        reads.append(found)
        if len(reads) > 1:
            found = dict(found, certainty=[{'id': 'E-new', 'outcome': 'Pain', 'rating': {'level': 'Low'}}])
        return found
    monkeypatch.setattr(discussion_draft, 'inputs', changing)
    replies.append(reply(['/answer/executive_summary/0']))
    found = finish(client, client.post('/api/runs/review/discussion/drafts', json={}).json())
    assert len(reads) == 2
    assert found['status'] == 'failed' and found['error'].startswith('The ratings, assessments or limitations it draws on changed')
    assert client.get('/api/runs/review/review-decisions').json()['entries'] == []


def test_accepting_a_draft_after_its_ratings_changed_flags_the_discussion(drafting):
    from test_certainty import rating
    client, replies, _ = drafting
    proposal, last = drafted(client, replies)
    changed = client.post('/api/runs/review/review-decisions', json={'request_id': 'rated', 'expected_last_entry': last,
                                                                    'decision': rating('Y1')}).json()['last_entry']
    assert decide(client, proposal, 'accepted', changed).status_code == 200
    rated = client.get('/api/runs/review/certainty').json()['discussion']
    assert rated['changed_inputs'] == [changed]
    assert rated['look_again'] == [f'The discussion was recorded before this changed: The certainty rating Y1 was recorded '
                                   f'after the discussion draft was written (entry {changed[:12]}).']
    assert checklist(client)['abstract-10:1']['status'] == 'partial'


def test_implications_that_state_nothing_cite_nothing(tmp_path):
    from test_certainty import entry, graph
    from test_coverage_evidence_ui import run_dashboard
    from canary import certainty
    silent = reply(['/answer/claims/0'])
    silent['implications'] = {'practice': None, 'policy': ' ', 'research': None, 'cites': ['/answer/claims/9']}
    decision = discussion_draft.proposal(silent)
    assert decision['discussion']['implications']['cites'] == [] and '/answer/claims/9' not in decision['evidence']
    drafted_reply = reply(['/answer/claims/0'])
    drafted_reply['implications']['cites'] = ['/answer/claims/9']
    entries = [entry('p1', discussion_draft.proposal(drafted_reply))]
    rated = certainty.review(graph(), entries)
    rated['discussion'] = discussion.review(entries, rated, {'studies': []}, {}, None)
    run_dashboard(tmp_path, graph(binding_issues=[], studies=[]), 'S.selected="k";S.certainty.k=' + json.dumps(rated) + r''';
global.localStorage={getItem:()=>null,setItem(){}};
const field=v=>({value:v,focus(){}});
const form={dataset:{mode:"edit",entry:"p1"}, elements:{name:field("A. Lee"), role:field("author"), interpretation:field("Kept."),
  practice:field(""), policy:field(" "), research:field("")}, querySelector:()=>({textContent:""}), querySelectorAll:()=>[]};
const edited=discussionDecision(form,"k");
assert.deepEqual(edited.decision.discussion.implications, {practice:null, policy:null, research:null});
assert.ok(!edited.decision.evidence.includes("/answer/claims/9"));
assert.deepEqual(edited.decision.evidence, ["/answer/claims/0"]);
''')


def test_decided_bias_assessments_are_citable_material_and_a_change_to_one_is_seen(tmp_path):
    def entry(identifier, overall, counts=True):
        return {'entry_id': identifier, 'counts_as_review_assessment': counts, 'study_id': 'S1', 'level': 'study',
                'method': {'name': 'RoB 2'}, 'overall': {'judgement': {'text': overall}},
                'domains': [{'name': 'Randomisation', 'judgement': {'text': overall}}, 'malformed']}
    rated = {'syntheses': [], 'discussion': {'limitations': {'evidence': [], 'review': []}},
             'assessments': {'studies': [{'study_id': 'S1', 'assessments': [{'current': [entry('B1', 'Low'), entry('B2', 'High', False)]}]},
                                         'malformed', {'assessments': ['malformed', {'current': ['malformed']}]}]}}
    material = discussion_draft.inputs({}, rated)
    assert material['bias'] == [{'id': 'B1', 'study_id': 'S1', 'level': 'study', 'method': 'RoB 2', 'overall': 'Low',
                                 'domains': [{'name': 'Randomisation', 'judgement': 'Low'}]}]
    assert 'B1' in discussion_draft.citable(material) and 'B2' not in discussion_draft.citable(material)
    changed = json.loads(json.dumps(rated))
    changed['assessments']['studies'][0]['assessments'][0]['current'][0]['overall']['judgement']['text'] = 'Some concerns'
    assert discussion_draft.inputs({}, changed) != material
    assert discussion_draft.inputs({}, {'syntheses': [], 'discussion': {}})['bias'] == []
