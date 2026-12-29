import jsonschema
import pytest
from test_claim_envelopes import ASSERTION, SCOPE, bound, built, claim, result, statistics, study, synthesis_graph

from canary import claim_envelopes as envelopes
from canary import envelope_text

STATEMENT = ('In children aged 6–16 years, inulin 900 mg daily for 14 days with triple therapy gave eradication in '
             '27/35 versus 20/34 children 4–6 weeks after treatment (p = 0.16).')
SYNBIOTIC = 'Inulin 900 mg daily for 14 days with triple therapy'
CONTROL = 'Triple therapy alone'


QUALITATIVE = 'Authors report p = 0.16; the table gives each risk ratio with its 95% CI.'


def groups(*rows):
    return [{'group_id': g, 'value': bound(v), 'standard_deviation': None, 'denominator': bound(n)} for g, v, n in rows]


def quantity_words(statement, recorded=None, time_point=None):
    pieces = [q['words'] for q in [*(recorded or []), time_point]
              if isinstance(q, dict) and isinstance(q.get('words'), str)]
    for row in envelope_text.quantities(statement, spans=True):
        ends = [row[k]['span'] for k in ('value', 'low', 'high') if isinstance(row.get(k), dict) and 'span' in row[k]]
        if ends:
            last = envelopes.unit_words(statement, max(e['end'] for e in ends))[0]
            pieces.append(statement[min(e['start'] for e in ends):last])
    return '; '.join(pieces)


def compared(statement=STATEMENT, *, synbiotic=SYNBIOTIC, control=CONTROL, rows=None, qualitative=QUALITATIVE,
             units='%', population='Children aged 6–16 years', time='4–6 weeks after treatment', recorded=None,
             assertion=ASSERTION, graph=None, scope=None):
    found = result(estimate=dict(bound('1.31'), origin='calculated'), groups=rows or groups(('G1', '77.1', '35'), ('G2', '58.8', '34')),
                   qualitative=bound(qualitative, 'W1-p8'), time_point=bound(time),
                   precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('0.94'), 'high': bound('1.83')})
    found['outcome_result'].update(recorded or {})
    found['fields'].update(intervention=bound(SYNBIOTIC), comparator=bound(CONTROL), setup=bound('Children', 'W1-p5'),
                           units=bound(units))
    described = study(groups=[{'id': 'G1', 'description': bound(synbiotic)}, {'id': 'G2', 'description': bound(control)}])
    described['characteristics']['population'] = bound(population)
    scoped = {'asserted_scope': scope} if scope is not None else {}
    rows, _ = built({'claims': [claim(text=statement, assertion=assertion, **scoped)], 'study_results': [found],
                     'studies': [described],
                     **(graph or {})},
                    passage_text={'W1-p5': quantity_words(statement, recorded=(scope or {}).get('quantities')),
                                  'W1-p8': 'Table 2.'})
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


@pytest.mark.parametrize('written, held, comparison', [
    ('p > 0.05', 'No difference, p>0.05.', '>'), ('p ≤ 0.001', 'Reported p ≤ 0.001.', '≤'),
    ('p ≥ 0.2', 'p ≥ 0.2 for all arms.', '≥'), ('p <= 0.01', 'Significant, p ≤ 0.01.', '≤'),
    ('P >= 0.5', 'Authors report p>=0.5.', '≥')])
def test_a_p_value_may_be_compared_by_greater_than_or_either_bound(written, held, comparison):
    statement = STATEMENT.replace('p = 0.16', written)
    row = compared(statement, qualitative=held)
    test = row['envelope']['assertion']['test']
    assert test['comparison'] == comparison and test['value']['span']['text'] == written.split()[-1]
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))


def test_a_p_value_bound_the_other_way_in_the_result_is_not_sent():
    row = compared(STATEMENT.replace('p = 0.16', 'p > 0.05'), qualitative='Significant, p < 0.05.')
    assert row['envelope']['assertion']['test'] == {'state': 'unknown', 'note': envelope_text.UNCHECKED}
    assert {'kind': 'test_not_in_result', 'comparison': '>', 'decimal': '0.05'} in row['issues']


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


def test_a_value_written_with_a_power_of_ten_or_a_grouped_mantissa_is_kept_anchored_and_measured(tmp_path):
    from canary import measurement
    for statement, decimal, words, row in (('Counts reached 5 × 10^9 overall.', '5000000000', '5 × 10^9', 'C1/5/1'),
                                           ('The ratio was 1.5 × 10^-3.', '0.0015', '1.5 × 10^-3', 'C1/1.5/1'),
                                           ('Patients took 1,000 x 10^6 daily.', '1000000000', '1,000 x 10^6', 'C1/1,000/1')):
        envelope = {'assertion': {'value': {'type': 'quantitative', 'number': {'decimal': decimal}}}}
        issues = []
        envelopes.stated_only(statement, envelope['assertion'], issues)
        counted = envelopes.anchor(statement, envelope, issues)
        assert issues == [] and counted == {'values': 1, 'anchored': 1}, statement
        assert envelope['assertion']['value']['number']['span']['text'] == words
        joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': envelope,
                                               'origins': {}}]}, tmp_path, None)
        assert {r['id']: r['anchor'] is not None for r in joined['rows']}[row], statement


def test_a_value_written_with_a_bare_point_is_kept_with_its_span():
    for statement, decimal, text in (('The difference held (p = .03).', '0.03', '.03'),
                                     ('The mean fell by −.03 units.', '-0.03', '−.03')):
        envelope = {'assertion': {'value': {'type': 'quantitative', 'number': {'decimal': decimal}}}}
        issues = []
        envelopes.stated_only(statement, envelope['assertion'], issues)
        counted = envelopes.anchor(statement, envelope, issues)
        start = statement.index(text)
        assert envelope['assertion']['value']['number'] == {
            'decimal': decimal, 'span': {'start': start, 'end': start + len(text), 'text': text}}, statement
        assert issues == []
        assert counted == {'values': 1, 'anchored': 1}, statement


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
        assert envelopes.check_span(statement, found['value']), statement
    issues = []
    found = envelope_text.test('Effect held (p = 2.3e-5).', {'outcome_result': {'qualitative': 'p = 2.3'}}, issues)
    assert 'state' in found and issues[0]['kind'] == 'test_not_in_result'


def recorded_groups(*rows):
    return [{'group_id': g, 'role': role, 'value': bound(v), 'events': bound(e) if e else None, 'standard_deviation': None,
             'denominator': bound(n)} for g, role, v, e, n in rows]


def from_fields(statement=STATEMENT, *, rows=None, kind='binary', quantities=(), timing=None, units='%', older=False,
                **changes):
    found = result(estimate=dict(bound('1.31'), origin='calculated'), outcome_kind=kind, quantities=list(quantities),
                   groups=rows or recorded_groups(('G1', 'intervention', '77.1', '27', '35'),
                                                  ('G2', 'comparator', '58.8', '20', '34')),
                   qualitative=bound('Authors report p = 0.16.'), time_point=bound('4–6 weeks after treatment'),
                   timing=timing, **changes)
    found['fields'].update(intervention=bound('Synbiotic'), comparator=bound('Control'),
                           setup=bound('Children', 'W1-p5'), units=bound(units))
    if older:
        for name in ('outcome_kind', 'timing', 'quantities'):
            found['outcome_result'].pop(name)
    described = study(groups=[{'id': 'G1', 'description': bound('Arm A')}, {'id': 'G2', 'description': bound('Arm B')}])
    described['characteristics']['population'] = bound('Children aged 6–16 years')
    rows_built, _ = built({'claims': [claim(text=statement, assertion=ASSERTION)], 'study_results': [found],
                           'studies': [described]}, passage_text={'W1-p5': quantity_words(statement)})
    return rows_built[0]


def quantity(kind, unit, value=None, low=None, high=None, **extra):
    return {'kind': kind, 'subject': extra.get('subject'), 'statistic': extra.get('statistic'),
            'value': bound(value) if value else None, 'low': bound(low) if low else None,
            'high': bound(high) if high else None, 'unit': unit, 'analysis_population': extra.get('population')}


def test_a_binary_comparison_takes_its_roles_events_and_totals_from_the_recorded_groups():
    row = from_fields()
    value = row['envelope']['assertion']['value']
    assert value['outcome_kind'] == 'binary'
    assert [(g['role'], g['events']['decimal'], g['total']['decimal']) for g in value['groups']] == [
        ('intervention', '27', '35'), ('comparator', '20', '34')]
    assert all(g['events']['span']['text'] == g['events']['decimal'] for g in value['groups'])
    assert {path: origin for path, origin in row['origins'].items() if '/groups/' in path} == {
        f'/assertion/value/groups/{i}/{name}': envelope_text.FIELD for i in (0, 1) for name in ('events', 'total')}


def test_a_continuous_comparison_takes_its_means_sds_and_sizes_from_the_recorded_groups():
    rows = [{'group_id': g, 'role': role, 'value': bound(m), 'events': None, 'standard_deviation': bound(s),
             'denominator': bound(n)} for g, role, m, s, n in (('G1', 'intervention', '12.4', '3.1', '40'),
                                                               ('G2', 'comparator', '10.2', '2.9', '38'))]
    row = from_fields('Scores were 12.4 (SD 3.1, n = 40) versus 10.2 (SD 2.9, n = 38).', rows=rows, kind='continuous',
                      units='points')
    value = row['envelope']['assertion']['value']
    assert value['outcome_kind'] == 'continuous'
    assert [(g['mean']['decimal'], g['sd']['decimal'], g['size']['decimal']) for g in value['groups']] == [
        ('12.4', '3.1', '40'), ('10.2', '2.9', '38')]
    assert {v for p, v in row['origins'].items() if '/groups/' in p} == {envelope_text.FIELD}


def test_an_unstated_or_unmatched_role_stays_unstated():
    rows = recorded_groups(('G1', 'unstated', '77.1', '27', '35'), ('G2', None, '58.8', '20', '34'))
    first, second = from_fields(rows=rows)['envelope']['assertion']['value']['groups']
    assert first['role'] == {'state': 'unreported', 'note': envelope_text.ROLE_UNREPORTED}
    assert second['role'] == {'state': 'unknown', 'note': envelope_text.NO_ROLE}


def test_an_unreported_event_count_is_not_filled_from_the_statement_and_the_disagreement_is_listed():
    rows = recorded_groups(('G1', 'intervention', '77.1', None, '35'), ('G2', 'comparator', '58.8', '20', '34'))
    rows[0]['events'] = {'state': 'measured_not_reported', 'basis': 'Only percentages given.', 'paragraph_ids': []}
    row = from_fields(rows=rows)
    first = row['envelope']['assertion']['value']['groups'][0]
    assert 'events' not in first and first['total']['decimal'] == '35'
    assert {'kind': 'text_disagrees_with_field', 'where': 'events', 'study_result_id': 'R1', 'group_id': 'G1',
            'field': 'measured_not_reported', 'text': '27'} in row['issues']


def test_a_statement_number_that_disagrees_with_a_recorded_field_is_listed_and_never_preferred():
    rows = recorded_groups(('G1', 'intervention', '77.1', '26', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    row = from_fields(rows=rows)
    first = row['envelope']['assertion']['value']['groups'][0]
    assert 'events' not in first or first['events']['decimal'] != '27'
    assert '27' not in str(row['envelope']['assertion']['value'])
    assert {'kind': 'text_disagrees_with_field', 'where': 'events', 'study_result_id': 'R1', 'group_id': 'G1',
            'field': '26', 'text': '27'} in row['issues']
    described = from_fields(rows=recorded_groups(('G1', 'comparator', '77.1', '27', '35'),
                                                 ('G2', 'intervention', '58.8', '20', '34')))
    assert described['envelope']['assertion']['value']['groups'][0]['role'] == 'comparator'


def test_scope_quantities_come_from_the_recorded_rows_with_ranges_sizes_and_populations():
    recorded = [quantity('duration', 'days', '14', subject='inulin'), quantity('dose', 'mg', '900', subject='inulin'),
                quantity('age', 'years', low='6', high='16'),
                quantity('sample_size', 'participants', '69', population='intention_to_treat')]
    row = from_fields(quantities=recorded)
    observed = row['envelope']['scope']['observed']['quantities']
    assert observed[:4] == [
        {'kind': 'duration', 'subject': 'inulin', 'value': {'decimal': '14'}, 'unit': 'days'},
        {'kind': 'dose', 'subject': 'inulin', 'value': {'decimal': '900'}, 'unit': 'mg'},
        {'kind': 'age', 'low': {'decimal': '6'}, 'high': {'decimal': '16'}, 'unit': 'years'},
        {'kind': 'sample_size', 'value': {'decimal': '69'}, 'unit': 'participants',
         'analysis_population': 'intention_to_treat'}]
    asserted = row['envelope']['scope']['asserted']['quantities']
    assert [(q['kind'], q.get('subject')) for q in asserted] == [('age', None), ('dose', 'inulin'), ('duration', 'inulin'),
                                                                 ('duration', None)]
    assert asserted[-1]['low']['span'] == span(STATEMENT, '4', STATEMENT.index('4–6')) and asserted[-1]['unit'] == 'weeks'
    timed = f'/scope/asserted/quantities/{len(asserted) - 1}'
    assert {v for p, v in row['origins'].items() if p.startswith('/scope/') and not p.startswith(timed)} == {envelope_text.FIELD}
    assert {v for p, v in row['origins'].items() if p.startswith(timed)} == {envelope_text.TEXT}


def test_the_text_reader_adds_only_a_kind_no_result_records_and_lists_one_that_disagrees():
    row = from_fields(quantities=[quantity('duration', 'days', '7', subject='amoxicillin')])
    observed = row['envelope']['scope']['observed']['quantities']
    assert [q['kind'] for q in observed] == ['duration', 'age']
    assert row['origins']['/scope/observed/quantities/0/value'] == envelope_text.FIELD
    assert row['origins']['/scope/observed/quantities/1/low'] == envelope_text.TEXT
    assert any(i['kind'] == 'quantity_not_in_result' and i['quantity'] == 'duration' for i in row['issues'])
    bad = from_fields(quantities=[quantity('sample_size', 'participants', '40.5'), quantity('dose', 'mg', 'about 900')])
    assert [i['quantity'] for i in bad['issues'] if i['kind'] == 'quantity_not_decimal'] == [1, 2]


def test_the_time_point_is_typed_from_the_recorded_timing_and_kept_in_words_without_it():
    timing = {'value': bound('6'), 'unit': 'week', 'from': 'end_of_treatment', 'from_other': None}
    row = from_fields(timing=timing)
    assert row['envelope']['outcome']['time_point'] == {'value': {'decimal': '6'}, 'unit': 'week', 'from': 'end_of_treatment'}
    assert row['origins']['/outcome/time_point/value'] == envelope_text.FIELD
    other = from_fields(timing=dict(timing, **{'from': 'other', 'from_other': 'first dose'}))
    assert other['envelope']['outcome']['time_point']['from'] == {'other': 'first dose'}
    assert from_fields()['envelope']['outcome']['time_point'] == '4–6 weeks after treatment'
    ranged = from_fields(timing=dict(timing, value=bound('4–6')))
    assert ranged['envelope']['outcome']['time_point'] == '4–6 weeks after treatment'


def test_a_typed_time_point_keeps_its_words_out_of_the_scope_durations():
    timing = {'value': bound('6'), 'unit': 'week', 'from': 'end_of_treatment', 'from_other': None}
    row = from_fields(timing=timing, quantities=[quantity('duration', 'days', '14', subject='inulin')])
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])
    assert [q['kind'] for q in row['envelope']['scope']['observed']['quantities']] == ['duration', 'age']
    untyped = from_fields(quantities=[quantity('duration', 'days', '14', subject='inulin')])
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in untyped['issues'])
    older = from_fields(older=True)
    assert [(q['kind'], older['origins'][f'/scope/observed/quantities/{i}/low']) for i, q in
            enumerate(older['envelope']['scope']['observed']['quantities'])] == [('duration', envelope_text.TEXT),
                                                                                  ('age', envelope_text.TEXT)]


def test_recorded_quantities_of_different_subjects_or_populations_are_each_kept():
    recorded = [quantity('duration', 'days', '14', subject='amoxicillin'), quantity('duration', 'days', '14', subject='inulin'),
                quantity('sample_size', 'participants', '69', population='intention_to_treat'),
                quantity('sample_size', 'participants', '69', population='per_protocol'),
                quantity('duration', 'days', '14', subject='inulin')]
    observed = from_fields(quantities=recorded)['envelope']['scope']['observed']['quantities']
    assert [(q['kind'], q.get('subject'), q.get('analysis_population')) for q in observed if q['kind'] != 'age'] == [
        ('duration', 'amoxicillin', None), ('duration', 'inulin', None), ('sample_size', None, 'intention_to_treat'),
        ('sample_size', None, 'per_protocol')]


