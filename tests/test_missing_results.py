import json

import httpx
import jsonschema
import pytest

from canary import api_contract, bundle_connectors, certainty, cli, command_client, mcp_server, missing_results, review_decisions
from test_assessments import CHECKER, PERSON, SOFTWARE, entry, saved
from test_certainty import graph, rating
from test_coverage_evidence_ui import run_dashboard
import test_review_decisions_api

review_client = test_review_decisions_api.review_client
PROTOCOL = {'id': 'P1', 'kind': 'registration', 'document': 'NCT00000001', 'location': 'Outcome measures', 'accessible': True}
REPORT = {'id': 'A1', 'kind': 'report', 'document': 'Lee 2021', 'location': 'Results', 'accessible': True}


def study(study_id: str, status: str, **changes) -> dict:
    value = {'study_id': study_id, 'status': status, 'records': [], 'planned': [], 'reported': [], 'omitted': [],
             'explanation': None}
    value.update(changes)
    return value


def omitted() -> dict:
    return study('S1', 'outcome_omitted', records=[PROTOCOL, REPORT],
                 planned=[{'outcome': 'Pain', 'record': 'P1'}, {'outcome': 'Sleep quality', 'record': 'P1'}],
                 reported=[{'outcome': 'Pain', 'record': 'A1', 'value': 'MD -1.2 (95% CI -2.0 to -0.4)'}],
                 omitted=['Sleep quality'], explanation='The authors say sleep diaries were incomplete.')


def gap(synthesis: str = 'Y1', studies: list | None = None, judgement: str = 'Some concerns', decided_by: dict = PERSON,
        edition: str | None = None) -> dict:
    return {'subject': 'Missing results · Pain', 'subject_id': f'missing:{synthesis}', 'judgement': judgement,
            'status': 'accepted', 'reason': 'Synthetic.', 'evidence': ['Synthetic'], 'proposed_by': None,
            'decided_by': decided_by, 'checked_by': None,
            'missing_results': {
                'method': {'name': 'ROB-ME', 'version': '2023', 'reference': None}, 'synthesis_id': synthesis,
                'outcome': 'Pain', 'formal_assessment': True,
                'judgement': {'text': judgement, 'reasons': [{'source': 'assessor', 'text': 'One trial left out an outcome.',
                                                              'location': 'Table 3'}]},
                'answers': [{'id': '1', 'text': 'Were all planned results available?', 'answer': 'No', 'evidence': []}],
                'studies': [omitted(), study('S2', 'reported', records=[REPORT | {'id': 'A2', 'document': 'Kim 2020'}],
                                             reported=[{'outcome': 'Pain', 'record': 'A2', 'value': None}])]
                if studies is None else studies,
                'search': {'description': 'Trial registries for completed trials without results', 'sources': ['ClinicalTrials.gov']},
                'access_limits': [], 'alternatives': ['Sleep diaries may have been incomplete for every arm.'],
                'impact': 'If sleep improved too, the omission understates the benefit; the pain synthesis is unaffected.',
                'method_changes': [], 'evidence': [{'source': 'study', 'document': 'Lee 2021', 'location': 'Table 2', 'text': None}],
                'resolution': None, 'basis': {'study_table_edition': edition}}}


def by_synthesis(body: dict) -> dict:
    return {s['synthesis_id']: s for s in body['syntheses']}


