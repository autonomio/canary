import hashlib
import json

import jsonschema
import pytest
from pathlib import Path

from canary import bundle_encoding, contribution_editions, review_history
from test_verified_exports import finish

pytest_plugins = ['test_review_decisions_api']

PERSON = {'kind': 'person', 'name': 'Reviewer', 'role': 'review author', 'identity': 'self_declared'}


UNCHANGED = [{'index': 1, 'outcome': 'unchanged', 'text': None}]


def correction(text, claims, subject='value:result:S1/fields/value', status='accepted', summary=UNCHANGED):
    return {'subject': 'Corrected value', 'subject_id': subject, 'judgement': 'Corrected', 'status': status,
            'reason': 'The table gives another value.', 'evidence': ['W1-p0001'], 'proposed_by': None,
            'decided_by': PERSON, 'checked_by': None,
            'correction': {'value': {'text': text, 'passage_ids': ['W1-p0001']}, 'claims': claims, 'summary': summary}}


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
    marked = metadata['claim_metadata']['c1']['corrected_after_audit']
    assert (marked['entry_id'], marked['outcome'], marked['audited']) == (entry, 'revised', False)
    assert 'neither the audit nor the verification receipt covers this text' in marked['note']
    unaudited = metadata['contribution_edition']['not_audited']
    assert unaudited['claim_ids'] == ['c1'] and unaudited['executive_summary_entries'] == []
    assert unaudited['note'] in edition['result']['limitations']
    assert listed['summary'] == UNCHANGED and edition['result']['summary'] == 'Synthetic summary.'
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


def test_a_proposal_replacing_a_sent_correction_is_recorded_and_sent_only_once_decided(tmp_path):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    sent = editions(tmp_path)
    proposal = dict(correction('Corrected again', revised('Revised twice.'), status='proposed'),
                    proposed_by=PERSON, decided_by=None)
    last = review_history.edition(tmp_path)['last_entry']
    proposed = review_history.append(tmp_path, proposal, request_id='r2', expected_last_entry=last, replaces=first)
    assert editions(tmp_path) == sent
    last = review_history.edition(tmp_path)['last_entry']
    decided = review_history.append(tmp_path, correction('Corrected again', revised('Revised twice.'), status='modified'),
                                    request_id='r3', expected_last_entry=last, replaces=proposed)
    one, two, three = editions(tmp_path)
    assert (one, two) == tuple(sent)
    metadata = document(three['body'])['method_metadata']['contribution_edition']
    assert [c['entry_id'] for c in metadata['corrections']] == [first, decided]
    assert metadata['corrections'][1]['old']['text'] == 'Corrected value'


def test_rejecting_a_proposal_leaves_the_sent_correction_in_place(tmp_path):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    sent = editions(tmp_path)
    proposal = dict(correction('Corrected again', revised('Revised twice.'), status='proposed'),
                    proposed_by=PERSON, decided_by=None)
    last = review_history.edition(tmp_path)['last_entry']
    proposed = review_history.append(tmp_path, proposal, request_id='r2', expected_last_entry=last, replaces=first)
    last = review_history.edition(tmp_path)['last_entry']
    review_history.append(tmp_path, correction('Corrected again', revised('Revised twice.'), status='rejected'),
                          request_id='r3', expected_last_entry=last, replaces=proposed)
    assert editions(tmp_path) == sent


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


def test_the_findings_show_each_corrected_value_and_flag_syntheses_that_used_the_old_one(tmp_path):
    finish(tmp_path)
    entry = record(tmp_path, correction('Corrected value', revised()))
    answer = {'study_results': [{'id': 'S1', 'fields': {'value': {'value': 'Synthetic value', 'paragraph_ids': ['W1-p0001']}}}],
              'studies': [], 'claims': [{'id': 'C1', 'text': 'Original claim.'}, {'id': 'C2', 'text': 'Other.'}],
              'syntheses': [{'id': 'Y1', 'study_result_ids': ['S1']}, {'id': 'Y2', 'study_result_ids': ['S9']}],
              'binding_issues': []}
    shown = contribution_editions.annotate(answer, tmp_path)
    value = shown['study_results'][0]['fields']['value']
    assert value['value'] == 'Corrected value' and value['paragraph_ids'] == ['W1-p0001']
    assert value['corrected']['entry_id'] == entry and value['corrected']['old']['value'] == 'Synthetic value'
    assert shown['claims'][0]['text'] == 'Revised claim.'
    assert shown['claims'][0]['corrected'] == {'entry_id': entry, 'outcome': 'revised', 'old_text': 'Original claim.'}
    assert 'corrected' not in shown['claims'][1]
    assert shown['binding_issues'] == [{'kind': 'synthesis_uses_corrected_value', 'section': 'syntheses',
                                        'synthesis_id': 'Y1', 'study_result_id': 'S1', 'edition': 2}]
    assert shown['contribution_edition']['number'] == 2
    assert answer['claims'][0]['text'] == 'Original claim.'


def test_the_dashboard_marks_corrected_values_claims_and_counts(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    mark = {'entry_id': 'e1', 'old': {'value': '4.2', 'paragraph_ids': ['R1-p1']}, 'reason': 'Table 2 gives 4.3.',
            'decided_by': PERSON}
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'protocol_outcomes': [], 'binding_issues': [],
             'studies': [{'id': 'S1', 'citation': 'Rivera 2020', 'subject': 'participants', 'subject_count': 42,
                          'corrected_fields': {'subject_count': {'entry_id': 'e2', 'old': 40, 'reason': 'Flow chart.',
                                                                 'decided_by': PERSON}},
                          'reports': [], 'characteristics': {}, 'groups': [], 'planned_variables': [], 'shared_with': []}],
             'study_results': [{'id': 'SR1', 'study_id': 'S1', 'outcome': None, 'fields': {},
                                'outcome_result': {'estimate': {'value': '4.3', 'paragraph_ids': ['R1-p1'], 'corrected': mark}}}]}
    run_dashboard(tmp_path, graph, r'''
const strip=h=>h.replace(/ ?<button\b[^>]*\bdata-correct-value=[^>]*>[^<]*<\/button>/g,'');
const html=strip(outcomeResultHtml(graph,graph.study_results[0]));
assert.match(outcomeResultHtml(graph,graph.study_results[0]),/data-correct-value="value:result:SR1\/outcome_result\/estimate"/);
assert.match(html,/<dt>Effect estimate<\/dt><dd><p>4\.3[\s\S]*?<p class="hint"><span class="badge">Corrected<\/span> was 4\.2 · Table 2 gives 4\.3\. · decided by Reviewer<\/p><\/dd>/);
const table=strip(studyTableHtml(graph));
assert.match(table,/<dt>Subjects<\/dt><dd><p>42 participants<\/p><p class="hint"><span class="badge">Corrected<\/span> was 40 · Flow chart\./);
assert.match(claimCorrectionHtml({corrected:{outcome:'revised',old_text:'Force rose by 4.2 N.'}}),/Revised after the audit<\/span> by a value correction · not covered by the audit · was: Force rose by 4\.2 N\./);
assert.match(claimCorrectionHtml({corrected:{outcome:'withdrawn'}}),/Withdrawn after the audit<\/span> by a value correction · left out of the contribution/);
assert.match(summaryCorrectionHtml({text:'Force rose.',corrected:{old_text:'Force rose by 4.2 N.'}}),/Revised after the audit<\/span> by a value correction · not covered by the audit · was: Force rose by 4\.2 N\./);
assert.equal(summaryCorrectionHtml({text:'x'}),'');
assert.match(correctedHtml({old:{kind:'confidence_interval',level:{value:'95'},low:{value:'1.2'},high:{value:'3.4'}}}),/was 95% confidence interval 1\.2 to 3\.4</);
assert.match(correctedHtml({old:{kind:'standard_deviation',number:{value:'2.1'}}}),/was standard deviation 2\.1</);
assert.equal(synthesisIssueText({kind:'synthesis_uses_corrected_value',synthesis_id:'Y1',study_result_id:'SR1',edition:2}),'Synthesis Y1 uses result SR1, which a correction in contribution edition 2 changed; its figures use the earlier value.');
''')


