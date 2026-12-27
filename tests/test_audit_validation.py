"""Frozen synthetic component fixtures; no model call or live scientific claim."""
from copy import deepcopy
import json

import jsonschema
import pytest

from canary.claim_uncertainty import unassessed
from canary import api_contract, audit_validation as audit, corrections, coverage_protocol as protocol, coverage_export
from test_research_bundle import seed, completed
from test_coverage_evidence_ui import run_dashboard


def review():
    return {'claim_checks': [{'claim_id': 'C1', 'assessment': 'supported', 'reason': 'Synthetic inspected scope.',
        'passage_ids': ['W1-p0001'], 'reference_ids': ['W1'], 'context_checked': ['Synthetic methods/results.'], 'issue_types': [], 'independence_evidence_ids': [], 'relationship_repairs': [], 'uncertainty_review': unassessed()}],
        'evidence_checks': [{'evidence_id': 'E1', 'assessment': 'independent', 'reason': 'Synthetic family review.',
            'reference_ids': ['W1'], 'passage_ids': ['W1-p0001'], 'study_family_ids': ['fixture-family'],
            'family_basis': 'Synthetic study identity in the inspected record.'}],
        'findings': [], 'scores': {k: {'score': 3, 'reason': 'Fixture.'} for k in (
            'selection_defensibility', 'question_relevance', 'scientific_fidelity', 'evidence_coverage', 'information_value')},
        'source_reviewed_ids': ['W1'], 'selection_assessment': 'Fixture.', 'strengths': [], 'limitations': [],
        'audit_complete': True, 'scope_note': 'Synthetic only.'}


def test_generation_protocol_and_recorded_api_contract(tmp_path):
    payload = seed(tmp_path)
    raw = review()
    jsonschema.validate(raw, protocol.audit_schema())
    bound = audit.bind(payload, raw)
    assert bound['audit_complete']
    assert raw == review(), 'The raw reviewer response is immutable'
    assert audit.current(payload, payload['claims'][0], bound['claim_checks'][0])
    contract = api_contract.schemas()
    for value, name in [(bound['claim_checks'][0], 'RecordedClaimCheck'), (bound['evidence_checks'][0], 'EvidenceIndependence')]:
        jsonschema.validate(value, {'$ref': '#/components/schemas/'+name, 'components': {'schemas': contract}})


@pytest.mark.parametrize('edit', ['text', 'evidence', 'result', 'source', 'shared', 'coverage_map', 'summary'])
def test_any_scientific_input_edit_invalidates_verdict(tmp_path, edit):
    payload = seed(tmp_path)
    check = audit.bind(payload, review())['claim_checks'][0]
    if edit == 'text': payload['claims'][0]['text'] += ' Changed.'
    elif edit == 'evidence': payload['evidence'][0]['interpretation'] += ' Changed.'
    elif edit == 'result': payload['study_results'].append({'id': 'S1', 'fields': {}})
    elif edit == 'source': payload['references'][0]['body_sha256'] = '0'*64
    elif edit == 'coverage_map': payload['coverage_map'] = {'changed': True}
    elif edit == 'summary': payload['executive_summary'][0]['text'] += ' New conclusion.'
    else: payload['contradictions'].append({'id': 'X1', 'description': 'Shared change.'})
    assert not audit.current(payload, payload['claims'][0], check)


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'unknown', 'invalid_passage', 'no_context', 'malformed'])
def test_bad_or_absent_checks_never_count_as_complete(tmp_path, defect):
    payload, raw = seed(tmp_path), review()
    if defect == 'missing': raw['claim_checks'] = []
    elif defect == 'duplicate': raw['claim_checks'] *= 2
    elif defect == 'unknown': raw['claim_checks'][0]['claim_id'] = 'S1'
    elif defect == 'invalid_passage': raw['claim_checks'][0]['passage_ids'] = ['missing']
    elif defect == 'no_context': raw['claim_checks'][0]['context_checked'] = []
    else: raw['claim_checks'][0]['passage_ids'] = None
    bound = audit.bind(payload, raw)
    assert not bound['audit_complete']
    assert len(bound['claim_checks']) == 1
    assert bound['claim_checks'][0]['assessment'] == 'not_checked'


