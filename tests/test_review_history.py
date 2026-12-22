import hashlib
import io
import json
import sqlite3
import zipfile
import uuid

import pytest

from canary import compact_bundle, methods, research_bundle, review_history
from test_compact_bundle import prepared


PERSON = {'kind': 'person', 'name': 'Reviewer A', 'role': 'screener', 'identity': 'self_declared'}
SOFTWARE = {'kind': 'software', 'name': 'Extractor', 'model_version': 'test-v1', 'prompt_reference': 'protocol-v1'}


def decision(reason='Included', **changes):
    return dict({'subject': 'Report A', 'judgement': 'include', 'status': 'accepted', 'reason': reason,
                 'evidence': ['Report A, methods, paragraph 2'], 'proposed_by': None,
                 'decided_by': SOFTWARE, 'checked_by': None}, **changes)


def record(workspace, value, **options):
    head = review_history.edition(workspace)['last_entry']
    return review_history.append(workspace, value, request_id=uuid.uuid4().hex, expected_last_entry=head, **options)


def test_review_editions_survive_sealing_correction_and_download(tmp_path):
    prepared(tmp_path)
    first = record(tmp_path, decision('Wrong population'))
    second = record(tmp_path, decision('Eligible outcome'))
    before = review_history.edition(tmp_path, first)
    assert before['base_sha256'] is None
    assert review_history.NAME not in {r['path'] for r in research_bundle.seal(tmp_path)['artifacts']}
    compact_bundle.retain(tmp_path)
    third = record(tmp_path, decision('Population confirmed'), replaces=first)
    old = review_history.edition(tmp_path, first)
    assert old['entries'] == before['entries']
    assert old['bundle_id'] == before['bundle_id']
    assert old['base_sha256'] == research_bundle.file_hash(tmp_path / compact_bundle.NAME)
    current = review_history.edition(tmp_path)
    assert [r['id'] for r in current['entries']] == [first, second, third]
    assert current['entries'][-1]['replaces'] == first

    archive = io.BytesIO()
    research_bundle.archive(tmp_path, archive)
    with zipfile.ZipFile(archive) as output:
        assert json.loads(output.read('review-decisions.json')) == current
        assert output.read(review_history.NAME) == (tmp_path / review_history.NAME).read_bytes()


def test_failed_first_correction_and_old_bundles(tmp_path):
    prepared(tmp_path)
    with pytest.raises(ValueError, match='Unknown review decision'):
        record(tmp_path, decision(), replaces='missing')
    assert not (tmp_path / review_history.NAME).exists()
    compact_bundle.retain(tmp_path)
    (tmp_path / review_history.NAME).unlink()
    assert review_history.edition(tmp_path)['entries'] == []
    assert not (tmp_path / review_history.NAME).exists()
    first = record(tmp_path, decision('Included'))
    assert review_history.edition(tmp_path, first)['last_entry'] == first


def test_compaction_refuses_a_changed_review_and_keeps_sources(tmp_path):
    prepared(tmp_path)
    record(tmp_path, decision('Included'))
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        db.execute("UPDATE entries SET body = replace(body, 'Included', 'Excluded')")
    with pytest.raises(ValueError, match='changed since'):
        compact_bundle.retain(tmp_path)
    assert (tmp_path / 'run.json').is_file()
    assert not compact_bundle.exists(tmp_path)


def test_cleanup_retry_keeps_the_original_decision_and_its_base(tmp_path, monkeypatch):
    prepared(tmp_path)
    entry = record(tmp_path, decision('Included'))
    release = compact_bundle._release

    def interrupt(workspace, retained):
        (workspace / 'papers/W1.txt').unlink()
        raise OSError('Interrupted cleanup')

    monkeypatch.setattr(compact_bundle, '_release', interrupt)
    with pytest.raises(OSError, match='Interrupted cleanup'):
        compact_bundle.retain(tmp_path)
    before = review_history.edition(tmp_path, entry)
    monkeypatch.setattr(compact_bundle, '_release', release)
    compact_bundle.retain(tmp_path)
    assert not (tmp_path / '.run-reservation').exists()
    assert review_history.edition(tmp_path, entry) == before


