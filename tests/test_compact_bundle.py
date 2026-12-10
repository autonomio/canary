"""Source-free output must retain provenance and remain usable through the API."""
import copy
import hashlib
import io
import json
from pathlib import Path
import zipfile

import jsonschema
import pytest

from canary import bundle_connectors, bundle_encoding, compact_bundle, coverage_export, dashboard, research_bundle, research_tools, review_history, runs
from test_research_bundle import completed, api, wait_bundle
from test_coverage_evidence_ui import run_dashboard


def prepared(path):
    _, payload = completed(path)
    (path/'.run-reservation').touch()
    coverage_export.export_bundle(path)
    research_bundle.seal(path)
    return payload


def test_release_retains_exact_findings_and_standalone_consumer_contract(tmp_path):
    original = prepared(tmp_path)
    before = bundle_connectors.resolvent(tmp_path)
    manifest = compact_bundle.retain(tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {compact_bundle.NAME, compact_bundle.CHECKSUM, review_history.NAME,
                                                     compact_bundle.INPUTS, compact_bundle.INPUTS_CHECKSUM}
    after = bundle_connectors.resolvent(tmp_path)
    for field in ('sources','claims','evidence'):
        assert after[field] == before[field]
    for field in ('gaps','residue','claim_metadata','independent_audit'):
        assert after['method_metadata'][field] == before['method_metadata'][field]
    schema = json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker()).validate(after)
    assert compact_bundle.payload(after) == original
    assert manifest['retention']['source_bytes_retained'] is False
    assert manifest['encoding']['format'] == 'canary.references'
    assert manifest['encoding']['stored_bytes'] < manifest['encoding']['expanded_bytes']
    original_manifest = json.loads(before['result']['artifacts'][0]['content'])
    assert manifest['specification'] == original_manifest['specification']
    assert manifest['id'] == before['method_metadata']['bundle_id']
    assert [a['path'] for a in manifest['artifacts']] == ['resolvent.json']
    data = research_bundle.artifact(tmp_path, 'resolvent.json').read_bytes()
    assert hashlib.sha256(data).hexdigest() == manifest['artifacts'][0]['sha256']
    archive = io.BytesIO(); research_bundle.archive(tmp_path, archive)
    with zipfile.ZipFile(archive) as zipped:
        assert set(zipped.namelist()) == {'bundle.json','resolvent.json', compact_bundle.CHECKSUM,
                                        review_history.NAME, 'review-decisions.json', 'methods-appendix.json',
                                        compact_bundle.INPUTS, compact_bundle.INPUTS_CHECKSUM}
    assert compact_bundle.retain(tmp_path) == manifest


