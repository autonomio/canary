from copy import deepcopy
import hashlib
import json

import pytest

from canary import audit_validation, bundle_connectors, corrections, coverage_runtime as engine, research_bundle
from test_corrections import audit_for, prepared


def two_sources(path):
    """Claims C1 to C3 on W1 and C4 on W2; C3 links study result R1, read from W1."""
    initial, manifest = prepared(path)
    text = 'A separate synthetic record.'
    passages = engine.canonical_passages(text, 'W2')
    for name in ('papers/W2.txt', 'texts/W2.txt'):
        (path / name).write_bytes(text.encode())
    (path / 'passages/W2.jsonl').write_text(json.dumps(passages[0]) + '\n', encoding='utf-8')
    digest = hashlib.sha256(text.encode()).hexdigest()
    engine.write(path / 'download-receipts/W2.json', {'reference': dict(initial['references'][0],
        id='W2', url='https://example.org/separate', file='papers/W2.txt', text_file='texts/W2.txt',
        body_sha256=digest, text_sha256=digest)})
    raw = engine.read(path / 'investigation.json')
    first = raw['claims'][0]
    raw['claims'].extend([
        dict(first, id='C2', text='A second claim on the first source.', evidence_ids=['E2']),
        dict(first, id='C3', text='A claim on a study result.', evidence_ids=['E3'], study_result_ids=['R1']),
        dict(first, id='C4', text='A claim on the second source.', evidence_ids=['E4']),
    ])
    raw['evidence'].extend([dict(raw['evidence'][0], id='E2'), dict(raw['evidence'][0], id='E3'),
                            dict(raw['evidence'][0], id='E4', passage_ids=['W2-p0001'])])
    raw['study_results'] = [{'id': 'R1', 'reference_ids': ['W1'], 'result_type': 'measured',
                             'fields': {'value': {'text': 'Synthetic value', 'passage_ids': ['W1-p0001']}}}]
    engine.write(path / 'investigation.json', raw)
    selection = engine.read(path / 'selection.json')
    selection['selected_for_review_ids'].append('W2')
    engine.write(path / 'selection.json', selection)
    reviews = engine.read(path / 'reviewed-papers.json')
    reviews.append(dict(reviews[0], work_id='W2', passage_ids_read=['W2-p0001'], related_study_ids=[]))
    engine.write(path / 'reviewed-papers.json', reviews)
    return raw, manifest


def source_audit(payload):
    """The fixture audit with C4's supporting check inspecting its own source, W2."""
    raw = audit_for(payload)
    for check in raw['claim_checks']:
        if check['claim_id'] == 'C4':
            check.update(passage_ids=['W2-p0001'], reference_ids=['W2'])
    raw['source_reviewed_ids'] = ['W1', 'W2']
    return raw


def link(kind, **changes):
    return {'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'C2', 'kind': kind, 'spec': 'structural:moderate:outward',
            'reason': 'Synthetic source-based link.', 'uncertainty': {'class': 'moderate', 'score': 2, 'rationale': 'Synthetic.'},
            'evidence_ids': ['E1'], **changes}


