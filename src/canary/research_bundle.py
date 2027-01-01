"""Versioned portable bundle storage; consumer-neutral, no destination writes."""
from __future__ import annotations

import hashlib
import json
import uuid
import sys
import datetime
import zipfile
import os
import shlex
import shutil
import subprocess
import time
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import BinaryIO, Callable, TypedDict

from . import review_history
from .research_spec import verify_compiled, digest
from .runtime_paths import resource_root
from .bundle_encoding import BundleEncoding

BUNDLE_VERSION = 1
_finalizing = False
INPUT_FILES = ('research.yaml', 'run-spec.json', 'compile-report.json')
ARTIFACT_DIRS = {'papers', 'texts', 'passages', 'download-receipts', 'download-history', 'search-responses'}


class BundleRetention(TypedDict):
    mode: str
    source_bytes_retained: bool
    verbatim_retained: bool
    limitation: str


class _ContributionOptions(TypedDict, total=False):
    part_count: int


class ContributionSize(_ContributionOptions):
    bytes: int
    limit_bytes: int
    within_limit: bool


class _BundleOptions(TypedDict, total=False):
    retention: BundleRetention
    encoding: BundleEncoding
    contribution: ContributionSize
    null_applies: bool


class ResearchBundle(_BundleOptions):
    format: str
    version: int
    id: str
    created_at: str | None
    state: str
    execution: dict
    specification: dict | None
    artifacts: list[dict]
    limitations: list[str]


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def stream_hash(stream):
    value = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        value.update(chunk)
    return value.hexdigest()


def file_hash(path):
    with Path(path).open('rb') as stream:
        return stream_hash(stream)


def initialize(workspace, packet):
    workspace = Path(workspace)
    packet = verify_compiled(packet)
    for name in INPUT_FILES:
        if (workspace / name).exists():
            raise ValueError('Research input already exists: ' + name)
    (workspace / 'research.yaml').write_text(packet['source_yaml'], encoding='utf-8')
    write_json(workspace / 'run-spec.json', packet['resolved'])
    if packet['resolved'].get('research_state') is not None:
        write_json(workspace / 'research-state.json', packet['resolved']['research_state'])
    report = {k: v for k, v in packet.items() if k not in ('source_yaml', 'resolved')}
    report['bundle_id'] = 'RB-' + uuid.uuid4().hex
    report['created_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    report['engine'] = {'python': sys.version.split()[0], 'sources': {
        name: file_hash(Path(__file__).parent / name) for name in
        ('revision_artifacts.py', 'correction_runtime.py', 'corrections.py', 'audit_validation.py', 'cited_figures.py', 'figure_equivalence.py', 'figure_reader.py', 'figure_scale.py',
         'measurement.py', 'envelope_text.py', 'study_table.py', 'conversions.py', 'claim_checks.py', 'claim_uncertainty.py', 'coverage_protocol.py', 'coverage_runtime.py', 'coverage_export.py', 'paper_metadata.py', 'source_adapters.py', 'candidate_index.py', 'citation_selection.py', 'codex_execution.py', 'codex_auth.py', 'claim_freshness.py',
         'research_spec.py', 'research_state.py', 'research_bundle.py', 'bundle_connectors.py', 'compact_bundle.py', 'bundle_encoding.py', 'export_parts.py', 'local_text.py',
         'processes.py', 'pdf_capacity.py', 'research_tools.py', 'tools_cli.py', 'runtime_paths.py', 'api_client.py', 'redact.py', 'jsonl.py', 'meta_analysis.py', 'synthesis.py')}}
    lock = resource_root() / 'uv.lock'
    report['engine']['dependency_lock_sha256'] = file_hash(lock) if lock.is_file() else None
    report['canary_revision'] = canary_revision()
    write_json(workspace / 'compile-report.json', report)
    seal(workspace, state='running')


