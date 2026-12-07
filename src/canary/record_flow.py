"""Each retrieved record's path from search to inclusion, rebuilt from saved decisions."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TypedDict

from . import jsonl
from .candidate_index import CandidateIndex, Unscreened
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


class _Looked(TypedDict, total=False):
    looked: list[dict]


class Retrieval(_Looked):
    status: str | None
    reason: str | None
    attempted_at: str | None
    attempts: int


class _Readers(TypedDict, total=False):
    read_by: list[str]
    read_by_canary: bool


class FullText(_Readers):
    eligibility: str | None
    reason: str | None
    studies: list[str]
    decided_by: str | None


class Final(TypedDict):
    decision: str | None
    decided_by: str | None
    recorded_at: str | None
    software_suggested: bool
    pending: str | None
    disagreeing: list[str]
    decider: str | None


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


class Unheld(TypedDict):
    id: str
    citation: str
    eligibility: str | None
    reason: str | None
    attempted_at: str | None
    looked: list[dict]
    decided_by: str | None


class Excluded(TypedDict):
    id: str
    citation: str
    reason: str | None
    decided_by: str | None


class Studies(TypedDict):
    core: int
    core_reports: int
    background: int
    background_reports: int


class Method(TypedDict):
    requested: str | None
    recorded: str | None
    ended_by: str | None
    stopping_reason: str | None
    interrupted: str | None
    budget_stops: int


class Previous(TypedDict):
    reports: list[str]
    studies: list[str]


class _Earlier(TypedDict, total=False):
    previous: Previous | None
    unheld: list[Unheld]


class Ledger(_Earlier):
    retrieved: int | None
    retrieved_partial: bool
    unique: int | None
    records: list[Record]
    unscreened: list[str]
    method: Method
    excluded_after_reading: list[Excluded]
    not_retrieved: list[Unread]
    studies: Studies


def _dicts(values: object) -> list[dict]:
    return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []


def _lines(path: Path | None) -> list[dict]:
    if path is None or not path.is_file():
        return []
    result = []
    for line in jsonl.lines(path):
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


def _selection(workspace: Path) -> dict:
    from .coverage_runtime import read
    try:
        selection = read(workspace / 'selection.json', {})
    except (OSError, ValueError):
        return {}
    return selection if isinstance(selection, dict) else {}


def stamp(workspace: Path) -> int:
    """Date each new or changed screening decision the first time Canary reads it."""
    from .coverage_runtime import now, workspace_lock
    workspace = Path(workspace)
    with workspace_lock(workspace, 'screening-log'):
        latest = {line['work_id']: {k: line.get(k) for k in FIELDS} for line in _lines(workspace / LOG)}
        changed = [dict(work_id=d['work_id'], **{k: d.get(k) for k in FIELDS}, recorded_at=now())
                   for d in _decisions(_selection(workspace))
                   if {k: d.get(k) for k in FIELDS} != latest.get(d['work_id'])]
        if changed:
            with (workspace / LOG).open('a', encoding='utf-8') as stream:
                records = ''.join(json.dumps(line, ensure_ascii=False) + '\n' for line in changed)
                stream.write(jsonl.escape_separators(records))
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
    works = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        identifiers = [identifier for (identifier,) in db.execute('SELECT id FROM works ORDER BY position')]
        chosen = [i for i in identifiers if i in wanted]
        for start in range(0, len(chosen), 500):
            batch = chosen[start:start + 500]
            for identifier, record in db.execute(f"SELECT id, record FROM works WHERE id IN ({','.join('?' * len(batch))})", batch):
                try:
                    work = json.loads(record)
                except (TypeError, ValueError):
                    continue
                if isinstance(work, dict):
                    works[identifier] = {k: work.get(k) for k in ('authorships', 'publication_year', 'display_name', 'title', 'doi', 'returns')}
    return identifiers, works


def _returns(work: dict, routes: list[dict]) -> int:
    counts = work.get('returns')
    if isinstance(counts, dict) and counts:
        return sum(n for n in counts.values() if type(n) is int and n > 0)
    return len(routes)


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
                      method=method(None, selection), excluded_after_reading=[], not_retrieved=[], unheld=[],
                      studies=studies([]))
    log: dict[str, list[dict]] = {}
    for line in _lines(working_file(workspace, LOG)):
        log.setdefault(line['work_id'], []).append({k: line.get(k) for k in (*FIELDS, 'recorded_at')})
    decisions = {d['work_id']: d for d in _decisions(selection)}
    receipts = _receipts(workspace)
    reviews = {r['work_id']: r for r in _dicts(reviewed) if isinstance(r.get('work_id'), str)}
    touched = set(decisions) | set(receipts) | set(reviews)
    try:
        identifiers, works = _index(workspace, touched)
    except (sqlite3.Error, ValueError):
        identifiers, works = [], {}
    from .methods_search import routes
    order = [*(i for i in identifiers if i in touched), *sorted(touched - set(identifiers))]
    found = routes(workspace, order)
    records = []
    for identifier in order:
        decision = decisions.get(identifier)
        history = log.get(identifier, [])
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
                                  attempted_at=last.get('started_at'), attempts=len(attempts),
                                  **({'looked': _dicts(last['looked'])} if _dicts(last.get('looked')) else {}))
        review = reviews.get(identifier)
        full_text = FullText(eligibility=review.get('eligibility'), reason=review.get('reason'),
                             studies=[i for i in review.get('related_study_ids') or [] if isinstance(i, str)],
                             decided_by=None) if review else None
        routes_found = found.get(identifier, [])
        records.append(Record(id=identifier, citation=citation(works.get(identifier, {})), found_in=routes_found,
                              duplicate_retrievals=max(_returns(works.get(identifier, {}), routes_found) - 1, 0), screening=screening,
                              retrieval=retrieval, full_text=full_text))
    unscreened = [i for i in identifiers if i not in touched]
    return Ledger(retrieved=retrieved, retrieved_partial=partial, unique=len(identifiers) if identifiers else None,
                  records=records, unscreened=unscreened, method=method(workspace, selection), previous=previous(workspace),
                  **outcomes(records))


class _Unheld(TypedDict, total=False):
    unheld: list[Unheld]


class Outcomes(_Unheld):
    excluded_after_reading: list[Excluded]
    not_retrieved: list[Unread]
    studies: Studies


def held(record: Record) -> bool:
    """Whether Canary holds a text of the record. People's full-text decision on a report the research session never
    read, and Canary never retrieved, means people read it without Canary."""
    retrieval, full_text = record.get('retrieval'), record.get('full_text') or {}
    unread = full_text.get('read_by_canary') is False
    return not (unread and (retrieval is None or retrieval.get('status') not in RETRIEVED))


def outcomes(records: list[Record]) -> Outcomes:
    """List full-text exclusions and unretrieved reports, and count included studies, from each record's current state."""
    return Outcomes(
        excluded_after_reading=[Excluded(id=r['id'], citation=r['citation'], reason=r['full_text']['reason'],
                                         decided_by=r['full_text'].get('decided_by'))
                                for r in records if r['full_text'] and r['full_text']['eligibility'] == 'irrelevant'],
        not_retrieved=[Unread(id=r['id'], citation=r['citation'], status=r['retrieval']['status'],
                              reason=r['retrieval']['reason'], attempts=r['retrieval']['attempts'])
                       for r in records if r['retrieval'] and r['retrieval']['status'] not in RETRIEVED and not r['full_text']],
        unheld=[Unheld(id=r['id'], citation=r['citation'], eligibility=r['full_text']['eligibility'],
                       reason=(r['retrieval'] or {}).get('reason') if r['retrieval']
                       else 'Canary has no record of trying to retrieve it',
                       attempted_at=(r['retrieval'] or {}).get('attempted_at'),
                       looked=(r['retrieval'] or {}).get('looked') or [],
                       decided_by=r['full_text'].get('decided_by') or '; '.join(r['full_text'].get('read_by') or []))
                for r in records if not held(r)],
        studies=studies(records))


