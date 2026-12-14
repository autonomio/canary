"""Optional public sources, invoked only by the API-owned research engine.

Registry records, patent disclosures and legal texts are source documents, not journal papers.
Snapshots retain provider responses; deterministic rendering supplies citable text.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Literal, TypedDict
from urllib.parse import parse_qs, quote, urlsplit
import xml.etree.ElementTree as ET

import httpx

from .methods_search import paper_address, request_address

SourceName = Literal['clinicaltrials', 'epo', 'legaldatahunter', 'osf']
NAMES = ('clinicaltrials', 'epo', 'legaldatahunter', 'osf')
KINDS = {'clinicaltrials': 'clinical_trial_registry', 'epo': 'patent_disclosure',
         'legaldatahunter': 'legal_document', 'osf': 'study_registration'}
LABELS = {'clinicaltrials': 'ClinicalTrials.gov', 'epo': 'EPO OPS', 'legaldatahunter': 'Legal Data Hunter',
          'osf': 'OSF Registrations'}
LIMITATIONS = {
    'clinicaltrials': 'Registered studies and posted aggregate results only; missing results are not null findings. No participant-level data. Coverage is limited to ClinicalTrials.gov.',
    'epo': 'OPS searches bibliographic fields, not descriptions/claims; at most 2,000 hits per query. Machine-readable description/claim coverage varies by authority. Patent disclosures do not establish experimental efficacy or legal status.',
    'legaldatahunter': 'Legal Data Hunter ranks court decisions, legislation and doctrine by hybrid semantic and keyword search and returns at most 100 documents per query; a full page is a ranking cap, not exhaustive coverage. Coverage varies by jurisdiction, source and date. Legal texts are not empirical findings: a decision binds its case, legislation may have been amended, repealed or consolidated since, and doctrine is commentary.',
    'osf': 'OSF public registration metadata search; acquired registration responses and available form schema only. Linked papers, files and datasets are not automatically read. Registration timing must be checked before calling a plan prospective; plans do not establish results.',
}
GUIDANCE = """
Optional sources are explicitly enabled: {sources}. OpenAlex remains the paper source.
Every query must declare its source. Include at least one query for OpenAlex and each enabled source.
Use provider-specific queries: clinicaltrials uses ClinicalTrials.gov query.term (plain words, quoted phrases, AND/OR and AREA fields);
epo uses OPS CQL, e.g. ta=\"continuous glucose\" with AND/OR, applicant, publication dates or CPC; never claim description/claims search;
legaldatahunter takes a JSON object with "q" (natural language or keywords) and "namespace" (case_law, legislation or doctrine; one per query),
optionally "country" (jurisdiction codes such as ["EU", "FR"]), "source" (such as ["EU/CURIA"]), "court", "court_tier" (1-3),
"jurisdiction", "language", "date_start"/"date_end" (YYYY-MM-DD) and "alpha" (0 keyword to 1 semantic), e.g.
{{"q": "liability of notified bodies for defective medical devices", "namespace": "case_law", "country": ["EU"]}};
it returns one ranked page of at most 100 documents, so partition broad questions by namespace, jurisdiction, source, court or dates;
osf uses OSF Trove registration metadata search (plain words or quoted phrases; | for OR, + for AND).
Preserve query IDs and sources when adding searches. Read additional-sources.json for per-source coverage and failures.
Candidate source_kind and source_metadata identify the actual document type. Acquire and inspect relevant records from each enabled source;
record explicit irrelevance/access limitations if a source cannot contribute. Never silently omit an enabled source.
Clinical registry protocol fields are plans; only posted resultsSection contains aggregate results. Preserve arm IDs, denominators,
time points, endpoint definitions and adverse-event thresholds. Registration, a trial report and a patent may describe the same study.
OSF registrations are plans, not completed experiments; inspect response labels, registration/revision dates and withdrawn status.
EPO descriptions and claims are disclosures, not independent empirical confirmation; report the retrieved and missing sections.
Legal Data Hunter documents are legal sources: attribute each holding, rule or opinion to its court or authority, jurisdiction and date;
check whether legislation is a consolidated version, a single article or later amended, and whether a decision was appealed;
legal texts establish what the law says or what a court decided, never empirical efficacy or safety.
These additional documents do not satisfy the minimum-paper target. Count full journal/preprint publications separately.
Use them for typed, attributed evidence with exact canonical passages; do not invent findings when a source provides only intentions.
"""
LDH_API = 'https://legaldatahunter.com/v1'
LDH_KEY = 'LEGAL_DATA_HUNTER_API_KEY'
LDH_PAGE = 100
LDH_NAMESPACES = ('case_law', 'legislation', 'doctrine')
_LDH_SOURCE = re.compile(r'([A-Za-z]{2,8})/([^/:\x00-\x1f\x7f\s][^/:\x00-\x1f\x7f]{0,159})')
_LDH_METADATA = ('data_type', 'country', 'court', 'court_tier', 'chamber', 'jurisdiction', 'language', 'ecli',
                 'case_number', 'decision_type', 'decision_number', 'authority', 'document_type', 'status',
                 'identifier', 'eli_uri', 'effective_date', 'expiry_date', 'granularity', 'unit_type', 'unit_number',
                 'unit_label', 'canonical_path', 'parent_source', 'parent_source_id', 'parent_url', 'licence_notice')
_LDH_RENDERED = ('title', 'source', 'source_id', 'data_type', 'country', 'jurisdiction', 'court', 'chamber', 'authority',
                 'date', 'ecli', 'case_number', 'decision_type', 'decision_number', 'document_type', 'status',
                 'effective_date', 'expiry_date', 'canonical_path', 'url', 'licence_notice')


class SourceStatus(TypedDict):
    source: SourceName
    label: str
    status: Literal['not_searched', 'complete', 'incomplete', 'failed']
    query_ids: list[str]
    candidates: int
    retrieved: int
    limitations: str
    failures: list[str]


def validate_names(value):
    if not isinstance(value, list) or any(not isinstance(x, str) or x not in NAMES for x in value):
        raise ValueError('additional_sources must be a list containing only ' + ', '.join(NAMES))
    if len(value) != len(set(value)):
        raise ValueError('additional_sources must not contain duplicates')
    return list(value)


def _is_record(record):
    return (any(key in record for key in ('source_kind', 'source_metadata', 'record_url'))
            or record.get('adapter') not in (None, 'local_text'))


def record_issues(record):
    """Stored records remain readable; new records must supply usable provenance."""
    if not _is_record(record):
        return []
    issues = []
    if record.get('adapter') not in NAMES:
        issues.append('adapter must be ' + ', '.join(NAMES[:-1]) + ' or ' + NAMES[-1]
                      + '; agent-generated verification outputs are not admissible sources')
    for field in ('source_kind', 'record_url'):
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            issues.append(field + ' must be a nonempty string')
    adapter = record.get('adapter')
    if adapter in NAMES and record.get('source_kind') != KINDS[adapter]:
        issues.append('source_kind must be ' + KINDS[adapter] + ' for adapter ' + adapter)
    if not isinstance(record.get('source_metadata'), dict):
        issues.append('source_metadata must be an object')
    return issues


def validate_record(record):
    issues = record_issues(record)
    if issues:
        raise ValueError('Invalid source record ' + str(record.get('id', '?')) + ': ' + '; '.join(issues))


def record_metadata(record):
    """Preserve recorded fields and expose gaps without inventing provenance."""
    if not _is_record(record):
        return {}
    fields = {key: record[key] for key in ('adapter', 'source_kind', 'source_metadata', 'record_url', 'full_text_status')
              if key in record}
    issues = record_issues(record)
    return dict(fields, **({'source_record_issues': issues} if issues else {}))


def epo_configured(root):
    from .coverage_runtime import _operator_setting
    return all(_operator_setting(root, name) for name in ('EPO_OPS_KEY', 'EPO_OPS_SECRET'))


def legaldatahunter_configured(root):
    from .coverage_runtime import _operator_setting
    return bool(_operator_setting(root, LDH_KEY))


def configured(root, sources):
    if 'epo' in sources and not epo_configured(root):
        raise ValueError('EPO OPS requires EPO_OPS_KEY and EPO_OPS_SECRET in the service environment or data-directory .env')
    if 'legaldatahunter' in sources and not legaldatahunter_configured(root):
        raise ValueError('Legal Data Hunter requires ' + LDH_KEY + ' in the service environment or data-directory .env')


def identifier(provider, native_id):
    return 'S' + hashlib.sha256((provider + ':' + native_id).encode()).hexdigest()[:24]


def _work(provider, native_id, title, abstract, date, url, metadata, authors=()):
    return {'id': identifier(provider, native_id), 'display_name': title, 'abstract': abstract,
            'publication_year': int(date[:4]) if date and re.match(r'^\d{4}', date) else None,
            'doi': None, 'authorships': [{'author': {'display_name': a}} for a in authors],
            'adapter': provider, 'source_kind': KINDS[provider], 'record_url': url,
            'source_metadata': dict(metadata, native_id=native_id, record_date=date),
            'open_access': {'is_oa': None}}


def clinical_record(data):
    protocol = data['protocolSection']
    identification = protocol['identificationModule']
    native_id = identification['nctId']
    if not re.fullmatch(r'NCT\d{8}', native_id):
        raise ValueError('Invalid ClinicalTrials.gov identifier')
    status = protocol.get('statusModule', {})
    date = status.get('lastUpdatePostDateStruct', {}).get('date')
    return _work('clinicaltrials', native_id, identification.get('briefTitle') or identification.get('officialTitle'),
                 protocol.get('descriptionModule', {}).get('briefSummary', ''), date,
                 'https://clinicaltrials.gov/study/' + native_id,
                 {'has_results': bool(data.get('hasResults') or data.get('resultsSection')),
                  'study_status': status.get('overallStatus'), 'last_update_post_date': date,
                  'first_post_date': status.get('studyFirstPostDateStruct', {}).get('date'),
                  'related_publications': protocol.get('referencesModule', {}).get('references', [])})


def _values(record, key, field='@value'):
    return [v[field] for v in record.get(key, []) if isinstance(v, dict) and isinstance(v.get(field), str)]


def osf_record(data):
    url = data.get('@id', '')
    match = re.fullmatch(r'https://osf\.io/([a-z0-9]{5,16})/?', url)
    if not match or 'Registration' not in _values(data, 'resourceType', '@id'):
        raise ValueError('OSF search returned an invalid registration')
    return _work('osf', match[1], ' '.join(_values(data, 'title')), '\n'.join(_values(data, 'description')),
                 next(iter(_values(data, 'dateModified') or _values(data, 'dateCreated')), None), url,
                 {'resource_type': 'Registration', 'identifiers': _values(data, 'identifier')},
                 [name for person in data.get('creator', []) for name in _values(person, 'name')])


def _tag(element):
    return element.tag.rsplit('}', 1)[-1]


def _text(element):
    return ' '.join(''.join(element.itertext()).split())


def _elements(element, name):
    return [e for e in element.iter() if _tag(e) == name]


def epo_records(raw):
    root = ET.fromstring(raw)
    records = []
    for document in _elements(root, 'exchange-document'):
        country, number, kind = (document.get(k, '') for k in ('country', 'doc-number', 'kind'))
        if not re.fullmatch(r'[A-Z]{2}', country) or not re.fullmatch(r'[A-Za-z0-9]+', number) or not re.fullmatch(r'[A-Z][0-9]?', kind):
            raise ValueError('Invalid OPS publication identifier')
        native_id = '.'.join((country, number, kind))
        titles = _elements(document, 'invention-title')
        title = next((_text(x) for x in titles if x.get('lang') == 'en'), _text(titles[0]) if titles else native_id)
        abstracts = _elements(document, 'abstract')
        abstract = next((_text(x) for x in abstracts if x.get('lang') == 'en'), _text(abstracts[0]) if abstracts else '')
        publications = _elements(document, 'publication-reference')
        dates = _elements(publications[0], 'date') if publications else []
        date = _text(dates[0]) if dates else None
        if date and re.fullmatch(r'\d{8}', date):
            date = date[:4] + '-' + date[4:6] + '-' + date[6:]
        records.append(_work('epo', native_id, title, abstract, date,
            f'https://worldwide.espacenet.com/publicationDetails/biblio?CC={country}&NR={number}{kind}',
            {'publication_number': native_id, 'family_id': document.get('family-id'), 'publication_date': date}))
    searches = _elements(root, 'biblio-search')
    if not searches: raise ValueError('OPS response has no bibliographic search result')
    total = int(searches[0].attrib['total-result-count'])
    return records, total


def _epo_no_results(response):
    """Only this OPS search fault denotes an empty result, not a failed request."""
    if response.status_code != 404: return False
    try:
        fault = ET.fromstring(response.content)
    except ET.ParseError:
        return False
    return (_tag(fault) == 'fault'
            and [_text(e) for e in _elements(fault, 'code')] == ['SERVER.EntityNotFound']
            and [_text(e) for e in _elements(fault, 'message')] == ['No results found'])


_TOKENS, _TOKEN_LOCK = {}, threading.Lock()


def _epo_range(cursor: str) -> tuple[int, int]:
    start = 1 if cursor == '*' else int(cursor)
    if not 1 <= start <= 2000: raise ValueError('OPS result range exceeds 2,000; partition the query')
    return start, min(start + 99, 2000)


def ldh_query(search):
    """A Legal Data Hunter query is a JSON search request; Canary fixes the page size."""
    try:
        query = json.loads(search)
    except ValueError:
        raise ValueError('Legal Data Hunter queries must be a JSON object with q and namespace') from None
    if not isinstance(query, dict):
        raise ValueError('Legal Data Hunter queries must be a JSON object with q and namespace')
    unknown = set(query) - {'q', 'namespace', 'country', 'source', 'court', 'court_tier', 'jurisdiction',
                            'language', 'date_start', 'date_end', 'alpha'}
    if unknown:
        raise ValueError('Unsupported Legal Data Hunter query fields: ' + ', '.join(sorted(unknown)))
    if not isinstance(query.get('q'), str) or not query['q'].strip() or len(query['q']) > 10000:
        raise ValueError('Legal Data Hunter q must be 1-10,000 characters')
    if query.get('namespace') not in LDH_NAMESPACES:
        raise ValueError('Legal Data Hunter namespace must be case_law, legislation or doctrine')
    for name in ('country', 'source'):
        value = query.get(name)
        if name in query and (not isinstance(value, list) or not value
                              or any(not isinstance(v, str) or not v.strip() for v in value)):
            raise ValueError('Legal Data Hunter ' + name + ' must be a nonempty list of codes')
    for name in ('court', 'jurisdiction', 'language'):
        if name in query and (not isinstance(query[name], str) or not query[name].strip()):
            raise ValueError('Legal Data Hunter ' + name + ' must be a nonempty string')
    if 'court_tier' in query and (type(query['court_tier']) is not int or not 1 <= query['court_tier'] <= 3):
        raise ValueError('Legal Data Hunter court_tier must be 1, 2 or 3')
    for name in ('date_start', 'date_end'):
        if name in query and (not isinstance(query[name], str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', query[name])):
            raise ValueError('Legal Data Hunter ' + name + ' must be YYYY-MM-DD')
    if 'alpha' in query and (type(query['alpha']) not in (int, float) or not 0 <= query['alpha'] <= 1):
        raise ValueError('Legal Data Hunter alpha must be between 0 and 1')
    return dict(query, top_k=LDH_PAGE)


def ldh_date_restricted(search):
    """Whether a recorded Legal Data Hunter search limited documents by date."""
    try:
        query = json.loads(search)
    except (TypeError, ValueError):
        return False
    return isinstance(query, dict) and any(query.get(name) for name in ('date_start', 'date_end'))


def _ldh_identity(source, source_id):
    if (not isinstance(source, str) or not _LDH_SOURCE.fullmatch(source) or not isinstance(source_id, str)
            or not source_id.strip() or len(source_id) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in source_id)):
        raise ValueError('Invalid Legal Data Hunter document identifier')
    return source + '::' + source_id


def ldh_document_address(native_id):
    """The document endpoint, with source_id as a query field since it may contain / or #."""
    source, _, source_id = native_id.partition('::')
    match = _LDH_SOURCE.fullmatch(source)
    if not match or _ldh_identity(source, source_id) != native_id:
        raise ValueError('Invalid Legal Data Hunter document identifier')
    country, name = match.groups()
    return str(httpx.URL(LDH_API + '/documents/' + quote(country, safe='') + '/' + quote(name, safe=''),
                         params={'source_id': source_id}))


