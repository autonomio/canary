"""Lossless references in Canary extensions; native Resolvent records stay plain."""
from __future__ import annotations

import base64
import binascii
from collections import Counter
import copy
import hashlib
import json
import lzma
import math
from typing import Literal, TypedDict

FORMAT = 'canary.references'
VERSION = 1  # The version Resolvent's research-state reader decodes.
REF, VALUE, LITERAL = '$canary_ref', '$canary_value', '$canary_literal'
NUMBER = '$canary_number'
OBJECT = '$canary_object'
JS_SAFE_INTEGER = 2**53-1
ARTIFACTS = {'canary-bundle.json', 'canary-research.json'}
# Resolvent reads canary-research.json and never Canary's bundle manifest, which carries a
# supplied research state twice. Only the manifest is compressed, whole and unlisted.
COMPRESSED = 'canary-bundle.json'
COMPRESSION = 'xz'
COMPRESSED_LIMIT = 256 * 1024 * 1024  # A bundle file is untrusted input: never inflate it beyond this.
DECOMPRESSION_MEMORY = 128 * 1024 * 1024
# Large verified artifacts already have lossless multipart transport. Decoding,
# packing and reconstructing several copies offers no benefit to their delivery.
REFERENCE_PACKING_LIMIT = 64 * 1024 * 1024


class BundleEncoding(TypedDict):
    format: Literal['canary.references']
    version: Literal[1]
    stored_bytes: int
    expanded_bytes: int


class EncodedArtifact(TypedDict):
    index: int
    name: Literal['canary-bundle.json', 'canary-research.json']
    style: Literal['default', 'compact']


class CompressedArtifact(TypedDict):
    index: int
    name: Literal['canary-bundle.json']
    compression: Literal['xz']
    bytes: int  # Exact UTF-8 size of the original content.
    sha256: str  # SHA-256 of that content.


class _ReferenceEncoding(TypedDict):
    format: Literal['canary.references']
    version: Literal[1]
    values: list[object]
    artifacts: list[EncodedArtifact]
    view: bool
    expanded_bytes: int
    sha256: str


class ReferenceEncoding(_ReferenceEncoding, total=False):
    compressed: list[CompressedArtifact]  # The artifact's content is base64 of its xz stream.


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def json_bytes(value, *, ensure_ascii=False):
    encoder = json.JSONEncoder(ensure_ascii=ensure_ascii, separators=(',', ':'))
    for fragment in encoder.iterencode(value):
        yield fragment.encode('utf-8')


def serialized_size(value):
    return sum(map(len, json_bytes(value)))


def _key(value):
    if isinstance(value, (str, dict, list)):
        body = dumps(value).encode('utf-8')
        if len(body) >= 100:
            return hashlib.sha256(body).digest()
    return None


def _js_reorders(node):
    keys = list(node)
    indices = [key for key in keys if isinstance(key, str) and len(key) <= 10 and key.isascii() and key.isdigit()
               and str(int(key)) == key and int(key) < 2**32-1]
    index_set = set(indices)
    return keys != sorted(indices, key=int) + [key for key in keys if key not in index_set]


def _immutable(path):
    if not path:
        return False
    if path[0] == 'result':
        return len(path) >= 2 and path[1] != 'artifacts'
    if path[0] == 'method_metadata':
        return len(path) >= 2 and path[1] not in ('canary_view', 'canary_encoding')
    return True


def _extensions(value, artifacts, has_view):
    result = {'artifacts': [value['result']['artifacts'][a['index']]['content'] for a in artifacts]}
    if has_view:
        result['view'] = value['method_metadata']['canary_view']
    return result


def _digest(value):
    """Hash the canonical extension JSON without copying whole artifact strings."""
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256()
    digest.update(b'{"artifacts":[')
    chunk_characters = 1024**2
    for index, content in enumerate(value['artifacts']):
        if index:
            digest.update(b',')
        digest.update(b'"')
        for offset in range(0, len(content), chunk_characters):
            # Escaping is per character, so only the surrounding quotes are discarded.
            escaped = encoder.encode(content[offset:offset + chunk_characters])
            digest.update(escaped[1:-1].encode('utf-8'))
        digest.update(b'"')
    digest.update(b']')
    if 'view' in value:
        digest.update(b',"view":')
        for fragment in encoder.iterencode(value['view']):
            digest.update(fragment.encode('utf-8'))
    digest.update(b'}')
    return digest.hexdigest()


def header(value) -> ReferenceEncoding | None:
    metadata = value.get('method_metadata', {})
    if not isinstance(metadata, dict):
        raise ValueError('Invalid Canary bundle metadata')
    if 'canary_encoding' not in metadata:
        return None
    item = metadata['canary_encoding']
    if (not isinstance(item, dict) or item.get('format') != FORMAT or
            type(item.get('version')) is not int or item['version'] != VERSION or
            not isinstance(item.get('values'), list) or not isinstance(item.get('artifacts'), list) or
            not isinstance(item.get('compressed', []), list) or
            type(item.get('view')) is not bool or type(item.get('expanded_bytes')) is not int or
            item['expanded_bytes'] < 0 or not isinstance(item.get('sha256'), str) or
            (item['view'] and 'canary_view' not in metadata)):
        raise ValueError('Unsupported Canary bundle encoding')
    return item


