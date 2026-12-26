"""The measurement: each number in the claims is scored against the source papers, beside the Values check.

Every number in a claim's statement is a row, named by its claim, its text and which occurrence of that text it is.
Each row carries the envelope value that anchors it, the source passages and the Values verdict for it. Rows where the
envelope and Values disagree are all scored, and a seeded tenth of the rows where they agree; the result estimates the
error count of each from those scores and says whether the envelopes pass. A row is scored by a person's accepted
decision, or else by a software proposal no entry has replaced; the result names how many rows each scored, and which
models, and says "scored by software" when software scored any. Only measurement rows count a software proposal; every
other decision kind counts one only once a person accepts it.

A setup that names a scorer, a model other than the research model and the model that wrote the envelope builder, has
that scorer score every row, without the Values verdict, and counts only its proposals. A person then reviews every row
it marks wrong and a seeded tenth, at least five, of the rows it marks right; once any of those turns out wrong, the
person reviews every row it marks right. A person's score replaces the scorer's.
"""
from __future__ import annotations

import json
import math
import random
import re
import unicodedata
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

from .claim_envelopes import _in_notation, _stated_parts
from .envelope_text import CLAIM, FIELD, TEXT

Record = dict[str, Any]
Export = Record | Callable[[], Record] | None

SETUP = 'measurement:setup'
ROW = re.compile(r'(?P<claim>[^/\s]+)/(?P<text>[0-9][0-9,]*(?:\.[0-9]+)?|\.[0-9]+)/(?P<occurrence>[1-9][0-9]*)')
SUBJECT_SCHEMA_PATTERN = r'^measurement:(setup|[^/\s]+/([0-9][0-9,]*(\.[0-9]+)?|\.[0-9]+)/[1-9][0-9]*)$'
NUMBER = re.compile(r'(?<![0-9.,])(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)')
CITATION = re.compile(r'\[\s*[0-9]+(?:\s*[,–-]\s*[0-9]+)*\s*\]')
VERDICTS = ('pass', 'fail', 'not_covered')
SAMPLE = Fraction(1, 10)
REVIEW_MINIMUM = 5
SCORED = ('value', 'role', 'scope', 'invented')
MARGIN = Fraction(1, 100)
SHA256 = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
ETAL = re.compile(r"et al\.(?:['\u2019]s)?(?:\s+|\s*[(\[]\s*)$")
POSSESSIVE = re.compile(r"['\u2019]s\b")
BRACKETED = re.compile(r"[(\[][^()\[\]]*\s+$")
CLOSED = re.compile(r"[a-z]?(?:\s*[,;]\s*(?:19|20)[0-9]{2}[a-z]?)*\s*[)\]]")
CLOSED_WITH_TEXT = re.compile(r"[a-z]?\s*[,;]\s*[^\W\d_][^()\[\]]*[)\]]")
OPENED = re.compile(r"[(\[]\s*$")
BARE_YEAR_BEFORE = re.compile(r"[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019-]*\s*[(\[]$")
BARE_YEAR_AFTER = re.compile(r"[)\]]")
COLLECTION = re.compile(r"\b(?:ATCC(?:\s+PTA-?)?|BCRC|CECT|CGMCC|CNCM(?:\s+I-)?|DSM|DSMZ|JCM|KCTC|LMG|MTCC|NCDO|NCFB|NCIMB|NCTC|"
                        r"NRRL(?:\s+B-)?)\s*$")
RUN_WORDS = r"(?:(?:relevant|full|full-text|selected|inspected|included|acquired|eligible|systematic|scoping|rapid|" \
            r"literature|evidence|recorded)\s+)*"
THE_RUN = re.compile(r'\b(?:this|the recorded|the present|the coverage-guided)\s+' + RUN_WORDS
                     + r'(?:review|inspection|search|selection|reading)\s+of\s+$', re.IGNORECASE)
THE_RUN_UNNAMED = re.compile(r'(?:^|[,;:]\s+)' + RUN_WORDS + r'inspection\s+of\s+$', re.IGNORECASE)
RUN_COUNT_UNNAMED = re.compile(r'\s+' + RUN_WORDS + r'(?:relevant|full|full-text|selected|inspected|included)\s+'
                               + RUN_WORDS + r'publications\b', re.IGNORECASE)
THE_RUN_JOINED = re.compile(r'\b(?:this|the recorded|the present)\s+$', re.IGNORECASE)
RUN_COUNT_JOINED = re.compile(r'-' + RUN_WORDS.replace(r'\s+', '-') + r'(?:publication|paper|report|record)s?\s+'
                              + RUN_WORDS + r'(?:review|inspection|search|selection|reading)\b', re.IGNORECASE)
UNPREFIXED_REGISTRIES = {'euctr': ('EudraCT', 'EUCTR'), 'ctis': ('EU CT', 'EU-CT', 'EUCT', 'CTIS')}
MEASUREMENT_ONLY_REGISTRIES = (('KCT', r'[0-9]{7}'), ('TCTR', r'[0-9]{11}'), ('NTR', r'[0-9]{3,5}'),
                               ('JPRN', r'-(?:UMIN[0-9]{9}|jRCT[0-9s][0-9]{9}|[A-Za-z]+[0-9]+)'),
                               ('CTRI', r'/[0-9]{4}/[0-9]{2,3}/[0-9A-Za-z]+'), ('ChiCTR', r'(?:-[A-Z]{2,4}-)?[0-9]{7,10}'),
                               ('IRCT', r'[0-9]{8,14}N[0-9]+'), ('jRCT', r'[a-z]?[0-9]{9,10}'))
JOINED_ONLY = frozenset({'NTR'})


