import json

import pytest

from canary.contribution_envelopes import prepare, preview


def edition():
    return {'claims': [{'id': 'c1', 'uncertainty': 'low', 'evidence_ids': ['e1']}, {'id': 'c2', 'uncertainty': 'high'}],
            'evidence': [{'id': 'e1'}],
            'sources': [{'id': sid, 'locator': json.dumps({'reference_id': 'W2'})} for sid in ('s1', 's2')],
            'method_metadata': {'id_map': {'claims': {'C1': 'c1', 'C2': 'c2', 'C3': 'c3'}, 'evidence': {'E-X': 'e1'}}}}


def stored():
    return {'claims': [{'claim_id': 'C1', 'envelope': {
                'provenance': {'evidence_ids': ['E-X.1~1', 'E-X.3', 'E-X'], 'source_ids': ['W2']}}},
            {'claim_id': 'C2', 'envelope': None}, {'claim_id': 'C3', 'envelope': None}],
            'studies': [{'id': 'pmid:1', 'identifiers': {'registrations': [], 'reports': [
                {'main': True, 'pmid': 'pmid:1', 'source_ids': ['W2']}]}, 'design': {}}]}


def test_mapping_uses_the_edition_and_leaves_the_stored_ids_alone():
    original, envelopes = edition(), stored()
    mapped, _ = prepare(original, envelopes)
    expected = {'evidence_ids': ['e1'], 'source_ids': ['s1', 's2']}
    assert mapped['claims'][0]['envelope']['provenance'] == expected
    assert mapped['studies'][0]['identifiers']['reports'][0]['source_ids'] == expected['source_ids']
    assert mapped['claims'][1:] == original['claims'][1:]
    assert preview(json.dumps(original).encode(), envelopes)['claims']['C1']['id'] == 'c1'
    assert (original, envelopes) == (edition(), stored())


@pytest.mark.parametrize('missing', ['E-X.1~1', 'W2', 'C1', 'W3'])
def test_unresolved_references_stop_preparation_and_name_the_missing_id(missing):
    doc, rows = edition(), stored()
    if missing == 'E-X.1~1':
        doc['evidence'] = []
    elif missing == 'C1':
        doc['claims'] = []
    elif missing == 'W2':
        doc['sources'] = []
    else:
        rows['studies'][0]['identifiers']['reports'][0]['source_ids'] = [missing]
    with pytest.raises(ValueError, match=missing):
        prepare(doc, rows)
    assert missing in preview(json.dumps(doc).encode(), rows)['error']


def overlap(shared, size=100):
    rows = stored()
    rows['studies'].append({'id': 'pmid:2', 'identifiers': {'registrations': [], 'reports': [{'main': True, 'pmid': 'pmid:2'}]}, 'design': {}})
    outcome = {'name': 'Eradication', 'time_point': '6 weeks'}
    rows['claims'][0]['envelope'].update(design={'study_ids': ['pmid:1', 'pmid:2']}, outcome=outcome)
    rows['studies'][0]['sharing'] = [{'study_id': 'pmid:2', 'shares': 'participants', 'outcomes': [
        {'outcome': outcome, 'shared': shared, 'size': size, 'other_size': size, 'analysis_population': 'per_protocol'}]}]
    return rows


@pytest.mark.parametrize('shared,size,grade', [(10, 100, 'low'), (12, 100, 'medium'), (1, 9, 'low'),
                                                (100001, 900000, 'medium'), (0, 100, 'low')])
def test_low_requires_the_exact_worth_floor(shared, size, grade):
    doc = edition()
    mapped, reports = prepare(doc, overlap(shared, size))
    assert mapped['claims'][0]['uncertainty'] == grade
    assert reports['c1']['at_least_1_8'] == (grade == 'low')
    assert doc['claims'][0]['uncertainty'] == 'low'


@pytest.mark.parametrize('claimed', [None, {'value': {'decimal': '6'}, 'unit': 'week', 'from': 'randomization'},
                                     {'value': {'decimal': '6'}, 'unit': 'week', 'from': {'state': 'unreported', 'note': 'x'}}])
def test_the_claims_own_time_point_matches_shared_counts_at_the_same_value_and_unit(claimed):
    rows = overlap(10)
    if claimed is not None:
        rows['claims'][0]['envelope']['outcome'] = {'name': 'Eradication', 'time_point': claimed}
    mapped, _ = prepare(edition(), rows)
    assert mapped['claims'][0]['uncertainty'] == 'low'


