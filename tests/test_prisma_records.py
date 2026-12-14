import copy
import json

from canary import methods, prisma, prisma_abstract, prisma_records
import test_review_decisions_api

review_client = test_review_decisions_api.review_client

EDITION = {'entries': [], 'last_entry': 'initial'}


def search(source, last, query='q1', attempted=True):
    return {'query_id': query, 'source': source, 'search': 'caffeine sprint', 'attempted': attempted, 'round': 1,
            'last_search': last}


def mine(report):
    return [link for link in report['links']['unresolved'] if link['item'] == '6']


def answered(view, appendix, entries=()):
    appendix = dict({'question': 'Q', 'sections': []}, **json.loads(json.dumps(appendix)))
    report = prisma.report(view, dict(entries=list(entries), last_entry=entries[-1]['id'] if entries else 'initial'),
                           methods.with_history(appendix, list(entries)))
    found = {f"{item['id']}:{n}": element for item in report['items'] for n, element in enumerate(item['elements'], 1)}
    return report, found


def test_each_source_gives_the_date_it_was_last_searched_and_each_date_resolves():
    appendix = {'searches': [search('openalex', '2026-12-01T09:00:00+00:00'), search('openalex', '2026-12-03T10:00:00+00:00', 'q2'),
                             search('clinicaltrials', '2026-12-02T08:00:00+00:00', 'q3'), search('osf', None, 'q4', attempted=False)]}
    report, found = answered({}, appendix)
    assert found['6:1']['status'] == 'complete'
    assert found['6:1']['passages'][0]['text'] == ('OpenAlex: last searched 2026-12-03 (2 recorded searches).\n'
                                                   'ClinicalTrials.gov: last searched 2026-12-02 (1 recorded search).')
    assert found['6:1']['passages'][0]['evidence'] == ['/methods/searches/1', '/methods/searches/2']
    assert found['6:3']['status'] == 'partial'
    assert found['6:3']['passages'][0]['text'] == ('ClinicalTrials.gov: 1 search, last on 2026-12-02. No date restriction is recorded.')
    assert mine(report) == []


def test_a_source_without_a_date_leaves_the_answer_partial_and_a_review_without_searches_says_so():
    _, found = answered({}, {'searches': [search('openalex', '2026-12-01T09:00:00+00:00'), search('local_text', None, 'q2')]})
    assert found['6:1']['status'] == 'partial'
    assert found['6:1']['passages'][0]['text'].endswith('Local text library: 1 recorded search, with no recorded date.')
    assert '6:3' not in {k for k, e in found.items() if e['passages']}
    _, found = answered({}, {'searches': [search('openalex', None, attempted=False)]})
    assert (found['6:1']['status'], found['6:1']['passages'][0]['text']) == (
        'missing', 'The saved review records no search that was run.')
    assert prisma_records.searches({}, {}) == {} and prisma_records.searches({}, None) == {}


def test_a_citation_search_names_the_reports_it_started_from_the_platform_and_its_date():
    leads = {'anchors': ['W1', 'W9'], 'ranked_at': '2026-12-02T11:00:00+00:00', 'openalex_works': 40, 'works_with_references': 31,
             'leads': []}
    view = {'coverage': {'citation_leads': leads},
            'answer': {'references': [{'id': 'W1', 'paper': {'title': 'Caffeine and repeated sprints'}}, 'malformed']}}
    report, found = answered(view, {'searches': [search('openalex', '2026-12-01T09:00:00+00:00')]})
    assert found['6:8']['status'] == 'partial'
    assert found['6:8']['passages'][0]['text'] == (
        'Citation search over the reference lists of the OpenAlex records the searches returned, ranked 2026-12-02.\n'
        'Records examined: 40; with reference lists: 31.\n'
        'Reports it started from: W1: Caffeine and repeated sprints; W9.')
    view['answer']['references'].append({'id': 'W9', 'paper': {'title': 'Sprint trials'}})
    report, found = answered(view, {'searches': [search('openalex', '2026-12-01T09:00:00+00:00')]})
    assert found['6:8']['status'] == 'complete' and mine(report) == []


def test_a_citation_search_without_a_ranking_date_says_so_in_full():
    view = {'coverage': {'citation_leads': {'anchors': ['W1'], 'openalex_works': 4, 'works_with_references': 2}},
            'answer': {'references': [{'id': 'W1', 'paper': {'title': 'Caffeine and repeated sprints'}}]}}
    found = prisma_records.searches(view, {'searches': []})
    [passage] = found['6:8'][1]
    assert found['6:8'][0] == 'partial' and found['6:1'][0] == 'missing'
    assert passage['text'].splitlines()[0] == ('Citation search over the reference lists of the OpenAlex records the searches '
                                               'returned, ranked on an unrecorded date.')


def roles(*extra, screened=True):
    return [{'label': 'Screening', 'text': 'Screened by the research session (gpt-6.1-sol, reasoning effort xhigh): 12 records.'
             if screened else 'No screening decision was recorded.'},
            {'label': 'Screening sessions', 'text': '1: the research session.'},
            {'label': 'Full-report check', 'text': 'Checked by the research session (gpt-6.1-sol, reasoning effort xhigh): 4 reports.'},
            {'label': 'Data extraction', 'text': 'Extracted by the research session (gpt-6.1-sol, reasoning effort xhigh): 6 results from 3 studies.'},
            *extra]


RESEARCH = {'label': 'Screening, extraction and grouping of studies into syntheses', 'evaluation': None, 'text': '\n'.join([
    'Tool: Codex CLI', 'Version: codex-cli 0.164.0', 'Model: gpt-6.1-sol', 'Reasoning effort: xhigh', 'Prompt SHA-256: ' + 'a' * 64,
    'Prompt template SHA-256: ' + 'b' * 64, 'Session completed.',
    'Software made the screening, full-report and extraction decisions in this session.',
    'This configuration has not been evaluated.'])}


def automated(role_entries, research=RESEARCH, excluded=None):
    appendix = {'question': 'Q', 'sections': [{'title': 'Reviewer roles', 'entries': role_entries},
                                              {'title': 'Automation and checks', 'entries': [research] if research else []}]}
    if excluded is not None:
        appendix['flow'] = {'screening': {'excluded_by': excluded, 'disagreeing': 1}}
    return appendix


def test_who_screened_and_extracted_and_the_model_that_did_it_come_from_the_roles_and_automation_records():
    report, found = answered({}, automated(roles(), excluded={'session': 3, 'person': 1}))
    assert found['8:1']['status'] == 'complete'
    assert found['8:1']['passages'][0]['text'].splitlines()[-1] == (
        'Records whose current screening decisions disagree: 1. A record with disagreeing decisions has no final decision until one is resolved.')
    assert found['9:1']['status'] == 'complete' and found['9:1']['passages'][0]['evidence'] == ['/methods/sections/0/entries/3']
    model = found['8:5']['passages'][0]['text'].splitlines()
    assert found['8:5']['status'] == 'complete'
    assert model[0] == ('A language model replaced a single screener: '
                        'Software made the screening, full-report and extraction decisions in this session.')
    assert 'Records it excluded at screening: 3.' in model and model[-1] == 'This configuration has not been evaluated.'
    assert 'Canary prompts the model with the template above; it does not train it.' in found['9:3']['passages'][0]['text']
    assert [link for link in report['links']['unresolved'] if link['item'] in ('8', '9')] == []