def _ldh_metadata(record):
    return {key: record[key] for key in _LDH_METADATA if record.get(key) not in (None, '', [], {})}


def ldh_record(hit, namespace):
    # Identity is source plus source_id; a hit's own id may be an opaque index key (ldh:v2:…).
    native_id = _ldh_identity(hit.get('source'), hit.get('source_id'))
    url = hit.get('url')
    official = url if isinstance(url, str) and re.match(r'https?://[^\s/]+', url) else None
    date = hit['date'] if isinstance(hit.get('date'), str) and hit['date'].strip() else None
    title = hit['title'] if isinstance(hit.get('title'), str) and hit['title'].strip() else native_id
    abstract = next((hit[k] for k in ('summary', 'snippet') if isinstance(hit.get(k), str) and hit[k].strip()), '')
    metadata = dict(_ldh_metadata(hit), legal_source=hit['source'], legal_source_id=hit['source_id'],
                    document_class=namespace, official_url=official,
                    **({'search_hit_id': hit['id']} if isinstance(hit.get('id'), str) and hit['id'] != native_id else {}))
    return _work('legaldatahunter', native_id, title, abstract, date, official or ldh_document_address(native_id), metadata)


def ldh_text(record):
    """Deterministic citable text: recorded metadata lines, then the document text exactly as supplied."""
    lines = [key + ': ' + (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
             for key in _LDH_RENDERED for value in [record.get(key)] if value not in (None, '', [], {})]
    return '\n'.join(lines) + '\n\n' + record['text']


class Client:
    def __init__(self, http, root):
        self.http, self.root = http, root

    def _ldh_headers(self):
        from .coverage_runtime import _operator_setting
        configured(self.root, ['legaldatahunter'])
        return {'Authorization': 'Bearer ' + _operator_setting(self.root, LDH_KEY), 'Accept': 'application/json'}

    def _headers(self):
        from .coverage_runtime import _operator_setting
        configured(self.root, ['epo'])
        key, secret = (_operator_setting(self.root, name) for name in ('EPO_OPS_KEY', 'EPO_OPS_SECRET'))
        identity = hashlib.sha256((key + ':' + secret).encode()).hexdigest()
        with _TOKEN_LOCK:
            token, expires = _TOKENS.get(identity, ('', 0))
            if expires <= time.monotonic():
                response = self.http.post('https://ops.epo.org/3.2/auth/accesstoken',
                    auth=(key, secret), data={'grant_type': 'client_credentials'})
                response.raise_for_status()
                body = response.json()
                token = body['access_token']
                _TOKENS[identity] = token, time.monotonic() + max(0, int(body.get('expires_in', 1200)) - 30)
        return {'Authorization': 'Bearer ' + token, 'Accept': 'application/xml'}

    @staticmethod
    def request(provider, search, cursor):
        if provider == 'clinicaltrials':
            params = {'query.term': search, 'pageSize': 100, 'countTotal': 'true', 'format': 'json'}
            if cursor != '*': params['pageToken'] = cursor
            return 'https://clinicaltrials.gov/api/v2/studies', params
        if provider == 'osf':
            params = {'cardSearchText': search, 'cardSearchFilter[resourceType]': 'Registration',
                      'page[size]': 100, 'acceptMediatype': 'application/json'}
            if cursor != '*': params['page[cursor]'] = cursor
            return 'https://share.osf.io/trove/index-card-search', params
        if provider == 'legaldatahunter':
            if cursor != '*': raise ValueError('Legal Data Hunter returns a single ranked page')
            return LDH_API + '/search', ldh_query(search)
        if provider != 'epo': raise ValueError('Unsupported source')
        start, end = _epo_range(cursor)
        return 'https://ops.epo.org/3.2/rest-services/published-data/search/biblio', {'q': search, 'Range': f'{start}-{end}'}

    def search(self, provider, search, cursor):
        address, params = self.request(provider, search, cursor)
        if provider == 'clinicaltrials':
            response = self.http.get(address, params=params)
            response.raise_for_status()
            body = response.json()
            total = body.get('totalCount')
            if ((total is not None and (type(total) is not int or total < 0))
                    or (cursor == '*' and total is None)
                    or not isinstance(body.get('studies', []), list) or total and not body.get('studies')):
                raise ValueError('Invalid ClinicalTrials.gov search response')
            return response, [clinical_record(d) for d in body.get('studies', [])], body.get('nextPageToken'), body.get('totalCount'), None
        if provider == 'osf':
            response = self.http.get(address, params=params)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body.get('data'), list): raise ValueError('Invalid OSF search response')
            next_url = body.get('links', {}).get('next')
            next_cursor = None
            if next_url:
                parsed = urlsplit(next_url)
                if parsed.scheme != 'https' or parsed.netloc != 'share.osf.io' or parsed.path != '/trove/index-card-search':
                    raise ValueError('Invalid OSF pagination link')
                next_cursor = parse_qs(parsed.query).get('page[cursor]', [None])[0]
                if not next_cursor: raise ValueError('OSF pagination link has no cursor')
            return response, [osf_record(d) for d in body.get('data', [])], next_cursor, body.get('meta', {}).get('total'), None
        if provider == 'legaldatahunter':
            response = self.http.post(address, json=params, headers=self._ldh_headers())
            response.raise_for_status()
            body = response.json()
            hits = body.get('hits') if isinstance(body, dict) else None
            if not isinstance(hits, list) or len(hits) > LDH_PAGE or body.get('namespace') not in (None, params['namespace']):
                raise ValueError('Invalid Legal Data Hunter search response')
            rows = [ldh_record(hit, params['namespace']) for hit in hits]
            # total_hits counts the returned page, not every match, so the number matched stays unknown.
            limitation = ('Legal Data Hunter returned its 100-document ranking cap; narrow or partition this query'
                          if len(hits) == LDH_PAGE else None)
            return response, rows, None, None, limitation
        end = _epo_range(cursor)[1]
        response = self.http.get(address, params=params, headers=self._headers())
        if _epo_no_results(response):
            return response, [], None, 0, None
        response.raise_for_status()
        rows, total = epo_records(response.content)
        more = bool(rows) and end < total
        limitation = 'OPS 2,000-result limit reached; partition this query' if more and end == 2000 else None
        return response, rows, str(end + 1) if more and not limitation else None, total, limitation

    def fetch(self, work):
        provider, native_id = work['adapter'], work['source_metadata']['native_id']
        if work['id'] != identifier(provider, native_id): raise ValueError('Source identity changed')
        if provider == 'clinicaltrials':
            if not re.fullmatch(r'NCT\d{8}', native_id): raise ValueError('Invalid trial identifier')
            response = self.http.get('https://clinicaltrials.gov/api/v2/studies/' + native_id)
            response.raise_for_status()
            fresh = clinical_record(response.json())
            if fresh['id'] != work['id']: raise ValueError('Retrieved trial identity differs')
            work['source_metadata'] = fresh['source_metadata']
            return (response.content, 'application/json', str(response.request.url)), False
        documents, missing = [], []
        if provider == 'osf':
            if not re.fullmatch(r'[a-z0-9]{5,16}', native_id): raise ValueError('Invalid registration identifier')
            response = self.http.get('https://api.osf.io/v2/registrations/' + native_id + '/')
            response.raise_for_status()
            record = response.json()['data']
            if record['id'] != native_id or record['attributes'].get('public') is not True:
                raise ValueError('OSF registration identity/access mismatch')
            documents.append(_document('registration', response))
            attributes = record['attributes']
            work['source_metadata'].update(date_registered=attributes.get('date_registered'),
                date_modified=attributes.get('date_modified'), withdrawn=attributes.get('withdrawn'),
                record_date=attributes.get('date_modified'),
                registration_supplement=attributes.get('registration_supplement'),
                associated_article_doi=attributes.get('article_doi'))
            schema_id = (record.get('relationships', {}).get('registration_schema', {}).get('data') or {}).get('id')
            if schema_id:
                if not re.fullmatch(r'[a-f0-9]{24}', schema_id): raise ValueError('Invalid OSF schema identifier')
                schema = self.http.get('https://api.osf.io/v2/schemas/registrations/' + schema_id + '/')
                if schema.status_code == 200:
                    if schema.json().get('data', {}).get('id') != schema_id: raise ValueError('OSF schema identity mismatch')
                    documents.append(_document('registration_schema', schema))
                else: missing.append('Registration form schema unavailable: HTTP ' + str(schema.status_code))
        elif provider == 'epo':
            if not re.fullmatch(r'[A-Z]{2}\.[A-Za-z0-9]+\.[A-Z][0-9]?', native_id): raise ValueError('Invalid patent identifier')
            url = 'https://ops.epo.org/3.2/rest-services/published-data/publication/docdb/' + native_id
            for section in ('description', 'claims'):
                response = self.http.get(url + '/' + section, headers=self._headers())
                if response.status_code == 404:
                    missing.append(section + ': not available from OPS')
                    continue
                response.raise_for_status()
                tree = ET.fromstring(response.content)
                expected = native_id.split('.')
                for document in _elements(tree, 'fulltext-document'):
                    if any(document.get(field) and document.get(field) != value
                           for field, value in zip(('country', 'doc-number', 'kind'), expected)):
                        raise ValueError('OPS full-text publication identity differs')
                if not _elements(tree, section):
                    missing.append(section + ': no readable section returned')
                    continue
                documents.append(_document(section, response))
            if not documents: raise ValueError('OPS has no machine-readable description or claims for this publication')
            work['source_metadata']['retrieved_sections'] = [d['section'] for d in documents]
        elif provider == 'legaldatahunter':
            response = self.http.get(ldh_document_address(native_id), headers=self._ldh_headers())
            response.raise_for_status()
            record = response.json()
            if not isinstance(record, dict) or _ldh_identity(record.get('source'), record.get('source_id')) != native_id:
                raise ValueError('Legal Data Hunter document identity differs')
            if not isinstance(record.get('text'), str) or not record['text'].strip():
                raise ValueError('Legal Data Hunter returned no document text')
            documents.append(_document('document', response))
            work['source_metadata'].update(_ldh_metadata(record))
            if record.get('data_type') in LDH_NAMESPACES:
                work['source_metadata']['document_class'] = record['data_type']
        else:
            raise ValueError('Unsupported source')
        work['source_metadata']['content_limitations'] = missing
        snapshot = {'format': 'canary.source-snapshot', 'version': 1, 'provider': provider,
                    'documents': documents, 'missing': missing}
        return (json.dumps(snapshot, ensure_ascii=False).encode(), 'application/json', work['record_url']), False


