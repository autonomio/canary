"""Review editions kept alongside the sealed research bundle."""
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any
from zipfile import ZipFile

from . import compact_bundle, research_bundle, review_decisions
from .research_spec import digest

NAME = 'review-decisions.sqlite3'
DATABASE_FILES = frozenset(NAME + suffix for suffix in ('', '-journal', '-shm', '-wal'))
INITIAL = 'initial'
VERSION = 1
Record = dict[str, Any]


class ReviewConflict(ValueError):
    """The submission conflicts with a decision already recorded."""


class UnknownEdition(KeyError):
    """The requested edition does not occur in the saved history."""


class ReviewStorageError(ValueError):
    """The saved bundle or decision history could not be read or verified."""


@contextmanager
def locked(workspace: Path, *, shared: bool = False) -> Iterator[None]:
    """Hold the bundle lock while reading, recording or sealing decisions."""
    fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def reading(workspace: Path) -> Iterator[None]:
    """Share ordinary reads and take an exclusive lock only to recover an interrupted change."""
    with locked(workspace, shared=True):
        pending = compact_bundle.exists(workspace) and (workspace / '.run-reservation').is_file()
        if not pending and not (workspace / (NAME + '-journal')).exists():
            yield
            return
    with locked(workspace):
        yield


def _base(workspace: Path) -> tuple[str, str | None]:
    try:
        if compact_bundle.exists(workspace):
            contribution = compact_bundle.read(workspace)
            bundle_id = contribution['method_metadata']['bundle_id']
            checksum = (workspace / compact_bundle.CHECKSUM).read_text().strip()
        else:
            bundle_id = research_bundle.read(workspace)['id']
            checksum = None
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        raise ReviewStorageError('Cannot verify the base research bundle') from error
    if not isinstance(bundle_id, str):
        raise ReviewStorageError('Invalid base bundle ID')
    if not bundle_id:
        raise ValueError('Review decisions require a versioned research bundle')
    return bundle_id, checksum


@contextmanager
def _connect(path: Path, *, mode: str = 'rw') -> Iterator[sqlite3.Connection]:
    if path.is_symlink():
        raise ReviewStorageError('Invalid review file')
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=' + mode, uri=True)) as db:
            yield db
    except sqlite3.DatabaseError as error:
        raise ReviewStorageError('Cannot read or update the review file') from error


def _header(db: sqlite3.Connection, bundle_id: str, checksum: str | None) -> str:
    row = db.execute('SELECT version, bundle_id, base_sha256, last_entry FROM history').fetchone()
    if not row or row[:2] != (VERSION, bundle_id):
        raise ReviewStorageError('Review history does not match its base bundle')
    recorded = row[2]
    if recorded is not None and (not isinstance(recorded, str) or not re.fullmatch('[0-9a-f]{64}', recorded)):
        raise ReviewStorageError('Invalid checksum in the review history')
    if checksum is not None and recorded != checksum:
        raise ReviewStorageError('Review history does not match its base bundle')
    tail = db.execute('SELECT id FROM entries ORDER BY rowid DESC LIMIT 1').fetchone()
    if row[3] != (tail[0] if tail else INITIAL):
        raise ReviewStorageError('Review history has an inconsistent last entry')
    return row[3]


def subject_id(entry: Record, inherited: str) -> str:
    """Resolve the subject recorded on a decision or inherited from its predecessor."""
    return entry.get('subject_id') or entry['decision'].get('subject_id') or inherited


def _index_subject(subjects: dict[str, tuple[str, str]], identifier: str, entry: Record) -> None:
    try:
        parent = entry.get('replaces')
        original = identifier if parent is None else subjects[parent][0]
        decision = entry['decision']
        if not isinstance(decision.get('subject'), str) or not isinstance(decision.get('status'), str):
            raise TypeError('A decision without a subject or status')
        subjects[identifier] = subject_id(entry, original), decision['subject']
    except (KeyError, TypeError, AttributeError) as error:
        raise ReviewStorageError('Invalid subject or correction link in the saved history') from error


def _verify_entries(db: sqlite3.Connection, bundle_id: str, *, through: str | None = None,
                    entries: list[Record] | None = None, subjects: dict[str, tuple[str, str]] | None = None) -> None:
    if through == INITIAL:
        return
    previous = INITIAL
    for identifier, body in db.execute('SELECT id, body FROM entries ORDER BY rowid'):
        try:
            entry = json.loads(body)
        except (TypeError, ValueError) as error:
            raise ReviewStorageError('Unreadable decision in the saved history') from error
        if not isinstance(entry, dict) or entry.get('previous') != previous or digest([bundle_id, entry]) != identifier:
            raise ReviewStorageError('Review decision changed since it was recorded')
        if subjects is not None:
            _index_subject(subjects, identifier, entry)
        if entries is not None:
            entries.append(dict(id=identifier, **entry))
        previous = identifier
        if through == identifier:
            return
    if through is not None:
        raise UnknownEdition('Unknown review edition')


def _edition(db: sqlite3.Connection, bundle_id: str, checksum: str | None, last_entry: str | None) -> Record:
    head = _header(db, bundle_id, checksum)
    if last_entry is None:
        last_entry = head
    entries: list[Record] = []
    _verify_entries(db, bundle_id, through=last_entry, entries=entries)
    return dict(version=VERSION, bundle_id=bundle_id, base_sha256=checksum, last_entry=last_entry, entries=entries)


