import json

import pytest

from test_verified_exports import finish

from canary import bundle_connectors, claim_envelopes, contribution_editions, research_bundle, sealed_envelopes

pytest_plugins = ['test_review_decisions_api']


def test_a_run_sealed_after_the_switch_sends_edition_1_under_1_6_with_its_envelopes(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    before = bundle_connectors.resolvent(workspace)
    sealed_envelopes.attach(workspace)
    sent = bundle_connectors.resolvent(workspace)
    assert before['schema_version'] == '1.0' and 'edition' not in before
    assert sent['schema_version'] == '1.6'
    assert sent['method_metadata']['destination_contract_revision'] == sealed_envelopes.RESOLVENT_REVISION
    assert sent['edition'] == {'number': 1, 'replaces_sha256': None}
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['with_envelope'] >= 1
    assert any('envelope' in claim for claim in sent['claims'])
    assert sent.get('studies', None) != []
    assert {k: v for k, v in sent.items() if k not in ('schema_version', 'edition', 'claims', 'studies', 'method_metadata', 'result')} \
        == {k: v for k, v in before.items() if k not in ('schema_version', 'claims', 'method_metadata', 'result')}
    bundle = json.loads(sent['result']['artifacts'][0]['content'])
    assert sealed_envelopes.NAME in {a['path'] for a in bundle['artifacts']}
    assert [c['statement'] for c in sent['claims']] == [c['statement'] for c in before['claims']]
    inventory = {a['path'] for a in research_bundle.read(workspace)['artifacts']}
    assert sealed_envelopes.NAME in inventory


def test_a_builder_failure_still_seals_edition_1_under_1_6_and_lists_the_reason(tmp_path, monkeypatch):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)

    def broken(*args, **kwargs):
        raise RuntimeError('builder broke')
    monkeypatch.setattr(claim_envelopes, 'read', broken)
    sealed_envelopes.attach(workspace)
    sent = bundle_connectors.resolvent(workspace)
    assert sent['schema_version'] == '1.6' and sent['edition'] == {'number': 1, 'replaces_sha256': None}
    assert not any('envelope' in claim for claim in sent['claims'])
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is False and 'RuntimeError: builder broke' in status['reason']
    assert sealed_envelopes.NOT_BUILT in sent['result']['limitations']


