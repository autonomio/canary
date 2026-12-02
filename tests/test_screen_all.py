import json

import pytest

from canary import cli, coverage_protocol, coverage_runtime, methods, research_spec, research_tools
from canary.candidate_index import CandidateIndex
from test_api_contract import api
from test_coverage_evidence_ui import run_dashboard
from test_coverage_runtime import work


def test_screen_all_is_declared_for_public_and_local_libraries():
    question = {'question': 'Which protocol measures a switching interval?'}
    public = research_spec.compile_mapping(dict(question, retrieval={'selection': 'screen_all'}))
    assert research_spec.verify_compiled(public)['resolved']['retrieval']['selection'] == 'screen_all'
    local = dict(question, retrieval={'selection': 'screen_all', 'corpus': 'local_text', 'local_text': {'directory': '/library'}})
    assert research_spec.compile_mapping(local)['resolved']['retrieval']['selection'] == 'screen_all'
    with pytest.raises(research_spec.CompileError, match='screen_all'):
        research_spec.compile_mapping(dict(question, retrieval={'selection': 'everything'}))


def test_cli_requests_screen_all_over_the_api(api, monkeypatch):
    server, client, _ = api
    monkeypatch.setenv('CANARY_RUNS_PORT', str(server.server_port))
    assert cli.main(['ask', 'Which protocol?', '--screen-all']) == 0
    resolved = client.get('/api/runs/synthetic/bundle').raise_for_status().json()['bundle']['specification']['resolved']
    assert resolved['retrieval']['selection'] == 'screen_all'
    with pytest.raises(SystemExit):
        cli.main(['ask', 'Which protocol?', '--screen-all', '--citation-graph'])


def test_the_prompt_asks_for_every_record_only_in_screen_all_mode():
    prompt = coverage_protocol.research_prompt('Q?', 'tools', 2, screen_all=True)
    assert 'Run tools unscreened' in prompt and 'The paper target does not end screening' in prompt
    assert "method:'screen_all'" in prompt and "method:'coverage'" not in prompt and 'Choose batches' not in prompt
    assert 'Screen every record in index order; order acquisition of included records by coverage-guided' in prompt
    default = coverage_protocol.research_prompt('Q?', 'tools', 2)
    assert 'unscreened' not in default and "method:'coverage'" in default and 'Choose batches by coverage-guided' in default
    assert 'ended_by' in coverage_protocol.research_prompt('Q?', 'tools', 2)


def frozen(workspace, decisions, *, method='screen-all', minimum=2):
    with CandidateIndex(workspace) as index:
        index.add_page([work(f'W{n}') for n in range(1, 7)], 'q1', 1)
    coverage_runtime.write(workspace / 'run.json', {'status': 'researching', 'kind': 'question',
                                                    'selection_method': method, 'minimum_papers': minimum})
    coverage_runtime.write(workspace / 'selection.json', {'method': 'screen_all', 'decisions': decisions})


def test_screening_continues_past_the_paper_target_until_every_record_has_a_decision(tmp_path):
    decisions = [dict(work_id=f'W{n}', decision='include') for n in (1, 2, 3)] + [dict(work_id='W4', decision='defer')]
    frozen(tmp_path, decisions)
    row = {'bundle': str(tmp_path), 'status': 'researching'}
    listed = research_tools.execute(row, 'unscreened', {'limit': 1}, tmp_path)
    assert (listed['screened'], listed['deferred'], listed['remaining']) == (3, 1, 2)
    assert [record['id'] for record in listed['records']] == ['W5']
    with pytest.raises(ValueError, match='2 records without a screening decision'):
        research_tools.execute(row, 'finalize', {}, tmp_path)
    coverage_runtime.write(tmp_path / 'run.json', {'status': 'researching', 'kind': 'question',
                                                   'selection_method': 'coverage-guided', 'minimum_papers': 2})
    with pytest.raises(ValueError, match='investigation.json is not available'):
        research_tools.execute(row, 'finalize', {}, tmp_path)