def canary_revision() -> dict | None:
    """The commit this Canary was installed from, from its install record or the Git checkout that tracks its files,
    and whether that checkout had uncommitted changes; None when neither names a commit."""
    try:
        url = json.loads(distribution('canary').read_text('direct_url.json') or 'null')
    except PackageNotFoundError:
        url = None
    commit = ((url or {}).get('vcs_info') or {}).get('commit_id') if isinstance(url, dict) else None
    if commit:
        return {'commit': commit, 'modified': None}
    source = Path(__file__).resolve().parent
    try:
        tracked = subprocess.run(['git', '-C', str(source), 'ls-files', '--error-unmatch', Path(__file__).name],
                                 capture_output=True, text=True, timeout=10)
        if tracked.returncode:
            return None
        head = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=10)
        state = subprocess.run(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=no'],
                               capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if head.returncode or state.returncode:
        return None
    return {'commit': head.stdout.strip(), 'modified': bool(state.stdout.strip())}



def _artifact_paths(workspace):
    excluded_dirs = {'__pycache__', 'node_modules', 'venv'}
    excluded_files = {'auth.json', 'credentials.json'}
    for directory, dirs, names in os.walk(workspace, followlinks=False):
        base = Path(directory)
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and name not in excluded_dirs
                         and not (base / name).is_symlink())
        for name in sorted(names):
            path = base / name
            if (name.startswith('.') or name in excluded_files or name.endswith(('.tmp', '.pyc'))
                    or path == workspace / 'bundle.json' or path.is_symlink()
                    or (base == workspace and (name in review_history.DATABASE_FILES or name in ('review-decisions.json', 'methods-appendix.json')))):
                continue
            if path.is_file():
                yield path


def seal(workspace, *, state='finished') -> ResearchBundle:
    workspace = Path(workspace).resolve()
    with review_history.locked(workspace):
        return _seal(workspace, state)


def _seal(workspace, state):
    from . import compact_bundle
    if compact_bundle.exists(workspace):
        return compact_bundle.manifest(workspace)
    report = json.loads((workspace / 'compile-report.json').read_text(encoding='utf-8'))
    artifacts = []
    for path in _artifact_paths(workspace):
        if not path.resolve().is_relative_to(workspace):
            continue
        artifacts.append({'path': path.relative_to(workspace).as_posix(), 'bytes': path.stat().st_size,
                          'sha256': file_hash(path)})
    spec = json.loads((workspace / 'run-spec.json').read_text(encoding='utf-8'))
    run = json.loads((workspace / 'run.json').read_text(encoding='utf-8')) if (workspace / 'run.json').is_file() else {}
    result = {'format': 'canary.research-bundle', 'version': BUNDLE_VERSION,
              'id': report['bundle_id'], 'created_at': report['created_at'],
              'state': state, 'execution': {'status': run.get('status'), 'answered': run.get('answered'),
                  'audit_complete': run.get('audit_complete')}, 'specification': {'source_yaml': (workspace / 'research.yaml').read_text(encoding='utf-8'),
                  'resolved': spec, 'spec_sha256': report['spec_sha256'], 'compiler_version': report['compiler_version'],
                  'checks': report['checks'], 'engine': report['engine']},
              'artifacts': artifacts, 'null_applies': started_with_field_states(workspace),
              'limitations': ['Compiled settings do not certify scientific interpretation, source completeness or search recall.',
                             'The saved specification repeats settings; live models, discovery and engine versions can change.']}
    write_json(workspace / 'bundle.json', result)
    return result