def test_the_review_authors_judgements_are_read_and_linked_from_each_rating(tmp_path, monkeypatch, capsys, review_client):
    client, registry, _, dispatch = review_client
    workspace, key, _, before = saved(tmp_path, client, registry)
    response = client.get(f'/api/runs/{key}/missing-results')
    assert response.status_code == 200, response.json()
    body = response.json()
    tool = mcp_server.tool_catalog(api_contract.document())['canary_review_missing_results']
    jsonschema.validate(body, tool['tool'].outputSchema)
    assert tool['path'] == '/api/runs/{key}/missing-results'
    assert body['counts'] == {'syntheses': 2, 'assessed': 2, 'proposals_not_checked': 0, 'disputed': 0}
    for synthesis in ('itt_eradication', 'overall_adverse_events'):
        [current] = by_synthesis(body)[synthesis]['missing_results']['current']
        assert current['judgement']['text'] == 'Not downgraded' and current['formal_assessment'] is False
        assert current['method']['name'] == 'GRADE publication-bias domain'
        assert any('fewer than 10 studies' in r['text'] for r in current['judgement']['reasons'])
        assert current['decided_by']['role'] == 'review author' and not current['second_person_check']
    rated = by_synthesis(client.get(f'/api/runs/{key}/certainty').json())
    assert rated['itt_eradication']['certainty']['missing_results'] == {
        'subject_id': 'missing:itt_eradication', 'judgement': 'Not downgraded', 'disputed': False, 'changed': False}
    items = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    text = {f"{i}:{n}": '\n'.join(p['text'] for p in items[i]['elements'][n - 1]['passages'])
            for i in ('14', '21') for n in range(1, len(items[i]['elements']) + 1)}
    assert text['14:1'] == 'GRADE publication-bias domain (version as applied by the review authors), without a formal tool'
    assert 'Decided by The authors of Romyasamit et al. 2026, review author (self-declared). 0 of 2' in text['14:5']
    assert 'H. pylori eradication (ITT) (itt_eradication): Not downgraded.' in text['21:1']
    html = client.get(f'/api/runs/{key}/prisma/report').content.decode()
    assert '<h2>Bias from missing results by synthesis</h2>' in html and '(no formal tool)' in html
    assert bundle_connectors.resolvent(workspace) == before
    monkeypatch.setattr(command_client.httpx, 'Client',
                        lambda **kwargs: httpx_client(transport=httpx.MockTransport(dispatch), **kwargs))
    assert cli.main(['missing-results', key]) == 0
    assert json.loads(capsys.readouterr().out) == body


def test_an_omitted_outcome_is_named_with_both_records_and_its_possible_effect():
    found = missing_results.review(graph(), [entry('e1', gap())])
    [current] = found['syntheses'][0]['missing_results']['current']
    lee = current['studies'][0]
    assert lee['description'] == ('Outcome omitted: Sleep quality was planned in NCT00000001, Outcome measures and is '
                                  'absent from Lee 2021, Results.')
    assert current['impact'].startswith('If sleep improved too')
    answers = missing_results.checklist_answers(found)
    assert 'S1: Outcome omitted: Sleep quality was planned in NCT00000001' in answers['21:1'][1][0]['text']
    assert 'Effect on the synthesis: If sleep improved too' in answers['21:1'][1][0]['text']
    assert answers['21:2'][1][0]['text'] == 'Pain: 1 Were all planned results available?: No'
    assert answers['14:2'][0] == 'complete'
    assert answers['14:2'][1][0]['text'] == ('Pain · ROB-ME (version 2023): 1 Were all planned results available?.\n'
                                             '  Overall judgement Some concerns: One trial left out an outcome.')


def test_an_inaccessible_protocol_leaves_an_unreported_effect_unknown():
    hidden = study('S1', 'protocol_inaccessible', records=[dict(PROTOCOL, accessible=False), REPORT],
                   reported=[{'outcome': 'Pain', 'record': 'A1', 'value': None}])
    decision = gap(studies=[hidden], judgement='Unclear')
    decision['missing_results']['access_limits'] = [{'record': 'NCT00000001', 'limit': 'The registry entry was withdrawn.'}]
    found = missing_results.review(graph(), [entry('e1', decision)])
    [current] = found['syntheses'][0]['missing_results']['current']
    assert current['studies'][0]['description'] == ('Protocol inaccessible (NCT00000001, Outcome measures); whether any '
                                                     'planned outcome went unreported is unknown.')
    answers = missing_results.checklist_answers(found)
    assert 'Access limit: NCT00000001: The registry entry was withdrawn.' in answers['21:1'][1][0]['text']
    assert answers['14:1'][1][0]['text'] == 'ROB-ME (version 2023)'
    assert 'Decided by A. Reviewer, reviewer (self-declared). 0 of 1 assessments were checked' in answers['14:5'][1][0]['text']
    with pytest.raises(ValueError, match='inaccessible protocol'):
        review_decisions.validate(gap(studies=[dict(hidden, records=[PROTOCOL, REPORT])]))
    with pytest.raises(ValueError, match='not marked as omitting one'):
        review_decisions.validate(gap(studies=[dict(hidden, omitted=['Sleep quality'])]))


