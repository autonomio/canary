import jsonschema
import pytest

from canary import coverage_protocol, study_table, value_corrections
from test_study_table import PASSAGES, VERSIONS, result, study


def value(text, *passage_ids, origin='reported'):
    return {'text': text, 'passage_ids': list(passage_ids), 'origin': origin, 'calculation': None}


def outcome_shape():
    return coverage_protocol.investigation_schema()['properties']['study_results']['items']['properties'][
        'outcome_result']['anyOf'][0]


def recorded(**changes):
    found = dict(result()['outcome_result'], outcome_kind='binary', timing=None, quantities=[],
                 groups=[{'group_id': 'G1', 'role': 'intervention', 'value': value('79.4', 'R1-p1'),
                          'events': value('27', 'R1-p1'), 'standard_deviation': None,
                          'denominator': value('34', 'R1-p1')}])
    found.update(changes)
    return found


def issues(outcome):
    found = study_table.result_issues([result(outcome_result=outcome)], [study()], versions=VERSIONS, passages=PASSAGES)
    return sorted((i['kind'], i.get('field') or i.get('group_id') or i.get('quantity')) for i in found)


def test_each_group_records_its_role_and_events_and_the_result_its_kind_timing_and_quantities():
    shape = outcome_shape()['properties']
    group = shape['groups']['items']
    assert group['properties']['role']['enum'] == ['intervention', 'comparator', 'unstated']
    assert group['properties']['events'] == coverage_protocol._value_schema()
    assert shape['outcome_kind']['anyOf'][0]['enum'] == ['binary', 'continuous']
    timing = shape['timing']['anyOf'][0]['properties']
    assert timing['value'] == coverage_protocol._value_schema()
    assert timing['unit']['anyOf'][0]['enum'] == ['day', 'week', 'month', 'year']
    assert timing['from']['enum'] == ['randomization', 'start_of_treatment', 'end_of_treatment', 'other', 'not_reported']
    quantity = shape['quantities']['items']['properties']
    assert quantity['kind']['enum'] == ['dose', 'duration', 'age', 'sample_size']
    assert all(quantity[part] == coverage_protocol._value_schema() for part in ('value', 'low', 'high'))
    prompt = coverage_protocol.research_prompt('Q', 'tools')
    assert 'Give each group its role: intervention or comparator as the study assigns it, unstated when' in prompt
    assert "For a binary outcome, record the group's events, its total as denominator and its proportion as value" in prompt
    assert 'Record timing, the time point typed' in prompt
    assert 'Record quantities: each dose, duration, age and sample size' in prompt


@pytest.mark.parametrize('shape', ['current', 'started'])
def test_a_recorded_result_validates_and_one_saved_before_the_new_fields_still_reads(shape):
    schema = coverage_protocol.investigation_schema()['properties']['study_results']['items']['properties']['outcome_result']
    full = recorded(effect_measure=None, time_point=None, qualitative=None, estimate=None, precision=None,
                    availability={'status': 'reported', 'basis': 'Table 2.', 'passage_ids': ['R1-p1']},
                    protocol_agreement={'time_point': 'same', 'effect_measure': 'same', 'explanation': ''},
                    larger_value_favours=None, estimate_basis='independent_groups',
                    timing={'value': value('7', 'R1-p1'), 'unit': 'day', 'from': 'end_of_treatment', 'from_other': None},
                    quantities=[{'kind': 'duration', 'subject': 'amoxicillin', 'statistic': None, 'value': value('14', 'R1-p1'),
                                 'low': None, 'high': None, 'unit': 'days', 'analysis_population': None}])
    if shape == 'started':
        for name in ('outcome_kind', 'timing', 'quantities'):
            del full[name]
        for group in full['groups']:
            del group['role'], group['events']
        started = dict(schema, anyOf=[_without_new(schema['anyOf'][0]), schema['anyOf'][1]])
        jsonschema.Draft202012Validator(coverage_protocol.compatible_schema(schema, started)).validate(full)
    else:
        jsonschema.Draft202012Validator(schema).validate(full)
    assert issues(full) == []


def _without_new(shape):
    properties = {k: v for k, v in shape['properties'].items() if k not in ('outcome_kind', 'timing', 'quantities')}
    group = shape['properties']['groups']['items']
    old_group = dict(group, properties={k: v for k, v in group['properties'].items() if k not in ('role', 'events')},
                     required=[k for k in group['required'] if k not in ('role', 'events')])
    properties['groups'] = dict(shape['properties']['groups'], items=old_group)
    return dict(shape, properties=properties, required=[k for k in shape['required'] if k in properties])


def test_events_cannot_exceed_their_total_and_must_be_a_count():
    assert issues(recorded()) == []
    over = recorded(groups=[dict(recorded()['groups'][0], events=value('35', 'R1-p1'))])
    assert issues(over) == [('events_exceed_total', 'G1')]
    part = recorded(groups=[dict(recorded()['groups'][0], events=value('2.5', 'R1-p1'))])
    assert issues(part) == [('events_not_a_count', 'G1')]
    words = recorded(groups=[dict(recorded()['groups'][0], events=value('about thirty', 'R1-p1'))])
    assert issues(words) == []


def test_a_quantity_range_runs_low_to_high_and_a_sample_size_is_a_whole_number():
    def quantity(kind, **parts):
        return {'kind': kind, 'subject': None, 'statistic': None, 'value': None, 'low': None, 'high': None,
                'unit': 'years', 'analysis_population': None, **parts}
    fine = recorded(quantities=[quantity('age', low=value('18', 'R1-p1'), high=value('65', 'R1-p1')),
                                quantity('sample_size', value=value('1,240', 'R1-p1'), unit='participants')])
    assert issues(fine) == []
    reversed_range = recorded(quantities=[quantity('age', low=value('65', 'R1-p1'), high=value('18', 'R1-p1'))])
    assert issues(reversed_range) == [('quantity_range_reversed', 1)]
    fractional = recorded(quantities=[quantity('sample_size', value=value('40.5', 'R1-p1'), unit='participants')])
    assert issues(fractional) == [('sample_size_not_a_count', 1)]


