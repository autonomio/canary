"""Verified producer graph and v4 adapter behavior, with synthetic source bytes."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from subprocess import Popen

import jsonschema
import pytest

from canary import (audit_validation, bundle_connectors, compact_bundle, correction_runtime, corrections, coverage_export,
    coverage_runtime as engine, dashboard, research_bundle, research_spec, revision_artifacts, mcp_server)
from test_corrections import audit_for, prepared, response, two_claims
from test_research_bundle import api, wait_bundle
from test_coverage_evidence_ui import run_dashboard


def finish(workspace: Path, *, independent: bool = True, low: bool = True, uncertainty_review: dict | None = None,
           evidence_check: dict | None = None, text: str | None = None) -> tuple[dict, str]:
    """Seal a synthetic review and return its final payload and original investigation text."""
    payload,_ = prepared(workspace, text=text)
    raw=engine.read(workspace/'investigation.json')
    raw['claims'][0].update(kind='reported_finding',study_result_ids=['S1'])
    if low: raw['claims'][0]['uncertainty']={'class':'low','score':1,'rationale':'Synthetic scoped judgment.'}
    raw['evidence'][0]['relation']='supports'
    raw['study_results']=[{'id':'S1','reference_ids':['W1'],'result_type':'measured',
        'fields':{name:({'text':'Synthetic value','passage_ids':['W1-p0001']} if name=='value' else None)
            for name in ('system','intervention','comparator','conditions','endpoint','value','units','sample_size','reported_uncertainty')},
        'version_or_cohort_note':'Synthetic cohort only.'}]
    engine.write(workspace/'investigation.json',raw)
    original=(workspace/'investigation.json').read_text()
    payload=engine.bind_payload(workspace)
    review=audit_for(payload)
    review['evidence_checks'][0]['assessment']='independent' if independent else 'same_study_family'
    if evidence_check is not None:
        review['evidence_checks'][0].update(evidence_check)
    if uncertainty_review is not None:
        review['claim_checks'][0]['uncertainty_review'] = uncertainty_review
    bound=audit_validation.bind(payload,review)
    history=[{'round':0,'kind':'research','source_json':original,'investigation':raw,'payload':payload},
        {'round':0,'kind':'audit','raw_audit':review,'audit':bound}]
    final=corrections.finalize(payload,bound,history)
    engine.write(workspace/'payload.json',final);engine.write(workspace/'audit.json',bound)
    run=engine.read(workspace/'run.json');run.update(status='complete',answered=True)
    engine.write(workspace/'run.json',run)
    coverage_export.export_bundle(workspace);research_bundle.seal(workspace)
    return final,original


@pytest.mark.parametrize('manifest_present, summary_present', [(True, True), (False, True), (True, False)])
def test_cancelled_verified_payload_finishes_packaging_without_a_checkpoint(
        api, tmp_path, monkeypatch, manifest_present, summary_present):
    server, client, _ = api
    key = 'stopped-verified'
    workspace = tmp_path / 'container-out' / key
    workspace.mkdir(parents=True)
    (workspace/'.run-reservation').touch()
    payload, run, audit = two_claims(workspace, rounds=0)
    if not manifest_present:
        (workspace/'bundle.json').unlink()
    audit = audit_validation.bind(payload, audit)
    final = corrections.finalize(payload, audit, [])
    assert [claim['id'] for claim in final['claims']] == ['C2']
    assert [row['claim']['id'] for row in final['withheld_claims']] == ['C1']
    engine.record_verified_result(workspace, final, run)
    if not summary_present:
        run.pop('verification')
        run.update(audit_round=3, audit_status='complete')
        engine.write(workspace/'rounds/003/audit-bound.json', audit)
    ended = engine.now()
    engine.write(workspace/'run.json', dict(run, status='cancelled', ended_at=ended))
    engine.write(workspace/'audit.json', audit)
    coverage_export.export_bundle(workspace)
    staged = tmp_path / 'staged.json'
    engine.write(staged, research_spec.compile_mapping({'question': run['question'],
        'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': 0}}))
    supervisor = server.RequestHandlerClass.supervisor
    row = dashboard.runs.register_start(key, run['question'], '', 'question', str(workspace),
        path=supervisor.registry, run_spec_path=str(staged), worker={'pid': -1})
    dashboard.runs.upsert(dict(row, status='cancelled', answered=True, ended_at=ended,
        cancel_requested_at=ended, execution_closed=True), supervisor.registry)
    path = '/api/runs/' + key
    assert client.get(path + '/exports/resolvent').status_code == 400
    engine.write(workspace/'audit.json', dict(audit, scope_note='Changed audit'))
    with pytest.raises(ValueError, match='does not match the completed audit'):
        research_bundle.finish_saved_packaging(staged, workspace)
    assert research_bundle.read(workspace)['state'] == ('running' if manifest_present else 'legacy_unversioned')
    engine.write(workspace/'audit.json', audit)
    if not summary_present:
        bound = workspace/'rounds/003/audit-bound.json'
        engine.write(bound, dict(audit, scope_note='Changed bound audit'))
        with pytest.raises(ValueError, match='does not match the completed audit'):
            research_bundle.finish_saved_packaging(staged, workspace)
        engine.write(bound, audit)
    row = client.get(path).raise_for_status().json()
    assert row['status'] == 'cancelled' and row['can_resume_finalization']
    run_dashboard(tmp_path, row, r'''
assert.match(resumeFinalizationControlHtml(graph), /Finish saving verified results/);
''')

    # Use the actual packaging worker in place of the API fixture's scientific worker.
    monkeypatch.setattr(dashboard.subprocess, 'Popen', Popen)
    assert client.post(path + '/resume-finalization', json={}).raise_for_status().json() == {
        'key': key, 'status': 'finalizing',
    }
    wait_bundle(client, key)
    assert compact_bundle.exists(workspace)
    row = client.get(path).raise_for_status().json()
    assert row['status'] == 'cancelled' and not row.get('can_resume_finalization')
    assert row['ended_at'] == ended
    exported = client.get(path + '/exports/resolvent').raise_for_status().json()
    metadata = exported['method_metadata']
    assert metadata['verification']['version'] == 1
    assert list(metadata['id_map']['claims']) == ['C2']
    assert [row['claim']['id'] for row in metadata['withheld_claims']] == ['C1']

def test_large_verified_research_artifact_keeps_unicode_without_widening(tmp_path, monkeypatch):
    payload, _ = finish(tmp_path)
    payload['fixture_context'] = ['Context with a supplementary character: \U0001f4d6']
    engine.write(tmp_path/'payload.json', payload)
    research_bundle.seal(tmp_path)
    monkeypatch.setattr(bundle_connectors.bundle_encoding, 'REFERENCE_PACKING_LIMIT', 0)

    report = bundle_connectors.resolvent(tmp_path)
    artifact = next(item['content'] for item in report['result']['artifacts']
                    if item['name'] == 'canary-research.json')
    assert artifact.isascii()
    assert json.loads(artifact) == payload
    assert report['method_metadata']['verification']['version'] == 1


def test_verified_projection_does_not_decode_an_unused_investigation(tmp_path, monkeypatch):
    final, _ = finish(tmp_path)
    load = coverage_export._load

    def only_needed_inputs(path, default):
        assert path.name != 'investigation.json'
        return load(path, default)

    monkeypatch.setattr(coverage_export, '_load', only_needed_inputs)
    answer = coverage_export.export_bundle(tmp_path)['answer']
    assert [claim['text'] for claim in answer['claims']] == [claim['text'] for claim in final['claims']]


@pytest.mark.parametrize('defect', [
    'dangling-family', 'duplicate-study', 'malformed-duplicate-study', 'missing-ancestry', 'run-level-count',
    'legacy-accounting', 'legacy-audit', 'unrelated-finding', 'secondary-review-report', 'clean',
])
def test_resolvent_receipt_includes_only_claims_clear_of_study_accounting_findings(tmp_path, defect):
    from canary.study_table import message
    from test_study_table import study

    initial, manifest = prepared(tmp_path)
    manifest['study_table_version'] = 1
    engine.write(tmp_path/'run.json', manifest)
    text = 'A separate synthetic record.'
    passages = engine.canonical_passages(text, 'W2')
    for path in ('papers/W2.txt', 'texts/W2.txt'):
        (tmp_path/path).write_bytes(text.encode())
    (tmp_path/'passages/W2.jsonl').write_text(json.dumps(passages[0]) + '\n', encoding='utf-8')
    digest = hashlib.sha256(text.encode()).hexdigest()
    engine.write(tmp_path/'download-receipts/W2.json', {'reference': dict(initial['references'][0],
        id='W2', url='https://example.org/separate', file='papers/W2.txt', text_file='texts/W2.txt',
        body_sha256=digest, text_sha256=digest)})
    raw = engine.read(tmp_path/'investigation.json')
    raw['claims'].extend([
        dict(raw['claims'][0], id='C2', text='A separately supported claim.', evidence_ids=['E2']),
        dict(raw['claims'][0], id='C3', text='A claim that requires C1.', evidence_ids=['E3']),
    ])
    raw['evidence'].extend([
        dict(raw['evidence'][0], id='E2', passage_ids=['W2-p0001']),
        dict(raw['evidence'][0], id='E3', passage_ids=['W2-p0001'], premise_claim_ids=['C1']),
    ])
    raw['studies'] = [
        study(id=identifier, characteristics={name: None for name in study()['characteristics']},
              reports=[{'reference_id': work, 'status': 'confirmed', 'kind': 'primary',
                        'basis': 'Synthetic report.', 'passage_ids': [work + '-p0001']}],
              groups=[], planned_variables=[])
        for identifier, work in [('S1', 'W1'), ('S3', 'W2')]
    ]
    if defect in ('duplicate-study', 'malformed-duplicate-study'):
        duplicate = deepcopy(raw['studies'][0])
        if defect == 'malformed-duplicate-study':
            duplicate['reports'].extend([None, {}])
            raw['studies'].extend([None, {}])
        raw['studies'].append(duplicate)
    if defect == 'secondary-review-report':
        raw['studies'][1]['reports'].append({'reference_id': 'W1', 'status': 'confirmed', 'kind': 'other',
                                             'basis': 'The review describes this trial.', 'passage_ids': ['W1-p0001']})
    engine.write(tmp_path/'investigation.json', raw)
    engine.write(tmp_path/'selection.json', {'selected_for_review_ids': ['W1', 'W2']})
    reviews = engine.read(tmp_path/'reviewed-papers.json')
    reviews[0]['related_study_ids'] = ['S1', 'S2'] if defect in ('dangling-family', 'legacy-accounting') else ['S1']
    reviews.append(dict(reviews[0], work_id='W2', related_study_ids=['S3'], passage_ids_read=['W2-p0001']))
    engine.write(tmp_path/'reviewed-papers.json', reviews)

    payload = engine.bind_payload(tmp_path)
    if defect == 'legacy-accounting':
        mechanical = payload['mechanical_audit']
        mechanical['study_accounting_issues'] = [message(row) for row in mechanical['study_accounting_issues']]
    audit = audit_for(payload)
    audit['source_reviewed_ids'].append('W2')
    for check in audit['claim_checks'][1:]:
        check.update(reference_ids=['W2'], passage_ids=['W2-p0001'])
    audit['evidence_checks'].extend(
        dict(audit['evidence_checks'][0], evidence_id=identifier, reference_ids=['W2'],
             passage_ids=['W2-p0001'], study_family_ids=['S3'])
        for identifier in ('E2', 'E3'))
    if defect in ('missing-ancestry', 'legacy-audit', 'unrelated-finding', 'run-level-count'):
        audit['findings'] = [{
            'id': 'F1', 'severity': 'material',
            'scope': 'other' if defect == 'unrelated-finding' else 'study_accounting',
            'description': 'The study records omit the report\'s documented editorial ancestry.',
            'claim_ids': ['C1'] if defect == 'missing-ancestry' else [],
            'reference_ids': ['W1'], 'passage_ids': ['W1-p0001'],
        }]
    bound = audit_validation.bind(payload, audit)
    if defect == 'legacy-audit':
        bound['study_accounting_findings'] = ['F1']
    assert all(check['assessment'] == 'supported' for check in bound['claim_checks'])
    final = corrections.finalize(payload, bound, [])
    engine.record_verified_result(tmp_path, final, manifest)
    engine.write(tmp_path/'run.json', manifest)
    coverage_export.export_bundle(tmp_path)
    research_bundle.seal(tmp_path)

    affected = defect in ('dangling-family', 'duplicate-study', 'malformed-duplicate-study', 'missing-ancestry')
    legacy = defect in ('legacy-accounting', 'legacy-audit')
    assert corrections.targets(payload, bound) == (['C1'] if affected else [])
    assert [claim['id'] for claim in final['claims']] == (['C2'] if affected else ['C1', 'C2', 'C3'])
    assert bool(final['verification'].get('study_accounting_issues')) == (affected or legacy)
    if defect == 'run-level-count':
        assert bound['study_accounting_findings'] == []
        assert [row['id'] for row in final['verification']['run_findings']] == ['F1']
    assert manifest['status'] == ('complete' if defect in ('clean', 'secondary-review-report') else 'partial')

    exported = bundle_connectors.export(tmp_path, 'resolvent')
    assert [claim['statement'] for claim in exported['claims']] == [claim['text'] for claim in final['claims']]
    meta = exported['method_metadata']
    assert meta['verification'].get('version') == (None if legacy else 1)
    assert meta['verification']['supported_claims'] == len(exported['claims'])
    assert meta['verification']['withheld_claims'] == (2 if affected else 0)
    if affected:
        assert [row['claim']['id'] for row in meta['withheld_claims']] == ['C1', 'C3']
        assert 'Study table:' in meta['withheld_claims'][0]['reason']
        assert list(meta['id_map']['claims']) == ['C2']
        assert list(meta['id_map']['evidence']) == ['E2']
        receipt = meta['claim_metadata'][exported['claims'][0]['id']]
        assert receipt['final_check'] == bound['claim_checks'][1]
        assert receipt['statement_sha256'] == hashlib.sha256(exported['claims'][0]['statement'].encode()).hexdigest()
    retained = compact_bundle.payload(exported)
    assert retained['studies'] == raw['studies']
    assert retained['accounting'] == payload['accounting']
    assert retained['independent_audit']['findings'] == bound['findings']
    if legacy:
        from canary import bundle_encoding, retained_verification
        original = bundle_encoding.dumps(exported).encode('utf-8')
        recovered = retained_verification.replay_study_accounting(original)
        assert [row['statement'] for row in recovered['claims']] == ['A separately supported claim.']
        assert recovered['method_metadata']['verification']['version'] == 1
        assert recovered['method_metadata']['verification']['study_accounting_scoped'] is True
        assert recovered['method_metadata']['retained_verification']['original_export_sha256'] == hashlib.sha256(original).hexdigest()
        assert [row['claim']['id'] for row in recovered['method_metadata']['withheld_claims']] == ['C1', 'C3']
        new_payload = compact_bundle.payload(recovered)
        assert new_payload['independent_audit'] == retained['independent_audit']
        assert new_payload['verification']['audit_basis']['mechanical_audit'] == retained['verification']['audit_basis']['mechanical_audit']
        corrections.verify_final(new_payload)
        assert retained_verification.replay_study_accounting(original) == recovered
        with pytest.raises(ValueError, match='legacy study accounting'):
            retained_verification.replay_study_accounting(bundle_encoding.dumps(recovered).encode('utf-8'))
    if defect == 'missing-ancestry':
        run_dashboard(tmp_path, {'verification': final['verification']}, """
