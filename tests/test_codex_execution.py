"""Exercise actual stdio/HTTP routing and failure isolation without model calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time

import httpx
import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from canary import api_contract, cli, codex_auth, codex_execution, coverage_export, coverage_runtime as engine, dashboard, processes, runs
from test_coverage_evidence_ui import run_dashboard


FAKE = r'''#!/usr/bin/env python3
import hashlib,json,os,pathlib,sqlite3,subprocess,sys,threading,time
home=pathlib.Path(os.environ['CODEX_HOME']);home.mkdir(exist_ok=True)
if '--version' in sys.argv:
 print('codex-fixture 0.162.0');raise SystemExit()
lock=threading.RLock();threads={};count=0

def send(message):
 with lock: print(json.dumps(message),flush=True)

def log(method,params):
 with lock:
  with (home/'calls.jsonl').open('a') as f:f.write(json.dumps({'method':method,'params':params})+'\n')

def persist(tid):
 t=threads[tid];rollout=home/(tid+'.jsonl')
 rows=[]
 for n in range(1,t.get('turns',1)+1):
  turn_id='turn-'+tid+'-'+str(n)
  rows.extend([{'type':'turn_context','payload':{'turn_id':turn_id,'model':t['model'],'effort':t['effort']}}, {'type':'token_usage_record','payload':{'thread_id':tid,'turn_id':turn_id,'response_id':'response-'+tid+'-'+str(n),'usage':{'input_tokens':100,'cached_input_tokens':80,'cache_write_input_tokens':0,'output_tokens':20,'reasoning_output_tokens':10,'total_tokens':120}}}])
 if t.get('error'):rows.append({'type':'event_msg','payload':{'type':'task_complete','last_agent_message':None,'error':t['error']}})
 rollout.write_text(''.join(json.dumps(r)+'\n' for r in rows))
 with sqlite3.connect(home/'state_1.sqlite') as db:
  db.execute('CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY,rollout_path TEXT,model TEXT,reasoning_effort TEXT)')
  db.execute('CREATE TABLE IF NOT EXISTS thread_spawn_edges(parent_thread_id TEXT,child_thread_id TEXT)')
  db.execute('INSERT OR REPLACE INTO threads VALUES(?,?,?,?)',(tid,str(rollout),t['model'],t['effort']))

CAPACITY='Selected model is at capacity. Please try a different model.'
def terminal_error(tid):
 if (home/'biosafety').exists():
  threads[tid]['error']={'message':'PRIVATE-PROVIDER-SAFETY-DETAIL','codex_error_info':{'bio_policy':{}}}
  return True
 # Consumes one scripted capacity failure. codex-cli prints only the message; the code stays in the session's task_complete.
 with lock:
  counter=home/'capacity'
  if not counter.exists() or not int(counter.read_text() or 0):return False
  counter.write_text(str(int(counter.read_text())-1))
 threads[tid]['error']={'message':CAPACITY,'codex_error_info':'server_overloaded'}
 (pathlib.Path(threads[tid]['cwd'])/'committed-before-capacity.txt').write_text('Synthetic review committed before capacity.')
 return True

def default_response(cwd, shape):
 props=shape.get('properties',{})
 if 'executive_summary' not in props:
  return {'marker':cwd.name,'value':17}
 return dict.fromkeys(shape['required'],[]) | {'scope_note':'Synthetic run with no findings.','clarification':None}

def receipt_file(shape):
 props=shape.get('properties',{})
 return props['file']['enum'][0] if set(props)=={'file','sha256'} else None

def role_of(shape):
 name=receipt_file(shape)
 if name:
  name=name.rsplit('/',1)[-1];return 'research' if name=='investigation.json' else name[:-len('.json')]
 props=shape.get('properties',{})
 return 'correction' if 'responses' in props else 'audit' if 'claim_checks' in props else 'research'

def full_shape(cwd, shape):
 name=receipt_file(shape)
 if not name:return shape
 saved=pathlib.Path(name)
 if name=='investigation.json':
  schema=pathlib.Path('research-schema.json')
 else:
  directory=saved.parent.parent if saved.parent.name==saved.stem+'-work' else saved.parent
  schema=directory/(saved.stem+'-schema.json')
 return json.loads((cwd/schema).read_text())

def reply(cwd, shape, scripted):
 # A scripted receipt saves the result and names it; otherwise the fixture returns the full result itself.
 name=receipt_file(shape);mode=scripted.get('receipt')
 if not name or mode is None:
  return scripted['response'] if 'response' in scripted else default_response(cwd,full_shape(cwd,shape))
 path=cwd/name
 if 'response' in scripted or not path.exists():
  path.parent.mkdir(parents=True,exist_ok=True)
  path.write_text(json.dumps(scripted['response'] if 'response' in scripted else default_response(cwd,full_shape(cwd,shape))))
 digest=hashlib.sha256(path.read_bytes()).hexdigest()
 if isinstance(mode,list):
  mode=mode.pop(0) if mode else 'valid'
 return {'file':mode.get('file',name) if isinstance(mode,dict) else name,
  'sha256':mode.get('sha256',digest) if isinstance(mode,dict) else digest}

def turn(tid):
 t=threads[tid];cwd=pathlib.Path(t['cwd']);(cwd/'synthetic-committed.txt').write_text('Synthetic fixture only.')
 script=t.get('scripted',{})
 if 'stream_reconnects' in script:
  for index in range(script['stream_reconnects']):
   retry=index%5+1
   send({'method':'error','params':{'threadId':tid,'turnId':'turn-'+tid,'willRetry':True,
    'error':{'message':f'Reconnecting... {retry}/5','codexErrorInfo':{'responseStreamDisconnected':{'httpStatusCode':None}}}}})
  while script.get('hold_after_reconnects') and not t['cancelled']:time.sleep(.01)
 while (cwd/'hold').exists() and not t['cancelled']: time.sleep(.01)
 if not t['cancelled'] and script.get('capacity'):
  for name,value in script['capacity'].items():
   path=cwd/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value)
  t['error']={'message':CAPACITY,'codex_error_info':'server_overloaded'}
  send({'method':'turn/completed','params':{'threadId':tid,'turn':{'id':'turn-'+tid,'status':'failed'}}});return
 if not t['cancelled'] and terminal_error(tid):
  send({'method':'item/completed','params':{'threadId':tid,'item':{'type':'commandExecution','command':'canary catalog','status':'completed'}}})
  send({'method':'turn/completed','params':{'threadId':tid,'turn':{'id':'turn-'+tid,'status':'failed'}}});return
 if not t['cancelled']:
  t['error']=None
  # Shell commands the session runs, with the environment Canary set for it.
  for command in t.get('scripted',{}).get('commands',[]):
   done=subprocess.run(command,shell=True,cwd=cwd,env=dict(os.environ,**t.get('env',{})),capture_output=True,text=True,timeout=60)
   with lock:
    with (home/'commands.jsonl').open('a') as f:f.write(json.dumps({'command':command,'exit_code':done.returncode,'stderr':done.stderr})+'\n')
  for name,value in t.get('scripted',{}).get('files',{}).items():
   path=cwd/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value)
  if 'terminal_error' in script:
   t['error']=script['terminal_error']
   send({'method':'item/completed','params':{'threadId':tid,'item':{'type':'commandExecution','command':'canary source','status':'completed'}}})
   send({'method':'turn/completed','params':{'threadId':tid,'turn':{'id':'turn-'+tid,'status':'failed'}}});return
  if not script.get('omit_response'):
   send({'method':'item/completed','params':{'threadId':tid,'item':{'type':'agentMessage','text':json.dumps(reply(cwd,t['shape'],script))}}})
 send({'method':'turn/completed','params':{'threadId':tid,'turn':{'id':'turn-'+tid,'status':'interrupted' if t['cancelled'] else 'completed'}}})

if sys.argv[1]=='exec':
 assert '--ignore-user-config' in sys.argv
 cwd=pathlib.Path.cwd();tid=sys.argv[-2] if 'resume' in sys.argv else ('exec-audit-'+str(os.getpid()) if pathlib.Path(sys.argv[sys.argv.index('-o')+1]).name in ('audit-response.json','audit-completion.json') else 'exec-'+cwd.name);threads[tid]={'cwd':str(cwd),'model':sys.argv[sys.argv.index('-m')+1],'effort':'xhigh','cancelled':False}
 previous=home/(tid+'.jsonl');threads[tid]['turns']=sum(json.loads(line).get('type')=='token_usage_record' for line in previous.read_text().splitlines())+1 if previous.exists() else 1
 log('exec',{'argv':sys.argv,'cwd':str(cwd),'api_url':os.environ.get('CANARY_API_URL'),'prompt':sys.stdin.read()})
 print(json.dumps({'type':'thread.started','thread_id':tid}),flush=True)
 while (cwd/'hold').exists():time.sleep(.01)
 if (home/'reconnect').exists() and pathlib.Path(sys.argv[sys.argv.index('-o')+1]).name in ('correction-response.json','correction-completion.json'):
  for index in range(int((home/'reconnect').read_text())):
   retry=index%5+1
   print(json.dumps({'type':'error','message':f'Reconnecting... {retry}/5 (stream disconnected before completion)'}),flush=True)
 if terminal_error(tid):
  print(json.dumps({'type':'item.completed','item':{'id':'item_0','type':'command_execution','command':'canary catalog','exit_code':0,'status':'completed'}}),flush=True)
  persist(tid)
  print(json.dumps({'type':'error','message':threads[tid]['error']['message']}),flush=True)
  print(json.dumps({'type':'turn.failed','error':{'message':threads[tid]['error']['message']}}),flush=True);raise SystemExit(1)
 shape=json.loads(pathlib.Path(sys.argv[sys.argv.index('--output-schema')+1]).read_text())
 scripted={}
 fixture=home/'scripted-exec.json'
 if fixture.exists():
  data=json.loads(fixture.read_text());queue=data.get(role_of(shape),[])
  if queue:scripted=queue.pop(0);fixture.write_text(json.dumps(data))
 pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(reply(cwd,shape,scripted)));persist(tid)
 print(json.dumps({'type':'turn.completed','usage':{}}),flush=True);raise SystemExit()
for line in sys.stdin:
 m=json.loads(line);method=m.get('method');params=m.get('params',{});result={}
 if method is None:continue
 log(method,params)
 if method=='config/read':
  cwd=pathlib.Path(params.get('cwd', '.'))
  if (home/'hold-correction-config').exists() and (cwd/'rounds/001/correction-input.json').is_file():
   (home/'correction-config-pending').touch();continue
  user={'cli_auth_credentials_store':(home/'store').read_text() if (home/'store').exists() else 'file'}
  if (home/'personal').exists():user['developer_instructions']='PERSONAL-SENTINEL'
  result={'config':{'cli_auth_credentials_store':user.get('cli_auth_credentials_store','file')},'layers':[{'name':{'type':'user'},'config':user}]}
 elif method=='account/read':
  if (home/'reject-account').exists():
   send({'id':m['id'],'error':{'code':-32600,'message':'PRIVATE-TOKEN'}});continue
  result={'account':{'type':'chatgpt'}}
 elif method=='thread/start':
  count+=1;tid='thread-'+str(count);c=params['config'];threads[tid]={'cwd':params['cwd'],'model':params['model'],'effort':c['model_reasoning_effort'],'cancelled':False,'env':c.get('shell_environment_policy.set',{})}
  result={'thread':{'id':tid},'model':params['model'],'reasoningEffort':c['model_reasoning_effort'],'cwd':params['cwd']}
 elif method=='fixture/hold-reply':
  held_reply=m['id'];continue
 elif method=='fixture/flush-reply':
  send({'id':held_reply,'result':{}})
 elif method=='fixture/notify':
  for notification in params['notifications']:send(notification)
 elif method=='thread/resume':
  if (home/'hold-correction-resume').exists():
   (home/'correction-resume-pending').touch();continue
  if (home/'reject-resume').exists():
   send({'id':m['id'],'error':{'code':-32600,'message':'PRIVATE-TOKEN'}});continue
  tid=params['threadId'];t=threads[tid];t['cancelled']=False;t['env']=params.get('config',{}).get('shell_environment_policy.set',{})
  result={'thread':{'id':tid},'model':t['model'],'reasoningEffort':t['effort'],'cwd':t['cwd']}
 elif method=='turn/start':
  tid=params['threadId'];threads[tid]['turns']=threads[tid].get('turns',0)+1
  threads[tid]['shape']=params.get('outputSchema') or {}
  fixture=home/'scripted.json'
  if fixture.exists():
   data=json.loads(fixture.read_text());role=role_of(params.get('outputSchema') or {})
   threads[tid]['scripted']=data[role].pop(0);fixture.write_text(json.dumps(data))
  result={'turn':{'id':'turn-'+tid}}
  if (home/'early-response').exists():
   send({'method':'item/agentMessage/delta','params':{'threadId':tid,'turnId':'turn-'+tid,
    'itemId':'early','delta':'Buffered before the start reply'}})
  if threads[tid].get('scripted',{}).get('reject_turn_start'):
   send({'id':m['id'],'error':{'code':-32600,'message':'Synthetic turn start reply failure'}})
  elif not threads[tid].get('scripted',{}).get('hold_turn_start'):
   send({'id':m['id'],'result':result})
  threading.Thread(target=turn,args=(tid,),daemon=True).start()
  if threads[tid].get('scripted',{}).get('hold_turn_start'):(home/'correction-turn-start-pending').touch()
  continue
 elif method=='turn/interrupt':
  t=threads[params['threadId']]
  if t.get('scripted',{}).get('exit_on_interrupt'):raise SystemExit(1)
  if t.get('scripted',{}).get('unresponsive'):continue
  t['cancelled']=True
 elif method=='thread/archive':
  if threads[params['threadId']].get('scripted',{}).get('unresponsive'):continue
  if (home/'fail-archive').exists():
   send({'id':m['id'],'error':{'code':-32600,'message':'PRIVATE-TOKEN'}});continue
  persist(params['threadId'])
 if method in ('thread/start','thread/resume') and params['config'].get('default_permissions') and not (home/'ignore-verification-policy').exists():
  fs=params['config']['permissions'][params['config']['default_permissions']]['filesystem']
  result.update(approvalPolicy=params['approvalPolicy'],sandbox={'type':'workspaceWrite',
      'writableRoots':[path for path,mode in fs.items() if mode=='write'],
      'excludeTmpdirEnvVar':True,'excludeSlashTmp':True,'networkAccess':True})
 if 'id' in m:send({'id':m['id'],'result':result})
'''


def eventually(check, timeout=8):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if value:=check(): return value
        time.sleep(.01)
    raise AssertionError('Expected runtime transition did not complete')


@pytest.fixture
def native(tmp_path,monkeypatch):
    monkeypatch.delenv('CANARY_API_URL',raising=False)
    monkeypatch.delenv('CANARY_CODEX_CREDENTIALS_STORE',raising=False)
    home=tmp_path/'native';home.mkdir()
    fake=tmp_path/'codex';fake.write_text(FAKE);fake.chmod(0o755)
    monkeypatch.setenv('PATH',str(tmp_path)+os.pathsep+os.environ['PATH'])
    monkeypatch.setenv('CODEX_HOME',str(home))
    auth=codex_auth.CodexAuth(str(home));pool=codex_execution.CodexExecution(auth)
    yield pool,home,tmp_path
    pool.close()


def execute(pool,root,key,*,role='research',hold=False):
    workspace=root/key;workspace.mkdir(exist_ok=True)
    if hold:(workspace/'hold').touch()
    model,effort=('gpt-6.1-sol','xhigh') if role=='research' else ('gpt-6-astra','ultra')
    return engine.scientific_session(workspace,role,model,effort,'Synthetic fixture request',
        {'type':'object'},executable=str(root/'codex'),execution=pool,run_key=key,
        execution_environment={'RUN_KEY':key,'CANARY_API_URL':'http://127.0.0.1:9999'})


def correction_turn(call, round_index=1):
    """A recorded turn/start whose final response is round round_index's correction receipt."""
    receipt = call['params'].get('outputSchema', {}).get('properties', {}).get('file', {}) if call['method'] == 'turn/start' else {}
    return receipt.get('enum') == [f'rounds/{round_index:03d}/correction-work/correction.json']


def calls(home):
    return [json.loads(line) for line in (home/'calls.jsonl').read_text().splitlines()]


def test_concurrent_sessions_use_one_process_with_independent_models_contexts_and_receipts(native):
    pool,home,root=native
    with ThreadPoolExecutor(max_workers=4) as workers:
        futures=[workers.submit(execute,pool,root,'case-'+str(i),role='audit' if i%2 else 'research',hold=True) for i in range(4)]
        eventually(lambda:sum((root/('case-'+str(i))/'synthetic-committed.txt').exists() for i in range(4))==4)
        process=pool.auth.proc
        assert pool.status()['active_shared_sessions']==4 and process.poll() is None
        # Account replies use the same pipe while every scientific turn is busy.
        assert pool.auth.status()['authenticated']
        for i in range(4):(root/('case-'+str(i))/'hold').unlink()
        results=[f.result(timeout=10) for f in futures]
    assert len({receipt['thread_id'] for _,receipt in results})==4
    for i,(result,receipt) in enumerate(results):
        assert result=={'marker':'case-'+str(i),'value':17}
        assert receipt['backend']==codex_execution.SHARED
        assert receipt['cleanup']=={'archived':True}
        assert receipt['usage']['totals']['input_tokens']==100
        assert receipt['usage']['no_subagents_verified']
        jsonschema.validate(receipt,api_contract.schemas()['ExecutionReceipt'])
    assert pool.auth.proc is process and process.poll() is None
    assert pool.status()['active_shared_sessions']==0
    assert [c for c in calls(home) if c['method']=='exec']==[]
    starts=[c['params'] for c in calls(home) if c['method']=='thread/start']
    assert len(starts)==4 and all(s['config']['agents.enabled'] is False for s in starts)
    assert {s['config']['shell_environment_policy.set']['RUN_KEY'] for s in starts}=={'case-'+str(i) for i in range(4)}
    assert all(s['approvalsReviewer']=='auto_review' for s in starts)
    for start in starts:
        cwd = Path(start['cwd'])
        if int(cwd.name[-1]) % 2:
            assert start['approvalPolicy'] == 'never' and 'sandbox' not in start
            profile = start['config']['permissions'][start['config']['default_permissions']]
            assert profile['filesystem'] == {':root': 'read', str(cwd/'audit-work'): 'write'}
        else:
            assert start['approvalPolicy'] == 'on-request' and start['sandbox'] == 'workspace-write'


def test_verification_stops_before_turn_if_native_policy_is_missing(native):
    pool,home,root = native
    (home/'ignore-verification-policy').touch()
    with pytest.raises(RuntimeError, match='did not preserve the verification output sandbox'):
        execute(pool, root, 'unrestricted-audit', role='audit')
    assert all(c['method'] != 'turn/start' for c in calls(home))


def test_one_cancellation_leaves_other_turn_and_backend_alive(native):
    pool,home,root=native
    with ThreadPoolExecutor(max_workers=2) as workers:
        first=workers.submit(execute,pool,root,'cancelled',hold=True)
        other=workers.submit(execute,pool,root,'unrelated',hold=True)
        eventually(lambda:(root/'cancelled/synthetic-committed.txt').exists() and (root/'unrelated/synthetic-committed.txt').exists())
        pool.cancel('cancelled')
        with pytest.raises(RuntimeError,match='failed to produce'):first.result(timeout=10)
        assert not other.done() and pool.auth.proc.poll() is None
        (root/'unrelated/hold').unlink()
        assert other.result(timeout=10)[0]['marker']=='unrelated'
    receipt=json.loads((root/'cancelled/research-receipt.json').read_text())
    assert receipt['exit_code']==130 and receipt['cleanup']['archived']
    assert (root/'cancelled/synthetic-committed.txt').exists()


def test_backend_death_wakes_every_session_without_restarting_research(native):
    pool,home,root=native
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures=[workers.submit(execute,pool,root,key,hold=True) for key in ('lost-a','lost-b')]
        eventually(lambda:all((root/key/'synthetic-committed.txt').exists() for key in ('lost-a','lost-b')))
        process=pool.auth.proc;os.killpg(process.pid,signal.SIGKILL)
        for future in futures:
            with pytest.raises(RuntimeError,match='failed to produce'):future.result(timeout=10)
    assert pool.auth.proc is process and process.poll() is not None
    assert pool.status()['active_shared_sessions']==0
    assert len([c for c in calls(home) if c['method']=='thread/start'])==2
    assert all(json.loads((root/key/'research-receipt.json').read_text())['exit_code']!=0 for key in ('lost-a','lost-b'))


