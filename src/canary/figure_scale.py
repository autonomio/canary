"""Track count dimensions and powers of ten through reproduced arithmetic."""

from __future__ import annotations

import ast
import re
from decimal import Decimal
from typing import NamedTuple

from .conversions import Unsupported, evaluate
from .figure_reader import Figure


class Scale(NamedTuple):
    """A quotient cancels like dimensions even when the counts have no unit label."""

    counts: int = 0
    tens: int = 0
    uncertain: bool = False

    def product(self, other: Scale, sign: int) -> Scale:
        """Add exponents for multiplication and subtract them for division."""
        counts = self.counts + sign * other.counts
        return Scale(counts, self.tens + sign * other.tens,
                     counts != 0 and (self.uncertain or other.uncertain))


COUNT = Scale(counts=1)
UNLABELLED = Scale(counts=1, uncertain=True)
RATIO = Scale()
PERCENTAGE = Scale(tens=2)


def _constant(term: ast.expr) -> bool:
    """Literal arithmetic has no measured input."""
    return not any(isinstance(part, ast.Name) for part in ast.walk(term))


def _dimension(term: ast.expr, inputs: dict[str, Scale]) -> Scale:
    """Reduce the same arithmetic tree as the numeric check, without using its result as a unit."""
    if isinstance(term, ast.Name):
        return inputs[term.id]
    if isinstance(term, ast.UnaryOp):
        return _dimension(term.operand, inputs)
    if isinstance(term, ast.Call) and isinstance(term.func, ast.Name) and term.func.id == 'abs':
        return _dimension(term.args[0], inputs)
    if _constant(term):
        factor = Decimal(str(abs(evaluate(ast.unparse(term), {})))).normalize()
        return Scale(tens=factor.adjusted()) if factor.as_tuple().digits == (1,) else RATIO
    if not isinstance(term, ast.BinOp):
        raise Unsupported('Function has no known percentage scale')
    a = _dimension(term.left, inputs)
    b = _dimension(term.right, inputs)
    if isinstance(term.op, (ast.Mult, ast.Div)):
        return a.product(b, 1 if isinstance(term.op, ast.Mult) else -1)
    if isinstance(term.op, (ast.Add, ast.Sub)):
        if _constant(term.left):
            return b
        if _constant(term.right):
            return a
        if a[:2] == b[:2]:
            return Scale(a.counts, a.tens, a.uncertain or b.uncertain)
        if not (a.uncertain or b.uncertain):
            raise ValueError('Incompatible units in a sum')
    raise Unsupported('The units do not establish a scale')


def percentage_scale(expression: str, inputs: dict[str, Scale]) -> bool | None:
    """Return None for a reproduced result whose scale needs the auditor's judgment."""
    try:
        result = _dimension(ast.parse(expression, mode='eval').body, inputs)
    except Unsupported:
        return None
    except ValueError:
        return False
    return None if result.uncertain else result.tens == PERCENTAGE.tens


UNIT = re.compile(
    r'\s*[-‐‑–]?\s*(?:%|pct\b|per[ -]*cent(?:age)?(?![a-z])|'
    r'p\.?p\b\.?(?!\s+(?:analysis|cohort|group|participants?|patients?|population|subjects?)\b))', re.IGNORECASE)
COUNT_NOUN = re.compile(r'\s+(?:participants?|patients?|people|subjects?|events?|cases?)\b', re.IGNORECASE)
RATIO_LABEL = re.compile(r'\b(?:RR|HR|OR|(?i:ratio))\s*(?:=|:|of|was)?\s*$')
CHANGE = re.compile(r'\b(?:rose|fell|grew|changed|dropped|declined|increased|reduced|decreased|improved)\s+by\s*$', re.IGNORECASE)
BETWEEN = re.compile(r'\bbetween\s+$', re.IGNORECASE)
RANGE = re.compile(r'[-−–—]|to', re.IGNORECASE)
FINAL_JOIN = re.compile(r',?\s*(and|or)', re.IGNORECASE)
FRACTION = re.compile(r'/|(?:out\s+)?of', re.IGNORECASE)


def recorded_scale(value: object, unit: object) -> Scale | None:
    """An explicit unit takes priority over the wording of the cited passage."""
    if isinstance(value, str) and value.strip().endswith('%'):
        return PERCENTAGE
    label = unit.strip().casefold() if isinstance(unit, str) else ''
    if label in {'', 'unknown', 'unclear', 'not_reported'}:
        return None
    if UNIT.match(label) or re.search(r'\(\s*%\s*\)', label):
        return PERCENTAGE
    if label in {'ratio', 'rr', 'hr', 'or', 'proportion', 'fraction', 'unitless'} or label.endswith(' ratio'):
        return RATIO
    return COUNT


def _shared_start(text: str, row: list[Figure], last: int) -> int:
    """Return the first member of a range or coordinated list with one trailing unit."""
    if last == 0:
        return last
    prior = row[last - 1]
    separator = text[prior.end:row[last].start].strip().casefold()
    if RANGE.fullmatch(separator):
        return last if separator == 'to' and CHANGE.search(text, 0, prior.start) else last - 1
    if separator == 'and' and BETWEEN.search(text, 0, prior.start):
        return last - 1
    if FINAL_JOIN.fullmatch(separator):
        first = last - 1
        while first > 0 and text[row[first - 1].end:row[first].start].strip() == ',':
            first -= 1
        if first < last - 1:
            return first
    return last


def occurrences(text: str, row: list[Figure]) -> list[tuple[Figure, Scale]]:
    """Attach units to positions before considering any repeated magnitude."""
    units = [UNLABELLED] * len(row)
    for i, number in enumerate(row):
        if UNIT.match(text, number.end):
            first = _shared_start(text, row, i)
            units[first:i + 1] = [PERCENTAGE] * (i + 1 - first)
        elif i and FRACTION.fullmatch(text[row[i - 1].end:number.start].strip()):
            units[i - 1] = units[i] = COUNT
        elif COUNT_NOUN.match(text, number.end):
            units[i] = COUNT
        elif RATIO_LABEL.search(text, 0, number.start):
            units[i] = RATIO
    return list(zip(row, units))