const html = contributionHtml({contribution: {bytes: 10, limit_bytes: 10485760, within_limit: true}}, graph.verification);
assert.match(html, /Study accounting findings/);
assert.match(html, /Study table: material audit finding F1/);
assert.doesNotMatch(html, /Admission held/);
""")


def test_a_study_table_finding_that_names_claims_withholds_only_those_claims(tmp_path, monkeypatch):
    from test_study_table import study

    initial, manifest = prepared(tmp_path)
    manifest['study_table_version'] = 1
    engine.write(tmp_path/'run.json', manifest)
    text = 'A separate synthetic trial.'
    passages = engine.canonical_passages(text, 'W2')
    for path in ('papers/W2.txt', 'texts/W2.txt'):
        (tmp_path/path).write_bytes(text.encode())
    (tmp_path/'passages/W2.jsonl').write_text(json.dumps(passages[0]) + '\n', encoding='utf-8')
    digest = hashlib.sha256(text.encode()).hexdigest()
    engine.write(tmp_path/'download-receipts/W2.json', {'reference': dict(initial['references'][0],
        id='W2', url='https://example.org/separate', file='papers/W2.txt', text_file='texts/W2.txt',
        body_sha256=digest, text_sha256=digest)})
    engine.write(tmp_path/'selection.json', {'selected_for_review_ids': ['W1', 'W2']})
    raw = engine.read(tmp_path/'investigation.json')
    first = raw['claims'][0]
    first.update(kind='reported_finding', study_result_ids=['R1'])
    raw['claims'].extend([
        dict(first, id='C2', text='The other trial reports its own result beside the first.', evidence_ids=['E2'],
             study_result_ids=['R2', 'R1']),
        dict(first, id='C3', text='Compares results kept separate.', kind='derived_comparison',
             evidence_ids=['E3'], study_result_ids=['R2']),
        dict(first, id='C4', text='States the pooled result.', kind='derived_comparison',
             evidence_ids=['E4'], study_result_ids=['R2']),
        dict(first, id='C5', text='The other trial again, inside the pooled synthesis.', evidence_ids=['E5'],
             study_result_ids=['R2']),
        dict(first, id='C6', text='The authors read the pooled trials favourably.', kind='author_interpretation',
             evidence_ids=['E6'], study_result_ids=['R2']),
    ])
    raw['evidence'].extend(dict(raw['evidence'][0], id=identifier, passage_ids=['W2-p0001'])
                           for identifier in ('E2', 'E3', 'E4', 'E5', 'E6'))
    raw['study_results'] = [{'id': identifier, 'reference_ids': [work], 'result_type': 'measured',
        'fields': {name: ({'text': 'Synthetic value', 'passage_ids': [work + '-p0001']} if name == 'value' else None)
                   for name in ('system', 'intervention', 'comparator', 'conditions', 'endpoint', 'value', 'units',
                                'sample_size', 'reported_uncertainty')},
        'version_or_cohort_note': 'Synthetic cohort only.'} for identifier, work in (('R1', 'W1'), ('R2', 'W2'))]
    raw['syntheses'] = [
        {'id': 'Y0', 'outcome': 'Transfusion', 'study_result_ids': ['R1', 'R2'], 'claim_ids': ['C3'],
         'grouping': 'combined'},
        {'id': 'Y1', 'outcome': 'Transfusion', 'study_result_ids': ['R1', 'R2'], 'claim_ids': ['C1', 'C2', 'C3'],
         'grouping': {'decision': 'kept_separate', 'reason': 'Different regimens.'}},
        {'id': 'Y2', 'outcome': 'Transfusion', 'study_result_ids': ['R1', 'R2'], 'claim_ids': ['C4', 'C5', 'C6'],
         'grouping': {'decision': 'combined', 'reason': 'Same regimen.'}},
    ]
    raw['studies'] = [
        study(id=identifier, characteristics={name: None for name in study()['characteristics']},
              reports=[{'reference_id': work, 'status': 'confirmed', 'kind': 'primary',
                        'basis': 'Synthetic report.', 'passage_ids': [work + '-p0001']}],
              groups=[], planned_variables=[])
        for identifier, work in (('S1', 'W1'), ('S2', 'W2'))]
    engine.write(tmp_path/'investigation.json', raw)
    reviews = engine.read(tmp_path/'reviewed-papers.json')
    reviews[0]['related_study_ids'] = ['S1']
    reviews.append(dict(reviews[0], work_id='W2', related_study_ids=['S2'], passage_ids_read=['W2-p0001']))
    engine.write(tmp_path/'reviewed-papers.json', reviews)
    payload = engine.bind_payload(tmp_path)

    audit = audit_for(payload)
    audit['source_reviewed_ids'].append('W2')
    for check in audit['claim_checks'][1:]:
        check.update(reference_ids=['W2'], passage_ids=['W2-p0001'])
    audit['evidence_checks'][0]['study_family_ids'] = ['S1']
    audit['evidence_checks'].extend(dict(audit['evidence_checks'][0], evidence_id=identifier, reference_ids=['W2'],
                                         passage_ids=['W2-p0001'], study_family_ids=['S2'])
                                    for identifier in ('E2', 'E3', 'E4', 'E5', 'E6'))
    audit['findings'] = [{'id': 'F1', 'severity': 'material', 'scope': 'study_accounting',
        'description': 'The first trial records an untreated control where its methods give saline.',
        'claim_ids': ['C1'], 'reference_ids': ['W1'], 'passage_ids': ['W1-p0001']}]
    bound = audit_validation.bind(payload, audit)
    assert all(check['assessment'] == 'supported' for check in bound['claim_checks'])

    affected, _, results = corrections.study_accounting_effects(payload, bound)
    assert sorted(affected) == ['C1'] and results == set()
    assert corrections.targets(payload, bound) == ['C1']
    assert corrections.targets(payload, bound, every_synthesis=True) == ['C1']
    traced, _, traced_results = corrections.study_accounting_effects(payload, bound, named=False)
    assert sorted(traced) == ['C1', 'C2', 'C4'] and traced_results == {'R1'}
    assert corrections.targets(payload, bound, every_synthesis=True, named=False) == ['C1', 'C2', 'C3', 'C4', 'C5', 'C6']
    final = corrections.finalize(payload, bound, [])
    assert final['verification']['study_accounting_rule'] == 'named_claims'
    assert [claim['id'] for claim in final['claims']] == ['C2', 'C3', 'C4', 'C5', 'C6']
    withheld = {row['claim']['id']: row['reason'] for row in final['withheld_claims']}
    assert set(withheld) == {'C1'}
    assert 'Study table: material audit finding F1' in withheld['C1']
    assert [row['id'] for row in final['study_results']] == ['R1', 'R2']
    assert final['verification']['study_accounting_issues'] == ['Study table: material audit finding F1']

    pooled_only = deepcopy(payload)
    pooled_only['claims'][1]['study_result_ids'] = ['R2']
    pooled_audit = audit_validation.bind(pooled_only, audit)
    pooled_final = corrections.finalize(pooled_only, pooled_audit, [])
    assert [claim['id'] for claim in pooled_final['claims']] == ['C2', 'C3', 'C4', 'C5', 'C6']
    assert [row['id'] for row in pooled_final['study_results']] == ['R1', 'R2']
    assert pooled_final['withheld_study_results'] == []
    corrections.verify_final(pooled_final)
    assert corrections.withheld_only(pooled_only, {'C2', 'C3', 'C4', 'C5', 'C6'})[1] == {'R1'}
    dropped = deepcopy(pooled_final)
    dropped['withheld_study_results'] = [row for row in dropped['study_results'] if row['id'] == 'R1']
    dropped['study_results'] = [row for row in dropped['study_results'] if row['id'] != 'R1']
    with pytest.raises(ValueError, match='Active claim lacks a current supported audit: C2'):
        corrections.verify_final(dropped)
    for owner, refusal in (('verification', 'recorded study accounting rule differs'),
                           ('independent_audit', 'retains evidence or study results with unresolved study accounting')):
        unruled = deepcopy(pooled_final)
        del unruled[owner]['study_accounting_rule']
        with pytest.raises(ValueError, match=refusal):
            corrections.verify_final(unruled)
    unpooled = deepcopy(pooled_only)
    unpooled['syntheses'][2]['grouping'] = {'decision': 'kept_separate', 'reason': 'Different regimens.'}
    unpooled_final = corrections.finalize(unpooled, audit_validation.bind(unpooled, audit), [])
    assert [row['id'] for row in unpooled_final['study_results']] == ['R2']
    corrections.verify_final(unpooled_final)

    assert bound['study_accounting_rule'] == 'named_claims'
    legacy = {key: value for key, value in bound.items() if key != 'study_accounting_rule'}
    assert corrections.targets(payload, legacy) == ['C1', 'C2', 'C4']
    effects = corrections.study_accounting_effects

    def finalized_under(rule, projection, premise_audits):
        with monkeypatch.context() as earlier:
            earlier.setattr(corrections, 'study_accounting_effects',
                            lambda *args, **kwargs: effects(*args, **dict(kwargs, **rule)))
            earlier.setattr(corrections, 'SYNTHESIS_PROJECTION', projection)
            return corrections.finalize(payload, legacy, [], premise_audits=premise_audits)

    stopped = corrections.finalize(payload, legacy, [], failure='Correction session failed',
                                   stopped={'kind': 'correction', 'round': 4, 'status': 'failed', 'audit_round': 3,
                                            'changed_inputs': []})
    assert {row['claim']['id'] for row in stopped['withheld_claims']} == {'C1', 'C2', 'C4'}
    assert 'study_accounting_rule' not in stopped['verification']
    corrections.verify_final(stopped)

    summarised = dict(payload, executive_summary=[{'text': 'The other trial reports its own result.', 'claim_ids': ['C2']}])
    unsummarised = dict(payload, executive_summary=[])
    later_audit = audit_validation.bind(unsummarised, audit)
    for earlier_audit, expected in ((legacy, []), (audit_validation.bind(summarised, audit), summarised['executive_summary'])):
        if earlier_audit is legacy:
            earlier_audit = {k: v for k, v in audit_validation.bind(summarised, audit).items() if k != 'study_accounting_rule'}
        history = [{'round': 0, 'kind': 'research', 'payload': summarised}, {'round': 0, 'kind': 'audit', 'audit': earlier_audit},
                   {'round': 1, 'kind': 'correction', 'payload': unsummarised}, {'round': 1, 'kind': 'audit', 'audit': later_audit}]
        paragraphs, _ = corrections.project_summary(unsummarised, later_audit, history, {'C2', 'C3', 'C4', 'C5', 'C6'})
        assert paragraphs == expected

    recorded = finalized_under({'every_synthesis': True}, corrections.PREMISE_PROJECTION, [{'checks': []}])
    assert recorded['claims'] == [] and len(recorded['withheld_claims']) == 6
    corrections.verify_final(recorded)
    corrections.verify_final(final)
    assert recorded['verification']['projection_version'] == corrections.PREMISE_PROJECTION
    traced_run = finalized_under({}, corrections.SYNTHESIS_PROJECTION, [{'checks': []}])
    assert [claim['id'] for claim in traced_run['claims']] == ['C3', 'C5', 'C6']
    corrections.verify_final(traced_run)
    relabelled = deepcopy(traced_run)
    relabelled['verification']['study_accounting_rule'] = 'named_claims'
    with pytest.raises(ValueError, match='recorded study accounting rule differs'):
        corrections.verify_final(relabelled)
    rebound = deepcopy(traced_run)
    rebound['independent_audit']['study_accounting_rule'] = 'named_claims'
    rebound['verification']['study_accounting_rule'] = 'named_claims'
    with pytest.raises(ValueError, match='differ from their audited premise projection'):
        corrections.verify_final(rebound)
    traced_plain = corrections.finalize(payload, legacy, [])
    assert traced_plain['verification']['projection_version'] == corrections.PROJECTION
    assert {row['claim']['id'] for row in traced_plain['withheld_claims']} == {'C1', 'C2', 'C4'}
    corrections.verify_final(traced_plain)
    rebound_plain = deepcopy(traced_plain)
    rebound_plain['independent_audit']['study_accounting_rule'] = 'named_claims'
    rebound_plain['verification']['study_accounting_rule'] = 'named_claims'
    with pytest.raises(ValueError, match='differ from their audited premise projection'):
        corrections.verify_final(rebound_plain)
    assert final['verification']['projection_version'] == corrections.PROJECTION
    overheld = deepcopy(final)
    moved = next(claim for claim in overheld['claims'] if claim['id'] == 'C3')
    overheld['claims'].remove(moved)
    original = next(claim for claim in payload['claims'] if claim['id'] == 'C3')
    overheld['withheld_claims'].append(dict(overheld['withheld_claims'][0], claim=deepcopy(original),
        final_check=next(check for check in bound['claim_checks'] if check['claim_id'] == 'C3'),
        evidence=[row for row in payload['evidence'] if row['id'] in original['evidence_ids']]))
    overheld['withheld_evidence'].extend(row for row in overheld['evidence'] if row['id'] == 'E3')
    overheld['evidence'] = [row for row in overheld['evidence'] if row['id'] != 'E3']
    overheld['verification'].update(supported_claims=4, withheld_claims=2)
    with pytest.raises(ValueError, match='differ from their audited premise projection'):
        corrections.verify_final(overheld)
    current_run = corrections.finalize(payload, bound, [], premise_audits=[{'checks': []}])
    assert current_run['verification']['projection_version'] == corrections.SYNTHESIS_PROJECTION
    assert [claim['id'] for claim in current_run['claims']] == ['C2', 'C3', 'C4', 'C5', 'C6']
    corrections.verify_final(current_run)
    later = deepcopy(recorded)
    later['verification']['projection_version'] = corrections.SYNTHESIS_PROJECTION
    with pytest.raises(ValueError, match='audited premise projection'):
        corrections.verify_final(later)
    basis = recorded['verification']['audit_basis']
    assert corrections.recorded_premise_projection(recorded, basis)[0] == set()
    current = {'C3', 'C5', 'C6'}
    for served in (current, {'C2'}, {'C2', 'C3', 'C5', 'C6', 'C4'}):
        mixed = dict(recorded, claims=[{'id': identifier} for identifier in sorted(served)])
        assert corrections.recorded_premise_projection(mixed, basis)[0] == current
    assert corrections.recorded_premise_projection(later, basis)[0] == current
    run_dashboard(tmp_path, final, """
