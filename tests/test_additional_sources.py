"""Synthetic provider contracts; live research has separate operational receipts."""
import hashlib
import json
import threading
from pathlib import Path

import httpx
import jsonschema
import pytest

from canary import api_contract, bundle_connectors, cli, coverage_export, dashboard, research_bundle, research_spec
from canary import coverage_runtime as engine, source_adapters as adapters
from canary.candidate_index import CandidateIndex
from canary.claim_freshness import unknown
from test_coverage_evidence_ui import run_dashboard


TRIAL = {'protocolSection': {
    'identificationModule': {'nctId': 'NCT00000001', 'briefTitle': 'Synthetic clinical registry fixture'},
    'descriptionModule': {'briefSummary': 'Synthetic protocol description. ' * 30},
    'statusModule': {'overallStatus': 'COMPLETED', 'lastUpdatePostDateStruct': {'date': '2026-01-02'}},
    'referencesModule': {'references': [{'pmid': '1234', 'type': 'RESULT'}]}},
    'hasResults': True, 'resultsSection': {'outcomeMeasuresModule': {'outcomeMeasures': [
        {'title': 'Synthetic outcome', 'timeFrame': '12 weeks', 'groups': [{'id': 'G1', 'title': 'Synthetic arm'}],
         'denoms': [{'units': 'participants', 'counts': [{'groupId': 'G1', 'value': '12'}]}],
         'classes': [{'categories': [{'measurements': [{'groupId': 'G1', 'value': '4.2', 'spread': '0.6'}]}]}]}]}}}
OSF = {'@id': 'https://osf.io/abc12', 'resourceType': [{'@id': 'Registration'}],
       'title': [{'@value': 'Synthetic registered plan'}], 'description': [{'@value': 'Planned synthetic analysis.'}],
       'dateModified': [{'@value': '2026-01-03'}]}
REGISTRATION = {'data': {'id': 'abc12', 'attributes': {'public': True, 'title': 'Synthetic registered plan',
    'description': 'Synthetic study plan, not findings. ' * 25, 'date_registered': '2026-01-01',
    'date_modified': '2026-01-03', 'withdrawn': False, 'registration_supplement': 'Synthetic fixture form',
    'registered_meta': {'q1': {'value': 'We plan this analysis.'}}},
    'relationships': {'registration_schema': {'data': {'id': 'a' * 24}}}}}
PATENT = b'''<world-patent-data><biblio-search total-result-count="1"><exchange-documents>
<exchange-document country="EP" doc-number="1234567" kind="A1" family-id="999">
<bibliographic-data><publication-reference><document-id><date>20260104</date></document-id></publication-reference>
<invention-title lang="en">Synthetic patent disclosure</invention-title></bibliographic-data>
<abstract lang="en"><p>Synthetic disclosure abstract.</p></abstract></exchange-document>
</exchange-documents></biblio-search></world-patent-data>'''
LEGAL_HIT = {'id': 'EU/CURIA::62015CJ0219', 'source': 'EU/CURIA', 'source_id': '62015CJ0219', 'score': 0.02,
             'title': 'Case C-219/15', 'snippet': 'Synthetic judgment snippet on a notified body.',
             'url': 'https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62015CJ0219', 'country': 'EU',
             'court': 'Court of Justice', 'court_tier': 1, 'date': '2017-02-16', 'ecli': None}
LEGAL_DOC = {'source': 'EU/CURIA', 'source_id': '62015CJ0219', 'data_type': 'case_law',
             'title': 'Case C-219/15, Synthetic applicant v Synthetic notified body',
             'text': 'Synthetic judgment text on the obligations of a notified body. ' * 20,
             'url': 'https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62015CJ0219', 'date': '2017-02-16',
             'country': 'EU', 'court': 'Court of Justice', 'court_tier': 1, 'licence_notice': None, 'meta': {}}
LEGAL_SEARCH = json.dumps({'q': 'synthetic', 'namespace': 'case_law', 'country': ['EU']})


def plan(*providers):
    return {'question': 'Synthetic optional source question?', 'concepts': [], 'outcomes': [], 'conditions': [],
            'coverage_aspects': [], 'eligibility': {},
            'queries': [{'id': 'q' + str(i), 'source': p,
                         'search': {'epo': 'ta=synthetic', 'legaldatahunter': LEGAL_SEARCH}.get(p, 'synthetic')}
                        for i, p in enumerate(('openalex', *providers))]}


