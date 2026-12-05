import hashlib
import json

from canary import methods
from canary.methods_search import searches


def test_search_rounds_keep_overlaps_empty_results_and_interruptions(tmp_path):
    receipts = [dict(query_id='a', round=1, status=200, matched=4, retrieved=2, requested_at='2026-01-01',
                     ended='Reached the page limit for this round.', url='https://example.org/?api_key=secret'),
                dict(query_id='a', round=2, status=429, requested_at='2026-01-02'),
                dict(query_id='b', round=1, status=200, matched=0, retrieved=0),
                dict(query_id='c', round=1, status=200, matched=4, retrieved=2)]
    (tmp_path / 'openalex-requests.json').write_text(json.dumps(receipts))
    progress = dict(queries={key: dict(search=key, complete=key == 'b') for key in 'abc'})
    first, interrupted, empty, overlap = searches(tmp_path, progress)
    assert (first['matched'], first['retrieved'], overlap['retrieved']) == (4, 2, 2)
    assert interrupted['ended'] == 'Request failed (HTTP 429).'
    assert interrupted['last_search'] == '2026-01-02'
    assert empty['matched'] == empty['retrieved'] == 0
    assert 'secret' not in json.dumps(first)


def test_evaluation_matches_the_recorded_session(tmp_path):
    from canary.methods_automation import sessions
    (tmp_path / 'research-prompt.txt').write_text('Screen the abstracts.')
    (tmp_path / 'research-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', reasoning_effort='high')))
    session, = sessions(tmp_path)
    assert session['evaluation'] is None
    config = session['configuration']
    (tmp_path / 'methods-evaluations.json').write_text(json.dumps([
        dict(configuration=dict(config, effort='low'), url='https://example.org/other'),
        dict(configuration=config, url='https://example.org/evaluation')]))
    session, = sessions(tmp_path)
    assert session['evaluation'] == 'https://example.org/evaluation'
    assert config['prompt_sha256'] == hashlib.sha256(b'Screen the abstracts.').hexdigest()
    assert 'prompt' not in session


def test_partial_archive_shows_unknowns_and_only_attributes_recorded_decisions(tmp_path):
    from canary import methods
    graph = {'evidence': None, 'claims': [{'evidence_ids': None}], 'audit': {'status': 'not_run'}}
    decisions = [dict(work_id='A', decision='exclude', reason=None, decided_by='software_only'),
                 dict(work_id='B', decision='exclude', reason='Out of scope')]
    view = dict(answer=graph, paper_selection={'selection': {'decisions': decisions}}, access=None,
                coverage=dict(discovered_candidates=3, assessed_candidates=2),
                query_net={'queries': [dict(id='Q1', search='water quality')]})
    report = methods.report(view, tmp_path)
    entries = {r['label']: r for s in report['sections'] for r in s['entries']}
    assert 'Software made this decision alone.' in entries['A · exclude']['text']
    assert 'Software' not in entries['B · exclude']['text']
    assert entries['Records left unscreened']['text'] == '1'
    assert 'not_run' in entries['Who checked the findings']['text']
    assert report['searches'][0]['attempted'] is False


def test_incomplete_page_preserves_known_retrievals(tmp_path):
    receipts = [dict(query_id='a', round=1, status=200, retrieved=3, matched=40),
                dict(query_id='a', round=1, status=200),
                dict(query_id='a', round=2, status=429)]
    (tmp_path / 'openalex-requests.json').write_text(json.dumps(receipts))
    first, second = searches(tmp_path, dict(queries={'a': dict(search='lake', matched=40)}))
    assert first['retrieved'] == 3 and first['retrieved_partial']
    assert second['matched'] is None and second['retrieved'] == 0


def test_interrupted_search_without_a_published_projection(tmp_path):
    from canary import methods
    (tmp_path / 'question-plan.json').write_text(json.dumps({'question': 'Lake water', 'queries': [
        {'id': 'a', 'search': 'water'}]}))
    (tmp_path / 'search-progress.json').write_text(json.dumps({'queries': {'a': {'search': 'water', 'failure_status': 429}}}))
    (tmp_path / 'openalex-requests.json').write_text(json.dumps([dict(query_id='a', status=429, round=1)]))
    report = methods.report({}, tmp_path)
    assert report['question'] == 'Lake water'
    assert report['searches'][0]['ended'] == 'Request failed (HTTP 429).'


