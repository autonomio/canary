"""API-worker orchestration of immutable audit/correction rounds."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory
import uuid

from . import audit_validation, corrections, coverage_protocol as protocol, finalization, jsonl
from .processes import shielded

# The research's coverage bookkeeping. No claim, evidence record, source or count reads it, and a correction has no
# typed field for it. A session that changes it, as the research thread a correction continues was told to keep it,
# gets the research's version back instead of failing the round.
RESTORED = ('coverage-map.json', 'review-protocol.json')


PROTECTED_FILES = ('investigation.json', 'investigation-schema.json', 'question-plan.json', 'review-protocol.json', 'selection.json',
    'reviewed-papers.json', 'references.json', 'research.yaml', 'run-spec.json', 'research-state.json',
    'citation-leads.json', 'payload.json', 'audit-input.json', 'mechanical-audit.json', 'coverage-map.json',
    'scarcity.json', 'local-corpus.json', 'research-receipt.json', 'study-table-editions.json')
PROTECTED_TREES = ('papers', 'texts', 'passages', 'download-receipts', 'rounds')
DIRECTORY, OTHER, UNREADABLE = object(), object(), object()


def export_copy(workspace, path, digest, text_hashes):
    # A reader may copy canonical text into papers/ during a session.
    return (path.parent == workspace/'papers' and isinstance(digest, str)
            and digest == text_hashes.get(workspace/'texts'/path.name.removesuffix('.export.tmp')))


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def protected(workspace):
    """Audits may read scientific inputs, never rewrite them."""
    paths = [workspace/name for name in PROTECTED_FILES]
    for name in PROTECTED_TREES:
        paths.extend(p for p in (workspace/name).rglob('*') if p.is_file())
    hashes = {p: fingerprint(p) for p in paths if p.is_file()}
    return {p: sha for p, sha in hashes.items() if not export_copy(workspace, p, sha, hashes)}


def correction_inputs(workspace, before=None):
    """Inventory inputs without following newly introduced links or ignoring unreadable entries."""
    inputs = {}
    pending = [(workspace/name, False) for name in PROTECTED_FILES]
    pending.extend((workspace/name, True) for name in PROTECTED_TREES)
    while pending:
        path, tree = pending.pop()
        try:
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                inputs[path] = DIRECTORY
                if tree:
                    pending.extend((child, True) for child in path.iterdir())
            elif stat.S_ISREG(mode):
                inputs[path] = fingerprint(path)
            elif stat.S_ISLNK(mode):
                target = os.readlink(path)
                previous = before.get(path) if before is not None else (target, None)
                inspect = isinstance(previous, tuple) and previous[0] == target
                inputs[path] = (target, fingerprint(path) if inspect and path.is_file() else None)
            else:
                inputs[path] = OTHER
        except FileNotFoundError:
            inputs.pop(path, None)
        except OSError:
            inputs[path] = UNREADABLE
    return inputs


def session_outputs(directory, role):
    suffixes = ('.json', '-schema.json', '-response.json', '-prompt.txt', '-events.jsonl',
        '-stderr.log', '-invocation.json', '-receipt.json', '-active.json', '-incomplete-output.json',
        '-rejected-response.json', '-capacity-outputs.json', '-completion.json', '-completion-schema.json',
        '-rejected-completion.json', *('-' + name for name in RESTORED))
    outputs = {directory/(role+suffix) for suffix in suffixes}
    if role == 'correction':
        outputs.update(directory.glob('correction-interrupted-*-response.json'))
        outputs.update(directory.glob('correction-interrupted-*-completion.json'))
    return outputs


def is_completion_receipt(path):
    """A final reply that only names its saved file and hash, as opposed to a full result."""
    try:
        reply = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(reply, dict) and bool({'file', 'sha256'} & set(reply))


def source_passages(workspace):
    return [row for path in (Path(workspace)/'passages').glob('*.jsonl') for row in jsonl.records(path)]


def reviewer(workspace, number):
    """Why a correction response for round number would be rejected, checked as verify() checks it, or None.

    The API's correction session uses this to return an invalid response to the same session once.
    """
    previous = Path(workspace)/'rounds'/f'{number-1:03d}'
    try:
        subject, audit = (json.loads((previous/name).read_text(encoding='utf-8')) for name in ('subject.json', 'audit-bound.json'))
    except (OSError, ValueError):
        return None  # No recorded round to check against; verify() still checks the response.
    subject['canonical_passage_ids'] = [p['id'] for p in source_passages(workspace)]
    shape = protocol.run_investigation_schema(workspace)
    return lambda response: corrections.problem(subject, audit, response, investigation=shape)


def remove_working_files(workspace, before, role, number):
    """A session's own scripts and notes in its round are neither inputs nor results: they go, so no later session reads them."""
    directory = workspace/'rounds'/f'{number:03d}'
    outputs = session_outputs(directory, role)
    # A session can replace a directory with a link. Leave it for the integrity check.
    if directory.parent.is_symlink() or directory.is_symlink():
        return
    working = [path for path in directory.rglob('*') if (path.is_symlink() or path.is_file())
               and path not in before and path not in outputs]
    if working:
        size = sum(path.lstat().st_size for path in working)
        for path in working:
            path.unlink()
        (directory/f'{role}-working-files.json').write_text(json.dumps({'removed_files': len(working), 'removed_bytes': size}))


