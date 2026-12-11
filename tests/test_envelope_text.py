from test_claim_envelopes import ASSERTION, bound, built, claim, result, study

from canary import claim_envelopes as envelopes
from canary import envelope_text

STATEMENT = ('In children aged 6–16 years, inulin 900 mg daily for 14 days with triple therapy gave eradication in '
             '27/35 versus 20/34 children 4–6 weeks after treatment (p = 0.16).')
SYNBIOTIC = 'Inulin 900 mg daily for 14 days with triple therapy'
CONTROL = 'Triple therapy alone'


def groups(*rows):
    return [{'group_id': g, 'value': bound(v), 'standard_deviation': None, 'denominator': bound(n)} for g, v, n in rows]


def compared(statement=STATEMENT, *, synbiotic=SYNBIOTIC, control=CONTROL, rows=None, qualitative='Authors report p = 0.16.',
             units='%', population='Children aged 6–16 years', time='4–6 weeks after treatment'):
    found = result(estimate=dict(bound('1.31'), origin='calculated'), groups=rows or groups(('G1', '77.1', '35'), ('G2', '58.8', '34')),
                   qualitative=bound(qualitative), time_point=bound(time),
                   precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('0.94'), 'high': bound('1.83')})
    found['fields'].update(intervention=bound(SYNBIOTIC), comparator=bound(CONTROL), units=bound(units))
    described = study(groups=[{'id': 'G1', 'description': bound(synbiotic)}, {'id': 'G2', 'description': bound(control)}])
    described['characteristics']['population'] = bound(population)
    rows, _ = built({'claims': [claim(text=statement, assertion=ASSERTION)], 'study_results': [found], 'studies': [described]})
    return rows[0]


def span(text, written, after=0):
    start = STATEMENT.index(written, after)
    return {'start': start, 'end': start + len(written), 'text': written}


