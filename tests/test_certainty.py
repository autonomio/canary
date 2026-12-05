import json

import httpx
import jsonschema
import pytest

from canary import api_contract, bundle_connectors, certainty, cli, command_client, discussion, mcp_server, review_decisions
import romyasamit_review as fixture
from test_assessments import CHECKER, PERSON, SOFTWARE, entry, saved
from test_coverage_evidence_ui import run_dashboard
import test_review_decisions_api

review_client = test_review_decisions_api.review_client


def read(client, key: str) -> dict:
    response = client.get(f'/api/runs/{key}/certainty')
    assert response.status_code == 200, response.json()
    return response.json()


def by_synthesis(body: dict) -> dict:
    return {s['synthesis_id']: s for s in body['syntheses']}


def rating(synthesis: str = 'Y1', studies: tuple = ('S1', 'S2'), level: str = 'Low', start: str | None = 'High',
           decided_by: dict = PERSON, edition: str | None = None) -> dict:
    domains = [{'id': 'risk_of_bias', 'name': 'Risk of bias', 'judgement': 'Serious', 'direction': 'down', 'steps': 1,
                'reasons': [{'source': 'assessor', 'text': 'Most trials were open label.', 'location': 'Table 2'}],
                'evidence': []},
               {'id': 'imprecision', 'name': 'Imprecision', 'judgement': 'Serious', 'direction': 'down', 'steps': 1,
                'reasons': [], 'evidence': []},
               {'id': 'inconsistency', 'name': 'Inconsistency', 'judgement': 'Not serious', 'direction': 'none',
                'steps': 0, 'reasons': [], 'evidence': []}]
    return {'subject': 'Certainty · Pain', 'subject_id': f'certainty:{synthesis}', 'judgement': level, 'status': 'accepted',
            'reason': 'Synthetic.', 'evidence': ['Synthetic'], 'proposed_by': None, 'decided_by': decided_by,
            'checked_by': None,
            'certainty': {'method': {'name': 'GRADE', 'version': '2013', 'reference': None}, 'synthesis_id': synthesis,
                          'outcome': 'Pain', 'study_ids': list(studies),
                          'starting_level': None if start is None else {
                              'level': start, 'reasons': [{'source': 'assessor', 'text': 'Randomised trials.',
                                                           'location': 'Methods'}]},
                          'domains': domains,
                          'rating': {'level': level, 'rule': {'name': 'GRADE', 'version': '2013'}, 'reasons': []},
                          'levels': [{'level': 'Low', 'meaning': 'The true effect may be substantially different.'}],
                          'phrases': [{'phrase': 'may reduce', 'meaning': 'Low certainty of a reduction.'}],
                          'summary': {'studies': len(studies), 'participants': 120, 'relative_effect': 'RR 0.8 (0.6–1.0)',
                                      'absolute_effect': None},
                          'method_changes': [], 'evidence': [{'source': 'study', 'document': 'Synthetic', 'location': 'Table 2',
                                                              'text': None}],
                          'resolution': None, 'basis': {'study_table_edition': edition}}}


def graph(**changes) -> dict:
    value = {'syntheses': [{'id': 'Y1', 'outcome': 'Pain', 'study_ids': ['S1', 'S2'], 'study_result_ids': ['R1', 'R2'],
                            'claim_ids': ['C1']},
                           {'id': 'Y2', 'outcome': 'Sleep', 'study_ids': ['S1'], 'study_result_ids': ['R3'], 'claim_ids': []}],
             'claims': [{'id': 'C1', 'study_result_ids': ['R1'], 'uncertainty': {'class': 'low', 'score': 1}},
                        {'id': 'C3', 'study_result_ids': ['R3'], 'uncertainty': {'class': 'low', 'score': 1}}],
             'executive_summary': [{'text': 'Pain fell.', 'claim_ids': ['C1']}, {'text': 'Sleep held.', 'claim_ids': ['C3']}],
             'study_results': [{'id': 'R1', 'study_id': 'S1'}, {'id': 'R2', 'study_id': 'S2'}, {'id': 'R3', 'study_id': 'S1'}]}
    value.update(changes)
    return value