def test_interrupted_receipt_write_keeps_readable_pages(tmp_path):
    from canary import methods
    receipt = dict(query_id='a', round=1, requested_at='2026-01-01', status=200, matched=5, retrieved=2)
    (tmp_path / 'additional-source-requests.jsonl').write_text(json.dumps(receipt) + '\n{"page":')
    report = methods.report(dict(query_net={'queries': [dict(id='a', source='clinicaltrials', search='water')]}), tmp_path)
    assert report['searches'][0]['retrieved'] == 2
    assert (report['records']['retrieved'], report['records']['retrieved_partial']) == (2, True)
    assert any(row['label'] == 'Incomplete request log' for row in report['sections'][1]['entries'])


def test_damaged_log_only_limits_counts_from_that_log(tmp_path):
    receipt = dict(query_id='a', source='clinicaltrials', search='water', round=1, status=200, retrieved=2)
    (tmp_path / 'additional-source-requests.jsonl').write_text(json.dumps(receipt) + '\n{"page":')
    (tmp_path / 'openalex-requests.json').write_text(json.dumps([dict(query_id='b', status=200, retrieved=4)]))
    other, damaged = searches(tmp_path, {})
    assert (other['source'], other['retrieved'], other['retrieved_partial']) == ('openalex', 4, False)
    assert (damaged['source'], damaged['search'], damaged['retrieved_partial']) == ('clinicaltrials', 'water', True)


def test_unreadable_working_files_leave_the_rest_of_the_appendix_available(tmp_path):
    from canary import methods
    for name in ('selection.json', 'search-progress.json', 'question-plan.json'):
        (tmp_path / name).write_bytes(b'{')
    result = methods.report(dict(seed='Review question'), tmp_path)
    assert result['question'] == 'Review question'
    assert {e['label'] for e in result['sections'][0]['entries']} == {
        'selection.json', 'search-progress.json', 'question-plan.json'}


def test_single_prompt_evaluation_does_not_cover_follow_up_instructions(tmp_path):
    from canary.methods_automation import sessions
    receipt = dict(cli_version='1', model='m', reasoning_effort='high')
    path = tmp_path / 'correction-receipt.json'
    path.write_text(json.dumps(receipt))
    (tmp_path / 'correction-prompt.txt').write_text('Check the correction.')
    config = sessions(tmp_path)[0]['configuration']
    (tmp_path / 'methods-evaluations.json').write_text(json.dumps([
        dict(configuration=config, url='https://example.org/evaluation')]))
    for extra in [dict(response_retry={'resumed': True}), dict(capacity_pauses=[{'resumed': True}])]:
        path.write_text(json.dumps(dict(receipt, **extra)))
        assert sessions(tmp_path)[0]['evaluation'] is None


def test_counts_stay_with_their_source_when_logs_share_a_query_id(tmp_path):
    receipt = dict(query_id='a', status=200, round=1, retrieved=2)
    (tmp_path / 'openalex-requests.json').write_text(json.dumps([receipt, None]))
    (tmp_path / 'additional-source-requests.jsonl').write_text(json.dumps(dict(receipt, source='pubmed')) + '\n{')
    rows = searches(tmp_path, dict(queries={'b': dict(source='pubmed', returned=3),
                                           'a': dict(source='openalex', search='lake', complete=True)}))
    assert [(row['source'], row['retrieved'], row['retrieved_partial']) for row in rows] == [
        ('pubmed', 3, False), ('openalex', 2, True), ('pubmed', 2, True)]
    fallback, openalex, pubmed = rows
    assert fallback['attempted']
    assert openalex['search'] == 'lake' and openalex['ended'] == 'The source returned its final page.'
    assert pubmed['ended'] is None and pubmed['search'] == 'Search terms were not recorded.'