def test_envelopes_that_cannot_be_mapped_are_left_out_and_named(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    sealed_envelopes.attach(workspace)
    path = workspace / sealed_envelopes.NAME
    found = json.loads(path.read_text())
    found['claims'][0]['claim_id'] = 'C-UNKNOWN'
    found['claims'][0]['envelope'] = found['claims'][0]['envelope'] or {}
    path.write_text(json.dumps(found))
    research_bundle.seal(workspace)
    sent = bundle_connectors.resolvent(workspace)
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is False and 'C-UNKNOWN' in status['reason']
    assert not any('envelope' in claim for claim in sent['claims'])


def test_a_run_sealed_before_the_switch_keeps_its_1_0_edition_1(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    before = bundle_connectors.compact(bundle_connectors.resolvent(workspace))
    assert before['schema_version'] == '1.0'
    assert bundle_connectors.compact(bundle_connectors.resolvent(workspace)) == before


def sealed_run(workspace):
    workspace.mkdir(exist_ok=True)
    finish(workspace)
    sealed_envelopes.attach(workspace)
    return workspace


def stored(workspace):
    from test_contribution_editions import editions
    return editions(workspace)


def test_a_correction_edition_replaces_its_predecessor_by_digest_and_carries_rebuilt_envelopes(tmp_path):
    from test_contribution_editions import correction, document, record, revised

    from canary import contribution_editions, review_history
    workspace = sealed_run(tmp_path / 'run')
    record(workspace, correction('Corrected value', revised()))
    first, second = stored(workspace)
    sent = document(second['body'])
    assert first['body'] == contribution_editions.sealed_bytes(workspace)
    assert sent['schema_version'] == '1.6'
    assert sent['edition'] == {'number': 2, 'replaces_sha256': sealed_envelopes.digest(json.loads(first['body']))}
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['built_at'] == 'correction'
    assert all('envelope' in claim for claim in sent['claims'])
    assert 'provenance' not in sent['method_metadata']['contribution_edition']
    assert first['envelopes_sha256'] and second['envelopes_sha256']
    with review_history._connect(workspace / review_history.NAME, mode='ro') as db:
        kept = json.loads(contribution_editions.envelope_set(db, 2)['body'])
    assert kept['edition'] == {'number': 2, 'sha256': second['sha256']}


@pytest.mark.parametrize('protocol', ['1.4', '1.5'])
def test_a_run_sealed_under_an_older_protocol_keeps_edition_1_and_its_corrections_follow_under_1_6(tmp_path, monkeypatch,
                                                                                              protocol):
    from test_contribution_editions import correction, document, record, revised

    from canary import contribution_editions, review_history
    with monkeypatch.context() as patched:
        patched.setattr(sealed_envelopes, 'PROTOCOL', protocol)
        workspace = sealed_run(tmp_path / 'run')
    sealed = contribution_editions.sealed_bytes(workspace)
    first = json.loads(sealed)
    assert first['schema_version'] == protocol and first['method_metadata']['claim_envelopes']['protocol'] == protocol
    assert first['method_metadata']['destination_contract_revision'] == sealed_envelopes.REVISIONS[protocol]
    assert all('envelope' in claim for claim in first['claims'])
    replaced = record(workspace, correction('Corrected value', revised()))
    last = review_history.edition(workspace)['last_entry']
    review_history.append(workspace, correction('Corrected again', revised('Revised twice.'), status='modified'),
                          request_id='r2', expected_last_entry=last, replaces=replaced)
    rows = stored(workspace)
    assert [document(row['body'])['schema_version'] for row in rows] == [protocol, '1.6', '1.6']
    assert [document(row['body'])['method_metadata']['destination_contract_revision'] for row in rows] == \
        [sealed_envelopes.REVISIONS[protocol], sealed_envelopes.RESOLVENT_REVISION, sealed_envelopes.RESOLVENT_REVISION]
    assert rows[0]['body'] == sealed and contribution_editions.unlinked(rows) == []
    assert document(rows[1]['body'])['edition']['replaces_sha256'] == sealed_envelopes.digest(first)


def test_edition_1_keeps_the_receiver_revision_it_was_sealed_under_when_canary_moves_its_pin(tmp_path, monkeypatch):
    from test_contribution_editions import correction, document, record, revised

    from canary import contribution_editions, review_history
    from canary import research_bundle as bundle_store
    old = sealed_envelopes.SEALED_REVISIONS['1.6']
    with monkeypatch.context() as patched:
        patched.setattr(sealed_envelopes, 'REVISIONS', dict(sealed_envelopes.REVISIONS, **{'1.6': old}))
        before = sealed_run(tmp_path / 'before')
    path = before / sealed_envelopes.NAME
    found = json.loads(path.read_text())
    assert found.pop('destination_contract_revision') == old
    with review_history.locked(before):
        path.write_text(json.dumps(found, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
        bundle_store._seal(before, 'finished')
    recorded = sealed_run(tmp_path / 'recorded')
    assert json.loads((recorded / sealed_envelopes.NAME).read_text())['destination_contract_revision'] == \
        sealed_envelopes.RESOLVENT_REVISION
    first = {run: contribution_editions.sealed_bytes(run) for run in (before, recorded)}
    assert json.loads(first[before])['method_metadata']['destination_contract_revision'] == old
    later = 'f' * 40
    monkeypatch.setattr(sealed_envelopes, 'REVISIONS', dict(sealed_envelopes.REVISIONS, **{'1.6': later}))
    for run, pin in ((before, old), (recorded, sealed_envelopes.RESOLVENT_REVISION)):
        assert contribution_editions.sealed_bytes(run) == first[run]
        replaced = record(run, correction('Corrected value', revised()))
        last = review_history.edition(run)['last_entry']
        review_history.append(run, correction('Corrected again', revised('Revised twice.'), status='modified'),
                              request_id='r2', expected_last_entry=last, replaces=replaced)
        rows = stored(run)
        assert rows[0]['body'] == first[run] and contribution_editions.unlinked(rows) == []
        assert [document(r['body'])['method_metadata']['destination_contract_revision'] for r in rows] == [pin, later, later]
        assert document(rows[1]['body'])['edition']['replaces_sha256'] == sealed_envelopes.digest(json.loads(first[run]))
        assert 'destination_contract_revision' not in json.loads(
            contribution_editions.sealed_set(run, first[run])['body'])


def test_a_correction_built_by_another_builder_names_both_reasons_and_both_fingerprints(tmp_path, monkeypatch):
    from test_contribution_editions import correction, document, record, revised

    from canary import contribution_editions
    workspace = sealed_run(tmp_path / 'run')
    before = contribution_editions.builder()
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(before, builder_sha256='f' * 64))
    record(workspace, correction('Corrected value', revised()))
    sent = document(stored(workspace)[1]['body'])
    entry = stored(workspace)[1]['last_entry']
    assert sent['method_metadata']['contribution_edition']['provenance'] == {
        'reasons': ['value corrections recorded', 'envelope builder changed'], 'entry_ids': [entry],
        'recorded_by': dict(before, builder_sha256='f' * 64),
        'builder_sha256': {'previous': before['builder_sha256'], 'current': 'f' * 64}}
    assert sent['method_metadata']['claim_envelopes']['builder']['builder_sha256'] == 'f' * 64


def test_a_builder_failure_at_a_correction_records_the_decision_and_lists_the_touched_claims(tmp_path, monkeypatch):
    from test_contribution_editions import correction, document, record, revised
    workspace = sealed_run(tmp_path / 'run')

    def broken(*args, **kwargs):
        raise RuntimeError('builder broke')
    monkeypatch.setattr(claim_envelopes, 'read', broken)
    entry = record(workspace, correction('Corrected value', revised()))
    first, second = stored(workspace)
    assert second['last_entry'] == entry and second['envelopes_sha256'] is None
    sent = document(second['body'])
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is False and 'RuntimeError: builder broke' in status['reason']
    assert status['not_sent'] == [{'claim_id': 'c1', 'reason': status['reason']}]
    assert not any('envelope' in claim for claim in sent['claims'])
    assert sealed_envelopes.NOT_BUILT in sent['result']['limitations']
    assert sent['edition']['replaces_sha256'] == sealed_envelopes.digest(json.loads(first['body']))


def test_a_failed_rebuild_keeps_the_envelopes_of_claims_the_correction_did_not_touch(tmp_path):
    from canary import contribution_editions
    workspace = sealed_run(tmp_path / 'run')
    prior = bundle_connectors.resolvent(workspace)
    failure = {'protocol': '1.4', 'failure': {'error': 'RuntimeError: builder broke'}}
    kept = sealed_envelopes.embed(prior, failure, contribution_editions.builder(), 'correction', kept=prior, touched=set())
    assert kept['claims'] == prior['claims'] and kept.get('studies') == prior.get('studies')
    assert kept['method_metadata']['claim_envelopes']['not_sent'] == []
    dropped = sealed_envelopes.embed(prior, failure, contribution_editions.builder(), 'correction', kept=prior,
                                     touched={'c1'})
    assert [c['claim_id'] for c in dropped['method_metadata']['claim_envelopes']['not_sent']] == ['c1']


def test_an_unchanged_rebuild_of_a_sealed_1_6_edition_makes_no_new_edition(tmp_path, review_client):
    import jsonschema

    from canary import api_contract, mcp_server, runs
    client, registry, _, _ = review_client
    workspace = sealed_run(tmp_path / 'review')
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    served = client.get(route + '/claim-envelopes').json()
    catalog = mcp_server.tool_catalog(api_contract.document())
    jsonschema.validate(served, catalog['canary_claim_envelopes']['tool'].outputSchema)
    assert served['edition']['number'] == 1 and served['last_entry'] is None
    assert served['sent']['built'] is True and served['sent']['built_at'] == 'sealing'
    assert 'error' not in served['built']['export']
    made = client.post(route + '/claim-envelopes/rebuild', json={}).json()
    jsonschema.validate(made, catalog['canary_rebuild_claim_envelopes']['tool'].outputSchema)
    assert made['rebuild'] == {'outcome': 'unchanged', 'reasons': []}
    assert {k: v for k, v in made.items() if k != 'rebuild'} == client.get(route + '/claim-envelopes').json()
    assert [e['number'] for e in client.get(route + '/contribution-editions').json()['editions']] == [1]


def test_a_rebuild_after_a_sealing_failure_sends_the_envelopes_as_edition_2(tmp_path, review_client, monkeypatch):
    from test_contribution_editions import document

    from canary import runs
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    original = claim_envelopes.read
    monkeypatch.setattr(claim_envelopes, 'read', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('builder broke')))
    sealed_envelopes.attach(workspace)
    monkeypatch.setattr(claim_envelopes, 'read', original)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    unbuilt = client.get(route + '/claim-envelopes')
    assert unbuilt.status_code == 409 and unbuilt.json()['code'] == 'envelopes_not_built'
    assert unbuilt.json()['error'].startswith('Contribution edition 1 was sent without claim envelopes. The envelope '
                                              'builder failed: RuntimeError: builder broke. Rebuild them')
    assert unbuilt.json()['sent']['built'] is False and unbuilt.json()['sent']['edition'] == 1
    made = client.post(route + '/claim-envelopes/rebuild', json={}).json()
    assert made['rebuild']['outcome'] == 'new_edition'
    assert made['sent']['edition'] == 2 and made['sent']['built'] is True
    assert 'envelopes not sent with this edition' in made['rebuild']['reasons']
    first = client.get(route + '/contribution-editions/1').content
    sent = document(client.get(route + '/contribution-editions/2').content)
    assert sent['edition'] == {'number': 2, 'replaces_sha256': sealed_envelopes.digest(json.loads(first))}
    assert sent['method_metadata']['claim_envelopes']['built'] is True
    assert sent['method_metadata']['claim_envelopes']['built_at'] == 'rebuild'
    assert all('envelope' in claim for claim in sent['claims'])
    assert sealed_envelopes.NOT_BUILT not in sent['result']['limitations']


def test_the_served_envelopes_say_what_the_latest_edition_sends(tmp_path, monkeypatch):
    from test_contribution_editions import correction, record, revised

    from canary import review_history
    workspace = sealed_run(tmp_path / 'run')
    *_, found = review_history.envelope_snapshot(workspace)
    assert found['edition']['number'] == 1 and found['sent']['edition'] == 1 and found['sent']['built'] is True
    monkeypatch.setattr(claim_envelopes, 'read', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('builder broke')))
    record(workspace, correction('Corrected value', revised()))
    *_, found = review_history.envelope_snapshot(workspace)
    assert found['edition']['number'] == 1 and found['built']['latest_edition'] == 2
    assert found['sent']['edition'] == 2 and found['sent']['built'] is False
    assert [c['claim_id'] for c in found['sent']['not_sent']] == ['c1']


def retained_run(workspace):
    from canary import compact_bundle
    sealed_run(workspace)
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    return workspace


def correct(workspace, store=None):
    from test_contribution_editions import correction, revised

    from canary import review_history
    last = review_history.edition(workspace, store=store)['last_entry']
    return review_history.append(workspace, correction('Corrected value', revised()), request_id='r1',
                                 expected_last_entry=last, store=store)


def latest_sent(workspace, store=None):
    from test_contribution_editions import document

    from canary import review_history
    return document(review_history.contribution_rows(workspace, store=store, numbers=[-1])[0]['body'])


def test_a_correction_of_a_retained_run_reads_its_appendix_through_the_decision_transaction(tmp_path, monkeypatch):
    from canary import review_history
    workspace = retained_run(tmp_path / 'run')

    def outside(*args, **kwargs):
        raise AssertionError('the appendix was read outside the decision transaction')
    monkeypatch.setattr(review_history, 'retained_methods', outside)
    correct(workspace)
    status = latest_sent(workspace)['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['built_at'] == 'correction'


def test_a_correction_of_an_imported_retained_run_finishes_and_builds_its_envelopes(tmp_path):
    import threading
    workspace = retained_run(tmp_path / 'run')
    store = tmp_path / 'service' / 'review-decisions'
    outcome = []
    worker = threading.Thread(target=lambda: outcome.append(correct(workspace, store)), daemon=True)
    worker.start()
    worker.join(60)
    assert outcome, 'recording the correction did not finish'
    status = latest_sent(workspace, store)['method_metadata']['claim_envelopes']
    assert status['built'] is True


def test_a_retained_archive_carries_the_sealed_envelopes_and_its_copy_can_be_corrected(tmp_path):
    import zipfile

    from canary import contribution_editions
    workspace = retained_run(tmp_path / 'run')
    target = tmp_path / 'run.zip'
    research_bundle.archive(workspace, target)
    with zipfile.ZipFile(target) as archive:
        assert sealed_envelopes.NAME in archive.namelist()
        copy = tmp_path / 'copy'
        archive.extractall(copy)
    store = tmp_path / 'service' / 'review-decisions'
    assert sealed_envelopes.sealed(copy) == sealed_envelopes.sealed(workspace)
    correct(copy, store)
    from test_contribution_editions import document

    from canary import review_history
    first, second = review_history.contribution_rows(copy, store=store)
    assert first['envelopes_sha256'] and second['envelopes_sha256']
    assert document(second['body'])['edition']['replaces_sha256'] == sealed_envelopes.digest(json.loads(first['body']))
    assert contribution_editions.sealed_set(copy, first['body']) is not None


def test_a_retained_copy_without_its_sealed_set_still_records_a_correction(tmp_path):
    workspace = retained_run(tmp_path / 'run')
    (workspace / sealed_envelopes.NAME).unlink()
    correct(workspace)
    sent = latest_sent(workspace)
    assert sent['edition']['number'] == 2 and sent['method_metadata']['claim_envelopes']['built'] is True


def graph(**changes):
    base = {'protocol_outcomes': [], 'claims': [
        {'id': 'C1', 'study_result_ids': ['R1']},
        {'id': 'C2', 'study_result_ids': ['R2']},
        {'id': 'C3', 'study_result_ids': ['R3']},
        {'id': 'C4', 'study_result_ids': []}],
        'study_results': [{'id': 'R1', 'study_id': 'S1'}, {'id': 'R2', 'study_id': 'S2'},
                          {'id': 'R3', 'study_id': 'S3'}],
        'studies': [{'id': 'S1'}, {'id': 'S2', 'shared_with': [{'study_id': 'S3'}]}, {'id': 'S3'}],
        'syntheses': [{'id': 'X1', 'claim_ids': ['C4'], 'study_result_ids': ['R1']}]}
    for name, rows in changes.items():
        base[name] = rows
    return base


def test_a_failed_rebuild_counts_claims_reached_through_a_synthesis_or_a_shared_study_as_touched():
    prior = graph()
    studies = [{'id': 'S1', 'characteristics': {'population': 'adults'}}, *prior['studies'][1:]]
    assert sealed_envelopes.affected(prior, graph(studies=studies)) == {'C1', 'C4'}
    shared = [*prior['studies'][:2], {'id': 'S3', 'characteristics': {'population': 'children'}}]
    assert sealed_envelopes.affected(prior, graph(studies=shared)) == {'C2', 'C3'}
    results = [*prior['study_results'][:2], {'id': 'R3', 'study_id': 'S3', 'fields': {'value': '2'}}]
    assert sealed_envelopes.affected(prior, graph(study_results=results)) == {'C2', 'C3'}
    assert sealed_envelopes.affected(prior, graph(protocol_outcomes=[{'name': 'Mortality'}])) is None
    assert sealed_envelopes.affected(prior, graph()) == set()


@pytest.mark.resolvent_refuses
def test_a_failed_rebuild_keeps_only_the_studies_the_kept_envelopes_name():
    from canary import contribution_editions
    previous = {'schema_version': '1.4', 'result': {'limitations': []}, 'method_metadata': {},
                'claims': [{'id': 'c1', 'uncertainty': 'medium', 'envelope': {'design': {'study_ids': ['K1']}}},
                           {'id': 'c2', 'uncertainty': 'medium', 'envelope': {'design': {'study_ids': ['K2']}}}],
                'studies': [{'id': 'K1', 'sharing': [{'study_id': 'K3'}]}, {'id': 'K2'}, {'id': 'K3'}]}
    failure = {'protocol': '1.4', 'failure': {'error': 'RuntimeError: builder broke'}}
    sent = sealed_envelopes.embed(previous, failure, contribution_editions.builder(), 'correction', kept=previous,
                                  touched={'c2'})
    assert [s['id'] for s in sent['studies']] == ['K1', 'K3']
    assert [c['claim_id'] for c in sent['method_metadata']['claim_envelopes']['not_sent']] == ['c2']


@pytest.mark.resolvent_refuses
def test_a_later_edition_of_a_1_4_run_is_sent_under_1_6_and_its_protocol_alone_is_no_change():
    from canary import contribution_editions
    previous = {'schema_version': '1.4', 'result': {'limitations': []},
                'method_metadata': {'destination_contract_revision': '2a43775b0f15a422c87ed86a6f32cdc79d2ed845'},
                'claims': [{'id': 'c1', 'uncertainty': 'medium', 'envelope': {'design': {'study_ids': ['K1']}}}],
                'studies': [{'id': 'K1'}]}
    failure = {'protocol': '1.4', 'failure': {'error': 'RuntimeError: builder broke'}}
    sent = sealed_envelopes.embed(previous, failure, contribution_editions.builder(), 'rebuild', kept=previous,
                                  touched=set())
    assert sent['schema_version'] == '1.6' and sealed_envelopes.protocol(sent) and sealed_envelopes.protocol(previous)
    assert sent['method_metadata']['destination_contract_revision'] == sealed_envelopes.RESOLVENT_REVISION
    assert sent['claims'][0]['envelope'] == previous['claims'][0]['envelope']
    older = json.loads(json.dumps(sent))
    older['method_metadata']['claim_envelopes']['protocol'] = '1.4'
    assert contribution_editions._sent_part(older) == contribution_editions._sent_part(sent)


def test_a_builder_failure_naming_a_local_path_keeps_the_edition_downloadable(tmp_path, monkeypatch):
    from canary import contribution_editions
    workspace = sealed_run(tmp_path / 'run')

    def broken(*args, **kwargs):
        raise FileNotFoundError(f'{workspace}/missing.json')
    monkeypatch.setattr(claim_envelopes, 'read', broken)
    correct(workspace)
    status = latest_sent(workspace)['method_metadata']['claim_envelopes']
    assert status['built'] is False and str(workspace) not in json.dumps(status)
    assert status['reason'].startswith('The envelope builder failed: FileNotFoundError (its message names a local path')
    assert contribution_editions.body(workspace, 2)


def test_a_correction_with_a_new_builder_lists_its_provenance_within_the_published_schema(tmp_path, review_client,
                                                                                           monkeypatch):
    import jsonschema

    from canary import api_contract, contribution_editions, mcp_server, runs
    client, registry, _, _ = review_client
    workspace = sealed_run(tmp_path / 'review')
    before = contribution_editions.builder()
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(before, builder_sha256='f' * 64))
    correct(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    listed = client.get(f'/api/runs/{key}/contribution-editions').json()
    tool = mcp_server.tool_catalog(api_contract.document())['canary_contribution_editions']
    jsonschema.validate(listed, tool['tool'].outputSchema)
    assert listed['editions'][1]['provenance']['reasons'] == ['value corrections recorded', 'envelope builder changed']


def rebuild(workspace):
    from canary import review_history
    edition, editions, _, _ = review_history.envelope_snapshot(workspace)
    found = sealed_envelopes.build(workspace, edition['entries'], edition['last_entry'], editions=editions)
    return review_history.keep_envelopes(workspace, found, expected_last_entry=edition['last_entry'],
                                         expected_edition=editions[-1]['number'] if editions else 1)


def test_a_reason_only_change_makes_no_edition_and_serves_the_current_wording(tmp_path):
    from test_claim_envelopes import ASSERTION, envelope_decision

    from canary import review_history
    workspace = sealed_run(tmp_path / 'run')
    first = review_history.append(workspace, envelope_decision({'assertion': ASSERTION}), request_id='r1',
                                  expected_last_entry=review_history.edition(workspace)['last_entry'])
    made = rebuild(workspace)
    assert made['rebuild']['outcome'] == 'new_edition' and made['edition']['number'] == 2
    assert made['claims'][0]['decision']['reason'] == 'The statement compares two arms.'
    reworded = dict(envelope_decision({'assertion': ASSERTION}, status='modified'), reason='The two arms are compared.')
    second = review_history.append(workspace, reworded, request_id='r2', expected_last_entry=first, replaces=first)
    checked = rebuild(workspace)
    assert checked['rebuild'] == {'outcome': 'unchanged', 'reasons': []}
    assert [row['number'] for row in stored(workspace)] == [1, 2]
    assert checked['built']['checked_through'] == second and checked['built']['decisions_since'] == []
    *_, served = review_history.envelope_snapshot(workspace)
    row = served['claims'][0]
    assert row['decision']['reason'] == 'The two arms are compared.' and row['decision']['entry_id'] == second
    assert row['stored_decision']['entry_id'] == first
    assert served['decision_text']['stored_as_of_edition'] == 2
    assert served['built']['checked_through'] == second and served['built']['decisions_since'] == []


def test_a_builder_change_that_alters_nothing_sent_makes_no_edition(tmp_path, monkeypatch):
    from canary import contribution_editions
    workspace = sealed_run(tmp_path / 'run')
    before = contribution_editions.builder()
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(before, builder_sha256='e' * 64))
    made = rebuild(workspace)
    assert made['rebuild'] == {'outcome': 'unchanged', 'reasons': []}
    assert [row['number'] for row in stored(workspace)] == [1]
    assert made['built']['older_builder'] is False


def test_a_failed_rebuild_marks_a_claim_when_any_row_sharing_an_id_changes_or_another_part_differs():
    prior = graph(study_results=[*graph()['study_results'], {'id': 'R2', 'study_id': 'S2', 'fields': {'value': '1'}}])
    changed = [*graph()['study_results'], {'id': 'R2', 'study_id': 'S2', 'fields': {'value': '9'}}]
    assert sealed_envelopes.affected(prior, graph(study_results=changed)) == {'C2', 'C3'}
    assert sealed_envelopes.affected(graph(), dict(graph(), references=[{'id': 'W1'}])) is None


def test_a_mapping_failure_naming_a_local_path_is_sent_as_its_type(tmp_path, monkeypatch):
    from canary import contribution_editions, contribution_envelopes
    workspace = sealed_run(tmp_path / 'run')

    def unmapped(*args, **kwargs):
        raise KeyError(f'{workspace}/study.json')
    monkeypatch.setattr(contribution_envelopes, 'prepare_each', unmapped)
    correct(workspace)
    status = latest_sent(workspace)['method_metadata']['claim_envelopes']
    assert status['built'] is False and str(workspace) not in json.dumps(status)
    assert contribution_editions.body(workspace, 2)


def test_a_check_by_new_code_names_the_code_that_built_the_stored_set(tmp_path, monkeypatch):
    from canary import contribution_editions, review_history
    workspace = sealed_run(tmp_path / 'run')
    before = contribution_editions.builder()
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(before, builder_sha256='e' * 64))
    rebuild(workspace)
    *_, served = review_history.envelope_snapshot(workspace)
    assert served['built']['builder_sha256'] == 'e' * 64 and served['built']['older_builder'] is False
    assert served['built']['set_builder_sha256'] == before['builder_sha256']


