"""An author's own documents, a protocol, a registration record or a manuscript, kept with their SHA-256 and split into
passages a proposal can cite."""
import hashlib
import json
from pathlib import Path
import re
from typing import TypedDict
from zipfile import ZipFile

from .coverage_runtime import canonical_passages, now
from .research_bundle import write_json

KINDS = ('protocol', 'registration', 'manuscript')
LARGEST = 20 * 1024 * 1024
SCANNED = 'The PDF has no text to read; its pages need their text recognised first'
PAGE = re.compile(r'\[PDF page \d+\]')
IDENTIFIER = re.compile(r'(?:protocol|registration|manuscript)-[0-9a-f]{16}')


class Passage(TypedDict):
    id: str
    page: int | None
    text: str


class Document(TypedDict):
    id: str
    kind: str
    file_name: str
    format: str
    sha256: str
    bytes: int
    uploaded_at: str
    passages: int


class Unreadable(RuntimeError):
    """A stored document whose record cannot be read: damage on the server, not a bad request."""


class Stored(Document):
    text: list[Passage]


def _readable(raw: bytes, file_name: str) -> tuple[str, str]:
    """The document's text and its format: a PDF's text, or a UTF-8 text or markdown file as it is."""
    if raw.lstrip().startswith(b'%PDF'):
        from .coverage_sources import AccessFailure, _pdf_text
        try:
            return _pdf_text(raw)[0], 'pdf'
        except AccessFailure as error:
            raise ValueError(SCANNED if 'no extractable text' in str(error) else 'The PDF could not be read') from None
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ValueError('Expected a PDF, or a text or markdown file in UTF-8') from None
    return text, 'markdown' if file_name.lower().endswith(('.md', '.markdown')) else 'text'


def _folder(root: Path, key: str) -> Path:
    return root / 'author-documents' / hashlib.sha256(key.encode()).hexdigest()[:32]


def store(root: Path, key: str, raw: bytes, kind: str, file_name: str) -> Document:
    """Keep one document for a run under its kind and SHA-256; the same file uploaded again is the same document."""
    if kind not in KINDS:
        raise ValueError(f"Expected the kind as one of {', '.join(KINDS)}")
    if not isinstance(file_name, str) or not file_name.strip():
        raise ValueError('Expected the file name')
    if not 0 < len(raw) <= LARGEST:
        raise ValueError(f'Expected a document of 1 byte to {LARGEST // (1024 * 1024)} MiB')
    sha256 = hashlib.sha256(raw).hexdigest()
    identifier = f'{kind}-{sha256[:16]}'
    directory = _folder(root, key) / identifier
    if (directory / 'document.json').is_file():
        try:
            return summary(read(root, key, identifier))
        except Unreadable:
            pass
    form, passages = _passages(raw, file_name, identifier)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'original').write_bytes(raw)
    stored = Stored(id=identifier, kind=kind, file_name=file_name.strip(), format=form, sha256=sha256, bytes=len(raw),
                    uploaded_at=now(), passages=len(passages), text=passages)
    write_json(directory / 'document.json', stored)
    return summary(stored)


def _passages(raw: bytes, file_name: str, identifier: str) -> tuple[str, list[Passage]]:
    """A document's format and its numbered passages, from its bytes alone."""
    text, form = _readable(raw, file_name)
    found = [p for p in canonical_passages(text, identifier) if not PAGE.fullmatch(p['text'])]
    passages = [Passage(id=f'{identifier}-p{n:04}', page=p['page'], text=p['text']) for n, p in enumerate(found, 1)]
    if not passages:
        raise ValueError(SCANNED if form == 'pdf' else 'The file has no text to read')
    return form, passages


FORMATS = ('pdf', 'markdown', 'text')


def _well_formed(record: object, identifier: str) -> bool:
    """Whether a stored record has every field of its document with the right type, under its own ID, and passages
    numbered from 1 under that ID."""
    if not isinstance(record, dict) or set(record) != Stored.__required_keys__:
        return False
    text, sha256 = record['text'], record['sha256']
    return (record['id'] == identifier and record['kind'] in KINDS and record['format'] in FORMATS
            and isinstance(sha256, str) and re.fullmatch('[0-9a-f]{64}', sha256) is not None
            and identifier == f"{record['kind']}-{sha256[:16]}"
            and isinstance(record['file_name'], str) and record['file_name'].strip() != ''
            and isinstance(record['uploaded_at'], str)
            and all(type(record[k]) is int and record[k] > 0 for k in ('bytes', 'passages'))
            and isinstance(text, list) and record['passages'] == len(text)
            and all(isinstance(p, dict) and set(p) == {'id', 'page', 'text'} and p['id'] == f'{identifier}-p{n:04}'
                    and (p['page'] is None or type(p['page']) is int) and isinstance(p['text'], str) and p['text'].strip()
                    for n, p in enumerate(text, 1)))


