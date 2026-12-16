import copy
import json
from pathlib import Path

import httpx
import jsonschema
import pytest

from canary import api_contract, assessments, bundle_connectors, cli, command_client, mcp_server, runs
from canary.dashboard import research_bundle
import romyasamit_review as fixture
from test_coverage_evidence_ui import run_dashboard
import test_review_decisions_api

SOFTWARE = {'kind': 'software', 'name': 'Fixture proposer', 'model_version': 'fixture-1',
            'prompt_reference': 'tests/test_assessments.py'}
PERSON = {'kind': 'person', 'name': 'A. Reviewer', 'role': 'reviewer', 'identity': 'self_declared'}
CHECKER = {'kind': 'person', 'name': 'B. Checker', 'role': 'reviewer', 'identity': 'self_declared'}
ITT = 'result:' + fixture.RESULT_KEY
NO_REASON = 'No reason given by the review authors'
review_client = test_review_decisions_api.review_client


def saved(tmp_path: Path, client: httpx.Client, registry: Path) -> tuple[Path, str, str, dict]:
    workspace = tmp_path / 'review'
    workspace.mkdir()
    fixture.build(workspace)
    before = bundle_connectors.resolvent(workspace)
    key = runs.adopt_bundle(workspace, 'Synbiotic review', '', registry)['key']
    last = 'initial'
    for request_id, decision in fixture.decisions(workspace):
        last = post(client, key, request_id, last, decision)
    return workspace, key, last, before


def post(client: httpx.Client, key: str, request_id: str, last: str, decision: dict, replaces: str | None = None,
         status: int = 200) -> str | None:
    response = client.post(f'/api/runs/{key}/review-decisions',
                           json={'request_id': request_id, 'expected_last_entry': last, 'decision': decision,
                                 **({'replaces': replaces} if replaces else {})})
    assert response.status_code == status, response.json()
    return response.json().get('last_entry')


def authors(workspace: Path, study: str) -> dict:
    return next(d for r, d in fixture.decisions(workspace) if r == 'bias-' + study)


def read(client: httpx.Client, key: str) -> dict:
    response = client.get(f'/api/runs/{key}/assessments')
    assert response.status_code == 200, response.json()
    return response.json()


def by_study(body: dict) -> dict:
    return {s['study_id']: s for s in body['studies']}


def test_every_included_study_has_the_review_authors_result_level_assessment(tmp_path, monkeypatch, capsys,
                                                                                review_client):
    client, registry, _, dispatch = review_client
    workspace, key, _, before = saved(tmp_path, client, registry)
    body = read(client, key)
    tool = mcp_server.tool_catalog(api_contract.document())['canary_review_assessments']
    jsonschema.validate(body, tool['tool'].outputSchema)
    assert tool['path'] == '/api/runs/{key}/assessments'
    assert body['counts'] == {'studies': 6, 'assessed': 6, 'proposals_not_checked': 0, 'disputed': 0}
    studies = by_study(body)
    differs, reasons, missing = set(), [], 0
    for study_id, study in studies.items():
        [subject] = study['assessments']
        [entry] = subject['current']
        assert subject['subject_id'] == f'bias:{study_id}/{ITT}' and not subject['proposals'] and not subject['disputed']
        assert entry['level'] == 'result' and entry['result']['outcome'] == fixture.OUTCOME
        assert entry['outcomes'] == [fixture.OUTCOME] and entry['method']['name'] == 'RoB 2'
        assert entry['counts_as_review_assessment'] and entry['decided_by']['role'] == 'review author'
        assert entry['standing'] == ('decided by The authors of Romyasamit et al. 2026, review author (self-declared), '
                                     'not checked by a second person')
        assert 'third reviewer' in entry['reason'] and entry['evidence']
        assert all(d['evidence'] and len(d['questions']) >= 3 for d in entry['domains'])
        for part in [*entry['domains'], dict(entry['overall'], id='overall')]:
            if part['reason_given']:
                reasons.append((study_id, part['id']))
                assert all(r['source'] == 'review' and 'Section 3.3' in r['location'] for r in part['reasons'])
            else:
                missing += part['reason_text'] == NO_REASON
            if part['algorithm'] and part['algorithm']['differs']:
                differs.add((study_id, part['id'], part['judgement']['text'], part['algorithm']['judgement']['text']))
    assert sorted(reasons) == [('S1', 'D3'), ('S2', 'D3'), ('S2', 'overall'), ('S5', 'D3'), ('S6', 'D2')]
    assert missing == 31
    assert differs == {('S1', 'D3', 'Some concerns', 'Low'), ('S5', 'D3', 'Some concerns', 'Low')}
    for study_id, reason in (('S1', 'closed access'), ('S2', "its licence (CC BY-NC-SA) doesn't allow this repo to hold it")):
        [report] = studies[study_id]['reports']
        assert report['held'] is False and report['status'] == 'No text held by Canary' and report['reason'] == reason
        assert report['looked'] and 'review author' in report['read_by']
        assert studies[study_id]['canary_reading'] == 'unavailable'
        assert 'extraction and passages are unavailable' in studies[study_id]['canary_reading_note']
    assert all(studies[s]['canary_reading'] == 'available' and studies[s]['reports'][0]['read_by'] == 'Canary'
               for s in ('S3', 'S4', 'S5', 'S6'))
    assert bundle_connectors.resolvent(workspace) == before
    graph = research_bundle(workspace)['answer']
    for study_id, reference in (('S1', 'W2468681641'), ('S2', 'W2517044150')):
        found = [i for i in graph['binding_issues'] if i.get('study_id') == study_id and 'study_result_id' not in i
                 and i['kind'] != 'missing_planned_outcome']
        assert {(i['kind'], i.get('field')) for i in found} == {('missing_study_report', None),
                                                                ('lacks_study_passage', 'report ' + reference)}
        assert studies[study_id]['status_replaces'] == found
    assert all(not studies[s]['status_replaces'] for s in ('S3', 'S4', 'S5', 'S6'))
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(body) + r''';
const html=studyTableHtml(graph);
assert.doesNotMatch(html,/role="alert">[^<]*(Report W|report W)/);
assert.doesNotMatch(html,/Report W[^<]*cites no source passage|is not a committed source/);
assert.match(html,/Result itt_eradication-Islek estimate cites no source passage/);
assert.equal((html.match(/<strong>No text held by Canary<\/strong>/g) || []).length, 2);
''')

    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: httpx_client(transport=httpx.MockTransport(dispatch), **kwargs))
    assert cli.main(['assessments', key]) == 0
    assert json.loads(capsys.readouterr().out) == body


