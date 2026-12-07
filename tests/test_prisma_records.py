import json

from canary import methods, prisma, prisma_records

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
    assert found['8:1']['status'] == 'complete'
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
    syntheses[1]['effect_measure'] = None
    assert prisma_records.effect_measures(view)['12:1'][0] == 'partial'
    alone = prisma_records.effect_measures({'answer': {'protocol_outcomes': outcomes[:1]}})['12:1']
    assert alone[0] == 'partial' and alone[1][0]['text'].endswith(
        'No synthesis was recorded, so no effect measure used in one can be given.')
    assert prisma_records.effect_measures({}) == {}
