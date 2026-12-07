"""Reference sets Canary is measured against, frozen with the scoring rules before any run is scored."""
import csv
import hashlib
from datetime import date, datetime, timezone
from importlib.resources import files
import json
from pathlib import Path
import random
import re
import unicodedata

from .research_bundle import INPUT_FILES, file_hash
from .research_spec import digest
from .runtime_paths import data_root

MANIFESTS = ('synergy-plus-3.0.json', 'yun-2024-rct-extraction.json', 'romyasamit-2026-assessments.json')
PURPOSES = {'development': 'development', 'reported': 'held_out'}
SPLITS = {'development': 'DEV', 'reported': 'TEST'}
FREEZE = 'freeze.json'
EXTRACTION_FILE = 'evaluation/data/annotated_rct_dataset.json'
CONCLUSION_RULE = ('Screen-all selection makes a real difference to a review only when it retains a study the reference review '
                   'included that coverage-guided selection did not retain, and a screen-all synthesis using that study differs '
                   'from the coverage-guided synthesis of the same comparison in direction, or in statistical significance '
                   '(whether its 95% interval excludes no effect). Direction and significance come from the primary estimates '
                   'on the analysis scale when both syntheses record one; otherwise the directions the two syntheses state are '
                   'compared and significance is not. A study whose synthesis has no coverage-guided counterpart leaves the '
                   'answer undetermined.')
LABEL_COLUMNS = re.compile(rb'(?<![0-9a-z_])(label_included|label_abstract_included|intervention_events|comparator_group_size)'
                           rb'(?![0-9a-z_])"?[ \t]*[,:\t\r\n]')
SAMPLE_METHOD = ('The articles of the split, as PubMed Central numbers in ascending order, drawn without replacement by '
                 "Python's random.Random(seed).sample.")
TEXT_SUFFIXES = {'.json', '.jsonl', '.csv', '.tsv', '.txt', '.md', '.yaml', '.yml'}
RULES = {
    'screening': {
        'final': 'Each record the reference review included after full-text screening (label_included = 1) and Canary '
                 'retrieved is retained when Canary includes it at screening or selects it for full-text review. A '
                 'retained record Canary later excludes after reading is still retained at screening.',
        'abstract': 'Where the reference records title and abstract decisions (label_abstract_included), each '
                    'retrieved record Canary decided is compared with that decision. A record Canary selected for '
                    'full-text review passed its title and abstract screening, whatever it later recorded after '
                    'reading or failing to obtain the report. Reviews or records without the label are left out of '
                    'this comparison and counted.',
        'retained': ['include'],
        'unscreened': ['defer', 'no decision'],
        'interval': {'method': 'wilson', 'level': 0.95}},
    'retrieval': {
        'denominator': 'Records the reference review included that were published on or before its search end date.',
        'pending': 'A review without a documented search end date has no retrieval score.',
        'unavailable': 'Included records Canary found but could not obtain are reported separately from records it '
                       'never found.'},
    'extraction': {
        'match': ['paper', 'outcome', 'arm'],
        'paper': 'The same PubMed Central article, DOI or OpenAlex work.',
        'outcome': 'Outcome names equal after case folding and removing punctuation and repeated spaces.',
        'arm': 'Intervention and comparator names equal after the same normalisation as outcomes.',
        'judged': 'A reference record no Canary result matches by name, on a paper Canary extracted results from, is put to '
                  'the language model frozen with the evaluation together with the outcome, unit, time point and group '
                  'names of every Canary result on that paper, without any values. The model pairs it with one result and '
                  'two of its groups, or with none, and gives a reason. A pairing is used only when the result is on the '
                  'same paper and names two different groups of that result. Every pairing is published with the model, '
                  'reasoning effort and prompt; values are compared only by these rules.',
        'ambiguous': 'When one reference record matches more than one Canary result, or one Canary result matches '
                     'more than one reference record, each such record is listed as ambiguous and not scored.',
        'duplicates': 'Reference records repeating the same article, outcome, intervention and comparator are listed '
                      'as duplicates and not scored.',
        'counts': 'Events and group sizes agree when the integers are equal.',
        'measures': 'Means and standard deviations agree within half a unit in the last decimal the reference reports.',
        'not_compared': 'Standard deviations are not compared for a run whose study table predates group standard '
                        'deviations.',
        'reference_empty': 'A field the reference leaves empty is not scored; a value Canary gives for it is listed.',
        'missing': 'A field the reference gives and Canary does not is a missing value, counted apart from wrong '
                   'values.',
        'unevaluated': 'Fields the reference does not record, such as unit or time point, are reported as '
                       'unevaluated.'}}


def references() -> dict[str, dict]:
    """The reference manifests shipped with Canary, by identifier."""
    found = {}
    for name in MANIFESTS:
        manifest = json.loads(files('canary').joinpath('evaluations', name).read_text(encoding='utf-8'))
        found[manifest['id']] = manifest
    return found


