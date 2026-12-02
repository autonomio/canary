"""Durable inputs and cursor for the detached question worker's finalization."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

from .processes import finalization_marker

BUNDLE_PHASES = ('quiescing', 'exporting', 'sealing', 'retaining')


def cursor(phase, round_index=None):
    staged = os.environ.get('CANARY_RUN_SPEC')
    if staged:
        from .coverage_runtime import write
        write(finalization_marker(staged), {'phase': phase, 'round': round_index})


def _checkpoints(staged):
    staged = Path(staged)
    return sorted(staged.parent.glob(staged.stem + '.audit-checkpoint-*.json'),
                  key=lambda p: int(p.stem.rsplit('-', 1)[1]), reverse=True)


def state(staged):
    if not staged:
        return None
    try:
        progress = json.loads(finalization_marker(staged).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None  # Older workers wrote an empty marker.
    saved = _checkpoints(staged)
    return dict(progress, audit_round=int(saved[0].stem.rsplit('-', 1)[1]) if saved else None)


def commit_audit(round_index, payload, audit, history, withdrawn, manifest):
    staged = os.environ.get('CANARY_RUN_SPEC')
    if staged:
        from .coverage_runtime import write
        path = Path(staged).with_suffix(f'.audit-checkpoint-{round_index}.json')
        write(path, {'payload': payload, 'audit': audit, 'history': history,
                     'withdrawn': withdrawn, 'manifest': manifest})
        for previous in _checkpoints(staged)[1:]:
            previous.unlink(missing_ok=True)


def _sources(staged):
    return Path(staged).with_suffix('.finalization-sources')


def freeze_sources(workspace, protected_paths):
    """Preserve the audited inputs before another scientific session can write."""
    staged = os.environ.get('CANARY_RUN_SPEC')
    if not staged or _sources(staged).is_dir():
        return
    target = _sources(staged)
    temporary = target.with_suffix('.finalization-sources.tmp')
    # protected() intentionally omits an exported paper alias if it matches its
    # text. Recovery still needs its original bytes when a later session edits it.
    papers = (path for path in (workspace / 'papers').rglob('*') if path.is_file())
    for path in dict.fromkeys((*protected_paths, *papers, workspace / 'compile-report.json')):
        relative = path.relative_to(workspace)
        if relative.parts[0] == 'rounds' or relative.name in ('payload.json', 'audit-input.json'):
            continue  # The checkpoint holds the audited payload and round history.
        copy = temporary / relative
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, copy)
    temporary.replace(target)


def restore_sources(staged, workspace, progress):
    from .coverage_runtime import write
    from .research_bundle import file_hash
    saved = _sources(staged)
    replacements = {}
    for path in sorted(saved.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(saved)
        target = workspace / relative
        if not target.parent.resolve().is_relative_to(workspace.resolve()):
            raise ValueError(f'Cannot restore audited source outside the workspace: {relative}')
        if target.is_file() and not target.is_symlink() and file_hash(target) == file_hash(path):
            continue
        replacements[relative.as_posix()] = (path, target)
    restored = sorted(set(progress.get('restored_inputs', [])) | replacements.keys())
    if replacements:
        # Keep the exclusion record even if another deadline interrupts restoration.
        write(_resume_path(staged), dict(progress, restored_inputs=restored))
        for source, target in replacements.values():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + '.finalization.tmp')
            shutil.copyfile(source, temporary)
            temporary.replace(target)
    return restored


def load(staged):
    return json.loads(_checkpoints(staged)[0].read_text(encoding='utf-8'))


def _resume_path(staged):
    return Path(staged).with_suffix('.resume-finalization.json')


def remember_resume(staged, progress):
    from .coverage_runtime import write
    path = _resume_path(staged)
    if not path.exists():
        write(path, progress)


def resume_origin(staged):
    return json.loads(_resume_path(staged).read_text(encoding='utf-8'))


def clear(staged):
    finalization_marker(staged).unlink(missing_ok=True)
    _resume_path(staged).unlink(missing_ok=True)
    for path in _checkpoints(staged):
        path.unlink(missing_ok=True)
    for path in (_sources(staged), _sources(staged).with_suffix('.finalization-sources.tmp')):
        if path.is_dir():
            shutil.rmtree(path)
