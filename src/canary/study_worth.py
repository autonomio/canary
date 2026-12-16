"""Effective number of studies for one outcome, with exact bounds for grade decisions."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from fractions import Fraction
from math import isqrt
from typing import Any

LOW_FLOOR = Fraction(9, 5)
DURATION = re.compile(r'\s*([0-9]+(?:\.[0-9]+)?)\s*(day|week|month|year)s?\s*', re.IGNORECASE)
UNKNOWN = (Fraction(1), 1)
NONE = (Fraction(0), 1)


def _correlation(shared: Any, size: Any, other_size: Any) -> tuple[Fraction, int]:
    """The upper bound of the correlation between two studies' results, as numerator and the integer under the root."""
    if size == 0 or other_size == 0:
        return NONE
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (shared, size, other_size)):
        return UNKNOWN
    if shared == 0:
        return NONE
    return Fraction(shared), size * other_size


def _bounds(term: tuple[Fraction, int], digits: int) -> tuple[Fraction, Fraction]:
    value, root = term
    exact = isqrt(root)
    if exact * exact == root:
        return value / exact, value / exact
    scale = 10 ** digits
    low = Fraction(isqrt(root * scale * scale), scale)
    return value / (low + Fraction(1, scale)), value / low


@dataclass(frozen=True)
class Worth:
    """How many independent studies a claim's evidence amounts to, kept exact: each pair's correlation is a numerator
    over the square root of an integer."""

    study_ids: tuple[str, ...]
    pairs: tuple[dict, ...]

    @property
    def studies(self) -> int:
        """Count the distinct studies behind this claim."""
        return len(self.study_ids)

    @property
    def correlations(self) -> tuple:
        """Return the pairwise correlations used to compute worth."""
        return tuple(pair['correlation'] for pair in self.pairs)

    @property
    def flagged(self) -> tuple:
        """List the study pairs that need review."""
        return tuple(tuple(pair['study_ids']) for pair in self.pairs if pair['flagged'])

    def _sums(self, digits: int) -> tuple[Fraction, Fraction]:
        bounds = [_bounds(term, digits) for term in self.correlations]
        return sum((b[0] for b in bounds), Fraction(0)), sum((b[1] for b in bounds), Fraction(0))

    def at_least(self, floor: Fraction) -> bool:
        """Whether the worth is at least the floor, decided exactly; no counted study is worth nothing."""
        n = self.studies
        if n == 0:
            return False
        limit = (Fraction(n * n) / floor - n) / 2
        digits = 8
        while True:
            low, high = self._sums(digits)
            if high <= limit:
                return True
            if low > limit:
                return False
            digits *= 2

    def approximate(self, digits: int = 12) -> Fraction:
        """The worth to within 10^-digits, for display."""
        if self.studies == 0:
            return Fraction(0)
        low, high = self._sums(digits)
        return Fraction(self.studies ** 2) / (self.studies + low + high)


def field_key(value: Any) -> str:
    """Distinguish stated text from unstated fields without treating explanatory notes as data."""
    if isinstance(value, dict) and 'state' in value:
        value = {'state': value['state']}
    return json.dumps(value, sort_keys=True)


def time_point(value: Any) -> Any:
    """A time point as it is compared: text as written; a typed time point as its value, unit and start, with the
    value as an exact fraction and without its span; an unstated one as its state."""
    if not isinstance(value, dict) or 'state' in value:
        return field_key(value)
    number = value['value']
    return (Fraction(number['decimal']) if 'decimal' in number else number['state'],
            field_key(value['unit']), field_key(value['from']))


def stated_time_point(value: Any) -> bool:
    """Whether a time point is given: as text, or typed with its value, unit and start all stated."""
    if isinstance(value, str):
        return True
    return isinstance(value, dict) and 'state' not in value and not any(
        isinstance(part, dict) and 'state' in part for part in (value['value'], value['unit'], value['from']))


def _value_unit_start(value: Any) -> tuple[Fraction, str, Any] | None:
    """A time point's value, unit and start, the start None when unstated: a typed one with its value and unit stated,
    or text that is only a value and a unit, as "6 weeks"; None for any other."""
    if isinstance(value, str):
        found = DURATION.fullmatch(value)
        return (Fraction(found.group(1)), found.group(2).lower(), None) if found else None
    if not isinstance(value, dict) or 'state' in value:
        return None
    number, unit, start = value.get('value'), value.get('unit'), value.get('from')
    if not isinstance(number, dict) or 'decimal' not in number or not isinstance(unit, str):
        return None
    return Fraction(number['decimal']), unit, None if isinstance(start, dict) and 'state' in start else start


def _start_name(start: Any) -> str | None:
    """A named start's name, case folded and stripped; None for a listed start or an empty name."""
    if isinstance(start, dict) and isinstance(start.get('other'), str):
        return start['other'].casefold().strip() or None
    return None


def same_start(one: Any, other: Any) -> bool:
    """Whether two stated starts are the same: equal, or two named starts whose names are equal ignoring case or
    where one name ends with the other as whole words, as "discharge" and "emergency-department discharge"."""
    if field_key(one) == field_key(other):
        return True
    names = _start_name(one), _start_name(other)
    if None in names:
        return False
    shorter, longer = sorted(names, key=len)
    return shorter == longer or longer.endswith(shorter) and not longer[-len(shorter) - 1].isalnum()


