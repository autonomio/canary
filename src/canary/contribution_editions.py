"""Contribution editions: the sealed export, then each complete export with the run's decided corrections applied."""
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable, Iterator

from . import contribution_privacy, sealed_envelopes, value_corrections

TABLE = 'contribution_editions'
ENVELOPES = 'envelope_sets'
CHECKS = 'envelope_checks'
RESEARCH = 'canary-research.json'
APPLIED = ('accepted', 'modified')
Record = dict[str, Any]


class EditionRefused(ValueError):
    """The decisions would make an edition that fails the sealed export's final checks."""


def _table(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None


def sealed_bytes(workspace: Path) -> bytes:
    """Edition 1, including any workspace field recorded before portable downloads."""
    from . import bundle_connectors, export_parts
    return export_parts.file_bytes(bundle_connectors.compact(bundle_connectors.resolvent(workspace)))


def unlinked(editions: list[Record]) -> list[str]:
    """Why the protocol 1.4 and later editions among `editions`, all of a run's editions oldest first, do not follow one
    another: each must give its own number and the canonical-JSON digest of the edition before it, and edition 1 none,
    and no edition may return to an older protocol after one sent under 1.4 or later."""
    problems = []
    newer = False
    for index, row in enumerate(editions):
        try:
            document = json.loads(row['body'])
        except (TypeError, ValueError):
            document = None
        if not isinstance(document, dict):
            problems.append(f"Contribution edition {row['number']} cannot be read")
            continue
        if not sealed_envelopes.protocol(document):
            if newer:
                problems.append(f"Contribution edition {row['number']} follows a protocol 1.4 or later edition under an older "
                                'protocol')
            continue
        newer = True
        try:
            expected = None if index == 0 else sealed_envelopes.digest(json.loads(editions[index - 1]['body']))
        except (TypeError, ValueError):
            problems.append(f"Contribution edition {row['number']} follows an edition that cannot be read")
            continue
        if document.get('edition') != {'number': row['number'], 'replaces_sha256': expected}:
            problems.append(f"Contribution edition {row['number']} does not name its number and the edition it follows")
    return problems


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def stored(db: sqlite3.Connection, numbers: list[int] | None = None) -> list[Record]:
    """The stored editions, oldest first, with their bytes: all of them, or only those in `numbers`, where -1 is the
    latest. Only the editions read are loaded and checked against their SHA-256."""
    if not _table(db):
        return []
    count, first, latest = db.execute(f'SELECT COUNT(*), MIN(number), MAX(number) FROM {TABLE}').fetchone()
    if count and (first, latest) != (1, count):
        raise EditionRefused('A stored contribution edition has changed since it was recorded')
    if not count:
        return []
    query = f'SELECT number, last_entry, sha256, body FROM {TABLE}'
    if numbers is None:
        rows = db.execute(query + ' ORDER BY number').fetchall()
    else:
        wanted = sorted({latest if n == -1 else n for n in numbers})
        rows = db.execute(query + f" WHERE number IN ({','.join('?' * len(wanted))}) ORDER BY number", wanted).fetchall()
    found = []
    for number, last_entry, sha256, body in rows:
        if _sha(body) != sha256:
            raise EditionRefused('A stored contribution edition has changed since it was recorded')
        found.append({'number': number, 'last_entry': last_entry, 'sha256': sha256, 'body': bytes(body)})
    for row in found:
        try:
            held = envelope_set(db, row['number'])
        except EditionRefused as error:
            row.update(envelopes_sha256=None, envelopes_refused=str(error))
            continue
        row['envelopes_sha256'] = held['sha256'] if held else None
    return found


def _has(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def builder() -> Record:
    """The envelope builder as software: Canary's version and the fingerprint of the installed Canary package. A new
    fingerprint means the envelopes may be out of date, not that they changed."""
    from .evaluation_results import _package
    return {'kind': 'software', 'name': 'canary', 'version': _package() or 'unknown', 'builder_sha256': fingerprint()}


@lru_cache(maxsize=1)
def fingerprint() -> str:
    """The SHA-256 of every file in the installed Canary package, by its path in the package, skipping compiled
    bytecode. The builder reaches most of the package through its imports, so the whole package is its fingerprint."""
    from importlib.resources import files
    digest = hashlib.sha256()
    pending = [('', files('canary'))]
    found = []
    while pending:
        prefix, folder = pending.pop()
        for item in folder.iterdir():
            path = prefix + item.name
            if item.is_dir():
                if item.name != '__pycache__':
                    pending.append((path + '/', item))
            elif not item.name.endswith('.pyc'):
                found.append((path, item))
    for path, item in sorted(found, key=lambda pair: pair[0]):
        digest.update(path.encode() + b'\0' + hashlib.sha256(item.read_bytes()).digest())
    return digest.hexdigest()


class InstallMismatch(Exception):
    """Canary's installed version differs from its source, so nothing it builds may be recorded."""


def source_version() -> str | None:
    """The version in the pyproject.toml beside Canary's source, when Canary runs from a checkout; None otherwise. Only
    the [project] table's name and version lines are read, so it needs no TOML parser; a canary table whose version
    cannot be read gives an empty version, which no install matches."""
    import re
    path = Path(__file__).resolve().parents[2] / 'pyproject.toml'
    if not path.is_file():
        return None
    table = re.search(r'^\[project\]\s*$(.*?)(?=^\[|\Z)', path.read_text(encoding='utf-8'), re.M | re.S)
    if table is None:
        return None
    fields = dict((key, first or second) for key, first, second in
                  re.findall(r'''^(name|version)\s*=\s*(?:"([^"]*)"|'([^']*)')\s*(?:#.*)?$''', table.group(1), re.M))
    if fields.get('name') != 'canary':
        return None
    return fields.get('version', '')


def check_installed() -> None:
    """Refuse when the installed version metadata differs from the checkout's pyproject.toml, so an edition never
    records a stale version."""
    from .evaluation_results import _package
    expected, installed = source_version(), _package()
    if expected is not None and installed != expected:
        raise InstallMismatch(f'Canary is installed as {installed or "nothing"} but its source is {expected}; reinstall it '
                             'before making a contribution edition')


def _create_envelope_tables(db: sqlite3.Connection) -> None:
    db.execute(f'CREATE TABLE IF NOT EXISTS {ENVELOPES}(number INTEGER PRIMARY KEY, last_entry TEXT, builder TEXT NOT NULL, '
               'sha256 TEXT NOT NULL, body BLOB NOT NULL)')
    db.execute(f'CREATE TABLE IF NOT EXISTS {CHECKS}(id INTEGER PRIMARY KEY AUTOINCREMENT, number INTEGER NOT NULL, '
               'last_entry TEXT, builder_sha256 TEXT NOT NULL, version TEXT, checked_at TEXT)')
    held = {row[1] for row in db.execute(f'PRAGMA table_info({CHECKS})')}
    for column in ('version', 'checked_at'):
        if column not in held:
            db.execute(f'ALTER TABLE {CHECKS} ADD COLUMN {column} TEXT')


def check_sets(db: sqlite3.Connection) -> None:
    """Refuse a history any of whose stored envelope sets `envelope_set` or `check_relations` would refuse."""
    if _has(db, ENVELOPES):
        for (number,) in db.execute(f'SELECT number FROM {ENVELOPES} ORDER BY number').fetchall():
            check_relations(db, number, envelope_set(db, number)['body'])


def envelope_set(db: sqlite3.Connection, number: int) -> Record | None:
    """The envelope set stored with edition `number`, or None when it has none. It is refused unless it matches its
    SHA-256, names that edition by number and SHA-256, and names its builder."""
    if not _has(db, ENVELOPES):
        return None
    row = db.execute(f'SELECT last_entry, builder, sha256, body FROM {ENVELOPES} WHERE number=?', (number,)).fetchone()
    if row is None:
        return None
    if _sha(row[3]) != row[2]:
        raise EditionRefused('A stored envelope set has changed since it was recorded')
    try:
        made_by, value = json.loads(row[1]), json.loads(row[3])
    except ValueError as error:
        raise EditionRefused(f'The envelope set stored with edition {number} is not JSON') from error
    named = value.get('edition') if isinstance(value, dict) else None
    edition = db.execute(f'SELECT sha256 FROM {TABLE} WHERE number=?', (number,)).fetchone() if _table(db) else None
    if not isinstance(named, dict) or edition is None or (named.get('number'), named.get('sha256')) != (number, edition[0]):
        raise EditionRefused(f'The envelope set stored with edition {number} names another edition')
    if not isinstance(made_by, dict) or not isinstance(made_by.get('builder_sha256'), str):
        raise EditionRefused(f'The envelope set stored with edition {number} names no builder')
    return {'number': number, 'last_entry': row[0], 'builder': made_by, 'sha256': row[2], 'body': bytes(row[3])}


def last_check(db: sqlite3.Connection, number: int) -> Record | None:
    """The most recent time edition `number`'s envelopes were built and compared with its stored set: the edition,
    the decisions through which they were built, the fingerprint and Canary version that built them, and when."""
    if not _has(db, CHECKS):
        return None
    held = {row[1] for row in db.execute(f'PRAGMA table_info({CHECKS})')}
    extra = [c if c in held else 'NULL' for c in ('version', 'checked_at')]
    row = db.execute(f'SELECT number, last_entry, builder_sha256, {", ".join(extra)} FROM {CHECKS} WHERE number=? '
                     'ORDER BY id DESC LIMIT 1', (number,)).fetchone()
    if row is None:
        return None
    return {'number': row[0], 'last_entry': row[1], 'builder_sha256': row[2], 'version': row[3], 'checked_at': row[4]}


def take_checks(db: sqlite3.Connection, incoming: sqlite3.Connection, numbers: list[int]) -> None:
    """Add the imported rebuild checks of the editions whose envelope sets were just taken from the import, in the
    import's order after the check that stored each set. An edition the service already held a set for keeps its own
    checks, so an older copy never replaces the latest one."""
    if not numbers or not _has(incoming, CHECKS):
        return
    _create_envelope_tables(db)
    held = {row[1] for row in incoming.execute(f'PRAGMA table_info({CHECKS})')}
    extra = [c if c in held else 'NULL' for c in ('version', 'checked_at')]
    for number in numbers:
        rows = incoming.execute(f'SELECT last_entry, builder_sha256, {", ".join(extra)} FROM {CHECKS} WHERE number=? '
                                'ORDER BY id', (number,)).fetchall()
        for last_entry, builder_sha256, version, checked_at in rows[1:]:
            if isinstance(builder_sha256, str) and re.fullmatch('[0-9a-f]{64}', builder_sha256):
                db.execute(f'INSERT INTO {CHECKS}(number, last_entry, builder_sha256, version, checked_at) '
                           'VALUES (?, ?, ?, ?, ?)', (number, last_entry, builder_sha256, version, checked_at))


def envelope_bytes(found: Record) -> bytes:
    """An envelope set as stored: canonical JSON, so its SHA-256 names its content."""
    return json.dumps(found, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def check_relations(db: sqlite3.Connection, number: int, body: bytes) -> None:
    """Refuse the envelope set `body` for edition `number` unless the edition records in `claim_envelopes.relations`
    exactly the relations the set lists (`sealed_envelopes.relation_problems`). A set that is not JSON is left to
    `envelope_set`, which refuses it when read."""
    from . import sealed_envelopes
    try:
        value = json.loads(body)
    except ValueError:
        return
    row = db.execute(f'SELECT body FROM {TABLE} WHERE number=?', (number,)).fetchone() if _table(db) else None
    try:
        document = _expanded(row[0]) if row is not None else None
        problems = (sealed_envelopes.relation_problems(document, value) if isinstance(document, dict)
                    and isinstance(value, dict) else [])
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise EditionRefused(f'Edition {number}, which the envelope set is stored with, cannot be read') from error
    if problems:
        raise EditionRefused(f'Edition {number} records relations its envelopes do not send: ' + '; '.join(problems))


def keep_envelopes(db: sqlite3.Connection, number: int, last_entry: str | None, made_by: Record, body: bytes) -> str:
    """Store edition `number`'s envelope set once, after `check_relations`; an edition that already has one refuses
    another."""
    _create_envelope_tables(db)
    if db.execute(f'SELECT 1 FROM {ENVELOPES} WHERE number=?', (number,)).fetchone() is not None:
        raise EditionRefused('This contribution edition already has its envelope set')
    check_relations(db, number, body)
    db.execute(f'INSERT INTO {ENVELOPES} VALUES (?, ?, ?, ?, ?)',
               (number, last_entry, json.dumps(made_by, sort_keys=True), _sha(body), body))
    checked(db, number, last_entry, made_by)
    return _sha(body)


def checked(db: sqlite3.Connection, number: int, last_entry: str | None, made_by: Record) -> None:
    """Record that the envelopes built through `last_entry` equal edition `number`'s stored set: the fingerprint and
    Canary version that built them, and when."""
    _create_envelope_tables(db)
    db.execute(f'INSERT INTO {CHECKS}(number, last_entry, builder_sha256, version, checked_at) VALUES (?, ?, ?, ?, ?)',
               (number, last_entry, made_by['builder_sha256'], made_by.get('version'),
                datetime.now(timezone.utc).isoformat(timespec='seconds')))


def _expanded(body: bytes) -> Record:
    from . import bundle_encoding
    return bundle_encoding.expand(json.loads(body))


def _research(document: Record) -> tuple[int, Record]:
    for index, artifact in enumerate(document['result']['artifacts']):
        if artifact.get('name') == RESEARCH:
            return index, json.loads(artifact['content'])
    raise EditionRefused('The contribution carries no research payload to correct')


def _corrections(entries: list[Record], every: list[Record]) -> list[Record]:
    replaced = {e['replaces'] for e in entries if e.get('replaces')}
    status = {e['id']: e['decision']['status'] for e in every}
    chosen = []
    for entry in entries:
        decision = entry['decision']
        subject = entry.get('subject_id') or decision.get('subject_id') or ''
        if not subject.startswith('value:'):
            continue
        if status.get(entry.get('replaces')) in APPLIED and decision['status'] == 'rejected':
            raise EditionRefused('A sent correction is changed by recording a new correction to the same field, not by '
                                 'rejecting it')
        if decision['status'] in APPLIED and entry['id'] not in replaced:
            chosen.append(entry)
    return chosen


def _view(metadata: Record, research: Record) -> None:
    """Carry the corrected values, claim text and summary into the researcher-facing findings a retained bundle keeps
    in canary_view: each study and study result is the corrected record, each claim takes its corrected text and a
    withdrawn claim is left out."""
    view = metadata.get('canary_view')
    answer = view.get('answer') if isinstance(view, dict) else None
    if not isinstance(answer, dict):
        return
    for name in ('studies', 'study_results'):
        if isinstance(answer.get(name), list):
            corrected = {r.get('id'): r for r in research.get(name, []) if isinstance(r, dict)}
            answer[name] = [deepcopy(corrected.get(r.get('id'), r)) if isinstance(r, dict) else r for r in answer[name]]
    if isinstance(answer.get('claims'), list):
        texts = {c['id']: c['text'] for c in research.get('claims', [])}
        answer['claims'] = [dict(c, text=texts[c.get('id')]) if isinstance(c, dict) and c.get('id') in texts else c
                            for c in answer['claims'] if not isinstance(c, dict) or c.get('id') in texts]
    if 'executive_summary' in answer and 'executive_summary' in research:
        answer['executive_summary'] = deepcopy(research['executive_summary'])


def _change(entry: Record, change: Record) -> Record:
    decision = entry['decision']
    return {'entry_id': entry['id'], 'recorded_at': entry.get('recorded_at'), **change, 'reason': decision['reason'],
            'evidence': decision['evidence'], 'decided_by': decision['decided_by'], 'checked_by': decision.get('checked_by')}


def _verify(research: Record, sealed: Record) -> None:
    """The sealed export's final checks, run on the corrected contribution with the audited text and study records in
    place: the audit covered those, and each claim a correction touches is marked as corrected after it."""
    if 'verification' not in research and 'verification' not in sealed:
        return
    if research.get('verification', {}).get('version') != 1:
        raise ValueError('the run records a verification Canary cannot check, so no corrected edition can be checked as '
                         'the sealed export was')
    from .corrections import verify_final
    original = {c['id']: c['text'] for c in sealed.get('claims', [])}
    checked = deepcopy(research)
    for claim in checked.get('claims', []):
        claim['text'] = original.get(claim['id'], claim['text'])
    audited_summary = sealed.get('executive_summary') or []
    for index, row in enumerate(checked.get('executive_summary') or []):
        if isinstance(row, dict) and index < len(audited_summary) and isinstance(audited_summary[index], dict):
            row['text'] = audited_summary[index].get('text', row.get('text'))
    for name in ('study_results', 'studies'):
        audited = {r.get('id'): r for r in sealed.get(name, []) if isinstance(r, dict)}
        checked[name] = [audited.get(r.get('id'), r) if isinstance(r, dict) else r for r in checked.get(name, [])]
    verify_final(checked)


def build(previous: bytes, sealed: bytes, entries: list[Record], number: int, last_entry: str,
          earlier: list[Record], workspace: Path | None = None, provenance: Record | None = None, *,
          envelopes: Callable[[Record], Record] | None = None, made_by: Record | None = None,
          every_claim: bool = False) -> tuple[bytes, list[Record]]:
    """Edition `number`: edition number−1 with each correction in `entries` applied, checked as the sealed export is.
    An edition made for another reason than a correction names it in `provenance`. A protocol 1.4 or later edition names the
    edition it replaces by Resolvent's digest and carries the envelopes `envelopes` builds from the corrected edition
    without them. When the builder fails, `every_claim` says a decision since the previous edition can change any
    claim's envelope, so none keeps its previous one."""
    from . import bundle_connectors, export_parts
    document = _expanded(previous)
    index, research = _research(document)
    prior = deepcopy(research)
    _, original = _research(_expanded(sealed))
    changes = []
    held = value_corrections.held_passages(research, workspace)
    for entry in entries:
        try:
            research, change = value_corrections.apply(research, entry['decision'], held)
        except ValueError as error:
            raise EditionRefused(str(error)) from error
        paired = change.pop('paired', None)
        changes.append(_change(entry, change))
        if paired:
            changes.append(_change(entry, dict(change, **paired, claims=[], summary=[])))
    try:
        _verify(research, original)
    except ValueError as error:
        raise EditionRefused('The corrected contribution fails a final check: ' + str(error)) from error
    escaped = document['result']['artifacts'][index]['content'].isascii()
    document['result']['artifacts'][index] = dict(document['result']['artifacts'][index],
                                                  content=json.dumps(research, ensure_ascii=escaped))
    metadata = document['method_metadata']
    mapping = metadata.get('id_map', {}).get('claims', {})
    texts = {c['id']: c['text'] for c in research.get('claims', [])}
    kept = {mapping.get(identifier, identifier) for identifier in texts}
    touched = {}
    for change in [*earlier, *changes]:
        for claim in change['claims']:
            local = mapping.get(claim['claim_id'], claim['claim_id'])
            if claim['outcome'] == 'revised' or touched.get(local, {}).get('outcome') != 'revised':
                touched[local] = {'entry_id': change['entry_id'], 'outcome': claim['outcome']}
    for claim in document.get('claims', []):
        canary = next((k for k, v in mapping.items() if v == claim['id']), claim['id'])
        if canary in texts:
            claim['statement'] = texts[canary]
    document['claims'] = [c for c in document.get('claims', []) if c['id'] in kept]
    claim_metadata = metadata.get('claim_metadata', {})
    for identifier in list(claim_metadata):
        if identifier not in kept:
            del claim_metadata[identifier]
        elif identifier in touched:
            canary = next((k for k, v in mapping.items() if v == identifier), identifier)
            claim_metadata[identifier]['corrected_after_audit'] = dict(touched[identifier], audited=False,
                                                                       note=_NOTES[touched[identifier]['outcome']])
            if 'statement_sha256' in claim_metadata[identifier]:
                claim_metadata[identifier]['statement_sha256'] = hashlib.sha256(texts[canary].encode()).hexdigest()
    _view(metadata, research)
    if 'study_results' in metadata:
        results = {r['id']: r for r in research.get('study_results', [])}
        metadata['study_results'] = [dict(results.get(r['id'], r), claim_ids=[c for c in r.get('claim_ids', []) if c in kept])
                                     for r in metadata['study_results']]
    listed = earlier + changes
    summary_texts = [row.get('text') for row in research.get('executive_summary') or [] if isinstance(row, dict)]
    if any(summary_texts):
        document['result']['summary'] = '\n\n'.join(text for text in summary_texts if text)
    revised = sorted({mapping.get(c['claim_id'], c['claim_id']) for change in listed for c in change['claims']
                      if c['outcome'] == 'revised'} & kept)
    restated = sorted({e['index'] for change in listed for e in change.get('summary', []) if e['outcome'] == 'revised'})
    based = sorted({mapping.get(c['claim_id'], c['claim_id']) for change in listed for c in change['claims']
                    if c['outcome'] == 'unchanged'} & kept)
    metadata['contribution_edition'] = {
        'number': number, 'previous_sha256': _sha(previous), 'last_entry': last_entry,
        'not_audited': {'claim_ids': revised, 'executive_summary_entries': restated, 'claims_on_corrected_values': based,
                        'note': UNAUDITED},
        'corrections': listed, **({'provenance': provenance} if provenance else {})}
    limitations = document['result'].setdefault('limitations', [])
    if UNAUDITED not in limitations and (revised or restated or based):
        limitations.append(UNAUDITED)
    if sealed_envelopes.protocol(document):
        document['edition'] = {'number': number, 'replaces_sha256': sealed_envelopes.digest(json.loads(previous))}
        if envelopes is not None:
            reached = None if every_claim else sealed_envelopes.affected(prior, research)
            now = ({c['id'] for c in document['claims']} if reached is None else
                   {mapping.get(c['claim_id'], c['claim_id']) for change in changes for c in change['claims']}
                   | {mapping.get(claim, claim) for claim in reached})
            document = _envelopes(document, _expanded(previous), envelopes, made_by or builder(), now, number, last_entry,
                                  'correction' if entries else 'rebuild', [e['id'] for e in entries])
    return export_parts.file_bytes(bundle_connectors.compact(document)), listed


def _envelopes(document: Record, prior: Record, envelopes: Callable[[Record], Record], made_by: Record,
               touched: set[str], number: int, last_entry: str, built_at: str, entry_ids: list[str]) -> Record:
    """A 1.4 or later edition, sent under 1.6, carrying the envelopes built from it. When the builder fails, the claims `touched` by this
    edition's corrections, directly or through a record their envelope reads, go without one and every other claim
    keeps its previous envelope. A builder other than the
    one that built the previous edition's envelopes is named in the provenance, with both fingerprints, so its
    differences are not read as part of the correction."""
    from . import bundle_connectors, export_parts
    held = sealed_envelopes.bare(document)
    body = export_parts.file_bytes(bundle_connectors.compact(held))
    found = envelopes({'number': number, 'last_entry': last_entry, 'sha256': _sha(body), 'body': body})
    document = sealed_envelopes.embed(document, found, made_by, built_at, kept=prior, touched=touched)
    before = ((sealed_envelopes.status(prior) or {}).get('builder') or {}).get('builder_sha256')
    status = document['method_metadata']['claim_envelopes']
    if status['built'] and before != made_by.get('builder_sha256'):
        edition = document['method_metadata']['contribution_edition']
        provenance = dict(edition.get('provenance') or {'reasons': ['value corrections recorded'], 'entry_ids': entry_ids,
                                                         'recorded_by': made_by})
        reasons = provenance['reasons']
        provenance['reasons'] = [*reasons, *(['envelope builder changed'] if 'envelope builder changed' not in reasons else [])]
        provenance['builder_sha256'] = {'previous': before, 'current': made_by.get('builder_sha256')}
        edition['provenance'] = provenance
    return document


UNAUDITED = ('This contribution edition carries value corrections a person decided after the independent audit. '
             'Neither the audit nor the verification receipt covers the corrected values, the revised text of the claims in '
             'not_audited.claim_ids or of the executive summary entries in not_audited.executive_summary_entries, or the '
             'claims in not_audited.claims_on_corrected_values, whose text is audited but whose study values were corrected. '
             'Treat them as unaudited.')
_NOTES = {'revised': 'Revised by a value correction after the independent audit; neither the audit nor the verification '
                     'receipt covers this text.',
          'unchanged': 'Its text is audited, but a value correction changed a study value it uses after the independent '
                       'audit; neither the audit nor the verification receipt covers the corrected value.'}


def record(workspace: Path, db: sqlite3.Connection, entries: list[Record], head: str,
           store: Path | None = None) -> Record | None:
    """Store the next edition when the decisions after the latest one change what is sent. Called inside the
    transaction that records them, so a refused edition refuses the decisions."""
    editions = stored(db, [1, -1])
    since = editions[-1]['last_entry'] if editions else None
    seen = [e['id'] for e in entries]
    fresh = entries[seen.index(since) + 1:] if since in seen else entries
    chosen = _corrections(fresh, entries)
    if not chosen:
        return None
    return _next(workspace, db, chosen, head, entries=entries, store=store)


def first(workspace: Path, db: sqlite3.Connection) -> list[Record]:
    """The first and latest stored editions, storing edition 1, the sealed export, when none is stored yet, with the
    envelope set built at sealing unless `keep_envelopes` refuses it, so edition 1 is then listed without one."""
    editions = stored(db, [1, -1])
    if not editions:
        sealed = sealed_bytes(workspace)
        db.execute(f'CREATE TABLE IF NOT EXISTS {TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, sha256 TEXT NOT NULL, '
                   'body BLOB NOT NULL)')
        db.execute(f'INSERT INTO {TABLE} VALUES (1, NULL, ?, ?)', (_sha(sealed), sealed))
        found = sealed_set(workspace, sealed)
        if found is not None:
            try:
                keep_envelopes(db, 1, None, found['builder'], found['body'])
            except EditionRefused:
                pass
        editions = stored(db, [1])
    return editions


def sealed_set(workspace: Path, sealed: bytes) -> Record | None:
    """The envelope set edition 1 carries, built at sealing, as stored with it: None when edition 1 is sent under an
    older protocol or carries no envelopes, because the builder failed or its envelopes could not be mapped."""
    status = sealed_envelopes.status(_expanded(sealed)) or {}
    if not status.get('built'):
        return None
    try:
        found = sealed_envelopes.sealed(workspace)
    except (KeyError, ValueError, OSError):
        return None
    made_by = found.pop('builder', None) if isinstance(found, dict) else None
    if isinstance(found, dict):
        found.pop('destination_contract_revision', None)
    if not isinstance(made_by, dict) or not isinstance(made_by.get('builder_sha256'), str):
        return None
    value = dict(found, edition={'number': 1, 'sha256': _sha(sealed)}, last_entry=None)
    return {'number': 1, 'last_entry': None, 'builder': made_by, 'body': envelope_bytes(value)}


def _next(workspace: Path, db: sqlite3.Connection, chosen: list[Record], head: str,
          provenance: Record | None = None, *, entries: list[Record] | None = None, store: Path | None = None,
          found: Record | None = None) -> Record:
    """Store the next edition. A correction edition of a protocol 1.4 or later run rebuilds its envelopes from the decisions in
    `entries` and stores them with it; an edition carried for a rebuild carries the envelopes `found`."""
    check_installed()
    editions = first(workspace, db)
    sealed, latest = editions[0]['body'], editions[-1]
    listed = _expanded(latest['body'])['method_metadata']['contribution_edition']['corrections'] \
        if latest['number'] > 1 else []
    number = latest['number'] + 1
    try:
        made_by = builder()
    except Exception as error:
        made_by = {'kind': 'software', 'name': 'canary', 'version': None, 'builder_sha256': None,
                   'error': sealed_envelopes.failure(error)}
    built: list[Record] = []

    def envelopes(row: Record) -> Record:
        from . import review_history
        value = found if found is not None else sealed_envelopes.build(
            workspace, entries, head, store=store, editions=[row],
            retained=review_history.transaction_methods(db, Path(workspace), store))
        built.append(value)
        return value
    every_claim = False
    if entries is not None:
        from . import review_history
        applied = {entry['id'] for entry in chosen}
        every_claim = any(i not in applied for i in review_history._envelope_subjects(entries, latest['last_entry']))
    body, _ = build(latest['body'], sealed, chosen, number, head, listed, workspace, provenance,
                    envelopes=envelopes if found is not None or entries is not None else None, made_by=made_by,
                    every_claim=every_claim)
    db.execute(f'INSERT INTO {TABLE} VALUES (?, ?, ?, ?)', (number, head, _sha(body), body))
    status = sealed_envelopes.status(_expanded(body)) or {}
    if built and found is None and status.get('built') and isinstance(made_by.get('builder_sha256'), str):
        value = dict(built[0], edition={'number': number, 'sha256': _sha(body)}, last_entry=head)
        keep_envelopes(db, number, head, made_by, envelope_bytes(value))
    return {'number': number, 'last_entry': head, 'sha256': _sha(body), 'body': body, 'envelopes': status or None}


class EnvelopesNotMapped(ValueError):
    """Rebuilt envelopes that cannot be mapped onto the contribution, so no edition can carry them."""


def sent_envelopes(body: bytes, found: Record, made_by: Record) -> Record | None:
    """For an edition sent under protocol 1.4 or later, what it says about its envelopes and whether it already carries the
    envelopes `found`; None for an edition sent under an older protocol. Envelopes that cannot be mapped onto the
    contribution are refused."""
    document = _expanded(body)
    status = sealed_envelopes.status(document)
    if status is None:
        return None
    carried = sealed_envelopes.embed(document, found, made_by, 'rebuild')
    built = carried['method_metadata']['claim_envelopes']
    if not built['built']:
        raise EnvelopesNotMapped(built['reason'])
    same = status.get('built') is True and _sent_part(carried) == _sent_part(document)
    return {'status': status, 'carried': same}


def _sent_part(document: Record) -> list:
    """What a 1.4 or later edition sends about its envelopes, leaving out when, by which code and under which
    protocol they were built."""
    status = {key: value for key, value in document['method_metadata']['claim_envelopes'].items()
              if key not in ('built_at', 'builder', 'protocol')}
    return [document['claims'], document.get('studies'), document['result'].get('limitations'), status]


def carry(workspace: Path, db: sqlite3.Connection, head: str, provenance: Record, found: Record | None = None) -> Record:
    """A new edition that sends what the latest one sends, made for the reason `provenance` names; a protocol 1.4 or later
    edition carries the envelopes `found` in its bytes."""
    return _next(workspace, db, [], head, provenance, found=found)


def _downloads(rows: list[Record]) -> Iterator[Record]:
    """Repack legacy editions in order so each download names the previous download."""
    from . import bundle_connectors, export_parts
    previous = None
    for row in rows:
        if b'"canary_record"' in row['body'] and b'"bundle"' in row['body']:
            original = _expanded(row['body'])
            portable = contribution_privacy.portable(original)
            if portable is not original:
                metadata = portable['method_metadata']
                if previous is not None:
                    metadata['contribution_edition'] = dict(metadata['contribution_edition'], previous_sha256=previous)
                body = export_parts.file_bytes(bundle_connectors.compact(portable))
                row = dict(row, body=body, sealed_sha256=row['sha256'], sha256=_sha(body))
        previous = row['sha256']
        yield row


def listing(workspace: Path, *, store: Path | None = None) -> list[Record]:
    """Every contribution edition of a sealed run, oldest first, without their bytes. Edition 1 is the sealed export."""
    from . import review_history
    rows = review_history.contribution_rows(workspace, store=store)
    if not rows:
        sealed = sealed_bytes(Path(workspace))
        rows = [{'number': 1, 'last_entry': None, 'sha256': _sha(sealed), 'body': sealed}]
    items = []
    for row in _downloads(rows):
        item = summary(row)
        corrections = item.pop('corrections')
        contribution_privacy.check(item)
        visible = []
        for correction in corrections:
            try:
                contribution_privacy.check(correction)
            except ValueError:
                continue
            visible.append(correction)
        item['corrections'] = visible
        if len(visible) < len(corrections):
            item['corrections_withheld'] = len(corrections) - len(visible)
        items.append(item)
    return items


FORM_FIELDS = ('studies', 'study_results', 'claims', 'executive_summary')
_FORMS: dict[str, tuple[str, Record, dict[str, Record]]] = {}
_FORMS_LOCK = threading.Lock()


def correction_form(workspace: Path, subject: str, *, store: Path | None = None) -> Record:
    """What correcting the field `subject` names needs, read from the latest contribution edition as the next
    correction will be applied to it, with that edition's number."""
    from . import review_history
    rows = review_history.contribution_rows(workspace, store=store)
    latest = rows[-1] if rows else {'number': 1, 'body': sealed_bytes(Path(workspace))}
    place, digest = str(Path(workspace).resolve()), _sha(latest['body'])
    with _FORMS_LOCK:
        held = _FORMS.get(place)
    if held is None or held[0] != digest:
        _, research = _research(_expanded(latest['body']))
        passages = {pid: {'reference_id': found.get('reference_id'), 'text': str(found.get('text') or '')[:400]}
                    for pid, found in value_corrections.held_passages(research, workspace).items()}
        held = (digest, {name: research[name] for name in FORM_FIELDS if name in research}, passages)
        with _FORMS_LOCK:
            _FORMS[place] = held
            while len(_FORMS) > 4:
                _FORMS.pop(next(iter(_FORMS)))
    return dict(value_corrections.field_form(held[1], subject, held[2]), edition=latest['number'])


def body(workspace: Path, number: int, *, store: Path | None = None) -> bytes:
    """The exact bytes of one contribution edition."""
    from . import bundle_connectors, review_history
    rows = review_history.contribution_rows(workspace, store=store, numbers=[number])
    if not rows and number == 1:
        sealed = sealed_bytes(Path(workspace))
        rows = [{'number': 1, 'body': sealed, 'sha256': _sha(sealed)}]
    if not rows:
        raise KeyError(number)
    found = rows[0]['body']
    if b'"canary_record"' in found and b'"bundle"' in found:
        if number > 1:
            rows = review_history.contribution_rows(workspace, store=store, numbers=list(range(1, number + 1)))
        found = next(row['body'] for row in _downloads(rows) if row['number'] == number)
    if len(found) > bundle_connectors.CONTRIBUTION_LIMIT_BYTES:
        raise bundle_connectors.ContributionTooLarge(len(found))
    contribution_privacy.check(_expanded(found))
    return found


def summary(edition: Record) -> Record:
    """An edition without its bytes. Under protocol 1.4 or later it also gives the edition record Resolvent checks, with the
    canonical-JSON digest of the edition it replaces, and what it sends of the claim envelopes."""
    from . import bundle_connectors
    found = {k: edition[k] for k in ('number', 'last_entry', 'sha256')}
    if 'sealed_sha256' in edition:
        found['sealed_sha256'] = edition['sealed_sha256']
    found.update(bytes=len(edition['body']), within_limit=len(edition['body']) <= bundle_connectors.CONTRIBUTION_LIMIT_BYTES)
    found.update(previous_sha256=None, corrections=[], envelopes_sha256=edition.get('envelopes_sha256'))
    if edition.get('envelopes_refused'):
        found['envelopes_refused'] = edition['envelopes_refused']
    document = _expanded(edition['body'])
    if edition['number'] > 1:
        metadata = document['method_metadata']['contribution_edition']
        found.update(previous_sha256=metadata['previous_sha256'], corrections=metadata['corrections'])
        if 'provenance' in metadata:
            found['provenance'] = metadata['provenance']
    found['protocol'] = document.get('schema_version')
    if sealed_envelopes.protocol(document):
        found['edition'] = document.get('edition')
        found['envelopes'] = sealed_envelopes.status(document)
    return found


def _exported(node):
    """A value in the shape the dashboard and export show, from the shape the research session records."""
    if isinstance(node, list):
        return [_exported(item) for item in node]
    if not isinstance(node, dict):
        return node
    found = {('paragraph_ids' if key == 'passage_ids' else key): _exported(value) for key, value in node.items()
             if key != 'verbatims'}
    if 'text' in found and 'paragraph_ids' in found and 'name' not in found:
        found['value'] = found.pop('text')
    return found


def _shown(record: str, field: str) -> str:
    """The path of a corrected field in the findings the dashboard reads, which name some result fields differently."""
    from .coverage_export import RESULT_FIELD_NAMES
    kind, _, name = field.partition('/')
    return f'fields/{RESULT_FIELD_NAMES.get(name, name)}' if record == 'result' and kind == 'fields' else field


def annotate(answer: Record, workspace: Path, *, store: Path | None = None, rows: list[Record] | None = None) -> Record:
    """The run's findings as the latest contribution edition sends them: each corrected value in place and marked with
    the value it replaced, each revised or withdrawn claim marked, and each synthesis using a corrected result flagged."""
    from . import review_history
    if not isinstance(answer, dict):
        return answer
    if rows is None:
        rows = review_history.contribution_rows(workspace, store=store, numbers=[-1])
    if not rows or rows[-1]['number'] < 2:
        return answer
    latest = summary(rows[-1])
    answer = deepcopy(answer)
    first: dict[tuple, Any] = {}
    corrected_results = set()
    for change in latest['corrections']:
        record, identifier, field = key = (change['record'], change['id'], change['field'])
        for replaced in [k for k in first if k[:2] == key[:2] and k[2].startswith(field + '/')]:
            del first[replaced]
        first.setdefault(key, change['old'])
        rows_of = answer.get('study_results' if record == 'result' else 'studies') or []
        row = next((r for r in rows_of if isinstance(r, dict) and r.get('id') == identifier), None)
        if row is None:
            continue
        if record == 'result':
            corrected_results.add(identifier)
        mark = {'entry_id': change['entry_id'], 'old': _exported(first[key]), 'reason': change['reason'],
                'decided_by': change['decided_by']}
        try:
            parent, place = value_corrections._locate(
                row, _shown(record, field).split('/'),
                adding=record == 'result' and bool(re.fullmatch(value_corrections.ADDABLE, field)))
        except ValueError:
            continue
        new = _exported(change['new'])
        if isinstance(new, dict):
            parent[place] = dict(new, corrected=mark)
        else:
            parent[place] = new
            if isinstance(parent, dict):
                parent.setdefault('corrected_fields', {})[place] = mark
    outcomes = {}
    for change in latest['corrections']:
        for c in change['claims']:
            if c['outcome'] != 'unchanged' or c['claim_id'] not in outcomes:
                outcomes[c['claim_id']] = (c, change)
    for claim in answer.get('claims') or []:
        found = outcomes.get(claim.get('id'))
        if found and found[0]['outcome'] != 'unchanged':
            answer_claim, change = found
            claim['corrected'] = {'entry_id': change['entry_id'], 'outcome': answer_claim['outcome'], 'old_text': claim.get('text')}
            if answer_claim['outcome'] == 'revised':
                claim['text'] = answer_claim['text']
    restated = {}
    for change in latest['corrections']:
        for entry in change.get('summary', []):
            if entry['outcome'] == 'revised':
                restated.setdefault(entry['index'], {'entry_id': change['entry_id'], 'text': entry['text']})
                restated[entry['index']].update(entry_id=change['entry_id'], text=entry['text'])
    rows = answer.get('executive_summary') if isinstance(answer.get('executive_summary'), list) else []
    for index, found in restated.items():
        if index <= len(rows) and isinstance(rows[index - 1], dict):
            row = rows[index - 1]
            row['corrected'] = {'entry_id': found['entry_id'], 'old_text': row.get('text')}
            row['text'] = found['text']
    issues = answer.setdefault('binding_issues', [])
    for synthesis in answer.get('syntheses') or []:
        for result in synthesis.get('study_result_ids') or []:
            if result in corrected_results:
                issues.append({'kind': 'synthesis_uses_corrected_value', 'section': 'syntheses',
                               'synthesis_id': synthesis.get('id'), 'study_result_id': result,
                               'edition': latest['number']})
    answer['contribution_edition'] = {k: latest[k] for k in ('number', 'sha256', 'previous_sha256', 'last_entry')}
    answer['contribution_edition'].update({k: latest[k] for k in ('protocol', 'edition') if k in latest})
    return answer
