import json

from canary import coverage_runtime as engine, research_bundle, research_spec, study_table
from test_corrections import researched


def field(*passage_ids):
    return {'text': 'Recorded detail.', 'passage_ids': list(passage_ids)}


def study(**changes):
    record = {'id': 'S1', 'citation': 'Rivera 2020; Rivera 2022', 'subject': 'participants', 'subject_count': 40,
              'reports': [{'reference_id': 'R1', 'kind': 'primary', 'status': 'confirmed', 'basis': 'Same trial registration.',
                           'passage_ids': ['R1-p1']},
                          {'reference_id': 'R2', 'kind': 'follow_up', 'status': 'uncertain', 'basis': 'Same site and enrolment years.',
                           'passage_ids': ['R2-p1']}],
              'characteristics': {'design': field('R1-p1'), 'setting': None, 'population': field('R2-p1'),
                                  'sample_size': field('R1-p1'), 'follow_up': field('R2-p1'), 'funding': None,
                                  'allocation': {'value': 'randomised', 'basis': 'Assigned by sealed envelopes.',
                                                 'passage_ids': ['R1-p1']}},
              'groups': [{'id': 'G1', 'description': field('R1-p1'), 'sample_size': field('R1-p1')}],
              'planned_variables': [{'name': 'Age', 'value': None}], 'shared_with': [], 'registrations': []}
    record.update(changes)
    return record


PASSAGES = {'R1-p1': {'reference_id': 'R1'}, 'R2-p1': {'reference_id': 'R2'}, 'R3-p1': {'reference_id': 'R3'}}
REFERENCES = {'R1': {}, 'R2': {}, 'R3': {}}
PLAN = {'other_variables': ['Age']}
REVIEWS = [{'work_id': 'R1', 'related_study_ids': ['S1']}, {'work_id': 'R2', 'related_study_ids': ['S1']}]


def kinds(studies, reviews=REVIEWS):
    found = study_table.issues(studies, references=REFERENCES, passages=PASSAGES, reviews=reviews, plan=PLAN)
    return sorted((issue['kind'], issue.get('field') or issue.get('reference_id') or issue.get('variable')
                   or issue.get('shared_study_id')) for issue in found)


def test_a_study_with_two_reports_and_cited_characteristics_has_no_issues():
    assert kinds([study()]) == []


def test_study_passages_come_from_the_study_reports():
    characteristics = dict(study()['characteristics'], setting=field('R3-p1'), funding=field())
    assert kinds([study(characteristics=characteristics)]) == [('lacks_study_passage', 'funding'),
                                                               ('undeclared_study_report', 'setting')]


def test_reports_groups_variables_and_shared_studies_are_checked():
    record = study(groups=study()['groups'] * 2, planned_variables=[],
                   reports=[*study()['reports'], {'reference_id': 'R9', 'status': 'disputed', 'basis': 'Title only.',
                                                  'passage_ids': ['R1-p1']}],
                   shared_with=[{'study_id': 'S7', 'shares': 'datasets', 'status': 'uncertain',
                                 'basis': 'Same registry extract.', 'passage_ids': ['R1-p9']}])
    assert kinds([record]) == [('duplicate_study_group', None), ('missing_planned_variable', 'Age'),
                               ('missing_study_passage', 'shared with S7'), ('missing_study_report', 'R9'),
                               ('undeclared_study_report', 'report R9'), ('unknown_shared_study', 'S7')]
    link = {'study_id': 'S1', 'shares': 'specimens', 'status': 'uncertain', 'basis': 'Same lab.', 'passage_ids': ['R1-p1']}
    repeated = study(planned_variables=study()['planned_variables'] * 2, shared_with=[link, dict(link, basis='Same batch.')])
    found = study_table.issues([repeated, study(id='S1')], references={'R1': {}, 'R2': {}}, passages=PASSAGES, reviews=[],
                               plan={'other_variables': ['Age']})
    assert {'kind': 'duplicate_planned_variable', 'study_id': 'S1', 'variable': 'Age'} in found
    assert {'kind': 'duplicate_shared_link', 'study_id': 'S1', 'shared_study_id': 'S1', 'shares': 'specimens'} in found


def test_every_included_report_belongs_to_the_study_its_review_names():
    reviews = [{'work_id': 'R1', 'related_study_ids': ['S2']}, {'work_id': 'R2', 'related_study_ids': ['S1']},
               {'work_id': 'R3', 'related_study_ids': []}]
    assert kinds([study()], reviews) == [('report_without_study', 'R3'), ('study_membership_mismatch', 'R1')]


def test_a_study_may_record_a_review_as_a_secondary_report_of_its_trial():
    reviews = [{'work_id': 'R1', 'related_study_ids': ['S1']}]
    review = {'reference_id': 'R1', 'status': 'confirmed', 'basis': 'The review describes this trial.', 'passage_ids': ['R1-p1']}
    trial = lambda *kinds: study(id='S2', reports=[dict(review, kind=kind) for kind in kinds])
    mismatches = lambda *studies: [i for i in study_table.issues(list(studies), references={'R1': {}, 'R2': {}}, passages=PASSAGES,
                                                                 reviews=reviews, plan={}) if i['kind'] == 'study_membership_mismatch']
    assert mismatches(study(), trial('other')) == []
    assert mismatches(study(), trial('secondary_analysis'), dict(trial('other'), id='S3')) == []
    for added in (trial('primary'), trial('other', 'primary'), trial(None), trial(['other'])):
        assert mismatches(study(), added) == [{'kind': 'study_membership_mismatch', 'reference_id': 'R1',
                                               'review_study_ids': ['S1'], 'study_ids': ['S1', 'S2']}]
    assert [i['reference_id'] for i in mismatches(trial('other'))] == ['R1']
    assert list(study_table.recorded_accounting_issues([study(), trial('other')], reviews)) == [
        {'kind': 'study_membership_mismatch', 'reference_id': 'R1', 'review_study_ids': ['S1'], 'study_ids': ['S1', 'S2']}]


def test_study_defects_are_reported_without_withholding_claims(tmp_path):
    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    run = engine.read(tmp_path / 'run.json')
    engine.write(tmp_path / 'run.json', dict(run, minimum_papers=1, study_table_version=1))
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    passage = engine.read(tmp_path / 'reviewed-papers.json')[0]['passage_ids_read'][0]
    raw['studies'] = [study(id='F1', subject_count=None, planned_variables=[],
                           reports=[{'reference_id': 'W1', 'status': 'confirmed', 'basis': 'Single report.',
                                     'passage_ids': [passage]}],
                           characteristics=dict(study()['characteristics'], design=field(passage), population=None,
                                                sample_size=None, follow_up=field('W1-missing'),
                                                allocation=dict(study()['characteristics']['allocation'], passage_ids=[passage])),
                           groups=[])]
    engine.write(tmp_path / 'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    mechanical = payload['mechanical_audit']
    assert mechanical['issues'] == ['Study table: missing study passage (study id F1, field follow_up, passage id W1-missing)',
                                    'Study table: study membership mismatch (reference id W1, review study ids [], study ids [\'F1\'])']
    assert mechanical['claim_blocking_issues'] == [] and mechanical['claim_issues'] == {}
    assert payload['studies'] == raw['studies']


def test_exported_studies_keep_their_passages_and_binding_issues(tmp_path):
    from canary import coverage_export

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), study_table_version=1))
    passage = engine.read(tmp_path / 'reviewed-papers.json')[0]['passage_ids_read'][0]
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    raw['studies'] = [study(id='F1', planned_variables=[], groups=[],
                           reports=[{'reference_id': 'W1', 'status': 'confirmed', 'basis': 'Single report.',
                                     'passage_ids': [passage]}],
                           characteristics={name: None for name in study_table.CHARACTERISTICS} | {'design': field(passage)})]
    engine.write(tmp_path / 'investigation.json', raw)
    graph = coverage_export.export_bundle(tmp_path)['answer']
    exported, = graph['studies']
    assert exported['characteristics']['design'] == {'value': 'Recorded detail.', 'paragraph_ids': [passage]}
    assert exported['characteristics']['setting'] is None
    assert passage in {p['id'] for p in graph['passages']}
    assert [i['kind'] for i in graph['binding_issues'] if 'study' in i['kind']] == ['study_membership_mismatch']


def test_runs_started_before_the_study_table_skip_its_checks(tmp_path):
    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), minimum_papers=1))
    engine.write(tmp_path / 'investigation.json', dict(json.loads((tmp_path / 'investigation.json').read_text()), studies=[]))
    assert engine.bind_payload(tmp_path)['mechanical_audit']['pass']
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), study_table_version=1))
    assert engine.bind_payload(tmp_path)['mechanical_audit']['issues'] == [
        'Study table: report without study (reference id W1, review study ids [])']


def test_a_group_without_a_cited_description_keeps_its_sample_size():
    import jsonschema
    from canary import coverage_protocol

    shape = coverage_protocol.investigation_schema()['properties']['studies']['items']
    record = study(groups=[{'id': 'G1', 'description': None, 'sample_size': field('R1-p1')}])
    jsonschema.Draft202012Validator(shape).validate(record)
    assert kinds([record]) == []


def test_a_subject_total_counts_each_study_once():
    first = study(subject_count=40)
    later = study(id='S2', subject_count=25, reports=[{'reference_id': 'R3', 'status': 'confirmed',
                                                      'basis': 'Separate cohort.', 'passage_ids': ['R3-p1']}])
    assert study_table.summary([first, later]) == {'studies': 2, 'reports': 3, 'subjects': [
        {'subject': 'participants', 'studies': 2, 'reasons': [], 'total': 65}]}
    shared = dict(later, shared_with=[{'study_id': 'S1', 'shares': 'participants', 'status': 'uncertain',
                                       'basis': 'Overlapping enrolment.', 'passage_ids': ['R3-p1']}])
    unknown = dict(first, subject_count=None, shared_with=[{'study_id': 'S2', 'shares': 'participants',
                                                           'status': 'confirmed', 'basis': 'Same registry.',
                                                           'passage_ids': ['R1-p1']}])
    subjects, = study_table.summary([unknown, shared])['subjects']
    assert subjects['total'] is None
    assert subjects['reasons'] == ['Study S1 has no single total of participants: Recorded detail.',
                                   'Studies S1 and S2 share participants, so their counts of participants may overlap.']
    unsized = dict(unknown, shared_with=[], characteristics=dict(unknown['characteristics'], sample_size=None))
    assert study_table.summary([unsized])['subjects'][0]['reasons'] == ['Study S1 has no single total of participants.']
    linked = dict(shared, shared_with=[dict(shared['shared_with'][0], shares='datasets')])
    assert study_table.summary([first, linked])['subjects'][0]['reasons'] == [
        'Studies S1 and S2 share datasets, so their counts of participants may overlap.']
    repeated, = study_table.summary([first, first])['subjects']
    assert repeated['total'] is None and repeated['reasons'] == ['Study S1 is recorded more than once.']
    specimens = study(id='S3', subject='specimens', subject_count=12, reports=[])
    assert [s['total'] for s in study_table.summary([first, specimens])['subjects']] == [40, 12]


