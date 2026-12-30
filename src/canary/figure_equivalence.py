"""Auditable numeric restatements of cited figures. Each proof belongs to one occurrence."""

from __future__ import annotations

import re
from fractions import Fraction
from itertools import chain
from typing import Any

from .envelope_text import DECIMAL_LENGTH
from .figure_reader import Figure, figures, word_figures

Record = dict[str, Any]
Sources = dict[str, str]
Timings = dict[tuple[Fraction, str], str]
FIXED_UNITS = {
    1: ('second', 'seconds', 'sec', 'secs', 's'),
    60: ('minute', 'minutes', 'min', 'mins'),
    3600: ('hour', 'hours', 'hr', 'hrs', 'h'),
    86400: ('day', 'days', 'd'),
    604800: ('week', 'weeks', 'wk', 'wks'),
}
SECONDS = {unit: seconds for seconds, units in FIXED_UNITS.items() for unit in units}
TIME_UNIT = '|'.join(SECONDS)
ABBREVIATIONS = {'sec', 'secs', 's', 'min', 'mins', 'hr', 'hrs', 'h', 'd', 'wk', 'wks'}
TIME = re.compile(rf'\s*({TIME_UNIT})\.?\s+(before|after)\b', re.IGNORECASE | re.ASCII)
PREVIOUS_UNIT = re.compile(rf'(?<![a-z])({TIME_UNIT}|months?|mos?|years?|yrs?|y|w|m)\.?'
                           r'(?:\s*,)?(?:\s*((?:and|plus|then|&)(?:\s+(?:a\s+)?(?:further|additional|another))?))?\s*$', re.IGNORECASE | re.ASCII)
PARTIAL_TIME = re.compile(r'(?:[/⁄÷−–—±~∼-]|\b(?:to|through|or|point)|\bbetween\s+(?:(?:about|approximately|roughly)\s+)?[\w.·]+(?:\s+\w+\.?)?\s+and|'
                          r'\b(?:hundred|thousand|million)(?:\s+and)?)\s*$', re.IGNORECASE)
YEAR_END = re.compile(r'(?:$|[.,;:)]|\s+(?:years?|yrs?|y|with|in|at|who|and|were|had|participated)\b|[-– ]year-old\b)', re.IGNORECASE)
AGE = re.compile(r'\baged?\s+([0-9]+)\s*[-–]\s*$', re.IGNORECASE)
PEOPLE = re.compile(r'(?=\s+(?:matched|learners|students|participants|patients|subjects)\b)'
                    r'(?:\s+[a-z-]+){0,5}\s+(?:learners|students|participants|patients|subjects)\b', re.IGNORECASE)
PAIR = re.compile(r'\bgroup\s*\(n\s*=\s*([0-9]+)\)\s+and\s+(?:a |the )?control group\s*\(n\s*=\s*([0-9]+)\)', re.IGNORECASE)
DIVISION = re.compile(r'\b(?:divid(?:e|ed)|split|assign(?:ed)?|randomi[sz](?:e|ed)|allocat(?:e|ed))'
                      r'(?:\s+\w+){0,5}\s+(?:into|to)\s+(?:two|2)\s+(?:equal\s+)?(?:groups|arms)\b'
                      r'|\bone of (?:two|2) (?:groups|arms)\b'
                      r'|\b(?:two|2)[ -](?:independent|parallel|disjoint|equal) (?:arms|groups)\b', re.IGNORECASE)
CONFLICT = re.compile(r'\b(?:overlap\w*|cross(?:ed)?[ -]?over|same (?:participants|subjects|patients|people)|'
                      r'shared participants|(?:in|belong(?:ed|s)? to|assigned to|allocated to|completed|underwent|received) both (?:groups|arms|conditions)|'
                      r'own controls?|within[ -]subjects?|'
                      r'(?:three|four|five|[3-9])[ -](?:study |trial |treatment )?(?:arms?|groups?))\b', re.IGNORECASE)
ARM_COUNT = re.compile(r'\b([\w-]+\s+(?:group|arm)|group|arm|wait[ -]?list|cohort)\s*\(n\s*=\s*([0-9]*)', re.IGNORECASE)
RATIO = re.compile(r'(?<![\d./])([0-9]+)\s*/\s*([0-9]+)(?![\d/]|\.\d)\s*(?:count,?\s*)?(?:which\s+)?'
                   r'(?:rounds? to|=|is|or)\s*$', re.IGNORECASE)
