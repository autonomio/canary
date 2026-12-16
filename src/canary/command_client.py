"""Application CLI commands are HTTP clients; file reads are explicit input uploads."""
import json
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import quote

import httpx

from .api_client import endpoint

DRAFT_POLL_SECONDS = 5
DRAFTED = {'assessments': 'bias', 'certainty': 'certainty', 'missing-results': 'missing_results'}


def run(args, port):
    def request(client, method, path, **kwargs):
        response = client.request(method, path, **kwargs)
        value = response.json()
        if response.is_error:
            raise ValueError(value.get('error', f'HTTP {response.status_code}'))
        return value
    try:
        with httpx.Client(base_url=endpoint(port), timeout=30, trust_env=False) as client:
            if args.cmd == 'api':
                value = request(client,'GET','/openapi.json')
            elif args.cmd == 'sources' and args.sources_cmd == 'search':
                value = request(client, 'POST', '/api/sources/openalex/search', timeout=45,
                                json={'query': args.query, 'limit': args.limit})
            elif args.cmd == 'sources':
                value = request(client, 'POST', '/api/sources/openalex/recheck', json={})
            elif args.cmd == 'analyses':
                path = '/api/runs/' + quote(args.key, safe='') + '/analyses'
                if args.import_file:
                    source = Path(args.import_file)
                    value = request(client, 'POST', path, json={'file_name': source.name, 'content': source.read_text(encoding='utf-8')})
                else:
                    value = request(client, 'GET', path)
            elif args.cmd == 'documents':
                root = '/api/runs/' + quote(args.key, safe='') + '/documents'
                if bool(args.upload) != bool(args.kind):
                    raise ValueError('Upload a document with --upload FILE and say what it is with --kind protocol, '
                                     'registration or manuscript')
                if args.upload:
                    source = Path(args.upload)
                    with source.open('rb') as stream:
                        uploaded = request(client, 'POST', '/api/inputs', content=stream, timeout=None,
                                           headers={'Content-Type': 'application/octet-stream',
                                                    'Content-Length': str(source.stat().st_size)})
                    value = request(client, 'POST', root, json={'kind': args.kind, 'file_name': source.name,
                                                                'input_id': uploaded['id']})
                elif args.propose:
                    route = root + '/' + quote(args.propose, safe='') + '/proposals'
                    value = request(client, 'POST', route, json={})
                    print(f"Proposing answers {value['id']}; this runs a model session and can take several minutes.",
                          file=sys.stderr)
                    while value['status'] == 'pending':
                        time.sleep(DRAFT_POLL_SECONDS)
                        value = request(client, 'GET', route + '/' + value['id'])
                else:
                    value = request(client, 'GET', root + ('/' + quote(args.read, safe='') if args.read else ''))
            elif args.cmd == 'recheck':
                if args.recheck_cmd == 'start':
                    source = Path(args.input)
                    with source.open('rb') as stream:
                        uploaded = request(client, 'POST', '/api/inputs', content=stream,
                            timeout=None, headers={'Content-Type':'application/octet-stream',
                                                   'Content-Length':str(source.stat().st_size)})
                    value = request(client, 'POST', '/api/rechecks',
                                    json={'input_id': uploaded['id'], 'claim_ids': args.claim_ids})
                else:
                    path = '/api/rechecks/' + quote(args.id, safe='')
                    value = request(client, 'GET', path + ('/contribution' if args.contribution else ''))
            elif args.cmd == 'evaluations':
                value = request(client, 'GET', '/api/evaluations' + ('/' + quote(args.evaluation_id, safe='') if args.evaluation_id else ''))
            elif args.cmd == 'investigations' and args.import_csv:
                if not (args.synthesis and args.kind and args.by and args.role):
                    raise ValueError('Name the synthesis, the kind of analysis and the person importing with --synthesis, '
                                     '--kind, --by and --role')
                root = '/api/runs/' + quote(args.key, safe='')
                source = Path(args.import_csv)
                value = request(client, 'POST', root + '/investigations/import', json={
                    'request_id': 'cli-' + secrets.token_hex(12),
                    'expected_last_entry': request(client, 'GET', root + '/review-decisions')['last_entry'],
                    'by': {'name': args.by, 'role': args.role}, 'interface': 'cli', 'synthesis_id': args.synthesis,
                    'kind': args.kind, 'csv': source.read_text(encoding='utf-8-sig'), 'file_name': source.name,
                    'factor': args.factor, 'pre_specified': {'yes': True, 'no': False}.get(args.pre_specified)})
            elif args.cmd in DRAFTED and (args.draft or args.read_draft):
                root = '/api/runs/' + quote(args.key, safe='') + '/assessment-drafts'
                if args.read_draft:
                    value = request(client, 'GET', root + '/' + quote(args.read_draft, safe=''))
                else:
                    value = request(client, 'POST', root, json={'kind': DRAFTED[args.cmd], 'target': args.draft})
                    print(f"Drafting {args.cmd.replace('-', ' ')} {value['id']} for {args.draft}; this runs a model session "
                          "and can take several minutes.", file=sys.stderr)
                    while value['status'] == 'pending':
                        time.sleep(DRAFT_POLL_SECONDS)
                        value = request(client, 'GET', root + '/' + value['id'])
            elif args.cmd in ('studies', 'syntheses', 'assessments', 'certainty', 'missing-results', 'investigations'):
                value = request(client, 'GET', '/api/runs/' + quote(args.key, safe='') + '/' + args.cmd)
            elif args.cmd == 'discussion':
                root = '/api/runs/' + quote(args.key, safe='') + '/discussion/drafts'
                if args.read:
                    value = request(client, 'GET', root + '/' + quote(args.read, safe=''))
                else:
                    value = request(client, 'POST', root, json={})
                    print(f"Drafting discussion {value['id']}; this runs a model session and can take several minutes.",
                          file=sys.stderr)
                    while value['status'] == 'pending':
                        time.sleep(DRAFT_POLL_SECONDS)
                        value = request(client, 'GET', root + '/' + value['id'])
            elif args.cmd == 'checklist' and (args.questions or args.answer or args.guided):
                from . import checklist_cli
                value = checklist_cli.run(args, lambda method, path, **kwargs: request(client, method, path, **kwargs))
                if value is None:
                    return 0
            elif args.cmd == 'measurement':
                from . import measurement_cli
                value = measurement_cli.run(args, lambda method, path, **kwargs: request(client, method, path, **kwargs))
            elif args.cmd in ('checklist', 'methods', 'protocol'):
                value = request(client, 'GET', '/api/runs/' + quote(args.key, safe='') + '/prisma/' + args.cmd)
            elif args.cmd == 'decisions':
                path = '/api/runs/' + quote(args.key, safe='') + '/review-decisions'
                if args.field:
                    value = request(client, 'GET', '/api/runs/' + quote(args.key, safe='') + '/value-correction',
                                    params={'subject': args.field})
                elif args.submit:
                    body = json.loads(Path(args.submit).read_text(encoding='utf-8'))
                    if isinstance(body, dict):
                        body.setdefault('interface', 'file_import')
                    value = request(client, 'POST', path, json=body)
                else:
                    value = request(client, 'GET', path, params={'last_entry':args.edition} if args.edition else None)
            elif args.cmd == 'ask':
                if args.out != './out/question':
                    raise ValueError('--out is replaced by API-owned storage; retrieve the returned run with canary bundle RUN_KEY')
                retrieval = {'target_papers': args.minimum_papers}
                if args.add_source:
                    retrieval['additional_sources'] = list(dict.fromkeys(args.add_source))
                if args.citation_graph:
                    retrieval['selection'] = 'citation_graph'
                if args.screen_all:
                    retrieval['selection'] = 'screen_all'
                spec = {'question': args.question, 'retrieval': retrieval}
                if args.protocol_author is not None:
                    spec['protocol_author'] = args.protocol_author
                if args.study_brief is not None:
                    spec['study_brief'] = args.study_brief
                value = request(client, 'POST', '/api/runs', json={'spec': spec})
            elif args.cmd == 'runs':
                verb = args.runs_cmd
                key = quote(getattr(args, 'key', ''), safe='')
                if verb in ('list', 'status', 'show', 'log'):
                    path = {'list':'/api/runs', 'status':'/api/status', 'show':'/api/runs/'+key,
                            'log':'/api/runs/'+key+'/log'}[verb]
                    params = {'tail': args.tail} if verb == 'log' else None
                    value = request(client, 'GET', path, params=params)
                elif verb == 'adopt':
                    value = request(client, 'POST', '/api/runs/import', json={
                        'server_path': args.bundle, 'name': args.name, 'brief': args.brief})
                elif verb in ('footprint','discover'):
                    value = request(client,'GET','/api/footprint') if verb=='footprint' else request(client,'POST','/api/footprint/refresh',json={})
                elif verb == 'start':
                    from .runs import ambient_launch_env
                    argv = list(args.argv)
                    if argv and argv[0] == '--': argv.pop(0)
                    value = request(client, 'POST', '/api/runs', json={'name':args.name,'brief':args.brief,'argv':argv,'env':ambient_launch_env()})
                elif verb == 'interrupt-correction':
                    value = request(client, 'POST', '/api/runs/' + key + '/interrupt-correction', json={'round': args.round})
                else:
                    body = {'name':args.name,'brief':args.brief} if verb == 'rerun' else {}
                    value = request(client, 'POST', '/api/runs/'+key+'/'+verb, json=body)
            else:
                options = {k:v for k,v in vars(args).items() if k not in ('cmd','port')}
                if options.get('csv'):
                    source = Path(options['csv'])
                    with source.open('rb') as stream:
                        uploaded = request(client, 'POST', '/api/inputs', content=stream,
                            headers={'Content-Type':'application/octet-stream','Content-Length':str(source.stat().st_size)})
                    options['csv'] = 'input:' + uploaded['id']
                value = request(client, 'POST', '/api/actions', json={'command':args.cmd,'options':options})
        if args.cmd == 'runs' and args.runs_cmd == 'list':
            print(f"{'KEY':28} {'STATUS':12} {'KIND':8} NAME")
            for row in value['runs']:
                pause = row.get('capacity_pause')
                note = (f"  [waiting for model capacity; {pause.get('role')} resumes {pause.get('resume_at')}]"
                        if isinstance(pause, dict) else '')
                hold = row.get('capacity_hold')
                if hold and row.get('can_resume'):
                    round_label = f" round {hold['round']}" if hold['round'] is not None else ''
                    note = f"  [model capacity pause; {hold['role']}{round_label}; canary runs resume {row['key']}]"
                if row.get('status') == 'declined':
                    note = '  [model safety decline]'
                error = row.get('native_error')
                if isinstance(error, dict) and error.get('code') == 'bio_policy':
                    phase = error.get('phase')
                    note = '  [provider biological safety stop' + (f'; phase: {phase}' if phase else '') + ']'
                print(f"{row.get('key','?'):28} {row.get('status','?'):12} {row.get('kind','?'):8} {row.get('name','')}{note}")
        elif args.cmd == 'runs' and args.runs_cmd == 'log':
            if args.stream in ('all','timeline'):
                for ev in value.get('timeline', []):
                    print(f"{ev['t']} s{ev['seq']} [{ev['source']}:{ev['phase']}/{ev['event']}] {ev['detail']}")
            if args.stream in ('all','console'):
                console = value.get('console', {})
                print('--- console ---' if console.get('present') else '--- console: '+console.get('note','unavailable'))
                print('\n'.join(console.get('lines', [])))
        elif args.cmd == 'runs' and args.runs_cmd == 'adopt':
            print(f"adopted {value['key']}: {value['name']} [{value['status']}]")
        else:
            print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, httpx.HTTPError) as error:
        print('Canary API command failed: '+str(error), file=sys.stderr);return 1
