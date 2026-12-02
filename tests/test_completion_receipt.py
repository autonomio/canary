"""A scientific session's final response is a receipt for its saved result, not the result itself."""
import hashlib
import json

import pytest

from canary import coverage_protocol as protocol
from canary.coverage_runtime import _accept_completion

SHAPE = {'type': 'object', 'required': ['claim_checks'], 'properties': {'claim_checks': {'type': 'array'}}}


def receipt_for(path, data=None):
    return {'file': path, 'sha256': hashlib.sha256(data if data is not None else b'').hexdigest()}


@pytest.fixture
def round_dir(tmp_path):
    directory = tmp_path / 'rounds' / '002'
    directory.mkdir(parents=True)
    return tmp_path, directory


def accept(directory, reply, saved=None, **options):
    if saved is not None:
        (directory / 'audit.json').write_bytes(saved)
    if reply is not None:
        (directory / 'audit-completion.json').write_bytes(reply if isinstance(reply, bytes) else json.dumps(reply).encode())
    return _accept_completion(directory / 'audit-completion.json', directory / 'audit.json',
                              directory / 'audit-response.json', 'rounds/002/audit.json', SHAPE, **options)


def test_matching_receipt_accepts_the_exact_saved_bytes(round_dir):
    _, directory = round_dir
    saved = json.dumps({'claim_checks': [{'claim_id': 'C1'}]}, indent=1).encode()
    state = accept(directory, receipt_for('rounds/002/audit.json', saved), saved)
    assert state == {'kind': 'receipt', 'sha256': hashlib.sha256(saved).hexdigest(), 'problem': None}
    assert (directory / 'audit-response.json').read_bytes() == saved


def test_receipt_hash_may_carry_sha256sum_output_and_capitals(round_dir):
    _, directory = round_dir
    saved = b'{"claim_checks": []}'
    digest = hashlib.sha256(saved).hexdigest()
    state = accept(directory, {'file': 'rounds/002/audit.json', 'sha256': f'{digest.upper()}  rounds/002/audit.json'}, saved)
    assert state['kind'] == 'receipt' and state['sha256'] == digest


@pytest.mark.parametrize('reply, saved, problem', [
    ({'file': 'audit.json', 'sha256': '0' * 64}, b'{"claim_checks": []}', "names 'audit.json'"),
    ({'file': 'rounds/002/audit.json', 'sha256': 'abc'}, b'{"claim_checks": []}', 'not a 64-character'),
    ({'file': 'rounds/002/audit.json', 'sha256': 7}, b'{"claim_checks": []}', 'not a 64-character'),
    ({'file': 'rounds/002/audit.json', 'sha256': '0' * 64}, b'{"claim_checks": []}', 'does not match rounds/002/audit.json'),
    ({'file': 'rounds/002/audit.json', 'sha256': '0' * 64}, None, 'rounds/002/audit.json does not exist'),
    (b'not json', b'{"claim_checks": []}', 'not a JSON completion receipt'),
    (b'["rounds/002/audit.json"]', b'{"claim_checks": []}', 'not a JSON completion receipt'),
    ({'file': 'rounds/002/audit.json'}, b'{"claim_checks": []}', 'exactly two fields'),
    ({'file': 'rounds/002/audit.json', 'sha256': '0' * 64, 'note': 'done'}, b'{"claim_checks": []}', 'exactly two fields'),
    ({'sha256': '0' * 64}, b'{"claim_checks": []}', 'exactly two fields'),
])
def test_unverifiable_receipt_names_its_problem_and_accepts_nothing(round_dir, reply, saved, problem):
    _, directory = round_dir
    state = accept(directory, reply, saved)
    assert state['kind'] is None and problem in state['problem']
    assert not (directory / 'audit-response.json').exists()


def test_digest_is_bare_or_sha256sum_output_never_trailing_punctuation(round_dir):
    _, directory = round_dir
    saved = b'{"claim_checks": []}'
    digest = hashlib.sha256(saved).hexdigest()
    assert accept(directory, {'file': 'rounds/002/audit.json', 'sha256': f'{digest} *rounds/002/audit.json'}, saved)['kind'] == 'receipt'
    for malformed in (digest + '!!!', digest + ',', digest + '0', 'sha256:' + digest):
        (directory / 'audit-response.json').unlink(missing_ok=True)
        state = accept(directory, {'file': 'rounds/002/audit.json', 'sha256': malformed}, saved)
        assert 'not a 64-character' in state['problem'], malformed
        assert not (directory / 'audit-response.json').exists()


def test_result_path_that_is_not_a_readable_file_is_named_as_such(round_dir):
    _, directory = round_dir
    (directory / 'audit.json').mkdir()
    state = accept(directory, {'file': 'rounds/002/audit.json', 'sha256': '0' * 64})
    assert state['problem'] == 'rounds/002/audit.json does not exist or is not a file'


def test_role_review_can_own_the_schema_check(round_dir):
    _, directory = round_dir
    wrong = b'{"claim_checks": {}}'
    state = accept(directory, receipt_for('rounds/002/audit.json', wrong), wrong, validate=False)
    assert state['kind'] == 'receipt' and (directory / 'audit-response.json').read_bytes() == wrong


