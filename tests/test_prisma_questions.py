import jsonschema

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
                                            replaces=replaces)).json()['last_entry']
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
    assert contact['answers'][0]['evidence'] == ['Author statement']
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
