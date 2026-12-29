import json
import re

import pytest
from jsonschema import Draft202012Validator

from canary import claim_envelopes
from canary import coverage_protocol as protocol
from canary import envelope_text

pytest_plugins = ['test_review_decisions_api']

SCOPE = {'population': 'Children with H. pylori infection', 'interventions': ['Synbiotic with triple therapy'],
         'comparators': ['Triple therapy alone'], 'setting': None, 'conditions': None, 'time': None,
         'quantities': [], 'time_point': None}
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


from canary import claim_envelopes as envelopes

EMPTY = {'studies': [], 'syntheses': []}
LEVELS = 'Table 2 gives each risk ratio with its 95% CI, and the interim analysis with its 98.6% CI.'


def bound(text, *ids):
    return {'value': text, 'paragraph_ids': list(ids)}


def result(identifier='R1', study='S1', **recorded):
    return {'id': identifier, 'study_id': study, 'source_ids': ['W1'],
            'outcome': {'id': 'O1', 'protocol_version': 'v1', 'name': 'Eradication'},
            'fields': {'intervention': bound('Synbiotic'), 'comparator': bound('Triple therapy'), 'setup': bound('Children')},
            'outcome_result': {'effect_measure': bound('Risk ratio'), 'time_point': bound('6 weeks'),
                               'estimate': dict(bound('1.22', 'W1-p1'), origin='reported'), **recorded}}


def study(identifier='S1', **fields):
    return {'id': identifier, 'reports': [{'reference_id': 'W1', 'kind': 'primary', 'identifiers': {'doi': '10.1000/x'}}],
            'registrations': [], 'characteristics': {'population': bound('Children aged 6 to 16'), 'setting': None}, **fields}


def value_issues(row):
    return [i for i in row['issues'] if not i['kind'].endswith('_not_recorded')]


def built(graph, *, null_applies=True, decided=None, **views):
    base = {'protocol_outcomes': [{'id': 'O1', 'protocol_version': 'v1', 'name': 'H. pylori eradication', 'unit': None}],
            'claims': [claim(text='Eradication was 1.22 times as likely with the synbiotic.')],
            'study_results': [result()], 'studies': [study()], 'syntheses': []}
    rows, studies, unsent = envelopes.build(dict(base, **graph), null_applies=null_applies,
                                    bias=views.get('bias', {}), missing=views.get('missing', {}),
                                    certainty=views.get('certainty', {}), decided=decided or {},
                                    passage_text={'W1-p1': LEVELS, **(views.get('passage_text') or {})})
    for row in rows:
        if row['envelope'] is not None:
            assert Draft202012Validator(envelopes.definition('envelope')).is_valid(row['envelope']), row['envelope']
    assert unsent == []
    return rows, studies


def test_an_envelope_holds_the_observed_scope_outcome_value_design_and_provenance():
    precision = {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('1.0'), 'high': bound('1.49')}
    rows, studies = built({'study_results': [result(precision=precision)]})
    envelope = rows[0]['envelope']
    assert envelope['scope']['observed'] == {'population': 'Children aged 6 to 16', 'interventions': ['Synbiotic'],
                                             'comparators': ['Triple therapy'], 'time': '6 weeks',
                                             'setting': {'state': 'not_applicable', 'note': 'Recorded as not applying.'},
                                             'conditions': {'state': 'not_applicable', 'note': 'Recorded as not applying.'},
                                             'quantities': [{'kind': 'duration', 'value': {'decimal': '6'}, 'unit': 'weeks'}]}
    assert rows[0]['scope_notes'] == ["Population for R1 is study S1's population."]
    assert envelope['outcome'] == {'name': 'H. pylori eradication', 'metric': 'Risk ratio', 'time_point': '6 weeks',
                                   'unit': {'state': 'not_applicable', 'note': 'Recorded as not applying.'}}
    assert envelope['assertion']['value'] == {'type': 'quantitative',
                                              'number': {'decimal': '1.22', 'span': {'start': 16, 'end': 20, 'text': '1.22'}}}
    assert envelope['assertion']['uncertainty'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert {'kind': 'value_not_stated', 'where': '/assertion/uncertainty/high', 'decimal': '1.49'} in rows[0]['issues']
    assert envelope['design'] == {'study_ids': ['doi:10.1000/x']}
    assert envelope['provenance'] == {'evidence_ids': ['E1'], 'source_ids': ['W1'], 'derivation': {'kind': 'reported'}}
    assert rows[0]['passages']['R1']['outcome_result/estimate'] == {'passage_ids': ['W1-p1'], 'report_copies': []}
    assert studies[0]['id'] == 'doi:10.1000/x' and studies[0]['identifiers']['reports'][0]['main'] is True


def test_the_population_falls_back_to_the_results_system_and_says_so():
    rows, _ = built({'studies': [study(characteristics={})]})
    assert rows[0]['envelope']['scope']['observed']['population'] == 'Children'
    assert rows[0]['scope_notes'] == ["Population for R1 is the result's system, as the study records no population."]


def test_no_value_states_map_to_resolvent_states_and_not_measured_is_never_unreported():
    texts = envelopes.Values(True)
    assert texts.text({'state': 'measured_not_reported'}) == {'state': 'unreported'}
    assert texts.text({'state': 'unclear'}) == {'state': 'unknown'}
    assert texts.text({'state': 'not_measured'}) == {'state': 'not_applicable', 'note': 'Not measured by the study.'}
    assert texts.text(None) == {'state': 'not_applicable', 'note': 'Recorded as not applying.'}
    assert envelopes.Values(False).text(None) is None


def test_a_run_from_before_field_states_leaves_null_fields_out():
    rows, _ = built({'studies': [study()]}, null_applies=False)
    assert 'setting' not in rows[0]['envelope']['scope']['observed']
    assert 'unit' not in rows[0]['envelope']['outcome']


def test_differing_values_are_named_and_lists_are_merged():
    graph = {'study_results': [result(), dict(result('R2', 'S2'), fields={'intervention': bound('Probiotic')})],
             'studies': [study(), study('S2', characteristics={'population': bound('Adults')},
                                        reports=[{'reference_id': 'W2', 'kind': 'primary', 'identifiers': {'pmid': '42'}}])],
             'syntheses': [{'id': 'Y1', 'claim_ids': ['C1'], 'study_result_ids': ['R1', 'R2'], 'study_ids': ['S1', 'S2'],
                            'method': {'kind': 'narrative', 'description': 'Both favoured the synbiotic.'}}]}
    observed = built(graph)[0][0]['envelope']['scope']['observed']
    assert observed['interventions'] == ['Synbiotic', 'Probiotic']
    assert observed['population'] == {'state': 'unknown', 'note': 'The study results record different values for '
                                                                  'population: Children aged 6 to 16; Adults.'}


def test_a_value_that_is_not_a_plain_decimal_is_sent_without_a_number_and_listed():
    rows, _ = built({'study_results': [result(estimate=bound('RR 1.22 (95% CI 1.0-1.49)'))]})
    assert rows[0]['envelope']['assertion']['value']['number'] == {
        'state': 'unknown', 'note': 'Recorded as "RR 1.22 (95% CI 1.0-1.49)", which is not a plain decimal.'}
    assert value_issues(rows[0]) == [{'kind': 'value_not_decimal', 'where': 'estimate', 'text': 'RR 1.22 (95% CI 1.0-1.49)'}]


def statistics(status):
    return {'statistics': {'analyses': [{'model': 'random', 'primary': True, 'estimate': '1.18', 'lower': '1.04', 'upper': '1.34'},
                                        {'model': 'fixed', 'primary': False, 'estimate': '1.20', 'lower': '1.1', 'upper': '1.3'}]},
            'reproduction': [{'model': 'random', 'status': status}, {'model': 'fixed', 'status': 'reproduced'}]}


POOLED = 'Pooled, eradication was 1.18 times as likely (95% CI 1.04 to 1.34).'


def synthesis_graph(**fields):
    return {'claims': [claim(text=POOLED)], 'syntheses': [{'id': 'Y1', 'claim_ids': ['C1'], 'study_result_ids': ['R1'], 'study_ids': ['S1'],
                           'outcome': 'H. pylori eradication', 'comparison': 'Synbiotic against triple therapy',
                           'method': {'kind': 'statistical', 'description': 'Random effects.'}, **fields}]}


def test_a_synthesis_gives_the_value_type_the_claim_records():
    def value(value_type, **fields):
        model = claim(text='Eradication rose: 1.18 (1.04 to 1.34).', assertion=dict(ASSERTION, value_type=value_type, **fields))
        rows, _ = built(dict(synthesis_graph(effect_measure='Risk ratio', explanation={'direction': 'Favours synbiotic.'},
                                             **statistics('reproduced')), claims=[model]))
        return rows[0]['envelope']['assertion'], rows[0]['issues']
    found, _ = value('interval')
    assert found['value'] == {'type': 'interval', 'low': {'decimal': '1.04', 'span': {'start': 24, 'end': 28, 'text': '1.04'}},
                              'high': {'decimal': '1.34', 'span': {'start': 32, 'end': 36, 'text': '1.34'}}}
    assert 'uncertainty' not in found
    found, _ = value('distributional')
    assert found['value']['type'] == 'distributional' and found['value']['statistic'] == 'Risk ratio'
    assert found['value']['centre']['decimal'] == '1.18' and found['uncertainty']['high']['decimal'] == '1.34'
    found, _ = value('directional', direction='increase')
    assert found['value'] == {'type': 'directional', 'direction': 'increase'} and 'uncertainty' not in found
    found, _ = value('boolean', present=True)
    assert found['value'] == {'type': 'boolean', 'present': True}
    found, _ = value('qualitative')
    assert found['value'] == {'type': 'qualitative', 'text': 'Favours synbiotic.'}
    found, _ = value('quantitative')
    assert found['value']['number']['decimal'] == '1.18'
    rows, _ = built(dict(synthesis_graph(), claims=[claim(assertion=dict(ASSERTION, value_type='interval'), study_result_ids=[])]))
    assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown'
    assert {'kind': 'value_type_not_in_result', 'value_type': 'interval', 'synthesis_id': 'Y1'} in rows[0]['issues']


def test_a_synthesis_without_statistics_never_replaces_the_claims_own_result():
    text = 'Eradication was 1.22 times as likely with the synbiotic.'
    plain, _ = built({'claims': [claim(text=text)]})
    for method in ('narrative', 'swim', 'imported'):
        rows, _ = built(dict(synthesis_graph(statistics=None, method={'kind': method}), claims=[claim(text=text)]))
        assert rows[0]['envelope']['assertion']['value'] == plain[0]['envelope']['assertion']['value'], method
        assert rows[0]['envelope']['assertion']['value']['number']['span']['text'] == '1.22'
        assert not any(i['kind'] == 'value_type_not_in_result' for i in rows[0]['issues'])
    pooled, _ = built(dict(synthesis_graph(**statistics('reproduced')), claims=[claim(text=POOLED)]))
    assert pooled[0]['envelope']['assertion']['value']['number']['decimal'] == '1.18'
    both = dict(synthesis_graph(statistics=None, method={'kind': 'narrative'}), claims=[claim(text=text, study_result_ids=['R1', 'R2'])],
                study_results=[result(), dict(result(), id='R2')])
    rows, _ = built(both)
    assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown'
    assert {'kind': 'several_results_synthesis_without_statistics', 'synthesis_id': 'Y1',
            'study_result_ids': ['R1', 'R2']} in rows[0]['issues']


def test_a_claim_on_several_own_results_takes_the_one_whose_outcome_numbers_it_writes():
    precision = {'kind': 'confidence_interval', 'level': bound('98.6'), 'low': bound('0.88'), 'high': bound('3.04')}
    diarrhoea = result('R2', estimate=dict(bound('1.64', 'W1-p2'), origin='reported'), precision=precision)
    text = 'Diarrhoea occurred more often with ondansetron (RR 1.64; 98.6% CI 0.88–3.04) in children aged 1–6 years.'
    for syntheses in ([], synthesis_graph(statistics=None, method={'kind': 'narrative'})['syntheses']):
        rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), diarrhoea],
                         'syntheses': syntheses})
        assertion = rows[0]['envelope']['assertion']
        assert assertion['value']['number']['span']['text'] == '1.64'
        assert [assertion['uncertainty'][end]['span']['text'] for end in ('low', 'high')] == ['0.88', '3.04']
        assert {'kind': 'own_result_chosen', 'study_result_id': 'R2', 'study_result_ids': ['R1', 'R2']} in rows[0]['issues']
        assert not any(i['kind'].startswith('several_results') for i in rows[0]['issues'])


def test_no_own_result_is_named_for_a_value_peoples_decisions_set():
    precision = {'kind': 'confidence_interval', 'level': bound('98.6'), 'low': bound('0.88'), 'high': bound('3.04')}
    diarrhoea = result('R2', estimate=dict(bound('1.64', 'W1-p2'), origin='reported'), precision=precision)
    text = 'Diarrhoea occurred more often with ondansetron (RR 1.64; 98.6% CI 0.88–3.04).'
    graph = {'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), diarrhoea]}
    entries = [{'id': 'e1', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='quantitative')})},
               {'id': 'e2', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='qualitative')})}]
    rows, _ = built(graph, decided=envelopes.decided_envelopes(entries))
    assert rows[0]['recorded_by']['assertion'] == 'people disagree'
    assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown'
    assert not [i for i in rows[0]['issues'] if i['kind'] == 'own_result_chosen']


def test_a_lone_whole_number_a_tie_or_a_sign_picks_no_own_result():
    counted = result('R2', estimate=dict(bound('51', 'W1-p2'), origin='reported'))
    negative = result('R2', estimate=dict(bound('-21.3', 'W1-p2'), origin='reported'))
    for text, second in (('A review of 51 publications found eradication more likely.', counted),
                         ('Eradication was 1.22 times as likely with the synbiotic.', result('R2')),
                         ('Duration was 21.3 hours shorter with probiotics.', negative)):
        rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), second]})
        assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown', text
        assert {'kind': 'several_results_without_synthesis', 'study_result_ids': ['R1', 'R2']} in rows[0]['issues']
        assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues'])


def test_a_dose_or_an_age_the_statement_writes_picks_no_own_result():
    dosed = result('R2', estimate=dict(bound('0.15', 'W1-p2'), origin='reported'))
    aged = result('R2', estimate=dict(bound('6', 'W1-p2'), origin='reported'),
                  groups=[{'group_id': 'G1', 'size': bound('12')}])
    for text, second in (('Children given 0.15 mg/kg had less pain.', dosed),
                         ('Children aged 6–12 years had less pain.', aged),
                         ('At ages 6–12, children had less pain.', aged)):
        rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), second]})
        assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown', text
        assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues']), text
    text = 'Pain was less likely (RR 0.15, 95% CI 0.05–0.40) in children given 0.15 mg/kg.'
    bounded = result('R2', estimate=dict(bound('0.15', 'W1-p2'), origin='reported'),
                     precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('0.05'), 'high': bound('0.40')})
    rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), bounded]})
    assert {'kind': 'own_result_chosen', 'study_result_id': 'R2', 'study_result_ids': ['R1', 'R2']} in rows[0]['issues']


def test_doses_ages_and_confidence_levels_in_any_common_form_pick_no_own_result():
    dosed = result('R2', estimate=dict(bound('0.15', 'W1-p2'), origin='reported'))
    aged = result('R2', estimate=dict(bound('6.5', 'W1-p2'), origin='reported'))
    level = result('R2', estimate=dict(bound('95.5', 'W1-p2'), origin='reported'))
    for text, second in (('Children were given 0.15–0.30 mg/kg.', dosed), ('Children were given 0.15 to 0.30 mg.', dosed),
                         ('Children received a 0.15-mg dose.', dosed), ('Children aged 6.5 years improved.', aged),
                         ('The 6.5-year-old children improved.', aged), ('Children 6.5 years old improved.', aged),
                         ('Children with a mean age of 6.5 years improved.', aged), ('At age 6.5, children improved.', aged),
                         ('Pain fell, 95.5% CI not given.', level), ('Pain fell (95.5% confidence interval).', level)):
        rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), second]})
        assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown', text
        assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues']), text


def test_a_written_estimate_outweighs_interval_bounds_and_levels_another_result_records():
    upper = result('R2', estimate=dict(bound('1.65', 'W1-p2'), origin='reported'))
    upper['fields']['value'] = bound('RR 1.65 (95% CI)', 'W1-p2')
    for text, low, high in (('The RR was 1.22 (95% CI 0.88–1.65).', '0.88', '1.65'),
                            ('The RR was 1.22 (95% CI 0.88 to 1.65).', '0.88', '1.65'),
                            ('The RR was 1.22 (95% CI 1.65–2.10).', '1.65', '2.10')):
        first = result(precision={'kind': 'confidence_interval', 'level': bound('95'), 'low': bound(low), 'high': bound(high)})
        rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [first, upper]})
        assert {'kind': 'own_result_chosen', 'study_result_id': 'R1', 'study_result_ids': ['R1', 'R2']} in rows[0]['issues'], text
        assert rows[0]['envelope']['assertion']['value']['number']['decimal'] == '1.22', text
    text = 'Risk ratios were 1.22 for one outcome and 1.65 for another.'
    rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), upper]})
    assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues'])


def test_one_number_that_equals_a_results_never_picks_it_in_any_phrasing():
    def one(value):
        return result('R2', estimate=dict(bound(value, 'W1-p2'), origin='reported'))
    for text, value in (('Eradication improved (p < 0.05).', '0.05'), ('Eradication improved (p = 0.03).', '0.03'),
                        ('Eradication improved (P<.05).', '0.05'), ('Eradication improved (95% CI 1.01–1.65).', '1.65'),
                        ('In children whose mean age was 6.5 years, eradication improved.', '6.5'),
                        ('At a median age of 6.5, eradication improved.', '6.5'),
                        ('Eradication was 1.65 times as likely.', '1.65')):
        rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [result(), one(value)]})
        assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown', text
        assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues']), text


def test_one_place_counts_once_however_many_of_a_results_numbers_it_writes():
    first = result('R1', estimate=dict(bound('1.2', 'W1-p1'), origin='reported'))
    first['fields']['value'] = bound('1.20', 'W1-p1')
    second = result('R2', estimate=dict(bound('1.60', 'W1-p2'), origin='reported'))
    text = 'RR was 1.20 for one outcome and 1.60 for another.'
    rows, _ = built({'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [first, second]})
    assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown'
    assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues'])


def test_people_who_recorded_the_assertion_keep_a_claim_on_several_own_results_unchosen():
    groups = [{'group_id': 'G1', 'events': bound('27', 'W1-p1'), 'denominator': bound('35', 'W1-p1')},
              {'group_id': 'G2', 'events': bound('20', 'W1-p1'), 'denominator': bound('34', 'W1-p1')}]
    first = result('R1', estimate=dict(bound('0.41', 'W1-p1'), origin='reported'), groups=groups)
    text = 'Pain resolved in 27/35 children with the synbiotic versus 20/34 with triple therapy.'
    graph = {'claims': [claim(text=text, study_result_ids=['R1', 'R2'])], 'study_results': [first, result('R2')]}
    rows, _ = built(graph)
    assert {'kind': 'own_result_chosen', 'study_result_id': 'R1', 'study_result_ids': ['R1', 'R2']} in rows[0]['issues']
    both = [{'id': 'e1', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='quantitative')})},
            {'id': 'e2', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='qualitative')})}]
    one = [{'id': 'e1', 'decision': envelope_decision({'assertion': ASSERTION})}]
    for entries, by in ((both, 'people disagree'), (one, 'person')):
        rows, _ = built(graph, decided=envelopes.decided_envelopes(entries))
        assert rows[0]['recorded_by']['assertion'] == by
        assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown', by
        assert not any(i['kind'] == 'own_result_chosen' for i in rows[0]['issues']), by


def test_the_numbers_that_choose_an_own_result_are_its_outcome_numbers_only():
    prose = {'id': 'R3', 'fields': {'value': bound('33/119 (27.7%) versus 20/118 (16.9%); RR 1.64, 98.6% CI 0.88–3.04'),
                                    'setup': bound('Children aged 1–6 years given 0.15 mg/kg')},
             'outcome_result': {'groups': [{'group_id': 'G1', 'events': bound('33'), 'denominator': bound('119'),
                                            'size': bound('120'), 'value': bound('-2.5')}],
                                'estimate': {'value': '0.41', 'document_versions': [{'text_sha256': '2468276c4'}],
                                             'paragraph_ids': ['W2553337169-p0047']},
                                'time_point': bound('24 hours'), 'quantities': [bound('238')]}}
    assert envelopes.outcome_numbers(prose) == {'33', '119', '27.7', '20', '118', '16.9', '1.64', '98.6', '0.88', '3.04',
                                                '120', '-2.5', '0.41'}


