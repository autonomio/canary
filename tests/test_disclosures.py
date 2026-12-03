import json

import pytest

from canary import compact_bundle, disclosures, runs
from canary.disclosures import collect, declared, public_link
from test_compact_bundle import prepared
from test_review_decisions_api import review_client  # noqa: F401


def person(name='A. Lee'):
    return {'kind': 'person', 'name': name, 'role': 'author', 'identity': 'self_declared'}


def disclosure(field, judgement, reason, *evidence, name='A. Lee'):
    return {'subject': field.replace('_', ' '), 'subject_id': 'disclosure:' + field, 'judgement': judgement, 'status': 'accepted',
            'reason': reason, 'evidence': list(evidence) or ['Author statement'], 'proposed_by': None,
            'decided_by': person(name), 'checked_by': None}


def entries(*decisions):
    return [dict(id=f'e{n}', replaces=None, recorded_at='2026-12-03T09:00:00+00:00', decision=d) for n, d in enumerate(decisions, 1)]


@pytest.mark.parametrize('location, public', [
    ('https://osf.io/abc12/', True), ('https://github.com/lab/review-code', True), ('http://osf.io/abc12/', False),
    ('/Users/lee/review/data.csv', False), ('file:///Users/lee/data.csv', False), ('data/extracted.csv', False),
    ('https://localhost/data', False), ('https://127.0.0.1/data', False), ('https://10.0.0.4/data', False),
    ('https://nas.local/data', False), ('https://intranet/data', False), ('https://8.8.8.8/data', True), (None, False)])
def test_only_an_https_address_on_a_public_host_is_a_public_link(location, public):
    assert public_link(location) is public


def test_a_disclosure_must_name_a_known_field_and_a_judgement_it_takes():
    disclosures.validate(disclosure('support', 'stated', 'Funded by the Lake Trust, grant LT-42.'))
    with pytest.raises(ValueError, match='Unknown disclosure'):
        disclosures.validate(disclosure('budget', 'stated', 'Funded.'))
    with pytest.raises(ValueError, match='takes the judgement public or on_request or not_available'):
        disclosures.validate(disclosure('materials:code', 'stated', 'On GitHub.'))


def test_declared_registration_rationale_and_amendments_are_read_from_the_review():
    spec = {'registration': {'status': 'registered', 'registry': 'PROSPERO', 'identifier': 'CRD42026000001',
                             'registered_on': '2026-11-01', 'record_url': 'https://www.crd.york.ac.uk/prospero/CRD42026000001'}}
    versions = [{'number': 1, 'plan': {'rationale': 'Caffeine dosing advice varies by sport.'}},
                {'number': 2, 'recorded_at': '2026-12-01T10:00:00+00:00', 'stage': 'After search results were available',
                 'changed': ['queries'], 'reason': 'Added a registry search.', 'plan': {}}]
    found = declared(spec, versions)
    assert found['registration'][0]['text'] == 'PROSPERO, CRD42026000001, registered on 2026-11-01'
    assert found['registration'][0]['public_links'] == ['https://www.crd.york.ac.uk/prospero/CRD42026000001']
    assert found['rationale'][0]['text'] == 'Caffeine dosing advice varies by sport.'
    assert found['amendments'][0]['text'] == ('Amendment 1, recorded 2026-12-01T10:00:00+00:00, after search results were '
                                             'available: changed queries. Reason: Added a registry search.')
    assert declared({'registration': {'status': 'unregistered'}}, [])['registration'][0]['judgement'] == 'unregistered'
    assert declared(None, None) == {}


def test_each_field_is_listed_and_a_local_path_is_never_a_public_link():
    found = collect({}, entries(
        disclosure('support', 'stated', 'Funded by the Lake Trust, grant LT-42.', 'Grant LT-42'),
        disclosure('sponsor_roles', 'none', 'The funder had no role in the review.'),
        disclosure('competing_interests', 'none', 'The authors declare no competing interests.'),
        disclosure('materials:code', 'public', 'Analysis scripts.', 'https://github.com/lab/review-code'),
        disclosure('materials:extracted_data', 'public', 'Extracted data.', '/Users/lee/review/extracted.csv'),
        disclosure('materials:forms', 'on_request', 'Forms are shared on request from A. Lee, a.lee@example.org.'),
        disclosure('protocol', 'available', 'Protocol on OSF.', 'https://osf.io/abc12/'),
        disclosure('protocol', 'available', 'Protocol in the supplement.', 'Supplement S1', name='B. Ortiz')))
    fields = {item['field']: item for item in found}
    assert list(fields) == list(disclosures.FIELDS)
    assert {name for name, item in fields.items() if item['status'] == 'unanswered'} == {
        'description', 'rationale', 'registration', 'amendments', 'interest_management', 'materials:analysis_data',
        'materials:other'}
    assert fields['protocol']['status'] == 'disagreeing'
    code, data = fields['materials:code']['statements'][0], fields['materials:extracted_data']['statements'][0]
    assert code['public_links'] == ['https://github.com/lab/review-code'] and code['warning'] is None
    assert data['public_links'] == [] and data['other_locations'] == ['/Users/lee/review/extracted.csv']
    assert data['warning'].startswith('No public link was supplied.')
    answers = disclosures.checklist_answers(found)
    assert {key: status for key, (status, _) in answers.items()} == {
        '24b:1': 'partial', '25:1': 'complete', '25:2': 'complete', '26:1': 'complete', '26:2': 'inapplicable',
        '27:1': 'partial', '27:2': 'partial', '27:3': 'complete'}
    assert answers['25:1'][1][0]['text'].splitlines() == [
        'Financial and other support · Stated: Funded by the Lake Trust, grant LT-42.', 'Location given: Grant LT-42 (not a public link)']
    assert answers['25:1'][1][0]['evidence'] == ['e1', 'Grant LT-42'] and answers['25:1'][1][0]['supplier'] == 'author'