assert.match(withheldClaimsHtml(graph), /Study table: material audit finding F1/);
assert.doesNotMatch(withheldClaimsHtml(graph), /The other trial reports its own result/);
const named = contributionHtml({contribution: {bytes: 10, limit_bytes: 10485760, within_limit: true}}, graph.verification);
assert.match(named, /withholds only the claims it names/);
assert.match(named, /an audit finding that names no current claim stays a run-level finding/);
""")
    run_dashboard(tmp_path, traced_run, """
const traced = contributionHtml({contribution: {bytes: 10, limit_bytes: 10485760, within_limit: true}}, graph.verification);
assert.match(traced, /traced to every claim relying on its records, the rule before 0.36.2/);
""")

    def checkpoint(claim_ids):
        saved = dict(final, verification=dict(final['verification'],
                     pending_correction={'round_limit': 3, 'audit_round': 3, 'claim_ids': claim_ids}))
        files = {'payload.json': saved, 'rounds/003/subject.json': payload,
                 'rounds/003/audit-bound.json': final['independent_audit']}
        for name, value in files.items():
            engine.write(tmp_path/name, value)
        records = [{'path': name, 'sha256': research_bundle.file_hash(tmp_path/name)} for name in files]
        return research_bundle.correction_checkpoint(tmp_path, {'state': 'finished', 'artifacts': records,
            'specification': {'resolved': {'audit': {'max_correction_rounds': 3}}}})

    assert checkpoint(['C1'])[1] == payload
    for altered in (['C1', 'C4'], ['C1', 'C2', 'C3', 'C4', 'C5', 'C6'], ['C1', 'C2']):
        with pytest.raises(ValueError, match='Correction checkpoint disagrees'):
            checkpoint(altered)
    final = traced_run
    for recorded in (['C1', 'C2', 'C4'], ['C1', 'C2', 'C3', 'C4', 'C5', 'C6']):
        assert checkpoint(recorded)[1] == payload
    for altered in (['C1'], ['C1', 'C4'], ['C4', 'C2', 'C1']):
        with pytest.raises(ValueError, match='Correction checkpoint disagrees'):
            checkpoint(altered)


def test_malformed_legacy_study_accounting_issue_stays_unscoped():
    issue = ['malformed ledger row']
    payload = {'replay_study_accounting': True, 'mechanical_audit': {'study_accounting_issues': [issue]}}
    assert list(corrections.study_accounting_scopes(payload, {})) == [(issue, None)]


def test_export_preserves_normal_engine_v2_summary(tmp_path, monkeypatch):
    _, manifest = prepared(tmp_path, rounds=0)
    raw = engine.read(tmp_path/'investigation.json')
    raw['executive_summary'].append({'text': 'A second audited paragraph.', 'claim_ids': ['C1']})
    engine.write(tmp_path/'investigation.json', raw)
    subject = engine.bind_payload(tmp_path)
    monkeypatch.setattr(engine, 'scientific_session', lambda *args, **kwargs: (audit_for(subject), {}))

    final = correction_runtime.verify(tmp_path, subject, manifest, 'tools', 'synthetic')
    assert final['independent_audit']['standard_version'] == 2
    assert engine.read(tmp_path/'payload.json')['executive_summary'] == raw['executive_summary']

    engine.record_verified_result(tmp_path, final, manifest)
    engine.write(tmp_path/'run.json', manifest)
    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    assert graph['executive_summary'] == raw['executive_summary']
    assert graph['audit']['status'] == 'complete'
    markdown = (tmp_path/'answer.md').read_text(encoding='utf-8')
    assert all(paragraph['text'] in markdown for paragraph in raw['executive_summary'])


@pytest.mark.parametrize(('checkpoint_version', 'interrupted'), [(2, False), (1, False), (2, True)],
                         ids=['v2-checkpoint', 'legacy-checkpoint', 'interrupted-after-audit-write'])
def test_export_preserves_checkpoint_summary_after_continuation(tmp_path, monkeypatch, checkpoint_version, interrupted):
    _, manifest, flagged = two_claims(tmp_path, rounds=1)
    raw = engine.read(tmp_path/'investigation.json')
    kept = {'text': 'A paragraph supported at the checkpoint.', 'claim_ids': ['C2']}
    restored = {'text': 'A paragraph to be restored after a new audit.', 'claim_ids': ['C1']}
    raw['executive_summary'] = [kept, restored]
    engine.write(tmp_path/'investigation.json', raw)
    subject = engine.bind_payload(tmp_path)
    dispute = response(subject, 'dispute')
    bind = audit_validation.bind

    def bind_legacy(payload, review, **kwargs):
        bound = bind(payload, review, **kwargs)
        bound['standard_version'] = 1
        bound['snapshot_sha256'] = audit_validation.snapshot(payload, audit=bound)
        for claim, check in zip(payload['claims'], bound['claim_checks'], strict=True):
            check['claim_snapshot_sha256'] = audit_validation.claim_hash(payload, claim, audit=bound)
        return bound

    def checkpoint_session(workspace, role, *args, **kwargs):
        return (flagged if role == 'audit' else dispute), {}

    with monkeypatch.context() as saved:
        saved.setattr(engine, 'scientific_session', checkpoint_session)
        if checkpoint_version == 1:
            saved.setattr(audit_validation, 'bind', bind_legacy)
        checkpoint = correction_runtime.verify(tmp_path, subject, manifest, 'tools', 'synthetic')
    assert checkpoint['executive_summary'] == [kept]
    assert checkpoint['independent_audit']['standard_version'] == checkpoint_version
    audit_round = checkpoint['verification']['pending_correction']['audit_round']
    manifest['continued_from'] = {'key': 'synthetic-checkpoint', 'audit_round': audit_round}
    proposal = response(subject, 'dispute')
    proposed_summary = [kept]
    if interrupted:
        proposed_summary.append({'text': 'New prose in the interrupted round.', 'claim_ids': ['C2']})
    proposal['investigation']['executive_summary'] = proposed_summary

    def continuation_session(workspace, role, *args, **kwargs):
        if role == 'audit':
            audited_subject = engine.read(workspace/'audit-input.json')
            assert audited_subject['executive_summary'] == [*proposed_summary, restored]
            return audit_for(audited_subject), {}
        return proposal, {}

    write = engine.write

    def interrupt_audit_receipt(path, data):
        if path == tmp_path/'audit-receipt.json':
            raise OSError('Synthetic interruption after saving the next audit')
        return write(path, data)

    audited_subject = engine.read(tmp_path/'rounds'/f'{audit_round:03d}'/'subject.json')
    with monkeypatch.context() as continuation:
        continuation.setattr(engine, 'scientific_session', continuation_session)
        if interrupted:
            continuation.setattr(engine, 'write', interrupt_audit_receipt)
        final = correction_runtime.verify(tmp_path, audited_subject, manifest, 'tools', 'synthetic',
                                          checkpoint=checkpoint)

    expected = [kept] if interrupted else [kept, restored]
    assert final['independent_audit']['standard_version'] == 2
    assert engine.read(tmp_path/'payload.json')['executive_summary'] == expected
    if interrupted:
        assert 'interruption' in final['verification']['failure']
        assert final['independent_audit']['snapshot_sha256'] != engine.read(tmp_path/'audit.json')['snapshot_sha256']
    else:
        assert final['verification']['failure'] is None
        correction = final['claim_revisions'][-2]
        assert correction['summary_carryover']['added'] == [{'checkpoint_paragraph': 2, 'audit_paragraph': 2}]
        history = deepcopy(final['claim_revisions'])
        history[-2]['summary_carryover']['added'].append({'checkpoint_paragraph': 2, 'audit_paragraph': 99})
        projected, _ = corrections.project_summary(corrections.audit_basis(final), final['independent_audit'],
                                                   history, {'C1', 'C2'})
        assert projected == expected

    engine.record_verified_result(tmp_path, final, manifest)
    engine.write(tmp_path/'run.json', manifest)
    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    assert graph['executive_summary'] == expected
    assert all('differs from its audited projection' not in note for note in graph['caveats'])
    markdown = (tmp_path/'answer.md').read_text(encoding='utf-8')
    assert all(paragraph['text'] in markdown for paragraph in expected)


@pytest.mark.parametrize('ending', [
    'deadline', 'structured-result-failure', 'rejected-response', 'all-paragraphs-supported',
    'stopped-without-summary', 'all-paragraphs-withheld', 'corrected-summary', 'audited-fallback',
    'reused-claim-id', 'bad-binding',
])
def test_export_projects_summary_with_its_audited_claims(api, tmp_path, monkeypatch, capsys, ending):
    from canary import bundle_encoding, cli, runs

    server, client, _ = api
    workspace = tmp_path / 'summary'
    workspace.mkdir()
    corrected = ending in ('corrected-summary', 'audited-fallback', 'reused-claim-id', 'all-paragraphs-withheld')
    only_mixed = ending in ('stopped-without-summary', 'all-paragraphs-withheld')
    _, manifest, flagged = two_claims(workspace, rounds=0 if ending == 'bad-binding' else 1)
    original = {'text': 'Original supported paragraph.', 'claim_ids': ['C2']}
    second = {'text': 'Another supported paragraph.', 'claim_ids': ['C2']}
    mixed = {'text': 'Mixed paragraph to omit.', 'claim_ids': ['C2', 'C1']}
    replacement = {'text': 'Corrected supported paragraph.', 'claim_ids': ['C2']}
    raw = engine.read(workspace / 'investigation.json')
    raw['executive_summary'] = [mixed] if only_mixed else [original, mixed, second]
    if ending == 'all-paragraphs-supported':
        raw['executive_summary'] = [original, second]
    if ending == 'bad-binding':
        raw['executive_summary'].append({'text': 'Broken paragraph to omit.', 'claim_ids': ['missing']})
    engine.write(workspace / 'investigation.json', raw)
    subject = engine.bind_payload(workspace)
    proposal = response(subject, 'withdraw')
    proposal['investigation']['claims'] = [deepcopy(subject['claims'][1])]
    if ending == 'corrected-summary':
        proposal['investigation']['executive_summary'] = [replacement]
    if ending == 'reused-claim-id':
        proposal['investigation']['claims'][0]['text'] = 'A different supported claim under the same ID.'
        proposal['responses'].append(dict(proposal['responses'][0], claim_id='C2', action='revise',
                                          replacement_claim_ids=['C2']))

    def scientific(workspace, role, *args, round_index, **kwargs):
        if role == 'audit':
            return (flagged if round_index == 0 else audit_for(engine.read(workspace / 'audit-input.json'))), {}
        if corrected:
            return proposal, {}
        if ending == 'structured-result-failure':
            raise RuntimeError('Research session failed to produce structured final research')
        if ending == 'rejected-response':
            invalid = deepcopy(proposal)
            invalid['investigation']['executive_summary'] = [mixed]
            return invalid, {}
        raise RuntimeError('Correction reached its deadline.')

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(workspace, subject, manifest, 'tools', 'synthetic')
    engine.record_verified_result(workspace, final, manifest)
    engine.write(workspace / 'run.json', manifest)
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    supervisor = server.RequestHandlerClass.supervisor
    runs.register_start('summary', 'Synthetic summary', '', kind='question',
                        bundle=str(workspace), status='done', path=supervisor.registry)

    expected = [original, second]
    if ending == 'corrected-summary':
        expected = [replacement]
    if only_mixed or ending == 'reused-claim-id':
        expected = []
    assert [claim['id'] for claim in final['claims']] == ['C2']
    assert [row['claim']['id'] for row in final['withheld_claims']] == ['C1']
    assert final['executive_summary'] == expected
    verification = final['verification']
    notes = verification.get('summary_notes', [])
    if corrected:
        assert verification['failure'] is None
        assert manifest['status'] == 'complete'
    else:
        assert manifest['status'] == 'partial'
        if ending != 'bad-binding':
            assert verification['stopped']['audit_round'] == 0
    if ending in ('corrected-summary', 'all-paragraphs-supported'):
        assert notes == []
    else:
        index = 1 if only_mixed else 2
        assert any(f'Summary paragraph {index} (audit round 0) omitted.' in note and 'C1' in note for note in notes)
    if ending == 'audited-fallback':
        assert any('Using summary paragraphs from audit round 0' in note for note in notes)
    if not expected:
        assert notes[-1] == 'Answer pending. No summary paragraph rests only on supported claims.'
    if ending == 'bad-binding':
        assert any('Summary paragraph 4' in note and 'missing' in note for note in notes)

    api_path = '/api/runs/summary'
    contract = client.get('/openapi.json').raise_for_status().json()
    response_body = client.get(api_path + '/research').raise_for_status().json()
    jsonschema.validate(response_body, mcp_server.tool_catalog(contract)['canary_research']['tool'].outputSchema)
    graph = response_body['research']['answer']
    assert graph['executive_summary'] == expected
    assert graph['verification'].get('summary_notes', []) == notes
    connector = next(iter(bundle_connectors.EXPORTERS))
    exported = bundle_encoding.expand(client.get(f'{api_path}/exports/{connector}').raise_for_status().json())
    assert len(exported['claims']) == 1
    assert all(note in exported['result']['limitations'] for note in notes)
    if expected:
        assert exported['result']['summary'] == '\n\n'.join(row['text'] for row in expected)
    else:
        assert exported['result']['summary'].startswith('Saved Canary research bundle')
    report = coverage_export.render_markdown(graph)
    assert all(note in report for note in notes)
    if ending == 'audited-fallback':
        assert cli.main(['bundle', 'summary', '--port', str(server.server_port)]) == 0
        assert json.loads(capsys.readouterr().out)['research']['answer']['executive_summary'] == expected
    run_dashboard(tmp_path, graph, """
