import json
from copy import deepcopy
from pathlib import Path

import jsonschema
import pytest
from test_corrections import audit_for, prepared
from test_coverage_evidence_ui import run_dashboard

from canary import (
    audit_validation,
    bundle_connectors,
    correction_runtime,
    corrections,
    coverage_export,
    research_bundle,
)
from canary import coverage_runtime as engine

FINAL = {'C1': ['claim_relationship', 'presentation_terminology'], 'C2': ['missing_scope'],
         'C3': ['wrong_endpoint', 'claim_relationship'],
         'C4': ['claim_relationship'], 'C5': ['claim_relationship']}
LINKS = 'Synthetic objection: the graph omits a data-reuse coupling between paired analysis subsets.'


def research(path):
    """C1 to C5 and D, which records C1 as its premise, on the fixture's one source."""
    _, manifest = prepared(path, rounds=1)
    raw = engine.read(path/'investigation.json')
    base = raw['claims'][0]
    raw['claims'] = [dict(deepcopy(base), id=identifier, text=f'Synthetic attributed source record {identifier}.')
                     for identifier in ('C1', 'C2', 'C3', 'C4', 'C5', 'D')]
    raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'D', 'kind': 'dependency',
        'spec': 'structural:moderate:outward', 'reason': 'D records C1 as a premise.',
        'uncertainty': base['uncertainty'], 'evidence_ids': ['E1']}]
    for kind in ('gaps', 'residue', 'contradictions'):
        for row in raw.get(kind, []):
            row['claim_ids'] = ['C1']
    raw['executive_summary'] = [{'text': 'Synthetic summary of C1 and D.', 'claim_ids': ['C1', 'D']}]
    engine.write(path/'investigation.json', raw)
    payload = engine.bind_payload(path)
    assert payload['mechanical_audit']['pass']
    return payload, manifest


def audit(subject, final):
    """Audit 0 flags only C4; the final audit faults C1 to C5 with the issue types in FINAL."""
    raw = audit_for(subject)
    for check in raw['claim_checks']:
        if final and check['claim_id'] in FINAL:
            check.update(assessment='correction_needed', issue_types=FINAL[check['claim_id']], reason=LINKS)
        elif not final and check['claim_id'] == 'C4':
            check.update(assessment='correction_needed', issue_types=['missing_scope'])
    if final:
        raw['findings'] = [{'id': 'F1', 'severity': 'material', 'description': 'Synthetic material finding on C5.',
                            'claim_ids': ['C5'], 'reference_ids': ['W1'], 'passage_ids': ['W1-p0001']}]
    return raw


def revision(payload):
    raw = {k: deepcopy(payload.get(k, [])) for k in engine.protocol.investigation_schema()['required']}
    for result in raw['study_results']:
        for key in ('study_id', 'compares_randomised_arms', 'outcome', 'outcome_result'):
            result.setdefault(key, None)
        for field in result.get('fields', {}).values():
            if isinstance(field, dict):
                field.pop('verbatims', None)
    raw['evidence'] = [{k: e[k] for k in ('id', 'passage_ids', 'interpretation', 'relation', 'premise_claim_ids')}
                       for e in raw['evidence']]
    next(c for c in raw['claims'] if c['id'] == 'C4')['text'] = 'Revised synthetic attributed source record C4.'
    return {'responses': [{'claim_id': 'C4', 'action': 'revise', 'reason': 'Synthetic source-based response.',
                           'passage_ids': ['W1-p0001'], 'replacement_claim_ids': ['C4']}], 'investigation': raw}