def decided(identifier, kind, status='accepted', replaces=None):
    decider = ({'kind': 'person', 'name': 'A. Lee', 'role': 'screener', 'identity': 'self_declared'} if kind == 'person'
               else {'kind': 'software', 'name': 'Screener', 'model_version': 'm-1', 'prompt_reference': 'p'})
    return {'id': identifier, 'replaces': replaces, 'recorded_at': '2026-12-02T09:00:00+00:00', 'decision': {
        'subject': 'W1', 'subject_id': 'screening:W1', 'judgement': 'exclude', 'status': status, 'reason': 'Read the abstract.',
        'evidence': ['Abstract'], 'proposed_by': None, 'decided_by': decider if status != 'proposed' else None,
        'checked_by': None, **({'proposed_by': decider} if status == 'proposed' else {})}}


def lead(found):
    return found['8:5']['passages'][0]['text'].split(': ')[0]


def test_only_a_person_s_screening_decision_makes_the_model_screen_alongside_people():
    _, found = answered({}, automated(roles(screened=False)), [decided('e1', 'person')])
    assert found['8:1']['status'] == 'partial'
    assert 'Screening · W1: ' in found['8:1']['passages'][0]['text']
    assert lead(found) == 'A language model screened alongside people, whose decisions 8:1 lists'
    for history in ([decided('e1', 'software')], [decided('e1', 'person', status='proposed')], []):
        _, found = answered({}, automated(roles()), history)
        assert lead(found) == 'A language model replaced a single screener'
    _, found = answered({}, automated(roles()), [decided('e1', 'software'), decided('e2', 'person', replaces='e1')])
    assert lead(found) == 'A language model screened alongside people, whose decisions 8:1 lists'


def test_a_review_without_a_research_session_gets_no_model_answer():
    _, found = answered({}, automated(roles(), research=None))
    assert not found['8:5']['passages'] and not found['9:3']['passages']
    assert prisma_records.selection(None) == {} and prisma_records.selection({'sections': ['malformed']}) == {}


def study(identifier, funding=None, variable=None):
    characteristics = {key: {'value': key.replace('_', ' ').capitalize(), 'paragraph_ids': []}
                       for key in ('design', 'setting', 'population', 'sample_size', 'follow_up')}
    characteristics['funding'] = {'value': funding, 'paragraph_ids': []} if funding else None
    return {'id': identifier, 'characteristics': characteristics,
            'planned_variables': [{'name': 'training duration', 'value': {'value': variable, 'paragraph_ids': []} if variable else None},
                                  'malformed']}


def test_the_other_variables_sought_come_from_the_protocol_and_each_study_reports_how_many_gave_them():
    view = {'query_net': {'other_variables': ['training duration', 'attrition', ' ']},
            'answer': {'studies': [study('S1', 'Grant A', '6 weeks'), study('S2'), 'malformed']}}
    report, found = answered(view, {})
    assert found['10b:1']['status'] == 'partial'
    assert found['10b:1']['passages'][0]['text'] == (
        'Study characteristics sought for each of the 2 studies, with the number reporting each: '
        'design (2), setting (2), population (2), sample size (2), follow-up (2), funding (1).\n'
        'Other variables the protocol names: training duration (1); attrition (0).\n'
        'The protocol names these variables without defining them.')
    assert found['10b:1']['passages'][0]['evidence'] == ['/answer/studies', '/query_net/other_variables']
    assert [link for link in report['links']['unresolved'] if link['item'] == '10b'] == []
    assert prisma_records.variables({'query_net': {'other_variables': ['attrition']}})['10b:1'][1][0]['text'].splitlines()[0] == (
        'Other variables the protocol names: attrition.')
    assert prisma_records.variables({}) == {} and prisma_records.variables({'query_net': {'other_variables': 'attrition'}}) == {}


def test_each_outcome_gives_its_planned_effect_measure_and_each_synthesis_the_one_it_used():
    outcomes = [{'name': 'Recall', 'effect_measure': 'Mean difference', 'protocol_version_number': 1},
                {'name': 'Recall', 'effect_measure': 'Standardised mean difference.', 'protocol_version_number': 2},
                {'name': 'Grades', 'effect_measure': None, 'protocol_version_number': 1}, 'malformed']
    syntheses = [{'id': 'Y1', 'outcome': 'Recall', 'effect_measure': 'Hedges g.'},
                 {'id': 'Y2', 'outcome': 'Grades', 'effect_measure': {'text': 'Odds ratio'}}]
    view = {'answer': {'protocol_outcomes': outcomes, 'syntheses': syntheses}}
    report, found = answered(view, {})
    assert found['12:1']['status'] == 'complete'
    assert found['12:1']['passages'][0]['text'] == ('Protocol · Recall: Standardised mean difference.\n'
                                                     'Protocol · Grades: no effect measure defined.\n'
                                                     'Synthesis Y1 · Recall: Hedges g.\n'
                                                     'Synthesis Y2 · Grades: Odds ratio.')
    assert found['12:1']['passages'][0]['evidence'] == ['/answer/protocol_outcomes/1', '/answer/protocol_outcomes/2',
                                                        '/answer/syntheses/0/effect_measure', '/answer/syntheses/1/effect_measure']
    assert [link for link in report['links']['unresolved'] if link['item'] == '12'] == []
    assert found['12:1']['status'] == 'complete'
    outcomes.append({'name': 'Attendance', 'effect_measure': None, 'protocol_version_number': 1})
    assert prisma_records.effect_measures(view)['12:1'][0] == 'partial'
    outcomes.pop()
    syntheses[1]['effect_measure'] = None
    assert prisma_records.effect_measures(view)['12:1'][0] == 'partial'
    alone = prisma_records.effect_measures({'answer': {'protocol_outcomes': outcomes[:1]}})['12:1']
    assert alone[0] == 'partial' and alone[1][0]['text'].endswith(
        'No synthesis was recorded, so no effect measure used in one can be given.')
    assert prisma_records.effect_measures({}) == {}


def syntheses():
    words = {'id': 'Y1', 'outcome': 'Recall', 'grouping': {'decision': 'kept_separate', 'reason': 'Scales differ.', 'kept_apart_from': ['Y2']},
             'missing_values': 'No imputation.', 'display': 'A table of each study result.',
             'method': {'kind': 'swim', 'description': 'Summary of effect estimates'},
             'swim': {'technique': 'summary_of_effects', 'prioritisation': 'Randomised trials first', 'limitations': 'Few studies'},
             'statistics': None}
    pooled = {'id': 'Y2', 'outcome': 'Grades', 'grouping': {'decision': 'combined', 'reason': 'Same scale.', 'kept_apart_from': []},
              'missing_values': 'Standard errors from confidence intervals.', 'display': 'A forest plot.',
              'method': {'kind': 'statistical', 'description': 'Inverse-variance pooling'},
              'statistics': {'rationale': 'Studies differ in setting', 'software': 'metafor', 'software_version': '4.6-0',
                             'analyses': [{'model': 'inverse_variance_fixed', 'q': 2.0, 'i2': 50.0, 'tau2': None},
                                          {'model': 'dersimonian_laird_random', 'q': 2.0, 'i2': 50.0, 'tau2': 1.0}]}}
    imported = {'id': 'A1', 'synthesis_id': 'Y2', 'software': 'RevMan', 'software_version': None,
                'analyses': [{'model': 'other', 'q': None, 'i2': None, 'tau2': None}]}
    return {'answer': {'syntheses': [words, pooled, 'malformed'], 'analysis_imports': [imported], 'study_results': [{'id': 'R1'}]}}


