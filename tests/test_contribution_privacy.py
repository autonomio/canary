import getpass
import json

import pytest

from canary import bundle_connectors, bundle_encoding, compact_bundle, contribution_editions, contribution_privacy, runs
from test_compact_bundle import prepared
from test_contribution_editions import correction, record, revised
from test_verified_exports import finish


def test_compaction_keeps_the_workspace_local(tmp_path):
    workspace = tmp_path / getpass.getuser() / 'workspace'
    workspace.mkdir(parents=True)
    prepared(workspace)
    compact_bundle.retain(workspace)
    assert runs.parse_bundle(workspace)['bundle'] == str(workspace)
    for representation in ('compact', 'expanded'):
        doc = bundle_connectors.export(workspace, 'resolvent', representation=representation)
        assert 'bundle' not in doc['method_metadata']['canary_record']
        assert str(workspace) not in json.dumps(doc)


def test_every_edition_is_portable(tmp_path, monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'private-operator')
    workspace = tmp_path / getpass.getuser() / 'review'
    workspace.mkdir(parents=True)
    finish(workspace)
    (workspace / '.run-reservation').touch()
    compact_bundle.retain(workspace)
    record(workspace, correction('First change', revised()))
    record(workspace, correction('Second change', revised('Updated.'), subject='value:result:S1/fields/units'), 'r2')
    for number in (1, 2, 3):
        body = contribution_editions.body(workspace, number)
        rendered = json.dumps(bundle_encoding.expand(json.loads(body)))
        assert str(tmp_path) not in rendered and getpass.getuser() not in rendered


@pytest.mark.parametrize('detail', ['/project/paper.pdf', '~/work', r'C:\papers\a.pdf', 'see /Users/operator/a',
                                    'account private-operator', 'Private-Operator', 'see /data/sources/file',
                                    'file:///tmp/download', '$HOME/papers', r'%USERPROFILE%\papers'])
def test_local_details_inside_an_artifact_stop_delivery_without_editing_it(monkeypatch, detail):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'private-operator')
    text = json.dumps({'note': detail})
    with pytest.raises(ValueError, match='local'):
        contribution_privacy.check({'result': {'artifacts': [{'content': text}]}})
    contribution_privacy.check({'url': 'https://example.org/123', 'path': 'papers/a.pdf', 'value': '12 mg/day'})


def test_older_sealed_contributions_cannot_leak_through_a_download(tmp_path, monkeypatch):
    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    old = compact_bundle.read(tmp_path)
    old['method_metadata']['canary_record']['bundle'] = '/Users/operator/work'
    monkeypatch.setattr(compact_bundle, 'read', lambda *a, **kw: old)
    for representation in ('compact', 'expanded'):
        with pytest.raises(ValueError, match='local path'):
            bundle_connectors.export(tmp_path, 'resolvent', representation=representation)
    with pytest.raises(ValueError, match='local path'):
        contribution_editions.body(tmp_path, 1)


def test_an_ordinary_word_in_a_quotation_is_not_an_account_name(monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'will')
    contribution_privacy.check({'excerpt': 'The effect will vary by age.'})


def test_dashboard_explains_why_an_older_download_is_blocked(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    old = compact_bundle.read(tmp_path)
    old['method_metadata']['canary_record']['bundle'] = '/Users/operator/work'
    manifest = compact_bundle._manifest(tmp_path, old)
    assert 'local path' in manifest['contribution']['delivery_error']
    run_dashboard(tmp_path, {'compiled_bundle': manifest}, r"""
const html=bundleHtml(graph);
assert.match(html,/local path/);
assert.match(html,/bundle\/archive/);
assert.doesNotMatch(html,/exports\/resolvent/);
""")
