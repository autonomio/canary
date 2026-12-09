import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from canary import analysis_import, coverage_runtime, study_editions
from test_study_table import VERSIONS, result


def measured(identifier, study, value, **changes):
    base = result(id=identifier, study_id=study)
    return dict(base, outcome_result=dict(base['outcome_result'], estimate={'text': value, 'passage_ids': ['R1-p1']}), **changes)


RESULTS = [measured('SR1', 'S1', '2'), measured('SR2', 'S2', '4')]


def analysis(**changes):
    data = {'synthesis_id': 'Y1', 'outcome': 'Breaking force', 'unit': 'N', 'time_point': '24 hours',
            'effect_measure': 'Mean difference', 'software': 'metafor', 'software_version': '4.6-0',
            'inputs': [{'study_id': 'S1', 'study_result_id': 'SR1', 'estimate': 2, 'standard_error': 1},
                       {'study_id': 'S2', 'study_result_id': 'SR2', 'estimate': 4, 'standard_error': 1}],
            'analyses': [{'model': 'inverse_variance_fixed', 'estimate': 3.0, 'lower': 1.61, 'upper': 4.39,
                          'q': 2.0, 'i2': 50.0, 'tau2': None},
                         {'model': 'dersimonian_laird_random', 'estimate': 3.0, 'lower': 1.04, 'upper': 4.96,
                          'q': 2.0, 'i2': 50.0, 'tau2': 1.0}]}
    data.update(changes)
    return data


def investigation(results=RESULTS):
    return {'claims': [], 'studies': [], 'study_results': results, 'syntheses': [{'id': 'Y1', 'study_result_ids': ['SR1', 'SR2']}]}


def table(results=RESULTS):
    return [{'number': 1, 'sha256': 'e1', 'results': study_editions.contents(investigation(results), {})['results']}]


def checked(data, results=RESULTS):
    return analysis_import.check(data, table(results), VERSIONS[-1]['outcomes'])


def test_an_imported_reference_analysis_matches_the_table_and_is_reproduced():
    found = checked(analysis())
    assert found['inputs_match']['status'] == 'unverified' and found['inputs_match']['mismatches'] == []
    assert [(u['study_result_id'], u['imported'], u['table']) for u in found['inputs_match']['unverified']] == [
        ('SR1', 1, None), ('SR2', 1, None)]
    inflated = checked(analysis(inputs=[dict(e, standard_error=100) for e in analysis()['inputs']]))
    assert inflated['inputs_match']['status'] == 'unverified'
    assert [u['imported'] for u in inflated['inputs_match']['unverified']] == [100, 100]
    assert [(c['model'], c['status']) for c in found['reproduction']] == [
        ('inverse_variance_fixed', 'reproduced'), ('dersimonian_laird_random', 'reproduced')]
    assert found['stale'] == []


def test_a_second_report_of_a_study_fails_the_input_check_but_not_the_estimate():
    second = {'study_id': 'S1', 'study_result_id': 'SR3', 'estimate': 2, 'standard_error': 1}
    found = checked(analysis(inputs=[*analysis()['inputs'], second]), RESULTS + [measured('SR3', 'S1', '2')])
    assert [(m['kind'], m['study_id']) for m in found['inputs_match']['mismatches']] == [('duplicate_import_study', 'S1')]
    assert found['inputs_match']['status'] == 'mismatched'
    assert [c['status'] for c in found['reproduction']] == ['reproduced', 'reproduced']


@pytest.mark.parametrize('field, value', [('unit', 'kN'), ('time_point', '6 months'), ('effect_measure', 'Ratio of means'),
                                          ('outcome', 'Elongation')])
def test_a_changed_label_withholds_the_input_match_while_numbers_still_reproduce(field, value):
    found = checked(analysis(**{field: value}))
    assert found['inputs_match']['status'] == 'mismatched'
    assert {(m['field'], m['imported']) for m in found['inputs_match']['mismatches']} == {(field, value)}
    assert [c['status'] for c in found['reproduction']] == ['reproduced', 'reproduced']


