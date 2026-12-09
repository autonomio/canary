"""Analyses imported from the CSV an analysis program exports: each row is one subgroup level, one model term or one
sensitivity analysis, read by column name."""
import csv
import hashlib
from pathlib import Path
from typing import TypedDict

from .investigations import NAMES, SUBJECT, head as head_of, review, slug, subject as label
from .prisma_questions import INTERFACES

COLUMNS = {
    'analysis': ('analysis', 'model', 'name'),
    'factor': ('factor', 'moderator', 'covariate'),
    'level': ('level', 'subgroup', 'group'),
    'term': ('term', ''),
    'studies': ('studies', 'study_ids'),
    'estimate': ('estimate', 'est', 'effect', 'b', 'coef'),
    'lower': ('lower', 'ci.lb', 'ci_lower', 'conf.low'),
    'upper': ('upper', 'ci.ub', 'ci_upper', 'conf.high'),
    'interval': ('interval', 'ci', '95% ci'),
    'se': ('se', 'std.error'),
    'p': ('p', 'pval', 'p.value'),
    'i2': ('i2', 'i^2', 'i.squared'),
    'tau2': ('tau2', 'tau^2', 'tau.squared'),
    'interaction_p': ('interaction_p', 'p_interaction', 'qmp'),
    'comparison': ('comparison', 'test'),
    'change': ('change', 'description'),
    'result': ('result',),
    'robustness': ('robustness',),
    'pre_specified': ('pre_specified', 'planned'),
}
NEEDED = {'subgroup': ('factor', 'level'), 'meta_regression': ('term',), 'sensitivity': ('change',)}
VALUE = {'subgroup': 'estimate', 'meta_regression': 'estimate', 'sensitivity': 'result'}
SHARED = ('factor', 'interaction_p', 'comparison', 'pre_specified')
PRECISION = ('interval', 'lower', 'upper', 'se')
INTERCEPTS = ('intrcpt', 'intercept', '(intercept)', '_cons')
MISSING = ('', 'na', 'nan', 'null')
YES, NO = ('yes', 'y', 'true', '1', 'pre-specified', 'planned'), ('no', 'n', 'false', '0', 'post hoc', 'post-hoc')


class Row(TypedDict):
    row: int
    status: str
    analysis_id: str | None
    entry: str | None
    error: str | None


class Receipt(TypedDict):
    last_entry: str
    saved: int
    rows: list[Row]
    ignored_columns: list[str]


def _table(text: str) -> tuple[list[str], list[tuple[int, list[str] | None]]]:
    """The header and each data line's cells by line number. Each line is read on its own, so a line that cannot be
    parsed is kept as None and the others are still read."""
    lines = [(n, line) for n, line in enumerate(text.lstrip('﻿').splitlines(), 1) if line.strip(' ,;\t"')]
    if not lines:
        raise ValueError('The CSV is empty')
    delimiter = max((',', ';', '\t'), key=lines[0][1].count)
    parsed: list[tuple[int, list[str] | None]] = []
    for number, line in lines:
        try:
            parsed.append((number, next(csv.reader([line], delimiter=delimiter, strict=True))))
        except csv.Error:
            parsed.append((number, None))
    if parsed[0][1] is None:
        raise ValueError('The CSV header cannot be read')
    return [h.strip().lower() for h in parsed[0][1]], parsed[1:]


def _flag(value: str | None) -> bool | None:
    if value is None:
        return None
    if value.lower() in (*YES, *NO):
        return value.lower() in YES
    raise ValueError(f'pre_specified reads {value!r}; expected yes or no')


def _cells(header_fields: dict[int, str | None], cells: list[str]) -> tuple[dict[str, str | None], dict[str, str]]:
    """A line's value for each field it gives, and the fields two of its columns give differently, which read as blank."""
    values: dict[str, str | None] = {}
    clashes: dict[str, set[str]] = {}
    for i, cell in enumerate(cells):
        field, value = header_fields[i], None if cell.strip().lower() in MISSING else cell.strip()
        if not field or value is None:
            continue
        values.setdefault(field, value)
        clashes.setdefault(field, set()).add(value)
    clashed = [f for f, seen in clashes.items() if len(seen) > 1]
    for field in clashed:
        values[field] = None
    return values, {field: f"gives {field.replace('_', ' ')} as {' and '.join(sorted(clashes[field]))}" for field in clashed}