def _registry_formats() -> list[tuple[str, str]]:
    """Each registry name with the identifier that follows it: the study table's registration formats, split at the
    name, then registries the study table does not list and the looser forms claims write for some it does, as a
    CTRI number whose last part is not six digits."""
    from .study_table import REGISTRY_NUMBERS
    found = []
    for key, pattern in REGISTRY_NUMBERS.items():
        name = re.match(r'[A-Za-z]+', pattern)
        if name is None:
            found.extend((re.escape(alias), pattern) for alias in UNPREFIXED_REGISTRIES[key])
        else:
            found.append((name.group(), pattern[name.end():]))
    found.extend(MEASUREMENT_ONLY_REGISTRIES)
    return found


REGISTRY_ID = re.compile(r'(?<![\w-])(?:' + '|'.join(
    name + (r'(?:[:#]|-)?' if name in JOINED_ONLY else r'(?:\s*[:#]\s*|[\s/-])?') + '(?:' + form + ')'
    for name, form in _registry_formats()) + r')(?![\w/-]|\.[0-9])')
RUN_COUNT = re.compile(r"\s+" + RUN_WORDS + r"(?:publications|papers|reports|records)\b", re.IGNORECASE)
UNIT_AFTER = re.compile(r"\s*(?:%|(?:[\u2013\u2014-]|to\b)\s*[0-9]|(?:mg|g|µg|μg|mcg|kg|ml|mL|l|L|mmol|CFU|IU|times|"
                        r"(?:milli|micro|kilo)?grams?|(?:milli)?lit(?:er|re)s?|units?|minutes?|min|hours?|h|days?|weeks?|"
                        r"months?|years?|patients|participants|children|people|adults|subjects|cases|individuals|women|"
                        r"men|infants|volunteers|samples|trials|studies)\b)", re.IGNORECASE)
GENERA = ('Akkermansia', 'Bacillus', 'Bacteroides', 'Bifidobacterium', 'Clostridium', 'Enterococcus', 'Escherichia',
          'Lacticaseibacillus', 'Lactiplantibacillus', 'Lactobacillus', 'Lactococcus', 'Leuconostoc', 'Ligilactobacillus',
          'Limosilactobacillus', 'Pediococcus', 'Propionibacterium', 'Saccharomyces', 'Streptococcus', 'Weissella')
NAMED_STRAIN = re.compile(r"\b(?:(?:" + '|'.join(GENERA) + r")|[A-Z]\.)\s+[a-z]{3,}\s+[A-Z][a-z]+\s+$")
ONLINE = re.compile(r"(?:[(\[]|(?<![\w\u00c0-\u024f])[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019.-]*(?:['\u2019]s)?(?:\s*[(\[])?)"
                    r"\s*online\s+$")
ONLINE_IN_CITATION = re.compile(r'[(\[][^()\[\]]*[;,]\s*online\s+$')
PUBLISHED_ONLINE = re.compile(r'\bpublished\s+online(?:\s+in)?\s+$', re.IGNORECASE)
NOT_NAMES = ('About', 'After', 'All', 'Almost', 'Among', 'An', 'And', 'Approximately', 'Around', 'At', 'Before', 'Between',
             'By', 'During', 'Each', 'For', 'From', 'In', 'Nearly', 'Of', 'Only', 'Over', 'Overall', 'Some', 'The', 'To',
             'Total', 'Under', 'Until', 'Up', 'With', 'Within', 'Since', 'Through', 'Throughout', 'Despite', 'Than',
             'Per', 'Across', 'Following', 'Versus')
NAMES = [
    ('publication year', re.compile(r"(?:et al\.(?:['\u2019]s)?|(?<![\w\u00c0-\u024f])(?!(?:" + '|'.join(NOT_NAMES)
                                    + r")\s)[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019-]+)"
                                      r"(?:\s+|\s*[(\[]\s*(?:(?:19|20)[0-9]{2}[a-z]?\s*[,;]\s*)*)$"),
     re.compile(r'(19|20)[0-9]{2}$'), UNIT_AFTER),
    ('isotope label', re.compile(r'\b(?:carbon|nitrogen|oxygen|hydrogen|C|N|O|H)-$', re.IGNORECASE), None, None),
    ('strain or product code', re.compile(r'[A-Za-z]$'), None, None),
    ('table or figure label', re.compile(r'\b(?:Table|Figure|Fig\.)\s+$'), None, None),
    ('design name', re.compile(r'\b[Nn]-of-$'), None, None),
]


def schema() -> Record:
    """What a person records under measurement:setup, or under measurement:CLAIM/NUMBER/OCCURRENCE for one row."""
    verdict = {'type': 'object', 'additionalProperties': False, 'required': ['claim_id', 'number', 'occurrence', 'verdict'],
               'properties': {'claim_id': {'type': 'string', 'minLength': 1}, 'number': {'type': 'string', 'minLength': 1},
                              'occurrence': {'type': 'integer', 'minimum': 1}, 'verdict': {'enum': list(VERDICTS)}}}
    named = {'type': 'string', 'pattern': r'\S'}
    scorer = {'type': 'object', 'additionalProperties': False,
              'required': ['model', 'version', 'reasoning_effort', 'prompt_sha256', 'research_model', 'builder_model'],
              'properties': {'model': named, 'version': named, 'reasoning_effort': named, 'prompt_sha256': SHA256,
                             'research_model': named, 'builder_model': named}}
    setup = {'type': 'object', 'additionalProperties': False,
             'required': ['edition_number', 'edition_sha256', 'seed', 'claim_ids', 'verdicts'],
             'properties': {'edition_number': {'type': 'integer', 'minimum': 1}, 'edition_sha256': SHA256,
                            'seed': {'type': 'integer', 'minimum': 0}, 'claim_ids': {'enum': ['canary', 'contribution']},
                            'verdicts': {'type': 'array', 'items': verdict}, 'scorer': scorer}}
    score = {'type': 'object', 'additionalProperties': False,
             'required': ['edition_sha256', 'value', 'role', 'scope', 'invented'],
             'properties': {'edition_sha256': SHA256, 'value': {'enum': ['right', 'wrong']},
                            'role': {'enum': ['right', 'wrong', 'no_envelope_value']},
                            'scope': {'enum': ['fine', 'strengthened', 'no_envelope_value']},
                            'invented': {'type': 'boolean'}}}
    return {'oneOf': [setup, score]}


