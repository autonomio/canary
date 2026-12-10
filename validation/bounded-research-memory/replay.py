"""Replay a saved audit through resume, bundling and HTTP delivery, without inference.

Prepare a synthetic workspace outside the replay cgroup. Run "replay" in a
cgroup with a 3 GiB memory limit, no swap and two CPU threads. The background
allocation represents the other processes sharing the instance.
"""
import argparse
import base64
import hashlib
import json
import mmap
import os
import runpy
from pathlib import Path
import subprocess
import sys
import threading
import time

import httpx

from canary import (bundle_connectors, bundle_encoding, compact_bundle, coverage_export,
                    coverage_runtime, dashboard, research_bundle, research_spec, revision_artifacts, runs)

KEY = 'large-synthetic-run'
MIB = 1024 * 1024


def prepare(root):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
    from test_verified_exports import finish

    workspace = root / 'container-out' / KEY
    workspace.mkdir(parents=True)
    payload, _ = finish(workspace)
    # Saved round inputs can dominate both the research payload and the view.
    # Add synthetic context to an existing recorded round while leaving the audited
    # claim, source bindings and independent verdict intact.
    text = 'Synthetic observations preserve this text across the export. ' * 34
    payload['claim_revisions'][0]['payload']['fixture_context'] = [
        f'{number} {text}' + ('\U0001f4d6' if number % 16 == 0 else '') for number in range(49_000)
    ]
    payload['history_manifest'] = revision_artifacts.inventory(payload['claim_revisions'])
    investigation = coverage_runtime.read(workspace / 'investigation.json')
    investigation['fixture_context'] = [f'{number} {text}' for number in range(13_000)]
    payload['fixture_context'] = investigation['fixture_context']
    coverage_runtime.write(workspace / 'investigation.json', investigation)
    coverage_runtime.write(workspace / 'payload.json', payload)
    (workspace / '.run-reservation').touch()
    hold = {'role': 'audit', 'round': 1, 'reason': 'server_overloaded'}
    record = coverage_runtime.read(workspace / 'run.json')
    coverage_runtime.write(workspace / 'run.json', dict(record, status='capacity_paused', capacity_hold=hold))
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    staged = root / 'staged.json'
    research_bundle.write_json(staged, research_spec.compile_research('question: Synthetic fixture question?'))
    coverage_runtime.write(staged.with_suffix('.native-capacity.json'), {'capacity_hold': hold})
    runs.register_start(KEY, KEY, '', kind='question', bundle=str(workspace), status='capacity_paused',
                        run_spec_path=str(staged), path=root / 'registry.json',
                        launch_argv=[sys.executable, __file__, 'worker', str(root)])
    print(json.dumps({file: (workspace / file).stat().st_size for file in ('payload.json', 'answer.json')}), flush=True)


def worker(root):
    def trace(module, name):
        action = getattr(module, name)

        def measured(*args, **kwargs):
            with (root / 'worker-stages.log').open('a', encoding='utf-8') as stream:
                rss = next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('VmRSS:'))
                stream.write(f'{name} started at {rss} KiB RSS\n')
            result = action(*args, **kwargs)
            with (root / 'worker-stages.log').open('a', encoding='utf-8') as stream:
                stream.write(f'{name} finished\n')
            return result

        setattr(module, name, measured)

    trace(coverage_runtime, 'record_verified_result')
    trace(coverage_export, 'export_bundle')
    trace(bundle_connectors, 'resolvent')
    trace(bundle_encoding, 'encode')
    trace(compact_bundle, 'manifest')

    def replay_saved_audit(question, workspace, **options):
        assert options['resume_capacity']
        payload = coverage_runtime.read(workspace / 'payload.json')
        record = coverage_runtime.read(workspace / 'run.json')
        record.pop('capacity_hold', None)
        coverage_runtime.record_verified_result(workspace, payload, record)
        coverage_runtime.write(workspace / 'run.json', record)
        return payload

    coverage_runtime.run = replay_saved_audit
    sys.argv[1:] = [os.environ['CANARY_RUN_SPEC'], os.environ['OUT']]
    runpy.run_module('canary.research_bundle', run_name='__main__', alter_sys=True)