def test_a_released_run_keeps_what_its_evaluation_scores(tmp_path):
    from canary import evaluation_extraction, evaluation_results, evaluation_screening
    _, payload = completed(tmp_path)
    (tmp_path/'candidates.jsonl').write_text(json.dumps({'id': 'W1', 'doi': 'https://doi.org/10.1/a'}) + '\n' + json.dumps({'id': 'W7', 'doi': None}) + '\n')
    (tmp_path/'research-receipt.json').write_text(json.dumps({'cli_version': '0.9.1', 'model': 'gpt-6.1-sol', 'reasoning_effort': 'xhigh', 'exit_code': 0}))
    (tmp_path/'research-prompt.txt').write_text('Question')
    (tmp_path/'reviewed-papers.json').write_text(json.dumps([{'work_id': 'W1'}]))
    (tmp_path/'.run-reservation').touch()
    coverage_export.export_bundle(tmp_path)
    research_bundle.seal(tmp_path)
    screening, extraction = evaluation_screening.run_record(tmp_path), evaluation_extraction.run_results(tmp_path)
    research, read = evaluation_results.configuration(tmp_path), evaluation_extraction.papers_read(tmp_path)
    assert 'w1' in read
    assert [r['id'] for r in screening['retrieved']] == ['W1', 'W7'] and extraction == evaluation_extraction.run_results(tmp_path)
    compact_bundle.retain(tmp_path)
    assert not (tmp_path/'candidates.jsonl').exists() and not (tmp_path/'answer.json').exists()
    assert evaluation_screening.run_record(tmp_path) == screening
    assert evaluation_extraction.run_results(tmp_path) == extraction
    assert evaluation_extraction.papers_read(tmp_path) == read
    assert evaluation_results.configuration(tmp_path) == research
    assert (tmp_path/compact_bundle.INPUTS).is_file()
    assert 'evaluation_inputs' not in compact_bundle.read(tmp_path)['method_metadata']
    assert 'evaluation_inputs' not in bundle_connectors.resolvent(tmp_path)['method_metadata']
    scored = (screening, extraction, read, research)
    archive = io.BytesIO()
    research_bundle.archive(tmp_path, archive)
    copy_ = tmp_path.parent / 'unpacked'
    with zipfile.ZipFile(archive) as zipped:
        assert {compact_bundle.INPUTS, compact_bundle.INPUTS_CHECKSUM} <= set(zipped.namelist())
        zipped.extractall(copy_)
    assert (evaluation_screening.run_record(copy_), evaluation_extraction.run_results(copy_),
            evaluation_extraction.papers_read(copy_), evaluation_results.configuration(copy_)) == scored
    legacy = tmp_path.parent / 'legacy'
    legacy.mkdir()
    for name in (compact_bundle.NAME, compact_bundle.CHECKSUM):
        (legacy/name).write_bytes((tmp_path/name).read_bytes())
    contribution = json.loads((legacy/compact_bundle.NAME).read_bytes())
    contribution['method_metadata']['evaluation_inputs'] = json.loads((tmp_path/compact_bundle.INPUTS).read_bytes())
    body = (bundle_encoding.dumps(contribution) + '\n').encode()
    (legacy/compact_bundle.NAME).write_bytes(body)
    (legacy/compact_bundle.CHECKSUM).write_text(hashlib.sha256(body).hexdigest() + '\n')
    assert (evaluation_screening.run_record(legacy), evaluation_extraction.run_results(legacy),
            evaluation_extraction.papers_read(legacy), evaluation_results.configuration(legacy)) == scored
    (tmp_path/compact_bundle.INPUTS).write_text('{}')
    with pytest.raises(ValueError, match='evaluation inputs changed'):
        compact_bundle.evaluation_input(tmp_path, 'screening')


def test_a_run_released_without_its_retrieved_records_is_refused_for_scoring(tmp_path):
    from canary import evaluation_extraction, evaluation_results, evaluation_screening
    prepared(tmp_path)
    (tmp_path/'paper-selection.json').unlink()
    research_bundle.seal(tmp_path)
    compact_bundle.retain(tmp_path)
    with pytest.raises(ValueError, match='without its retrieved records'):
        evaluation_screening.run_record(tmp_path)
    with pytest.raises(ValueError, match='without its research settings'):
        evaluation_results.configuration(tmp_path)
    with pytest.raises(ValueError, match='without the papers it read'):
        evaluation_extraction.papers_read(tmp_path)


def test_retained_ui_and_agent_sources_expose_exact_excerpts_without_full_paper_claim(tmp_path):
    original = prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    view = dashboard.research_bundle(tmp_path)
    assert view['answer']['claims'][0]['text'] == original['claims'][0]['text']
    assert view['answer']['claims'][0]['freshness'] == original['claims'][0]['freshness']
    assert original['claims'][0]['text'] in view['synthesis_md']
    assert compact_bundle.LIMITATION in view['synthesis_md']
    assert not (tmp_path/'answer.md').exists()
    paragraph = view['answer']['passages'][0]
    context = dashboard.source_context(tmp_path, 'W1', paragraph['id'], scope='paper')
    assert context['paragraphs'][0]['text'] == original['evidence'][0]['verbatims'][0]['text']
    assert context['scope'] == 'excerpts' and context['text_complete'] is False
    assert not context['offset_verified'] and context['local_file_url'] is None
    assert context['original_url'] == 'https://example.org/synthetic'
    assert 'original bytes are not stored' in context['warning']
    row = {'bundle': str(tmp_path), 'status': 'answered'}
    sources = research_tools.execute(row, 'source', {'reference_id':'W1'}, tmp_path)
    assert sources[0]['text'] == paragraph['text'] and not sources[0]['source_bytes_retained']
    catalog = research_tools.execute(row, 'catalog', {}, tmp_path)
    assert catalog[0]['id'] == 'W1' and catalog[0]['source_bytes_retained'] is False
    assert 'body_sha256' not in catalog[0] and compact_bundle.payload(compact_bundle.read(tmp_path, expanded=True))['references'][0]['body_sha256']
    with pytest.raises(ValueError):
        research_tools.execute(row, 'source', {'reference_id':'W1','limit':-1}, tmp_path)


