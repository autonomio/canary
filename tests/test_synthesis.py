import json
from types import SimpleNamespace

import jsonschema

from canary import coverage_protocol, meta_analysis, coverage_runtime as engine, research_bundle, research_spec, study_editions, synthesis
from test_corrections import researched
from test_study_table import VERSIONS, result


def synthesis_record(**changes):
    record = {'id': 'Y1', 'outcome': 'Breaking force', 'comparison': 'Higher against lower infill',
              'study_result_ids': ['SR1', 'SR2'],
              'grouping': {'decision': 'combined', 'reason': 'Same test and follow-up.', 'kept_apart_from': []},
              'time_points': '24 hours', 'effect_measure': 'Mean difference', 'missing_values': 'None missing.',
              'method': {'kind': 'narrative', 'description': 'Direction of effect by study.'},
              'explanation': {'direction': 'Higher infill raised breaking force in both studies.',
                              'size': 'Around 1 kN in each.', 'differences': 'Both tested the same polymer.',
                              'design_and_bias': 'Both were unblinded bench tests.'},
              'swim': None, 'statistics': None, 'display': 'Table of study results.', 'claim_ids': ['C1']}
    record.update(changes)
    return record


RESULTS = [result(), result(id='SR2', study_id='S2')]
CLAIMS = [{'id': 'C1'}]


def kinds(syntheses, results=RESULTS, versions=VERSIONS):
    return sorted((i['kind'], i.get('study_result_id') or i.get('study_id') or i.get('claim_id') or i.get('kept_apart_from')
                   or i.get('outcome_name')) for i in synthesis.issues(syntheses, results, CLAIMS, versions))


def test_a_synthesis_matching_the_study_table_has_no_issues():
    shape = coverage_protocol.investigation_schema()['properties']['syntheses']['items']
    jsonschema.Draft202012Validator(shape).validate(synthesis_record())
    assert kinds([synthesis_record()]) == []


def test_each_synthesis_is_checked_against_results_outcomes_studies_and_claims():
    named = [dict(result(id='SR3', study_id='S1'), outcome={'id': 'O2', 'protocol_version': 'V1', 'name': 'Elongation'})]
    record = synthesis_record(study_result_ids=['SR1', 'SR3', 'SR9'], claim_ids=['C9'],
                              grouping={'decision': 'combined', 'reason': 'Same test.', 'kept_apart_from': ['Y7', 'Y1']})
    assert kinds([record], RESULTS + named) == [
        ('repeated_synthesis_study', 'S1'), ('synthesis_outcome_mismatch', 'SR3'), ('unknown_kept_apart_synthesis', 'Y1'),
        ('unknown_kept_apart_synthesis', 'Y7'), ('unknown_synthesis_claim', 'C9'), ('unknown_synthesis_result', 'SR9')]
    assert kinds([synthesis_record(outcome='Breaking forse')]) == [
        ('synthesis_outcome_mismatch', 'SR1'), ('synthesis_outcome_mismatch', 'SR2'), ('unknown_synthesis_outcome', 'Breaking forse')]
    assert kinds([synthesis_record(study_result_ids=[]), synthesis_record()]) == [
        ('duplicate_synthesis_id', None), ('synthesis_without_results', None)]
    apart = synthesis_record(id='Y2', grouping={'decision': 'kept_separate', 'reason': 'Six months answers another question.',
                                                'kept_apart_from': ['Y1']}, study_result_ids=['SR1', 'SR1'])
    assert kinds([synthesis_record(), apart]) == []


def test_a_synthesis_in_words_explains_its_findings_and_how_it_was_summarised():
    shape = coverage_protocol.investigation_schema()['properties']['syntheses']['items']
    swim = {'technique': 'vote_counting_direction', 'prioritisation': 'Tensile test results before flexural ones.',
            'limitations': 'Counts ignore the size of each effect.'}
    jsonschema.Draft202012Validator(shape).validate(synthesis_record(method={'kind': 'swim', 'description': 'Vote count.'}, swim=swim))
    assert kinds([synthesis_record(method={'kind': 'swim', 'description': 'Vote count.'}, swim=swim)]) == []
    assert kinds([synthesis_record(explanation=None)]) == [('synthesis_without_explanation', None)]
    assert kinds([statistical()]) == []
    blank = {'direction': ' ', 'size': None, 'differences': '', 'design_and_bias': 'Bench tests.'}
    assert [(i['kind'], i['field']) for i in synthesis.issues([synthesis_record(explanation=blank)], RESULTS, CLAIMS, VERSIONS)] == [
        ('explanation_missing', 'direction'), ('explanation_missing', 'differences'), ('explanation_missing', 'size')]
    unestimated = [dict(r, outcome_result=dict(r['outcome_result'], estimate=None)) for r in RESULTS]
    assert kinds([synthesis_record(explanation=dict(blank, direction='Up', differences='None'))], unestimated) == []
    assert kinds([synthesis_record(method={'kind': 'swim', 'description': 'Vote count.'}, swim=swim)], unestimated) == []
    summary = dict(swim, technique='summary_of_effects')
    assert kinds([synthesis_record(method={'kind': 'swim', 'description': 'Median effect.'}, swim=summary)], unestimated) == [
        ('swim_without_effect_estimates', None)]
    assert kinds([synthesis_record(method={'kind': 'swim', 'description': 'Median effect.'}, swim=summary)]) == []
    assert kinds([synthesis_record(method={'kind': 'swim', 'description': 'Vote count.'})]) == [('swim_without_details', None)]
    unfinished = synthesis_record(method={'kind': 'swim', 'description': 'Vote count.'}, swim=dict(swim, prioritisation='', limitations=' '))
    assert [(i['kind'], i['field']) for i in synthesis.issues([unfinished], RESULTS, CLAIMS, VERSIONS)] == [
        ('swim_missing', 'prioritisation'), ('swim_missing', 'limitations')]
    apart = synthesis_record(grouping={'decision': 'kept_separate', 'reason': '', 'kept_apart_from': []})
    assert kinds([apart]) == [('grouping_without_reason', None)]


