"""Numeric evidence must survive changes in layout and equivalent arithmetic."""

from pathlib import Path

import pytest
from test_audit_validation import review
from test_cited_figures import calculated, missing, payload_for, uncited_figures
from test_coverage_evidence_ui import run_dashboard
from test_research_bundle import seed

from canary import audit_validation, corrections
from canary.figure_reader import grouped_counts


@pytest.mark.parametrize('separator', [' ', '  ', '\t'])
@pytest.mark.parametrize('first', [True, False])
@pytest.mark.parametrize('suffix', ['', ' (57%)'])
def test_grouped_partitions(separator: str, first: bool, suffix: str) -> None:
    """Every group must be intact and the total must account for all the groups."""
    parts = ['1 001', '2 002', '10 000']
    parts.insert(0 if first else len(parts), '13 003')
    row = 'People ' + separator.join(parts) + suffix
    assert grouped_counts(row) == {1001, 2002, 10000, 13003}
    assert missing('Total 13003.', row) == []
    for broken in ('1 002', '1  001', '1\t001', '1.001', '1001', '1 001 42'):
        assert not grouped_counts(row.replace('1 001', broken))


def test_only_the_outer_total_can_confirm_an_alternative_reading() -> None:
    """Grouped alternatives supplement literal columns without supporting arithmetic."""
    assert not grouped_counts('People 1 234 2 345')
    assert not grouped_counts('People 1 234 3 579 2 345')
    row = 'People 1 234 2 345 3 579'
    result = calculated([{'name': key, 'value': value, 'passage_ids': ['P1']}
                         for key, value in [('a', '2345'), ('b', '1234')]])
    result['outcome_result']['estimate'].update(text='1111', passage_ids=[])
    assert missing('Read 234, 345, 3579 and 1111.', row, results=['S1'], study_results=[result]) == ['1111']


def calculation(formula: str, inputs: dict, written: str) -> dict:
    """Use a separate passage for each input to detect accidental borrowing."""
    study = calculated([{'name': key, 'value': str(number), 'unit': unit, 'passage_ids': [key]}
                        for key, (number, unit) in inputs.items()])
    field = study['outcome_result']['estimate']
    field.update(passage_ids=[], text=written)
    field['calculation']['formula'] = formula
    return study


@pytest.mark.parametrize('expression', ['a/(a+b)', 'abs(a)/(a+b)', '(a*2)/(2*b+2*a)', 'a/(b+a+0)'])
@pytest.mark.parametrize('source', ['There were 12 with and 28 without.', 'n (%) 12 28', 'Counts: 12, 28.'])
@pytest.mark.parametrize('unit', [None, 'participants'])
def test_a_fraction_and_its_percentage_are_never_interchangeable(expression: str, source: str, unit: str | None) -> None:
    """The binding decision must not depend on the expression used or the location of the unit."""
    for formula, recorded, statement, expected in [
        (expression, '0.3', 'Risk 0.3%, ratio 0.3.', ['0.3%']),
        (expression, '0.3%', 'Risk 0.3%.', ['0.3%']),
        (expression, '0.3%', 'Ratio 0.3.', ['0.3']),
        (f'100*({expression})', '30%', 'Risk 30%.', []),
        (f'({expression})/0.01', '30', 'Risk 30%.', []),
        (f'100*({expression})', '31%', 'Risk 31%.', ['31%']),
    ]:
        study = calculation(formula, {'a': (12, unit), 'b': (28, None)}, recorded)
        for item in study['outcome_result']['estimate']['calculation']['inputs']:
            item['passage_ids'] = ['P1']
        assert missing(statement, source, results=['S1'], study_results=[study]) == expected


@pytest.mark.parametrize('text', [
    '30/100 (30%)', '30% at 30 days', '30 and 40%', '30% (30 of 100)', 'Event rate (%): 30', '30 percent',
])
@pytest.mark.parametrize('multiplier', [None, 'ratio'])
def test_multiple_roles_of_one_number(text: str, multiplier: str | None) -> None:
    """Moving a citation changes the calculation. Restoring it restores the reading."""
    study = calculation('control * rr', {'control': (30, None), 'rr': (0.5, multiplier)}, '15')
    payload, passages = payload_for('Treated risk 15%.', '30 patients.', results=['S1'], study_results=[study])
    passages.update(control={'text': text}, rr={'text': 'Risk ratio 0.5.'})
    entry = study['outcome_result']['estimate']['calculation']['inputs'][0]
    for key, wrong in [('control', []), ('P1', ['15%']), ('control', [])]:
        entry['passage_ids'] = [key]
        assert uncited_figures(payload, payload['claims'][0], passages) == wrong


