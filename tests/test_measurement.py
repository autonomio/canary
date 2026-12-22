import json

import pytest

from canary import measurement, review_decisions

pytest_plugins = ['test_review_decisions_api']

SHA = 'a' * 64
STATEMENT = 'Eradication rose to 86.5% (95% CI 1.04 to 1.34) in 446 children [3], against 86.5% before.'


def claim(claim_id='C1', statement=STATEMENT, anchored=True):
    start = statement.index('1.04')
    envelope = {'scope': {'observed': {'population': 'children'}, 'asserted': {'population': 'children'}},
                'assertion': {'relation': 'causal', 'value': {'type': 'quantitative', 'number': {'decimal': '1.18'}},
                              'uncertainty': {'kind': 'confidence_interval', 'level': '95',
                                              'low': {'decimal': '1.04', 'span': {'start': start, 'end': start + 4, 'text': '1.04'}},
                                              'high': {'decimal': '1.34'}}}}
    return {'claim_id': claim_id, 'statement': statement, 'envelope': envelope if anchored else None,
            'passages': {'R1': {'outcome_result/estimate': {'passage_ids': ['W1-p0001']},
                                'outcome_result/precision/low': {'passage_ids': ['W1-p0002']}}}}


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / 'passages').mkdir()
    rows = [{'id': 'W1-p0001', 'reference_id': 'W1', 'page': 3, 'text': 'RR 1.18'},
            {'id': 'W1-p0002', 'reference_id': 'W1', 'page': 3, 'text': '95% CI 1.04-1.34'}]
    (tmp_path / 'passages' / 'W1.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    return tmp_path


def setup(verdicts, seed=7, claim_ids='canary'):
    return {'edition_number': 1, 'edition_sha256': SHA, 'seed': seed, 'claim_ids': claim_ids, 'verdicts': verdicts}


def verdict(number, occurrence=1, result='pass', claim_id='C1'):
    return {'claim_id': claim_id, 'number': number, 'occurrence': occurrence, 'verdict': result}


def test_each_number_is_named_by_its_text_and_occurrence_and_citations_are_not_numbers():
    found = measurement.numbers(STATEMENT + ' It was 1,250 of 3.2e-4 and 2.1 × 10^5.')
    assert [(n['text'], n['occurrence']) for n in found] == [
        ('86.5', 1), ('95', 1), ('1.04', 1), ('1.34', 1), ('446', 1), ('86.5', 2), ('1,250', 1), ('3.2', 1), ('2.1', 1)]


def test_a_sealed_run_takes_its_passages_from_the_research_view(tmp_path, workspace):
    view = {'answer': {'passages': [{'id': 'W1-p0002', 'reference_id': 'W1', 'page': 4, 'text': 'Sealed 1.04-1.34'}]}}
    sealed = measurement.join({'claims': [claim()]}, tmp_path / 'sealed', setup([]), view=view)
    low = {r['id']: r for r in sealed['rows']}['C1/1.04/1']
    assert low['passages'][0]['text'] == 'Sealed 1.04-1.34' and low['passages'][0]['found']
    assert not {r['id']: r for r in sealed['rows']}['C1/1.04/1']['passages'][1]['found']
    both = measurement.passage_texts(workspace, view)
    assert both['W1-p0002']['text'] == 'Sealed 1.04-1.34' and both['W1-p0001']['text'] == 'RR 1.18'


def test_a_row_carries_its_anchor_scope_passages_and_values_verdict(workspace):
    joined = measurement.join({'claims': [claim()]}, workspace, setup([verdict('1.04'), verdict('86.5', 2, 'fail')]))
    rows = {r['id']: r for r in joined['rows']}
    low = rows['C1/1.04/1']
    assert low['anchor']['path'] == '/assertion/uncertainty/low'
    assert low['anchor']['uncertainty_kind'] == 'confidence_interval' and low['anchor']['relation'] == 'causal'
    assert low['scope'] == {'observed': {'population': 'children'}, 'asserted': {'population': 'children'}}
    assert low['passages'][0] == {'id': 'W1-p0002', 'study_result_id': 'R1', 'field': 'outcome_result/precision/low',
                                  'text': '95% CI 1.04-1.34', 'page': 3, 'found': True}
    assert low['values'] == 'pass' and not low['disagree']
    assert rows['C1/86.5/2']['values'] == 'fail' and rows['C1/86.5/2']['anchor'] is None
    assert not rows['C1/86.5/2']['disagree']
    assert rows['C1/446/1']['values'] is None and rows['C1/446/1']['scope'] is None
    assert not joined['unmatched_verdicts']


def test_a_verdict_naming_no_number_is_listed_and_contribution_ids_map_back(workspace):
    export = {'method_metadata': {'id_map': {'claims': {'C1': 'c1'}}}}
    joined = measurement.join({'claims': [claim()]}, workspace,
                              setup([verdict('1.04', claim_id='c1'), verdict('9.9', claim_id='c1'),
                                     verdict('1.04', claim_id='c7')], claim_ids='contribution'), export)
    assert {r['id']: r['values'] for r in joined['rows']}['C1/1.04/1'] == 'pass'
    assert [(v['number'], v['reason']) for v in joined['unmatched_verdicts']] == [
        ('1.04', 'The contribution names no such claim.'), ('9.9', 'The claim writes no such number.')]


def test_claims_sharing_an_id_are_listed_not_scored(workspace):
    twins = [dict(claim(), claim_occurrence=0), dict(claim(), claim_occurrence=1)]
    joined = measurement.join({'claims': twins}, workspace, setup([]))
    assert joined['rows'] == [] and len(joined['claims_sharing_id']) == 2


def test_the_sample_holds_every_disagreement_and_a_seeded_tenth_of_agreements():
    rows = [{'id': f'C{i}/1/1', 'disagree': i < 3, 'anchor': None} for i in range(25)]
    drawn = measurement.sample(rows, 11)
    assert {'C0/1/1', 'C1/1/1', 'C2/1/1'} <= set(drawn) and len(drawn) == 3 + 3
    assert drawn == measurement.sample(list(reversed(rows)), 11)


def test_the_anchored_and_unanchored_agreeing_rows_are_drawn_and_weighted_apart():
    rows = [{'id': f'C{i}/1/1', 'disagree': False, 'values': 'pass',
             'anchor': {'path': '/assertion/value/number'} if i == 0 else None} for i in range(10)]
    for seed in range(20):
        drawn = measurement.sample(rows, seed)
        assert 'C0/1/1' in drawn and len(drawn) == 2, seed
        found = measurement.result(rows, {i: score(role='wrong') if i == 'C0/1/1' else score() for i in drawn}, drawn,
                                   setup([]), {'sha256': SHA})
        assert found['agreeing_weights'] == {'anchored': '1', 'unanchored': '9'}
        assert found['envelope_errors'] == {'count': '1', 'rate': '1', 'percent': '100.00'}
        assert found['outcome'] == 'fail' and found['values_check']['retired_for'] == 0


def score(value='right', role='right', scope='fine', invented=False):
    return {'edition_sha256': SHA, 'value': value, 'role': role, 'scope': scope, 'invented': invented}


def rows_for(agreeing, disagreeing):
    rows = [{'id': f'A{i}/1/1', 'disagree': False, 'anchor': {'path': '/assertion/value/number'}, 'values': 'pass'}
            for i in range(agreeing)]
    rows += [{'id': f'D{i}/1/1', 'disagree': True, 'anchor': None, 'values': 'pass'} for i in range(disagreeing)]
    return rows


def test_errors_are_estimated_by_weighting_the_agreeing_sample():
    rows = rows_for(20, 2)
    drawn = ['A0/1/1', 'A1/1/1', 'D0/1/1', 'D1/1/1']
    scored = {'A0/1/1': score(role='wrong'), 'A1/1/1': score(), 'D0/1/1': score(value='wrong'), 'D1/1/1': score()}
    found = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert found['agreeing_weights'] == {'anchored': '10', 'unanchored': '0'}
    assert found['values_check']['errors_on_unanchored'] == {'count': '1', 'rate': '1/2', 'percent': '50.00'}
    assert found['envelope_errors']['count'] == '10' and found['values_errors']['count'] == '0', \
        'the unanchored D0 that Values passes wrongly is the Values check\'s concern, outside what the envelopes answer for'
    assert found['confirmed_envelope_errors'] == ['A0/1/1']
    assert found['outcome'] == 'fail' and not found['checks']['errors_within_margin']


def test_the_envelopes_pass_only_within_the_margin_with_nothing_invented_or_strengthened():
    rows = rows_for(10, 1)
    rows[-1].update(anchor={'path': '/assertion/value/number'}, values='fail')
    drawn = ['A0/1/1', 'D0/1/1']
    scored = {'A0/1/1': score(), 'D0/1/1': score()}
    passed = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert passed['outcome'] == 'pass' and passed['anchored'] == 11 and passed['values_covered'] == 11
    assert {k: passed['values_check'][k] for k in ('retired_for', 'kept_for')} == {'retired_for': 11, 'kept_for': 0}
    rows[-1].update(anchor=None, values='pass')
    short = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert short['outcome'] == 'pass' and short['checks'] == {'errors_within_margin': True, 'no_number_invented': True,
                                                              'no_scope_strengthened': True}, \
        'coverage is reported, never a pass condition'
    assert short['anchored'] == 10 and short['values_covered'] == 11
    assert {k: short['values_check'][k] for k in ('retired_for', 'kept_for')} == {'retired_for': 10, 'kept_for': 1}
    assert short['margin'] == '1/10'
    for bad, check in ((score(invented=True), 'no_number_invented'), (score(scope='strengthened'), 'no_scope_strengthened')):
        found = measurement.result(rows, dict(scored, **{'A0/1/1': bad}), drawn, setup([]), {'sha256': SHA})
        assert found['outcome'] == 'fail' and found['checks'][check] is False


def test_both_error_counts_and_the_margin_take_only_the_anchored_numbers():
    rows = rows_for(3, 0) + [{'id': f'U{i}/1/1', 'disagree': True, 'anchor': None, 'values': 'pass'} for i in range(97)]
    drawn = [r['id'] for r in rows]
    scored = {i: score() for i in drawn}
    scored.update({'U0/1/1': score(value='wrong'), 'U1/1/1': score(invented=True), 'A0/1/1': score(value='wrong')})
    found = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert found['values_errors']['count'] == '1' and found['envelope_errors']['count'] == '1'
    assert found['margin'] == '3/100' and found['envelope_errors']['rate'] == '1/3'
    assert found['unanchored_invented'] == ['U1/1/1'] and found['checks']['no_number_invented'] is True
    assert found['outcome'] == 'pass' and found['values_check'] == {
        'retired_for': 3, 'kept_for': 97, 'errors_on_unanchored': {'count': '2', 'rate': '2/97', 'percent': '2.06'}}
    scored['A1/1/1'] = score(role='wrong')
    failed = measurement.result(rows, scored, drawn, setup([]), {'sha256': SHA})
    assert failed['outcome'] == 'fail' and failed['values_check']['retired_for'] == 0 and failed['values_check']['kept_for'] == 100
    nothing = measurement.result(rows_for(0, 2), {'D0/1/1': score(), 'D1/1/1': score()}, ['D0/1/1', 'D1/1/1'], setup([]),
                                 {'sha256': SHA})
    assert nothing['anchored'] == 0 and nothing['values_check']['retired_for'] == 0 and nothing['margin'] == '0'


def test_unscored_rows_leave_the_result_incomplete_and_a_new_edition_is_named():
    rows = rows_for(10, 1)
    assert measurement.result(rows, {}, ['A0/1/1', 'D0/1/1'], setup([]), {'sha256': SHA})['outcome'] == 'incomplete'
    assert measurement.result(rows, {}, ['A0/1/1'], setup([]), {'sha256': 'b' * 64})['outcome'] == 'edition_changed'


def decision(subject, body):
    return {'subject_id': subject, 'subject': subject, 'judgement': 'Scored against the source.', 'status': 'accepted',
            'reason': 'Measurement.', 'evidence': ['W1-p0001'],
            'proposed_by': None, 'checked_by': None,
            'decided_by': {'kind': 'person', 'name': 'A. Reviewer', 'role': 'scorer', 'identity': 'self_declared'},
            'measurement': body}


def test_setups_and_scores_are_review_decisions():
    review_decisions.validate(decision('measurement:setup', setup([verdict('1.04')])))
    review_decisions.validate(decision('measurement:C1/1.04/1', score()))
    review_decisions.validate(decision('measurement:C1/1,250/2', score(role='no_envelope_value', scope='no_envelope_value')))
    for subject, body in (('measurement:C1/1.04', score()), ('measurement:setup', score()),
                          ('measurement:C1/1.04/1', setup([])), ('measurement:C1/1.04/1', dict(score(), value='maybe')),
                          ('measurement:setup', setup([verdict('1.04'), verdict('1.04')]))):
        with pytest.raises(ValueError):
            review_decisions.validate(decision(subject, body))


def test_the_api_mcp_and_cli_set_up_score_and_report_the_measurement(tmp_path, review_client, monkeypatch, capsys):
    import httpx
    import jsonschema
    from test_verified_exports import finish

    from canary import api_contract, cli, command_client, mcp_server, runs
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    finish(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = '/api/runs/' + key
    listed = mcp_server.tool_catalog(api_contract.document())['canary_measurement']
    assert listed['path'].replace('{key}', key) == route + '/measurement'
    assert client.get(route + '/measurement').json()['code'] == 'envelopes_not_built'
    client.post(route + '/claim-envelopes/rebuild', json={})
    empty = client.get(route + '/measurement').json()
    jsonschema.validate(empty, listed['tool'].outputSchema)
    assert empty['state'] == 'not_started'
    from test_contribution_editions import correction, revised
    last = client.get(route + '/review-decisions').json()['last_entry']
    posted = client.post(route + '/review-decisions', json={
        'request_id': 'r1', 'expected_last_entry': last,
        'decision': correction('86.5%', revised('Eradication rose to 86.5% (95% CI 1.04 to 1.34) in 446 children.'))})
    assert posted.status_code == 200, posted.json()
    assert client.post(route + '/claim-envelopes/rebuild', json={}).json()['edition']['number'] == 2
    statement = client.get(route + '/claim-envelopes').json()['claims'][0]['statement']
    found = measurement.numbers(statement)
    assert found, statement
    from canary import bundle_connectors
    monkeypatch.setattr(bundle_connectors, 'export', lambda *a, **kw: pytest.fail('Measurement tried to download the contribution'))
    values = tmp_path / 'values.json'
    values.write_text(json.dumps({'claim_ids': 'contribution', 'verdicts': [
        {'claim_id': 'c1', 'number': found[0]['text'], 'occurrence': 1, 'verdict': 'pass'},
        {'claim_id': 'c9', 'number': '1', 'occurrence': 1, 'verdict': 'fail'}]}))
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client',
                        lambda **options: real(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)))
    person = ['--by', 'A. Reviewer', '--role', 'scorer', '--port', '8789']
    assert cli.main(['measurement', key, '--setup', str(values), '--seed', '3', *person]) == 0
    capsys.readouterr()
    started = client.get(route + '/measurement').json()
    jsonschema.validate(started, listed['tool'].outputSchema)
    assert started['state'] == 'started' and started['seed'] == 3
    assert started['scored_edition'] == {k: started['edition'][k] for k in ('number', 'sha256')}
    assert started['scored_edition']['number'] == 2
    assert [r['id'] for r in started['rows']] == ['C1/86.5/1', 'C1/95/1', 'C1/1.04/1', 'C1/1.34/1', 'C1/446/1']
    first = next(r for r in started['rows'] if r['number']['text'] == found[0]['text'])
    assert first['values'] == 'pass' and first['claim_id'] == 'C1'
    assert [v['claim_id'] for v in started['unmatched_verdicts']] == ['c9']
    assert started['result']['outcome'] == 'incomplete' and started['result']['unscored'] == started['sample']
    model = {'kind': 'software', 'name': 'scorer-model', 'model_version': 'scorer-model', 'prompt_reference': 'row form'}
    last = client.get(route + '/review-decisions').json()['last_entry']
    proposal = client.post(route + '/review-decisions', json={'request_id': 's1', 'expected_last_entry': last, 'decision': {
        'subject': 'measurement:' + started['sample'][0], 'subject_id': 'measurement:' + started['sample'][0],
        'judgement': 'value right', 'status': 'proposed', 'reason': 'Read against the passage.', 'evidence': ['p1'],
        'proposed_by': model, 'decided_by': None, 'checked_by': None,
        'measurement': {'edition_sha256': started['scored_edition']['sha256'], 'value': 'right',
                        'role': 'no_envelope_value', 'scope': 'no_envelope_value', 'invented': False}}})
    assert proposal.status_code == 200, proposal.json()
    by_software = client.get(route + '/measurement').json()
    jsonschema.validate(by_software, listed['tool'].outputSchema)
    assert by_software['result']['scored_by'] == {'by': 'software', 'label': 'scored by software', 'person': 0,
                                                  'software': 1, 'models': ['scorer-model']}
    assert next(r for r in by_software['rows'] if r['id'] == started['sample'][0])['scored_by'] == model
    for row_id in started['sample']:
        assert cli.main(['measurement', key, '--score', row_id, '--value', 'right', '--number-role', 'no_envelope_value',
                         '--scope', 'no_envelope_value', *person]) == 0
    capsys.readouterr()
    scored = client.get(route + '/measurement').json()
    assert scored['result']['unscored'] == [] and scored['result']['outcome'] in ('pass', 'fail')
    assert scored['result']['scored_by'] == {'by': 'person', 'label': 'scored by a person', 'person': len(scored['sample']),
                                             'software': 0, 'models': []}
    assert all(r['score'] is not None for r in scored['rows'] if r['sampled'])
    assert cli.main(['measurement', key, '--port', '8789']) == 0
    assert json.loads(capsys.readouterr().out)['result'] == scored['result']
    assert cli.main(['measurement', key, '--score', 'C1/404/9', '--value', 'right', '--number-role', 'right',
                     '--scope', 'fine', *person]) == 1
    assert client.get('/api/runs/missing/measurement').status_code == 404