def _read_mode(path: Path) -> str:
    return 'rw' if path.with_name(path.name + '-journal').exists() else 'ro'


def _source_files(root: Path) -> dict[Path, tuple[int, int, int, int]]:
    files = {}
    for name in (NAME, NAME + '-journal', NAME + '-wal'):
        path = root / name
        if path.is_symlink():
            raise ReviewStorageError('Invalid review file')
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        files[path] = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns)
    return files


def _merge_history(stored: sqlite3.Connection, incoming: sqlite3.Connection, bundle_id: str,
                  incoming_head: str) -> None:
    stored.execute('BEGIN IMMEDIATE')
    head = _header(stored, bundle_id, None)
    _verify_entries(stored, bundle_id)
    saved_anchor = stored.execute('SELECT base_sha256 FROM history').fetchone()[0]
    incoming_anchor = incoming.execute('SELECT base_sha256 FROM history').fetchone()[0]
    if saved_anchor and incoming_anchor and saved_anchor != incoming_anchor:
        raise ReviewConflict('The imported decisions refer to a different compact copy')
    if head != incoming_head and incoming_head != INITIAL and not stored.execute(
            'SELECT 1 FROM entries WHERE id = ?', (incoming_head,)).fetchone():
        if head == INITIAL:
            suffix = incoming.execute('SELECT id, body FROM entries ORDER BY rowid')
        else:
            common = incoming.execute('SELECT rowid FROM entries WHERE id = ?', (head,)).fetchone()
            if common is None:
                raise ReviewConflict('The imported and saved review histories contain conflicting decisions')
            suffix = incoming.execute('SELECT id, body FROM entries WHERE rowid > ? ORDER BY rowid', (common[0],))
        stored.executemany('INSERT INTO entries (id, body) VALUES (?, ?)', suffix)
        stored.execute('UPDATE history SET last_entry = ?', (incoming_head,))
    appendix = _methods(incoming, bundle_id)
    if appendix is not None:
        _store_methods(stored, bundle_id, appendix)
    _merge_editions(stored, incoming)
    if saved_anchor is None and incoming_anchor is not None:
        stored.execute('UPDATE history SET base_sha256 = ?', (incoming_anchor,))


def _merge_editions(stored: sqlite3.Connection, incoming: sqlite3.Connection) -> None:
    """Take the imported contribution editions the service's copy lacks, so each edition arrives with its decisions."""
    from . import contribution_editions
    try:
        ours, theirs = contribution_editions.stored(stored), contribution_editions.stored(incoming)
    except contribution_editions.EditionRefused as error:
        raise ReviewStorageError(str(error)) from error
    if any(mine['sha256'] != other['sha256'] for mine, other in zip(ours, theirs)):
        raise ReviewConflict('The imported and saved contribution editions differ')
    problems = contribution_editions.unlinked(theirs)
    if problems:
        raise ReviewStorageError('; '.join(problems))
    if len(theirs) > len(ours):
        stored.execute(f'CREATE TABLE IF NOT EXISTS {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, '
                       'last_entry TEXT, sha256 TEXT NOT NULL, body BLOB NOT NULL)')
        stored.executemany(f'INSERT INTO {contribution_editions.TABLE} VALUES (?, ?, ?, ?)',
                           [(e['number'], e['last_entry'], e['sha256'], e['body']) for e in theirs[len(ours):]])
    _merge_envelopes(stored, incoming, [e['number'] for e in theirs])


def _merge_envelopes(stored: sqlite3.Connection, incoming: sqlite3.Connection, numbers: list[int]) -> None:
    """Take the imported envelope sets the service's copy lacks; a set stored on both sides must be the same."""
    from . import contribution_editions
    taken = []
    try:
        for number in numbers:
            theirs = contribution_editions.envelope_set(incoming, number)
            if theirs is None:
                continue
            ours = contribution_editions.envelope_set(stored, number)
            if ours is not None and ours['sha256'] != theirs['sha256']:
                raise ReviewConflict('The imported and saved envelope sets differ')
            if ours is None:
                contribution_editions.check_relations(incoming, number, theirs['body'])
                taken.append(theirs)
    except contribution_editions.EditionRefused as error:
        raise ReviewStorageError(str(error)) from error
    for found in taken:
        contribution_editions.keep_envelopes(stored, found['number'], found['last_entry'], found['builder'], found['body'],
                                             relations_checked=True)
    contribution_editions.take_checks(stored, incoming, [found['number'] for found in taken])


def _import_history(root: Path, target: Path, bundle_id: str, checksum: str | None) -> None:
    with tempfile.TemporaryDirectory(dir=target) as temporary:
        snapshot = Path(temporary)
        source_files = _source_files(root)
        for source in source_files:
            shutil.copyfile(source, snapshot / source.name)
        if source_files != _source_files(root):
            raise ReviewStorageError('The imported review changed while it was being copied')
        path = snapshot / NAME
        with _connect(path) as db:
            db.execute('PRAGMA journal_mode=DELETE').fetchone()
        _recover_binding(root, snapshot, bundle_id, checksum)
        with _connect(path, mode='ro') as incoming:
            head = _header(incoming, bundle_id, checksum)
            _verify_entries(incoming, bundle_id, subjects={})
            if (target / NAME).exists():
                with _connect(target / NAME) as stored, stored:
                    _merge_history(stored, incoming, bundle_id, head)
                return
            _methods(incoming, bundle_id)
            from . import contribution_editions
            try:
                contribution_editions.check_sets(incoming)
                problems = contribution_editions.unlinked(contribution_editions.stored(incoming))
            except contribution_editions.EditionRefused as error:
                raise ReviewStorageError(str(error)) from error
            if problems:
                raise ReviewStorageError('; '.join(problems))
        path.replace(target / NAME)


