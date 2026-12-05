"""API-owned Codex sessions: multiplex one native server, retain exact CLI fallback."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import subprocess
import threading
from threading import Timer
import time
from typing import Literal, TypedDict

from .codex_auth import AuthError
from .processes import RunCancelled, identity, stop_tree

DEFAULT_CORRECTION_SECONDS = 28_800
MAX_CORRECTION_SECONDS = 86_400
CORRECTION_STOP_GRACE_SECONDS = 5

SHARED = 'shared_codex_app_server'
LEGACY = 'codex_exec'
NativeBackend = Literal['shared_codex_app_server', 'codex_exec']
NativePhase = Literal['research', 'audit', 'correction']
FALLBACK = ('Personal Codex configuration requires --ignore-user-config, which app-server '
            'does not support. This session uses isolated codex exec.')
VERIFICATION_PROFILE = 'canary-verification'


def verification_filesystem(output_directory):
    return {':root': 'read', str(output_directory): 'write'}


def verification_cli_options(output_directory, *, network=True):
    filesystem = ', '.join(f'{json.dumps(path, ensure_ascii=False)} = "{mode}"'
                           for path, mode in verification_filesystem(output_directory).items())
    return ['-c', f'default_permissions="{VERIFICATION_PROFILE}"',
            '-c', f'permissions.{VERIFICATION_PROFILE}={{filesystem={{{filesystem}}}, network={{enabled={str(network).lower()}}}}}',
            '-c', 'approval_policy="never"']

class ScientificRole(TypedDict):
    role: NativePhase


class NativeResponseProgress(TypedDict):
    phase: NativePhase
    state: Literal['unknown', 'advanced', 'closed']
    observed_at: str


class ExecutionRequest(ScientificRole, total=False):
    round: int


class ExecutionStatus(TypedDict):
    backend: Literal['shared_codex_app_server']
    running: bool
    active_shared_sessions: int
    active_exec_sessions: int


class ExecutionFinish(TypedDict):
    cancelled: bool


class ExecutionFinished(ExecutionFinish):
    key: str


class NativeErrorFields(TypedDict):
    code: str | None
    message: str | None
    category: Literal['transient_provider_capacity', 'response_stream_interruption', 'biological_safety', 'unclassified']
    same_run_retryable: bool


class NativeError(NativeErrorFields, total=False):
    phase: NativePhase


class CapacityPause(TypedDict):
    role: str
    started_at: str
    resume_at: str
    ended_at: str | None
    resumed: bool | None
    seconds: float
    paused_seconds: float
    bound_seconds: float
    native_error: NativeError


class StreamResume(TypedDict):
    interrupted_at: str
    native_error: NativeError
    resumed: bool


class ResponseRetry(TypedDict):
    role: str
    problem: str
    rejected_at: str
    rejected_response_sha256: str
    resumed: bool


class CompletionRetry(TypedDict):
    role: str
    problem: str
    rejected_at: str
    rejected_completion_sha256: str
    resumed: bool


class CompletionCheck(TypedDict, total=False):
    file: str
    kind: Literal['receipt', 'response'] | None
    sha256: str | None
    problem: str | None
    retry: CompletionRetry


# Keep reconnect_limit readable in historical correction receipts.
CorrectionStop = Literal['deadline', 'interrupted', 'reconnect_limit']


class CorrectionStatus(TypedDict):
    round: int
    deadline_at: str
    stop_reason: CorrectionStop | None
    stream_reconnects: int


@dataclass
class Correction:
    round: int
    deadline: float
    deadline_at: str
    stop_reason: CorrectionStop | None = None
    stream_reconnects: int = 0
    sealed: bool = False
    stopped: threading.Event = field(default_factory=threading.Event)

    def status(self) -> CorrectionStatus:
        return {'round': self.round, 'deadline_at': self.deadline_at,
                'stop_reason': self.stop_reason, 'stream_reconnects': self.stream_reconnects}


class CapacityHoldFields(ScientificRole):
    round: int | None
    paused_at: str
    native_error: NativeError | None


class CapacityHold(CapacityHoldFields, total=False):
    reason: Literal['premise_audit_interrupted']
    message: str


class ExecutionCleanup(TypedDict, total=False):
    archived: bool
    error: str
    shared_server_stopped: bool
    shared_server_exited: bool


ContinuationFailure = Literal['continuation_backend_unrecorded', 'continuation_isolation_conflict',
                              'continuation_profile_mismatch', 'continuation_unavailable']


class ContinuationDiagnostic(TypedDict):
    code: ContinuationFailure
    backend: NativeBackend | None
    message: str


class ContinuationError(AuthError):
    def __init__(self, code: ContinuationFailure, backend):
        messages = {
            'continuation_backend_unrecorded': 'The original research receipt does not identify a supported native backend.',
            'continuation_isolation_conflict': 'The original shared Codex backend no longer satisfies the active isolation policy.',
            'continuation_profile_mismatch': 'Research continuation must preserve the original model, effort and workspace.',
            'continuation_unavailable': 'Canary could not reopen the original native research session.',
        }
        super().__init__(messages[code], code, 503 if code == 'continuation_unavailable' else 409)
        self.diagnostic: ContinuationDiagnostic = {
            'code': code, 'backend': backend if backend in (SHARED, LEGACY) else None, 'message': messages[code],
        }


class ExecutionReceipt(TypedDict, total=False):
    backend: NativeBackend
    fallback_reason: str | None
    cli_version: str
    thread_id: str | None
    model: str
    reasoning_effort: str
    started_at: str
    ended_at: str
    seconds: float
    exit_code: int
    timed_out: bool
    native_error: NativeError | None
    capacity_pauses: list[CapacityPause]
    capacity_hold: CapacityHold | None
    capacity_exhaustions: list[CapacityHold]
    stream_resumes: list[StreamResume]
    response_retry: ResponseRetry | None
    completion: CompletionCheck
    correction: CorrectionStatus
    research_output_note: str
    turn_usage: list[dict]
    usage: dict
    thread_usage: dict
    cleanup: ExecutionCleanup
    subagents_enabled: bool
    configuration_policy: str
    writable_output_directory: str
    startup_error: ContinuationDiagnostic
    resume_error: ContinuationDiagnostic


class CodexExecution:
    def __init__(self, auth, can_start=None):
        self.auth, self.can_start = auth, can_start
        self.lock = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self.corrections: dict[str, Correction] = {}
        self.version = None
        self.closing = False
        self.cancelled_runs: set[str] = set()

    def context(self, *, stop=None):
        return self._connection(stop=stop)[0]

    def _connection(self, *, stop=None):
        with self.lock:
            if self.closing:
                raise RuntimeError('The API-owned execution runtime is stopping')
        return self.auth.worker_connection(stop=stop)

    def status(self) -> ExecutionStatus:
        with self.lock:
            return {'backend': SHARED, 'running': bool(self.auth.proc and self.auth.proc.poll() is None),
                    'active_shared_sessions': sum(s.backend == SHARED for s in self.sessions.values()),
                    'active_exec_sessions': sum(s.backend == LEGACY for s in self.sessions.values())}

    def open(self, key, role, workspace, model, effort, shape, output, stderr, command, environment=None, *, resume_thread_id=None, expected_backend=None, resume_archived=True, replacing=None, writable_output_directory=None, network=True):
        with self.lock:
            correction = self.corrections.get(key) if role == 'correction' else None
        stop = correction.stopped if correction is not None else None
        context, generation = self._connection(stop=stop)
        executable = context['CANARY_CODEX_EXECUTABLE']
        store = context['CANARY_CODEX_CREDENTIALS_STORE']
        if (resume_thread_id or expected_backend is not None) and expected_backend not in (SHARED, LEGACY):
            raise ContinuationError('continuation_backend_unrecorded', expected_backend)
        # A recorded exec continuation already isolates itself from the personal layer.
        shared = False
        if expected_backend != LEGACY:
            config = self.auth._rpc('config/read', {'includeLayers': True, 'cwd': str(workspace)},
                                    generation=generation, stop=stop)
            # Only exec can omit the entire personal configuration layer.
            layers = config.get('layers')
            shared = isinstance(layers, list) and all(
                layer.get('disabledReason') or (isinstance(layer.get('config'), dict) and
                (layer.get('name', {}).get('type') != 'user' or
                 not (set(layer['config']) - {'cli_auth_credentials_store'})))
                for layer in layers)
            if expected_backend == SHARED and not shared:
                raise ContinuationError('continuation_isolation_conflict', expected_backend)
        with self.lock:
            if self.closing:
                raise RuntimeError('The API-owned execution runtime is stopping')
            stopped = correction is not None and correction.stop_reason is not None
            if (key in self.cancelled_runs or replacing is not None and replacing.cancelled.is_set() and not stopped or
                    self.can_start is not None and not self.can_start(key)):
                raise RunCancelled('Research was stopped before scientific execution ' + ('resumed' if replacing else 'started'))
            # A paused role's session stays registered until its resumed session replaces it,
            # so cancellation and finish always find the run's current writer.
            if key in self.sessions and self.sessions[key] is not replacing:
                raise ValueError('A scientific session is already active for this run')
            if self.version is None:
                self.version = subprocess.run([executable, '--version'], capture_output=True,
                    text=True, check=True, timeout=5).stdout.strip()
            session = Session(self, key, role, workspace, model, effort, shape, output,
                              stderr, command, shared, generation, store, environment or {}, writable_output_directory, network)
            session.correction = correction
            session.resume_thread_id = resume_thread_id
            session.resume_archived = resume_archived
            if stopped:
                session.mark_interrupted()
            self.sessions[key] = session
        return session

    @contextmanager
    def correction(self, key, round_index, seconds, *, reconnects=0):
        correction = Correction(round_index, time.monotonic() + seconds,
                                (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(),
                                stream_reconnects=reconnects)
        with self.lock:
            if key in self.corrections:
                raise ValueError('A correction is already active for this run')
            self.corrections[key] = correction
        timer = Timer(seconds, self._stop_correction, args=(key, correction, 'deadline'))
        timer.daemon = True
        timer.start()
        try:
            yield correction
        finally:
            timer.cancel()
            with self.lock:
                self.corrections.pop(key)

    def correction_status(self, key) -> CorrectionStatus | None:
        with self.lock:
            correction = self.corrections.get(key)
            return correction.status() if correction and not correction.sealed else None

    def _stop_correction(self, key, correction, reason):
        with self.lock:
            if self.corrections.get(key) is not correction or correction.sealed:
                return None
            if correction.stop_reason is None:
                correction.stop_reason = 'deadline' if time.monotonic() >= correction.deadline else reason
                correction.stopped.set()
                session = self.sessions.get(key)
                if session and session.role == 'correction':
                    session.mark_interrupted()
                    if session.exit_code is None:
                        threading.Thread(target=session.interrupt, daemon=True).start()
            return correction.status()

    def interrupt_correction(self, key, round_index) -> CorrectionStatus:
        with self.lock:
            correction = self.corrections.get(key)
        if correction and correction.round == round_index:
            status = self._stop_correction(key, correction, 'interrupted')
            if status and status['stop_reason'] == 'interrupted':
                return status
        raise ValueError('This correction round is no longer interruptible')

    def correction_reconnecting(self, correction):
        with self.lock:
            if correction.stop_reason is not None:
                return
            correction.stream_reconnects += 1

    def seal_correction(self, correction) -> CorrectionStatus:
        with self.lock:
            if correction.stop_reason is None and time.monotonic() >= correction.deadline:
                correction.stop_reason = 'deadline'
                correction.stopped.set()
            correction.sealed = True
            return correction.status()

    def capacity_pause(self, key):
        """The run's live pause for transient model capacity, or None."""
        with self.lock:
            session = self.sessions.get(key)
        return session.capacity_pause if session else None

    def response_progress(self, key) -> NativeResponseProgress | None:
        with self.lock:
            session = self.sessions.get(key)
            return session.response_progress() if session else None

    def cancel(self, key, *, remember=True):
        with self.lock:
            if remember:
                self.cancelled_runs.add(key)
            session = self.sessions.get(key)
        if session:
            session.interrupt()
        return session

    def close(self):
        with self.lock:
            self.closing = True
            sessions = list(self.sessions.values())
        for session in sessions:
            session.cancelled.set()
            session.messages.put({'method': 'canary/connectionClosed', 'params': {}})
        # The service owns this shared process, never an individual run worker.
        self.auth.shutdown()
        for session in sessions:
            if session.process is not None:
                session.interrupt()
        # Let API handlers seal their receipts before the service exits. This is
        # one bounded grace period shared by all sessions, not one wait per run.
        deadline = time.monotonic() + 5
        for session in sessions:
            session.finished.wait(timeout=max(0, deadline - time.monotonic()))
        self.auth.close()