def statistical(**changes):
    statistics = {'rationale': 'Studies share a test protocol.', 'software': 'metafor', 'software_version': '4.6-0',
                  'code': 'rma(yi, sei = sei, method = "DL")',
                  'inputs': [{'study_result_id': 'SR1', 'estimate': 2, 'standard_error': 1},
                             {'study_result_id': 'SR2', 'estimate': 4, 'standard_error': 1}],
                  'analyses': [{'model': 'inverse_variance_fixed', 'primary': True, 'estimate': 3.0, 'lower': 1.61, 'upper': 4.39,
                                'q': 2.0, 'i2': 50.0, 'tau2': None},
                               {'model': 'dersimonian_laird_random', 'primary': False, 'estimate': 3.0, 'lower': 1.04,
                                'upper': 4.96, 'q': 2.0, 'i2': 50.0, 'tau2': 1.0}],
                  'direction': 'Higher infill raises breaking force.',
                  'investigations': [{'kind': 'sensitivity', 'description': 'Dropping S2.', 'result': 'Estimate 2.0.'}]}
    statistics.update(changes)
    return synthesis_record(method={'kind': 'statistical', 'description': 'Inverse-variance pooling.'}, explanation=None,
                            statistics=statistics)


def as_text(record):
    """A synthesis with each statistic written as exact decimal text, as a session records it."""
    def text(entry):
        return {k: str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for k, v in entry.items()}
    statistics = record['statistics']
    return dict(record, statistics=dict(statistics, inputs=[text(e) for e in statistics['inputs']],
                                        analyses=[text(a) for a in statistics['analyses']]))


def test_canary_reproduces_the_fixed_and_random_effects_reference_analysis():
    fixed, random = (meta_analysis.pool([(2, 1), (4, 1)], model) for model in meta_analysis.MODELS[:2])
    assert {k: round(v, 2) for k, v in fixed.items()} == {'estimate': 3.0, 'lower': 1.61, 'upper': 4.39, 'q': 2.0, 'i2': 50.0, 'tau2': 1.0}
    assert {k: round(v, 2) for k, v in random.items()} == {'estimate': 3.0, 'lower': 1.04, 'upper': 4.96, 'q': 2.0, 'i2': 50.0, 'tau2': 1.0}
    assert meta_analysis.pool([(2, 1)], 'other') is None
    shape = coverage_protocol.investigation_schema()['properties']['syntheses']['items']
    jsonschema.Draft202012Validator(shape).validate(as_text(statistical()))
    assert kinds([statistical()]) == [] and kinds([as_text(statistical())]) == []
    exported, = synthesis.export([statistical()], RESULTS)
    assert [(c['model'], c['status'], c['study_result_ids']) for c in exported['reproduction']] == [
        ('inverse_variance_fixed', 'reproduced', ['SR1', 'SR2']), ('dersimonian_laird_random', 'reproduced', ['SR1', 'SR2'])]
    assert exported['statistics']['analyses'][1]['tau2'] == 1.0


def test_a_second_report_of_a_study_leaves_the_pooled_estimate_unchanged():
    results = RESULTS + [result(id='SR3', study_id='S1')]
    second = {'study_result_id': 'SR3', 'estimate': 2, 'standard_error': 1}
    for inputs in ([*statistical()['statistics']['inputs'], second], [second, *statistical()['statistics']['inputs']]):
        record = statistical(inputs=inputs)
        record['study_result_ids'] = ['SR1', 'SR2', 'SR3']
        exported, = synthesis.export([record], results)
        assert [c['status'] for c in exported['reproduction']] == ['reproduced', 'reproduced']
        assert len(exported['reproduction'][0]['study_result_ids']) == 2
        assert exported['reproduction'][0]['excluded'][0]['reason'] == 'same_study'
        assert kinds([record], results) == [('repeated_synthesis_study', 'S1')]
    record = statistical(inputs=[dict(second, estimate=9), *statistical()['statistics']['inputs']])
    record['study_result_ids'] = ['SR1', 'SR2', 'SR3']
    assert [c['status'] for c in synthesis.export([record], results)[0]['reproduction']] == ['not_recomputed', 'not_recomputed']
    conflict, = [i for i in synthesis.issues([record], results, CLAIMS, VERSIONS) if i['kind'] == 'conflicting_study_inputs']
    assert conflict['study_id'] == 'S1' and conflict['study_result_ids'] == ['SR3', 'SR1']