@contextmanager
def _directory(root: Path, bundle_id: str, checksum: str | None, store: Path | None, *,
               write: bool = False, merge: bool = False) -> Iterator[Path]:
    """Open the service's copy, taking the bundle's decisions only on first use or an explicit import."""
    if store is None:
        yield root
        return
    if store.resolve().is_relative_to(root.resolve()):
        raise ReviewStorageError('The decision store must be outside the imported bundle')
    target = store / digest(bundle_id)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ReviewStorageError('Could not open the imported decision history') from error
    source = (root / NAME).is_file() or (root / NAME).is_symlink()
    if not write and not merge:
        with locked(target, shared=True):
            path = target / NAME
            ready = path.exists() or not source
            if ready and not path.with_name(NAME + '-journal').exists():
                if checksum is not None and path.exists():
                    with _connect(path, mode='ro') as db:
                        ready = db.execute('SELECT 1 FROM history WHERE base_sha256 IS NULL').fetchone() is None
                if ready:
                    yield target
                    return
    with locked(target):
        if source and (merge or not (target / NAME).exists()):
            try:
                _import_history(root, target, bundle_id, checksum)
            except OSError as error:
                raise ReviewStorageError('Could not copy the imported decision history') from error
        yield target


def import_history(workspace: str | Path, store: Path) -> None:
    """Merge the bundle's own decisions into the service's copy when the bundle is imported."""
    root = Path(workspace).resolve()
    with reading(root):
        source = (root / NAME).is_file() or (root / NAME).is_symlink()
        try:
            bundle_id, checksum = _base(root)
        except ValueError:
            if source:
                raise
            return
        if not source and not (store / digest(bundle_id) / NAME).is_file():
            return
        with _directory(root, bundle_id, checksum, store, merge=True) as directory:
            _recover_binding(root, directory, bundle_id, checksum)
            path = directory / NAME
            if checksum is not None and path.is_file():
                with _connect(path, mode=_read_mode(path)) as db:
                    saved = db.execute('SELECT base_sha256 FROM history').fetchone()
                if saved and saved[0] not in (None, checksum):
                    raise ReviewConflict('The saved decisions refer to a different compact copy')


def _recover_binding(root: Path, directory: Path, bundle_id: str, checksum: str | None) -> None:
    if checksum is None or not (directory / NAME).is_file():
        return
    if directory != root or (root / '.run-reservation').is_file():
        path = directory / NAME
        with _connect(path, mode=_read_mode(path)) as db:
            unbound = db.execute('SELECT 1 FROM history WHERE base_sha256 IS NULL').fetchone()
        if unbound:
            try:
                manifest = compact_bundle.manifest(root)
                if manifest['id'] != bundle_id:
                    raise ValueError('Bundle ID differs from the stored contribution')
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
                raise ReviewStorageError('Cannot verify the stored contribution before linking decisions') from error
            bind(directory, bundle_id, checksum)


def edition(workspace: str | Path, last_entry: str | None = None, *, store: Path | None = None) -> Record:
    """Read decisions through the requested entry, or through the most recent one."""
    root = Path(workspace).resolve()
    with reading(root):
        bundle_id, checksum = _base(root)
        with _directory(root, bundle_id, checksum, store) as directory:
            path = directory / NAME
            if not path.exists():
                if last_entry not in (None, INITIAL):
                    raise UnknownEdition('Unknown review edition')
                return dict(version=VERSION, bundle_id=bundle_id, base_sha256=checksum, last_entry=INITIAL, entries=[])
            _recover_binding(root, directory, bundle_id, checksum)
            with _connect(path, mode=_read_mode(path)) as db:
                return _edition(db, bundle_id, checksum, last_entry)


def snapshot(workspace: str | Path, *, store: Path | None = None,
             before: Callable[[], Any] | None = None) -> tuple[Record | None, list[Record], Any]:
    """The decisions through the most recent entry and the latest contribution edition, read under one lock and in one
    transaction, with whatever `before` reads from the bundle under the same lock, so no decision recorded between the
    reads can mix two states. When `before` returns None nothing more is read."""
    from . import contribution_editions
    root = Path(workspace).resolve()
    with reading(root):
        seen = before() if before else None
        if before and seen is None:
            return None, [], None
        bundle_id, checksum = _base(root)
        with _directory(root, bundle_id, checksum, store) as directory:
            path = directory / NAME
            if not path.exists():
                return {'version': VERSION, 'bundle_id': bundle_id, 'base_sha256': checksum, 'last_entry': INITIAL,
                        'entries': []}, [], seen
            _recover_binding(root, directory, bundle_id, checksum)
            with _connect(path, mode=_read_mode(path)) as db:
                db.execute('BEGIN')
                try:
                    return _edition(db, bundle_id, checksum, None), contribution_editions.stored(db, [-1]), seen
                finally:
                    db.rollback()