def unscreened_record(identifier: str) -> Record:
    """A record that was retrieved but untouched when the appendix was saved; only its ID was kept."""
    return Record(id=identifier, citation='Citation not saved; the record was unscreened when the appendix was saved.',
                  found_in=[], duplicate_retrievals=0, screening=None, retrieval=None, full_text=None)


def method(workspace: Path | None, selection: dict) -> Method:
    """Name the selection method requested and recorded, and what ended the work."""
    def saved(name: str) -> dict:
        path = working_file(workspace, name) if workspace is not None else None
        try:
            value = json.loads(path.read_bytes()) if path is not None else {}
        except (OSError, ValueError):
            value = {}
        return value if isinstance(value, dict) else {}
    run, receipt = saved('run.json'), saved('research-receipt.json')
    selection = selection if isinstance(selection, dict) else {}
    requested = 'citation-guided' if run.get('citation_graph_requested') else run.get('selection_method')
    interrupted = 'budget' if receipt.get('capacity_hold') else 'time' if receipt.get('timed_out') else None
    return Method(requested=requested, recorded=selection.get('method') if isinstance(selection.get('method'), str) else None,
                  ended_by=selection.get('ended_by') if isinstance(selection.get('ended_by'), str) else None,
                  stopping_reason=selection.get('stopping_reason') if isinstance(selection.get('stopping_reason'), str) else None,
                  interrupted=interrupted, budget_stops=len([h for h in receipt.get('capacity_exhaustions') or [] if h]))