def test_the_study_table_is_served_with_its_summary_and_issues(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from canary import dashboard, runs

    answer = {'studies': [{'id': 'S1'}], 'study_summary': {'studies': 1, 'reports': 0, 'subjects': []},
              'study_results': [{'id': 'SR1'}], 'protocol_outcomes': [{'id': 'O1'}], 'study_table_editions': [{'number': 1}],
              'binding_issues': [{'kind': 'report_without_study', 'section': 'studies'}, {'kind': 'lacks_evidence'}]}
    handler = object.__new__(dashboard.Handler)
    handler.supervisor = SimpleNamespace(root=tmp_path, registry=None)
    handler.dashboard_enabled = True
    responses = []
    handler._send = lambda *args: responses.append(args)
    monkeypatch.setattr(runs, 'get', lambda key, registry: {'key': key, 'bundle': str(tmp_path)} if key == 'review' else None)
    monkeypatch.setattr(dashboard, 'research_for_row', lambda row, supervisor: ({'answer': answer}, False))
    for path in ('/api/runs/review/studies', '/api/runs/missing/studies'):
        handler.path = path
        handler.do_GET()
    answer.pop('studies')
    handler.path = '/api/runs/review/studies'
    handler.do_GET()
    assert [status for status, _ in responses] == [200, 404, 409]
    assert responses[0][1] == {'key': 'review', 'studies': [{'id': 'S1'}], 'summary': answer['study_summary'],
                               'results': [{'id': 'SR1'}], 'protocol_outcomes': [{'id': 'O1'}], 'editions': [{'number': 1}],
                               'issues': [{'kind': 'report_without_study', 'section': 'studies'}]}


def test_the_dashboard_shows_each_study_with_its_reports_and_unknown_total(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}],
             'studies': study_table.export([study(subject_count=None, reports=study()['reports'][:1])]),
             'study_summary': study_table.summary([study(subject_count=None)]),
             'binding_issues': [{'kind': 'report_without_study', 'section': 'studies', 'reference_id': 'R3',
                                 'review_study_ids': []}],
             'secondary_kinds': list(study_table.SECONDARY_KINDS),
             'recorded_mismatch': study_table.message({'kind': 'study_membership_mismatch', 'reference_id': 'R1',
                                                       'review_study_ids': ['W'], 'study_ids': ['S1', 'W']}),
             'recorded_elsewhere': study_table.message({'kind': 'study_membership_mismatch', 'reference_id': 'R1',
                                                        'review_study_ids': ['S1'], 'study_ids': ['S1', 'S9']})}
    run_dashboard(tmp_path, graph, r'''
const html=studyTableHtml(graph);
assert.match(html,/Studies · 1 from 2 reports/);
assert.match(html,/Total participants unknown <span class="hint">across 1 study<\/span>/);
assert.match(html,/Why the total is unknown \(1\)<\/summary><ul><li>Study S1 has no single total/);
assert.match(html,/Study S1 has no single total of participants: Recorded detail\./);
assert.match(html,/R1 · primary report · confirmed<\/p>(?!<p class="hint">Recorded as a secondary)/);
const secondary=studyTableHtml({...graph,studies:[{...graph.studies[0],reports:[{...graph.studies[0].reports[0],kind:'other'}]}]});
assert.match(secondary,/R1 · other report · confirmed<\/p><p class="hint">Recorded as a secondary report of this study\. It is not counted against the studies its review names\.<\/p>/);
const mixed=studyTableHtml({...graph,studies:[{...graph.studies[0],reports:[{...graph.studies[0].reports[0],kind:'other'},graph.studies[0].reports[0]]}]});
assert.doesNotMatch(mixed,/Recorded as a secondary report/);
assert.deepEqual(SECONDARY_REPORT_KINDS,graph.secondary_kinds);
const withheld=studyTableHtml({...graph,studies:[{...graph.studies[0],reports:[{...graph.studies[0].reports[0],kind:'other'}]}],verification:{study_accounting_issues:[graph.recorded_mismatch]}});
assert.match(withheld,/R1 · other report · confirmed<\/p><p class="hint" role="note">Recorded as a secondary report of this study\. This run checked it under the earlier rule, which counted it against the studies its review names as a study membership mismatch; that recorded verdict stands for this run\.<\/p>/);
assert.doesNotMatch(withheld,/It is not counted against/);
const elsewhere=studyTableHtml({...graph,studies:[{...graph.studies[0],reports:[{...graph.studies[0].reports[0],kind:'other'}]}],verification:{study_accounting_issues:[graph.recorded_elsewhere]}});
assert.match(elsewhere,/It is not counted against the studies its review names\./);
S.selected='run'; S.assessments.run={studies:[{study_id:'S1',assessments:[],reports:[{reference_id:'R1',held:false,status:'not retrieved',reason:'Paywalled',read_by:'the reviewer'}]}]};
const unheldOther=studyTableHtml({...graph,studies:[{...graph.studies[0],reports:[{...graph.studies[0].reports[0],kind:'other'}]}]});
assert.match(unheldOther,/<p>R1 · other report · <strong>not retrieved<\/strong><\/p><p class="hint">Paywalled\.[^<]*<\/p><p class="hint">Recorded as a secondary report of this study\. It is not counted against/);
const unheldPrimary=studyTableHtml(graph);
assert.match(unheldPrimary,/<p>R1 · primary report · <strong>not retrieved<\/strong><\/p>/);
assert.doesNotMatch(unheldPrimary,/Recorded as a secondary report/);
S.assessments={}; S.selected=null;
assert.match(html,/<details class="study-record" data-detail="study-S1"><summary>S1 · [^<]* <span class="hint">participants not counted · 1 report · 0 results<\/span>/);
assert.match(html,/<dt>Subjects<\/dt><dd><span class="muted">Not counted/);
assert.match(html,/data-qa-passage="R1-p1"/);
assert.match(html,/<div class="study-callout" role="alert"><p>Study table issues \(1\)<\/p><ul><li>Included report R3 belongs to no study; its review names no study/);
assert.doesNotMatch(html,/R2-p1/);
assert.equal(studyTableHtml({}),'');
const sized=studyTableHtml({...graph,studies:[{...graph.studies[0],groups:[{id:'G1',description:null,sample_size:{value:'n = 40',paragraph_ids:['R1-p1']}}]}]});
assert.match(sized,/G1<\/p><span class="muted">Not reported<\/span><button[^>]*data-correct-value="value:study:S1\/groups\/0\/description"[^>]*>Correct<\/button><p class="hint">Sample size<\/p><p>n = 40<\/p><div class="source-actions"><button[^>]*data-qa-passage="R1-p1"/);
assert.equal(qaGraph({answer:{studies:graph.studies}}).studies,graph.studies);
''')


VERSIONS = [{'sha256': 'V1', 'number': 1, 'outcomes': [
    {'id': 'O1', 'name': 'Breaking force', 'unit': 'N', 'time_point': '24 hours', 'effect_measure': 'mean difference'}]}]


def result(**changes):
    record = {'id': 'SR1', 'reference_ids': ['R1'], 'study_id': 'S1', 'compares_randomised_arms': 'yes',
              'outcome': {'id': 'O1', 'protocol_version': 'V1'},
              'fields': {'units': {'text': 'N', 'passage_ids': ['R1-p1']}},
              'outcome_result': {'time_point': field('R1-p1') | {'text': '24  Hours'},
                                 'effect_measure': field('R1-p1') | {'text': 'Mean difference'},
                                 'groups': [{'group_id': 'G1', 'value': field('R1-p1'), 'denominator': field('R1-p1')}],
                                 'estimate': field('R1-p1'), 'precision': None,
                                 'larger_value_favours': {'group_id': 'G1', 'basis': 'Higher force is stronger.',
                                                          'passage_ids': ['R1-p1']}}}
    record.update(changes)
    return record


def result_kinds(results, versions=VERSIONS):
    found = study_table.result_issues(results, [study()], versions=versions, passages=PASSAGES)
    return sorted((issue['kind'], issue.get('field') or issue.get('group_id') or issue.get('outcome_id')
                   or issue.get('protocol_version') or issue.get('study_id')) for issue in found)


def test_a_result_follows_its_study_and_the_protocol_outcome_version():
    assert result_kinds([result()]) == []


def test_a_result_that_departs_from_the_protocol_definition_is_flagged():
    recorded = dict(result()['outcome_result'], time_point=field('R1-p1') | {'text': '48 hours'})
    assert study_table.result_issues([result(outcome_result=recorded)], [study()], versions=VERSIONS, passages=PASSAGES) == []
    stated = dict(recorded, protocol_agreement={'time_point': 'differs', 'effect_measure': 'same',
                                                'explanation': 'The study tested at 48 hours only.'})
    found = study_table.result_issues([result(outcome_result=stated)], [study()], versions=VERSIONS, passages=PASSAGES)
    assert found == [{'kind': 'outcome_departs_from_protocol', 'study_result_id': 'SR1', 'study_id': 'S1',
                      'field': 'time_point', 'protocol_value': '24 hours', 'recorded_value': '48 hours',
                      'explanation': 'The study tested at 48 hours only.'}]
    for unit, expected in (('N/mm²', []), ('N / mm^2', []), ('None', [('outcome_definition_mismatch', 'unit')]),
                           ('MPa for strength; percent for gains', [('outcome_definition_mismatch', 'unit')])):
        assert result_kinds([result(fields={'units': {'text': unit, 'passage_ids': ['R1-p1']}})],
                            [dict(VERSIONS[0], outcomes=[dict(VERSIONS[0]['outcomes'][0], unit='MPa')])]) == expected
    assert result_kinds([result(fields={'units': {'text': 'mN', 'passage_ids': ['R1-p1']}})]) == [
        ('outcome_definition_mismatch', 'unit')]
    assert result_kinds([result(outcome={'id': 'O9', 'protocol_version': 'V1'})]) == [
        ('missing_planned_outcome', 'O1'), ('unknown_protocol_outcome', 'O9')]
    assert result_kinds([result(outcome={'id': 'O1', 'protocol_version': 'V0'})]) == [('unknown_protocol_version', 'V0')]
    assert result_kinds([result(outcome_result=None)]) == [('missing_outcome_result', 'O1')]