def test_a_revised_summary_entry_is_sent_marked_as_not_audited_and_shown_corrected(tmp_path):
    finish(tmp_path)
    entry = record(tmp_path, correction('Corrected value', revised(),
                                        summary=[{'index': 1, 'outcome': 'revised', 'text': 'Corrected summary.'}]))
    edition = document(editions(tmp_path)[-1]['body'])
    research = json.loads(edition['result']['artifacts'][1]['content'])
    assert research['executive_summary'][0]['text'] == 'Corrected summary.'
    assert edition['result']['summary'] == 'Corrected summary.'
    assert edition['method_metadata']['contribution_edition']['not_audited']['executive_summary_entries'] == [1]
    shown = contribution_editions.annotate({'executive_summary': [{'text': 'Synthetic summary.', 'claim_ids': ['C1']}],
                                            'claims': [], 'syntheses': []}, tmp_path)
    assert shown['executive_summary'][0] == {'text': 'Corrected summary.', 'claim_ids': ['C1'],
                                             'corrected': {'entry_id': entry, 'old_text': 'Synthetic summary.'}}


def test_a_later_unchanged_answer_keeps_a_claim_marked_as_revised(tmp_path):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    record(tmp_path, correction('Corrected again', [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]), 'r2')
    edition = document(editions(tmp_path)[-1]['body'])
    marked = edition['method_metadata']['claim_metadata']['c1']['corrected_after_audit']
    assert (marked['entry_id'], marked['outcome'], marked['audited']) == (first, 'revised', False)
    assert edition['claims'][0]['statement'] == 'Revised claim.'
    shown = contribution_editions.annotate({'claims': [{'id': 'C1', 'text': 'Original claim.'}], 'syntheses': []}, tmp_path)
    assert shown['claims'][0]['text'] == 'Revised claim.' and shown['claims'][0]['corrected']['outcome'] == 'revised'


def test_an_edition_above_the_file_limit_is_stored_and_refused_whole(tmp_path, review_client, monkeypatch):
    from canary import bundle_connectors, runs
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    record(workspace, correction('Corrected value', revised()))
    second = editions(workspace)[-1]
    monkeypatch.setattr(bundle_connectors, 'CONTRIBUTION_LIMIT_BYTES', len(second['body']) - 1)
    listed = client.get(route + '/contribution-editions').json()['editions'][-1]
    assert (listed['bytes'], listed['within_limit']) == (len(second['body']), False)
    refused = client.get(route + '/contribution-editions/2')
    assert refused.status_code == 422 and refused.json() == {
        'error': refused.json()['error'], 'code': 'contribution_too_large', 'bytes': len(second['body']),
        'limit_bytes': len(second['body']) - 1}


def test_a_second_revision_is_marked_with_the_decision_that_sent_it(tmp_path):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    last = review_history.edition(tmp_path)['last_entry']
    second = review_history.append(tmp_path, correction('Corrected again', revised('Revised twice.'), status='modified'),
                                   request_id='r2', expected_last_entry=last, replaces=first)
    edition = document(editions(tmp_path)[-1]['body'])
    marked = edition['method_metadata']['claim_metadata']['c1']['corrected_after_audit']
    assert (marked['entry_id'], marked['outcome']) == (second, 'revised')
    assert edition['claims'][0]['statement'] == 'Revised twice.'


def shown_with(monkeypatch, corrections, answer):
    monkeypatch.setattr(review_history, 'contribution_rows', lambda workspace, store=None, numbers=None: [{'number': 2}])
    monkeypatch.setattr(contribution_editions, 'summary', lambda row: {
        'number': 2, 'sha256': 'b', 'previous_sha256': 'a', 'last_entry': 'e', 'corrections': corrections})
    return contribution_editions.annotate(answer, Path('.'))


def change(entry, record, identifier, field, old, new):
    return {'entry_id': entry, 'record': record, 'id': identifier, 'field': field, 'old': old, 'new': new,
            'reason': 'r', 'decided_by': PERSON, 'claims': [], 'summary': []}


def test_overlapping_corrections_are_shown_in_the_order_they_were_decided(monkeypatch):
    part = lambda text: {'text': text, 'passage_ids': ['W1-p0001']}
    whole = {'kind': 'standard_deviation', 'number': part('3')}
    corrections = [change('e1', 'result', 'SR1', 'outcome_result/precision/number', part('1'), part('2')),
                   change('e2', 'result', 'SR1', 'outcome_result/precision', {'kind': 'standard_deviation', 'number': part('2')},
                          whole),
                   change('e3', 'result', 'SR1', 'outcome_result/precision/number', part('3'), part('4'))]
    answer = {'study_results': [{'id': 'SR1', 'outcome_result': {'precision': {
        'kind': 'standard_deviation', 'number': {'value': '1', 'paragraph_ids': ['W1-p0001']}}}}], 'syntheses': []}
    precision = shown_with(monkeypatch, corrections, answer)['study_results'][0]['outcome_result']['precision']
    assert precision['number']['value'] == '4' and precision['number']['corrected']['entry_id'] == 'e3'
    assert precision['number']['corrected']['old']['value'] == '3'
    assert precision['corrected']['entry_id'] == 'e2'


def test_a_study_field_correction_does_not_flag_a_synthesis(monkeypatch):
    answer = {'studies': [{'id': 'S1', 'subject_count': 40, 'characteristics': {'funding': None}}],
              'study_results': [{'id': 'SR1', 'study_id': 'S1'}], 'syntheses': [{'id': 'Y1', 'study_result_ids': ['SR1']}],
              'binding_issues': []}
    corrections = [change('e1', 'study', 'S1', 'subject_count', 40, 41),
                   change('e2', 'study', 'S1', 'characteristics/funding', None, {'text': 'Grant.', 'passage_ids': ['W1-p0001']})]
    shown = shown_with(monkeypatch, corrections, answer)
    assert shown['binding_issues'] == []
    assert shown['studies'][0]['subject_count'] == 41 and shown['studies'][0]['corrected_fields']['subject_count']['old'] == 40