def test_saved_result_must_be_json_that_matches_the_role_schema(round_dir):
    _, directory = round_dir
    invalid = b'{"claim_checks": '
    assert 'is not valid JSON' in accept(directory, receipt_for('rounds/002/audit.json', invalid), invalid)['problem']
    wrong = b'{"claim_checks": {}}'
    state = accept(directory, receipt_for('rounds/002/audit.json', wrong), wrong)
    assert 'does not match its schema at claim_checks' in state['problem']
    missing = b'{}'
    state = accept(directory, receipt_for('rounds/002/audit.json', missing), missing)
    assert 'does not match its schema at the top level' in state['problem']
    assert not (directory / 'audit-response.json').exists()


def test_full_response_reply_is_kept_as_before(round_dir):
    _, directory = round_dir
    full = json.dumps({'claim_checks': [], 'audit_complete': True}).encode()
    state = accept(directory, full, b'{"claim_checks": ["older draft"]}')
    assert state['kind'] == 'response' and state['problem'] is None
    assert (directory / 'audit-response.json').read_bytes() == full


def test_no_final_response_accepts_nothing_without_a_problem(round_dir):
    _, directory = round_dir
    assert accept(directory, None, b'{"claim_checks": []}') == {'kind': None, 'sha256': None, 'problem': None}
    assert not (directory / 'audit-response.json').exists()


def test_protocol_asks_for_a_receipt_instead_of_repeating_the_result():
    schema = protocol.completion_schema('rounds/001/correction.json')
    assert schema['required'] == ['file', 'sha256'] and schema['additionalProperties'] is False
    assert schema['properties']['file']['enum'] == ['rounds/001/correction.json']
    instruction = protocol.completion_instruction('rounds/001/correction.json')
    assert 'sha256sum rounds/001/correction.json' in instruction and 'do not repeat its contents' in instruction
    research = protocol.research_prompt('Synthetic question?', 'canary-tools', 50)
    correction = protocol.correction_prompt('Synthetic question?', 'canary-tools', 1)
    retry = protocol.correction_retry_prompt(1, 'Synthetic problem')
    for text in (research, correction, retry):
        assert 'same JSON' not in text
    assert 'then return its completion receipt' in retry
    receipt_retry = protocol.completion_retry_prompt('rounds/001/correction.json', 'Synthetic mismatch')
    assert 'Synthetic mismatch' in receipt_retry and 'only receipt retry' in receipt_retry


def test_audit_round_prompt_points_at_the_round_files():
    prompt = protocol.audit_round_prompt(protocol.audit_prompt('Synthetic question?', 'canary-tools'), 2)
    assert 'Persist rounds/002/audit.json as you go' in prompt
    assert 'complete rounds/002/audit-schema.json JSON' in prompt
    assert 'Persist audit.json' not in prompt and ' audit-schema.json JSON' not in prompt.replace('rounds/002/audit-schema.json', '')


def test_dashboard_discloses_receipt_retries_and_unverified_results(tmp_path):
    from test_coverage_evidence_ui import run_dashboard
    retry = {'role': 'audit_001', 'problem': 'The receipt SHA-256 does not match rounds/001/audit.json',
             'rejected_at': '2026-12-02T00:00:00Z', 'rejected_completion_sha256': 'c' * 64, 'resumed': True}
    graph = {'claim_revisions': [
        {'kind': 'research', 'round': 0},
        {'kind': 'audit', 'round': 1, 'receipt': {'completion': {
            'file': 'rounds/001/audit.json', 'kind': 'receipt', 'sha256': 'ab' * 32, 'problem': None, 'retry': retry}}},
        {'kind': 'correction', 'round': 2, 'failure': 'RuntimeError: synthetic', 'receipt': {'completion': {
            'file': 'rounds/002/correction.json', 'kind': None, 'sha256': None,
            'problem': 'rounds/002/correction.json does not exist'}}},
        {'kind': 'audit', 'round': 2, 'receipt': {'completion': {
            'file': 'rounds/002/audit.json', 'kind': 'receipt', 'sha256': 'ef' * 32, 'problem': None}}},
        {'kind': 'audit', 'round': 3, 'receipt': {'completion': {
            'file': 'rounds/003/audit.json', 'kind': 'response', 'sha256': '12' * 32, 'problem': None,
            'retry': dict(retry, role='audit_003')}}}]}
    run_dashboard(tmp_path, graph, r'''
const html=completionRetryHtml(graph);
assert.ok(html.includes("Audit round 1 · Canary could not verify the session's first receipt for rounds/001/audit.json. The receipt SHA-256 does not match rounds/001/audit.json. The same session was asked once to fix it; the saved result was then accepted (SHA-256 abababababab…)."));
assert.ok(html.includes('<p role="alert">Correction round 2 · Canary could not verify the session\'s receipt for rounds/002/correction.json; no result from this session was accepted: rounds/002/correction.json does not exist.</p>'));
assert.ok(!html.includes('Audit round 2'));
assert.ok(html.includes("Audit round 3 · Canary could not verify the session's first receipt for rounds/003/audit.json. The receipt SHA-256 does not match rounds/001/audit.json. The same session was asked once to fix it; its final reply was the full result itself, which Canary kept without a receipt."));
assert.ok(!html.includes('121212121212'));
''')
