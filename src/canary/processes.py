"""Persist native worker ownership and stop its descendants, including new sessions."""
from collections.abc import Iterator
from contextlib import contextmanager
import os
import json
from pathlib import Path
import signal
import subprocess
import time


FINALIZATION_TIMEOUT_SECONDS = 300


def finalization_marker(staged):
    return Path(staged).with_suffix('.finalizing')


class RunCancelled(RuntimeError):
    pass


_shielded = 0


@contextmanager
def shielded() -> Iterator[None]:
    """Keep the service's stop signal from interrupting the worker while it writes the result of a cancellation it
    has already seen; the worker stops on its own when the block ends."""
    global _shielded
    _shielded += 1
    try:
        yield
    finally:
        _shielded -= 1


def is_shielded() -> bool:
    """Whether the worker is writing the result of a cancellation it has already seen."""
    return _shielded > 0


def identity(pid):
    """Birth identity prevents treating a reused PID or zombie as a live worker."""
    try:
        stat = Path(f'/proc/{int(pid)}/stat')
        if Path('/proc').is_dir():
            fields = stat.read_text().rsplit(')', 1)[1].split()
            return None if fields[0] == 'Z' else fields[19]
        result = subprocess.run(['ps', '-p', str(int(pid)), '-o', 'lstart=', '-o', 'stat='],
                                capture_output=True, text=True, timeout=3)
        fields = result.stdout.split()
        return ' '.join(fields[:-1]) if len(fields) >= 6 and not fields[-1].startswith('Z') else None
    except (OSError, ValueError, TypeError, IndexError, subprocess.TimeoutExpired):
        return None


def live(receipt):
    return bool(receipt and receipt.get('identity') and identity(receipt.get('pid')) == receipt['identity'])


def tool_receipts(root, key):
    result = []
    for path in (Path(root)/'run-tools'/key).glob('*/ownership.json'):
        try:
            receipt = json.loads(path.read_text(encoding='utf-8'))
            if live(receipt): result.append(receipt)
        except (OSError, ValueError):
            pass
    return result


def signal_owned(receipt, signum, *, group=False):
    if not live(receipt):
        return False
    try:
        (os.killpg if group else os.kill)(receipt['pid'], signum)
    except ProcessLookupError:
        return False
    return True


def stop_tree(receipt, grace=10, *, group_fallback=False):
    if not live(receipt):
        return False
    root = receipt['pid']
    try:
        snapshot = subprocess.run(['ps', '-axo', 'pid=,ppid='], capture_output=True, text=True, check=True, timeout=5)
        parents = {}
        for line in snapshot.stdout.splitlines():
            pid, parent = map(int, line.split())
            parents.setdefault(parent, []).append(pid)
    except (OSError, ValueError, subprocess.SubprocessError):
        if not group_fallback:
            raise
        # The server was started in its own process group. If enumeration
        # fails, stop that checked group before allowing fallback delivery.
        return signal_owned(receipt, signal.SIGKILL, group=True)
    descendants = []

    def walk(pid):
        for child in parents.get(pid, []):
            walk(child)
        descendants.append(receipt if pid == root else {'pid': pid, 'identity': identity(pid)})

    walk(root)
    if not live(receipt):
        return False
    # Signal the owner first so its cancellation handler protects final cleanup.
    # Killing a child first can start normal failure cleanup before the owner is
    # signalled, interrupting its bundle seal halfway through.
    signalled = signal_owned(receipt, signal.SIGTERM)
    for row in reversed(descendants[:-1]):
        signal_owned(row, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and any(live(row) for row in descendants):
        time.sleep(.05)
    for row in descendants[:-1]:
        signal_owned(row, signal.SIGKILL)
    return signal_owned(receipt, signal.SIGKILL) or signalled
