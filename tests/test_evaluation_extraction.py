import json
import random
from datetime import datetime, timezone

import pytest

from canary import evaluation, evaluation_extraction as extraction
from canary.research_bundle import file_hash

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def row(identifier, pmcid, outcome, kind='binary', split='TEST', intervention='Drug A', comparator='Placebo', **values):
    base = {'id': identifier, 'pmcid': pmcid, 'outcome': outcome, 'intervention': intervention, 'comparator': comparator,
            'outcome_type': kind, 'split': split}
    for arm in ('intervention', 'comparator'):
        for name in ('events', 'group_size', 'mean', 'standard_deviation'):
            base[f'{arm}_{name}'] = ''
    return base | values


ROWS = [row(1, 1, 'Mortality', intervention_events='5', intervention_group_size='50', comparator_events='',
            comparator_group_size='50'),
        row(2, 1, 'Pain score', kind='continuous', unit='mm', intervention_mean='3.45', intervention_standard_deviation='1.2',
            intervention_group_size='40', comparator_mean='4.10', comparator_group_size='40'),
        row(3, 1, 'Nausea', intervention_events='1'), row(4, 1, 'nausea.', intervention_events='2'),
        row(5, 2, 'Survival', intervention_events='9'), row(6, 2, 'Relapse', intervention_events='4'),
        row(7, 2, 'Fatigue', intervention='Drug B', intervention_events='4'),
        row(8, 3, 'Mortality', intervention_events='7'), row(9, 1, 'Mortality', split='DEV', intervention_events='5'),
        row(10, 4, 'Stroke', intervention_events=0, comparator_events=0, intervention_group_size=30, comparator_group_size=30),
        row(11, 5, 'Headache', intervention_events='2'), row(12, 5, 'Headache', intervention='Drug B', intervention_events='3')]


def pinned(root, name):
    path = root / name
    return {'path': name, 'sha256': file_hash(path), 'bytes': path.stat().st_size}


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    synergy, yun = tmp_path / 'refs' / 'synergy', tmp_path / 'refs' / 'yun'
    (synergy / 'Held_2021').mkdir(parents=True)
    (synergy / 'Held_2021' / 'labels.csv').write_text('openalex_id,doi,pmid,lens_id,label_included,label_abstract_included\n')
    (yun / 'evaluation/data').mkdir(parents=True)
    (yun / extraction.REFERENCE_FILE).write_text(json.dumps(ROWS))
    manifests = {'synergy-plus': {'id': 'synergy-plus', 'version': '3.0', 'reviews': [
                     {'key': 'Held_2021', 'role': 'held_out', 'title': 'Held', 'review_doi': '10.9/held',
                      'files': [pinned(synergy, 'Held_2021/labels.csv')]}]},
                 'yun-2024-rct-extraction': {'id': 'yun-2024-rct-extraction', 'version': '1bc768d',
                                             'fields': {'unevaluated': {'unit': 'The reference records no units.',
                                                                        'time_point': 'The reference records no time point.'}},
                                             'files': [pinned(yun, extraction.REFERENCE_FILE)]}}
    monkeypatch.setattr(evaluation, 'references', lambda: manifests)
    roots = {'synergy-plus': synergy, 'yun-2024-rct-extraction': yun}
    evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], roots, now=NOW)
    return tmp_path / 'eval', roots


def result(identifier, paper, outcome, groups, unit=None):
    return {'id': identifier, 'study_id': 'S1', 'papers': [paper], 'outcome': outcome, 'unit': unit, 'time_point': None,
            'groups': [{'group_id': f'G{n}', 'name': name, 'value': value, 'denominator': size, 'passage_ids': [f'P{n}']}
                       for n, (name, value, size) in enumerate(groups, 1)]}