def read(workspace) -> ResearchBundle:
    from . import compact_bundle
    if workspace and compact_bundle.exists(workspace):
        return compact_bundle.manifest(workspace)
    path = Path(workspace) / 'bundle.json' if workspace else None
    if path is None or not path.is_file():
        return {'format': 'canary.research-bundle', 'version': BUNDLE_VERSION, 'id': '', 'created_at': None, 'execution': {'status': None, 'answered': None, 'audit_complete': None}, 'state': 'legacy_unversioned',
                'specification': None, 'artifacts': [],
                'limitations': ['No compiled bundle manifest was recorded for this run. Existing research remains available.']}
    value = validate_manifest(json.loads(path.read_text(encoding='utf-8')))
    spec = value['specification']
    records = {r['path']: r for r in value['artifacts']}
    for name in INPUT_FILES:
        target = Path(workspace) / name
        if name not in records or not target.is_file() or file_hash(target) != records[name]['sha256']:
            raise ValueError('Compiled bundle input changed: ' + name)
    if spec['resolved'].get('research_state') is not None:
        state_path = Path(workspace) / 'research-state.json'
        if not state_path.is_file() or json.loads(state_path.read_text()) != spec['resolved']['research_state']:
            raise ValueError('Compiled bundle input changed: research-state.json')
    actual = json.loads((Path(workspace) / 'run-spec.json').read_text(encoding='utf-8'))
    if (digest(actual) != spec['spec_sha256'] or actual != spec['resolved'] or
            (Path(workspace) / 'research.yaml').read_text(encoding='utf-8') != spec['source_yaml']):
        raise ValueError('Bundle specification disagrees with the saved inputs')
    return value


def started_with_field_states(workspace: Path) -> bool:
    """Whether a field the run leaves null reads as not applying: true when the run started on a released investigation
    schema that records why a field has no value (`measured_not_reported`). Sealing records the answer in the bundle,
    because retention removes the schema file it is read from."""
    from .coverage_protocol import started_investigation_schema
    started = started_investigation_schema(workspace)
    return started is not None and 'measured_not_reported' in json.dumps(started)


def validate_manifest(value):
    if not isinstance(value, dict):
        raise ValueError('Bundle manifest must be an object')
    missing = ResearchBundle.__required_keys__ - value.keys()
    if missing:
        raise ValueError('Incomplete bundle manifest: ' + ', '.join(sorted(missing)))
    if value['state'] not in ('running', 'finished') or not isinstance(value['execution'], dict):
        raise ValueError('Malformed bundle state or execution record')
    if value.get('format') != 'canary.research-bundle' or value.get('version') != BUNDLE_VERSION:
        raise ValueError('Unsupported research bundle version')
    records = value.get('artifacts')
    if (not isinstance(records, list) or any(not isinstance(r, dict) or not isinstance(r.get('path'), str)
            or type(r.get('bytes')) is not int or r['bytes'] < 0 or not isinstance(r.get('sha256'), str)
            or len(r['sha256']) != 64 for r in records)
            or len({r['path'] for r in records}) != len(records)):
        raise ValueError('Malformed bundle artifact inventory')
    spec = value.get('specification')
    if not isinstance(spec, dict) or not isinstance(spec.get('resolved'), dict) or not isinstance(spec.get('source_yaml'), str) or not isinstance(spec.get('spec_sha256'), str):
        raise ValueError('Malformed bundle specification')
    return typed_options(value)


def typed_options(value: dict) -> dict:
    """The manifest without a recorded `null_applies` that is not a bool, so a malformed record is never served and
    every build reads the run as if nothing were recorded."""
    if 'null_applies' in value and not isinstance(value['null_applies'], bool):
        return {key: item for key, item in value.items() if key != 'null_applies'}
    return value


def archive(workspace: str | Path, target: str | Path | BinaryIO, *, review_store: Path | None = None,
            include: Callable[[zipfile.ZipFile], None] | None = None) -> None:
    """Write a verified research archive with the decisions held for this bundle, and whatever `include` adds that the
    service keeps beside it."""
    workspace = Path(workspace)
    with review_history.reading(workspace):
        _archive(workspace, target, review_store, include)


