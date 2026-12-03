import copy
import json

from canary import compact_bundle, methods, prisma, prisma_abstract, review_history, runs
from canary.candidate_index import CandidateIndex
from canary.disclosures import collect, declared
from test_compact_bundle import prepared
from test_disclosures import disclosure, entries
from test_coverage_runtime import work
from test_review_decisions_api import review_client  # noqa: F401

EDITION = {'entries': [], 'last_entry': 'initial'}


def search(source, last, attempted=True):
    return dict(query_id='q1', source=source, attempted=attempted, last_search=last)


def appendix(**fields):
    return {'searches': [], 'study_count': dict(count=None, included_reports=3, reasons=['Report r1 is not linked to a study.'],
                                                uncertain=[]), 'disclosures': collect({}, []), **fields}


def statuses(result, item):
    return [e['status'] for e in next(i for i in result['items'] if i['id'] == item)['elements']]


def texts(result, item, element=1):
    return [p['text'] for p in next(i for i in result['items'] if i['id'] == item)['elements'][element - 1]['passages']]


def test_sources_and_their_last_search_dates_come_from_the_search_records():
    rows = [search('openalex', '2026-11-02T10:00:00+00:00'), search('openalex', '2026-11-04T09:00:00+00:00'),
            search('clinicaltrials', None), search('osf', '2026-11-01T00:00:00+00:00', attempted=False)]
    result = prisma.report({}, EDITION, appendix(searches=rows))
    assert statuses(result, 'abstract-4') == ['complete', 'partial']
    assert texts(result, 'abstract-4') == ['Sources searched: OpenAlex, ClinicalTrials.gov.']
    assert texts(result, 'abstract-4', 2) == ['OpenAlex: last searched 2026-11-04\nClinicalTrials.gov: last search date not recorded']


def test_a_paper_count_leaves_unknown_study_and_participant_totals_open():
    view = {'coverage': {'reviewed_papers': 12, 'included_study_count': 9, 'participant_count': 400}}
    result = prisma.report(view, EDITION, appendix())
    assert statuses(result, 'abstract-7')[:2] == ['missing', 'missing']
    assert texts(result, 'abstract-7') == ['Unknown for 3 included reports.\nReport r1 is not linked to a study.\n'
                                           '12 papers were reviewed. A paper count is not a study count.']
    assert texts(result, 'abstract-7', 2)[0].startswith('Unknown, because the number of included studies is unknown.')
    assert {c['label']: c['value'] for c in result['counts']} == {
        'Unique candidate records': None, 'Included reports': 3, 'Reviewed publications': 12, 'Included studies': None, 'Participants': None}


def test_settled_totals_answer_the_abstract_and_the_counts_alike():
    studies = [{'id': 's1', 'subject': 'participants', 'subject_count': 40}, {'id': 's2', 'subject': 'participants', 'subject_count': 60},
               {'id': 'retired', 'subject': 'participants', 'subject_count': 999}]
    record = appendix(study_count=dict(count=2, included_reports=3, reasons=[], uncertain=[]), studies={'s1': {}, 's2': {}})
    result = prisma.report({'answer': {'studies': studies}}, EDITION, record)
    assert statuses(result, 'abstract-7')[:2] == ['complete', 'complete']
    assert texts(result, 'abstract-7') == ['2 studies from 3 included reports.']
    assert texts(result, 'abstract-7', 2) == ['100 participants across 2 studies.']
    assert [c['value'] for c in result['counts']][1:] == [3, None, 2, 100]
    studies[1]['subject_count'] = None
    result = prisma.report({'answer': {'studies': studies}}, EDITION, record)
    assert statuses(result, 'abstract-7')[1] == 'missing' and result['counts'][-1]['value'] is None
    assert 'Study s2 has no single total of participants.' in texts(result, 'abstract-7', 2)[0]