def test_each_import_brings_the_editions_built_from_its_decisions(tmp_path):
    workspace, store = tmp_path / 'run', tmp_path / 'service'
    workspace.mkdir()
    finish(workspace)
    first = record(workspace, correction('Corrected value', revised()))
    review_history.import_history(workspace, store)
    assert [r['number'] for r in review_history.contribution_rows(workspace, store=store)] == [1, 2]
    last = review_history.edition(workspace)['last_entry']
    review_history.append(workspace, correction('Corrected again', revised('Revised twice.'), status='modified'),
                          request_id='r2', expected_last_entry=last, replaces=first)
    review_history.import_history(workspace, store)
    served = review_history.contribution_rows(workspace, store=store)
    assert [r['sha256'] for r in served] == [e['sha256'] for e in editions(workspace)] and len(served) == 3
    assert contribution_editions.body(workspace, 3, store=store) == editions(workspace)[2]['body']


def test_a_corrected_result_field_is_shown_under_the_name_the_findings_use(monkeypatch):
    cited = lambda text: {'text': text, 'passage_ids': ['W1-p0001']}
    shown = lambda text: {'value': text, 'paragraph_ids': ['W1-p0001']}
    corrections = [change('e1', 'result', 'SR1', 'fields/system', cited('Bench rig'), cited('Corrected rig')),
                   change('e2', 'result', 'SR1', 'fields/endpoint', cited('Force'), cited('Torque')),
                   change('e3', 'result', 'SR1', 'fields/reported_uncertainty', cited('SD 1.0'), cited('SD 2.0')),
                   change('e4', 'result', 'SR1', 'fields/value', cited('4.2'), cited('4.3'))]
    answer = {'study_results': [{'id': 'SR1', 'fields': {'setup': shown('Bench rig'), 'outcome': shown('Force'),
                                                         'uncertainty': shown('SD 1.0'), 'value': shown('4.2')}}],
              'syntheses': []}
    fields = shown_with(monkeypatch, corrections, answer)['study_results'][0]['fields']
    assert {name: fields[name]['value'] for name in fields} == {
        'setup': 'Corrected rig', 'outcome': 'Torque', 'uncertainty': 'SD 2.0', 'value': '4.3'}
    assert fields['setup']['corrected']['old']['value'] == 'Bench rig'