def validate(decision: Record) -> None:
    """Raise ValueError when a measurement setup or score cannot be recorded."""
    import jsonschema
    subject = str(decision.get('subject_id') or decision.get('subject') or '')
    found = decision.get('measurement')
    if subject == SETUP:
        if not isinstance(found, dict) or 'verdicts' not in found:
            raise ValueError('measurement:setup records the edition, the seed and the Values verdicts')
    elif ROW.fullmatch(subject.removeprefix('measurement:')) is None or not subject.startswith('measurement:'):
        raise ValueError('A measurement score names its number as measurement:CLAIM/NUMBER/OCCURRENCE')
    elif not isinstance(found, dict) or 'verdicts' in found:
        raise ValueError('A measurement score records value, role, scope and invented')
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(found))
    if error is not None:
        raise ValueError('Invalid measurement decision at ' + error.json_path + ': ' + error.message[:160])
    if subject == SETUP:
        named = [(v['claim_id'], v['number'], v['occurrence']) for v in found['verdicts']]
        if len(named) != len(set(named)):
            raise ValueError('The Values file names one number more than once')
        scorer = found.get('scorer')
        if scorer and scorer['model'].strip().casefold() in {scorer['research_model'].strip().casefold(),
                                                             scorer['builder_model'].strip().casefold()}:
            raise ValueError('The scorer must be a model other than the research model and the model that wrote the '
                             'envelope builder')


def by_scorer(proposer: Record | None, scorer: Record) -> bool:
    """Whether software that proposed a score is the scorer a setup names: its model, version and prompt."""
    return (isinstance(proposer, dict) and proposer.get('kind') == 'software' and proposer.get('name') == scorer['model']
            and proposer.get('model_version') == scorer['version']
            and proposer.get('prompt_reference') == 'sha256:' + scorer['prompt_sha256'])


def marks_wrong(score: Record) -> bool:
    """Whether a score finds anything wrong with its number."""
    return score['value'] == 'wrong' or score['role'] == 'wrong' or score['scope'] == 'strengthened' or score['invented']


def review_plan(ids: list[str], proposed: dict[str, Record], decided: dict[str, Record], seed: int,
                rejected: frozenset[str] = frozenset()) -> Record:
    """The rows a person reviews: every row the scorer marks wrong, every row whose score a person rejected without
    scoring it, and a seeded tenth, at least five, of those it marks right, drawn once it has scored every row; every
    row it marks right once a person finds any row it marks right wrong."""
    waiting = [i for i in ids if i not in proposed]
    flagged = sorted(i for i in ids if i in proposed and marks_wrong(proposed[i]))
    right = sorted(i for i in ids if i in proposed and not marks_wrong(proposed[i]))
    sampled: list[str] = []
    if not waiting and right:
        size = min(len(right), max(REVIEW_MINIMUM, math.ceil(len(right) * SAMPLE)))
        sampled = sorted(random.Random(seed).sample(right, size))
    found_wrong = sorted(i for i in right if i in decided and marks_wrong(decided[i]))
    escalated = bool(found_wrong)
    returned = sorted(i for i in ids if i in rejected and i not in decided)
    to_review = list(dict.fromkeys(flagged + (right if escalated else sampled) + returned))
    unreviewed = [i for i in to_review if i not in decided]
    changed = sorted(i for i in ids if i in decided and i in proposed
                     and any(decided[i][k] != proposed[i][k] for k in SCORED))
    state = 'waiting_for_scorer' if waiting else 'reviewing' if unreviewed else 'complete'
    return {'state': state, 'rows': len(ids), 'scored_by_scorer': len(ids) - len(waiting), 'waiting': waiting,
            'flagged': flagged, 'marked_right': len(right), 'sampled': sampled, 'found_wrong': found_wrong,
            'rejected': returned,
            'escalated': escalated, 'to_review': len(to_review), 'reviewed': len(to_review) - len(unreviewed),
            'unreviewed': unreviewed, 'reviewed_beyond_plan': sum(1 for i in decided if i in proposed and i not in to_review),
            'changed': changed}


def numbers(statement: str) -> list[Record]:
    """Each number written in a statement: its text, which occurrence of that text it is, and where it is. Citation
    markers and the digits of an exponent are not numbers of the claim."""
    cited = [m.span() for m in CITATION.finditer(statement)]
    found, seen = [], {}
    for match in NUMBER.finditer(statement):
        start, end = match.span()
        if any(a <= start < b for a, b in cited) or _in_notation(statement, start, end):
            continue
        seen[match.group()] = seen.get(match.group(), 0) + 1
        found.append({'text': match.group(), 'occurrence': seen[match.group()], 'start': start, 'end': end})
    return found


UNDECOMPOSED = str.maketrans({'Ø': 'O', 'ø': 'o', 'Ł': 'L', 'ł': 'l', 'Đ': 'D', 'đ': 'd', 'ß': 'ss', 'Æ': 'AE',
                              'æ': 'ae', 'Œ': 'OE', 'œ': 'oe', 'Þ': 'Th', 'þ': 'th', 'ı': 'i', '\u2019': "'"})


def _folded(name: str) -> str:
    """A name without accents, case or the difference between a straight and a curly apostrophe, so Üstündağ and
    Ustundag, Østergaard and Ostergaard, and O'Brien and O’Brien compare equal."""
    return ''.join(c for c in unicodedata.normalize('NFKD', name.translate(UNDECOMPOSED))
                   if not unicodedata.combining(c)).casefold()


SUFFIXES = ('jr', 'jr.', 'sr', 'sr.', 'ii', 'iii', 'iv')
INITIALS = re.compile(r'(?:[A-Z]\.?-?){1,3}')