ENVELOPE_INPUTS = ('envelope:', 'bias:', 'missing:', 'certainty:', 'value:')
SHOWN_PROPOSALS = ('bias:', 'missing:', 'certainty:')


def _envelope_subjects(entries: list[Record], since: str | None) -> list[str]:
    """The decisions after `since` that can change claim envelopes: those recording an envelope part, a risk-of-bias,
    missing-results or certainty assessment, or a value correction, named by subject ID as each decision kind reads it.
    An assessment's proposal changes the envelope's note on it, so it counts; an envelope or correction proposal, and
    the rejection of one, change nothing."""
    subjects: dict[str, str] = {}
    for entry in entries:
        subjects[entry['id']] = str(entry.get('subject_id') or entry['decision'].get('subject_id')
                                    or subjects.get(entry.get('replaces')) or entry['decision'].get('subject') or '')
    status = {e['id']: e['decision'].get('status') for e in entries}
    seen = [e['id'] for e in entries]
    later = entries[seen.index(since) + 1:] if since in seen else entries
    return [e['id'] for e in later if subjects[e['id']].startswith(ENVELOPE_INPUTS)
            and (subjects[e['id']].startswith(SHOWN_PROPOSALS) or (status[e['id']] != 'proposed'
                 and not (status[e['id']] == 'rejected' and status.get(e.get('replaces')) == 'proposed')))]


def _built(db: sqlite3.Connection, found: Record) -> tuple[str, str | None]:
    """The builder SHA-256 that last built edition `found`'s envelopes, and the decision through which it built them:
    the last rebuild that matched the stored set, else the one that stored it."""
    from . import contribution_editions
    check = contribution_editions.last_check(db, found['number'])
    if check is not None:
        return check['builder_sha256'], check['last_entry']
    return found['builder']['builder_sha256'], found['last_entry']


def _stored_envelopes(db: sqlite3.Connection, entries: list[Record], latest: int) -> Record | None:
    """The newest envelope set stored with an edition up to `latest`, with how it stands: whether an older builder
    made it, the decisions that can change an envelope recorded since it was built, and the latest edition, which may
    have none yet. None when no edition has a set."""
    from . import contribution_editions
    for number in range(latest, 0, -1):
        found = contribution_editions.envelope_set(db, number)
        if found is not None:
            break
    else:
        return None
    built_by, since = _built(db, found)
    current = contribution_editions.builder()['builder_sha256']
    return dict(found, built={'builder_sha256': built_by, 'current_builder_sha256': current,
                              'set_builder_sha256': found['builder']['builder_sha256'],
                              'older_builder': built_by != current, 'decisions_since': _envelope_subjects(entries, since),
                              'checked_through': since, 'latest_edition': latest})


def _sealed_envelopes(root: Path, entries: list[Record]) -> Record | None:
    """The envelope set edition 1 carries when no edition is stored yet, built when the run was sealed, served as a
    stored set is; None for a run sealed before protocol 1.4 or one whose envelopes were not built at sealing."""
    from . import contribution_editions
    sealed = contribution_editions.sealed_bytes(root)
    found = contribution_editions.sealed_set(root, sealed)
    if found is None:
        return None
    built_by = found['builder']['builder_sha256']
    current = contribution_editions.builder()['builder_sha256']
    found = dict(found, sha256=contribution_editions._sha(found['body']),
                 built={'builder_sha256': built_by, 'current_builder_sha256': current, 'set_builder_sha256': built_by,
                        'older_builder': built_by != current,
                        'decisions_since': _envelope_subjects(entries, None), 'checked_through': None,
                        'latest_edition': 1})
    return served_envelopes(found, sealed, entries=entries)


def served_envelopes(found: Record, contribution: bytes, latest: Record | None = None, *,
                     entries: list[Record] | None = None) -> Record:
    """A stored envelope set as served, naming its own SHA-256 beside its edition's, and how it stands, with what the
    latest edition, `latest` or else the set's own, sends. Each claim's decision is read from the review history in
    `entries`, so a reason recorded since the set was stored shows its current wording."""
    from .contribution_envelopes import preview
    value = json.loads(found['body'])
    value['edition'] = dict(value['edition'], envelopes_sha256=found['sha256'])
    value['built'] = dict(found['built'], export=preview(contribution, value))
    value['sent'] = sent(latest or {'number': value['edition']['number'], 'body': contribution})
    if entries is not None:
        _current_decisions(value, entries)
    return value


def _current_decisions(value: Record, entries: list[Record]) -> None:
    """Serve each claim's standing person decision from the review history, with its reason and when it was recorded,
    in place of the one the stored set names; a stored decision that names other entries is kept as stored_decision."""
    from .claim_envelopes import decided_envelopes
    now = decided_envelopes(entries)
    recorded = {entry['id']: entry for entry in entries}
    for row in value.get('claims') or []:
        if not isinstance(row, dict) or 'claim_occurrence' in row:
            continue
        stored, person = row.pop('decision', None), now.get(row.get('claim_id'))
        if person is not None:
            entry = recorded.get(person['entry_id']) or {}
            row['decision'] = {'entry_id': person['entry_id'], 'entry_ids': person['entry_ids'],
                               'decided_by': person['decided_by'], 'reason': (entry.get('decision') or {}).get('reason'),
                               'recorded_at': entry.get('recorded_at')}
        if stored is not None and (person is None or stored.get('entry_ids') != person['entry_ids']):
            row['stored_decision'] = stored
    value['decision_text'] = {'source': 'review history', 'stored_as_of_edition': value['edition']['number'],
                              'note': 'Decisions are read from the review history; the stored envelope set holds the '
                                      'decisions as of its edition.'}


