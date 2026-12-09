import pytest

from canary import review_decisions, study_table, value_corrections

PERSON = {'kind': 'person', 'name': 'Reviewer', 'role': 'review author', 'identity': 'self_declared'}


def field(text, *passages):
    return {'text': text, 'passage_ids': list(passages or ['R1-p1'])}


def payload():
    result = {'id': 'SR1', 'study_id': 'S1', 'reference_ids': ['R1'], 'outcome': None, 'fields': {},
              'outcome_result': {'time_point': field('24 hours'), 'effect_measure': field('Mean difference'),
                                 'groups': [{'group_id': 'G1', 'value': field('4.2'), 'denominator': field('40')}],
                                 'estimate': field('4.2'), 'precision': None, 'larger_value_favours': None}}
    study = {'id': 'S1', 'citation': 'Rivera 2020', 'subject': 'participants', 'subject_count': 40,
             'reports': [{'reference_id': 'R1', 'kind': 'primary', 'status': 'confirmed', 'basis': 'Same trial.',
                          'passage_ids': ['R1-p1']}],
             'characteristics': {name: None for name in study_table.CHARACTERISTICS},
             'groups': [{'id': 'G1', 'description': field('Grid infill'), 'sample_size': field('40')}],
             'planned_variables': [], 'shared_with': [], 'registrations': []}
    return {'passages': [{'id': 'R1-p1', 'reference_id': 'R1'}, {'id': 'R1-p2', 'reference_id': 'R1'}],
            'studies': study_table.export([study]),
            'study_results': [dict(result, **study_table.export_result(result))],
            'claims': [{'id': 'C1', 'text': 'Force rose by 4.2 N.', 'study_result_ids': ['SR1'], 'evidence_ids': ['E1']},
                       {'id': 'C2', 'text': 'Unrelated.', 'study_result_ids': [], 'evidence_ids': ['E1']}],
            'evidence': [{'id': 'E1', 'premise_claim_ids': []}], 'executive_summary': []}


def correction(subject, value, claims, status='accepted'):
    return {'subject': 'Corrected value', 'subject_id': subject, 'judgement': 'Corrected', 'status': status,
            'reason': 'The table gives 4.3.', 'evidence': ['R1-p2'], 'proposed_by': None, 'decided_by': PERSON,
            'checked_by': None, 'correction': {'value': value, 'claims': claims}}


def revised(text='Force rose by 4.3 N.'):
    return [{'claim_id': 'C1', 'outcome': 'revised', 'text': text}]


def test_a_value_correction_is_a_review_decision_naming_its_field():
    decision = correction('value:result:SR1/outcome_result/estimate', {'value': '4.3', 'paragraph_ids': ['R1-p2']}, revised())
    review_decisions.validate(decision)
    with pytest.raises(ValueError, match='decided_by'):
        review_decisions.validate(dict(decision, decided_by={'kind': 'software', 'name': 'x', 'model_version': 'y',
                                                             'prompt_reference': 'z'}))
    with pytest.raises(ValueError, match='corrected text'):
        review_decisions.validate(correction('value:result:SR1/outcome_result/estimate', None,
                                             [{'claim_id': 'C1', 'outcome': 'revised', 'text': None}]))
    with pytest.raises(ValueError):
        review_decisions.validate(correction('value:claim:C1', None, []))


def test_a_correction_replaces_the_value_and_revises_each_linked_claim():
    decision = correction('value:result:SR1/outcome_result/estimate', {'value': '4.3', 'paragraph_ids': ['R1-p2']}, revised())
    corrected, change = value_corrections.apply(payload(), decision)
    assert corrected['study_results'][0]['outcome_result']['estimate'] == {'value': '4.3', 'paragraph_ids': ['R1-p2']}
    assert corrected['claims'][0]['text'] == 'Force rose by 4.3 N.'
    assert (change['field'], change['old']['value'], change['new']['value']) == ('outcome_result/estimate', '4.2', '4.3')
    assert change['claims'] == [{'claim_id': 'C1', 'outcome': 'revised', 'text': 'Force rose by 4.3 N.'}]


