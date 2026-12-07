"""Evaluation results with a permanent identifier, the configuration they tested, and what they cannot tell readers."""
from collections.abc import Callable
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version as installed
from importlib.resources import files
import json
from pathlib import Path

from . import compact_bundle, evaluation_matching
from .evaluation import read_freeze
from .evaluation_extraction import papers_read, run_results, score as extraction_score
from .evaluation_screening import MODES, changed_syntheses, compare, needs_model, run_record, score as screening_score
from .methods_automation import sessions
from .research_bundle import canary_revision
from .research_spec import digest

RESULTS = 'results'
PUBLISHED = 'https://github.com/autonomio/canary/blob/main/src/canary/evaluations/results/{id}.json'
MATCHED = ('tool', 'version', 'model', 'effort', 'prompt_template_sha256')
PROMPT_SOURCE = 'coverage_protocol.py'
ENGINE = {'engine_sources_sha256': 'other engine files', 'python': 'Python version', 'dependency_lock_sha256': 'dependency lock'}


def _package() -> str | None:
    try:
        return installed('canary')
    except PackageNotFoundError:
        return None


def run_revision(bundle: str | Path) -> dict | None:
    """The Canary revision a run recorded when its research started, kept through compaction; None when it recorded none."""
    bundle = Path(bundle)
    if (bundle / 'compile-report.json').is_file():
        report = json.loads((bundle / 'compile-report.json').read_text(encoding='utf-8'))
        found = report.get('canary_revision') if isinstance(report, dict) else None
    elif compact_bundle.exists(bundle):
        found = compact_bundle.evaluation_input(bundle, 'canary_revision')
    else:
        found = None
    return found if isinstance(found, dict) and isinstance(found.get('commit'), str) else None


def one_review(scope: dict) -> str | None:
    """The limit a comparison of selection modes on a single review carries, from the scope a result records."""
    reviews, modes = scope.get('reviews') or [], scope.get('modes') or []
    if len(reviews) == 1 and set(MODES) <= set(modes):
        return f'The comparison of selection modes covers one review, {reviews[0]}.'
    return None


def shown_limits(result: dict) -> list[str]:
    """A result's recorded limits, with the single-review limit its scope implies when the result does not state it."""
    recorded = list(result.get('limits') or [])
    derived = one_review(result.get('scope') or {})
    return recorded if derived is None or derived in recorded else [*recorded, derived]


def configuration_from(recorded: dict, report: object) -> dict:
    """A research session's tool, version, model and effort with the prompt template and engine its run compiled."""
    engine = report.get('engine') if isinstance(report, dict) else None
    engine = engine if isinstance(engine, dict) else {}
    sources = engine.get('sources')
    sources = sources if isinstance(sources, dict) else {}
    return {'role': 'research', 'tool': recorded.get('tool'), 'version': recorded.get('version'), 'model': recorded.get('model'),
            'effort': recorded.get('effort'), 'prompt_template_sha256': sources.get(PROMPT_SOURCE),
            'engine_sha256': digest(engine) if engine else None,
            'engine_sources_sha256': digest({k: v for k, v in sources.items() if k != PROMPT_SOURCE}) if sources else None,
            'python': engine.get('python'), 'dependency_lock_sha256': engine.get('dependency_lock_sha256')}


def configuration(bundle: str | Path) -> tuple[dict, str | None]:
    """The research settings a run used: tool and version, model, reasoning effort, prompt template and engine."""
    bundle = Path(bundle)
    if not (bundle / 'compile-report.json').is_file() and compact_bundle.exists(bundle):
        kept = compact_bundle.evaluation_input(bundle, 'research')
        if kept is None:
            raise ValueError('This run was retained without its research settings')
        return kept['configuration'], kept['prompt_sha256']
    recorded = next((s['configuration'] for s in sessions(bundle) if s['configuration']['role'] == 'research' and s['round'] is None), None)
    if recorded is None:
        raise ValueError('The run saved no research session receipt')
    report = json.loads((bundle / 'compile-report.json').read_text(encoding='utf-8')) if (bundle / 'compile-report.json').is_file() else {}
    found = configuration_from(recorded, report)
    missing = [name for name in (*MATCHED, 'engine_sha256', 'engine_sources_sha256', 'python') if not found[name]]
    if missing:
        raise ValueError('The run does not record ' + ', '.join(missing))
    return found, recorded['prompt_sha256']