def break_record(path, raw, case):
    result = raw['study_results'][0]
    if case == 'result_undeclared_reference':
        result['fields']['value']['passage_ids'] = ['W1-p0001', 'W2-p0001']
    elif case == 'result_lacks_passage':
        result['fields']['value']['passage_ids'] = []
    elif case == 'result_unknown_reference':
        result['reference_ids'] = ['W1', 'W9']
    elif case == 'result_unknown_passage':
        result['fields']['value']['passage_ids'] = ['W1-p9999']
    elif case == 'synthesis_result':
        result['fields']['value']['passage_ids'] = ['W2-p0001']
        raw['syntheses'] = [{'id': 'Y1', 'study_result_ids': ['R1'], 'claim_ids': ['C4']}]
    elif case == 'evidence_unknown_passage':
        raw['evidence'][1]['passage_ids'] = ['W1-p9999']
    elif case == 'evidence_unknown_premise':
        raw['evidence'][1]['premise_claim_ids'] = ['C9']
    elif case == 'passage_without_source':
        row = dict(json.loads((path / 'passages/W1.jsonl').read_text().splitlines()[0]), id='W9-p0001', reference_id='W9')
        engine.append(path / 'passages/W1.jsonl', row)
        raw['evidence'][1]['passage_ids'] = ['W9-p0001']
    elif case == 'duplicate_evidence':
        raw['evidence'].append(deepcopy(raw['evidence'][1]))
    elif case == 'duplicate_result':
        raw['study_results'].append(deepcopy(result))
    elif case == 'duplicate_claim':
        raw['claims'].append(deepcopy(raw['claims'][1]))
    elif case == 'source_hash':
        with (path / 'papers/W2.txt').open('ab') as source:
            source.write(b'Changed original bytes.')
    elif case == 'dependency_link':
        raw['claim_links'] = [link('dependency', uncertainty={'class': 'low', 'score': 3, 'rationale': 'Synthetic.'})]
    elif case == 'coupling_link':
        raw['claim_links'] = [link('coupling', reason=' ')]
    elif case == 'gap_unknown_claim':
        raw['gaps'][0]['claim_ids'] = ['C1', 'C9']
    engine.write(path / 'investigation.json', raw)


WITHHELD = {
    'result_undeclared_reference': ({'C3'}, 'Result field uses undeclared reference: R1.value'),
    'result_lacks_passage': ({'C3'}, 'Result field lacks passage: R1.value'),
    'result_unknown_reference': ({'C3'}, 'R1: unknown reference W9'),
    'result_unknown_passage': ({'C3'}, 'R1.value: unknown passage W1-p9999'),
    'synthesis_result': ({'C3', 'C4'}, 'Result field uses undeclared reference: R1.value'),
    'evidence_unknown_passage': ({'C2'}, 'E2: unknown passage W1-p9999'),
    'evidence_unknown_premise': ({'C2'}, 'E2: unknown premise claim C9'),
    'passage_without_source': ({'C2'}, 'E2: unknown passage W9-p0001'),
    'duplicate_evidence': ({'C2'}, 'Duplicate evidence ID: E2'),
    'duplicate_result': ({'C3'}, 'Duplicate result ID: R1'),
    'duplicate_claim': ({'C2'}, 'Duplicate claim ID: C2'),
    'source_hash': ({'C4'}, 'Original source hash mismatch: W2'),
    'dependency_link': ({'C2'}, 'Claim link uncertainty class/score mismatch: L1'),
    'coupling_link': ({'C1', 'C2'}, 'Claim link lacks evidence or reason: L1'),
    'gap_unknown_claim': (set(), None),
}


@pytest.mark.parametrize('case', sorted(WITHHELD))
def test_a_faulty_record_withholds_only_the_claims_that_depend_on_it(tmp_path, case):
    raw, _ = two_sources(tmp_path)
    assert engine.bind_payload(tmp_path)['mechanical_audit']['pass']
    break_record(tmp_path, raw, case)
    payload = engine.bind_payload(tmp_path)
    expected, message = WITHHELD[case]
    assert not payload['mechanical_audit']['pass']
    assert payload['mechanical_audit']['claim_blocking_issues'] == []
    assert corrections.blocking_issues(payload) == []
    final = corrections.finalize(payload, audit_validation.bind(payload, audit_for(payload)), [])
    withheld = {row['claim']['id']: row['reason'] for row in final['withheld_claims']}
    assert set(withheld) == expected
    assert {claim['id'] for claim in final['claims']} == {'C1', 'C2', 'C3', 'C4'} - expected
    for reason in withheld.values():
        assert reason.startswith('Claim record checks failed: ') and message in reason
    if case == 'gap_unknown_claim':
        assert 'G1: unknown claim C9' in final['verification']['run_issues']


