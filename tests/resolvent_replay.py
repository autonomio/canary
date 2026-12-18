"""Replay every contribution the suite builds through Resolvent's validator at the revision Canary pins.

Set CANARY_RESOLVENT_CHECKOUT to a Resolvent checkout at `sealed_envelopes.RESOLVENT_REVISION`. Every value the
exporter, the edition builder or the compact encoder returns during the run is recorded, whatever its shape, with the
test that built it, and at the end of the session each distinct one goes through
`scripts/check_resolvent_contribution.py`; a refusal fails the run. A test
marked `resolvent_refuses` builds invalid contributions on purpose and is left out. Without a checkout the replay is
skipped, unless CANARY_RESOLVENT_REQUIRED is set, as in CI, where it fails the run.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

CHECKOUT = 'CANARY_RESOLVENT_CHECKOUT'
FOLDER = 'CANARY_RESOLVENT_REPLAY'
REQUIRED = 'CANARY_RESOLVENT_REQUIRED'
MARK = 'resolvent_refuses'
current: dict[str, object] = {'test': None, 'skip': False}


def _record(document: object) -> None:
    folder = os.environ.get(FOLDER)
    if not folder or current['skip']:
        return
    try:
        body = json.dumps(document, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        row = {'test': current['test'], 'unwritable': f'{type(error).__name__}: {error}'}
        body = json.dumps(row, sort_keys=True)
    else:
        row = {'test': current['test'], 'document': document}
    path = Path(folder) / f'{hashlib.sha256(body.encode()).hexdigest()}.json'
    if not path.exists():
        path.write_text(json.dumps(row, ensure_ascii=False), encoding='utf-8')


def _recording(function: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = function(*args, **kwargs)
        _record(result)
        return result
    return wrapper


def pytest_configure(config: pytest.Config) -> None:
    """Register the marker and, with a checkout, record what the exporter, the edition builder and the compact
    encoder return, in a folder the controller makes and its workers share."""
    config.addinivalue_line('markers', f'{MARK}: builds contributions Resolvent must refuse; left out of the replay')
    if not os.environ.get(CHECKOUT):
        return
    if not hasattr(config, 'workerinput'):
        os.environ[FOLDER] = tempfile.mkdtemp(prefix='canary-resolvent-replay-')
    from canary import bundle_connectors, sealed_envelopes
    bundle_connectors.resolvent = _recording(bundle_connectors.resolvent)
    bundle_connectors.EXPORTERS['resolvent'] = bundle_connectors.resolvent
    sealed_envelopes.embed = _recording(sealed_envelopes.embed)
    bundle_connectors.compact = _recording(bundle_connectors.compact)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Name the test before any of its fixtures run, so a contribution a fixture builds is reported with the first test
    that needed it."""
    current.update(test=item.nodeid, skip=item.get_closest_marker(MARK) is not None)


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    """Forget the test once its fixtures are torn down."""
    current.update(test=None, skip=False)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Check every recorded contribution with Resolvent's validator and fail the run on a refusal, a contribution that
    could not be written, a missing verdict or a validator that did not run."""
    config = session.config
    if hasattr(config, 'workerinput'):
        return
    reporter = config.pluginmanager.get_plugin('terminalreporter')

    def say(line: str) -> None:
        if reporter is not None:
            reporter.write_line(line)

    checkout = os.environ.get(CHECKOUT)
    if not checkout:
        if os.environ.get(REQUIRED):
            say(f'Resolvent replay: {REQUIRED} is set but {CHECKOUT} is not; no contribution was checked.')
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return
    from scripts.check_resolvent_contribution import check
    folder = Path(os.environ[FOLDER])
    try:
        built, refused = {}, {}
        for path in sorted(folder.glob('*.json')):
            try:
                recorded = json.loads(path.read_text(encoding='utf-8'))
            except ValueError as error:
                refused[str(path)] = f'Recorded contribution unreadable: {error}'
                built[str(path)] = None
                continue
            if 'unwritable' in recorded:
                refused[str(path)] = 'Not written as JSON: ' + recorded['unwritable']
                built[str(path)] = recorded['test']
                continue
            document = folder / 'documents' / path.name
            document.parent.mkdir(exist_ok=True)
            document.write_text(json.dumps(recorded['document'], ensure_ascii=False), encoding='utf-8')
            built[str(document)] = recorded['test']
        verdicts = check([Path(path) for path in built if path not in refused], Path(checkout))
    except Exception as error:
        say(f'Resolvent replay: no verdict, {type(error).__name__}: {error}')
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    refused.update({path: error for path, error in verdicts.items() if error})
    say(f'Resolvent replay: {len(built)} contributions checked, {len(refused)} refused.')
    for path, error in sorted(refused.items(), key=lambda row: str(built.get(row[0]))):
        say(f'  {built.get(path)}: {error}')
    if refused:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