def test_a_completed_study_without_results_an_ongoing_one_and_a_reported_zero_are_told_apart():
    def registered(n: int) -> dict:
        return dict(PROTOCOL, id=f'R{n}', document=f'NCT0000000{n}')
    studies = [study('S3', 'completed_no_results', records=[registered(3)]),
               study('S4', 'ongoing', records=[registered(4)]),
               study('S5', 'reported_zero', records=[REPORT | {'id': 'A5', 'document': 'Park 2019'}],
                     reported=[{'outcome': 'Pain', 'record': 'A5', 'value': 'MD 0.0 (95% CI -0.6 to 0.6)'}])]
    found = missing_results.review(graph(), [entry('e1', gap(studies=studies))])
    described = [s['description'] for s in found['syntheses'][0]['missing_results']['current'][0]['studies']]
    assert described == ['Completed; no results located (NCT00000003, Outcome measures).',
                         'Ongoing; no results yet (NCT00000004, Outcome measures).',
                         'Reported a result of zero for Pain: MD 0.0 (95% CI -0.6 to 0.6) (Park 2019, Results).']
    assert len({s['status'] for s in found['syntheses'][0]['missing_results']['current'][0]['studies']}) == 3


@pytest.mark.parametrize('change, message', [
    (lambda d: d.pop('missing_results'), 'must carry its missing_results assessment'),
    (lambda d: d.update(subject_id='missing:Y9'), 'different synthesis'),
    (lambda d: d.update(subject_id='missing:Y1/x'), 'missing:SYNTHESIS'),
    (lambda d: d.update(judgement='High'), "assessment's judgement"),
    (lambda d: d.update(decided_by=SOFTWARE), 'Software may only propose'),
    (lambda d: d['missing_results']['studies'].append(d['missing_results']['studies'][0]), 'assessed once'),
    (lambda d: d['missing_results']['studies'][0].update(omitted=[]), 'names none'),
    (lambda d: d['missing_results']['studies'][0].update(records=[PROTOCOL], reported=[]), 'cites both'),
    (lambda d: d['missing_results']['studies'][0].update(omitted=['Pain']), 'must be planned and absent'),
    (lambda d: d['missing_results']['studies'][1].update(status='ongoing'), 'cites its registration'),
    (lambda d: d['missing_results']['studies'][1].update(status='reported_zero'), 'records the reported value'),
    (lambda d: d['missing_results']['studies'][1]['reported'][0].update(record='Z9'), 'does not list'),
    (lambda d: d['missing_results']['studies'][0]['planned'][1].update(record='A1'), 'not a protocol or registration'),
    (lambda d: d['missing_results']['studies'][0]['reported'][0].update(record='P1'), 'is not a report'),
    (lambda d: d['missing_results']['studies'][0].update(
        records=[PROTOCOL, dict(PROTOCOL, id='P2', accessible=False), REPORT],
        planned=[{'outcome': 'Pain', 'record': 'P1'}, {'outcome': 'Sleep quality', 'record': 'P2'}]),
     'accessible protocol or registration that plans it'),
    (lambda d: d['missing_results'].update(evidence=[]), r'Invalid missing-results assessment at \$\.evidence'),
])
def test_an_assessment_that_does_not_match_its_records_or_deciders_is_refused(change, message):
    decision = gap()
    change(decision)
    with pytest.raises(ValueError, match=message):
        review_decisions.validate(decision)
    assert not jsonschema.Draft202012Validator(review_decisions.schema()).is_valid(dict(gap(), decided_by=SOFTWARE))


