"""Each retrieved record's path from search to inclusion, rebuilt from saved decisions."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TypedDict

from .methods_search import working_file

LOG = 'screening-log.jsonl'
FIELDS = ('decision', 'reason', 'decided_by', 'evidence_role')
RETRIEVED = ('downloaded_full_paper', 'source_retrieved')


class Screening(TypedDict):
    decision: str | None
    reason: str | None
    decided_by: str | None
    recorded_at: str | None
    history: list[dict]


class Retrieval(TypedDict):
    status: str | None
    reason: str | None
    attempted_at: str | None
    attempts: int


class FullText(TypedDict):
    eligibility: str | None
    reason: str | None
    studies: list[str]


class Final(TypedDict):
    decision: str | None
    decided_by: str | None
    recorded_at: str | None
    software_suggested: bool
    pending: str | None
    disagreeing: list[str]


class _Settled(TypedDict, total=False):
    final: Final


class Record(_Settled):
    id: str
    citation: str
    found_in: list[dict]
    duplicate_retrievals: int
    screening: Screening | None
    retrieval: Retrieval | None
    full_text: FullText | None


class Unread(TypedDict):
    id: str
    citation: str
    status: str | None
    reason: str | None
    attempts: int


class Excluded(TypedDict):
    id: str
    citation: str
    reason: str | None


class Studies(TypedDict):
    core: int
    core_reports: int
    background: int
    background_reports: int


class Ledger(TypedDict):
    retrieved: int | None
    retrieved_partial: bool
    unique: int | None
    records: list[Record]
    unscreened: list[str]
    excluded_after_reading: list[Excluded]
    not_retrieved: list[Unread]
    studies: Studies


def _dicts(values: object) -> list[dict]:
    return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []


def _lines(path: Path | None) -> list[dict]:
    if path is None or not path.is_file():
        return []
    result = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get('work_id'), str):
            result.append(value)
    return result


def _decisions(selection: object) -> list[dict]:
    if not isinstance(selection, dict):
        return []
    return [d for d in _dicts(selection.get('decisions')) if isinstance(d.get('work_id'), str)]


def stamp(workspace: Path) -> int:
    """Date each new or changed screening decision the first time Canary reads it."""
    from .coverage_runtime import now, read, workspace_lock
    workspace = Path(workspace)
    with workspace_lock(workspace, 'screening-log'):
        latest = {line['work_id']: {k: line.get(k) for k in FIELDS} for line in _lines(workspace / LOG)}
        changed = [dict(work_id=d['work_id'], **{k: d.get(k) for k in FIELDS}, recorded_at=now())
                   for d in _decisions(read(workspace / 'selection.json', {}))
                   if {k: d.get(k) for k in FIELDS} != latest.get(d['work_id'])]
        if changed:
            with (workspace / LOG).open('a', encoding='utf-8') as stream:
                stream.write(''.join(json.dumps(line, ensure_ascii=False) + '\n' for line in changed))
    return len(changed)


def citation(work: dict) -> str:
    """Format a record's authors, year, title and DOI as a short citation."""
    names = [a.get('author', {}).get('display_name') for a in _dicts(work.get('authorships'))]
    names = [n for n in names if isinstance(n, str)]
    authors = (names[0] + (' et al.' if len(names) > 2 else ' and ' + names[1] if len(names) == 2 else '')) if names else 'Authors unknown'
    year = work.get('publication_year') or 'n.d.'
    title = work.get('display_name') or work.get('title') or 'Untitled record'
    doi = work.get('doi')
    return f'{authors} ({year}). {title}.' + (f' {doi}' if doi else '')


def _index(workspace: Path, wanted: set[str]) -> tuple[list[str], dict[str, dict]]:
    path = working_file(workspace, '.candidate-index.sqlite')
    if path is None:
        return [], {}
    identifiers, works = [], {}
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        for identifier, record in db.execute('SELECT id, record FROM works ORDER BY position'):
            identifiers.append(identifier)
            if identifier in wanted:
                works[identifier] = json.loads(record)
    return identifiers, works