def studies(records: list[Record]) -> Studies:
    """Count included studies and their reports. A study is core evidence when any of its reports is."""
    included = [(r['full_text']['eligibility'], r['full_text']['studies'] or [r['id']]) for r in records
                if r['full_text'] and r['full_text']['eligibility'] in ('core', 'supporting')]
    core = {study for role, keys in included if role == 'core' for study in keys}
    background = {study for _, keys in included for study in keys} - core
    core_reports = sum(1 for _, keys in included if core.intersection(keys))
    return Studies(core=len(core), core_reports=core_reports, background=len(background),
                   background_reports=len(included) - core_reports)


class Identification(TypedDict):
    matched: int | None
    matched_partial: bool
    retrieved: int | None
    retrieved_partial: bool
    not_fetched: int | None
    not_fetched_bound: str
    duplicates: int | None
    unique: int | None


class Screened(TypedDict):
    screened: int
    excluded: int
    excluded_by: dict[str, int]
    awaiting: int
    deferred: int
    disagreeing: int


class _NotHeld(TypedDict, total=False):
    not_held: int


class Sought(_NotHeld):
    sought: int
    not_retrieved: int
    awaiting: int
    without_decision: int


class _IncludedUnheld(TypedDict, total=False):
    included_unheld: int


class Assessed(_IncludedUnheld):
    assessed: int
    excluded: int
    undecided: int
    included: int


class Cutoff(TypedDict):
    query_id: str
    source: str
    search: str
    round: int | None
    last_search: str | None
    page_limit: int | None
    ended: str


class Row(TypedDict):
    stage: str
    label: str
    value: str
    side: bool


class Update(TypedDict):
    earlier_reports: int
    new_reports: int
    earlier_studies: int | None
    new_studies: int | None


class Flow(TypedDict):
    identification: Identification
    screening: Screened
    retrieval: Sought
    eligibility: Assessed
    studies: Studies
    cutoffs: list[Cutoff]
    method: Method
    template: str
    sources: dict[str, int | None]
    update: Update | None
    table: list[Row]
    differences: list[str]
    final: bool


REGISTERS = ('clinicaltrials', 'osf')
TEMPLATES = {'new': 'PRISMA 2020 flow diagram for new reviews which included searches of databases and registers only',
             'updated': 'PRISMA 2020 flow diagram for updated reviews which included searches of databases and registers only'}
DECIDERS = {'person': 'people', 'software': 'software alone', 'session': 'the research session'}
BOUNDS = {'exact': '{}', 'lower': 'at least {}', 'upper': 'at most {}', 'unknown': 'not known'}


