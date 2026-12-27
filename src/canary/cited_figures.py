"""The figures a claim states that nothing it cites states: the audit's check of a supported claim's numbers (#498).

Each number the claim's statement writes is looked for, by value, in the passages its evidence and study results
cite, in the values its study results record with a passage of their own that states them, in the calculated values
each of whose recorded inputs one of that input's own passages states, and in the figures of each analysis Canary
reproduced in a statistical synthesis listing the claim.

Numbers are read as the measurement reads them, in passages as in the statement: a sign, a leading point, leading or
trailing zeros, thousands separators, a power of ten and a number written as a word give the same value, and a passage's
citation markers and the parts of a number written with a power of ten state nothing. A middle dot is a decimal point,
and so is a slash or a hyphen in a passage that writes one where no range, fraction or date can. A citation marker, a
number `measurement.name_number` says names something, a year within 1 of the year of a reference the claim cites
written as a citation, the confidence level of an interval, as in 95% CI or CI (95%), though not a bound after its name, the zero a scale starts from, as
in 0–100 mm, and a count of the publications the run inspected are not figures of the claim.

Text extracted from a PDF can join a number to the sign or spread beside it, as in 40.2361.98 for 40.23 ± 1.98, so a
figure with a decimal point and three or more digits also counts as stated when a cited passage writes its digits at the
start of a number, or, for a figure written after a minus sign, after the 2 some PDF fonts write for one; a dash
straight after a digit marks a range, not a sign. A figure written straight after a statistic's bracket, whose comma
may instead part two numbers, as in F(1,370), counts as stated when each part is. These readings apply only to a figure
written without a power of ten.
Numbers in words are read in passages only; a figure the statement writes in words is not checked."""
from __future__ import annotations

import re
from fractions import Fraction
from typing import Any

from .claim_envelopes import NUMBER_WORDS
from .envelope_text import POWER, decimal, float_text, power_value
from .measurement import cited_works, name_number, numbers, surnames
from .synthesis import reproduce

Record = dict[str, Any]
SIGNS = '+-\u2212\u2013\u2010'
MINUS = ('-', '\u2212', '\u2013', '\u2010')
INTERVAL = r'(?:CI|CrI|PI|UI|confidence|credible|prediction|uncertainty|interval)s?\b'
CONFIDENCE_LEVEL = re.compile(r'\s*%\s*-?\s*' + INTERVAL, re.IGNORECASE)
LEVEL_AFTER = re.compile(r'(?<!%)(?<!%\s)\b' + INTERVAL + r'(?:\s+intervals?\b)?\s*[(\[:,]?\s*(?:of\s+)?$',
                         re.IGNORECASE)
LEVEL_END = re.compile(r'\s*%(?!\s*(?:to\b|and\b|[-\u2010-\u2014,;]))', re.IGNORECASE)
RUN_COUNT = re.compile(r'-publication\b|(?:\s+[\w-]+){0,3}\s+publications\b')
INSPECTION = re.compile(r'\binspect(?:ion|ed)\b', re.IGNORECASE)
GARBLE_DIGITS = 3
REPRODUCED = ('estimate', 'lower', 'upper', 'q', 'i2', 'tau2')
MARKS = '\u00b7/\u2010-'
OTHER_DECIMAL = re.compile(rf'(?<![0-9.,{MARKS}])([0-9]+)([{MARKS}])([0-9]+)(?![0-9]|[{MARKS}][0-9])')
SCALE_FLOOR = re.compile(r'\s*(?:[-\u2013\u2014]|to)\s*[0-9]')
WORDS = re.compile(r'\b(' + '|'.join(NUMBER_WORDS) + r')\b', re.IGNORECASE)
CITATION = re.compile(r'(?:\bet al\.?|\bcolleagues|[\u2019\x27]s)\s*\([^()]*$|(?:\bet al\.?|[\u2019\x27]s)\s+$')
AUTHOR_BRACKET = re.compile(r'\b([A-Z][\w\u2019\x27-]*)\s*\([^()]*$')
CITATION_SPAN = 80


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