def test_full_paper_review_includes_the_reason_and_distinct_note():
    from canary.methods import screening_entries
    row = dict(work_id='p', eligibility='excluded', reason='Only a preview was available.')
    for note in (None, row['reason'], 'Only page one was visible.'):
        row['substantive_review_note'] = note
        review = screening_entries({'paper_selection': {'reviewed_papers': [row]}}, {}, {})[0]
        assert review['text'].splitlines() == ['excluded', row['reason']] + (
            [note] if note and note != row['reason'] else [])


def test_nested_session_uses_its_own_prompt_and_defers_to_root_receipt(tmp_path):
    from canary.methods_automation import sessions
    folder = tmp_path / 'research'
    folder.mkdir()
    receipt = 'research-receipt.json'
    prompt = 'research-prompt.txt'
    (folder / receipt).write_text('{"model":"nested"}')
    (folder / prompt).write_text('Nested instructions')
    (tmp_path / prompt).write_text('Root instructions')
    session, = sessions(tmp_path)
    assert (session['configuration']['model'], session['configuration']['prompt_sha256'], session['round']) == (
        'nested', hashlib.sha256(b'Nested instructions').hexdigest(), None)
    (tmp_path / receipt).write_text('{"model":"root"}')
    session, = sessions(tmp_path)
    assert (session['configuration']['model'], session['configuration']['prompt_sha256']) == (
        'root', hashlib.sha256(b'Root instructions').hexdigest())


def test_each_claim_quotation_keeps_its_own_source_check():
    from canary.methods import claim_entries
    evidence = [dict(id=key, paragraph_id=key, quote='Same wording', **flags) for key, flags in
                [('p1', {'anchored': False}), ('p2', {'anchored': True}), ('older', {})]]
    claim = dict(id='c1', text='Recorded claim', evidence_ids=['p1', 'p2', 'older', 'missing'])
    entry, = claim_entries(dict(claims=[claim], evidence=evidence))
    first, verified, older = entry['passages']
    assert first == dict(source='p1', text='Same wording',
                         warning='Canary could not verify this quotation against the saved source text.')
    assert 'warning' not in verified and 'warning' not in older
    assert 'unique passage' in entry['text']


def test_appendix_leaves_out_session_prompts(tmp_path):
    from canary.methods import automation_entries, recited
    (tmp_path / 'research-prompt.txt').write_text('Screen the abstracts.')
    (tmp_path / 'research-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', reasoning_effort='high')))
    entries = automation_entries({}, {}, tmp_path)
    assert all('Screen the abstracts.' not in json.dumps(e) for e in entries)
    assert hashlib.sha256(b'Screen the abstracts.').hexdigest() in entries[0]['text']
    saved = dict(entries[0], passages=[dict(source='Saved prompt', text='Screen the abstracts.'),
                                       dict(source='p1', text='Kept quotation')])
    appendix = recited(dict(sections=[dict(title='Automation and checks', entries=[saved])]), None)
    assert appendix['sections'][0]['entries'][0]['passages'] == [dict(source='p1', text='Kept quotation')]


def test_a_translation_method_recorded_by_step_reads_as_prose(tmp_path):
    from canary.methods import automation_entries
    method = {'screening': 'German abstracts were read by the research model.', 'full_text_extraction': ['None']}
    translation = automation_entries({}, {'translation_method': method}, tmp_path)[-1]
    assert translation['text'] == ('Screening: German abstracts were read by the research model.\n'
                                   'Full text extraction: ["None"]\n'
                                   'No published Canary evaluation tested translation.')
    assert automation_entries({}, {'translation_method': 'None used.'}, tmp_path)[-1]['text'].startswith('None used.\n')


