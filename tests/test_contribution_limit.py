"""Verified contributions are delivered intact at and above the file limit."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from canary import (api_contract, audit_validation, bundle_connectors, bundle_encoding, cli, compact_bundle,
                    corrections, coverage_export, coverage_runtime as engine, export_parts, research_bundle,
                    research_spec, runs)
from test_api_contract import api as contract_api, validate_response
from canary.paper_metadata import snapshot
from test_bundle_encoding import earlier_layout
from test_corrections import audit_for, prepared, response
from test_coverage_evidence_ui import run_dashboard
from test_research_bundle import api, seed
from test_verified_exports import finish

WORDS = ('cohort measured outcome baseline treatment control interval variance trial dose response effect '
         'estimate population protocol analysis observed reported adjusted sample').split()


def provider_record(rng, identifier):
    """An OpenAlex-shaped discovery record; synthetic values only."""
    def text(n):
        return ' '.join(rng.choice(WORDS) for _ in range(n))
    def location():
        return {'is_oa': True, 'landing_page_url': f'https://example.org/{identifier}', 'version': 'publishedVersion',
                'source': {'id': f'https://openalex.org/S{rng.randrange(10**9)}', 'display_name': text(5).title(),
                           'issn': ['1234-5678'], 'host_organization_name': text(3).title(), 'type': 'journal'}}
    def topic():
        return {'id': f'https://openalex.org/T{rng.randrange(10**5)}', 'display_name': text(4), 'score': round(rng.random(), 4),
                'subfield': {'display_name': text(2)}, 'field': {'display_name': text(2)}, 'domain': {'display_name': text(2)}}
    return {'id': f'https://openalex.org/{identifier}', 'display_name': text(12).capitalize(), 'doi': None,
            'publication_year': 2020, 'publication_date': '2020-05-17', 'cited_by_count': rng.randrange(300),
            'counts_by_year': [{'year': 2025 - y, 'cited_by_count': rng.randrange(40)} for y in range(8)],
            'fwci': round(rng.random() * 3, 3), 'citation_normalized_percentile': {'value': round(rng.random(), 6),
                'is_in_top_1_percent': False, 'is_in_top_10_percent': False},
            'authorships': [{'author_position': 'middle', 'author': {'id': f'https://openalex.org/A{rng.randrange(10**9)}',
                'display_name': text(2).title()}, 'institutions': [{'id': f'https://openalex.org/I{rng.randrange(10**8)}',
                'display_name': text(4).title(), 'country_code': 'FI', 'type': 'education'}],
                'raw_affiliation_strings': [text(14)]} for _ in range(8)],
            'primary_location': location(), 'best_oa_location': location(), 'locations': [location(), location()],
            'open_access': {'is_oa': True, 'oa_status': 'gold'}, 'type': 'article', 'language': 'en',
            'primary_topic': topic(), 'topics': [topic() for _ in range(3)],
            'keywords': [{'display_name': text(2), 'score': round(rng.random(), 6)} for _ in range(5)],
            'is_retracted': False, 'referenced_works': [f'https://openalex.org/W{rng.randrange(10**10)}' for _ in range(45)],
            'referenced_works_count': 45, 'updated_date': '2026-10-30T05:12:44.123456'}


def corrected_run(workspace, *, retrieved=4, assessed=24, rounds=3):
    """A verified run whose three correction rounds each bound the whole research graph, assessed candidates included."""
    prepared(workspace, rounds, text=f'Synthetic fixture observation, revised in round {rounds}.')
    rng = random.Random(185)
    engine.write(workspace / 'selection.json', {'selected_for_review_ids': ['W1'], 'decisions': [
        {'work_id': f'W{5000 + n}', 'decision': 'exclude', 'evidence_role': 'unknown', 'priority_rank': n + 1,
         'reason': ' '.join(rng.choice(WORDS) for _ in range(30)),
         'supporting_abstract_text': ' '.join(rng.choice(WORDS) for _ in range(300))} for n in range(assessed)]})
    for n in range(retrieved):
        identifier = f'W{100 + n}'
        text = ' '.join(rng.choice(WORDS) for _ in range(120))
        for folder in ('papers', 'texts'):
            (workspace / folder / (identifier + '.txt')).write_text(text)
        sha = hashlib.sha256(text.encode()).hexdigest()
        engine.write(workspace / 'download-receipts' / (identifier + '.json'), {'reference': {
            'id': identifier, 'title': f'Synthetic retrieved source {n}', 'url': f'https://example.org/{identifier}',
            'file': f'papers/{identifier}.txt', 'text_file': f'texts/{identifier}.txt', 'body_sha256': sha, 'text_sha256': sha,
            'paper_metadata': snapshot(provider_record(rng, identifier), '2026-10-30T05:00:00+00:00')}})
    raw = engine.read(workspace / 'investigation.json')
    raw['claims'][0].update(kind='reported_finding', study_result_ids=['S1'])
    raw['evidence'][0]['relation'] = 'supports'
    raw['study_results'] = [{'id': 'S1', 'reference_ids': ['W1'], 'result_type': 'measured',
        'fields': {name: ({'text': 'Synthetic value', 'passage_ids': ['W1-p0001']} if name == 'value' else None)
            for name in ('system', 'intervention', 'comparator', 'conditions', 'endpoint', 'value', 'units', 'sample_size',
                         'reported_uncertainty')}, 'version_or_cohort_note': 'Synthetic cohort only.'}]
    engine.write(workspace / 'investigation.json', raw)
    original = (workspace / 'investigation.json').read_text()
    payload = engine.bind_payload(workspace)
    assert payload['mechanical_audit']['pass'], payload['mechanical_audit']['issues']
    history = [{'round': 0, 'kind': 'research', 'investigation': raw, 'source_json': original, 'payload': payload}]
    for number in range(rounds):
        review = audit_for(payload, 'correction_needed')
        flagged = audit_validation.bind(payload, review)
        history.append({'round': number, 'kind': 'audit', 'raw_audit': review, 'audit': flagged})
        revision = response(payload)
        revision['investigation']['claims'][0]['text'] = f'Synthetic attributed finding, revised in round {number + 1}.'
        proposed, _ = corrections.apply(payload, flagged, revision)
        payload = engine.bind_payload(workspace, investigation=proposed)
        history.append({'round': number + 1, 'kind': 'correction', 'responses': revision['responses'],
                        'investigation': proposed, 'payload': payload})
    review = audit_for(payload)
    bound = audit_validation.bind(payload, review)
    history.append({'round': rounds, 'kind': 'audit', 'raw_audit': review, 'audit': bound})
    final = corrections.finalize(payload, bound, history)
    assert [c['id'] for c in final['claims']] == ['C1']
    engine.write(workspace / 'payload.json', final)
    engine.write(workspace / 'audit.json', bound)
    run = engine.read(workspace / 'run.json')
    run.update(status='complete', answered=True)
    engine.write(workspace / 'run.json', run)
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    return final


def test_verified_run_that_exceeded_the_limit_now_fits_with_record_audit_and_claims_intact(tmp_path, monkeypatch):
    # The run and the 10 MiB destination limit are scaled down together, so the suite keeps
    # its CI time budget; both layouts are compared at the same scale.
    scaled = 200_000
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', scaled)
    workspace = tmp_path / 'large'
    workspace.mkdir()
    final = corrected_run(workspace)
    native = bundle_connectors.resolvent(workspace)
    (workspace / '.run-reservation').touch()
    manifest = compact_bundle.retain(workspace)
    compact = compact_bundle.read(workspace)  # The retained file is the compact export.
    stored = (workspace / compact_bundle.NAME).stat().st_size
    assert manifest['contribution'] == bundle_connectors.contribution(compact) == {
        'bytes': stored, 'limit_bytes': scaled, 'within_limit': True}
    assert manifest['encoding']['version'] == bundle_encoding.VERSION
    expanded = bundle_encoding.expand(compact)
    # Before: version 4 listed complete round records natively and the bundle manifest was reference-packed.
    previous = json.loads(json.dumps(expanded))
    previous['method_metadata'].update(connector_version=4, claim_revisions=final['claim_revisions'])
    assert bundle_connectors.contribution(earlier_layout(previous))['bytes'] > scaled
    schema = json.loads((Path(__file__).parent / 'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker()).validate(compact)
    # The receiver's research-state reader decodes the listed version 1 artifact; the manifest is compressed.
    header = compact['method_metadata']['canary_encoding']
    assert header['version'] == 1 and [a['name'] for a in header['artifacts']] == ['canary-research.json']
    assert compact['method_metadata']['destination_contract_revision'] == bundle_connectors.RESOLVENT_REVISION
    jsonschema.validate(manifest, {'$ref': '#/components/schemas/BundleManifest',
                                   'components': {'schemas': api_contract.schemas()}})
    for field in ('sources', 'evidence', 'claims', 'connectors'):
        assert compact[field] == native[field]
    metadata = compact['method_metadata']
    for field in ('verification', 'independent_audit', 'history_manifest', 'claim_metadata', 'claim_revisions'):
        assert metadata[field] == native['method_metadata'][field]
    assert metadata['verification'] == {k: v for k, v in final['verification'].items() if k != 'audit_basis'}
    assert metadata['independent_audit'] == final['independent_audit']
    assert [c['statement'] for c in compact['claims']] == [c['text'] for c in final['claims']]
    assert compact['claims'][0]['statement'] == 'Synthetic attributed finding, revised in round 3.'
    assert [r.get('payload_sha256') is not None for r in metadata['claim_revisions']] == [
        'payload' in r for r in final['claim_revisions']]
    assert compact_bundle.payload(expanded) == final  # The research artifact keeps every complete round record.
    assert bundle_connectors.export(workspace, 'resolvent') == compact
    correction = research_bundle.revision(workspace, 3, 'correction')
    assert json.loads(correction['content'])['payload'] == final['claim_revisions'][-2]['payload']


@pytest.mark.parametrize('retained', [False, True])
def test_large_verified_export_preserves_original_parts_without_a_whole_file_buffer(
        contract_api, tmp_path, monkeypatch, retained):
    server, client, _ = contract_api
    workspace = tmp_path / 'large-retained'
    workspace.mkdir()
    final, _ = finish(workspace)
    final['fixture_context'] = 'Synthetic Unicode \U0001f4d6'
    engine.write(workspace / 'payload.json', final)
    research_bundle.seal(workspace)
    monkeypatch.setattr(bundle_encoding, 'REFERENCE_PACKING_LIMIT', 1)
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', 10_000)
    if retained:
        (workspace / '.run-reservation').touch()
        compact_bundle.retain(workspace)
        original = (workspace / compact_bundle.NAME).read_bytes()
        assert original.isascii()
    else:
        original = export_parts.file_bytes(bundle_connectors.resolvent(workspace))
    assert json.loads(original)['method_metadata']['verification']['supported_claims'] == 1

    file_bytes = export_parts.file_bytes

    def no_whole_file(value):
        assert 'claims' not in value
        return file_bytes(value)

    monkeypatch.setattr(export_parts, 'file_bytes', no_whole_file)
    runs.register_start('large-retained', 'Synthetic', '', kind='question', bundle=str(workspace),
                        status='done', path=server.RequestHandlerClass.supervisor.registry)
    route = '/api/runs/large-retained/exports/resolvent'
    manifest = client.get(route).raise_for_status().json()
    parts = [client.get(route, params={'part': index}).raise_for_status().json()
             for index in range(1, manifest['part_count'] + 1)]
    assert export_parts.assemble(manifest, parts) == original


def test_retained_contribution_refused_before_is_packed_again_within_the_limit(tmp_path, monkeypatch):
    workspace = tmp_path / 'retained'
    workspace.mkdir()
    final, _ = finish(workspace)
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    # As an earlier Canary retained it: complete round records natively, both artifacts
    # reference-packed, and recorded against the earlier receiver pin.
    earlier = compact_bundle.read(workspace, expanded=True)
    earlier['method_metadata'].update(connector_version=4, claim_revisions=final['claim_revisions'],
                                      destination_contract_revision='7d7e2da29b97814a70b42bd7bf442ee455b3da09')
    earlier = earlier_layout(earlier)
    body = (bundle_encoding.dumps(earlier) + '\n').encode()
    (workspace / compact_bundle.NAME).write_bytes(body)
    (workspace / compact_bundle.CHECKSUM).write_text(hashlib.sha256(body).hexdigest() + '\n')
    assert bundle_connectors.export(workspace, 'resolvent') == earlier  # Within the limit: as recorded.
    again = bundle_encoding.encode(bundle_encoding.expand(earlier))
    size = bundle_connectors.contribution(again)['bytes']
    limit = (size + len(body)) // 2  # The recorded file is over it; packed again, it fits.
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', limit)
    exported = bundle_connectors.export(workspace, 'resolvent')
    assert exported == again and bundle_encoding.header(exported)['compressed']
    assert compact_bundle.manifest(workspace)['contribution'] == {'bytes': size, 'limit_bytes': limit, 'within_limit': True}
    for field in ('sources', 'evidence', 'claims', 'connectors'):
        assert exported[field] == earlier[field]
    for field in ('claim_revisions', 'verification', 'independent_audit', 'destination_contract_revision'):
        assert exported['method_metadata'][field] == earlier['method_metadata'][field]
    assert bundle_encoding.expand(exported) == bundle_encoding.expand(earlier)
    assert (workspace / compact_bundle.NAME).read_bytes() == body  # The retained file is not rewritten.


@pytest.mark.parametrize('retained', [False, True])
def test_multipart_requests_share_one_verified_build_per_revision(contract_api, tmp_path, monkeypatch, retained):
    server, client, _ = contract_api
    workspace = tmp_path / 'multipart-cache'
    workspace.mkdir()
    final, _ = finish(workspace)
    if retained:
        (workspace / '.run-reservation').touch()
        compact_bundle.retain(workspace)
    connector, exporter = next(iter(bundle_connectors.EXPORTERS.items()))
    packed = bundle_connectors.compact(exporter(workspace))
    expected = export_parts.file_bytes(packed)
    limit = len(expected) - 1
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', limit)
    runs.register_start('multipart-cache', 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    url = f'/api/runs/multipart-cache/exports/{connector}'

    builds = []
    compact = bundle_connectors.compact

    def counted_compact(value, expanded=None):
        builds.append(value['id'])
        return compact(value, expanded)

    monkeypatch.setattr(bundle_connectors, 'compact', counted_compact)
    numbers = range(1, export_parts.count(len(expected), limit) + 1)

    def request(query):
        return client.get(url + query).raise_for_status().json()

    with ThreadPoolExecutor() as pool:
        manifest, *parts = pool.map(request, ['', *(f'?part={n}' for n in numbers)])
    assert request('') == manifest
    assert manifest['sha256'] == hashlib.sha256(expected).hexdigest()
    assert export_parts.assemble(manifest, parts) == expected
    assert builds == [packed['id']]

    if retained:
        checked_files = [workspace / compact_bundle.NAME]
    else:
        checked_files = [workspace / 'research.yaml', workspace / 'payload.json',
                         workspace / final['references'][0]['text_file']]
    for path in checked_files:
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        assert client.get(url + '?part=1').status_code == 400
        path.write_bytes(original)
    assert request('') == manifest

    if retained:
        revised = dict(packed, scope=packed['scope'] + ' Revised.')
        body = export_parts.file_bytes(revised)
        (workspace / compact_bundle.NAME).write_bytes(body)
        (workspace / compact_bundle.CHECKSUM).write_text(hashlib.sha256(body).hexdigest() + '\n')
    else:
        revised = research_bundle.read(workspace)
        revised['limitations'].append('Revised bundle notes.')
        research_bundle.write_json(workspace / 'bundle.json', revised)
    revised_manifest = request('')
    assert revised_manifest['sha256'] != manifest['sha256']
    assert request('?part=1') != parts[0]
    assert builds == [packed['id'], packed['id']]


def test_verified_run_reexports_in_parts_at_the_single_file_boundary(contract_api, tmp_path, monkeypatch, capsys):
    server, client, _ = contract_api
    workspace = tmp_path / 'retained-over-limit'
    workspace.mkdir()
    final = corrected_run(workspace)
    runs.register_start('retained-over-limit', 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    root = '/api/runs/retained-over-limit'
    url = root + '/exports/resolvent'
    sealed_size = len(client.get(url).raise_for_status().content) + 1
    with monkeypatch.context() as sealed_run:
        sealed_run.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', sealed_size - 1)
        assert client.get(root + '/bundle').raise_for_status().json()['bundle']['contribution']['part_count'] == 2
        assert client.get(url).raise_for_status().json()['part_count'] == 2
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    saved = (workspace / compact_bundle.NAME).read_bytes()
    digest = (workspace / compact_bundle.CHECKSUM).read_bytes()
    cli_args = ['bundle', 'retained-over-limit', '--connector', 'resolvent', '--port', str(server.server_port)]
    contract = client.get('/openapi.json').raise_for_status().json()
    path = '/api/runs/{key}/exports/{connector}'

    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', len(saved))
    single = client.get(url).raise_for_status()
    assert single.content + b'\n' == saved
    assert cli.main(cli_args) == 0
    assert capsys.readouterr().out.encode('utf-8') == saved
    assert client.get(url, params={'part': 1}).json()['code'] == 'invalid_export_part'

    limit = len(saved) - 1
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', limit)
    response = client.get(url).raise_for_status()
    manifest = response.json()
    validate_response(contract, path, 'get', 200, manifest)
    assert len(response.content) + 1 <= limit
    assert manifest == {'format': export_parts.MANIFEST_FORMAT, 'bytes': len(saved), 'limit_bytes': limit,
                        'part_count': 2, 'sha256': hashlib.sha256(saved).hexdigest()}
    parts = []
    for number in range(1, manifest['part_count'] + 1):
        response = client.get(url, params={'part': number}).raise_for_status()
        assert len(response.content) + 1 <= limit
        parts.append(response.json())
        validate_response(contract, path, 'get', 200, parts[-1])
    reassembled = export_parts.assemble(manifest, parts)
    assert reassembled == saved
    restored = json.loads(reassembled)
    assert compact_bundle.payload(restored) == final
    assert restored['method_metadata']['claim_metadata'] == single.json()['method_metadata']['claim_metadata']
    assert (workspace / compact_bundle.NAME).read_bytes() == saved
    assert (workspace / compact_bundle.CHECKSUM).read_bytes() == digest
    assert cli.main(cli_args + ['--part', '2']) == 0
    assert json.loads(capsys.readouterr().out) == parts[1]

    for query in ('part=0', 'part=3', 'part=', 'part=1&part=2', 'part=1&representation=expanded'):
        response = client.get(url + '?' + query)
        assert response.status_code == 400
        assert response.json()['code'] == 'invalid_export_part'
        validate_response(contract, path, 'get', 400, response.json())
    assert client.get(url, params={'representation': 'expanded'}).json() == bundle_encoding.expand(restored)
    with pytest.raises(ValueError, match='Expected export part 1'):
        export_parts.assemble(manifest, parts[::-1])
    with pytest.raises(ValueError, match='part count or size'):
        export_parts.assemble(manifest, parts[:1])
    with pytest.raises(ValueError, match='part 1 failed'):
        export_parts.assemble(manifest, [dict(parts[0], sha256='0' * 64), parts[1]])
    with pytest.raises(ValueError, match='Reassembled export failed'):
        export_parts.assemble(dict(manifest, sha256='0' * 64), parts)

    result = client.get(root + '/bundle').raise_for_status().json()
    assert result['bundle']['contribution'] == {'bytes': len(saved), 'limit_bytes': limit,
                                               'within_limit': False, 'part_count': 2}
    view = dict(result['research'], compiled_bundle=result['bundle'])
    run_dashboard(tmp_path, view['answer'], """