def test_disclosures_reach_the_methods_appendix_and_checklist_through_the_api(tmp_path, review_client, monkeypatch):  # noqa: F811
    import test_research_bundle
    monkeypatch.setattr(test_research_bundle, 'DECLARATION', test_research_bundle.DECLARATION + (
        "registration: {status: registered, registry: PROSPERO, identifier: CRD42026000001, "
        "record_url: 'https://www.crd.york.ac.uk/prospero/CRD42026000001'}\n"))
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    route = '/api/runs/review/review-decisions'
    last = 'initial'
    for n, record in enumerate([disclosure('support', 'stated', 'Funded by the Lake Trust, grant LT-42.', 'Grant LT-42'),
                                disclosure('materials:extracted_data', 'public', 'Extracted data.', '/Users/lee/extracted.csv'),
                                disclosure('materials:analysis_data', 'on_request', 'Shared for replication.', 'lee@lake.example'),
                                disclosure('materials:forms', 'on_request', 'Shared for replication.')]):
        last = client.post(route, json=dict(request_id=f'd{n}', expected_last_entry=last, decision=record)).json()['last_entry']
    rejected = client.post(route, json=dict(request_id='bad', expected_last_entry=last,
                                            decision=disclosure('materials:code', 'stated', 'On GitHub.')))
    assert rejected.status_code == 400 and 'takes the judgement' in rejected.json()['error']
    for compacted in (False, True):
        if compacted:
            compact_bundle.retain(workspace)
        appendix = client.get('/api/runs/review/prisma/methods').json()
        section = {e['label']: e['text'] for s in appendix['sections'] if s['title'] == 'Disclosures' for e in s['entries']}
        assert section['Financial and other support'].splitlines() == [
            'Stated: Funded by the Lake Trust, grant LT-42.', 'Location given: Grant LT-42 (not a public link)',
            'Recorded by: A. Lee, author (self-declared), ' + client.get(route).json()['entries'][0]['recorded_at']]
        assert section['Data extracted from included studies'].splitlines()[:2] == [
            'Publicly available: Extracted data.', 'Location given: /Users/lee/extracted.csv (not a public link)']
        assert section['Data used for the analyses'].splitlines()[:2] == [
            'Available on request: Shared for replication.', 'Contact: lee@lake.example']
        forms = section['Data collection forms'].splitlines()
        assert forms[0] == 'Available on request: Shared for replication.' and forms[1].startswith('Recorded by: A. Lee')
        assert forms[2] == 'No contact was given. Name who handles requests and how to reach them.'
        assert section['Registration'].splitlines() == [
            'Registered: PROSPERO, CRD42026000001', 'Public link: https://www.crd.york.ac.uk/prospero/CRD42026000001',
            'Source: research declaration']
        assert section['Competing interests'] == 'Not answered.'
        assert 'disclosure:FIELD' in section['Recording a disclosure']
        checklist = {i['id']: i for i in client.get('/api/runs/review/prisma/checklist').json()['items']}
        assert checklist['24a']['elements'][0]['status'] == 'complete'
        assert checklist['25']['elements'][0]['status'] == 'complete'
        assert checklist['25']['elements'][1]['status'] == 'missing'
        assert checklist['26']['elements'][0]['status'] == 'missing'
        assert checklist['27']['elements'][1]['status'] == 'partial'