def test_a_written_count_that_disagrees_with_recorded_events_is_listed_in_any_unit():
    rows = recorded_groups(('G1', 'intervention', '77.1', '26', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    row = from_fields(rows=rows, units='participants')
    assert {'kind': 'text_disagrees_with_field', 'where': 'events', 'study_result_id': 'R1', 'group_id': 'G1',
            'field': '26', 'text': '27'} in row['issues']
    assert '27' not in str(row['envelope']['assertion']['value'])
    bad = from_fields(quantities=[quantity('sample_size', 'participants', '40.5')])
    assert [i['quantity_kind'] for i in bad['issues'] if i['kind'] == 'quantity_not_decimal'] == ['sample_size']


def test_results_with_different_typed_time_points_still_build_an_envelope_naming_both():
    six = {'value': bound('6'), 'unit': 'week', 'from': 'end_of_treatment', 'from_other': None}
    twelve = dict(six, value=bound('12'), **{'from': 'randomization'})
    rows, _ = built({'claims': [claim(text='Eradication rose.', study_result_ids=['R1', 'R2'])],
                     'study_results': [result(timing=six), result('R2', timing=twelve), ],
                     'studies': [study()]})
    found = rows[0]['envelope']['outcome']['time_point']
    assert found['state'] == 'unknown'
    assert '6 week from end of treatment' in found['note'] and '12 week from randomization' in found['note']
    mixed, _ = built({'claims': [claim(text='Eradication rose.', study_result_ids=['R1', 'R2'])],
                      'study_results': [result(timing=six), result('R2')], 'studies': [study()]})
    assert mixed[0]['envelope'] is not None and '6 weeks' in mixed[0]['envelope']['outcome']['time_point']['note']


def test_recorded_events_that_are_not_a_plain_number_keep_the_reader_out():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27 (77%)', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    row = from_fields(rows=rows)
    first = row['envelope']['assertion']['value']['groups'][0]
    assert 'events' not in first and first['total']['decimal'] == '35'
    assert not any('/groups/0/' in path and origin == envelope_text.TEXT for path, origin in row['origins'].items())
    assert {'kind': 'value_not_decimal', 'where': 'events', 'study_result_id': 'R1', 'group_id': 'G1',
            'text': '27 (77%)'} in row['issues']


def test_a_malformed_reversed_or_unstated_quantity_is_listed_without_losing_the_envelope():
    recorded = [dict(quantity('sample_size', 'participants', '69'), analysis_population=['itt']),
                dict(quantity('dose', 'mg', '900'), subject=5, statistic={'x': 1}),
                quantity('age', 'years', low='16', high='6'),
                dict(quantity('duration', 'days'), value={'state': 'measured_not_reported', 'basis': 'Not given.',
                                                          'paragraph_ids': []}),
                quantity('sample_size', 'participants', low='60', high='70')]
    row = from_fields(quantities=recorded)
    observed = row['envelope']['scope']['observed']['quantities']
    assert observed[:3] == [{'kind': 'sample_size', 'value': {'decimal': '69'}, 'unit': 'participants'},
                            {'kind': 'dose', 'value': {'decimal': '900'}, 'unit': 'mg'},
                            {'kind': 'duration', 'value': {'state': 'unreported', 'note': 'Measured but not reported by the study.'},
                             'unit': 'days'}]
    assert [(i['kind'], i['quantity']) for i in row['issues'] if i['kind'] in ('quantity_range_reversed', 'quantity_not_decimal')] \
        == [('quantity_range_reversed', 3), ('quantity_not_decimal', 5)]


def test_an_asserted_statistic_matches_only_a_quantity_with_the_same_or_no_statistic():
    observed = [{'kind': 'age', 'statistic': 'median', 'value': {'decimal': '50'}, 'unit': 'years'}]
    found, _ = envelope_text.asserted_quantities('mean age 50 years', observed, [])
    assert found[0]['statistic'] == 'mean' and found[0]['value'] == {'state': 'unknown', 'note': envelope_text.UNCHECKED}
    for held in ('mean', None):
        same = [{k: v for k, v in dict(observed[0], statistic=held).items() if v is not None}]
        matched, _ = envelope_text.asserted_quantities('mean age 50 years', same, [])
        assert matched[0]['value']['decimal'] == '50'


def test_each_result_falls_back_to_its_own_text_for_a_kind_it_records_none_of():
    first = result(quantities=[quantity('dose', 'mg', '900')])
    second = result('R2', study='S2', quantities=[])
    second['fields']['intervention'] = bound('Inulin 500 mg daily')
    rows, _ = built({'claims': [claim(text='Inulin helped.', study_result_ids=['R1', 'R2'])],
                     'study_results': [first, second], 'studies': [study(), study('S2')]})
    row = rows[0]
    doses = [q['value']['decimal'] for q in row['envelope']['scope']['observed']['quantities'] if q['kind'] == 'dose']
    assert doses == ['900', '500']
    assert row['origins']['/scope/observed/quantities/1/value'] == envelope_text.TEXT
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])


def test_impossible_recorded_events_are_listed_and_not_sent():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27.5', '35'), ('G2', 'comparator', '58.8', '40', '34'))
    row = from_fields('Eradication was 27.5/35 versus 40/34.', rows=rows)
    groups = row['envelope']['assertion']['value']['groups']
    assert all('events' not in g for g in groups)
    kinds = {(i['kind'], i['group_id']) for i in row['issues'] if i['kind'] in ('events_not_a_count', 'events_exceed_total')}
    assert kinds == {('events_not_a_count', 'G1'), ('events_exceed_total', 'G2')}


def test_a_written_total_proportion_mean_sd_or_size_that_differs_from_the_record_is_listed():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27', '36'), ('G2', 'comparator', '58.8', '20', '34'))
    row = from_fields('Eradication was 27/35 (75.0%) versus 20/34 (58.8%).', rows=rows)
    assert {(i['where'], i['field'], i['text']) for i in row['issues'] if i['kind'] == 'text_disagrees_with_field'} == {
        ('total', '36', '35'), ('proportion', '77.1', '75.0')}
    row = from_fields('Eradication was 27/36 (77.3%) versus 20/34 (58.8%).', rows=rows)
    assert {(i['where'], i['field'], i['text']) for i in row['issues'] if i['kind'] == 'text_disagrees_with_field'} == {
        ('proportion', '77.1', '77.3')}
    means = [{'group_id': g, 'role': r, 'value': bound(m), 'events': None, 'standard_deviation': bound(s),
              'denominator': bound(n)} for g, r, m, s, n in (('G1', 'intervention', '12.4', '3.1', '40'),
                                                             ('G2', 'comparator', '10.2', '2.9', '38'))]
    row = from_fields('Scores were 12.9 (SD 3.1, n = 40) versus 10.2 (SD 2.7, n = 39).', rows=means, kind='continuous',
                      units='points')
    assert {(i['group_id'], i['where'], i['text']) for i in row['issues'] if i['kind'] == 'text_disagrees_with_field'} == {
        ('G1', 'mean', '12.9'), ('G2', 'sd', '2.7'), ('G2', 'size', '39')}


def test_a_shared_total_or_sd_alone_ties_no_written_group():
    rows = recorded_groups(('G1', 'intervention', '74.3', '26', '35'), ('G2', 'comparator', '57.1', '20', '35'))
    row = from_fields('Eradication was 27/35 versus 21/35.', rows=rows)
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])
    row = from_fields('Eradication was 27/35 (74.3%) versus 20/35.', rows=rows)
    assert [(i['group_id'], i['where'], i['text']) for i in row['issues'] if i['kind'] == 'text_disagrees_with_field'] == [
        ('G1', 'events', '27')]
    means = [{'group_id': g, 'role': r, 'value': bound(m), 'events': None, 'standard_deviation': bound('3.1'),
              'denominator': bound('40')} for g, r, m in (('G1', 'intervention', '12.4'), ('G2', 'comparator', '10.2'))]
    row = from_fields('Scores were 12.4 (SD 3.1) versus 10.2 (SD 3.1).', rows=means, kind='continuous', units='points')
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])


def test_malformed_recorded_events_are_listed_and_keep_the_reader_out():
    rows = recorded_groups(('G1', 'intervention', '77.1', None, '35'), ('G2', 'comparator', '58.8', '20', '34'))
    rows[0]['events'] = ['27']
    row = from_fields(rows=rows)
    assert 'events' not in row['envelope']['assertion']['value']['groups'][0]
    assert any(i['kind'] == 'value_not_decimal' and i['group_id'] == 'G1' for i in row['issues'])
    assert envelope_text.TEXT not in {o for p, o in row['origins'].items() if '/groups/' in p}


def test_malformed_kinds_and_group_ids_never_cost_the_envelope():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    rows[1]['group_id'] = ['G2']
    row = from_fields(rows=rows, quantities=[dict(quantity('dose', 'mg', '900'), kind=['dose']),
                                             quantity('duration', 'days', '14')])
    assert row['envelope'] is not None
    assert [q['kind'] for q in row['envelope']['scope']['observed']['quantities']][:1] == ['duration']


def test_a_baseline_count_or_mean_beside_the_result_raises_no_disagreement():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    row = from_fields('Eradication rose from 10/35 at baseline to 27/35 versus 20/34.', rows=rows)
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])
    row = from_fields('Eradication rose from 10/35 at baseline to 28/35 versus 20/34.', rows=rows)
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])
    means = [{'group_id': g, 'role': r, 'value': bound(m), 'events': None, 'standard_deviation': bound(s),
              'denominator': bound('40')} for g, r, m, s in (('G1', 'intervention', '12.4', '3.1'),
                                                             ('G2', 'comparator', '10.2', '2.9'))]
    row = from_fields('Scores fell from 15.0 (SD 3.1) at baseline to 12.4 (SD 3.1) versus 10.2 (SD 2.9).', rows=means,
                      kind='continuous', units='points')
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])


def test_an_asserted_quantity_takes_a_subject_only_the_statement_names():
    observed = [{'kind': 'duration', 'subject': 'amoxicillin', 'value': {'decimal': '14'}, 'unit': 'days'},
                {'kind': 'duration', 'subject': 'inulin', 'value': {'decimal': '14'}, 'unit': 'days'},
                {'kind': 'age', 'statistic': 'mean', 'value': {'decimal': '9'}, 'unit': 'years'}]
    named, _ = envelope_text.asserted_quantities('Inulin for 14 days.', observed, [])
    assert named[0]['subject'] == 'inulin' and 'statistic' not in named[0]
    bare, _ = envelope_text.asserted_quantities('Treatment for 14 days.', observed, [])
    assert 'subject' not in bare[0] and bare[0]['value']['decimal'] == '14'


def test_counts_with_thousands_separators_are_placed_and_compared():
    rows = recorded_groups(('G1', 'intervention', '82.8', '1027', '1240'), ('G2', 'comparator', '80.0', '992', '1240'))
    row = from_fields('Events were 1,027 of 1,240 versus 992 of 1,240.', rows=rows, units='participants')
    first = row['envelope']['assertion']['value']['groups'][0]
    assert (first['events']['span']['text'], first['total']['span']['text']) == ('1,027', '1,240')
    wrong = from_fields('Events were 1,028 of 1,240 (82.8%) versus 992 of 1,240.', rows=rows, units='participants')
    assert [(i['group_id'], i['text']) for i in wrong['issues'] if i['kind'] == 'text_disagrees_with_field'] == [
        ('G1', '1,028')]


def test_events_a_binary_result_records_as_null_are_not_filled_from_the_statement():
    rows = recorded_groups(('G1', 'intervention', '77.1', None, '35'), ('G2', 'comparator', '58.8', '20', '34'))
    row = from_fields(rows=rows)
    assert 'events' not in row['envelope']['assertion']['value']['groups'][0]
    assert {'kind': 'text_disagrees_with_field', 'where': 'events', 'study_result_id': 'R1', 'group_id': 'G1',
            'field': 'not_applicable', 'text': '27'} in row['issues']
    older = from_fields(rows=rows, older=True)
    assert older['envelope']['assertion']['value']['groups'][0]['events']['decimal'] == '27'


def test_sample_size_populations_map_to_1_4():
    sizes = [quantity('sample_size', 'participants', n, population=p) for n, p in
             (('10', 'not_applicable'), ('11', 'other'), ('12', 'as_treated'), ('13', None))]
    observed = from_fields(quantities=sizes)['envelope']['scope']['observed']['quantities']
    assert [q.get('analysis_population') for q in observed if q['kind'] == 'sample_size'] == [
        {'state': 'not_applicable', 'note': 'The subjects are not trial participants.'},
        {'state': 'unknown', 'note': 'Another population the study names; the record does not give its name.'},
        {'other': 'as treated'}, None]


def test_conflicting_result_counts_do_not_become_two_totals_in_observed_scope():
    size = dict(subject='overall', population='not_applicable')
    first = result(quantities=[quantity('sample_size', 'items', '12', **size)])
    second = result('R2', 'S2', quantities=[quantity('sample_size', 'items', '18', **size),
                                            quantity('sample_size', 'items', '10', subject='subgroup')])
    first['fields']['setup'] = bound('mean age 6 years')
    results = [first, second]
    [row], _ = built({'claims': [claim(study_result_ids=['R1', 'R2'])], 'study_results': results})
    observed = row['envelope']['scope']['observed']['quantities']

    assert [(q.get('subject'), q['value']) for q in observed if q['kind'] == 'sample_size'] == [
        ('overall', {'state': 'unknown'}), ('subgroup', {'decimal': '10'}),
    ]
    assert row['origins']['/scope/observed/quantities/2/value'] == envelope_text.TEXT
    assert [r['outcome_result']['quantities'][0]['value'] for r in results] == [bound('12'), bound('18')]
    assert {'kind': 'no_single_observed_sample_size', 'quantity': 1} in row['issues']


def test_observed_scope_keeps_a_shared_count_and_distinguishes_analysis_populations():
    first = {'kind': 'sample_size', 'unit': 'items', 'value': {'decimal': '12'},
             'analysis_population': {'state': 'unknown', 'note': 'Unspecified.'}, 'statistic': 'total'}
    same_count = dict(first, analysis_population={'state': 'unknown', 'note': 'No population recorded.'})
    same_count.pop('statistic')
    per_protocol = dict(first, analysis_population='per_protocol')
    issues = []
    observed = envelope_text.observed_scope_quantities([first, same_count, per_protocol], issues)

    assert list(observed) == [0, 2]
    assert observed[0]['value'] == {'decimal': '12'} and 'statistic' not in observed[0]
    assert observed[2] == per_protocol and not issues


def test_another_outcomes_counts_over_the_same_totals_are_never_compared():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    for text in ('Eradication was 77.1% versus 58.8%; adverse events occurred in 5/35 versus 3/34.',
                 'Eradication was 77.1% versus 58.8%, with 2 of 35 versus 1 of 34 lost to follow-up.',
                 'Eradication rose from 10/35 at baseline.'):
        assert not any(i['kind'] == 'text_disagrees_with_field' for i in from_fields(text, rows=rows)['issues']), text


def test_a_rounded_percentage_or_a_proportion_recorded_as_a_fraction_agrees():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    assert not any(i['kind'] == 'text_disagrees_with_field'
                   for i in from_fields('Eradication was 27/35 (77%) vs 20/34 (59%).', rows=rows)['issues'])
    fractions = recorded_groups(('G1', 'intervention', '0.771', '27', '35'), ('G2', 'comparator', '0.588', '20', '34'))
    assert not any(i['kind'] == 'text_disagrees_with_field'
                   for i in from_fields('Eradication was 27/35 (77.1%) vs 20/34 (58.8%).', rows=fractions,
                                        units='proportion')['issues'])


def test_a_result_text_quantity_and_a_group_description_that_disagree_with_the_record_are_listed():
    first = result(quantities=[quantity('dose', 'mg', '900')])
    first['fields']['intervention'] = bound('Inulin 500 mg daily')
    rows, _ = built({'claims': [claim(text='Inulin helped.')], 'study_results': [first], 'studies': [study()]})
    assert {'kind': 'text_disagrees_with_field', 'where': 'quantities', 'study_result_id': 'R1', 'quantity': 'dose',
            'text': ['500']} in rows[0]['issues']
    assert [q['value']['decimal'] for q in rows[0]['envelope']['scope']['observed']['quantities']] == ['900']
    groups = recorded_groups(('G1', 'comparator', '77.1', '27', '35'), ('G2', 'intervention', '58.8', '20', '34'))
    found = result(estimate=dict(bound('1.31'), origin='calculated'), outcome_kind='binary', quantities=[], timing=None,
                   groups=groups)
    found['fields'].update(intervention=bound(SYNBIOTIC), comparator=bound(CONTROL), units=bound('%'))
    described = study(groups=[{'id': 'G1', 'description': bound(SYNBIOTIC)}, {'id': 'G2', 'description': bound(CONTROL)}])
    rows, _ = built({'claims': [claim(text=STATEMENT, assertion=ASSERTION)], 'study_results': [found],
                     'studies': [described]})
    assert {'kind': 'text_disagrees_with_field', 'where': 'role', 'study_result_id': 'R1', 'group_id': 'G1',
            'field': 'comparator', 'text': 'intervention'} in rows[0]['issues']
    assert rows[0]['envelope']['assertion']['value']['groups'][0]['role'] == 'comparator'


def test_malformed_groups_or_quantities_containers_keep_the_envelope():
    for broken in ({'quantities': 5}, {'quantities': True}, {'groups': 7}):
        rows, _ = built({'claims': [claim(text='Inulin 900 mg for 14 days helped.')],
                         'study_results': [result(**broken)], 'studies': [study()]})
        assert rows[0]['envelope'] is not None, broken


def test_an_older_result_without_events_still_lists_a_written_percentage_that_disagrees():
    rows = recorded_groups(('G1', 'intervention', '77.1', None, '35'), ('G2', 'comparator', '58.8', None, '34'))
    for row in rows:
        row.pop('events')
    found = from_fields('Eradication was 27/35 (75.0%) versus 20/34 (58.8%).', rows=rows, older=True)
    assert [(i['group_id'], i['where'], i['field'], i['text']) for i in found['issues']
            if i['kind'] == 'text_disagrees_with_field'] == [('G1', 'proportion', '77.1', '75.0')]


def test_a_result_text_quantity_of_another_form_statistic_or_unit_scale_does_not_disagree():
    ages = from_fields(quantities=[quantity('age', 'years', '9.1', statistic='mean')])
    assert not any(i['kind'] == 'text_disagrees_with_field' and i['where'] == 'quantities' for i in ages['issues'])
    found = result(quantities=[quantity('duration', 'weeks', '2')])
    found['fields']['intervention'] = bound('Inulin for 14 days')
    rows, _ = built({'claims': [claim(text='Inulin helped.')], 'study_results': [found], 'studies': [study()]})
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in rows[0]['issues'])
    found['fields']['intervention'] = bound('Inulin for 21 days')
    rows, _ = built({'claims': [claim(text='Inulin helped.')], 'study_results': [found], 'studies': [study()]})
    assert {'kind': 'text_disagrees_with_field', 'where': 'quantities', 'study_result_id': 'R1', 'quantity': 'duration',
            'text': ['21']} in rows[0]['issues']