def _document(section, response):
    return {'section': section, 'url': str(response.request.url),
            'body_sha256': hashlib.sha256(response.content).hexdigest(), 'body': response.content.decode('utf-8')}


def extract(raw, kind, work):
    if kind != 'application/json': raise ValueError('Unexpected optional source representation')
    data = json.loads(raw)
    heading = f"{LABELS[work['adapter']]} — {work['source_kind']}\n{work['record_url']}"
    blocks = [heading, LIMITATIONS[work['adapter']]]
    if work['adapter'] == 'clinicaltrials':
        blocks += [name + ':\n' + json.dumps(value, ensure_ascii=False, indent=2) for name, value in data.items()]
    else:
        if data.get('format') != 'canary.source-snapshot' or data.get('provider') != work['adapter']:
            raise ValueError('Invalid provider response snapshot')
        for document in data['documents']:
            body = document['body'].encode('utf-8')
            if hashlib.sha256(body).hexdigest() != document['body_sha256']:
                raise ValueError('Provider response hash mismatch')
            if work['adapter'] == 'epo':
                root = ET.fromstring(body)
                sections = _elements(root, document['section'])
                content = '\n\n'.join(ET.tostring(s, encoding='unicode') for s in sections)
            elif work['adapter'] == 'legaldatahunter':
                content = ldh_text(json.loads(body))
            else:
                content = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
            blocks.append(document['section'] + '\n' + document['url'] + '\n' + content)
        blocks += data.get('missing', [])
    return '\n\n'.join(blocks), 0, [], 'json'


