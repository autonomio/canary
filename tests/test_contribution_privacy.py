import getpass
import hashlib
import json

import pytest

from canary import bundle_connectors, bundle_encoding, compact_bundle, contribution_editions, contribution_privacy, research_bundle, research_spec, runs
from test_compact_bundle import prepared
from test_contribution_editions import correction, record, revised
from test_research_bundle import seed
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
                                    'account private-operator', 'see /data/sources/file',
                                    'See **/Users/operator/a.pdf**', 'notes|/home/operator/file',
                                    '_/tmp/draft_', '~~/data/old~~',
                                    'see /custom/file', '/archive/.notes', 'see **/custom/file**',
                                    '/資料/記録', '/123/report', 'see /custom/file.',
                                    'file:///tmp/download', '$HOME/papers', r'%USERPROFILE%\papers'])
def test_local_details_inside_an_artifact_stop_delivery_without_editing_it(monkeypatch, detail):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'private-operator')
    text = json.dumps({'note': detail})
    with pytest.raises(ValueError, match='local'):
        contribution_privacy.check({'result': {'artifacts': [{'content': text}]}})
    contribution_privacy.check({'url': 'https://example.org/123', 'path': 'papers/a.pdf', 'value': '12 mg/day'})


def test_legacy_downloads_remove_only_the_workspace(tmp_path, monkeypatch):
    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    old = compact_bundle.read(tmp_path)
    old['method_metadata']['canary_record']['bundle'] = '/Users/operator/work'
    monkeypatch.setattr(compact_bundle, 'read', lambda *a, **kw: old)
    for representation in ('compact', 'expanded'):
        delivered = bundle_connectors.export(tmp_path, 'resolvent', representation=representation)
        assert 'bundle' not in delivered['method_metadata']['canary_record']
    assert b'/Users/operator' not in contribution_editions.body(tmp_path, 1)
    assert old['method_metadata']['canary_record']['bundle'] == '/Users/operator/work'


def test_container_identity_and_numbered_citations_are_portable(tmp_path, monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'canary')
    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    for mode in ('compact', 'expanded'):
        bundle_connectors.export(tmp_path, 'resolvent', representation=mode)
    contribution_editions.body(tmp_path, 1)
    contribution_privacy.check({'researcher': 'Canary', 'quote': 'from /11/. See website, /16/. Publications, /12-13/.', 'other': '/11/', 'quoted': '“/11/”'})
    with pytest.raises(ValueError, match='account'):
        contribution_privacy.check({'username': 'canary'})


def test_legacy_edition_download_chain(tmp_path, monkeypatch):
    finish(tmp_path)
    (tmp_path / '.run-reservation').touch()
    compact_bundle.retain(tmp_path)
    original = compact_bundle.read(tmp_path)
    original['method_metadata']['canary_record']['bundle'] = '/Users/operator/work'
    read = compact_bundle.read
    monkeypatch.setattr(compact_bundle, 'read', lambda path, **kw: read(path, **kw) if kw.get('expanded') else original)
    record(tmp_path, correction('First change', revised()))
    record(tmp_path, correction('Second change', revised('Updated.'), subject='value:result:S1/fields/units'), 'r2')
    previous = None
    listings = contribution_editions.listing(tmp_path)
    assert len(listings) == 3
    for row in listings:
        content = contribution_editions.body(tmp_path, row['number'])
        assert row['sha256'] == hashlib.sha256(content).hexdigest() != row['sealed_sha256']
        assert row['bytes'] == len(content)
        assert row['previous_sha256'] == previous
        decoded = bundle_encoding.expand(json.loads(content))
        assert 'bundle' not in decoded['method_metadata']['canary_record']
        previous = row['sha256']


def test_an_ordinary_word_in_a_quotation_is_not_an_account_name(monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'will')
    contribution_privacy.check({'excerpt': 'The effect will vary by age.'})