def test_time_points_with_different_values_units_or_stated_starts_do_not_match():
    from canary.study_worth import same_time_point

    def typed(value, unit, start):
        return {'value': {'decimal': value}, 'unit': unit, 'from': start}
    unstated = {'state': 'unreported', 'note': 'x'}
    assert same_time_point(typed('6', 'week', 'randomization'), typed('6.0', 'week', unstated))
    assert same_time_point('6 weeks', typed('6', 'week', 'end_of_treatment'))
    assert same_time_point('4–6 weeks after treatment', '4–6 weeks after treatment')
    assert not same_time_point(typed('6', 'week', 'randomization'), typed('6', 'week', 'end_of_treatment'))
    assert not same_time_point(typed('6', 'week', 'randomization'), typed('12', 'week', 'randomization'))
    assert not same_time_point(typed('6', 'week', unstated), typed('6', 'month', unstated))
    assert not same_time_point('4–6 weeks after treatment', typed('6', 'week', unstated))
    assert not same_time_point(typed('6', 'week', 'randomization'), unstated)


def test_a_named_start_matches_the_same_name_or_one_ending_with_it_as_whole_words():
    from canary.study_worth import same_time_point

    def at(start):
        return {'value': {'decimal': '2'}, 'unit': 'day', 'from': start}
    assert same_time_point(at({'other': 'discharge'}), at({'other': 'emergency-department discharge'}))
    assert same_time_point(at({'other': 'Emergency-department discharge'}), at({'other': ' discharge'}))
    assert same_time_point(at({'other': 'Discharge'}), at({'other': 'discharge'}))
    assert not same_time_point(at({'other': 'hospital discharge'}), at({'other': 'emergency-department discharge'}))
    assert not same_time_point(at({'other': 'charge'}), at({'other': 'discharge'}))
    assert not same_time_point(at({'other': 'discharge'}), at({'other': 'discharge planning'}))
    assert not same_time_point(at({'other': 'randomization'}), at('randomization'))
    assert not same_time_point(at({'other': ''}), at({'other': 'discharge'}))


def test_worth_uses_the_envelopes_studies_outcome_and_population():
    rows = overlap(40)
    counts = rows['studies'][0]['sharing'][0]['outcomes']
    counts.append(dict(counts[0], shared=10, analysis_population='intention_to_treat'))
    def check(grade, number):
        item = preview(json.dumps(edition()).encode(), rows)['claims']['C1']
        assert (item['uncertainty'], item['worth']['decimal']) == (grade, number)
    check('low', '1.8182')
    envelope = rows['claims'][0]['envelope']
    envelope['outcome'] = dict(envelope['outcome'], time_point='1 year')
    check('medium', '1.0000')
    envelope['design'] = {'study_ids': ['pmid:1']}
    check('medium', '1.0000')
    envelope['design'] = {'state': 'unknown'}
    check('medium', '0.0000')
    del envelope['design']
    assert prepare(edition(), rows)[0]['claims'][0]['uncertainty'] == 'low'


def test_worth_never_promotes_a_claim_or_counts_a_link_twice():
    doc, rows = edition(), overlap(10)
    doc['claims'][0]['uncertainty'] = 'high'
    link = rows['studies'][0]['sharing'][0]
    rows['studies'][1]['sharing'] = [dict(link, study_id='pmid:1')]
    mapped, reports = prepare(doc, rows)
    assert mapped['claims'][0]['uncertainty'] == 'high'
    assert reports['c1']['decimal'] == '1.8182'


def test_a_source_without_a_paper_is_named_in_the_preview():
    doc = edition()
    doc['sources'][0]['locator'] = '{}'
    assert 's1' in preview(json.dumps(doc).encode(), stored())['error']


def test_uncited_reports_keep_the_claim_preview_but_block_preparation():
    rows = overlap(10)
    rows['studies'][0]['identifiers']['reports'].append({'main': False, 'pmid': 'pmid:3', 'source_ids': ['W3', 'W4']})
    doc = edition()
    shown = preview(json.dumps(doc).encode(), rows)
    assert 'W3' in shown['error'] and 'W4' in shown['error']
    assert shown['claims']['C1']['worth']['decimal'] == '1.8182'
    assert shown['claims']['C1']['provenance']['source_ids'] == ['s1', 's2']
    assert shown['claims']['C2']['id'] == 'c2'
    with pytest.raises(ValueError, match='W3.*W4'):
        prepare(doc, rows)


