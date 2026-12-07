import json

from canary import methods, prisma, prisma_records

EDITION = {'entries': [], 'last_entry': 'initial'}


def search(source, last, query='q1', attempted=True):
    return {'query_id': query, 'source': source, 'search': 'caffeine sprint', 'attempted': attempted, 'round': 1,
            'last_search': last}


def mine(report):
    return [link for link in report['links']['unresolved'] if link['item'] == '6']


def answered(view, appendix):
    appendix = dict({'question': 'Q', 'sections': []}, **json.loads(json.dumps(appendix)))
    report = prisma.report(view, EDITION, methods.with_history(appendix, []))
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