def test_a_result_stays_within_its_study_groups_and_reports():
    recorded = dict(result()['outcome_result'], groups=[{'group_id': 'G4', 'value': field('R3-p1'), 'denominator': None}])
    assert result_kinds([result(reference_ids=['R1', 'R3'], outcome_result=recorded)]) == [
        ('result_outside_study', 'S1'), ('unknown_result_group', 'G4')]
    assert result_kinds([result(study_id='S8')]) == [('missing_planned_outcome', 'O1'), ('unknown_result_study', 'S8')]
    unplanned = result(outcome=None, outcome_result=None)
    assert result_kinds([unplanned]) == [('missing_planned_outcome', 'O1')]


def test_an_outcome_named_in_words_links_to_the_latest_protocol_version():
    versions = VERSIONS + [{'sha256': 'V2', 'number': 2, 'outcomes': [
        {'id': 'O1', 'name': 'Breaking force'}, {'id': 'O2', 'name': 'Elongation'}, {'id': 'O3', 'name': 'elongation '}]}]
    linked = study_table.resolve_outcomes([result(outcome='  breaking   FORCE'), result(outcome='Breaking forse'),
                                           result(outcome='Elongation'), result(outcome={'id': 'O1', 'protocol_version': 'V1'}),
                                           result(outcome=None)], versions)
    assert [r['outcome'] for r in linked] == [
        {'id': 'O1', 'protocol_version': 'V2', 'name': '  breaking   FORCE'},
        {'id': None, 'protocol_version': 'V2', 'name': 'Breaking forse'},
        {'id': None, 'protocol_version': 'V2', 'name': 'Elongation'},
        {'id': 'O1', 'protocol_version': 'V1'}, None]
    assert study_table.resolve_outcomes([result(outcome='Breaking force')], [])[0]['outcome'] == {
        'id': None, 'protocol_version': None, 'name': 'Breaking force'}
    unrecorded = study_table.resolve_outcomes([result(outcome='Breaking force')], [])
    assert [(i['kind'], i.get('outcome_name')) for i in study_table.result_issues(
        unrecorded, [study()], versions=[], passages=PASSAGES) if 'protocol' in i['kind']] == [
        ('unknown_protocol_outcome', 'Breaking force')]
    found = study_table.result_issues(linked[1:2], [study()], versions=versions, passages=PASSAGES)
    assert {'kind': 'unknown_protocol_outcome', 'study_result_id': 'SR1', 'study_id': 'S1', 'outcome_id': None,
            'outcome_name': 'Breaking forse'} in found


def test_the_dashboard_shows_an_outcome_result_with_its_protocol_version(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    exported = dict(result(), fields={}, **study_table.export_result(result()))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'study_results': [exported],
             'protocol_outcomes': [dict(VERSIONS[0]['outcomes'][0], protocol_version='V1', protocol_version_number=1)],
             'binding_issues': [{'kind': 'outcome_definition_mismatch', 'section': 'studies', 'study_result_id': 'SR1',
                                 'field': 'unit', 'protocol_value': 'N', 'recorded_value': 'kN'}]}
    run_dashboard(tmp_path, graph, r'''
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/Planned outcome<\/dt><dd><p>Breaking force<\/p><p class="hint">Protocol version V1 · unit: N · time point: 24 hours · effect measure: mean difference/);
assert.match(html,/Result SR1 unit is kN; the protocol defines N\./);
assert.match(outcomeResultHtml({...graph,binding_issues:[{kind:'outcome_departs_from_protocol',section:'studies',study_result_id:'SR1',field:'effect_measure',protocol_value:'mean difference',recorded_value:'Group means.',explanation:'Means only.'}]},graph.study_results[0]),/differs from the protocol \(mean difference\): Group means\. Means only\./);
assert.match(outcomeResultHtml(graph,{...graph.study_results[0],outcome_result:{...graph.study_results[0].outcome_result,larger_value_favours:{group_id:null,basis:'Higher is stronger.',paragraph_ids:[]}}}),/A larger value favours<\/dt><dd><p>No specific group<\/p><p class="hint">Higher is stronger\./);
assert.match(html,/G1 denominator/);
const differs={...graph.study_results[0],outcome_result:{...graph.study_results[0].outcome_result,protocol_agreement:{time_point:'same',effect_measure:'differs',explanation:'Means only.'}}};
assert.match(outcomeResultHtml(graph,differs),/Protocol time point<\/dt><dd><p>24 hours<\/p><p class="hint">The model judged the study's time point to match<\/p>/);
assert.match(outcomeResultHtml(graph,differs),/Protocol effect measure<\/dt><dd><p>mean difference<\/p><p class="hint">The model judged the study's effect measure to differ: Means only\.<\/p>/);
assert.match(html,/Protocol time point<\/dt><dd><p>24 hours<\/p><p class="hint">No comparison recorded/);
assert.match(html,/A larger value favours<\/dt><dd><p>G1<\/p>/);
assert.match(html,/Precision<\/dt><dd><span class="muted">Not reported/);
assert.equal(outcomeResultHtml(graph,{id:'X'}),'');
assert.equal(studyIssueText({kind:'duplicate_shared_link',study_id:'S1',shared_study_id:'S2',shares:'specimens'}),'Study S1 records sharing specimens with study S2 more than once.');
assert.equal(studyIssueText({kind:'duplicate_planned_variable',study_id:'S1',variable:'Age'}),'Study S1 records planned variable Age more than once.');
assert.equal(studyIssueText({kind:'unknown_protocol_version',study_result_id:'SR1',protocol_version:null}),'Result SR1 cites no protocol version.');
assert.match(outcomeResultHtml(graph,{...graph.study_results[0],outcome:{id:null,protocol_version:null,name:'Breaking forse'}}),/Planned outcome<\/dt><dd><p>Breaking forse<\/p><p class="hint">Protocol version not recorded · not linked to a protocol outcome<\/p>/);
assert.match(outcomeResultHtml(graph,{...graph.study_results[0],outcome:{id:null,protocol_version:'V1',name:'Breaking forse'}}),/<p>Breaking forse<\/p><p class="hint">Protocol version V1 · not linked to a protocol outcome<\/p>/);
assert.equal(studyIssueText({kind:'unknown_protocol_outcome',study_result_id:'SR1',outcome_id:null,outcome_name:'Breaking force',protocol_version:null}),'Result SR1 names outcome “Breaking force”, but no review protocol is recorded.');
assert.equal(studyIssueText({kind:'unknown_protocol_outcome',study_result_id:'SR1',outcome_id:null,outcome_name:'Breaking forse'}),'Result SR1 names outcome “Breaking forse”, which does not match exactly one outcome in the latest protocol version.');
''')


def test_result_checks_read_the_saved_protocol(tmp_path):
    from canary import review_protocol

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), minimum_papers=1, study_table_version=1))
    plan = engine.read(tmp_path / 'question-plan.json')
    review_protocol.save_plan(tmp_path, dict(plan, outcomes=[{'name': 'Breaking force', 'unit': 'N', 'time_point': None,
                                                              'effect_measure': None}]))
    version = review_protocol.versions(tmp_path / review_protocol.FILE)[-1]
    passage = engine.read(tmp_path / 'reviewed-papers.json')[0]['passage_ids_read'][0]
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    raw['studies'] = [study(id='F1', planned_variables=[], groups=[],
                           reports=[{'reference_id': 'W1', 'status': 'confirmed', 'basis': 'Single report.',
                                     'passage_ids': [passage]}],
                           characteristics={name: None for name in study_table.CHARACTERISTICS})]
    engine.write(tmp_path / 'reviewed-papers.json', [dict(engine.read(tmp_path / 'reviewed-papers.json')[0],
                                                          related_study_ids=['F1'])])
    raw['study_results'] = [{'id': 'SR1', 'reference_ids': ['W1'], 'result_type': 'measured', 'version_or_cohort_note': '',
                             'fields': {'units': {'text': 'kN', 'passage_ids': [passage]}}, 'study_id': 'F1',
                             'outcome': {'id': version['outcomes'][0]['id'], 'protocol_version': version['sha256']},
                             'outcome_result': {'time_point': None, 'effect_measure': None, 'groups': [],
                                                'estimate': None, 'precision': None, 'larger_value_favours': None}}]
    engine.write(tmp_path / 'investigation.json', raw)
    assert engine.bind_payload(tmp_path)['mechanical_audit']['issues'] == [
        'Study table: outcome definition mismatch (study result id SR1, study id F1, field unit, protocol value N, '
        'recorded value kN)']


def test_result_passages_come_from_the_result_references():
    recorded = dict(result()['outcome_result'], time_point=field('R2-p1') | {'text': '24 hours'})
    assert result_kinds([result(outcome_result=recorded)]) == [('undeclared_result_reference', 'time_point')]


def test_an_unreadable_protocol_leaves_outcome_versions_unchecked():
    assert result_kinds([result(outcome={'id': 'O1', 'protocol_version': 'V0'})], versions=None) == []
    assert result_kinds([result(outcome_result=None)], versions=None) == [('missing_outcome_result', 'O1')]


def test_a_result_citing_an_earlier_protocol_version_is_listed():
    amended = [*VERSIONS, {'sha256': 'V2', 'number': 2, 'outcomes': VERSIONS[0]['outcomes']}]
    found = study_table.result_issues([result()], [study()], versions=amended, passages=PASSAGES)
    assert found == [{'kind': 'superseded_protocol_version', 'study_result_id': 'SR1', 'study_id': 'S1',
                      'protocol_version': 'V1', 'version_number': 1, 'latest_version_number': 2}]