def test_bad_evidence_cannot_release_working_materials(tmp_path):
    prepared(tmp_path)
    path = tmp_path/'payload.json'
    raw = json.loads(path.read_text()); raw['evidence'][0]['verbatims'][0]['text'] = 'Substituted words'
    research_bundle.write_json(path, raw); research_bundle.seal(tmp_path)
    with pytest.raises(ValueError, match='Verbatim slice mismatch'):
        compact_bundle.retain(tmp_path)
    assert (tmp_path/'papers/W1.txt').is_file() and not compact_bundle.exists(tmp_path)


def test_release_never_follows_working_directory_symlinks_and_detects_corruption(tmp_path):
    workspace = tmp_path/'workspace'; workspace.mkdir(); prepared(workspace)
    outside = tmp_path/'outside'; outside.mkdir(); (outside/'keep').write_text('Preserved')
    (workspace/'linked').symlink_to(outside, target_is_directory=True)
    compact_bundle.retain(workspace)
    assert (outside/'keep').read_text() == 'Preserved'
    (workspace/'resolvent.json').write_text('{}')
    with pytest.raises(ValueError, match='changed since completion'):
        research_bundle.read(workspace)


def test_old_plain_compact_bundles_reexport_smaller_without_rewriting_history(tmp_path):
    prepared(tmp_path);compact_bundle.retain(tmp_path)
    plain = compact_bundle.read(tmp_path, expanded=True)
    body = (json.dumps(plain, ensure_ascii=False, separators=(',', ':'))+'\n').encode()
    (tmp_path/compact_bundle.NAME).write_bytes(body)
    checksum = hashlib.sha256(body).hexdigest()+'\n'
    (tmp_path/compact_bundle.CHECKSUM).write_text(checksum)
    old_manifest = compact_bundle.manifest(tmp_path)
    assert 'encoding' not in old_manifest
    result = bundle_connectors.export(tmp_path, 'resolvent')
    assert bundle_encoding.header(result) is not None
    assert bundle_encoding.expand(result) == plain
    assert compact_bundle.projection(tmp_path)['answer'] == plain['method_metadata']['canary_view']['answer']
    assert (tmp_path/compact_bundle.NAME).read_bytes() == body
    assert (tmp_path/compact_bundle.CHECKSUM).read_text() == checksum


def test_manifest_sizes_include_context_added_by_a_consumer(tmp_path):
    prepared(tmp_path);compact_bundle.retain(tmp_path)
    value = compact_bundle.read(tmp_path)
    value['method_metadata']['consumer_context'] = {'note': 'Synthetic consumer addition. '*20}
    body = (bundle_encoding.dumps(value)+'\n').encode()
    (tmp_path/compact_bundle.NAME).write_bytes(body)
    (tmp_path/compact_bundle.CHECKSUM).write_text(hashlib.sha256(body).hexdigest()+'\n')
    manifest = compact_bundle.manifest(tmp_path)
    assert manifest['encoding']['stored_bytes'] == len(body)
    assert manifest['encoding']['expanded_bytes'] == len(bundle_encoding.dumps(bundle_encoding.expand(value)).encode())