def test_whole_counts_written_with_a_zero_fraction_are_counts():
    rows = recorded_groups(('G1', 'intervention', '77.1', '27.0', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    found = from_fields(rows=rows)
    assert not any(i['kind'] == 'events_not_a_count' for i in found['issues'])
    assert found['envelope']['assertion']['value']['groups'][0]['events']['decimal'] == '27'
    sized = from_fields(quantities=[quantity('sample_size', 'participants', '40.0')])
    assert not any(i['kind'] == 'quantity_not_decimal' for i in sized['issues'])
    [size] = [q for q in sized['envelope']['scope']['observed']['quantities'] if q['kind'] == 'sample_size']
    assert size['value']['decimal'] == '40'


def test_a_negative_recorded_mean_reaches_the_envelope_and_a_blank_unit_is_unstated():
    rows = [{'group_id': g, 'role': role, 'value': bound(v), 'events': None, 'standard_deviation': bound('1.1'),
             'denominator': bound('30')} for g, role, v in (('G1', 'intervention', '-1.2'), ('G2', 'comparator', '0.4'))]
    found = from_fields('Scores changed by -1.2 versus 0.4.', rows=rows, kind='continuous', units='points',
                        quantities=[quantity('dose', '  ', '900')])
    assert [g['mean']['decimal'] for g in found['envelope']['assertion']['value']['groups']] == ['-1.2', '0.4']
    [dose] = [q for q in found['envelope']['scope']['observed']['quantities'] if q['kind'] == 'dose']
    assert dose['unit'] == {'state': 'unknown', 'note': 'No unit was recorded.'}


def test_a_whole_percentage_record_ties_only_counts_that_give_it():
    rows = recorded_groups(('G1', 'intervention', '1', '1', '100'), ('G2', 'comparator', '3', '3', '100'))
    found = from_fields('Bleeding occurred in 1% of each arm; 70/100 reported nausea.', rows=rows)
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in found['issues'])
    from fractions import Fraction

    from canary.envelope_text import _percentages, _same_share
    assert _percentages('1', '%') == [(Fraction(1), 0)]
    assert _percentages('0.771', None) == [(Fraction('0.771'), 3), (Fraction('77.1'), 1)]
    assert _same_share('100', '1', 'proportion') and not _same_share('100', '1', '%')
    assert _same_share('77', '0.771', None) and not _same_share('70', '1', '%')


def test_an_overlong_recorded_number_is_listed_and_keeps_the_envelope():
    long = '1' * 46
    rows = recorded_groups(('G1', 'intervention', '77.1', long, '35'), ('G2', 'comparator', '58.8', '20', '34'))
    found = from_fields(rows=rows, quantities=[quantity('dose', 'mg', long)],
                        timing={'value': bound(long), 'unit': 'week', 'from': 'randomization', 'from_other': None})
    assert found['envelope'] is not None
    kinds = {i['kind'] for i in found['issues']}
    assert {'value_not_decimal', 'quantity_not_decimal'} <= kinds
    assert found['envelope']['assertion']['value']['groups'][1]['events']['decimal'] == '20'


def test_a_malformed_typed_time_point_is_listed_and_left_to_its_words():
    timing = {'value': bound('6'), 'unit': ['week'], 'from': {'x': 1}, 'from_other': 5}
    found = from_fields(timing=timing, quantities=[5, {'kind': ['dose']}])
    assert {'kind': 'timing_malformed', 'study_result_id': 'R1', 'fields': ['unit', 'from', 'from_other']} in found['issues']
    assert [i['quantity'] for i in found['issues'] if i['kind'] == 'quantity_malformed'] == [1, 2]
    assert found['envelope'] is not None


def test_a_result_text_naming_the_recorded_quantity_beside_another_drug_or_phase_does_not_disagree():
    for text in ('Inulin 900 mg daily with amoxicillin 1000 mg', 'Inulin 900 mg for 14 days, then 7 days of triple therapy'):
        found = result(quantities=[quantity('dose', 'mg', '900', subject='inulin'),
                                   quantity('duration', 'days', '14', subject='inulin')])
        found['fields']['intervention'] = bound(text)
        rows, _ = built({'claims': [claim(text='Inulin helped.')], 'study_results': [found], 'studies': [study()]})
        assert not any(i['kind'] == 'text_disagrees_with_field' for i in rows[0]['issues']), text


def test_unreadable_or_impossible_group_numbers_are_listed_and_not_sent():
    rows = recorded_groups(('G1', 'intervention', '177.1', '27', 'about thirty-five'), ('G2', 'comparator', '58.8', '20', '-34'))
    found = from_fields(rows=rows)
    listed = {(i['kind'], i.get('where'), i['group_id']) for i in found['issues'] if 'group_id' in i}
    assert {('value_not_decimal', 'denominator', 'G1'), ('value_not_decimal', 'denominator', 'G2'),
            ('proportion_out_of_range', None, 'G1')} <= listed
    assert found['envelope'] is not None
    assert all('proportion' not in g and 'total' not in g for g in found['envelope']['assertion']['value']['groups'])


def test_a_proportion_its_own_counts_cannot_give_is_listed():
    rows = recorded_groups(('G1', 'intervention', '87.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34'))
    found = from_fields(rows=rows)
    assert [(i['group_id'], i['proportion']) for i in found['issues'] if i['kind'] == 'proportion_disagrees_with_counts'] == [
        ('G1', '87.1')]
    assert not any(i['kind'] == 'proportion_disagrees_with_counts' for i in from_fields()['issues'])


def test_a_dose_recorded_with_a_power_of_ten_is_sent_and_anchors_the_statement():
    found = from_fields('Synbiotic 5 × 10^9 CFU daily raised eradication (RR 1.31).',
                        quantities=[quantity('dose', 'CFU', '5 × 10^9')])
    observed = [q for q in found['envelope']['scope']['observed']['quantities'] if q['kind'] == 'dose']
    assert [q['value']['decimal'] for q in observed] == ['5000000000']
    assert not any(i['kind'] in ('quantity_not_decimal', 'quantity_not_in_result') for i in found['issues'])
    [asserted] = found['envelope']['scope']['asserted']['quantities']
    assert asserted['value']['decimal'] == '5000000000' and asserted['value']['span']['text'] == '5 × 10^9'
    assert found['origins']['/scope/asserted/quantities/0/value'] == 'result_field'


def test_a_groups_number_is_not_anchored_inside_another_groups_written_pair():
    rows = recorded_groups(('G1', 'intervention', '57.1', '20', '35'), ('G2', 'comparator', '79.4', '27', '34'))
    found = from_fields('Eradication was 27/35 with the synbiotic versus 20/34 with control.', rows=rows)
    assert found['envelope']['assertion']['value'].get('type') != 'group_comparison'
    assert {(i['group_id'], i['where']) for i in found['issues'] if i['kind'] == 'text_disagrees_with_field'} == {
        ('G1', 'total'), ('G2', 'total')}
    alone = from_fields('Eradication: 20 events among the 35 given the synbiotic, versus 27/34 with control.', rows=rows)
    assert alone['envelope']['assertion']['value']['groups'][0]['events']['span']['text'] == '20'


def test_a_negative_mean_written_with_its_sd_is_compared():
    rows = [{'group_id': g, 'role': role, 'value': bound(mean), 'events': None, 'standard_deviation': bound(sd),
             'denominator': bound('30')} for g, role, mean, sd in (('G1', 'intervention', '-1.2', '0.5'),
                                                                    ('G2', 'comparator', '-0.5', '0.6'))]
    for minus in ('-', '−'):
        found = from_fields(f'HbA1c changed by {minus}1.2 ± 0.9 versus {minus}0.5 ± 0.6.', rows=rows, kind='continuous',
                            units='%')
        assert [(i['group_id'], i['where'], i['field'], i['text']) for i in found['issues']
                if i['kind'] == 'text_disagrees_with_field'] == [('G1', 'sd', '0.5', '0.9')]
    agreed = from_fields('HbA1c changed by -1.2 ± 0.5 versus -0.5 ± 0.6.', rows=rows, kind='continuous', units='%')
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in agreed['issues'])
    ranged = from_fields('HbA1c ranged 3-1.2 ± 0.9.', rows=rows, kind='continuous', units='%')
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in ranged['issues'])


def test_a_power_of_ten_beyond_any_measure_is_listed_not_computed():
    from canary.envelope_text import power_value
    assert power_value('5 × 10^1000') == 5 * 10 ** 1000 and power_value('1e1000000') is None
    found = from_fields(quantities=[quantity('dose', 'CFU', '1e1000000')])
    assert found['envelope'] is not None
    assert any(i['kind'] == 'quantity_not_decimal' for i in found['issues'])


def test_a_typed_time_point_with_a_thousands_separator_is_read():
    found = from_fields(timing={'value': bound('1,000'), 'unit': 'day', 'from': 'randomization', 'from_other': None})
    assert found['envelope']['outcome']['time_point']['value']['decimal'] == '1000'
    assert not any(i['kind'] == 'value_not_decimal' for i in found['issues'])


def test_a_statements_time_point_the_result_records_is_an_asserted_duration_with_its_span():
    timing = {'value': bound('12'), 'unit': 'week', 'from': 'randomization', 'from_other': None}
    for statement, changes, numbers in (('at 12 weeks', {'timing': timing}, {'value': '12'}),
                                        ('4–6 weeks after treatment', {'quantities': [quantity('dose', 'mg', '900')]},
                                         {'low': '4', 'high': '6'})):
        text = f'Eradication was 27/35 versus 20/34 {statement}.'
        found = from_fields(text, **changes)
        durations = [q for q in found['envelope']['scope']['asserted']['quantities'] if q['kind'] == 'duration']
        assert [{k: q[k]['decimal'] for k in numbers} for q in durations] == [numbers], statement
        where = len(text) - len(statement) - 1
        assert all(q[k]['span']['start'] == text.index(v, where) and q[k]['span']['text'] == v
                   for q in durations for k, v in numbers.items()), statement
        assert not any(i['kind'] == 'quantity_not_in_result' for i in found['issues']), statement
    other = from_fields('Eradication was 27/35 versus 20/34 at 26 weeks.', timing=timing)
    assert {'kind': 'quantity_not_in_result', 'quantity': 'duration', 'decimals': ['26']} in other['issues']
    dosed = from_fields('Inulin for 12 weeks raised eradication.', timing=timing,
                        quantities=[quantity('duration', 'weeks', '12', subject='inulin')])
    [duration] = dosed['envelope']['scope']['asserted']['quantities']
    assert duration['value']['decimal'] == '12'


def test_a_grouped_size_is_read_whole_and_placed():
    rows = [{'group_id': g, 'role': role, 'value': bound(mean), 'events': None, 'standard_deviation': bound(sd),
             'denominator': bound(size)} for g, role, mean, sd, size in (('G1', 'intervention', '12.4', '3.1', '1240'),
                                                                          ('G2', 'comparator', '10.2', '2.9', '1236'))]
    found = from_fields('Scores were 12.4 (SD 3.1, n = 1,240) versus 10.2 (SD 2.9, n = 1,236).', rows=rows,
                        kind='continuous', units='points')
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in found['issues'])
    groups = found['envelope']['assertion']['value']['groups']
    assert [(g['size']['decimal'], g['size']['span']['text']) for g in groups] == [('1240', '1,240'), ('1236', '1,236')]
    fractional = from_fields('Scores were 12.4 (SD 3.1, n = 40.5) versus 10.2 (SD 2.9, n = 1,236).', rows=rows,
                             kind='continuous', units='points')
    assert [(i['group_id'], i['text']) for i in fractional['issues'] if i['kind'] == 'text_disagrees_with_field'] == [
        ('G1', '40.5')]


def test_a_fraction_of_one_proportion_is_placed_as_its_percentage():
    rows = recorded_groups(('G1', 'intervention', '0.5', '15', '30'), ('G2', 'comparator', '0.2', '6', '30'))
    found = from_fields('Remission was 15/30 (50%) versus 6/30 (20%).', rows=rows, units='events')
    groups = found['envelope']['assertion']['value']['groups']
    assert [(g['proportion']['decimal'], g['proportion']['span']['text']) for g in groups] == [('50', '50'), ('20', '20')]
    both = from_fields('Remission was 15/30 (50%) versus 6/30 (20%); adverse events 0.5% overall.', rows=rows,
                       units='events')
    assert [g.get('proportion', {}).get('decimal') for g in both['envelope']['assertion']['value']['groups']] == [None, '20']


def test_a_state_that_is_not_text_keeps_the_envelope():
    found = from_fields(quantities=[quantity('dose', 'mg', '900'), {'kind': 'age', 'subject': None, 'statistic': None,
                                                                   'value': {'state': ['x']}, 'low': None, 'high': None,
                                                                   'unit': 'years', 'analysis_population': None}])
    assert found['envelope'] is not None
    assert [q['kind'] for q in found['envelope']['scope']['observed']['quantities']][:1] == ['dose']


def test_alike_doses_take_their_own_subjects_and_an_unpaired_one_takes_none():
    recorded = [quantity('dose', 'mg', '500', subject='amoxicillin'), quantity('dose', 'mg', '500', subject='clarithromycin')]
    for statement in ('Amoxicillin 500 mg plus clarithromycin 500 mg raised eradication.',
                      '500 mg amoxicillin plus 500 mg clarithromycin raised eradication.'):
        found = from_fields(statement, quantities=recorded)
        assert [q.get('subject') for q in found['envelope']['scope']['asserted']['quantities']] == [
            'amoxicillin', 'clarithromycin'], statement
    each = from_fields('Amoxicillin plus clarithromycin, 500 mg each, raised eradication.', quantities=recorded)
    [dose] = each['envelope']['scope']['asserted']['quantities']
    assert 'subject' not in dose and dose['value']['decimal'] == '500'


def test_a_decimal_comma_is_no_plain_decimal():
    assert envelope_text.decimal('1,5') is None and envelope_text.decimal('12,5') is None
    assert envelope_text.decimal('1,500') == '1500' and envelope_text._fraction('1,5') is None
    found = from_fields(quantities=[quantity('dose', 'mg', '1,5')])
    assert not any(q['kind'] == 'dose' for q in found['envelope']['scope']['observed']['quantities'])
    assert any(i['kind'] == 'quantity_not_decimal' for i in found['issues'])


def test_a_percentage_written_before_its_count_is_compared():
    found = from_fields('Eradication was 75% (27/35) versus 58.8% (20/34) at 4–6 weeks after treatment.')
    assert [(i['group_id'], i['where'], i['text']) for i in found['issues'] if i['kind'] == 'text_disagrees_with_field'] == [
        ('G1', 'proportion', '75')]


def test_a_binary_proportion_is_checked_against_its_counts_whatever_its_unit():
    for unit, share in (('proportion', '87.1'), ('', '0.871'), ('%', '87.1')):
        rows = recorded_groups(('G1', 'intervention', share, '27', '35'), ('G2', 'comparator', '58.8', '20', '34'))
        found = from_fields(rows=rows, units=unit)
        assert [i['group_id'] for i in found['issues'] if i['kind'] == 'proportion_disagrees_with_counts'] == ['G1'], unit


def test_a_difference_before_both_groups_counts_is_no_share_and_rates_and_rounded_fractions_agree():
    for statement in ('Eradication rose by 18.3% (27/35 vs 20/34).',
                      'Eradication improved by 18% (27/35 versus 20/34; p = 0.16).'):
        assert not any(i['kind'] == 'text_disagrees_with_field' for i in from_fields(statement)['issues']), statement
    assert not envelope_text.proportion_disagrees('27', '350', '3.2', 'per 100 person-years')
    assert not envelope_text.proportion_disagrees('4', '1000', '4', 'per 1000')
    assert not envelope_text.proportion_disagrees('27', '35', '27', 'participants')
    assert not envelope_text.proportion_disagrees('27', '35', '0.8', None)
    assert not envelope_text.proportion_disagrees('17', '35', '0.5', '')
    assert envelope_text.proportion_disagrees('27', '35', '0.9', None)
    assert envelope_text.proportion_disagrees('27', '35', '87.1', 'percent')
    assert envelope_text._same_share('77.1', '0.8') and not envelope_text._same_share('78', '77.14', '%')
    rows = recorded_groups(('G1', 'intervention', '0.8', '27', '35'), ('G2', 'comparator', '0.6', '20', '34'))
    assert not any(i['kind'] == 'proportion_disagrees_with_counts' for i in from_fields(rows=rows, units='')['issues'])


def claimed(statement, recorded=(), time_point=None, quantities_observed=(), timing=None, older=False, **changes):
    from test_claim_envelopes import SCOPE
    found = result(estimate=dict(bound('1.31'), origin='calculated'), outcome_kind='binary',
                   quantities=list(quantities_observed),
                   groups=recorded_groups(('G1', 'intervention', '77.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34')),
                   time_point=bound('6 weeks after randomization'), timing=timing)
    found['fields'].update(intervention=bound('Synbiotic'), comparator=bound('Control'),
                           setup=bound('Children', 'W1-p5'), units=bound('%'))
    scope = dict(SCOPE, quantities=None if recorded is None else list(recorded), time_point=time_point)
    if older:
        scope = {k: v for k, v in scope.items() if k not in ('quantities', 'time_point')}
    rows, _ = built({'claims': [claim(text=statement, assertion=ASSERTION, asserted_scope=scope, **changes)],
                     'study_results': [found], 'studies': [study()]},
                    passage_text={'W1-p5': quantity_words(statement, recorded, time_point)})
    return rows[0]


def asked(kind, words, unit, value=None, low=None, high=None, subject=None, statistic=None, population=None):
    return {'kind': kind, 'subject': subject, 'statistic': statistic, 'value': value, 'low': low, 'high': high,
            'unit': unit, 'analysis_population': population, 'words': words}


SIX_WEEKS = {'value': bound('6'), 'unit': 'week', 'from': 'randomization', 'from_other': None}


def test_a_claims_recorded_quantities_are_sent_first_with_their_words_and_marked_as_the_claims():
    statement = 'In children aged 6–16 years, 900 mg inulin daily for 14 days raised eradication at 6 weeks.'
    recorded = [asked('age', 'aged 6–16 years', 'years', low='6', high='16'),
                asked('dose', '900 mg inulin', 'mg', value='900', subject='inulin'),
                asked('duration', 'for 14 days', 'days', value='14', subject='inulin')]
    observed = [quantity('age', 'years', low='6', high='16'), quantity('dose', 'mg', '900', subject='inulin'),
                quantity('duration', 'days', '14', subject='inulin')]
    point = {'value': '6', 'unit': 'week', 'from': 'not_reported', 'from_other': None, 'words': 'at 6 weeks'}
    row = claimed(statement, recorded, point, observed, SIX_WEEKS)
    asserted = row['envelope']['scope']['asserted']['quantities']
    assert [(q['kind'], q.get('subject'), q.get('value', q.get('low'))['decimal']) for q in asserted] == [
        ('age', None, '6'), ('dose', 'inulin', '900'), ('duration', 'inulin', '14')]
    assert asserted[1]['value']['span'] == {'start': statement.index('900'), 'end': statement.index('900') + 3, 'text': '900'}
    assert {v for p, v in row['origins'].items() if p.startswith('/scope/asserted/')} == {envelope_text.CLAIM}
    assert not [i for i in row['issues'] if i['kind'] in ('scope_strengthened', 'asserted_quantity_not_observed',
                                                           'text_disagrees_with_field', 'time_point_not_in_result',
                                                           'asserted_quantity_malformed', 'quantity_not_in_result')]


def test_a_wider_range_or_longer_duration_is_strengthened_scope_and_an_unobserved_one_is_listed():
    statement = 'In children aged 3–18 years, inulin for 28 days at 1200 mg raised eradication.'
    recorded = [asked('age', 'aged 3–18 years', 'years', low='3', high='18'),
                asked('duration', 'for 28 days', 'days', value='28', subject='inulin'),
                asked('dose', '1200 mg', 'mg', value='1200', subject='inulin')]
    observed = [quantity('age', 'years', low='6', high='16'), quantity('duration', 'weeks', '2', subject='inulin'),
                quantity('dose', 'mg', '900', subject='inulin')]
    row = claimed(statement, recorded, quantities_observed=observed)
    found = [(i['kind'], i['quantity_kind'], i.get('observed')) for i in row['issues']
             if i['kind'] in ('scope_strengthened', 'asserted_quantity_not_observed')]
    assert found == [('scope_strengthened', 'age', ['6', '16']), ('scope_strengthened', 'duration', ['2']),
                     ('asserted_quantity_not_observed', 'dose', None)]
    assert [q.get('value', q.get('low'))['decimal'] for q in row['envelope']['scope']['asserted']['quantities']] == [
        '3', '28', '1200']
    narrower = claimed('In children aged 8–12 years inulin raised eradication.',
                       [asked('age', 'aged 8–12 years', 'years', low='8', high='12')],
                       quantities_observed=[quantity('age', 'years', low='6', high='16')])
    assert not any(i['kind'] == 'scope_strengthened' for i in narrower['issues'])


