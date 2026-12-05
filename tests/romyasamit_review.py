"""A saved review of the six trials in the Romyasamit et al. 2026 reference set, with the review authors' decisions.

Four trials are held as their CC BY texts. Canary holds no text of Islek et al. (closed access) or Shafaghi et al.
(CC BY-NC-SA, which this repository cannot hold), so the review authors' reading of them is recorded as theirs."""
import hashlib
import json
from pathlib import Path

from canary import coverage_export, coverage_runtime, evaluation, research_bundle, research_spec, review_history, review_protocol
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
SYNTHESES = ('itt_eradication', 'overall_adverse_events')
COMPARISON = 'Synbiotic added to eradication therapy, against eradication therapy alone'
GRADE_STEPS = {'serious': 1, 'very_serious': 2}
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


def _figure(location: str) -> str:
    return next(part.strip() for part in location.removeprefix('Article, ').split(';') if part.strip().startswith('Figure'))


def _value(text: str) -> dict:
    return {'text': text, 'passage_ids': []}


def _results(labels: dict, ids: dict[str, str]) -> list[dict]:
    """Each trial's result in the review authors' forest plots, as the review reports it."""
    found = []
    for synthesis in (s for s in labels['syntheses'] if s['key'] in SYNTHESES):
        figure = _figure(synthesis['location'])
        for row in synthesis['study_results']:
            given, control = row['intervention'], row['control']
            found.append({
                'id': f"{synthesis['key']}-{row['study']}", 'reference_ids': [], 'result_type': 'secondary_report',
                'fields': {'system': None, 'intervention': None, 'comparator': None, 'conditions': None, 'endpoint': None,
                           'value': _value(f"{given['events']}/{given['total']} with the synbiotic, "
                                          f"{control['events']}/{control['total']} without"),
                           'units': None, 'sample_size': _value(str(given['total'] + control['total'])),
                           'reported_uncertainty': _value(f"RR {row['estimate']} (95% CI {row['lower']}–{row['upper']})")},
                'version_or_cohort_note': f"From {REVIEW}, {figure}, as the review authors extracted it. Canary did not "
                                          'read this value in the trial report.',
                'study_id': ids[row['study']], 'outcome': synthesis['outcome'],
                'outcome_result': {
                    'availability': {'status': 'reported', 'basis': f"Reported in {REVIEW}, {figure}.", 'passage_ids': []},
                    'protocol_agreement': {'time_point': 'not_reported', 'effect_measure': 'same',
                                           'explanation': 'Taken from the review, which pooled risk ratios.'},
                    'qualitative': None, 'time_point': None, 'effect_measure': _value('Risk ratio'), 'groups': [],
                    'estimate': dict(_value(f"RR {row['estimate']} (95% CI {row['lower']}–{row['upper']})"), origin='reported'),
                    'precision': None, 'larger_value_favours': None}})
    return found