def test_api_default_releases_only_the_new_request_and_keeps_operational_metrics(api, tmp_path):
    server, client, _ = api
    historical = tmp_path/'historical'; historical.mkdir(); prepared(historical)
    protected = (historical/'papers/W1.txt').read_bytes()
    created = client.post('/api/runs', json={'spec':{'question':'Synthetic fixture question?'}}).json()
    result = wait_bundle(client, created['key'])
    assert result['bundle']['retention']['mode'] == 'bundle_only'
    row = client.get('/api/runs/'+created['key']).json()
    assert row['retention']['mode'] == 'bundle_only' and row['answered']
    assert client.get('/api/log').json()['runs'][0]['answered']
    assert client.get('/api/runs/'+created['key']+'/research').json()['research']['answer']['claims']
    response = client.get('/api/runs/'+created['key']+'/exports/resolvent')
    body = response.json()
    assert bundle_encoding.header(body)['format'] == 'canary.references'
    assert response.content == bundle_encoding.dumps(body).encode('utf-8')
    expanded = client.get('/api/runs/'+created['key']+'/exports/resolvent?representation=expanded').json()
    assert expanded == bundle_encoding.expand(body)
    assert expanded['method_metadata']['canary_view']['answer']['claims']
    assert client.get('/api/runs/'+created['key']+'/exports/resolvent?representation=invalid').status_code == 400
    assert client.get('/api/runs/'+created['key']+'/sources/W1/context?scope=paper').json()['scope']=='excerpts'
    assert client.get('/api/runs/'+created['key']+'/sources/W1/file').status_code==404
    assert (historical/'papers/W1.txt').read_bytes() == protected
    supervisor = server.RequestHandlerClass.supervisor
    assert not (supervisor.root/'run-inputs'/(created['key']+'.json')).exists()


def test_compact_archive_can_be_imported_and_discovered_without_any_paper_files(tmp_path):
    from canary import footprint
    source = tmp_path/'source'; source.mkdir(); prepared(source)
    compact_bundle.retain(source)
    archive = io.BytesIO(); research_bundle.archive(source, archive)
    destination = tmp_path/'data/container-out/copied'; destination.mkdir(parents=True)
    with zipfile.ZipFile(archive) as zipped:
        zipped.extractall(destination)
    assert research_bundle.read(destination)['retention']['mode']=='bundle_only'
    root, registry = tmp_path/'data', tmp_path/'data/runs/registry.json'
    result = footprint.refresh(root, registry)
    assert not result['last_scan']['errors']
    assert result['registered_runs']==1
    row = runs.load(registry)[0]
    assert row['retention']['mode']=='bundle_only'
    assert row['bundle']==str(destination.resolve())
    assert dashboard.research_bundle(destination)['answer']['claims']


def test_frontend_labels_retention_and_does_not_present_excerpts_as_complete_paper(tmp_path):
    prepared(tmp_path); compact_bundle.retain(tmp_path)
    view = compact_bundle.projection(tmp_path)
    view['compiled_bundle'] = research_bundle.read(tmp_path)
    run_dashboard(tmp_path, view['answer'], """
S.selected='synthetic';
const data=""" + json.dumps(view) + """;
assert.match(bundleHtml(data),/Bundle only; full papers released/);
const archive = 'href="/api/runs/synthetic/bundle/archive" download="research-bundle.zip">';
const json = 'href="/api/runs/synthetic/exports/resolvent" download="research-bundle.json">Download research bundle';
const handoff = 'href="/api/runs/synthetic/exports/resolvent" download="resolvent-submission.json">Resolvent handoff';
const fits = bundleHtml(data);
const checklist = prismaLink(data, S.selected).match(/href="([^"]+)" target="_blank" rel="noopener">PRISMA</)[1];
for (const query of ['', '?theme=light']) {
  const target = new URL(checklist, 'http://localhost/' + query + '#research/synthetic/overview');
  assert.equal(target.hash, '#research/synthetic/prisma');
  assert.equal(target.search, query);
}
assert.ok(fits.includes(json));
assert.ok(fits.includes(archive + 'Download full bundle (ZIP)'));
assert.ok(fits.indexOf(json) < fits.indexOf(archive));
assert.ok(!fits.includes(handoff));
data.compiled_bundle.contribution.within_limit = false;
const refused = bundleHtml(data);
assert.ok(refused.includes(archive + 'Download retained bundle archive'));
assert.equal(refused.split(archive).length, 2);
assert.ok(!refused.includes(json));
assert.ok(!refused.includes(handoff));
data.compiled_bundle.contribution.within_limit = true;
const full = bundleHtml({...data, compiled_bundle:{...data.compiled_bundle, retention:null}});
assert.ok(full.includes(archive + 'Download bundle'));
assert.equal(full.split(archive).length, 2);
assert.ok(full.includes(handoff));
assert.match(bundleHtml(data),/Lossless bundle/);
assert.match(bundleHtml(data),/findings and exact excerpts unchanged/);
assert.match(bundleHtml(data),/Resolvent contribution · [0-9.]+ MB of the 10.49 MB \\(10 MiB\\) file limit/);
assert.match(bundleHtml(data),/representation=expanded/);
const state={sourceId:'W1',scope:'paper'};
S.sourceContexts={[contextKey('W1',undefined,'paper')]:{scope:'excerpts',paragraphs:[],text_available:true}};
const html=sourceInspector(graph,state);
assert.match(html,/Retained verbatim/);
assert.doesNotMatch(html,/Complete paper/);
assert.doesNotMatch(html,/Read complete paper/);
assert.match(html,/Read retained excerpts/);
""")