def sent(edition: Record) -> Record | None:
    """What a contribution edition sends about its claim envelopes, named by its number; None for an edition sent under
    a protocol older than 1.4."""
    from . import contribution_editions, sealed_envelopes
    status = sealed_envelopes.status(contribution_editions._expanded(edition['body']))
    return None if status is None else dict(status, edition=edition['number'])


def envelope_snapshot(workspace: str | Path, *, store: Path | None = None,
                      before: Callable[[], Any] | None = None) -> tuple[Record | None, list[Record], Any, Record | None]:
    """As `snapshot`, with the latest edition's stored envelope set and how it stands, or None when it has none. It
    only reads: a read never builds envelopes or makes an edition."""
    from . import contribution_editions
    root = Path(workspace).resolve()
    with reading(root):
        seen = before() if before else None
        if before and seen is None:
            return None, [], None, None
        bundle_id, checksum = _base(root)
        with _directory(root, bundle_id, checksum, store) as directory:
            path = directory / NAME
            if not path.exists():
                return {'version': VERSION, 'bundle_id': bundle_id, 'base_sha256': checksum, 'last_entry': INITIAL,
                        'entries': []}, [], seen, _sealed_envelopes(root, [])
            _recover_binding(root, directory, bundle_id, checksum)
            with _connect(path, mode=_read_mode(path)) as db:
                db.execute('BEGIN')
                try:
                    edition = _edition(db, bundle_id, checksum, None)
                    editions = contribution_editions.stored(db, [-1])
                    current = _stored_envelopes(db, edition['entries'], editions[-1]['number'] if editions else 1)
                    if current is None and not editions:
                        return edition, editions, seen, _sealed_envelopes(root, edition['entries'])
                    if current:
                        source = editions[-1]
                        if source['number'] != current['number']:
                            source = contribution_editions.stored(db, [current['number']])[0]
                        current = served_envelopes(current, source['body'], editions[-1], entries=edition['entries'])
                    return edition, editions, seen, current
                finally:
                    db.rollback()


def keep_envelopes(workspace: str | Path, found: Record, *, expected_last_entry: str, expected_edition: int,
                   store: Path | None = None) -> Record:
    """Rebuild a run's envelopes: store those built from the latest edition through `expected_last_entry`, once. An
    edition without an envelope set takes them, unless a decision that can change an envelope was recorded after it.
    An edition changes only when what it sends changes: envelopes that differ from the stored set go to a new edition
    sending the same contribution, naming why and the builder as the software that made it, while envelopes equal to
    the stored set are only noted as checked with the current fingerprint, whatever code built them. Under protocol
    1.4 the edition's bytes are what is sent, so envelopes that leave them unchanged, such as after a decision whose
    reason alone changed or a builder change that alters nothing sent, are also only noted as checked through
    `expected_last_entry`. Returns the stored set as served, with what the rebuild did."""
    from . import contribution_editions
    root = Path(workspace).resolve()
    contribution_editions.check_installed()
    made_by = contribution_editions.builder()
    fresh = {'builder_sha256': made_by['builder_sha256'], 'current_builder_sha256': made_by['builder_sha256'],
             'older_builder': False, 'decisions_since': [], 'checked_through': expected_last_entry}
    with _writing(workspace, store) as (db, bundle_id, checksum):
        head = _header(db, bundle_id, checksum)
        if head != expected_last_entry:
            raise ReviewConflict('A decision was recorded while the envelopes were built')
        latest = contribution_editions.first(root, db)[-1]
        if latest['number'] != expected_edition:
            raise ReviewConflict('A contribution edition was made while the envelopes were built')
        entries: list[Record] = []
        _verify_entries(db, bundle_id, entries=entries)
        held = contribution_editions.envelope_set(db, latest['number'])
        check = contribution_editions.last_check(db, latest['number'])
        reasons = []
        sent = contribution_editions.sent_envelopes(latest['body'], found, made_by)
        if held is None and sent is not None:
            changed = _envelope_subjects(entries, latest['last_entry'])
            if sent['carried']:
                reasons = []
            else:
                if not sent['status'].get('built'):
                    reasons.append('envelopes not sent with this edition')
                if (sent['status'].get('builder') or {}).get('builder_sha256') != made_by['builder_sha256']:
                    reasons.append('envelope builder changed')
                if changed:
                    reasons.append('envelope decisions recorded')
                if not reasons:
                    reasons.append('envelopes changed')
        elif held is None:
            changed = _envelope_subjects(entries, latest['last_entry'])
            if changed:
                reasons.append('envelope decisions recorded')
        else:
            since = check['last_entry'] if check else held['last_entry']
            changed = _envelope_subjects(entries, since)
            built_by = check['builder_sha256'] if check else held['builder']['builder_sha256']
            stored_value = json.loads(held['body'])
            same = all(stored_value.get(k) == found.get(k) for k in set(stored_value) | set(found)
                       if k not in ('edition', 'last_entry'))
            if same or (sent is not None and sent['carried']):
                contribution_editions.checked(db, latest['number'], head, made_by)
                return dict(served_envelopes(dict(held, built=dict(fresh, latest_edition=latest['number'],
                                                                   set_builder_sha256=held['builder']['builder_sha256'])),
                                             latest['body'],
                                             entries=entries),
                            rebuild={'outcome': 'unchanged', 'reasons': []})
            if built_by != made_by['builder_sha256']:
                reasons.append('envelope builder changed')
            if changed:
                reasons.append('envelope decisions recorded')
            if not reasons:
                reasons.append('envelopes changed')
        target = latest
        if reasons:
            target = contribution_editions.carry(root, db, head, {'reasons': reasons, 'entry_ids': changed,
                                                                  'recorded_by': made_by}, found)
        value = dict(found, edition={'number': target['number'], 'sha256': target['sha256']}, last_entry=head)
        body = contribution_editions.envelope_bytes(value)
        sha = contribution_editions.keep_envelopes(db, target['number'], head, made_by, body)
        return dict(served_envelopes({'body': body, 'sha256': sha, 'built': dict(fresh, latest_edition=target['number'],
                                                                                  set_builder_sha256=made_by['builder_sha256'])},
                                     target['body'], entries=entries),
                    rebuild={'outcome': 'new_edition' if reasons else 'stored', 'reasons': reasons})


