"""A saved review of the six trials in the Romyasamit et al. 2026 reference set, with the review authors' decisions.

Four trials are held as their CC BY texts. Canary holds no text of Islek et al. (closed access) or Shafaghi et al.
(CC BY-NC-SA, which this repository cannot hold), so the review authors' reading of them is recorded as theirs."""
import hashlib
import json
from pathlib import Path

from canary import coverage_export, coverage_runtime, evaluation, research_bundle, research_spec, review_history
from canary.claim_freshness import unknown

HERE = Path(__file__).parent / 'fixtures' / 'romyasamit-review'
SOURCES = json.loads((HERE / 'sources.json').read_text(encoding='utf-8'))
DECLARATION = '''version: 1
question: Does adding a synbiotic to Helicobacter pylori eradication therapy raise the eradication rate?
retrieval: {target_papers: 6}
audit: {budget_seconds: null}
'''
REVIEW = 'Romyasamit et al. 2026, doi:10.3390/life16091409'
AUTHORS = {'kind': 'person', 'name': 'The authors of Romyasamit et al. 2026', 'role': 'review author',
           'identity': 'self_declared'}
OUTCOME = 'H. pylori eradication (ITT)'
RESULT_KEY = evaluation.normalised_label(OUTCOME)
LOOKED_FOR = 'Europe PMC full-text XML'


def reference_set() -> dict:
    """The shipped labels of the reference set."""
    return evaluation.shipped_labels(evaluation.references()['romyasamit-2026-assessments'])


def study_ids() -> dict[str, str]:
    """Each trial's study ID in the saved review."""
    return {trial['key']: f'S{n}' for n, trial in enumerate(SOURCES['trials'], 1)}


def _held(workspace: Path, trial: dict) -> tuple[dict, dict, str]:
    identifier = trial['openalex']
    text = (HERE / trial['text']).read_text(encoding='utf-8')
    if hashlib.sha256(text.encode()).hexdigest() != trial['text_sha256']:
        raise ValueError(f"The fixture text of {trial['key']} differs from its recorded hash")
    for folder, name in (('papers', identifier + '.txt'), ('texts', identifier + '.txt')):
        (workspace / folder / name).write_bytes(text.encode())
    passages = coverage_runtime.canonical_passages(text, identifier)
    (workspace / 'passages' / (identifier + '.jsonl')).write_text(
        ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in passages), encoding='utf-8')
    sha = hashlib.sha256(text.encode()).hexdigest()
    reference = {'id': identifier, 'title': text.split('\n', 1)[0], 'year': None, 'authors': [], 'doi': trial['doi'],
                 'url': trial['source_url'], 'file': f'papers/{identifier}.txt', 'text_file': f'texts/{identifier}.txt',
                 'body_sha256': sha, 'text_sha256': sha}
    receipt = {'work_id': identifier, 'title': reference['title'], 'started_at': '2026-12-05T12:00:00+00:00',
               'status': 'source_retrieved', 'reference': reference, 'url': trial['source_url'],
               'looked': [{'where': LOOKED_FOR, 'url': trial['source_url'], 'when': '2026-12-05T12:00:00Z',
                           'found': f"Open access full text under {trial['licence']}"}]}
    return reference, receipt, passages[0]['id']


def _unheld(trial: dict) -> dict:
    return {'work_id': trial['openalex'], 'title': trial['citation'], 'started_at': trial['looked'][0]['when'],
            'status': 'unavailable' if trial['reason'] == 'closed access' else 'not_held', 'reason': trial['reason'],
            'looked': trial['looked']}


def _study(trial: dict, number: int, passage: str | None) -> dict:
    return {'id': f'S{number}', 'citation': trial['citation'], 'subject': 'participants', 'subject_count': None,
            'reports': [{'reference_id': trial['openalex'], 'kind': 'primary', 'status': 'confirmed',
                         'basis': f"Included by the review authors; {trial['citation_location']}.",
                         'passage_ids': [passage] if passage else []}],
            'characteristics': {name: None for name in ('design', 'setting', 'population', 'sample_size', 'follow_up',
                                                       'funding')},
            'groups': [], 'planned_variables': [], 'shared_with': []}


def build(workspace: Path) -> dict:
    """Write and seal the saved review, and return the payload."""
    workspace = Path(workspace)
    research_bundle.initialize(workspace, research_spec.compile_research(DECLARATION))
    for folder in ('papers', 'texts', 'passages', 'download-receipts'):
        (workspace / folder).mkdir(exist_ok=True)
    references, studies, first = [], [], None
    for number, trial in enumerate(SOURCES['trials'], 1):
        passage = None
        if trial['held']:
            reference, receipt, passage = _held(workspace, trial)
            references.append(reference)
            first = first or (reference, passage)
        else:
            receipt = _unheld(trial)
        research_bundle.write_json(workspace / 'download-receipts' / (trial['openalex'] + '.json'), receipt)
        studies.append(_study(trial, number, passage))
    reference, passage = first
    text = (workspace / reference['text_file']).read_text(encoding='utf-8')
    rows = coverage_runtime.canonical_passages(text, reference['id'])
    evidence = {'id': 'E1', 'passage_ids': [passage], 'interpretation': 'The title of a trial the review authors included.',
                'relation': 'qualifies'}
    cited = next(s for s in studies if s['reports'][0]['reference_id'] == reference['id'])
    claim = {'id': 'C1', 'text': f"The review authors included {cited['citation']}",
             'kind': 'source_record', 'uncertainty': {'class': 'moderate', 'score': 2, 'rationale': 'Fixture scope.'},
             'freshness': unknown(), 'evidence_ids': ['E1'], 'study_result_ids': []}
    raw = {'executive_summary': [{'text': 'Six trials included by the review authors.', 'claim_ids': ['C1']}],
           'claims': [claim], 'evidence': [evidence], 'studies': studies, 'study_results': [], 'claim_links': [],
           'clarification': None, 'contradictions': [], 'gaps': [], 'residue': [], 'next_questions': [],
           'caveats': ['A fixture built from a published review; it is not a Canary research run.'],
           'scope_note': 'The six randomized trials included by Romyasamit et al. 2026.'}
    payload = dict(raw, references=references,
                   evidence=[dict(evidence, verbatims=[next(r for r in rows if r['id'] == passage)],
                                  reference_ids=[reference['id']])],
                   question_plan={'question': DECLARATION.split('question: ')[1].split('\n')[0]},
                   independent_audit={'audit_complete': False})
    for name, value in [('investigation.json', raw), ('payload.json', payload),
                        ('question-plan.json', payload['question_plan']), ('reviewed-papers.json', []),
                        ('run.json', {'kind': 'question', 'question': payload['question_plan']['question'],
                                      'execution_mode': 'coverage-guided full-paper research', 'status': 'complete',
                                      'answered': True, 'study_table_version': 1})]:
        research_bundle.write_json(workspace / name, value)
    research_bundle.seal(workspace)
    (workspace / '.run-reservation').touch()
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    return payload