def input_changes(workspace, before, number, *, correction=False):
    """Protected inputs rewritten, removed or added since before, as workspace paths; round number's own files are not inputs."""
    after = correction_inputs(workspace, before) if correction else protected(workspace)
    directory = workspace/'rounds'/f'{number:03d}'
    changed = {path for path, digest in before.items() if after.get(path) != digest}
    changed.update(path for path in after.keys() - before.keys()
                   if directory not in path.parents
                   and not export_copy(workspace, path, after[path], before if correction else after))
    return sorted(path.relative_to(workspace).as_posix() for path in changed)


def correction_checkpoint(workspace, backup, number, paused_inputs, *, role='correction'):
    """Keep the original bytes outside the session's workspace without holding the corpus in memory."""
    inputs = correction_inputs(workspace)
    directory = workspace/'rounds'/f'{number:03d}'
    outputs = session_outputs(directory, role)
    if paused_inputs is not None:
        outputs.update(path for path in inputs if directory in path.parents and path not in paused_inputs)
    before = {path: digest for path, digest in inputs.items() if path not in outputs
              and not (path.name.endswith('.export.tmp') and export_copy(workspace, path, digest, inputs))}
    for path, digest in before.items():
        if digest is UNREADABLE:
            raise OSError('Could not checkpoint protected input ' + path.relative_to(workspace).as_posix())
        if digest in (DIRECTORY, OTHER):
            continue
        saved = backup/path.relative_to(workspace)
        saved.parent.mkdir(parents=True, exist_ok=True)
        linked_bytes = isinstance(digest, tuple) and digest[1] is not None
        shutil.copyfile(path, saved, follow_symlinks=linked_bytes)
    return before