S.selected='retained-over-limit';
const html=bundleHtml(""" + json.dumps(view) + """);
assert.ok(html.includes('data-qa="export-parts"'));
assert.ok(html.includes('2 parts, each within'));
assert.ok(html.includes('Verify the reassembled file against the SHA-256 in the manifest.'));
assert.ok(html.includes('If verification fails, download a fresh manifest and all parts.'));
assert.ok(html.includes('download="export-manifest.json">Download export manifest'));
assert.ok(html.includes('/exports/resolvent?part=1" download="export-part-1.json"'));
assert.ok(html.includes('/exports/resolvent?part=2" download="export-part-2.json"'));
assert.ok(!html.includes('data-qa="contribution-too-large"'));
""")

    async def read_parts_through_mcp():
        parameters = StdioServerParameters(command=sys.executable,
            args=['-m', 'canary.cli', 'mcp', '--port', str(server.server_port)])
        async with stdio_client(parameters) as (incoming, outgoing):
            async with ClientSession(incoming, outgoing) as session:
                await session.initialize()
                args = {'key': 'retained-over-limit', 'connector': 'resolvent'}
                exported = await session.call_tool('canary_export', args)
                assert not exported.isError and exported.structuredContent == manifest
                numbered = await session.call_tool('canary_export', dict(args, part=2))
                assert not numbered.isError and numbered.structuredContent == parts[1]

    asyncio.run(read_parts_through_mcp())


def test_export_cli_supports_redirected_text_stdout(contract_api, tmp_path):
    server, client, _ = contract_api
    workspace = tmp_path / 'text-output'
    workspace.mkdir()
    finish(workspace)
    runs.register_start('text-output', 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    expected = client.get('/api/runs/text-output/exports/resolvent').raise_for_status().text + '\n'
    stdout = io.StringIO()
    with redirect_stdout(stdout):
        assert cli.main(['bundle', 'text-output', '--connector', 'resolvent', '--port', str(server.server_port)]) == 0
    assert stdout.getvalue() == expected


def test_oversized_verified_export_with_study_accounting_issues(contract_api, tmp_path, capsys):
    server, client, _ = contract_api
    workspace = tmp_path / 'study-accounting'
    workspace.mkdir()
    _, run = prepared(workspace)
    raw = engine.read(workspace / 'investigation.json')
    raw['caveats'] = ['Synthetic scope note. ' + 'x' * 13_100_000]
    engine.write(workspace / 'investigation.json', raw)
    payload = engine.bind_payload(workspace)
    review = audit_for(payload)
    review['findings'] = [{
        'id': 'F1', 'severity': 'material', 'scope': 'study_accounting',
        'description': 'The study table omits a documented shared cohort.',
        'claim_ids': ['C1'], 'reference_ids': ['W1'], 'passage_ids': ['W1-p0001'],
    }]
    audit = audit_validation.bind(payload, review)
    final = corrections.finalize(payload, audit, [])
    engine.record_verified_result(workspace, final, run)
    engine.write(workspace / 'run.json', run)
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    verification = final['verification']
    assert verification['version'] == 1 and verification['study_accounting_issues']
    assert run['status'] == 'partial' and not final['claims']
    assert [row['claim']['id'] for row in final['withheld_claims']] == ['C1']

    key = 'study-accounting'
    connector = next(iter(bundle_connectors.EXPORTERS))
    runs.register_start(key, 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    root = f'/api/runs/{key}'
    url = f'{root}/exports/{connector}'
    sealed = client.get(url).raise_for_status().json()
    assert 13_100_000 < sealed['bytes'] < 13_200_000
    assert sealed['part_count'] == 2

    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    saved = (workspace / compact_bundle.NAME).read_bytes()
    checksum = (workspace / compact_bundle.CHECKSUM).read_bytes()
    manifest = client.get(url).raise_for_status().json()
    assert 13_100_000 < manifest['bytes'] < 13_200_000
    assert manifest['part_count'] == 2
    responses = [client.get(url, params={'part': n}).raise_for_status() for n in (1, 2)]
    assert all(len(response.content) + 1 <= manifest['limit_bytes'] for response in responses)
    restored = export_parts.assemble(manifest, [response.json() for response in responses])
    assert restored == saved
    export = json.loads(restored)
    assert compact_bundle.payload(export) == final
    metadata = export['method_metadata']
    assert metadata['withheld_claims'][0]['claim']['uncertainty'] == raw['claims'][0]['uncertainty']
    assert metadata['verification']['study_accounting_issues'] == verification['study_accounting_issues']
    assert 'version' not in metadata['verification']
    assert (workspace / compact_bundle.NAME).read_bytes() == saved
    assert (workspace / compact_bundle.CHECKSUM).read_bytes() == checksum

    assert cli.main(['bundle', key, '--connector', connector, '--port', str(server.server_port)]) == 0
    assert json.loads(capsys.readouterr().out) == manifest
    result = client.get(root + '/bundle').raise_for_status().json()
    assert result['bundle']['contribution']['part_count'] == 2
    view = {'compiled_bundle': result['bundle'], 'answer': {'verification': result['research']['answer']['verification']}}
    run_dashboard(tmp_path, view, """
