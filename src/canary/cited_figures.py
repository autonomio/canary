"""The figures a claim states that nothing it cites states: the audit's check of a supported claim's numbers (#498).

Each number the claim's statement writes is looked for, by value, in the passages its evidence and study results
cite, in the values its study results record with a passage of their own that states them, and in the calculated values
each of whose recorded inputs one of that input's own passages states. A derived comparison also draws on the study
results of each synthesis listing it and the figures of each analysis Canary reproduced there; another claim draws only
on the study results it links.

The statement and its passages use the same numeric spans. The check compares magnitudes and keeps the
original wording for corrections. A decimal or power of ten contributes one value. A bracket immediately
after an interval or range label can hold two bounds. Citation markers are ignored. Decimal marks are
interpreted locally so a statistic cannot change how another measurement is read.

The check skips names recognised by measurement.name_number, citation years within one year of a cited
reference, confidence levels, scale minima of zero and counts of the run's inspected publications or reports.

Text extracted from a PDF can join a number to the sign or spread beside it, as in 40.2361.98 for 40.23 ± 1.98, so a
figure with a decimal point and three or more digits also counts as stated when a cited passage writes its digits at the
start of a number, or, for a figure written after a minus sign, after the 2 some PDF fonts write for one; a dash
straight after a digit marks a range, not a sign. A figure written straight after a statistic's bracket, whose comma
may instead part two numbers, as in F(1,370), counts as stated when each part is. These readings apply only to a figure
written without a power of ten.
Numbers in words, one to ninety-nine, are read in passages only; a figure the statement writes in words is not
checked."""
from __future__ import annotations

import re
from collections.abc import Iterator
from fractions import Fraction
from typing import Any

from .claim_envelopes import NUMBER_WORDS
from .envelope_text import POWER, decimal, float_text, power_value
from .measurement import CITATION, cited_works, name_number, numbers, surnames
from .synthesis import reproduce

Record = dict[str, Any]
SIGNS = '+-\u2212\u2013\u2010'
MINUS = ('-', '\u2212', '\u2013', '\u2010')
INTERVAL = r'(?:CI|CrI|PI|UI|confidence|credible|prediction|uncertainty|interval)s?\b'
CONFIDENCE_LEVEL = re.compile(r'\s*%\s*-?\s*' + INTERVAL, re.IGNORECASE)
LEVEL_AFTER = re.compile(r'(?<!%)(?<!%\s)\b' + INTERVAL + r'(?:\s+intervals?\b)?\s*[(\[:,]?\s*(?:of\s+)?$',
                         re.IGNORECASE)
