import fcntl
import io
import json
import os
import shutil
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import jsonschema
import pytest

from canary import (api_contract, cli, command_client, compact_bundle, dashboard, discussion_draft, mcp_server,
                    measurement_scoring, review_history, runs)
from canary.research_bundle import file_hash
from test_compact_bundle import prepared
from test_review_history import decision


@pytest.fixture
def review_client(tmp_path):
    registry = tmp_path / 'registry.json'
    root = tmp_path / 'service'
    scoring = discussion_draft.Drafts(root, None, 'measurement-scoring', measurement_scoring.score,
                                      measurement_scoring.PROMPT_REFERENCE, measurement_scoring.FIELDS)

    def dispatch(request):
        handler = object.__new__(dashboard.Handler)
        handler.supervisor = SimpleNamespace(registry=registry, root=root, export_cache=None, scoring=scoring)
        handler.server = SimpleNamespace(server_port=8789)
        handler.path = request.url.raw_path.decode()
        handler.headers = request.headers
        handler.rfile = io.BytesIO(request.content)
        handler._send = Mock()
        handler._send_headers = Mock()
        handler.wfile = io.BytesIO()
        handler._send_file = lambda path, kind: handler._send(200, Path(path).read_bytes())
        getattr(handler, 'do_' + request.method)()
        if handler._send_headers.called:
            status, content_type, length = handler._send_headers.call_args.args[:3]
            body = handler.wfile.getvalue()
            assert len(body) == length
            return httpx.Response(status, content=body, headers={'Content-Type': content_type})
        status, data = handler._send.call_args.args[:2]
        return httpx.Response(status, content=data) if isinstance(data, bytes) else httpx.Response(status, json=data)

    dispatch.scoring = scoring
    with httpx.Client(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)) as client:
        yield client, registry, root, dispatch


def test_review_decisions_share_the_http_contract_across_clients(tmp_path, monkeypatch, capsys, review_client):
    client, registry, root, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    row = runs.adopt_bundle(workspace, 'Saved review', '', registry)
    key = row['key']
    route = '/api/runs/' + key + '/review-decisions'
    msg = {'request_id':'first', 'expected_last_entry':'initial', 'decision':decision()}
    contract = api_contract.document()
    catalog = mcp_server.tool_catalog(contract)
    write = catalog['canary_record_review_decision']
    read = catalog['canary_review_edition']
    jsonschema.validate(dict(key=key, **msg), write['tool'].inputSchema)
    for bad_id in ('two words', 'trailing\n'):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(dict(key=key, **dict(msg, request_id=bad_id)), write['tool'].inputSchema)
    assert write['path'].replace('{key}', key) == read['path'].replace('{key}', key) == route
    assert client.get(route).json()['last_entry'] == 'initial'
    saved = client.post(route, json=msg)
    assert saved.status_code == 200
    receipt = saved.json()
    jsonschema.validate(receipt, write['tool'].outputSchema)
    edition = client.get(route, params=receipt).json()
    jsonschema.validate(edition, read['tool'].outputSchema)
    retry = client.post(route, json=msg)
    assert retry.json() == receipt
    conflict = client.post(route, json=dict(msg, request_id='another'))
    assert conflict.status_code == 409 and conflict.json()['code'] == 'review_conflict'
    assert not (workspace / review_history.NAME).exists()
    with zipfile.ZipFile(io.BytesIO(client.get('/api/runs/' + key + '/bundle/archive').content)) as archive:
        assert json.loads(archive.read('review-decisions.json')) == edition
    compact_bundle.retain(workspace)
    for malformed in (None, [], 'text', {}, dict(msg, request_id='two words'), dict(msg, decision={}),
                      dict(msg, decision=decision(decided_by={'kind':'software', 'name':'Extractor'}))):
        assert client.post(route, content=json.dumps(malformed), headers={'Content-Type':'application/json'}).status_code == 400
    assert client.get(route + '?last_entry=absent').status_code == 404
    assert client.post(route, json={'decision': {}}).status_code == 400
    assert client.get('/api/runs/absent/review-decisions').status_code == 404

    path = tmp_path / 'correction.json'
    path.write_text(json.dumps({'request_id':'correction', 'expected_last_entry':edition['last_entry'],
                                'decision':decision('Corrected result'), 'replaces':edition['last_entry']}))
    def client_factory(**kwargs):
        return httpx_client(transport=httpx.MockTransport(dispatch), **kwargs)
    httpx_client = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', client_factory)
    assert cli.main(['decisions', key, '--submit', str(path)]) == 0
    correction = client.get(route, params=json.loads(capsys.readouterr().out)).json()
    assert correction['entries'][-1]['replaces'] == edition['last_entry']
    assert correction['entries'][-1]['interface'] == 'file_import' and 'interface' not in correction['entries'][0]
    assert 'interface' not in write['tool'].inputSchema['properties']
    assert cli.main(['decisions', key, '--edition', edition['last_entry']]) == 0
    assert json.loads(capsys.readouterr().out)['entries'] == edition['entries']
    workspace.rename(tmp_path / 'moved-review')
    assert client.get(route).status_code == 404
    assert client.post(route, json=msg).status_code == 404


