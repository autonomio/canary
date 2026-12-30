"""Published HTTP contract and MCP operation metadata for the same service."""
from copy import deepcopy
import types
import typing

from . import assessments, author_documents, certainty, coverage_protocol as protocol, investigations, investigations_import, methods, missing_results, prisma, prisma_questions, review_decisions, review_history
from .claim_freshness import schema as freshness_schema
from .codex_auth import AuthStatus, AuthUsage, Login
from .research_spec import CompiledResearch
from .research_bundle import ResearchBundle, BundleRetention
from .service_status import ServiceStatus
from .keyword_search import KeywordSearch
from .connection import ConnectionStatus
from .candidate_index import CandidateMetadata, OPENALEX_ID, Unscreened
from .citation_selection import CitationLeads
from .bundle_encoding import ReferenceEncoding
from .export_parts import MANIFEST_FORMAT, PART_FORMAT
from .paper_metadata import PaperMetadata
from .source_adapters import NAMES as ADDITIONAL_SOURCES, SourceStatus
from .codex_execution import (
    DEFAULT_CORRECTION_SECONDS, MAX_CORRECTION_SECONDS, CapacityHold, CapacityPause, CorrectionStatus,
    ExecutionFinish, ExecutionFinished, ExecutionReceipt, ExecutionRequest, NativeError, NativeResponseProgress,
)

S = {'type':'string'}
I = {'type':'integer'}
B = {'type':'boolean'}
O = {'type':'object','additionalProperties':True}


def obj(properties, required=(), *, closed=True):
    return {'type':'object','properties':properties,'required':list(required),'additionalProperties':not closed}


def arr(items):
    return {'type':'array','items':items}


def ref(name):
    return {'$ref':'#/components/schemas/'+name}


def nullable(schema):
    return {'anyOf':[schema,{'type':'null'}]}


def typed(annotation):
    """Reuse existing TypedDict response records, rather than a second DTO layer."""
    if typing.is_typeddict(annotation):
        fields = typing.get_type_hints(annotation)
        return obj({k:typed(v) for k,v in fields.items()}, [k for k in fields if k in annotation.__required_keys__])
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType): return {'anyOf':[typed(a) for a in args]}
    if origin is typing.Literal: return {'enum':list(args)}
    if origin is list: return arr(typed(args[0]))
    if origin is dict or annotation is dict: return deepcopy(O)
    return {str:S,int:I,bool:B,float:{'type':'number'},type(None):{'type':'null'}}.get(annotation,{})


