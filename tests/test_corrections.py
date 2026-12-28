"""Native correction component acceptance on synthetic, locally saved source bytes."""
from copy import deepcopy
import hashlib
import json
import threading
from pathlib import Path

import jsonschema
import pytest

from canary import (api_contract, audit_validation, compact_bundle, correction_runtime, corrections,
    coverage_export, coverage_runtime as engine, mcp_server, research_bundle, research_spec)
from test_research_bundle import seed, api
from test_audit_validation import review
from test_coverage_evidence_ui import run_dashboard


def researched(path: Path, *, study_ledger: bool = False, text: str | None = None) -> None:
    """The committed outputs of a synthetic research session on saved fixture bytes."""
    payload = seed(path) if text is None else seed(path, text)
    raw = json.loads((path/'investigation.json').read_text())
    raw['claims'][0]['kind'] = 'source_record'
    raw.update(claim_links=[], studies=[], syntheses=[])
    if study_ledger:
        study = legacy_study()
        study['reports'][0].update(kind='primary', passage_ids=['W1-p0001'])
        raw['studies'].append(study)
    for evidence in raw['evidence']: evidence['premise_claim_ids'] = []
    engine.write(path/'investigation.json', raw)
    (path/'download-receipts').mkdir()
    engine.write(path/'download-receipts/W1.json', {'reference': payload['references'][0]})
    engine.write(path/'selection.json', {'selected_for_review_ids': ['W1']})
    engine.write(path/'reviewed-papers.json', [{'work_id': 'W1', 'eligibility': 'core',
        'passage_ids_read': ['W1-p0001'], 'investigated_sections': ['synthetic methods'],
        'substantive_review_note': 'Synthetic fixture only.', **({'related_study_ids': ['S1']} if study_ledger else {})}])


def prepared(path: Path, rounds: int = 3, *, text: str | None = None) -> tuple[dict, dict]:
    """Return the bound research payload and run settings before the first audit."""
    research_bundle.initialize(path, research_spec.compile_mapping({'question': 'Synthetic fixture question?',
        'retrieval': {'target_papers': 1}, 'audit': {'max_correction_rounds': rounds}}))
    researched(path, study_ledger=True, text=text)
    run = engine.read(path/'run.json');run.update(minimum_papers=1,max_correction_rounds=rounds,verification_version=1)
    engine.write(path/'run.json', run)
    payload = engine.bind_payload(path)
    assert payload['mechanical_audit']['pass']
    return payload, run


def response(payload, action='revise', split=False):
    raw = {k: deepcopy(payload.get(k, [])) for k in engine.protocol.investigation_schema()['required']}
    for result in raw['study_results']:
        for key in ('study_id', 'compares_randomised_arms', 'outcome', 'outcome_result'):
            result.setdefault(key, None)
        for field in result.get('fields', {}).values():
            if isinstance(field, dict): field.pop('verbatims', None)
    raw['evidence'] = [{k:e[k] for k in ('id','passage_ids','interpretation','relation','premise_claim_ids')} for e in raw['evidence']]
    record = {'claim_id': 'C1', 'action': action, 'reason': 'Synthetic source-based response.',
        'passage_ids': ['W1-p0001'], 'replacement_claim_ids': []}
    if action == 'revise':
        raw['claims'][0]['text'] = 'Revised synthetic attributed source record.'
        record['replacement_claim_ids'] = ['C1']
        if split:
            raw['claims'].append(dict(deepcopy(raw['claims'][0]), id='C2', text='Second split synthetic proposition.'))
            record['replacement_claim_ids'].append('C2')
    elif action == 'withdraw':
        raw['claims'] = []; raw['executive_summary'] = []
        for kind in ('gaps', 'residue', 'contradictions'):
            for r in raw[kind]: r['claim_ids'] = []
    return {'responses': [record], 'investigation': raw}


def audit_for(payload, assessment='supported'):
    raw = review()
    raw['claim_checks'] = [dict(deepcopy(raw['claim_checks'][0]), claim_id=c['id'], assessment=assessment,
        issue_types=['missing_scope'] if assessment=='correction_needed' else []) for c in payload['claims']]
    return raw


@pytest.mark.parametrize('action', ['revise', 'withdraw', 'dispute'])
def test_revision_withdrawal_and_dispute_are_explicit_and_typed(tmp_path, action):
    payload, _ = prepared(tmp_path)
    check = audit_validation.bind(payload, audit_for(payload, 'correction_needed'))
    proposed, withdrawn = corrections.apply(payload, check, response(payload, action))
    jsonschema.validate(response(payload, action), api_contract.schemas()['CorrectionResponse'])
    assert bool(withdrawn) == (action == 'withdraw')
    if action == 'dispute': assert proposed['claims'] == payload['claims']


@pytest.mark.parametrize('fault', ['missing_response', 'unknown_response', 'changed_unanswered', 'new_without_parent', 'invalid_passage'])
def test_invalid_corrections_cannot_silently_replace_a_claim(tmp_path, fault):
    payload, _ = prepared(tmp_path)
    check = audit_validation.bind(payload, audit_for(payload, 'correction_needed'))
    data = response(payload)
    if fault == 'missing_response': data['responses'] = []
    elif fault == 'unknown_response': data['responses'][0]['claim_id'] = 'missing'
    elif fault == 'changed_unanswered':
        payload['claims'].append(dict(deepcopy(payload['claims'][0]), id='C2'))
        data['investigation']['claims'].append(dict(deepcopy(payload['claims'][1]), text='Unexplained rewrite.'))
    elif fault == 'new_without_parent': data['investigation']['claims'].append(dict(deepcopy(payload['claims'][0]), id='C2'))
    else: data['responses'][0]['passage_ids'] = ['missing']
    with pytest.raises(ValueError): corrections.apply(payload, check, data)


def test_split_lineage_preserves_original_and_requires_each_child_to_be_rechecked(tmp_path):
    payload, _ = prepared(tmp_path)
    check = audit_validation.bind(payload, audit_for(payload, 'correction_needed'))
    proposed, _ = corrections.apply(payload, check, response(payload, split=True))
    updated = engine.bind_payload(tmp_path, investigation=proposed)
    old_final = corrections.finalize(updated, check, [])
    assert not old_final['claims'] and len(old_final['withheld_claims']) == 2
    new_check = audit_validation.bind(updated, audit_for(updated))
    final = corrections.finalize(updated, new_check, [])
    assert len(final['claims']) == 2
    assert audit_validation.snapshot(corrections.audit_basis(final)) == new_check['snapshot_sha256']


@pytest.mark.parametrize('action', ['revise', 'withdraw', 'dispute'])
def test_correction_loop_keeps_original_rounds_and_finishes_with_supported_only_claims(tmp_path, monkeypatch, action):
    payload, manifest = prepared(tmp_path, rounds=1)
    original = (tmp_path/'investigation.json').read_bytes()
    requests = []
    def scientific(workspace, role, model, effort, prompt, shape, **kwargs):
        index = kwargs['round_index']; requests.append((role,index,prompt))
        directory = workspace/'rounds'/f'{index:03d}'
        if role == 'audit':
            subject = engine.read(workspace/'audit-input.json')
            data = audit_for(subject, 'correction_needed' if index==0 or action=='dispute' else 'supported')
        else: data = response(engine.read(directory/'correction-input.json')['payload'], action)
        receipt = {'thread_id': 'writer' if role=='correction' else 'audit-'+str(index),
            'model':model,'reasoning_effort':effort,'exit_code':0,'seconds':1,'usage':{'available':False}}
        engine.write(directory/(role+'.json'), data)
        engine.write(directory/(role+'-receipt.json'), receipt)
        return data, receipt
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    result = correction_runtime.verify(tmp_path,payload,manifest,'canary tools','synthetic-codex')
    assert (tmp_path/'investigation.json').read_bytes() == original
    assert (tmp_path/'rounds/000/investigation.json').read_bytes() == original
    assert len([h for h in result['claim_revisions'] if h['kind']=='audit']) == 2
    assert result['verification']['correction_rounds'] == 1
    if action == 'revise': assert result['claims'][0]['text'].startswith('Revised') and not result['withheld_claims']
    else: assert not result['claims'] and len(result['withheld_claims']) == 1
    assert 'Synthetic source-based response.' not in requests[-1][2]  # Worker prompt explicitly forbids its inspection below.
    assert 'Never inspect correction-input.json, correction responses or reasoning, researcher transcripts' in requests[-1][2]
    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    assert graph['claims'] == [] if action!='revise' else graph['source_checks'][0]['assessment']=='supported'
    run_dashboard(tmp_path, graph, """
assert.match(verificationHtml(graph),/correction rounds/);
assert.match(claimHistoryHtml(graph,'C1'),/Original finding/);
if(graph.withheld_claims.length) {
 assert.match(withheldClaimsHtml(graph),/excluded from active claims/);
 assert.equal(qaGraph({answer:graph}),graph);
}
""")


def test_zero_rounds_withholds_uncleared_claims_and_unbound_summary(tmp_path, monkeypatch):
    payload, manifest = prepared(tmp_path, rounds=0)
    monkeypatch.setattr(engine, 'scientific_session', lambda *a,**k:(audit_for(payload,'unresolved'),{}))
    result = correction_runtime.verify(tmp_path,payload,manifest,'tools','synthetic')
    assert not result['claims'] and not result['executive_summary']
    assert result['verification']['withheld_share'] == 1
    assert all(not r['claim_ids'] for r in result['gaps'])
    assert result['gaps'][0]['withheld_claim_ids'] == ['C1']


