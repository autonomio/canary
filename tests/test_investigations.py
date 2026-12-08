import json

import jsonschema
import pytest

from canary import api_contract, investigations, mcp_server, review_decisions, runs
from test_compact_bundle import prepared
from test_review_decisions_api import review_client  # noqa: F401

PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}
SOFTWARE = {'kind': 'software', 'name': 'Canary', 'model_version': 'm', 'prompt_reference': 'p'}
COMMON = {'synthesis_id': 'Y1', 'pre_specified': True, 'interpretation': 'Observational; may be confounded.', 'software': None,
          'resolution': None}
SUBGROUP = dict(COMMON, kind='subgroup', name='Age', factor='Age', variable_level='study',
                expected_direction='A larger effect in younger children.', comparison='Chi-squared test for subgroup differences',
                interaction_p='0.04', subgroups=[
                    {'level': 'Under 12', 'study_ids': ['S1', 'S2'], 'estimate': 'RR 1.30', 'interval': '1.10 to 1.54',
                     'heterogeneity': 'I² 0%'},
                    {'level': '12 and over', 'study_ids': ['S3'], 'estimate': 'RR 1.05', 'interval': '0.90 to 1.22',
                     'heterogeneity': None}])
REGRESSION = dict(COMMON, kind='meta_regression', name='Dose', factor='Dose', variable_level='study', expected_direction='Larger at higher doses.',
                  comparison='Wald test', study_ids=['S1', 'S2', 'S3'],
                  terms=[{'term': 'dose', 'estimate': '0.02', 'precision': 'SE 0.01', 'p': '0.04'}])
SENSITIVITY = dict(COMMON, kind='sensitivity', name='Low risk of bias only', pre_specified=False,
                   change='Excluding studies at high risk of bias', result='RR 1.18 (1.02 to 1.37)',
                   robustness='The pooled estimate barely moved.', explores_missing_results=False)
FUNNEL = dict(COMMON, kind='funnel_plot', name='Funnel', figure='Supplement, Figure S3', effect_estimate='log RR',
              precision_measure='Standard error', contours=None)
EGGER = dict(COMMON, kind='asymmetry_test', name='Egger', test="Egger's test", p='0.21', statistic=None)
NOT_DONE = dict(COMMON, kind='not_done', name='Small-study effects', covers='small_study_effects',
                reason='Fewer than ten studies.')


def decision(found, subject=None, status='accepted', **changes):
    subject = subject or f"investigation:{found['synthesis_id']}:{investigations.slug(found['name'])}"
    return dict({'subject': investigations.subject(found['synthesis_id'], subject.split(':')[-1]), 'subject_id': subject,
                 'judgement': found['kind'], 'status': status, 'reason': 'Recorded by the review team.',
                 'evidence': ['Analysis output'], 'proposed_by': None, 'decided_by': PERSON, 'checked_by': None,
                 'investigation': found}, **changes)


def entries(*rows):
    return [dict(id=f'e{n}', replaces=replaces, recorded_at='2026-12-08T10:00:00+00:00', decision=found)
            for n, (found, replaces) in enumerate(rows, 1)]


def test_each_kind_is_recorded_with_its_own_fields_and_a_person_decides_it():
    for found in (SUBGROUP, REGRESSION, SENSITIVITY, FUNNEL, EGGER, NOT_DONE):
        review_decisions.validate(decision(found))
    review_decisions.validate(decision(SUBGROUP, status='proposed', decided_by=None, proposed_by=SOFTWARE))
    for found, subject, problem in (
            ({**SUBGROUP, 'subgroups': []}, None, r'\$\.subgroups'),
            ({**SENSITIVITY, 'factor': 'Age'}, None, 'Additional properties'),
            ({k: v for k, v in FUNNEL.items() if k != 'figure'}, None, "'figure' is a required property"),
            ({**SUBGROUP, 'kind': 'forest_plot'}, None, 'An investigation is one of'),
            (SUBGROUP, 'investigation:Y2:age', 'names a different synthesis'),
            (SUBGROUP, 'investigation:Y1', 'investigation:SYNTHESIS:ANALYSIS')):
        with pytest.raises(ValueError, match=problem):
            review_decisions.validate(decision(found, subject))
    with pytest.raises(ValueError, match='Software may only propose'):
        review_decisions.validate(decision(SUBGROUP, decided_by=SOFTWARE))


def test_a_correction_keeps_the_original_and_different_standing_entries_disagree():
    corrected = dict(SUBGROUP, subgroups=[dict(SUBGROUP['subgroups'][0], estimate='RR 1.28'), SUBGROUP['subgroups'][1]])
    found = investigations.review({'syntheses': [{'id': 'Y1', 'outcome': 'Eradication'}, {'id': 'Y2'}]}, entries(
        (decision(SUBGROUP), None),
        (decision(corrected, status='modified'), 'e1'),
        (decision(SENSITIVITY), None),
        (decision(dict(SENSITIVITY, result='RR 1.40'), decided_by=dict(PERSON, name='B. Ortiz')), None),
        (decision(dict(EGGER, synthesis_id='Y9')), None)))
    age, robust = found['syntheses'][0]['analyses']
    assert [e['subgroups'][0]['estimate'] for e in age['current']] == ['RR 1.28']
    assert [e['subgroups'][0]['estimate'] for e in age['earlier']] == ['RR 1.30'] and not age['disputed']
    assert robust['disputed'] and len(robust['current']) == 2
    assert found['syntheses'][1]['analyses'] == [] and [a['subject_id'] for a in found['unattached']] == ['investigation:Y9:egger']
    assert found['counts'] == {'analyses': 2, 'disputed': 1, 'proposals_not_checked': 0}