def test_results_without_a_study_are_pooled_separately_and_variation_must_be_reported():
    unlinked = [dict(r, study_id=None) for r in RESULTS]
    exported, = synthesis.export([statistical()], unlinked)
    assert exported['reproduction'][0]['study_result_ids'] == ['SR1', 'SR2']
    silent = statistical()
    silent['statistics']['analyses'][1].update(q=None, i2=None, tau2=None)
    assert synthesis.export([silent], RESULTS)[0]['reproduction'][1]['status'] == 'incomplete'
    assert [(i['kind'], i['field']) for i in synthesis.issues([silent], RESULTS, CLAIMS, VERSIONS)] == [
        ('analysis_missing_variation', 'q'), ('analysis_missing_variation', 'i2'), ('analysis_missing_variation', 'tau2')]


def test_each_statistical_synthesis_is_checked_and_rerun():
    assert kinds([synthesis_record(method={'kind': 'statistical', 'description': 'Pooled.'}, explanation=None)]) == [
        ('statistical_synthesis_without_details', None)]
    off = statistical()
    off['statistics']['analyses'][0].update(estimate=3.4, i2=10.0)
    assert [(i['kind'], i['field'], i['recorded'], i['recomputed']) for i in synthesis.issues([off], RESULTS, CLAIMS, VERSIONS)] == [
        ('statistics_not_reproduced', 'estimate', 3.4, 3.0), ('statistics_not_reproduced', 'i2', 10.0, 50.0)]
    assert [c['status'] for c in synthesis.export([off], RESULTS)[0]['reproduction']] == ['differs', 'reproduced']
    loose = statistical(software_version=' ', code='', inputs=[{'study_result_id': 'SR1', 'estimate': 2, 'standard_error': 0},
                                                               {'study_result_id': 'SR9', 'estimate': 4, 'standard_error': 1}],
                        analyses=[{'model': 'other', 'primary': False, 'estimate': 3, 'lower': 1, 'upper': 5,
                                   'q': None, 'i2': None, 'tau2': None}])
    assert sorted((i['kind'], i.get('field') or i.get('study_result_id') or i.get('count'))
                  for i in synthesis.issues([loose], RESULTS, CLAIMS, VERSIONS)) == [
        ('invalid_statistics_input', 'SR1'), ('statistics_input_missing', 'SR2'), ('statistics_input_outside_synthesis', 'SR9'),
        ('statistics_missing', 'code'), ('statistics_missing', 'software_version'), ('statistics_primary_count', 0)]
    assert synthesis.export([loose], RESULTS)[0]['reproduction'] == [{'model': 'other', 'status': 'not_recomputed', 'differences': []}]
    assert synthesis.export([statistical(inputs=loose['statistics']['inputs'])], RESULTS)[0]['reproduction'][0]['excluded'] == [
        {'study_result_id': 'SR1', 'reason': 'invalid'}]
    assert kinds([statistical(analyses=[])]) == [('statistics_missing', None)]


def test_the_export_names_each_contributing_study_once():
    exported, = synthesis.export([synthesis_record(study_result_ids=['SR1', 'SR3', 'SR2', 'SR1'])],
                                 RESULTS + [result(id='SR3', study_id='S1')])
    assert exported['study_ids'] == ['S1', 'S2']


def investigation(value='4.2', comparison='Higher against lower infill'):
    raw = {'claims': [{'id': 'C1', 'text': 'Force rose.', 'study_result_ids': ['SR1']}], 'studies': [],
           'study_results': [dict(result(), outcome_result=dict(result()['outcome_result'],
                                                                estimate={'text': value, 'passage_ids': [], 'origin': 'reported'}))],
           'syntheses': [synthesis_record(study_result_ids=['SR1'], comparison=comparison)]}
    return raw