def test_one_envelope_that_cannot_be_mapped_leaves_the_others_sent(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    sealed_envelopes.attach(workspace)
    path = workspace / sealed_envelopes.NAME
    found = json.loads(path.read_text())
    found['claims'].append(dict(found['claims'][0], claim_id='C-UNKNOWN'))
    path.write_text(json.dumps(found))
    research_bundle.seal(workspace)
    sent = bundle_connectors.resolvent(workspace)
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['with_envelope'] == 1 and 'not_sent' not in status
    assert [row['canary_claim_id'] for row in status['unmapped']] == ['C-UNKNOWN']
    assert 'C-UNKNOWN' in status['unmapped'][0]['reason']
    assert sealed_envelopes.NOT_MAPPED in sent['result']['limitations']
    assert sealed_envelopes.NOT_MAPPED not in sealed_envelopes.bare(sent)['result']['limitations']


def test_sealing_holds_the_bundle_lock_while_the_envelopes_are_built(tmp_path, monkeypatch):
    import fcntl
    import os
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    original = claim_envelopes.read
    held = []

    def probe(*args, **kwargs):
        fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append(False)
        except BlockingIOError:
            held.append(True)
        finally:
            os.close(fd)
        return original(*args, **kwargs)
    monkeypatch.setattr(claim_envelopes, 'read', probe)
    sealed_envelopes.attach(workspace)
    assert held == [True]


def test_a_run_whose_edition_1_was_stored_before_attaching_keeps_it(tmp_path):
    from canary import review_history
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    correct(workspace)
    first = stored(workspace)[0]['body']
    sealed_envelopes.attach(workspace)
    assert not (workspace / sealed_envelopes.NAME).exists()
    assert contribution_editions_sealed(workspace) == first
    assert review_history.contribution_rows(workspace)[0]['body'] == first


def contribution_editions_sealed(workspace):
    from canary import contribution_editions
    return contribution_editions.sealed_bytes(workspace)


def test_the_editions_list_gives_each_1_6_editions_record_and_envelopes(tmp_path):
    from canary import contribution_editions, review_history
    workspace = sealed_run(tmp_path / 'run')
    correct(workspace)
    one, two = (contribution_editions.summary(row) for row in review_history.contribution_rows(workspace))
    assert one['protocol'] == two['protocol'] == '1.6'
    assert one['edition'] == {'number': 1, 'replaces_sha256': None}
    assert two['edition']['replaces_sha256'] == sealed_envelopes.digest(
        json.loads(review_history.contribution_rows(workspace)[0]['body']))
    assert two['envelopes']['built_at'] == 'correction'


def test_a_fingerprint_that_cannot_be_read_does_not_refuse_a_decision(tmp_path, monkeypatch):
    from canary import contribution_editions
    workspace = sealed_run(tmp_path / 'run')

    def unreadable():
        raise PermissionError('package file unreadable')
    monkeypatch.setattr(contribution_editions, 'builder', unreadable)
    correct(workspace)
    assert latest_sent(workspace)['edition']['number'] == 2


def test_an_import_whose_1_4_editions_do_not_follow_one_another_is_refused(tmp_path):
    import sqlite3

    import pytest

    from canary import contribution_editions, review_history
    workspace, store = sealed_run(tmp_path / 'run'), tmp_path / 'service'
    correct(workspace)
    rows = review_history.contribution_rows(workspace)
    assert contribution_editions.unlinked(rows) == []
    for field, value in (('number', 3), ('replaces_sha256', 'f' * 64)):
        document = json.loads(rows[1]['body'])
        document['edition'][field] = value
        assert contribution_editions.unlinked([rows[0], dict(rows[1], body=json.dumps(document).encode())])
    document = json.loads(rows[0]['body'])
    document['edition']['replaces_sha256'] = 'f' * 64
    assert contribution_editions.unlinked([dict(rows[0], body=json.dumps(document).encode())])
    document = json.loads(rows[1]['body'])
    document['edition']['replaces_sha256'] = 'f' * 64
    body = json.dumps(document).encode()
    with sqlite3.connect(workspace / review_history.NAME) as db:
        db.execute(f'UPDATE {contribution_editions.TABLE} SET body = ?, sha256 = ? WHERE number = 2',
                   (body, contribution_editions._sha(body)))
        db.execute('DELETE FROM envelope_sets WHERE number = 2')
    with pytest.raises(review_history.ReviewStorageError, match='edition 2 does not name'):
        review_history.import_history(workspace, store)


def test_a_merged_import_whose_new_1_4_edition_does_not_follow_is_refused(tmp_path):
    import sqlite3

    import pytest

    from canary import contribution_editions, review_history
    workspace, store = sealed_run(tmp_path / 'run'), tmp_path / 'service'
    correct(workspace)
    review_history.import_history(workspace, store)
    last = review_history.edition(workspace)['last_entry']
    from test_contribution_editions import correction, revised
    review_history.append(workspace, correction('Corrected again', revised('Revised twice.')), request_id='r2',
                          expected_last_entry=last)
    rows = review_history.contribution_rows(workspace)
    document = json.loads(rows[2]['body'])
    document['edition']['replaces_sha256'] = 'f' * 64
    body = json.dumps(document).encode()
    with sqlite3.connect(workspace / review_history.NAME) as db:
        db.execute(f'UPDATE {contribution_editions.TABLE} SET body = ?, sha256 = ? WHERE number = 3',
                   (body, contribution_editions._sha(body)))
        db.execute('DELETE FROM envelope_sets WHERE number = 3')
    with pytest.raises(review_history.ReviewStorageError, match='edition 3 does not name'):
        review_history.import_history(workspace, store)
    assert len(review_history.contribution_rows(workspace, store=store)) == 2


def test_a_bad_study_no_claim_names_leaves_every_envelope_sent(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    sealed_envelopes.attach(workspace)
    path = workspace / sealed_envelopes.NAME
    found = json.loads(path.read_text())
    found['studies'].append({'id': 'unrelated-bad-study'})
    path.write_text(json.dumps(found))
    research_bundle.seal(workspace)
    sent = bundle_connectors.resolvent(workspace)
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['with_envelope'] == 1
    assert 'unrelated-bad-study' not in json.dumps(sent.get('studies'))
    assert [s['study_id'] for s in status['studies_left_out']] == ['unrelated-bad-study']
    assert 'unrelated-bad-study' in status['studies_left_out'][0]['reason']


def test_an_unreadable_earlier_edition_is_reported_not_raised():
    from canary import contribution_editions
    later = {'number': 2, 'body': json.dumps({'schema_version': '1.4', 'edition': {'number': 2,
                                                                                   'replaces_sha256': 'f' * 64}})}
    problems = contribution_editions.unlinked([{'number': 1, 'body': b'not json'}, later])
    assert problems == ['Contribution edition 1 cannot be read',
                        'Contribution edition 2 follows an edition that cannot be read']


def mapping_inputs(tmp_path):
    workspace = sealed_run(tmp_path / 'run')
    contribution = sealed_envelopes.bare(bundle_connectors.resolvent(workspace))
    found = json.loads((workspace / sealed_envelopes.NAME).read_text())
    return contribution, found


def test_two_claims_that_conflict_leave_the_first_sent(tmp_path):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    contribution['method_metadata']['id_map']['claims']['C2'] = contribution['method_metadata']['id_map']['claims']['C1']
    found['claims'].append(dict(found['claims'][0], claim_id='C2'))
    prepared, _, failed, left, issues = contribution_envelopes.prepare_each(contribution, found)
    assert list(failed) == ['C2'] and 'More than one envelope' in failed['C2']
    assert sum('envelope' in claim for claim in prepared['claims']) == 1 and left == {} and issues == []


def test_a_study_entry_that_is_not_a_record_is_left_out_with_its_reason(tmp_path):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    found['studies'].append(None)
    prepared, _, failed, left, _ = contribution_envelopes.prepare_each(contribution, found)
    assert failed == {} and sum('envelope' in claim for claim in prepared['claims']) == 1
    assert list(left) == [f"entry {len(found['studies'])}"] and 'no identifier' in next(iter(left.values()))


def test_an_unreadable_contribution_source_is_reported_without_dropping_envelopes(tmp_path):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    contribution['sources'].append(dict(contribution['sources'][0], id='broken-source', locator='not json'))
    prepared, _, failed, _, issues = contribution_envelopes.prepare_each(contribution, found)
    assert failed == {} and sum('envelope' in claim for claim in prepared['claims']) == 1
    assert issues == ['Cannot identify the paper for contribution source broken-source.']


def test_an_envelope_that_breaks_the_mapper_is_left_out_not_raised(tmp_path):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    contribution['method_metadata']['id_map']['claims']['C2'] = 'c-missing'
    found['claims'].append(dict(found['claims'][0], claim_id='C2', envelope=dict(found['claims'][0]['envelope'],
                                                                                   design=None)))
    _, _, failed, _, _ = contribution_envelopes.prepare_each(contribution, found)
    assert list(failed) == ['C2']


@pytest.mark.parametrize('entry', [None, 'C1', ['C1'], {'claim_id': 'C9'}, {'envelope': {}}, {'claim_id': ['C1'], 'envelope': {}}])
def test_a_claim_entry_that_is_not_a_claim_row_is_left_out_and_the_rest_sent(tmp_path, entry):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    found['claims'].insert(0, entry)
    prepared, _, failed, _, _ = contribution_envelopes.prepare_each(contribution, found)
    assert list(failed) == ['entry 1'] and 'not a claim row' in failed['entry 1']
    assert sum('envelope' in claim for claim in prepared['claims']) == 1
    shown = contribution_envelopes.preview(json.dumps(contribution).encode(), found)
    assert list(shown['not_mapped']) == ['entry 1'] and shown['partial'] is True and len(shown['claims']) == 1
    sent = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'rebuild')
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['with_envelope'] == 1
    assert [row['canary_claim_id'] for row in status['unmapped']] == ['entry 1']


def test_a_builder_that_fails_in_any_way_does_not_refuse_a_decision(tmp_path, monkeypatch):
    workspace = sealed_run(tmp_path / 'run')

    def broken():
        raise RuntimeError('builder broke')
    monkeypatch.setattr(contribution_editions, 'builder', broken)
    correct(workspace)
    sent = latest_sent(workspace)
    assert sent['edition']['number'] == 2
    assert sent['method_metadata']['contribution_edition']['provenance']['recorded_by']['error'] \
        == 'RuntimeError: builder broke'


def test_an_edition_whose_envelope_status_alone_would_change_is_not_carried(tmp_path):
    workspace = sealed_run(tmp_path / 'run')
    body = contribution_editions.sealed_bytes(workspace)
    found = json.loads((workspace / sealed_envelopes.NAME).read_text())
    made_by = contribution_editions.builder()
    assert contribution_editions.sent_envelopes(body, found, made_by)['carried'] is True
    found['claims'].append({'claim_id': 'C-ELSEWHERE', 'envelope': found['claims'][0]['envelope']})
    assert contribution_editions.sent_envelopes(body, found, made_by)['carried'] is False


def test_a_study_whose_id_is_not_text_is_left_out_and_every_claim_still_sent(tmp_path):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    found['studies'].append({'id': ['bad']})
    prepared, _, failed, left, _ = contribution_envelopes.prepare_each(contribution, found)
    assert failed == {} and sum('envelope' in claim for claim in prepared['claims']) == 1
    assert list(left) == ["['bad']"]
    sent = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'rebuild')
    assert sent['method_metadata']['claim_envelopes']['built'] is True