def status(workspace, sources, progress):
    from .coverage_runtime import catalog, write
    from .candidate_index import CandidateIndex
    with CandidateIndex(workspace) as index:
        counts = {name: 0 for name in sources}
        for work in index.records():
            if work.get('adapter') in counts: counts[work['adapter']] += 1
    references = catalog(workspace)
    result = []
    for name in sources:
        queries = {q: s for q, s in progress.get('queries', {}).items() if s.get('source') == name}
        failures = [s['failure'] for s in queries.values() if s.get('failure')]
        state = ('not_searched' if not queries else 'complete' if all(s.get('complete') for s in queries.values())
                 else 'failed' if failures and not counts[name] else 'incomplete')
        result.append({'source': name, 'label': LABELS[name], 'status': state, 'query_ids': list(queries),
            'candidates': counts[name], 'retrieved': sum(r.get('adapter') == name for r in references),
            'limitations': LIMITATIONS[name], 'failures': failures})
    write(workspace / 'additional-sources.json', result)
    return result


def _rate_headers(response):
    return {k: v for k, v in response.headers.items()
            if k.lower().startswith(('x-throttling', 'x-individualquota', 'x-registeredquota',
                                     'x-registeredpayingquota', 'x-ratelimit-'))
            or k.lower() in ('retry-after', 'x-rejection-reason')}