def test_the_sumatriptan_shape_withholds_only_the_claim_on_the_faulty_result(tmp_path):
    raw, _ = two_sources(tmp_path)
    raw['claims'][0]['study_result_ids'] = ['R2']
    raw['study_results'].append({'id': 'R2', 'reference_ids': ['W2'], 'result_type': 'measured',
                                 'fields': {'value': {'text': 'Other value', 'passage_ids': ['W2-p0001']}}})
    break_record(tmp_path, raw, 'result_undeclared_reference')
    payload = engine.bind_payload(tmp_path)
    final = corrections.finalize(payload, audit_validation.bind(payload, audit_for(payload)), [])
    assert [row['claim']['id'] for row in final['withheld_claims']] == ['C3']
    assert {row['id'] for row in final['study_results']} == {'R2'}
    assert {row['id'] for row in final['withheld_study_results']} == {'R1'}


def test_a_failure_that_names_no_record_still_withholds_every_claim(tmp_path):
    two_sources(tmp_path)
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, audit_for(payload))
    payload.pop('mechanical_audit')
    final = corrections.finalize(payload, audit, [])
    assert not final['claims']
    assert {row['reason'] for row in final['withheld_claims']} == {'Source binding checks failed: Source binding was not checked'}


@pytest.mark.parametrize('changed, expected', [
    (['texts/W2.txt'], {'C4'}),
    (['passages/W1.jsonl', 'download-receipts/W1.json'], {'C1', 'C2', 'C3'}),
    (['papers/W2.txt', 'selection.json'], {'C1', 'C2', 'C3', 'C4'}),
    (['rounds/001/correction-work/notes.json'], {'C1', 'C2', 'C3', 'C4'}),
    (['texts/W2.selection.json'], {'C1', 'C2', 'C3', 'C4'}),
    (['passages/W2.jsonl.bak'], {'C1', 'C2', 'C3', 'C4'}),
])
def test_changed_protected_inputs_withhold_the_claims_bound_to_them(tmp_path, changed, expected):
    two_sources(tmp_path)
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, source_audit(payload))
    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': changed}
    final = corrections.finalize(payload, audit, [], failure='synthetic failure', stopped=stopped)
    withheld = {row['claim']['id']: row['reason'] for row in final['withheld_claims']}
    assert set(withheld) == expected
    assert all('Protected inputs changed after the last completed audit' in reason for reason in withheld.values())
    verification = final['verification']
    traced = expected != {'C1', 'C2', 'C3', 'C4'}
    assert (verification['changed_inputs_rule'], verification['changed_inputs_traced']) == ('dependent_claims', traced)
    text = corrections.stopped_text(verification)
    assert ('Claims bound to those sources were withheld' in text) is traced
    assert ('Every claim was withheld' in text) is not traced
    assert corrections.changed_scope(verification, payload, audit) == (expected if traced else None)
    corrections.verify_final(final)

    legacy = {key: value for key, value in verification.items() if not key.startswith('changed_inputs_')}
    assert corrections.changed_scope(legacy, payload) is None
    assert 'Every claim was withheld' in corrections.stopped_text(legacy)


def test_restored_inputs_withhold_no_claim_for_the_change(tmp_path):
    two_sources(tmp_path)
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, audit_for(payload))
    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0,
               'changed_inputs': ['texts/W2.txt'], 'inputs_restored': True}
    final = corrections.finalize(payload, audit, [], failure='synthetic failure', stopped=stopped)
    assert {claim['id'] for claim in final['claims']} == {'C1', 'C2', 'C3', 'C4'}
    assert 'changed_inputs_rule' not in final['verification']
    assert corrections.changed_scope(final['verification'], payload) == set()


