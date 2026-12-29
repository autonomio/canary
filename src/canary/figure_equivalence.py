"""Auditable numeric restatements of cited figures. Each proof belongs to one occurrence."""

from __future__ import annotations

import re
from fractions import Fraction
from typing import Any

from .envelope_text import DECIMAL_LENGTH
from .figure_reader import Figure

Record = dict[str, Any]
Sources = dict[str, str]
SECONDS = {'second': 1, 'sec': 1, 'minute': 60, 'min': 60, 'hour': 3600, 'hr': 3600,
           'day': 86400, 'week': 604800}
TIME = re.compile(r'\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\s+(before|after)\b', re.IGNORECASE | re.ASCII)
TIMING = re.compile(r'(?<![\w.−/-])(?<![0-9],)(one|[0-9]+(?:\.[0-9]+)?)' + TIME.pattern, re.IGNORECASE | re.ASCII)
AGE = re.compile(r'\baged?\s+([0-9]+)\s*[-–]\s*$', re.IGNORECASE)
PEOPLE = re.compile(r'(?=\s+(?:matched|learners|students|participants|patients|subjects)\b)'
                    r'(?:\s+[a-z-]+){0,5}\s+(?:learners|students|participants|patients|subjects)\b', re.IGNORECASE)
PAIR = re.compile(r'\bgroup\s*\(n\s*=\s*([0-9]+)\)\s+and\s+(?:a |the )?control group\s*\(n\s*=\s*([0-9]+)\)', re.IGNORECASE)
OVERLAP = re.compile(r'\b(?:overlapping|cross[ -]?over|same participants|shared participants|participants in both groups)\b', re.IGNORECASE)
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


def _timing(value: Fraction, timing: re.Match[str], sources: Sources) -> Record | None:
    """Convert fixed units only for the same temporal direction."""
    unit, direction = timing.group(1).lower(), timing.group(2).lower()
    for pid, passage in sources.items():
        for amount, other, side in TIMING.findall(passage.lower()):
            if side != direction or len(amount) > DECIMAL_LENGTH:
                continue
            n = Fraction(1 if amount == 'one' else amount)
            if n * SECONDS[other.rstrip('s')] == value * SECONDS[unit.rstrip('s')]:
                return _proof(f'{amount} {other} = {value} {unit} {direction}', pid)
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
    if groups[0]['group_id'] == groups[1]['group_id'] or any(OVERLAP.search(t) for t in sources.values()):
        return None
    a, b = (_count(g, 'denominator') for g in groups)
    if a and b and a + b == total:
        for pid, passage in sources.items():
            for left, right in PAIR.findall(passage):
                if sorted([left, right]) == sorted([str(a), str(b)]):
                    return _proof(f'{left} + {right} = {total}', pid)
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


def equivalent(text: str, figure: Figure, sources: Sources, results: list[Record]) -> Record | None:
    """Find a cited calculation for one otherwise missing figure without expanding the literal value set."""
    start, end, value = figure
    before, after = text[:start], text[end:]
    age = AGE.search(before)
    if before.endswith(('−', '-', '–')) and not age:
        return None
    if timing := TIME.match(after):
        return _timing(value, timing, sources)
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
        if age and value.denominator == 1 and not re.match(r'\s*(?:months?|weeks?|days?|hours?)\b', after, re.IGNORECASE):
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
