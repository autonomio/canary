"""Check a supported claim against its cited passages, calculations and reproduced analyses."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from fractions import Fraction
from typing import Any, NamedTuple

from .conversions import Unsupported, evaluate
from .envelope_text import float_text
from .figure_equivalence import Timings, equivalent
from .figure_reader import Figure, calculation_number, figures, grouped_counts, negative_values, values
from .measurement import cited_works, name_number, surnames
from .study_table import calculation_check
from .synthesis import reproduce

Record = dict[str, Any]
REPRODUCED = ('estimate', 'lower', 'upper', 'q', 'i2', 'tau2')
INTERVAL = r'(?:CI|CrI|PI|UI|confidence|credible|prediction|uncertainty|interval)s?\b'
LEVEL_UNIT = r'(?:%|per[ -]*cent\b)'
CONFIDENCE_LEVEL = re.compile(
    rf'\s*{LEVEL_UNIT}\s*[-–]?\s*(?:(?:one|two)[ -]sided\s+)?{INTERVAL}', re.IGNORECASE)
LEVEL_AFTER = re.compile(r'(?<!%)(?<!%\s)\b' + INTERVAL + r'(?:\s+intervals?\b)?\s*[(\[:,]?\s*(?:of\s+)?$',
                         re.IGNORECASE)
LEVEL_END = re.compile(rf'\s*{LEVEL_UNIT}(?!\s*(?:to\b|and\b|[-\u2010-\u2014,;]))', re.IGNORECASE)
RUN_COUNT = re.compile(r'-publication\b|(?:\s+[\w-]+){0,3}\s+(?:publications|reports|articles|papers|records)\b')
INSPECTION = re.compile(r'\binspect(?:ion|ed)\b', re.IGNORECASE)
SCALE_FLOOR = re.compile(r'\s*(?:[-\u2013\u2014]|to)\s*[0-9]')
CITATION_YEAR = re.compile(r'(?:\bet al\.?|\bcolleagues|[\u2019\x27]s|s[\u2019\x27])\s*\([^()]*$'
                      r'|(?:\bet al\.?|[\u2019\x27]s|s[\u2019\x27])\s+$')
AUTHOR_BRACKET = re.compile(r'\b([A-Z][\w\u2019\x27-]*)\s*\([^()]*$')
CITATION_SPAN = 80
PERCENT = re.compile(r'\s*(?:[-‐‑–]\s*)?(?:%|per[ -]*cent(?:age(?:[ _-]+points?)?)?\b|pct\b\.?|'
                     r'p\.?p\b\.?(?!\s+(?:participants?|patients?|subjects?|population|cohort|group|analysis)\b))', re.IGNORECASE)
PERCENT_UNIT = re.compile(rf'(?:{PERCENT.pattern}(?:[ -]+(?:of\s+.+|per\s+.+|change|reduction|points?|\(n\s*/\s*n\)))?|'
                          r'proportion\s*\(\s*%\s*\))', re.IGNORECASE)
BETWEEN = re.compile(r'\bbetween\s+$', re.IGNORECASE)
RANGE_JOIN = re.compile(r'[-–—−]|to', re.IGNORECASE)
LIST_END = re.compile(r',?\s*(?:and|or)', re.IGNORECASE)
CHANGE_BY = re.compile(r'\b(?:rose|fell|grew|dropped|changed|increased|decreased|declined|reduced|improved)\s+by\s*$', re.IGNORECASE)
PERCENT_SCALE = 100


def _percentage_starts(text: str, numbers: list[Figure]) -> set[int]:
    """Share a trailing unit only across a range or a comma list with a final conjunction."""
    starts = set()
    for index, number in enumerate(numbers):
        if not PERCENT.match(text, number.end):
            continue
        starts.add(number.start)
        if not index:
            continue
        previous = numbers[index - 1]
        join = text[previous.end:number.start].strip()
        if RANGE_JOIN.fullmatch(join):
            if join.lower() != 'to' or not CHANGE_BY.search(text, 0, previous.start):
                starts.add(previous.start)
        elif join.lower() == 'and' and BETWEEN.search(text, 0, previous.start):
            starts.add(previous.start)
        elif LIST_END.fullmatch(join):
            first = index - 1
            while first and text[numbers[first - 1].end:numbers[first].start].strip() == ',':
                first -= 1
            if first < index - 1:
                starts.update(item.start for item in numbers[first:index])
    return starts


def _rows(items: object) -> list[Record]:
    """Keep only records in a list."""
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _ids(items: object) -> set[str]:
    """Collect string identifiers from a link list."""
    return {item for item in items if isinstance(item, str)} if isinstance(items, list) else set()


def _fields(item: object) -> Iterator[Record]:
    """Visit nested fields without treating saved verbatims as new citations."""
    if isinstance(item, dict):
        yield item
        for key, value in item.items():
            if key != 'verbatims':
                yield from _fields(value)
    elif isinstance(item, list):
        for value in item:
            yield from _fields(value)


def _scalar(value: object) -> Fraction | None:
    """Return a magnitude only if the entire field is a single number."""
    if isinstance(value, float):
        value = float_text(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return abs(Fraction(value))
    if isinstance(value, str):
        text = value.strip().lstrip('+-−–')
        for number in figures(text):
            if number.start == 0 and number.end == len(text):
                return number.value
    return None


def _matches(statement: str, figure: Figure, available: set[Fraction]) -> bool:
    """Only a negative statement can use a repaired negative interval."""
    start, end, value = figure
    if value in available:
        return True
    written = statement[start:end]
    before = statement[max(0, start - 2):start]
    return (before.endswith(('-', '−', '–', '‐')) and not before[:-1].isdigit()
            and re.fullmatch(r'[0-9]+\.[0-9]+', written) is not None
            and -value in available)


def _percent(value: object) -> bool:
    """Identify a percentage annotation before normalising a calculation field."""
    return isinstance(value, str) and value.rstrip().endswith('%')


def _percentage_formula(formula: str, percentages: set[str], unspecified: set[str]) -> bool | None:
    """Return unknown when input units or a nonlinear operation leave the scale undecided."""
    factors = {PERCENT_SCALE: 1, 1 / PERCENT_SCALE: -1}

    def scale(node: ast.expr, point_inputs: set[str]) -> int | None:
        """Follow net conversion factors and require compatible terms in sums."""
        if isinstance(node, ast.Name):
            return int(node.id in point_inputs)
        if isinstance(node, ast.Constant):
            return factors.get(node.value, 0) if isinstance(node.value, (int, float)) else None
        if isinstance(node, ast.UnaryOp):
            return scale(node.operand, point_inputs)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'abs':
            return scale(node.args[0], point_inputs)
        if not isinstance(node, ast.BinOp):
            raise Unsupported('Unknown scale for a function of an input')
        if not any(isinstance(n, ast.Name) for n in ast.walk(node)):
            return factors.get(evaluate(ast.unparse(node), {}), 0)
        left, right = scale(node.left, point_inputs), scale(node.right, point_inputs)
        if left is None or right is None:
            return None
        if isinstance(node.op, (ast.Add, ast.Sub)):
            return left if left == right else None
        if isinstance(node.op, ast.Mult):
            return left + right
        if isinstance(node.op, ast.Div):
            return left - right
        raise Unsupported('Unknown scale for a power of an input')

    expression = ast.parse(formula, mode='eval').body
    try:
        plain = scale(expression, percentages) == 1
        if unspecified:
            possible = percentages | unspecified
            functions = {node.func for node in ast.walk(expression) if isinstance(node, ast.Call)}
            inputs = {node.id for node in ast.walk(expression) if isinstance(node, ast.Name) and node not in functions}
            if inputs <= possible and plain != (scale(expression, possible) == 1):
                return None
        return plain
    except Unsupported:
        return None


class Finding(NamedTuple):
    """Uncited figures or the unavailable passages that prevented checking them."""

    missing: list[str]
    unreadable: list[str]
    equivalences: list[Record]


class FigureAudit:
    """Index a single audit snapshot. Cache readings by passage, never by claim or across rounds."""

    def __init__(self, payload: Record, passages: dict[str, Record]) -> None:
        """Index source text and reference metadata for this snapshot."""
        self.evidence = {r['id']: r for r in _rows(payload.get('evidence')) if isinstance(r.get('id'), str)}
        self.results = {r['id']: r for r in _rows(payload.get('study_results')) if isinstance(r.get('id'), str)}
        self.syntheses = _rows(payload.get('syntheses'))
        papers = {r['id']: r['paper'] if isinstance(r.get('paper'), dict) else r
                  for r in _rows(payload.get('references')) if isinstance(r.get('id'), str)}
        self.years = {i: p['year'] for i, p in papers.items() if type(p.get('year')) is int}
        self.works = cited_works({'answer': {'references': [{'paper': p} for p in papers.values()]}})
        self.authors = {name for name, _ in self.works}
        self.texts = {i: p['text'] for i, p in passages.items() if isinstance(p, dict)
                      and isinstance(p.get('text'), str) and p['text'].strip()}
        for field in _fields([*self.evidence.values(), *self.results.values()]):
            for row in _rows(field.get('verbatims')):
                if isinstance(row.get('id'), str) and isinstance(row.get('text'), str) and row['text'].strip():
                    self.texts.setdefault(row['id'], row['text'])
        self.timings: dict[str, Timings] = {}
        self.readings: dict[str, set[Fraction]] = {}
        self.percentages: dict[str, set[Fraction]] = {}
        self.possible_counts: dict[str, set[Fraction]] = {}

    def _read(self, identifier: str) -> set[Fraction]:
        """Read a cited passage once for this audit."""
        if identifier not in self.readings:
            text = self.texts[identifier]
            self.readings[identifier] = values(text) | negative_values(text)
            self.possible_counts[identifier] = grouped_counts(text)
        return self.readings[identifier]

    def _percentage_input(self, value: Fraction, citations: set[str]) -> bool:
        """Infer a missing unit only when every cited occurrence agrees on percentage scale."""
        for identifier in citations:
            if value not in self._read(identifier):
                continue
            if identifier not in self.percentages:
                text = self.texts[identifier]
                numbers = [n for n in figures(text) if not self._named(text, n, set())]
                starts = _percentage_starts(text, numbers)
                points = {n.value for n in numbers if n.start in starts}
                self.percentages[identifier] = points.difference(n.value for n in numbers if n.start not in starts)
            if value not in self.percentages[identifier]:
                return False
        return True

    def _calculated(self, field: Record) -> tuple[Fraction, bool] | None:
        """Reproduce on a normalised copy, keeping each input tied to its own citations."""
        calculation = field.get('calculation')
        if not isinstance(calculation, dict):
            return None
        inputs = calculation.get('inputs')
        if not isinstance(inputs, list) or not inputs:
            return None
        checked = []
        percentages = set()
        unspecified: set[str] = set()
        for item in inputs:
            if not isinstance(item, dict) or not isinstance(item.get('name'), str):
                return None
            number = calculation_number(item.get('value'))
            value = _scalar(number)
            citations = _ids(item.get('passage_ids'))
            if value is None or not any(value in self._read(i) for i in citations):
                return None
            unit = item.get('unit')
            if _percent(item.get('value')) or (isinstance(unit, str) and PERCENT_UNIT.fullmatch(unit.strip())):
                percentages.add(item['name'])
            elif not isinstance(unit, str) or unit.strip().lower() in ('', 'unknown', 'unclear', 'not_reported'):
                units = percentages if self._percentage_input(value, citations) else unspecified
                units.add(item['name'])
            checked.append(dict(item, value=number))
        text = calculation_number(field.get('text'))
        result = _scalar(text)
        formula = calculation.get('formula')
        if result is None or not isinstance(formula, str):
            return None
        formula = formula.replace('×', '*').replace('÷', '/').replace('−', '-')
        normal = dict(calculation, inputs=checked, formula=formula)
        try:
            check = calculation_check(dict(field, text=text, calculation=normal))
        except OverflowError:
            return None
        if check['status'] != 'reproduced':
            return None
        points = _percentage_formula(formula, percentages, unspecified)
        if _percent(field.get('text')) and points is False:
            return None
        return result, points is not False

    def _pooled(self, syntheses: list[Record]) -> Iterator[Fraction | None]:
        """Yield only reproduced analyses."""
        for synthesis in syntheses:
            stats = synthesis.get('statistics')
            if isinstance(stats, dict):
                for row, check in zip(_rows(stats.get('analyses')), reproduce(synthesis, self.results)):
                    if check.get('status') == 'reproduced':
                        yield from (_scalar(row.get(key)) for key in REPRODUCED)

    def _named(self, statement: str, figure: Figure, years: set[int]) -> bool:
        """Identify labels and descriptive counts exempt from the figure check."""
        start, end, _ = figure
        if name_number(statement, start, end, self.works) is not None:
            return True
        written, after = statement[start:end], statement[end:]
        before = statement[max(0, start - CITATION_SPAN):start]
        if re.fullmatch(r'(19|20)[0-9]{2}', written) and any(abs(int(written) - y) <= 1 for y in years):
            author = AUTHOR_BRACKET.search(before)
            if CITATION_YEAR.search(before) or (author and surnames(author[1]) & self.authors):
                return True
        if CONFIDENCE_LEVEL.match(after) or (LEVEL_END.match(after) and LEVEL_AFTER.search(before)):
            return True
        if written == '0' and SCALE_FLOOR.match(after):
            return True
        return bool(RUN_COUNT.match(after) and INSPECTION.search(statement[max(0, start - 60):end + 60]))

    def check(self, claim: Record) -> Finding:
        """Check only evidence, results and analyses eligible for this claim."""
        syntheses = [s for s in self.syntheses if claim.get('kind') == 'derived_comparison'
                     and claim.get('id') in _ids(s.get('claim_ids'))]
        ids = _ids(claim.get('study_result_ids'))
        for synthesis in syntheses:
            ids.update(_ids(synthesis.get('study_result_ids')))
        results = [self.results[i] for i in ids if i in self.results]
        evidence = [self.evidence[i] for i in _ids(claim.get('evidence_ids')) if i in self.evidence]
        fields = list(_fields(results))
        cited = {i for field in [*evidence, *fields] for i in _ids(field.get('passage_ids'))}
        if unavailable := cited - self.texts.keys():
            return Finding([], sorted(unavailable), [])

        years = {self.years[i] for r in [*evidence, *results] for i in _ids(r.get('reference_ids')) if i in self.years}
        available = {n for i in cited for n in self._read(i)}
        available.update(n for i in cited for n in self.possible_counts[i])
        available.update(n for n in self._pooled(syntheses) if n is not None)
        percentages = available.copy()
        for field in fields:
            if field.get('origin') == 'calculated' and (calculated := self._calculated(field)):
                number, points = calculated
                available.add(number)
                if points:
                    percentages.add(number)
        text = claim.get('text')
        if not isinstance(text, str):
            text = ''
        missing = []
        proofs = []
        sources = {i: self.texts[i] for i in sorted(cited) if i}
        numbers = [number for number in figures(text) if not self._named(text, number, years)]
        percent_starts = _percentage_starts(text, numbers)
        for figure in numbers:
            candidates = percentages if figure.start in percent_starts else available
            if not _matches(text, figure, candidates):
                end = figure.end + int(text.startswith('%', figure.end))
                written = text[figure.start:end]
                if proof := equivalent(text, figure, sources, results, self.timings):
                    proofs.append(dict(figure=written, start=figure.start, **proof))
                else:
                    missing.append(written)
        return Finding(list(dict.fromkeys(missing)), [], proofs)
