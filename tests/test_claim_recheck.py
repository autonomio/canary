"""Portable audit intake and source-bound recheck through the researcher API."""
import asyncio
import hashlib
import io
import json
import shutil
import sys
import time
from zipfile import ZipFile

import jsonschema
import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from canary import audit_validation, cli, compact_bundle, corrections, coverage_export
from canary import coverage_runtime as engine, coverage_sources, research_bundle
from test_corrections import ScriptedAudit, ScriptedExecution, audit_for, prepared
from test_research_bundle import api


def exported(path, compact=False, separate_sources=False):
    path.mkdir()
    _, manifest = prepared(path, rounds=0)
    original = engine.read(path / 'investigation.json')
    original['claims'].extend(dict(original['claims'][0], id=f'C{n}',
        text=f'Frozen synthetic statement {n}.') for n in range(2, 6))
    original['evidence'].append(dict(original['evidence'][0], id='E2', premise_claim_ids=['C5']))
    original['claims'][2]['evidence_ids'] = ['E2']
    if separate_sources:
        for n in range(1, 5):
            source_id = f'W{n}'
            raw = paper(n)
            canonical, *_ = engine._extract(raw, 'application/xml', {})
            if n == 4:
                canonical += '\nThe historical converter produced different canonical text.'
            body_file, text_file = f'papers/{source_id}.xml', f'texts/{source_id}.txt'
            (path / body_file).write_bytes(raw)
            (path / text_file).write_bytes(canonical.encode())
            passages = engine.canonical_passages(canonical, source_id)
            (path / f'passages/{source_id}.jsonl').write_text(
                ''.join(json.dumps(p) + '\n' for p in passages), encoding='utf-8')
            engine.write(path / f'download-receipts/{source_id}.json', {'reference': {
                'id': source_id, 'title': f'Synthetic source {n}', 'url': f'https://example.org/{n}',
                'file': body_file, 'text_file': text_file, 'content_kind': 'application/xml',
                'body_sha256': hashlib.sha256(raw).hexdigest(),
                'text_sha256': hashlib.sha256(canonical.encode()).hexdigest()}})
            evidence_id = f'SOURCE{n}'
            original['evidence'].append(dict(original['evidence'][0], id=evidence_id, passage_ids=[passages[0]['id']]))
            original['claims'][n - 1]['evidence_ids'] = [evidence_id]
        engine.write(path / 'selection.json', {'selected_for_review_ids': [f'W{n}' for n in range(1, 5)]})
        reviewed = engine.read(path / 'reviewed-papers.json')[0]
        engine.write(path / 'reviewed-papers.json', [
            dict(reviewed, work_id=f'W{n}', passage_ids_read=[f'W{n}-p0001']) for n in range(1, 5)])
    engine.write(path / 'investigation.json', original)
    subject = engine.bind_payload(path)
    audit = audit_validation.bind(subject, audit_for(subject, 'correction_needed'))
    final = corrections.finalize(subject, audit, [])
    engine.write(path / 'payload.json', final)
    manifest.update(status='complete', answered=False)
    engine.write(path / 'run.json', manifest)
    coverage_export.export_bundle(path)
    research_bundle.seal(path)
    if compact:
        (path / '.run-reservation').touch()
        compact_bundle.retain(path)
    archive = io.BytesIO()
    research_bundle.archive(path, archive)
    return final, archive.getvalue()


def paper(n):
    return f'<article><body><p>Synthetic source {n}.</p></body></article>'.encode()


def supported(claim_id, passage_id):
    return {'claim_id': claim_id, 'verdict': 'supported', 'reason': 'Exact synthetic statement.',
            'passage_ids': [passage_id], 'narrower_statement': None, 'uncertainty': 'low',
            'required_premise_ids': []}


def submit(client, data, selection):
    upload = client.post('/api/inputs', content=data, headers={'Content-Type': 'application/octet-stream'})
    assert upload.status_code == 201
    return client.post('/api/rechecks', json={'input_id': upload.json()['id'], 'claim_ids': selection})