const html = answerHtml({status:'partial'}, {answer:graph});
for (const paragraph of graph.executive_summary) assert.ok(html.includes(paragraph.text));
for (const note of graph.verification.summary_notes || []) assert.ok(html.includes(note));
assert.doesNotMatch(html, /Mixed paragraph to omit|Broken paragraph to omit/);
""")


def test_v4_preserves_audited_class_independence_low_uncertainty_and_typed_results(tmp_path):
    final,_=finish(tmp_path)
    result=bundle_connectors.resolvent(tmp_path)
    schema=json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.validate(result,schema,format_checker=jsonschema.FormatChecker())
    assert result['claims'][0]['class']=='observed_fact'
    assert result['claims'][0]['uncertainty']=='low'
    assert result['evidence'][0]['independent'] is True
    metadata=result['method_metadata']
    assert metadata['connector_version']==5
    assert metadata['study_results'][0]['claim_ids']==['c1']
    assert metadata['study_results'][0]['fields']['value']['verbatims'][0]['text'].startswith('Synthetic fixture')
    assert metadata['claim_metadata']['c1']['final_verdict']=='supported'
    assert metadata['claim_metadata']['c1']['statement_sha256']==hashlib.sha256(final['claims'][0]['text'].encode()).hexdigest()
    # Round records stay native; the repeated research graph each one bound is named by digest.
    research_round=metadata['claim_revisions'][0]
    assert 'payload' not in research_round and research_round['investigation']==final['claim_revisions'][0]['investigation']
    assert research_round['payload_sha256']==hashlib.sha256(json.dumps(final['claim_revisions'][0]['payload'],
        ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    assert metadata['claim_revisions'][1]==final['claim_revisions'][1]
    assert compact_bundle.payload(result)['claim_revisions']==final['claim_revisions']


@pytest.mark.parametrize('kind',['recommendation','source_record','derived_comparison'])
def test_other_claim_kinds_remain_derived_candidates(tmp_path,kind):
    final,_=finish(tmp_path)
    basis=final['verification']['audit_basis'];basis['claims'][0]['kind']=kind
    payload=dict(basis,executive_summary=[],caveats=[],next_questions=[])
    bound=audit_validation.bind(payload,audit_for(payload))
    output=corrections.finalize(payload,bound,[])
    engine.write(tmp_path/'payload.json',output);engine.write(tmp_path/'audit.json',bound)
    research_bundle.seal(tmp_path)
    assert bundle_connectors.resolvent(tmp_path)['claims'][0]['class']=='derived_inference'


def test_same_study_family_and_unknown_independence_keep_the_uncertainty_floor(tmp_path):
    finish(tmp_path,independent=False)
    result=bundle_connectors.resolvent(tmp_path)
    assert result['claims'][0]['uncertainty']=='medium'
    assert not result['evidence'][0]['independent']
    assert result['method_metadata']['evidence_independence']['e1']['assessment']=='same_study_family'


@pytest.mark.parametrize('assessment', ['invalid', 'unknown'])
def test_supported_claim_exports_when_independence_assessment_lacks_basis(api, tmp_path, capsys, assessment):
    from canary import bundle_encoding, cli, runs

    server, client, _ = api
    workspace = tmp_path / 'independence'
    workspace.mkdir()
    reported_reason = 'The source does not establish cohort ancestry.'
    evidence_check = {'family_basis': '', 'reason': reported_reason,
                      'assessment': 'independent' if assessment == 'invalid' else 'unknown'}
    final, _ = finish(workspace, evidence_check=evidence_check)
    bound = final['independent_audit']
    basis = corrections.audit_basis(final)
    check = bound['claim_checks'][0]
    assert check['assessment'] == 'supported'
    assert audit_validation.current(basis, basis['claims'][0], check)
    assert corrections.targets(basis, bound) == []
    assert [claim['id'] for claim in final['claims']] == ['C1']
    assert not final['withheld_claims']

    runs.register_start('independence', 'Synthetic study', '', kind='question', bundle=str(workspace),
                        status='done', path=server.RequestHandlerClass.supervisor.registry)
    contract = client.get('/openapi.json').raise_for_status().json()
    response = client.get('/api/runs/independence/research').raise_for_status().json()
    jsonschema.validate(response, mcp_server.tool_catalog(contract)['canary_research']['tool'].outputSchema)
    graph = response['research']['answer']
    assert cli.main(['bundle', 'independence', '--port', str(server.server_port)]) == 0
    cli_graph = json.loads(capsys.readouterr().out)['research']['answer']
    assert cli_graph['evidence_independence'] == graph['evidence_independence']
    issue = 'Independence lacks inspected source/family basis'
    independence = graph['evidence_independence'][0]
    assert (independence['evidence_id'], independence['assessment']) == ('E1', 'unknown')
    expected_issue = issue if assessment == 'invalid' else None
    assert independence.get('validation_issue') == expected_issue
    report_reason = expected_issue or reported_reason
    assert f'Evidence E1 · unknown. {report_reason}' in (workspace / 'answer.md').read_text(encoding='utf-8')
    run_dashboard(tmp_path, graph, r"""
assert.match(evidenceIndependenceHtml(graph), /E1 · unknown/);
assert.match(evidenceIndependenceHtml(graph), /The source does not establish cohort ancestry/);
assert.ok(evidenceIndependenceHtml(graph).includes(
  graph.evidence_independence[0].validation_issue || graph.evidence_independence[0].reason));