@pytest.mark.parametrize('failure', ['correction_error','changed_original','cancelled'])
def test_interruption_or_protected_input_change_cannot_leave_a_claim_active(tmp_path, monkeypatch, failure):
    payload, manifest = prepared(tmp_path, rounds=1)
    original = (tmp_path/'investigation.json').read_bytes()
    def scientific(workspace, role, *args, **kwargs):
        if role == 'audit': return audit_for(payload,'correction_needed'),{}
        if failure == 'changed_original':
            (workspace/'investigation.json').write_text('{}')
            return response(payload),{}
        if failure == 'cancelled': raise engine.RunCancelled('Synthetic cancellation')
        raise RuntimeError('Synthetic correction failure')
    monkeypatch.setattr(engine,'scientific_session',scientific)
    if failure == 'cancelled':
        with pytest.raises(engine.RunCancelled): correction_runtime.verify(tmp_path,payload,manifest,'tools','synthetic')
        result = engine.read(tmp_path/'payload.json')
    else: result = correction_runtime.verify(tmp_path,payload,manifest,'tools','synthetic')
    assert result['verification']['failure']
    failed=[r for r in result['claim_revisions'] if r.get('failure')]
    assert len(failed)==1 and failed[0]['kind']=='correction' and failed[0]['round']==1
    assert failed[0]['status']==('cancelled' if failure=='cancelled' else 'failed')
    assert not result['claims']
    assert (tmp_path/'investigation.json').read_bytes() == original


def two_claims(path, rounds=1):
    """Research with C1 for the audit to flag and C2 for it to pass, and that audit."""
    _, manifest = prepared(path, rounds=rounds)
    raw = engine.read(path/'investigation.json')
    raw['claims'].append(dict(deepcopy(raw['claims'][0]), id='C2', text='A second synthetic attributed source record.'))
    engine.write(path/'investigation.json', raw)
    payload = engine.bind_payload(path)
    audit = audit_for(payload)
    audit['claim_checks'][0].update(assessment='correction_needed', issue_types=['missing_scope'])
    return payload, manifest, audit


def premise_failure_fixture(workspace):
    _, manifest, _ = two_claims(workspace, rounds=0)
    raw = engine.read(workspace/'investigation.json')
    raw['claims'].append(dict(raw['claims'][1], id='C3', text='A separately supported claim.'))
    raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'C2', 'kind': 'dependency',
        'spec': 'structural:moderate:outward', 'reason': 'C2 records C1 as a premise.',
        'uncertainty': raw['claims'][0]['uncertainty'], 'evidence_ids': ['E1']}]
    engine.write(workspace/'investigation.json', raw)
    payload = engine.bind_payload(workspace)
    audit = audit_for(payload)
    audit['claim_checks'][0].update(assessment='correction_needed', issue_types=['missing_scope'])
    check = {'claim_id': 'C2', 'excluded_premise_ids': ['C1'], 'assessment': 'supported',
             'reason': 'The original source directly supports C2.', 'passage_ids': ['W1-p0001']}
    return manifest, payload, audit, {'checks': [check]}


def test_premise_audit_input_changes_restore_and_export_pre_audit_claims(tmp_path, monkeypatch):
    manifest, payload, audit, judgment = premise_failure_fixture(tmp_path)
    selection = tmp_path/'selection.json'
    source = tmp_path/'texts/W1.txt'
    saved = {path: path.read_bytes() for path in (selection, source)}

    def scientific(workspace, role, *args, round_index, **kwargs):
        if round_index == 0:
            return audit, {}
        selection.write_text('{}')
        source.unlink()
        return judgment, {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    result = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert {path: path.read_bytes() for path in saved} == saved
    stopped = result['verification']['stopped']
    assert stopped['inputs_restored'] and stopped['changed_inputs'] == ['selection.json', 'texts/W1.txt']
    assert 'premise_audits' not in result['verification']
    engine.record_verified_result(tmp_path, result, manifest)
    engine.write(tmp_path/'run.json', manifest)
    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    assert [claim['id'] for claim in graph['claims']] == ['C3']
    dependent = next(r for r in graph['withheld_claims'] if r['claim']['id'] == 'C2')
    assert 'Premise audit discarded because protected scientific inputs changed' in dependent['reason']
    assert 'selection.json' in dependent['reason'] and 'texts/W1.txt' in dependent['reason']


@pytest.mark.parametrize('withheld_premise', [True, False])
def test_premise_audit_keeps_only_dependents_supported_without_missing_premises(api, tmp_path, monkeypatch, capsys,
                                                                               withheld_premise):
    from canary import bundle_connectors, cli, runs
    workspace = tmp_path/'premise-claims'
    workspace.mkdir()
    _, manifest = prepared(workspace, rounds=0)
    raw = engine.read(workspace/'investigation.json')
    premise, = raw['claims']
    first_evidence, = raw['evidence']
    for identifier, statement, source, premises in [
        ('D1', 'A directly supported synthetic claim.', 'E2', ['C1']),
        ('D2', 'A synthetic claim that needs the premise.', 'E3', ['C1']),
        ('D3', 'A synthetic claim that rests on D1.', 'E4', ['D1']),
        ('D4', 'A directly supported claim linked to D2.', 'E5', ['D2']),
    ]:
        raw['claims'].append(dict(premise, id=identifier, text=statement, evidence_ids=[source]))
        raw['evidence'].append(dict(first_evidence, id=source, premise_claim_ids=premises))
    summary = {'text': 'A summary of the directly supported claim and the claim that relies on it.', 'claim_ids': ['D1', 'D3']}
    raw['executive_summary'] = [summary, {'text': 'Summary of D2.', 'claim_ids': ['D2']}]
    raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'D1', 'kind': 'dependency',
        'spec': 'structural:moderate:outward', 'reason': 'C1 is the recorded premise of D1.',
        'uncertainty': premise['uncertainty'], 'evidence_ids': ['E2']}]
    engine.write(workspace/'investigation.json', raw)
    subject = engine.bind_payload(workspace)
    source_audit = audit_for(subject)
    source_audit['evidence_checks'] = [dict(source_audit['evidence_checks'][0], evidence_id=e['id']) for e in raw['evidence']]
    if withheld_premise:
        source_audit['claim_checks'][0].update(assessment='correction_needed', issue_types=['missing_scope'])
    requests = []

    def scientific(path, role, model, effort, prompt, shape, *, round_index, **kwargs):
        requests.append(round_index)
        assert role == 'audit'
        if round_index == 0:
            return source_audit, {}
        request = engine.read(path/'rounds'/f'{round_index:03d}'/'premise-audit-input.json')
        assert request['excluded_premises'] == ({'D1': ['C1'], 'D2': ['C1']} if round_index == 1 else {'D4': ['D2']})
        checks = [dict(claim_id=identifier, excluded_premise_ids=missing,
            assessment='needs_premise' if identifier == 'D2' else 'supported',
            reason='The comparison needs the premise.' if identifier == 'D2' else 'The source directly establishes the statement.',
            passage_ids=['W1-p0001']) for identifier, missing in request['excluded_premises'].items()]
        jsonschema.validate({'checks': checks}, shape)
        return {'checks': [None, *checks]}, {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(workspace, subject, manifest, 'tools', 'synthetic')
    if not withheld_premise:
        assert requests == [0]
        assert 'premise_audits' not in final['verification']
        assert final['claims'] == subject['claims']
        assert final['evidence'] == subject['evidence']
        return
    assert requests == [0, 1, 2]
    assert [c['id'] for c in final['claims']] == ['D1', 'D3', 'D4']
    assert final['executive_summary'] == [summary]
    assert [(e['id'], e['premise_claim_ids']) for e in final['evidence']] == [('E2', []), ('E4', ['D1']), ('E5', [])]
    assert 'judged the claim to need premise claims C1. The comparison needs the premise.' in final['withheld_claims'][1]['reason']
    dropped = final['verification']['claim_graph']['dropped_links']
    assert dropped[0]['link_id'] == 'L1' and dropped[0]['excluded_premise_evidence_ids'] == ['E2']
    assert 'judged the claim to stand without premise claims C1' in dropped[0]['reason']
    replay = deepcopy(final)
    replay['verification']['premise_audits'][0]['checks'][0]['excluded_premise_ids'] = ['D2']
    with pytest.raises(ValueError):
        corrections.verify_final(replay)
    engine.record_verified_result(workspace, final, manifest)
    engine.write(workspace/'run.json', manifest)
    coverage_export.export_bundle(workspace)
    research_bundle.seal(workspace)
    server, client, _ = api
    runs.register_start('premise-claims', 'Synthetic premise review', '', kind='question', bundle=str(workspace),
                        status='done', path=server.RequestHandlerClass.supervisor.registry)
    route = '/api/runs/premise-claims'
    research = client.get(route+'/research').raise_for_status().json()
    graph = research['research']['answer']
    jsonschema.validate(graph['verification'], api_contract.schemas()['VerificationSummary'])
    assert cli.main(['bundle', 'premise-claims', '--port', str(server.server_port)]) == 0
    assert json.loads(capsys.readouterr().out)['research']['answer']['verification']['claim_graph'] == graph['verification']['claim_graph']
    contract = client.get('/openapi.json').raise_for_status().json()
    jsonschema.validate(research, mcp_server.tool_catalog(contract)['canary_research']['tool'].outputSchema)
    markdown = client.get(route+'/bundle/artifacts/answer.md').raise_for_status().text
    assert dropped[0]['reason'] in markdown and 'The comparison needs the premise.' in markdown
    run_dashboard(tmp_path, graph, """
assert.match(claimLinksHtml(graph,'D1'), /judged the claim to stand without premise claims C1/);
assert.match(claimLinksHtml(graph,'D1'), /Premise removed from evidence · E2/);
assert.match(withheldClaimsHtml(graph), /The comparison needs the premise/);
assert.match(evidenceIndependenceHtml(graph), /Original evidence premises excluded · C1[.] Export independence requires a separate premise-free basis/);
""")
    connector = next(iter(bundle_connectors.EXPORTERS))
    exported = client.get(f'{route}/exports/{connector}', params={'representation': 'expanded'}).raise_for_status().json()
    mapping = exported['method_metadata']['id_map']
    assert set(mapping['claims']) == {'D1', 'D3', 'D4'}
    assert len(exported['connectors']) == 1
    assert (exported['connectors'][0]['from'], exported['connectors'][0]['to']) == (mapping['claims']['D3'], mapping['claims']['D1'])
    evidence = {e['id']: e for e in exported['evidence']}
    assert evidence[mapping['evidence']['E2']]['premise_claim_ids'] == []
    assert evidence[mapping['evidence']['E2']]['independent'] is False
    assert any('Original evidence premises excluded: C1' in note for note in evidence[mapping['evidence']['E2']]['limitations'])
    assert exported['method_metadata']['verification']['claim_graph']['dropped_links'] == dropped


def test_failed_continuation_audit_keeps_the_last_bound_subset(tmp_path, monkeypatch):
    subject, manifest, flagged = two_claims(tmp_path)
    def reach_checkpoint(workspace, role, *args, **kwargs):
        return (flagged if role == 'audit' else response(subject, 'dispute')), {}
    monkeypatch.setattr(engine, 'scientific_session', reach_checkpoint)
    checkpoint = correction_runtime.verify(tmp_path, subject, manifest, 'tools', 'synthetic')
    assert checkpoint['verification']['pending_correction']['claim_ids'] == ['C1']
    manifest['continued_from'] = {'key': 'synthetic-original', 'audit_round': 1}

    def failed_audit(workspace, role, *args, **kwargs):
        if role == 'audit':
            raise RuntimeError('Synthetic audit exited before binding')
        return response(subject), {}
    monkeypatch.setattr(engine, 'scientific_session', failed_audit)
    audited_subject = engine.read(tmp_path/'rounds/001/subject.json')
    result = correction_runtime.verify(tmp_path, audited_subject, manifest, 'tools', 'synthetic', checkpoint=checkpoint)
    assert [c['id'] for c in result['claims']] == ['C2']
    [withheld] = result['withheld_claims']
    assert withheld['claim'] == subject['claims'][0]
    assert 'Synthetic audit exited before binding' in withheld['reason']
    assert result['verification']['stopped']['audit_round'] == 1
    assert result['claim_revisions'][-2]['payload']['claims'][0]['text'] != withheld['claim']['text']


def test_audit_routes_an_unrecorded_premise_to_correction(tmp_path, monkeypatch):
    payload, manifest, audit = two_claims(tmp_path)
    protocol = engine.protocol
    for continuation in (False, True):
        prompt = protocol.research_prompt('What did the sources establish?', 'tools',
            research_state=continuation, continue_research=continuation)
        assert 'Record every source-justified relationship' in prompt
    assert 'Check for omitted relationships even when both arrays are empty' in protocol.audit_prompt('Question?', 'tools')

    raw = engine.read(tmp_path/'investigation.json')
    raw['evidence'].append(dict(deepcopy(raw['evidence'][0]), id='E2'))
    raw['claims'][1]['evidence_ids'] = ['E2']
    engine.write(tmp_path/'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    reason = 'C1 relies on C2, but E1 does not identify that premise.'
    audit['claim_checks'][0].update(assessment='supported', issue_types=['claim_relationship'], reason=reason)
    audit['evidence_checks'].append(dict(audit['evidence_checks'][0], evidence_id='E2'))
    correction = response(payload)
    correction['investigation']['evidence'][0]['premise_claim_ids'] = ['C2']

    def scientific(workspace, role, *args, round_index, **kwargs):
        if role == 'correction':
            pending = engine.read(workspace/'rounds/001/correction-input.json')
            assert pending['claim_ids'] == ['C1']
            assert pending['claim_checks'][0]['assessment'] == 'correction_needed'
            assert pending['claim_checks'][0]['reason'] == reason
            return correction, {}
        if round_index == 0:
            return audit, {}
        reviewed = engine.read(workspace/'audit-input.json')
        assert reviewed['evidence'][0]['premise_claim_ids'] == ['C2']
        fresh = audit_for(reviewed)
        fresh['evidence_checks'].append(dict(fresh['evidence_checks'][0], evidence_id='E2'))
        return fresh, {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert not final['verification']['failure']
    link, = final['claim_links']
    assert (link['from_claim_id'], link['to_claim_id'], link['evidence_ids']) == ('C2', 'C1', ['E1'])
    assert not final['withheld_claims']


@pytest.mark.parametrize('kind', ['premise', 'coupling'])
def test_correction_keeps_recorded_relationships_during_an_unrelated_revision(tmp_path, kind):
    payload, _, audit = two_claims(tmp_path)
    raw = engine.read(tmp_path/'investigation.json')
    raw['evidence'].append(dict(deepcopy(raw['evidence'][0]), id='E2'))
    raw['claims'][1]['evidence_ids'] = ['E2']
    if kind == 'premise':
        raw['evidence'][0]['premise_claim_ids'] = ['C2']
    else:
        raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C2', 'to_claim_id': 'C1', 'kind': kind,
            'spec': 'structural:moderate:balanced', 'reason': 'Synthetic source relationship.',
            'uncertainty': raw['claims'][0]['uncertainty'], 'evidence_ids': ['E1']}]
    payload = engine.bind_payload(tmp_path, investigation=raw)
    revised = response(payload)
    investigation = revised['investigation']
    investigation['evidence'][0]['interpretation'] = 'Revised interpretation of the same source passage.'
    corrections.apply(payload, audit, revised)

    investigation['claims'][0]['id'] = 'C1-revised'
    investigation['executive_summary'][0]['claim_ids'] = ['C1-revised']
    investigation['gaps'][0]['claim_ids'] = ['C1-revised']
    revised['responses'][0]['replacement_claim_ids'] = ['C1-revised']
    for link in investigation['claim_links']:
        link['to_claim_id'] = 'C1-revised'
    corrections.apply(payload, audit, revised)

    investigation['evidence'][0]['premise_claim_ids'] = []
    investigation['claim_links'] = []
    expected = 'premise C2 from evidence E1' if kind == 'premise' else 'claim link L1'
    with pytest.raises(ValueError, match=expected):
        corrections.apply(payload, audit, revised)

    audit['claim_checks'][0]['issue_types'] = ['claim_relationship']
    with pytest.raises(ValueError, match=expected):
        corrections.apply(payload, audit, revised)

    repair = {'evidence_id': 'E1', 'premise_claim_id': 'C2'} if kind == 'premise' else {'claim_link_id': 'L1'}
    audit['claim_checks'][0]['relationship_repairs'] = [repair]
    corrections.apply(payload, audit, revised)
    bound = audit_validation.bind(payload, audit)
    assert bound['claim_checks'][0]['relationship_repairs'] == [repair]
    graph = {'claim_revisions': [{'round': 0, 'kind': 'audit', 'audit': bound}]}
    label = 'Evidence E1 · premise C2' if kind == 'premise' else 'Claim link L1'
    run_dashboard(tmp_path, graph, f"assert.ok(claimHistoryHtml(graph,'C1').includes({json.dumps(label)}));")


def test_correction_can_complete_a_stored_link_without_evidence_ids(tmp_path):
    _, _, audit = two_claims(tmp_path)
    raw = engine.read(tmp_path/'investigation.json')
    raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C2', 'to_claim_id': 'C1',
        'kind': 'coupling', 'spec': 'structural:moderate:balanced', 'reason': 'Synthetic dependency.',
        'uncertainty': raw['claims'][0]['uncertainty']}]
    payload = engine.bind_payload(tmp_path, investigation=raw)
    assert corrections.blocking_issues(payload) == []
    assert {identifier: 'Claim link lacks evidence or reason: L1' in found
            for identifier, found in payload['mechanical_audit']['claim_issues'].items()} == {'C1': True, 'C2': True}
    revised = response(payload)
    revised['responses'].append(dict(revised['responses'][0], claim_id='C2', action='dispute',
                                     replacement_claim_ids=[]))
    revised['investigation']['claim_links'][0]['evidence_ids'] = ['E1']

    proposed, _ = corrections.apply(payload, audit, revised)
    assert engine.bind_payload(tmp_path, investigation=proposed)['mechanical_audit']['pass']