def test_a_counted_study_without_a_recorded_total_leaves_the_participant_total_open():
    studies = [{'id': 's1', 'subject': 'participants', 'subject_count': 40}]
    record = appendix(study_count=dict(count=2, included_reports=2, reasons=[], uncertain=[]), studies={'s1': {}, 'r2': {}})
    result = prisma.report({'answer': {'studies': studies}}, EDITION, record)
    assert statuses(result, 'abstract-7')[:2] == ['complete', 'missing']
    assert texts(result, 'abstract-7', 2) == ['40 participants across 1 study.\n'
                                              'Study r2 is counted, but the review records no subject total for it.']
    assert result['counts'][-1]['value'] is None
    result = prisma.report({'answer': {'studies': []}}, EDITION, record)
    assert texts(result, 'abstract-7', 2)[0].splitlines()[1:] == [
        'Study r2 is counted, but the review records no subject total for it.',
        'Study s1 is counted, but the review records no subject total for it.']


def synthesis(identifier, kind, analyses=None, direction='Favours caffeine.'):
    statistics = {'analyses': analyses, 'direction': direction} if analyses is not None else None
    return {'id': identifier, 'outcome': 'Sprint time', 'comparison': identifier, 'study_result_ids': ['r1', 'r2'],
            'method': {'kind': kind, 'description': 'Combined by inverse variance.'}, 'display': 'Forest plot.',
            'effect_measure': 'Mean difference', 'statistics': statistics,
            'explanation': None if analyses is not None else {'direction': direction}}


def test_missing_estimates_and_participant_totals_are_shown_per_synthesis():
    graph = {'study_results': [{'id': 'r1', 'study_id': 's1'}, {'id': 'r2', 'study_id': 's2'}],
             'studies': [{'id': 's1', 'subject_count': 20}, {'id': 's2', 'subject_count': None}],
             'syntheses': [synthesis('Caffeine vs placebo', 'statistical',
                                     [{'model': 'dersimonian_laird_random', 'primary': True, 'estimate': -0.4, 'lower': -0.7, 'upper': -0.1}]),
                           synthesis('Caffeine vs water', 'statistical', [], direction='')]}
    result = prisma.report({'answer': graph}, EDITION)
    assert statuses(result, 'abstract-6') == ['complete']
    assert texts(result, 'abstract-6')[0] == 'Sprint time · Caffeine vs placebo: Statistical. Combined by inverse variance. Forest plot.'
    assert statuses(result, 'abstract-8')[1:] == ['partial', 'partial', 'partial']
    assert texts(result, 'abstract-8', 2)[0] == ('Sprint time · Caffeine vs placebo: 2 studies, participant total unknown. '
                                                 'Study s2 has no single total of subjects.')
    assert texts(result, 'abstract-8', 3) == [
        'Sprint time · Caffeine vs placebo: Mean difference -0.4 (95% interval -0.7 to -0.1), dersimonian_laird_random.',
        'Sprint time · Caffeine vs water: no summary estimate was recorded.']
    assert texts(result, 'abstract-8', 4)[1] == 'Sprint time · Caffeine vs water: the direction of the result was not recorded.'
    graph['syntheses'] = [synthesis('Caffeine vs placebo', 'narrative')]
    result = prisma.report({'answer': graph}, EDITION)
    assert statuses(result, 'abstract-8')[2:] == ['inapplicable', 'complete']


def test_funding_and_registration_come_from_the_disclosures_and_an_unanswered_one_says_so():
    spec = {'registration': {'status': 'registered', 'registry': 'PROSPERO', 'identifier': 'CRD42026000001',
                             'record_url': 'https://www.crd.york.ac.uk/prospero/CRD42026000001'}}
    result = prisma.report({}, EDITION, appendix(disclosures=collect(declared(spec, []), [])))
    assert statuses(result, 'abstract-11') == ['missing']
    assert texts(result, 'abstract-11') == ['Funding was not disclosed. Record it as disclosure:support.']
    assert statuses(result, 'abstract-12') == ['complete', 'complete']
    assert texts(result, 'abstract-12', 2)[0].startswith('Registered: PROSPERO, CRD42026000001')
    stated = collect({}, entries(disclosure('support', 'stated', 'Funded by the Lake Trust, grant LT-42.')))
    result = prisma.report({}, EDITION, appendix(disclosures=stated))
    assert statuses(result, 'abstract-11') == ['complete']
    assert next(i for i in result['items'] if i['id'] == 'abstract-11')['elements'][0]['passages'][0]['supplier'] == 'author'


