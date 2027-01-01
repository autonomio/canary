"""Scale invariants apply independently of the value and shape of the recorded expression."""

from itertools import product

import pytest

from canary.figure_scale import COUNT, PERCENTAGE, RATIO, UNLABELLED, percentage_scale


@pytest.mark.parametrize('formula', [
    'a/b', 'a/(b+0)', 'abs(-a)/b', 'a/(a+b)', 'a/(b+c)', '(a+b)/(c+d)', '(b-a)/b',
    '(a+b-b)/b', '(a*2)/(2*b)', '(a/b)*100/100', 'a/b * 100 * 10**-2',
])
@pytest.mark.parametrize('units', list(product([COUNT, UNLABELLED], repeat=4)))
def test_equivalent_count_dimensions_cancel(formula: str, units: tuple) -> None:
    """Adding labels or computing an intermediate count cannot convert a ratio to a percentage."""
    inputs = dict(zip('abcd', units))
    assert percentage_scale(formula, inputs) is False
    for conversion in ('100 * ({})', '({}) / 0.01', '({}) * 10**2'):
        assert percentage_scale(conversion.format(formula), inputs) is True


def test_an_uncertain_scale_can_cancel_or_require_review() -> None:
    """A multiplier with known scale does not decide which of two source readings applies."""
    inputs = {'x': UNLABELLED, 'r': RATIO, 'n': COUNT, 'p': PERCENTAGE}
    assert percentage_scale('x*r', inputs) is None
    assert percentage_scale('x/n', inputs) is False
    assert percentage_scale('p*r', inputs) is True
    assert percentage_scale('n*r', inputs) is False
    assert percentage_scale('p/p', inputs) is False
    assert percentage_scale('p*n/n', inputs) is True
    assert percentage_scale('exp(r)', inputs) is None
