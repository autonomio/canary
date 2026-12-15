import jsonschema
import pytest
from test_study_table import PASSAGES, VERSIONS, result, study

from canary import coverage_protocol, study_table, value_corrections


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
    assert issues(words) == [('value_not_a_number', 'outcome_result/groups/G1/events')]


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
    ranged = recorded(quantities=[quantity('sample_size', low=value('60', 'R1-p1'), high=value('70', 'R1-p1'))])
    assert issues(ranged) == [('sample_size_range', 1)]
    timing = {'value': value('6', 'R1-p1'), 'unit': 'week', 'from': 'other', 'from_other': None}
    assert issues(recorded(timing=timing)) == [('timing_start_unnamed', None)]
    assert issues(recorded(timing=dict(timing, from_other='first dose'))) == []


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
    from test_value_corrections import HELD, correction, payload
    unchanged = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    sent = payload()
    sent['study_results'][0]['outcome_result'].update(outcome_kind='binary', timing=None, quantities=[])
    sent['study_results'][0]['outcome_result']['groups'][0].update(role='unstated', events=value('20', 'R1-p1'))
    role = correction('value:result:SR1/outcome_result/groups/0/role', 'comparator', unchanged)
    corrected, change = value_corrections.apply(sent, role, HELD)
    assert corrected['study_results'][0]['outcome_result']['groups'][0]['role'] == 'comparator'
    assert (change['old'], change['new']) == ('unstated', 'comparator')
    with pytest.raises(ValueError, match='cite a passage'):
        value_corrections.apply(sent, dict(role, evidence=[]), HELD)
    with pytest.raises(ValueError, match='shape'):
        value_corrections.apply(sent, correction('value:result:SR1/outcome_result/groups/0/role', 'placebo', unchanged), HELD)
    for path, wrong in (('groups/0/events', value('50', 'R1-p2')), ('groups/0/events', value('12.5', 'R1-p2'))):
        with pytest.raises(ValueError, match='fails a check'):
            value_corrections.apply(sent, correction(f'value:result:SR1/outcome_result/{path}', wrong, unchanged), HELD)
    timing = {'value': value('24', 'R1-p2'), 'unit': 'day', 'from': 'randomization', 'from_other': None}
    corrected, change = value_corrections.apply(sent, correction('value:result:SR1/outcome_result/timing', timing,
                                                                  unchanged), HELD)
    assert corrected['study_results'][0]['outcome_result']['timing'] == timing and change['old'] is None
    size = [{'kind': 'sample_size', 'subject': None, 'statistic': None, 'value': value('40.5', 'R1-p2'), 'low': None,
             'high': None, 'unit': 'participants', 'analysis_population': None}]
    with pytest.raises(ValueError, match='fails a check'):
        value_corrections.apply(sent, correction('value:result:SR1/outcome_result/quantities', size, unchanged), HELD)


def test_a_correction_can_add_a_field_a_result_saved_before_it_lacks():
    from test_value_corrections import HELD, correction, payload
    unchanged = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    corrected, change = value_corrections.apply(
        payload(), correction('value:result:SR1/outcome_result/groups/0/events', value('12', 'R1-p2'), unchanged), HELD)
    assert corrected['study_results'][0]['outcome_result']['groups'][0]['events'] == value('12', 'R1-p2')
    assert change['old'] is None
    with pytest.raises(ValueError, match='Canary cannot correct'):
        value_corrections.apply(payload(), correction('value:result:SR1/outcome_result/groups/0/colour', 'red', unchanged), HELD)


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


def test_a_claim_that_writes_an_unlinked_results_dose_or_sample_size_is_flagged():
    from canary.claim_checks import numbers_written
    quantities = [{'kind': 'dose', 'value': value('900', 'p'), 'unit': 'mg'},
                  {'kind': 'sample_size', 'value': value('69', 'p'), 'unit': 'participants'}]
    result = {'outcome_result': {'groups': [], 'quantities': quantities}}
    assert numbers_written('Inulin 900 mg in 69 participants.', result, alone=True) == ['900 mg', '69 participants']
    assert numbers_written('Inulin 900 mg in 69 participants.', result, alone=False) == []
    groups = {'outcome_result': {'groups': [{'value': value('58.8', 'p'), 'denominator': value('34', 'p')}]}}
    assert numbers_written('Control was 58.8% of 34 children.', groups, alone=False) == ['58.8% of 34']
    assert numbers_written('Control was 58.8%. Another trial enrolled 34 children.', groups, alone=False) == []