def test_a_malformed_claim_quantity_is_listed_and_the_others_kept_and_unrecorded_text_numbers_are_issues():
    statement = 'Inulin 900 mg for 14 days in 120 children raised eradication.'
    recorded = [asked('dose', '900 mg', 'mg', value='nine hundred'), asked('duration', 'for 14 days', 'days', value='14'),
                asked('age', 'aged 6 years', 'years', value='6'), asked('sample_size', '120 children', 'participants',
                                                                       low='100', high='120'), 'x']
    row = claimed(statement, recorded, quantities_observed=[quantity('duration', 'days', '14')])
    malformed = [(i['quantity'], i['fields']) for i in row['issues'] if i['kind'] == 'asserted_quantity_malformed']
    assert malformed == [(1, ['value']), (3, ['words']), (4, ['value']), (5, ['kind'])]
    assert [q['kind'] for q in row['envelope']['scope']['asserted']['quantities']] == ['duration']
    unrecorded = [(i['quantity'], i['text']) for i in row['issues']
                  if i['kind'] == 'text_disagrees_with_field' and i['where'] == 'asserted_quantities']
    assert unrecorded == [('dose', ['900'])]


def test_the_text_reader_is_the_fallback_only_for_a_claim_that_records_no_quantities():
    statement = 'Inulin 900 mg for 14 days raised eradication.'
    observed = [quantity('dose', 'mg', '900', subject='inulin'), quantity('duration', 'days', '14', subject='inulin')]
    for older in (True, False):
        row = claimed(statement, quantities_observed=observed, older=older) if older else \
            claimed(statement, None, quantities_observed=observed)
        assert [q['kind'] for q in row['envelope']['scope']['asserted']['quantities']] == ['dose', 'duration'], older
        assert {v for p, v in row['origins'].items() if p.startswith('/scope/asserted/')} == {envelope_text.FIELD}
    none = claimed(statement, [], quantities_observed=observed)
    assert 'quantities' not in none['envelope']['scope']['asserted']
    assert [i['quantity'] for i in none['issues'] if i['kind'] == 'text_disagrees_with_field'] == ['dose', 'duration']


def test_a_claims_time_point_is_checked_against_the_results_and_is_no_duration():
    point = {'value': '12', 'unit': 'week', 'from': 'randomization', 'from_other': None, 'words': 'at 12 weeks'}
    row = claimed('Eradication was higher at 12 weeks.', [], point, timing=SIX_WEEKS)
    assert [i for i in row['issues'] if i['kind'] == 'time_point_not_in_result'] == [
        {'kind': 'time_point_not_in_result', 'value': '12', 'unit': 'week', 'from': 'randomization'}]
    assert not any(i['kind'] == 'text_disagrees_with_field' for i in row['issues'])
    same = claimed('Eradication was higher at 6 weeks.', [], dict(point, value='6', words='at 6 weeks'), timing=SIX_WEEKS)
    assert not any(i['kind'] in ('time_point_not_in_result', 'text_disagrees_with_field') for i in same['issues'])
    other_start = claimed('Eradication was higher 6 weeks after treatment.', [],
                          dict(point, value='6', words='6 weeks after treatment', **{'from': 'end_of_treatment'}),
                          timing=SIX_WEEKS)
    assert any(i['kind'] == 'time_point_not_in_result' for i in other_start['issues'])
    wrong = claimed('Eradication was higher at 6 weeks.', [], dict(point, unit='fortnight', words='at six weeks'))
    assert [i['fields'] for i in wrong['issues'] if i['kind'] == 'asserted_time_point_malformed'] == [['unit', 'words']]


def test_a_persons_scope_without_quantities_keeps_the_models_and_differing_people_leave_them_unrecorded():
    model = {'asserted_scope': {'quantities': [asked('dose', '900 mg', 'mg', value='900')], 'time_point': None}}
    assert envelopes.asserted_numbers(model, {'asserted_scope': {'population': 'x'}}, {})['quantities'] == \
        model['asserted_scope']['quantities']
    mine = [asked('dose', '450 mg', 'mg', value='450')]
    assert envelopes.asserted_numbers(model, {'asserted_scope': {'quantities': mine}}, {})['quantities'] == mine
    disputed = {'asserted_scope': [('e1', {'quantities': mine}), ('e2', {'quantities': []})]}
    assert envelopes.asserted_numbers(model, {}, disputed)['quantities'] is None
    assert jsonschema.Draft202012Validator(envelopes.schema()).is_valid({'asserted_scope': {
        k: None for k in ('population', 'setting', 'time', 'interventions', 'comparators', 'conditions')}})


def test_claim_quantities_that_are_not_a_list_are_listed_and_the_text_reader_used():
    from test_claim_envelopes import SCOPE
    found = result(quantities=[quantity('dose', 'mg', '900')], outcome_kind='binary', timing=None,
                   groups=recorded_groups(('G1', 'intervention', '77.1', '27', '35'), ('G2', 'comparator', '58.8', '20', '34')))
    found['fields']['setup'] = bound('Children', 'W1-p5')
    rows, _ = built({'claims': [claim(text='Inulin 900 mg raised eradication.', assertion=ASSERTION,
                                      asserted_scope=dict(SCOPE, quantities={'kind': 'dose'}, time_point='6 weeks'))],
                     'study_results': [found], 'studies': [study()]}, passage_text={'W1-p5': 'Inulin 900 mg'})
    row = rows[0]
    assert {'kind': 'asserted_quantity_malformed', 'quantity': None, 'fields': ['quantities']} in row['issues']
    assert {'kind': 'asserted_time_point_malformed', 'fields': ['time_point']} in row['issues']
    assert [q['decimal'] if 'decimal' in q else q['value']['decimal'] for q in
            row['envelope']['scope']['asserted']['quantities']] == ['900']


def test_rates_totals_converted_units_and_repeated_words_raise_no_false_issue():
    quiet = ('text_disagrees_with_field', 'asserted_quantity_not_observed', 'scope_strengthened', 'time_point_not_in_result',
             'quantity_not_in_result', 'asserted_quantity_malformed')
    rate = claimed('Inulin 900 mg/day raised eradication.',
                   [asked('dose', '900 mg/day', 'mg/day', value='900', subject='inulin')],
                   quantities_observed=[quantity('dose', 'mg/day', '900', subject='inulin')])
    assert not [i for i in rate['issues'] if i['kind'] in quiet]
    fallback = claimed('Inulin 900 mg/day raised eradication.', None,
                       quantities_observed=[quantity('dose', 'mg/day', '900', subject='inulin')])
    [dose] = fallback['envelope']['scope']['asserted']['quantities']
    assert dose['unit'] == 'mg/day' and not [i for i in fallback['issues'] if i['kind'] in quiet]
    totals = claimed('In 69 children, eradication was 27/35 versus 20/34.',
                     [asked('sample_size', 'In 69 children', 'children', value='69')])
    assert not [i for i in totals['issues'] if i['kind'] in quiet]
    converted = claimed('Inulin 0.9 g for 3 months raised eradication at 1 year.',
                        [asked('dose', '0.9 g', 'g', value='0.9'), asked('duration', 'for 3 months', 'months', value='3')],
                        {'value': '1', 'unit': 'year', 'from': 'not_reported', 'from_other': None, 'words': 'at 1 year'},
                        quantities_observed=[quantity('dose', 'mg', '900'), quantity('duration', 'months', '3')],
                        timing={'value': bound('12'), 'unit': 'month', 'from': 'randomization', 'from_other': None})
    assert not [i for i in converted['issues'] if i['kind'] in quiet]
    twice = 'Inulin 900 mg or 900 mg maltodextrin raised eradication.'
    repeated = claimed(twice, [asked('dose', '900 mg', 'mg', value='900', subject='inulin'),
                               asked('dose', '900 mg', 'mg', value='900', subject='maltodextrin')],
                       quantities_observed=[quantity('dose', 'mg', '900', subject='inulin'),
                                            quantity('dose', 'mg', '900', subject='maltodextrin')])
    spans = [q['value']['span']['start'] for q in repeated['envelope']['scope']['asserted']['quantities']]
    assert spans == [twice.index('900'), twice.rindex('900')]


def test_pooled_sizes_count_across_results():
    rows = [result(quantities=[quantity('sample_size', 'participants', '120')]),
            dict(result(quantities=[quantity('sample_size', 'participants', '120')]), id='R2')]
    assert {'kind': 'sample_size', 'value': {'decimal': '240'}, 'unit': 'participants'} in envelope_text.sample_totals(rows)


def test_a_person_who_leaves_quantities_out_agrees_with_one_who_records_the_models():
    model = {'asserted_scope': {'quantities': [asked('dose', '900 mg', 'mg', value='900')], 'time_point': None}}
    disputed = {'asserted_scope': [('e1', {'population': 'x'}), ('e2', {'quantities': model['asserted_scope']['quantities']})]}
    assert envelopes.asserted_numbers(model, {}, disputed)['quantities'] == model['asserted_scope']['quantities']


def test_an_asserted_quantity_matches_by_value_not_wording_and_a_group_size_only_its_own_arm():
    from canary import envelope_text
    statement = 'Vomiting fell: 20/119 versus 49/118 children after a single dose over 4 hours.'
    observed = [{'kind': 'dose', 'subject': 'initial assigned administration', 'value': {'decimal': '1'}, 'unit': 'dose'},
                {'kind': 'duration', 'subject': 'interval for counting fluid', 'value': {'decimal': '4'}, 'unit': 'hour'}]
    groups = [{'kind': 'sample_size', 'value': {'decimal': '119'}, 'unit': 'participants', 'role': 'intervention'},
              {'kind': 'sample_size', 'value': {'decimal': '118'}, 'unit': 'participants', 'role': 'comparator'}]
    roles = {(statement.index('119'), statement.index('119') + 3): 'intervention',
             (statement.index('118'), statement.index('118') + 3): 'comparator'}

    def quantity(kind, value, unit, words, subject):
        return {'kind': kind, 'subject': subject, 'statistic': None, 'value': value, 'low': None, 'high': None,
                'unit': unit, 'analysis_population': None, 'words': words}
    recorded = [quantity('dose', '1', 'dose', 'a single dose', 'ondansetron'),
                quantity('duration', '4', 'hour', '4 hours', 'observation period'),
                quantity('sample_size', '119', 'participants', '20/119', 'ondansetron group'),
                quantity('sample_size', '118', 'participants', '49/118', 'placebo group')]
    issues = []
    rows, effects = envelope_text.quantity_rows(statement, recorded, [], issues)
    assert not effects
    found = envelope_text.claimed_quantities(rows, observed, issues, [], groups, roles)
    assert len(found) == 4 and issues == []
    swapped = [dict(g, value={'decimal': {'119': '118', '118': '119'}[g['value']['decimal']]}) for g in groups]
    issues = []
    envelope_text.claimed_quantities(rows[2:], [], issues, [], swapped, roles)
    assert [(i['kind'], i['asserted']) for i in issues] == [('asserted_quantity_not_observed', ['119']),
                                                           ('asserted_quantity_not_observed', ['118'])]
    issues = []
    total = [{'kind': 'sample_size', 'value': {'decimal': '237'}, 'unit': 'participants'}]
    count = quantity('sample_size', '237', 'participants', 'children', 'all')
    rows, _ = envelope_text.quantity_rows(statement, [count], [], issues)
    envelope_text.claimed_quantities(rows, [], issues, total, swapped, roles)
    assert issues == []


ESTIMATED = STATEMENT.replace('(p = 0.16)', '(RR 1.31, 95% CI 0.94 to 1.83)')


def test_an_estimate_s_level_no_source_states_is_sent_as_unreported_and_listed():
    for qualitative in ('Authors report p = 0.16.', 'Authors report p = 0.16 in 95% of children.',
                        'Response rate 97% (90% CI 95% to 99%).', 'Response rate 97% (CI 95%–99%).'):
        row = compared(ESTIMATED, qualitative=qualitative)
        interval = row['envelope']['assertion']['value']['estimate']['interval']
        assert interval['level'] == {'state': 'unreported', 'note': envelope_text.LEVEL_NOT_IN_SOURCE}
        assert interval['low'] == {'decimal': '0.94', 'span': stated(ESTIMATED, '0.94')}
        assert {'kind': 'estimate_level_not_in_source', 'study_result_id': 'R1', 'level': '95'} in row['issues']
        jsonschema.validate(row['envelope'], envelopes.definition('envelope'))


def stated(statement, written, after=0):
    start = statement.index(written, after)
    return {'start': start, 'end': start + len(written), 'text': written}


def test_the_estimate_the_claim_states_is_sent_from_the_result_with_its_interval_where_the_claim_writes_them():
    row = compared(ESTIMATED)
    value = row['envelope']['assertion']['value']
    assert value['estimate'] == {
        'measure': 'risk_ratio', 'value': {'decimal': '1.31', 'span': stated(ESTIMATED, '1.31')},
        'interval': {'level': {'decimal': '95', 'span': stated(ESTIMATED, '95')},
                     'low': {'decimal': '0.94', 'span': stated(ESTIMATED, '0.94')},
                     'high': {'decimal': '1.83', 'span': stated(ESTIMATED, '1.83')}}}
    assert value['groups'][0]['events'] == {'decimal': '27', 'span': stated(ESTIMATED, '27')}
    assert {row['origins'][f'/assertion/value/estimate/{p}'] for p in
            ('value', 'interval/level', 'interval/low', 'interval/high')} == {envelope_text.FIELD}
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))
    assert not [i for i in row['issues'] if i['kind'].startswith('estimate')]
    assert 'uncertainty' not in row['envelope']['assertion']


def test_a_claim_stating_only_the_estimate_keeps_it_as_its_value_with_its_interval():
    statement = 'Eradication was more likely with inulin (RR 1.31, 95% CI 0.94 to 1.83).'
    assertion = compared(statement)['envelope']['assertion']
    assert assertion['value'] == {'type': 'quantitative', 'number': {'decimal': '1.31', 'span': stated(statement, '1.31')}}
    assert assertion['uncertainty']['low'] == {'decimal': '0.94', 'span': stated(statement, '0.94')}


def test_an_estimate_keeps_only_the_parts_the_claim_writes():
    statement = STATEMENT.replace('(p = 0.16)', '(RR 1.31; 0.94 to 1.83)')
    interval = compared(statement)['envelope']['assertion']['value']['estimate']['interval']
    assert interval['level'] == {'state': 'unreported', 'note': envelope_text.NO_LEVEL}
    assert compared(STATEMENT.replace('(p = 0.16)', '(RR 1.31)'))['envelope']['assertion']['value']['estimate'] == {
        'measure': 'risk_ratio', 'value': {'decimal': '1.31', 'span': stated(STATEMENT.replace('(p = 0.16)', '(RR 1.31)'), '1.31')}}
    row = compared(STATEMENT.replace('(p = 0.16)', '(RR 1.31, upper limit 1.83)'))
    assert 'interval' not in row['envelope']['assertion']['value']['estimate']
    assert {'kind': 'estimate_interval_partly_stated', 'study_result_id': 'R1', 'low': '0.94', 'high': '1.83'} in row['issues']
    assert 'estimate' not in compared()['envelope']['assertion']['value']


@pytest.mark.parametrize('recorded, written, field, number', [
    ({'estimate': dict(bound('0'), origin='reported')}, '(RR 0, 95% CI 0.94 to 1.83)', 'value', '0'),
    ({'precision': {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('-0.2'), 'high': bound('1.83')}},
     '(RR 1.31, 95% CI −0.2 to 1.83)', 'interval low', '-0.2'),
    ({'effect_measure': bound('Odds ratio'), 'precision': {'kind': 'confidence_interval', 'level': bound('95'),
                                                           'low': bound('0'), 'high': bound('1.83')}},
     '(OR 1.31, 95% CI 0 to 1.83)', 'interval low', '0')])
def test_a_ratio_estimate_at_or_below_0_is_left_out_and_listed_and_the_rest_is_sent(recorded, written, field, number):
    row = compared(STATEMENT.replace('(p = 0.16)', written), recorded=recorded)
    value = row['envelope']['assertion']['value']
    assert 'estimate' not in value and value['groups'][0]['events']['decimal'] == '27'
    measure = 'odds_ratio' if 'Odds' in str(recorded) else 'risk_ratio'
    assert {'kind': 'estimate_not_above_zero', 'study_result_id': 'R1', 'measure': measure, 'field': field,
            'decimal': number} in row['issues']
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))


def test_a_difference_estimate_may_be_negative_and_keeps_its_sign():
    statement = STATEMENT.replace('(p = 0.16)', '(risk difference −0.18, 95% CI −0.4 to 0.05)')
    row = compared(statement, recorded={
        'effect_measure': bound('Risk difference'), 'estimate': dict(bound('-0.18'), origin='reported'),
        'precision': {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('-0.4'), 'high': bound('0.05')}})
    found = row['envelope']['assertion']['value']['estimate']
    assert found['measure'] == 'risk_difference'
    assert found['value'] == {'decimal': '-0.18', 'span': stated(statement, '−0.18')}
    assert found['interval']['low'] == {'decimal': '-0.4', 'span': stated(statement, '−0.4')}
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))


def test_an_estimate_the_result_cannot_check_is_not_sent_and_says_why():
    row = compared(STATEMENT.replace('(p = 0.16)', '(RR 1.45)'))
    assert 'estimate' not in row['envelope']['assertion']['value']
    assert {'kind': 'estimate_not_in_result', 'study_result_id': 'R1', 'decimal': '1.45'} in row['issues']
    calculation = {'formula': 'a / b', 'inputs': [{'name': 'a', 'value': '1'}, {'name': 'b', 'value': '2'}]}
    row = compared(ESTIMATED, recorded={'estimate': dict(bound('1.31'), origin='calculated', calculation=calculation)})
    assert 'estimate' not in row['envelope']['assertion']['value']
    assert {'kind': 'estimate_not_reproduced', 'study_result_id': 'R1', 'decimal': '1.31', 'computed': 0.5} in row['issues']
    calculation['inputs'][0]['value'] = '2.62'
    row = compared(ESTIMATED, recorded={'estimate': dict(bound('1.31'), origin='calculated', calculation=calculation)})
    assert row['envelope']['assertion']['value']['estimate']['value']['decimal'] == '1.31'
    row = compared(ESTIMATED, recorded={'effect_measure': None})
    assert 'estimate' not in row['envelope']['assertion']['value']
    assert {'kind': 'estimate_measure_not_recorded', 'study_result_id': 'R1', 'decimal': '1.31'} in row['issues']


def test_an_estimate_resolvent_would_refuse_for_its_interval_is_left_out():
    reversed_ = compared(STATEMENT.replace('(p = 0.16)', '(RR 1.31, 95% CI 1.83 to 0.94)'), recorded={
        'precision': {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('1.83'), 'high': bound('0.94')}})
    assert 'estimate' not in reversed_['envelope']['assertion']['value']
    assert {'kind': 'estimate_interval_reversed', 'study_result_id': 'R1', 'low': '1.83', 'high': '0.94'} in reversed_['issues']
    level = compared(STATEMENT.replace('(p = 0.16)', '(RR 1.31, 195% CI 0.94 to 1.83)'), recorded={
        'precision': {'kind': 'confidence_interval', 'level': bound('195'), 'low': bound('0.94'), 'high': bound('1.83')}})
    assert 'estimate' not in level['envelope']['assertion']['value']
    assert {'kind': 'estimate_level_out_of_range', 'study_result_id': 'R1', 'level': '195'} in level['issues']


