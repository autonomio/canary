import hashlib
import json

import jsonschema
import pytest
from pathlib import Path

from canary import bundle_encoding, contribution_editions, review_history
from test_verified_exports import finish
from test_review_decisions_api import review_client

PERSON = {'kind': 'person', 'name': 'Reviewer', 'role': 'review author', 'identity': 'self_declared'}


def correction(text, claims, subject='value:result:S1/fields/value', status='accepted'):
    return {'subject': 'Corrected value', 'subject_id': subject, 'judgement': 'Corrected', 'status': status,
            'reason': 'The table gives another value.', 'evidence': ['W1-p0001'], 'proposed_by': None,
            'decided_by': PERSON, 'checked_by': None,
            'correction': {'value': {'text': text, 'passage_ids': ['W1-p0001']}, 'claims': claims}}


def revised(text='Revised claim.'):
    return [{'claim_id': 'C1', 'outcome': 'revised', 'text': text}]


def record(workspace, decision, request='r1'):
    last = review_history.edition(workspace)['last_entry']
    return review_history.append(workspace, decision, request_id=request, expected_last_entry=last)


def editions(workspace):
    if not (workspace / review_history.NAME).exists():
        return []
    with review_history._connect(workspace / review_history.NAME, mode='ro') as db:
        return contribution_editions.stored(db)


def document(body):
    return bundle_encoding.expand(json.loads(body))