def poll_answer(url, stop, lengths, errors):
    try:
        with httpx.Client(base_url=url, trust_env=False, timeout=300) as client:
            while not stop.is_set():
                with client.stream('GET', f'/api/runs/{KEY}/research') as response:
                    response.raise_for_status()
                    size = sum(map(len, response.iter_bytes()))
                    assert size == int(response.headers['Content-Length'])
                    lengths.append(size)
    except Exception as error:
        errors.append(error)


def receive(client, root):
    route = f'/api/runs/{KEY}/exports/resolvent'
    manifest = client.get(route).raise_for_status().json()
    if manifest.get('format') != 'canary.export-parts.v1':
        return manifest
    path = root / 'received.json'
    sha = hashlib.sha256()
    size = 0
    with path.open('wb') as stream:
        for index in range(1, manifest['part_count'] + 1):
            part = client.get(route, params={'part': index}).raise_for_status().json()
            body = base64.b64decode(part['data'], validate=True)
            assert part['part'] == index and hashlib.sha256(body).hexdigest() == part['sha256']
            size += len(body)
            sha.update(body)
            stream.write(body)
    assert size == manifest['bytes'] and sha.hexdigest() == manifest['sha256']
    print(json.dumps({'export_bytes': size, 'export_parts': manifest['part_count']}), flush=True)
    with path.open(encoding='utf-8') as stream:
        return json.load(stream)


def allocate_background(mib):
    with mmap.mmap(-1, mib * MIB, flags=mmap.MAP_PRIVATE) as memory:
        for offset in range(0, len(memory), mmap.PAGESIZE):
            memory[offset] = 1
        print('ready', flush=True)
        sys.stdin.buffer.read(1)


def replay(root, background_mib):
    dashboard.CodexAuth.worker_environment = lambda self: {'CODEX_HOME': str(root / 'auth')}
    with subprocess.Popen([sys.executable, __file__, 'background', str(root),
                           '--background-mib', str(background_mib)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as background:
        assert background.stdout.readline() == b'ready\n'
        server = dashboard.make_server(0, registry=root / 'registry.json', root=root)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        url = f'http://127.0.0.1:{server.server_port}'
        stop, lengths, errors = threading.Event(), [], []
        watcher = threading.Thread(target=poll_answer, args=(url, stop, lengths, errors))
        watcher.start()
        try:
            with httpx.Client(base_url=url, trust_env=False, timeout=300) as client:
                route = f'/api/runs/{KEY}'
                resumed = client.post(route + '/resume', json={}).raise_for_status().json()
                assert resumed == {'key': KEY, 'status': 'starting'}
                service = server.RequestHandlerClass.supervisor
                deadline = time.monotonic() + 300
                while KEY in service.owned:
                    assert time.monotonic() < deadline, 'Saved audit replay did not settle'
                    time.sleep(.1)
                stop.set()
                watcher.join()
                row = client.get(route).raise_for_status().json()
                print(json.dumps({'status': row['status'], 'research_responses': len(lengths),
                                  'response_max_bytes': max(lengths, default=0)}), flush=True)
                assert row['status'] in ('answered', 'complete') and not row['live'], row.get('failure')
                assert not errors, errors
                assert max(lengths) >= 100_000_000
                workspace = root / 'container-out' / KEY
                assert compact_bundle.exists(workspace) and not (workspace / 'payload.json').exists()
                report = receive(client, root)
                verification = report['method_metadata']['verification']
                assert verification['version'] == 1 and verification['supported_claims'] == 1
                assert len(report['claims']) == 1
                assert report['claims'][0]['statement'] == 'A synthetic attributed finding.'
                print(json.dumps({'verification': verification['version'], 'claims': len(report['claims'])}), flush=True)
        finally:
            stop.set()
            watcher.join()
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['prepare', 'worker', 'replay', 'background'])
    parser.add_argument('root', type=Path)
    parser.add_argument('--background-mib', type=int, default=896)
    args = parser.parse_args()
    if args.stage == 'prepare':
        prepare(args.root)
    elif args.stage == 'worker':
        worker(args.root)
    elif args.stage == 'background':
        allocate_background(args.background_mib)
    else:
        replay(args.root, args.background_mib)
