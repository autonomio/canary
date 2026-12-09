"""Retrieval and screening scored against a frozen reference review, from the decisions a run saved."""
import csv
import json
import math
from pathlib import Path
import re
import zipfile

from . import compact_bundle
from .evaluation import read_freeze, verify
from .research_spec import digest

Z_95 = 1.959963984540054
MODES = ('coverage-guided', 'screen-all')
DIFFERENCES = {'md', 'smd', 'rd', 'wmd', 'hedges g', 'cohen d'}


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


def _number(value: object) -> bool:
    from .meta_analysis import usable
    return usable(value)


def _figure(value: object) -> float | None:
    from .meta_analysis import figure
    return figure(value)


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def measure_family(effect_measure: object) -> str | None:
    """Whether an effect measure is a difference, with no effect at zero, or a ratio, with no effect at zero only on the
    log scale; None for any other or unstated measure."""
    words = ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(effect_measure or '').casefold()).split())
    if any(term in words for term in ('ratio', 'relative risk')):
        return 'ratio'
    if 'difference' in words or words in DIFFERENCES:
        return 'difference'
    return None


def _on_analysis_scale(synthesis: dict, primary: dict | None, results: dict) -> bool:
    family = measure_family(synthesis.get('effect_measure'))
    if primary is None or family is None:
        return False
    if family == 'difference':
        return True
    from .synthesis import reproduce
    checks = [c for c in reproduce(synthesis, results) if c.get('model') == primary.get('model')]
    return bool(checks) and checks[0]['status'] in ('reproduced', 'incomplete') and not checks[0]['differences']


def syntheses(graph: dict) -> list[dict]:
    """Each synthesis a run saved: what it compares, its primary estimate when it is on the analysis scale, the direction
    it states and the works its study results come from. A difference's estimate is on that scale as recorded; a ratio's
    only when Canary reproduced the primary analysis from study inputs, which the protocol records on the log scale."""
    references = {r.get('id'): r for r in _rows(graph.get('references'))}
    results = {r.get('id'): r for r in _rows(graph.get('study_results'))}
    found = []
    for synthesis in _rows(graph.get('syntheses')):
        statistics = synthesis.get('statistics') if isinstance(synthesis.get('statistics'), dict) else {}
        explanation = synthesis.get('explanation') if isinstance(synthesis.get('explanation'), dict) else {}
        primary = next((a for a in _rows(statistics.get('analyses')) if a.get('primary') is True
                        and all(_number(a.get(k)) for k in ('estimate', 'lower', 'upper'))), None)
        if not _on_analysis_scale(synthesis, primary, results):
            primary = None
        keys = set()
        for result_id in synthesis.get('study_result_ids') or []:
            for reference_id in (results.get(result_id) or {}).get('reference_ids') or []:
                paper = (references.get(reference_id) or {}).get('paper') or {}
                keys.update(k for k in (_work(reference_id), _work(paper.get('url')), _doi(paper.get('doi'))) if k)
        found.append({'id': synthesis.get('id'), 'outcome': _text(synthesis.get('outcome')),
                      'comparison': _text(synthesis.get('comparison')),
                      'method': _text((synthesis.get('method') or {}).get('kind') if isinstance(synthesis.get('method'), dict) else None),
                      'effect_measure': _text(synthesis.get('effect_measure')),
                      'estimate': {k: _figure(primary[k]) for k in ('estimate', 'lower', 'upper')} if primary else None,
                      'scale': 'analysis' if primary else None,
                      'direction': _text(statistics.get('direction')) or _text(explanation.get('direction')),
                      'works': sorted(keys)})
    return found