def test_unversioned_review_returns_the_documented_bad_request(tmp_path, review_client):
    client, registry, _, _ = review_client
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    runs.adopt_bundle(legacy, path=registry)
    route = '/api/runs/{key}/review-decisions'
    response = client.get(route.format(key='legacy'))
    assert response.status_code == 400
    assert response.json()['error'] == 'Review decisions require a versioned research bundle'
    responses = api_contract.document()['paths'][route]['get']['responses']
    assert responses['400']['content']['application/json']['schema'] == {'$ref': '#/components/schemas/Error'}


def test_owned_run_uses_local_history_and_reports_storage_errors(review_client):
    client, registry, root, _ = review_client
    workspace = root / 'container-out' / 'owned'
    workspace.mkdir(parents=True)
    prepared(workspace)
    runs.register_start('owned', 'Owned', '', bundle=str(workspace), run_spec_path='run.json', path=registry)
    route = '/api/runs/owned/review-decisions'
    msg = dict(request_id='first', expected_last_entry='initial', decision=decision())
    saved = client.post(route, json=msg)
    assert saved.status_code == 200
    path = workspace / review_history.NAME
    assert path.exists()
    for size in (65536, 65537):
        skeleton = json.dumps(dict(msg, request_id='size-test', expected_last_entry=saved.json()['last_entry']))
        body = skeleton.ljust(size)
        response = client.post(route, content=body)
        assert response.status_code == (200 if size == 65536 else 413)
        if size == 65537:
            assert response.json()['code'] == 'decision_too_large'
    with sqlite3.connect(path) as db:
        db.execute("UPDATE entries SET body = replace(body, 'Included', 'Changed')")
    for response in (client.get(route), client.post(route, json=msg), client.get('/api/runs/owned/bundle/archive')):
        assert response.status_code == 500
        assert response.json()['code'] == 'review_storage_error'


def test_adoption_preserves_existing_history_and_reads_old_registry_rows(tmp_path, review_client):
    client, registry, root, _ = review_client
    original = root / 'container-out' / 'historical'
    original.mkdir(parents=True)
    prepared(original)
    first = review_history.append(original, decision(), request_id='original', expected_last_entry='initial')
    row = runs.adopt_bundle(original, path=registry)
    row.pop('adopted')
    runs.upsert(row, registry)
    snapshot = (original / review_history.NAME).read_bytes()
    route = '/api/runs/historical/review-decisions'
    assert client.get(route).json()['last_entry'] == first
    msg = dict(request_id='next', expected_last_entry=first, replaces=first, decision=decision('Revised'))
    second = client.post(route, json=msg).json()['last_entry']
    assert (original / review_history.NAME).read_bytes() == snapshot
    assert review_history.edition(original)['last_entry'] == first
    with zipfile.ZipFile(io.BytesIO(client.get('/api/runs/historical/bundle/archive').content)) as archive:
        assert json.loads(archive.read('review-decisions.json'))['last_entry'] == second
    moved = tmp_path / 'renamed'
    original.rename(moved)
    runs.adopt_bundle(moved, path=registry)
    assert client.get('/api/runs/renamed/review-decisions').json()['last_entry'] == second


