import json
from datetime import datetime, timezone
import zipfile

import pytest

from canary import evaluation, evaluation_screening as screening
from canary.research_bundle import file_hash

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
INCLUDED = [f'w{n}' for n in range(1, 13)]
EXCLUDED = ['w20', 'w21', 'w22']


def pinned(root, name):
    path = root / name
    return {'path': name, 'sha256': file_hash(path), 'bytes': path.stat().st_size}


@pytest.fixture
def frozen(tmp_path, monkeypatch, request):
    undated = getattr(request, 'param', ())
    synergy, yun = tmp_path / 'refs' / 'synergy', tmp_path / 'refs' / 'yun'
    folder = synergy / 'Held_2021'
    folder.mkdir(parents=True)
    abstract = {'w1': '1', 'w2': '1', 'w20': '1', 'w21': '0', 'w22': ''}
    lines = ['openalex_id,doi,pmid,lens_id,label_included,label_abstract_included']
    lines += [f'https://openalex.org/{w},https://doi.org/10.1/{w},,,1,{abstract.get(w, "1")}' for w in INCLUDED]
    lines += [f'https://openalex.org/{w},,,,0,{abstract[w]}' for w in EXCLUDED]
    (folder / 'labels.csv').write_text('\n'.join(lines) + '\n')
    works = [{'id': f'https://openalex.org/{w.upper()}', 'title': f'Study {w}',
              'publication_date': None if w in undated else '2022-05-01' if w == 'w12' else '2021-01-01'} for w in INCLUDED + EXCLUDED]
    with zipfile.ZipFile(folder / 'works_1.zip', 'w') as archive:
        archive.writestr('works_0_20.json', json.dumps(works))
    (yun / 'evaluation/data').mkdir(parents=True)
    (yun / 'evaluation/data/annotated_rct_dataset.json').write_text('[]')
    manifests = {'synergy-plus': {'id': 'synergy-plus', 'version': '3.0', 'reviews': [
                     {'key': 'Held_2021', 'role': 'held_out', 'title': 'Held', 'review_doi': '10.9/held',
                      'files': [pinned(synergy, 'Held_2021/labels.csv'), pinned(synergy, 'Held_2021/works_1.zip')]}]},
                 'yun-2024-rct-extraction': {'id': 'yun-2024-rct-extraction', 'version': '1bc768d',
                                             'files': [pinned(yun, 'evaluation/data/annotated_rct_dataset.json')]}}
    monkeypatch.setattr(evaluation, 'references', lambda: manifests)
    roots = {'synergy-plus': synergy, 'yun-2024-rct-extraction': yun}
    return roots


def saved(retrieved, decisions, selected=(), unavailable=()):
    return {'retrieved': [{'id': w.upper(), 'doi': None} for w in retrieved],
            'decisions': [{'work_id': w.upper(), 'decision': d, 'reason': f'{d} {w}', 'decided_by': None} for w, d in decisions.items()],
            'selected_for_review': [w.upper() for w in selected], 'unavailable': [w.upper() for w in unavailable]}


def freeze(tmp_path, roots, date=None):
    dates = {'Held_2021': {'date': date, 'source': 'Review methods'}} if date else None
    evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], roots, search_end_dates=dates, now=NOW)
    return tmp_path / 'eval'


def ids(cases):
    return [c['id'] for c in cases]


