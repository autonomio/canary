"""The database record, the copy of a report Canary read, and the study behind it, kept apart."""
import re
from typing import TypedDict
from urllib.parse import urlsplit

VERSIONS = {'submittedVersion': 'submitted manuscript', 'acceptedVersion': 'accepted manuscript',
            'publishedVersion': 'published version'}
ONGOING = ('NOT_YET_RECRUITING', 'RECRUITING', 'ENROLLING_BY_INVITATION', 'ACTIVE_NOT_RECRUITING')


class Copy(TypedDict):
    reference_id: str
    record: str | None
    address: str | None
    located: bool
    version: str | None
    host: str | None
    host_kind: str | None
    text_sha256: str | None
    body_sha256: str | None


class Quote(TypedDict):
    source: str
    text: str
    reference_id: str | None


class StudyLink(TypedDict):
    study_id: str
    match: str | None
    basis: str | None


class Member(TypedDict):
    reference_id: str
    kind: str | None
    match: str | None
    basis: str | None
    passages: list[Quote]


class Shared(TypedDict):
    study_id: str
    shares: str | None
    status: str | None
    basis: str | None
    passages: list[Quote]


class Study(TypedDict):
    id: str
    citation: str | None
    subject: str | None
    reports: list[Member]
    shared_with: list[Shared]
    resolutions: list[str]


class Report(TypedDict):
    copy: Copy
    studies: list[StudyLink]
    registry_status: str | None
    ongoing: bool


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _key(address: object) -> str | None:
    if not isinstance(address, str) or not address:
        return None
    parts = urlsplit(address)
    return ((parts.hostname or '').removeprefix('www.') + parts.path.rstrip('/')).casefold() or None


def _pmc(address: object) -> str | None:
    match = re.search(r'PMC\d+', address, re.I) if isinstance(address, str) else None
    return match[0].upper() if match else None


def _arxiv(address: object) -> str | None:
    match = re.search(r'arxiv\.org/(?:abs|pdf)/([^?#]+?)(?:v\d+)?(?:\.pdf)?$', address, re.I) if isinstance(address, str) else None
    return match[1] if match else None


def _locations(paper: dict) -> list[dict]:
    attributes = ((paper.get('extra') or {}).get('paper_metadata') or {}).get('attributes') or {}
    found = [attributes.get('best_oa_location'), attributes.get('primary_location'), *_dicts(attributes.get('locations'))]
    return list({id(location): location for location in found if isinstance(location, dict)}.values())


def _located(address: str | None, locations: list[dict]) -> dict | None:
    key, pmc, arxiv = _key(address), _pmc(address), _arxiv(address)
    for location in locations:
        fields = [location.get(name) for name in ('pdf_url', 'landing_page_url', 'id')]
        if key and key in {_key(value) for value in fields}:
            return location
        if pmc and pmc in {_pmc(value) for value in fields}:
            return location
        if arxiv and arxiv in {_arxiv(value) for value in fields}:
            return location
    return None


def copy_read(reference: dict) -> Copy:
    """Identify the copy of a report that was read, and where it sits among the record's locations."""
    paper = reference.get('paper') if isinstance(reference.get('paper'), dict) else {}
    extra = paper.get('extra') if isinstance(paper.get('extra'), dict) else {}
    address = reference.get('text_url') if isinstance(reference.get('text_url'), str) else None
    location = _located(address, _locations(paper))
    source = (location or {}).get('source') if isinstance((location or {}).get('source'), dict) else {}
    return Copy(reference_id=str(reference.get('id')), record=paper.get('url'), address=address,
                located=location is not None, version=(location or {}).get('version'),
                host=source.get('display_name'), host_kind=source.get('type'),
                text_sha256=extra.get('text_sha256'), body_sha256=extra.get('body_sha256'))


def registry_status(reference: dict) -> str | None:
    """The recruitment status a trial registry reported for this record, if it is a registry record."""
    extra = ((reference.get('paper') or {}).get('extra') or {}) if isinstance(reference.get('paper'), dict) else {}
    metadata = extra.get('source_metadata') if isinstance(extra.get('source_metadata'), dict) else {}
    status = metadata.get('study_status')
    return status if extra.get('adapter') == 'clinicaltrials' and isinstance(status, str) else None


def reports(graph: dict) -> dict[str, Report]:
    """Each report read, with the copy used and the studies it was matched to."""
    links: dict[str, list[StudyLink]] = {}
    for study in _dicts(graph.get('studies')):
        for report in _dicts(study.get('reports')):
            if isinstance(report.get('reference_id'), str):
                links.setdefault(report['reference_id'], []).append(StudyLink(
                    study_id=str(study.get('id')), match=report.get('status'), basis=report.get('basis')))
    result = {}
    for reference in _dicts(graph.get('references')):
        if not isinstance(reference.get('id'), str):
            continue
        status = registry_status(reference)
        result[reference['id']] = Report(copy=copy_read(reference), studies=links.get(reference['id'], []),
                                         registry_status=status, ongoing=status in ONGOING)
    return result


def describe(copy: Copy) -> str:
    """Name the copy read in a few words a reader can check against the record."""
    address = urlsplit(copy['address']) if copy['address'] else None
    where = ((address.hostname or '') + address.path + (f'?{address.query}' if address.query else '')) if address \
        else 'an address that was not recorded'
    if not copy['located']:
        return f"{copy['reference_id']}, read from {where}; this copy is not among the record's listed locations"
    version = VERSIONS.get(copy['version'], 'version not stated')
    host = f" in {copy['host']}" if copy['host'] else ''
    return f"{copy['reference_id']}, {version}{host}, read from {where}"


def _quotes(ids: object, texts: dict[str, tuple[str, str | None]]) -> list[Quote]:
    return [Quote(source=pid, text=texts[pid][0], reference_id=texts[pid][1]) for pid in ids if isinstance(pid, str) and pid in texts] \
        if isinstance(ids, list) else []


def studies(graph: dict) -> dict[str, Study]:
    """Each study with the evidence for every report matched to it and for what it shares with other studies."""
    texts = {p['id']: (p['text'], p.get('source_id') if isinstance(p.get('source_id'), str) else None)
             for p in _dicts(graph.get('passages')) if isinstance(p.get('id'), str) and isinstance(p.get('text'), str)}
    result = {}
    for study in _dicts(graph.get('studies')):
        result[str(study.get('id'))] = Study(
            id=str(study.get('id')), citation=study.get('citation'), subject=study.get('subject'),
            reports=[Member(reference_id=str(r.get('reference_id')), kind=r.get('kind'), match=r.get('status'), basis=r.get('basis'),
                            passages=_quotes(r.get('passage_ids'), texts)) for r in _dicts(study.get('reports'))],
            shared_with=[Shared(study_id=str(link.get('study_id')), shares=link.get('shares'), status=link.get('status'),
                                basis=link.get('basis'), passages=_quotes(link.get('passage_ids'), texts))
                         for link in _dicts(study.get('shared_with'))],
            resolutions=[])
    return result