def surnames(author: str) -> set[str]:
    """The folded words an author's surname may be cited by: every word before the comma of "Surname, Given", as in
    "van Beethoven, L.", or else the last word that is not a suffix such as Jr., as in "John Smith Jr.". When that word
    could be initials, as in "Wang XY" or "Wei LI", the word before it is taken as well, since either may be the
    surname."""
    if ',' in author:
        return {_folded(word) for word in author.split(',')[0].split()}
    words = [w for w in author.split() if w.casefold() not in SUFFIXES]
    if not words:
        return set()
    found = {_folded(words[-1].rstrip('.'))}
    if len(words) > 1 and INITIALS.fullmatch(words[-1]):
        found.add(_folded(words[-2]))
    return found


def cited_works(view: Record | None) -> frozenset[tuple[str, int]]:
    """Each reference of the run as a word its first author's surname may be cited by, folded, and its publication
    year. A reference without a first author's name or a whole-number year gives none."""
    answer = view.get('answer') if isinstance(view, dict) and isinstance(view.get('answer'), dict) else {}
    references = answer.get('references')
    found = set()
    for reference in references if isinstance(references, list) else []:
        paper = reference.get('paper') if isinstance(reference, dict) else None
        authors = paper.get('authors') if isinstance(paper, dict) else None
        year = paper.get('year') if isinstance(paper, dict) else None
        if not isinstance(authors, list) or not authors or not isinstance(authors[0], str) \
                or not isinstance(year, int) or isinstance(year, bool):
            continue
        found.update((name, year) for name in surnames(authors[0]))
    return frozenset(found)


def _cited(before: str, written: str, after: str, works: frozenset[tuple[str, int]]) -> bool:
    """Whether the year `written` is cited: after "et al.", with a possessive, inside brackets that close after it, or
    after a word the first author of one of the run's references is cited by, when that reference's year is within 1 of
    it, as online and print years often differ, or alone in brackets directly after a capitalised name, as in
    "Freedman (2006)", whether or not that author has a reference in the run. Each of these may
    put the year in its own brackets, as in "Marchetti et al.'s (2016)" or "Marchetti (2016)", with a letter after it,
    as in (2016a), or followed by more years, as in (2016, 2018), or by citation text after a comma or semicolon that
    starts with a letter, as in (2020, CD003048.pub4) or (2018; Lactobacillus rhamnosus GG)."""
    closes = CLOSED.match(after) or CLOSED_WITH_TEXT.match(after)
    if OPENED.search(before) and not closes:
        return False
    if ETAL.search(before) or POSSESSIVE.match(after) or (BRACKETED.search(before) and closes) \
            or (BARE_YEAR_BEFORE.search(before) and BARE_YEAR_AFTER.match(after)):
        return True
    return cited_reference(before, written, works) is not None


def cited_reference(before: str, written: str, works: frozenset[tuple[str, int]]) -> Record | None:
    """The run's reference a year is cited by: the first author's surname written directly before the year, or before
    "et al.", or before a second author joined by "and", "&" or an en dash, and that reference's year, the same as the
    year or within 1 of it; None when no reference is. The name directly before the year is tried first, so "trial and
    Yang (2021)" cites Yang. When the year itself is not a reference's, every year within 1 that is one is listed under
    `years`."""
    plain = ETAL_BEFORE.sub('', before)
    for text in dict.fromkeys((plain, COAUTHOR_BEFORE.sub('', plain))):
        name = NAME_BEFORE.search(text)
        if name is None or name.group(1).casefold() in MONTHS:
            continue
        folded = _folded(name.group(1))
        if (folded, int(written)) in works:
            return {'surname': name.group(1), 'years': [int(written)]}
        years = [year for year in (int(written) - 1, int(written) + 1) if (folded, year) in works]
        if years:
            return {'surname': name.group(1), 'years': years}
    return None


MONTHS = ('january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october',
          'november', 'december', 'jan', 'feb', 'mar', 'apr', 'jun', 'jul', 'aug', 'sep', 'sept', 'oct', 'nov', 'dec')
COAUTHOR_BEFORE = re.compile(r"(?:\s+(?:and|&)\s+|\u2013)[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019-]*?(?:['\u2019]s)?"
                             r"(?=\s*[(\[]?\s*$)")
ETAL_BEFORE = re.compile(r"\s+et al\.(?:['\u2019]s)?(?=\s*[(\[]?\s*$)")
NAME_BEFORE = re.compile(r"([^\W\d_][\w'\u2019-]*?)(?:['\u2019]s)?(?:\s+|\s*[(\[]\s*)$")