def test_an_analysis_id_is_its_name_in_lower_case_words():
    assert [investigations.slug(n) for n in ('Age (years)', 'Größe ≥ 2', '  ', 'x' * 80)] == ['age-years', 'größe-ge-2', '', 'x' * 80]


def test_the_api_cli_and_mcp_read_the_recorded_analyses(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    import httpx
    from canary import cli, command_client
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    saved = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'r1', 'expected_last_entry': 'initial', 'interface': 'file_import', 'decision': decision(SUBGROUP)})
    assert saved.status_code == 200, saved.json()
    body = client.get('/api/runs/review/investigations').json()
    jsonschema.validate(body, {'$ref': '#/components/schemas/ReviewInvestigations', 'components': {'schemas': api_contract.schemas()}})
    assert [a['subject_id'] for a in body['unattached']] == ['investigation:Y1:age']
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=httpx.MockTransport(dispatch), **kwargs))
    assert cli.main(['investigations', 'review']) == 0
    assert json.loads(capsys.readouterr().out) == body
    tool = mcp_server.tool_catalog(api_contract.document())['canary_review_investigations']
    assert tool['path'] == '/api/runs/{key}/investigations' and tool['tool'].annotations.readOnlyHint


def adopted(tmp_path, registry):
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)


def importing(client, kind, text, request_id='i1', last=None, **extra):
    last = last or client.get('/api/runs/review/review-decisions').json()['last_entry']
    return client.post('/api/runs/review/investigations/import', json=dict({
        'request_id': request_id, 'expected_last_entry': last, 'by': {'name': 'A. Lee', 'role': 'author'},
        'interface': 'dashboard', 'synthesis_id': 'Y1', 'kind': kind, 'csv': text, 'file_name': kind + '.csv'}, **extra))


def current(client, analysis_id):
    found = client.get('/api/runs/review/investigations').json()['unattached']
    return next(a for a in found if a['analysis_id'] == analysis_id)