def mock_provider(request):
    host, path = request.url.host, request.url.path
    if host == 'api.openalex.org':
        return httpx.Response(200, json={'results': [], 'meta': {'count': 0, 'next_cursor': None}})
    if host == 'clinicaltrials.gov':
        return httpx.Response(200, json={'studies': [TRIAL], 'totalCount': 1} if path.endswith('/studies') else TRIAL)
    if host == 'share.osf.io':
        assert request.url.params['cardSearchFilter[resourceType]'] == 'Registration'
        return httpx.Response(200, json={'data': [OSF], 'meta': {'total': 1}, 'links': {}})
    if host == 'api.osf.io':
        return httpx.Response(200, json={'data': {'id': 'a' * 24, 'attributes': {'schema': {'q1': 'Synthetic analysis question?'}}}}
                              if '/schemas/' in path else REGISTRATION)
    if host == 'legaldatahunter.com':
        assert request.headers['Authorization'] == 'Bearer synthetic-ldh-key'
        if request.method == 'POST' and path == '/v1/search':
            body = json.loads(request.content)
            assert body['top_k'] == adapters.LDH_PAGE and body['namespace'] in adapters.LDH_NAMESPACES
            return httpx.Response(200, headers={'x-ratelimit-remaining-minute': '599', 'set-cookie': 'private-cookie=1'},
                json={'query': body['q'], 'hits': [LEGAL_HIT], 'total_hits': 1, 'alpha': 0.7,
                      'namespace': body['namespace'], 'elapsed_ms': 1})
        assert path == '/v1/documents/EU/CURIA' and request.url.params['source_id'] == '62015CJ0219'
        return httpx.Response(200, json=LEGAL_DOC)
    assert host == 'ops.epo.org'
    if path.endswith('/accesstoken'):
        assert request.headers['Authorization'].startswith('Basic ')
        return httpx.Response(200, json={'access_token': 'synthetic-token', 'expires_in': '1200'})
    assert request.headers['Authorization'] == 'Bearer synthetic-token'
    if '/search/' in path: return httpx.Response(200, content=PATENT)
    section = path.rsplit('/', 1)[-1]
    return httpx.Response(200, content=(f'<world-patent-data><{section} lang="en"><p>' +
        f'Synthetic {section}, not independent validation. ' * 25 + f'</p></{section}></world-patent-data>').encode())


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv('EPO_OPS_KEY', 'synthetic-ops-key')
    monkeypatch.setenv('EPO_OPS_SECRET', 'synthetic-ops-secret')
    monkeypatch.setenv('LEGAL_DATA_HUNTER_API_KEY', 'synthetic-ldh-key')
    adapters._TOKENS.clear()
    workspace = tmp_path / 'run'; workspace.mkdir()
    packet = research_spec.compile_mapping({'question': plan()['question'],
        'retrieval': {'additional_sources': list(adapters.NAMES), 'target_papers': 1}})
    research_bundle.initialize(workspace, packet)
    engine.write(workspace / 'run.json', {'question': plan()['question'], 'minimum_papers': 1,
                                        'additional_sources': list(adapters.NAMES), 'status': 'researching'})
    engine.write(workspace / 'draft.json', plan(*adapters.NAMES))
    return workspace


def discover(workspace, handler=mock_provider, pages=1):
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return engine.discover(workspace, workspace / 'draft.json', root=workspace.parent, client=client, pages=pages)


def test_defaults_unchanged_and_selected_sources_share_the_http_contract():
    plain = research_spec.compile_mapping({'question': 'Q?'})
    explicit_empty = research_spec.compile_mapping({'question': 'Q?', 'retrieval': {'additional_sources': []}})
    assert plain['resolved'] == explicit_empty['resolved']
    assert plain['spec_sha256'] == explicit_empty['spec_sha256']
    assert 'additional_sources' not in plain['resolved']['retrieval']
    schema = api_contract.document()['components']['schemas']['ResearchDeclaration']
    for sources in ([], ['clinicaltrials'], list(adapters.NAMES)):
        packet = research_spec.compile_mapping({'question': 'Q?', 'retrieval': {'additional_sources': sources}})
        assert research_spec.verify_compiled(packet) == packet
        jsonschema.Draft202012Validator(schema).validate(packet['resolved'])
    for value in ('osf', ['unknown'], ['osf', 'osf'], [False], None):
        with pytest.raises(research_spec.CompileError):
            research_spec.compile_mapping({'question': 'Q?', 'retrieval': {'additional_sources': value}})
    with pytest.raises(research_spec.CompileError):
        research_spec.compile_mapping({'question': 'Q?', 'retrieval': {'corpus': 'local_text',
            'local_text': {'directory': '/fixture'}, 'additional_sources': ['osf']}})