def waiting(screened: Screened) -> str:
    """Say how many records awaiting screening were deferred or have disagreeing decisions, or nothing."""
    parts = [text for number, text in ((screened['deferred'], f"{screened['deferred']:,} deferred"),
                                       (screened['disagreeing'], f"{screened['disagreeing']:,} with disagreeing decisions")) if number]
    return ' and '.join(parts)


def _count(number: int) -> str:
    return f'{number:,}'


def _value(number: int | None, partial: bool = False) -> str:
    return 'not known' if number is None else f'at least {_count(number)}' if partial else _count(number)


def previous(workspace: Path | None) -> Previous | None:
    """The reports and studies an earlier review included, when this run continues that review."""
    from .coverage_runtime import read
    if workspace is None:
        return None
    try:
        run = read(Path(workspace) / 'run.json', {})
        state = read(working_file(workspace, 'research-state.json') or Path(workspace) / 'research-state.json', {})
    except (OSError, ValueError):
        return None
    research = run.get('research_state') if isinstance(run, dict) else None
    if not isinstance(research, dict) or not research.get('continue_research') or not isinstance(state, dict):
        return None
    rows = [r for r in _dicts(state.get('reviewed_papers')) if r.get('eligibility') in ('core', 'supporting')]
    return Previous(reports=sorted({r['work_id'] for r in rows if isinstance(r.get('work_id'), str)}),
                    studies=sorted({s for r in rows if isinstance(r.get('related_study_ids'), list)
                                    for s in r['related_study_ids'] if isinstance(s, str)}))


def _table(counts: Flow, groups: dict[str, set[str]] | None, distinct: int | None) -> tuple[list[Row], list[str]]:
    found, screened, sought, read, studies = (counts['identification'], counts['screening'], counts['retrieval'],
                                             counts['eligibility'], counts['studies'])
    rows: list[Row] = []

    def add(stage: str, label: str, value: str, side: bool = False) -> None:
        rows.append(Row(stage=stage, label=label, value=value, side=side))
    add('Identification', 'Matches reported by the sources', _value(found['matched'], found['matched_partial']))
    for name, number in counts['sources'].items():
        if number is not None:
            add('Identification', f'From {name}', _count(number))
    add('Identification', 'Records fetched', _value(found['retrieved'], found['retrieved_partial']))
    add('Identification', 'Matches never fetched', BOUNDS[found['not_fetched_bound']].format(
        _count(found['not_fetched']) if type(found['not_fetched']) is int else found['not_fetched']), True)
    add('Identification', 'Duplicates removed', _value(found['duplicates'], found['retrieved_partial']), True)
    add('Identification', 'Unique records', _value(found['unique']))
    by = '; '.join(f"{n:,} by {DECIDERS.get(k, k)}" for k, n in screened['excluded_by'].items())
    held = waiting(screened)
    add('Screening', 'Records screened', _count(screened['screened']))
    add('Screening', 'Excluded at screening', _count(screened['excluded']) + (f' ({by})' if by else ''), True)
    add('Screening', 'Awaiting screening', _count(screened['awaiting']) + (f' ({held})' if held else ''), True)
    add('Retrieval', 'Reports sought', _count(sought['sought']))
    add('Retrieval', 'Not retrieved', _count(sought['not_retrieved']), True)
    if sought.get('not_held'):
        add('Retrieval', 'No text held by Canary; assessed by people', _count(sought['not_held']), True)
    add('Retrieval', 'Awaiting retrieval or full-text review', _count(sought['awaiting']), True)
    if sought['without_decision']:
        add('Retrieval', 'Fetched without a recorded screening decision', _count(sought['without_decision']), True)
    add('Eligibility', 'Reports assessed', _count(read['assessed']))
    add('Eligibility', 'Excluded after full-text review', _count(read['excluded']), True)
    add('Eligibility', 'Assessed without a decision', _count(read['undecided']), True)
    add('Included', 'Reports included', _count(read['included']) + (
        f" ({read['included_unheld']:,} without a text held by Canary)" if read.get('included_unheld') else ''))
    add('Included', 'Distinct studies', _value(distinct) if groups is not None else
        f"{studies['core'] + studies['background']:,} ({studies['core']:,} core evidence, {studies['background']:,} background)")
    update = counts['update']
    if update is not None:
        add('Included', 'Reports from the earlier review', _count(update['earlier_reports']))
        add('Included', 'Newly found reports', _count(update['new_reports']))
        add('Included', 'Studies from the earlier review', _value(update['earlier_studies']))
        add('Included', 'Newly found studies', _value(update['new_studies']))
    differences = []
    if found['unique'] is not None and screened['screened'] + screened['awaiting'] != found['unique']:
        differences.append(f"{screened['screened'] + screened['awaiting']} records were screened or await screening, "
                           f"but {found['unique']} unique records were fetched.")
    if read['included'] > sought['sought']:
        differences.append(f"{read['included']} reports were included, but only {sought['sought']} were sought.")
    if read['assessed'] != read['excluded'] + read['undecided'] + read['included']:
        differences.append(f"{read['assessed']} reports were assessed, but the eligibility outcomes add up to "
                           f"{read['excluded'] + read['undecided'] + read['included']}.")
    return rows, differences