@pytest.fixture
def verified(tmp_path, monkeypatch):
    payload, manifest = research(tmp_path)
    roles = []

    def scientific(workspace, role, model, effort, prompt, shape, **kwargs):
        index = kwargs['round_index']
        roles.append((role, index))
        directory = workspace/'rounds'/f'{index:03d}'
        if role == 'audit':
            data = audit(engine.read(workspace/'audit-input.json'), final=index == 1)
        else:
            data = revision(engine.read(directory/'correction-input.json')['payload'])
        receipt = {'thread_id': f'{role}-{index}', 'model': model, 'reasoning_effort': effort, 'exit_code': 0,
                   'seconds': 1, 'usage': {'available': False}}
        engine.write(directory/(role + '.json'), data)
        engine.write(directory/(role + '-receipt.json'), receipt)
        return data, receipt

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'canary tools', 'synthetic-codex')
    return tmp_path, manifest, final, roles


def test_a_claim_faulted_only_for_its_links_at_the_round_limit_is_served_with_the_finding(verified):
    _, _, final, roles = verified
    assert roles == [('audit', 0), ('correction', 1), ('audit', 1)]
    verification = final['verification']
    assert verification['pending_correction'] == {'round_limit': 1, 'audit_round': 1,
                                                  'claim_ids': ['C1', 'C2', 'C3', 'C4', 'C5']}
    assert [c['id'] for c in final['claims']] == ['C1', 'D']
    assert verification['final_round_rule'] == corrections.FINAL_ROUND_RULE
    assert verification['final_round_findings'] == [{'claim_id': 'C1', 'supported_audit_round': 0,
        'final_audit_round': 1, 'issue_types': FINAL['C1'], 'reason': LINKS}]
    reasons = {r['claim']['id']: r['reason'] for r in final['withheld_claims']}
    assert set(reasons) == {'C2', 'C3', 'C4', 'C5'}
    assert reasons['C5'] == 'Material finding remains: Synthetic material finding on C5.'
    assert reasons['C2'] == reasons['C3'] == reasons['C4'] == LINKS
    assert final['claim_links'] == [link for link in final['verification']['audit_basis']['claim_links']]
    assert final['executive_summary'] == [{'text': 'Synthetic summary of C1 and D.', 'claim_ids': ['C1', 'D']}]
    corrections.verify_final(final)


def test_a_wording_or_number_fault_and_a_claim_changed_in_the_last_round_stay_withheld(verified):
    _, _, final, _ = verified
    withheld = {r['claim']['id']: r for r in final['withheld_claims']}
    assert withheld['C2']['final_check']['issue_types'] == ['missing_scope']
    assert withheld['C3']['final_check']['issue_types'] == ['wrong_endpoint', 'claim_relationship']
    assert withheld['C4']['claim']['text'] == 'Revised synthetic attributed source record C4.'
    assert withheld['C4']['final_check']['issue_types'] == ['claim_relationship']


def test_a_run_finalized_under_the_earlier_rule_replays_with_every_pending_claim_withheld(verified):
    _, _, final, _ = verified
    basis = corrections.audit_basis(final)
    pending = final['verification']['pending_correction']
    earlier = corrections.finalize(basis, final['independent_audit'], final['claim_revisions'], pending=pending,
                                   final_round_rule=None)
    assert [c['id'] for c in earlier['claims']] == []
    assert 'final_round_rule' not in earlier['verification']
    assert {r['claim']['id'] for r in earlier['withheld_claims']} == {'C1', 'C2', 'C3', 'C4', 'C5', 'D'}
    again = corrections.finalize(basis, final['independent_audit'], final['claim_revisions'], pending=pending)
    assert again['claims'] == final['claims'] and again['verification'] == final['verification']
    assert not corrections.finalize(basis, final['independent_audit'], final['claim_revisions'])['claims']


@pytest.mark.parametrize('alteration', ['drop_rule', 'unknown_rule', 'add_withheld', 'change_round', 'drop_pending',
                                        'drop_findings', 'record_failure', 'edit_reason', 'pending_ids',
                                        'pending_round', 'pending_shape', 'pending_limit',
                                        'pending_no_limit'])