httpx_client = httpx.Client


def test_closed_and_unheld_reports_are_reported_as_read_by_people_and_the_flow_agrees(tmp_path, review_client):
    client, registry, _, _ = review_client
    _, key, _, _ = saved(tmp_path, client, registry)
    appendix = client.get(f'/api/runs/{key}/prisma/methods').json()
    flow = appendix['flow']
    assert flow['eligibility'] == {'assessed': 6, 'excluded': 0, 'undecided': 0, 'included': 6, 'included_unheld': 2}
    assert flow['retrieval']['not_retrieved'] == 0 and flow['retrieval']['not_held'] == 2
    assert flow['differences'] == [] and flow['final']
    rows = {(r['stage'], r['label']): r['value'] for r in flow['table']}
    assert rows[('Included', 'Reports included')] == '6 (2 without a text held by Canary)'
    assert rows[('Retrieval', 'No text held by Canary; assessed by people')] == '2'
    assert ('Retrieval', 'Fetched without a recorded screening decision') not in rows
    texts = {e['label']: e['text'] for s in appendix['sections'] for e in s['entries']}
    islek = texts['W2468681641 · no text held by Canary']
    assert 'No text held by Canary: closed access.' in islek and 'Canary looked at Europe PMC' in islek
    assert 'Read and assessed by The authors of Romyasamit et al. 2026, review author (self-declared), not by Canary.' in islek
    assert "its licence (CC BY-NC-SA) doesn't allow this repo to hold it" in texts['W2517044150 · no text held by Canary']
    assert texts['Reports sought but not retrieved'] == '0'
    assert 'Report W2468681641 (primary report): match confirmed' in texts['S1 · study']
    assert 'No text held by Canary (closed access); read by The authors' in texts['S1 · study']
    assert 'No text held by Canary' not in texts['S3 · study']
    assert texts['Studies included'].startswith('Core evidence: 6 studies from 6 reports.')


def test_a_full_report_disagreement_keeps_the_report_unheld_and_names_both_readers(tmp_path, review_client):
    client, registry, _, _ = review_client
    workspace, key, last, _ = saved(tmp_path, client, registry)
    inclusion = next(d for r, d in fixture.decisions(workspace) if r == 'full-report-Islek')
    post(client, key, 'second-reader', last, dict(inclusion, judgement='exclude', decided_by=PERSON,
                                                   reason='Excluded on a second reading.'))
    appendix = client.get(f'/api/runs/{key}/prisma/methods').json()
    [islek] = [row for row in appendix['records']['unheld'] if row['id'] == 'W2468681641']
    assert islek['eligibility'] == 'uncertain'
    assert islek['decided_by'] == 'The authors of Romyasamit et al. 2026, review author (self-declared); A. Reviewer, reviewer (self-declared)'
    assert appendix['flow']['retrieval']['not_held'] == 2 and appendix['flow']['eligibility']['included_unheld'] == 1
    [s1] = [s for s in read(client, key)['studies'] if s['study_id'] == 'S1']
    assert s1['reports'][0]['status'] == 'No text held by Canary' and 'A. Reviewer' in s1['reports'][0]['read_by']


def test_the_checklist_and_html_report_show_each_assessment_beside_its_study(tmp_path, review_client):
    client, registry, _, _ = review_client
    _, key, _, _ = saved(tmp_path, client, registry)
    items = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    text = {f"{i}:{n}": '\n'.join(p['text'] for p in items[i]['elements'][n - 1]['passages'])
            for i in ('11', '18', 'abstract-9') for n in range(1, len(items[i]['elements']) + 1)}
    assert text['11:1'].startswith('RoB 2 (version 2019). Sterne JAC')
    assert 'D3: Bias due to missing outcome data' in text['11:2']
    assert text['11:3'] == 'An overall judgement was made by: RoB 2 overall judgement as applied by the review authors (version 2019)'
    assert text['11:4'] == 'No change to the method was recorded.'
    assert 'third reviewer (T.D.)' in text['11:6'] and '0 of 6 assessments were checked' in text['11:6']
    assert text['11:8'] == 'No automation tool proposed or made these assessments.'
    assert items['18']['elements'][0]['status'] == 'complete' and items['18']['elements'][1]['status'] == 'partial'
    assert 'S2 · Shafaghi A.' in text['18:1'] and 'overall High' in text['18:1']
    assert f'S4 D1 (Some concerns): {NO_REASON}' in text['18:2']
    assert 'S2 Overall (High): The high-risk judgment for Shafaghi et al. [26]' in text['18:2']
    assert 'Risk of bias (RoB 2), overall: 5 some concerns, 1 high of 6 assessed results.' in text['abstract-9:1']
    html = client.get(f'/api/runs/{key}/prisma/report').content.decode()
    assert '<h2>Risk of bias in individual studies</h2>' in html
    assert 'No text held by Canary for report W2468681641: closed access. Canary looked at ' in html
    assert 'Read by The authors' in html
    assert 'RoB 2 algorithm from the recorded answers: Low. The recorded judgement stands.' in html
    assert NO_REASON in html and 'auditor&#x27;s uncertainty grade' in html