def test_the_review_authors_ratings_reach_the_synthesis_summary_checklist_and_report(tmp_path, monkeypatch, capsys,
                                                                                    review_client):
    client, registry, _, dispatch = review_client
    workspace, key, last, before = saved(tmp_path, client, registry)
    body = read(client, key)
    tool = mcp_server.tool_catalog(api_contract.document())['canary_review_certainty']
    jsonschema.validate(body, tool['tool'].outputSchema)
    assert tool['path'] == '/api/runs/{key}/certainty'
    syntheses = by_synthesis(body)
    assert set(syntheses) == {'itt_eradication', 'overall_adverse_events'} and body['counts']['rated'] == 2
    itt, harms = syntheses['itt_eradication'], syntheses['overall_adverse_events']
    [rated] = itt['certainty']['current']
    assert rated['rating']['level'] == {'text': '⨁⨁◯◯ Low', 'value': 'low'}
    assert rated['study_ids'] == ['S1', 'S2', 'S3', 'S4', 'S5', 'S6']
    assert [d['judgement']['text'] for d in rated['domains'] if d['direction'] == 'down'] == ['Serious', 'Serious']
    assert any('borderline robustness in the leave-one-out' in r['text'] for r in rated['rating']['reasons'])
    assert rated['starting_level'] is None and rated['rating']['algorithm'] is None
    assert itt['summary_paragraphs'] == [2] and itt['claim_ids'] == ['C2']
    [harm] = harms['certainty']['current']
    assert harm['study_ids'] == ['S1', 'S4', 'S5'] and any('pediatric populations' in r['text'] for r in harm['rating']['reasons'])
    assert not any('pediatric' in r['text'] for r in rated['rating']['reasons'])
    assert body['flags'] == [] and harms['summary_paragraphs'] == []
    items = {i['id']: i for i in client.get(f'/api/runs/{key}/prisma/checklist').json()['items']}
    text = {f"{i}:{n}": '\n'.join(p['text'] for p in items[i]['elements'][n - 1]['passages'])
            for i in ('15', '22', 'abstract-9') for n in range(1, len(items[i]['elements']) + 1)}
    assert text['15:1'].startswith('GRADE (version as applied by the review authors)')
    assert 'Risk of bias; Inconsistency; Indirectness; Imprecision; Publication bias' in text['15:2']
    assert items['15']['elements'][2]['status'] == 'partial' and 'No definition of each level' in text['15:3']
    assert 'H. pylori eradication (ITT) (itt_eradication): ⨁⨁◯◯ Low; 6 studies, 446 participants' in text['22:1']
    assert 'Overall adverse event (overall_adverse_events): ⨁⨁◯◯ Low; 3 studies, 230 participants' in text['22:1']
    assert 'H. pylori eradication (ITT): shown in' in text['22:3'] and 'executive summary paragraph 2' in text['22:3']
    assert 'Certainty of the evidence: H. pylori eradication (ITT) ⨁⨁◯◯ low; Overall adverse event ⨁⨁◯◯ low.' in text['abstract-9:1']
    html = client.get(f'/api/runs/{key}/prisma/report').content.decode()
    assert '<caption>Evidence summary</caption>' in html and 'RR 1.18 (1.04–1.34)' in html
    assert '<h2>Discussion</h2>' in html and 'Limitations of the review' in html
    assert bundle_connectors.resolvent(workspace) == before
    monkeypatch.setattr(command_client.httpx, 'Client',
                        lambda **kwargs: httpx_client(transport=httpx.MockTransport(dispatch), **kwargs))
    assert cli.main(['certainty', key]) == 0
    assert json.loads(capsys.readouterr().out) == body