def test_each_synthesis_gives_its_grouping_preparation_display_and_how_it_was_computed_or_summarised():
    report, found = answered(syntheses(), {})
    text = {key: found[key]['passages'][0]['text'] for key in found if found[key]['passages']}
    assert text['13a:1'] == ('Y1 · Recall: Kept separate. Reason: Scales differ. Kept apart from Y2.\n'
                             'Y2 · Grades: Combined. Reason: Same scale.')
    assert text['13b:1'].splitlines()[1] == 'Y2 · Grades: Standard errors from confidence intervals.'
    assert text['13c:1'].endswith('Canary also lists every result in its study table, with the passage each value came from.')
    assert text['13d:2'] == ('Y1 · Recall: Synthesis without meta-analysis by summary of effect estimates. '
                             'Prioritised: Randomised trials first. Limitations: Few studies.')
    assert text['13d:11'] == ('Y1 · Recall: Summary of effect estimates. Why: Scales differ.\n'
                              'Y2 · Grades: Inverse-variance pooling. Why: Studies differ in setting.')
    assert text['13d:1'] == ('Y2 · Grades, computed in the review: metafor 4.6-0\n'
                             'Y2 · Grades, imported analysis A1: RevMan, version not recorded')
    assert text['13d:3'].splitlines() == [
        'Y2 · Grades, computed in the review: fixed-effect, inverse-variance, random-effects, inverse-variance. Rationale: Studies differ in setting.',
        'Y2 · Grades, imported analysis A1: another model. No rationale recorded.']
    assert text['13d:5'].splitlines() == ["Y2 · Grades, computed in the review: Cochran's Q, I², τ².",
                                          'Y2 · Grades, imported analysis A1: no heterogeneity measure recorded.']
    assert text['13d:6'] == 'Between-study variance estimated by the DerSimonian and Laird method.'
    assert {key: found[key]['status'] for key in ('13a:1', '13d:2', '13d:11', '13d:1', '13d:3', '13d:4', '13d:5', '13d:6')} == {
        '13a:1': 'complete', '13d:2': 'complete', '13d:11': 'complete', '13d:1': 'partial', '13d:3': 'partial',
        '13d:4': 'partial', '13d:5': 'partial', '13d:6': 'complete'}
    assert [link for link in report['links']['unresolved'] if link['item'].startswith('13')] == []


def test_a_synthesis_missing_its_reason_is_named_and_a_review_without_statistics_gets_no_model_answers():
    view = syntheses()
    view['answer']['syntheses'][0]['grouping'] = {'decision': 'kept_separate'}
    view['answer']['syntheses'][0]['swim'] = None
    view['answer']['syntheses'].pop(1)
    view['answer']['analysis_imports'] = []
    found = prisma_records.synthesis_methods(view)
    assert found['13a:1'][0] == 'missing'
    assert found['13a:1'][1][0]['text'] == 'Y1 · Recall: no grouping decision with a reason was recorded.'
    assert found['13a:1'][1][0]['evidence'] == ['/answer/syntheses/0']
    assert found['13d:2'][0] == 'missing' and '13d:1' not in found and '13d:6' not in found
    view['answer']['study_results'] = []
    assert 'study table' not in prisma_records.synthesis_methods(view)['13c:1'][1][0]['text']
    assert prisma_records.synthesis_methods({}) == {}


def flow_appendix(excluded):
    table = [{'stage': 'Identification', 'label': 'Unique records', 'value': '11,525', 'side': False},
             {'stage': 'Included', 'label': 'Distinct studies', 'value': '2', 'side': False}]
    return {'flow': {'template': 'PRISMA 2020 flow diagram for new reviews', 'table': table, 'differences': [],
                     'screening': {'excluded_by': {'person': 2, 'session': 3}}},
            'records': {'excluded_after_reading': excluded}}


def test_the_record_flow_gives_each_stage_who_excluded_records_and_each_full_text_exclusion_with_its_reason():
    excluded = [{'id': 'W1', 'citation': 'Lee A (2020). Caffeine and sprints.', 'reason': 'Cyclists, not runners.', 'decided_by': None},
                {'id': 'W2', 'citation': 'Kim B (2021). Sprint study.', 'reason': 'No comparator', 'decided_by': 'A. Lee, screener (self-declared)'},
                {'id': 'W3', 'citation': 'Park C (2022).', 'reason': None, 'decided_by': 'software Checker (m-1, prompt p)'}, 'malformed']
    found = prisma_records.record_flow(flow_appendix(excluded))
    assert found['16a:1'] == ('complete', [{'text': 'Template: PRISMA 2020 flow diagram for new reviews.\n'
                                                    'Identification · Unique records: 11,525\nIncluded · Distinct studies: 2\n'
                                                    'The reason for each of the 3 reports excluded after full-text review is given under 16b.',
                                            'evidence': ['/methods/flow/table'], 'supplier': 'run'}])
    assert found['16a:3'][1][0]['text'] == ('Excluded at screening: 2 by people, 3 by the research session.\n'
                                            'Excluded after full-text review: 1 by people, 1 by other software, 1 by the research session.')
    assert found['16b:1'][0] == 'partial'
    assert found['16b:1'][1][0]['text'].splitlines() == [
        'Lee A (2020). Caffeine and sprints.: Cyclists, not runners. Decided by the research session.',
        'Kim B (2021). Sprint study.: No comparator. Decided by A. Lee, screener (self-declared).',
        'Park C (2022).: no reason recorded. Decided by software Checker (m-1, prompt p).']
    appendix = flow_appendix(excluded)
    cited = {path for _, passages in found.values() for path in passages[0]['evidence']}
    assert cited and all(prisma._found(appendix, path.split('/')[2:]) for path in cited)


def test_an_unknown_count_or_disagreeing_stages_leave_the_flow_partial_and_no_exclusion_is_said():
    appendix = flow_appendix([])
    appendix['flow']['table'][1]['value'] = 'not known'
    found = prisma_records.record_flow(appendix)
    assert found['16a:1'][0] == 'partial' and found['16b:1'] == (
        'complete', [{'text': 'No report was excluded after full-text review.', 'evidence': ['/methods/records/excluded_after_reading'],
                      'supplier': 'run'}])
    appendix = flow_appendix([])
    appendix['flow']['differences'] = ['Screened records exceed unique records.']
    found = prisma_records.record_flow(appendix)
    assert found['16a:1'][0] == 'partial' and found['16a:1'][1][0]['evidence'] == ['/methods/flow/table', '/methods/flow/differences']
    assert prisma_records.record_flow(None) == {} and prisma_records.record_flow({}) == {}


def reported(text):
    return {'value': text, 'paragraph_ids': [], 'origin': 'reported'} if text else None


def result(identifier, study, estimate=None, precision=None, **changes):
    value = reported
    return dict({'id': identifier, 'study_id': study, 'outcome': {'name': 'Recall'}, 'reference_ids': ['W1'], 'result_type': 'measured',
                 'outcome_result': {'estimate': value(estimate), 'precision': value(precision), 'groups': []}}, **changes)