@pytest.mark.parametrize('annotation', [
    '%', '% change', 'percentage point', 'percentage_points', '%-points', 'pp', 'p.p.', 'pct',
    'percent reduction', 'proportion (%)', '% per year', '% of participants', '% (n/N)',
])
def test_separate_input_units(annotation: str) -> None:
    """Usage in the formula depends on the input label even when the passage has no unit."""
    study = calculation('x-y', {'x': (32, annotation), 'y': (9, annotation)}, '23')
    payload, passages = payload_for('A change of 23%.', 'Event rates.', results=['S1'], study_results=[study])
    passages.update(x={'text': '32'}, y={'text': '9'})
    assert uncited_figures(payload, payload['claims'][0], passages) == []


@pytest.mark.parametrize(('formula', 'number', 'expected'), [
    ('100*(1-exp(-x))', '39%', []), ('100*sqrt(x)', '71%', []), ('log(x)*100', '-69%', []),
    ('100*x**2', '25%', []), ('100*x**2', '26%', ['26%']), ('other(x)', '25%', ['25%']),
])
def test_only_reproduced_nonlinear_results_reach_the_auditor(formula: str, number: str, expected: list[str]) -> None:
    """Uncertain units never excuse missing inputs or arithmetic errors."""
    study = calculation(formula, {'x': (0.5, None)}, number)
    payload, passages = payload_for('Change ' + number, 'Ratio.', results=['S1'], study_results=[study])
    passages['x'] = {'text': 'Measured 0.5'}
    assert uncited_figures(payload, payload['claims'][0], passages) == expected
    passages['x'] = {'text': 'No measured value'}
    assert uncited_figures(payload, payload['claims'][0], passages)


@pytest.mark.parametrize('units', [None, 'patients'])
def test_weighted_rate_is_invariant_to_input_order(units: str | None) -> None:
    """Separate percentages and counts from the same table still give a weighted percentage."""
    study = calculation('(p*m+q*n)/(m+n)', {'p': (35, None), 'm': (10, units), 'q': (15, None), 'n': (30, units)}, '20%')
    field = study['outcome_result']['estimate']
    for item in field['calculation']['inputs']:
        item['passage_ids'] = ['P1']
    for table in ['35% of 10 and 15% of 30', 'Rates (%): 35 and 15. Sizes 10 and 30.']:
        field['calculation']['inputs'].reverse()
        assert missing('Overall rate 20%.', table, results=['S1'], study_results=[study]) == []


@pytest.mark.parametrize(('statement', 'objection'), [
    ('The ratio was 0.3, 95 percent CI 0.1 to 0.8.', []),
    ('The ratio was 0.3, 95% two-sided CI 0.1 to 0.8.', []),
    ('The ratio was 0.3, 70% lower.', []),
    ('Risk was 0.3%, ratio 0.3.', ['0.3%']),
    ('Between 0.3 and 0.8% responded.', ['0.3']),
    ('Rates were 0.3, 0.1 and 0.8%.', ['0.3']),
])
def test_audit_targets_only_mislabelled_occurrences(tmp_path: Path, statement: str, objection: list[str]) -> None:
    """Check both the verdict and the repair queue at the binding boundary."""
    result = calculation('x/(x+y)', {'x': (12, None), 'y': (28, None)}, '0.3')
    check_binding(tmp_path, 'Counts 12 and 28. Reduction 70% with bounds 0.1 and 0.8.', result, statement, objection)


def check_binding(tmp_path: Path, passage: str, result: dict, statement: str, objection: list[str]) -> None:
    """Bind against the cited text and check the verdict and the correction queue."""
    payload = seed(tmp_path, passage)
    payload['mechanical_audit'] = {'pass': True}
    for item in result['outcome_result']['estimate']['calculation']['inputs']:
        item['passage_ids'] = payload['evidence'][0]['passage_ids']
    payload.update(study_results=[result])
    payload['claims'][0].update(text=statement, study_result_ids=['S1'])
    bound = audit_validation.bind(payload, review())
    check = bound['claim_checks'][0]
    assert check.get('uncited_figures', []) == objection
    assert check['assessment'] == ('correction_needed' if objection else 'supported')
    assert corrections.targets(payload, bound) == (['C1'] if objection else [])