def test_results_and_issues_naming_an_unrecorded_study_appear_above_the_studies(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    orphan = dict(result(study_id='S8'), fields={})
    issues = [dict(i, section='studies') for i in study_table.result_issues([orphan], [study()], versions=VERSIONS,
                                                                           passages=PASSAGES)]
    graph = {'passages': [], 'studies': study_table.export([study()]), 'study_summary': study_table.summary([study()]),
             'study_results': [orphan], 'binding_issues': issues}
    run_dashboard(tmp_path, graph, r'''
const html=studyTableHtml(graph);
const [above]=html.split('<div class="study-records"');
assert.match(above,/Result SR1 names study S8, which is not recorded\./);
assert.match(above,/Results naming an unrecorded study<\/p><div class="source-actions"><button[^>]*data-qa-study="SR1"/);
assert.doesNotMatch(html,/names group/);
''')


def calculated(text='0.12', formula='mean * 9.81 / 1000', passage='R1-p1'):
    return {'text': text, 'passage_ids': [], 'origin': 'calculated',
            'calculation': {'inputs': [{'name': 'mean', 'value': '12.5', 'unit': 'kgf', 'passage_ids': [passage]}],
                            'formula': formula, 'assumptions': ['Standard gravity.']}}


def test_calculated_values_are_re_run_and_mismatches_listed():
    import jsonschema
    from canary import coverage_protocol

    shape = coverage_protocol.investigation_schema()['properties']['study_results']['items']
    for value, kinds_found in ((calculated(), []), (calculated('0.13'), [('calculation_not_reproduced', 'estimate')]),
                               (calculated(passage='R3-p1'), [('undeclared_result_reference', 'estimate input mean')]),
                               (dict(calculated(), calculation=None), [('calculation_missing', 'estimate')])):
        record = result(outcome_result=dict(result()['outcome_result'], estimate=value))
        jsonschema.Draft202012Validator(shape).validate(dict(record, outcome='Breaking force', result_type='measured', version_or_cohort_note='',
            fields={k: None for k in shape['properties']['fields']['properties']},
            outcome_result=dict(record['outcome_result'], groups=[], time_point=None, effect_measure=None, qualitative=None,
                                availability={'status': 'reported', 'basis': 'Table 2.', 'passage_ids': ['R1-p1']},
                                protocol_agreement={'time_point': 'same', 'effect_measure': 'same', 'explanation': ''},
                                precision=precision('standard_error', number={'text': '0.1', 'passage_ids': ['R1-p1'],
                                                                             'origin': 'reported', 'calculation': None}),
                                larger_value_favours=None, estimate_basis='not_reported', outcome_kind=None,
                                timing=None, quantities=[])))
        assert result_kinds([record]) == kinds_found


def test_a_calculation_with_a_repeated_input_name_stays_pending():
    value = calculated()
    value['calculation']['inputs'].append(dict(value['calculation']['inputs'][0], value='99'))
    assert study_table.calculation_check(value) == {'status': 'pending', 'computed': None,
                                                    'reason': 'Input mean is recorded more than once.'}


def test_a_calculation_canary_cannot_run_stays_pending():
    assert study_table.calculation_check(calculated())['status'] == 'reproduced'
    pending = study_table.calculation_check(calculated(formula='median_to_mean(mean)'))
    assert pending == {'status': 'pending', 'computed': None, 'reason': 'Formula uses unsupported syntax: Call'}
    word = dict(calculated(), calculation=dict(calculated()['calculation'], inputs=[
        dict(calculated()['calculation']['inputs'][0], value='twelve')]))
    assert study_table.calculation_check(word)['reason'] == 'Input mean is not a plain number: twelve'
    for value in ('nan', 'inf', '-inf', '1' + '0' * 400):
        unbounded = dict(calculated(), calculation=dict(calculated()['calculation'], inputs=[
            dict(calculated()['calculation']['inputs'][0], value=value)]))
        assert study_table.calculation_check(unbounded) == {
            'status': 'pending', 'computed': None, 'reason': f'Input mean is not a plain number: {value}'}
    for text in ('about 0.12', 'nan'):
        assert study_table.calculation_check(calculated(text))['status'] == 'pending'
    assert study_table.calculation_check(calculated('1.2e-1'))['status'] == 'reproduced'
    assert study_table.calculation_check(calculated('1e-3'))['status'] == 'not_reproduced'
    assert study_table.calculation_check({'text': '4', 'origin': 'reported'}) is None
    assert result_kinds([result(outcome_result=dict(result()['outcome_result'],
                                                    estimate=calculated(formula='median_to_mean(mean)')))]) == []


def test_the_dashboard_shows_a_calculation_and_its_check(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    record = result(outcome_result=dict(result()['outcome_result'], estimate=calculated('0.13'),
                                        precision=calculated(formula='convert(mean)')))
    exported = dict(record, fields={}, **study_table.export_result(record))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'study_results': [exported], 'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/0.13 <span class="hint">Calculated<\/span>/);
assert.match(html,/Calculation · does not reproduce/);
assert.match(html,/mean = 12.5 kgf/);
assert.match(html,/Formula: <code>mean \* 9.81 \/ 1000<\/code>/);
assert.match(html,/Assumption: Standard gravity./);
assert.match(html,/Canary computes 0.122625, which does not match the recorded value/);
assert.match(html,/Calculation · verification pending/);
assert.match(html,/Verification pending: Formula uses unsupported syntax: Call/);
''')


def availability(status, *passage_ids):
    return {'status': status, 'basis': 'Methods section.', 'passage_ids': list(passage_ids)}


def test_each_planned_outcome_is_recorded_with_its_availability():
    empty = dict(result()['outcome_result'], groups=[], estimate=None, precision=None, larger_value_favours=None)
    cases = ((dict(empty, availability=availability('not_measured', 'R1-p1')), []),
             (dict(empty, availability=availability('measured_not_reported')),
              [('missing_availability_evidence', 'S1')]),
             (dict(empty, availability=availability('unclear')), []),
             (dict(empty, availability=availability('reported', 'R1-p1')), [('reported_result_without_value', 'S1')]),
             (dict(empty, availability=availability('reported', 'R1-p1'), qualitative=field('R1-p1')), []),
             (dict(result()['outcome_result'], availability=availability('not_measured', 'R1-p1')),
              [('unavailable_result_with_value', 'S1')]),
             (dict(empty, availability=availability('unclear', 'R3-p1')), [('undeclared_result_reference', 'availability')]))
    for recorded, expected in cases:
        assert result_kinds([result(outcome_result=recorded)]) == expected
    found = study_table.result_issues([], [study()], versions=VERSIONS, passages=PASSAGES)
    assert found == [{'kind': 'missing_planned_outcome', 'study_id': 'S1', 'outcome_id': 'O1', 'outcome': 'Breaking force'}]


def test_the_dashboard_shows_missing_results_in_words(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    record = result(outcome_result=dict(result()['outcome_result'], groups=[], estimate=None, precision=None,
                                        larger_value_favours=None, qualitative=field('R1-p1') | {'text': 'Fewer fractures.'},
                                        availability=availability('measured_not_reported', 'R1-p1')))
    exported = dict(record, fields={}, **study_table.export_result(record))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'study_results': [exported],
             'studies': study_table.export([study()]), 'study_summary': study_table.summary([study()]),
             'binding_issues': [{'kind': 'missing_planned_outcome', 'section': 'studies', 'study_id': 'S1',
                                 'outcome_id': 'O1', 'outcome': 'Breaking force'}]}
    run_dashboard(tmp_path, graph, r'''
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/Result<\/dt><dd><p>Measured but not reported<\/p><p class="hint">Methods section.<\/p>/);
assert.match(html,/Result in words<\/dt><dd><p>Fewer fractures.<\/p>/);
assert.match(studyTableHtml(graph),/No result is recorded for planned outcome Breaking force\./);
''')


def test_each_value_names_the_copy_of_the_report_it_was_read_from(tmp_path):
    from canary import coverage_export

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    passage = engine.read(tmp_path / 'reviewed-papers.json')[0]['passage_ids_read'][0]
    reference, = engine.catalog(tmp_path)
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    raw['studies'] = [study(id='F1', planned_variables=[], groups=[], characteristics={},
                           reports=[{'reference_id': 'W1', 'status': 'confirmed', 'basis': 'Single report.',
                                     'passage_ids': [passage]}])]
    raw['study_results'] = [{'id': 'SR1', 'reference_ids': ['W1'], 'result_type': 'measured', 'version_or_cohort_note': '',
                             'fields': {'value': {'text': '4', 'passage_ids': [passage]}}}]
    engine.write(tmp_path / 'investigation.json', raw)
    graph = coverage_export.export_bundle(tmp_path)['answer']
    expected = [{'reference_id': 'W1', 'text_sha256': reference['text_sha256'], 'body_sha256': reference['body_sha256']}]
    assert graph['study_results'][0]['document_versions'] == expected
    assert graph['studies'][0]['document_versions'] == expected


def test_the_dashboard_names_the_copy_each_value_was_read_from(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    copy = [{'reference_id': 'R1', 'text_sha256': 'a' * 64, 'body_sha256': 'b' * 64}]
    graph = {'passages': [], 'study_results': [dict(result(), fields={}, document_versions=copy)],
             'studies': [dict(study_table.export([study()])[0], document_versions=copy)],
             'study_summary': study_table.summary([study()]), 'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
assert.match(outcomeResultHtml(graph,graph.study_results[0]),/Reports cited by this result: R1 <code>aaaaaaaaaaaa<\/code>/);
assert.match(studyTableHtml(graph),/Read from R1 <code>aaaaaaaaaaaa<\/code>/);
''')


