"""Extracted study results scored against a frozen reference: matched by paper, outcome and arm, then compared by field."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from typing import Any

from . import compact_bundle
from .evaluation import read_freeze, verify
from .evaluation_screening import wilson
from .research_spec import digest
from .study_table import _unit

ARMS = ('intervention', 'comparator')
FIELDS = {'binary': {'events': 'value', 'group_size': 'denominator'},
          'continuous': {'mean': 'value', 'standard_deviation': 'standard_deviation', 'group_size': 'denominator'}}
COUNTS = ('events', 'group_size')
NOT_RECORDED = {'standard_deviation': "This run's study table predates group standard deviations, so it has none to "
                                      'compare.'}
REFERENCE_FILE = 'evaluation/data/annotated_rct_dataset.json'


def _name(text: object) -> str:
    return ' '.join(re.sub(r'[^\w\s]', ' ', str(text or '').casefold()).split())


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value: object) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _text(field: object) -> str | None:
    if not isinstance(field, dict):
        return None
    return field.get('text') if 'text' in field else field.get('value')


def _passages(field: object) -> list[str]:
    if not isinstance(field, dict):
        return []
    return list(field.get('passage_ids') or field.get('paragraph_ids') or [])


def _blank(value: object) -> bool:
    return value is None or not str(value).strip()


def _keys(reference: dict) -> list[str]:
    paper = _mapping(reference.get('paper'))
    extra = _mapping(paper.get('extra'))
    found = {str(reference.get('id') or '').lower()}
    if paper.get('doi'):
        found.add(re.sub(r'^https?://doi\.org/', '', str(paper['doi']).strip().lower()))
    places = ' '.join(str(v) for v in (paper.get('url'), reference.get('text_url'), extra.get('local_source'), extra.get('local_file')) if v)
    found.update(m.lower() for m in re.findall(r'pmc\d+', places, re.I))
    found.update(m.lower() for m in re.findall(r'openalex\.org/(w\d+)', places, re.I))
    return sorted(k for k in found if k)


def run_results(bundle: str | Path) -> list[dict]:
    """The study results a run saved, with the papers, outcome, unit, time point and named groups of each."""
    bundle = Path(bundle)
    if not (bundle / 'answer.json').is_file() and compact_bundle.exists(bundle):
        kept = compact_bundle.evaluation_input(bundle, 'extraction')
        if kept is None:
            raise ValueError('This run was retained without its study results as saved, so extraction cannot be scored')
        return kept
    graph = json.loads((bundle / 'answer.json').read_text(encoding='utf-8'))
    references = {r.get('id'): r for r in _rows(graph.get('references'))}
    outcomes = {o.get('id'): o.get('name') for o in _rows(graph.get('protocol_outcomes'))}
    groups = {s.get('id'): {g.get('id'): _text(g.get('description')) for g in _rows(s.get('groups'))} for s in _rows(graph.get('studies'))}
    found = []
    for result in _rows(graph.get('study_results')):
        recorded, linked, fields = (_mapping(result.get(name)) for name in ('outcome_result', 'outcome', 'fields'))
        names = groups.get(result.get('study_id'), {})
        found.append({'id': result.get('id'), 'study_id': result.get('study_id'),
                      'papers': sorted({k for rid in result.get('reference_ids', []) for k in _keys(references.get(rid) or {'id': rid})}),
                      'outcome': _text(fields.get('outcome')) or linked.get('name') or outcomes.get(linked.get('id')),
                      'unit': _text(fields.get('units')), 'time_point': _text(recorded.get('time_point')),
                      'unit_passage_ids': _passages(fields.get('units')),
                      'time_point_passage_ids': _passages(recorded.get('time_point')),
                      'groups': [{'group_id': g.get('group_id'), 'name': names.get(g.get('group_id')),
                                  'value': _text(g.get('value')), 'denominator': _text(g.get('denominator')),
                                  **({'standard_deviation': _text(g.get('standard_deviation'))}
                                     if 'standard_deviation' in g else {}),
                                  **({'events': _text(g.get('events'))} if 'events' in g else {}),
                                  'passage_ids': sorted({*_passages(g.get('value')), *_passages(g.get('denominator')),
                                                         *_passages(g.get('standard_deviation')), *_passages(g.get('events'))})}
                                 for g in _rows(recorded.get('groups'))]})
    return found


def _predating(name: str, reason: str, predating: set[tuple[str, str]], scored: bool) -> str:
    """Why a field is not compared for results recorded before Canary recorded it: for the whole run, or for those
    results only when later results were scored."""
    if not scored:
        return reason
    count = len({result for found, result in predating if found == name})
    return (f"{count} matched {'result was' if count == 1 else 'results were'} recorded before group standard "
            'deviations, so theirs are not compared.')


def _load(path: Path, default: Any) -> Any:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def papers_read(bundle: str | Path) -> list[str]:
    """Every paper the run obtained and recorded a full-paper review of, by the same identifiers as its results,
    whether or not it extracted any result from it."""
    bundle = Path(bundle)
    if not (bundle / 'paper-selection.json').is_file() and compact_bundle.exists(bundle):
        kept = compact_bundle.evaluation_input(bundle, 'papers_read')
        if kept is None:
            raise ValueError('This run was retained without the papers it read, so extraction cannot be scored')
        return kept
    if not (bundle / 'paper-selection.json').is_file():
        raise ValueError('The run saved no full-paper review records, so the papers it read are unknown')
    reviewed = {r.get('work_id') for r in _rows(_load(bundle / 'paper-selection.json', {}).get('reviewed_papers'))}
    source = next((p for p in (bundle / 'common', bundle / 'research') if (p / 'passages').is_dir()), bundle)
    obtained = {r.get('id'): r for r in _rows(_load(source / 'references.json', []))}
    for path in sorted((source / 'download-receipts').glob('*.json')):
        receipt = _load(path, {})
        disposition = receipt.get('disposition')
        receipt = disposition if isinstance(disposition, dict) else receipt
        if receipt.get('status') in ('downloaded_full_paper', 'source_retrieved') and isinstance(receipt.get('reference'), dict):
            obtained.setdefault(receipt['reference'].get('id'), receipt['reference'])
    cited = {r.get('id'): r for r in _rows(_load(bundle / 'answer.json', {}).get('references'))}
    found = set()
    for identifier in reviewed:
        if not isinstance(identifier, str) or not (identifier in obtained or identifier in cited):
            continue
        saved = obtained.get(identifier, {})
        found.update(_keys({'id': identifier, 'text_url': saved.get('url'),
                            'paper': {'doi': saved.get('doi'), 'url': saved.get('record_url'),
                                      'extra': {'local_source': saved.get('local_source')}}}))
        found.update(_keys(cited.get(identifier, {'id': identifier})))
    return sorted(found)


def reference_records(record: dict, roots: dict[str, str | Path]) -> list[dict]:
    """The frozen split of the extraction reference, or the articles sampled from it when the freeze drew a sample, read
    only from the file pinned with the evaluation."""
    manifest = next(m for m in record['references'] if m['id'] == 'yun-2024-rct-extraction')
    if verify(manifest, roots['yun-2024-rct-extraction']):
        raise ValueError('Reference yun-2024-rct-extraction no longer matches the files frozen with this evaluation')
    rows = json.loads((Path(roots['yun-2024-rct-extraction']) / REFERENCE_FILE).read_text(encoding='utf-8'))
    sample = set((record.get('extraction_sample') or {}).get('papers') or ())
    found = []
    for row in rows:
        if row.get('split') != record['extraction_split'] or (sample and f"pmc{row.get('pmcid')}" not in sample):
            continue
        kind = row.get('outcome_type')
        found.append({'id': row.get('id'), 'paper': f"pmc{row.get('pmcid')}", 'outcome': row.get('outcome'), 'type': kind,
                      'intervention': row.get('intervention'), 'comparator': row.get('comparator'),
                      'values': {arm: {name: '' if _blank(row.get(f'{arm}_{name}')) else str(row[f'{arm}_{name}']).strip()
                                       for name in FIELDS.get(kind, {})} for arm in ARMS},
                      **{name: row[name] for name in ('unit', 'time_point') if row.get(name)}})
    return found


LEADING_NUMBER = re.compile(r'\s*([-+\u2212\u2013]?)\s*(\d[\d,]*(?:\.\d+)?|\.\d+)(?=$|[\s(;,])')


def _number(text: object) -> Decimal | None:
    found = LEADING_NUMBER.match(str(text))
    if not found:
        return None
    try:
        value = Decimal(('-' if found.group(1) in ('-', '\u2212', '\u2013') else '') + found.group(2).replace(',', ''))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _agrees(name: str, reference: str, recorded: object) -> bool:
    expected, given = _number(reference), _number(recorded)
    if expected is None or given is None:
        return False
    if name in COUNTS:
        return expected == given
    exponent = expected.as_tuple().exponent
    return abs(expected - given) <= Decimal(5) * Decimal(10) ** (exponent - 1) if isinstance(exponent, int) else False


def _judged(pairing: dict, row: dict | None, results: list[dict], accepted: bool) -> dict:
    result = next((r for r in results if r['id'] == pairing.get('study_result_id')), None)
    groups = {g['group_id']: g['name'] for g in (result or {}).get('groups', [])}
    return dict(pairing, accepted=accepted, reference={k: (row or {}).get(k) for k in ('outcome', 'intervention', 'comparator')},
                canary={'outcome': result['outcome'], 'intervention': groups.get(pairing.get('intervention_group_id')),
                        'comparator': groups.get(pairing.get('comparator_group_id'))} if result else None)


def score(folder: str | Path, roots: dict[str, str | Path], results: list[dict], *, papers_read: list[str] | None = None,
          judged: list[dict] | None = None) -> dict:
    """Matched results, then agreement, wrong values and missing values by field, for one run against the frozen split.
    A reference record no result matches by name takes the pairing a language model gave it, when that pairing names one
    result on the same paper and two of its groups."""
    record = read_freeze(folder)
    reference = reference_records(record, roots)
    unevaluated = dict(next(m for m in record['references'] if m['id'] == 'yun-2024-rct-extraction').get('fields', {}).get('unevaluated', {}))
    read = {k for r in results for k in r['papers']} | set(papers_read or ())
    on_read = [r for r in reference if r['paper'] in read]
    repeats = Counter((r['paper'], _name(r['outcome']), _name(r['intervention']), _name(r['comparator'])) for r in on_read)
    duplicates = [r['id'] for r in on_read if repeats[(r['paper'], _name(r['outcome']), _name(r['intervention']), _name(r['comparator']))] > 1]
    candidates = {}
    for row in on_read:
        if row['id'] in duplicates:
            continue
        options = []
        for result in results:
            if row['paper'] not in result['papers'] or _name(result['outcome']) != _name(row['outcome']):
                continue
            arms = [[g for g in result['groups'] if _name(g['name']) == _name(row[arm])] for arm in ARMS]
            options.extend((result, a, b) for a in arms[0] for b in arms[1] if a['group_id'] != b['group_id'])
        candidates[row['id']] = [(*option, 'name') for option in options]
    pairings = {p['reference_id']: p for p in judged or []}
    accepted = {}
    for row in on_read:
        pairing = pairings.get(row['id'])
        if row['id'] in duplicates or candidates[row['id']] or not pairing or not pairing.get('study_result_id'):
            continue
        result = next((r for r in results if r['id'] == pairing['study_result_id'] and row['paper'] in r['papers']), None)
        arms = [next((g for g in (result or {}).get('groups', []) if g['group_id'] == pairing.get(f'{arm}_group_id')), None) for arm in ARMS]
        accepted[row['id']] = bool(result and all(arms) and arms[0]['group_id'] != arms[1]['group_id'])
        if accepted[row['id']]:
            candidates[row['id']] = [(result, *arms, 'judge')]
    claimed = Counter(r['id'] for options in candidates.values() for r in {o[0]['id']: o[0] for o in options}.values())
    matched, ambiguous, unmatched = [], [], []
    for row in on_read:
        if row['id'] in duplicates:
            continue
        options = candidates[row['id']]
        if not options:
            on_paper = [r for r in results if row['paper'] in r['papers']]
            outcome = any(_name(r['outcome']) == _name(row['outcome']) for r in on_paper)
            pairing = pairings.get(row['id'])
            unmatched.append({'reference_id': row['id'], 'paper': row['paper'], 'outcome': row['outcome'],
                              'intervention': row['intervention'], 'comparator': row['comparator'],
                              'reason': 'arm' if outcome else 'outcome' if on_paper else 'paper',
                              **({'judged': pairing['reason'], 'judged_accepted': accepted.get(row['id'], False)} if pairing else {})})
        elif len(options) > 1 or claimed[options[0][0]['id']] > 1:
            ambiguous.append({'reference_id': row['id'], 'paper': row['paper'], 'outcome': row['outcome'],
                              'study_result_ids': sorted({o[0]['id'] for o in options})})
        else:
            matched.append((row, *options[0]))
    fields = {}
    predating = set()

    def tally(name: str, outcome: str, example: dict) -> None:
        entry = fields.setdefault(name, {'agree': 0, 'wrong': 0, 'missing': 0, 'reference_empty': 0, 'examples': []})
        entry[outcome] += 1
        if outcome != 'agree':
            entry['examples'].append({'outcome': outcome, **example})

    for row, result, *groups, how in matched:
        records = {slot for g in result['groups'] for slot in ('value', 'events', 'standard_deviation', 'denominator') if slot in g}
        owner = {'reference_id': row['id'], 'paper': row['paper'], 'reference_outcome': row['outcome'], 'study_result_id': result['id'],
                 'matched_by': how}
        for arm, group in zip(ARMS, groups):
            for name, slot in FIELDS.get(row['type'], {}).items():
                slot = 'events' if name == 'events' and 'events' in records else slot
                if slot not in records:
                    predating.add((name, result['id']))
                    continue
                expected, given = row['values'][arm][name], group.get(slot)
                example = {**owner, 'arm': arm, 'group_id': group['group_id'], 'reference': expected or None,
                           'canary': given, 'passage_ids': group['passage_ids']}
                if not expected:
                    if not _blank(given):
                        tally(name, 'reference_empty', example)
                elif _blank(given):
                    tally(name, 'missing', example)
                else:
                    tally(name, 'agree' if _agrees(name, expected, given) else 'wrong', example)
        for name, check in (('unit', lambda a, b: _unit(a) == _unit(b)), ('time_point', lambda a, b: _name(a) == _name(b))):
            if name in row:
                given = result.get(name)
                example = {**owner, 'reference': row[name], 'canary': given, 'passage_ids': result.get(f'{name}_passage_ids', [])}
                tally(name, 'missing' if _blank(given) else 'agree' if check(row[name], given) else 'wrong', example)
    for name in ('unit', 'time_point'):
        if name in fields:
            unevaluated.pop(name, None)
    scored = len(matched) + len(unmatched)
    rows = {r['id']: r for r in on_read}
    return {'freeze_id': record['id'], 'freeze_sha256': record['sha256'], 'split': record['extraction_split'],
            'papers': (record.get('extraction_sample') or {}).get('papers'), 'saved_sha256': digest(results), 'reference_records': len(reference), 'on_papers_read': len(on_read),
            'not_read': len(reference) - len(on_read), 'duplicates': duplicates, 'ambiguous': ambiguous,
            'results': {'denominator': f'{scored} reference results on papers this run read, excluding duplicates and '
                                       'ambiguous matches', 'matched': wilson(len(matched), scored),
                        'matched_by': {how: sum(m[-1] == how for m in matched) for how in ('name', 'judge')}, 'unmatched': unmatched},
            'judged': [_judged(p, rows.get(p['reference_id']), results, accepted.get(p['reference_id'], False)) for p in judged or []],
            'fields': fields, 'unevaluated': {**unevaluated, **{name: _predating(name, reason, predating, name in fields)
                                                                for name, reason in NOT_RECORDED.items()
                                                                if any(found == name for found, _ in predating)
                                                                or (name not in fields and not any(
                                                                    name in g for r in results for g in r['groups']))}}}
