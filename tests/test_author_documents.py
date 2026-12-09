import hashlib
import io
import json

import jsonschema

from canary import api_contract, author_documents, mcp_server, runs
from test_compact_bundle import prepared
from test_review_decisions_api import review_client  # noqa: F401

PROTOCOL = """# Protocol: synbiotics with eradication therapy

## Searches

We will search MEDLINE, Embase and CENTRAL from inception, with no language limits and no date limits.

## Selection

Reports in languages other than English will be translated with DeepL and checked by a native speaker.
"""


def adopted(tmp_path, registry):
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    return runs.adopt_bundle(workspace, path=registry)['key']


def blank_pdf():
    from pypdf import PdfWriter
    writer, out = PdfWriter(), io.BytesIO()
    writer.add_blank_page(width=200, height=200)
    writer.write(out)
    return out.getvalue()


def contract(body, name):
    jsonschema.validate(body, {'$ref': f'#/components/schemas/{name}', 'components': {'schemas': api_contract.schemas()}})


def test_a_protocol_is_kept_with_its_sha256_and_passages_and_the_same_file_is_one_document(tmp_path, review_client):  # noqa: F811
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    uploaded = client.post('/api/inputs', content=PROTOCOL.encode(), headers={'Content-Type': 'application/octet-stream'}).json()
    stored = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'protocol.md',
                                                             'input_id': uploaded['id']})
    assert stored.status_code == 201, stored.json()
    document = stored.json()
    contract(document, 'AuthorDocument')
    sha256 = hashlib.sha256(PROTOCOL.encode()).hexdigest()
    assert (document['id'], document['sha256'], document['format'], document['passages']) == (
        f'protocol-{sha256[:16]}', sha256, 'markdown', 5)
    again = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'copy.md', 'text': PROTOCOL}).json()
    assert again == document
    stray = next((root / 'author-documents').iterdir()) / 'notes'
    stray.mkdir()
    (stray / 'document.json').write_text('{}')
    listed = client.get(f'/api/runs/{key}/documents').json()
    contract(listed, 'AuthorDocuments')
    assert [d['id'] for d in listed['documents']] == [document['id']]
    full = client.get(f"/api/runs/{key}/documents/{document['id']}").json()
    contract(full, 'AuthorDocumentText')
    assert full['text'][2] == {'id': f"{document['id']}-p0003", 'page': None,
                               'text': 'We will search MEDLINE, Embase and CENTRAL from inception, with no language limits '
                                       'and no date limits.'}
    assert client.get(f'/api/runs/{key}/documents/protocol-0000000000000000').status_code == 404


def test_unreadable_or_unknown_uploads_are_refused(tmp_path, review_client):  # noqa: F811
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    for body, problem in (({'kind': 'notes', 'file_name': 'a.md', 'text': 'x'}, 'Expected the kind'),
                          ({'kind': 'protocol', 'file_name': 'a.md', 'text': 'x', 'input_id': '0' * 32}, 'either the input_id'),
                          ({'kind': 'protocol', 'file_name': 'a.md', 'input_id': '0' * 32}, 'No uploaded input'),
                          ({'kind': 'protocol', 'file_name': 'a.md', 'text': '   '}, 'Expected the document text')):
        refused = client.post(f'/api/runs/{key}/documents', json=body)
        assert refused.status_code == 400 and problem in refused.json()['error'], body
    (root / 'inputs').mkdir(parents=True, exist_ok=True)
    (root / 'inputs' / ('1' * 32)).write_bytes(b'\xff\xfe\x00 not utf-8')
    refused = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'a.doc', 'input_id': '1' * 32})
    assert 'Expected a PDF, or a text or markdown file in UTF-8' in refused.json()['error']
    for raw, problem in ((b'   \n\n  ', 'The file has no text to read'),
                         (b'%PDF-1.4\nnot a pdf at all', 'The PDF could not be read'),
                         (blank_pdf(), 'its pages need their text recognised first')):
        (root / 'inputs' / ('2' * 32)).write_bytes(raw)
        refused = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'a', 'input_id': '2' * 32})
        assert refused.status_code == 400 and problem in refused.json()['error'], raw
    assert client.post('/api/runs/missing/documents', json={'kind': 'protocol', 'file_name': 'a.md', 'text': 'x'}).status_code == 404