def test_the_verifier_rejects_every_altered_final_round_record(verified, alteration):
    _, _, final, _ = verified
    final = deepcopy(final)
    verification = final['verification']
    rows = verification['final_round_findings']
    if alteration == 'drop_rule':
        verification.pop('final_round_rule')
    elif alteration == 'unknown_rule':
        verification['final_round_rule'] = 'every_claim'
    elif alteration == 'add_withheld':
        rows.append(dict(rows[0], claim_id='C2'))
    elif alteration == 'change_round':
        rows[0]['supported_audit_round'] = 1
    elif alteration == 'drop_pending':
        verification.pop('pending_correction')
    elif alteration == 'drop_findings':
        verification['final_round_findings'] = []
    elif alteration == 'record_failure':
        verification['failure'] = 'Synthetic failure'
    elif alteration == 'pending_ids':
        verification['pending_correction']['claim_ids'] = ['C1']
    elif alteration == 'pending_round':
        verification['pending_correction']['audit_round'] = 0
    elif alteration == 'pending_shape':
        verification['pending_correction'] = ['C1']
    elif alteration == 'pending_limit':
        verification['pending_correction']['round_limit'] = 99
    elif alteration == 'pending_no_limit':
        verification['pending_correction'].pop('round_limit')
    else:
        rows[0]['reason'] = 'A different objection.'
    with pytest.raises(ValueError):
        corrections.verify_final(final)


def test_an_earlier_supported_claim_whose_bound_records_changed_is_withheld(verified):
    _, _, final, _ = verified
    basis = corrections.audit_basis(final)
    audit = final['independent_audit']
    flagged = set(corrections.targets(basis, audit))
    served = corrections.final_round_findings(basis, audit, final['claim_revisions'], flagged)
    assert [r['claim_id'] for r in served] == ['C1']
    history = deepcopy(final['claim_revisions'])
    first, earlier = history[0]['payload'], history[1]['audit']
    first['claim_links'][0]['reason'] = 'An earlier reason for the premise.'
    earlier['snapshot_sha256'] = audit_validation.snapshot(first, audit=earlier)
    for check in earlier['claim_checks']:
        claim = next(c for c in first['claims'] if c['id'] == check['claim_id'])
        check['claim_snapshot_sha256'] = audit_validation.claim_hash(first, claim, audit=earlier)
    assert audit_validation.current(first, first['claims'][0], earlier['claim_checks'][0], audit=earlier)
    assert corrections.final_round_findings(basis, audit, history, flagged) == []


def test_a_claim_record_check_against_the_claim_keeps_it_withheld(verified, monkeypatch):
    _, _, final, _ = verified
    basis = corrections.audit_basis(final)
    audit = final['independent_audit']
    flagged = set(corrections.targets(basis, audit))
    monkeypatch.setattr(corrections, 'claim_issues',
                        lambda payload, audit, **kwargs: {'C1': ['Synthetic record check']})
    assert corrections.final_round_findings(basis, audit, final['claim_revisions'], flagged) == []


