"""Effect sizes computed from each group's mean, standard deviation and size, to check the inputs a synthesis pools."""
from decimal import Decimal, InvalidOperation
import math
import re

MEASURES = {'md': re.compile(r'\b(?:mean differences?|MD|WMD)\b', re.IGNORECASE),
            'smd': re.compile(r'\bstandardi[sz]ed mean differences?\b|\bSMD\b|\bhedges\W*s? g\b|\bcohen\W*s? d\b',
                              re.IGNORECASE)}
ESTIMATE_TOLERANCE = {'md': 0.01, 'smd': 0.02}
ERROR_TOLERANCE = {'md': 0.01, 'smd': 0.10}


def measure(text: object) -> str | None:
    """The effect measure a synthesis names: md for a mean difference, smd for a standardised one, else None."""
    if not isinstance(text, str):
        return None
    if MEASURES['smd'].search(text):
        return 'smd'
    return 'md' if MEASURES['md'].search(text) else None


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
    """The mean difference and Hedges' g with their standard errors, first group minus second, from a two-group result
    whose groups each record a numeric mean, a positive standard deviation and a size of at least two; else None."""
    groups = _groups(result)
    if groups is None:
        return None
    (m1, sd1, n1), (m2, sd2, n2) = groups
    md, md_se = m1 - m2, math.sqrt(sd1 ** 2 / n1 + sd2 ** 2 / n2)
    pooled = math.sqrt(((n1 - 1) * sd1 ** 2 + (n2 - 1) * sd2 ** 2) / (n1 + n2 - 2))
    d = md / pooled
    g = d * (1 - 3 / (4 * (n1 + n2) - 9))
    g_se = math.sqrt((n1 + n2) / (n1 * n2) + g ** 2 / (2 * (n1 + n2)))
    return {'md': {'estimate': md, 'standard_error': md_se}, 'smd': {'estimate': g, 'standard_error': g_se}}


def _close(recorded: float, value: float, tolerance: float) -> bool:
    return abs(recorded - value) <= tolerance * max(abs(value), 1e-9) + 0.005


def differences(kind: str, entry: dict, result: dict) -> list[dict]:
    """Where a pooled input's estimate or standard error differs from the value computed from its result's groups.
    The estimate may run either way round, as the groups' order does not say which is the intervention."""
    found = computed(result)
    if found is None or kind not in found:
        return []
    expected = found[kind]
    gaps = []
    estimate, error = entry.get('estimate'), entry.get('standard_error')
    if isinstance(estimate, (int, float)) and not any(
            _close(estimate, sign * expected['estimate'], ESTIMATE_TOLERANCE[kind]) for sign in (1, -1)):
        gaps.append({'field': 'estimate', 'recorded': estimate, 'computed': round(expected['estimate'], 4)})
    if isinstance(error, (int, float)) and not _close(error, expected['standard_error'], ERROR_TOLERANCE[kind]):
        gaps.append({'field': 'standard_error', 'recorded': error, 'computed': round(expected['standard_error'], 4)})
    return gaps