def test_the_cli_and_mcp_upload_list_and_read_documents(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    import httpx
    from canary import cli, command_client
    client, registry, _, dispatch = review_client
    key = adopted(tmp_path, registry)
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=httpx.MockTransport(dispatch), **kwargs))
    source = tmp_path / 'manuscript.md'
    source.write_text(PROTOCOL, encoding='utf-8')
    assert cli.main(['documents', key, '--upload', str(source), '--kind', 'manuscript']) == 0
    stored = json.loads(capsys.readouterr().out)
    assert stored['kind'] == 'manuscript' and stored['file_name'] == 'manuscript.md'
    assert cli.main(['documents', key]) == 0
    assert [d['id'] for d in json.loads(capsys.readouterr().out)['documents']] == [stored['id']]
    assert cli.main(['documents', key, '--read', stored['id']]) == 0
    assert len(json.loads(capsys.readouterr().out)['text']) == 5
    assert cli.main(['documents', key, '--upload', str(source)]) == 1
    assert cli.main(['documents', key, '--kind', 'protocol']) == 1
    tools = mcp_server.tool_catalog(api_contract.document())
    assert tools['canary_author_documents']['tool'].annotations.readOnlyHint
    assert tools['canary_upload_author_document']['path'] == '/api/runs/{key}/documents'
    assert author_documents.KINDS == ('protocol', 'registration', 'manuscript')


def test_pdf_page_markers_are_pages_not_passages(tmp_path, monkeypatch):
    from canary import coverage_sources
    monkeypatch.setattr(coverage_sources, '_pdf_text', lambda raw: ('[PDF page 1]\n\nSearches.\n\n[PDF page 2]\n\nSelection.', 2, ()))
    stored = author_documents.store(tmp_path, 'k', b'%PDF-1.4 text', 'protocol', 'p.pdf')
    assert stored['passages'] == 2
    text = author_documents.read(tmp_path, 'k', stored['id'])['text']
    assert [(p['id'][-5:], p['page'], p['text']) for p in text] == [('p0001', 1, 'Searches.'), ('p0002', 2, 'Selection.')]


def test_an_unreadable_record_is_listed_apart_and_the_others_still_list(tmp_path, review_client):  # noqa: F811
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    good = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'p.md', 'text': PROTOCOL}).json()
    bad = client.post(f'/api/runs/{key}/documents', json={'kind': 'manuscript', 'file_name': 'm.md', 'text': 'Other.'}).json()
    (author_documents._folder(root, key) / bad['id'] / 'document.json').write_text('{"half', encoding='utf-8')
    listed = client.get(f'/api/runs/{key}/documents')
    assert listed.status_code == 200
    contract(listed.json(), 'AuthorDocuments')
    assert [d['id'] for d in listed.json()['documents']] == [good['id']]
    assert listed.json()['unreadable'] == [{'id': bad['id'], 'problem': f"The stored record of {bad['id']} cannot be read; "
                                                                      'upload the same file again to rebuild it'}]
    damaged = client.get(f"/api/runs/{key}/documents/{bad['id']}")
    assert damaged.status_code == 500 and damaged.json()['code'] == 'unreadable_document'
    assert client.post(f"/api/runs/{key}/documents/{bad['id']}/proposals", json={}).status_code == 500
    rebuilt = client.post(f'/api/runs/{key}/documents', json={'kind': 'manuscript', 'file_name': 'm.md', 'text': 'Other.'})
    assert rebuilt.status_code == 201 and rebuilt.json()['id'] == bad['id']
    assert client.get(f'/api/runs/{key}/documents').json()['unreadable'] == []


def test_a_large_input_is_refused_before_it_is_read_and_a_large_text_body_gets_a_size_error(tmp_path, review_client, monkeypatch):  # noqa: F811
    from pathlib import Path
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    (root / 'inputs').mkdir(parents=True, exist_ok=True)
    with (root / 'inputs' / ('3' * 32)).open('wb') as big:
        big.truncate(author_documents.LARGEST + 1)
    monkeypatch.setattr(Path, 'read_bytes', lambda self: (_ for _ in ()).throw(AssertionError('read')))
    refused = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'a.pdf', 'input_id': '3' * 32})
    assert refused.status_code == 400 and 'Expected a document of 1 byte to 20 MiB' in refused.json()['error']
    monkeypatch.undo()
    long = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'a.md', 'text': 'x' * 70000})
    assert long.status_code == 413 and long.json()['code'] == 'document_too_large'


