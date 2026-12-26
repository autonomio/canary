"""Runs dashboard daemon: serve the runs table UI and own run processes.

Localhost-only control plane (default 127.0.0.1:8789). Owns container runs
it starts (spawn/wait/register), pauses and unpauses live worker
containers, relaunches recorded specs, and serves the dashboard UI plus a
JSON API. No auth: never bound beyond loopback, owner machine only.

Runs survive daemon exit by design (detached process group); on every
listing the daemon reconciles registry rows against live containers, so a
restart never leaves phantom "running" rows.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse, quote, unquote
from xml.etree import ElementTree

from . import runs
from .codex_auth import AuthError, CodexAuth
from . import artifact_json, bundle_connectors, jsonl, methods, prisma, review_history
from . import research_bundle as bundle_store
from .research_spec import CompileError, compile_research, compile_mapping, verify_compiled, verify_recorded
from .runtime_paths import resource_root
from . import processes

QUESTION_ENGINE_ROOT = Path(os.environ.get("CANARY_QUESTION_ENGINE_ROOT", resource_root())).resolve()
DEFAULT_PORT = 8789
MAX_BODY = 64 * 1024
FINDINGS_TTL_S = 60
INSPECT_TTL_S = 2

UI_PATH = resource_root() / "scripts" / "dashboard" / "index.html"
INTER_FONT_PATH = UI_PATH.parent / "assets" / "InterVariable.woff2"
RESEARCH_CSS_PATH = UI_PATH.parent / "assets" / "research.css"
FINLANDICA_FONT_PATH = UI_PATH.parent / "assets" / "Finlandica-Regular.woff2"
FINLANDICA_LICENSE_PATH = UI_PATH.parent / "assets" / "Finlandica-LICENSE.txt"


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (slug or "run")[:40]


def validate_launch(argv: list) -> list[str]:
    """Only the disposable-worker launcher may be started (contained by design).

    Anything else is refused: the daemon never runs arbitrary host commands.
    Tests monkeypatch this to substitute a stub launcher.
    """
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError("argv must be a non-empty string list")
    coverage_launcher = (QUESTION_ENGINE_ROOT / "scripts/coverage_run.sh").resolve()
    if len(argv) >= 2 and Path(argv[1]).resolve() == coverage_launcher:
        if len(argv) != 4 or argv[0] != "bash" or argv[2] != "ask" or not argv[3].strip():
            raise ValueError("coverage launch must be bash scripts/coverage_run.sh ask QUESTION")
        return list(argv)
    if len(argv) < 2 or argv[0] not in ("bash", "sh"):
        raise ValueError("launch must invoke an approved research launcher via bash/sh")
    if not argv[1].replace("\\", "/").endswith("scripts/container_run.sh"):
        raise ValueError("launch must invoke scripts/container_run.sh")
    return list(argv)


def _docker(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def note_earlier_investigation_schema(workspace, role, round_index=None):
    """Say in the run's timeline when this session also accepts records under the schema an earlier release started."""
    from . import coverage_protocol as protocol, coverage_runtime as engine
    started = protocol.started_investigation_schema(workspace) if role != 'audit' else None
    if started is None or started == protocol.investigation_schema():
        return None
    digest = protocol.schema_digest(started)
    release = protocol.INVESTIGATION_SCHEMAS[digest]
    text = (f'This run started on Canary {release}. Its {role} session still accepts records written under that '
            "release's investigation schema.")
    engine.event(workspace, 'earlier_investigation_schema', role=role, round=round_index, schema_sha256=digest,
                 release=release, text=text)
    return text