def run_record(bundle: str | Path) -> dict:
    """The retrieved records, screening decisions, full-text selections, unobtainable reports and syntheses a run saved."""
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
    graph = json.loads((bundle / 'answer.json').read_text(encoding='utf-8')) if (bundle / 'answer.json').is_file() else None
    return {'retrieved': retrieved, 'syntheses': syntheses(graph) if isinstance(graph, dict) else None,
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
    attempted = {_work(i) for i in saved['unavailable']}
    chosen = {_work(i) for i in saved['selected_for_review']} | attempted
    decisions = {run_ids[w]: d for w, d in verdicts.items() if w in run_ids}
    selected = {run_ids[w] for w in chosen if w in run_ids}
    unavailable = {run_ids[w] for w in attempted if w in run_ids}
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
    recorded = saved.get('syntheses')
    synthesised = None if recorded is None else [
        dict({k: v for k, v in s.items() if k != 'works'}, estimate=s['estimate'] if s.get('scale') == 'analysis' else None,
             reference_ids=sorted({m['id'] for m in (by_id.get(w) or by_doi.get(w) for w in s['works']) if m}))
        for s in recorded]
    retained_outside = sorted(o for o in set(outside) if (verdicts.get(o) or {}).get('decision') in rules['retained'] or o in chosen)
    return {'freeze_id': record['id'], 'freeze_sha256': record['sha256'], 'review': key, 'mode': mode,
            'saved_sha256': digest(saved), 'retrieved_records': len(saved['retrieved']),
            'retrieved_sha256': digest(sorted(_work(r.get('id')) for r in saved['retrieved'])),
            'retrieved_in_reference': len(retrieved), 'retrieved_reference_ids': sorted(retrieved), 'retrieval': retrieval, 'screening': final,
            'abstract_screening': abstract, 'syntheses': synthesised, 'outside_reference': {'retrieved': len(outside), 'retained': retained_outside}}


def _words(value: object) -> str:
    return ' '.join(str(value or '').casefold().split())


def same_comparison(a: dict, b: dict) -> bool:
    """Two syntheses name the same outcome and comparison, ignoring case and spacing."""
    return bool(a['outcome'] or a['comparison']) and (_words(a['outcome']), _words(a['comparison'])) == (_words(b['outcome']), _words(b['comparison']))


def _included(score: dict) -> set[str]:
    return {c['id'] for name in ('retained', 'excluded', 'unscreened') for c in score['screening'][name]}


def changed_syntheses(scores: dict[str, dict]) -> tuple[list[str], list[dict], list[dict]] | None:
    """Included studies both runs retrieved that only screen-all retained, the screen-all syntheses that use them, and
    the coverage-guided syntheses; None when either run kept no syntheses."""
    if any(scores[m].get('syntheses') is None for m in MODES):
        return None
    both = set.intersection(*(_included(scores[m]) for m in MODES))
    kept = {m: {c['id'] for c in scores[m]['screening']['retained']} & both for m in MODES}
    added = sorted(kept['screen-all'] - kept['coverage-guided'])
    using = [s for s in scores['screen-all']['syntheses'] if set(s['reference_ids']) & set(added)]
    return added, using, scores['coverage-guided']['syntheses']


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


def _significant(estimate: dict) -> bool:
    return estimate['lower'] > 0 or estimate['upper'] < 0


def needs_model(synthesis: dict, guided: list[dict]) -> bool:
    """Whether pairing or comparing this synthesis needs the frozen model: it has no single counterpart by name, or the
    pair lacks an estimate on either side, so only the directions they state can be compared."""
    named = [g for g in guided if same_comparison(synthesis, g)]
    return len(named) != 1 or not (synthesis['estimate'] and named[0]['estimate'])


def _difference(synthesis: dict, counterpart: dict | None, pairing: dict | None, named: bool, added: list[str]) -> dict:
    entry = {'synthesis_id': synthesis['id'], 'outcome': synthesis['outcome'], 'comparison': synthesis['comparison'],
             'studies_only_screen_all_kept': sorted(set(synthesis['reference_ids']) & set(added)),
             'counterpart_id': counterpart['id'] if counterpart else None,
             'paired_by': None if counterpart is None else 'name' if named else 'model',
             'reason': (pairing or {}).get('reason')}
    if counterpart is None:
        return dict(entry, compared_by=None, direction_changed=None, significance_changed=None, changed=None,
                    note='The coverage-guided run recorded no synthesis of this comparison.')
    orientation = 'same' if named else (pairing or {}).get('orientation', 'unclear')
    if synthesis['estimate'] and counterpart['estimate']:
        mine, theirs = synthesis['estimate'], dict(counterpart['estimate'])
        if orientation == 'reversed':
            theirs = {'estimate': -theirs['estimate'], 'lower': -theirs['upper'], 'upper': -theirs['lower']}
        direction = None if orientation == 'unclear' else _sign(mine['estimate']) != _sign(theirs['estimate'])
        significance = _significant(mine) != _significant(theirs)
        entry.update(compared_by='estimates', screen_all=synthesis['estimate'], coverage_guided=counterpart['estimate'],
                     direction_changed=direction, significance_changed=significance)
    else:
        stated = (pairing or {}).get('direction')
        entry.update(compared_by='stated directions', screen_all=synthesis['direction'], coverage_guided=counterpart['direction'],
                     direction_changed={'same': False, 'opposite': True}.get(stated), significance_changed=None)
    flags = [entry['direction_changed'], entry['significance_changed']]
    entry['changed'] = True if True in flags else None if entry['direction_changed'] is None else False
    return entry


def conclusion(record: dict, scores: dict[str, dict], pairings: list[dict] | None = None) -> dict:
    """Whether screen-all selection changed the review's answer, by the rule frozen before the runs."""
    rule = record.get('conclusion_rule')
    found = changed_syntheses(scores)
    if found is None:
        missing = [m for m in MODES if scores[m].get('syntheses') is None]
        return {'status': 'pending', 'rule': rule, 'reason': f'The {" and ".join(missing)} run kept no syntheses.'}
    added, using, guided = found
    if not added:
        return {'status': 'scored', 'rule': rule, 'material': False, 'added': [], 'syntheses': [],
                'verdict': 'No real difference: screen-all kept no included study that coverage-guided missed.'}
    by_id = {p['synthesis_id']: p for p in pairings or []}
    differences = []
    for synthesis in using:
        named = [g for g in guided if same_comparison(synthesis, g)]
        pairing = by_id.get(synthesis['id'])
        if len(named) == 1:
            counterpart = named[0]
            pairing = pairing if pairing and pairing.get('coverage_synthesis_id') == counterpart['id'] else None
        else:
            counterpart = next((g for g in guided if pairing and g['id'] == pairing.get('coverage_synthesis_id')), None)
        differences.append(_difference(synthesis, counterpart, pairing, len(named) == 1, added))
    flags = [d['changed'] for d in differences]
    material = True if True in flags else None if None in flags else False
    verdict = ('No real difference: no screen-all synthesis uses a study only screen-all kept.' if not differences else
               'Real difference: a synthesis using a study only screen-all kept differs from coverage-guided in direction or significance.'
               if material else ('No real difference: every synthesis using a study only screen-all kept agrees with coverage-guided '
               + ('in direction and significance.' if all(d['compared_by'] == 'estimates' for d in differences) else
                  'in direction, and in significance where both syntheses record an estimate.')) if material is False else
               f'Undetermined: {flags.count(None)} of {len(flags)} syntheses using a study only screen-all kept could not be compared.')
    return {'status': 'scored', 'rule': rule, 'material': material, 'added': added, 'syntheses': differences, 'verdict': verdict}


def compare(record: dict, scores: list[dict], pairings: list[dict] | None = None) -> dict:
    """Screening by each selection mode on the included studies both runs retrieved, and whether screen-all changed the
    review's answer; pending until both modes are scored."""
    modes = {s['mode']: s for s in scores}
    missing = [m for m in MODES if m not in modes]
    if missing:
        return {'status': 'pending', 'reason': f'{" and ".join(missing).capitalize()} selection has not been scored on this review.',
                'modes': {m: s['screening']['rate'] for m, s in modes.items()}}
    if len({(s['freeze_id'], s['review']) for s in modes.values()}) != 1:
        raise ValueError('The modes were not scored against the same frozen review')
    retrieved = {m: set(s['retrieved_reference_ids']) for m, s in modes.items()}
    included = {m: _included(s) for m, s in modes.items()}
    both = set.intersection(*included.values())
    kept = {m: {c['id'] for c in s['screening']['retained']} & both for m, s in modes.items()}
    shared = set.intersection(*retrieved.values())
    return {'status': 'scored', 'records': {'retrieved_by_both': len(shared), **{f'retrieved_only_by_{m}': len(retrieved[m] - shared) for m in MODES}},
            'denominator': f'{len(both)} studies the reference review included that both runs retrieved',
            'modes': {m: wilson(len(kept[m]), len(both)) for m in MODES},
            'only_coverage_guided': sorted(kept['coverage-guided'] - kept['screen-all']),
            'only_screen_all': sorted(kept['screen-all'] - kept['coverage-guided']),
            'retrieved_by_one': {m: sorted(included[m] - both) for m in MODES},
            'conclusion': conclusion(record, modes, pairings)}