LEVEL_END = re.compile(r'\s*%(?!\s*(?:to\b|and\b|[-\u2010-\u2014,;]))', re.IGNORECASE)
RUN_COUNT = re.compile(r'-publication\b|(?:\s+[\w-]+){0,3}\s+(?:publications|reports|articles|papers|records)\b')
INSPECTION = re.compile(r'\binspect(?:ion|ed)\b', re.IGNORECASE)
GARBLE_DIGITS = 3
REPRODUCED = ('estimate', 'lower', 'upper', 'q', 'i2', 'tau2')
MARKS = '\u00b7/\u2010-'
OTHER_DECIMAL = re.compile(rf'(?<![0-9.,])(?<![0-9][{MARKS}])([0-9]+)([{MARKS}])([0-9]+)(?![0-9]|[{MARKS}][0-9])')
SCALE_FLOOR = re.compile(r'\s*(?:[-\u2013\u2014]|to)\s*[0-9]')
TEENS = {'thirteen': 13, 'fourteen': 14, 'fifteen': 15, 'sixteen': 16, 'seventeen': 17, 'eighteen': 18, 'nineteen': 19}
TENS = {'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90}
UNITS = {word: n for word, n in NUMBER_WORDS.items() if n < 10 and word != 'single'}
SMALL = {**NUMBER_WORDS, **TEENS}
WORDS = re.compile(r'\b(?:(' + '|'.join(SMALL) + r')|(' + '|'.join(TENS) + r')(?:[\s\u2010-]+(' + '|'.join(UNITS)
                   + r'))?)\b')
CITATION_YEAR = re.compile(r'(?:\bet al\.?|\bcolleagues|[\u2019\x27]s|s[\u2019\x27])\s*\([^()]*$'
                      r'|(?:\bet al\.?|[\u2019\x27]s|s[\u2019\x27])\s+$')
AUTHOR_BRACKET = re.compile(r'\b([A-Z][\w\u2019\x27-]*)\s*\([^()]*$')
CITATION_SPAN = 80
BOUND = r'[+−-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.·]\d+)?|[.·]\d+)\s*%?'
INTERVAL_BRACKET = re.compile(
    r'\b(?:CI|CrI|PI|UI|IQR|interval|range|ranged|ranging)s?\b\s*(?:\(\d+\s*%\)\s*)?'
    r'(?:(?:was|were|of|is|from)\s+)?[:=]?\s*'
    rf'\[\s*{BOUND}\s*([,–−-])\s*{BOUND}\s*\]', re.IGNORECASE)
STATISTIC = re.compile(r'\b(?:F|t|z|p|r|significance)\s*[=<>≤≥]?\s*(?:0/\d+\s+and\s+)?$', re.IGNORECASE)
SPREAD = re.compile(r'\s*\(\d+[.·]\d+\)')


def _rows(value: Any) -> list[Record]:
    """The dictionaries of a list, or none when the value is not a list."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _strings(value: Any) -> list[str]:
    """The strings of a list, or none when the value is not a list."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _value(written: str) -> Fraction | None:
    """A number as written, without its sign or leading zeros, by value; None when it is not a plain decimal."""
    unsigned = written.lstrip(SIGNS)
    found = decimal(unsigned.lstrip('0') if re.match(r'0[0-9]', unsigned) else unsigned)
    return Fraction(found) if found is not None else None


def _decimal_mark(match: re.Match[str]) -> bool:
    """A middle dot can also multiply a power of ten. Slashes and hyphens need local evidence of PDF notation."""
    first, mark, second = match.groups()
    if mark == '·':
        return not POWER.match(match.string, match.start())
    if mark == '/':
        return (first == '0' and second.startswith('0') and len(second) > 1
                or STATISTIC.search(match.string, 0, match.start()) is not None)
    return (len(first) == len(second) == 1
            and (second < first or SPREAD.match(match.string, match.end()) is not None))


def _numeric_text(text: str) -> str:
    """Resolve notation before tokenising. Each substitution keeps the original statement offsets."""
    chars = list(text)
    for match in INTERVAL_BRACKET.finditer(text):
        chars[match.start(1)] = ' '
    for match in CITATION.finditer(''.join(chars)):
        chars[match.start():match.end()] = ' ' * len(match.group())
    for match in OTHER_DECIMAL.finditer(''.join(chars)):
        if _decimal_mark(match):
            chars[match.start(2)] = '.'
    return ''.join(chars)


def _figures(normalized: str) -> Iterator[tuple[int, int, Fraction, bool]]:
    """Read each numeric span once. A power owns its mantissa and exponent."""
    powers = {m.start(2): m for m in POWER.finditer(normalized)}
    for item in numbers(normalized):
        start, end = item['start'], item['end']
        power = powers.get(start)
        if power:
            value = power_value(power.group())
            if value is not None:
                yield start, power.end(), abs(value), False
        elif (value := _value(item['text'])) is not None:
            yield start, end, value, True


def values(text: Any) -> set[Fraction]:
    """Each numeric or spelled-out figure in a passage contributes its whole value only."""
    if not isinstance(text, str):
        return set()
    return _values(_numeric_text(text))


def _values(normalized: str) -> set[Fraction]:
    found = {value for _, _, value, _ in _figures(normalized)}
    for match in WORDS.finditer(normalized.lower()):
        small, tens, unit = match.groups()
        found.add(Fraction(SMALL[small] if small else TENS[tens] + UNITS.get(unit, 0)))
    return found


def _cited_passage_ids(claim: Record, evidence: dict[str, Record], results: list[Record]) -> set[str]:
    """The passages the claim's evidence cites and every passage its study results cite, calculation inputs included."""
    cited = {p for i in _strings(claim.get('evidence_ids')) for p in _strings(evidence.get(i, {}).get('passage_ids'))}
    for result in results:
        stack: list[Any] = [result]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                cited.update(_strings(item.get('passage_ids')))
                stack.extend(value for key, value in item.items() if key != 'verbatims')
            elif isinstance(item, list):
                stack.extend(item)
    return cited


def _number(value: Any) -> Fraction | None:
    """A value that is wholly one number, as a JSON number or as text, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        text = str(value) if isinstance(value, int) else float_text(value)
        return _value(text) if text is not None else None
    if not isinstance(value, str):
        return None
    written = value.strip()
    powered = power_value(written)
    return abs(powered) if powered is not None else _value(written)


def _stated(value: Any, passage_ids: Any, texts: dict[str, Record]) -> bool:
    """Whether one of the passages states the value, read as `values` reads them: a recorded value written with text
    beside its number, as in 21.3 min, needs every number it writes stated by that passage."""
    if isinstance(value, Fraction):
        wanted = {value}
    elif (number := _number(value)) is not None:
        wanted = {number}
    else:
        wanted = values(value)
    return bool(wanted) and any(wanted <= values(texts.get(p, {}).get('text')) for p in _strings(passage_ids))


def _result_values(value: Any, texts: dict[str, Record], found: set[Fraction]) -> None:
    """The values a study result records with support: a reported value one of its own passages states, and a
    calculated value each of whose inputs one of its own passages states. Text around them vouches for nothing."""
    if isinstance(value, list):
        for item in value:
            _result_values(item, texts, found)
        return
    if not isinstance(value, dict):
        return
    number = _number(value.get('text'))
    if value.get('origin') == 'reported' and number is not None:
        if _stated(number, value.get('passage_ids'), texts):
            found.add(number)
    elif value.get('origin') == 'calculated' and number is not None:
        calculation = value.get('calculation') if isinstance(value.get('calculation'), dict) else {}
        inputs = _rows(calculation.get('inputs'))
        if inputs and all(_stated(i.get('value'), i.get('passage_ids'), texts) for i in inputs):
            found.add(number)
    for key, item in value.items():
        if key != 'verbatims':
            _result_values(item, texts, found)


def _reproduced_values(synthesis: Record, results: list[Record], found: set[Fraction]) -> None:
    """The figures of each analysis of a statistical synthesis that Canary reproduced by pooling its inputs again: its
    estimate, interval bounds and heterogeneity statistics. An analysis Canary did not reproduce, and an estimate a
    synthesis imports from a review, vouch for nothing; a cited passage has to state those."""
    statistics = synthesis.get('statistics')
    if not isinstance(statistics, dict):
        return
    analyses = _rows(statistics.get('analyses'))
    for analysis, check in zip(analyses, reproduce(synthesis, results)):
        if check.get('status') == 'reproduced':
            found.update(n for name in REPRODUCED if (n := _number(analysis.get(name))) is not None)


def _cited_years(payload: Record, claim: Record, evidence: dict[str, Record], results: list[Record]) -> set[int]:
    """The publication years of the references the claim's evidence and study results cite."""
    ids = {r for i in _strings(claim.get('evidence_ids')) for r in _strings(evidence.get(i, {}).get('reference_ids'))}
    ids.update(r for row in results for r in _strings(row.get('reference_ids')))
    years: set[int] = set()
    for reference in _rows(payload.get('references')):
        if reference.get('id') in ids:
            paper = reference.get('paper') if isinstance(reference.get('paper'), dict) else reference
            if isinstance(paper.get('year'), int) and not isinstance(paper.get('year'), bool):
                years.add(paper['year'])
    return years


def _citation(before: str, authors: set[str]) -> bool:
    """Whether text ending just before a year cites it: after et al., a possessive, or inside a bracket that et al., a
    possessive or the surname of a first author of one of the run's references opens, as in Hanlon (2022: 899 adults)
    or (2018; online 2017)."""
    if CITATION_YEAR.search(before):
        return True
    opened = AUTHOR_BRACKET.search(before)
    return opened is not None and bool(surnames(opened.group(1)) & authors)


def _names(statement: str, start: int, end: int, years: set[int], authors: set[str]) -> bool:
    """Whether a number names something rather than stating a figure: a year within 1 of a cited reference's year
    written as a citation (see `_citation`), the confidence level of an interval, the zero a scale starts from, as in
    0–100 mm, or a count of the publications the run inspected."""
    written, after = statement[start:end], statement[end:]
    if (re.fullmatch(r'(19|20)[0-9]{2}', written) and any(abs(int(written) - year) <= 1 for year in years)
            and _citation(statement[max(0, start - CITATION_SPAN):start], authors)):
        return True
    level = CONFIDENCE_LEVEL.match(after) or (LEVEL_END.match(after) and LEVEL_AFTER.search(statement[:start]))
    if level or (written == '0' and SCALE_FLOOR.match(after)):
        return True
    clause = statement[max(0, start - 60):end + 60]
    return bool(RUN_COUNT.match(after)) and bool(INSPECTION.search(clause))


def _garbled(written: str, text: str, *, negative: bool) -> bool:
    """Whether a figure with a decimal point and three or more digits starts a number the text writes, digit for digit,
    as PDF text writes 40.2361.98 for 40.23 ± 1.98; a negative figure may follow the 2 some PDF fonts write for a minus
    sign, as in 20.75 for −0.75. The caller passes the text without its numbers written with a power of ten."""
    digits = written.replace(',', '')
    minus = '2?' if negative else ''
    return ('.' in digits and sum(c.isdigit() for c in digits) >= GARBLE_DIGITS
            and re.search(r'(?<![0-9.,])' + minus + re.escape(digits), text) is not None)


def unreadable_passages(payload: Record, claim: Record, passages: dict[str, Record]) -> list[str]:
    """The passages the claim cites whose text is not at hand, so its figures cannot be judged."""
    evidence = {e.get('id'): e for e in _rows(payload.get('evidence'))}
    _, cited, texts = _sources(payload, claim, evidence, passages)
    return sorted(p for p in cited if not isinstance(texts.get(p, {}).get('text'), str))


def _pooling(payload: Record, claim: Record) -> list[Record]:
    """The syntheses whose study results the claim draws on: each synthesis listing it, when it is a derived
    comparison, which compares or pools those results whether the synthesis combined them or kept them separate. A
    claim of another kind draws only on the study results it links; another study's result in a synthesis that lists
    it lends it nothing."""
    if claim.get('kind') != 'derived_comparison':
        return []
    return [s for s in _rows(payload.get('syntheses')) if claim.get('id') in _strings(s.get('claim_ids'))]


def _sources(payload: Record, claim: Record, evidence: dict[str, Record],
             passages: dict[str, Record]) -> tuple[list[Record], set[str], dict[str, Record]]:
    """The claim's study results, those a synthesis pools for it included (see `_pooling`), the passages they and its
    evidence cite, and every passage text at hand: the passages given and the verbatims recorded with the records."""
    result_ids = set(_strings(claim.get('study_result_ids')))
    for synthesis in _pooling(payload, claim):
        result_ids.update(_strings(synthesis.get('study_result_ids')))
    results = [r for r in _rows(payload.get('study_results')) if r.get('id') in result_ids]
    texts = dict(passages)
    for row in [*evidence.values(), *results]:
        stack: list[Any] = [row]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                for verbatim in _rows(item.get('verbatims')):
                    if isinstance(verbatim.get('id'), str) and isinstance(verbatim.get('text'), str):
                        texts.setdefault(verbatim['id'], verbatim)
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return results, _cited_passage_ids(claim, evidence, results), texts


def uncited_figures(payload: Record, claim: Record, passages: dict[str, Record]) -> list[str] | None:
    """The numbers the claim's statement writes, as written and once each, that no passage the claim cites states, no
    value its study results record with support gives and no analysis Canary reproduced in a synthesis listing the
    claim gives; None when a cited passage's text is not at hand (see `unreadable_passages`), so the claim cannot be
    judged."""
    evidence = {e.get('id'): e for e in _rows(payload.get('evidence'))}
    results, cited, texts = _sources(payload, claim, evidence, passages)
    syntheses = _pooling(payload, claim)
    all_results = _rows(payload.get('study_results'))
    if any(not isinstance(texts.get(p, {}).get('text'), str) for p in cited):
        return None
    passages_read = [_numeric_text(texts[p]['text']) for p in cited]
    stated = {v for passage in passages_read for v in _values(passage)}
    for row in results:
        _result_values(row, texts, stated)
    for row in syntheses:
        _reproduced_values(row, all_results, stated)
    statement = claim.get('text') if isinstance(claim.get('text'), str) else ''
    papers = [r['paper'] if isinstance(r.get('paper'), dict) else {'authors': r.get('authors'), 'year': r.get('year')}
              for r in _rows(payload.get('references'))]
    works = cited_works({'answer': {'references': [{'paper': paper} for paper in papers]}})
    years = _cited_years(payload, claim, evidence, results)
    authors = {name for name, _ in works}
    joined = ' '.join(POWER.sub(' ', passage) for passage in passages_read)
    missing: list[str] = []
    for start, end, value, plain in _figures(_numeric_text(statement)):
        text = statement[start:end]
        if name_number(statement, start, end, works) is not None or _names(statement, start, end, years, authors):
            continue
        before = statement[max(0, start - 2):start]
        bracketed = len(before) == 2 and before[1] in '([' and before[0].isalnum()
        negative = bool(before) and before[-1] in MINUS and not (len(before) == 2 and before[0].isdigit())
        if value in stated or (plain and _garbled(text, joined, negative=negative)) \
                or (plain and bracketed and ',' in text and all(_value(part) in stated for part in text.split(','))):
            continue
        written = text + ('%' if statement[end:end + 1] == '%' else '')
        if written not in missing:
            missing.append(written)
    return missing