def test_legacy_audit_hash_and_final_payload_still_verify(tmp_path):
    payload = seed(tmp_path)
    payload['mechanical_audit'] = {'pass': True}
    payload['claims'][0]['kind'] = 'source_record'
    bound = audit.bind(payload, review())
    bound['standard_version'] = 1
    bound['snapshot_sha256'] = audit.snapshot(payload, audit=bound)
    claim, = payload['claims']
    bound['claim_checks'][0]['claim_snapshot_sha256'] = audit.claim_hash(payload, claim, audit=bound)
    final = corrections.finalize(payload, bound, [])
    del final['verification']['audit_basis']['executive_summary']
    assert final['executive_summary'] == payload['executive_summary']
    corrections.verify_final(final)


def test_export_restores_audited_paragraphs_when_the_saved_summary_changes(tmp_path):
    payload = seed(tmp_path)
    payload['mechanical_audit'] = {'pass': True}
    payload['claims'][0]['kind'] = 'source_record'
    bound = audit.bind(payload, review())
    final = corrections.finalize(payload, bound, [])
    audited_summary = deepcopy(final['executive_summary'])
    assert audited_summary
    final['executive_summary'][0]['text'] += ' Unaudited conclusion.'
    with pytest.raises(ValueError, match='summary differs from its audited projection'):
        corrections.verify_final(final)
    (tmp_path/'payload.json').write_text(json.dumps(final))
    (tmp_path/'audit.json').write_text(json.dumps(bound))
    coverage_export.export_bundle(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    assert graph['executive_summary'] == audited_summary
    assert graph['source_checks'][0]['assessment'] == 'supported'
    assert any('The answer uses the audited paragraphs' in note for note in graph['caveats'])


def test_scope_defects_require_correction_even_if_reviewer_says_supported(tmp_path):
    payload, raw = seed(tmp_path), review()
    raw['claim_checks'][0]['issue_types'] = ['missing_scope']
    assert audit.bind(payload, raw)['claim_checks'][0]['assessment'] == 'correction_needed'


@pytest.mark.parametrize(('fields', 'expected'), [
    ({'assessment': 'correction_needed'}, 'correction_needed'),
    ({'context_checked': []}, 'not_checked'),
    ({'reference_ids': []}, 'not_checked'),
])
def test_presentation_tag_does_not_override_verdict_or_source_validation(tmp_path, fields, expected):
    payload, raw = seed(tmp_path), review()
    raw['claim_checks'][0].update(issue_types=['presentation_terminology'], **fields)
    assert audit.bind(payload, raw)['claim_checks'][0]['assessment'] == expected


@pytest.mark.parametrize('issue', ['presentation_citation_metadata', 'presentation_citation_label'])
@pytest.mark.parametrize('edition_match', ['different', 'evidence', 'study_result'])
def test_citation_presentation_requires_a_passage_from_a_linked_edition(tmp_path, issue, edition_match):
    payload, raw = seed(tmp_path, 'The first edition reports 2 units. The second edition reports 4 units.'), review()
    payload['mechanical_audit'] = {'pass': True}
    claim = payload['claims'][0]
    claim.update(kind='source_record', text='The second edition reports 4 units.')
    payload['claims'].append(dict(claim, id='C2', text='The first edition reports 2 units.', evidence_ids=['E2']))
    payload['references'][0].update(title='Synthetic manual, second edition')
    payload['references'].append(dict(payload['references'][0], id='W2', title='Synthetic manual, first edition'))
    passage = dict(payload['evidence'][0]['verbatims'][0], id='W2-p0001', reference_id='W2')
    payload['evidence'].append(dict(payload['evidence'][0], id='E2', reference_ids=['W2'],
                                    passage_ids=[passage['id']], verbatims=[passage]))
    raw['source_reviewed_ids'].append('W2')
    raw['evidence_checks'].append(dict(raw['evidence_checks'][0], evidence_id='E2',
                                       reference_ids=['W2'], passage_ids=[passage['id']]))
    check = raw['claim_checks'][0]
    raw['claim_checks'].append(dict(check, claim_id='C2', reference_ids=['W2'], passage_ids=[passage['id']]))
    extra = dict(payload['evidence'][0]['verbatims'][0], id='W1-p0002')
    if edition_match == 'study_result':
        claim.update(kind='reported_finding', evidence_ids=['E2'], study_result_ids=['S1'])
        payload['study_results'] = [{'id': 'S1', 'reference_ids': ['W1'], 'fields': {}}]
        passage_ids = [extra['id']]
    elif edition_match == 'evidence':
        passage_ids = [extra['id'], passage['id']]
    else:
        passage_ids = [passage['id']]
    check.update(issue_types=[issue], reference_ids=['W1', 'W2'], passage_ids=passage_ids)

    bound = audit.bind(payload, raw, passages=[extra])
    final = corrections.finalize(payload, bound, [])
    assert [c['id'] for c in final['claims']] == (['C2'] if edition_match == 'different' else ['C1', 'C2'])
    if edition_match != 'different':
        assert bound['claim_checks'][0]['issue_types'] == [issue]
        return

    withheld, = final['withheld_claims']
    final_check = withheld['final_check']
    assert withheld['claim']['id'] == 'C1'
    assert final_check['assessment'] == 'correction_needed'
    assert final_check['issue_types'] == [issue, 'source_version_mismatch']
    assert 'Linked source IDs: W1. Inspected passage source IDs: W2.' in withheld['reason']
    assert final_check['reviewer_reason'] == check['reason']
    run_dashboard(tmp_path, final, r"""
const panel = withheldClaimsHtml(graph);
assert.match(panel, /Linked source IDs: W1\. Inspected passage source IDs: W2\./);
assert.match(panel, /Original auditor rationale/);
assert.match(panel, /Synthetic inspected scope/);
""")


@pytest.mark.parametrize('defect', ['no_review', 'no_family', 'no_basis', 'no_address', 'unrelated', 'duplicate'])
def test_independence_requires_explicit_inspected_source_and_family_basis(tmp_path, defect):
    payload, raw = seed(tmp_path), review()
    check = raw['evidence_checks'][0]
    if defect == 'no_review': raw['source_reviewed_ids'] = []
    elif defect == 'no_family': check['study_family_ids'] = []
    elif defect == 'no_basis': check['family_basis'] = ''
    elif defect == 'no_address': payload['references'][0]['url'] = None
    elif defect == 'unrelated': check['passage_ids'] = ['missing']
    else: raw['evidence_checks'] *= 2
    assert audit.bind(payload, raw)['evidence_checks'][0]['assessment'] == 'unknown'


@pytest.mark.parametrize('case, reason', [
    ('missing_basis', 'Evidence E2 · Independence lacks inspected source/family basis'),
    ('same_family', 'Evidence E1 and E2 identify the same study family fixture-family'),
    ('three_with_duplicate', 'Evidence E2 and E3 identify the same study family second-family'),
    ('premise', 'Evidence E2 relies on premise claims C1'),
    ('other_claim_same_family', None),
    ('verified', None),
])
def test_claim_of_independent_replication_requires_verified_families(tmp_path, case, reason):
    payload, raw = seed(tmp_path), review()
    payload['mechanical_audit'] = {'pass': True}
    payload['evidence'][0]['relation'] = 'supports'
    claim = payload['claims'][0]
    claim['kind'] = 'source_record'
    payload['claims'].extend([
        dict(claim, id='C2', kind='derived_comparison', text='Two independent studies replicated the finding.',
             evidence_ids=['E1', 'E2']),
        dict(claim, id='C3', text='The source reported a different result.'),
    ])
    reference = dict(payload['references'][0], id='W2', url='https://example.org/study-two')
    passage = dict(payload['evidence'][0]['verbatims'][0], id='W2-p0001', reference_id='W2')
    payload['references'].append(reference)
    payload['evidence'].append(dict(payload['evidence'][0], id='E2', reference_ids=['W2'],
                                    passage_ids=[passage['id']], verbatims=[passage]))
    check = raw['claim_checks'][0]
    raw['claim_checks'].extend([
        dict(check, claim_id='C2', independence_evidence_ids=['E1', 'E2'], issue_types=['presentation_terminology'],
             passage_ids=['W1-p0001', 'W2-p0001'], reference_ids=['W1', 'W2']),
        dict(check, claim_id='C3'),
    ])
    raw['findings'] = [{'id': 'F1', 'severity': 'material', 'claim_ids': ['C3'],
        'description': 'The source does not report that result.', 'reference_ids': ['W1'], 'passage_ids': ['W1-p0001']}]
    family = 'fixture-family' if case == 'same_family' else 'second-family'
    raw['source_reviewed_ids'].append('W2')
    raw['evidence_checks'].append(dict(raw['evidence_checks'][0], evidence_id='E2', reference_ids=['W2'],
        passage_ids=['W2-p0001'], study_family_ids=[family],
        family_basis='' if case == 'missing_basis' else 'Synthetic study identity in the inspected second record.'))
    if case == 'three_with_duplicate':
        payload['evidence'].append(dict(payload['evidence'][1], id='E3'))
        raw['evidence_checks'].append(dict(raw['evidence_checks'][1], evidence_id='E3'))
        payload['claims'][1].update(text='Three independent studies replicated the finding.', evidence_ids=['E1', 'E2', 'E3'])
        raw['claim_checks'][1]['independence_evidence_ids'].append('E3')
    elif case == 'premise':
        payload['evidence'][1]['premise_claim_ids'] = ['C1']
    elif case == 'other_claim_same_family':
        payload['evidence'].append(dict(payload['evidence'][0], id='E3'))
        raw['evidence_checks'][0].update(assessment='same_study_family', family_basis='Evidence E1 and E3 report the same study.')
        raw['evidence_checks'].append(dict(raw['evidence_checks'][0], evidence_id='E3'))
        claim['evidence_ids'] = ['E3']
    bound = audit.bind(payload, raw)
    assert corrections.targets(payload, bound) == (['C2', 'C3'] if reason else ['C3'])
    final = corrections.finalize(payload, bound, [])
    assert [claim['id'] for claim in final['claims']] == (['C1'] if reason else ['C1', 'C2'])
    withheld = {row['claim']['id']: row for row in final['withheld_claims']}
    assert 'The source does not report that result.' in withheld['C3']['reason']
    if reason:
        assert reason in withheld['C2']['reason']
        assert withheld['C2']['final_check']['issue_types'] == ['presentation_terminology', 'unsupported_independence']
    else:
        assert bound['claim_checks'][1]['issue_types'] == ['presentation_terminology']


def test_export_and_dashboard_show_verdict_binding_defects_and_independence(tmp_path):
    _, payload = completed(tmp_path)
    raw = review(); raw['claim_checks'][0]['issue_types'] = ['missing_scope']
    bound = audit.bind(payload, raw)
    (tmp_path/'audit.json').write_text(json.dumps(bound))
    coverage_export.export_bundle(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    assert graph['source_checks'][0]['assessment'] == 'correction_needed'
    run_dashboard(tmp_path, graph, """
assert.match(sourceCheckHtml(graph,graph.claims[0]),/missing scope/);
assert.match(sourceCheckHtml(graph,graph.claims[0]),/statement SHA-256/);
assert.match(evidenceIndependenceHtml(graph),/fixture|Synthetic/);
assert.match(evidenceIndependenceHtml(graph),/separate auditor or different URLs/);
""")
    payload['evidence'][0]['interpretation'] += ' Changed.'
    (tmp_path/'payload.json').write_text(json.dumps(payload))
    coverage_export.export_bundle(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    assert graph['source_checks'][0]['assessment'] == 'not_checked'
    assert graph['audit']['status'] == 'partial'
    assert graph['evidence_independence'][0]['assessment'] == 'unknown'
    assert 'changed since this verdict' in graph['source_checks'][0]['reason']


def test_shared_rules_require_standalone_claims_and_unlimited_fresh_audit():
    prompt = protocol.audit_prompt('Synthetic question?', 'canary tools')
    for text in ('stand alone', 'one proposition', 'recommendation', 'source_record', 'issue_types',
                 'one evidence_checks entry', 'No audit time limit', 'Never inspect researcher reasoning'):
        assert text in prompt



def test_missing_independence_scope_cannot_report_a_finished_audit(tmp_path):
    payload, raw = seed(tmp_path), review()
    raw['evidence_checks'] = []
    bound = audit.bind(payload, raw)
    assert not bound['audit_complete']
    assert bound['evidence_checks'][0]['assessment'] == 'unknown'


@pytest.mark.parametrize('field', ['evidence', 'study_results', 'claims', 'gaps', 'contradictions'])
def test_edits_to_the_rendered_investigation_invalidate_old_verdicts(tmp_path, field):
    _, payload = completed(tmp_path)
    (tmp_path/'audit.json').write_text(json.dumps(audit.bind(payload, review())))
    raw = json.loads((tmp_path/'investigation.json').read_text())
    if field == 'evidence': raw[field][0]['interpretation'] += ' Changed.'
    elif field == 'study_results': raw[field] = [{'id': 'S1', 'fields': {}}]
    elif field == 'claims': raw[field].append(dict(raw[field][0], id='C2'))
    elif field == 'gaps': raw[field][0]['description'] += ' Changed.'
    else: raw[field] = [{'id': 'X1', 'claim_ids': [], 'evidence_ids': []}]
    (tmp_path/'investigation.json').write_text(json.dumps(raw))
    coverage_export.export_bundle(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    assert graph['audit']['status'] == 'partial'
    assert all(c['assessment'] == 'not_checked' for c in graph['source_checks'])


@pytest.mark.parametrize('assessment', ['same_study_family', 'independent'])
def test_independence_can_cite_inspected_sibling_source_facts(tmp_path, assessment):
    payload, raw = seed(tmp_path), review()
    reference = dict(payload['references'][0], id='W2')
    passage = dict(payload['evidence'][0]['verbatims'][0], id='W2-p0001', reference_id='W2')
    payload['references'].append(reference)
    payload['evidence'].append(dict(deepcopy(payload['evidence'][0]), id='E2', passage_ids=[passage['id']],
        reference_ids=['W2'], verbatims=[passage]))
    raw['source_reviewed_ids'].append('W2')
    raw['evidence_checks'][0].update(assessment=assessment, reference_ids=['W1', 'W2'], passage_ids=['W1-p0001', 'W2-p0001'])
    assert audit.bind(payload, raw)['evidence_checks'][0]['assessment'] == assessment


def test_dashboard_distinguishes_historical_scope_validation_failures_and_nonempirical_records(tmp_path):
    _, payload = completed(tmp_path)
    raw = review(); raw['claim_checks'][0]['context_checked'] = []
    (tmp_path/'audit.json').write_text(json.dumps(audit.bind(payload, raw)))
    coverage_export.export_bundle(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    run_dashboard(tmp_path, graph, """
const data={run:{selection_method:'coverage-guided'},answer:graph};
assert.match(coverageAuditHtml(data),/stand alone/);
assert.match(sourceCheckHtml(graph,graph.claims[0]),/Audit output validation/);
const old={...graph,audit:{...graph.audit,standard_version:null}};
assert.doesNotMatch(coverageAuditHtml({...data,answer:old}),/stand alone/);
for(const kind of ['recommendation','source_record']) {
  const c={...graph.claims[0],kind};
  assert.match(claimRecordHtml(graph,c,''),new RegExp(kind.replaceAll('_',' ')));
}
""")
    graph['claims'][0]['kind'] = 'recommendation'
    assert 'Record kind: recommendation' in coverage_export.render_markdown(graph)
