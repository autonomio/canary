"""Whole numeric spans for the cited-figure audit. All offsets refer to the original text."""

from __future__ import annotations

import re
from collections.abc import Iterator
from fractions import Fraction
from typing import NamedTuple

from .envelope_text import DECIMAL_LENGTH, POWER_OF_TEN, power_value
from .measurement import CITATION

GROUP = r'(?:,|[ \u00a0\u2009\u202f])'
INTEGER = rf'(?:[0-9]{{1,3}}(?:{GROUP}[0-9]{{3}}(?![0-9]))+|[0-9]+)'
DECIMAL = rf'(?:{INTEGER}(?:[.·][0-9]+)?|[.·][0-9]+)'
SIGNED_NUMBER = re.compile(rf'[+−-]?{DECIMAL}(?:[eE][+−-]?[0-9]+)?')
BOUND = rf'[+−-]?{DECIMAL}\s*%?'
BOUNDS = re.compile(
    r'\b(?:CI|CrI|PI|UI|IQR|interval|range|ranged|ranging)s?\b\s*(?:\(\d+\s*%\)\s*)?'
    r'(?:(?:was|were|of|is|from)\s+)?[:=]?\s*'
    rf'\[\s*{BOUND}\s*([,–−-])\s*{BOUND}\s*\]', re.IGNORECASE)
MULTIPLY = re.compile(r'(?<=[0-9])·(?=\s*10\s*[\^⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹])')
NUMBER = re.compile(rf'(?<![0-9.·])(?P<base>{DECIMAL})(?P<scale>{POWER_OF_TEN})?')
SEPARATORS = str.maketrans('·', '.', ', \u00a0\u2009\u202f')
JOINED = re.compile(r'(?<![\d.])(\d+\.\d{2})6(\d+\.\d{2})(?!\d)')
DAMAGED_NEGATIVE = r'2([0-9]+\.[0-9]+)'
REVERSED_INTERVAL = re.compile(
    rf'(?<![\d.,]){DAMAGED_NEGATIVE}\s*\(\s*'
    r'(?:(?:\d+(?:\.\d+)?\s*%\s*)?(?:CI|confidence interval)\s*:?\s*)?'
    rf'{DAMAGED_NEGATIVE}(?:\s*,\s*|\s+to\s+){DAMAGED_NEGATIVE}\s*\)', re.IGNORECASE)
TABLE_COLUMN = re.compile(r'(?<=\d) (?=0\d{2}\.\d+\s+\.\d+|\d{3}/\d)')
ARM_LABEL = r'(?:placebo|control|intervention|treatment|condition|group|arm)\b(?:[ \t]+[A-Za-z]\b)?'
GROUPED_COUNT = re.compile(r'[1-9][0-9]{0,2} [0-9]{3}')
COLUMN_ROW = re.compile(
    rf'^[ \t]*(?:(?P<arm>{ARM_LABEL})|[^\W\d_][\w-]*)[ \t:]+'
    r'(?P<cells>\d+(?:[ \t]+(?:\d+|\d*\.\d+))+)[ \t]*'
    r'(?:(?P<percent>\([ \t]*\d+(?:\.\d+)?[ \t]*%[ \t]*\))|(?=\(|$))', re.IGNORECASE | re.MULTILINE)
TABLE_LABEL = re.compile(r'\b(?:table|figure|fig\.?)\s+\d+([ \t])(?=\d)', re.IGNORECASE)
ARGUMENTS = re.compile(r'\b(?:F|χ[²2]?|chi[²2]?)\s*[(\[]\s*\d+\s*(,)\s*\d+\s*[)\]]', re.IGNORECASE)
DF_COLUMN = re.compile(r'(?<!\S)\d+(,)\d{3}(?=[ \t]{2,}\d+\.\d+[ \t]{2,}0?\.\d+)')
STATISTIC = re.compile(r'\b(?:F|t|z|p|r|significance)\s*[=<>≤≥]?\s*(?:0/\d+\s+and\s+)?$', re.IGNORECASE)
PDF_PAIR = re.compile(r'(?<![0-9.,/‐-])([0-9]+)([/‐-])([0-9]+)(?![0-9]|[.·/‐-][0-9])')
MEAN_SPREAD = re.compile(r'(?<![\d./-])(\d+)([.·‐-])(\d)[ \t]*\(\d+([.· ‐-])\d\)')
CELL_GAP = re.compile(rf'[*†]*[ \t]+(?:{ARM_LABEL}[ \t]+)?', re.IGNORECASE)
SLASH_ROW = re.compile(r'(?<![\d/])0/\d{2,3}[ \t]+0/0\d{1,2}(?:[ \t]+\d+/\d{2,3}(?![\d/]))+')
DIRECTION_MARKS = str.maketrans({mark: ' ' for mark in '\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e'
                                                    '\u2066\u2067\u2068\u2069'})

SMALL = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine',
         'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen']
TENS = ['twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety']
CARDINALS = {**dict(zip(SMALL, range(20))), **dict(zip(TENS, range(20, 100, 10))), 'single': 1}
SCALES = {'hundred': 100, 'thousand': 1000, 'million': 1000000}
UNIT = '|'.join(SMALL[1:10])
PAIR = rf"(?:(?:{'|'.join(TENS)})(?:[\s‐‑–-]+(?:{UNIT}))?|{'|'.join(SMALL)})"
PART = rf'(?:(?:{UNIT})\s+hundred(?:\s+(?:and\s+)?{PAIR})?|{PAIR})'
WORDS = re.compile(rf'\b(?:single|{PART}(?:\s+(?:thousand|million)(?:\s+(?:and\s+)?{PART})?)?)\b')