def test_a_sensitivity_export_saves_each_readable_row_and_reports_the_rest(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    body = importing(client, 'sensitivity', 'analysis,change,estimate,ci.lb,ci.ub,planned\n'
                     'Low risk,Excluding high risk of bias,RR 1.18,1.02,1.37,yes\n'
                     'Fixed,"Fixed-effect model, not random",RR 1.20,,,no\n'
                     'Broken,"Unclosed quote,RR 1.1,,,\n'
                     ',,RR 1.3,,,\n'
                     'Low risk,Again,RR 1.0,,,\n').json()
    assert [(r['row'], r['status']) for r in body['rows']] == [(2, 'saved'), (3, 'saved'), (4, 'invalid'), (5, 'invalid'), (6, 'invalid')]
    assert [r['error'] for r in body['rows'][2:]] == [
        "Line 4 cannot be read as a CSV line with the header's columns", 'Line 5 gives no change',
        'Line 6 repeats the analysis Low risk from line 2']
    assert body['saved'] == 2 and body['ignored_columns'] == []
    low = current(client, 'low-risk')['current'][0]
    assert (low['change'], low['result'], low['pre_specified'], low['kind']) == (
        'Excluding high risk of bias', 'RR 1.18 (1.02 to 1.37)', True, 'sensitivity')
    assert current(client, 'fixed')['current'][0]['pre_specified'] is False


def test_subgroup_rows_group_by_factor_and_rows_that_disagree_are_reported(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    body = importing(client, 'subgroup', 'factor,level,studies,estimate,se,i2,tau2,qmp,test,unused\n'
                     'Age,Young,S1;S2,0.3,0.1,40%,0.01,0.03,Q test,x\n'
                     'age,Old,S3,0.1,0.1,,,0.03,Q test,x\n'
                     'Age,young,S4,0.2,0.1,,,0.03,Q test,x\n'
                     'Sex,Girls,S1,0.2,0.1,,,0.5,,x\n'
                     'Sex,Boys,S2,0.1,0.1,,,0.04,,x\n', pre_specified=False).json()
    assert [r['status'] for r in body['rows']] == ['saved', 'saved', 'invalid', 'invalid', 'invalid']
    assert body['rows'][2]['error'] == 'Line 4 repeats the level young of Age from line 2'
    assert body['rows'][3]['error'] == 'Line 5 belongs to Sex, whose rows disagree on interaction p'
    assert body['ignored_columns'] == ['unused']
    age = current(client, 'age')['current'][0]
    assert (age['factor'], age['interaction_p'], age['comparison'], age['pre_specified']) == ('Age', '0.03', 'Q test', False)
    assert age['subgroups'] == [
        {'level': 'Young', 'study_ids': ['S1', 'S2'], 'estimate': '0.3', 'interval': 'SE 0.1', 'heterogeneity': 'I² 40%, τ² 0.01'},
        {'level': 'Old', 'study_ids': ['S3'], 'estimate': '0.1', 'interval': 'SE 0.1', 'heterogeneity': None}]


def test_a_metafor_model_is_one_analysis_and_a_re_import_is_a_new_version(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    metafor = '"","estimate","se","zval","pval","ci.lb","ci.ub"\n"intrcpt",0.1,0.05,2,0.04,0,0.2\n"dose",0.02,0.01,2,0.04,0,0.04\n'
    first = importing(client, 'meta_regression', metafor, factor='Dose').json()
    assert [r['status'] for r in first['rows']] == ['skipped', 'saved'] and first['ignored_columns'] == ['zval']
    dose = current(client, 'dose')['current'][0]
    assert (dose['factor'], dose['terms']) == ('Dose', [{'term': 'dose', 'estimate': '0.02', 'precision': '0 to 0.04', 'p': '0.04'}])
    again = importing(client, 'meta_regression', metafor.replace('0.02', '0.03'), request_id='i2', factor='Dose').json()
    assert [r['status'] for r in again['rows']] == ['skipped', 'replaced']
    dose = current(client, 'dose')
    assert [e['terms'][0]['estimate'] for e in dose['current']] == ['0.03'] and [e['terms'][0]['estimate'] for e in dose['earlier']] == ['0.02']
    clash = importing(client, 'subgroup', 'factor,level,estimate\nDose,High,0.1\n', request_id='i3').json()
    assert clash['rows'][0]['error'] == 'Line 2 names dose, already recorded as a meta-regression' and clash['saved'] == 0
    assert importing(client, 'subgroup', 'factor,level,estimate\nDose,High,0.1\n', request_id='i3', last='stale').status_code == 409


def test_the_cli_and_mcp_import_an_export(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    import httpx
    from canary import cli, command_client
    client, registry, _, dispatch = review_client
    adopted(tmp_path, registry)
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=httpx.MockTransport(dispatch), **kwargs))
    source = tmp_path / 'loo.csv'
    source.write_text('﻿change,result\nDropping S2,RR 1.2\n', encoding='utf-8')
    assert cli.main(['investigations', 'review', '--import', str(source), '--synthesis', 'Y1', '--kind', 'sensitivity',
                     '--by', 'A. Lee', '--role', 'author']) == 0
    assert json.loads(capsys.readouterr().out)['rows'][0]['status'] == 'saved'
    assert current(client, 'dropping-s2')['current'][0]['result'] == 'RR 1.2'
    tool = mcp_server.tool_catalog(api_contract.document())['canary_import_investigations']
    assert tool['path'] == '/api/runs/{key}/investigations/import' and not tool['tool'].annotations.readOnlyHint


def answers(*rows, graph=None):
    return investigations.checklist_answers(investigations.review(graph or {'syntheses': [{'id': 'Y1'}, {'id': 'Y2'}]}, entries(*rows)))


def test_every_rule_answers_an_element_of_the_checklist():
    from canary import prisma
    elements = {f"{i['id']}:{n}" for i in prisma.catalogue()['items'] for n in range(1, len(i['elements']) + 1)}
    assert set(investigations.RULES) <= elements


def test_complete_analyses_answer_their_elements_and_say_what_is_missing():
    found = answers((decision(SUBGROUP), None), (decision(REGRESSION), None), (decision(SENSITIVITY), None),
                    (decision(FUNNEL), None), (decision(EGGER), None))
    assert {k for k, (status, _) in found.items() if status == 'complete'} == set(investigations.RULES) - {'21:5', '13e:5', '20c:6'}
    assert found['20c:4'][1][0]['text'] == 'Y1 Age: Under 12 RR 1.30 (1.10 to 1.54); 12 and over RR 1.05 (0.90 to 1.22); interaction P 0.04.'
    assert found['13e:1'][1][0]['evidence'] == ['e1', 'e2']
    sparse = dict(SUBGROUP, pre_specified=None, expected_direction=None, comparison=None, interaction_p='<0.05',
                  subgroups=[dict(g, interval=None, study_ids=[]) for g in SUBGROUP['subgroups']])
    found = answers((decision(sparse), None), (decision(dict(EGGER, p='0.0004')), None))
    assert {k: status for k, (status, _) in found.items()} == {
        '13e:1': 'complete', '13e:2': 'partial', '13e:3': 'complete', '13e:4': 'partial', '13e:6': 'partial',
        '20c:1': 'complete', '20c:2': 'partial', '20c:3': 'complete', '20c:4': 'partial', '21:4': 'complete'}
    assert found['20c:4'][1][0]['text'].endswith("Not recorded: the exact interaction P; each subgroup's precision; each subgroup's heterogeneity.")
    assert answers((decision(dict(sparse, pre_specified=False)), None))['13e:2'][0] == 'complete'


def test_not_done_records_make_their_elements_inapplicable_only_when_every_synthesis_has_one():
    found = answers((decision(NOT_DONE), None))
    assert {k: v[0] for k, v in found.items()} == {'21:3': 'partial', '21:4': 'partial'}
    assert found['21:4'][1][0]['text'] == 'Y1: not done, because Fewer than ten studies.\nNothing is recorded for Y2.'
    found = answers((decision(NOT_DONE), None), (decision(dict(NOT_DONE, synthesis_id='Y2')), None))
    assert {k: v[0] for k, v in found.items()} == {'21:3': 'inapplicable', '21:4': 'inapplicable'}
    found = answers((decision(NOT_DONE), None), (decision(dict(EGGER, synthesis_id='Y2')), None))
    assert found['21:4'][0] == 'complete' and found['21:3'][0] == 'partial'


def test_conflicting_columns_and_missing_values_are_saved_as_not_reported_and_leave_the_checklist_partial(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    body = importing(client, 'subgroup', 'factor,level,studies,estimate,est,se,qmp\n'
                     'Age,Young,S1;S2,0.02,9.0,0.1,0.03\n'
                     'Age,Old,S3,,,0.1,0.03\n'
                     'Age,,S4,0.2,,0.1,0.03\n').json()
    assert [(r['status'], r['error']) for r in body['rows']] == [
        ('saved', 'Line 2 gives estimate as 0.02 and 9.0, recorded as not reported'),
        ('saved', 'Line 3 gives no estimate, recorded as not reported'),
        ('invalid', 'Line 4 gives no level')]
    age = current(client, 'age')['current'][0]
    assert [(g['level'], g['estimate']) for g in age['subgroups']] == [('Young', None), ('Old', None)]
    found = answers((decision(dict(SUBGROUP, subgroups=[dict(SUBGROUP['subgroups'][0], estimate=None), SUBGROUP['subgroups'][1]])), None))
    assert found['20c:1'][0] == 'partial'
    assert found['20c:1'][1][0]['text'].startswith('Y1 Age: Under 12 not reported (1.10 to 1.54); ')
    assert found['20c:1'][1][0]['text'].endswith('Not recorded: the estimate of Under 12.')
    assert found['20c:4'][0] == 'partial'
    sensitivity = answers((decision(dict(SENSITIVITY, result=None)), None))
    assert sensitivity['20d:1'][0] == 'partial' and 'result not reported' in sensitivity['20d:1'][1][0]['text']
    clash = importing(client, 'sensitivity', 'change,result,description\nExcluding high risk,RR 1.1,Leave one out\n', request_id='i2').json()
    assert clash['rows'][0]['error'] == 'Line 2 gives change as Excluding high risk and Leave one out'


def test_disagreeing_or_proposed_analyses_answer_nothing_complete():
    found = answers((decision(SENSITIVITY), None), (decision(dict(SENSITIVITY, result='RR 2'), decided_by=dict(PERSON, name='B')), None),
                    (decision(SUBGROUP, status='proposed', decided_by=None, proposed_by=SOFTWARE), None))
    assert {k: v[0] for k, v in found.items()} == {'13f:1': 'partial', '13f:2': 'partial', '20d:1': 'partial', '20d:2': 'partial'}
    assert 'the current entries disagree' in found['20d:1'][1][0]['text']


def test_a_form_subgroup_and_an_imported_sensitivity_answer_the_checklist(tmp_path, review_client):  # noqa: F811
    from test_assessments import saved
    client, registry, _, _ = review_client
    _, key, last, _ = saved(tmp_path, client, registry)
    form = client.post(f'/api/runs/{key}/review-decisions', json={
        'request_id': 'form', 'expected_last_entry': last, 'interface': 'dashboard',
        'decision': decision(dict(SUBGROUP, synthesis_id='itt_eradication'))}).json()
    receipt = client.post(f'/api/runs/{key}/investigations/import', json={
        'request_id': 'csv', 'expected_last_entry': form['last_entry'], 'by': {'name': 'A. Lee', 'role': 'author'},
        'interface': 'dashboard', 'synthesis_id': 'itt_eradication', 'kind': 'sensitivity', 'file_name': 'loo.csv',
        'csv': 'change,result,robustness\nExcluding high risk of bias,RR 1.18,Barely moved.\n', 'pre_specified': True}).json()
    assert receipt['saved'] == 1
    report = client.get(f'/api/runs/{key}/prisma/checklist').json()
    found = {f"{i['id']}:{n}": e for i in report['items'] for n, e in enumerate(i['elements'], 1)}
    for element in ('13e:1', '13e:2', '13e:3', '13e:4', '13f:1', '20c:4', '20d:1'):
        assert found[element]['status'] == 'complete', element
        assert found[element]['passages'][0]['text'].startswith('itt_eradication '), element


def test_the_dashboard_shows_each_analysis_escaped_and_names_it_as_the_api_does(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    hostile = dict(SUBGROUP, interpretation='<img src=x onerror=alert(1)>')
    found = investigations.review({'syntheses': [{'id': 'Y1'}]}, entries((decision(SUBGROUP), None),
                                                                        (decision(hostile, status='modified'), 'e1')))
    names = ['Age (years)', 'Größe ≥ 2', 'Ünïcode — test', 'x' * 80, 'p != 0.05', 'p ≠ 0.05', 'Dose -1', 'Dose−1', 'Low-risk', '± 2', 'Dose_-1', 'Dose ٣', 'x -٣', 'a1-2']
    run_dashboard(tmp_path, {}, f'S.selected="k";S.investigations.k={json.dumps(found)};'
                  f'const names={json.dumps(names)},slugs={json.dumps([investigations.slug(n) for n in names])};' + r'''
const shown=investigationsHtml(S.investigations.k,'Y1');
assert.match(shown,/<strong>Subgroup analysis<\/strong> · Age/);
assert.match(shown,/&lt;img src=x onerror=alert\(1\)&gt;/);
assert.doesNotMatch(shown,/<img/);
assert.match(shown,/Earlier versions \(1\)/);
assert.match(shown,/<td>RR 1\.30<\/td>/);
assert.match(investigationFormHtml('Y1'),/data-kinds="subgroup meta_regression"/);
assert.deepEqual(names.map(investigationSlug),slugs);
const forms=[investigationFormHtml('Y1'),investigationFormHtml('Y2'),investigationFormHtml('Y1',{kind:'informal',entry_id:'e1',name:'Setting'}),
  investigationImportHtml('Y1'),investigationImportHtml('Y2')];
const ids=forms.flatMap(f=>[...f.matchAll(/ id="([^"]+)"/g)].map(m=>m[1]));
assert.equal(new Set(ids).size,ids.length);
for(const f of forms) for(const [,target] of f.matchAll(/ for="([^"]+)"/g)) assert.match(f,new RegExp(` id="${target}"`));
assert.match(forms[2],/<option value="informal" selected>Informal exploration of heterogeneity<\/option>/);
''')


def test_a_reused_request_id_changes_nothing_and_rows_disagreeing_on_a_factor_are_reported(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    age = 'factor,level,estimate\nAge,Young,0.1\nAge,Old,0.2\n'
    first = importing(client, 'subgroup', age, request_id='same').json()
    before = client.get('/api/runs/review/review-decisions').json()['entries']
    assert importing(client, 'subgroup', age, request_id='same', last='initial').json()['rows'] == first['rows']
    clash = importing(client, 'subgroup', 'factor,level,estimate\nSex,Girls,0.1\n', request_id='same', last='initial')
    assert clash.status_code == 409
    assert client.get('/api/runs/review/review-decisions').json()['entries'] == before
    model = importing(client, 'meta_regression', 'analysis,term,factor,estimate\nModel,age,age,0.1\nModel,dose,dose,0.2\n',
                      request_id='m').json()
    assert [r['status'] for r in model['rows']] == ['invalid', 'invalid'] and model['saved'] == 0
    assert model['rows'][0]['error'] == 'Line 2 belongs to Model, whose rows disagree on factor'


def test_a_disagreement_keeps_each_standing_entry_and_cites_them_all():
    other = dict(NOT_DONE, kind='not_done', covers='heterogeneity', reason='Not planned.', name='Age')
    found = answers((decision(SUBGROUP), None), (decision(other, subject='investigation:Y1:age'), None))
    status, [passage] = found['13e:1']
    assert status == 'partial' and passage['evidence'] == ['e1', 'e2']
    assert passage['text'].splitlines() == ['Y1 Age: Subgroup analysis by Age.', 'Y1: not done, because Not planned.',
                                            'Y1 Age: the current entries disagree and no resolution is recorded.']
    found = answers((decision(SENSITIVITY), None), (decision(dict(SENSITIVITY, result='RR 2'), decided_by=dict(PERSON, name='B')), None))
    assert found['20d:1'][0] == 'partial' and found['20d:1'][1][0]['evidence'] == ['e1', 'e2']
    agreed = answers((decision(SENSITIVITY), None), (decision(SENSITIVITY, decided_by=dict(PERSON, name='B')), None))
    assert agreed['20d:1'][1][0]['text'].count('\n') == 0 and agreed['20d:1'][0] == 'complete'


def test_the_form_stores_unrecorded_columns_as_null_and_a_rejected_analysis_still_renders(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    rejected = investigations.review({'syntheses': [{'id': 'Y1'}]}, entries(
        (decision(SUBGROUP), None), (decision(SUBGROUP, status='rejected'), 'e1')))
    assert rejected['syntheses'][0]['analyses'][0]['current'] == []
    run_dashboard(tmp_path, {}, f'S.selected="k";S.investigations.k={json.dumps(rejected)};' + r'''
const shown=investigationsHtml(S.investigations.k,'Y1');
assert.match(shown,/Rejected; nothing stands/);
assert.doesNotMatch(shown,/Proposed, not checked/);
S.investigations.k=JSON.parse(JSON.stringify(S.investigations.k));
const again={kind:'subgroup',name:'Age',pre_specified:'',factor:'Age',variable_level:'',expected_direction:'',comparison:'',
  interaction_p:'',subgroups:'Older | S1 | 1.4',interpretation:'',software:'',by:'A. Lee',role:'author'};
const formAgain={dataset:{synthesis:'Y1'},elements:new Proxy({},{get:(_,name)=>name in again ? {value:again[name],focus(){}} : undefined}),
  querySelector:()=>({textContent:''})};
assert.equal(investigationDecision(formAgain,'k').decision.subject_id,'investigation:Y1:age');
assert.match(shown,/Earlier versions \(2\)/);
const values={kind:'subgroup',name:'Age',pre_specified:'yes',factor:'Age',variable_level:'',expected_direction:'',comparison:'',
  interaction_p:'',subgroups:'Older | S1 | 1.4',interpretation:'',software:'',by:'A. Lee',role:'author'};
const form={dataset:{synthesis:'Y1'},elements:new Proxy({},{get:(_,name)=>name in values ? {value:values[name],focus(){}} : undefined}),
  querySelector:()=>({textContent:''})};
S.investigations.k={last_entry:'initial',syntheses:[{synthesis_id:'Y1',analyses:[]}]};
const request=investigationDecision(form,'k');
assert.deepEqual(request.decision.investigation.subgroups,[{level:'Older',study_ids:['S1'],estimate:'1.4',interval:null,heterogeneity:null}]);
''')


def test_a_replacement_keeps_the_resolution_it_replaces_and_a_reused_request_id_cannot_add_analyses(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    loo = 'change,result\nDropping S2,RR 1.2\n'
    first = importing(client, 'sensitivity', loo, request_id='same').json()
    assert importing(client, 'sensitivity', loo + 'Dropping S3,RR 1.1\n', request_id='same', last='initial').status_code == 409
    assert len(client.get('/api/runs/review/review-decisions').json()['entries']) == 1
    entry = current(client, 'dropping-s2')['current'][0]
    other = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'b', 'expected_last_entry': first['last_entry'], 'interface': 'dashboard',
        'decision': decision(dict(SENSITIVITY, name='Dropping S2', change='Dropping S2', result='RR 1.3', pre_specified=None,
                                  interpretation=None, robustness=None), decided_by=dict(PERSON, name='B'))}).json()
    disputed = current(client, 'dropping-s2')
    assert disputed['disputed']
    settled = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'c', 'expected_last_entry': other['last_entry'], 'interface': 'dashboard', 'replaces': entry['entry_id'],
        'decision': decision(dict(SENSITIVITY, name='Dropping S2', change='Dropping S2', result='RR 1.2', pre_specified=None,
                                  interpretation=None, robustness=None,
                                  resolution={'resolves': [e['entry_id'] for e in disputed['current']], 'how': 'Checked the output.'}),
                             status='modified')}).json()
    assert not current(client, 'dropping-s2')['disputed']
    again = importing(client, 'sensitivity', loo, request_id='again', last=settled['last_entry']).json()
    assert again['rows'][0]['status'] == 'replaced'
    settled_now = current(client, 'dropping-s2')
    assert (settled_now['disputed'], len(settled_now['current'])) == (False, 1)
    assert settled_now['current'][0]['resolution']['how'] == 'Checked the output.'


def test_long_names_stay_apart_and_a_non_text_factor_is_refused(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    stem = 'Excluding studies at high risk of bias in at least one domain'
    body = importing(client, 'sensitivity', f'change,result\n{stem} (fixed effect),RR 1.2\n{stem} (random effects),RR 1.3\n'
                     f'{stem.upper()} (FIXED EFFECT),RR 1.4\n').json()
    assert [r['status'] for r in body['rows']] == ['saved', 'saved', 'invalid']
    assert body['rows'][2]['error'] == f'Line 4 repeats the analysis {stem} (fixed effect) from line 2'
    refused = importing(client, 'subgroup', 'level,estimate\nYoung,0.1\n', request_id='i2', factor=5)
    assert refused.status_code == 400 and 'factor as text' in refused.json()['error']


def test_a_change_from_the_dashboard_keeps_the_resolution_it_replaces(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    settled = dict(SENSITIVITY, resolution={'resolves': ['e1', 'e2'], 'how': 'Checked the output.'})
    found = investigations.review({'syntheses': [{'id': 'Y1'}]}, entries(
        (decision(SENSITIVITY), None), (decision(dict(SENSITIVITY, result='RR 2'), decided_by=dict(PERSON, name='B')), None),
        (decision(settled, status='modified'), 'e1')))
    assert [e['entry_id'] for e in found['syntheses'][0]['analyses'][0]['current']] == ['e3']
    run_dashboard(tmp_path, {}, f'S.selected="k";S.investigations.k={json.dumps(found)};' + r'''
const values={change:'Excluding studies at high risk of bias',result:'RR 1.19',robustness:'',interpretation:'',software:'',pre_specified:'no',by:'A. Lee',role:'author'};
const form={dataset:{synthesis:'Y1',entry:'e3'},elements:new Proxy({},{get:(_,name)=>name==='explores_missing_results' ? {checked:false} : name in values ? {value:values[name],focus(){}} : undefined}),
  querySelector:()=>({textContent:''})};
const request=investigationDecision(form,'k');
assert.equal(request.replaces,'e3');
assert.deepEqual(request.decision.investigation.resolution,{resolves:['e1','e2'],how:'Checked the output.'});
''')


def test_a_shorter_retry_is_refused_and_replacing_one_of_two_agreeing_entries_settles_both(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    two = 'change,result\nDropping S2,RR 1.2\nDropping S3,RR 1.1\n'
    first = importing(client, 'sensitivity', two, request_id='same').json()
    assert importing(client, 'sensitivity', 'change,result\nDropping S2,RR 1.2\n', request_id='same', last='initial').status_code == 409
    entry = current(client, 'dropping-s2')['current'][0]
    agreed = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'b', 'expected_last_entry': first['last_entry'], 'interface': 'dashboard', 'decision': dict(
            decision(dict(SENSITIVITY, name='Dropping S2', change='Dropping S2', result='RR 1.2', pre_specified=None,
                          interpretation=None, robustness=None), decided_by=dict(PERSON, name='B')),
            investigation={k: v for k, v in entry.items() if k in SENSITIVITY})}).json()
    both = current(client, 'dropping-s2')
    assert (len(both['current']), both['disputed']) == (2, False)
    importing(client, 'sensitivity', 'change,result\nDropping S2,RR 1.25\n', request_id='again', last=agreed['last_entry'])
    after = current(client, 'dropping-s2')
    assert ([e['result'] for e in after['current']], after['disputed']) == (['RR 1.25'], False)


def test_a_dashboard_change_of_one_of_two_agreeing_entries_settles_both(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    found = investigations.review({'syntheses': [{'id': 'Y1'}]}, entries(
        (decision(SENSITIVITY), None), (decision(SENSITIVITY, decided_by=dict(PERSON, name='B')), None)))
    assert len(found['syntheses'][0]['analyses'][0]['current']) == 2
    run_dashboard(tmp_path, {}, f'S.selected="k";S.investigations.k={json.dumps(found)};' + r'''
const values={change:'Excluding studies at high risk of bias',result:'RR 1.19',robustness:'',interpretation:'',software:'',pre_specified:'no',by:'A. Lee',role:'author'};
const form={dataset:{synthesis:'Y1',entry:'e2'},elements:new Proxy({},{get:(_,name)=>name==='explores_missing_results' ? {checked:false} : name in values ? {value:values[name],focus(){}} : undefined}),
  querySelector:()=>({textContent:''})};
assert.deepEqual(investigationDecision(form,'k').decision.investigation.resolution.resolves,['e1']);
''')


def test_ids_follow_names_symbols_keep_names_apart_and_an_import_replaces_the_standing_decision(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    assert [investigations.slug(n) for n in ('Excluding n<100', 'Excluding n>100', 'I² ≥ 50%')] == [
        'excluding-n-lt-100', 'excluding-n-gt-100', 'i²-ge-50-pct']
    with pytest.raises(ValueError, match="must be 'age'"):
        review_decisions.validate(decision(SUBGROUP, subject='investigation:Y1:Age'))
    bad = client.post('/api/runs/review/investigations/import', json={
        'request_id': 'k', 'expected_last_entry': 'initial', 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'dashboard',
        'synthesis_id': 'Y1', 'kind': [], 'csv': 'level,estimate\nYoung,0.1\n', 'file_name': 'x.csv'})
    assert bad.status_code == 400
    first = importing(client, 'sensitivity', 'change,result\nDropping S2,RR 1.2\nExcluding n<100,RR 1\nExcluding n>100,RR 2\n').json()
    assert [r['status'] for r in first['rows']] == ['saved', 'saved', 'saved']
    proposal = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'p', 'expected_last_entry': first['last_entry'], 'interface': 'dashboard', 'decision': decision(
            dict(SENSITIVITY, name='Dropping S2', change='Dropping S2', result='RR 9.9', pre_specified=None, interpretation=None,
                 robustness=None), status='proposed', decided_by=None, proposed_by=SOFTWARE)}).json()
    importing(client, 'sensitivity', 'change,result\nDropping S2,RR 1.25\n', request_id='again', last=proposal['last_entry'])
    after = current(client, 'dropping-s2')
    assert ([e['result'] for e in after['current']], after['disputed'], [e['result'] for e in after['proposals']]) == (
        ['RR 1.25'], False, ['RR 9.9'])


def test_the_dashboard_shows_open_proposals_strays_and_keeps_a_proposer(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    found = investigations.review({'syntheses': [{'id': 'Y1'}]}, entries(
        (decision(SENSITIVITY), None),
        (decision(dict(SENSITIVITY, result='RR 9.9'), status='proposed', decided_by=None, proposed_by=SOFTWARE), 'e1'),
        (decision(dict(EGGER, synthesis_id='Y9')), None)))
    found['unreadable'] = [{'entry_id': 'e7', 'subject_id': 'investigation:Y1:x', 'problem': 'Invalid <b>'}]
    run_dashboard(tmp_path, {}, f'S.selected="k";S.investigations.k={json.dumps(found)};' + r'''
const shown=investigationsHtml(S.investigations.k,'Y1');
assert.match(shown,/RR 9\.9/);
assert.match(shown,/Proposed, not checked/);
assert.match(shown,/Proposed by software Canary/);
assert.doesNotMatch(shown,/data-entry="e1">Change/);
assert.match(shown,/data-entry="e2">Change/);
const strays=investigationStraysHtml(S.investigations.k);
assert.match(strays,/investigation:Y9:egger/);
assert.match(strays,/Invalid &lt;b&gt;/);
const values={change:'Excluding studies at high risk of bias',result:'RR 9.9',robustness:'',interpretation:'',software:'',pre_specified:'',by:'A. Lee',role:'author'};
const form={dataset:{synthesis:'Y1',entry:'e2'},elements:new Proxy({},{get:(_,name)=>name==='explores_missing_results' ? {checked:false} : name in values ? {value:values[name],focus(){}} : undefined}),
  querySelector:()=>({textContent:''})};
const request=investigationDecision(form,'k');
assert.equal(request.replaces,'e2');
assert.equal(request.decision.proposed_by.kind,'software');
''')


def test_an_import_or_change_replaces_the_end_of_the_chain_and_a_rejected_name_takes_any_kind(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    first = importing(client, 'sensitivity', 'change,result\nLow risk,RR 1.18\nAge,RR 1\n').json()
    decided = current(client, 'low-risk')['current'][0]
    proposal = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'p', 'expected_last_entry': first['last_entry'], 'interface': 'dashboard', 'replaces': decided['entry_id'],
        'decision': decision(dict(SENSITIVITY, name='Low risk', change='Low risk', result='RR 9', pre_specified=None,
                                  interpretation=None, robustness=None), status='proposed', decided_by=None, proposed_by=SOFTWARE)}).json()
    body = importing(client, 'sensitivity', 'change,result\nLow risk,RR 1.17\nOther,RR 1.2\n', request_id='i2',
                     last=proposal['last_entry']).json()
    assert [r['status'] for r in body['rows']] == ['replaced', 'saved']
    low = current(client, 'low-risk')
    assert ([e['result'] for e in low['current']], low['proposals'], low['disputed']) == (['RR 1.17'], [], False)
    age = current(client, 'age')['current'][0]
    rejected = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'r', 'expected_last_entry': body['last_entry'], 'interface': 'dashboard', 'replaces': age['entry_id'],
        'decision': decision(dict(SENSITIVITY, name='Age', change='Age', result='RR 1', pre_specified=None, interpretation=None,
                                  robustness=None), status='rejected')}).json()
    again = importing(client, 'subgroup', 'factor,level,estimate\nAge,Young,0.3\n', request_id='i3', last=rejected['last_entry']).json()
    assert again['rows'][0]['status'] == 'saved' and current(client, 'age')['kind'] == 'subgroup'


def test_a_dashboard_change_of_a_proposal_beside_a_decision_settles_the_decision(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    found = investigations.review({'syntheses': [{'id': 'Y1'}]}, entries(
        (decision(SENSITIVITY), None),
        (decision(dict(SENSITIVITY, result='RR 9'), status='proposed', decided_by=None, proposed_by=SOFTWARE), None)))
    analysis = found['syntheses'][0]['analyses'][0]
    assert ([e['entry_id'] for e in analysis['current']], [e['entry_id'] for e in analysis['proposals']]) == (['e1'], ['e2'])
    assert investigations.head(analysis)['entry_id'] == 'e1'
    run_dashboard(tmp_path, {}, f'S.selected="k";S.investigations.k={json.dumps(found)};' + r'''
const values={change:'Excluding studies at high risk of bias',result:'RR 9',robustness:'',interpretation:'',software:'',pre_specified:'',by:'A. Lee',role:'author'};
const form={dataset:{synthesis:'Y1',entry:'e2'},elements:new Proxy({},{get:(_,name)=>name==='explores_missing_results' ? {checked:false} : name in values ? {value:values[name],focus(){}} : undefined}),
  querySelector:()=>({textContent:''})};
const request=investigationDecision(form,'k');
assert.equal(request.replaces,'e2');
assert.deepEqual(request.decision.investigation.resolution.resolves,['e1']);
assert.equal(request.decision.subject,'Analysis low-risk-of-bias-only · Y1');
''')


def test_an_import_request_with_fields_of_the_wrong_type_is_refused(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    for field, value in (('synthesis_id', 5), ('synthesis_id', ''), ('synthesis_id', 'a:b'), ('file_name', ''),
                         ('file_name', {'a': 1}), ('csv', ['change,result'])):
        body = {'request_id': 'r', 'expected_last_entry': 'initial', 'by': {'name': 'A. Lee', 'role': 'author'},
                'interface': 'dashboard', 'synthesis_id': 'Y1', 'kind': 'sensitivity', 'csv': 'change,result\nA,RR 1\n',
                'file_name': 'x.csv', field: value}
        refused = client.post('/api/runs/review/investigations/import', json=body)
        assert refused.status_code == 400 and 'as text' in refused.json()['error'], (field, value)
    assert client.get('/api/runs/review/review-decisions').json()['entries'] == []


INFORMAL = dict(COMMON, kind='informal', name='By setting', method='Tables of results by subpopulation',
                factors='Setting: hospital, community', results='Larger effects in hospital studies.')


def test_names_differing_by_a_negation_or_a_minus_sign_get_different_ids():
    names = ('p = 0.05', 'p != 0.05', 'p ≠ 0.05', 'p <> 0.05', 'Dose -1', 'Dose 1', 'Dose −1', 'Low-risk', 'Effect ± 2')
    assert [investigations.slug(n) for n in names] == [
        'p-eq-0-05', 'p-ne-0-05', 'p-ne-0-05', 'p-ne-0-05', 'dose-minus-1', 'dose-1', 'dose-minus-1', 'low-risk', 'effect-pm-2']


def test_informal_methods_answer_13e_5_and_20c_6_and_a_heterogeneity_not_done_covers_them():
    found = answers((decision(INFORMAL), None), (decision(dict(INFORMAL, synthesis_id='Y2', results=None)), None))
    assert found['13e:5'][0] == 'complete'
    assert found['13e:5'][1][0]['text'].splitlines()[0] == 'Y1 By setting: Tables of results by subpopulation, by Setting: hospital, community.'
    assert found['20c:6'][0] == 'partial' and found['20c:6'][1][0]['text'].endswith('Not recorded: the results observed.')
    assert found['13e:6'][0] == 'complete' and '13e:1' not in found
    declined = dict(NOT_DONE, covers='heterogeneity', name='Heterogeneity')
    found = answers((decision(declined), None), (decision(dict(declined, synthesis_id='Y2')), None))
    assert found['13e:5'][0] == found['20c:6'][0] == 'inapplicable'


def test_21_5_compares_with_the_primary_analysis():
    missing = dict(SENSITIVITY, explores_missing_results=True, interpretation='Selection models assume a mechanism.')
    found = answers((decision(missing), None))
    assert found['21:5'] == ('complete', [{'text': 'Y1 Low risk of bias only: Excluding studies at high risk of bias: RR 1.18 '
                                                   '(1.02 to 1.37). Against the primary analysis: The pooled estimate barely '
                                                   'moved. Selection models assume a mechanism.',
                                           'evidence': ['e1'], 'supplier': 'author'}])
    found = answers((decision(dict(missing, robustness=None)), None))
    assert found['21:5'][0] == 'partial' and 'how it compares with the primary analysis' in found['21:5'][1][0]['text']


def test_an_analysis_beside_a_not_done_record_for_its_family_is_partial_and_a_dispute_cites_every_entry():
    declined = dict(NOT_DONE, covers='heterogeneity', name='Heterogeneity')
    found = answers((decision(SUBGROUP), None), (decision(declined), None), (decision(dict(declined, synthesis_id='Y2')), None))
    assert found['13e:1'][0] == 'partial'
    assert found['13e:1'][1][0]['text'].splitlines()[-1] == 'Y1: an analysis is recorded and the same analyses are recorded as not done.'
    funnel = dict(FUNNEL, name='Age')
    found = answers((decision(SUBGROUP), None), (decision(funnel, subject='investigation:Y1:age', decided_by=dict(PERSON, name='B')), None))
    assert found['13e:1'][0] == 'partial' and found['13e:1'][1][0]['evidence'] == ['e1', 'e2']


def test_each_imported_entry_cites_the_file_so_a_retry_with_another_unread_line_is_refused(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    text = 'change,result\nExcluding high risk,RR 1.1\n,RR 9\n'
    first = importing(client, 'sensitivity', text, last='initial')
    assert first.status_code == 200 and first.json()['saved'] == 1
    import hashlib
    saved = client.get('/api/runs/review/review-decisions').json()['entries'][-1]['decision']
    assert saved['evidence'] == ['sensitivity.csv', 'sha256:' + hashlib.sha256(text.encode()).hexdigest()]
    assert importing(client, 'sensitivity', text, last='initial').json() == first.json()
    changed = importing(client, 'sensitivity', text.replace('RR 9', 'RR 8'), last='initial')
    assert changed.status_code == 409


def test_a_bound_written_as_le_is_exact():
    assert [investigations._exact(p) for p in ('P <= 0.001', 'p<=0.0005', 'P ≤ 0.001', 'P <= 0.01', 'P < 0.05')] == [
        True, True, True, False, False]


def test_a_value_given_two_ways_is_not_filled_in_from_another_column_or_the_request(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    adopted(tmp_path, registry)
    body = importing(client, 'sensitivity', 'change,result,result,estimate,ci,interval,se,planned,pre_specified\n'
                     'Leave one out,RR 1.1,RR 1.3,RR 1.2,1.0 to 1.3,0.9 to 1.4,0.1,yes,no\n', pre_specified=True).json()
    assert body['rows'][0]['error'] == ('Line 2 gives result as RR 1.1 and RR 1.3; gives interval as 0.9 to 1.4 and 1.0 to 1.3; '
                                        'gives pre specified as no and yes, recorded as not reported')
    saved = current(client, 'leave-one-out')['current'][0]
    assert (saved['result'], saved['pre_specified']) == (None, None)