def test_unknown_results_other_studies_and_other_values_are_mismatches():
    inputs = [{'study_id': 'S9', 'study_result_id': 'SR1', 'estimate': 2.5, 'standard_error': 1},
              {'study_id': 'S2', 'study_result_id': 'SR9', 'estimate': 4, 'standard_error': 1}]
    found = checked(analysis(inputs=inputs))
    assert sorted((m['kind'], m.get('field')) for m in found['inputs_match']['mismatches']) == [
        ('import_input_mismatch', 'estimate'), ('import_input_mismatch', 'study_id'), ('unknown_import_result', None)]
    assert [c['status'] for c in found['reproduction']] == ['differs', 'differs']


def test_the_file_is_kept_unchanged_and_goes_stale_when_a_contributing_value_changes(tmp_path):
    references = {'R1': {'text_sha256': 't1', 'body_sha256': 'b1'}}
    study_editions.record(tmp_path, investigation(), references)
    content = json.dumps(analysis(), indent=1)
    record, created = analysis_import.add(tmp_path, {'Y1'}, 'pooled.json', content, study_editions.history(tmp_path)[-1])
    assert created and record['id'] == 'A1' and record['edition']['number'] == 1
    assert (tmp_path / analysis_import.FOLDER / f"{record['file_sha256']}.json").read_bytes() == content.encode()
    assert analysis_import.add(tmp_path, {'Y1'}, 'again.json', content, None) == (record, False)
    changed = [measured('SR1', 'S1', '2.5'), RESULTS[1]]
    study_editions.record(tmp_path, investigation(changed), references)
    editions = study_editions.history(tmp_path)
    assert editions[0]['results']['SR1']['estimate']['text'] == '2'
    graph = {'syntheses': [], 'study_table_editions': editions, 'protocol_outcomes': VERSIONS[-1]['outcomes'],
             'binding_issues': [{'kind': 'import_input_mismatch', 'import_id': 'A0'}, {'kind': 'lacks_evidence'}]}
    exported, = analysis_import.attach(tmp_path, graph)['analysis_imports']
    assert exported['file_sha256'] == record['file_sha256'] and exported['inputs_match']['edition'] == 2
    assert exported['stale'] == [{'study_result_id': 'SR1', 'fields': ['estimate'], 'imported_edition': 1, 'current_edition': 2}]
    assert [(m['field'], m['table']) for m in exported['inputs_match']['mismatches']] == [('estimate', '2.5')]
    assert [(i['kind'], i.get('import_id')) for i in graph['binding_issues']] == [
        ('lacks_evidence', None), ('import_input_mismatch', 'A1'), ('import_uses_changed_value', 'A1')]


def test_malformed_files_and_unknown_syntheses_are_refused(tmp_path):
    with pytest.raises(ValueError, match='not JSON'):
        analysis_import.parse('{')
    with pytest.raises(ValueError, match='inputs/0'):
        analysis_import.parse(json.dumps(analysis(inputs=[{'study_id': 'S1', 'study_result_id': 'SR1', 'estimate': '2',
                                                           'standard_error': 1}])))
    with pytest.raises(LookupError):
        analysis_import.add(tmp_path, {'Y2'}, 'pooled.json', json.dumps(analysis()), None)
    assert analysis_import.history(tmp_path) == []


