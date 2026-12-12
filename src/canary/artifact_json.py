"""Read saved UTF-8 JSON without widening the entire input in Python."""

import json
from pathlib import Path

from pydantic_core import from_json


def read(path: Path):
    body = path.read_bytes()
    try:
        return from_json(body, cache_strings='keys')
    except ValueError:
        # Keep accepting legacy JSON that the standard decoder accepts, such as lone escaped surrogates.
        return json.loads(body.decode('utf-8'))
