"""Numbers a claim states that the research protocol does not yet record as typed values: each compared group's
events, total, proportion and role, a statistical test, and the doses, durations and ages of its scope. They are
read from the claim's words and kept only when the study result checks them; a number the result cannot check is
unstated. Issue #420 records them in the protocol and retires this reader."""
from decimal import Decimal, localcontext
import math
import re
from fractions import Fraction
from typing import Any

Record = dict[str, Any]
FIELD = 'result_field'
TEXT = 'text_checked'
NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
DASH = re.escape('-\u2013\u2212')
UNCHECKED = 'Read from the statement, but the study result does not hold it, so it is not sent.'
NO_SINGLE_RESULT = ('Read from the statement, but the claim rests on no single study result to check it against, so '
                    'it is not sent.')
NO_ROLE = "The group's description matches neither the result's intervention nor its comparator text exactly."


def _unstated(state: str, note: str) -> Record:
    return {'state': state, 'note': note}


def _text(field: Any) -> str | None:
    if isinstance(field, dict):
        field = field.get('value')
    if isinstance(field, bool):
        return None
    if isinstance(field, (int, float)):
        return str(field)
    return field if isinstance(field, str) else None


def _fraction(text: Any) -> Fraction | None:
    try:
        return Fraction(str(text).replace(',', ''))
    except (ValueError, ZeroDivisionError, TypeError):
        return None


def decimal(text: str) -> str | None:
    """A number as written, as 1.4 decimal text, or None when it has no such form."""
    found = text.replace(',', '')
    if found.startswith('.'):
        found = '0' + found
    return found if re.fullmatch(r'(0|[1-9][0-9]*)(\.[0-9]+)?', found) else None


SUPERSCRIPT = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-')
MANTISSA = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
POWER_OF_TEN = (r'(?:\s*[x×·*]\s*10\s*(?:\^\s*([+\-−]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))|[eE]([+\-−]?\d+))')
POWER = re.compile(rf'([+\-−–]?)({MANTISSA}){POWER_OF_TEN}')


def power_value(text: str) -> Fraction | None:
    """The exact signed value of a number written with a power of ten, as in 5 × 10^9, 1,000 x 10^6, 5×10⁹, 5e9 or
    −1.5 × 10^-3, or None."""
    found = POWER.fullmatch(text.strip())
    if found is None:
        return None
    exponent = found.group(3) or (found.group(4) or '').translate(SUPERSCRIPT) or found.group(5)
    value = Fraction(found.group(2).replace(',', '')) * Fraction(10) ** int(exponent.replace('−', '-'))
    return -value if found.group(1) in ('-', '−', '–') else value


def exact_decimal(value: Fraction) -> str | None:
    """A non-negative exact value as 1.4 decimal text, or None when it has no finite decimal form."""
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
    """Each place the statement writes `value` as a whole number, followed by `after`."""
    return list(re.finditer(rf'(?<![0-9.,{DASH}^])({re.escape(value)}){after}(?![0-9]|[.,][0-9])', statement))


def _stated(statement: str, value: str | None, after: str = '') -> Record | None:
    """The number `value` where the statement writes it, outside the doses, durations and ages it writes: with its span
    when written once, without when written more than once, or None when not written."""
    if value is None or decimal(value) is None:
        return None
    taken = [(n['span']['start'], n['span']['end']) for row in quantities(statement, spans=True)
             for n in (row.get('value'), row.get('low'), row.get('high')) if isinstance(n, dict) and 'span' in n]
    found = [m for m in places(statement, value, after)
             if not any(start <= m.start(1) and m.end(1) <= end for start, end in taken)]
    if not found:
        return None
    if len(found) == 1:
        return _number(statement, found[0].start(1), found[0].end(1))
    return {'decimal': decimal(value)}


def roles(result: Record, study: Record | None) -> dict[str, str | None]:
    """Each group's role, where its description is exactly the result's intervention or comparator text."""
    fields = result.get('fields') or {}
    intervention, comparator = _text(fields.get('intervention')), _text(fields.get('comparator'))
    found = {}
    for group in (study or {}).get('groups') or []:
        if not isinstance(group, dict):
            continue
        described = _text(group.get('description'))
        role = None
        if described is not None and described == intervention and described != comparator:
            role = 'intervention'
        elif described is not None and described == comparator and described != intervention:
            role = 'comparator'
        found[group.get('id')] = role
    return found


