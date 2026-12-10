import copy

from jsonschema import Draft202012Validator

from canary import coverage_protocol as protocol

SCOPE = {'population': 'Children with H. pylori infection', 'interventions': ['Synbiotic with triple therapy'],
         'comparators': ['Triple therapy alone'], 'setting': None, 'conditions': None, 'time': None}
ASSERTION = {'relation': 'comparative', 'value_type': 'quantitative', 'direction': None, 'present': None}


def claim(**fields):
    return {'id': 'C1', 'text': 'A claim.', 'kind': 'reported_finding',
            'uncertainty': {'class': 'low', 'score': 1, 'rationale': 'Stated.'},
            'freshness': {'policy': 'unknown', 'as_of': None, 'review_after': None, 'triggers': [], 'rationale': 'None.'},
            'evidence_ids': ['E1'], 'study_result_ids': ['R1'], **fields}


def claims_valid(*claims):
    shape = protocol.investigation_schema()['properties']['claims']
    return Draft202012Validator(shape).is_valid(list(claims))


def test_a_claim_may_record_its_asserted_scope_and_assertion_or_leave_them_out():
    assert claims_valid(claim(asserted_scope=SCOPE, assertion=ASSERTION))
    assert claims_valid(claim(), claim(asserted_scope=None, assertion=None))
    assert not claims_valid(claim(assertion=dict(ASSERTION, relation='correlational')))
    assert not claims_valid(claim(assertion=dict(ASSERTION, value_type='ordinal')))
    assert not claims_valid(claim(asserted_scope=dict(SCOPE, interventions='Synbiotic')))
    assert not claims_valid(claim(asserted_scope={k: v for k, v in SCOPE.items() if k != 'time'}))


def test_the_research_prompt_asks_for_the_asserted_scope_and_assertion():
    assert 'Give each claim its asserted_scope' in protocol.SCIENTIFIC_RULES
    assert 'Give each claim its assertion' in protocol.SCIENTIFIC_RULES
    assert set(protocol.RELATIONS) == {'causal', 'associative', 'descriptive', 'comparative', 'predictive', 'existential'}