def test_the_open_finding_reaches_the_answer_the_resolvent_export_and_the_dashboard(verified):
    workspace, manifest, final, _ = verified
    engine.record_verified_result(workspace, final, manifest)
    manifest.update(status='partial', answered=True)
    engine.write(workspace/'run.json', manifest)
    coverage_export.export_bundle(workspace)
    answer = (workspace/'answer.md').read_text()
    assert 'C2, C3, C4, C5 remain withheld with their last findings' in answer
    assert 'C1 is served with the final audit\'s open finding' in answer
    assert ('Served with an open final-round audit finding: C1 (supported in audit round 0, unchanged since; '
            'audit round 1 faulted only its links to other claims): ' + LINKS) in answer
    research_bundle.seal(workspace)
    exported = bundle_connectors.resolvent(workspace)
    schema = json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.validate(exported, schema, format_checker=jsonschema.FormatChecker())
    assert [c['statement'] for c in exported['claims']] == [c['text'] for c in final['claims']]
    limitations = exported['result']['limitations']
    assert any(line.startswith('Served with an open final-round audit finding: C1') and LINKS in line
               for line in limitations)
    assert any('C1 is served with the final audit\'s open finding' in line for line in limitations)
    graph = engine.read(workspace/'answer.json')
    assert graph['verification']['final_round_findings'] == final['verification']['final_round_findings']
    run_dashboard(workspace, graph, r"""
const panel=verificationHtml(graph);
assert.match(panel,/C2, C3, C4, C5 remain withheld with their last findings\./);
assert.match(panel,/C1 is served with the final audit's open finding/);
assert.match(panel,/with the claims served with an open final-round finding/);
const served=graph.claims.find(c=>c.id==='C1'), derived=graph.claims.find(c=>c.id==='D');
assert.match(findingHtml(graph,served),/Open final-round audit finding · served at the round limit\. Audit round 0 supported this claim and it is unchanged since; audit round 1 faulted only its links to other claims: Synthetic objection/);
assert.match(claimRecordHtml(graph,served,''),/data-qa="final-round-finding"/);
assert.doesNotMatch(findingHtml(graph,derived),/final-round/);
graph.verification.final_round_findings.unshift({reason:'No claim ID.'},'C2');
const partial=structuredClone(graph);
partial.verification.final_round_findings=[{claim_id:'C1'}];
assert.match(findingHtml(partial,served),/An earlier audit round supported this claim and it is unchanged since; the final audit faulted only its links to other claims: no reason recorded/);
assert.match(verificationHtml(graph),/\. C1 is served with the final audit's open finding/);
graph.verification.final_round_rule=undefined;
assert.doesNotMatch(findingHtml(graph,served),/final-round/);
""")


def test_a_malformed_recorded_row_is_passed_over_and_a_partial_row_still_renders(verified):
    _, _, final, _ = verified
    verification = deepcopy(final['verification'])
    row = verification['final_round_findings'][0]
    verification['final_round_findings'] = ['C2', {'reason': 'No claim ID.'}, {'claim_id': 'C1'}, row]
    served = corrections.recorded_final_round_findings(verification)
    assert served == [{'claim_id': 'C1'}, row]
    text = corrections.pending_correction_text(verification['pending_correction'], served)
    assert 'C2, C3, C4, C5 remain withheld' in text and 'C1 is served' in text
    assert corrections.final_round_finding_text({'claim_id': 'C1'}) == (
        'Served with an open final-round audit finding: C1 (supported in an earlier audit round, unchanged since; '
        'the final audit faulted only its links to other claims): no reason recorded')


def test_bound_records_read_a_null_reference_list_as_empty(verified):
    _, _, final, _ = verified
    basis = deepcopy(corrections.audit_basis(final))
    for row in basis['evidence']:
        row['reference_ids'] = None
    records = corrections.bound_records(basis)['C1']
    assert records['references'] == [] and records['evidence']


def rebound(final, every=None, earlier=None, final_check=None):
    """The final audit basis and claim revisions after an edit, each audit's hashes bound to its edited payload."""
    basis, history = deepcopy(corrections.audit_basis(final)), deepcopy(final['claim_revisions'])
    payloads = [entry['payload'] for entry in history if entry.get('kind') in ('research', 'correction')]
    for payload in (basis, *payloads) if every else ():
        every(payload)
    if earlier:
        earlier(payloads[0])
    rounds = list(corrections.audited_rounds(history))
    for index, (_, checked, audited) in enumerate(rounds):
        subject = basis if index == len(rounds) - 1 else checked
        audited['snapshot_sha256'] = audit_validation.snapshot(subject, audit=audited)
        for check in audited['claim_checks']:
            claim = next(c for c in subject['claims'] if c['id'] == check['claim_id'])
            check['claim_snapshot_sha256'] = audit_validation.claim_hash(subject, claim, audit=audited)
    audit = rounds[-1][2]
    if final_check:
        final_check(next(c for c in audit['claim_checks'] if c['claim_id'] == 'C1'))
    return basis, audit, history


def served(basis, audit, history):
    rows = corrections.final_round_findings(basis, audit, history, set(corrections.targets(basis, audit)))
    return [r['claim_id'] for r in rows]