assert.match(evidenceIndependenceHtml(graph), /Claims of independent replication require verified study families/);
""")

    connector = next(iter(bundle_connectors.EXPORTERS))
    exported = client.get(f'/api/runs/independence/exports/{connector}').raise_for_status().json()
    result = bundle_encoding.expand(exported)
    assert result['claims'][0]['uncertainty'] == 'medium'
    assert result['evidence'][0]['independent'] is False
    exported_check = result['method_metadata']['evidence_independence']['e1']
    assert (exported_check['assessment'], exported_check.get('validation_issue')) == ('unknown', expected_issue)


def link(source,target,kind='dependency'):
    return {'id':'L1','from_claim_id':source,'to_claim_id':target,'kind':kind,'spec':'structural:moderate:outward',
        'reason':'Synthetic source-based dependency.','uncertainty':{'class':'moderate','score':2,'rationale':'Synthetic.'},'evidence_ids':['E1']}


@pytest.mark.parametrize('dependency', ['none', 'premise', 'link'])
def test_evidence_without_passage_withholds_only_affected_claims(api, tmp_path, monkeypatch, dependency):
    from canary import bundle_encoding, correction_runtime, runs
    from test_corrections import response

    server, client, _ = api
    workspace = tmp_path / 'missing-passage'
    workspace.mkdir()
    _, manifest = prepared(workspace, rounds=1)
    raw = engine.read(workspace / 'investigation.json')
    first = raw['claims'][0]
    raw['claims'].append(dict(first, id='C2', text='Second synthetic claim.',
                              evidence_ids=['E1' if dependency == 'link' else 'E2']))
    raw['evidence'].append(dict(raw['evidence'][0], id='E2'))
    raw['gaps'][0]['evidence_ids'].append('E2')
    if dependency == 'premise':
        raw['claims'].append(dict(first, id='C3', text='Dependent synthetic claim.', evidence_ids=['E3']))
        raw['evidence'].append(dict(raw['evidence'][0], id='E3', premise_claim_ids=['C2']))
    elif dependency == 'link':
        raw['claim_links'] = [dict(link('C1', 'C2'), evidence_ids=['E2'])]
    engine.write(workspace / 'investigation.json', raw)
    initial = engine.bind_payload(workspace)
    assert initial['mechanical_audit']['pass']
    correction = response(initial, 'dispute')
    correction['responses'][0].update(claim_id='C2', action='revise', replacement_claim_ids=['C2'])
    correction['investigation']['claims'][1]['text'] += ' Revised.'
    correction['investigation']['evidence'][1]['passage_ids'] = []

    def scientific(workspace, role, *args, round_index, **kwargs):
        if role == 'correction':
            return correction, {}
        if dependency == 'premise' and round_index == 2:
            return {'checks': [{'claim_id': 'C3', 'excluded_premise_ids': ['C2'], 'assessment': 'needs_premise',
                                'reason': 'The cited passage does not establish C3 without C2.',
                                'passage_ids': ['W1-p0001']}]}, {}
        subject = engine.read(workspace / 'audit-input.json')
        report = audit_for(subject)
        report['evidence_checks'].extend(
            dict(report['evidence_checks'][0], evidence_id=item['id'],
                 assessment='independent' if item['passage_ids'] else 'unknown',
                 passage_ids=item['passage_ids'], reference_ids=item['reference_ids'])
            for item in subject['evidence'][1:])
        if round_index == 0:
            report['claim_checks'][1].update(assessment='correction_needed', issue_types=['missing_scope'])
        return report, {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(workspace, initial, manifest, 'tools', 'synthetic')
    assert final['verification']['failure'] is None
    assert [claim['id'] for claim in final['claims']] == ['C1']
    audit = final['independent_audit']
    assert all(check['assessment'] == 'supported' for check in audit['claim_checks'])
    assert audit_validation.current(corrections.audit_basis(final), final['claims'][0], audit['claim_checks'][0])
    withheld = {record['claim']['id']: record for record in final['withheld_claims']}
    issue = 'Evidence lacks verbatim: E2'
    assert issue in withheld['C2']['reason']
    assert set(withheld) == ({'C2', 'C3'} if dependency == 'premise' else {'C2'})
    if dependency == 'premise':
        assert 'Independent audit judged the claim to need premise claims C2' in withheld['C3']['reason']
    mechanical = engine.read(workspace / 'mechanical-audit.json')
    assert issue in mechanical['issues']
    assert mechanical['claim_blocking_issues'] == []
    assert mechanical['claim_issues'] == {'C2': [issue]}
    assert mechanical['evidence_issues'] == {'E2': issue}
    assert final['verification']['run_issues'] == []
    assert [item['id'] for item in final['evidence']] == ['E1']
    assert final['gaps'][0]['withheld_evidence_ids'] == ['E2']

    engine.write(workspace / 'run.json', dict(manifest, status='complete', answered=True))
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    supervisor = server.RequestHandlerClass.supervisor
    runs.register_start('missing-passage', 'Synthetic missing passage', '', kind='question',
                        bundle=str(workspace), status='done', path=supervisor.registry)
    api_path = '/api/runs/missing-passage'
    graph = client.get(api_path + '/research').raise_for_status().json()['research']['answer']
    assert [claim['id'] for claim in graph['claims']] == ['C1']
    assert graph['source_checks'][0]['assessment'] == 'supported'
    assert graph['withheld_claims'] == final['withheld_claims']
    connector = next(iter(bundle_connectors.EXPORTERS))
    exported = bundle_encoding.expand(client.get(f'{api_path}/exports/{connector}').raise_for_status().json())
    assert len(exported['claims']) == len(exported['evidence']) == 1
    assert exported['method_metadata']['withheld_claims'] == final['withheld_claims']
    assert any(item['id'] == 'E2' for item in exported['method_metadata']['withheld_evidence'])

    run_dashboard(tmp_path, graph, """
assert.match(verificationHtml(graph), /1 supported claims/);
assert.match(withheldClaimsHtml(graph), /Evidence lacks verbatim: E2/);
assert.match(withheldClaimsHtml(graph), /Recorded audit verdict · supported/);
assert.doesNotMatch(verificationHtml(graph), /Evidence lacks verbatim: E2/);
""")


def test_slice_mismatch_withholds_only_its_dependents_in_verified_exports(tmp_path, monkeypatch, api):
    from canary import bundle_encoding, runs

    server, client, _ = api
    workspace = tmp_path / 'slice-mismatch'
    workspace.mkdir()
    _, manifest = prepared(workspace, rounds=0)
    raw = engine.read(workspace / 'investigation.json')
    passage_path = workspace / 'passages/W1.jsonl'
    valid = json.loads(passage_path.read_text())
    split = valid['text'].index(' This is')
    bad_id = 'W1-p0002'
    damaged = dict(valid, id=bad_id, start=split + 1, text='Corrupted passage text.')
    passage_path.write_text(json.dumps(dict(valid, end=split, text=valid['text'][:split])) + '\n')
    engine.append(passage_path, damaged)

    first = raw['claims'][0]
    raw['claims'].extend([
        dict(first, id='C2', text='Uses the damaged evidence.', evidence_ids=['E2']),
        dict(first, id='C3', text='Uses the damaged study result.', study_result_ids=['S1']),
        dict(first, id='C4', text='The audit cites the damaged passage.'),
        dict(first, id='C5', text='Depends on a claim with damaged evidence.'),
        dict(first, id='C6', text='Can stand without the withheld premise.'),
        dict(first, id='C7', text='Its dependency link uses the damaged evidence.'),
        dict(first, id='C8', text='Uses a synthesis with a damaged result.'),
    ])
    raw['evidence'].append(dict(raw['evidence'][0], id='E2', passage_ids=[valid['id'], bad_id]))
    raw['study_results'] = [
        {'id': identifier, 'reference_ids': ['W1'], 'result_type': 'measured',
         'fields': {'value': {'text': 'Synthetic value', 'passage_ids': [pid]}}}
        for identifier, pid in [('S1', bad_id), ('S2', valid['id']), ('S3', valid['id'])]
    ]
    raw['study_results'][2]['outcome_result'] = {'availability': {'passage_ids': [bad_id]}}
    raw['syntheses'] = [{'id': 'Y1', 'study_result_ids': ['S3'], 'claim_ids': ['C8']}]
    first['study_result_ids'] = ['S2']
    raw['claim_links'] = [dict(link('C2', target), id='L' + target) for target in ('C5', 'C6')]
    raw['claim_links'].append(dict(link('C1', 'C7'), id='LC7', evidence_ids=['E2']))
    engine.write(workspace / 'investigation.json', raw)
    payload = engine.bind_payload(workspace)
    assert payload['mechanical_audit']['claim_blocking_issues'] == []
    assert not payload['mechanical_audit']['pass']

    review = audit_for(payload)
    review['claim_checks'][3]['passage_ids'] = [bad_id]
    review['evidence_checks'].append(dict(review['evidence_checks'][0], evidence_id='E2', passage_ids=[bad_id]))

    resumed_check = {'claim_id': 'C5', 'assessment': 'needs_premise', 'excluded_premise_ids': ['C2'],
                     'passage_ids': [valid['id']], 'reason': 'The remaining source does not establish support without C2.'}

    def scientific(_workspace, role, *args, round_index, **kwargs):
        assert role == 'audit'
        if round_index == 0:
            return review, {}
        if round_index == 2:
            return {'checks': [resumed_check]}, {}
        assert round_index == 1
        return {'checks': [
            {'claim_id': identifier, 'assessment': 'supported', 'excluded_premise_ids': ['C2'],
             'passage_ids': [pid], 'reason': 'Synthetic independent check without C2.'}
            for identifier, pid in [('C5', bad_id), ('C6', valid['id'])]
        ]}, {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    checkpoint = tmp_path / 'capacity.json'
    with pytest.raises(engine.ScientificPause) as paused:
        correction_runtime.verify(workspace, payload, manifest, 'tools', 'synthetic',
                                  capacity_checkpoint=checkpoint)
    assert paused.value.hold['reason'] == 'premise_audit_interrupted'
    partial = engine.read(workspace / 'payload.json')
    assert [claim['id'] for claim in partial['claims']] == ['C1', 'C6']
    [attempt] = partial['verification']['premise_audits']
    [pending] = attempt['pending_checks']
    assert (pending['claim_id'], pending['excluded_premise_ids']) == ('C5', ['C2'])

    final = correction_runtime.verify(workspace, payload, manifest, 'tools', 'synthetic',
                                      capacity_checkpoint=checkpoint, resume_capacity=True)
    first_request = engine.read(workspace / 'rounds/001/premise-audit-input.json')
    resumed_request = engine.read(workspace / 'rounds/002/premise-audit-input.json')
    assert resumed_request == dict(first_request, excluded_premises={'C5': ['C2']})
    first_audit, resumed_audit = final['verification']['premise_audits']
    assert first_audit == attempt
    [resolved] = resumed_audit['checks']
    assert resolved['claim_snapshot_sha256'] == pending['claim_snapshot_sha256']
    assert 'pending_checks' not in resumed_audit
    assert [claim['id'] for claim in final['claims']] == ['C1', 'C6']
    assert final['claims'][0]['uncertainty'] == first['uncertainty']
    assert [row['id'] for row in final['evidence']] == ['E1']
    independence = final['independent_audit']['evidence_checks'][1]
    assert independence['assessment'] == 'unknown'
    assert bad_id in independence['validation_issue']
    assert [row['id'] for row in final['study_results']] == ['S2']
    assert {row['id'] for row in final['withheld_study_results']} == {'S1', 'S3'}
    withheld = {record['claim']['id']: record for record in final['withheld_claims']}
    assert set(withheld) == {'C2', 'C3', 'C4', 'C5', 'C7', 'C8'}
    for identifier in ('C2', 'C3', 'C4', 'C7', 'C8'):
        assert bad_id in withheld[identifier]['reason']
        assert withheld[identifier]['final_check']['assessment'] == 'supported'
    assert 'Independent audit judged the claim to need premise claims C2' in withheld['C5']['reason']
    assert final['verification']['run_issues'] == []

    engine.write(workspace / 'run.json', dict(manifest, status='complete', answered=True))
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    runs.register_start('slice-mismatch', 'Synthetic slice mismatch', '', kind='question',
                        bundle=str(workspace), status='done', path=server.RequestHandlerClass.supervisor.registry)
    api_path = '/api/runs/slice-mismatch'
    graph = client.get(api_path + '/research').raise_for_status().json()['research']['answer']
    assert [claim['id'] for claim in graph['claims']] == ['C1', 'C6']
    assert [row['id'] for row in graph['study_results']] == ['S2']
    assert {'kind': 'span_mismatch', 'passage_id': bad_id} in graph['binding_issues']
    assert {p['id']: p['anchored'] for p in graph['passages']} == {valid['id']: True, bad_id: False}
    connector = next(iter(bundle_connectors.EXPORTERS))
    exported = bundle_encoding.expand(client.get(f'{api_path}/exports/{connector}').raise_for_status().json())
    assert len(exported['claims']) == 2
    assert len(exported['evidence']) == 1
    assert {row['id'] for row in exported['method_metadata']['withheld_study_results']} == {'S1', 'S3'}

    run_dashboard(tmp_path, graph, """