def test_personal_config_uses_explicit_proven_cli_without_exposing_or_modifying_it(native):
    pool,home,root=native
    (home/'personal').write_text('PERSONAL-SENTINEL')
    (home/'store').write_text('keyring')
    result,receipt=execute(pool,root,'fallback')
    assert result['marker']=='fallback' and receipt['backend']==codex_execution.LEGACY
    assert 'ignore-user-config' in receipt['fallback_reason']
    assert 'PERSONAL-SENTINEL' not in json.dumps(receipt)
    assert (home/'personal').read_text()=='PERSONAL-SENTINEL'
    launches=[c for c in calls(home) if c['method']=='exec']
    assert len(launches)==1 and 'cli_auth_credentials_store="keyring"' in launches[0]['params']['argv']
    assert launches[0]['params']['api_url']=='http://127.0.0.1:9999'


def test_native_rejection_and_cleanup_failure_do_not_destroy_findings_or_other_sessions(native):
    pool,home,root=native
    (home/'fail-archive').touch()
    result,receipt=execute(pool,root,'kept')
    assert result['marker']=='kept' and receipt['cleanup']['archived'] is False
    assert 'PRIVATE-TOKEN' not in json.dumps(receipt)
    (home/'reject-account').touch();process=pool.auth.proc
    assert pool.auth.status()['state']=='unavailable'
    assert pool.auth.proc is process and process.poll() is None
    (home/'fail-archive').unlink();(home/'reject-account').unlink()
    assert execute(pool,root,'next')[1]['cleanup']['archived'] is True


def test_audit_timeout_fails_closed_preserves_intermediate_audit_and_releases_only_its_thread(native):
    pool,home,root=native
    workspace=root/'audit';workspace.mkdir();(workspace/'hold').touch()
    engine.write(workspace/'audit.json',{'claim_checks':[],'limitations':['intermediate fixture']})
    with pytest.raises(RuntimeError,match='time budget; its intermediate audit is preserved and no verdict was accepted'):
        engine.scientific_session(workspace,'audit','gpt-6-astra','ultra','Fixture',{},
            executable=str(root/'codex'),execution=pool,run_key='audit',audit_timeout=.15)
    receipt=json.loads((workspace/'audit-receipt.json').read_text())
    assert receipt['timed_out'] and receipt['exit_code']==130 and receipt['cleanup']['archived']
    partial=json.loads((workspace/'audit.json').read_text())
    assert partial['audit_complete'] is False and 'intermediate fixture' in partial['limitations']
    assert pool.auth.proc.poll() is None