@pytest.mark.parametrize('action',['context','file'])
def test_inflight_source_context_crossing_release_returns_exact_retained_excerpts(api,tmp_path,monkeypatch,action):
    server,client,_=api
    workspace=tmp_path/'context-race';workspace.mkdir();original=prepared(workspace)
    registry=server.RequestHandlerClass.supervisor.registry
    runs.register_start('context-race','Fixture','',kind='question',bundle=str(workspace),status='done',path=registry)
    paragraph=dashboard.research_bundle(workspace)['answer']['passages'][0]
    resolve=dashboard.source_artifacts;released=False
    def cutover(*args,**kwargs):
        nonlocal released
        result=resolve(*args,**kwargs)
        if not released:
            released=True
            compact_bundle.retain(workspace)
        return result
    monkeypatch.setattr(dashboard,'source_artifacts',cutover)
    response=client.get('/api/runs/context-race/sources/W1/'+action,params={'scope':'paper','paragraph_id':paragraph['id']})
    if action=='file':
        assert response.status_code==404
        return
    assert response.status_code==200,response.text
    result=response.json()
    assert result['scope']=='excerpts' and result['text_complete'] is False
    assert result['local_file_url'] is None and result['offset_verified'] is False
    assert result['paragraphs'][0]['text']==original['evidence'][0]['verbatims'][0]['text']
    assert 'not stored locally' in result['warning']