def name_number(statement: str, start: int, end: int, works: frozenset[tuple[str, int]] = frozenset()) -> str | None:
    """Why a number in a statement names something rather than measuring it, or None. The rule: a number that counts
    the publications of the run's own review, as in "this review of 54 full publications", "the coverage-guided
    inspection of 52 relevant full publications", an inspection opening the statement or a clause with no article
    when it counts selected, full, included or like publications, as in ", inspection of 55 selected full publications
    supports", or "this 52-publication review", describes the run; a number inside a
    trial or review registration identifier written in its registry's own format, the name joined to the number or
    separated by a space, colon, hash or hyphen (NTR only joined, or by a colon, hash or hyphen), as in
    CTRI/2023/12/ABC123, NCT01234567, NCT: 01234567 or EudraCT 2020-000123-45, is a registration code; a
    four-digit year after "online" following a semicolon or comma inside a citation's brackets, as in "(2018; online
    2017)", or after "published online", as in "(published online in 2024)", is a publication year; a number after a
    culture-collection code, as in DSM 17938, or a whole number of three or more digits after a microbial genus or its
    initial, a species and a strain's name and before no unit or range, as in Escherichia coli Nissle 1917, is a strain or
    product code; a four-digit year from 1900 to 2099 after
    "online" in a citation, as in "(online 2018)", after "et al.", alone in brackets or not, after a capitalised name
    with a possessive, as in "Wang 2024's trial", after a capitalised name inside brackets that close after the year or
    after citation text following a comma or semicolon, as in "(Wang 2024)" or "(Wang 2024, CD003048)", or after a word
    the first author of one of the run's references is cited by, alone or before a second author (see `surnames`), the
    reference's year within 1 of the year, as in "Shafaghi 2016 in Iranian patients" or "Carter and Fedorowicz (2012)",
    or alone in brackets directly after a capitalised name, as in "Weiss (2006)", is a publication year; never one followed by a unit, written short or in full, a range or %; a number after an element and a hyphen, as in carbon-14;
    a number joined to letters, as in the strain B94; a number after Table or Figure; the number of a design name, as in
    N-of-1."""
    before, written, after = statement[:start], statement[start:end], statement[end:]
    if (THE_RUN.search(before) and RUN_COUNT.match(after)) or (THE_RUN_UNNAMED.search(before)
            and RUN_COUNT_UNNAMED.match(after)) or (THE_RUN_JOINED.search(before)
                                                                and RUN_COUNT_JOINED.match(after)):
        return 'describes the run'
    if any(m.start() <= start and end <= m.end() and not UNIT_AFTER.match(statement[m.end():])
           for m in REGISTRY_ID.finditer(statement)):
        return 'registration code'
    if COLLECTION.search(before) or (NAMED_STRAIN.search(before) and re.fullmatch(r'[0-9]{3,}', written)
                                     and not UNIT_AFTER.match(after)):
        return 'strain or product code'
    if re.fullmatch(r'(19|20)[0-9]{2}', written) and ONLINE.search(before) and not UNIT_AFTER.match(after) \
            and (not re.search(r'[(\[]\s*online\s+$', before) or CLOSED.match(after) or CLOSED_WITH_TEXT.match(after)):
        return 'publication year'
    if re.fullmatch(r'(19|20)[0-9]{2}', written) and not UNIT_AFTER.match(after) and (
            (ONLINE_IN_CITATION.search(before) and (CLOSED.match(after) or CLOSED_WITH_TEXT.match(after)))
            or PUBLISHED_ONLINE.search(before)):
        return 'publication year'
    for reason, preceding, shape, following in NAMES:
        if preceding.search(before) and (shape is None or shape.fullmatch(written)) \
                and (following is None or not following.match(after)):
            if reason == 'publication year' and not _cited(before, written, after, works):
                continue
            return reason
    return None


def _anchor(envelope: Record | None, start: int, end: int, origins: Record | None = None) -> Record | None:
    """The envelope value whose span covers the number, with its role and where the builder took it from."""
    if not envelope:
        return None
    assertion = envelope.get('assertion') or {}
    for path, found in _stated_parts(envelope):
        span = found.get('span')
        if isinstance(span, dict) and type(span.get('start')) is int and type(span.get('end')) is int \
                and span['start'] <= start and end <= span['end']:
            value = assertion.get('value') if isinstance(assertion.get('value'), dict) else {}
            precision = assertion.get('uncertainty') if isinstance(assertion.get('uncertainty'), dict) else {}
            return {'path': path, 'decimal': found['decimal'], 'span': span, 'relation': assertion.get('relation'),
                    'value_type': value.get('type'), 'uncertainty_kind': precision.get('kind'),
                    'origin': (origins or {}).get(path)}
    return None


def passage_texts(workspace: Path, view: Record | None = None, unreadable: list[Record] | None = None) -> dict[str, Record]:
    """Every source passage of the run by ID: those the research view holds, which is where a sealed run keeps them,
    then those in the workspace's passage files. A passage line that is not a passage with an ID and text is listed in
    `unreadable` by file and line."""
    found = {}
    answer = view.get('answer') if isinstance(view, dict) and isinstance(view.get('answer'), dict) else {}
    passages = answer.get('passages')
    for row in passages if isinstance(passages, list) else []:
        if isinstance(row, dict) and isinstance(row.get('id'), str) and isinstance(row.get('text'), str):
            found[row['id']] = {'id': row['id'], 'reference_id': row.get('reference_id'), 'page': row.get('page'),
                                'text': row['text']}
    for path in sorted(Path(workspace, 'passages').glob('*.jsonl')):
        for number, raw in enumerate(path.read_bytes().splitlines(), 1):
            if not raw.strip():
                continue
            try:
                row = json.loads(raw.decode('utf-8'))
            except ValueError:
                row = None
            if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not isinstance(row.get('text'), str):
                if unreadable is not None:
                    unreadable.append({'file': path.name, 'line': number})
                continue
            if row['id'] not in found:
                found[row['id']] = {'id': row['id'], 'reference_id': row.get('reference_id'), 'page': row.get('page'),
                                    'text': row['text']}
    return found


def _passages(claim: Record, texts: dict[str, Record], anchor: Record | None) -> list[Record]:
    """The claim's source passages, each with the result and field it was read for, the anchoring value's first."""
    rows = []
    for result_id, fields in (claim.get('passages') or {}).items():
        for field, held in fields.items():
            for passage_id in held.get('passage_ids') or []:
                text = texts.get(passage_id)
                rows.append({'id': passage_id, 'study_result_id': result_id, 'field': field,
                             'text': text['text'] if text else None, 'page': text['page'] if text else None,
                             'found': text is not None})
    if anchor is not None:
        part = 'outcome_result/precision/' if anchor['path'].startswith('/assertion/uncertainty') else 'outcome_result/'
        rows.sort(key=lambda r: not r['field'].startswith(part))
    return rows


def form(row: Record) -> Record:
    """What the scorer reads for one row, the form a person fills in without the Values verdict: the statement with
    the number marked, the envelope value that anchors it, the scope, the design and the source passages."""
    statement, number = row['statement'], row['number']
    marked = statement[:number['start']] + '\u27e6' + statement[number['start']:number['end']] + '\u27e7' + statement[number['end']:]
    anchor = row['anchor']
    return {'row': row['id'], 'claim_id': row['claim_id'], 'statement': marked, 'number': number['text'],
            'envelope_value': None if anchor is None else {k: anchor[k] for k in ('decimal', 'path', 'relation',
                                                                                  'value_type', 'uncertainty_kind')},
            'scope': row['scope'], 'design': row.get('design'), 'passages': [{'id': p['id'], 'field': p['field'], 'page': p['page'], 'text': p['text']}
                                                for p in row['passages'] if p['found']]}