def test_a_pooled_value_is_not_sent_once_a_result_it_used_is_corrected():
    stale = {'kind': 'synthesis_uses_corrected_value', 'section': 'syntheses', 'synthesis_id': 'Y1', 'study_result_id': 'R1',
             'edition': 2}
    rows, _ = built(dict(synthesis_graph(**statistics('reproduced')), binding_issues=[stale]))
    assertion = rows[0]['envelope']['assertion']
    assert assertion['value']['state'] == 'unknown' and 'uncertainty' not in assertion
    assert {'kind': 'synthesis_uses_corrected_value', 'synthesis_id': 'Y1', 'study_result_ids': ['R1'], 'edition': 2} in rows[0]['issues']
    rows, _ = built(dict(synthesis_graph(**statistics('reproduced')), binding_issues=[dict(stale, synthesis_id='Y9')]))
    assert rows[0]['envelope']['assertion']['value']['number']['decimal'] == '1.18'


def test_the_bundle_and_the_decisions_are_read_under_one_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from canary import review_history
    held = []
    @contextmanager
    def reading(root):
        held.append('lock')
        yield
        held.append('unlock')
    monkeypatch.setattr(review_history, 'reading', reading)
    monkeypatch.setattr(review_history, '_base', lambda root: held.append('base') or ('b1', None))
    @contextmanager
    def directory(*args):
        yield tmp_path
    monkeypatch.setattr(review_history, '_directory', directory)
    assert review_history.snapshot(tmp_path, before=lambda: held.append('view') or 'seen')[2] == 'seen'
    assert held == ['lock', 'view', 'base', 'unlock']
    held.clear()
    assert review_history.snapshot(tmp_path, before=lambda: None) == (None, [], None)
    assert held == ['lock', 'unlock']


def test_a_synthesis_sends_its_primary_pooled_estimate_only_when_canary_reproduced_it():
    rows, _ = built(synthesis_graph(**statistics('reproduced')))
    assertion = rows[0]['envelope']['assertion']
    assert assertion['value'] == {'type': 'quantitative', 'number': {
        'decimal': '1.18', 'span': {'start': POOLED.index('1.18'), 'end': POOLED.index('1.18') + 4, 'text': '1.18'}}}
    assert assertion['uncertainty']['low']['decimal'] == '1.04' and assertion['uncertainty']['level']['state'] == 'unreported'
    assert rows[0]['synthesis_id'] == 'Y1' and rows[0]['envelope']['outcome']['comparison'] == 'Synbiotic against triple therapy'
    rows, _ = built(synthesis_graph(**statistics('differs')))
    assert rows[0]['envelope']['assertion']['value']['state'] == 'unknown' and 'uncertainty' not in rows[0]['envelope']['assertion']
    assert value_issues(rows[0]) == [{'kind': 'pooled_estimate_not_reproduced', 'synthesis_id': 'Y1', 'model': 'random',
                                  'status': 'differs'}]


def test_a_synthesis_in_words_gives_a_qualitative_or_directional_value_and_no_number():
    words = synthesis_graph(statistics=None, explanation={'direction': 'Favours the synbiotic.'}, method={'kind': 'narrative'})
    words['claims'] = [claim(text=POOLED, study_result_ids=[])]
    assert built(words)[0][0]['envelope']['assertion']['value'] == {'type': 'qualitative', 'text': 'Favours the synbiotic.'}
    directional = dict(ASSERTION, value_type='directional', direction='increase')
    rows, _ = built(dict(words, claims=[claim(text='Eradication increased.', assertion=directional, study_result_ids=[])]))
    assert rows[0]['envelope']['assertion'] == {'relation': 'comparative', 'value': {'type': 'directional', 'direction': 'increase'}}


def test_assessments_left_out_are_sent_as_not_assessed_with_the_reason():
    view = lambda **f: {'subject_id': 'x', 'current': [], 'proposals': [], 'disputed': False, **f}
    rows, _ = built(synthesis_graph(**statistics('reproduced')),
                    bias={'studies': [{'study_id': 'S1', 'assessments': [view(proposals=[{}])]}]},
                    missing={'syntheses': [{'synthesis_id': 'Y1', 'missing_results': view(disputed=True)}]},
                    certainty={'syntheses': []})
    judged = {a['kind']: a['judgement'] for a in rows[0]['envelope']['assessments']}
    assert judged == {'study_bias': {'state': 'unknown', 'note': 'Not assessed: only a proposal no one has decided.'},
                      'missing_results_bias': {'state': 'unknown', 'note': 'Not assessed: the current missing-results '
                                                                           'assessments disagree and no resolution was recorded.'},
                      'certainty': {'state': 'unknown', 'note': 'Not assessed: no certainty rating was recorded.'}}


def test_a_study_without_an_identifier_is_listed_and_not_named_in_the_design():
    rows, studies = built({'studies': [dict(study(), reports=[])]})
    assert rows[0]['envelope']['design']['state'] == 'unknown' and studies == []
    assert {'kind': 'study_without_identifier', 'study_ids': ['S1']} in rows[0]['issues']
    assert {'kind': 'bias_not_sent', 'study_id': 'S1',
            'reason': 'The study has no study record that can be sent, so the assessment cannot name it.'} in rows[0]['issues']


def test_a_registration_names_the_study_before_its_report():
    registered = study(registrations=[{'registry': 'nct', 'number': 'NCT01234567'}, {'registry': 'nct', 'number': 'NCT1'}])
    rows, studies = built({'studies': [registered]})
    assert rows[0]['envelope']['design'] == {'study_ids': ['nct:NCT01234567']}
    assert studies[0]['identifiers']['registrations'] == ['nct:NCT01234567']


def test_the_fixture_review_gives_valid_envelopes():
    import tempfile
    from pathlib import Path

    import romyasamit_review as fixture

    from canary import review_history
    from canary.dashboard import research_bundle
    workspace = Path(tempfile.mkdtemp()) / 'r'
    workspace.mkdir()
    fixture.build(workspace)
    last = 'initial'
    for request_id, decision in fixture.decisions(workspace):
        last = review_history.append(workspace, decision, request_id=request_id, expected_last_entry=last)
    edition = review_history.edition(workspace)
    found = envelopes.read(research_bundle(workspace), workspace, edition['entries'], None, edition['last_entry'])
    assert found['counts']['claims'] == 2 and found['edition']['number'] == 1
    for row in found['claims']:
        assert Draft202012Validator(envelopes.definition('envelope')).is_valid(row['envelope'])
    synthesised = next(r for r in found['claims'] if r['claim_id'] == 'C2')
    assert {a['kind'] for a in synthesised['envelope']['assessments']} == {'study_bias', 'missing_results_bias', 'certainty'}


def test_an_identifier_that_does_not_fit_its_1_4_pattern_does_not_name_a_study():
    assert envelopes.study_key(study(reports=[{'reference_id': 'W1', 'kind': 'primary', 'identifiers': {'doi': '10.1/x'}}])) is None
    assert envelopes.study_key(study(reports=[{'reference_id': 'W1', 'kind': 'primary',
                                               'identifiers': {'doi': '10.1/x', 'pmid': '123'}}])) == 'pmid:123'


def test_two_studies_with_one_identifier_are_listed():
    graph = {'study_results': [result(), result('R2', 'S2')], 'studies': [study(), study('S2')],
             'syntheses': [{'id': 'Y1', 'claim_ids': ['C1'], 'study_result_ids': ['R1', 'R2'], 'study_ids': ['S1', 'S2'],
                            'method': {'kind': 'narrative', 'description': 'Both favoured the synbiotic.'}}]}
    rows, _ = built(graph)
    assert rows[0]['envelope']['design'] == {'study_ids': ['doi:10.1000/x']}
    assert {'kind': 'studies_share_identifier', 'key': 'doi:10.1000/x', 'study_ids': ['S1', 'S2']} in rows[0]['issues']


PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}


def envelope_decision(found, status='accepted', claim_id='C1'):
    return {'subject': f'Envelope of {claim_id}', 'subject_id': f'envelope:{claim_id}', 'judgement': 'Recorded',
            'status': status, 'reason': 'The statement compares two arms.', 'evidence': ['The claim text.'],
            'proposed_by': PERSON if status == 'proposed' else None, 'decided_by': None if status == 'proposed' else PERSON,
            'checked_by': None, 'envelope': found}


def test_a_person_records_a_claims_asserted_scope_and_assertion_which_replace_the_models():
    from canary import review_decisions
    review_decisions.validate(envelope_decision({'assertion': ASSERTION}))
    review_decisions.validate(envelope_decision({'asserted_scope': SCOPE, 'assertion': ASSERTION}))
    for wrong in ({}, {'assertion': dict(ASSERTION, relation='correlational')}, {'scope': SCOPE}):
        try:
            review_decisions.validate(envelope_decision(wrong))
        except ValueError:
            continue
        raise AssertionError(wrong)
    model = dict(SCOPE, population='Adults')
    entries = [{'id': 'e1', 'decision': envelope_decision({'asserted_scope': SCOPE})},
               {'id': 'e2', 'decision': envelope_decision({'assertion': ASSERTION}, status='proposed')},
               {'id': 'e3', 'decision': envelope_decision({'assertion': ASSERTION}, claim_id='C9')}]
    graph = {'claims': [claim(asserted_scope=model, assertion=dict(ASSERTION, relation='causal'))],
             'studies': [study(characteristics={'population': bound('Children aged 6 to 16'), 'setting': None,
                                                'design': bound('Randomised controlled trial')})]}
    rows, _ = built(graph, decided=envelopes.decided_envelopes(entries))
    assert rows[0]['envelope']['scope']['asserted'] == {'population': 'Children with H. pylori infection',
                                                        'interventions': ['Synbiotic with triple therapy'],
                                                        'comparators': ['Triple therapy alone']}
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    assert rows[0]['recorded_by'] == {'asserted_scope': 'person', 'assertion': 'model'}
    assert rows[0]['decision'] == {'entry_id': 'e1', 'entry_ids': ['e1'], 'decided_by': PERSON}
    assert set(envelopes.decided_envelopes(entries)) == {'C1', 'C9'}


def test_a_replaced_or_rejected_envelope_decision_no_longer_stands():
    entries = [{'id': 'e1', 'decision': envelope_decision({'asserted_scope': SCOPE})},
               {'id': 'e2', 'replaces': 'e1', 'decision': envelope_decision({'asserted_scope': SCOPE}, status='rejected')}]
    assert envelopes.decided_envelopes(entries) == {}


def test_a_claim_with_no_study_result_keeps_its_asserted_scope():
    rows, _ = built({'claims': [claim(study_result_ids=[], asserted_scope=SCOPE)]})
    assert rows[0]['envelope']['scope'] == {'asserted': {k: v for k, v in SCOPE.items() if v not in (None, [])}}


def anchored(text, **recorded):
    precision = {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('1.0'), 'high': bound('1.49')}
    rows, _ = built({'claims': [claim(text=text)], 'study_results': [result(precision=precision, **recorded)]})
    return rows[0]


def test_a_recorded_confidence_level_outside_0_to_100_is_sent_as_unknown_and_listed():
    precision = {'kind': 'confidence_interval', 'level': bound('195'), 'low': bound('1.0'), 'high': bound('1.49')}
    rows, _ = built({'claims': [claim(text='Eradication was more likely (RR 1.22, 195% CI 1.0 to 1.49).')],
                     'study_results': [result(precision=precision)]})
    uncertainty = rows[0]['envelope']['assertion']['uncertainty']
    assert uncertainty['level'] == {'state': 'unknown', 'note': 'The recorded confidence level is not above 0 and at most 100.'}
    assert {'kind': 'level_out_of_range', 'level': '195'} in rows[0]['issues']
    assert [uncertainty[end]['span']['text'] for end in ('low', 'high')] == ['1.0', '1.49']
    assert rows[0]['anchors'] == {'values': 3, 'anchored': 3}


def test_each_value_is_tied_to_the_one_place_the_claim_writes_it():
    row = anchored('Eradication was more likely with the synbiotic (RR 1.22, 95% CI 1.0 to 1.49).')
    assertion = row['envelope']['assertion']
    statement = row['statement']
    for found in (assertion['value']['number'], assertion['uncertainty']['level'], assertion['uncertainty']['low'],
                  assertion['uncertainty']['high']):
        assert statement[found['span']['start']:found['span']['end']] == found['decimal']
    assert row['anchors'] == {'values': 4, 'anchored': 4} and value_issues(row) == []