def test_http_execution_owns_parameters_and_frontend_discloses_backend(native,monkeypatch):
    pool,home,root=native
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/'http';workspace.mkdir()
    engine.write(workspace/'run.json',{'question':'Synthetic HTTP fixture?','status':'researching','minimum_papers':50})
    runs.register_start('http','Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            assert client.post('/api/runs/missing/execution',json={'role':'research'}).status_code==404
            for body in ({},{'role':'unknown'},{'role':'research','model':'other'},{'role':'research','workspace':'/tmp'}):
                assert client.post('/api/runs/http/execution',json=body).status_code==400
            response=client.post('/api/runs/http/execution',json={'role':'research'})
            assert response.status_code==200,response.text
            jsonschema.validate(response.json(),api_contract.schemas()['ExecutionReceipt'])
            assert response.json()['model']=='gpt-6.1-sol'
            assert client.post('/api/runs/http/execution',json={'role':'research'}).status_code==400
            status=client.get('/api/status').json();assert status['execution']['backend']==codex_execution.SHARED
            assert client.post('/api/runs/http/execution',json={'role':'audit'}).status_code==400
        request=next(c for c in calls(home) if c['method']=='turn/start')
        assert 'Synthetic HTTP fixture?' in request['params']['input'][0]['text']
        # The final response is a receipt for the saved investigation; the full schema is saved beside it.
        assert request['params']['outputSchema']==engine.protocol.completion_schema('investigation.json')
        assert engine.read(workspace/'research-schema.json')==engine.protocol.investigation_schema()
        run_dashboard(root,{'run':{'selection_method':'coverage-guided'},'profile':{'roles':{'research':response.json()}}},r'''
const html=coverageTokenHtml(graph);
assert.match(html,/Shared Codex server · separate conversation/);
assert.match(html,/thread-1/);
''')
    finally:
        server.shutdown();server.server_close();thread.join(5)


def test_native_capacity_exhaustion_reaches_run_research_and_frontend(native,monkeypatch):
    # Issues #148 and #158: terminal server_overloaded after research activity, codex exec exit 1,
    # on every resumption until the pause bound (0.125 s, then 0.25 s) is exhausted.
    pool,home,root=native
    (home/'personal').write_text('PERSONAL-SENTINEL');(home/'capacity').write_text('99')
    monkeypatch.setattr(engine,'CAPACITY_PAUSE_SECONDS',.125);monkeypatch.setattr(engine,'CAPACITY_PAUSE_BOUND_SECONDS',.375)
    capacity='Selected model is at capacity. Please try a different model.'
    expected={'code':'server_overloaded','message':capacity,'category':'transient_provider_capacity','same_run_retryable':True}
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/'capacity';workspace.mkdir()
    engine.write(workspace/'run.json',{'kind':'question','question':'Synthetic capacity fixture?','status':'researching','minimum_papers':50})
    runs.register_start('capacity','Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            paused=client.post('/api/runs/capacity/execution',json={'role':'research'})
            assert paused.status_code==200,paused.text
            hold=paused.json()['capacity_hold']
            assert hold['role']=='research' and hold['round'] is None
            assert hold['native_error']==expected
            receipt=json.loads((workspace/'research-receipt.json').read_text())
            assert receipt['backend']==codex_execution.LEGACY and receipt['exit_code']==1 and receipt['timed_out'] is False
            assert receipt['native_error']==expected and (workspace/'committed-before-capacity.txt').exists()
            assert [(p['seconds'],p['paused_seconds'],p['resumed']) for p in receipt['capacity_pauses']]==[(.125,.125,True),(.25,.375,True)]
            assert all(p['native_error']==expected and p['bound_seconds']==.375 and p['role']=='research' for p in receipt['capacity_pauses'])
            jsonschema.validate(receipt,api_contract.schemas()['ExecutionReceipt'])
            engine.write(workspace/'run.json',dict(engine.read(workspace/'run.json'),status='capacity_paused',capacity_hold=hold))
            coverage_export.export_bundle(workspace)
            runs.register_finish('capacity','done',str(workspace),path=supervisor.registry)
            row=client.get('/api/runs/capacity').json()
            research=client.get('/api/runs/capacity/research').json()
            contract=client.get('/openapi.json').json()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    assert row['status']=='capacity_paused' and row['native_error']==expected and row['capacity_pause'] is None
    assert row['capacity_hold']==hold and not row['can_resume']
    role=research['research']['profile']['roles']['research']
    assert role['exit_code']==1 and role['timed_out'] is False and role['native_error']==expected
    assert role['capacity_pauses']==receipt['capacity_pauses']
    assert research['research']['run']['capacity_hold'] == hold
    for path,value in (('/api/runs/{key}',row),('/api/runs/{key}/research',research)):
        schema=contract['paths'][path]['get']['responses']['200']['content']['application/json']['schema']
        jsonschema.Draft202012Validator(dict(schema,components=contract['components'])).validate(value)
    # Each resumption continues the same native thread with the selected model; no model switch.
    launches=[c['params'] for c in calls(home) if c['method']=='exec']
    assert len(launches)==3 and all(l['argv'][l['argv'].index('-m')+1]=='gpt-6.1-sol' for l in launches)
    assert 'resume' not in launches[0]['argv'] and 'Synthetic capacity fixture?' in launches[0]['prompt']
    assert all('resume' in l['argv'] and l['argv'][-2]==receipt['thread_id'] and
               l['prompt']==engine.protocol.CAPACITY_RESUME_PROMPT+engine.protocol.completion_instruction('investigation.json')
               for l in launches[1:])
    run_dashboard(root,{'row':row,'research':research['research']},r'''
const html=answerHtml(graph.row,graph.research), issue=diagnoseRun(graph.row,{});
assert.match(html,/Model capacity unavailable · research · <code>server_overloaded<\/code>/);
assert.match(html,/Selected model is at capacity\. Please try a different model\./);
assert.match(html,/not a scientific refusal or a research error/);
assert.match(html,/Recorded pauses: 2 \(0\.375 s\)/);
assert.match(html,/Model capacity pauses · research · 2 · 0\.375 s/);
assert.doesNotMatch(html,/does not retry a scientific role within this run/);
assert.equal(issue.title,'Model capacity was unavailable');
assert.equal(issue.text,'server_overloaded: Selected model is at capacity. Please try a different model.');
assert.match(issue.next,/reuse the same native thread/);
assert.match(html,/The model capacity wait ended during research/);
''')


@pytest.mark.parametrize('usable_retry', [True, False])
def test_capacity_exhaustion_resumes_the_compiled_run_and_keeps_verified_claims(native, monkeypatch, usable_retry):
    from canary import audit_validation, compact_bundle, corrections, mcp_server
    from test_corrections import audit_for, response, two_claims

    pool, home, root = native
    monkeypatch.setattr(engine, 'CAPACITY_PAUSE_SECONDS', .01)
    monkeypatch.setattr(engine, 'CAPACITY_PAUSE_BOUND_SECONDS', .03)
    fixture = root / 'fixture'
    fixture.mkdir()
    subject, _, first = two_claims(fixture)
    raw = engine.read(fixture / 'investigation.json')
    correction = response(subject)
    proposed, _ = corrections.apply(subject, audit_validation.bind(subject, first), correction)
    last = audit_for(engine.bind_payload(fixture, investigation=proposed))
    last['claim_checks'][0] = dict(first['claim_checks'][0], reason='The source does not establish this scope.')
    names = ('investigation.json', 'question-plan.json', 'selection.json', 'reviewed-papers.json',
             'papers/W1.txt', 'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    files = {name: (fixture / name).read_text() for name in names}
    partial = json.dumps({'audit_complete': False, 'claim_checks': []})
    engine.write(home / 'scripted.json', {
        'research': [{'capacity': files}] * 3 + [{'response': raw}],
        'audit': [{'response': first}] + [{'capacity': {'rounds/001/audit-work/audit.json': partial}}] * 3
                 + ([{'response': last}] if usable_retry else [{'omit_response': True}]),
        'correction': [{'capacity': {'rounds/001/correction-work/correction.json': '{}'}}] * 3 + [{'response': correction}],
    })
    server = dashboard.make_server(0, registry=root / 'registry.json', root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth, supervisor.execution = pool.auth, pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with httpx.Client(base_url=base, timeout=15, trust_env=False) as client:
            start = client.post('/api/runs', json={'spec': {'question': 'Synthetic capacity example?',
                'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': 1}}}).raise_for_status().json()
            key = start['key']
            workspace = Path(start['bundle'])
            path = '/api/runs/' + key
            contract = client.get('/openapi.json').raise_for_status().json()
            tool = mcp_server.tool_catalog(contract)['canary_resume_run']['tool']

            def settled():
                row = client.get(path).raise_for_status().json()
                return row if row['status'] not in runs._ACTIVE_STATUS and not row['live'] else None

            hold_threads = {}
            for role, round_index, active in [('research', None, []), ('correction', 1, ['C2']), ('audit', 1, ['C2'])]:
                row = eventually(settled, timeout=20)
                assert row['status'] == 'capacity_paused', row
                assert not row['can_cancel'] and row['can_resume']
                hold = row['capacity_hold']
                assert (hold['role'], hold['round'], hold['native_error']['code']) == (role, round_index, 'server_overloaded')
                graph = client.get(path + '/research').raise_for_status().json()['research']['answer']
                assert [claim['id'] for claim in graph['claims']] == active
                assert 'C1' in [item['claim']['id'] for item in graph['withheld_claims']]
                assert graph['withheld_claims'][0]['reason']
                assert (workspace / 'passages/W1.jsonl').read_text() == files['passages/W1.jsonl']
                directory = workspace if round_index is None else workspace / 'rounds/001'
                receipt = engine.read(directory / (role + '-receipt.json'))
                hold_threads[role] = receipt['thread_id']
                assert sum(p['seconds'] for p in receipt['capacity_pauses']) == .03
                assert not compact_bundle.exists(workspace)
                if role != 'research':
                    staged = Path(row['run_spec_path'])
                    saved_audit = engine.read(staged.with_suffix('.audit-checkpoint-0.json'))
                    assert saved_audit['audit'] == engine.read(workspace/'rounds/000/audit-bound.json')
                assert client.post(path + '/resume', json={'thread_id': 'other'}).status_code == 400
                if role == 'correction':
                    run_dashboard(root, row, r'''
assert.match(capacityResumeControlHtml(graph), /data-action="resume">Resume research/);
assert.match(statusInfo(graph)[1], /Paused for model capacity/);
''')
                    cli = subprocess.run([sys.executable, '-m', 'canary', 'runs', 'resume', key,
                        '--port', str(server.server_port)], capture_output=True, text=True, timeout=10)
                    assert cli.returncode == 0, cli.stderr
                    resumed = json.loads(cli.stdout)
                else:
                    resumed = client.post(path + '/resume', json={}).raise_for_status().json()
                jsonschema.validate({'key': key}, tool.inputSchema)
                jsonschema.validate(resumed, tool.outputSchema)
                assert client.post(path + '/resume', json={}).status_code == 400

            row = eventually(settled, timeout=20)
            assert row['status'] == 'partial' and not row['can_resume'], row
            research = client.get(path + '/research').raise_for_status().json()['research']
            assert [claim['id'] for claim in research['answer']['claims']] == ['C2']
            [withheld] = research['answer']['withheld_claims']
            assert withheld['claim']['id'] == 'C1'
            if usable_retry:
                assert 'does not establish this scope' in withheld['reason']
                assert research['answer']['verification']['pending_correction'] == {
                    'round_limit': 1, 'audit_round': 1, 'claim_ids': ['C1']}
            else:
                stopped = research['answer']['verification']['stopped']
                assert (stopped['kind'], stopped['round'], stopped['audit_round']) == ('audit', 1, 0)
                assert 'ended without a final structured response' in withheld['reason']
                assert 'Synthetic inspected scope' in withheld['reason']
            assert research['answer']['claim_revisions'][0]['investigation'] == raw
            for role, thread_id in hold_threads.items():
                profile = research['profile']['roles'][role if role == 'research' else role + '_001']
                assert profile['thread_id'] == thread_id
                assert profile['exit_code'] == 0
                assert profile['capacity_hold'] is None and len(profile['capacity_exhaustions']) == 1
            assert len([c for c in calls(home) if c['method'] == 'thread/start']) == 3
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


CAPACITY_ERROR={'code':'server_overloaded','message':'Selected model is at capacity. Please try a different model.',
                'category':'transient_provider_capacity','same_run_retryable':True}


def native_question_server(pool,root,key):
    """The run API over the fixture pool, with one registered researching run."""
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/key;workspace.mkdir()
    engine.write(workspace/'run.json',{'kind':'question','question':'Synthetic native execution fixture?','status':'researching','minimum_papers':50})
    runs.register_start(key,'Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    return server,thread,workspace


def test_native_response_progress_tracks_scoped_output_and_closure(native, monkeypatch, capsys):
    pool, _, root = native
    server, thread, workspace = native_question_server(pool, root, 'observed')
    hold = workspace/'hold'
    hold.touch()
    archiving, release = threading.Event(), threading.Event()
    native_archive = codex_execution.Session.archive

    def held_archive(session):
        archiving.set()
        assert release.wait(10)
        return native_archive(session)

    monkeypatch.setattr(codex_execution.Session, 'archive', held_archive)
    base = f'http://127.0.0.1:{server.server_port}'
    path = '/api/runs/observed'

    def inspect_mcp():
        async def run():
            spec = StdioServerParameters(command=sys.executable,
                args=['-m', 'canary.cli', 'mcp', '--port', str(server.server_port)])
            async with stdio_client(spec) as (incoming, outgoing):
                async with ClientSession(incoming, outgoing) as client:
                    await client.initialize()
                    result = await client.call_tool('canary_run', {'key': 'observed'})
                    assert not result.isError, result.content
                    return result.structuredContent['native_response_progress']
        return asyncio.run(run())

    try:
        with httpx.Client(base_url=base, timeout=15, trust_env=False) as client, ThreadPoolExecutor(1) as worker:
            def observation():
                return client.get(path).raise_for_status().json()['native_response_progress']

            assert observation() is None
            pending = worker.submit(client.post, path+'/execution', json={'role': 'research'})
            try:
                session = eventually(lambda: (s := pool.sessions.get('observed')) and s.turn_id and s)
                unknown = observation()
                assert unknown['state'] == 'unknown' and unknown['phase'] == 'research'
                assert datetime.fromisoformat(unknown['observed_at']).utcoffset().total_seconds() == 0

                def event(method, **params):
                    return {'method': method,
                            'params': dict({'threadId': session.thread_id, 'turnId': session.turn_id}, **params)}

                def notify(*events):
                    pool.auth._rpc('fixture/notify', {'notifications': events}, generation=session.generation)

                tokens = event('thread/tokenUsage/updated', tokenUsage={'total': {'outputTokens': 100}})
                notify(tokens, tokens, event('account/rateLimits/updated'),
                       event('item/agentMessage/delta', turnId='previous-turn', delta='Earlier turn'),
                       event('item/reasoning/textDelta', threadId='other-thread', delta='Other run'),
                       {'method': 'item/agentMessage/delta', 'params': ['malformed']},
                       event('item/agentMessage/delta', delta={}),
                       event('item/commandExecution/outputDelta', delta='Tool output'))
                assert observation() == unknown

                notify(event('item/reasoning/textDelta', itemId='reasoning', delta='PRIVATE-REASONING-OUTPUT'))
                advanced = observation()
                assert advanced['phase'] == 'research' and advanced['state'] == 'advanced'
                assert advanced['observed_at'] > unknown['observed_at']
                assert set(advanced) == {'phase', 'state', 'observed_at'}
                notify(tokens, tokens, event('turn/completed', turn={'id': 'previous-turn', 'status': 'failed'}))
                assert observation() == advanced

                row = client.get(path).raise_for_status().json()
                assert 'PRIVATE-REASONING-OUTPUT' not in json.dumps(row)
                assert client.get('/api/runs').json()['runs'][0]['native_response_progress'] == advanced
                contract = client.get('/openapi.json').raise_for_status().json()
                schema = contract['paths']['/api/runs/{key}']['get']['responses']['200']['content']['application/json']['schema']
                jsonschema.Draft202012Validator(dict(schema, components=contract['components'])).validate(row)
                capsys.readouterr()
                assert cli.main(['runs', 'show', 'observed', '--port', str(server.server_port)]) == 0
                assert json.loads(capsys.readouterr().out)['native_response_progress'] == advanced
                assert inspect_mcp() == advanced

                notify(event('error', willRetry=True,
                             error={'codexErrorInfo': {'responseStreamDisconnected': {'httpStatusCode': None}}}))
                disconnected = observation()
                assert disconnected['state'] == 'closed' and disconnected['observed_at'] > advanced['observed_at']
                notify(tokens, tokens)
                assert observation() == disconnected
                notify(event('item/agentMessage/delta', itemId='retry', delta='New native output'))
                assert observation()['state'] == 'advanced'

                hold.unlink()
                assert archiving.wait(8)
                closed = observation()
                assert closed['state'] == 'closed' and closed['observed_at'] > disconnected['observed_at']
                notify(event('item/agentMessage/delta', itemId='late', delta='Late after completion'))
                assert observation() == closed
            finally:
                hold.unlink(missing_ok=True)
                release.set()
            assert pending.result(timeout=12).status_code == 200
            assert observation() is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)

    run_dashboard(root, {'unknown': unknown, 'advanced': advanced, 'closed': closed}, r'''
const el = {querySelectorAll: () => [], contains: () => false};
global.document = {activeElement: null};
const row = {key: 'observed', name: 'Research fixture', status: 'running', kind: 'question'};
for (const [state, label] of Object.entries({
  unknown: 'Native response progress unknown',
  advanced: 'Native response advancement confirmed',
  closed: 'Native response closed',
})) {
  renderNativeDetail({...row, native_response_progress: graph[state]}, {}, el);
  assert.ok(el.innerHTML.includes(label));
  assert.ok(el.innerHTML.includes(new Date(graph[state].observed_at).toISOString()));
}
renderNativeDetail(row, {}, el);
assert.doesNotMatch(el.innerHTML, /Native response/);
''')


@pytest.mark.parametrize(('marker', 'state'), [('personal', 'unknown'), ('early-response', 'advanced')])
def test_native_response_progress_at_turn_start(native, marker, state):
    pool, home, root = native
    (home/marker).touch()
    server, thread, workspace = native_question_server(pool, root, 'starting')
    hold = workspace/'hold'
    hold.touch()
    path = '/api/runs/starting'
    try:
        with (httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', timeout=15, trust_env=False) as client,
              ThreadPoolExecutor(1) as worker):
            pending = worker.submit(client.post, path+'/execution', json={'role': 'research'})
            try:
                if marker == 'personal':
                    eventually(lambda: (home/'calls.jsonl').is_file() and
                               any(call['method'] == 'exec' for call in calls(home)))
                else:
                    eventually(lambda: (s := pool.sessions.get('starting')) and s.turn_id)
                progress = client.get(path).raise_for_status().json()['native_response_progress']
                assert progress['state'] == state and progress['phase'] == 'research'
            finally:
                hold.unlink(missing_ok=True)
            assert pending.result(timeout=12).status_code == 200
            assert client.get(path).raise_for_status().json()['native_response_progress'] is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('backend',['exec','shared'])
def test_biological_safety_stop_reaches_run_api_and_dashboard(native,backend,capsys):
    pool,home,root=native
    if backend=='exec': (home/'personal').write_text('PERSONAL-SENTINEL')
    (home/'biosafety').touch()
    server,thread,workspace=native_question_server(pool,root,'safety')
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            response=client.post('/api/runs/safety/execution',json={'role':'research'})
            assert response.status_code==400
            assert 'PRIVATE-PROVIDER-SAFETY-DETAIL' not in response.text
            engine.write(workspace/'run.json',dict(engine.read(workspace/'run.json'),status='failed'))
            coverage_export.export_bundle(workspace)
            runs.register_finish('safety','failed',str(workspace),path=server.RequestHandlerClass.supervisor.registry)
            row=client.get('/api/runs/safety').raise_for_status().json()
            assert cli.main(['runs','list','--port',str(server.server_port)])==0
            assert 'provider biological safety stop; phase: research' in capsys.readouterr().out
            research=client.get('/api/runs/safety/research').raise_for_status().json()
            contract=client.get('/openapi.json').raise_for_status().json()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    expected={'code':'bio_policy','category':'biological_safety','phase':'research',
              'same_run_retryable':False,'message':"Stopped by the provider's biological safety policy."}
    assert row['status']=='failed' and row['native_error']==expected and row['capacity_pause'] is None
    assert research['research']['profile']['roles']['research']['native_error']==expected
    assert sum(call['method'] in {'turn/start','exec'} for call in calls(home))==1
    for path,value in (('/api/runs/{key}',row),('/api/runs/{key}/research',research)):
        schema=contract['paths'][path]['get']['responses']['200']['content']['application/json']['schema']
        jsonschema.Draft202012Validator(dict(schema,components=contract['components'])).validate(value)
    run_dashboard(root,{'row':row,'research':research['research']},r'''
const html=answerHtml(graph.row,graph.research), issue=diagnoseRun(graph.row,{});
assert.match(html,/Stopped by the provider’s biological safety policy · research/);
assert.match(html,/The specific trigger is unknown/);
assert.equal(issue.text,'bio_policy · research');
assert.match(issue.next,/non-retryable stop/);
assert.doesNotMatch(issue.next,/Repeat/);
''')


@pytest.mark.parametrize('backend',['exec','shared'])
def test_capacity_pause_resumes_the_same_session_and_keeps_earlier_work(native,monkeypatch,backend):
    # Issue #158: the terminal capacity event arrives after research activity; the run pauses, then resumes.
    pool,home,root=native
    if backend=='exec':(home/'personal').write_text('PERSONAL-SENTINEL')
    (home/'capacity').write_text('1');monkeypatch.setattr(engine,'CAPACITY_PAUSE_SECONDS',.125)
    server,thread,workspace=native_question_server(pool,root,'paused')
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            response=client.post('/api/runs/paused/execution',json={'role':'research'})
            finished=client.get('/api/runs/paused').json()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    assert response.status_code==200,response.text
    receipt=response.json();jsonschema.validate(receipt,api_contract.schemas()['ExecutionReceipt'])
    assert receipt['exit_code']==0 and receipt['native_error'] is None and finished['capacity_pause'] is None
    [pause]=receipt['capacity_pauses']
    assert pause['role']=='research' and pause['native_error']==CAPACITY_ERROR and pause['resumed'] is True and pause['ended_at']
    assert (pause['seconds'],pause['paused_seconds'],pause['bound_seconds'])==(.125,.125,600)
    # Earlier work stays committed, both attempts' native responses are counted, and the resumed turn completed the role.
    assert (workspace/'committed-before-capacity.txt').read_text()=='Synthetic review committed before capacity.'
    assert receipt['usage']['response_count']==2 and receipt['model']=='gpt-6.1-sol'
    saved=engine.read(workspace/'investigation.json')
    assert saved==engine.read(workspace/'research-response.json') and saved['claims']==[]
    jsonschema.validate(saved,engine.protocol.investigation_schema())
    events=[json.loads(line)['event'] for line in (workspace/'runtime-progress.jsonl').read_text().splitlines()]
    assert events.index('research_capacity_pause')<events.index('research_capacity_resumed')<events.index('research_finished')
    recorded=calls(home)
    if backend=='exec':
        launches=[c['params'] for c in recorded if c['method']=='exec']
        assert len(launches)==2 and 'resume' in launches[1]['argv'] and launches[1]['argv'][-2]==receipt['thread_id']
        assert launches[1]['prompt']==engine.protocol.CAPACITY_RESUME_PROMPT+engine.protocol.completion_instruction('investigation.json')
    else:
        assert [c['method'] for c in recorded].count('thread/start')==1
        assert [c['params']['threadId'] for c in recorded if c['method']=='thread/resume']==[receipt['thread_id']]
        turns=[c['params'] for c in recorded if c['method']=='turn/start']
        assert len(turns)==2 and turns[1]['input'][0]['text']==(
            engine.protocol.CAPACITY_RESUME_PROMPT+engine.protocol.completion_instruction('investigation.json'))
        assert turns[1]['threadId']==receipt['thread_id'] and turns[1]['outputSchema']==turns[0]['outputSchema']
    run_dashboard(root,{'receipt':receipt},r'''
const done=capacityPauseHtml({capacity_pause:null},{profile:{roles:{research:graph.receipt}}});
assert.match(done,/Model capacity pauses · research · 1 · 0\.125 s/);
assert.match(done,/0\.125 s · resumed the same session · <code>server_overloaded<\/code>/);
assert.doesNotMatch(done,/Waiting for model capacity/);
''')


def test_capacity_pause_is_live_in_api_cli_and_dashboard_until_cancel_stops_it(native,monkeypatch,capsys):
    pool,home,root=native
    (home/'capacity').write_text('1');monkeypatch.setattr(engine,'CAPACITY_PAUSE_SECONDS',60)
    server,thread,workspace=native_question_server(pool,root,'waiting')
    base=f'http://127.0.0.1:{server.server_port}'
    def execute_research():
        with httpx.Client(base_url=base,timeout=30,trust_env=False) as client:
            return client.post('/api/runs/waiting/execution',json={'role':'research'})
    try:
        with httpx.Client(base_url=base,timeout=20,trust_env=False) as client, ThreadPoolExecutor(max_workers=1) as workers:
            pending=workers.submit(execute_research)
            row=eventually(lambda:(found:=client.get('/api/runs/waiting').json())['capacity_pause'] and found)
            assert cli.main(['runs','list','--port',str(server.server_port)])==0
            listed=capsys.readouterr().out
            contract=client.get('/openapi.json').json()
            cancelled=time.monotonic();pool.cancel('waiting')
            stopped=pending.result(timeout=10)
            after=client.get('/api/runs/waiting').json()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    assert time.monotonic()-cancelled<5
    pause=row['capacity_pause']
    assert pause['role']=='research' and pause['native_error']==CAPACITY_ERROR and pause['ended_at'] is None and pause['resumed'] is None
    assert row['native_response_progress']['state'] == 'closed'
    assert (pause['seconds'],pause['paused_seconds'],pause['bound_seconds'])==(60,60,600)
    assert 'waiting for model capacity; research resumes '+pause['resume_at'] in listed
    schema=contract['paths']['/api/runs/{key}']['get']['responses']['200']['content']['application/json']['schema']
    jsonschema.Draft202012Validator(dict(schema,components=contract['components'])).validate(row)
    # Cancellation interrupts the pause: the role stops with its receipt and never resumes.
    assert stopped.status_code==400 and 'failed to produce' in stopped.json()['error'] and after['capacity_pause'] is None
    receipt=json.loads((workspace/'research-receipt.json').read_text())
    [record]=receipt['capacity_pauses']
    assert record['resumed'] is False and record['ended_at'] and receipt['exit_code']==1
    assert [c['method'] for c in calls(home)].count('turn/start')==1 and pool.status()['active_shared_sessions']==0
    run_dashboard(root,{'row':row,'receipt':receipt},r'''
const [kind,label,text]=statusInfo(graph.row);
assert.equal(label,'Waiting for model capacity');
assert.match(text,/same research session resumes at \d\d:\d\d:\d\d UTC on the same model and account; committed work is kept/);
const live=capacityPauseHtml(graph.row,{});
assert.match(live,/Waiting for model capacity · research · resumes \d\d:\d\d:\d\d UTC/);
assert.match(live,/Selected model is at capacity\. Please try a different model\./);
assert.match(live,/This pause 60 s · 60 of 600 s pause bound used/);
const ended=capacityPauseHtml({capacity_pause:null},{profile:{roles:{research:graph.receipt}}});
assert.match(ended,/ended without resuming after \d+(\.\d+)? s of a 60 s pause/);
assert.doesNotMatch(ended,/· 60 s<\/summary>/);
''')


def test_capacity_resumption_is_recorded_only_once_the_resumed_turn_starts(native,monkeypatch):
    # A cancel lands just after the resumed session is registered: no turn starts, so nothing was resumed.
    pool,home,root=native
    (home/'capacity').write_text('1');monkeypatch.setattr(engine,'CAPACITY_PAUSE_SECONDS',.125)
    opened=pool.open
    def open_then_cancel(*args,**kwargs):
        session=opened(*args,**kwargs)
        if kwargs.get('replacing') is not None:pool.cancel(args[0])
        return session
    monkeypatch.setattr(pool,'open',open_then_cancel)
    with pytest.raises(RuntimeError,match='failed to produce'):execute(pool,root,'unresumed')
    receipt=json.loads((root/'unresumed/research-receipt.json').read_text())
    [pause]=receipt['capacity_pauses']
    assert pause['resumed'] is False and pause['ended_at'] and receipt['exit_code']==130
    events=[json.loads(line)['event'] for line in (root/'unresumed/runtime-progress.jsonl').read_text().splitlines()]
    assert 'research_capacity_pause' in events and 'research_capacity_resumed' not in events
    assert [c['method'] for c in calls(home)].count('turn/start')==1 and pool.status()['active_shared_sessions']==0


def test_duplicate_role_does_not_interrupt_the_original_and_shutdown_seals_receipts(native):
    pool,home,root=native
    with ThreadPoolExecutor(max_workers=2) as workers:
        original=workers.submit(execute,pool,root,'owned',hold=True)
        eventually(lambda:(root/'owned/synthetic-committed.txt').exists())
        before=(root/'owned/research-events.jsonl').read_bytes()
        with pytest.raises(ValueError,match='already active'):
            execute(pool,root,'owned')
        assert (root/'owned/research-events.jsonl').read_bytes()==before
        assert not original.done() and pool.status()['active_shared_sessions']==1
        pool.close()
        with pytest.raises(RuntimeError,match='failed to produce'):
            original.result(timeout=10)
    assert json.loads((root/'owned/research-receipt.json').read_text())['exit_code']!=0
    assert pool.auth.proc is None
    with pytest.raises(RuntimeError,match='stopping'):
        execute(pool,root,'after-close')


def test_cancel_before_native_initialization_prevents_late_model_start(native):
    pool,home,root=native
    assert pool.cancel('stopped-before-start') is None
    with pytest.raises(engine.RunCancelled,match='stopped before'):
        execute(pool,root,'stopped-before-start')
    assert not [c for c in calls(home) if c['method'] in ('thread/start','turn/start','exec')]
    assert not (root/'stopped-before-start/research-prompt.txt').exists()


def test_delayed_duplicate_is_rejected_after_first_role_closes_and_receipt_is_removed(native,monkeypatch):
    # Hold the raw active phase stable while scheduling the delayed request;
    # opportunistic UI exports are independent of durable role admission.
    monkeypatch.setattr(engine,'refresh_committed_progress',lambda *a,**kw:None)
    pool,home,root=native
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/'duplicate';workspace.mkdir();(workspace/'hold').touch()
    engine.write(workspace/'run.json',{'question':'Fixture?','status':'researching'})
    runs.register_start('duplicate','Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    open_session=pool.open;count=0;entered=threading.Event();release=threading.Event()
    def late_open(*args,**kwargs):
        nonlocal count
        count+=1
        if count>1:
            entered.set();assert release.wait(8)
        return open_session(*args,**kwargs)
    monkeypatch.setattr(pool,'open',late_open)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def request():
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=15,trust_env=False) as client:
            return client.post('/api/runs/duplicate/execution',json={'role':'research'})
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first=workers.submit(request)
            eventually(lambda:(workspace/'synthetic-committed.txt').exists())
            duplicate=workers.submit(request)
            eventually(lambda:duplicate.done() or entered.is_set())
            (workspace/'hold').unlink()
            assert first.result(timeout=10).status_code==200
            original=(workspace/'research-receipt.json').read_bytes()
            release.set()
            assert duplicate.result(timeout=10).status_code==400
            assert (workspace/'research-receipt.json').read_bytes()==original
        # The persisted admission claim survives missing artifacts and a new
        # supervisor; a receipt-file check alone cannot establish this property.
        (workspace/'research-receipt.json').unlink()
        restarted=dashboard.Supervisor(registry=supervisor.registry,root=root)
        with pytest.raises(ValueError,match='already started'):
            restarted.execute_scientific('duplicate',{'role':'research'})
        assert len([c for c in calls(home) if c['method']=='thread/start'])==1
    finally:
        release.set();server.shutdown();server.server_close();thread.join(5)


@pytest.mark.parametrize('reaped',[False,True])
def test_fallback_cancellation_uses_birth_identity_and_never_captures_a_reused_pid(native,monkeypatch,reaped):
    from types import SimpleNamespace
    pool,_,root=native
    session=codex_execution.Session(pool,'birth','research',root,'gpt-6.1-sol','xhigh',{},root/'out',None,[],False,None,'file',{})
    session.process=SimpleNamespace(pid=12345,poll=lambda:0 if reaped else None)
    session.process_receipt={'pid':12345,'identity':'original-child-birth'}
    stopped=[]
    monkeypatch.setattr(codex_execution,'identity',lambda _:pytest.fail('Captured a replacement PID identity'))
    monkeypatch.setattr(codex_execution,'stop_tree',lambda record,**kw:stopped.append(record))
    session.interrupt()
    assert stopped==([] if reaped else [session.process_receipt])


def test_finish_closes_admission_before_a_late_native_start(native):
    pool,home,root=native
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/'closing';workspace.mkdir();engine.write(workspace/'run.json',{'status':'researching'})
    runs.register_start('closing','Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    try:
        assert supervisor.finish_execution('closing',{'cancelled':True})=={'key':'closing','cancelled':True}
        with pytest.raises(engine.RunCancelled,match='stopped before'):
            execute(pool,root,'closing')
        assert not [c for c in calls(home) if c['method']=='thread/start']
    finally:
        server.server_close()


def test_api_audit_uses_sol_xhigh_without_a_deadline(native,monkeypatch):
    pool,home,root=native
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool
    workspace=root/'unlimited';workspace.mkdir()
    engine.write(workspace/'run.json',{'question':'Synthetic audit?','status':'auditing','audit_budget_seconds':None})
    runs.register_start('unlimited','Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    captured=[]
    def scientific(*args,**kwargs):
        captured.append((args,kwargs))
        return {},{'model':args[2],'reasoning_effort':args[3],'timed_out':False}
    monkeypatch.setattr(engine,'scientific_session',scientific)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=10,trust_env=False) as client:
            response=client.post('/api/runs/unlimited/execution',json={'role':'audit'})
        assert response.status_code==200,response.text
        args,kwargs=captured[0]
        assert args[2:4]==('gpt-6.1-sol','xhigh')
        assert 'No audit time limit' in args[4]
        assert 'uncertainty_review' in args[4] and 'freshness policy' in args[4]
        assert args[5]['properties']['claim_checks']['items']['properties']['uncertainty_review']['required']
        assert len(captured) == 1
        assert kwargs['audit_timeout'] is None
    finally:
        server.shutdown();server.server_close();thread.join(5)


@pytest.mark.parametrize('role', ['research', 'audit'])
def test_http_execution_receives_recorded_research_state(native, role):
    pool,home,root=native
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/'continued';workspace.mkdir()
    engine.write(workspace/'research-state.json', {'references':[{'id':'W-old'}]})
    engine.write(workspace/'run.json', {'question':'Synthetic continuation?',
        'status':'researching' if role=='research' else 'auditing', 'minimum_papers':50,
        'research_state':{'continue_research':True,'sha256':'a'*64}})
    runs.register_start('continued','Synthetic continuation','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            response=client.post('/api/runs/continued/execution',json={'role':role})
        assert response.status_code==200,response.text
        request=next(c for c in calls(home) if c['method']=='turn/start')['params']
        prompt=request['input'][0]['text']
        assert 'research-state.json' in prompt
        assert 'gpt-6.1-sol'==response.json()['model'] and response.json()['reasoning_effort']=='xhigh'
        if role=='research':
            assert 'Continue research from this supplied state' in prompt
            assert 'No earlier experiment assets' not in prompt
        else:assert 'inherited findings and reviews were not counted as fresh work' in prompt
    finally:
        server.shutdown();server.server_close();thread.join(5)


@pytest.mark.parametrize('backend', ['shared', 'exec', 'exec_after_config_change'])
def test_continuation_preserves_research_thread_and_counts_only_new_responses(native, backend):
    pool,home,root = native
    if backend != 'shared': (home/'personal').touch()
    workspace=root/'resume';workspace.mkdir()
    _, first=execute(pool,root,'resume')
    original=(workspace/'research-receipt.json').read_bytes()
    if backend == 'exec_after_config_change':
        (home/'personal').unlink()
    _, second=engine.scientific_session(workspace,'correction','gpt-6.1-sol','xhigh','Synthetic continuation',{},
        executable=str(root/'codex'),execution=pool,run_key='resume',round_index=1,
        resume_thread_id=first['thread_id'],expected_backend=first['backend'])
    assert first['thread_id'] == second['thread_id']
    assert first['backend'] == second['backend']
    assert second['usage']['totals']['input_tokens'] == 100
    assert second['thread_usage']['totals']['input_tokens'] == 200
    assert (workspace/'research-receipt.json').read_bytes() == original
    assert (workspace/'rounds/001/correction-receipt.json').is_file()
    _, audit=engine.scientific_session(workspace,'audit','gpt-6.1-sol','xhigh','Fresh synthetic audit',{},
        executable=str(root/'codex'),execution=pool,run_key='resume',round_index=1)
    assert audit['thread_id'] != first['thread_id']
    if backend == 'exec_after_config_change':
        assert audit['backend'] == codex_execution.SHARED
        run_dashboard(root, {'run': {'selection_method': 'coverage-guided'}, 'profile': {'roles': {'correction_001': second}}}, '''
assert.match(coverageTokenHtml(graph), /Isolated Codex process · resumed research conversation/);
assert.match(coverageTokenHtml(graph), /Continuation kept the original isolated backend/);
''')
    if backend == 'shared':
        methods=[c['method'] for c in calls(home)]
        assert methods.count('thread/start')==2 and methods.count('thread/resume')==1
    else:
        command=next(c['params']['argv'] for c in calls(home) if c['method']=='exec' and 'resume' in c['params']['argv'])
        assert command.index('resume') < command.index('--output-schema')
        assert '--approve-for-me' not in command and 'approval_policy="never"' in command
        assert 'default_permissions="canary-verification"' in command
    assert second['writable_output_directory'] == 'rounds/001/correction-work'
    assert audit['writable_output_directory'] == 'rounds/001/audit-work'


@pytest.mark.parametrize('config_changes, damaged_receipt', [(False, None), (True, None), (False, 'null'), (False, '[]')])
def test_http_correction_round_is_leased_once_and_resumes_only_server_owned_thread(native, config_changes, damaged_receipt):
    pool,home,root=native
    server=dashboard.make_server(0,registry=root/'registry.json',root=root)
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    workspace=root/'round-http';workspace.mkdir()
    manifest={'question':'Synthetic HTTP correction?','status':'researching','minimum_papers':1,'max_correction_rounds':1}
    engine.write(workspace/'run.json',manifest)
    runs.register_start('round-http','Fixture','',kind='question',bundle=str(workspace),status='running',path=supervisor.registry)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            if config_changes:
                (home/'personal').touch()
            first=client.post('/api/runs/round-http/execution',json={'role':'research'}).raise_for_status().json()
            if config_changes:
                (home/'personal').unlink()
            manifest.update(status='correcting',correction_round=1)
            engine.write(workspace/'run.json',manifest)
            engine.write(workspace/'rounds/001/correction-input.json',{'claim_ids':['C1','C2']})
            if damaged_receipt:
                (workspace/'research-receipt.json').write_text(damaged_receipt, encoding='utf-8')
            for body in ({'role':'correction'}, {'role':'correction','round':2}, {'role':'correction','round':True},
                         {'role':'correction','round':1,'thread_id':'another-thread'}):
                assert client.post('/api/runs/round-http/execution',json=body).status_code==400
            second=client.post('/api/runs/round-http/execution',json={'role':'correction','round':1})
            if damaged_receipt:
                assert second.status_code == 503 and second.json()['code'] == 'continuation_unavailable'
                receipt = engine.read(workspace/'rounds/001/correction-receipt.json')
                assert receipt['startup_error']['code'] == 'continuation_unavailable'
                assert receipt['thread_id'] is None
                assert [c['method'] for c in calls(home)].count('thread/start') == 1
                assert not any(correction_turn(c) for c in calls(home))
                return
            assert second.status_code==200,second.text
            jsonschema.validate(second.json(),api_contract.schemas()['ExecutionReceipt'])
            assert second.json()['thread_id']==first['thread_id']
            assert second.json()['backend']==first['backend']==(codex_execution.LEGACY if config_changes else codex_execution.SHARED)
            if config_changes:
                [argv] = [c['params']['argv'] for c in calls(home)
                          if c['method'] == 'exec' and 'resume' in c['params']['argv']]
                shape = engine.read(Path(argv[argv.index('--output-schema') + 1]))
            else:
                [shape] = [c['params']['outputSchema'] for c in calls(home) if correction_turn(c)]
            assert shape == engine.protocol.completion_schema('rounds/001/correction-work/correction.json')
            assert engine.read(workspace/'rounds/001/correction-schema.json')['properties']['responses']['minItems'] == 2
            assert client.post('/api/runs/round-http/execution',json={'role':'correction','round':1}).status_code==400
            # Issue #187: the session's progress export records the phase as runtime_status; the tools stay closed.
            recorded=engine.read(workspace/'run.json')
            assert (recorded['status'],recorded['runtime_status'])==('in_progress','correcting')
            for action,body in (('discover',{'plan':{}}),('acquire',{'ids':['W2']}),('finalize',{'investigation':{}})):
                refused=client.post('/api/runs/round-http/tools/'+action,json=body)
                assert refused.status_code==400 and refused.json()['error'].startswith(action+' is closed during correction: '),refused.text
    finally:
        server.shutdown();server.server_close();thread.join(5)



@pytest.mark.parametrize('interruption', ['failed-session', 'missing-reply', 'worker-stopped', 'cancelled'])
def test_interrupted_premise_audit_keeps_pre_audit_claims_and_resumes(native, interruption):
    from test_corrections import premise_failure_fixture

    pool, home, root = native
    fixture = root/'fixture'
    fixture.mkdir()
    _, _, audit, verdict = premise_failure_fixture(fixture)
    names = ('investigation.json', 'question-plan.json', 'selection.json', 'reviewed-papers.json',
             'papers/W1.txt', 'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    interruptions = {
        'failed-session': {'terminal_error': {'message': 'Synthetic stream disconnected',
                                               'codex_error_info': {'responseStreamDisconnected': {'httpStatusCode': None}}}},
        'missing-reply': {'omit_response': True},
        'worker-stopped': {'stream_reconnects': 0, 'hold_after_reconnects': True},
        'cancelled': {'stream_reconnects': 0, 'hold_after_reconnects': True},
    }
    engine.write(home/'scripted.json', {
        'research': [{'files': {name: (fixture/name).read_text() for name in names},
                      'response': engine.read(fixture/'investigation.json')}],
        'audit': [{'response': audit}, interruptions[interruption], {'response': verdict}],
    })
    server = dashboard.make_server(0, registry=root/'registry.json', root=root/'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth, supervisor.execution = pool.auth, pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', timeout=20, trust_env=False) as client:
            started = client.post('/api/runs', json={'spec': {'question': 'Synthetic premise retry?', 'retrieval': {'target_papers': 1},
                                                             'audit': {'max_correction_rounds': 0}}}).raise_for_status().json()
            key = started['key']
            route = '/api/runs/' + key
            workspace = Path(started['bundle'])

            def state():
                return client.get(route).raise_for_status().json()

            def finished():
                return eventually(lambda: not state()['live'], timeout=25)

            if interruption in ('worker-stopped', 'cancelled'):
                eventually(lambda: (workspace/'rounds/001/audit-events.jsonl').is_file(), timeout=25)
                if interruption == 'cancelled':
                    client.post(route+'/cancel', json={}).raise_for_status()
                else:
                    import signal
                    supervisor.owned[key].send_signal(signal.SIGKILL)
            finished()
            if interruption == 'worker-stopped':
                assert eventually(lambda: state().get('can_resume_finalization'), timeout=25)
                client.post(route+'/resume-finalization', json={}).raise_for_status()
                finished()
            stopped = state()
            graph = client.get(route+'/research').raise_for_status().json()['research']['answer']
            assert [c['id'] for c in graph['claims']] == ['C3']
            assert 'premise_audits' not in graph['verification']
            if interruption == 'cancelled':
                assert stopped['status'] == 'cancelled' and not stopped['can_resume']
                assert graph['verification']['stopped']['status'] == 'cancelled'
                return
            jsonschema.validate(stopped['capacity_hold'], {'$ref': '#/components/schemas/CapacityHold',
                                                           'components': {'schemas': api_contract.schemas()}})
            assert stopped['status'] == 'capacity_paused' and stopped['can_resume']
            assert stopped['capacity_hold']['reason'] == 'premise_audit_interrupted'
            assert client.get(route+'/bundle').raise_for_status().json()['bundle']['state'] == 'running'
            run_dashboard(root, graph, """
assert.match(capacityPauseHtml({capacity_hold:{reason:'premise_audit_interrupted',message:'Interrupted'}}, {}),
             /Resume to start a fresh premise audit/);
""")
            if interruption == 'failed-session':
                with (workspace/'rounds/001/audit-stderr.log').open('a') as log:
                    log.write('Synthetic closing diagnostics from the interrupted session.\n')
            client.post(route+'/resume', json={}).raise_for_status()
            finished()
            final = client.get(route+'/bundle').raise_for_status().json()
            assert final['bundle']['state'] == 'finished'
            graph = final['research']['answer']
            assert [c['id'] for c in graph['claims']] == ['C2', 'C3']
            [audit] = graph['verification']['premise_audits']
            assert audit['round'] == 2 and audit['checks'][0]['assessment'] == 'supported'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('invalid_row', [False, True], ids=['missing-decision', 'malformed-decision'])
def test_partial_premise_reply_retains_bound_judgments_and_resumes(native, invalid_row, capsys):
    from canary import mcp_server
    from test_corrections import audit_for, premise_failure_fixture

    pool, home, root = native
    fixture = root/'fixture'
    fixture.mkdir()
    _, _, _, reply = premise_failure_fixture(fixture)
    raw = engine.read(fixture/'investigation.json')
    for identifier in ('C4', 'C5'):
        raw['claims'].append(dict(raw['claims'][1], id=identifier, text=f'Synthetic claim {identifier}.'))
        raw['claim_links'].append(dict(raw['claim_links'][0], id=f'L{identifier}', to_claim_id=identifier))
    engine.write(fixture/'investigation.json', raw)
    audit = audit_for(engine.bind_payload(fixture))
    audit['claim_checks'][0].update(assessment='correction_needed', issue_types=['missing_scope'])
    [supported] = reply['checks']
    needed = dict(supported, claim_id='C4', assessment='needs_premise', reason='C4 requires the comparison in C1.')
    checks = [needed, dict(supported, claim_id='C5', reason='The source directly supports C5.')]
    if invalid_row:
        checks.append(dict(supported, passage_ids=[None]))
    names = ('investigation.json', 'question-plan.json', 'selection.json', 'reviewed-papers.json',
             'papers/W1.txt', 'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    engine.write(home/'scripted.json', {
        'research': [{'files': {name: (fixture/name).read_text() for name in names}, 'response': raw}],
        'audit': [{'response': audit}, {'response': {'checks': checks}, 'receipt': 'valid'}, {'response': reply}],
    })
    server = dashboard.make_server(0, registry=root/'registry.json', root=root/'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth, supervisor.execution = pool.auth, pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', timeout=20, trust_env=False) as client:
            started = client.post('/api/runs', json={'spec': {'question': 'Synthetic premise retry?', 'retrieval': {'target_papers': 1},
                                                             'audit': {'max_correction_rounds': 0}}}).raise_for_status().json()
            key = started['key']
            route = '/api/runs/' + key
            workspace = Path(started['bundle'])

            def state():
                return client.get(route).raise_for_status().json()

            assert eventually(lambda: not state()['live'], timeout=25)
            assert state()['status'] == 'capacity_paused' and state()['can_resume']
            research = client.get(route+'/research').raise_for_status().json()
            graph = research['research']['answer']
            assert [c['id'] for c in graph['claims']] == ['C3', 'C5']
            withheld = {r['claim']['id']: r for r in graph['withheld_claims']}
            assert 'Premise verification pending' in withheld['C2']['reason']
            assert needed['reason'] in withheld['C4']['reason']
            [attempt] = graph['verification']['premise_audits']
            assert [(c['claim_id'], c['assessment']) for c in attempt['checks']] == [
                ('C4', 'needs_premise'), ('C5', 'supported')]
            [pending] = attempt['pending_checks']
            assert (pending['claim_id'], pending['excluded_premise_ids'], pending['evidence_ids'],
                    pending['linked_passage_ids']) == ('C2', ['C1'], ['E1'], ['W1-p0001'])
            assert pending['claim_snapshot_sha256'] == withheld['C2']['final_check']['claim_snapshot_sha256']
            jsonschema.validate(graph['verification'], api_contract.schemas()['VerificationSummary'])
            capsys.readouterr()
            assert cli.main(['bundle', key, '--port', str(server.server_port)]) == 0
            assert json.loads(capsys.readouterr().out)['research']['answer']['verification'] == graph['verification']
            contract = client.get('/openapi.json').raise_for_status().json()
            jsonschema.validate(research, mcp_server.tool_catalog(contract)['canary_research']['tool'].outputSchema)
            run_dashboard(root, graph, '''
assert.match(verificationHtml(graph), /Premise verification pending.*C2/);
assert.match(withheldClaimsHtml(graph), /C4 requires the comparison in C1/);
''')

            first = engine.read(workspace/'rounds/001/premise-audit-input.json')
            resumed_path = workspace/'rounds/002/premise-audit-input.json'
            hold = workspace/'hold'
            hold.touch()
            try:
                client.post(route+'/resume', json={}).raise_for_status()
                assert eventually(resumed_path.is_file, timeout=25)
                assert engine.read(resumed_path) == dict(first, excluded_premises={'C2': ['C1']})
            finally:
                hold.unlink()
            assert eventually(lambda: not state()['live'], timeout=25)
            final = client.get(route+'/bundle').raise_for_status().json()
            assert final['bundle']['state'] == 'finished'
            graph = final['research']['answer']
            assert [c['id'] for c in graph['claims']] == ['C2', 'C3', 'C5']
            assert needed['reason'] in next(r['reason'] for r in graph['withheld_claims'] if r['claim']['id'] == 'C4')
            first_audit, resumed_audit = graph['verification']['premise_audits']
            assert first_audit == attempt
            [resolved] = resumed_audit['checks']
            assert resumed_audit.get('pending_checks') is None
            assert resolved['claim_id'] == 'C2' and resolved['assessment'] == 'supported'
            assert resolved['claim_snapshot_sha256'] == pending['claim_snapshot_sha256']
            run_dashboard(root, graph, "assert.doesNotMatch(verificationHtml(graph), /Premise verification pending/);")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('reworded', [False, True], ids=['unchanged-claim', 'reworded-claim'])
def test_fourth_audit_checkpoints_only_flagged_claims_and_continues_on_frozen_sources(native, monkeypatch, reworded):
    from copy import deepcopy
    from canary import bundle_connectors, bundle_encoding, mcp_server
    from test_corrections import audit_for, response, two_claims

    pool, home, root = native
    monkeypatch.setattr(engine, 'CAPACITY_PAUSE_SECONDS', .01)
    monkeypatch.setattr(engine, 'CAPACITY_PAUSE_BOUND_SECONDS', .03)
    fixture = root/'fixture'
    fixture.mkdir()
    two_claims(fixture, rounds=3)
    raw = engine.read(fixture/'investigation.json')
    raw['claims'].append(dict(raw['claims'][1], id='C3', text='A dependent synthetic finding.', evidence_ids=['E2']))
    raw['evidence'].append(dict(raw['evidence'][0], id='E2', premise_claim_ids=['C1']))
    raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'C3',
        'kind': 'dependency', 'spec': 'structural:moderate:outward', 'reason': 'C3 uses C1 as a premise.',
        'uncertainty': raw['claims'][0]['uncertainty'], 'evidence_ids': ['E1']}]
    kept = {'text': 'A summary of the independent finding.', 'claim_ids': ['C2']}
    omitted = {'text': 'A summary of the premise and dependent finding.', 'claim_ids': ['C1', 'C3']}
    raw['executive_summary'] = [kept, omitted]
    engine.write(fixture/'investigation.json', raw)
    payload = engine.bind_payload(fixture)
    supported = audit_for(payload)
    supported['evidence_checks'].append(dict(supported['evidence_checks'][0], evidence_id='E2'))
    flagged = deepcopy(supported)
    flagged['claim_checks'][0].update(assessment='correction_needed', issue_types=['missing_scope'])
    fourth_audit = deepcopy(flagged)
    fourth_audit['claim_checks'][0]['reason'] = 'Synthetic C1 leaves out the study population.'
    dispute = response(payload, 'dispute')
    repair = response(payload, 'revise' if reworded else 'dispute')
    repair['investigation']['executive_summary'] = [kept]
    premise_check = {'claim_id': 'C3', 'excluded_premise_ids': ['C1'], 'assessment': 'supported',
                     'reason': 'The source supports this finding on its own.', 'passage_ids': ['W1-p0001']}
    premise_pause = [{'capacity': {'rounds/004/audit-work/audit.json': '{}'}}]*3 if reworded else []
    names = ('investigation.json', 'question-plan.json', 'selection.json', 'reviewed-papers.json',
             'papers/W1.txt', 'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    engine.write(home/'scripted.json', {
        'research': [{'files': {name: (fixture/name).read_text() for name in names}, 'response': raw}],
        'audit': [{'response': flagged}]*3 + [{'response': fourth_audit}] + premise_pause
                 + [{'response': {'checks': [premise_check]}}, {'response': supported}],
        'correction': [{'response': dispute}]*3
                      + [{'capacity': {'rounds/004/correction.json': '{}'}}]*3 + [{'response': repair}],
    })
    server = dashboard.make_server(0, registry=root/'registry.json', root=root/'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth, supervisor.execution = pool.auth, pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_port
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=20, trust_env=False) as client:
            start = client.post('/api/runs', json={'spec': {'question': 'Synthetic fixture question?',
                                                          'retrieval': {'target_papers': 1}}})
            run = '/api/runs/' + start.raise_for_status().json()['key']

            def finished(path):
                return eventually(lambda: not client.get(path).raise_for_status().json()['live'], timeout=25)

            finished(run)
            if reworded:
                paused = client.get(run).raise_for_status().json()
                assert paused['status'] == 'capacity_paused' and paused['capacity_hold']['role'] == 'audit'
                client.post(run+'/resume', json={}).raise_for_status()
                finished(run)
            result = client.get(run+'/bundle').raise_for_status().json()
            graph = result['research']['answer']
            pending = {'round_limit': 3, 'audit_round': 3, 'claim_ids': ['C1']}
            assert graph['verification']['pending_correction'] == pending
            assert graph['verification']['failure'] is None
            assert result['bundle']['execution']['status'] == 'partial'
            assert 'retention' not in result['bundle']
            assert [c['id'] for c in graph['claims']] == ['C2', 'C3']
            assert graph['executive_summary'] == [kept]
            assert not graph['claim_links']
            assert next(e for e in graph['evidence'] if e['id'] == 'E2')['premise_claim_ids'] == []
            withheld, = graph['withheld_claims']
            assert withheld['claim']['id'] == 'C1'
            [premise_audit] = graph['verification']['premise_audits']
            assert premise_audit['checks'][0]['reason'] == premise_check['reason']
            assert withheld['final_check']['assessment'] == 'correction_needed'
            assert 'leaves out the study population' in withheld['reason']
            markdown = client.get(run+'/bundle/artifacts/answer.md').raise_for_status().text
            assert 'Correction round limit reached (3)' in markdown
            assert 'Pending claim IDs from audit round 3: C1' in markdown
            run_dashboard(root, graph, r"""
assert.match(verificationHtml(graph), /Correction round limit reached \(3\)/);
assert.match(verificationHtml(graph), /data-qa-claim="C1"/);
assert.match(verificationHtml(graph), /data-action="continue-corrections"/);
assert.match(withheldClaimsHtml(graph), /leaves out the study population/);
""")
            tools = mcp_server.tool_catalog(client.get('/openapi.json').raise_for_status().json())
            assert 'canary_continue_corrections' in tools

            # CLI, dashboard and MCP share this single API action.
            key = start.json()['key']
            command = [sys.executable, '-m', 'canary.cli', 'runs', 'continue-corrections', key, '--port', str(port)]
            started = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
            jsonschema.validate(started, api_contract.schemas()['CorrectionContinuationStarted'])
            assert started['from'] == key
            assert started['key'] != key
            child = '/api/runs/' + started['key']
            finished(child)
            paused = client.get(child).raise_for_status().json()
            assert paused['status'] == 'capacity_paused' and paused['can_resume'], paused
            assert (paused['capacity_hold']['role'], paused['capacity_hold']['round']) == ('correction', 4)
            paused_answer = client.get(child+'/research').raise_for_status().json()['research']['answer']
            assert [c['id'] for c in paused_answer['claims']] == ['C2', 'C3']
            assert [r['claim']['id'] for r in paused_answer['withheld_claims']] == ['C1']
            assert paused_answer['executive_summary'] == [kept]
            paused_receipt = client.get(child+'/bundle/artifacts/rounds/004/correction-receipt.json').raise_for_status().json()
            # The continuation keeps the investigation schema its run started with.
            schema_file = '/bundle/artifacts/investigation-schema.json'
            assert (client.get(child+schema_file).raise_for_status().json()
                    == client.get(run+schema_file).raise_for_status().json())
            client.post(child+'/resume', json={}).raise_for_status()
            finished(child)
            research = client.get(child+'/research').raise_for_status().json()
            jsonschema.validate(research, tools['canary_research']['tool'].outputSchema)
            updated = research['research']['answer']
            assert updated['verification']['failure'] is None, updated['verification']
            assert updated['verification']['continued_from'] == {'key': key, 'audit_round': 3}
            assert 'pending_correction' not in updated['verification']
            assert 'premise_audits' not in updated['verification']
            assert [c['id'] for c in updated['claims']] == ['C1', 'C2', 'C3']
            assert updated['claims'][0]['text'] == repair['investigation']['claims'][0]['text']
            assert not updated['withheld_claims']
            assert updated['claim_links'] == raw['claim_links']
            assert next(e for e in updated['evidence'] if e['id'] == 'E2')['premise_claim_ids'] == ['C1']
            expected = [kept] if reworded else [kept, omitted]
            assert updated['executive_summary'] == expected
            notes = updated['verification']['summary_notes']
            assert any('Checkpoint summary paragraph 2 (audit round 3)' in note
                       and ('C1' if reworded else 'restored after audit round 4') in note for note in notes)
            connector = next(iter(bundle_connectors.EXPORTERS))
            exported = bundle_encoding.expand(client.get(f'{child}/exports/{connector}').raise_for_status().json())
            assert exported['result']['summary'] == '\n\n'.join(row['text'] for row in expected)
            assert all(note in exported['result']['limitations'] for note in notes)
            run_dashboard(root, updated, """
const html=answerHtml({status:'complete'}, {answer:graph});
assert.match(html, /aria-label="Summary audit notes"/);
for (const note of graph.verification.summary_notes) assert.ok(html.includes(note));
for (const paragraph of graph.executive_summary) assert.ok(html.includes(paragraph.text));
""")
            rounds = updated['claim_revisions']
            assert [(r['kind'], r['round']) for r in rounds[-2:]] == [('correction', 4), ('audit', 4)]
            assert rounds[-2]['investigation']['executive_summary'] == [kept]
            assert rounds[-2]['payload']['executive_summary'] == expected
            checks = rounds[-1]['audit']['claim_checks']
            assert (checks[0]['statement_sha256'] != withheld['final_check']['statement_sha256']) == reworded
            assert rounds[-1]['receipt']['thread_id'] != rounds[-2]['receipt']['thread_id']
            assert rounds[-2]['receipt']['thread_id'] == paused_receipt['thread_id']
            assert client.get(run+'/research').raise_for_status().json()['research']['answer'] == graph
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('omission, expected_note', [
    ('missing_claim', 'missing claims C1'),
    ('unbound_summary', 'executive summary paragraph without claim IDs'),
    ('gap', 'the final response omitted gap G1'),
])
def test_actual_api_worker_runs_research_correction_fresh_audit_and_retains_history(native, monkeypatch, omission, expected_note):
    import io
    from types import SimpleNamespace
    import zipfile
    from test_corrections import prepared, response, audit_for
    from canary import bundle_encoding, compact_bundle, corrections

    pool,home,root=native
    offset = 0
    seal = pool.seal_correction

    def seal_after_seventy_minutes(correction):
        nonlocal offset
        offset = 4200
        return seal(correction)

    # Advance only the execution clock when the synthetic correction finishes.
    monkeypatch.setattr(codex_execution, 'time', SimpleNamespace(monotonic=lambda: time.monotonic() + offset))
    monkeypatch.setattr(pool, 'seal_correction', seal_after_seventy_minutes)
    fixture=root/'fixture';fixture.mkdir();payload,_=prepared(fixture,rounds=1)
    raw=json.loads((fixture/'investigation.json').read_text())
    corrected=response(payload)
    proposed,_=corrections.apply(payload,engine.read(fixture/'audit.json',{'claim_checks':[]} ),corrected)
    # A fresh bound projection supplies the second auditor's current claim IDs.
    revised=engine.bind_payload(fixture,investigation=proposed)
    names=['investigation.json','question-plan.json','selection.json','reviewed-papers.json','papers/W1.txt',
        'texts/W1.txt','passages/W1.jsonl','download-receipts/W1.json']
    stub = dict(raw, scope_note='Full report saved in investigation.json.')
    if omission == 'missing_claim':
        stub.update(claims=[], evidence=[])
    if omission == 'unbound_summary':
        stub['executive_summary'] = [*raw['executive_summary'], {'text': 'Unbound paragraph.', 'claim_ids': []}]
    if omission == 'gap':
        stub['gaps'] = []
    engine.write(home/'scripted.json',{'research':[{'files':{n:(fixture/n).read_text() for n in names},'response':stub}],
        'audit':[{'response':audit_for(payload,'correction_needed')},{'response':audit_for(revised)}],
        'correction':[{'response':corrected}]})
    server=dashboard.make_server(0,registry=root/'registry.json',root=root/'data')
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            started=client.post('/api/runs',json={'spec':{'question':'Synthetic fixture question?',
                'retrieval':{'target_papers':1},'audit':{'max_correction_rounds':1}}})
            assert started.status_code==201,started.text
            key=started.json()['key']
            def finished():
                row=client.get('/api/runs/'+key).json()
                return row if not row.get('live',True) else None
            row=eventually(finished,timeout=25)
            result=client.get('/api/runs/'+key+'/bundle').json()
            graph=result['research']['answer']
            assert graph['verification']['failure'] is None,(row,result)
            assert graph['verification']['correction_rounds']==1
            contents = client.get(f'/api/runs/{key}/bundle/archive').raise_for_status().content
            with zipfile.ZipFile(io.BytesIO(contents)) as archive:
                saved = bundle_encoding.expand(json.loads(archive.read(compact_bundle.NAME)))
            exported = saved['method_metadata']['canary_view']['answer']
            assert exported['verification'].get('stopped') is None
            [correction] = [r for r in exported['claim_revisions'] if r['kind'] == 'correction']
            receipt = correction['receipt']
            assert receipt['exit_code'] == 0 and not receipt['timed_out']
            assert receipt['correction']['stop_reason'] is None
            assert graph['claims'][0]['text'].startswith('Revised')
            assert graph['source_checks'][0]['assessment']=='supported'
            assert graph['claim_revisions'][0]['investigation']==raw
            assert result['bundle']['retention']['mode']=='bundle_only'
            for name, expected in [('investigation.json',raw),('research-response.json',stub)]:
                assert client.get(f'/api/runs/{key}/bundle/artifacts/{name}').raise_for_status().json()==expected
            roles=result['research']['profile']['roles']
            assert expected_note in roles['research']['research_output_note']
            run_dashboard(root, dict(result['research'], expected_note=expected_note), r'''
const html=answerHtml(graph.run,graph);
assert.match(html,/Canary used the saved investigation/);
assert.ok(html.includes(graph.expected_note));
assert.match(html,/Synthetic missing comparator/);
assert.match(html,/Revised synthetic attributed source record/);
''')
            assert sum(r['tokens']['input_tokens'] for r in roles.values())==400
            assert roles['audit_000']['writable_output_directory'] == 'rounds/000/audit-work'
            assert receipt['writable_output_directory'] == 'rounds/001/correction-work'
            run_dashboard(root, result['research'], '''
assert.match(coverageTokenHtml(graph),/Frozen inputs are read-only to the session/);
assert.ok(coverageTokenHtml(graph).includes('rounds/001/correction-work'));
''')
            recorded=calls(home)
            assert len([c for c in recorded if c['method']=='thread/start'])==3
            assert len([c for c in recorded if c['method']=='thread/resume'])==1
            assert all(c['params']['model']=='gpt-6.1-sol' for c in recorded if c['method']=='thread/start')
    finally:
        server.shutdown();server.server_close();thread.join(5)


@pytest.mark.parametrize('completion, omission', [
    ('clarification', None),
    ('decline', None),
    ('caveat_only', None),
    ('unused_evidence', None),
    ('referenced_evidence', None),
    ('repaired_summary', None),
    ('dropped_claim', 'claim C2'),
    ('dropped_result_reference', 'reference links on study result SR1'),
    ('dropped_result_passage', 'passage links on study result SR1 field value'),
    ('dropped_result_field', 'passage links on study result SR1 field value'),
    ('short_self_reference', 'executive summary referencing missing claims C1'),
    ('dropped_study', 'study S1'),
    ('dropped_study_report', 'report W1 on study S1'),
    ('dropped_claim_link', 'claim link L1'),
    ('dropped_synthesis', 'synthesis Y1'),
    ('unrecoverable_self_reference', None),
])
def test_actual_api_worker_selects_complete_research_for_audit(native, monkeypatch, completion, omission):
    from copy import deepcopy
    from test_corrections import prepared, audit_for
    from test_study_table import study
    from test_synthesis import synthesis_record

    pool, home, root = native
    fixture = root / 'fixture'
    fixture.mkdir()
    payload, _ = prepared(fixture, rounds=0)
    final = engine.read(fixture / 'investigation.json')
    draft = deepcopy(final)
    scientific_records = ('claims', 'evidence', 'studies', 'study_results', 'claim_links', 'syntheses')
    reconciled_records = {'dropped_study': 'studies', 'dropped_claim_link': 'claim_links',
                          'dropped_synthesis': 'syntheses'}
    short_reply = completion in ('short_self_reference', 'unrecoverable_self_reference')
    incomplete = completion == 'unrecoverable_self_reference'
    record_omission = short_reply or completion in reconciled_records or completion == 'dropped_study_report'
    if completion == 'clarification':
        final.update(executive_summary=[], claims=[], evidence=[], gaps=[], residue=[],
                     clarification={'question': 'Which measure?', 'reason': 'The measure is unspecified.'})
    elif completion == 'decline':
        final.update(executive_summary=[], claims=[], evidence=[], studies=[], study_results=[],
                     gaps=[], residue=[], decline={'reason': 'model_safety'})
    elif completion == 'caveat_only':
        final.update(executive_summary=[], claims=[], evidence=[], studies=[], study_results=[],
                     gaps=[], residue=[])
        draft = deepcopy(final)
        final['caveats'] = ['The requested review was declined for safety reasons.']
        payload = dict(payload, claims=[])
    elif completion in ('unused_evidence', 'referenced_evidence'):
        draft['evidence'].append(dict(draft['evidence'][0], id='E2', passage_ids=[]))
        if completion == 'referenced_evidence':
            draft['claims'][0]['evidence_ids'].append('E2')
    elif completion in ('repaired_summary', 'dropped_claim'):
        draft['executive_summary'][0]['claim_ids'] = []
        if omission:
            draft['claims'].append(dict(draft['claims'][0], id='C2', text='A second synthetic source record.'))
    else:
        result_schema = engine.protocol.investigation_schema()['properties']['study_results']['items']
        fields = dict.fromkeys(result_schema['properties']['fields']['properties'])
        fields['value'] = {'text': 'Synthetic result.', 'passage_ids': ['W1-p0001']}
        draft['study_results'] = [{'id': 'SR1', 'reference_ids': ['W1'], 'result_type': 'qualitative',
                                  'fields': fields, 'version_or_cohort_note': '', 'study_id': None, 'compares_randomised_arms': None,
                                  'outcome': None, 'outcome_result': None}]
        draft['claims'][0]['study_result_ids'] = ['SR1']
        final = deepcopy(draft)
        if completion == 'dropped_result_reference':
            final['study_results'][0]['reference_ids'] = []
        elif completion == 'dropped_result_passage':
            final['study_results'][0]['fields']['value']['passage_ids'] = []
        elif completion == 'dropped_result_field':
            final['study_results'][0]['fields']['value'] = None
        if record_omission:
            draft['studies'] = [study(citation='Synthetic study', characteristics=dict(dict.fromkeys(study()['characteristics']), allocation=study()['characteristics']['allocation']),
                groups=[], planned_variables=[], reports=[{'reference_id': 'W1', 'kind': 'primary', 'status': 'confirmed',
                                                           'basis': 'Synthetic report.', 'passage_ids': ['W1-p0001']}])]
            draft['study_results'][0]['study_id'] = 'S1'
            draft['claims'].append(dict(deepcopy(draft['claims'][0]), id='C2', text='A second synthetic finding.'))
            draft['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'C2', 'kind': 'coupling',
                'spec': 'structural:moderate:balanced', 'reason': 'Both claims describe the same report.',
                'uncertainty': draft['claims'][0]['uncertainty'], 'evidence_ids': ['E1']}]
            draft['syntheses'] = [synthesis_record(outcome=None, study_result_ids=['SR1'])]
            final = deepcopy(draft)
            if short_reply:
                final.update(dict.fromkeys(scientific_records, []),
                             scope_note='The linked [investigation.json](investigation.json) contains 2 claims, 1 study and 1 typed result.')
                if incomplete:
                    final['executive_summary'].append({'text': 'See the saved investigation.', 'claim_ids': []})
                    draft = dict(final, scope_note='The complete research is in [investigation.json](investigation.json).')
            elif completion == 'dropped_study_report':
                final['studies'][0]['reports'] = []
            else:
                final[reconciled_records[completion]] = []
    if omission and not incomplete:
        payload = engine.bind_payload(fixture, investigation=draft)
    for record in (draft, final):
        jsonschema.validate(record, engine.protocol.investigation_schema())
    names = ('question-plan.json', 'selection.json', 'reviewed-papers.json', 'papers/W1.txt',
             'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    files = {name: (fixture / name).read_text() for name in names}
    files['investigation.json'] = json.dumps(draft)
    engine.write(home / 'scripted.json', {'research': [{'files': files, 'response': final}],
                                        'audit': [{'response': audit_for(payload)}]})
    audit_inputs = []
    open_session = pool.open

    def observe_audit(key, role, workspace, *args, **kwargs):
        if role == 'audit':
            audit_inputs.append(engine.read(workspace / 'audit-input.json'))
        return open_session(key, role, workspace, *args, **kwargs)

    monkeypatch.setattr(pool, 'open', observe_audit)
    server = dashboard.make_server(0, registry=root / 'registry.json', root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth = pool.auth
    supervisor.execution = pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', timeout=20, trust_env=False) as client:
            started = client.post('/api/runs', json={'spec': {'question': 'Synthetic fixture question?',
                'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': 0}}})
            assert started.status_code == 201, started.text
            key = started.json()['key']
            eventually(lambda: not client.get('/api/runs/' + key).json().get('live', True), timeout=25)
            result = client.get('/api/runs/' + key + '/bundle').raise_for_status().json()
            graph = result['research']['answer']
            kept_saved = omission or incomplete
            saved_name = 'investigation.json' if kept_saved else 'research-saved-investigation.json'
            final_name = 'research-response.json' if kept_saved else 'investigation.json'
            for name, expected in [(saved_name, draft), (final_name, final)]:
                assert client.get(f'/api/runs/{key}/bundle/artifacts/{name}').raise_for_status().json() == expected
            note = result['research']['profile']['roles']['research']['research_output_note']
            if short_reply:
                assert 'executive summary referencing missing claims C1' in note
            elif omission:
                assert f'used the saved investigation because the final response omitted {omission}' in note
            else:
                assert 'used the final research response' in note
            if incomplete:
                assert result['research']['run']['status'] == 'failed' and not audit_inputs
                assert not graph.get('claims')
                expected_text = 'Available outputs were preserved.'
            elif completion in ('clarification', 'decline'):
                assert result['research']['run']['status'] == ('declined' if completion == 'decline' else 'needs_clarification')
                assert graph['audit']['status'] == 'not_run' and not graph['claims']
                assert len([call for call in calls(home) if call['method'] == 'thread/start']) == 1
                expected_text = 'Declined for safety' if completion == 'decline' else 'Clarification needed'
            elif completion == 'caveat_only':
                run = result['research']['run']
                assert run['status'] in ('complete', 'partial') and run.get('decline') is None
                assert run['answered'] is False
                assert not graph['claims'] and final['caveats'][0] in graph['caveats']
                assert len([call for call in calls(home) if call['method'] == 'thread/start']) == 2
                expected_text = 'No grounded answer is available yet.'
            else:
                assert graph['verification']['failure'] is None
                subject = draft if omission else final
                assert [claim['id'] for claim in graph['claims']] == [claim['id'] for claim in subject['claims']]
                assert not graph['withheld_claims']
                assert graph['source_checks'][0]['assessment'] == 'supported'
                research = graph['claim_revisions'][0]
                assert research['investigation'] == subject
                assert not research['payload']['mechanical_audit']['claim_blocking_issues']
                if record_omission:
                    [audit_input] = audit_inputs
                    for kind in scientific_records:
                        assert [row['id'] for row in audit_input[kind]] == [row['id'] for row in draft[kind]]
                    assert audit_input['studies'][0]['reports'][0]['reference_id'] == 'W1'
                if completion == 'dropped_claim':
                    assert not graph['executive_summary']
                    assert 'lacks valid claim IDs' in graph['verification']['summary_notes'][0]
                if completion in ('repaired_summary', 'dropped_claim'):
                    expected_text = 'executive summary paragraph without claim IDs'
                else:
                    expected_text = omission or 'contained evidence without passage IDs E2'
            run_dashboard(root, dict(result['research'], compiled_bundle=result['bundle'], key=key,
                                     expected_text=expected_text, saved_name=saved_name), r"""
const html=answerHtml({...graph.run,key:graph.key},graph);
assert.ok(html.includes(graph.expected_text), graph.expected_text);
const noticeRole=graph.run.status === 'failed' ? 'alert' : 'status';
assert.ok(html.includes(`<p class="hint" role="${noticeRole}">Canary used`) ||
          html.includes(`<p class="hint" role="${noticeRole}">Research output failed validation.`));
const artifacts=`/api/runs/${encodeURIComponent(graph.key)}/bundle/artifacts/`;
assert.ok(html.includes(artifacts+graph.saved_name));
assert.ok(html.includes(artifacts+'research-response.json'));
""")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('scenario', ['new-run', 'final-response-adds-claim', 'resumed-run', 'resumed-unbound-run'])
def test_uncited_summary_preserves_claims_for_audit(native, monkeypatch, capsys, scenario):
    from canary import mcp_server, research_bundle, research_spec
    from test_corrections import audit_for, two_claims
    from test_study_table import study

    pool, home, root = native
    workspace = root / 'fixture'
    workspace.mkdir()
    payload, manifest, _ = two_claims(workspace, rounds=0)
    raw = engine.read(workspace / 'investigation.json')
    kept = raw['executive_summary'][0]
    raw['executive_summary'].append({'text': 'Uncited synthetic paragraph.', 'claim_ids': []})
    raw['studies'] = [study(characteristics=dict(dict.fromkeys(study()['characteristics']), allocation=study()['characteristics']['allocation']),
        groups=[], planned_variables=[], reports=[{'reference_id': 'W1', 'kind': 'primary',
            'status': 'confirmed', 'basis': 'Synthetic report.', 'passage_ids': ['W1-p0001']}])]
    unbound = scenario == 'resumed-unbound-run'
    if unbound:
        raw['evidence'].append({'id': 'E2', 'passage_ids': [], 'relation': 'supports', 'premise_claim_ids': ['C1'],
                                'interpretation': 'Inference from the first claim without a cited passage.'})
    reviews = engine.read(workspace / 'reviewed-papers.json')
    reviews[0]['related_study_ids'] = ['S1']
    engine.write(workspace / 'reviewed-papers.json', reviews)
    engine.write(workspace / 'investigation.json', raw)
    files = ('investigation.json', 'question-plan.json', 'selection.json', 'reviewed-papers.json',
             'papers/W1.txt', 'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    saved = {name: (workspace / name).read_text() for name in files}
    if scenario == 'final-response-adds-claim':
        saved['investigation.json'] = json.dumps(dict(raw, claims=raw['claims'][:1], executive_summary=[kept]))
    legacy_failure = scenario.startswith('resumed')
    engine.write(home / 'scripted.json', {
        'research': [] if legacy_failure else [{'files': saved, 'response': raw}],
        'audit': [{'response': audit_for(payload)}],
    })
    spec = {'question': manifest['question'], 'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': 0}}
    registry = root / 'registry.json'
    if legacy_failure:
        key = 'preserved'
        staged = root / 'data' / 'run-inputs' / (key + '.json')
        engine.write(staged, research_spec.compile_mapping(spec))
        started = dashboard.runs.register_start(key, spec['question'], '', 'question', str(workspace),
            path=registry, run_spec_path=str(staged), worker={'pid': -1})
        failure = ('RuntimeError: Research output failed validation. investigation.json had an executive summary '
                   'paragraph without claim IDs. research-response.json had an executive summary paragraph without '
                   'claim IDs. Available outputs were preserved.')
        if unbound:
            failure = ('RuntimeError: Research output failed validation. investigation.json contained evidence '
                       'without passage IDs E2. research-response.json contained evidence without passage IDs E2. '
                       'Available outputs were preserved.')
        ended = engine.now()
        engine.write(workspace / 'run.json', dict(manifest, status='failed', failure=failure,
            started_at=started['started_at'], ended_at=ended, seconds=15))
        engine.write(workspace / 'research-response.json', raw)
        engine.write(workspace / 'research-receipt.json', {'exit_code': 0, 'ended_at': ended})
        (workspace / 'payload.json').unlink()
        (workspace / '.run-reservation').touch()
        research_bundle.seal(workspace)
        dashboard.runs.register_finish(key, 'failed', str(workspace), path=registry)
    server = dashboard.make_server(0, registry=registry, root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth = pool.auth
    supervisor.execution = pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with httpx.Client(base_url=base, timeout=20, trust_env=False) as client:
            if legacy_failure:
                row = client.get(f'/api/runs/{key}').raise_for_status().json()
                assert row['status'] == 'failed' and row['can_resume_finalization']
                assert row['finalization'] == {'phase': 'research_output', 'round': None, 'audit_round': None}
                tools = mcp_server.tool_catalog(client.get('/openapi.json').raise_for_status().json())
                jsonschema.validate(row, tools['canary_run']['tool'].outputSchema)
                run_dashboard(root, row, r'''
assert.match(statusInfo(graph)[2], /audit the preserved findings/);
assert.match(resumeFinalizationControlHtml(graph), /Resume from saved research/);
''')
                capsys.readouterr()
                monkeypatch.setenv('CANARY_API_URL', base)
                assert cli.main(['runs', 'resume-finalization', key]) == 0
                resumed = json.loads(capsys.readouterr().out)
                assert resumed == {'key': key, 'status': 'starting'}
                jsonschema.validate(resumed, tools['canary_resume_finalization']['tool'].outputSchema)
            else:
                key = client.post('/api/runs', json={'spec': spec}).raise_for_status().json()['key']
            path = f'/api/runs/{key}'

            def finished():
                row = client.get(path).raise_for_status().json()
                return row if not row['live'] and key not in supervisor.owned else None

            completed = eventually(finished, timeout=25)
            assert completed['status'] == 'answered', completed
            assert not completed.get('failure') and not completed.get('can_resume_finalization')
            research = client.get(path + '/bundle').raise_for_status().json()['research']
            graph = research['answer']
            assert graph['executive_summary'] == [kept]
            assert [claim['id'] for claim in graph['claims']] == ['C1', 'C2']
            assert [item['id'] for item in graph['evidence']] == ['E1']
            assert {check['claim_id'] for check in graph['source_checks']} == {'C1', 'C2'}
            assert not graph['withheld_claims']
            assert graph['verification']['summary_notes'] == [
                'Summary paragraph 2 (audit round 0) omitted. The paragraph lacks valid claim IDs.']
            assert client.get(path + '/bundle/artifacts/research-response.json').raise_for_status().json() == raw
            if legacy_failure:
                note = research['profile']['roles']['research']['research_output_note']
                assert 'resumed from the preserved research' in note
                assert ('Evidence without passage IDs E2 goes to correction or is withheld' in note) is unbound
            if unbound:
                assert [item['id'] for item in graph['withheld_evidence']] == ['E2']
            run_dashboard(root, research, r'''
const html=answerHtml(graph.run,graph);
assert.match(html,/Synthetic summary/);
assert.match(html,/paragraph lacks valid claim IDs/);
assert.doesNotMatch(html,/Uncited synthetic paragraph/);
''')
            assert len([call for call in calls(home) if call['method'] == 'thread/start']) == (1 if legacy_failure else 2)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('stall', ['audit-binding', 'after-export', 'sealing', 'correction-inputs'])
def test_worker_times_out_after_audit_and_keeps_saved_evidence(native, monkeypatch, capsys, stall):
    import io
    import zipfile
    from canary import compact_bundle, mcp_server, research_bundle
    from test_corrections import response, two_claims

    pool, home, root = native
    fixture = root / 'fixture'
    fixture.mkdir()
    rounds = int(stall == 'correction-inputs')
    payload, _, audit = two_claims(fixture, rounds=rounds)
    investigation = engine.read(fixture / 'investigation.json')
    audit['claim_checks'][0]['reason'] = 'The source does not establish this statement.'
    files = ('question-plan.json', 'selection.json', 'reviewed-papers.json', 'papers/W1.txt',
             'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    engine.write(home / 'scripted.json', {
        'research': [{'files': {name: (fixture / name).read_text() for name in files},
                      'response': investigation}],
        'audit': [{'response': audit}],
        'correction': [{'response': response(payload)}] if rounds else [],
    })
    worker_code = """
from pathlib import Path
import sys
from canary import processes

processes.FINALIZATION_TIMEOUT_SECONDS = 2
from canary import audit_validation, correction_runtime, coverage_export, research_bundle

stall = sys.argv.pop(3)
workspace = Path(sys.argv[2])
def stop_here():
    (workspace / 'synthetic-stall').touch()
    while True:
        pass

if stall == 'audit-binding':
    audit_validation.bind = lambda *args, **kwargs: stop_here()
elif stall == 'correction-inputs':
    checked = correction_runtime.input_changes
    def input_changes(path, before, number, *, correction=False):
        if correction:
            (workspace / 'papers/W1.txt').write_text('Synthetic unaudited replacement.')
            (workspace / 'passages/not-audited.jsonl').write_text('Synthetic malformed record.')
            stop_here()
        return checked(path, before, number, correction=correction)
    correction_runtime.input_changes = input_changes
elif stall == 'sealing':
    seal = research_bundle._seal
    def seal_or_stall(path, state):
        if state == 'finished':
            stop_here()
        return seal(path, state)
    research_bundle._seal = seal_or_stall
else:
    export = coverage_export.export_bundle
    def export_then_stall(path):
        result = export(path)
        if result['run']['status'] == 'partial':
            stop_here()
        return result
    coverage_export.export_bundle = export_then_stall
research_bundle.run_compiled(sys.argv[1], sys.argv[2])
"""
    spawn = subprocess.Popen
    workers = []

    def launch(argv, **kwargs):
        env = kwargs.get('env') or {}
        if 'CANARY_RUN_SPEC' not in env:
            return spawn(argv, **kwargs)
        if '--resume-finalization' in argv:
            worker = spawn(argv, **kwargs)
            workers.append(worker)
            return worker
        worker = spawn([sys.executable, '-c', worker_code, env['CANARY_RUN_SPEC'], env['OUT'], stall], **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(subprocess, 'Popen', launch)
    monkeypatch.setattr(runs, 'FINALIZATION_TIMEOUT_SECONDS', 2, raising=False)
    server = dashboard.make_server(0, registry=root / 'registry.json', root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth = pool.auth
    supervisor.execution = pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
            started = client.post('/api/runs', json={'spec': {'question': 'Synthetic fixture question?',
                'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': rounds}}}).raise_for_status().json()
            path = '/api/runs/' + started['key']
            workspace = Path(started['bundle'])
            eventually(lambda: (workspace / 'synthetic-stall').is_file())
            progress = client.get(path).raise_for_status().json()
            assert progress['live'] and progress['status'] == 'finalizing', progress
            assert progress['can_cancel'] == (stall in ('audit-binding', 'correction-inputs'))
            evidence = {name: (workspace / name).read_bytes()
                        for name in ('answer.json', 'papers/W1.txt', 'rounds/000/audit-response.json')}

            def timed_out():
                row = client.get(path).raise_for_status().json()
                return row if row['status'] == 'finalization_timed_out' else None

            row = eventually(timed_out)
            assert row['live'] is False and row['can_cancel'] is False
            assert workers[0].wait(timeout=5) == -signal.SIGALRM
            phase, round_index = {'audit-binding': ('audit_binding', 0), 'after-export': ('exporting', None),
                                  'sealing': ('sealing', None), 'correction-inputs': ('correction_inputs', 1)}[stall]
            assert row['finalization'] == {'phase': phase, 'round': round_index,
                                           'audit_round': None if stall == 'audit-binding' else 0}
            assert f"exceeded 2 seconds during {phase.replace('_', ' ')}" in row['failure']
            assert evidence == {name: (workspace / name).read_bytes() for name in evidence}
            view = client.get(path + '/research').raise_for_status().json()
            assert view['live'] is False and view['research']['answer']['references']
            assert view['research']['run']['status'] == row['status']
            logged, = client.get('/api/log').raise_for_status().json()['runs']
            assert (logged['status'], logged['ended_at']) == (row['status'], row['ended_at'])
            contract = client.get('/openapi.json').raise_for_status().json()
            jsonschema.validate(row, mcp_server.tool_catalog(contract)['canary_run']['tool'].outputSchema)

        capsys.readouterr()
        monkeypatch.setenv('CANARY_API_URL', base)
        assert cli.main(['runs', 'show', started['key']]) == 0
        assert json.loads(capsys.readouterr().out)['failure'] == row['failure']
        run_dashboard(root, {'progress': progress, 'row': row}, """
assert.ok(active(graph.progress));
assert.equal(statusInfo(graph.progress)[1], 'Finalizing');
assert.ok(!active(graph.row));
assert.equal(statusInfo(graph.row)[1], 'Finalization timed out');
assert.match(statusInfo(graph.row)[2], /Saved evidence remains available/);
const detail = {innerHTML: '', querySelectorAll: () => [], contains: () => false};
global.document = {activeElement: null};
renderNativeDetail(graph.row, {}, detail);
assert.equal(detail.innerHTML.includes('data-action="resume-finalization"'), graph.row.finalization.audit_round !== null);
""")
        if stall == 'audit-binding':
            assert not row['can_resume_finalization']
            with httpx.Client(base_url=base, trust_env=False) as client:
                assert client.post(path + '/resume-finalization', json={}).status_code == 400
            return

        assert row['can_resume_finalization']
        run_dashboard(root, {'row': row}, """
assert.match(statusInfo(graph.row)[2], /Validated audit round 0/);
""")
        saved_audit = engine.read(workspace/'rounds/000/audit-bound.json')
        scientific_calls = calls(home)
        assert cli.main(['runs', 'resume-finalization', started['key']]) == 0
        resumed = json.loads(capsys.readouterr().out)
        assert resumed == {'key': started['key'], 'status': 'finalizing'}
        contract = mcp_server.tool_catalog(contract)
        jsonschema.validate(resumed, contract['canary_resume_finalization']['tool'].outputSchema)
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
            def finished():
                checked = client.get(path).raise_for_status().json()
                return checked if checked['status'] != 'finalizing' and not checked['live'] else None

            completed = eventually(finished)
            assert completed['status'] == 'partial', completed
            assert not completed.get('can_resume_finalization')
            archive = client.get(path + '/bundle/archive').raise_for_status()
            assert research_bundle.read(workspace)['state'] == 'finished'
            if rounds:
                with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
                    final = json.loads(bundle.read('payload.json'))
                    assert bundle.read('papers/W1.txt') == (fixture/'papers/W1.txt').read_bytes()
                    assert 'passages/not-audited.jsonl' not in bundle.namelist()
                assert [claim['id'] for claim in final['claims']] == ['C2']
                assert final['independent_audit'] == saved_audit
                assert 'Unfinished correction output was excluded' in final['verification']['failure']
                assert 'papers/W1.txt' in final['verification']['failure']
                assert 'Excluded unaudited source paths: passages/not-audited.jsonl' in final['verification']['failure']
                withheld, = final['withheld_claims']
            else:
                assert archive.content.startswith(b'PK')
                export = compact_bundle.read(workspace, expanded=True)
                metadata = export['method_metadata']
                assert metadata['verification']['pending_correction'] == {
                    'round_limit': 0, 'audit_round': 0, 'claim_ids': ['C1']}
                checked, = metadata['claim_metadata'].values()
                assert checked['final_check'] == saved_audit['claim_checks'][1]
                assert [claim['statement'] for claim in export['claims']] == [investigation['claims'][1]['text']]
                assert any('Finalization resumed from validated audit round 0' in line for line in export['result']['limitations'])
                withheld, = metadata['withheld_claims']
            assert withheld['claim']['id'] == 'C1'
            assert 'source does not establish' in withheld['reason']
        assert calls(home) == scientific_calls
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('receipts', [False, True], ids=['full_replies', 'receipts'])
@pytest.mark.parametrize('retry_result', ['accepted', 'invalid_passage', 'empty_decisions', 'restore_relationship', 'resume_rejected'])
def test_actual_api_worker_correction_cannot_acquire_and_gets_one_retry(native, monkeypatch, retry_result, receipts):
    # Issue #187: a correction session acquired a paper with canary.tools_cli and cited W…-r001-table5 passage IDs.
    import hashlib,shlex
    from copy import deepcopy
    from test_corrections import two_claims,response,audit_for
    from canary import audit_validation,corrections
    pool,home,root=native
    fixture=root/'fixture';fixture.mkdir();payload,_,first=two_claims(fixture)
    raw=json.loads((fixture/'investigation.json').read_text())
    retry_accepted = retry_result in ('accepted', 'restore_relationship')
    retry_resumed = retry_result != 'resume_rejected'
    if not retry_resumed:
        open_session = pool.open

        def reject_resume(*args, **kwargs):
            if kwargs.get('replacing'):
                (home/'reject-resume').touch()
            return open_session(*args, **kwargs)

        monkeypatch.setattr(pool, 'open', reject_resume)
    if retry_result == 'restore_relationship':
        raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C2', 'to_claim_id': 'C1', 'kind': 'coupling',
            'spec': 'structural:moderate:balanced', 'reason': 'Synthetic source relationship.',
            'uncertainty': raw['claims'][0]['uncertainty'], 'evidence_ids': ['E1']}]
        payload = engine.bind_payload(fixture, investigation=raw)
    corrected=response(payload);invalid,still=deepcopy(corrected),deepcopy(corrected)
    if retry_result == 'restore_relationship':
        invalid = {'responses': [], 'investigation': dict(deepcopy(raw), claim_links=[])}
        initial_problem = ('Correction response rejected: flagged claims without a response: C1; '
                           'recorded relationships missing from the proposed investigation: coupling C2 → C1 from claim link L1')
    elif retry_result == 'empty_decisions':
        invalid['responses'][0]['replacement_claim_ids'] = ['missing']
        still['responses'] = []
        initial_problem = ('Correction response rejected: C1 is revised, so it must name its replacement claims in the '
                           'proposed investigation without taking another claim ID; '
                           'C1 is revised and stays active, so it must name itself as a replacement')
        final_problem = ('Correction response rejected: flagged claims without a response: C1; '
                         'changed or removed claims without a response: C1')
    else:
        invalid['responses'][0]['passage_ids'] = ['W1-r001-table5']
        still['responses'][0]['passage_ids'] = ['W1-r001-figure9']
        passage_problem = 'Correction response rejected: C1 cites passage IDs that are not source passages of this run: '
        initial_problem = passage_problem + 'W1-r001-table5'
        final_problem = passage_problem + 'W1-r001-figure9'
    proposed,_=corrections.apply(payload,audit_validation.bind(payload,first),corrected)
    revised=engine.bind_payload(fixture,investigation=proposed)
    # As a session does, it acquires after its progress export has recorded the correcting phase.
    acquire=('for i in $(seq 250); do grep -q \'"runtime_status": "correcting"\' run.json && break; sleep .02; done; '
             +shlex.quote(sys.executable)+' -m canary.tools_cli --run "$RUN_KEY" acquire --ids W2')
    names=['question-plan.json','selection.json','reviewed-papers.json','papers/W1.txt','texts/W1.txt',
        'passages/W1.jsonl','download-receipts/W1.json']
    scripted={'research':[{'files':{n:(fixture/n).read_text() for n in names},'response':raw}],
        'audit':[{'response':first},{'response':audit_for(revised)}],
        'correction':[{'commands':[acquire],'response':invalid},{'response':corrected if retry_accepted else still}]}
    if receipts:  # each session saves its result and replies only with the receipt
        for turns in scripted.values():
            for scripted_turn in turns:
                scripted_turn['receipt']='valid'
    engine.write(home/'scripted.json',scripted)
    server=dashboard.make_server(0,registry=root/'registry.json',root=root/'data')
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            started=client.post('/api/runs',json={'spec':{'question':'Synthetic fixture question?',
                'retrieval':{'target_papers':1},'audit':{'max_correction_rounds':1}}})
            assert started.status_code==201,started.text
            key=started.json()['key']
            eventually(lambda:not client.get('/api/runs/'+key).json().get('live',True),timeout=25)
            graph=client.get('/api/runs/'+key+'/bundle').json()['research']['answer']
            exported=client.get('/api/runs/'+key+'/exports/resolvent').json()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    # The tool refuses the acquisition by name, and the run continues.
    [attempt]=[json.loads(line) for line in (home/'commands.jsonl').read_text().splitlines()]
    assert attempt['exit_code']==1 and 'acquire is closed during correction: ' in attempt['stderr'],attempt
    # The invalid response goes back to the same session once, naming the problems.
    [correction]=[r for r in graph['claim_revisions'] if r['kind']=='correction']
    retry=correction['receipt']['response_retry']
    assert (retry['problem'],retry['resumed'],retry['role'])==(initial_problem,retry_resumed,'correction_001')
    assert retry['rejected_response_sha256']==hashlib.sha256(json.dumps(invalid).encode()).hexdigest()
    jsonschema.validate(correction['receipt'],api_contract.schemas()['ExecutionReceipt'])
    recorded=calls(home)
    turns=[c['params'] for c in recorded if correction_turn(c)]
    if not retry_resumed:
        [first_turn] = turns
        receipt = correction['receipt']
        assert receipt['thread_id'] == first_turn['threadId']
        assert receipt['resume_error']['code'] == 'continuation_unavailable'
        assert 'startup_error' not in receipt
        assert [c['id'] for c in graph['claims']] == ['C2']
        run_dashboard(root, graph, """
assert.match(verificationHtml(graph), /Correction could not resume/);
assert.doesNotMatch(verificationHtml(graph), /Correction could not start/);
""")
        return
    assert len(turns)==2 and turns[0]['threadId']==turns[1]['threadId']
    assert all(turn['outputSchema']==engine.protocol.completion_schema('rounds/001/correction-work/correction.json') for turn in turns)
    retry_prompt = turns[1]['input'][0]['text']
    if retry_result == 'empty_decisions':
        for turn in turns:
            full = engine.read(next((root/'data').rglob('rounds/001/correction-schema.json')))
            errors = list(jsonschema.Draft202012Validator(full).iter_errors(still))
            assert [(error.json_path, error.validator) for error in errors] == [('$.responses', 'minItems')]
        assert 'one decision for each flagged claim' in retry_prompt
        assert 'rounds/001/correction-input.json' in retry_prompt
    assert initial_problem in retry_prompt and 'This is the only retry' in retry_prompt
    audits=len([c for c in recorded if c['method']=='thread/start'])-1
    if retry_accepted:
        assert graph['verification']['failure'] is None and 'stopped' not in graph['verification'] and audits==2
        assert [c['id'] for c in graph['claims']]==['C1','C2'] and graph['claims'][0]['text'].startswith('Revised')
        if retry_result == 'restore_relationship':
            assert graph['claim_links'] == raw['claim_links']
    else:
        # The round still fails: the claim the audit passed stays supported; only the flagged one is withheld.
        failure = 'ValueError: ' + final_problem
        assert (graph['verification']['failure'],correction['status'],audits)==(failure,'failed',1)
        assert graph['verification']['stopped']=={'kind':'correction','round':1,'status':'failed','audit_round':0,'changed_inputs':[]}
        assert [c['id'] for c in graph['claims']]==['C2'] and [r['claim']['id'] for r in graph['withheld_claims']]==['C1']
        assert graph['withheld_claims'][0]['reason'].startswith('Verification stopped ('+failure+'). ')
        assert [c['statement'] for c in exported['claims']]==[graph['claims'][0]['text']]
        assert corrections.stopped_text(graph['verification']) in exported['result']['limitations']
    run_dashboard(root,graph,r'''
const html=verificationHtml(graph);
const retry=graph.claim_revisions.find(r=>r.kind==='correction').receipt.response_retry;
assert.ok(html.includes('Correction round 1 · First response rejected</strong><br>' + retry.problem));
assert.match(html,/Canary asked the same session once to fix the response/);
assert.match(verificationHtml({verification_progress:{phase:'correction',round:1}}), /requires a decision for every flagged claim/);
if(graph.verification.failure){
 assert.match(html,/Correction round 1 did not finish\. Only claims audit round 0 passed, unchanged since, stay active; every other claim was withheld\./);
 assert.ok(html.includes('The round stopped. ' + graph.verification.failure));
 assert.match(withheldClaimsHtml(graph),/C1 · withheld/);
} else assert.match(html,/Canary accepted the corrected response for a fresh audit\./);
''')