def _syntheses(labels: dict, results: list[dict], claims: dict[str, list[str]]) -> list[dict]:
    found = []
    for synthesis in (s for s in labels['syntheses'] if s['key'] in SYNTHESES):
        found.append({
            'id': synthesis['key'], 'outcome': synthesis['outcome'], 'comparison': COMPARISON,
            'study_result_ids': [r['id'] for r in results if r['id'].startswith(synthesis['key'] + '-')],
            'grouping': {'decision': 'combined', 'reason': f"Pooled by the review authors ({REVIEW}, "
                                                           f"{synthesis['model']['location'].removeprefix('Article, ')}).",
                         'kept_apart_from': []},
            'time_points': 'As each trial reported them', 'effect_measure': 'Risk ratio',
            'missing_values': 'None recorded by the review authors.',
            'method': {'kind': 'imported', 'description': f"{synthesis['model']['text']}, as run by the review authors: "
                                                         f"RR {synthesis['estimate']} ({synthesis['interval']} "
                                                         f"{synthesis['lower']}–{synthesis['upper']})."},
            'explanation': None, 'swim': None, 'statistics': None,
            'display': f"{REVIEW}, {synthesis['location'].removeprefix('Article, ')}", 'claim_ids': claims.get(synthesis['key'], [])})
    return found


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
    sirvan = next(t for t in SOURCES['trials'] if t['key'] == 'Sirvan')
    sirvan_rows = coverage_runtime.canonical_passages((HERE / sirvan['text']).read_text(encoding='utf-8'), sirvan['openalex'])
    counted = next(r for r in sirvan_rows if 'achieved in 44 of 50 patients' in r['text'])
    eradication = {'id': 'E2', 'passage_ids': [counted['id']], 'relation': 'supports',
                   'interpretation': 'Şirvan et al. report eradication in 44 of 50 children given the synbiotic and 36 of 50 '
                                     'given eradication therapy alone.'}
    labels, ids = reference_set(), study_ids()
    results = _results(labels, ids)
    finding = {'id': 'C2', 'text': 'In Şirvan et al., H. pylori was eradicated in 44 of 50 children given the synbiotic '
                                   'and 36 of 50 given eradication therapy alone.',
               'kind': 'source_record', 'uncertainty': {'class': 'low', 'score': 1, 'rationale': 'Counts stated in the trial report.'},
               'freshness': unknown(), 'evidence_ids': ['E2'], 'study_result_ids': ['itt_eradication-Sirvan']}
    raw = {'executive_summary': [{'text': 'Six trials included by the review authors.', 'claim_ids': ['C1']},
                                 {'text': 'In one held trial, eradication was higher with the synbiotic (44 of 50 against '
                                          '36 of 50).', 'claim_ids': ['C2']}],
           'claims': [claim, finding], 'evidence': [evidence, eradication], 'studies': studies, 'study_results': results,
           'syntheses': _syntheses(labels, results, {'itt_eradication': ['C2']}), 'claim_links': [],
           'clarification': None, 'contradictions': [], 'gaps': [], 'residue': [], 'next_questions': [],
           'caveats': ['A fixture built from a published review; it is not a Canary research run.'],
           'scope_note': 'The six randomized trials included by Romyasamit et al. 2026.'}
    payload = dict(raw, references=references,
                   evidence=[dict(evidence, verbatims=[next(r for r in rows if r['id'] == passage)],
                                  reference_ids=[reference['id']]),
                             dict(eradication, verbatims=[counted], reference_ids=[sirvan['openalex']])],
                   question_plan={'question': DECLARATION.split('question: ')[1].split('\n')[0],
                                  'outcomes': [{'name': s['outcome']} for s in labels['syntheses'] if s['key'] in SYNTHESES]},
                   independent_audit={'audit_complete': False})
    review_protocol.save_plan(workspace, payload['question_plan'])
    for name, value in [('investigation.json', raw), ('payload.json', payload), ('reviewed-papers.json', []),
                        ('run.json', {'kind': 'question', 'question': payload['question_plan']['question'],
                                      'execution_mode': 'coverage-guided full-paper research', 'status': 'complete',
                                      'answered': True, 'study_table_version': 1, 'synthesis_version': 1})]:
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
    for synthesis in SYNTHESES:
        rated = certainty_assessment(labels, synthesis, edition)
        found.append(('certainty-' + synthesis, {
            'subject': f"Certainty · {rated['outcome']}", 'subject_id': f'certainty:{synthesis}',
            'judgement': rated['rating']['level'], 'status': 'accepted',
            'reason': ("The review authors' GRADE rating, recorded as published in Table 4. The direction and number of "
                       "levels for each domain follow GRADE's definitions of serious (one level) and very serious "
                       '(two levels); the review states no starting level.'),
            'evidence': [f'{REVIEW}, Table 4', f'{REVIEW}, Section 3.7'], 'proposed_by': None, 'decided_by': AUTHORS,
            'checked_by': None, 'certainty': rated}))
    for synthesis in SYNTHESES:
        gap = missing_assessment(labels, synthesis, edition)
        found.append(('missing-' + synthesis, {
            'subject': f"Missing results · {gap['outcome']}", 'subject_id': f'missing:{synthesis}',
            'judgement': gap['judgement']['text'], 'status': 'accepted',
            'reason': ("The review authors' judgement of publication bias in the GRADE assessment, recorded as published "
                       'in Table 4. They made no formal assessment of missing results.'),
            'evidence': [f'{REVIEW}, Table 4', f'{REVIEW}, Section 2.7'], 'proposed_by': None, 'decided_by': AUTHORS,
            'checked_by': None, 'missing_results': gap}))
    return found