def test_dashboard_offers_older_downloads_without_the_workspace(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    old = compact_bundle.read(tmp_path)
    old['method_metadata']['canary_record']['bundle'] = '/Users/operator/work'
    manifest = compact_bundle._manifest(tmp_path, old)
    assert 'delivery_error' not in manifest['contribution']
    run_dashboard(tmp_path, {'compiled_bundle': manifest}, r"""
const html=bundleHtml(graph);

assert.match(html,/bundle\/archive/);
assert.match(html,/exports\/resolvent/);
""")


def test_delivery_distinguishes_scientific_units_from_machine_details(monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'alice')
    contribution_privacy.check({'dose': 'mg /kg/day', 'rate': 'mortality /100/person-years', 'unit': '/day'})
    for detail in ['see [/home/alice/a.pdf]', 'source:/Users/alice/private.pdf', 'username: "alice"',
                   'See `/work/review/paper`', '<file:///tmp/file>']:
        with pytest.raises(ValueError, match='local'):
            contribution_privacy.check({'note': detail})
    with pytest.raises(ValueError, match='local'):
        contribution_privacy.check({'file_path': '/custom'})


def test_prose_punctuation_and_decimal_units(monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'alice')
    contribution_privacy.check({'quote': 'eGFR 60 mL /min/1.73 m²', 'dose': '5 mg /kg/day.',
                                'identifier': 'escholarship.org:ark:/13030/qt9nk921mb'})
    contribution_privacy.check({'dose': '5 mg /kg/minute', 'interval': 'per kg /kg/hour'})
    for text in ['paper.pdf,/Users/alice/a.pdf', 'PDF—/home/alice/document.pdf', 'see;/custom/file',
                 'See “/Users/alice/file.pdf”', '‘/home/alice/data’', '«/tmp/record»', 'username: “alice”']:
        with pytest.raises(ValueError, match='local'):
            contribution_privacy.check({'quote': text})

_EXCERPT_WITH_SLASH_WORDS = 'Respondents used /short-answer/no at intake and \u201c/group/self-rated\u201d later.'

_CODE_ROUTE = "The route table contains {'path': '/gateway/api/{item}/status'}."
_ADMITTED_SOURCE = 'S-' + '0' * 32
_ADMITTED_EXCERPT = "The documentation calls get('/status/show_state')."
_ADMITTED_STATE = {'prior_sources': {_ADMITTED_SOURCE: {
    'id': _ADMITTED_SOURCE, 'kind': 'web', 'title': 'API manual', 'uri': 'https://example.org/manual',
    'date': None, 'locator': 'Examples', 'excerpt': _ADMITTED_EXCERPT, 'access': 'inspected',
}}}


@pytest.mark.parametrize('record', [
    {'specification': {'resolved': {'research_state': {'sources': [{'excerpt': _EXCERPT_WITH_SLASH_WORDS}]}}}},
    {'specification': {'resolved': {'research_state': _ADMITTED_STATE}}},
    {'specification': {'source_yaml': research_spec.compile_mapping(
        {'question': 'Synthetic question?', 'research_state': _ADMITTED_STATE})['source_yaml']}},
    {'specification': {'source_yaml': research_spec.compile_mapping(
        {'question': 'Synthetic question?', 'research_state': {'sources': [{'excerpt': _CODE_ROUTE}]}})['source_yaml']}},
    {'specification': {'source_yaml': f'research_state:\n  sources:\n  - excerpt: "{_EXCERPT_WITH_SLASH_WORDS}"\n'}},
    {'pdf_url': 'https://example.org/article;/public/download'},
    {'supporting_abstract_text': 'The published reference is /12/34.'},
    {'specification': {
        'source_yaml': 'research_state: {reference_pointer: /selection/primary_sources/source_entries}\n',
        'resolved': {'research_state': {'reference_pointer': '/selection/primary_sources/source_entries'}},
    }},
    {'specification': {'source_yaml': r'question: "Record \\alpha and \\beta"' + '\n',
                       'resolved': {'question': r'Record \alpha and \beta'}}},
])
def test_export_keeps_non_path_source_notation(tmp_path, monkeypatch, record):
    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    stored = compact_bundle.read(tmp_path, expanded=True)
    artifact = stored['result']['artifacts'][0]
    content = json.loads(artifact['content'])
    content.update(record)
    artifact['content'] = json.dumps(content)
    encoded = bundle_encoding.encode(stored)
    assert bundle_encoding.header(encoded)
    assert encoded['result']['artifacts'][0]['content'].startswith('/')
    original = json.dumps(encoded)
    monkeypatch.setattr(compact_bundle, 'read', lambda *args, **kwargs: encoded)

    for representation in ('compact', 'expanded'):
        delivered = bundle_encoding.expand(bundle_connectors.export(tmp_path, 'resolvent', representation=representation))
        assert json.loads(delivered['result']['artifacts'][0]['content']) == content
        assert 'bundle' not in delivered['method_metadata']['canary_record']
    assert json.dumps(encoded) == original


@pytest.mark.parametrize('answer', [
    {'evidence': [{'quote': _ADMITTED_EXCERPT}]},
    {'passages': [{'text': _CODE_ROUTE}]},
])
def test_compact_export_keeps_retained_code_examples(tmp_path, monkeypatch, answer):
    prepared(tmp_path)
    compact_bundle.retain(tmp_path)
    stored = compact_bundle.read(tmp_path, expanded=True)
    view = stored['method_metadata']['canary_view']['answer']
    view.update(answer)
    encoded = bundle_encoding.encode(stored)
    original = json.dumps(encoded)
    monkeypatch.setattr(compact_bundle, 'read', lambda *args, **kwargs: encoded)

    for representation in ('compact', 'expanded'):
        delivered = bundle_encoding.expand(bundle_connectors.export(tmp_path, 'resolvent', representation=representation))
        assert delivered['method_metadata']['canary_view']['answer'] == view
    assert json.dumps(encoded) == original


@pytest.mark.parametrize('record', [
    {'evidence': [{'verbatims': [{'text': _CODE_ROUTE}]}]},
    {'study_results': [{'fields': {'units': {'verbatims': [{'text': 'Reported as /4)/u in print.'}]}}}]},
    {'evidence': [{'verbatims': [{'text': 'The caption labels the series /x/variant.'}]}]},
    {'selection': {'decisions': [{'supporting_abstract_text': 'The labels include /x/variant.'}]}},
    {'context_passages': [{'text': 'The caption labels the series /x/variant.'}]},
    {'sources': [{'excerpt': 'The caption labels the series /metric/raw.'}]},
    {'references': [{'paper_metadata': {'attributes': {'locations': [{'raw_type': '/ab/cases/raws/reportedvalues'}]}}}]},
])
def test_source_records_distinguish_public_slash_notation_from_paths(record):
    content = json.dumps(record)
    contribution_privacy.check({'claim_revisions': [{'payload': record}],
                                'result': {'artifacts': [{'content': content}]}})


def test_uncompacted_export_preserves_source_excerpts_in_both_specifications(tmp_path):
    state = {'sources': [{'excerpt': 'The paper uses /a)b/c for the first case.'},
                         {'excerpt': 'The caption labels the other series /metric/raw.'}]}
    packet = research_spec.compile_mapping({'question': 'Synthetic question?', 'research_state': state})
    research_bundle.initialize(tmp_path, packet)
    seed(tmp_path)
    research_bundle.seal(tmp_path)
    assert not compact_bundle.exists(tmp_path)
    for representation in ('compact', 'expanded'):
        delivered = bundle_encoding.expand(bundle_connectors.export(tmp_path, 'resolvent', representation=representation))
        manifest = json.loads(delivered['result']['artifacts'][0]['content'])
        assert manifest['specification']['resolved']['research_state'] == state
        assert manifest['specification']['source_yaml'] == packet['source_yaml']
    assert (tmp_path / 'research.yaml').read_text() == packet['source_yaml']


def test_source_prose_keeps_account_check(monkeypatch):
    monkeypatch.setattr(getpass, 'getuser', lambda: 'private-operator')
    with pytest.raises(ValueError, match='local account name'):
        contribution_privacy.check({'sources': [{'excerpt': 'Captured by username: private-operator.'}]})


@pytest.mark.parametrize('document', [
    {'sources': [{'excerpt': 'The caption uses /metric/raw. Open /home/operator/private.'}]},
    {'sources': [{'excerpt': 'The caption uses /metric/raw. File: /custom-root/receipt.'}]},
    {'sources': [{'excerpt': 'File: **/custom-root/receipt**.'}]},
    {'sources': [{'excerpt': "The example includes {'path': '/home/operator/private'}."}]},
    {'sources': [{'excerpt': "File: '/custom-root/receipt'."}]},
    {'evidence': [{'quote': "File: '/custom-root/receipt'."}]},
    {'passages': [{'text': "The example includes {'path': '/var/records/private'}."}]},
    {'prior_sources': {_ADMITTED_SOURCE: {'excerpt': "Open /home/operator/private."}}},
    {'prior_sources': {_ADMITTED_SOURCE: {'local_file': '/custom-root/receipt'}}},
    {'prior_sources': {_ADMITTED_SOURCE: {'title': '/custom-root/receipt'}}},
    {'sources': [{'excerpt': 'Path: "_/custom-root/receipt_".'}]},
    {'paper_metadata': {'raw_type': 'Directory: ~~"/custom-root/receipt"~~.'}},
    {'study_results': [{'fields': {'units': {'verbatims': [{'text': 'Open file:///private/report.'}]}}}]},
    {'context_passages': [{'text': r'Open C:\work\report.txt.'}]},
    {'paper_metadata': {'attributes': {'locations': [{'raw_type': '~/private/report'}]}}},
    {'method_metadata': {'paper_metadata': {'W1': {'original_file': '/custom-root'}}}},
    {'source_yaml': 'research_state: {sources: [{excerpt: "Open /var/records/private."}]}\n'},
    {'note': 'The caption uses /metric/raw.'},
    {'excerpt': 'The source points to /workspace/private-note.'},
    {'excerpt': 'The source points to /record-cache/receipt.txt.'},
    {'excerpt': 'The source points to /record-cache/generated/receipt.'},
    {'excerpt': '"/record-cache/receipt"'},
    {'excerpt': 'They used /short-answer/no at intake. File: \u201c/record-cache/receipt\u201d.'},
    {'note': 'The source points to /record-cache/receipt.'},
    {'pdf_url': 'file:///home/operator/report.pdf'},
    {'pdf_url': 'https://example.org/?path=/home/operator/report.pdf'},
    {'reference_pointer': '/home/operator/report'},
    {'supporting_abstract_text': 'The text includes /123/456/private.txt.'},
    {'excerpt': r'Open \\machine\share\report.txt.'},
    {'source_yaml': 'question: Synthetic question\n# Machine location: /custom/report\n'},
    {'source_yaml': r'question: "Open \u002fhome/operator/report.txt."' + '\n'},
])
def test_export_still_rejects_local_paths(document):
    with pytest.raises(ValueError, match='containing a local path'):
        contribution_privacy.check(document)
