import json

import jsonschema
import pytest

from canary import api_contract, investigations, mcp_server, review_decisions, runs
from test_compact_bundle import prepared
from test_review_decisions_api import review_client  # noqa: F401

PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'author', 'identity': 'self_declared'}
SOFTWARE = {'kind': 'software', 'name': 'Canary', 'model_version': 'm', 'prompt_reference': 'p'}
COMMON = {'synthesis_id': 'Y1', 'pre_specified': True, 'interpretation': None, 'software': None, 'resolution': None}
SUBGROUP = dict(COMMON, kind='subgroup', name='Age', factor='Age', variable_level='study',
                expected_direction='A larger effect in younger children.', comparison='Chi-squared test for subgroup differences',
                interaction_p='0.04', subgroups=[
                    {'level': 'Under 12', 'study_ids': ['S1', 'S2'], 'estimate': 'RR 1.30', 'interval': '1.10 to 1.54',
                     'heterogeneity': 'I² 0%'},
                    {'level': '12 and over', 'study_ids': ['S3'], 'estimate': 'RR 1.05', 'interval': '0.90 to 1.22',
                     'heterogeneity': None}])
REGRESSION = dict(COMMON, kind='meta_regression', name='Dose', factor='Dose', variable_level='study', expected_direction=None,
                  comparison='Wald test', study_ids=['S1', 'S2', 'S3'],
                  terms=[{'term': 'dose', 'estimate': '0.02', 'precision': 'SE 0.01', 'p': '0.04'}])
SENSITIVITY = dict(COMMON, kind='sensitivity', name='Low risk of bias only', pre_specified=False,
                   change='Excluding studies at high risk of bias', result='RR 1.18 (1.02 to 1.37)',
                   robustness='The pooled estimate barely moved.', explores_missing_results=False)
FUNNEL = dict(COMMON, kind='funnel_plot', name='Funnel', figure='Supplement, Figure S3', effect_estimate='log RR',
              precision_measure='Standard error', contours=None)
EGGER = dict(COMMON, kind='asymmetry_test', name='Egger', test="Egger's test", p='0.21', statistic=None)
NOT_DONE = dict(COMMON, kind='not_done', name='Small-study effects', covers='small_study_effects',
                reason='Fewer than ten studies.')


def decision(found, subject=None, status='accepted', **changes):
    subject = subject or f"investigation:{found['synthesis_id']}:{investigations.slug(found['name'])}"
    return dict({'subject': f"{investigations.NAMES.get(found['kind'], 'Analysis')} · {found['synthesis_id']}", 'subject_id': subject,
                 'judgement': found['kind'], 'status': status, 'reason': 'Recorded by the review team.',
                 'evidence': ['Analysis output'], 'proposed_by': None, 'decided_by': PERSON, 'checked_by': None,
                 'investigation': found}, **changes)


def entries(*rows):
    return [dict(id=f'e{n}', replaces=replaces, recorded_at='2026-12-08T10:00:00+00:00', decision=found)
            for n, (found, replaces) in enumerate(rows, 1)]


def test_each_kind_is_recorded_with_its_own_fields_and_a_person_decides_it():
    for found in (SUBGROUP, REGRESSION, SENSITIVITY, FUNNEL, EGGER, NOT_DONE):
        review_decisions.validate(decision(found))
    review_decisions.validate(decision(SUBGROUP, status='proposed', decided_by=None, proposed_by=SOFTWARE))
    for found, subject, problem in (
            ({**SUBGROUP, 'subgroups': []}, None, r'\$\.subgroups'),
            ({**SENSITIVITY, 'factor': 'Age'}, None, 'Additional properties'),
            ({k: v for k, v in FUNNEL.items() if k != 'figure'}, None, "'figure' is a required property"),
            ({**SUBGROUP, 'kind': 'forest_plot'}, None, 'An investigation is one of'),
            (SUBGROUP, 'investigation:Y2:age', 'names a different synthesis'),
            (SUBGROUP, 'investigation:Y1', 'investigation:SYNTHESIS:ANALYSIS')):
        with pytest.raises(ValueError, match=problem):
            review_decisions.validate(decision(found, subject))
    with pytest.raises(ValueError, match='Software may only propose'):
        review_decisions.validate(decision(SUBGROUP, decided_by=SOFTWARE))


def test_a_correction_keeps_the_original_and_different_standing_entries_disagree():
    corrected = dict(SUBGROUP, subgroups=[dict(SUBGROUP['subgroups'][0], estimate='RR 1.28'), SUBGROUP['subgroups'][1]])
    found = investigations.review({'syntheses': [{'id': 'Y1', 'outcome': 'Eradication'}, {'id': 'Y2'}]}, entries(
        (decision(SUBGROUP), None),
        (decision(corrected, status='modified'), 'e1'),
        (decision(SENSITIVITY), None),
        (decision(dict(SENSITIVITY, result='RR 1.40'), decided_by=dict(PERSON, name='B. Ortiz')), None),
        (decision(dict(EGGER, synthesis_id='Y9')), None)))
    age, robust = found['syntheses'][0]['analyses']
    assert [e['subgroups'][0]['estimate'] for e in age['current']] == ['RR 1.28']
    assert [e['subgroups'][0]['estimate'] for e in age['earlier']] == ['RR 1.30'] and not age['disputed']
    assert robust['disputed'] and len(robust['current']) == 2
    assert found['syntheses'][1]['analyses'] == [] and [a['subject_id'] for a in found['unattached']] == ['investigation:Y9:egger']
    assert found['counts'] == {'analyses': 2, 'disputed': 1, 'proposals_not_checked': 0}


def test_an_analysis_id_is_its_name_in_lower_case_words():
    assert [investigations.slug(n) for n in ('Age (years)', 'Größe ≥ 2', '  ', 'x' * 80)] == ['age-years', 'größe-2', '', 'x' * 60]


def test_the_api_cli_and_mcp_read_the_recorded_analyses(tmp_path, review_client, monkeypatch, capsys):  # noqa: F811
    import httpx
    from canary import cli, command_client
    client, registry, _, dispatch = review_client
    workspace = tmp_path / 'review'
    workspace.mkdir()
    prepared(workspace)
    runs.adopt_bundle(workspace, path=registry)
    saved = client.post('/api/runs/review/review-decisions', json={
        'request_id': 'r1', 'expected_last_entry': 'initial', 'interface': 'file_import', 'decision': decision(SUBGROUP)})
    assert saved.status_code == 200, saved.json()
    body = client.get('/api/runs/review/investigations').json()
    jsonschema.validate(body, {'$ref': '#/components/schemas/ReviewInvestigations', 'components': {'schemas': api_contract.schemas()}})
    assert [a['subject_id'] for a in body['unattached']] == ['investigation:Y1:age']
    real = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client', lambda **kwargs: real(transport=httpx.MockTransport(dispatch), **kwargs))
    assert cli.main(['investigations', 'review']) == 0
    assert json.loads(capsys.readouterr().out) == body
    tool = mcp_server.tool_catalog(api_contract.document())['canary_review_investigations']
    assert tool['path'] == '/api/runs/{key}/investigations' and tool['tool'].annotations.readOnlyHint