def test_the_analyses_api_imports_and_lists_files(tmp_path, monkeypatch):
    from canary import dashboard, runs

    bundle = tmp_path / 'container-out' / 'review'
    bundle.mkdir(parents=True)
    rows = {'review': {'key': 'review', 'bundle': str(bundle), 'run_spec_path': 'spec.yaml'},
            'adopted': {'key': 'adopted', 'bundle': str(tmp_path), 'adopted': True}}
    answer = {'syntheses': [{'id': 'Y1'}], 'analysis_imports': [], 'binding_issues': [{'kind': 'import_uses_changed_value', 'import_id': 'A1'},
                                                                                      {'kind': 'lacks_evidence'}]}
    handler = object.__new__(dashboard.Handler)
    handler.supervisor = SimpleNamespace(root=tmp_path, registry=None)
    handler.dashboard_enabled = True
    responses = []
    handler._send = lambda *args: responses.append(args)
    handler._local_origin = lambda: True
    monkeypatch.setattr(runs, 'get', lambda key, registry: rows.get(key))
    monkeypatch.setattr(dashboard, 'research_for_row', lambda row, supervisor: ({'answer': answer}, False))
    content = json.dumps(analysis())
    for path, body in (('/api/runs/review/analyses', {'file_name': '../pooled.json', 'content': content}),
                       ('/api/runs/review/analyses', {'file_name': 'pooled.json', 'content': content}),
                       ('/api/runs/review/analyses', {'content': content}),
                       ('/api/runs/review/analyses', {'file_name': 'other.json', 'content': json.dumps(analysis(synthesis_id='Y9'))}),
                       ('/api/runs/adopted/analyses', {'file_name': 'pooled.json', 'content': content}),
                       ('/api/runs/missing/analyses', {'file_name': 'pooled.json', 'content': content})):
        handler.path = path
        handler._read_json = lambda body=body: body
        handler.do_POST()
    handler.path = '/api/runs/review/analyses'
    handler.do_GET()
    assert [status for status, *_ in responses] == [201, 200, 400, 409, 409, 404, 200]
    assert responses[0][1]['file_name'] == 'pooled.json' and (bundle / analysis_import.FILE).is_file()
    assert responses[3][1]['code'] == 'unknown_synthesis' and responses[4][1]['code'] == 'analysis_import_unavailable'
    assert responses[6][1] == {'key': 'review', 'imports': [], 'issues': [{'kind': 'import_uses_changed_value', 'import_id': 'A1'}]}


def test_imports_reach_the_export_with_their_checks(tmp_path):
    from canary import coverage_export, coverage_runtime as engine, research_bundle, research_spec
    from test_corrections import researched

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), study_table_version=1, synthesis_version=1))
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    raw['syntheses'] = [{'id': 'Y1', 'study_result_ids': []}]
    engine.write(tmp_path / 'investigation.json', raw)
    engine.bind_payload(tmp_path)
    analysis_import.add(tmp_path, {'Y1'}, 'pooled.json', json.dumps(analysis()), None)
    graph = coverage_export.export_bundle(tmp_path)['answer']
    imported, = graph['analysis_imports']
    assert imported['id'] == 'A1' and imported['inputs_match']['status'] == 'mismatched'
    assert [c['status'] for c in imported['reproduction']] == ['reproduced', 'reproduced']
    assert {i['kind'] for i in graph['binding_issues'] if i.get('import_id') == 'A1'} == {'unknown_import_result', 'import_edition_unknown'}
    assert imported['file_status'] == 'verified' and imported['edition_status'] == 'not_recorded'


