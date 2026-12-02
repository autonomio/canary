"""Record boundaries and compatible escaping for UTF-8 JSON Lines."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def lines(path: Path, *, errors: str = 'strict') -> Iterator[str]:
    # Unicode line separators are legal inside JSON strings. Only LF ends a record.
    with path.open(encoding='utf-8', errors=errors, newline='\n') as stream:
        yield from stream


def records(path: Path) -> Iterator[Any]:
    for line in lines(path):
        yield json.loads(line)


def escape_separators(encoded: str) -> str:
    """Keep serialized JSON readable by consumers that split on Unicode line breaks."""
    return encoded.replace('\u0085', '\\u0085').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')