def test_a_model_proposal_stays_proposed_until_a_person_decides_and_a_check_is_its_own_entry(tmp_path, review_client):
    client, registry, _, _ = review_client
    workspace, key, last, _ = saved(tmp_path, client, registry)
    proposal = copy.deepcopy(authors(workspace, 'Tolone'))
    proposal['assessment']['domains'][0]['judgement'] = 'Low'
    proposal.update(judgement='Some concerns', status='proposed',
                    proposed_by=SOFTWARE, decided_by=None, reason='Fixture proposal; no model produced it.')
    software = dict(proposal, status='accepted', decided_by=SOFTWARE)
    post(client, key, 'software-decides', last, software, status=400)
    last = proposed = post(client, key, 'proposal', last, proposal)
    found = by_study(read(client, key))['S4']['assessments'][0]
    assert found['current'][0]['decided_by']['role'] == 'review author'
    [shown] = found['proposals']
    assert shown['standing'] == assessments.PROPOSED == 'proposed, not checked'
    assert shown['counts_as_review_assessment'] is False and read(client, key)['counts']['proposals_not_checked'] == 1
    checklist = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    assert checklist['11']['elements'][7]['passages'][0]['text'].startswith(
        'Software proposed 1 assessments (software Fixture proposer (fixture-1, prompt tests/test_assessments.py))')
    decided = dict(proposal, status='accepted', decided_by=PERSON, reason='Checked against Supplementary Table S2.')
    last = post(client, key, 'decided', last, decided, replaces=proposed)
    found = by_study(read(client, key))['S4']['assessments'][0]
    assert not found['proposals'] and found['current'][-1]['decided_by'] == PERSON
    assert found['current'][-1]['proposed_by'] == SOFTWARE and found['current'][-1]['counts_as_review_assessment']
    assert found['current'][-1]['standing'] == ('decided by A. Reviewer, reviewer (self-declared) after a proposal by '
                                                'software Fixture proposer (fixture-1, prompt tests/test_assessments.py), '
                                                'not checked by a second person')
    checklist = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    assert checklist['11']['elements'][7]['passages'][0]['text'] == (
        'Software proposed 1 assessments (software Fixture proposer (fixture-1, prompt tests/test_assessments.py)): '
        '1 decided by a person, 0 still proposed, not checked. A proposal counts only once a person decides it.')
    checked = dict(decided, checked_by=CHECKER, reason='A second reviewer checked the decision.')
    post(client, key, 'checked', last, checked, replaces=last)
    found = by_study(read(client, key))['S4']['assessments'][0]
    assert found['current'][-1]['standing'].endswith('checked by B. Checker, reviewer (self-declared)')
    assert [e['entry_id'] for e in found['earlier']][-1] == last


def test_a_disputed_assessment_shows_both_judgements_until_a_resolution_names_them(tmp_path, review_client):
    client, registry, _, _ = review_client
    workspace, key, last, _ = saved(tmp_path, client, registry)
    first = next(e['entry_id'] for e in by_study(read(client, key))['S3']['assessments'][0]['current'])
    second = copy.deepcopy(authors(workspace, 'Sirvan'))
    second['assessment']['domains'][4]['judgement'] = 'High'
    second['assessment']['overall']['judgement'] = second['judgement'] = 'High'
    second.update(decided_by=PERSON, reason='Independent second assessment.')
    last = other = post(client, key, 'second', last, second)
    found = by_study(read(client, key))['S3']['assessments'][0]
    assert found['disputed'] and found['dispute'] == 'The current assessments disagree. No resolution was recorded.'
    assert {e['overall']['judgement']['text'] for e in found['current']} == {'Some concerns', 'High'}
    checklist = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    assert checklist['11']['elements'][5]['status'] == 'partial'
    resolved = copy.deepcopy(authors(workspace, 'Sirvan'))
    resolved['assessment']['resolution'] = {'resolves': [first, other], 'how': 'A third reviewer reread the protocol.'}
    resolved.update(decided_by=CHECKER, reason='Resolved by a third reviewer.')
    post(client, key, 'resolution', last, resolved)
    found = by_study(read(client, key))['S3']['assessments'][0]
    assert not found['disputed'] and len(found['current']) == 1
    assert found['resolutions'][0]['resolution']['how'] == 'A third reviewer reread the protocol.'
    assert {e['entry_id'] for e in found['earlier']} == {first, other}


def test_changing_a_claims_uncertainty_grade_leaves_the_assessments_intact(tmp_path):
    workspace = tmp_path / 'review'
    workspace.mkdir()
    fixture.build(workspace)
    fixture.record(workspace)
    from canary import review_history
    graph, entries = research_bundle(workspace)['answer'], review_history.edition(workspace)['entries']
    before = assessments.review(graph, entries)
    regraded = copy.deepcopy(graph)
    regraded['claims'][0]['uncertainty'] = {'class': 'high', 'score': 3, 'rationale': 'The auditor changed the grade.'}
    assert assessments.review(regraded, entries) == before
    assert all(s['assessed'] for s in before['studies'])


def entry(identifier: str, decision: dict, replaces: str | None = None) -> dict:
    return {'id': identifier, 'recorded_at': '2026-12-05T12:00:00+00:00', 'replaces': replaces,
            'subject_id': decision['subject_id'], 'decision': decision}


def synthetic_decision(study: str = 'S1', result: str = 'R1', edition: str | None = 'a', judgement: str = 'Low',
                       decided_by: dict = PERSON) -> dict:
    domain = {'id': 'D1', 'name': 'Bias arising from the randomization process', 'questions': [],
              'judgement': judgement, 'reasons': [], 'evidence': []}
    return {'subject': 'Synthetic', 'subject_id': f'bias:{study}/result:{result}', 'judgement': judgement,
            'status': 'accepted', 'reason': 'Synthetic.', 'evidence': ['Synthetic'], 'proposed_by': None,
            'decided_by': decided_by, 'checked_by': None,
            'assessment': {'method': {'name': 'Synthetic tool', 'version': '1', 'reference': None}, 'level': 'result',
                           'study_id': study, 'result': {'study_result_id': result, 'outcome': 'Pain', 'description': None},
                           'outcomes': ['Pain'], 'effect': None, 'domains': [domain],
                           'overall': {'judgement': judgement, 'rule': {'name': 'Worst domain', 'version': '1'},
                                       'reasons': []},
                           'method_changes': [], 'evidence': [{'source': 'study', 'document': 'Synthetic trial',
                                                               'location': 'Methods', 'text': None}],
                           'resolution': None, 'basis': {'study_table_edition': edition}}}