def _archive(workspace: Path, target: str | Path | BinaryIO, review_store: Path | None,
             include: Callable[[zipfile.ZipFile], None] | None = None) -> None:
    manifest = read(workspace)
    if manifest['state'] != 'finished':
        raise ValueError('Only a finished versioned bundle can be archived')
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_STORED) as output:
        if manifest.get('retention', {}).get('mode') == 'bundle_only':
            from .compact_bundle import CHECKSUM, INPUTS, INPUTS_CHECKSUM, evaluation_input
            output.writestr('bundle.json', json.dumps(manifest, ensure_ascii=False))
            output.write(workspace / CHECKSUM, CHECKSUM)
            if (workspace / INPUTS).is_file():
                evaluation_input(workspace, 'version')
                output.write(workspace / INPUTS, INPUTS)
                output.write(workspace / INPUTS_CHECKSUM, INPUTS_CHECKSUM)
        else:
            output.write(workspace / 'bundle.json', 'bundle.json')
        for entry in manifest['artifacts']:
            output.write(verified_artifact(workspace, entry), entry['path'])
        from . import analysis_import
        for name in analysis_import.stored_files(workspace):
            if name not in output.namelist():
                output.write(workspace / name, name)
        record = review_history.archive(workspace, output, manifest, store=review_store)
        if include is not None:
            include(output)
        if 'methods-appendix.json' not in output.namelist():
            from . import methods
            appendix = methods.with_history(methods.for_bundle(workspace, manifest, review_store),
                                            record['entries'] if record else [])
            output.writestr('methods-appendix.json', json.dumps(appendix, ensure_ascii=False))


def verified_artifact(workspace, record):
    """Verify one artifact against an already-read inventory snapshot."""
    workspace = Path(workspace).resolve()
    name = record['path']
    path = (workspace / name).resolve()
    if not path.is_relative_to(workspace) or not path.is_file():
        raise KeyError('Unknown bundle artifact')
    if file_hash(path) != record['sha256']:
        raise ValueError('Bundle artifact changed since its recorded snapshot')
    return path


def artifact(workspace, name):
    records = {r['path']: r for r in read(workspace)['artifacts']}
    if name not in records:
        raise KeyError('Unknown bundle artifact')
    return verified_artifact(workspace, records[name])


def correction_checkpoint(workspace, bundle):
    """Read the finished, hash-checked checkpoint and its unfiltered audited subject."""
    from . import audit_validation, corrections
    if bundle['state'] != 'finished' or bundle.get('retention'):
        raise ValueError('Continuation requires a finished bundle with frozen sources')
    records = {record['path']: record for record in bundle['artifacts']}

    def saved(name):
        if name not in records:
            raise ValueError('Checkpoint artifact is missing: ' + name)
        return json.loads(verified_artifact(workspace, records[name]).read_text(encoding='utf-8'))

    final = saved('payload.json')
    pending = final.get('verification', {}).get('pending_correction')
    if not pending or pending['round_limit'] == 0:
        raise ValueError('This run has no pending corrections enabled by its saved settings')
    audit_round = pending['audit_round']
    subject = saved(f'rounds/{audit_round:03d}/subject.json')
    audit = saved(f'rounds/{audit_round:03d}/audit-bound.json')
    if (audit != final['independent_audit'] or audit.get('snapshot_sha256') != audit_validation.snapshot(subject, audit=audit)
            or pending['claim_ids'] not in [list(dict.fromkeys(corrections.targets(subject, audit, every_synthesis=rule)))
                                            for rule in (False, True)]
            or pending['round_limit'] != bundle['specification']['resolved']['audit']['max_correction_rounds']):
        raise ValueError('Correction checkpoint disagrees with its saved subject, audit or settings')
    corrections.verify_final(final)
    return final, subject