def test_missing_premise_ids_in_a_proposal_reports_a_schema_error(tmp_path):
    payload, _, audit = two_claims(tmp_path)
    revised = response(payload)
    del revised['investigation']['evidence'][0]['premise_claim_ids']
    with pytest.raises(ValueError, match=r'investigation/evidence/0.*premise_claim_ids'):
        corrections.apply(payload, audit, revised)


@pytest.mark.parametrize('case', ['unrelated_repair', 'shared_pair', 'coupling_evidence', 'duplicate_pair'])
def test_correction_preserves_each_relationship_record(tmp_path, case):
    _, _, audit = two_claims(tmp_path)
    raw = engine.read(tmp_path/'investigation.json')
    raw['evidence'].extend([
        dict(raw['evidence'][0], id='E2', premise_claim_ids=['C2']),
        dict(raw['evidence'][0], id='E3', premise_claim_ids=['C2']),
    ])
    raw['claim_links'] = [
        {'id': identifier, 'from_claim_id': 'C2', 'to_claim_id': 'C1', 'kind': 'coupling',
         'spec': 'structural:moderate:balanced', 'reason': f'Source rationale from {packet}.',
         'uncertainty': raw['claims'][0]['uncertainty'], 'evidence_ids': [packet]}
        for identifier, packet in [('L1', 'E2'), ('L2', 'E3')]
    ]
    if case != 'coupling_evidence':
        raw['claims'][0]['evidence_ids'] += ['E2', 'E3']
    payload = engine.bind_payload(tmp_path, investigation=raw)
    revised = response(payload)
    proposed = revised['investigation']
    if case in ('unrelated_repair', 'duplicate_pair'):
        if case == 'unrelated_repair':
            audit['claim_checks'][0].update(issue_types=['claim_relationship'],
                                            relationship_repairs=[{'claim_link_id': 'L1'}])
            proposed['claim_links'].clear()
        else:
            proposed['claim_links'].pop()
        expected = 'claim link L2'
    else:
        proposed['evidence'][1]['premise_claim_ids'] = []
        expected = 'premise C2 from evidence E2'
    with pytest.raises(ValueError, match=expected):
        corrections.apply(payload, audit, revised)