def test_availability_names_where_materials_are_and_what_the_bundle_keeps():
    stated = collect({}, entries(disclosure('materials:code', 'public', 'Scripts.', 'https://github.com/lab/code'),
                                 disclosure('materials:extracted_data', 'public', 'Data.', '/Users/lee/data.csv')))
    references = [{'paper': {'doi': '10.1/x', 'extra': {'local_file': '/papers/a.pdf'}}},
                  {'paper': {'oa_url': 'file:///papers/b.pdf', 'extra': {}}}]
    view = {'answer': {'references': references, 'passages': [{'id': 'p1'}, {'id': 'p2'}]}}
    rows = {row['label']: row['text'] for row in prisma_abstract.availability(view, appendix(disclosures=stated))}
    assert rows['Analytic code'] == 'Publicly available: Scripts.\nPublic link: https://github.com/lab/code'
    assert rows['Data extracted from included studies'].splitlines()[1] == 'Location given: /Users/lee/data.csv (not a public link)'
    assert rows['Data collection forms'] == 'Not answered.'
    assert rows['Review bundle'].splitlines() == [
        'Passages: the bundle keeps 2 supporting passages verbatim.', 'Source links: 1 of 2 sources carry a DOI or public link.',
        'Full papers: 1 of 2 sources have a copy saved with the bundle. A saved copy is a local file and does not give readers public access.']
    for reference in references:
        reference['source_retention'] = 'excerpts_only'
    assert prisma_abstract.retention(view)[-1] == 'Full papers: not retained. The bundle keeps the passages and links only.'
    assert prisma_abstract.retention({})[1] == 'Sources: the review records none, so there are no source links or saved papers.'
    assert 'Materials and what the bundle keeps' in prisma.html(prisma.report(view, EDITION, appendix(disclosures=stated)))