def pooled(payload):
    payload['study_results'] = [{'id': 'R1', 'study_id': payload['studies'][0]['id'], 'reference_ids': ['W1'],
                                 'estimate': 0.5}]
    payload['syntheses'] = [{'id': 'Y1', 'claim_ids': ['C1'], 'study_result_ids': ['R1'],
                             'grouping': {'decision': 'combined'}}]


def linked(payload):
    payload['evidence'].append(dict(deepcopy(payload['evidence'][0]), id='E9'))
    payload['claim_links'][0]['evidence_ids'] = ['E9']


def premise(payload):
    payload['claim_links'].append(dict(payload['claim_links'][0], id='L2', from_claim_id='C2', to_claim_id='C1',
                                       reason='C1 records C2 as a premise.'))


@pytest.mark.parametrize('every, earlier', [
    (pooled, lambda p: p['study_results'][0].update(estimate=0.7)),
    (pooled, lambda p: p['syntheses'][0].update(grouping={'decision': 'separate'})),
    (pooled, lambda p: p['studies'][0].update(id_note='An earlier study record.')),
    (linked, lambda p: p['evidence'][-1].update(interpretation='An earlier reading of the dependency evidence.')),
    (premise, lambda p: next(c for c in p['claims'] if c['id'] == 'C2').update(text='An earlier premise C2.'))],
    ids=['pooled_result', 'synthesis', 'study', 'link_evidence', 'premise_claim'])
def test_a_change_to_any_record_the_claim_relies_on_since_its_support_withholds_it(verified, every, earlier):
    _, _, final, _ = verified
    assert served(*rebound(final, every=every)) == ['C1']
    assert served(*rebound(final, every=every, earlier=earlier)) == []


@pytest.mark.parametrize('final_check', [
    lambda c: c.update(independence_evidence_ids=['E1']),
    lambda c: c.update(issue_types=['claim_relationship', 'presentation_citation_metadata']),
    lambda c: c.update(issue_types=['claim_relationship', 'presentation_citation_label'])],
    ids=['independence', 'citation_metadata', 'citation_label'])
def test_a_check_a_supported_claim_would_still_have_to_pass_keeps_it_withheld(verified, final_check):
    _, _, final, _ = verified
    assert served(*rebound(final, final_check=final_check)) == []


def test_a_claim_the_premise_projection_withholds_is_not_recorded_as_served(verified):
    _, _, final, _ = verified
    basis, audit, history = rebound(final, every=premise)
    assert served(basis, audit, history) == ['C1']
    projected = corrections.finalize(basis, audit, history, pending=final['verification']['pending_correction'])
    assert 'C1' not in {c['id'] for c in projected['claims']}
    assert projected['verification']['final_round_findings'] == []
    corrections.verify_final(dict(projected, claim_revisions=history))
    assert 'is served' not in corrections.pending_correction_text(
        projected['verification']['pending_correction'],
        corrections.recorded_final_round_findings(projected['verification']))


@pytest.mark.parametrize('first, limit', [(0, 1), (1, 0)], ids=['fresh_run', 'continued_run'])
def test_the_verifier_reads_the_pending_correction_from_the_round_its_run_continued_from(verified, first, limit):
    _, _, final, _ = verified
    basis, audit = corrections.audit_basis(final), final['independent_audit']
    flagged = list(corrections.targets(basis, audit))
    continued = {'continued_from': {'key': 'K', 'audit_round': first}} if first else {}
    manifest = {'max_correction_rounds': limit, **continued}
    pending = correction_runtime.pending_correction_at_limit(manifest, 1, flagged)
    assert pending == {'round_limit': limit, 'audit_round': 1, 'claim_ids': flagged}
    history = final['claim_revisions']
    assert corrections.pending_matches(pending, basis, audit, history, first)
    assert not corrections.pending_matches(pending, basis, audit, history, 1 - first)
    changed = deepcopy(final)
    changed['verification']['pending_correction'] = pending
    if first:
        changed['verification']['continued_from'] = {'key': 'K', 'audit_round': first}
    corrections.verify_final(changed)


