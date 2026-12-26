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
import os
import re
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


def _canonical(value: Any) -> str:
    if isinstance(value, re.Pattern):
        return f're({value.pattern!r},{value.flags})'
    if isinstance(value, (set, frozenset)):
        return '{' + ','.join(sorted(_canonical(v) for v in value)) + '}'
    if isinstance(value, dict):
        return '{' + ','.join(f'{_canonical(k)}:{_canonical(v)}' for k, v in value.items()) + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ','.join(_canonical(v) for v in value) + ']'
    return repr(value)


def _names(code: types.CodeType) -> set[str]:
    found = set(code.co_names)
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            found |= _names(const)
    return found


def readers() -> str:
    """The SHA-256 of the source of every function the source check reaches from `ROOTS`, within Canary, and of every
    table, pattern and constant those functions read."""
    parts: dict[str, str] = {}
    pending = list(ROOTS)
    while pending:
        function = pending.pop()
        key = f'{function.__module__}.{function.__qualname__}'
        if key in parts:
            continue
        parts[key] = inspect.getsource(function)
        for name in sorted(_names(function.__code__)):
            if name not in function.__globals__:
                continue
            value = function.__globals__[name]
            if isinstance(value, types.FunctionType):
                if value.__module__.startswith('canary'):
                    pending.append(value)
            elif not isinstance(value, (types.ModuleType, type)) and not callable(value):
                parts[f'{function.__module__}.{name}'] = _canonical(value)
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