def test_the_study_table_shows_the_new_fields_and_their_corrections(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    bound = lambda text: {'value': text, 'paragraph_ids': [], 'origin': 'reported'}
    mark = lambda old: {'entry_id': 'e1', 'old': old, 'reason': 'Table 2.', 'decided_by': {'kind': 'person'}}
    graph = {'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome_result': {
        'outcome_kind': 'binary', 'time_point': bound('6 weeks'), 'effect_measure': bound('Risk ratio'), 'estimate': None,
        'timing': {'value': bound('6'), 'unit': 'week', 'from': 'end_of_treatment', 'from_other': None,
                   'corrected_fields': {'from': mark('randomization')}},
        'groups': [{'group_id': 'G1', 'role': 'unstated', 'events': bound('27'), 'value': bound('77.1'),
                    'standard_deviation': None, 'denominator': bound('35')}],
        'quantities': [{'kind': 'sample_size', 'subject': None, 'statistic': None, 'value': bound('69'), 'low': None,
                        'high': None, 'unit': 'participants', 'analysis_population': 'per_protocol',
                        'corrected_fields': {'analysis_population': mark('intention_to_treat')}}]}}],
        'binding_issues': [{'section': 'studies', 'study_result_id': 'R1', 'kind': 'events_exceed_total',
                            'group_id': 'G1', 'events': '36', 'total': '35'}]}
    run_dashboard(tmp_path, graph, r'''
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/Result R1 records 36 events in group G1, more than its total of 35\./);
assert.match(html,/<dt>Outcome kind<\/dt><dd><p>Binary: events in each group<\/p>/);
assert.match(html,/<dt>G1 role<\/dt><dd><p>Not stated by the study<\/p>/);
assert.match(html,/<dt>G1 events<\/dt>[\s\S]*?<dt>G1 proportion<\/dt>[\s\S]*?<dt>G1 total<\/dt>/);
assert.match(html,/<dt>Counted from<\/dt><dd><p>the end of treatment<\/p><p class="hint"><span class="badge">Corrected<\/span> was randomization/);
assert.match(html,/<dt>Sample size, per protocol \(participants\)<\/dt>/);
assert.match(html,/<dt>Sample size, per protocol as recorded<\/dt><dd><p class="hint"><span class="badge">Corrected<\/span> was intention_to_treat/);
''')


def test_prisma_reads_a_recorded_continuous_kind_over_its_events_key():
    from canary import prisma_records
    measured = {'state': 'measured_not_reported', 'basis': 'Not given.', 'passage_ids': []}
    groups = [{'group_id': g, 'events': None, 'value': {'text': m, 'passage_ids': ['p']}, 'standard_deviation': measured,
               'denominator': {'text': n, 'passage_ids': ['p']}} for g, m, n in (('G1', '12.4', '40'), ('G2', '10.2', '38'))]
    view = {'answer': {'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome': {'name': 'Score'}, 'fields': {},
                                          'outcome_result': {'outcome_kind': 'continuous', 'groups': groups,
                                                             'effect_measure': {'text': 'Change from baseline', 'passage_ids': []}}}]}}
    _, [passage] = prisma_records.studies_and_results(view)['19:1']
    assert 'G1 mean 12.4' in passage['text'] and 'proportion' not in passage['text'] and 'events' not in passage['text']


def test_unlinked_number_checks_survive_malformed_groups_and_quantities():
    from canary.claim_checks import check, numbers_written
    assert numbers_written('Seven of 34.', {'outcome_result': {'groups': 5, 'quantities': 5}}, alone=True) == []
    groups = [{'group_id': 'G2', 'value': value('58.8', 'p'), 'events': value('20', 'p'), 'denominator': value('34', 'p')}]
    payload = {'claims': [{'id': 'C1', 'kind': 'source_record', 'study_result_ids': [], 'text': 'Control was 20/34.'}],
               'study_results': [{'id': 'R-BROKEN', 'outcome_result': {'groups': 5, 'quantities': 5}},
                                 {'id': 'R-GOOD', 'outcome_result': {'groups': groups}}]}
    assert [(r['study_result_id'], r['numbers']) for r in check(payload) if r['kind'] == 'unlinked_result_numbers'] == [
        ('R-GOOD', ['20/34'])]