def reference_files(manifest: dict) -> list[dict]:
    """Every pinned file a manifest names, with its review key when it belongs to one."""
    entries = [dict(f, review=None) for f in manifest.get('files', [])]
    for review in manifest.get('reviews', []):
        entries.extend(dict(f, review=review['key']) for f in review['files'])
    return entries


def normalised_label(text: str) -> str:
    """A published label's words in lower case joined by underscores, for matching; the published text is kept
    alongside it unchanged."""
    return '_'.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', text).casefold()))


def shipped_labels(manifest: dict) -> dict:
    """The labels a manifest ships inside Canary, refused when they differ from their pinned hash."""
    pin = manifest['labels']
    content = files('canary').joinpath('evaluations', pin['path']).read_bytes()
    if len(content) != pin['bytes'] or hashlib.sha256(content).hexdigest() != pin['sha256']:
        raise ValueError(f"Shipped labels of {manifest['id']} do not match their pinned hash")
    return json.loads(content.decode('utf-8'))


def _inside(path: str | Path, folder: str | Path) -> bool:
    return Path(path).resolve().is_relative_to(Path(folder).resolve())


def verify(manifest: dict, root: str | Path, reviews: set[str] | None = None) -> list[dict]:
    """Pinned files that are missing or differ from their recorded hash in a local copy of the reference, limited to
    the named reviews when given."""
    problems = []
    for entry in reference_files(manifest):
        if reviews is not None and entry['review'] is not None and entry['review'] not in reviews:
            continue
        target = Path(root) / entry['path']
        if not _inside(target, root) or not target.is_file():
            problems.append({'path': entry['path'], 'problem': 'missing'})
        elif target.stat().st_size != entry['bytes'] or file_hash(target) != entry['sha256']:
            problems.append({'path': entry['path'], 'problem': 'changed'})
    return problems


def _date(value: object) -> str:
    try:
        text = str(value)
        return date.fromisoformat(text).isoformat() if len(text) == 10 else date.fromisoformat(f'{text}-01').isoformat()[:7]
    except (TypeError, ValueError):
        raise ValueError(f'Search end date must be an ISO date or year and month: {value!r}') from None


def freeze(folder: str | Path, purpose: str, reviews: list[str], roots: dict[str, str | Path], *,
           search_end_dates: dict[str, dict] | None = None, conclusion_rule: object = None,
           matcher: dict | None = None, extraction_sample: dict | None = None, now: datetime | None = None) -> dict:
    """Write the frozen scope, rules and reference versions once, before any run is scored. Given a sample size and
    seed, the articles of the extraction split to score are drawn here, from the pinned reference, and frozen by name."""
    if purpose not in PURPOSES:
        raise ValueError(f'Purpose must be one of {", ".join(PURPOSES)}')
    known = references()
    screening, extraction = known['synergy-plus'], known['yun-2024-rct-extraction']
    by_key = {r['key']: r for r in screening['reviews']}
    unknown = [key for key in reviews if key not in by_key]
    if unknown or not reviews:
        raise ValueError('Unknown or no reviews: ' + ', '.join(unknown))
    wrong = [key for key in reviews if by_key[key]['role'] != PURPOSES[purpose]]
    if wrong:
        raise ValueError(f'{", ".join(wrong)} cannot be used for a {purpose} evaluation')
    for manifest in (screening, extraction):
        if verify(manifest, roots[manifest['id']], set(reviews)):
            raise ValueError(f"Reference {manifest['id']} does not match its pinned files")
    dates = search_end_dates or {}
    chosen = []
    for key in reviews:
        review = by_key[key]
        given = dates.get(key) or {'date': review.get('search_end_date'), 'source': review.get('search_end_source'),
                                   'note': review.get('search_end_note')}
        chosen.append({'key': key, 'role': review['role'], 'title': review['title'], 'review_doi': review['review_doi'],
                       'search_end_date': _date(given['date']) if given.get('date') else None,
                       'search_end_source': given.get('source') if given.get('date') else None,
                       'search_end_note': given.get('note') if given.get('date') else None})
    if matcher is not None and (set(matcher) != {'model', 'effort'} or not all(isinstance(v, str) and v.strip() for v in matcher.values())):
        raise ValueError('The name matcher needs a model and a reasoning effort')
    if any(r['search_end_date'] and not r['search_end_source'] for r in chosen):
        raise ValueError('Each search end date needs the source it was taken from')
    sample = None
    if extraction_sample is not None:
        if not isinstance(extraction_sample, dict):
            raise ValueError('An extraction sample needs a positive whole-number size and a whole-number seed')
        size, seed = extraction_sample.get('size'), extraction_sample.get('seed')
        if set(extraction_sample) != {'size', 'seed'} or any(type(v) is not int for v in (size, seed)) or size < 1:
            raise ValueError('An extraction sample needs a positive whole-number size and a whole-number seed')
        rows = json.loads((Path(roots[extraction['id']]) / EXTRACTION_FILE).read_text(encoding='utf-8'))
        papers = sorted({f"pmc{row['pmcid']}" for row in rows if row.get('split') == SPLITS[purpose]}, key=lambda p: int(p[3:]))
        if size >= len(papers):
            raise ValueError(f'The {SPLITS[purpose]} split has {len(papers)} articles; a sample must be smaller')
        sample = {'size': size, 'seed': seed, 'of': len(papers), 'method': SAMPLE_METHOD,
                  'papers': sorted(random.Random(seed).sample(papers, size), key=lambda p: int(p[3:]))}
    record = {'purpose': purpose, 'frozen_at': (now or datetime.now(timezone.utc)).isoformat(timespec='seconds'),
              'references': [screening, extraction], 'reviews': chosen, 'extraction_split': SPLITS[purpose],
              'rules': RULES, 'conclusion_rule': CONCLUSION_RULE if conclusion_rule is None else conclusion_rule, 'matcher': matcher,
              'extraction_sample': sample}
    record = {'id': digest(record)[:12], **record}
    record['sha256'] = digest(record)
    target = Path(folder) / FREEZE
    Path(folder).mkdir(parents=True, exist_ok=True)
    with target.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    return record


