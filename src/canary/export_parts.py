"""Lossless transport for oversized exports, with SHA-256 checks for each slice and the whole file."""
import base64
import binascii
import hashlib

from .bundle_encoding import dumps

MANIFEST_FORMAT = 'canary.export-parts.v1'
PART_FORMAT = 'canary.export-part.v1'


def file_bytes(value):
    return dumps(value).encode('utf-8') + b'\n'


def _envelope(number, chunk):
    return {'format': PART_FORMAT, 'part': number, 'sha256': hashlib.sha256(chunk).hexdigest(),
            'data': base64.b64encode(chunk).decode('ascii')}


def _capacity(size, limit):
    # A part number never has more digits than the total size. Base64 uses four
    # bytes per three input bytes; reserve the complete JSON and newline overhead.
    return (limit - len(file_bytes(_envelope(size, b'')))) // 4 * 3


def count(size, limit):
    capacity = _capacity(size, limit)
    return (size + capacity - 1) // capacity


def manifest(body, size, *, sha256=None):
    return {'format': MANIFEST_FORMAT, 'bytes': size['bytes'], 'limit_bytes': size['limit_bytes'],
            'part_count': size['part_count'], 'sha256': sha256 or hashlib.sha256(body).hexdigest()}


def part(body, limit, number):
    capacity = _capacity(len(body), limit)
    start = (number - 1) * capacity
    return _envelope(number, body[start:start + capacity])


def assemble(manifest, parts):
    """Check all part numbers, sizes and digests, then return the exact compact export bytes."""
    if manifest.get('format') != MANIFEST_FORMAT:
        raise ValueError('Unsupported export parts manifest')
    size, limit, total = (manifest.get(key) for key in ('bytes', 'limit_bytes', 'part_count'))
    if (any(type(n) is not int for n in (size, limit, total)) or not size > limit > 0
            or _capacity(size, limit) <= 0 or count(size, limit) != total or len(parts) != total):
        raise ValueError('Export part count or size disagrees with the manifest')
    capacity = _capacity(size, limit)
    chunks = []
    for number, item in enumerate(parts, 1):
        part_number = item.get('part')
        if item.get('format') != PART_FORMAT or type(part_number) is not int or part_number != number:
            raise ValueError(f'Expected export part {number} in order')
        try:
            chunk = base64.b64decode(item.get('data', ''), validate=True)
        except (binascii.Error, ValueError, TypeError) as error:
            raise ValueError(f'Invalid base64 in export part {number}') from error
        if (len(chunk) != min(capacity, size - (number - 1) * capacity)
                or hashlib.sha256(chunk).hexdigest() != item.get('sha256')):
            raise ValueError(f'Export part {number} failed its size or SHA-256 check')
        chunks.append(chunk)
    body = b''.join(chunks)
    if hashlib.sha256(body).hexdigest() != manifest.get('sha256'):
        raise ValueError('Reassembled export failed its SHA-256 check')
    return body