def test_a_correction_makes_a_second_edition_and_leaves_the_first_byte_identical(tmp_path):
    finish(tmp_path)
    sealed = contribution_editions.sealed_bytes(tmp_path)
    entry = record(tmp_path, correction('Corrected value', revised()))
    first, second = editions(tmp_path)
    assert first['body'] == sealed and first['number'] == 1
    assert second['last_entry'] == entry
    edition = document(second['body'])
    metadata = edition['method_metadata']
    assert metadata['contribution_edition']['number'] == 2
    assert metadata['contribution_edition']['previous_sha256'] == hashlib.sha256(sealed).hexdigest()
    assert metadata['contribution_edition']['last_entry'] == entry
    listed, = metadata['contribution_edition']['corrections']
    assert (listed['entry_id'], listed['field'], listed['old']['text'], listed['new']['text']) == (
        entry, 'fields/value', 'Synthetic value', 'Corrected value')
    assert listed['claims'] == [{'claim_id': 'C1', 'outcome': 'revised', 'text': 'Revised claim.'}]
    assert listed['decided_by'] == PERSON and listed['reason'] == 'The table gives another value.'
    assert edition['claims'][0]['statement'] == 'Revised claim.'
    assert metadata['claim_metadata']['c1']['corrected_after_audit'] == {'entry_id': entry, 'outcome': 'revised'}
    assert metadata['study_results'][0]['fields']['value']['text'] == 'Corrected value'
    research = json.loads(next(a for a in edition['result']['artifacts'] if a['name'] == 'canary-research.json')['content'])
    assert research['study_results'][0]['fields']['value']['text'] == 'Corrected value'
    assert research['claims'][0]['text'] == 'Revised claim.'
    schema = json.loads((Path(__file__).parent / 'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.validate(edition, schema, format_checker=jsonschema.FormatChecker())


def test_decisions_that_change_nothing_sent_make_no_edition(tmp_path):
    finish(tmp_path)
    record(tmp_path, correction('Corrected value', revised(), status='proposed') | {'proposed_by': PERSON, 'decided_by': None})
    assert editions(tmp_path) == []


def test_each_later_edition_applies_its_corrections_to_the_one_before(tmp_path):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    last = review_history.edition(tmp_path)['last_entry']
    second = review_history.append(tmp_path, correction('Corrected again', revised('Revised twice.'), status='modified'),
                                   request_id='r2', expected_last_entry=last, replaces=first)
    one, two, three = editions(tmp_path)
    metadata = document(three['body'])['method_metadata']['contribution_edition']
    assert metadata['previous_sha256'] == two['sha256'] and metadata['number'] == 3
    assert [c['entry_id'] for c in metadata['corrections']] == [first, second]
    assert metadata['corrections'][1]['old']['text'] == 'Corrected value'


def test_a_correction_that_fails_a_check_is_refused_with_nothing_recorded(tmp_path):
    finish(tmp_path)
    before = review_history.edition(tmp_path)['last_entry']
    with pytest.raises(contribution_editions.EditionRefused, match='missing C1'):
        record(tmp_path, correction('Corrected value', []))
    with pytest.raises(contribution_editions.EditionRefused, match='does not hold'):
        record(tmp_path, correction('Corrected value', revised()) | {
            'correction': {'value': {'text': 'x', 'passage_ids': ['W9-p1']}, 'claims': revised()}}, 'r2')
    assert review_history.edition(tmp_path)['last_entry'] == before
    assert editions(tmp_path) == []


def test_rejecting_a_sent_correction_is_refused(tmp_path):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    last = review_history.edition(tmp_path)['last_entry']
    with pytest.raises(contribution_editions.EditionRefused, match='recording a new correction'):
        review_history.append(tmp_path, correction('Corrected value', revised(), status='rejected'),
                              request_id='r2', expected_last_entry=last, replaces=first)


def test_corrections_recorded_as_one_batch_make_one_edition(tmp_path):
    finish(tmp_path)
    last = review_history.edition(tmp_path)['last_entry']
    with review_history.batch(tmp_path, request_id='b1', expected_last_entry=last) as batch:
        first = batch.record(correction('Corrected value', revised()))
        second = batch.record(correction('Corrected again', revised('Revised twice.'), status='modified'), replaces=first)
    one, two = editions(tmp_path)
    corrections = document(two['body'])['method_metadata']['contribution_edition']['corrections']
    assert [c['entry_id'] for c in corrections] == [second] and corrections[0]['new']['text'] == 'Corrected again'


def test_the_api_and_mcp_serve_each_edition_and_refuse_a_correction_that_fails(tmp_path, review_client):
    from canary import api_contract, mcp_server, runs
    client, registry, root, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    catalog = mcp_server.tool_catalog(api_contract.document())
    listed = catalog['canary_contribution_editions']
    assert listed['path'].replace('{key}', key) == route + '/contribution-editions'
    first = client.get(route + '/contribution-editions').json()
    jsonschema.validate(first, listed['tool'].outputSchema)
    assert [e['number'] for e in first['editions']] == [1]
    assert client.get(route + '/contribution-editions/1').content == contribution_editions.sealed_bytes(workspace)
    refused = client.post(route + '/review-decisions', json={'request_id': 'bad', 'expected_last_entry': 'initial',
                                                             'decision': correction('Corrected value', [])})
    assert refused.status_code == 400 and refused.json()['code'] == 'edition_refused'
    saved = client.post(route + '/review-decisions', json={'request_id': 'r1', 'expected_last_entry': 'initial',
                                                           'decision': correction('Corrected value', revised())})
    assert saved.status_code == 200
    second = client.get(route + '/contribution-editions').json()
    jsonschema.validate(second, listed['tool'].outputSchema)
    one, two = second['editions']
    assert two['previous_sha256'] == one['sha256'] and two['last_entry'] == saved.json()['last_entry']
    assert two['corrections'][0]['new']['text'] == 'Corrected value'
    body = client.get(route + '/contribution-editions/2').content
    assert hashlib.sha256(body).hexdigest() == two['sha256']
    assert client.get(route + '/contribution-editions/1').content == contribution_editions.sealed_bytes(workspace)
    assert client.get(route + '/contribution-editions/3').status_code == 404
    assert client.get(route + '/exports/resolvent').content.rstrip(b'\n') == contribution_editions.sealed_bytes(workspace).rstrip(b'\n')


def test_the_cli_lists_editions_and_writes_an_edition_s_exact_bytes(tmp_path, review_client, monkeypatch, capsysbinary):
    import httpx
    from canary import cli, research_cli, runs
    _, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    real = httpx.Client
    monkeypatch.setattr(research_cli.httpx, 'Client',
                        lambda **options: real(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)))
    assert cli.main(['bundle', key, '--edition', '1', '--port', '8789']) == 0
    assert capsysbinary.readouterr().out == contribution_editions.sealed_bytes(workspace)
    assert cli.main(['bundle', key, '--editions', '--port', '8789']) == 0
    assert json.loads(capsysbinary.readouterr().out)['editions'][0]['number'] == 1
    assert cli.main(['bundle', key, '--edition', '1', '--connector', 'resolvent', '--port', '8789']) == 1