S.selected='study-accounting';
const html=bundleHtml(graph);
assert.ok(html.includes('download="export-manifest.json"'));
assert.ok(html.includes('download="export-part-2.json"'));
assert.ok(html.includes('Admission held for study accounting'));
assert.ok(html.includes('Study table: material audit finding F1'));
""")


def test_single_file_verifier_explains_a_multipart_export(contract_api, tmp_path, monkeypatch, capsys):
    from scripts import verify_resolvent_receiver as verifier
    server, client, _ = contract_api
    workspace = tmp_path / 'multipart'
    workspace.mkdir()
    finish(workspace)
    runs.register_start('multipart', 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    url = '/api/runs/multipart/exports/resolvent'
    limit = len(client.get(url).raise_for_status().content)
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', limit)
    manifest = client.get(url).raise_for_status().json()
    assert manifest['part_count'] == 2

    receiver = tmp_path / 'receiver'
    receiver.mkdir()
    output = tmp_path / 'output'
    monkeypatch.setattr(verifier.subprocess, 'check_output',
                        lambda *args, **kwargs: bundle_connectors.RESOLVENT_REVISION)
    monkeypatch.setattr(sys, 'argv', ['verify_resolvent_receiver.py', '--api', f'http://127.0.0.1:{server.server_port}',
        '--run', 'multipart', '--receiver', str(receiver), '--decisions', str(tmp_path / 'decisions.json'),
        '--output', str(output)])
    with pytest.raises(SystemExit) as stopped:
        verifier.main()
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert 'requires one file' in error
    assert f"{manifest['bytes']:,} bytes in {manifest['part_count']} parts" in error
    assert f'{limit:,} bytes' in error
    assert 'Download the manifest and numbered parts' in error
    assert not output.exists()
    assert not list(receiver.iterdir())


@pytest.mark.parametrize('number', [True, 1.0])
def test_export_assembler_requires_integer_part_numbers(number):
    body = b'x' * 250
    limit = 200
    count = export_parts.count(len(body), limit)
    manifest = export_parts.manifest(body, {'bytes': len(body), 'limit_bytes': limit, 'part_count': count})
    parts = [export_parts.part(body, limit, n) for n in range(1, count + 1)]
    parts[0]['part'] = number
    with pytest.raises(ValueError, match='Expected export part 1 in order'):
        export_parts.assemble(manifest, parts)


def test_export_part_files_fit_the_actual_limit_with_envelope_overhead():
    limit = bundle_connectors.CONTRIBUTION_LIMIT_BYTES
    value = {'method_metadata': {'verification': {'version': 1}}, 'fixture': ''}
    overhead = len(export_parts.file_bytes(value))
    value['fixture'] = 'x' * (limit - overhead)
    assert bundle_connectors.contribution(value) == {'bytes': limit, 'limit_bytes': limit, 'within_limit': True}
    value['fixture'] += 'é'
    body = export_parts.file_bytes(value)
    size = bundle_connectors.contribution(value, size=len(body))
    assert size == {'bytes': limit + 2, 'limit_bytes': limit, 'within_limit': False, 'part_count': 2}
    manifest = export_parts.manifest(body, size)
    parts = [export_parts.part(body, limit, number) for number in (1, 2)]
    assert len(export_parts.file_bytes(manifest)) <= limit
    assert all(len(export_parts.file_bytes(part)) <= limit for part in parts)
    assert export_parts.assemble(manifest, parts) == body


def test_legacy_contribution_that_cannot_fit_is_refused_and_the_run_says_so(api, tmp_path, monkeypatch, capsys):
    server, client, _ = api
    workspace = tmp_path / 'refused'
    workspace.mkdir()
    research_bundle.initialize(workspace, research_spec.compile_mapping({'question': 'Synthetic legacy fixture?'}))
    seed(workspace)
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    runs.register_start('refused', 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    size = (workspace / compact_bundle.NAME).stat().st_size
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', size - 1)
    refused = client.get('/api/runs/refused/exports/resolvent')
    assert refused.status_code == 422
    body = refused.json()
    assert body['code'] == 'contribution_too_large' and body['bytes'] == size and body['limit_bytes'] == size - 1
    assert 'Nothing was exported' in body['error']
    contract = client.get('/openapi.json').json()
    schema = contract['paths']['/api/runs/{key}/exports/{connector}']['get']['responses']['422']['content']['application/json']['schema']
    jsonschema.validate(body, dict(schema, components=contract['components']))
    bundle = client.get('/api/runs/refused/bundle').json()['bundle']
    assert bundle['contribution'] == {'bytes': size, 'limit_bytes': size - 1, 'within_limit': False}
    assert client.get('/api/runs/refused/exports/resolvent?representation=expanded').status_code == 200
    assert client.get('/api/runs/refused/bundle/archive').status_code == 200
    assert cli.main(['bundle', 'refused', '--connector', 'resolvent', '--port', str(server.server_port)]) == 1
    assert 'Nothing was exported' in capsys.readouterr().err
    view = compact_bundle.projection(workspace)
    view['compiled_bundle'] = bundle
    run_dashboard(tmp_path, view['answer'], """