def test_retry_binds_decisions_if_publication_was_interrupted(tmp_path, monkeypatch):
    prepared(tmp_path)
    first = record(tmp_path, decision('Included'))
    bind = review_history.bind

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(review_history, 'bind', interrupt)
    with pytest.raises(KeyboardInterrupt):
        compact_bundle.retain(tmp_path)
    assert compact_bundle.exists(tmp_path)
    assert (tmp_path / '.run-reservation').is_file()
    monkeypatch.setattr(review_history, 'bind', bind)
    manifest = compact_bundle.retain(tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {compact_bundle.NAME, compact_bundle.CHECKSUM, review_history.NAME,
                                                     compact_bundle.INPUTS, compact_bundle.INPUTS_CHECKSUM}
    assert review_history.edition(tmp_path, first)['base_sha256'] == research_bundle.file_hash(tmp_path / compact_bundle.NAME)
    assert compact_bundle.retain(tmp_path) == manifest

def test_recorded_participants_and_evidence_survive_compaction(tmp_path):
    prepared(tmp_path)
    proposal = decision('Review eligibility', status='proposed', proposed_by=SOFTWARE, decided_by=None)
    original = record(tmp_path, proposal)
    checked = decision('Methods confirm eligibility', status='modified', proposed_by=SOFTWARE,
                       decided_by=PERSON, checked_by=PERSON)
    record(tmp_path, checked, replaces=original)
    direct = decision(decided_by=PERSON)
    record(tmp_path, direct)
    automated = decision()
    record(tmp_path, automated)
    compact_bundle.retain(tmp_path)
    assert [entry['decision'] for entry in review_history.edition(tmp_path)['entries']] == [
        proposal, checked, direct, automated]


@pytest.mark.parametrize('changes', [
    {'reason': ' '}, {'evidence': []}, {'status': 'accepted', 'decided_by': None},
    {'status': 'proposed', 'proposed_by': None, 'decided_by': None},
    {'decided_by': dict(SOFTWARE, model_version='')}, {'checked_by': SOFTWARE},
    {'decided_by': dict(PERSON, identity='verified')},
])
def test_invalid_decisions_leave_no_review_file(tmp_path, changes):
    prepared(tmp_path)
    with pytest.raises(ValueError, match='Invalid review decision'):
        record(tmp_path, decision(**changes))
    assert not (tmp_path / review_history.NAME).exists()

def test_modified_decision_identifies_the_record_it_replaces(tmp_path):
    prepared(tmp_path)
    with pytest.raises(ValueError, match='must name the entry'):
        record(tmp_path, decision(status='modified'))


def test_software_validation_names_the_missing_provenance_field(tmp_path):
    prepared(tmp_path)
    actor = dict(SOFTWARE)
    del actor['prompt_reference']
    with pytest.raises(ValueError, match='prompt_reference'):
        record(tmp_path, decision(decided_by=actor))


def test_concurrent_resubmissions_and_competing_edits(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    prepared(tmp_path)
    data = decision()
    def submit(request_id):
        try:
            return review_history.append(tmp_path, data, request_id=request_id, expected_last_entry='initial')
        except review_history.ReviewConflict:
            return None

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(submit, ['first', 'first', 'second', 'second']))
    assert results.count(None) == 2
    first, = set(results) - {None}
    assert len(review_history.edition(tmp_path)['entries']) == 1
    correction = dict(request_id='correction', expected_last_entry=first, replaces=first)
    updated = decision('Methods revised')
    second = review_history.append(tmp_path, updated, **correction)
    record(tmp_path, decision('Another outcome', subject='Outcome B'))
    assert review_history.append(tmp_path, updated, **correction) == second
    with pytest.raises(review_history.ReviewConflict):
        review_history.append(tmp_path, data, **correction)
    with pytest.raises(review_history.ReviewConflict):
        record(tmp_path, updated, replaces=first)
    assert len(review_history.edition(tmp_path)['entries']) == 3


def test_large_review_file_and_amendments_are_outside_the_contribution(tmp_path, monkeypatch):
    import shutil
    from canary import bundle_connectors, bundle_encoding
    workspace = tmp_path / 'research'
    workspace.mkdir()
    prepared(workspace)
    snapshot = tmp_path / 'snapshot'
    shutil.copytree(workspace, snapshot)
    compact_bundle.retain(workspace)
    def exported():
        return bundle_encoding.dumps(bundle_connectors.export(workspace, 'resolvent')).encode()
    expected = exported()
    shutil.rmtree(workspace)
    shutil.copytree(snapshot, workspace)
    subject = decision('Published passage', evidence=['p. 2: ' + 'x' * bundle_connectors.CONTRIBUTION_LIMIT_BYTES])
    first = record(workspace, subject)
    compact_bundle.retain(workspace)
    assert (workspace / review_history.NAME).stat().st_size > bundle_connectors.CONTRIBUTION_LIMIT_BYTES
    assert len(expected) + 1 < bundle_connectors.CONTRIBUTION_LIMIT_BYTES
    assert exported() == expected
    record(workspace, decision('Passage corrected'), replaces=first)
    assert exported() == expected
    assert review_history.edition(workspace, first)['entries'][0]['decision'] == subject
    assert len(review_history.edition(workspace)['entries']) == 2
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', len(expected) - 1)
    with pytest.raises(bundle_connectors.ContributionTooLarge):
        bundle_connectors.export(workspace, 'resolvent')
    archive = io.BytesIO()
    research_bundle.archive(workspace, archive)
    with zipfile.ZipFile(archive) as output:
        downloaded = json.loads(output.read('review-decisions.json'))
    assert downloaded == review_history.edition(workspace)


def test_corrupt_earlier_entry_blocks_appends_corrections_and_retries(tmp_path):
    prepared(tmp_path)
    first = record(tmp_path, decision('First read'))
    second = review_history.append(tmp_path, decision('Second read'), request_id='second', expected_last_entry=first)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        db.execute("UPDATE entries SET body = replace(body, 'First read', 'Changed') WHERE id = ?", (first,))
    for options in (dict(request_id='third', expected_last_entry=second),
                    dict(request_id='correct', expected_last_entry=second, replaces=first),
                    dict(request_id='second', expected_last_entry=first)):
        with pytest.raises(ValueError, match='changed since'):
            review_history.append(tmp_path, decision('Second read'), **options)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        assert db.execute('SELECT count(*) FROM entries').fetchone()[0] == 2


def test_review_journals_stay_out_of_the_inventory_and_archived_database_is_complete(tmp_path):
    from contextlib import closing
    workspace = tmp_path / 'research'
    workspace.mkdir()
    prepared(workspace)
    first = record(workspace, decision('First'))
    with closing(sqlite3.connect(workspace / review_history.NAME)) as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
        db.execute('BEGIN')
        db.execute('SELECT id FROM entries').fetchall()
        second = record(workspace, decision('Second'))
        assert (workspace / (review_history.NAME + '-wal')).stat().st_size > 0
        manifest = research_bundle.seal(workspace)
        assert review_history.DATABASE_FILES.isdisjoint(e['path'] for e in manifest['artifacts'])
        compact_bundle.retain(workspace)
        archive = io.BytesIO()
        research_bundle.archive(workspace, archive)
    with zipfile.ZipFile(archive) as output:
        snapshot = output.extract(review_history.NAME, tmp_path / 'download')
        assert json.loads(output.read('review-decisions.json'))['last_entry'] == second
    with closing(sqlite3.connect(snapshot)) as db:
        assert db.execute('SELECT id FROM entries ORDER BY rowid').fetchall() == [(first,), (second,)]
        assert db.execute('SELECT base_sha256 FROM history').fetchone()[0] == research_bundle.file_hash(workspace / compact_bundle.NAME)


def test_retry_refuses_an_entry_past_the_saved_head(tmp_path):
    prepared(tmp_path)
    first = record(tmp_path, decision('First'))
    retry = dict(request_id='second', expected_last_entry=first)
    review_history.append(tmp_path, decision('Second'), **retry)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        db.execute('UPDATE history SET last_entry = ?', (first,))
    with pytest.raises(ValueError, match='inconsistent last entry'):
        review_history.append(tmp_path, decision('Second'), **retry)


@pytest.mark.parametrize('first_access', ['edition', 'archive', 'append'])
def test_first_access_recovers_interrupted_binding(tmp_path, monkeypatch, first_access):
    prepared(tmp_path)
    head = record(tmp_path, decision())
    def interrupt(*args):
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(review_history, 'bind', interrupt)
        with pytest.raises(KeyboardInterrupt):
            compact_bundle.retain(tmp_path)
    if first_access == 'archive':
        out = io.BytesIO()
        research_bundle.archive(tmp_path, out)
        with zipfile.ZipFile(out) as archive:
            assert json.loads(archive.read('review-decisions.json'))['last_entry'] == head
    elif first_access == 'append':
        head = review_history.append(tmp_path, decision('Updated'), request_id='retry', expected_last_entry=head)
    edition = review_history.edition(tmp_path)
    assert edition['last_entry'] == head
    assert edition['base_sha256'] == research_bundle.file_hash(tmp_path / compact_bundle.NAME)


@pytest.mark.parametrize('first_access', ['edition', 'archive'])
def test_read_recovers_a_hot_rollback_journal(tmp_path, first_access):
    import subprocess
    import sys
    prepared(tmp_path)
    head = record(tmp_path, decision())
    path = tmp_path / review_history.NAME
    subprocess.run([sys.executable, '-c', """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA cache_size=8')
db.execute('BEGIN IMMEDIATE')
db.execute('CREATE TABLE scratch(data)')
db.execute('INSERT INTO scratch VALUES (zeroblob(350000))')
os._exit(0)
""", str(path)], check=True)
    assert path.with_name(path.name + '-journal').exists()
    if first_access == 'archive':
        out = io.BytesIO()
        research_bundle.archive(tmp_path, out)
        with zipfile.ZipFile(out) as archive:
            assert json.loads(archive.read('review-decisions.json'))['last_entry'] == head
    assert review_history.edition(tmp_path)['last_entry'] == head


def test_relative_workspace_survives_archive_and_cleanup(tmp_path, monkeypatch):
    from pathlib import Path
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    head = record(workspace, decision())
    monkeypatch.chdir(tmp_path)
    for _ in range(2):
        research_bundle.archive(Path('review'), io.BytesIO())
        compact_bundle.retain(Path('review'))
    assert review_history.edition('review')['last_entry'] == head


@pytest.mark.parametrize('original_id', [None, 'report-17'])
def test_correction_keeps_its_subject_through_renames(tmp_path, original_id):
    prepared(tmp_path)
    first = record(tmp_path, decision(**({'subject_id': original_id} if original_id else {})))
    same = record(tmp_path, decision('Other evidence'), replaces=first)
    stable = original_id or first
    with pytest.raises(ValueError, match='original subject ID'):
        record(tmp_path, decision(subject='Report B'), replaces=same)
    with pytest.raises(ValueError, match='same subject'):
        record(tmp_path, decision(subject_id='unrelated'), replaces=same)
    renamed = record(tmp_path, decision(subject='Corrected spelling', subject_id=stable), replaces=same)
    entry = review_history.edition(tmp_path, renamed)['entries'][-1]
    assert entry['subject_id'] == stable and entry['replaces'] == same


def test_recovery_checks_the_contribution_before_binding_history(tmp_path, monkeypatch):
    prepared(tmp_path)
    record(tmp_path, decision())
    def interrupt(*args):
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(review_history, 'bind', interrupt)
        with pytest.raises(KeyboardInterrupt):
            compact_bundle.retain(tmp_path)
    def incomplete(*args):
        raise ValueError('Invalid stored specification')
    monkeypatch.setattr(compact_bundle, 'manifest', incomplete)
    with pytest.raises(review_history.ReviewStorageError, match='before linking'):
        review_history.edition(tmp_path)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        assert db.execute('SELECT base_sha256 FROM history').fetchone() == (None,)


def test_earlier_editions_without_request_ids_remain_readable(tmp_path):
    from canary import api_contract, mcp_server
    from canary.research_spec import digest
    import jsonschema
    prepared(tmp_path)
    first = record(tmp_path, decision())
    edition = review_history.edition(tmp_path)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        entry = json.loads(db.execute('SELECT body FROM entries WHERE id = ?', (first,)).fetchone()[0])
        del entry['request_id']
        original = digest([edition['bundle_id'], entry])
        db.execute('UPDATE entries SET id = ?, body = ?', (original, json.dumps(entry)))
        db.execute('UPDATE history SET last_entry = ?', (original,))
    assert record(tmp_path, decision('Later'), replaces=original)
    historical = review_history.edition(tmp_path, original)
    assert 'request_id' not in historical['entries'][0]
    tool = mcp_server.tool_catalog(api_contract.document())['canary_review_edition']['tool']
    jsonschema.validate(historical, tool.outputSchema)


def test_independent_decisions_can_share_a_subject_but_cannot_claim_another_name(tmp_path):
    prepared(tmp_path)
    first = record(tmp_path, decision(subject_id='R17'))
    second = record(tmp_path, decision('Separate judgement', subject_id='R17'))
    with pytest.raises(ValueError, match='different name'):
        record(tmp_path, decision(subject='Other paper', subject_id='R17'))
    assert record(tmp_path, decision('Revised'), replaces=first)
    assert record(tmp_path, decision('Different evidence'), replaces=second)


def test_rename_preserves_the_first_subject_across_legacy_corrections(tmp_path):
    from canary.research_spec import digest
    prepared(tmp_path)
    first = record(tmp_path, decision())
    second = record(tmp_path, decision('Earlier correction'), replaces=first)
    bundle_id = review_history.edition(tmp_path)['bundle_id']
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        entry = json.loads(db.execute('SELECT body FROM entries WHERE id = ?', (second,)).fetchone()[0])
        del entry['subject_id']
        entry['decision']['subject'] = 'Corrected label'
        middle = digest([bundle_id, entry])
        db.execute('UPDATE entries SET id = ?, body = ? WHERE id = ?', (middle, json.dumps(entry), second))
        db.execute('UPDATE history SET last_entry = ?', (middle,))
    assert record(tmp_path, decision(subject='Corrected label', subject_id=first))
    with pytest.raises(ValueError, match='original subject ID'):
        record(tmp_path, decision(subject='Corrected label', subject_id=middle))
    renamed = record(tmp_path, decision(subject='New label', subject_id=first), replaces=middle)
    assert review_history.edition(tmp_path, renamed)['entries'][-1]['subject_id'] == first


@pytest.mark.parametrize('invalid_checksum', [None, 'invalid'])
def test_compact_copy_requires_its_recorded_checksum(tmp_path, invalid_checksum):
    prepared(tmp_path)
    record(tmp_path, decision())
    compact_bundle.retain(tmp_path)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        db.execute('UPDATE history SET base_sha256 = ?', (invalid_checksum,))
    with pytest.raises(review_history.ReviewStorageError):
        review_history.edition(tmp_path)


def test_service_decisions_written_before_release_keep_the_retained_methods(tmp_path):
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    store = tmp_path / 'service'
    review_history.append(workspace, decision(), request_id='first', expected_last_entry='initial', store=store)
    manifest = compact_bundle.retain(workspace)
    checksum = research_bundle.file_hash(workspace / compact_bundle.NAME)
    output = io.BytesIO()
    research_bundle.archive(workspace, output, review_store=store)
    with zipfile.ZipFile(output) as archive:
        entries = json.loads(archive.read('review-decisions.json'))['entries']
        assert entries
        assert json.loads(archive.read('methods-appendix.json')) == methods.with_history(
            review_history.retained_methods(workspace, manifest['id'], checksum, None), entries)


def test_a_first_import_refuses_an_envelope_set_filed_under_another_edition(tmp_path):
    from canary import contribution_editions
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    record(workspace, decision())
    body = b'{"sealed":1}'
    with sqlite3.connect(workspace / review_history.NAME) as db:
        db.execute(f'CREATE TABLE IF NOT EXISTS {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, '
                   'last_entry TEXT, sha256 TEXT NOT NULL, body BLOB NOT NULL)')
        db.execute(f'INSERT OR REPLACE INTO {contribution_editions.TABLE} VALUES (1, NULL, ?, ?)',
                   (hashlib.sha256(body).hexdigest(), body))
        other = json.dumps({'edition': {'number': 1, 'sha256': 'f' * 64}}).encode()
        contribution_editions.keep_envelopes(db, 1, None, {'builder_sha256': 'b' * 64}, other)
    store = tmp_path / 'service'
    with pytest.raises(review_history.ReviewStorageError, match='names another edition'):
        review_history.import_history(workspace, store)



def test_a_first_import_refuses_an_envelope_set_whose_edition_records_other_relations(tmp_path):
    from test_sealed_envelopes import related

    from canary import contribution_editions
    (tmp_path / 'built').mkdir()
    sent, found, _ = related(tmp_path / 'built')
    sent['method_metadata']['claim_envelopes'].pop('relations')
    body = json.dumps(sent).encode()
    sha = hashlib.sha256(body).hexdigest()
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    record(workspace, decision())
    listed = contribution_editions.envelope_bytes(dict(found, edition={'number': 1, 'sha256': sha}, last_entry=None))
    with sqlite3.connect(workspace / review_history.NAME) as db:
        db.execute(f'CREATE TABLE IF NOT EXISTS {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, '
                   'last_entry TEXT, sha256 TEXT NOT NULL, body BLOB NOT NULL)')
        db.execute(f'INSERT OR REPLACE INTO {contribution_editions.TABLE} VALUES (1, NULL, ?, ?)', (sha, body))
        contribution_editions._create_envelope_tables(db)
        db.execute(f'INSERT INTO {contribution_editions.ENVELOPES} VALUES (1, NULL, ?, ?, ?)',
                   (json.dumps({'builder_sha256': 'b' * 64}), hashlib.sha256(listed).hexdigest(), listed))
    store = tmp_path / 'service'
    with pytest.raises(review_history.ReviewStorageError, match='records relations its envelopes do not send'):
        review_history.import_history(workspace, store)

@pytest.mark.parametrize('malformed', [['not', 'a', 'decision'], {'subject': 'envelope:C1'}, {'status': 'accepted'}])
def test_an_import_refuses_a_decision_without_a_subject_or_status(tmp_path, malformed):
    from canary.research_spec import digest
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    head = record(workspace, decision())
    bundle_id = review_history.edition(workspace)['bundle_id']
    with sqlite3.connect(workspace / review_history.NAME) as db:
        entry = json.loads(db.execute('SELECT body FROM entries WHERE id = ?', (head,)).fetchone()[0])
        entry = {'decision': malformed, 'replaces': None, 'previous': head}
        forged = digest([bundle_id, entry])
        db.execute('INSERT INTO entries (id, body) VALUES (?, ?)', (forged, json.dumps(entry)))
        db.execute('UPDATE history SET last_entry = ?', (forged,))
    with pytest.raises(review_history.ReviewStorageError, match='Invalid subject'):
        review_history.import_history(workspace, tmp_path / 'service')