def _receipts(workspace: Path) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for base in (workspace, workspace / 'common', workspace / 'research'):
        for folder in ('download-history', 'download-receipts'):
            for path in sorted((base / folder).glob('*.json')):
                try:
                    receipt = json.loads(path.read_bytes())
                except (OSError, ValueError):
                    continue
                if isinstance(receipt, dict) and isinstance(receipt.get('work_id'), str):
                    found.setdefault(receipt['work_id'], []).append(receipt)
    return found


def ledger(workspace: Path | None, selection: dict, reviewed: list[dict], retrieved: int | None,
           partial: bool = False) -> Ledger:
    """Account for every retrieved record: where it was found, how it was screened, fetched and read."""
    if workspace is None:
        return Ledger(retrieved=retrieved, retrieved_partial=partial, unique=None, records=[], unscreened=[],
                      excluded_after_reading=[], not_retrieved=[], studies=studies([]))
    log = _lines(working_file(workspace, LOG))
    decisions = {d['work_id']: d for d in _decisions(selection)}
    receipts = _receipts(workspace)
    reviews = {r['work_id']: r for r in _dicts(reviewed) if isinstance(r.get('work_id'), str)}
    touched = set(decisions) | set(receipts) | set(reviews)
    try:
        identifiers, works = _index(workspace, touched)
    except (sqlite3.Error, ValueError):
        identifiers, works = [], {}
    from .methods_search import routes
    found = routes(workspace, sorted(touched))
    records = []
    for identifier in [*(i for i in identifiers if i in touched), *sorted(touched - set(identifiers))]:
        decision = decisions.get(identifier)
        history = [{k: line.get(k) for k in (*FIELDS, 'recorded_at')} for line in log if line['work_id'] == identifier]
        screening = None
        if decision is not None:
            current = {k: decision.get(k) for k in FIELDS}
            dated = next((h['recorded_at'] for h in reversed(history) if {k: h.get(k) for k in FIELDS} == current), None)
            screening = Screening(decision=decision.get('decision'), reason=decision.get('reason'),
                                  decided_by=decision.get('decided_by'), recorded_at=dated, history=history)
        attempts = receipts.get(identifier, [])
        retrieval = None
        if attempts:
            last = max(attempts, key=lambda r: str(r.get('started_at') or ''))
            retrieval = Retrieval(status=last.get('status'), reason=last.get('reason'),
                                  attempted_at=last.get('started_at'), attempts=len(attempts))
        review = reviews.get(identifier)
        full_text = FullText(eligibility=review.get('eligibility'), reason=review.get('reason'),
                             studies=[i for i in review.get('related_study_ids') or [] if isinstance(i, str)]) if review else None
        routes_found = found.get(identifier, [])
        records.append(Record(id=identifier, citation=citation(works.get(identifier, {})), found_in=routes_found,
                              duplicate_retrievals=max(len(routes_found) - 1, 0), screening=screening,
                              retrieval=retrieval, full_text=full_text))
    unscreened = [i for i in identifiers if i not in touched]
    return Ledger(retrieved=retrieved, retrieved_partial=partial, unique=len(identifiers) if identifiers else None,
                  records=records, unscreened=unscreened,
                  excluded_after_reading=[Excluded(id=r['id'], citation=r['citation'], reason=r['full_text']['reason'])
                                          for r in records if r['full_text'] and r['full_text']['eligibility'] == 'irrelevant'],
                  not_retrieved=[Unread(id=r['id'], citation=r['citation'], status=r['retrieval']['status'],
                                        reason=r['retrieval']['reason'], attempts=r['retrieval']['attempts'])
                                 for r in records if r['retrieval'] and r['retrieval']['status'] not in RETRIEVED
                                 and not r['full_text']],
                  studies=studies(records))


def studies(records: list[Record]) -> Studies:
    """Count included studies and their reports. A study is core evidence when any of its reports is."""
    included = [(r['full_text']['eligibility'], r['full_text']['studies'] or [r['id']]) for r in records
                if r['full_text'] and r['full_text']['eligibility'] in ('core', 'supporting')]
    core = {study for role, keys in included if role == 'core' for study in keys}
    background = {study for _, keys in included for study in keys} - core
    core_reports = sum(1 for _, keys in included if core.intersection(keys))
    return Studies(core=len(core), core_reports=core_reports, background=len(background),
                   background_reports=len(included) - core_reports)