DENOMINATOR = re.compile(r'(?<![\d.])([0-9]+)\s+of\s+$', re.IGNORECASE)


def _proof(calculation: str, *ids: str) -> Record:
    """Keep the cited inputs in calculation order."""
    return {'calculation': calculation, 'passage_ids': list(dict.fromkeys(ids))}


def _field(record: Record, name: str) -> Record:
    """Ignore a malformed optional field locally."""
    value = record.get(name)
    return value if isinstance(value, dict) else {}


def _count(group: Record, name: str) -> int | None:
    """Read a positive, integral group count."""
    text = _field(group, name).get('text')
    if isinstance(text, str) and len(text) <= DECIMAL_LENGTH and re.fullmatch('[1-9][0-9]*', text):
        return int(text)
    return None


def _seconds(value: Fraction, unit: str) -> Fraction:
    """Convert a complete time quantity to an exact common scale."""
    return value * SECONDS[unit.lower()]


def _time_at(text: str, figure: Figure) -> re.Match[str] | None:
    """Allow a complete timing or a list of same-unit observations on either side of the check."""
    start, end, _ = figure
    timing = TIME.match(text, end)
    if not timing or (start and (text[start - 1].isalnum() or text[start - 1] in '.,·')):
        return None
    if text[timing.end(1)] == '.' and (timing[1].lower() not in ABBREVIATIONS or not timing[2].islower()):
        return None
    if PARTIAL_TIME.search(text, 0, start):
        return None
    previous = PREVIOUS_UNIT.search(text, 0, start)
    if previous and ((previous[2] or '').lower() not in ('and', '&')
                     or SECONDS.get(previous[1].lower()) != SECONDS[timing[1].lower()]):
        return None
    return timing


def _timings(text: str) -> Timings:
    """Index full numeric and verbal spans, never a suffix of a larger number."""
    readings: Timings = {}
    if re.search(r'\b(?:before|after)\b', text, re.IGNORECASE):
        for figure in chain(figures(text), word_figures(text)):
            if timing := _time_at(text, figure):
                key = _seconds(figure.value, timing[1]), timing[2].lower()
                readings.setdefault(key, text[figure.start:timing.end(1)])
    return readings


def _timing(text: str, figure: Figure, timing: re.Match[str], sources: Sources,
            cache: dict[str, Timings]) -> Record | None:
    """Convert fixed units only for the same temporal direction."""
    key = _seconds(figure.value, timing[1]), timing[2].lower()
    for pid, passage in sources.items():
        if pid not in cache:
            cache[pid] = _timings(passage)
        if original := cache[pid].get(key):
            return _proof(f'{original} = {text[figure.start:timing.end()]}', pid)
    return None


def _age(low: str, high: int, system: Record, sources: Sources) -> Record | None:
    """Require the age band's lower and exclusive upper limits in the same study population."""
    ids = system.get('passage_ids')
    if not isinstance(ids, list) or len(low) > DECIMAL_LENGTH or int(low) > high:
        return None
    lower = re.compile(rf'\b{low} years of age(?:[ \t]{{2,}}[^\n]*\n|\s+)or older\b', re.IGNORECASE)
    upper = re.compile(rf'<\s*{high + 1}\s+years old\b', re.IGNORECASE)
    older = re.compile(rf'≥\s*{high + 1}\s+years old\b', re.IGNORECASE)
    for pid in sources:
        if pid in ids and lower.search(sources[pid]):
            for other in sources:
                if (other in ids and other.rpartition('-p')[0] == pid.rpartition('-p')[0]
                        and upper.search(sources[other]) and older.search(sources[other])):
                    return _proof(f'Age < {high + 1} years = at most {high} completed years', pid, other)
    return None


def _total(total: int, groups: list[Record], sources: Sources) -> Record | None:
    """Sum distinct arms only with paired counts and a matching two-group result."""
    if len(groups) != 2 or not all(isinstance(g.get('group_id'), str) and g['group_id'] for g in groups):
        return None
    a, b = (_count(g, 'denominator') for g in groups)
    if groups[0]['group_id'] == groups[1]['group_id'] or not a or not b or a + b != total:
        return None
    if any(CONFLICT.search(t) for t in sources.values()):
        return None
    counts = [ARM_COUNT.findall(' '.join(text.lower().split())) for text in sources.values()]
    if any(len(rows) > 2 for rows in counts) or len(set(chain.from_iterable(counts))) != 2:
        return None
    for pid, passage in sources.items():
        for left, right in PAIR.findall(passage):
            if sorted([left, right]) != sorted([str(a), str(b)]):
                continue
            prefix, _, number = pid.rpartition('-p')
            context = [pid]
            if number.isdecimal() and len(number) <= DECIMAL_LENGTH:
                previous = f'{prefix}-p{int(number) - 1:0{len(number)}d}'
                if previous in sources and not DIVISION.search(passage):
                    context.insert(0, previous)
            evidence = ' '.join(sources[i] for i in context)
            if DIVISION.search(evidence):
                return _proof(f'{left} + {right} = {total}', *context)
    return None