def test_a_changed_or_disputed_assessment_flags_the_rating_it_supports():
    rated = [entry('c1', rating())]
    corrected = gap()
    corrected['missing_results']['impact'] = 'The omission could reverse the sleep finding.'
    missing = missing_results.review(graph(), [entry('e1', gap()), entry('e2', corrected, 'e1')])
    [subject] = [r['missing_results'] for r in missing['syntheses'] if r['missing_results']]
    assert subject['changed'] and {d['kind'] for d in subject['dependents_to_recheck']} == {'certainty', 'evidence_table', 'abstract'}
    found = certainty.review(graph(), rated, None, None, missing)
    pain = found['syntheses'][0]['certainty']
    assert pain['missing_results']['changed'] and pain['bias_changes'] == []
    assert pain['missing_changes'] == ['The missing-results assessment missing:Y1 of this synthesis changed or is disputed.']
    html = '\n'.join(certainty.html(found))
    assert 'Missing results: not decided (missing:Y1).' not in html and 'missing:Y1 of this synthesis changed' in html
    assert {f['target']['kind'] for f in found['flags']} >= {'certainty', 'claim', 'summary_paragraph', 'abstract'}
    disputed = missing_results.review(graph(), [entry('e1', gap()), entry('e2', gap(judgement='High'))])
    assert disputed['syntheses'][0]['missing_results']['disputed'] and not disputed['syntheses'][0]['assessed']
    assert missing_results.link(disputed, 'Y1')['judgement'] is None
    checked = missing_results.review(graph(), [entry('e1', gap()), entry('e2', dict(gap(), checked_by=CHECKER), 'e1')])
    assert checked['flags'] == [] and checked['syntheses'][0]['missing_results']['current'][0]['second_person_check']


def test_a_proposal_stays_proposed_and_a_stray_or_unreadable_entry_is_listed():
    proposal = dict(gap(), status='proposed', proposed_by=SOFTWARE, decided_by=None)
    broken = entry('e2', dict(gap('Y2'), missing_results={'method': 'ROB-ME'}))
    found = missing_results.review(graph(), [entry('p1', proposal), broken, entry('e3', gap('Y9'))])
    [shown] = found['syntheses'][0]['missing_results']['proposals']
    assert shown['standing'] == 'proposed, not checked' and found['counts']['proposals_not_checked'] == 1
    assert missing_results.checklist_answers(found) == {}
    assert [u['entry_id'] for u in found['unreadable']] == ['e2'] and [u['synthesis_id'] for u in found['unattached']] == ['Y9']
    html = '\n'.join(missing_results.html(found))
    assert 'Missing-results assessment for Y9, a synthesis not in the review' in html and 'Entry e2 (missing:Y2)' in html


def test_the_dashboard_shows_what_is_known_about_each_gap(tmp_path):
    missing = missing_results.review(graph(), [entry('e1', gap())])
    rated = certainty.review(graph(), [entry('c1', rating())], None, None, missing)
    view = graph(binding_issues=[], studies=[])
    run_dashboard(tmp_path, view, 'S.selected="k";S.missing.k=' + json.dumps(missing) + ';S.certainty.k='
                  + json.dumps(rated) + r''';
const card=synthesesHtml(graph);
assert.match(card,/<dt>Missing results<\/dt><dd><div class="bias-assessment" data-qa="missing-e1"><p><strong>Some concerns<\/strong> · ROB-ME 2023/);
assert.match(card,/<div class="assessment-scroll"><table class="bias-table missing-studies">/);
assert.match(card,/<td>S1<\/td><td>Outcome omitted<\/td><td>Outcome omitted: Sleep quality was planned in NCT00000001/);
assert.match(card,/The authors say sleep diaries were incomplete\./);
assert.match(card,/Searched: Trial registries for completed trials without results \(ClinicalTrials\.gov\)/);
assert.match(card,/Effect on the synthesis: If sleep improved too/);
assert.match(card,/data-qa="certainty-missing">Missing results: Some concerns \(missing:Y1\)/);
assert.match(card,/No assessment of bias from missing results recorded/);
''')


httpx_client = httpx.Client