def contribution_ids(export: Record) -> dict[str, str]:
    """Canary's claim ID for each claim ID the Resolvent contribution uses."""
    mapped = ((export.get('method_metadata') or {}).get('id_map') or {}).get('claims') or {}
    return {local: canary for canary, local in mapped.items()}


def join(envelopes: Record, workspace: Path, setup: Record | None, export: Export = None,
         view: Record | None = None) -> Record:
    """One row per number in each claim, joined with the Values verdicts. A verdict that names no row is listed. The
    Resolvent export, or a callable returning it, is read only when the verdicts name the contribution's claim IDs."""
    unreadable: list[Record] = []
    texts = passage_texts(workspace, view, unreadable)
    verdicts: dict[tuple, Record] = {}
    unmatched = []
    mapping = None
    if setup and setup['claim_ids'] == 'contribution':
        mapping = contribution_ids((export() if callable(export) else export) or {})
    for verdict in (setup or {}).get('verdicts', []):
        claim = verdict['claim_id'] if mapping is None else mapping.get(verdict['claim_id'])
        if claim is None:
            unmatched.append(dict(verdict, reason='The contribution names no such claim.'))
            continue
        verdicts[(claim, verdict['number'], verdict['occurrence'])] = verdict
    rows, shared, dropped = [], [], []
    works = cited_works(view)
    for claim in envelopes.get('claims', []):
        if claim.get('claim_occurrence') is not None:
            shared.append({'claim_id': claim['claim_id'], 'claim_occurrence': claim['claim_occurrence'],
                           'reason': 'Several claims share this ID, so a score or verdict cannot name one of them.'})
            continue
        statement = claim.get('statement') if isinstance(claim.get('statement'), str) else ''
        for number in numbers(statement):
            verdict = verdicts.pop((claim['claim_id'], number['text'], number['occurrence']), None)
            reason = name_number(statement, number['start'], number['end'], works)
            if reason is not None:
                cites = cited_reference(statement[:number['start']], number['text'], works) \
                    if reason == 'publication year' else None
                dropped.append({'id': f"{claim['claim_id']}/{number['text']}/{number['occurrence']}",
                                'claim_id': claim['claim_id'], 'number': number, 'reason': reason,
                                'context': statement[max(0, number['start'] - 30):number['end'] + 15],
                                'values': verdict['verdict'] if verdict else None, **({'cites': cites} if cites else {})})
                continue
            anchor = _anchor(claim.get('envelope'), number['start'], number['end'], claim.get('origins'))
            envelope = claim.get('envelope') or {}
            scope = envelope.get('scope') if isinstance(envelope.get('scope'), dict) else {}
            row = {'id': f"{claim['claim_id']}/{number['text']}/{number['occurrence']}", 'claim_id': claim['claim_id'],
                   'statement': statement, 'number': number, 'anchor': anchor,
                   'scope': {'observed': scope.get('observed'), 'asserted': scope.get('asserted')} if anchor else None,
                   'design': claim.get('design') if anchor and isinstance(claim.get('design'), dict) else None,
                   'passages': _passages(claim, texts, anchor), 'values': verdict['verdict'] if verdict else None}
            row['disagree'] = (anchor is not None) != (row['values'] == 'pass')
            rows.append(row)
    unmatched.extend(dict(v, reason='The claim writes no such number.') for v in verdicts.values())
    return {'rows': rows, 'unmatched_verdicts': unmatched, 'claims_sharing_id': shared, 'dropped': dropped,
            'unreadable_passages': unreadable}


def _agreeing(rows: list[Record]) -> dict[str, list[str]]:
    return {group: sorted(r['id'] for r in rows
                          if not r['disagree'] and (r['anchor'] is not None) == (group == 'anchored'))
            for group in ('anchored', 'unanchored')}


def sample(rows: list[Record], seed: int) -> list[str]:
    """The rows to score: every disagreeing row, a tenth of the agreeing rows an envelope anchors and a tenth of the
    agreeing rows none anchors, each rounded up and drawn with the seed."""
    drawn = [i for ids in _agreeing(rows).values() if ids
             for i in random.Random(seed).sample(ids, math.ceil(len(ids) * SAMPLE))]
    return sorted([r['id'] for r in rows if r['disagree']] + drawn)


def _envelope_error(row: Record, score: Record) -> bool:
    return row['anchor'] is not None and (score['value'] == 'wrong' or score['role'] == 'wrong'
                                          or score['scope'] == 'strengthened' or score['invented'])


def _values_error(row: Record, score: Record) -> bool:
    return row['values'] == 'pass' and (score['value'] == 'wrong' or score['invented'])


def _rate(count: Fraction, total: int) -> Record:
    exact = count / total if total else Fraction(0)
    return {'count': str(count), 'rate': str(exact), 'percent': f'{float(exact) * 100:.2f}'}


def _scorers(drawn: list[str], scorers: dict[str, Record]) -> Record:
    """Who scored the drawn rows: how many a person scored and how many software did, the models, and which of the two
    scored them all, or mixed."""
    kinds = [scorers[i]['kind'] for i in drawn if i in scorers]
    people, software = kinds.count('person'), kinds.count('software')
    models = sorted({scorers[i]['name'] for i in drawn if i in scorers and scorers[i]['kind'] == 'software'})
    whole = 'software' if software and not people else 'person' if people and not software else \
        'mixed' if people else 'nobody'
    label = {'software': 'scored by software', 'mixed': 'partly scored by software', 'person': 'scored by a person',
             'nobody': 'not scored'}[whole]
    return {'by': whole, 'label': label, 'person': people, 'software': software, 'models': models}