@pytest.mark.parametrize('outcome', ['recovered', 'no_response', 'content_filter', 'capacity_resume', 'capacity_blocked'])
def test_terminal_native_stream_interruption_resumes_correction_with_staged_work(native, outcome, capsys, monkeypatch):
    import shlex
    from canary import audit_validation, corrections, mcp_server
    from test_corrections import two_claims, response, audit_for

    pool, home, root = native
    fixture = root / 'fixture'
    fixture.mkdir()
    payload, _, first_audit = two_claims(fixture)
    raw = engine.read(fixture / 'investigation.json')
    corrected = response(payload)
    proposed, _ = corrections.apply(payload, audit_validation.bind(payload, first_audit), corrected)
    revised = engine.bind_payload(fixture, investigation=proposed)
    source = shlex.quote(sys.executable) + ' -m canary.tools_cli --run "$RUN_KEY" source W1 --match Synthetic'
    round_path = 'rounds/001/'
    staged_path = engine.protocol.verification_output('correction', 1).as_posix()
    staged = json.dumps(corrected)
    interrupted = {'codex_error_info': 'other',
        'message': 'stream disconnected before completion: idle timeout waiting for websocket'}
    if outcome == 'content_filter':
        interrupted['message'] = 'stream disconnected before completion: Incomplete response returned, reason: content_filter'
    correction = [{'commands': [source], 'terminal_error': interrupted,
        'files': {staged_path: staged,
                  round_path + 'correction-response.json': staged}}]
    capacity_resume = outcome in ('capacity_resume', 'capacity_blocked')
    if capacity_resume:
        monkeypatch.setattr(engine, 'CAPACITY_PAUSE_SECONDS', .01)
        monkeypatch.setattr(engine, 'CAPACITY_PAUSE_BOUND_SECONDS', .01)
        correction.extend([{'capacity': {staged_path: staged}}] * 2)
        second_stage = json.dumps(corrected, indent=2)
        correction.append({'terminal_error': interrupted,
            'files': {staged_path: second_stage,
                      round_path + 'correction-response.json': second_stage}})
    if outcome != 'content_filter':
        # The resumed turn checks the staged response and original input in the same workspace.
        last_snapshot = '002' if capacity_resume else '001'
        correction.append({'commands': [
            f'test -s {round_path}correction-input.json && '
            f'test -s {round_path}correction-interrupted-001-response.json && '
            f'cmp {staged_path} {round_path}correction-interrupted-{last_snapshot}-response.json'],
            'response': corrected, 'omit_response': outcome != 'recovered'})
    names = ['question-plan.json', 'selection.json', 'reviewed-papers.json', 'papers/W1.txt', 'texts/W1.txt',
             'passages/W1.jsonl', 'download-receipts/W1.json']
    engine.write(home / 'scripted.json', {
        'research': [{'files': {name: (fixture / name).read_text() for name in names}, 'response': raw}],
        'audit': [{'response': first_audit}, {'response': audit_for(revised)}],
        'correction': correction,
    })
    server = dashboard.make_server(0, registry=root / 'registry.json', root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth, supervisor.execution = pool.auth, pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f'http://127.0.0.1:{server.server_port}'
        with httpx.Client(base_url=base, timeout=20, trust_env=False) as client:
            start = client.post('/api/runs', json={'spec': {'question': 'Synthetic stream interruption?',
                'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': 1}}}).raise_for_status().json()
            path = '/api/runs/' + start['key']

            def settled():
                row = client.get(path).raise_for_status().json()
                return row if not row['live'] and row['status'] not in runs._ACTIVE_STATUS else None

            if capacity_resume:
                paused = eventually(settled, timeout=25)
                assert paused['status'] == 'capacity_paused' and paused['can_resume']
                view = client.get(path + '/research').raise_for_status().json()['research']
                assert [claim['id'] for claim in view['answer']['claims']] == ['C2']
                paused_receipt = view['profile']['roles']['correction_001']
                [first_recovery] = paused_receipt['stream_resumes']
                assert first_recovery['resumed'] is True
                if outcome == 'capacity_blocked':
                    (home / 'personal').touch()
                client.post(path + '/resume', json={}).raise_for_status()
            eventually(settled, timeout=25)
            bundle = client.get(path + '/bundle').raise_for_status().json()
            revision = client.get(path + '/revisions/1/correction')
            assert revision.status_code == 200, (revision.text, bundle['research'].get('run'))
            revision = revision.json()
            contract = client.get('/openapi.json').raise_for_status().json()
        capsys.readouterr()  # The in-process service also emits progress events.
        assert cli.main(['bundle', start['key'], '--round', '1', '--phase', 'correction',
                         '--port', str(server.server_port)]) == 0
        assert json.loads(capsys.readouterr().out) == revision
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)

    data = bundle['research']
    graph = data['answer']
    schema = mcp_server.tool_catalog(contract)['canary_bundle']['tool'].outputSchema
    jsonschema.validate(bundle, schema)
    receipt = json.loads(revision['content'])['receipt']
    jsonschema.validate(receipt, api_contract.schemas()['ExecutionReceipt'])
    [first] = [row for row in graph['claim_revisions'] if row['kind'] == 'audit' and row['round'] == 0]
    assert first['raw_audit'] == first_audit
    turns = [r['params'] for r in calls(home) if correction_turn(r)]
    commands = [json.loads(line) for line in (home / 'commands.jsonl').read_text().splitlines()]
    assert all(c['exit_code'] == 0 for c in commands), commands
    if outcome == 'capacity_blocked':
        assert len(turns) == 3 and all(turn['threadId'] == receipt['thread_id'] for turn in turns)
        assert [claim['id'] for claim in graph['claims']] == ['C2']
        assert receipt['exit_code'] == 1 and receipt['capacity_hold'] is None
        assert 'startup_error' not in receipt
        assert receipt['resume_error']['code'] == 'continuation_isolation_conflict'
        for field in ('started_at', 'thread_id', 'usage', 'thread_usage', 'turn_usage',
                      'capacity_pauses', 'capacity_exhaustions', 'stream_resumes'):
            assert receipt[field] == paused_receipt[field]
        run_dashboard(root, data, """
assert.match(verificationHtml(graph.answer), /Correction could not resume.*isolation policy/);
assert.match(coverageTokenHtml(graph), /Native session could not resume/);
""")
        return
    if outcome == 'content_filter':
        assert len(turns) == len(commands) == 1
        assert 'stream_resumes' not in receipt
        assert receipt['native_error']['category'] == 'unclassified'
    else:
        assert len(commands) == 2
        assert len(turns) == (5 if capacity_resume else 2)
        assert all(turn['threadId'] == receipt['thread_id'] for turn in turns)
        assert all(turn['effort'] == receipt['reasoning_effort'] for turn in turns)
        original_prompt = turns[0]['input'][0]['text']
        assert original_prompt in turns[1]['input'][0]['text']
        recoveries = receipt['stream_resumes']
        if capacity_resume:
            assert len(recoveries) == 2 and recoveries[0] == first_recovery
            assert turns[-2]['input'][0]['text'] == (
                engine.protocol.CAPACITY_RESUME_PROMPT + engine.protocol.completion_instruction('rounds/001/correction-work/correction.json'))
            assert original_prompt in turns[-1]['input'][0]['text']
            assert receipt['capacity_hold'] is None
            [hold] = receipt['capacity_exhaustions']
            assert hold['native_error']['code'] == 'server_overloaded'
        else:
            assert len(recoveries) == 1
        for recovery in recoveries:
            assert recovery['resumed'] is True
            assert recovery['native_error'] == {'code': 'other', 'message': interrupted['message'],
                'category': 'response_stream_interruption', 'same_run_retryable': True}
        run_dashboard(root, data, """
const html=answerHtml(graph.run,graph);
assert.match(html, /Response stream interruptions · correction round 1/);
assert.match(html, /Resumed the same native session on the same model and account/);
assert.match(html, /idle timeout waiting for websocket/);
""")
    if outcome == 'recovered':
        assert graph['verification']['failure'] is None
        assert [row['round'] for row in graph['claim_revisions'] if row['kind'] == 'audit'] == [0, 1]
        assert [claim['id'] for claim in graph['claims']] == ['C1', 'C2']
        assert graph['claims'][0]['text'] == proposed['claims'][0]['text']
    else:
        assert [claim['id'] for claim in graph['claims']] == ['C2']
        [withheld] = graph['withheld_claims']
        assert withheld['claim']['id'] == 'C1' and withheld['final_check']['assessment'] == 'correction_needed'
        assert graph['verification']['stopped']['audit_round'] == 0
        report = data['synthesis_md']
        assert corrections.stopped_text(graph['verification']) in report
        reason = 'content_filter' if outcome == 'content_filter' else 'no final response'
        assert reason in withheld['reason'] and reason in report