def test_a_changed_input_or_assessment_is_flagged_for_another_look_and_nothing_changes_silently():
    graph = {'studies': [{'id': 'S1', 'citation': 'Synthetic 2020', 'reports': []}],
             'study_results': [{'id': 'R1', 'study_id': 'S1'}],
             'claims': [{'id': 'C1', 'study_result_ids': ['R1']}], 'syntheses': [{'id': 'Y1', 'study_result_ids': ['R1']}],
             'study_table_editions': [{'number': 1, 'sha256': 'a', 'changes': []},
                                      {'number': 2, 'sha256': 'b', 'changes': [{'study_result_id': 'R1', 'fields': ['value']}]}]}
    for decision in (synthetic_decision(), synthetic_decision(judgement='High')):
        assessments.validate(decision)
    first = synthetic_decision()
    found = assessments.review(graph, [entry('e1', first)])
    [subject] = found['studies'][0]['assessments']
    assert subject['look_again'] == ['Study table edition 2 changed result R1 (value).']
    assert found['flags'][0]['target'] == {'kind': 'assessment', 'id': 'bias:S1/result:R1'}
    assert subject['current'][0]['domains'][0]['judgement']['text'] == 'Low'
    changed = assessments.review(graph, [entry('e1', first), entry('e2', synthetic_decision(edition='b', judgement='High'), 'e1')])
    [subject] = changed['studies'][0]['assessments']
    assert subject['look_again'] == [] and subject['dependents_to_recheck'] == [{'kind': 'claim', 'id': 'C1'},
                                                                                 {'kind': 'synthesis', 'id': 'Y1'}]
    assert [f['target'] for f in changed['flags']] == [{'kind': 'claim', 'id': 'C1'}, {'kind': 'synthesis', 'id': 'Y1'}]
    unpinned = assessments.review(graph, [entry('e1', synthetic_decision(edition=None))])
    assert unpinned['studies'][0]['assessments'][0]['look_again'] == [
        'This assessment names no study table edition, so later changes to its study cannot be checked.']


@pytest.mark.parametrize('change, message', [
    (lambda d: d.pop('assessment'), 'must carry its assessment'),
    (lambda d: d['assessment'].update(study_id='S2'), 'different study'),
    (lambda d: d.update(judgement='High'), "decision judgement must be the assessment's judgement"),
    (lambda d: d.update(subject_id='bias:S1/result:R9'), 'different result'),
    (lambda d: d.update(subject_id='bias:S1/result:R1/domain:D1'), 'that one domain and no overall'),
    (lambda d: d.update(subject_id='bias:'), 'A bias subject is'),
    (lambda d: d['assessment'].update(level='study'), 'names its result, and only it does'),
    (lambda d: d['assessment']['domains'].append(d['assessment']['domains'][0]), 'assessed once'),
    (lambda d: d['assessment'].update(evidence=[]), r'Invalid assessment at \$\.evidence'),
    (lambda d: d.update(decided_by=SOFTWARE), 'Software may only propose'),
    (lambda d: d.update(subject_id='bias:S1'), 'a study-level one names no result'),
])
def test_an_assessment_that_does_not_match_its_subject_or_deciders_is_refused(change, message):
    from canary import review_decisions
    decision = synthetic_decision()
    change(decision)
    with pytest.raises(ValueError, match=message):
        review_decisions.validate(decision)


def test_a_domain_subject_records_one_domain_without_an_overall_judgement():
    decision = synthetic_decision()
    decision['subject_id'] = 'bias:S1/result:R1/domain:D1'
    decision['assessment']['overall'] = None
    assessments.validate(decision)
    view = assessments.review({'studies': [{'id': 'S1', 'reports': []}]}, [entry('e1', decision)])
    assert view['studies'][0]['assessments'][0]['current'][0]['overall'] is None


@pytest.mark.parametrize('domain, answers, expected', [
    ('D1', {'1.1': 'PY', '1.2': 'PY', '1.3': 'N'}, 'Low'),
    ('D1', {'1.1': 'PY', '1.2': 'NI', '1.3': 'N'}, 'Some concerns'),
    ('D1', {'1.1': 'Y', '1.2': 'N', '1.3': 'N'}, 'High'),
    ('D2', {'2.1': 'Y/PY', '2.2': 'Y/PY', '2.3': 'N', '2.4': 'NA', '2.5': 'NA', '2.6': 'Y', '2.7': 'NA'}, 'Low'),
    ('D2', {'2.1': 'Y', '2.2': 'Y', '2.3': 'Y', '2.4': 'Y', '2.5': 'N', '2.6': 'Y', '2.7': 'NA'}, 'High'),
    ('D3', {'3.1': 'PN', '3.2': 'PY', '3.3': 'PY', '3.4': 'PN'}, 'Low'),
    ('D3', {'3.1': 'N', '3.2': 'N/PN', '3.3': 'Y', '3.4': 'Y/PY'}, 'High'),
    ('D3', {'3.1': 'N', '3.2': 'N', '3.3': 'Y', '3.4': 'N'}, 'Some concerns'),
    ('D4', {'4.1': 'N', '4.2': 'N', '4.3': 'Y/NI', '4.4': 'N', '4.5': 'N'}, 'Low'),
    ('D4', {'4.1': 'N', '4.2': 'NI', '4.3': 'N', '4.4': 'NA', '4.5': 'NA'}, 'Some concerns'),
    ('D5', {'5.1': 'NI', '5.2': 'PN', '5.3': 'PN'}, 'Some concerns'),
    ('D5', {'5.1': 'Y', '5.2': 'N', '5.3': 'N'}, 'Low'),
    ('D3', {'3.1': 'N', '3.2': 'N', '3.3': 'Y', '3.4': 'Y/PN'}, None),
    ('D1', {'1.1': 'maybe', '1.2': 'Y', '1.3': 'N'}, None),
])
def test_the_rob2_algorithm_follows_the_recorded_answers(domain, answers, expected):
    assert assessments.rob2_domain(domain, answers) == expected


def test_the_algorithm_is_not_applied_to_other_tools_or_to_adherence():
    decision = synthetic_decision()
    assert assessments.algorithm(decision['assessment'])['applies'] is False
    rob2 = dict(decision['assessment'], method={'name': 'RoB 2', 'version': '2019', 'reference': None},
                effect='adhering to intervention')
    assert assessments.algorithm(rob2)['applies'] is False
    for effect in (None, 'per protocol', 'adhering to the assigned intervention'):
        assert assessments.algorithm(dict(rob2, effect=effect))['applies'] is False
    assert assessments.algorithm(dict(rob2, effect='assignment to intervention'))['applies'] is True
    assert assessments.rob2_overall(['Low', 'Some concerns', 'Low', 'Low', 'High']) == 'High'
    assert assessments.rob2_overall(['Low'] * 5) == 'Low'


