import json

import pytest

from canary.contribution_envelopes import prepare, preview


def edition():
    return {'claims': [{'id': 'c1', 'uncertainty': 'low'}, {'id': 'c2', 'uncertainty': 'high'}],
            'evidence': [{'id': 'e1'}],
            'sources': [{'id': sid, 'locator': json.dumps({'reference_id': 'W2'})} for sid in ('s1', 's2')],
            'method_metadata': {'id_map': {'claims': {'C1': 'c1', 'C2': 'c2', 'C3': 'c3'}, 'evidence': {'E-X': 'e1'}}}}


def stored():
    return {'claims': [{'claim_id': 'C1', 'envelope': {
                'provenance': {'evidence_ids': ['E-X.1~1', 'E-X.3', 'E-X'], 'source_ids': ['W2']}}},
            {'claim_id': 'C2', 'envelope': None}, {'claim_id': 'C3', 'envelope': None}],
            'studies': [{'id': 'pmid:1', 'identifiers': {'reports': [{'source_ids': ['W2']}]}}]}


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
    rows['studies'].append({'id': 'pmid:2', 'identifiers': {'reports': []}})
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
    rows['studies'][0]['identifiers']['reports'].append({'source_ids': ['W3', 'W4']})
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
