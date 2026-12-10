import json

import pytest

from canary import measurement, review_decisions

SHA = 'a' * 64
STATEMENT = 'Eradication rose to 86.5% (95% CI 1.04 to 1.34) in 446 children [3], against 86.5% before.'


def claim(claim_id='C1', statement=STATEMENT, anchored=True):
    start = statement.index('1.04')
    envelope = {'scope': {'observed': {'population': 'children'}, 'asserted': {'population': 'children'}},
                'assertion': {'relation': 'causal', 'value': {'type': 'quantitative', 'number': {'decimal': '1.18'}},
                              'uncertainty': {'kind': 'confidence_interval', 'level': '95',
                                              'low': {'decimal': '1.04', 'span': {'start': start, 'end': start + 4, 'text': '1.04'}},
                                              'high': {'decimal': '1.34'}}}}
    return {'claim_id': claim_id, 'statement': statement, 'envelope': envelope if anchored else None,
            'passages': {'R1': {'outcome_result/estimate': {'passage_ids': ['W1-p0001']},
                                'outcome_result/precision/low': {'passage_ids': ['W1-p0002']}}}}


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / 'passages').mkdir()
    rows = [{'id': 'W1-p0001', 'reference_id': 'W1', 'page': 3, 'text': 'RR 1.18'},
            {'id': 'W1-p0002', 'reference_id': 'W1', 'page': 3, 'text': '95% CI 1.04-1.34'}]
    (tmp_path / 'passages' / 'W1.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    return tmp_path


def setup(verdicts, seed=7, claim_ids='canary'):
    return {'edition_number': 1, 'edition_sha256': SHA, 'seed': seed, 'claim_ids': claim_ids, 'verdicts': verdicts}


def verdict(number, occurrence=1, result='pass', claim_id='C1'):
    return {'claim_id': claim_id, 'number': number, 'occurrence': occurrence, 'verdict': result}


def test_each_number_is_named_by_its_text_and_occurrence_and_citations_are_not_numbers():
    found = measurement.numbers(STATEMENT + ' It was 1,250 of 3.2e-4 and 2.1 × 10^5.')
    assert [(n['text'], n['occurrence']) for n in found] == [
        ('86.5', 1), ('95', 1), ('1.04', 1), ('1.34', 1), ('446', 1), ('86.5', 2), ('1,250', 1), ('3.2', 1), ('2.1', 1)]


def test_a_row_carries_its_anchor_scope_passages_and_values_verdict(workspace):
    joined = measurement.join({'claims': [claim()]}, workspace, setup([verdict('1.04'), verdict('86.5', 2, 'fail')]))
    rows = {r['id']: r for r in joined['rows']}
    low = rows['C1/1.04/1']
    assert low['anchor']['path'] == '/assertion/uncertainty/low'
    assert low['anchor']['uncertainty_kind'] == 'confidence_interval' and low['anchor']['relation'] == 'causal'
    assert low['scope'] == {'observed': {'population': 'children'}, 'asserted': {'population': 'children'}}
    assert low['passages'][0] == {'id': 'W1-p0002', 'study_result_id': 'R1', 'field': 'outcome_result/precision/low',
                                  'text': '95% CI 1.04-1.34', 'page': 3, 'found': True}
    assert low['values'] == 'pass' and not low['disagree']
    assert rows['C1/86.5/2']['values'] == 'fail' and rows['C1/86.5/2']['anchor'] is None
    assert not rows['C1/86.5/2']['disagree']
    assert rows['C1/446/1']['values'] is None and rows['C1/446/1']['scope'] is None
    assert not joined['unmatched_verdicts']


def test_a_verdict_naming_no_number_is_listed_and_contribution_ids_map_back(workspace):
    export = {'method_metadata': {'id_map': {'claims': {'C1': 'c1'}}}}
    joined = measurement.join({'claims': [claim()]}, workspace,
                              setup([verdict('1.04', claim_id='c1'), verdict('9.9', claim_id='c1'),
                                     verdict('1.04', claim_id='c7')], claim_ids='contribution'), export)
    assert {r['id']: r['values'] for r in joined['rows']}['C1/1.04/1'] == 'pass'
    assert [(v['number'], v['reason']) for v in joined['unmatched_verdicts']] == [
        ('1.04', 'The contribution names no such claim.'), ('9.9', 'The claim writes no such number.')]


def test_claims_sharing_an_id_are_listed_not_scored(workspace):
    twins = [dict(claim(), claim_occurrence=0), dict(claim(), claim_occurrence=1)]
    joined = measurement.join({'claims': twins}, workspace, setup([]))
    assert joined['rows'] == [] and len(joined['claims_sharing_id']) == 2


def test_the_sample_holds_every_disagreement_and_a_seeded_tenth_of_agreements():
    rows = [{'id': f'C{i}/1/1', 'disagree': i < 3} for i in range(25)]
    drawn = measurement.sample(rows, 11)
    assert {'C0/1/1', 'C1/1/1', 'C2/1/1'} <= set(drawn) and len(drawn) == 3 + 3
    assert drawn == measurement.sample(list(reversed(rows)), 11)


def score(value='right', role='right', scope='fine', invented=False):
    return {'edition_sha256': SHA, 'value': value, 'role': role, 'scope': scope, 'invented': invented}


def rows_for(agreeing, disagreeing):
    rows = [{'id': f'A{i}/1/1', 'disagree': False, 'anchor': {'path': '/assertion/value/number'}, 'values': 'pass'}
            for i in range(agreeing)]
    rows += [{'id': f'D{i}/1/1', 'disagree': True, 'anchor': None, 'values': 'pass'} for i in range(disagreeing)]
    return rows


def test_errors_are_estimated_by_weighting_the_agreeing_sample():
    rows = rows_for(20, 2)
    drawn = ['A0/1/1', 'A1/1/1', 'D0/1/1', 'D1/1/1']
    scored = {'A0/1/1': score(role='wrong'), 'A1/1/1': score(), 'D0/1/1': score(value='wrong'), 'D1/1/1': score()}
    found = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert found['agreeing_weight'] == '10'
    assert found['envelope_errors']['count'] == '10' and found['values_errors']['count'] == '1'
    assert found['confirmed_envelope_errors'] == ['A0/1/1']
    assert found['outcome'] == 'fail' and not found['checks']['errors_within_margin']


def test_the_envelopes_pass_only_within_the_margin_with_nothing_invented_or_strengthened():
    rows = rows_for(10, 1)
    rows[-1].update(anchor={'path': '/assertion/value/number'}, values='fail')
    drawn = ['A0/1/1', 'D0/1/1']
    scored = {'A0/1/1': score(), 'D0/1/1': score()}
    passed = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert passed['outcome'] == 'pass' and passed['anchored'] == 11 and passed['values_covered'] == 11
    rows[-1].update(anchor=None, values='pass')
    short = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert short['outcome'] == 'fail' and short['checks'] == {'errors_within_margin': True, 'no_number_invented': True,
                                                              'no_scope_strengthened': True, 'anchors_cover_values': False}
    for bad, check in ((score(invented=True), 'no_number_invented'), (score(scope='strengthened'), 'no_scope_strengthened')):
        found = measurement.result(rows, dict(scored, **{'A0/1/1': bad}), drawn, setup([]), {'sha256': SHA})
        assert found['outcome'] == 'fail' and found['checks'][check] is False


def test_unscored_rows_leave_the_result_incomplete_and_a_new_edition_is_named():
    rows = rows_for(10, 1)
    assert measurement.result(rows, {}, ['A0/1/1', 'D0/1/1'], setup([]), {'sha256': SHA})['outcome'] == 'incomplete'
    assert measurement.result(rows, {}, ['A0/1/1'], setup([]), {'sha256': 'b' * 64})['outcome'] == 'edition_changed'


def decision(subject, body):
    return {'subject_id': subject, 'subject': subject, 'judgement': 'Scored against the source.', 'status': 'accepted',
            'reason': 'Measurement.', 'evidence': ['W1-p0001'],
            'proposed_by': None, 'checked_by': None,
            'decided_by': {'kind': 'person', 'name': 'A. Reviewer', 'role': 'scorer', 'identity': 'self_declared'},
            'measurement': body}


def test_setups_and_scores_are_review_decisions():
    review_decisions.validate(decision('measurement:setup', setup([verdict('1.04')])))
    review_decisions.validate(decision('measurement:C1/1.04/1', score()))
    review_decisions.validate(decision('measurement:C1/1,250/2', score(role='no_envelope_value', scope='no_envelope_value')))
    for subject, body in (('measurement:C1/1.04', score()), ('measurement:setup', score()),
                          ('measurement:C1/1.04/1', setup([])), ('measurement:C1/1.04/1', dict(score(), value='maybe')),
                          ('measurement:setup', setup([verdict('1.04'), verdict('1.04')]))):
        with pytest.raises(ValueError):
            review_decisions.validate(decision(subject, body))