def contribution_rows(workspace: str | Path, *, store: Path | None = None, numbers: list[int] | None = None) -> list[Record]:
    """The stored contribution editions with their bytes, oldest first, or only those in `numbers` (-1 is the latest);
    none before a decision changes what is sent."""
    from . import contribution_editions
    root = Path(workspace).resolve()
    with reading(root):
        bundle_id, checksum = _base(root)
        with _directory(root, bundle_id, checksum, store) as directory:
            path = directory / NAME
            if not path.exists():
                return []
            _recover_binding(root, directory, bundle_id, checksum)
            with _connect(path, mode=_read_mode(path)) as db:
                return contribution_editions.stored(db, numbers)


def _initialize(db: sqlite3.Connection, bundle_id: str, checksum: str | None) -> None:
    db.execute('CREATE TABLE history(version INTEGER, bundle_id TEXT, base_sha256 TEXT, last_entry TEXT)')
    db.execute('CREATE TABLE entries(id TEXT PRIMARY KEY, body TEXT NOT NULL)')
    db.execute('INSERT INTO history VALUES (?, ?, ?, ?)', (VERSION, bundle_id, checksum, INITIAL))


def _correction_subject(db: sqlite3.Connection, subjects: dict[str, tuple[str, str]], replaces: str,
                        decision: Record) -> str:
    if db.execute("SELECT 1 FROM entries WHERE json_extract(body, '$.replaces') = ?", (replaces,)).fetchone():
        raise ReviewConflict('This decision has already been corrected')
    if replaces not in subjects:
        raise ValueError('Unknown review decision to replace')
    subject_id, name = subjects[replaces]
    if 'subject_id' in decision and decision['subject_id'] != subject_id:
        raise ValueError('A correction must identify the same subject as the original decision')
    if decision['subject'] != name and decision.get('subject_id') != subject_id:
        raise ValueError('Supply the original subject ID to change its displayed name')
    return subject_id


def _record(db: sqlite3.Connection, bundle_id: str, checksum: str | None, decision: Record, *,
            request_id: str, expected_last_entry: str, replaces: str | None, interface: str | None = None,
            batch: str | None = None) -> str:
    previous = _header(db, bundle_id, checksum)
    subjects: dict[str, tuple[str, str]] = {}
    _verify_entries(db, bundle_id, subjects=subjects if replaces is not None or 'subject_id' in decision else None)
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS review_requests ON entries(json_extract(body, '$.request_id'))")
    db.execute("CREATE INDEX IF NOT EXISTS review_replaces ON entries(json_extract(body, '$.replaces'))")
    saved = db.execute("SELECT id, body FROM entries WHERE json_extract(body, '$.request_id') = ?",
                       (request_id,)).fetchone()
    if saved:
        entry = json.loads(saved[1])
        if (entry['decision'], entry['replaces'], entry['previous'], entry.get('batch')) != (
                decision, replaces, expected_last_entry, batch):
            raise ReviewConflict('This request ID already belongs to a different submission')
        return saved[0]
    if expected_last_entry != previous:
        raise ReviewConflict('A newer review edition exists. Read it before submitting this decision.')
    entry = dict(previous=previous, request_id=request_id, replaces=replaces,
                 recorded_at=datetime.now(timezone.utc).isoformat(), decision=decision)
    if interface is not None:
        entry['interface'] = interface
    if batch is not None:
        entry['batch'] = batch
    if replaces is not None:
        entry['subject_id'] = _correction_subject(db, subjects, replaces, decision)
    elif 'subject_id' in decision:
        subject_id = decision['subject_id']
        if subject_id in subjects and subjects[subject_id][0] != subject_id:
            raise ValueError('Use the original subject ID for this decision')
        known = {name for key, name in subjects.values() if key == subject_id}
        if known and decision['subject'] not in known:
            raise ValueError('This subject ID is already recorded under a different name')
        entry['subject_id'] = decision['subject_id']
    identifier = digest([bundle_id, entry])
    db.execute('INSERT INTO entries VALUES (?, ?)', (identifier, json.dumps(entry, ensure_ascii=False)))
    db.execute('UPDATE history SET last_entry = ?', (identifier,))
    return identifier


INTERFACES = ('dashboard', 'cli', 'mcp', 'file_import')