def inputs(bundle: str | Path) -> dict:
    """What a finished run keeps for scoring once its working files are released: each part, or None when the run lacks it."""
    def kept(read: Callable[[str | Path], object], *names: str) -> object:
        if not all((Path(bundle) / name).is_file() for name in names):
            return None
        try:
            return read(bundle)
        except ValueError:
            return None

    def research(path: str | Path) -> dict:
        found, prompt = configuration(path)
        return {'configuration': found, 'prompt_sha256': prompt}
    return {'version': 1, 'screening': kept(run_record, 'candidates.jsonl', 'paper-selection.json'),
            'extraction': kept(run_results, 'answer.json'), 'papers_read': kept(papers_read, 'paper-selection.json'),
            'research': kept(research, 'compile-report.json'), 'canary_revision': run_revision(bundle)}


def _limits(record: dict, screening: list[dict], comparisons: dict, extraction: dict | None) -> list[str]:
    found = []
    if record['purpose'] == 'development':
        found.append('Development evaluation on the development review and split; it is not a reported result.')
    declared = next(m for m in record['references'] if m['id'] == 'yun-2024-rct-extraction').get('fields', {}).get('unevaluated', {})
    for name, reason in declared.items():
        found.append(f'{name.replace("_", " ").capitalize()} is not evaluated: {reason}')
    for name, reason in ((extraction or {}).get('unevaluated') or {}).items():
        if name not in declared:
            found.append(f'{name.replace("_", " ").capitalize()}s are not evaluated: {reason}')
    sample = record.get('extraction_sample')
    if extraction is not None and sample:
        found.append(f"Extraction is scored on {sample['size']} of the {sample['of']} articles in the {record['extraction_split']} "
                     f"split, drawn at random with seed {sample['seed']} when the evaluation was frozen.")
    if extraction is not None and not record.get('matcher'):
        found.append('Extraction names are matched exactly; differently worded outcomes and groups count as unmatched.')
    for score in screening:
        if score['retrieval']['status'] == 'pending':
            found.append(f"Retrieval for {score['review']} is pending: {score['retrieval']['reason']}")
    for review, comparison in comparisons.items():
        if comparison['status'] == 'pending':
            found.append(f'The comparison of selection modes for {review} is pending: {comparison["reason"]}')
        elif comparison['conclusion']['status'] == 'pending':
            found.append(f"Whether screen-all changed the answer for {review} is pending: {comparison['conclusion']['reason']}")
        elif comparison['conclusion']['material'] is None:
            found.append(f"{review}: {comparison['conclusion']['verdict']}")
    reviews = {r['key']: r for r in next(m for m in record['references'] if m['id'] == 'synergy-plus')['reviews']}
    for review in record['reviews']:
        published = reviews.get(review['key'], {}).get('review_published')
        if published:
            found.append(f"{review['key']}'s included studies are public from {published}, when the review was published.")
    extraction = next(m for m in record['references'] if m['id'] == 'yun-2024-rct-extraction')
    if extraction.get('answers_public_since'):
        found.append(f"The extraction annotations are public from {extraction['answers_public_since']}.")
    found.append('Publication dates show when the answers became public; whether a model saw them in training is unknown.')
    single = one_review({'reviews': sorted(comparisons), 'modes': sorted({m for c in comparisons.values() for m in (c.get('modes') or {})})})
    if single:
        found.append(single)
    return found


