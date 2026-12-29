"""The numbers a claim states about its groups, its test and the doses, durations, ages and sample sizes of its scope.

Each is taken from the study result's recorded fields first: a group's role, events, total, proportion, mean, SD and
size, and the result's quantities (#420). The text reader stays as the fallback for a result that does not record a
number, such as one saved before the protocol recorded them, and for a p-value, which the protocol keeps in text: it
reads the number from the claim's words and keeps it only when the study result checks it. A number the reader finds
that disagrees with a recorded field is listed as an issue and never preferred."""
from decimal import Decimal, localcontext
import json
import math
import re
from fractions import Fraction
from typing import Any

from .study_worth import field_key, same_start

Record = dict[str, Any]
FIELD = 'result_field'
TEXT = 'text_checked'
CLAIM = 'claim_field'
NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
DASH = re.escape('-\u2013\u2212')
UNCHECKED = 'Read from the statement, but the study result does not hold it, so it is not sent.'
NO_SINGLE_RESULT = ('Read from the statement, but the claim rests on no single study result to check it against, so '
                    'it is not sent.')
NO_ROLE = "The group's description matches neither the result's intervention nor its comparator text exactly."
ROLE_UNREPORTED = 'The study does not say which group is the intervention and which the comparator.'



def _unstated(state: str, note: str) -> Record:
    return {'state': state, 'note': note}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _text(field: Any) -> str | None:
    if isinstance(field, dict):
        field = field.get('value')
    if isinstance(field, bool):
        return None
    if isinstance(field, int):
        return str(field)
    if isinstance(field, float):
        return float_text(field)
    return field if isinstance(field, str) else None