@pytest.mark.parametrize('first', [None, '0', True, 0.0])
def test_a_continued_round_that_is_not_a_whole_number_fails_verification(verified, first):
    _, _, final, _ = verified
    changed = deepcopy(final)
    changed['verification']['continued_from'] = {'key': 'K', 'audit_round': first}
    with pytest.raises(ValueError, match='pending correction differs'):
        corrections.verify_final(changed)


def continue_from(path, monkeypatch, summary=None):
    """A session answering every claim a continuation flags: C4 revised, the others disputed."""
    roles = []

    def scientific(workspace, role, model, effort, prompt, shape, **kwargs):
        index = kwargs['round_index']
        roles.append((role, index))
        directory = workspace/'rounds'/f'{index:03d}'
        if role == 'audit':
            data = audit(engine.read(workspace/'audit-input.json'), final=False)
        else:
            request = engine.read(directory/'correction-input.json')
            data = revision(request['payload'])
            data['responses'] += [{'claim_id': i, 'action': 'dispute', 'reason': 'Synthetic source-based dispute.',
                                   'passage_ids': ['W1-p0001'], 'replacement_claim_ids': []}
                                  for i in request['claim_ids'] if i != 'C4']
            if summary:
                data['investigation']['executive_summary'] = summary
        receipt = {'thread_id': f'{role}-{index}', 'model': model, 'reasoning_effort': effort, 'exit_code': 0,
                   'seconds': 1, 'usage': {'available': False}}
        engine.write(directory/(role + '.json'), data)
        engine.write(directory/(role + '-receipt.json'), receipt)
        return data, receipt

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    return roles


def test_a_continued_run_that_reaches_its_round_limit_records_where_it_continued_from_and_verifies(
        verified, monkeypatch):
    path, manifest, final, _ = verified
    roles = continue_from(path, monkeypatch)
    subject = engine.read(path/'rounds'/'001'/'subject.json')
    continued = dict(manifest, continued_from={'key': 'K', 'audit_round': 1}, max_correction_rounds=1)
    result = correction_runtime.verify(path, subject, continued, 'canary tools', 'synthetic-codex', checkpoint=final)
    assert roles == [('correction', 2), ('audit', 2)]
    verification = result['verification']
    assert verification['continued_from'] == {'key': 'K', 'audit_round': 1}
    assert verification['pending_correction'] == {'round_limit': 1, 'audit_round': 2, 'claim_ids': ['C4']}
    corrections.verify_final(result)
    unrecorded = deepcopy(result)
    del unrecorded['verification']['continued_from']
    with pytest.raises(ValueError, match='pending correction differs'):
        corrections.verify_final(unrecorded)


def test_a_continuation_keeps_the_summary_the_researcher_wrote_for_a_claim_served_at_the_checkpoint(
        verified, monkeypatch):
    path, manifest, final, _ = verified
    assert final['executive_summary'] == [{'text': 'Synthetic summary of C1 and D.', 'claim_ids': ['C1', 'D']}]
    replaced = [{'text': 'Replaced synthetic summary of C1 and D.', 'claim_ids': ['C1', 'D']}]
    continue_from(path, monkeypatch, summary=replaced)
    subject = engine.read(path/'rounds'/'001'/'subject.json')
    continued = dict(manifest, continued_from={'key': 'K', 'audit_round': 1}, max_correction_rounds=1)
    result = correction_runtime.verify(path, subject, continued, 'canary tools', 'synthetic-codex', checkpoint=final)
    assert result['executive_summary'] == replaced
    correction = next(r for r in result['claim_revisions'] if r['round'] == 2)
    assert 'summary_carryover' not in correction
    history, checkpoint = final['claim_revisions'], engine.read(path/'rounds'/'001'/'subject.json')
    proposed = dict(checkpoint, executive_summary=replaced)
    kept, _ = corrections.carry_checkpoint_summary(proposed, history, 1, served=[c['id'] for c in final['claims']])
    restored, carryover = corrections.carry_checkpoint_summary(proposed, history, 1)
    assert kept['executive_summary'] == replaced
    assert restored['executive_summary'] == [*replaced, *final['executive_summary']] and carryover['added']