def _comparison(frozen: dict, review: str, scores: list[dict], runner: evaluation_matching.Runner | None) -> dict:
    modes = {s['mode']: s for s in scores}
    found = changed_syntheses(modes) if set(MODES) <= set(modes) and frozen.get('matcher') else None
    asked = [s for s in found[1] if needs_model(s, found[2])] if found else []
    if not (asked and found[2]):
        return compare(frozen, scores)
    judged = evaluation_matching.judge_syntheses(review, asked, found[2], frozen['matcher'], runner)
    compared = compare(frozen, scores, judged['pairings'])
    compared['conclusion']['matcher'] = judged['matcher']
    return compared


def record(folder: str | Path, roots: dict[str, str | Path], runs: list[dict], *, now: datetime | None = None,
           runner: evaluation_matching.Runner | None = None) -> dict:
    """Score each run against the frozen evaluation and save the result once under its content identifier, pairing
    differently worded extraction names with the language model the evaluation froze."""
    frozen = read_freeze(folder)
    if not runs:
        raise ValueError('No runs to score')
    tested, prompts, screening, extraction = None, [], [], None
    revisions = [{'kind': run['kind'], 'review': run.get('review'),
                  'mode': run.get('mode', 'coverage-guided') if run['kind'] == 'screening' else None,
                  'revision': run_revision(run['bundle'])} for run in runs]
    pairs = [(run.get('review'), run.get('mode', 'coverage-guided')) for run in runs if run['kind'] == 'screening']
    if len(pairs) != len(set(pairs)):
        raise ValueError('Each review is scored once per selection mode; record further runs separately')
    for run in runs:
        found, prompt = configuration(run['bundle'])
        if tested not in (None, found):
            raise ValueError('The runs used different configurations; record each configuration separately')
        tested = found
        prompts.append(prompt)
        if run['kind'] == 'screening':
            screening.append(screening_score(folder, roots, run['review'], run_record(run['bundle']), run.get('mode', 'coverage-guided')))
        elif run['kind'] == 'extraction':
            if extraction is not None:
                raise ValueError('Only one extraction run can be scored per result')
            results, read = run_results(run['bundle']), papers_read(run['bundle'])
            extraction = extraction_score(folder, roots, results, papers_read=read)
            if frozen.get('matcher'):
                pending = evaluation_matching.requests(extraction['results']['unmatched'], results)
                judged = evaluation_matching.judge(pending, frozen['matcher'], runner)
                extraction = dict(extraction_score(folder, roots, results, papers_read=read, judged=judged['pairings']),
                                  matcher=judged['matcher'])
        else:
            raise ValueError(f"Unknown run kind: {run['kind']}")
    comparisons = {key: _comparison(frozen, key, [s for s in screening if s['review'] == key], runner)
                   for key in sorted({s['review'] for s in screening})}
    disagreements = [*({'kind': 'wrongly_excluded', 'review': s['review'], 'mode': s['mode'], **c} for s in screening for c in s['screening']['excluded']),
                     *({'kind': kind, 'review': s['review'], 'mode': s['mode'], 'id': i} for s in screening
                       for kind in ('canary_include_reference_exclude', 'canary_exclude_reference_include') for i in s['abstract_screening'][kind]),
                     *({'kind': f"extraction_{e['outcome']}", 'field': name, **e} for name, f in (extraction or {}).get('fields', {}).items()
                       for e in f['examples'] if e['outcome'] in ('wrong', 'missing'))]
    unresolved = [*({'kind': 'unscreened', 'review': s['review'], 'mode': s['mode'], **c} for s in screening for c in s['screening']['unscreened']),
                  *({'kind': 'ambiguous_match', **a} for a in (extraction or {}).get('ambiguous', [])),
                  *({'kind': 'duplicate_reference_record', 'reference_id': d} for d in (extraction or {}).get('duplicates', [])),
                  *({'kind': 'unmatched_result', **u} for u in (extraction or {}).get('results', {}).get('unmatched', []))]
    result = {'version': 1, 'recorded_at': (now or datetime.now(timezone.utc)).isoformat(timespec='seconds'),
              'freeze': {k: frozen[k] for k in ('id', 'sha256', 'purpose', 'frozen_at')},
              'references': [{'id': m['id'], 'version': m['version'], 'commit': m['source']['commit']} for m in frozen['references']],
              'scope': {'purpose': frozen['purpose'], 'reviews': sorted({s['review'] for s in screening}),
                        'modes': sorted({s['mode'] for s in screening}), 'extraction_split': frozen['extraction_split'] if extraction else None,
                        'extraction_sample': {k: v for k, v in frozen['extraction_sample'].items() if k != 'papers'}
                        if extraction and frozen.get('extraction_sample') else None},
              'configuration': tested, 'canary_version': _package(), 'run_revisions': revisions, 'scorer_revision': canary_revision(),
              'prompt_sha256': prompts,
              'screening': screening, 'comparisons': comparisons, 'extraction': extraction,
              'disagreements': disagreements, 'resolutions': [], 'unresolved': unresolved,
              'outside_reference': [{'review': s['review'], 'mode': s['mode'], 'retained': s['outside_reference']['retained']} for s in screening],
              'limits': _limits(frozen, screening, comparisons, extraction)}
    result = {'id': 'EV-' + digest(result)[:12], **result}
    result['sha256'] = digest(result)
    target = Path(folder) / RESULTS
    target.mkdir(exist_ok=True)
    with (target / f"{result['id']}.json").open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return result