@pytest.mark.parametrize('problem', ['study', 'duplicate'])
def test_invalid_design_or_duplicate_preserves_other_grades(problem):
    rows = overlap(10)
    rows['claims'][1]['envelope'] = {'design': {'study_ids': ['pmid:1']}}
    if problem == 'study':
        rows['claims'][0]['envelope']['design']['study_ids'] = ['pmid:3']
    else:
        rows['claims'].append(rows['claims'][0])
    doc = edition()
    shown = preview(json.dumps(doc).encode(), rows)
    assert shown['error']
    assert shown['claims']['C1']['worth'] is None
    assert shown['claims']['C2']['worth']['decimal'] == '1.0000'
    with pytest.raises(ValueError):
        prepare(doc, rows)


@pytest.mark.parametrize('problem', ['duplicate', 'missing', 'target', 'population', 'size', 'identifier'])
def test_invalid_studies_do_not_hide_other_grades(problem: str) -> None:
    rows = overlap(10)
    first = rows['studies'][0]
    link = first['sharing'][0]
    rows['claims'][1]['envelope'] = {'design': {'study_ids': ['pmid:2']}}
    if problem == 'duplicate':
        rows['studies'].append(first)
    elif problem == 'missing':
        del first['identifiers']
    elif problem == 'target':
        link['study_id'] = 'pmid:3'
    elif problem == 'population':
        del link['outcomes'][0]['analysis_population']
    elif problem == 'size':
        link['outcomes'][0]['size'] = 9
    else:
        first['identifiers']['reports'][0]['pmid'] = 'pmid:3'
    with pytest.raises(ValueError):
        prepare(edition(), rows)
    result = preview(json.dumps(edition()).encode(), rows)
    assert result['error']
    assert result['claims']['C1']['worth'] is None
    assert result['claims']['C2']['worth']['exact'] == '1'


@pytest.mark.parametrize('entries', [[], [None], [{'outcome': '   '}]])
def test_a_known_overlap_without_counts_still_counts_against_worth(entries: list) -> None:
    from test_claim_envelopes import built, claim, result, study

    link = {'study_id': 'S2', 'shares': 'participants', 'status': 'confirmed', 'outcomes': entries}
    graph = {'claims': [claim(study_result_ids=['R1', 'R2'])], 'study_results': [result(), result('R2', 'S2')],
             'studies': [study(shared_with=[link]),
                         study('S2', reports=[{'kind': 'primary', 'identifiers': {'doi': '10.1000/b'}}])]}
    rows, studies = built(graph)
    doc = edition()
    doc['method_metadata']['id_map']['evidence']['E1'] = 'e1'
    doc['sources'][0]['locator'] = json.dumps({'reference_id': 'W1'})
    mapped, reports = prepare(doc, {'claims': rows, 'studies': studies})
    assert reports['c1']['decimal'] == '1.0000'
    assert mapped['claims'][0]['uncertainty'] == 'medium'
    graph['claims'] = [claim(study_result_ids=['R1'])]
    assert len(built(graph)[1]) == 2


@pytest.mark.parametrize('bad', [None, {'id': 'pmid:1', 'identifiers': None},
                                 {'id': 'pmid:1', 'identifiers': {'reports': None}}])
def test_invalid_reports_do_not_hide_an_unrelated_claim(bad: dict | None) -> None:
    rows = overlap(10)
    rows['studies'][0] = bad
    rows['claims'][1]['envelope'] = {'design': {'study_ids': ['pmid:2']}}
    result = preview(json.dumps(edition()).encode(), rows)
    assert result['error']
    assert result['claims']['C2']['worth']['exact'] == '1'


def test_integral_json_counts_obey_the_same_bounds() -> None:
    with pytest.raises(ValueError, match='shares more'):
        prepare(edition(), overlap(101.0))
    assert prepare(edition(), overlap(10.0))[1] == prepare(edition(), overlap(10))[1]


@pytest.mark.parametrize('ids', [[], ['E2.999'], ['E-X', 'E2']])
def test_provenance_must_match_the_claims_own_evidence(ids: list[str]) -> None:
    doc, rows = edition(), stored()
    doc['evidence'].append({'id': 'e2'})
    doc['method_metadata']['id_map']['evidence']['E2'] = 'e2'
    rows['claims'][0]['envelope']['provenance']['evidence_ids'] = ids
    with pytest.raises(ValueError, match='Evidence for C1'):
        prepare(doc, rows)
    assert 'e2' not in preview(json.dumps(doc).encode(), rows)['claims']['C1']['provenance']['evidence_ids']