def _decision(record: Record) -> str | None:
    final = record.get('final')
    if final is not None:
        return final['decision']
    return (record['screening'] or {}).get('decision')


def _decider(record: Record) -> str:
    final = record.get('final')
    if final is not None and final['decider']:
        return final['decider']
    return 'software' if (record['screening'] or {}).get('decided_by') == 'software_only' else 'session'


def flow(searches: list[dict], accounted: Ledger, groups: dict[str, set[str]] | None = None, distinct: int | None = None) -> Flow:
    """Count records at each stage from saved searches and decisions, without contacting any source.

    groups maps each study to its reports; with it, the included stage counts distinct studies and an
    updated review splits them into earlier and newly found, unknown while the distinct count is unknown."""
    attempted = [row for row in searches if row.get('attempted')]
    matches: dict[tuple, list[int]] = {}
    for row in attempted:
        matches.setdefault((row['query_id'], row['source']), []).extend([row['matched']] if type(row.get('matched')) is int else [])
    known = [max(values) for values in matches.values() if values]
    matched = sum(known) if known else None
    retrieved, unique = accounted['retrieved'], accounted['unique']
    screened = excluded = awaiting = deferred = disagreeing = sought = assessed = not_retrieved = without_decision = 0
    by: dict[str, int] = {}
    assessed_excluded = included = undecided = not_held = included_unheld = 0
    for record in accounted['records']:
        decision, full_text, retrieval = _decision(record), record['full_text'], record['retrieval']
        tried = retrieval is not None or full_text is not None
        sought += tried or decision == 'include'
        not_retrieved += retrieval is not None and full_text is None and retrieval['status'] not in RETRIEVED
        without_decision += tried and decision not in ('include', 'exclude')
        if full_text is not None:
            screened += 1
            assessed += 1
            eligibility = full_text['eligibility']
            assessed_excluded += eligibility == 'irrelevant'
            included += eligibility in ('core', 'supporting')
            not_held += not held(record)
            included_unheld += eligibility in ('core', 'supporting') and not held(record)
            undecided += eligibility not in ('irrelevant', 'core', 'supporting')
        elif decision == 'exclude':
            screened += 1
            excluded += 1
            by[_decider(record)] = by.get(_decider(record), 0) + 1
        elif decision == 'include' or (retrieval and decision not in ('defer', None)):
            screened += 1
        else:
            awaiting += 1
            deferred += decision == 'defer'
            disagreeing += bool((record.get('final') or {}).get('disagreeing'))
    awaiting += len(accounted['unscreened'])
    lower, upper = len(known) < len(matches), accounted['retrieved_partial']
    bound = ('unknown' if matched is None or retrieved is None or (lower and upper)
             else 'lower' if lower else 'upper' if upper else 'exact')
    result = Flow(
        identification=Identification(
            matched=matched, matched_partial=lower, retrieved=retrieved,
            retrieved_partial=accounted['retrieved_partial'],
            not_fetched=None if bound == 'unknown' else max(matched - retrieved, 0), not_fetched_bound=bound,
            duplicates=max(retrieved - unique, 0) if retrieved is not None and unique is not None else None, unique=unique),
        screening=Screened(screened=screened, excluded=excluded, excluded_by={k: by[k] for k in ('person', 'software', 'session') if k in by}, awaiting=awaiting, deferred=deferred,
                           disagreeing=disagreeing),
        retrieval=Sought(sought=sought, not_retrieved=not_retrieved, awaiting=sought - assessed - not_retrieved,
                         without_decision=without_decision, **({'not_held': not_held} if not_held else {})),
        eligibility=Assessed(assessed=assessed, excluded=assessed_excluded, undecided=undecided, included=included,
                             **({'included_unheld': included_unheld} if included_unheld else {})),
        studies=studies(accounted['records']),
        cutoffs=[Cutoff(query_id=row['query_id'], source=row['source'], search=row['search'], round=row.get('round'),
                        last_search=row.get('last_search'), page_limit=row.get('page_limit'),
                        ended=row.get('ended') or 'No stopping reason was recorded.') for row in attempted],
        method=accounted.get('method') or method(None, {}), template='', sources={}, update=None, table=[],
        differences=[], final=False)
    by_kind: dict[str, dict[tuple, list[int]]] = {'databases': {}, 'registers': {}}
    for row in attempted:
        kind = 'registers' if row['source'] in REGISTERS else 'databases'
        by_kind[kind].setdefault((row['query_id'], row['source']), []).extend(
            [row['matched']] if type(row.get('matched')) is int else [])
    result['sources'] = {kind: sum(max(v) for v in found.values() if v) if any(found.values()) else None
                         for kind, found in by_kind.items()}
    earlier = accounted.get('previous')
    if earlier is not None:
        chosen = {r['id'] for r in accounted['records'] if (r['full_text'] or {}).get('eligibility') in ('core', 'supporting')}
        old = chosen & set(earlier['reports'])
        holding = {study for study, members in (groups or {}).items() if members & chosen}
        prior = {study for study in holding if groups[study] & old or study in earlier['studies']}
        settled = groups is not None and distinct is not None
        result['update'] = Update(earlier_reports=len(old), new_reports=len(chosen - old),
                                  earlier_studies=len(prior) if settled else None,
                                  new_studies=len(holding - prior) if settled else None)
    result['template'] = TEMPLATES['updated' if earlier is not None else 'new']
    result['table'], result['differences'] = _table(result, groups, distinct)
    result['final'] = not result['differences']
    return result