def test_the_synthetic_study_passage_and_the_unheld_status_reach_the_dashboard(tmp_path):
    shape = json.loads((Path(__file__).parent / 'fixtures/synthetic-assessment.json').read_text(encoding='utf-8'))
    source = shape['assessment']
    decision = synthetic_decision(result='R1', edition=None)
    decision['assessment']['method'] = {'name': 'RoB 2', 'version': '2019', 'reference': None}
    decision['assessment']['domains'] = [{
        'id': d['domain'], 'name': d['name'], 'judgement': d['judgement']['text'],
        'questions': [{'id': q['question'], 'text': q['text'], 'answer': q['answer']['text'], 'evidence': []}
                      for q in d['signalling']],
        'reasons': [{'source': r['source'], 'text': r['text'], 'location': r['location']} for r in d['reasons']],
        'evidence': []} for d in source['domains']]
    decision['assessment']['overall']['judgement'] = decision['judgement'] = source['overall']['judgement']['text']
    assessments.validate(decision)
    graph = {'studies': [{'id': 'S1', 'citation': 'Synthetic trial', 'reports': [{'reference_id': 'W9', 'status': 'confirmed'}],
                         'document_versions': [{'reference_id': 'W9', 'text_sha256': None}]}],
             'binding_issues': [{'kind': 'missing_study_report', 'section': 'studies', 'study_id': 'S1', 'reference_id': 'W9'}]}
    ledger = {'unheld': [{'id': 'W9', 'reason': 'closed access', 'looked': [{'where': 'Europe PMC', 'when': '2026-12-05'}],
                          'decided_by': 'A. Reviewer, reviewer (self-declared)'}]}
    view = assessments.review(graph, [entry('e1', decision)], ledger)
    [d1] = [d for d in view['studies'][0]['assessments'][0]['current'][0]['domains'] if d['id'] == 'D1']
    assert d1['reason_given'] and [r['source'] for r in d1['reasons']] == ['study', 'review']
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(view) + r''';
const html=studyTableHtml(graph);
assert.match(html,/W9 · kind not recorded · <strong>No text held by Canary<\/strong>/);
assert.match(html,/closed access\. Canary looked at Europe PMC on 2026-12-05/);
assert.doesNotMatch(html,/role="alert">Report W9 is not a committed source/);
assert.match(html,/Participants were allocated by a computer-generated sequence[^<]*<span class="hint">Synthetic trial, Methods, &quot;Randomization&quot; · from the study/);
assert.doesNotMatch(html,/Look again/);
assert.doesNotMatch(html,/Read from W9/);
assert.match(html,/data-qa="no-reason">No reason given by the assessor/);
assert.match(html,/risk of bias high/);
assert.match(html,/auditor’s uncertainty grade/);
''')


def test_a_malformed_or_strayed_assessment_is_listed_and_the_rest_still_read(tmp_path):
    good = entry('e1', synthetic_decision())
    broken = entry('e2', dict(synthetic_decision(study='S2', result='R2'), assessment={'method': 'RoB 2'}))
    stray = entry('e3', synthetic_decision(study='S9', result='R9', edition=None))
    graph = {'studies': [{'id': 'S1', 'reports': []}, {'id': 'S2', 'reports': []}]}
    view = assessments.review(graph, [good, broken, stray])
    assert view['studies'][0]['assessed'] and not view['studies'][1]['assessed']
    assert [u['entry_id'] for u in view['unreadable']] == ['e2'] and 'Invalid' in view['unreadable'][0]['problem']
    assert [a['study_id'] for a in view['unattached']] == ['S9']
    html = '\n'.join(assessments.html(view))
    assert 'Assessment of S9, a study not in the study table' in html and 'Entry e2 (bias:S2/result:R2) could not be read' in html
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(view) + r''';
const html=studyTableHtml(graph);
assert.match(html,/Assessments of studies not in the table \(1\)/);
assert.match(html,/Assessments that could not be read \(1\)<\/p><ul><li>Entry e2 · bias:S2\/result:R2/);
''')


def test_a_bias_correction_names_its_subject_and_a_check_flags_nothing_downstream():
    from canary import review_decisions
    correction = synthetic_decision()
    del correction['subject_id']
    correction['subject'] = 'Synthetic trial · pain'
    with pytest.raises(ValueError, match='names its subject in subject_id, a correction included'):
        review_decisions.validate(correction)
    graph = {'studies': [{'id': 'S1', 'reports': []}], 'study_results': [{'id': 'R1', 'study_id': 'S1'}],
             'claims': [{'id': 'C1', 'study_result_ids': ['R1']}]}
    checked = dict(synthetic_decision(edition=None), checked_by=CHECKER)
    view = assessments.review(graph, [entry('e1', synthetic_decision(edition=None)), entry('e2', checked, 'e1')])
    assert view['flags'] == [] and view['studies'][0]['assessments'][0]['dependents_to_recheck'] == []


def test_a_missing_overall_reason_leaves_the_justification_element_partial():
    decision = synthetic_decision()
    decision['assessment']['domains'][0]['reasons'] = [{'source': 'assessor', 'text': 'Sealed envelopes.', 'location': 'Methods'}]
    view = assessments.review({'studies': [{'id': 'S1', 'reports': []}]}, [entry('e1', decision)])
    assert assessments.checklist_answers(view)['18:2'][0] == 'partial'
    decision['assessment']['overall']['reasons'] = [{'source': 'assessor', 'text': 'Only domain.', 'location': 'Methods'}]
    view = assessments.review({'studies': [{'id': 'S1', 'reports': []}]}, [entry('e1', decision)])
    assert assessments.checklist_answers(view)['18:2'][0] == 'complete'


def test_the_algorithm_reads_only_the_domains_own_questions_and_stops_at_a_second_outcome():
    extra = {f'9.{n}': 'Y/PY/PN' for n in range(40)}
    assert assessments.rob2_domain('D1', {'1.1': 'Y', '1.2': 'Y', '1.3': 'N', **extra}) == 'Low'
    assert assessments.rob2_domain('D2', {f'2.{n}': 'Y/PY/PN/N/NI' for n in range(1, 8)}) is None
    assert assessments.rob2_domain('D1', {'1.1': 'Y', '1.2': 'maybe', '1.3': 'N'}) is None