def test_scale_guidance_is_specific_to_percentage_objections(tmp_path: Path) -> None:
    """Show the conversion only alongside a percentage objection."""
    check = {'claim_id': 'C1', 'assessment': 'correction_needed', 'uncited_figures': ['0.3%']}
    run_dashboard(tmp_path, {'claims': [{'id': 'C1'}], 'source_checks': [check]}, r"""
const claim = {id: 'C1'};
assert.match(sourceCheckHtml(graph,claim), /0\.3 equals 30%/);
assert.match(sourceCheckHtml(graph,claim), /count or the percentage.*per 100 patients/);
graph.source_checks[0].uncited_figures = ['0.3'];
assert.doesNotMatch(sourceCheckHtml(graph,claim), /0\.3 equals 30%/);
""")


@pytest.mark.parametrize(('expression', 'answer'), [
    ('(p*40+q*60)/100', '18'), ('(p*4+q*6)/10', '18'), ('0.4*p+0.6*q', '18'),
    ('(p+q)/2', '20'), ('(p*50+q*50)/100', '20'), ('p/2+q/2', '20'),
])
def test_normalised_weights_preserve_percentages(expression: str, answer: str) -> None:
    """The choice of weight denominator must not rescale a weighted percentage."""
    study = calculation(expression, {'p': (30, '%'), 'q': (10, '%')}, answer + '%')
    payload, passages = payload_for('Rate ' + answer + '%.', 'Rates.', results=['S1'], study_results=[study])
    passages.update(p={'text': '30%'}, q={'text': '10%'})
    assert uncited_figures(payload, payload['claims'][0], passages) == []


@pytest.mark.parametrize(('formula', 'recorded', 'expected'), [
    ('a/(0*b+2)', '6', []), ('a/(2-0*b)', '6', []), ('a/(2+b*(3-3))', '6', []),
    ('a/(0*b)', '6', ['6']), ('a/(2-2)', '6', ['6']),
    ('(100*a+0*b)/b', '30%', []), ('(0*b+100*a)/b', '30%', []),
    ('(100*a-0*b)/b', '30%', []), ('a/(0*b+b)', '0.3%', ['0.3%']),
])
def test_zero_terms_preserve_scale_only_after_numeric_reproduction(
        formula: str, recorded: str, expected: list[str]) -> None:
    """An inactive term cannot cancel the conversion or create a zero denominator."""
    result = calculation(formula, {'a': (12, 'events'), 'b': (40, 'people')}, recorded)
    payload, passages = payload_for('Value ' + recorded + '.', 'Counts.', results=['S1'], study_results=[result])
    passages.update(a={'text': '12 events'}, b={'text': '40 people'})
    assert uncited_figures(payload, payload['claims'][0], passages) == expected


@pytest.mark.parametrize('labelled', [True, False])
@pytest.mark.parametrize(('passage', 'formula', 'inputs', 'answer', 'claim'), [
    ('45 of 150 controls and 12% of treated.', '100*a/b-p',
     {'a': (45, 'events'), 'b': (150, 'people'), 'p': (12, '%')}, '18', 'Risk fell by 18 percentage points.'),
    ('12 of 40 over 2 years.', '100*a/b/2', {'a': (12, 'events'), 'b': (40, 'people')}, '15%', 'Risk 15% per year.'),
    ('12 of 40 and 8 of 40.', '100*(a/b+c/b)/2',
     {'a': (12, 'events'), 'b': (40, 'people'), 'c': (8, 'events')}, '25%', 'Mean risk 25%.'),
    ('12 events of 40.', '100*a/40', {'a': (12, 'events')}, '30%', 'Risk 30%.'),
    ('Rates of 12% and 20%.', 'p+q-p*q/100', {'p': (12, '%'), 'q': (20, '%')}, '29.6%', 'Combined 29.6%.'),
    ('12 of 40 and 8 of 40.', '0.5*100*a/b+0.5*100*c/b',
     {'a': (12, 'events'), 'b': (40, 'people'), 'c': (8, 'events')}, '25%', 'Mean risk 25%.'),
])
def test_percentage_arithmetic_at_binding(
        tmp_path: Path, labelled: bool, passage: str, formula: str, inputs: dict, answer: str, claim: str) -> None:
    """Arithmetic weights and denominators can be literal or named."""
    if not labelled:
        inputs = {key: (value, None) for key, (value, _) in inputs.items()}
    check_binding(tmp_path, passage, calculation(formula, inputs, answer), claim, [])