assert.match(verificationHtml(graph), /2 supported claims/);
assert.match(verificationHtml({...graph, verification: {...graph.verification,
  premise_audits: graph.verification.premise_audits.slice(0, 1)}}), /Premise verification pending.*C5/);
assert.doesNotMatch(verificationHtml(graph), /Premise verification pending/);
assert.match(verificationHtml(graph), /Passages with mismatched source text/);
assert.match(verificationHtml(graph), /data-qa-passage="W1-p0002"/);
assert.doesNotMatch(verificationHtml(graph), /Run-level record check/);
assert.match(withheldClaimsHtml(graph), /W1-p0002/);
""")

    canonical = workspace / 'texts/W1.txt'
    replacement = canonical.with_suffix('.tmp')
    replacement.write_bytes(canonical.read_bytes() + b'Changed canonical source bytes.')
    replacement.replace(canonical)
    damaged_source = engine.bind_payload(workspace)
    audit = audit_validation.bind(damaged_source, review)
    assert damaged_source['mechanical_audit']['claim_blocking_issues'] == []
    damaged_final = corrections.finalize(damaged_source, audit, [])
    assert not damaged_final['claims']
    assert all('Canonical source hash mismatch: W1' in row['reason'] for row in damaged_final['withheld_claims'])


def test_unreferenced_slice_mismatch_does_not_count_as_an_evidence_source(tmp_path):
    _, manifest = prepared(tmp_path)
    raw = engine.read(tmp_path / 'investigation.json')
    raw.update(claims=[], evidence=[], executive_summary=[], gaps=[], residue=[], studies=[])
    engine.write(tmp_path / 'investigation.json', raw)
    path = tmp_path / 'passages/W1.jsonl'
    passage = json.loads(path.read_text())
    passage['text'] = 'Corrupted passage text.'
    path.write_text(json.dumps(passage) + '\n')
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, audit_for(payload))
    final = corrections.finalize(payload, audit, [])
    engine.write(tmp_path / 'payload.json', final)
    engine.write(tmp_path / 'run.json', dict(manifest, status='complete'))

    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path / 'answer.json')
    assert {'kind': 'span_mismatch', 'passage_id': passage['id']} in graph['binding_issues']
    assert [row['anchored'] for row in graph['passages']] == [False]
    assert graph['coverage']['cited_sources'] == 0


def test_missing_passage_retires_evidence_on_dropped_coupling_and_shows_verdict(tmp_path):
    prepared(tmp_path)
    raw = engine.read(tmp_path / 'investigation.json')
    first = raw['claims'][0]
    raw['claims'].extend([
        dict(first, id='C2', text='Claim with defective evidence.', evidence_ids=['E2', 'E3']),
        dict(first, id='C3', text='Another supported synthetic claim.'),
    ])
    raw['evidence'].extend([
        dict(raw['evidence'][0], id='E2', passage_ids=[]),
        dict(raw['evidence'][0], id='E3'),
    ])
    raw['claim_links'] = [dict(link('C1', 'C3', 'coupling'), evidence_ids=['E2', 'E3'])]
    engine.write(tmp_path / 'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    review = audit_for(payload)
    review['claim_checks'][1].update(assessment='correction_needed', issue_types=['missing_scope'])
    review['evidence_checks'].extend([
        dict(review['evidence_checks'][0], evidence_id='E2', assessment='unknown', passage_ids=[], reference_ids=[]),
        dict(review['evidence_checks'][0], evidence_id='E3'),
    ])
    audit = audit_validation.bind(payload, review)
    final = corrections.finalize(payload, audit, [])
    assert [claim['id'] for claim in final['claims']] == ['C1', 'C3']
    assert [item['id'] for item in final['evidence']] == ['E1']
    assert [item['id'] for item in final['withheld_evidence']] == ['E2', 'E3']
    assert not final['claim_links']
    dropped, = final['verification']['claim_graph']['dropped_links']
    assert dropped['withheld_evidence_ids'] == ['E2', 'E3']

    legacy = deepcopy(final)
    legacy['verification']['projection_version'] = 3
    legacy['evidence'].append(payload['evidence'][2])
    legacy['withheld_evidence'] = [payload['evidence'][1]]
    legacy['claim_links'], legacy['verification']['claim_graph'] = corrections.project_claim_graph(
        payload, {'C1', 'C3'}, {'E1', 'E3'}, rule=3)
    corrections.verify_final(legacy)

    engine.write(tmp_path / 'payload.json', final)
    engine.write(tmp_path / 'audit.json', audit)
    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path / 'answer.json')
    run_dashboard(tmp_path, graph, """
const html = withheldClaimsHtml(graph);
assert.match(html, /Evidence lacks verbatim: E2/);
assert.match(html, /Recorded audit verdict · correction needed/);
""")


def test_missing_passage_does_not_mask_shared_source_hash_failure(tmp_path):
    prepared(tmp_path)
    raw = engine.read(tmp_path / 'investigation.json')
    raw['evidence'].append(dict(raw['evidence'][0], id='E2', passage_ids=[]))
    engine.write(tmp_path / 'investigation.json', raw)
    with (tmp_path / 'papers/W1.txt').open('ab') as source:
        source.write(b'Changed original bytes.')

    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, audit_for(payload))
    final = corrections.finalize(payload, audit, [])
    assert audit['claim_checks'][0]['assessment'] == 'supported'
    assert not final['claims']
    assert payload['mechanical_audit']['claim_blocking_issues'] == []
    assert final['withheld_claims'][0]['reason'] == 'Claim record checks failed: Original source hash mismatch: W1'


def test_dependency_and_premise_closure_withholds_supported_dependents(tmp_path):
    payload,_=prepared(tmp_path)
    payload['claims'].extend([dict(deepcopy(payload['claims'][0]),id='C2'),dict(deepcopy(payload['claims'][0]),id='C3')])
    payload['claim_links']=[link('C1','C2')]
    payload['evidence'].append(dict(deepcopy(payload['evidence'][0]),id='E2',premise_claim_ids=['C2']))
    payload['claims'][2]['evidence_ids']=['E2']
    raw=audit_for(payload);raw['claim_checks'][0].update(assessment='unresolved')
    raw['evidence_checks'].append(dict(deepcopy(raw['evidence_checks'][0]),evidence_id='E2',assessment='unknown'))
    bound=audit_validation.bind(payload,raw)
    final=corrections.finalize(payload,bound,[])
    assert not final['claims'] and len(final['withheld_claims'])==3
    assert not final['claim_links']
    # E1 serves only withheld claims and their dropped link; E2 also has a withheld premise.
    assert not final['evidence'] and [e['id'] for e in final['withheld_evidence']]==['E1','E2']
    assert 'Depends on withheld' in final['withheld_claims'][1]['reason']


@pytest.mark.parametrize(('kind', 'statement', 'presentation_reason'), [
    ('citation_metadata', 'The synthetic manual reports 4 units under condition A.',
     'The inspected second edition supports the value. The recorded date belongs to the first edition.'),
    ('citation_label', 'The synthetic manual reports 4 units under condition A.',
     'The inspected edition supports the value. Add its edition label to the citation.'),
    ('terminology', 'In the synthetic trial, XR-2 outperformed control by 4 units under condition A.',
     'The comparison and scope are supported. Expand the unambiguously identified XR-2 name.'),
    ('split', 'The synthetic manual reports 4 units under A and 6 units under B.',
     'Each scoped result is independently supported. Split the sentence.'),
])
def test_open_presentation_findings_survive_final_export(api, tmp_path, monkeypatch, capsys, kind, statement, presentation_reason):
    from canary import bundle_encoding, cli, runs

    server, client, _ = api
    workspace = tmp_path / 'presentation'
    workspace.mkdir()
    stated = 'The synthetic manual reports 4 units under condition A and 6 units under condition B for XR-2. ' \
             'Its first edition appeared in 2010.'
    _, manifest = prepared(workspace, rounds=0, text=stated)
    raw = engine.read(workspace/'investigation.json')
    claim = raw['claims'][0]
    claim['text'] = statement
    if kind == 'citation_metadata':
        claim['freshness'].update(policy='historical', as_of='2010-01-01', rationale='Date of first edition.')
    if kind == 'citation_label':
        claim['freshness'].update(policy='historical', as_of='2026-01-01', rationale='Date of inspected edition.')
    raw['claims'].extend([
        dict(deepcopy(claim), id='C2', text='The result was already published in the first edition in 2010.'),
        dict(deepcopy(claim), id='C3', text='The synthetic manual describes measuring units.'),
    ])
    raw['claim_links'] = [link('C1', 'C3', 'coupling')]
    engine.write(workspace/'investigation.json', raw)
    payload = engine.bind_payload(workspace)
    review = audit_for(payload)
    issue = 'presentation_' + kind
    mixed_issue = 'source_version_mismatch' if kind == 'citation_metadata' else 'missing_scope'
    review['claim_checks'][0].update(issue_types=[issue], reason=presentation_reason)
    review['claim_checks'][1].update(issue_types=[issue, mixed_issue],
        reason='The inspected source does not establish that edition or broader scope.')
    monkeypatch.setattr(engine, 'scientific_session', lambda *args, **kwargs: (review, {}))
    final = correction_runtime.verify(workspace, payload, manifest, 'tools', 'synthetic')
    assert [c['id'] for c in final['claims']] == ['C1', 'C3']
    assert final['claim_links'] == raw['claim_links']
    withheld, = final['withheld_claims']
    assert withheld['claim']['id'] == 'C2'
    assert withheld['final_check']['assessment'] == 'correction_needed'
    assert withheld['reason'] == review['claim_checks'][1]['reason']
    assert final['independent_audit']['claim_checks'][0]['reason'] == presentation_reason
    assert final['claims'][0]['text'] == statement

    if kind == 'citation_metadata':
        assert final['claims'][0]['freshness']['as_of'] is None
        assert final['verification']['audit_basis']['claims'][0]['freshness']['as_of'] == '2010-01-01'
        corrected = deepcopy(final)
        corrected['claims'][0]['freshness']['as_of'] = '2026-01-01'
        with pytest.raises(ValueError, match='current supported audit'):
            corrections.verify_final(corrected)
        amended = deepcopy(payload)
        amended['claims'][0]['freshness']['as_of'] = '2026-01-01'
        assert 'C1' not in {c['id'] for c in corrections.finalize(amended, final['independent_audit'], [])['claims']}
        rechecked = corrections.finalize(amended, audit_validation.bind(amended, audit_for(amended)), [])
        assert rechecked['claims'][0]['freshness']['as_of'] == '2026-01-01'
    else:
        assert final['claims'][0]['freshness'] == claim['freshness']

    engine.write(workspace/'run.json', dict(manifest, status='complete', answered=True))
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    runs.register_start('presentation', 'Synthetic presentation', '', kind='question', bundle=str(workspace),
                        status='done', path=server.RequestHandlerClass.supervisor.registry)

    contract = client.get('/openapi.json').raise_for_status().json()
    response = client.get('/api/runs/presentation/research').raise_for_status().json()
    jsonschema.validate(response, mcp_server.tool_catalog(contract)['canary_research']['tool'].outputSchema)
    graph = response['research']['answer']
    check = graph['source_checks'][0]
    assert (check['assessment'], check['issue_types'], check['reason']) == ('supported', [issue], presentation_reason)
    assert graph['claims'][0]['freshness'] == final['claims'][0]['freshness']
    assert check['passage_ids'] == ['W1-p0001']
    markdown = (workspace/'answer.md').read_text(encoding='utf-8')
    assert 'Open presentation findings' in markdown and presentation_reason in markdown
    assert cli.main(['bundle', 'presentation', '--port', str(server.server_port)]) == 0
    assert json.loads(capsys.readouterr().out)['research']['answer']['source_checks'][0] == check
    connector = next(iter(bundle_connectors.EXPORTERS))
    exported = bundle_encoding.expand(client.get(f'/api/runs/presentation/exports/{connector}').raise_for_status().json())
    metadata = exported['method_metadata']['claim_metadata']['c1']
    assert metadata['final_check']['issue_types'] == [issue]
    assert metadata['freshness'] == graph['claims'][0]['freshness']
    run_dashboard(tmp_path, graph, """