def test_missing_base_metadata_and_database_errors_are_server_errors(tmp_path, review_client, monkeypatch):
    from canary import research_bundle
    client, registry, root, _ = review_client
    workspace = root / 'container-out' / 'saved'
    workspace.mkdir(parents=True)
    prepared(workspace)
    runs.register_start('saved', 'Saved', '', bundle=str(workspace), run_spec_path='run.json', path=registry)
    route = '/api/runs/saved/review-decisions'
    msg = dict(request_id='first', expected_last_entry='initial', decision=decision())
    assert client.post(route, json=msg).status_code == 200
    assert client.get(route, params={'last_entry':'absent'}).json()['code'] == 'unknown_review_edition'
    assert client.post(route, content=b'{').json()['code'] == 'invalid_json'
    chunked = client.post(route, content=b'{}', headers={'Transfer-Encoding':'chunked'})
    assert chunked.status_code == 411 and chunked.json()['code'] == 'length_required'
    with monkeypatch.context() as patch:
        patch.setattr(research_bundle, 'read', lambda root: {})
        assert client.get(route, params={'last_entry':'absent'}).status_code == 500
    def locked_db(*args, **kwargs):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(sqlite3, 'connect', locked_db)
    for response in (client.get(route), client.post(route, json=msg)):
        assert response.status_code == 500 and response.json()['code'] == 'review_storage_error'


def test_incomplete_import_is_retried_from_source(tmp_path, review_client, monkeypatch):
    client, registry, root, _ = review_client
    source = tmp_path / 'history'
    source.mkdir()
    prepared(source)
    first = review_history.append(source, decision(), request_id='original', expected_last_entry='initial')
    runs.adopt_bundle(source, path=registry)
    route = '/api/runs/history/review-decisions'
    copyfile = shutil.copyfile
    def change_after_copy(src, dst):
        copyfile(src, dst)
        replacement = source / 'replacement'
        replacement.write_bytes(src.read_bytes())
        replacement.replace(src)
    with monkeypatch.context() as patch:
        patch.setattr(shutil, 'copyfile', change_after_copy)
        assert client.get(route).status_code == 500
    assert not list((root / 'review-decisions').rglob(review_history.NAME))
    assert client.get(route).json()['last_entry'] == first


def test_relative_registry_path_points_to_the_same_archive_and_edition(tmp_path, review_client, monkeypatch):
    client, registry, _, _ = review_client
    workspace = tmp_path / 'historical'
    workspace.mkdir()
    prepared(workspace)
    row = runs.adopt_bundle(workspace, path=registry)
    monkeypatch.chdir(tmp_path)
    runs.upsert(dict(row, bundle='historical'), registry)
    route = '/api/runs/historical'
    head = client.post(route + '/review-decisions',
                       json=dict(request_id='one', expected_last_entry='initial', decision=decision())).json()
    with zipfile.ZipFile(io.BytesIO(client.get(route + '/bundle/archive').content)) as archive:
        assert json.loads(archive.read('review-decisions.json'))['last_entry'] == head['last_entry']