def test_an_assessment_cannot_borrow_a_study_from_another_claim() -> None:
    rows = overlap(10)
    envelope = rows['claims'][0]['envelope']
    envelope['design']['study_ids'] = ['pmid:1']
    envelope['assessments'] = [{'study_id': 'pmid:2'}]
    with pytest.raises(ValueError, match='outside its design'):
        prepare(edition(), rows)


@pytest.mark.parametrize('name', ['Eradication rate', 'eradication RATE', '  eradication   rate  ', 'Earlier name'])
def test_shared_counts_follow_the_protocol_outcome_across_spellings(name: str) -> None:
    from test_claim_envelopes import bound, built, claim, result, study

    link = {'study_id': 'S2', 'shares': 'participants', 'outcomes': [
        {'outcome': ' eradication  RATE ', 'analysis_population': 'per_protocol', 'shared': 10, 'size': 100, 'other_size': 100}]}
    planned = {'id': 'O1', 'protocol_version': 'v1', 'name': 'Eradication rate'}
    graph = {'protocol_outcomes': [planned], 'claims': [claim(study_result_ids=['R1', 'R2'])],
             'study_results': [result(), result('R2', 'S2')],
             'studies': [study(shared_with=[link]),
                         study('S2', reports=[{'kind': 'primary', 'identifiers': {'doi': '10.1000/b'}}])]}
    doc = edition()
    doc['method_metadata']['id_map']['evidence']['E1'] = 'e1'
    doc['sources'][0]['locator'] = json.dumps({'reference_id': 'W1'})

    def grade() -> str:
        rows, studies = built(graph)
        mapped, _ = prepare(doc, {'claims': rows, 'studies': studies})
        return mapped['claims'][0]['uncertainty']

    assert grade() == 'low'
    later_plan = dict(planned, protocol_version='v2', name='ERADICATION   rate')
    graph['protocol_outcomes'].append(later_plan)
    graph['study_results'][1]['outcome']['protocol_version'] = 'v2'
    assert grade() == 'low'
    later_plan['name'] = 'Another outcome'
    assert grade() == 'medium'
    later_plan['name'] = planned['name']
    planned['time_point'] = '6 weeks'
    follow_up = graph['study_results'][1]['outcome_result']
    original = follow_up.pop('time_point')
    assert grade() == 'medium'
    for missing in (None, {}, bound(' '), {'state': 'unclear'}):
        follow_up['time_point'] = missing
        rows, studies = built(graph)
        assert studies[0]['sharing'][0]['outcomes'][0]['outcome']['time_point']['state'] == 'unknown'
        assert grade() == 'medium'
    follow_up['time_point'] = original
    assert grade() == 'low'
    later = result('R3', 'S2', time_point=bound('12 weeks'))
    later['outcome']['name'] = name
    graph['study_results'].append(later)
    assert grade() == 'medium'


def test_synthesis_and_unknown_overlap_use_the_same_protocol_outcome() -> None:
    from test_claim_envelopes import built, result, study, synthesis_graph

    link = {'study_id': 'S2', 'shares': 'participants', 'outcomes': []}
    graph = synthesis_graph(outcome=' eradication   RATE ', study_ids=['S1', 'S2'], study_result_ids=['R1', 'R2'])
    graph.update(protocol_outcomes=[{'id': 'O1', 'protocol_version': 'v1', 'name': 'Eradication rate'}],
                 study_results=[result(), result('R2', 'S2')],
                 studies=[study(shared_with=[link]),
                          study('S2', reports=[{'kind': 'primary', 'identifiers': {'doi': '10.1000/b'}}])])
    graph['study_results'][0]['outcome']['name'] = 'Eradication rate'
    graph['study_results'][1]['outcome']['name'] = 'eradication  RATE'
    rows, studies = built(graph)
    assert len(studies) == 2
    entry, = studies[0]['sharing'][0]['outcomes']
    assert entry['outcome']['name'] == rows[0]['envelope']['outcome']['name'] == 'Eradication rate'
    assert entry['shared']['state'] == 'unknown'
    link['outcomes'] = [{'outcome': 'ERADICATION RATE', 'shared': 10, 'size': 100, 'other_size': 100,
                         'analysis_population': 'per_protocol'}]
    rows, studies = built(graph)
    doc = edition()
    doc['method_metadata']['id_map']['evidence']['E1'] = 'e1'
    doc['sources'][0]['locator'] = json.dumps({'reference_id': 'W1'})
    assert prepare(doc, {'claims': rows, 'studies': studies})[1]['c1']['exact'] == '20/11'
