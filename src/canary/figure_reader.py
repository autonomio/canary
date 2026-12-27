"""Whole numeric spans for the cited-figure audit. All offsets refer to the original text."""

from __future__ import annotations

import re
from collections.abc import Iterator
from fractions import Fraction
from typing import NamedTuple

from .envelope_text import DECIMAL_LENGTH, POWER_OF_TEN, power_value
from .measurement import CITATION

GROUP = r'(?:,|[ \u00a0\u2009\u202f])'
INTEGER = rf'(?:[0-9]{{1,3}}(?:{GROUP}[0-9]{{3}})+|[0-9]+)'
DECIMAL = rf'(?:{INTEGER}(?:[.·][0-9]+)?|[.·][0-9]+)'
BOUND = rf'[+−-]?{DECIMAL}\s*%?'
BOUNDS = re.compile(
    r'\b(?:CI|CrI|PI|UI|IQR|interval|range|ranged|ranging)s?\b\s*(?:\(\d+\s*%\)\s*)?'
    r'(?:(?:was|were|of|is|from)\s+)?[:=]?\s*'
    rf'\[\s*{BOUND}\s*([,–−-])\s*{BOUND}\s*\]', re.IGNORECASE)
MULTIPLY = re.compile(r'(?<=[0-9])·(?=\s*10\s*[\^⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹])')
NUMBER = re.compile(rf'(?<![0-9.·])(?P<base>{DECIMAL})(?P<scale>{POWER_OF_TEN})?')
SEPARATORS = str.maketrans('·', '.', ', \u00a0\u2009\u202f')
JOINED = re.compile(r'(?<![\d.])(\d+\.\d{2})6(\d+\.\d{2})(?!\d)')
TABLE_COLUMN = re.compile(r'(?<=\d) (?=0\d{2}\.\d+\s+\.\d+)')
STATISTIC = re.compile(r'\b(?:F|t|z|p|r|significance)\s*[=<>≤≥]?\s*(?:0/\d+\s+and\s+)?$', re.IGNORECASE)
PDF_PAIR = re.compile(r'(?<![0-9.,/‐-])([0-9]+)([/‐-])([0-9]+)(?![0-9]|[.·/‐-][0-9])')
SPREAD = re.compile(r'\s*\(\d+[.·]\d+\)')

SMALL = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
TENS = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
CARDINALS = {**dict(zip(SMALL, range(20))), **dict(zip(TENS, range(20, 100, 10))), 'single': 1}
SCALES = {'hundred': 100, 'thousand': 1000, 'million': 1000000}
UNIT = '|'.join(SMALL[1:10])
PAIR = rf"(?:(?:{'|'.join(TENS)})(?:[\s‐‑–-]+(?:{UNIT}))?|{'|'.join(SMALL)})"
PART = rf'(?:(?:{UNIT})\s+hundred(?:\s+(?:and\s+)?{PAIR})?|{PAIR})'
WORDS = re.compile(rf'\b(?:single|{PART}(?:\s+(?:thousand|million)(?:\s+(?:and\s+)?{PART})?)?)\b')


class Figure(NamedTuple):
    start: int
    end: int
    value: Fraction


def _notation(text: str) -> str:
    """Resolve brackets and damaged PDF separators without moving subsequent characters."""
    chars = list(MULTIPLY.sub('×', text))
    for column in TABLE_COLUMN.finditer(text):
        chars[column.start()] = ';'
    for pair in BOUNDS.finditer(text):
        chars[pair.start(1)] = ';'
    for citation in CITATION.finditer(''.join(chars)):
        chars[citation.start():citation.end()] = ' ' * len(citation.group())
    for joined in JOINED.finditer(text):
        chars[joined.end(1)] = ' '
    for pair in PDF_PAIR.finditer(''.join(chars)):
        left, mark, right = pair.groups()
        if mark == '/':
            decimal = (left == '0' and right.startswith('0') and len(right) > 1
                       or STATISTIC.search(text, 0, pair.start()))
        else:
            decimal = len(left) == len(right) == 1 and (right < left or SPREAD.match(text, pair.end()))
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


def values(text: str) -> set[Fraction]:
    """Only passages and calculation inputs may supply a number written in words."""
    if not isinstance(text, str):
        return set()
    found = {figure.value for figure in figures(text)}
    found.update(Fraction(_cardinal(m.group())) for m in WORDS.finditer(text.lower()))
    return found