def _half_up(value: Fraction, places_after: int) -> Fraction:
    """`value`, a share that is never negative, rounded to `places_after` decimal places with halves rounded up, as
    papers round percentages."""
    scale = Fraction(10) ** places_after
    return Fraction(math.floor(value * scale + Fraction(1, 2))) / scale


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


def group_comparison(statement: str, result: Record, study: Record | None, issues: list[Record]) -> Record | None:
    """The groups' results as the statement writes them, each number checked against the study result's groups."""
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    rows = [g for g in recorded.get('groups') or [] if isinstance(g, dict)]
    if len(rows) < 2:
        return None
    named = roles(result, study)
    continuous = any(_text(g.get('standard_deviation')) is not None for g in rows)
    unit = _text((result.get('fields') or {}).get('units'))
    if not continuous and unit != '%':
        issues.append({'kind': 'group_scale_unknown', 'study_result_id': result.get('id'), 'unit': unit})
        return None
    groups, stated = [], False
    for row in rows:
        role = named.get(row.get('group_id'))
        group: Record = {'role': role if role else _unstated('unknown', NO_ROLE)}
        value, size = _text(row.get('value')), _text(row.get('denominator'))
        if continuous:
            for name, found in (('mean', _stated(statement, value)),
                                ('sd', _stated(statement, _text(row.get('standard_deviation')))),
                                ('size', _stated(statement, size))):
                if found is not None:
                    group[name] = found
        else:
            count, pair = _events(statement, value, size) if value is not None and size is not None else (None, [])
            if len(pair) == 1:
                group['events'] = _number(statement, pair[0].start(1), pair[0].end(1))
                group['total'] = _number(statement, pair[0].start(2), pair[0].end(2))
            elif pair:
                group['events'], group['total'] = {'decimal': count}, {'decimal': decimal(size)}
            else:
                found = _stated(statement, size)
                if found is not None:
                    group['total'] = found
            share = _stated(statement, value, r'\s*%')
            if share is not None:
                group['proportion'] = share
        stated = stated or len(group) > 1
        groups.append(group)
    if not stated:
        return None
    found = {'type': 'group_comparison', 'outcome_kind': 'continuous' if continuous else 'binary', 'groups': groups}
    if any('proportion' in g for g in groups):
        found['proportion_scale'] = 'percent'
    return found


TEST = re.compile(rf'\b[pP]\s*(=|<)\s*((?:\d*\.\d+|\d+)(?:{POWER_OF_TEN})?)(?![0-9])')


def _test_value(written: str) -> Fraction | None:
    return power_value(written) if POWER.fullmatch(written) else _fraction(written)


def _test_number(statement: str, start: int, end: int) -> Record:
    written = statement[start:end]
    if not POWER.fullmatch(written):
        return _number(statement, start, end)
    value = power_value(written)
    exact = exact_decimal(value) if value is not None else None
    return {'decimal': exact, 'span': {'start': start, 'end': end, 'text': written}} if exact else {'decimal': None}


def test(statement: str, result: Record | None, issues: list[Record]) -> Record | None:
    """The statement's p-value, when the study result's recorded text holds the same comparison and value."""
    written = list(TEST.finditer(statement))
    if not written:
        return None
    if len(written) > 1:
        issues.append({'kind': 'several_tests_in_claim', 'count': len(written)})
        return _unstated('unknown', 'The statement reports more than one test.')
    comparison = written[0].group(1)
    number = _test_number(statement, written[0].start(2), written[0].end(2))
    if number['decimal'] is None:
        issues.append({'kind': 'test_unreadable', 'text': written[0].group(2)})
        return _unstated('unknown', 'The statement writes a p-value that cannot be read as a decimal.')
    if result is None:
        issues.append({'kind': 'test_without_one_result', 'comparison': comparison, 'decimal': number['decimal']})
        return _unstated('unknown', NO_SINGLE_RESULT)
    recorded = (result or {}).get('outcome_result') if isinstance((result or {}).get('outcome_result'), dict) else {}
    held = ' '.join(t for t in (_text(recorded.get('qualitative')), _text(recorded.get('precision'))) if t)
    exact = Fraction(number['decimal'])
    if not any(m.group(1) == comparison and _test_value(m.group(2)) == exact for m in TEST.finditer(held)):
        issues.append({'kind': 'test_not_in_result', 'comparison': comparison, 'decimal': number['decimal']})
        return _unstated('unknown', UNCHECKED)
    return {'comparison': comparison, 'value': number}