def test_removing_a_trial_flags_only_the_outcome_it_contributes_to():
    view = graph()
    entries = [entry('e1', rating()), entry('e2', rating('Y2', studies=('S1',)))]
    assert certainty.review(view, entries)['flags'] == []
    removed = graph(syntheses=[dict(view['syntheses'][0], study_ids=['S1'], study_result_ids=['R1']), view['syntheses'][1]])
    found = certainty.review(removed, entries)
    targets = [(f['subject_id'], f['target']['kind'], f['target']['id']) for f in found['flags']]
    assert ('certainty:Y1', 'certainty', 'certainty:Y1') in targets
    assert {t[1:] for t in targets if t[0] == 'certainty:Y1'} >= {('claim', 'C1'), ('summary_paragraph', '1'),
                                                                  ('evidence_table', 'Y1'), ('abstract', 'Y1'),
                                                                  ('discussion', 'review')}
    assert not any(t[0] == 'certainty:Y2' for t in targets)
    pain, sleep = (r['certainty'] for r in found['syntheses'])
    assert pain['binding'] == [{'kind': 'study_left', 'study_id': 'S2',
                                'text': 'Study S2 supports this rating but does not contribute to synthesis Y1.'}]
    assert sleep['binding'] == [] and sleep['dependents_to_recheck'] == []
    assert pain['current'][0]['domains'][0]['reasons'][0]['text'] == 'Most trials were open label.'
    assert sleep['outcome'] == 'Pain' and sleep['synthesis_id'] == 'Y2'


def test_the_fixture_keeps_adverse_events_untouched_when_a_trial_only_itt_uses_is_removed(tmp_path):
    workspace = tmp_path / 'review'
    workspace.mkdir()
    fixture.build(workspace)
    answer = json.loads((workspace / 'answer.json').read_text(encoding='utf-8'))
    entries = [entry(request, decision) for request, decision in fixture.decisions(workspace)]
    shafaghi = 'S2'
    assert shafaghi not in next(s for s in answer['syntheses'] if s['id'] == 'overall_adverse_events')['study_ids']
    for synthesis in answer['syntheses']:
        if synthesis['id'] == 'itt_eradication':
            synthesis['study_result_ids'] = [r for r in synthesis['study_result_ids'] if not r.endswith('-Shafaghi')]
            synthesis['study_ids'] = [s for s in synthesis['study_ids'] if s != shafaghi]
    found = certainty.review(answer, entries)
    flagged = {f['subject_id'] for f in found['flags']}
    assert flagged == {'certainty:itt_eradication'}
    targets = {(f['target']['kind'], f['target']['id']) for f in found['flags']}
    assert {('claim', 'C2'), ('summary_paragraph', '2'), ('evidence_table', 'itt_eradication'),
            ('abstract', 'itt_eradication')} <= targets
    harms = by_synthesis(found)['overall_adverse_events']['certainty']
    assert harms['binding'] == [] and harms['dependents_to_recheck'] == [] and harms['look_again'] == []


def test_claim_grades_alone_never_give_an_outcome_a_rating():
    found = certainty.review(graph(), [])
    assert [r['certainty'] for r in found['syntheses']] == [None, None] and found['counts']['rated'] == 0
    assert certainty.checklist_answers(found) == {}
    assert '\n'.join(certainty.html(found)).count('No certainty rating was recorded for this outcome.') == 2
    assert 'no rating is derived from claim grades' in found['separate_from']


def test_the_grade_count_shows_beside_the_recorded_rating_and_never_replaces_it():
    found = certainty.review(graph(), [entry('e1', rating(level='Moderate'))])
    [current] = found['syntheses'][0]['certainty']['current']
    assert current['rating']['level']['text'] == 'Moderate'
    assert current['rating']['algorithm'] == {'level': {'text': 'Low', 'value': 'low'}, 'differs': True}
    same = certainty.review(graph(), [entry('e1', rating())])['syntheses'][0]['certainty']['current'][0]
    assert same['rating']['algorithm']['differs'] is False
    unstated = certainty.review(graph(), [entry('e1', rating(start=None))])['syntheses'][0]['certainty']['current'][0]
    assert unstated['rating']['algorithm'] is None