def test_a_null_envelope_row_with_an_id_that_is_not_text_does_not_drop_the_others(tmp_path):
    from canary import contribution_envelopes
    contribution, found = mapping_inputs(tmp_path)
    contribution['method_metadata']['id_map']['claims']['C2'] = 'c-missing'
    found['claims'] += [{'claim_id': ['x'], 'envelope': None}, dict(found['claims'][0], claim_id='C2')]
    prepared, _, failed, _, _ = contribution_envelopes.prepare_each(contribution, found)
    assert set(failed) == {f"entry {len(found['claims']) - 1}", 'C2'}
    assert sum('envelope' in claim for claim in prepared['claims']) == 1


@pytest.mark.resolvent_refuses
def test_a_kept_edition_whose_studies_or_names_are_not_text_still_keeps_its_envelopes(tmp_path):
    contribution, found = mapping_inputs(tmp_path)
    prior = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'sealing')
    prior['studies'] = [*prior.get('studies', []), {'id': ['bad']}, {'id': 'odd', 'sharing': [{'study_id': ['x']}]}]
    prior['claims'][0]['envelope']['assessments'] = [*prior['claims'][0]['envelope'].get('assessments', []),
                                                     {'study_id': ['x']}]
    failure = {'failure': {'error': 'RuntimeError: builder broke'}}
    kept = sealed_envelopes.embed(prior, failure, contribution_editions.builder(), 'correction', kept=prior, touched=set())
    assert sum('envelope' in claim for claim in kept['claims']) == 1


