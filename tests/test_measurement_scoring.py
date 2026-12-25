import json
import time

import pytest

from canary import measurement, measurement_scoring, review_decisions
from test_measurement import SHA, claim, decision, score, setup, verdict

pytest_plugins = ['test_review_decisions_api']

SCORER = {'model': 'gpt-6.3-astra', 'version': 'gpt-6.3-astra', 'reasoning_effort': 'high',
          'prompt_sha256': measurement_scoring.PROMPT_SHA256, 'research_model': 'gpt-6.1-sol',
          'builder_model': 'builder-model'}
BY_SCORER = {'kind': 'software', 'name': 'gpt-6.3-astra', 'model_version': 'gpt-6.3-astra',
             'prompt_reference': 'sha256:' + measurement_scoring.PROMPT_SHA256}


@pytest.fixture()
def workspace(tmp_path):
    (tmp_path / 'passages').mkdir()
    rows = [{'id': 'W1-p0001', 'reference_id': 'W1', 'page': 3, 'text': 'RR 1.18'},
            {'id': 'W1-p0002', 'reference_id': 'W1', 'page': 3, 'text': '95% CI 1.04-1.34'}]
    (tmp_path / 'passages' / 'W1.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    return tmp_path


PERSON = {'kind': 'person', 'name': 'A. Reviewer', 'role': 'scorer', 'identity': 'self_declared'}
ROWS = ['C1/1.04/1', 'C1/1.34/1', 'C1/446/1', 'C1/86.5/1', 'C1/86.5/2', 'C1/95/1']


def proposal(subject, body, proposer=BY_SCORER):
    return {'subject': subject, 'subject_id': subject, 'judgement': 'value right', 'status': 'proposed',
            'reason': 'Read against the passage.', 'evidence': ['W1-p0001'], 'proposed_by': proposer,
            'decided_by': None, 'checked_by': None, 'measurement': body}


def anchored_score(row_id, **changes):
    if row_id == 'C1/1.04/1':
        return score(**changes)
    return score(**dict({'role': 'no_envelope_value', 'scope': 'no_envelope_value'}, **changes))


def history(scores, person=None, extra=()):
    entries = [{'id': 'setup', 'replaces': None,
                'decision': decision('measurement:setup', dict(setup([verdict('1.04')]), scorer=SCORER))}]
    for n, (row_id, body) in enumerate(scores.items()):
        entries.append({'id': f'p{n}', 'replaces': None, 'decision': proposal('measurement:' + row_id, body)})
    for n, (row_id, body) in enumerate((person or {}).items()):
        replaced = next((e['id'] for e in entries if e['decision']['subject_id'] == 'measurement:' + row_id), None)
        entries.append({'id': f'h{n}', 'replaces': replaced,
                        'decision': dict(decision('measurement:' + row_id, body), proposed_by=BY_SCORER)})
    return entries + list(extra)


def test_a_setup_names_a_scorer_other_than_the_research_model_and_the_builders():
    review_decisions.validate(decision('measurement:setup', dict(setup([]), scorer=SCORER)))
    for changed in ({'model': 'GPT-6.1-sol '}, {'model': 'builder-model'}, {'prompt_sha256': 'short'}, {'version': ' '}):
        with pytest.raises(ValueError):
            review_decisions.validate(decision('measurement:setup', dict(setup([]), scorer=dict(SCORER, **changed))))
    with pytest.raises(ValueError):
        review_decisions.validate(decision('measurement:setup', dict(setup([]), scorer={
            k: v for k, v in SCORER.items() if k != 'builder_model'})))


def test_the_scorer_reads_the_row_form_without_the_values_verdict(workspace):
    design = {'studies': [{'study_id': 'S1', 'allocation': 'randomised', 'from': 'allocation'}],
              'results': [{'study_result_id': 'R1', 'compares_randomised_arms': 'yes'}]}
    rows = measurement.join({'claims': [dict(claim(), design=design)]}, workspace, setup([verdict('1.04', result='fail')]))['rows']
    found = measurement.form(next(r for r in rows if r['id'] == 'C1/1.04/1'))
    assert set(found) == {'row', 'claim_id', 'statement', 'number', 'envelope_value', 'scope', 'design', 'passages'}
    assert found['design'] == design
    assert measurement.form(next(r for r in rows if r['id'] == 'C1/446/1'))['design'] is None
    assert 'against the design' in measurement_scoring.PROMPT
    assert '(95% CI ⟦1.04⟧ to 1.34)' in found['statement']
    assert found['envelope_value']['decimal'] == '1.04' and 'fail' not in json.dumps(found)
    assert [p['text'] for p in found['passages']] == ['95% CI 1.04-1.34', 'RR 1.18']
    assert measurement.form(next(r for r in rows if r['id'] == 'C1/446/1'))['envelope_value'] is None


def test_a_person_reviews_every_flagged_row_and_a_seeded_tenth_at_least_five_of_the_rest():
    ids = [f'R{i:03d}' for i in range(100)]
    proposed = {i: score(value='wrong') if n < 10 else score() for n, i in enumerate(ids)}
    plan = measurement.review_plan(ids, proposed, {}, 7)
    assert plan['flagged'] == ids[:10] and plan['marked_right'] == 90 and len(plan['sampled']) == 9
    assert set(plan['sampled']) <= set(ids[10:]) and plan['sampled'] == measurement.review_plan(ids, proposed, {}, 7)['sampled']
    assert plan['sampled'] != measurement.review_plan(ids, proposed, {}, 8)['sampled']
    assert plan['state'] == 'reviewing' and plan['to_review'] == 19 and plan['reviewed'] == 0
    assert len(measurement.review_plan(ids[:30], proposed, {}, 7)['sampled']) == 5
    assert len(measurement.review_plan(ids[8:13], proposed, {}, 7)['sampled']) == 3
    waiting = measurement.review_plan(ids, {i: proposed[i] for i in ids[:50]}, {}, 7)
    assert waiting['state'] == 'waiting_for_scorer' and waiting['sampled'] == [] and len(waiting['waiting']) == 50
    assert waiting['to_review'] == 10


def test_one_sampled_row_found_wrong_sends_every_row_marked_right_to_a_person():
    ids = [f'R{i:03d}' for i in range(60)]
    proposed = {i: score(scope='strengthened') if n < 2 else score() for n, i in enumerate(ids)}
    sampled = measurement.review_plan(ids, proposed, {}, 3)['sampled']
    agreed = {i: score() for i in ids[:2] + sampled}
    clean = measurement.review_plan(ids, proposed, agreed, 3)
    assert clean['state'] == 'complete' and not clean['escalated'] and clean['changed'] == ['R000', 'R001']
    found = measurement.review_plan(ids, proposed, dict(agreed, **{sampled[0]: score(invented=True)}), 3)
    assert found['escalated'] and found['found_wrong'] == [sampled[0]] and found['to_review'] == 60
    assert found['state'] == 'reviewing' and len(found['unreviewed']) == 60 - 2 - len(sampled)


def test_only_the_named_scorers_proposals_count_and_each_row_records_its_scorer(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    scores = {i: anchored_score(i, value='wrong') if i == 'C1/446/1' else anchored_score(i) for i in ROWS}
    other = dict(BY_SCORER, name='another-model')
    stray = {'id': 'x1', 'replaces': None, 'decision': proposal('measurement:C1/95/1', anchored_score('C1/95/1'), other)}
    found = measurement.read(envelopes, workspace, history(scores, extra=[stray]), research_model='gpt-6.1-sol')
    assert found['sample'] == ROWS and found['scorer'] == SCORER
    review = found['result']['review']
    assert review['state'] == 'reviewing' and review['flagged'] == ['C1/446/1'] and len(review['sampled']) == 5
    assert found['result']['outcome'] == 'incomplete' and found['result']['unscored'] == []
    assert [u['entry_id'] for u in found['unreadable_decisions']] == ['x1']
    rows = {r['id']: r for r in found['rows']}
    assert rows['C1/95/1']['scored_by'] == BY_SCORER and rows['C1/95/1']['scorer_score']['entry_id'] == 'p5'
    assert rows['C1/446/1']['review'] == 'flagged' and rows['C1/1.04/1']['review'] == 'sampled'
    person = {i: anchored_score(i) for i in ROWS}
    person['C1/446/1'] = anchored_score('C1/446/1', invented=True)
    reviewed = measurement.read(envelopes, workspace, history(scores, person), research_model='gpt-6.1-sol')
    review = reviewed['result']['review']
    assert review['state'] == 'complete' and review['reviewed'] == 6 and review['changed'] == ['C1/446/1']
    assert reviewed['result']['scored_by']['by'] == 'person' and reviewed['result']['invented'] == []
    assert reviewed['result']['unanchored_invented'] == ['C1/446/1']
    assert reviewed['result']['outcome'] == 'pass'
    assert {r['id']: r['scorer_score']['measurement']['value'] for r in reviewed['rows']}['C1/446/1'] == 'wrong'


def test_a_setup_naming_another_research_model_counts_no_scorer_proposal(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    found = measurement.read(envelopes, workspace, history({i: anchored_score(i) for i in ROWS}),
                             research_model='gpt-other')
    assert 'gpt-other researched this run' in found['result']['review']['problem']
    assert found['result']['review']['scored_by_scorer'] == 0 and found['result']['outcome'] == 'incomplete'
    assert measurement_scoring.unscorable(found) == found['result']['review']['problem']


def test_a_reply_is_kept_score_by_score_and_every_reason_is_named():
    offered = [{'row': 'C1/1.04/1', 'envelope_value': {'decimal': '1.04'}}, {'row': 'C1/446/1', 'envelope_value': None},
               {'row': 'C1/95/1', 'envelope_value': None}]
    good = {'row': 'C1/1.04/1', 'value': 'right', 'role': 'right', 'scope': 'fine', 'invented': False, 'reason': 'p2.'}
    kept, left = measurement_scoring.sort({'scores': [
        good, dict(good), dict(good, row='C9/1/1'), dict(good, row='C1/446/1'),
        dict(good, row='C1/95/1', role='no_envelope_value', scope='no_envelope_value', reason=' '), {'row': 'C1/95/1'}]},
        offered)
    assert kept == [good]
    assert any('twice' in r for r in left) and any('C9/1/1' in r for r in left) and any('only in part' in r for r in left)
    assert any('no reason' in r for r in left) and any('required shape' in r for r in left)
    assert any('leaves 2 offered rows unscored' in r for r in left)
    assert measurement_scoring.sort([], offered) == ([], ['The reply is not a JSON object with only a list of scores.'])


def wait(client, path):
    for _ in range(400):
        found = client.get(path).json()
        if found['status'] != 'pending':
            return found
        time.sleep(0.01)
    raise AssertionError('The scoring session did not finish')


def test_the_api_and_cli_name_the_scorer_run_it_and_record_its_scores_as_proposals(tmp_path, review_client,
                                                                                   monkeypatch, capsys):
    import httpx
    import jsonschema
    from test_verified_exports import finish

    from canary import api_contract, cli, command_client, coverage_runtime, mcp_server, runs
    from test_assessment_drafts import held_open
    client, registry, _, dispatch = review_client
    review = tmp_path / 'review'
    review.mkdir()
    finish(review)
    key = runs.adopt_bundle(review, 'Saved review', '', registry)['key']
    runs.upsert(dict(runs.get(key, registry), model='gpt-6.1-sol'), registry)
    route = '/api/runs/' + key
    client.post(route + '/claim-envelopes/rebuild', json={})
    from test_contribution_editions import correction, revised
    last = client.get(route + '/review-decisions').json()['last_entry']
    assert client.post(route + '/review-decisions', json={
        'request_id': 'r1', 'expected_last_entry': last,
        'decision': correction('86.5%', revised('Eradication rose to 86.5% (95% CI 1.04 to 1.34) in 446 children.'))}
    ).status_code == 200
    client.post(route + '/claim-envelopes/rebuild', json={})
    tools = mcp_server.tool_catalog(api_contract.document())
    assert tools['canary_measurement_scoring_start']['path'] == '/api/runs/{key}/measurement/scoring'
    empty = client.get(route + '/measurement').json()
    jsonschema.validate(empty, tools['canary_measurement']['tool'].outputSchema)
    assert empty['offered_scorer']['model'] == 'gpt-6.3-astra' and empty['offered_scorer']['research_model'] == 'gpt-6.1-sol'
    assert empty['offered_scorer']['prompt_sha256'] == measurement_scoring.PROMPT_SHA256
    assert client.post(route + '/measurement/scoring', json={}).json()['code'] == 'scoring_unavailable'
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client',
                        lambda **options: real(base_url='http://127.0.0.1:8789', transport=httpx.MockTransport(dispatch)))
    values = tmp_path / 'values.json'
    values.write_text(json.dumps({'claim_ids': 'canary', 'verdicts': []}))
    person = ['--by', 'A. Reviewer', '--role', 'scorer', '--port', '8789']
    assert cli.main(['measurement', key, '--setup', str(values), '--seed', '3', '--builder-model', 'gpt-6.3-astra',
                     *person]) == 1
    assert cli.main(['measurement', key, '--setup', str(values), '--seed', '3', '--builder-model', 'builder-model',
                     *person]) == 0
    capsys.readouterr()
    started = client.get(route + '/measurement').json()
    assert started['scorer'] == dict(SCORER) and started['sample'] == sorted(r['id'] for r in started['rows'])
    assert started['scoring_refused'] is None
    with monkeypatch.context() as upgraded:
        upgraded.setattr(measurement_scoring, 'PROMPT_SHA256', 'f' * 64)
        stale = client.get(route + '/measurement').json()
        jsonschema.validate(stale, tools['canary_measurement']['tool'].outputSchema)
        assert 'names a scorer prompt this service does not run' in stale['scoring_refused']
        assert client.post(route + '/measurement/scoring', json={}).json()['code'] == 'scoring_unavailable'
    seen = []

    def session(workspace, role, model, effort, prompt, shape, **options):
        offered = json.loads((workspace / 'scoring-input.json').read_text())['rows']
        seen.append((model, effort, prompt, offered))
        reply = {'scores': [{'row': r['row'], 'value': 'wrong' if n == 0 else 'right',
                             'role': 'right' if r['envelope_value'] else 'no_envelope_value',
                             'scope': 'fine' if r['envelope_value'] else 'no_envelope_value', 'invented': False,
                             'reason': 'The passage reports it.'} for n, r in enumerate(offered)]}
        assert options['review'](reply) is None
        return reply, {'model': model, 'reasoning_effort': effort}
    monkeypatch.setattr(coverage_runtime, 'scientific_session', session)
    monkeypatch.setattr(measurement_scoring, 'CHUNK', 2)
    real_decision = measurement_scoring.decision
    broken = started['rows'][0]['id']

    def unrecordable(score, row, edition, scorer):
        found = real_decision(score, row, edition, scorer)
        return dict(found, evidence=[' ']) if row['id'] == broken else found
    monkeypatch.setattr(measurement_scoring, 'decision', unrecordable)
    first = client.post(route + '/measurement/scoring', json={}).json()
    partial = wait(client, f"{route}/measurement/scoring/{first['id']}")
    assert partial['status'] == 'complete' and partial['scored'] == len(started['rows']) - 1
    assert partial['note'].startswith('1 of the 5 numbers remain unscored')
    assert any(reason.startswith(f'The score of {broken} could not be recorded') for reason in partial['left_out'])
    assert client.get(route + '/measurement').json()['result']['review']['waiting'] == [broken]
    monkeypatch.setattr(measurement_scoring, 'decision', real_decision)
    seen.clear()
    assert cli.main(['measurement', key, '--run-scorer', '--port', '8789']) == 0
    receipt = json.loads(capsys.readouterr().out)
    jsonschema.validate(receipt, tools['canary_measurement_scoring']['tool'].outputSchema)
    assert receipt['model'] == 'gpt-6.3-astra' and receipt['prompt_reference'] == 'sha256:' + measurement_scoring.PROMPT_SHA256
    done = wait(client, f"{route}/measurement/scoring/{receipt['id']}")
    rows = len(started['rows'])
    assert rows == 5
    assert done['status'] == 'complete' and done['scored'] == 1 and len(done['entries']) == 1 and done['note'] is None
    assert len(done['sessions']) == len(seen) == 1 and {s[:3] for s in seen} == {
        ('gpt-6.3-astra', 'high', measurement_scoring.PROMPT)}
    assert all('values' not in json.dumps(r) for _, _, _, offered in seen for r in offered)
    scored = client.get(route + '/measurement').json()
    jsonschema.validate(scored, tools['canary_measurement']['tool'].outputSchema)
    assert all(r['scored_by'] == BY_SCORER and r['scorer_score'] for r in scored['rows'])
    review = scored['result']['review']
    assert review['scored_by_scorer'] == rows and review['state'] == 'reviewing'
    assert len(review['flagged']) == 3 and scored['result']['scored_by']['models'] == ['gpt-6.3-astra']
    gate = held_open(dispatch.scoring, monkeypatch)
    try:
        again = client.post(route + '/measurement/scoring', json={})
        assert again.status_code == 202, again.json()
        assert wait(client, f"{route}/measurement/scoring/{again.json()['id']}")['note'] == 'The scorer has scored every number.'
        once_more = client.post(route + '/measurement/scoring', json={})
        assert once_more.status_code == 202, once_more.json()
        assert wait(client, f"{route}/measurement/scoring/{once_more.json()['id']}")['status'] == 'complete'
    finally:
        gate.set()
    assert client.post(route + '/measurement/scoring', json={'rows': 1}).status_code == 400
    assert client.get(route + '/measurement/scoring/' + 'f' * 32).status_code == 404


def test_the_dashboard_shows_the_scorer_its_review_and_each_rows_scorer_score(tmp_path, workspace):
    from test_coverage_evidence_ui import run_dashboard
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    scores = {i: anchored_score(i, value='wrong') if i == 'C1/446/1' else anchored_score(i) for i in ROWS[:-1]}
    waiting = measurement.read(envelopes, workspace, history(scores), research_model='gpt-6.1-sol')
    waiting['offered_scorer'] = measurement_scoring.offered('gpt-6.1-sol')
    full = {i: anchored_score(i, value='wrong') if i == 'C1/446/1' else anchored_score(i) for i in ROWS}
    person = {'C1/446/1': anchored_score('C1/446/1', value='right')}
    reviewing = measurement.read(envelopes, workspace, history(full, person), research_model='gpt-6.1-sol')
    reviewing['scoring'] = []
    run_dashboard(tmp_path, {}, 'S.selected="k"; S.measurement.k=' + json.dumps(waiting) + r''';
let html=measurementHtml();
assert.match(html,/5 of 6 scored by the scorer/);
assert.match(html,/Scorer and review · waiting for the scorer/);
assert.match(html,/<code>gpt-6\.3-astra<\/code> version <code>gpt-6\.3-astra<\/code>, effort high/);
assert.match(html,/neither the research model <code>gpt-6\.1-sol<\/code> nor the builder's <code>builder-model<\/code>/);
assert.match(html,/data-run-scorer>Have the scorer score 1 number</);
assert.doesNotMatch(html,/measure-new-setup/);
S.measurement.k.scoring_refused='The setup names a scorer prompt this service does not run; record a setup naming the current prompt.';
html=measurementHtml();
assert.match(html,/data-qa="scoring-refused">The scorer cannot run on this setup: The setup names a scorer prompt this service does not run/);
assert.doesNotMatch(html,/data-run-scorer/);
assert.match(html,/<h4 class="measure-new-setup">Record a new setup<\/h4><form class="measure-setup"/);
S.measurement.k.scoring_refused=null;
html=measurementHtml();
assert.match(html,/a tenth, at least five, is drawn once the scorer has scored every number/);
assert.doesNotMatch(html,/Agreeing, sampled/);
S.measurement.k=''' + json.dumps(reviewing) + r''';
html=measurementHtml();
assert.match(html,/Scorer and review · a person is reviewing/);
assert.match(html,/Marked wrong<\/dt><dd>1, each reviewed by a person/);
assert.match(html,/Marked right<\/dt><dd>5 · 5 drawn with seed 7 for a person to review/);
assert.match(html,/Reviewed by a person<\/dt><dd>1 of the 6 to review/);
assert.match(html,/Changed by the person<\/dt><dd>1 of 1 reviewed: <code>C1\/446\/1<\/code>/);
assert.match(html,/To review \(5\)/);
assert.match(html,/Marked right · sampled for a person to review/);
assert.match(html,/The scorer <code>gpt-6\.3-astra<\/code> scored value right, role right, scope fine\./);
assert.match(html,/data-accept-scorer="C1\/1\.04\/1"/);
S.measureFilter='scored';
html=measurementHtml();
assert.match(html,/Marked wrong by the scorer · a person reviews it<\/span> <span class="badge attention">Changed by a person/);
assert.doesNotMatch(html,/data-accept-scorer="C1\/446\/1"/);
S.measurement.k={state:'not_started', edition:{number:2, sha256:'ab'.repeat(32)}, reason:'x', offered_scorer:''' + json.dumps(
        measurement_scoring.offered('gpt-6.1-sol')) + r'''};
html=measurementHtml();
assert.match(html,/name="name-scorer" checked> Have <code>gpt-6\.3-astra<\/code> \(effort high\)/);
assert.match(html,/Research model <code>gpt-6\.1-sol<\/code>/);
assert.match(html,/<pre class="measure-prompt">Score numbers written in the claims/);
assert.match(html,/id="ms-builder" name="builder"/);
''')


def test_a_right_mark_found_wrong_outside_the_sample_or_under_a_new_seed_still_sends_every_right_row():
    ids = [f'R{i:03d}' for i in range(60)]
    proposed = {i: score() for i in ids}
    outside = next(i for i in ids if i not in measurement.review_plan(ids, proposed, {}, 3)['sampled'])
    for seed in (3, 4, 5):
        found = measurement.review_plan(ids, proposed, {outside: score(value='wrong')}, seed)
        assert found['escalated'] and found['found_wrong'] == [outside] and found['to_review'] == 60


def test_a_rejected_scorer_score_goes_back_to_a_person_and_the_first_proposal_pins_the_sample(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    scores = {i: anchored_score(i) for i in ROWS}
    rejection = {'id': 'r1', 'replaces': 'p5', 'decision': dict(decision('measurement:C1/95/1', anchored_score('C1/95/1')),
                                                               status='rejected')}
    found = measurement.read(envelopes, workspace, history(scores, extra=[rejection]), research_model='gpt-6.1-sol')
    review = found['result']['review']
    assert review['rejected'] == ['C1/95/1'] and 'C1/95/1' in review['unreviewed']
    row = {r['id']: r for r in found['rows']}['C1/95/1']
    assert row['rejected'] and row['review'] in ('sampled', 'rejected')
    later = {'id': 'late', 'replaces': None, 'decision': proposal('measurement:C1/1.34/1',
                                                                  anchored_score('C1/1.34/1', value='wrong'))}
    pinned = measurement.read(envelopes, workspace, history(scores, extra=[later]), research_model='gpt-6.1-sol')
    assert pinned['result']['review']['flagged'] == []
    assert {r['id']: r['scorer_score']['entry_id'] for r in pinned['rows']}['C1/1.34/1'] == 'p1'


def test_a_person_score_recorded_before_the_scorer_proposal_is_not_a_review_of_it(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    early = [{'id': f'e{n}', 'replaces': None, 'decision': decision('measurement:' + i, anchored_score(i))}
             for n, i in enumerate(ROWS)]
    entries = history({})[:1] + early + history({i: anchored_score(i, invented=True) for i in ROWS})[1:]
    found = measurement.read(envelopes, workspace, entries, research_model='gpt-6.1-sol')
    review = found['result']['review']
    assert review['flagged'] == sorted(ROWS) and review['reviewed'] == 0 and review['state'] == 'reviewing'
    assert found['result']['outcome'] == 'incomplete' and not any(r['reviewed'] for r in found['rows'])
    after = [{'id': f'a{n}', 'replaces': f'p{n}', 'decision': decision('measurement:' + i, anchored_score(i))}
             for n, i in enumerate(ROWS)]
    settled = measurement.read(envelopes, workspace, entries + after, research_model='gpt-6.1-sol')
    assert settled['result']['review']['state'] == 'complete' and settled['result']['review']['reviewed'] == 6


def test_the_pinned_proposal_is_the_scorers_score_in_the_sample_and_the_result(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    entries = history({i: anchored_score(i) for i in ROWS})
    base = measurement.read(envelopes, workspace, entries, research_model='gpt-6.1-sol')
    outside = next(i for i in ROWS if i not in base['result']['review']['sampled'])
    late = {'id': 'late', 'replaces': None, 'decision': proposal('measurement:' + outside,
                                                                 anchored_score(outside, invented=True))}
    found = measurement.read(envelopes, workspace, entries + [late], research_model='gpt-6.1-sol')
    assert found['result']['invented'] == [] and found['result']['outcome'] == base['result']['outcome']
    assert {r['id']: r['score_entry'] for r in found['rows']}[outside] == f'p{ROWS.index(outside)}'
    assert found['result']['review']['sampled'] == base['result']['review']['sampled']


def test_a_proposal_that_does_not_fit_its_number_is_listed_and_the_next_one_is_pinned(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    wrong_shape = {'id': 'bad', 'replaces': None, 'decision': proposal('measurement:C1/446/1', score())}
    scores = {i: anchored_score(i) for i in ROWS}
    entries = history({})[:1] + [wrong_shape] + history(scores)[1:]
    found = measurement.read(envelopes, workspace, entries, research_model='gpt-6.1-sol')
    assert 'C1/446/1' not in found['result']['review']['waiting'] and found['result']['review']['state'] != 'waiting_for_scorer'
    assert {r['id']: r['scorer_score']['entry_id'] for r in found['rows']}['C1/446/1'] == f"p{ROWS.index('C1/446/1')}"
    assert [u['entry_id'] for u in found['unreadable_decisions']] == ['bad']


def test_only_a_rejection_or_a_person_score_retires_the_scorer_score_and_a_rejected_flag_stays_flagged(workspace):
    envelopes = {'claims': [claim()], 'edition': {'number': 1, 'sha256': SHA}}
    scores = {i: anchored_score(i, value='wrong') if i == 'C1/1.04/1' else anchored_score(i) for i in ROWS}
    stray = {'kind': 'software', 'name': 'other-model', 'model_version': 'x', 'prompt_reference': 'sha256:' + '0' * 64}
    followers = [{'id': 'odd', 'replaces': 'p1', 'decision': proposal('measurement:C1/1.34/1', anchored_score('C1/1.34/1'),
                                                                      stray)},
                 {'id': 'junk', 'replaces': 'p2', 'decision': {'status': 'proposed', 'subject_id': 'measurement:C1/446/1'}}]
    found = measurement.read(envelopes, workspace, history(scores, extra=followers), research_model='gpt-6.1-sol')
    rows = {r['id']: r for r in found['rows']}
    assert rows['C1/1.34/1']['score_entry'] == 'p1' and rows['C1/446/1']['score_entry'] == 'p2'
    assert found['result']['review']['rejected'] == [] and found['result']['unscored'] == []
    rejection = {'id': 'no', 'replaces': 'p0', 'decision': dict(decision('measurement:C1/1.04/1', anchored_score('C1/1.04/1')),
                                                               status='rejected')}
    turned = measurement.read(envelopes, workspace, history(scores, extra=[rejection]), research_model='gpt-6.1-sol')
    row = {r['id']: r for r in turned['rows']}['C1/1.04/1']
    assert row['review'] == 'flagged' and row['rejected'] and turned['result']['review']['rejected'] == ['C1/1.04/1']


def test_the_scorer_judges_scope_against_the_claims_words_not_its_evidence():
    prompt = ' '.join(measurement_scoring.PROMPT.split())
    assert "strengthened when the scope the envelope asserts states more than the claim's statement says" in prompt
    assert 'a claim broader than its evidence is fine here' in prompt
    assert 'observed scope supports' not in prompt