@pytest.mark.parametrize('change, message', [
    (lambda d: d.pop('certainty'), 'must carry its certainty assessment'),
    (lambda d: d.update(subject_id='certainty:Y9'), 'different synthesis'),
    (lambda d: d.update(subject_id='certainty:Y1/x'), 'certainty:SYNTHESIS'),
    (lambda d: d.update(judgement='High'), "rating's level"),
    (lambda d: d['certainty'].update(study_ids=[]), r'Invalid certainty assessment at \$\.study_ids'),
    (lambda d: d['certainty'].update(study_ids=['S1', 'S1']), 'named once'),
    (lambda d: d['certainty']['domains'].append(d['certainty']['domains'][0]), 'judged once'),
    (lambda d: d['certainty']['domains'][2].update(steps=1), 'records no steps'),
    (lambda d: d['certainty']['evidence'][0].update(source='claim'), r'Invalid certainty assessment at \$\.evidence'),
    (lambda d: d.update(decided_by=SOFTWARE), 'Software may only propose'),
])
def test_a_rating_that_does_not_match_its_subject_or_deciders_is_refused(change, message):
    decision = rating()
    change(decision)
    with pytest.raises(ValueError, match=message):
        review_decisions.validate(decision)


def test_the_published_schema_carries_the_certainty_and_discussion_rules():
    check = jsonschema.Draft202012Validator(review_decisions.schema())
    assert check.is_valid(rating()) and check.is_valid(noted())
    assert not check.is_valid({k: v for k, v in rating().items() if k != 'certainty'})
    assert not check.is_valid(dict(rating(), subject_id='screening:W1'))
    assert not check.is_valid(dict(rating(), decided_by=SOFTWARE))
    assert not check.is_valid(dict(noted(), subject_id='discussion:other'))


def test_a_proposal_stays_proposed_and_never_counts():
    proposal = dict(rating(), status='proposed', proposed_by=SOFTWARE, decided_by=None)
    found = certainty.review(graph(), [entry('p1', proposal)])
    [shown] = found['syntheses'][0]['certainty']['proposals']
    assert shown['standing'] == 'proposed, not checked' and shown['proposer'].startswith('software Fixture proposer')
    assert found['counts'] == {'syntheses': 2, 'rated': 0, 'proposals_not_checked': 1, 'disputed': 0}
    assert certainty.checklist_answers(found) == {}
    checked = dict(rating(), checked_by=CHECKER)
    adopted = certainty.review(graph(), [entry('p1', proposal), entry('e1', dict(rating(), proposed_by=SOFTWARE), 'p1'),
                                         entry('e2', dict(checked, proposed_by=SOFTWARE), 'e1')])
    answers = certainty.checklist_answers(adopted)
    assert 'Software proposed 1 ratings' in answers['15:8'][1][0]['text']
    assert '1 of 1 ratings were checked by a second person' in answers['15:6'][1][0]['text']


def test_a_changed_bias_assessment_flags_the_rating_it_supports():
    bias = {'studies': [{'study_id': 'S2', 'assessments': [{'subject_id': 'bias:S2/result:R2', 'dependents_to_recheck': [],
                                                            'look_again': [], 'disputed': True}]}]}
    found = certainty.review(graph(), [entry('e1', rating()), entry('e2', rating('Y2', studies=('S1',)))], bias)
    pain, sleep = (r['certainty'] for r in found['syntheses'])
    assert pain['bias_changes'] == ['The bias assessment bias:S2/result:R2 of study S2, which supports this rating, '
                                    'changed or is disputed.']
    assert sleep['bias_changes'] == [] and {f['subject_id'] for f in found['flags']} == {'certainty:Y1'}


