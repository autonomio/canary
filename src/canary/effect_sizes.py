"""Effect sizes computed from each group's mean, standard deviation and size, to check the inputs a synthesis pools."""
from decimal import Decimal, InvalidOperation
import math
import re

RATIO = ('ratio', 'relative risk', 'odds', 'hazard')
STANDARDISED = ('standardised mean difference', 'standardized mean difference', 'smd')
MEAN_DIFFERENCE = ('mean difference', 'difference in means', 'difference between means', 'difference of means', 'md', 'wmd')
ESTIMATE_TOLERANCE = {'md': 0.01, 'hedges_g': 0.02, 'cohens_d': 0.02}
ERROR_TOLERANCE = {'md': 0.01, 'hedges_g': 0.10, 'cohens_d': 0.10}
CANDIDATES = {'md': ('md',), 'hedges_g': ('hedges_g',), 'cohens_d': ('cohens_d',), 'smd': ('hedges_g', 'cohens_d')}


def _words(text: object) -> str:
    return ' ' + ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(text or '').casefold()).split()) + ' '


def measure(text: object) -> str | None:
    """The effect measure a synthesis or result names: ratio; md for a difference in means; hedges_g, cohens_d, or smd
    for a standardised mean difference that names neither; else None."""
    if not isinstance(text, str):
        return None
    words = _words(text)
    if any(f' {term} ' in words or f' {term}s ' in words for term in RATIO):
        return 'ratio'
    if ' hedges g ' in words or ' hedge s g ' in words:
        return 'hedges_g'
    if ' cohens d ' in words or ' cohen s d ' in words:
        return 'cohens_d'
    if any(f' {term} ' in words for term in STANDARDISED):
        return 'smd'
    return 'md' if any(f' {term} ' in words for term in MEAN_DIFFERENCE) else None


COUNTED = ('risk', 'rate', 'rates', 'proportion', 'proportions', 'percentage', 'percent', 'events', 'count', 'counts',
           'incidence', 'prevalence')


def counted(text: object) -> bool:
    """Whether an effect measure is a ratio or compares counts of events, whose groups record no standard deviation."""
    return measure(text) == 'ratio' or any(f' {word} ' in _words(text) for word in COUNTED)


def continuous(text: object) -> bool:
    """Whether an effect measure is on a continuous outcome summarised by group means: a mean difference or a
    standardised one, or one that names means and is not a ratio."""
    found = measure(text)
    return found in ('md', 'hedges_g', 'cohens_d', 'smd') or (
        found is None and any(f' {word} ' in _words(text) for word in ('mean', 'means')))


def number(field: object) -> float | None:
    """A recorded value that is one plain finite number, else None."""
    text = field.get('text') if isinstance(field, dict) else None
    try:
        value = Decimal(str(text).strip()) if isinstance(text, str) else None
    except InvalidOperation:
        return None
    return float(value) if value is not None and value.is_finite() else None


def _groups(result: dict) -> list[tuple[float, float, float]] | None:
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    groups = recorded.get('groups') if isinstance(recorded.get('groups'), list) else []
    found = []
    for group in groups:
        if not isinstance(group, dict):
            return None
        mean, sd, size = (number(group.get(key)) for key in ('value', 'standard_deviation', 'denominator'))
        if mean is None or sd is None or size is None or sd <= 0 or size < 2:
            return None
        found.append((mean, sd, size))
    return found if len(found) == 2 else None


def computed(result: dict) -> dict[str, dict[str, float]] | None:
    """The mean difference, Cohen's d and Hedges' g with their standard errors, first group minus second, from a
    two-group result whose groups each record a numeric mean, a positive standard deviation and a size of at least two;
    else None."""
    groups = _groups(result)
    if groups is None:
        return None
    (m1, sd1, n1), (m2, sd2, n2) = groups
    md, md_se = m1 - m2, math.sqrt(sd1 ** 2 / n1 + sd2 ** 2 / n2)
    pooled = math.sqrt(((n1 - 1) * sd1 ** 2 + (n2 - 1) * sd2 ** 2) / (n1 + n2 - 2))
    d = md / pooled
    g = d * (1 - 3 / (4 * (n1 + n2) - 9))

    def error(value: float) -> float:
        return math.sqrt((n1 + n2) / (n1 * n2) + value ** 2 / (2 * (n1 + n2)))
    return {'md': {'estimate': md, 'standard_error': md_se}, 'cohens_d': {'estimate': d, 'standard_error': error(d)},
            'hedges_g': {'estimate': g, 'standard_error': error(g)}}


def _close(recorded: float, value: float, tolerance: float) -> bool:
    return abs(recorded - value) <= tolerance * max(abs(value), 1e-9) + 0.005


def differences(kind: str, entry: dict, result: dict) -> list[dict]:
    """Where a pooled input's estimate or standard error differs from the value computed from its result's groups by
    the formula its measure names, for a result whose estimate compares independent groups without adjustment, the only
    design these formulas fit; a standardised mean difference that names neither g nor d stands if it matches
    either. The estimate may run either way round, as the groups' order does not say which is the intervention."""
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    found = computed(result) if recorded.get('estimate_basis') == 'independent_groups' else None
    if found is None or kind not in CANDIDATES:
        return []
    from .meta_analysis import figure
    estimate, error = figure(entry.get('estimate')), figure(entry.get('standard_error'))
    best = []
    for candidate in CANDIDATES[kind]:
        expected = found[candidate]
        gaps = []
        if estimate is not None and not any(
                _close(estimate, sign * expected['estimate'], ESTIMATE_TOLERANCE[candidate]) for sign in (1, -1)):
            gaps.append({'field': 'estimate', 'recorded': entry.get('estimate'), 'computed': round(expected['estimate'], 4), 'formula': candidate})
        if error is not None and not _close(error, expected['standard_error'], ERROR_TOLERANCE[candidate]):
            gaps.append({'field': 'standard_error', 'recorded': entry.get('standard_error'), 'computed': round(expected['standard_error'], 4),
                         'formula': candidate})
        if not gaps:
            return []
        best = best or gaps
    return best