const panel = sourceCheckHtml(graph, graph.claims[0]);
assert.match(panel, /Supported · presentation findings open/);
assert.ok(panel.includes(graph.source_checks[0].reason));
assert.match(withheldClaimsHtml(graph), /C2/);
""")


@pytest.mark.parametrize('case', ['retained', 'withheld', 'withheld_duplicate', 'unrecorded', 'unknown'])
def test_final_claim_graph_survives_export_and_explains_empty_relationships(api, tmp_path, capsys, case):
    from canary import bundle_encoding, cli, runs

    server, client, _ = api
    workspace = tmp_path / 'claim-graph'
    workspace.mkdir()
    _, run = prepared(workspace)
    raw = engine.read(workspace / 'investigation.json')
    raw['claims'].extend([
        dict(deepcopy(raw['claims'][0]), id='C2', text='Synthetic dependent claim.', evidence_ids=['E2']),
        dict(deepcopy(raw['claims'][0]), id='C3', text='Synthetic unrelated claim.'),
    ])
    premises = [] if case in ('unrecorded', 'unknown') else ['C1']
    raw['evidence'].append(dict(deepcopy(raw['evidence'][0]), id='E2', premise_claim_ids=premises))
    if case == 'withheld':
        raw['claim_links'] = [link('C2', 'C3', 'coupling')]
    elif case == 'withheld_duplicate':
        raw['claim_links'] = [dict(link('C1', 'C2'), evidence_ids=['E2'])]
    elif case == 'unknown':
        raw['claim_links'] = [dict(link('UnknownClaim', 'C2'), evidence_ids=['E2', 'UnknownEvidence'])]
    engine.write(workspace / 'investigation.json', raw)
    payload = engine.bind_payload(workspace)
    assert payload['mechanical_audit']['pass'] is (case != 'unknown')
    review = audit_for(payload)
    review['evidence_checks'].append(dict(review['evidence_checks'][0], evidence_id='E2'))
    if case in ('withheld', 'withheld_duplicate'):
        review['claim_checks'][1]['assessment'] = 'unresolved'
    audit = audit_validation.bind(payload, review)
    final = corrections.finalize(payload, audit, [])
    engine.write(workspace / 'payload.json', final)
    engine.write(workspace / 'audit.json', audit)
    engine.write(workspace / 'run.json', dict(run, status='complete', answered=True))
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    supervisor = server.RequestHandlerClass.supervisor
    runs.register_start('claim-graph', 'Synthetic graph', '', kind='question', bundle=str(workspace),
                        status='done', path=supervisor.registry)

    contract = client.get('/openapi.json').raise_for_status().json()
    response = client.get('/api/runs/claim-graph/research').raise_for_status().json()
    tool = mcp_server.tool_catalog(contract)['canary_research']['tool']
    jsonschema.validate(response, tool.outputSchema)
    graph = response['research']['answer']
    summary = final['verification']['claim_graph']
    assert graph['verification']['claim_graph'] == summary
    assert graph['claim_links'] == final['claim_links']
    assert cli.main(['bundle', 'claim-graph', '--port', str(server.server_port)]) == 0
    assert json.loads(capsys.readouterr().out)['research']['answer']['verification']['claim_graph'] == summary
    connector = next(iter(bundle_connectors.EXPORTERS))
    response = client.get(f'/api/runs/claim-graph/exports/{connector}').raise_for_status()
    exported = bundle_encoding.expand(response.json())
    assert exported['method_metadata']['verification']['claim_graph'] == summary

    if case == 'retained':
        premise, = final['claim_links']
        assert (premise['from_claim_id'], premise['to_claim_id'], premise['evidence_ids']) == ('C1', 'C2', ['E2'])
        assert final['verification']['audit_basis']['claim_links'] == []
        assert summary == {'empty_reason': None, 'dropped_links': []}
        native, = exported['connectors']
        assert (native['from'], native['to'], native['evidence_ids']) == ('c2', 'c1', ['e2'])
        assert exported['evidence'][1]['premise_claim_ids'] == ['c1']
        run_dashboard(tmp_path, graph, """
assert.match(claimLinksHtml(graph), /E2 records C1 as a premise for C2/);
const item=graph.evidence.find(e=>e.premise_claim_ids?.includes('C1'));
assert.ok(item);
assert.match(evidenceInspector(graph,item.navigation_id || item.id), /Premise claims<.*data-qa-claim="C1"/);
""")
        legacy = deepcopy(final)
        legacy['claim_links'] = []
        legacy['verification']['projection_version'] = 2
        del legacy['verification']['claim_graph']
        corrections.verify_final(legacy)
        final['claim_links'].clear()
        with pytest.raises(ValueError, match='empty without a recorded reason'):
            corrections.verify_final(final)
    elif case == 'unknown':
        assert not final['claim_links'] and not exported['connectors']
        dropped, = summary['dropped_links']
        assert dropped['withheld_claim_ids'] == ['C2']
        assert dropped['withheld_evidence_ids'] == ['E2']
        assert dropped['unknown_claim_ids'] == ['UnknownClaim']
        assert dropped['unknown_evidence_ids'] == ['UnknownEvidence']
        report = coverage_export.render_markdown(graph)
        assert 'unknown claims UnknownClaim' in report and 'unknown evidence UnknownEvidence' in report
        run_dashboard(tmp_path, graph, '''
const links = claimLinksHtml(graph);
assert.match(links, /Unknown claims · UnknownClaim/);
assert.match(links, /Unknown evidence · UnknownEvidence/);
assert.match(links, /Withheld claims · C2/);
''')
    else:
        assert not final['claim_links'] and not exported['connectors']
        reason = summary['empty_reason']
        assert reason in exported['result']['limitations']
        assert reason in coverage_export.render_markdown(graph)
        run_dashboard(tmp_path, graph, "assert.ok(claimLinksHtml(graph).includes(graph.verification.claim_graph.empty_reason));")
        if case == 'withheld':
            assert [c['id'] for c in final['claims']] == ['C1', 'C3']
            assert 'excluded' in reason
            assert [(r['link_id'], r['from_claim_id'], r['to_claim_id'], r['withheld_claim_ids'])
                    for r in summary['dropped_links']] == [
                        ('L1', 'C2', 'C3', ['C2']), (None, 'C1', 'C2', ['C2'])]
            run_dashboard(tmp_path, graph, "assert.match(claimLinksHtml(graph), /Withheld claims · C2/);")
        elif case == 'withheld_duplicate':
            dropped, = summary['dropped_links']
            assert dropped['link_id'] == 'L1'
            assert dropped['withheld_claim_ids'] == ['C2']
            assert dropped['withheld_evidence_ids'] == ['E2']
            run_dashboard(tmp_path, graph, "assert.match(claimLinksHtml(graph), / · 1 excluded/);")
            legacy = deepcopy(final)
            legacy['verification']['projection_version'] = 4
            legacy['verification']['claim_graph']['dropped_links'].append(dict(dropped, link_id=None))
            corrections.verify_final(legacy)
        else:
            assert 'recorded no relationships' in reason and summary['dropped_links'] == []
        del final['verification']['claim_graph']
        with pytest.raises(ValueError, match='empty without a recorded reason'):
            corrections.verify_final(final)


@pytest.mark.parametrize('kind', ['dependency', 'coupling'])
def test_v4_connectors_follow_resolvent_direction_contract(tmp_path, kind):
    # Resolvent 36e46a2/docs/ONTOLOGY.md:135: from is the dependent, to its premise.
    # Canary's internal C1 -> C2 dependency means C2 depends on C1.
    final,_=finish(tmp_path)
    payload=deepcopy(final['verification']['audit_basis'])
    payload.update(executive_summary=[],caveats=[],next_questions=[])
    payload['claims'].append(dict(deepcopy(payload['claims'][0]),id='C2'))
    payload['claim_links']=[link('C1','C2',kind)]
    bound=audit_validation.bind(payload,audit_for(payload))
    final=corrections.finalize(payload,bound,[])
    engine.write(tmp_path/'payload.json',final);engine.write(tmp_path/'audit.json',bound)
    research_bundle.seal(tmp_path)
    exported=bundle_connectors.resolvent(tmp_path)
    expected = ('c2', 'c1') if kind == 'dependency' else ('c1', 'c2')
    assert (exported['connectors'][0]['from'], exported['connectors'][0]['to']) == expected
    assert exported['connectors'][0]['type']==kind
    assert exported['connectors'][0]['evidence_ids']==['e1']
    schema=json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.validate(exported,schema,format_checker=jsonschema.FormatChecker())


@pytest.mark.parametrize('edit',['text','added_claim','shared_record'])
def test_adapter_refuses_altered_or_unaudited_final_claims(tmp_path,edit):
    final,_=finish(tmp_path)
    if edit=='text':final['claims'][0]['text']+=' Changed.'
    elif edit=='added_claim':final['claims'].append(dict(deepcopy(final['claims'][0]),id='C2'))
    else:final['gaps'][0]['description']+=' Changed.'
    engine.write(tmp_path/'payload.json',final);research_bundle.seal(tmp_path)
    with pytest.raises(ValueError,match='current supported audit'):
        bundle_connectors.resolvent(tmp_path)


def test_exact_original_and_audit_records_survive_retention_through_api_cli_and_mcp(api,tmp_path,capsys):
    from canary import api_contract,cli,runs
    server,client,_=api
    workspace=tmp_path/'history';workspace.mkdir();final,original=finish(workspace)
    (workspace/'.run-reservation').touch();compact_bundle.retain(workspace)
    supervisor=server.RequestHandlerClass.supervisor
    runs.register_start('history','Fixture','',kind='question',bundle=str(workspace),status='done',path=supervisor.registry)
    response=client.get('/api/runs/history/revisions/0/research')
    assert response.status_code==200,response.text
    artifact=response.json()
    jsonschema.validate(artifact,api_contract.schemas()['RevisionArtifact'])
    assert artifact['content']==original
    assert hashlib.sha256(artifact['content'].encode()).hexdigest()==artifact['sha256']
    assert json.loads(client.get('/api/runs/history/revisions/0/audit').json()['content'])['raw_audit']==final['claim_revisions'][1]['raw_audit']
    assert client.get('/api/runs/history/revisions/99/audit').status_code==404
    assert cli.main(['bundle','history','--round','0','--phase','research','--port',str(server.server_port)])==0
    assert json.loads(capsys.readouterr().out)['content']==original
    assert 'canary_revision' in mcp_server.tool_catalog(client.get('/openapi.json').json())



def test_dashboard_shows_relationships_history_and_pending_verification(tmp_path):
    final,_=finish(tmp_path)
    graph=engine.read(tmp_path/'answer.json')
    graph['claim_links']=[link('C1','C1','coupling')]
    run_dashboard(tmp_path,graph,r"""