@pytest.mark.parametrize('scenario,stop,reason', [
    ('deadline', 'deadline', 'reached its deadline'),
    ('config_deadline', 'deadline', 'reached its deadline'),
    ('config_interrupt', 'interrupted', 'was interrupted by request'),
    ('isolation_conflict', None, 'The original shared Codex backend no longer satisfies the active isolation policy.'),
    ('unavailable_backend', None, 'Canary could not reopen the original native research session.'),
    ('turn_start_rejected', None, 'Canary could not reopen the original native research session.'),
    ('turn_start_deadline', 'deadline', 'reached its deadline'),
    ('unresponsive', 'interrupted', 'was interrupted by request'),
    ('enumeration_timeout', 'interrupted', 'was interrupted by request'),
    ('native_exit', 'interrupted', 'was interrupted by request'),
    ('resume_interrupt', 'interrupted', 'was interrupted by request'),
    ('interrupt', 'interrupted', 'was interrupted by request'),
])
def test_correction_stop_delivers_claims_supported_by_the_last_audit(native, monkeypatch, scenario, stop, reason):
    import io
    import zipfile
    from canary import mcp_server
    from test_corrections import two_claims

    pool, home, root = native
    timers = queue.Queue()

    class ManualDeadline:
        def __init__(self, seconds, callback, args):
            assert seconds == 60
            self.callback, self.args = callback, args

        def start(self):
            timers.put(self)

        def cancel(self):
            pass

        def expire(self):
            self.callback(*self.args)

    monkeypatch.setattr(codex_execution, 'Timer', ManualDeadline)
    forced_stop = scenario in ('unresponsive', 'turn_start_deadline', 'enumeration_timeout', 'turn_start_rejected')
    if forced_stop:
        monkeypatch.setattr(codex_execution, 'CORRECTION_STOP_GRACE_SECONDS', .5)
    pool.auth.timeout = 90
    if scenario == 'enumeration_timeout':
        native_run = subprocess.run

        def enumeration_timeout(argv, *args, **kwargs):
            if argv == ['ps', '-axo', 'pid=,ppid=']:
                raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
            return native_run(argv, *args, **kwargs)

        monkeypatch.setattr(processes.subprocess, 'run', enumeration_timeout)
    if scenario == 'resume_interrupt':
        (home / 'hold-correction-resume').touch()
    if scenario.startswith('config_'):
        (home / 'hold-correction-config').touch()
    fixture = root / 'fixture'
    fixture.mkdir()
    _, _, audit = two_claims(fixture)
    files = ('question-plan.json', 'selection.json', 'reviewed-papers.json', 'papers/W1.txt',
             'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    engine.write(home / 'scripted.json', {
        'research': [{'files': {name: (fixture / name).read_text() for name in files},
                      'response': engine.read(fixture / 'investigation.json')}],
        'audit': [{'response': audit}],
        'correction': [{
            'stream_reconnects': 1, 'hold_after_reconnects': True,
            'hold_turn_start': scenario == 'turn_start_deadline',
            'reject_turn_start': scenario == 'turn_start_rejected',
            'unresponsive': forced_stop,
            'exit_on_interrupt': scenario == 'native_exit',
        }],
    })
    server = dashboard.make_server(0, registry=root / 'registry.json', root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth, supervisor.execution = pool.auth, pool
    pool.can_start = supervisor._can_execute
    quiesced_before_reply = queue.Queue()
    execute_scientific = supervisor.execute_scientific

    def observe_execution(key, body):
        if body['role'] == 'correction':
            if scenario == 'isolation_conflict':
                (home / 'personal').touch()
            if scenario == 'unavailable_backend':
                (home / 'reject-resume').touch()
        try:
            return execute_scientific(key, body)
        finally:
            if body['role'] == 'correction':
                quiesced_before_reply.put(pool.auth.proc.poll() is not None)

    monkeypatch.setattr(supervisor, 'execute_scientific', observe_execution)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
            start = client.post('/api/runs', json={'spec': {'question': 'Synthetic correction fixture?',
                'retrieval': {'target_papers': 1},
                'audit': {'max_correction_rounds': 1, 'correction_seconds': 60}}}).raise_for_status().json()
            key = start['key']
            path = '/api/runs/' + key
            contract = client.get('/openapi.json').raise_for_status().json()
            schemas = contract['components']['schemas']

            timer = timers.get(timeout=15)
            generation = pool.auth.proc
            if scenario.startswith('config_'):
                eventually((home / 'correction-config-pending').is_file)
            elif scenario == 'resume_interrupt':
                eventually((home / 'correction-resume-pending').is_file)
            elif scenario == 'turn_start_deadline':
                eventually((home / 'correction-turn-start-pending').is_file)
            elif stop:
                def running_correction():
                    correction = client.get(path).raise_for_status().json()['correction']
                    return correction if correction and correction['stream_reconnects'] == 1 else None
                eventually(running_correction)

            if stop == 'deadline':
                timer.expire()
            elif scenario in ('config_interrupt', 'resume_interrupt', 'unresponsive', 'enumeration_timeout', 'native_exit'):
                response = client.post(path + '/interrupt-correction', json={'round': 1}).raise_for_status().json()
                assert response['stop_reason'] == 'interrupted'
            elif scenario == 'interrupt':
                active = client.get(path).raise_for_status().json()['correction']
                jsonschema.validate(active, schemas['CorrectionStatus'])
                assert active['round'] == 1 and active['stop_reason'] is None
                run_dashboard(root, active, """
const live=correctionControlHtml({correction:graph});
assert.match(live,/Correction round 1 · deadline/);
assert.match(live,/data-action="interrupt-correction">Stop correction/);
assert.doesNotMatch(correctionControlHtml({correction:{...graph,stop_reason:'interrupted'}}),/data-action=/);
""")
                assert client.post(path + '/interrupt-correction', json={'round': 2}).status_code == 400
                assert client.get(path).json()['correction']['stop_reason'] is None
                cli_result = subprocess.run([sys.executable, '-m', 'canary', 'runs', 'interrupt-correction', key,
                    '--round', '1', '--port', str(server.server_port)], capture_output=True, text=True, timeout=10)
                assert cli_result.returncode == 0, cli_result.stderr
                accepted = json.loads(cli_result.stdout)
                jsonschema.validate(accepted, schemas['CorrectionStatus'])
                assert accepted['stop_reason'] == 'interrupted'
                tool = mcp_server.tool_catalog(contract)['canary_interrupt_correction']['tool']
                jsonschema.validate({'key': key, 'round': 1}, tool.inputSchema)
                jsonschema.validate(accepted, tool.outputSchema)

            def finished():
                row = client.get(path).raise_for_status().json()
                return row if not row['live'] else None

            row = eventually(finished, timeout=15)
            assert not row.get('cancel_requested_at') and row['correction'] is None
            assert client.post(path + '/interrupt-correction', json={'round': 1}).status_code == 400
            bundle = client.get(path + '/bundle').raise_for_status().json()
            assert bundle['bundle']['execution']['status'] == 'partial'
            graph = bundle['research']['answer']
            expected_failure = f'Correction {reason}.' if stop else reason
            assert graph['verification']['failure'] == f'RuntimeError: {expected_failure}'
            assert graph['verification']['stopped'] == {
                'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': [],
            }
            assert [c['id'] for c in graph['claims']] == ['C2']
            assert [r['claim']['id'] for r in graph['withheld_claims']] == ['C1']
            [failed] = [r for r in graph['claim_revisions'] if r['kind'] == 'correction']
            receipt = failed['receipt']
            jsonschema.validate(receipt, schemas['ExecutionReceipt'])
            assert receipt['exit_code'] != 0 and receipt['timed_out'] == (stop == 'deadline')
            assert receipt['correction']['stop_reason'] == stop
            if stop is None:
                code = 'continuation_isolation_conflict' if scenario == 'isolation_conflict' else 'continuation_unavailable'
                assert receipt['startup_error'] == {'code': code, 'backend': codex_execution.SHARED, 'message': reason}
                research_response = client.get(path + '/research').raise_for_status().json()
                tool = mcp_server.tool_catalog(contract)['canary_research']['tool']
                jsonschema.validate(research_response, tool.outputSchema)
                cli_result = subprocess.run([sys.executable, '-m', 'canary', 'bundle', key,
                    '--round', '1', '--phase', 'correction', '--port', str(server.server_port)],
                    capture_output=True, text=True, timeout=10)
                assert cli_result.returncode == 0, cli_result.stderr
                assert json.loads(json.loads(cli_result.stdout)['content'])['receipt']['startup_error'] == receipt['startup_error']
            if stop is None or scenario in ('config_deadline', 'config_interrupt', 'turn_start_deadline', 'resume_interrupt'):
                assert receipt['correction']['stream_reconnects'] == 0
            else:
                assert receipt['correction']['stream_reconnects'] == 1
            assert quiesced_before_reply.get_nowait() is (forced_stop or scenario == 'native_exit')
            if forced_stop:
                assert receipt['cleanup']['shared_server_stopped'] is True
                assert generation.poll() is not None
                run_dashboard(root, bundle['research'], '''
const html = coverageTokenHtml(graph);
assert.match(html, /Canary stopped the shared native server/);
if (graph.profile.roles.correction_001.startup_error) {
    assert.match(html, /Native session startup failed/);
    assert.doesNotMatch(html, /resumed research conversation/);
}
''')
            elif scenario == 'native_exit':
                assert receipt['cleanup']['shared_server_exited'] is True
                assert 'shared_server_stopped' not in receipt['cleanup']
                run_dashboard(root, bundle['research'], '''
assert.match(coverageTokenHtml(graph),/The shared native server exited/);
assert.doesNotMatch(coverageTokenHtml(graph),/Canary stopped the shared native server/);
''')
            else:
                assert generation.poll() is None
            contents = client.get(path + '/bundle/archive').raise_for_status().content
            with zipfile.ZipFile(io.BytesIO(contents)) as archive:
                exported = json.loads(archive.read('answer.json'))
            assert [c['id'] for c in exported['claims']] == ['C2']
            assert exported['verification']['stopped'] == graph['verification']['stopped']
            assert exported['verification']['failure'] == graph['verification']['failure']
            run_dashboard(root, graph, """
assert.match(verificationHtml(graph),/Only claims audit round 0 passed/);
const startup=graph.claim_revisions.find(r=>r.kind==='correction').receipt.startup_error;
if(startup) {
    assert.match(verificationHtml(graph), /Correction could not start/);
    assert.ok(verificationHtml(graph).includes(startup.message));
} else {
    assert.ok(verificationHtml(graph).includes(graph.verification.failure));
}
""")
            recorded = calls(home)
            correction_turns = [c for c in recorded if correction_turn(c)]
            interrupts = [c['params']['threadId'] for c in recorded if c['method'] == 'turn/interrupt']
            if scenario.startswith('config_') or (stop is None and scenario != 'turn_start_rejected') or scenario == 'resume_interrupt':
                assert correction_turns == interrupts == []
                assert receipt['thread_id'] is None
                if scenario == 'resume_interrupt':
                    [resume] = [c for c in recorded if c['method'] == 'thread/resume']
                    archives = [c for c in recorded if c['method'] == 'thread/archive' and
                                c['params']['threadId'] == resume['params']['threadId']]
                    assert len(archives) == 2  # Research archival, then cleanup of the interrupted resume.
                if stop is None:
                    assert not any(c['method'] == 'exec' for c in recorded)
                    resumes = [c for c in recorded if c['method'] == 'thread/resume']
                    assert len(resumes) == (scenario == 'unavailable_backend')
            else:
                [turn] = correction_turns
                if scenario in ('turn_start_deadline', 'turn_start_rejected'):
                    assert interrupts == []
                else:
                    assert interrupts == [turn['params']['threadId']]
            if forced_stop:
                assert any(c['method'] == 'thread/archive' and c['params']['threadId'] == turn['params']['threadId']
                           for c in recorded)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_shutdown_blocks_startup_after_execution_admission(native, monkeypatch):
    pool, home, _ = native
    connection = pool.auth.worker_connection
    admitted, release = threading.Event(), threading.Event()

    def held_connection(**kwargs):
        admitted.set()
        assert release.wait(timeout=5)
        return connection(**kwargs)

    monkeypatch.setattr(pool.auth, 'worker_connection', held_connection)
    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(pool.context)
        try:
            assert admitted.wait(timeout=5)
            pool.close()
        finally:
            release.set()
        with pytest.raises(RuntimeError, match='stopping'):
            future.result(timeout=5)
    assert pool.auth.proc is None
    assert not (home / 'calls.jsonl').exists()


def test_session_configuration_is_pinned_across_native_restart(native, monkeypatch):
    pool, home, root = native
    connection = pool.auth.worker_connection
    _, original = connection()

    def restart_after_snapshot(**kwargs):
        snapshot = connection(**kwargs)
        pool.auth.close()
        _, replacement = connection()
        assert replacement is not original
        return snapshot

    monkeypatch.setattr(pool.auth, 'worker_connection', restart_after_snapshot)
    with pytest.raises(codex_auth.AuthError, match='connection was replaced'):
        pool.open('restart', 'correction', root, 'model', 'xhigh', {},
                  root / 'response.json', None, [])
    assert original.poll() is not None and pool.auth.proc.poll() is None
    assert not any(c['method'] == 'config/read' and c['params']['includeLayers'] for c in calls(home))


def test_late_scientific_reply_does_not_enter_auth_queue(native):
    pool, home, _ = native
    _, generation = pool.auth.worker_connection()
    stop = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(pool.auth._rpc, 'fixture/hold-reply', generation=generation, stop=stop)
        try:
            eventually(lambda: any(c['method'] == 'fixture/hold-reply' for c in calls(home)))
        finally:
            stop.set()
        with pytest.raises(codex_auth.AuthError) as error:
            pending.result(timeout=5)
    assert error.value.code == 'codex_request_stopped'
    pool.auth._rpc('fixture/flush-reply', generation=generation)
    assert pool.auth.messages.empty()


def test_sealing_an_expired_correction_arms_bounded_cleanup(native):
    pool, _, _ = native
    correction = codex_execution.Correction(1, time.monotonic() - 1, 'recorded deadline')
    assert pool.seal_correction(correction)['stop_reason'] == 'deadline'
    assert correction.stopped.is_set()


def test_stop_before_turn_dispatch_keeps_unrelated_research_running(native, monkeypatch):
    pool, home, root = native
    key = 'stop-before-dispatch'
    _, first = execute(pool, root, key)
    generation = pool.auth.proc
    reached_dispatch, release_dispatch = threading.Event(), threading.Event()

    def correct():
        return engine.scientific_session(root / key, 'correction', first['model'], first['reasoning_effort'],
            'Synthetic correction fixture', {'type': 'object'}, execution=pool, run_key=key,
            round_index=1, resume_thread_id=first['thread_id'], expected_backend=first['backend'])

    with ThreadPoolExecutor(max_workers=2) as workers:
        unrelated = workers.submit(execute, pool, root, 'unrelated', hold=True)
        try:
            eventually((root / 'unrelated/synthetic-committed.txt').is_file)
            native_rpc = pool.auth._rpc

            def held_rpc(method, params, **kwargs):
                if method == 'turn/start' and params['threadId'] == first['thread_id']:
                    reached_dispatch.set()
                    assert release_dispatch.wait(timeout=10)
                return native_rpc(method, params, **kwargs)

            monkeypatch.setattr(pool.auth, '_rpc', held_rpc)
            correction = workers.submit(correct)
            assert reached_dispatch.wait(timeout=10)
            assert pool.interrupt_correction(key, 1)['stop_reason'] == 'interrupted'
            release_dispatch.set()
            with pytest.raises(RuntimeError, match='Correction was interrupted by request'):
                correction.result(timeout=10)
            receipt = engine.read(root / key / 'rounds/001/correction-receipt.json')
            assert receipt['cleanup'] == {'archived': True}
            assert pool.auth.proc is generation and generation.poll() is None
            assert not unrelated.done()
            starts = [c for c in calls(home) if c['method'] == 'turn/start'
                      and c['params']['threadId'] == first['thread_id']]
            assert len(starts) == 1
        finally:
            release_dispatch.set()
            (root / 'unrelated/hold').unlink(missing_ok=True)
        assert unrelated.result(timeout=10)[0]['marker'] == 'unrelated'


@pytest.mark.parametrize('backend', [codex_execution.SHARED, codex_execution.LEGACY])
def test_long_correction_completes_after_many_stream_reconnects(native, monkeypatch, backend):
    pool, home, root = native
    key, reconnects = 'slow-correction', 12
    if backend == codex_execution.LEGACY:
        (home / 'personal').touch()
        (home / 'reconnect').write_text(str(reconnects))
    _, first = execute(pool, root, key)
    if backend == codex_execution.SHARED:
        engine.write(home / 'scripted.json', {'correction': [{'stream_reconnects': reconnects}]})

    elapsed = 0
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed)
    native_events = codex_execution.Session.__iter__

    def delayed_events(session):
        nonlocal elapsed
        for line in native_events(session):
            if json.loads(line).get('type') == 'error':
                elapsed += 20 * 60
            yield line

    monkeypatch.setattr(codex_execution, 'time', clock)
    monkeypatch.setattr(engine, 'time', clock)
    monkeypatch.setattr(codex_execution.Session, '__iter__', delayed_events)
    result, receipt = engine.scientific_session(root / key, 'correction', first['model'], first['reasoning_effort'],
        'Synthetic correction fixture', {'type': 'object', 'properties': {'responses': {}}},
        execution=pool, run_key=key, round_index=1,
        resume_thread_id=first['thread_id'], expected_backend=backend)
    assert result == {'marker': key, 'value': 17}
    assert receipt['backend'] == backend and not receipt['timed_out'] and receipt['exit_code'] == 0
    assert receipt['seconds'] >= 4 * 60 * 60
    assert receipt['correction']['stop_reason'] is None
    assert receipt['correction']['stream_reconnects'] == reconnects
    jsonschema.validate(receipt, api_contract.schemas()['ExecutionReceipt'])
    assert pool.status()['active_shared_sessions'] == pool.status()['active_exec_sessions'] == 0