def test_an_archive_carries_the_documents_and_an_import_restores_them(tmp_path, review_client):  # noqa: F811
    import io
    import zipfile
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    stored = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'p.md', 'text': PROTOCOL}).json()
    other = client.post(f'/api/runs/{key}/documents', json={'kind': 'manuscript', 'file_name': 'm.md', 'text': 'Other.'}).json()
    contents = client.get(f'/api/runs/{key}/bundle/archive').raise_for_status().content
    with zipfile.ZipFile(io.BytesIO(contents)) as archive:
        names = set(archive.namelist())
        assert {f"author-documents/{stored['id']}/original", f"author-documents/{stored['id']}/document.json"} <= names
        unpacked = tmp_path / 'unpacked'
        archive.extractall(unpacked)
    (unpacked / 'author-documents' / other['id'] / 'original').write_bytes(b'Tampered.')
    imported = client.post('/api/runs/import', json={'server_path': str(unpacked)})
    assert imported.status_code == 201
    row = imported.json()
    assert row['key'] != key
    assert row['documents_not_kept'] == [f"{other['id']} does not match its record, so it was not kept"]
    restored = client.get(f"/api/runs/{row['key']}/documents/{stored['id']}").json()
    assert restored == client.get(f"/api/runs/{key}/documents/{stored['id']}").json()
    assert [d['id'] for d in client.get(f"/api/runs/{row['key']}/documents").json()['documents']] == [stored['id']]


def test_a_record_with_malformed_passages_is_unreadable_and_an_archived_record_must_be_what_its_bytes_give(tmp_path, review_client):  # noqa: F811
    import io
    import zipfile
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    stored = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'p.md', 'text': PROTOCOL}).json()
    record_path = author_documents._folder(root, key) / stored['id'] / 'document.json'
    record = json.loads(record_path.read_text())
    record_path.write_text(json.dumps(dict(record, text=[{}] * record['passages'])))
    assert [u['id'] for u in client.get(f'/api/runs/{key}/documents').json()['unreadable']] == [stored['id']]
    record_path.write_text(json.dumps(record))
    with zipfile.ZipFile(io.BytesIO(client.get(f'/api/runs/{key}/bundle/archive').content)) as archive:
        archive.extractall(tmp_path / 'unpacked')
    archived = tmp_path / 'unpacked' / 'author-documents' / stored['id'] / 'document.json'
    edited = json.loads(archived.read_text())
    edited['text'][2]['text'] = 'We searched only English reports.'
    archived.write_text(json.dumps(edited))
    row = client.post('/api/runs/import', json={'server_path': str(tmp_path / 'unpacked')}).json()
    assert row['documents_not_kept'] == [f"{stored['id']} does not match its record, so it was not kept"]
    assert client.get(f"/api/runs/{row['key']}/documents").json()['documents'] == []


def test_a_record_must_match_its_original_and_a_bad_archived_record_is_named_not_fatal(tmp_path, review_client):  # noqa: F811
    import io
    import zipfile
    client, registry, root, _ = review_client
    key = adopted(tmp_path, registry)
    stored = client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'p.md', 'text': PROTOCOL}).json()
    folder = author_documents._folder(root, key) / stored['id']
    (folder / 'original').write_bytes(b'Different bytes.')
    assert [u['id'] for u in client.get(f'/api/runs/{key}/documents').json()['unreadable']] == [stored['id']]
    (folder / 'original').unlink()
    assert client.get(f"/api/runs/{key}/documents/{stored['id']}").status_code == 500
    assert client.post(f'/api/runs/{key}/documents', json={'kind': 'protocol', 'file_name': 'p.md', 'text': PROTOCOL}).status_code == 201
    assert client.get(f'/api/runs/{key}/documents').json()['unreadable'] == []
    with zipfile.ZipFile(io.BytesIO(client.get(f'/api/runs/{key}/bundle/archive').content)) as archive:
        archive.extractall(tmp_path / 'unpacked')
    archived = tmp_path / 'unpacked' / 'author-documents' / stored['id'] / 'document.json'
    archived.write_text(json.dumps(dict(json.loads(archived.read_text()), file_name=None)))
    imported = client.post('/api/runs/import', json={'server_path': str(tmp_path / 'unpacked')})
    assert imported.status_code == 201
    assert imported.json()['documents_not_kept'] == [f"{stored['id']} does not match its record, so it was not kept"]