def _percentage(ratio: re.Match[str], written: str, group: Record, sources: Sources) -> Record | None:
    """Check an explicitly restated event fraction at the precision of the printed percent."""
    a, b = _count(group, 'events'), _count(group, 'denominator')
    if not a or not b or a > b or ratio.groups() != (str(a), str(b)):
        return None
    if len(written) > DECIMAL_LENGTH or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', written):
        return None
    scale = 10 ** len(written.partition('.')[2])
    if (200 * a * scale + b) // (2 * b) != Fraction(written) * scale:
        return None
    for pid, passage in sources.items():
        if re.search(rf'(?<![\d./]){a}\s*/\s*{b}(?![\d/]|\.\d)', passage):
            return _proof(f'{a}/{b} × 100 ≈ {written}%', pid)
    return None


def _arm(events: str, total: int, after: str, group: Record, sources: Sources) -> Record | None:
    """Add complementary outcomes in one named column of three consecutive cited table rows."""
    a = _count(group, 'events')
    ids = _field(group, 'events').get('passage_ids')
    if not a or events != str(a) or _count(group, 'denominator') != total or not isinstance(ids, list):
        return None
    for pid in sources:
        prefix, _, index = pid.rpartition('-p')
        if not prefix or not index.isdecimal() or len(index) > DECIMAL_LENGTH:
            continue
        rows = [f'{prefix}-p{i:0{len(index)}d}' for i in range(int(index), int(index) + 3)]
        if not all(key in sources and key in ids for key in rows):
            continue
        header, first, second = [[cell.strip().lower() for cell in sources[key].split('|')] for key in rows]
        for j, label in enumerate(first):
            if not label.startswith('persistent ') or j >= len(second) or second[j] != label.removeprefix('persistent ') + ' cessation':
                continue
            for col in range(j + 1, min(len(header), len(first), len(second))):
                if (first[col] == events and second[col] == str(total - a) and header[col]
                        and re.match(rf'\s+{re.escape(header[col])}\b', after, re.IGNORECASE)):
                    return _proof(f'{header[col]} · {a} + {total - a} = {total}', *rows)
    return None


def equivalent(text: str, figure: Figure, sources: Sources, results: list[Record],
               cache: dict[str, Timings]) -> Record | None:
    """Find a cited calculation for one otherwise missing figure without expanding the literal value set."""
    start, end, value = figure
    before, after = text[:start], text[end:]
    age = AGE.search(before)
    if before.endswith(('−', '-', '–')) and not age:
        return None
    if timing := _time_at(text, figure):
        return _timing(text, figure, timing, sources, cache)
    ratio = RATIO.search(before) if after.startswith('%') else None
    arm = DENOMINATOR.search(before)
    people = PEOPLE.match(after) if not arm else None
    if not ratio and not (value.denominator == 1 and (age or people or arm)):
        return None
    for result in sorted(results, key=lambda r: r['id']):
        refs = result.get('reference_ids')
        if not isinstance(refs, list):
            continue
        linked = {pid: t for pid, t in sources.items() if '-p' in pid and pid.rpartition('-p')[0] in refs}
        if age and value.denominator == 1 and YEAR_END.match(after):
            system = _field(_field(result, 'fields'), 'system')
            if proof := _age(age[1], int(value), system, linked):
                return proof
        groups = _field(result, 'outcome_result').get('groups')
        if not isinstance(groups, list) or not all(isinstance(g, dict) for g in groups):
            continue
        if people and (proof := _total(int(value), groups, linked)):
            return proof
        for group in groups:
            if ratio and (proof := _percentage(ratio, text[start:end], group, linked)):
                return proof
            if arm and value.denominator == 1 and (proof := _arm(arm[1], int(value), after, group, linked)):
                return proof
    return None