def test_a_synthesis_left_unchanged_after_its_input_changed_is_stale(tmp_path):
    references = {'R1': {'text_sha256': 't1', 'body_sha256': 'b1'}}
    study_editions.record(tmp_path, investigation(), references)
    study_editions.record(tmp_path, investigation(value='3.9'), references)
    editions = study_editions.history(tmp_path)
    assert editions[0]['syntheses']['Y1']['comparison'] == 'Higher against lower infill'
    assert synthesis.stale(editions, investigation(value='3.9')) == [
        {'kind': 'synthesis_uses_changed_value', 'synthesis_id': 'Y1', 'study_result_id': 'SR1', 'edition': 2,
         'fields': ['estimate']}]
    study_editions.record(tmp_path, investigation(value='3.9', comparison='Revised comparison'), references)
    editions = study_editions.history(tmp_path)
    change, = editions[2]['changes']
    assert change['synthesis_id'] == 'Y1' and change['fields'] == ['comparison']
    assert synthesis.stale(editions, investigation(value='3.9', comparison='Revised comparison')) == []


def test_syntheses_sharing_an_id_are_kept_in_editions_without_breaking_later_changes(tmp_path):
    references = {'R1': {'text_sha256': 't1', 'body_sha256': 'b1'}}
    def twice(value, comparison):
        raw = investigation(value=value)
        raw['syntheses'].append(synthesis_record(study_result_ids=['SR1'], comparison=comparison))
        return raw
    study_editions.record(tmp_path, twice('4.2', 'First'), references)
    study_editions.record(tmp_path, twice('3.9', 'First'), references)
    assert synthesis.stale(study_editions.history(tmp_path), twice('3.9', 'First')) == []
    study_editions.record(tmp_path, twice('3.9', 'Second'), references)
    change, = study_editions.history(tmp_path)[2]['changes']
    assert change['synthesis_id'] == 'Y1' and change['fields'] == ['entries']
    assert [e['comparison'] for e in change['after']['entries']] == ['Higher against lower infill', 'Second']


def test_runs_without_syntheses_keep_their_edition_contents():
    raw = investigation()
    raw.pop('syntheses')
    assert 'syntheses' not in study_editions.contents(raw, {})


def test_synthesis_defects_are_in_the_mechanical_audit_and_the_export(tmp_path):
    from canary import coverage_export

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), study_table_version=1))
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    raw['syntheses'] = [synthesis_record(outcome=None, study_result_ids=['SR9'], claim_ids=[])]
    engine.write(tmp_path / 'investigation.json', raw)
    assert not [i for i in engine.bind_payload(tmp_path)['mechanical_audit']['issues'] if i.startswith('Synthesis')]
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), synthesis_version=1))
    issues = [i for i in engine.bind_payload(tmp_path)['mechanical_audit']['issues'] if i.startswith('Synthesis')]
    assert issues == ['Synthesis: unknown synthesis result (synthesis id Y1, study result id SR9)']
    graph = coverage_export.export_bundle(tmp_path)['answer']
    assert graph['syntheses'][0]['id'] == 'Y1' and graph['syntheses'][0]['study_ids'] == []
    assert [i['kind'] for i in graph['binding_issues'] if i.get('section') == 'syntheses'] == ['unknown_synthesis_result']


def test_the_syntheses_api_serves_the_recorded_findings(tmp_path, monkeypatch):
    from canary import dashboard, runs

    answer = {'syntheses': [{'id': 'Y1'}], 'binding_issues': [{'kind': 'synthesis_without_results', 'section': 'syntheses'},
                                                              {'kind': 'lacks_evidence'}]}
    handler = object.__new__(dashboard.Handler)
    handler.supervisor = SimpleNamespace(root=tmp_path, registry=None)
    handler.dashboard_enabled = True
    responses = []
    handler._send = lambda *args: responses.append(args)
    monkeypatch.setattr(runs, 'get', lambda key, registry: {'key': key, 'bundle': str(tmp_path)} if key == 'review' else None)
    monkeypatch.setattr(dashboard, 'research_for_row', lambda row, supervisor: ({'answer': answer}, False))
    for path in ('/api/runs/review/syntheses', '/api/runs/missing/syntheses'):
        handler.path = path
        handler.do_GET()
    answer.pop('syntheses')
    handler.path = '/api/runs/review/syntheses'
    handler.do_GET()
    assert [status for status, _ in responses] == [200, 404, 409]
    assert responses[0][1] == {'key': 'review', 'syntheses': [{'id': 'Y1'}],
                               'issues': [{'kind': 'synthesis_without_results', 'section': 'syntheses'}]}