def test_open_original_stream_survives_release_before_http_headers(api,tmp_path,monkeypatch):
    server,client,_=api
    workspace=tmp_path/'file-race';workspace.mkdir();prepared(workspace)
    registry=server.RequestHandlerClass.supervisor.registry
    runs.register_start('file-race','Fixture','',kind='question',bundle=str(workspace),status='done',path=registry)
    _,source,_,_=dashboard.source_artifacts(workspace,'W1')
    expected=source.read_bytes();open_file=Path.open;released=False
    def cutover(path,*args,**kwargs):
        nonlocal released
        stream=open_file(path,*args,**kwargs)
        if path==source and (args[0] if args else kwargs.get('mode'))=='rb' and not released:
            released=True
            compact_bundle.retain(workspace)
        return stream
    monkeypatch.setattr(Path,'open',cutover)
    response=client.get('/api/runs/file-race/sources/W1/file')
    assert response.status_code==200 and response.content==expected
    assert compact_bundle.exists(workspace)
    assert client.get('/api/runs/file-race/sources/W1/file').status_code==404


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_historical_astra_bundle_is_readable_but_cannot_execute_old_settings(tmp_path, newline):
    from canary import research_spec
    prepared(tmp_path)
    spec=json.loads((tmp_path/'run-spec.json').read_text())
    spec['audit']={'model':'gpt-6-astra','effort':'ultra','budget_seconds':600}
    (tmp_path/'research.yaml').write_text(json.dumps(spec,indent=2).replace('\n',newline))
    research_bundle.write_json(tmp_path/'run-spec.json',spec)
    report=json.loads((tmp_path/'compile-report.json').read_text())
    report['spec_sha256']=research_spec.digest(spec)
    research_bundle.write_json(tmp_path/'compile-report.json',report)
    research_bundle.seal(tmp_path)
    compact_bundle.retain(tmp_path)
    historical=research_bundle.read(tmp_path)
    from canary import api_contract
    jsonschema.validate(historical,{'$ref':'#/components/schemas/BundleManifest',
        'components':{'schemas':api_contract.schemas()}})
    recorded=historical['specification']
    assert recorded['resolved']['audit']==spec['audit']
    with pytest.raises(research_spec.CompileError):research_spec.verify_compiled(recorded)

    contribution=compact_bundle.read(tmp_path,expanded=True)
    artifact=next(a for a in contribution['result']['artifacts'] if a['name']=='canary-bundle.json')
    manifest=json.loads(artifact['content'])
    manifest['specification']['source_yaml']='question: substituted'
    artifact['content']=json.dumps(manifest,ensure_ascii=False)
    body=(bundle_encoding.dumps(bundle_encoding.encode(contribution))+'\n').encode()
    (tmp_path/compact_bundle.NAME).write_bytes(body)
    (tmp_path/compact_bundle.CHECKSUM).write_text(hashlib.sha256(body).hexdigest()+'\n')
    with pytest.raises(ValueError,match='disagrees with resolved settings'):research_bundle.read(tmp_path)


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_explicit_empty_optional_sources_survive_release_and_archive(tmp_path, newline):
    from canary import research_spec
    from test_research_bundle import seed
    packet = research_spec.compile_research(('question: Synthetic fixture question?\n'
        'retrieval: {target_papers: 1, additional_sources: []}\n').replace('\n', newline))
    research_bundle.initialize(tmp_path, packet)
    seed(tmp_path)
    (tmp_path/'.run-reservation').touch()
    coverage_export.export_bundle(tmp_path)
    research_bundle.seal(tmp_path)
    retained = compact_bundle.retain(tmp_path)
    assert research_bundle.read(tmp_path) == retained
    assert research_spec.verify_compiled(retained['specification'])['resolved'] == packet['resolved']
    assert bundle_connectors.export(tmp_path, 'resolvent')['claims']
    archive = io.BytesIO()
    research_bundle.archive(tmp_path, archive)
    with zipfile.ZipFile(archive) as zipped:
        assert json.loads(zipped.read('bundle.json'))['specification']['source_yaml'] == packet['source_yaml'].replace('\r\n', '\n')


@pytest.mark.parametrize('failure', ['manifest', 'checksum'])
def test_retention_validation_failure_preserves_sources_and_allows_retry(tmp_path, monkeypatch, failure):
    prepared(tmp_path)
    originals = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    file_hash = research_bundle.file_hash

    def invalid(_workspace, _result):
        raise ValueError('Synthetic manifest validation failure')

    def corrupt(path):
        if path == tmp_path / compact_bundle.NAME:
            path.write_bytes(b'Synthetic corruption after commit')
        return file_hash(path)

    with monkeypatch.context() as patch:
        if failure == 'manifest':
            patch.setattr(compact_bundle, '_manifest', invalid)
            message = 'Synthetic manifest validation failure'
        else:
            patch.setattr(research_bundle, 'file_hash', corrupt)
            message = 'Retained research bundle changed since completion'
        with pytest.raises(ValueError, match=message):
            compact_bundle.retain(tmp_path)
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == originals
    assert not compact_bundle.exists(tmp_path)
    assert compact_bundle.retain(tmp_path) == compact_bundle.manifest(tmp_path)


def test_frontend_explains_source_release_validation(tmp_path):
    prepared(tmp_path)
    view = dashboard.research_bundle(tmp_path)
    view['compiled_bundle'] = research_bundle.read(tmp_path)
    run_dashboard(tmp_path, view['answer'], """
S.selected='synthetic';
assert.match(bundleHtml(""" + json.dumps(view) + """),/Working sources are released only after the saved bundle passes integrity and input checks/);
""")