def float_text(value: float) -> str | None:
    """A number recorded as a JSON float as plain decimal text: the shortest decimal that reads back as the same float,
    with no exponent and no trailing zeros, as in 3 for 3.0 and 0.00001 for 1e-05; None when it is not finite."""
    if not math.isfinite(value):
        return None
    text = format(Decimal(repr(value)), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _fraction(text: Any) -> Fraction | None:
    written = str(text).strip()
    if ',' in written and not re.fullmatch(r'[-\u2212]?\d{1,3}(?:,\d{3})+(?:\.\d+)?', written):
        return None
    try:
        return Fraction(written.replace(',', '').replace('\u2212', '-'))
    except (ValueError, ZeroDivisionError, TypeError):
        return None


DECIMAL_LENGTH = 40


def decimal(text: str) -> str | None:
    """A number as written, as 1.6 decimal text, or None when it has no such form or is longer than 1.6 allows, sign
    included. A comma is read only as a thousands separator, so a decimal comma such as 1,5 has no such form."""
    if ',' in text and not re.fullmatch(r'\d{1,3}(?:,\d{3})+(?:\.\d+)?', text):
        return None
    found = text.replace(',', '')
    if found.startswith('.'):
        found = '0' + found
    return found if re.fullmatch(r'(0|[1-9][0-9]*)(\.[0-9]+)?', found) and len(found) <= DECIMAL_LENGTH else None


SUPERSCRIPT = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-')
MANTISSA = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
POWER_OF_TEN = (r'(?:\s*[x×·*]\s*10\s*(?:\^\s*([+\-−]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))|[eE]([+\-−]?\d+))')
POWER = re.compile(rf'([+\-−–]?)({MANTISSA}){POWER_OF_TEN}')


EXPONENT_LIMIT = 1000


def power_value(text: str) -> Fraction | None:
    """The exact signed value of a number written with a power of ten, as in 5 × 10^9, 1,000 x 10^6, 5×10⁹, 5e9 or
    −1.5 × 10^-3, or None, also for an exponent beyond a thousand, which no measured value has."""
    found = POWER.fullmatch(text.strip())
    if found is None:
        return None
    exponent = int((found.group(3) or (found.group(4) or '').translate(SUPERSCRIPT) or found.group(5)).replace('−', '-'))
    if abs(exponent) > EXPONENT_LIMIT:
        return None
    value = Fraction(found.group(2).replace(',', '')) * Fraction(10) ** exponent
    return -value if found.group(1) in ('-', '−', '–') else value


def exact_decimal(value: Fraction) -> str | None:
    """A non-negative exact value as 1.6 decimal text, or None when it has no finite decimal form."""
    denominator = value.denominator
    for prime in (2, 5):
        while denominator % prime == 0:
            denominator //= prime
    if value < 0 or denominator != 1:
        return None
    with localcontext() as context:
        context.prec = 200
        text = format(Decimal(value.numerator) / Decimal(value.denominator), 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return decimal(text)


def digits_of(written: str) -> str:
    """A plain number's digits, with the zero a bare decimal point leaves out, as in .03."""
    stripped = written.strip().lstrip('+-−–')
    return re.sub(r'\D', '', '0' + stripped if stripped.startswith('.') else stripped)


def _number(statement: str, start: int, end: int) -> Record:
    written = statement[start:end]
    found = {'decimal': decimal(written)}
    if found['decimal'] is not None and digits_of(written) == re.sub(r'\D', '', found['decimal']):
        found['span'] = {'start': start, 'end': end, 'text': written}
    return found


def places(statement: str, value: str, after: str = '') -> list[re.Match]:
    """Each place the statement writes `value` as a whole number, followed by `after`, with or without thousands
    separators, with or without zeros after its last digit, as 995.20 writes 995.2 and 95.0 writes 95, and with or
    without the zero before its decimal point, as .046 writes 0.046."""
    whole, dot, fraction = value.partition('.')
    zeros = '0*' if dot else r'(?:\.0+)?'
    forms = [re.escape(value) + zeros]
    if whole.isdigit() and len(whole) > 3:
        forms.append(re.escape(f'{int(whole):,}' + dot + fraction) + zeros)
    if whole == '0' and dot:
        forms.append(re.escape(dot + fraction) + zeros)
    return list(re.finditer(rf'(?<![0-9.,{DASH}^])({"|".join(forms)}){after}(?![0-9]|[.,][0-9])', statement))


def _stated(statement: str, value: str | None, after: str = '', outcomes: frozenset[int] = frozenset(),
            reserved: frozenset[int] = frozenset()) -> Record | None:
    """The number `value` where the statement writes it, outside scope quantities (except positions in outcomes), p-values
    and, unless `after` asks for one, its confidence levels, a negative one with its minus sign: with its span when
    written once, without when written more than once, or None when not written."""
    held = _held(statement, after)
    if value is not None and value.startswith('-') and decimal(value[1:]) is not None:
        zeros = '0*' if '.' in value else ''
        signed = [m for m in re.finditer(rf'(?<![0-9.,])(?<![0-9]\s)([-\u2212]{re.escape(value[1:])}{zeros}){after}(?![0-9]|[.,][0-9])',
                                         statement) if not any(start <= m.start(1) and m.end(1) <= end for start, end in held)]
        if len(signed) == 1:
            start, end = signed[0].start(1), signed[0].end(1)
            return {'decimal': value, 'span': {'start': start, 'end': end, 'text': statement[start:end]}}
        return {'decimal': value} if signed else None
    if value is None or decimal(value) is None:
        return None
    taken = [(n['span']['start'], n['span']['end']) for row in quantities(statement, spans=True)
             for n in (row.get('value'), row.get('low'), row.get('high')) if isinstance(n, dict) and 'span' in n
             and n['span']['start'] not in outcomes] + held
    found = [m for m in places(statement, value, after)
             if m.start(1) not in reserved and not any(start <= m.start(1) and m.end(1) <= end for start, end in taken)]
    if not found:
        return None
    if len(found) == 1:
        return dict(_number(statement, found[0].start(1), found[0].end(1)), decimal=decimal(value))
    return {'decimal': decimal(value)}


def _held(statement: str, after: str) -> list[tuple[int, int]]:
    """Where the statement writes a p-value's number and, unless `after` is the confidence level's own pattern, a
    confidence level's number: digits another recorded number must not be tied to."""
    held = [(m.start(2), m.end(2)) for m in TEST.finditer(statement)]
    if after != LEVEL:
        held += [(m.start(1), m.end(1)) for m in re.finditer(rf'(?<![0-9.,])(\d+(?:\.\d+)?){LEVEL}', statement)]
    return held


def roles(result: Record, study: Record | None) -> dict[str, str | None]:
    """Each group's role, where its description is exactly the result's intervention or comparator text."""
    fields = result.get('fields') or {}
    intervention, comparator = _text(fields.get('intervention')), _text(fields.get('comparator'))
    found = {}
    for group in _list((study or {}).get('groups')):
        if not isinstance(group, dict):
            continue
        described = _text(group.get('description'))
        role = None
        if described is not None and described == intervention and described != comparator:
            role = 'intervention'
        elif described is not None and described == comparator and described != intervention:
            role = 'comparator'
        if isinstance(group.get('id'), str):
            found[group['id']] = role
    return found


def _half_up(value: Fraction, places_after: int) -> Fraction:
    """`value`, a share that is never negative, rounded to `places_after` decimal places with halves rounded up, as
    papers round percentages."""
    scale = Fraction(10) ** places_after
    return Fraction(math.floor(value * scale + Fraction(1, 2))) / scale


def rounded_share(statement: str, events: str | None, total: str | None) -> Record | None:
    """The one percentage the statement writes, outside its p-values and confidence levels, that a group's recorded
    events over its recorded total give when rounded half up to the decimal places written, as 16.8% for 20/119; None
    when the counts are not counts or no place, or more than one, matches."""
    counts, size = _fraction(events), _fraction(total)
    if counts is None or not size or counts.denominator != 1 or size.denominator != 1 or not 0 <= counts <= size:
        return None
    held = _held(statement, '')
    found = []
    for match in re.finditer(rf'(?<![0-9.,{DASH}])({NUMBER})\s*%', statement):
        if any(start <= match.start(1) and match.end(1) <= end for start, end in held):
            continue
        written = match.group(1).replace(',', '')
        if _half_up(counts * 100 / size, len(written.partition('.')[2])) == Fraction(written):
            found.append(match)
    return _number(statement, found[0].start(1), found[0].end(1)) if len(found) == 1 else None


def _events(statement: str, proportion: str, total: str) -> tuple[str | None, list[re.Match]]:
    """The event count the statement writes over `total` that gives `proportion` percent of it, rounded as the
    proportion is written, and each place it writes that count over the total. Several counts can round to one
    proportion, so the count is the one the statement writes; None when it writes none or more than one."""
    share, size = _fraction(proportion), _fraction(total)
    if share is None or size is None or size <= 0 or size.denominator != 1 or decimal(total) is None:
        return None, []
    places_after = len(proportion.split('.')[1]) if '.' in proportion else 0
    written: dict[str, list[re.Match]] = {}
    for match in re.finditer(rf'(?<![0-9.,{DASH}^])([0-9]+)\s*/\s*({re.escape(total)})(?![0-9]|[.,][0-9])', statement):
        count = decimal(match.group(1))
        if count is not None and Fraction(count) <= size and _half_up(Fraction(count) * 100 / size, places_after) == share:
            written.setdefault(count, []).append(match)
    if len(written) != 1:
        return None, []
    [(count, found)] = written.items()
    return count, found


def _recorded(field: Any, *, signed: bool = False) -> str | None:
    """A recorded number's exact decimal text, or None when the field holds no plain decimal; a `signed` one, such
    as a mean change, may be negative."""
    found = _text(field)
    if found is None:
        return None
    found = found.strip()
    if signed and found[:1] in ('-', '\u2212'):
        magnitude = decimal(found[1:])
        if magnitude is None or _fraction(magnitude) == 0:
            return magnitude
        return '-' + magnitude if len(magnitude) < DECIMAL_LENGTH else None
    return decimal(found)


def _kind(recorded: Record, rows: list[Record], unit: str | None) -> str | None:
    if recorded.get('outcome_kind') in ('binary', 'continuous'):
        return recorded['outcome_kind']
    if any(_text(g.get('events')) is not None for g in rows):
        return 'binary'
    if any(_text(g.get('standard_deviation')) is not None for g in rows):
        return 'continuous'
    return 'binary' if unit == '%' else None


def _role(row: Record, matched: str | None, issues: list[Record], result: Record) -> Any:
    """The group's recorded role; for a result that records none, the role its description matches; else unstated."""
    recorded = row.get('role')
    if recorded in ('intervention', 'comparator'):
        if matched is not None and matched != recorded:
            issues.append({'kind': 'text_disagrees_with_field', 'where': 'role', 'study_result_id': result.get('id'),
                           'group_id': row.get('group_id'), 'field': recorded, 'text': matched})
        return recorded
    if recorded == 'unstated':
        return _unstated('unreported', ROLE_UNREPORTED)
    return matched if matched else _unstated('unknown', NO_ROLE)


PAIR = re.compile(rf'(?<![0-9.,{DASH}^])((?:\d{{1,3}}(?:,\d{{3}})+|\d+))\s*(?:/|of|out of)\s*((?:\d{{1,3}}(?:,\d{{3}})+|\d+))'
                  rf'(?![0-9]|[.,][0-9])'
                  rf'(?:\s*\(\s*({NUMBER})\s*%)?')
LEADING = re.compile(rf'(?<![0-9.,{DASH}^])({NUMBER})\s*%\s*\(\s*$')


def _leading(statement: str, start: int) -> str | None:
    """The percentage written just before a count in parentheses, as in 77.1% (27/35), or None; the caller takes it
    only when the parentheses close after the count, so a difference such as 18.3% (27/35 vs 20/34) is not a share."""
    found = LEADING.search(statement[:start])
    return found.group(1) if found else None


SPREAD = re.compile(rf'(?:(?<![0-9.,^])(?<![0-9]\s)([-\u2212])|(?<![0-9.,{DASH}^]))({NUMBER})'
                    rf'\s*(?:\(\s*SD\s*[=:]?\s*|±\s*)({NUMBER})(?:\s*[,;]?\s*n\s*=\s*({NUMBER}))?')


def _same(written: str | None, recorded: str | None) -> bool:
    return written is not None and recorded is not None and _fraction(written.replace(',', '')) == _fraction(recorded)


def _percentages(recorded: str | None, unit: str | None) -> list[tuple[Fraction, int]]:
    """A recorded proportion as percentages with the decimal places it is exact to: as recorded when its unit is a
    percentage, and also as a fraction of one times a hundred when its unit does not say and it is at most one, whose
    places may be negative, as 0.8 is exact to tens of percent."""
    value = _fraction(recorded)
    if value is None or value < 0:
        return []
    places = len(str(recorded).partition('.')[2])
    found = [(value, places)]
    if _unit_word(unit) not in PERCENT_UNITS and value <= 1:
        found.append((value * 100, places - 2))
    return found


PERCENT_UNITS = ('%', 'percent', 'percentage')
SHARE_UNITS = (*PERCENT_UNITS, '', 'proportion', 'fraction', 'risk')


def _unit_word(unit: str | None) -> str:
    return unit.strip().casefold() if isinstance(unit, str) else ''


def _agree(written: Fraction, written_places: int, recorded: Fraction, recorded_places: int) -> bool:
    """Whether two shares agree once the more exact is rounded half up to the places of the other."""
    if written_places >= recorded_places:
        return _half_up(written, recorded_places) == recorded
    return _half_up(recorded, written_places) == written


def proportion_disagrees(events: str | None, total: str | None, proportion: str | None, unit: str | None) -> bool:
    """Whether a binary group's recorded proportion is one its own events over its total cannot give, at the places it
    is recorded to, read as a percentage or, when its unit does not say, as a fraction of one. Only a result whose unit
    is a share, or none, is compared, so a rate per person-years or a count is not. Counts that cannot be counts are
    listed on their own, so they are not compared."""
    if _unit_word(unit) not in SHARE_UNITS:
        return False
    readings = _percentages(proportion, unit)
    counts, size = _fraction(events), _fraction(total)
    if not readings or counts is None or not size or counts.denominator != 1 or size.denominator != 1 \
            or not 0 <= counts <= size:
        return False
    return not any(_half_up(counts * 100 / size, places) == share for share, places in readings)


def _same_share(written: str | None, recorded: str | None, unit: str | None = None) -> bool:
    """Whether a written percentage is the recorded proportion, the more exact of the two rounded half up to the places
    of the other."""
    share = _fraction((written or '').replace(',', ''))
    if share is None:
        return False
    places_after = len(written.split('.')[1]) if '.' in written else 0
    return any(_agree(share, places_after, value, places) for value, places in _percentages(recorded, unit))


def _disagreements(statement: str, result: Record, row: Record, recorded: dict[str, str | None], issues: list[Record],
                   siblings: list[dict[str, str | None]], *, held: Record | None = None, unit: str | None = None) -> None:
    """List each number the statement writes for this group that differs from its recorded field. A written group is
    this group's when numbers that name one group match it and no other group: its count, its total with its
    percentage, or a count over its total that gives its recorded proportion, for a binary group; its mean, or its SD
    with its size, for a continuous one. A shared total or SD alone
    names no group, so another outcome's counts or a baseline figure over the same total are never compared. When
    several written groups are this group's, the one that matches it exactly is compared, or none."""
    where = {'study_result_id': result.get('id'), 'group_id': row.get('group_id')}
    same = {'proportion': lambda text, record: _same_share(text, record, unit)}

    def matches(name: str, text: str | None, record: dict[str, str | None]) -> bool:
        return same.get(name, _same)(text, record.get(name))

    def implied(written: dict[str, str | None], record: dict[str, str | None]) -> bool:
        count = _fraction((written.get('events') or '').replace(',', ''))
        total = _fraction((written.get('total') or '').replace(',', ''))
        if count is None or not total or not _same(written['total'], record.get('total')):
            return False
        return any(_half_up(count * 100 / total, places) == value
                   for value, places in _percentages(record.get('proportion'), unit))

    def names(written: dict[str, str | None], record: dict[str, str | None], keys: list[tuple[str, ...]]) -> bool:
        return any(implied(written, record) if key == ('implied',) else
                   all(written.get(k) is not None and matches(k, written[k], record) for k in key) for key in keys)

    def compare(found: list[dict[str, str | None]], keys: list[tuple[str, ...]]) -> None:
        mine = [w for w in found if names(w, recorded, keys) and not any(names(w, s, keys) for s in siblings)]
        exact = [w for w in mine if all(text is None or matches(k, text, recorded) for k, text in w.items()
                                        if recorded.get(k) is not None)]
        for written in exact[:1] or mine[:1] if len(mine) == 1 or exact else []:
            for name, text in written.items():
                if text is None:
                    continue
                if name == 'events' and held is not None:
                    field = held['state']
                elif recorded.get(name) is not None and not matches(name, text, recorded):
                    field = recorded[name]
                else:
                    continue
                issues.append({'kind': 'text_disagrees_with_field', 'where': name, **where, 'field': field, 'text': text})
    if 'mean' in recorded:
        compare([{'mean': ('-' if m.group(1) else '') + m.group(2), 'sd': m.group(3), 'size': m.group(4)}
                 for m in SPREAD.finditer(statement)],
                [('mean',), ('sd', 'size')])
        return
    compare([{'events': m.group(1), 'total': m.group(2),
              'proportion': m.group(3) or (_leading(statement, m.start()) if re.match(r'\s*\)', statement[m.end():])
                                           else None)}
             for m in PAIR.finditer(statement)],
            [('events',), ('total', 'proportion'), ('implied',)])


def _unreadable(result: Record, row: Record, read: dict[str, str | None], issues: list[Record], *, signed: bool) -> None:
    """List each recorded group number that holds text but no plain decimal 1.6 can send: words, a sign where none
    belongs, or more digits than 1.6 allows; and a binary group's percentage above a hundred, which is not sent."""
    where = {'study_result_id': result.get('id'), 'group_id': row.get('group_id')}
    for name, found in read.items():
        text = _text(row.get(name))
        if found is None and text is not None and _state(row.get(name)) is None and (name != 'standard_deviation' or signed):
            issues.append({'kind': 'value_not_decimal', 'where': name, **where, 'text': text})
    if not signed and read['value'] is not None and Fraction(read['value']) > 100:
        issues.append({'kind': 'proportion_out_of_range', **where, 'proportion': read['value']})


def group_comparison(statement: str, result: Record, study: Record | None,
                     issues: list[Record], passage_text: dict[str, str] | None = None,
                     means: frozenset[int] = frozenset(),
                     estimates: frozenset[int] = frozenset(),
                     reserved: frozenset[int] = frozenset()) -> tuple[Record | None, list[str]]:
    """The groups' results the statement states, each number taken from the study result's recorded group and kept
    where the statement writes it, and the paths of the numbers the text reader supplied because the result does not
    record them. A binary group's events come from the reader only when the result records none: the count the
    statement writes over the total that gives the recorded proportion."""
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    rows = [g for g in _list(recorded.get('groups')) if isinstance(g, dict)]
    if len(rows) < 2:
        return None, []
    named = roles(result, study)
    unit = _text((result.get('fields') or {}).get('units'))
    kind = _kind(recorded, rows, unit)
    if kind is None:
        issues.append({'kind': 'group_scale_unknown', 'study_result_id': result.get('id'), 'unit': unit})
        return None, []
    groups, read, stated = [], [], False
    for index, row in enumerate(rows):
        group_id = row.get('group_id') if isinstance(row.get('group_id'), str) else None
        group: Record = {'role': _role(row, named.get(group_id), issues, result)}
        value = _recorded(row.get('value'), signed=kind == 'continuous')
        size = _recorded(row.get('denominator'))
        sd = _recorded(row.get('standard_deviation')) if kind == 'continuous' else None
        _unreadable(result, row, {'value': value, 'denominator': size, 'standard_deviation': sd}, issues,
                    signed=kind == 'continuous')
        if kind != 'continuous' and value is not None and Fraction(value) > 100:
            value = None
        if size is not None and Fraction(size).denominator != 1:
            issues.append({'kind': 'total_not_a_count', 'study_result_id': result.get('id'), 'group_id': group_id,
                           'total': size})
            size = None
        if kind == 'continuous':
            _disagreements(statement, result, row, {'mean': value, 'sd': sd, 'size': size}, issues,
                           [{'mean': _recorded(s.get('value')), 'sd': _recorded(s.get('standard_deviation')),
                             'size': _recorded(s.get('denominator'))} for s in rows if s is not row])
            mean = _stated(statement, value, outcomes=means, reserved=reserved)
            if value is not None and mean and 'span' not in mean and len(rows) == len(means) == 2 and all(
                    _recorded(g.get('value'), signed=True) == value for g in rows):
                matches = [m for m in places(statement, value) if m.start(1) in means and m.start(1) not in reserved]
                if len(matches) == 2:
                    mean = dict(_number(statement, *matches[index].span(1)), decimal=value)
            for name, found in (('mean', mean),
                                ('sd', _stated(statement, sd)),
                                ('size', _stated(statement, size))):
                if found is not None:
                    group[name] = found
        else:
            raw = row.get('events')
            events = _recorded(raw)
            held = raw if isinstance(raw, dict) and raw.get('state') else None
            where = {'study_result_id': result.get('id'), 'group_id': row.get('group_id')}
            if raw is None and 'events' in row and 'outcome_kind' in recorded:
                held = {'state': 'not_applicable'}
            elif raw is not None and held is None and events is None:
                issues.append({'kind': 'value_not_decimal', 'where': 'events', **where, 'text': _text(raw) or repr(raw)})
                held = {'state': 'not_a_plain_decimal'}
            elif events is not None and (Fraction(events).denominator != 1 or size is not None
                                         and Fraction(events) > Fraction(size)):
                issues.append({'kind': 'events_not_a_count' if Fraction(events).denominator != 1 else 'events_exceed_total',
                               'where': 'events',
                               **where, 'events': events, 'total': size})
                held, events = {'state': events}, None
            if (unit == '%' or recorded.get('outcome_kind') == 'binary') and \
                    proportion_disagrees(events, size, value, unit):
                issues.append({'kind': 'proportion_disagrees_with_counts', **where, 'events': events, 'total': size,
                               'proportion': value})
            count, pair = _events(statement, value, size) if value is not None and size is not None and unit == '%' \
                and held is None and events is None else (None, [])
            if held is not None or events is not None or value is not None and size is not None:
                _disagreements(statement, result, row, {'events': events, 'total': size, 'proportion': value}, issues,
                               [{'events': _recorded(s.get('events')), 'total': _recorded(s.get('denominator')),
                                 'proportion': _recorded(s.get('value'))} for s in rows if s is not row], held=held,
                               unit=unit)
            if held is not None:
                found = _stated(statement, size)
                if found is not None:
                    group['total'] = found
            elif events is not None:
                written = [m for m in PAIR.finditer(statement) if _same(m.group(1), events) and _same(m.group(2), size)]
                if len(written) == 1:
                    group['events'] = _number(statement, written[0].start(1), written[0].end(1))
                    group['total'] = _number(statement, written[0].start(2), written[0].end(2))
                else:
                    others = {'events': (1, 2, size), 'total': (2, 1, events)}
                    for name, found in (('events', _stated(statement, events)), ('total', _stated(statement, size))):
                        span = (found or {}).get('span')
                        mine, partner, recorded_partner = others[name]
                        if found is not None and not (span and recorded_partner is not None and any(
                                m.start(mine) == span['start'] and not _same(m.group(partner), recorded_partner)
                                for m in PAIR.finditer(statement))):
                            group[name] = found
            elif len(pair) == 1:
                group['events'] = _number(statement, pair[0].start(1), pair[0].end(1))
                group['total'] = _number(statement, pair[0].start(2), pair[0].end(2))
                read.append(f'/groups/{index}/events')
            elif pair:
                group['events'], group['total'] = {'decimal': count}, {'decimal': size}
                read.append(f'/groups/{index}/events')
            else:
                found = _stated(statement, size)
                if found is not None:
                    group['total'] = found
            if unit == '%' or kind == 'binary':
                readings = [value] + [exact_decimal(scaled) for scaled, _ in _percentages(value, unit)[1:]]
                placed = [found for text in readings if text and (found := _stated(statement, text, r'\s*%'))]
                if len(placed) == 1:
                    group['proportion'] = placed[0]
                elif not placed and (share := rounded_share(statement, events, size)) is not None:
                    group['proportion'] = share
                    read.append(f'/groups/{index}/proportion')
        stated = stated or len(group) > 1
        groups.append(group)
    shares = [g['proportion']['span']['start'] for g in groups if 'span' in (g.get('proportion') or {})]
    for group in groups:
        if 'span' in (group.get('proportion') or {}) and shares.count(group['proportion']['span']['start']) > 1:
            group['proportion'] = _unstated('unknown', 'The percentage the statement writes rounds from more than one '
                                                       "group's events over its total, so it is not sent.")
    read = [path for path in read if not (path.endswith('/proportion') and 'decimal' not in
                                          (groups[int(path.split('/')[2])].get('proportion') or {}))]
    if not stated:
        return None, []
    found = {'type': 'group_comparison', 'outcome_kind': kind, 'groups': groups}
    if any('proportion' in g for g in groups):
        found['proportion_scale'] = 'percent'
    stated_estimate = estimate(statement, result, issues, passage_text, estimates)
    if stated_estimate is not None:
        found['estimate'] = stated_estimate
    return found, read


MEASURES = {'risk_ratio': (r'risk ratio|relative risk', 'RR'), 'odds_ratio': (r'odds ratio', 'OR'),
            'hazard_ratio': (r'hazard ratio', 'HR'), 'risk_difference': (r'(?:absolute )?risk difference', 'RD'),
            'standardized_mean_difference': (r'standardi[sz]ed mean difference', 'SMD'),
            'mean_difference': (r'mean difference', 'MD'), 'ratio_of_means': (r'ratio of means', 'RoM')}
RATIOS = ('risk_ratio', 'odds_ratio', 'hazard_ratio', 'ratio_of_means')
ESTIMATE_LEFT_OUT = ('estimate_not_reproduced', 'estimate_not_above_zero', 'estimate_interval_reversed',
                     'estimate_level_out_of_range')
ESTIMATE_NOT_SENT = ('estimate_not_in_result', 'estimate_not_reproduced', 'estimate_measure_not_recorded')
UNIT_AFTER = r'\s*(?:bpm|mmHg|mg|µg|μg|kg|g|ml|mL|l|L|cm|mm|kcal|years?|months?|weeks?|days?|hours?|h|min|'\
             r'beats|breaths|points?|units?|IU|%)(?![A-Za-z])'


def _written(names: list[str], after: str) -> re.Pattern:
    words = '|'.join(rf'(?i:{MEASURES[n][0]})\b[^0-9{DASH}.]{{0,20}}?|{MEASURES[n][1]}\s*[:=,]?\s*' for n in names)
    return re.compile(rf'\b(?:{words})((?:[{DASH}]\s?)?{NUMBER})(?![0-9]|[.,][0-9]){after}')


WRITTEN_ESTIMATES = (_written(list(RATIOS), rf'(?!{UNIT_AFTER})'),
                     _written([n for n in MEASURES if n not in RATIOS], ''))
NO_LEVEL = 'The claim states the interval without its confidence level.'
LEVEL_NOT_IN_SOURCE = 'Neither the study result nor a passage it cites states this confidence level.'
PERCENT = r'\s*(?:%|(?i:per\s*cent)\b)'
INTERVAL_NAME = r'(?i:\bCIs?\b|\bC\.I\.|\bconfidence\s+(?:intervals?|limits?|levels?))'
SOURCE_LEVEL = re.compile(PERCENT + r'[\s-]*' + INTERVAL_NAME)
LEVEL_AFTER_INTERVAL = re.compile(INTERVAL_NAME + r'\s*(?:[(\[:=]\s*|(?i:of|at)\s+)?$')
NAMED_LEVEL = re.compile(r'[0-9]' + PERCENT + r'[\s-]*$')
PERCENT_BOUND = re.compile(PERCENT + r'\s*(?:(?i:to)\b|[-\u2010-\u2014,;])\s*[0-9]+(?:\.[0-9]+)?' + PERCENT)
LEVEL = r'\s*%(?=\s*(?:CI\b|C\.I\.|confidence (?:interval|limit)))'
NOT_A_MEASURE = re.compile(r'(?i)(?:not[ _](?:reported|applicable|stated|recorded)|unknown|unreported|none|n/?a)')
FLATTENED_POWER = re.compile(r'\s*[×x·*]\s*10(?![0-9]*\s*[\^⁰¹²³⁴⁵⁶⁷⁸⁹⁻eE])[-\u2212\u2010\u2013]?[0-9]*|\^[-\u2212\u2010\u2013]?[0-9]*')


def measure(recorded: Any) -> str | Record | None:
    """The effect measure a result records, as a 1.6 measure name, or by its own words when it is none of the seven;
    None when the result records none."""
    words = _text(recorded)
    if words is None or not words.strip():
        return None
    words = ' '.join(words.split())
    if NOT_A_MEASURE.fullmatch(words):
        return None
    for name, (long, short) in MEASURES.items():
        if re.fullmatch(rf'(?i:{long})(?:\s*\({short}\))?|{short}', words):
            return name
    return {'other': words}


def _written_estimates(statement: str) -> list[str]:
    """Each estimate the statement writes after an effect measure's name, such as RR 1.31, as decimal text."""
    found = []
    for match in sorted((m for pattern in WRITTEN_ESTIMATES for m in pattern.finditer(statement)), key=re.Match.start):
        written = re.sub(r'\s', '', match.group(1))
        negative = written[:1] in DASH.replace('\\', '')
        text = decimal(written.lstrip(DASH.replace('\\', '')))
        if text is not None:
            found.append(('-' + text) if negative and _fraction(text) != 0 else text)
    return found


def _placed(statement: str, value: str | None, after: str = '', outcomes: frozenset[int] = frozenset()) -> Record | None:
    """The number `value` where the statement writes it, or, when it does not, where it writes the same number without
    the trailing zeros its recorded text carries, as 0.41 for a recorded 0.4100."""
    found = _stated(statement, value, after, outcomes) if value is not None else None
    if found is None and value is not None and '.' in value and value.endswith('0'):
        trimmed = value.rstrip('0').rstrip('.')
        found = _stated(statement, trimmed, after, outcomes) if trimmed not in ('', '-') else None
    return found


def _bounds(statement: str, low: str, high: str) -> list[Record] | None:
    """The interval's bounds where the statement writes them as one range, as in 0.23–0.71 or −0.4 to 0.05, each
    with its span; None unless it writes that range exactly once."""
    def form(value: str) -> str:
        return rf'[-\u2212]{re.escape(value[1:])}' if value.startswith('-') else re.escape(value)
    found = list(re.finditer(rf'(?<![0-9.,])({form(low)})\s*(?:[{DASH}]|to)\s*({form(high)})(?![0-9]|[.,][0-9])',
                             statement))
    if len(found) != 1:
        return None
    return [{'decimal': value, 'span': {'start': found[0].start(group), 'end': found[0].end(group),
                                        'text': found[0].group(group)}} for group, value in ((1, low), (2, high))]


def level_sources(result: Record | None, passage_text: dict[str, str] | None) -> list[str]:
    """The texts that may state a study result's confidence level: its own recorded outcome and precision text, each
    only where that field cites a passage that can be read, then each passage the result cites. A field with no
    passage of its own vouches for nothing."""
    recorded = result.get('outcome_result') if isinstance(result, dict) and isinstance(result.get('outcome_result'), dict) else {}
    passages = passage_text or {}
    own = [_text(recorded.get(k)) for k in ('qualitative', 'precision') if cited_texts(recorded.get(k), passages)]
    return [*(t for t in own if t), *cited_texts(result, passages)]


def level_in_sources(level: str, sources: list[str]) -> bool:
    """Whether one of `sources` writes `level` as a confidence level, before the interval's name, as 95% CI, 95 % CIs,
    95%-CI or 95 percent confidence interval do, or after a name that gives no level of its own, as CI 95%, CI (95%) and
    confidence interval of 95% do, and never as an interval bound, as the 95% in 90% CI 95% to 99% or CI 95%-99% is. A
    level is matched by its value, so 95.0 is written by 95%, and the fi ligature PDF text keeps is read as fi."""
    whole, dot, fraction = level.partition('.')
    level = whole + (dot + fraction.rstrip('0') if fraction.rstrip('0') else '')
    for text in (t.replace('\ufb01', 'fi') for t in sources):
        for m in places(text, level):
            after, before = text[m.end():], text[:m.start()]
            if SOURCE_LEVEL.match(after):
                return True
            named = LEVEL_AFTER_INTERVAL.search(before)
            if (named is not None and re.match(PERCENT, after) and not PERCENT_BOUND.match(after)
                    and not NAMED_LEVEL.search(before[:named.start()])):
                return True
    return False


def estimate(statement: str, result: Record, issues: list[Record], passage_text: dict[str, str] | None = None,
             outcomes: frozenset[int] = frozenset()) -> Record | None:
    """The effect estimate the statement states, taken from the study result's recorded estimate, measure and
    confidence interval and kept where the statement writes them: the interval only when it writes both bounds, its
    level only when it writes that too and a passage the result cites, or a field of its own that cites one, states
    that level, listed as
    `estimate_level_not_in_source` when neither does. A calculated estimate the result's own calculation does not reproduce is not
    sent. An estimate Resolvent would refuse, a ratio at or below 0, an interval running high to low or a level
    outside 0 to 100, is left out and listed, and the rest of the envelope is still sent."""
    from .study_table import calculation_check
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    field = recorded.get('estimate')
    value = _recorded(field, signed=True)
    where = {'study_result_id': result.get('id')}
    written = _written_estimates(statement)
    placed = _placed(statement, value, outcomes=outcomes)
    if placed is None:
        issues.extend({'kind': 'estimate_not_in_result', **where, 'decimal': text} for text in dict.fromkeys(written)
                      if value is None or _fraction(text) != _fraction(value))
        return None
    if isinstance(field, dict) and field.get('origin') == 'calculated':
        check = calculation_check({'origin': 'calculated', 'text': value, 'calculation': field.get('calculation')})
        if check is not None and check['status'] == 'not_reproduced':
            issues.append({'kind': 'estimate_not_reproduced', **where, 'decimal': value, 'computed': check['computed']})
            return None
    name = measure(recorded.get('effect_measure'))
    if name is None:
        issues.append({'kind': 'estimate_measure_not_recorded', **where, 'decimal': value})
        return None
    found: Record = {'measure': name, 'value': placed}
    precision = recorded.get('precision') if isinstance(recorded.get('precision'), dict) else {}
    if precision.get('kind') == 'confidence_interval':
        low, high = _recorded(precision.get('low'), signed=True), _recorded(precision.get('high'), signed=True)
        bounds = [_placed(statement, end, outcomes=outcomes) for end in (low, high)]
        if low is not None and high is not None and not all(bounds):
            bounds = (_bounds(statement, low, high) or _bounds(statement, *(b.rstrip('0').rstrip('.') if '.' in b else b
                                                                          for b in (low, high))) or bounds)
        if all(bounds):
            level = _recorded(precision.get('level'))
            stated_level = _placed(statement, level, LEVEL)
            found['interval'] = {'level': stated_level or _unstated('unreported', NO_LEVEL), 'low': bounds[0], 'high': bounds[1]}
        elif any(bounds):
            issues.append({'kind': 'estimate_interval_partly_stated', **where, 'low': low, 'high': high})
    interval = found.get('interval', {})
    checked = [('value', placed['decimal']), *((('interval low', interval['low']['decimal']),) if interval else ())]
    if name in RATIOS:
        for part, number in checked:
            if Fraction(number) <= 0:
                issues.append({'kind': 'estimate_not_above_zero', **where, 'measure': name, 'field': part,
                               'decimal': number})
                return None
    if interval and Fraction(interval['low']['decimal']) > Fraction(interval['high']['decimal']):
        issues.append({'kind': 'estimate_interval_reversed', **where, 'low': interval['low']['decimal'],
                       'high': interval['high']['decimal']})
        return None
    level = interval.get('level', {}) if interval else {}
    if 'decimal' in level and not 0 < Fraction(level['decimal']) <= 100:
        issues.append({'kind': 'estimate_level_out_of_range', **where, 'level': level['decimal']})
        return None
    if 'decimal' in level and not level_in_sources(level['decimal'], level_sources(result, passage_text)):
        issues.append({'kind': 'estimate_level_not_in_source', **where, 'level': level['decimal']})
        interval['level'] = _unstated('unreported', LEVEL_NOT_IN_SOURCE)
    return found


SCALE_NUMBER = r'[-\u2212+]?[0-9]+(?:\.[0-9]+)?'
SCALE_RANGE = rf'(?P<low>{SCALE_NUMBER})\s*(?:[–—-]|to)\s*(?P<high>{SCALE_NUMBER})(?![0-9]|\.[0-9])'
SCALE_WORDS = r'(?P<words>(?:[A-Za-z][A-Za-z\'-]*\s+){0,5}?)'
OUTCOME_SCALES = (re.compile(rf'(?<![0-9.,–—-]){SCALE_RANGE}(?:[\s-]*points?)?\s+{SCALE_WORDS}(?P<kind>scale|score)s?\b',
                     re.IGNORECASE),
          re.compile(rf'{SCALE_WORDS}(?P<kind>scale|score)s?\s*\(\s*{SCALE_RANGE}', re.IGNORECASE))
NOT_IN_A_NAME = {'and', 'or', 'but', 'with', 'without', 'excluding', 'including', 'in', 'for', 'at', 'of', 'from', 'to', 'than',
                 'versus', 'vs', 'after', 'before', 'during', 'over', 'minute', 'minutes', 'hour', 'hours', 'day', 'days',
                 'week', 'weeks', 'month', 'months', 'year', 'years', 'mg', 'kg', 'ml', 'percent', 'assessed', 'measured',
                 'rated', 'scored', 'graded', 'recorded', 'reported', 'using', 'used', 'by', 'via', 'as'}
NOT_A_NAME = {'a', 'an', 'the', 'on', 'of', 'by', 'with', 'using', 'average', 'mean', 'median', 'its', 'their', 'or',
              'and', 'lower', 'higher'}


def _scale_name(words: str, kind: str) -> str | None:
    named = words.split()
    while named and named[0].casefold() in NOT_A_NAME:
        named = named[1:]
    return ' '.join([*named, kind.casefold()]) if named else None


def signed_decimal(text: str) -> str | None:
    """A number written with an optional sign, a hyphen, minus sign or plus, as 1.6 decimal text, or None when its
    digits have no such form."""
    magnitude = decimal(text.lstrip('-\u2212+'))
    if magnitude is None or len(text) - len(text.lstrip('-\u2212+')) > 1:
        return None
    return '-' + magnitude if text[:1] in ('-', '\u2212') and Fraction(magnitude) != 0 else magnitude


SOURCE_RANGE = re.compile(rf'(?<![0-9.,])(?P<low>{SCALE_NUMBER})\s*(?:[–—−-]|to)\s*(?P<high>{SCALE_NUMBER})(?![0-9]|\.[0-9])')


def _states_range(text: str, low: str, high: str) -> bool:
    """Whether `text` writes a range with the same signed low and high values, however their digits are written."""
    return any(signed_decimal(m['low']) is not None and signed_decimal(m['high']) is not None
               and Fraction(signed_decimal(m['low'])) == Fraction(low) and Fraction(signed_decimal(m['high'])) == Fraction(high)
               for m in SOURCE_RANGE.finditer(text))


def scales(statement: str, sources: list[str], issues: list[Record]) -> list[Record]:
    """Each scale the statement says the outcome is measured on, as protocol 1.6 types it: a range written directly
    before words ending in scale or score, as in 0–10 visual analogue pain scores, or after them in brackets, as in an
    objective pain scale (0–10); its low and high with their spans, and its name when words other than articles and
    averages precede scale or score; words that join, measure something else or describe the rating, such as and, years, after or
    assessed using, end the name: a name before a bracketed range starts after the last of them, and no range is read across them to the
    words after it. A scale is kept only when one of `sources`, the outcome texts of the claim's study
    results and the passages they cite, writes the same range; otherwise it is listed as scale_not_in_result. A range
    whose low is not below its high is listed as scale_reversed, and the same scale is kept once."""
    found: list[Record] = []
    for before, pattern in zip((False, True), OUTCOME_SCALES):
        for m in pattern.finditer(statement):
            low, high = signed_decimal(m['low']), signed_decimal(m['high'])
            words = m['words'].split()
            breaks = [i for i, w in enumerate(words) if w.casefold() in NOT_IN_A_NAME]
            if low is None or high is None or (breaks and not before):
                continue
            words = words[breaks[-1] + 1:] if breaks else words
            if Fraction(low) >= Fraction(high):
                issues.append({'kind': 'scale_reversed', 'low': low, 'high': high})
                continue
            if not any(isinstance(text, str) and _states_range(text, low, high) for text in sources):
                issues.append({'kind': 'scale_not_in_result', 'low': low, 'high': high})
                continue
            scale: Record = {'low': {'decimal': low, 'span': {'start': m.start('low'), 'end': m.end('low'), 'text': m['low']}},
                             'high': {'decimal': high, 'span': {'start': m.start('high'), 'end': m.end('high'),
                                                                'text': m['high']}}}
            name = _scale_name(' '.join(words), m['kind'])
            if name is not None:
                scale = {'name': name, **scale}
            if not any(s['low']['span'] == scale['low']['span'] or
                       (s.get('name'), s['low']['decimal'], s['high']['decimal']) == (name, low, high) for s in found):
                found.append(scale)
    return sorted(found, key=lambda s: s['low']['span']['start'])


DISCREPANCY = re.compile(r'\b(?:inconsistent|conflict(?:s|ed|ing)?\b(?!\s+of\s+interest)|discrepan\w*|contradict\w*|disagree\w*|'
                         r'(?P<own>do(?:es)?) not match)\b', re.IGNORECASE)
NEGATED = re.compile(r"(?:\b(?:no|not|never|without|nor|neither|free\s+of|absence\s+of|lack\s+of)|n't)"
                     r'(?:\s+[A-Za-z-]+){0,3}\s*$', re.IGNORECASE)
REPORTED_NUMBER = r'(?P<value>[-−+]?[0-9]+(?:\.[0-9]+)?)(?P<percent>\s*%)?'
PLACES = {'abstract': 'abstract', 'full results': 'body', 'results': 'body', 'full text': 'body', 'main text': 'body',
          'body': 'body', 'text': 'body', 'table': 'table', 'figure': 'figure'}
PLACE_NAMES = '|'.join(sorted(PLACES, key=len, reverse=True))
PLACED = re.compile(rf'(?<![0-9.,/]){REPORTED_NUMBER}\s+in\s+(?:(?:the|its)\s+)?(?P<place>{PLACE_NAMES})(?:\s+[0-9]+)?\b',
                    re.IGNORECASE)
WITHIN_SENTENCE = r'(?:[^.;:]|\.(?=[0-9]))*?'
PRINTED = re.compile(rf'\b(?P<verb>printed|reported|stated)\b{WITHIN_SENTENCE},\s*{REPORTED_NUMBER},', re.IGNORECASE)
CALCULATED = re.compile(rf'(?<![0-9.,])(?P<events>[0-9]+)\s*/\s*(?P<total>[0-9]+)\b{WITHIN_SENTENCE}\b(?:rounds to|gives|giving|'
                        rf'corresponds to|works out to|equals)\s+{REPORTED_NUMBER}', re.IGNORECASE)
REPORTED_VALUES_NOT_SENT = ('The claim reports one quantity in more than one way, and its values could not all be checked '
                            'against a passage its study results cite, or it gives more than four.')
MOST_REPORTED_VALUES = 4


def _discrepant(statement: str) -> bool:
    """Whether the statement says its sources disagree: a word for disagreement that no, not, never, without, nor,
    neither, free of, absence of, lack of or n't negates within the three words before it, in the same sentence."""
    for m in DISCREPANCY.finditer(statement):
        before = statement[:m.start('own') if m['own'] else m.start()]
        clause = re.split(r'[.;:!?]', before)[-1]
        if NEGATED.search(clause) is None:
            return True
    return False


def _entry(m: re.Match, place: Any, basis: str) -> Record | None:
    value = signed_decimal(m['value'])
    if value is None:
        return None
    found: Record = {'value': {'decimal': value, 'span': {'start': m.start('value'), 'end': m.end('value'),
                                                          'text': m['value']}}, 'reported_in': place}
    if m['percent']:
        found['unit'] = 'percent'
    found['basis'] = basis
    return found


def _written(texts: list[str], value: str, percent: bool) -> bool:
    """Whether one of `texts` writes the signed `value`, however its digits are written, as a percentage if `percent`."""
    after = r'\s*%' if percent else ''
    if not value.startswith('-'):
        return any(places(text, value, after) for text in texts)
    return any(re.search(rf'(?<![0-9.,])[-−](?:{_forms(value[1:])}){after}(?![0-9]|[.,][0-9])', text) for text in texts)


def _forms(value: str) -> str:
    """The ways `places` writes the unsigned decimal `value`, as one alternation."""
    whole, dot, fraction = value.partition('.')
    zeros = '0*' if dot else r'(?:\.0+)?'
    forms = [re.escape(value) + zeros]
    if whole == '0' and dot:
        forms.append(re.escape(dot + fraction) + zeros)
    return '|'.join(forms)


def _given(texts: list[str], events: str, total: str, value: str, percent: bool) -> bool:
    if Fraction(total) == 0 or not any(re.search(rf'(?<![0-9.,]){events}\s*(?:/|of)\s*{total}(?![0-9]|[.,][0-9])', text)
                                       for text in texts):
        return False
    places_after = len(value.partition('.')[2])
    with localcontext() as context:
        context.prec = 50
        exact = Decimal(events) / Decimal(total) * (100 if percent else 1)
        return exact.quantize(Decimal(1).scaleb(-places_after), rounding='ROUND_HALF_UP') == Decimal(value)


def reported_values(statement: str, cited: list[str], issues: list[Record]) -> Record | None:
    """The values a claim gives for one quantity it says its sources report inconsistently, as protocol 1.6 types them,
    or None when the claim says no such thing, or says its sources do not disagree, or gives fewer than two values.
    Each value keeps its sign and has its span, the place the claim names for it (the abstract, the full results or main
    text as the body, a table or figure) and percent as its unit when written with %; a value the claim says was printed
    or reported without naming a place keeps the claim's word for it. A value the claim says a count rounds to or gives
    is a calculated entry and nothing else: placed where the claim names a place right after it, or else where the
    value before it is. A reported value is kept only when a passage in `cited` writes the same signed value, and a
    calculated one only when such a passage writes its count and the count, rounded half up to the decimals written,
    gives it. When either fails, or more than four values remain, the value is unknown, each failure is listed and so is
    reported_values_not_sent. The same value at the same place is kept once."""
    if not _discrepant(statement):
        return None
    placed = {m.start('value'): m for m in PLACED.finditer(statement)}
    calculated = [m for m in CALCULATED.finditer(statement)]
    counted = {m.start('value') for m in calculated}
    entries: list[tuple[int, Record]] = []
    failed: list[Record] = []
    for at, m in placed.items():
        if at not in counted and (entry := _entry(m, PLACES[m['place'].casefold()], 'reported')) is not None:
            entries.append((at, entry))
    for m in PRINTED.finditer(statement):
        at = m.start('value')
        if at not in counted and at not in placed and (entry := _entry(m, {'other': m['verb'].casefold()}, 'reported')):
            entries.append((at, entry))
    entries.sort(key=lambda pair: pair[0])
    for m in calculated:
        at = m.start('value')
        before = [e for start, e in entries if start < at]
        place = PLACES[placed[at]['place'].casefold()] if at in placed else before[-1]['reported_in'] if before \
            else entries[0][1]['reported_in'] if entries else None
        entry = _entry(m, place, 'calculated') if place is not None else None
        if entry is None or entry['value']['decimal'].startswith('-'):
            continue
        if not _given(cited, m['events'], m['total'], entry['value']['decimal'], bool(m['percent'])):
            failed.append({'kind': 'calculated_value_not_given', 'value': entry['value']['decimal'],
                           'count': f"{m['events']}/{m['total']}"})
        entries.append((at, entry))
    entries.sort(key=lambda pair: pair[0])
    for _, entry in entries:
        if entry['basis'] == 'reported' and not _written(cited, entry['value']['decimal'], 'unit' in entry):
            failed.append({'kind': 'reported_value_not_in_passage', 'value': entry['value']['decimal']})
    kept: list[Record] = []
    for _, entry in entries:
        key = (entry['value']['decimal'], json.dumps(entry['reported_in']), entry.get('unit'), entry['basis'])
        if all(key != (k['value']['decimal'], json.dumps(k['reported_in']), k.get('unit'), k['basis']) for k in kept):
            kept.append(entry)
    if len(kept) < 2:
        return None
    if failed or len(kept) > MOST_REPORTED_VALUES:
        issues.extend(failed)
        issues.append({'kind': 'reported_values_not_sent', 'values': [e['value']['decimal'] for e in kept]})
        return _unstated('unknown', REPORTED_VALUES_NOT_SENT)
    return {'type': 'reported_values', 'entries': kept}


LEVEL_OUT_OF_RANGE = 'The recorded confidence level is not above 0 and at most 100.'


def stated_level(statement: str, assertion: Record, issues: list[Record], sources: list[str]) -> None:
    """Give the assertion's confidence interval its recorded level as a number with its span where the statement writes
    that level before % CI or % confidence interval, once, as protocol 1.6 allows; a level the statement does not write
    stays a plain decimal. A recorded level not above 0 and at most 100 is listed and sent as unknown. A level none of
    `sources`, the passages the study result cites and its own text fields that cite one, states is listed as
    `level_not_in_source` and sent as
    unreported, like any number the source does not give."""
    found = assertion.get('uncertainty')
    if not isinstance(found, dict) or found.get('kind') != 'confidence_interval' or not isinstance(found.get('level'), str):
        return
    level = found['level']
    if decimal(level) is None or not 0 < Fraction(level) <= 100:
        issues.append({'kind': 'level_out_of_range', 'level': level})
        found['level'] = _unstated('unknown', LEVEL_OUT_OF_RANGE)
        return
    if not level_in_sources(level, sources):
        issues.append({'kind': 'level_not_in_source', 'level': level})
        found['level'] = _unstated('unreported', LEVEL_NOT_IN_SOURCE)
        return
    placed = _placed(statement, level, LEVEL)
    if placed is not None and 'span' in placed:
        found['level'] = placed


TEST = re.compile(rf'\b[pP]\s*(<=|>=|=|<|>|≤|≥)\s*((?:\d*\.\d+|\d+)(?:{POWER_OF_TEN})?)(?![0-9])')
COMPARISONS = {'<=': '≤', '>=': '≥'}


def _test_value(written: str) -> Fraction | None:
    return power_value(written) if POWER.fullmatch(written) else _fraction(written)


def _test_number(statement: str, start: int, end: int) -> Record:
    written = statement[start:end]
    if not POWER.fullmatch(written):
        return _number(statement, start, end)
    value = power_value(written)
    exact = exact_decimal(value) if value is not None else None
    return {'decimal': exact, 'span': {'start': start, 'end': end, 'text': written}} if exact else {'decimal': None}


def _flattened(text: str, match: re.Match) -> str | None:
    """The whole number a p-value match starts when that number is a power of ten written without its caret, as
    2 × 10-5, or as a bare power of ten, as 10^-5, which the match alone would read as 2 or 10; None otherwise."""
    tail = FLATTENED_POWER.match(text, match.end(2))
    return text[match.start(2):tail.end()] if tail else None


def test(statement: str, result: Record | None, issues: list[Record], passage_text: dict[str, str] | None = None) -> Record | None:
    """The statement's p-value with its comparison, =, <, >, ≤ or ≥, when the study result's recorded text holds the same
    comparison and value; <= and >= are read as ≤ and ≥. A p-value written as a power of ten without its caret, as
    2 × 10-5, or as a bare power of ten, as 10^-5, is listed as unreadable rather than read as its first number. When
    the result's text holds no such test, a passage the result cites may state the same comparison and value instead, as
    a table cell ">0.05" does; a test neither holds stays unstated and is listed."""
    written = list(TEST.finditer(statement))
    if not written:
        return None
    if len(written) > 1:
        issues.append({'kind': 'several_tests_in_claim', 'count': len(written)})
        return _unstated('unknown', 'The statement reports more than one test.')
    comparison = COMPARISONS.get(written[0].group(1), written[0].group(1))
    number = _test_number(statement, written[0].start(2), written[0].end(2))
    flattened = _flattened(statement, written[0])
    if flattened is not None:
        number = {'decimal': None}
    if number['decimal'] is None:
        issues.append({'kind': 'test_unreadable', 'text': flattened or written[0].group(2)})
        return _unstated('unknown', 'The statement writes a p-value that cannot be read as a decimal.')
    if result is None:
        issues.append({'kind': 'test_without_one_result', 'comparison': comparison, 'decimal': number['decimal']})
        return _unstated('unknown', NO_SINGLE_RESULT)
    recorded = (result or {}).get('outcome_result') if isinstance((result or {}).get('outcome_result'), dict) else {}
    held = ' '.join(t for t in (_text(recorded.get('qualitative')), _text(recorded.get('precision'))) if t)
    exact = Fraction(number['decimal'])
    if not any(COMPARISONS.get(m.group(1), m.group(1)) == comparison and _test_value(m.group(2)) == exact
               and _flattened(held, m) is None for m in TEST.finditer(held)) \
            and not _cited_test(result, passage_text or {}, comparison, exact):
        issues.append({'kind': 'test_not_in_result', 'comparison': comparison, 'decimal': number['decimal']})
        return _unstated('unknown', UNCHECKED)
    return {'comparison': comparison, 'value': number}


STATED_TEST = re.compile(rf'(?:(?<=\b[Pp])|(?<![\w.<>=≤≥]))(<=|>=|=|<|>|≤|≥)\s*((?:\d*\.\d+|\d+)(?:{POWER_OF_TEN})?)(?![0-9]|\.[0-9])')
P_LABEL = re.compile(r'(?:\b[Pp](?:[\s-]*values?)?|^[\s(\[]*)\s*$')


CORRECTION_MARKS = ('corrected', 'corrected_fields')


def _cited_ids(found: Any) -> list[str]:
    """The passage IDs a record cites now, leaving out those a correction replaced, which its marks keep."""
    if isinstance(found, dict):
        return [i for key, value in found.items() for i in (
            [v for v in value if isinstance(v, str)] if key in ('passage_ids', 'paragraph_ids') and isinstance(value, list)
            else [] if key in CORRECTION_MARKS else _cited_ids(value))]
    if isinstance(found, list):
        return [i for value in found for i in _cited_ids(value)]
    return []


THRESHOLD = re.compile(r'\bconsidered\b|\bsignificant at\b|\bset at\b|\blevel of significance\b|\u03b1', re.IGNORECASE)
SENTENCE_END = re.compile(r'[\n|]|[.!?;](?=\s)')


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence, line or table cell of `text` that holds the characters from `start` to `end`."""
    ends = [m.start() for m in SENTENCE_END.finditer(text)]
    before = max((e for e in ends if e < start), default=-1)
    after = min((e for e in ends if e >= end), default=len(text))
    return text[before + 1:after]


def _before(text: str, start: int) -> str:
    """The part of the sentence, line or table cell of `text` that comes before `start`."""
    ends = [m.start() for m in SENTENCE_END.finditer(text, 0, start)]
    return text[(ends[-1] + 1) if ends else 0:start]


def cited_texts(result: Record | None, passages: dict[str, str]) -> list[str]:
    """The text of each passage a study result cites, once each, in the order it cites them."""
    return [passages[i] for i in dict.fromkeys(_cited_ids(result)) if isinstance(passages.get(i), str)]


def scope_cited_texts(study: Record | None, passages: dict[str, str]) -> list[str]:
    """The text of each passage a study's population, setting and group descriptions cite, once each: the fields the
    observed scope is read from."""
    study = study if isinstance(study, dict) else {}
    characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
    fields = {'population': characteristics.get('population'), 'setting': characteristics.get('setting'),
              'groups': [g.get('description') for g in _list(study.get('groups')) if isinstance(g, dict)]}
    return cited_texts(fields, passages)


def _cited_test(result: Record | None, passages: dict[str, str], comparison: str, exact: Fraction) -> bool:
    """Whether a passage the study result cites states the comparison and value as a p-value: after a P, as in
    "p = 0.699", or opening its table cell or line, as a cell ">0.05" does, and never after another statistic, as in
    "RR = 0.05"; and outside a sentence that sets the significance threshold, as "P<0.05 was considered significant" does: one with
    "considered", "significant at", "set at", "level of significance" or \u03b1."""
    for identifier in dict.fromkeys(_cited_ids(result)):
        text = passages.get(identifier)
        if isinstance(text, str) and any(COMPARISONS.get(m.group(1), m.group(1)) == comparison
                                          and _test_value(m.group(2)) == exact
                                          and not THRESHOLD.search(_sentence(text, m.start(), m.end()))
                                          and P_LABEL.search(_before(text, m.start()))
                                          for m in STATED_TEST.finditer(text)):
            return True
    return False


DOSE_UNITS = r'mg|g|µg|μg|mcg|CFU|IU'
TIME_UNITS = {'hour': 'hours', 'day': 'days', 'week': 'weeks', 'month': 'months'}
AGE_UNIT = r'day|week|month|year'
AGED = ('children|infants|toddlers|neonates|newborns|adolescents|adults|boys|girls|patients|participants|people|persons'
        '|outpatients|inpatients')
READERS = [
    ('age', re.compile(rf'aged\s+({NUMBER})\s*[{DASH}]\s*({NUMBER})\s+years'), 'range', 'years'),
    ('age', re.compile(rf'mean age\s+({NUMBER})\s+years'), 'mean', 'years'),
    ('age', re.compile(rf'\b(?:aged|{AGED})\s+(?:(?:from|between)\s+)?({NUMBER})(?:[\s-]*({AGE_UNIT})s?)?\s*(?:[{DASH}]|to|and)\s*'
                       rf'({NUMBER})[\s-]*({AGE_UNIT})s?\b(?!\s+(?:after|before|later|post|following|from|since|into|of)\b)',
                       re.IGNORECASE), 'limits', None),
    ('dose', re.compile(rf'(?<![0-9.,])({NUMBER})\s*(?:[x×·]\s*10\s*(?:\^\s*([+\-−]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))'
                        rf'|[eE]([+\-]?\d+))\s*(CFU)\b'), 'notation', None),
    ('dose', re.compile(rf'(?<![0-9.,^eE{DASH}])({NUMBER})\s*({DOSE_UNITS})\b'), 'value', None),
    ('duration', re.compile(rf'(?<![0-9.,])({NUMBER})\s*[{DASH}]\s*({NUMBER})[\s-]+(hour|day|week|month)s?\b', re.IGNORECASE),
     'range', None),
    ('duration', re.compile(rf'\b(day|week|month)s?\s+({NUMBER})\s*[{DASH}]\s*({NUMBER})(?![0-9]|[.,][0-9])', re.IGNORECASE),
     'window', None),
    ('duration', re.compile(rf'(?<![0-9.,{DASH}])({NUMBER})[\s-]+(hour|day|week|month)s?\b', re.IGNORECASE), 'value', None),
]


def quantities(text: str, *, spans: bool) -> list[Record]:
    """Each dose, duration and age the text writes, in order, with spans when `spans`. A range of ages after "aged" or a
    word for people, as in "children 3 months–5 years", is an age unless a word such as "after" or "of" makes it a time,
    as in "children 4–6 weeks after treatment"; when its ends have different units it is two ages,
    one with the lower limit and one with the upper, each leaving the other end unstated, since units are never
    converted. A number one reader took is
    never read again by another. A duration may be written in hours, and a window of days, weeks or months may put
    its unit first, as in "postoperative days 0–2"."""
    found, taken = [], []
    for kind, pattern, form, unit in READERS:
        for match in pattern.finditer(text):
            number = (lambda i: _number(text, match.start(i), match.end(i))) if spans else \
                (lambda i: {'decimal': decimal(match.group(i))})
            places = [match.span(i) for i in range(1, (pattern.groups or 0) + 1)
                      if match.group(i) is not None and re.fullmatch(NUMBER, match.group(i))]
            if any(a < d and c < b for a, b in places for c, d in taken):
                continue
            if form == 'limits':
                lower = TIME_WORDS[(match.group(2) or match.group(4)).lower() + 's']
                upper = TIME_WORDS[match.group(4).lower() + 's']
                low, high = number(1), number(3)
                if low.get('decimal') is None or high.get('decimal') is None:
                    continue

                def other(end: str, written: str) -> Record:
                    return _unstated('not_applicable', f'The {end} limit is written in {written}, and units are never '
                                                       'converted.')
                rows = [{'kind': kind, 'low': low, 'high': high, 'unit': upper}] if lower == upper else \
                    [{'kind': kind, 'low': low, 'high': other('upper', upper), 'unit': lower},
                     {'kind': kind, 'low': other('lower', lower), 'high': high, 'unit': upper}]
                taken.extend(places)
                found.extend(rows)
                continue
            if form == 'window':
                row = {'kind': kind, 'low': number(2), 'high': number(3), 'unit': TIME_UNITS[match.group(1).lower()]}
            elif form == 'range':
                row = {'kind': kind, 'low': number(1), 'high': number(2),
                       'unit': unit or TIME_UNITS[match.group(3).lower()]}
            elif form == 'mean':
                row = {'kind': kind, 'statistic': 'mean', 'value': number(1), 'unit': unit}
            elif form == 'notation':
                mantissa = decimal(match.group(1))
                if mantissa is None:
                    continue
                power = next(i for i in (2, 3, 4) if match.group(i) is not None)
                exponent = int(match.group(power).translate(SUPERSCRIPT).replace('−', '-'))
                whole = Fraction(mantissa) * Fraction(10) ** exponent
                if whole.denominator != 1:
                    continue
                written = {'decimal': str(whole.numerator)}
                if spans:
                    written['span'] = {'start': match.start(1), 'end': match.end(power),
                                       'text': text[match.start(1):match.end(power)]}
                row = {'kind': kind, 'value': written, 'unit': match.group(5)}
            else:
                row = {'kind': kind, 'value': number(1),
                       'unit': TIME_UNITS[match.group(2).lower()] if kind == 'duration' else match.group(2)}
            if any(isinstance(row.get(k), dict) and row[k].get('decimal') is None for k in ('value', 'low', 'high')):
                continue
            if any(_overlaps(row, other) for other in found):
                continue
            taken.extend(places)
            found.append(row)
    return sorted(found, key=_start)


def _start(row: Record) -> int:
    spans = [n['span']['start'] for n in (row.get('value'), row.get('low'), row.get('high')) if isinstance(n, dict) and 'span' in n]
    return spans[0] if spans else 0


def _overlaps(row: Record, other: Record) -> bool:
    mine = [n['span'] for n in (row.get('value'), row.get('low'), row.get('high')) if isinstance(n, dict) and 'span' in n]
    theirs = [n['span'] for n in (other.get('value'), other.get('low'), other.get('high')) if isinstance(n, dict) and 'span' in n]
    return any(a['start'] < b['end'] and b['start'] < a['end'] for a in mine for b in theirs)


TIME_WORDS = {'hour': 'hours', 'hours': 'hours', 'day': 'days', 'days': 'days', 'week': 'weeks', 'weeks': 'weeks', 'month': 'months', 'months': 'months',
              'year': 'years', 'years': 'years'}
POPULATIONS = {'intention_to_treat': 'intention_to_treat', 'per_protocol': 'per_protocol'}


STATE_WORDS = {'measured_not_reported': ('unreported', 'Measured but not reported by the study.'),
               'unclear': ('unknown', 'Unclear in the study.'), 'not_measured': ('not_applicable', 'Not measured by the study.')}


def _state(field: Any) -> Record | None:
    """A recorded field state as a 1.6 unstated value, or None when the field holds no state."""
    if isinstance(field, dict) and isinstance(field.get('state'), str) and field['state'] in STATE_WORDS:
        return _unstated(*STATE_WORDS[field['state']])
    return None


def _unit_key(unit: Any) -> str | None:
    text = unit.strip() if isinstance(unit, str) else None
    return TIME_WORDS.get(text.lower(), text) if text else None


SCALES = {'hours': ('hours', 1), 'days': ('days', 1), 'weeks': ('days', 7), 'months': ('months', 1), 'years': ('months', 12)}
MASSES = {'mcg': Fraction(1, 1000), 'µg': Fraction(1, 1000), 'μg': Fraction(1, 1000), 'ug': Fraction(1, 1000), 'mg': 1,
          'g': 1000, 'kg': 1000000}
PEOPLE = ('participants', 'participant', 'patients', 'patient', 'children', 'child', 'people', 'persons', 'subjects',
          'adults', 'infants', 'individuals', 'women', 'men')


def _scale(kind: str, unit: Any) -> tuple[str | None, Fraction | int]:
    """A quantity's unit as the one it is counted in and the factor to it: days and weeks in days, months and years in
    months, a mass such as g or mcg in mg with any rate after it kept, as in mg/day, and people in participants."""
    word = _unit_key(unit)
    if word is None:
        return None, 1
    if kind in ('duration', 'age') and word in SCALES:
        return SCALES[word]
    if kind == 'sample_size' and word.casefold() in PEOPLE:
        return 'participants', 1
    mass, _, rest = word.partition('/')
    head, space, tail = mass.partition(' ')
    if kind == 'dose' and head.casefold() in MASSES:
        base = 'mg' + ('/' + rest.strip() if rest else '') + (space + tail if tail else '')
        return base.casefold(), MASSES[head.casefold()]
    return word.casefold(), 1


def _alike(read: Record, recorded: Record) -> bool:
    """Whether a quantity the text reader found is a recorded one: the same kind and numbers, in the same unit or one
    the recorded unit starts with, as the reader reads 900 mg out of 900 mg/day."""
    mine, theirs = _signature(read), _signature(recorded)
    if mine[:2] != theirs[:2]:
        return False
    return mine[2] == theirs[2] or mine[2] is not None and theirs[2] is not None and \
        re.match(re.escape(mine[2]) + r'\s*[/ ]', theirs[2]) is not None


def _signature(row: Record) -> tuple:
    """A quantity's kind, numbers and unit, each number in the unit it is counted in, so 2 weeks is 14 days, a year is
    12 months and 0.9 g is 900 mg."""
    unit, scale = _scale(row['kind'], row['unit'])
    parts = tuple(_fraction(row[k]['decimal']) * scale if isinstance(row.get(k), dict) and 'decimal' in row[k] else None
                  for k in ('value', 'low', 'high'))
    return row['kind'], parts, unit


def result_texts(results: list[Record], studies: dict[str, Record]) -> list[tuple[Any, str]]:
    """The text each study result records its scope in, with the result's ID: its intervention, comparator, setup and
    conditions, its time point when the result predates recorded time points and quantities, and its study's population
    and groups."""
    found = []
    for result in results:
        texts = []
        fields = result.get('fields') or {}
        for name in ('intervention', 'comparator', 'setup', 'conditions', 'sample_size'):
            texts.append(_text(fields.get(name)))
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        if 'timing' not in recorded and 'quantities' not in recorded:
            texts.append(_text(recorded.get('time_point')))
        study = studies.get(result.get('study_id')) or {}
        characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
        texts.extend(_text(characteristics.get(k)) for k in ('population', 'setting'))
        texts.extend(_text(g.get('description')) for g in _list(study.get('groups')) if isinstance(g, dict))
        found.extend((result.get('id'), t) for t in texts if t)
    return found


def _recorded_amount(field: Any) -> str | None:
    """A recorded dose, duration, age or sample size as 1.6 decimal text: a plain decimal, or one written with a power
    of ten, such as 5 × 10^9 colony-forming units, when its exact value has a decimal form 1.6 allows."""
    found = _recorded(field)
    if found is not None:
        return found
    text = _text(field)
    value = power_value(text) if text is not None else None
    exact = exact_decimal(value) if value is not None and value >= 0 else None
    return exact if exact is not None and len(exact) <= DECIMAL_LENGTH else None


EFFECT_STATISTIC = re.compile(
    r'\b(?:differences?|treatment effects?|mean changes?|[sw]?md|confidence (?:intervals?|limits?|bounds?)|cis?|'
    r'(?:upper|lower) (?:limits?|bounds?)|(?:group|arm) (?:means?|medians?))\b')
SCOPE_SUBJECT = re.compile(r'^(?:treatment|therapy)$|\b(?:(?:treatment|therapy|intervention) duration|duration of (?:treatment|therapy)|'
                           r'follow[ -]?up|course|exposure|baseline|run[ -]?in|washout|enrolment|enrollment|dosing)\b', re.IGNORECASE)


BEFORE_DURATION = re.compile(
    r'\b(?:given|administered|treated|prescribed|received|taken)\s+(?:with\s+)?'
    r'(?:(?P<treatment>[\w-]+(?:\s+[\w-]+)*)\s+)?for\s+(?:a\s+)?(?:(?:mean|median)\s+of\s+)?'
    r'(?:[0-9.]+\s+(?:versus|vs\.?)\s+)?$', re.IGNORECASE)
SHORT_TREATMENT = re.compile(
    r'(?:(?:oral|intravenous|topical|inhaled|nebulised|nebulized|intramuscular|subcutaneous)\s+)?[\w-]+', re.IGNORECASE)
AFTER_DURATION = re.compile(
    rf'^(?:\s+(?:versus|vs\.?)\s+{NUMBER})?(?:\s+(?:hours?|days?|weeks?|months?|years?))?'
    r'\s+(?:before|prior to) (?:randomi[sz]ation|enrolment|enrollment|treatment)\b', re.IGNORECASE)
DURATION_PAIR = re.compile(
    rf'\b(?P<stat>mean|median)\s+of\s+(?P<a>{NUMBER})\s+(?:versus|vs\.?)\s+(?P<b>{NUMBER})\s+'
    r'(?P<unit>hours?|days?|weeks?|months?|years?)\b', re.IGNORECASE)


def scope_duration(statement: str, row: Record, results: list[Record]) -> bool:
    """Protect only a duration identified as treatment or baseline at this occurrence."""
    if row.get('kind') != 'duration':
        return False
    if SCOPE_SUBJECT.search(row.get('subject', '')):
        return True
    span = (row.get('value') or row.get('low') or {}).get('span')
    if not span:
        return False
    if AFTER_DURATION.match(statement[span['end']:]):
        return True
    match = BEFORE_DURATION.search(statement[:span['start']])
    if not match:
        return False
    treatment = match['treatment']
    if not treatment or SHORT_TREATMENT.fullmatch(treatment):
        return True
    names = [_text(fields.get(key)) for result in results if isinstance(fields := result.get('fields'), dict)
             for key in ('intervention', 'comparator')]
    return _unit_word(treatment) in {_unit_word(name) for name in [row.get('subject'), *names]}


def duration_pairs(statement: str, result: Record) -> tuple[list[Record], set[int]]:
    """Identify an explicit pair independently of the scope rows. Only two matching group values
    can confirm the pair when the result lacks units. Protect baseline, treatment and median positions."""
    outcome = result.get('outcome_result')
    if not isinstance(outcome, dict) or outcome.get('outcome_kind') != 'continuous':
        return [], set()
    fields = result.get('fields')
    unit = _unit_key(_text(fields.get('units'))) if isinstance(fields, dict) else None
    values = [_fraction(_recorded(g.get('value'), signed=True)) for g in _list(outcome.get('groups'))
              if isinstance(g, dict)]
    found: list[Record] = []
    protected: set[int] = set()
    for match in DURATION_PAIR.finditer(statement):
        parts = [_number(statement, *match.span(key)) for key in ('a', 'b')]
        if not all('span' in n for n in parts):
            continue
        word = _unit_key(match['unit'])
        rows = [{'kind': 'duration', 'statistic': match['stat'].lower(), 'unit': word, 'value': n} for n in parts]
        if rows[0]['statistic'] == 'median' or scope_duration(statement, rows[0], [result]):
            protected.update(n['span']['start'] for n in parts)
            continue
        pair = [_fraction(n['decimal']) for n in parts]
        if unit in (None, word) and all(values.count(n) >= pair.count(n) for n in pair):
            found.extend(rows)
    return found, protected


def outcome_words(statement: str, result: Record, scope: list[tuple[Record, Record]]) -> list[Record]:
    """Find unit-bearing outcomes even when the protocol correctly records no scope quantity for them.
    Require a comparison or statistic in the words and agreement with the linked result's value and unit."""
    outcome = result.get('outcome_result')
    fields = result.get('fields')
    if not isinstance(outcome, dict) or not isinstance(fields, dict):
        return []
    unit = _unit_key(_text(fields.get('units')))
    if not unit or outcome.get('outcome_kind') == 'binary':
        return []
    precision = outcome.get('precision')
    groups = [g for g in _list(outcome.get('groups')) if isinstance(g, dict)]
    means = {_fraction(_recorded(g.get('value'), signed=True)) for g in groups} \
        if _kind(outcome, groups, unit) == 'continuous' else set()
    effect = _fraction(_recorded(outcome.get('estimate'), signed=True))
    bounds = [_fraction(_recorded(precision.get(k), signed=True)) for k in ('low', 'high')] \
        if isinstance(precision, dict) and precision.get('kind') == 'confidence_interval' else []
    found = []
    for row in quantities(statement, spans=True):
        if row['kind'] != 'duration' or _unit_key(row.get('unit')) != unit:
            continue
        part = row.get('value') or row.get('low')
        if not isinstance(part, dict) or 'span' not in part:
            continue
        if any(part['span'] == (held.get(key) or {}).get('span') for _, held in scope for key in ('value', 'low', 'high')):
            continue
        before = statement[:part['span']['start']]
        value = _fraction(part.get('decimal'))
        if value is None:
            continue
        if value in means and re.search(r'\b(?:vs\.?|versus)\s*$', before, re.IGNORECASE):
            found.append(dict(row, statistic='group mean'))
        elif value == effect and re.search(r'\b(?:difference|md|treatment effect|longer by)\s*(?:of|=|:)?\s*$', before, re.IGNORECASE):
            found.append(dict(row, statistic='difference'))
        elif -value == effect and re.search(r'\bshorter by\s*$', before, re.IGNORECASE):
            found.append(dict(row, statistic='shorter by'))
        elif bounds and value in bounds:
            match = re.search(rf'\b(?:c\.?i\.?|confidence interval)\s*[:,=]?\s*(?:({NUMBER})\s*(?:to|[{DASH}])\s*)?$',
                              before, re.IGNORECASE)
            if match and (not match[1] or [_fraction(match[1]), value] == bounds):
                found.append(dict(row, statistic='confidence interval'))
    return found


def _median_pair(text: str, value: Fraction, peers: set[Fraction]) -> bool:
    """Look for both medians in a comparison row or down a labelled median column, excluding spreads."""
    column = None
    medians: set[Fraction | None] = set()
    for line in text.splitlines():
        cells = re.sub(r'\([^()]*\)|\[[^\]]*\]', ' ', line).split('|')
        if len(cells) == 1:
            column = None
        else:
            header = [i for i, cell in enumerate(cells) if re.match(r'\s*median\b', cell, re.IGNORECASE)]
            if len(header) == 1 and not re.search(r'\d', line):
                column = header[0]
                medians.clear()
                continue
        if column is not None:
            match = re.match(r'\s*(\d+(?:\.\d+)?)\b', cells[column]) if column < len(cells) else None
            if match:
                medians.add(_fraction(match[1]))
            written = medians
        else:
            written = {_fraction(n) for n in re.findall(r'(?<![\d.])\d+(?:\.\d+)?(?!\d|\.\d)', ' '.join(cells))}
        if value in written and written & peers:
            return True
    return False


def _group_statistic(row: Record, name: str, results: list[Record], peers: list[Record]) -> bool:
    """A bare mean or median needs evidence of a group comparison in the same unit. A matching
    number by itself is insufficient, even for an outcome also measured in days."""
    unit = _unit_key(row.get('unit'))
    value = _fraction(row['value'].get('decimal'))
    if not unit or value is None:
        return False
    paired = {number for peer in peers
              if isinstance(peer, dict) and peer.get('kind') == 'duration' and _unit_key(peer.get('unit')) == unit
              and _unit_word(peer.get('statistic')) in (name, 'group ' + name, 'arm ' + name)
              and (number := _fraction(_recorded(peer.get('value')))) is not None and number != value}
    if not paired:
        return False
    for result in results:
        outcome, fields = result.get('outcome_result'), result.get('fields')
        if not isinstance(outcome, dict) or not isinstance(fields, dict) or outcome.get('outcome_kind') == 'binary':
            continue
        if _unit_key(_text(fields.get('units'))) != unit:
            continue
        groups = {_fraction(_recorded(g.get('value'), signed=True)) for g in _list(outcome.get('groups'))
                  if isinstance(g, dict)} - {None}
        if groups:
            if value in groups and groups & paired:
                return True
            continue
        if name != 'median' or 'median' not in _unit_word(_text(outcome.get('effect_measure'))):
            continue
        if any(_median_pair(_text(field) or '', value, paired)
               for field in (outcome.get('qualitative'), fields.get('value'))):
            return True
    return False


def _outcome_statistic(row: Record, results: list[Record], issues: list[Record], place: Record,
                       peers: list[Record], pairs: tuple[Record, ...] | list[Record] = ()) -> bool:
    """Keep participant and treatment statistics in scope. Check outcome durations through the assertion."""
    statistic = row.get('statistic')
    if row['kind'] != 'duration' or not statistic or SCOPE_SUBJECT.search(row.get('subject', '')):
        return False
    name = re.sub(r'[\s_‐‑–-]+', ' ', statistic.casefold().replace('.', ''))
    matched = name == 'mean' and any(_signature(pair) == _signature(row) and pair['unit'] == row['unit']
                                     and ('study_result_id' in place or pair['value']['span'] == row['value'].get('span'))
                                     for pair in pairs)
    if not matched and not EFFECT_STATISTIC.search(name) and not (
            name in ('mean', 'median') and 'value' in row and _group_statistic(row, name, results, peers)):
        return False
    issues.append({'kind': 'effect_in_scope', **place, 'statistic': statistic, 'numbers': _decimals(row),
                   'unit': row.get('unit')})
    return True


def recorded_quantities(results: list[Record], issues: list[Record],
                        scope: tuple[Record, ...] = (), statement: str = '') -> list[Record]:
    """The doses, durations, ages and sample sizes the study results record, as 1.6 quantities, each once. A row whose
    numbers are not plain decimals, whose sample size is not a whole number, or that is no quantity row the protocol
    records, is listed and left out."""
    seen, found = set(), []
    for result in results:
        recorded = result['outcome_result'] if isinstance(result.get('outcome_result'), dict) else {}
        pairs = duration_pairs(statement, result)[0] if statement and recorded.get('quantities') else []
        for index, quantity in enumerate(_list(recorded.get('quantities'))):
            if not isinstance(quantity, dict) or quantity.get('kind') not in ('dose', 'duration', 'age', 'sample_size'):
                issues.append({'kind': 'quantity_malformed', 'study_result_id': result.get('id'), 'quantity': index + 1})
                continue
            row: Record = {'kind': quantity['kind']}
            for name in ('subject', 'statistic'):
                if isinstance(quantity.get(name), str) and quantity[name].strip():
                    row[name] = quantity[name].strip()
            parts = {k: quantity.get(k) for k in ('value', 'low', 'high')
                     if _text(quantity.get(k)) is not None or _state(quantity.get(k)) is not None}
            numbers = {k: _recorded_amount(v) if _state(v) is None else None for k, v in parts.items()}
            states = {k: _state(v) for k, v in parts.items() if _state(v) is not None}
            shape = set(parts) == {'value'} if quantity['kind'] == 'sample_size' else set(parts) in ({'value'}, {'low', 'high'})
            whole = quantity['kind'] != 'sample_size' or 'value' in states or \
                numbers.get('value') is not None and Fraction(numbers['value']).denominator == 1
            if quantity['kind'] == 'sample_size' and whole and 'value' not in states:
                numbers['value'] = str(Fraction(numbers['value']).numerator)
            place = {'study_result_id': result.get('id'), 'quantity': index + 1, 'quantity_kind': quantity['kind']}
            if not shape or any(numbers[k] is None for k in parts if k not in states) or not whole:
                issues.append({'kind': 'quantity_not_decimal', **place, 'texts': {k: _text(v) for k, v in parts.items()}})
                continue
            if 'low' in numbers and 'low' not in states and 'high' not in states \
                    and Fraction(numbers['low']) > Fraction(numbers['high']):
                issues.append({'kind': 'quantity_range_reversed', **place})
                continue
            row.update({k: states.get(k, {'decimal': v}) for k, v in numbers.items()})
            unit = quantity['unit'].strip() or None if isinstance(quantity.get('unit'), str) else None
            row['unit'] = TIME_WORDS.get(unit.lower(), unit) if unit and quantity['kind'] in ('duration', 'age') else \
                unit or _unstated('unknown', 'No unit was recorded.')
            if quantity['kind'] == 'sample_size':
                population = quantity.get('analysis_population') if isinstance(quantity.get('analysis_population'), str) \
                    else None
                if population in POPULATIONS:
                    row['analysis_population'] = POPULATIONS[population]
                elif population == 'as_treated':
                    row['analysis_population'] = {'other': 'as treated'}
                elif population == 'other':
                    row['analysis_population'] = _unstated('unknown', 'Another population the study names; the record does '
                                                                      'not give its name.')
                elif population == 'not_reported':
                    row['analysis_population'] = _unstated('unreported', 'The study does not name the analysis population.')
                elif population == 'not_applicable':
                    row['analysis_population'] = _unstated('not_applicable', 'The subjects are not trial participants.')
            held = any(other.get('subject') == row.get('subject') and other.get('statistic') == row.get('statistic')
                       and _alike(row, other) for other in scope)
            if not held and _outcome_statistic(row, [result], issues, place, recorded['quantities'], pairs):
                continue
            key = (_signature(row), row.get('subject'), row.get('statistic'), json.dumps(row.get('analysis_population')))
            if key not in seen:
                seen.add(key)
                found.append(row)
    return found


def observed_scope_quantities(rows: list[Record], issues: list[Record]) -> dict[int, Record]:
    """Project result quantities into one scope, keyed by their original positions for number origins."""
    scope = dict(enumerate(rows))
    sample_sizes: dict[tuple, list[int]] = {}
    for index, row in scope.items():
        if row['kind'] == 'sample_size':
            # Resolvent keys counts by subject, unit and population, ignoring notes on unstated fields.
            key = row.get('subject'), field_key(row['unit']), field_key(row.get('analysis_population'))
            sample_sizes.setdefault(key, []).append(index)

    for first, *others in sample_sizes.values():
        if not others:
            continue
        row = dict(rows[first])
        if any(field_key(rows[i]['value']) != field_key(row['value']) for i in others):
            row['value'] = {'state': 'unknown'}
            issues.append({'kind': 'no_single_observed_sample_size', 'quantity': first + 1})
        if any(rows[i].get('statistic') != row.get('statistic') for i in others):
            row.pop('statistic', None)
        scope[first] = row
        for index in others:
            del scope[index]
    return scope


def observed_quantities(results: list[Record], studies: dict[str, Record],
                        issues: list[Record] | None = None, scope: tuple[Record, ...] = (),
                        statement: str = '') -> tuple[list[Record], list[int]]:
    """The doses, durations, ages and sample sizes of the claim's study results, each once, and the positions of those
    the text reader supplied. Recorded quantities come first. The reader adds, from each result's text, a kind that
    result records none of; a quantity of a kind the result records that no recorded row holds is listed, never
    added."""
    issues = [] if issues is None else issues
    found = recorded_quantities(results, issues, scope, statement)
    kinds: dict[Any, set] = {}
    comparable: dict[Any, list[Record]] = {}
    for result in results:
        recorded = result['outcome_result'] if isinstance(result.get('outcome_result'), dict) else {}
        rows = recorded.get('quantities') if isinstance(recorded.get('quantities'), list) else []
        key = result.get('id') if isinstance(result.get('id'), str) else None
        kinds.setdefault(key, set()).update(q['kind'] for q in rows if isinstance(q, dict) and isinstance(q.get('kind'), str))
        comparable.setdefault(key, []).extend(recorded_quantities([result], [], scope, statement))
    held = {_signature(row) for row in found}
    read = []
    for result_id, text in result_texts(results, studies):
        key = result_id if isinstance(result_id, str) else None
        written = quantities(text, spans=False)
        given = {row['kind'] for row in written if any(_signature(row) == _signature(mine) for mine in comparable.get(key, []))}
        for row in written:
            if _signature(row) in held:
                continue
            if row['kind'] in kinds.get(key, set()):
                if row['kind'] not in given and any(_comparable(row, mine) for mine in comparable.get(key, [])):
                    issues.append({'kind': 'text_disagrees_with_field', 'where': 'quantities', 'study_result_id': result_id,
                                   'quantity': row['kind'],
                                   'text': [row[k]['decimal'] for k in ('value', 'low', 'high') if k in row]})
                continue
            held.add(_signature(row))
            read.append(len(found))
            found.append(row)
    return found, read


def _comparable(written: Record, recorded: Record) -> bool:
    """Whether a quantity the result text gives measures the same thing as one the result records: the same kind and
    form, a value or a range, the same statistic and subject where both name one, and a unit in common, days and weeks
    counted together. Only such a pair can disagree, and only when the same text gives no quantity of that kind as
    recorded: a text that gives the recorded one beside others describes a second drug or phase."""
    mine, theirs = _signature(written), _signature(recorded)
    same_form = [part is None for part in mine[1]] == [part is None for part in theirs[1]]
    statistics = written.get('statistic'), recorded.get('statistic')
    subjects = [str(row['subject']).casefold() for row in (written, recorded) if row.get('subject')]
    if len(set(subjects)) > 1:
        return False
    return mine[0] == theirs[0] and mine[2] == theirs[2] and same_form and (None in statistics or len(set(statistics)) == 1)


TIME_PLURALS = {'day': 'days', 'week': 'weeks', 'month': 'months', 'year': 'years'}


def time_points(results: list[Record]) -> set[tuple]:
    """The time points the study results record, typed or in words, as durations' signatures, so a statement's "at 12
    weeks" can be read as the time point it names."""
    found = set()
    for result in results:
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        timing = recorded.get('timing') if isinstance(recorded.get('timing'), dict) else {}
        value, unit = _recorded(timing.get('value')), timing.get('unit')
        if value is not None and isinstance(unit, str) and unit in TIME_PLURALS:
            found.add(_signature({'kind': 'duration', 'value': {'decimal': value}, 'unit': TIME_PLURALS[unit]}))
        words = _text(recorded.get('time_point'))
        if words:
            found.update(_signature(row) for row in quantities(words, spans=False) if row['kind'] == 'duration')
    return found


def stated_time_quantities(statement: str, stated: list[Record], times: set[tuple], taken: list[Record] | None = None) -> list[Record]:
    """The claim's own time points for the asserted scope: each duration the statement writes that a linked study result
    records as its time point, as "during the first 4 hours" does for a result timed "First 4 hours from initiation of
    oral rehydration", with its numbers and spans, unless an asserted quantity or a value in `taken`, such as the
    outcome's typed time point, already holds those words."""
    held = [n['span'] for row in [*stated, *(taken or [])] for n in (row.get('value'), row.get('low'), row.get('high'), row)
            if isinstance(n, dict) and isinstance(n.get('span'), dict)]
    found = []
    for row in quantities(statement, spans=True):
        if row['kind'] != 'duration':
            continue
        spans = [row[k]['span'] for k in ('value', 'low', 'high') if isinstance(row.get(k), dict) and 'span' in row[k]]
        if any(a['start'] < b['end'] and b['start'] < a['end'] for a in spans for b in held):
            continue
        if _signature(row) in times and not any(_signature(row) == _signature(other) for other in found):
            found.append(row)
    return found


QUANTITY_KINDS = ('dose', 'duration', 'age', 'sample_size')
CLAIM_UNITS = ('day', 'week', 'month', 'year')
CLAIM_ORIGINS = ('randomization', 'start_of_treatment', 'end_of_treatment', 'other', 'not_reported')


def _words(statement: str, words: Any, nth: int = 0) -> int | None:
    """Where the statement writes `words`, the text a claim records a number by, the `nth` time when it writes them
    more than once, or None when it does not."""
    if not isinstance(words, str) or not words.strip():
        return None
    found = [m.start() for m in re.finditer(re.escape(words), statement)]
    return found[min(nth, len(found) - 1)] if found else None


def _span_in(statement: str, start: int, end: int, written: str) -> Record | None:
    found = [m for m in re.finditer(rf'(?<![0-9.,]){re.escape(written.strip())}(?![0-9]|[.,][0-9])', statement[start:end])]
    if len(found) != 1:
        return None
    first, last = start + found[0].start(), start + found[0].end()
    return {'start': first, 'end': last, 'text': statement[first:last]}


def _interval(row: Record) -> tuple[Fraction, Fraction] | None:
    _, scale = _scale(row['kind'], row.get('unit'))
    ends = [row.get(k) for k in (('value', 'value') if 'value' in row else ('low', 'high'))]
    if not all(isinstance(e, dict) and 'decimal' in e for e in ends):
        return None
    return Fraction(ends[0]['decimal']) * scale, Fraction(ends[1]['decimal']) * scale


def _scope_relation(row: Record, observed: list[Record]) -> tuple[str, Record | None]:
    """How a quantity the claim asserts stands to those its study results observed, by kind, unit and value and never
    by how its subject is worded: held when one observed holds it or a wider range of the same kind does, strengthened
    when it reaches beyond one it overlaps or, for a duration, runs longer than any observed, else missing."""
    mine = _interval(row)
    unit = _signature(row)[2]
    same = [h for h in observed if h['kind'] == row['kind'] and _signature(h)[2] == unit and _interval(h) is not None
            and (row.get('statistic') is None or h.get('statistic') in (None, row['statistic']))]
    if mine is None or not same:
        return 'missing', None
    low, high = mine
    for held in same:
        seen_low, seen_high = _interval(held)
        if seen_low <= low and high <= seen_high:
            return 'held', held
    for held in same:
        seen_low, seen_high = _interval(held)
        if low <= seen_high and seen_low <= high or row['kind'] == 'duration' and low > seen_high:
            return 'strengthened', held
    return 'missing', None


def _decimals(row: Record) -> list[str]:
    return [row[k]['decimal'] for k in ('value', 'low', 'high') if isinstance(row.get(k), dict) and 'decimal' in row[k]]


def sample_totals(results: list[Record]) -> list[Record]:
    """The sample sizes the linked results give without a sample size row: each result's groups' totals added, and,
    for several results, every result's size added, each result counted by its recorded sample size or else its
    groups' totals."""
    sizes = []
    for result in results:
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        rows = [q for q in _list(recorded.get('quantities')) if isinstance(q, dict) and q.get('kind') == 'sample_size']
        own = [_recorded_amount(q.get('value')) for q in rows]
        totals = [_recorded(g.get('denominator')) for g in _list(recorded.get('groups')) if isinstance(g, dict)]
        added = sum(Fraction(n) for n in totals) if totals and all(n is not None for n in totals) else None
        size = Fraction(own[0]) if len(own) == 1 and own[0] is not None else added
        sizes.append((added, size))
    found = [added for added, _ in sizes if added is not None and added.denominator == 1]
    if len(sizes) > 1 and all(size is not None for _, size in sizes):
        found.append(sum(size for _, size in sizes))
    return [{'kind': 'sample_size', 'value': {'decimal': str(n.numerator)}, 'unit': 'participants'}
            for n in dict.fromkeys(found) if n.denominator == 1]


def group_totals(results: list[Record], studies: dict[str, Record] | None = None) -> list[Record]:
    """Each group total the linked results record, as a sample size with the group's role as the group comparison
    resolves it: the recorded role, or for a group that records none, the role its description matches."""
    found = []
    for result in results:
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        named = roles(result, (studies or {}).get(result.get('study_id')))
        for group in _list(recorded.get('groups')):
            total = _recorded(group.get('denominator')) if isinstance(group, dict) else None
            if total is not None and Fraction(total).denominator == 1:
                role = group.get('role')
                if role not in ('intervention', 'comparator'):
                    role = None if role == 'unstated' else named.get(group.get('group_id'))
                found.append({'kind': 'sample_size', 'value': {'decimal': total}, 'unit': 'participants', 'role': role})
    return found


def stated_roles(value: Any) -> dict[tuple[int, int], str]:
    """Where the statement writes each group's total in a group comparison, with the group's role."""
    found = {}
    for group in _list(value.get('groups')) if isinstance(value, dict) else []:
        span = (group.get('total') or {}).get('span') if isinstance(group, dict) and isinstance(group.get('total'), dict) else None
        if isinstance(span, dict) and group.get('role') in ('intervention', 'comparator'):
            found[(span['start'], span['end'])] = group['role']
    return found


def quantity_rows(statement: str, recorded: list[Any], results: list[Record],
                  issues: list[Record], pairs: tuple[Record, ...] = ()) -> tuple[list[tuple[Record, Record]], list[Record]]:
    """Validate each recorded quantity once and separate outcome numbers before checking group roles and scope."""
    effects = []
    found, seen = [], {}
    for index, quantity in enumerate(recorded):
        place: Record = {'quantity': index + 1}
        if not isinstance(quantity, dict) or quantity.get('kind') not in QUANTITY_KINDS:
            issues.append({'kind': 'asserted_quantity_malformed', **place, 'fields': ['kind']})
            continue
        kind = quantity['kind']
        place['quantity_kind'] = kind
        parts = {k: quantity.get(k) for k in ('value', 'low', 'high') if quantity.get(k) is not None}
        numbers = {k: _recorded_amount({'value': v}) if isinstance(v, str) else None for k, v in parts.items()}
        bad = [k for k, v in numbers.items() if v is None]
        if set(parts) not in (({'value'},) if kind == 'sample_size' else ({'value'}, {'low', 'high'})) or \
                kind == 'sample_size' and not bad and Fraction(numbers['value']).denominator != 1:
            bad.append('value')
        elif 'low' in numbers and not bad and Fraction(numbers['low']) > Fraction(numbers['high']):
            bad.append('low')
        unit = quantity.get('unit')
        if not isinstance(unit, str) or not unit.strip():
            bad.append('unit')
        bad.extend(name for name in ('subject', 'statistic') if quantity.get(name) is not None
                   and not isinstance(quantity[name], str))
        population = quantity.get('analysis_population')
        if population is not None and (kind != 'sample_size' or not isinstance(population, str)
                                       or population not in (*POPULATIONS, 'as_treated', 'other', 'not_reported',
                                                             'not_applicable')):
            bad.append('analysis_population')
        words = quantity.get('words')
        occurrence = (words, tuple(numbers.items())) if isinstance(words, str) else None
        at = _words(statement, words, seen.get(occurrence, 0))
        if at is None:
            bad.append('words')
        else:
            seen[occurrence] = seen.get(occurrence, 0) + 1
        if bad:
            issues.append({'kind': 'asserted_quantity_malformed', **place, 'fields': list(dict.fromkeys(bad))})
            continue
        row: Record = {'kind': kind}
        for name in ('subject', 'statistic'):
            if isinstance(quantity.get(name), str) and quantity[name].strip():
                row[name] = quantity[name].strip()
        end = at + len(quantity['words'])
        for name, number in numbers.items():
            row[name] = {'decimal': number}
            span = _span_in(statement, at, end, parts[name])
            if span is not None:
                row[name]['span'] = span
        word = unit.strip()
        row['unit'] = TIME_WORDS.get(word.lower(), word) if kind in ('duration', 'age') else word
        if kind == 'sample_size' and population is not None:
            row['analysis_population'] = POPULATIONS.get(population) or (
                {'other': 'as treated'} if population == 'as_treated' else
                _unstated('unreported', 'The claim does not name the analysis population.') if population == 'not_reported'
                else _unstated('not_applicable', 'The subjects are not trial participants.') if population == 'not_applicable'
                else _unstated('unknown', 'Another population; the claim does not give its name.'))
        if not scope_duration(statement, row, results) and _outcome_statistic(row, results, issues, place, recorded, pairs):
            effects.append(row)
        else:
            found.append((place, row))
    return found, effects


def claimed_quantities(rows: list[tuple[Record, Record]], observed: list[Record],
                       issues: list[Record], totals: list[Record], groups: list[Record],
                       roles: dict[tuple[int, int], str]) -> list[Record]:
    """Check asserted quantities against observed scope, matching group sizes to the group's role or the total."""
    found = []
    for place, row in rows:
        kind = row['kind']
        span = (row.get('value') or {}).get('span') if kind == 'sample_size' else None
        role = (roles or {}).get((span['start'], span['end'])) if span else None
        if role is not None:
            row_pool = [*(g for g in groups if g['role'] == role), *totals]
        else:
            row_pool = [*observed, *groups, *totals] if kind == 'sample_size' else observed
        relation, held = _scope_relation(row, row_pool)
        if relation == 'strengthened':
            issues.append({'kind': 'scope_strengthened', **place, 'subject': row.get('subject'),
                           'asserted': _decimals(row), 'observed': _decimals(held), 'unit': row['unit']})
        elif relation == 'missing':
            issues.append({'kind': 'asserted_quantity_not_observed', **place, 'subject': row.get('subject'),
                           'asserted': _decimals(row), 'unit': row['unit']})
        found.append(row)
    return found


def unrecorded_quantities(statement: str, claimed: list[Record], times: set[tuple], issues: list[Record],
                          effects: list[Record]) -> None:
    """List unrecorded doses, durations and ages outside the recorded quantities, time points and outcome spans."""
    excluded = [part['span'] for effect in effects for part in (effect.get('value'), effect.get('low'), effect.get('high'))
                if isinstance(part, dict) and 'span' in part]
    for row in quantities(statement, spans=True):
        if any(isinstance(row.get(key), dict) and row[key].get('span') in excluded for key in ('value', 'low', 'high')):
            continue
        if any(_alike(row, mine) for mine in claimed) or row['kind'] == 'duration' and _signature(row) in times:
            continue
        issues.append({'kind': 'text_disagrees_with_field', 'where': 'asserted_quantities', 'quantity': row['kind'],
                       'text': _decimals(row), 'field': 'no recorded quantity'})


def claimed_time_point(statement: str, recorded: Any, results: list[Record], issues: list[Record]) -> set[tuple]:
    """The time point the claim records it asserts, as a duration's signature, so the statement's words for it are
    not read as a duration. One the statement does not write, or in a shape the protocol does not record, is listed;
    one no linked result records as its typed time point, from the same start where both give one, is listed as not
    in the result."""
    if recorded is None:
        return set()
    bad = []
    if not isinstance(recorded, dict):
        issues.append({'kind': 'asserted_time_point_malformed', 'fields': ['time_point']})
        return set()
    value = recorded.get('value')
    amount = _recorded_amount({'value': value}) if isinstance(value, str) else None
    if value is not None and amount is None:
        bad.append('value')
    unit = recorded.get('unit')
    if unit is not None and (not isinstance(unit, str) or unit not in CLAIM_UNITS):
        bad.append('unit')
    start = recorded.get('from')
    if not isinstance(start, str) or start not in CLAIM_ORIGINS:
        bad.append('from')
    if recorded.get('from_other') is not None and not isinstance(recorded['from_other'], str):
        bad.append('from_other')
    if _words(statement, recorded.get('words')) is None:
        bad.append('words')
    if bad:
        issues.append({'kind': 'asserted_time_point_malformed', 'fields': bad})
        return set()
    if amount is None or unit is None:
        return set()
    signature = _signature({'kind': 'duration', 'value': {'decimal': amount}, 'unit': TIME_PLURALS[unit]})
    typed = []
    for result in results:
        outcome = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        timing = outcome.get('timing') if isinstance(outcome.get('timing'), dict) else {}
        number, its_unit = _recorded(timing.get('value')), timing.get('unit')
        if number is not None and isinstance(its_unit, str) and its_unit in TIME_PLURALS:
            typed.append((_signature({'kind': 'duration', 'value': {'decimal': number}, 'unit': TIME_PLURALS[its_unit]}),
                          _counted_from(timing.get('from'), timing.get('from_other'))))
    unstarted = ('not_reported', None)
    claimed = _counted_from(start, recorded.get('from_other'))
    if typed and not any(seen == signature and (claimed in unstarted or origin in unstarted or same_start(origin, claimed))
                         for seen, origin in typed):
        named = {'from_other': recorded['from_other'].strip()} if start == 'other' and claimed is not None else {}
        issues.append({'kind': 'time_point_not_in_result', 'value': amount, 'unit': unit, 'from': start, **named})
    return {signature}


def _counted_from(start: Any, other: Any) -> Any:
    """A time point's start as compared by `same_start`: the listed start, another start by its name, or None for
    another start that is not named, which is compared as unstated."""
    if start != 'other':
        return start
    return {'other': other.strip()} if isinstance(other, str) and other.strip() else None


def asserted_time_point(statement: str, recorded: Any) -> Record | None:
    """The claim's recorded time point as a 1.6 typed time point, its value tied to where the claim's words for it write
    it, or None when it is not recorded in a shape the protocol holds or the words do not write its value once."""
    if not isinstance(recorded, dict) or not isinstance(recorded.get('value'), str):
        return None
    amount = _recorded_amount({'value': recorded['value']})
    unit, start, other = recorded.get('unit'), recorded.get('from'), recorded.get('from_other')
    at = _words(statement, recorded.get('words'))
    if amount is None or unit not in CLAIM_UNITS or start not in CLAIM_ORIGINS or at is None:
        return None
    span = _span_in(statement, at, at + len(recorded['words']), recorded['value'])
    if span is None:
        return None
    named = other.strip() if isinstance(other, str) and other.strip() else None
    return {'value': {'decimal': amount, 'span': span}, 'unit': unit,
            'from': start if start in ('randomization', 'start_of_treatment', 'end_of_treatment') else
            {'other': named} if start == 'other' and named else
            _unstated('unreported', 'The claim does not say what the time point is counted from.')
            if start == 'not_reported' else _unstated('unknown', 'The claim does not name the start it counts from.')}


def asserted_quantities(statement: str, observed: list[Record], issues: list[Record],
                        read: list[int] = (), times: set[tuple] = frozenset()) -> tuple[list[Record], list[int]]:
    """The doses, durations and ages the statement writes, each kept only when a study result holds the same, and the
    positions of those matched to a quantity the text reader supplied; any other has its numbers unstated. A duration
    that is a linked result's time point, as in "at 12 weeks", is that time point, which the outcome carries, and is
    left out unless a result also records it as a duration. Quantities the statement writes alike, such as two 500 mg
    doses, take the subjects the statement names in the order it names them; when their numbers differ, no subject is
    given."""
    found, from_text = [], []
    written = quantities(statement, spans=True)
    lowered = statement.casefold()

    def mentions(index: int) -> list[int]:
        subject = observed[index].get('subject')
        if not isinstance(subject, str) or not subject.strip():
            return []
        return [m.start() for m in re.finditer(re.escape(subject.casefold()), lowered)]

    for row in written:
        if row['kind'] == 'duration' and _signature(row) in times and \
                not any(_signature(held) == _signature(row) for held in observed):
            continue
        candidates = [index for index, held in enumerate(observed) if _alike(row, held)
                      and (row.get('statistic') is None or held.get('statistic') in (None, row['statistic']))]
        named = sorted((index for index in candidates if mentions(index)), key=lambda index: mentions(index)[0])
        alike = [other for other in written if _signature(other) == _signature(row)]
        if len(named) > 1 and len(alike) == len(named):
            named = [named[alike.index(row)]]
        elif len(named) > 1:
            named = []
        matched = (named or candidates or [None])[0]
        if matched is None:
            issues.append({'kind': 'quantity_not_in_result', 'quantity': row['kind'],
                           'decimals': [row[k]['decimal'] for k in ('value', 'low', 'high') if k in row]})
            row = {k: (_unstated('unknown', UNCHECKED) if k in ('value', 'low', 'high') else v) for k, v in row.items()}
        else:
            if named and 'subject' not in row:
                row['subject'] = observed[matched]['subject']
            if _signature(row)[2] != _signature(observed[matched])[2]:
                row['unit'] = observed[matched]['unit']
            if matched in read:
                from_text.append(len(found))
        found.append(row)
    return found, from_text