def test_the_new_values_cite_their_passages_like_every_other_value():
    group = dict(recorded()['groups'][0], events=value('27'))
    timing = {'value': value('6', 'R3-p1'), 'unit': 'week', 'from': 'randomization', 'from_other': None}
    quantity = {'kind': 'dose', 'subject': 'amoxicillin', 'statistic': None, 'value': value('1000', 'missing-p1'),
                'low': None, 'high': None, 'unit': 'mg', 'analysis_population': None}
    found = issues(recorded(groups=[group], timing=timing, quantities=[quantity]))
    assert ('lacks_study_passage', 'group G1 events') in found
    assert ('undeclared_result_reference', 'timing value') in found
    assert ('missing_study_passage', 'quantity 1 dose value') in found
    cited = set(study_table.result_passage_ids([result(outcome_result=recorded(timing=timing))]))
    assert 'R3-p1' in cited


def test_the_new_values_export_with_their_passages_and_a_value_only_where_one_was_recorded():
    timing = {'value': value('6', 'R1-p1'), 'unit': 'week', 'from': 'randomization', 'from_other': None}
    exported = study_table.export_result(result(outcome_result=recorded(timing=timing)))['outcome_result']
    assert exported['groups'][0]['events'] == {'value': '27', 'paragraph_ids': ['R1-p1'], 'origin': 'reported',
                                               'calculation_check': None, 'calculation': None}
    assert exported['groups'][0]['role'] == 'intervention'
    assert exported['timing']['value']['value'] == '6' and exported['timing']['from'] == 'randomization'
    assert exported['quantities'] == []
    older = study_table.export_result(result())['outcome_result']
    assert 'events' not in older['groups'][0] and 'timing' not in older and 'quantities' not in older


def test_a_role_kind_or_quantity_label_can_be_corrected_with_evidence():
    for path in ('outcome_result/outcome_kind', 'outcome_result/groups/0/role', 'outcome_result/timing/unit',
                 'outcome_result/quantities/0/unit', 'outcome_result/groups/0/events', 'outcome_result/timing/value',
                 'outcome_result/quantities/1/low'):
        assert value_corrections._kind('result', path) is not None, path
    value_corrections._shape('result', 'label', 'outcome_result/groups/0/role', 'comparator')
    with pytest.raises(ValueError):
        value_corrections._shape('result', 'label', 'outcome_result/groups/0/role', 'placebo')


def test_the_protocol_requires_a_claim_to_link_every_result_whose_numbers_it_states():
    for prompt in (coverage_protocol.research_prompt('Q', 'tools'), coverage_protocol.SCIENTIFIC_RULES):
        assert 'A claim links every study result whose numbers it states' in prompt
        assert 'including a discrepancy or misprint in them, links that result' in prompt


def test_a_claim_that_writes_an_unlinked_results_numbers_is_flagged_for_the_audit():
    from canary.claim_checks import check
    groups = [{'group_id': 'G2', 'value': value('58.8', 'p'), 'events': value('20', 'p'), 'denominator': value('34', 'p')}]
    durations = [{'kind': 'duration', 'value': value(days, 'p'), 'unit': 'days'} for days in ('7', '14')]
    payload = {'claims': [
        {'id': 'C-U-DISCREPANCY', 'kind': 'source_record', 'study_result_ids': [],
         'text': 'Control eradication was 20/34, given as 58.8% in the text and 56.8% in Table 3.'},
        {'id': 'C-SHARE', 'kind': 'reported_finding', 'study_result_ids': ['R-S-RAW'],
         'text': 'Control eradication was 58.8% of 34 patients.'},
        {'id': 'C-S-DURATION', 'kind': 'source_record', 'study_result_ids': [],
         'text': 'Amoxicillin was given for 7 days versus 14 days.'},
        {'id': 'C-LINKED', 'kind': 'reported_finding', 'study_result_ids': ['R-U-ITT'],
         'text': 'Eradication was 20/34 in the control group over 14 days.'},
        {'id': 'C-OTHER', 'kind': 'reported_finding', 'study_result_ids': ['R-U-ITT'],
         'text': 'Eradication was 20/35 at 14 days.'}],
        'study_results': [{'id': 'R-U-ITT', 'outcome_result': {'groups': groups}},
                          {'id': 'R-S-RAW', 'outcome_result': {'groups': [], 'quantities': durations}}]}
    found = [(r['claim_ids'][0], r['study_result_id'], r['numbers']) for r in check(payload)
             if r['kind'] == 'unlinked_result_numbers']
    assert found == [('C-U-DISCREPANCY', 'R-U-ITT', ['20/34']), ('C-SHARE', 'R-U-ITT', ['58.8% of 34']),
                     ('C-S-DURATION', 'R-S-RAW', ['7 days', '14 days'])]
    assert all(not r['blocking'] for r in check(payload) if r['kind'] == 'unlinked_result_numbers')


def test_the_audit_corrects_a_claim_that_states_an_unlinked_results_numbers():
    prompt = coverage_protocol.audit_prompt('Q', 'tools')
    assert 'without linking that result needs correction_needed with issue type unlinked_study_result' in prompt
    assert 'unlinked_study_result' in coverage_protocol.audit_schema()['properties']['claim_checks']['items'][
        'properties']['issue_types']['items']['enum']