def test_the_dashboard_shows_the_result_and_a_scoring_form_for_each_sampled_number(tmp_path, workspace):
    from test_coverage_evidence_ui import run_dashboard
    chosen = setup([verdict('1.04', result='fail'), verdict('86.5')])
    joined = measurement.join({'claims': [claim()]}, workspace, chosen)
    drawn = measurement.sample(joined['rows'], 7)
    for row in joined['rows']:
        row.update(sampled=row['id'] in drawn, score=None)
    found = {'state': 'started', 'seed': 7, 'scored_edition': {'number': 2, 'sha256': SHA},
             'edition': {'number': 2, 'sha256': SHA}, 'rows': joined['rows'], 'sample': drawn,
             'unmatched_verdicts': [dict(verdict('9.9'), reason='The claim writes no such number.')],
             'claims_sharing_id': [], 'result': measurement.result(joined['rows'], {}, drawn, chosen, {'sha256': SHA})}
    view = {'answer': {'references': [{'paper': {'authors': ['Stephen B. Freedman'], 'year': 2018}}]}}
    cited = 'Freedman (2019) found fewer admissions.'
    found['dropped'] = measurement.join({'claims': [{'claim_id': 'C9', 'statement': cited, 'envelope': {}, 'origins': {}}]},
                                        workspace, None, None, view)['dropped']
    assert found['dropped'][0]['cites'] == {'surname': 'Freedman', 'years': [2018]}
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.measurement.k=' + json.dumps(found) + r''';
const html=measurementHtml();
assert.match(html,/1 numbers that name something or describe the run, not measured<\/summary>.*leave both sides of the coverage counts/s);
assert.match(html,/<code>C9\/2019\/1<\/code> · publication year · cites Freedman 2018 \(a year off, as online and print years can differ\)/);
assert.match(html,/Measurement · <span class="badge">Scoring incomplete<\/span> · 0 of \d+ sampled numbers scored/);
assert.match(html,/edition 2 · <code>aaaaaaaaaaaa<\/code>/);
assert.match(html,new RegExp(`Margin<\\/dt><dd>${Number(S.measurement.k.result.margin.split('/').reduce((a,b)=>a/b))} numbers \\(1% of ${S.measurement.k.result.anchored} anchored\\)`));
assert.match(html,/covered by Values · coverage is reported, not judged/);
assert.match(html,/data-qa="measure-values-check">keeps running on all 6 numbers until the envelopes pass/);
assert.match(html,/On the anchored numbers, envelope errors are within Values errors plus 1% of the anchored numbers/);
assert.doesNotMatch(html,/at least as many numbers as Values covers/);
assert.doesNotMatch(html,/measure-nothing-anchored/);
const bare=JSON.parse(JSON.stringify(S.measurement.k)); bare.result.anchored=0; bare.result.values_check={retired_for:0,kept_for:6,errors_on_unanchored:{count:'2',rate:'1/3',percent:'33.33'}}; S.measurement.k=bare;
const none=measurementHtml();
assert.match(none,/data-qa="measure-nothing-anchored">The envelopes anchor no number, so the checks judge nothing and retire nothing/);
assert.match(none,/keeps running on all 6 numbers · 2 estimated Values errors on the unanchored numbers, which judge nothing here/);
assert.match(html,/1 Values verdicts name no number/);
assert.match(html,/data-row="C1\/1\.04\/1"/);
assert.match(html,/the lower bound of the uncertainty <code>1\.04<\/code> · confidence interval · causal/);
assert.match(html,/95% CI <mark>1\.04<\/mark> to 1\.34/);
assert.match(html,/name="score-role" value="wrong"/);
assert.match(html,/<blockquote>95% CI 1\.04-1\.34<\/blockquote>/);
S.measureFilter='all';
assert.match(measurementHtml(),/No envelope value, so role and scope are not scored\./);
S.measurement.k={state:'not_started', edition:{number:2, sha256:'ab'.repeat(32)}, reason:'x'};
assert.match(measurementHtml(),/Measurement · not started<\/summary>.*pinned to contribution edition 2 <code>abababababab<\/code>/s);
assert.match(measurementHtml(),/<form class="measure-setup">/);
S.measurement.k={error:'Claim envelopes are built from a finished research bundle'};
assert.match(measurementHtml(),/Measurement · <span class="muted">Claim envelopes are built/);
''')


def test_numbers_that_name_something_are_dropped_by_a_stated_rule():
    from canary.measurement import name_number, numbers
    statement = ("In Üstündağ et al.'s 2017 trial and Wang 2024's arms, B. lactis B94 with carbon-14 breath tests (Table 3) "
                 'gave 2017 mg in 2016 patients, 92.1% in 2019, and a 2020% rise.')
    found = {(n['text'], n['occurrence']): name_number(statement, n['start'], n['end']) for n in numbers(statement)}
    assert found == {('2017', 1): 'publication year', ('2024', 1): 'publication year', ('94', 1): 'strain or product code',
                     ('14', 1): 'isotope label', ('3', 1): 'table or figure label', ('2017', 2): None, ('2016', 1): None,
                     ('92.1', 1): None, ('2019', 1): None, ('2020', 1): None}


def test_dropped_numbers_are_listed_with_their_reason_and_anchors_are_counted_by_origin(tmp_path):
    from canary import measurement
    statement = '(Wang 2024) gave 18/20 versus 19/20 at week 6.'
    envelope = {'assertion': {'value': {'type': 'group_comparison', 'outcome_kind': 'binary', 'groups': [
        {'role': 'intervention', 'events': {'decimal': '18', 'span': {'start': 17, 'end': 19, 'text': '18'}}}]}},
        'scope': {'asserted': {'quantities': [{'kind': 'duration', 'unit': 'weeks', 'value': {
            'decimal': '6', 'span': {'start': 44, 'end': 45, 'text': '6'}}}]}}}
    origins = {'/assertion/value/groups/0/events': 'text_checked', '/scope/asserted/quantities/0/value': 'claim_field'}
    joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': envelope, 'origins': origins}]},
                              tmp_path, None)
    assert joined['dropped'] == [{'id': 'C1/2024/1', 'claim_id': 'C1', 'number': measurement.numbers(statement)[0],
                                  'reason': 'publication year', 'context': '(Wang 2024) gave 18/20 ve', 'values': None}]
    anchors = {r['id']: r['anchor'] for r in joined['rows']}
    assert anchors['C1/18/1']['origin'] == 'text_checked' and anchors['C1/6/1']['path'] == '/scope/asserted/quantities/0/value'
    setup = {'edition_sha256': 'a' * 64}
    found = measurement.result(joined['rows'], {}, measurement.sample(joined['rows'], 1), setup, {'sha256': 'a' * 64})
    assert found['anchored'] == 2 and found['anchored_by_origin'] == {'result_field': 0, 'claim_field': 1, 'text_checked': 1}


def test_a_setup_proposed_by_software_waits_for_a_person_to_accept_it(workspace):
    software = {'kind': 'software', 'name': 'canary', 'model_version': 'none', 'prompt_reference': 'number check'}
    decision = {'subject': 'measurement:setup', 'subject_id': 'measurement:setup', 'judgement': 'Measure edition 1',
                'status': 'proposed', 'reason': 'Values verdicts.', 'evidence': ['values.json'], 'proposed_by': software,
                'decided_by': None, 'checked_by': None, 'measurement': setup([verdict('86.5')])}
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    proposed = [{'id': 'e1', 'replaces': None, 'decision': decision}]
    waiting = measurement.read(envelopes, workspace, proposed)
    assert waiting['state'] == 'not_started' and waiting['proposed_setup'] == {'entry_id': 'e1', 'decision': decision}
    person = {'kind': 'person', 'name': 'A. Reviewer', 'role': 'scorer', 'identity': 'self_declared'}
    accepted = proposed + [{'id': 'e2', 'replaces': 'e1', 'decision': dict(decision, status='accepted', decided_by=person)}]
    found = measurement.read(envelopes, workspace, accepted)
    assert found['state'] == 'started' and found['setup_entry'] == 'e2' and found['proposed_setup'] is None


def test_the_dashboard_says_who_scored_offers_a_proposed_setup_and_flags_old_envelopes(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    software = {'kind': 'software', 'name': 'scorer-model', 'model_version': 'v', 'prompt_reference': 'row form'}
    proposed = {'entry_id': 'e1', 'decision': {'judgement': 'Measure edition 2 with seed 411', 'reason': 'Values verdicts.',
                                               'evidence': ['values.json'], 'proposed_by': software}}
    envelopes = {'protocol': '1.4', 'counts': {'claims': 1, 'with_envelope': 1, 'values': 1, 'values_without_span': 0,
                                                'with_issues': 0}, 'edition': {'number': 2, 'sha256': SHA},
                 'built': {'builder_sha256': 'b' * 64, 'current_builder_sha256': 'c' * 64, 'older_builder': True,
                           'decisions_since': ['x'], 'latest_edition': 3}}
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.envelopes.k=' + json.dumps(envelopes) + '; S.measurement.k=' + json.dumps(
        {'state': 'not_started', 'edition': {'number': 2, 'sha256': SHA}, 'proposed_setup': proposed}) + r''';