def test_each_study_is_cited_and_each_result_gives_its_estimate_precision_source_and_any_computed_value():
    computed = {'value': '0.4', 'paragraph_ids': [], 'origin': 'calculated',
                'calculation': {'inputs': [], 'formula': '(m1 - m2) / sd', 'assumptions': []}}
    group = {'group_id': 'G1', 'value': {'value': '12', 'origin': 'calculated', 'calculation': None}, 'denominator': None}
    view = {'answer': {'studies': [{'id': 'S1', 'citation': 'Lee A (2020).', 'reports': [{'reference_id': 'W1', 'kind': 'primary'}]},
                                   {'id': 'S2', 'citation': None}],
                       'study_results': [result('R1', 'S1', 'MD 2.1', '95% CI 0.4 to 3.8'), result('R2', 'S2', 'MD 1.0'),
                                         result('R3', 'S2', reference_ids=[], result_type='secondary_report',
                                                version_or_cohort_note='From Kim 2024, Figure 2.'),
                                         dict(result('R4', 'S1', precision='SE 0.2'),
                                              outcome_result={'estimate': computed, 'precision': None, 'groups': [group]}),
                                         'malformed']}}
    report, found = answered(view, {})
    text = {key: found[key]['passages'][0]['text'] for key in ('17:1', '19:2', '19:4', '19:5')}
    assert (found['17:1']['status'], text['17:1']) == ('partial', 'S1: Lee A (2020).\nS2: no citation recorded')
    assert found['19:2']['status'] == 'partial'
    assert text['19:2'].splitlines()[:2] == ['R1 · S1 · Recall: estimate MD 2.1; precision 95% CI 0.4 to 3.8.',
                                             'R2 · S2 · Recall: estimate MD 1.0; precision not recorded.']
    assert found['19:4']['status'] == 'complete'
    assert text['19:4'].splitlines()[:3] == ['R1 · S1 · Recall: from W1 (primary report).', 'R2 · S2 · Recall: from W1 (report).',
                                             'R3 · S2 · Recall: taken from another publication: From Kim 2024, Figure 2.']
    assert found['19:5']['status'] == 'partial'
    assert text['19:5'].splitlines() == ['R4 · S1 · Recall, estimate: 0.4, computed as (m1 - m2) / sd.',
                                         'R4 · S1 · Recall, groups 0 value: 12, computed by a method not recorded.']
    assert found['19:5']['passages'][0]['evidence'] == ['/answer/study_results/3/outcome_result/estimate',
                                                        '/answer/study_results/3/outcome_result/groups/0/value']
    assert [link for link in report['links']['unresolved'] if link['item'] in ('17', '19')] == []


def test_results_reported_directly_say_so_and_a_review_without_results_gets_no_result_answers():
    found = prisma_records.studies_and_results({'answer': {'study_results': [result('R1', 'S1', 'MD 2', 'SE 1')]}})
    assert found['19:5'] == ('complete', [{'text': 'Every recorded value is reported by its source; none was computed.',
                                           'evidence': ['/answer/study_results'], 'supplier': 'run'}])
    assert found['19:2'][0] == 'complete' and '17:1' not in found
    assert prisma_records.studies_and_results({}) == {}


def test_the_pilot_review_names_its_forest_plots_as_the_source_of_each_result(tmp_path):
    import romyasamit_review as fixture
    from canary.dashboard import research_bundle
    fixture.build(tmp_path)
    found = prisma_records.studies_and_results(research_bundle(tmp_path))
    assert found['19:4'][0] == 'complete'
    lines = found['19:4'][1][0]['text'].splitlines()
    assert len(lines) == 9 and all('taken from another publication: From Romyasamit et al. 2026' in line and 'Figure' in line
                                   for line in lines)


def test_each_synthesis_gives_its_studies_their_differences_its_result_and_direction():
    view = syntheses()
    words, pooled = view['answer']['syntheses'][:2]
    words.update(study_ids=['S1', 'S2'], explanation={'direction': 'Favours training', 'size': 'eta squared 0.09',
                                                      'differences': 'Tests differ', 'design_and_bias': 'Mostly non-randomised'})
    pooled.update(study_ids=[], effect_measure='Mean difference', explanation=None)
    pooled['statistics']['direction'] = 'Higher grades with training'
    pooled['statistics']['analyses'][0].update(estimate=3.0, lower=1.61, upper=4.39)
    pooled['statistics']['analyses'][1].update(estimate=3.0, lower=None, upper=None)
    view['answer'].update(studies=[{'id': 'S1', 'citation': 'Lee A (2020).'}],
                          protocol_outcomes=[{'name': 'Grades', 'unit': 'points', 'protocol_version_number': 1}])
    report, found = answered(view, {})
    text = {key: found[key]['passages'][0]['text'] for key in found if found[key]['passages'] and key.startswith('20')}
    assert text['20a:1'].splitlines() == ['Y1 · Recall: Differences: Tests differ. Design and risk of bias: Mostly non-randomised.',
                                          'Y2 · Grades: no summary of the studies was recorded.']
    assert text['20a:2'].splitlines() == ['Y1 · Recall: S1 (Lee A (2020).); S2.', 'Y2 · Grades: no contributing study was recorded.']
    assert text['20b:6'].splitlines() == ['Y1 · Recall: Favours training.', 'Y2 · Grades: Higher grades with training.']
    assert text['20b:4'] == 'Y1 · Recall: Favours training. Size: eta squared 0.09. 2 studies.'
    assert text['20b:2'].splitlines()[:2] == [
        'Y2 · Grades, computed in the review, fixed-effect, inverse-variance: 3 (95% interval 1.61 to 4.39).',
        'Y2 · Grades, computed in the review, random-effects, inverse-variance: 3, interval not recorded.']
    assert text['20b:3'].splitlines()[0] == "Y2 · Grades, computed in the review, fixed-effect, inverse-variance: Cochran's Q 2, I² 50."
    assert text['20b:7'] == ('Y2 · Grades: unit points. Canary records no scale limits, direction of benefit or minimally '
                             'important difference for the outcome.')
    assert {key: found[key]['status'] for key in ('20a:1', '20a:2', '20b:2', '20b:4', '20b:6', '20b:7')} == {
        '20a:1': 'partial', '20a:2': 'partial', '20b:2': 'partial', '20b:4': 'complete', '20b:6': 'complete', '20b:7': 'partial'}
    assert [link for link in report['links']['unresolved'] if link['item'].startswith('20')] == []
    assert prisma_records.synthesis_results({}) == {}