def test_a_calculated_ratio_the_claim_does_not_state_gives_way_to_the_groups_it_states():
    row = compared()
    assertion = row['envelope']['assertion']
    assert assertion['value'] == {'type': 'group_comparison', 'outcome_kind': 'binary', 'groups': [
        {'role': 'intervention', 'events': {'decimal': '27', 'span': span(STATEMENT, '27')},
         'total': {'decimal': '35', 'span': span(STATEMENT, '35')}},
        {'role': 'comparator', 'events': {'decimal': '20', 'span': span(STATEMENT, '20/') | {'end': span(STATEMENT, '20/')['end'] - 1, 'text': '20'}},
         'total': {'decimal': '34', 'span': span(STATEMENT, '34')}}]}
    assert assertion['uncertainty'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': '1.31'} in row['issues']
    assert row['origins']['/assertion/value/groups/0/events'] == envelope_text.TEXT


def test_a_proportion_is_kept_only_as_the_result_records_it_and_events_only_when_they_give_it():
    text = 'Eradication was 27/33 (81.8%) with the synbiotic versus 20/31 (64.5%) without.'
    row = compared(text, rows=groups(('G1', '81.8', '33'), ('G2', '64.5', '31')))
    first, second = row['envelope']['assertion']['value']['groups']
    assert [first['events']['decimal'], first['total']['decimal'], first['proportion']['decimal']] == ['27', '33', '81.8']
    assert [second['events']['decimal'], second['proportion']['span']['text']] == ['20', '64.5']
    assert row['envelope']['assertion']['value']['proportion_scale'] == 'percent'
    wrong = compared('Eradication was 26/33 (81.8%) with the synbiotic versus 20/31 (64.5%) without.',
                     rows=groups(('G1', '81.8', '33'), ('G2', '64.5', '31')))
    first, _ = wrong['envelope']['assertion']['value']['groups']
    assert 'events' not in first and first['total']['decimal'] == '33'
    assert '26' not in str(wrong['envelope']['assertion'])


def test_a_role_is_stated_only_when_a_description_matches_the_arm_text_exactly():
    row = compared(synbiotic=SYNBIOTIC + '.')
    first, second = row['envelope']['assertion']['value']['groups']
    assert first['role'] == {'state': 'unknown', 'note': envelope_text.NO_ROLE} and second['role'] == 'comparator'


def test_groups_in_an_unstated_unit_are_not_compared():
    row = compared(units='participants')
    assert row['envelope']['assertion']['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert {'kind': 'group_scale_unknown', 'study_result_id': 'R1', 'unit': 'participants'} in row['issues']


def test_a_p_value_is_sent_only_when_the_result_records_the_same():
    row = compared()
    assert row['envelope']['assertion']['test'] == {'comparison': '=', 'value': {'decimal': '0.16', 'span': span(STATEMENT, '0.16')}}
    assert row['origins']['/assertion/test/value'] == envelope_text.TEXT
    row = compared(qualitative='Authors report p = 0.19.')
    assert row['envelope']['assertion']['test'] == {'state': 'unknown', 'note': envelope_text.UNCHECKED}
    assert {'kind': 'test_not_in_result', 'comparison': '=', 'decimal': '0.16'} in row['issues']
    row = compared(STATEMENT.replace('p = 0.16', 'p < 0.05'), qualitative='Significant, p<.05.')
    assert row['envelope']['assertion']['test']['comparison'] == '<'


def test_each_dose_duration_and_age_the_statement_writes_is_kept_only_when_a_result_writes_it():
    row = compared()
    observed = row['envelope']['scope']['observed']['quantities']
    assert {'kind': 'dose', 'value': {'decimal': '900'}, 'unit': 'mg'} in observed
    asserted = row['envelope']['scope']['asserted']['quantities']
    assert asserted == [
        {'kind': 'age', 'low': {'decimal': '6', 'span': span(STATEMENT, '6')}, 'high': {'decimal': '16', 'span': span(STATEMENT, '16')},
         'unit': 'years'},
        {'kind': 'dose', 'value': {'decimal': '900', 'span': span(STATEMENT, '900')}, 'unit': 'mg'},
        {'kind': 'duration', 'value': {'decimal': '14', 'span': span(STATEMENT, '14')}, 'unit': 'days'},
        {'kind': 'duration', 'low': {'decimal': '4', 'span': span(STATEMENT, '4–') | {'end': span(STATEMENT, '4–')['end'] - 1, 'text': '4'}},
         'high': {'decimal': '6', 'span': span(STATEMENT, '6 weeks') | {'end': span(STATEMENT, '6 weeks')['start'] + 1, 'text': '6'}},
         'unit': 'weeks'}]
    assert all(row['origins'][p] == envelope_text.TEXT for p in row['origins'] if p.startswith('/scope/'))
    row = compared(population='Children')
    age = row['envelope']['scope']['asserted']['quantities'][0]
    assert age == {'kind': 'age', 'low': {'state': 'unknown', 'note': envelope_text.UNCHECKED},
                   'high': {'state': 'unknown', 'note': envelope_text.UNCHECKED}, 'unit': 'years'}
    assert {'kind': 'quantity_not_in_result', 'quantity': 'age', 'decimals': ['6', '16']} in row['issues']


def test_a_claim_on_no_result_sends_nothing_read_from_its_words():
    rows, _ = built({'claims': [claim(text='Methods give amoxicillin for 7 days versus 14 days (p = 0.01).', study_result_ids=[])]})
    envelope = rows[0]['envelope']
    assert envelope['assertion']['test'] == {'state': 'unknown', 'note': envelope_text.NO_SINGLE_RESULT}
    assert '/assertion/test' not in rows[0]['origins']
    assert [q['value'] for q in envelope['scope']['asserted']['quantities']] == [
        {'state': 'unknown', 'note': envelope_text.UNCHECKED}] * 2


def test_numbers_from_result_fields_are_marked_as_such():
    rows, _ = built({'claims': [claim(text='Eradication was 1.22 times as likely.')]})
    assert rows[0]['origins']['/assertion/value/number'] == envelope_text.FIELD


def test_a_number_written_with_a_power_of_ten_is_written_out_and_tied_to_its_words():
    found = envelope_text.quantities('B. lactis 5 × 10^9 CFU daily', spans=True)
    assert found == [{'kind': 'dose', 'value': {'decimal': '5000000000', 'span': {'start': 10, 'end': 18, 'text': '5 × 10^9'}},
                      'unit': 'CFU'}]
    statement = 'B. lactis 5 × 10^9 CFU daily'
    assert envelopes.check_span(statement, found[0]['value'])
    for written, decimal, ok in (('5×10⁹', '5000000000', True), ('2.5e3', '2500', True), ('1.5 × 10^-3', '0.0015', True),
                                 ('5 × 10^9', '500000000', False), ('5 × 10^9', '59', False)):
        text = f'Dose {written} CFU.'
        span = {'start': 5, 'end': 5 + len(written), 'text': written}
        assert envelopes.check_span(text, {'decimal': decimal, 'span': span}) is ok, written


def test_a_dash_after_a_word_or_number_joins_rather_than_negates():
    for text, start in (('at week-6 after', 8), ('aged 6–16 years', 7)):
        written = text[start:].split()[0]
        assert envelopes.check_span(text, {'decimal': written, 'span': {'start': start, 'end': start + len(written), 'text': written}})
    assert not envelopes.check_span('fell by -6 points', {'decimal': '6', 'span': {'start': 9, 'end': 10, 'text': '6'}})


def test_a_zero_padded_number_is_not_read_and_does_not_stop_the_reader():
    assert envelope_text.quantities('for 07 days and week 01', spans=True) == []


def test_the_event_count_is_the_one_the_statement_writes_among_those_that_round_to_the_proportion():
    count, [found] = envelope_text._events('Eradication was 33% (330/1000).', '33', '1000')
    assert count == '330' and found.group(0) == '330/1000'
    assert envelope_text._events('Eradication was 33% (326/1000) and (334/1000).', '33', '1000') == (None, [])
    assert envelope_text._events('Eradication was 33% of 1000.', '33', '1000') == (None, [])


def test_a_test_in_a_claim_on_several_results_is_not_said_to_be_missing_from_a_result():
    issues = []
    found = envelope_text.test('Both trials favoured it (p = 0.01).', None, issues)
    assert found == {'state': 'unknown', 'note': envelope_text.NO_SINGLE_RESULT}
    assert [i['kind'] for i in issues] == ['test_without_one_result']


def test_a_number_inside_a_grouped_number_is_not_stated_and_halves_round_up():
    assert envelope_text.places('Of 1,120 adults', '120') == [] and envelope_text.places('Of 1,120 adults', '1') == []
    assert envelope_text._events('Cured in 13% (1/8).', '13', '8')[0] == '1'
    assert envelope_text._events('Cured in 63% (5/8).', '63', '8')[0] == '5'
    assert envelope_text._events('Cured in 62% (5/8).', '62', '8') == (None, [])


def test_a_week_number_is_a_time_point_not_a_duration_and_a_dose_names_no_guessed_subject():
    assert envelope_text.quantities('measured at week 12', spans=True) == []
    [dose] = envelope_text.quantities('Patients received 900 mg daily', spans=True)
    assert 'subject' not in dose


def test_a_group_number_is_not_read_from_a_dose_duration_or_age_and_a_grouped_mantissa_is_read():
    assert envelope_text._stated('After 12 weeks, the mean was higher with A.', '12') is None
    assert envelope_text._stated('After 12 weeks, the mean was 12 with A.', '12')['span']['start'] == 29
    [dose] = envelope_text.quantities('B. lactis 1,000 x 10^6 CFU daily', spans=True)
    assert dose['value']['decimal'] == '1000000000'


def test_every_power_of_ten_form_of_a_dose_is_read_and_its_exponent_is_never_a_dose():
    for written in ('5e9', '5×10⁹', '5 × 10^9', '5 x 10^ 9'):
        [dose] = envelope_text.quantities(f'Dose {written} CFU daily', spans=True)
        assert dose['value']['decimal'] == '5000000000' and dose['value']['span']['text'] == written


def test_a_value_written_with_a_power_of_ten_a_bare_point_or_a_grouped_mantissa_is_kept_anchored_and_measured(tmp_path):
    from canary import measurement
    for statement, decimal, words, row in (('Counts reached 5 × 10^9 overall.', '5000000000', '5 × 10^9', 'C1/5/1'),
                                           ('The ratio was 1.5 × 10^-3.', '0.0015', '1.5 × 10^-3', 'C1/1.5/1'),
                                           ('The difference held (p = .03).', '0.03', '.03', 'C1/.03/1'),
                                           ('Patients took 1,000 x 10^6 daily.', '1000000000', '1,000 x 10^6', 'C1/1,000/1'),
                                           ('The mean fell by −.03 units.', '-0.03', '−.03', 'C1/.03/1')):
        envelope = {'assertion': {'value': {'type': 'quantitative', 'number': {'decimal': decimal}}}}
        issues = []
        envelopes.stated_only(statement, envelope['assertion'], issues)
        counted = envelopes.anchor(statement, envelope, issues)
        assert issues == [] and counted == {'values': 1, 'anchored': 1}, statement
        assert envelope['assertion']['value']['number']['span']['text'] == words
        joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': envelope,
                                               'origins': {}}]}, tmp_path, None)
        assert {r['id']: r['anchor'] is not None for r in joined['rows']}[row], statement