def test_archive_distinguishes_storage_for_decisions_and_for_the_download(tmp_path, review_client, monkeypatch):
    client, registry, root, _ = review_client
    source = tmp_path / 'archive'
    source.mkdir()
    prepared(source)
    runs.adopt_bundle(source, path=registry)
    route = '/api/runs/archive/bundle/archive'
    root.mkdir()
    (root / 'review-decisions').write_text('occupied')
    response = client.get(route)
    assert response.status_code == 500 and response.json()['code'] == 'review_storage_error'
    def disk_full(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(zipfile.ZipFile, 'write', disk_full)
    response = client.get(route)
    assert response.status_code == 500 and response.json()['code'] == 'archive_storage_error'


def test_reading_an_empty_import_does_not_hide_a_later_source_history(tmp_path, review_client):
    client, registry, _, _ = review_client
    source = tmp_path / 'empty'
    source.mkdir()
    prepared(source)
    runs.adopt_bundle(source, path=registry)
    route = '/api/runs/empty/review-decisions'
    assert client.get(route).json()['entries'] == []
    first = review_history.append(source, decision(), request_id='first', expected_last_entry='initial')
    assert client.get(route).json()['last_entry'] == first


def test_import_includes_committed_wal_frames_and_keeps_the_source_read_only(tmp_path, review_client):
    from contextlib import closing
    client, registry, _, _ = review_client
    source = tmp_path / 'wal'
    source.mkdir()
    prepared(source)
    first = review_history.append(source, decision(), request_id='one', expected_last_entry='initial')
    path = source / review_history.NAME
    with closing(sqlite3.connect(path)) as reader:
        assert reader.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM history').fetchall()
        last = review_history.append(source, decision('Later evidence'), request_id='two', expected_last_entry=first)
        files = [path, path.with_name(path.name + '-wal'), path.with_name(path.name + '-shm')]
        before = [file.read_bytes() for file in files]
        runs.adopt_bundle(source, path=registry)
        data = client.get('/api/runs/wal/review-decisions').json()
        assert [entry['id'] for entry in data['entries']] == [first, last]
        assert before == [file.read_bytes() for file in files]


def test_linked_output_directory_keeps_native_decisions_in_the_run(tmp_path, review_client):
    client, registry, root, _ = review_client
    output = tmp_path / 'external-output'
    output.mkdir()
    root.mkdir()
    (root / 'container-out').symlink_to(output, target_is_directory=True)
    workspace = output / 'owned'
    workspace.mkdir()
    prepared(workspace)
    runs.register_start('owned', 'Owned', '', bundle=str(workspace), run_spec_path='run.json', path=registry)
    msg = dict(request_id='first', expected_last_entry='initial', decision=decision())
    assert client.post('/api/runs/owned/review-decisions', json=msg).status_code == 200
    assert (workspace / review_history.NAME).exists()


@pytest.mark.parametrize('first_copy', ['full', 'compact'])
def test_imported_full_and_compact_copies_share_decisions(tmp_path, review_client, first_copy):
    client, registry, _, _ = review_client
    full = tmp_path / 'full'
    full.mkdir()
    prepared(full)
    compact = tmp_path / 'compact'
    shutil.copytree(full, compact)
    compact_bundle.retain(compact)
    checksum = (compact / compact_bundle.CHECKSUM).read_text().strip()
    for source in (full, compact):
        runs.adopt_bundle(source, path=registry)

    first = client.post(f'/api/runs/{first_copy}/review-decisions', json={
        'request_id': 'first', 'expected_last_entry': 'initial', 'decision': decision()})
    assert first.status_code == 200
    original = first.json()['last_entry']
    sealed = client.get('/api/runs/compact/review-decisions').json()
    assert sealed['base_sha256'] == checksum
    assert sealed['last_entry'] == original
    route = '/api/runs/full/review-decisions'
    assert client.get(route).json() == dict(sealed, base_sha256=None)
    change = client.post(route, json={'request_id': 'edit', 'expected_last_entry': original,
                                      'decision': decision('Corrected'), 'replaces': original})
    assert change.status_code == 200
    latest = client.get('/api/runs/compact/review-decisions').json()
    assert latest['last_entry'] == change.json()['last_entry']
    for source in (full, compact):
        expected_checksum = checksum if source == compact else None
        earlier = client.get(f'/api/runs/{source.name}/review-decisions', params=first.json()).json()
        assert earlier == dict(sealed, base_sha256=expected_checksum)
        expected = dict(latest, base_sha256=expected_checksum)
        response = client.get(f'/api/runs/{source.name}/bundle/archive')
        assert response.status_code == 200
        restored = tmp_path / ('restored-' + source.name)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert json.loads(archive.read('review-decisions.json')) == expected
            archive.extractall(restored)
        assert review_history.edition(restored) == expected
        assert review_history.edition(source)['entries'] == []
        assert (source / review_history.NAME).exists() == (source == compact)

    stored = compact / compact_bundle.NAME
    stored.write_bytes(stored.read_bytes() + b'\n')
    (compact / compact_bundle.CHECKSUM).write_text(file_hash(stored))
    rejected = client.get('/api/runs/compact/review-decisions')
    assert rejected.status_code == 500 and rejected.json()['code'] == 'review_storage_error'
    assert client.get(route).json() == dict(latest, base_sha256=None)


def test_reimport_keeps_compatible_corrections_and_refuses_divergence(tmp_path, review_client):
    client, registry, _, _ = review_client
    source = tmp_path / 'original'
    source.mkdir()
    prepared(source)
    first = review_history.append(source, decision(), request_id='first', expected_last_entry='initial')
    newer, fork = tmp_path / 'newer', tmp_path / 'fork'
    shutil.copytree(source, newer)
    shutil.copytree(source, fork)
    second = review_history.append(newer, decision('Corrected'), request_id='second', expected_last_entry=first, replaces=first)
    other = review_history.append(fork, decision('Other finding'), request_id='fork', expected_last_entry=first)
    def register(path):
        return client.post('/api/runs/import', json={'server_path': str(path)})
    route = '/api/runs/original/review-decisions'
    assert register(source).status_code == 201
    assert client.get(route).json()['last_entry'] == first
    assert register(newer).status_code == 201
    assert client.get(route).json()['last_entry'] == second
    assert register(newer).status_code == 200
    assert register(source).status_code == 200
    with zipfile.ZipFile(io.BytesIO(client.get('/api/runs/original/bundle/archive').content)) as archive:
        edition = json.loads(archive.read('review-decisions.json'))
        assert [entry['id'] for entry in edition['entries']] == [first, second]
    conflict = register(fork)
    assert conflict.status_code == 409 and conflict.json()['code'] == 'review_conflict'
    assert runs.get('fork', registry) is None
    runs.adopt_bundle(fork, path=registry)
    assert client.get('/api/runs/fork/review-decisions').json()['last_entry'] == second
    msg = dict(request_id='extra', expected_last_entry=other, decision=decision())
    stale = client.post('/api/runs/fork/review-decisions', json=msg)
    assert stale.status_code == 409 and stale.json()['code'] == 'review_conflict'
    assert client.get('/api/runs/fork/bundle/archive').status_code == 200
    assert client.get(route).json()['last_entry'] == second
    assert review_history.edition(fork)['last_entry'] == other


def test_changed_source_folder_keeps_the_service_history_readable(tmp_path, review_client, monkeypatch):
    client, _, _, _ = review_client
    source = tmp_path / 'original'
    source.mkdir()
    prepared(source)
    shared = review_history.append(source, decision(), request_id='shared', expected_last_entry='initial')
    elsewhere = tmp_path / 'elsewhere'
    shutil.copytree(source, elsewhere)
    review_history.append(elsewhere, decision('Other finding'), request_id='elsewhere', expected_last_entry=shared)
    assert client.post('/api/runs/import', json={'server_path': str(source)}).status_code == 201
    route = '/api/runs/original/review-decisions'
    msg = dict(request_id='service', expected_last_entry=shared, decision=decision('Service finding'))
    saved = client.post(route, json=msg).json()['last_entry']
    shutil.copyfile(elsewhere / review_history.NAME, source / review_history.NAME)
    def unexpected(*args):
        raise AssertionError('a read or write copied the source history')
    with monkeypatch.context() as patch:
        patch.setattr(review_history, '_import_history', unexpected)
        assert client.get(route).json()['last_entry'] == saved
        later = client.post(route, json=dict(msg, request_id='later', expected_last_entry=saved)).json()['last_entry']
        with zipfile.ZipFile(io.BytesIO(client.get('/api/runs/original/bundle/archive').content)) as archive:
            assert json.loads(archive.read('review-decisions.json'))['last_entry'] == later
    conflict = client.post('/api/runs/import', json={'server_path': str(source)})
    assert conflict.status_code == 409 and conflict.json()['code'] == 'review_conflict'
    assert client.get(route).json()['last_entry'] == later


def test_reads_of_an_imported_run_share_the_bundle_and_history_locks(tmp_path, review_client, monkeypatch):
    client, _, root, _ = review_client
    source = tmp_path / 'shared-read'
    source.mkdir()
    prepared(source)
    first = review_history.append(source, decision(), request_id='first', expected_last_entry='initial')
    assert client.post('/api/runs/import', json={'server_path': str(source)}).status_code == 201
    held = []
    edition = review_history._edition
    def probe(*args):
        for folder in (source, *(root / 'review-decisions').iterdir()):
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                held.append(folder)
            finally:
                os.close(fd)
        return edition(*args)
    monkeypatch.setattr(review_history, '_edition', probe)
    assert client.get('/api/runs/shared-read/review-decisions').json()['last_entry'] == first
    assert client.get('/api/runs/shared-read/bundle/archive').status_code == 200
    assert len(held) == 4


def test_full_history_extension_preserves_the_compact_receipt(tmp_path, review_client):
    client, registry, _, _ = review_client
    full = tmp_path / 'full'
    full.mkdir()
    prepared(full)
    first = review_history.append(full, decision(), request_id='initial-review', expected_last_entry='initial')
    compact = tmp_path / 'compact'
    shutil.copytree(full, compact)
    compact_bundle.retain(compact)
    checksum = (compact / compact_bundle.CHECKSUM).read_text().strip()
    assert client.post('/api/runs/import', json={'server_path': str(compact)}).status_code == 201
    second = review_history.append(full, decision('Correction'), request_id='edit', expected_last_entry=first, replaces=first)
    assert client.post('/api/runs/import', json={'server_path': str(full)}).status_code == 201
    with zipfile.ZipFile(io.BytesIO(client.get('/api/runs/full/bundle/archive').content)) as archive:
        edition = json.loads(archive.read('review-decisions.json'))
        assert edition['last_entry'] == second and edition['base_sha256'] is None
    compact_edition = client.get('/api/runs/compact/review-decisions').json()
    assert compact_edition == dict(edition, base_sha256=checksum)
    assert review_history.edition(compact)['last_entry'] == first


def test_import_without_decisions_refuses_a_copy_bound_to_another_compact_file(tmp_path, review_client):
    client, registry, _, _ = review_client
    compact = tmp_path / 'compact'
    compact.mkdir()
    prepared(compact)
    compact_bundle.retain(compact)
    assert client.post('/api/runs/import', json={'server_path': str(compact)}).status_code == 201
    saved = client.post('/api/runs/compact/review-decisions', json={
        'request_id': 'first', 'expected_last_entry': 'initial', 'decision': decision()}).json()['last_entry']
    altered = tmp_path / 'altered'
    shutil.copytree(compact, altered)
    stored = altered / compact_bundle.NAME
    stored.write_bytes(stored.read_bytes() + b'\n')
    (altered / compact_bundle.CHECKSUM).write_text(file_hash(stored))
    (altered / review_history.NAME).unlink()
    rejected = client.post('/api/runs/import', json={'server_path': str(altered)})
    assert rejected.status_code == 409 and rejected.json()['code'] == 'review_conflict'
    assert runs.get('altered', registry) is None
    same = tmp_path / 'same'
    shutil.copytree(compact, same)
    assert client.post('/api/runs/import', json={'server_path': str(same)}).status_code == 201
    assert client.get('/api/runs/same/review-decisions').json()['last_entry'] == saved
    unversioned = tmp_path / 'unversioned'
    unversioned.mkdir()
    assert client.post('/api/runs/import', json={'server_path': str(unversioned)}).status_code == 201


def test_saved_checklist_is_available_to_dashboard_cli_and_agent(tmp_path, monkeypatch, capsys, review_client):
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    response = client.get('/api/runs/review/prisma/checklist')
    assert response.status_code == 200
    report = response.json()
    assert len(report['items']) == 54
    from test_prisma import declaration
    decision_url = '/api/runs/review/review-decisions'
    entry = declaration('abstract-7:2', 'inapplicable', 'This review tested polymer specimens.')
    recorded = client.post(decision_url, json=dict(expected_last_entry='initial', request_id='participants',
                                                   decision=entry['decision']))
    assert recorded.status_code == 200
    head = recorded.json()['last_entry']
    page = client.get('/api/runs/review/prisma/report')
    assert f'href="#decision-{head}"' in page.text
    saved = tmp_path / 'checklist.html'
    saved.write_bytes(page.content)
    assert f'id="decision-{head}"' in saved.read_text()
    assert 'Reviewer A · inapplicable' in saved.read_text()
    assert 'Signed methods note, section 2' in saved.read_text()
    assert '../review-decisions?' not in page.text
    contract = api_contract.document()
    tool = mcp_server.tool_catalog(contract)['canary_prisma_checklist']
    jsonschema.validate(report, tool['tool'].outputSchema)
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(dispatch)))
    assert cli.main(['checklist', 'review']) == 0
    assert json.loads(capsys.readouterr().out) == client.get('/api/runs/review/prisma/checklist').json()