class Figure(NamedTuple):
    """An exact magnitude and its half-open span in the original text."""

    start: int
    end: int
    value: Fraction


def _table_decimals(text: str, chars: list[str]) -> None:
    """Repair paired means and spreads, and rows of slash decimals containing a zero-padded fraction."""
    pairs = list(MEAN_SPREAD.finditer(text))
    for i, pair in enumerate(pairs):
        left, separator, right, _ = pair.groups()
        if separator in '-‐' and len(left) == 1 and left <= right:
            previous = i > 0 and CELL_GAP.fullmatch(text, pairs[i - 1].end(), pair.start())
            following = i + 1 < len(pairs) and CELL_GAP.fullmatch(text, pair.end(), pairs[i + 1].start())
            if not (previous or following):
                continue
        chars[pair.start(2)] = chars[pair.start(4)] = '.'
    for row in SLASH_ROW.finditer(text.translate(DIRECTION_MARKS)):
        for cell in PDF_PAIR.finditer(row.group()):
            chars[row.start() + cell.start(2)] = '.'


def _notation(text: str) -> str:
    """Resolve brackets and damaged PDF separators without moving subsequent characters."""
    chars = list(MULTIPLY.sub('×', text))
    for column in TABLE_COLUMN.finditer(text):
        chars[column.start()] = ';'
    for row in COLUMN_ROW.finditer(text):
        if row['arm'] or row['percent'] or len(row['cells'].split()) > 2:
            chars[row.start('cells'):row.end('cells')] = row['cells'].replace(' ', ';')
    for boundary in (BOUNDS, ARGUMENTS, DF_COLUMN, TABLE_LABEL):
        for pair in boundary.finditer(text):
            chars[pair.start(1)] = ';'
    for citation in CITATION.finditer(''.join(chars)):
        chars[citation.start():citation.end()] = ' ' * len(citation.group())
    for joined in JOINED.finditer(text):
        chars[joined.end(1)] = ' '
    _table_decimals(''.join(chars), chars)
    for pair in PDF_PAIR.finditer(''.join(chars)):
        left, mark, right = pair.groups()
        if mark == '/':
            decimal = (left == '0' and right.startswith('0') and len(right) > 1
                       or STATISTIC.search(text, 0, pair.start()) is not None)
        else:
            decimal = len(left) == len(right) == 1 and right < left
        if decimal:
            chars[pair.start(2)] = '.'
    return ''.join(chars)


def figures(text: str) -> Iterator[Figure]:
    """Consume a complete decimal and optional exponent before looking for the next number."""
    for match in NUMBER.finditer(_notation(text)):
        base = match['base'].translate(SEPARATORS)
        if len(base) > DECIMAL_LENGTH:
            continue
        scale = match['scale']
        if scale and len(scale.strip()) > DECIMAL_LENGTH:
            continue
        number = power_value(base + scale) if scale else Fraction(base)
        if number is not None:
            yield Figure(match.start(), match.end(), number)


def _cardinal(phrase: str) -> int:
    """Compute the magnitude of a matched cardinal phrase."""
    subtotal = total = 0
    for word in re.findall('[a-z]+', phrase):
        if word == 'hundred':
            subtotal *= 100
        elif word in SCALES:
            total += subtotal * SCALES[word]
            subtotal = 0
        else:
            subtotal += CARDINALS.get(word, 0)
    return total + subtotal


def word_figures(text: str) -> Iterator[Figure]:
    """Keep whole cardinal phrases and their positions for unit conversions."""
    lowered = text.lower()
    if len(lowered) != len(text):
        lowered = ''.join(c.lower() if c.isascii() else c for c in text)
    for match in WORDS.finditer(lowered):
        yield Figure(match.start(), match.end(), Fraction(_cardinal(match.group())))


def values(text: object) -> set[Fraction]:
    """Only passages and calculation inputs may supply a number written in words."""
    if not isinstance(text, str):
        return set()
    found = {figure.value for figure in figures(text)}
    found.update(f.value for f in word_figures(text))
    return found


def negative_values(text: str) -> set[Fraction]:
    """Recover PDF minus signs only when all three repairs put an estimate inside its interval."""
    found: set[Fraction] = set()
    for match in REVERSED_INTERVAL.finditer(text):
        if all(len(part) <= DECIMAL_LENGTH for part in match.groups()):
            estimate, low, high = (-Fraction(part) for part in match.groups())
            if low < high and low <= estimate <= high:
                found.update((estimate, low, high))
    return found


def calculation_number(value: object) -> str | None:
    """Preserve sign and decimal places. Read percent inputs and results in percentage points."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    text = str(value).strip().removesuffix('%').rstrip()
    if SIGNED_NUMBER.fullmatch(text):
        return text.translate(SEPARATORS).replace('−', '-')
    return None


def grouped_counts(text: str) -> set[Fraction]:
    """Allow ambiguous counts only beside a percentage or in a row with a matching total."""
    possible = set()
    for row in COLUMN_ROW.finditer(text):
        cells = row['cells']
        if row['percent'] and GROUPED_COUNT.fullmatch(cells):
            possible.add(Fraction(cells.replace(' ', '')))
            continue
        parts = cells.split()
        if len(parts) < 6 or len(parts) % 2 or ' '.join(parts) != cells:
            continue
        pairs = [f'{a} {b}' for a, b in zip(parts[::2], parts[1::2])]
        if not all(GROUPED_COUNT.fullmatch(pair) for pair in pairs):
            continue
        counts = [Fraction(pair.replace(' ', '')) for pair in pairs]
        if counts[0] == sum(counts[1:]) or counts[-1] == sum(counts[:-1]):
            possible.update(counts)
    return possible