def read_freeze(folder: str | Path) -> dict:
    """A frozen evaluation, refused when its contents no longer match the hash recorded at freezing."""
    record = json.loads((Path(folder) / FREEZE).read_text(encoding='utf-8'))
    body = {k: v for k, v in record.items() if k != 'sha256'}
    if digest(body) != record.get('sha256'):
        raise ValueError('The frozen evaluation changed after it was frozen')
    return record


def answers(record: dict, roots: dict[str, str | Path]) -> set[str]:
    """Identifiers the reference marks as included or as passing screening, which a run must not be given, read
    only from files that still match the hashes frozen with the evaluation."""
    found = set()
    keys = {r['key'] for r in record['reviews']}
    for manifest in record['references']:
        if verify(manifest, roots[manifest['id']], keys):
            raise ValueError(f"Reference {manifest['id']} no longer matches the files frozen with this evaluation")
    for key in keys:
        with (Path(roots['synergy-plus']) / key / 'labels.csv').open(encoding='utf-8', newline='') as stream:
            for row in csv.DictReader(stream):
                if '1' in (row.get('label_included'), row.get('label_abstract_included')):
                    found.update(v.strip().lower() for v in (row.get('openalex_id'), row.get('doi')) if v and v.strip())
    path = Path(roots['yun-2024-rct-extraction']) / EXTRACTION_FILE
    found.update(f"pmc{row['pmcid']}" for row in json.loads(path.read_text(encoding='utf-8'))
                 if row.get('split') == record['extraction_split'])
    return found


def _bare(identifier: str) -> str:
    for prefix in ('https://openalex.org/', 'https://doi.org/'):
        if identifier.startswith(prefix):
            return identifier[len(prefix):]
    return identifier


def _labelled(path: Path) -> bool:
    tail = b''
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            window = (tail + chunk).lower()
            if LABEL_COLUMNS.search(window):
                return True
            tail = window[-64:]
    return False


def isolation(record: dict, roots: dict[str, str | Path], workspace: str | Path) -> list[dict]:
    """Ways the reference answers could reach a run: a reachable copy, a copied file or identifiers in its inputs."""
    workspace = Path(workspace).resolve()
    found = []
    for identifier, root in roots.items():
        root = Path(root).resolve()
        if _inside(root, workspace) or _inside(workspace, root) or _inside(root, data_root()):
            found.append({'kind': 'reference_reachable', 'reference': identifier, 'path': str(root)})
    pinned = {(f['bytes'], f['sha256']): f['path'] for m in record['references'] for f in reference_files(m)}
    sizes = {size for size, _ in pinned}
    for path in sorted(p for p in workspace.rglob('*') if p.is_file()):
        relative = str(path.relative_to(workspace))
        size = path.stat().st_size
        if size in sizes and (size, file_hash(path)) in pinned:
            found.append({'kind': 'reference_file_in_run', 'path': relative, 'reference_path': pinned[(size, file_hash(path))]})
        elif path.suffix.lower() in TEXT_SUFFIXES and _labelled(path):
            found.append({'kind': 'reference_labels_in_run', 'path': relative})
    patterns = {a: re.compile(rb'(?<![0-9a-z])' + re.escape(_bare(a).encode()) + rb'(?![0-9a-z])')
                for a in answers(record, roots)}
    for name in INPUT_FILES:
        path = workspace / name
        if path.is_file():
            text = path.read_bytes().lower()
            leaked = sorted(_bare(a) for a, pattern in patterns.items() if pattern.search(text))
            if leaked:
                found.append({'kind': 'answer_in_input', 'path': name, 'identifiers': leaked})
    return found