STOPS = ('access', 'time', 'budget')


def _decided(workspace) -> dict[str, str]:
    return {d['work_id']: d.get('decision') for d in _decisions(_selection(Path(workspace)))}


def unscreened(workspace, limit: int = 50) -> Unscreened:
    """List retrieved, deduplicated records that have no screening decision yet, in index order."""
    decided = _decided(workspace)
    screened = deferred = remaining = 0
    records = []
    if not (workspace/'.candidate-index.sqlite').is_file():
        return Unscreened(screened=0, deferred=0, remaining=0, records=[])
    with CandidateIndex(workspace) as index:
        for identifier, candidate in index.candidates():
            decision = decided.get(identifier)
            if decision in ('include', 'exclude'):
                screened += 1
            elif decision == 'defer':
                deferred += 1
            else:
                remaining += 1
                if len(records) < limit:
                    try:
                        records.append(json.loads(candidate))
                    except (TypeError, ValueError):
                        records.append({'id': identifier, 'unreadable': True})
    return Unscreened(screened=screened, deferred=deferred, remaining=remaining, records=records)


def screening_gap(workspace) -> int:
    """Count records a screen-all run left without a decision when no access, time or budget stop explains it."""
    from .coverage_runtime import read
    workspace = Path(workspace)
    if read(workspace/'run.json', {}).get('selection_method') != 'screen-all':
        return 0
    ended = _selection(workspace).get('ended_by')
    return 0 if ended in STOPS else unscreened(workspace, 0)['remaining']