@pytest.mark.parametrize('body', [b'[]', b'"text"', b'3'])
def test_an_edition_that_is_json_but_not_a_record_is_reported_not_raised(body):
    assert contribution_editions.unlinked([{'number': 1, 'body': body}]) == ['Contribution edition 1 cannot be read']


def test_an_edition_that_returns_to_an_older_protocol_after_1_4_is_refused(tmp_path):
    from canary import review_history
    workspace = sealed_run(tmp_path / 'run')
    correct(workspace)
    rows = review_history.contribution_rows(workspace)
    older = dict(json.loads(rows[1]['body']), schema_version='1.0')
    older.pop('edition', None)
    problems = contribution_editions.unlinked([rows[0], dict(rows[1], body=json.dumps(older).encode())])
    assert problems == ['Contribution edition 2 follows a protocol 1.4 or later edition under an older protocol']


def test_the_receiver_proof_pins_each_export_to_its_protocol_and_checks_a_1_6_archive(tmp_path):
    import io

    from scripts.verify_resolvent_receiver import receiver_pin, verify_archive
    older = tmp_path / 'older'
    older.mkdir()
    finish(older)
    assert receiver_pin(bundle_connectors.export(older, 'resolvent')) == bundle_connectors.RESOLVENT_REVISION
    workspace = sealed_run(tmp_path / 'run')
    handoff = bundle_connectors.export(workspace, 'resolvent')
    assert handoff['schema_version'] == '1.6' and receiver_pin(handoff) == sealed_envelopes.RESOLVENT_REVISION
    assert handoff['method_metadata']['destination_contract_revision'] == sealed_envelopes.RESOLVENT_REVISION
    archive = io.BytesIO()
    research_bundle.archive(workspace, archive)
    assert verify_archive(research_bundle.read(workspace), archive.getvalue(), handoff) >= 1