def test_a_value_names_only_the_copies_its_own_passages_come_from(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    owners = {'R1-p1': 'R1', 'R2-p1': 'R2'}
    references = {'R1': {'text_sha256': 'a' * 64, 'body_sha256': 'b' * 64},
                  'R2': {'text_sha256': 'c' * 64, 'body_sha256': 'd' * 64}}
    record = result(reference_ids=['R1', 'R2'], outcome_result=dict(
        result()['outcome_result'], estimate=calculated(passage='R2-p1'), precision=field('R1-p1') | {'origin': 'reported'}))
    exported = study_table.export_result(record, owners, references)['outcome_result']
    assert exported['estimate']['document_versions'] == [{'reference_id': 'R2', 'text_sha256': 'c' * 64, 'body_sha256': 'd' * 64}]
    assert [v['reference_id'] for v in exported['precision']['document_versions']] == ['R1']
    graph = {'passages': [], 'study_results': [dict(record, fields={}, outcome_result=exported)], 'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/Effect estimate<\/dt><dd><p>0.12 <span class="hint">Calculated<\/span><\/p><p class="hint">Read from R2 <code>cccccccccccc<\/code><\/p>/);
''')


def test_a_run_shows_no_study_table_before_the_research_is_written(tmp_path):
    from canary import coverage_export

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), study_table_version=1))
    (tmp_path / 'investigation.json').unlink()
    (tmp_path / 'payload.json').unlink(missing_ok=True)
    assert 'studies' not in coverage_export.export_bundle(tmp_path)['answer']


def test_a_named_outcome_is_linked_when_the_run_is_saved_and_exported(tmp_path):
    from canary import coverage_export, review_protocol, study_editions

    research_bundle.initialize(tmp_path, research_spec.compile_mapping(
        {'question': 'Synthetic fixture question?', 'retrieval': {'target_papers': 1}}))
    researched(tmp_path)
    engine.write(tmp_path / 'run.json', dict(engine.read(tmp_path / 'run.json'), study_table_version=1))
    review_protocol.save_plan(tmp_path, dict(engine.read(tmp_path / 'question-plan.json'),
                                             outcomes=[{'name': 'Breaking force', 'unit': None, 'time_point': None,
                                                        'effect_measure': None}]))
    version = review_protocol.readable_versions(tmp_path)[0][-1]
    passage = engine.read(tmp_path / 'reviewed-papers.json')[0]['passage_ids_read'][0]
    raw = json.loads((tmp_path / 'investigation.json').read_text())
    raw['studies'] = [study(id='F1', planned_variables=[], groups=[], characteristics={},
                           reports=[{'reference_id': 'W1', 'status': 'confirmed', 'basis': 'Single report.',
                                     'passage_ids': [passage]}])]
    raw['study_results'] = [{'id': 'SR1', 'study_id': 'F1', 'reference_ids': ['W1'], 'result_type': 'measured',
                             'version_or_cohort_note': '', 'fields': {}, 'outcome': 'breaking force',
                             'outcome_result': {'availability': {'status': 'not_measured', 'basis': 'Not tested.',
                                                                 'passage_ids': [passage]}}}]
    engine.write(tmp_path / 'investigation.json', raw)
    linked = {'id': version['outcomes'][0]['id'], 'protocol_version': version['sha256'], 'name': 'breaking force'}
    issues = engine.bind_payload(tmp_path, record_edition=True)['mechanical_audit']['issues']
    assert not [i for i in issues if 'outcome' in i]
    assert study_editions.history(tmp_path)[-1]['results']['SR1']['outcome'] == linked
    assert coverage_export.export_bundle(tmp_path)['answer']['study_results'][0]['outcome'] == linked
    assert json.loads((tmp_path / 'investigation.json').read_text())['study_results'][0]['outcome'] == 'breaking force'


def deviation(text='6.0', formula='se * sqrt(n)'):
    return {'text': text, 'passage_ids': [], 'origin': 'calculated',
            'calculation': {'inputs': [{'name': 'se', 'value': '1.2', 'unit': 'N', 'passage_ids': ['R1-p1']},
                                       {'name': 'n', 'value': '25', 'unit': 'participants', 'passage_ids': ['R1-p1']}],
                            'formula': formula, 'assumptions': ['The standard error is of the group mean.']}}


def test_each_group_records_its_standard_deviation_and_a_calculated_one_is_re_run():
    from canary import coverage_protocol
    group = coverage_protocol.investigation_schema()['properties']['study_results']['items']['properties']['outcome_result'][
        'anyOf'][0]['properties']['groups']['items']
    assert group['required'] == ['group_id', 'role', 'value', 'events', 'standard_deviation', 'denominator']
    prompt = coverage_protocol.research_prompt('Q', 'tools')
    assert "each group's value, standard deviation and denominator" in prompt
    assert 'within_participants for paired, crossover or repeated measurements on the same participants' in prompt
    basis = coverage_protocol.investigation_schema()['properties']['study_results']['items']['properties']['outcome_result'][
        'anyOf'][0]['properties']['estimate_basis']
    assert basis['enum'] == list(coverage_protocol.ESTIMATE_BASES)
    assert 'calculate the standard deviation from it and its group size, with origin calculated' in prompt
    for value, found in ((deviation(), []), (deviation('7.5'), [('calculation_not_reproduced', 'group G1 standard deviation')])):
        groups = [{'group_id': 'G1', 'value': field('R1-p1'), 'standard_deviation': value, 'denominator': field('R1-p1')}]
        assert result_kinds([result(outcome_result=dict(result()['outcome_result'], groups=groups))]) == found
    groups = [{'group_id': 'G1', 'value': field('R1-p1'), 'standard_deviation': field('R1-p1') | {'text': '4.1'},
               'denominator': field('R1-p1')}]
    exported = study_table.export_result(result(outcome_result=dict(result()['outcome_result'], groups=groups)))
    assert exported['outcome_result']['groups'][0]['standard_deviation'] == {'value': '4.1', 'paragraph_ids': ['R1-p1']}
    older = study_table.export_result(result())
    assert 'standard_deviation' not in older['outcome_result']['groups'][0]


def test_the_dashboard_shows_a_group_s_standard_deviation_only_where_it_was_recorded(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    groups = [{'group_id': 'G1', 'value': field('R1-p1'), 'standard_deviation': deviation(), 'denominator': field('R1-p1')},
              {'group_id': 'G2', 'value': field('R1-p1'), 'standard_deviation': None, 'denominator': field('R1-p1')}]
    record = result(outcome_result=dict(result()['outcome_result'], groups=groups))
    exported = dict(record, fields={}, **study_table.export_result(record))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'study_results': [exported], 'protocol_outcomes': [],
             'binding_issues': []}
    run_dashboard(tmp_path, graph, r'''
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/<dt>G1 standard deviation<\/dt><dd><p>6\.0 <span class="hint">Calculated<\/span>/);
assert.match(html,/<dt>G2 standard deviation<\/dt><dd><span class="muted">Not reported<\/span><button[^>]*data-correct-value="value:result:[^"]*\/outcome_result\/groups\/1\/standard_deviation"/);
assert.ok(html.indexOf('G1 value')<html.indexOf('G1 standard deviation') && html.indexOf('G1 standard deviation')<html.indexOf('G1 denominator'));
assert.doesNotMatch(html,/Estimate compares/);
const paired=outcomeResultHtml(graph,{...graph.study_results[0],outcome_result:{...graph.study_results[0].outcome_result,estimate_basis:'within_participants'}});
assert.match(paired,/<dt>Estimate compares<\/dt><dd><p>The same participants: paired, crossover or repeated measures<\/p><\/dd>/);
''')


def precision(kind, **parts):
    return {'kind': kind, **{part: parts.get(part) for part in study_table.PRECISION_PARTS}}


def test_precision_is_typed_by_its_kind_and_each_part_cites_its_passages():
    from canary import coverage_protocol
    shape = coverage_protocol.investigation_schema()['properties']['study_results']['items']['properties']['outcome_result'][
        'anyOf'][0]['properties']['precision']['anyOf'][0]
    assert shape['properties']['kind']['enum'] == ['confidence_interval', 'standard_deviation', 'standard_error',
                                                   'interquartile_range', 'range', 'not_reported', 'other']
    assert shape['required'] == ['kind', 'level', 'low', 'high', 'number', 'text']
    assert 'Type the precision by its kind' in coverage_protocol.research_prompt('Q', 'tools')
    interval = precision('confidence_interval', level=field('R1-p1') | {'text': '95'}, low=field('R1-p1') | {'text': '1.2'},
                         high=field('R2-p1') | {'text': '3.4'})
    record = result(outcome_result=dict(result()['outcome_result'], precision=interval))
    assert result_kinds([record]) == [('undeclared_result_reference', 'precision high')]
    assert study_table.describe_precision(interval) == '95% CI 1.2 to 3.4'
    assert study_table.describe_precision(precision('standard_error', number=field('R1-p1') | {'text': '0.4'})) == 'SE 0.4'
    assert study_table.describe_precision(precision('interquartile_range', low=field('R1-p1') | {'text': '2'})) == \
        'IQR 2 to not recorded'
    assert study_table.describe_precision(precision('other', text=field('R1-p1') | {'text': 'range 1 to 9'})) == 'range 1 to 9'
    assert study_table.describe_precision(precision('standard_deviation')) is None
    assert study_table.describe_precision(field('R1-p1') | {'text': '95% CI 1 to 2'}) == '95% CI 1 to 2'
    exported = study_table.export_result(record)['outcome_result']['precision']
    assert exported['kind'] == 'confidence_interval'
    assert exported['low'] == {'value': '1.2', 'paragraph_ids': ['R1-p1']} and exported['number'] is None
    assert study_table.describe_precision(exported) == '95% CI 1.2 to 3.4'


def test_a_calculated_precision_part_is_re_run():
    part = deviation('6.0')
    record = result(outcome_result=dict(result()['outcome_result'], precision=precision('standard_deviation', number=part)))
    assert result_kinds([record]) == []
    part = deviation('7.5')
    record = result(outcome_result=dict(result()['outcome_result'], precision=precision('standard_deviation', number=part)))
    assert result_kinds([record]) == [('calculation_not_reproduced', 'precision number')]


def test_a_study_table_edition_keeps_a_typed_precision_together():
    from canary import study_editions
    interval = precision('confidence_interval', level=field('R1-p1') | {'text': '95'}, low=field('R1-p1') | {'text': '1.2'},
                         high=field('R1-p1') | {'text': '3.4'})
    record = result(outcome_result=dict(result()['outcome_result'], precision=interval))
    details = study_editions.contents({'study_results': [record]}, {})['results']['SR1']
    assert details['precision']['kind'] == 'confidence_interval'
    assert details['precision']['low']['text'] == '1.2' and details['precision']['text'] is None
    assert not any(name.startswith('precision ') for name in details)
    assert study_table.describe_precision(details['precision']) == '95% CI 1.2 to 3.4'
    older = study_editions.contents({'study_results': [result(outcome_result=dict(
        result()['outcome_result'], precision=field('R1-p1') | {'text': 'SD 4'}))]}, {})['results']['SR1']
    assert older['precision']['text'] == 'SD 4'


def test_the_dashboard_shows_a_typed_precision_part_by_part(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    interval = precision('confidence_interval', level=field('R1-p1') | {'text': '95'}, low=field('R1-p1') | {'text': '1.2'},
                         high=field('R1-p1') | {'text': '3.4'})
    typed = result(outcome_result=dict(result()['outcome_result'], precision=interval))
    older = result(id='SR2', outcome_result=dict(result()['outcome_result'], precision=field('R1-p1') | {'text': 'SD 4'}))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'protocol_outcomes': [], 'binding_issues': [],
             'study_results': [dict(r, fields={}, **study_table.export_result(r)) for r in (typed, older)]}
    run_dashboard(tmp_path, graph, r'''
const strip=h=>h.replace(/ ?<button\b[^>]*\bdata-correct-value=[^>]*>[^<]*<\/button>/g,'');
const shown=outcomeResultHtml(graph,graph.study_results[0]), html=strip(shown);
assert.match(shown,/data-correct-value="value:result:SR1\/outcome_result\/precision\/kind"[^>]*>Correct kind</);
assert.match(shown,/data-correct-value="value:result:SR1\/outcome_result\/precision\/low"/);
assert.match(html,/<dt>Precision<\/dt><dd><p>Confidence interval<\/p><\/dd>/);
assert.match(html,/<dt>Precision level \(%\)<\/dt><dd><p>95/);
assert.match(html,/<dt>Precision lower bound<\/dt><dd><p>1\.2/);
assert.match(html,/<dt>Precision upper bound<\/dt><dd><p>3\.4/);
assert.doesNotMatch(html,/Precision value|Precision as reported/);
assert.match(strip(outcomeResultHtml(graph,graph.study_results[1])),/<dt>Precision<\/dt><dd><p>SD 4/);
''')


def test_a_range_is_typed_by_its_minimum_and_maximum():
    from canary import coverage_protocol
    assert 'a range with its minimum as low and maximum as high' in coverage_protocol.research_prompt('Q', 'tools')
    spread = precision('range', low=field('R1-p1') | {'text': '1'}, high=field('R1-p1') | {'text': '9'})
    record = result(outcome_result=dict(result()['outcome_result'], precision=spread))
    assert result_kinds([record]) == []
    assert study_table.describe_precision(spread) == 'range 1 to 9'
    assert study_table.describe_precision(study_table.export_result(record)['outcome_result']['precision']) == 'range 1 to 9'


def test_the_dashboard_shows_a_range_s_minimum_and_maximum(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    spread = precision('range', low=field('R1-p1') | {'text': '1'}, high=field('R1-p1') | {'text': '9'})
    record = result(outcome_result=dict(result()['outcome_result'], precision=spread))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'protocol_outcomes': [], 'binding_issues': [],
             'study_results': [dict(record, fields={}, **study_table.export_result(record))]}
    run_dashboard(tmp_path, graph, r'''
const strip=h=>h.replace(/ ?<button\b[^>]*\bdata-correct-value=[^>]*>[^<]*<\/button>/g,'');
const html=strip(outcomeResultHtml(graph,graph.study_results[0]));
assert.match(html,/<dt>Precision<\/dt><dd><p>Range<\/p><\/dd><dt>Precision minimum<\/dt><dd><p>1/);
assert.match(html,/<dt>Precision maximum<\/dt><dd><p>9/);
''')


def test_an_other_precision_without_its_text_is_flagged_and_no_precision_is_left_empty():
    from canary import coverage_protocol
    assert 'other always has its text' in coverage_protocol.research_prompt('Q', 'tools')
    empty = result(outcome_result=dict(result()['outcome_result'], precision=precision('other', text=field('R1-p1') | {'text': ' '})))
    missing = result(outcome_result=dict(result()['outcome_result'], precision=precision('other')))
    written = result(outcome_result=dict(result()['outcome_result'],
                                         precision=precision('other', text=field('R1-p1') | {'text': 'CV 12%'})))
    absent = result(outcome_result=dict(result()['outcome_result'], precision=None))
    assert 'other_precision_without_text' in [k for k, _ in result_kinds([empty])]
    assert 'other_precision_without_text' in [k for k, _ in result_kinds([missing])]
    assert 'other_precision_without_text' not in [k for k, _ in result_kinds([written])]
    assert 'other_precision_without_text' not in [k for k, _ in result_kinds([absent])]


def state(name, *passage_ids):
    return {'state': name, 'basis': 'The report says so.', 'passage_ids': list(passage_ids)}


def test_each_study_field_and_result_value_may_give_its_state_instead_of_a_value():
    from canary import coverage_protocol
    prompt = coverage_protocol.research_prompt('Q', 'tools')
    assert 'not_measured when the study did not measure it, measured_not_reported' in prompt
    assert 'Use null only for a field that does not apply' in prompt
    schema = coverage_protocol.investigation_schema()
    studies = schema['properties']['studies']['items']['properties']
    shapes = [studies['characteristics']['properties']['funding'], studies['groups']['items']['properties']['sample_size'],
              studies['planned_variables']['items']['properties']['value']]
    outcome = schema['properties']['study_results']['items']['properties']['outcome_result']['anyOf'][0]['properties']
    shapes += [outcome['estimate'], outcome['precision'], outcome['time_point'],
               outcome['groups']['items']['properties']['denominator']]
    for shape in shapes:
        assert any(set(option.get('properties', {})) == {'state', 'basis', 'passage_ids'} for option in shape['anyOf'])
    record = study(characteristics=dict(study()['characteristics'], setting=state('not_measured'),
                                        funding=state('measured_not_reported', 'R1-p1')),
                   groups=[{'id': 'G1', 'description': field('R1-p1'), 'sample_size': state('unclear')}],
                   planned_variables=[{'name': 'Age', 'value': state('measured_not_reported')}])
    assert [k for k in kinds([record]) if k[0] == 'lacks_study_passage'] == []
    assert [k for k in kinds([study(characteristics=dict(study()['characteristics'], funding=state('unclear', 'R9-p1')))])
            if k[0] == 'missing_study_passage'] == [('missing_study_passage', 'funding')]
    exported = study_table.export([record])[0]
    assert exported['characteristics']['setting'] == {'state': 'not_measured', 'basis': 'The report says so.', 'paragraph_ids': []}
    assert exported['characteristics']['funding']['paragraph_ids'] == ['R1-p1']
    assert exported['groups'][0]['sample_size']['state'] == 'unclear'
    assert exported['planned_variables'][0]['value']['state'] == 'measured_not_reported'
    stated = result(outcome_result=dict(result()['outcome_result'], estimate=state('measured_not_reported'),
                                        precision=state('measured_not_reported')))
    assert [k for k in result_kinds([stated]) if k[0] in ('lacks_result_passage', 'calculation_missing')] == []
    out = study_table.export_result(stated)['outcome_result']
    assert out['estimate'] == {'state': 'measured_not_reported', 'basis': 'The report says so.', 'paragraph_ids': []}
    assert study_table.describe_precision(out['precision']) == 'precision measured but not reported'


def test_a_plus_or_minus_value_of_unstated_kind_keeps_its_number_and_is_never_a_standard_deviation():
    from canary import coverage_protocol
    assert 'never treated as a standard deviation unless a calculation records that assumption' in \
        coverage_protocol.research_prompt('Q', 'tools')
    spread = precision('not_reported', number=field('R1-p1') | {'text': '2.1'})
    record = result(outcome_result=dict(result()['outcome_result'], precision=spread))
    assert result_kinds([record]) == []
    assert study_table.describe_precision(spread) == '± 2.1 (kind not reported)'


def test_a_confidence_interval_gives_its_level_or_the_level_s_state():
    bounds = {'low': field('R1-p1') | {'text': '1'}, 'high': field('R1-p1') | {'text': '3'}}
    unstated = precision('confidence_interval', level=state('measured_not_reported'), **bounds)
    missing = precision('confidence_interval', **bounds)
    flagged = lambda p: [k for k, _ in result_kinds([result(outcome_result=dict(result()['outcome_result'], precision=p))])]
    assert 'confidence_level_missing' not in flagged(unstated)
    assert 'confidence_level_missing' in flagged(missing)
    assert study_table.describe_precision(unstated) == 'CI (level measured but not reported) 1 to 3'


def test_the_dashboard_shows_a_field_s_state_with_its_basis(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    record = study(characteristics=dict(study()['characteristics'], funding=state('measured_not_reported', 'R1-p1')))
    stated = result(outcome_result=dict(result()['outcome_result'], estimate=state('not_measured'),
                                        precision=precision('not_reported', number=field('R1-p1') | {'text': '2.1'})))
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'protocol_outcomes': [], 'binding_issues': [],
             'studies': study_table.export([record]),
             'study_results': [dict(stated, fields={}, **study_table.export_result(stated))]}
    run_dashboard(tmp_path, graph, r'''
const strip=h=>h.replace(/ ?<button\b[^>]*\bdata-correct-value=[^>]*>[^<]*<\/button>/g,'');
const table=strip(studyTableHtml(graph));
assert.match(studyTableHtml(graph),/data-correct-value="value:study:[^"]*\/characteristics\/funding"/);
assert.match(table,/<dt>Funding<\/dt><dd><p class="muted">Measured but not reported<\/p><p class="hint">The report says so\.<\/p><div class="source-actions">/);
const html=strip(outcomeResultHtml(graph,graph.study_results[0]));
assert.match(html,/<dt>Effect estimate<\/dt><dd><p class="muted">Not measured<\/p><p class="hint">The report says so\.<\/p><\/dd>/);
assert.match(html,/<dt>Precision<\/dt><dd><p>Kind not reported<\/p><\/dd><dt>Precision value \(±\)<\/dt><dd><p>2\.1/);
assert.equal(studyIssueText({kind:'confidence_level_missing',study_result_id:'SR1'}),'Result SR1 records a confidence interval without its level or a state saying the level is not reported.');
''')


def registration(registry, number, *passage_ids, name=None):
    return {'registry': registry, 'registry_name': name, 'number': number, 'passage_ids': list(passage_ids or ['R1-p1'])}


def test_each_registration_is_recorded_with_its_registry_and_checked_against_its_format():
    from canary import coverage_protocol
    prompt = coverage_protocol.research_prompt('Q', 'tools')
    assert "check the number against its registry's format before recording it" in prompt
    assert 'Canary adds them to each report from its reference metadata' in prompt
    shape = coverage_protocol.investigation_schema()['properties']['studies']['items']['properties']['registrations']
    assert set(shape['items']['properties']) == {'registry', 'registry_name', 'number', 'passage_ids'}
    good = [registration('nct', 'NCT01234567'), registration('isrctn', 'ISRCTN12345678'),
            registration('euctr', '2004-123456-12'), registration('ctri', 'CTRI/2020/05/012345'),
            registration('prospero', 'CRD42020123456'), registration('prospero', 'CRD420251164534'),
            registration('irct', 'IRCT20160118026100N1'), registration('irct', 'IRCT138711051556N1'),
            registration('ctri', 'CTRI/2009/091/000530'), registration('chictr', 'ChiCTR2000031234'),
            registration('chictr', 'ChiCTR-TRC-14004123'), registration('other', 'ABC-1', name='Local registry')]
    assert [k for k in kinds([study(registrations=good)]) if k[0] in
            ('registration_number_format', 'registry_not_named', 'lacks_study_passage')] == []
    bad = [registration('nct', 'NCT0123456'), registration('nct', 'nct01234567'), registration('isrctn', 'NCT01234567'),
           registration('other', 'ABC-1')]
    found = study_table.issues([study(registrations=bad)], references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)
    assert [(i['kind'], i['number']) for i in found if i['kind'] in ('registration_number_format', 'registry_not_named')] == [
        ('registration_number_format', 'NCT0123456'), ('registration_number_format', 'nct01234567'),
        ('registration_number_format', 'NCT01234567'), ('registry_not_named', 'ABC-1')]
    unissued = [('irct', 'IRCT1N1'), ('ctri', 'CTRI/2020/100/012345'), ('ctri', 'CTRI/2020/13/012345'),
                ('chictr', 'ChiCTR123456789'), ('prospero', 'CRD4202511645341')]
    assert [study_table.registration_number_fits(r, n) for r, n in unissued] == [False] * len(unissued)
    exported = study_table.export([study(registrations=bad[:1] + good[:1])])[0]['registrations']
    assert [(r['number'], r['number_fits'], r['paragraph_ids']) for r in exported] == [
        ('NCT0123456', False, ['R1-p1']), ('NCT01234567', True, ['R1-p1'])]


def test_a_registration_recorded_for_two_studies_is_flagged():
    shared = registration('nct', 'NCT01234567')
    second = study(id='S2', reports=study()['reports'][:1], registrations=[shared])
    found = study_table.issues([study(registrations=[shared]), second], references=REFERENCES, passages=PASSAGES,
                               reviews=REVIEWS, plan=PLAN)
    assert [i for i in found if i['kind'] == 'registration_in_two_studies'] == [
        {'kind': 'registration_in_two_studies', 'registry': 'nct', 'number': 'NCT01234567', 'study_ids': ['S1', 'S2']}]
    named = dict(shared, registry_name='ClinicalTrials.gov')
    found = study_table.issues([study(registrations=[shared]), dict(second, registrations=[named])], references=REFERENCES,
                               passages=PASSAGES, reviews=REVIEWS, plan=PLAN)
    assert [i['study_ids'] for i in found if i['kind'] == 'registration_in_two_studies'] == [['S1', 'S2']]
    local, other = registration('other', 'ABC-1', name='Local registry'), registration('other', 'ABC-1', name='Other registry')
    found = study_table.issues([study(registrations=[local]), dict(second, registrations=[other])], references=REFERENCES,
                               passages=PASSAGES, reviews=REVIEWS, plan=PLAN)
    assert [i for i in found if i['kind'] == 'registration_in_two_studies'] == []


def test_each_report_gets_its_doi_openalex_and_pubmed_ids_from_reference_metadata():
    references = {'R1': {'doi': 'https://doi.org/10.1000/ABC', 'openalex_id': 'https://openalex.org/W123',
                         'paper_metadata': {'provider_id': 'https://openalex.org/W123',
                                            'attributes': {'ids': {'pmid': 'https://pubmed.ncbi.nlm.nih.gov/31043290'}}}},
                  'R2': {'paper_metadata': {'attributes': {'ids': {'pmid': 'not a number'}}}}}
    reports = study_table.export([study()], references)[0]['reports']
    assert [r['identifiers'] for r in reports] == [{'doi': '10.1000/abc', 'openalex': 'W123', 'pmid': '31043290'},
                                                   {'doi': None, 'openalex': None, 'pmid': None}]
    assert study_table.report_identifiers(None) == {'doi': None, 'openalex': None, 'pmid': None}


def test_the_dashboard_shows_registrations_and_report_identifiers(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    references = {'R1': {'doi': '10.1000/abc', 'openalex_id': 'W123'}}
    record = study(reports=study()['reports'][:1], registrations=[registration('nct', 'NCT0123456')])
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'binding_issues': [],
             'studies': study_table.export([record], references), 'study_summary': study_table.summary([record])}
    run_dashboard(tmp_path, graph, r'''
const html=studyTableHtml(graph);
assert.match(html,/<p class="hint"><a href="https:\/\/doi.org\/10.1000\/abc" target="_blank" rel="noopener">DOI 10.1000\/abc<\/a> · <a href="https:\/\/openalex.org\/W123" target="_blank" rel="noopener">OpenAlex W123<\/a><\/p>/);
assert.match(html,/<dt>Registrations<\/dt><dd><p>NCT0123456 <span class="hint">ClinicalTrials.gov<\/span> <span role="alert">does not fit the registry's format<\/span><\/p>/);
assert.equal(studyIssueText({kind:'registration_number_format',study_id:'S1',registry:'nct',number:'NCT0123456'}),'Study S1 records a NCT registration “NCT0123456” that does not fit its registry\'s format.');
assert.equal(studyIssueText({kind:'registration_in_two_studies',registry:'nct',number:'NCT01234567',study_ids:['S1','S2']}),'Registration NCT01234567 (nct) is recorded for studies S1, S2; they may be one study.');
''')


def test_registration_passages_are_kept_with_the_study_table():
    record = study(registrations=[registration('nct', 'NCT01234567', 'R3-p1')])
    assert 'R3-p1' in set(study_table.passage_ids([record]))


def sharing(other, *outcomes, passage='R1-p1', population='intention_to_treat'):
    return {'study_id': other, 'shares': 'participants', 'status': 'confirmed', 'basis': 'Same cohort.',
            'passage_ids': [passage],
            'outcomes': [dict({'analysis_population': population}, **dict(zip(('outcome', 'shared', 'size', 'other_size', 'analysis_population'), o)),
                              basis='Table 2.', passage_ids=[passage]) for o in outcomes]}


def pair(first, second):
    return [study(shared_with=[first]), study(id='S2', reports=study()['reports'][:1], shared_with=[second] if second else [])]


def shared_kinds(studies):
    return [(i['kind'], i.get('outcome')) for i in study_table.issues(studies, references=REFERENCES, passages=PASSAGES,
                                                                      reviews=REVIEWS, plan=PLAN)
            if i['kind'] in ('duplicate_shared_outcome', 'shared_count_exceeds_size', 'shared_counts_disagree',
                             'shared_populations_differ', 'lacks_study_passage')]


def test_each_shared_link_gives_the_shared_count_and_both_sizes_for_each_outcome():
    from canary import coverage_protocol
    assert 'how many subjects count in both studies\' results for it (shared)' in coverage_protocol.research_prompt('Q', 'tools')
    shape = coverage_protocol.investigation_schema()['properties']['studies']['items']['properties']['shared_with']
    assert set(shape['items']['properties']['outcomes']['items']['properties']) == {
        'outcome', 'analysis_population', 'shared', 'size', 'other_size', 'basis', 'passage_ids'}
    assert 'record one entry for each population, never mix populations within an entry' in coverage_protocol.research_prompt('Q', 'tools')
    agreed = pair(sharing('S2', ('Pain', 12, 40, 30)), sharing('S1', ('Pain', 12, 30, 40)))
    assert shared_kinds(agreed) == []
    assert shared_kinds(pair(sharing('S2', ('Pain', None, 40, None)), None)) == []
    assert 'R1-p1' in set(study_table.passage_ids(agreed))


def test_shared_counts_that_cannot_hold_or_disagree_are_flagged():
    assert shared_kinds(pair(sharing('S2', ('Pain', 45, 40, 50)), None)) == [('shared_count_exceeds_size', 'Pain')]
    assert shared_kinds(pair(sharing('S2', ('Pain', 12, 40, 30), ('Pain', 12, 40, 30)), None)) == [
        ('duplicate_shared_outcome', 'Pain')]
    assert shared_kinds(pair(sharing('S2', ('Pain', 12, 40, 30)), sharing('S1', ('Pain', 10, 30, 40)))) == [
        ('shared_counts_disagree', 'Pain')]
    specimens = dict(sharing('S2', ('Pain', 2, 10, 8)), shares='specimens')
    both = pair(sharing('S2', ('Pain', 12, 40, 30)), sharing('S1', ('Pain', 12, 30, 40)))
    both[0]['shared_with'].append(specimens)
    assert shared_kinds(both) == []
    both[1]['shared_with'][0]['outcomes'][0]['shared'] = 10
    assert [(i['shares'], i['outcome']) for i in study_table.issues(both, references=REFERENCES, passages=PASSAGES,
                                                                    reviews=REVIEWS, plan=PLAN)
            if i['kind'] == 'shared_counts_disagree'] == [('participants', 'Pain')]
    unsourced = sharing('S2', ('Pain', 12, 40, 30))
    unsourced['outcomes'][0]['passage_ids'] = []
    assert shared_kinds(pair(unsourced, None)) == [('lacks_study_passage', None)]


def test_intention_to_treat_and_per_protocol_counts_of_one_overlap_are_two_entries():
    both = pair(sharing('S2', ('Pain', 68, 68, 446), ('Pain', 68, 68, 416, 'per_protocol')),
                sharing('S1', ('Pain', 68, 446, 68), ('Pain', 68, 416, 68, 'per_protocol')))
    assert shared_kinds(both) == []
    both[1]['shared_with'][0]['outcomes'][1]['other_size'] = 70
    assert shared_kinds(both) == [('shared_counts_disagree', 'Pain')]
    one_sided = pair(sharing('S2', ('Pain', 68, 68, 446), ('Pain', 68, 68, 416, 'per_protocol')),
                     sharing('S1', ('Pain', 68, 446, 68)))
    found = [i for i in study_table.issues(one_sided, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)
             if i['kind'] == 'shared_populations_differ']
    assert [i['analysis_populations'] for i in found] == [
        {'S1': ['intention_to_treat', 'per_protocol'], 'S2': ['intention_to_treat']}]
    unstated = pair(sharing('S2', ('Pain', 12, 40, 30), population='not_reported'), sharing('S1', ('Pain', 12, 30, 40)))
    del unstated[1]['shared_with'][0]['outcomes'][0]['analysis_population']
    assert [(i['kind'], i['analysis_populations']) for i in study_table.issues(
        unstated, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)
        if i['kind'] in ('shared_populations_differ', 'shared_population_unstated', 'shared_counts_disagree')] == [
        ('shared_population_unstated', {'S1': ['not_reported'], 'S2': [None]})]
    assert shared_kinds(pair(sharing('S2', ('Pain', 68, 68, 446), ('Pain', 68, 68, 416)), None)) == [
        ('duplicate_shared_outcome', 'Pain'), ('shared_counts_disagree', 'Pain')]
    legacy = pair(sharing('S2', ('Pain', 12, 40, 30), population=None), sharing('S1', ('Pain', 12, 30, 40), population=None))
    for study_record in legacy:
        for link in study_record['shared_with']:
            for entry in link['outcomes']:
                del entry['analysis_population']
    assert shared_kinds(legacy) == []


def test_matching_unreported_or_malformed_populations_are_unmatchable_and_never_compared():
    for population in ('not_reported', ['intention_to_treat']):
        graph = pair(sharing('S2', ('Pain', 12, 40, 30)), sharing('S1', ('Pain', 12, 30, 41)))
        for study in graph:
            study['shared_with'][0]['outcomes'][0]['analysis_population'] = population
        kinds = [i['kind'] for i in study_table.issues(graph, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)]
        assert 'shared_population_unstated' in kinds
        assert 'shared_counts_disagree' not in kinds and 'shared_populations_differ' not in kinds


def test_a_malformed_population_or_outcome_is_reported_without_breaking_the_study_issues():
    graph = pair(sharing('S2', ('Pain', 12, 40, 30)), sharing('S1', ('Pain', 12, 30, 40)))
    graph[0]['shared_with'][0]['outcomes'][0]['analysis_population'] = ['intention_to_treat']
    kinds = [i['kind'] for i in study_table.issues(graph, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)]
    assert 'shared_population_unstated' in kinds and 'shared_populations_differ' not in kinds
    graph[1]['shared_with'][0]['outcomes'][0]['outcome'] = {'name': 'Pain'}
    graph[1]['shared_with'][0]['outcomes'].append(dict(graph[1]['shared_with'][0]['outcomes'][0]))
    kinds = [i['kind'] for i in study_table.issues(graph, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)]
    assert 'duplicate_shared_outcome' in kinds


def test_every_shared_count_issue_and_passage_label_names_its_population():
    both = pair(sharing('S2', ('Pain', 45, 40, 50), ('Pain', 45, 40, 50, 'per_protocol')), None)
    exceeded = [i for i in study_table.issues(both, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS, plan=PLAN)
                if i['kind'] == 'shared_count_exceeds_size']
    assert [i['analysis_population'] for i in exceeded] == ['intention_to_treat', 'per_protocol']
    unsourced = pair(sharing('S2', ('Pain', 12, 40, 30), ('Pain', 12, 40, 28, 'per_protocol')), None)
    for entry in unsourced[0]['shared_with'][0]['outcomes']:
        entry['passage_ids'] = []
    fields = [i['field'] for i in study_table.issues(unsourced, references=REFERENCES, passages=PASSAGES, reviews=REVIEWS,
                                                    plan=PLAN) if i['kind'] == 'lacks_study_passage']
    assert fields == ['shared with S2 for Pain (intention to treat)', 'shared with S2 for Pain (per protocol)']


def test_the_dashboard_shows_shared_counts_and_sizes(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    studies = pair(sharing('S2', ('Pain', 12, 40, None)), None)
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'binding_issues': [],
             'studies': study_table.export(studies), 'study_summary': study_table.summary(studies)}
    run_dashboard(tmp_path, graph, r'''
const html=studyTableHtml(graph);
assert.match(html,/<p>Pain, intention to treat: 12 shared · 40 in S1 · not reported in S2<\/p><p class="hint">Table 2\.<\/p>/);
assert.equal(studyIssueText({kind:'shared_populations_differ',study_ids:['S1','S2'],shares:'participants',outcome:'Pain',analysis_populations:{S1:['intention_to_treat','per_protocol'],S2:['intention_to_treat']}}),'Studies S1 and S2 record the participants they share for Pain from different analysis populations: S1 intention to treat and per protocol; S2 intention to treat.');
assert.equal(studyIssueText({kind:'shared_population_unstated',study_ids:['S1','S2'],shares:'participants',outcome:'Pain',analysis_populations:{S1:['not_reported'],S2:[null]}}),'Studies S1 and S2 do not both state the analysis population of the participants they share for Pain, so their records cannot be matched by population: S1 population not reported; S2 unstated.');
assert.equal(studyIssueText({kind:'shared_count_exceeds_size',study_id:'S1',shared_study_id:'S2',outcome:'Pain',analysis_population:'per_protocol',shared:45,size:40,other_size:50}),'Study S1 shares 45 subjects with study S2 for Pain (per protocol), more than its own 40.');
assert.equal(studyIssueText({kind:'shared_counts_disagree',study_ids:['S1','S2'],shares:'participants',outcome:'Pain',analysis_population:'["x"]'}),'Studies S1 and S2 give different shared counts or sizes of participants for Pain (population unstated).');
assert.match(studyTableHtml({...graph, studies: graph.studies.map(s=>({...s, shared_with:s.shared_with.map(l=>({...l, outcomes:l.outcomes.map(o=>({...o, analysis_population:'bogus'}))}))}))}),/<p>Pain, population unstated: 12 shared/);
assert.equal(studyIssueText({kind:'duplicate_shared_outcome',study_id:'S1',shared_study_id:'S2',outcome:'Pain',analysis_population:'not_applicable'}),'Study S1 records the subjects it shares with study S2 for Pain (population not applicable) more than once.');
assert.match(studyTableHtml({...graph, studies: graph.studies.map(s=>({...s, shared_with:s.shared_with.map(l=>({...l, outcomes:l.outcomes.map(o=>({...o, analysis_population:'not_applicable'}))}))}))}),/<p>Pain, population not applicable: 12 shared/);
assert.equal(studyIssueText({kind:'shared_counts_disagree',study_ids:['S1','S2'],shares:'participants',outcome:'Pain',analysis_population:'per_protocol'}),'Studies S1 and S2 give different shared counts or sizes of participants for Pain (per protocol).');
assert.equal(studyIssueText({kind:'shared_count_exceeds_size',study_id:'S1',shared_study_id:'S2',outcome:'Pain',shared:45,size:40,other_size:50}),'Study S1 shares 45 subjects with study S2 for Pain, more than its own 40.');
''')


def test_a_studys_allocation_is_exported_with_its_basis_and_passages():
    [exported] = study_table.export([study()])
    assert exported['characteristics']['allocation'] == {'value': 'randomised', 'basis': 'Assigned by sealed envelopes.',
                                                         'paragraph_ids': ['R1-p1']}
    older = study(characteristics={k: v for k, v in study()['characteristics'].items() if k != 'allocation'})
    assert 'allocation' not in study_table.export([older])[0]['characteristics']


def test_an_allocation_s_passages_are_checked_and_listed_with_the_study_s_passages():
    from canary.study_table import issues, passage_ids
    passages = {'R1-p1': {'reference_id': 'R1'}, 'R3-p1': {'reference_id': 'R3'}}

    def checked(allocation):
        recorded = study(characteristics=dict(study()['characteristics'], allocation=allocation))
        return [i for i in issues([recorded], references={'R1': {}}, passages=passages, reviews=[], plan=None)
                if i.get('field') == 'allocation'], list(passage_ids([recorded]))
    found, ids = checked({'value': 'randomised', 'basis': 'Envelopes.', 'passage_ids': ['R1-p999']})
    assert [i['kind'] for i in found] == ['missing_study_passage'] and 'R1-p999' in ids
    found, _ = checked({'value': 'randomised', 'basis': 'Envelopes.', 'passage_ids': ['R3-p1']})
    assert [i['kind'] for i in found] == ['undeclared_study_report']
    found, _ = checked({'value': 'randomised', 'basis': 'Envelopes.', 'passage_ids': []})
    assert [i['kind'] for i in found] == ['lacks_study_passage']
    assert checked({'value': 'unclear', 'basis': 'Not stated.', 'passage_ids': []})[0] == []
    assert checked('randomised')[0] == []
    found, ids = checked({'value': 'randomised', 'passage_ids': 'R9-p9'})
    assert found == [] and 'R9-p9' not in ids and 'R' not in ids


def test_a_malformed_allocation_is_reported_exported_as_unread_and_kept_in_the_study_edition(tmp_path):
    from canary import study_editions
    from canary.study_table import issues
    passages = {'R1-p1': {'reference_id': 'R1'}}
    for malformed, value, ids in (('randomised', None, []), (3, None, []), ({'value': 'random', 'passage_ids': ['R1-p1']}, None, ['R1-p1']),
                                  ({'value': 'randomised', 'basis': 'b', 'passage_ids': 3}, None, []),
                                  ({'value': 'randomised', 'basis': 'b', 'passage_ids': ['R1-p1', 7]}, None, ['R1-p1']),
                                  ({'value': 'randomised', 'basis': None, 'passage_ids': ['R1-p1']}, None, ['R1-p1']),
                                  ({'value': 'randomised', 'passage_ids': ['R1-p1']}, None, ['R1-p1'])):
        recorded = study(characteristics=dict(study()['characteristics'], allocation=malformed))
        [exported] = study_table.export([recorded])
        assert exported['characteristics']['allocation']['value'] == value and \
            exported['characteristics']['allocation']['paragraph_ids'] == ids, malformed
        found = issues([recorded], references={'R1': {}}, passages=passages, reviews=[], plan=None)
        assert {'kind': 'malformed_allocation', 'study_id': 'S1'} in found, malformed
    assert {'kind': 'malformed_allocation', 'study_id': 'S1'} not in issues([study()], references={'R1': {}}, passages=passages,
                                                                            reviews=[], plan=None)
    held = study_editions._study(study(characteristics=dict(study()['characteristics'], allocation={'passage_ids': 3})), {}, {})
    assert held['allocation'] == {'value': None, 'basis': None, 'passages': []}
