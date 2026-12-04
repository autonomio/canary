"""Retrieval and screening scored against a frozen reference review, from the decisions a run saved."""
import csv
import json
import math
from pathlib import Path
import zipfile

from . import compact_bundle
from .evaluation import read_freeze, verify
from .research_spec import digest

Z_95 = 1.959963984540054
MODES = ('coverage-guided', 'screen-all')


def wilson(found: int, total: int) -> dict | None:
    """A rate with its Wilson 95% interval, or None when there is nothing to count."""
    if not total:
        return None
    p = found / total
    centre = (p + Z_95 ** 2 / (2 * total)) / (1 + Z_95 ** 2 / total)
    half = Z_95 * math.sqrt(p * (1 - p) / total + Z_95 ** 2 / (4 * total ** 2)) / (1 + Z_95 ** 2 / total)
    return {'found': found, 'total': total, 'rate': round(p, 4), 'lower': round(max(0.0, centre - half), 4),
            'upper': round(min(1.0, centre + half), 4)}


def _work(value: object) -> str:
    value = str(value or '').strip().lower()
    return value.rsplit('/', 1)[-1] if value.startswith('https://openalex.org/') else value


def _doi(value: object) -> str:
    value = str(value or '').strip().lower()
    for prefix in ('https://doi.org/', 'http://doi.org/', 'doi:'):
        if value.startswith(prefix):
            value = value[len(prefix):]
    return value


def _rows(value: object) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def run_record(bundle: str | Path) -> dict:
    """The retrieved records, screening decisions, full-text selections and unobtainable reports a run saved."""
    bundle = Path(bundle)
    if not (bundle / 'candidates.jsonl').is_file() and compact_bundle.exists(bundle):
        kept = compact_bundle.evaluation_input(bundle, 'screening')
        if kept is None:
            raise ValueError('This run was retained without its retrieved records, so retrieval and screening cannot be scored')
        return kept
    retrieved = []
    with (bundle / 'candidates.jsonl').open(encoding='utf-8', newline='\n') as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                retrieved.append({'id': row.get('id'), 'doi': row.get('doi')})
    saved = json.loads((bundle / 'paper-selection.json').read_text(encoding='utf-8'))
    selection = saved.get('selection') if isinstance(saved.get('selection'), dict) else {}
    access = json.loads((bundle / 'access.json').read_text(encoding='utf-8')) if (bundle / 'access.json').is_file() else {}
    return {'retrieved': retrieved,
            'decisions': [{'work_id': d.get('work_id'), 'decision': d.get('decision'), 'reason': d.get('reason'),
                           'decided_by': d.get('decided_by')} for d in _rows(selection.get('decisions'))],
            'selected_for_review': [i for i in selection.get('selected_for_review_ids', []) if isinstance(i, str)],
            'unavailable': [r.get('work_id') for r in _rows(access.get('excluded')) if r.get('work_id')]}


def _reference(record: dict, roots: dict[str, str | Path], key: str) -> list[dict]:
    manifest = next(m for m in record['references'] if m['id'] == 'synergy-plus')
    if verify(manifest, roots['synergy-plus'], {key}):
        raise ValueError('Reference synergy-plus no longer matches the files frozen with this evaluation')
    root = Path(roots['synergy-plus']) / key
    with (root / 'labels.csv').open(encoding='utf-8', newline='') as stream:
        labels = list(csv.DictReader(stream))
    works = {}
    with zipfile.ZipFile(root / 'works_1.zip') as archive:
        for name in archive.namelist():
            for work in json.loads(archive.read(name)):
                works[_work(work.get('id'))] = work
    rows = []
    for label in labels:
        work = works.get(_work(label['openalex_id'])) or {}
        abstract = label.get('label_abstract_included', '').strip()
        rows.append({'id': _work(label['openalex_id']), 'doi': _doi(label.get('doi')), 'title': work.get('title') or work.get('display_name'),
                     'published': work.get('publication_date'), 'included': label['label_included'] == '1',
                     'abstract_included': None if abstract == '' else abstract == '1'})
    return rows


def _case(row: dict, **extra: object) -> dict:
    return {'id': row['id'], 'doi': row['doi'] or None, 'title': row['title'], **extra}


