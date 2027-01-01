"""Track count dimensions and exact scale factors through reproduced arithmetic."""

from __future__ import annotations

import ast
import re
from fractions import Fraction
from typing import NamedTuple

from .conversions import Unsupported, evaluate
from .figure_reader import Figure


class Scale(NamedTuple):
    """A quotient cancels like dimensions even when the counts have no unit label."""

    counts: int = 0
    points: int = 0
    uncertain: bool = False
    factor: Fraction = Fraction(1)
    weight: Fraction = Fraction(1)

    def product(self, other: Scale, sign: int) -> Scale:
        """Combine dimensions and literal multipliers independently of grouping."""
        if sign < 0 and not other.factor:
            raise Unsupported('Cannot infer units from a zero divisor')
        counts = self.counts + sign * other.counts
        return Scale(counts, self.points + sign * other.points,
                     counts != 0 and (self.uncertain or other.uncertain),
                     self.factor * other.factor**sign, self.weight * other.weight**sign)

    def combine(self, other: Scale) -> Scale:
        """Retain a common scale and the total weight of a possible average."""
        if self.counts != other.counts or self.points != other.points:
            if self.uncertain or other.uncertain:
                raise Unsupported('Uncertain units in a sum')
            raise ValueError('Incompatible units in a sum')
        factor = self.factor if self.factor == other.factor else Fraction(1)
        return Scale(self.counts, self.points, self.uncertain or other.uncertain,
                     factor, self.weight + other.weight)


COUNT = Scale(counts=1)
UNLABELLED = Scale(counts=1, uncertain=True)
RATIO = Scale()
PERCENTAGE = Scale(points=1)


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
        factor = Fraction(str(abs(evaluate(ast.unparse(term), {}))))
        return Scale(factor=factor, weight=factor)
    if not isinstance(term, ast.BinOp):
        raise Unsupported('Function has no known percentage scale')
    a = _dimension(term.left, inputs)
    b = _dimension(term.right, inputs)
    if isinstance(term.op, (ast.Mult, ast.Div)):
        return a.product(b, 1 if isinstance(term.op, ast.Mult) else -1)
    if isinstance(term.op, (ast.Add, ast.Sub)):
        if not a.factor:
            return b
        if not b.factor:
            return a
        if _constant(term.left):
            return b
        if _constant(term.right):
            return a
        return a.combine(b)
    raise Unsupported('The units do not establish a scale')


def percentage_scale(expression: str, inputs: dict[str, Scale]) -> bool | None:
    """Return None for a reproduced result whose scale needs the auditor's judgment."""
    try:
        result = _dimension(ast.parse(expression, mode='eval').body, inputs)
    except Unsupported:
        return None
    except ValueError:
        return False
    if result.uncertain:
        return None
    if result.points == 1:
        if result.weight == 1 or result.factor == 1:
            return True
        if result.factor not in (100, Fraction(1, 100)):
            return None
    return result.factor == Fraction(100)**(1 - result.points)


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