def test_a_recorded_measure_is_named_by_protocol_1_5_or_kept_in_its_own_words():
    assert [envelope_text.measure(bound(w)) for w in ('Risk ratio', 'relative risk', 'RR', 'Odds ratio (OR)', 'HR',
                                                     'Standardised mean difference', 'mean difference', 'Ratio of means')] \
        == ['risk_ratio', 'risk_ratio', 'risk_ratio', 'odds_ratio', 'hazard_ratio', 'standardized_mean_difference',
            'mean_difference', 'ratio_of_means']
    assert envelope_text.measure(bound('Rate ratio')) == {'other': 'Rate ratio'}
    assert envelope_text.measure(None) is None and envelope_text.measure(bound('  ')) is None


@pytest.mark.parametrize('written', ['(RR 1.31, 98.6% CI 0.94–1.83)', '(RR 1.31, 98.6% CI 0.94-1.83)'])
def test_an_interval_written_as_a_range_is_tied_to_both_bounds(written):
    statement = STATEMENT.replace('(p = 0.16)', written)
    row = compared(statement, qualitative='Authors report p = 0.16 with 98.6% CIs.', recorded={
        'precision': {'kind': 'confidence_interval', 'level': bound('98.6'), 'low': bound('0.94'), 'high': bound('1.83')}})
    interval = row['envelope']['assertion']['value']['estimate']['interval']
    assert interval == {'level': {'decimal': '98.6', 'span': stated(statement, '98.6')},
                        'low': {'decimal': '0.94', 'span': stated(statement, '0.94')},
                        'high': {'decimal': '1.83', 'span': stated(statement, '1.83')}}
    assert not [i for i in row['issues'] if i['kind'].startswith('estimate')]
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))


def test_a_value_a_person_or_a_synthesis_gives_is_never_replaced_by_the_groups_beside_an_estimate():
    directional = {'type': 'directional', 'direction': 'increase'}
    row = compared(ESTIMATED, assertion=dict(ASSERTION, value_type=directional))
    assert row['envelope']['assertion']['value'] == directional
    reversed_ = compared(STATEMENT.replace('(p = 0.16)', '(RR 1.31, 95% CI 1.83 to 0.94)'),
                         assertion=dict(ASSERTION, value_type=directional), recorded={
                             'precision': {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('1.83'),
                                           'high': bound('0.94')}})
    assert reversed_['envelope']['assertion']['value'] == directional
    assert not any(i['kind'] == 'estimate_interval_reversed' for i in reversed_['issues'])
    other = compared(STATEMENT.replace('(p = 0.16)', '(RR 1.45)'), assertion=dict(ASSERTION, value_type=directional))
    assert {'kind': 'estimate_not_in_result', 'study_result_id': 'R1', 'decimal': '1.45'} in other['issues']
    pooled = ESTIMATED + ' Pooled, eradication was 1.18 times as likely (95% CI 1.04 to 1.34).'
    syntheses = synthesis_graph(effect_measure='Risk ratio', **statistics('reproduced'))['syntheses']
    assertion = compared(pooled, graph={'syntheses': syntheses})['envelope']['assertion']
    assert assertion['value']['type'] == 'quantitative' and assertion['value']['number']['decimal'] == '1.18'
    assert assertion['uncertainty']['low']['decimal'] == '1.04'


def test_a_result_with_no_effect_measure_keeps_its_number_and_lists_why_no_estimate_is_sent():
    statement = 'Eradication was more likely with inulin (RR 1.31, 95% CI 0.94 to 1.83) in 27/35 versus 20/34.'
    row = compared(statement, recorded={'effect_measure': None})
    assertion = row['envelope']['assertion']
    assert assertion['value'] == {'type': 'quantitative', 'number': {'decimal': '1.31', 'span': stated(statement, '1.31')}}
    assert assertion['uncertainty']['high']['decimal'] == '1.83'
    assert {'kind': 'estimate_measure_not_recorded', 'study_result_id': 'R1', 'decimal': '1.31'} in row['issues']
    for words in ('Not reported', 'not_reported', 'unknown', 'N/A'):
        assert envelope_text.measure(words) is None
    assert envelope_text.measure('Rate ratio') == {'other': 'Rate ratio'}


def test_an_estimate_recorded_with_trailing_zeros_is_tied_to_the_claim_s_shorter_text():
    precision = {'kind': 'confidence_interval', 'level': bound('95.0'), 'low': bound('0.9400'), 'high': bound('1.8300')}
    row = compared(ESTIMATED, recorded={'estimate': dict(bound('1.3100'), origin='calculated'), 'precision': precision})
    found = row['envelope']['assertion']['value']['estimate']
    assert found['value'] == {'decimal': '1.31', 'span': stated(ESTIMATED, '1.31')}
    assert found['interval']['low'] == {'decimal': '0.94', 'span': stated(ESTIMATED, '0.94')}
    assert found['interval']['level'] == {'decimal': '95', 'span': stated(ESTIMATED, '95')}
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))
    ranged = ESTIMATED.replace('0.94 to 1.83', '0.94–1.83')
    assert compared(ranged, recorded={'precision': precision})['envelope']['assertion']['value']['estimate']['interval'][
        'high'] == {'decimal': '1.83', 'span': stated(ranged, '1.83')}


def test_a_percentage_is_the_interval_s_level_only_when_it_names_the_interval():
    statement = 'In 95% of children, eradication was more likely (RR 1.31, 0.94 to 1.83) in 27/35 versus 20/34.'
    interval = compared(statement)['envelope']['assertion']['value']['estimate']['interval']
    assert interval['level'] == {'state': 'unreported', 'note': envelope_text.NO_LEVEL}
    for written in ('95% CI', '95% confidence interval'):
        statement = ESTIMATED.replace('95% CI', written)
        level = compared(statement)['envelope']['assertion']['value']['estimate']['interval']['level']
        assert level == {'decimal': '95', 'span': stated(statement, '95')}


def test_only_a_number_after_an_effect_measure_s_name_is_read_as_a_written_estimate():
    assert envelope_text._written_estimates('RR 1.31, odds ratio of 2.5, HR=0.8 and MD -1.2') == ['1.31', '2.5', '0.8', '-1.2']
    assert envelope_text._written_estimates('HR 72 bpm in children OR adolescents aged 6, RR 2 mg') == []
    assert envelope_text._written_estimates('MD 4 bpm, RD -12% and SMD 0.3 points') == ['4', '-12', '0.3']


def test_a_calculation_input_too_large_for_a_float_leaves_the_estimate_pending_and_the_envelope_built():
    calculation = {'formula': 'a / b', 'inputs': [{'name': 'a', 'value': 10 ** 400}, {'name': 'b', 'value': '2'}]}
    row = compared(ESTIMATED, recorded={'estimate': dict(bound('1.31'), origin='calculated', calculation=calculation)})
    assert row['envelope'] is not None
    assert row['envelope']['assertion']['value']['estimate']['value']['decimal'] == '1.31'


@pytest.mark.parametrize('written', ['p = 2 × 10-5', 'p < 10^-5', 'p = 3.2 x 10\u22125'])
def test_a_p_value_written_as_a_power_of_ten_without_its_caret_is_listed_and_never_read_as_its_first_number(written):
    issues = []
    found = envelope_text.test('Eradication rose (' + written + ').', None, issues)
    assert found['state'] == 'unknown'
    assert issues == [{'kind': 'test_unreadable', 'text': written.split(' ', 2)[2]}]


def test_a_group_size_matches_its_arm_by_the_role_its_description_gives_as_by_a_recorded_role():
    size = {'kind': 'sample_size', 'subject': 'synbiotic group', 'statistic': None, 'value': '35', 'low': None,
            'high': None, 'unit': 'participants', 'analysis_population': None, 'words': '27/35'}
    inferred = compared(scope=dict(SCOPE, quantities=[size]))
    recorded = compared(scope=dict(SCOPE, quantities=[size]), rows=[dict(row, role=role) for row, role in zip(
        groups(('G1', '77.1', '35'), ('G2', '58.8', '34')), ('intervention', 'comparator'))])
    for row in (inferred, recorded):
        assert [q['value'] for q in row['envelope']['scope']['asserted']['quantities'] if q['kind'] == 'sample_size'] == [
            {'decimal': '35', 'span': span(STATEMENT, '35')}]
        assert not any(i['kind'] == 'asserted_quantity_not_observed' for i in row['issues'])


def test_a_recorded_number_is_never_tied_to_the_digits_of_a_p_value():
    statement = 'Eradication was more likely with the synbiotic (p = 0.16).'
    row = compared(statement, recorded={'estimate': dict(bound('0.1600'), origin='reported'),
                                        'effect_measure': bound('Risk ratio'), 'precision': None})
    assertion = row['envelope']['assertion']
    assert 'type' not in assertion['value']
    assert assertion['test'] == {'comparison': '=', 'value': {'decimal': '0.16', 'span': stated(statement, '0.16')}}
    means = compared('Scores were 0.16 versus 0.41 points (p = 0.16).', units='points',
                     recorded={'outcome_kind': 'continuous'}, rows=groups(('G1', '0.16', '35'), ('G2', '0.41', '34')))
    first = means['envelope']['assertion']['value']['groups'][0]['mean']
    assert first['span'] == stated('Scores were 0.16 versus 0.41 points (p = 0.16).', '0.16')


def test_a_group_proportion_is_never_tied_to_the_digits_of_a_confidence_level():
    statement = STATEMENT.replace('27/35 versus 20/34 children', 'children').replace('(p = 0.16)', '(RR 1.31, 95% CI 0.94 to 1.83)')
    row = compared(statement, rows=groups(('G1', '95', '35'), ('G2', '58.8', '34')))
    assert row['envelope']['assertion']['value'] == {'type': 'quantitative',
                                                     'number': {'decimal': '1.31', 'span': stated(statement, '1.31')}}


def test_a_range_of_ages_after_a_word_for_people_is_an_age_and_mixed_units_give_two_limits():
    statement = 'Children 3 months–5 years with acute gastroenteritis'

    def other(end, unit):
        return {'state': 'not_applicable', 'note': f'The {end} limit is written in {unit}, and units are never converted.'}

    found = envelope_text.quantities(statement, spans=True)
    assert found == [
        {'kind': 'age', 'low': {'decimal': '3', 'span': {'start': 9, 'end': 10, 'text': '3'}}, 'high': other('upper', 'years'),
         'unit': 'months'},
        {'kind': 'age', 'low': other('lower', 'months'), 'high': {'decimal': '5', 'span': {'start': 18, 'end': 19, 'text': '5'}},
         'unit': 'years'}]
    shape = envelopes.definition('envelope')
    jsonschema.validate({'scope': {'asserted': {'quantities': found}}}, shape)
    assert envelope_text.quantities('infants 6 to 24 months', spans=False) == [
        {'kind': 'age', 'low': {'decimal': '6'}, 'high': {'decimal': '24'}, 'unit': 'months'}]
    assert envelope_text.quantities('Children 0.5–5 years old', spans=False) == [
        {'kind': 'age', 'low': {'decimal': '0.5'}, 'high': {'decimal': '5'}, 'unit': 'years'}]
    assert envelope_text.quantities('children aged 1–6 years', spans=False) == [
        {'kind': 'age', 'low': {'decimal': '1'}, 'high': {'decimal': '6'}, 'unit': 'years'}]
    for statement in ('20/34 children 4–6 weeks after treatment', 'treatment for 2–4 weeks', 'patients 3 months of follow-up'):
        assert all(row['kind'] == 'duration' for row in envelope_text.quantities(statement, spans=False)), statement


def test_a_p_value_the_result_does_not_hold_is_sent_only_when_a_passage_it_cites_states_it():
    statement = 'Persistent vomiting was 10 of 88 versus 14 of 88 (P>0.05).'
    result = {'outcome_result': {'precision': {'state': 'measured_not_reported', 'passage_ids': ['W1-p0065']},
                                 'qualitative': None}}
    table = {'W1-p0065': 'No of vomiting episodes (4 hours) | Persistent vomiting | 10 | 14 | >0.05'}
    issues = []
    test = envelope_text.test(statement, result, issues, table)
    assert test == {'comparison': '>', 'value': {'decimal': '0.05', 'span': {'start': 52, 'end': 56, 'text': '0.05'}}}
    assert issues == []
    for passages in ({}, {'W1-p0065': 'Persistent vomiting | 10 | 14 | <0.05'}, {'W1-p0065': 'Persistent vomiting | >0.051'},
                     {'W2-p0001': 'Persistent vomiting | >0.05'}, {'W1-p0065': 'aged 1>0.05'}):
        issues = []
        assert envelope_text.test(statement, result, issues, passages) == {'state': 'unknown', 'note': envelope_text.UNCHECKED}
        assert issues == [{'kind': 'test_not_in_result', 'comparison': '>', 'decimal': '0.05'}], passages


@pytest.mark.parametrize('methods', [
    'Statistical analysis used the chi-square test. P>0.05 was considered not significant.',
    'Differences were significant at P>0.05 in the sensitivity analysis.',
    'The significance threshold was set at P>0.05.',
    'A level of significance of P>0.05 was used.',
    'Two-sided tests with \u03b1 >0.05 were used.',
])
def test_a_cited_sentence_that_sets_the_significance_threshold_never_backs_a_stated_test(methods):
    statement = 'Persistent vomiting was 10 of 88 versus 14 of 88 (P>0.05).'
    result = {'outcome_result': {'precision': {'state': 'measured_not_reported', 'passage_ids': ['W1-p0010', 'W1-p0065']},
                                 'qualitative': None}}
    issues = []
    assert envelope_text.test(statement, result, issues, {'W1-p0010': methods}) == {'state': 'unknown',
                                                                                   'note': envelope_text.UNCHECKED}
    assert issues == [{'kind': 'test_not_in_result', 'comparison': '>', 'decimal': '0.05'}]
    cell = {'W1-p0010': methods, 'W1-p0065': 'Persistent vomiting | 10 | 14 | >0.05'}
    issues = []
    assert envelope_text.test(statement, result, issues, cell)['comparison'] == '>' and issues == []
    joined = {'W1-p0010': methods + ' Persistent vomiting differed little between groups (p>0.05).'}
    issues = []
    assert envelope_text.test(statement, result, issues, joined)['comparison'] == '>' and issues == []


def test_a_cited_value_counts_as_a_p_value_only_after_a_p_or_opening_its_cell_or_line():
    statement = 'Pain did not differ (P = 0.05).'
    result = {'outcome_result': {'precision': {'state': 'measured_not_reported', 'passage_ids': ['W1-p1']}, 'qualitative': None}}
    for passage, sent in (('Pain scores were similar (RR = 0.05 (P = 0.84)).', False),
                          ('Pain scores were similar (RR 0.5, P = 0.05).', True),
                          ('Pain scores were similar (p-value = 0.05).', True),
                          ('Pain\n= 0.05\nNausea', True), ('Pain | 4.1 | 3.9 | =0.05', True),
                          ('Pain scores were similar (mean difference = 0.05).', False)):
        issues = []
        found = envelope_text.test(statement, result, issues, {'W1-p1': passage})
        assert ('comparison' in found) is sent and (issues == []) is sent, passage


def test_a_cited_p_value_or_window_at_the_end_of_a_sentence_is_read():
    statement = 'Pain did not differ (P>0.05).'
    result = {'outcome_result': {'precision': {'state': 'measured_not_reported', 'passage_ids': ['W1-p1']}, 'qualitative': None}}
    for passage in ('Pain did not differ between groups, p>0.05.', 'Pain did not differ between groups (p >0.05), nor nausea.'):
        issues = []
        assert envelope_text.test(statement, result, issues, {'W1-p1': passage})['comparison'] == '>', passage
    for text in ('Pain on postoperative days 0–2.', 'Pain on postoperative days 0–2, and later.', 'Pain on days 0–2'):
        rows = envelope_text.quantities(text, spans=True)
        assert [(r['low']['decimal'], r['high']['decimal'], r['unit']) for r in rows] == [('0', '2', 'days')], text


def test_a_value_written_with_trailing_decimal_zeros_is_read_and_sent_as_recorded():
    statement = 'Blood loss was 944.34 mL with two doses and 995.20 mL with one.'
    found = envelope_text._stated(statement, '995.2')
    assert found == {'decimal': '995.2', 'span': {'start': 44, 'end': 50, 'text': '995.20'}}
    assert envelope_text._stated(statement, '995.21') is None and envelope_text._stated('loss of 9952.0 mL', '995.2') is None


def shares(*counts):
    return [{'group_id': g, 'value': bound(f'{e / n:.10f}'), 'events': bound(str(e)),
             'standard_deviation': None, 'denominator': bound(str(n))} for g, e, n in counts]


def test_a_percentage_the_statement_writes_is_a_groups_proportion_only_when_its_counts_round_to_it():
    rows = shares(('G1', 20, 119), ('G2', 49, 118))
    statement = 'Vomiting occurred in 16.8% with the synbiotic versus 41.5% with triple therapy.'
    row = compared(statement, rows=rows, units='proportion')
    groups = row['envelope']['assertion']['value']['groups']
    assert [g['proportion'] for g in groups] == [
        {'decimal': '16.8', 'span': {'start': 21, 'end': 25, 'text': '16.8'}},
        {'decimal': '41.5', 'span': {'start': 53, 'end': 57, 'text': '41.5'}}]
    assert row['envelope']['assertion']['value']['proportion_scale'] == 'percent'
    assert row['origins']['/assertion/value/groups/0/proportion'] == envelope_text.TEXT
    assert row['origins']['/assertion/value/groups/1/proportion'] == envelope_text.TEXT
    assert envelope_text.rounded_share(statement, '20', '119')['decimal'] == '16.8'
    assert envelope_text.rounded_share('16.7% versus 41.5%', '20', '119') is None
    assert envelope_text.rounded_share('17% versus 16.8%', '20', '119') is None
    assert envelope_text.rounded_share('16.8% versus 41.5% (RR 0.41; 95% CI 0.23–0.71)', '95', '100') is None
    tied = compared('Vomiting occurred in 16.8% with the synbiotic and with triple therapy.',
                    rows=shares(('G1', 20, 119), ('G2', 20, 119)), units='proportion')
    tied_groups = tied['envelope']['assertion']['value']['groups']
    assert len(tied_groups) == 2
    assert all(g['proportion'] == {'state': 'unknown', 'note': "The percentage the statement writes rounds from more "
                                   "than one group's events over its total, so it is not sent."} for g in tied_groups)