def test_appendix_separates_proposed_searches_from_what_ran(tmp_path):
    import httpx
    from canary import coverage_runtime as runtime, methods
    from test_coverage_runtime import rich_plan, work

    runtime.write(tmp_path / 'run.json', {'question': rich_plan()['question']})

    def handler(request):
        last = request.url.params['cursor'] == 'next'
        number = 2 * len(request.url.params['search']) + last
        return httpx.Response(200, json={'results': [work(f'W{number}')],
                                         'meta': {'count': 300, 'next_cursor': None if last else 'next'}})

    first = rich_plan()
    later = dict(first, amendment_reason='A second term appeared in the first results.', queries=[
        dict(id='q2', search='"context annotation" AND recall'), dict(id='q3', search=first['queries'][0]['search'])])
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        runtime.discover(tmp_path, first, root=tmp_path, pages=1, client=client)
        runtime.discover(tmp_path, later, root=tmp_path, pages=2, client=client)
    appendix = methods.report({}, tmp_path)
    entries = {e['label']: e['text'] for s in appendix['sections'] for e in s['entries']}
    assert entries['Added search · q2'].startswith('"context annotation" AND recall')
    first_round, continued = entries['q1 · openalex · Round 1'], entries['q1 · openalex · Round 2']
    supplemental, repeat = entries['q2 · openalex · Round 2'], entries['q3 · openalex · Round 2']
    assert 'Proposed in the original protocol' in first_round
    assert 'Proposed in protocol amendment 1' in supplemental
    assert 'Submitted as: https://api.openalex.org/works?search=%22context+annotation%22+AND+recall' in supplemental
    assert 'Filters: none in the request' in supplemental
    assert 'Page limit for this round: 1' in first_round and 'Page limit for this round: 2' in supplemental
    assert 'Reached the page limit for this round.' in first_round
    assert 'The source returned its final page.' in continued and 'Continues this search from round 1.' in continued
    assert 'Added after the results of round 1 were seen.' in supplemental
    assert 'Repeats the terms of q1.' in repeat and 'Added after' in repeat
    for text in (continued, supplemental, repeat):
        assert 'Records retrieved: 2' in text or 'Records retrieved: 1' in text
        assert 'First search: 20' in text and 'Matches reported by the source: 300' in text
    runtime.write(tmp_path / 'selection.json', {'decisions': [
        dict(work_id=f"W{2 * len(first['queries'][0]['search'])}", decision='include')]})
    entries = {e['label']: e['text'] for s in methods.report({}, tmp_path)['sections'] for e in s['entries']}
    found, = [text for label, text in entries.items() if label.endswith(' · include')]
    assert found.endswith('Found by: q1 · openalex · round 1; q2 · openalex · round 2; q3 · openalex · round 2')
    rows = {(r['query_id'], r['round']): r for r in appendix['searches']}
    assert rows['q1', 1]['retrieved'] == 1 and rows['q1', 2]['retrieved'] == 1
    assert rows['q3', 2]['retrieved'] == 2 and rows['q3', 2]['repeats'] == 'q1'