RESULTS = [result('SR1', 'pmc1', 'mortality', [('Drug A', '5', '50'), ('placebo', '4', '50')]),
           result('SR2', 'pmc1', 'Pain score', [('Drug A', None, '40'), ('Placebo', '4.104', '40')], unit='cm'),
           result('SR3', 'pmc1', 'Nausea', [('Drug A', '1', '10'), ('Placebo', '1', '10')]),
           result('SR4', 'pmc2', 'Survival', [('Drug A', '9', '20'), ('Placebo', '8', '20')]),
           result('SR5', 'pmc2', 'Survival', [('Drug A', '9', '20'), ('Placebo', '8', '20')]),
           result('SR6', 'pmc2', 'Fatigue', [('Drug A', '4', '20'), ('Placebo', '3', '20')]),
           result('SR8', 'pmc5', 'Headache', [('Drug A', '2', '20'), ('Drug B', '3', '20'), ('Placebo', '1', '20')])]


def test_a_wrong_unit_and_an_omitted_value_are_separate_errors_after_matching(frozen):
    folder, roots = frozen
    scored = extraction.score(folder, roots, RESULTS)
    assert (scored['reference_records'], scored['on_papers_read'], scored['not_read'], scored['split']) == (11, 9, 2, 'TEST')
    fields = scored['fields']
    assert {name: (f['agree'], f['wrong'], f['missing'], f['reference_empty']) for name, f in fields.items()} == {
        'events': (1, 0, 0, 1), 'group_size': (4, 0, 0, 0), 'mean': (1, 0, 1, 0), 'unit': (0, 1, 0, 0)}
    assert fields['unit']['examples'] == [{'outcome': 'wrong', 'reference_id': 2, 'paper': 'pmc1', 'reference_outcome': 'Pain score', 'study_result_id': 'SR2',
                                           'matched_by': 'name', 'reference': 'mm', 'canary': 'cm', 'passage_ids': []}]
    assert fields['mean']['examples'] == [{'outcome': 'missing', 'reference_id': 2, 'paper': 'pmc1', 'reference_outcome': 'Pain score', 'study_result_id': 'SR2',
                                           'matched_by': 'name', 'arm': 'intervention', 'group_id': 'G1', 'reference': '3.45', 'canary': None,
                                           'passage_ids': ['P1']}]
    assert fields['events']['examples'][0] | {'passage_ids': None} == {
        'outcome': 'reference_empty', 'reference_id': 1, 'paper': 'pmc1', 'reference_outcome': 'Mortality', 'study_result_id': 'SR1', 'matched_by': 'name', 'arm': 'comparator',
        'group_id': 'G2', 'reference': None, 'canary': '4', 'passage_ids': None}
    assert set(scored['unevaluated']) == {'time_point', 'standard_deviation'}


def test_results_are_matched_by_paper_outcome_and_arm_before_numbers(frozen):
    folder, roots = frozen
    scored = extraction.score(folder, roots, RESULTS)
    assert scored['duplicates'] == [3, 4]
    assert scored['ambiguous'] == [{'reference_id': 5, 'paper': 'pmc2', 'outcome': 'Survival', 'study_result_ids': ['SR4', 'SR5']},
                                   {'reference_id': 11, 'paper': 'pmc5', 'outcome': 'Headache', 'study_result_ids': ['SR8']},
                                   {'reference_id': 12, 'paper': 'pmc5', 'outcome': 'Headache', 'study_result_ids': ['SR8']}]
    assert scored['results']['unmatched'] == [
        {'reference_id': 6, 'paper': 'pmc2', 'outcome': 'Relapse', 'intervention': 'Drug A', 'comparator': 'Placebo', 'reason': 'outcome'},
        {'reference_id': 7, 'paper': 'pmc2', 'outcome': 'Fatigue', 'intervention': 'Drug B', 'comparator': 'Placebo', 'reason': 'arm'}]
    assert scored['results']['matched_by'] == {'name': 2, 'judge': 0}
    assert (scored['results']['matched']['found'], scored['results']['matched']['total']) == (2, 4)
    assert scored['results']['denominator'] == '4 reference results on papers this run read, excluding duplicates and ambiguous matches'