def test_retrieval_and_screening_have_separate_denominators(tmp_path, frozen):
    folder = freeze(tmp_path, frozen, '2022-12-31')
    found = INCLUDED[:10]
    decisions = {w: 'include' for w in found[:8]} | {'w9': 'exclude', 'w10': 'defer', 'w20': 'exclude', 'w21': 'include', 'w22': 'exclude'}
    result = screening.score(folder, frozen, 'Held_2021', saved([*found, 'w20', 'w21', 'w22', 'w99'], decisions, unavailable=['w3']))
    assert result['retrieval']['rate'] == {'found': 10, 'total': 12, 'rate': 0.8333, 'lower': 0.552, 'upper': 0.953}
    assert ids(result['retrieval']['missed']) == ['w11', 'w12'] and len(result['retrieval']['found']) == 10
    assert result['retrieval']['date_unknown'] == [] and result['retrieval']['after_search_end'] == []
    assert [c['id'] for c in result['retrieval']['found'] if c['unavailable']] == ['w3']
    assert result['retrieval']['denominator'] == '12 studies the reference review included, published on or before 2022-12-31'
    final = result['screening']
    assert (final['rate']['found'], final['rate']['total']) == (8, 10)
    assert final['denominator'] == '10 studies the reference review included that this run retrieved'
    assert ids(final['excluded']) == ['w9'] and final['excluded'][0]['reason'] == 'exclude w9'
    assert ids(final['unscreened']) == ['w10'] and final['unscreened'][0]['decision'] == 'defer'
    assert result['outside_reference'] == {'retrieved': 1, 'retained': []}
    assert result['freeze_id'] == evaluation.read_freeze(folder)['id'] and result['mode'] == 'coverage-guided'


@pytest.mark.parametrize('frozen', [('w3', 'w11')], indirect=True)
def test_included_studies_without_a_publication_date_are_listed_outside_the_retrieval_denominator(tmp_path, frozen):
    folder = freeze(tmp_path, frozen, '2022-12-31')
    result = screening.score(folder, frozen, 'Held_2021', saved(INCLUDED[:10], {}))
    assert result['retrieval']['rate']['found'] == 9 and result['retrieval']['rate']['total'] == 10
    assert ids(result['retrieval']['missed']) == ['w12']
    assert result['retrieval']['date_unknown'] == [{'id': 'w3', 'doi': '10.1/w3', 'title': 'Study w3', 'retrieved': True},
                                                   {'id': 'w11', 'doi': '10.1/w11', 'title': 'Study w11', 'retrieved': False}]
    assert result['retrieval']['denominator'] == '10 studies the reference review included, published on or before 2022-12-31'


def test_a_month_search_end_keeps_studies_published_in_that_month_and_dates_come_from_the_manifest(tmp_path, frozen, monkeypatch):
    manifest = evaluation.references()['synergy-plus']
    manifest['reviews'][0].update(search_end_date='2021-01', search_end_source='Methods, p. 2', search_end_note='Month only.')
    evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], frozen, now=NOW)
    result = screening.score(tmp_path / 'eval', frozen, 'Held_2021', saved(INCLUDED, {}))
    assert (result['retrieval']['search_end_date'], result['retrieval']['search_end_note']) == ('2021-01', 'Month only.')
    assert result['retrieval']['rate']['total'] == 11 and ids(result['retrieval']['after_search_end']) == ['w12']


def test_ten_retrieved_eligible_records_with_one_excluded_and_one_unscreened_score_eight_of_ten(tmp_path, frozen):
    folder = freeze(tmp_path, frozen)
    decisions = {w: 'include' for w in INCLUDED[:8]} | {'w9': 'exclude'}
    result = screening.score(folder, frozen, 'Held_2021', saved(INCLUDED[:10], decisions))
    assert (result['screening']['rate']['found'], result['screening']['rate']['total']) == (8, 10)
    assert ids(result['screening']['excluded']) == ['w9'] and ids(result['screening']['unscreened']) == ['w10']
    assert result['screening']['unscreened'][0]['decision'] is None
    assert result['retrieval'] == {'status': 'pending', 'rate': None,
                                   'reason': 'The reference review has no documented search end date in this freeze.'}


