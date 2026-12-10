"""Synthetic bundle/API/CLI/consumer contracts; no provider inference or real research."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import zipfile

import httpx
import jsonschema
import pytest

from canary import bundle_connectors, cli, coverage_protocol, coverage_runtime, dashboard, research_bundle, research_spec
from canary.claim_freshness import issues as freshness_issues, unknown


DECLARATION = '''version: 1
question: Synthetic fixture question?
retrieval: {target_papers: 1}
audit: {budget_seconds: null}
'''


def seed(workspace, text='Synthetic fixture observation. This is not research evidence.'):
    workspace = Path(workspace)
    for folder in ('papers','texts','passages'):(workspace/folder).mkdir(exist_ok=True)
    for path in ('papers/W1.txt','texts/W1.txt'):(workspace/path).write_bytes(text.encode())
    passages = coverage_runtime.canonical_passages(text, 'W1')
    passage = passages[0]
    (workspace/'passages/W1.jsonl').write_text(
        ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in passages), encoding='utf-8')
    sha=hashlib.sha256(text.encode()).hexdigest()
    reference={'id':'W1','title':'Synthetic source','year':2026,'authors':[], 'url':'https://example.org/synthetic',
               'file':'papers/W1.txt','text_file':'texts/W1.txt','body_sha256':sha,'text_sha256':sha}
    claim={'id':'C1','text':'A synthetic attributed finding.','kind':'reported_finding',
           'uncertainty':{'class':'moderate','score':2,'rationale':'Synthetic scope.'},'freshness':unknown(),
           'evidence_ids':['E1'],'study_result_ids':[]}
    evidence={'id':'E1','passage_ids':[passage['id']],'interpretation':'Synthetic reading.','relation':'qualifies'}
    raw={'executive_summary':[{'text':'Synthetic summary.','claim_ids':['C1']}], 'claims':[claim], 'evidence':[evidence],
        'study_results':[], 'claim_links':[], 'clarification':None, 'contradictions':[],
        'gaps':[{'id':'G1','kind':'missing_data','description':'Synthetic missing comparator.','basis':'Scoped fixture.',
                 'claim_ids':['C1'],'evidence_ids':['E1'],'needed_to_resolve':'A comparator.'}],
        'residue':[{'id':'R1','observation':'A detail worth keeping.','basis':'Scoped fixture.',
                    'claim_ids':['C1'],'evidence_ids':['E1'],'why_it_matters':'Preserve it.','scope_limit':'Synthetic.'}],
        'next_questions':[], 'caveats':['Synthetic fixture only.'], 'scope_note':'Not a scientific run.'}
    payload=dict(raw,references=[reference], evidence=[dict(evidence,verbatims=[passage],reference_ids=['W1'])],
                 question_plan={'question':'Synthetic fixture question?'},independent_audit={'audit_complete':False})
    for name,value in [('investigation.json',raw),('payload.json',payload),('question-plan.json',payload['question_plan']),
                       ('reviewed-papers.json',[]),('run.json',{'kind':'question','question':'Synthetic fixture question?',
                         'execution_mode':'coverage-guided full-paper research','status':'complete','answered':True})]:
        research_bundle.write_json(workspace/name,value)
    return payload


def completed(tmp_path):
    packet=research_spec.compile_research(DECLARATION)
    research_bundle.initialize(tmp_path,packet)
    payload=seed(tmp_path)
    research_bundle.seal(tmp_path)
    return packet,payload


@pytest.mark.parametrize('source',[
    'question: a\nquestion: b', 'question: !!python/object/apply:os.system [echo forbidden]',
    'question: q\napi_key: secret', 'version: true\nquestion: q', 'question: q\nsubagents: true',
    'question: q\nresearch: {effort: low}', 'question: q\naudit: {model: other}',
    'question: q\nretrieval: {corpus: reuse}', 'question: q\nretrieval: {target_papers: false}',
    'question: q\naudit: {correction_seconds: 0}', 'question: q\naudit: {correction_seconds: 86401}',
    'question: q\naudit: {budget_seconds: 0}', 'question: q\nretrieval: {access: abstracts}',
    'question: q\nresearch: {command: shell}', '[]', 'question: null'])
def test_compiler_rejects_ambiguous_unsupported_or_executable_instructions(source):
    with pytest.raises(research_spec.CompileError):research_spec.compile_research(source)


def test_resolved_defaults_and_digest_are_stable_and_explicit():
    a=research_spec.compile_research('question: Q?')
    b=research_spec.compile_mapping(a['resolved'])
    assert a['spec_sha256']==b['spec_sha256']
    assert a['resolved']['research']=={'model':'gpt-6.1-sol','effort':'xhigh'}
    assert a['resolved']['audit']=={'model':'gpt-6.1-sol','effort':'xhigh','budget_seconds':None,'max_correction_rounds':3,'correction_seconds':28800}
    assert a['resolved']['retrieval']['target_papers']==50
    saved = research_spec.compile_research('question: Q?')
    for previous_default in (900, 7200):
        saved['resolved']['audit']['correction_seconds'] = previous_default
        saved['spec_sha256'] = research_spec.digest(saved['resolved'])
        assert research_spec.verify_compiled(saved) == saved
    del saved['resolved']['audit']['correction_seconds']
    saved['spec_sha256'] = research_spec.digest(saved['resolved'])
    assert research_spec.verify_recorded(saved) == saved
    assert research_spec.verify_compiled(saved)['resolved']['audit']['correction_seconds'] == 28800
    a['resolved']['audit']['budget_seconds']=1
    with pytest.raises(research_spec.CompileError):research_spec.verify_compiled(a)


def test_bundle_keeps_exact_inputs_sources_and_portable_archive(tmp_path):
    packet,payload=completed(tmp_path)
    b=research_bundle.read(tmp_path)
    assert b['specification']['source_yaml']==DECLARATION
    assert b['specification']['resolved']==packet['resolved']
    assert b['specification']['engine']['sources']['coverage_runtime.py']
    identifier=b['id']
    research_bundle.seal(tmp_path)
    assert research_bundle.read(tmp_path)['id']==identifier
    archive=io.BytesIO()
    research_bundle.archive(tmp_path,archive)
    with zipfile.ZipFile(archive) as z:
        assert z.read('research.yaml').decode()==DECLARATION
        assert z.read('papers/W1.txt')==z.read('texts/W1.txt')
        for entry in b['artifacts']:
            assert hashlib.sha256(z.read(entry['path'])).hexdigest()==entry['sha256']
    with pytest.raises(ValueError):research_bundle.initialize(tmp_path,packet)
    with pytest.raises(KeyError):research_bundle.artifact(tmp_path,'../outside')
    (tmp_path/'papers/W1.txt').write_text('Changed original')
    with pytest.raises(ValueError,match='changed'):research_bundle.artifact(tmp_path,'papers/W1.txt')


def test_modified_inputs_are_visible_and_cannot_be_silently_replayed(tmp_path):
    completed(tmp_path)
    (tmp_path/'research.yaml').write_text('question: Different?')
    with pytest.raises(ValueError,match='input changed'):research_bundle.read(tmp_path)


def test_resolvent_handoff_satisfies_pinned_consumer_contract_without_losing_finding_types(tmp_path):
    _,payload=completed(tmp_path)
    result=bundle_connectors.export(tmp_path,'resolvent')
    schema=json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.Draft202012Validator(schema,format_checker=jsonschema.FormatChecker()).validate(result)
    assert result['input_method']=='source_material' and result['brief'] is None
    assert result['claims'][0]['uncertainty']=='medium'
    assert result['claims'][0]['class']=='derived_inference'
    assert result['sources'][0]['excerpt']==payload['evidence'][0]['verbatims'][0]['text']
    assert result['method_metadata']['claim_metadata']['c1']['freshness']==unknown()
    assert result['method_metadata']['residue']==payload['residue']
    assert result['method_metadata']['gaps']==payload['gaps']
    assert result['questions']==[] and result['connectors']==[]
    assert result==bundle_connectors.export(tmp_path,'resolvent')
    with pytest.raises(ValueError):bundle_connectors.export(tmp_path,'unimplemented')


def test_resolvent_does_not_assert_independence_to_export_low_uncertainty(tmp_path):
    _,payload=completed(tmp_path)
    payload['claims'][0]['uncertainty']={'class':'low','score':1,'rationale':'Synthetic judgment.'}
    research_bundle.write_json(tmp_path/'payload.json',payload)
    research_bundle.seal(tmp_path)
    result=bundle_connectors.export(tmp_path,'resolvent')
    assert result['claims'][0]['uncertainty']=='medium'
    assert result['evidence'][0]['independent'] is False
    assert result['method_metadata']['claim_metadata']['c1']['uncertainty']==payload['claims'][0]['uncertainty']
    assert 'independent evidence' in result['method_metadata']['uncertainty_policy']


def test_receiver_proof_checks_transported_hashes_and_exact_verbatim(tmp_path):
    from scripts.verify_resolvent_receiver import verify_archive
    completed(tmp_path)
    handoff=bundle_connectors.export(tmp_path,'resolvent')
    archive=io.BytesIO();research_bundle.archive(tmp_path,archive)
    manifest=research_bundle.read(tmp_path)
    assert verify_archive(manifest,archive.getvalue(),handoff)==1
    handoff['sources'][0]['excerpt']='A substituted quotation'
    with pytest.raises(AssertionError):verify_archive(manifest,archive.getvalue(),handoff)


def test_compiled_worker_commits_inputs_before_native_execution_and_keeps_failure(tmp_path,monkeypatch):
    staged=tmp_path/'staged.json'
    packet=research_spec.compile_research(DECLARATION)
    research_bundle.write_json(staged,packet)
    workspace=tmp_path/'new'
    def fail(directory,*args,**kwargs):
        assert (directory/'research.yaml').read_text()==DECLARATION
        assert json.loads((directory/'run.json').read_text())['minimum_papers']==1
        raise RuntimeError('Synthetic stop before inference')
    monkeypatch.setattr(coverage_runtime.shutil,'which',lambda _:sys.executable)
    monkeypatch.setattr(coverage_runtime,'scientific_session',fail)
    with pytest.raises(RuntimeError,match='Synthetic stop'):research_bundle.run_compiled(staged,workspace)
    assert research_bundle.read(workspace)['state']=='finished'
    assert json.loads((workspace/'run.json').read_text())['status']=='failed'
    assert research_bundle.read(workspace)['specification']['resolved']['audit']['budget_seconds'] is None


def test_compiled_cli_releases_the_saved_result_before_packaging(tmp_path, monkeypatch):
    import weakref

    class Result(dict):
        pass

    staged = tmp_path / 'staged.json'
    research_bundle.write_json(staged, research_spec.compile_research(DECLARATION))
    workspace = tmp_path / 'run'
    workspace.mkdir()
    observed = None

    def execute(_question, _workspace, *, on_reserved, **_options):
        nonlocal observed
        on_reserved()
        result = Result()
        observed = weakref.ref(result)
        return result

    def finish(_staged, _workspace, **_options):
        assert observed is not None and observed() is None

    monkeypatch.delenv('RUN_KEY', raising=False)
    monkeypatch.setattr(coverage_runtime, 'run', execute)
    monkeypatch.setattr(research_bundle, 'finish_bundle', finish)
    assert research_bundle.run_compiled(staged, workspace, return_result=False) is None


def test_native_finalization_preserves_unicode_separators_in_saved_passages(tmp_path):
    from canary import correction_runtime
    from test_coverage_evidence_ui import run_dashboard

    staged = tmp_path / 'staged.json'
    workspace = tmp_path / 'run'
    workspace.mkdir()
    packet = research_spec.compile_research(DECLARATION)
    research_bundle.write_json(staged, packet)
    research_bundle.initialize(workspace, packet)
    text = 'Synthetic result café\u2028next line\u2029next paragraph\u0085next observation.'
    sibling = 'A second record from the same source.'
    payload = seed(workspace, text + '\n\n' + sibling)
    source = workspace / 'passages/W1.jsonl'
    before = source.read_bytes()
    assert text.encode() in before
    coverage_runtime.write(workspace/'download-receipts/W1.json', {
        'work_id': 'W1', 'status': 'source_retrieved', 'reference': payload['references'][0]})
    research_bundle.write_json(workspace/'selection.json', {'selected_for_review_ids': ['W1']})
    research_bundle.write_json(workspace/'reviewed-papers.json', [{
        'work_id': 'W1', 'eligibility': 'core', 'passage_ids_read': ['W1-p0001', 'W1-p0002'],
        'substantive_review_note': 'Synthetic review of the saved results.', 'investigated_sections': ['results']}])

    bound = coverage_runtime.bind_payload(workspace)
    assert bound['evidence'][0]['verbatims'][0]['text'].encode() == text.encode()
    research_bundle.finish_bundle(staged, workspace)

    assert [row['text'] for row in coverage_runtime.source(workspace, 'W1', record_read=False)] == [text, sibling]
    assert [row['text'] for row in correction_runtime.source_passages(workspace)] == [text, sibling]
    assert research_bundle.read(workspace)['state'] == 'finished'
    assert source.read_bytes() == before
    view = dashboard.research_bundle(workspace)
    assert view['coverage']['reviewed_papers'] == 1
    evidence, = view['answer']['evidence']
    assert evidence['anchored'] and evidence['quote'].encode() == text.encode()
    assert view['answer']['claims'][0]['id'] == 'C1'
    run_dashboard(tmp_path, view['answer'], r'''
const html=evidenceInspector(graph,graph.evidence[0].id);
assert.ok(html.includes('Synthetic result caf\u00e9\u2028next line\u2029next paragraph\u0085next observation.'));
assert.match(html,/Exact passage from the saved full paper/);
''')


@pytest.fixture
def api(tmp_path,monkeypatch):
    worker=tmp_path/'fixture_worker.py'
    worker.write_text('''from pathlib import Path
import os,json
from canary import research_bundle,coverage_runtime
from test_research_bundle import seed
def fake(question,workspace,**options):
    workspace=Path(workspace)
    assert not workspace.exists()
    workspace.mkdir(parents=True)
    (workspace/'.run-reservation').touch()
    options['on_reserved']()
    resolved=json.loads(Path(os.environ['CANARY_RUN_SPEC']).read_text())['resolved']
    assert options['minimum_papers']==resolved['retrieval']['target_papers']
    assert options.get('audit_seconds') is None and resolved['audit']['budget_seconds'] is None
    return seed(workspace)
coverage_runtime.run=fake
research_bundle.run_compiled(os.environ['CANARY_RUN_SPEC'],os.environ['OUT'])
''')
    real=subprocess.Popen
    calls=[]
    def launch(argv,**kwargs):
        if 'env' not in kwargs: return real(argv, **kwargs)
        calls.append((argv,kwargs['env']))
        kwargs['env']=dict(kwargs['env'],PYTHONPATH=str(Path(__file__).parent)+os.pathsep+str(Path(dashboard.__file__).parents[1]))
        return real([sys.executable,str(worker)],**kwargs)
    monkeypatch.setattr(dashboard.subprocess,'Popen',launch)
    monkeypatch.setattr(dashboard.CodexAuth,'worker_environment',lambda self: {'CODEX_HOME':self.home})
    server=dashboard.make_server(0,registry=tmp_path/'registry.json',root=tmp_path)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',trust_env=False,timeout=10) as client:
        yield server,client,calls
    server.shutdown();server.server_close();thread.join(5)


def wait_bundle(client,key):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        result=client.get(f'/api/runs/{key}/bundle').json()
        if result['bundle']['state']=='finished' and not result['live']:return result
        time.sleep(.05)
    pytest.fail('Synthetic worker did not finish: '+str(result))


def test_api_cli_compile_execute_read_archive_and_repeat_exact_settings(api,tmp_path,capsys):
    server,client,calls=api
    declaration=tmp_path/'input.yaml';declaration.write_text(DECLARATION)
    assert cli.main(['run',str(declaration),'--dry-run','--port',str(server.server_port)])==0
    compiled=json.loads(capsys.readouterr().out)
    assert calls==[] and compiled['resolved']['audit']['budget_seconds'] is None
    assert compiled['resolved']['audit']['correction_seconds'] == 28800
    assert cli.main(['run',str(declaration),'--port',str(server.server_port)])==0
    started=json.loads(capsys.readouterr().out)
    result=wait_bundle(client,started['key'])
    assert result['bundle']['specification']['source_yaml']==DECLARATION
    assert result['research']['answer']['claims'][0]['freshness']['policy']=='unknown'
    assert result['bundle']['retention']['mode']=='bundle_only'
    assert client.get(f"/api/runs/{started['key']}/bundle/artifacts/resolvent.json").status_code==200
    saved=client.get(f"/api/runs/{started['key']}/bundle/archive")
    assert saved.status_code==200 and zipfile.is_zipfile(io.BytesIO(saved.content))
    exported=client.get(f"/api/runs/{started['key']}/exports/resolvent")
    assert exported.status_code==200 and exported.json()['claims'][0]['statement']=='A synthetic attributed finding.'
    for representation in ('compact', 'expanded'):
        assert cli.main(['bundle',started['key'],'--connector','resolvent','--representation',representation,
                         '--port',str(server.server_port)]) == 0
        contribution=json.loads(capsys.readouterr().out)
        assert contribution['claims'] == exported.json()['claims']
        assert ('canary_encoding' in contribution['method_metadata']) == (representation == 'compact')
    repeated=client.post(f"/api/runs/{started['key']}/rerun",json={}).json()
    assert repeated['key']!=started['key']
    second=wait_bundle(client,repeated['key'])
    assert second['bundle']['id']!=result['bundle']['id']
    assert second['bundle']['specification']['resolved']==compiled['resolved']
    assert second['bundle']['specification']['spec_sha256']==started['spec_sha256']
    assert not (Path(repeated['bundle'])/'actual-settings.json').exists()


def test_bad_request_never_spawns_and_legacy_or_corrupt_bundles_keep_their_research(api,tmp_path):
    server,client,calls=api
    assert client.post('/api/runs/compile',json={'yaml':'question: a\nquestion: b'}).status_code==400
    assert client.post('/api/runs',json={'spec':{'question':'q','shell':'bad'}}).status_code==400
    assert calls==[]
    from canary import runs
    legacy=tmp_path/'legacy';legacy.mkdir()
    seed(legacy)
    from canary.coverage_export import export_bundle
    export_bundle(legacy)
    runs.register_start('legacy','Legacy','',bundle=str(legacy),status='done',path=server.RequestHandlerClass.supervisor.registry)
    result=client.get('/api/runs/legacy/bundle').json()
    assert result['bundle']['state']=='legacy_unversioned' and result['research']['answer']['claims']
    research_bundle.initialize(legacy,research_spec.compile_research(DECLARATION))
    research_bundle.seal(legacy)
    (legacy/'research.yaml').write_text('tampered')
    result=client.get('/api/runs/legacy/bundle').json()
    assert result['bundle']['state']=='invalid' and result['research']['answer']['claims']


def test_finding_contract_keeps_residue_without_a_resolution_and_requires_claim_freshness():
    schema=coverage_protocol.investigation_schema()['properties']
    residue=schema['residue']['items']
    assert {'basis','claim_ids','evidence_ids'}<=set(residue['required'])
    assert 'follow_up_test' not in residue['properties'] and 'needed_to_resolve' not in residue['properties']
    assert 'freshness' in schema['claims']['items']['required']
    assert freshness_issues(unknown())==[]
    assert freshness_issues(dict(unknown(),policy='scheduled'))
    assert freshness_issues(dict(unknown(),policy='scheduled',review_after='2026-02-30'))
    assert freshness_issues(dict(unknown(),policy='scheduled',review_after='2026-12-01'))==[]


def test_archive_uses_one_inventory_snapshot_for_many_artifacts(tmp_path, monkeypatch):
    completed(tmp_path)
    for i in range(100):
        (tmp_path/'texts'/f'extra-{i}.txt').write_text('Synthetic artifact '+str(i))
    research_bundle.seal(tmp_path)
    read=research_bundle.read
    snapshots=[]
    def record(workspace):
        snapshots.append(workspace)
        return read(workspace)
    monkeypatch.setattr(research_bundle,'read',record)
    output=io.BytesIO()
    research_bundle.archive(tmp_path,output)
    assert len(snapshots)==1
    with zipfile.ZipFile(output) as z:
        assert z.read('texts/extra-99.txt')==b'Synthetic artifact 99'


def test_connector_rejects_wrong_verbatim_even_inside_an_intact_snapshot(tmp_path):
    completed(tmp_path)
    path=tmp_path/'payload.json'
    value=json.loads(path.read_text())
    value['evidence'][0]['verbatims'][0]['text']='Not the original passage.'
    research_bundle.write_json(path,value)
    research_bundle.seal(tmp_path)
    with pytest.raises(ValueError,match='Verbatim slice mismatch'):
        bundle_connectors.export(tmp_path,'resolvent')


def test_bundle_preserves_auxiliary_research_files_and_unicode_without_credentials(tmp_path):
    packet=research_spec.compile_research('question: How does Δ affect yield?')
    research_bundle.initialize(tmp_path,packet)
    (tmp_path/'analysis').mkdir()
    (tmp_path/'analysis/table.csv').write_bytes('condition,μ\nA,2\n'.encode())
    (tmp_path/'figure.svg').write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    (tmp_path/'auth.json').write_text('{"token":"synthetic-secret"}')
    (tmp_path/'.env').write_text('SYNTHETIC_SECRET=value')
    research_bundle.seal(tmp_path)
    output=io.BytesIO();research_bundle.archive(tmp_path,output)
    with zipfile.ZipFile(output) as z:
        assert 'Δ' in z.read('research.yaml').decode('utf-8')
        assert z.read('analysis/table.csv').decode('utf-8')=='condition,μ\nA,2\n'
        assert 'figure.svg' in z.namelist()
        assert 'auth.json' not in z.namelist() and '.env' not in z.namelist()


def test_long_question_default_names_can_repeat_without_losing_original_scope(api):
    _,client,_=api
    question='A long original researcher question? '*10
    started=client.post('/api/runs',json={'spec':{'question':question}}).json()
    first=wait_bundle(client,started['key'])
    assert first['bundle']['specification']['resolved']['question']==question.strip()
    response=client.post(f"/api/runs/{started['key']}/rerun",json={})
    assert response.status_code==201,response.text
    repeated=response.json()
    second=wait_bundle(client,repeated['key'])
    assert second['bundle']['specification']['spec_sha256']==started['spec_sha256']
    row=client.get('/api/runs/'+repeated['key']).json()
    assert len(row['name'])<=120 and row['name'].endswith(' (rerun)')
    assert client.get(f"/api/runs/{repeated['key']}/exports/resolvent").json()['scope']==question.strip()


@pytest.mark.parametrize('missing',['state','id','created_at','execution','artifacts'])
def test_incomplete_manifest_reports_invalid_without_hiding_findings(api,tmp_path,missing):
    server,client,_=api
    folder=tmp_path/'damaged';folder.mkdir()
    completed(folder)
    from canary.coverage_export import export_bundle
    from canary import runs
    export_bundle(folder);research_bundle.seal(folder)
    manifest=folder/'bundle.json'
    value=json.loads(manifest.read_text());del value[missing]
    research_bundle.write_json(manifest,value)
    runs.register_start('damaged','Damaged','',bundle=str(folder),status='done',path=server.RequestHandlerClass.supervisor.registry)
    response=client.get('/api/runs/damaged/bundle')
    assert response.status_code==200,response.text
    result=response.json()
    assert result['bundle']['state']=='invalid'
    assert result['research']['answer']['claims']
    assert missing in result['bundle']['limitations'][0]


def test_missing_recorded_payload_is_an_explicit_export_error_not_an_empty_contribution(api,tmp_path):
    server,client,_=api
    folder=tmp_path/'missing-payload';folder.mkdir();completed(folder)
    (folder/'payload.json').unlink()
    from canary import runs
    runs.register_start('missing-payload','Missing payload','',bundle=str(folder),status='done',path=server.RequestHandlerClass.supervisor.registry)
    response=client.get('/api/runs/missing-payload/exports/resolvent')
    assert response.status_code==400,response.text
    assert 'Recorded research payload is missing' in response.json()['error']
    assert 'claims' not in response.json()


def test_lost_staged_input_does_not_hide_existing_research(api,tmp_path):
    server,client,_=api
    folder=tmp_path/'lost-input';folder.mkdir();seed(folder)
    from canary import runs
    from canary.coverage_export import export_bundle
    export_bundle(folder)
    runs.register_start('lost-input','Lost input','',bundle=str(folder),status='done',
                        run_spec_path=str(tmp_path/'missing-staged.json'),path=server.RequestHandlerClass.supervisor.registry)
    response=client.get('/api/runs/lost-input/bundle')
    assert response.status_code==200,response.text
    result=response.json()
    assert result['bundle']['state']=='invalid'
    assert result['research']['answer']['claims']


def test_cancelled_partial_audit_cannot_seal_as_complete(tmp_path,monkeypatch):
    monkeypatch.setenv('CANARY_CODEX_EXECUTABLE','synthetic-codex-unused')
    staged=tmp_path/'staged.json';packet=research_spec.compile_research(DECLARATION)
    research_bundle.write_json(staged,packet);workspace=tmp_path/'cancelled-audit'
    marker=tmp_path/'cancel';monkeypatch.setenv('CANARY_CANCEL_MARKER',str(marker))
    monkeypatch.delenv('RUN_KEY',raising=False)
    def native(directory,role,*args,**kwargs):
        if role=='research':
            payload=seed(directory)
            payload['accounting']={'minimum_met':True,'scarcity_statement':None}
            monkeypatch.setattr(coverage_runtime,'bind_payload',lambda _, **kwargs:payload)
            return payload,{}
        marker.touch()
        audit={'audit_complete':False,'claim_checks':[],'limitations':['Partial audit fixture']}
        research_bundle.write_json(directory/'audit.json',audit)
        return audit,{}
    monkeypatch.setattr(coverage_runtime,'scientific_session',native)
    with pytest.raises(coverage_runtime.RunCancelled):
        research_bundle.run_compiled(staged,workspace)
    manifest=research_bundle.read(workspace)
    assert manifest['state']=='finished' and manifest['execution']['status']=='cancelled'
    assert json.loads((workspace/'run.json').read_text())['status']=='cancelled'
    archive=io.BytesIO();research_bundle.archive(workspace,archive)
    assert archive.getbuffer().nbytes>0


def test_unconfirmed_writer_shutdown_preserves_unsealed_work(tmp_path,monkeypatch):
    monkeypatch.setenv('CANARY_CODEX_EXECUTABLE','synthetic-codex-unused')
    staged=tmp_path/'staged.json';research_bundle.write_json(staged,research_spec.compile_research(DECLARATION))
    workspace=tmp_path/'unsealed'
    def failed(*args,**kwargs):raise RuntimeError('Synthetic execution failure')
    def unavailable(*args,**kwargs):raise RuntimeError('API could not confirm execution stopped')
    monkeypatch.setattr(coverage_runtime,'scientific_session',failed)
    monkeypatch.setattr(coverage_runtime,'finish_execution',unavailable)
    with pytest.raises(RuntimeError,match='could not confirm'):
        research_bundle.run_compiled(staged,workspace)
    assert research_bundle.read(workspace)['state']=='running'
    assert (workspace/'run.json').exists() and (workspace/'research.yaml').exists()


@pytest.mark.parametrize('audit', [
    {'model': 'gpt-6-astra', 'effort': 'ultra'},
    {'budget_seconds': 600}, {'budget_seconds': 1}, {'budget_seconds': True},
])
def test_new_submissions_reject_replaced_auditor_and_duration_limits(audit):
    with pytest.raises(research_spec.CompileError):
        research_spec.compile_mapping({'question': 'Q?', 'audit': audit})


def test_crlf_declaration_retains_reads_downloads_and_repeats(api):
    server,client,_=api
    started=client.post('/api/runs',json={'yaml':DECLARATION.replace('\n','\r\n')})
    assert started.status_code==201,started.text
    key=started.json()['key']
    view=wait_bundle(client,key)
    assert view['bundle']['state']=='finished'
    assert client.get(f'/api/runs/{key}/bundle/artifacts/resolvent.json').status_code==200
    archive=client.get(f'/api/runs/{key}/bundle/archive')
    assert archive.status_code==200 and zipfile.is_zipfile(io.BytesIO(archive.content))
    repeated=client.post(f'/api/runs/{key}/rerun',json={})
    assert repeated.status_code==201,repeated.text
    assert wait_bundle(client,repeated.json()['key'])['bundle']['state']=='finished'


def test_historical_staged_settings_remain_readable_and_match_the_response_schema(api,tmp_path):
    from canary import runs
    from test_api_contract import validate_response
    server,client,calls=api
    packet=research_spec.compile_research('question: Historical staged fixture?')
    packet['resolved']['audit']={'model':'gpt-6-astra','effort':'ultra','budget_seconds':600}
    packet['source_yaml']=json.dumps(packet['resolved'])
    packet['spec_sha256']=research_spec.digest(packet['resolved'])
    stage=tmp_path/'historical-stage.json';research_bundle.write_json(stage,packet)
    workspace=tmp_path/'failed-before-manifest';workspace.mkdir()
    registry=server.RequestHandlerClass.supervisor.registry
    runs.upsert({'key':'historical-stage','kind':'question','status':'failed',
                 'bundle':str(workspace),'run_spec_path':str(stage)},registry)
    response=client.get('/api/runs/historical-stage/bundle')
    assert response.status_code==200
    saved=response.json()
    assert saved['bundle']['state']=='staged'
    assert saved['bundle']['specification']['resolved']['audit']==packet['resolved']['audit']
    validate_response(client.get('/openapi.json').json(),'/api/runs/{key}/bundle','get',200,saved)
    assert client.post('/api/runs/historical-stage/rerun',json={}).status_code==400
    assert client.post('/api/runs/compile',json={'spec':packet['resolved']}).status_code==400
    assert calls==[]


@pytest.mark.parametrize('sources', [['clinical_trials_gov'], None, {}, ''])
def test_recorded_optional_sources_cannot_be_silently_omitted(sources):
    packet = research_spec.compile_research('question: Q?')
    packet['source_yaml'] = json.dumps({'question': 'Q?', 'retrieval': {'additional_sources': sources}})
    with pytest.raises(research_spec.CompileError, match='absent from resolved settings'):
        research_spec.verify_recorded(packet)


def test_api_explicit_empty_optional_sources_remain_readable_after_release(api):
    _, client, _ = api
    created = client.post('/api/runs', json={'spec': {'question': 'Synthetic fixture question?',
        'retrieval': {'additional_sources': []}}}).json()
    bundle = wait_bundle(client, created['key'])['bundle']
    assert bundle['retention']['mode'] == 'bundle_only'
    assert client.get('/api/runs/'+created['key']+'/bundle/archive').status_code == 200
    assert client.get('/api/runs/'+created['key']+'/exports/resolvent').status_code == 200


def test_older_request_logs_and_audit_records_download_as_sealed(api, tmp_path):
    _, client, _ = api
    workspace = tmp_path / 'older-review'
    workspace.mkdir()
    completed(workspace)
    address = 'https://publisher.example/paper?signature=synthetic'
    payload = {'references': [{'url': address}]}
    files = {'download-receipts/W1.json': {'url': address, 'reference': payload['references'][0]},
             'openalex-requests.json': [{'url': address}], 'rounds/000/subject.json': payload,
             'payload.json': dict(payload, claim_revisions=[{'payload': payload}])}
    for name, record in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        research_bundle.write_json(path, record)
    manifest = research_bundle.seal(workspace)
    response = client.post('/api/runs/import', json={'server_path': str(workspace)})
    assert response.status_code == 201, response.text
    base = '/api/runs/older-review/bundle'
    with zipfile.ZipFile(io.BytesIO(client.get(base + '/archive').content)) as archive:
        assert archive.read('bundle.json') == (workspace / 'bundle.json').read_bytes()
        for entry in manifest['artifacts']:
            if entry['path'] in files:
                direct = client.get(base + '/artifacts/' + entry['path'])
                assert direct.status_code == 200
                assert direct.content == archive.read(entry['path']) == (workspace / entry['path']).read_bytes()
                assert hashlib.sha256(direct.content).hexdigest() == entry['sha256']


def test_the_stop_signal_waits_while_the_worker_writes_the_cancellation_it_already_saw(monkeypatch):
    import signal
    from canary import processes, research_bundle as runner
    restored = []
    monkeypatch.setattr(signal, 'signal', lambda signum, handler: restored.append((signum, handler)))
    with processes.shielded():
        with processes.shielded():
            assert runner.cancel(signal.SIGTERM, None) is None
        assert processes.is_shielded() and runner.cancel(signal.SIGTERM, None) is None
    assert not processes.is_shielded() and restored == []
    monkeypatch.setattr(runner, '_finalizing', True)
    assert runner.cancel(signal.SIGTERM, None) is None
    monkeypatch.setattr(runner, '_finalizing', False)
    with pytest.raises(processes.RunCancelled):
        runner.cancel(signal.SIGTERM, None)
    assert restored == [(signal.SIGTERM, signal.SIG_IGN)]
    with pytest.raises(RuntimeError), processes.shielded():
        raise RuntimeError('a failed write still ends the shield')
    assert not processes.is_shielded()