def rich():
    view = syntheses()
    view['answer'].update(
        studies=[{'id': 'S1', 'citation': 'Lee A (2020).', 'characteristics': {'design': {'value': 'RCT'}},
                  'planned_variables': [{'name': 'attrition', 'value': {'value': '5%'}}], 'reports': [{'reference_id': 'W1', 'kind': 'primary'}]}],
        study_results=[result('R1', 'S1', 'MD 2', 'SE 1')],
        protocol_outcomes=[{'name': 'Recall', 'effect_measure': 'Mean difference', 'unit': 'points', 'protocol_version_number': 1}],
        references=[{'id': 'W1', 'paper': {'title': 'Sprints'}}])
    view['answer']['syntheses'][0].update(study_ids=['S1'], effect_measure='Mean difference',
                                          explanation={'direction': 'Up', 'size': 'Small', 'differences': 'Few', 'design_and_bias': 'Mixed'})
    view.update(query_net={'other_variables': ['attrition']}, coverage={'citation_leads': {'anchors': ['W1'], 'ranked_at': '2026-12-01'}})
    appendix = automated(roles(), excluded={'session': 1, 'person': 1})
    appendix['flow'].update(table=[{'stage': 'Included', 'label': 'Studies', 'value': '1'}], differences=[])
    appendix.update(searches=[search('openalex', '2026-12-01T09:00:00+00:00'), search('clinicaltrials', '2026-12-02T09:00:00+00:00', 'q2')],
                    records={'excluded_after_reading': [{'id': 'W2', 'citation': 'Kim B.', 'reason': 'Off topic', 'decided_by': None}]})
    return view, appendix


def resolves(path, view, appendix):
    parts = [part.replace('~1', '/').replace('~0', '~') for part in path.split('/')[1:]]
    return prisma._found(appendix, parts[1:]) if parts[0] == 'methods' else prisma._found(view, parts)


def cited(found):
    return [path for _, passages in found.values() for passage in passages for path in passage['evidence']]