def test_the_dashboard_shows_each_synthesis_with_its_grouping_and_flags(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    apart = synthesis_record(id='Y2', grouping={'decision': 'kept_separate', 'reason': 'Six months answers another question.',
                                                'kept_apart_from': ['Y1']}, method={'kind': 'swim', 'description': 'Vote count.'},
                             swim={'technique': 'vote_counting_direction', 'prioritisation': 'Tensile first.', 'limitations': 'Ignores size.'})
    pooled = dict(statistical(), id='Y3')
    pooled['statistics']['analyses'][1]['estimate'] = 3.5
    graph = {'syntheses': synthesis.export([synthesis_record(), apart, pooled], RESULTS), 'claims': [{'id': 'C1'}],
             'binding_issues': [{'kind': 'repeated_synthesis_study', 'section': 'syntheses', 'synthesis_id': 'Y1', 'study_id': 'S1'},
                                {'kind': 'duplicate_synthesis_id', 'section': 'syntheses', 'synthesis_id': 'Y2'}]}
    run_dashboard(tmp_path, graph, r'''
const html=synthesesHtml(graph);
assert.match(html,/Syntheses · 3<\/summary>/);
assert.match(html,/<summary>Y1 · Breaking force — Higher against lower infill <span class="hint">combined · 2 studies · narrative · 1 flag<\/span>/);
assert.match(html,/<p role="alert">Synthesis Y1 combines more than one result from study S1\.<\/p>/);
assert.match(html,/<dt>Grouping<\/dt><dd><p>Kept separate<\/p><p>Six months answers another question\.<\/p><p class="hint">Kept apart from Y1<\/p>/);
assert.match(html,/Synthesis without meta-analysis \(SWiM\)<\/p><p>Vote count\.<\/p>/);
assert.match(html,/<p class="hint">Vote counting on direction of effect<\/p><p class="hint">Prioritised by<\/p><p>Tensile first\.<\/p><p class="hint">Limitations<\/p><p>Ignores size\.<\/p>/);
assert.match(html,/<dt>Direction<\/dt><dd><p>Higher infill raised breaking force in both studies\.<\/p><\/dd><dt>Size<\/dt><dd><p>Around 1 kN in each\.<\/p>/);
assert.match(html,/<dt>Design and bias<\/dt><dd><p>Both were unblinded bench tests\.<\/p><\/dd>/);
assert.match(html,/Inverse-variance fixed effect · primary: 3 \[1\.61, 4\.39\] · Q 2 · I² 50% · τ² —<\/p><p class="hint">Reproduced by Canary · 3 \[1\.61, 4\.39\] from 2 studies<\/p>/);
assert.match(html,/DerSimonian–Laird random effects: 3\.5 \[1\.04, 4\.96\][^<]*<\/p><p class="hint">Differs from Canary · 3 \[1\.04, 4\.96\]/);
assert.match(html,/<dt>Inputs<\/dt><dd><p>SR1 · 2 \(SE 1\)<\/p><p>SR2 · 4 \(SE 1\)<\/p>/);
assert.match(html,/<dt>Software<\/dt><dd><p>metafor 4\.6-0<\/p><pre class="search-query">rma\(yi, sei = sei, method = &quot;DL&quot;\)<\/pre>/);
assert.match(html,/sensitivity: Dropping S2\.<\/p><p class="hint">Estimate 2\.0\.<\/p>/);
assert.equal(synthesisIssueText({kind:'conflicting_study_inputs',synthesis_id:'Y3',study_id:'S1',study_result_ids:['SR3','SR1']}),'Synthesis Y3 gives different inputs for study S1 (SR3, SR1); Canary cannot tell which to pool.');
assert.equal(synthesisIssueText({kind:'analysis_missing_variation',synthesis_id:'Y3',model:'dersimonian_laird_random',field:'tau2'}),'Synthesis Y3 does not report τ² for the random-effects analysis.');
assert.equal(synthesisIssueText({kind:'statistics_not_reproduced',synthesis_id:'Y3',model:'dersimonian_laird_random',field:'i2',recorded:10,recomputed:50}),'Synthesis Y3 reports I² 10 for the random-effects analysis; Canary gets 50.');
assert.equal(synthesisIssueText({kind:'swim_missing',synthesis_id:'Y1',field:'limitations'}),'Synthesis Y1 uses SWiM but does not state the limitations of its technique.');
assert.equal(synthesisIssueText({kind:'explanation_missing',synthesis_id:'Y1',field:'size'}),'Synthesis Y1 does not explain the size of the findings, which its results report.');
assert.match(html,/data-qa-study="SR2"/);
assert.match(html,/data-qa-claim="C1">C1</);
assert.match(html,/Synthesis issues \(1\)<\/p><ul><li>Synthesis Y2 is recorded more than once\./);
assert.equal(synthesesHtml({}),'');
const edition=(n,comparison)=>({number:n,sha256:'s'+n,recorded_at:'2026-11-28T10:00:00Z',results:{},studies:{},syntheses:{Y1:{comparison}},
  changes:n===1 ? [] : [{synthesis_id:'Y1',fields:['comparison'],before:{comparison:'Old'},after:{comparison}}]});
const editions=studyEditionsHtml({study_table_editions:[edition(1,'Old'),edition(2,'New')]});
assert.match(editions,/Synthesis Y1 · comparison/);
assert.match(editions,/&quot;syntheses&quot;: \{\s+&quot;Y1&quot;: \{\s+&quot;comparison&quot;: &quot;New&quot;/);
assert.doesNotMatch(studyEditionsHtml({study_table_editions:[{...edition(1,'Old'),syntheses:undefined},{...edition(2,'Old'),syntheses:undefined}]}),/syntheses/);
assert.ok(qaGraph({answer:{syntheses:graph.syntheses}}));
''')


def grouped(identifier, study, groups, basis='independent_groups'):
    record = result(id=identifier, study_id=study)
    return dict(record, outcome_result=dict(record['outcome_result'], estimate_basis=basis, groups=[
        {'group_id': name, 'value': {'text': mean, 'passage_ids': ['R1-p1']},
         'standard_deviation': None if sd is None else {'text': sd, 'passage_ids': ['R1-p1']},
         'denominator': {'text': size, 'passage_ids': ['R1-p1']}} for name, mean, sd, size in groups]))


def test_effect_sizes_from_group_statistics_match_reference_values():
    from canary import effect_sizes
    found = effect_sizes.computed(grouped('SR1', 'S1', [('G1', '12.3', '4.1', '40'), ('G2', '10.1', '3.9', '38')]))
    assert round(found['md']['estimate'], 4) == 2.2 and round(found['md']['standard_error'], 4) == 0.9058
    assert round(found['hedges_g']['estimate'], 4) == 0.5440 and round(found['hedges_g']['standard_error'], 4) == 0.2307
    assert round(found['cohens_d']['estimate'], 4) == 0.5495
    for groups in ([('G1', '12.3', None, '40'), ('G2', '10.1', '3.9', '38')], [('G1', '12.3', '0', '40'), ('G2', '10.1', '3.9', '38')],
                   [('G1', '12.3', '4.1', '1'), ('G2', '10.1', '3.9', '38')], [('G1', '12.3 (4.1)', '4.1', '40'), ('G2', '10.1', '3.9', '38')],
                   [('G1', '12.3', '4.1', '40')], [('G1', '1', '1', '9')] * 3):
        assert effect_sizes.computed(grouped('SR1', 'S1', groups)) is None
    assert [effect_sizes.measure(text) for text in (
        'Mean difference', 'MD (95% CI)', 'Difference in means', 'Standardised mean difference', "Hedges' g", "Cohen's d",
        'SMD', 'Risk ratio', 'Geometric mean ratio', 'Ratio of means', 'Standardised mortality ratio', 'Median difference',
        None)] == ['md', 'md', 'md', 'smd', 'hedges_g', 'cohens_d', 'smd', 'ratio', 'ratio', 'ratio', 'ratio', None, None]
    assert [effect_sizes.continuous(text) for text in ("Hedges' g", "Cohen's d", 'Means', 'Geometric mean ratio',
                                                       'Mean ratio', 'Median', 'Median difference', 'Risk ratio')] == [
        True, True, True, False, False, False, False, False]


def test_a_pooled_input_that_differs_from_its_groups_is_flagged_either_way_round():
    results = [grouped('SR1', 'S1', [('G1', '12.3', '4.1', '40'), ('G2', '10.1', '3.9', '38')]),
               grouped('SR2', 'S2', [('G1', '11.0', '3.0', '30'), ('G2', '10.0', '3.0', '30')])]

    def flagged(measure, first, second):
        record = statistical(inputs=[{'study_result_id': 'SR1', **first}, {'study_result_id': 'SR2', **second}])
        return [(i['study_result_id'], i['field'], i['recorded'], i['computed'])
                for i in synthesis.issues([dict(record, effect_measure=measure)], results, CLAIMS, VERSIONS)
                if i['kind'] == 'statistics_input_differs_from_groups']
    assert flagged('Mean difference', {'estimate': 2.2, 'standard_error': 0.91}, {'estimate': -1.0, 'standard_error': 0.77}) == []
    assert flagged('Mean difference', {'estimate': 3.0, 'standard_error': 1.5}, {'estimate': 1.0, 'standard_error': 0.77}) == [
        ('SR1', 'estimate', 3.0, 2.2), ('SR1', 'standard_error', 1.5, 0.9058)]
    assert flagged('Standardised mean difference', {'estimate': 0.544, 'standard_error': 0.231},
                   {'estimate': 2.2, 'standard_error': 0.91}) == [('SR2', 'estimate', 2.2, 0.329), ('SR2', 'standard_error', 0.91, 0.2599)]
    assert flagged('Risk ratio', {'estimate': 9.0, 'standard_error': 9.0}, {'estimate': 9.0, 'standard_error': 9.0}) == []
    missing_sd = [grouped('SR1', 'S1', [('G1', '12.3', None, '40'), ('G2', '10.1', '3.9', '38')]), results[1]]
    record = statistical(inputs=[{'study_result_id': 'SR1', 'estimate': 9, 'standard_error': 9},
                                 {'study_result_id': 'SR2', 'estimate': 1.0, 'standard_error': 0.77}])
    assert not [i for i in synthesis.issues([record], missing_sd, CLAIMS, VERSIONS) if i['kind'] == 'statistics_input_differs_from_groups']


def test_each_standardised_measure_is_checked_by_its_own_formula_and_a_difference_in_means_is_a_mean_difference():
    results = [grouped('SR1', 'S1', [('G1', '10', '2', '10'), ('G2', '8', '2', '10')]),
               grouped('SR2', 'S2', [('G1', '12.3', '4.1', '40'), ('G2', '10.1', '3.9', '38')])]

    def flagged(measure, estimate, error, second=(2.2, 0.91)):
        record = statistical(inputs=[{'study_result_id': 'SR1', 'estimate': estimate, 'standard_error': error},
                                     {'study_result_id': 'SR2', 'estimate': second[0], 'standard_error': second[1]}])
        return [(i['study_result_id'], i['field'], i['computed'], i['formula'])
                for i in synthesis.issues([dict(record, effect_measure=measure)], results, CLAIMS, VERSIONS)
                if i['kind'] == 'statistics_input_differs_from_groups']
    assert flagged("Cohen's d", 1.0, 0.4743, second=(0.5495, 0.2317)) == []
    assert flagged("Hedges' g", 1.0, 0.4743, second=(0.544, 0.2307)) == [('SR1', 'estimate', 0.9577, 'hedges_g')]
    assert flagged('Standardised mean difference', 1.0, 0.4743, second=(0.544, 0.2307)) == []
    assert flagged('Standardised mean difference', 3.0, 0.4743, second=(0.544, 0.2307)) == [('SR1', 'estimate', 0.9577, 'hedges_g')]
    assert flagged('Difference in means', 99, 1, second=(2.2, 0.91)) == [('SR1', 'estimate', 2.0, 'md'), ('SR1', 'standard_error', 0.8944, 'md')]
    assert flagged('Ratio of means', 99, 1) == []


def test_only_an_estimate_comparing_independent_groups_is_checked_against_them():
    def flagged(basis):
        results = [grouped('SR1', 'S1', [('G1', '12', '2', '2'), ('G2', '10', '2', '2')], basis=basis),
                   grouped('SR2', 'S2', [('G1', '11.0', '3.0', '30'), ('G2', '10.0', '3.0', '30')])]
        record = statistical(inputs=[{'study_result_id': 'SR1', 'estimate': 2.0, 'standard_error': 0.447},
                                     {'study_result_id': 'SR2', 'estimate': 1.0, 'standard_error': 0.77}])
        return [(i['study_result_id'], i['field'], i['computed'])
                for i in synthesis.issues([dict(record, effect_measure='Mean difference')], results, CLAIMS, VERSIONS)
                if i['kind'] == 'statistics_input_differs_from_groups']
    assert flagged('independent_groups') == [('SR1', 'standard_error', 2.0)]
    for basis in ('within_participants', 'adjusted', 'other', 'not_reported', None):
        assert flagged(basis) == [], basis
    older = grouped('SR1', 'S1', [('G1', '12', '2', '2'), ('G2', '10', '2', '2')])
    del older['outcome_result']['estimate_basis']
    from canary import effect_sizes
    assert effect_sizes.differences('md', {'estimate': 9.0, 'standard_error': 9.0}, older) == []


def test_synthesis_statistics_are_exact_decimal_text_checked_at_their_written_places():
    shape = coverage_protocol.investigation_schema()['properties']['syntheses']['items']['properties']['statistics']['anyOf'][0]
    assert shape['properties']['inputs']['items']['properties']['estimate'] == {'type': 'string'}
    assert shape['properties']['analyses']['items']['properties']['tau2'] == {'anyOf': [{'type': 'string'}, {'type': 'null'}]}
    assert 'exact decimal text' in coverage_protocol.research_prompt('Q', 'tools')
    assert [meta_analysis.figure(v) for v in ('0.10', '-1.25', '3', 2, 1.5)] == [0.1, -1.25, 3.0, 2.0, 1.5]
    assert [meta_analysis.figure(v) for v in ('1e-3', '+0.4', '.5', '01', '0.1\n', ' 2', 'NaN', True, float('inf'))] == [None] * 9
    assert meta_analysis.tolerance('0.10') < meta_analysis.tolerance(0.1)
    exported, = synthesis.export([as_text(statistical())], RESULTS)
    assert exported['statistics']['analyses'][0]['estimate'] == '3.0'
    assert [c['status'] for c in exported['reproduction']] == ['reproduced', 'reproduced']
    tighter = as_text(statistical())
    tighter['statistics']['analyses'][0]['lower'] = '1.60'
    assert [c['differences'] for c in synthesis.export([tighter], RESULTS)[0]['reproduction']][0] == [
        {'field': 'lower', 'recorded': '1.60', 'recomputed': 1.6141}]
    looser = as_text(statistical())
    looser['statistics']['analyses'][0]['lower'] = '1.6'
    assert synthesis.export([looser], RESULTS)[0]['reproduction'][0]['status'] == 'reproduced'


def test_the_dashboard_shows_text_statistics_exactly_as_written(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    pooled = as_text(statistical())
    pooled['statistics']['inputs'][0]['standard_error'] = '1.00'
    pooled['statistics']['analyses'][0]['lower'] = '1.614'
    graph = {'syntheses': synthesis.export([pooled], RESULTS), 'claims': [{'id': 'C1'}], 'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
const html=synthesesHtml(graph);
assert.match(html,/Inverse-variance fixed effect · primary: 3\.0 \[1\.614, 4\.39\] · Q 2\.0 · I² 50\.0% · τ² —<\/p>/);
assert.match(html,/<dt>Inputs<\/dt><dd><p>SR1 · 2 \(SE 1\.00\)<\/p>/);
''')


def figure_issues(record):
    return [{k: i[k] for k in ('field', 'recorded', 'model', 'study_result_id') if k in i}
            for i in synthesis.issues([record], RESULTS, CLAIMS, VERSIONS) if i['kind'] == 'figure_not_decimal']


def test_an_analysis_estimate_not_written_as_a_plain_decimal_is_flagged_and_never_reproduced():
    record = as_text(statistical())
    record['statistics']['analyses'][0]['estimate'] = '3e0'
    check = synthesis.export([record], RESULTS)[0]['reproduction'][0]
    assert (check['status'], check['not_decimal'], check['differences']) == ('not_decimal', ['estimate'], [])
    assert figure_issues(record) == [{'field': 'estimate', 'recorded': '3e0', 'model': 'inverse_variance_fixed'}]


def test_a_tau2_not_written_as_a_plain_decimal_is_flagged_not_reported_missing():
    record = as_text(statistical())
    record['statistics']['analyses'][1]['tau2'] = '1e-4'
    check = synthesis.export([record], RESULTS)[0]['reproduction'][1]
    assert (check['status'], check['unreported'], check['not_decimal']) == ('not_decimal', [], ['tau2'])
    assert figure_issues(record) == [{'field': 'tau2', 'recorded': '1e-4', 'model': 'dersimonian_laird_random'}]
    assert ('analysis_missing_variation', None) not in kinds([record])


def test_an_input_not_written_as_a_plain_decimal_is_flagged_and_no_analysis_is_reproduced():
    record = as_text(statistical(inputs=[{'study_result_id': 'SR1', 'estimate': 2, 'standard_error': 1},
                                         {'study_result_id': 'SR2', 'estimate': 4, 'standard_error': 1},
                                         {'study_result_id': 'SR3', 'estimate': 3, 'standard_error': 1}]))
    record['study_result_ids'] = ['SR1', 'SR2', 'SR3']
    results = RESULTS + [result(id='SR3', study_id='S3')]
    record['statistics']['inputs'][2]['standard_error'] = '1e0'
    checks = synthesis.export([record], results)[0]['reproduction']
    assert [(c['status'], c['not_decimal']) for c in checks] == [('not_decimal', ['SR3']), ('not_decimal', ['SR3'])]
    assert checks[0]['excluded'] == [{'study_result_id': 'SR3', 'reason': 'not_decimal'}]
    issues = synthesis.issues([record], results, CLAIMS, VERSIONS)
    assert [i['study_result_id'] for i in issues if i['kind'] == 'figure_not_decimal'] == ['SR3']
    assert not [i for i in issues if i['kind'] == 'invalid_statistics_input']


def test_the_dashboard_says_why_an_analysis_with_a_figure_not_written_as_a_decimal_is_not_reproduced(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    record = as_text(statistical())
    record['statistics']['analyses'][1]['tau2'] = '1e-4'
    graph = {'syntheses': synthesis.export([record], RESULTS), 'claims': [{'id': 'C1'}], 'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
const html=synthesesHtml(graph);
assert.match(html,/τ² 1e-4<\/p><p class="hint">Not reproduced: a figure is not plain decimal text · /);
assert.equal(synthesisIssueText({kind:'figure_not_decimal',synthesis_id:'Y1',model:'dersimonian_laird_random',field:'tau2',recorded:'1e-4'}),'Synthesis Y1 writes τ² of the random-effects analysis as “1e-4”, which is not plain decimal text; Canary cannot check it.');
assert.equal(synthesisIssueText({kind:'figure_not_decimal',synthesis_id:'Y1',study_result_id:'SR3',field:'standard_error',recorded:'1e0'}),'Synthesis Y1 writes the standard error for result SR3 as “1e0”, which is not plain decimal text; Canary cannot check it.');
''')


def test_a_decimal_too_large_to_be_a_finite_number_is_not_usable():
    from canary import meta_analysis
    huge = '1' + '0' * 400
    assert meta_analysis.figure(huge) is None and not meta_analysis.usable(huge)
    assert meta_analysis.figure('-' + huge) is None and meta_analysis.figure('0.10') == 0.1
    record = as_text(statistical())
    record['statistics']['analyses'][0]['estimate'] = huge
    check = synthesis.export([record], RESULTS)[0]['reproduction'][0]
    assert (check['status'], check['not_decimal']) == ('not_decimal', ['estimate'])