def _continue_corrections(workspace, continuation, reserve, capacity_checkpoint):
    from . import correction_runtime, coverage_runtime as engine
    source = Path(continuation['workspace'])
    if file_hash(source/'bundle.json') != continuation['bundle_sha256']:
        raise ValueError('The sealed correction checkpoint changed before continuation')
    bundle = read(source)
    final, subject = correction_checkpoint(source, bundle)
    audit_round = final['verification']['pending_correction']['audit_round']
    if audit_round != continuation['audit_round']:
        raise ValueError('The staged audit round disagrees with the correction checkpoint')
    workspace.mkdir(parents=True, exist_ok=False)
    (workspace/'.run-reservation').touch(exist_ok=False)
    reserve()

    # Copy only frozen scientific inputs and the immutable round records needed for validation.
    files = {'investigation.json', 'investigation-schema.json', 'question-plan.json', 'review-protocol.json', 'selection.json',
             'reviewed-papers.json', 'coverage-map.json', 'scarcity.json', 'additional-sources.json',
             'local-corpus.json', 'references.json', 'citation-leads.json', 'study-table-editions.json',
             'search-progress.json', 'candidates.jsonl', 'audit.json', 'audit-receipt.json'}
    records = {record['path']: record for record in bundle['artifacts']}
    for name, record in records.items():
        if (name not in files and name.split('/')[0] not in ARTIFACT_DIRS
                and not (name.startswith('rounds/') and name.rsplit('/', 1)[-1] in ('subject.json', 'audit-bound.json'))):
            continue
        path = verified_artifact(source, record)
        target = workspace/name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        if file_hash(target) != record['sha256']:
            raise ValueError('Checkpoint input changed while copying: ' + name)

    spec = bundle['specification']['resolved']
    manifest = engine.read(verified_artifact(source, records['run.json']))
    for field in ('verification', 'verification_failure', 'ended_at', 'seconds', 'runtime_status', 'failure'):
        manifest.pop(field, None)
    continued_from = {'key': continuation['key'], 'audit_round': audit_round}
    now, before = engine.now(), time.monotonic()
    manifest.update(status='correcting', started_at=now, generated_at=now, continued_from=continued_from,
                    max_correction_rounds=spec['audit']['max_correction_rounds'])
    engine.write(workspace/'run.json', manifest)
    # A new workspace starts a correction session from typed inputs, with read-only source tools.
    command = shlex.join([sys.executable, '-m', 'canary.tools_cli', '--run', os.environ['RUN_KEY'],
                          '--port', os.environ['CANARY_RUNS_PORT']])
    try:
        result = correction_runtime.verify(workspace, subject, manifest, command, None, checkpoint=final,
                                           capacity_checkpoint=capacity_checkpoint)
        engine.record_verified_result(workspace, result, manifest)
        return result
    except engine.ScientificPause as error:
        manifest.update(status=engine.CAPACITY_PAUSED, capacity_hold=error.hold)
        return {'capacity_hold': error.hold}
    except Exception as error:
        manifest.update(status='cancelled' if engine.cancellation_requested() else 'failed',
                        failure=type(error).__name__ + ': ' + str(error))
        raise
    finally:
        manifest.update(ended_at=engine.now(), seconds=round(time.monotonic() - before, 3))
        engine.write(workspace/'run.json', manifest)


def run_compiled(staged, workspace, *, return_result=True):
    from . import coverage_runtime
    staged_packet = json.loads(Path(staged).read_text(encoding='utf-8'))
    packet = verify_compiled(staged_packet)
    spec = packet['resolved']
    workspace = Path(workspace)
    resuming = os.environ.get("CANARY_RESUME_CAPACITY") == "1"
    resuming_research = os.environ.get("CANARY_RESUME_RESEARCH_OUTPUT") == "1"
    reserved = resuming or resuming_research
    checkpoint = Path(staged).with_suffix(".verification-capacity.json")
    def begin():
        nonlocal reserved
        initialize(workspace, packet)
        reserved = True
    try:
        continuation = staged_packet.get('correction_checkpoint')
        if continuation and not reserved:
            result = _continue_corrections(workspace, continuation, begin, checkpoint)
        else:
            result = coverage_runtime.run(spec['question'], workspace,
                minimum_papers=spec['retrieval']['target_papers'], max_correction_rounds=spec['audit']['max_correction_rounds'],
                on_reserved=begin, capacity_checkpoint=checkpoint, resume_capacity=resuming, resume_research_output=resuming_research,
                **({k: spec[k] for k in ('research_state', 'continue_research') if k in spec}), **({'additional_sources': spec['retrieval']['additional_sources']} if spec['retrieval'].get('additional_sources') else {}),
                **({'local_text': spec['retrieval']['local_text']}
                                    if spec['retrieval']['corpus'] == 'local_text' else {}))
        if return_result:
            return result
        # The worker process only needs the committed files during bundling.
        del result
    finally:
        if reserved:
            global _finalizing
            _finalizing = True
            from . import finalization
            from .processes import RunCancelled
            progress = finalization.state(staged)
            error = sys.exc_info()[1]
            interrupted_premise_audit = (error is not None and not isinstance(error, RunCancelled)
                                         and progress and progress['phase'] == 'premise_audit_inputs')
            if progress and not interrupted_premise_audit:
                finalization.cursor('quiescing')
            cancelled = isinstance(error, RunCancelled) or coverage_runtime.cancellation_requested()
            cancelled = coverage_runtime.finish_execution(cancelled)
            if cancelled:
                manifest = coverage_runtime.read(workspace/'run.json', {})
                manifest.update(status='cancelled')
                coverage_runtime.write(workspace/'run.json', manifest)
            if cancelled or not interrupted_premise_audit:
                finish_bundle(staged, workspace, continuation=bool(staged_packet.get('correction_checkpoint')))