def test_a_record_kept_for_full_text_and_excluded_after_reading_is_retained_at_screening(tmp_path, frozen):
    folder = freeze(tmp_path, frozen, '2021-12-31')
    decisions = {'w1': 'exclude', 'w2': 'include', 'w20': 'include', 'w21': 'exclude', 'w22': 'include'}
    result = screening.score(folder, frozen, 'Held_2021', saved(['w1', 'w2', 'w20', 'w21', 'w22', 'w50'], decisions | {'w50': 'include'},
                                                                 selected=['w1', 'w50']), mode='screen-all')
    assert ids(result['screening']['retained']) == ['w1', 'w2'] and result['screening']['retained'][0]['selected_for_review']
    assert ids(result['retrieval']['after_search_end']) == ['w12'] and result['retrieval']['rate']['total'] == 11
    stage = result['abstract_screening']
    assert (stage['agree_include'], stage['agree_exclude'], stage['canary_exclude_reference_include']) == (['w1', 'w2', 'w20'], ['w21'], [])
    assert (stage['compared'], stage['unlabelled'], stage['agreement']['rate']) == (4, 1, 1.0)
    assert result['outside_reference'] == {'retrieved': 1, 'retained': ['w50']}


def test_a_record_selected_for_full_text_passed_title_and_abstract_whatever_it_later_recorded(tmp_path, frozen):
    folder = freeze(tmp_path, frozen)
    decisions = {'w1': 'defer', 'w2': 'exclude', 'w3': 'exclude', 'w21': 'defer'}
    stage = screening.score(folder, frozen, 'Held_2021', saved(['w1', 'w2', 'w3', 'w21'], decisions, selected=['w1', 'w3', 'w21'],
                                                               unavailable=['w1']))['abstract_screening']
    assert (stage['agree_include'], stage['canary_exclude_reference_include'], stage['canary_include_reference_exclude']) == (
        ['w1', 'w3'], ['w2'], ['w21'])
    assert (stage['compared'], stage['unscreened']) == (4, 0)


def test_a_record_canary_tried_and_failed_to_obtain_was_selected_for_full_text_whatever_it_later_recorded(tmp_path, frozen):
    folder = freeze(tmp_path, frozen, '2022-12-31')
    decisions = {'w1': 'defer', 'w2': 'defer', 'w3': 'exclude', 'w50': 'defer'}
    result = screening.score(folder, frozen, 'Held_2021', saved(['w1', 'w2', 'w3', 'w50'], decisions, unavailable=['w1', 'w3', 'w50']),
                             mode='screen-all')
    assert ids(result['screening']['retained']) == ['w1', 'w3'] and ids(result['screening']['unscreened']) == ['w2']
    assert result['screening']['retained'][0]['selected_for_review'] and result['screening']['retained'][0]['unavailable']
    assert result['abstract_screening']['agree_include'] == ['w1', 'w3']
    assert result['outside_reference'] == {'retrieved': 1, 'retained': ['w50']}


def test_modes_are_compared_on_the_included_studies_both_runs_retrieved(tmp_path, frozen):
    folder = freeze(tmp_path, frozen)
    record = evaluation.read_freeze(folder)
    guided = screening.score(folder, frozen, 'Held_2021', saved([*INCLUDED[:4], 'w20'], {'w1': 'include', 'w2': 'include'}))
    pending = screening.compare(record, [guided])
    assert (pending['status'], pending['reason']) == ('pending', 'Screen-all selection has not been scored on this review.')
    everything = screening.score(folder, frozen, 'Held_2021', saved([*INCLUDED[1:6], 'w21'], {w: 'include' for w in INCLUDED[1:6]}),
                                 mode='screen-all')
    compared = screening.compare(record, [guided, everything])
    assert compared['status'] == 'scored'
    assert compared['records'] == {'retrieved_by_both': 3, 'retrieved_only_by_coverage-guided': 2, 'retrieved_only_by_screen-all': 3}
    assert compared['denominator'] == '3 studies the reference review included that both runs retrieved'
    assert (compared['modes']['coverage-guided']['found'], compared['modes']['screen-all']['found']) == (1, 3)
    assert (compared['only_coverage_guided'], compared['only_screen_all']) == ([], ['w3', 'w4'])
    assert compared['retrieved_by_one'] == {'coverage-guided': ['w1'], 'screen-all': ['w5', 'w6']}
    assert compared['conclusion']['status'] == 'pending'