def _verified(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    body = {k: v for k, v in value.items() if k != 'sha256'}
    return value.get('sha256') == digest(body) and value.get('id') == 'EV-' + digest({k: v for k, v in body.items() if k != 'id'})[:12]


def published() -> list[dict]:
    """The evaluation results shipped with Canary, each checked against its own identifier and hash."""
    folder = files('canary').joinpath('evaluations', RESULTS)
    found = []
    if folder.is_dir():
        for item in sorted(folder.iterdir(), key=lambda i: i.name):
            if item.name.endswith('.json'):
                value = json.loads(item.read_text(encoding='utf-8'))
                if not _verified(value):
                    raise ValueError(f'Evaluation result {item.name} does not match its identifier')
                found.append(dict(value, url=PUBLISHED.format(id=value['id']), shown_limits=shown_limits(value)))
    return found


def summary(result: dict) -> dict:
    """The headline figures of one result, for listing and citation."""
    screening = [{'review': s['review'], 'mode': s['mode'], 'retrieval': s['retrieval']['rate'],
                  'screening': s['screening']['rate'], 'abstract_agreement': s['abstract_screening']['agreement']}
                 for s in result['screening']]
    extraction = result.get('extraction') or {}
    return {'id': result['id'], 'url': result.get('url'), 'recorded_at': result['recorded_at'], 'scope': result['scope'],
            'configuration': result['configuration'], 'references': result['references'], 'screening': screening,
            'extraction': {'matched': extraction['results']['matched'],
                           'fields': {n: {k: f[k] for k in ('agree', 'wrong', 'missing', 'reference_empty')} for n, f in extraction['fields'].items()}}
            if extraction else None, 'limits': result['limits'], 'shown_limits': shown_limits(result),
            'canary_version': result.get('canary_version'), 'run_revisions': result.get('run_revisions'),
            'scorer_revision': result.get('scorer_revision')}


def citation(configuration: dict, results: list[dict] | None = None) -> dict:
    """Whether a run's research configuration was tested by a reported evaluation, and which results say so."""
    reported = sorted((r for r in (published() if results is None else results) if r['scope']['purpose'] == 'reported'),
                      key=lambda r: (r['recorded_at'], r['id']), reverse=True)
    if not all(configuration.get(k) for k in MATCHED):
        return {'status': 'not_recorded', 'results': []}
    matching = [r for r in reported if all(r['configuration'].get(k) == configuration.get(k) for k in MATCHED)]
    if matching:
        return {'status': 'tested', 'results': [summary(r) for r in matching],
                'engine_differences': {r['id']: [label for k, label in ENGINE.items() if r['configuration'].get(k) != configuration.get(k)]
                                       for r in matching}}
    return {'status': 'untested', 'results': [summary(r) for r in reported],
            'differences': {r['id']: [k for k in MATCHED if r['configuration'].get(k) != configuration.get(k)] for r in reported}}