@pytest.mark.parametrize('direct_binding', [False, True], ids=['link-only', 'also-claim'])
def test_withdrawal_preserves_premises_only_for_surviving_bindings(tmp_path, direct_binding):
    prepared(tmp_path)
    raw = engine.read(tmp_path/'investigation.json')
    source = raw['claims'][0]
    target_evidence = ['E3', 'E4'] if direct_binding else ['E3']
    raw['claims'].extend([
        dict(source, id='C2', text='The premise claim remains active.', evidence_ids=['E2']),
        dict(source, id='C3', text='The target claim remains active.', evidence_ids=target_evidence),
    ])
    raw['evidence'].extend([
        dict(raw['evidence'][0], id='E2'),
        dict(raw['evidence'][0], id='E3'),
        dict(raw['evidence'][0], id='E4', premise_claim_ids=['C2']),
    ])
    raw['claim_links'] = [{'id': 'L1', 'from_claim_id': 'C1', 'to_claim_id': 'C3',
        'kind': 'dependency', 'spec': 'structural:moderate:outward', 'reason': 'Synthetic dependency.',
        'uncertainty': source['uncertainty'], 'evidence_ids': ['E4']}]
    payload = engine.bind_payload(tmp_path, investigation=raw)
    assert payload['mechanical_audit']['pass']
    audit = audit_for(payload)
    audit['claim_checks'][0]['assessment'] = 'correction_needed'

    revised = response(payload, 'withdraw')
    investigation = revised['investigation']
    investigation['claims'] = raw['claims'][1:]
    investigation['claim_links'] = []
    if direct_binding:
        evidence = investigation['evidence'][-1]
        evidence['premise_claim_ids'] = []
        with pytest.raises(ValueError, match='premise C2 from evidence E4'):
            corrections.apply(payload, audit, revised)
        evidence['premise_claim_ids'] = ['C2']
    else:
        investigation['evidence'] = [row for row in investigation['evidence'] if row['id'] != 'E4']

    proposed, withdrawn = corrections.apply(payload, audit, revised)
    assert [row['claim']['id'] for row in withdrawn] == ['C1']
    assert [row['id'] for row in proposed['claims']] == ['C2', 'C3']
    assert engine.bind_payload(tmp_path, investigation=proposed)['mechanical_audit']['pass']