S.selected='refused';
const html=bundleHtml(""" + json.dumps(view) + """);
assert.match(html,/data-qa="contribution-too-large"/);
assert.match(html,/Canary does not export it/);
assert.match(html,/href="\\/api\\/runs\\/refused\\/bundle\\/archive"/);
assert.match(html,/Download retained bundle archive/);
assert.doesNotMatch(html,/Resolvent handoff/);
const fits=Object.assign({}, """ + json.dumps(view) + """, {compiled_bundle:Object.assign({}, """ + json.dumps(bundle) + """,
  {contribution:{bytes:4210000,limit_bytes:10485760,within_limit:true}})});
assert.match(bundleHtml(fits),/Resolvent contribution · 4.21 MB of the 10.49 MB \\(10 MiB\\) file limit/);
assert.match(bundleHtml(fits),/Download research bundle/);
assert.ok(bundleHtml(fits).includes("Download full bundle (ZIP)"));
""")


RECEIVER = os.environ.get('CANARY_RESOLVENT_RECEIVER')


@pytest.mark.skipif(not RECEIVER, reason='Set CANARY_RESOLVENT_RECEIVER to a Resolvent clone containing the pinned revision')
def test_pinned_receiver_admits_a_contribution_between_2_and_10_mib(api, tmp_path):
    """The actual receiving path: research reader, dry run, apply, closure compiler and idempotent retry."""
    from scripts.verify_resolvent_receiver import verify
    server, _, _ = api
    workspace = tmp_path / 'receiving'
    workspace.mkdir()
    corrected_run(workspace, assessed=1000, rounds=1)  # Its research artifact stays within the reader's 32 MiB.
    (workspace / '.run-reservation').touch()
    size = compact_bundle.retain(workspace)['contribution']['bytes']
    assert 2 * 1024 * 1024 < size <= bundle_connectors.CONTRIBUTION_LIMIT_BYTES == 10 * 1024 * 1024
    runs.register_start('receiving', 'Fixture', '', kind='question', bundle=str(workspace), status='done',
                        path=server.RequestHandlerClass.supervisor.registry)
    receiver = tmp_path / 'receiver'
    subprocess.run(['git', 'clone', '--quiet', '--no-checkout', RECEIVER, str(receiver)], check=True)
    subprocess.run(['git', 'checkout', '--quiet', bundle_connectors.RESOLVENT_REVISION], cwd=receiver, check=True)
    claims = [c['id'] for c in compact_bundle.read(workspace)['claims']]
    decisions = tmp_path / 'decisions.json'
    decisions.write_text(json.dumps({
        'claims': {c: {'action': 'accept', 'reason': 'Synthetic receiving proof; not a scientific review.'} for c in claims},
        'connection_review': {c: {'considered_claim_ids': [], 'outcome': 'deferred',
                                  'reason': 'The disposable receiver holds no other claims.'} for c in claims},
        'follow_up_gaps': ['Synthetic receiving proof: relationships to other claims were not assessed.']}))
    report = verify(f'http://127.0.0.1:{server.server_port}', 'receiving', receiver, decisions, tmp_path / 'receipt')
    assert report['receiver_revision'] == report['recorded_contract_revision'] == bundle_connectors.RESOLVENT_REVISION
    assert report['handoff_bytes'] == size
    assert report['research_artifact_read_by_receiver']['readable'] is True
    assert [d['disposition'] for d in report['dispositions']] == ['created'] * len(claims)