class Supervisor:
    """Owns daemon-started runs; reconciles registry against live containers."""

    def __init__(self, registry: str | Path = runs.REGISTRY,
                 root: str | Path = runs.ROOT):
        self.auth = CodexAuth()
        from .codex_execution import CodexExecution
        self.execution = CodexExecution(self.auth, self._can_execute)
        self.port = DEFAULT_PORT
        self.registry = Path(registry)
        self.root = Path(root)
        self.owned: dict[str, subprocess.Popen] = {}
        self.lock = threading.Lock()
        self._inspect_cache: dict[str, tuple[float, dict]] = {}
        self.findings_cache: dict = {"at": 0.0, "data": None}
        self.export_cache = bundle_connectors.ExportCache()
        from .claim_recheck import Rechecks
        from .discussion_draft import Drafts
        self.rechecks = Rechecks(self.root, self.execution)
        self.drafts = Drafts(self.root, self.execution)
        from . import document_proposals
        self.proposals = Drafts(self.root, self.execution, 'document-proposals', document_proposals.propose,
                                document_proposals.PROMPT_REFERENCE, document_proposals.FIELDS)
        from . import assessment_drafts
        self.assessment_drafts = Drafts(self.root, self.execution, 'assessment-drafts', assessment_drafts.draft,
                                        assessment_drafts.PROMPT_REFERENCE, assessment_drafts.FIELDS)
        from . import measurement_scoring
        self.scoring = Drafts(self.root, self.execution, 'measurement-scoring', measurement_scoring.score,
                              measurement_scoring.PROMPT_REFERENCE, measurement_scoring.FIELDS)

    def footprint(self, *, refresh=False):
        from . import footprint
        with self.lock:
            return (footprint.refresh if refresh else footprint.status)(self.root,self.registry)

    # -- spawning --

    def start(self, name: str, brief: str, argv: list[str],
              env: dict | None = None, *, compiled: dict | None = None, action: dict | None = None,
              continuation: dict | None = None) -> dict:
        argv = validate_launch(argv) if action is None else []
        extra = runs.sanitize_launch_env(env)
        if not name.strip() or len(name) > 120:
            raise ValueError("name must be 1..120 chars")
        if len(brief) > 2000:
            raise ValueError("brief must be at most 2000 chars")
        stamp = runs.utcnow()[:16].replace(":", "").replace("T", "-").replace("-", "")
        base = f"{slugify(name)}-{stamp}"
        key, bundle, n = base, None, 0
        while True:
            candidate = base if n == 0 else f"{base}-{n}"
            out = self.root / "container-out" / candidate
            if not out.exists() and runs.get(candidate, self.registry) is None:
                key, bundle = candidate, out
                break
            n += 1
        native = (len(argv) > 2 and argv[2] == "ask" and
                  Path(argv[1]).resolve() in {(QUESTION_ENGINE_ROOT / "scripts/container_run.sh").resolve(),
                                              (QUESTION_ENGINE_ROOT / "scripts/coverage_run.sh").resolve()})
        native_environment = self.auth.worker_environment() if native else {}
        kind = action['command'] if action else "question" if native else argv[2] if len(argv) > 2 else "?"
        launch_root = QUESTION_ENGINE_ROOT if native else self.root
        packet_path = None
        if native or action:
            if native:
                compiled = verify_compiled(compiled or compile_mapping({'question': argv[3]}))
                if compiled['resolved']['question'] != argv[3]:
                    raise ValueError("Question disagrees with compiled specification")
                if continuation is not None:
                    compiled = dict(compiled, correction_checkpoint=continuation)
            inputs = self.root / "run-inputs"
            inputs.mkdir(parents=True, exist_ok=True)
            # Exclusive input creation reserves the key even before the worker starts.
            while True:
                if bundle.exists() or runs.get(key, self.registry) is not None:
                    n += 1
                    key = f"{base}-{n}"
                    bundle = self.root / "container-out" / key
                    continue
                packet_path = inputs / (key + ".json")
                try:
                    with packet_path.open("x") as stream:
                        json.dump(action or compiled, stream, ensure_ascii=False)
                    break
                except FileExistsError:
                    n += 1
                    key = f"{base}-{n}"
                    bundle = self.root / "container-out" / key
        if action:
            argv = [sys.executable, '-m', 'canary.service_commands', str(packet_path.resolve())]
        proc, logfh = self._launch_worker(key, bundle, name, brief, argv, launch_root, extra, packet_path,
                                         native_environment if native else None)
        with self.lock:
            self.owned[key] = proc
        runs.register_start(key, name, brief, kind, str(bundle), "",
                            shlex.join(argv), path=self.registry,
                            launch_argv=list(argv), launch_env=extra,
                            run_spec_path=str(packet_path) if native else "",
                            action_spec_path=str(packet_path) if action else "",
                            worker={'pid': proc.pid, 'identity': processes.identity(proc.pid)} if native or action else None)
        threading.Thread(target=self._wait, args=(key, proc, logfh),
                         daemon=True).start()
        return {"key": key, "bundle": str(bundle)}

    def _launch_worker(self, key, bundle, name, brief, argv, launch_root, extra, packet_path,
                       native_environment, *, resume=False):
        env = dict(os.environ, OUT=str(bundle), RUN_KEY=key,
                   RUN_NAME=name, RUN_BRIEF=brief,
                   CANARY_DATA_DIR=str(self.root.resolve()),
                   CANARY_RUNS_PORT=str(self.port),
                   CANARY_API_URL=f'http://127.0.0.1:{self.port}',
                   CANARY_RUNS_REGISTRY=str(self.registry))
        env.update(extra)
        if packet_path is not None:
            env["CODEX_HOME"] = self.auth.home
            env.update(native_environment or {})
            env["CANARY_COVERAGE_PYTHON"] = sys.executable
            env['CANARY_CANCEL_MARKER'] = str(packet_path.with_suffix('.cancel'))
            if native_environment is not None:
                env["CANARY_RUN_SPEC"] = str(packet_path.resolve())
                env['CANARY_COMPACT_OUTPUT'] = '1'
                if resume:
                    env['CANARY_RESUME_CAPACITY'] = '1'
        launcher_log = self.root / "container-out" / f"{key}.launcher.log"
        launcher_log.parent.mkdir(parents=True, exist_ok=True)
        logfh = open(launcher_log, "a", encoding="utf-8", errors="replace")
        try:
            proc = subprocess.Popen(argv, cwd=launch_root, env=env,
                                    stdout=logfh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL,
                                    start_new_session=True)
        except Exception:
            logfh.close()
            raise
        return proc, logfh

    def start_action(self, body: dict) -> dict:
        from .service_commands import prepare
        if not isinstance(body, dict) or set(body) != {'command','options'}:
            raise ValueError('Expected command and typed options')
        prepare(body['command'], body['options'], self.root, self.registry)
        if body['command'] == 'inspect':
            from .report import read_bundle
            options = prepare(body['command'], body['options'], self.root, self.registry)
            return read_bundle(options['bundle'])
        return self.start(body['command']+' '+str(body['options'].get('question',''))[:80],
                          'Retained compatibility workflow: '+body['command'], [], action=body)

    def start_question(self, question: str, name: str = "", brief: str = "", *, research_state: dict | None = None, continue_research: bool = False) -> dict:
        question = question.strip()
        if not question:
            raise ValueError("question cannot be empty")
        context = ({'research_state': research_state, 'continue_research': continue_research}
                   if research_state is not None or continue_research is not False else {})
        return self.start(name or question[:120], brief or question[:2000],
                          ["bash", str(QUESTION_ENGINE_ROOT / "scripts/coverage_run.sh"), "ask", question],
                          compiled=compile_mapping({'question': question, **context}))

    def start_compiled(self, packet: dict, name: str = "", brief: str = "") -> dict:
        packet = verify_compiled(packet)
        from .source_adapters import configured
        configured(self.root, packet['resolved']['retrieval'].get('additional_sources', []))
        if packet['resolved']['retrieval']['corpus'] == 'local_text':
            from .local_text import validate_access
            validate_access(packet['resolved']['retrieval']['local_text'])
        question = packet['resolved']['question']
        started = self.start(name or question[:120], brief or question[:2000],
            ["bash", str(QUESTION_ENGINE_ROOT / "scripts/coverage_run.sh"), "ask", question], compiled=packet)
        return dict(started, spec_sha256=packet['spec_sha256'], bundle_url=f"/api/runs/{started['key']}/bundle")

    def continue_corrections(self, key: str) -> dict:
        row = runs.get(key, self.registry)
        if row is None:
            raise KeyError(key)
        if row.get('status') in runs._ACTIVE_STATUS or not row.get('run_spec_path') or row.get('adopted'):
            raise ValueError('Continuation requires a stopped Canary-owned research run')
        source = Path(row['bundle']).resolve()
        try:
            bundle = bundle_store.read(source)
            final, _ = bundle_store.correction_checkpoint(source, bundle)
            checkpoint = {'key': key, 'workspace': str(source), 'bundle_sha256': bundle_store.file_hash(source/'bundle.json'),
                          'audit_round': final['verification']['pending_correction']['audit_round']}
        except (OSError, KeyError) as error:
            raise ValueError('The sealed correction checkpoint could not be read') from error
        packet = bundle['specification']
        suffix = ' (continued corrections)'
        started = self.start(str(row.get('name') or key)[:120 - len(suffix)] + suffix, row.get('brief', ''),
            ["bash", str(QUESTION_ENGINE_ROOT / "scripts/coverage_run.sh"), "ask", packet['resolved']['question']],
            compiled=packet, continuation=checkpoint)
        return dict(started, **{'from': key})

    def _wait(self, key: str, proc: subprocess.Popen, logfh) -> None:
        try:
            rc = proc.wait()
        finally:
            try:
                logfh.close()
            except OSError:
                pass
        # Finish and drop ownership atomically: reconcile interrupts any
        # unowned running row, so the two must never be observed apart.
        row = runs.get(key, self.registry)
        bundle = row.get("bundle", "") if row else ""
        staged = row.get('run_spec_path') if row else None
        alarm = getattr(signal, 'SIGALRM', None)
        timed_out = bool(staged and alarm is not None and rc == -alarm)
        from . import finalization
        premise_interrupted = bool(rc and staged and (finalization.state(staged) or {}).get('phase') == 'premise_audit_inputs')
        self.execution.cancel(key, remember=rc != 0 and not premise_interrupted)
        if timed_out:
            # Close admission before stopping tools that may still hold the workspace.
            with self.lock:
                row = runs.get(key, self.registry)
                row['execution_closed'] = True
                runs.upsert(row, self.registry)
            for tool in processes.tool_receipts(self.root, key):
                processes.stop_tree(tool)
        with self.lock:
            try:
                row = runs.get(key, self.registry)
                status = 'cancelled' if row and row.get('cancel_requested_at') else 'done' if rc == 0 else 'failed'
                if status == 'failed' and timed_out:
                    status = runs.FINALIZATION_TIMED_OUT
                elif status == 'failed' and premise_interrupted:
                    status = 'interrupted'
                finished = runs.register_finish(key, status, bundle, path=self.registry)
            finally:
                self.owned.pop(key, None)
        paused = finished and finished.get('status') == 'capacity_paused'
        if staged and not paused and not timed_out and not (finished or {}).get('can_resume_finalization') and not (
                rc and row and row.get('resuming_finalization')):
            finalization.clear(staged)
        from . import compact_bundle
        if rc == 0 and bundle and compact_bundle.exists(bundle):
            # Service-owned tool/staging receipts are working data too. Native
            # account/session storage belongs to Codex and is never removed here.
            shutil.rmtree(self.root/'run-tools'/key, ignore_errors=True)
            for path in (self.root/'run-inputs'/(key+'.json'),
                         self.root/'run-inputs'/(key+'.cancel'),
                         self.root/'container-out'/(key+'.launcher.log')):
                path.unlink(missing_ok=True)

    # -- live state --

    def inspect(self, container: str) -> dict:
        """Cached docker state probe. Missing docker/daemon → {live: False}."""
        now = time.monotonic()
        hit = self._inspect_cache.get(container)
        if hit and now - hit[0] < INSPECT_TTL_S:
            return hit[1]
        state: dict = {"live": False, "container_state": "missing"}
        try:
            r = _docker("inspect", "-f", "{{.State.Running}} {{.State.Paused}}",
                        container, timeout=10)
            if r.returncode == 0:
                running, paused = r.stdout.strip().split()
                live = running == "true"
                state = {"live": live,
                         "container_state": ("paused" if paused == "true"
                                             else "running" if live else "exited")}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        self._inspect_cache[container] = (now, state)
        return state

    def reconcile(self, key: str | None = None) -> list[dict]:
        """Fold live truth over registry rows; finish stale launch rows."""
        rows = runs.load(self.registry)
        if key is not None:
            rows = [row for row in rows if row.get('key') == key]
        for row in rows:
            if row.get('bundle'):
                location = Path(row['bundle'])
                row['bundle_missing'] = not (location if location.is_absolute() else self.root/location).is_dir()
            if row.get('retention', {}).get('mode') == 'bundle_only' and not row.get('resuming_finalization'):
                row.update(live=False, can_cancel=False)
                continue
            if isinstance(row.get('worker'), dict):
                alive = processes.live(row['worker'])
                staged = row.get('run_spec_path')
                finalizing = bool(staged and processes.finalization_marker(staged).is_file())
                if not alive and row.get('status') in runs._ACTIVE_STATUS:
                    with self.lock:
                        if row['key'] in self.owned:
                            # The waiter has the exit code and registers the outcome.
                            row.update(runs.get(row['key'], self.registry) or {})
                        else:
                            parsed = runs.parse_bundle(row['bundle'])
                            status = ('cancelled' if row.get('cancel_requested_at') else 'interrupted'
                                      if finalizing or parsed.get('status') in runs._ACTIVE_STATUS else 'done')
                            row.update(runs.register_finish(row['key'], status, row.get('bundle', ''), path=self.registry) or {})
                elif alive and row.get('status') != 'cancelling':
                    parsed = runs.parse_bundle(row['bundle'])
                    if parsed.get('status') == 'cancelled' and not row.get('resuming_finalization'):
                        parsed.update(status='cancelling', recorded_status='cancelled')
                    row.update({k:v for k,v in parsed.items() if v not in (None,'?',{})})
                elif not alive and row.get('status') != runs.FINALIZATION_TIMED_OUT:
                    # A restart observer may have registered an older completion
                    # using observation time. The recorded run remains authoritative.
                    parsed = runs.parse_bundle(row['bundle'])
                    if parsed.get('ended_at') and not parsed.get('ended_at_estimated'):
                        for field in ('started_at','ended_at','duration_seconds','timing_source','ended_at_estimated'):
                            row[field] = parsed.get(field)
                status = row.get('status')
                if alive and (finalizing or row.get('resuming_finalization')) and status != 'cancelling':
                    from . import finalization
                    row.update(status='finalizing', recorded_status=status,
                               finalization=finalization.state(staged), can_resume_finalization=False)
                row.update(live=alive, can_cancel=alive and not row.get('execution_closed') and
                           status in runs._ACTIVE_STATUS and status != 'cancelling')
                continue
            container = row.get("container") or ""
            if not container and row.get("bundle"):
                bundle = Path(row["bundle"])
                if not bundle.is_absolute():
                    bundle = self.root / bundle
                native = _load_json_file(bundle / "run.json", {})
                if isinstance(native, dict) and native.get("kind") == "question":
                    # External CLI runs publish their own state and timing; a
                    # missing Docker container does not mean they have stopped.
                    parsed = runs.parse_bundle(bundle)
                    if row.get("status") in runs._FAILURE_STATUS and parsed.get("status") in runs._ACTIVE_STATUS:
                        parsed.update(status=row["status"], ended_at=row.get("ended_at"))
                    row.update(parsed)
                    row["live"] = False
                    if parsed.get('status') in runs._ACTIVE_STATUS:
                        row.update(recorded_status=parsed['status'],status='activity_unverified',can_cancel=False)
                    continue
            if row.get("status") in ("starting", "running", "paused") and container:
                row["live"] = self.inspect(container)["live"]
                row["container_state"] = self.inspect(container)["container_state"]
            else:
                row["live"] = False
            with self.lock:
                owned = row.get("key") in self.owned
                stale = row.get("status") in ("starting", "running", "paused")
                fresh = (runs.get(row["key"], self.registry)
                         if stale and not row["live"] and not owned else None)
                if (fresh is not None
                        and fresh.get("status") in ("starting", "running", "paused")):
                    bundle = row.get("bundle", "")
                    # Guest-exited-but-exported rows carry bundle truth
                    # (run.json is sealed at cycle end); only genuinely
                    # bundle-less rows are interruptions. The launcher's
                    # own finish lands seconds later and no-ops either way.
                    status = ("done"
                              if (Path(str(bundle)) / "run.json").exists()
                              else "interrupted")
                    finished = runs.register_finish(
                        row["key"], status, bundle, path=self.registry)
                else:
                    finished = None
                if finished:
                    row.update(finished)
                    row["live"] = False
        for row in rows:
            # A worker that died mid-session leaves its last progress export behind.
            if row.get('audit_status') == 'pending':
                row['audit_status'] = runs.settled_audit_status(row.get('status'), 'pending')
            # Live API-owned state, never persisted: a role waiting for model capacity.
            row['capacity_pause'] = self.execution.capacity_pause(row.get('key'))
            row['native_response_progress'] = self.execution.response_progress(row['key'])
            staged = row.get('run_spec_path')
            row['can_resume'] = bool(row.get('status') == 'capacity_paused' and not row.get('live') and
                staged and row.get('capacity_hold') and not row.get('cancel_requested_at') and
                Path(staged).with_suffix('.native-capacity.json').is_file())
            if not row.get('live') and self._can_resume_research_output(row):
                row.update(can_resume_finalization=True,
                           finalization={'phase': 'research_output', 'round': None, 'audit_round': None})
            elif not row.get('live') and row.get('status') == 'cancelled':
                progress = bundle_store.saved_packaging_progress(staged, row['bundle'])
                if progress:
                    row.update(can_resume_finalization=True, finalization=progress)
            row['correction'] = self.execution.correction_status(row['key']) if not row.get('cancel_requested_at') else None
        return rows

    def resume_capacity(self, key, body):
        from .coverage_runtime import CAPACITY_PAUSED
        if body:
            raise ValueError('Resume uses the saved scientific phase; expected an empty object')
        with self.lock:
            row = runs.get(key, self.registry)
            if row is None:
                raise KeyError(key)
            staged = row.get('run_spec_path')
            if row['status'] != CAPACITY_PAUSED or key in self.owned or not staged or row.get('cancel_requested_at'):
                raise ValueError('This run has no paused scientific phase to resume')
            path = Path(staged)
            checkpoint = _load_json_file(path.with_suffix('.native-capacity.json'), {})
            hold = checkpoint.get('capacity_hold')
            bundle = Path(row['bundle'])
            manifest = _load_json_file(bundle/'run.json', {})
            if not (path.is_file() and hold and hold == manifest.get('capacity_hold') and
                    manifest.get('status') == CAPACITY_PAUSED):
                raise ValueError('The saved native capacity checkpoint is unavailable')
            phase = f"{hold['role']}:{hold['round']}" if hold['round'] is not None else hold['role']
        # Authentication can wait on the runtime. Keep it outside the supervisor lock.
        native_environment = self.auth.worker_environment()
        with self.lock:
            if row != runs.get(key, self.registry) or key in self.owned:
                raise ValueError('This run is already resuming')
            proc, logfh = self._launch_worker(key, bundle, row['name'], row['brief'], row['launch_argv'],
                QUESTION_ENGINE_ROOT, row.get('launch_env', {}), path, native_environment, resume=True)
            row.update(status='starting', ended_at=None, execution_closed=False,
                       worker={'pid': proc.pid, 'identity': processes.identity(proc.pid)})
            row['executions_started'] = [started for started in row.get('executions_started', []) if started != phase]
            row.pop('capacity_hold', None)
            row.pop('native_error', None)
            runs.upsert(row, self.registry)
            self.owned[key] = proc
        threading.Thread(target=self._wait, args=(key, proc, logfh), daemon=True).start()
        return {'key': key, 'status': 'starting'}

    def cancel(self, key: str) -> dict:
        with self.lock:
            row = runs.get(key, self.registry)
            if row is None: raise KeyError(key)
            recorded = _load_json_file(Path(row['bundle'])/'run.json', {}).get('status')
            if row.get('execution_closed') or recorded not in runs._ACTIVE_STATUS:
                return {'key':key,'status':row.get('status') if row.get('cancel_requested_at') else recorded}
            receipt = row.get('worker')
            if not processes.live(receipt):
                return {'key': key, 'status': row.get('status')}
            row.update(status='cancelling', cancel_requested_at=runs.utcnow())
            runs.upsert(row, self.registry)
            Path(row.get('run_spec_path') or row['action_spec_path']).with_suffix('.cancel').touch()
            tools = processes.tool_receipts(self.root, key)
        def stop():
            session = self.execution.cancel(key)
            for tool in tools: processes.stop_tree(tool)
            if session:
                session.finished.wait(timeout=10)
            processes.stop_tree(receipt)
        threading.Thread(target=stop, daemon=True).start()
        return {'key': key, 'status': 'cancelling'}

    def interrupt_correction(self, key, body):
        if not isinstance(body, dict) or set(body) != {'round'} or type(body['round']) is not int or body['round'] < 1:
            raise ValueError('Expected a positive correction round')
        row = runs.get(key, self.registry)
        if row is None:
            raise KeyError(key)
        if row.get('cancel_requested_at') or row.get('execution_closed'):
            raise ValueError('This correction round is no longer interruptible')
        return self.execution.interrupt_correction(key, body['round'])

    def _can_execute(self, key):
        if self.rechecks.running(key) or any(drafts.running(key) for drafts in (self.drafts, self.proposals,
                                                                                 self.assessment_drafts, self.scoring)):
            return True
        with self.lock:
            row = runs.get(key, self.registry)
            return bool(row and row.get('status') in runs._ACTIVE_STATUS and
                        not row.get('cancel_requested_at') and not row.get('execution_closed'))

    def finish_execution(self, key, body):
        if not isinstance(body, dict) or set(body) != {'cancelled'} or type(body['cancelled']) is not bool:
            raise ValueError('Expected a boolean cancelled value')
        with self.lock:
            row = runs.get(key, self.registry)
            if row is None: raise KeyError(key)
            if not row.get('execution_closed') and row.get('status') not in runs._ACTIVE_STATUS:
                raise ValueError('Run is already stopped')
            row['execution_closed'] = True
            if body['cancelled']:
                row.setdefault('cancel_requested_at', runs.utcnow())
                row['status'] = 'cancelling'
            runs.upsert(row, self.registry)
            tools = processes.tool_receipts(self.root, key)
        # Closing admission precedes interruption, including a role still waiting
        # for native initialization. The worker seals only after all writers stop.
        session = self.execution.cancel(key, remember=False)
        for tool in tools: processes.stop_tree(tool)
        if session:
            with self.lock:
                row = runs.get(key, self.registry)
                row.setdefault('cancel_requested_at', runs.utcnow())
                row['status'] = 'cancelling'
                runs.upsert(row, self.registry)
            session.finished.wait()
        row = runs.get(key, self.registry)
        return {'key': key, 'cancelled': bool(row.get('cancel_requested_at'))}

    def execute_scientific(self, key, body):
        from . import coverage_runtime as engine, coverage_protocol as protocol
        from .codex_execution import DEFAULT_CORRECTION_SECONDS
        if (not isinstance(body, dict) or not {'role'} <= body.keys() or set(body) - {'role', 'round'} or
                body['role'] not in ('research', 'audit', 'correction')):
            raise ValueError('Expected one scientific role and optional round')
        role, round_index = body['role'], body.get('round')
        if round_index is not None and (type(round_index) is not int or round_index < 0):
            raise ValueError('Scientific round must be a nonnegative integer')
        resume = None
        with self.lock:
            row = runs.get(key, self.registry)
            if row is None: raise KeyError(key)
            workspace = Path(row['bundle']).resolve()
            manifest = _load_json_file(workspace / 'run.json', {})
            expected = {'research': 'researching', 'audit': 'auditing', 'correction': 'correcting'}[role]
            if (row.get('status') not in runs._ACTIVE_STATUS or row.get('cancel_requested_at') or
                    manifest.get('status') != expected):
                raise ValueError('This run is not active in the requested scientific phase')
            if role == 'research' and round_index is not None:
                raise ValueError('Initial research has no correction round')
            staged = _load_json_file(Path(row['run_spec_path']), {}) if row.get('run_spec_path') else {}
            audit_settings = staged.get('resolved', {}).get('audit', {})
            continuation = staged.get('correction_checkpoint')
            first_audit = continuation['audit_round'] if continuation else 0
            max_rounds = first_audit + audit_settings.get('max_correction_rounds', manifest.get('max_correction_rounds', 3))
            premise_audit = role == 'audit' and round_index is not None and manifest.get('premise_audit_round') == round_index
            if not premise_audit and (role == 'correction' or round_index is not None):
                field = 'correction_round' if role == 'correction' else 'audit_round'
                if (round_index is None or manifest.get(field) != round_index or
                        round_index > max_rounds or continuation and round_index <= first_audit):
                    raise ValueError('This scientific round has not been authorized by the run')
            directory = workspace if round_index is None else workspace / 'rounds' / f'{round_index:03d}'
            phase = role if round_index is None else f'{role}:{round_index}'
            checkpoint_path = Path(row['run_spec_path']).with_suffix('.native-capacity.json') if row.get('run_spec_path') else None
            checkpoint = _load_json_file(checkpoint_path, {}) if checkpoint_path else {}
            hold = checkpoint.get('capacity_hold') or {}
            restart_premise_audit = hold.get('reason') == 'premise_audit_interrupted'
            capacity_resume = checkpoint if not restart_premise_audit and (
                hold.get('role'), hold.get('round')) == (role, round_index) else None
            if (row.get('execution_closed') or phase in row.get('executions_started', []) or
                    (not capacity_resume and (directory / (role + '-receipt.json')).is_file())):
                raise ValueError('This scientific phase has already started; create a new run to repeat it')
            if role == 'correction':
                correction_input = _load_json_file(directory / 'correction-input.json', {})
                flagged = correction_input.get('claim_ids') if isinstance(correction_input, dict) else None
                if round_index < 1 or not isinstance(flagged, list) or not flagged:
                    raise ValueError('Correction requires its saved review input with flagged claims')
            fresh_correction = role == 'correction' and continuation and round_index == first_audit + 1
            if capacity_resume:
                resume = capacity_resume
            elif role == 'correction' and not fresh_correction:
                source = (workspace/'research-receipt.json' if round_index == 1 else
                    workspace/'rounds'/f'{round_index-1:03d}'/'correction-receipt.json')
                saved = _load_json_file(source, {})
                resume = saved if isinstance(saved, dict) else {}
            row['executions_started'] = [*row.get('executions_started', []), phase]
            runs.upsert(row, self.registry)
        # Parameters come from the API-owned run, never caller-supplied model,
        # prompt, path, credentials or executable values.
        command = shlex.join([sys.executable, '-m', 'canary.tools_cli', '--run', key, '--port', str(self.port)])
        question = manifest['question']
        local = bool(manifest.get('local_text'))
        additional = manifest.get('additional_sources', [])
        if role == 'correction':
            from .corrections import schema
            model, effort = protocol.RESEARCH_MODEL, protocol.RESEARCH_EFFORT
            correction_question = correction_input.get('question', question) if capacity_resume else question
            prompt = protocol.correction_prompt(correction_question, command, round_index,
                                               from_checkpoint=bool(fresh_correction))
            shape = schema(len(flagged), investigation=protocol.run_investigation_schema(workspace))
        elif role == 'research':
            model, effort = protocol.RESEARCH_MODEL, protocol.RESEARCH_EFFORT
            prompt = protocol.research_prompt(
                question, command, manifest.get('minimum_papers', 50), local_text=local,
                additional_sources=additional, research_state=bool(manifest.get("research_state")),
                continue_research=manifest.get("research_state", {}).get("continue_research", False),
                study_brief=bool(manifest.get("study_brief_supplied")),
                citation_graph=bool(manifest.get("citation_graph_requested")),
                screen_all=manifest.get("selection_method") == "screen-all")
            shape = protocol.run_investigation_schema(workspace)
        elif premise_audit:
            model, effort = protocol.AUDIT_MODEL, protocol.AUDIT_EFFORT
            prompt = protocol.premise_audit_prompt(question, command, round_index)
            shape = protocol.premise_audit_schema()
        else:
            model, effort = protocol.AUDIT_MODEL, protocol.AUDIT_EFFORT
            prompt = protocol.audit_session_prompt(question, command, manifest, round_index=round_index)
            shape = protocol.audit_schema()
        # An invalid correction response goes back to the same session once, with every problem named.
        from .correction_runtime import reviewer
        review = reviewer(workspace, round_index) if role == 'correction' else None
        note_earlier_investigation_schema(workspace, role, round_index)
        if capacity_resume:
            if (model, effort) != (resume['model'], resume['reasoning_effort']):
                raise ValueError('Capacity resume cannot change the saved model or effort')
        try:
            _, receipt = engine.scientific_session(workspace, role, model, effort, prompt, shape,
                audit_timeout=None, review=review, capacity_resume=capacity_resume,
                # The worker binds each premise decision after the envelope and receipt are verified.
                saved_result_shape=protocol.obj({'checks': protocol.arr({})}) if premise_audit else None,
                correction_seconds=audit_settings.get('correction_seconds', DEFAULT_CORRECTION_SECONDS),
                execution=self.execution, run_key=key, round_index=round_index,
                continuation_receipt=resume if not capacity_resume else None,
                resume_thread_id=capacity_resume.get('thread_id') if capacity_resume else None,
                expected_backend=capacity_resume.get('backend') if capacity_resume else None,
                resume_archived=capacity_resume.get('cleanup', {}).get('archived', True) if capacity_resume else True,
                execution_environment={
                    'RUN_KEY': key, 'OUT': str(workspace), 'CANARY_DATA_DIR': str(self.root.resolve()),
                    'CANARY_RUNS_PORT': str(self.port), 'CANARY_API_URL': f'http://127.0.0.1:{self.port}',
                    'CANARY_RUNS_REGISTRY': str(self.registry.resolve())})
        except engine.CapacityExhausted as error:
            if checkpoint_path:
                engine.write(checkpoint_path, error.receipt)
            return error.receipt
        if capacity_resume or restart_premise_audit and premise_audit:
            checkpoint_path.unlink(missing_ok=True)
        return receipt

    def execute_tool(self, key, action, body):
        from .research_tools import execute, inline_source_read
        from .coverage_export import run_phase
        with self.lock:
            row = runs.get(key, self.registry)
            if row is None: raise KeyError(key)
            # A session's progress export rewrites an auditing or correcting status as in_progress.
            recorded = run_phase(_load_json_file(Path(row['bundle'])/'run.json', {}))
            if row.get('execution_closed'): row = dict(row, status='done')
            elif recorded not in runs._ACTIVE_STATUS: row = dict(row, status=recorded)
            if action == 'catalog' or action == 'source' and row.get('status') not in runs._ACTIVE_STATUS:
                return execute(row, action, body, self.root)
            if row.get('status') not in runs._ACTIVE_STATUS or row.get('cancel_requested_at'):
                raise ValueError('Run is stopped; committed sources remain readable')
            if action in ('discover','acquire','finalize','citation-leads') and not (Path(row['bundle'])/'run.json').is_file():
                raise ValueError('The run has not initialized its research workspace yet')
            if recorded in ('auditing', 'correcting') and action not in ('catalog', 'source'):
                raise ValueError(f"{action} is closed during {'the audit' if recorded == 'auditing' else 'correction'}: "
                    'verification reads only the sources research acquired, with catalog and source. '
                    'Record a source you still need as a gap or limitation.')
            if inline_source_read(action, body):
                # Keep the read and its reading receipt inside admission's lock.
                # Finish/cancel cannot release working files beneath this reader.
                try:
                    return execute(row, action, body, self.root)
                except Exception as error:
                    # Match the worker's structured tool-error boundary, including
                    # a valid source ID whose passages have not been acquired.
                    raise ValueError(str(error)) from error
            directory = self.root/'run-tools'/key/uuid.uuid4().hex
            directory.mkdir(parents=True)
            from .coverage_runtime import write
            packet, output = directory/'request.json', directory/'response.json'
            write(packet, {'row':row,'action':action,'body':body,'root':str(self.root.resolve())})
            with (directory/'console.log').open('wb') as log:
                proc = subprocess.Popen([sys.executable,'-m','canary.research_tools',str(packet),str(output)],
                    stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True,
                    env=dict(os.environ, CANARY_DATA_DIR=str(self.root.resolve())))
            write(directory/'ownership.json', {'pid':proc.pid,'identity':processes.identity(proc.pid)})
        proc.wait()
        if not output.is_file(): raise ValueError('Research tool stopped; committed work is preserved')
        result = json.loads(output.read_text(encoding='utf-8'))
        if 'error' in result: raise ValueError(result['error'])
        return result['result']

    def pause(self, key: str) -> dict:
        row = runs.get(key, self.registry)
        if row is None:
            raise KeyError(key)
        container = row.get("container") or ""
        if not container:
            raise RuntimeError("run has no container yet (launcher not started)")
        state = self.inspect(container)
        if not state["live"]:
            raise RuntimeError("container is not live")
        if state["container_state"] == "paused":
            return {"key": key, "status": "paused"}
        r = _docker("pause", container)
        if r.returncode != 0:
            raise RuntimeError(f"docker pause failed: {r.stderr.strip()[:200]}")
        self._inspect_cache.pop(container, None)
        row["status"] = "paused"
        runs.upsert(row, self.registry)
        return {"key": key, "status": "paused"}

    def unpause(self, key: str) -> dict:
        row = runs.get(key, self.registry)
        if row is None:
            raise KeyError(key)
        container = row.get("container") or ""
        if not container:
            raise RuntimeError("run has no container yet (launcher not started)")
        state = self.inspect(container)
        if state["container_state"] != "paused":
            if state["live"]:
                row["status"] = "running"
                runs.upsert(row, self.registry)
                return {"key": key, "status": "running"}
            raise RuntimeError("container is not live")
        r = _docker("unpause", container)
        if r.returncode != 0:
            raise RuntimeError(f"docker unpause failed: {r.stderr.strip()[:200]}")
        self._inspect_cache.pop(container, None)
        row["status"] = "running"
        runs.upsert(row, self.registry)
        return {"key": key, "status": "running"}

    def _can_resume_research_output(self, row):
        from .coverage_runtime import can_resume_research_output
        staged = row.get('run_spec_path')
        return (row.get('status') == 'failed' and staged and not row.get('cancel_requested_at') and
                not row.get('can_resume_finalization') and Path(staged).is_file() and
                can_resume_research_output(Path(row['bundle']), row.get('failure')))

    def _resume_research_output(self, key, row):
        native_environment = self.auth.worker_environment()
        with self.lock:
            if row != runs.get(key, self.registry) or key in self.owned or processes.live(row.get('worker')):
                raise ValueError('This run is already resuming')
            staged = Path(row['run_spec_path'])
            bundle = Path(row['bundle'])
            argv = [sys.executable, '-m', 'canary.research_bundle', str(staged), str(bundle)]
            extra = dict(row.get('launch_env', {}), CANARY_RESUME_RESEARCH_OUTPUT='1')
            proc, logfh = self._launch_worker(key, bundle, row['name'], row['brief'], argv, QUESTION_ENGINE_ROOT,
                                            extra, staged, native_environment)
            row.update(status='starting', ended_at=None, failure=None, duration_seconds=None, execution_closed=False,
                       worker={'pid': proc.pid, 'identity': processes.identity(proc.pid)})
            runs.upsert(row, self.registry)
            self.owned[key] = proc
        threading.Thread(target=self._wait, args=(key, proc, logfh), daemon=True).start()
        return {'key': key, 'status': 'starting'}

    def resume_finalization(self, key: str) -> dict:
        from . import finalization
        row = runs.get(key, self.registry)
        if row and self._can_resume_research_output(row):
            return self._resume_research_output(key, row)
        with self.lock:
            row = runs.get(key, self.registry)
            if row is None:
                raise KeyError(key)
            if key in self.owned or processes.live(row.get('worker')):
                raise ValueError('Run has no stopped finalization available to resume')
            staged = row.get('run_spec_path')
            progress = row.get('finalization') if row.get('can_resume_finalization') else None
            if row.get('status') == 'cancelled':
                progress = bundle_store.saved_packaging_progress(staged, row['bundle'])
                if progress:
                    progress['saved_packaging'] = True
            if not progress:
                raise ValueError('Run has no stopped finalization available to resume')
            finalization.remember_resume(staged, progress)
            if not row.get('execution_closed'):
                row['execution_closed'] = True
                runs.upsert(row, self.registry)
                for tool in processes.tool_receipts(self.root, key):
                    processes.stop_tree(tool)
            log = self.root / 'container-out' / f'{key}.launcher.log'
            with log.open('a', encoding='utf-8') as stream:
                proc = subprocess.Popen([sys.executable, '-m', 'canary.research_bundle', staged,
                    row['bundle'], '--resume-finalization'], cwd=QUESTION_ENGINE_ROOT,
                    env=dict(os.environ, CANARY_RUN_SPEC=staged, CANARY_COMPACT_OUTPUT='1',
                             CANARY_DATA_DIR=str(self.root.resolve())),
                    stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            row.update(status='finalizing', ended_at=None, failure=None, duration_seconds=None,
                       worker={'pid': proc.pid, 'identity': processes.identity(proc.pid)},
                       execution_closed=True, resuming_finalization=True, can_resume_finalization=False)
            runs.upsert(row, self.registry)
            self.owned[key] = proc
            threading.Thread(target=self._wait, args=(key, proc, stream), daemon=True).start()
            return {'key': key, 'status': 'finalizing'}

    def rerun(self, key: str, name: str = "", brief: str = "") -> dict:
        row = runs.get(key, self.registry)
        if row is None:
            raise KeyError(key)
        if row.get('action_spec_path'):
            return self.start_action(json.loads(Path(row['action_spec_path']).read_text(encoding='utf-8')))
        suffix = ' (rerun)'
        repeated_name = name or (str(row.get('name') or key)[:120 - len(suffix)] + suffix)
        saved = bundle_store.read(row.get('bundle', ''))
        if saved.get('specification') or row.get("run_spec_path"):
            packet = saved.get('specification') or json.loads(Path(row['run_spec_path']).read_text())
            started = self.start_compiled(packet, repeated_name, brief or row.get('brief', ''))
            return dict(started, **{'from': key})
        argv = row.get("launch_argv") or []
        if not (isinstance(argv, list) and argv
                and all(isinstance(a, str) for a in argv)):
            launch = row.get("launch", "")
            if not launch:
                raise RuntimeError("run has no recorded launch spec")
            try:
                argv = shlex.split(launch)
            except ValueError as e:
                raise RuntimeError(
                    f"recorded launch is not parseable: {e}") from e
        new_name = repeated_name
        new_brief = brief or (row.get("brief", "") + f"\nRerun of {key}.")
        started = self.start(new_name, new_brief, argv,
                             env=row.get("launch_env") or {})
        started["from"] = key
        return started


RESEARCH_PAPERS_CAP = 200
RESEARCH_ABSTRACT_CHARS = 1500
RESEARCH_MD_CHARS = 12000
RESEARCH_REVIEW_CHARS = 6000
RESEARCH_DOC_CHARS = 6000
RESEARCH_DETAIL_CHARS = 300
SUMMARY_READ_CHARS = 4 * 1024 * 1024
SUMMARY_FILE_CHARS = 1024 * 1024
SUMMARY_DIRECTORY_ENTRIES_CAP = 300


def _read_capped(path: Path, limit: int) -> tuple[str | None, bool]:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            text = stream.read(limit + 1)
    except (OSError, ValueError):
        return None, False
    if len(text) > limit:
        return text[:limit], True
    return text, False


def _load_json_file(path: Path, default):
    try:
        return artifact_json.read(path)
    except (OSError, ValueError):
        return default


def _launch_question(row: dict) -> str:
    argv = row.get("launch_argv")
    if not (isinstance(argv, list) and all(isinstance(a, str) for a in argv)
            and argv):
        launch = row.get("launch")
        try:
            argv = shlex.split(launch) if isinstance(launch, str) else []
        except ValueError:
            return ""
    for i, arg in enumerate(argv[:-2]):
        if (arg.replace("\\", "/").endswith("scripts/container_run.sh")
                and argv[i + 1] in ("ask", "cycle", "review", "analyze")):
            question = argv[i + 2].strip()
            return question if not question.startswith("--") else ""
    return ""


def research_summary(row: dict) -> dict:
    """Small host-bundle summary; never snapshot workers or mutate registry.

    Reads share a four-million-character budget. A truncated summary exposes
    lower-bound counts explicitly, while missing/partial files stay usable.
    """
    if row.get('retention', {}).get('mode') == 'bundle_only' and row.get('research_summary'):
        return row['research_summary']
    summary = {"question": "", "synthesis_excerpt": "", "has_synthesis": False,
               "papers_count": 0, "claims_count": 0, "supported_claims_count": 0,
               "iterations_count": 0, "unanswered_count": 0, "gaps_count": 0, "residue_count": 0, "truncated": False}
    bundle = row.get("bundle")
    native_path = Path(bundle) if isinstance(bundle, str) and bundle.strip() else None
    if native_path is not None:
        native_run = _load_json_file(native_path / "run.json", {})
        if isinstance(native_run, dict) and native_run.get("kind") == "question":
            answer = runs.answer_metadata(native_path)
            access = _load_json_file(native_path / "access.json", {})
            access = access if isinstance(access, dict) else {}
            summary.update(question=native_run.get("question", answer.question),
                           synthesis_excerpt=answer.synthesis_excerpt, has_synthesis=answer.has_synthesis,
                           papers_count=native_run.get("discovered", len(access.get("accepted", []))),
                           claims_count=answer.claims_count, supported_claims_count=answer.supported_claims_count,
                           unanswered_count=answer.unanswered_count,
                           gaps_count=answer.gaps_count, residue_count=answer.residue_count)
            if native_run.get('additional_sources'):
                summary['papers_count_scope'] = 'source_candidates'
            return summary
    remaining = SUMMARY_READ_CHARS
    bundle = row.get("bundle")
    b = Path(bundle) if isinstance(bundle, str) and bundle.strip() else None

    def read(name: str, limit: int = SUMMARY_FILE_CHARS) -> str:
        nonlocal remaining
        if b is None:
            return ""
        value, truncated = _read_capped(b / name, min(limit, remaining))
        remaining -= len(value or "")
        summary["truncated"] |= truncated
        return value or ""

    def load(name: str) -> dict:
        try:
            value = json.loads(read(name))
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    run = load("run.json")
    manifest = load("manifest.json")
    spec = manifest.get("spec")
    spec = spec if isinstance(spec, dict) else {}
    for question in (run.get("seed"), spec.get("question"), row.get("seed"),
                     _launch_question(row)):
        if isinstance(question, str) and question.strip() not in ("", "?"):
            summary["question"] = question.strip()
            break
    summary["synthesis_excerpt"] = runs.synthesis_excerpt(read("synthesis.md", 16000))
    summary["has_synthesis"] = bool(summary["synthesis_excerpt"])
    unanswered = run.get("unanswered")
    summary["unanswered_count"] = len(unanswered) if isinstance(unanswered, list) else 0

    iterations = {}
    embedded = run.get("iterations")
    for i, iteration in enumerate(embedded if isinstance(embedded, list) else []):
        if isinstance(iteration, dict):
            iterations[str(iteration.get("n", i + 1))] = iteration
    if b is not None:
        try:
            with os.scandir(b / "iterations") as entries:
                for index, entry in enumerate(entries):
                    if index >= SUMMARY_DIRECTORY_ENTRIES_CAP:
                        summary["truncated"] = True
                        break
                    if re.fullmatch(r"iter\d+\.json", entry.name):
                        iteration = load("iterations/" + entry.name)
                        if iteration:
                            iterations[str(iteration.get("n", entry.name[4:-5]))] = iteration
        except OSError:
            pass
    summary["iterations_count"] = len(iterations)
    for iteration in iterations.values():
        claims = iteration.get("claims")
        for claim in claims if isinstance(claims, list) else []:
            if isinstance(claim, dict):
                summary["claims_count"] += 1
                summary["supported_claims_count"] += claim.get("support") == "supported"

    papers = set()
    for line in read("retrieval.jsonl", remaining).split("\n"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        candidates = entry.get("papers") if isinstance(entry, dict) else None
        for paper in candidates if isinstance(candidates, list) else []:
            if isinstance(paper, dict):
                identity = paper.get("ref") or paper.get("doi") or paper.get("title")
                if isinstance(identity, str) and identity.strip():
                    papers.add(identity.strip())
    summary["papers_count"] = len(papers)
    return summary


def _journal_detail(ev: dict) -> str:
    return str(ev.get("detail", ev.get("Detail", "")))


def live_snapshot(container: str, dest: Path, timeout: int = 20) -> bool:
    """Copy a live worker's /work/out into dest. Host-side read, best-effort.

    Same trust level as pause/unpause: the daemon already controls the
    container's lifecycle. Any failure (exited mid-copy, docker hiccup)
    returns False and the caller falls back to the host bundle.
    """
    try:
        r = _docker("cp", f"{container}:/work/out/.", str(dest),
                    timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and (dest / "run.json").exists()


def research_for_row(row: dict, supervisor: "Supervisor") -> tuple[dict, bool]:
    """Research record for a registry row, live-snapping running workers."""
    bundle = row.get("bundle", "")
    from . import compact_bundle
    if bundle and (compact_bundle.exists(bundle) or (Path(bundle) / "run.json").exists()):
        research = research_bundle(bundle)
        run = research.get("run")
        if isinstance(run, dict) and row.get("status") == runs.FINALIZATION_TIMED_OUT:
            run.update(status=row["status"], failure=row.get("failure"), ended_at=row.get("ended_at"))
        # The registry knows a run stopped even when its worker died before a final export.
        audit = research.get("answer", {}).get("audit") if isinstance(research.get("answer"), dict) else None
        if isinstance(audit, dict) and audit.get("status") == "pending":
            audit["status"] = runs.settled_audit_status(row.get("status"), "pending")
        if isinstance(run, dict) and run.get("audit_status") == "pending":
            run["audit_status"] = runs.settled_audit_status(row.get("status"), "pending")
        return research, processes.live(row.get('worker'))
    container = row.get("container") or ""
    if (row.get("status") in ("running", "paused") and container
            and supervisor.inspect(container)["live"]):
        tmpdir = Path(tempfile.mkdtemp(prefix="canary-research-"))
        try:
            if live_snapshot(container, tmpdir):
                return research_bundle(tmpdir), True
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return research_bundle(bundle), False


def research_bundle(bundle: str | Path) -> dict:
    """Full research record for one run: papers, claims, synthesis, decisions.

    Every read is guarded: a running or partial bundle yields present=False /
    empty lists, never a 500. Large blobs are capped with truncated flags.
    """
    from . import compact_bundle
    if compact_bundle.exists(bundle):
        return compact_bundle.projection(bundle)
    b = Path(bundle)
    run = _load_json_file(b / "run.json", {})
    if not isinstance(run, dict):
        run = {}

    if run.get("kind") == "question":
        return question_research_bundle(b, run)

    synthesis_md, synthesis_truncated = _read_capped(
        b / "synthesis.md", RESEARCH_MD_CHARS)

    papers: list[dict] = []
    papers_total = 0
    seen_refs: set[str] = set()
    try:
        retrieval_lines = list(jsonl.lines(b / "retrieval.jsonl", errors="replace"))
    except OSError:
        retrieval_lines = []
    for line in retrieval_lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        candidates = entry.get("papers", []) if isinstance(entry, dict) else []
        if not isinstance(candidates, list):
            continue
        for p in candidates:
            if not isinstance(p, dict):
                continue
            papers_total += 1
            ref = str(p.get("ref") or p.get("title") or "")
            if not ref or ref in seen_refs:
                continue
            seen_refs.add(ref)
            if len(papers) >= RESEARCH_PAPERS_CAP:
                continue
            abstract = str(p.get("abstract", ""))
            papers.append({
                "ref": ref,
                "title": str(p.get("title", "")),
                "year": p.get("year", ""),
                "source": str(p.get("source", "")),
                "doi": str(p.get("doi", "")),
                "oa_url": str(p.get("oa_url", "")),
                "citations": p.get("citations", 0),
                "abstract": abstract[:RESEARCH_ABSTRACT_CHARS],
                "abstract_truncated": len(abstract) > RESEARCH_ABSTRACT_CHARS,
            })

    # Finished bundles can retain iterations only in run.json. Incremental
    # sidecars take precedence when both representations describe the same n.
    iteration_records: dict[str, tuple[dict, Path]] = {}
    embedded = run.get("iterations")
    for index, d in enumerate(embedded if isinstance(embedded, list) else []):
        if not isinstance(d, dict):
            continue
        number = str(d.get("n", index + 1))
        # Embedded content must never become an arbitrary review-file path.
        stem_number = number if re.fullmatch(r"[0-9]+", number) else str(index + 1)
        iteration_records[number] = (d, b / "iterations" / f"iter{stem_number}.json")
    for path in sorted(b.glob("iterations/iter*.json")):
        d = _load_json_file(path, {})
        if isinstance(d, dict) and d:
            iteration_records[str(d.get("n", path.stem[4:]))] = (d, path)

    def iteration_order(item):
        try:
            return (0, int(item[0]))
        except ValueError:
            return (1, item[0])

    iterations = []
    for _, (d, path) in sorted(iteration_records.items(), key=iteration_order):
        claims = []
        for c in d.get("claims", []) if isinstance(d.get("claims"), list) else []:
            if not isinstance(c, dict):
                continue
            ev_list = []
            for e in (c.get("evidence", [])
                      if isinstance(c.get("evidence"), list) else []):
                if not isinstance(e, dict):
                    continue
                ev_list.append({
                    "paper": e.get("paper", ""),
                    "span": str(e.get("span", ""))[:400],
                    "anchored": bool(e.get("anchored", False)),
                })
            claims.append({
                "id": str(c.get("id", "")),
                "text": str(c.get("text", ""))[:1000],
                "support": str(c.get("support", "")),
                "scope": str(c.get("scope", "")),
                "uncertainty": str(c.get("uncertainty", ""))[:300],
                "evidence": ev_list,
            })
        validation = d.get("validation", {})
        if not isinstance(validation, dict):
            validation = {}
        review_md, review_truncated = _read_capped(
            path.with_name(path.stem + "-review.md"), RESEARCH_REVIEW_CHARS)
        titles = d.get("papers", [])
        iterations.append({
            "n": d.get("n", ""),
            "kind": str(d.get("kind", "")),
            "question": str(d.get("question", "")),
            "papers_count": len(titles) if isinstance(titles, list) else 0,
            "papers": [str(t) for t in titles][:100] if isinstance(titles, list) else [],
            "claims": claims,
            "validation": {
                "claims_parsed": validation.get("claims_parsed", 0),
                "batches": validation.get("batches", 0),
                "dangling_citations": validation.get("dangling_citations", []),
                "unresolved": [str(u)[:200] for u in
                               validation.get("unresolved", [])][:10]
                if isinstance(validation.get("unresolved"), list) else [],
            },
            "review_md": review_md,
            "review_truncated": review_truncated,
        })

    assessments = []
    for path in sorted(b.glob("assessments/*.json")):
        d = _load_json_file(path, {})
        if not isinstance(d, dict):
            continue
        doc = str(d.get("doc_markdown", ""))
        if not doc:
            sibling = path.with_suffix(".md")
            doc, _ = _read_capped(sibling, RESEARCH_DOC_CHARS)
            doc = doc or ""
        assessments.append({
            "id": str(d.get("id", path.stem)),
            "ts": str(d.get("ts", "")),
            "outcome": str(d.get("outcome", "")),
            "calls_spent": d.get("calls_spent", 0),
            "doc_markdown": doc[:RESEARCH_DOC_CHARS],
            "doc_truncated": len(doc) > RESEARCH_DOC_CHARS,
        })

    decisions = [{"t": ev.get("ts", ""), "seq": ev.get("seq", 0),
                  "phase": str(ev.get("phase", "")),
                  "event": str(ev.get("event", "")),
                  "detail": _journal_detail(ev)[:RESEARCH_DETAIL_CHARS]}
                 for ev in runs.journal_events(b)]

    usage = run.get("usage", {})
    return {
        "seed": run.get("seed", "?"),
        "stopped": run.get("stopped", "?"),
        "model": run.get("model", "?"),
        "usage": usage if isinstance(usage, dict) else {},
        "unanswered": [str(u) for u in run.get("unanswered", [])]
        if isinstance(run.get("unanswered"), list) else [],
        "synthesis_md": synthesis_md,
        "synthesis_truncated": synthesis_truncated,
        "papers": papers,
        "papers_total": papers_total,
        "papers_truncated": len(seen_refs) > len(papers),
        "iterations": iterations,
        "assessments": assessments,
        "decisions": decisions,
    }


def question_research_bundle(bundle: Path, run: dict) -> dict:
    """Native question artifacts without legacy UI caps."""
    from .coverage_protocol import published_question_plan
    def load(name, default):
        value = _load_json_file(bundle / name, default)
        return value if isinstance(value, type(default)) else default
    graph, access = load("answer.json", {}), load("access.json", {})
    if isinstance(graph.get("syntheses"), list):
        from .analysis_import import attach
        attach(bundle, graph)
    coverage = load("coverage.json", {})
    if run.get('additional_sources'):
        coverage['additional_sources'] = load('additional-sources.json', [])
    if run.get("local_text"):
        coverage["local_corpus_progress"] = load("local-corpus-progress.json", {})
    review = {key: value for key, value in load("peer-review.json", {}).items() if key != "revised_answer"}
    papers = load("abstracts.json", [])
    if not papers:
        papers = [ref.get("paper", {}) for ref in graph.get("references", []) if isinstance(ref, dict)]
    try:
        markdown = (bundle / "answer.md").read_text(encoding="utf-8")
    except OSError:
        markdown = None
    receipt = load('research-receipt.json', {})
    startup_error = None
    if receipt.get('exit_code') and not receipt.get('thread_id'):
        startup_error, _ = _read_capped(bundle/'research-stderr.log', 3000)
    return {"kind": "question", "answer": graph, "run": run, "peer_review": review,
            'startup_error': startup_error,
            "query_net": published_question_plan(load("query-net.json", {})), "access": access,
            "source_recovery": load("source-recovery.json", {}),
            "coverage": coverage, "paper_selection": load("paper-selection.json", {}),
            "profile": load("profile.json", {}), "source_efficiency": load("source-efficiency.json", {}),
            "seed": run.get("question", graph.get("question", "?")),
            "stopped": run.get("status", "?"), "model": run.get("model", graph.get("model", "?")),
            "usage": runs.question_usage(run), "unanswered": graph.get("unanswered", []),
            "synthesis_md": markdown, "synthesis_truncated": False,
            "papers": papers, "papers_total": run.get("discovered", len(papers)), "papers_truncated": False,
            "iterations": [], "assessments": [], "decisions": merged_timeline(bundle)}


def _saved_source_path(bundle: Path, value) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    for prefix in ("/export/", "/work/out/"):
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts or relative.parts[0] != "papers":
        return None
    candidate = bundle / relative
    try:
        if candidate.is_file() and candidate.resolve().is_relative_to(bundle.resolve()):
            return candidate
    except OSError:
        pass
    return None


def source_artifacts(bundle: str | Path, source_id: str) -> tuple[dict, Path | None, Path | None, dict]:
    if not str(bundle).strip():
        raise KeyError(source_id)
    b = Path(bundle)
    from . import compact_bundle
    retained = compact_bundle.exists(b)
    graph = (compact_bundle.projection(b)['answer'] if retained
             else _load_json_file(b / "answer.json", {}))
    graph = graph if isinstance(graph, dict) else {}
    reference = next((r for r in graph.get("references", []) if isinstance(r, dict) and r.get("id") == source_id), None)
    if reference is None:
        raise KeyError(source_id)
    if retained:
        return reference, None, None, graph
    paper = reference.get("paper", {})
    paper = paper if isinstance(paper, dict) else {}
    extra = paper.get("extra", {})
    extra = extra if isinstance(extra, dict) else {}
    access = _load_json_file(b / "access.json", {})
    access = access if isinstance(access, dict) else {}
    document = next((d for d in access.get("accepted", []) if isinstance(d, dict)
                     and isinstance(d.get("paper"), dict) and d["paper"].get("ref") == paper.get("ref")), {})
    original = _saved_source_path(b, extra.get("local_file")) or _saved_source_path(b, document.get("file_path"))
    text = _saved_source_path(b, document.get("text_path"))
    if text is None and original is not None:
        text = _saved_source_path(b, str(original.relative_to(b).with_suffix(".txt")))
    return reference, original, text, graph


def _source_headings(text: str, original: Path | None):
    if original is not None and original.suffix.lower() == ".xml":
        try:
            root = ElementTree.parse(original).getroot()
            titles = set()
            for element in root.iter():
                if element.tag.rsplit("}", 1)[-1].lower() in ("sec", "div"):
                    for child in element:
                        if child.tag.rsplit("}", 1)[-1].lower() in ("title", "head"):
                            title = " ".join("".join(child.itertext()).split())
                            if title:
                                titles.add(title)
            headings = [match for title in titles for match in re.finditer(
                r"(?m)^[ \t]*" + re.escape(title) + r"[ \t]*$", text)]
            if headings:
                return sorted(headings, key=lambda match: match.start()), True
        except (OSError, ElementTree.ParseError):
            pass
    return list(re.finditer(r"(?im)^[ \t]*(?:[0-9]+[.)]?[ \t]+)?(?:abstract|introduction|background|methods?|materials(?: and methods)?|results|discussion|conclusions?|references)[ \t]*$", text)), False


def source_context(bundle: str | Path, source_id: str, paragraph_id: str = "", scope: str = "section", key: str = "") -> dict:
    if scope not in ("section", "paper"):
        raise ValueError("scope must be section or paper")
    reference, original, text_path, graph = source_artifacts(bundle, source_id)
    from .source_adapters import LIMITATIONS, LABELS, record_issues
    extra = reference.get('paper', {}).get('extra', {})
    adapter = extra.get('adapter') if isinstance(extra.get('adapter'), str) else None
    source_issues = record_issues(extra)
    source_record = bool(extra.get('source_kind') or source_issues)
    source_warning = ' '.join([*('Invalid source record: ' + issue for issue in source_issues),
        LIMITATIONS.get(adapter, 'Source adapter is missing or unsupported; source-specific scope is unknown.')])
    payload = {"source_id": source_id, "reference": reference, "paragraphs": [], "page": None,
               "local_file_url": f"/api/runs/{quote(key, safe='')}/sources/{quote(source_id, safe='')}/file" if original else None,
               "original_url": reference.get("text_url") or reference.get("paper", {}).get("url"),
               "requested_scope": scope, "scope": "paper", "context_label": "Saved source text" if reference.get("paper", {}).get("extra", {}).get("adapter") == "local_text" else "Full readable paper",
               "text_available": False, "text_complete": None, "offset_verified": False, "warning": ""}
    selected = next((p for p in graph.get("passages", []) if isinstance(p, dict) and p.get("id") == paragraph_id
                     and p.get("source_id") == source_id), None)
    abstract_selected = bool(selected and selected.get("kind") == "abstract")
    kind = "abstract" if abstract_selected and scope == "section" else "fulltext"
    if kind == "abstract":
        text = reference.get("paper", {}).get("abstract", "")
        text = text if isinstance(text, str) else ""
        payload.update(scope="abstract", context_label="Abstract", text_complete=bool(text))
    else:
        if text_path is None:
            from . import compact_bundle
            if reference.get('source_retention') != 'excerpts_only' and compact_bundle.exists(bundle):
                return source_context(bundle, source_id, paragraph_id, scope, key)
            if reference.get('source_retention') == 'excerpts_only':
                kept = sorted((p for p in graph.get('passages', []) if p.get('source_id') == source_id),
                              key=lambda p: (p.get('start', 0), p.get('end', 0)))
                if paragraph_id and selected is None:
                    raise ValueError('paragraph does not belong to this source')
                context = 'Complete source' if source_record else 'Full-paper'
                payload.update(scope='excerpts', context_label='Retained verbatim', text_complete=False,
                    text_available=bool(kept), source_bytes_retained=False,
                    paragraphs=[dict(p, selected=p.get('id') == paragraph_id) for p in kept],
                    warning=f'Only cited excerpts are retained. {context} context is available through the original source link; original bytes are not stored locally.')
                if source_record:
                    payload['warning'] += ' ' + source_warning
                return payload
            payload["warning"] = "Saved readable full-source text is missing; abstracts are not substituted."
            return payload
        try:
            with text_path.open(encoding="utf-8", newline="") as stream:
                text = stream.read()
        except FileNotFoundError:
            # The compact output is committed before releasing working sources.
            # A reader that resolved an old path can cross that transition.
            from . import compact_bundle
            if compact_bundle.exists(bundle):
                return source_context(bundle, source_id, paragraph_id, scope, key)
            payload.update(local_file_url=None, warning="Saved readable full-source text is missing; abstracts are not substituted.")
            return payload
        expected_chars = reference.get("text_chars") if reference.get("kind") != "abstract" else None
        if type(expected_chars) is int:
            payload["text_complete"] = len(text) == expected_chars
            if not payload["text_complete"]:
                payload["warning"] = "Saved source text length differs from the recorded full paper; context may be incomplete."
        if abstract_selected:
            selected = None
            payload["warning"] += (" " if payload["warning"] else "") + "Selected evidence is from the abstract; full-paper body context has no abstract highlighting."
    payload["text_available"] = bool(text.strip())
    if paragraph_id and selected is None and not abstract_selected:
        raise ValueError("paragraph does not belong to this source")
    selection = None
    if selected:
        a, z = selected.get("start"), selected.get("end")
        if type(a) is int and type(z) is int and 0 <= a < z <= len(text) and text[a:z] == selected.get("text"):
            selection = (a, z)
            payload["offset_verified"] = True
        else:
            payload["warning"] = "The " + ("reference abstract" if kind == "abstract" else "saved source text") + " does not match the recorded passage offsets; highlighting is unavailable."
    markers = list(re.finditer(r"\[PDF page ([0-9]+)\]", text)) if kind == "fulltext" else []
    def page_at(offset):
        return next((int(m[1]) for m in reversed(markers) if m.start() <= offset), None)
    begin, end = 0, len(text)
    if selection:
        payload["page"] = page_at(selection[0])
        if scope == "section" and markers:
            marker = next((m for m in reversed(markers) if m.start() <= selection[0]), None)
            if marker:
                begin = marker.start()
                end = next((m.start() for m in markers if m.start() > begin), len(text))
                payload.update(scope="page", context_label=f"PDF page {payload['page']}")
        elif scope == "section" and kind == "fulltext":
            headings, structural = _source_headings(text, original)
            heading = next((m for m in reversed(headings) if m.start() <= selection[0]), None)
            if heading:
                begin = heading.start()
                end = next((m.start() for m in headings if m.start() > begin), len(text))
                payload.update(scope="section" if structural else "context",
                               context_label=heading[0].strip() if structural else "From " + heading[0].strip() + " onward")
            else:
                payload["context_label"] = "Saved source text (section heading unavailable)" if reference.get("paper", {}).get("extra", {}).get("adapter") == "local_text" else "Full readable paper (section heading unavailable)"
    for match in re.finditer(r"\S[\s\S]*?(?=\n[ \t]*\n|\Z)", text[begin:end]):
        a, z = begin + match.start(), begin + match.end()
        while z > a and text[z - 1].isspace():
            z -= 1
        cuts = sorted({a, z} | ({point for point in selection if a < point < z} if selection else set()))
        for start, stop in zip(cuts, cuts[1:]):
            if not text[start:stop].strip():
                continue
            payload["paragraphs"].append({"id": f"{source_id}-{kind}-{start}-{stop}", "kind": kind, "text": text[start:stop],
                                           "start": start, "end": stop, "page": page_at(start),
                                           "selected": bool(selection and selection[0] <= start < stop <= selection[1])})
    if reference.get('paper', {}).get('extra', {}).get('adapter') == 'local_text':
        payload['warning'] = (payload['warning'] + ' Imported local text; publication completeness, tables and figures are not certified.').strip()
    if source_record:
        payload['context_label'] = LABELS.get(adapter, 'Unknown') + ' source record'
        payload['warning'] = (payload['warning'] + ' ' + source_warning).strip()
    return payload


def _coverage_search_status(root=None) -> dict | None:
    path = (runs.ROOT if root is None else Path(root)) / "out" / "coverage-openalex-usage.sqlite"
    if not path.is_file():
        return None
    date = runs.utcnow()[:10]
    try:
        with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
            count = db.execute("SELECT COUNT(*) FROM searches WHERE at LIKE ?", (date + "%",)).fetchone()[0]
            first = db.execute("SELECT MIN(at) FROM searches").fetchone()[0]
        return {"available": True, "date_utc": date, "keyword_searches_today": count,
                "logging_started_at_utc": first, "full_day_observed": False,
                "count_scope": "Successful coverage operator search requests, each cursor page counted; gateway and other clients excluded.",
                "quota_status": "Operator count only; remaining provider quota unavailable."}
    except (OSError, sqlite3.Error):
        return None


def openalex_status(root=None) -> dict:
    """Use the gateway's narrow token only inside its runtime, never in the browser.

    `discovery` always reports native coverage readiness for the service
    data root's actual allowance; counts may still come from the gateway.
    """
    from .coverage_runtime import discovery_readiness
    discovery = discovery_readiness(runs.ROOT if root is None else Path(root))
    native = _coverage_search_status(root)
    if native is not None:
        return {**native, "discovery": discovery}
    script = ("import json,urllib.request;from pathlib import Path;"
              "token=Path('/state/access.key').read_text().strip();"
              "request=urllib.request.Request('http://127.0.0.1:8787/v1/sources/openalex/status',"
              "headers={'Authorization':'Bearer '+token});"
              "print(json.dumps(json.load(urllib.request.urlopen(request,timeout=10))))")
    try:
        response = _docker("exec", "canary-gate", "python", "-c", script, timeout=15)
        if response.returncode != 0:
            return {"available": False, "warning": "OpenAlex source status is unavailable.", "discovery": discovery}
        data = json.loads(response.stdout)
        if not isinstance(data, dict):
            raise ValueError("Invalid status")
        safe = {k: data[k] for k in ("available", "date_utc", "keyword_searches_today", "logging_started_at_utc",
                "full_day_observed", "count_scope", "quota_status") if k in data}
        quota = data.get("rate_limit", {})
        if isinstance(quota, dict):
            names = {"credits_limit", "credits_used", "credits_remaining", "daily_budget_usd", "daily_used_usd",
                     "daily_remaining_usd", "prepaid_balance_usd", "prepaid_remaining_usd", "resets_at",
                     "resets_in_seconds", "onetime_credits_balance", "onetime_credits_remaining"}
            safe["rate_limit"] = {k: v for k, v in quota.items() if k in names and isinstance(v, (int, float, str))}
        safe.setdefault("available", True)
        return {**safe, "discovery": discovery}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"available": False, "warning": "OpenAlex source status is unavailable.", "discovery": discovery}


def merged_timeline(bundle: str | Path, tail: int = 0) -> list[dict]:
    """Journal + ops events, one time-ordered stream for the raw log view."""
    items = []
    for ev in runs.journal_events(bundle):
        items.append({"t": ev.get("ts", ""), "seq": ev.get("seq", 0),
                      "source": "journal", "phase": ev.get("phase", ""),
                      "event": ev.get("event", ""),
                      "detail": _journal_detail(ev)[:500]})
    for ev in runs.ops_events(bundle):
        op = ev.get("op", "")
        kind = ev.get("kind", "")
        event = ev.get("event", "")
        text = f"op={op} kind={kind} event={event}".strip()
        items.append({"t": ev.get("at", ""), "seq": 0, "source": "ops",
                      "phase": kind or "ops", "event": event, "detail": text})
    try:
        lines = list(jsonl.lines(Path(bundle) / 'runtime-progress.jsonl'))
    except OSError:
        lines = []
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            items.append({'t': ev.get('at', ''), 'seq': 0, 'source': 'runtime',
                          'phase': ev.get('role', 'research'), 'event': ev.get('event', ''),
                          'detail': str(ev.get('text') or ev.get('event', ''))[:1600]})
    items.sort(key=lambda i: (i["t"] or "9", i["seq"]))
    return items[-tail:] if tail > 0 else items


def acceptance_runs(root: str | Path) -> list[dict]:
    """Acceptance verdict sets (Build 17 runbook evidence), newest last."""
    out = []
    for manifest in sorted(Path(root, "acceptance").glob("*/manifest.json")):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        out.append({"date": manifest.parent.name,
                    "generated_at": data.get("generated_at", "?"),
                    "repo_rev": str(data.get("repo_rev", "?"))[:12],
                    "verdicts": [v for v in data.get("verdicts", [])
                                 if isinstance(v, dict)]})
    return out


def console_tail(bundle: str | Path, tail: int = 200) -> dict:
    path = Path(bundle) / "console.log"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"present": False, "lines": [],
                "note": "no console.log (captured for runs started after the tee landed)"}
    return {"present": True, "lines": lines[-tail:] if tail > 0 else lines,
            "total_lines": len(lines)}


class Handler(BaseHTTPRequestHandler):
    supervisor: Supervisor = None  # type: ignore
    dashboard_enabled = True
    server_version = "CanaryRuns/1"

    def log_message(self, fmt, *args):  # quieter than BaseHTTPRequestHandler
        pass

    def _send(self, code: int, payload, ctype="application/json", headers=None) -> None:
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self._send_headers(code, ctype, len(body), headers)
        self.wfile.write(body)

    def _send_headers(self, code, ctype, length, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self._cors_headers()
        self.end_headers()

    def _send_research(self, data):
        # Keep the complete response and length without a second in-memory copy of the answer.
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as output:
            json.dump(data, output)
            length = output.tell()
            output.seek(0)
            self._send_headers(200, 'application/json', length)
            shutil.copyfileobj(output.buffer, self.wfile, length=1024 * 1024)

    def _send_file(self, path: Path, content_type: str):
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(path.stat().st_size))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self._cors_headers()
        self.end_headers()
        with path.open('rb') as stream:
            shutil.copyfileobj(stream, self.wfile, length=1024 * 1024)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        from .research_state import MAX_STATE_BYTES
        limit = 4 * MAX_STATE_BYTES if urlparse(self.path).path in ("/api/runs", "/api/runs/compile") else MAX_BODY
        if length <= 0 or length > limit:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def _upload_input(self):
        path = None
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if size <= 0 or self.headers.get('Content-Type', '').split(';')[0] != 'application/octet-stream':
                raise ValueError('Input upload requires application/octet-stream and a positive Content-Length')
            identifier = uuid.uuid4().hex
            directory = self.supervisor.root/'inputs'
            directory.mkdir(parents=True, exist_ok=True)
            path = directory/identifier
            remaining = size
            with path.open('xb') as stream:
                while remaining:
                    chunk = self.rfile.read(min(1024*1024, remaining))
                    if not chunk: raise ValueError('Incomplete input upload')
                    stream.write(chunk);remaining -= len(chunk)
            self._send(201, {'id':identifier,'bytes':size})
        except (ValueError, OSError) as error:
            if path: path.unlink(missing_ok=True)
            self._send(400, {'error':str(error),'code':'invalid_input'})

    def _decision_paths(self, row: dict) -> tuple[Path, Path | None]:
        root = self.supervisor.root.resolve()
        workspace = Path(row['bundle']).resolve()
        owned = (row.get('adopted') is not True and bool(row.get('run_spec_path'))
                 and workspace.parent == (root / 'container-out').resolve() and workspace.name == row['key'])
        return workspace, None if owned else root / 'review-decisions'

    def _evaluations(self, path: str) -> None:
        from . import evaluation_results
        try:
            results = evaluation_results.published()
        except ValueError as error:
            self._send(500, {'error': str(error), 'code': 'evaluation_unverified'})
            return
        if path == '/api/evaluations':
            self._send(200, {'evaluations': [evaluation_results.summary(r) for r in results]})
            return
        identifier = unquote(path.rsplit('/', 1)[1])
        found = next((r for r in results if r['id'] == identifier), None)
        if found is None:
            self._send(404, {'error': f'Unknown evaluation {identifier}', 'code': 'unknown_evaluation'})
            return
        self._send(200, found)

    def _analyses(self, path: str, body: dict | None = None) -> None:
        from . import analysis_import
        key = unquote(path.split('/')[3])
        row = runs.get(key, self.supervisor.registry)
        if not row:
            self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
            return
        answer = research_for_row(row, self.supervisor)[0].get('answer') or {}
        if 'syntheses' not in answer:
            self._send(409, {'error': 'No syntheses have been recorded for this run', 'code': 'syntheses_unavailable'})
            return
        if body is None:
            self._send(200, {'key': key, 'imports': answer.get('analysis_imports', []),
                             'issues': [i for i in answer.get('binding_issues', []) if i.get('import_id')]})
            return
        if set(body) != {'file_name', 'content'} or not all(isinstance(body[k], str) and body[k] for k in body):
            raise ValueError('Expected file_name and content, the analysis file as text')
        workspace, store = self._decision_paths(row) if row.get('bundle') else (None, None)
        if workspace is None or store is not None or not workspace.is_dir():
            self._send(409, {'error': 'Analyses can be imported only into a run this service produced',
                             'code': 'analysis_import_unavailable'})
            return
        try:
            record, created = analysis_import.add(workspace, {s.get('id') for s in answer['syntheses']},
                                                  Path(body['file_name']).name, body['content'], answer.get('study_table_edition'))
        except LookupError as error:
            self._send(409, {'error': str(error), 'code': 'unknown_synthesis'})
            return
        imported = next((i for i in research_for_row(row, self.supervisor)[0].get('answer', {}).get('analysis_imports', [])
                         if i.get('id') == record['id']), record)
        self._send(201 if created else 200, imported)

    def _assessments(self, path: str) -> None:
        from . import assessments, certainty, missing_results
        key = unquote(path.split('/')[3])
        row = runs.get(key, self.supervisor.registry)
        if not row:
            self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
            return
        if not row.get('bundle') or not Path(row['bundle']).is_dir():
            self._send(409, {'error': 'Assessments are recorded against a saved review bundle',
                             'code': 'assessments_unavailable'})
            return
        workspace, store = self._decision_paths(row)
        with review_history.reading(workspace):
            manifest = bundle_store.read(workspace)
            view = research_bundle(workspace)
            appendix = methods.for_bundle(workspace, manifest, store, view) if manifest['state'] == 'finished' else None
        edition = review_history.edition(workspace, store=store)
        if appendix is not None:
            appendix = methods.with_history(appendix, edition['entries'])
        ledger = (appendix or {}).get('records')
        if path.endswith('/certainty'):
            found = certainty.read(view, edition['entries'], ledger, edition['last_entry'])
        elif path.endswith('/missing-results'):
            found = missing_results.review(view.get('answer') or {}, edition['entries'], edition['last_entry'])
        elif path.endswith('/investigations'):
            from . import investigations
            found = investigations.review(view.get('answer') or {}, edition['entries'], edition['last_entry'])
        else:
            found = assessments.review(view.get('answer') or {}, edition['entries'], ledger, edition['last_entry'])
        self._send(200, dict(key=key, **found), headers={'Cache-Control': 'no-store'})

    def _discussion_draft(self, path: str, body: dict | None = None) -> None:
        from . import assessments, certainty
        parts = path.split('/')
        key = unquote(parts[3])
        row = runs.get(key, self.supervisor.registry)
        if not row:
            self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
            return
        if body is None:
            try:
                self._send(200, self.supervisor.drafts.receipt(key, parts[6]), headers={'Cache-Control': 'no-store'})
            except KeyError:
                self._send(404, {'error': 'Unknown discussion draft', 'code': 'unknown_draft'})
            return
        if body:
            raise ValueError('A draft uses the saved review as it stands; expected an empty object')
        if not row.get('bundle') or not Path(row['bundle']).is_dir() or bundle_store.read(Path(row['bundle']))['state'] != 'finished':
            self._send(409, {'error': 'A discussion is drafted from a finished review bundle', 'code': 'discussion_unavailable'})
            return
        workspace, store = self._decision_paths(row)

        def read():
            with review_history.reading(workspace):
                manifest = bundle_store.read(workspace)
                view = research_bundle(workspace)
                appendix = methods.for_bundle(workspace, manifest, store, view)
            edition = review_history.edition(workspace, store=store)
            ledger = methods.with_history(appendix, edition['entries']).get('records') if appendix else None
            rated = certainty.read(view, edition['entries'], ledger, edition['last_entry'])
            rated['assessments'] = assessments.review(view.get('answer') or {}, edition['entries'], ledger, edition['last_entry'])
            return workspace, store, view, rated, edition
        self._send(202, self.supervisor.drafts.start(key, read))

    def _assessment_draft(self, path: str, body: dict | None = None) -> None:
        from . import assessment_drafts, assessments, missing_results
        parts = path.split('/')
        key = unquote(parts[3])
        row = runs.get(key, self.supervisor.registry)
        if not row:
            self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
            return
        if body is None and len(parts) == 5:
            self._send(200, {'key': key, 'drafts': self.supervisor.assessment_drafts.pending(key)}, headers={'Cache-Control': 'no-store'})
            return
        if body is None:
            try:
                self._send(200, self.supervisor.assessment_drafts.receipt(key, parts[5]), headers={'Cache-Control': 'no-store'})
            except KeyError:
                self._send(404, {'error': 'Unknown assessment draft', 'code': 'unknown_draft'})
            return
        if not isinstance(body, dict) or set(body) != {'kind', 'target'}:
            raise ValueError('Expected the kind of assessment and its target')
        if not row.get('bundle') or not Path(row['bundle']).is_dir() or bundle_store.read(Path(row['bundle']))['state'] != 'finished':
            self._send(409, {'error': 'Assessments are drafted from a finished review bundle', 'code': 'drafts_unavailable'})
            return
        workspace, store = self._decision_paths(row)
        kind, identifier = body['kind'], body['target']

        def read():
            with review_history.reading(workspace):
                manifest = bundle_store.read(workspace)
                view = research_bundle(workspace)
                appendix = methods.for_bundle(workspace, manifest, store, view)
            edition = review_history.edition(workspace, store=store)
            ledger = methods.with_history(appendix, edition['entries']).get('records') if appendix else None
            graph = view.get('answer') or {}
            reviewed = {'bias': assessments.review(graph, edition['entries'], ledger, edition['last_entry']),
                        'missing': missing_results.review(graph, edition['entries'], edition['last_entry'])}
            return workspace, store, graph, reviewed, edition, kind, identifier
        _, _, graph, _, edition, _, _ = read()
        try:
            proposed = assessment_drafts.open_proposal(kind, graph, identifier, edition['entries'])
        except KeyError:
            self._send(404, {'error': 'Unknown ' + ('study result' if kind == 'bias' else 'synthesis'), 'code': 'unknown_target'})
            return
        if proposed:
            self._send(409, {'error': 'A proposal for this awaits a decision; accept, edit or reject it first',
                             'code': 'proposal_open', 'entry': proposed})
            return
        from .discussion_draft import Running
        try:
            started = self.supervisor.assessment_drafts.start(key, read, claim=f'{key}\n{kind}\n{identifier}',
                                                              kind=kind, target=identifier)
        except Running as holder:
            self._send(409, {'error': 'A draft of this is already being written', 'code': 'draft_running', 'draft': holder.args[0]})
            return
        self._send(202, started)

    def _documents(self, path: str, body: dict | None = None) -> None:
        from . import author_documents
        parts = path.split('/')
        key = unquote(parts[3])
        if not runs.get(key, self.supervisor.registry):
            self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
            return
        try:
            self._document_route(key, parts, body)
        except author_documents.Unreadable as error:
            self._send(500, {'error': str(error), 'code': 'unreadable_document'})

    def _document_route(self, key: str, parts: list[str], body: dict | None) -> None:
        from . import author_documents
        if len(parts) >= 7:
            self._document_proposals(key, parts, body)
        elif body is not None:
            self._send(201, author_documents.upload(self.supervisor.root, key, body))
        elif len(parts) == 6:
            try:
                self._send(200, author_documents.read(self.supervisor.root, key, parts[5]))
            except KeyError:
                self._send(404, {'error': 'Unknown author document', 'code': 'unknown_document'})
        else:
            self._send(200, {'key': key, **author_documents.listed(self.supervisor.root, key)},
                       headers={'Cache-Control': 'no-store'})

    def _document_proposals(self, key: str, parts: list[str], body: dict | None) -> None:
        from . import author_documents
        if body is None:
            try:
                receipt = self.supervisor.proposals.receipt(key, parts[7])
                if receipt['document'] != parts[5]:
                    raise KeyError(parts[7])
                self._send(200, receipt, headers={'Cache-Control': 'no-store'})
            except KeyError:
                self._send(404, {'error': 'Unknown document proposal', 'code': 'unknown_proposal'})
            return
        if body:
            raise ValueError('Proposals use the stored document and the record as they stand; expected an empty object')
        row = runs.get(key, self.supervisor.registry)
        try:
            author_documents.read(self.supervisor.root, key, parts[5])
        except KeyError:
            self._send(404, {'error': 'Unknown author document', 'code': 'unknown_document'})
            return
        if not row.get('bundle') or not Path(row['bundle']).is_dir() or bundle_store.read(Path(row['bundle']))['state'] != 'finished':
            self._send(409, {'error': 'Answers are proposed for a run with a finished, saved review', 'code': 'proposals_unavailable'})
            return
        workspace, store = self._decision_paths(row)

        def read():
            document = author_documents.read(self.supervisor.root, key, parts[5])
            return workspace, store, document, review_history.edition(workspace, store=store)
        self._send(202, self.supervisor.proposals.start(key, read, document=parts[5]))

    def _submit_review_decision(self, path: str) -> None:
        if 'Content-Length' not in self.headers or self.headers.get('Transfer-Encoding'):
            self._send(411, {'error': 'Send the JSON byte count in Content-Length', 'code': 'length_required'})
            return
        try:
            size = int(self.headers['Content-Length'])
            if size < 0:
                raise ValueError
        except ValueError:
            self._send(400, {'error': 'Invalid Content-Length', 'code': 'invalid_request'})
            return
        if size > MAX_BODY:
            self._send(413, {'error': 'A decision request exceeds the 64 KiB limit',
                             'code': 'decision_too_large', 'limit_bytes': MAX_BODY})
            return
        try:
            body = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError):
            self._send(400, {'error': 'Could not read the request as JSON', 'code': 'invalid_json'})
            return
        if not isinstance(body, dict):
            self._send(400, {'error': 'Expected a JSON object', 'code': 'invalid_request'})
            return
        if path.endswith(('/prisma/answers', '/investigations/import')):
            self._record_batch(path, body)
        else:
            self._review_decisions(path, body=body)

    def _record_batch(self, path: str, body: dict) -> None:
        from . import investigations_import, prisma_questions
        recorder = investigations_import if path.endswith('/investigations/import') else prisma_questions
        row = runs.get(unquote(path.split('/')[3]), self.supervisor.registry)
        if not row or not row.get('bundle') or not Path(row['bundle']).is_dir():
            self._send(404, {'error': 'Unknown research bundle', 'code': 'unknown_run'})
            return
        workspace, store = self._decision_paths(row)
        from . import contribution_editions
        try:
            self._send(200, recorder.record(workspace, body, store=store))
        except contribution_editions.InstallMismatch as error:
            self._send(409, {'error': str(error), 'code': 'install_mismatch'})
        except contribution_editions.EditionRefused as error:
            self._send(400, {'error': str(error)[:600], 'code': 'edition_refused'})
        except review_history.ReviewConflict as error:
            self._send(409, {'error': str(error), 'code': 'review_conflict'})
        except (review_history.ReviewStorageError, OSError):
            self._send(500, {'error': 'Could not read or save the recorded review history', 'code': 'review_storage_error'})
        except ValueError as error:
            self._send(400, {'error': str(error)[:300], 'code': 'invalid_import' if recorder is investigations_import else 'invalid_answers'})

    def _envelope_run(self, path: str) -> tuple | None:
        row = runs.get(unquote(path.split('/')[3]), self.supervisor.registry)
        if not row or not row.get('bundle') or not Path(row['bundle']).is_dir():
            self._send(404, {'error': 'Unknown research bundle', 'code': 'unknown_run'})
            return None
        workspace, store = self._decision_paths(row)

        def finished() -> tuple | None:
            manifest = bundle_store.read(workspace)
            if manifest['state'] != 'finished':
                return None
            view = research_bundle(workspace)
            return view, methods.for_bundle(workspace, manifest, store, view)
        return row, workspace, store, finished

    def _envelope_state(self, row: dict, workspace: Path, store: Path | None, finished: object,
                        measured: bool) -> tuple[int, dict]:
        """The run's stored claim envelopes, or with `measured` its measurement, as (status, body)."""
        from . import contribution_editions, measurement, measurement_scoring
        edition, editions, seen, found = review_history.envelope_snapshot(workspace, store=store, before=finished)
        if seen is None:
            return 409, {'error': 'Claim envelopes are built from a finished research bundle', 'code': 'envelopes_unavailable'}
        if found is None:
            latest = editions[-1] if editions else {'number': 1, 'body': contribution_editions.sealed_bytes(workspace)}
            sent = review_history.sent(latest)
            error = 'No claim envelopes are stored for this run yet; rebuild them to store them'
            if sent and not sent['built']:
                error = (f"Contribution edition {latest['number']} was sent without claim envelopes. "
                         f"{sent['reason'].rstrip('.')}. Rebuild them to send them with a new edition.")
            return 409, {'error': error[:900], 'code': 'envelopes_not_built', 'sent': sent}
        from . import claim_envelopes
        found = claim_envelopes.number_checks(found, (seen[0] or {}).get('answer'))
        if measured:
            research_model = row.get('model') if isinstance(row.get('model'), str) and row['model'] not in ('', '?') else None
            found = measurement.read(found, workspace, edition['entries'],
                                     lambda: bundle_connectors.resolvent(workspace), seen[0], research_model)
            found['last_entry'] = edition['last_entry']
            found['offered_scorer'] = measurement_scoring.offered(research_model)
            found['scoring_refused'] = (measurement_scoring.unscorable(found)
                                        if found.get('state') == 'started' and found.get('scorer') else None)
            found['scoring'] = self.supervisor.scoring.pending(row['key'])
        return 200, dict(key=row['key'], **found)

    def _claim_envelopes(self, path: str, measured: bool = False) -> None:
        from . import contribution_editions
        found_run = self._envelope_run(path)
        if found_run is None:
            return
        row, workspace, store, finished = found_run
        try:
            status, body = self._envelope_state(row, workspace, store, finished, measured)
        except contribution_editions.EditionRefused:
            self._send(500, {'error': 'Could not read the stored contribution editions', 'code': 'edition_storage_error'})
            return
        except (review_history.ReviewStorageError, OSError):
            self._send(500, {'error': 'Could not read the recorded review history', 'code': 'review_storage_error'})
            return
        self._send(status, body, headers={'Cache-Control': 'no-store'} if status == 200 else None)

    def _measurement_scoring(self, path: str, body: dict | None) -> None:
        from . import measurement_scoring
        parts = path.split('/')
        key = unquote(parts[3])
        if body is None:
            try:
                self._send(200, self.supervisor.scoring.receipt(key, parts[6]), headers={'Cache-Control': 'no-store'})
            except KeyError:
                self._send(404, {'error': 'Unknown scoring session', 'code': 'unknown_scoring'})
            return
        if body:
            raise ValueError('The scorer scores the measurement as it stands; expected an empty object')
        found_run = self._envelope_run(path)
        if found_run is None:
            return
        row, workspace, store, finished = found_run
        from . import contribution_editions
        try:
            status, found = self._envelope_state(row, workspace, store, finished, True)
        except contribution_editions.EditionRefused:
            self._send(500, {'error': 'Could not read the stored contribution editions', 'code': 'edition_storage_error'})
            return
        except (review_history.ReviewStorageError, OSError):
            self._send(500, {'error': 'Could not read the recorded review history', 'code': 'review_storage_error'})
            return
        refused = found.get('error') if status != 200 else measurement_scoring.unscorable(found)
        if refused:
            self._send(409, {'error': refused, 'code': 'scoring_unavailable'})
            return

        from .discussion_draft import Running

        def read() -> tuple:
            code, latest = self._envelope_state(row, workspace, store, finished, True)
            if code != 200:
                latest = {'state': 'unavailable', 'error': latest['error']}
            return workspace, store, latest
        scorer = found['scorer']
        try:
            self._send(202, self.supervisor.scoring.start(key, read, claim='measurement-scoring:' + key,
                                                          model=scorer['model'], reasoning_effort=scorer['reasoning_effort']))
        except Running as holder:
            self._send(409, {'error': 'The scorer is already scoring this run', 'code': 'scoring_running',
                             'scoring_id': holder.args[0]})

    def _rebuild_envelopes(self, path: str) -> None:
        from . import claim_envelopes, contribution_editions
        found_run = self._envelope_run(path)
        if found_run is None:
            return
        row, workspace, store, finished = found_run
        try:
            for _ in range(3):
                edition, editions, seen, _ = review_history.envelope_snapshot(workspace, store=store, before=finished)
                if seen is None:
                    self._send(409, {'error': 'Claim envelopes are built from a finished research bundle',
                                     'code': 'envelopes_unavailable'})
                    return
                view, appendix = seen
                ledger = methods.with_history(appendix, edition['entries']).get('records') if appendix else None
                built = claim_envelopes.read(view, workspace, edition['entries'], ledger, edition['last_entry'],
                                             store=store, editions=editions)
                try:
                    found = review_history.keep_envelopes(workspace, built, expected_last_entry=edition['last_entry'],
                                                          expected_edition=editions[-1]['number'] if editions else 1,
                                                          store=store)
                    break
                except review_history.ReviewConflict:
                    continue
            else:
                self._send(409, {'error': 'Decisions kept arriving while the envelopes were rebuilt; rebuild them again',
                                 'code': 'review_conflict'})
                return
        except contribution_editions.InstallMismatch as error:
            self._send(409, {'error': str(error), 'code': 'install_mismatch'})
            return
        except contribution_editions.EnvelopesNotMapped as error:
            self._send(409, {'error': str(error)[:600], 'code': 'envelopes_not_mapped'})
            return
        except claim_envelopes.SchemaUnknown as error:
            self._send(409, {'error': str(error), 'code': 'investigation_schema_unknown'})
            return
        except contribution_editions.EditionRefused:
            self._send(500, {'error': 'Could not read the stored contribution editions', 'code': 'edition_storage_error'})
            return
        except (review_history.ReviewStorageError, OSError):
            self._send(500, {'error': 'Could not read or save the recorded review history', 'code': 'review_storage_error'})
            return
        found = claim_envelopes.number_checks(found, (view or {}).get('answer'))
        self._send(200, dict(key=row['key'], **found), headers={'Cache-Control': 'no-store'})

    def _value_correction(self, path: str, subject: str) -> None:
        from . import contribution_editions
        row = runs.get(unquote(path.split('/')[3]), self.supervisor.registry)
        if not row or not row.get('bundle') or not Path(row['bundle']).is_dir():
            self._send(404, {'error': 'Unknown research bundle', 'code': 'unknown_run'})
            return
        workspace, store = self._decision_paths(row)
        try:
            found = contribution_editions.correction_form(workspace, subject, store=store)
        except (review_history.ReviewStorageError, contribution_editions.EditionRefused, OSError):
            self._send(500, {'error': 'Could not read the stored contribution editions', 'code': 'edition_storage_error'})
            return
        except ValueError as error:
            self._send(400, {'error': str(error)[:300], 'code': 'field_not_correctable'})
            return
        self._send(200, found, headers={'Cache-Control': 'no-store'})

    def _contribution_editions(self, path: str) -> None:
        from . import contribution_editions
        parts = path.split('/')
        row = runs.get(unquote(parts[3]), self.supervisor.registry)
        if not row or not row.get('bundle') or not Path(row['bundle']).is_dir():
            self._send(404, {'error': 'Unknown research bundle', 'code': 'unknown_run'})
            return
        workspace, store = self._decision_paths(row)
        try:
            if len(parts) == 5:
                self._send(200, {'editions': contribution_editions.listing(workspace, store=store)},
                           headers={'Cache-Control': 'no-store'})
            else:
                self._send(200, contribution_editions.body(workspace, int(parts[5]), store=store))
        except KeyError:
            self._send(404, {'error': 'Unknown contribution edition', 'code': 'unknown_contribution_edition'})
        except bundle_connectors.ContributionTooLarge as error:
            self._send(422, {'error': str(error), 'code': 'contribution_too_large', 'bytes': error.size,
                             'limit_bytes': error.limit})
        except (review_history.ReviewStorageError, contribution_editions.EditionRefused, OSError):
            self._send(500, {'error': 'Could not read the stored contribution editions', 'code': 'edition_storage_error'})
        except ValueError as error:
            self._send(400, {'error': str(error)[:300], 'code': 'no_contribution'})

    def _review_decisions(self, path: str, *, edition: str | None = None, body: dict | None = None) -> None:
        from . import contribution_editions
        row = runs.get(unquote(path.split('/')[3]), self.supervisor.registry)
        if not row or not row.get('bundle'):
            self._send(404, {'error': 'Unknown research bundle'})
            return
        workspace, store = self._decision_paths(row)
        if not workspace.is_dir():
            self._send(404, {'error': 'Unknown research bundle'})
            return
        try:
            if body is None:
                record = review_history.edition(workspace, edition, store=store)
                self._send(200, record, headers={'Cache-Control': 'no-store'})
            else:
                fields = {'request_id', 'expected_last_entry', 'decision'}
                if not fields <= body.keys() or body.keys() - fields - {'replaces', 'interface'}:
                    raise ValueError('Expected a request ID, last entry and recorded decision')
                last_entry = review_history.append(workspace, store=store, **body)
                self._send(200, {'last_entry': last_entry})
        except contribution_editions.InstallMismatch as error:
            self._send(409, {'error': str(error), 'code': 'install_mismatch'})
        except contribution_editions.EditionRefused as error:
            self._send(400, {'error': str(error)[:600], 'code': 'edition_refused'})
        except review_history.UnknownEdition:
            self._send(404, {'error': 'Unknown review edition', 'code': 'unknown_review_edition'})
        except (review_history.ReviewStorageError, OSError):
            self._send(500, {'error': 'Could not read or save the recorded review history', 'code': 'review_storage_error'})

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path.startswith("/api/auth/"):
                self._auth_request(parsed.path, "GET")
            elif parsed.path == '/openapi.json':
                from .api_contract import document
                self._send(200, document())
            elif parsed.path == '/api/status':
                from .service_status import service_status
                self._send(200, service_status(self.supervisor.root, self.dashboard_enabled, execution=self.supervisor.execution.status()))
            elif parsed.path == '/api/connection':
                from .connection import connection_status
                self._send(200, connection_status(self.supervisor.auth), headers={'Cache-Control': 'no-store'})
            elif re.fullmatch(r'/api/rechecks/[^/]+(?:/contribution)?', parsed.path):
                try:
                    parts = parsed.path.split('/')
                    receipt = self.supervisor.rechecks.receipt(parts[3])
                    if len(parts) == 5:
                        if receipt['status'] != 'complete':
                            self._send(409, {'error': 'The recheck has no completed contribution.',
                                             'code': 'recheck_contribution_unavailable'})
                            return
                        from .claim_recheck import contribution
                        receipt = contribution(receipt)
                    self._send(200, receipt, headers={'Cache-Control': 'no-store'})
                except KeyError:
                    self._send(404, {'error': 'Unknown claim recheck', 'code': 'unknown_recheck'})
            elif parsed.path == '/api/footprint':
                self._send(200,self.supervisor.footprint())
            elif parsed.path == '/api/evaluations' or re.fullmatch(r'/api/evaluations/[^/]+', parsed.path):
                self._evaluations(parsed.path)
            elif not self.dashboard_enabled and (parsed.path == '/' or parsed.path.startswith('/assets/')):
                self._send(404, {'error': 'Dashboard disabled; the research API is available.'})
            elif parsed.path == "/":
                self._send(200, UI_PATH.read_bytes(), "text/html; charset=utf-8")
            elif parsed.path == "/assets/InterVariable.woff2":
                self._send(200, INTER_FONT_PATH.read_bytes(), "font/woff2")
            elif parsed.path == "/assets/research.css":
                self._send(200, RESEARCH_CSS_PATH.read_bytes(), "text/css; charset=utf-8")
            elif parsed.path == "/assets/Finlandica-Regular.woff2":
                self._send(200, FINLANDICA_FONT_PATH.read_bytes(), "font/woff2")
            elif parsed.path == "/assets/Finlandica-LICENSE.txt":
                self._send(200, FINLANDICA_LICENSE_PATH.read_bytes(), "text/plain; charset=utf-8")
            elif parsed.path == "/api/sources/openalex/status":
                self._send(200, openalex_status(self.supervisor.root), headers={'Cache-Control': 'no-store'})
            elif re.fullmatch(r"/api/runs/[^/]+/sources/[^/]+/(?:context|file)", parsed.path):
                parts = parsed.path.split("/")
                key, source_id, action = unquote(parts[3]), unquote(parts[5]), parts[6]
                row = runs.get(key, self.supervisor.registry)
                if row is None:
                    self._send(404, {"error": "Unknown run"})
                elif action == "context":
                    self._send(200, source_context(row.get("bundle", ""), source_id,
                               query.get("paragraph_id", [""])[0], query.get("scope", ["section"])[0], key))
                else:
                    reference, original, _, _ = source_artifacts(row.get("bundle", ""), source_id)
                    if original is None:
                        self._send(404, {"error": "Saved original source file is missing"})
                    else:
                        kind = {".pdf": "application/pdf", ".xml": "application/xml", ".html": "text/html; charset=utf-8",
                                ".txt": "text/plain; charset=utf-8"}.get(original.suffix.lower(), "application/octet-stream")
                        try:
                            content = original.read_bytes()
                        except FileNotFoundError:
                            self._send(404, {'error': 'Original source was released; retained excerpts remain available'})
                        else:
                            self._send(200, content, kind,
                                       {"Content-Security-Policy": "sandbox; default-src 'none'", "X-Content-Type-Options": "nosniff"})
            elif re.fullmatch(r"/api/runs/[^/]+/studies", parsed.path):
                key = unquote(parsed.path.split('/')[3])
                row = runs.get(key, self.supervisor.registry)
                if not row:
                    self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
                    return
                answer = research_for_row(row, self.supervisor)[0].get('answer') or {}
                if 'studies' not in answer:
                    self._send(409, {'error': 'No study table has been recorded for this run', 'code': 'studies_unavailable'})
                    return
                self._send(200, {'key': key, 'studies': answer['studies'], 'summary': answer.get('study_summary'),
                                 'results': answer.get('study_results', []), 'protocol_outcomes': answer.get('protocol_outcomes', []),
                                 'editions': answer.get('study_table_editions', []),
                                 'issues': [i for i in answer.get('binding_issues', []) if i.get('section') == 'studies']})
            elif re.fullmatch(r"/api/runs/[^/]+/analyses", parsed.path):
                self._analyses(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/syntheses", parsed.path):
                key = unquote(parsed.path.split('/')[3])
                row = runs.get(key, self.supervisor.registry)
                if not row:
                    self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
                    return
                answer = research_for_row(row, self.supervisor)[0].get('answer') or {}
                if 'syntheses' not in answer:
                    self._send(409, {'error': 'No syntheses have been recorded for this run', 'code': 'syntheses_unavailable'})
                    return
                self._send(200, {'key': key, 'syntheses': answer['syntheses'],
                                 'issues': [i for i in answer.get('binding_issues', []) if i.get('section') == 'syntheses']})
            elif re.fullmatch(r"/api/runs/[^/]+/prisma/protocol", parsed.path):
                from . import compact_bundle, review_protocol
                row = runs.get(unquote(parsed.path.split('/')[3]), self.supervisor.registry)
                if not row:
                    self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
                    return
                if not row.get('bundle') or not Path(row['bundle']).is_dir():
                    self._send(409, {'error': 'No protocol has been recorded for this run', 'code': 'protocol_unavailable'})
                    return
                workspace, store = self._decision_paths(row)
                with review_history.reading(workspace):
                    manifest = bundle_store.read(workspace)
                    if compact_bundle.exists(workspace):
                        versions = methods.for_bundle(workspace, manifest, store).get('protocol_versions', [])
                    else:
                        sealed = manifest['artifacts'] if manifest['state'] == 'finished' else None
                        path = review_protocol.history_file(workspace, sealed)
                        versions = review_protocol.versions(path) if path else []
                if not versions or not manifest['id']:
                    self._send(409, {'error': 'No protocol has been recorded for this run', 'code': 'protocol_unavailable'})
                    return
                edition = review_history.edition(workspace, store=store)
                spec = (manifest.get('specification') or {}).get('resolved') or {}
                self._send(200, dict(bundle_id=manifest['id'], registration=spec.get('registration', {'status': 'unknown'}),
                                     versions=versions, decisions=review_protocol.approval_records(versions, edition['entries'])))
            elif re.fullmatch(r"/api/runs/[^/]+/prisma/(checklist|report|methods|questions)", parsed.path):
                _, _, _, key, _, representation = parsed.path.split('/')
                row = runs.get(unquote(key), self.supervisor.registry)
                if row is None:
                    self._send(404, {'error': 'Unknown research run', 'code': 'unknown_run'})
                    return
                label = 'methods appendix' if representation == 'methods' else 'checklist'
                unavailable = {'error': f'The {label} requires a finished review bundle',
                               'code': 'methods_unavailable' if representation == 'methods' else 'checklist_unavailable'}
                if not row.get('bundle') or not Path(row['bundle']).is_dir():
                    self._send(409, unavailable)
                    return
                workspace, store = self._decision_paths(row)
                with review_history.reading(workspace):
                    manifest = bundle_store.read(workspace)
                    finished = manifest['state'] == 'finished'
                    view = research_bundle(workspace) if finished and representation != 'methods' else None
                    appendix = methods.for_bundle(workspace, manifest, store, view) if finished else None
                if appendix is None:
                    self._send(409, unavailable)
                    return
                if representation == 'methods':
                    try:
                        entries = review_history.edition(workspace, store=store)['entries']
                    except review_history.ReviewStorageError:
                        raise
                    except ValueError:
                        entries = []
                    self._send(200, methods.with_history(appendix, entries))
                    return
                if view is None:
                    self._send(409, unavailable)
                    return
                edition = review_history.edition(workspace, store=store)
                appendix = methods.with_history(appendix, edition['entries'])
                result = prisma.report(view, edition, appendix)
                if representation == 'questions':
                    from . import prisma_questions
                    self._send(200, prisma_questions.collect(result, edition['entries'], view, appendix), headers={'Cache-Control': 'no-store'})
                elif representation == 'report':
                    from .assessments import review as assessed
                    from .certainty import read as rated
                    from .missing_results import review as gaps
                    reviewed = assessed(view.get('answer') or {}, edition['entries'], appendix.get('records'),
                                        edition['last_entry'])
                    certain = rated(view, edition['entries'], appendix.get('records'), edition['last_entry'])
                    missing = gaps(view.get('answer') or {}, edition['entries'], edition['last_entry'])
                    self._send(200, prisma.html(result, edition['entries'], reviewed, certain, missing).encode('utf-8'),
                               'text/html; charset=utf-8')
                else:
                    self._send(200, result)
            elif re.fullmatch(r"/api/runs/[^/]+/assessment-drafts(/[^/]+)?", parsed.path):
                self._assessment_draft(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/discussion/drafts/[^/]+", parsed.path):
                self._discussion_draft(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/documents(/[^/]+(/proposals/[^/]+)?)?", parsed.path):
                self._documents(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/(assessments|certainty|missing-results|investigations)", parsed.path):
                self._assessments(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/review-decisions", parsed.path):
                self._review_decisions(parsed.path, edition=query.get('last_entry', [None])[0])
            elif re.fullmatch(r"/api/runs/[^/]+/value-correction", parsed.path):
                self._value_correction(parsed.path, query.get('subject', [''])[0])
            elif re.fullmatch(r"/api/runs/[^/]+/contribution-editions(/[1-9][0-9]*)?", parsed.path):
                self._contribution_editions(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/claim-envelopes", parsed.path):
                self._claim_envelopes(parsed.path)
            elif re.fullmatch(r"/api/runs/[^/]+/measurement", parsed.path):
                self._claim_envelopes(parsed.path, measured=True)
            elif re.fullmatch(r"/api/runs/[^/]+/measurement/scoring/[^/]+", parsed.path):
                self._measurement_scoring(parsed.path, None)
            elif re.fullmatch(r"/api/runs/[^/]+/revisions/[0-9]+/(research|audit|correction)", parsed.path):
                parts = parsed.path.split('/')
                row = runs.get(unquote(parts[3]), self.supervisor.registry)
                if row is None:
                    raise KeyError(parts[3])
                self._send(200, bundle_store.revision(row['bundle'], int(parts[5]), parts[6]))
            elif re.fullmatch(r"/api/runs/[^/]+/exports/[^/]+", parsed.path):
                parts = parsed.path.split('/')
                row = runs.get(unquote(parts[3]), self.supervisor.registry)
                if row is None:
                    raise KeyError(parts[3])
                from .bundle_encoding import dumps
                try:
                    part_values = parse_qs(parsed.query, keep_blank_values=True).get('part')
                    part = None
                    if part_values is not None:
                        try:
                            part_value, = part_values
                            part = int(part_value)
                        except ValueError as error:
                            raise bundle_connectors.InvalidExportPart('Specify one positive integer export part') from error
                    contribution = bundle_connectors.export(row['bundle'], unquote(parts[5]),
                        representation=query.get('representation', ['compact'])[0], part=part,
                        cache=self.supervisor.export_cache)
                except bundle_connectors.InvalidExportPart as error:
                    self._send(400, {'error': str(error), 'code': 'invalid_export_part'})
                except bundle_connectors.ContributionTooLarge as error:
                    self._send(422, {'error': str(error), 'code': 'contribution_too_large',
                                     'bytes': error.size, 'limit_bytes': error.limit})
                else:
                    self._send(200, dumps(contribution).encode('utf-8'))
            elif re.fullmatch(r"/api/runs/[^/]+/bundle(?:/archive|/artifacts/.+)?", parsed.path):
                parts = parsed.path.split('/')
                key = unquote(parts[3])
                row = runs.get(key, self.supervisor.registry)
                if row is None:
                    raise KeyError(key)
                if parsed.path.endswith('/bundle/archive'):
                    with tempfile.TemporaryDirectory(prefix='canary-bundle-export-') as directory:
                        path = Path(directory) / 'research-bundle.zip'
                        workspace, store = self._decision_paths(row)
                        try:
                            from . import author_documents
                            bundle_store.archive(workspace, path, review_store=store, include=lambda output:
                                                 author_documents.archive(self.supervisor.root, key, output))
                        except OSError:
                            self._send(500, {'error': 'Could not create the research archive',
                                             'code': 'archive_storage_error'})
                            return
                        self._send_file(path, 'application/zip')
                elif len(parts) > 5:
                    path = bundle_store.artifact(row['bundle'], unquote('/'.join(parts[6:])))
                    self._send_file(path, 'application/octet-stream')
                else:
                    try:
                        bundle = bundle_store.read(row['bundle'])
                        if bundle['state'] == 'legacy_unversioned' and row.get('run_spec_path'):
                            packet = verify_recorded(json.loads(Path(row['run_spec_path']).read_text()))
                            bundle.update(state='staged', specification=packet,
                                          limitations=['No versioned manifest is available; showing the stored compiled input.'])
                    except (ValueError, OSError, KeyError, TypeError) as error:
                        bundle = {'format': 'canary.research-bundle', 'version': 1, 'id': '', 'state': 'invalid',
                                  'created_at': None, 'execution': {'status': None, 'answered': None, 'audit_complete': None},
                                  'specification': None, 'artifacts': [], 'limitations': [str(error)]}
                    research, live = research_for_row(row, self.supervisor)
                    if (bundle['state'] == 'finished' and 'contribution' not in bundle
                            and (research.get('answer') or {}).get('verification', {}).get('version') == 1):
                        try:
                            result = bundle_connectors.resolvent(row['bundle'])
                            bundle['contribution'] = bundle_connectors.contribution(bundle_connectors.compact(result))
                        except (ValueError, KeyError, OSError, TypeError):
                            # Bundle inspection remains available if a saved export fails its integrity checks.
                            pass
                    if bundle['state'] == 'finished' and isinstance(research.get('answer'), dict):
                        from . import contribution_editions
                        try:
                            workspace, store = self._decision_paths(row)
                            research['answer'] = contribution_editions.annotate(research['answer'], workspace, store=store)
                        except (ValueError, KeyError, OSError, TypeError) as error:
                            research['contribution_edition_error'] = str(error)[:300]
                    data = {'key': key, 'live': live, 'bundle': bundle, 'research': research}
                    if bundle['state'] == 'running':
                        from .review_protocol import FILE
                        data['protocol_available'] = methods.working_file(Path(row['bundle']), FILE) is not None
                    self._send_research(data)
            elif parsed.path == "/api/log":
                self._send(200, {"runs": runs.log_rows(self.supervisor.registry, self.supervisor.root)})
            elif parsed.path == "/api/runs":
                rows = self.supervisor.reconcile()
                self._send(200, {"runs": [dict(row, research_summary=research_summary(row))
                                          for row in rows]})
            elif parsed.path.startswith("/api/runs/") and parsed.path.endswith("/log"):
                key = parsed.path[len("/api/runs/"):-len("/log")]
                self._serve_log(key, query)
            elif parsed.path.startswith("/api/runs/") and parsed.path.endswith("/research"):
                key = parsed.path[len("/api/runs/"):-len("/research")]
                row = runs.get(key, self.supervisor.registry)
                if row is None:
                    self._send(404, {"error": f"unknown run {key}"})
                else:
                    research, live = research_for_row(row, self.supervisor)
                    self._send_research({"key": key, "live": live, "research": research})
            elif parsed.path.startswith("/api/runs/"):
                key = parsed.path[len("/api/runs/"):]
                row = next(iter(self.supervisor.reconcile(key)), None)
                if row is None:
                    self._send(404, {"error": f"unknown run {key}"})
                else:
                    self._send(200, row)
            elif parsed.path == "/api/findings":
                self._send(200, self._findings())
            elif parsed.path == "/api/usage":
                self._send(200, {"usage": self._usage()})
            elif parsed.path.startswith('/api/usage/threads/'):
                from .coverage_runtime import native_usage
                self._send(200, native_usage(unquote(parsed.path.rsplit('/',1)[1]), self.supervisor.auth.home))
            elif parsed.path == "/api/experiments":
                self._send(200, {"experiments": acceptance_runs(self.supervisor.root)})
            else:
                self._send(404, {"error": "not found"})
        except prisma.ChecklistValidationError:
            self._send(500, {'error': 'Could not validate the generated checklist', 'code': 'invalid_checklist'})
        except review_history.ReviewConflict as error:
            self._send(409, {'error': str(error), 'code': 'review_conflict'})
        except review_history.ReviewStorageError:
            self._send(500, {'error': 'Could not read the recorded review history', 'code': 'review_storage_error'})
        except KeyError:
            self._send(404, {"error": "Unknown source"})
        except ValueError as e:
            self._send(400, {"error": str(e)[:300]})
        except OSError as e:
            self._send(500, {"error": str(e)[:300]})

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/auth/"):
            self._auth_request(parsed.path, "POST")
            return
        if not self._local_origin():
            self._send(403, {'error': 'Request requires the local service origin.', 'code': 'forbidden'})
            return
        if parsed.path == '/api/inputs':
            self._upload_input()
            return
        if parsed.path == '/api/rechecks':
            try:
                self._send(202, self.supervisor.rechecks.start(self._read_json()))
            except ValueError as error:
                self._send(400, {'error': str(error), 'code': 'invalid_recheck'})
            except OSError:
                self._send(500, {'error': 'Could not save claim recheck', 'code': 'recheck_storage_error'})
            return
        try:
            if re.fullmatch(r'/api/runs/[^/]+/(review-decisions|prisma/answers|investigations/import)', parsed.path):
                self._submit_review_decision(parsed.path)
                return
            body = self._read_json()
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
            if parsed.path == '/api/actions':
                self._send(200 if body.get('command') == 'inspect' else 201, self.supervisor.start_action(body))
            elif re.fullmatch(r'/api/runs/[^/]+/claim-envelopes/rebuild', parsed.path):
                self._rebuild_envelopes(parsed.path)
            elif re.fullmatch(r'/api/runs/[^/]+/measurement/scoring', parsed.path):
                self._measurement_scoring(parsed.path, body)
            elif re.fullmatch(r'/api/runs/[^/]+/assessment-drafts', parsed.path):
                self._assessment_draft(parsed.path, body)
            elif re.fullmatch(r'/api/runs/[^/]+/discussion/drafts', parsed.path):
                self._discussion_draft(parsed.path, body)
            elif re.fullmatch(r'/api/runs/[^/]+/documents(/[^/]+/proposals)?', parsed.path):
                if int(self.headers.get('Content-Length') or 0) > MAX_BODY:
                    self._send(413, {'error': 'A document sent as text is limited to 64 KiB; upload a larger file to '
                                              '/api/inputs and send its input_id', 'code': 'document_too_large',
                                     'limit_bytes': MAX_BODY})
                    return
                self._documents(parsed.path, body)
            elif parsed.path == '/api/footprint/refresh':
                if body: raise ValueError('Footprint refresh uses the configured server roots; expected an empty object')
                self._send(200,self.supervisor.footprint(refresh=True))
            elif parsed.path == '/api/sources/openalex/recheck':
                if body: raise ValueError('Recheck uses the service data root and its configured allowance; expected an empty object')
                from .coverage_runtime import recheck_openalex
                self._send(200, recheck_openalex(self.supervisor.root), headers={'Cache-Control': 'no-store'})
            elif parsed.path == '/api/sources/openalex/search':
                from .keyword_search import search
                self._send(200, search(self.supervisor.root, body), headers={'Cache-Control': 'no-store'})
            elif parsed.path == '/api/runs/import':
                if set(body) - {'server_path','name','brief'} or not isinstance(body.get('server_path'), str):
                    raise ValueError('Expected a server-side bundle path')
                path = Path(body['server_path']).expanduser().resolve()
                if not path.is_dir(): raise ValueError('Server-side bundle directory does not exist')
                existing = next((r for r in runs.load(self.supervisor.registry)
                    if r.get('bundle') and Path(r['bundle']).resolve() == path), None)
                store = self._decision_paths(existing)[1] if existing else self.supervisor.root / 'review-decisions'
                if store is not None:
                    review_history.import_history(path, store)
                from . import author_documents
                row = existing or runs.adopt_bundle(path, body.get('name',''), body.get('brief',''), self.supervisor.registry)
                skipped = author_documents.restore(path, self.supervisor.root, row['key'])
                self._send(200 if existing else 201, dict(row, documents_not_kept=skipped) if skipped else row)
            elif parsed.path == "/api/runs/compile" or (parsed.path == "/api/runs" and ('yaml' in body or 'spec' in body)):
                if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
                    self._send(415, {'error': 'Expected application/json', 'code': 'invalid_request'})
                    return
                allowed = {'yaml', 'spec'} | ({'name', 'brief'} if parsed.path == '/api/runs' else set())
                if set(body) - allowed or ('yaml' in body) == ('spec' in body):
                    raise CompileError('request', 'Supply exactly one yaml or spec declaration.')
                packet = compile_research(body['yaml']) if 'yaml' in body else compile_mapping(body['spec'])
                if parsed.path.endswith('/compile'):
                    self._send(200, packet)
                else:
                    self._send(201, self.supervisor.start_compiled(packet, str(body.get('name', '')), str(body.get('brief', ''))))
            elif re.fullmatch(r'/api/runs/[^/]+/execution/finish', parsed.path):
                self._send(200, self.supervisor.finish_execution(unquote(parsed.path.split('/')[3]), body))
            elif re.fullmatch(r'/api/runs/[^/]+/execution', parsed.path):
                self._send(200, self.supervisor.execute_scientific(unquote(parsed.path.split('/')[3]), body))
            elif re.fullmatch(r'/api/runs/[^/]+/tools/[^/]+', parsed.path):
                parts = parsed.path.split('/')
                self._send(200, self.supervisor.execute_tool(unquote(parts[3]), parts[5], body))
            elif parsed.path == "/api/runs":
                if body.get("kind") == "question":
                    started = self.supervisor.start_question(str(body.get("question", "")),
                              str(body.get("name", "")), str(body.get("brief", "")),
                              **{k: body[k] for k in ("research_state", "continue_research") if k in body})
                else:
                    started = self.supervisor.start(
                        str(body.get("name", "")), str(body.get("brief", "")),
                        body.get("argv", []), env=body.get("env"))
                self._send(201, started)
            elif parsed.path.endswith("/pause") and parsed.path.startswith("/api/runs/"):
                key = parsed.path[len("/api/runs/"):-len("/pause")]
                self._send(200, self.supervisor.pause(key))
            elif parsed.path.endswith("/unpause") and parsed.path.startswith("/api/runs/"):
                key = parsed.path[len("/api/runs/"):-len("/unpause")]
                self._send(200, self.supervisor.unpause(key))
            elif parsed.path.endswith("/rerun") and parsed.path.startswith("/api/runs/"):
                key = parsed.path[len("/api/runs/"):-len("/rerun")]
                self._send(201, self.supervisor.rerun(
                    key, str(body.get("name", "")), str(body.get("brief", ""))))
            elif re.fullmatch(r'/api/runs/[^/]+/continue-corrections', parsed.path):
                if body:
                    raise ValueError('Continuation uses the saved settings and takes no options')
                self._send(201, self.supervisor.continue_corrections(unquote(parsed.path.split('/')[3])))
            elif re.fullmatch(r'/api/runs/[^/]+/resume-finalization', parsed.path):
                if body:
                    raise ValueError('Expected an empty object to resume finalization')
                self._send(202, self.supervisor.resume_finalization(unquote(parsed.path.split('/')[3])))
            elif re.fullmatch(r'/api/runs/[^/]+/interrupt-correction', parsed.path):
                self._send(202, self.supervisor.interrupt_correction(unquote(parsed.path.split('/')[3]), body))
            elif re.fullmatch(r'/api/runs/[^/]+/resume', parsed.path):
                self._send(202, self.supervisor.resume_capacity(unquote(parsed.path.split('/')[3]), body))
            elif re.fullmatch(r'/api/runs/[^/]+/cancel', parsed.path):
                self._send(202, self.supervisor.cancel(unquote(parsed.path.split('/')[3])))
            elif re.fullmatch(r'/api/runs/[^/]+/analyses', parsed.path):
                self._analyses(parsed.path, body)
            else:
                self._send(404, {"error": "not found"})
        except review_history.ReviewConflict as error:
            self._send(409, {'error': str(error), 'code': 'review_conflict'})
        except review_history.ReviewStorageError:
            self._send(500, {'error': 'Could not read the recorded review history', 'code': 'review_storage_error'})
        except KeyError as e:
            self._send(404, {"error": f"unknown run {e}"})
        except CompileError as e:
            self._send(400, {'error': str(e), 'code': 'invalid_research_spec', 'issues': e.issues})
        except AuthError as e:
            self._send(e.status, {'error': str(e), 'code': e.code})
        except (ValueError, RuntimeError) as e:
            self._send(400, {"error": str(e)[:300]})

    def _browser_origin(self):
        if urlparse(self.path).path.startswith('/api/auth/'): return None
        origin = self.headers.get('Origin')
        allowed = {value.strip().rstrip('/') for value in os.environ.get('CANARY_ALLOWED_ORIGINS','').split(',') if value.strip()}
        return origin if origin in allowed else None

    def _cors_headers(self):
        origin = self._browser_origin()
        if origin:
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')

    def do_OPTIONS(self):  # noqa: N802
        if not self._browser_origin() or not self._local_origin():
            self._send(403, {'error':'Browser origin is not configured for this API action.'});return
        self._send(204, b'', headers={'Access-Control-Allow-Methods':'GET, POST, OPTIONS',
                                     'Access-Control-Allow-Headers':'Content-Type'})

    def _local_origin(self) -> bool:
        host = self.headers.get("Host", "")
        allowed_hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        allowed_hosts.update(value.strip() for value in os.environ.get('CANARY_ALLOWED_HOSTS','').split(',') if value.strip())
        allowed_origins = {f"http://{host}"}
        if self.server.server_port == 80:
            allowed_hosts.update({"127.0.0.1", "localhost"})
            hostname = host.removesuffix(":80")
            allowed_origins = {f"http://{hostname}", f"http://{hostname}:80"}
        origin = self.headers.get("Origin")
        return not (host not in allowed_hosts or
                (origin is not None and origin not in allowed_origins and not self._browser_origin()) or
                self.headers.get("Sec-Fetch-Site") == "cross-site" and not self._browser_origin())

    def _auth_request(self, path: str, method: str) -> None:
        # This service is owner-operated and loopback-only. Reject browser-origin
        # mutations and DNS rebinding; no cross-origin credential controls.
        if not self._local_origin():
            self._send(403, {"error": "Authentication requires the local service origin.", "code": "forbidden"})
            return
        auth = self.supervisor.auth
        try:
            if method == "GET" and path == "/api/auth/status":
                result = auth.status()
            elif method == "GET" and path == "/api/auth/usage":
                result = auth.usage()
            elif method == "GET" and re.fullmatch(r"/api/auth/login/[^/]+", path):
                result = auth.progress(unquote(path.rsplit("/", 1)[1]))
            elif method == "POST":
                if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                    raise AuthError("Authentication actions require application/json.", "invalid_request", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_BODY:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    raise AuthError("Expected a JSON object.", "invalid_request", 400) from None
                if path == "/api/auth/login":
                    if set(body) - {"method"}:
                        raise AuthError("Only method is accepted.", "invalid_request", 400)
                    result = auth.start_login(body.get("method", "browser"))
                elif path == "/api/auth/logout" and not body:
                    result = auth.logout()
                elif re.fullmatch(r"/api/auth/login/[^/]+/cancel", path) and not body:
                    result = auth.cancel(unquote(path.split("/")[-2]))
                else:
                    raise AuthError("Unknown authentication action.", "not_found", 404)
            else:
                raise AuthError("Unknown authentication action.", "not_found", 404)
            self._send(200, result, headers={"Cache-Control": "no-store"})
        except AuthError as error:
            self._send(error.status, {"error": str(error), "code": error.code},
                       headers={"Cache-Control": "no-store"})

    def _serve_log(self, key, query) -> None:
        row = runs.get(key, self.supervisor.registry)
        if row is None:
            self._send(404, {"error": f"unknown run {key}"})
            return
        try:
            tail = int(query.get("tail", ["500"])[0] or 500)
        except ValueError:
            tail = 500
        stream = query.get("stream", ["all"])[0]
        bundle = row.get("bundle", "")
        payload: dict = {"key": key, "live": False}
        if isinstance(row.get('worker'), dict):
            payload['live'] = processes.live(row['worker'])
        if row.get("status") in ("running", "paused") and row.get("container"):
            payload["live"] = self.supervisor.inspect(row["container"])["live"]
        if stream in ("all", "timeline"):
            payload["timeline"] = merged_timeline(bundle, tail)
        if stream in ("all", "console"):
            payload["console"] = console_tail(bundle, tail)
        if stream == "all":
            launcher = Path(str(bundle) + ".launcher.log")
            try:
                lines = launcher.read_text(encoding="utf-8",
                                           errors="replace").splitlines()
                payload["launcher"] = {"present": True, "lines": lines[-tail:]}
            except OSError:
                payload["launcher"] = {"present": False, "lines": []}
        self._send(200, payload)

    def _findings(self) -> dict:
        now = time.monotonic()
        cache = self.supervisor.findings_cache
        if now - cache["at"] < FINDINGS_TTL_S and cache["data"] is not None:
            return cache["data"]
        data: dict = {"issues": [], "prs": [], "error": ""}
        try:
            root = str(self.supervisor.root)
            issues = subprocess.run(
                ["gh", "issue", "list", "--state", "open", "--limit", "50",
                 "--json", "number,title,labels,updatedAt"], cwd=root,
                capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            prs = subprocess.run(
                ["gh", "pr", "list", "--state", "open", "--limit", "50",
                 "--json", "number,title,headRefName,updatedAt"], cwd=root,
                capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            if issues.returncode == 0:
                data["issues"] = json.loads(issues.stdout or "[]")
            if prs.returncode == 0:
                data["prs"] = json.loads(prs.stdout or "[]")
            if issues.returncode != 0 or prs.returncode != 0:
                data["error"] = "gh query partially failed"
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            data["error"] = f"gh unavailable: {e}"[:200]
        self.supervisor.findings_cache = {"at": now, "data": data}
        return data

    def _usage(self) -> list[dict]:
        rows = []
        for row in runs.load(self.supervisor.registry):
            usage = row.get("usage", {}) or {}
            rows.append({"key": row.get("key"), "name": row.get("name"),
                         "status": row.get("status"),
                         "model_calls": usage.get("model_calls"),
                         "tokens": usage.get("tokens")})
        return rows


def make_server(port: int = DEFAULT_PORT, registry: str | Path = runs.REGISTRY,
                root: str | Path = runs.ROOT, *, host: str = '127.0.0.1',
                dashboard_enabled: bool = True) -> ThreadingHTTPServer:
    """Loopback-bound server (port 0 picks an ephemeral port for tests)."""
    handler = type("RunsHandler", (Handler,), {})
    handler.supervisor = Supervisor(registry, root)
    handler.dashboard_enabled = dashboard_enabled
    class AuthServer(ThreadingHTTPServer):
        def server_close(self):
            handler.supervisor.execution.close()
            super().server_close()
            handler.supervisor.export_cache.close()

    server = AuthServer((host, port), handler)
    handler.supervisor.port = server.server_port
    server.daemon_threads = True
    return server


def serve(port: int = DEFAULT_PORT, registry: str | Path = runs.REGISTRY,
          root: str | Path = runs.ROOT, *, host: str = '127.0.0.1',
          dashboard_enabled: bool = True) -> None:
    """Bind loopback and serve forever. Runs outlive this process by design."""
    server = make_server(port, registry, root, host=host, dashboard_enabled=dashboard_enabled)
    server.RequestHandlerClass.supervisor.footprint(refresh=True)
    print(f"Canary serving at http://{host}:{server.server_port}/; data: {Path(root).resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