def test_the_abstract_agrees_with_the_methods_appendix_through_the_api(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    appendix = client.get('/api/runs/review/prisma/methods').json()
    distinct = next(e['text'] for s in appendix['sections'] for e in s['entries'] if e['label'] == 'Distinct studies')
    checklist = client.get('/api/runs/review/prisma/checklist').json()
    abstract = [item for item in checklist['items'] if item['id'].startswith('abstract-')]
    assert [item['id'] for item in abstract] == [f'abstract-{n}' for n in range(1, 13)]
    assert texts(checklist, 'abstract-7')[0].splitlines()[0] == distinct.splitlines()[0]
    assert {c['label']: c['value'] for c in checklist['counts']}['Included studies'] == appendix['study_count']['count']
    assert texts(checklist, 'abstract-7', 2) == ['No included study was recorded, so there is no participant total.']
    assert texts(checklist, 'abstract-11') == ['Funding was not disclosed. Record it as disclosure:support.']
    assert [row['label'] for row in checklist['availability']][-1] == 'Review bundle'


UNMATCHED = ('The saved review keeps no record of which retrieved records the decisions belong to, '
             'so it cannot show that every retrieved record was screened.')
DESCRIPTION = entries(disclosure('description', 'stated', 'Caffeine and sprint performance in trained adults.'))


def recorded_work(path, decided, pages=3, complete=True, **selection):
    path.mkdir()
    with CandidateIndex(path) as index:
        index.add_page([work(f'W{n}') for n in range(1, 5)], 'q1', 1)
        index.add_page([work('W1')], 'q2', 1)
    choices = dict(decisions=[dict(work_id=f'W{n}', decision='exclude', reason='Off topic.') for n in decided], **selection)
    (path / 'selection.json').write_text(json.dumps(choices))
    queries = {'q1': dict(search='caffeine sprint', pages=pages, complete=complete), 'q2': dict(search='caffeine', pages=1, complete=True)}
    (path / 'search-progress.json').write_text(json.dumps(dict(adapter='openalex', queries=queries)))
    view = dict(paper_selection=dict(selection=choices, reviewed_papers=[]),
                query_net=dict(queries=[dict(id='q1', search='caffeine sprint'), dict(id='q2', search='caffeine')]))
    return view, path


def drafted(view, path, history=DESCRIPTION):
    appendix = methods.with_history(methods.report(copy.deepcopy(view), path), history)
    return prisma.report(view, EDITION, appendix), appendix


def test_the_systematic_review_label_follows_the_recorded_searches_and_screening_and_not_the_description(tmp_path):
    finished, _ = drafted(*recorded_work(tmp_path / 'complete', range(1, 5)))
    assert finished['title'] == dict(text='Caffeine and sprint performance in trained adults: a systematic review',
                                     description='Caffeine and sprint performance in trained adults.', systematic=True, unfinished=[])
    assert statuses(finished, 'abstract-1') == ['complete'] and statuses(finished, '1') == ['complete', 'complete']
    selective, _ = drafted(*recorded_work(tmp_path / 'selective', [1, 2], ended_by='paper_target'))
    assert selective['title']['text'] == 'Caffeine and sprint performance in trained adults'
    assert selective['title']['systematic'] is False
    assert selective['title']['description'] == finished['title']['description']
    assert selective['title']['unfinished'] == ['Screening is unfinished: 2 retrieved records await a decision.',
                                                'Screening stopped when the paper target was reached.']
    assert statuses(selective, 'abstract-1') == ['missing']
    assert texts(selective, 'abstract-1')[0].splitlines()[:2] == [
        'Systematic-review label withheld: the recorded work does not yet support it.',
        'Draft title: Caffeine and sprint performance in trained adults']


def test_a_paused_search_or_outstanding_screening_withholds_the_label_until_the_work_resumes(tmp_path):
    view, path = recorded_work(tmp_path / 'paused', range(1, 5), pages=2, complete=False)
    paused, _ = drafted(view, path)
    assert (paused['title']['text'], paused['title']['systematic']) == ('Caffeine and sprint performance in trained adults', False)
    assert paused['title']['unfinished'] == ['Search q1 on OpenAlex is unfinished: it stopped after 2 pages.']
    page = prisma.html(paused)
    assert page.index('<h2>Draft title</h2><p><strong>Caffeine and sprint performance in trained adults</strong></p>\n'
                      '<p>The systematic-review label is withheld until the recorded work supports it.</p>') < page.index('<h2>Abstract</h2>')
    assert 'Search q1 on OpenAlex is unfinished' in page
    (path / 'search-progress.json').write_text(json.dumps(dict(adapter='openalex', queries={
        'q1': dict(search='caffeine sprint', pages=3, complete=True), 'q2': dict(search='caffeine', pages=1, complete=True)})))
    assert drafted(view, path)[0]['title']['text'].endswith(': a systematic review')
    view, path = recorded_work(tmp_path / 'screening', [1, 2, 3])
    waiting, appendix = drafted(view, path)
    assert waiting['title']['unfinished'] == ['Screening is unfinished: 1 retrieved record awaits a decision.']
    for section in appendix['sections']:
        for row in section['entries']:
            row['evaluation'] = 'Screening recall 0.99 on held-out reviews.'
    assert prisma.report({**view, 'evaluation': {'screening_recall': 0.99}}, EDITION, appendix)['title'] == waiting['title']
    choices = json.loads((path / 'selection.json').read_text())
    choices['decisions'].append(dict(work_id='W4', decision='exclude', reason='Not a sprint trial.'))
    (path / 'selection.json').write_text(json.dumps(choices))
    view['paper_selection']['selection'] = choices
    assert drafted(view, path)[0]['title']['unfinished'] == []


def test_without_a_description_or_saved_progress_the_title_says_what_is_missing(tmp_path):
    report, _ = drafted(*recorded_work(tmp_path / 'complete', range(1, 5)), history=[])
    assert report['title'] == dict(text=None, description=None, systematic=True, unfinished=[])
    assert '<p><strong>No review description was recorded.</strong></p>' in prisma.html(report)
    assert texts(report, 'abstract-1') == ['The planned searches finished and every retrieved record was screened, so the '
                                           'systematic-review label can be used once the review has a description.\n'
                                           'No review description was recorded. Record it as disclosure:description.']
    assert statuses(report, '1')[1] == 'missing'
    bare = prisma.report({}, EDITION, {key: value for key, value in appendix().items() if key != 'study_count'})
    assert bare['title']['unfinished'] == [
        'The search progress was not saved, so the record cannot show that the planned searches finished.',
        'No screening record was saved, so the record cannot show that every retrieved record was screened.']
    assert prisma.report({}, EDITION)['title'] is None
    assert texts(bare, 'abstract-7')[0] == 'Unknown.\nThe saved methods appendix records no distinct-study count.'


def test_a_retained_appendix_without_search_progress_reads_the_progress_and_screening_counts_from_the_review(tmp_path, monkeypatch):
    prepared(tmp_path)
    manifest = compact_bundle.retain(tmp_path)
    monkeypatch.setattr(review_history, 'retained_methods', lambda *_: dict(question='Q', searches=[], sections=[]))
    progress = dict(queries={'q1': dict(search='caffeine cycling', pages=1, matched=21235, complete=False, failure_status=401),
                             'q2': dict(search='caffeine', pages=4, complete=True)})
    decisions = [dict(work_id=f'W{n}', decision='defer' if n > 20 else 'exclude') for n in range(1, 24)]
    view = dict(query_net=dict(queries=[dict(id='q1'), dict(id='q2')]), paper_selection=dict(selection=dict(decisions=decisions)),
                coverage=dict(search_progress=progress, discovered_candidates=469, assessed_candidates=23))
    appendix = methods.with_history(methods.for_bundle(tmp_path, manifest, None, view), DESCRIPTION)
    report = prisma.report(view, EDITION, appendix)
    assert report['title']['unfinished'] == [
        'Search q1 on OpenAlex is unfinished: it failed (HTTP 401) after 1 page of 21,235 matches.',
        'Screening is unfinished: 20 of the 469 records found after removing duplicates have a decision, so 449 records await one (3 deferred).',
        UNMATCHED]
    assert next(i for i in report['items'] if i['id'] == 'abstract-1')['elements'][0]['passages'][0]['evidence'] == [
        '/methods/planned', '/coverage/discovered_candidates', '/paper_selection/selection/decisions', '/paper_selection/reviewed_papers',
        '/disclosures/description']
    view['paper_selection']['selection']['decisions'] = [dict(work_id=f'W{n}', decision='exclude') for n in range(1, 470)]
    progress['queries']['q1'].update(complete=True, failure_status=None)
    appendix = methods.with_history(methods.for_bundle(tmp_path, manifest, None, view), DESCRIPTION)
    final = prisma.report(view, EDITION, appendix)['title']
    assert (final['systematic'], final['unfinished']) == (False, [UNMATCHED])
    view['paper_selection']['selection']['decisions'] = [dict(work_id='W1', decision='exclude'), dict(work_id='W2', decision='exclude')]
    view['coverage']['discovered_candidates'] = 1
    assert prisma.report(view, EDITION, appendix)['title']['unfinished'] == [UNMATCHED]


def test_a_synthesis_does_not_add_participants_that_its_studies_share():
    graph = {'study_results': [{'id': 'r1', 'study_id': 's1'}, {'id': 'r2', 'study_id': 's2'}],
             'studies': [{'id': 's1', 'subject': 'participants', 'subject_count': 20,
                          'shared_with': [{'study_id': 's2', 'shares': 'participants'}]},
                         {'id': 's2', 'subject': 'participants', 'subject_count': 15}],
             'syntheses': [synthesis('Caffeine vs placebo', 'narrative')]}
    result = prisma.report({'answer': graph}, EDITION)
    assert statuses(result, 'abstract-8')[1] == 'partial'
    assert texts(result, 'abstract-8', 2) == ['Sprint time · Caffeine vs placebo: 2 studies, participant total unknown. '
                                              'Studies s1 and s2 share participants, so their counts of participants may overlap.']
    graph['studies'][0]['shared_with'] = []
    assert texts(prisma.report({'answer': graph}, EDITION), 'abstract-8', 2) == [
        'Sprint time · Caffeine vs placebo: 2 studies, 35 participants.']


def test_a_setting_recorded_by_several_study_results_is_listed_once():
    setup = {'value': 'Female cyclists on a cycle ergometer.', 'paragraph_ids': ['p1']}
    graph = {'study_results': [{'id': 'r1', 'fields': {'setup': setup}}, {'id': 'r2', 'fields': {'setup': {**setup, 'paragraph_ids': ['p2']}}},
                               {'id': 'r3', 'fields': {'setup': {'value': 'Trained men in the heat.'}}}]}
    element = next(i for i in prisma.report({'answer': graph}, EDITION)['items'] if i['id'] == 'abstract-7')['elements'][2]
    assert [p['text'] for p in element['passages']] == ['Female cyclists on a cycle ergometer.', 'Trained men in the heat.']
    assert element['passages'][0]['evidence'] == ['/answer/study_results/0/fields/setup/value', 'p1',
                                                  '/answer/study_results/1/fields/setup/value', 'p2']
    main = next(i for i in prisma.report({'answer': graph}, EDITION)['items'] if i['id'] == '17')['elements'][1]
    assert [p['text'] for p in main['passages']] == ['Female cyclists on a cycle ergometer.', 'Trained men in the heat.']


def test_a_primary_analysis_without_numbers_reads_as_no_summary_estimate():
    for broken in (None, 'about -0.4', float('nan')):
        analysis = {'model': 'dersimonian_laird_random', 'primary': True, 'estimate': broken, 'lower': -0.7, 'upper': -0.1}
        graph = {'syntheses': [synthesis('Caffeine vs placebo', 'statistical', [analysis])]}
        result = prisma.report({'answer': graph}, EDITION)
        assert texts(result, 'abstract-8', 3) == ['Sprint time · Caffeine vs placebo: no summary estimate was recorded.']
        assert statuses(result, 'abstract-8')[2] == 'missing'


def test_deferred_records_and_pending_full_text_work_withhold_the_label_with_or_without_a_record_flow(tmp_path):
    view, path = recorded_work(tmp_path / 'deferred', [])
    choices = dict(decisions=[dict(work_id=f'W{n}', decision='defer', reason='Unclear.') for n in range(1, 5)])
    (path / 'selection.json').write_text(json.dumps(choices))
    view['paper_selection']['selection'] = choices
    report, appendix = drafted(view, path)
    assert report['title']['unfinished'] == ['Screening is unfinished: 4 retrieved records await a decision (4 deferred).']
    view['coverage'] = dict(discovered_candidates=4, assessed_candidates=4)
    appendix.pop('flow')
    flowless = prisma.report(view, EDITION, appendix)['title']
    assert flowless['systematic'] is False and flowless['text'] == 'Caffeine and sprint performance in trained adults'
    assert flowless['unfinished'] == ['Screening is unfinished: 0 of the 4 records found after removing duplicates have a decision, '
                                      'so 4 records await one (4 deferred).', UNMATCHED]
    choices['decisions'] = [dict(work_id='W1', decision='include'), *(dict(work_id=f'W{n}', decision='exclude') for n in range(2, 5))]
    assert prisma.report(view, EDITION, appendix)['title']['unfinished'] == [
        'Full-text work is unfinished: 1 included record has no full-text review or retrieval outcome recorded.', UNMATCHED]
    view['paper_selection']['reviewed_papers'] = [dict(work_id='W1', eligibility='core')]
    assert prisma.report(view, EDITION, appendix)['title']['unfinished'] == [UNMATCHED]
    (path / 'selection.json').write_text(json.dumps(choices))
    included, _ = drafted(view, path)
    assert included['title']['unfinished'] == []
    view['paper_selection']['reviewed_papers'] = []
    assert drafted(view, path)[0]['title']['unfinished'] == ['Full-text work is unfinished: 1 report awaits retrieval or full-text review.']
    view['paper_selection']['reviewed_papers'] = [dict(work_id='W1', eligibility='uncertain')]
    assert drafted(view, path)[0]['title']['unfinished'] == ['Full-text work is unfinished: 1 report read in full has no eligibility decision.']
    preview = ['Full-text work is unfinished: 1 report was seen only as a preview, so the full report has no eligibility decision.']
    view['paper_selection']['reviewed_papers'] = [dict(work_id='W1', eligibility='preview')]
    assert drafted(view, path)[0]['title']['unfinished'] == preview
    flowless = drafted(view, path)[1]
    flowless.pop('flow')
    view['coverage'] = dict(discovered_candidates=4)
    assert prisma.report(view, EDITION, flowless)['title'] == dict(
        text='Caffeine and sprint performance in trained adults', description='Caffeine and sprint performance in trained adults.',
        systematic=False, unfinished=[*preview, UNMATCHED])


def test_an_unstarted_query_keeps_the_source_its_plan_names():
    plan = dict(queries=[dict(id='q1', search='caffeine'), dict(id='q2', search='caffeine', source='clinicaltrials')])
    planned = methods.planned_searches(plan, dict(adapter='openalex', queries={'q1': dict(pages=2, complete=True)}))
    assert [(q['query_id'], q['source']) for q in planned['queries']] == [('q1', 'openalex'), ('q2', 'clinicaltrials')]
    assert prisma_abstract.unfinished(dict(planned=planned, flow={'identification': {'unique': 1}}))[0] == (
        'Search q2 on ClinicalTrials.gov is unfinished: it has not started.')


def test_other_units_are_not_reported_as_participants():
    studies = [{'id': 's1', 'subject': 'specimens', 'subject_count': 12}]
    record = appendix(study_count=dict(count=1, included_reports=1, reasons=[], uncertain=[]), studies={'s1': {}})
    graph = {'studies': studies, 'study_results': [{'id': 'r1', 'study_id': 's1'}],
             'syntheses': [synthesis('Polymer A vs B', 'narrative')]}
    graph['syntheses'][0]['study_result_ids'] = ['r1']
    result = prisma.report({'answer': graph}, EDITION, record)
    assert statuses(result, 'abstract-7')[1] == 'missing' and result['counts'][-1]['value'] is None
    assert texts(result, 'abstract-7', 2) == ['No participant total: no included study records participants.\n'
                                              'Other units counted, not participants: 12 specimens across 1 study.']
    assert texts(result, 'abstract-8', 2) == ['Sprint time · Polymer A vs B: 1 study, participant total unknown. '
                                              'Its studies count specimens, not participants.']
    studies.append({'id': 's2', 'subject': 'participants', 'subject_count': 30})
    record.update(study_count=dict(count=2, included_reports=2, reasons=[], uncertain=[]), studies={'s1': {}, 's2': {}})
    mixed = prisma.report({'answer': graph}, EDITION, record)
    assert texts(mixed, 'abstract-7', 2) == ['30 participants across 1 study.\n'
                                             'Other units counted, not participants: 12 specimens across 1 study.']
    assert statuses(mixed, 'abstract-7')[1] == 'complete' and mixed['counts'][-1]['value'] == 30
    graph['study_results'].append({'id': 'r2', 'study_id': 's2'})
    graph['syntheses'][0]['study_result_ids'] = ['r1', 'r2']
    assert texts(prisma.report({'answer': graph}, EDITION, record), 'abstract-8', 2) == [
        'Sprint time · Polymer A vs B: 2 studies, 30 participants.']
    studies.append({'id': 's3', 'subject': None, 'subject_count': 5})
    record.update(study_count=dict(count=3, included_reports=3, reasons=[], uncertain=[]), studies={'s1': {}, 's2': {}, 's3': {}})
    unknown = prisma.report({'answer': graph}, EDITION, record)
    assert statuses(unknown, 'abstract-7')[1] == 'missing' and unknown['counts'][-1]['value'] is None