def test_checklist_requires_a_finished_bundle_and_reports_generation_errors(tmp_path, monkeypatch, review_client):
    from canary import prisma, research_bundle

    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    research_bundle.seal(workspace, state='running')
    for representation in ('checklist', 'report'):
        response = client.get('/api/runs/review/prisma/' + representation)
        assert response.status_code == 409
        assert response.json()['code'] == 'checklist_unavailable'
    research_bundle.seal(workspace)

    def invalidate(report):
        raise prisma.ChecklistValidationError('Unexpected ID')

    monkeypatch.setattr(prisma, 'validate', invalidate)
    for representation in ('checklist', 'report'):
        response = client.get('/api/runs/review/prisma/' + representation)
        assert response.status_code == 500
        assert response.json()['code'] == 'invalid_checklist'


def test_checklist_reads_the_view_under_the_bundle_lock_before_reading_decisions(tmp_path, review_client, monkeypatch):
    client, registry, _, _ = review_client
    workspace = tmp_path / 'locked-review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    read_view = dashboard.research_bundle
    read_edition = review_history.edition
    calls = []

    def check_view(path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        calls.append('view')
        return read_view(path)

    def check_edition(path, **kwargs):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        calls.append('edition')
        return read_edition(path, **kwargs)

    monkeypatch.setattr(dashboard, 'research_bundle', check_view)
    monkeypatch.setattr(review_history, 'edition', check_edition)
    for representation in ('checklist', 'report'):
        assert client.get('/api/runs/locked-review/prisma/' + representation).status_code == 200
    assert calls == ['view', 'edition', 'view', 'edition']


def test_methods_route_serves_the_same_appendix_to_cli_and_agent(tmp_path, monkeypatch, capsys, review_client):
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    response = client.get('/api/runs/review/prisma/methods')
    assert response.status_code == 200
    report = response.json()
    schema = mcp_server.tool_catalog(api_contract.document())['canary_methods_appendix']['tool'].outputSchema
    jsonschema.validate(report, schema)
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(dispatch)))
    assert cli.main(['methods', 'review']) == 0
    assert json.loads(capsys.readouterr().out) == report