def _inflate(item, content):
    """The exact recorded content: never inflated beyond its recorded size, and hash-checked."""
    try:
        stream = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=DECOMPRESSION_MEMORY)
        body = stream.decompress(base64.b64decode(content, validate=True), item['bytes'] + 1)
        if len(body) != item['bytes'] or not stream.eof or stream.unused_data:
            raise ValueError('size')
        text = body.decode('utf-8')
    except (binascii.Error, lzma.LZMAError, TypeError, ValueError):
        raise ValueError('Invalid compressed Canary artifact') from None
    if hashlib.sha256(body).hexdigest() != item['sha256']:
        raise ValueError('Compressed Canary artifact checksum mismatch')
    return text


def prefer_multipart(value):
    verification = value['method_metadata'].get('verification', {})
    return bool(verification.get('version') == 1 or verification.get('study_accounting_issues')) and any(
        item.get('name') in ARTIFACTS and isinstance(item.get('content'), str)
        and len(item['content']) > REFERENCE_PACKING_LIMIT for item in value['result']['artifacts'])


def encode(value):
    """Return a smaller contribution when possible; never change the input."""
    if header(value) is not None:
        expand(value)  # Re-export only a supported, reconstructible contribution.
        return value
    if prefer_multipart(value):
        return value
    result = copy.deepcopy(value)
    metadata = result['method_metadata']
    has_view = 'canary_view' in metadata
    view = metadata.pop('canary_view', None)
    artifacts, contents, compressed = [], [], []
    for index, item in enumerate(result['result']['artifacts']):
        if item.get('name') == COMPRESSED and isinstance(item.get('content'), str):
            body = item['content'].encode('utf-8')
            if len(body) <= COMPRESSED_LIMIT:
                compressed.append({'index': index, 'name': COMPRESSED, 'compression': COMPRESSION,
                                   'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()})
                item['content'] = base64.b64encode(lzma.compress(body, format=lzma.FORMAT_XZ)).decode('ascii')
            continue
        if item.get('name') not in ARTIFACTS:
            continue
        try:
            parsed = json.loads(item['content'])
        except (ValueError, TypeError):
            continue  # Unrecognized content is kept verbatim, never repaired.
        style = next((style for style in ('default', 'compact') if
            (json.dumps(parsed, ensure_ascii=False) if style == 'default' else dumps(parsed)) == item['content']), None)
        if style is not None:
            artifacts.append({'index': index, 'name': item['name'], 'style': style})
            contents.append(parsed)

    native, counts, values, identifiers = {}, Counter(), [], {}
    def collect(node, path=()):
        # A browser may normalize 1.0/-0.0 or round large integers in native
        # JSON. Encoded extensions must retain their original numeric spelling.
        if type(node) is float or (type(node) is int and abs(node) > JS_SAFE_INTEGER):
            return False
        safe = not (isinstance(node, dict) and _js_reorders(node))
        if isinstance(node, dict):
            for name, child in node.items():
                if (path == ('result',) and name == 'artifacts'):
                    continue
                safe = collect(child, (*path, name)) and safe
        elif isinstance(node, list):
            for index, child in enumerate(node):
                safe = collect(child, (*path, str(index))) and safe
        if safe and _immutable(path):
            key = _key(node)
            if key is not None:
                native.setdefault(key, '/' + '/'.join(p.replace('~', '~0').replace('/', '~1') for p in path))
        return safe
    collect(result)

    def count(node):
        key = _key(node)
        if key is not None:
            counts[key] += 1
        if isinstance(node, dict):
            for child in node.values():
                count(child)
        elif isinstance(node, list):
            for child in node:
                count(child)
    count([contents, view])

    def children(node):
        if isinstance(node, dict):
            if _js_reorders(node):
                return {OBJECT: [[key, pack(child)] for key, child in node.items()]}
            encoded = {key: pack(child) for key, child in node.items()}
            return {LITERAL: encoded} if len(node) == 1 and next(iter(node)) in (REF, VALUE, LITERAL, NUMBER, OBJECT) else encoded
        if isinstance(node, list):
            return [pack(child) for child in node]
        return node

    def pack(node):
        if type(node) is float or (type(node) is int and abs(node) > JS_SAFE_INTEGER):
            return {NUMBER: json.dumps(node, allow_nan=False)}
        key = _key(node)
        if key in native:
            return {REF: native[key]}
        if key is not None and counts[key] > 1:
            if key not in identifiers:
                identifiers[key] = len(values)
                values.append(None)
                values[identifiers[key]] = children(node)
            return {VALUE: identifiers[key]}
        return children(node)

    for artifact, content in zip(artifacts, contents):
        result['result']['artifacts'][artifact['index']]['content'] = dumps(pack(content))
    if has_view:
        metadata['canary_view'] = pack(view)
    # Resolvent checks this digest over the listed artifacts and view; compressed ones carry their own.
    metadata['canary_encoding'] = {'format': FORMAT, 'version': VERSION, 'values': values,
        'artifacts': artifacts, 'view': has_view, 'expanded_bytes': serialized_size(value),
        'sha256': _digest(_extensions(value, artifacts, has_view))}
    if compressed:
        metadata['canary_encoding']['compressed'] = compressed
    if serialized_size(result) >= metadata['canary_encoding']['expanded_bytes']:
        return value
    if expand(result) != value:
        raise ValueError('Canary bundle encoding changed the original content')
    return result


def expand(value):
    """Reconstruct original extension values and embedded JSON strings exactly.

    References are in-document JSON pointers, never URLs or filesystem paths.
    Added consumer metadata is permitted; reconstructed Canary content is hashed.
    """
    encoding = header(value)
    if encoding is None:
        return value
    active, memo = set(), {}

    def pointer(path):
        if not isinstance(path, str) or not path.startswith('/'):
            raise ValueError('Invalid Canary bundle reference')
        parts = tuple(part.replace('~1', '/').replace('~0', '~') for part in path[1:].split('/'))
        if not _immutable(parts):
            raise ValueError('Canary bundle reference targets encoded content')
        result = value
        for part in parts:
            if isinstance(result, list):
                if not part.isascii() or not part.isdigit() or int(part) >= len(result):
                    raise ValueError('Invalid Canary bundle reference index')
                result = result[int(part)]
            elif isinstance(result, dict) and part in result:
                result = result[part]
            else:
                raise ValueError('Missing Canary bundle reference')
        return copy.deepcopy(result)

    def unpack(node):
        if isinstance(node, dict):
            if set(node) == {OBJECT}:
                if not isinstance(node[OBJECT], list):
                    raise ValueError('Invalid ordered Canary object')
                result = {}
                for pair in node[OBJECT]:
                    if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str) or pair[0] in result:
                        raise ValueError('Invalid ordered Canary object entry')
                    result[pair[0]] = unpack(pair[1])
                return result
            if set(node) == {NUMBER}:
                if not isinstance(node[NUMBER], str):
                    raise ValueError('Invalid encoded Canary number')
                number = json.loads(node[NUMBER])
                if type(number) not in (int, float) or (type(number) is float and not math.isfinite(number)):
                    raise ValueError('Invalid encoded Canary number')
                return number
            if set(node) == {REF}:
                return pointer(node[REF])
            if set(node) == {VALUE}:
                index = node[VALUE]
                if type(index) is not int or not 0 <= index < len(encoding['values']):
                    raise ValueError('Invalid Canary bundle value index')
                if index in active:
                    raise ValueError('Cyclic Canary bundle value reference')
                if index not in memo:
                    active.add(index)
                    memo[index] = unpack(encoding['values'][index])
                    active.remove(index)
                return copy.deepcopy(memo[index])
            if set(node) == {LITERAL}:
                if not isinstance(node[LITERAL], dict):
                    raise ValueError('Invalid Canary bundle literal')
                node = node[LITERAL]
            return {key: unpack(child) for key, child in node.items()}
        if isinstance(node, list):
            return [unpack(child) for child in node]
        return node

    result = copy.deepcopy(value)
    seen = set()
    for item in encoding.get('compressed', []):
        if (not isinstance(item, dict) or type(item.get('index')) is not int or
                not 0 <= item['index'] < len(result['result']['artifacts']) or item['index'] in seen or
                item.get('name') != COMPRESSED or item.get('compression') != COMPRESSION or
                type(item.get('bytes')) is not int or not 0 <= item['bytes'] <= COMPRESSED_LIMIT or
                not isinstance(item.get('sha256'), str)):
            raise ValueError('Invalid compressed Canary artifact')
        seen.add(item['index'])
        artifact = result['result']['artifacts'][item['index']]
        if artifact['name'] != item['name']:
            raise ValueError('Compressed Canary artifact name changed')
        artifact['content'] = _inflate(item, artifact.get('content'))
    for item in encoding['artifacts']:
        if (not isinstance(item, dict) or type(item.get('index')) is not int or
                not 0 <= item['index'] < len(result['result']['artifacts']) or item['index'] in seen or
                item.get('name') not in ARTIFACTS or item.get('style') not in ('default', 'compact')):
            raise ValueError('Invalid encoded Canary artifact')
        seen.add(item['index'])
        artifact = result['result']['artifacts'][item['index']]
        if artifact['name'] != item['name']:
            raise ValueError('Encoded Canary artifact name changed')
        content = unpack(json.loads(artifact['content']))
        artifact['content'] = json.dumps(content, ensure_ascii=False) if item['style'] == 'default' else dumps(content)
    if encoding['view']:
        result['method_metadata']['canary_view'] = unpack(value['method_metadata']['canary_view'])
    if _digest(_extensions(result, encoding['artifacts'], encoding['view'])) != encoding['sha256']:
        raise ValueError('Canary bundle reconstruction checksum mismatch')
    del result['method_metadata']['canary_encoding']
    return result