@pytest.mark.parametrize('session_updates_map',[True,False],ids=['session_updates_map','canary_writers_only'])
def test_actual_api_worker_restores_the_research_coverage_map_a_correction_rewrites(native,session_updates_map):
    # Issue #189: a correction rewrote coverage-map.json, which the research thread it continues was told to keep,
    # and the protected-input check withheld every claim of an audited run. Canary itself never writes that file.
    import shlex
    from test_corrections import two_claims,response,audit_for
    from canary import audit_validation,bundle_encoding,compact_bundle,corrections
    pool,home,root=native
    fixture=root/'fixture';fixture.mkdir();payload,_,first=two_claims(fixture)
    raw=json.loads((fixture/'investigation.json').read_text())
    corrected=response(payload)
    proposed,_=corrections.apply(payload,audit_validation.bind(payload,first),corrected)
    revised=engine.bind_payload(fixture,investigation=proposed)
    research_map={'A1':{'direct_source_ids':['W1'],'supporting_source_ids':[],'unresolved_needs':['A comparator.']}}
    names=['question-plan.json','selection.json','reviewed-papers.json','papers/W1.txt','texts/W1.txt',
        'passages/W1.jsonl','download-receipts/W1.json']
    files=dict({n:(fixture/n).read_text() for n in names},**{'coverage-map.json':json.dumps(research_map,indent=2)})
    # The session reads sources with the tools open during correction, while the progress export runs.
    tool=shlex.quote(sys.executable)+' -m canary.tools_cli --run "$RUN_KEY" '
    correction={'commands':[tool+'catalog',tool+'source W1 --match Synthetic'],'response':corrected}
    if session_updates_map:
        # As the research prompt asks: "Keep coverage-map.json by plan aspect ... and unresolved needs."
        correction['files']={'coverage-map.json':json.dumps({'A1':dict(research_map['A1'],unresolved_needs=['Scope of revised C1.'])})}
    engine.write(home/'scripted.json',{'research':[{'files':files,'response':raw}],
        'audit':[{'response':first},{'response':audit_for(revised)}],'correction':[correction]})
    server=dashboard.make_server(0,registry=root/'registry.json',root=root/'data')
    supervisor=server.RequestHandlerClass.supervisor
    supervisor.auth.close();supervisor.auth=pool.auth;supervisor.execution=pool;pool.can_start=supervisor._can_execute
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',timeout=20,trust_env=False) as client:
            started=client.post('/api/runs',json={'spec':{'question':'Synthetic fixture question?',
                'retrieval':{'target_papers':1},'audit':{'max_correction_rounds':1}}})
            assert started.status_code==201,started.text
            key=started.json()['key']
            eventually(lambda:not client.get('/api/runs/'+key).json().get('live',True),timeout=25)
            graph=client.get('/api/runs/'+key+'/bundle').json()['research']['answer']
            exported=client.get('/api/runs/'+key+'/exports/resolvent').json()
            # The hash-checked round record that canary bundle --round --phase and MCP canary_revision read.
            revision=client.get('/api/runs/'+key+'/revisions/1/correction').json()
    finally:
        server.shutdown();server.server_close();thread.join(5)
    assert [json.loads(line)['exit_code'] for line in (home/'commands.jsonl').read_text().splitlines()]==[0,0]
    # Before: "Correction changed protected inputs instead of returning a typed revision", every claim withheld.
    assert graph['verification']['failure'] is None,graph['verification'].get('stopped')
    assert [c['id'] for c in graph['claims']]==['C1','C2'] and not graph['withheld_claims']
    [correction_round]=[r for r in graph['claim_revisions'] if r['kind']=='correction']
    # The corrected payload the second audit checked, and the final one, carry the map research recorded.
    assert correction_round['payload']['coverage_map']==compact_bundle.payload(bundle_encoding.expand(exported))['coverage_map']==research_map
    assert json.loads(revision['content']).get('restored_inputs')==correction_round.get('restored_inputs')
    if session_updates_map:
        assert correction_round['restored_inputs']==[{'path':'coverage-map.json','session_version':'rounds/001/correction-coverage-map.json'}]
        jsonschema.validate(correction_round,{'$ref':'#/components/schemas/ClaimRevision','components':{'schemas':api_contract.schemas()}})
        [turn]=[c['params'] for c in calls(home) if correction_turn(c)]
        assert 'Leave selection.json, reviewed-papers.json, coverage-map.json and scarcity.json as research recorded them;' in turn['input'][0]['text']
    else:
        assert not any('restored_inputs' in r for r in graph['claim_revisions'])
    run_dashboard(root,graph,r'''
const html=verificationHtml(graph);
if(graph.claim_revisions.some(r=>r.restored_inputs)) assert.match(html,/Correction round 1 · The session changed coverage-map\.json\. Canary restored the research's version, which every audit reads; the session's version is kept as rounds\/001\/correction-coverage-map\.json with the working sources\./);
else assert.doesNotMatch(html,/restored the research/);
''')