const stale=envelopesHtml();
assert.match(stale,/Contribution edition 3 has no envelopes yet; these are edition 2’s\./);
assert.match(stale,/Envelopes may be out of date: built by older code <code>bbbbbbbbbbbb<\/code>; the current code is <code>cccccccccccc<\/code>\./);
assert.match(stale,/1 decision that can change an envelope was recorded since they were built\./);
assert.match(stale,/data-rebuild-envelopes/);
S.envelopes.k={error:'No claim envelopes are stored for this run yet; rebuild them to store them', code:'envelopes_not_built'};
assert.match(envelopesHtml(),/data-rebuild-envelopes/);
const html=measurementHtml();
assert.match(html,/Setup proposed by software<\/strong> \(<code>scorer-model<\/code>\): Measure edition 2 with seed 411\./);
assert.match(html,/form class="measure-accept" data-entry="e1"/);
assert.match(measureScorer({kind:'software', name:'scorer-model'}),/Scored by software: <code>scorer-model<\/code>/);
S.measurement.k={state:'started', seed:411, scored_edition:{number:2, sha256:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'}, edition:{number:2, sha256:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'}, rows:[], sample:[], unmatched_verdicts:[], claims_sharing_id:[], result:{outcome:'fail', checks:{}, numbers:1, anchored:1, values_covered:1, envelope_errors:{count:'0', percent:'0'}, values_errors:{count:'0', percent:'0'}, margin:'0', agreeing_weights:{anchored:'1', unanchored:'0'}, confirmed_envelope_errors:[], invented:[], strengthened:[], scored_by:{by:'software', label:'scored by software', person:0, software:26, models:['scorer-model']}}};
assert.match(measurementHtml(),/<span class="badge attention" data-qa="scored-by-software">Scored by software<\/span>/);
assert.match(measurementHtml(),/every disagreement, a tenth of the agreeing anchored numbers, each counting 1 · seed 411/);
assert.doesNotMatch(measurementHtml(),/agreeing unanchored numbers/);
assert.match(measureScoredBy({by:'software', person:0, software:26, models:['scorer-model']}),/Software · 0 by a person · 26 by software \(<code>scorer-model<\/code>\)/);
''')


def test_a_software_proposal_counts_for_nothing_outside_the_measurement(tmp_path):
    import test_assessments
    import test_certainty
    from test_contribution_editions import correction, editions, record, revised
    from test_verified_exports import finish

    from canary import assessments, certainty
    software = test_assessments.SOFTWARE
    graph = {'studies': [{'id': 'S1', 'citation': 'Synthetic 2020', 'reports': []}],
             'study_results': [{'id': 'R1', 'study_id': 'S1'}], 'claims': [{'id': 'C1', 'study_result_ids': ['R1']}],
             'syntheses': [{'id': 'Y1', 'study_result_ids': ['R1']}],
             'study_table_editions': [{'number': 1, 'sha256': 'a', 'changes': []}]}
    proposal = dict(test_assessments.synthetic_decision(), status='proposed', proposed_by=software, decided_by=None)
    [subject] = assessments.review(graph, [test_assessments.entry('p1', proposal)])['studies'][0]['assessments']
    assert subject['current'] == [] and [p['counts_as_review_assessment'] for p in subject['proposals']] == [False]
    rating = dict(test_certainty.rating(), status='proposed', proposed_by=software, decided_by=None)
    rated = certainty.review(test_certainty.graph(), [test_certainty.entry('p1', rating)])
    assert rated['counts']['rated'] == 0 and rated['counts']['proposals_not_checked'] == 1
    finish(tmp_path)
    record(tmp_path, correction('Corrected value', revised(), status='proposed') | {'proposed_by': software, 'decided_by': None})
    assert editions(tmp_path) == []


def test_a_score_counts_only_for_the_edition_set_up_so_a_later_software_score_is_not_shadowed(workspace):
    software = {'kind': 'software', 'name': 'claude-opus-5-5', 'model_version': 'claude-opus-5-5',
                'prompt_reference': 'measurement trial'}
    later = dict(setup([verdict('1.04')]), edition_number=2, edition_sha256='b' * 64)
    envelopes = {'claims': [claim()], 'edition': {'number': 2, 'sha256': 'b' * 64}}
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:C1/1.04/1', score(value='wrong'))},
               {'id': 'e2', 'replaces': None, 'decision': decision('measurement:setup', later)},
               {'id': 'e3', 'replaces': None,
                'decision': dict(decision('measurement:C1/1.04/1', dict(score(), edition_sha256='b' * 64)),
                                 status='proposed', proposed_by=software, decided_by=None)}]
    rows = {r['id']: r for r in measurement.read(envelopes, workspace, entries)['rows']}
    assert rows['C1/1.04/1']['score']['value'] == 'right' and rows['C1/1.04/1']['score_entry'] == 'e3'
    assert rows['C1/1.04/1']['scored_by'] == software


def test_a_later_edition_without_envelopes_leaves_the_measurement_on_an_old_edition():
    rows = rows_for(10, 1)
    assert measurement.result(rows, {}, ['A0/1/1'], setup([]), {'sha256': SHA}, latest_edition=1)['outcome'] != 'edition_changed'
    assert measurement.result(rows, {}, ['A0/1/1'], setup([]), {'sha256': SHA}, latest_edition=2)['outcome'] == 'edition_changed'


def test_unreadable_passages_and_decisions_are_listed_rather_than_failing_the_measurement(workspace):
    with (workspace / 'passages' / 'W1.jsonl').open('a') as handle:
        handle.write('{"page": 4}\nnot json\n')
    unreadable = []
    found = measurement.passage_texts(workspace, unreadable=unreadable)
    assert set(found) == {'W1-p0001', 'W1-p0002'} and unreadable == [{'file': 'W1.jsonl', 'line': 3},
                                                                       {'file': 'W1.jsonl', 'line': 4}]
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:setup', setup([verdict('1.04')]))},
               {'id': 'e2', 'replaces': None, 'decision': decision('measurement:C1/1.04/1', {'value': 'right'})}]
    read = measurement.read({'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}, workspace, entries)
    assert [u['entry_id'] for u in read['unreadable_decisions']] == ['e2']
    assert read['unreadable_passages'] == unreadable


def test_a_year_after_a_capitalised_ordinary_word_is_a_number_not_a_publication_year():
    from canary.measurement import name_number, numbers
    for statement in ('Among 1999 adults, eradication rose.', 'In 2019, eradication rose.', 'Total 2016 enrolled.'):
        assert [name_number(statement, n['start'], n['end']) for n in numbers(statement)] == [None]
    assert name_number('Smith 2019 found it.', 6, 10) is None
    for statement in ('(Smith 2019) found it.', "Smith 2019's trial found it.", 'As Smith et al. 2019 found.'):
        [year] = [n for n in numbers(statement) if n['text'] == '2019']
        assert name_number(statement, year['start'], year['end']) == 'publication year'


def test_a_year_after_a_single_letter_or_before_units_or_trials_is_not_a_publication_year():
    from canary.measurement import name_number, numbers
    for statement in ('Vitamin D 2000 units daily.', 'Since 2010 trials grew.'):
        assert [name_number(statement, n['start'], n['end']) for n in numbers(statement)] == [None]


def test_a_passage_line_that_is_not_utf8_is_listed_and_the_rest_are_read(workspace):
    with (workspace / 'passages' / 'W1.jsonl').open('ab') as handle:
        handle.write(b'{"id": "W1-p0003", "text": "\xff"}\n')
    unreadable = []
    assert set(measurement.passage_texts(workspace, unreadable=unreadable)) == {'W1-p0001', 'W1-p0002'}
    assert unreadable == [{'file': 'W1.jsonl', 'line': 3}]


def test_a_score_that_contradicts_whether_its_row_is_anchored_is_listed_not_counted(workspace):
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:setup', setup([verdict('1.04')]))},
               {'id': 'e2', 'replaces': None,
                'decision': decision('measurement:C1/1.04/1', score(role='no_envelope_value', scope='no_envelope_value'))},
               {'id': 'e3', 'replaces': None, 'decision': decision('measurement:C1/446/1', score())}]
    read = measurement.read({'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}, workspace, entries)
    assert [u['entry_id'] for u in read['unreadable_decisions']] == ['e2', 'e3']
    assert all(r['score'] is None for r in read['rows'])


def test_the_cli_refuses_a_contradicting_score_and_replaces_the_earlier_one():
    from argparse import Namespace

    from canary import measurement_cli
    sent = []
    found = {'state': 'started', 'last_entry': 'h7', 'scored_edition': {'number': 1, 'sha256': SHA},
             'rows': [{'id': 'C1/1.04/1', 'anchor': {'path': '/x'}, 'passages': [], 'score_entry': 'e2'}]}

    def request(method, path, json=None):
        if method == 'POST':
            sent.append(json)
            return {'last_entry': 'h8'}
        return found
    args = Namespace(key='k', setup=None, seed=None, builder_model=None, run_scorer=False, score='C1/1.04/1',
                     value='right', number_role='right', scope='fine', invented=False, evidence=None, reason=None, by='A. Reviewer', role='scorer')
    measurement_cli.run(args, request)
    assert sent[0]['replaces'] == 'e2' and sent[0]['expected_last_entry'] == 'h7'
    with pytest.raises(ValueError, match='envelope value'):
        measurement_cli.run(Namespace(**{**vars(args), 'number_role': 'no_envelope_value', 'scope': 'no_envelope_value'}),
                            request)


def test_a_number_written_with_a_bare_decimal_point_is_a_row():
    assert [(n['text'], n['occurrence']) for n in measurement.numbers('It held (p = .03).')] == [('.03', 1)]
    review_decisions.validate(decision('measurement:C1/.03/1', score(role='no_envelope_value', scope='no_envelope_value')))


def test_decisions_that_stand_side_by_side_are_listed(workspace):
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:setup', setup([verdict('1.04')]))},
               {'id': 'e2', 'replaces': None, 'decision': decision('measurement:setup', setup([verdict('1.04')], seed=8))}]
    read = measurement.read({'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}, workspace, entries)
    assert read['standing_conflicts'] == [{'subject_id': 'measurement:setup', 'entry_ids': ['e1', 'e2']}]
    assert read['seed'] == 8


def test_the_cli_records_a_setup_only_for_the_edition_with_envelopes_and_replaces_the_earlier_one(tmp_path):
    from argparse import Namespace

    from canary import measurement_cli
    values = tmp_path / 'values.json'
    values.write_text(json.dumps({'claim_ids': 'canary', 'verdicts': []}))
    sent = []
    found = {'state': 'started', 'setup_entry': 'e1', 'last_entry': 'h3', 'edition': {'number': 2, 'sha256': SHA},
             'built': {'latest_edition': 2}}

    def request(method, path, json=None):
        if method == 'POST':
            sent.append(json)
            return {'last_entry': 'h4'}
        return found
    args = Namespace(key='k', setup=str(values), seed=3, score=None, by='A. Reviewer', role='scorer',
                     builder_model=None, run_scorer=False)
    measurement_cli.run(args, request)
    assert sent[0]['replaces'] == 'e1' and sent[0]['decision']['measurement']['edition_number'] == 2
    found['built'] = {'latest_edition': 3}
    with pytest.raises(ValueError, match='rebuild'):
        measurement_cli.run(args, request)


def test_a_score_from_an_earlier_edition_is_no_conflict_with_one_for_the_edition_set_up(workspace):
    later = dict(setup([verdict('1.04')]), edition_number=2, edition_sha256='b' * 64)
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:C1/1.04/1', score(value='wrong'))},
               {'id': 'e2', 'replaces': None, 'decision': decision('measurement:setup', later)},
               {'id': 'e3', 'replaces': None,
                'decision': decision('measurement:C1/1.04/1', dict(score(), edition_sha256='b' * 64))}]
    read = measurement.read({'claims': [claim()], 'edition': {'number': 2, 'sha256': 'b' * 64}}, workspace, entries)
    assert read['standing_conflicts'] == [] and {r['id']: r['score_entry'] for r in read['rows']}['C1/1.04/1'] == 'e3'


def test_a_year_is_a_publication_year_only_in_a_citation():
    from canary.measurement import name_number, numbers
    for statement in ('Patients 2000, of whom', 'Placebo 2000)', 'At Week 1999.', 'out of Placebo 1980; Drug 2010.'):
        assert {name_number(statement, n['start'], n['end']) for n in numbers(statement)} == {None}
    for statement in ('(see Wang 2024)', 'as shown (Smith et al. 2019)'):
        [year] = numbers(statement)
        assert name_number(statement, year['start'], year['end']) == 'publication year'


def test_a_later_software_score_does_not_outrank_a_score_a_person_accepted(workspace):
    software = {'kind': 'software', 'name': 'scorer-model', 'model_version': 'v', 'prompt_reference': 'row form'}
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:setup', setup([verdict('1.04')]))},
               {'id': 'e2', 'replaces': None, 'decision': decision('measurement:C1/1.04/1', score())},
               {'id': 'e3', 'replaces': None,
                'decision': dict(decision('measurement:C1/1.04/1', score(value='wrong')), status='proposed',
                                 proposed_by=software, decided_by=None)}]
    read = measurement.read({'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}, workspace, entries)
    assert {r['id']: r['score_entry'] for r in read['rows']}['C1/1.04/1'] == 'e2'


def test_a_year_after_the_first_author_of_one_of_the_runs_references_is_a_publication_year(tmp_path):
    view = {'answer': {'references': [{'paper': {'authors': ['Gonca Üstündağ', 'A. Other'], 'year': 2017}},
                                      {'paper': {'authors': ['Shafaghi, Afshin'], 'year': 2016}},
                                      {'paper': {'authors': [], 'year': 2020}}, {'paper': None}]}}
    works = measurement.cited_works(view)
    assert works == {('ustundag', 2017), ('shafaghi', 2016)}
    statement = 'Three reports—Ustundag 2017 in Turkish children, Shafaghi 2016 in Iranian patients, Placebo 2016 overall.'
    reasons = [measurement.name_number(statement, n['start'], n['end'], works) for n in measurement.numbers(statement)]
    assert reasons == ['publication year', 'publication year', None]
    joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': {}, 'origins': {}}]},
                              tmp_path, None, None, view)
    assert [d['id'] for d in joined['dropped']] == ['C1/2017/1', 'C1/2016/1'] and [r['id'] for r in joined['rows']] == ['C1/2016/2']
    assert measurement.name_number('Shafaghi 2016 in Iran', 9, 13) is None


def test_every_kind_of_dropped_number_is_read_with_references_and_surnames_are_keyed_as_cited(tmp_path):
    works = frozenset({('smith', 2016)})
    for statement, reason in (('See Table 2.1 for details.', 'table or figure label'),
                              ('Figure 1,000 shows it.', 'table or figure label'),
                              ('A carbon-13 breath test.', 'isotope label'), ('Strain B94 was used.', 'strain or product code')):
        [number] = [n for n in measurement.numbers(statement)]
        assert measurement.name_number(statement, number['start'], number['end'], works) == reason, statement
    assert measurement.surnames('van Beethoven, L.') == {'van', 'beethoven'}
    assert measurement.surnames('John Smith Jr.') == {'smith'} and measurement.surnames('Wang XY') == {'wang', 'xy'}
    assert measurement.surnames('Wang X.') == {'wang', 'x'} and measurement.surnames('Banu Nursoy Şirvan') == {'sirvan'}
    assert measurement.surnames('Wei LI') == {'wei', 'li'} and measurement.surnames('A. Young') == {'young'}
    assert measurement.surnames("Sean O'Brien") == {"o'brien"} == {measurement._folded('O\u2019Brien')}
    assert measurement.surnames('van der Berg, Jan') == {'van', 'der', 'berg'}
    assert measurement.surnames('Søren Østergaard') == {'ostergaard'}
    dated = 'Patients enrolled from May 2016 to 2018.'
    [year, _] = measurement.numbers(dated)
    assert measurement.name_number(dated, year['start'], year['end'], frozenset({('may', 2016)})) is None
    for broken in ('a view', {'answer': {'references': 5}}, {'answer': {'references': [5, {'paper': 'x'}]}},
                   {'answer': {'passages': 5}}):
        assert measurement.cited_works(broken) == frozenset()
        assert measurement.passage_texts(tmp_path, broken) == {}
    view = {'answer': {'references': [{'paper': {'authors': ['van Beethoven, L.'], 'year': 2016}},
                                      {'paper': {'authors': ['Wang X'], 'year': True}}]}}
    works = measurement.cited_works(view)
    assert works == {('van', 2016), ('beethoven', 2016)}
    statement = 'van Beethoven 2016 found more.'
    [year] = measurement.numbers(statement)
    assert measurement.name_number(statement, year['start'], year['end'], works) == 'publication year'


def test_a_year_after_a_surname_with_an_apostrophe_is_a_publication_year(tmp_path):
    view = {'answer': {'references': [{'paper': {'authors': ["Sean O'Brien"], 'year': 2016}}]}}
    for statement in ("O'Brien 2016 in Irish adults found more.", 'O\u2019Brien 2016 in Irish adults found more.'):
        joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': {}, 'origins': {}}]},
                                  tmp_path, None, None, view)
        assert [(d['id'], d['reason']) for d in joined['dropped']] == [('C1/2016/1', 'publication year')], statement
    statement = "Patients' 2016 visits were counted."
    [year] = measurement.numbers(statement)
    assert measurement.name_number(statement, year['start'], year['end'], measurement.cited_works(view)) is None


def test_a_year_in_its_own_brackets_after_a_citation_is_a_publication_year():
    from canary.measurement import name_number, numbers
    works = frozenset({('marchetti', 2016), ('golshekan', 2013)})
    for statement in ("In Marchetti et al.’s (2016) Italian trial", 'As Smith et al. [2019] found',
                      'reports by Marchetti (2016), Golshekan (2013) and others', "only Marchetti’s (2016) comparison",
                      'Marchetti et al. (2016a) found', 'Marchetti (2016, 2018) found', 'Smith et al. (2016b; 2019) found'):
        years = [n for n in numbers(statement) if len(n['text']) == 4]
        assert [name_number(statement, n['start'], n['end'], works) for n in years] == ['publication year'] * len(years)
    for statement in ('Smith (2019 data) rose', 'In (2019) rose', 'Among (1999) adults',
                      'Marchetti et al. (2016 children) rose', 'Marchetti (2016, 40 children) rose'):
        assert {name_number(statement, n['start'], n['end'], works) for n in numbers(statement)} == {None}, statement


def test_a_year_one_off_its_references_year_after_the_first_authors_surname_is_a_citation_year_on_both_sides(tmp_path):
    view = {'answer': {'references': [{'paper': {'authors': ['Stephen B. Freedman'], 'year': 2018}}]}}
    for statement in ('Freedman (2019) found fewer admissions.', 'Freedman 2017 found fewer admissions.',
                      'Freedman et al. (2019) found fewer admissions.', "Freedman's 2019 trial found fewer admissions.",
                      "Freedman et al.'s (2019) trial found fewer admissions."):
        joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': {}, 'origins': {}}]},
                                  tmp_path, {'claim_ids': 'canary', 'verdicts': [
                                      {'claim_id': 'C1', 'number': statement.split('20')[1][:2].join(('20', '')),
                                       'occurrence': 1, 'verdict': 'fail'}]}, None, view)
        assert [d['reason'] for d in joined['dropped']] == ['publication year'] and joined['rows'] == [], statement
        assert joined['unmatched_verdicts'] == [] and joined['dropped'][0]['values'] == 'fail', statement
    for statement in ('Freedman 2020 found fewer admissions.', 'Friedman 2019 found fewer admissions.'):
        joined = measurement.join({'claims': [{'claim_id': 'C1', 'statement': statement, 'envelope': {}, 'origins': {}}]},
                                  tmp_path, None, None, view)
        assert joined['dropped'] == [] and len(joined['rows']) == 1, statement


def test_a_dropped_year_names_every_reference_it_can_cite_including_after_et_al(tmp_path):
    from canary.measurement import cited_reference
    works = frozenset({('freedman', 2018)})
    for before in ('Freedman (', 'Freedman et al. (', "Freedman et al.'s (", 'Freedman ', 'Freedman et al. '):
        assert cited_reference(before, '2019', works) == {'surname': 'Freedman', 'years': [2018]}, before
    assert cited_reference('Freedman et al. (', '2018', works) == {'surname': 'Freedman', 'years': [2018]}
    assert cited_reference('Freedman (', '2020', works) is None and cited_reference('Smith et al. (', '2019', works) is None
    both = frozenset({('freedman', 2017), ('freedman', 2019)})
    assert cited_reference('Freedman (', '2018', both) == {'surname': 'Freedman', 'years': [2017, 2019]}
    assert cited_reference('Freedman (', '2019', both) == {'surname': 'Freedman', 'years': [2019]}



def test_citation_years_after_online_in_two_author_citations_or_with_text_in_their_brackets_are_dropped():
    from canary.measurement import name_number, numbers
    rows = [
        ("In Freedman et al.’s Karachi randomized trial (online 2018), nondehydrated children", ['2018']),
        (('placebo trial families (Marchetti 2016, Golshekan 2013, Freedman online 2018 and Hagbom 2017) plus '
         'Brahm’s (2008) appraisal supports'), ['2016', '2013', '2018', '2017', '2008']),
        (('inspection of Marchetti’s (2016) Italian and Freedman’s (online 2018) Karachi reports, Brahm’s '
         '(2008) Chicago appraisal and Carter–Fedorowicz’s (2012) overlapping oral-regimen'), ['2016', '2018', '2008', '2012']),
        ('Carter and Fedorowicz (2012) found less IV rehydration', ['2012']),
        ('Heath et al.’s 2020 DOSE-AGE analysis', ['2020']),
        ('Collinson et al. (2020, CD003048.pub4), pooling', ['2020']),
        (('comparisons by Schnadower et al. (2018; Lactobacillus rhamnosus GG), Freedman et al. (2018; L. rhamnosus R0011 '
         'plus L. helveticus R0052) and Kluijfhout et al. (2020; Probiotical containing S. thermophilus)'), ['2018', '2018', '2020']),
    ]
    works = frozenset({('carter', 2012), ('heath', 2020), ('freedman', 2018), ('brahm', 2008), ('marchetti', 2016)})
    for statement, years in rows:
        found = [n for n in numbers(statement) if n['text'] in years]
        assert [n['text'] for n in found] == years
        assert {name_number(statement, n['start'], n['end'], works) for n in found} == {'publication year'}, statement
    for statement in ('Placebo 2000) and Smith 2019 found it.', 'out of (online 2018 patients', 'Freedman online 2018 children were enrolled', 'The trial (2019 cohort',
                      ):
        assert {name_number(statement, n['start'], n['end'], works) for n in numbers(statement)} == {None}, statement
    for statement in ('Carter and Fedorowicz (2014) found it.', 'Brahm\u2019s appraisal of Freedman (2006) found it.',
                      'Checa-Ros (2012) found it.'):
        assert {name_number(statement, n['start'], n['end'], works) for n in numbers(statement)} == {'publication year'}
    listed = frozenset({('yang', 2021), ('marchetti', 2016), ('mostafavi', 2012), ('salanitro', 2022)})
    for statement in ('the inspected Marchetti (2016) trial and Yang (2021) ECG cohort', 'children and Marchetti\u2019s (2016) Italian',
                      'Mohammadi (2012) and Mostafavi (2012) reports', 'estimates and Salanitro\u2019s (2022) meta-analysis'):
        last = numbers(statement)[-1]
        assert name_number(statement, last['start'], last['end'], listed) == 'publication year', statement


def test_a_bare_year_in_brackets_after_a_capitalised_name_is_a_publication_year_without_a_reference():
    from canary.measurement import name_number, numbers
    for statement in ("plus Brahm’s (2008) Freedman (2006) appraisal supports", 'secondary Weiss (2006) estimates',
                      'Marchetti (2014) found', 'as Weiss [2006] found'):
        years = [n for n in numbers(statement) if len(n['text']) == 4]
        assert [name_number(statement, n['start'], n['end']) for n in years] == ['publication year'] * len(years)
    for statement in ('Ondansetron (2000 mg) was given', 'Weiss (2006 children) rose',
                      'Among (1999) adults', 'weiss (2006) found', 'Weiss (1899) found'):
        assert {name_number(statement, n['start'], n['end']) for n in numbers(statement)} == {None}, statement


def test_the_number_of_a_design_name_is_dropped():
    from canary.measurement import name_number, numbers
    statement = 'Weiss planned blinded N-of-1 comparisons in 12 children.'
    assert [name_number(statement, n['start'], n['end']) for n in numbers(statement)] == ['design name', None]
    statement = 'One of 1 child and 1-of-3 doses.'
    assert {name_number(statement, n['start'], n['end']) for n in numbers(statement)} == {None}


def test_a_number_after_a_culture_collection_code_or_a_named_strain_of_a_species_is_a_strain_name():
    from canary.measurement import name_number, numbers
    for statement in ('randomized controlled trial of Lactobacillus reuteri DSM 17938 in children',
                      'Weizmannia coagulans MTCC 5856 versus placebo', 'L. rhamnosus GG ATCC 53103 daily',
                      'Saccharomyces boulardii CNCM I-745 for 5 days',
                      'Henker et al. (2007; Escherichia coli Nissle 1917 suspension) and others',
                      'with E. coli Nissle 1917 daily'):
        code = [n for n in numbers(statement) if len(n['text']) >= 3][-1]
        assert name_number(statement, code['start'], code['end']) == 'strain or product code', statement
    for statement in ('DSM-5 criteria in 120 children', 'MTCC strains in 40 children',
                      'Escherichia coli in 120 children', 'Placebo versus Ondansetron 4 mg reduced vomiting',
                      'Children given Ondansetron 120 times', 'Infants given Lactobacillus 500 mg daily'):
        assert {name_number(statement, n['start'], n['end']) for n in numbers(statement) if n['text'] in ('120', '40', '4', '500')} == {None}, statement
    for statement in ('Children received Ondansetron 0.15 milligrams per kilogram.', 'Children given Amoxicillin 250–500 mg daily.',
                      'Children given Ondansetron 2000 milligrams.', 'Infants given Lactobacillus 500 milligrams daily.',
                      'Patients received Ondansetron 150 to 300 mg', 'Children received Paracetamol Syrup 120 daily'):
        assert {name_number(statement, n['start'], n['end']) for n in numbers(statement)} == {None}, statement


def test_a_year_followed_by_a_written_unit_or_a_range_is_a_measured_dose():
    from canary.measurement import name_number, numbers
    works = frozenset({('smith', 2000)})
    for statement in ('Smith 2000 milligrams were given.', 'Smith 2000 to 4000 mg was given.', 'Smith 2000–4000 mg was given.',
                      'reported (online 2000 milligrams)'):
        assert {name_number(statement, n['start'], n['end'], works) for n in numbers(statement)} == {None}, statement
    assert name_number('Smith 2000 found it.', 6, 10, works) == 'publication year'


def test_a_count_of_the_runs_own_publications_describes_the_run():
    from canary.measurement import name_number, numbers
    for statement in ('Findings within this selected full-text review of 54 relevant publications support it.',
                      'In children undergoing tonsillectomy, the recorded inspection of 51 relevant full publications found',
                      'In children with acute gastroenteritis, this review of 54 full publications does not show',
                      'For knee-pain relief at 4–6 weeks in adults with knee osteoarthritis, inspection of 55 selected full '
                      'publications supports possible modest average benefit',
                      'Inspection of 55 selected full publications supports it.'):
        found = {n['text']: name_number(statement, n['start'], n['end']) for n in numbers(statement)}
        assert {text for text, reason in found.items() if reason == 'describes the run'} == {'51', '54', '55'} & found.keys()
        assert {reason for text, reason in found.items() if text not in ('51', '54', '55')} <= {None}, statement
    for statement in ('Collinson et al. pooled 82 publications.', 'This review of 54 children found it.',
                      'A review of 12 trials found it.', 'This study cites a review of 54 publications.',
                      'The present trial followed a search of 40 records.', 'An inspection of 40 publications found it.',
                      'Smith’s inspection of 40 publications found it.', 'In adults, inspection of 40 patients found it.',
                      'In adults, review of 40 publications found it.',
                      'In their chart audit, inspection of 40 records revealed 3 errors.',
                      'In their audit, inspection of 40 publications revealed 3 errors.'):
        assert {name_number(statement, n['start'], n['end']) for n in numbers(statement)} == {None}, statement


def test_the_runs_own_counts_online_years_and_registration_codes_from_the_decision_runs_are_dropped():
    from canary.measurement import name_number, numbers
    dropped = [
        ('For whether nebulised hypertonic saline reduces hospital admission versus nebulised 0.9% saline in infant acute '
         'bronchiolitis, the coverage-guided inspection of 52 relevant full publications supports a possible modest benefit.',
         {'0.9': None, '52': 'describes the run'}),
        ('The coverage-guided inspection of 52 relevant full publications does not justify routinely selecting it.',
         {'52': 'describes the run'}),
        ('inspection of Briel et al.’s (2018; online 2017) individual-patient analysis and the STEP stability-method '
         'report within this 52-publication review supports faster physiological clinical stability',
         {'2018': 'publication year', '2017': 'publication year', '52': 'describes the run'}),
        ('Briel et al. (2018; online 2017), using individual data from European randomised placebo-controlled trials',
         {'2018': 'publication year', '2017': 'publication year'}),
        ('In Paterson et al.’s ALLEGRO randomized trial (published online in 2024), adults undergoing elective colon '
         'resection', {'2024': 'publication year'}),
        ('Kumar et al.’s 2025 mixed abdominal-surgery trial report identifies CTRI/2023/12/ABC123 as its trial '
         'registration.', {'2025': 'publication year', '2023': 'registration code', '12': 'registration code',
                           '123': 'registration code'}),
        ('The trial was registered as NCT01234567 and ISRCTN12345678.',
         {'01234567': 'registration code', '12345678': 'registration code'}),
        ('Trial registration EudraCT 2020-000123-45.',
         {'2020': 'registration code', '000123': 'registration code', '45': 'registration code'}),
        ('Registered with ISRCTN: 12345678 (PROSPERO CRD42020123456; NCT 01234567).',
         {'12345678': 'registration code', '42020123456': 'registration code', '01234567': 'registration code'}),
        ('Registered as NCT:01234567, EudraCT:2020-000123-45, ChiCTR-IOR-17012345 and UMIN#000012345.',
         {'01234567': 'registration code', '2020': 'registration code', '000123': 'registration code',
          '45': 'registration code', '17012345': 'registration code', '000012345': 'registration code'}),
        ('In NCT 15/30 patients improved, against 9 of NCT0123456789.',
         {'15': None, '30': None, '9': None, '0123456789': 'strain or product code'}),
        ('NTR 150 cells rose, as registered under NTR1234 and NTR:5678.',
         {'150': None, '1234': 'registration code', '5678': 'registration code'}),
    ]
    for statement, reasons in dropped:
        assert {n['text']: name_number(statement, n['start'], n['end']) for n in numbers(statement)} == reasons, statement
    for statement in ('This study cites a 52-publication review of other trials.', 'A 12-trial review found it.',
                      'The trial (2018; online 2017 patients) enrolled them.', 'They were published online 2017 mg later.',
                      'Children received 4 mg twice; 12 of 40 improved.', 'Registration took 12 weeks.',
                      'Patients received ALBUMIN-5% solution.', 'The UMINs 12 rose.',
                      'An NCT-style 40 patients.', 'After EudraCT, 12 of 40 improved.'):
        assert {name_number(statement, n['start'], n['end']) for n in numbers(statement)} == {None}, statement


def test_only_a_number_the_envelope_carries_counts_as_invented():
    rows = rows_for(10, 1)
    drawn = ['A0/1/1', 'D0/1/1']
    found = measurement.result(rows, {'A0/1/1': score(), 'D0/1/1': score(value='wrong', invented=True)}, drawn,
                               setup([]), {'sha256': SHA})
    assert found['invented'] == [] and found['unanchored_invented'] == ['D0/1/1']
    assert found['checks']['no_number_invented'] is True and found['confirmed_envelope_errors'] == []
    found = measurement.result(rows, {'A0/1/1': score(invented=True), 'D0/1/1': score()}, drawn, setup([]), {'sha256': SHA})
    assert found['invented'] == ['A0/1/1'] and found['unanchored_invented'] == []
    assert found['checks']['no_number_invented'] is False


def test_the_dashboard_lists_unanchored_invented_numbers_apart_and_numbers_that_describe_the_run(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    started = {'state': 'started', 'seed': 1729, 'scored_edition': {'number': 1, 'sha256': SHA},
               'edition': {'number': 1, 'sha256': SHA}, 'rows': [], 'sample': [], 'unmatched_verdicts': [],
               'claims_sharing_id': [],
               'dropped': [{'id': 'C21/54/1', 'claim_id': 'C21', 'number': {'text': '54'}, 'reason': 'describes the run',
                            'context': 'review of 54 relevant publications', 'values': None}],
               'result': {'outcome': 'pass', 'checks': {'no_number_invented': True}, 'numbers': 1, 'anchored': 1,
                          'values_covered': 1, 'envelope_errors': {'count': '0', 'percent': '0'},
                          'values_errors': {'count': '0', 'percent': '0'}, 'margin': '0', 'agreeing_weights': {'anchored': '1', 'unanchored': '0'},
                          'confirmed_envelope_errors': [], 'invented': [], 'unanchored_invented': ['C10/2012/1'],
                          'strengthened': [], 'scored_by': {'by': 'software', 'label': 'scored by software', 'person': 0,
                                                            'software': 1, 'models': ['scorer-model']}}}
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.measurement.k=' + json.dumps(started) + r''';
const html=measurementHtml();
assert.match(html,/No number an envelope carries is invented/);
assert.match(html,/Not in the source, and no envelope carries it \(for the Values check\)<\/dt><dd><code>C10\/2012\/1<\/code>/);
assert.match(html,/1 numbers that name something or describe the run, not measured/);
assert.match(html,/<code>C21\/54\/1<\/code> · describes the run/);
''')


def test_scale_ends_stated_levels_and_reported_values_are_anchored_where_the_claim_writes_them():
    from test_claim_envelopes import CONFLICTING, SCALED, bound, built, claim, reported, result, scaled

    precision = {'kind': 'confidence_interval', 'level': bound('98.6'), 'low': bound('1.0'), 'high': bound('1.49')}
    leveled, _ = built({'claims': [claim(text='Eradication was more likely (RR 1.22, 98.6% CI 1.0 to 1.49).')],
                        'study_results': [result(precision=precision)]})
    cases = [(scaled(units='Pain, 0-10 VAS and 0 to 100 mm VAS'), SCALED, ['0', '10', '100'], '/outcome/scale/', 'text_checked'),
             (leveled[0], None, ['98.6'], '/assertion/uncertainty/level', 'result_field'),
             (reported(CONFLICTING, 'Transfusion fell (48%) against controls (64%). Full results: 40% vs. 64%.'),
              CONFLICTING, ['40', '48'], '/assertion/value/entries/', 'text_checked')]
    for row, statement, numbers, path, origin in cases:
        statement = statement or row['statement']
        for number in numbers:
            start = statement.index(number)
            found = measurement._anchor(row['envelope'], start, start + len(number), row['origins'])
            assert found is not None and found['path'].startswith(path) and found['origin'] == origin, number


def test_every_registration_format_the_study_table_accepts_is_dropped_whole_and_a_labelled_value_is_kept():
    import re

    from canary.measurement import name_number, numbers
    from canary.study_table import REGISTRY_NUMBERS
    examples = {'nct': 'NCT01234567', 'isrctn': 'ISRCTN12345678', 'euctr': 'EudraCT 2020-000123-45',
                'ctis': 'EU CT 2023-500123-45-00', 'actrn': 'ACTRN12620000123456',
                'chictr': 'ChiCTR-IOR-17012345', 'drks': 'DRKS00012345', 'ctri': 'CTRI/2023/12/012345',
                'jrct': 'jRCTs031180001', 'umin': 'UMIN000012345', 'pactr': 'PACTR202001123456789',
                'irct': 'IRCT 201601180261001N1', 'prospero': 'PROSPERO CRD: 420251009838'}
    assert examples.keys() == REGISTRY_NUMBERS.keys()
    for key, written in examples.items():
        identifier = re.search(REGISTRY_NUMBERS[key], written.replace('IRCT ', 'IRCT').replace('CRD: ', 'CRD'))
        assert identifier is not None, key
        statement = f'The trial was registered as {written}.'
        found = {n['text']: name_number(statement, n['start'], n['end']) for n in numbers(statement)}
        assert found and set(found.values()) == {'registration code'}, (key, found)
    for statement, kept in (('Recovery (NTR:100% vs placebo:80%).', {'100', '80'}),
                            ('Response NCT:12345678% and KCT 1234567 mg.', {'12345678', '1234567'}),
                            ('A score of NCT: 12345678.5 was read.', {'12345678.5'})):
        found = {n['text']: name_number(statement, n['start'], n['end']) for n in numbers(statement)}
        assert {text for text, reason in found.items() if reason is None} >= kept, (statement, found)


def test_a_score_on_a_number_no_longer_measured_is_listed_rather_than_lost(workspace):
    statement = STATEMENT + ' Registered as NCT01234567.'
    entries = [{'id': 'e1', 'replaces': None, 'decision': decision('measurement:setup', setup([verdict('1.04')]))},
               {'id': 'e2', 'replaces': None, 'decision': decision('measurement:C1/01234567/1', score())},
               {'id': 'e3', 'replaces': None, 'decision': decision('measurement:C1/999/1', score())},
               {'id': 'e4', 'replaces': None, 'decision': decision('measurement:C1/1.04/1', score())},
               {'id': 'e5', 'replaces': None,
                'decision': decision('measurement:C1/01234567/1', dict(score(), edition_sha256='b' * 64))}]
    read = measurement.read({'claims': [claim(statement=statement)], 'edition': {'number': 1, 'sha256': SHA}},
                            workspace, entries)
    assert {u['entry_id']: u['problem'] for u in read['unreadable_decisions']} == {
        'e2': 'The score names a number that is not measured: it is dropped as registration code.',
        'e3': 'The score names no number the claims write.'}
    assert {r['id']: r['score_entry'] for r in read['rows']}['C1/1.04/1'] == 'e4'
    again = {'id': 'e6', 'replaces': None, 'decision': decision('measurement:C1/01234567/1', score())}
    twice = measurement.read({'claims': [claim(statement=statement)], 'edition': {'number': 1, 'sha256': SHA}},
                             workspace, [*entries, again])
    assert {'subject_id': 'measurement:C1/01234567/1', 'entry_ids': ['e2', 'e6']} in twice['standing_conflicts']
    assert {u['entry_id'] for u in twice['unreadable_decisions']} == {'e2', 'e3', 'e6'}
    assert 'C1/01234567/1' not in {r['id'] for r in twice['rows']}
    shared = measurement.read({'claims': [dict(claim(), claim_occurrence=1), dict(claim(), claim_occurrence=2)],
                               'edition': {'number': 1, 'sha256': SHA}}, workspace, entries[:4:3])
    assert [u['problem'] for u in shared['unreadable_decisions']] == [
        'The score names a claim whose ID several claims share.']