DOSE_UNITS = r'mg|g|µg|μg|mcg|CFU|IU'
TIME_UNITS = {'day': 'days', 'week': 'weeks', 'month': 'months'}
READERS = [
    ('age', re.compile(rf'aged\s+({NUMBER})\s*[{DASH}]\s*({NUMBER})\s+years'), 'range', 'years'),
    ('age', re.compile(rf'mean age\s+({NUMBER})\s+years'), 'mean', 'years'),
    ('dose', re.compile(rf'(?<![0-9.,])({NUMBER})\s*(?:[x×·]\s*10\s*(?:\^\s*([+\-−]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))'
                        rf'|[eE]([+\-]?\d+))\s*(CFU)\b'), 'notation', None),
    ('dose', re.compile(rf'(?<![0-9.,^eE{DASH}])({NUMBER})\s*({DOSE_UNITS})\b'), 'value', None),
    ('duration', re.compile(rf'(?<![0-9.,])({NUMBER})\s*[{DASH}]\s*({NUMBER})[\s-]+(day|week|month)s?\b', re.IGNORECASE),
     'range', None),
    ('duration', re.compile(rf'(?<![0-9.,{DASH}])({NUMBER})[\s-]+(day|week|month)s?\b', re.IGNORECASE), 'value', None),
]


def quantities(text: str, *, spans: bool) -> list[Record]:
    """Each dose, duration and age the text writes, in order, with spans when `spans`."""
    found = []
    for kind, pattern, form, unit in READERS:
        for match in pattern.finditer(text):
            number = (lambda i: _number(text, match.start(i), match.end(i))) if spans else \
                (lambda i: {'decimal': decimal(match.group(i))})
            if form == 'range':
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
            found.append(row)
    return sorted(found, key=_start)


def _start(row: Record) -> int:
    first = row.get('value') or row.get('low') or {}
    return (first.get('span') or {}).get('start', 0)


def _overlaps(row: Record, other: Record) -> bool:
    mine = [n['span'] for n in (row.get('value'), row.get('low'), row.get('high')) if isinstance(n, dict) and 'span' in n]
    theirs = [n['span'] for n in (other.get('value'), other.get('low'), other.get('high')) if isinstance(n, dict) and 'span' in n]
    return any(a['start'] < b['end'] and b['start'] < a['end'] for a in mine for b in theirs)


def _signature(row: Record) -> tuple:
    parts = tuple(_fraction(row[k]['decimal']) if isinstance(row.get(k), dict) and 'decimal' in row[k] else None
                  for k in ('value', 'low', 'high'))
    return row['kind'], parts, row['unit'], row.get('statistic')


def result_texts(results: list[Record], studies: dict[str, Record]) -> list[str]:
    """The text a study result records its scope in: its intervention, comparator, setup, conditions and time
    point, and its study's population and groups."""
    found = []
    for result in results:
        fields = result.get('fields') or {}
        for name in ('intervention', 'comparator', 'setup', 'conditions', 'sample_size'):
            found.append(_text(fields.get(name)))
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        found.append(_text(recorded.get('time_point')))
        study = studies.get(result.get('study_id')) or {}
        characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
        found.extend(_text(characteristics.get(k)) for k in ('population', 'setting'))
        found.extend(_text(g.get('description')) for g in study.get('groups') or [] if isinstance(g, dict))
    return [t for t in found if t]


def observed_quantities(results: list[Record], studies: dict[str, Record]) -> list[Record]:
    """The doses, durations and ages the study results' scope text writes, each once."""
    seen, found = set(), []
    for text in result_texts(results, studies):
        for row in quantities(text, spans=False):
            if _signature(row) not in seen:
                seen.add(_signature(row))
                found.append(row)
    return found


def asserted_quantities(statement: str, observed: list[Record], issues: list[Record]) -> list[Record]:
    """The doses, durations and ages the statement writes, each kept only when a study result writes the same; any
    other has its numbers unstated."""
    held = {_signature(row) for row in observed}
    found = []
    for row in quantities(statement, spans=True):
        if _signature(row) not in held:
            issues.append({'kind': 'quantity_not_in_result', 'quantity': row['kind'],
                           'decimals': [row[k]['decimal'] for k in ('value', 'low', 'high') if k in row]})
            row = {k: (_unstated('unknown', UNCHECKED) if k in ('value', 'low', 'high') else v) for k, v in row.items()}
        found.append(row)
    return found