def test_a_disagreement_and_a_correction_each_flag_where_the_finding_appears():
    disputed = certainty.review(graph(), [entry('e1', rating()), entry('e2', rating(level='Very low'))])
    assert disputed['syntheses'][0]['certainty']['disputed']
    assert certainty.rated(disputed) == []
    corrected = rating()
    corrected['certainty']['domains'][1]['reasons'] = [{'source': 'assessor', 'text': 'Wide interval.', 'location': 'Table 2'}]
    changed = certainty.review(graph(), [entry('e1', rating()), entry('e2', corrected, 'e1')])
    assert {(f['target']['kind'], f['target']['id']) for f in changed['flags']} >= {('claim', 'C1'), ('summary_paragraph', '1')}


def noted(**changes) -> dict:
    value = {'subject': 'Discussion', 'subject_id': 'discussion:review', 'judgement': 'recorded', 'status': 'accepted',
             'reason': 'Written by the review team.', 'evidence': ['Synthetic'], 'proposed_by': None, 'decided_by': PERSON,
             'checked_by': None,
             'discussion': {'interpretation': {'text': 'Pain may fall a little.',
                                               'other_evidence': [{'source': 'other', 'document': 'An earlier review',
                                                                   'location': 'Abstract', 'text': None}]},
                            'limitations': [{'kind': 'evidence', 'text': 'Most trials were small.', 'impact': None, 'evidence': []},
                                            {'kind': 'review', 'text': 'Only English reports were sought.',
                                             'impact': 'Trials in other languages may be missing.', 'evidence': []}],
                            'implications': {'practice': 'Offer it where other options failed.', 'policy': None,
                                             'research': 'A blinded trial with longer follow-up.'},
                            'resolution': None}}
    value.update(changes)
    return value


def test_the_discussion_keeps_study_and_review_limitations_apart_and_answers_item_23():
    view = {'coverage': {'discovered_candidates': 40, 'assessed_candidates': 30,
                         'search_progress': {'queries': {'q1': {'search': 'pain', 'complete': False}}}}}
    entries = [entry('e1', rating()), entry('d1', noted())]
    rated = certainty.review(graph(), entries)
    found = discussion.review(entries, rated, {'studies': []}, view, {'unheld': [{'id': 'W9'}]})
    evidence = [(r['source'], r['text']) for r in found['limitations']['evidence']]
    review = [(r['source'], r['text']) for r in found['limitations']['review']]
    assert ('discussion', 'Most trials were small.') in evidence
    assert ('recorded', 'Pain: Risk of bias (Serious). Most trials were open label.') in evidence
    assert ('discussion', 'Only English reports were sought. Impact: Trials in other languages may be missing.') in review
    assert ('canary_record', 'Canary assessed 30 of the 40 records it found.') in review
    assert ('canary_record', '1 of 1 searches did not run to completion (q1).') in review
    assert any(source == 'canary_record' and 'holds no text of 1 included report (W9)' in text for source, text in review)
    assert not any('English' in text for _, text in evidence) and not any('open label' in text for _, text in review)
    answers = discussion.checklist_answers(found)
    assert answers['23a:1'][1][0]['text'] == 'Pain may fall a little.\nOther evidence: An earlier review, Abstract'
    assert answers['23d:1'][1][0]['text'] == 'Practice: Offer it where other options failed.'
    assert answers['23d:2'][1][0]['text'] == 'A blinded trial with longer follow-up.'
    assert {p['supplier'] for p in answers['23c:1'][1]} == {'author', 'run'}
    removed = graph(syntheses=[dict(graph()['syntheses'][0], study_ids=['S1']), graph()['syntheses'][1]])
    flagged = discussion.review(entries, certainty.review(removed, entries), {'studies': []}, view, None)
    assert flagged['look_again'] and flagged['look_again'][0].startswith('The discussion was recorded before this changed')
    assert 'Look again: The discussion was recorded before' in '\n'.join(discussion.html(flagged))