def missing_assessment(labels: dict, synthesis: str, edition: str | None) -> dict:
    """The review authors' judgement of bias from missing results in one synthesis, from the reference set."""
    row = next(m for m in labels['missing_results'] if m['synthesis'] == synthesis)
    outcome = next(s['outcome'] for s in labels['syntheses'] if s['key'] == synthesis)
    return {'method': {'name': row['approach'], 'version': 'as applied by the review authors', 'reference': None},
            'synthesis_id': synthesis, 'outcome': outcome, 'formal_assessment': row['formal_assessment'],
            'judgement': {'text': row['judgement']['text'],
                          'reasons': [{'source': 'review', 'text': r['text'],
                                       'location': f"{REVIEW}, {r['location'].removeprefix('Article, ')}"}
                                      for r in row['reasons']]},
            'answers': [], 'studies': [], 'search': None, 'access_limits': [], 'alternatives': [], 'impact': None,
            'method_changes': [],
            'evidence': [{'source': 'review', 'document': REVIEW, 'location': row['location'].removeprefix('Article, '),
                          'text': None}],
            'resolution': None, 'basis': {'study_table_edition': edition}}


def certainty_assessment(labels: dict, synthesis: str, edition: str | None) -> dict:
    """The review authors' GRADE rating of one outcome, from the reference set."""
    row = next(c for c in labels['certainty'] if c['synthesis'] == synthesis)
    pooled = next(s for s in labels['syntheses'] if s['key'] == synthesis)
    ids = study_ids()
    names = {'risk_of_bias': 'Risk of bias', 'inconsistency': 'Inconsistency', 'indirectness': 'Indirectness',
             'imprecision': 'Imprecision', 'publication_bias': 'Publication bias'}
    return {'method': {'name': 'GRADE', 'version': 'as applied by the review authors',
                       'reference': 'Guyatt GH et al. GRADE: an emerging consensus on rating quality of evidence and '
                                    'strength of recommendations. BMJ 2008;336:924–926.'},
            'synthesis_id': synthesis, 'outcome': row['outcome'], 'study_ids': [ids[name] for name in pooled['studies']],
            'starting_level': None,
            'domains': [{'id': key, 'name': names[key], 'judgement': judged['text'],
                         'direction': 'down' if judged['value'] in GRADE_STEPS else 'none',
                         'steps': GRADE_STEPS.get(judged['value'], 0), 'reasons': [],
                         'evidence': [{'source': 'review', 'document': REVIEW, 'location': row['location'].removeprefix('Article, '),
                                       'text': None}]}
                        for key, judged in row['domains'].items()],
            'rating': {'level': row['certainty']['text'],
                       'rule': {'name': 'GRADE overall rating as applied by the review authors', 'version': 'not stated'},
                       'reasons': [{'source': 'review', 'text': r['text'],
                                    'location': f"{REVIEW}, {r['location'].removeprefix('Article, ')}"} for r in row['reasons']]},
            'levels': [], 'phrases': [],
            'summary': {'studies': row['studies'], 'participants': row['participants'],
                        'relative_effect': row['relative_effect'], 'absolute_effect': row['absolute_effect']},
            'method_changes': [],
            'evidence': [{'source': 'review', 'document': REVIEW, 'location': row['location'].removeprefix('Article, '),
                          'text': None}],
            'resolution': None, 'basis': {'study_table_edition': edition}}


def record(workspace: Path, store: Path | None = None) -> list[str]:
    """Record the review authors' decisions in the saved review and return the entry IDs."""
    last, recorded = 'initial', []
    for request_id, decision in decisions(workspace):
        last = review_history.append(workspace, decision, request_id=request_id, expected_last_entry=last, store=store)
        recorded.append(last)
    return recorded
