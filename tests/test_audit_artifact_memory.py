"""The live audit payload and answer readers are used concurrently by the service."""

import json
import tracemalloc

import pytest

from canary import artifact_json, coverage_export, dashboard, runs


@pytest.mark.parametrize('operation', ['projection', 'summary', 'research'])
def test_large_audit_artifacts_do_not_widen_the_json_input(tmp_path, operation):
    question = 'Can the synthetic effect \U0001d6fc be reproduced?'
    history = [{'round': 1, 'kind': 'correction', 'investigation': {'text': 'a' * (8 * 1024**2)}}]
    artifact = {
        'question': question, 'claims': [{'id': 'C1', 'text': 'Synthetic finding.'}],
        'claim_revisions': history,
        'research_status': 'candidate_research_pending_audit',
    }
    (tmp_path / 'run.json').write_text(json.dumps({'question': question, 'kind': 'question'}), encoding='utf-8')
    path = tmp_path / ('payload.json' if operation == 'projection' else 'answer.json')
    path.write_text(json.dumps(artifact, ensure_ascii=False), encoding='utf-8')
    size = path.stat().st_size

    tracemalloc.start()
    try:
        if operation == 'projection':
            result = coverage_export.export_bundle(tmp_path)['answer']
        elif operation == 'summary':
            result = runs.answer_metadata(tmp_path)
        else:
            result = dashboard.research_bundle(tmp_path)['answer']
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    if operation == 'summary':
        assert result.question == question
        assert result.claims_count == 1
    else:
        assert result['question'] == question
        assert result['claim_revisions'] == history
    # Leave space for the raw bytes, the decoded value and projection overhead.
    # A full UCS-4 input buffer exceeds this threshold before parsing begins.
    assert peak < 4 * size


@pytest.mark.parametrize('body', [
    br'{"legacy":"\ud800","valid":"\ud835\udefc"}',
    br'{"integer":123456789012345678901234567890,"numbers":[-0.0,5e-324,1.7976931348623157e308]}',
    br'{"repeat":0,"repeat":1,"values":[NaN,Infinity,-Infinity]}',
])
def test_artifact_reader_preserves_existing_json_values(tmp_path, body):
    path = tmp_path / 'answer.json'
    path.write_bytes(body)
    assert json.dumps(artifact_json.read(path)) == json.dumps(json.loads(body.decode('utf-8')))
