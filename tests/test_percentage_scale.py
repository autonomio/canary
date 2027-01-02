"""Scale invariants apply independently of the value and shape of the recorded expression."""

from itertools import product

import pytest

from canary.figure_reader import figures
from canary.figure_scale import (
    COUNT,
    PERCENTAGE,
    RATIO,
    UNLABELLED,
    occurrences,
    percentage_scale,
    recorded_scale,
)


@pytest.mark.parametrize('formula', [
    'a/b', 'a/(a+28)', 'a/(28+a)', 'a/(a+(20+8))', 'a/(b+0)', 'abs(-a)/b', 'a/(a+b)', 'a/(b+c)', '(a+b)/(c+d)', '(b-a)/b',
    '(a+b-b)/b', '(a*2)/(2*b)', '(a/b)*100/100', 'a/b * 100 * 10**-2',
])
@pytest.mark.parametrize('units', list(product([COUNT, UNLABELLED], repeat=4)))
def test_equivalent_count_dimensions_cancel(formula: str, units: tuple) -> None:
    """Adding labels or computing an intermediate count cannot convert a ratio to a percentage."""
    inputs = dict(zip('abcd', units))
    assert percentage_scale(formula, inputs) is False
    for conversion in ('100 * ({})', '({}) / 0.01', '({}) * 10**2', '10 * ({}) * 10', '({}) * 1000 / 10',
                       '50 * ({}) * 2', '({}) * (100 * 2) / 2', '(100 / 4) * ({}) * 4'):
        assert percentage_scale(conversion.format(formula), inputs) is True


def test_an_uncertain_scale_can_cancel_or_require_review() -> None:
    """A multiplier with known scale does not decide which of two source readings applies."""
    inputs = {'x': UNLABELLED, 'r': RATIO, 'n': COUNT, 'p': PERCENTAGE}
    assert percentage_scale('x*r', inputs) is None
    assert percentage_scale('x/n', inputs) is False
    assert percentage_scale('p*r', inputs) is True
    assert percentage_scale('p*0.5', inputs) is not False
    assert percentage_scale('p/2', inputs) is not False
    assert percentage_scale('p/100', inputs) is False
    assert percentage_scale('n*r', inputs) is False
    assert percentage_scale('p/p', inputs) is False
    assert percentage_scale('p*n/n', inputs) is True
    assert percentage_scale('exp(r)', inputs) is None


@pytest.mark.parametrize('text', [
    '30/100 (30%)', '30% (30 of 100)', '30 out of 100. The rate was 30%.',
])
def test_every_occurrence_survives_unit_assignment(text: str) -> None:
    """A count and a percentage with identical digits remain distinct in either order."""
    readings = occurrences(text, list(figures(text)))
    assert {scale for f, scale in readings if f.value == 30} == {COUNT, PERCENTAGE}
    assert [scale for f, scale in readings if f.value == 100] == [COUNT]


@pytest.mark.parametrize(('words', 'percentages'), [
    ('12, 18 and 35%', [12, 18, 35]), ('12, 18, or 35 percent', [12, 18, 35]),
    ('12–35%', [12, 35]), ('Between 12 and 35%', [12, 35]), ('12 to 35%', [12, 35]),
    ('fell by 12 to 35%', [35]), ('12, 35% lower', [35]), ('12 and 35% withdrew', [35]),
    ('12–35% lower', [12, 35]), ('12 - 35% lower', [35]),
    ('12 PP participants', []), ('12 PP lower', [12]), ('12 PP.', [12]), ('12 — 35%', [35]), ('12 p.p.', [12]), ('35% at 35 days', [35]),
])
def test_shared_units_have_local_boundaries(words: str, percentages: list[int]) -> None:
    """Punctuation alone cannot transfer units."""
    assert [f.value for f, unit in occurrences(words, list(figures(words))) if unit == PERCENTAGE] == percentages


@pytest.mark.parametrize('rate', ['p', '100*a/b', 'a/(b*0.01)', 'p*q/100'])
def test_equivalent_rates_share_one_scale(rate: str) -> None:
    """A converted rate can be combined with a recorded percentage in either order."""
    units = {'p': PERCENTAGE, 'q': PERCENTAGE, 'a': COUNT, 'b': COUNT}
    for expression in (f'q-({rate})', f'({rate})+q'):
        assert percentage_scale(expression, units) is True
        assert percentage_scale(f'({expression})/100', units) is False
        assert percentage_scale(f'({expression})/2', units) is None


def test_literal_counts_leave_other_weights_alone() -> None:
    """Conversion and normalisation are independent of the numerical value of the total."""
    for count in (COUNT, UNLABELLED):
        inputs = {'a': count, 'b': count}
        for total in (2, 40, 100, 200, 1000):
            assert percentage_scale(f'a/{total}', inputs) is False
            assert percentage_scale(f'100*a/{total}', inputs) is True
            assert percentage_scale(f'a/{total}*100', inputs) is True
        assert percentage_scale('(a+b)/2', inputs) is None
        assert percentage_scale('a*(1/2)', inputs) is None


def test_only_explicit_units_override_citations() -> None:
    """Column headings can mix counts with rates, while per-hundred rates are percentages."""
    for unit in ('No. (%)', 'events (%)', 'custom rate', 'per 100,000 people'):
        assert recorded_scale('12', unit) is None
        assert recorded_scale('12%', unit) == PERCENTAGE
    assert recorded_scale('12', 'per 100 patients') == PERCENTAGE
    assert recorded_scale('12', 'events') == COUNT