def test_an_unlinked_result_check_validates_against_the_api_contract_and_reads_a_fractional_proportion():
    from canary import api_contract
    from canary.claim_checks import check
    groups = [{'group_id': 'G1', 'value': value('0.771', 'p'), 'events': None, 'denominator': value('35', 'p')}]
    payload = {'claims': [{'id': 'C1', 'kind': 'source_record', 'study_result_ids': [],
                           'text': 'Eradication was 77.1% of 35 patients.'}],
               'study_results': [{'id': 'R1', 'outcome_result': {'groups': groups}}]}
    [record] = [r for r in check(payload) if r['kind'] == 'unlinked_result_numbers']
    assert record['numbers'] == ['77.1% of 35']
    jsonschema.validate(record, api_contract.schemas()['ClaimReviewCheck'])


def test_prisma_reads_groups_without_a_recorded_kind_or_events_as_values():
    from canary import prisma_records
    groups = [{'group_id': g, 'events': None, 'value': {'text': v, 'passage_ids': ['p']}, 'standard_deviation': None,
               'denominator': {'text': '40', 'passage_ids': ['p']}} for g, v in (('G1', '3.2'), ('G2', '2.9'))]
    view = {'answer': {'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome': {'name': 'Score'}, 'fields': {},
                                          'outcome_result': {'outcome_kind': None, 'groups': groups,
                                                             'effect_measure': {'text': 'Median difference', 'passage_ids': []}}}]}}
    status, [passage] = prisma_records.studies_and_results(view)['19:1']
    assert 'G1 value 3.2, n 40' in passage['text'] and status == 'complete'


def test_a_correction_adds_only_a_field_the_protocol_now_records():
    from test_value_corrections import HELD, correction, payload
    unchanged = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    for subject in ('value:study:S1/characteristics/bogus_name', 'value:result:SR1/fields/bogus_name'):
        with pytest.raises(ValueError, match='does not exist'):
            value_corrections.apply(payload(), correction(subject, {'text': 'x', 'passage_ids': ['R1-p2']}, unchanged), HELD)
    corrected, _ = value_corrections.apply(
        payload(), correction('value:result:SR1/outcome_result/outcome_kind', 'binary', unchanged), HELD)
    assert corrected['study_results'][0]['outcome_result']['outcome_kind'] == 'binary'


def test_a_malformed_population_does_not_break_the_result_view(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    quantity = {'kind': 'sample_size', 'subject': None, 'statistic': None, 'value': {'value': '69', 'paragraph_ids': []},
                'low': None, 'high': None, 'unit': 'participants', 'analysis_population': ['itt']}
    graph = {'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome_result': {'groups': [], 'quantities': [quantity]}}]}
    run_dashboard(tmp_path, graph, r"""
assert.match(outcomeResultHtml(graph,graph.study_results[0]),/<dt>Sample size \(participants\)<\/dt>/);
""")


def test_a_malformed_time_point_or_quantity_list_is_a_study_issue():
    assert issues(recorded(timing=7, quantities=5)) == [('result_field_malformed', 'outcome_result/quantities'),
                                                        ('result_field_malformed', 'outcome_result/timing')]


def test_envelope_issues_name_a_role_from_a_description_and_a_reversed_range(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r"""
assert.match(envelopeIssue({kind:'text_disagrees_with_field',where:'role',group_id:'G1',field:'comparator',text:'intervention'}),/The study’s description of group G1 matches its intervention text where the result records it as comparator; the recorded role is kept/);
assert.match(envelopeIssue({kind:'quantity_range_reversed',quantity_kind:'age',quantity:3}),/Recorded age range 3 runs high to low, so it is not sent/);
""")


def test_a_time_point_or_events_corrected_to_nothing_keeps_its_correction_mark(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    def mark(old):
        return {'entry_id': 'E1', 'old': old, 'reason': 'Not in Table 2.', 'decided_by': 'reviewer'}
    group = {'group_id': 'G1', 'role': 'intervention', 'events': None, 'value': None, 'standard_deviation': None,
             'denominator': None, 'corrected_fields': {'events': mark({'value': '27', 'paragraph_ids': ['p']})}}
    timing = {'value': {'value': '6', 'paragraph_ids': ['p']}, 'unit': 'week', 'from': 'randomization', 'from_other': None}
    outcome = {'outcome_kind': 'continuous', 'groups': [group], 'timing': None, 'quantities': [],
               'corrected_fields': {'timing': mark(timing)}}
    graph = {'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome_result': outcome}]}
    run_dashboard(tmp_path, graph, r"""
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/<dt>Typed time point<\/dt><dd><span class="muted">None recorded<\/span>/);
assert.match(html,/G1 events/);
assert.match(html,/was 27/);
assert.match(html,/was 6 weeks from randomization/);
""")