def _matches(record: dict, raw: bytes) -> bool:
    """Whether a record's original bytes are the ones it names."""
    return record['bytes'] == len(raw) and record['sha256'] == hashlib.sha256(raw).hexdigest()


def summary(document: Stored) -> Document:
    return Document(id=document['id'], kind=document['kind'], file_name=document['file_name'], format=document['format'],
                    sha256=document['sha256'], bytes=document['bytes'], uploaded_at=document['uploaded_at'],
                    passages=document['passages'])


def read(root: Path, key: str, identifier: str) -> Stored:
    """One stored document with its passages; KeyError when the run has no such document, Unreadable when its record
    cannot be read."""
    path = _folder(root, key) / identifier / 'document.json'
    if not IDENTIFIER.fullmatch(identifier) or not path.is_file():
        raise KeyError(identifier)
    try:
        stored = json.loads(path.read_text(encoding='utf-8'))
        intact = _well_formed(stored, identifier) and _matches(stored, (path.parent / 'original').read_bytes())
    except (OSError, ValueError):
        intact = False
    if not intact:
        raise Unreadable(f'The stored record of {identifier} cannot be read; upload the same file again to rebuild it')
    return stored


def listed(root: Path, key: str) -> dict:
    """The run's documents, oldest first, and each one whose stored record cannot be read."""
    folder = _folder(root, key)
    names = sorted(p.name for p in folder.iterdir() if IDENTIFIER.fullmatch(p.name) and (p / 'document.json').is_file()) \
        if folder.is_dir() else []
    found, unreadable = [], []
    for name in names:
        try:
            found.append(read(root, key, name))
        except Unreadable as error:
            unreadable.append({'id': name, 'problem': str(error)})
    return {'documents': [summary(d) for d in sorted(found, key=lambda d: d['uploaded_at'])], 'unreadable': unreadable}


ARCHIVED = 'author-documents'


def archive(root: Path, key: str, output: ZipFile) -> None:
    """Add each readable document of a run to a research archive, as its original bytes and its record."""
    folder = _folder(root, key)
    for document in listed(root, key)['documents']:
        output.write(folder / document['id'] / 'original', f"{ARCHIVED}/{document['id']}/original")
        output.write(folder / document['id'] / 'document.json', f"{ARCHIVED}/{document['id']}/document.json")


def restore(bundle: Path, root: Path, key: str) -> list[str]:
    """Keep the documents an imported archive carries for its run, each only when its bytes match its ID and its record,
    passages included, is what those bytes give. Returns why each other one was not kept."""
    source, skipped = Path(bundle) / ARCHIVED, []
    names = sorted(p.name for p in source.iterdir() if p.is_dir()) if source.is_dir() else []
    for name in names:
        try:
            record = json.loads((source / name / 'document.json').read_text(encoding='utf-8'))
            raw = (source / name / 'original').read_bytes()
            if not IDENTIFIER.fullmatch(name) or not _well_formed(record, name) or not _matches(record, raw) \
                    or _passages(raw, record['file_name'], name) != (record['format'], record['text']):
                raise ValueError
        except (OSError, ValueError):
            skipped.append(f'{name} does not match its record, so it was not kept')
            continue
        directory = _folder(root, key) / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'original').write_bytes(raw)
        write_json(directory / 'document.json', record)
    return skipped


def upload(root: Path, key: str, body: object) -> Document:
    """Store a document sent as an uploaded input's ID, or as its text for a text or markdown file."""
    if not isinstance(body, dict) or not {'kind', 'file_name'} <= set(body) or len(set(body) & {'input_id', 'text'}) != 1 \
            or set(body) - {'kind', 'file_name', 'input_id', 'text'}:
        raise ValueError('Expected the kind, the file name and either the input_id of an uploaded file or its text')
    if 'text' in body:
        if not isinstance(body['text'], str) or not body['text'].strip():
            raise ValueError('Expected the document text')
        raw = body['text'].encode('utf-8')
    else:
        if not isinstance(body['input_id'], str) or not re.fullmatch(r'[0-9a-f]{32}', body['input_id']):
            raise ValueError('Expected the input_id an upload to /api/inputs returned')
        source = root / 'inputs' / body['input_id']
        if source.is_file() and source.stat().st_size > LARGEST:
            raise ValueError(f'Expected a document of 1 byte to {LARGEST // (1024 * 1024)} MiB')
        if not source.is_file():
            raise ValueError('No uploaded input has that ID')
        raw = source.read_bytes()
    return store(root, key, raw, body['kind'], body['file_name'])