@pytest.mark.parametrize('failure', ['session_error', 'invalid_response', 'cancelled'])
def test_a_failed_correction_keeps_the_claims_the_audit_passed(tmp_path, monkeypatch, failure):
    # Issue #187: a failed correction round withheld every claim, including those the audit passed.
    payload, manifest, flagged = two_claims(tmp_path)
    def scientific(workspace, role, *args, **kwargs):
        if role == 'audit': return flagged, {}
        if failure == 'cancelled': raise engine.RunCancelled('Synthetic cancellation')
        if failure == 'session_error': raise RuntimeError('Synthetic correction failure')
        returned = response(payload)
        returned['responses'][0]['passage_ids'] = ['W1-r001-table5']
        return returned, {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    if failure == 'cancelled':
        with pytest.raises(engine.RunCancelled): correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
        final = engine.read(tmp_path/'payload.json')
    else: final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert final['claims'] == [payload['claims'][1]] and [r['claim']['id'] for r in final['withheld_claims']] == ['C1']
    assert final['verification']['stopped'] == {'kind': 'correction', 'round': 1, 'audit_round': 0, 'changed_inputs': [],
                                                'status': 'cancelled' if failure == 'cancelled' else 'failed'}
    assert final['withheld_claims'][0]['reason'].startswith('Verification stopped (' + final['verification']['failure'] + '). ')
    assert corrections.stopped_text(final['verification']).endswith(
        '. Correction round 1 did not finish. Only claims audit round 0 passed, unchanged since, stay active; '
        'every other claim was withheld. Working sources are kept.')


@pytest.mark.parametrize('claim_ids, expected_problem', [
    pytest.param([], 'executive summary paragraphs without claim IDs: 3', id='unbound'),
    pytest.param(['C1'], 'executive summary paragraph 2 references missing claims: C1', id='withdrawn'),
    pytest.param(['C2', 'C1'], 'executive summary paragraph 2 references missing claims: C1', id='mixed'),
])
def test_correction_rejects_an_invalid_summary_and_keeps_the_supported_claim(tmp_path, monkeypatch, claim_ids, expected_problem):
    _, manifest, audit = two_claims(tmp_path, rounds=2)
    summary = {'text': 'Supported synthetic summary.', 'claim_ids': ['C2']}
    raw = engine.read(tmp_path/'investigation.json')
    raw['executive_summary'].append(summary)
    engine.write(tmp_path/'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    if claim_ids:
        invalid = response(payload, 'withdraw')
        invalid['investigation'].update(claims=[payload['claims'][1]], executive_summary=[summary])
    else:
        invalid = response(payload)
    invalid['investigation']['executive_summary'].append({'text': 'Invalid synthetic paragraph.', 'claim_ids': claim_ids})

    def scientific(workspace, role, *args, round_index, **kwargs):
        if role == 'audit':
            return audit, {}
        if round_index == 1:
            return invalid, {}
        raise RuntimeError('Synthetic correction interruption')

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert final['claims'] == [payload['claims'][1]]
    assert final['executive_summary'] == [summary]
    assert [r['claim']['id'] for r in final['withheld_claims']] == ['C1']
    check = final['independent_audit']['claim_checks'][1]
    assert check['assessment'] == 'supported'
    assert audit_validation.current(corrections.audit_basis(final), final['claims'][0], check)
    assert final['evidence'] == payload['evidence']
    problem = 'Correction response rejected: ' + expected_problem
    assert correction_runtime.reviewer(tmp_path, 1)(invalid) == problem
    assert final['verification']['failure'] == 'ValueError: ' + problem
    assert final['claim_revisions'][-1]['response'] == invalid

    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    run_dashboard(tmp_path, dict(graph, expected_problem=expected_problem), r"""
S.selected='synthetic';
const html=answerHtml({status:'partial'},{answer:graph});
assert.match(html,/Supported synthetic summary/);
assert.match(html,/1 supported claims · 1 withheld/);
assert.doesNotMatch(html,/Invalid synthetic paragraph/);
assert.ok(html.includes(graph.expected_problem));
assert.match(html,/href="\/api\/runs\/synthetic\/revisions\/1\/correction"[^>]*>Inspect correction record/);
""")


@pytest.mark.parametrize('change', ['rewrote_payload_and_references', 'rewrote_cited_passages', 'added_source',
                                    'added_text_and_copy', 'removed_investigation', 'removed_original_source',
                                    'linked_passages', 'changed_linked_source', 'failed_stat', 'rewrote_then_failed'])
def test_a_rejected_correction_restores_protected_inputs_and_keeps_audited_claims(tmp_path, monkeypatch, change):
    payload, manifest, flagged = two_claims(tmp_path)
    engine.write(tmp_path/'references.json', payload['references'])
    paths = {'rewrote_payload_and_references': ['payload.json', 'references.json'],
             'rewrote_cited_passages': ['passages/W1.jsonl'], 'added_source': ['papers/W2.pdf'],
             'added_text_and_copy': ['papers/W2.txt', 'texts/W2.txt'], 'removed_investigation': ['investigation.json'],
             'removed_original_source': ['papers/W1.txt'], 'linked_passages': ['passages/W1.jsonl'],
             'changed_linked_source': ['papers/W1.txt'], 'failed_stat': ['references.json', 'selection.json'],
             'rewrote_then_failed': ['download-receipts/W1.json']}[change]
    outside = tmp_path.parent/(tmp_path.name + '-outside')
    outside.write_bytes(b'Outside the correction workspace.')
    if change == 'changed_linked_source':
        source = tmp_path/'papers/W1.txt'
        source.replace(outside)
        source.symlink_to(outside)
    original = {}
    def scientific(workspace, role, *args, **kwargs):
        if role == 'audit':
            return flagged, {}
        for name in paths:
            path = workspace/name
            original[name] = path.read_bytes() if path.exists() else None
            if change in ('removed_investigation', 'removed_original_source', 'linked_passages'):
                path.unlink()
                if change == 'linked_passages':
                    path.symlink_to(outside)
            else:
                path.write_text('Synthetic changed input.')
        if change == 'failed_stat':
            lstat = Path.lstat
            def unavailable(path):
                if path == workspace/'references.json':
                    monkeypatch.setattr(Path, 'lstat', lstat)
                    raise PermissionError('Synthetic input inspection failure')
                return lstat(path)
            monkeypatch.setattr(Path, 'lstat', unavailable)
        if change == 'rewrote_then_failed':
            (workspace/'rounds/001/correction-response.json').write_bytes(bytes([255]))
            (workspace/'rounds/001/correction-receipt.json').write_text('Invalid JSON.')
            raise RuntimeError('Synthetic correction failure')
        return response(payload), {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert final['claims'] == [payload['claims'][1]]
    [withheld] = final['withheld_claims']
    assert withheld['claim'] == payload['claims'][0]
    assert withheld['final_check']['assessment'] == 'correction_needed'
    assert withheld['final_check']['reason'] in withheld['reason']
    assert final['verification']['stopped'] == {'kind': 'correction', 'round': 1, 'status': 'failed', 'audit_round': 0,
                                                'changed_inputs': paths, 'inputs_restored': True}
    assert final['claim_revisions'][-1]['status'] == 'failed' and final['claim_revisions'][-1]['kind'] == 'correction'
    assert audit_validation.snapshot(corrections.audit_basis(final)) == final['independent_audit']['snapshot_sha256']
    for name in paths:
        path = tmp_path/name
        if original[name] is None:
            assert not path.exists()
        elif name != 'payload.json':  # verify() publishes the final projection at this path.
            assert not path.is_symlink() and path.read_bytes() == original[name]
    expected_outside = b'Synthetic changed input.' if change == 'changed_linked_source' else b'Outside the correction workspace.'
    assert outside.read_bytes() == expected_outside

    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    assert [claim['id'] for claim in graph['claims']] == ['C2']
    assert graph['withheld_claims'][0]['reason'] == withheld['reason']
    jsonschema.validate(graph['verification'], api_contract.schemas()['VerificationSummary'])
    message = corrections.stopped_text(graph['verification'])
    assert (f"Protected inputs changed ({', '.join(paths)}). The writer is unverified. "
            'Canary restored them and rejected the round.') in message
    assert message in (tmp_path/'answer.md').read_text()
    run_dashboard(tmp_path, graph, """
const html=verificationHtml(graph);
assert.match(html,/The writer is unverified/);
assert.match(html,/Canary restored them and rejected the round/);
assert.match(html,/Only claims audit round 0 passed/);
assert.doesNotMatch(html,/every claim was withheld/);
""")


@pytest.mark.parametrize('during_pause', [True, False])
def test_capacity_pause_and_correction_rollback_preserve_the_last_audit(tmp_path, monkeypatch, during_pause):
    payload, manifest, audit = two_claims(tmp_path)
    references = tmp_path/'references.json'
    engine.write(references, payload['references'])
    original = references.read_bytes()
    checkpoint = tmp_path/'verification-checkpoint.json'
    working_note = tmp_path/'rounds/001/session-note.txt'

    def scientific(workspace, role, *args, **kwargs):
        if role == 'audit':
            return audit, {}
        if checkpoint.is_file():
            assert working_note.read_text() == 'Saved during the pause.'
            working_note.write_text('The resumed session updated its working note.')
            references.write_text('Invalid references.')
            return response(payload), {}
        working_note.write_text('Saved during the pause.')
        if during_pause:
            references.write_text('Invalid references.')
        raise engine.CapacityExhausted({'capacity_hold': {'role': role, 'round': 1}})

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    if during_pause:
        final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic', capacity_checkpoint=checkpoint)
        assert not checkpoint.is_file()
    else:
        with pytest.raises(engine.CapacityExhausted):
            correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic', capacity_checkpoint=checkpoint)
        assert engine.read(tmp_path/'payload.json')['claims'] == [payload['claims'][1]]
        final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic',
                                          capacity_checkpoint=checkpoint, resume_capacity=True)
    assert final['claims'] == [payload['claims'][1]]
    assert [row['claim']['id'] for row in final['withheld_claims']] == ['C1']
    assert final['verification']['stopped']['changed_inputs'] == ['references.json']
    assert final['verification']['stopped']['inputs_restored'] is True
    assert references.read_bytes() == original


def test_a_valid_audit_is_withheld_if_selection_bytes_change(tmp_path, monkeypatch):
    payload, manifest = prepared(tmp_path, rounds=0)

    def scientific(workspace, role, *args, **kwargs):
        selection = workspace/'selection.json'
        selection.write_text(json.dumps(engine.read(selection)))
        return audit_for(payload), {}

    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert final['claims'] == []
    assert final['verification']['stopped']['changed_inputs'] == ['selection.json']
    assert [row['claim']['id'] for row in final['withheld_claims']] == ['C1']
    assert not (tmp_path/'rounds/000/audit-bound.json').exists()
    coverage_export.export_bundle(tmp_path)
    run_dashboard(tmp_path, engine.read(tmp_path/'answer.json'), '''
const html = verificationHtml(graph);
assert.ok(html.includes('Protected inputs changed (selection.json). The writer is unverified.'));
''')


@pytest.mark.parametrize('change', ['rewrote', 'added', 'removed', 'linked', 'rewrote_then_failed', 'audit_rewrote',
                                    'audit_linked_unreadable'])
def test_a_session_that_changes_the_research_coverage_map_gets_it_back(tmp_path, monkeypatch, change):
    # Issue #189: no claim, evidence record, source or count reads the coverage map, so a change to it is undone, not a failure.
    workspace, outside = tmp_path/'workspace', tmp_path/'outside.json'
    workspace.mkdir(); outside.write_text('{"outside": true}')
    _, manifest, flagged = two_claims(workspace)
    research, session = b'{"A1": {"unresolved_needs": ["A comparator."]}}\n', b'{"A1": {"unresolved_needs": []}}'
    if change != 'added': (workspace/'coverage-map.json').write_bytes(research)
    payload = engine.bind_payload(workspace)
    role, number = ('audit', 0) if change.startswith('audit') else ('correction', 1)
    linked, unkept = 'linked' in change, 'linked' in change or change == 'removed'
    if change == 'audit_linked_unreadable':
        # A link to a file Canary cannot read: nothing may read through it before the map is put back.
        read_bytes = Path.read_bytes
        def unreadable(self):
            if self.resolve() == outside.resolve(): raise PermissionError(13, 'Permission denied', str(self))
            return read_bytes(self)
        monkeypatch.setattr(Path, 'read_bytes', unreadable)
    def scientific(root, current, *args, **kwargs):
        index = kwargs['round_index']
        if (current, index) == (role, number):
            path = root/'coverage-map.json'
            if unkept: path.unlink()
            if linked: path.symlink_to(outside)
            elif change != 'removed': path.write_bytes(session)
            if change == 'rewrote_then_failed': raise RuntimeError('Synthetic correction failure')
        if current == 'correction':
            return response(engine.read(root/f'rounds/{index:03d}/correction-input.json')['payload']), {}
        return (audit_for(engine.read(root/'audit-input.json')) if index else flagged), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(workspace, payload, manifest, 'tools', 'synthetic')
    if change == 'rewrote_then_failed':
        # The round still fails, for its own reason: the claim the audit passed stays active.
        assert final['verification']['stopped']['changed_inputs'] == [] and [c['id'] for c in final['claims']] == ['C2']
    else:
        assert final['verification']['failure'] is None, final['verification'].get('stopped')
        assert [c['id'] for c in final['claims']] == ['C1', 'C2'] and final['claims'][0]['text'].startswith('Revised')
    kept = f'rounds/{number:03d}/{role}-coverage-map.json'
    [record] = [r for r in final['claim_revisions'] if (r['kind'], r['round']) == (role, number)]
    assert record['restored_inputs'] == [{'path': 'coverage-map.json', 'session_version': None if unkept else kept}]
    if change == 'added':
        assert not (workspace/'coverage-map.json').exists() and final['coverage_map'] is None
    else:
        assert (workspace/'coverage-map.json').read_bytes() == research and final['coverage_map'] == json.loads(research)
    if unkept:
        assert not (workspace/kept).exists() and outside.read_text() == '{"outside": true}'
    else:
        assert (workspace/kept).read_bytes() == session


def test_a_rejected_correction_names_every_problem_with_its_ids(tmp_path):
    payload, _, flagged = two_claims(tmp_path)
    check = audit_validation.bind(payload, flagged)
    data = response(payload)
    data['responses'][0]['passage_ids'] = ['W1-r001-table5', 'W1-p0001', 'W1-r001-figure9']
    data['responses'].append(dict(data['responses'][0], claim_id='C9'))
    data['investigation']['claims'][1]['text'] += ' Unexplained rewrite.'
    with pytest.raises(ValueError) as rejected: corrections.apply(payload, check, data)
    assert str(rejected.value) == ('Correction response rejected: responses name claims that do not exist: C9; '
        'C1 cites passage IDs that are not source passages of this run: W1-r001-table5, W1-r001-figure9; '
        'changed or removed claims without a response: C2')
    assert corrections.problem(payload, check, data) == str(rejected.value)
    assert corrections.problem(payload, check, {'responses': []}) == (
        "Correction response does not match its schema at the top level: 'investigation' is a required property")
    assert corrections.problem(payload, check, response(payload)) is None
    empty = dict(response(payload, 'dispute'), responses=[])
    unflagged = audit_validation.bind(payload, audit_for(payload))
    assert corrections.problem(payload, unflagged, empty) == (
        'Correction response rejected: at least one claim decision is required')


def test_a_sessions_working_files_are_removed_and_do_not_fail_the_run(tmp_path, monkeypatch):
    payload, manifest = prepared(tmp_path, rounds=1)
    def scientific(workspace, role, *args, **kwargs):
        directory = workspace/'rounds'/f"{kwargs['round_index']:03d}"
        (directory/'source-audit').mkdir(exist_ok=True)
        (directory/'audit_read.py').write_text('print(1)')
        (directory/'source-audit'/'W1.json').write_text('{}')
        return audit_for(payload), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    result = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert result['verification']['failure'] is None and result['claims']
    assert not (tmp_path/'rounds/000/audit_read.py').exists()
    assert not (tmp_path/'rounds/000/source-audit/W1.json').exists()
    assert json.loads((tmp_path/'rounds/000/audit-working-files.json').read_text()) == {'removed_files': 2, 'removed_bytes': 10}


def test_a_planted_link_in_a_round_cannot_write_outside_the_workspace(tmp_path, monkeypatch):
    workspace = tmp_path/'workspace'; workspace.mkdir()
    outside = tmp_path/'outside.txt'; outside.write_text('untouched')
    payload, manifest = prepared(workspace, rounds=1)
    def scientific(root, role, *args, **kwargs):
        (root/'rounds'/f"{kwargs['round_index']:03d}"/'audit-working-files.json').symlink_to(outside)
        return audit_for(payload), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    result = correction_runtime.verify(workspace, payload, manifest, 'tools', 'synthetic')
    assert outside.read_text() == 'untouched'
    assert not (workspace/'rounds/000/audit-working-files.json').is_symlink()
    assert result['verification']['failure'] is None


def test_a_source_first_cited_by_the_audit_is_exported_without_failing_the_correction(tmp_path, monkeypatch):
    payload, manifest = prepared(tmp_path, rounds=1)
    text, body = 'A second synthetic source that no claim cites.', b'Synthetic saved body'
    (tmp_path/'texts/W2.txt').write_text(text)
    (tmp_path/'papers/W2.pdf').write_bytes(body)
    passage = {'id': 'W2-p0001', 'reference_id': 'W2', 'page': None, 'start': 0, 'end': len(text), 'text': text}
    (tmp_path/'passages/W2.jsonl').write_text(json.dumps(passage)+'\n')
    engine.write(tmp_path/'download-receipts/W2.json', {'reference': dict(payload['references'][0], id='W2',
        file='papers/W2.pdf', text_file='texts/W2.txt', body_sha256=hashlib.sha256(body).hexdigest(),
        text_sha256=hashlib.sha256(text.encode()).hexdigest())})
    payload = engine.bind_payload(tmp_path)
    finding = {'id': 'F1', 'severity': 'material', 'description': 'A source no claim cites qualifies the finding.',
        'claim_ids': ['C1'], 'reference_ids': ['W2'], 'passage_ids': ['W2-p0001']}
    def scientific(workspace, role, *args, **kwargs):
        # The refresh at the start of a session and the one at its end, as coverage_runtime runs them.
        coverage_export.export_bundle(workspace)
        coverage_export.export_bundle(workspace)
        index = kwargs['round_index']
        if role == 'correction':
            return response(engine.read(workspace/f'rounds/{index:03d}/correction-input.json')['payload']), {}
        subject = engine.read(workspace/'audit-input.json')
        return (audit_for(subject) if index else dict(audit_for(subject, 'correction_needed'), findings=[finding])), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    result = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert result['verification']['failure'] is None and result['claims']
    assert (tmp_path/'papers/W2.txt').read_text() == text
    assert not list((tmp_path/'papers').glob('*.export.tmp'))


def test_a_temporary_link_left_by_an_earlier_export_is_not_a_new_input(tmp_path, monkeypatch):
    payload, manifest = prepared(tmp_path, rounds=1)
    def scientific(workspace, role, *args, **kwargs):
        (workspace/'papers/W1.txt.export.tmp').write_bytes((workspace/'texts/W1.txt').read_bytes())
        return audit_for(payload), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    assert correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')['verification']['failure'] is None


@pytest.mark.parametrize('planted', ['rounds/001/note.json', 'passages/planted.jsonl', 'papers/planted.pdf',
    'papers/W1.txt', 'papers/W1.txt.export.tmp'])
def test_a_new_file_outside_the_sessions_own_round_still_fails_the_run(tmp_path, monkeypatch, planted):
    payload, manifest = prepared(tmp_path, rounds=1)
    def scientific(workspace, role, *args, **kwargs):
        (workspace/planted).parent.mkdir(parents=True, exist_ok=True)
        (workspace/planted).write_text('{}')
        return audit_for(payload), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    result = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert result['verification']['failure'] and not result['claims']


def test_round_settings_accept_existing_declarations_but_reject_noninteger_limits():
    assert research_spec.compile_research('question: q')['resolved']['audit']['max_correction_rounds'] == 3
    for value in (-1,False,1.5,None):
        with pytest.raises(research_spec.CompileError):
            research_spec.compile_mapping({'question':'q','audit':{'max_correction_rounds':value}})



def test_new_unverified_run_cannot_export_raw_claims(tmp_path):
    from canary import bundle_connectors
    prepared(tmp_path)
    coverage_export.export_bundle(tmp_path); research_bundle.seal(tmp_path)
    with pytest.raises(ValueError,match='verified final claim projection'):
        bundle_connectors.resolvent(tmp_path)


def test_final_output_history_and_withheld_claims_survive_api_export_and_retention(api,tmp_path):
    from canary import runs, bundle_connectors, bundle_encoding
    server,client,_ = api
    workspace=tmp_path/'verified-output';workspace.mkdir()
    payload,_ = prepared(workspace)
    raw=audit_for(payload,'unresolved')
    bound=audit_validation.bind(payload,raw)
    history=[{'round':0,'kind':'research','investigation':engine.read(workspace/'investigation.json'),'payload':payload},
        {'round':0,'kind':'audit','audit':bound}]
    final=corrections.finalize(payload,bound,history)
    engine.write(workspace/'payload.json',final);engine.write(workspace/'audit.json',bound)
    run=engine.read(workspace/'run.json');run.update(status='complete',answered=False)
    engine.write(workspace/'run.json',run)
    coverage_export.export_bundle(workspace);research_bundle.seal(workspace)
    (workspace/'.run-reservation').touch()
    compact_bundle.retain(workspace)
    supervisor=server.RequestHandlerClass.supervisor
    runs.register_start('verified-output','Synthetic verified output','',kind='question',bundle=str(workspace),status='done',path=supervisor.registry)
    result=client.get('/api/runs/verified-output/research')
    assert result.status_code==200,result.text
    contract=client.get('/openapi.json').json()
    schema=contract['paths']['/api/runs/{key}/research']['get']['responses']['200']['content']['application/json']['schema']
    jsonschema.validate(result.json(),dict(schema,components=contract['components']))
    graph=result.json()['research']['answer']
    assert not graph['claims'] and graph['withheld_claims'][0]['claim']['id']=='C1'
    assert graph['claim_revisions'][0]['investigation']['claims'][0]['id']=='C1'
    exported=client.get('/api/runs/verified-output/exports/resolvent').json()
    assert not exported['claims']
    assert compact_bundle.payload(bundle_encoding.expand(exported))['withheld_claims']==final['withheld_claims']
    run_dashboard(tmp_path,graph,"""
assert.equal(qaGraph({answer:graph}),graph);
assert.match(withheldClaimsHtml(graph),/Synthetic fixture|synthetic/);
assert.match(verificationHtml(graph),/100% withheld/);
""")


@pytest.mark.parametrize('edit',['added_claim','gap','source','evidence'])
def test_final_projection_never_preserves_a_verdict_after_new_shared_edits(tmp_path,edit):
    payload,_=prepared(tmp_path)
    bound=audit_validation.bind(payload,audit_for(payload))
    final=corrections.finalize(payload,bound,[])
    if edit=='added_claim': final['claims'].append(dict(deepcopy(final['claims'][0]),id='C2'))
    elif edit=='gap': final['gaps'][0]['description']+=' Changed.'
    elif edit=='source': final['references'][0]['title']+=' Changed.'
    else: final['evidence'][0]['interpretation']+=' Changed.'
    assert not audit_validation.current(corrections.audit_basis(final),final['claims'][0],bound['claim_checks'][0])


@pytest.mark.parametrize('issue', ['duplicate_review', 'minimum_unmet'])
def test_run_level_record_issues_do_not_discard_supported_claims(tmp_path, monkeypatch, issue):
    payload, manifest = prepared(tmp_path)
    if issue == 'duplicate_review':
        reviews = engine.read(tmp_path/'reviewed-papers.json')
        engine.write(tmp_path/'reviewed-papers.json', reviews * 2)
    else:
        manifest['minimum_papers'] = 2
        engine.write(tmp_path/'run.json', manifest)
    payload = engine.bind_payload(tmp_path)
    assert payload['mechanical_audit']['pass'] is False
    assert payload['mechanical_audit']['claim_blocking_issues'] == []
    requests = []
    def scientific(*args, **kwargs):
        requests.append(args[1])
        return audit_for(payload), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert requests == ['audit']
    assert len(final['claims']) == 1 and not final['withheld_claims']
    assert final['verification']['run_issues'] == payload['mechanical_audit']['issues']
    coverage_export.export_bundle(tmp_path)
    graph = engine.read(tmp_path/'answer.json')
    run_dashboard(tmp_path, graph, r"""
assert.match(verificationHtml(graph),/Run-level record check/);
const studied={...graph,verification:{...graph.verification,run_issues:['Study table: missing planned outcome (study id S1)','Study table: duplicate study id (study id S2)',...graph.verification.run_issues]}};
assert.doesNotMatch(verificationHtml(studied),/Run-level record check: Study table/);
assert.match(verificationHtml(studied),/2 study table issues are listed under Studies\./);
""")


@pytest.mark.parametrize('kind', ['claims', 'evidence'])
def test_duplicate_scientific_ids_finish_with_inspectable_withheld_records(tmp_path, monkeypatch, kind):
    payload, manifest = prepared(tmp_path, rounds=0)
    raw = engine.read(tmp_path/'investigation.json')
    raw[kind].append(deepcopy(raw[kind][0]))
    engine.write(tmp_path/'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    monkeypatch.setattr(engine, 'scientific_session', lambda *a, **k: (audit_for(payload), {}))
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert not final['claims'] and final['withheld_claims']
    assert len(final['withheld_claims']) == (2 if kind == 'claims' else 1)
    if kind == 'evidence':
        assert not final['evidence'] and len(final['withheld_evidence']) == 2
    assert final['research_status'] != 'candidate_research_pending_audit'
    coverage_export.export_bundle(tmp_path)
    manifest.update(status='complete')
    engine.write(tmp_path/'run.json', manifest)
    research_bundle.seal(tmp_path)
    (tmp_path/'.run-reservation').touch()
    contribution = compact_bundle.retain(tmp_path)
    assert contribution
    assert len(compact_bundle.payload(compact_bundle.read(tmp_path))['withheld_claims']) == len(final['withheld_claims'])


@pytest.mark.parametrize('role', ['audit', 'correction'])
@pytest.mark.parametrize('name', ['scarcity.json', 'passages/injected.jsonl', 'download-receipts/injected.json'])
def test_added_scientific_files_are_rejected_and_failed_attempts_are_retained(tmp_path, monkeypatch, role, name):
    payload, manifest = prepared(tmp_path, rounds=1)
    returned = response(payload) if role == 'correction' else audit_for(payload)
    receipt = {'thread_id': 'synthetic-native', 'exit_code': 0}
    def scientific(workspace, current_role, *args, **kwargs):
        if current_role == role:
            engine.write(workspace/name, {'unexpected': 'scientific input'})
            return returned, receipt
        return audit_for(payload, 'correction_needed'), {}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert not final['claims']
    assert final['verification']['failure'] == f'ValueError: Protected scientific inputs changed during {role}'
    number = 0 if role == 'audit' else 1
    from canary import revision_artifacts
    artifact = revision_artifacts.read(final, number, role)
    saved = json.loads(artifact['content'])
    assert saved['raw_audit' if role == 'audit' else 'response'] == returned
    assert saved['receipt'] == receipt and saved['status'] == 'failed'
    assert engine.read(tmp_path/'run.json')['verification_failure']
    (tmp_path/'.run-reservation').touch()
    with pytest.raises(ValueError, match='working sources'):
        compact_bundle.retain(tmp_path)


def test_rejected_correction_keeps_complete_response_receipt_and_original_payload(tmp_path, monkeypatch):
    payload, manifest = prepared(tmp_path, rounds=1)
    invalid = response(payload)
    invalid['responses'] = []
    def scientific(workspace, role, *args, **kwargs):
        return (audit_for(payload, 'correction_needed'), {}) if role == 'audit' else (invalid, {'exit_code': 0})
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert not final['claims']
    from canary import revision_artifacts
    saved = json.loads(revision_artifacts.read(final, 1, 'correction')['content'])
    assert saved['response'] == invalid and saved['receipt'] == {'exit_code': 0}
    assert final['withheld_claims'][0]['claim'] == payload['claims'][0]


class ScriptedAudit:
    """A native audit session whose persisted files and exit code are scripted."""
    backend = 'codex_exec'

    def __init__(self, output, exit_code, writes):
        self.output, self.code, self.writes = output, exit_code, writes
        self.home, self.thread_id, self.exit_code, self.stderr = str(output.parent), 'scripted-audit', None, None
        self.cancelled = threading.Event()

    def invocation(self):
        return {'backend': self.backend}

    def start(self, prompt):
        # Supported verdicts for every claim; none may become active after a dead session.
        verdicts = audit_for(engine.read(self.output.parents[2]/'audit-input.json'))
        if 'partial' in self.writes: engine.write(self.output.parent/'audit-work'/'audit.json', dict(verdicts, audit_complete=False))
        if 'final' in self.writes: engine.write(self.output, verdicts)

    def __iter__(self):
        return iter([json.dumps({'type': 'thread.started', 'thread_id': self.thread_id})])

    def wait(self):
        self.exit_code = self.code
        return self.code

    def interrupt(self): pass
    def archive(self): return {'archived': True}
    def close(self): pass


class ScriptedExecution:
    def __init__(self, exit_code, writes):
        self.exit_code, self.writes = exit_code, writes

    def context(self):
        return {'CANARY_CODEX_EXECUTABLE': 'scripted-codex', 'CANARY_CODEX_CREDENTIALS_STORE': 'file'}

    def open(self, key, role, workspace, model, effort, shape, output, *args, **options):
        return ScriptedAudit(output, self.exit_code, self.writes)


@pytest.mark.parametrize('omission', ['summary_claim', 'claims', 'evidence', 'evidence_links',
    'premise_links', 'study_result_links', 'study_result', 'gap_links'])
def test_research_completion_preserves_the_committed_investigation(tmp_path, monkeypatch, omission):
    prepared(tmp_path)
    path = tmp_path / 'investigation.json'
    saved = engine.read(path)
    if omission == 'premise_links':
        saved['claims'].append(dict(saved['claims'][0], id='C2', text='Synthetic premise.', evidence_ids=['E2']))
        saved['evidence'].append(dict(saved['evidence'][0], id='E2'))
        saved['evidence'][0]['premise_claim_ids'] = ['C2']
    if omission in ('study_result_links', 'study_result'):
        saved['study_results'] = [{
            'id': 'SR1', 'reference_ids': ['W1'], 'result_type': 'qualitative',
            'fields': dict.fromkeys(('system', 'intervention', 'comparator', 'conditions', 'endpoint',
                                     'value', 'units', 'sample_size', 'reported_uncertainty')),
            'version_or_cohort_note': 'Synthetic cohort.', 'study_id': None, 'compares_randomised_arms': None, 'outcome': None, 'outcome_result': None,
        }]
        saved['claims'][0]['study_result_ids'] = ['SR1']
    engine.write(path, saved)
    original = path.read_bytes()
    stub = deepcopy(saved)
    stub['scope_note'] = 'Full report saved in investigation.json.'
    if omission in ('summary_claim', 'claims'):
        stub.update(claims=[], evidence=[])
    if omission == 'claims':
        stub.update(executive_summary=[], gaps=[], residue=[])
    if omission == 'evidence':
        stub.update(evidence=[])
    if omission == 'evidence_links':
        stub['claims'][0]['evidence_ids'] = []
    if omission == 'premise_links':
        stub['evidence'][0]['premise_claim_ids'] = []
    if omission == 'study_result_links':
        stub['claims'][0]['study_result_ids'] = []
    if omission == 'study_result':
        stub['study_results'] = []
    if omission == 'gap_links':
        stub['gaps'][0]['evidence_ids'] = []
    shape = engine.protocol.investigation_schema()
    jsonschema.validate(saved, shape)
    jsonschema.validate(stub, shape)

    def finish_with_stub(session, prompt):
        engine.write(session.output, stub)

    monkeypatch.setattr(ScriptedAudit, 'start', finish_with_stub)
    monkeypatch.setattr(engine, 'refresh_committed_progress', lambda *args, **kwargs: None)
    result, _ = engine._scientific_session(tmp_path, 'research', 'scripted-model', 'xhigh', 'Synthetic research',
        shape, executable='scripted-codex', audit_timeout=None, execution=ScriptedExecution(0, ()),
        run_key='synthetic', environment={}, round_index=None, resume_thread_id=None,
        expected_backend=None, resume_archived=True)
    assert path.read_bytes() == original
    assert result == saved
    assert engine.read(tmp_path / 'research-response.json') == stub
    bound = engine.bind_payload(tmp_path)
    assert bound['claims'][0]['id'] == 'C1'
    assert bound['evidence'][0]['verbatims'][0]['id'] == 'W1-p0001'


@pytest.mark.parametrize('mode', ['invalid', 'clarification', 'no_findings', 'saved_only', 'expanded'])
def test_research_completion_validates_outputs_before_replacing_the_saved_file(tmp_path, monkeypatch, mode):
    prepared(tmp_path)
    path = tmp_path / 'investigation.json'
    saved = engine.read(path)
    if mode in ('invalid', 'no_findings'):
        saved.update(claims=[], evidence=[], gaps=[], residue=[])
        engine.write(path, saved)
    original = path.read_bytes()
    final = dict(saved, executive_summary=[])
    if mode == 'invalid':
        final = dict(saved, scope_note='Synthetic invalid final response.')
    if mode == 'expanded':
        final = dict(saved, gaps=[*saved['gaps'], dict(saved['gaps'][0], id='G2', description='Another gap.')])
    if mode == 'clarification':
        final.update(claims=[], evidence=[], gaps=[], residue=[],
                     clarification={'question': 'Which measure?', 'reason': 'The measure is unspecified.'})

    def finish(session, prompt):
        if mode != 'saved_only':
            engine.write(session.output, final)

    monkeypatch.setattr(ScriptedAudit, 'start', finish)
    monkeypatch.setattr(engine, 'refresh_committed_progress', lambda *args, **kwargs: None)

    def complete():
        return engine._scientific_session(tmp_path, 'research', 'scripted-model', 'xhigh', 'Synthetic research',
            engine.protocol.investigation_schema(), executable='scripted-codex', audit_timeout=None,
            execution=ScriptedExecution(0, ()), run_key='synthetic', environment={}, round_index=None,
            resume_thread_id=None, expected_backend=None, resume_archived=True)

    if mode == 'invalid':
        with pytest.raises(RuntimeError, match='executive summary referencing missing claims C1'):
            complete()
        assert path.read_bytes() == original
    elif mode == 'saved_only':
        assert complete()[0] == saved
        assert path.read_bytes() == original
    else:
        assert complete()[0] == engine.read(path) == final
        assert (tmp_path / 'research-saved-investigation.json').read_bytes() == original
    if mode != 'saved_only':
        assert engine.read(tmp_path / 'research-response.json') == final


def run_research(tmp_path, monkeypatch, audit):
    """The real run(): synthetic committed research, then the given audit session."""
    monkeypatch.delenv('RUN_KEY', raising=False)
    monkeypatch.delenv('CANARY_CANCEL_MARKER', raising=False)
    def scientific(workspace, role, model, effort, prompt, shape, **kwargs):
        if role != 'research':
            return audit(workspace, role, model, effort, prompt, shape, **kwargs)
        manifest = engine.read(workspace/'run.json')
        researched(workspace, study_ledger=True)
        engine.write(workspace/'run.json', manifest)
        return engine.read(workspace/'investigation.json'), {'exit_code': 0}
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    workspace = tmp_path/'run'
    return workspace, engine.run('Synthetic fixture question?', workspace, minimum_papers=1,
                                 executable='scripted-codex', max_correction_rounds=1)


@pytest.mark.parametrize('exit_code,writes', [(1, ('partial',)), (1, ('final',)), (0, ('partial',)), (1, ())],
    ids=['partial_nonzero_exit', 'final_nonzero_exit', 'partial_zero_exit_no_final', 'nothing_persisted'])
def test_dead_audit_session_fails_verification_and_keeps_working_sources(tmp_path, monkeypatch, exit_code, writes):
    from canary import revision_artifacts
    def audit(workspace, role, model, effort, prompt, shape, **kwargs):
        return engine._scientific_session(workspace, role, model, effort, prompt, shape, executable='scripted-codex',
            audit_timeout=None, execution=ScriptedExecution(exit_code, writes), run_key='scripted', environment={},
            round_index=kwargs['round_index'], resume_thread_id=None, expected_backend=None, resume_archived=True)
    workspace, final = run_research(tmp_path, monkeypatch, audit)
    run = engine.read(workspace/'run.json')
    assert not final['claims'] and [r['status'] for r in final['withheld_claims']] == ['withheld']
    assert final['verification']['failure'].startswith('RuntimeError: Audit session ')
    assert run['status'] == 'partial' and run['verification_failure'] == final['verification']['failure']
    assert [h['kind'] for h in final['claim_revisions']] == ['research', 'audit']
    failed = json.loads(revision_artifacts.read(final, 0, 'audit')['content'])
    assert failed['status'] == 'failed' and failed['receipt']['exit_code'] == exit_code
    saved = engine.read(workspace/'rounds/000'/('audit-completion.json' if 'final' in writes else 'audit.json'))
    assert json.loads(failed['response_text']) == saved
    if writes == ('partial',): assert saved['audit_complete'] is False and saved['limitations']
    (workspace/'.run-reservation').touch()
    with pytest.raises(ValueError, match='working sources'):
        compact_bundle.retain(workspace)
    assert (workspace/'papers/W1.txt').is_file()
    coverage_export.export_bundle(workspace)
    graph = engine.read(workspace/'answer.json')
    assert graph['audit']['status'] == 'failed' and engine.read(workspace/'run.json')['audit_status'] == 'failed'
    run_dashboard(tmp_path, graph, """
assert.match(verificationHtml(graph),/Verification stopped: RuntimeError: Audit session /);
assert.match(coverageAuditHtml({run:{selection_method:'coverage-guided'},answer:graph}),/Independent audit · failed/);
""")


def run_level(claim_ids):
    return {'id': 'F1', 'severity': 'material', 'description': 'Synthetic selection omits a comparator family.',
            'claim_ids': claim_ids, 'reference_ids': ['W1'], 'passage_ids': ['W1-p0001']}


@pytest.mark.parametrize('claim_ids', [[], ['GONE']], ids=['unscoped', 'unknown_only'])
def test_run_level_material_finding_keeps_supported_claims_and_marks_the_run_partial(tmp_path, monkeypatch, claim_ids):
    roles = []
    def audit(workspace, role, *args, **kwargs):
        roles.append(role)
        return dict(audit_for(engine.read(workspace/'audit-input.json')), findings=[run_level(claim_ids)]), {'exit_code': 0}
    workspace, final = run_research(tmp_path, monkeypatch, audit)
    assert roles == ['audit']  # One audit and no correction round.
    assert [c['id'] for c in final['claims']] == ['C1'] and not final['withheld_claims']
    assert final['verification']['run_findings'] == [run_level(claim_ids)] and final['verification']['failure'] is None
    assert engine.read(workspace/'run.json')['status'] == 'partial'
    unknown = ['Audit finding F1 names unknown claim IDs: GONE'] if claim_ids else []
    assert final['independent_audit']['validation_issues'] == unknown


@pytest.mark.parametrize('claim_ids', [[], ['GONE']], ids=['unscoped', 'unknown_only'])
def test_run_level_finding_reaches_export_api_cli_mcp_and_dashboard(api, tmp_path, monkeypatch, capsys, claim_ids):
    from canary import bundle_connectors, cli, runs
    server, client, _ = api
    workspace = tmp_path/'run-finding'; workspace.mkdir()
    payload, manifest = prepared(workspace)
    monkeypatch.setattr(engine, 'scientific_session', lambda *a, **k: (dict(audit_for(payload), findings=[run_level(claim_ids)]), {}))
    final = correction_runtime.verify(workspace, payload, manifest, 'tools', 'synthetic')
    manifest.update(status='partial', answered=True)
    engine.write(workspace/'run.json', manifest)
    coverage_export.export_bundle(workspace); research_bundle.seal(workspace)
    exported = bundle_connectors.resolvent(workspace)
    schema = json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.validate(exported, schema, format_checker=jsonschema.FormatChecker())
    assert [c['statement'] for c in exported['claims']] == [final['claims'][0]['text']]
    assert any(line.startswith('Run-level audit finding') and run_level(claim_ids)['description'] in line
               for line in exported['result']['limitations'])
    runs.register_start('run-finding', 'Synthetic run-level finding', '', kind='question', bundle=str(workspace),
                        status='done', path=server.RequestHandlerClass.supervisor.registry)
    research = client.get('/api/runs/run-finding/research')
    assert research.status_code == 200, research.text
    contract = client.get('/openapi.json').json()
    tool = mcp_server.tool_catalog(contract)['canary_research']['tool']
    jsonschema.validate(research.json(), tool.outputSchema)
    graph = research.json()['research']['answer']
    assert graph['verification']['run_findings'] == [run_level(claim_ids)]
    assert cli.main(['bundle', 'run-finding', '--port', str(server.server_port)]) == 0
    assert json.loads(capsys.readouterr().out)['research']['answer']['verification']['run_findings'] == [run_level(claim_ids)]
    run_dashboard(tmp_path, graph, r"""
const html=verificationHtml(graph);
assert.match(html,/Run-level audit finding · material: Synthetic selection omits a comparator family/);
assert.match(html,/No claim was withheld for it/);
assert.equal(/names no current claim \(GONE\)/.test(html), graph.verification.run_findings[0].claim_ids.length>0);
""")


@pytest.mark.parametrize('stop', ['dead_audit', 'cancelled'])
def test_audit_stopped_after_a_correction_reports_no_corrected_claim_finding_as_run_level(tmp_path, monkeypatch, stop):
    payload, manifest = prepared(tmp_path, rounds=1)
    finding = dict(run_level(['C1']), description='Synthetic defect in C1.')
    def scientific(workspace, role, *args, **kwargs):
        if role == 'correction':
            return response(engine.read(workspace/'rounds/001/correction-input.json')['payload'], 'withdraw'), {'exit_code': 0}
        if kwargs['round_index'] == 0:
            return dict(audit_for(payload, 'correction_needed'), findings=[finding]), {}
        if stop == 'cancelled':
            raise engine.RunCancelled('Synthetic cancellation')
        raise RuntimeError('Audit session exited with code 1; its intermediate audit is preserved and no verdict was accepted')
    monkeypatch.setattr(engine, 'scientific_session', scientific)
    if stop == 'cancelled':
        with pytest.raises(engine.RunCancelled):
            correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
        final = engine.read(tmp_path/'payload.json')
    else:
        final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert final['verification']['failure'] and not final['claims']
    assert [r['status'] for r in final['withheld_claims']] == ['withdrawn']
    # The last bound audit predates the withdrawal; its finding on C1 is not a run-level finding.
    assert final['independent_audit']['findings'] == [finding] and final['verification']['run_findings'] == []


def test_finding_naming_an_unknown_claim_flags_only_the_current_claims_it_names(tmp_path):
    payload, _ = prepared(tmp_path)
    payload['claims'].append(dict(deepcopy(payload['claims'][0]), id='C2'))
    raw = dict(audit_for(payload), findings=[dict(run_level(['C1', 'GONE']), description='Synthetic scope defect in C1.')])
    bound = audit_validation.bind(payload, raw)
    assert corrections.targets(payload, bound) == ['C1']
    assert bound['validation_issues'] == ['Audit finding F1 names unknown claim IDs: GONE'] and not bound['audit_complete']
    final = corrections.finalize(payload, bound, [])
    assert [c['id'] for c in final['claims']] == ['C2'] and not final['verification']['run_findings']
    assert final['withheld_claims'][0]['reason'] == 'Material finding remains: Synthetic scope defect in C1.'


@pytest.mark.parametrize('defect', ['missing_study_result', 'uncertainty_mismatch'])
def test_one_claim_record_failure_withholds_only_that_claim(tmp_path, monkeypatch, defect):
    payload, manifest = prepared(tmp_path, rounds=0)
    raw = engine.read(tmp_path/'investigation.json')
    raw['claims'].extend(dict(deepcopy(raw['claims'][0]), id=identifier) for identifier in ('C2', 'C3'))
    if defect == 'missing_study_result':
        raw['claims'][1]['kind'] = 'reported_finding'
    else:
        raw['claims'][1]['uncertainty'] = dict(raw['claims'][1]['uncertainty'], score=3)
    engine.write(tmp_path/'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    mechanical = payload['mechanical_audit']
    assert not mechanical['pass'] and mechanical['claim_blocking_issues'] == [] and list(mechanical['claim_issues']) == ['C2']
    monkeypatch.setattr(engine, 'scientific_session', lambda *a, **k: (audit_for(payload), {}))
    final = correction_runtime.verify(tmp_path, payload, manifest, 'tools', 'synthetic')
    assert corrections.targets(payload, final['independent_audit']) == ['C2']
    assert [c['id'] for c in final['claims']] == ['C1', 'C3']
    assert [(r['claim']['id'], r['reason']) for r in final['withheld_claims']] == [
        ('C2', 'Claim record checks failed: ' + '; '.join(mechanical['claim_issues']['C2']))]
    assert final['verification']['run_issues'] == [] and not final['verification']['failure']


def legacy_study():
    return {'id': 'S1', 'citation': 'Synthetic 2026 study', 'subject': 'participants', 'subject_count': None,
            'reports': [{'reference_id': 'W1', 'status': 'confirmed', 'basis': 'Single report.', 'passage_ids': []}],
            'characteristics': {**{name: None for name in ('design', 'setting', 'population', 'sample_size', 'follow_up', 'funding')},
                                'allocation': {'value': 'unclear', 'basis': 'The report does not say.', 'passage_ids': []}},
            'groups': [], 'planned_variables': [], 'shared_with': [], 'registrations': []}


def test_an_investigation_saved_before_report_kinds_is_still_read(tmp_path):
    from jsonschema import Draft202012Validator
    from canary.coverage_runtime import _accept_completion, _complete_research
    from test_clarification import investigation
    legacy = dict(investigation(None), studies=[legacy_study()])
    strict = engine.protocol.investigation_schema()
    assert not Draft202012Validator(strict).is_valid(legacy)
    assert Draft202012Validator(engine.protocol.saved_schema(strict)).is_valid(legacy)
    assert strict['properties']['studies']['items']['properties']['reports']['items']['required'][1] == 'kind'
    saved = tmp_path / 'investigation.json'
    engine.write(saved, legacy)
    assert _complete_research(saved, tmp_path / 'research-response.json', strict) == (
        legacy, 'Canary used the saved investigation because research-response.json was missing.')
    data = saved.read_bytes()
    (tmp_path / 'research-completion.json').write_text(json.dumps(
        {'file': 'investigation.json', 'sha256': hashlib.sha256(data).hexdigest()}))
    state = _accept_completion(tmp_path / 'research-completion.json', saved, tmp_path / 'accepted.json', 'investigation.json', strict)
    assert state['problem'] is None and (tmp_path / 'accepted.json').read_bytes() == data
    (tmp_path / 'run').mkdir()
    payload, _ = prepared(tmp_path / 'run')
    check = audit_validation.bind(payload, audit_for(payload, 'correction_needed'))
    continued = response(payload)
    continued['investigation']['studies'] = [legacy_study()]
    proposed, _ = corrections.apply(payload, check, continued)
    assert 'kind' not in proposed['studies'][0]['reports'][0]