def test_the_findings_place_an_added_field_on_an_older_result_with_its_mark(tmp_path, monkeypatch):
    from canary import contribution_editions
    def change(field, new):
        return {'record': 'result', 'id': 'R1', 'field': field, 'old': None, 'new': new, 'entry_id': 'E1',
                'reason': 'Read from Table 2.', 'decided_by': 'reviewer', 'claims': []}
    changes = [change('outcome_result/outcome_kind', 'binary'),
               change('outcome_result/groups/0/events', {'text': '27', 'passage_ids': ['p']}),
               change('outcome_result/timing', {'value': {'text': '6', 'passage_ids': ['p']}, 'unit': 'week',
                                                'from': 'randomization', 'from_other': None}),
               change('fields/bogus_name', {'text': 'x', 'passage_ids': ['p']})]
    monkeypatch.setattr(contribution_editions, 'summary', lambda row: {'corrections': changes, 'number': 2, 'sha256': 'a', 'previous_sha256': 'b', 'last_entry': 'E1'})
    answer = {'study_results': [{'id': 'R1', 'fields': {}, 'outcome_result': {
        'groups': [{'group_id': 'G1', 'value': {'value': '77.1', 'paragraph_ids': ['p']}}]}}], 'claims': [], 'syntheses': []}
    shown = contribution_editions.annotate(answer, tmp_path, rows=[{'number': 2}])
    recorded = shown['study_results'][0]['outcome_result']
    assert recorded['outcome_kind'] == 'binary' and recorded['corrected_fields']['outcome_kind']['entry_id'] == 'E1'
    assert recorded['groups'][0]['events']['corrected']['entry_id'] == 'E1'
    assert recorded['timing']['corrected']['entry_id'] == 'E1'
    assert 'bogus_name' not in shown['study_results'][0]['fields']


def test_malformed_quantity_rows_time_point_parts_and_numbers_are_study_issues():
    timing = {'value': value('six', 'R1-p1'), 'unit': ['week'], 'from': {'x': 1}, 'from_other': 5}
    found = recorded(timing=timing, quantities=[5, {'kind': ['dose']}, {'kind': 'sample_size', 'value': value('about 1000', 'R1-p1'),
                                                                        'low': None, 'high': None}])
    assert issues(found) == [('quantity_malformed', 1), ('quantity_malformed', 2),
                             ('timing_malformed', None), ('value_not_a_number', 'outcome_result/quantities/3/value'),
                             ('value_not_a_number', 'outcome_result/timing/value')]


def test_the_unlinked_check_reads_whole_counts_and_units_only():
    from canary.claim_checks import numbers_written
    group = {'group_id': 'G1', 'value': value('77.1', 'p'), 'events': value('27', 'p'), 'denominator': value('35', 'p')}
    result_ = {'outcome_result': {'groups': [group], 'quantities': [
        {'kind': 'dose', 'value': value('5', 'p'), 'unit': 'mg'}, {'kind': 'dose', 'value': value('9', 'p'), 'unit': ['mg']}]}}
    for statement in ('Events were 27 of 35,000.', 'Events were 27/35.5 kg.', 'Dosed at 5 mg/kg.', 'Dosed at 9 mg.'):
        assert numbers_written(statement, result_, alone=True) == [], statement
    assert numbers_written('Events were 27 of 35; dosed at 5 mg daily.', result_, alone=True) == ['27/35', '5 mg']