def test_measures_agree_at_the_precision_the_reference_reports_and_counts_exactly(frozen):
    folder, roots = frozen
    close = [result('SR2', 'pmc1', 'Pain score', [('Drug A', '3.454', '40.0'), ('Placebo', '4.11', '40')], unit='mm')]
    fields = extraction.score(folder, roots, close)['fields']
    assert (fields['mean']['agree'], fields['mean']['wrong'], fields['group_size']['agree'], fields['unit']['agree']) == (1, 1, 2, 1)
    wrong = [result('SR1', 'pmc1', 'Mortality', [('Drug A', '5.4', '50'), ('Placebo', 'five', '51')])]
    fields = extraction.score(folder, roots, wrong)['fields']
    assert (fields['events']['wrong'], fields['group_size']['agree'], fields['group_size']['wrong']) == (1, 1, 1)
    assert fields['events']['examples'][0]['canary'] == '5.4' and fields['events']['examples'][1]['outcome'] == 'reference_empty'


def test_a_recorded_value_is_read_as_the_number_it_starts_with(frozen):
    folder, roots = frozen
    stated = [result('SR2', 'pmc1', 'Pain score', [('Drug A', '3.45 (95% CI 2.1\u20134.8)', '40 randomised'), ('Placebo', '\u22124.1 (SE 0.3)', '40')])]
    fields = extraction.score(folder, roots, stated)['fields']
    assert (fields['mean']['agree'], fields['mean']['wrong'], fields['group_size']['agree']) == (1, 1, 2)
    assert fields['mean']['examples'][0]['canary'] == '\u22124.1 (SE 0.3)'
    worded = [result('SR1', 'pmc1', 'Mortality', [('Drug A', '5%', '50'), ('Placebo', 'proportion 0.1; count unreported', '51')])]
    fields = extraction.score(folder, roots, worded)['fields']
    assert (fields['events']['agree'], fields['events']['wrong']) == (0, 1)


def test_the_reference_split_follows_the_freeze_and_a_changed_file_is_refused(frozen):
    folder, roots = frozen
    assert [r['id'] for r in extraction.reference_records(evaluation.read_freeze(folder), roots)] == [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12]
    (roots['yun-2024-rct-extraction'] / extraction.REFERENCE_FILE).write_text('[]')
    with pytest.raises(ValueError, match='no longer matches'):
        extraction.score(folder, roots, RESULTS)


def test_a_reference_count_of_zero_is_a_value_to_match(frozen):
    folder, roots = frozen
    zeros = [result('SR7', 'pmc4', 'Stroke', [('Drug A', '0', '30'), ('Placebo', None, '30')])]
    fields = extraction.score(folder, roots, zeros)['fields']
    assert (fields['events']['agree'], fields['events']['missing'], fields['group_size']['agree']) == (1, 1, 2)
    assert fields['events']['examples'] == [{'outcome': 'missing', 'reference_id': 10, 'paper': 'pmc4', 'reference_outcome': 'Stroke', 'study_result_id': 'SR7',
                                             'matched_by': 'name', 'arm': 'comparator', 'group_id': 'G2', 'reference': '0', 'canary': None,
                                             'passage_ids': ['P2']}]