def test_federated_discovery_acquisition_and_hash_bound_records(workspace):
    progress = discover(workspace)
    assert progress['complete'] and progress['keyword_requests'] == 1
    assert {r['source']: r['status'] for r in progress['additional_sources']} == dict.fromkeys(adapters.NAMES, 'complete')
    with CandidateIndex(workspace) as index:
        works = list(index.records())
    assert len(works) == len(adapters.NAMES) and {w['source_kind'] for w in works} == set(adapters.KINDS.values())
    assert all(engine.SOURCE_ID.fullmatch(w['id']) for w in works)
    receipts = engine.acquire(workspace, [w['id'] for w in works], root=workspace.parent,
                              transport=httpx.MockTransport(mock_provider))
    assert {r['status'] for r in receipts} == {'source_retrieved'}
    for reference in engine.catalog(workspace):
        assert reference['full_text_status'] == 'record_requires_source_verification'
        raw = (workspace / reference['file']).read_bytes()
        text = (workspace / reference['text_file']).read_text()
        assert reference['body_sha256'] == hashlib.sha256(raw).hexdigest()
        assert reference['text_sha256'] == hashlib.sha256(text.encode()).hexdigest()
        passages = engine.source(workspace, reference['id'], limit=100)
        assert passages and all(text[p['start']:p['end']] == p['text'] for p in passages)
    all_metadata = '\n'.join(p.read_text() for p in workspace.rglob('*.json'))
    assert all(secret not in all_metadata for secret in ('synthetic-ops-secret', 'synthetic-token', 'synthetic-ldh-key'))
    legal = next(r for r in engine.catalog(workspace) if r['adapter'] == 'legaldatahunter')
    assert legal['record_url'] == LEGAL_HIT['url'] and legal['source_kind'] == 'legal_document'
    assert legal['source_metadata']['document_class'] == 'case_law' and legal['source_metadata']['court'] == 'Court of Justice'
    text = (workspace / legal['text_file']).read_text()
    assert text.startswith('Legal Data Hunter — legal_document\n' + LEGAL_HIT['url'])
    assert 'court: Court of Justice\n' in text and text.endswith(LEGAL_DOC['text'])
    requests = [json.loads(line) for line in (workspace / 'additional-source-requests.jsonl').read_text().splitlines()]
    sent = next(r for r in requests if r['source'] == 'legaldatahunter')
    assert sent['submitted'] == 'https://legaldatahunter.com/v1/search' and sent['request_body']['top_k'] == 100
    assert sent['rate_headers'] == {'x-ratelimit-remaining-minute': '599'}
    statuses = engine.read(workspace / 'additional-sources.json')
    assert all(r['retrieved'] == 1 for r in statuses)


def test_provider_failure_does_not_suppress_other_sources_or_claim_completeness(workspace):
    def handler(request):
        if request.url.host == 'api.openalex.org': return httpx.Response(429, headers={'Retry-After': '3600'})
        if request.url.host == 'clinicaltrials.gov': return httpx.Response(503)
        return mock_provider(request)
    progress = discover(workspace, handler)
    assert not progress['complete']
    statuses = {r['source']: r for r in progress['additional_sources']}
    assert statuses['clinicaltrials']['status'] == 'failed'
    assert statuses['osf']['status'] == statuses['epo']['status'] == 'complete'
    assert 'HTTP 503' in statuses['clinicaltrials']['failures']
    assert 'q0' in progress['pending_query_ids'] and 'q1' in progress['pending_query_ids']


def test_ops_zero_total_is_complete_without_inventing_documents(workspace):
    def handler(request):
        if request.url.host == 'ops.epo.org' and '/search/' in request.url.path:
            return httpx.Response(200, content=b'<world-patent-data><biblio-search total-result-count="0"/></world-patent-data>')
        return mock_provider(request)
    progress = discover(workspace, handler)
    epo = next(s for s in progress['additional_sources'] if s['source'] == 'epo')
    assert epo['status'] == 'complete' and epo['candidates'] == 0 and epo['failures'] == []
    assert progress['queries']['q2']['matched'] == 0


def test_ops_live_no_results_fault_is_complete_without_hiding_other_404s(workspace):
    fault = b'<fault xmlns="http://ops.epo.org"><code>SERVER.EntityNotFound</code><message>No results found</message></fault>'
    def handler(request):
        if request.url.host == 'ops.epo.org' and '/search/' in request.url.path:
            return httpx.Response(404, content=fault)
        return mock_provider(request)
    progress = discover(workspace, handler)
    epo = next(s for s in progress['additional_sources'] if s['source'] == 'epo')
    assert epo['status'] == 'complete' and epo['candidates'] == 0 and epo['failures'] == []
    assert progress['queries']['q2']['matched'] == 0
    assert progress['queries']['q2']['cursor'] is None
    assert (workspace / 'search-responses/q2-0001.xml').read_bytes() == fault
    for other in (fault.replace(b'No results found', b'Publication not found'),
                  fault.replace(b'SERVER.EntityNotFound', b'CLIENT.NotFound')):
        response = httpx.Response(404, content=other)
        assert adapters._epo_no_results(response) is False