def test_the_dashboard_shows_each_import_under_its_synthesis(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    from test_synthesis import synthesis_record

    record = dict(analysis(), id='A1', file_name='pooled.json', file_sha256='ab' * 32, edition={'number': 2, 'sha256': 'e'},
                  **checked(analysis(unit='kN')))
    record['stale'] = [{'study_result_id': 'SR1', 'fields': ['estimate'], 'imported_edition': 1, 'current_edition': 2}]
    graph = {'syntheses': [dict(synthesis_record(), study_ids=['S1', 'S2'])], 'analysis_imports': [record], 'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
const html=synthesesHtml(graph);
assert.match(html,/<dt>Imported analyses<\/dt><dd><p>pooled\.json · <code>abababababab<\/code> · metafor 4\.6-0 · study table version 2<\/p>/);
assert.match(html,/Inputs do not match the study table \(2\) · Reproduced by Canary · stale: SR1 changed/);
assert.match(html,/DerSimonian–Laird random effects: 3 \[1\.04, 4\.96\] · Q 2 · I² 50% · τ² 1/);
const plain={...graph, analysis_imports:[{...graph.analysis_imports[0], inputs_match:{status:'unverified',mismatches:[],unverified:[{field:'standard_error',study_result_id:'SR1',imported:100,table:'SD 0.4'}]}, stale:[]}]};
const verified=synthesesHtml(plain);
assert.match(verified,/Inputs match the study table except standard errors, which Canary cannot verify · Reproduced by Canary<\/p>/);
assert.match(verified,/<p class="hint">SR1 · SE 100 · table: SD 0\.4<\/p>/);
assert.equal(synthesisIssueText({kind:'import_input_mismatch',import_id:'A1',field:'time_point',imported:'6 months',study_result_id:'SR1',table:'24 hours'}),'Import A1 gives time point “6 months” for SR1; the study table has “24 hours”.');
assert.equal(synthesisIssueText({kind:'duplicate_import_study',import_id:'A1',study_id:'S1',first:'SR1',study_result_id:'SR3'}),'Import A1 uses study S1 twice (SR1 and SR3).');
const withheld={...graph, analysis_imports:[{...graph.analysis_imports[0], reproduction:[{model:'other',status:'not_recomputed',differences:[]}]}]};
assert.match(synthesesHtml(withheld),/ · Not recomputed by Canary · stale/);
const partial={...graph, analysis_imports:[{...graph.analysis_imports[0], reproduction:[{model:'inverse_variance_fixed',status:'incomplete',differences:[],unreported:['q']}]}]};
assert.match(synthesesHtml(partial),/ · Partly checked by Canary · stale/);
assert.equal(synthesisIssueText({kind:'import_not_recomputed',import_id:'A1',model:'dersimonian_laird_random',reason:'conflicting_inputs'}),'Import A1: Canary did not rerun the random-effects analysis because one study has inputs with different values.');
assert.equal(synthesisIssueText({kind:'import_not_recomputed',import_id:'A1',model:'other',reason:'model'}),'Import A1: Canary did not rerun an analysis with another model because it reruns only inverse-variance fixed-effect and DerSimonian–Laird random-effects models.');
assert.equal(synthesisIssueText({kind:'import_missing_variation',import_id:'A1',model:'inverse_variance_fixed',field:'i2'}),'Import A1 does not report I² for the fixed-effect analysis.');
assert.equal(synthesisIssueText({kind:'import_not_reproduced',import_id:'A1',model:'dersimonian_laird_random',field:'tau2',recorded:2,recomputed:1}),'Import A1 reports τ² 2 for the random-effects analysis; Canary gets 1 from its inputs.');
assert.equal(synthesisIssueText({kind:'invalid_import_input',import_id:'A1',study_result_id:'SR2'}),'Import A1 has an input for result SR2 without a finite estimate and a positive standard error.');
''')


def test_an_import_into_a_finished_run_is_checked_when_read(tmp_path, monkeypatch):
    from canary import coverage_export, coverage_runtime as engine, dashboard, research_bundle, research_spec, runs
    from test_corrections import researched

    bundle = tmp_path / 'container-out' / 'review'
    bundle.mkdir(parents=True)
    research_bundle.initialize(bundle, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(bundle)
    engine.write(bundle / 'run.json', dict(engine.read(bundle / 'run.json'), study_table_version=1, synthesis_version=1))
    raw = json.loads((bundle / 'investigation.json').read_text())
    raw['syntheses'] = [{'id': 'Y1', 'study_result_ids': []}]
    engine.write(bundle / 'investigation.json', raw)
    engine.bind_payload(bundle)
    coverage_export.export_bundle(bundle)
    answer = (bundle / 'answer.json').read_bytes()
    row = {'key': 'review', 'bundle': str(bundle), 'run_spec_path': 'spec.yaml'}
    handler = object.__new__(dashboard.Handler)
    handler.supervisor = SimpleNamespace(root=tmp_path, registry=None)
    handler.dashboard_enabled = True
    responses = []
    handler._send = lambda *args: responses.append(args)
    handler._local_origin = lambda: True
    handler._read_json = lambda: {'file_name': 'pooled.json', 'content': json.dumps(analysis())}
    monkeypatch.setattr(runs, 'get', lambda key, registry: row if key == 'review' else None)
    handler.path = '/api/runs/review/analyses'
    handler.do_POST()
    handler.do_GET()
    (status, created), (_, listed) = responses[0][:2], responses[1][:2]
    assert status == 201 and created['inputs_match']['status'] == 'mismatched'
    assert [c['status'] for c in created['reproduction']] == ['reproduced', 'reproduced'] and created['stale'] == []
    imported, = listed['imports']
    assert imported['id'] == 'A1' and imported['inputs_match'] == created['inputs_match']
    assert {i['kind'] for i in listed['issues']} == {'unknown_import_result', 'import_edition_unknown'}
    assert (bundle / 'answer.json').read_bytes() == answer


def test_reports_of_one_study_with_different_values_stop_the_rerun():
    second = {'study_id': 'S1', 'study_result_id': 'SR3', 'estimate': 9, 'standard_error': 1}
    found = checked(analysis(inputs=[*analysis()['inputs'], second]), RESULTS + [measured('SR3', 'S1', '9')])
    assert [m['kind'] for m in found['inputs_match']['mismatches']] == ['duplicate_import_study']
    assert [c['status'] for c in found['reproduction']] == ['not_recomputed', 'not_recomputed']


def flagged(data, results=RESULTS):
    record = dict(data, id='A1', file_status='verified', **dict(checked(data, results), edition_status='found'))
    return [(i['kind'], i.get('model'), i.get('reason') or i.get('field') or i.get('study_result_id'))
            for i in analysis_import.issues([record]) if i['kind'] not in ('duplicate_import_study', 'import_input_mismatch')]


def test_an_analysis_canary_does_not_fully_rerun_is_flagged_with_the_reason():
    second = {'study_id': 'S1', 'study_result_id': 'SR3', 'estimate': 9, 'standard_error': 1}
    assert flagged(analysis(inputs=[*analysis()['inputs'], second]), RESULTS + [measured('SR3', 'S1', '9')]) == [
        ('import_not_recomputed', 'inverse_variance_fixed', 'conflicting_inputs'),
        ('import_not_recomputed', 'dersimonian_laird_random', 'conflicting_inputs')]
    other = dict(analysis()['analyses'][0], model='other')
    assert flagged(analysis(analyses=[other])) == [('import_not_recomputed', 'other', 'model')]
    fixed = dict(analysis()['analyses'][0], q=None, i2=None)
    assert flagged(analysis(analyses=[fixed])) == [
        ('import_missing_variation', 'inverse_variance_fixed', 'q'), ('import_missing_variation', 'inverse_variance_fixed', 'i2')]
    broken = [dict(e, standard_error=0) for e in analysis()['inputs']]
    assert flagged(analysis(inputs=broken, analyses=[analysis()['analyses'][0]])) == [
        ('invalid_import_input', None, 'SR1'), ('invalid_import_input', None, 'SR2'),
        ('import_not_recomputed', 'inverse_variance_fixed', 'no_valid_inputs')]
    assert flagged(analysis()) == []


def test_a_compacted_run_keeps_its_imports_and_accepts_new_ones(tmp_path, monkeypatch):
    from canary import compact_bundle, coverage_export, coverage_runtime as engine, dashboard, research_bundle, runs
    from test_research_bundle import completed

    bundle = tmp_path / 'container-out' / 'review'
    bundle.mkdir(parents=True)
    completed(bundle)
    engine.write(bundle / 'run.json', dict(engine.read(bundle / 'run.json'), study_table_version=1, synthesis_version=1))
    raw = json.loads((bundle / 'investigation.json').read_text())
    raw['syntheses'] = [{'id': 'Y1', 'study_result_ids': []}]
    engine.write(bundle / 'investigation.json', raw)
    analysis_import.add(bundle, {'Y1'}, 'before.json', json.dumps(analysis()), None)
    (bundle / '.run-reservation').touch()
    coverage_export.export_bundle(bundle)
    research_bundle.seal(bundle)
    compact_bundle.retain(bundle)
    assert compact_bundle.exists(bundle) and (bundle / analysis_import.FILE).is_file()
    row = {'key': 'review', 'bundle': str(bundle), 'run_spec_path': 'spec.yaml'}
    handler = object.__new__(dashboard.Handler)
    handler.supervisor = SimpleNamespace(root=tmp_path, registry=None)
    handler.dashboard_enabled = True
    responses = []
    handler._send = lambda *args: responses.append(args)
    handler._local_origin = lambda: True
    handler._read_json = lambda: {'file_name': 'after.json', 'content': json.dumps(analysis(software_version='4.7-0'))}
    monkeypatch.setattr(runs, 'get', lambda key, registry: row if key == 'review' else None)
    handler.path = '/api/runs/review/analyses'
    handler.do_POST()
    handler.do_GET()
    assert responses[0][0] == 201 and responses[0][1]['id'] == 'A2' and 'reproduction' in responses[0][1]
    assert [(i['id'], i['file_name'], i['inputs_match']['status']) for i in responses[1][1]['imports']] == [
        ('A1', 'before.json', 'mismatched'), ('A2', 'after.json', 'mismatched')]
    archive = io.BytesIO()
    research_bundle.archive(bundle, archive)
    names = {f"{analysis_import.FOLDER}/{i['file_sha256']}.json" for i in responses[1][1]['imports']}
    copied = tmp_path / 'copied'
    with zipfile.ZipFile(archive) as zipped:
        assert {analysis_import.FILE, *names} <= set(zipped.namelist())
        zipped.extractall(copied)
    reopened = dashboard.research_bundle(copied)['answer']['analysis_imports']
    assert [(i['id'], i['file_status']) for i in reopened] == [('A1', 'verified'), ('A2', 'verified')]


def test_reported_figures_are_compared_at_the_precision_they_were_reported():
    from canary import meta_analysis
    computed = meta_analysis.pool([(2, 1), (4, 1)], 'inverse_variance_fixed')
    rounded = {'estimate': 3, 'lower': 1.6, 'upper': 4.4, 'q': 2, 'i2': 50, 'tau2': None}
    assert meta_analysis.differences(rounded, computed) == []
    assert [d['field'] for d in meta_analysis.differences(dict(rounded, lower=1.62, upper=4.3), computed)] == ['lower', 'upper']
    assert meta_analysis.tolerance(1.61) == pytest.approx(0.005, abs=1e-8) and meta_analysis.tolerance(50) == pytest.approx(0.5, abs=1e-8)


def test_a_changed_or_missing_stored_file_and_an_unknown_edition_are_flagged(tmp_path):
    references = {'R1': {'text_sha256': 't1', 'body_sha256': 'b1'}}
    study_editions.record(tmp_path, investigation(), references)
    editions = study_editions.history(tmp_path)

    def graph():
        return {'syntheses': [], 'study_table_editions': editions, 'protocol_outcomes': VERSIONS[-1]['outcomes']}
    first, _ = analysis_import.add(tmp_path, {'Y1'}, 'a.json', json.dumps(analysis()), editions[-1])
    second, _ = analysis_import.add(tmp_path, {'Y1'}, 'b.json', json.dumps(analysis(software_version='5')), {'number': 9, 'sha256': 'gone'})
    assert (first['id'], second['id']) == ('A1', 'A2')
    stored = analysis_import.attach(tmp_path, graph())['analysis_imports']
    assert [(i['file_status'], i['edition_status']) for i in stored] == [('verified', 'found'), ('verified', 'unknown')]
    records = analysis_import.history(tmp_path)
    records[0]['inputs'][0]['standard_error'] = 100
    coverage_runtime.write(tmp_path / analysis_import.FILE, records)
    checked = analysis_import.attach(tmp_path, graph())
    assert checked['analysis_imports'][0]['file_status'] == 'differs_from_record'
    assert checked['analysis_imports'][0]['inputs'][0]['standard_error'] == 1
    (tmp_path / analysis_import.FOLDER / f"{second['file_sha256']}.json").write_text('{}')
    (tmp_path / analysis_import.FOLDER / f"{first['file_sha256']}.json").unlink()
    checked = analysis_import.attach(tmp_path, graph())
    assert [i['file_status'] for i in checked['analysis_imports']] == ['missing', 'changed']
    assert sorted((i['kind'], i['status']) for i in checked['binding_issues'] if 'status' in i) == [
        ('import_edition_unknown', 'unknown'), ('import_file_unverified', 'changed'), ('import_file_unverified', 'missing')]


def test_a_typed_precision_is_shown_in_words_beside_an_unverified_standard_error():
    typed = {'kind': 'standard_deviation', 'level': None, 'low': None, 'high': None, 'text': None,
             'number': {'text': '0.4', 'passage_ids': ['R1-p1']}}
    results = [dict(r, outcome_result=dict(r['outcome_result'], precision=typed)) for r in RESULTS]
    found = checked(analysis(), results)
    assert [(u['study_result_id'], u['table']) for u in found['inputs_match']['unverified']] == [('SR1', 'SD 0.4'), ('SR2', 'SD 0.4')]
