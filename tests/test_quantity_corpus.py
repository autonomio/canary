"""The source check of #497 run on retained research runs, pinned in `quantity_corpus.json`.

Set CANARY_QUANTITY_CORPUS to a folder of retained runs, Canary's container output, to rebuild every claim's
envelope in each pinned run and compare the numbers the source check unstates with the pinned list. Runs are named by
the first 12 hex digits of the SHA-256 of their folder name, so the pin names no research question. The corpus holds
papers' text, so it stays out of the repository and the corpus test is skipped without it, unless
CANARY_QUANTITY_CORPUS_REQUIRED is set.

Whatever the corpus, the text readers the source check uses are fingerprinted, and the fingerprint must equal the
pin's `readers`: a change to any of them fails the suite until the corpus test passes on it and the pin is updated."""

import hashlib
import inspect
import json
import numbers
import os
import re
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from canary import claim_envelopes, envelope_text, methods, review_history
from canary import research_bundle as bundle_store
from canary.dashboard import research_bundle

PIN = Path(__file__).with_name('quantity_corpus.json')
CORPUS = 'CANARY_QUANTITY_CORPUS'
REQUIRED = 'CANARY_QUANTITY_CORPUS_REQUIRED'
ROOTS = (claim_envelopes.stated_in_sources, envelope_text.cited_texts, envelope_text.scope_cited_texts)
LISTED = ('quantity_not_in_source', 'quantity_sources_unreadable')


def _canonical(value: Any, reached: list[Any]) -> str:
    if isinstance(value, (types.FunctionType, type)):
        reached.append(value)
        return f'{value.__module__}.{value.__qualname__}'
    if isinstance(value, re.Pattern):
        return f're({value.pattern!r},{value.flags})'
    if isinstance(value, (set, frozenset)):
        return '{' + ','.join(sorted(_canonical(v, reached) for v in value)) + '}'
    if isinstance(value, dict):
        return '{' + ','.join(f'{_canonical(k, reached)}:{_canonical(v, reached)}' for k, v in value.items()) + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ','.join(_canonical(v, reached) for v in value) + ']'
    if isinstance(value, (str, bytes, numbers.Number)) or value is None:
        return repr(value)
    raise TypeError(f'the fingerprint cannot read a {type(value).__name__}')


def _names(code: types.CodeType) -> set[str]:
    found = set(code.co_names)
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            found |= _names(const)
    return found


def _ours(value: Any) -> bool:
    return getattr(value, '__name__', '').startswith('canary') if isinstance(value, types.ModuleType) else \
        getattr(value, '__module__', '').startswith('canary')


def readers() -> str:
    """The SHA-256 of the source of every Canary function and class the source check reaches from `ROOTS`, by name or
    as an attribute of a Canary module, and of every table, pattern and constant they read, the functions held in
    those tables included."""
    parts: dict[str, str] = {}
    pending: list[Any] = list(ROOTS)
    while pending:
        reader = pending.pop()
        key = f'{reader.__module__}.{reader.__qualname__}'
        if key in parts:
            continue
        parts[key] = inspect.getsource(reader)
        if isinstance(reader, type):
            continue
        scope = reader.__globals__
        modules = [value for value in scope.values() if isinstance(value, types.ModuleType) and _ours(value)]
        for name in sorted(_names(reader.__code__)):
            places = ([(reader.__module__, scope[name])] if name in scope else []) + \
                [(module.__name__, getattr(module, name)) for module in modules if hasattr(module, name)]
            for home, value in places:
                if isinstance(value, (types.ModuleType, types.GenericAlias)) or type(value).__module__ == 'typing':
                    continue
                if isinstance(value, (types.FunctionType, type)):
                    if _ours(value):
                        pending.append(value)
                elif not callable(value) or isinstance(value, re.Pattern):
                    reached: list[Any] = []
                    parts[f'{home}.{name}'] = _canonical(value, reached)
                    pending.extend(found for found in reached if _ours(found))
                else:
                    raise TypeError(f'the fingerprint cannot read {home}.{name}')
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _key(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()[:12]


def unstated(run: Path) -> list[list[str]]:
    """Each number the source check lists in one run's envelopes, as claim, issue kind, quantity kind, decimal and
    unit, sorted."""
    def finished() -> tuple[Any, Any]:
        view = research_bundle(run)
        return view, methods.for_bundle(run, bundle_store.read(run), None, view)
    edition, editions, (view, appendix), _ = review_history.envelope_snapshot(run, store=None, before=finished)
    ledger = methods.with_history(appendix, edition['entries']).get('records') if appendix else None
    built = claim_envelopes.read(view, run, edition['entries'], ledger, edition['last_entry'], store=None,
                                 editions=editions)
    return sorted([claim['claim_id'], issue['kind'], issue['quantity_kind'], issue['decimal'], str(issue['unit'])]
                  for claim in built['claims'] for issue in claim['issues'] if issue['kind'] in LISTED)


def test_the_fingerprint_reads_the_readers_and_tables_reached_through_another_module(monkeypatch):
    before = readers()
    monkeypatch.setitem(envelope_text.MASSES, 'mcg', 1)
    assert readers() != before
    monkeypatch.undo()
    assert readers() == before
    reached = {f'{f.__module__}.{f.__qualname__}' for f in ROOTS}
    assert len(reached) == 3
    source = inspect.getsource
    monkeypatch.setattr(inspect, 'getsource', lambda f: source(f) + ('#' if f.__name__ == 'quantities' else ''))
    assert readers() != before


def test_the_fingerprint_is_the_same_in_another_process():
    script = 'import sys; sys.path.insert(0, "tests"); import test_quantity_corpus as t; print(t.readers())'
    seen = {subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, check=True,
                           env={**os.environ, 'PYTHONHASHSEED': seed}).stdout.strip() for seed in ('1', '2')}
    assert seen == {readers()}


def test_the_text_readers_are_the_ones_the_corpus_was_checked_with():
    assert readers() == json.loads(PIN.read_text())['readers'], (
        f'The text readers changed since the corpus check last passed. Run tests/test_quantity_corpus.py with {CORPUS} '
        f'set, and once it passes set readers in {PIN.name} to {readers()}.')


def test_the_source_check_unstates_only_the_pinned_numbers_in_the_retained_runs():
    folder = os.environ.get(CORPUS)
    if not folder:
        if os.environ.get(REQUIRED):
            pytest.fail(f'{REQUIRED} is set but {CORPUS} is not')
        pytest.skip(f'set {CORPUS} to a folder of retained runs')
    runs = {_key(run.name): run for run in Path(folder).iterdir() if (run / review_history.NAME).exists()}
    pinned = json.loads(PIN.read_text())['runs']
    assert sorted(set(pinned) - set(runs)) == []
    assert {key: unstated(runs[key]) for key in pinned} == pinned