def test_registry_and_local_receipts_keep_the_request_as_submitted(tmp_path):
    receipts = [dict(query_id='r', source='osf', round=1, status=200, matched=1, retrieved=1, page_limit=3,
                     submitted='https://share.osf.io/trove/index-card-search?cardSearchText=gait&cardSearchFilter%5BresourceType%5D=Registration')]
    (tmp_path / 'additional-source-requests.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in receipts))
    (tmp_path / 'local-search-requests.jsonl').write_text(json.dumps(dict(
        query_id='l', round=1, status=200, matched=0, retrieved=0, submitted='MATCH gait LIMIT 200 OFFSET 0')) + '\n')
    from canary import methods
    entries = {e['label']: e['text'] for e in methods.search_entries(
        searches(tmp_path, {'queries': {}}), {})}
    assert 'Filters: cardSearchFilter[resourceType] = Registration' in entries['r · osf · Round 1']
    assert 'Submitted as: MATCH gait LIMIT 200 OFFSET 0' in entries['l · local_text · Round 1']
    assert 'Filters: none in the request' in entries['l · local_text · Round 1']


def test_only_an_amendment_after_seen_results_marks_a_search_as_added_later(tmp_path):
    from canary import methods
    receipts = [dict(query_id='a', round=1, status=200, matched=0, retrieved=0, requested_at='2026-12-01T10:00:00+00:00'),
                dict(query_id='b', round=1, status=429, requested_at='2026-12-01T10:00:01+00:00'),
                dict(query_id='b', round=2, status=200, matched=2, retrieved=2, requested_at='2026-12-01T11:00:00+00:00'),
                dict(query_id='c', round=2, status=200, matched=3, retrieved=3, requested_at='2026-12-01T11:00:01+00:00'),
                dict(query_id='d', round=2, status=200, matched=1, retrieved=1, requested_at='2026-12-01T11:00:02+00:00')]
    (tmp_path / 'openalex-requests.json').write_text(json.dumps(receipts))
    versions = [dict(recorded_at='2026-12-01T09:00:00+00:00', plan={'queries': [{'id': 'a'}, {'id': 'b'}, {'id': 'd'}]}),
                dict(recorded_at='2026-12-01T10:30:00+00:00', plan={'queries': [{'id': 'c'}]})]
    rows = {(row['query_id'], row['round']): row for row in methods.supplements(searches(tmp_path, {'queries': {}}), versions)}
    assert rows['c', 2]['added_after'] == 1
    assert rows['a', 1]['added_after'] is None and rows['b', 2]['added_after'] is None and rows['d', 2]['added_after'] is None
    assert all(row['added_after'] is None for row in methods.supplements(searches(tmp_path, {'queries': {}}), []))


def test_reviewer_roles_name_the_session_behind_each_step():
    from canary import methods
    view = dict(run=dict(research_model='m', research_effort='high'),
                paper_selection=dict(reviewed_papers=[dict(work_id='W1')]),
                answer=dict(study_results=[dict(id='R1'), dict(id='R2')], studies=[dict(id='S1')]))
    roles = {e['label']: e['text'] for e in methods.role_entries(view, dict(decisions=[dict(work_id='W1'), dict(work_id='W2')]))}
    assert roles['Screening'] == 'Screened by the research session (m, reasoning effort high): 2 records.'
    assert roles['Full-report check'] == 'Checked by the research session (m, reasoning effort high): 1 report.'
    assert roles['Data extraction'].endswith(': 2 results from 1 study.')
    assert roles['Contact with study authors'] == 'No attempt to confirm missing data with study authors was recorded.'


def test_each_session_states_its_part_and_prompt_template(tmp_path):
    from canary import methods
    (tmp_path / 'compile-report.json').write_text(json.dumps({'engine': {'sources': {'coverage_protocol.py': 'f' * 64}}}))
    for role in ('research', 'audit'):
        (tmp_path / f'{role}-prompt.txt').write_text(role)
        (tmp_path / f'{role}-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', reasoning_effort='high')))
    checked = dict(answer=dict(audit=dict(status='complete', checked_claims=3)))
    entries = {e['label']: e['text'] for e in methods.automation_entries(checked, {'translation_method': 'Deepl for abstracts.'}, tmp_path)}
    research, audit = entries[methods.ROLES['research']], entries[methods.ROLES['audit']]
    assert f"Prompt template SHA-256: {'f' * 64}" in research and f"Prompt template SHA-256: {'f' * 64}" in audit
    assert methods.PARTS['research'] in research and methods.AUDITED in research
    assert 'It made no screening decisions.' in audit and methods.CHECKED in audit
    for view, line in [(dict(answer=dict(audit=dict(status='failed', checked_claims=0))), methods.UNAUDITED),
                       (dict(answer=dict(audit=dict(status='partial', checked_claims=2))), methods.PARTLY_AUDITED)]:
        stated = {e['label']: e['text'] for e in methods.automation_entries(view, {}, tmp_path)}
        assert line in stated[methods.ROLES['research']].split('\n')
        assert (methods.ATTEMPTS['audit'] in stated[methods.ROLES['audit']]) == (line == methods.UNAUDITED)
    (tmp_path / 'audit-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', exit_code=1)))
    stopped = {e['label']: e['text'] for e in methods.automation_entries(checked, {}, tmp_path)}
    assert methods.ATTEMPTS['audit'] in stopped[methods.ROLES['audit']]
    rounds = tmp_path / 'rounds-case'
    for number in ('000', '001'):
        (rounds / 'rounds' / number).mkdir(parents=True)
        (rounds / 'rounds' / number / 'audit-prompt.txt').write_text('audit')
        (rounds / 'rounds' / number / 'audit-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', exit_code=0)))
    (rounds / 'research-prompt.txt').write_text('research')
    (rounds / 'research-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', exit_code=0)))
    checks = dict(claim_checks=[dict(claim_id='C1', assessment='supported')])
    history = dict(answer=dict(audit=dict(status='failed', checked_claims=0), claim_revisions=[
        dict(round=0, kind='audit', audit=checks), dict(round=1, kind='audit', status='failed')]))
    by_round = {e['label']: e['text'] for e in methods.automation_entries(history, {}, rounds)}
    assert methods.EARLIER_AUDITED in by_round[methods.ROLES['research']].split('\n')
    assert methods.PARTS['audit'] in by_round[methods.ROLES['audit'] + ' · Round 0']
    assert methods.ATTEMPTS['audit'] in by_round[methods.ROLES['audit'] + ' · Round 1']
    unchecked = dict(claim_checks=[dict(claim_id='C1', assessment='not_checked')])
    for revisions in ([dict(round=0, kind='audit', audit=unchecked), dict(round=1, kind='audit', status='failed')],
                      [dict(round=0, kind='audit', audit=checks)]):
        history['answer']['claim_revisions'] = revisions
        empty = {e['label']: e['text'] for e in methods.automation_entries(history, {}, rounds)}
        assert methods.UNAUDITED in empty[methods.ROLES['research']].split('\n')
    history['answer']['claim_revisions'] = [dict(round=0, kind='audit', audit=unchecked)]
    assert methods.ATTEMPTS['audit'] in {e['label']: e['text'] for e in methods.automation_entries(
        history, {}, rounds)}[methods.ROLES['audit'] + ' · Round 0']
    (rounds / 'rounds' / '001' / 'correction-prompt.txt').write_text('correction')
    (rounds / 'rounds' / '001' / 'correction-receipt.json').write_text(json.dumps(dict(cli_version='1.2', model='m', exit_code=0)))
    for responses, part in (([], methods.ATTEMPTS), ([dict(claim_id='C1', action='revise')], methods.PARTS)):
        history['answer']['claim_revisions'] = [dict(round=1, kind='correction', responses=responses)]
        assert part['correction'] in {e['label']: e['text'] for e in methods.automation_entries(
            history, {}, rounds)}[methods.ROLES['correction'] + ' · Round 1']
    assert entries['Translation'].endswith('No published Canary evaluation tested translation.')
    stale = methods.entry('Translation', 'Deepl for abstracts.\n' + methods.translation_validation('old-evaluation'))
    saved = methods.recited(dict(sections=[dict(title='Automation and checks', entries=[
        methods.entry(methods.ROLES['research'], research), stale])]), None)
    refreshed, translation = saved['sections'][0]['entries']
    assert refreshed['text'].split('\n')[-2] == methods.AUDITED
    assert translation['text'] == 'Deepl for abstracts.\n' + methods.translation_validation(refreshed['evaluation'])
    assert 'old-evaluation' not in translation['text']