def finish_bundle(staged, workspace, *, continuation=False):
    from . import coverage_runtime, coverage_export, finalization
    tracking = finalization.state(staged) is not None
    manifest = coverage_runtime.read(workspace/'run.json', {})
    paused = manifest.get('status') == coverage_runtime.CAPACITY_PAUSED
    premise_interrupted = paused and (manifest.get('capacity_hold') or {}).get('reason') == 'premise_audit_interrupted'
    if tracking:
        finalization.cursor('exporting')
    exported = False
    try:
        coverage_export.export_bundle(workspace)
        exported = True
    finally:
        if tracking:
            finalization.cursor('sealing')
        if premise_interrupted:
            seal(workspace, state='running')
        else:
            from . import sealed_envelopes
            sealed_envelopes.seal_finished(workspace, envelopes=exported)
    manifest = coverage_runtime.read(workspace/'run.json', {})
    if not paused:
        Path(staged).with_suffix('.verification-capacity.json').unlink(missing_ok=True)
    pending = manifest.get('verification', {}).get('pending_correction', {})
    if (os.environ.get('CANARY_COMPACT_OUTPUT') == '1' and not paused
            and not manifest.get('verification_failure') and not pending.get('round_limit')
            and (not continuation or manifest.get('verification'))):
        from .compact_bundle import retain
        if tracking:
            finalization.cursor('retaining')
        retain(workspace)


def _packaging_round_audit(workspace, run):
    number = run.get('audit_round')
    if run.get('audit_status') == 'complete' and type(number) is int and number >= 0:
        return workspace/'rounds'/f'{number:03d}'/'audit-bound.json'
    return None


def saved_packaging_progress(staged, workspace):
    """Recognize saved packaging work without loading the research payload in the service."""
    from . import compact_bundle, corrections
    workspace = Path(workspace)
    if not staged or not Path(staged).is_file() or compact_bundle.exists(workspace):
        return None
    try:
        run = json.loads((workspace/'run.json').read_text(encoding='utf-8'))
        if (not isinstance(run, dict) or run.get('answered') is not True
                or not (workspace/'payload.json').is_file() or not (workspace/'audit.json').is_file()):
            return None
        receipt = run.get('verification')
        if receipt is None:
            # The verified payload can commit before the worker records its run summary.
            audit = _packaging_round_audit(workspace, run)
            if audit is None or not audit.is_file():
                return None
        elif (not isinstance(receipt, dict) or receipt.get('version') != corrections.VERSION
                or receipt.get('failure') or receipt.get('stopped')):
            return None
        bundle_path = workspace/'bundle.json'
        if bundle_path.is_file():
            bundle = json.loads(bundle_path.read_text(encoding='utf-8'))
            if not isinstance(bundle, dict) or bundle.get('state') != 'running':
                return None
    except (OSError, ValueError):
        return None
    return {'phase': 'exporting', 'round': None, 'audit_round': None}