def test_a_malformed_or_stray_rating_is_listed_and_the_rest_still_read():
    broken = entry('e2', dict(rating('Y2'), certainty={'method': 'GRADE'}))
    stray = entry('e3', rating('Y9'))
    found = certainty.review(graph(), [entry('e1', rating()), broken, stray])
    assert found['syntheses'][0]['rated'] and not found['syntheses'][1]['rated']
    assert [u['entry_id'] for u in found['unreadable']] == ['e2'] and [u['synthesis_id'] for u in found['unattached']] == ['Y9']
    html = '\n'.join(certainty.html(found))
    assert 'Certainty rating for Y9, a synthesis not in the review' in html and 'Entry e2 (certainty:Y2) could not be read' in html


def test_the_dashboard_shows_each_rating_where_the_finding_appears(tmp_path):
    entries = [entry('e1', rating()), entry('d1', noted())]
    rated = certainty.review(graph(), entries)
    rated['discussion'] = discussion.review(entries, rated, {'studies': []}, {}, None)
    view = graph(binding_issues=[], studies=[])
    run_dashboard(tmp_path, view, 'S.selected="k";S.certainty.k=' + json.dumps(rated) + r''';
const card=synthesesHtml(graph);
assert.match(card,/<dt>Certainty<\/dt><dd><div class="bias-assessment" data-qa="certainty-e1"><p><strong>Low<\/strong> · GRADE 2013/);
assert.match(card,/Starting level High/);
assert.match(card,/Down 1 level/);
assert.match(card,/No certainty rating recorded/);
assert.match(card,/Most trials were open label\. <span class="hint">Table 2 · from the assessor/);
const panel=evidenceSummaryHtml(S.certainty.k);
assert.match(panel,/<td>Pain<\/td><td>2<\/td><td>120<\/td><td>RR 0\.8 \(0\.6–1\.0\)<\/td><td><span class="muted">Not recorded<\/span><\/td><td>Low<\/td><td>Risk of bias: Serious; Imprecision: Serious<\/td>/);
assert.match(panel,/Without a decided rating: Y2/);
assert.match(panel,/Pain may fall a little\./);
assert.match(panel,/Only English reports were sought\. Impact: Trials in other languages may be missing\. <span class="hint">recorded in the discussion/);
assert.match(panel,/Research: A blinded trial with longer follow-up\./);
assert.equal(certaintyStatements(S.certainty.k,1),'<span class="hint" data-qa="summary-certainty">Certainty of the evidence for Pain (GRADE): Low</span>');
assert.equal(certaintyStatements(S.certainty.k,2),'');
assert.equal(claimCertainty('C1'),'<p data-qa="claim-certainty"><span class="hint" data-qa="summary-certainty">Certainty of the evidence for Pain (GRADE): Low</span></p>');
assert.equal(claimCertainty('C3'),'');
''')


httpx_client = httpx.Client


def test_a_disputed_rating_is_not_counted_as_rated_anywhere(tmp_path):
    found = certainty.review(graph(), [entry('e1', rating()), entry('e2', rating(level='Very low')),
                                       entry('e3', rating('Y2', studies=('S1',)))])
    pain, sleep = found['syntheses']
    assert pain['certainty']['disputed'] and pain['rated'] is False and sleep['rated'] is True
    assert found['counts']['rated'] == 1
    answers = certainty.checklist_answers(found)
    assert answers['22:1'][0] == 'partial' and 'Pain (Y1)' not in answers['22:1'][1][0]['text']
    found['discussion'] = discussion.review([], found, {'studies': []}, {}, None)
    run_dashboard(tmp_path, graph(binding_issues=[], studies=[]), 'S.selected="k";S.certainty.k=' + json.dumps(found) + r''';
const panel=evidenceSummaryHtml(S.certainty.k);
assert.match(panel,/1 of 2 outcomes rated/);
assert.match(panel,/Without a decided rating: Y1 \(disputed\)/);
assert.equal(certaintyStatements(S.certainty.k,1),'');
''')