def test_failed_research_archival_can_resume_the_still_open_thread(native):
    pool,home,root=native
    (home/'fail-archive').touch()
    _,first=execute(pool,root,'archive-failed-resume')
    assert first['cleanup']['archived'] is False
    (home/'fail-archive').unlink()
    workspace=root/'archive-failed-resume'
    _,resumed=engine.scientific_session(workspace,'correction','gpt-6.1-sol','xhigh','Synthetic continuation',{},
        executable=str(root/'codex'),execution=pool,run_key='archive-failed-resume',round_index=1,
        resume_thread_id=first['thread_id'],expected_backend=first['backend'],resume_archived=False)
    assert resumed['thread_id']==first['thread_id']
    assert not any(c['method']=='thread/unarchive' for c in calls(home))
    run_dashboard(root,{'run':{'selection_method':'coverage-guided'},'profile':{'roles':{'correction_001':resumed}}},"""
assert.match(coverageTokenHtml(graph),/resumed research conversation/);
""")


def scripted_session(home, backend, role, turns):
    """Script the fixture's turns for role on the shared server or on the exec fallback."""
    if backend == 'exec':
        (home/'personal').write_text('PERSONAL-SENTINEL')
    (home/('scripted-exec.json' if backend == 'exec' else 'scripted.json')).write_text(json.dumps({role: turns}))