class Session:
    def __init__(self, owner, key, role, workspace, model, effort, shape, output, stderr,
                 command, shared, generation, store, environment, writable_output_directory=None, network=True):
        self.owner, self.auth, self.key = owner, owner.auth, key
        self.role, self.workspace, self.model, self.effort = role, Path(workspace), model, effort
        self.shape, self.output, self.stderr, self.command = shape, Path(output), stderr, command
        self.backend = SHARED if shared else LEGACY
        self.generation, self.store, self.environment = generation, store, environment
        self.home = self.auth.home
        self.writable_output_directory = writable_output_directory
        self.network = network
        self.messages = queue.Queue()
        self.cancelled, self.finished = threading.Event(), threading.Event()
        self.thread_id, self.turn_id, self.process = None, None, None
        self.process_receipt = None
        self.exit_code, self.last_message = None, None
        self.cancel_at = None
        self.cleanup = {}
        self.resume_thread_id = None
        self.resume_archived = True
        self.unarchived_thread_id = None
        self.capacity_pause = None
        self.correction = None
        self.turn_may_write = False
        self._response_lock = threading.Lock()
        self._response: NativeResponseProgress | None = None
        self._response_ended = False
        self._starting_response: dict[str, tuple[NativeResponseProgress, bool]] | None = None

    def invocation(self):
        reason = None
        if self.backend == LEGACY:
            reason = 'Continuation kept the original isolated backend.' if self.resume_thread_id else FALLBACK
        return {'backend': self.backend, 'fallback_reason': reason,
                'cli_version': self.owner.version, 'subagents_enabled': False,
                'configuration_policy': 'native_clean_or_credentials_only' if self.backend == SHARED else 'ignore_user_config',
                **({'writable_output_directory': self.writable_output_directory.relative_to(self.workspace).as_posix()}
                   if self.writable_output_directory is not None else {})}

    def response_progress(self) -> NativeResponseProgress | None:
        with self._response_lock:
            if self._response_ended:
                return self._response
            if self.exit_code is not None or (self.process is not None and self.process.poll() is not None):
                return None
            return self._response

    def _observation(self, state) -> NativeResponseProgress:
        return {'phase': self.role, 'state': state, 'observed_at': datetime.now(timezone.utc).isoformat()}

    def _clear_response(self):
        with self._response_lock:
            self._response = self._starting_response = None

    def _observe_shared_response(self, turn_id, state, *, ended=False):
        if not isinstance(turn_id, str) or not turn_id:
            return
        with self._response_lock:
            if self._response is not None and self.turn_id == turn_id:
                if not self._response_ended:
                    self._response, self._response_ended = self._observation(state), ended
            elif self._starting_response is not None:
                # The reader can see notifications before start() gets the RPC reply.
                previous = self._starting_response.get(turn_id)
                if previous is None or not previous[1]:
                    self._starting_response[turn_id] = self._observation(state), ended

    def _receive(self, message):
        method, params = message.get('method'), message.get('params') or {}
        if method == 'turn/completed':
            turn = params.get('turn')
            if not isinstance(turn, dict) or not isinstance(turn.get('id'), str):
                return
            if turn['id'] == self.turn_id:
                self.turn_may_write = False
            self._observe_shared_response(turn['id'], 'closed', ended=True)
        elif method == 'error':
            error = params.get('error')
            code = error.get('codexErrorInfo') if isinstance(error, dict) else None
            if isinstance(code, dict) and isinstance(code.get('responseStreamDisconnected'), dict):
                self._observe_shared_response(params.get('turnId'), 'closed')
        elif method in ('item/agentMessage/delta', 'item/reasoning/textDelta', 'item/reasoning/summaryTextDelta'):
            # Keep the observation only. Do not copy deltas into the receipt queue.
            if isinstance(params.get('delta'), str) and params['delta']:
                self._observe_shared_response(params.get('turnId'), 'advanced')
        elif method == 'item/completed':
            item = params.get('item')
            if not isinstance(item, dict):
                return
            if item.get('type') == 'agentMessage' and isinstance(item.get('text'), str) and item['text']:
                self._observe_shared_response(params.get('turnId'), 'advanced')
        elif method == 'canary/connectionClosed':
            self._clear_response()
        retry = self.role == 'correction' and method == 'error' and params.get('willRetry')
        if 'id' in message or retry or method in ('item/completed', 'turn/completed', 'canary/connectionClosed'):
            self.messages.put(message)

    def _rpc(self, method, params, *, startup=False, timeout=None, on_dispatch=None):
        stop = self.correction.stopped if startup and self.correction is not None else None
        return self.auth._rpc(method, params, generation=self.generation, stop=stop, timeout=timeout,
                              on_dispatch=on_dispatch)

    def _turn_dispatched(self):
        # A failed pipe write can be partial. Treat the turn as a possible writer
        # only once the transport has passed its stop and generation checks.
        self.turn_may_write = True
        with self._response_lock:
            self._response = self._observation('unknown')
            self._starting_response = {}

    def _unarchive_dispatched(self):
        self.unarchived_thread_id = self.resume_thread_id

    def start(self, prompt):
        if self.cancelled.is_set():
            self.exit_code = 130
            return
        if self.backend == LEGACY:
            import os
            process = subprocess.Popen(self.command, cwd=self.workspace, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=self.stderr, text=True, start_new_session=True,
                env=dict(os.environ, CODEX_HOME=self.home, CANARY_CODEX_CREDENTIALS_STORE=self.store, **self.environment))
            self.process_receipt = {'pid': process.pid, 'identity': identity(process.pid)}
            self.process = process
            with self._response_lock:
                self._response = self._observation('unknown')
            if self.cancelled.is_set():
                self.interrupt()
                self.exit_code = process.wait()
                return
            self.process.stdin.write(prompt)
            self.process.stdin.close()
        else:
            config = {'cli_auth_credentials_store': self.store, 'model_reasoning_effort': self.effort,
                'agents.enabled': False, 'features.multi_agent': False, 'features.multi_agent_v2': False,
                'features.memories': False, 'features.plugins': False, 'features.apps': False,
                'web_search': 'disabled', 'sandbox_workspace_write.network_access': self.network,
                'shell_environment_policy.set': self.environment}
            params = {'cwd': str(self.workspace), 'model': self.model,
                'approvalPolicy': 'on-request', 'approvalsReviewer': 'auto_review',
                'sandbox': 'workspace-write', 'config': config}
            if self.writable_output_directory is not None:
                # An explicit legacy sandbox mode overrides the named profile.
                params.pop('sandbox')
                params.update(approvalPolicy='never')
                config.update(default_permissions=VERIFICATION_PROFILE, permissions={VERIFICATION_PROFILE: {
                    'filesystem': verification_filesystem(self.writable_output_directory), 'network': {'enabled': self.network}}})
            if self.resume_thread_id:
                if self.resume_archived:
                    self._rpc('thread/unarchive', {'threadId': self.resume_thread_id}, startup=True,
                              on_dispatch=self._unarchive_dispatched)
                params.update(threadId=self.resume_thread_id, excludeTurns=True)
            result = self._rpc('thread/resume' if self.resume_thread_id else 'thread/start', params, startup=True)
            thread_id = result['thread']['id']
            if self.resume_thread_id and thread_id != self.resume_thread_id:
                raise ContinuationError('continuation_unavailable', self.backend)
            self.thread_id = thread_id
            if (result.get('model') != self.model or result.get('reasoningEffort') != self.effort or
                    result.get('cwd') != str(self.workspace)):
                if self.resume_thread_id:
                    raise ContinuationError('continuation_profile_mismatch', self.backend)
                raise RuntimeError('Codex did not preserve the scientific model, effort or workspace')
            if self.writable_output_directory is not None:
                sandbox = result.get('sandbox', {})
                if (result.get('approvalPolicy') != 'never' or sandbox.get('type') != 'workspaceWrite'
                        or sandbox.get('writableRoots') != [str(self.writable_output_directory)]
                        or not sandbox.get('excludeTmpdirEnvVar') or not sandbox.get('excludeSlashTmp')
                        or sandbox.get('networkAccess') is not True):
                    raise RuntimeError('Codex did not preserve the verification output sandbox')
            with self.auth.rpc_lock:
                if self.auth.proc is not self.generation:
                    raise AuthError('The Codex execution connection was replaced.')
                self.auth.listeners[self.thread_id] = self._receive
            if self.cancelled.is_set():
                self.exit_code = 130
                return
            try:
                result = self._rpc('turn/start', {'threadId': self.thread_id, 'effort': self.effort,
                    'input': [{'type': 'text', 'text': prompt}], 'outputSchema': self.shape},
                    startup=True, on_dispatch=self._turn_dispatched)
                with self._response_lock:
                    self.turn_id = result['turn']['id']
                    early = (self._starting_response or {}).get(self.turn_id)
                    if early is not None:
                        self._response, self._response_ended = early
                    self._starting_response = None
            except Exception:
                self._clear_response()
                raise
        if self.cancelled.is_set():
            self.interrupt()

    def __iter__(self):
        if self.backend == LEGACY and self.process is not None:
            for line in self.process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    event = None
                if isinstance(event, dict):
                    method, item = event.get('type'), event.get('item')
                    ended = method in ('turn.completed', 'turn.failed')
                    if ended or (method == 'item.completed' and isinstance(item, dict) and
                                 item.get('type') in ('agent_message', 'reasoning') and
                                 isinstance(item.get('text'), str) and item['text']):
                        with self._response_lock:
                            if not self._response_ended:
                                self._response = self._observation('closed' if ended else 'advanced')
                                self._response_ended = ended
                yield line
            self.exit_code = self.process.wait()
            return
        if self.thread_id:
            yield json.dumps({'type': 'thread.started', 'thread_id': self.thread_id}) + '\n'
        while self.exit_code is None:
            grace = CORRECTION_STOP_GRACE_SECONDS if self.correction and self.correction.stopped.is_set() else 10
            if self.cancel_at and time.monotonic() - self.cancel_at > grace:
                self.exit_code = 130
                break
            try:
                message = self.messages.get(timeout=.25)
            except queue.Empty:
                continue
            method, params = message.get('method'), message.get('params', {})
            if 'id' in message and method:
                # Auto-review normally resolves approvals natively. Never leave a
                # scientific turn waiting for an unimplemented interactive client.
                self.auth._write({'id': message['id'], 'error': {
                    'code': -32601, 'message': 'Canary cannot answer this interactive Codex request'}},
                    generation=self.generation, stop=self.correction.stopped if self.correction else None)
                self.interrupt()
                yield json.dumps({'type': 'error', 'message': 'Scientific session requested unsupported interaction'}) + '\n'
            elif method == 'canary/connectionClosed':
                self._clear_response()
                self.exit_code = 1
                yield json.dumps({'type': 'error', 'message': 'Shared Codex execution connection closed; no automatic rerun'}) + '\n'
            elif method == 'error' and params.get('turnId') == self.turn_id and isinstance(params.get('error'), dict):
                error = params.get('error', {})
                yield json.dumps({'type': 'error', 'message': error.get('message', ''),
                                  'codex_error_info': error.get('codexErrorInfo')}) + '\n'
            elif method == 'item/completed':
                item = params.get('item', {})
                if item.get('type') == 'agentMessage':
                    self.last_message = item.get('text')
                    item = {'type': 'agent_message', 'text': self.last_message}
                yield json.dumps({'type': 'item.completed', 'item': item}, ensure_ascii=False) + '\n'
            elif method == 'turn/completed':
                turn = params.get('turn', {})
                if turn.get('id') != self.turn_id:
                    continue
                self.turn_may_write = False
                self.exit_code = 0 if turn.get('status') == 'completed' and not self.cancelled.is_set() else 130 if self.cancelled.is_set() else 1
                if self.exit_code == 0 and self.last_message:
                    self.output.write_text(self.last_message, encoding='utf-8')
                yield json.dumps({'type': 'turn.completed' if self.exit_code == 0 else 'turn.failed',
                                  'status': turn.get('status')}) + '\n'

    def mark_interrupted(self):
        self.cancel_at = self.cancel_at or time.monotonic()
        self.cancelled.set()

    def interrupt(self):
        self.mark_interrupted()
        if self.process is not None:
            if self.process.poll() is None and self.process_receipt:
                stop_tree(self.process_receipt, grace=5)
        elif self.thread_id and self.turn_id:
            try:
                self._rpc('turn/interrupt', {'threadId': self.thread_id, 'turnId': self.turn_id},
                          timeout=CORRECTION_STOP_GRACE_SECONDS if self.correction else None)
            except AuthError:
                self.messages.put({'method': 'canary/connectionClosed', 'params': {}})

    def wait(self):
        if self.process is not None:
            self.exit_code = self.process.wait()
        return self.exit_code if self.exit_code is not None else 130 if self.cancelled.is_set() else 1

    def archive(self):
        # A stopped resume can leave the original thread open before returning its ID.
        thread_id = self.thread_id or self.unarchived_thread_id
        if self.backend == SHARED and thread_id and not self.cleanup:
            try:
                stopping = self.correction and (self.turn_may_write or self.correction.stopped.is_set())
                self._rpc('thread/archive', {'threadId': thread_id}, startup=not stopping,
                          timeout=CORRECTION_STOP_GRACE_SECONDS if stopping else None)
                cleanup = {'archived': True}
            except AuthError:
                cleanup = {'archived': False, 'error': 'Native thread archival unavailable'}
            # Archival can acknowledge a shutdown timeout. Only a matching turn
            # completion or a stopped process proves that this writer is gone.
            if self.correction and self.turn_may_write:
                signalled = self.auth.stop_generation(self.generation, grace=CORRECTION_STOP_GRACE_SECONDS)
                self.turn_may_write = False
                cleanup['shared_server_stopped' if signalled else 'shared_server_exited'] = True
            with self.auth.rpc_lock:
                if self.auth.proc is self.generation:
                    self.auth.listeners.pop(thread_id, None)
            self.cleanup = cleanup
        return self.cleanup

    def close(self):
        if self.exit_code is None:
            self.interrupt()
            self.wait()
        if not self.cleanup:
            self.archive()
        if self.process is not None:
            for stream in (self.process.stdin, self.process.stdout):
                if stream:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
        with self.owner.lock:
            if self.owner.sessions.get(self.key) is self:
                self.owner.sessions.pop(self.key)
        self.finished.set()