def schemas():
    from . import claim_recheck, corrections
    revision = {'anyOf':[obj({'commit':S,'modified':{'anyOf':[B,{'type':'null'}]}},['commit','modified']),{'type':'null'}]}
    fixed = lambda value: {'type':'string','const':value}
    retrieval_fields = {'selection':fixed('coverage'),'target_papers':dict(I,minimum=1,default=50),
                        'access':fixed('open_full_text')}
    local_config = obj({'directory':dict(S,pattern='^/',maxLength=4096),
                        'metadata':dict(S,pattern='^/',maxLength=4096)}, ['directory'])
    additional = dict(arr({'type':'string','enum':list(ADDITIONAL_SOURCES)}),uniqueItems=True,maxItems=len(ADDITIONAL_SOURCES),default=[])
    retrieval = {'oneOf': [obj(dict(retrieval_fields, corpus=fixed('fresh'), additional_sources=additional,
                                    selection=dict(S,enum=['coverage','citation_graph','screen_all'],default='coverage'))),
        obj(dict(retrieval_fields, corpus=fixed('local_text'), local_text=local_config,
                 selection=dict(S,enum=['coverage','screen_all'],default='coverage'),
                 additional_sources=dict(additional,maxItems=0)), ['corpus','local_text'])]}
    declaration = obj({'version':{'type':'integer','const':1},'question':dict(S,minLength=1,maxLength=20000),
        'research':obj({'model':fixed(protocol.RESEARCH_MODEL),'effort':fixed(protocol.RESEARCH_EFFORT)}),
        'audit':obj({'model':fixed(protocol.AUDIT_MODEL),'effort':fixed(protocol.AUDIT_EFFORT),
                     'budget_seconds':{'type':'null','default':None,'description':'Audits have no duration limit.'},
                     'max_correction_rounds':dict(I,minimum=0,default=3),
                     'correction_seconds':dict(I,minimum=1,maximum=MAX_CORRECTION_SECONDS,
                         default=DEFAULT_CORRECTION_SECONDS,description='Wall-clock limit for each correction round, including retries and pauses.')}),
        'retrieval':retrieval,
        'registration':{'oneOf':[obj({'status':fixed('unregistered')}, ['status']),
                                 dict(obj({'status':fixed('registered'), 'registry':dict(S, pattern=r'\S'),
                                           'identifier':dict(S, pattern=r'\S'), 'registered_on':dict(S, format='date'),
                                           'record_url':dict(S, pattern='^https://')},
                                          ['status', 'registry', 'identifier']),
                                      dependentRequired={'registered_on': ['record_url']})]},
        'protocol_author':dict(S,minLength=1,maxLength=200,pattern=r'\S',description='Human author named by the person submitting the review.'),
        'study_brief':dict(S,minLength=1,maxLength=20000,description='Optional study design and scope for the submitted question.'),
        'research_state':nullable(dict(O,description='Supplied current research state, at most 10 MiB. Preserved as untrusted background, including paper references and review records.')),
        'continue_research':dict(B,default=False,description='Continue from supplied research_state; avoid reselecting previously reviewed publications. Existing paper target and scientific workflow are unchanged.'),
        'subagents':{'type':'boolean','const':False}}, ['question'])
    native = obj({'yaml':dict(S,minLength=1),'spec':ref('ResearchDeclaration'),'name':S,'brief':S})
    native['oneOf'] = [{'required':['yaml']},{'required':['spec']}]
    compiled = typed(CompiledResearch);compiled['additionalProperties'] = True
    compiled['properties']['resolved'] = ref('ResearchDeclaration')
    recorded_declaration = deepcopy(declaration)
    for role in ('research', 'audit'):
        recorded_declaration['properties'][role]['properties'].update(model=deepcopy(S), effort=deepcopy(S))
    recorded_declaration['properties']['audit']['properties']['budget_seconds'] = nullable(dict(I,minimum=1))
    recorded_compiled = deepcopy(compiled)
    recorded_compiled['properties']['resolved'] = ref('RecordedResearchDeclaration')
    manifest = typed(ResearchBundle)
    manifest['properties'].update({'specification':nullable(ref('RecordedCompiledResearch')),
        'artifacts':arr(obj({'path':S,'bytes':dict(I,minimum=0),'sha256':dict(S,pattern='^[a-f0-9]{64}$')},['path','bytes','sha256']))})
    generated = protocol.investigation_schema()
    claim = deepcopy(generated['properties']['claims']['items'])
    claim.update(required=['id'],additionalProperties=True)
    # Recorded legacy/corrupt values remain visible with binding diagnostics.
    for field in ('uncertainty','freshness'): claim['properties'][field] = {}
    claim['description'] = 'Recorded claim. New generation follows GeneratedInvestigation; old values and binding failures are preserved.'
    evidence = obj({'id':S,'origin_evidence_id':S,'paragraph_id':nullable(S),'quote':S,
        'interpretation':S,'relation':S,'passage_ids':arr(S),'premise_claim_ids':arr(S),'verbatim_status':S},['id'],closed=False)
    passage = obj({'id':S,'source_id':S,'reference_id':S,'kind':S,'text':S,'start':I,'end':I,
                   'page':nullable(I),'selected':B},['id'],closed=False)
    findings = obj({'question':S,'executive_summary':arr({}),'claims':arr(ref('RecordedClaim')),
        'export_policy':obj({'connector_version':I}),
        'evidence':arr(ref('RecordedEvidence')),'passages':arr(ref('Passage')),'references':arr(O),
        'gaps':arr(O),'residue':arr(O),'contradictions':arr(O),'study_results':arr(O),
        'studies':dict(arr(O),description='Studies behind the reviewed reports, present when the research recorded them. '
            'Fields follow Study with text as value and passage_ids as paragraph_ids.'),
        'protocol_outcomes':dict(arr(O),description='Outcome definitions of every recorded protocol version, each with '
            'protocol_version (the version sha256) and protocol_version_number.'),
        'study_table_editions':dict(arr(O),description='Every recorded edition of the study table with its values, '
            'units, report copies, the claims it served and the changes from the edition before.'),
        'study_table_edition':dict(O,description='Number and SHA-256 of the study table edition behind the current synthesis.'),
        'syntheses':dict(arr(O),description='How study results were combined or kept apart for each finding, present for runs '
            'that record syntheses. Fields follow Synthesis, with study_ids naming each contributing study once.'),
        'analysis_imports':dict(arr(O),description='Analyses imported for a synthesis: the file SHA-256, software, inputs, '
            'analyses and study table edition, with inputs_match, reproduction and stale as separate checks.'),
        'study_summary':dict(O,description='Study and report counts. A subject total is null when a count is missing or studies share subjects.'),
        'caveats':arr(S),'next_questions':arr(O),'binding_issues':arr(O),
        'history_manifest':arr(ref('RevisionDigest')),'claim_links':arr(ref('ClaimLink')),
        'verification_progress':nullable(obj({'phase':S,'round':I})),
        'verification':ref('VerificationSummary'),'withheld_claims':arr(ref('WithheldClaim')),'claim_revisions':arr(ref('ClaimRevision')),
        'withheld_evidence':dict(arr(O),description='Evidence records used only by withheld or withdrawn claims; excluded from active evidence.'),
        'claim_review_checks':arr(ref('ClaimReviewCheck')),
        'source_checks':arr(ref('RecordedSourceCheck')), 'evidence_independence':arr(ref('EvidenceIndependence'))},closed=False)
    evidence_check = protocol.audit_schema()['properties']['evidence_checks']['items']
    research = obj({'kind':S,'answer':ref('Findings'),'run':obj({'decline':nullable(ref('Decline'))},closed=False),'peer_review':O,'query_net':ref('QueryNet'),
        'access':dict(O,description='Source access receipts. Coverage-guided runs include excluded acquisition '
                      'receipts with their status, reason and any retry deadline.'),'profile':obj({'progress':obj({'updated_at':S,'findings_updated_at':nullable(S),
            'findings_refreshed':B,'final_refresh':B},closed=False)},closed=False),
        'coverage':obj({'candidate_metadata':ref('CandidateMetadata'), 'additional_sources':arr(ref('AdditionalSourceStatus')),
            'independent_study_count':dict(nullable(I),description='Legacy count of distinct studies with confirmed report matches. '
                'Null when the count is provisional or unknown. Experimental independence requires separate evidence.'),
            'study_count':dict(typed(methods.StudyCount),description='Distinct-study count for the saved included reports. '
                'A count accompanied by uncertain matches is provisional. Reasons explain an unknown count.'),
            'citation_leads':nullable(ref('CitationLeads')), 'unscreened_citation_leads':arr(S),
            'search_progress':dict(O,description='Recorded discovery progress. New responses follow DiscoverResult; historical records remain unchanged.'),
            'publication_identity_exclusions':arr(obj({'work_id':S,'title':nullable(S),'reason':S},['work_id','reason']))},closed=False),
        'paper_selection':O,'usage':O,'synthesis_md':nullable(S),
        'seed':S,'stopped':S,'model':nullable(S),'papers':arr(O),'iterations':arr(O),
        'startup_error':nullable(S),'retention':typed(BundleRetention)},closed=False)
    run = obj({'key':S,'name':S,'brief':S,'kind':S,'status':nullable(S),'live':B,'can_cancel':B,'can_resume':B,
        'recorded_status':nullable(S),'bundle_missing':B,'documents_not_kept':arr(S),
        'started_at':nullable(S),'ended_at':nullable(S),'duration_seconds':nullable({'type':'number'}),
        'answered':nullable(B),'papers_covered':nullable(I),'input_tokens':nullable(I),
        'output_tokens':nullable(I),'cached_tokens':nullable(I),'usage':O,'research_summary':O,
        'native_error':nullable(ref('NativeError')),'capacity_pause':nullable(ref('CapacityPause')),'capacity_hold':nullable(ref('CapacityHold')),
        'native_response_progress':dict(nullable(ref('NativeResponseProgress')), description=(
            'Latest observation for the run’s native scientific response. Null when there is no tracked response.')),
        'correction':nullable(ref('CorrectionStatus')),
        'finalization':nullable(ref('FinalizationProgress')), 'can_resume_finalization':B,
        'failure':nullable(S),'clarification':nullable(ref('Clarification')),'decline':nullable(ref('Decline')),
        'retention':typed(BundleRetention)},['key'],closed=False)
    run['properties']['capacity_pause']['description'] = ('Present only while a scientific role of this run waits for transient '
        'model capacity; the run keeps its status. Null otherwise. The role receipt keeps every pause as capacity_pauses.')
    run['properties']['status']['description'] = ('Run status. needs_clarification is terminal: the researcher stopped because the question '
        'cannot be researched as asked, and clarification holds its question for a person; nothing was audited. '
        'declined is terminal: the model recorded a safety decline in a successful research turn. '
        'decline holds the reason code, answered and can_resume are false, and no audit ran. '
        'finalizing means Canary is processing a completed audit or correction or saving the bundle. '
        'capacity_paused retains the native phase and committed work until the user resumes it. '
        'finalization_timed_out records the stopped substage. A saved audit allows finalization to resume on this run. '
        'failed means the run could not complete; failure holds the recorded reason.')
    run['properties']['failure']['description'] = 'Recorded reason the run stopped before completing (an error or a cancellation), verbatim. Null when none was recorded.'
    run['properties']['input_tokens']['description'] = 'Total input, including cached input. Null means unavailable.'
    run['properties']['cached_tokens']['description'] = 'Subset of input tokens; do not add to total input. Null means unavailable.'
    run['properties']['output_tokens']['description'] = 'Total output, including reasoning where the native provider reports it. Null means unavailable.'
    context = obj({'source_id':S,'reference':O,'paragraphs':arr(ref('Passage')),'page':nullable(I),
        'local_file_url':nullable(S),'original_url':nullable(S),'requested_scope':S,'scope':S,
        'context_label':S,'text_available':B,'text_complete':nullable(B),'offset_verified':B,'warning':S,
        'source_bytes_retained':B},
        ['source_id','reference','paragraphs','text_available','offset_verified','warning'],closed=False)
    receipt = typed(ExecutionReceipt)
    receipt['properties']['response_retry']['description'] = ('Correction receipts only. Null when the typed response was '
        'accepted as returned. Otherwise the response failed the checks verification applies; problem names every failure, the '
        'rejected response is kept as correction-rejected-response.json with this SHA-256, and the same session got one retry '
        '(resumed is true once that turn started). A response still invalid after it fails the correction round.')
    receipt['properties']['writable_output_directory'] = dict(S, description=(
        'Configured verification output directory relative to the run. The native session can read frozen inputs '
        'and write within this directory. Absent for research and historical receipts.'))
    receipt['properties']['completion']['description'] = ('How the final response was accepted. The session saves its '
        'result at file and returns only a receipt naming that file and its SHA-256. kind receipt: Canary accepted the saved '
        'bytes because the hash matched and the JSON matched the role schema; sha256 is their hash. kind response: the '
        'final response was the full result itself and was kept unchanged. kind null: no final response was accepted, and '
        'problem says why when a receipt could not be verified. retry is present when an unverifiable receipt went back to '
        'the same session once; the rejected reply is kept as {role}-rejected-completion.json with this SHA-256.')
    receipt['properties']['startup_error']['description'] = 'Why the correction round could not start.'
    receipt['properties']['resume_error']['description'] = 'Why a correction round that already started could not resume.'
    receipt['properties']['stream_resumes']['description'] = (
        'Terminal native stream interruptions in this correction round. Canary resumes the same native thread, model '
        'and account within the original round deadline. resumed records whether a new turn started.')
    sha256 = dict(S, pattern='^[a-f0-9]{64}$')
    audit_issue_types = dict(arr(S), description='Typed audit issue codes. A supported verdict can carry open '
        'presentation issues: ' + ', '.join(protocol.PRESENTATION_ISSUE_TYPES) + '.')
    equivalent = obj({'figure':dict(S,minLength=1),'start':dict(I,minimum=0),'calculation':dict(S,minLength=1),
                      'passage_ids':dict(arr(dict(S,minLength=1)),minItems=1,uniqueItems=True)},
                     ['figure','start','calculation','passage_ids'])
    figure_fields = {
        'figure_equivalences':dict(arr(equivalent),minItems=1,description='Arithmetic from cited passages. The auditor judges whether the comparison applies. start is the code point offset in the claim.'),
        'uncited_figures':dict(arr(dict(S, pattern='[0-9]')), minItems=1, uniqueItems=True, description='figure_not_in_cited_passage '
                               'only: the figures, as the statement writes them, that nothing the claim cites gives: no '
                               'cited passage, no value its study results record with support and no synthesis '
                               'analysis Canary reproduced.'),
        'figures_not_checked_passage_ids':dict(arr(dict(S, minLength=1)), minItems=1, uniqueItems=True, description='The cited '
            'passages whose text was not at hand when the audit was bound, so the claim\'s figures were not checked.')}
    figure_rules = [{'not':{'required':['figure_equivalences','figures_not_checked_passage_ids']}},
                    {'if':{'required':['uncited_figures']},
                     'then':{'required':['assessment','issue_types','reviewer_reason','reason'],
                             'not':{'required':['figures_not_checked_passage_ids']},
                             'properties':{'assessment':{'const':'correction_needed'},'reviewer_reason':S,
                                           'issue_types':{'contains':{'const':'figure_not_in_cited_passage'}}}}}]
    named_findings = {name:generated['properties'][field]['items'] for name,field in (
        ('GeneratedClaim','claims'),('GeneratedEvidence','evidence'),('Gap','gaps'),('Residue','residue'),
        ('Study','studies'),('StudyResult','study_results'),('Synthesis','syntheses'),('Contradiction','contradictions'),('NextQuestion','next_questions'))}
    return {**named_findings,'Object':deepcopy(O),'Error':obj({'error':S,'code':S,'issues':arr(O),'sent':{'anyOf':[O,{'type':'null'}]}},['error'],closed=False),
        'ResearchDeclaration':declaration,'NativeSubmission':native,
        'CompileRequest':dict(native,properties={k:v for k,v in native['properties'].items() if k in ('yaml','spec')}),
        'RunSubmission':{'anyOf':[ref('NativeSubmission'),
            obj({'kind':fixed('question'),'question':S,'name':S,'brief':S,'research_state':declaration['properties']['research_state'],'continue_research':declaration['properties']['continue_research']},['kind','question'],closed=False),
            obj({'name':S,'brief':S,'argv':arr(S),'env':obj({name:S for name in ('CANARY_STAGE','CANARY_TIMEOUT_S','CANARY_WHEELS')})},['name','argv'],closed=False)]},
        'CompiledResearch':compiled,'RecordedCompiledResearch':recorded_compiled,
        'RecordedResearchDeclaration':recorded_declaration,'BundleManifest':manifest,'AuthStatus':typed(AuthStatus),'Login':typed(Login),
        'AuthUsage':{**typed(AuthUsage),
            'description':'Provider-reported rate-limit windows for the connected account, observed at observed_at and cached by the service for up to a minute. Windows carry used_percent and reset only when the provider supplies them; unavailable stays explicit and never blocks research.'},
        'ServiceStatus':typed(ServiceStatus),'ConnectionStatus':typed(ConnectionStatus),'Run':run,'Runs':obj({'runs':arr(ref('Run'))},['runs']),
        'KeywordSearchRequest':obj({'query':dict(S,minLength=1,maxLength=2000),
                                    'limit':dict(I,minimum=1,maximum=200,default=15)},['query']),
        'KeywordSearch':typed(KeywordSearch),
        'Footprint':obj({'roots':arr(obj({'path':S,'exists':B},['path','exists'])),
            'registered_runs':nullable(I),'missing_bundles':nullable(I),'registry_error':nullable(S),'scope':S,
            'last_scan':nullable(obj({'started_at':S,'finished_at':S,'seconds':{'type':'number'},
                'added_keys':arr(S),'errors':arr(obj({'path':S,'error':S},['path','error']))},
                ['started_at','finished_at','seconds','added_keys','errors']))},
            ['roots','registered_runs','missing_bundles','registry_error','scope','last_scan']),
        'FootprintRefreshRequest':obj({}),
        'OpenAlexRecheckRequest':obj({}),
        'RunStarted':obj({'key':S,'bundle':S,'spec_sha256':S,'bundle_url':S},['key'],closed=False),
        'CapacityResumeRequest':obj({}),
        'CapacityHold':dict(typed(CapacityHold), description='A saved phase can be resumed on request. '
            'A premise_audit_interrupted hold restarts the independent premise audit in a fresh session.'),
        'RunControl':obj({'key':S,'status':nullable(S)},['key','status'],closed=False),
        'ContinueCorrections':obj({}),
        'CorrectionContinuationStarted':obj({'key':S,'bundle':S,'from':S},['key','bundle','from']),
        'InterruptCorrection':obj({'round':dict(I,minimum=1)},['round']),
        'CorrectionStatus':typed(CorrectionStatus),
        'NativeResponseProgress':typed(NativeResponseProgress),
        'FinalizationProgress':obj({'phase':protocol.enum('audit_inputs','audit_binding','correction_inputs','premise_audit_inputs',
            'correction_binding','claim_projection','quiescing','exporting','sealing','retaining','recovering','research_output'),
            'round':nullable(I),'audit_round':dict(nullable(I),description='Latest validated audit checkpoint.')},
            ['phase','round','audit_round']),
        'ResumeFinalizationRequest':obj({}),
        'Research':research,'ResearchResponse':obj({'key':S,'live':B,'research':ref('Research')},['key','live','research']),
        'ReferenceEncoding':typed(ReferenceEncoding),
        'PaperMetadata':typed(PaperMetadata),
        'AgentReference':{**typed(protocol.AgentReference),
            'description':'A retrieved source in agent tool output and named agent inputs: catalog rows, acquire receipts, audit and correction inputs. '
                'Only '+', '.join(protocol.AGENT_PAPER_METADATA_FIELDS)+' come from the paper metadata snapshot, present when one was recorded. '
                'Complete references, hashes and snapshots stay in research, bundle and export responses.'},
        'ResolventExport':obj({'schema_version':S,'sources':arr(O),'evidence':arr(O),'claims':arr(O),
            'result':O,'method_metadata':obj({'canary_encoding':ref('ReferenceEncoding'),
                'paper_metadata':{'type':'object','additionalProperties':ref('PaperMetadata')}},closed=False)},
            ['schema_version','sources','evidence','claims','result','method_metadata'],closed=False),
        'ExportResponse':{'type':'object','oneOf':[ref('ResolventExport'),ref('ExportPartsManifest'),ref('ExportPart')]},
        'ExportPartsManifest':obj({'format':fixed(MANIFEST_FORMAT),'bytes':dict(I,minimum=1),
            'limit_bytes':dict(I,minimum=1),'part_count':dict(I,minimum=2),
            'sha256':dict(sha256, description='SHA-256 of the entire compact export including its final newline.')},
            ['format','bytes','limit_bytes','part_count','sha256']),
        'ExportPart':obj({'format':fixed(PART_FORMAT),'part':dict(I,minimum=1),
            'sha256':dict(sha256, description='SHA-256 of the decoded slice.'),
            'data':dict(S,contentEncoding='base64')},['format','part','sha256','data']),
        'InvalidExportPart':obj({'error':S,'code':fixed('invalid_export_part')},['error','code']),
        'ContributionTooLarge':{**obj({'error':S,'code':fixed('contribution_too_large'),'bytes':I,'limit_bytes':I},
            ['error','code','bytes','limit_bytes']),
            'description':'The compact contribution file (JSON and one newline) would exceed limit_bytes, the file size '
                'Resolvent accepts. Nothing is exported; the retained bundle keeps the research.'},
        'BundleResponse':obj({'key':S,'live':B,'bundle':ref('BundleManifest'),'research':ref('Research'),'protocol_available':B},['key','live','bundle','research']),
        'Findings':findings,'RecordedClaim':claim,'RecordedEvidence':evidence,'Passage':passage,
        'SourceContext':context,'GeneratedInvestigation':generated,'QuestionPlan':_query_schema(),
        'QueryNet':obj({'screening_instructions':arr(S)}, closed=False),
        'ScientificAudit':protocol.audit_schema(),
        'ClaimLink':generated['properties']['claim_links']['items'],
        'RevisionDigest':obj({'round':I,'kind':{'enum':['research','audit','correction']},'sha256':S}, ['round','kind','sha256']),
        'RevisionArtifact':obj({'round':I,'kind':{'enum':['research','audit','correction']},'sha256':S,'content':S}, ['round','kind','sha256','content']),
        'CorrectionResponse':corrections.schema(),
        'VerificationSummary':obj({'version':I,'projection_version':dict(I,description='Active-graph rule the payload was '
                'finalized with. 2 also moves evidence and study results used only by withheld or withdrawn claims to '
                'withheld records. 3 also projects evidence premises into claim links and records claim graph diagnostics. '
                '4 also excludes evidence used only by dropped links with missing passages. '
                '5 deduplicates excluded premise links and identifies unknown IDs. '
                '6 preserves claims independently audited without their excluded premises. '
                '7 withholds a synthesis claim for a study-table finding only through its pooled result. An absent version means rule 1.'),
            'claim_graph':obj({'empty_reason':dict(nullable(S),
                description='Reason a graph with multiple supported claims has zero links.'),
                'dropped_links':arr(obj({
                'link_id':dict(nullable(S),description='Recorded link ID, or null for a dependency recorded in evidence.'),
                'from_claim_id':S,'to_claim_id':S,'kind':protocol.enum('dependency','coupling'),
                'withheld_claim_ids':arr(S),'withheld_evidence_ids':arr(S),
                'reason':S,'excluded_premise_evidence_ids':dict(arr(S),
                    description='Active evidence records from which the excluded premise reference was removed.'),
                'unknown_claim_ids':dict(arr(S),description='Referenced claim IDs absent from the audited input.'),
                'unknown_evidence_ids':dict(arr(S),description='Referenced evidence IDs absent from the audited input.')},
                ['link_id','from_claim_id','to_claim_id','kind','withheld_claim_ids','withheld_evidence_ids']))},
                ['empty_reason','dropped_links']),
            'premise_audits':arr(obj({'round':I,'receipt':O,'checks':arr(obj({
                'claim_id':S,'excluded_premise_ids':arr(S),
                'assessment':protocol.enum('supported','needs_premise','unresolved','not_checked'),
                'reason':S,'passage_ids':arr(S),'statement_sha256':S,'claim_snapshot_sha256':S,'judgment_sha256':S},
                ['claim_id','excluded_premise_ids','assessment','reason','passage_ids','statement_sha256',
                 'claim_snapshot_sha256','judgment_sha256'])),
                'pending_checks':dict(arr(protocol.obj({'claim_id':S,'excluded_premise_ids':arr(S),
                    'reason':S,'evidence_ids':arr(S),'linked_passage_ids':arr(S),
                    'statement_sha256':S,'claim_snapshot_sha256':S})),
                    description='Unbound decisions from this attempt. Resume requests the remaining checks '
                        'against their original snapshot, excluded premises and linked evidence.')},['round','receipt','checks'])),
            'candidate_claims':I,'supported_claims':I,'withheld_claims':I,
            'withheld_share':{'type':'number','minimum':0,'maximum':1},'correction_rounds':I,
            'audit_complete':B,'failure':nullable(S),'run_issues':arr(S),
            'study_accounting_issues':dict(arr(S),
                description='Unresolved report and study accounting defects retained with the research.'),
            'study_accounting_scoped':dict(B,
                description='Study accounting findings were traced to the claims and evidence they affect.'),
            'changed_inputs_rule':dict(protocol.enum('dependent_claims'),
                description='dependent_claims: protected inputs a stopped session changed without verified restoration '
                    'withhold only the claims bound to the sources whose files they are (original, canonical text, '
                    'passages/<id>.jsonl, download-receipts/<id>.json), through evidence, study results, dependency links, '
                    'syntheses or audit checks that inspected them; evidence and study results read from those sources leave '
                    'the active output. A change to any other path withholds every claim. Absent on runs finalized before 0.36.4, where such '
                    'changes withheld every claim.'),
            'changed_inputs_traced':dict(B,
                description='True when every changed input named a source, so only the claims bound to those sources were withheld.'),
            'study_accounting_rule':dict(protocol.enum('named_claims'),
                description='named_claims: a study accounting finding that names current claims affects only those '
                    'claims, and keeps the evidence and study results any other claim links; a mechanical study accounting issue '
                    'is traced, and an audit finding naming no current claim stays a run finding. '
                    'Copied from the final audit, which records the rule it was bound under; absent when that audit was '
                    'bound before 0.36.2 and traced every finding.'),
            'summary_notes':dict(arr(S),
                description='Summary paragraph omissions by recorded position and audit round, the provenance of '
                    'restored paragraphs, or the reason the answer is pending.'),
            'pending_correction':dict(obj({'round_limit':I,'audit_round':I,'claim_ids':arr(S)},
                ['round_limit','audit_round','claim_ids']),
                description='Correction targets still outstanding when this pass used its saved round allowance. '
                    'These IDs describe pending work. The indicated audit and withheld claims retain their individual findings.'),
            'final_round_rule':dict(protocol.enum('claim_relationship_only'),
                description='claim_relationship_only: when the round limit leaves claims pending, a claim the '
                    'final audit faults only with issue type claim_relationship (wording and split cues aside), '
                    'with no material finding, record check or failed independence requirement against it, is '
                    'served with that open finding if an earlier audit supported it, it and every record it relies on '
                    'are unchanged since, and the premise projection keeps it. Absent on runs finalized before this '
                    'rule, which '
                    'withheld every pending claim.'),
            'final_round_findings':dict(arr(obj({'claim_id':S,'supported_audit_round':I,'final_audit_round':I,
                'issue_types':arr(S),'reason':S},
                ['claim_id','supported_audit_round','final_audit_round','issue_types','reason'])),
                description='The claims served under final_round_rule, with the audit round that supported each and '
                    'the final audit\'s open objection.'),
            'continued_from':obj({'key':S,'audit_round':I},['key','audit_round']),
            'stopped':dict(obj({'kind':{'enum':['audit','correction']},'round':I,'status':{'enum':['failed','cancelled']},
                'audit_round':nullable(I),'changed_inputs':arr(S),'inputs_restored':B},
                ['kind','round','status','audit_round','changed_inputs']),
                description='Present when verification stopped (failure is set): the phase and round that stopped, and the '
                    'round of the last completed audit. Active claims are only those that audit passed, unchanged since; '
                    'audit_round null means no audit completed, so every claim is withheld. changed_inputs lists protected '
                    'inputs rewritten, removed or added (workspace paths). The list does not identify a writer. inputs_restored is true '
                    'when Canary discarded the session and verified restoration of those inputs. Changes '
                    'without verified restoration withhold the claims bound to the changed sources, or every claim when a change '
                    'names no source (see changed_inputs_rule).'),
            'run_findings':dict(arr(obj({'id':S,'severity':S,'description':S,'claim_ids':arr(S),
                'reference_ids':arr(S),'passage_ids':arr(S)},['severity','description'],closed=False)),
                description='Material audit findings that name no current claim. They are disclosed for the run, '
                    'leave its status partial and withhold no claim; each claim keeps its own source check.')}),
        'RecheckRequest':obj({'input_id':dict(S,pattern='^[a-f0-9]{32}$'),
                              'claim_ids':dict(arr(dict(S,pattern=r'\S')),minItems=1)}, ['input_id','claim_ids']),
        'RecheckStarted':obj({'id':S}, ['id']),
        'RecheckOriginal':obj({'claim':ref('RecordedClaim'),'withheld_reason':S,'last_check':nullable(O),
            'statement_sha256':S,'claim_snapshot_sha256':S,'excluded_premise_ids':arr(S)},
            ['claim','withheld_reason','last_check','statement_sha256','claim_snapshot_sha256','excluded_premise_ids']),
        'RecheckSource':obj({'passage_id':S,'reference_id':nullable(S),'start':nullable(I),'end':nullable(I),
            'page':nullable(I),'excerpt':nullable(S),'original_file':nullable(S),'original_sha256':nullable(S),
            'text_file':nullable(S),'text_sha256':nullable(S),'title':nullable(S),'url':nullable(S),
            'doi':nullable(S),'status':protocol.enum('verified','unavailable'),
            'material':protocol.enum('archive','reacquired'),'reason':S},
            ['passage_id','reference_id','start','end','page','excerpt','original_file','original_sha256',
             'text_file','text_sha256','status']),
        'RecheckedClaim':obj({**claim_recheck.CHECK['properties'],'original':nullable(ref('RecheckOriginal')),
            'sources':arr(ref('RecheckSource'))}, [*claim_recheck.CHECK['properties'],'original','sources']),
        'RecheckSnapshot':obj({'bundle_id':S,'archive_sha256':S,'payload_sha256':S,
            'input_kind':protocol.enum('archive','export'),'input_sha256':S,
            'scope':obj({'question':S,'retrieval':nullable(O),'question_plan':nullable(O),
                'reviewed_papers':nullable(arr(O)),'coverage':nullable(O),'scope_note':nullable(S)}, ['question','retrieval','question_plan',
                'reviewed_papers','coverage'])}, ['bundle_id','payload_sha256','scope']),
        'RecheckAudit':obj({'exit_code':I,'process_note':S,'changed_inputs':arr(S)},closed=False),
        'RecheckReceipt':obj({'id':S,'version':{'const':1},'status':protocol.enum('pending','complete','rejected','interrupted'),
            'created_at':S,'updated_at':S,'claim_ids':arr(S),'claims':arr(ref('RecheckedClaim')),
            'snapshot':ref('RecheckSnapshot'),'audit':ref('RecheckAudit'),'error':S},
            ['id','version','status','created_at','updated_at','claim_ids','claims']),
        'RecheckContribution':obj({'schema_version':fixed('1.0'),'id':S,'sources':arr(O),'evidence':arr(O),
            'claims':arr(O),'result':O,'method_metadata':obj({'verification':obj({'recheck_id':S,
                'snapshot':ref('RecheckSnapshot'),'checks':arr(ref('RecheckedClaim')),'audit':nullable(ref('RecheckAudit'))},
                ['recheck_id','snapshot','checks','audit'])}, ['verification'],closed=False)},
            ['schema_version','id','sources','evidence','claims','result','method_metadata'],closed=False),
        'WithheldClaim':obj({'evidence':arr(O),'claim':ref('RecordedClaim'),'status':S,'reason':S,'final_check':O}, ['claim','status','reason'],closed=False),
        'ClaimRevision':obj({'round':I,'kind':{'enum':['research','audit','correction']},
            'investigation':O,'payload':O,'audit':O,'responses':arr(O),
            'summary_carryover':obj({'audit_round':I,'added':arr(obj({'checkpoint_paragraph':I,'audit_paragraph':I},
                ['checkpoint_paragraph','audit_paragraph'])),'omitted':arr(S)}, ['audit_round','added','omitted']),
            'receipt':obj({field:receipt['properties'][field]
                for field in ('startup_error', 'resume_error', 'stream_resumes')},closed=False),
            'status':S,'failure':S,'claim_ids':arr(S),'response_text':nullable(S),
            'restored_inputs':dict(arr(obj({'path':S,'session_version':nullable(S)},['path','session_version'])),
                description='Research records this session rewrote, removed or added that Canary put back before anything '
                    "read them again, instead of counting them as changed inputs: coverage-map.json, which no claim, evidence "
                    "record, source or count reads. session_version is where the session's file is kept with the working "
                    'sources (rounds/NNN/{kind}-{path}); null when it removed the file or left a link. Absent when none.')},
            ['round','kind'],closed=False),
        'ClaimReviewCheck':obj({'kind':{'enum':['missing_study_result','context_wording','possible_duplicate',
                                               'unlinked_result_numbers']},
            'claim_ids':arr(S),'blocking':B,'message':S,
            'study_result_id':dict(S,description='unlinked_result_numbers only: the study result whose numbers the '
                                   'statement writes without linking it.'),
            'numbers':dict(arr(S),description='unlinked_result_numbers only: those numbers as the result records them.')},
            ['kind','claim_ids','blocking','message']),
        'RecordedClaimCheck':dict(obj({'claim_id':S,'assessment':S,'reason':S,'reviewer_reason':S,
            **figure_fields,'issue_types':audit_issue_types,
            'statement_sha256':S,'claim_snapshot_sha256':S,'validation_issues':arr(S),
            'independence_evidence_ids':arr(S), 'relationship_repairs':protocol.relationship_repairs_schema(),
            'uncertainty_review':ref('RecordedUncertaintyReview')}, ['claim_id'], closed=False), allOf=figure_rules),
        'EvidenceIndependence':dict(evidence_check, additionalProperties=True,
            properties={**evidence_check['properties'], 'validation_issue':S}),
        'UncertaintyReview':protocol.uncertainty_review_schema(),
        'RecordedSourceCheck':dict(obj({'claim_id':S,'assessment':S,'reason':S,'paragraph_ids':arr(S),
            **figure_fields,'issue_types':audit_issue_types,'independence_evidence_ids':arr(S),
            'relationship_repairs':protocol.relationship_repairs_schema(),
            'uncertainty_review':ref('RecordedUncertaintyReview')},['claim_id'],closed=False), allOf=figure_rules),
        'RecordedUncertaintyReview':obj({**protocol.uncertainty_review_schema()['properties'],
            'status':{'type':'string','enum':['assessed','not_assessed']},
            'change':{'type':'string','enum':['increased','decreased','unchanged','not_comparable']},
            'limitations':arr(S)},closed=False),
        'Freshness':freshness_schema(),
        'ImportRequest':obj({'server_path':S,'name':S,'brief':S},['server_path']),
        'ActionRequest':obj({'command':{'enum':['review','analyze','cycle','inspect','resume','assess','revise','publish']},'options':O},['command','options']),
        'InputReceipt':obj({'id':S,'bytes':I},['id','bytes']),
        'Log':obj({'runs':arr(ref('Run'))},['runs']),
        'LoginRequest':obj({'method':{'type':'string','enum':['browser','device'],'default':'browser'}}),
        'ExecutionRequest':typed(ExecutionRequest),'ExecutionReceipt':receipt,
        'NativeError':{**typed(NativeError),
            'description':'Terminal native Codex error of a scientific role (task_complete.error in its native session); a run reports its research role. code is codex_error_info verbatim. bio_policy is biological_safety, with a fixed message and the recorded scientific phase when available. The specific trigger is unknown. Other messages are bounded and redacted. server_overloaded is transient_provider_capacity. Terminal response stream disconnections are response_stream_interruption. Unrecognized errors stay unclassified. same_run_retryable covers transient_provider_capacity (CapacityPause) and response_stream_interruption during a correction (ExecutionReceipt.stream_resumes).'},
        'CapacityPause':{**typed(CapacityPause),
            'description':'A bounded pause of a scientific role (role names its profile role) after native_error reported transient model capacity. The same native session resumes at resume_at on the same model and account; committed work is kept. seconds is the scheduled pause; pauses double and stop at bound_seconds in total per role, and paused_seconds includes this pause. ended_at and resumed are null while waiting. resumed is true once the resumed turn has started, and false when the run stopped first or the session could not resume; such a pause lasted until ended_at. When the bound is exhausted, a CapacityHold preserves the saved phase for manual resumption.'},
        'Clarification':{**protocol.clarification_schema(),
            'description':'The one question a person must answer before this question can be researched, and why. Answer it, then submit a revised question as a new run.'},
        'Decline':{**protocol.decline_schema(),
            'description':'Safety decline explicitly recorded by the model in a completed research turn.'},
        'ExecutionFinish':typed(ExecutionFinish),'ExecutionFinished':typed(ExecutionFinished),
        'CandidateMetadata':typed(CandidateMetadata),
        'CitationLeads':typed(CitationLeads),
        'Unscreened':{**typed(Unscreened),'description':'Retrieved, deduplicated records with no screening decision, in index order. screened counts include and exclude decisions; deferred records are counted apart and not listed.'},
        'UnscreenedRequest':obj({'limit':dict(I,minimum=1,default=50)}),
        'CitationLeadsRequest':obj({'anchors':dict(arr(dict(S,pattern=f'^{OPENALEX_ID}$')),
                                                  minItems=1,maxItems=3,uniqueItems=True)}, ['anchors']),
        'AdditionalSourceStatus':typed(SourceStatus),
        'OpenAlexBackoff':typed(protocol.OpenAlexBackoff),
        'DiscoveryReadiness':{**typed(protocol.DiscoveryReadiness),
            'description':'Read-only recorded-pause observation for the allowance now selected in the service data root. available means no recorded applicable pause blocks it, not a provider guarantee; no discovery or probe request is made.'},
        'OpenAlexRecheck':{**typed(protocol.OpenAlexRecheck),
            'description':'Outcome of one operator-requested recheck. At most one provider probe per cooldown; success releases only the actual allowance scoped hold, with the released hold and fresh observation audit-recorded.'},
        # Legacy count/quota fields keep their existing native/gateway shapes;
        # only the new readiness observation is pinned by this contract.
        'OpenAlexStatus':obj({'available':B,'keyword_searches_today':I,'full_day_observed':B,
            'rate_limit':O,'discovery':ref('DiscoveryReadiness')},['discovery'],closed=False),
        'DiscoverResult':obj({'candidate_metadata':ref('CandidateMetadata'), 'additional_sources':arr(ref('AdditionalSourceStatus')),
            'openalex_allowance':{'enum':['anonymous','configured_key']},
            'backoff':ref('OpenAlexBackoff'),'incomplete_reason':S,'complete':B,
            'status':{'enum':['complete','backoff','incomplete']},'pending_query_ids':arr(S)},closed=False),
        'DiscoverRequest':obj({'plan':ref('QuestionPlan'),'pages':dict(I,minimum=1,default=5)},['plan']),
        'AcquireRequest':obj({'ids':arr(S),'workers':dict(I,minimum=1,maximum=32,default=12),'retry_failed':B},['ids']),
        'AcquireResult':obj({'attempted':I,'sources_available':I,'receipts':arr(obj({
            'work_id':S,'title':nullable(S),
            'status':dict(S,description='public_download_retryable means a public copy attempt failed temporarily. '
                          'publication_identity_unverified means no acquired copy satisfied the bibliographic check. '
                          'An unavailable receipt can describe the access page in reason.'),
            'reason':S,'public_timeout_seen':B,'publication_identity_reason':S,
            'retry_not_before':dict(S,format='date-time',description='Ordinary acquisition can retry from this UTC time.'),
            'retry_delay_seconds':dict(I,description='Local backoff in seconds. A server retry deadline can defer acquisition further.'),
            'reference':ref('AgentReference')},['work_id','status'],closed=False))},
            ['attempted','sources_available','receipts']),
        'StudyTable':obj({'key':S,'studies':arr(O),'summary':obj({'studies':I,'reports':I,'subjects':arr(obj({
            'subject':S,'studies':I,'total':nullable(I),'reasons':arr(S)},['subject','studies','total','reasons']))},
            ['studies','reports','subjects']),'results':arr(O),'protocol_outcomes':arr(O),'editions':arr(O),'issues':arr(O)},
            ['key','studies','summary','results','protocol_outcomes','editions','issues']),
        'Syntheses':obj({'key':S,'syntheses':arr(O),'issues':arr(O)},['key','syntheses','issues']),
        'AnalysisImports':obj({'key':S,'imports':arr(O),'issues':arr(O)},['key','imports','issues']),
        'AnalysisImport':obj({'id':S,'synthesis_id':S,'file_name':S,'file_sha256':S,'imported_at':S,'edition':O,
                              'inputs_match':O,'reproduction':arr(O),'stale':arr(O)},['id','synthesis_id','file_sha256']),
        'AnalysisImportRequest':obj({'file_name':{'type':'string','minLength':1},'content':{'type':'string','minLength':1}},['file_name','content']),
        'ReviewProtocol':obj({'bundle_id':S,'registration':O,'versions':arr(O),'decisions':arr(O)},
                             ['bundle_id','registration','versions','decisions']),
        'EvaluationList':obj({'evaluations':arr(O)},['evaluations']),
        'Evaluation':obj({'id':S,'version':{'type':'integer'},'recorded_at':S,'freeze':O,'references':arr(O),'scope':O,
                          'configuration':O,'canary_version':{'anyOf':[S,{'type':'null'}]},
                          'run_revisions':arr(obj({'kind':S,'review':{'anyOf':[S,{'type':'null'}]},'mode':{'anyOf':[S,{'type':'null'}]},
                                                   'revision':revision},['kind','review','mode','revision'])),
                          'scorer_revision':revision,
                          'prompt_sha256':arr({'anyOf':[S,{'type':'null'}]}),'screening':arr(O),'comparisons':O,'extraction':{'anyOf':[O,{'type':'null'}]},
                          'disagreements':arr(O),'resolutions':arr(O),'unresolved':arr(O),'outside_reference':arr(O),
                          'limits':arr(S),'shown_limits':arr(S),'sha256':S,'url':S},
                         ['id','version','recorded_at','freeze','references','scope','configuration','canary_version','prompt_sha256',
                          'screening','comparisons',
                          'extraction','disagreements','resolutions','unresolved','outside_reference','limits','shown_limits','sha256','url']),
        'MethodsAppendix':typed(methods.Appendix),
        'PrismaReport':typed(prisma.Report),
        'DiscussionDraftRequest':obj({}),
        'DocumentProposalRequest':obj({}),
        'DocumentProposals':obj({'id':S,'key':S,'status':{'enum':['pending','complete','failed','interrupted']},
                                 'created_at':S,'updated_at':S,'document':S,'edition':nullable(S),'entries':arr(S),'left_out':arr(S),
                                 'note':nullable(S),'error':nullable(S),'model':S,'reasoning_effort':S,'prompt_reference':S,
                                 'session':O},
                                ['id','key','status','created_at','document','edition','entries','left_out','note','error','model',
                                 'reasoning_effort','prompt_reference']),
        'AuthorDocument':typed(author_documents.Document),
        'AuthorDocumentText':typed(author_documents.Stored),
        'AuthorDocuments':obj({'key':S,'documents':arr(typed(author_documents.Document)),
                               'unreadable':arr(obj({'id':S,'problem':S},['id','problem']))},['key','documents','unreadable']),
        'AuthorDocumentRequest':dict(obj({'kind':{'enum':list(author_documents.KINDS)},'file_name':dict(S,pattern=r'\S'),
                                          'input_id':dict(S,pattern=r'^[0-9a-f]{32}$'),'text':dict(S,pattern=r'\S')},
                                         ['kind','file_name']),
                                     oneOf=[{'required':['input_id']},{'required':['text']}],
                                     description='A text document is sent in a body of at most 64 KiB; a larger file is '
                                                 'uploaded to /api/inputs and sent by its input_id.'),
        'AssessmentDraftRequest':obj({'kind':{'enum':['bias','missing_results','certainty']},'target':dict(S,pattern=r'\S')},
                                     ['kind','target']),
        'AssessmentDraft':obj({'id':S,'key':S,'status':{'enum':['pending','complete','failed','interrupted']},
                               'created_at':S,'updated_at':S,'kind':{'enum':['bias','missing_results','certainty']},'target':S,
                               'edition':nullable(S),'entry':nullable(S),'error':nullable(S),'model':S,'reasoning_effort':S,
                               'prompt_reference':S,'session':O},
                              ['id','key','status','created_at','kind','target','edition','entry','error','model',
                               'reasoning_effort','prompt_reference']),
        'AssessmentDrafts':obj({'key':S,'drafts':arr(ref('AssessmentDraft'))},['key','drafts']),
        'DiscussionDraft':obj({'id':S,'key':S,'status':{'enum':['pending','complete','failed','interrupted']},
                               'created_at':S,'updated_at':S,'edition':nullable(S),'inputs':nullable(O),
                               'entry':nullable(S),'error':nullable(S),'model':S,'reasoning_effort':S,'prompt_reference':S,
                               'session':O},
                              ['id','key','status','created_at','edition','inputs','entry','error','model','reasoning_effort',
                               'prompt_reference']),
        'PrismaQuestions':typed(prisma_questions.Questions),
        'PrismaAnswersReceipt':typed(prisma_questions.Receipt),
        'InvestigationImportReceipt':typed(investigations_import.Receipt),
        'InvestigationImportRequest':obj({
            'request_id':{'type':'string','minLength':1,'maxLength':96,'pattern':r'^[^\s:]+$'},
            'expected_last_entry':dict(S,minLength=1),
            'by':obj({'name':dict(S,pattern=r'\S'),'role':dict(S,pattern=r'\S')},['name','role']),
            'interface':{'enum':list(prisma_questions.INTERFACES)},
            'synthesis_id':dict(S,pattern=r'^[^:/\s]+$'),'kind':{'enum':list(investigations_import.NEEDED)},
            'csv':dict(S,minLength=1),'file_name':dict(S,pattern=r'\S'),
            'factor':nullable(S),'pre_specified':{'type':['boolean','null']}},
            ['request_id','expected_last_entry','by','interface','synthesis_id','kind','csv','file_name']),
        'PrismaAnswersRequest':obj({
            'request_id':{'type':'string','minLength':1,'maxLength':96,'pattern':r'^[^\s:]+$'},
            'expected_last_entry':dict(S,minLength=1),
            'by':obj({'name':dict(S,pattern=r'\S'),'role':dict(S,pattern=r'\S')},['name','role']),
            'interface':{'enum':list(prisma_questions.INTERFACES)},
            'answers':dict(arr(dict(obj({'element':{'enum':list(prisma_questions.ELEMENTS)},
                                         'question':{'enum':list(prisma_questions.SHARED)},
                                         'judgement':{'enum':['reported','partial','not_used']},
                                         'text':dict(S,pattern=r'\S'),'evidence':dict(arr(dict(S,pattern=r'\S')),minItems=1),
                                         'replaces':nullable(S)},['judgement','text']),
                                    oneOf=[{'required':['element']},{'required':['question']}])),minItems=1,maxItems=200)},
            ['request_id','expected_last_entry','by','answers','interface']),
        'ReviewDecision':review_decisions.schema(),
        'ReviewAssessments':assessments.response_schema(),
        'ReviewCertainty':certainty.response_schema(),
        'ReviewMissingResults':missing_results.response_schema(),
        'ReviewInvestigations':investigations.response_schema(),
        'ReviewEntry':obj({'id':S,'previous':S,'subject_id':S,'request_id':S,'replaces':nullable(S),'recorded_at':S,
                           'interface':{'enum':list(review_history.INTERFACES)},'batch':S,'decision':ref('ReviewDecision')},
                          ['id','previous','replaces','recorded_at','decision']),
        'ReviewEdition':obj({'version':I,'bundle_id':S,'base_sha256':nullable(S),'last_entry':S,
                             'entries':arr(ref('ReviewEntry'))}, ['version','bundle_id','base_sha256','last_entry','entries']),
        'ReviewReceipt':obj({'last_entry':S}, ['last_entry']),
        'ClaimEnvelopes':obj({'key':S,'protocol':{'enum':['1.4','1.5','1.6']},
            'edition':obj({'number':nullable(I),'sha256':nullable(S),'reason':S,'envelopes_sha256':S},
                          ['number','sha256','envelopes_sha256'],closed=False),
            'last_entry':nullable(S),
            'served_issues':obj({'kinds':arr({'enum':['number_not_in_evidence']}),'listed':I,'with_issues':I,'note':S},
                                ['kinds','listed','with_issues','note']),
            'claims':arr(obj({'claim_id':S,'statement':nullable(S),'envelope':{'anyOf':[O,{'type':'null'}],
                                 'description':'The claim envelope in Resolvent contribution protocol 1.6, or in 1.5 or 1.4 for a set built before it, or null'},
                              'reason':nullable(S),'issues':arr(O),'passages':O,'anchors':O,'recorded_by':O,
                              'scope_notes':arr(S),'synthesis_id':S,
                              'origins':dict(obj({},closed=False),additionalProperties={'enum':['result_field','claim_field','text_checked']},
                                             description='For each envelope number, by its JSON path, where it came from: '
                                                         'result_field, a study result field recorded for it; '
                                                         'claim_field, a quantity the claim records it asserts; or '
                                                         'text_checked, the statement or result text read and checked '
                                                         'against the result'),
                              'decision':dict(obj({'entry_id':S,'entry_ids':arr(S),'decided_by':{},'reason':nullable(S),
                                                   'recorded_at':nullable(S)},['entry_id','entry_ids','decided_by'],closed=False),
                                              description='The standing person decision on this claim, read from the '
                                                          'review history, so its reason has its current wording'),
                              'design':dict(obj({'studies':arr(obj({'study_id':S,'allocation':{'enum':list(protocol.ALLOCATIONS)},
                                                                    'from':{'enum':['allocation','design','no_study_record']}},
                                                                   ['study_id','allocation','from'])),
                                                 'results':arr(obj({'study_result_id':nullable(S),
                                                                    'compares_randomised_arms':{'enum':[*protocol.RANDOMISED_ARMS,'not_recorded',None]}},
                                                                   ['study_result_id','compares_randomised_arms']))},
                                                ['studies','results']),
                                            description='The studies the claim names, each with how it assigned what it compares '
                                                        'and where Canary read that (its allocation, or its design text for a '
                                                        'study recorded before allocation), and each result the claim rests on '
                                                        'with whether it compares randomised arms (not_recorded before that was asked)'),
                              'stored_decision':dict(O,description='The decision the stored set names when it names other '
                                                                   'entries than the review history now does')},
                             ['claim_id','statement','envelope','reason','issues','passages'],closed=False)),
            'studies':arr(O),'studies_not_sent':arr(O),'unattached':arr(O),
            'counts':obj({'claims':I,'with_envelope':I,'with_issues':I,'values':I,'values_without_span':I}),
            'built':obj({'builder_sha256':S,'current_builder_sha256':S,'older_builder':B,'decisions_since':arr(S),
                         'checked_through':nullable(S),
                         'set_builder_sha256':dict(nullable(S),description='The code that built the stored set. When it '
                                                   'differs from builder_sha256, a later check found the edition sends '
                                                   'the same envelopes, and the set\'s issues, anchors and passages are '
                                                   'as that code found them'),
                         'latest_edition':I,'export':obj({'claims':O,'error':S,'partial':B,'not_mapped':O,'studies_left_out':O,'contribution_issues':arr(S)},[])},
                        ['builder_sha256','current_builder_sha256','older_builder','decisions_since','latest_edition']),
            'rebuild':obj({'outcome':{'enum':['new_edition','stored','unchanged']},'reasons':arr(S)},['outcome','reasons']),
            'decision_text':obj({'source':fixed('review history'),'stored_as_of_edition':I,'note':S},
                                ['source','stored_as_of_edition','note']),
            'sent':{'anyOf':[obj({'edition':I,'protocol':{'enum':['1.4','1.5','1.6']},'built_at':{'enum':['sealing','correction','rebuild']},'built':B,
                                  'builder':obj({'version':nullable(S),'builder_sha256':nullable(S)}),
                                  'claims':I,'with_envelope':I,'graded':obj({},closed=False),'relations':{'type':'object','additionalProperties':{'enum':list(protocol.RELATIONS)}},'reason':S,
                                  'not_sent':arr(obj({'claim_id':S,'reason':S},['claim_id','reason'])),
                                  'unmapped':arr(obj({'canary_claim_id':S,'reason':S},['canary_claim_id','reason'])),
                                  'studies_left_out':arr(obj({'study_id':S,'reason':S},['study_id','reason'])),
                                  'contribution_issues':arr(S)},
                                 ['edition','protocol','built_at','built','builder','claims','with_envelope']),
                             {'type':'null'}],
                    'description':'What the latest contribution edition sends under Resolvent contribution protocol '
                                  '1.4 or 1.5: its number, whether its bytes carry the envelopes, when they were built, by which '
                                  'builder, and each claim sent without one with the reason; null for an edition sent '
                                  'under an older protocol'}},
            ['key','protocol','edition','last_entry','claims','studies','studies_not_sent','unattached','counts','built',
             'sent']),
        'EnvelopeRebuildRequest':obj({},[]),
        'Measurement':obj({'key':S,'state':{'enum':['not_started','started']},
            'edition':obj({'number':nullable(I),'sha256':nullable(S),'reason':S},['number','sha256'],closed=False),
            'reason':S,'setup_entry':S,'seed':I,'scored_edition':obj({'number':I,'sha256':S}),
            'proposed_setup':{'anyOf':[obj({'entry_id':S,'decision':O},['entry_id','decision']),{'type':'null'}]},
            'rows':arr(obj({'id':S,'claim_id':S,'statement':S,'number':O,'anchor':{'anyOf':[O,{'type':'null'}]},
                            'scope':{'anyOf':[O,{'type':'null'}]},'passages':arr(O),
                            'values':{'enum':['pass','fail','not_covered',None]},'disagree':B,'sampled':B,
                            'score':{'anyOf':[O,{'type':'null'}]},'scored_by':{'anyOf':[O,{'type':'null'}]},
                            'score_entry':nullable(S),'scorer_score':{'anyOf':[obj({'entry_id':S,'measurement':O,'proposed_by':O,
                                                                                     'reason':S}),{'type':'null'}]},
                            'review':{'enum':['flagged','sampled','escalated','rejected',None]},'reviewed':B,'rejected':B,'changed':B},
                           ['id','claim_id','number','anchor','passages','values','disagree','sampled','score'],closed=False)),
            'scorer':{'anyOf':[ref('MeasurementScorer'),{'type':'null'}]},'offered_scorer':ref('MeasurementOfferedScorer'),
            'scoring_refused':dict(nullable(S),description='Why the service refuses to run the scorer the setup names, '
                'such as a scorer prompt it no longer runs or a newer edition; a new setup is the remedy. Null when the '
                'scorer can run, or the setup names none.'),
            'scoring':arr(ref('MeasurementScoring')),
            'unmatched_verdicts':arr(O),'claims_sharing_id':arr(O),'sample':arr(S),'last_entry':S,
            'standing_conflicts':arr(obj({'subject_id':S,'entry_ids':arr(S)},['subject_id','entry_ids'])),
            'built':{'anyOf':[O,{'type':'null'}]},
            'unreadable_decisions':arr(obj({'entry_id':S,'subject_id':S,'problem':S},['entry_id','subject_id','problem'])),
            'unreadable_passages':arr(obj({'file':S,'line':I},['file','line'])),
            'dropped':arr(obj({'id':S,'claim_id':S,'number':O,'reason':{'enum':['publication year','isotope label',
                                                                                 'strain or product code','table or figure label',
                                                                                 'describes the run', 'design name', 'registration code']},
                               'context':S,'values':{'enum':['pass','fail','not_covered',None]},
                               'cites':obj({'surname':S,'years':arr(I)},['surname','years'])},
                              ['id','claim_id','number','reason','context','values'])),
            'result':obj({'outcome':{'enum':['pass','fail','incomplete','edition_changed']},'checks':O,'numbers':I,
                          'anchored':I,'anchored_by_origin':obj({'result_field':I,'claim_field':I,'text_checked':I},
                                                                ['result_field','claim_field','text_checked']),'values_covered':I,'envelope_errors':O,'values_errors':O,'margin':S,
                          'agreeing_weights':obj({'anchored':S,'unanchored':S},['anchored','unanchored']),'unscored':arr(S),'confirmed_envelope_errors':arr(S),'invented':arr(S),'unanchored_invented':arr(S),
                          'strengthened':arr(S),'values_check':obj({'retired_for':I,'kept_for':I,'errors_on_unanchored':O},['retired_for','kept_for','errors_on_unanchored']),
                          'scored_by':obj({'by':{'enum':['person','software','mixed','nobody']},
                                           'label':{'enum':['scored by a person','scored by software',
                                                            'partly scored by software','not scored']},
                                           'person':I,'software':I,'models':arr(S)},
                                          ['by','label','person','software','models']),
                          'review':{'anyOf':[ref('MeasurementReview'),{'type':'null'}]}},closed=False)},
            ['key','state','edition']),
        'MeasurementScorer':obj({'model':S,'version':S,'reasoning_effort':S,'prompt_sha256':S,'research_model':S,
                                 'builder_model':S}),
        'MeasurementOfferedScorer':obj({'model':S,'version':S,'reasoning_effort':S,'prompt_sha256':S,'prompt':S,
                                        'research_model':nullable(S)}),
        'MeasurementReview':obj({'state':{'enum':['waiting_for_scorer','reviewing','complete']},'rows':I,
                                 'scored_by_scorer':I,'waiting':arr(S),'flagged':arr(S),'marked_right':I,'sampled':arr(S),
                                 'found_wrong':arr(S),'rejected':arr(S),'escalated':B,'to_review':I,'reviewed':I,'unreviewed':arr(S),
                                 'reviewed_beyond_plan':I,'changed':arr(S),'scorer':ref('MeasurementScorer'),
                                 'problem':nullable(S)}),
        'MeasurementScoringRequest':obj({}),
        'MeasurementScoring':obj({'id':S,'key':S,'status':{'enum':['pending','complete','failed','interrupted']},
                                  'created_at':S,'updated_at':S,'edition':nullable(S),'rows':I,'scored':I,'entries':arr(S),
                                  'left_out':arr(S),'note':nullable(S),'error':nullable(S),'model':S,'reasoning_effort':S,
                                  'prompt_reference':S,'sessions':arr(O)},
                                 ['id','key','status','created_at','edition','rows','scored','entries','left_out','note','error',
                                  'model','reasoning_effort','prompt_reference']),
        'ValueCorrectionForm':obj({'subject_id':S,'record':{'enum':['result','study']},'id':S,'field':S,
            'kind':{'enum':['value','count','registration','label','shares','population','precision_kind','allocation','arms']},
            'schema':O,'current':{},'edition':dict(I,minimum=1),
            'claims':arr(obj({'claim_id':S,'text':nullable(S)},['claim_id','text'])),
            'summary':arr(obj({'index':dict(I,minimum=1),'text':nullable(S)},['index','text'])),
            'paired':{'anyOf':[obj({'id':S,'field':S},['id','field']),{'type':'null'}]},
            'passages':arr(obj({'id':S,'reference_id':nullable(S),'text':S},['id','reference_id','text']))},
            ['subject_id','record','id','field','kind','schema','current','edition','claims','summary',
             'paired','passages']),
        'ContributionEditions':obj({'editions':arr(obj({
            'number':I,'last_entry':nullable(S),'sha256':S,'previous_sha256':nullable(S),'sealed_sha256':S,'bytes':I,'within_limit':B,
            'corrections':arr(obj({'entry_id':S,'recorded_at':nullable(S),'record':{'enum':['result','study']},'id':S,
                                   'field':S,'old':{},'new':{},'claims':arr(obj({'claim_id':S,'outcome':{'enum':['revised','unchanged','withdrawn']},
                                                                              'text':nullable(S)},['claim_id','outcome','text'])),
                                   'summary':arr(obj({'index':I,'outcome':{'enum':['revised','unchanged']},'text':nullable(S)},
                                                     ['index','outcome','text'])),
                                   'reason':S,'evidence':arr(S),'decided_by':O,'checked_by':{}},
                                  ['entry_id','record','id','field','old','new','claims','reason','evidence','decided_by'])),
            'corrections_withheld':I,'envelopes_sha256':nullable(S),'envelopes_refused':S,
            'protocol':nullable(S),
            'edition':obj({'number':I,'replaces_sha256':nullable(S)},['number','replaces_sha256'],closed=False),
            'envelopes':{'anyOf':[obj({},closed=False),{'type':'null'}]},
            'provenance':obj({'reasons':arr({'enum':['value corrections recorded','envelope builder changed',
                                                     'envelope decisions recorded','envelopes changed',
                                                     'envelopes not sent with this edition']}),
                              'entry_ids':arr(S),
                              'recorded_by':obj({'kind':fixed('software'),'name':S,'version':nullable(S),
                                                 'builder_sha256':nullable(S),'error':S},
                                                ['kind','name','version','builder_sha256']),
                              'builder_sha256':obj({'previous':nullable(S),'current':nullable(S)},['previous','current'])},
                             ['reasons','entry_ids','recorded_by'])},
            ['number','last_entry','sha256','previous_sha256','bytes','within_limit','corrections','envelopes_sha256']))},
            ['editions']),
        'ReviewDecisionRequest':obj({'decision':ref('ReviewDecision'),'replaces':nullable(S),
            'interface':{'enum':list(review_history.INTERFACES),'description':'The interface the decision came through'},
            'request_id':{'type':'string','minLength':1,'maxLength':128,'not':{'pattern':r'\s'}},'expected_last_entry':dict(S,minLength=1)},
            ['decision','request_id','expected_last_entry']),
        'ReadSourceRequest':obj({'reference_id':S,'match':nullable(S),'page':nullable(dict(I,minimum=1)),
                                 'context':dict(I,minimum=0,default=2),'limit':dict(I,minimum=1,default=8)},['reference_id']),
        'FinalizeRequest':obj({'investigation':ref('GeneratedInvestigation')})}