def same_time_point(one: Any, other: Any) -> bool:
    """Whether two time points name the same time: equal as written, or with equal value and unit and either the
    same start by `same_start` or the start unstated on either side; two different stated starts do not match."""
    if stated_time_point(one) and stated_time_point(other) and time_point(one) == time_point(other):
        return True
    first, second = _value_unit_start(one), _value_unit_start(other)
    if first is None or second is None or first[:2] != second[:2]:
        return False
    return first[2] is None or second[2] is None or same_start(first[2], second[2])


def matches_outcome(entry: dict, outcome: dict) -> bool:
    """Check whether the shared counts describe the claim’s outcome."""
    identity = entry['outcome']
    measurement = identity.get('measurement')
    return (isinstance(identity['name'], str) and identity['name'] == outcome.get('name')
            and same_time_point(identity['time_point'], outcome.get('time_point'))
            and (not isinstance(measurement, str) or measurement == outcome.get('measurement')))


def population_key(entry: dict) -> str:
    """Identify the population independently of the explanation of an unstated value."""
    return field_key(entry.get('analysis_population', {'state': 'unreported'}))


def sharing_counts(entry: dict) -> tuple[int | None, int | None, int | None]:
    """Interpret schema integers identically for the overlap check and the calculation."""
    def count(value: Any) -> int | None:
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value if type(value) is int else None
    return count(entry['shared']), count(entry['size']), count(entry['other_size'])


def _population(reports: dict) -> str | None:
    itt = field_key('intention_to_treat')
    if itt in reports:
        return itt
    if len(reports) == 1:
        return next(iter(reports))
    agreed = [name for name, entries in reports.items() if len({side for side, _ in entries}) == 2]
    return agreed[0] if len(agreed) == 1 else None


def _pair(ids: tuple, reports: dict | None, stated: bool) -> dict:
    """Use the largest overlap reported for the selected population. Flag conflicting counts."""
    independent = stated and reports is None
    selected = _population(reports or {})
    counts = {entry for population, entries in (reports or {}).items() if selected is None or population == selected
              for _, entry in entries}
    chosen = (0, None, None) if independent else (None, None, None)
    correlation = NONE if independent else UNKNOWN
    if counts:
        def squared(entry: tuple) -> Fraction:
            value, root = _correlation(*entry)
            return value * value / root
        chosen = max(sorted(counts, key=repr), key=squared)
        correlation = _correlation(*chosen)
    return {'study_ids': list(ids), 'linked': reports is not None, 'shared': chosen[0], 'size': chosen[1],
            'other_size': chosen[2], 'correlation': correlation,
            'flagged': len(counts) > 1 or (selected is None and len(reports or {}) > 1),
            'analysis_population': json.loads(selected) if selected is not None else None,
            'unknown': correlation == UNKNOWN and None in chosen}


def worth(study_ids: list[str], outcome: Any, records: dict[str, list[dict]], resolve: dict[str, str]) -> Worth:
    """Count each study once. A known link with no count for this outcome implies complete overlap."""
    ids = tuple(i for i in dict.fromkeys(study_ids) if records.get(i))
    outcome = outcome if isinstance(outcome, dict) else {}
    stated = isinstance(outcome.get('name'), str) and stated_time_point(outcome.get('time_point'))
    reports: dict[tuple[str, ...], dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for study_id in ids:
        for study in records[study_id]:
            for link in study.get('sharing', []):
                other = resolve.get(link['study_id'])
                if other not in ids or other == study_id:
                    continue
                pair = tuple(sorted((study_id, other)))
                observations = reports[pair]
                for entry in link['outcomes']:
                    if matches_outcome(entry, outcome):
                        shared, size, other_size = sharing_counts(entry)
                        sizes = (size, other_size) if study_id == pair[0] else (other_size, size)
                        observations[population_key(entry)].add((study_id, (shared, *sizes)))
    pairs = (tuple(sorted(pair)) for pair in combinations(ids, 2))
    return Worth(ids, tuple(_pair(pair, reports.get(pair), stated) for pair in pairs))


def _decimal(value: Fraction, places: int = 4) -> str:
    scaled = round(value * 10 ** places)
    sign = '-' if scaled < 0 else ''
    whole, part = divmod(abs(scaled), 10 ** places)
    return f'{sign}{whole}.{part:0{places}d}'


def _exact(term: tuple[Fraction, int]) -> str | None:
    value, root = term
    exact = isqrt(root)
    return str(value / exact) if exact * exact == root else None


def _written(term: tuple[Fraction, int]) -> str:
    return _exact(term) or f'{term[0]}/√{term[1]}'


def worth_report(found: Worth, keys: dict[str, str]) -> dict:
    """The worth and the numbers behind it, for readers: exact where it is rational, and to four places. In each pair,
    `size` is the first study's and `other_size` the second's."""
    exact = [_exact(term) for term in found.correlations]
    value = None
    if found.studies == 0:
        value = Fraction(0)
    elif all(e is not None for e in exact):
        value = Fraction(found.studies ** 2) / (found.studies + 2 * sum((Fraction(e) for e in exact if e is not None), Fraction(0)))
    return {
        'exact': None if value is None else str(value),
        'decimal': _decimal(value if value is not None else found.approximate()),
        'at_least_1_8': found.at_least(LOW_FLOOR),
        'studies': [{'id': i, 'key': keys.get(i)} for i in found.study_ids],
        'pairs': [{**{k: v for k, v in pair.items() if k != 'correlation'},
                   'correlation': {'exact': _written(pair['correlation']),
                                   'decimal': _decimal(sum(_bounds(pair['correlation'], 12), Fraction(0)) / 2)}}
                  for pair in found.pairs],
    }