def leading_malformed(value):
    if isinstance(value, dict):
        return {key: leading_malformed(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [leading_malformed(item) for item in value]
        return ['malformed', *items] if any(isinstance(item, dict) for item in value) else items
    return value


def paths(value, at=()):
    yield at
    if isinstance(value, dict):
        for key, item in value.items():
            yield from paths(item, (*at, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from paths(item, (*at, index))


def replaced(value, at, new):
    if not at:
        return new
    copied = copy.deepcopy(value)
    target = copied
    for step in at[:-1]:
        target = target[step]
    target[at[-1]] = new
    return copied


def test_every_answer_cites_a_record_that_resolves_even_when_malformed_rows_come_first():
    view, appendix = rich()
    found = prisma_records.answers(view, appendix)
    assert len(found) > 25 and all(resolves(path, view, appendix) for path in cited(found))
    view, appendix = leading_malformed(view), leading_malformed(appendix)
    moved = prisma_records.answers(view, appendix)
    assert {key: status for key, (status, _) in moved.items()} == {key: status for key, (status, _) in found.items()}
    assert [path for path in cited(moved) if not resolves(path, view, appendix)] == []


def test_no_malformed_value_anywhere_stops_the_answers():
    view, appendix = rich()
    for name, document in (('view', view), ('appendix', appendix)):
        for at in list(paths(document))[1:]:
            for bad in (None, '...', 7, True, [], {}, ['x'], {'x': 1}, [['x']]):
                changed = replaced(document, at, bad)
                prisma_records.answers(changed, appendix) if name == 'view' else prisma_records.answers(view, changed)


def test_a_text_version_number_or_a_measure_of_full_stops_neither_stops_nor_completes_the_effect_measure():
    outcomes = [{'name': 'Recall', 'effect_measure': 'Odds ratio', 'protocol_version_number': '2'},
                {'name': 'Recall', 'effect_measure': 'Risk ratio', 'protocol_version_number': 1}]
    found = prisma_records.effect_measures({'answer': {'protocol_outcomes': outcomes, 'syntheses': [{'id': 'Y1', 'effect_measure': '...'}]}})
    assert found['12:1'][0] == 'partial'
    assert found['12:1'][1][0]['text'] == 'Protocol · Recall: Risk ratio.\nSynthesis Y1: no effect measure recorded.'
    assert found['12:1'][1][0]['evidence'] == ['/answer/protocol_outcomes/1', '/answer/syntheses/0']


def test_the_pilot_review_names_rob_2_in_the_abstract_and_its_informal_missing_results_judgement_needs_no_tool_items(
        tmp_path, review_client):
    from test_assessments import saved
    client, registry, _, _ = review_client
    _, key, _, _ = saved(tmp_path, client, registry)
    items = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    [method] = items['abstract-5']['elements']
    assert method['status'] == 'complete'
    assert method['passages'][0]['text'].startswith('Risk of bias was assessed with RoB 2 (version 2019)')
    assert method['passages'][0]['text'].endswith('for 6 of the 6 included studies.')
    tool = items['14']['elements'][1]
    assert tool['status'] == 'inapplicable' and tool['passages'][0]['text'].startswith('No existing tool was used: GRADE publication-bias domain')


def test_an_element_whose_record_is_absent_stays_missing_and_names_the_record():
    found = prisma_records.answers({}, {})
    assert found['13a:1'] == ('missing', [{'text': 'The saved review records no synthesis.', 'evidence': [], 'supplier': 'run'}])
    assert found['16a:1'][1][0]['text'] == 'The methods appendix records no record flow.'
    assert found['8:1'][1][0]['text'] == 'The methods appendix records no reviewer role for screening.'
    assert {key for key, (status, _) in found.items()} >= {'12:1', '17:1', '19:2', '19:4', '19:5', '20a:2', '20b:6', '16b:1', '9:1'}
    assert all(status == 'missing' for key, (status, _) in found.items() if key != '6:1') and '13d:1' not in found and '20b:2' not in found
    without = prisma_records.answers({}, None)
    assert '16a:1' not in without and '8:1' not in without and without['17:1'][0] == 'missing'


def test_screening_without_a_disagreement_record_and_extraction_by_people_alone_are_partial():
    extraction = [{'label': 'Data extraction', 'text': 'No data extraction was recorded.'},
                  {'label': 'Data extraction · R1', 'text': 'A. Lee extracted R1.'}]
    appendix = automated(roles()[:3] + extraction)
    found = prisma_records.selection(appendix)
    assert found['8:1'][0] == 'partial' and found['9:1'][0] == 'partial'
    appendix['flow'] = {'screening': {'disagreeing': 0, 'excluded_by': {}}}
    assert prisma_records.selection(appendix)['8:1'][0] == 'complete'


def test_an_import_is_named_only_by_a_synthesis_id_no_other_shares_and_dersimonian_laird_cites_its_own_analysis():
    view = syntheses()
    first, pooled = view['answer']['syntheses'][:2]
    found = prisma_records.synthesis_methods(view)
    assert found['13d:6'][1][0]['evidence'] == ['/answer/syntheses/1/statistics']
    view['answer']['syntheses'].insert(2, dict(first, id='Y2', outcome='Second'))
    found = prisma_records.synthesis_methods(view)
    assert found['13d:1'][1][0]['text'].splitlines()[1] == 'Y2 (an ID 2 syntheses share), imported analysis A1: RevMan, version not recorded'
    view['answer']['syntheses'] = [first]
    view['answer']['analysis_imports'][0]['synthesis_id'] = 'Y9'
    found = prisma_records.synthesis_methods(view)
    assert not any(key.startswith('13d:') and key not in ('13d:2', '13d:11') for key in found)
    view['answer']['syntheses'] = []
    assert {key for key in prisma_records.answers(view, None) if key.startswith('13d')} == {'13d:11'}


def test_a_value_of_only_full_stops_counts_as_absent_in_every_synthesis_answer():
    view = syntheses()
    first, pooled = view['answer']['syntheses'][:2]
    first.update(missing_values='.', display=' . ', method='swim')
    pooled['statistics']['rationale'] = '.'
    found = prisma_records.synthesis_methods(view)
    assert found['13b:1'][0] == found['13c:1'][0] == 'partial' and found['13d:3'][0] == 'missing'
    assert found['13b:1'][1][0]['text'].splitlines()[0] == 'Y1 · Recall: no handling of missing or converted values was recorded.'
    assert found['13d:3'][1][0]['text'].splitlines()[0].endswith('No rationale recorded.')


def test_the_dashboard_folds_a_long_answer_and_says_when_nothing_is_cited(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    lines = [f'R{n} · S1 · Recall: from W1 (primary report).' for n in range(1, 10)]
    item = {'id': '19', 'title': 'Individual study results', 'heading': 'Results', 'status': 'partial', 'reader_question': 'Q',
            'see_also': [], 'missing_elements': [],
            'elements': [{'requirement': 'Report the source.', 'basis': 'saved_run', 'status': 'complete', 'location': '#answer-19-1',
                          'passages': [{'text': '\n'.join(lines), 'evidence': ['/answer/study_results'], 'supplier': 'run'}]},
                         {'requirement': 'Report the estimate.', 'basis': 'saved_run', 'status': 'missing', 'location': '#answer-19-2',
                          'passages': [{'text': 'The saved review records no study result.', 'evidence': [], 'supplier': 'run'}]}]}
    report = {'items': [item], 'counts': [], 'availability': [], 'title': None, 'selection_summary': [],
              'links': {'edition': 'initial', 'checked': 1, 'resolved': 1, 'unresolved': [], 'unchecked': []}}
    run_dashboard(tmp_path, report, r'''
const shown=checklistHtml(graph,"review");
assert.match(shown,/R6 · S1 · Recall: from W1 \(primary report\)\.<\/span><\/p><details class="checklist-more"><summary>Show all 9 lines<\/summary><p class="checklist-passage"><span class="checklist-line">R7/);
assert.equal((shown.match(/class="checklist-line"/g) || []).length, 9);
assert.match(shown,/<span class="checklist-supplier" data-supplier="record">Canary record<\/span> Results recorded for each study/);
assert.match(shown,/The saved review records no study result\.<\/p><p class="hint checklist-source" title=""><span class="checklist-supplier" data-supplier="record">Canary record<\/span> Nothing recorded to cite<\/p>/);
''')
    page = prisma.html(prisma.report({}, EDITION))
    assert '<blockquote>The saved review records no synthesis.</blockquote><p>Run · nothing recorded to cite</p>' in page


def test_a_report_shared_by_two_studies_takes_its_kind_from_the_result_s_own_study_and_a_full_stop_formula_is_absent():
    studies = [{'id': 'S1', 'reports': [{'reference_id': 'W1', 'kind': 'primary'}]},
               {'id': 'S2', 'reports': [{'reference_id': 'W1', 'kind': 'follow_up'}]}]
    formula = {'value': '0.4', 'origin': 'calculated', 'calculation': {'formula': '.', 'inputs': []}}
    view = {'answer': {'studies': studies, 'study_results': [
        result('R1', 'S1', 'MD 2', 'SE 1'), result('R2', 'S2', 'MD 1', 'SE 1'), result('R3', 'S3', 'MD 1', 'SE 1'),
        dict(result('R4', 'S1'), outcome_result={'estimate': formula, 'precision': None, 'groups': []})]}}
    found = prisma_records.studies_and_results(view)
    assert found['19:4'][1][0]['text'].splitlines()[:3] == ['R1 · S1 · Recall: from W1 (primary report).',
                                                           'R2 · S2 · Recall: from W1 (follow-up report).',
                                                           'R3 · S3 · Recall: from W1 (report).']
    assert found['19:5'][0] == 'partial'
    assert found['19:5'][1][0]['text'] == 'R4 · S1 · Recall, estimate: 0.4, computed by a method not recorded.'


def test_a_study_whose_bias_assessments_disagree_is_not_counted_as_assessed_in_the_abstract(tmp_path, review_client):
    import copy as copying
    from test_assessments import authors, post, read, saved
    client, registry, _, _ = review_client
    workspace, key, last, _ = saved(tmp_path, client, registry)
    second = copying.deepcopy(authors(workspace, 'Sirvan'))
    second['assessment']['overall']['judgement'] = 'Low'
    second.update(judgement='Low', decided_by={'kind': 'person', 'name': 'B. Checker', 'role': 'reviewer', 'identity': 'self_declared'},
                  reason='A second reviewer judged it differently.')
    post(client, key, 'second', last, second)
    assert next(s for s in read(client, key)['studies'] if s['study_id'] == 'S3')['assessments'][0]['disputed']
    items = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    [method] = items['abstract-5']['elements']
    assert method['status'] == 'partial'
    assert method['passages'][0]['text'].endswith('for 5 of the 6 included studies. 1 study has disagreeing assessments with no '
                                                  'recorded resolution and is not counted.')


def test_the_flow_table_and_remaining_work_show_counts_with_thousands_separators():
    from canary.record_flow import _table
    found = {'matched': 5888449, 'matched_partial': False, 'retrieved': 16125, 'retrieved_partial': False, 'not_fetched': 5872324,
             'not_fetched_bound': 'exact', 'duplicates': 4600, 'unique': 11525}
    counts = {'identification': found, 'sources': {'databases': 5888449},
              'screening': {'screened': 67, 'excluded': 11, 'excluded_by': {'session': 11}, 'awaiting': 11458, 'deferred': 0, 'disagreeing': 0},
              'retrieval': {'sought': 110, 'not_retrieved': 54, 'awaiting': 0, 'without_decision': 0},
              'eligibility': {'assessed': 56, 'excluded': 4, 'undecided': 1, 'included': 51},
              'studies': {'core': 21, 'background': 31}, 'update': None}
    counts['screening'].update(excluded=2500, excluded_by={'session': 2500, 'person': 1000}, deferred=1000, disagreeing=2)
    counts['eligibility'].update(included=51, included_unheld=2000)
    counts['studies'].update(core=2100, background=3100)
    rows, _ = _table(counts, None, None)
    values = {row['label']: row['value'] for row in rows}
    assert (values['Excluded at screening'], values['Awaiting screening'], values['Reports included'], values['Distinct studies']) == (
        '2,500 (2,500 by the research session; 1,000 by people)', '11,458 (1,000 deferred and 2 with disagreeing decisions)',
        '51 (2,000 without a text held by Canary)', '5,200 (2,100 core evidence, 3,100 background)')
    assert (values['Matches reported by the sources'], values['From databases'], values['Matches never fetched'],
            values['Unique records']) == ('5,888,449', '5,888,449', '5,872,324', '11,525')


def test_the_overview_names_evidence_items_and_the_passages_kept_as_the_prisma_materials_panel_counts_them(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    graph = {'answer': {'claims': [{'id': f'C{n}'} for n in range(18)], 'evidence': [{'id': f'E{n}'} for n in range(113)],
                        'passages': [{'id': f'P{n}'} for n in range(130)], 'references': []}}
    kept = prisma_abstract.retention(graph)[0]
    assert kept == 'Passages: the bundle keeps 130 supporting passages verbatim.'
    run_dashboard(tmp_path, graph, r'''
assert.equal(overviewCounts(graph.answer), "18 claims · 113 evidence items · 130 passages kept verbatim");
assert.equal(overviewCounts({claims:[{}],evidence:[],passages:[{}, "malformed"]}), "1 claim · 0 evidence items · 1 passage kept verbatim");
assert.equal(overviewCounts(undefined), "0 claims · 0 evidence items · 0 passages kept verbatim");
''')


def test_the_model_s_screening_and_extraction_answers_are_complete_only_with_its_tool_version_and_model():
    research = dict(RESEARCH, text=RESEARCH['text'].replace('Version: codex-cli 0.164.0\n', ''))
    found = prisma_records.selection(automated(roles(), research=research))
    named = prisma_records.selection(automated(roles()))
    assert found['8:5'][0] == found['9:3'][0] == 'partial' and named['8:5'][0] == named['9:3'][0] == 'complete'
    for line in ('Tool: Codex CLI', 'Version: codex-cli 0.164.0', 'Model: gpt-6.1-sol'):
        placeholder = dict(RESEARCH, text=RESEARCH['text'].replace(line, line.split(': ')[0] + ': not recorded'))
        found = prisma_records.selection(automated(roles(), research=placeholder))
        assert found['8:5'][0] == found['9:3'][0] == 'partial'


def test_a_value_with_no_recorded_origin_keeps_19_5_partial_instead_of_claiming_it_was_reported():
    unknown = {'value': 'MD 2', 'paragraph_ids': []}
    view = {'answer': {'study_results': [dict(result('R1', 'S1', 'MD 1', 'SE 1')),
                                         dict(result('R2', 'S1'), outcome_result={'estimate': unknown, 'precision': None, 'groups': []})]}}
    found = prisma_records.studies_and_results(view)['19:5']
    assert found[0] == 'partial'
    assert found[1][0]['text'] == '1 recorded value has no recorded origin, so whether it was reported or computed is unknown.'
    assert found[1][0]['evidence'] == ['/answer/study_results/1/outcome_result/estimate']
    view['answer']['study_results'] = [view['answer']['study_results'][1]] * 2
    assert prisma_records.studies_and_results(view)['19:5'][1][0]['text'].startswith('2 recorded values have no recorded origin')
    blank = dict(result('R3', 'S1'), outcome_result={'estimate': None, 'precision': None, 'groups': []})
    assert prisma_records.studies_and_results({'answer': {'study_results': [blank]}})['19:5'] == (
        'missing', [{'text': 'The saved review records no value whose origin could be given.', 'evidence': ['/answer/study_results'],
                     'supplier': 'run'}])


def test_punctuation_alone_is_not_a_recorded_value_and_a_zero_estimate_or_bound_is():
    found = prisma_records.searches({}, {'searches': [search('openalex', '...'), search('osf', ' - ', 'q2')]})
    assert found['6:1'][0] == 'partial'
    assert found['6:1'][1][0]['text'].splitlines() == ['OpenAlex: 1 recorded search, with no recorded date.',
                                                       'OSF Registrations: 1 recorded search, with no recorded date.']
    view = syntheses()
    view['answer']['syntheses'][1]['statistics']['analyses'] = [
        {'model': 'inverse_variance_fixed', 'estimate': 0, 'lower': -1.2, 'upper': 0.0, 'q': 0, 'i2': 0.0, 'tau2': None}]
    view['answer']['analysis_imports'] = []
    found = prisma_records.synthesis_results(view)
    assert found['20b:2'] == ('complete', [{'text': 'Y2 · Grades, computed in the review, fixed-effect, inverse-variance: '
                                                    '0 (95% interval -1.2 to 0).',
                                            'evidence': ['/answer/syntheses/1/statistics'], 'supplier': 'run'}])
    assert found['20b:3'][1][0]['text'] == "Y2 · Grades, computed in the review, fixed-effect, inverse-variance: Cochran's Q 0, I² 0."


def test_the_graphical_display_is_answered_from_the_recorded_display_and_stays_partial():
    found = prisma_records.synthesis_methods(syntheses())
    assert found['13c:2'][0] == 'partial'
    assert found['13c:2'][1][0]['text'].splitlines() == [
        'Y1 · Recall: A table of each study result.', 'Y2 · Grades: A forest plot.',
        'Each synthesis records one display; the record does not separate graphical from tabular display. '
        'Canary draws no plot of its own.']
    assert found['13c:2'][1][0]['evidence'] == ['/answer/syntheses/0/display', '/answer/syntheses/1/display']
    assert 'study table' not in found['13c:2'][1][0]['text'] and 'study table' in found['13c:1'][1][0]['text']


def test_19_1_gives_each_group_s_statistics_and_a_continuous_result_needs_its_standard_deviations():
    def group(name, value, size, sd=None):
        return {'group_id': name, 'value': reported(value), 'denominator': reported(size), 'standard_deviation': reported(sd)}

    def measured(identifier, measure, groups):
        found = result(identifier, 'S1', 'MD 1')
        return dict(found, outcome_result=dict(found['outcome_result'], effect_measure=reported(measure), groups=groups))
    view = {'answer': {'study_results': [
        measured('R1', 'Mean difference', [group('G1', '12.3', '40', '4.1'), group('G2', '10.1', '38', '3.9')]),
        measured('R2', 'MD', [group('G1', '12.3', '40'), group('G2', '10.1', '38', '3.9')]),
        measured('R3', 'Risk ratio', [group('G1', '12', '45'), group('G2', '20', '44')]),
        measured('R4', 'Risk ratio', []),
        measured('R5', None, [group('G1', '5.0', '20', '1.1'), 'malformed', {'group_id': 'G3'}])]}}
    status, [passage] = prisma_records.studies_and_results(view)['19:1']
    assert status == 'partial'
    assert passage['text'].splitlines() == [
        'R1 · S1 · Recall: G1 mean 12.3, SD 4.1, n 40; G2 mean 10.1, SD 3.9, n 38.',
        'R2 · S1 · Recall: G1 mean 12.3, n 40, SD not recorded; G2 mean 10.1, SD 3.9, n 38.',
        'R3 · S1 · Recall: G1 value 12, n 45; G2 value 20, n 44.',
        'R4 · S1 · Recall: no group statistics recorded.',
        'R5 · S1 · Recall: G1 mean 5.0, SD 1.1, n 20; G3 mean, SD and n not recorded.']
    assert '/answer/study_results/0/outcome_result/groups/1/standard_deviation' in passage['evidence']
    assert '/answer/study_results/4/outcome_result/groups/0/denominator' in passage['evidence']
    complete = {'answer': {'study_results': view['answer']['study_results'][:1] + view['answer']['study_results'][2:3]}}
    assert prisma_records.studies_and_results(complete)['19:1'][0] == 'complete'
    found = prisma.report(view, EDITION)
    element = next(i for i in found['items'] if i['id'] == '19')['elements'][0]
    assert element['status'] == 'partial'
    assert not [link for link in found['links']['unresolved'] if link['item'] == '19' and link['element'] == 1]


def test_19_1_reads_a_ratio_s_groups_as_values_and_needs_standard_deviations_for_a_standardised_difference():
    def measured(identifier, measure):
        found = result(identifier, 'S1', 'MD 1')
        groups = [{'group_id': name, 'value': reported('10'), 'denominator': reported('20'), 'standard_deviation': None}
                  for name in ('G1', 'G2')]
        return dict(found, outcome_result=dict(found['outcome_result'], effect_measure=reported(measure), groups=groups))
    for measure in ('Geometric mean ratio', 'Mean ratio', 'Ratio of means', 'Standardised mortality ratio', 'Median difference'):
        status, [passage] = prisma_records.studies_and_results({'answer': {'study_results': [measured('R1', measure)]}})['19:1']
        assert (status, passage['text']) == ('complete', 'R1 · S1 · Recall: G1 value 10, n 20; G2 value 10, n 20.'), measure
    for measure in ("Hedges' g", "Cohen's d", 'Difference in means'):
        status, [passage] = prisma_records.studies_and_results({'answer': {'study_results': [measured('R1', measure)]}})['19:1']
        assert (status, passage['text']) == ('missing', 'R1 · S1 · Recall: G1 mean 10, n 20, SD not recorded; '
                                                        'G2 mean 10, n 20, SD not recorded.'), measure


def test_a_standard_deviation_recorded_on_a_ratio_or_count_result_does_not_make_it_continuous():
    def measured(measure):
        found = result('R1', 'S1', 'RR 1.2')
        groups = [{'group_id': 'G1', 'value': reported('12'), 'denominator': reported('45'), 'standard_deviation': reported('3.1')},
                  {'group_id': 'G2', 'value': reported('20'), 'denominator': reported('44'), 'standard_deviation': None}]
        return dict(found, outcome_result=dict(found['outcome_result'], effect_measure=reported(measure), groups=groups))
    for measure in ('Risk ratio', 'Odds ratio', 'Risk difference', 'Incidence rate difference', 'Proportion of events'):
        status, [passage] = prisma_records.studies_and_results({'answer': {'study_results': [measured(measure)]}})['19:1']
        assert status == 'complete', measure
        assert passage['text'] == 'R1 · S1 · Recall: G1 value 12, SD 3.1, n 45; G2 value 20, n 44.', measure
    status, [passage] = prisma_records.studies_and_results({'answer': {'study_results': [measured(None)]}})['19:1']
    assert status == 'missing' and 'G2 mean 20, n 44, SD not recorded' in passage['text']


def test_a_typed_precision_is_answered_in_words_and_cites_each_part():
    parts = {'kind': 'confidence_interval', 'level': reported('95'), 'low': reported('0.4'), 'high': reported('3.8'),
             'number': None, 'text': None}
    typed = dict(result('R1', 'S1', 'MD 2.1'), outcome_result={'estimate': reported('MD 2.1'), 'precision': parts, 'groups': []})
    found = prisma_records.studies_and_results({'answer': {'study_results': [typed]}})
    status, [answer] = found['19:2']
    assert status == 'complete'
    assert answer['text'] == 'R1 · S1 · Recall: estimate MD 2.1; precision 95% CI 0.4 to 3.8.'
    assert answer['evidence'] == ['/answer/study_results/0/outcome_result/estimate',
                                  *(f'/answer/study_results/0/outcome_result/precision/{part}' for part in ('level', 'low', 'high'))]


def test_a_synthesis_written_as_decimal_text_reports_its_estimate_and_interval_as_recorded():
    view = syntheses()
    pooled = view['answer']['syntheses'][1]
    pooled['statistics']['analyses'][0].update(estimate='3.0', lower='1.610', upper='4.39', q='2.0', i2='50.0')
    pooled['statistics']['analyses'][1].update(estimate='1' + '0' * 400, lower=None, upper=None)
    found = prisma_records.synthesis_results(view)
    lines = found['20b:2'][1][0]['text'].splitlines()
    assert any(line.endswith(': 3.0 (95% interval 1.610 to 4.39).') for line in lines), lines
    assert any(line.endswith(': no estimate, interval not recorded.') for line in lines), lines
    assert any('Q 2.0' in line and 'I² 50.0' in line for line in found['20b:3'][1][0]['text'].splitlines())


def test_a_state_recorded_for_an_estimate_a_precision_part_or_a_group_value_is_said_and_cited():
    unclear = {'value': None, 'state': 'unclear', 'basis': 'Table 2 is cut off.', 'passage_ids': []}
    parts = {'kind': 'confidence_interval', 'level': dict(unclear, state='measured_not_reported'), 'low': reported('0.4'),
             'high': reported('3.8'), 'number': None, 'text': None}
    typed = dict(result('R1', 'S1', 'MD 2.1'), outcome_result={
        'estimate': unclear, 'precision': parts,
        'groups': [{'group_id': 'G1', 'value': reported('4'), 'denominator': dict(unclear, state='not_measured')}]})
    found = prisma_records.studies_and_results({'answer': {'study_results': [typed]}})
    status, [answer] = found['19:2']
    assert status == 'missing'
    assert answer['text'].startswith('R1 · S1 · Recall: estimate unclear; precision ')
    place = '/answer/study_results/0/outcome_result'
    assert answer['evidence'] == [f'{place}/estimate', *(f'{place}/precision/{p}' for p in ('level', 'low', 'high'))]
    _, [groups] = found['19:1']
    assert 'G1 value 4, n not measured' in groups['text'] and f'{place}/groups/0/denominator' in groups['evidence']


def test_19_1_gives_a_binary_result_s_events_and_proportion_when_it_records_events():
    found = result('R1', 'S1', 'RR 1')
    groups = [{'group_id': g, 'events': reported(e), 'value': reported(v), 'denominator': reported(n), 'standard_deviation': None}
              for g, e, v, n in (('G1', '27', '77.1', '35'), ('G2', None, '58.8', '34'))]
    view = {'answer': {'study_results': [dict(found, outcome_result=dict(found['outcome_result'], effect_measure=reported('Risk ratio'),
                                                                          groups=groups))]}}
    status, [passage] = prisma_records.studies_and_results(view)['19:1']
    assert passage['text'].splitlines()[0] == 'R1 · S1 · Recall: G1 events 27, proportion 77.1, n 35; G2 proportion 58.8, n 34, events not recorded.'
    assert status == 'missing'
    assert '/answer/study_results/0/outcome_result/groups/0/events' in passage['evidence']
    groups[1]['events'] = reported('20')
    assert prisma_records.studies_and_results(view)['19:1'][0] == 'complete'


def test_a_legal_search_with_a_date_filter_does_not_claim_no_date_restriction():
    dated = json.dumps({'q': 'notified body liability', 'namespace': 'case_law', 'date_start': '2015-01-01'})
    row = dict(search('legaldatahunter', '2026-12-14T08:00:00+00:00', 'q5'), search=dated)
    _, found = answered({}, {'searches': [search('openalex', '2026-12-14T07:00:00+00:00'), row]})
    assert found['6:3']['passages'][0]['text'] == ('Legal Data Hunter: 1 search, last on 2026-12-14. '
                                                   'Some searches limit documents by date; the dates are in the recorded queries.')
    row['search'] = json.dumps({'q': 'notified body liability', 'namespace': 'case_law'})
    _, found = answered({}, {'searches': [row]})
    assert found['6:3']['passages'][0]['text'].endswith('No date restriction is recorded.')