def test_the_receiver_proof_refuses_an_earlier_receiver_for_a_1_6_export_before_writing(tmp_path, monkeypatch):
    import pytest

    from scripts import verify_resolvent_receiver as verifier
    workspace = sealed_run(tmp_path / 'run')
    handoff = bundle_connectors.export(workspace, 'resolvent')

    class Response:
        def __init__(self, value):
            self.value = value
            self.content = json.dumps(value).encode()

        def raise_for_status(self):
            return self

        def json(self):
            return self.value

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, path):
            if path.endswith('/bundle'):
                return Response({'bundle': research_bundle.read(workspace)})
            return Response(handoff)
    monkeypatch.setattr(verifier.httpx, 'Client', Client)
    monkeypatch.setattr(verifier.subprocess, 'check_output', lambda *a, **k: bundle_connectors.RESOLVENT_REVISION)
    receiver, output = tmp_path / 'receiver', tmp_path / 'output'
    receiver.mkdir()
    with pytest.raises(AssertionError, match=sealed_envelopes.RESOLVENT_REVISION):
        verifier.verify('http://api', 'run', receiver, tmp_path / 'decisions.json', output)
    assert not output.exists() and not list(receiver.iterdir())


def test_an_edition_keeps_the_relation_the_model_recorded_where_the_envelope_sends_comparative(tmp_path):
    contribution, found = mapping_inputs(tmp_path)
    found['claims'][0]['issues'] = [*found['claims'][0].get('issues', []),
                                    {'kind': 'relation_not_randomised', 'recorded': 'causal', 'sent': 'comparative', 'studies': [], 'results': []}]
    found['claims'][0]['envelope']['assertion']['relation'] = 'comparative'
    found['claims'].append({'claim_id': 'C9', 'envelope': None, 'reason': 'x',
                            'issues': [{'kind': 'relation_not_randomised', 'recorded': 'causal', 'sent': 'comparative', 'studies': [], 'results': []}]})
    sent = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'rebuild')
    local = contribution['method_metadata']['id_map']['claims'][found['claims'][0]['claim_id']]
    assert sent['method_metadata']['claim_envelopes']['relations'] == {local: 'causal'}
    (tmp_path / 'plain').mkdir()
    contribution, found = mapping_inputs(tmp_path / 'plain')
    sent = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'rebuild')
    assert 'relations' not in sent['method_metadata']['claim_envelopes']


@pytest.mark.resolvent_refuses
def test_a_kept_envelope_keeps_its_recorded_relation_and_a_malformed_row_is_left_out(tmp_path):
    previous = {'schema_version': '1.4', 'result': {'limitations': []},
                'method_metadata': {'claim_envelopes': {'relations': {'c1': 'causal', 'c2': 'causal'}}},
                'claims': [{'id': c, 'uncertainty': 'medium',
                            'envelope': {'design': {'study_ids': ['K1']}, 'assertion': {'relation': relation}}}
                           for c, relation in (('c1', 'comparative'), ('c2', 'comparative'), ('c3', 'causal'))],
                'studies': [{'id': 'K1'}]}
    previous['method_metadata']['claim_envelopes']['relations']['c3'] = 'causal'
    failure = {'protocol': '1.4', 'failure': {'error': 'RuntimeError: builder broke'}}
    sent = sealed_envelopes.embed(previous, failure, contribution_editions.builder(), 'correction', kept=previous,
                                  touched={'c2'})
    assert sent['method_metadata']['claim_envelopes']['relations'] == {'c1': 'causal'}
    assert sealed_envelopes.relation_problems(sent, failure) == []
    contribution, found = mapping_inputs(tmp_path)
    issue = {'kind': 'relation_not_randomised', 'recorded': 'causal', 'sent': 'comparative', 'studies': [], 'results': []}
    found['claims'] += [{'claim_id': ['C1'], 'envelope': None, 'issues': [issue]},
                        {'claim_id': 'C1', 'envelope': None, 'issues': 'not a list'},
                        {'claim_id': 'C1', 'envelope': None, 'issues': [dict(issue, recorded='correlational')]}]
    sent = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'rebuild')
    assert sent['method_metadata']['claim_envelopes']['built'] is True
    assert 'relations' not in sent['method_metadata']['claim_envelopes']


def related(tmp_path):
    contribution, found = mapping_inputs(tmp_path)
    found['claims'][0]['issues'] = [*found['claims'][0].get('issues', []),
                                    {'kind': 'relation_not_randomised', 'recorded': 'causal', 'sent': 'comparative', 'studies': [], 'results': []}]
    found['claims'][0]['envelope']['assertion']['relation'] = 'comparative'
    sent = sealed_envelopes.embed(contribution, found, contribution_editions.builder(), 'rebuild')
    local = contribution['method_metadata']['id_map']['claims'][found['claims'][0]['claim_id']]
    return sent, found, local


def test_every_alteration_of_the_relations_an_edition_records_is_refused(tmp_path):
    sent, found, local = related(tmp_path)
    assert sent['method_metadata']['claim_envelopes']['relations'] == {local: 'causal'}
    assert sealed_envelopes.relation_problems(sent, found) == []
    other = next(c['id'] for c in sent['claims'] if c['id'] != local) if len(sent['claims']) > 1 else 'c99'

    def relations(value):
        return lambda edition, _: edition['method_metadata']['claim_envelopes'].__setitem__('relations', value)

    def envelope(relation):
        def change(edition, _):
            claim = next(c for c in edition['claims'] if c['id'] == local)
            claim['envelope']['assertion']['relation'] = relation
        return change

    def set_relation(relation):
        def change(_, found):
            found['claims'][0]['envelope']['assertion']['relation'] = relation
        return change

    def issue_field(name, value):
        def change(_, found):
            next(i for i in found['claims'][0]['issues'] if i['kind'] == 'relation_not_randomised')[name] = value
        return change

    def unlisted(_, found):
        found['claims'][0]['issues'] = [i for i in found['claims'][0]['issues'] if i['kind'] != 'relation_not_randomised']
    mutations = {'an unknown relation': relations({local: 'correlational'}), 'a number': relations({local: 1}),
                 'comparative': relations({local: 'comparative'}), 'a list': relations([local]),
                 'a claim the edition lacks': relations({local: 'causal', other: 'causal'}),
                 'no relations': relations({}), 'an envelope sending causal': envelope('causal'),
                 'a set that lists none': unlisted, 'a set sending causal': set_relation('causal'),
                 'a set sending associative': set_relation('associative'), 'a set sending none': set_relation(None),
                 'an issue sent as causal': issue_field('sent', 'causal'), 'an issue recorded as associative': issue_field('recorded', 'associative'),
                 'an issue without studies': issue_field('studies', None), 'an issue with results as text': issue_field('results', 'R1')}
    for name, mutate in mutations.items():
        edition, listed = json.loads(json.dumps(sent)), json.loads(json.dumps(found))
        mutate(edition, listed)
        assert sealed_envelopes.relation_problems(edition, listed), name