def result(rows: list[Record], scored: dict[str, Record], drawn: list[str], setup: Record, edition: Record,
           scorers: dict[str, Record] | None = None, latest_edition: int | None = None,
           review: Record | None = None) -> Record:
    """The estimated error counts and whether the envelopes pass, judged on the numbers they anchor. Both error counts
    take only anchored rows, so the envelopes and the Values check answer for the same numbers, and the margin is 1%
    of the anchored numbers. Coverage, the anchored numbers beside those Values covers, is reported and is no check.
    A pass retires the Values check for the anchored numbers only; it keeps running on the rest. The agreeing rows
    count by the share drawn of their own group, the anchored or the unanchored. A row scored invented counts against
    the envelopes under `invented` only when an envelope anchors it; one no envelope carries is listed under `unanchored_invented`, as the Values check's concern,
    and the Values check's errors on unanchored numbers are reported under `values_check` and judge nothing."""
    weights = {group: Fraction(len(ids), sum(1 for i in ids if i in drawn)) if ids else Fraction(0)
               for group, ids in _agreeing(rows).items()}
    by_id = {r['id']: r for r in rows}
    envelope_errors, values_errors, values_errors_elsewhere = Fraction(0), Fraction(0), Fraction(0)
    confirmed, invented, strengthened, unanchored_invented = [], [], [], []
    for row_id in drawn:
        score = scored.get(row_id)
        if score is None:
            continue
        row = by_id[row_id]
        share = Fraction(1) if row['disagree'] else weights['anchored' if row['anchor'] is not None else 'unanchored']
        if _envelope_error(row, score):
            envelope_errors += share
            confirmed.append(row_id)
        if _values_error(row, score):
            if row['anchor'] is not None:
                values_errors += share
            else:
                values_errors_elsewhere += share
        if score['invented']:
            (invented if row['anchor'] is not None else unanchored_invented).append(row_id)
        if score['scope'] == 'strengthened':
            strengthened.append(row_id)
    total = len(rows)
    anchored = sum(r['anchor'] is not None for r in rows)
    covered = sum(r['values'] in ('pass', 'fail') for r in rows)
    unscored = [i for i in drawn if i not in scored]
    current = edition.get('sha256') == setup['edition_sha256'] and (latest_edition is None or latest_edition <= setup['edition_number'])
    checks = {'errors_within_margin': envelope_errors <= values_errors + MARGIN * anchored,
              'no_number_invented': not invented, 'no_scope_strengthened': not strengthened}
    waiting = review is not None and review['state'] != 'complete'
    outcome = ('edition_changed' if not current else 'incomplete' if unscored or waiting else
               'pass' if all(checks.values()) else 'fail')
    origins = {origin: sum(1 for r in rows if (r['anchor'] or {}).get('origin') == origin) for origin in (FIELD, CLAIM, TEXT)}
    return {'outcome': outcome, 'checks': checks, 'numbers': total, 'anchored': anchored, 'anchored_by_origin': origins,
            'values_covered': covered,
            'envelope_errors': _rate(envelope_errors, anchored), 'values_errors': _rate(values_errors, anchored),
            'margin': str(MARGIN * anchored), 'agreeing_weights': {group: str(w) for group, w in weights.items()},
            'unscored': unscored,
            'values_check': {'retired_for': anchored if outcome == 'pass' else 0,
                             'kept_for': total - anchored if outcome == 'pass' else total,
                             'errors_on_unanchored': _rate(values_errors_elsewhere, total - anchored)},
            'confirmed_envelope_errors': confirmed, 'invented': invented, 'unanchored_invented': unanchored_invented,
            'strengthened': strengthened,
            'scored_by': _scorers(drawn, scorers or {}), 'review': review}