def test_filling_in_an_unreported_value_is_a_correction_and_a_state_can_be_corrected_too():
    filled = correction('value:study:S1/characteristics/funding', {'value': 'Public grant.', 'paragraph_ids': ['R1-p2']},
                        [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}])
    corrected, change = value_corrections.apply(payload(), filled)
    assert corrected['studies'][0]['characteristics']['funding']['value'] == 'Public grant.' and change['old'] is None
    stated = correction('value:result:SR1/outcome_result/estimate',
                        {'state': 'measured_not_reported', 'basis': 'Only a figure.', 'paragraph_ids': []},
                        [{'claim_id': 'C1', 'outcome': 'withdrawn', 'text': None}])
    corrected, _ = value_corrections.apply(payload(), stated)
    assert [c['id'] for c in corrected['claims']] == ['C2']


@pytest.mark.parametrize('subject,value,message', [
    ('value:result:SR1/outcome_result/estimate', {'value': '4.3', 'paragraph_ids': ['R9-p1']}, 'passages the run does not hold'),
    ('value:result:SR1/outcome_result/estimate', {'value': '4.3', 'paragraph_ids': []}, 'fails a check'),
    ('value:result:SR1/outcome_result/estimate', 4.3, 'shape of this field'),
    ('value:result:SR1/outcome_result/estimate', {'value': '4.2', 'paragraph_ids': ['R1-p1']}, 'already sent'),
    ('value:result:SR9/outcome_result/estimate', {'value': '4.3', 'paragraph_ids': ['R1-p2']}, 'No single sent'),
    ('value:result:SR1/outcome_result/groups/3/value', {'value': '4.3', 'paragraph_ids': ['R1-p2']}, 'does not exist'),
    ('value:result:SR1/study_id', 'S2', 'cannot correct this field'),
    ('value:result:SR1/outcome_result/estimate',
     {'value': '4.3', 'paragraph_ids': [], 'origin': 'calculated',
      'calculation': {'inputs': [{'name': 'a', 'value': '2', 'unit': 'N', 'paragraph_ids': ['R1-p1']}],
                      'formula': 'a * 2', 'assumptions': []}}, 'does not reproduce'),
])
def test_a_correction_that_fails_an_extraction_check_is_refused(subject, value, message):
    with pytest.raises(ValueError, match=message):
        value_corrections.apply(payload(), correction(subject, value, revised()))


def test_each_claim_using_the_record_must_be_answered():
    value = {'value': '4.3', 'paragraph_ids': ['R1-p2']}
    with pytest.raises(ValueError, match='missing C1'):
        value_corrections.apply(payload(), correction('value:result:SR1/outcome_result/estimate', value, []))
    with pytest.raises(ValueError, match='not linked C2'):
        value_corrections.apply(payload(), correction('value:result:SR1/outcome_result/estimate', value,
                                                      revised() + [{'claim_id': 'C2', 'outcome': 'unchanged', 'text': None}]))
    with pytest.raises(ValueError, match='missing C1'):
        value_corrections.apply(payload(), correction('value:study:S1/groups/0/sample_size', value, []))


def test_a_claim_still_pointed_at_cannot_be_withdrawn():
    held = payload()
    held['evidence'][0]['premise_claim_ids'] = ['C1']
    held['executive_summary'] = [{'text': 'Force rose.', 'claim_ids': ['C1']}]
    with pytest.raises(ValueError, match='/evidence/0/premise_claim_ids, /executive_summary/0/claim_ids'):
        value_corrections.apply(held, correction('value:result:SR1/outcome_result/estimate',
                                                 {'value': '4.3', 'paragraph_ids': ['R1-p2']},
                                                 [{'claim_id': 'C1', 'outcome': 'withdrawn', 'text': None}]))


def test_counts_and_registrations_are_corrected_with_their_own_checks():
    value_corrections.apply(payload(), correction('value:study:S1/subject_count', 42,
                                                  [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]))
    with pytest.raises(ValueError, match='shape of this field'):
        value_corrections.apply(payload(), correction('value:study:S1/subject_count', -1,
                                                      [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]))
    registered = payload()
    registered['studies'][0]['registrations'] = [{'registry': 'nct', 'registry_name': None, 'number': 'NCT01234567',
                                                  'passage_ids': ['R1-p1'], 'paragraph_ids': ['R1-p1'], 'number_fits': True}]
    with pytest.raises(ValueError, match='registration_number_format'):
        value_corrections.apply(registered, correction('value:study:S1/registrations/0/number', 'NCT0123',
                                                       [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]))