def test_the_dashboard_offers_the_same_disclosures_and_answers_as_the_api():
    import json
    import re
    from pathlib import Path
    page = (Path(__file__).parent.parent / 'scripts/dashboard/index.html').read_text()
    fields = json.loads(re.search(r'const DISCLOSURES = (\{.*?\});', page)[1])
    assert fields == {name: [label, list(answers)] for name, (label, answers) in disclosures.FIELDS.items()}
    assert json.loads(re.search(r'const DISCLOSURE_ANSWERS = (\{.*?\});', page)[1]) == disclosures.JUDGEMENTS
    assert re.findall(r'<option value="([^"]+)">', page.split('id="disclosure-field">')[1].split('</select>')[0]) == list(disclosures.FIELDS)


def test_an_author_statement_without_links_names_no_location():
    found = collect({}, entries(disclosure('support', 'stated', 'No funding.'),
                                {**disclosure('protocol', 'not_prepared', 'No protocol.'), 'evidence': ['Statement by A. Lee']}))
    fields = {item['field']: item for item in found}
    assert [s['other_locations'] for s in fields['support']['statements'] + fields['protocol']['statements']] == [[], []]
    assert disclosures.statement_lines(fields['support']['statements'][0]) == ['Stated: No funding.']


def test_material_shared_on_request_names_its_contact_or_is_flagged():
    found = collect({}, entries(disclosure('materials:extracted_data', 'on_request', 'Shared for replication.', 'Author statement'),
                                disclosure('materials:code', 'on_request', 'Shared for replication.', 'lee@lake.example')))
    fields = {item['field']: item for item in found}
    unnamed, = fields['materials:extracted_data']['statements']
    named, = fields['materials:code']['statements']
    assert unnamed['warning'].startswith('No contact was given.') and named['warning'] is None
    assert disclosures.statement_lines(named) == ['Available on request: Shared for replication.', 'Contact: lee@lake.example']
    answers = disclosures.checklist_answers(found)
    assert answers['27:3'][0] == 'partial'
    noted, = collect({}, entries(disclosure('materials:other', 'on_request', 'Shared for replication.', 'Supplement S1')))[-1]['statements']
    assert noted['warning'].startswith('No contact was given.')
    assert disclosures.statement_lines(noted)[1] == 'Location given: Supplement S1 (not a public link)'


def test_an_older_retained_appendix_reads_rationale_and_amendments_from_its_saved_protocol(tmp_path, monkeypatch):
    from canary import methods, review_history
    prepared(tmp_path)
    manifest = compact_bundle.retain(tmp_path)
    versions = [dict(number=1, sha256='a' * 64, plan=dict(rationale='Caffeine trials disagree.')),
                dict(number=2, sha256='b' * 64, recorded_at='2026-12-01T09:00:00+00:00', stage='After screening', changed=['eligibility'],
                     reason='Added cycling-only trials.', plan={})]
    monkeypatch.setattr(review_history, 'retained_methods', lambda *_: dict(question='Q', searches=[], sections=[], protocol_versions=versions))
    appendix = methods.with_history(methods.for_bundle(tmp_path, manifest, None, {}), [])
    fields = {item['field']: item for item in appendix['disclosures']}
    assert fields['rationale']['statements'][0]['text'] == 'Caffeine trials disagree.'
    assert fields['amendments']['statements'][0]['text'].startswith('Amendment 1, recorded 2026-12-01T09:00:00+00:00, after screening')
    assert fields['registration']['status'] == 'unanswered'
    section = {e['label']: e['text'] for s in appendix['sections'] if s['title'] == 'Disclosures' for e in s['entries']}
    assert 'a declared registration appears only under Protocol registration' in section['Research declaration']


def test_an_unreadable_declaration_is_named_and_not_read_as_unanswered(tmp_path):
    from canary import methods, review_protocol
    review_protocol.save_plan(tmp_path, dict(question='When?', eligibility={'core': 'Adults'}, outcomes=['Strength'],
                                             queries=[dict(id='Q1', search='strength')], rationale='Trials disagree.'))
    (tmp_path / 'run-spec.json').write_text('{not json')
    appendix = methods.with_history(methods.report({}, tmp_path), [])
    assert appendix['declaration'] == 'unreadable'
    section = {e['label']: e['text'] for s in appendix['sections'] if s['title'] == 'Disclosures' for e in s['entries']}
    assert section['Research declaration'].startswith('Canary could not read the saved research declaration')
    assert section['Rationale'].startswith('Stated: Trials disagree.')
    registration = [e['text'] for s in appendix['sections'] if s['title'] == 'Protocol registration' for e in s['entries']]
    assert registration == ['Canary could not read the saved research declaration, so the registration is not shown.']
    (tmp_path / 'run-spec.json').write_text(json.dumps({'registration': {'status': 'unregistered'}}))
    readable = methods.with_history(methods.report({}, tmp_path), [])
    assert readable['declaration'] == 'read' and 'Research declaration' not in {
        e['label'] for s in readable['sections'] if s['title'] == 'Disclosures' for e in s['entries']}