def test_saved_results_are_read_from_the_exported_answer(tmp_path):
    from canary import study_table

    def field(text, *ids):
        return {'text': text, 'passage_ids': list(ids)}
    studies = [{'id': 'S1', 'groups': [{'id': 'G1', 'description': field('Drug A', 'R1-p0'), 'sample_size': None},
                                       {'id': 'G2', 'description': field('Placebo', 'R1-p0'), 'sample_size': None}]}]
    raw = {'id': 'SR1', 'study_id': 'S1', 'reference_ids': ['R1', 'W77'], 'outcome': {'id': 'O1', 'protocol_version': 'V1'},
           'outcome_result': {'time_point': field('30 days', 'R1-p3'),
                              'groups': [{'group_id': 'G1', 'value': field('5', 'R1-p2'), 'denominator': field('50', 'R1-p1')},
                                         {'group_id': 'G2', 'value': None, 'denominator': None}]}}
    exported = dict(raw, fields={'units': {'value': 'deaths', 'paragraph_ids': ['R1-p4']}}, **study_table.export_result(raw))
    graph = {'references': [{'id': 'R1', 'paper': {'doi': 'https://doi.org/10.1/X', 'url': 'https://www.ncbi.nlm.nih.gov/pmc/articles/PMC57750/',
                                                   'extra': {'local_file': 'papers/R1.txt'}}},
                            {'id': 'W77', 'paper': {'url': 'https://openalex.org/W77', 'extra': {'local_source': 'lib/PMC9.txt'}}}],
             'protocol_outcomes': [{'id': 'O1', 'name': 'Mortality'}], 'studies': study_table.export(studies), 'study_results': [exported]}
    (tmp_path / 'answer.json').write_text(json.dumps(graph))
    assert extraction.run_results(tmp_path)[0]['outcome'] == 'Mortality'
    graph['study_results'][0]['fields']['outcome'] = {'value': 'Death within 30 days', 'paragraph_ids': ['R1-p3']}
    (tmp_path / 'answer.json').write_text(json.dumps(graph))
    assert extraction.run_results(tmp_path) == [{
        'id': 'SR1', 'study_id': 'S1', 'papers': ['10.1/x', 'pmc57750', 'pmc9', 'r1', 'w77'], 'outcome': 'Death within 30 days',
        'unit': 'deaths', 'time_point': '30 days', 'unit_passage_ids': ['R1-p4'], 'time_point_passage_ids': ['R1-p3'],
        'groups': [{'group_id': 'G1', 'name': 'Drug A', 'value': '5', 'denominator': '50', 'passage_ids': ['R1-p1', 'R1-p2']},
                   {'group_id': 'G2', 'name': 'Placebo', 'value': None, 'denominator': None, 'passage_ids': []}]}]


def test_a_paper_read_without_results_counts_its_reference_results_as_unmatched(frozen):
    folder, roots = frozen
    scored = extraction.score(folder, roots, RESULTS, papers_read=['pmc3'])
    assert (scored['on_papers_read'], scored['not_read']) == (10, 1)
    assert {'reference_id': 8, 'paper': 'pmc3', 'outcome': 'Mortality', 'intervention': 'Drug A', 'comparator': 'Placebo',
            'reason': 'paper'} in scored['results']['unmatched']
    assert (scored['results']['matched']['found'], scored['results']['matched']['total']) == (2, 5)


def test_papers_read_come_from_review_records_of_obtained_papers(tmp_path):
    common = tmp_path / 'common'
    (common / 'passages').mkdir(parents=True)
    (common / 'download-receipts').mkdir()
    (common / 'references.json').write_text(json.dumps([
        {'id': 'W1', 'doi': 'https://doi.org/10.1/A', 'url': 'https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11/'},
        {'id': 'W4', 'url': 'https://example.org/unreviewed.pdf'}]))
    (common / 'download-receipts' / 'W2.json').write_text(json.dumps(
        {'status': 'source_retrieved', 'reference': {'id': 'W2', 'local_source': 'corpus/PMC22.txt'}}))
    (common / 'download-receipts' / 'W3.json').write_text(json.dumps({'status': 'download_failed', 'work_id': 'W3'}))
    (tmp_path / 'paper-selection.json').write_text(json.dumps({'selection': {}, 'reviewed_papers': [
        {'work_id': 'W1'}, {'work_id': 'W2'}, {'work_id': 'W3'}, {'work_id': None}]}))
    assert extraction.papers_read(tmp_path) == ['10.1/a', 'pmc11', 'pmc22', 'w1', 'w2']
    (tmp_path / 'paper-selection.json').unlink()
    with pytest.raises(ValueError, match='papers it read are unknown'):
        extraction.papers_read(tmp_path)