def test_a_disputed_discussion_shows_every_current_entry(tmp_path):
    other = noted()
    other['discussion'] = dict(other['discussion'], interpretation={'text': 'Pain does not change.', 'other_evidence': []})
    entries = [entry('d1', noted()), entry('d2', other)]
    rated = certainty.review(graph(), entries)
    found = discussion.review(entries, rated, {'studies': []}, {}, None)
    assert found['disputed'] and '23a:1' not in discussion.checklist_answers(found)
    html = '\n'.join(discussion.html(found))
    assert 'Each is shown below.' in html and 'Pain may fall a little.' in html and 'Pain does not change.' in html
    assert html.index('Entry d1') < html.index('Entry d2')
    rated['discussion'] = found
    run_dashboard(tmp_path, graph(binding_issues=[], studies=[]), 'S.selected="k";S.certainty.k=' + json.dumps(rated) + r''';
const panel=evidenceSummaryHtml(S.certainty.k);
assert.match(panel,/disagree\. No resolution was recorded\. Each is shown below\./);
assert.match(panel,/data-qa="discussion-d1"[\s\S]*Pain may fall a little\.[\s\S]*data-qa="discussion-d2"[\s\S]*Pain does not change\./);
''')


def test_an_unpinned_rating_is_noted_without_flagging_where_the_finding_appears():
    editions = [{'number': 1, 'sha256': 'a', 'changes': []}]
    found = certainty.review(graph(study_table_editions=editions), [entry('e1', rating(edition=None))])
    assert [f['target']['kind'] for f in found['flags']] == ['certainty']
    assert found['syntheses'][0]['certainty']['look_again'] == [
        'This rating names no study table edition, so later changes to its study cannot be checked.']
    assert found['syntheses'][0]['certainty']['dependents_to_recheck'] == []
    moved = editions + [{'number': 2, 'sha256': 'b', 'changes': [{'study_result_id': 'R2', 'fields': ['value']}]}]
    changed = certainty.review(graph(study_table_editions=moved), [entry('e1', rating(edition='a'))])
    assert {f['target']['kind'] for f in changed['flags']} >= {'certainty', 'claim', 'abstract'}


def test_a_corrected_bias_assessment_flags_the_rating_even_when_no_claim_uses_its_result():
    from canary import assessments
    from test_assessments import synthetic_decision
    first, corrected = synthetic_decision(study='S2', result='R2', edition=None), synthetic_decision(study='S2', result='R2', edition=None)
    corrected['assessment']['evidence'][0]['location'] = 'Results'
    bias = assessments.review({'studies': [{'id': 'S2', 'reports': []}]}, [entry('b1', first), entry('b2', corrected, 'b1')])
    assert bias['studies'][0]['assessments'][0]['changed'] is True
    found = certainty.review(graph(), [entry('e1', rating())], bias)
    assert found['syntheses'][0]['certainty']['bias_changes']
    unpinned = assessments.review({'studies': [{'id': 'S2', 'reports': []}],
                                   'study_table_editions': [{'number': 1, 'sha256': 'a', 'changes': []}]},
                                  [entry('b1', first)])
    assert unpinned['studies'][0]['assessments'][0]['changed'] is False
    assert certainty.review(graph(), [entry('e1', rating())], unpinned)['flags'] == []


def test_a_review_without_syntheses_still_shows_its_discussion_and_a_typed_entry(tmp_path):
    entries = [entry('d1', noted())]
    rated = certainty.review({'syntheses': []}, entries)
    rated['discussion'] = discussion.review(entries, rated, {'studies': []}, {}, None)
    jsonschema.validate(rated['discussion'], discussion.response_schema())
    broken = json.loads(json.dumps(rated['discussion']))
    broken['current'][0]['implications'] = 'Offer it.'
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(broken, discussion.response_schema())
    run_dashboard(tmp_path, {'syntheses': [], 'binding_issues': [], 'studies': []}, 'S.selected="k";S.certainty.k='
                  + json.dumps(rated) + r''';
const panel=evidenceSummaryHtml(S.certainty.k);
assert.match(panel,/0 of 0 outcomes rated/);
assert.match(panel,/Pain may fall a little\./);
assert.equal(evidenceSummaryHtml({syntheses:[],unattached:[],discussion:{current:[],limitations:{evidence:[],review:[]}}}),'');
''')