def test_verification_failure_never_releases_full_working_sources(tmp_path):
    prepared(tmp_path)
    run=json.loads((tmp_path/'run.json').read_text())
    run['verification_failure']='Synthetic provider connection failure'
    research_bundle.write_json(tmp_path/'run.json',run)
    research_bundle.seal(tmp_path)
    with pytest.raises(ValueError,match='working sources must remain available'):
        compact_bundle.retain(tmp_path)
    assert (tmp_path/'papers/W1.txt').is_file()
    assert not compact_bundle.exists(tmp_path)


def test_methods_and_receipts_survive_release_and_import(tmp_path):
    from canary import methods
    workspace = tmp_path / 'working'
    workspace.mkdir()
    prepared(workspace)
    (workspace / 'research-prompt.txt').write_text('Check the measurements.')
    (workspace / 'research-receipt.json').write_text(json.dumps(dict(model='m', reasoning_effort='high', cli_version='1')))
    research_bundle.seal(workspace)
    original = methods.report(dashboard.research_bundle(workspace), workspace)
    manifest = compact_bundle.retain(workspace)
    checksum = (workspace / compact_bundle.CHECKSUM).read_text().strip()
    store = tmp_path / 'service'
    review_history.import_history(workspace, store)
    assert review_history.retained_methods(workspace, manifest['id'], checksum, store) == original
    assert 'Check the measurements.' not in json.dumps(original)
    assert hashlib.sha256(b'Check the measurements.').hexdigest() in json.dumps(original)
    assert not (workspace / 'research-prompt.txt').exists()
    archive = io.BytesIO()
    research_bundle.archive(workspace, archive, review_store=store)
    with zipfile.ZipFile(archive) as saved:
        assert json.loads(saved.read('methods-appendix.json')) == methods.with_history(copy.deepcopy(original), [])


def test_compaction_accepts_non_string_full_paper_notes(tmp_path):
    prepared(tmp_path)
    path = tmp_path / 'paper-selection.json'
    ledger = json.loads(path.read_text())
    ledger['reviewed_papers'] = [dict(work_id='W1', eligibility=['eligible'],
                                      substantive_review_note={'reason': 'Measured directly'})]
    research_bundle.write_json(path, ledger)
    research_bundle.seal(tmp_path)
    manifest = compact_bundle.retain(tmp_path)
    checksum = (tmp_path / compact_bundle.CHECKSUM).read_text().strip()
    appendix = review_history.retained_methods(tmp_path, manifest['id'], checksum, None)
    entry, = [item for section in appendix['sections'] for item in section['entries']
              if item['label'] == 'W1 · full-paper review']
    assert 'eligible' in entry['text'] and 'Measured directly' in entry['text']


def test_methods_endpoint_reads_an_older_review_without_session_records(tmp_path, monkeypatch):
    from types import SimpleNamespace
    prepared(tmp_path)
    manifest = compact_bundle.retain(tmp_path)
    (tmp_path / review_history.NAME).unlink()
    row = {'bundle': str(tmp_path), 'key': 'older'}
    monkeypatch.setattr(runs, 'get', lambda key, registry: row)
    handler = object.__new__(dashboard.Handler)
    handler.supervisor = SimpleNamespace(root=tmp_path.parent, registry=None)
    handler.path = '/api/runs/older/prisma/methods'
    sent = []
    handler._send = lambda *response: sent.append(response)
    handler.do_GET()
    status, report = sent[0]
    assert status == 200
    assert report['sections'][0]['entries'][0]['label'] == 'Older bundle'
    assert manifest['id']


@pytest.mark.parametrize('change', ["UPDATE methods SET sha256='damaged'", 'DELETE FROM methods'])
def test_resumed_cleanup_keeps_working_files_if_the_appendix_is_damaged(tmp_path, monkeypatch, change):
    import sqlite3
    prepared(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(compact_bundle, '_release', lambda workspace, retained: None)
        compact_bundle.retain(tmp_path)
    with sqlite3.connect(tmp_path / review_history.NAME) as db:
        db.execute(change)
    with pytest.raises(review_history.ReviewStorageError, match='methods appendix'):
        compact_bundle.retain(tmp_path)
    assert (tmp_path / 'papers/W1.txt').is_file()