def test_a_stated_confidence_level_is_sent_with_its_span_and_an_unstated_or_repeated_one_stays_plain():
    def leveled(statement, level, sources=('Table 2. RR (98.6% CI) and RR (95% confidence interval).',)):
        assertion = {'uncertainty': {'kind': 'confidence_interval', 'level': level, 'low': {'decimal': '0.23'},
                                     'high': {'decimal': '0.71'}}}
        issues = []
        envelope_text.stated_level(statement, assertion, issues, list(sources))
        return assertion['uncertainty']['level'], issues

    statement = 'Vomiting fell (RR 0.41; 98.6% CI 0.23–0.71).'
    assert leveled(statement, '98.6') == ({'decimal': '98.6', 'span': {'start': 24, 'end': 28, 'text': '98.6'}}, [])
    statement = 'Vomiting fell in 95 children (RR 0.41; 95% confidence interval 0.23 to 0.71).'
    start = statement.index('95%')
    assert leveled(statement, '95') == ({'decimal': '95', 'span': {'start': start, 'end': start + 2, 'text': '95'}}, [])
    assert leveled('Vomiting fell (RR 0.41; 0.23–0.71).', '95') == ('95', [])
    assert leveled('Vomiting fell (95% CI 0.23–0.71; 95% CI 0.2–0.8).', '95') == ('95', [])
    assert leveled('Vomiting fell (RR 0.41; 90% CI 0.23–0.71).', '95') == ('95', [])
    unreported = envelope_text._unstated('unreported', envelope_text.LEVEL_NOT_IN_SOURCE)
    for sources in ([], ['In 95% of children the RR was 0.41.', '95 % CI'.replace('CI', 'children')],
                    ['The 98.6% CI was used.', 'Nominal 95%.'], ['0.95% CI'], ['195% CI'],
                    ['CI = confidence interval; 95% of children'], ['CI, 95% of children'], ['CI 0.95 to 1.2'],
                    ['Response rate 97% (90% CI 95% to 99%).'], ['Response rate 97% (CI 95%–99%).'],
                    ['Response rate 97% (CI 95% to 99%).']):
        assert leveled(statement, '95', sources) == (unreported, [{'kind': 'level_not_in_source', 'level': '95'}])
    for written in ('95% CI', '95 % CIs', '95%-CI', '95% conﬁdence interval', '95% Confidence Limits', '95.0% C.I.',
                    '95 percent confidence interval', 'CI 95%', 'CI (95%)', 'CI: 95 %', 'confidence interval of 95%',
                    'Confidence Interval at 95 per cent', 'RR 1.31 (95% CI,0.94–1.83', 'OR 1.5, CI 95% 1.1–2.0',
                    'CI (95%): 1.1 to 2.0', '95.0% CI'):
        assert leveled(statement, '95', [f'Table 3 ({written}).'])[1] == []
    for recorded in ('95.0', '95.00'):
        assert leveled(statement, recorded, ['Table 3 (95% CI).'])[1] == []
    for level in ('150', '0', 'ninety'):
        assert leveled('Vomiting fell (RR 0.41; 150% CI 0.23–0.71).', level) == (
            envelope_text._unstated('unknown', envelope_text.LEVEL_OUT_OF_RANGE), [{'kind': 'level_out_of_range', 'level': level}])
    for uncertainty in ({'kind': 'standard_deviation', 'number': {'decimal': '95'}},
                        {'kind': 'confidence_interval', 'level': {'state': 'unreported', 'note': 'x'}}):
        assertion = {'uncertainty': dict(uncertainty)}
        envelope_text.stated_level('Vomiting fell (95% CI 0.23–0.71).', assertion, [], [])
        assert assertion == {'uncertainty': uncertainty}


def test_each_scale_a_statement_names_is_read_once_with_its_name_and_the_spans_of_its_ends():
    def read(statement, sources=('A 0–10 VAS and a 0-100 VAS',)):
        issues = []
        return [(s.get('name'), s['low']['span']['text'], s['high']['span']['text'])
                for s in envelope_text.scales(statement, list(sources), issues)], issues

    assert read('No week-long benefit on the 0–10 visual analogue scale.') == ([('visual analogue scale', '0', '10')], [])
    assert read('Lower average 0–10 visual analogue pain scores over postoperative days 0–2.') == (
        [('visual analogue pain score', '0', '10')], [])
    assert read('Using an objective pain scale (0–10) or visual analogue scale (0–100).') == (
        [('objective pain scale', '0', '10'), ('visual analogue scale', '0', '100')], [])
    assert read('Pain on a 0–10 scale fell, and pain on the 0–10 scale stayed low.') == ([(None, '0', '10')], [])
    assert read('Pain fell on a 0–10 pain scale.', ('Pain was scored from 0 to 10.',)) == ([('pain scale', '0', '10')], [])
    assert read('Pain fell on a 0–10 pain scale.', ('Pain was scored from 0 to 100.', 'Ages 10–12.')) == (
        [], [{'kind': 'scale_not_in_result', 'low': '0', 'high': '10'}])
    assert read('Aged 2–12 years, pain scores fell; 6 to 16 weeks of pain score diaries.') == ([], [])
    assert read('Assessed using an objective pain scale (0–10) or rated by visual analogue scale (0–100).') == (
        [('objective pain scale', '0', '10'), ('visual analogue scale', '0', '100')], [])


def test_reported_values_are_read_only_from_a_claim_that_says_its_sources_disagree():
    def read(statement, cited):
        issues = []
        found = envelope_text.reported_values(statement, cited, issues)
        return ([(e['value']['decimal'], e['reported_in'], e.get('unit'), e['basis']) for e in found['entries']]
                if found and 'entries' in found else found), issues

    assert read('Rates were 40% in the full results and 48% in the abstract.', ['40%', '48%']) == (None, [])
    assert read('Rates conflict: 40% in Table 2 versus 48% in the abstract and 48% in the abstract.', ['40% 48%']) == (
        [('40', 'table', 'percent', 'reported'), ('48', 'abstract', 'percent', 'reported')], [])
    assert read('Discrepant rates: 0.40 in the main text against 0.48 in figure 3.', ['0.40 and 0.48']) == (
        [('0.40', 'body', None, 'reported'), ('0.48', 'figure', None, 'reported')], [])
    assert read('Conflicting: 40% in the abstract only.', ['40%']) == (None, [])
    assert read('The reported rate, 2.0%, is inconsistent with its 1/40 count, which gives 2.5%.', ['2.0% (1/40)']) == (
        [('2.0', {'other': 'reported'}, 'percent', 'reported'), ('2.5', {'other': 'reported'}, 'percent', 'calculated')], [])
    assert read('The reported rate, 2.0%, is inconsistent with its 1/0 count, which gives 2.5%.', ['2.0% (1/0)']) == (
        envelope_text._unstated('unknown', envelope_text.REPORTED_VALUES_NOT_SENT),
        [{'kind': 'calculated_value_not_given', 'value': '2.5', 'count': '1/0'},
         {'kind': 'reported_values_not_sent', 'values': ['2.0', '2.5']}])
    assert read('Table 2.1 printed the rate, 12.5%, inconsistent with its 1/8 count in Table 2.1, which rounds to 13%.',
                ['12.5% (1/8)']) == (
        [('12.5', {'other': 'printed'}, 'percent', 'reported'), ('13', {'other': 'printed'}, 'percent', 'calculated')], [])
    assert read('No conflicts of interest; rates were 40% in the abstract and 48% in the main text.', ['40% 48%']) == (
        None, [])
    assert read('The printed rate. It was, 12.5%, inconsistent.', ['12.5%']) == (None, [])
    assert read('The printed rate, 12.5%, is inconsistent with its 1/8 count, which rounds to 13%.', ['12.5% (1/8)']) == (
        [('12.5', {'other': 'printed'}, 'percent', 'reported'), ('13', {'other': 'printed'}, 'percent', 'calculated')], [])


def test_reported_values_keep_their_signs_and_are_checked_against_the_signed_value():
    statement = 'Mean change conflicts: −5 in the abstract versus −7 in the main text.'
    issues = []
    assert envelope_text.reported_values(statement, ['SD 5 and SD 7'], issues) == envelope_text._unstated(
        'unknown', envelope_text.REPORTED_VALUES_NOT_SENT)
    assert issues == [{'kind': 'reported_value_not_in_passage', 'value': '-5'},
                      {'kind': 'reported_value_not_in_passage', 'value': '-7'},
                      {'kind': 'reported_values_not_sent', 'values': ['-5', '-7']}]
    found = envelope_text.reported_values(statement, ['change −5 (SD 5); later -7.0'], [])
    assert [(e['value']['decimal'], e['value']['span']['text'], e['reported_in']) for e in found['entries']] == [
        ('-5', '−5', 'abstract'), ('-7', '−7', 'body')]
    assert envelope_text.reported_values('Inconsistent: -5 in the abstract and 7 in the main text.', ['3-5 days, 7'], []) == (
        envelope_text._unstated('unknown', envelope_text.REPORTED_VALUES_NOT_SENT))


def test_a_calculated_value_is_one_entry_placed_where_the_claim_names_its_place():
    def read(statement, cited):
        found = envelope_text.reported_values(statement, cited, [])
        return [(e['value']['decimal'], e['reported_in'], e['basis']) for e in found['entries']]

    assert read('Conflicting rates: 40% in the abstract but 5/10 gives 50% in the main text.', ['40%; 5/10']) == [
        ('40', 'abstract', 'reported'), ('50', 'body', 'calculated')]
    assert read('Conflicting rates: 40% in the abstract, and 5/10 gives 50%.', ['40%; 5/10']) == [
        ('40', 'abstract', 'reported'), ('50', 'abstract', 'calculated')]
    assert read('The reported rate, 2.0%, is inconsistent with its 1/40 count, which gives 2.5% in Table 1.',
                ['2.0% (1/40)']) == [('2.0', {'other': 'reported'}, 'reported'), ('2.5', 'table', 'calculated')]


@pytest.mark.parametrize('statement', [
    'There was no discrepancy: 40% in the abstract and 40% in the main text.',
    'The rates were not inconsistent: 40% in the abstract and 48% in the main text.',
    'The rates did not conflict, with 40% in the abstract and 48% in the main text.',
    "The abstract doesn't contradict the text: 40% in the abstract and 48% in the main text.",
    'Without any discrepancy, 40% in the abstract and 48% in the main text.',
    'The values did not disagree: 40% in the abstract and 48% in the main text.',
    'Neither source contradicted the other: 40% in the abstract and 48% in the main text.'])
def test_a_claim_that_denies_a_discrepancy_sends_no_reported_values(statement):
    assert envelope_text.reported_values(statement, ['40% 48%'], []) is None


def test_a_negation_in_another_sentence_or_far_before_leaves_the_discrepancy():
    for statement in ('No blinding was used. Rates conflict: 40% in the abstract and 48% in the main text.',
                      'No trial blinded assessors; its published rates conflict: 40% in the abstract and 48% in the main text.',
                      'The values do not match: 40% in the abstract and 48% in the main text.'):
        assert envelope_text.reported_values(statement, ['40% 48%'], [])['type'] == 'reported_values'


def test_equal_values_written_with_or_without_zero_decimals_anchor_and_corroborate():
    assert envelope_text._stated('RR 1.2 (95.0% CI 1.0–1.4)', '95', envelope_text.LEVEL) == {
        'decimal': '95', 'span': {'start': 8, 'end': 12, 'text': '95.0'}}
    assert envelope_text._stated('The rate was 40.0% overall.', '40', r'\s*%')['span']['text'] == '40.0'
    assert envelope_text._stated('p was .046 overall.', '0.046')['span']['text'] == '.046'
    assert envelope_text._stated('The rate was 40.5% overall.', '40') is None
    assert envelope_text._stated('In 40.0.1 overall.', '40') is None
    found = envelope_text.reported_values('Inconsistent: 40% in the abstract and 48% in the main text.',
                                          ['40.0% and 48.0%'], [])
    assert [e['value']['decimal'] for e in found['entries']] == ['40', '48']


def test_a_scale_keeps_its_signs_and_its_range_is_corroborated_by_value():
    def read(statement, source):
        issues = []
        return [(s['low']['decimal'], s['high']['decimal']) for s in envelope_text.scales(statement, [source], issues)], issues

    assert read('Mood improved on a −3 to +3 Likert scale.', 'rated from −3 to 3') == ([('-3', '3')], [])
    assert read('Mood improved on a −3 to +3 Likert scale.', 'rated from 3 to 3') == (
        [], [{'kind': 'scale_not_in_result', 'low': '-3', 'high': '3'}])
    assert read('Pain fell on a 0–10 pain scale.', 'VAS 0.0-10.0') == ([('0', '10')], [])
    assert read('Pain fell on a 0–10 pain scale.', 'ages 10-100') == ([], [{'kind': 'scale_not_in_result', 'low': '0', 'high': '10'}])


def test_a_result_field_vouches_for_a_level_only_where_it_cites_a_passage_that_can_be_read():
    qualitative = 'The table gives each risk ratio with its 95% CI.'
    passages = {'W1-p8': 'Table 2.'}
    for field, found in ((bound(qualitative, 'W1-p8'), True), (bound(qualitative), False), (qualitative, False),
                         (bound(qualitative, 'W1-p9'), False)):
        result = {'outcome_result': {'qualitative': field}}
        assert envelope_text.level_in_sources('95', envelope_text.level_sources(result, passages)) is found
    precision = {'kind': 'confidence_interval', 'level': bound('95'), 'text': '95% CI 0.94 to 1.83'}
    assert not envelope_text.level_in_sources('95', envelope_text.level_sources(
        {'outcome_result': {'precision': precision}}, passages))
    assert envelope_text.level_sources({'outcome_result': {'qualitative': bound(qualitative, 'W1-p8')}}, None) == []
    row = compared(ESTIMATED, recorded={'qualitative': bound(QUALITATIVE)})
    assert row['envelope']['assertion']['value']['estimate']['interval']['level'] == {
        'state': 'unreported', 'note': envelope_text.LEVEL_NOT_IN_SOURCE}
    assert {'kind': 'estimate_level_not_in_source', 'study_result_id': 'R1', 'level': '95'} in row['issues']


def test_a_passage_a_correction_replaced_no_longer_vouches_for_the_result():
    old = {'value': '95', 'paragraph_ids': ['W1-p9']}
    result = {'outcome_result': {'precision': {'kind': 'confidence_interval', 'level': {
        'value': '95', 'paragraph_ids': ['W1-p7'], 'corrected': {'entry_id': 'E1', 'old': old, 'reason': 'x'}}},
        'qualitative': 'Pain fell.', 'corrected_fields': {'qualitative': {'entry_id': 'E2', 'old': {'paragraph_ids': ['W1-p8']}}}}}
    passages = {'W1-p7': 'CI = confidence interval.', 'W1-p8': 'p = 0.16 (95% CI).', 'W1-p9': 'LSM difference (95% CI).'}
    assert envelope_text.cited_texts(result, passages) == ['CI = confidence interval.']
    assert not envelope_text.level_in_sources('95', envelope_text.level_sources(result, passages))


def test_a_claimed_quantity_is_sent_only_where_a_passage_its_results_cite_states_it():
    statement = ('Hypertonic saline versus nebulised 0.9% saline lowered hospital admission in infants with acute '
                 'bronchiolitis (risk ratio 0.87).')
    dose = asked('dose', '0.9% saline', '%', value='0.9', subject='Comparator sodium chloride concentration')
    at = statement.index('0.9%')
    cited = result('R1', 'S1')
    cited['fields']['comparator'] = bound('Nebulised normal saline', 'W1-p5')
    other = result('R2', 'S1')
    other['fields']['comparator'] = bound('Nebulised normal (0.9%) saline', 'W1-p6')

    def sent(passage):
        first = claim(text=statement, assertion=ASSERTION, asserted_scope=dict(SCOPE, quantities=[dose]))
        second = claim(id='C2', text='Hypertonic saline shortened hospital stay.', study_result_ids=['R2'])
        rows, _ = built({'claims': [first, second],
                         'study_results': [cited, other], 'studies': [study()]},
                        passage_text={'W1-p5': passage, 'W1-p6': 'Nebulised normal (0.9%) saline.'})
        return rows[0]

    row = sent('Infants treated with nebulised normal saline (risk ratio (RR) of 0.87, 95% CI 0.78 to 0.97).')
    [quantity] = row['envelope']['scope']['asserted']['quantities']
    assert quantity['value'] == {'state': 'unreported', 'note': envelopes.QUANTITY_NOT_IN_SOURCE}
    assert {'kind': 'quantity_not_in_source', 'quantity': 1, 'quantity_kind': 'dose',
            'subject': 'Comparator sodium chloride concentration', 'decimal': '0.9', 'unit': '%'} in row['issues']
    assert '/scope/asserted/quantities/0/value' not in row['origins']
    jsonschema.validate(row['envelope'], envelopes.definition('envelope'))
    row = sent('Infants treated with nebulised normal (0.9%) saline (risk ratio (RR) of 0.87).')
    [quantity] = row['envelope']['scope']['asserted']['quantities']
    assert quantity['value'] == {'decimal': '0.9', 'span': {'start': at, 'end': at + 3, 'text': '0.9'}}
    assert row['origins']['/scope/asserted/quantities/0/value'] == envelope_text.CLAIM
    assert not [i for i in row['issues'] if i['kind'] == 'quantity_not_in_source']


def test_a_claimed_quantity_counts_a_passage_its_study_s_population_or_groups_cite():
    statement = 'In children aged 6–16 years, the synbiotic raised eradication (risk ratio 1.31).'
    age = asked('age', '6–16 years', 'years', low='6', high='16', subject='Children')
    described = study(groups=[{'id': 'G1', 'description': bound('Synbiotic', 'W1-p7')}])
    described['characteristics']['population'] = bound('Children aged 6-16 years', 'W1-p6')

    def sent(passages, shared=None):
        cited = result('R1', 'S1')
        cited['fields']['setup'] = bound('Children', 'W1-p5')
        if shared is not None:
            described['shared_with'] = [{'study_id': 'S2', 'passage_ids': [shared]}]
        first = claim(text=statement, assertion=ASSERTION, asserted_scope=dict(SCOPE, quantities=[age]))
        rows, _ = built({'claims': [first],
                         'study_results': [cited], 'studies': [described]},
                        passage_text={'W1-p5': 'Children were enrolled.', **passages})
        return rows[0]

    for passages in ({'W1-p6': 'Children aged 6–16 years.'}, {'W1-p7': 'Synbiotic for children aged 6–16 years.'}):
        row = sent(passages)
        [quantity] = row['envelope']['scope']['asserted']['quantities']
        assert quantity['low']['decimal'] == '6' and quantity['high']['decimal'] == '16'
        assert not [i for i in row['issues'] if i['kind'] == 'quantity_not_in_source']
    described['characteristics']['population'] = bound('Children aged 6-16 years')
    described['groups'] = []
    row = sent({'W1-p9': 'Children aged 6–16 years.'}, shared='W1-p9')
    [quantity] = row['envelope']['scope']['asserted']['quantities']
    assert quantity['low'] == {'state': 'unreported', 'note': envelopes.QUANTITY_NOT_IN_SOURCE}
    assert [i['decimal'] for i in row['issues'] if i['kind'] == 'quantity_not_in_source'] == ['6', '16']