def test_modes_scored_against_different_reviews_are_refused(tmp_path, frozen):
    folder = freeze(tmp_path, frozen)
    record = evaluation.read_freeze(folder)
    guided = screening.score(folder, frozen, 'Held_2021', saved(INCLUDED[:2], {}))
    other = dict(screening.score(folder, frozen, 'Held_2021', saved(INCLUDED[:2], {}), mode='screen-all'), review='Other_2020')
    with pytest.raises(ValueError, match='same frozen review'):
        screening.compare(record, [guided, other])


def test_scores_refuse_unknown_reviews_modes_and_changed_references(tmp_path, frozen):
    folder = freeze(tmp_path, frozen)
    with pytest.raises(ValueError, match='not in this frozen evaluation'):
        screening.score(folder, frozen, 'Other_2020', saved([], {}))
    with pytest.raises(ValueError, match='Mode must be'):
        screening.score(folder, frozen, 'Held_2021', saved([], {}), mode='citation-graph')
    (frozen['synergy-plus'] / 'Held_2021' / 'labels.csv').write_text('changed')
    with pytest.raises(ValueError, match='no longer matches'):
        screening.score(folder, frozen, 'Held_2021', saved([], {}))


def test_the_saved_run_record_is_read_from_the_bundle(tmp_path):
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    (bundle / 'candidates.jsonl').write_text('{"id": "W1", "doi": "https://doi.org/10.1/w1", "title": "x"}\n\n{"id": "W2", "doi": null}\n')
    (bundle / 'paper-selection.json').write_text(json.dumps({'selection': {
        'decisions': [{'work_id': 'W1', 'decision': 'include', 'reason': 'fits', 'decided_by': 'software_only', 'extra': 1}],
        'selected_for_review_ids': ['W1']}, 'reviewed_papers': []}))
    (bundle / 'access.json').write_text(json.dumps({'excluded': [{'work_id': 'W1', 'status': 'not_found'}]}))
    assert screening.run_record(bundle) == {
        'retrieved': [{'id': 'W1', 'doi': 'https://doi.org/10.1/w1'}, {'id': 'W2', 'doi': None}],
        'decisions': [{'work_id': 'W1', 'decision': 'include', 'reason': 'fits', 'decided_by': 'software_only'}],
        'selected_for_review': ['W1'], 'unavailable': ['W1'], 'syntheses': None}
    (bundle / 'answer.json').write_text(json.dumps({
        'references': [{'id': 'W1', 'paper': {'url': 'https://openalex.org/W1', 'doi': 'https://doi.org/10.1/W1'}}, {'id': 'W2', 'paper': {}}],
        'study_results': [{'id': 'R1', 'reference_ids': ['W1']}, {'id': 'R2', 'reference_ids': ['W2', 'W404']}],
        'syntheses': [{'id': 'SY1', 'outcome': 'Recall ', 'comparison': 'Training vs none', 'method': {'kind': 'statistical'},
                       'effect_measure': 'SMD', 'study_result_ids': ['R1', 'R2'],
                       'statistics': {'direction': 'Favours training', 'analyses': [
                           {'primary': False, 'estimate': 9, 'lower': 8, 'upper': 10},
                           {'primary': True, 'estimate': 0.4, 'lower': 0.1, 'upper': 0.7}]}},
                      {'id': 'SY2', 'method': 'narrative', 'explanation': {'direction': 'Mixed'}, 'statistics': {'analyses': [
                          {'primary': True, 'estimate': float('inf'), 'lower': 0, 'upper': 1}]}}, 'not a synthesis']}))
    assert screening.run_record(bundle)['syntheses'] == [
        {'id': 'SY1', 'outcome': 'Recall', 'comparison': 'Training vs none', 'method': 'statistical', 'effect_measure': 'SMD',
         'estimate': {'estimate': 0.4, 'lower': 0.1, 'upper': 0.7}, 'scale': 'analysis', 'direction': 'Favours training', 'works': ['10.1/w1', 'w1', 'w2', 'w404']},
        {'id': 'SY2', 'outcome': None, 'comparison': None, 'method': None, 'effect_measure': None, 'estimate': None,
         'scale': None, 'direction': 'Mixed', 'works': []}]
    assert screening.wilson(0, 0) is None and screening.wilson(10, 10)['upper'] == 1.0