def _interface(value: object) -> str | None:
    if value is not None and value not in INTERFACES:
        raise ValueError(f"Expected the interface as one of {', '.join(INTERFACES)}")
    return value if isinstance(value, str) else None


def append(workspace: str | Path, decision: Record, *, request_id: str, expected_last_entry: str,
           replaces: str | None = None, store: Path | None = None, interface: str | None = None) -> str:
    """Record a decision and return the same entry ID when a client retries it. The interface it came through, when
    given, is kept with the entry."""
    review_decisions.validate(decision)
    interface = _interface(interface)
    if not isinstance(request_id, str) or not re.fullmatch(r'\S{1,128}', request_id):
        raise ValueError('Expected a request ID of 1 to 128 non-whitespace characters')
    if not isinstance(expected_last_entry, str) or not expected_last_entry:
        raise ValueError('Expected the last entry of the edition being amended')
    if replaces is not None and not isinstance(replaces, str):
        raise ValueError('Expected an entry ID to replace')
    if decision['status'] == 'modified' and replaces is None:
        raise ValueError('A modified decision must name the entry it replaces')
    with _writing(workspace, store) as (db, bundle_id, checksum):
        return _record(db, bundle_id, checksum, decision, request_id=request_id,
                       expected_last_entry=expected_last_entry, replaces=replaces, interface=interface)


@contextmanager
def _writing(workspace: str | Path, store: Path | None) -> Iterator[tuple[sqlite3.Connection, str, str | None]]:
    root = Path(workspace).resolve()
    with locked(root):
        bundle_id, checksum = _base(root)
        with _directory(root, bundle_id, checksum, store, write=True) as directory:
            _recover_binding(root, directory, bundle_id, checksum)
            path = directory / NAME
            new = not path.exists()
            target = directory / ('.' + NAME + '.tmp') if new else path
            if new:
                target.unlink(missing_ok=True)
            try:
                with _connect(target, mode='rwc' if new else 'rw') as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    if new:
                        _initialize(db, bundle_id, checksum)
                    yield db, bundle_id, checksum
                    _contribution_edition(root, db, bundle_id, checksum, store)
                if new:
                    target.replace(path)
            finally:
                if new:
                    target.unlink(missing_ok=True)


def _contribution_edition(root: Path, db: sqlite3.Connection, bundle_id: str, checksum: str | None,
                          store: Path | None = None) -> None:
    """Store the contribution edition the decisions just recorded make, refusing them all if it cannot be built."""
    from . import contribution_editions
    entries: list[Record] = []
    _verify_entries(db, bundle_id, entries=entries)
    if entries:
        contribution_editions.record(root, db, entries, _header(db, bundle_id, checksum), store)


class Batch:
    """Decisions recorded one after another in a single edition change, each with its own outcome."""

    def __init__(self, db: sqlite3.Connection, bundle_id: str, checksum: str | None, last_entry: str, request_id: str,
                 interface: str | None):
        self._db, self._bundle_id, self._checksum = db, bundle_id, checksum
        self.last_entry, self._request_id, self._count, self._interface = last_entry, request_id, 0, interface

    def record(self, decision: Record, *, replaces: str | None = None) -> str:
        """Record one decision after the batch's last entry; a decision that cannot be recorded changes nothing."""
        self._count += 1
        request_id = f'{self._request_id}:{self._count}'
        review_decisions.validate(decision)
        if decision['status'] == 'modified' and replaces is None:
            raise ValueError('A modified decision must name the entry it replaces')
        identifier = _record(self._db, self._bundle_id, self._checksum, decision, request_id=request_id,
                             expected_last_entry=self.last_entry, replaces=replaces, interface=self._interface,
                             batch=self._request_id)
        self.last_entry = identifier
        return identifier

    def entries(self) -> list[Record]:
        """The decisions of the edition this batch amends, through its last entry."""
        found: list[Record] = []
        _verify_entries(self._db, self._bundle_id, through=self.last_entry, entries=found)
        return found

    @contextmanager
    def together(self) -> Iterator[None]:
        """Keep every decision recorded inside the block, or none of them if one cannot be recorded."""
        last = self.last_entry
        self._db.execute('SAVEPOINT together')
        try:
            yield
        except BaseException:
            self._db.execute('ROLLBACK TO together')
            self._db.execute('RELEASE together')
            self.last_entry = last
            raise
        self._db.execute('RELEASE together')


@contextmanager
def batch(workspace: str | Path, *, request_id: str, expected_last_entry: str, store: Path | None = None,
          interface: str | None = None) -> Iterator[Batch]:
    """Record several decisions in one transaction. A stale edition is refused before anything is recorded, and a
    retried batch returns the entries it saved the first time."""
    if not isinstance(request_id, str) or not re.fullmatch(r'[^\s:]{1,96}', request_id):
        raise ValueError('Expected a request ID of 1 to 96 characters without spaces or colons')
    if not isinstance(expected_last_entry, str) or not expected_last_entry:
        raise ValueError('Expected the last entry of the edition being amended')
    interface = _interface(interface)
    with _writing(workspace, store) as (db, bundle_id, checksum):
        previous = _header(db, bundle_id, checksum)
        retried = db.execute("SELECT 1 FROM entries WHERE json_extract(body, '$.batch') = ?", (request_id,)).fetchone()
        if expected_last_entry != previous and not retried:
            raise ReviewConflict('A newer review edition exists. Read it before submitting these answers.')
        yield Batch(db, bundle_id, checksum, expected_last_entry, request_id, interface)