@pytest.mark.parametrize('code', [403, 404, 429, 503])
def test_ops_rejection_stays_incomplete_and_retains_only_public_rate_headers(workspace, code):
    headers = {'X-Throttling-Control': 'ops: red', 'X-Rejection-Reason': 'RegisteredQuotaPerWeek',
               'X-RegisteredQuotaPerWeek-Used': '4294967296', 'Retry-After': '60',
               'Authorization': 'Bearer private-response-token', 'Set-Cookie': 'private-cookie'}
    def handler(request):
        if request.url.host == 'ops.epo.org' and '/search/' in request.url.path:
            return httpx.Response(code, headers=headers, text='private-error-body')
        return mock_provider(request)
    progress = discover(workspace, handler)
    statuses = {s['source']: s for s in progress['additional_sources']}
    assert statuses['epo']['status'] == 'failed' and statuses['epo']['candidates'] == 0
    assert statuses['epo']['failures'] == [f'HTTP {code}']
    assert statuses['clinicaltrials']['status'] == statuses['osf']['status'] == 'complete'
    query = progress['queries']['q2']
    assert query['cursor'] == '*' and query['pages'] == 0 and not query['complete']
    receipts = [json.loads(line) for line in (workspace / 'additional-source-requests.jsonl').read_text().splitlines()]
    receipt = next(r for r in receipts if r['source'] == 'epo')
    assert receipt['rate_headers'] == {k.lower(): v for k, v in headers.items()
                                      if k not in ('Authorization', 'Set-Cookie')}
    persisted = '\n'.join(p.read_text() for p in workspace.rglob('*')
                          if p.is_file() and p.suffix in ('.json', '.jsonl', '.xml'))
    assert all(secret not in persisted for secret in ('private-response-token', 'private-cookie', 'private-error-body'))


@pytest.mark.parametrize('disabled', adapters.NAMES)
def test_supported_but_disabled_provider_is_rejected_before_discovery(workspace, disabled):
    record = engine.read(workspace / 'run.json')
    record['additional_sources'].remove(disabled)
    engine.write(workspace / 'run.json', record)
    def unexpected_request(request):
        pytest.fail('A rejected plan must not contact a provider')
    with pytest.raises(ValueError, match='Query requests a source not enabled for this run'):
        discover(workspace, unexpected_request)
    assert not (workspace / 'question-plan.json').exists()
    assert not (workspace / 'search-progress.json').exists()


@pytest.mark.parametrize('missing', ('openalex', *adapters.NAMES))
def test_initial_plan_must_cover_every_enabled_provider_before_discovery(workspace, missing):
    draft = plan(*adapters.NAMES)
    draft['queries'] = [q for q in draft['queries'] if q['source'] != missing]
    engine.write(workspace / 'draft.json', draft)
    def unexpected_request(request):
        pytest.fail('An incomplete initial plan must not contact a provider')
    with pytest.raises(ValueError, match='Initial plan must include each enabled source: ' + missing):
        discover(workspace, unexpected_request)
    assert not (workspace / 'question-plan.json').exists()
    assert not (workspace / 'search-progress.json').exists()


def test_committed_query_history_cannot_change_provider(workspace):
    discover(workspace)
    committed = (workspace / 'question-plan.json').read_bytes()
    wrong = plan(*adapters.NAMES); wrong['queries'][1]['source'] = 'osf'; wrong['queries'][1]['search'] = 'different'
    engine.write(workspace / 'draft.json', wrong)
    with pytest.raises(ValueError, match='Change a query ID'): discover(workspace)
    assert (workspace / 'question-plan.json').read_bytes() == committed


def test_provider_pagination_and_result_caps_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv('EPO_OPS_KEY', 'synthetic-ops-key'); monkeypatch.setenv('EPO_OPS_SECRET', 'synthetic-ops-secret')
    def handler(request):
        response = mock_provider(request)
        if request.url.host == 'ops.epo.org' and '/search/' in request.url.path:
            response = httpx.Response(200, content=PATENT.replace(b'total-result-count="1"', b'total-result-count="2500"'))
        return response
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        _, rows, cursor, total, reason = adapters.Client(http, tmp_path).search('epo', 'ta=synthetic', '1901')
    assert rows and cursor is None and total == 2500 and '2,000' in reason
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        'data': [], 'links': {'next': 'https://private.invalid/trove/index-card-search?page[cursor]=bad'}}))) as http:
        with pytest.raises(ValueError, match='pagination link'):
            adapters.Client(http, tmp_path).search('osf', 'synthetic', '*')