def settled(client, key):
    for _ in range(200):
        response = client.get('/api/rechecks/' + key)
        assert response.status_code == 200
        receipt = response.json()
        if receipt['status'] != 'pending':
            return receipt
        time.sleep(0.02)
    raise AssertionError('The synthetic recheck did not settle')


def verify_contract(client, schema, value):
    document = client.get('/openapi.json').json()
    jsonschema.validate(value, {'$ref': '#/components/schemas/' + schema, 'components': document['components']})


def test_portable_recheck_keeps_claims_bound_to_original_archive(api, tmp_path, monkeypatch, capsys):
    server, client, _ = api
    workspace = tmp_path / 'finished'
    final, data = exported(workspace)
    shutil.rmtree(workspace)
    audited = []

    def synthetic_audit(work, role, model, effort, prompt, shape, **options):
        assert role == 'audit' and options['network'] is False
        assert options.get('audit_timeout') is None
        original = engine.read(work / 'recheck.json')
        assert 'Do not search' in prompt
        assert original['scope']['question'] == 'Synthetic fixture question?'
        assert [row['claim']['id'] for row in original['claims']] == ['C1', 'C2', 'C3', 'C4']
        for row in original['claims']:
            source = row['sources'][0]
            text = (work / source['verified_files']['text']).read_text()
            assert text[source['start']:source['end']] == source['excerpt']
        assert original['claims'][2]['excluded_premise_ids'] == ['C5']
        audited.append(original)
        checked = supported('C1', 'W1-p0001')
        return {'checks': [checked,
            dict(checked, claim_id='C2', verdict='materially_narrower', narrower_statement='Narrow fixture scope.',
                 uncertainty='moderate'),
            dict(checked, claim_id='C3', verdict='premise_dependent', required_premise_ids=['C5'],
                 uncertainty='high'),
            dict(checked, claim_id='C4', passage_ids=['outside-the-archive']),
            None]}, {'model': model, 'reasoning_effort': effort, 'exit_code': 0}

    monkeypatch.setattr(engine, 'scientific_session', synthetic_audit)
    archive = tmp_path / 'portable.zip'
    archive.write_bytes(data)
    assert cli.main(['recheck', 'start', str(archive), 'C1', 'C2', 'C3', 'C4', 'unknown',
                     '--port', str(server.server_port)]) == 0
    started = json.loads(capsys.readouterr().out)
    verify_contract(client, 'RecheckStarted', started)
    receipt = settled(client, started['id'])
    assert receipt['status'] == 'complete', receipt
    verify_contract(client, 'RecheckReceipt', receipt)
    assert receipt['snapshot']['archive_sha256'] == hashlib.sha256(data).hexdigest()
    assert receipt['claims'][0]['sources'][0]['material'] == 'archive'
    assert [row['verdict'] for row in receipt['claims']] == [
        'supported', 'materially_narrower', 'premise_dependent', 'unassessed', 'unassessed']
    assert [row['uncertainty'] for row in receipt['claims']] == ['low', 'moderate', 'high', None, None]
    assert receipt['claims'][0]['original']['claim'] == final['withheld_claims'][0]['claim']
    assert receipt['claims'][0]['original']['last_check'] == final['withheld_claims'][0]['final_check']
    assert receipt['claims'][0]['original']['statement_sha256'] == audit_validation.statement_hash(
        final['withheld_claims'][0]['claim'])
    assert receipt['claims'][1]['narrower_statement'] == 'Narrow fixture scope.'
    assert receipt['claims'][2]['required_premise_ids'] == ['C5']
    assert receipt['claims'][3]['passage_ids'] == []
    assert receipt['claims'][4]['original'] is None
    assert len(audited) == 1
    assert cli.main(['recheck', 'show', started['id'], '--port', str(server.server_port)]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert cli.main(['recheck', 'show', started['id'], '--contribution', '--port', str(server.server_port)]) == 0
    contribution = json.loads(capsys.readouterr().out)
    assert [claim['statement'] for claim in contribution['claims']] == [receipt['claims'][0]['original']['claim']['text']]

    monkeypatch.undo()  # The research fixture replaces Popen for its worker.

    async def agent():
        params = StdioServerParameters(command=sys.executable,
            args=['-m', 'canary', 'mcp', '--port', str(server.server_port)])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            response = await session.call_tool('canary_claim_recheck', {'id': started['id']})
            assert not response.isError and response.structuredContent == receipt
            response = await session.call_tool('canary_claim_recheck_contribution', {'id': started['id']})
            assert not response.isError and response.structuredContent == contribution

    asyncio.run(agent())


def test_portable_export_reacquires_each_source_and_exports_only_supported_claims(api, tmp_path, monkeypatch):
    _, client, _ = api
    workspace = tmp_path / 'compact'
    _, compact_archive = exported(workspace, compact=True, separate_sources=True)
    data = (workspace / compact_bundle.NAME).read_bytes()
    shutil.rmtree(workspace)
    requests, audited = [], []
    download = coverage_sources.public_work_download

    def public_fixture(request):
        requests.append(request.url.path)
        name = request.url.path
        if name == '/3':
            return httpx.Response(404)
        return httpx.Response(200, content=paper(20 if name == '/2' else int(name[1:])))

    def fetch(work, transport, resolver, **options):
        return download(work, httpx.MockTransport(public_fixture),
                        lambda *a, **k: [(None, None, None, None, ('93.184.216.34', 443))], **options)

    def synthetic_audit(work, role, model, effort, prompt, shape, **options):
        frozen = engine.read(work / 'recheck.json')
        assert options['network'] is False
        assert [row['claim']['id'] for row in frozen['claims']] in (['C1', 'C5'], ['C1'])
        source, = frozen['claims'][0]['sources']
        assert (work / source['verified_files']['original']).read_bytes() == paper(1)
        canonical = (work / source['verified_files']['text']).read_text()
        assert canonical[source['start']:source['end']] == source['excerpt']
        assert len(list((work / 'sources').iterdir())) == 2
        audited.append(frozen)
        return {'checks': [supported('C1', 'W1-p0001'), supported('C2', 'W2-p0001'),
            dict(supported('C5', 'W1-p0001'), verdict='not_supported', reason='The source does not support C5.')]}, {}

    monkeypatch.setattr(coverage_sources, 'public_work_download', fetch)
    monkeypatch.setattr(engine, 'scientific_session', synthetic_audit)
    started = submit(client, data, ['C1', 'C2', 'C3', 'C4', 'C5'])
    assert started.status_code == 202
    key = started.json()['id']
    receipt = settled(client, key)
    assert receipt['status'] == 'complete', receipt
    verify_contract(client, 'RecheckReceipt', receipt)
    assert receipt['snapshot']['input_kind'] == 'export'
    assert receipt['snapshot']['input_sha256'] == hashlib.sha256(data).hexdigest()
    assert sorted(requests) == ['/1', '/2', '/3', '/4']
    assert len(audited) == 1
    assert [claim['verdict'] for claim in receipt['claims']] == ['supported'] + ['unassessed'] * 3 + ['not_supported']
    good, changed, unreachable, wrong_text, shared = [claim['sources'][0] for claim in receipt['claims']]
    assert good['status'] == 'verified' and good['material'] == 'reacquired'
    assert changed['reason'] == 'Original body SHA-256 mismatch.'
    assert 'no available' in unreachable['reason']
    assert wrong_text['reason'] == 'Canonical text SHA-256 mismatch.'
    assert shared == good
    response = client.get('/api/rechecks/' + key + '/contribution')
    assert response.status_code == 200
    contribution = response.json()
    verify_contract(client, 'RecheckContribution', contribution)
    claim, = contribution['claims']
    assert claim['statement'] == receipt['claims'][0]['original']['claim']['text']
    metadata = contribution['method_metadata']
    assert metadata['claim_metadata'][claim['id']]['original_claim_id'] == 'C1'
    assert metadata['claim_metadata'][claim['id']]['claim_snapshot_sha256'] == receipt['claims'][0]['original']['claim_snapshot_sha256']
    assert metadata['verification']['snapshot'] == receipt['snapshot']
    assert metadata['verification']['checks'] == receipt['claims']
    from canary import claim_recheck
    receipt['claims'][0]['reason'] = 'See /Users/alice/private.pdf'
    with pytest.raises(ValueError, match='local path'):
        claim_recheck.contribution(receipt)

    archived = submit(client, compact_archive, ['C1'])
    assert settled(client, archived.json()['id'])['claims'][0]['verdict'] == 'supported'


@pytest.mark.parametrize('completed', [True, False], ids=['verified-completion', 'uncommitted-response'])
def test_recheck_keeps_completed_check_when_audit_exits_and_changes_another_source(api, tmp_path, monkeypatch, completed):
    _, client, _ = api
    _, data = exported(tmp_path / 'full', separate_sources=True)
    scientific_session = engine.scientific_session

    def finish(session, prompt):
        work = session.output.parent
        frozen = engine.read(work / 'recheck.json')
        source = frozen['claims'][1]['sources'][0]
        (work / source['verified_files']['text']).write_text('Changed during the session.')
        response = {'checks': [supported('C1', 'W1-p0001'), supported('C2', 'W2-p0001')]}
        relative = engine.protocol.verification_output('audit', None)
        saved = work / relative
        engine.write(saved, response)
        if completed:
            engine.write(session.output, {'file': relative.as_posix(),
                'sha256': hashlib.sha256(saved.read_bytes()).hexdigest()})

    def incomplete_audit(*args, **kwargs):
        return scientific_session(*args, **dict(kwargs, execution=ScriptedExecution(1, ())))

    monkeypatch.setattr(ScriptedAudit, 'start', finish)
    monkeypatch.setattr(engine, 'scientific_session', incomplete_audit)
    started = submit(client, data, ['C1', 'C2'])
    assert started.status_code == 202
    receipt = settled(client, started.json()['id'])
    assert receipt['status'] == 'complete', receipt
    verify_contract(client, 'RecheckReceipt', receipt)
    good, changed = receipt['claims']
    assert good['verdict'] == ('supported' if completed else 'unassessed')
    assert changed['verdict'] == 'unassessed' and 'protected input' in changed['reason']
    assert changed['sources'][0]['status'] == 'unavailable'
    assert receipt['audit']['exit_code'] == 1
    assert receipt['audit']['changed_inputs'] == ['sources/2.txt']


def test_recheck_excludes_tampered_archive_source_and_requires_explicit_selection(api, tmp_path, monkeypatch):
    _, client, _ = api
    _, original = exported(tmp_path / 'full', separate_sources=True)
    modified = io.BytesIO()
    with ZipFile(io.BytesIO(original)) as src, ZipFile(modified, 'w') as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == 'texts/W2.txt':
                data = b'?' + data[1:]
            dst.writestr(name, data)
    assert submit(client, original, []).status_code == 400
    def audit(work, *args, **kwargs):
        assert [row['claim']['id'] for row in engine.read(work / 'recheck.json')['claims']] == ['C1']
        return {'checks': [supported('C1', 'W1-p0001')]}, {}

    monkeypatch.setattr(engine, 'scientific_session', audit)
    started = submit(client, modified.getvalue(), ['C1', 'C2'])
    receipt = settled(client, started.json()['id'])
    assert receipt['status'] == 'complete'
    good, tampered = receipt['claims']
    assert good['verdict'] == 'supported'
    assert tampered['verdict'] == 'unassessed'
    assert 'SHA-256 mismatch' in tampered['sources'][0]['reason']