def test_the_dashboard_says_which_claims_changed_inputs_withheld(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': ['texts/W2.txt']}
    traced = {'failure': 'synthetic failure', 'stopped': stopped, 'changed_inputs_rule': 'dependent_claims',
              'changed_inputs_traced': True}
    run_dashboard(tmp_path, {}, f"""
const traced={json.dumps(traced)};
assert.match(stoppedText(traced), /Claims bound to those sources were withheld\\. Only claims audit round 0 passed/);
assert.match(stoppedText({{...traced, changed_inputs_traced: false}}), /Every claim was withheld/);
const legacy={{...traced}}; delete legacy.changed_inputs_rule;
assert.match(stoppedText(legacy), /Every claim was withheld/);
""")
    assert corrections.stopped_text(traced) == ('Verification stopped: synthetic failure. Correction round 1 did not finish. '
        'Protected inputs changed (texts/W2.txt). The writer is unverified. Claims bound to those sources were withheld. '
        'Only claims audit round 0 passed, unchanged since, stay active; every other claim was withheld. Working sources are kept.')


def test_a_payload_bound_under_the_old_rule_still_withholds_every_claim_and_verifies(tmp_path):
    raw, _ = two_sources(tmp_path)
    break_record(tmp_path, raw, 'result_undeclared_reference')
    payload = engine.bind_payload(tmp_path)
    mechanical = payload['mechanical_audit']
    mechanical['claim_blocking_issues'] = [i for i in mechanical['issues'] if i.startswith('Result field uses undeclared')]
    mechanical['claim_issues'] = {}
    mechanical.pop('study_result_issues')
    final = corrections.finalize(payload, audit_validation.bind(payload, audit_for(payload)), [])
    assert not final['claims']
    assert {row['reason'] for row in final['withheld_claims']} == {
        'Source binding checks failed: Result field uses undeclared reference: R1.value'}
    corrections.verify_final(final)
    final['claims'] = [payload['claims'][0]]
    with pytest.raises(ValueError, match='Active claim lacks a current supported audit: C1'):
        corrections.verify_final(final)


def test_verification_refuses_a_changed_inputs_record_altered_after_finalizing(tmp_path):
    two_sources(tmp_path)
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, source_audit(payload))
    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': ['texts/W2.txt']}
    final = corrections.finalize(payload, audit, [], failure='synthetic failure', stopped=stopped)
    corrections.verify_final(final)
    touched = next(row['claim'] for row in final['withheld_claims'] if row['claim']['id'] == 'C4')

    kept = deepcopy(final)
    kept['claims'].append(audit_validation.projected_claim(touched, {}))
    with pytest.raises(ValueError, match='Active output keeps a claim bound to protected inputs'):
        corrections.verify_final(kept)
    flipped = deepcopy(final)
    flipped['verification']['changed_inputs_traced'] = False
    with pytest.raises(ValueError, match='changed-inputs trace differs'):
        corrections.verify_final(flipped)
    relabelled = deepcopy(final)
    for key in ('changed_inputs_rule', 'changed_inputs_traced'):
        relabelled['verification'].pop(key)
    with pytest.raises(ValueError, match='Active output keeps a claim bound to protected inputs'):
        corrections.verify_final(relabelled)
    unknown = deepcopy(final)
    unknown['verification']['changed_inputs_rule'] = 'every_claim'
    with pytest.raises(ValueError, match='changed-inputs rule differs'):
        corrections.verify_final(unknown)

    clean = corrections.finalize(payload, audit, [])
    corrections.verify_final(clean)
    clean['verification'].update(changed_inputs_rule='dependent_claims', changed_inputs_traced=True)
    with pytest.raises(ValueError, match='changed-inputs rule differs'):
        corrections.verify_final(clean)


def test_a_supporting_check_that_inspected_a_changed_source_withholds_its_claim(tmp_path):
    two_sources(tmp_path)
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, audit_for(payload))
    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': ['texts/W1.txt']}
    final = corrections.finalize(payload, audit, [], failure='synthetic failure', stopped=stopped)
    assert not final['claims']
    assert final['verification']['changed_inputs_traced'] is True
    premise = [{'checks': [{'claim_id': 'C4', 'passage_ids': ['W1-p0001']}]}]
    found = corrections.changed_records(payload, ['texts/W1.txt'], audit_validation.bind(payload, source_audit(payload)), premise)
    assert found['claims'] == {'C1', 'C2', 'C3', 'C4'}
    found = corrections.changed_records(payload, ['texts/W1.txt'], audit_validation.bind(payload, source_audit(payload)))
    assert found['claims'] == {'C1', 'C2', 'C3'}


