import json

from test_verified_exports import finish

from canary import bundle_connectors, claim_envelopes, research_bundle, sealed_envelopes

pytest_plugins = ['test_review_decisions_api']


def test_a_run_sealed_after_the_switch_sends_edition_1_under_1_4_with_its_envelopes(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)
    before = bundle_connectors.resolvent(workspace)
    sealed_envelopes.attach(workspace)
    sent = bundle_connectors.resolvent(workspace)
    assert before['schema_version'] == '1.0' and 'edition' not in before
    assert sent['schema_version'] == '1.4'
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


def test_a_builder_failure_still_seals_edition_1_under_1_4_and_lists_the_reason(tmp_path, monkeypatch):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    finish(workspace)

    def broken(*args, **kwargs):
        raise RuntimeError('builder broke')
    monkeypatch.setattr(claim_envelopes, 'read', broken)
    sealed_envelopes.attach(workspace)
    sent = bundle_connectors.resolvent(workspace)
    assert sent['schema_version'] == '1.4' and sent['edition'] == {'number': 1, 'replaces_sha256': None}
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
    assert sent['schema_version'] == '1.4'
    assert sent['edition'] == {'number': 2, 'replaces_sha256': sealed_envelopes.digest(json.loads(first['body']))}
    status = sent['method_metadata']['claim_envelopes']
    assert status['built'] is True and status['built_at'] == 'correction'
    assert all('envelope' in claim for claim in sent['claims'])
    assert 'provenance' not in sent['method_metadata']['contribution_edition']
    assert first['envelopes_sha256'] and second['envelopes_sha256']
    with review_history._connect(workspace / review_history.NAME, mode='ro') as db:
        kept = json.loads(contribution_editions.envelope_set(db, 2)['body'])
    assert kept['edition'] == {'number': 2, 'sha256': second['sha256']}


def test_a_correction_built_by_another_builder_names_both_reasons_and_both_fingerprints(tmp_path, monkeypatch):
    from test_contribution_editions import correction, document, record, revised

    from canary import contribution_editions
    workspace = sealed_run(tmp_path / 'run')
    before = contribution_editions.builder()
    monkeypatch.setattr(contribution_editions, 'builder', lambda: dict(before, builder_sha256='f' * 64))
    record(workspace, correction('Corrected value', revised()))
    sent = document(stored(workspace)[1]['body'])
    assert sent['method_metadata']['contribution_edition']['provenance'] == {
        'reasons': ['value corrections recorded', 'envelope builder changed'],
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


def test_an_unchanged_rebuild_of_a_sealed_1_4_edition_makes_no_new_edition(tmp_path, review_client):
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