def pairing(reference_id, result_id, intervention, comparator, reason='Same outcome and groups.'):
    return {'reference_id': reference_id, 'study_result_id': result_id, 'intervention_group_id': intervention,
            'comparator_group_id': comparator, 'reason': reason}


def test_a_differently_worded_outcome_is_scored_through_the_pairing_the_model_gave(frozen):
    folder, roots = frozen
    worded = [*RESULTS, result('SR9', 'pmc2', 'Disease relapse at 1 year', [('Treatment A', '4', '20'), ('Control', '3', '20')])]
    scored = extraction.score(folder, roots, worded, judged=[pairing(6, 'SR9', 'G1', 'G2'),
                                                             pairing(7, None, None, None, 'No result names Drug B.')])
    assert scored['results']['matched_by'] == {'name': 2, 'judge': 1}
    assert (scored['results']['matched']['found'], scored['results']['matched']['total']) == (3, 4)
    assert scored['fields']['events']['agree'] == 2
    assert scored['results']['unmatched'] == [{'reference_id': 7, 'paper': 'pmc2', 'outcome': 'Fatigue', 'intervention': 'Drug B',
                                               'comparator': 'Placebo', 'reason': 'arm', 'judged': 'No result names Drug B.',
                                               'judged_accepted': False}]
    assert [p['accepted'] for p in scored['judged']] == [True, False]


def test_a_pairing_outside_the_paper_or_its_groups_is_not_used(frozen):
    folder, roots = frozen
    for wrong in (pairing(6, 'SR1', 'G1', 'G2'), pairing(6, 'SR6', 'G1', 'G1'), pairing(6, 'SR6', 'G1', 'G9'), pairing(6, 'SR404', 'G1', 'G2')):
        scored = extraction.score(folder, roots, RESULTS, judged=[wrong])
        assert scored['results']['matched_by'] == {'name': 2, 'judge': 0}
        assert scored['results']['unmatched'][0]['judged_accepted'] is False
        assert scored['judged'][0]['accepted'] is False


def test_a_model_pairing_never_overrides_a_name_match_and_a_shared_result_is_ambiguous(frozen):
    folder, roots = frozen
    scored = extraction.score(folder, roots, RESULTS, judged=[pairing(1, 'SR3', 'G1', 'G2'), pairing(6, 'SR4', 'G1', 'G2')])
    assert scored['results']['matched_by'] == {'name': 2, 'judge': 0}
    assert {'reference_id': 6, 'paper': 'pmc2', 'outcome': 'Relapse', 'study_result_ids': ['SR4']} in scored['ambiguous']
    assert scored['judged'][0]['accepted'] is False


def test_a_frozen_sample_limits_scoring_to_the_articles_drawn(frozen, tmp_path):
    _, roots = frozen
    folder = tmp_path / 'sample'
    record = evaluation.freeze(folder, 'reported', ['Held_2021'], roots, extraction_sample={'size': 2, 'seed': 7}, now=NOW)
    drawn = sorted(random.Random(7).sample(['pmc1', 'pmc2', 'pmc3', 'pmc4', 'pmc5'], 2), key=lambda p: int(p[3:]))
    assert record['extraction_sample'] == {'size': 2, 'seed': 7, 'of': 5, 'method': evaluation.SAMPLE_METHOD, 'papers': drawn}
    kept = extraction.reference_records(evaluation.read_freeze(folder), roots)
    assert kept and {r['paper'] for r in kept} == set(drawn)
    scored = extraction.score(folder, roots, [], papers_read=drawn)
    assert (scored['papers'], scored['reference_records'], scored['not_read']) == (drawn, len(kept), 0)
    for wrong in ({'size': 5, 'seed': 7}, {'size': 0, 'seed': 7}, {'size': 2}, {'size': 2.0, 'seed': 7}, {'size': True, 'seed': 7}, [5, 7]):
        with pytest.raises(ValueError, match='sample'):
            evaluation.freeze(tmp_path / 'wrong', 'reported', ['Held_2021'], roots, extraction_sample=wrong, now=NOW)


