import jsonschema
import pytest

from canary import api_contract, prisma, prisma_questions, runs
from test_compact_bundle import prepared
from test_review_decisions_api import review_client  # noqa: F401

PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}
SOFTWARE = {'kind': 'software', 'name': 'Canary', 'model_version': 'gpt-6.1-sol', 'prompt_reference': 'prompts/prisma.md'}


def answer(element, judgement, reason, *evidence, **fields):
    return dict({'subject': 'PRISMA ' + element, 'subject_id': 'prisma:' + element, 'judgement': judgement,
                 'status': 'accepted', 'reason': reason, 'evidence': list(evidence) or ['Author statement'],
                 'proposed_by': None, 'decided_by': PERSON, 'checked_by': None}, **fields)


def saved(tmp_path, registry):
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    return workspace


def test_every_group_names_known_elements_once_and_each_shared_question_stays_within_them():
    known = {f"{item['id']}:{n}" for item in prisma.catalogue()['items'] for n in range(1, len(item['elements']) + 1)}
    assert len(prisma_questions.ELEMENTS) == len(set(prisma_questions.ELEMENTS)) == 42
    assert set(prisma_questions.ELEMENTS) <= known
    for _, _, members in prisma_questions.SHARED.values():
        assert set(members) <= set(prisma_questions.ELEMENTS)
    assert prisma_questions.judgements('8:3') == ['reported', 'partial', 'not_used']
    assert prisma_questions.judgements('8:2') == ['reported', 'partial']