def test_the_new_malformed_issues_are_worded_and_envelope_origins_meet_the_contract(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    from test_envelope_text import from_fields

    from canary import api_contract
    run_dashboard(tmp_path, {}, r"""
assert.match(studyIssueText({kind:'timing_malformed',study_result_id:'R1',fields:['unit','from_other']}),/records the time point’s unit, from other in a shape Canary cannot read; the time point in words stands/);
assert.match(studyIssueText({kind:'quantity_malformed',study_result_id:'R1',quantity:2}),/records quantity 2 in a shape/);
assert.match(studyIssueText({kind:'value_not_a_number',study_result_id:'R1',field:'outcome_result/timing/value',text:'six'}),/as "six", which is not a plain number/);
assert.match(envelopeIssue({kind:'timing_malformed',study_result_id:'R1',fields:['unit']}),/records its unit in a shape Canary cannot read, so its time point in words is sent/);
assert.match(envelopeIssue({kind:'quantity_malformed',study_result_id:'R1',quantity:1}),/Recorded quantity 1 of R1/);
""")
    schema = api_contract.schemas()['ClaimEnvelopes']['properties']['claims']['items']['properties']['origins']
    row = from_fields(quantities=[{'kind': 'dose', 'subject': None, 'statistic': None, 'value': {'text': '900', 'passage_ids': ['p']},
                                   'low': None, 'high': None, 'unit': 'mg', 'analysis_population': None}])
    assert 'result_field' in set(row['origins'].values()) <= {'result_field', 'text_checked'}
    jsonschema.validate(row['origins'], schema)


def test_unreadable_group_numbers_of_a_typed_result_are_study_issues():
    group = dict(recorded()['groups'][0], value=value('79.4%ish', 'R1-p1'), denominator=value('thirty-four', 'R1-p1'))
    assert issues(recorded(groups=[group])) == [('value_not_a_number', 'outcome_result/groups/G1/denominator'),
                                                ('value_not_a_number', 'outcome_result/groups/G1/value')]
    older = recorded(groups=[group])
    older.pop('outcome_kind')
    assert issues(older) == []
    dose = {'kind': 'dose', 'subject': None, 'statistic': None, 'value': value('5 × 10^9', 'R1-p1'), 'low': None,
            'high': None, 'unit': 'CFU', 'analysis_population': None}
    assert issues(recorded(quantities=[dose])) == []


def test_the_unlinked_check_reads_a_percentage_record_as_a_percentage():
    from canary.claim_checks import numbers_written
    group = {'group_id': 'G1', 'value': value('0.5', 'p'), 'events': None, 'denominator': value('200', 'p')}
    percent = {'fields': {'units': {'value': '%', 'paragraph_ids': ['p']}}, 'outcome_result': {'groups': [group]}}
    unsaid = {'fields': {}, 'outcome_result': {'groups': [group]}}
    assert numbers_written('Half, 50% of 200, responded.', percent, alone=False) == []
    assert numbers_written('Half, 50% of 200, responded.', unsaid, alone=False) == ['50% of 200']
    assert numbers_written('Few, 0.5% of 200, responded.', percent, alone=False) == ['0.5% of 200']


def test_unreadable_and_inconsistent_group_numbers_are_worded(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r"""
assert.match(envelopeIssue({kind:'value_not_decimal',where:'denominator',study_result_id:'R1',group_id:'G1',text:'thirty'}),/Recorded denominator of group G1 is “thirty”, which is not a plain decimal/);
assert.match(envelopeIssue({kind:'value_not_decimal',where:'R1/outcome_result/timing/value',text:'six'}),/Recorded value is “six”/);
assert.match(envelopeIssue({kind:'proportion_out_of_range',group_id:'G1',proportion:'177.1'}),/percentage 177.1 of group G1 is above 100/);
assert.match(envelopeIssue({kind:'proportion_disagrees_with_counts',group_id:'G1',events:'27',total:'35',proportion:'87.1'}),/records 27 of 35, which does not give its recorded 87.1%/);
""")


def test_shared_counts_match_a_claim_whose_results_record_a_typed_time_point():
    import json

    from test_claim_envelopes import bound, built, claim, result, study
    from test_contribution_envelopes import edition, prepare
    timing = {'value': bound('6', 'W1-p1'), 'unit': 'week', 'from': 'end_of_treatment', 'from_other': None}
    link = {'study_id': 'S2', 'shares': 'participants', 'status': 'confirmed',
            'outcomes': [{'outcome': 'H. pylori eradication', 'shared': 10, 'size': 40, 'other_size': 40,
                          'analysis_population': 'intention_to_treat', 'basis': 'b', 'passage_ids': []}]}
    worth = []
    planned = [{'id': 'O1', 'protocol_version': 'v1', 'name': 'H. pylori eradication', 'unit': None, 'time_point': '6 weeks'}]
    for extra, protocol in (({}, None), ({'timing': timing}, None), ({'timing': timing}, planned), ({}, planned)):
        graph = {'claims': [claim(study_result_ids=['R1', 'R2'])], **({'protocol_outcomes': protocol} if protocol else {}),
                 'study_results': [result(**extra), result('R2', 'S2', **extra)],
                 'studies': [study(shared_with=[link]),
                             study('S2', reports=[{'kind': 'primary', 'identifiers': {'doi': '10.1000/b'}}])]}
        rows, studies = built(graph)
        [shared] = [o for s in studies for each in s.get('sharing', []) for o in each['outcomes']]
        assert shared['outcome']['time_point'] == rows[0]['envelope']['outcome']['time_point']
        document = edition()
        document['method_metadata']['id_map']['evidence']['E1'] = 'e1'
        document['sources'][0]['locator'] = json.dumps({'reference_id': 'W1'})
        _, reports = prepare(document, {'claims': rows, 'studies': studies})
        [pair] = reports['c1']['pairs']
        assert pair['shared'] == 10 and not pair['unknown']
        worth.append(reports['c1']['decimal'])
    assert worth == ['1.6000'] * 4


def test_the_unlinked_check_reads_separators_and_rounding_as_the_envelope_does():
    from canary.claim_checks import numbers_written
    group = {'group_id': 'G1', 'value': value('77.14', 'p'), 'events': value('771', 'p'), 'denominator': value('1000', 'p')}
    found = {'fields': {}, 'outcome_result': {'groups': [group]}}
    assert numbers_written('Of these, 771/1,000 improved.', found, alone=False) == ['771/1000']
    assert numbers_written('Improvement reached 77.1% of 1000 patients.', found, alone=False) == ['77.1% of 1000']
    assert numbers_written('Improvement reached 77.3% of 1000 patients.', found, alone=False) == []


def test_malformed_labels_and_bare_numbers_are_study_issues_and_quantities_read_as_the_envelope_does():
    group = dict(recorded()['groups'][0], role='treatment', events=7)
    quantity = {'kind': 'dose', 'subject': ['inulin'], 'statistic': None, 'value': 5, 'low': None, 'high': None,
                'unit': 'mg', 'analysis_population': ['itt']}
    found = recorded(outcome_kind='ordinal', groups=[group], quantities=[quantity],
                     timing={'value': 6, 'unit': 'week', 'from': 'randomization', 'from_other': None})
    assert issues(found) == [('result_field_malformed', f'outcome_result/{field}') for field in (
        'groups/G1/events', 'groups/G1/role', 'outcome_kind', 'quantities/1/analysis_population',
        'quantities/1/subject', 'quantities/1/value', 'timing/value')]

    def size(text):
        return {'kind': 'sample_size', 'subject': None, 'statistic': None, 'value': value(text, 'R1-p1'), 'low': None,
                'high': None, 'unit': 'participants', 'analysis_population': None}
    assert issues(recorded(quantities=[size('5 × 10^-1')])) == [('sample_size_not_a_count', 1)]
    assert issues(recorded(quantities=[size('5 × 10^99')])) == [('value_not_a_number', 'outcome_result/quantities/1/value')]


def test_a_change_to_any_new_label_is_a_new_study_edition_and_an_older_result_keeps_its_details():
    import copy

    from canary import study_editions
    def bound_(text):
        return {'text': text, 'passage_ids': ['P1'], 'origin': 'reported', 'calculation': None}
    found = {'id': 'R1', 'study_id': 'S1', 'reference_ids': [], 'fields': {}, 'outcome_result': {
        'outcome_kind': 'binary',
        'groups': [{'group_id': 'G1', 'role': 'intervention', 'value': bound_('77'), 'events': bound_('27'),
                    'standard_deviation': None, 'denominator': bound_('35')}],
        'timing': {'value': bound_('12'), 'unit': 'week', 'from': 'randomization', 'from_other': None},
        'quantities': [{'kind': 'dose', 'subject': 'inulin', 'statistic': None, 'value': bound_('900'), 'low': None,
                        'high': None, 'unit': 'mg', 'analysis_population': None}]}}
    graph = {'study_results': [found], 'studies': []}
    base = study_editions.digest(study_editions.contents(graph, {}))
    changes = [('groups', 0, 'role', 'comparator'), (None, None, 'outcome_kind', 'continuous'),
               ('timing', None, 'unit', 'month'), ('timing', None, 'from', 'end_of_treatment'),
               ('timing', None, 'from_other', 'first dose'), ('quantities', 0, 'unit', 'g'),
               ('quantities', 0, 'subject', 'placebo'), ('quantities', 0, 'statistic', 'mean')]
    for part, index, name, new in changes:
        changed = copy.deepcopy(graph)
        target = changed['study_results'][0]['outcome_result']
        target = target if part is None else target[part] if index is None else target[part][index]
        target[name] = new
        assert study_editions.digest(study_editions.contents(changed, {})) != base, name
    older = copy.deepcopy(graph)
    recorded = older['study_results'][0]['outcome_result']
    for name in ('outcome_kind', 'timing', 'quantities'):
        recorded.pop(name)
    for group in recorded['groups']:
        group.pop('role')
        group.pop('events')
    details = study_editions._details(older['study_results'][0], {}, {})
    assert not any(key.startswith(('outcome kind', 'timing', 'quantity')) or key.endswith(' role') for key in details)


def test_a_shared_time_point_is_each_results_own_and_all_must_agree():
    from canary.claim_envelopes import _shared_outcomes
    def bound_(text):
        return {'value': text, 'paragraph_ids': ['p']}
    def result_(identifier, words=None, weeks=None):
        recorded = {'time_point': bound_(words) if words else None}
        if weeks:
            recorded['timing'] = {'value': bound_(weeks), 'unit': 'week', 'from': 'randomization', 'from_other': None}
        return {'id': identifier, 'study_id': 'S' + identifier, 'outcome': {'name': 'Eradication'}, 'outcome_result': recorded}
    typed = {'value': {'decimal': '12'}, 'unit': 'week', 'from': 'randomization'}
    unknown = {'state': 'unknown', 'note': 'No single time point for the shared outcome.'}
    planned = [{'name': 'Eradication', 'time_point': '12 weeks'}]
    def shared(protocol, *results):
        return _shared_outcomes(protocol, list(results))[0]['eradication']['time_point']
    assert shared(planned, result_('1', '12 weeks', '12'), result_('2', '12 weeks', '12')) == typed
    assert shared([], result_('1', None, '12'), result_('2', None, '12')) == typed
    assert shared(planned, result_('1', '12 weeks'), result_('2', '12 weeks')) == '12 weeks'
    assert shared(planned, result_('1', '12 weeks', '12'), result_('2', '12 weeks')) == unknown
    assert shared([], result_('1', None, '26'), result_('2', '12 weeks')) == unknown
    assert shared([*planned, {'name': 'Eradication', 'time_point': '6 weeks'}], result_('1', '12 weeks', '12')) == unknown
    assert shared(planned, result_('1', None)) == unknown
    assert shared(planned) == '12 weeks'


def test_a_power_of_ten_beyond_any_measure_is_a_study_issue():
    dose = {'kind': 'dose', 'subject': None, 'statistic': None, 'value': value('1e1000000', 'R1-p1'), 'low': None,
            'high': None, 'unit': 'CFU', 'analysis_population': None}
    assert issues(recorded(quantities=[dose])) == [('value_not_a_number', 'outcome_result/quantities/1/value')]


def test_the_unlinked_check_finds_a_total_written_after_the_count():
    from canary.claim_checks import numbers_written
    group = {'group_id': 'G1', 'value': value('77.1', 'p'), 'denominator': value('35', 'p')}
    found = {'fields': {}, 'outcome_result': {'groups': [group]}}
    assert numbers_written('Eradication was 77.1% (27/35) with the synbiotic.', found, alone=False) == ['77.1% of 35']
    assert numbers_written('Of 35 patients, 77.1% cleared it.', found, alone=False) == ['77.1% of 35']
    assert numbers_written('Eradication was 77.1%. Thirty-five were lost; 35 more joined.', found, alone=False) == []


def test_a_decimal_point_does_not_end_the_clause_the_unlinked_check_reads():
    from canary.claim_checks import numbers_written
    group = {'group_id': 'G1', 'value': value('77.1', 'p'), 'denominator': value('35', 'p')}
    found = {'fields': {}, 'outcome_result': {'groups': [group]}}
    assert numbers_written('Of 35 patients (RR 1.31), 77.1% cleared it.', found, alone=False) == ['77.1% of 35']


def test_a_fractional_group_total_is_listed_and_not_sent(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    from test_envelope_text import from_fields, recorded_groups
    group = dict(recorded()['groups'][0], denominator=value('35.5', 'R1-p1'))
    assert issues(recorded(groups=[group])) == [('total_not_a_count', 'G1')]
    rows = recorded_groups(('G1', 'intervention', '77.1', '27', '35.5'), ('G2', 'comparator', '58.8', '20', '34'))
    found = from_fields(rows=rows)
    assert {'kind': 'total_not_a_count', 'study_result_id': 'R1', 'group_id': 'G1', 'total': '35.5'} in found['issues']
    assert 'total' not in found['envelope']['assertion']['value']['groups'][0]
    run_dashboard(tmp_path, {}, r"""
assert.match(envelopeIssue({kind:'total_not_a_count',group_id:'G1',total:'35.5'}),/Recorded total 35.5 of group G1 is not a whole count/);
assert.match(envelopeIssue({kind:'no_single_observed_sample_size',quantity:1}),/Each sample size stays with its study result/);
assert.match(studyIssueText({kind:'total_not_a_count',study_result_id:'R1',group_id:'G1',total:'35.5'}),/records group G1’s total as 35.5/);
""")


def test_a_proportion_its_counts_cannot_give_is_a_study_issue_and_a_correction_warning(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    from test_value_corrections import HELD, correction, payload
    def shares(outcome, unit='%'):
        found = study_table.result_issues([result(outcome_result=outcome, fields={'units': value(unit, 'R1-p1')})],
                                          [study()], versions=VERSIONS, passages=PASSAGES)
        return [(i['kind'], i.get('group_id')) for i in found if i['kind'] == 'proportion_disagrees_with_counts']
    assert shares(recorded()) == []
    wrong = dict(recorded()['groups'][0], value=value('87.1', 'R1-p1'))
    assert shares(recorded(groups=[wrong])) == [('proportion_disagrees_with_counts', 'G1')]
    assert shares(recorded(groups=[wrong]), 'per 100 person-years') == []
    assert shares(recorded(groups=[wrong]), 'N') == []
    fraction = dict(recorded()['groups'][0], value=value('0.8', 'R1-p1'))
    assert shares(recorded(groups=[fraction]), 'proportion') == []
    assert shares(recorded(outcome_kind=None, groups=[wrong]), 'participants') == []
    unchanged = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    sent = payload()
    sent['study_results'][0]['outcome_result'].update(outcome_kind='binary', timing=None, quantities=[])
    sent['study_results'][0]['outcome_result']['groups'][0].update(
        role='intervention', events=value('27', 'R1-p1'), value=value('79.4', 'R1-p1'), denominator=value('34', 'R1-p1'))
    corrected, _ = value_corrections.apply(sent, correction('value:result:SR1/outcome_result/groups/0/events',
                                                            value('20', 'R1-p2'), unchanged), HELD)
    found = study_table.result_issues(corrected['study_results'], corrected['studies'], versions=None, passages={})
    assert {'kind': 'proportion_disagrees_with_counts', 'study_result_id': 'SR1', 'study_id': 'S1', 'group_id': 'G1',
            'events': '20', 'total': '34', 'proportion': '79.4'} in found
    run_dashboard(tmp_path, {}, r"""
assert.match(studyIssueText({kind:'proportion_disagrees_with_counts',study_result_id:'R1',group_id:'G1',events:'20',total:'34',proportion:'79.4'}),/records 20 of 34 in group G1, which does not give its recorded proportion of 79.4/);
""")


def test_the_dashboard_words_the_claims_recorded_quantities_and_their_issues(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r"""
assert.match(envelopeIssue({kind:'scope_strengthened',quantity:1,quantity_kind:'age',subject:null,asserted:['3','18'],observed:['6','16'],unit:'years'}),/asserts age 3 to 18 years, beyond the 6 to 16 its study results observed; the scope is strengthened/);
assert.match(envelopeIssue({kind:'asserted_quantity_not_observed',quantity:3,quantity_kind:'dose',subject:'inulin',asserted:['1200'],unit:'mg'}),/asserts dose of inulin 1200 mg, which no linked study result observes/);
assert.match(envelopeIssue({kind:'asserted_quantity_malformed',quantity:2,quantity_kind:'age',fields:['words']}),/recorded quantity 2 words cannot be read or are not in the statement, so it is not sent/);
assert.match(envelopeIssue({kind:'asserted_time_point_malformed',fields:['unit']}),/recorded time point unit cannot be read/);
assert.match(envelopeIssue({kind:'time_point_not_in_result',value:'12',unit:'week',from:'randomization'}),/outcome at 12 week from randomization, which no linked study result records/);
assert.match(envelopeIssue({kind:'text_disagrees_with_field',where:'asserted_quantities',quantity:'dose',text:['900'],field:'no recorded quantity'}),/writes dose 900, which none of the claim’s recorded quantities holds/);
assert.match(envelopeIssue({kind:'asserted_quantity_malformed',quantity:null,fields:'x'}),/recorded quantities are not a list, so the statement’s text is read instead/);
""")