def test_the_published_decision_schema_carries_the_bias_rules():
    import jsonschema
    from canary import review_decisions
    check = jsonschema.Draft202012Validator(review_decisions.schema())
    assert '(?P' not in json.dumps(review_decisions.schema())
    decision = synthetic_decision()
    assert check.is_valid(decision)
    assert not check.is_valid({k: v for k, v in decision.items() if k != 'assessment'})
    assert not check.is_valid(dict(decision, subject_id='screening:W1'))
    assert not check.is_valid({k: v for k, v in decision.items() if k != 'subject_id'} | {'subject': 'bias:S1'})
    assert not check.is_valid(dict(decision, subject_id='bias:S1/x'))


def test_a_report_counts_as_read_from_a_kept_text_or_its_anchored_passages_and_otherwise_stays_unknown():
    graph = {'studies': [{'id': 'S1', 'reports': [{'reference_id': 'W1'}, {'reference_id': 'W2'}]},
                         {'id': 'S2', 'reports': [{'reference_id': 'W3'}]}],
             'references': [{'id': 'W1', 'paper': {'extra': {'local_file': 'papers/W1.pdf'}}},
                            {'id': 'W2', 'paper': {'extra': {}}, 'source_retention': 'excerpts_only'},
                            {'id': 'W3', 'paper': {'extra': {}}, 'source_retention': 'excerpts_only'}],
             'passages': [{'id': 'P1', 'source_id': 'W2', 'anchored': True}, {'id': 'P2', 'source_id': 'W3', 'anchored': False}]}
    view = assessments.review(graph, [])
    first, second = view['studies']
    assert [(r['reference_id'], r['held'], r.get('retained')) for r in first['reports']] == [
        ('W1', True, 'full_text'), ('W2', True, 'excerpts_only')]
    assert first['canary_reading'] == 'available' and first['canary_reading_note'] is None
    assert [(r['held'], r['read_by']) for r in second['reports']] == [(None, None)]
    assert second['canary_reading'] == 'unknown'
    assert second['canary_reading_note'] == "Nothing records Canary reading a text of this study's reports."


def test_a_disagreement_on_one_domain_is_a_dispute_and_flags_what_depends_on_it():
    graph = {'studies': [{'id': 'S1', 'reports': []}], 'study_results': [{'id': 'R1', 'study_id': 'S1'}],
             'claims': [{'id': 'C1', 'study_result_ids': ['R1']}]}
    other = synthetic_decision(edition=None)
    other['assessment']['domains'].append(dict(other['assessment']['domains'][0], id='D2', judgement='High'))
    view = assessments.review(graph, [entry('e1', synthetic_decision(edition=None)), entry('e2', other)])
    [subject] = view['studies'][0]['assessments']
    assert subject['disputed'] and subject['dependents_to_recheck'] == [{'kind': 'claim', 'id': 'C1'}]
    assert 'disagreeing current decisions' in view['flags'][0]['reason']


def test_a_correction_of_answers_or_evidence_flags_dependents_and_a_check_does_not():
    graph = {'studies': [{'id': 'S1', 'reports': []}], 'study_results': [{'id': 'R1', 'study_id': 'S1'}],
             'claims': [{'id': 'C1', 'study_result_ids': ['R1']}]}
    corrected = synthetic_decision(edition=None)
    corrected['assessment']['evidence'][0]['location'] = 'Results, table 2'
    view = assessments.review(graph, [entry('e1', synthetic_decision(edition=None)), entry('e2', corrected, 'e1')])
    assert view['studies'][0]['assessments'][0]['dependents_to_recheck'] == [{'kind': 'claim', 'id': 'C1'}]
    graph['study_table_editions'] = [{'number': 1, 'sha256': 'a', 'changes': []}, {'number': 2, 'sha256': 'b', 'changes': []}]
    rechecked = dict(synthetic_decision(edition='b'), checked_by=CHECKER)
    view = assessments.review(graph, [entry('e1', synthetic_decision(edition='a')), entry('e2', rechecked, 'e1')])
    assert view['flags'] == []


def test_a_result_level_assessment_is_bound_to_its_own_result(tmp_path):
    graph = {'studies': [{'id': 'S1', 'reports': []}, {'id': 'S2', 'reports': []}],
             'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome': 'Pain'}, {'id': 'R3', 'study_id': 'S1', 'outcome': 'Sleep'},
                               {'id': 'R2', 'study_id': 'S2', 'outcome': 'Pain'}],
             'claims': [{'id': 'C1', 'study_result_ids': ['R1']}, {'id': 'C3', 'study_result_ids': ['R3']},
                        {'id': 'C2', 'study_result_ids': ['R2']}],
             'syntheses': [{'id': 'Y1', 'study_ids': ['S1'], 'study_result_ids': ['R3']}],
             'study_table_editions': [{'number': 1, 'sha256': 'a', 'changes': [], 'results': {'R1': {'study_id': 'S1'}}},
                                      {'number': 2, 'sha256': 'b', 'results': {},
                                       'changes': [{'study_result_id': 'R4', 'removed': True, 'fields': []}]}]}
    first, changed = synthetic_decision(edition=None), synthetic_decision(edition=None, judgement='High')
    view = assessments.review(graph, [entry('e1', first), entry('e2', changed, 'e1')])
    assert [f['target'] for f in view['flags'] if f['target']['kind'] != 'assessment'] == [{'kind': 'claim', 'id': 'C1'}]
    stray = synthetic_decision(result='R2', edition=None)
    view = assessments.review(graph, [entry('e1', stray), entry('e2', synthetic_decision(result='R2', edition=None,
                                                                                        judgement='High'), 'e1')])
    [subject] = view['studies'][0]['assessments']
    assert subject['binding'] == [{'kind': 'other_study', 'text': 'The assessment names result R2, which the study table '
                                   'gives to study S2, not S1. Changes to that result are not checked against this assessment.'}]
    assert [f for f in view['flags'] if f['target']['kind'] != 'assessment'] == [] and len(subject['earlier']) == 1
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(view) + r''';
assert.match(studyTableHtml(graph),/role="alert">The assessment names result R2, which the study table gives to study S2/);
''')
    by_outcome = synthetic_decision(result='pain', edition='a')
    by_outcome['assessment']['result']['study_result_id'] = None
    graph['study_table_editions'][0]['results']['R4'] = {'study_id': 'S1', 'outcome': 'Pain'}
    view = assessments.review(graph, [entry('e1', by_outcome)])
    [subject] = view['studies'][0]['assessments']
    assert subject['binding'] == [{'kind': 'several_results', 'text': 'The outcome Pain matches 2 results of study S1 '
                                   '(R1, R4); a change to any of them is checked against this assessment.'}]
    assert subject['look_again'] == ['Study table edition 2 changed result R4 (its record).']
    by_outcome['assessment']['result']['outcome'] = 'Nausea'
    by_outcome['subject_id'] = 'bias:S1/result:nausea'
    [subject] = assessments.review(graph, [entry('e1', by_outcome)])['studies'][0]['assessments']
    assert subject['binding'][0]['kind'] == 'no_result'
    assert subject['binding'][0]['text'].startswith('No result of study S1 in the study table has the outcome Nausea')