def test_methods_lists_each_reviewer_and_how_a_disagreement_was_resolved(tmp_path, review_client):
    from canary import compact_bundle
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)

    def person(name):
        return {'kind': 'person', 'name': name, 'role': 'screener', 'identity': 'self_declared'}

    def decide(subject, judgement, name, request, last, replaces=None, status=None):
        decision = {'subject': subject.split(':', 1)[1], 'subject_id': subject, 'judgement': judgement,
                    'status': status or ('modified' if replaces else 'accepted'), 'reason': judgement + ' after reading.',
                    'evidence': ['Abstract'], 'proposed_by': None, 'decided_by': person(name), 'checked_by': None}
        if status == 'proposed':
            decision.update(proposed_by=decision['decided_by'], decided_by=None)
        return review_history.append(workspace, decision, request_id=request, expected_last_entry=last,
                                     replaces=replaces)

    first = decide('screening:W1', 'include', 'A. Lee', 'a', 'initial')
    second = decide('screening:W1', 'exclude', 'B. Ortiz', 'b', first)
    third = decide('screening:W2', 'include', 'A. Lee', 'c', second)
    fourth = decide('screening:W2', 'exclude', 'B. Ortiz', 'd', third)
    resolved = decide('screening:W2', 'include', 'C. Diaz', 'e', fourth, replaces=fourth)
    contact = decide('author-contact:S1', 'no reply', 'A. Lee', 'f', resolved)
    proposal = decide('screening:W1', 'include', 'C. Diaz', 'g', contact, replaces=second, status='proposed')
    kept = decide('screening:W3', 'include', 'A. Lee', 'h', proposal)
    suggested = decide('screening:W3', 'exclude', 'C. Diaz', 'i', kept, replaces=kept, status='proposed')
    decide('screening:W3', 'exclude', 'C. Diaz', 'j', suggested, replaces=suggested)
    compact_bundle.retain(workspace)
    report = client.get('/api/runs/review/prisma/methods').json()
    with zipfile.ZipFile(io.BytesIO(client.get('/api/runs/review/bundle/archive').content)) as archive:
        assert json.loads(archive.read('methods-appendix.json')) == report
    roles = {e['label']: e['text'] for s in report['sections'] if s['title'] == 'Reviewer roles' for e in s['entries']}
    assert roles['Screening'] == 'The decision history records 3 items, listed below.'
    assert roles['Contact with study authors'] == 'The decision history records 1 item, listed below.'
    assert roles['Risk of bias'] == 'No risk-of-bias assessment was recorded.'
    assert 'disagree' not in roles['Screening · W3'] and 'Replaced by entry' in roles['Screening · W3']
    disputed, settled = roles['Screening · W1'], roles['Screening · W2']
    assert 'decided by A. Lee, screener (self-declared)' in disputed and 'decided by B. Ortiz' in disputed
    assert 'The current decisions disagree. No resolution was recorded.' in disputed
    unknown = "Independence unknown: the record does not say whether these reviewers saw each other's decisions."
    assert disputed.endswith(unknown) and settled.endswith(unknown)
    assert roles['Screening sessions'] == 'No screening session was recorded.'
    assert roles['Recorded screening decision-makers'] == (
        "3: A. Lee, screener (self-declared); B. Ortiz, screener (self-declared); C. Diaz, screener (self-declared).")
    assert 'proposes a replacement.' in disputed and 'Replaced by' not in disputed
    assert f'Replaced by entry {resolved}.' in settled and f'Replaces entry {fourth}.' in settled
    assert 'disagree' not in settled and 'decided by C. Diaz' in settled
    assert 'no reply (accepted)' in roles['Contact with study authors · S1']