def _decimal_marks(text: str) -> set[str]:
    """The marks a text writes as a decimal point between two runs of digits: a middle dot always, and a slash or a
    hyphen when the text joins two runs with it as no range, fraction or date does, the second with a leading zero, as
    in 0/001, or as long as the first and smaller, as in 2-1, as Persian text and older journals write a decimal
    point. A pair a date could write, a year beside a month as in 2020-01, or a day beside a month as in 31-12, is no
    evidence."""
    marks = {'\u00b7'}
    for match in OTHER_DECIMAL.finditer(text):
        first, mark, second = match.groups()
        if _date(first, second):
            continue
        if (len(second) > 1 and second[0] == '0') or (len(second) == len(first) and int(second) < int(first)):
            marks.add(mark)
    return marks


def _date(first: str, second: str) -> bool:
    """Whether two runs of digits could be parts of a date: a year from 1900 to 2099 beside a month, or two runs of two
    digits that are a day and a month in either order."""
    def month(part: str) -> bool:
        return len(part) == 2 and 1 <= int(part) <= 12

    def day(part: str) -> bool:
        return len(part) == 2 and 1 <= int(part) <= 31

    def year(part: str) -> bool:
        return len(part) == 4 and part[:2] in ('19', '20')

    return ((year(first) and month(second)) or (month(first) and year(second))
            or (day(first) and month(second)) or (month(first) and day(second)))


def values(text: Any) -> set[Fraction]:
    """Every number a text writes, by value and without sign, read as `measurement.numbers` reads a statement: digits,
    a number written with a power of ten once, by its value, and the words one to twelve; citation markers are not
    numbers. Two runs of digits joined by a mark the text writes as a decimal point (see `_decimal_marks`) are also
    read as one decimal."""
    if not isinstance(text, str):
        return set()
    powers = [(m.start(), m.end(), power_value(m.group())) for m in POWER.finditer(text)]
    found = {abs(v) for _, _, v in powers if v is not None}
    found.update(v for n in numbers(text) if not any(a <= n['start'] < b for a, b, _ in powers)
                 and (v := _value(n['text'])) is not None)
    found.update(Fraction(NUMBER_WORDS[match.group().lower()]) for match in WORDS.finditer(text))
    marks = _decimal_marks(text)
    found.update(Fraction(f'{m.group(1)}.{m.group(3)}') for m in OTHER_DECIMAL.finditer(text) if m.group(2) in marks)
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
    if CITATION.search(before):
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


def _sources(payload: Record, claim: Record, evidence: dict[str, Record],
             passages: dict[str, Record]) -> tuple[list[Record], set[str], dict[str, Record]]:
    """The claim's study results, those pooled by a synthesis listing it included, the passages they and its evidence
    cite, and every passage text at hand: the passages given and the verbatims recorded with the records."""
    result_ids = set(_strings(claim.get('study_result_ids')))
    for synthesis in _rows(payload.get('syntheses')):
        if claim.get('id') in _strings(synthesis.get('claim_ids')):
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
    syntheses = [s for s in _rows(payload.get('syntheses')) if claim.get('id') in _strings(s.get('claim_ids'))]
    all_results = _rows(payload.get('study_results'))
    if any(not isinstance(texts.get(p, {}).get('text'), str) for p in cited):
        return None
    stated = {v for p in cited for v in values(texts[p]['text'])}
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
    joined = POWER.sub(' ', ' '.join(texts[p]['text'] for p in cited))
    powers = [(m.start(), m.end(), power_value(m.group())) for m in POWER.finditer(statement)]
    missing: list[str] = []
    for number in numbers(statement):
        start, end, text = number['start'], number['end'], number['text']
        if name_number(statement, start, end, works) is not None or _names(statement, start, end, years, authors):
            continue
        powered = next((v for a, b, v in powers if a <= start < b), None)
        value = abs(powered) if powered is not None else _value(text)
        before = statement[max(0, start - 2):start]
        bracketed = len(before) == 2 and before[1] in '([' and before[0].isalnum()
        negative = bool(before) and before[-1] in MINUS and not (len(before) == 2 and before[0].isdigit())
        plain = powered is None
        if value is None or value in stated or (plain and _garbled(text, joined, negative=negative)) \
                or (plain and bracketed and ',' in text and all(_value(part) in stated for part in text.split(','))):
            continue
        written = statement[start:end] + ('%' if statement[end:end + 1] == '%' else '')
        if written not in missing:
            missing.append(written)
    return missing