def test_the_result_panel_marks_each_corrected_value_and_precision(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    mark = lambda old: {'entry_id': 'e1', 'old': old, 'reason': 'Table 2.', 'decided_by': PERSON}
    graph = {'passages': [{'id': 'R1-p1', 'source_id': 'R1'}], 'protocol_outcomes': [], 'binding_issues': [],
             'references': [], 'studies': [],
             'study_results': [{'id': 'SR1', 'study_id': 'S1', 'outcome': None,
                                'fields': {'value': {'value': '4.3', 'paragraph_ids': ['R1-p1'],
                                                     'corrected': mark({'value': '4.2'})},
                                           'units': None, 'corrected_fields': {'units': mark('N')}},
                                'outcome_result': {'estimate': None, 'corrected_fields': {'estimate': mark({'value': '1.0'})},
                                                   'precision': {'kind': 'standard_deviation',
                                                                 'number': {'value': '2.1', 'paragraph_ids': ['R1-p1']},
                                                                 'corrected': mark({'kind': 'confidence_interval', 'level': {'value': '95'},
                                                                                    'low': {'value': '1.2'}, 'high': {'value': '3.4'}})},
                                                   'groups': []}}]}
    run_dashboard(tmp_path, graph, r'''
const r=graph.study_results[0];
const record=studyResultRecordHtml(graph,r,'');
assert.match(record,/<dt>Value<\/dt><dd><p>4\.3<\/p>[\s\S]*?<span class="badge">Corrected<\/span> was 4\.2 · Table 2\./);
assert.match(record,/<dt>Units<\/dt><dd><span class="muted">Not extracted<\/span><p class="hint"><span class="badge">Corrected<\/span> was N · /);
const html=outcomeResultHtml(graph,r);
assert.match(html,/<dt>Precision<\/dt><dd><p>Standard deviation<\/p><p class="hint"><span class="badge">Corrected<\/span> was 95% confidence interval 1\.2 to 3\.4 · /);
assert.match(html,/<dt>Effect estimate<\/dt><dd>[\s\S]*?<span class="badge">Corrected<\/span> was 1\.0 · /);
''')


def test_a_field_cleared_by_a_correction_keeps_its_notice(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    mark = lambda old: {'entry_id': 'e1', 'old': old, 'reason': 'Table 2.', 'decided_by': PERSON}
    graph = {'passages': [], 'protocol_outcomes': [], 'binding_issues': [], 'references': [],
             'studies': [{'id': 'S1', 'reports': [], 'characteristics': {}, 'registrations': [], 'planned_variables': [],
                          'groups': [{'id': 'G1', 'description': None, 'sample_size': None,
                                      'corrected_fields': {'description': mark({'value': 'Placebo arm'}),
                                                           'sample_size': mark({'value': '40'})}}]}],
             'study_results': [{'id': 'SR1', 'study_id': 'S1', 'outcome': None, 'fields': {},
                                'outcome_result': {'qualitative': None, 'estimate': None, 'precision': None,
                                                   'corrected_fields': {'qualitative': mark({'value': 'Improved'})},
                                                   'groups': [{'group_id': 'G1', 'value': None, 'denominator': None,
                                                               'standard_deviation': None,
                                                               'corrected_fields': {'standard_deviation': mark({'value': '2.5'})}}]}}]}
    run_dashboard(tmp_path, graph, r'''
const table=studyTableHtml(graph);
assert.match(table,/<span class="badge">Corrected<\/span> was Placebo arm · Table 2\./);
assert.match(table,/<p class="hint">Sample size<\/p>[\s\S]*?<span class="badge">Corrected<\/span> was 40 · /);
const html=outcomeResultHtml(graph,graph.study_results[0]);
assert.match(html,/<dt>G1 standard deviation<\/dt><dd>[\s\S]*?<span class="badge">Corrected<\/span> was 2\.5 · /);
assert.match(html,/<dt>Result in words<\/dt><dd>[\s\S]*?<span class="badge">Corrected<\/span> was Improved · /);
''')

def test_a_covered_result_field_cleared_by_a_correction_keeps_its_row(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    mark = lambda old: {'entry_id': 'e1', 'old': old, 'reason': 'Table 2.', 'decided_by': PERSON}
    graph = {'passages': [], 'protocol_outcomes': [], 'binding_issues': [], 'references': [], 'studies': [],
             'study_results': [{'id': 'SR1', 'study_id': 'S1', 'outcome': None,
                                'fields': {'value': None, 'sample_size': None, 'uncertainty': None,
                                           'corrected_fields': {'value': mark({'value': '4.2'}), 'sample_size': mark({'value': '40'}),
                                                                'uncertainty': mark({'value': 'SD 2.0'})}},
                                'outcome_result': {'estimate': None, 'precision': None, 'groups': []}}]}
    run_dashboard(tmp_path, graph, r'''
const record=studyResultRecordHtml(graph,graph.study_results[0],'');
for (const [label,old] of [['Value','4\\.2'],['Sample size','40'],['Uncertainty / statistics','SD 2\\.0']])
  assert.match(record,new RegExp(`<dt>${label}</dt><dd><span class="muted">Not extracted</span><p class="hint"><span class="badge">Corrected</span> was ${old} · `));
assert.doesNotMatch(studyResultRecordHtml(graph,{...graph.study_results[0],fields:{}},''),/<dt>Value<\/dt>/);
''')

def test_serving_and_showing_an_edition_reads_only_the_editions_it_needs(tmp_path, monkeypatch):
    finish(tmp_path)
    first = record(tmp_path, correction('Corrected value', revised()))
    last = review_history.edition(tmp_path)['last_entry']
    review_history.append(tmp_path, correction('Corrected again', revised('Revised twice.'), status='modified'),
                          request_id='r2', expected_last_entry=last, replaces=first)
    hashed = []
    original = contribution_editions._sha
    monkeypatch.setattr(contribution_editions, '_sha', lambda body: hashed.append(len(body)) or original(body))
    assert contribution_editions.body(tmp_path, 3) == editions(tmp_path)[2]['body']
    hashed.clear()
    shown = contribution_editions.annotate({'claims': [{'id': 'C1', 'text': 'Original claim.'}], 'syntheses': []}, tmp_path)
    assert len(hashed) == 1 and shown['contribution_edition']['number'] == 3
    with pytest.raises(KeyError):
        contribution_editions.body(tmp_path, 4)


def test_an_empty_editions_table_reads_as_no_editions():
    import sqlite3
    db = sqlite3.connect(':memory:')
    db.execute(f'CREATE TABLE {contribution_editions.TABLE}(number INTEGER PRIMARY KEY, last_entry TEXT, sha256 TEXT, body BLOB)')
    assert contribution_editions.stored(db) == [] and contribution_editions.stored(db, [1, -1]) == []


def research_content(body):
    return next(a for a in document(body)['result']['artifacts'] if a['name'] == contribution_editions.RESEARCH)['content']


def test_an_edition_keeps_the_research_artifact_escaped_when_the_sealed_one_is(tmp_path):
    finish(tmp_path)
    record(tmp_path, correction('Corrected value', revised('Révised claim.')))
    sealed, corrected = editions(tmp_path)
    assert research_content(sealed['body']).isascii()
    content = research_content(corrected['body'])
    assert content.isascii() and json.loads(content)['claims'][0]['text'] == 'Révised claim.'


def test_an_edition_is_checked_unless_the_run_records_no_verification_and_an_unknown_one_is_refused():
    import pytest
    assert contribution_editions._verify({'claims': []}, {'claims': []}) is None
    for recorded in ({'version': 2}, {}, {'version': None}):
        with pytest.raises(ValueError, match='verification Canary cannot check'):
            contribution_editions._verify({'claims': [], 'verification': recorded}, {'claims': [], 'verification': recorded})
    with pytest.raises(ValueError, match='verification Canary cannot check'):
        contribution_editions._verify({'claims': []}, {'claims': [], 'verification': {'version': 1}})


def test_a_retained_bundle_s_findings_view_carries_the_corrected_values_and_text(tmp_path):
    from canary import compact_bundle
    finish(tmp_path)
    (tmp_path / '.run-reservation').touch()
    compact_bundle.retain(tmp_path)
    record(tmp_path, correction('Corrected value', revised()))
    document = contribution_editions._expanded(contribution_editions.body(tmp_path, 2))
    answer = document['method_metadata']['canary_view']['answer']
    _, research = contribution_editions._research(document)
    assert answer['study_results'] == research['study_results']
    assert answer['study_results'][0]['fields']['value']['text'] == 'Corrected value'
    assert [c['text'] for c in answer['claims']] == ['Revised claim.']
    sealed = contribution_editions._expanded(contribution_editions.body(tmp_path, 1))['method_metadata']['canary_view']['answer']
    assert sealed['study_results'][0]['fields']['value'] != answer['study_results'][0]['fields']['value']


def test_no_edition_is_made_while_the_installed_version_differs_from_the_source(tmp_path, monkeypatch):
    from canary import contribution_editions, evaluation_results
    assert contribution_editions.source_version() == evaluation_results._package()
    contribution_editions.check_installed()
    monkeypatch.setattr(evaluation_results, '_package', lambda: '0.0.1')
    try:
        contribution_editions.check_installed()
    except contribution_editions.InstallMismatch as error:
        assert 'installed as 0.0.1' in str(error)
    else:
        raise AssertionError('a stale install was allowed to make an edition')
    monkeypatch.setattr(contribution_editions, 'source_version', lambda: None)
    contribution_editions.check_installed()


def test_the_source_version_reads_either_quote_and_an_unreadable_version_matches_no_install(tmp_path, monkeypatch):
    from canary import contribution_editions
    source = tmp_path / 'src' / 'canary'
    source.mkdir(parents=True)
    monkeypatch.setattr(contribution_editions, '__file__', str(source / 'contribution_editions.py'))
    (tmp_path / 'pyproject.toml').write_text("[project]\nname = 'canary'\nversion = '1.2.3'\n")
    assert contribution_editions.source_version() == '1.2.3'
    (tmp_path / 'pyproject.toml').write_text('[project]\nname = "canary"\nversion = "0.9.0"  # bumped\n')
    assert contribution_editions.source_version() == '0.9.0'
    (tmp_path / 'pyproject.toml').write_text('[project]\nname = "canary"\nversion = {attr = "x"}\n')
    assert contribution_editions.source_version() == ''
    for empty in ('version = ""', "version = ''"):
        (tmp_path / 'pyproject.toml').write_text(f'[project]\nname = "canary"\n{empty}\n')
        assert contribution_editions.source_version() == ''
        with pytest.raises(contribution_editions.InstallMismatch):
            contribution_editions.check_installed()


def test_correcting_the_population_rebuilds_the_edition_and_marks_the_study(tmp_path, monkeypatch):
    from canary import coverage_runtime
    from test_value_corrections import shared_studies

    bind = coverage_runtime.bind_payload
    def with_sharing(*args, **kwargs):
        payload = bind(*args, **kwargs)
        if not payload.get('study_results'):
            return payload
        studies = json.dumps(shared_studies()['studies']).replace('R1-p1', 'W1-p0001').replace('R1', 'W1')
        payload['studies'] = json.loads(studies)
        payload['studies'][1]['shared_with'] = [dict(json.loads(studies)[0]['shared_with'][0], study_id='S1')]
        payload['study_results'][0]['study_id'] = 'S1'
        return payload
    monkeypatch.setattr(coverage_runtime, 'bind_payload', with_sharing)
    research, _ = finish(tmp_path)
    path = 'shared_with/0/outcomes/0/analysis_population'
    decision = correction('', revised(), 'value:study:S1/' + path)
    decision['correction']['value'] = 'per_protocol'
    record(tmp_path, decision)
    body = contribution_editions.body(tmp_path, 2)
    changes = contribution_editions.listing(tmp_path)[-1]['corrections']
    assert [item['id'] for item in changes] == ['S1', 'S2']
    assert changes[0]['field'] == path
    assert changes[0]['evidence'] == ['W1-p0001']
    assert changes[0]['old'] == 'intention_to_treat'
    sent = document(body)
    _, corrected = contribution_editions._research(sent)
    assert corrected['studies'][0]['shared_with'][0]['outcomes'][0]['analysis_population'] == 'per_protocol'
    shown = contribution_editions.annotate(research, tmp_path)
    row = shown['studies'][0]['shared_with'][0]['outcomes'][0]
    assert row['analysis_population'] == 'per_protocol'
    assert row['corrected_fields']['analysis_population']['old'] == 'intention_to_treat'

    decision = correction('', revised(), 'value:study:S1/shared_with/0/shares')
    decision['correction']['value'] = 'datasets'
    record(tmp_path, decision, 'r2')
    _, corrected = contribution_editions._research(document(contribution_editions.body(tmp_path, 3)))
    link = corrected['studies'][0]['shared_with'][0]
    assert link['shares'] == 'datasets'
    assert link['outcomes'][0]['analysis_population'] == 'per_protocol'
    shown = contribution_editions.annotate(research, tmp_path)
    assert shown['studies'][0]['shared_with'][0]['corrected_fields']['shares']['old'] == 'participants'


def test_dashboard_corrects_what_studies_share_and_their_counts_through_the_value_form(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    from test_value_corrections import HELD, shared_studies

    from canary import value_corrections

    data = shared_studies()
    data['executive_summary'] = [{'text': 'One.', 'claim_ids': ['C2']}, {'text': 'Two.', 'claim_ids': ['C1']}]
    prefix = 'value:study:S1/shared_with/0/'
    forms = {name: value_corrections.field_form(data, prefix + name, HELD) for name in
             ('shares', 'outcomes/0/analysis_population', 'outcomes/0/shared', 'outcomes/0/size', 'outcomes/0/other_size')}
    out = tmp_path / 'decisions.json'
    run_dashboard(tmp_path, {'data': data, 'forms': forms, 'out': str(out)}, r"""
const {data,forms,out}=graph;
const table=studyTableHtml(data);
assert.doesNotMatch(table,/data-correct-shared/);
for (const name of Object.keys(forms)) assert.match(table,new RegExp(`data-correct-value="value:study:S1/shared_with/0/${name}"`));
const population=forms['outcomes/0/analysis_population'], html=valueFormHtml(population,'Strength analysis population');
assert.match(html,/value="per_protocol"/);
assert.match(html,/name="claim:C1"[^>]*value="withdrawn"|value="withdrawn"[^>]*name="claim:C1"/);
assert.match(html,/name="summary:2"/);
assert.doesNotMatch(html,/Claim C2|Summary entry 1/);
const answers={mode:'choice',choice:'per_protocol',reason:'See table 1.',author:'Reviewer',role:'author',other_passages:'',
  'claim:C1':'revised','claim:C1_text':'Revised claim.','summary:2':'revised','summary:2_text':'Revised.',count:'0'};
const data_=(extra={})=>({get:k=>({...answers,...extra})[k] ?? null,getAll:k=>k==='passage' ? ['R1-p1'] : []});
assert.equal(valueProblem(population,data_()),null);
const decided=[valueDecision(population,'Strength analysis population',data_()),
  valueDecision(forms['outcomes/0/shared'],'Strength shared',data_({mode:'count'})),
  valueDecision(forms.shares,'What S1 shares',data_({choice:'datasets'}))];
require('node:fs').writeFileSync(out,JSON.stringify(decided));
""")
    population, shared, shares = json.loads(out.read_text())
    assert population['subject_id'] == prefix + 'outcomes/0/analysis_population'
    assert population['correction'] == {'value': 'per_protocol', 'claims': [{'claim_id': 'C1', 'outcome': 'revised', 'text': 'Revised claim.'}],
                                        'summary': [{'index': 2, 'outcome': 'revised', 'text': 'Revised.'}]}
    assert shared['correction']['value'] == 0
    assert shares['correction']['value'] == 'datasets'
    for decision in (population, shared, shares):
        assert decision['evidence'] == ['R1-p1']
        value_corrections.apply(data, decision, HELD)


@pytest.mark.parametrize('private', ['/Users/example/notes.pdf', 'username: private-operator'])
def test_edition_list_withholds_private_corrections_even_in_later_editions(tmp_path, review_client, monkeypatch, private):
    from canary import api_contract, mcp_server, runs
    monkeypatch.setattr('getpass.getuser', lambda: 'private-operator')
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    first = record(workspace, correction('Corrected value', revised()) | {'reason': private})
    second = review_history.append(workspace, correction('Corrected again', revised('Revised twice.'), status='modified'),
                                   request_id='r2', expected_last_entry=first, replaces=first)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = f'/api/runs/{key}/contribution-editions'
    response = client.get(route)
    assert response.status_code == 200 and private not in response.text
    tool = mcp_server.tool_catalog(api_contract.document())['canary_contribution_editions']
    jsonschema.validate(response.json(), tool['tool'].outputSchema)
    one, two, three = response.json()['editions']
    assert 'corrections_withheld' not in one
    assert two['corrections_withheld'] == three['corrections_withheld'] == 1
    assert two['corrections'] == []
    assert [c['entry_id'] for c in three['corrections']] == [second]
    assert client.get(route + '/3').status_code == 400
    assert contribution_editions.summary(editions(workspace)[-1])['corrections'][0]['reason'] == private


def test_the_api_mcp_and_cli_say_what_correcting_a_field_needs_from_the_latest_edition(tmp_path, review_client,
                                                                                      monkeypatch, capsys):
    import httpx

    from canary import api_contract, cli, command_client, mcp_server, runs
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = f'/api/runs/{key}/value-correction'
    tool = mcp_server.tool_catalog(api_contract.document())['canary_value_correction_form']
    subject = 'value:result:S1/fields/value'
    found = client.get(route, params={'subject': subject})
    assert found.status_code == 200, found.text
    form = found.json()
    jsonschema.validate(form, tool['tool'].outputSchema)
    assert (form['kind'], form['record'], form['id'], form['field'], form['edition']) == ('value', 'result', 'S1',
                                                                                          'fields/value', 1)
    assert [c['claim_id'] for c in form['claims']] == ['C1'] and [s['index'] for s in form['summary']] == [1]
    assert form['current']['passage_ids'] and 'text' in form['current'] and form['paired'] is None
    assert 'W1-p0001' in [p['id'] for p in form['passages']]
    jsonschema.validate({'text': '4.3', 'passage_ids': ['W1-p0001']}, form['schema'])
    saved = client.post(f'/api/runs/{key}/review-decisions', json={'request_id': 'r1', 'expected_last_entry': 'initial',
                                                                    'decision': correction('Corrected value', revised())})
    assert saved.status_code == 200
    later = client.get(route, params={'subject': subject}).json()
    assert later['edition'] == 2 and later['current']['text'] == 'Corrected value'
    digest, cached, excerpts = contribution_editions._FORMS[str(workspace.resolve())]
    assert digest == hashlib.sha256(client.get(f'/api/runs/{key}/contribution-editions/2').content).hexdigest()
    assert set(cached) <= {'studies', 'study_results', 'claims', 'executive_summary'} and 'references' not in cached
    assert excerpts and all(set(found) == {'reference_id', 'text'} and len(found['text']) <= 400 for found in excerpts.values())
    assert later['claims'] == [{'claim_id': 'C1', 'text': 'Revised claim.'}]
    for bad in ('value:result:S1/fields/missing/deeper', 'value:result:S9/fields/value', 'value:result:S1/claims'):
        refused = client.get(route, params={'subject': bad})
        assert refused.status_code == 400 and refused.json()['code'] == 'field_not_correctable', bad
    assert client.get('/api/runs/unknown/value-correction', params={'subject': subject}).status_code == 404
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client',
                        lambda **options: real(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)))
    capsys.readouterr()
    assert cli.main(['decisions', key, '--field', subject, '--port', '8789']) == 0
    assert json.loads(capsys.readouterr().out)['edition'] == 2


def test_the_dashboard_form_records_the_same_edition_as_the_api_and_keeps_a_refused_entry(tmp_path, review_client):
    from test_coverage_evidence_ui import run_dashboard

    from canary import runs
    client, registry, _, _ = review_client
    keys = []
    for name in ('dashboard', 'api'):
        workspace = tmp_path / name
        workspace.mkdir()
        finish(workspace)
        keys.append(runs.adopt_bundle(workspace, 'Saved review ' + name, '', registry)['key'])
    subject = 'value:result:S1/fields/value'
    form = client.get(f'/api/runs/{keys[0]}/value-correction', params={'subject': subject}).json()
    out = tmp_path / 'decision.json'
    run_dashboard(tmp_path, {'form': form, 'out': str(out)}, r"""
const {form,out}=graph;
const html=valueFormHtml(form,'Value');
assert.match(html,/value:result:S1\/fields\/value/);
assert.match(html,/A value with its passages/);
assert.match(html,/name="claim:C1"/);
assert.match(html,/name="summary:1"/);
assert.match(html,/W1-p0001/);
const answers={mode:'cited',text:'Corrected value',reason:'The table gives another value.',author:'Reviewer',role:'review author',
  other_passages:'','claim:C1':'revised','claim:C1_text':'Revised claim.','summary:1':'unchanged'};
const data=(extra={})=>({get:k=>({...answers,...extra})[k] ?? null,getAll:k=>k==='passage' ? ['W1-p0001'] : []});
assert.deepEqual(valueUnanswered(form,data({'claim:C1':null})),['claim C1']);
assert.deepEqual(valueUnanswered(form,data()),[]);
assert.equal(valueProblem(form,data()),null);
assert.equal(valueProblem(form,data({'claim:C1':null})),'Answer for claim C1 before saving.');
assert.equal(valueProblem(form,data({'claim:C1_text':'  '})),'Give the corrected text of claim C1 before saving.');
assert.equal(valueProblem(form,{get:data().get,getAll:()=>[]}),'Cite at least one passage the run holds.');
assert.equal(valueProblem(form,data({reason:' ',role:''})),'Give the reason, your role before saving.');
assert.throws(()=>valueDecision(form,'Value',data({text:'  '})),/^Error: Give the value as the source writes it\.$/);
assert.throws(()=>valueDecision(form,'Value',data({mode:'state',state:'unclear',basis:' '})),/^Error: Give the basis of the state\.$/);
assert.throws(()=>valueDecision({...form,schema:{type:'string'}},'Value',data({mode:'words',words:' '})),/cannot be left empty/);
assert.equal(valueDecision({...form,schema:{type:['string','null']}},'Value',data({mode:'words',words:' '})).correction.value,null);
const decision=valueDecision(form,'Value',data());
assert.deepEqual(decision.correction.value,{text:'Corrected value',passage_ids:['W1-p0001']});
assert.deepEqual(valueDecision(form,'Value',data({mode:'none'})).correction.value,null);
assert.deepEqual(valueDecision(form,'Value',data({mode:'state',state:'unclear',basis:'Not legible.'})).correction.value,
  {state:'unclear',basis:'Not legible.',passage_ids:['W1-p0001']});
assert.throws(()=>valueDecision(form,'Value',data({mode:'json',json:'{'})),/^Error: The new value cannot be read as JSON: /);
const parts={mode:'precision',precision_kind:'confidence_interval',precision_level_as:'none',precision_low_as:'none',
  precision_high_as:'none',precision_number_as:'none',precision_text_as:'none'};
assert.equal(valueDecision(form,'Value',data(parts)).correction.value.level,null);
assert.throws(()=>valueDecision(form,'Value',data({...parts,precision_low_as:'value',precision_low:' '})),
  /Lower bound is recorded as a value but has none; give the value or choose Not recorded\./);
assert.throws(()=>valueDecision(form,'Value',data({...parts,precision_level_as:'unclear',precision_level:''})),
  /Level \(%\) is recorded as a state but has no basis; give the basis\./);
assert.throws(()=>valueDecision(form,'Value',data({...parts,precision_high_as:'value',precision_high:'3.4',precision_high_calculation:'{'})),
  /The calculation of Upper bound cannot be read as JSON: /);
assert.match(studyResultRecordHtml({study_results:[],passages:[],references:[],binding_issues:[]},
  {id:'S1',fields:{setup:{value:'Rig',paragraph_ids:[]},value:{value:'1',paragraph_ids:[]}}},''),
  /data-correct-value="value:result:S1\/fields\/system"[^]*data-correct-value="value:result:S1\/fields\/value"/);
require('node:fs').writeFileSync(out,JSON.stringify(decision));
""")
    decision = json.loads(out.read_text())
    expected = correction('Corrected value', revised())
    assert decision == expected | {'subject': 'Value'}
    for key, sent in zip(keys, (decision, expected)):
        saved = client.post(f'/api/runs/{key}/review-decisions', json={'request_id': 'r1', 'expected_last_entry': 'initial',
                                                                        'decision': sent})
        assert saved.status_code == 200, saved.text
    made = [client.get(f'/api/runs/{key}/contribution-editions').json()['editions'][-1] for key in keys]
    strip = lambda c: {k: v for k, v in c.items() if k not in ('entry_id', 'recorded_at')}
    assert [strip(c) for c in made[0]['corrections']] == [strip(c) for c in made[1]['corrections']]
    assert made[0]['number'] == made[1]['number'] == 2
    refused = client.post(f'/api/runs/{keys[0]}/review-decisions', json={
        'request_id': 'r2', 'expected_last_entry': made[0]['last_entry'],
        'decision': dict(decision, correction=dict(decision['correction'], claims=[]))})
    assert refused.status_code == 400 and refused.json()['code'] == 'edition_refused'


def test_every_value_the_dashboard_form_writes_has_the_shape_its_field_takes(tmp_path):
    from test_coverage_evidence_ui import run_dashboard

    from canary import value_corrections
    fields = {
        'count': ('study', 'count', 'subject_count'),
        'registry': ('study', 'registration', 'registrations/0/registry'),
        'registry_name': ('study', 'registration', 'registrations/0/registry_name'),
        'number': ('study', 'registration', 'registrations/0/number'),
        'characteristic': ('study', 'value', 'characteristics/design'),
        'role': ('result', 'label', 'outcome_result/groups/0/role'),
        'estimate': ('result', 'value', 'outcome_result/estimate'),
        'precision': ('result', 'value', 'outcome_result/precision'),
        'precision_kind': ('result', 'precision_kind', 'outcome_result/precision/kind'),
        'result_field': ('result', 'value', 'fields/value')}
    schemas = {name: value_corrections._field_schema(*spec) for name, spec in fields.items()}
    out = tmp_path / 'values.json'
    run_dashboard(tmp_path, {'schemas': schemas, 'out': str(out)}, r"""
const {schemas,out}=graph, written={};
const calculation={inputs:[{name:'a',value:'1',unit:'N',passage_ids:['W1-p0001']}],formula:'a',assumptions:[]};
const answers={count:'12',choice:null,words:'NCT00000001',state:'unclear',basis:'Not legible.',precision_kind:null,
  precision_level:'95',precision_low:'Not given in the report.',precision_low_as:'measured_not_reported',precision_high:'3.4',
  precision_number_as:'none',precision_text_as:'none',precision_high_passages:'W1-p0009',precision_high_origin:'calculated',precision_high_calculation:JSON.stringify(calculation),precision_number:'',precision_text:'',text:'4.3',
  origin:'calculated',calculation:JSON.stringify(calculation),json:'null',reason:'r',author:'A',role:'author',other_passages:''};
for (const [name,schema] of Object.entries(schemas)) {
  const form={subject_id:'value:study:S1/x',schema,current:null,claims:[],summary:[],passages:[]};
  for (const {mode,options} of shapeModes(schema)) {
    const data={get:k=>k==='mode' ? mode : k==='choice' || k==='precision_kind' ? options?.[0] ?? null
        : k==='origin' && !shapeModes(schema).find(m=>m.mode==='cited')?.origin ? null : answers[k] ?? null,
      getAll:k=>k==='passage' ? ['W1-p0001'] : []};
    written[name+'/'+mode]=valueDecision(form,name,data).correction.value;
  }
}
require('node:fs').writeFileSync(out,JSON.stringify(written));
""")
    written = json.loads(out.read_text())
    modes = {key.split('/')[1] for key in written}
    assert {'count', 'choice', 'words', 'state', 'precision', 'cited', 'none', 'json'} <= modes
    for key, value in written.items():
        name, mode = key.split('/')
        if mode != 'json':
            jsonschema.validate(value, schemas[name])
    assert written['estimate/cited']['origin'] == 'calculated' and written['estimate/cited']['calculation']['formula'] == 'a'
    assert written['registry_name/words'] == 'NCT00000001' and written['count/count'] == 12
    assert written['precision/precision']['level'] == {'text': '95', 'passage_ids': ['W1-p0001'], 'origin': 'reported',
                                                       'calculation': None}
    assert written['precision/precision']['low'] == {'state': 'measured_not_reported', 'basis': 'Not given in the report.',
                                                     'passage_ids': ['W1-p0001']}
    assert written['precision/precision']['high'] == {'text': '3.4', 'passage_ids': ['W1-p0009'], 'origin': 'calculated',
                                                      'calculation': written['estimate/cited']['calculation']}
    assert written['precision/precision']['number'] is None
    for broken in ({'state': 'gone', 'basis': 'x', 'passage_ids': []}, -1, {'kind': 'range'}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(broken, schemas['count'] if broken == -1 else schemas['precision'])



def test_the_dashboard_form_keeps_entries_when_a_newer_edition_rebuilds_it_and_shows_a_part_s_state(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r"""
const el=(name,type,value,checked=false,disabled=false)=>({name,type,value,checked,disabled});
const old={elements:[el('mode','radio','count',true),el('count','number','175'),el('claim:C1','radio','unchanged',true),
  el('claim:C1','radio','revised'),el('claim:C1_text','textarea','Old text.',false,true),el('passage','checkbox','W1-p1',true),
  el('reason','textarea','Flow chart.')]};
const entries=valueEntries(old);
assert.deepEqual(entries.map(e=>e.name),['mode','count','claim:C1','claim:C1','passage','reason']);
const fresh={elements:[el('mode','radio','count'),el('mode','radio','none'),el('count','number',''),el('claim:C1','radio','unchanged'),
  el('claim:C1','radio','revised'),el('claim:C1_text','textarea','New text.',false,true),el('claim:C2','radio','unchanged'),
  el('passage','checkbox','W1-p1'),el('reason','textarea','')]};
refillValueForm(fresh,entries);
const by=(n,v)=>fresh.elements.find(e=>e.name===n && (v===undefined || e.value===v));
assert.equal(by('mode','count').checked,true); assert.equal(by('count').value,'175'); assert.equal(by('claim:C1','unchanged').checked,true);
assert.equal(by('claim:C1_text').value,'New text.'); assert.equal(by('claim:C2').checked,false);
assert.equal(by('passage').checked,true); assert.equal(by('reason').value,'Flow chart.');
const base={edition:3,current:176,claims:[{claim_id:'C1',text:'x'}],summary:[],paired:null};
assert.equal(sameValueForm(base,{...base}),true);
assert.equal(sameValueForm(base,{...base,edition:4}),false);
assert.equal(sameValueForm(base,{...base,claims:[...base.claims,{claim_id:'C2',text:'y'}]}),false);
const schema={anyOf:[{type:'object',properties:{kind:{enum:['confidence_interval']},level:{}}}]};
const html=valueFormHtml({subject_id:'value:result:SR1/outcome_result/precision',schema,edition:2,claims:[],summary:[],passages:[],
  current:{kind:'confidence_interval',level:{state:'measured_not_reported',basis:'Not stated.',passage_ids:['W1-p2']},low:{text:'1.2',passage_ids:['W1-p3']}}},'Precision');
assert.match(html,/name="precision_level_as"><option value="value">A value<\/option><option value="none">Not recorded<\/option><option value="not_measured">Not measured<\/option><option value="measured_not_reported" selected>/);
assert.match(html,/name="precision_level" value="Not stated\."/);
assert.match(html,/name="precision_level_passages" value="W1-p2"/);
assert.match(html,/name="precision_low_as"><option value="value" selected>/);
const calc=valueFormHtml({subject_id:'value:result:SR1/outcome_result/precision',schema,edition:2,claims:[],summary:[],passages:[],
  current:{kind:'confidence_interval',low:{text:'1.2',passage_ids:[],origin:'calculated',calculation:{inputs:[],formula:'a-b',assumptions:[]}}}},'Precision');
assert.match(calc,/name="precision_low_origin"><option value="reported">Reported<\/option><option value="calculated" selected>/);
assert.match(calc,/name="precision_low_calculation" rows="3">\{\n  &quot;inputs&quot;: \[\],\n  &quot;formula&quot;: &quot;a-b&quot;/);
assert.match(html,/name="precision_high_as"><option value="value">A value<\/option><option value="none" selected>/);
""")


def test_the_correction_form_skips_malformed_entries_and_keeps_only_what_it_reads():
    from canary import value_corrections
    payload = {'studies': [7, {'id': 'S1', 'subject_count': 40, 'reports': 'R1', 'shared_with': [],
                                 'characteristics': {}, 'groups': [], 'planned_variables': [], 'registrations': []}],
               'study_results': [None, {'id': 'SR1', 'study_id': 'S1', 'reference_ids': 'R1'}],
               'claims': ['broken', {'text': 'no id', 'study_result_ids': ['SR1']},
                          {'id': 'C1', 'text': 'Forty took part.', 'study_result_ids': ['SR1']},
                          {'id': 'C2', 'study_result_ids': 'SR1'}],
               'executive_summary': ['broken', {'text': 'Forty.', 'claim_ids': ['C1']}]}
    form = value_corrections.field_form(payload, 'value:study:S1/subject_count', {'W1-p1': {'reference_id': 'R1', 'text': 'x'}})
    assert form['claims'] == [{'claim_id': 'C1', 'text': 'Forty took part.'}]
    assert form['summary'] == [{'index': 2, 'text': 'Forty.'}]
    assert form['passages'] == [] and form['current'] == 40 and form['kind'] == 'count'
    shared = {'studies': [7, {'id': 'S1', 'shared_with': [{'study_id': 'S2', 'shares': 'participants'}], 'reports': []},
                          {'id': 'S2', 'shared_with': ['bad', None, {'study_id': 'S1', 'shares': 'participants'}]}],
              'study_results': [], 'claims': []}
    assert value_corrections.field_form(shared, 'value:study:S1/shared_with/0/shares', {})['paired'] == \
        {'id': 'S2', 'field': 'shared_with/2/shares'}
    shared['studies'][2]['shared_with'] = 'garbage'
    assert value_corrections.field_form(shared, 'value:study:S1/shared_with/0/shares', {})['paired'] is None


def test_every_correctable_field_with_no_value_keeps_its_correct_control(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r"""
const g={study_results:[],passages:[],references:[],binding_issues:[],claims:[],executive_summary:[]};
const result=studyResultRecordHtml(g,{id:'R1',fields:{},outcome_result:{qualitative:null,time_point:null,effect_measure:null,
  estimate:null,precision:null,outcome_kind:'continuous',timing:null,quantities:[{kind:'dose',value:null,low:null,high:null,unit:'mg'}],
  groups:[{group_id:'G1',role:'intervention',events:null,value:null,standard_deviation:null,denominator:null}]}},'');
for (const path of ['outcome_result/qualitative',
  'outcome_result/groups/0/events','outcome_result/groups/0/standard_deviation','outcome_result/timing','outcome_result/quantities/0/value'])
  assert.match(result,new RegExp(`data-correct-value="value:result:R1/${path}"`),path);
const table=studyTableHtml({...g,studies:[{id:'S1',reports:[],registrations:[],characteristics:{},planned_variables:[],shared_with:[],
  groups:[{id:'G1',description:null,sample_size:null}]}],study_summary:{}});
for (const path of ['groups/0/description','groups/0/sample_size'])
  assert.match(table,new RegExp(`data-correct-value="value:study:S1/${path}"`),path);
""")


def test_cancel_stops_a_correction_being_checked_and_a_re_render_keeps_other_open_forms(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    run_dashboard(tmp_path, {}, r"""
let click;
const posts=[];
global.document={addEventListener:(type,f)=>{click=f;},getElementById:()=>({})};
global.localStorage={getItem:()=>null,setItem:()=>{}};
global.FormData=function(form){return form.data;};
const held={subject_id:'value:result:R1/outcome_result/qualitative',edition:1,schema:{type:['string','null']},current:null,
  claims:[],summary:[],passages:[{id:'W1-p1',reference_id:'W1',text:'Text.'}],paired:null};
let gate;
global.fetch=async (path,opts)=>{
  if (opts?.method==='POST') { posts.push(path); return {ok:true,json:async()=>({last_entry:'2'})}; }
  if (gate) await gate;
  return {ok:true,json:async()=>path.includes('review-decisions') ? {entries:[],last_entry:'1'} : held};
};
const control=()=>({disabled:false});
const makeForm=()=>{
  const parts={'[data-cancel-value]':control(),'.discussion-status':{textContent:''},'[type="submit"]':control()};
  return {dataset:{},parts,removed:false,querySelector:s=>parts[s] ?? null,addEventListener(){},remove(){this.removed=true;},
    data:{get:k=>({mode:'words',words:'Fewer episodes.',reason:'Table 2.',author:'Reviewer',role:'author',other_passages:''})[k] ?? null,
      getAll:k=>k==='passage' ? ['W1-p1'] : []}};
};
const makeButton=()=>{
  const b={dataset:{correctValue:held.subject_id,correctLabel:'Result in words'},textContent:'Correct',disabled:false,isConnected:true,
    closest:()=>b,focus(){},insertAdjacentHTML(){b.nextElementSibling=makeForm();},after(form){b.nextElementSibling=form;}};
  return b;
};
S.selected='k';
setUpValueCorrections();
(async()=>{
  const button=makeButton();
  await click({target:button});
  const form=button.nextElementSibling;
  let release; gate=new Promise(r=>{release=r;});
  const saving=form.onsubmit({preventDefault(){}});
  await new Promise(r=>setTimeout(r,0));
  assert.equal(form.parts['.discussion-status'].textContent,'Checking the latest edition…');
  form.parts['[data-cancel-value]'].onclick();
  assert.ok(form.removed);
  release(); gate=null;
  await saving;
  assert.deepEqual(posts,[]);

  const other=makeButton();
  await click({target:other});
  const open=other.nextElementSibling;
  assert.equal(open.dataset.correctFor,held.subject_id);
  const fresh=makeButton();
  const el={innerHTML:'',contains:()=>false,querySelectorAll:s=>s==='form.value-correction[data-correct-for]' ? [open] : s==='[data-correct-value]' ? [fresh] : []};
  preserveRender(el,'<p>re-rendered</p>');
  assert.equal(fresh.nextElementSibling,open);
  assert.equal(fresh.disabled,true);
  open.parts['[data-cancel-value]'].onclick();
  assert.equal(fresh.disabled,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")


def test_a_corrected_allocation_or_randomised_arms_is_added_to_a_record_saved_before_them(monkeypatch):
    allocation = {'value': 'non_randomised', 'basis': 'Assigned by clinic.', 'passage_ids': ['W1-p0002']}
    answer = {'studies': [{'id': 'S1', 'characteristics': {'design': {'value': 'Randomised trial', 'paragraph_ids': []}}}],
              'study_results': [{'id': 'R1', 'study_id': 'S1'}], 'claims': [], 'syntheses': []}
    shown = shown_with(monkeypatch, [change('e1', 'study', 'S1', 'characteristics/allocation', None, allocation),
                                     change('e2', 'result', 'R1', 'compares_randomised_arms', None, 'no')], answer)
    found = shown['studies'][0]['characteristics']['allocation']
    assert (found['value'], found['paragraph_ids'], found['corrected']['entry_id']) == ('non_randomised', ['W1-p0002'], 'e1')
    assert shown['study_results'][0]['compares_randomised_arms'] == 'no'
    assert shown['study_results'][0]['corrected_fields']['compares_randomised_arms']['entry_id'] == 'e2'
    from canary.claim_envelopes import Values, allocation as read
    assert read(shown['studies'][0], Values(True)) == {'allocation': 'non_randomised', 'from': 'allocation'}