@pytest.mark.parametrize('backend', ['shared', 'exec'])
def test_final_response_is_a_receipt_for_the_saved_result(native, backend):
    import hashlib
    pool,home,root=native
    saved={'marker':'saved','value':23}
    scripted_session(home,backend,'audit',[{'receipt':'valid','response':saved}])
    result,receipt=execute(pool,root,'receipt-'+backend,role='audit')
    workspace=root/('receipt-'+backend)
    reply=engine.read(workspace/'audit-completion.json')
    assert result==saved and engine.read(workspace/'audit-response.json')==saved
    assert reply=={'file':'audit-work/audit.json','sha256':receipt['completion']['sha256']}
    # The retained result keeps the exact bytes its receipt names.
    assert hashlib.sha256((workspace/'audit.json').read_bytes()).hexdigest()==receipt['completion']['sha256']
    assert (workspace/'audit.json').read_bytes()==(workspace/'audit-response.json').read_bytes()
    assert receipt['completion']['kind']=='receipt' and receipt['completion']['problem'] is None
    assert receipt['backend']==(codex_execution.LEGACY if backend=='exec' else codex_execution.SHARED)
    jsonschema.validate(receipt,api_contract.schemas()['ExecutionReceipt'])
    assert engine.read(workspace/'audit-completion-schema.json')==engine.protocol.completion_schema('audit-work/audit.json')
    assert (workspace/'audit-prompt.txt').read_text().endswith(engine.protocol.completion_instruction('audit-work/audit.json'))
    if backend=='exec':
        [launch]=[c['params'] for c in calls(home) if c['method']=='exec']
        argv=launch['argv']
        assert argv[argv.index('--output-schema')+1].endswith('audit-completion-schema.json')
        assert argv[argv.index('-o')+1].endswith('audit-completion.json')
    else:
        [turn]=[c['params'] for c in calls(home) if c['method']=='turn/start']
        assert turn['outputSchema']==engine.protocol.completion_schema('audit-work/audit.json')


@pytest.mark.parametrize('backend', ['shared', 'exec'])
def test_unverifiable_receipt_returns_once_to_the_same_session(native, backend):
    pool,home,root=native
    saved={'marker':'saved','value':29}
    scripted_session(home,backend,'audit',[{'receipt':{'sha256':'0'*64},'response':saved},{'receipt':'valid'}])
    result,receipt=execute(pool,root,'retry-'+backend,role='audit')
    workspace=root/('retry-'+backend)
    retry=receipt['completion']['retry']
    assert result==saved and receipt['completion']['kind']=='receipt'
    assert 'does not match audit-work/audit.json' in retry['problem'] and retry['resumed'] is True
    assert engine.read(workspace/'audit-rejected-completion.json')['sha256']=='0'*64
    jsonschema.validate(receipt,api_contract.schemas()['ExecutionReceipt'])
    if backend=='exec':
        launches=[c['params'] for c in calls(home) if c['method']=='exec']
        assert len(launches)==2 and 'resume' in launches[1]['argv'] and launches[1]['argv'][-2]==receipt['thread_id']
        assert all('approval_policy="never"' in launch['argv'] for launch in launches)
        prompt=launches[1]['prompt']
    else:
        turns=[c['params'] for c in calls(home) if c['method']=='turn/start']
        assert len(turns)==2 and turns[0]['threadId']==turns[1]['threadId']==receipt['thread_id']
        [resumed] = [c['params'] for c in calls(home) if c['method']=='thread/resume']
        assert resumed['approvalPolicy'] == 'never'
        assert resumed['config']['default_permissions'] == codex_execution.VERIFICATION_PROFILE
        prompt=turns[1]['input'][0]['text']
    assert prompt.startswith(engine.protocol.completion_retry_prompt('audit-work/audit.json',retry['problem']))
    events=[json.loads(line)['event'] for line in (workspace/'runtime-progress.jsonl').read_text().splitlines()]
    assert 'audit_completion_rejected' in events and 'audit_capacity_resumed' not in events


@pytest.mark.parametrize('backend', ['shared', 'exec'])
def test_receipt_that_stays_unverifiable_fails_the_audit_without_accepting_a_verdict(native, backend):
    pool,home,root=native
    scripted_session(home,backend,'audit',[{'receipt':{'sha256':'0'*64},'response':{'marker':'draft','value':1}},
                                           {'receipt':{'sha256':'1'*64}}])
    with pytest.raises(RuntimeError, match='completion receipt not verified: The receipt.s SHA-256 1{64}'):
        execute(pool,root,'unverified-'+backend,role='audit')
    workspace=root/('unverified-'+backend)
    receipt=engine.read(workspace/'audit-receipt.json')
    assert receipt['completion']['kind'] is None and 'does not match audit-work/audit.json' in receipt['completion']['problem']
    assert not (workspace/'audit-response.json').exists()


@pytest.mark.parametrize('rounds, broken_saved', [(0, False), (1, False), (0, True)])
def test_inference_evidence_without_passages_in_both_outputs_isolates_its_claims(native, monkeypatch, rounds, broken_saved):
    from copy import deepcopy
    from test_corrections import prepared, audit_for

    pool, home, root = native
    fixture = root / 'fixture'
    fixture.mkdir()
    payload, _ = prepared(fixture, rounds=rounds)
    draft = engine.read(fixture / 'investigation.json')
    draft['evidence'].append({'id': 'E2', 'passage_ids': [], 'relation': 'supports', 'premise_claim_ids': ['C1'],
                              'interpretation': 'Inference from the first claim without a cited passage.'})
    draft['claims'].append(dict(deepcopy(draft['claims'][0]), id='C2', text='A synthetic inference.', evidence_ids=['E2']))
    draft['executive_summary'][0]['claim_ids'] = ['C1', 'C2']
    jsonschema.validate(draft, engine.protocol.investigation_schema())
    bound = engine.bind_payload(fixture, investigation=draft)
    assert bound['mechanical_audit']['evidence_issues'] == {'E2': 'Evidence lacks verbatim: E2'}
    names = ('question-plan.json', 'selection.json', 'reviewed-papers.json', 'papers/W1.txt',
             'texts/W1.txt', 'passages/W1.jsonl', 'download-receipts/W1.json')
    files = {name: (fixture / name).read_text() for name in names}
    files['investigation.json'] = '{' if broken_saved else json.dumps(draft)
    script = {'research': [{'files': files, 'response': draft}], 'audit': [{'response': audit_for(bound)}]}
    if rounds:
        corrected = deepcopy(draft)
        corrected['evidence'][-1]['passage_ids'] = ['W1-p0001']
        script['correction'] = [{'response': {'investigation': corrected, 'responses': [
            {'claim_id': 'C2', 'action': 'revise', 'reason': 'Bind the inference to its source passage.',
             'passage_ids': ['W1-p0001'], 'replacement_claim_ids': ['C2']}]}}]
        script['audit'].append({'response': audit_for(bound)})
    engine.write(home / 'scripted.json', script)
    correction_inputs = []
    open_session = pool.open

    def observe(key, role, workspace, *args, **kwargs):
        if role == 'correction':
            correction_inputs.append(engine.read(workspace / 'rounds' / '001' / 'correction-input.json'))
        return open_session(key, role, workspace, *args, **kwargs)

    monkeypatch.setattr(pool, 'open', observe)
    server = dashboard.make_server(0, registry=root / 'registry.json', root=root / 'data')
    supervisor = server.RequestHandlerClass.supervisor
    supervisor.auth.close()
    supervisor.auth = pool.auth
    supervisor.execution = pool
    pool.can_start = supervisor._can_execute
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', timeout=20, trust_env=False) as client:
            started = client.post('/api/runs', json={'spec': {'question': 'Synthetic fixture question?',
                'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': rounds}}})
            assert started.status_code == 201, started.text
            key = started.json()['key']
            eventually(lambda: not client.get('/api/runs/' + key).json().get('live', True), timeout=25)
            result = client.get('/api/runs/' + key + '/bundle').raise_for_status().json()
            graph = result['research']['answer']
            note = result['research']['profile']['roles']['research']['research_output_note']
            assert note.endswith('Evidence without passage IDs E2 goes to correction or is withheld with the claims '
                                 'that rely on it.')
            if broken_saved:
                assert note.startswith('Canary used the final research response and preserved the differing saved')
            artifact = f'/api/runs/{key}/bundle/artifacts/'
            assert client.get(artifact + 'investigation.json').raise_for_status().json() == draft
            if broken_saved:
                assert client.get(artifact + 'research-saved-investigation.json').text == '{'
            assert graph['verification']['failure'] is None
            assert result['research']['run']['status'] != 'failed'
            if rounds:
                assert [row['claim_ids'] for row in correction_inputs] == [['C2']]
                assert [claim['id'] for claim in graph['claims']] == ['C1', 'C2']
                assert not graph['withheld_claims']
            else:
                assert not correction_inputs
                assert [claim['id'] for claim in graph['claims']] == ['C1']
                [withheld] = graph['withheld_claims']
                assert withheld['claim']['id'] == 'C2' and 'Evidence lacks verbatim: E2' in withheld['reason']
                assert [item['id'] for item in graph['evidence']] == ['E1']
            run_dashboard(root, dict(result['research'], key=key), r"""
const html=answerHtml({...graph.run,key:graph.key},graph);
assert.ok(html.includes('Evidence without passage IDs E2 goes to correction or is withheld'));
""")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize('response_text, resumable', [('unbound', True), ('{', True), ('broken', False)])
def test_run_failed_on_evidence_without_passages_can_resume_from_its_preserved_research(tmp_path, response_text, resumable):
    from copy import deepcopy
    from test_corrections import prepared

    payload, _ = prepared(tmp_path, rounds=0)
    draft = engine.read(tmp_path / 'investigation.json')
    draft['evidence'].append({'id': 'E2', 'passage_ids': [], 'relation': 'supports', 'premise_claim_ids': ['C1'],
                              'interpretation': 'Inference from the first claim without a cited passage.'})
    draft['claims'].append(dict(deepcopy(draft['claims'][0]), id='C2', text='A synthetic inference.', evidence_ids=['E2']))
    saved = draft if resumable else dict(draft, claims='broken')
    engine.write(tmp_path / 'investigation.json', saved)
    (tmp_path / 'research-response.json').write_text(json.dumps(draft) if response_text == 'unbound' else response_text)
    engine.write(tmp_path / 'research-receipt.json', {'exit_code': 0, 'ended_at': engine.now()})
    failure = ('RuntimeError: Research output failed validation. investigation.json contained evidence without '
               'passage IDs E2. research-response.json contained evidence without passage IDs E2. '
               'Available outputs were preserved.')
    assert engine.can_resume_research_output(tmp_path, failure) is resumable
    kept, note = engine._complete_research(tmp_path / 'investigation.json', tmp_path / 'research-response.json',
                                                     engine.protocol.run_investigation_schema(tmp_path))
    assert (kept == draft) is resumable
    if resumable:
        assert note.endswith('Evidence without passage IDs E2 goes to correction or is withheld with the claims that rely on it.')