def unrelated(payload):
    study = payload['studies'][0]['id']
    payload['study_results'] = [{'id': i, 'study_id': study, 'reference_ids': ['W1'], 'estimate': 0.5}
                                for i in ('R1', 'R2')]
    next(c for c in payload['claims'] if c['id'] == 'C1')['study_result_ids'] = ['R1']
    payload['syntheses'] = [{'id': 'Y2', 'claim_ids': ['C4'], 'study_result_ids': ['R1', 'R2'],
                             'grouping': {'decision': 'combined'}}]


@pytest.mark.parametrize('result, expected', [('R2', ['C1']), ('R1', [])], ids=['other_result', 'own_result'])
def test_a_synthesis_that_does_not_list_the_claim_is_not_a_record_it_relies_on(verified, result, expected):
    _, _, final, _ = verified

    def earlier(payload):
        next(r for r in payload['study_results'] if r['id'] == result).update(estimate=0.7)
    assert served(*rebound(final, every=unrelated)) == ['C1']
    assert served(*rebound(final, every=unrelated, earlier=earlier)) == expected


def families(payload):
    payload['evidence'] += [dict(deepcopy(payload['evidence'][0]), id=i) for i in ('E2', 'E3')]
    for row in payload['evidence']:
        row.update(relation='supports', premise_claim_ids=[])
    next(c for c in payload['claims'] if c['id'] == 'C1')['evidence_ids'] = ['E1', 'E2', 'E3']


@pytest.mark.parametrize('supported, expected', [(['E1', 'E2'], ['C1']), (['E1', 'E3'], [])],
                         ids=['two_families_each', 'one_family_earlier'])
def test_each_audit_s_independence_requirement_is_judged_on_its_own(verified, supported, expected):
    _, _, final, _ = verified
    basis, audit, history = rebound(final, every=families,
                                    final_check=lambda c: c.update(independence_evidence_ids=['E3', 'E2']))
    earlier = next(a for _, _, a in corrections.audited_rounds(history) if a is not audit)
    next(c for c in earlier['claim_checks'] if c['claim_id'] == 'C1')['independence_evidence_ids'] = supported
    base = audit['evidence_checks'][0]
    audit['evidence_checks'] = [dict(base, evidence_id=i, assessment='independent', study_family_ids=[family])
                                for i, family in (('E1', 'A'), ('E2', 'B'), ('E3', 'A'))]
    assert served(basis, audit, history) == expected


@pytest.mark.parametrize('field, value', [('audit_round', True), ('audit_round', 1.0), ('round_limit', True),
                                          ('supported_audit_round', 0.0), ('final_audit_round', True)])
def test_a_recorded_round_of_another_json_type_fails_verification(verified, field, value):
    _, _, final, _ = verified
    changed = deepcopy(final)
    verification = changed['verification']
    (verification['pending_correction'] if field in ('audit_round', 'round_limit')
     else verification['final_round_findings'][0])[field] = value
    with pytest.raises(ValueError, match='differ'):
        corrections.verify_final(changed)


def test_the_summary_carry_reads_the_claims_the_checkpoint_served_as_recorded(verified):
    _, _, final, _ = verified
    history, checkpoint = final['claim_revisions'], final['claim_revisions'][2]['payload']
    replaced = [{'text': 'Replaced synthetic summary of D.', 'claim_ids': ['D']}]
    proposed = dict(checkpoint, executive_summary=replaced)
    kept, carryover = corrections.carry_checkpoint_summary(proposed, history, 1, served=['C1', 'D'])
    assert kept['executive_summary'] == replaced and not carryover
    restored, _ = corrections.carry_checkpoint_summary(proposed, history, 1, served=['D'])
    assert restored['executive_summary'] == [*replaced, *final['executive_summary']]