def test_a_quantity_a_person_recorded_is_sent_as_recorded_and_listed_when_no_passage_states_it():
    statement = ('Hypertonic saline versus nebulised 0.9% saline lowered hospital admission in infants with acute '
                 'bronchiolitis (risk ratio 0.87).')
    dose = asked('dose', '0.9% saline', '%', value='0.9', subject='Comparator sodium chloride concentration')
    cited = result('R1', 'S1')
    cited['fields']['comparator'] = bound('Nebulised normal saline', 'W1-p5')
    scope = dict(SCOPE, quantities=[dose])
    decided = {'C1': {'entry_id': 'E1', 'entry_ids': ['E1'], 'decided_by': {'kind': 'person'}, 'asserted_scope': scope}}
    rows, _ = built({'claims': [claim(text=statement, assertion=ASSERTION)], 'study_results': [cited],
                     'studies': [study()]}, decided=decided, passage_text={'W1-p5': 'Nebulised normal saline.'})
    assert rows[0]['recorded_by']['asserted_scope'] == 'person'
    [quantity] = rows[0]['envelope']['scope']['asserted']['quantities']
    assert quantity['value']['decimal'] == '0.9'
    assert {'kind': 'quantity_not_in_source', 'quantity': 1, 'quantity_kind': 'dose',
            'subject': 'Comparator sodium chloride concentration', 'decimal': '0.9', 'unit': '%',
            'sent': 'as_recorded'} in rows[0]['issues']
    jsonschema.validate(rows[0]['envelope'], envelopes.definition('envelope'))


def test_a_dose_is_stated_in_another_mass_unit_and_with_its_rate_and_how_often_it_is_given():
    for number, unit, text, found in (
            ('500', 'mcg/kg', 'Dexamethasone 0.5 mg/kg.', True), ('500', 'mcg/kg/day', 'Given 0.5 mg/kg/day.', True),
            ('500', 'mcg/kg/day', 'Given 0.5 mg/kg once daily.', True), ('0.5', 'g', 'Given 500 mg.', True),
            ('500', 'mcg/kg', 'Given 0.5 mg.', False), ('500', 'mcg', 'Given 0.5 mg/kg.', False),
            ('5', 'mg/kg/day', 'Given 5 mg/kg daily.', True), ('5', 'mg/kg/day', 'Given 5 mg/kg once daily.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg once a day.', True), ('5', 'mg/kg/day', 'Given 5 mg/kg every day.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg twice daily.', False),
            ('5', 'mg/kg/day', 'Given 5 mg/kg three times a day.', False),
            ('5', 'mg/kg/day', 'Given 5 mg/kg weekly.', False), ('5', 'mg/kg/day', 'Given 5 mg/kg.', True),
            ('5', 'mg/kg', 'Given 5 mg/kg daily.', True), ('5', 'mg/kg', 'Given 5 mg/kg once daily.', True),
            ('5', 'mg/kg', 'Given 5 mg/kg twice daily.', True), ('5', 'mg', 'Given 5 mg/kg daily.', False)):
        assert envelopes._part_in_text('dose', number, unit, text) is found, (number, unit, text)
    for number, unit, text, found in (
            ('5', 'mg per kg per day', 'Each vial held 5 mg/mL.', False),
            ('5', 'mg per kg', 'Each vial held 5 mg/mL.', False),
            ('5', 'mg per kg per day', 'Given 5 mg/kg/day.', True),
            ('5', 'milligrams per kilogram', 'Given 5 mg/kg.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg orally once daily.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg by mouth twice daily.', False),
            ('5', 'mg/kg/day', 'Given 5 mg/kg and then 10 mg/kg twice daily.', True),
            ('10', 'mg/kg/day', 'Given 5 mg/kg and then 10 mg/kg twice daily.', False),
            ('5', 'mg', 'Given 5 mg per dose.', True), ('5', 'mg/kg', 'Given 5 mg/kg per dose.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg per dose.', True), ('5', 'mg/kg/day', 'Given 5 mg/kg/d.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg q.d.', True), ('5', 'mg/kg/day', 'Given 5 mg/kg od.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg bid.', False), ('5', 'mg/day', 'Given 5 mg nightly.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg every 24 hours.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg every 12 hours.', False), ('5', 'mg/kg', 'Given 5 mg/kg q12h.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg every 48 hours.', False),
            ('5', 'mg/kg/day', 'Given 5 mg/kg/day divided twice daily.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg on day 1.', True), ('5', 'mg/kg', 'Given 5 mg/kg body weight.', True)):
        assert envelopes._part_in_text('dose', number, unit, text) is found, (number, unit, text)
    assert envelopes._rate(' twice daily', 0) == ['day\u00d72'] and envelopes._rate('/kg 3 times a day', 0) == [
        'kg', 'day\u00d73']


def test_a_quantity_is_stated_in_the_notations_passages_use():
    for kind, number, unit, text, rate, found in (
            ('dose', '6', 'mg', 'Caffeine capsules were 6 mg\u2219kg\u22121 body mass.', ['kg'], True),
            ('dose', '5', 'mg', 'One capsule containing 5 mg.kg\u22121 body mass.', ['kg'], True),
            ('dose', '0.33', 'mg', 'A maintenance dose of 0.33 mg \u00b7 kg\u20131.', ['kg'], True),
            ('dose', '5', 'mg', 'A capsule of 5 mg\uf0d7kg\uf02d1 of caffeine.', ['kg'], True),
            ('dose', '5', 'mg', 'Drinks of caffeine (5 mg      CAF/kg BW).', ['kg'], True),
            ('dose', '5', 'mg/kg/day', 'Given 5 mg kg\u22121 day\u22121.', None, True),
            ('dose', '6', 'mg', 'Given 6 mg\u2219mL\u22121 caffeine.', ['kg'], False),
            ('dose', '6', 'mg', 'Subjects consumed 6 mg of caffeine.', ['kg'], False),
            ('dose', '5', 'mg', 'He took 5 mg. Kg were lost.', ['kg'], False),
            ('duration', '121.4', 'hour', 'The total duration (121.4 \u00b1 13.7 h) was shorter.', None, True),
            ('duration', '10', 'week', 'Pain at week 10 fell.', None, True),
            ('duration', '216', 'days', 'A median follow up of 216 (105\u2013434) days.', None, True),
            ('duration', '216', 'days', 'A median follow up of 216 (105\u2013434) weeks.', None, False),
            ('duration', '33', 'days', 'Cases were 33 (82.5) days apart.', None, True),
            ('duration', '10', 'weeks', 'Assessed at 10 days.', None, False),
            ('duration', '1', 'month', 'After one month of treatment.', None, True),
            ('dose', '2', 'doses', 'Patients received two doses of tranexamic acid.', None, True),
            ('dose', '1', 'dose', 'A single dose of ondansetron.', None, True),
            ('sample_size', '12', 'children', 'Twelve children took part.', None, True),
            ('duration', '2', 'weeks', 'One week later and 2 days on.', None, False),
            ('dose', '2', 'tablets per day', 'Patients took 2 tablets per day.', None, True),
            ('dose', '2', 'tablets per day', 'Patients took 2 tablets per week.', None, False),
            ('dose', '2', 'tablets per day', 'Patients took 2 tablets/mL.', None, False)):
        assert envelopes._part_in_text(kind, number, unit, text, None, rate) is found, (number, unit, text)


def test_a_word_after_the_unit_that_names_no_unit_is_not_read_as_a_rate():
    for kind, number, unit, text, rate, found in (
            ('duration', '2', 'weeks', 'Patients were treated for 2 weeks per protocol.', None, True),
            ('dose', '5', 'mg', 'Given 5 mg per protocol.', None, True),
            ('dose', '5', 'mg', 'Given 5 mg per os.', None, True),
            ('duration', '2', 'weeks', 'For 2 weeks and/or until discharge.', None, True),
            ('duration', '12', 'weeks', 'For 12 weeks type-1 patients.', None, True),
            ('dose', '5', 'mg/kg', 'Given 5 mg per protocol.', None, False),
            ('dose', '5', 'mg/kg/day', 'Given 5 mg/kg per protocol once daily.', None, True),
            ('dose', '6', 'mg', 'Given 6 mg per protocol.', ['kg'], False)):
        assert envelopes._part_in_text(kind, number, unit, text, None, rate) is found, (number, unit, text)
    quantity = {'kind': 'dose', 'value': {'decimal': '6', 'span': {'start': 6, 'end': 7, 'text': '6'}}, 'unit': 'mg'}
    issues = []
    kept = envelopes.stated_in_sources([quantity], ['Capsules were 6 mg.'], issues, 0, 'Acute 6 mg per protocol.')
    assert kept[0]['value']['decimal'] == '6' and issues == []


def test_a_period_written_around_the_number_counts_and_a_missing_one_does_not_count_against_it():
    for number, unit, text, found in (
            ('5', 'mg/day', 'The daily dose was 5 mg.', True), ('5', 'mg/day', 'Given 5 mg (once daily).', True),
            ('5', 'mg/day', 'Given 5 mg (twice daily).', False), ('5', 'mg/day', 'A twice-daily dose of 5 mg.', False),
            ('5', 'mg/kg/day', 'A daily dose of 5 mg/kg.', True),
            ('5', 'mg/kg/day', 'A twice daily dose of 5 mg/kg.', False),
            ('5', 'mg/day', 'Weekly visits. The dose was 5 mg.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg per dose once daily.', True),
            ('5', 'mg/kg/day', 'Given 5 mg/kg per dose twice daily.', False)):
        assert envelopes._part_in_text('dose', number, unit, text) is found, (number, unit, text)


def test_a_rate_is_read_in_litres_and_per_body_surface_and_ends_at_a_word_naming_no_unit():
    for number, unit, text, found in (
            ('5', 'mg', 'Plasma held 5 mg/L.', False), ('5', 'mg', 'Plasma held 5 mg L\u22121.', False),
            ('5', 'mg', 'Plasma held 5 mg/dL.', False), ('5', 'mg', 'Given 5 mg/m2.', False),
            ('5', 'mg', 'Given 5 mg/vial.', True), ('5', 'mg/L', 'Plasma held 5 mg/L.', True),
            ('5', 'mg/L', 'Plasma held 5 mg per litre.', True), ('5', 'mg/m2', 'Given 5 mg/m\u00b2.', True),
            ('5', 'mg/dL', 'Plasma held 5 mg/L.', False), ('5', 'mg/m2', 'Given 5 mg/m2.', True),
            ('5', 'mg/m2', 'Air held 5 mg/m3.', False),
            ('5', 'mg', 'Capsules of 5 mg CAF/kg BW.', False)):
        assert envelopes._part_in_text('dose', number, unit, text) is found, (number, unit, text)
    assert envelopes._part_in_text('duration', '2', 'weeks', 'For 2 weeks and/or until discharge.')
    assert envelopes._part_in_text('duration', '2', 'weeks', 'For 2 weeks/cycle.')
    assert envelopes._part_in_text('dose', '900', 'mg/day', 'Inulin, 900 mg, taken daily.')


def test_a_quantity_whose_cited_passages_have_no_text_is_listed_as_unchecked():
    quantity = {'kind': 'dose', 'value': {'decimal': '6', 'span': {'start': 6, 'end': 7, 'text': '6'}}, 'unit': 'mg'}
    for sources in ([], ['', '  ']):
        issues = []
        sent = envelopes.stated_in_sources([quantity], sources, issues, 0, 'Acute 6 mg caffeine.')
        assert sent[0]['value'] == {'state': 'unreported', 'note': envelopes.QUANTITY_SOURCES_UNREADABLE}
        assert issues == [{'kind': 'quantity_sources_unreadable', 'quantity': 1, 'quantity_kind': 'dose',
                           'decimal': '6', 'unit': 'mg'}]
    issues = []
    kept = envelopes.stated_in_sources([quantity], [], issues, 1, 'Acute 6 mg caffeine.')
    assert kept[0]['value']['decimal'] == '6' and issues[0]['sent'] == 'as_recorded'
    issues = []
    envelopes.stated_in_sources([quantity], ['', 'Subjects took 7 mg.'], issues, 0, 'Acute 6 mg caffeine.')
    assert issues[0]['kind'] == 'quantity_not_in_source'


def test_a_claimed_dose_is_held_to_the_rate_the_claim_writes_after_it():
    issues = []
    quantity = {'kind': 'dose', 'value': {'decimal': '6', 'span': {'start': 6, 'end': 7, 'text': '6'}}, 'unit': 'mg'}
    statement = 'Acute 6 mg/kg caffeine improved time-trial power.'
    passage = 'Capsules were 6 mg\u2219kg\u22121 body mass.'
    kept = envelopes.stated_in_sources([quantity], [passage], issues, 0, statement)
    assert kept[0]['value']['decimal'] == '6' and issues == []
    lost = envelopes.stated_in_sources([quantity], ['Capsules held 6 mg/mL.'], issues, 0, statement)
    assert lost[0]['value'] == {'state': 'unreported', 'note': envelopes.QUANTITY_NOT_IN_SOURCE}
    daily = dict(quantity, value={'decimal': '6', 'span': {'start': 7, 'end': 8, 'text': '6'}})
    assert envelopes.stated_in_sources([daily], ['Inulin 6 mg.'], [], 0, 'Inulin 6 mg daily lowered it.')[0][
        'value']['decimal'] == '6'


def test_a_quantity_counts_as_a_person_s_only_where_every_decision_records_the_same_quantities():
    statement = ('Hypertonic saline versus nebulised 0.9% saline lowered hospital admission in infants with acute '
                 'bronchiolitis (risk ratio 0.87).')
    dose = asked('dose', '0.9% saline', '%', value='0.9', subject='Comparator sodium chloride concentration')
    cited = result('R1', 'S1')
    cited['fields']['comparator'] = bound('Nebulised normal saline', 'W1-p5')
    model = claim(text=statement, assertion=ASSERTION, asserted_scope=dict(SCOPE, quantities=[dose]))

    def sent(decided):
        rows, _ = built({'claims': [model], 'study_results': [cited], 'studies': [study()]}, decided=decided,
                        passage_text={'W1-p5': 'Nebulised normal saline.'})
        [quantity] = rows[0]['envelope']['scope']['asserted']['quantities']
        listed = [i for i in rows[0]['issues'] if i['kind'] == 'quantity_not_in_source']
        return rows[0]['recorded_by']['asserted_scope'], quantity['value'], [i.get('sent') for i in listed]

    population = {k: v for k, v in SCOPE.items() if k != 'quantities'}
    population['population'] = 'Infants under two'
    only = {'C1': {'entry_id': 'E1', 'entry_ids': ['E1'], 'decided_by': {'kind': 'person'},
                   'asserted_scope': population}}
    assert sent(only) == ('person', {'state': 'unreported', 'note': envelopes.QUANTITY_NOT_IN_SOURCE}, [None])
    first = dict(SCOPE, quantities=[dose], population='Infants')
    second = dict(SCOPE, quantities=[dose], population='Babies')
    differ = {'C1': {'entry_id': 'E2', 'entry_ids': ['E1', 'E2'], 'decided_by': {'kind': 'person'},
                     'disagreements': {'asserted_scope': [('E1', first), ('E2', second)]}}}
    recorded_by, value, marks = sent(differ)
    assert recorded_by == 'people disagree' and value['decimal'] == '0.9' and marks == ['as_recorded']
    assert 'quantities' not in envelopes.person_numbers({}, {'asserted_scope': [('E1', first),
                                                                ('E2', dict(first, quantities=[]))]})
    assert 'quantities' in envelopes.person_numbers({}, {'asserted_scope': [('E1', first), ('E2', second)]})
    assert envelopes.person_numbers({'asserted_scope': 'x'}, {}) == set()


def test_a_recorded_time_point_in_a_unit_the_protocol_does_not_record_is_listed_and_left_to_its_words():
    issues = []
    for unit in ('hour', 'minute'):
        timing = {'value': {'value': '6', 'paragraph_ids': ['W1-p1']}, 'unit': unit, 'from': 'randomization'}
        assert envelopes.typed_time_point(timing, envelopes.Values(True), issues, 'R1') is None
    assert issues == [{'kind': 'timing_malformed', 'study_result_id': 'R1', 'fields': ['unit']}] * 2
    assert envelopes.TIME_UNITS == ('day', 'week', 'month', 'year')


def test_a_quantity_is_stated_by_a_passage_in_its_unit_or_one_it_converts_to():
    assert envelopes._part_in_text('duration', '2', 'weeks', 'Treatment lasted 14 days.')
    assert envelopes._part_in_text('age', '16', 'years', 'Children aged 6–16 years were enrolled.')
    assert envelopes._part_in_text('sample_size', '35', 'participants', 'Eradicated in 27/35 (77%).')
    assert envelopes._part_in_text('sample_size', '1760', 'infants', '8 trials, 1760 infants.')
    assert envelopes._part_in_text('dose', '0.15', 'mg/kg', 'Dexamethasone 0.15 mg/kg once.')
    assert not envelopes._part_in_text('dose', '0.9', '%', 'RR 0.87, 95% CI 0.78 to 0.97.')
    assert not envelopes._part_in_text('dose', '0.9', '%', 'Nebulised normal saline.')
    assert not envelopes._part_in_text('duration', '14', 'days', 'Followed for 14 weeks.')
    assert envelopes._part_in_text('sample_size', '279', 'participants', 'IV lidocaine (n = 279) | Placebo (n = 278)')
    assert envelopes._part_in_text('sample_size', '385', 'infants', 'By 24 hours, 185 of the 385 in- fants (48.1%).')
    assert envelopes._part_in_text('dose', '25', 'mg', 'Groups: DKP/TRAM 25/75 mg; tramadol 100 mg.')
    assert envelopes._part_in_text('dose', '75', 'mg', 'Groups: DKP/TRAM 25/75 mg; tramadol 100 mg.')
    assert not envelopes._part_in_text('sample_size', '30', 'participants', 'Ketorolac 30 mg as needed; 30% responded.')
    assert not envelopes._part_in_text('sample_size', '30', 'participants', "Cohen's d = 2.30.")
    assert not envelopes._part_in_text('sample_size', '52', 'participants', 'Inspection of 52 full publications.')
    assert not envelopes._part_in_text('sample_size', '14', 'infants', 'Subgroup of 14 trials published after 2013.')
    assert envelopes._part_in_text('sample_size', '110', 'children', 'A total of 220 children (110 in each group).')
    assert envelopes._part_in_text('sample_size', '52', 'participants', 'We enrolled 52 trial participants.')
    assert envelopes._part_in_text('sample_size', '100', 'patients', 'We randomised 100 control group patients.')
    assert envelopes._part_in_text('sample_size', '8', 'trials', 'Eight reviews pooled 8 trials, 1760 infants.')
    assert envelopes._part_in_text('sample_size', '1902', 'infant', 'Data from 1902 infants were pooled.')
    assert envelopes._part_in_text('sample_size', '40', 'patients', 'Of 40 trial patient records, all were read.')
    assert envelopes._part_in_text('sample_size', '1', 'trial', 'Only 1 included trial reported it.')
    assert not envelopes._part_in_text('sample_size', '8', 'trials', 'In total 8 infants were followed.')
    assert not envelopes._part_in_text('sample_size', '8', 'trials', 'A dose of 8 mg was given.')
    assert envelopes._part_in_text('sample_size', '279', 'participants', 'The cohort (n=279) across 10 centres.')
    assert envelopes._part_in_text('sample_size', '279', 'participants', 'A cohort of 279 across 10 centres.')
    assert envelopes._part_in_text('sample_size', '279', 'participants',
                                   'A sample (n = 279); trials ran in 10 centres.')
    assert not envelopes._part_in_text('sample_size', '8', 'participants', '8 trials, 1760 infants.')
    assert not envelopes._part_in_text('sample_size', '8', 'infants', '8 trials, 1760 infants.')
    assert envelopes._part_in_text('sample_size', '8', 'trials', '8 trials, 1760 infants.')
    assert envelopes._part_in_text('age', '2', 'years', 'Children aged 24 months were enrolled.')
    assert envelopes._part_in_text('dose', '0.9', '%', 'Nebulised 0.9 per cent saline.')
    for unit, text, found in (
            ('mg/kg/day', 'Each vial held 5 mg/mL.', False), ('mg/kg', 'Each vial held 5 mg/mL.', False),
            ('mg', 'Each vial held 5 mg/mL.', False), ('mg', 'Each vial held 5 mg/kg.', False),
            ('mg/kg/day', 'Given 5 mg orally.', False), ('mg/kg/day', 'Given 5 mg/kg/day orally.', True),
            ('mg/kg/day', 'Given 5 mg/kg per day orally.', True), ('mg/day', 'Inulin 5 mg daily.', True),
            ('mg/kg/day', 'Amoxicillin (5 mg/kg\ndaily) or placebo.', True),
            ('mg', 'Inulin 5 mg daily.', True), ('mg', 'Inulin 5 mg/day.', True)):
        assert envelopes._part_in_text('dose', '5', unit, text) is found, (unit, text)
    for unit in (None, {'state': 'unknown', 'note': 'x'}, ' '):
        assert not envelopes._part_in_text('dose', '0.9', unit, 'Normal (0.9%) saline.')