def test_a_set_whose_edition_records_other_relations_is_refused_when_stored_or_imported(tmp_path, monkeypatch):
    import hashlib
    import sqlite3

    from canary import review_history
    sent, found, local = related(tmp_path)

    def database(relations):
        edition = json.loads(json.dumps(sent))
        edition['method_metadata']['claim_envelopes']['relations'] = relations
        body = json.dumps(edition).encode() if relations is not None else b'not json'
        sha = hashlib.sha256(body).hexdigest()
        db = sqlite3.connect(':memory:')
        db.execute(f'CREATE TABLE {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, '
                   'sha256 TEXT NOT NULL, body BLOB NOT NULL)')
        db.execute(f'INSERT INTO {contribution_editions.TABLE} VALUES (1, NULL, ?, ?)', (sha, body))
        return db, contribution_editions.envelope_bytes(dict(found, edition={'number': 1, 'sha256': sha}, last_entry=None))
    db, body = database({local: 'causal'})
    contribution_editions.keep_envelopes(db, 1, None, {'builder_sha256': 'b' * 64}, body)
    assert contribution_editions.envelope_set(db, 1)['body'] == body
    for relations, problem in (({}, 'records relations its envelopes do not send'), (None, 'cannot be read')):
        db, body = database(relations)
        with pytest.raises(contribution_editions.EditionRefused, match=problem):
            contribution_editions.keep_envelopes(db, 1, None, {'builder_sha256': 'b' * 64}, body)
        assert contribution_editions.envelope_set(db, 1) is None
    incoming, body = database({})
    contribution_editions._create_envelope_tables(incoming)
    incoming.execute(f'INSERT INTO {contribution_editions.ENVELOPES} VALUES (1, NULL, ?, ?, ?)',
                     (json.dumps({'builder_sha256': 'b' * 64}), hashlib.sha256(body).hexdigest(), body))
    with pytest.raises(contribution_editions.EditionRefused, match='records relations its envelopes do not send'):
        contribution_editions.check_sets(incoming)
    stored, _ = database({})
    contribution_editions._create_envelope_tables(stored)
    with pytest.raises(review_history.ReviewStorageError, match='records relations its envelopes do not send'):
        review_history._merge_envelopes(stored, incoming, [1])
    assert stored.execute(f'SELECT COUNT(*) FROM {contribution_editions.ENVELOPES}').fetchone() == (0,)
    good, body = database({local: 'causal'})
    contribution_editions.keep_envelopes(good, 1, None, {'builder_sha256': 'b' * 64}, body)
    contribution_editions.check_sets(good)
    calls = []
    real = contribution_editions.check_relations
    monkeypatch.setattr(contribution_editions, 'check_relations', lambda *args: calls.append(args) or real(*args))
    review_history._merge_envelopes(good, good, [1])
    target, _ = database({local: 'causal'})
    review_history._merge_envelopes(target, good, [1])
    assert len(calls) == 1 and contribution_editions.envelope_set(target, 1)['body'] == body


def test_three_editions_record_built_kept_and_rebuilt_relations_each_as_its_set_lists(tmp_path):
    first, found, local = related(tmp_path)
    failure = {'protocol': '1.4', 'failure': {'error': 'RuntimeError: builder broke'}}
    second = sealed_envelopes.embed(first, failure, contribution_editions.builder(), 'correction', kept=first,
                                    touched=set())
    plain = json.loads(json.dumps(found))
    plain['claims'][0]['issues'] = [i for i in plain['claims'][0]['issues'] if i['kind'] != 'relation_not_randomised']
    third = sealed_envelopes.embed(second, plain, contribution_editions.builder(), 'rebuild')
    recorded = [(e['method_metadata']['claim_envelopes'].get('relations'), sealed_envelopes.relation_problems(e, f))
                for e, f in ((first, found), (second, failure), (third, plain))]
    assert recorded == [({local: 'causal'}, []), ({local: 'causal'}, []), (None, [])]
    assert sealed_envelopes.relation_problems(third, found) == ['the relations differ from those the envelope set lists']


def test_a_sealed_set_the_relations_check_refuses_leaves_edition_1_stored_without_it(tmp_path, monkeypatch):
    import sqlite3
    workspace = sealed_run(tmp_path / 'run')
    db = sqlite3.connect(':memory:')

    def refused(*args):
        raise contribution_editions.EditionRefused('Edition 1 records relations its envelopes do not send')
    monkeypatch.setattr(contribution_editions, 'check_relations', refused)
    [edition] = contribution_editions.first(workspace, db)
    assert edition['number'] == 1 and edition['envelopes_sha256'] is None
    assert contribution_editions.envelope_set(db, 1) is None
    monkeypatch.undo()
    other = sqlite3.connect(':memory:')
    [kept] = contribution_editions.first(workspace, other)
    assert kept['sha256'] == edition['sha256'] and kept['envelopes_sha256'] is not None


@pytest.mark.resolvent_refuses
def test_a_failed_build_keeps_envelopes_whatever_shape_the_previous_relations_take():
    for metadata in ({'relations': 42, 'graded': 42}, {'relations': ['c1'], 'graded': 'x'}, [], 42,
                     {'relations': {'c1': 7, 'c2': 'comparative', 'c3': 'causal'}}):
        previous = {'schema_version': '1.4', 'result': {'limitations': []}, 'method_metadata': {'claim_envelopes': metadata},
                    'claims': [{'id': c, 'uncertainty': 'medium',
                                'envelope': {'design': {'study_ids': ['K1']}, 'assertion': {'relation': 'comparative'}}}
                               for c in ('c1', 'c2', 'c3')], 'studies': [{'id': 'K1'}]}
        failure = {'protocol': '1.4', 'failure': {'error': 'RuntimeError: builder broke'}}
        sent = sealed_envelopes.embed(previous, failure, contribution_editions.builder(), 'correction', kept=previous)
        held = sent['method_metadata']['claim_envelopes']
        assert all('envelope' in c for c in sent['claims']), metadata
        assert held.get('relations', {}) == ({'c3': 'causal'} if isinstance(metadata, dict) and isinstance(metadata.get('relations'), dict) else {})
        assert sealed_envelopes.relation_problems(sent, failure) == []


def schema_run(workspace, *, indent=2, recorded=True):
    from canary import compact_bundle, coverage_protocol
    workspace.mkdir()
    (workspace / 'investigation-schema.json').write_text(
        json.dumps(coverage_protocol.investigation_schema(), ensure_ascii=False, indent=indent) + '\n', encoding='utf-8')
    finish(workspace)
    sealed_envelopes.attach(workspace)
    if not recorded:
        manifest = json.loads((workspace / 'bundle.json').read_text(encoding='utf-8'))
        del manifest['null_applies']
        (workspace / 'bundle.json').write_text(json.dumps(manifest), encoding='utf-8')
    sealed = sealed_envelopes.sealed(workspace)
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    return workspace, sealed


def same_envelopes(built, sealed):
    def kept(found):
        return {k: v for k, v in found.items() if k not in ('edition', 'builder', 'destination_contract_revision')}
    return kept(built) == kept(sealed)


@pytest.mark.parametrize('recorded', [True, False])
def test_a_retained_run_rebuilds_the_envelopes_it_sealed(tmp_path, recorded):
    from canary import compact_bundle
    workspace, sealed = schema_run(tmp_path / 'run', recorded=recorded)
    assert not (workspace / 'investigation-schema.json').exists()
    assert ('null_applies' in compact_bundle.sealed_manifest(workspace)) is recorded
    assert claim_envelopes.null_applies(workspace) is True
    assert any(n.get('state') == 'not_applicable' for c in sealed['claims'] if c['envelope']
               for n in c['envelope']['outcome'].values())
    assert same_envelopes(sealed_envelopes.build(workspace), sealed)