def test_both_renderers_show_proposer_evidence_answers_and_notices(tmp_path):
    proposal = synthetic_decision(edition=None)
    proposal.update(status='proposed', proposed_by=SOFTWARE, decided_by=None)
    domain = proposal['assessment']['domains'][0]
    domain['evidence'] = [{'source': 'study', 'document': 'Synthetic trial', 'location': 'Table 1', 'text': None}]
    domain['questions'] = [{'id': '1.1', 'text': 'Was the allocation sequence random?', 'answer': 'Y',
                            'evidence': [{'source': 'study', 'document': 'Synthetic trial', 'location': 'Methods, para 2',
                                          'text': None}]}]
    graph = {'studies': [{'id': 'S1', 'reports': [{'reference_id': 'W9'}]}]}
    ledger = {'unheld': [{'id': 'W9', 'reason': 'closed access', 'looked': [], 'attempted_at': '2026-12-01T10:00:00Z'}]}
    disputed = [entry('e2', synthetic_decision(study='S9', result='R9', edition=None)),
                entry('e3', synthetic_decision(study='S9', result='R9', edition=None, judgement='High'))]
    view = assessments.review(graph, [entry('e1', proposal), *disputed], ledger)
    html = '\n'.join(assessments.html(view))
    for text in ('Proposed by software Fixture proposer (fixture-1, prompt', 'Synthetic trial, Table 1',
                 '1.1 Was the allocation sequence random?: Y (Synthetic trial, Methods, para 2)',
                 'Canary tried to retrieve it on 2026-12-01T10:00:00Z', 'Affects Pain.'):
        assert text in html
    stray = html.split('Assessment of S9, a study not in the study table')[1]
    assert 'The current assessments disagree. No resolution was recorded.' in stray
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(view) + r''';
const html=studyTableHtml(graph);
assert.match(html,/data-qa="proposer">Proposed by software Fixture proposer/);
assert.match(html,/<span class=\"assessment-evidence-label\">Evidence<\/span>Synthetic trial, Table 1<\/p>/);
assert.match(html,/Methods, para 2/);
assert.match(html,/Canary tried to retrieve it on 2026-12-01T10:00:00Z/);
assert.match(html,/The current assessments disagree/);
''')


def test_only_standing_resolutions_settle_a_dispute_and_a_replaced_proposal_closes():
    graph = {'studies': [{'id': 'S1', 'reports': []}]}
    low, high = synthetic_decision(edition=None), synthetic_decision(edition=None, judgement='High')
    resolution = synthetic_decision(edition=None)
    resolution['assessment']['resolution'] = {'resolves': ['e1', 'e2'], 'how': 'Consensus meeting.'}
    rejected = dict(resolution, status='rejected')
    [subject] = assessments.review(graph, [entry('e1', low), entry('e2', high), entry('e3', rejected)])['studies'][0]['assessments']
    assert subject['disputed'] and subject['resolutions'] == [] and len(subject['current']) == 2
    corrected = dict(resolution, judgement='High')
    corrected['assessment'] = dict(resolution['assessment'], overall=dict(resolution['assessment']['overall'], judgement='High'))
    entries = [entry('e1', low), entry('e2', high), entry('e3', resolution), entry('e4', corrected, 'e3')]
    [subject] = assessments.review(graph, entries)['studies'][0]['assessments']
    assert [e['entry_id'] for e in subject['current']] == ['e4'] and [e['entry_id'] for e in subject['resolutions']] == ['e4']
    proposal = dict(synthetic_decision(edition=None), status='proposed', proposed_by=SOFTWARE, decided_by=None)
    view = assessments.review(graph, [entry('p1', proposal), entry('p2', proposal, 'p1')])
    assert [e['entry_id'] for e in view['studies'][0]['assessments'][0]['proposals']] == ['p2']
    assert view['counts']['proposals_not_checked'] == 1


def test_only_a_different_person_checking_in_a_later_entry_counts_as_a_second_check():
    graph = {'studies': [{'id': 'S1', 'reports': []}]}
    self_checked = dict(synthetic_decision(edition=None), checked_by=dict(PERSON))
    at_once = dict(synthetic_decision(edition=None), checked_by=CHECKER)
    for entries, counted in (([entry('e1', synthetic_decision(edition=None)), entry('e2', self_checked, 'e1')], False),
                             ([entry('e1', at_once)], False),
                             ([entry('e1', synthetic_decision(edition=None)), entry('e2', at_once, 'e1')], True)):
        view = assessments.review(graph, entries)
        [current] = view['studies'][0]['assessments'][0]['current']
        assert current['second_person_check'] is counted
        assert ('checked by B. Checker' in current['standing']) is (counted or current['checked_by'] == CHECKER)
        assert ("not counted as a second person's check" in current['standing']) is not counted
        assert ("1 of 1 assessments were checked" in assessments.checklist_answers(view)['11:6'][1][0]['text']) is counted


def test_a_result_moved_to_another_study_after_the_assessment_is_flagged():
    graph = {'studies': [{'id': 'S1', 'reports': []}, {'id': 'S2', 'reports': []}],
             'study_results': [{'id': 'R1', 'study_id': 'S2', 'outcome': 'Pain'}],
             'study_table_editions': [{'number': 1, 'sha256': 'a', 'changes': [], 'results': {'R1': {'study_id': 'S1'}}},
                                      {'number': 2, 'sha256': 'b', 'results': {'R1': {'study_id': 'S2'}},
                                       'changes': [{'study_result_id': 'R1', 'fields': ['study_id']}]}]}
    [subject] = assessments.review(graph, [entry('e1', synthetic_decision(edition='a'))])['studies'][0]['assessments']
    assert subject['binding'] == [] and subject['look_again'] == ['Study table edition 2 changed result R1 (study_id).']