def test_a_software_decision_and_a_checked_suggestion_read_differently():
    from canary import methods
    software = {'kind': 'software', 'name': 'Codex CLI', 'model_version': 'm', 'prompt_reference': 'sha256:' + 'a' * 64}
    person = {'kind': 'person', 'name': 'A. Lee', 'role': 'screener', 'identity': 'self_declared'}

    def row(identifier, subject, **actors):
        decision = dict(subject=subject, subject_id='screening:' + subject, judgement='exclude', status='accepted',
                        reason='Wrong outcome.', evidence=['Abstract'], proposed_by=None, decided_by=None, checked_by=None)
        decision.update(actors)
        return dict(id=identifier, replaces=None, recorded_at='2026-12-01', decision=decision)

    roles = {e['label']: e['text'] for e in methods.recorded_roles([
        row('e1', 'W1', decided_by=software), row('e2', 'W2', proposed_by=software, decided_by=person),
        row('e3', 'W3', decided_by=software, checked_by=person), row('e4', 'W4', decided_by=person, checked_by=software)])}
    assert 'Software made this decision. No one checked it.' in roles['Screening · W1']
    assert 'A person decided after a software suggestion.' in roles['Screening · W2']
    assert 'Software made this decision. A person checked it.' in roles['Screening · W3']
    assert 'A person made this decision. Software checked it.' in roles['Screening · W4']