def finish_saved_packaging(staged, workspace):
    """Seal the existing verified projection without resuming science or changing its outcome."""
    from . import corrections, coverage_runtime as engine
    from .research_spec import verify_recorded
    if not saved_packaging_progress(staged, workspace):
        raise ValueError('Run has no saved verified result to package')
    packet = verify_recorded(engine.read(Path(staged)))
    report = engine.read(workspace/'compile-report.json')
    if (report['spec_sha256'] != packet['spec_sha256']
            or engine.read(workspace/'run-spec.json') != packet['resolved']
            or (workspace/'research.yaml').read_text(encoding='utf-8') != packet['source_yaml']):
        raise ValueError('Saved packaging inputs differ from the original compiled specification')
    del packet, report
    payload = engine.read(workspace/'payload.json')
    verification = payload.get('verification') or {}
    audit = engine.read(workspace/'audit.json')
    run = engine.read(workspace/'run.json')
    bound = _packaging_round_audit(workspace, run) if run.get('verification') is None else None
    if (verification.get('failure') or verification.get('stopped')
            or payload.get('independent_audit') != audit or (bound is not None and engine.read(bound) != audit)):
        raise ValueError('Saved packaging payload does not match the completed audit')
    corrections.verify_final(payload)
    del payload, verification, audit, run
    finish_bundle(staged, workspace)


def resume_finalization(staged, workspace):
    from . import compact_bundle, correction_runtime, corrections, coverage_runtime as engine, finalization
    workspace = Path(workspace)
    progress = finalization.resume_origin(staged)
    finalization.cursor('recovering', progress['round'])
    if progress.get('saved_packaging'):
        return finish_saved_packaging(staged, workspace)
    if compact_bundle.exists(workspace):
        compact_bundle.retain(workspace)  # Its verified commit precedes source release.
        return
    saved = finalization.load(staged)
    phase = progress['phase']
    payload = engine.read(workspace/'payload.json', {}) if phase in finalization.BUNDLE_PHASES else {}
    if payload.get('verification', {}).get('version') and payload.get('independent_audit') == saved['audit']:
        manifest = engine.read(workspace/'run.json')
    else:
        restored, excluded = finalization.restore_sources(staged, workspace, progress)
        manifest = saved['manifest']
        if phase == 'premise_audit_inputs':
            number, audit_round = progress['round'], progress['audit_round']
            pending = correction_runtime.pending_correction_at_limit(
                manifest, audit_round, corrections.targets(saved['payload'], saved['audit']))
            state = dict(saved, phase=('audit', number + 1), reviewing_premises=True, restart_premise_audit=True,
                         pending_correction=pending, failure=None, stopped=None, restored_inputs=[],
                         audited_withdrawals=len(saved['withdrawn']), continued_from=manifest.get('continued_from'))
            path = Path(staged).with_suffix('.verification-capacity.json')
            correction_runtime.save_verification_pause(workspace, path, state, saved['payload'], saved['audit'],
                                                       saved['withdrawn'], correction_runtime.protected(workspace))
            message = 'Processing stopped during the premise audit. Its uncommitted judgments were discarded.'
            if restored or excluded:
                message += ' Restored or excluded changed paths: ' + ', '.join(sorted(set(restored + excluded)))
            hold = correction_runtime.premise_audit_interruption(number, message).hold
            ended_at = engine.now()
            seconds = (datetime.datetime.fromisoformat(ended_at) - datetime.datetime.fromisoformat(manifest['started_at'])).total_seconds()
            manifest.update(status=engine.CAPACITY_PAUSED, capacity_hold=hold, premise_audit_round=number,
                            ended_at=ended_at, seconds=seconds)
            engine.write(workspace/'run.json', manifest)
            finish_bundle(staged, workspace)
            return
        failure = None
        stopped = None
        if phase.startswith('correction_') or (phase.startswith('audit_') and progress['round'] != progress['audit_round']):
            kind = phase.split('_', 1)[0]
            failure = f"Finalization stopped during {phase.replace('_', ' ')}. Unfinished {kind} output was excluded"
            if restored:
                failure += '. Restored audited versions of ' + ', '.join(restored)
            if excluded:
                failure += '. Excluded unaudited source paths: ' + ', '.join(excluded)
            stopped = {'kind': kind, 'round': progress['round'], 'status': 'failed',
                       'audit_round': progress['audit_round'], 'changed_inputs': []}
            manifest['verification_failure'] = failure
        pending = None if failure else correction_runtime.pending_correction_at_limit(
            manifest, progress['audit_round'], corrections.targets(saved['payload'], saved['audit']))
        payload = corrections.finalize(saved['payload'], saved['audit'], saved['history'], saved['withdrawn'],
                                       failure=failure, stopped=stopped, premise_audits=saved.get('premise_audits', []),
                                       pending=pending, continued_from=manifest.get('continued_from'))
        engine.write(workspace/'audit.json', saved['audit'])
        engine.write(workspace/'audit-receipt.json', saved['history'][-1]['receipt'])
        engine.write(workspace/'claim-revisions.json', saved['history'])
    note = (f"Finalization resumed from validated audit round {progress['audit_round']} "
            f"after stopping during {phase.replace('_', ' ')}.")
    payload['caveats'] = list(dict.fromkeys([*payload.get('caveats', []), note]))
    corrections.verify_final(payload)
    engine.record_verified_result(workspace, payload, manifest)
    ended_at = engine.now()
    started = datetime.datetime.fromisoformat(manifest['started_at'])
    manifest.update(ended_at=ended_at, seconds=(datetime.datetime.fromisoformat(ended_at)-started).total_seconds())
    engine.write(workspace/'run.json', manifest)
    del saved, payload
    finish_bundle(staged, workspace)