def test_sealing_records_how_null_fields_read_and_later_builds_keep_it(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    from canary import coverage_protocol, coverage_runtime
    coverage_runtime.write(workspace / 'investigation-schema.json', coverage_protocol.investigation_schema())
    finish(workspace)
    assert research_bundle.read(workspace)['null_applies'] is True
    (workspace / 'investigation-schema.json').unlink()
    assert claim_envelopes.null_applies(workspace) is True
    plain = tmp_path / 'plain'
    sealed_run(plain)
    assert research_bundle.read(plain)['null_applies'] is False
    assert claim_envelopes.null_applies(plain) is False


def test_a_retained_run_whose_schema_no_release_wrote_is_refused_a_rebuild_with_the_reason(tmp_path, review_client):
    from canary import runs
    workspace, _ = schema_run(tmp_path / 'run', indent=4, recorded=False)
    with pytest.raises(claim_envelopes.SchemaUnknown, match='matches no schema file Canary has written'):
        claim_envelopes.null_applies(workspace)
    assert 'SchemaUnknown' in sealed_envelopes.build(workspace)['failure']['error']
    client, registry, _, _ = review_client
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    refused = client.post('/api/runs/' + key + '/claim-envelopes/rebuild', json={})
    assert refused.status_code == 409 and refused.json()['code'] == 'investigation_schema_unknown'
    assert 'matches no schema file Canary has written' in refused.json()['error']
    assert [e['number'] for e in client.get('/api/runs/' + key + '/contribution-editions').json()['editions']] == [1]


def test_a_retained_run_sealed_without_a_schema_file_reads_null_as_not_recorded(tmp_path):
    from canary import compact_bundle
    workspace = sealed_run(tmp_path / 'run')
    manifest = json.loads((workspace / 'bundle.json').read_text(encoding='utf-8'))
    del manifest['null_applies']
    (workspace / 'bundle.json').write_text(json.dumps(manifest), encoding='utf-8')
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    assert claim_envelopes.null_applies(workspace) is False


@pytest.mark.parametrize('recorded', ['yes', None, 1])
def test_a_malformed_recorded_answer_falls_back_to_the_schema(tmp_path, recorded):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    from canary import coverage_protocol, coverage_runtime
    coverage_runtime.write(workspace / 'investigation-schema.json', coverage_protocol.investigation_schema())
    finish(workspace)
    manifest = json.loads((workspace / 'bundle.json').read_text(encoding='utf-8'))
    manifest['null_applies'] = recorded
    (workspace / 'bundle.json').write_text(json.dumps(manifest), encoding='utf-8')
    assert claim_envelopes.null_applies(workspace) is True


def test_a_retained_run_started_on_an_unreleased_schema_reads_null_as_not_recorded(tmp_path, monkeypatch):
    from canary import compact_bundle, coverage_protocol
    workspace, _ = schema_run(tmp_path / 'run', indent=4, recorded=False)
    record = next(a for a in compact_bundle.sealed_manifest(workspace)['artifacts']
                  if a['path'] == 'investigation-schema.json')
    monkeypatch.setitem(coverage_protocol.INVESTIGATION_SCHEMA_FILES, record['sha256'], '0' * 64)
    assert claim_envelopes.null_applies(workspace) is False


@pytest.mark.parametrize('sha256', [[], {}, 5, None])
def test_a_retained_schema_hash_that_is_not_text_is_refused_as_unknown(tmp_path, monkeypatch, sha256):
    from canary import compact_bundle
    workspace, _ = schema_run(tmp_path / 'run', recorded=False)
    manifest = compact_bundle.sealed_manifest(workspace)
    for record in manifest['artifacts']:
        if record['path'] == 'investigation-schema.json':
            record['sha256'] = sha256
    monkeypatch.setattr(compact_bundle, 'sealed_manifest_text', lambda _: json.dumps(manifest))
    with pytest.raises(claim_envelopes.SchemaUnknown, match='matches no schema file Canary has written'):
        claim_envelopes.null_applies(workspace)
    assert 'SchemaUnknown' in sealed_envelopes.build(workspace)['failure']['error']


@pytest.mark.parametrize('content', ['', '[', 5, None])
def test_a_retained_bundle_manifest_that_cannot_be_read_is_refused_as_unknown(tmp_path, monkeypatch, content):
    from canary import compact_bundle
    workspace, _ = schema_run(tmp_path / 'run', recorded=False)
    read = compact_bundle.read

    def unreadable(path, *, expanded=False):
        found = read(path, expanded=expanded)
        if expanded:
            for artifact in found['result']['artifacts']:
                if artifact['name'] == 'canary-bundle.json':
                    artifact['content'] = content
        return found
    monkeypatch.setattr(compact_bundle, 'read', unreadable)
    with pytest.raises(claim_envelopes.SchemaUnknown, match='no readable sealed bundle manifest'):
        claim_envelopes.null_applies(workspace)


@pytest.mark.parametrize('artifacts', [None, {}, 'investigation-schema.json'])
def test_a_retained_inventory_that_is_not_a_list_is_refused_as_unknown(tmp_path, monkeypatch, artifacts):
    from canary import compact_bundle
    workspace, _ = schema_run(tmp_path / 'run', recorded=False)
    manifest = dict(compact_bundle.sealed_manifest(workspace), artifacts=artifacts)
    monkeypatch.setattr(compact_bundle, 'sealed_manifest_text', lambda _: json.dumps(manifest))
    with pytest.raises(claim_envelopes.SchemaUnknown, match='readable sealed bundle manifest and inventory'):
        claim_envelopes.null_applies(workspace)
    monkeypatch.setattr(compact_bundle, 'sealed_manifest_text', lambda _: json.dumps(dict(manifest, null_applies=True)))
    assert claim_envelopes.null_applies(workspace) is True


def test_a_retained_schema_hash_that_is_not_text_is_a_409_at_the_rebuild(tmp_path, monkeypatch, review_client):
    from canary import compact_bundle, runs
    workspace, _ = schema_run(tmp_path / 'run', recorded=False)
    manifest = compact_bundle.sealed_manifest(workspace)
    for record in manifest['artifacts']:
        if record['path'] == 'investigation-schema.json':
            record['sha256'] = []
    monkeypatch.setattr(compact_bundle, 'sealed_manifest_text', lambda _: json.dumps(manifest))
    client, registry, _, _ = review_client
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    refused = client.post('/api/runs/' + key + '/claim-envelopes/rebuild', json={})
    assert refused.status_code == 409 and refused.json()['code'] == 'investigation_schema_unknown'


@pytest.mark.parametrize('recorded', ['false', 1, None, [], False])
def test_a_recorded_answer_that_is_not_a_bool_is_never_served(tmp_path, review_client, recorded):
    import jsonschema

    from canary import api_contract, mcp_server, runs
    workspace = tmp_path / 'run'
    workspace.mkdir()
    from canary import coverage_protocol, coverage_runtime
    coverage_runtime.write(workspace / 'investigation-schema.json', coverage_protocol.investigation_schema())
    finish(workspace)
    manifest = json.loads((workspace / 'bundle.json').read_text(encoding='utf-8'))
    manifest['null_applies'] = recorded
    (workspace / 'bundle.json').write_text(json.dumps(manifest), encoding='utf-8')
    assert research_bundle.read(workspace).get('null_applies', 'absent') == (recorded if recorded is False else 'absent')
    assert claim_envelopes.null_applies(workspace) is (recorded is not False)
    client, registry, _, _ = review_client
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    served = client.get('/api/runs/' + key + '/bundle').json()
    jsonschema.validate(served, mcp_server.tool_catalog(api_contract.document())['canary_bundle']['tool'].outputSchema)
    assert ('"null_applies": false' in json.dumps(served)) is (recorded is False)
    assert ('"null_applies"' in json.dumps(served)) is (recorded is False)


def test_the_retained_manifest_serves_only_a_bool_answer():
    from canary import research_bundle as bundle_store
    assert bundle_store.typed_options({'a': 1, 'null_applies': 'false'}) == {'a': 1}
    assert bundle_store.typed_options({'a': 1, 'null_applies': False}) == {'a': 1, 'null_applies': False}
    assert bundle_store.typed_options({'a': 1}) == {'a': 1}



def not_applicable(document):
    return sorted((claim['id'], name) for claim in document['claims'] if isinstance(claim.get('envelope'), dict)
                  for name, field in claim['envelope'].get('outcome', {}).items()
                  if isinstance(field, dict) and field.get('state') == 'not_applicable')


@pytest.mark.parametrize('recorded', [True, False])
def test_three_editions_of_a_retained_run_keep_the_fields_sealed_as_not_applying(tmp_path, recorded):
    from test_contribution_editions import correction, document, record, revised

    from canary import review_history
    workspace, _ = schema_run(tmp_path / 'run', recorded=recorded)
    record(workspace, correction('Corrected value', revised()), request='r1')
    record(workspace, correction('Corrected again', revised('Revised again.')), request='r2')
    sent = [document(row['body']) for row in review_history.contribution_rows(workspace)]
    assert [d['edition']['number'] for d in sent] == [1, 2, 3]
    assert [d['method_metadata']['claim_envelopes']['built_at'] for d in sent] == ['sealing', 'correction', 'correction']
    assert not_applicable(sent[0])
    assert not_applicable(sent[1]) == not_applicable(sent[2]) == not_applicable(sent[0])


def test_a_retained_bundle_changed_since_completion_is_not_read_as_a_missing_manifest(tmp_path):
    workspace, _ = schema_run(tmp_path / 'run', recorded=False)
    (workspace / '.resolvent.sha256').write_text('0' * 64 + '\n')
    with pytest.raises(ValueError, match='changed since completion') as raised:
        claim_envelopes.null_applies(workspace)
    assert not isinstance(raised.value, claim_envelopes.SchemaUnknown)