@pytest.mark.parametrize('record', ['coupling', 'gap', 'result'])
def test_records_read_from_a_changed_source_leave_the_active_output(tmp_path, record):
    raw, _ = two_sources(tmp_path)
    if record == 'coupling':
        raw['claim_links'] = [link('coupling', evidence_ids=['E4'])]
    elif record == 'gap':
        raw['gaps'][0].update(claim_ids=['C1'], evidence_ids=['E4'])
    else:
        raw['study_results'].append({'id': 'R2', 'reference_ids': ['W2'], 'result_type': 'measured',
                                     'fields': {'value': {'text': 'Other value', 'passage_ids': ['W2-p0001']}}})
    engine.write(tmp_path / 'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    assert payload['mechanical_audit']['pass']
    audit = audit_validation.bind(payload, source_audit(payload))
    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': ['texts/W2.txt']}
    final = corrections.finalize(payload, audit, [], failure='synthetic failure', stopped=stopped)
    corrections.verify_final(final)
    with (tmp_path / 'texts/W2.txt').open('a', encoding='utf-8') as source:
        source.write(' Rewritten by the stopped session.')
    engine.write(tmp_path / 'payload.json', final)
    research_bundle.seal(tmp_path)
    assert len(bundle_connectors.resolvent(tmp_path)['claims']) == 3
    assert {claim['id'] for claim in final['claims']} == {'C1', 'C2', 'C3'}
    assert 'E4' not in {e['id'] for e in final['evidence']}
    assert 'E4' in {e['id'] for e in final['withheld_evidence']}
    assert all(passage['reference_id'] == 'W1' for e in final['evidence'] for passage in e['verbatims'])
    assert all(passage['reference_id'] == 'W1' for r in final['study_results']
               for field in r['fields'].values() for passage in field.get('verbatims', []))
    if record == 'coupling':
        assert final['claim_links'] == []
        assert final['verification']['claim_graph']['dropped_links'][0]['withheld_evidence_ids'] == ['E4']
    elif record == 'gap':
        gap = final['gaps'][0]
        assert (gap['evidence_ids'], gap['withheld_evidence_ids']) == ([], ['E4'])
    else:
        assert 'R2' in {r['id'] for r in final['withheld_study_results']}
        kept = deepcopy(final)
        kept['study_results'].append(next(r for r in payload['study_results'] if r['id'] == 'R2'))
        with pytest.raises(ValueError, match='bound to protected inputs changed'):
            corrections.verify_final(kept)
    kept = deepcopy(final)
    kept['evidence'].append(next(e for e in payload['evidence'] if e['id'] == 'E4'))
    with pytest.raises(ValueError, match='bound to protected inputs changed'):
        corrections.verify_final(kept)


def test_an_untraced_change_leaves_every_source_record_out_of_the_active_output(tmp_path):
    raw, _ = two_sources(tmp_path)
    raw['claim_links'] = [link('coupling', evidence_ids=['E4'])]
    engine.write(tmp_path / 'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    audit = audit_validation.bind(payload, source_audit(payload))
    stopped = {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0, 'changed_inputs': ['selection.json']}
    final = corrections.finalize(payload, audit, [], failure='synthetic failure', stopped=stopped)
    corrections.verify_final(final)
    assert (final['claims'], final['evidence'], final['study_results'], final['claim_links']) == ([], [], [], [])


@pytest.mark.parametrize('order', [('C2', 'C3'), ('C3', 'C2')])
def test_every_link_sharing_an_id_withholds_its_dependent_claim(tmp_path, order):
    raw, _ = two_sources(tmp_path)
    raw['claim_links'] = [link('dependency', to_claim_id=target) for target in order]
    engine.write(tmp_path / 'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    final = corrections.finalize(payload, audit_validation.bind(payload, audit_for(payload)), [])
    withheld = {row['claim']['id']: row['reason'] for row in final['withheld_claims']}
    assert set(withheld) == {'C2', 'C3'}
    assert all('Duplicate claim link ID: L1' in reason for reason in withheld.values())