def cancel(signum, frame):
    """Stop the worker on the service's stop signal, unless it is sealing the bundle or already writing the result of
    the cancellation it saw."""
    import signal
    from .processes import RunCancelled, is_shielded
    if _finalizing or is_shielded():
        return
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise RunCancelled('Research cancelled by the service')


if __name__ == '__main__':
    import sys
    import signal
    from .processes import finalization_marker
    signal.signal(signal.SIGTERM, cancel)
    if len(sys.argv) not in (3, 4) or (len(sys.argv) == 4 and sys.argv[3] != '--resume-finalization'):
        raise SystemExit('Usage: python -m canary.research_bundle STAGED_SPEC WORKSPACE [--resume-finalization]')
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    if len(sys.argv) == 4:
        from .processes import FINALIZATION_TIMEOUT_SECONDS
        signal.alarm(FINALIZATION_TIMEOUT_SECONDS)
        resume_finalization(sys.argv[1], sys.argv[2])
    else:
        try:
            run_compiled(sys.argv[1], sys.argv[2], return_result=False)
        finally:
            finalization_marker(sys.argv[1]).unlink(missing_ok=True)
            signal.alarm(0)



def revision(workspace, round_index, kind):
    from . import compact_bundle, revision_artifacts
    for attempt in range(2):
        try:
            if compact_bundle.exists(workspace):
                payload = compact_bundle.payload(compact_bundle.read(workspace))
            else:
                manifest = read(workspace)
                entry = next((a for a in manifest['artifacts'] if a['path'] == 'payload.json'), None)
                if entry is None and manifest['state'] != 'running':
                    raise KeyError('Scientific revision artifact not recorded')
                path = verified_artifact(workspace, entry) if entry is not None else Path(workspace)/'payload.json'
                payload = json.loads(path.read_text(encoding='utf-8'))
            return revision_artifacts.read(payload, round_index, kind)
        except (FileNotFoundError, ValueError):
            if attempt or not compact_bundle.exists(workspace):
                raise