@pytest.mark.parametrize(('statistic', 'parts'), [
    ('mean difference', {'value': '4'}),
    ('95% confidence interval', {'low': '3', 'high': '5'}),
    ('upper confidence limit', {'value': '5'}),
    ('95% CI', {'low': '3', 'high': '5'}),
])
def test_outcome_statistics_take_their_values_from_the_assertion_only(statistic: str, parts: dict[str, str]) -> None:
    statement = 'Mean difference 4 hours (95% CI 3 to 5 hours).'
    recorded = asked('duration', statement, 'hours', statistic=statistic, **parts)
    source = quantity('duration', 'hours', statistic=statistic, **parts)
    found = result(estimate=bound('4'), effect_measure=bound('Mean difference'), quantities=[source],
                   precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('3'), 'high': bound('5')})
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=[recorded]), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]})[0][0]
    assertion = row['envelope']['assertion']
    assert assertion['value']['number']['span']['text'] == '4'
    assert [assertion['uncertainty'][k]['span']['text'] for k in ('low', 'high')] == ['3', '5']
    assert all('quantities' not in scope for scope in row['envelope']['scope'].values())
    assert [i['numbers'] for i in row['issues'] if i['kind'] == 'effect_in_scope'] == [list(parts.values())] * 2
    assert all('quantities' not in path for path in row['origins'])


@pytest.mark.parametrize('misplaced', [True, False])
def test_group_means_in_both_scopes_are_checked_as_a_continuous_comparison(misplaced: bool) -> None:
    statement = 'Recovery took 11 versus 14 hours.'
    means = recorded_groups(('G1', 'intervention', '11', None, '32'), ('G2', 'comparator', '14', None, '31'))
    rows = [('group mean', '11'), ('mean', '14')] if misplaced else []
    observed = [quantity('duration', 'hours', value, statistic=name) for name, value in rows]
    asserted = [asked('duration', statement, 'hours', value, statistic=name) for name, value in rows]
    found = result(groups=means, outcome_kind='continuous', quantities=observed)
    found['fields']['units'] = bound('hours')
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=asserted), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]})[0][0]
    assert all('quantities' not in scope for scope in row['envelope']['scope'].values())
    assert [g['mean']['decimal'] for g in row['envelope']['assertion']['value']['groups']] == ['11', '14']
    assert len([i for i in row['issues'] if i['kind'] == 'effect_in_scope']) == (4 if misplaced else 0)
    assert not any(i.get('where') == 'asserted_quantities' for i in row['issues'])


def test_misplaced_effects_never_supply_an_estimate_or_hide_a_real_scope_quantity() -> None:
    statement = 'Mean age 24 years. Mean difference 3 hours.'
    age = asked('age', '24 years', 'years', '24', statistic='mean')
    effect = asked('duration', '3 hours', 'hours', '3', statistic='mean difference')
    row = claimed(statement, [None, effect, age], quantities_observed=[quantity('age', 'years', '24')])
    assert row['envelope']['assertion']['value']['state'] == 'unreported'
    assert [q['kind'] for q in row['envelope']['scope']['asserted']['quantities']] == ['age']
    assert {'asserted_quantity_malformed', 'effect_in_scope'} <= {i['kind'] for i in row['issues']}


def test_a_duration_estimate_beside_the_means_uses_the_checked_result() -> None:
    statement = 'Recovery took 14 versus 11 hours, mean difference 3 hours (95% CI 2 to 4 hours).'
    means = recorded_groups(('G1', 'intervention', '14', None, '32'), ('G2', 'comparator', '11', None, '31'))
    found = result(groups=means, outcome_kind='continuous', estimate=bound('3'), effect_measure=bound('Mean difference'),
                   precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('2'), 'high': bound('4')})
    found['fields']['units'] = bound('hour')
    item = claim(text=statement, assertion=ASSERTION, asserted_scope=dict(SCOPE, quantities=[
        asked('duration', '3 hours', 'hour', '3', statistic='MD'),
        asked('duration', '2 to 4 hours', 'hour', low='2', high='4', statistic='confidence interval')]))
    row = built({'claims': [item], 'study_results': [found]})[0][0]
    value = row['envelope']['assertion']['value']
    assert value['type'] == 'group_comparison'
    assert value['estimate']['value']['span']['text'] == '3'
    assert [value['estimate']['interval'][k]['span']['text'] for k in ('low', 'high')] == ['2', '4']
    assert not any(i.get('where') == 'asserted_quantities' for i in row['issues'])
    assert 'quantities' not in row['envelope']['scope']['asserted']


@pytest.mark.parametrize(('kind', 'words', 'unit', 'subject', 'result_unit'), [
    ('age', 'mean age 7 years', 'years', 'children', None),
    ('duration', 'mean treatment duration 7 days', 'days', 'treatment', 'days'),
    ('dose', 'mean dose 7 mg', 'mg', 'treatment', 'mg'),
])
def test_a_group_value_equal_to_a_scope_mean_cannot_take_its_words(
        kind: str, words: str, unit: str, subject: str, result_unit: str | None) -> None:
    statement = f'In children ({words}), the intervention score was 5.'
    means = recorded_groups(('G1', 'intervention', '5', None, '32'), ('G2', 'comparator', '7', None, '31'))
    observed = quantity(kind, unit, '7', statistic='mean', subject=subject)
    asserted = asked(kind, words, unit, '7', statistic='mean', subject=subject)
    found = result(groups=means, outcome_kind='continuous', quantities=[observed])
    if result_unit:
        found['fields']['units'] = bound(result_unit)
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=[asserted]), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]}, passage_text={'W1-p1': statement})[0][0]
    scope = row['envelope']['scope']
    for side in ('asserted', 'observed'):
        assert scope[side]['quantities'][0]['value']['decimal'] == '7'
    groups = row['envelope']['assertion']['value']['groups']
    assert groups[0]['mean']['span']['text'] == '5'
    assert 'mean' not in groups[1]
    assert not any(i['kind'] == 'effect_in_scope' for i in row['issues'])


def test_a_confidence_interval_for_age_describes_the_population() -> None:
    words = 'mean age 45 years, 95% CI 43 to 47 years'
    age = asked('age', words, 'years', low='43', high='47', statistic='95% CI')
    row = claimed(words, [age], quantities_observed=[quantity('age', 'years', low='43', high='47', statistic='95% CI')])
    for side in ('asserted', 'observed'):
        assert row['envelope']['scope'][side]['quantities'][0]['statistic'] == '95% CI'


@pytest.mark.parametrize('label', ['difference', 'difference in means', 'between-group difference', 'lower limit',
                                   'upper limit', '95% C.I.', 'mean change', 'group median', 'treatment effect'])
def test_effect_labels_in_either_scope_are_listed(label: str) -> None:
    recorded = asked('duration', '3 hours', 'hours', value='3', statistic=label)
    row = claimed('Recovery difference 3 hours.', [recorded],
                  quantities_observed=[quantity('duration', 'hours', '3', statistic=label)])
    assert [i['statistic'] for i in row['issues'] if i['kind'] == 'effect_in_scope'] == [label, label]


@pytest.mark.parametrize('words', ['difference 3 hours', 'treatment effect 3 hours', '95% CI, 2 to 4 hours', 'shorter by 3 hours'])
def test_an_outcome_duration_in_the_statement_is_not_a_missing_scope_field(words: str) -> None:
    found = result(estimate=bound('-3' if 'shorter' in words else '3'), effect_measure=bound('Mean difference'),
                   precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('2'), 'high': bound('4')})
    found['fields']['units'] = bound('hour')
    item = claim(text=f'Recovery ({words}).', asserted_scope=SCOPE, assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]})[0][0]
    assert not any(i.get('where') == 'asserted_quantities' for i in row['issues'])
    if 'shorter' in words:
        assert row['envelope']['assertion']['value']['state'] == 'unreported'


def test_group_medians_leave_scope_without_becoming_means() -> None:
    statement = 'Median recovery fell from 6 to 4 days during a 10-day course.'
    found = result(outcome_kind='continuous', effect_measure=bound('Median recovery time'),
                   qualitative=bound('Median recovery 6 versus 4 days.'),
                   quantities=[quantity('duration', 'days', v, statistic='median') for v in ('6', '4')])
    found['fields']['units'] = bound('day')
    medians = [asked('duration', '6 to 4 days', 'days', v, statistic='median') for v in ('6', '4')]
    course = asked('duration', '10-day course', 'days', '10', statistic='median', subject='treatment course')
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=[*medians, course]), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]}, passage_text={'W1-p1': statement})[0][0]
    assert [i['numbers'] for i in row['issues'] if i['kind'] == 'effect_in_scope'] == [['6'], ['4']] * 2
    scope = row['envelope']['scope']
    assert [q['subject'] for q in scope['asserted']['quantities']] == ['treatment course']
    assert 'quantities' not in scope['observed']
    assert 'groups' not in row['envelope']['assertion']['value']


def test_an_estimate_cannot_supply_a_group_mean_at_the_same_position() -> None:
    means = recorded_groups(('G1', 'intervention', '8', None, '32'), ('G2', 'comparator', '4', None, '31'))
    found = result(groups=means, outcome_kind='continuous', estimate=bound('4'), effect_measure=bound('Mean difference'))
    found['fields']['units'] = bound('days')
    difference = asked('duration', '4 days', 'days', '4', statistic='difference in means')
    item = claim(text='Intervention mean 8 (difference 4 days).', assertion=ASSERTION,
                 asserted_scope=dict(SCOPE, quantities=[difference]))
    row = built({'claims': [item], 'study_results': [found]})[0][0]
    value = row['envelope']['assertion']['value']
    assert value['estimate']['value']['span']['text'] == '4'
    assert 'mean' not in value['groups'][1]


@pytest.mark.parametrize('structured', [True, False])
def test_baseline_medians_are_not_outcomes_of_a_median_comparison(structured: bool) -> None:
    statement = ('Symptoms had lasted a median of 2 versus 3 days before randomisation. '
                 'Recovery took a median of 4 versus 6 days.')
    groups = recorded_groups(('G1', 'intervention', '4', None, '20'), ('G2', 'comparator', '6', None, '20'))
    pairs = [('2 versus 3 days', 'symptoms', '23'), ('4 versus 6 days', 'recovery', '46')]
    observed = [quantity('duration', 'days', v, statistic='median', subject=s) for _, s, pair in pairs for v in pair]
    asserted = [asked('duration', w, 'days', v, statistic='median', subject=s) for w, s, pair in pairs for v in pair]
    found = result(outcome_kind='continuous', effect_measure=bound('Median difference'), quantities=observed,
                   groups=groups if structured else [], qualitative=bound('Median recovery 4 versus 6 days.'))
    found['fields']['units'] = bound('days')
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=asserted), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]}, passage_text={'W1-p1': 'Before randomisation 2 days and 3 days.'})[0][0]
    assert all('mean' not in group for group in row['envelope']['assertion']['value'].get('groups', []))
    for side in ('observed', 'asserted'):
        assert [q['value']['decimal'] for q in row['envelope']['scope'][side]['quantities']] == ['2', '3']
    assert [i['numbers'] for i in row['issues'] if i['kind'] == 'effect_in_scope'] == [['4'], ['6']] * 2


@pytest.mark.parametrize('treatment', ['Antibiotics were given', 'Children received oral zinc',
                                       'Children were treated with oral antibiotics',
                                       'Children received vitamin D supplements'])
def test_equal_treatment_and_outcome_means_keep_their_own_words(treatment: str) -> None:
    statement = f'{treatment} for a mean of 5 versus 7 days, and fever lasted 5 versus 7 days.'
    groups = recorded_groups(('G1', 'intervention', '5', None, '20'), ('G2', 'comparator', '7', None, '20'))
    observed = [quantity('duration', 'days', v, statistic='mean', subject='antibiotics') for v in '57']
    asserted = [asked('duration', '5 versus 7 days', 'days', v, statistic='mean', subject='antibiotics') for v in '57']
    found = result(outcome_kind='continuous', effect_measure=bound('Mean difference'), quantities=observed, groups=groups)
    found['fields']['intervention'] = bound('Vitamin D supplements')
    found['fields']['units'] = bound('days')
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=asserted), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]}, passage_text={'W1-p1': 'Antibiotic duration 5 days and 7 days.'})[0][0]
    scope = row['envelope']['scope']
    for side in ('observed', 'asserted'):
        assert [q['value']['decimal'] for q in scope[side]['quantities']] == ['5', '7']
    assert [q['value']['span']['start'] for q in scope['asserted']['quantities']] == [statement.index(v) for v in '57']
    assert [g['mean']['span']['start'] for g in row['envelope']['assertion']['value']['groups']] == [
        statement.rindex(v) for v in '57']


@pytest.mark.parametrize('structured', [True, False])
def test_a_median_label_does_not_override_missing_or_different_group_values(structured: bool) -> None:
    groups = recorded_groups(('G1', 'intervention', '4', None, '20'), ('G2', 'comparator', '6', None, '20'))
    observed = [quantity('duration', 'days', v, statistic='median') for v in '23']
    found = result(outcome_kind='continuous', effect_measure=bound('Median difference'), quantities=observed,
                   groups=groups if structured else [], qualitative=bound('2 versus 3 days' if structured else '2 days (IQR 1 to 3)'))
    found['fields']['units'] = bound('days')
    issues = []
    kept = envelope_text.recorded_quantities([found], issues)
    assert [q['value']['decimal'] for q in kept] == ['2', '3']
    assert not issues


@pytest.mark.parametrize(('pair', 'removed'), [('46', True), ('23', False), ('24', False)])
def test_medians_can_share_a_table_column_but_not_borrow_from_neighbors(pair: str, removed: bool) -> None:
    table = 'Arm | Baseline | Median duration\nA | 2 | 4 (3)\nB | 3 | 6 (2)'
    observed = [quantity('duration', 'days', v, statistic='median') for v in pair]
    found = result(outcome_kind='continuous', effect_measure=bound('Median time'), quantities=observed,
                   groups=[], qualitative=bound(table))
    found['fields']['units'] = bound('days')
    issues = []
    kept = envelope_text.recorded_quantities([found], issues)
    assert [q['value']['decimal'] for q in kept] == ([] if removed else list(pair))
    assert [i['kind'] for i in issues] == (['effect_in_scope'] * 2 if removed else [])


@pytest.mark.parametrize(('intro', 'values', 'unit'), [
    ('Children who received probiotics had diarrhoea for', ('3.1', '4.1'), 'days'),
    ('Children given zinc remained symptomatic for', ('3.1', '4.1'), 'days'),
    ('Children given oral zinc experienced symptoms for', ('3.1', '4.1'), 'days'),
    ('Children given zinc for diarrhoea had loose stools for', ('3.1', '4.1'), 'days'),
    ('Recovery took', ('14', '14'), 'hours'),
    ('Recovery took', ('14', '11'), None),
])
def test_scope_rows_cannot_hide_a_written_pair_of_arm_means(
        intro: str, values: tuple[str, str], unit: str | None) -> None:
    word = unit or 'hours'
    first, second = values
    statement = f'{intro} a mean of {first} versus {second} {word}.'
    groups = recorded_groups(('G1', 'intervention', first, None, '30'), ('G2', 'comparator', second, None, '30'))
    scopes = [asked('duration', words, word, n, statistic='mean') for words, n in
              [(f'a mean of {first}', first), (f'{second} {word}', second)]]
    for asserted in ([], scopes):
        observed = [quantity('duration', word, n, statistic='mean') for n in values] if asserted else []
        found = result(outcome_kind='continuous', groups=groups, estimate=None, effect_measure=None, quantities=observed)
        found['fields']['units'] = bound(unit) if unit else None
        item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=asserted), assertion=ASSERTION)
        row = built({'claims': [item], 'study_results': [found]})[0][0]
        value = row['envelope']['assertion']['value']
        assert value['type'] == 'group_comparison'
        assert [g['mean']['decimal'] for g in value['groups']] == list(values)
        assert [g['mean']['span']['start'] for g in value['groups']] == [statement.index(first), statement.rindex(second)]
        assert 'quantities' not in row['envelope']['scope']['asserted']
        assert 'quantities' not in row['envelope']['scope']['observed']


@pytest.mark.parametrize('recorded', [True, False])
def test_median_positions_never_supply_group_means(recorded: bool) -> None:
    statement = 'Recovery took a median of 4 versus 6 days.'
    groups = recorded_groups(('G1', 'intervention', '4', None, '30'), ('G2', 'comparator', '6', None, '30'))
    found = result(outcome_kind='continuous', groups=groups, effect_measure=bound('Median difference'), estimate=bound('-2'))
    found['fields']['units'] = bound('days')
    rows = [asked('duration', statement, 'days', v, statistic='median') for v in '46'] if recorded else []
    item = claim(text=statement, asserted_scope=dict(SCOPE, quantities=rows), assertion=ASSERTION)
    row = built({'claims': [item], 'study_results': [found]})[0][0]
    assert row['envelope']['assertion']['value']['state'] == 'unreported'
    assert any(i['kind'] == 'value_not_stated' for i in row['issues'])