def test_the_published_schema_carries_the_study_status_rules():
    check = jsonschema.Draft202012Validator(review_decisions.schema())
    assert check.is_valid(gap())
    for change in (lambda d: d['missing_results']['studies'][0].update(omitted=[]),
                   lambda d: d['missing_results']['studies'][0].update(records=[PROTOCOL], reported=[]),
                   lambda d: d['missing_results']['studies'][1].update(omitted=['Pain']),
                   lambda d: d['missing_results']['studies'][1].update(status='ongoing'),
                   lambda d: d['missing_results']['studies'][1].update(status='reported_zero'),
                   lambda d: d['missing_results']['studies'][1].update(status='protocol_inaccessible'),
                   lambda d: d['missing_results']['studies'][1].update(reported=[])):
        decision = gap()
        change(decision)
        assert not check.is_valid(decision)
        with pytest.raises(ValueError):
            review_decisions.validate(decision)


def test_the_rating_names_its_missing_results_assessment_and_the_dashboard_shows_every_field(tmp_path):
    decision = gap()
    decision['missing_results']['answers'][0]['evidence'] = [{'source': 'study', 'document': 'Lee 2021', 'location': 'Appendix',
                                                              'text': None}]
    decision['missing_results']['method_changes'] = ['Registries searched only from 2015.']
    missing = missing_results.review(graph(), [entry('e1', decision)])
    rated = certainty.review(graph(), [entry('c1', rating())], None, None, missing)
    assert 'Missing results: Some concerns (missing:Y1).' in '\n'.join(certainty.html(rated))
    run_dashboard(tmp_path, graph(binding_issues=[], studies=[]), 'S.selected="k";S.missing.k=' + json.dumps(missing) + r''';
const card=synthesesHtml(graph);
assert.match(card,/Were all planned results available\? · <strong>No<\/strong> <span class="hint">Lee 2021, Appendix<\/span>/);
assert.match(card,/Changes to the method: Registries searched only from 2015\./);
''')


def test_completed_and_ongoing_studies_cite_a_registration_and_omissions_rest_on_an_open_report():
    check = jsonschema.Draft202012Validator(review_decisions.schema())
    protocol_only = dict(PROTOCOL, id='R3', kind='protocol')
    closed = dict(REPORT, accessible=False)
    cases = [(gap(studies=[study('S3', 'completed_no_results', records=[protocol_only])]), 'cites its registration'),
             (gap(studies=[study('S4', 'ongoing', records=[protocol_only])]), 'cites its registration'),
             (gap(studies=[dict(omitted(), records=[PROTOCOL, closed], reported=[])]), 'accessible report'),
             (gap(studies=[study('S2', 'reported', records=[closed],
                                 reported=[{'outcome': 'Pain', 'record': 'A1', 'value': None}])]), 'could not be opened')]
    for decision, message in cases:
        with pytest.raises(ValueError, match=message):
            review_decisions.validate(decision)
    for decision, _ in cases[:3]:
        assert not check.is_valid(decision)


def test_a_reported_study_lists_an_open_report_in_the_schema_and_an_unconsidered_study_reaches_the_rating():
    check = jsonschema.Draft202012Validator(review_decisions.schema())
    closed = dict(REPORT, accessible=False)
    for status, value in (('reported', None), ('reported_zero', 'MD 0.0')):
        decision = gap(studies=[study('S2', status, records=[closed],
                                     reported=[{'outcome': 'Pain', 'record': 'A1', 'value': value}])])
        assert not check.is_valid(decision)
    partial = gap(studies=[omitted()])
    missing = missing_results.review(graph(), [entry('e1', partial)])
    [subject] = [r['missing_results'] for r in missing['syntheses'] if r['missing_results']]
    assert [b['study_id'] for b in subject['binding']] == ['S2'] and subject['changed'] is True
    rated = certainty.review(graph(), [entry('c1', rating())], None, None, missing)
    assert rated['syntheses'][0]['certainty']['missing_changes'] == [
        'The missing-results assessment missing:Y1 of this synthesis changed or is disputed.']