def _methods(db: sqlite3.Connection, bundle_id: str) -> Record | None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='methods'").fetchone():
        return None
    row = db.execute('SELECT body, sha256 FROM methods WHERE id=1').fetchone()
    if row is None:
        raise ReviewStorageError('Missing saved methods appendix')
    value = json.loads(row[0])
    if digest([bundle_id, value]) != row[1]:
        raise ReviewStorageError('The saved methods appendix has changed')
    return value


def _store_methods(db: sqlite3.Connection, bundle_id: str, value: Record) -> None:
    previous = _methods(db, bundle_id)
    if previous is not None:
        if previous != value:
            raise ReviewConflict('This bundle already has a different methods appendix')
        return
    db.execute('CREATE TABLE methods(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, sha256 TEXT NOT NULL)')
    db.execute('INSERT INTO methods VALUES (1, ?, ?)', (json.dumps(value, ensure_ascii=False), digest([bundle_id, value])))


def has_methods(workspace: Path) -> bool:
    """Check whether the bundle already retains its methods appendix."""
    path = workspace / NAME
    if not path.exists():
        return False
    with _connect(path, mode=_read_mode(path)) as db:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='methods'").fetchone() is not None


def transaction_methods(db: sqlite3.Connection, workspace: Path, store: Path | None) -> Callable[[str], Record | None]:
    """A reader of a retained bundle's saved appendix through the open transaction `db`, for a caller that already holds
    the bundle's decisions: the service's copy, else the bundle's own when the service's has none yet. It takes no lock
    and opens no second connection to the file being written. The bundle's own file must name the same bundle and base
    as the transaction's."""
    def read(bundle_id: str) -> Record | None:
        result = _methods(db, bundle_id)
        if result is None and store is not None and has_methods(workspace):
            base = db.execute('SELECT base_sha256 FROM history').fetchone()
            with _connect(workspace / NAME, mode=_read_mode(workspace / NAME)) as source:
                _header(source, bundle_id, base[0] if base else None)
                result = _methods(source, bundle_id)
        return result
    return read


def retained_methods(workspace: Path, bundle_id: str, checksum: str, store: Path | None) -> Record | None:
    """Read the compact review under the caller's bundle lock."""
    with _directory(workspace, bundle_id, checksum, store) as directory:
        path = directory / NAME
        if not path.exists():
            return None
        _recover_binding(workspace, directory, bundle_id, checksum)
        with _connect(path, mode=_read_mode(path)) as db:
            _header(db, bundle_id, checksum)
            result = _methods(db, bundle_id)
    if result is None and store is not None and has_methods(workspace):
        with _connect(workspace / NAME, mode=_read_mode(workspace / NAME)) as source:
            _header(source, bundle_id, checksum)
            result = _methods(source, bundle_id)
        with _directory(workspace, bundle_id, checksum, store, write=True) as directory:
            bind(directory, bundle_id, checksum, result)
    return result


def bind(workspace: Path, bundle_id: str, checksum: str, appendix: Record | None = None) -> None:
    """Save the appendix under the bundle lock before releasing working files."""
    path = workspace / NAME
    new = not path.exists()
    if new and appendix is None:
        return
    target = workspace / ('.' + NAME + '.tmp') if new else path
    if new:
        target.unlink(missing_ok=True)
    try:
        with _connect(target, mode='rwc' if new else 'rw') as db, db:
            db.execute('BEGIN IMMEDIATE')
            if new:
                _initialize(db, bundle_id, None)
            stored = db.execute('SELECT base_sha256 FROM history').fetchone()
            if not stored or stored[0] not in (None, checksum):
                raise ReviewStorageError('Review history is bound to another contribution')
            _header(db, bundle_id, stored[0])
            _verify_entries(db, bundle_id)
            if appendix is not None:
                _store_methods(db, bundle_id, appendix)
            else:
                _methods(db, bundle_id)
            db.execute('UPDATE history SET base_sha256 = ?', (checksum,))
        if new:
            target.replace(path)
    finally:
        if new:
            target.unlink(missing_ok=True)


def archive(workspace: Path, output: ZipFile, manifest: Mapping[str, Any], *, store: Path | None = None) -> Record | None:
    """Add the decision database and the same edition in readable JSON to the ZIP, and return that edition."""
    checksum = (workspace / compact_bundle.CHECKSUM).read_text().strip() if compact_bundle.exists(workspace) else None
    with _directory(workspace, manifest['id'], checksum, store) as directory:
        path = directory / NAME
        if not path.exists():
            return None
        _recover_binding(workspace, directory, manifest['id'], checksum)
        with _connect(path, mode=_read_mode(path)) as db:
            db.execute('BEGIN')
            record = _edition(db, manifest['id'], checksum, None)
            if db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal':
                with tempfile.TemporaryDirectory() as temporary:
                    snapshot = Path(temporary) / NAME
                    with closing(sqlite3.connect(snapshot)) as copy:
                        db.backup(copy)
                        copy.execute('PRAGMA journal_mode=DELETE')
                    output.write(snapshot, NAME)
            else:
                output.write(path, NAME)
        output.writestr('review-decisions.json', json.dumps(record, ensure_ascii=False))
    return record