def _row(cells: dict[str, str | None], kind: str, request: dict, clashed: set[str] = frozenset()) -> dict:
    """One row's values as the analysis records them, its precision and heterogeneity written out. Only the fields
    that place it are needed; a value it does not give is recorded as not reported, and a value it gives two ways is
    not filled in from another column or the request."""
    lower, upper, se = cells.get('lower'), cells.get('upper'), cells.get('se')
    precision = None if clashed & set(PRECISION) else (
        cells.get('interval') or (f'{lower} to {upper}' if lower and upper else f'SE {se}' if se else None))
    heterogeneity = ', '.join(f'{label} {cells[k]}' for k, label in (('i2', 'I²'), ('tau2', 'τ²')) if cells.get(k)) or None
    found = dict(cells, precision=precision, heterogeneity=heterogeneity, factor=cells.get('factor') or request.get('factor'),
                 pre_specified=_flag(cells.get('pre_specified')), clashed=clashed)
    if kind == 'sensitivity' and not found.get('result') and found.get('estimate') and 'result' not in clashed:
        found['result'] = found['estimate'] + (f' ({precision})' if precision else '')
    missing = [field for field in NEEDED[kind] if not found.get(field)]
    if missing:
        raise ValueError(f"gives no {' or '.join(missing)}")
    return found


def _studies(text: str | None) -> list[str]:
    return [s.strip() for s in (text or '').replace(',', ';').split(';') if s.strip()]


def _analysis(kind: str, name: str, rows: list[dict], request: dict) -> dict:
    """The investigation one group of rows records."""
    shared = {}
    for field in SHARED:
        seen: dict[str, str | bool] = {}
        for r in rows:
            if r.get(field) is not None:
                seen.setdefault(str(r[field]).lower(), r[field])
        values = list(seen.values())
        if len(values) > 1:
            raise ValueError(f"belongs to {name}, whose rows disagree on {field.replace('_', ' ')}")
        shared[field] = values[0] if values else None
    stated = shared['pre_specified'] is not None or any('pre_specified' in r['clashed'] for r in rows)
    planned = shared['pre_specified'] if stated else request.get('pre_specified')
    common = {'kind': kind, 'synthesis_id': request['synthesis_id'], 'name': name, 'pre_specified': planned,
              'interpretation': None, 'software': None, 'resolution': None}
    if kind == 'sensitivity':
        [row] = rows
        return {**common, 'change': row['change'], 'result': row.get('result'), 'robustness': row.get('robustness'),
                'explores_missing_results': False}
    explored = {'factor': shared['factor'] or ', '.join(r['term'] for r in rows), 'variable_level': None,
                'expected_direction': None, 'comparison': shared['comparison']}
    if kind == 'subgroup':
        return {**common, **explored, 'interaction_p': shared['interaction_p'], 'subgroups': [
            {'level': r['level'], 'study_ids': _studies(r.get('studies')), 'estimate': r.get('estimate'),
             'interval': r['precision'], 'heterogeneity': r['heterogeneity']} for r in rows]}
    return {**common, **explored, 'study_ids': list(dict.fromkeys(s for r in rows for s in _studies(r.get('studies')))),
            'terms': [{'term': r['term'], 'estimate': r.get('estimate'), 'precision': r['precision'], 'p': r.get('p')}
                      for r in rows]}


def _groups(kind: str, header: list[str], lines: list[tuple[int, list[str] | None]], request: dict,
            results: list[Row]) -> dict[str, tuple[str, list[tuple[int, dict, str | None]]]]:
    """The rows of each analysis in the file by its ID, with its name as first written. Rows group by their analysis,
    else by their factor; a sensitivity analysis is one row. A row that cannot be read is reported instead."""
    fields = {i: next((f for f, names in COLUMNS.items() if name in names), None) for i, name in enumerate(header)}
    groups: dict[str, tuple[str, list[tuple[int, dict, str | None]]]] = {}
    for number, cells in lines:
        try:
            if cells is None or len(cells) > len(header):
                raise ValueError("cannot be read as a CSV line with the header's columns")
            values, clashes = _cells(fields, cells)
            placing = [text for field, text in clashes.items() if field in (*NEEDED[kind], 'analysis')]
            if placing:
                raise ValueError('; '.join(placing))
            if kind == 'meta_regression' and (values.get('term') or '').lower() in INTERCEPTS:
                results.append(Row(row=number, status='skipped', analysis_id=None, entry=None, error=f'Line {number} is the intercept'))
                continue
            row = _row(values, kind, request, set(clashes))
            gaps = [*clashes.values(), *([] if row.get(VALUE[kind]) or VALUE[kind] in clashes else [f'gives no {VALUE[kind]}'])]
            note = f"Line {number} {'; '.join(gaps)}, recorded as not reported" if gaps else None
            name = row.get('analysis') or (row['change'] if kind == 'sensitivity' else row['factor']) or 'Model'
            if not slug(name):
                raise ValueError(f'names {name!r}, which has no letter or digit to make an ID from')
            part = {'subgroup': 'level', 'meta_regression': 'term', 'sensitivity': None}[kind]
            earlier = next((n for n, r, _ in groups.get(slug(name), ('', []))[1]
                            if part is None or r[part].lower() == row[part].lower()), None)
            if earlier is not None:
                first = groups[slug(name)][0]
                raise ValueError(f"repeats the {f'{part} {row[part]} of' if part else 'analysis'} {first} from line {earlier}")
        except ValueError as error:
            results.append(Row(row=number, status='invalid', analysis_id=None, entry=None,
                               error=f'Line {number} {error}'))
            continue
        groups.setdefault(slug(name), (name, []))[1].append((number, row, note))
    return groups