def test_one_screener_and_a_later_claim_audit_is_one_screening_session():
    from canary import methods
    view = dict(answer=dict(audit=dict(status='complete', checked_claims=4)))
    roles = {e['label']: e['text'] for e in methods.role_entries(view, dict(decisions=[dict(work_id='W1')]))}
    assert roles['Screening sessions'] == ('1: the research session. '
                                           'The claim audit checked findings and is not a screening session.')
    assert methods.recorded_roles([]) == []
    view['answer']['audit'] = dict(status='failed')
    roles = {e['label']: e['text'] for e in methods.role_entries(view, dict(decisions=[dict(work_id='W1')]))}
    assert roles['Screening sessions'] == '1: the research session. The claim audit (failed) is not a screening session.'


def test_the_appendix_says_who_grouped_each_synthesis_and_how_it_was_computed():
    graph = {'syntheses': [
        {'id': 'Y1', 'outcome': 'Pain', 'grouping': {'decision': 'combined', 'reason': 'Same comparison and time point.'},
         'method': {'kind': 'statistical', 'description': 'Random-effects meta-analysis.'},
         'statistics': {'software': 'R metafor', 'software_version': '4.6'},
         'reproduction': [{'model': 'dersimonian_laird_random', 'status': 'reproduced'},
                          {'model': 'other', 'status': 'not_recomputed'}]},
        {'id': 'Y2', 'outcome': None, 'grouping': {'decision': 'kept_separate'}, 'method': {'kind': 'narrative'}}],
        'analysis_imports': [{'id': 'A1', 'synthesis_id': 'Y1', 'file_name': 'pain.json', 'file_sha256': 'f' * 64,
                              'software': 'Stata', 'software_version': '18'}]}
    entries = {e['label']: e['text'] for e in methods.synthesis_entries(graph, {'sources': {'meta_analysis.py': 'a' * 64}})}
    assert entries['Grouping of studies'].startswith('The research session grouped the studies into syntheses')
    assert entries['Y1 · Pain'].split('\n') == [
        'Grouping: combined, by the research session. Reason: Same comparison and time point.',
        'Method: statistical. Random-effects meta-analysis.',
        'Computed by the research session with R metafor 4.6.',
        'Canary recomputed the DerSimonian–Laird random-effects analysis, and its result matches the recorded one.',
        'Canary did not recompute the other-model analysis.',
        f"Canary's own pooling code, meta_analysis.py SHA-256 {'a' * 64}, as recorded when the run was compiled.",
        f"Imported analysis A1, pain.json (SHA-256 {'f' * 64}), kept as recorded: computed with Stata 18."]
    assert entries['Y2 · Outside the planned outcomes'] == ('Grouping: kept_separate, by the research session. '
                                                            'Reason: none recorded\nMethod: narrative.')
    unrecorded = {e['label']: e['text'] for e in methods.synthesis_entries(graph, None)}
    assert "The version of Canary's pooling code was not recorded for this run." in unrecorded['Y1 · Pain']
    assert methods.synthesis_entries({}, None) == [methods.entry('Syntheses', 'No synthesis was recorded.')]
    assert methods.ROLES['research'] == 'Screening, extraction and grouping of studies into syntheses'


def test_a_report_with_anchored_passages_is_not_marked_unread_when_people_decide_it():
    from canary import methods
    person = {'kind': 'person', 'name': 'A. Lee', 'role': 'reviewer', 'identity': 'self_declared'}
    decision = {'judgement': 'include', 'status': 'accepted', 'reason': 'Included.', 'decided_by': person}
    records = [dict(id=i, citation=i, retrieval=None, full_text=None) for i in ('W1', 'W2')]
    accounted = {'records': records}
    by_subject = {f'full-report:{i}': [{'id': f'e{i}', 'decision': decision}] for i in ('W1', 'W2')}
    methods._reread({'read_by_canary': ['W2'], 'sections': []}, accounted, by_subject, {}, set())
    assert records[0]['full_text']['read_by_canary'] is False
    assert 'read_by_canary' not in records[1]['full_text']
    assert [row['id'] for row in accounted['unheld']] == ['W1']