def test_a_value_the_claim_does_not_write_or_writes_twice_keeps_no_span_and_is_listed():
    row = anchored('Eradication rose from 1.0 to 1.0 with the synbiotic, a risk ratio of 1.23.')
    assertion = row['envelope']['assertion']
    assert assertion['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert 'span' not in assertion['uncertainty']['low']
    assert assertion['uncertainty']['high'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert value_issues(row) == [
        {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': '1.22'},
        {'kind': 'value_not_stated', 'where': '/assertion/uncertainty/high', 'decimal': '1.49'},
        {'kind': 'value_ambiguous_in_claim', 'where': '/assertion/uncertainty/low', 'decimal': '1.0', 'places': 2}]
    assert row['anchors'] == {'values': 1, 'anchored': 0}


def test_a_number_inside_a_longer_number_is_not_its_place():
    row = anchored('The risk ratio was 11.22, with 95% CI 1.0 to 1.49.')
    assert row['envelope']['assertion']['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': '1.22'} in row['issues']


def test_a_span_is_checked_against_the_statement_before_it_is_served():
    found = {'decimal': '1.22', 'span': {'start': 0, 'end': 4, 'text': '1.22'}}
    assert envelopes.check_span('1.22 times', found)
    assert not envelopes.check_span('1.23 times', found)
    assert not envelopes.check_span('1.22', dict(found, span={'start': 0, 'end': 9, 'text': '1.22'}))
    assert not envelopes.check_span('1.25', {'decimal': '1.22', 'span': {'start': 0, 'end': 4, 'text': '1.25'}})


def test_each_assertion_gives_its_relation_and_value_type_and_says_when_none_was_recorded():
    rows, _ = built({})
    assert rows[0]['envelope']['assertion']['relation'] == {'state': 'unknown', 'note': 'No relation was recorded for this claim.'}
    assert {'kind': 'relation_not_recorded'} in rows[0]['issues'] and {'kind': 'value_type_not_recorded'} in rows[0]['issues']
    assert rows[0]['envelope']['assertion']['value']['type'] == 'quantitative'
    words = {'study_results': [result(estimate=None, qualitative=bound('Fewer relapses'))]}
    assert built(words)[0][0]['envelope']['assertion']['value'] == {'type': 'qualitative', 'text': 'Fewer relapses'}


TYPED = 'Eradication was 1.22 times as likely, from 0.9 to 1.5 across arms.'


def typed(kind, **recorded):
    rows, _ = built({'claims': [claim(text=TYPED, assertion=dict(ASSERTION, value_type=kind, **recorded))],
                     'study_results': [result(precision={'kind': 'range', 'low': bound('0.9'), 'high': bound('1.5')})]})
    return rows[0]


def test_each_value_type_takes_its_value_from_the_result_or_the_claims_record():
    assert typed('distributional')['envelope']['assertion']['value'] == {
        'type': 'distributional', 'statistic': 'Risk ratio',
        'centre': {'decimal': '1.22', 'span': {'start': 16, 'end': 20, 'text': '1.22'}}}
    assert typed('interval')['envelope']['assertion']['value'] == {
        'type': 'interval', 'low': {'decimal': '0.9', 'span': {'start': TYPED.index('0.9'), 'end': TYPED.index('0.9') + 3, 'text': '0.9'}},
        'high': {'decimal': '1.5', 'span': {'start': TYPED.index('1.5'), 'end': TYPED.index('1.5') + 3, 'text': '1.5'}}}
    assert typed('directional', direction='increase')['envelope']['assertion']['value'] == {'type': 'directional',
                                                                                           'direction': 'increase'}
    assert typed('boolean', present=True)['envelope']['assertion']['value'] == {'type': 'boolean', 'present': True}
    assert typed('quantitative')['envelope']['assertion']['relation'] == 'comparative'
    quantitative = typed('quantitative')
    assert quantitative['issues'] == []
    assert quantitative['envelope']['assertion']['uncertainty'] == {
        'state': 'unknown', 'note': 'The study reports a range. Canary keeps this precision in the study result and omits it from the envelope.'}


def test_a_value_type_the_result_cannot_give_is_listed():
    rows, _ = built({'claims': [claim(assertion=dict(ASSERTION, value_type='interval'))]})
    assert {'kind': 'value_type_not_in_result', 'value_type': 'interval', 'study_result_id': 'R1'} in rows[0]['issues']
    assert rows[0]['envelope']['assertion']['value']['low']['state'] == 'unknown'


def test_a_claim_is_still_sent_when_its_envelope_cannot_be_built_or_is_not_valid(monkeypatch):
    def broken(*args, **kwargs):
        raise KeyError('estimate')
    monkeypatch.setattr(envelopes, 'outcome', broken)
    rows, _ = built({})
    assert rows[0]['envelope'] is None and rows[0]['statement'] == 'Eradication was 1.22 times as likely with the synbiotic.'
    assert rows[0]['issues'] == [{'kind': 'envelope_not_built', 'error': "KeyError: 'estimate'"}]
    monkeypatch.setattr(envelopes, 'outcome', lambda *args: {'name': ''})
    rows, _ = built({})
    assert rows[0]['envelope'] is None and rows[0]['issues'][-1]['kind'] == 'envelope_not_valid'
    assert rows[0]['reason'] == 'The envelope built for this claim does not meet the 1.6 schema, so none is sent.'


def test_a_withdrawn_claim_is_listed_with_no_envelope():
    rows, _ = built({'claims': [claim(corrected={'outcome': 'withdrawn'})]})
    assert rows[0]['envelope'] is None and rows[0]['reason'] == 'The claim was withdrawn by a value correction.'


def test_a_study_record_that_does_not_meet_the_schema_is_listed_not_dropped(monkeypatch):
    monkeypatch.setattr(envelopes, 'study_record', lambda study, keys, values, times: {'id': keys[study['id']], 'identifiers': {}})
    graph = {'protocol_outcomes': [], 'claims': [claim()], 'study_results': [result()], 'studies': [study()], 'syntheses': []}
    rows, studies, unsent = envelopes.build(graph, null_applies=True, bias={}, missing={}, certainty={}, decided={})
    assert studies == [] and unsent[0]['study_id'] == 'S1' and unsent[0]['key'] == 'doi:10.1000/x'
    assert any(error.startswith('$.identifiers:') for error in unsent[0]['errors'])
    row, = rows
    assert row['envelope']['design'] == {'state': 'unknown', 'note': 'Studies S1 have no study record that can be sent.'}
    assert {'kind': 'study_record_not_sent', 'study_id': 'S1', 'key': 'doi:10.1000/x'} in row['issues']
    assert not [i for i in row['issues'] if i['kind'] == 'study_without_identifier']
    assert [i['study_id'] for i in row['issues'] if i['kind'] == 'bias_not_sent'] == ['S1']
    assert 'doi:10.1000/x' not in json.dumps(row['envelope'])


def test_a_study_no_claim_cites_is_not_listed_as_unsent(monkeypatch):
    monkeypatch.setattr(envelopes, 'study_record', lambda study, keys, values, times: {'id': keys[study['id']], 'identifiers': {}})
    graph = {'protocol_outcomes': [], 'claims': [], 'study_results': [result()], 'studies': [study()], 'syntheses': []}
    assert envelopes.build(graph, null_applies=True, bias={}, missing={}, certainty={}, decided={})[2] == []


def test_a_withdrawn_claim_keeps_the_disagreement_between_people():
    graph = {'protocol_outcomes': [], 'claims': [claim(corrected={'outcome': 'withdrawn'})], 'study_results': [result()],
             'studies': [study()], 'syntheses': []}
    decided = {'C1': {'entry_id': 'e5', 'entry_ids': ['e1', 'e5'], 'decided_by': PERSON,
                      'disagreements': {'assertion': [('e1', {'relation': 'causal'}), ('e5', {'relation': 'associative'})]}}}
    row, = envelopes.build(graph, null_applies=True, bias={}, missing={}, certainty={}, decided=decided)[0]
    assert row['envelope'] is None
    assert row['issues'] == [{'kind': 'envelope_decisions_disagree', 'part': 'assertion', 'entry_ids': ['e1', 'e5'],
                              'fields': {'relation': 'People recorded different relations: e1: causal; e5: associative.'}}]



def test_the_api_mcp_and_cli_serve_every_claim_with_its_envelope_and_the_edition(tmp_path, review_client, monkeypatch, capsys):
    import hashlib
    import json

    import httpx
    import jsonschema
    from test_contribution_editions import correction, revised
    from test_verified_exports import finish

    from canary import (
        api_contract,
        cli,
        contribution_editions,
        mcp_server,
        research_cli,
        runs,
    )
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    catalog = mcp_server.tool_catalog(api_contract.document())
    listed, rebuilding = catalog['canary_claim_envelopes'], catalog['canary_rebuild_claim_envelopes']
    assert listed['path'].replace('{key}', key) == route + '/claim-envelopes'
    assert rebuilding['path'].replace('{key}', key) == route + '/claim-envelopes/rebuild'
    unbuilt = client.get(route + '/claim-envelopes')
    assert unbuilt.status_code == 409 and unbuilt.json()['code'] == 'envelopes_not_built'
    made = client.post(route + '/claim-envelopes/rebuild', json={}).json()
    assert made['rebuild'] == {'outcome': 'stored', 'reasons': []}
    jsonschema.validate(made, rebuilding['tool'].outputSchema)
    first = client.get(route + '/claim-envelopes').json()
    assert first == {k: v for k, v in made.items() if k != 'rebuild'}
    jsonschema.validate(first, listed['tool'].outputSchema)
    assert first['built']['older_builder'] is False and first['built']['decisions_since'] == []
    assert {k: first['edition'][k] for k in ('number', 'sha256')} == {
        'number': 1, 'sha256': hashlib.sha256(contribution_editions.sealed_bytes(workspace)).hexdigest()}
    assert [c['claim_id'] for c in first['claims']] == ['C1'] and first['protocol'] == '1.6'
    for row in first['claims']:
        assert Draft202012Validator(envelopes.definition('envelope')).is_valid(row['envelope'])
    last = client.get(route + '/review-decisions').json()['last_entry']
    client.post(route + '/review-decisions', json={'request_id': 'r1', 'expected_last_entry': last,
                                                   'decision': correction('Corrected value', revised())})
    corrected = client.get(route + '/review-decisions').json()['last_entry']
    posted = client.post(route + '/review-decisions', json={'request_id': 'r2', 'expected_last_entry': corrected,
                                                            'decision': envelope_decision({'assertion': ASSERTION})})
    assert posted.status_code == 200, posted.json()
    behind = client.get(route + '/claim-envelopes').json()
    held = [{k: v for k, v in row.items() if k != 'decision'} for row in behind['claims']]
    assert behind['edition'] == first['edition'] and held == first['claims']
    assert behind['claims'][0]['decision']['entry_id'] == posted.json()['last_entry']
    assert behind['claims'][0]['decision']['reason'] == 'The statement compares two arms.'
    assert behind['built']['decisions_since'] == [corrected, posted.json()['last_entry']]
    assert behind['built']['latest_edition'] == 2
    assert [e['number'] for e in client.get(route + '/contribution-editions').json()['editions']] == [1, 2]
    real = httpx.Client
    monkeypatch.setattr(research_cli.httpx, 'Client',
                        lambda **options: real(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)))
    assert cli.main(['bundle', key, '--rebuild-envelopes', '--port', '8789']) == 0
    assert capsys.readouterr().out.startswith('new edition: envelope decisions recorded; contribution edition 3, envelopes ')
    second = client.get(route + '/claim-envelopes').json()
    stored = client.get(route + '/contribution-editions').json()['editions'][-1]
    assert second['edition'] == {'number': 3, 'sha256': stored['sha256'], 'envelopes_sha256': stored['envelopes_sha256']}
    assert stored['provenance']['reasons'] == ['envelope decisions recorded']
    assert stored['provenance']['entry_ids'] == [posted.json()['last_entry']]
    assert second['claims'][0]['statement'] == 'Revised claim.'
    assert second['claims'][0]['envelope']['assertion']['relation'] == 'comparative'
    assert second['claims'][0]['recorded_by']['assertion'] == 'person'
    assert cli.main(['bundle', key, '--envelopes', '--port', '8789']) == 0
    assert json.loads(capsys.readouterr().out)['edition']['number'] == 3
    assert cli.main(['bundle', key, '--envelopes', '--editions', '--port', '8789']) == 1
    assert cli.main(['bundle', key, '--rebuild-envelopes', '--envelopes', '--port', '8789']) == 1
    assert client.get('/api/runs/missing/claim-envelopes').status_code == 404


def test_the_dashboard_shows_each_claims_envelope_its_tied_values_and_its_issues(tmp_path):
    import json

    from test_coverage_evidence_ui import run_dashboard
    precision = {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('1.0'), 'high': bound('1.49')}
    rows, studies = built({'claims': [claim(text='More eradication (RR 1.22, 95% CI 1.0 to 1.49).', asserted_scope=SCOPE,
                                            assertion=ASSERTION),
                                      claim(id='C2', text='Similar at 1.0.'),
                                      claim(id='C3', corrected={'outcome': 'withdrawn'})],
                           'study_results': [result(precision=precision)]})
    found = {'protocol': '1.4', 'edition': {'number': 2, 'sha256': 'ab' * 32}, 'claims': rows, 'studies': studies,
             'counts': {'claims': 3, 'with_envelope': 2, 'with_issues': 1, 'values': 6, 'values_without_span': 2}}
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.envelopes.k=' + json.dumps(found) + r''';
S.envelopes.k.built={export:{claims:{C1:{id:'c1',provenance:{evidence_ids:['e1'],source_ids:['s1']},
  uncertainty:'medium',original_uncertainty:'low',worth:{studies:[{}],decimal:'1.0000',at_least_1_8:false}}}}};
const one=claimEnvelopeHtml('C1'), two=claimEnvelopeHtml('C2'), gone=claimEnvelopeHtml('C3');
assert.match(one,/c1 · e1 · s1/);
assert.match(one,/1 study · worth 1.0000 after overlap/);
assert.match(one,/Uncertainty rises from low to medium/);
assert.match(one,/Claim envelope · comparative · quantitative · 4 of 4 values tied to the claim · 4 from recorded result fields · 1 read from text and checked against the result<\/summary>/);
assert.match(one,/Time: 6 weeks<br>Quantities: duration · 6 <span class="muted">\(not tied to the claim’s words\)<\/span> weeks/);
assert.match(one,/\(RR <mark>1\.22<\/mark>, <mark>95<\/mark>% CI <mark>1\.0<\/mark> to <mark>1\.49<\/mark>\)/);
assert.match(one,/<dt>Scope the claim asserts<\/dt><dd>Population: Children with H\. pylori infection/);
assert.match(one,/Population for R1 is study S1(&#39;|&#x27;|')s population\./);
assert.match(two,/No relation was recorded for this claim\./);
assert.match(two,/<li>The statement does not state this number, so it stays with the study result <span class="hint">\/assertion\/value\/number · 1\.22<\/span><\/li>/);
assert.match(two,/<dt>Value<\/dt><dd><span class="muted">The statement does not state this number; it stays with the study result\.<\/span>/);
assert.match(gone,/none sent<\/span><\/summary><p>The claim was withdrawn by a value correction\.<\/p>/);
assert.match(envelopesHtml(),/2 of 3 claims · 4 of 6 values tied to the claim’s words · 1 with issues · from contribution edition 2 <code>abababababab<\/code>/);
assert.equal(claimEnvelopeHtml('C9'),'');
assert.doesNotMatch(envelopesHtml(),/read now by the current code/);
S.envelopes.k.served_issues={kinds:['number_not_in_evidence'],listed:2,with_issues:3,note:'x'};
Object.assign(S.envelopes.k.built,{builder_sha256:'cd'.repeat(32),current_builder_sha256:'cd'.repeat(32),set_builder_sha256:'ef'.repeat(32)});
const panel=envelopesHtml();
assert.match(panel,/3 with issues · from contribution edition 2/);
assert.match(panel,/2 numbers not in the cited evidence are read now by the current code <code>cdcdcdcdcdcd<\/code>, not by the code that built this set; they are not part of the stored set\./);
assert.match(panel,/The stored issues, anchors and passages shown are as the code that built this set found them <code>efefefefefef<\/code>/);
delete S.envelopes.k.served_issues;
S.envelopes.k.claims[0].envelope.design={state:'unknown'};
S.envelopes.k.built.export.claims.C1.worth.studies=[];
assert.match(claimEnvelopeHtml('C1'),/Low uncertainty requires known studies/);
assert.doesNotMatch(claimEnvelopeHtml('C1'),/worth of at least 1.8/);
S.envelopes.k={error:'Claim envelopes are built from a finished research bundle'};
assert.equal(claimEnvelopeHtml('C1'),'');
assert.match(envelopesHtml(),/finished research bundle/);
''')


def test_a_result_keeps_the_unit_it_reports_and_a_unit_differing_from_the_protocols_is_listed():
    planned = [{'id': 'O1', 'protocol_version': 'v1', 'name': 'H. pylori eradication', 'unit': 'g'}]
    reported = result()
    reported['fields']['units'] = bound('mg')
    rows, _ = built({'protocol_outcomes': planned, 'study_results': [reported]})
    assert rows[0]['envelope']['outcome']['unit'] == 'mg'
    assert {'kind': 'unit_differs_from_protocol', 'study_result_id': 'R1', 'reported': 'mg', 'protocol': 'g'} in rows[0]['issues']
    rows, _ = built({'protocol_outcomes': planned})
    assert rows[0]['envelope']['outcome']['unit'] == 'g'
    assert not [i for i in rows[0]['issues'] if i['kind'] == 'unit_differs_from_protocol']


def test_a_value_takes_no_span_inside_a_number_of_the_other_sign():
    for minus in ('-', '−', '–'):
        row = anchored(f'The effect was {minus}1.22, 95% CI 1.0 to 1.49.')
        assert row['envelope']['assertion']['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
        assert {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': '1.22'} in row['issues']
    rows, _ = built({'claims': [claim(text='The difference was −0.5 points.')],
                     'study_results': [result(estimate=dict(bound('-0.5', 'W1-p1'), origin='reported'))]})
    number = rows[0]['envelope']['assertion']['value']['number']
    assert number['span'] == {'start': 19, 'end': 23, 'text': '−0.5'}
    found = {'decimal': '1.22', 'span': {'start': 1, 'end': 5, 'text': '1.22'}}
    assert not envelopes.check_span('-1.22', found)
    assert not envelopes.check_span('-1.22', {'decimal': '-1.22', 'span': {'start': 1, 'end': 5, 'text': '1.22'}})


def test_a_span_written_with_a_leading_decimal_point_writes_only_its_own_signed_value():
    assert envelopes.check_span('P = .107.', {'decimal': '0.107', 'span': {'start': 4, 'end': 8, 'text': '.107'}})
    assert envelopes.check_span('a change of -.5', {'decimal': '-0.5', 'span': {'start': 12, 'end': 15, 'text': '-.5'}})
    assert envelopes.check_span('a change of −.5', {'decimal': '-0.5', 'span': {'start': 12, 'end': 15, 'text': '−.5'}})
    assert not envelopes.check_span('a change of -.5', {'decimal': '0.5', 'span': {'start': 12, 'end': 15, 'text': '-.5'}})
    assert not envelopes.check_span('P = 0.107.', {'decimal': '0.107', 'span': {'start': 5, 'end': 9, 'text': '.107'}})
    assert not envelopes.check_span('P = .107.', {'decimal': '-0.107', 'span': {'start': 4, 'end': 8, 'text': '.107'}})
    assert not envelopes.check_span('P = .107.', {'decimal': '0.108', 'span': {'start': 4, 'end': 8, 'text': '.107'}})
    assert not envelopes.check_span('P = .107.', {'decimal': '107', 'span': {'start': 5, 'end': 8, 'text': '107'}})


def test_a_proposal_to_replace_an_envelope_decision_leaves_it_standing_until_decided():
    accepted = {'id': 'e1', 'decision': envelope_decision({'assertion': ASSERTION})}
    proposed = {'id': 'e2', 'replaces': 'e1', 'decision': envelope_decision({'assertion': dict(ASSERTION, relation='causal')},
                                                                            status='proposed')}
    assert envelopes.decided_envelopes([accepted, proposed])['C1']['entry_id'] == 'e1'
    decided = {'id': 'e3', 'replaces': 'e2', 'decision': envelope_decision({'assertion': dict(ASSERTION, relation='causal')})}
    found = envelopes.decided_envelopes([accepted, proposed, decided])['C1']
    assert (found['entry_id'], found['assertion']['relation']) == ('e3', 'causal')


def test_the_route_reads_decisions_and_the_edition_in_one_snapshot(tmp_path, review_client, monkeypatch):
    from test_contribution_editions import correction, revised
    from test_verified_exports import finish

    from canary import review_history, runs
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    last = client.get(route + '/review-decisions').json()['last_entry']
    client.post(route + '/review-decisions', json={'request_id': 'r1', 'expected_last_entry': last,
                                                   'decision': correction('Corrected value', revised())})
    def separate(*args, **kwargs):
        raise AssertionError('the edition was read outside the snapshot')
    monkeypatch.setattr(review_history, 'contribution_rows', separate)
    found = client.post(route + '/claim-envelopes/rebuild', json={}).json()
    assert found['edition']['number'] == 2 and found['claims'][0]['statement'] == 'Revised claim.'
    assert found['last_entry'] == client.get(route + '/review-decisions').json()['last_entry']


def test_the_dashboard_says_unstated_booleans_and_each_uncertainty_part(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r'''
assert.equal(envelopeValue({type:'boolean',present:{state:'unknown'}}),'boolean · <span class="muted">Unknown</span>');
assert.equal(envelopeValue({type:'boolean',present:true}),'boolean · Present');
assert.equal(envelopeValue({type:'boolean',present:false}),'boolean · Absent');
assert.match(envelopeValue({type:'directional',direction:{state:'unreported'}}),/Not reported/);
assert.match(envelopeValue({type:'distributional',statistic:{state:'unknown',note:'No measure.'},centre:{decimal:'2'}}),/No measure\./);
assert.equal(envelopeUncertainty({kind:'standard_deviation',number:{decimal:'2.5'}}),'Standard deviation · 2.5 <span class="muted">(not tied to the claim’s words)</span>');
const unreported=envelopeUncertainty({kind:'confidence_interval',level:{state:'unreported'},low:{decimal:'1.0',span:{start:0,end:3,text:'1.0'}},high:{state:'unknown'}});
assert.doesNotMatch(unreported,/object Object/);
assert.match(unreported,/Confidence interval \(level <span class="muted">Not reported<\/span>\) · 1\.0 to <span class="muted">Unknown<\/span>/);
assert.match(envelopeUncertainty({kind:'interquartile_range',low:{decimal:'1'},high:{decimal:'3'}}),/^Interquartile range · 1/);
''')


def stated(kind):
    return {'value': None, 'state': kind, 'basis': 'Table 1.', 'paragraph_ids': []}


def test_differing_states_across_results_are_unknown_with_both_named_in_either_order():
    for order in (('measured_not_reported', 'not_measured'), ('not_measured', 'measured_not_reported')):
        first, second = result(), result('R2', 'S1')
        first['fields']['intervention'], second['fields']['intervention'] = stated(order[0]), stated(order[1])
        rows, _ = built({'claims': [claim(study_result_ids=['R1', 'R2'])], 'study_results': [first, second]})
        found = rows[0]['envelope']['scope']['observed']['interventions']
        assert found['state'] == 'unknown' and 'unreported' in found['note'] and 'Not measured by the study' in found['note']
    single = result()
    single['fields']['intervention'] = stated('not_measured')
    rows, _ = built({'study_results': [single]})
    assert rows[0]['envelope']['scope']['observed']['interventions']['state'] == 'not_applicable'


def test_rejecting_a_proposal_leaves_the_decision_it_would_replace_standing():
    children = dict(SCOPE, population='Children')
    entries = [{'id': 'e1', 'decision': envelope_decision({'asserted_scope': children})},
               {'id': 'e2', 'replaces': 'e1', 'decision': envelope_decision({'asserted_scope': SCOPE}, status='proposed')},
               {'id': 'e3', 'replaces': 'e2', 'decision': envelope_decision({'asserted_scope': SCOPE}, status='rejected')}]
    found = envelopes.decided_envelopes(entries)['C1']
    assert (found['entry_id'], found['asserted_scope']['population']) == ('e1', 'Children')
    rejected = [entries[0], {'id': 'e4', 'replaces': 'e1', 'decision': envelope_decision({'asserted_scope': SCOPE}, status='rejected')}]
    assert envelopes.decided_envelopes(rejected) == {}


def test_each_standing_decision_supplies_its_part_and_differing_ones_are_sent_as_neither():
    children = dict(SCOPE, population='Children')
    scope = {'id': 'e1', 'decision': envelope_decision({'asserted_scope': children})}
    relation = {'id': 'e4', 'decision': envelope_decision({'assertion': dict(ASSERTION, relation='causal')})}
    model = claim(asserted_scope=dict(SCOPE, population='Adults'), assertion=ASSERTION)
    rows, _ = built({'claims': [model]}, decided=envelopes.decided_envelopes([scope, relation]))
    assert rows[0]['envelope']['scope']['asserted']['population'] == 'Children'
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    assert rows[0]['recorded_by'] == {'asserted_scope': 'person', 'assertion': 'person'}
    other = {'id': 'e5', 'decision': envelope_decision({'asserted_scope': dict(SCOPE, population='Teenagers'),
                                                        'assertion': dict(ASSERTION, relation='associative')})}
    rows, _ = built({'claims': [model]}, decided=envelopes.decided_envelopes([scope, relation, other]))
    envelope = rows[0]['envelope']
    assert envelope['scope']['asserted']['population']['state'] == 'unknown'
    assert 'e1: Children' in envelope['scope']['asserted']['population']['note']
    assert 'e5: Teenagers' in envelope['scope']['asserted']['population']['note']
    assert envelope['scope']['asserted']['interventions'] == SCOPE['interventions']
    assert envelope['assertion']['relation']['state'] == 'unknown' and 'e4: causal' in envelope['assertion']['relation']['note']
    assert rows[0]['recorded_by'] == {'asserted_scope': 'people disagree', 'assertion': 'people disagree'}
    assert {'kind': 'envelope_decisions_disagree', 'part': 'assertion', 'entry_ids': ['e4', 'e5'],
            'fields': {'relation': 'People recorded different relations: e4: causal; e5: associative.'}} in rows[0]['issues']
    disagree, = [i for i in rows[0]['issues'] if i['kind'] == 'envelope_decisions_disagree' and i['part'] == 'asserted_scope']
    assert disagree['entry_ids'] == ['e1', 'e5'] and list(disagree['fields']) == ['population']


def test_a_disagreement_keeps_the_agreed_assertion_fields_and_infers_no_value():
    def standing(*assertions):
        rows = [{'id': f'e{n}', 'decision': envelope_decision({'assertion': dict(ASSERTION, **fields)})}
                for n, fields in enumerate(assertions, 1)]
        return built({'claims': [claim(text='Eradication was 1.22 times as likely.', assertion=ASSERTION)]},
                     decided=envelopes.decided_envelopes(rows))[0][0]
    row = standing({'value_type': 'directional', 'direction': 'increase'}, {'value_type': 'directional', 'direction': 'decrease'})
    assertion = row['envelope']['assertion']
    assert assertion['relation'] == 'comparative'
    assert assertion['value'] == {'type': 'directional', 'direction': {
        'state': 'unknown', 'note': 'People recorded different directions: e1: increase; e2: decrease.'}}
    assert {'kind': 'envelope_decisions_disagree', 'part': 'assertion', 'entry_ids': ['e1', 'e2'],
            'fields': {'direction': 'People recorded different directions: e1: increase; e2: decrease.'}} in row['issues']
    assert not [i for i in row['issues'] if i['kind'].endswith('_not_recorded')]
    row = standing({'direction': 'increase'}, {'direction': 'decrease'})
    assert row['envelope']['assertion']['value']['type'] == 'quantitative'
    disagree, = [i for i in row['issues'] if i['kind'] == 'envelope_decisions_disagree']
    assert disagree['fields'] == {'direction': 'People recorded different directions: e1: increase; e2: decrease.'}
    row = standing({'present': True}, {'present': False})
    disagree, = [i for i in row['issues'] if i['kind'] == 'envelope_decisions_disagree']
    assert disagree['fields'] == {'present': 'People recorded different presences: e1: true; e2: false.'}
    row = standing({'value_type': 'directional', 'direction': 'increase'}, {'direction': 'decrease'})
    disagree, = [i for i in row['issues'] if i['kind'] == 'envelope_decisions_disagree']
    assert set(disagree['fields']) == {'value_type', 'direction'} and 'e2: decrease' in disagree['fields']['direction']
    row = standing({'value_type': 'directional', 'direction': 'increase'}, {})
    assert row['envelope']['assertion']['relation'] == 'comparative'
    assert row['envelope']['assertion']['value'] == {'state': 'unknown', 'note':
        'People recorded different value types: e1: directional; e2: quantitative.'}
    assert '1.22' not in json.dumps(row['envelope']['assertion'])
    row = standing({'value_type': 'boolean', 'present': True}, {'value_type': 'boolean', 'present': False})
    assert row['envelope']['assertion']['value'] == {'type': 'boolean', 'present': {
        'state': 'unknown', 'note': 'People recorded different presences: e1: true; e2: false.'}}


def test_a_named_list_value_beside_another_results_state_is_unknown_naming_both():
    def given(identifier, intervention):
        found = result(identifier)
        found['fields']['intervention'] = intervention
        return found
    for first, second in ((bound('Synbiotic'), {'state': 'not_measured'}), ({'state': 'not_measured'}, bound('Synbiotic')),
                          (bound('Synbiotic'), None)):
        rows, _ = built({'study_results': [given('R1', first), given('R2', second)],
                         'claims': [claim(study_result_ids=['R1', 'R2'], text='Synbiotic helped.')]})
        interventions = rows[0]['envelope']['scope']['observed']['interventions']
        assert interventions['state'] == 'unknown', (first, second)
        assert 'Synbiotic' in interventions['note'] and 'not_applicable' in interventions['note'], (first, second)
    rows, _ = built({'study_results': [given('R1', bound('Synbiotic')), given('R2', bound('Probiotic'))],
                     'claims': [claim(study_result_ids=['R1', 'R2'], text='Both helped.')]})
    assert rows[0]['envelope']['scope']['observed']['interventions'] == ['Synbiotic', 'Probiotic']


def test_no_exponent_digit_takes_a_span():
    for written, decimal in (('1.5e-3', '-3'), ('1.5×10^-3', '10'), ('1.5×10^3', '3'), ('1.5e3', '3'), ('1.5 x 10⁻³', '10'),
                             ('1.5E+3', '3'), ('1.5·10^-3', '-3')):
        rows, _ = built({'claims': [claim(text=f'The estimate was {written}.')],
                         'study_results': [result(estimate=dict(bound(decimal, 'W1-p1'), origin='reported'))]})
        assert rows[0]['envelope']['assertion']['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}, written
        assert {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': decimal} in rows[0]['issues'], written
    rows, _ = built({'claims': [claim(text='The estimate was 1.5e-3 and also -3.')],
                     'study_results': [result(estimate=dict(bound('-3', 'W1-p1'), origin='reported'))]})
    assert rows[0]['envelope']['assertion']['value']['number']['span'] == {'start': 33, 'end': 35, 'text': '-3'}
    for text, decimal in (('Arms were 2 x 10 wide.', '10'), ('Dose was 1.5 mg.', '1.5'), ('Grade 3 events fell.', '3')):
        rows, _ = built({'claims': [claim(text=text)], 'study_results': [result(estimate=dict(bound(decimal, 'W1-p1'), origin='reported'))]})
        assert rows[0]['envelope']['assertion']['value']['number']['span']['text'] == decimal, text
    assert not envelopes.check_span('1.5e-3', {'decimal': '-3', 'span': {'start': 4, 'end': 6, 'text': '-3'}})


def test_claims_sharing_an_id_are_told_apart_and_take_no_decision_by_that_id():
    first = claim(text='Eradication was 1.22 times as likely.', assertion=ASSERTION)
    second = claim(text='Eradication rose 1.22 fold.', assertion=ASSERTION)
    decided = envelopes.decided_envelopes([{'id': 'e1', 'decision': envelope_decision({'assertion': dict(ASSERTION, relation='causal')})}])
    rows, _ = built({'claims': [first, second]}, decided=decided)
    assert [r['claim_occurrence'] for r in rows] == [1, 2]
    for row in rows:
        assert row['envelope']['assertion']['relation'] == 'comparative' and row['recorded_by']['assertion'] == 'model'
        assert 'decision' not in row
    assert [i for i in rows[1]['issues'] if i['kind'] == 'claim_id_ambiguous'] == [
        {'kind': 'claim_id_ambiguous', 'claim_occurrence': 2, 'entry_id': 'e1'}]
    rows, _ = built({'claims': [dict(first, claim_occurrence=3), claim(id='C2')]}, decided=decided)
    assert 'claim_occurrence' not in rows[0] and rows[0]['recorded_by']['assertion'] == 'person'


def test_a_study_record_that_cannot_be_built_is_listed_and_the_other_claims_are_kept(monkeypatch):
    real = envelopes.study_record
    def broken(study, keys, values, times):
        if study['id'] == 'S1':
            raise KeyError('outcome')
        return real(study, keys, values, times)
    monkeypatch.setattr(envelopes, 'study_record', broken)
    graph = {'protocol_outcomes': [], 'claims': [claim(), claim(id='C2', study_result_ids=['R2'])],
             'study_results': [result(), result('R2', study='S2')],
             'studies': [study(), study('S2', reports=[{'kind': 'primary', 'identifiers': {'doi': '10.1000/y'}}])],
             'syntheses': []}
    rows, studies, unsent = envelopes.build(graph, null_applies=True, bias={}, missing={}, certainty={}, decided={})
    assert [r['claim_id'] for r in rows] == ['C1', 'C2'] and rows[1]['envelope']['design'] == {'study_ids': ['doi:10.1000/y']}
    assert unsent == [{'study_id': 'S1', 'key': 'doi:10.1000/x', 'errors': ["KeyError: 'outcome'"]}]
    assert [s['id'] for s in studies] == ['doi:10.1000/y']
    assert {'kind': 'study_record_not_sent', 'study_id': 'S1', 'key': 'doi:10.1000/x'} in rows[0]['issues']


def test_the_dashboard_matches_an_envelope_to_its_claim_occurrence(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r'''
const row=(n,text)=>({claim_id:'C1',claim_occurrence:n,statement:text,reason:'r'+n,issues:[],passages:{},envelope:null});
S.selected='k'; S.envelopes.k={claims:[row(1,'first'),row(2,'second')]};
assert.match(claimEnvelopeHtml('C1',2),/r2/);
assert.match(claimEnvelopeHtml('C1',1),/r1/);
assert.equal(claimEnvelopeHtml('C1'),'');
S.envelopes.k={claims:[{claim_id:'C1',statement:'x',reason:'only',issues:[],passages:{},envelope:null}]};
assert.match(claimEnvelopeHtml('C1',null),/only/);
''')


def test_a_result_or_study_id_recorded_twice_is_never_resolved_to_one_record():
    twin = result(estimate=dict(bound('9.99', 'W1-p9'), origin='reported'))
    rows, _ = built({'study_results': [result(), twin], 'claims': [claim()]})
    row = rows[0]
    assert {'kind': 'ambiguous_study_result', 'study_result_id': 'R1', 'records': 2} in row['issues']
    assert '9.99' not in json.dumps(row) and '1.22' not in json.dumps(row['envelope'])
    assert not [i for i in row['issues'] if i['kind'] == 'unknown_study_result']
    graph = dict(synthesis_graph(**statistics('reproduced')), study_results=[result(), twin],
                 claims=[claim(study_result_ids=[])])
    rows, _ = built(graph)
    assert {'kind': 'ambiguous_study_result', 'study_result_id': 'R1', 'records': 2} in rows[0]['issues']
    other = study(population=bound('Adults'))
    other['characteristics'] = {'population': bound('Adults')}
    graph = {'protocol_outcomes': [], 'claims': [claim()], 'study_results': [result()], 'studies': [study(), other], 'syntheses': []}
    rows, studies, unsent = envelopes.build(graph, null_applies=True, bias={}, missing={}, certainty={}, decided={})
    row = rows[0]
    assert row['envelope']['scope']['observed']['population'] == {
        'state': 'unknown', 'note': 'Study S1 is recorded more than once.'}
    assert row['envelope']['design'] == {'state': 'unknown', 'note': 'Studies S1 have no study record that can be sent.'}
    assert {'kind': 'ambiguous_study', 'study_id': 'S1', 'records': 2} in row['issues']
    assert not [i for i in row['issues'] if i['kind'] == 'study_without_identifier']
    assert studies == [] and unsent == []


def test_a_value_takes_no_span_inside_scientific_notation():
    for written in ('1.5e-3', '1.5E3', '1.5 e−3', '1.5×10^-3', '1.5 x 10⁻³', '1.5·10^3'):
        rows, _ = built({'claims': [claim(text=f'The estimate was {written}.')],
                         'study_results': [result(estimate=dict(bound('1.5', 'W1-p1'), origin='reported'))]})
        assert rows[0]['envelope']['assertion']['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}, written
        assert {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': '1.5'} in rows[0]['issues']
    assert not envelopes.check_span('1.5e-3', {'decimal': '1.5', 'span': {'start': 0, 'end': 3, 'text': '1.5'}})
    rows, _ = built({'claims': [claim(text='The estimate was 1.5, against 2.0 earlier.')],
                     'study_results': [result(estimate=dict(bound('1.5', 'W1-p1'), origin='reported'))]})
    assert rows[0]['envelope']['assertion']['value']['number']['span']['text'] == '1.5'


def test_the_dashboard_names_disagreeing_decisions_and_a_unit_difference(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r'''
assert.match(envelopeIssue({kind:'effect_in_scope',statistic:'median',numbers:['4'],unit:'days'}),
  /Group medians cannot be sent as means.*Asserted · median · 4 · days/);
assert.match(envelopeIssue({kind:'effect_in_scope',quantity:2,statistic:'<mean>',numbers:['3','5'],unit:'hours',study_result_id:'R1'}),
  /Outcome statistic recorded in scope.*Observed #2 · &lt;mean&gt; · 3 to 5 · hours · R1/);
assert.equal(envelopeIssue({kind:'envelope_decisions_disagree',part:'asserted_scope',entry_ids:['e1','e5']}),
  '<li>People’s standing decisions disagree on the asserted scope, so the differing values are sent as unknown <span class="hint">e1 · e5</span></li>');
assert.equal(envelopeIssue({kind:'envelope_decisions_disagree',part:'assertion',entry_ids:['e1','e2'],fields:{direction:'People recorded different directions: e1: increase; e2: decrease.'}}),
  '<li>People’s standing decisions disagree on the assertion, so the differing values are sent as unknown <span class="hint">e1 · e2</span><ul><li>People recorded different directions: e1: increase; e2: decrease.</li></ul></li>');
assert.equal(envelopeIssue({kind:'synthesis_uses_corrected_value',synthesis_id:'Y1',study_result_ids:['R1'],edition:2}),
  '<li>A study result the synthesis used was corrected in edition 2, so no pooled value is sent <span class="hint">Y1 · R1</span></li>');
assert.match(envelopeIssue({kind:'own_result_chosen',study_result_id:'R_M_diarrhoea',study_result_ids:['R_M_diarrhoea','R_M_vom']}),
  /^<li>The claim rests on study results R_M_diarrhoea, R_M_vom; it writes the outcome numbers of R_M_diarrhoea, so its value comes from that result/);
assert.equal(envelopeIssue({kind:'unit_differs_from_protocol',study_result_id:'R1',reported:'mg',protocol:'g'}),
  '<li>The result reports mg; the protocol plans g <span class="hint">R1</span></li>');
assert.match(envelopeIssue({kind:'time_point_not_in_result',value:'2',unit:'day',from:'other',from_other:'discharge'}),
  /The claim asserts the outcome at 2 day from discharge, which no linked study result records as its time point/);
assert.match(envelopeIssue({kind:'time_point_not_in_result',value:'12',unit:'week',from:'end_of_treatment'}), /12 week from end of treatment,/);
S.selected='k'; S.envelopes.k={claims:[{claim_id:'C1',statement:'x',reason:null,issues:[],passages:{},recorded_by:{asserted_scope:'people disagree',assertion:'person'},
  envelope:{scope:{asserted:{population:{state:'unknown',note:'People recorded different values for population: e1: Children; e5: Teenagers.'}}},assertion:{relation:'causal'}}}]};
const html=claimEnvelopeHtml('C1');
assert.match(html,/Teenagers\.<\/span><span class="badge attention">People disagree<\/span>|Teenagers\.<\/span> <span class="badge attention">People disagree<\/span>/);
''')


def test_a_stored_edition_that_fails_its_check_is_a_storage_error_not_a_crash(tmp_path, review_client, monkeypatch):
    from test_verified_exports import finish

    from canary import contribution_editions, review_history, runs
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    def changed(*args, **kwargs):
        raise contribution_editions.EditionRefused('A stored contribution edition has changed since it was recorded')
    monkeypatch.setattr(review_history, 'envelope_snapshot', changed)
    response = client.get(f'/api/runs/{key}/claim-envelopes')
    assert response.status_code == 500 and response.json()['code'] == 'edition_storage_error'


def adopted(tmp_path, review_client):
    from test_verified_exports import finish

    from canary import runs
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    route = '/api/runs/' + runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    return client, workspace, route


def rebuilt(client, route):
    response = client.post(route + '/claim-envelopes/rebuild', json={})
    assert response.status_code == 200, response.json()
    return response.json()


def test_an_editions_envelopes_are_built_once_stored_and_served_from_the_store(tmp_path, review_client, monkeypatch):
    import hashlib
    import sqlite3

    from canary import claim_envelopes, contribution_editions
    client, _, route = adopted(tmp_path, review_client)
    rebuilt(client, route)
    first = client.get(route + '/claim-envelopes').json()
    listed = client.get(route + '/contribution-editions').json()['editions']
    assert [e['number'] for e in listed] == [1] and listed[0]['envelopes_sha256'] == first['edition']['envelopes_sha256']
    def built_again(*args, **kwargs):
        raise AssertionError('the envelopes were built again at read time')
    monkeypatch.setattr(claim_envelopes, 'read', built_again)
    assert client.get(route + '/claim-envelopes').json() == first
    stored = dict(first, claims=[dict(c, issues=[i for i in c['issues'] if i['kind'] != 'number_not_in_evidence'])
                                 for c in first['claims']])
    body = contribution_editions.envelope_bytes({k: v for k, v in stored.items()
                                                 if k not in ('key', 'built', 'sent', 'decision_text', 'served_issues')} |
                                                {'edition': {k: first['edition'][k] for k in ('number', 'sha256')}})
    assert hashlib.sha256(body).hexdigest() == first['edition']['envelopes_sha256']
    from canary import review_history
    stores = list(tmp_path.rglob(review_history.NAME))
    with sqlite3.connect(stores[0]) as held:
        sealed = contribution_editions.stored(held, [1])[0]['body']
    assert len(stores) == 1 and hashlib.sha256(sealed).hexdigest() == first['edition']['sha256']
    db = sqlite3.connect(':memory:')
    db.execute(f'CREATE TABLE {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, '
               'sha256 TEXT NOT NULL, body BLOB NOT NULL)')
    db.execute(f'INSERT INTO {contribution_editions.TABLE} VALUES (1, NULL, ?, ?)', (first['edition']['sha256'], sealed))
    contribution_editions.keep_envelopes(db, 1, None, contribution_editions.builder(), body)
    try:
        contribution_editions.keep_envelopes(db, 1, None, contribution_editions.builder(), b'{}')
    except contribution_editions.EditionRefused:
        pass
    else:
        raise AssertionError('a second envelope set was stored for edition 1')
    assert contribution_editions.envelope_set(db, 1)['body'] == body


def test_new_code_with_the_same_envelopes_records_a_check_and_clears_the_flag_without_an_edition(
        tmp_path, review_client, monkeypatch):
    from canary import contribution_editions
    client, workspace, route = adopted(tmp_path, review_client)
    first = rebuilt(client, route)
    real = contribution_editions.builder
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(real(), builder_sha256='0' * 64))
    stale = client.get(route + '/claim-envelopes').json()
    assert stale['edition'] == first['edition'] and stale['built']['older_builder'] is True
    assert stale['built']['builder_sha256'] == real()['builder_sha256']
    again = rebuilt(client, route)
    assert again['rebuild'] == {'outcome': 'unchanged', 'reasons': []} and again['edition'] == first['edition']
    assert [e['number'] for e in client.get(route + '/contribution-editions').json()['editions']] == [1]
    served = client.get(route + '/claim-envelopes').json()
    assert served['built']['older_builder'] is False and served['built']['builder_sha256'] == '0' * 64


def test_new_code_that_changes_the_envelopes_makes_a_new_edition_recorded_as_software(tmp_path, review_client, monkeypatch):
    from canary import claim_envelopes, contribution_editions
    client, _, route = adopted(tmp_path, review_client)
    first = rebuilt(client, route)
    from canary import contribution_envelopes
    preview = contribution_envelopes.preview
    def check_edition(body, envelopes):
        import hashlib
        assert hashlib.sha256(body).hexdigest() == envelopes['edition']['sha256']
        return preview(body, envelopes)
    monkeypatch.setattr(contribution_envelopes, 'preview', check_edition)
    real, read = contribution_editions.builder, claim_envelopes.read
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(real(), builder_sha256='0' * 64))
    monkeypatch.setattr(claim_envelopes, 'read', lambda *a, **k: dict(read(*a, **k), builder_note='changed'))
    second = rebuilt(client, route)
    assert second['rebuild'] == {'outcome': 'new_edition', 'reasons': ['envelope builder changed']}
    listed = client.get(route + '/contribution-editions').json()['editions']
    assert [e['number'] for e in listed] == [1, 2] and second['edition']['number'] == 2
    assert listed[0]['envelopes_sha256'] == first['edition']['envelopes_sha256']
    assert listed[1]['previous_sha256'] == listed[0]['sha256']
    assert listed[1]['provenance'] == {'reasons': ['envelope builder changed'], 'entry_ids': [],
                                       'recorded_by': dict(real(), builder_sha256='0' * 64)}
    assert second['claims'] == first['claims'] and second['builder_note'] == 'changed'
    assert rebuilt(client, route)['rebuild'] == {'outcome': 'unchanged', 'reasons': []}


def test_the_fingerprint_covers_every_file_in_the_package_and_a_check_records_version_and_time(tmp_path, monkeypatch):
    import importlib.resources
    import sqlite3

    from canary import contribution_editions
    assert contribution_editions.builder()['builder_sha256'] == contribution_editions.fingerprint()
    package = tmp_path / 'canary'
    (package / 'schemas').mkdir(parents=True)
    (package / '__pycache__').mkdir()
    (package / 'coverage_protocol.py').write_text('A = 1\n')
    (package / 'schemas' / 'envelope.json').write_text('{}')
    (package / '__pycache__' / 'coverage_protocol.cpython-312.pyc').write_bytes(b'1')
    monkeypatch.setattr(importlib.resources, 'files', lambda name: package)

    def fingerprint():
        contribution_editions.fingerprint.cache_clear()
        return contribution_editions.fingerprint()
    try:
        before = fingerprint()
        (package / '__pycache__' / 'coverage_protocol.cpython-312.pyc').write_bytes(b'2')
        assert fingerprint() == before
        for changed in (package / 'coverage_protocol.py', package / 'schemas' / 'envelope.json'):
            body = changed.read_bytes()
            changed.write_bytes(body + b' ')
            assert fingerprint() != before, changed.name
            changed.write_bytes(body)
        (package / 'schemas' / 'envelope.json').rename(package / 'schemas' / 'renamed.json')
        assert fingerprint() != before
    finally:
        monkeypatch.undo()
        contribution_editions.fingerprint.cache_clear()
    db = sqlite3.connect(':memory:')
    contribution_editions.checked(db, 1, 'h1', {'builder_sha256': 'b' * 64, 'version': '0.27.0'})
    check = contribution_editions.last_check(db, 1)
    assert (check['builder_sha256'], check['version']) == ('b' * 64, '0.27.0') and check['checked_at'].endswith('+00:00')


def test_a_decision_that_leaves_the_envelopes_unchanged_makes_no_edition(tmp_path, review_client):
    client, _, route = adopted(tmp_path, review_client)
    first = rebuilt(client, route)
    last = client.get(route + '/review-decisions').json()['last_entry']
    proposed = client.post(route + '/review-decisions', json={
        'request_id': 'p1', 'expected_last_entry': last,
        'decision': envelope_decision({'assertion': ASSERTION}, status='proposed')})
    assert proposed.status_code == 200, proposed.json()
    again = rebuilt(client, route)
    assert again['rebuild']['outcome'] == 'unchanged'
    assert again['edition'] == first['edition'] and again['last_entry'] == first['last_entry']
    assert [e['number'] for e in client.get(route + '/contribution-editions').json()['editions']] == [1]


def test_a_stale_install_is_refused_with_409_when_rebuilding_or_correcting(tmp_path, review_client, monkeypatch):
    from test_contribution_editions import correction, revised

    from canary import evaluation_results
    client, _, route = adopted(tmp_path, review_client)
    monkeypatch.setattr(evaluation_results, '_package', lambda: '0.0.1')
    refused = client.post(route + '/claim-envelopes/rebuild', json={})
    assert refused.status_code == 409 and refused.json()['code'] == 'install_mismatch'
    last = client.get(route + '/review-decisions').json()['last_entry']
    posted = client.post(route + '/review-decisions', json={'request_id': 'r1', 'expected_last_entry': last,
                                                            'decision': correction('Corrected value', revised())})
    assert posted.status_code == 409 and posted.json()['code'] == 'install_mismatch'


def test_only_decisions_that_feed_an_envelope_are_counted_as_changing_it():
    from canary.review_history import _envelope_subjects

    def entry(identifier, subject, replaces=None, subject_id=None):
        return {'id': identifier, 'replaces': replaces,
                'decision': {'subject': subject, **({'subject_id': subject_id} if subject_id else {})}}
    entries = [entry('e1', 'envelope:C1'), entry('e2', 'discussion:review'), entry('e3', 'investigation:Y1:a'),
               entry('e4', 'Score C1', subject_id='measurement:C1/1.04/1'), entry('e5', 'bias:S1'),
               entry('e6', 'Revised', replaces='e1'), entry('e7', 'value:result:S1/fields/value')]
    assert _envelope_subjects(entries, None) == ['e1', 'e5', 'e6', 'e7']
    assert _envelope_subjects(entries, 'e5') == ['e6', 'e7']


def test_the_last_check_is_read_for_each_edition():
    import sqlite3

    from canary import contribution_editions
    db = sqlite3.connect(':memory:')
    builder = {'builder_sha256': 'b' * 64}
    contribution_editions.keep_envelopes(db, 3, 'h9', builder, b'{}')
    contribution_editions.keep_envelopes(db, 2, 'h2', {'builder_sha256': 'c' * 64}, b'{"a":1}')
    assert {k: v for k, v in contribution_editions.last_check(db, 3).items() if k != 'checked_at'} == {
        'number': 3, 'last_entry': 'h9', 'builder_sha256': 'b' * 64, 'version': None}
    assert contribution_editions.last_check(db, 4) is None


def test_an_envelope_proposal_changes_no_envelope_but_an_assessment_proposal_changes_its_note():
    from canary.review_history import _envelope_subjects
    entries = [{'id': 'a', 'replaces': None, 'decision': {'subject': 'envelope:C1', 'status': 'accepted'}},
               {'id': 'b', 'replaces': None, 'decision': {'subject': 'envelope:C2', 'status': 'proposed'}},
               {'id': 'c', 'replaces': 'b', 'decision': {'subject': 'envelope:C2', 'status': 'rejected'}},
               {'id': 'd', 'replaces': 'a', 'decision': {'subject': 'envelope:C1', 'status': 'rejected'}},
               {'id': 'e', 'replaces': None, 'decision': {'subject': 'bias:S1', 'status': 'proposed'}}]
    assert _envelope_subjects(entries, None) == ['a', 'd', 'e']


def test_an_imported_envelope_set_must_name_the_edition_it_is_filed_under():
    import hashlib
    import sqlite3

    import pytest

    from canary import contribution_editions, review_history
    incoming, stored = sqlite3.connect(':memory:'), sqlite3.connect(':memory:')
    body = b'{"sealed":1}'
    incoming.execute(f'CREATE TABLE {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, '
                     'sha256 TEXT NOT NULL, body BLOB NOT NULL)')
    incoming.execute(f'INSERT INTO {contribution_editions.TABLE} VALUES (1, NULL, ?, ?)', (hashlib.sha256(body).hexdigest(), body))
    other = json.dumps({'edition': {'number': 1, 'sha256': 'f' * 64}}).encode()
    contribution_editions.keep_envelopes(incoming, 1, None, {'builder_sha256': 'b' * 64}, other)
    with pytest.raises(review_history.ReviewStorageError, match='names another edition'):
        review_history._merge_envelopes(stored, incoming, [1])
    with pytest.raises(contribution_editions.EditionRefused, match='names another edition'):
        contribution_editions.envelope_set(incoming, 1)


def test_a_stored_set_that_is_not_json_or_names_no_builder_is_refused_and_imported_checks_are_kept():
    import hashlib
    import sqlite3

    import pytest

    from canary import contribution_editions, review_history
    sealed = b'{"sealed":1}'
    sha = hashlib.sha256(sealed).hexdigest()

    def database():
        db = sqlite3.connect(':memory:')
        db.execute(f'CREATE TABLE {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, '
                   'sha256 TEXT NOT NULL, body BLOB NOT NULL)')
        db.execute(f'INSERT INTO {contribution_editions.TABLE} VALUES (1, NULL, ?, ?)', (sha, sealed))
        return db
    good = json.dumps({'edition': {'number': 1, 'sha256': sha}}).encode()
    for builder, body, problem in (({'builder_sha256': 'b' * 64}, b'not json', 'not JSON'),
                                   ({}, good, 'names no builder')):
        db = database()
        contribution_editions.keep_envelopes(db, 1, None, builder | {'builder_sha256': 'b' * 64}, body)
        if not builder:
            db.execute(f'UPDATE {contribution_editions.ENVELOPES} SET builder = ?', ('{}',))
        with pytest.raises(contribution_editions.EditionRefused, match=problem):
            contribution_editions.envelope_set(db, 1)
    incoming, stored = database(), database()
    contribution_editions.keep_envelopes(incoming, 1, 'h1', {'builder_sha256': 'b' * 64}, good)
    contribution_editions.checked(incoming, 1, 'h9', {'builder_sha256': 'c' * 64})
    review_history._merge_envelopes(stored, incoming, [1])
    assert {k: contribution_editions.last_check(stored, 1)[k] for k in ('number', 'last_entry', 'builder_sha256')} == {
        'number': 1, 'last_entry': 'h9', 'builder_sha256': 'c' * 64}
    older, newer = database(), database()
    for db in (older, newer):
        contribution_editions.keep_envelopes(db, 1, 'h1', {'builder_sha256': 'b' * 64}, good)
    contribution_editions.checked(older, 1, 'h2', {'builder_sha256': 'd' * 64})
    contribution_editions.checked(newer, 1, 'h9', {'builder_sha256': 'c' * 64})
    review_history._merge_envelopes(newer, older, [1])
    assert contribution_editions.last_check(newer, 1)['last_entry'] == 'h9'


def test_the_editions_list_reports_a_refused_envelope_set_and_lists_the_rest():
    import hashlib
    import sqlite3

    from canary import contribution_editions
    db = sqlite3.connect(':memory:')
    db.execute(f'CREATE TABLE {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, '
               'sha256 TEXT NOT NULL, body BLOB NOT NULL)')
    shas = {}
    for number in (1, 2):
        body = json.dumps({'sealed': number}).encode()
        shas[number] = hashlib.sha256(body).hexdigest()
        db.execute(f'INSERT INTO {contribution_editions.TABLE} VALUES (?, NULL, ?, ?)', (number, shas[number], body))
    wrong = json.dumps({'edition': {'number': 1, 'sha256': shas[2]}}).encode()
    good = json.dumps({'edition': {'number': 2, 'sha256': shas[2]}}).encode()
    contribution_editions.keep_envelopes(db, 1, None, {'builder_sha256': 'b' * 64}, wrong)
    kept = contribution_editions.keep_envelopes(db, 2, None, {'builder_sha256': 'b' * 64}, good)
    [first, second] = contribution_editions.stored(db)
    assert first['envelopes_sha256'] is None and 'names another edition' in first['envelopes_refused']
    assert second['envelopes_sha256'] == kept and 'envelopes_refused' not in second
    assert 'names another edition' in contribution_editions.summary(first)['envelopes_refused']


def test_shared_counts_identify_the_population_and_only_an_unambiguous_time():
    outcomes = [dict(outcome='Eradication', shared=10, size=100, other_size=100, analysis_population=population)
                for population in ('intention_to_treat', 'per_protocol', 'as_treated', 'not_reported', 'other')]
    source = study(shared_with=[{'study_id': 'S2', 'shares': 'participants', 'outcomes': outcomes}])
    graph = {'claims': [claim(), claim(id='C2', study_result_ids=['R2'])],
             'study_results': [result(), result('R2', study='S2')],
             'studies': [source, study('S2', reports=[{'kind': 'primary', 'identifiers': {'doi': '10.1000/b'}}])],
             'protocol_outcomes': [{'name': 'Eradication', 'time_point': '6 weeks'}]}
    _, studies = built(graph)
    counts = studies[0]['sharing'][0]['outcomes']
    assert [o['analysis_population'] for o in counts] == ['intention_to_treat', 'per_protocol',
                                                          {'other': 'as treated'}, {'state': 'unreported'},
                                                          {'state': 'unknown', 'note': 'Canary recorded the population as “other” without its name.'}]
    assert counts[0]['outcome']['time_point'] == '6 weeks'
    graph['protocol_outcomes'][0]['time_point'] = None
    _, studies = built(graph)
    assert studies[0]['sharing'][0]['outcomes'][0]['outcome']['time_point'] == '6 weeks'
    graph['protocol_outcomes'].append({'name': 'Eradication', 'time_point': '12 weeks'})
    _, studies = built(graph)
    assert studies[0]['sharing'][0]['outcomes'][0]['outcome']['time_point']['state'] == 'unknown'


def test_unmapped_precision_explains_what_canary_retains():
    for kind, detail in [('range', 'range'), ('other', 'own words'), ('not_reported', '±')]:
        precision = envelopes.uncertainty({'kind': kind}, envelopes.Values(True), [])
        assert precision['state'] == 'unknown'
        assert detail in precision['note']
        assert 'Canary keeps this precision in the study result' in precision['note']
        assert '1.4 has no' not in precision['note']


def test_malformed_outcome_keys_leave_unrelated_claims_intact():
    expected = built({})
    planned = {'id': 'O1', 'protocol_version': 'v1', 'name': 'H. pylori eradication', 'unit': None}
    for field in ('id', 'protocol_version'):
        broken = result('R2', 'S2')
        broken['outcome'][field] = []
        assert built({'study_results': [result(), broken]}) == expected
        assert built({'protocol_outcomes': [planned, dict(planned, **{field: {}})]}) == expected


def test_every_number_sent_is_the_decimal_text_recorded_and_never_float_formatted():
    import re
    calculated = {'value': '3.0000000000', 'paragraph_ids': ['W1-p1'], 'origin': 'calculated'}
    precision = {'kind': 'confidence_interval', 'level': bound(95.0), 'low': bound('1.0'), 'high': bound(1.4900000000000002)}
    recorded = result(precision=precision, estimate=dict(bound(1.22, 'W1-p1'), origin='reported'),
                      timing={'value': calculated, 'unit': 'day', 'from': 'randomization', 'from_other': None},
                      quantities=[{'kind': 'duration', 'subject': 'synbiotic', 'statistic': None, 'value': bound(14.0),
                                   'low': None, 'high': None, 'unit': 'days', 'analysis_population': None},
                                  {'kind': 'dose', 'subject': 'synbiotic', 'statistic': None, 'value': bound(1e-05),
                                   'low': None, 'high': None, 'unit': 'g', 'analysis_population': None}])
    rows, _ = built({'study_results': [recorded],
                     'claims': [claim(text='Eradication was 1.22 times as likely with the synbiotic over 3 days.')]})
    written = set()

    def strings(found):
        if isinstance(found, dict):
            for item in found.values():
                strings(item)
        elif isinstance(found, list):
            for item in found:
                strings(item)
        elif isinstance(found, str):
            written.add(found)
    strings(recorded)

    def decimals(found, path=''):
        if isinstance(found, dict):
            if isinstance(found.get('decimal'), str):
                yield path, found['decimal']
            for key, item in found.items():
                yield from decimals(item, f'{path}/{key}')
        elif isinstance(found, list):
            for index, item in enumerate(found):
                yield from decimals(item, f'{path}/{index}')
    sent = dict(decimals(rows[0]['envelope']))
    assert sent, rows[0]['envelope']
    for path, text in sent.items():
        assert re.fullmatch(r'-?(0|[1-9][0-9]*)(\.[0-9]+)?', text), (path, text)
        assert text in written or not re.search(r'\.[0-9]*0$', text), (path, text)
    assert sent['/outcome/time_point/value'] == '3'
    assert sent['/assertion/value/number'] == '1.22'
    assert {q['value']['decimal'] for q in rows[0]['envelope']['scope']['observed']['quantities']} >= {'14', '0.00001'}


def test_the_claims_recorded_time_point_is_the_outcomes_with_its_span_unless_its_result_records_another():
    text = 'Eradication was 1.22 times as likely with the synbiotic during the 2 days after discharge.'
    point = {'value': '2', 'unit': 'day', 'from': 'other', 'from_other': 'discharge', 'words': 'the 2 days after discharge'}
    stated = claim(text=text, asserted_scope=dict(SCOPE, time_point=point))
    timing = {'value': dict(bound('2', 'W1-p1'), origin='reported'), 'unit': 'day', 'from': 'other', 'from_other': ' Discharge'}
    rows, _ = built({'claims': [stated], 'study_results': [result(timing=timing)]})
    found = rows[0]['envelope']['outcome']['time_point']
    at = text.index('2 days')
    assert found == {'value': {'decimal': '2', 'span': {'start': at, 'end': at + 1, 'text': '2'}}, 'unit': 'day',
                     'from': {'other': 'discharge'}}
    assert rows[0]['origins']['/outcome/time_point/value'] == 'claim_field'
    for other in (dict(timing, value=dict(bound('7', 'W1-p1'), origin='reported')),
                  dict(timing, from_other='enrollment')):
        rows, _ = built({'claims': [stated], 'study_results': [result(timing=other)]})
        assert 'span' not in rows[0]['envelope']['outcome']['time_point']['value']
        assert [i for i in rows[0]['issues'] if i['kind'] == 'time_point_not_in_result'] == [
            {'kind': 'time_point_not_in_result', 'value': '2', 'unit': 'day', 'from': 'other', 'from_other': 'discharge'}]
    unnamed = dict(timing, from_other=None)
    rows, _ = built({'claims': [stated], 'study_results': [result(timing=unnamed)]})
    assert rows[0]['envelope']['outcome']['time_point']['from'] == {'other': 'discharge'}
    assert not any(i['kind'] == 'time_point_not_in_result' for i in rows[0]['issues'])
    rows, _ = built({'claims': [claim(text=text, asserted_scope=dict(SCOPE, time_point=dict(point, words='two days')))]})
    assert rows[0]['envelope']['outcome']['time_point'] == '6 weeks'


def test_a_claims_less_specific_named_start_is_the_results_named_start_ending_with_it():
    text = 'Eradication was 1.22 times as likely with the synbiotic during the 2 days after discharge.'
    point = {'value': '2', 'unit': 'day', 'from': 'other', 'from_other': 'discharge', 'words': 'the 2 days after discharge'}
    timing = {'value': dict(bound('2', 'W1-p1'), origin='reported'), 'unit': 'day', 'from': 'other',
              'from_other': 'emergency-department discharge'}
    for named, matched in (('discharge', True), ('Emergency-Department Discharge', True), ('hospital discharge', False),
                           ('charge', False)):
        stated = claim(text=text, asserted_scope=dict(SCOPE, time_point=dict(point, from_other=named)))
        rows, _ = built({'claims': [stated], 'study_results': [result(timing=timing)]})
        missing = [i for i in rows[0]['issues'] if i['kind'] == 'time_point_not_in_result']
        assert ('span' in rows[0]['envelope']['outcome']['time_point']['value']) is matched, named
        assert missing == ([] if matched else [{'kind': 'time_point_not_in_result', 'value': '2', 'unit': 'day',
                                                'from': 'other', 'from_other': named}]), named


def test_the_dashboard_marks_the_claims_time_point_and_says_it_is_the_claims(tmp_path):
    import re
    import subprocess

    from canary import dashboard
    script = dashboard.UI_PATH.read_text()
    functions = []
    for name in ('envelopeText', 'envelopeUnstated', 'envelopeStatement', 'envelopeTimePoint'):
        match = re.search(r'(?:^|\n)\s*function ' + name + r'\([^\n]*', script)
        end = re.search(r'\n\s*function ', script[match.end():])
        functions.append(script[match.start():match.end() + end.start()])
    probe = tmp_path / 'time-point.js'
    probe.write_text('\n'.join(functions) + """
const assert=require('node:assert/strict');
const esc=String;
const point={value:{decimal:'2',span:{start:12,end:13,text:'2'}},unit:'day',from:{other:'discharge'}};
assert.match(envelopeStatement('Vomiting in 2 days fell.', {outcome:{time_point:point}}), /in <mark>2<\\/mark> days/);
assert.match(envelopeTimePoint(point, 'claim_field'), /2 days from discharge .*as the claim records it/);
assert.doesNotMatch(envelopeTimePoint(point, 'result_field'), /as the claim records it/);
""")
    result = subprocess.run(['node', str(probe)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_the_dashboard_shows_the_estimate_a_claim_states_and_why_one_is_left_out(tmp_path):
    import re
    import subprocess

    from canary import dashboard
    script = dashboard.UI_PATH.read_text()
    functions = []
    for name in ('envelopeText', 'envelopeUnstated', 'envelopeEstimate'):
        match = re.search(r'(?:^|\n)\s*function ' + name + r'\([^\n]*', script)
        end = re.search(r'\n\s*function ', script[match.end():])
        functions.append(script[match.start():match.end() + end.start()])
    probe = tmp_path / 'estimate.js'
    probe.write_text('\n'.join(functions) + """
const assert=require('node:assert/strict');
const esc=String;
const at=(d,s)=>({decimal:d,span:{start:s,end:s+d.length,text:d}});
const shown=envelopeEstimate({measure:'risk_ratio',value:at('1.31',4),interval:{level:at('95',10),low:at('0.94',20),high:at('1.83',28)}});
assert.match(shown, /Risk ratio 1.31 · confidence interval \\(95%\\) 0.94 to 1.83/);
assert.match(envelopeEstimate({measure:{other:'Rate ratio'},value:{decimal:'2'}}), /Rate ratio 2 .*not tied/);
assert.match(envelopeEstimate({measure:'odds_ratio',value:at('2',0),interval:{level:{state:'unreported',note:'x'},low:at('1',0),high:at('3',0)}}), /level not stated/);
""")
    result = subprocess.run(['node', str(probe)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    for kind in ('estimate_not_in_result', 'estimate_not_reproduced', 'estimate_measure_not_recorded',
                 'estimate_not_above_zero', 'estimate_interval_reversed', 'estimate_level_out_of_range',
                 'estimate_interval_partly_stated', 'estimate_level_not_in_source', 'level_not_in_source',
                 'relation_not_randomised', 'quantity_not_in_source', 'quantity_sources_unreadable',
                 'test_unreadable', 'number_not_in_evidence'):
        assert kind + ':`' in script


def _asserted(*quantities):
    return {'scope': {'asserted': {'quantities': [dict(q) for q in quantities]}}}


def _spans(envelope):
    return [{part: (q[part].get('span') or {}).get('text') for part in ('value', 'low', 'high') if part in q}
            for q in envelope['scope']['asserted']['quantities']]


def at(statement, written, nth=0):
    start = [m.start() for m in re.finditer(re.escape(written), statement)][nth]
    return {'start': start, 'end': start + len(written), 'text': written}


def test_a_quantity_placed_on_its_only_written_decimal_loses_the_span_when_the_words_after_it_name_another_unit():
    statement = ('Brahm (2008), appraising Freedman et al.’s (2006) Chicago emergency randomized trial, reports vomiting '
                 'during 1 hour of supervised oral rehydration in children aged 0.5–10 years with gastroenteritis and '
                 'mild-to-moderate dehydration in 14% with a single planned weight-banded orally disintegrating '
                 'ondansetron dose, with early replacement permitted, versus 35% with matching placebo.')
    age = {'kind': 'age', 'unit': 'years', 'low': {'decimal': '0.5', 'span': at(statement, '0.5')},
           'high': {'decimal': '10', 'span': at(statement, '10')}}
    envelope = _asserted(age, {'kind': 'dose', 'unit': 'dose', 'value': {'decimal': '1'}})
    issues = []
    assert claim_envelopes.anchor(statement, envelope, issues) == {'values': 3, 'anchored': 2}
    assert _spans(envelope) == [{'low': '0.5', 'high': '10'}, {'value': None}]
    assert issues == [{'kind': 'value_unit_mismatch', 'where': '/scope/asserted/quantities/1/value', 'decimal': '1',
                       'unit': 'dose', 'text': '1 hour'}]
    statement = ('an index-encounter benefit demonstrated with ondansetron syrup 0.15 mg/kg in Italian emergency-department '
                 'children aged 1–6 years without severe dehydration')
    low = at(statement, '1\u20136')
    age = {'kind': 'age', 'unit': 'years', 'low': {'decimal': '1', 'span': dict(low, end=low['start'] + 1, text='1')},
           'high': {'decimal': '6', 'span': at(statement, '6')}}
    envelope = _asserted({'kind': 'dose', 'unit': 'dose', 'value': {'decimal': '1'}},
                         {'kind': 'dose', 'unit': 'mg/kg', 'value': {'decimal': '0.15'}}, age)
    issues = []
    claim_envelopes.anchor(statement, envelope, issues)
    assert _spans(envelope) == [{'value': None}, {'value': '0.15'}, {'low': '1', 'high': '6'}]
    assert [(i['kind'], i['where'], i['text']) for i in issues] == [
        ('value_unit_mismatch', '/scope/asserted/quantities/0/value', '1\u20136 years')]
    for statement, quoted in (('children aged 1 to 6 years', '1 to 6 years'), ('children aged 1-6 years', '1-6 years'),
                              ('for a 1-month course', '1-month')):
        issues = []
        claim_envelopes.anchor(statement, _asserted({'kind': 'dose', 'unit': 'dose', 'value': {'decimal': '1'}}), issues)
        assert [i['text'] for i in issues] == [quoted], statement
    for unit, anchored in (('years', '3'), ('months', None)):
        envelope = _asserted({'kind': 'age', 'unit': unit, 'low': {'decimal': '3'}})
        claim_envelopes.anchor('children aged 3-5 years', envelope, [])
        assert _spans(envelope) == [{'low': anchored}]
    for statement, unit in (('after 2 hours of rest', 'hour'), ('for 6 h', 'hours'), ('aged 3 years', 'year'),
                            ('for 3 consecutive days', 'days'), ('melatonin 3 mg nightly', 'milligrams'),
                            ('10 mg per kilogram', 'mg/kg'),
                            ('in 120 children', 'participants')):
        found = re.search(r'[0-9]+', statement).group()
        kind = 'sample_size' if unit == 'participants' else 'duration'
        envelope = _asserted({'kind': kind, 'unit': unit, 'value': {'decimal': found}})
        claim_envelopes.anchor(statement, envelope, [])
        assert _spans(envelope) == [{'value': found}], statement


def test_two_quantities_on_one_span_keep_it_only_for_the_one_whose_unit_the_words_name():
    checa = ('Checa-Ros et al. (2023) reported mean actigraphic sleep-onset latency of 10 minutes after one month of 1 mg '
             'fast-release melatonin versus 11 minutes at pretreatment baseline in children and adolescents with ADHD.')
    one = at(checa, '1 mg')
    one = {'start': one['start'], 'end': one['start'] + 1, 'text': '1'}
    envelope = _asserted({'kind': 'duration', 'unit': 'months', 'value': {'decimal': '1', 'span': dict(one)}},
                         {'kind': 'dose', 'unit': 'mg', 'value': {'decimal': '1', 'span': dict(one)}})
    issues = []
    assert claim_envelopes.anchor(checa, envelope, issues) == {'values': 2, 'anchored': 1}
    assert _spans(envelope) == [{'value': None}, {'value': '1'}]
    assert issues == [{'kind': 'value_shared_span', 'where': '/scope/asserted/quantities/0/value', 'decimal': '1',
                       'unit': 'months', 'with': ['/scope/asserted/quantities/1/value']}]
    c09 = ('reports clinician-ordered IV rehydration during the index encounter after 1 hour of supervised oral '
           'rehydration in children with a single planned weight-banded orally disintegrating ondansetron dose')
    hour = at(c09, '1')
    envelope = _asserted({'kind': 'dose', 'unit': 'dose', 'value': {'decimal': '1', 'span': dict(hour)}},
                         {'kind': 'duration', 'unit': 'hour', 'value': {'decimal': '1', 'span': dict(hour)}})
    issues = []
    claim_envelopes.anchor(c09, envelope, issues)
    assert _spans(envelope) == [{'value': None}, {'value': '1'}]
    assert [i['kind'] for i in issues] == ['value_shared_span']
    envelope = _asserted({'kind': 'dose', 'unit': 'tablet', 'value': {'decimal': '1', 'span': dict(hour)}},
                         {'kind': 'dose', 'unit': 'capsule', 'value': {'decimal': '1', 'span': dict(hour)}})
    issues = []
    assert claim_envelopes.anchor(c09, envelope, issues) == {'values': 2, 'anchored': 0}
    assert [(i['kind'], i['where']) for i in issues] == [('value_shared_span', '/scope/asserted/quantities/0/value'),
                                                         ('value_shared_span', '/scope/asserted/quantities/1/value')]


def test_an_assertion_value_on_the_same_words_as_a_quantity_keeps_its_span():
    statement = 'Vomiting fell in 120 children given 4 mg'
    envelope = _asserted({'kind': 'sample_size', 'unit': 'participants', 'value': {'decimal': '120'}})
    envelope['assertion'] = {'value': {'type': 'count', 'number': {'decimal': '120'}}}
    issues = []
    assert claim_envelopes.anchor(statement, envelope, issues) == {'values': 2, 'anchored': 2}
    assert issues == []


def test_the_dashboard_says_which_words_a_quantity_was_kept_off(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r'''
assert.match(envelopeIssue({kind:'value_unit_mismatch',where:'/scope/asserted/quantities/1/value',decimal:'1',unit:'dose',text:'1 hour'}),
  /The claim writes 1 only as “1 hour”, which is not the recorded unit dose, so the value is not tied to those words/);
assert.match(envelopeIssue({kind:'value_shared_span',where:'/scope/asserted/quantities/0/value',decimal:'1',unit:'months',with:['/scope/asserted/quantities/1/value']}),
  /The claim’s words for 1 months are also the words of recorded quantity 2, so the value is not tied to them/);
''')


def test_a_positive_bound_after_a_range_dash_is_written_and_a_negative_one_is_not():
    for dash in ('-', '–', '−'):
        text = f'RR 0.41; 98.6% CI 0.23{dash}0.71.'
        assert envelopes.written_places(text, '0.71') == [(23, 27)], dash
        assert envelopes.written_places(text, '-0.71') == [], dash
    assert envelopes.written_places('a change of −0.71 units', '0.71') == []
    assert envelopes.written_places('a change of −0.71 units', '-0.71') == [(12, 17)]
    assert envelopes.written_places('from −1.09 to −0.27', '-0.27') == [(14, 19)]


def test_an_imported_synthesis_without_statistics_gives_the_published_estimate_of_its_one_result():
    precision = {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('0.11'), 'high': bound('0.22')}
    review = result('R2', estimate=dict(bound('0.16', 'W1-p2'), origin='reported'), precision=precision,
                    effect_measure=bound('Odds ratio'))
    text = 'Pecold et al. (2022) reported a pooled odds ratio of 0.16 (95% confidence interval 0.11 to 0.22).'
    graph = dict(synthesis_graph(statistics=None, method={'kind': 'imported'}, study_result_ids=['R2']),
                 claims=[claim(text=text, study_result_ids=['R1', 'R2'])], study_results=[result(), review])
    rows, _ = built(graph, passage_text={'W1-p2': LEVELS})
    assertion = rows[0]['envelope']['assertion']
    assert assertion['value']['number']['span']['text'] == '0.16'
    assert assertion['uncertainty']['level'] == {'decimal': '95', 'span': {'start': text.index('95%'),
                                                                           'end': text.index('95%') + 2, 'text': '95'}}
    assert [assertion['uncertainty'][end]['span']['text'] for end in ('low', 'high')] == ['0.11', '0.22']
    assert not any(i['kind'].startswith('several_results') for i in rows[0]['issues'])
    assert rows[0]['envelope']['provenance']['derivation'] == {'kind': 'reported'}, \
        'the value is the published estimate of the one result the imported synthesis reads, not a calculation'
    for method, ids in (('narrative', ['R2']), ('imported', ['R1', 'R2'])):
        graph['syntheses'][0].update(method={'kind': method}, study_result_ids=ids)
        rows, _ = built(graph)
        assert rows[0]['envelope']['assertion']['value']['number']['span']['text'] == '0.16', method
        assert {'kind': 'own_result_chosen', 'study_result_id': 'R2', 'study_result_ids': ['R1', 'R2']} in rows[0]['issues']
        assert not any(i['kind'].startswith('several_results') for i in rows[0]['issues'])


def test_a_value_written_with_trailing_decimal_zeros_is_sent_with_its_span():
    statement = 'Eradication was 1.220 times as likely with the synbiotic (95% CI 1.00 to 1.490).'
    row = anchored(statement)
    assertion = row['envelope']['assertion']
    assert assertion['value']['number'] == {'decimal': '1.22', 'span': {'start': 16, 'end': 21, 'text': '1.220'}}, \
        '1.220 states the recorded 1.22 and Resolvent 1.6 reads it so, so the value keeps its place'
    assert [assertion['uncertainty'][end]['span']['text'] for end in ('low', 'high')] == ['1.00', '1.490']
    assert [assertion['uncertainty'][end]['decimal'] for end in ('low', 'high')] == ['1.0', '1.49']
    assert not [i for i in value_issues(row) if i['kind'] == 'span_check_failed']
    assert row['anchors'] == {'values': 4, 'anchored': 4}
    for text, value in (('995.20 mL', '995.2'), ('a 0.50 change', '0.5'), ('P = .050', '0.05')):
        assert envelopes.written_places(text, value), text
    for text, value in (('1.225 times', '1.22'), ('12.20 times', '1.22'), ('1.2 times', '1.22'), ('10 times', '1.0')):
        assert envelopes.written_places(text, value) == [], text


def test_a_span_writes_a_decimal_only_as_resolvent_reads_it():
    statement = 'Blood loss was 995.20 mL, 1,234 mL in all, versus 16.8% (P = .107; 0.23–0.71), +2.5 and −1.5.'

    def holds(text, decimal):
        start = statement.index(text)
        return claim_envelopes.check_span(statement, {'decimal': decimal, 'span': {'start': start, 'end': start + len(text),
                                                                                  'text': text}})

    assert holds('1,234', '1234') and holds('16.8', '16.8') and holds('0.71', '0.71')
    assert holds('+2.5', '2.5') and holds('−1.5', '-1.5')
    assert holds('995.20', '995.2') and holds('.107', '0.107'), \
        'Resolvent 1.6 reads trailing zeros and a bare decimal point as the same value'
    assert not holds('.107', '-0.107') and not holds('.107', '0.1070001')
    assert not any(holds('995.20', wrong) for wrong in ('9952', '99520', '99.52', '9.952', '995.21', '-995.2'))
    assert not holds('16.8', '168') and not holds('.107', '107') and not holds('1,234', '12.34') and not holds('0.71', '-0.71')
    comma = 'A score of 1,23 points.'
    assert not claim_envelopes.check_span(comma, {'decimal': '123', 'span': {'start': 11, 'end': 15, 'text': '1,23'}})


SCALED = ('Children had lower average 0–10 visual analogue pain scores with the synbiotic, using an objective pain '
          'scale (0–10) or visual analogue scale (0–100).')


def scaled(text=SCALED, units=None, cited=None, passages=None):
    recorded = result()
    if units is not None:
        recorded['fields']['units'] = bound(units, *(cited or []))
    rows, _ = built({'claims': [claim(text=text)], 'study_results': [recorded]}, passage_text=passages)
    return rows[0]


def test_an_outcome_carries_each_scale_the_claim_states_when_its_outcome_or_a_cited_passage_writes_the_range():
    for row in (scaled(units='Pain, 0-10 VAS and 0 to 100 mm VAS'),
                scaled(units='points', cited=['W1-p9'], passages={'W1-p9': 'Pain was rated 0–10 and on a 0–100 VAS.'})):
        found = row['envelope']['outcome']['scale']
        assert [(s.get('name'), s['low']['decimal'], s['high']['decimal']) for s in found] == [
            ('visual analogue pain score', '0', '10'), ('objective pain scale', '0', '10'),
            ('visual analogue scale', '0', '100')]
        for scale in found:
            for end in ('low', 'high'):
                span = scale[end]['span']
                assert SCALED[span['start']:span['end']] == span['text'] == scale[end]['decimal']
        assert row['origins']['/outcome/scale/0/low'] == 'text_checked'
        assert row['anchors']['values'] - row['anchors']['anchored'] == 0
        assert not [i for i in row['issues'] if i['kind'].startswith('scale_')]


def test_a_scale_the_outcome_and_its_passages_do_not_write_stays_unsent_and_listed():
    row = scaled(units='0–10 points', cited=['W1-p9'], passages={'W1-p9': 'Pain was rated on a visual analogue scale.'})
    assert [(s['low']['decimal'], s['high']['decimal']) for s in row['envelope']['outcome']['scale']] == [('0', '10'),
                                                                                                         ('0', '10')]
    assert {'kind': 'scale_not_in_result', 'low': '0', 'high': '100'} in row['issues']
    row = scaled()
    assert 'scale' not in row['envelope']['outcome']
    assert [i for i in row['issues'] if i['kind'].startswith('scale_')] == [
        {'kind': 'scale_not_in_result', 'low': low, 'high': high} for low, high in (('0', '10'), ('0', '10'), ('0', '100'))]
    reversed_row = scaled('Pain fell on a 10–0 pain scale with the synbiotic.', units='10–0')
    assert 'scale' not in reversed_row['envelope']['outcome']
    assert {'kind': 'scale_reversed', 'low': '10', 'high': '0'} in reversed_row['issues']


def test_ranges_that_are_ages_or_durations_are_not_read_as_scales():
    text = ('Children aged 0.5–14 years with clinical dehydration scores below 6 improved over days 0–2 of the '
            'pain score follow-up.')
    row = scaled(text, units='0.5–14 years; days 0–2')
    assert 'scale' not in row['envelope']['outcome']
    assert not [i for i in row['issues'] if i['kind'].startswith('scale_')]


def test_the_dashboard_shows_each_scale_with_its_ends_marked_and_the_scale_issues(tmp_path):
    import json

    from test_coverage_evidence_ui import run_dashboard
    row = scaled(units='Pain, 0-10 VAS')
    found = {'protocol': '1.6', 'edition': {'number': 2, 'sha256': 'ab' * 32}, 'claims': [row], 'studies': [],
             'counts': {'claims': 1, 'with_envelope': 1, 'with_issues': 1, 'values': 4, 'values_without_span': 0}}
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.envelopes.k=' + json.dumps(found) + r''';
const one=claimEnvelopeHtml('C1');
assert.match(one,/H\. pylori eradication · on visual analogue pain score 0 to 10 · on objective pain scale 0 to 10/);
assert.match(one,/average <mark>0<\/mark>–<mark>10<\/mark> visual analogue pain scores/);
assert.match(one,/The claim names a scale from 0 to 100, which neither the study result’s outcome nor a passage it cites writes, so the scale is not sent/);
''')


PRINTED = ('In the trial, the placebo vomiting percentage printed for the first 4 hours, 24.0%, is inconsistent with its '
           'accompanying 75/314 count, which rounds to 23.9%.')
CONFLICTING = ('The trial gives conflicting transfusion rates with the synbiotic: 40% in the full results versus 48% in '
               'the abstract, with 64% in controls in both passages.')


def reported(text, passage, precision=None):
    recorded = result(precision=precision) if precision else result()
    recorded['fields']['outcome'] = bound('Vomiting', 'W1-p9')
    graph = {'claims': [claim(text=text, assertion={'relation': 'descriptive', 'value_type': 'quantitative'})],
             'study_results': [recorded]}
    rows, _ = built(graph, passage_text={'W1-p9': passage, 'W1-p1': 'Eradication RR 1.22.'})
    return rows[0]


def test_a_claim_that_reports_one_quantity_two_ways_sends_each_value_with_its_place_and_basis():
    precision = {'kind': 'confidence_interval', 'level': bound('95'), 'low': bound('1.0'), 'high': bound('1.49')}
    row = reported(PRINTED, 'Overall, 24.0% of children (75/314) in the placebo group vomited.', precision)
    assertion = row['envelope']['assertion']
    assert assertion['value'] == {'type': 'reported_values', 'entries': [
        {'value': {'decimal': '24.0', 'span': {'start': PRINTED.index('24.0'), 'end': PRINTED.index('24.0') + 4,
                                               'text': '24.0'}},
         'reported_in': {'other': 'printed'}, 'unit': 'percent', 'basis': 'reported'},
        {'value': {'decimal': '23.9', 'span': {'start': PRINTED.index('23.9'), 'end': PRINTED.index('23.9') + 4,
                                               'text': '23.9'}},
         'reported_in': {'other': 'printed'}, 'unit': 'percent', 'basis': 'calculated'}]}
    assert 'uncertainty' not in assertion and not [i for i in row['issues'] if i['kind'] == 'value_not_stated']
    assert row['origins']['/assertion/value/entries/1/value'] == 'text_checked'
    assert row['anchors'] == {'values': 2, 'anchored': 2}
    row = reported(CONFLICTING, 'Transfusion fell (48%) against controls (64%). Full results: 40% vs. 64%; p=0.016.')
    assert [(e['value']['decimal'], e['reported_in'], e['basis']) for e in row['envelope']['assertion']['value']['entries']] \
        == [('40', 'body', 'reported'), ('48', 'abstract', 'reported')]


def test_reported_values_a_cited_passage_does_not_support_stay_unsent_and_listed():
    row = reported(PRINTED, 'Overall, 24.0% of children in the placebo group vomited.')
    assert row['envelope']['assertion'] == {'relation': 'descriptive', 'value': {
        'state': 'unknown', 'note': envelope_text.REPORTED_VALUES_NOT_SENT}}
    assert {'kind': 'calculated_value_not_given', 'value': '23.9', 'count': '75/314'} in row['issues']
    assert {'kind': 'reported_values_not_sent', 'values': ['24.0', '23.9']} in row['issues']
    row = reported(PRINTED.replace('23.9', '24.1'), 'Overall, 24.0% of children (75/314) in the placebo group vomited.')
    assert {'kind': 'calculated_value_not_given', 'value': '24.1', 'count': '75/314'} in row['issues']
    row = reported(CONFLICTING, 'Transfusion fell (48%) against controls (64%).')
    assert row['envelope']['assertion']['value'] == {'state': 'unknown', 'note': envelope_text.REPORTED_VALUES_NOT_SENT}
    assert {'kind': 'reported_value_not_in_passage', 'value': '40'} in row['issues']
    many = ('Conflicting rates: 40% in the abstract, 41% in the main text, 42% in table 2, 43% in figure 1 and 44% in '
            'the full text.')
    row = reported(many, '40% 41% 42% 43% 44%')
    assert row['envelope']['assertion']['value'] == {'state': 'unknown', 'note': envelope_text.REPORTED_VALUES_NOT_SENT}
    assert {'kind': 'reported_values_not_sent', 'values': ['40', '41', '42', '43', '44']} in row['issues']
    row = reported(CONFLICTING.replace('conflicting', 'two'), 'Full results 40%; abstract 48%.')
    assert row['envelope']['assertion']['value'].get('type') != 'reported_values'
    assert not [i for i in row['issues'] if 'reported_value' in i['kind']]


def test_the_dashboard_shows_reported_values_with_their_places_and_why_any_are_not_sent(tmp_path):
    import json

    from test_coverage_evidence_ui import run_dashboard
    sent = reported(CONFLICTING, 'Transfusion fell (48%) against controls (64%). Full results: 40% vs. 64%.')
    unsent = dict(reported(PRINTED, 'Overall, 24.0% of children vomited.'), claim_id='C2')
    found = {'protocol': '1.6', 'edition': {'number': 2, 'sha256': 'ab' * 32}, 'claims': [sent, unsent], 'studies': [],
             'counts': {'claims': 2, 'with_envelope': 2, 'with_issues': 1, 'values': 2, 'values_without_span': 0}}
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.envelopes.k=' + json.dumps(found) + r''';
const one=claimEnvelopeHtml('C1'), two=claimEnvelopeHtml('C2');
assert.match(one,/<dt>Value<\/dt><dd>reported_values · 40% reported in the main text · 48% reported in the abstract/);
assert.match(one,/conflicting transfusion rates with the synbiotic: <mark>40<\/mark>% in the full results versus <mark>48<\/mark>% in/);
assert.match(two,/The claim says the count 75\/314 gives 23\.9, which no passage its study results cite supports/);
assert.match(two,/The claim reports one quantity as 24\.0 and 23\.9, and its values could not all be checked or number more than four, so the value is sent as unknown/);
''')


def test_reported_values_never_replace_a_value_people_recorded():
    recorded = result()
    recorded['fields']['outcome'] = bound('Outcome', 'W1-p9')
    graph = {'claims': [claim(text=CONFLICTING)], 'study_results': [recorded]}
    passages = {'W1-p9': 'Abstract 48%; results 40%.'}
    rows, _ = built(graph, passage_text=passages)
    assert rows[0]['envelope']['assertion']['value']['type'] == 'reported_values'
    entries = [{'id': 'e1', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='quantitative')})},
               {'id': 'e2', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='qualitative')})}]
    rows, _ = built(graph, decided=envelopes.decided_envelopes(entries), passage_text=passages)
    value = rows[0]['envelope']['assertion']['value']
    assert value['state'] == 'unknown' and 'quantitative' in value['note'] and 'qualitative' in value['note']
    assert not [i for i in rows[0]['issues'] if 'reported_value' in i['kind']]
    entries = [{'id': 'e1', 'decision': envelope_decision({'assertion': dict(ASSERTION, value_type='qualitative')})}]
    rows, _ = built(graph, decided=envelopes.decided_envelopes(entries), passage_text=passages)
    assert rows[0]['recorded_by']['assertion'] == 'person'
    assert rows[0]['envelope']['assertion']['value'].get('type') == 'qualitative'
    assert not [i for i in rows[0]['issues'] if 'reported_value' in i['kind']]


def test_reported_values_never_replace_a_pooled_value():
    recorded = result()
    recorded['fields']['outcome'] = bound('Outcome', 'W1-p9')
    graph = dict(synthesis_graph(**statistics('reproduced')), claims=[claim(text=CONFLICTING, assertion=ASSERTION)],
                 study_results=[recorded])
    rows, _ = built(dict(graph, syntheses=[]), passage_text={'W1-p9': 'Abstract 48%; results 40%.'})
    assert rows[0]['envelope']['assertion']['value']['type'] == 'reported_values'
    rows, _ = built(graph, passage_text={'W1-p9': 'Abstract 48%; results 40%.'})
    assert rows[0]['envelope']['assertion']['value'] == {'state': 'unreported', 'note': envelopes.NOT_STATED}
    assert {'kind': 'value_not_stated', 'where': '/assertion/value/number', 'decimal': '1.18'} in rows[0]['issues']
    assert not [i for i in rows[0]['issues'] if 'reported_value' in i['kind']]


def test_a_confidence_level_is_sent_only_where_the_result_or_a_passage_it_cites_states_it():
    precision = {'kind': 'confidence_interval', 'level': bound('95', 'W1-p7'), 'low': bound('-0.76', 'W1-p7'),
                 'high': bound('-0.44', 'W1-p7')}
    text = ('The trial found a WOMAC pain change difference of -0.60 points at 4 weeks versus saline '
            '(95% confidence interval -0.76 to -0.44).')
    graph = {'claims': [claim(text=text)], 'study_results': [result(
        estimate=dict(bound('-0.60', 'W1-p7'), origin='reported'), effect_measure=bound('Mean difference'), precision=precision)]}
    unstated = {'state': 'unreported', 'note': envelope_text.LEVEL_NOT_IN_SOURCE}
    for passage in ('Week 4 WOMAC-A pain 20.60 (20.76, 20.44). CI = conﬁdence interval, LSM = least-squares mean.',
                    'Pain fell by +11.3 [2.2-20.4] points; 95% of participants completed follow-up.'):
        rows, _ = built(graph, passage_text={'W1-p1': passage, 'W1-p7': passage})
        assertion = rows[0]['envelope']['assertion']
        assert assertion['uncertainty']['level'] == unstated
        assert [assertion['uncertainty'][end]['decimal'] for end in ('low', 'high')] == ['-0.76', '-0.44']
        assert {'kind': 'level_not_in_source', 'level': '95'} in rows[0]['issues']
        assert '/assertion/uncertainty/level' not in rows[0]['origins']
    for passage in ('LSM difference (95% CI) at week 4: −0.60 (−0.76, −0.44).', 'Data are mean (95% conﬁdence interval).'):
        rows, _ = built(graph, passage_text={'W1-p1': passage, 'W1-p7': passage})
        level = rows[0]['envelope']['assertion']['uncertainty']['level']
        assert level == {'decimal': '95', 'span': {'start': text.index('95%'), 'end': text.index('95%') + 2, 'text': '95'}}
        assert not [i for i in rows[0]['issues'] if i['kind'] == 'level_not_in_source']
    corrected = dict(precision, level=dict(bound('95', 'W1-p7'), corrected={
        'entry_id': 'E1', 'old': bound('95', 'W1-p9'), 'reason': 'Cited the wrong table.', 'decided_by': 'person'}))
    graph['study_results'][0]['outcome_result']['precision'] = corrected
    rows, _ = built(graph, passage_text={'W1-p1': 'CI = conﬁdence interval.', 'W1-p7': 'CI = conﬁdence interval.',
                                         'W1-p9': 'LSM difference (95% CI) at week 4.'})
    assert rows[0]['envelope']['assertion']['uncertainty']['level'] == unstated


OTTAWA = ('In Le Saux et al.’s 2005 randomized double-blind Ottawa trial in children aged at least 6 months and younger than 6 '
          'years with clinically diagnosed acute otitis media, amoxicillin (60 mg/kg/day for 10 days) versus placebo, with '
          'as-needed ibuprofen and short-term codeine supplied to both groups, {verb} parent-reported ear pain on day 3 after '
          'randomization (43/253 [17.0%] versus 53/246 [21.5%]; P=0.20).')


def ottawa(text, relation='causal', design='Randomized double-blind placebo-controlled trial', allocation=None, arms=None):
    characteristics = {'population': bound('Children aged 6 months to 6 years'), 'setting': None, 'design': bound(design)}
    if allocation is not None:
        characteristics['allocation'] = {'value': allocation, 'basis': 'Methods', 'passage_ids': ['W1-p1']}
    recorded = {'arms': [{'role': 'intervention', 'events': bound('43'), 'total': bound('253')},
                         {'role': 'comparator', 'events': bound('53'), 'total': bound('246')}]}
    found = result(**recorded)
    if arms != 'absent':
        found['compares_randomised_arms'] = arms if arms is not None else ('yes' if allocation is not None else None)
        if arms is None and allocation is None:
            del found['compares_randomised_arms']
    graph = {'claims': [claim(text=text, asserted_scope=dict(SCOPE, comparators=['Placebo']),
                              assertion=dict(ASSERTION, relation=relation, value_type='quantitative'))],
             'study_results': [found], 'studies': [study(characteristics=characteristics)]}
    return graph


def not_randomised(row):
    return [i for i in row['issues'] if i['kind'] == 'relation_not_randomised']


def test_a_randomised_comparison_keeps_a_causal_relation_whatever_its_result():
    for verb in ('did not show a statistically significant reduction in', 'reduced', 'did not reduce',
                 'was associated with an increased risk of'):
        rows, _ = built(ottawa(OTTAWA.format(verb=verb)))
        assert rows[0]['envelope']['assertion']['relation'] == 'causal', verb
        assert not not_randomised(rows[0])
        assert rows[0]['design'] == {'studies': [{'study_id': 'S1', 'allocation': 'randomised', 'from': 'design'}],
                                     'results': [{'study_result_id': 'R1', 'compares_randomised_arms': 'not_recorded'}]}
    rows, _ = built(ottawa(OTTAWA.format(verb='reduced'), design='Cohort', allocation='randomised', arms='yes'))
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    assert rows[0]['design']['studies'] == [{'study_id': 'S1', 'allocation': 'randomised', 'from': 'allocation'}]


def test_a_comparison_that_is_not_randomised_is_sent_as_comparative_with_what_is_not_randomised():
    text = OTTAWA.format(verb='reduced')
    cases = [(dict(design='Prospective nonrandomized comparative cohort'), [{'study_id': 'S1', 'allocation': 'non_randomised', 'from': 'design'}], []),
             (dict(design='Systematic review and meta-analysis'), [{'study_id': 'S1', 'allocation': 'unclear', 'from': 'design'}], []),
             (dict(design='Prospective comparison with conflicting randomized-allocation methods; design unresolved'),
              [{'study_id': 'S1', 'allocation': 'unclear', 'from': 'design'}], []),
             (dict(allocation='non_randomised'), [{'study_id': 'S1', 'allocation': 'non_randomised', 'from': 'allocation'}], []),
             (dict(allocation='unclear'), [{'study_id': 'S1', 'allocation': 'unclear', 'from': 'allocation'}], []),
             (dict(allocation='randomised', arms='no'), [], [{'study_result_id': 'R1', 'compares_randomised_arms': 'no'}]),
             (dict(allocation='randomised', arms='unclear'), [], [{'study_result_id': 'R1', 'compares_randomised_arms': 'unclear'}]),
             (dict(allocation='randomised', arms=None), [], [{'study_result_id': 'R1', 'compares_randomised_arms': 'yes'}])]
    for options, studies, results in cases[:-1]:
        rows, _ = built(ottawa(text, **options))
        assert rows[0]['envelope']['assertion']['relation'] == 'comparative', options
        assert not_randomised(rows[0]) == [{'kind': 'relation_not_randomised', 'recorded': 'causal', 'sent': 'comparative',
                                            'studies': studies, 'results': results}], options
    rows, _ = built(ottawa(text, allocation='randomised_trials_only', arms='yes'))
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    graph = ottawa(text, allocation='randomised', arms='yes')
    graph['studies'][0]['characteristics']['allocation'] = 'randomised'
    rows, _ = built(graph)
    assert not_randomised(rows[0])[0]['studies'] == [{'study_id': 'S1', 'allocation': 'unclear', 'from': 'allocation'}]
    graph = ottawa(text)
    graph['study_results'][0]['study_id'] = 'S9'
    rows, _ = built(graph)
    assert not_randomised(rows[0])[0]['studies'] == [{'study_id': 'S9', 'allocation': 'unclear', 'from': 'no_study_record'}]


def test_an_observational_comparison_labelled_causal_is_sent_as_comparative():
    observation = ('In a 2019 cohort of 1,200 children, immediate amoxicillin was associated with less ear pain at 3 days than '
                   'watchful waiting (risk ratio 0.53, 95% CI 0.35–0.79).')
    rows, _ = built(ottawa(observation, design='Retrospective cohort', allocation='non_randomised', arms='no'))
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'
    assert not_randomised(rows[0])[0]['studies'] == [{'study_id': 'S1', 'allocation': 'non_randomised', 'from': 'allocation'}]
    for relation in ('associative', 'comparative', 'descriptive'):
        rows, _ = built(ottawa(observation, relation=relation, design='Retrospective cohort'))
        assert rows[0]['envelope']['assertion']['relation'] == relation
        assert not not_randomised(rows[0])


def test_a_relation_a_person_records_or_one_without_a_comparison_is_sent_as_recorded():
    text = OTTAWA.format(verb='reduced')
    assertion = dict(ASSERTION, relation='causal', value_type='quantitative')
    decided = {'C1': {'entry_id': 'E1', 'entry_ids': ['E1'], 'decided_by': {'kind': 'person'}, 'assertion': assertion}}
    rows, _ = built(ottawa(text, design='Retrospective cohort'), decided=decided)
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    alone = {'claims': [claim(text=text, study_result_ids=[], asserted_scope=dict(SCOPE, comparators=[]),
                              assertion=dict(ASSERTION, relation='causal', value_type='directional', direction='decrease'))]}
    rows, _ = built(alone)
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    assert not not_randomised(rows[0]) and 'design' not in rows[0]
    compared = {'claims': [claim(text=text, study_result_ids=[], asserted_scope=dict(SCOPE, comparators=['Placebo']),
                                 assertion=dict(ASSERTION, relation='causal', value_type='directional', direction='decrease'))]}
    rows, _ = built(compared)
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'
    assert not_randomised(rows[0])[0]['studies'] == [] and 'design' not in rows[0]


def test_a_persons_causal_relation_withdrawn_returns_the_claim_to_comparative():
    text = OTTAWA.format(verb='reduced')
    causal = dict(ASSERTION, relation='causal', value_type='quantitative')
    decided = [{'id': 'e1', 'decision': envelope_decision({'assertion': causal})}]
    withdrawn = [*decided, {'id': 'e2', 'replaces': 'e1', 'decision': envelope_decision({'assertion': causal}, status='rejected')}]
    restated = [*withdrawn, {'id': 'e3', 'replaces': 'e2', 'decision': envelope_decision({'assertion': causal})}]
    for entries, relation in ((decided, 'causal'), (withdrawn, 'comparative'), (restated, 'causal')):
        rows, _ = built(ottawa(text, design='Retrospective cohort'), decided=envelopes.decided_envelopes(entries))
        assert rows[0]['envelope']['assertion']['relation'] == relation, entries[-1]['id']
        assert bool(not_randomised(rows[0])) is (relation == 'comparative')


def test_the_dashboard_names_each_claim_an_edition_sends_as_comparative_with_the_relation_the_model_recorded(tmp_path):
    import re
    import subprocess

    from canary import dashboard
    script = dashboard.UI_PATH.read_text()
    functions = []
    for name in ('relationsSent', 'envelopesSentHtml'):
        match = re.search(r'(?:^|\n)\s*function ' + name + r'\([^\n]*', script)
        end = re.search(r'\n\s*function ', script[match.end():])
        functions.append(script[match.start():match.end() + end.start()])
    probe = tmp_path / 'relations.js'
    probe.write_text('\n'.join(functions) + """
const assert=require('node:assert/strict');
const esc=String;
const sent={edition:2,protocol:'1.6',built_at:'rebuild',built:true,builder:{},claims:8,with_envelope:8};
assert.match(envelopesSentHtml({...sent,relations:{c5:'causal'}}, 2, ''), /One claim is sent as comparative because the comparison is not of randomised arms in randomised studies, where the model recorded another relation: <code>c5<\\/code> \\(causal\\)/);
assert.match(envelopesSentHtml({...sent,relations:{c2:'causal',c5:'causal'}}, 2, ''), /2 claims are sent as comparative/);
assert.doesNotMatch(envelopesSentHtml(sent, 2, ''), /sent as comparative/);
assert.match(envelopesSentHtml({...sent,built:false,not_sent:[{claim_id:'c1'}],reason:'Broke',relations:{c5:'causal'}}, 2, ''), /One claim is sent as comparative/);
""")
    result = subprocess.run(['node', str(probe)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_the_dashboard_shows_each_claims_randomisation_and_why_a_causal_relation_is_sent_as_comparative(tmp_path):
    import re
    import subprocess

    from canary import dashboard
    script = dashboard.UI_PATH.read_text()
    parts = [re.search(r'\n\s*const ALLOCATION_LABELS=[^\n]*', script).group(), re.search(r'\n\s*const ARMS_LABELS=[^\n]*', script).group()]
    for name in ('allocationText', 'armsText', 'randomisationGaps', 'randomisationHtml', 'allocationCell'):
        match = re.search(r'(?:^|\n)\s*function ' + name + r'\([^\n]*', script)
        end = re.search(r'\n\s*function ', script[match.end():])
        parts.append(script[match.start():match.end() + end.start()])
    label = re.search(r'relation_not_randomised:`[^`]*`', script).group()
    probe = tmp_path / 'randomisation.js'
    probe.write_text('\n'.join(parts) + """
const assert=require('node:assert/strict');
const esc=String, fixButton=()=>'<fix>', correctedHtml=m=>m ? `<corrected ${m.entry_id}>` : '', sources=ids=>(ids || []).join(',');
const issue=i=>({""" + label + """});
const row={design:{studies:[{study_id:'S1',allocation:'randomised',from:'allocation'},{study_id:'S2',allocation:'unclear',from:'design'}],
  results:[{study_result_id:'R1',compares_randomised_arms:'no'},{study_result_id:'R2',compares_randomised_arms:'not_recorded'}]}};
const shown=randomisationHtml(row);
assert.match(shown, /<code>S1<\\/code> randomised/);
assert.match(shown, /<code>S2<\\/code> allocation unclear \\(read from its design text\\)/);
assert.match(shown, /<code>R1<\\/code> does not compare randomised arms/);
assert.match(shown, /<code>R2<\\/code> recorded before arms were asked/);
assert.equal(randomisationHtml({}), '');
const i={recorded:'causal',sent:'comparative',studies:[{study_id:'S2',allocation:'non_randomised',from:'allocation'}],results:[]};
assert.match(issue(i).relation_not_randomised, /not of randomised arms in randomised studies: <code>S2<\\/code> not randomised, so it is sent as comparative/);
assert.match(allocationCell({id:'S1',characteristics:{allocation:{value:'randomised_trials_only',basis:'All pooled trials randomised.',paragraph_ids:['p1']}}},sources), /review of randomised trials only.*All pooled trials randomised.*p1.*<fix>/);
assert.match(allocationCell({id:'S1',characteristics:{}},sources), /Not recorded; Canary reads the design text instead/);
assert.match(allocationCell({id:'S1',characteristics:{allocation:{value:'non_randomised',paragraph_ids:[],corrected:{entry_id:'e1'}}}},sources), /<corrected e1>/);
""")
    result = subprocess.run(['node', str(probe)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('text, found', [
    ('Retrospective cohort without randomisation', 'non_randomised'),
    ('Randomisation was not performed; clinics chose the arm', 'non_randomised'),
    ('Patients were not randomly assigned', 'non_randomised'),
    ('No randomization; consecutive allocation', 'non_randomised'),
    ('Prospective nonrandomized comparative cohort', 'non_randomised'),
    ('Quasi-randomised by date of birth', 'unclear'),
    ('Observational follow-up of a randomised trial', 'unclear'),
    ('Meta-analysis of randomized trials and observational studies', 'unclear'),
    ('Systematic review and meta-analysis', 'unclear'),
    ('Systematic review of RCTs', 'randomised_trials_only'),
    ('Meta-analysis pooling randomised controlled trials', 'randomised_trials_only'),
    ('Randomised crossover trial', 'randomised'),
    ('Subgroup analysis of an RCT; subgroups are not a new randomisation', 'randomised'),
    ('Double-blind trial', 'unclear'),
    ('Randomly selected patients from a retrospective chart study', 'unclear'),
    ('Non\u2011randomised controlled trial', 'non_randomised'),
    ('Quasi\u2010randomised\u00a0trial', 'unclear'),
    ('Randomised trial; randomisation was not stratified', 'randomised'),
    ('Randomised trial with blinded outcome review', 'randomised'),
    ('Double-blind randomised three-arm trial, as described in the acquired secondary review', 'randomised'),
    ('Open-label two-arm trial using computer-generated random allocation', 'randomised'),
    ('Participants were randomly assigned to either arm', 'randomised'),
    ('Planned secondary analysis of two randomized trials; ondansetron exposure was not randomized', 'non_randomised'),
    ('Canadian randomised probiotic trial; ondansetron exposure observational in secondary analysis', 'unclear'),
    ('Allocation described both observationally and randomly', 'unclear'),
    ('Plante et al. pooled randomized systemic steroid tonsillectomy trials', 'randomised_trials_only'),
    ('Niimi et al. reviewed randomized placebo-controlled dexamethasone trials', 'randomised_trials_only'),
    ('Secondary systematic synthesis of randomized intervention studies', 'randomised_trials_only'),
    ('Systematic review of randomised trials and cohort studies', 'unclear'),
    ('Systematic review of randomized and quasi-randomized trials', 'unclear'),
    ('Randomised controlled trial nested in a cohort', 'randomised'),
    ('Screened controlled pretest/posttest comparison; random allocation not established in inspected methods.', 'unclear'),
    ('comparative study; randomization details unclear', 'unclear'),
    ('Three-condition comparison; randomization and blinding are not described in the acquired abstract.', 'unclear'),
    ('Study described as randomized by its authors; this is a predictable allocation schedule; a random sequence is not established.',
     'unclear'),
    ('Reported randomized trial; title claims double blinding, but allocation and masking procedures are not established.', 'unclear'),
    ('Double-blind randomised placebo-controlled trial; randomisation procedure not described', 'randomised'),
    ('Single-center randomized parallel trial; computer-generated blocks of two. Allocation concealment is not described clearly.',
     'randomised'),
    ('Randomized substudy; an inert placebo infusion is not established by the acquired substudy methods', 'randomised'),
    ('Randomized two-group comparison; blinding not established.', 'randomised'),
    ('Systematic review and meta-analysis of randomized and retrospective comparisons', 'unclear'),
    ('Systematic review of randomised or non-randomised trials', 'unclear'),
    ('Meta-analysis of randomised trials and comparative cohort studies', 'unclear'),
    ('Meta-analysis of randomised trials and other study designs', 'unclear'),
    ('Systematic review and meta-analysis of randomized oral comparisons', 'randomised_trials_only'),
    ('Individual-patient-data meta-analysis of eight randomised placebo-controlled trials; mixed-effects regression',
     'randomised_trials_only'),
    ('Systematic review of randomised, placebo-controlled trials', 'randomised_trials_only'),
    ('Randomization: not reported', 'unclear'),
    ('Comparative trial; randomisation not reported', 'unclear'),
    ('Randomized controlled trial, blinding not reported', 'randomised'),
    ('Randomized controlled trial; blinding not reported', 'randomised'),
    ('Randomised trial. Randomisation details: unclear', 'unclear'),
    ('Randomised. Unknown outcome assessor', 'randomised'),
    ('Unclear whether participants were randomised', 'unclear'),
    ('Participants not clearly randomised', 'unclear'),
    ('Trial not described as randomised', 'unclear'),
    ('Two-arm trial with random allocation; allocation sequence not reported', 'randomised'),
    ('Systematic review and meta-analysis of nonrandomized comparative studies', 'unclear'),
    ('Cluster-randomised trial; participants were not individually randomised', 'randomised'),
    ('Institution-assigned comparison; no individual randomisation', 'unclear'),
    ('Randomised trial; no stratified randomisation', 'randomised'),
    ('Cohort study without formal randomisation', 'non_randomised'),
    ('Pilot study for a randomised trial', 'unclear'),
    ('Feasibility work ahead of a planned RCT', 'unclear'),
    ('Protocol for a triple-blind randomised trial', 'randomised'),
    ('Secondary analysis within the training arm of a prior randomised experiment', 'unclear'),
    ('Randomised trial; inconsistent outcome reporting', 'randomised'),
    ('Randomised trial; conflicting results across sites', 'randomised'),
    ('Comparative trial; randomisation described inconsistently', 'unclear'),
    ('Randomised pre/post controlled course evaluation', 'randomised'),
    ('Nonrandom two-group pretest/posttest comparison', 'non_randomised'),
    ('Allocation: not random', 'non_randomised'),
    ('Randomisation: no', 'non_randomised'),
    ('Randomisation: yes', 'randomised'),
    ('Participants were allocated at random', 'randomised'),
    ('Allocation was random', 'randomised'),
    ('Random-effects meta-analysis', 'unclear'),
    ('Randomized-order crossover, two experimental conditions', 'randomised'),
    ('Trial described as randomised but allocation was by date of birth', 'unclear'),
    ('Controlled clinical trial with alternate allocation', 'unclear'),
    ('Secondary analysis of RCT data comparing adherent and non-adherent participants', 'unclear'),
    ('Randomised trial; outcomes compared by treatment received', 'unclear'),
    ('Secondary network analysis of randomised training completers', 'unclear'),
    ('Randomised trial of an adherence intervention', 'randomised'),
    ('Randomised trial in non-responders to first-line therapy', 'randomised'),
    ('Randomised trial; allocation concealment unclear', 'randomised'),
    ('Randomised trial; risk of bias unclear', 'randomised'),
    ('Cochrane review of randomised trials', 'randomised_trials_only'),
    ('Systematic review of randomised controlled clinical trials', 'randomised_trials_only'),
    ('Systematic review of randomised controlled trials and controlled clinical trials', 'unclear'),
    ('Systematic review of randomised trials and comparative studies', 'unclear'),
    ('Meta-analysis of six randomized trials: four double-blind placebo trials and two single-blind no-treatment trials',
     'randomised_trials_only'),
])
def test_a_study_recorded_before_allocation_is_read_from_its_design_text(text, found):
    from canary.claim_envelopes import Values, allocation
    assert allocation({'characteristics': {'design': {'value': text}}}, Values(True)) == {'allocation': found, 'from': 'design'}


SEPARATORS = (': ', ', ', '; ', '. ', ' - ', ' (')


@pytest.mark.parametrize('template, found', [
    ('Comparative trial{sep}randomization{sep}not reported', 'unclear'),
    ('Comparative trial{sep}random allocation{sep}not established', 'unclear'),
    ('Comparative trial{sep}randomisation details{sep}unclear', 'unclear'),
    ('Randomized controlled trial{sep}blinding not reported', 'randomised'),
    ('Randomized controlled trial{sep}blinding not established', 'randomised'),
    ('Randomized controlled trial{sep}randomisation was not stratified', 'randomised'),
    ('Randomised trial{sep}allocation concealment not described', 'randomised'),
])
def test_punctuation_never_changes_how_a_design_text_is_read(template, found):
    from canary.claim_envelopes import Values, allocation
    read = {sep: allocation({'characteristics': {'design': {'value': template.format(sep=sep)}}}, Values(True))['allocation']
            for sep in SEPARATORS}
    assert set(read.values()) == {found}, read


def test_every_study_and_result_a_claim_rests_on_must_be_randomised_for_causal():
    text = OTTAWA.format(verb='reduced')
    graph = ottawa(text)
    graph['study_results'].append(dict(result('R2', 'S2'), compares_randomised_arms='no'))
    graph['studies'].append(study('S2', characteristics={'design': bound('Retrospective cohort')}))
    graph['claims'][0]['study_result_ids'] = ['R2']
    graph['syntheses'] = [{'id': 'Y1', 'claim_ids': ['C1'], 'study_result_ids': ['R1'], 'study_ids': ['S1'],
                           'method': {'kind': 'narrative', 'description': 'One trial.'}}]
    rows, _ = built(graph)
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'
    assert [s['study_id'] for s in rows[0]['design']['studies']] == ['S1', 'S2']
    assert not_randomised(rows[0])[0]['studies'] == [{'study_id': 'S2', 'allocation': 'unclear', 'from': 'design'}]
    two = ottawa(text)
    two['study_results'].append(result('R2', 'S2'))
    two['studies'].append(study('S2', characteristics={'design': bound('Cohort without randomisation')}))
    two['syntheses'] = [{'id': y, 'claim_ids': ['C1'], 'study_result_ids': [r], 'study_ids': [s],
                         'method': {'kind': 'narrative', 'description': 'One.'}} for y, r, s in (('Y1', 'R1', 'S1'), ('Y2', 'R2', 'S2'))]
    two['claims'][0]['study_result_ids'] = []
    rows, _ = built(two)
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'
    assert [s['study_id'] for s in not_randomised(rows[0])[0]['studies']] == ['S2']
    unknown = ottawa(text)
    unknown['claims'][0]['study_result_ids'] = ['R1', 'R9']
    rows, _ = built(unknown)
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'
    assert not_randomised(rows[0])[0]['results'] == [{'study_result_id': 'R9', 'compares_randomised_arms': 'unclear'}]
    none = ottawa(text, allocation='randomised', arms=None)
    none['study_results'][0]['compares_randomised_arms'] = None
    rows, _ = built(none)
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'


def test_a_malformed_allocation_is_read_as_unclear_and_never_falls_back_to_the_design_text():
    from canary import study_table
    from canary.claim_envelopes import Values, allocation
    for malformed in ('randomised', 3, None, {'value': 'random'}, {'value': 'randomised', 'passage_ids': 3},
                      {'value': 'randomised', 'basis': 4, 'passage_ids': []}, {'value': 'randomised', 'passage_ids': ['p1', 7]},
                      {'value': 'randomised'}, {'value': 'randomised', 'basis': None, 'passage_ids': ['p1']},
                      {'value': 'randomised', 'passage_ids': ['p1']}):
        recorded = {'id': 'S1', 'characteristics': {'design': {'text': 'Randomised trial', 'passage_ids': []}, 'allocation': malformed}}
        assert allocation(recorded, Values(True)) == {'allocation': 'unclear', 'from': 'allocation'}, malformed
        [exported] = study_table.export([recorded])
        assert allocation(exported, Values(True)) == {'allocation': 'unclear', 'from': 'allocation'}, malformed
    whole = {'id': 'S1', 'characteristics': {'allocation': {'value': 'randomised', 'basis': 'b', 'passage_ids': ['p1']}}}
    assert allocation(whole, Values(True))['allocation'] == 'randomised'
    assert allocation(study_table.export([whole])[0], Values(True))['allocation'] == 'randomised'
    rows, _ = built(ottawa(OTTAWA.format(verb='reduced'), allocation='randomised', arms='yes'))
    assert rows[0]['envelope']['assertion']['relation'] == 'causal'
    malformed = ottawa(OTTAWA.format(verb='reduced'), allocation='randomised', arms='yes')
    malformed['studies'][0]['characteristics']['allocation']['passage_ids'] = 3
    rows, _ = built(malformed)
    assert rows[0]['envelope']['assertion']['relation'] == 'comparative'



def checked(graph):
    rows, _ = built(graph)
    return envelopes.number_checks({'claims': rows, 'counts': {'with_issues': 0}}, graph)['claims']


def _unchecked(text, *quotes, evidence_ids=('E1',)):
    graph = {'claims': [claim(text=text, evidence_ids=list(evidence_ids))],
             'evidence': [{'id': f'E{n}', 'quote': quote} for n, quote in enumerate(quotes, 1)]}
    row = checked(graph)[0]
    return row, [i for i in row['issues'] if i['kind'] == 'number_not_in_evidence']


def test_a_number_an_envelope_anchors_is_not_checked_against_the_evidence():
    row, listed = _unchecked('Eradication was 1.22 times as likely with the synbiotic.', 'Eradication was more likely.')
    assert row['anchors'] == {'values': 1, 'anchored': 1}
    assert listed == []


def test_an_unanchored_number_missing_from_the_evidence_quotes_is_listed_once_with_the_claim():
    row, listed = _unchecked('Eradication was 1.22 times as likely with 0.9% saline, 0.9% again [3].', 'normal saline')
    assert listed == [{'kind': 'number_not_in_evidence', 'number': '0.9%', 'claim_id': 'C1'}]
    assert row['envelope']['assertion']['value']['number']['decimal'] == '1.22'


def test_an_unanchored_number_written_in_a_cited_quote_passes():
    _, listed = _unchecked('Eradication was 1.22 times as likely with 0.9% saline in grade 4.', 'Grade 4',
                           '0.9% saline', evidence_ids=('E1', 'E2'))
    assert listed == []


def test_only_the_quotes_the_claim_cites_count_and_a_malformed_one_is_skipped():
    _, listed = _unchecked('Eradication was 1.22 times as likely in grade 4.', 'Grade 4', evidence_ids=('E2',))
    assert [i['number'] for i in listed] == ['4']
    rows = checked({'claims': [claim(text='Eradication was 1.22 times as likely in grade 4.')],
                    'evidence': [{'id': 'E1', 'quote': None}, 'not evidence']})
    assert [i['number'] for i in rows[0]['issues'] if i['kind'] == 'number_not_in_evidence'] == ['4']
    rows = checked({'claims': [claim(text='Eradication was 1.22 times as likely in grade 4.', evidence_ids='E1')],
                    'evidence': [{'id': 'E', 'quote': 'Grade 4.'}]})
    assert [i['number'] for i in rows[0]['issues'] if i['kind'] == 'number_not_in_evidence'] == ['4']


def test_the_check_is_the_write_time_rule_on_unanchored_numbers():
    from canary.papers import Paper
    from canary.synthesize import validate_claims
    text = 'Eradication was 1.22 times as likely in grade 4 and 12 sites.'
    paper = Paper(ref='W1', title='T', abstract='Eradication in grade 4.', evidence='abstract')
    _, validation = validate_claims([{'id': 'C1', 'text': text, 'support': 'supported',
                                      'evidence': [{'paper': 1, 'span': 'Eradication in grade 4.'}]}], [paper])
    written = next(r for r in validation['rejected'] if 'not present' in r)
    _, listed = _unchecked(text, 'Eradication in grade 4.')
    assert written.endswith("numbers ['1.22', '12'] not present in evidence spans")
    assert [i['number'] for i in listed] == ['12']


def test_a_number_the_measurement_drops_as_naming_something_is_not_checked():
    text = ('In this review of 54 full publications, Smith et al. 2018 found eradication 1.22 times as likely '
            'in grade 4.')
    evidence = [{'id': 'E1', 'quote': 'Eradication was more likely.'}]
    references = [{'paper': {'authors': ['John Smith'], 'year': 2018}}]
    rows = checked({'claims': [claim(text=text)], 'evidence': evidence, 'references': references})
    assert [i['number'] for i in rows[0]['issues'] if i['kind'] == 'number_not_in_evidence'] == ['4']
    cited = 'Smith 2018 found eradication 1.22 times as likely in grade 4.'
    for found, listed in (([], ['2018', '4']), (references, ['4'])):
        rows = checked({'claims': [claim(text=cited)], 'evidence': evidence, 'references': found})
        assert [i['number'] for i in rows[0]['issues'] if i['kind'] == 'number_not_in_evidence'] == listed


def test_the_number_check_is_never_built_into_an_envelope_set_and_is_served_beside_it():
    graph = {'claims': [claim(text='Eradication was 1.22 times as likely in grade 4.'),
                        claim(id='C2', text='Withdrawn in grade 4.')],
             'evidence': [{'id': 'E1', 'quote': 'No grade.'}]}
    rows, _ = built(graph)
    assert not any(i['kind'] == 'number_not_in_evidence' for r in rows for i in r['issues'])
    rows[1] = dict(rows[1], envelope=None, reason=envelopes.WITHDRAWN)
    served = envelopes.number_checks({'claims': rows, 'counts': {'with_issues': 0, 'claims': 2}}, graph)
    assert [[i['number'] for i in r['issues'] if i['kind'] == 'number_not_in_evidence'] for r in served['claims']] == [['4'], []]
    assert served['counts'] == {'with_issues': 0, 'claims': 2}
    assert served['served_issues']['kinds'] == ['number_not_in_evidence'] and served['served_issues']['listed'] == 1
    again = envelopes.number_checks(served, graph)
    assert again['claims'] == served['claims']
    assert {k: v for k, v in served['claims'][0].items() if k != 'issues'} == \
        {k: v for k, v in rows[0].items() if k != 'issues'}


def test_a_rebuild_and_a_read_serve_the_number_check_and_never_store_it_or_make_an_edition(
        tmp_path, review_client, monkeypatch):
    import sqlite3

    from canary import contribution_editions, review_history
    client, _, route = adopted(tmp_path, review_client)
    first = rebuilt(client, route)
    stored = contribution_editions.envelope_set
    def listing(statement, claim_id, envelope, quotes, issues, works=frozenset()):
        issues.append({'kind': 'number_not_in_evidence', 'number': '42', 'claim_id': claim_id})
    monkeypatch.setattr(envelopes, 'unanchored_not_in_evidence', listing)
    claims = len(first['claims'])
    for found in (rebuilt(client, route), client.get(route + '/claim-envelopes').json()):
        assert found.get('rebuild', {'outcome': 'unchanged', 'reasons': []}) == {'outcome': 'unchanged', 'reasons': []}
        assert found['edition'] == first['edition'] and found['served_issues']['listed'] == claims
        assert all({'kind': 'number_not_in_evidence', 'number': '42', 'claim_id': c['claim_id']} in c['issues']
                   for c in found['claims'])
    assert [e['number'] for e in client.get(route + '/contribution-editions').json()['editions']] == [1]
    with sqlite3.connect(next(tmp_path.rglob(review_history.NAME))) as db:
        body = stored(db, 1)['body']
    assert b'number_not_in_evidence' not in (body if isinstance(body, bytes) else body.encode())


def test_the_served_count_of_claims_with_issues_includes_the_number_check_and_keeps_the_stored_count():
    import pathlib
    graph = {'claims': [claim(text='Eradication was 1.22 times as likely in grade 4.')],
             'evidence': [{'id': 'E1', 'quote': 'No grade.'}]}
    rows, _ = built(graph)
    rows[0] = dict(rows[0], issues=[])
    served = envelopes.number_checks({'claims': rows, 'counts': {'with_issues': 0}}, graph)
    assert served['counts'] == {'with_issues': 0} and served['served_issues']['with_issues'] == 1
    script = pathlib.Path('scripts/dashboard/index.html').read_text()
    assert '${esc(found.served_issues?.with_issues ?? n.with_issues)} with issues' in script


def test_a_malformed_stored_row_is_passed_over_and_never_fails_the_served_set():
    graph = {'claims': [claim(text='Eradication was 1.22 times as likely in grade 4.'),
                        claim(id='C2', text='Eradication in grade 4.'),
                        claim(id='C3', text='Eradication in grade 4.'),
                        claim(id='C4', text='Eradication in grade 4.')],
             'evidence': [{'id': 'E1', 'quote': 'No grade.'}]}
    rows, _ = built(graph)
    good = rows[0]['envelope']
    rows[0] = dict(rows[0], issues=[None, 'text'])
    rows[1] = dict(rows[1], envelope={'assertion': {'value': {'number': {'decimal': '4', 'span': {}}}}})
    loose = {'number': {'decimal': '4', 'span': {'start': '0', 'end': 3}}}
    rows[2] = dict(rows[2], envelope={'assertion': {'value': loose}, 'scope': 'x', 'outcome': ['y']})
    rows[3] = dict(rows[3], envelope=dict(good, scope={'asserted': 'x'}, outcome={'scale': 'y', 'time_point': 'z'}))
    served = envelopes.number_checks({'claims': [*rows, None], 'counts': {}}, graph)
    numbers = [[i['number'] for i in r['issues'] if isinstance(i, dict) and i.get('kind') == 'number_not_in_evidence']
               for r in served['claims'][:4]]
    assert numbers == [['4'], ['4'], ['4'], ['4']]
    assert served['claims'][0]['issues'][:2] == [None, 'text'] and served['claims'][4] is None
    assert served['served_issues']['listed'] == 4


def test_the_measurement_treats_a_malformed_stored_span_as_no_anchor():
    from canary import measurement
    envelope = {'assertion': {'value': {'number': {'decimal': '4', 'span': {}}},
                              'uncertainty': {'low': {'decimal': '1', 'span': {'start': '0', 'end': 1}}}}}
    assert measurement._anchor(envelope, 0, 1) is None