S.selected='fixture';
assert.match(historyArtifactsHtml(graph),/revisions\/0\/research/);
assert.match(historyArtifactsHtml(graph),/Original research and audit/);
assert.match(claimLinksHtml(graph),/Source-justified dependencies/);
assert.match(claimLinksHtml(graph),/data-qa-claim="C1"/);
assert.match(verificationHtml({verification_progress:{phase:'correction',round:1},history_manifest:[]}),/Findings remain provisional/);
""")


def test_revision_manifest_detects_a_changed_history_record(tmp_path):
    final,_=finish(tmp_path)
    final['claim_revisions'][1]['raw_audit']['scope_note']='Changed after recording.'
    with pytest.raises(ValueError,match='changed since its recorded digest'):
        revision_artifacts.read(final,0,'audit')



def test_coupling_with_an_uncleared_basis_drops_the_link_without_inventing_a_claim_premise(tmp_path):
    payload,_=prepared(tmp_path)
    payload['claims'].extend([dict(deepcopy(payload['claims'][0]),id='C2'),dict(deepcopy(payload['claims'][0]),id='C3')])
    payload['evidence'].append(dict(deepcopy(payload['evidence'][0]),id='E2',premise_claim_ids=['C3']))
    relationship=link('C1','C2','coupling');relationship['evidence_ids']=['E2']
    payload['claim_links']=[relationship]
    raw=audit_for(payload);raw['claim_checks'][2]['assessment']='unresolved'
    raw['evidence_checks'].append(dict(deepcopy(raw['evidence_checks'][0]),evidence_id='E2',assessment='unknown'))
    final=corrections.finalize(payload,audit_validation.bind(payload,raw),[])
    assert [c['id'] for c in final['claims']]==['C1','C2']
    assert final['claim_links']==[]


def test_original_history_cannot_disagree_with_its_retained_bytes(tmp_path):
    final,_=finish(tmp_path)
    final['claim_revisions'][0]['investigation']['claims'][0]['text']='Replaced history.'
    with pytest.raises(ValueError,match='retained JSON bytes disagree'):
        revision_artifacts.read(final,0,'research')



def test_withdrawn_only_output_keeps_inspectable_passages_and_a_report(tmp_path):
    payload,_=prepared(tmp_path)
    original_audit=audit_validation.bind(payload,audit_for(payload,'correction_needed'))
    from test_corrections import response
    data=response(payload,'withdraw')
    data['investigation']['evidence']=[]
    for kind in ('gaps','residue'):
        for record in data['investigation'][kind]:record['evidence_ids']=[]
    proposed,withdrawn=corrections.apply(payload,original_audit,data)
    candidate=engine.bind_payload(tmp_path,investigation=proposed)
    bound=audit_validation.bind(candidate,audit_for(candidate))
    final=corrections.finalize(candidate,bound,[],withdrawn)
    engine.write(tmp_path/'payload.json',final);engine.write(tmp_path/'audit.json',bound)
    coverage_export.export_bundle(tmp_path)
    graph=engine.read(tmp_path/'answer.json')
    assert not graph['claims'] and not graph['evidence']
    assert graph['passages'][0]['text']==withdrawn[0]['evidence'][0]['verbatims'][0]['text']
    report=coverage_export.render_markdown(graph)
    assert '0 supported claims; 1 withheld' in report
    assert '## Withheld claims' in report and withdrawn[0]['claim']['text'] in report
    run_dashboard(tmp_path,graph,"""
assert.match(withheldClaimsHtml(graph),/Inspect retained source passage/);
assert.match(withheldClaimsHtml(graph),/data-qa-passage="W1-p0001"/);
""")



def test_failed_correction_receipt_closes_profile_and_remains_inspectable(tmp_path):
    final,_=finish(tmp_path)
    phase={'round':1,'kind':'correction','status':'failed','failure':'Synthetic connection failure',
        'claim_ids':['C1'],'receipt':{'thread_id':'original-writer'},'response_text':'Saved draft only.'}
    final['claim_revisions'].append(phase)
    final['history_manifest']=revision_artifacts.inventory(final['claim_revisions'])
    engine.write(tmp_path/'payload.json',final)
    engine.write(tmp_path/'profile.json',{'roles':{'correction_001':{'active':True,'tokens':{}}},'active_role':'correction_001'})
    receipt={'ended_at':'2026-11-04T12:00:00Z','exit_code':1,'thread_id':'original-writer','usage':{'available':False}}
    engine.write(tmp_path/'rounds/001/correction-receipt.json',receipt)
    coverage_export.export_bundle(tmp_path)
    profile=engine.read(tmp_path/'profile.json')
    assert profile['active_role'] is None
    assert profile['roles']['correction_001']['active'] is False
    assert profile['roles']['correction_001']['exit_code']==1
    record=revision_artifacts.read(final,1,'correction')
    assert json.loads(record['content'])['response_text']=='Saved draft only.'
    graph=engine.read(tmp_path/'answer.json')
    run_dashboard(tmp_path,graph,"""
assert.match(claimHistoryHtml(graph,'C1'),/correction failed/);
assert.match(claimHistoryHtml(graph,'C1'),/Synthetic connection failure/);
""")


def test_withheld_only_evidence_and_results_leave_active_output_while_active_links_stay(tmp_path):
    payload,_=prepared(tmp_path)
    text=(tmp_path/'texts/W1.txt').read_text();start=text.index('This is not')
    with (tmp_path/'passages/W1.jsonl').open('a') as stream:
        stream.write(json.dumps({'id':'W1-p0002','reference_id':'W1','page':None,'start':start,'end':len(text),'text':text[start:]})+'\n')
    raw=engine.read(tmp_path/'investigation.json')
    def result(identifier,value):
        return {'id':identifier,'reference_ids':['W1'],'result_type':'measured','version_or_cohort_note':'Synthetic cohort only.',
            'fields':{name:({'text':value,'passage_ids':['W1-p0001']} if name=='value' else None)
                for name in ('system','intervention','comparator','conditions','endpoint','value','units','sample_size','reported_uncertainty')}}
    raw['study_results']=[result('S1','Synthetic value'),result('S2','Withheld synthetic value')]
    first=raw['claims'][0];first.update(kind='reported_finding',study_result_ids=['S1'])
    raw['claims']+=[dict(deepcopy(first),id='C2',text='Second synthetic finding.',evidence_ids=['E2'],study_result_ids=['S2']),
        dict(deepcopy(first),id='C3',text='Third synthetic record.',kind='source_record',evidence_ids=['E3'],study_result_ids=[])]
    raw['evidence']+=[dict(deepcopy(raw['evidence'][0]),id='E2',relation='contradicts'),
        dict(deepcopy(raw['evidence'][0]),id='E3',passage_ids=['W1-p0002']),dict(deepcopy(raw['evidence'][0]),id='E4'),
        dict(deepcopy(raw['evidence'][0]),id='E5')]
    raw['contradictions']=[{'id':'K1','kind':'between_sources','description':'Synthetic contrast.','claim_ids':['C1','C2'],
        'evidence_ids':['E2'],'comparability':'Synthetic.','resolution':'unresolved','why_it_matters':'Synthetic.'}]
    raw['gaps']+=[{'id':'G2','kind':'missing_data','description':'Synthetic standalone gap.','basis':'Fixture.',
        'claim_ids':[],'evidence_ids':['E4'],'needed_to_resolve':'More data.'},
        {'id':'G3','kind':'missing_data','description':'Synthetic gap about a withheld record.','basis':'Fixture.',
        'claim_ids':['C3'],'evidence_ids':['E5'],'needed_to_resolve':'More data.'}]
    engine.write(tmp_path/'investigation.json',raw)
    payload=engine.bind_payload(tmp_path)
    assert payload['mechanical_audit']['pass'],payload['mechanical_audit']['issues']
    review=audit_for(payload)
    review['claim_checks'][0]['uncertainty_review']={'recommended_class':'high','reason':'Synthetic contrast requires caution.',
        'evidence_ids':['E1','E3'],'prior_claim_id':None,'prior_class':None,'prior_match_reason':'No prior supplied.'}
    for check in review['claim_checks'][1:]: check.update(assessment='unresolved',issue_types=['missing_scope'])
    review['evidence_checks']=[dict(deepcopy(review['evidence_checks'][0]),evidence_id=e,
        passage_ids=['W1-p0002' if e=='E3' else 'W1-p0001']) for e in ('E1','E2','E3','E4','E5')]
    bound=audit_validation.bind(payload,review)
    final=corrections.finalize(payload,bound,[{'round':0,'kind':'audit','audit':bound}])
    assert [c['id'] for c in final['claims']]==['C1']
    # E2 is counter-evidence in K1, which still names active C1; E4 serves a gap naming no claim.
    # E5 serves only G3, which names only withheld C3.
    assert [e['id'] for e in final['evidence']]==['E1','E2','E4'] and [e['id'] for e in final['withheld_evidence']]==['E3','E5']
    assert [(g['id'],g['evidence_ids'],g.get('withheld_evidence_ids')) for g in final['gaps'][1:]]==[('G2',['E4'],None),('G3',[],['E5'])]
    assert [r['id'] for r in final['study_results']]==['S1'] and [r['id'] for r in final['withheld_study_results']]==['S2']
    assert [[r['id'] for r in w['study_results']] for w in final['withheld_claims']]==[['S2'],[]]
    assert final['contradictions'][0]['evidence_ids']==['E2'] and final['contradictions'][0]['withheld_claim_ids']==['C2']
    def rule_one(payload,fields):
        """The projection finalize produced before withheld-only records left the active graph."""
        result=deepcopy(payload);basis=result['verification']['audit_basis']
        for field in fields: result[field]=deepcopy(basis[field])
        if 'evidence' in fields:
            for name in ('contradictions','gaps','residue'):
                for record,original in zip(result[name],basis[name]):
                    record['evidence_ids']=list(original['evidence_ids']);record.pop('withheld_evidence_ids',None)
        return result
    for fields in (['evidence'],['study_results']):
        with pytest.raises(ValueError,match='used only by withheld claims'):
            corrections.verify_final(rule_one(final,fields))
    # A payload finalized before the active-graph rule records no projection_version and keeps rule 1.
    legacy=rule_one(final,['evidence','study_results']);del legacy['verification']['projection_version']
    corrections.verify_final(legacy)
    assert audit_validation.current(corrections.audit_basis(legacy),legacy['claims'][0],bound['claim_checks'][0])
    engine.write(tmp_path/'payload.json',final);engine.write(tmp_path/'audit.json',bound)
    run=engine.read(tmp_path/'run.json');run.update(status='complete',answered=True);engine.write(tmp_path/'run.json',run)
    coverage_export.export_bundle(tmp_path);research_bundle.seal(tmp_path)
    exported=bundle_connectors.resolvent(tmp_path)
    schema=json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.validate(exported,schema,format_checker=jsonschema.FormatChecker())
    metadata=exported['method_metadata']
    assert [e['id'] for e in exported['evidence']]==['e1','e2','e3'] and metadata['id_map']['evidence']=={'E1':'e1','E2':'e2','E4':'e3'}
    assert [s['excerpt'] for s in exported['sources']]==[text]  # W1-p0002 served only withheld E3.
    assert [r['id'] for r in metadata['study_results']]==['S1'] and [r['id'] for r in metadata['withheld_study_results']]==['S2']
    assert metadata['contradictions'][0]['evidence_ids']==['e2']
    recommendation=metadata['claim_metadata']['c1']['uncertainty_review']
    assert recommendation['status']=='assessed' and recommendation['recommended_class']=='high'
    assert recommendation['evidence_ids']==['e1'] and recommendation['original_evidence_ids']==['E1','E3']
    assert any('withheld from active output' in line for line in recommendation['limitations'])
    graph=engine.read(tmp_path/'answer.json')
    assert 'E3' not in {e['origin_evidence_id'] for e in graph['evidence']}
    assert [e['id'] for e in graph['withheld_evidence']]==['E3','E5']
    recommendation=graph['source_checks'][0]['uncertainty_review']
    assert recommendation['recommended_class']=='high' and recommendation['withheld_evidence_ids']==['E3']
    assert any('withheld from active output: E3' in line for line in recommendation['limitations'])
    run_dashboard(tmp_path,graph,"""
assert.match(withheldClaimsHtml(graph),/Withheld synthetic value/);
const html=uncertaintyReviewHtml(graph,graph.claims[0]);
assert.match(html,/high uncertainty/);
assert.match(html,/data-qa-evidence="E1"/);
assert.doesNotMatch(html,/data-qa-evidence="E3"/);
assert.match(html,/data-qa-passage="W1-p0002"/);
assert.match(html,/withheld from active output: E3/);
""")


def test_verified_export_preserves_separate_auditor_uncertainty_recommendation(tmp_path):
    review={'recommended_class':'high','reason':'Synthetic scope requires caution.', 'evidence_ids':['E1'],
        'prior_claim_id':None,'prior_class':None,'prior_match_reason':'No prior supplied.'}
    final,_=finish(tmp_path, uncertainty_review=review)
    result=bundle_connectors.resolvent(tmp_path)
    assert result['claims'][0]['uncertainty']=='low'  # The separate recommendation is not an applied change.
    metadata=result['method_metadata']['claim_metadata']['c1']
    assert metadata['uncertainty_review']['recommended_class']=='high'
    assert metadata['uncertainty_review']['evidence_ids']==['e1']
    assert metadata['final_check']['uncertainty_review']==review
    assert audit_validation.current(corrections.audit_basis(final),final['claims'][0],metadata['final_check'])
    graph=engine.read(tmp_path/'answer.json')
    assert graph['source_checks'][0]['uncertainty_review']['recommended_class']=='high'