def restore_correction_inputs(workspace, backup, before, changed, number):
    """Repair each changed path independently and verify the restored state before publication."""
    expected = before.copy()
    pending = remaining = changed
    attempted = set()
    while pending:
        for name in pending:  # Parent paths precede their children.
            path = workspace/name
            original = before.get(path)
            temporary = None
            try:
                if any(parent.is_symlink() for parent in path.parents if workspace in parent.parents):
                    continue  # An ancestor could not be restored; do not write through it.
                is_directory = not path.is_symlink() and path.is_dir()
                if original is DIRECTORY:
                    if not is_directory:
                        path.unlink(missing_ok=True)
                        path.mkdir(parents=True)
                    continue
                if is_directory:
                    shutil.rmtree(path)
                if original is None:
                    path.unlink(missing_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
                shutil.copyfile(backup/name, temporary, follow_symlinks=False)
                # If bytes behind a link were changed, restore the original bytes at the input path.
                digest = original[1] if isinstance(original, tuple) else original
                if digest is None:
                    if not temporary.is_symlink() or os.readlink(temporary) != original[0]:
                        continue
                elif temporary.is_symlink() or fingerprint(temporary) != digest:
                    continue
                temporary.replace(path)
                if digest is not None:
                    expected[path] = digest
            except OSError:
                continue  # Check all other paths even if this one could not be restored.
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass  # The final scan will report an unremoved temporary file.
        attempted.update(pending)
        remaining = input_changes(workspace, expected, number, correction=True)
        pending = [name for name in remaining if name not in attempted]
        changed[:] = sorted(set(changed) | set(remaining))
    if remaining:
        raise OSError('Could not verify restoration of protected inputs: ' + ', '.join(remaining))
    return True


def research_records(workspace):
    """The research's bytes of each restored record, None where it left none. A link or directory there stays only protected."""
    paths = {name: workspace/name for name in RESTORED}
    return {name: path.read_bytes() if path.exists() else None for name, path in paths.items()
            if not path.is_symlink() and (path.is_file() or not path.exists())}


def _replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_bytes(data)
    temporary.replace(path)


def restore_records(workspace, records, role, number):
    """Put back each record the session rewrote, removed or added; its own file stays in its round.

    A link is replaced, never followed. A directory is left for the protected-input check to report.
    """
    restored = []
    for name, original in records.items():
        path = workspace/name
        link = path.is_symlink()
        if not link and path.exists() and not path.is_file():
            continue
        current = None if link or not path.exists() else path.read_bytes()
        if current == original and not link:
            continue
        kept = f'rounds/{number:03d}/{role}-{name}' if current is not None else None
        if kept:
            _replace(workspace/kept, current)
        if original is None:
            path.unlink()
        else:
            _replace(path, original)
        restored.append({'path': name, 'session_version': kept})
    return restored


def changed_inputs(workspace, before, role, number, records):
    """Protected inputs the session changed, once its working files are gone and research records are put back,
    and the records put back."""
    remove_working_files(workspace, before, role, number)
    restored = restore_records(workspace, records, role, number)
    return input_changes(workspace, before, number), restored


def agent_payload(payload):
    """Agent inputs carry source rows; payload.json and exports keep complete references."""
    return dict(payload, references=[protocol.agent_reference(r) for r in payload.get('references', [])])


def pending_correction_at_limit(manifest, audit_round, claim_ids):
    first_round = (manifest.get('continued_from') or {}).get('audit_round', 0)
    limit = manifest['max_correction_rounds']
    if claim_ids and audit_round == first_round + limit:
        return {'round_limit': limit, 'audit_round': audit_round, 'claim_ids': list(dict.fromkeys(claim_ids))}
    return None


def save_verification_pause(workspace, path, state, subject, audit, withdrawn, before):
    from . import coverage_runtime as engine
    final = corrections.finalize(subject, audit, state['history'], withdrawn, premise_audits=state['premise_audits'])
    if continuation := state.get('continued_from'):
        final['verification']['continued_from'] = continuation
    final['verification_progress'] = dict(zip(('phase', 'round'), state['phase'], strict=True))
    payload_path = workspace/'payload.json'
    engine.write(payload_path, final)
    before[payload_path] = fingerprint(payload_path)
    engine.write(path, dict(state, inputs={p.relative_to(workspace).as_posix(): digest for p, digest in before.items()}))


def premise_audit_interruption(number, message):
    from . import coverage_runtime as engine
    hold = {'role': 'audit', 'round': number, 'paused_at': engine.now(), 'native_error': None,
            'reason': 'premise_audit_interrupted', 'message': message}
    pause = engine.ScientificPause({'capacity_hold': hold}, message)
    if staged := os.environ.get('CANARY_RUN_SPEC'):
        engine.write(Path(staged).with_suffix('.native-capacity.json'), pause.receipt)
    return pause


def verify(workspace, payload, manifest, command, executable, *, checkpoint=None,
           capacity_checkpoint=None, resume_capacity=False):
    from . import coverage_runtime as engine
    workspace = Path(workspace)
    records = research_records(workspace)
    investigation_shape = protocol.run_investigation_schema(workspace)
    continuation = manifest.get('continued_from')
    first_round = continuation['audit_round'] if continuation else 0
    limit = manifest['max_correction_rounds']
    pending = None
    premise_audits = []
    reviewing_premises = False
    saved_capacity = engine.read(capacity_checkpoint) if resume_capacity else None
    if resume_capacity and not saved_capacity:
        raise ValueError('The saved verification checkpoint is unavailable')
    if saved_capacity:
        phase = tuple(saved_capacity['phase'])
        payload, audit, history, withdrawn = (saved_capacity[k] for k in ('payload', 'audit', 'history', 'withdrawn'))
        original = history[0]['source_json'].encode('utf-8')
        saved_inputs = {workspace/name: digest for name, digest in saved_capacity['inputs'].items()}
        restored_records = saved_capacity['restored_inputs']
        audited_withdrawals = saved_capacity['audited_withdrawals']
        premise_audits = saved_capacity.get('premise_audits', [])
        reviewing_premises = saved_capacity.get('reviewing_premises', False)
        if reviewing_premises:
            pending = saved_capacity['pending_correction']
    elif checkpoint is not None:
        phase, saved_inputs, restored_records = ('correction', first_round + 1), None, []
        original = (workspace/'investigation.json').read_bytes()
        history = list(checkpoint['claim_revisions'])
        withdrawn = [r for r in checkpoint['withheld_claims'] if r['status'] == 'withdrawn']
        audited_withdrawals = len(withdrawn)
        audit = checkpoint['independent_audit']
        premise_audits = checkpoint['verification'].get('premise_audits', [])
        finalization.commit_audit(first_round, payload, audit, history, withdrawn, manifest, premise_audits=premise_audits)
    else:
        phase, saved_inputs, restored_records = ('audit', 0), None, []
        history, withdrawn = [], []
        audited_withdrawals = 0
        audit = {'claim_checks': [], 'findings': [], 'audit_complete': False}
        original = (workspace / 'investigation.json').read_bytes()
        directory = workspace / 'rounds' / '000'
        engine.immutable_bytes(directory / 'investigation.json', original)
        engine.immutable_bytes(directory / 'subject.json', (json.dumps(payload, ensure_ascii=False, indent=2)+'\n').encode())
        history.append({'round': 0, 'kind': 'research', 'investigation': json.loads(original),
                        'source_json': original.decode('utf-8'), 'payload': payload})
    def publish(phase, round_index):
        from .revision_artifacts import inventory
        engine.write(workspace/'payload.json', dict(payload, claim_revisions=history,
            history_manifest=inventory(history), verification_progress={'phase': phase, 'round': round_index},
            research_status='candidate_research_pending_audit'))
    manifest.setdefault('research_finished_at', engine.now())
    failure = saved_capacity.get('failure') if reviewing_premises else None
    stopped = saved_capacity.get('stopped') if reviewing_premises else None
    before = None
    changed, checked = [], True  # protected inputs the current session changed; checked once it has ended
    inputs_restored = False
    attempt, receipt = None, {}
    restarting_premise_audit = saved_capacity and saved_capacity.get('restart_premise_audit')
    resume_phase = phase if saved_capacity and not restarting_premise_audit else None

    def audited_state():
        completed = next((entry for entry in reversed(history)
            if entry['kind'] == 'audit' and 'audit' in entry), None)
        if completed is None:
            return payload, audit, []
        subject = next(entry['payload'] for entry in reversed(history)
            if entry['kind'] != 'audit' and entry['round'] == completed['round'])
        return subject, completed['audit'], withdrawn[:audited_withdrawals]

    def execute_protected(role, number, session, paused_inputs):
        nonlocal changed, checked, attempt, receipt, inputs_restored
        with TemporaryDirectory(prefix='canary-verification-') as backup_name:
            backup = Path(backup_name)
            correction_before = correction_checkpoint(workspace, backup, number, paused_inputs, role=role)
            paused = False
            try:
                attempt, receipt = session()
                return attempt, receipt
            except engine.CapacityExhausted:
                paused = True
                raise
            finally:
                try:
                    engine.check_cancelled()
                    engine.wait_for_tools(os.environ.get('RUN_KEY'))
                finally:
                    changed = input_changes(workspace, correction_before, number, correction=True)
                    checked = True
                    try:
                        if not paused or changed:
                            remove_working_files(workspace, correction_before, role, number)
                        if 'rounds' not in changed and f'rounds/{number:03d}' not in changed:
                            restored = restore_records(workspace, records, role, number)
                            restored_records.extend(restored)
                            restored_paths = {record['path'] for record in restored}
                            if role == 'correction':
                                changed = [path for path in changed if path not in restored_paths]
                    finally:
                        if changed:
                            inputs_restored = restore_correction_inputs(workspace, backup, correction_before, changed, number)

    def pause(phase, *, restart=False):
        state = {'phase': phase, 'payload': payload, 'audit': audit, 'history': history, 'withdrawn': withdrawn,
                 'restored_inputs': restored_records, 'audited_withdrawals': audited_withdrawals,
                 'premise_audits': premise_audits, 'continued_from': continuation}
        if reviewing_premises:
            state.update(reviewing_premises=True, pending_correction=pending, failure=failure, stopped=stopped,
                         restart_premise_audit=restart)
        subject, admitted_audit, prior_withdrawals = audited_state()
        save_verification_pause(workspace, capacity_checkpoint, state, subject, admitted_audit, prior_withdrawals,
                                protected(workspace) if restart else before)

    def execute(role, number, model, effort, prompt, shape):
        nonlocal phase, before, changed, checked, attempt, receipt, restored_records, resume_phase, inputs_restored
        resumed = resume_phase == (role, number)
        phase, changed, checked, attempt, receipt = (role, number), [], False, None, {}
        inputs_restored = False
        before = saved_inputs if resumed else protected(workspace)
        if resumed:
            resume_phase = None
            if input_changes(workspace, before, number):
                raise ValueError('Protected scientific inputs changed while the phase was paused')
        else:
            restored_records = []
            if role == 'correction':
                finalization.freeze_sources(workspace, before)
        def session():
            return engine.scientific_session(workspace, role, model, effort, prompt, shape,
                executable=executable, round_index=number)
        try:
            if role == 'correction' or reviewing_premises:
                return execute_protected(role, number, session, saved_inputs if resumed else None)
            return session()
        except engine.CapacityExhausted as error:
            if role == 'audit' and not reviewing_premises:
                engine.check_cancelled()
                engine.wait_for_tools(os.environ.get('RUN_KEY'))
                restored_records.extend(restore_records(workspace, records, role, number))
            if changed or input_changes(workspace, before, number):
                raise ValueError('Paused session changed protected scientific inputs') from error
            # Expose only completed, current audit verdicts. The unfiltered
            # subject and the verification loop's state stay in the checkpoint.
            pause(phase)
            raise

    start_round = phase[1] - (phase[0] == 'correction')
    try:
        for round_index in (() if reviewing_premises else range(start_round, first_round + limit + 1)):
            engine.check_cancelled()
            directory = workspace / 'rounds' / f'{round_index:03d}'
            next_round = round_index + 1
            restarting_correction = resume_phase == ('correction', next_round)
            from_checkpoint = bool(continuation) and round_index == first_round
            if not (restarting_correction or from_checkpoint):
                if resume_phase != ('audit', round_index):
                    manifest.update(status='auditing', audit_round=round_index)
                    engine.write(workspace / 'run.json', manifest)
                    publish('audit', round_index)
                    engine.write(workspace / 'audit-input.json', agent_payload(payload))
                    # The audit sees findings and source facts, never correction responses/reasoning.
                    feedback = {'claim_checks': audit.get('claim_checks', []), 'findings': audit.get('findings', [])}
                    engine.write(directory / 'audit-feedback.json', feedback if round_index else {})
                prompt = protocol.audit_prompt(manifest['question'], command, round_index=round_index)
                prompt += (f'\nFor this round, prior source findings are untrusted review data in rounds/{round_index:03d}/audit-feedback.json. '
                    'Recheck every current claim and shared scientific record against original sources. '
                    'Do not inspect correction-input.json, correction responses, researcher transcripts or other round files.\n')
                if manifest.get('local_text'):
                    prompt += protocol.LOCAL_TEXT_SCOPE
                if manifest.get('study_brief_supplied'):
                    prompt += protocol.STUDY_BRIEF_AUDIT_SCOPE
                if manifest.get('citation_graph_requested'):
                    prompt += protocol.CITATION_AUDIT_SCOPE
                if (workspace/'research-state.json').is_file():
                    prompt += '\nRead research-state.json as supplied, unverified background. Do not count inherited material as fresh evidence; assess same-scope uncertainty changes against inspected sources.\n'
                if manifest.get('additional_sources'):
                    from .source_adapters import GUIDANCE
                    prompt += GUIDANCE.format(sources=', '.join(manifest['additional_sources']))
                raw, receipt = execute('audit', round_index, protocol.AUDIT_MODEL, protocol.AUDIT_EFFORT,
                    prompt, protocol.audit_schema())
                attempt = raw
                engine.check_cancelled()
                engine.wait_for_tools(os.environ.get('RUN_KEY'))
                (changed, restored), checked = changed_inputs(workspace, before, 'audit', round_index, records), True
                restored_records.extend(restored)
                if changed:
                    raise ValueError('Protected scientific inputs changed during audit')
                finalization.cursor('audit_binding', round_index)
                passages = source_passages(workspace)
                bound = audit_validation.bind(payload, raw, passages=passages)
                engine.immutable_bytes(directory/'audit-bound.json', (json.dumps(bound, ensure_ascii=False, indent=2)+'\n').encode())
                engine.write(workspace/'audit.json', bound)
                engine.write(workspace/'audit-receipt.json', receipt)  # Current projection; immutable original lives in its round.
                used = {p for c in bound.get('claim_checks', []) for p in c.get('passage_ids', [])}
                used.update(p for e in bound.get('evidence_checks', []) for p in e.get('passage_ids', []))
                used.update(p for f in bound.get('findings', []) for p in f.get('passage_ids', []))
                used.update(p for r in payload.get('study_results', []) for f in r.get('fields', {}).values() if f for p in f.get('passage_ids', []))
                history.append({'round': round_index, 'kind': 'audit', 'raw_audit': raw, 'audit': bound,
                    'context_passages': [p for p in passages if p['id'] in used], 'receipt': receipt,
                    **({'restored_inputs': restored_records} if restored_records else {})})
                audit = bound
                premise_audits = []
                audited_withdrawals = len(withdrawn)
                finalization.commit_audit(round_index, payload, audit, history, withdrawn, manifest)
            else:
                passages = source_passages(workspace)
            correction_input_path = workspace/'rounds'/f'{next_round:03d}'/'correction-input.json'
            if not restarting_correction:
                flagged = corrections.targets(payload, audit)
                if not flagged:
                    break
                pending = pending_correction_at_limit(manifest, round_index, flagged)
                if pending:
                    break
                manifest.update(status='correcting', correction_round=next_round)
                engine.write(workspace/'run.json', manifest)
                publish('correction', next_round)
                correction_input = {'question': manifest['question'], 'claim_ids': flagged, 'payload': agent_payload(payload),
                    'claim_checks': audit['claim_checks'], 'findings': audit.get('findings', []),
                    'claim_review_checks': payload.get('claim_review_checks', [])}
                engine.write(correction_input_path, correction_input)
            else:
                flagged = engine.read(correction_input_path)['claim_ids']
            response, receipt = execute('correction', next_round, protocol.RESEARCH_MODEL, protocol.RESEARCH_EFFORT,
                protocol.correction_prompt(manifest['question'], command, next_round, from_checkpoint=from_checkpoint),
                corrections.schema(len(flagged), investigation=investigation_shape))
            if changed:
                raise ValueError('Protected scientific inputs changed during correction')
            finalization.cursor('correction_binding', next_round)
            proposed, removed = corrections.apply(dict(payload, canonical_passage_ids=[p['id'] for p in passages]), audit, response,
                                                  investigation=investigation_shape)
            # Preserve the submitted response and give the first continuation audit the omitted checkpoint prose.
            subject, carryover = (corrections.carry_checkpoint_summary(proposed, history, first_round,
                                                                      premise_audits=premise_audits)
                                  if from_checkpoint else (proposed, {}))
            corrected = engine.bind_payload(workspace, investigation=subject, record_edition=True)
            history.append({'round': next_round, 'kind': 'correction', 'responses': response['responses'],
                'investigation': proposed, 'payload': corrected, 'receipt': receipt,
                **({'summary_carryover': carryover} if carryover else {}),
                **({'restored_inputs': restored_records} if restored_records else {})})
            engine.immutable_bytes(workspace/'rounds'/f'{next_round:03d}'/'subject.json',
                (json.dumps(corrected, ensure_ascii=False, indent=2)+'\n').encode())
            # Until a correction is wholly applied, payload stays the one the last audit checked.
            payload = corrected
            withdrawn.extend(removed)
    except engine.CapacityExhausted:
        raise
    except Exception as error:
        failure = type(error).__name__ + ': ' + str(error)
        manifest['verification_failure'] = failure
        engine.write(workspace/'run.json', manifest)
        kind, number = phase
        # Leave no candidate silently accepted after a partial/failing correction.
        restored = kind == 'audit' and (workspace/'investigation.json').read_bytes() != original
        if restored:
            engine.immutable_bytes(workspace/'investigation-unexpected-change.json', (workspace/'investigation.json').read_bytes())
            (workspace/'investigation.json').write_bytes(original)
        if not checked:  # The session stopped before Canary checked what it changed.
            try:
                restored_records = restore_records(workspace, records, kind, number)
            except OSError:
                pass  # A record Canary cannot put back stays a changed input.
            changed = input_changes(workspace, before, number)
        status = 'cancelled' if isinstance(error, engine.RunCancelled) or engine.cancellation_requested() else 'failed'
        # Active claims can only be those the last completed audit passed, unchanged since, with its inputs intact.
        stopped = {'kind': kind, 'round': number, 'status': status,
                   'audit_round': next((r['round'] for r in reversed(history) if r['kind'] == 'audit'), None),
                   'changed_inputs': [p for p in changed if not (restored and p == 'investigation.json')],
                   **({'inputs_restored': True} if inputs_restored else {})}
        if not any(r['kind'] == kind and r['round'] == number for r in history):
            directory = workspace/'rounds'/f'{number:03d}'
            try:
                # The accepted response, else a full-result final reply, else the saved result; a bare
                # completion receipt stays in the role receipt instead of replacing the saved work.
                response_path = next((path for path in (directory/(kind+'-response.json'), directory/(kind+'-completion.json'))
                                      if path.is_file() and not is_completion_receipt(path)), directory/(kind+'.json'))
                response_text = None if response_path.is_symlink() else response_path.read_text(encoding='utf-8')
            except (OSError, UnicodeError):
                response_text = None
            receipt_path = directory/(kind+'-receipt.json')
            try:
                saved_receipt = receipt if receipt_path.is_symlink() else engine.read(receipt_path, receipt)
            except (OSError, ValueError):
                saved_receipt = receipt
            history.append({'round': number, 'kind': kind, 'status': status,
                'failure': failure, 'claim_ids': [c['id'] for c in payload.get('claims', [])],
                'receipt': saved_receipt, 'response_text': response_text,
                'raw_audit' if kind == 'audit' else 'response': attempt,
                **({'restored_inputs': restored_records} if restored_records else {})})
        if ((continuation and kind == 'audit')
                or (saved_capacity and phase == tuple(saved_capacity['phase'])
                    and (inputs_restored or not stopped['changed_inputs']))):
            # Keep the last audited subject. The interrupted proposal is still in the round history.
            payload, audit, withdrawn = audited_state()
        if isinstance(error, engine.RunCancelled) or engine.cancellation_requested():
            with shielded():
                final = corrections.finalize(payload, audit, history, withdrawn, failure=failure, stopped=stopped,
                                             premise_audits=premise_audits)
                if continuation:
                    final['verification']['continued_from'] = continuation
                engine.write(workspace/'payload.json', final)
            raise
    # Review only claims that would otherwise be excluded solely because a premise is unavailable.
    # A rejected dependent can expose the next set of premises to review.
    number = phase[1] if reviewing_premises else first_round + limit + 1
    if restarting_premise_audit:
        previous = number - 1
        directory = workspace/'rounds'/f'{previous:03d}'
        # A detached session can finish writing its own logs after the worker's connection was lost.
        outputs = session_outputs(directory, 'audit')
        working = directory/'audit-work'
        trusted = {p: digest for p, digest in saved_inputs.items() if p not in outputs and working not in p.parents}
        if input_changes(workspace, trusted, previous):
            raise ValueError('Protected scientific inputs changed while the premise audit was paused')
    reviewing_premises = True
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    blocked = failure and stopped and stopped['changed_inputs'] and not stopped.get('inputs_restored')
    while not blocked:
        available, _, _, questions = corrections.claim_projection(payload, checks, set(corrections.targets(payload, audit)),
            audit=audit, premise_audits=premise_audits, close=False)
        if not questions:
            break
        directory = workspace/'rounds'/f'{number:03d}'
        if resume_phase != ('audit', number):
            manifest.update(status='auditing', premise_audit_round=number)
            engine.write(workspace/'run.json', manifest)
            request = {'excluded_premises': questions, 'available_claim_ids': sorted(available),
                       'payload': agent_payload(payload)}
            engine.write(directory/'premise-audit-input.json', request)
            finalization.freeze_sources(workspace, protected(workspace))
        prompt = protocol.premise_audit_prompt(manifest['question'], command, number)
        finalization.cursor('premise_audit_inputs', number)
        error = None
        try:
            raw, receipt = execute('audit', number, protocol.AUDIT_MODEL, protocol.AUDIT_EFFORT,
                                   prompt, protocol.premise_audit_schema())
        except engine.CapacityExhausted:
            raise
        except Exception as exc:
            error = exc
        cancelled = isinstance(error, engine.RunCancelled) or engine.cancellation_requested()
        audited_round = next((r['round'] for r in reversed(history) if 'audit' in r), None)
        if changed and not inputs_restored:
            raise RuntimeError('Premise audit inputs could not be restored') from error
        if changed or cancelled:
            failure = ('Premise audit discarded because protected scientific inputs changed: ' + corrections.listed(changed)
                       if changed else 'Premise audit cancelled before its judgments were accepted')
            stopped = {'kind': 'audit', 'round': number, 'status': 'cancelled' if cancelled else 'failed',
                       'changed_inputs': changed, 'audit_round': audited_round,
                       **({'inputs_restored': True} if inputs_restored else {})}
            manifest.update(verification_failure=failure)
            if not cancelled:
                break
            with shielded():
                final = corrections.finalize(payload, audit, history, withdrawn, failure=failure, stopped=stopped,
                                             premise_audits=premise_audits)
                if continuation:
                    final['verification']['continued_from'] = continuation
                engine.write(workspace/'payload.json', final)
            raise engine.RunCancelled(failure) from error
        if error or not isinstance(raw, dict):
            problem = type(error).__name__ + ': ' + str(error) if error else 'No structured premise audit reply was received'
            pause(('audit', number + 1), restart=True)
            raise premise_audit_interruption(number, problem) from error
        verdicts, unbound = audit_validation.bind_premise_checks(
            payload, audit, questions, raw, passages=source_passages(workspace))
        premise_audits.append({'round': number, 'checks': verdicts, 'receipt': receipt,
                              **({'pending_checks': unbound} if unbound else {})})
        if not failure and audited_round is not None:
            finalization.commit_audit(audited_round, payload, audit, history, withdrawn, manifest,
                                      premise_audits=premise_audits)
        if unbound:
            pause(('audit', number + 1), restart=True)
            raise premise_audit_interruption(number, 'The reply omitted or failed validation for one or more premise checks.')
        number += 1
    manifest.pop('premise_audit_round', None)
    if not failure:
        finalization.cursor('claim_projection', phase[1])
    final = corrections.finalize(payload, audit, history, withdrawn, failure=failure, stopped=stopped,
                                 premise_audits=premise_audits)
    if pending is not None:
        final['verification']['pending_correction'] = pending
    if continuation:
        final['verification']['continued_from'] = continuation
    engine.write(workspace/'payload.json', final)
    engine.write(workspace/'claim-revisions.json', history)
    manifest['verification'] = {k: v for k, v in final['verification'].items() if k != 'audit_basis'}
    return final