def read(envelopes: Record, workspace: Path, entries: list[Record], export: Export = None,
         view: Record | None = None, research_model: str | None = None) -> Record:
    """The measurement of a run: its setup, rows, sample, scores and result, or why it has not started. Under a setup
    that names a scorer, every row is scored, software proposals count only from that scorer, and the review plan says
    which rows a person reviews; `research_model` is the model that researched the run, which the scorer must not be."""
    from .assessments import _subjects
    from .claim_envelopes import _standing, retired, successors
    rows_of, unreadable = _subjects(entries, 'measurement:')
    successor = successors(entries)

    def standing_in(history: list[Record], software: bool) -> Record | None:
        found = _standing(history, entries) or [
            r for r in history if software and r['decision']['status'] == 'proposed' and not retired(r, successor)
            and (r['decision'].get('proposed_by') or {}).get('kind') == 'software'
            and (scorer is None or by_scorer(r['decision']['proposed_by'], scorer))]
        return found[-1] if found else None

    scorer: Record | None = None

    def conflicting(subject: str, history: list[Record]) -> None:
        several = _standing(history, entries)
        if len(several) > 1:
            conflicts.append({'subject_id': subject, 'entry_ids': [r['id'] for r in several]})

    conflicts: list[Record] = []
    conflicting(SETUP, [r for r in rows_of if r['subject'] == SETUP])
    setup_row = standing_in([r for r in rows_of if r['subject'] == SETUP], False)
    edition = envelopes.get('edition') or {}
    open_setups = [r for r in rows_of if r['subject'] == SETUP and r['decision']['status'] == 'proposed'
                   and not retired(r, successor)]
    proposed = {'entry_id': open_setups[-1]['id'], 'decision': open_setups[-1]['decision']} if open_setups else None
    if setup_row is None:
        return {'state': 'not_started', 'edition': edition, 'proposed_setup': proposed, 'unreadable_decisions': unreadable,
                'standing_conflicts': conflicts, 'built': envelopes.get('built'),
                'reason': 'No measurement:setup decision records the Values verdicts, the seed and the edition.'}
    setup = setup_row['decision']['measurement']
    scorer = setup.get('scorer')
    scorer_problem = None
    if scorer and research_model and scorer['research_model'].strip().casefold() != research_model.strip().casefold():
        scorer_problem = (f"The setup names {scorer['research_model']} as the research model, but {research_model} "
                          'researched this run; record a new setup.')
    joined = join(envelopes, Path(workspace), setup, export, view)
    drawn = sorted(r['id'] for r in joined['rows']) if scorer else sample(joined['rows'], setup['seed'])
    anchored = {r['id']: r['anchor'] is not None for r in joined['rows']}
    listed = set()

    def fits(row_id: str, row: Record) -> bool:
        body = row['decision']['measurement']
        none = (body['role'] == 'no_envelope_value', body['scope'] == 'no_envelope_value')
        if row_id not in anchored or not (any(none) if anchored[row_id] else not all(none)):
            return True
        if row['id'] not in listed:
            listed.add(row['id'])
            unreadable.append({'entry_id': row['id'], 'subject_id': 'measurement:' + row_id,
                               'problem': 'The score says the row has an envelope value when it has none, or none '
                                          'when it has one.'})
        return False

    held, proposals, decided_rows = {}, {}, {}
    not_measured = {row['id']: 'dropped as ' + row['reason'] for row in joined['dropped']}
    shared_ids = {row['claim_id'] for row in joined['claims_sharing_id']}
    for r in rows_of:
        row_id = r['subject'].removeprefix('measurement:')
        if (r['subject'] != SETUP and row_id not in anchored
                and r['decision']['measurement'].get('edition_sha256') == setup['edition_sha256']):
            unreadable.append({'entry_id': r['id'], 'subject_id': r['subject'], 'problem': (
                f'The score names a number that is not measured: it is {not_measured[row_id]}.'
                if row_id in not_measured else 'The score names a claim whose ID several claims share.'
                if row_id.split('/', 1)[0] in shared_ids else 'The score names no number the claims write.')})
    for subject in dict.fromkeys(r['subject'] for r in rows_of if r['subject'] != SETUP):
        row_id = subject.removeprefix('measurement:')
        history = [r for r in rows_of if r['subject'] == subject
                   and r['decision']['measurement'].get('edition_sha256') == setup['edition_sha256']]
        conflicting(subject, history)
        if row_id not in anchored:
            continue
        if not scorer:
            found = standing_in(history, True)
            if found is not None and fits(row_id, found):
                held[row_id] = found
            continue
        for r in history:
            proposer = r['decision'].get('proposed_by') or {}
            if (r['decision']['status'] == 'proposed' and proposer.get('kind') == 'software'
                    and not by_scorer(proposer, scorer)):
                unreadable.append({'entry_id': r['id'], 'subject_id': subject,
                                   'problem': 'Proposed by software the setup does not name as its scorer, so it '
                                              'does not count.'})
        pin = None
        if scorer_problem is None:
            pin = next((r for r in history if r['decision']['status'] == 'proposed'
                        and by_scorer(r['decision'].get('proposed_by'), scorer) and fits(row_id, r)), None)
        if pin is not None:
            proposals[row_id] = pin
        people = [r for r in _standing(history, entries) if fits(row_id, r)]
        if people:
            held[row_id] = people[-1]
        elif pin is not None and not retired(pin, successor):
            held[row_id] = pin
        after = [r for r in people if pin is not None and history.index(r) > history.index(pin)]
        if after:
            decided_rows[row_id] = after[-1]
    scored = {row_id: row['decision']['measurement'] for row_id, row in held.items()}
    scorers = {row_id: row['decision']['decided_by'] or row['decision']['proposed_by'] for row_id, row in held.items()}
    review = None
    if scorer:
        decided = {i: row['decision']['measurement'] for i, row in decided_rows.items()}
        rejected = frozenset(i for i, pin in proposals.items() if i not in decided_rows
                             and (successor.get(pin['id']) or {}).get('decision', {}).get('status') == 'rejected')
        review = dict(review_plan(sorted(anchored), {i: r['decision']['measurement'] for i, r in proposals.items()},
                                  decided, setup['seed'], rejected), scorer=scorer, problem=scorer_problem)
        reviewing = {**{i: 'rejected' for i in review['rejected']},
                     **({i: 'escalated' for i in anchored if i in proposals and i not in review['flagged']
                         and i not in review['sampled']} if review['escalated'] else {}),
                     **{i: 'sampled' for i in review['sampled']}, **{i: 'flagged' for i in review['flagged']}}
    for row in joined['rows']:
        row['sampled'] = row['id'] in drawn
        row['score'] = scored.get(row['id'])
        row['scored_by'] = scorers.get(row['id'])
        row['score_entry'] = held[row['id']]['id'] if row['id'] in held else None
        if scorer:
            own = proposals.get(row['id'])
            row['scorer_score'] = None if own is None else {'entry_id': own['id'], 'measurement': own['decision']['measurement'],
                                                            'proposed_by': own['decision']['proposed_by'],
                                                            'reason': own['decision']['reason']}
            row['review'] = reviewing.get(row['id'])
            row['reviewed'] = row['id'] in decided
            row['rejected'] = row['id'] in review['rejected']
            row['changed'] = row['id'] in review['changed']
    return {'state': 'started', 'setup_entry': setup_row['id'], 'seed': setup['seed'], 'proposed_setup': proposed,
            'standing_conflicts': conflicts, 'built': envelopes.get('built'),
            'scored_edition': {'number': setup['edition_number'], 'sha256': setup['edition_sha256']}, 'edition': edition,
            'rows': joined['rows'], 'unmatched_verdicts': joined['unmatched_verdicts'],
            'claims_sharing_id': joined['claims_sharing_id'], 'dropped': joined['dropped'], 'sample': drawn,
            'unreadable_decisions': unreadable, 'unreadable_passages': joined['unreadable_passages'],
            'scorer': scorer,
            'result': result(joined['rows'], scored, drawn, setup, edition, scorers,
                             (envelopes.get('built') or {}).get('latest_edition'), review)}