def record(workspace: str | Path, body: object, *, store: Path | None = None) -> Receipt:
    """Record each analysis in a CSV export as one decision by the named person, all in one edition. A row that cannot
    be read is reported and the others are saved; an analysis recorded before gets a new version."""
    from . import review_history
    fields = {'request_id', 'expected_last_entry', 'by', 'interface', 'synthesis_id', 'kind', 'csv', 'file_name'}
    if not isinstance(body, dict) or not fields <= set(body) or set(body) - fields - {'factor', 'pre_specified'}:
        raise ValueError('Expected the request ID, the last entry, the person importing, the interface, the synthesis, '
                         'the kind, the CSV and its file name, with an optional factor and pre_specified')
    if body['interface'] not in INTERFACES:
        raise ValueError(f"Expected the interface as one of {', '.join(INTERFACES)}")
    if not isinstance(body['kind'], str) or body['kind'] not in NEEDED:
        raise ValueError(f"Expected the kind as one of {', '.join(NEEDED)}")
    if not all(isinstance(body[k], str) and body[k].strip() for k in ('synthesis_id', 'file_name', 'csv')) \
            or SUBJECT.fullmatch(f"investigation:{body['synthesis_id']}:x") is None:
        raise ValueError('Expected the synthesis ID, file name and CSV as text, the ID without spaces, colons or slashes')
    if not isinstance(body.get('factor'), (str, type(None))) or not isinstance(body.get('pre_specified'), (bool, type(None))):
        raise ValueError('Expected the factor as text and pre_specified as true or false, when given')
    by = body['by'] if isinstance(body['by'], dict) else {}
    if not all(isinstance(by.get(k), str) and by[k].strip() for k in ('name', 'role')):
        raise ValueError('Expected the name and role of the person importing')
    person = {'kind': 'person', 'name': by['name'].strip(), 'role': by['role'].strip(), 'identity': 'self_declared'}
    header, lines = _table(body['csv'])
    fingerprint = hashlib.sha256(body['csv'].encode()).hexdigest()
    results: list[Row] = []
    groups = _groups(body['kind'], header, lines, body, results)
    ignored = [h for h in header if not any(h in names for names in COLUMNS.values())]
    sent_before = sum(e.get('batch') == body['request_id']
                      for e in review_history.edition(workspace, store=store)['entries'])
    with review_history.batch(workspace, request_id=body['request_id'], expected_last_entry=body['expected_last_entry'],
                              store=store, interface=body['interface']) as batch:
        recorded = {a['subject_id']: a for a in review({}, batch.entries())['unattached']}
        written = 0
        for analysis_id, (name, members) in groups.items():
            numbers = [n for n, _, _ in members]
            subject = f"investigation:{body['synthesis_id']}:{analysis_id}"
            previous = recorded.get(subject)
            try:
                if previous and (previous['current'] or previous['proposals']) and previous['kind'] != body['kind']:
                    raise ValueError(f"names {analysis_id}, already recorded as a {NAMES[previous['kind']].lower()}")
                if previous and previous['disputed']:
                    raise ValueError(f'names {analysis_id}, whose current entries disagree; resolve them first')
                head = head_of(previous) if previous else None
                carried = (head or {}).get('resolution') or {'resolves': [], 'how': f"Replaced by the import of {body['file_name']}."}
                standing = [e['entry_id'] for e in previous['current'] if e is not head] if previous else []
                resolves = list(dict.fromkeys([*carried['resolves'], *standing]))
                found = dict(_analysis(body['kind'], name, [r for _, r, _ in members], body),
                             resolution={'resolves': resolves, 'how': carried['how']} if resolves else None)
                entry = batch.record({
                    'subject': label(body['synthesis_id'], analysis_id), 'subject_id': subject,
                    'judgement': body['kind'], 'status': 'modified' if head else 'accepted',
                    'reason': f"Imported from {body['file_name']}.", 'evidence': [body['file_name'], f'sha256:{fingerprint}'],
                    'proposed_by': None, 'decided_by': person, 'checked_by': None, 'investigation': found},
                    replaces=head['entry_id'] if head else None)
            except (review_history.ReviewStorageError, review_history.ReviewConflict):
                raise
            except ValueError as error:
                results.extend(Row(row=n, status='invalid', analysis_id=analysis_id, entry=None,
                                   error=f'Line {n} {error}'[:300]) for n in numbers)
                continue
            written += 1
            results.extend(Row(row=n, status='replaced' if head else 'saved', analysis_id=analysis_id, entry=entry,
                               error=note) for n, _, note in members)
        if sent_before and written != sent_before:
            raise review_history.ReviewConflict('This request ID already belongs to a different submission')
        last = batch.last_entry
    results.sort(key=lambda r: r['row'])
    return Receipt(last_entry=last, saved=len({r['entry'] for r in results if r['entry']}), rows=results,
                   ignored_columns=ignored)
