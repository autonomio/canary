import json

from test_verified_exports import finish

from canary import bundle_connectors, claim_envelopes, research_bundle, sealed_envelopes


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