def test_standard_deviations_are_scored_for_a_run_that_records_them(frozen):
    folder, roots = frozen
    recorded = result('SR2', 'pmc1', 'Pain score', [('Drug A', '3.45', '40'), ('Placebo', '4.10', '40')], unit='mm')
    for group, sd in zip(recorded['groups'], ('1.24', '0.8')):
        group['standard_deviation'] = sd
    scored = extraction.score(folder, roots, [recorded])
    assert (scored['fields']['standard_deviation']['agree'], scored['fields']['standard_deviation']['reference_empty']) == (1, 1)
    assert scored['fields']['standard_deviation']['examples'][0] | {'passage_ids': None} == {
        'outcome': 'reference_empty', 'reference_id': 2, 'paper': 'pmc1', 'reference_outcome': 'Pain score',
        'study_result_id': 'SR2', 'matched_by': 'name', 'arm': 'comparator', 'group_id': 'G2', 'reference': None,
        'canary': '0.8', 'passage_ids': None}
    assert 'standard_deviation' not in scored['unevaluated']
    recorded['groups'][0]['standard_deviation'] = None
    assert extraction.score(folder, roots, [recorded])['fields']['standard_deviation']['missing'] == 1
    wrong = dict(recorded, groups=[dict(recorded['groups'][0], standard_deviation='1.3'), recorded['groups'][1]])
    assert extraction.score(folder, roots, [wrong])['fields']['standard_deviation']['wrong'] == 1


def test_a_group_left_without_a_standard_deviation_is_missing_and_a_result_that_predates_them_is_not_compared(frozen):
    folder, roots = frozen
    mixed = result('SR2', 'pmc1', 'Pain score', [('Drug A', '3.45', '40'), ('Placebo', '4.10', '40')], unit='mm')
    mixed['groups'][1]['standard_deviation'] = '2.0'
    fields = extraction.score(folder, roots, [mixed])['fields']['standard_deviation']
    assert (fields['agree'], fields['missing'], fields['reference_empty']) == (0, 1, 1)
    assert fields['examples'][0]['outcome'] == 'missing' and fields['examples'][0]['reference'] == '1.2'
    older = result('SR1', 'pmc1', 'mortality', [('Drug A', '5', '50'), ('placebo', '4', '50')])
    predating = result('SR2', 'pmc1', 'Pain score', [('Drug A', '3.45', '40'), ('Placebo', '4.10', '40')], unit='mm')
    scored = extraction.score(folder, roots, [older, predating, dict(mixed, id='SR9', papers=['pmc9'])])
    assert scored['unevaluated']['standard_deviation'] == extraction.NOT_RECORDED['standard_deviation']
    assert extraction._predating('standard_deviation', 'reason', {('standard_deviation', 'SR1'), ('standard_deviation', 'SR4')}, True) == (
        '2 matched results were recorded before group standard deviations, so theirs are not compared.')
    assert extraction._predating('standard_deviation', 'reason', {('standard_deviation', 'SR1')}, False) == 'reason'


def test_a_binary_result_that_records_events_is_scored_on_them_not_on_its_proportion(frozen):
    folder, roots = frozen
    recorded = result('SR1', 'pmc1', 'Mortality', [('Drug A', '10.0', '50'), ('placebo', '8.0', '50')])
    for group, events in zip(recorded['groups'], ('5', None)):
        group['events'] = events
    fields = extraction.score(folder, roots, [recorded])['fields']
    assert (fields['events']['agree'], fields['events']['wrong'], fields['events']['reference_empty']) == (1, 0, 0)
    assert extraction.score(folder, roots, [result('SR1', 'pmc1', 'Mortality', [('Drug A', '10.0', '50'), ('placebo', '8.0', '50')])]
                            )['fields']['events']['wrong'] == 1