def discover_query(workspace, root, http, index, query, state, pages, search_round):
    from .coverage_runtime import append, event, now
    provider = query['source']
    source = Client(http, root)
    seen = set()
    for page_index in range(pages):
        cursor = state['cursor']
        if cursor is None: break  # A provider result cap remains explicitly incomplete.
        if cursor in seen:
            state.update(complete=False, truncated=True, failure='Provider repeated a pagination cursor')
            break
        seen.add(cursor)
        started = time.monotonic()
        receipt = {'round': search_round, 'page_limit': pages, 'source': provider, 'query_id': query['id'], 'search': query['search'],
                   'page': state['pages'] + 1, 'requested_at': now(), 'status': None}
        try:
            address, params = Client.request(provider, query['search'], cursor)
            if provider == 'legaldatahunter':  # A JSON POST body, recorded as sent.
                receipt.update(submitted=address, request_body=params)
            else:
                receipt['submitted'] = paper_address(httpx.URL(address, params=params))
            response, rows, next_cursor, matched, limitation = source.search(provider, query['search'], cursor)
            receipt.update(status=response.status_code, url=request_address(response.request.url),
                rate_headers=_rate_headers(response))
            if next_cursor == cursor: raise ValueError('Provider repeated a pagination cursor')
            extension = 'xml' if provider == 'epo' else 'json'
            path = workspace / 'search-responses' / f'{query["id"]}-{state["pages"] + 1:04}.{extension}'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(response.content)
            returned = index.add_page(rows, query['id'], search_round, state['pages'] + 1)
            receipt.update(retrieved=returned, matched=matched)
            state.update(pages=state['pages'] + 1, cursor=next_cursor, matched=matched if matched is not None else state.get('matched'),
                         complete=next_cursor is None and not limitation, truncated=bool(next_cursor or limitation))
            state.pop('failure', None)
            if limitation: state['failure'] = limitation
            if limitation or state['complete'] or page_index + 1 == pages:
                receipt['ended'] = limitation or ('The source returned its final page.' if state['complete']
                                                  else 'Reached the page limit for this round.')
            event(workspace, 'search_page', source=provider, query_id=query['id'], page=state['pages'],
                  candidates=index.count(), complete=state['complete'])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, ET.ParseError) as error:
            code = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            # Never persist authorization headers, tokens or response bodies from auth errors.
            reason = f'HTTP {code}' if code is not None else type(error).__name__ + ': ' + str(error)
            receipt.update(status=code, error=reason)
            if isinstance(error, httpx.HTTPStatusError):
                receipt['rate_headers'] = _rate_headers(error.response)
            state.update(complete=False, truncated=True, failure=reason)
            event(workspace, 'search_failed', source=provider, query_id=query['id'], error=reason)
        finally:
            receipt['seconds'] = round(time.monotonic() - started, 3)
            append(workspace / 'additional-source-requests.jsonl', receipt)
        if state.get('complete') or state.get('failure'): break