def test_payload_and_resolvent_preserve_source_semantics_and_do_not_count_plans_as_papers(workspace):
    discover(workspace)
    with CandidateIndex(workspace) as index: works = list(index.records())
    engine.acquire(workspace, [w['id'] for w in works], root=workspace.parent,
                   transport=httpx.MockTransport(mock_provider))
    references = engine.catalog(workspace)
    reviews, evidence, claims = [], [], []
    for i, reference in enumerate(references, 1):
        passage = engine.source(workspace, reference['id'], limit=1)[0]
        reviews.append({'work_id': reference['id'], 'eligibility': 'supporting', 'passage_ids_read': [passage['id']],
            'investigated_sections': ['Synthetic complete source record'], 'substantive_review_note': 'Inspected this synthetic source record.'})
        evidence.append({'id': f'E{i}', 'passage_ids': [passage['id']], 'relation': 'qualifies', 'interpretation': 'Synthetic source attribution.'})
        claims.append({'id': f'C{i}', 'text': 'Synthetic attributed record statement.', 'kind': 'author_interpretation',
                       'evidence_ids': [f'E{i}'], 'study_result_ids': [], 'uncertainty': {'class': 'high', 'score': 3}, 'freshness': unknown()})
    engine.write(workspace / 'selection.json', {'selected_for_review_ids': [r['id'] for r in references]})
    engine.write(workspace / 'reviewed-papers.json', reviews)
    engine.write(workspace / 'scarcity.json', {'reason': 'Synthetic fixture contains registry records and a patent, no papers.'})
    engine.write(workspace / 'investigation.json', {'claims': claims, 'evidence': evidence, 'executive_summary': [], 'study_results': []})
    payload = engine.bind_payload(workspace)
    assert payload['mechanical_audit']['pass']
    assert payload['accounting']['substantively_reviewed_publications'] == 0
    assert payload['accounting']['additional_documents_reviewed'] == len(adapters.NAMES)
    assert payload['accounting']['minimum_met'] is False
    engine.write(workspace / 'reviewed-papers.json', [dict(r, eligibility='uncertain') for r in reviews])
    uncertain = engine.bind_payload(workspace)['accounting']
    assert (uncertain['uncertain_publications'], uncertain['uncertain_publication_ids']) == (0, [])
    engine.write(workspace / 'reviewed-papers.json', reviews)
    engine.bind_payload(workspace)
    engine.write(workspace / 'run.json', dict(engine.read(workspace / 'run.json'), status='complete'))
    view = coverage_export.export_bundle(workspace)
    assert view['coverage']['reviewed_papers'] == 0 and view['coverage']['additional_documents_reviewed'] == len(adapters.NAMES)
    assert all('openalex.org/S' not in r['paper']['url'] for r in view['answer']['references'])
    assert {r['paper']['extra']['source_kind'] for r in view['answer']['references']} == set(adapters.KINDS.values())
    research_bundle.seal(workspace)
    handoff = bundle_connectors.export(workspace, 'resolvent', representation='expanded')
    schema = json.loads((Path(__file__).parent / 'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.Draft202012Validator(schema).validate(handoff)
    assert {s['kind'] for s in handoff['sources']} == {'publication', 'web'}
    assert len(handoff['method_metadata']['source_metadata']) == len(adapters.NAMES)
    assert next(s['kind'] for s in handoff['sources'] if json.loads(s['locator'])['adapter'] == 'legaldatahunter') == 'web'
    assert 'legal texts state what a law provides' in handoff['handoff']['summary']
    assert 'OSF study plans do not establish findings' in handoff['handoff']['summary']
    for source in handoff['sources']:
        locator = json.loads(source['locator'])
        assert locator['source_kind'] in adapters.KINDS.values()
        assert source['excerpt'] == (workspace / locator['text_file']).read_text()[locator['start']:locator['end']]
    assert all(e['independent'] is False for e in handoff['evidence'])
    from canary import compact_bundle
    from scripts.verify_resolvent_receiver import verify_archive
    import io
    (workspace / '.run-reservation').touch()
    manifest = compact_bundle.retain(workspace)
    archive = io.BytesIO(); research_bundle.archive(workspace, archive)
    compact = bundle_connectors.export(workspace, 'resolvent')
    assert verify_archive(manifest, archive.getvalue(), compact) == len(handoff['sources'])
    assert compact['sources'] == handoff['sources']
    for reference in view['answer']['references']:
        context = dashboard.source_context(workspace, reference['id'], key='fixture')
        assert context['scope'] == 'excerpts' and context['text_available']
        assert context['text_complete'] is False and context['source_bytes_retained'] is False
        assert 'Full-paper' not in context['warning']
        assert adapters.LIMITATIONS[reference['paper']['extra']['adapter']] in context['warning']


@pytest.mark.parametrize('state', ('planning', 'cancelled', 'failed'))
def test_ui_keeps_unsearched_requested_sources_visible_in_both_views(workspace, tmp_path, state):
    record = dict(engine.read(workspace / 'run.json'), status=state)
    engine.write(workspace / 'run.json', record)
    assert not (workspace / 'additional-sources.json').exists()
    views = [dashboard.question_research_bundle(workspace, record), coverage_export.export_bundle(workspace)]
    for view in views:
        assert view['coverage']['additional_sources'] == []
        view['compiled_bundle'] = research_bundle.read(workspace)
    run_dashboard(tmp_path, views, r'''
for(const view of graph) {
  for(const render of [bundleHtml,queryNetHtml]) {
    const html=render(view);
    assert.match(html,/Additional sources/);
    for(const source of ['clinicaltrials','epo','legaldatahunter','osf']) assert.ok(html.includes(source+' · not_searched'));
    assert.equal((html.match(/0 candidates · 0 records retrieved/g) || []).length,4);
    assert.doesNotMatch(html,/· complete/);
  }
}
assert.equal(additionalSourcesHtml({run:{},coverage:{additional_sources:[]}}),'');
''')


def test_ui_selects_sources_and_exposes_type_scope_and_failures(tmp_path):
    run_dashboard(tmp_path, {}, r'''
const launch=buildLaunch({q:'Q?',mode:'question',additional_sources:['clinicaltrials','osf']});
assert.deepEqual(launch.spec,{question:'Q?',retrieval:{additional_sources:['clinicaltrials','osf']}});
assert.equal(buildLaunch({q:'Q?',mode:'question'}).kind,'question');
assert.throws(()=>buildLaunch({q:'Q?',corpus:'local_text',additional_sources:['osf']}),/question research flow/);
assert.throws(()=>buildLaunch({q:'Q?',additional_sources:['unknown']}),/supported/);
const html=additionalSourcesHtml({coverage:{additional_sources:[{source:'osf',label:'OSF Registrations',status:'failed',candidates:0,retrieved:0,limitations:'Plans only.',failures:['HTTP 503']}]}});
assert.match(html,/OSF Registrations/);assert.match(html,/HTTP 503/);assert.match(html,/do not count/);
const ref={id:'Sfixture',paper:{title:'Synthetic plan',extra:{source_kind:'study_registration',adapter:'osf',local_file:'papers/fixture.json',source_metadata:{native_id:'<unsafe>'}}}};
const citation=qaCitation(ref);assert.match(citation,/Read source record/);assert.match(citation,/Saved record/);
assert.match(citation,/&lt;unsafe&gt;/);assert.doesNotMatch(citation,/Read complete paper/);
const passage={id:'Sfixture-p1',source_id:ref.id,kind:'fulltext',text:'Synthetic plan.',start:0,end:15,anchored:true};
const g={references:[ref],passages:[passage],evidence:[{id:'E1',paragraph_id:passage.id,quote:passage.text,anchored:true}],claims:[{id:'C1',text:'Synthetic intent.',evidence_ids:['E1']}]};
assert.match(evidenceInspector(g,'E1'),/Exact passage from the saved source record/);
assert.match(paragraphInspector(g,passage.id),/Exact saved source text/);
assert.match(claimRecordHtml(g,g.claims[0],''),/Source record passage/);
ref.source_retention='excerpts_only';
for(const html of [evidenceInspector(g,'E1'),paragraphInspector(g,passage.id)]) {
  assert.match(html,/Exact retained source excerpt/);
  assert.doesNotMatch(html,/retained paper excerpt/);
}
''')


def test_cli_and_http_submit_identical_additive_settings_without_client_provider_calls(tmp_path, monkeypatch, capsys):
    server = dashboard.make_server(0, root=tmp_path, registry=tmp_path / 'registry.json')
    received = []
    def start(packet, name='', brief=''):
        received.append(packet)
        return {'key': 'synthetic-source-submission', 'spec_sha256': packet['spec_sha256']}
    monkeypatch.setattr(server.RequestHandlerClass.supervisor, 'start_compiled', start)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        assert cli.main(['ask', 'Q?', '--add-source', 'clinicaltrials', '--add-source', 'osf',
                         '--port', str(server.server_port)]) == 0
        assert received[0]['resolved']['retrieval']['additional_sources'] == ['clinicaltrials', 'osf']
        assert json.loads(capsys.readouterr().out)['key'] == 'synthetic-source-submission'
        assert cli.main(['ask', 'Q?', '--port', str(server.server_port)]) == 0
        assert 'additional_sources' not in received[-1]['resolved']['retrieval']
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', trust_env=False) as client:
            compiled = client.post('/api/runs/compile', json={'spec': {'question': 'Q?',
                'retrieval': {'additional_sources': ['clinicaltrials', 'osf']}}})
            assert compiled.status_code == 200
            assert compiled.json()['resolved'] == received[0]['resolved']
    finally:
        server.shutdown(); server.server_close(); thread.join(5)


def test_epo_missing_credentials_are_rejected_before_allocating_a_run(tmp_path, monkeypatch):
    monkeypatch.delenv('EPO_OPS_KEY', raising=False); monkeypatch.delenv('EPO_OPS_SECRET', raising=False)
    packet = research_spec.compile_mapping({'question': 'Q?', 'retrieval': {'additional_sources': ['epo']}})
    supervisor = dashboard.Supervisor(root=tmp_path, registry=tmp_path / 'registry.json')
    monkeypatch.setattr(supervisor, 'start', lambda *args, **kwargs: pytest.fail('Worker allocated without EPO credentials'))
    with pytest.raises(ValueError, match='EPO_OPS_KEY'):
        supervisor.start_compiled(packet)
    assert not (tmp_path / 'run-inputs').exists()


def test_clinical_pagination_retains_first_page_count_when_later_pages_omit_it(workspace):
    def handler(request):
        if request.url.host != 'clinicaltrials.gov': return mock_provider(request)
        if request.url.params.get('pageToken'):
            second = json.loads(json.dumps(TRIAL))
            second['protocolSection']['identificationModule']['nctId'] = 'NCT00000002'
            return httpx.Response(200, json={'studies': [second]})
        return httpx.Response(200, json={'studies': [TRIAL], 'totalCount': 2, 'nextPageToken': 'next-fixture-page'})
    first = discover(workspace, handler)
    assert first['queries']['q1']['matched'] == 2 and not first['queries']['q1']['complete']
    resumed = discover(workspace, handler)
    assert resumed['complete'] and resumed['queries']['q1']['pages'] == 2
    assert resumed['queries']['q1']['matched'] == 2
    assert next(s for s in resumed['additional_sources'] if s['source'] == 'clinicaltrials')['candidates'] == 2


def test_mixed_source_summary_counts_are_labeled_as_candidates(workspace):
    record=engine.read(workspace/'run.json')
    engine.write(workspace/'run.json',dict(record,kind='question',discovered=4))
    summary=dashboard.research_summary({'bundle':str(workspace)})
    assert summary['papers_count']==4 and summary['papers_count_scope']=='source_candidates'
    engine.write(workspace/'run.json',dict(record,kind='question',additional_sources=[],discovered=4))
    assert 'papers_count_scope' not in dashboard.research_summary({'bundle':str(workspace)})


def test_a_failed_registry_request_keeps_the_request_as_submitted(workspace):
    def handler(request):
        if request.url.host == 'clinicaltrials.gov': raise httpx.ConnectTimeout('timed out', request=request)
        if request.url.host == 'share.osf.io': return httpx.Response(200, json={'data': 'not a list'})
        return mock_provider(request)
    discover(workspace, handler)
    lines = (workspace / 'additional-source-requests.jsonl').read_text().splitlines()
    receipts = {r['source']: r for r in map(json.loads, lines)}
    assert receipts['clinicaltrials']['submitted'].startswith('https://clinicaltrials.gov/api/v2/studies?query.term=')
    assert receipts['osf']['error'].startswith('ValueError')
    assert 'cardSearchFilter%5BresourceType%5D=Registration' in receipts['osf']['submitted']


@pytest.mark.parametrize('search', ('plain words', '[]', json.dumps({'q': 'synthetic'}),
    json.dumps({'q': 'synthetic', 'namespace': 'case_law', 'top_k': 5}),
    json.dumps({'q': 'synthetic', 'namespace': 'case_law', 'date_start': '2017'}),
    json.dumps({'q': 'synthetic', 'namespace': 'case_law', 'alpha': True}),
    json.dumps({'q': ' ', 'namespace': 'legislation'}),
    json.dumps({'q': 'synthetic', 'namespace': 'case_law', 'country': 'EU'}),
    json.dumps({'q': 'synthetic', 'namespace': 'case_law', 'court_tier': 4})))
def test_a_malformed_legal_query_is_recorded_as_failed_without_a_request(workspace, search):
    with pytest.raises(ValueError, match='Legal Data Hunter'):
        adapters.ldh_query(search)
    draft = plan(*adapters.NAMES)
    next(q for q in draft['queries'] if q['source'] == 'legaldatahunter')['search'] = search
    engine.write(workspace / 'draft.json', draft)
    def handler(request):
        assert request.url.host != 'legaldatahunter.com', 'A malformed query must not reach the provider'
        return mock_provider(request)
    progress = discover(workspace, handler)
    status = next(s for s in progress['additional_sources'] if s['source'] == 'legaldatahunter')
    assert status['status'] == 'failed' and 'Legal Data Hunter' in status['failures'][0]


def test_a_valid_legal_query_keeps_its_filters_and_canary_sets_the_page_size():
    query = adapters.ldh_query(json.dumps({'q': 'synthetic', 'namespace': 'doctrine', 'country': ['FR'], 'alpha': 0,
                                           'date_start': '2015-01-01', 'court_tier': 1}))
    assert query == {'q': 'synthetic', 'namespace': 'doctrine', 'country': ['FR'], 'alpha': 0,
                     'date_start': '2015-01-01', 'court_tier': 1, 'top_k': 100}


def test_a_full_legal_page_is_a_ranking_cap_and_is_not_requested_again(workspace):
    calls = []
    def handler(request):
        if request.url.host == 'legaldatahunter.com' and request.url.path == '/v1/search':
            calls.append(request)
            hits = [dict(LEGAL_HIT, id=f'EU/CURIA::6201{n:04}', source_id=f'6201{n:04}') for n in range(100)]
            return httpx.Response(200, json={'query': 'synthetic', 'hits': hits, 'total_hits': 100, 'alpha': 0.7,
                                             'namespace': 'case_law', 'elapsed_ms': 1})
        return mock_provider(request)
    progress = discover(workspace, handler)
    state = next(s for s in progress['queries'].values() if s.get('source') == 'legaldatahunter')
    assert not state['complete'] and state['truncated'] and state['cursor'] is None
    assert '100-document ranking cap' in state['failure'] and state.get('matched') is None
    status = next(s for s in progress['additional_sources'] if s['source'] == 'legaldatahunter')
    assert (status['status'], status['candidates']) == ('incomplete', 100)
    discover(workspace, handler)
    assert len(calls) == 1


def test_legal_data_hunter_without_its_key_is_rejected_before_allocating_a_run(tmp_path, monkeypatch):
    from canary.service_status import service_status
    monkeypatch.delenv('LEGAL_DATA_HUNTER_API_KEY', raising=False)
    packet = research_spec.compile_mapping({'question': 'Q?', 'retrieval': {'additional_sources': ['legaldatahunter']}})
    supervisor = dashboard.Supervisor(root=tmp_path, registry=tmp_path / 'registry.json')
    monkeypatch.setattr(supervisor, 'start', lambda *args, **kwargs: pytest.fail('Worker allocated without a Legal Data Hunter key'))
    with pytest.raises(ValueError, match='LEGAL_DATA_HUNTER_API_KEY'):
        supervisor.start_compiled(packet)
    assert service_status(tmp_path, False)['source_configuration']['legaldatahunter'] is False
    (tmp_path / '.env').write_text('LEGAL_DATA_HUNTER_API_KEY=synthetic-ldh-key\n')
    assert service_status(tmp_path, False)['source_configuration']['legaldatahunter'] is True


def test_legal_documents_keep_their_identity_address_and_text(tmp_path, monkeypatch):
    monkeypatch.setenv('LEGAL_DATA_HUNTER_API_KEY', 'synthetic-ldh-key')
    unit = dict(LEGAL_HIT, id='EU/EUR-Lex::32017R0745#art=2', source='EU/EUR-Lex', source_id='32017R0745#art=2', url=None)
    work = adapters.ldh_record(unit, 'legislation')
    address = httpx.URL(work['record_url'])
    assert (address.host, address.path, address.params['source_id']) == (
        'legaldatahunter.com', '/v1/documents/EU/EUR-Lex', '32017R0745#art=2')
    assert work['source_metadata']['official_url'] is None
    for document, message in ((dict(LEGAL_DOC, source='EU/EUR-Lex', source_id='other'), 'identity differs'),
                              (dict(LEGAL_DOC, source='EU/EUR-Lex', source_id='32017R0745#art=2', text=' '), 'no document text')):
        with httpx.Client(transport=httpx.MockTransport(lambda request, d=document: httpx.Response(200, json=d))) as http:
            with pytest.raises(ValueError, match=message):
                adapters.Client(http, tmp_path).fetch(json.loads(json.dumps(work)))
    opaque = adapters.ldh_record(dict(LEGAL_HIT, id='ldh:v2:' + 'a' * 64, source_id='ECLI:DE:BGH:2020:270220UVIIZR151.18.0'), 'case_law')
    assert opaque['source_metadata']['native_id'] == 'EU/CURIA::ECLI:DE:BGH:2020:270220UVIIZR151.18.0'
    assert opaque['source_metadata']['search_hit_id'] == 'ldh:v2:' + 'a' * 64
    for hit in (dict(LEGAL_HIT, source='EU'), dict(LEGAL_HIT, source_id=''), dict(LEGAL_HIT, source_id='a\nb'),
                dict(LEGAL_HIT, source='EU/CURIA:x')):
        with pytest.raises(ValueError, match='Legal Data Hunter'):
            adapters.ldh_record(hit, 'case_law')