def test_a_value_is_not_kept_from_words_of_the_other_sign():
    for statement, decimal in (('The mean fell by −.03 units.', '0.03'), ('The mean fell by −5 × 10^9 units.', '5000000000'),
                               ('The mean rose by 5 × 10^9 units.', '-5000000000')):
        assertion = {'value': {'type': 'quantitative', 'number': {'decimal': decimal}}}
        issues = []
        envelopes.stated_only(statement, assertion, issues)
        assert assertion['value'] == envelopes.unstated('unreported', envelopes.NOT_STATED), statement


def test_a_p_value_written_with_a_power_of_ten_is_read_whole():
    for statement, held, decimal in (('Effect held (p = 2.3e-5).', 'p = 2.3e-5', '0.000023'),
                                     ('Effect held (p < 1 × 10^-4).', 'p < 0.0001', '0.0001'),
                                     ('Effect held (p = .03).', 'p = .03', '0.03')):
        issues = []
        found = envelope_text.test(statement, {'outcome_result': {'qualitative': held}}, issues)
        assert issues == [] and found['value']['decimal'] == decimal, statement
        assert envelopes.check_span(statement, found['value'])
    issues = []
    found = envelope_text.test('Effect held (p = 2.3e-5).', {'outcome_result': {'qualitative': 'p = 2.3'}}, issues)
    assert 'state' in found and issues[0]['kind'] == 'test_not_in_result'
