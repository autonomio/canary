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
    uncertain: bool = False
    factor: Fraction = Fraction(1)

    def product(self, other: Scale, sign: int) -> Scale:
        """Combine dimensions and literal multipliers independently of grouping."""
        if sign < 0 and not other.factor:
            raise Unsupported('Cannot infer units from a zero divisor')
        counts = self.counts + sign * other.counts
        return Scale(counts, counts != 0 and (self.uncertain or other.uncertain),
                     self.factor * other.factor**sign)

    def combine(self, other: Scale) -> Scale:
        """Only equal scales establish the scale of a sum or difference."""
        if self.counts != other.counts or self.factor != other.factor:
            raise Unsupported('Terms may have different units or weights')
        return Scale(self.counts, self.uncertain or other.uncertain, self.factor)


COUNT = Scale(counts=1)
UNLABELLED = Scale(counts=1, uncertain=True)
RATIO = Scale()
PERCENTAGE = Scale(factor=Fraction(100))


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
        return Scale(factor=factor)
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


def _literal_total(term: ast.expr) -> int | None:
    """Find a single whole divisor of the count, ignoring constants inside weights or sums."""
    total = None
    while isinstance(term, ast.BinOp):
        if isinstance(term.op, ast.Mult):
            if _constant(term.left):
                term = term.right
            elif _constant(term.right):
                term = term.left
            else:
                return None
        elif isinstance(term.op, ast.Div) and isinstance(term.right, ast.Constant) and total is None:
            value = term.right.value
            if not isinstance(value, (int, float)) or value <= 1 or value % 1:
                return None
            total = int(value)
            term = term.left
        else:
            return None
    return total if isinstance(term, ast.Name) else None


def percentage_scale(expression: str, inputs: dict[str, Scale]) -> bool | None:
    """Return None for a reproduced result whose scale needs the auditor's judgment."""
    try:
        tree = ast.parse(expression, mode='eval').body
        result = _dimension(tree, inputs)
    except (Unsupported, RecursionError):
        return None
    if result.counts == 1 and (total := _literal_total(tree)):
        result = Scale(factor=result.factor * total)
    if result.uncertain or result.factor not in (1, 100):
        return None
    return result.factor == 100


UNIT = re.compile(
    r'\s*[-‐‑–]?\s*(?:%|pct\b|per[ -]*cent(?:age)?(?![a-z])|'
    r'(?!(?-i:PP)(?:[-‐‑]|\s+(?!(?:lower|higher|less|more|increase|decrease|change|difference)\b)[a-z]))'
    r'p\.?p\b\.?(?!\s+(?:analysis|cohort|group|participants?|patients?|population|subjects?)\b))', re.IGNORECASE)
COUNT_WORD = r'(?:participants?|patients?|people|subjects?|events?|cases?)'
COUNT_NOUN = re.compile(r'\s+' + COUNT_WORD + r'\b', re.IGNORECASE)
COUNT_LABEL = re.compile(r'(?:n|no\.?|counts?|number|' + COUNT_WORD + r')')
PER_HUNDRED = re.compile(r'per\s+(?:100|hundred)(?:\s|$)')
PERCENT_LABEL = re.compile(r'\b(?:proportion|rate|risk|frequency|prevalence|incidence)\s*\(\s*%\s*\)$')
RATIO_LABEL = re.compile(r'\b(?:RR|HR|OR|(?i:ratio|relative\s+risk))\s*(?:=|:|of|was)?\s*$')
CHANGE = re.compile(r'\b(?:rose|fell|grew|changed|dropped|declined|increased|reduced|decreased|improved)\s+by\s*$', re.IGNORECASE)
BETWEEN = re.compile(r'\bbetween\s+$', re.IGNORECASE)
RANGE = re.compile(r'[-−–]|to', re.IGNORECASE)
RELATIVE_CHANGE = re.compile(r'\s+(?:lower|higher|less|more|fewer|greater|smaller|larger|reduction|increase|decrease)\b', re.IGNORECASE)
FINAL_JOIN = re.compile(r',?\s*(and|or)', re.IGNORECASE)
FRACTION = re.compile(r'/|(?:out\s+)?of', re.IGNORECASE)


def recorded_scale(value: object, unit: object) -> Scale | None:
    """An explicit unit takes priority over the wording of the cited passage."""
    if isinstance(value, str) and value.strip().endswith('%'):
        return PERCENTAGE
    label = unit.strip().casefold() if isinstance(unit, str) else ''
    if UNIT.match(label) or PER_HUNDRED.match(label) or PERCENT_LABEL.search(label):
        return PERCENTAGE
    if label in {'ratio', 'relative risk', 'rr', 'hr', 'or', 'proportion', 'fraction', 'unitless'} or label.endswith(' ratio'):
        return RATIO
    return COUNT if COUNT_LABEL.fullmatch(label) else None


def _shared_start(text: str, row: list[Figure], last: int, unit_end: int) -> int:
    """Return the first member of a range or coordinated list with one trailing unit."""
    if last == 0:
        return last
    prior = row[last - 1]
    gap = text[prior.end:row[last].start]
    separator = gap.strip().casefold()
    if RANGE.fullmatch(separator):
        if separator == 'to':
            return last if CHANGE.search(text, 0, prior.start) else last - 1
        if RATIO_LABEL.search(text, 0, prior.start):
            return last
        detached = gap != gap.strip()
        return last if detached and RELATIVE_CHANGE.match(text, unit_end) else last - 1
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
        if unit := UNIT.match(text, number.end):
            first = _shared_start(text, row, i, unit.end())
            units[first:i + 1] = [PERCENTAGE] * (i + 1 - first)
        elif i and FRACTION.fullmatch(text[row[i - 1].end:number.start].strip()):
            units[i - 1] = units[i] = COUNT
        elif COUNT_NOUN.match(text, number.end):
            units[i] = COUNT
        elif RATIO_LABEL.search(text, 0, number.start):
            units[i] = RATIO
    return list(zip(row, units))