def synthesis(identifier, outcome='Recall', comparison='Training vs none', estimate=None, direction=None, studies=()):
    return {'id': identifier, 'outcome': outcome, 'comparison': comparison, 'method': 'statistical' if estimate else 'narrative',
            'effect_measure': None, 'direction': direction, 'reference_ids': list(studies),
            'estimate': dict(zip(('estimate', 'lower', 'upper'), estimate)) if estimate else None}


def modes(guided_kept, everything_kept, guided_syntheses, everything_syntheses, only_screen_all_retrieved=()):
    def stage(kept, other, retrieved=()):
        return {'retained': [{'id': i} for i in kept], 'excluded': [],
                'unscreened': [{'id': i} for i in [*other, *retrieved] if i not in kept]}
    return {'coverage-guided': {'screening': stage(guided_kept, everything_kept), 'syntheses': guided_syntheses},
            'screen-all': {'screening': stage([*everything_kept, *only_screen_all_retrieved], guided_kept), 'syntheses': everything_syntheses}}


RULE = {'conclusion_rule': 'frozen rule'}


def test_screen_all_makes_no_real_difference_without_a_study_only_it_kept_or_a_synthesis_using_one():
    nothing = screening.conclusion(RULE, modes(['w1'], ['w1'], [], []))
    assert (nothing['material'], nothing['verdict'], nothing['rule']) == (
        False, 'No real difference: screen-all kept no included study that coverage-guided missed.', 'frozen rule')
    unused = screening.conclusion(RULE, modes(['w1'], ['w1', 'w2'], [], [synthesis('S1', estimate=(0.2, 0.1, 0.3), studies=['w1'])]))
    assert (unused['material'], unused['added'], unused['syntheses']) == (False, ['w2'], [])
    assert unused['verdict'] == 'No real difference: no screen-all synthesis uses a study only screen-all kept.'


@pytest.mark.parametrize('guided, everything, direction, significance, material', [
    ((0.3, 0.1, 0.5), (0.4, 0.2, 0.6), False, False, False),
    ((0.3, 0.1, 0.5), (-0.2, -0.4, -0.1), True, False, True),
    ((0.3, -0.1, 0.7), (0.3, 0.1, 0.5), False, True, True)])
def test_estimates_on_the_analysis_scale_decide_direction_and_significance(guided, everything, direction, significance, material):
    found = screening.conclusion(RULE, modes(['w1'], ['w1', 'w2'], [synthesis('G1', estimate=guided, studies=['w1'])],
                                             [synthesis('S1', outcome=' recall', estimate=everything, studies=['w1', 'w2'])]))
    entry = found['syntheses'][0]
    assert (entry['counterpart_id'], entry['paired_by'], entry['compared_by']) == ('G1', 'name', 'estimates')
    assert (entry['direction_changed'], entry['significance_changed'], found['material']) == (direction, significance, material)
    assert entry['studies_only_screen_all_kept'] == ['w2']
    assert found['verdict'].startswith('Real difference' if material else 'No real difference')