def test_nested_literal_does_not_interrupt_binding(tmp_path: Path) -> None:
    """A supported numeric calculation survives a deeply nested constant."""
    result = calculation('a*(1+' + '-' * 330 + '2)', {'a': (4, 'people')}, '12')
    check_binding(tmp_path, 'Four people (4).', result, 'There were 12 people and 7 events.', ['7'])


@pytest.mark.parametrize('unit', ['n (%)', 'N(%)', 'count (%)', 'No. (%)', 'events (%)', 'patients (%)'])
@pytest.mark.parametrize(('formula', 'written', 'expected'), [('100*a/b', '30%', []), ('a/b', '0.3%', ['0.3%'])])
def test_count_and_percentage_column(tmp_path: Path, unit: str, formula: str, written: str, expected: list[str]) -> None:
    """A mixed table heading cannot turn its count into percentage points."""
    result = calculation(formula, {'a': (12, unit), 'b': (40, 'participants')}, written)
    check_binding(tmp_path, '12 of 40 participants.', result, 'Risk was ' + written + '.', expected)


@pytest.mark.parametrize('dash', [' — ', ' – ', ' - ', '—', '–', '-'])
def test_dash_introducing_relative_change(tmp_path: Path, dash: str) -> None:
    """A relative change following a ratio is a separate observation."""
    result = calculation('a/b', {'a': (12, 'events'), 'b': (40, 'people')}, '0.3')
    check_binding(tmp_path, '12 of 40. Reduction 70%.', result, f'The risk ratio was 0.3{dash}70% lower than control.', [])


@pytest.mark.parametrize('cohort', ['PP completers', 'PP women', 'PP-set patients'])
def test_per_protocol_count(tmp_path: Path, cohort: str) -> None:
    """The cohort label modifies the participants, not the unit of the count."""
    result = calculation('b-a', {'a': (12, 'people'), 'b': (40, 'people')}, '28')
    check_binding(tmp_path, '12 of 40 withdrew.', result, f'There were 28 {cohort}.', [])


@pytest.mark.parametrize('unit', ['per 100 patients', 'per 100 participants', 'per hundred people', 'custom rate'])
def test_rates_are_not_counts(tmp_path: Path, unit: str) -> None:
    """An unfamiliar rate label cannot establish a wrong scale."""
    result = calculation('a-b', {'a': (30, unit), 'b': (12, unit)}, '18')
    check_binding(tmp_path, 'The rates were 30 and 12.', result, 'Risk fell by 18 percentage points.', [])


@pytest.mark.parametrize('words', ['risk ratio was 0.3 – 70% fewer events', 'relative risk was 0.3-70% lower',
                                   'RR 0.3–70% avoided', 'relative risk was 0.3 – 70% lower'])
def test_ratio_is_independent_of_the_explanation(tmp_path: Path, words: str) -> None:
    """The unit of a labelled ratio is independent of the adjective after the percentage."""
    result = calculation('a/b', {'a': (12, 'events'), 'b': (40, 'patients')}, '0.3')
    check_binding(tmp_path, '12 of 40. Reduction 70%.', result, f'The {words}.', [])


@pytest.mark.parametrize('unit', ['events', None])
@pytest.mark.parametrize(('formula', 'answer', 'missing'), [
    ('a/40', '0.3%', ['0.3%']), ('a/40', '0.3', []), ('100*a/40', '30%', []), ('a/40*100', '30%', []),
    ('100*a/200', '6%', []), ('a/200*100', '6%', []), ('a/200', '0.06%', ['0.06%']),
])
def test_literal_total_at_binding(tmp_path: Path, unit: str | None, formula: str, answer: str, missing: list[str]) -> None:
    """Writing the denominator into the formula leaves the scale intact."""
    result = calculation(formula, {'a': (12, unit)}, answer)
    check_binding(tmp_path, 'There were 12 events.', result, f'Risk was {answer}.', missing)


def test_unlabelled_fraction_is_not_a_count(tmp_path: Path) -> None:
    """The denominator cannot cancel count units when it is not a whole number."""
    result = calculation('a/r', {'a': (15, None), 'r': (0.5, None)}, '30%')
    check_binding(tmp_path, 'Event rate (%): treated 15. Multiplier 0.5.', result, 'Control risk was 30%.', [])