def _query_schema():
    shape = protocol.question_plan_schema(ADDITIONAL_SOURCES)
    outcomes = shape['properties']['outcomes']
    outcomes['items'] = {'anyOf': [outcomes['items'], S]}
    shape['properties']['queries']['items']['required'].remove('source')
    for field in ('screening_instructions', *protocol.PROTOCOL_FIELDS):
        shape['required'].remove(field)
    shape['description'] = ('Runs that record a review protocol require ' + ', '.join(protocol.PROTOCOL_FIELDS) +
                            ' and an object with name, unit, time_point and effect_measure for each outcome. '
                            'Earlier runs also accept outcome names as strings. A plan that changes the '
                            'recorded protocol requires amendment_reason.')
    return shape


def document():
    result = {'openapi':'3.1.0','info':{'title':'Canary research API','version':'1.0.0',
        'description':'Owner-operated research service. Submission is asynchronous; execution, scientific audit and source binding are separate. Unknown/legacy values remain explicit.'},
        'servers':[{'url':'/'}],'paths':{},'components':{'schemas':schemas()}}
    def op(identifier, method, path, summary, response='Object', *, body=None, params=(), status=200,
           mcp=False, readonly=None, media='application/json', mcp_body=None):
        operation = {'operationId':identifier,'summary':summary,'responses':{
            str(status):{'description':'Result','content':{media:{'schema':ref(response) if media=='application/json' else {'type':'string','format':'binary'}}}},
            'default':{'description':'Error; unavailable/partial state is never acceptance','content':{'application/json':{'schema':ref('Error')}}}}}
        parameters = []
        for name, location, schema, required in params:
            parameters.append({'name':name,'in':location,'required':required,'schema':schema})
        if parameters: operation['parameters'] = parameters
        if body:
            operation['requestBody'] = {'required':True,'content':{'application/json':{'schema':ref(body)}}}
        if mcp:
            operation['x-canary-mcp'] = {'name':'canary_'+identifier,'readOnly':readonly if readonly is not None else method=='get'}
            if mcp_body: operation['x-canary-mcp']['bodySchema'] = ref(mcp_body)
        result['paths'].setdefault(path,{})[method] = operation
    key = ('key','path',S,True)
    source = ('source_id','path',S,True)
    op('status','get','/api/status','Inspect service, storage and extraction; not a model-access certificate','ServiceStatus',mcp=True)
    op('connection','get','/api/connection','Read the service-host Codex connection; no login or inference','ConnectionStatus',mcp=True)
    op('footprint','get','/api/footprint','Read configured local research footprint and last scan','Footprint',mcp=True)
    op('refresh_footprint','post','/api/footprint/refresh','Index existing research without modifying sources','Footprint',body='FootprintRefreshRequest',mcp=True)
    op('auth_status','get','/api/auth/status','Inspect the service-owned Codex login','AuthStatus',mcp=True)
    op('auth_usage','get','/api/auth/usage','Read provider-reported rate-limit windows for the connected account; cached for up to a minute and never a research gate','AuthUsage',mcp=True)
    op('auth_login','post','/api/auth/login','Start native Codex login; a human completes the challenge','Login',body='LoginRequest',mcp=True)
    op('auth_progress','get','/api/auth/login/{id}','Read pending native login','Login',params=[('id','path',S,True)],mcp=True)
    op('auth_cancel','post','/api/auth/login/{id}/cancel','Cancel pending native login','Login',body='Object',params=[('id','path',S,True)],mcp=True)
    op('auth_logout','post','/api/auth/logout','Sign out of the shared native credential context','AuthStatus',body='Object',mcp=True)
    op('compile','post','/api/runs/compile','Compile only; no search or scientific inference','CompiledResearch',body='CompileRequest',mcp=True,readonly=True)
    op('ask','post','/api/runs','Submit research and return its run key','RunStarted',body='RunSubmission',status=201,mcp=True,mcp_body='NativeSubmission')
    op('runs','get','/api/runs','List registered runs and honest live state','Runs',mcp=True)
    op('run','get','/api/runs/{key}','Inspect one run and its available controls','Run',params=[key],mcp=True)
    op('cancel','post','/api/runs/{key}/cancel','Stop native worker/tools; preserve committed evidence','RunControl',params=[key],body='Object',status=202,mcp=True)
    op('resume_run','post','/api/runs/{key}/resume','Resume the paused phase on the original native thread',
        'RunControl',params=[key],body='CapacityResumeRequest',status=202,mcp=True)
    op('interrupt_correction','post','/api/runs/{key}/interrupt-correction',
        'Stop this correction round and finalize using the last valid audit','CorrectionStatus',
        params=[key],body='InterruptCorrection',status=202,mcp=True)
    op('continue_corrections','post','/api/runs/{key}/continue-corrections',
        'Start a new correction pass from the frozen source and last bound audit','CorrectionContinuationStarted',
        params=[key],body='ContinueCorrections',status=201,mcp=True)
    op('resume_finalization','post','/api/runs/{key}/resume-finalization',
        'Resume from a validated audit checkpoint, package a saved verified result, or start audit from preserved research output','RunControl',
        params=[key],body='ResumeFinalizationRequest',status=202,mcp=True)
    op('rerun','post','/api/runs/{key}/rerun','Repeat saved settings in a new workspace','RunStarted',params=[key],body='Object',status=201,mcp=True)
    for verb in ('pause','unpause'):
        op(verb,'post','/api/runs/{key}/'+verb,'Retained container control; native workers use cancel','RunControl',params=[key],body='Object')
    op('research','get','/api/runs/{key}/research','Read findings, binding issues, coverage and separate audit','ResearchResponse',params=[key],mcp=True)
    op('revision','get','/api/runs/{key}/revisions/{round}/{kind}','Read a hash-checked original research, audit or correction record after source cleanup','RevisionArtifact',
        params=[key,('round','path',dict(I,minimum=0),True),('kind','path',{'enum':['research','audit','correction']},True)],mcp=True)
    op('bundle','get','/api/runs/{key}/bundle','Read bundle settings, artifact hashes and findings','BundleResponse',params=[key],mcp=True)
    op('study_table','get','/api/runs/{key}/studies','Read the studies behind the reviewed reports','StudyTable',params=[key],mcp=True)
    op('syntheses','get','/api/runs/{key}/syntheses','Read how the studies were combined into findings','Syntheses',params=[key],mcp=True)
    op('analyses','get','/api/runs/{key}/analyses','Read imported analyses with their input and reproduction checks','AnalysisImports',params=[key],mcp=True)
    op('import_analysis','post','/api/runs/{key}/analyses','Import an analysis file for a synthesis; the file is kept unchanged',
       'AnalysisImport',body='AnalysisImportRequest',params=[key],status=201,mcp=True)
    op('review_protocol','get','/api/runs/{key}/prisma/protocol','Export the dated review protocol','ReviewProtocol',params=[key],mcp=True)
    op('evaluations','get','/api/evaluations','List published evaluations of Canary against reference reviews','EvaluationList',mcp=True)
    op('evaluation','get','/api/evaluations/{evaluation_id}','Read one evaluation: its scope, configuration, scores, disagreements and limits',
       'Evaluation',params=[('evaluation_id','path',S,True)],mcp=True)
    op('methods_appendix','get','/api/runs/{key}/prisma/methods','Read the methods appendix','MethodsAppendix',params=[key],mcp=True)
    op('prisma_checklist','get','/api/runs/{key}/prisma/checklist','Read the linked PRISMA checklist','PrismaReport',params=[key],mcp=True)
    op('prisma_questions','get','/api/runs/{key}/prisma/questions',
       'List the checklist elements an author can answer, with their current answers and who supplied each','PrismaQuestions',params=[key],mcp=True)
    op('record_prisma_answers','post','/api/runs/{key}/prisma/answers',
       'Record one person\'s answers to checklist elements in one edition; an answer that cannot be recorded is reported and the rest are saved. '
       'An agent records only answers the named person gave, and that person is the decider',
       'PrismaAnswersReceipt',params=[key],body='PrismaAnswersRequest',mcp=True)
    op('import_investigations','post','/api/runs/{key}/investigations/import',
       'Import the subgroup, meta-regression or sensitivity analyses an analysis program exported as CSV for one synthesis, '
       'one decision per analysis by the named person; a row that cannot be read is reported and the rest are imported',
       'InvestigationImportReceipt',params=[key],body='InvestigationImportRequest',mcp=True)
    for path in ('/api/runs/{key}/prisma/answers', '/api/runs/{key}/investigations/import'):
        answers = result['paths'][path]['post']['responses']
        for status, description in (('400', 'Invalid request'), ('404', 'Unknown research bundle'),
                                    ('409', 'A newer review edition exists'), ('411', 'Content-Length required'),
                                    ('413', 'Request exceeds 65536 bytes'), ('500', 'Review storage error')):
            answers[status] = {'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    op('prisma_report','get','/api/runs/{key}/prisma/report','Read the PRISMA reporting appendix',params=[key],media='text/html')
    op('review_assessments','get','/api/runs/{key}/assessments',
       'Read recorded bias assessments beside their studies: proposals, disputes, RoB 2 differences and inputs changed since',
       'ReviewAssessments',params=[key],mcp=True)
    op('draft_discussion','post','/api/runs/{key}/discussion/drafts',
       'Draft the review\'s discussion as a software proposal from its recorded ratings, assessments, limitations, summary '
       'and claims; a person then accepts, edits or rejects it','DiscussionDraft',params=[key],body='DiscussionDraftRequest',
       status=202,mcp=True)
    op('draft_assessment','post','/api/runs/{key}/assessment-drafts',
       'Draft a risk-of-bias assessment for a study result (kind bias, target its id), a missing-results assessment or a '
       'certainty rating for a synthesis (target its id) as a software proposal citing the records and passages it rests '
       'on; it counts only once a person accepts or edits it','AssessmentDraft',params=[key],body='AssessmentDraftRequest',
       status=202,mcp=True)
    op('assessment_drafts','get','/api/runs/{key}/assessment-drafts',
       'List the assessment drafts still being written for a run','AssessmentDrafts',params=[key],mcp=True)
    op('assessment_draft','get','/api/runs/{key}/assessment-drafts/{draft_id}',
       'Read an assessment draft: its status, the edition it drew on and the proposal it recorded','AssessmentDraft',
       params=[key,('draft_id','path',S,True)],mcp=True)
    op('author_documents','get','/api/runs/{key}/documents',
       'List the protocols, registration records and manuscripts an author uploaded for a run','AuthorDocuments',params=[key],mcp=True)
    op('author_document','get','/api/runs/{key}/documents/{document_id}',
       'Read one uploaded author document with its SHA-256 and the passages a proposal cites','AuthorDocumentText',
       params=[key,('document_id','path',S,True)],mcp=True)
    op('upload_author_document','post','/api/runs/{key}/documents',
       'Store an author\'s protocol, registration record or manuscript, sent as the input_id of a file uploaded to /api/inputs '
       'or as the text of a text or markdown file, kept with its SHA-256 and split into passages','AuthorDocument',
       params=[key],body='AuthorDocumentRequest',status=201,mcp=True)
    op('propose_document_answers','post','/api/runs/{key}/documents/{document_id}/proposals',
       'Propose answers to the checklist elements only an author answers from one stored author document, each citing its '
       'passages, as software proposals a person then accepts, edits or rejects','DocumentProposals',
       params=[key,('document_id','path',S,True)],body='DocumentProposalRequest',status=202,mcp=True)
    op('document_proposals','get','/api/runs/{key}/documents/{document_id}/proposals/{proposal_id}',
       'Read a proposal session: its status, the edition it drew on and the proposals it recorded','DocumentProposals',
       params=[key,('document_id','path',S,True),('proposal_id','path',S,True)],mcp=True)
    op('discussion_draft','get','/api/runs/{key}/discussion/drafts/{draft_id}',
       'Read a discussion draft: its status, the edition it drew on and the proposal it recorded','DiscussionDraft',
       params=[key,('draft_id','path',S,True)],mcp=True)
    op('review_certainty','get','/api/runs/{key}/certainty',
       'Read recorded certainty ratings by outcome beside their syntheses, where each finding appears, inputs changed '
       'since, and the discussion with its limitations','ReviewCertainty',params=[key],mcp=True)
    op('review_investigations','get','/api/runs/{key}/investigations',
       'Read the subgroup analyses, meta-regressions, sensitivity analyses, funnel plots and asymmetry tests recorded beside '
       'each synthesis, with proposals, earlier versions and disagreements','ReviewInvestigations',params=[key],mcp=True)
    op('review_missing_results','get','/api/runs/{key}/missing-results',
       'Read recorded assessments of bias from missing results for each synthesis: omitted outcomes, studies without '
       'located results, access limits and inputs changed since','ReviewMissingResults',params=[key],mcp=True)
    decisions = '/api/runs/{key}/review-decisions'
    op('review_edition','get',decisions,'Read the latest or a named review edition','ReviewEdition',
       params=[key,('last_entry','query',S,False)],mcp=True)
    op('record_review_decision','post',decisions,'Record or correct a review decision','ReviewReceipt',
       params=[key],body='ReviewDecisionRequest',mcp=True)
    for method, status, description in (
        ('get', '400', 'Review decisions require a versioned research bundle'),
        ('get', '404', 'Unknown bundle or edition'),
        ('post', '400', 'Invalid decision request'),
        ('post', '404', 'Unknown research bundle'), ('post', '409', 'Conflicting decision or request ID'),
        ('post', '411', 'Content-Length required'), ('post', '413', 'Decision request exceeds 65536 bytes'), ('post', '500', 'Review storage error'),
        ('get', '500', 'Review storage error'),
    ):
        result['paths'][decisions][method]['responses'][status] = {
            'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    op('claim_envelopes','get','/api/runs/{key}/claim-envelopes',
       'Read every claim of a finished run with its claim envelope in Resolvent contribution protocol 1.6, or why it has '
       'none, as stored with the newest contribution edition that has them, named by its number and SHA-256, with each value tied to its '
       'words in the claim where it can be, the passages beside it and the study records the envelopes name. A read '
       'never builds envelopes or makes an edition; built says whether older code built them, so they may be out of date, which '
       'decisions were recorded since and the latest edition, which may have none yet. A set built before 1.6 says 1.5 or 1.4 in '
       'protocol. A run sealed under protocol 1.4 or later '
       'serves the envelopes built when it was sealed until an edition is stored, and sent says what the edition\'s own '
       'bytes carry',
       'ClaimEnvelopes',params=[key],mcp=True)
    op('rebuild_claim_envelopes','post','/api/runs/{key}/claim-envelopes/rebuild',
       'Rebuild a finished run\'s claim envelopes with the current builder. The latest edition takes them if it has none; '
       'when the builder changed or the envelopes differ, a new contribution edition takes them, recorded as software with '
       'the builder\'s version and SHA-256 and why; equal envelopes are only noted as checked. Under protocol 1.4 or later the '
       'envelopes travel in the edition\'s bytes, and a new edition is sent under 1.6, so an edition that does not already carry them is followed by one that '
       'does, and an edition is made only when its bytes would change: otherwise the rebuild is noted as checked '
       'through the latest decision, given in built.checked_through; envelopes that cannot be mapped onto the '
       'contribution make no edition',
       'ClaimEnvelopes',params=[key],body='EnvelopeRebuildRequest',mcp=True)
    for status, description in (('404', 'Unknown research bundle'),
                                ('409', 'The research bundle has not finished, Canary\'s installed version differs from its '
                                        'source, decisions kept arriving during the rebuild, the rebuilt envelopes '
                                        'cannot be mapped onto the contribution, or a retained run\'s null '
                                        'fields cannot be read: its sealed manifest records no answer while its '
                                        'inventory is not a list or its investigation schema\'s SHA-256 is not '
                                        'text or matches no schema file Canary has written'),
                                ('500', 'The recorded review history or a stored contribution edition could not be read')):
        result['paths']['/api/runs/{key}/claim-envelopes/rebuild']['post']['responses'][status] = {
            'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    for status, description in (('404', 'Unknown research bundle'),
                                ('409', 'The research bundle has not finished, or no envelopes are stored for it yet; '
                                        'sent then says what the latest edition sends, and the error names why a 1.4 or later '
                                        'edition was sent without envelopes'),
                                ('500', 'The recorded review history or a stored contribution edition could not be read')):
        result['paths']['/api/runs/{key}/claim-envelopes']['get']['responses'][status] = {
            'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    op('measurement','get','/api/runs/{key}/measurement',
       'Read the measurement of a finished run: one row per number in each claim with the envelope value that anchors '
       'it, the source passages and the Values verdict; the rows to score, drawn with the recorded seed; the scores '
       'recorded as measurement: review decisions; and the estimated envelope and Values errors with pass or fail',
       'Measurement',params=[key],mcp=True)
    for status, description in (('404', 'Unknown research bundle'),
                                ('409', 'The research bundle has not finished, or no envelopes are stored for it yet'),
                                ('500', 'The recorded review history or a stored contribution edition could not be read')):
        result['paths']['/api/runs/{key}/measurement']['get']['responses'][status] = {
            'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    op('measurement_scoring_start','post','/api/runs/{key}/measurement/scoring',
       'Have the scorer the measurement setup names score every number it has not scored, from the row form a person '
       'fills in without the Values verdict; each score is recorded as a software proposal naming the scorer model, its '
       'version and the SHA-256 of its prompt','MeasurementScoring',body='MeasurementScoringRequest',params=[key],
       status=202,mcp=True)
    op('measurement_scoring','get','/api/runs/{key}/measurement/scoring/{scoring_id}',
       'Read a scoring session: its status, how many numbers it was given and scored, and the proposals it recorded',
       'MeasurementScoring',params=[key,('scoring_id','path',S,True)],mcp=True)
    op('value_correction_form','get','/api/runs/{key}/value-correction',
       'Read what correcting one field of the latest contribution edition needs: the shape its new value takes, its value '
       'as sent, the claims and executive summary entries the correction must answer for, the study whose matching copy '
       'it also corrects, and the passages the run holds from the record\'s reports. Record the correction as a review '
       'decision','ValueCorrectionForm',
       params=[key,('subject','query',dict(S,pattern=r'^value:(result|study):[^/\s]+(/[^/\s]+)+$'),True)],mcp=True)
    for status, description in (('400', 'Canary cannot correct this field, or the latest edition does not send it'),
                                ('404', 'Unknown research bundle'),
                                ('500', 'The stored contribution editions could not be read')):
        result['paths']['/api/runs/{key}/value-correction']['get']['responses'][status] = {
            'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    op('contribution_editions','get','/api/runs/{key}/contribution-editions',
       'List the contribution editions: edition 1 is the sealed export; each later one is the complete export with the '
       'decided value corrections applied, listing them, its number and the SHA-256 of the edition before it',
       'ContributionEditions',params=[key],mcp=True)
    op('contribution_edition','get','/api/runs/{key}/contribution-editions/{number}',
       'Download the exact bytes of one contribution edition','Object',
       params=[key,('number','path',dict(I,minimum=1),True)],mcp=True)
    result['paths']['/api/runs/{key}/contribution-editions/{number}']['get']['responses']['422'] = {
        'description':'Edition above the file size Resolvent accepts; it is stored but not served whole',
        'content':{'application/json':{'schema':ref('ContributionTooLarge')}}}
    for path, status, description in (
        ('/api/runs/{key}/contribution-editions', '400', 'The run has no contribution'),
        ('/api/runs/{key}/contribution-editions', '404', 'Unknown research bundle'),
        ('/api/runs/{key}/contribution-editions', '500', 'The stored contribution editions could not be read'),
        ('/api/runs/{key}/contribution-editions/{number}', '400', 'The run has no contribution'),
        ('/api/runs/{key}/contribution-editions/{number}', '404', 'Unknown research bundle or contribution edition'),
        ('/api/runs/{key}/contribution-editions/{number}', '500', 'The stored contribution editions could not be read'),
    ):
        result['paths'][path]['get']['responses'][status] = {
            'description':description, 'content':{'application/json':{'schema':ref('Error')}}}
    op('archive','get','/api/runs/{key}/bundle/archive','Download a finished bundle with exact saved materials',params=[key],media='application/zip')
    op('artifact','get','/api/runs/{key}/bundle/artifacts/{artifact_path}','Download one hash-checked inventoried artifact',params=[key,('artifact_path','path',S,True)],media='application/octet-stream')
    op('export','get','/api/runs/{key}/exports/{connector}',
       'Download a compact export within 10 MiB. An oversized verified compact export returns a manifest, '
       'including when admission is held for unresolved study accounting. '
       'Request each numbered part with part, then verify and reassemble the exact file. Expanded returns a reading copy.',
       response='ExportResponse',
       params=[key,('connector','path',{'enum':['resolvent']},True),
               ('representation','query',{'enum':['compact','expanded'],'default':'compact'},False),
               ('part','query',dict(I,minimum=1,description='One-based part number from the compact export manifest.'),False)],mcp=True)
    export_responses = result['paths']['/api/runs/{key}/exports/{connector}']['get']['responses']
    export_responses['400'] = {
        'description':'Invalid export request',
        'content':{'application/json':{'schema':{'anyOf':[ref('InvalidExportPart'),ref('Error')]}}}}
    export_responses['422'] = {
        'description':'Oversized legacy export without a verified final projection',
        'content':{'application/json':{'schema':ref('ContributionTooLarge')}}}
    op('source_context','get','/api/runs/{key}/sources/{source_id}/context','Read exact passages and broader saved section or paper','SourceContext',
       params=[key,source,('paragraph_id','query',S,False),('scope','query',{'enum':['section','paper'],'default':'section'},False)],mcp=True)
    op('source_file','get','/api/runs/{key}/sources/{source_id}/file','Download the saved original source; never an abstract substitute',params=[key,source],media='application/octet-stream')
    op('run_log','get','/api/runs/{key}/log','Read recorded progress and launcher output',params=[key,('tail','query',dict(I,minimum=1,default=200),False),('stream','query',{'enum':['all','timeline','console']},False)],mcp=True)
    op('log','get','/api/log','Read run times, coverage, answer availability and token accounting','Log',mcp=True)
    op('usage','get','/api/usage','Read recorded usage; missing values remain unknown',mcp=True)
    op('thread_usage','get','/api/usage/threads/{thread_id}','Read native usage in the service credential context',params=[('thread_id','path',S,True)],mcp=True)
    op('openalex_status','get','/api/sources/openalex/status','Read source search counts, known provider quota, and read-only discovery readiness for the actual allowance; no provider request is made','OpenAlexStatus',mcp=True)
    op('keyword_search','post','/api/sources/openalex/search','Search one OpenAlex page using the shared provider allowance. Returns candidate metadata without research or inference.','KeywordSearch',body='KeywordSearchRequest',mcp=True)
    # Operator-only mutation: deliberately not an MCP tool, so research agents cannot release holds.
    op('openalex_recheck','post','/api/sources/openalex/recheck','Operator-requested bounded recheck of the actual allowance recorded hold; a successful fresh response releases only that allowance hold','OpenAlexRecheck',body='OpenAlexRecheckRequest')
    op('import_run','post','/api/runs/import','Register an explicit service-host bundle directory','Run',body='ImportRequest',status=201)
    result['paths']['/api/runs/import']['post']['responses']['200'] = deepcopy(result['paths']['/api/runs/import']['post']['responses']['201'])
    result['paths']['/api/runs/import']['post']['responses']['409'] = {
        'description':'Conflicting imported review history', 'content':{'application/json':{'schema':ref('Error')}}}
    result['paths']['/api/runs/import']['post']['responses']['500'] = deepcopy(result['paths'][decisions]['get']['responses']['500'])
    op('action','post','/api/actions','Run a retained compatibility workflow','RunStarted',body='ActionRequest',status=201)
    result['paths']['/api/actions']['post']['responses']['200'] = {'description':'Synchronous inspection result','content':{'application/json':{'schema':ref('Object')}}}
    op('start_claim_recheck','post','/api/rechecks','Recheck selected withheld claims from an uploaded Canary archive or verification export',
       'RecheckStarted',body='RecheckRequest',status=202,mcp=True)
    op('claim_recheck','get','/api/rechecks/{id}','Read a source-bound withheld claim recheck receipt and its current status',
       'RecheckReceipt',params=[('id','path',S,True)],mcp=True)
    op('claim_recheck_contribution','get','/api/rechecks/{id}/contribution','Export a completed claim recheck as a contribution',
       'RecheckContribution',params=[('id','path',S,True)],mcp=True)
    result['paths']['/api/rechecks/{id}/contribution']['get']['responses']['409'] = {
        'description':'The recheck has no completed contribution',
        'content':{'application/json':{'schema':ref('Error')}}}
    op('input','post','/api/inputs','Upload an input body; returned ID is used by actions','InputReceipt',status=201)
    result['paths']['/api/inputs']['post']['requestBody'] = {'required':True,'content':{'application/octet-stream':{'schema':{'type':'string','format':'binary'}}}}
    result['paths']['/api/inputs']['post']['parameters'] = [{'in':'header','name':'Content-Length','required':True,'schema':dict(I,minimum=1)}]
    source_content = result['paths']['/api/runs/{key}/sources/{source_id}/file']['get']['responses']['200']['content']
    for media in ('application/pdf','application/xml','text/html','text/plain'):
        source_content[media] = deepcopy(source_content['application/octet-stream'])
    op('finish_execution','post','/api/runs/{key}/execution/finish','Close scientific admission and stop writers before sealing','ExecutionFinished',body='ExecutionFinish',params=[key])
    op('execute_scientific','post','/api/runs/{key}/execution','Execute the active scientific role through the service-owned native runtime','ExecutionReceipt',body='ExecutionRequest',params=[key])
    for action, body, response in (('discover','DiscoverRequest','DiscoverResult'),('acquire','AcquireRequest','AcquireResult'),
                                   ('citation-leads','CitationLeadsRequest','CitationLeads'),('unscreened','UnscreenedRequest','Unscreened'),
                                   ('catalog','Object',None),('source','ReadSourceRequest',None),('finalize','FinalizeRequest','Object')):
        op('tool_'+action,'post','/api/runs/{key}/tools/'+action,'Run-scoped deterministic '+action,response or 'Object',body=body,params=[key])
        if response is None:
            result['paths']['/api/runs/{key}/tools/'+action]['post']['responses']['200']['content']['application/json']['schema'] = (
                arr(ref('AgentReference')) if action == 'catalog' else arr(O))
    for name in ('findings','experiments'):
        op(name,'get','/api/'+name,'Retained operational '+name+' view')
    return result