def test_a_model_pairing_in_reversed_order_flips_the_coverage_guided_estimate():
    guided = [synthesis('G1', outcome='Memory', comparison='None vs training', estimate=(-0.3, -0.5, -0.1))]
    everything = [synthesis('S1', estimate=(0.4, 0.2, 0.6), studies=['w2'])]
    pairing = {'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'reversed', 'direction': 'same', 'reason': 'Same, reversed.'}
    entry = screening.conclusion(RULE, modes([], ['w2'], guided, everything), [pairing])['syntheses'][0]
    assert (entry['paired_by'], entry['reason'], entry['direction_changed'], entry['changed']) == ('model', 'Same, reversed.', False, False)
    unclear = screening.conclusion(RULE, modes([], ['w2'], guided, everything), [dict(pairing, orientation='unclear')])
    assert (unclear['syntheses'][0]['direction_changed'], unclear['material']) == (None, None)


def test_stated_directions_are_compared_when_either_synthesis_has_no_estimate_and_a_missing_counterpart_is_undetermined():
    guided = [synthesis('G1', outcome='Reading', comparison='Phonics vs usual', direction='Favours phonics')]
    everything = [synthesis('S1', outcome='Reading fluency', comparison='Phonics', direction='No benefit', studies=['w2']),
                  synthesis('S2', outcome='Spelling', direction='Favours phonics', studies=['w2'])]
    pairings = [{'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'same', 'direction': 'opposite', 'reason': 'Opposite.'},
                {'synthesis_id': 'S2', 'coverage_synthesis_id': None, 'orientation': 'unclear', 'direction': 'unclear', 'reason': 'None.'}]
    found = screening.conclusion(RULE, modes([], ['w2'], guided, everything), pairings)
    first, second = found['syntheses']
    assert (first['compared_by'], first['direction_changed'], first['significance_changed'], first['changed']) == (
        'stated directions', True, None, True)
    assert (second['counterpart_id'], second['changed'], second['note']) == (
        None, None, 'The coverage-guided run recorded no synthesis of this comparison.')
    assert found['material'] is True
    found = screening.conclusion(RULE, modes([], ['w2'], guided, everything[1:]), pairings)
    assert (found['material'], found['verdict']) == (
        None, 'Undetermined: 1 of 1 syntheses using a study only screen-all kept could not be compared.')


def test_the_conclusion_waits_for_runs_that_kept_syntheses():
    found = screening.conclusion(RULE, modes([], ['w2'], None, []))
    assert (found['status'], found['reason']) == ('pending', 'The coverage-guided run kept no syntheses.')


def test_a_scored_run_links_each_synthesis_to_the_reference_studies_it_uses(tmp_path, frozen):
    folder = freeze(tmp_path, frozen)
    run = dict(saved(['w1', 'w2', 'w20'], {'w1': 'include'}),
               syntheses=[{**synthesis('S1'), 'works': ['w1', '10.1/w2', 'w404']}])
    scored = screening.score(folder, frozen, 'Held_2021', run)
    assert scored['syntheses'][0]['reference_ids'] == ['w1', 'w2'] and 'works' not in scored['syntheses'][0]
    unmarked = dict(run, syntheses=[{**synthesis('S1', estimate=(0.8, 0.7, 0.9)), 'works': ['w1']},
                                    {**synthesis('S2', estimate=(-0.2, -0.4, -0.1)), 'scale': 'analysis', 'works': ['w1']}])
    assert [s['estimate'] for s in screening.score(folder, frozen, 'Held_2021', unmarked)['syntheses']] == [
        None, {'estimate': -0.2, 'lower': -0.4, 'upper': -0.1}]


def test_name_matched_syntheses_without_estimates_take_the_model_judgement_of_their_stated_directions():
    guided = [synthesis('G1', direction='Favours training'), synthesis('G2', outcome='Other', direction='Favours training')]
    everything = [synthesis('S1', direction='No benefit', studies=['w2'])]
    assert screening.needs_model(everything[0], guided)
    assert not screening.needs_model(synthesis('S9', estimate=(1, 0.5, 1.5)), [synthesis('G9', estimate=(1, 0.5, 1.5))])
    opposite = {'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'reversed', 'direction': 'opposite', 'reason': 'Opposite.'}
    found = screening.conclusion(RULE, modes([], ['w2'], guided, everything), [opposite])
    entry = found['syntheses'][0]
    assert (entry['paired_by'], entry['compared_by'], entry['direction_changed'], entry['reason'], found['material']) == (
        'name', 'stated directions', True, 'Opposite.', True)
    same = screening.conclusion(RULE, modes([], ['w2'], guided, everything), [dict(opposite, direction='same')])
    assert (same['material'], same['verdict']) == (False, 'No real difference: every synthesis using a study only screen-all kept '
                                                          'agrees with coverage-guided in direction, and in significance where both '
                                                          'syntheses record an estimate.')
    elsewhere = screening.conclusion(RULE, modes([], ['w2'], guided, everything), [dict(opposite, coverage_synthesis_id='G2')])
    assert (elsewhere['syntheses'][0]['counterpart_id'], elsewhere['syntheses'][0]['direction_changed'], elsewhere['material']) == ('G1', None, None)
    assert screening.conclusion(RULE, modes([], ['w2'], guided, everything))['material'] is None


def test_an_estimate_counts_only_on_the_analysis_scale_its_effect_measure_implies():
    inputs = [{'study_result_id': 'R1', 'estimate': -0.2, 'standard_error': 0.1}, {'study_result_id': 'R2', 'estimate': -0.4, 'standard_error': 0.1}]
    pooled = {'model': 'inverse_variance_fixed', 'primary': True, 'estimate': -0.3, 'lower': -0.4386, 'upper': -0.1614, 'q': 2.0, 'i2': 50.0}
    natural = dict(pooled, estimate=0.8, lower=0.7, upper=0.9)

    def graph(measure, analysis):
        return {'study_results': [{'id': 'R1'}, {'id': 'R2'}], 'syntheses': [
            {'id': 'S1', 'outcome': 'Relapse', 'comparison': 'Drug vs placebo', 'effect_measure': measure, 'study_result_ids': ['R1', 'R2'],
             'statistics': {'inputs': inputs, 'analyses': [analysis], 'direction': 'Favours drug'}}]}
    found = {(measure, analysis['estimate']): screening.syntheses(graph(measure, analysis))[0]['estimate']
             for measure, analysis in (('Risk ratio', pooled), ('Risk ratio', natural), ('log odds ratio', pooled),
                                       ('Mean difference', natural), ('Events per patient', pooled), (None, pooled))}
    assert found == {('Risk ratio', -0.3): {'estimate': -0.3, 'lower': -0.4386, 'upper': -0.1614}, ('Risk ratio', 0.8): None,
                     ('log odds ratio', -0.3): {'estimate': -0.3, 'lower': -0.4386, 'upper': -0.1614},
                     ('Mean difference', 0.8): {'estimate': 0.8, 'lower': 0.7, 'upper': 0.9},
                     ('Events per patient', -0.3): None, (None, -0.3): None}
    assert [screening.measure_family(m) for m in ('Hazard ratio', 'relative risk', 'SMD', 'risk difference', 'median', '')] == [
        'ratio', 'ratio', 'difference', 'difference', None, None]


def test_a_study_only_screen_all_retrieved_cannot_decide_the_conclusion():
    everything = [synthesis('S1', estimate=(-0.4, -0.6, -0.2), studies=['w3'])]
    found = screening.conclusion(RULE, modes(['w1'], ['w1'], [synthesis('G1', estimate=(0.4, 0.2, 0.6), studies=['w1'])], everything,
                                             only_screen_all_retrieved=['w3']))
    assert (found['material'], found['added']) == (False, [])