def test_both_renderers_name_the_overall_rule_version_and_the_report_keeps_earlier_entries(tmp_path):
    graph = {'studies': [{'id': 'S1', 'reports': []}]}
    view = assessments.review(graph, [entry('e1', synthetic_decision(edition=None)),
                                      entry('e2', synthetic_decision(edition=None, judgement='High'), 'e1')])
    html = '\n'.join(assessments.html(view))
    assert 'Overall · Worst domain (version 1)' in html
    assert '<details><summary>Earlier entries for bias:S1/result:R1 (1)</summary>' in html
    assert html.count('Entry e1, recorded') == 1
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(view) + r''';
assert.match(studyTableHtml(graph),/<div class=\"assessment-part assessment-overall\"><div class=\"assessment-part-head\"><span class=\"assessment-part-name\">Overall · Worst domain \(version 1\)<\/span>/);
assert.match(studyTableHtml(graph),/data-judgement="">High</);
assert.doesNotMatch(studyTableHtml(graph),/data-judgement="high"/);
S.assessments.k=JSON.parse(JSON.stringify(S.assessments.k).replaceAll('"Synthetic tool"','"RoB 2"'));
assert.match(studyTableHtml(graph),/data-judgement="high">High</);
S.assessments.k=JSON.parse(JSON.stringify(S.assessments.k).replaceAll('"RoB 2"','"RoB-2"'));
assert.match(studyTableHtml(graph),/data-judgement="high">High</);
S.assessments.k=JSON.parse(JSON.stringify(S.assessments.k).replaceAll('"RoB-2"','"RoB2"'));
assert.match(studyTableHtml(graph),/data-judgement="">High</);
''')


def test_labels_keep_letters_from_any_script():
    from canary.evaluation import normalised_label
    assert normalised_label('Éclair') == 'éclair' != normalised_label('clair')
    assert normalised_label('痛み (ITT)') == '痛み_itt'
    assert normalised_label('H. pylori eradication (ITT)') == 'h_pylori_eradication_itt'


def test_a_checked_proposal_is_not_a_second_check_and_software_cannot_decide_in_the_schema():
    import jsonschema
    from canary import review_decisions
    proposal = dict(synthetic_decision(edition=None), status='proposed', proposed_by=SOFTWARE, decided_by=None,
                    checked_by=CHECKER)
    view = assessments.review({'studies': [{'id': 'S1', 'reports': []}]}, [entry('p1', proposal), entry('p2', proposal, 'p1')])
    [open_proposal] = view['studies'][0]['assessments'][0]['proposals']
    assert open_proposal['second_person_check'] is False and open_proposal['standing'] == 'proposed, not checked'
    check = jsonschema.Draft202012Validator(review_decisions.schema())
    assert not check.is_valid(dict(synthetic_decision(), decided_by=SOFTWARE))


def test_a_whole_study_assessment_is_flagged_when_one_of_its_results_changes():
    decision = synthetic_decision(edition='a')
    decision['subject_id'] = 'bias:S1'
    decision['assessment'].update(level='study', result=None)
    graph = {'studies': [{'id': 'S1', 'reports': []}],
             'study_table_editions': [{'number': 1, 'sha256': 'a', 'changes': []},
                                      {'number': 2, 'sha256': 'b', 'changes': [
                                          {'study_result_id': 'R7', 'added': True, 'fields': [], 'before': None,
                                           'after': {'study_id': 'S1'}},
                                          {'study_result_id': 'R8', 'fields': ['value'], 'before': {'study_id': 'S2'},
                                           'after': {'study_id': 'S2'}}]}]}
    [subject] = assessments.review(graph, [entry('e1', decision)])['studies'][0]['assessments']
    assert subject['look_again'] == ['Study table edition 2 changed result R7 (its record).']


def test_the_abstract_counts_each_result_once_and_names_open_disagreements():
    graph = {'studies': [{'id': 'S1', 'reports': []}, {'id': 'S2', 'reports': []}]}
    view = assessments.review(graph, [entry('e1', synthetic_decision(edition=None)),
                                      entry('e2', synthetic_decision(edition=None, judgement='High')),
                                      entry('e3', synthetic_decision(study='S2', result='R2', edition=None))])
    text = assessments.checklist_answers(view)['abstract-9:1'][1][0]['text']
    assert 'overall: 1 low of 1 assessed results.' in text
    assert '1 result has disagreeing assessments with no recorded resolution (bias:S1/result:R1).' in text


def test_reasons_name_their_source_and_headings_tell_results_apart(tmp_path):
    decision = synthetic_decision(edition=None)
    decision['assessment']['result']['description'] = 'at 12 weeks'
    decision['assessment']['domains'][0]['reasons'] = [{'source': 'assessor', 'text': 'Sealed envelopes.', 'location': 'Methods'}]
    graph = {'studies': [{'id': 'S1', 'reports': []}]}
    view = assessments.review(graph, [entry('e1', decision)])
    html = '\n'.join(assessments.html(view))
    assert 'Sealed envelopes. (Methods; from the assessor)' in html and 'Pain · result R1 · at 12 weeks' in html
    run_dashboard(tmp_path, graph, 'S.selected="k";S.assessments.k=' + json.dumps(view) + r''';
const html=studyTableHtml(graph);
assert.match(html,/Methods · from the assessor/);
assert.match(html,/Pain · result R1 · at 12 weeks/);
''')


def test_an_outcome_recorded_as_a_protocol_outcome_still_binds_its_assessment():
    decision = synthetic_decision(result='pain', edition=None)
    decision['assessment']['result']['study_result_id'] = None
    graph = {'studies': [{'id': 'S1', 'reports': []}],
             'study_results': [{'id': 'R1', 'study_id': 'S1', 'outcome': {'id': 'O1', 'protocol_version': 'V1', 'name': 'Pain'}}]}
    [subject] = assessments.review(graph, [entry('e1', decision)])['studies'][0]['assessments']
    assert subject['binding'] == []
