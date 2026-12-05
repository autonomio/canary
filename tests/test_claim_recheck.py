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
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from canary import audit_validation, cli, compact_bundle, corrections, coverage_export
from canary import coverage_runtime as engine, research_bundle
from test_corrections import audit_for, prepared
from test_research_bundle import api


def exported(path, compact=False):
    path.mkdir()
    _, manifest = prepared(path, rounds=0)
    original = engine.read(path / 'investigation.json')
    original['claims'].extend(dict(original['claims'][0], id=f'C{n}',
        text=f'Frozen synthetic statement {n}.') for n in range(2, 6))
    original['evidence'].append(dict(original['evidence'][0], id='E2', premise_claim_ids=['C5']))
    original['claims'][2]['evidence_ids'] = ['E2']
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
        checked = {'claim_id': 'C1', 'verdict': 'supported', 'reason': 'Exact synthetic statement.',
                   'passage_ids': ['W1-p0001'], 'narrower_statement': None, 'uncertainty': 'low',
                   'required_premise_ids': []}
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

    monkeypatch.undo()  # The research fixture replaces Popen for its worker.

    async def agent():
        params = StdioServerParameters(command=sys.executable,
            args=['-m', 'canary', 'mcp', '--port', str(server.server_port)])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            response = await session.call_tool('canary_claim_recheck', {'id': started['id']})
            assert not response.isError and response.structuredContent == receipt

    asyncio.run(agent())


def test_compact_recheck_keeps_missing_sources_unassessed(api, tmp_path, monkeypatch):
    _, client, _ = api
    workspace = tmp_path / 'compact'
    _, data = exported(workspace, compact=True)
    shutil.rmtree(workspace)

    def unexpected(*args, **kwargs):
        raise AssertionError('An unavailable corpus must not reach the auditor')

    monkeypatch.setattr(engine, 'scientific_session', unexpected)
    started = submit(client, data, ['C1'])
    assert started.status_code == 202
    receipt = settled(client, started.json()['id'])
    assert receipt['status'] == 'complete', receipt
    verify_contract(client, 'RecheckReceipt', receipt)
    claim, = receipt['claims']
    assert claim['verdict'] == 'unassessed'
    source, = claim['sources']
    assert source['status'] == 'unavailable'
    assert source['text_file'] == 'texts/W1.txt'
    assert source['excerpt'] and source['text_sha256']
    assert 'audit' not in receipt


def test_recheck_rejects_tampered_archive_and_requires_explicit_selection(api, tmp_path):
    _, client, _ = api
    _, original = exported(tmp_path / 'full')
    modified = io.BytesIO()
    with ZipFile(io.BytesIO(original)) as src, ZipFile(modified, 'w') as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == 'texts/W1.txt':
                data = b'?' + data[1:]
            dst.writestr(name, data)
    assert submit(client, original, []).status_code == 400
    started = submit(client, modified.getvalue(), ['C1'])
    receipt = settled(client, started.json()['id'])
    assert receipt['status'] == 'rejected'
    assert receipt['claims'] == []
    assert 'hash mismatch' in receipt['error']