def test_questions_list_each_element_with_its_answers_and_who_supplied_them(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    route = '/api/runs/review/review-decisions'
    last = 'initial'
    for n, (record, replaces) in enumerate([
            (answer('8:2', 'reported', 'We emailed the corresponding authors twice.'), None),
            (answer('5:4', 'partial', 'Grouped by dose.', decided_by=dict(PERSON, name='B. Ortiz')), None),
            (answer('7:2', 'reported', 'No date limits.', status='proposed', proposed_by=SOFTWARE, decided_by=None), None)]):
        last = client.post(route, json=dict(request_id=f'q{n}', expected_last_entry=last, decision=record,
                                            replaces=replaces, **({'interface': 'file_import'} if n == 0 else {}))).json()['last_entry']
    found = client.get('/api/runs/review/prisma/questions')
    assert found.status_code == 200
    body = found.json()
    jsonschema.validate(body, {'$ref': '#/components/schemas/PrismaQuestions',
                               'components': {'schemas': api_contract.schemas()}})
    assert body['edition'] == last
    assert [g['id'] for g in body['groups']] == ['background', 'searches', 'selection', 'outcomes', 'tools', 'updates']
    elements = {q['element']: q for g in body['groups'] for q in g['elements']}
    contact = elements['8:2']
    assert contact['status'] == 'complete' and contact['shared'] == 'contact' and not contact['conditional']
    assert [(a['label'], a['text'], a['by'], a['judgement']) for a in contact['answers']] == [
        ('Author', 'We emailed the corresponding authors twice.', 'A. Lee, author', 'reported')]
    assert contact['answers'][0]['evidence'] == ['Author statement'] and contact['answers'][0]['interface'] == 'file_import'
    assert elements['5:4']['answers'][0]['interface'] is None
    assert elements['5:4']['answers'][0]['by'] == 'B. Ortiz, author' and elements['5:4']['status'] == 'partial'
    proposal = elements['7:2']['answers']
    assert [(a['label'], a['by']) for a in proposal] == [('Software proposal', 'Canary (software)')]
    assert elements['7:2']['status'] == 'missing'
    assert elements['6:5']['conditional'] and elements['6:5']['judgements'] == ['reported', 'partial', 'not_used']
    assert elements['3:1']['requirement'] == prisma.catalogue()['items'][2]['elements'][0]
    assert {s['id']: s['elements'] for s in body['shared']}['contact'] == ['8:2', '9:2', '11:7', '14:6', '15:7']
    assert {s['id']: s['conditional'] for s in body['shared']} == {
        'contact': False, 'translation': True, 'thresholds': False, 'tools': True}


def test_questions_need_a_finished_review(review_client):  # noqa: F811
    client, *_ = review_client
    assert client.get('/api/runs/missing/prisma/questions').status_code == 404


def checklist(client):
    return {f"{item['id']}:{n}": element for item in client.get('/api/runs/review/prisma/checklist').json()['items']
            for n, element in enumerate(item['elements'], 1)}


def test_one_person_answers_several_elements_and_a_malformed_answer_is_named_while_the_rest_are_saved(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    route = '/api/runs/review/prisma/answers'
    request = {'request_id': 'pass-1', 'expected_last_entry': 'initial', 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'cli',
               'answers': [{'element': '3:1', 'judgement': 'reported', 'text': 'Dosing advice varies by sport.'},
                           {'element': '7:2', 'judgement': 'not_used', 'text': 'No limits.'},
                           {'element': '6:5', 'judgement': 'not_used', 'text': 'No organisations were contacted.'},
                           {'element': '99:1', 'judgement': 'reported', 'text': 'Unknown.'},
                           'malformed',
                           {'element': '12:3', 'judgement': 'reported', 'text': 'Odds ratios were re-expressed as risk ratios.',
                            'evidence': ['Supplement S2']}]}
    jsonschema.validate({**request, 'answers': [request['answers'][0]]}, {'$ref': '#/components/schemas/PrismaAnswersRequest',
                                                                          'components': {'schemas': api_contract.schemas()}})
    receipt = client.post(route, json=request)
    assert receipt.status_code == 200
    body = receipt.json()
    jsonschema.validate(body, {'$ref': '#/components/schemas/PrismaAnswersReceipt', 'components': {'schemas': api_contract.schemas()}})
    assert body['saved'] == 3
    assert [(r['index'], r['element'], r['status']) for r in body['results']] == [
        (0, '3:1', 'saved'), (1, '7:2', 'invalid'), (2, '6:5', 'saved'), (3, '99:1', 'invalid'), (4, None, 'invalid'),
        (5, '12:3', 'saved')]
    assert body['results'][1]['error'] == 'Element 7:2 takes the judgement reported or partial'
    assert body['results'][3]['error'] == ("'99:1' is not an element only an author answers; "
                                           "see GET /prisma/questions for the 42 that are")
    edition = client.get('/api/runs/review/review-decisions').json()
    assert edition['last_entry'] == body['last_entry'] and len(edition['entries']) == 3
    assert client.post(route, json=request).json() == body
    found = checklist(client)
    assert found['3:1']['status'] == 'complete' and found['3:1']['passages'][0]['supplier'] == 'author'
    assert (found['3:1']['passages'][0]['by'], found['3:1']['passages'][0]['interface']) == ('A. Lee, author', 'cli')
    assert {e['interface'] for e in edition['entries']} == {'cli'}
    assert '<p>A. Lee · reported · Recorded with the CLI</p>' in client.get('/api/runs/review/prisma/report').text
    assert client.post(route, json=dict(request, request_id='pass-3', interface='telegram')).status_code == 400
    assert found['6:5']['status'] == 'inapplicable'
    assert found['6:5']['passages'][0]['text'] == 'No organisations were contacted.'
    assert found['12:3']['passages'][0]['evidence'][1:] == ['Supplement S2']
    stale = client.post(route, json=dict(request, request_id='pass-2'))
    assert stale.status_code == 409 and stale.json()['code'] == 'review_conflict'
    assert client.post(route, json=dict(request, by={'name': 'A. Lee'})).status_code == 400
    assert client.post('/api/runs/missing/prisma/answers', json=request).status_code == 404


def test_a_changed_answer_keeps_the_original_and_two_people_s_answers_show_as_a_disagreement(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    route = '/api/runs/review/prisma/answers'
    first = client.post(route, json={'request_id': 'a', 'expected_last_entry': 'initial', 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'dashboard',
                                     'answers': [{'element': '10b:2', 'judgement': 'partial', 'text': 'Missing doses were assumed zero.'}]}).json()
    original = first['results'][0]['entries'][0]
    changed = client.post(route, json={'request_id': 'b', 'expected_last_entry': first['last_entry'],
                                       'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'dashboard',
                                       'answers': [{'element': '10b:2', 'judgement': 'reported', 'replaces': original,
                                                    'text': 'Missing doses were assumed to be the protocol dose.'}]}).json()
    assert changed['saved'] == 1
    again = client.post(route, json={'request_id': 'c', 'expected_last_entry': changed['last_entry'],
                                     'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'dashboard',
                                     'answers': [{'element': '10b:2', 'judgement': 'reported', 'replaces': original, 'text': 'Twice.'}]}).json()
    assert again['results'][0]['error'] == 'This decision has already been corrected'
    entries = client.get('/api/runs/review/review-decisions').json()['entries']
    assert [e['decision']['reason'] for e in entries] == ['Missing doses were assumed zero.',
                                                          'Missing doses were assumed to be the protocol dose.']
    assert checklist(client)['10b:2']['status'] == 'complete'
    other = client.post(route, json={'request_id': 'd', 'expected_last_entry': changed['last_entry'],
                                     'by': {'name': 'B. Ortiz', 'role': 'reviewer'}, 'interface': 'mcp',
                                     'answers': [{'element': '10b:2', 'judgement': 'reported', 'text': 'No assumptions were made.'}]}).json()
    found = checklist(client)['10b:2']
    assert other['saved'] == 1 and found['basis'] == 'unresolved_decisions' and found['status'] == 'partial'
    assert [(p['by'], p['interface']) for p in found['passages']] == [('A. Lee, author', 'dashboard'), ('B. Ortiz, reviewer', 'mcp')]
    questions = {q['element']: q for g in client.get('/api/runs/review/prisma/questions').json()['groups'] for q in g['elements']}
    assert [a['interface'] for a in questions['10b:2']['answers']] == ['dashboard', 'mcp']
    assert [p['text'] for p in found['passages']] == ['Missing doses were assumed to be the protocol dose.', 'No assumptions were made.']


def test_one_answer_to_a_shared_question_answers_each_of_its_elements_citing_the_same_statement(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    route = '/api/runs/review/prisma/answers'
    by = {'name': 'A. Lee', 'role': 'author'}
    route_body = {'by': by, 'interface': 'mcp'}
    text = 'We emailed corresponding authors twice for missing data, bias details and outcome definitions.'
    body = client.post(route, json={'request_id': 's', 'expected_last_entry': 'initial', **route_body, 'answers': [
        {'question': 'contact', 'judgement': 'reported', 'text': text},
        {'question': 'translation', 'judgement': 'not_used', 'text': 'Every report was in English.'},
        {'question': 'thresholds', 'judgement': 'not_used', 'text': 'None.'},
        {'question': 'contact', 'element': '8:2', 'judgement': 'reported', 'text': 'Both.'}]}).json()
    assert [(r['question'], r['status']) for r in body['results']] == [
        ('contact', 'saved'), ('translation', 'saved'), ('thresholds', 'invalid'), ('contact', 'invalid')]
    statement = body['results'][0]['entries'][0]
    assert len(body['results'][0]['entries']) == 6
    found = checklist(client)
    for element in ('8:2', '9:2', '11:7', '14:6', '15:7'):
        assert found[element]['status'] == 'complete'
        assert found[element]['passages'][-1]['text'] == text
        assert found[element]['passages'][-1]['evidence'][1:] == [statement, 'Author statement']
    assert found['8:3']['status'] == found['9:4']['status'] == 'inapplicable'
    links = client.get('/api/runs/review/prisma/checklist').json()['links']
    assert not [link for link in links['unresolved'] if link['evidence'] == statement]
    corrected = client.post(route, json={'request_id': 't', 'expected_last_entry': body['last_entry'], **route_body, 'answers': [
        {'question': 'contact', 'judgement': 'partial', 'text': 'Only for missing data.', 'replaces': statement}]}).json()
    assert corrected['saved'] == 1 and len(corrected['results'][0]['entries']) == 6
    found = checklist(client)
    assert {found[e]['status'] for e in ('8:2', '9:2', '11:7', '14:6', '15:7')} == {'partial'}
    assert [p['text'] for p in found['9:2']['passages'] if p['supplier'] == 'author'] == ['Only for missing data.']
    entries = client.get('/api/runs/review/review-decisions').json()['entries']
    assert entries[0]['decision']['reason'] == text and len(entries) == 9 + 6
    repeated = client.post(route, json={'request_id': 'u', 'expected_last_entry': corrected['last_entry'], **route_body, 'answers': [
        {'question': 'contact', 'judgement': 'partial', 'text': 'Again.', 'replaces': statement}]}).json()
    assert repeated['saved'] == 0 and repeated['last_entry'] == corrected['last_entry']
    assert len(client.get('/api/runs/review/review-decisions').json()['entries']) == 15


def test_canary_s_own_record_prefills_answers_that_name_their_source_and_resolve():
    appendix = {'protocol_versions': [
        {'number': 1, 'author': 'A. Lee', 'plan': {'rationale': ['Dosing advice varies.', 'No review covers youth sport.']}},
        {'number': 2, 'recorded_at': '2026-12-01T10:00:00+00:00', 'changed': ['queries'], 'reason': 'Added a register.'},
        {'number': 3, 'recorded_at': '2026-12-02T10:00:00+00:00', 'changed': ['outcomes'], 'reason': 'Added sleep quality.'}],
        'flow': {'update': {'earlier_reports': 1200, 'new_reports': 14, 'earlier_studies': 30, 'new_studies': 3}}}
    view = {'answer': {'syntheses': [
        {'id': 'Y1', 'name': 'Sprint time', 'grouping': {'decision': 'combined', 'reason': 'Same population and comparator.'}},
        {'id': 'Y2', 'grouping': {'decision': 'separate', 'reason': ''}},
        {'id': 'Y3', 'grouping': {'decision': 'separate', 'reason': 'Different dose ranges.'}}, 'malformed']},
        'paper_selection': {'selection': {'translation_method': {'screening': 'Machine translation of abstracts',
                                                                 'extraction': 'A native speaker checked each table'}}}}
    found = prisma_questions.prefills(view, appendix)
    assert set(found) == {'3:2', '10a:3', '5:4', '8:3', '9:4', '16a:2'}
    assert found['3:2'] == {'text': 'Dosing advice varies.\nNo review covers youth sport.',
                            'evidence': ['/methods/protocol_versions/0/plan/rationale'],
                            'source': 'The rationale in protocol version 1, written by A. Lee'}
    assert found['10a:3']['text'] == ('Amendment 2, recorded 2026-12-02T10:00:00+00:00: changed the outcomes. '
                                      'Reason: Added sleep quality.')
    assert found['5:4']['text'].splitlines() == ['Sprint time: combined. Reason: Same population and comparator.',
                                                 'Y3: kept separate. Reason: Different dose ranges.']
    assert found['8:3']['text'] == found['9:4']['text'] == ('Screening: Machine translation of abstracts\n'
                                                           'Extraction: A native speaker checked each table')
    assert found['16a:2']['text'] == ('This review updates an earlier Canary run. It includes 1,200 reports from that review '
                                      'and 14 newly found. It includes 30 studies from that review and 3 new studies.')
    for prefill in found.values():
        for path in prefill['evidence']:
            parts = path.split('/')[1:]
            assert prisma._found(appendix, parts[1:]) if parts[0] == 'methods' else prisma._found(view, parts)
    unnamed = dict(appendix, protocol_versions=[dict(appendix['protocol_versions'][0], author='Not recorded')])
    assert prisma_questions.prefills({}, unnamed)['3:2']['source'] == 'The rationale in protocol version 1, its author not recorded'
    assert prisma_questions.prefills({'answer': 'malformed', 'paper_selection': []}, {'protocol_versions': ['x'], 'flow': []}) == {}
    misread = {'protocol_versions': [{'number': 1}, {'number': 2, 'changed': 'outcomes_draft', 'reason': 'Typo.'}]}
    assert '10a:3' not in prisma_questions.prefills({}, misread)


def test_a_damaged_history_fails_the_whole_batch_instead_of_each_answer(tmp_path, monkeypatch):
    from canary import review_history
    workspace = saved(tmp_path, tmp_path / 'registry.json')

    def damaged(*args, **kwargs):
        raise review_history.ReviewStorageError('Review decision changed since it was recorded')
    monkeypatch.setattr(review_history, '_record', damaged)
    with pytest.raises(review_history.ReviewStorageError):
        prisma_questions.record(workspace, {'request_id': 'x', 'expected_last_entry': 'initial', 'interface': 'cli',
                                            'by': {'name': 'A. Lee', 'role': 'author'},
                                            'answers': [{'element': '3:1', 'judgement': 'reported', 'text': 'Known.'}]},
                                store=tmp_path / 'store')


def test_agents_read_the_questions_and_record_a_person_s_answers_through_the_same_api():
    from canary import mcp_server
    catalog = mcp_server.tool_catalog(api_contract.document())
    read, write = catalog['canary_prisma_questions'], catalog['canary_record_prisma_answers']
    assert (read['method'], read['path']) == ('get', '/api/runs/{key}/prisma/questions')
    assert (write['method'], write['path']) == ('post', '/api/runs/{key}/prisma/answers')
    assert read['tool'].annotations.readOnlyHint and not write['tool'].annotations.readOnlyHint
    assert write['stamped'] and 'interface' not in write['tool'].inputSchema['properties']
    assert 'the named person gave' in write['tool'].description
    jsonschema.validate({'key': 'review', 'request_id': 'agent-1', 'expected_last_entry': 'initial',
                         'by': {'name': 'A. Lee', 'role': 'author'},
                         'answers': [{'question': 'contact', 'judgement': 'reported', 'text': 'Emailed twice.'}]},
                        write['tool'].inputSchema)


def cli_client(monkeypatch, dispatch):
    import httpx
    from canary import command_client
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=httpx.MockTransport(dispatch), **kwargs))


def test_the_cli_lists_questions_and_records_an_answer_or_a_shared_answer(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    import json
    from canary import cli
    client, registry, _, dispatch = review_client
    saved(tmp_path, registry)
    cli_client(monkeypatch, dispatch)
    assert cli.main(['checklist', 'review', '--questions']) == 0
    assert [g['id'] for g in json.loads(capsys.readouterr().out)['groups']][0] == 'background'
    assert cli.main(['checklist', 'review', '--answer', '7:6', '--judgement', 'not_used', '--text', 'The search was not validated.',
                     '--by', 'A. Lee', '--role', 'author']) == 0
    assert json.loads(capsys.readouterr().out)['saved'] == 1
    assert cli.main(['checklist', 'review', '--answer', 'translation', '--judgement', 'reported', '--text', 'DeepL, checked by C. Wu.',
                     '--evidence', 'Supplement S3', '--by', 'A. Lee', '--role', 'author']) == 0
    assert len(json.loads(capsys.readouterr().out)['results'][0]['entries']) == 3
    assert cli.main(['checklist', 'review', '--answer', '8:2', '--judgement', 'not_used', '--text', 'No.',
                     '--by', 'A. Lee', '--role', 'author']) == 1
    assert 'Element 8:2 takes the judgement reported or partial' in capsys.readouterr().err
    assert cli.main(['checklist', 'review', '--answer', '8:2', '--judgement', 'reported', '--text', 'Emailed.']) == 1
    assert '--by and --role' in capsys.readouterr().err
    found = checklist(client)
    assert found['7:6']['status'] == 'inapplicable' and found['7:6']['passages'][0]['interface'] == 'cli'
    assert found['9:4']['passages'][0]['evidence'][2:] == ['Supplement S3']


def test_the_guided_pass_asks_shared_questions_once_offers_prefills_and_can_stop_at_any_point(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    from canary import checklist_cli, cli
    client, registry, _, dispatch = review_client
    saved(tmp_path, registry)
    cli_client(monkeypatch, dispatch)
    monkeypatch.setattr(prisma_questions, 'prefills', lambda view, appendix: {'3:2': {
        'text': 'No review covers youth sport.', 'evidence': ['/answer/question'], 'source': 'The rationale in protocol version 1'}})
    monkeypatch.setattr(checklist_cli.sys.stdin, 'isatty', lambda: True)
    replies = iter(['A. Lee', '', 'r', 'Emailed authors twice.', 'n', 'All reports were in English.', 'x', '', '',
                    'p', '', 'r', '', 'q'])
    monkeypatch.setattr('builtins.input', lambda prompt='': next(replies))
    assert cli.main(['checklist', 'review', '--guided']) == 0
    out = capsys.readouterr().out
    assert '[1/' in out and 'Contacting investigators (answers 8:2, 9:2, 11:7, 14:6, 15:7)' in out
    assert 'Canary record · The rationale in protocol version 1:\n    No review covers youth sport.' in out
    assert '  No answer given; skipped.' in out
    found = checklist(client)
    assert {found[e]['status'] for e in ('8:2', '9:2', '11:7', '14:6', '15:7')} == {'complete'}
    assert found['8:3']['status'] == found['9:4']['status'] == 'inapplicable'
    assert found['3:2']['status'] == 'complete' and found['3:2']['passages'][0]['evidence'][1:] == ['/answer/question']
    assert found['3:2']['passages'][0]['by'] == 'A. Lee, author'
    assert found['3:3']['status'] == 'missing'
    assert out.rstrip().endswith('not reached.') and '3 saved' in out


def test_the_guided_pass_needs_a_terminal(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    from canary import checklist_cli, cli
    _, registry, _, dispatch = review_client
    saved(tmp_path, registry)
    cli_client(monkeypatch, dispatch)
    monkeypatch.setattr(checklist_cli.sys.stdin, 'isatty', lambda: False)
    assert cli.main(['checklist', 'review', '--guided']) == 1
    assert '--guided needs a terminal' in capsys.readouterr().err


def test_the_dashboard_labels_each_answer_and_offers_answers_only_where_an_author_has_not_given_one(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    def element(requirement, status, passages=()):
        return {'requirement': requirement, 'basis': 'saved_run' if passages else 'not_recorded', 'status': status,
                'location': '#answer-8-1' if passages else None, 'passages': list(passages)}
    author = {'text': 'We emailed the authors.', 'evidence': ['E1', 'Author statement'], 'supplier': 'author',
              'by': 'A. Lee, author', 'interface': 'mcp'}
    item = {'id': '8', 'title': 'Selection process', 'heading': 'Methods', 'status': 'partial', 'reader_question': 'Q', 'see_also': [],
            'missing_elements': [], 'elements': [
                element('Report how many reviewers screened.', 'complete', [{'text': 'Screened by the research session.',
                                                                             'evidence': ['/methods/sections/2'], 'supplier': 'run'}]),
                dict(element('Report contact with investigators.', 'complete', [author]), location='#answer-8-2'),
                element('If translated, report how.', 'missing'), element('Automation.', 'missing'),
                element('External classifier.', 'missing'), element('Internal classifier.', 'missing'),
                element('Prioritised screening.', 'missing'), element('If crowdsourced, report how.', 'missing')]}
    def question(key, conditional, answers=(), **extra):
        return dict({'element': key, 'item': '8', 'title': 'Selection process', 'reader_question': 'Q', 'requirement': 'R',
                     'status': 'missing', 'conditional': conditional, 'shared': None, 'answers': list(answers), 'prefill': None,
                     'judgements': ['reported', 'partial', 'not_used'] if conditional else ['reported', 'partial']}, **extra)
    questions = {'edition': 'E1', 'shared': [{'id': 'translation', 'title': 'Translation', 'question': 'How?', 'elements': ['8:3', '9:4'],
                                              'conditional': True, 'judgements': ['reported', 'partial', 'not_used']}],
                 'groups': [{'id': 'selection', 'title': 'Selection and extraction outside Canary', 'elements': [
                     question('8:2', False, [{'label': 'Author', 'text': 'We emailed the authors.', 'evidence': ['Author statement'],
                                              'judgement': 'reported', 'entry': 'E1', 'by': 'A. Lee, author', 'recorded_at': None,
                                              'interface': 'mcp'}]),
                     question('8:3', True, shared='translation', prefill={'text': 'Machine translation.', 'evidence': ['/x'],
                                                                         'source': 'The translation method recorded for the run'}),
                     question('8:8', True, [{'label': 'Software proposal', 'text': 'No crowdsourcing.', 'evidence': ['/y'],
                                             'judgement': 'not_used', 'entry': 'E2', 'by': 'Canary (software)', 'recorded_at': None,
                                             'interface': None}]),
                     question('8:1', False, [{'label': 'Software proposal', 'text': 'Two screened.', 'evidence': ['/z'],
                                              'judgement': 'reported', 'entry': 'E3', 'by': 'Canary (software)', 'recorded_at': None,
                                              'interface': None}])]}]}
    report = {'items': [item], 'counts': [], 'availability': [], 'title': None, 'selection_summary': [],
              'links': {'edition': 'E1', 'checked': 1, 'resolved': 1, 'unresolved': [], 'unchecked': []}}
    run_dashboard(tmp_path, {'report': report, 'questions': questions}, r'''
global.localStorage={getItem:()=>JSON.stringify({name:"A. Lee",role:"author"})};
const shown=checklistHtml(graph.report,"review",graph.questions);
assert.match(shown,/<span class="checklist-supplier" data-supplier="record">Canary record<\/span> The methods appendix/);
assert.match(shown,/<span class="checklist-supplier" data-supplier="author">Author<\/span> A\. Lee, author · MCP · <a href="[^"]+E1">Recorded decision<\/a> · <button type="button" class="text-action checklist-change" data-change-answer="8:2" data-entry="E1">Change answer<\/button>/);
assert.doesNotMatch(shown,/data-answer-element="8:2"/);
assert.match(shown,/<li value="3" data-element="8:3">/);
assert.match(shown,/<li value="8" data-element="8:8">/);
assert.match(shown,/data-answer-element="8:3" data-use-prefill>Use this answer/);
assert.match(shown,/data-answer-element="8:3" data-not-used>Didn’t apply/);
assert.match(shown,/Shares a question with 9:4/);
assert.match(shown,/<span class="checklist-supplier" data-supplier="proposal">Software proposal<\/span> Canary \(software\) · Didn’t apply · Proposed, not checked\. It counts once you accept it\./);
assert.match(shown,/3 of the 4 elements only an author can answer have no author answer yet\./);
assert.match(shown,/id="checklist-person-name" autocomplete="name" value="A\. Lee"/);
assert.match(shown,/data-guided-start>Answer the gaps/);
assert.match(shown,/<h4>Not reported<\/h4>.*Automation\./s);
assert.doesNotMatch(checklistHtml(graph.report,"review"),/checklist-author|data-answer-element/);
const element=key=>shown.split(`data-element="${key}">`)[1].split('</li>')[0];
const panel=(html,name)=>{const start=html.indexOf(`<div class="${name}">`) >= 0 ? html.indexOf(`<div class="${name}">`) : html.search(new RegExp(`<div[^>]* class="${name}">`));
  if(start<0) return null; let depth=0; const tags=/<\/?div\b[^>]*>/g; tags.lastIndex=start; let m;
  while((m=tags.exec(html))){ depth+=m[0][1]==='/' ? -1 : 1; if(!depth) return html.slice(start,tags.lastIndex); } return null;};
assert.equal(panel(element('8:8'),'checklist-answer'),null);
assert.match(panel(element('8:8'),'checklist-proposal'),/No crowdsourcing\./);
const answered=panel(element('8:1'),'checklist-answer');
assert.match(answered,/Screened by the research session\./);
assert.doesNotMatch(answered,/checklist-proposal|Two screened/);
assert.ok(element('8:1').indexOf(answered)+answered.length<=element('8:1').indexOf('<div class="checklist-proposal">'));
''')


def test_a_shared_correction_replaces_each_element_answer_s_latest_correction(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    route = '/api/runs/review/prisma/answers'

    def post(request_id, last, by, answers):
        return client.post(route, json={'request_id': request_id, 'expected_last_entry': last, 'by': {'name': by, 'role': 'author'},
                                        'interface': 'dashboard', 'answers': answers}).json()
    first = post('a', 'initial', 'A. Lee', [{'question': 'translation', 'judgement': 'reported', 'text': 'DeepL for every table.'},
                                            {'question': 'tools', 'judgement': 'not_used', 'text': 'RoB 2 as published.'}])
    translation, element_83, _ = first['results'][0]['entries']
    tools = first['results'][1]['entries']
    alone = post('b', first['last_entry'], 'A. Lee', [
        {'element': '8:3', 'judgement': 'reported', 'replaces': element_83, 'text': 'A native speaker translated every table.'}])
    assert alone['saved'] == 1, alone
    assert [p['text'] for p in checklist(client)['8:3']['passages'] if p['supplier'] == 'author'] == [
        'A native speaker translated every table.']
    other = post('c', alone['last_entry'], 'B. Ortiz', [
        {'element': '11:5', 'judgement': 'reported', 'replaces': tools[1], 'text': 'We adapted the extraction form.'},
        {'element': '14:4', 'judgement': 'reported', 'text': 'A new tool, in Supplement S4.'}])
    assert other['saved'] == 2, other
    corrected = post('d', other['last_entry'], 'A. Lee', [
        {'question': 'translation', 'judgement': 'reported', 'replaces': translation,
         'text': 'DeepL, then a native speaker checked every table.'},
        {'question': 'tools', 'judgement': 'reported', 'replaces': tools[0], 'text': 'We adapted RoB 2 for crossover trials.'}])
    assert corrected['saved'] == 2, corrected
    found = checklist(client)
    for element, text in (('8:3', 'DeepL, then a native speaker checked every table.'),
                          ('9:4', 'DeepL, then a native speaker checked every table.'),
                          ('11:5', 'We adapted RoB 2 for crossover trials.'), ('14:3', 'We adapted RoB 2 for crossover trials.')):
        assert [p['text'] for p in found[element]['passages'] if p['supplier'] == 'author'] == [text], element
        assert found[element]['basis'] == 'reported'
    assert [p['text'] for p in found['14:4']['passages'] if p['supplier'] == 'author'] == [
        'A new tool, in Supplement S4.', 'We adapted RoB 2 for crossover trials.']
    assert found['14:4']['basis'] == 'unresolved_decisions'


@pytest.mark.parametrize('answer', [
    {'element': '1:1', 'judgement': 'reported', 'text': 'A run-supplied field.'},
    {'element': '24a:1', 'judgement': 'reported', 'text': 'A disclosure.'},
    {'question': ['contact'], 'judgement': 'reported', 'text': 'x'}, {'question': {'contact': 1}, 'judgement': 'reported', 'text': 'x'},
    {'question': 5, 'judgement': 'reported', 'text': 'x'}, {'element': ['3:1'], 'judgement': 'reported', 'text': 'x'},
    {'element': {'3:1': 1}, 'judgement': 'reported', 'text': 'x'}, {'element': '3:1', 'judgement': ['reported'], 'text': 'x'},
    {'element': '3:1', 'judgement': {'reported': 1}, 'text': 'x'}, {'element': '3:1', 'judgement': 'reported', 'text': ['x']},
    {'element': '3:1', 'judgement': 'reported', 'text': 'x', 'evidence': [1]},
    {'element': '3:1', 'judgement': 'reported', 'text': 'x', 'evidence': 'one'},
    {'element': '3:1', 'judgement': 'reported', 'text': 'x', 'replaces': ['e']},
    {'element': '3:1', 'judgement': 'reported', 'text': 'x', 'replaces': {'e': 1}}, None, 7, ['3:1']])
def test_a_malformed_or_out_of_contract_answer_is_named_and_the_others_are_saved(tmp_path, review_client, answer):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    body = client.post('/api/runs/review/prisma/answers', json={
        'request_id': 'fuzz', 'expected_last_entry': 'initial', 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'cli',
        'answers': [answer, {'element': '3:1', 'judgement': 'reported', 'text': 'Known.'}]})
    assert body.status_code == 200, body.json()
    assert [r['status'] for r in body.json()['results']] == ['invalid', 'saved']


def test_a_prefill_is_never_recorded_as_the_reason_an_element_did_not_apply(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    from canary import checklist_cli, cli
    from test_coverage_evidence_ui import run_dashboard
    client, registry, _, dispatch = review_client
    saved(tmp_path, registry)
    cli_client(monkeypatch, dispatch)
    monkeypatch.setattr(prisma_questions, 'prefills', lambda view, appendix: {'3:3': {
        'text': 'An earlier review exists.', 'evidence': ['/answer/question'], 'source': 'The plan'}})
    monkeypatch.setattr(checklist_cli.sys.stdin, 'isatty', lambda: True)
    replies = iter(['A. Lee', '', '', '', '', '', '', '', 'n', '', 'q'])
    prompts = []
    monkeypatch.setattr('builtins.input', lambda prompt='': (prompts.append(prompt), next(replies))[1])
    assert cli.main(['checklist', 'review', '--guided']) == 0
    assert '  Why did it not apply? ' in prompts and not any('keeps the Canary record' in p for p in prompts)
    assert '  No answer given; skipped.' in capsys.readouterr().out
    assert checklist(client)['3:3']['status'] == 'missing'
    run_dashboard(tmp_path, {}, r'''
global.document={getElementById:()=>({value:"A. Lee",focus(){}})};
const status={textContent:""};
const form={dataset:{id:"3:3",kind:"element",prefillText:"An earlier review exists.",prefillEvidence:"/answer/question"},
  elements:{text:{value:"An earlier review exists."},evidence:{value:"/answer/question"}},
  querySelector:s=>s===".answer-status"?status:s.includes(":checked")?{value:"not_used"}:{disabled:false}};
global.fetch=()=>{throw new Error("nothing is sent")};
(async()=>{
  assert.equal(await saveAnswer(form,"E1"),null);
  assert.equal(status.textContent,"Say why it did not apply; Canary’s suggested answer is not a reason.");
})().catch(error=>{console.error(error);process.exitCode=1;});
''')


def test_a_standalone_request_id_with_a_colon_never_passes_for_a_saved_batch(tmp_path, review_client):  # noqa: F811
    client, registry, _, _ = review_client
    saved(tmp_path, registry)
    first = answer('3:1', 'reported', 'Known.')
    standalone = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'x:1', 'expected_last_entry': 'initial', 'decision': first}).json()['last_entry']
    stale = client.post('/api/runs/review/prisma/answers', json={
        'request_id': 'x', 'expected_last_entry': 'initial', 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'cli',
        'answers': [{'element': '3:1', 'judgement': 'reported', 'text': 'Known.'},
                    {'element': '3:2', 'judgement': 'reported', 'text': 'Needed.'}]})
    assert stale.status_code == 409
    fresh = client.post('/api/runs/review/prisma/answers', json={
        'request_id': 'x', 'expected_last_entry': standalone, 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'cli',
        'answers': [{'element': '3:1', 'judgement': 'reported', 'text': 'Known.'}]}).json()
    assert fresh['results'][0]['error'] == 'This request ID already belongs to a different submission'
    batch = client.post('/api/runs/review/prisma/answers', json={
        'request_id': 'y', 'expected_last_entry': standalone, 'by': {'name': 'A. Lee', 'role': 'author'}, 'interface': 'cli',
        'answers': [{'element': '3:2', 'judgement': 'reported', 'text': 'Needed.'}]}).json()
    retry = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'y:1', 'expected_last_entry': standalone,
        'decision': prisma_questions.decision('3:2', 'reported', 'Needed.', ['Author statement'],
                                              {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'},
                                              correction=False)})
    assert batch['saved'] == 1 and retry.status_code == 409
    entries = client.get('/api/runs/review/review-decisions').json()['entries']
    assert [e.get('batch') for e in entries] == [None, 'y']


def test_prefills_keep_each_protocol_version_s_own_position_and_number():
    appendix = {'protocol_versions': ['damaged', {'number': 1, 'author': 'A. Lee', 'plan': {'rationale': 'Needed.'}}, 7,
                                      {'number': 2, 'recorded_at': 'T2', 'changed': ['outcomes'], 'reason': 'Added sleep.'}]}
    found = prisma_questions.prefills({}, appendix)
    assert found['3:2']['evidence'] == ['/methods/protocol_versions/1/plan/rationale']
    assert found['3:2']['source'] == 'The rationale in protocol version 1, written by A. Lee'
    assert found['10a:3'] == {'text': 'Amendment 1, recorded T2: changed the outcomes. Reason: Added sleep.',
                              'evidence': ['/methods/protocol_versions/3'], 'source': 'Protocol amendments that changed the outcomes'}
    for prefill in found.values():
        assert all(prisma._found(appendix, path.split('/')[2:]) for path in prefill['evidence'])


def test_the_guided_pass_offers_every_element_without_an_author_answer(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    from canary import checklist_cli, cli
    _, registry, _, dispatch = review_client
    saved(tmp_path, registry)
    cli_client(monkeypatch, dispatch)
    original = prisma_questions.collect

    def recorded(*args, **kwargs):
        found = original(*args, **kwargs)
        for group in found['groups']:
            for q in group['elements']:
                q['status'] = 'partial'
        return found
    monkeypatch.setattr(prisma_questions, 'collect', recorded)
    monkeypatch.setattr(checklist_cli.sys.stdin, 'isatty', lambda: True)
    replies = iter(['A. Lee', '', 'q'])
    monkeypatch.setattr('builtins.input', lambda prompt='': next(replies))
    assert cli.main(['checklist', 'review', '--guided']) == 0
    assert '[1/34] Contacting investigators' in capsys.readouterr().out