def score(folder: str | Path, roots: dict[str, str | Path], key: str, saved: dict, mode: str = 'coverage-guided') -> dict:
    """Retrieval, final-inclusion screening and title-and-abstract agreement for one run of one frozen review."""
    record = read_freeze(folder)
    review = next((r for r in record['reviews'] if r['key'] == key), None)
    if review is None:
        raise ValueError(f'Review {key} is not in this frozen evaluation')
    if mode not in MODES:
        raise ValueError(f'Mode must be one of {", ".join(MODES)}')
    reference = _reference(record, roots, key)
    by_id = {r['id']: r for r in reference}
    by_doi = {r['doi']: r for r in reference if r['doi']}
    retrieved, outside = {}, []
    for row in saved['retrieved']:
        match = by_id.get(_work(row.get('id'))) or by_doi.get(_doi(row.get('doi')))
        if match:
            retrieved.setdefault(match['id'], _work(row.get('id')))
        else:
            outside.append(_work(row.get('id')))
    run_ids = {v: k for k, v in retrieved.items()}
    verdicts = {_work(d.get('work_id')): d for d in saved['decisions']}
    chosen = {_work(i) for i in saved['selected_for_review']}
    decisions = {run_ids[w]: d for w, d in verdicts.items() if w in run_ids}
    selected = {run_ids[w] for w in chosen if w in run_ids}
    unavailable = {run_ids[_work(i)] for i in saved['unavailable'] if _work(i) in run_ids}
    rules = record['rules']['screening']
    included = [r for r in reference if r['included']]

    def stage(row: dict) -> tuple[str, dict]:
        decision = decisions.get(row['id']) or {}
        verdict = decision.get('decision') or 'no decision'
        if verdict in rules['retained'] or row['id'] in selected:
            return 'retained', decision
        if verdict in rules['unscreened']:
            return 'unscreened', decision
        return 'excluded', decision

    cases = {'retained': [], 'excluded': [], 'unscreened': []}
    for row in included:
        if row['id'] in retrieved:
            outcome, decision = stage(row)
            cases[outcome].append(_case(row, decision=decision.get('decision'), reason=decision.get('reason'),
                                        decided_by=decision.get('decided_by'), selected_for_review=row['id'] in selected,
                                        unavailable=row['id'] in unavailable))
    eligible = sum(len(v) for v in cases.values())
    final = {'reference': 'label_included', 'denominator': f'{eligible} studies the reference review included that '
             f'this run retrieved', 'rate': wilson(len(cases['retained']), eligible), **cases}
    end = review.get('search_end_date')
    if end:
        within = [r for r in included if r['published'] and r['published'][:len(end)] <= end]
        retrieval = {'status': 'scored', 'search_end_date': end, 'search_end_source': review.get('search_end_source'),
                     'search_end_note': review.get('search_end_note'),
                     'denominator': f'{len(within)} studies the reference review included, published on or before {end}',
                     'rate': wilson(sum(r['id'] in retrieved for r in within), len(within)),
                     'found': [_case(r, unavailable=r['id'] in unavailable) for r in within if r['id'] in retrieved],
                     'missed': [_case(r) for r in within if r['id'] not in retrieved],
                     'date_unknown': [_case(r, retrieved=r['id'] in retrieved) for r in included if not r['published']],
                     'after_search_end': [_case(r, published=r['published']) for r in included
                                          if r['published'] and r['published'][:len(end)] > end]}
    else:
        retrieval = {'status': 'pending', 'reason': 'The reference review has no documented search end date in this freeze.',
                     'rate': None}
    pairs = {'agree_include': [], 'agree_exclude': [], 'canary_include_reference_exclude': [], 'canary_exclude_reference_include': []}
    unlabelled = undecided = 0
    for row in reference:
        if row['id'] not in retrieved:
            continue
        if row['abstract_included'] is None:
            unlabelled += 1
            continue
        verdict = 'include' if row['id'] in selected else (decisions.get(row['id']) or {}).get('decision')
        if verdict not in ('include', 'exclude'):
            undecided += 1
            continue
        kept = verdict == 'include'
        name = ('agree_include' if kept else 'canary_exclude_reference_include') if row['abstract_included'] else \
            ('canary_include_reference_exclude' if kept else 'agree_exclude')
        pairs[name].append(row['id'])
    compared = sum(len(v) for v in pairs.values())
    abstract = {'reference': 'label_abstract_included', 'compared': compared, 'unlabelled': unlabelled, 'unscreened': undecided,
                'agreement': wilson(len(pairs['agree_include']) + len(pairs['agree_exclude']), compared), **pairs}
    retained_outside = sorted(o for o in set(outside) if (verdicts.get(o) or {}).get('decision') in rules['retained'] or o in chosen)
    return {'freeze_id': record['id'], 'freeze_sha256': record['sha256'], 'review': key, 'mode': mode,
            'saved_sha256': digest(saved), 'retrieved_records': len(saved['retrieved']),
            'retrieved_sha256': digest(sorted(_work(r.get('id')) for r in saved['retrieved'])),
            'retrieved_in_reference': len(retrieved), 'retrieved_reference_ids': sorted(retrieved), 'retrieval': retrieval, 'screening': final,
            'abstract_screening': abstract, 'outside_reference': {'retrieved': len(outside), 'retained': retained_outside}}


def compare(record: dict, scores: list[dict]) -> dict:
    """Screening by each selection mode on the included studies both runs retrieved; pending until both modes are scored."""
    modes = {s['mode']: s for s in scores}
    missing = [m for m in MODES if m not in modes]
    if missing:
        return {'status': 'pending', 'reason': f'{" and ".join(missing).capitalize()} selection has not been scored on this review.',
                'modes': {m: s['screening']['rate'] for m, s in modes.items()}}
    if len({(s['freeze_id'], s['review']) for s in modes.values()}) != 1:
        raise ValueError('The modes were not scored against the same frozen review')
    retrieved = {m: set(s['retrieved_reference_ids']) for m, s in modes.items()}
    included = {m: {c['id'] for name in ('retained', 'excluded', 'unscreened') for c in s['screening'][name]} for m, s in modes.items()}
    both = set.intersection(*included.values())
    kept = {m: {c['id'] for c in s['screening']['retained']} & both for m, s in modes.items()}
    shared = set.intersection(*retrieved.values())
    return {'status': 'scored', 'records': {'retrieved_by_both': len(shared), **{f'retrieved_only_by_{m}': len(retrieved[m] - shared) for m in MODES}},
            'denominator': f'{len(both)} studies the reference review included that both runs retrieved',
            'modes': {m: wilson(len(kept[m]), len(both)) for m in MODES},
            'only_coverage_guided': sorted(kept['coverage-guided'] - kept['screen-all']),
            'only_screen_all': sorted(kept['screen-all'] - kept['coverage-guided']),
            'retrieved_by_one': {m: sorted(included[m] - both) for m in MODES},
            'conclusion': {'status': 'pending', 'rule': record.get('conclusion_rule'),
                           'reason': 'Conclusions are compared once both modes have saved syntheses.'}}