def test_a_budget_stop_mid_screening_resumes_from_the_first_record_without_a_decision(tmp_path):
    decisions = [dict(work_id=f'W{n}', decision='exclude', reason='Off topic.') for n in (1, 2, 3)]
    frozen(tmp_path, decisions)
    hold = {'role': 'research', 'round': None, 'paused_at': '2026-12-02T10:00:00+00:00', 'native_error': {'code': 'usage'}}
    coverage_runtime.write(tmp_path / 'research-receipt.json', {'capacity_hold': hold, 'capacity_exhaustions': [hold]})
    row = {'bundle': str(tmp_path), 'status': 'researching'}
    assert [r['id'] for r in research_tools.execute(row, 'unscreened', {}, tmp_path)['records']] == ['W4', 'W5', 'W6']
    stopped = methods.with_history(methods.report(dict(paper_selection=dict(
        selection=json.loads((tmp_path / 'selection.json').read_text()), reviewed_papers=[])), tmp_path), [])
    texts = {e['label']: e['text'] for s in stopped['sections'] if s['title'] == 'Record flow' for e in s['entries']}
    assert texts['Selection method'].startswith('Requested: screen every retrieved record\nRecorded by the research session: screen every retrieved record')
    assert texts['What ended the work'].startswith('Work stopped when model usage ran out.')
    assert 'Remaining: 3 retrieved records awaiting screening' in texts['What ended the work']

    resumed = decisions + [dict(work_id=f'W{n}', decision='exclude', reason='Off topic.') for n in (4, 5, 6)]
    coverage_runtime.write(tmp_path / 'selection.json', {'method': 'screen_all', 'decisions': resumed, 'ended_by': 'complete'})
    coverage_runtime.write(tmp_path / 'research-receipt.json', {'capacity_hold': None, 'capacity_exhaustions': [hold]})
    assert research_tools.execute(row, 'unscreened', {}, tmp_path)['remaining'] == 0
    finished = methods.with_history(methods.report(dict(paper_selection=dict(
        selection=dict(method='screen_all', decisions=resumed, ended_by='complete'), reviewed_papers=[])), tmp_path), [])
    assert finished['flow']['method'] == dict(requested='screen-all', recorded='screen_all', ended_by='complete',
                                              stopping_reason=None, interrupted=None, budget_stops=1)
    texts = {e['label']: e['text'] for s in finished['sections'] if s['title'] == 'Record flow' for e in s['entries']}
    assert texts['Selection method'].endswith('Resumed after 1 stop for model usage.')
    assert texts['What ended the work'].startswith('Every record that could be screened was screened.\nRemaining: 0 retrieved')


def test_a_budget_stop_lets_screen_all_finalize_with_records_left(tmp_path):
    frozen(tmp_path, [dict(work_id='W1', decision='include')])
    coverage_runtime.write(tmp_path / 'selection.json', {'decisions': [dict(work_id='W1', decision='include')],
                                                         'ended_by': 'budget', 'stopping_reason': 'Usage ran out.'})
    row = {'bundle': str(tmp_path), 'status': 'researching'}
    with pytest.raises(ValueError, match='investigation.json is not available'):
        research_tools.execute(row, 'finalize', {}, tmp_path)


def test_dashboard_launches_screen_all_and_names_it(tmp_path):
    run_dashboard(tmp_path, {}, r'''
const launch=buildLaunch({mode:"question",q:"Which protocol?",selection:"screen_all"});
assert.deepEqual(launch.spec,{question:"Which protocol?",retrieval:{selection:"screen_all"}});
assert.throws(()=>buildLaunch({mode:"cycle",q:"Which protocol?",selection:"screen_all"}),/question research/);
assert.match(compiledLaunchHtml({resolved:{retrieval:{selection:"screen_all",target_papers:50},research:{},audit:{}}}),/Screen every record/);
''')


def test_a_malformed_selection_file_does_not_bypass_the_screen_all_check(tmp_path):
    frozen(tmp_path, [])
    coverage_runtime.write(tmp_path / 'selection.json', ['not a selection'])
    with pytest.raises(ValueError, match='6 records without a screening decision'):
        research_tools.execute({'bundle': str(tmp_path), 'status': 'researching'}, 'finalize', {}, tmp_path)


def test_run_completion_and_finalize_share_one_screen_all_check(tmp_path):
    from canary.record_flow import screening_gap
    frozen(tmp_path, [dict(work_id='W1', decision='include'), dict(work_id='W2', decision='defer')])
    assert screening_gap(tmp_path) == 4
    coverage_runtime.write(tmp_path / 'selection.json', {'decisions': [], 'ended_by': 'time'})
    assert screening_gap(tmp_path) == 0
    frozen(tmp_path, [], method='coverage-guided')
    assert screening_gap(tmp_path) == 0


def test_an_incomplete_screen_all_run_stays_partial_through_finalization(tmp_path):
    frozen(tmp_path, [dict(work_id='W1', decision='include')])
    verified = dict(independent_audit={}, accounting=dict(minimum_met=True, scarcity_statement=None), verification={}, claims=[])
    manifest = coverage_runtime.read(tmp_path / 'run.json')
    coverage_runtime.record_verified_result(tmp_path, dict(verified), manifest)
    assert manifest['status'] == 'partial' and manifest['screen_all_incomplete']['unscreened'] == 5
    continued = tmp_path / 'continued'
    continued.mkdir()
    coverage_runtime.record_verified_result(continued, dict(verified), manifest)
    assert manifest['status'] == 'partial' and manifest['screen_all_incomplete']['unscreened'] == 5


def test_dashboard_offers_screen_all_for_local_libraries(tmp_path):
    run_dashboard(tmp_path, {}, r'''
const local=buildLaunch({mode:"question",q:"Which protocol?",corpus:"local_text",directory:"/library",selection:"screen_all"});
assert.equal(local.spec.retrieval.selection,"screen_all");
assert.equal(local.spec.retrieval.corpus,"local_text");
''')