def _evidence(location: str) -> dict:
    return {'source': 'review', 'document': f'{REVIEW}, Supplementary Table S2', 'location': location, 'text': None}


def assessment(study: dict, number: str, edition: str | None) -> dict:
    """The review authors' RoB 2 assessment of one trial, from the reference set."""
    def where(evidence: dict) -> str:
        return f"page {evidence['page']}, row {evidence['row']}, column {evidence['column']}"
    domains = [{'id': d['domain'], 'name': d['name'],
                'questions': [{'id': q['question'], 'text': q['text'], 'answer': q['answer']['text'],
                               'evidence': [_evidence(where(q['evidence']))]} for q in d['signalling']],
                'judgement': d['judgement']['text'],
                'reasons': [{'source': 'review', 'text': r['text'], 'location': f"{REVIEW}, {r['location'].removeprefix('Article, ')}"}
                            for r in d['reasons']],
                'evidence': [_evidence(where(d['evidence']))]} for d in study['domains']]
    overall = study['overall']
    return {'method': {'name': 'RoB 2', 'version': '2019',
                       'reference': 'Sterne JAC et al. RoB 2: a revised tool for assessing risk of bias in randomised '
                                    'trials. BMJ 2019;366:l4898.'},
            'level': 'result', 'study_id': number,
            'result': {'study_result_id': None, 'outcome': OUTCOME,
                       'description': 'The intention-to-treat eradication result, as the review authors assessed it.'},
            'outcomes': [OUTCOME], 'effect': study['effect'], 'domains': domains,
            'overall': {'judgement': overall['judgement']['text'],
                        'rule': {'name': 'RoB 2 overall judgement as applied by the review authors', 'version': '2019'},
                        'reasons': [{'source': 'review', 'text': r['text'],
                                     'location': f"{REVIEW}, {r['location'].removeprefix('Article, ')}"}
                                    for r in overall['reasons']]},
            'method_changes': [],
            'evidence': [_evidence(where(overall['evidence'])), dict(_evidence('Figure 2'), document=REVIEW)],
            'resolution': None, 'basis': {'study_table_edition': edition}}


def decisions(workspace: Path) -> list[tuple[str, dict]]:
    """The review authors' screening and full-report inclusion of each trial and their assessment of it, with request IDs."""
    graph = json.loads((Path(workspace) / 'answer.json').read_text(encoding='utf-8'))
    edition = (graph.get('study_table_edition') or {}).get('sha256')
    labels, ids = reference_set(), study_ids()
    process = labels['bias']['process']['text']
    found = []
    for trial in SOURCES['trials']:
        for step, judgement in (('screening', 'include'), ('full-report', 'core')):
            found.append((f"{step}-{trial['key']}", {
                'subject': f"{trial['label']} · {step.replace('-', ' ')}", 'subject_id': f"{step}:{trial['openalex']}",
                'judgement': judgement, 'status': 'accepted',
                'reason': 'Included by the review authors among the six trials of their meta-analysis.',
                'evidence': [f'{REVIEW}, Section 3.1 and Table 1'], 'proposed_by': None, 'decided_by': AUTHORS,
                'checked_by': None}))
    for study in labels['bias']['assessments']:
        trial = next(t for t in SOURCES['trials'] if t['key'] == study['study'])
        number = ids[study['study']]
        judged = assessment(study, number, edition)
        found.append(('bias-' + study['study'], {
            'subject': f"{trial['label']} · {OUTCOME}", 'subject_id': f'bias:{number}/result:{RESULT_KEY}',
            'judgement': judged['overall']['judgement'], 'status': 'accepted',
            'reason': ("The review authors' RoB 2 assessment, recorded as published in Supplementary Table S2. "
                       f'Two reviewers assessed each trial independently. {process}'),
            'evidence': [f'{REVIEW}, Supplementary Table S2', f'{REVIEW}, Section 2.5'],
            'proposed_by': None, 'decided_by': AUTHORS, 'checked_by': None, 'assessment': judged}))
    return found


def record(workspace: Path, store: Path | None = None) -> list[str]:
    """Record the review authors' decisions in the saved review and return the entry IDs."""
    last, recorded = 'initial', []
    for request_id, decision in decisions(workspace):
        last = review_history.append(workspace, decision, request_id=request_id, expected_last_entry=last, store=store)
        recorded.append(last)
    return recorded
