"""Frozen synthetic fixtures for the audit's check of the figures a supported claim states; no model call."""
import json
from fractions import Fraction
from pathlib import Path

import jsonschema
import pytest
from test_audit_validation import review
from test_corrections import audit_for, prepared, response
from test_coverage_evidence_ui import run_dashboard
from test_research_bundle import completed, seed
from test_synthesis import RESULTS, statistical

from canary import api_contract, corrections, coverage_export
from canary import audit_validation as audit
from canary import coverage_protocol as protocol
from canary import coverage_runtime as engine
from canary.cited_figures import FigureAudit, Finding
from canary.figure_reader import values


def uncited_figures(payload: dict, claim: dict, passages: dict) -> list[str] | None:
    """Distinguish an unchecked claim from a claim with no missing figures."""
    finding = FigureAudit(payload, passages).check(claim)
    return None if finding.unreadable else finding.missing


def payload_for(statement: str, passage: str, **extra: object) -> tuple[dict, dict]:
    """Build a claim with one cited passage and optional study records."""
    passages = {'P1': {'id': 'P1', 'reference_id': 'W1', 'text': passage}}
    claim = {'id': 'C1', 'text': statement, 'evidence_ids': ['E1'], 'study_result_ids': extra.pop('results', [])}
    payload = {'claims': [claim],
               'evidence': [{'id': 'E1', 'passage_ids': ['P1'], 'reference_ids': ['W1']}],
               'references': [{'id': 'W1', 'year': 2013, 'authors': ['Ada Synthwell']}],
               'study_results': [], 'syntheses': []}
    payload.update(extra)
    return payload, passages


def missing(statement: str, passage: str, **extra: object) -> list[str] | None:
    """Check one claim against a synthetic passage."""
    payload, passages = payload_for(statement, passage, **extra)
    return uncited_figures(payload, payload['claims'][0], passages)


def test_a_figure_only_an_uncited_passage_states_is_named() -> None:
    assert missing('Agent A versus 0.7% buffer B lowered event rates (ratio 0.64).',
                   'Agent A versus standard buffer B (ratio 0.64).') == ['0.7%']


@pytest.mark.parametrize('statement, passage', [
    ('Buffer B at 0.7% was the comparator.', 'Buffer B at .7% was the comparator.'),
    ('Buffer B at 0.70% was the comparator.', 'Buffer B at 0.7% was the comparator.'),
    ('Nine runs were pooled.', 'Nine runs were pooled.'),
    ('9 runs were pooled.', 'nine runs were pooled.'),
    ('Counts reached 1200 colonies.', 'Counts reached 1.2 × 10^3 colonies.'),
    ('Counts reached 1.2 × 10^3 colonies.', 'Counts reached 1,200 colonies.'),
    ('In 1760 infants.', 'In 1,760 infants.'),
    ('The difference was -0.76 points.', 'The difference was −0.76 points.'),
    ('The difference was −0.60 points (95% CI −0.76 to −0.44).', '20.60 (20.76, 20.44)'),
    ('The interaction was F(1,370) = 12.64.', 'condition 1 370 012.64 .000'),
    ('Times were 40.23 and 40.31 min.', 'placebo and decaf (40.2361.98, 40.3161.22 min respectively)'),
    ('Scores were 4.5 versus 4.2.', 'THA 4-5 (2.3) placebo 4·2 (2-0)'),
    ('The test gave F = 24.19 with p = 0.001.', 'F 24/19 significance 0/001'),
    ('Rate ratio 0.64 (95% CI 0.51–0.80).', 'rate ratio 0.64, CI 0.51 to 0.80'),
    ('Pain improved on a 0–100 mm visual analogue scale.', 'Pain on a 100 mm VAS improved.'),
    ('Synthwell et al.’s 2014 review found a lower rate.', 'The review found a lower rate.'),
    ('Synthwell et al. (2012 online; 2013 issue) found a lower rate.', 'The review found a lower rate.'),
    ('Synthwell (2013: 40 units) found a lower rate.', 'The review found a lower rate across 40 units.'),
    ('Across the inspection of 52 relevant full publications, effects varied.', 'Effects varied.'),
    ('In the 52-publication inspection, effects varied.', 'Effects varied.'),
    ('Event rate fell [3].', 'Event rate fell.'),
    ('The count reached 1.23 × 10^3.', 'The count reached 1230.'),
    ('The count reached 1230.', 'The count reached 1.23 × 10^3.'),
    ('The 95% CIs were 1.2 to 1.5.', 'CI 1.2 to 1.5.'),
    ('A 95%-CI of 1.2 to 1.5.', 'CI 1.2 to 1.5.'),
    ('The CI (95%) was 1.2 to 1.5.', 'CI 1.2 to 1.5.'),
    ('Confidence intervals (95%) were 1.2 to 1.5.', 'CI 1.2 to 1.5.'),
    ('A credible interval of 95% ran 1.2 to 1.5.', 'CrI 1.2 to 1.5.'),
    ('With p = 0.05.', 'P<0/05 and 0/83.'),
    ('CI 95%: 1.2 to 1.5.', 'CI 1.2 to 1.5.'),
    ('The 95% CI was 10 to 20.', 'The 95% CI [10, 20] held.'),
    ('The range was 3 to 9.', 'Values ranged [3–9].'),
    ('72 units and 70 students.', 'Seventy-two units and seventy students.'),
    ('Thirteen of 19 runs.', 'thirteen of nineteen runs.'),
    ('Synthwell and colleagues\u2019 (2013) review found a lower rate.', 'The review found a lower rate.'),
    ('The inspection of 52 publications found 31 supporting reports.', 'Reports were found.'),
    ('A 95% CI of 1.2 to 1.5 was given.', 'CI 1.2 to 1.5.'),
])
def test_the_measurement_readings_count_a_figure_as_stated(statement: str, passage: str) -> None:
    assert missing(statement, passage) == []


@pytest.mark.parametrize('statement, passage, named', [
    ('Enrolment ran 2008–2019.', 'Enrolment ran across a decade.', ['2008', '2019']),
    ('Assessment ran in June 2013.', 'Assessment ran in June.', ['2013']),
    ('Assessment ran from March 2012 to June 2014.', 'Assessment ran from March to June.', ['2012', '2014']),
    ('Recruitment (March 2013 to June 2014, 40 units) was complete.', 'Recruitment of 40 units was complete.',
     ['2013', '2014']),
    ('A threshold of 0.2 defined frailty.', 'The index ranges from 0 to 1.', ['0.2']),
    ('Doses of 0.7% and 3% were compared.', 'Doses of 3% and 0.77% were compared.', ['0.7%']),
    ('Inspection of 52 runs found 12 effects.', 'Twelve effects were found.', ['52']),
    ('Children received 0.9% saline.', 'Children aged 0-9 years received normal saline.', ['0.9%']),
    ('The dose was 1.5 mg.', 'In 1/5 participants the dose was given.', ['1.5']),
    ('A value of 19.05 was recorded.', 'Visits on 2019-05-12 and 2-1 were recorded.', ['19.05']),
    ('The study enrolled 27 participants.', 'Participants were recruited as previously described [27].', ['27']),
    ('Five trials found 4 effects.', 'Trials found effects [3–5].', ['4']),
    ('Three groups were compared.', 'Counts reached 1.23 × 10^3.', []),
    ('Mean count 1.23 g.', 'Counts reached 1.23 × 10^3.', ['1.23']),
    ('In 3 groups counts reached 10 units.', 'Counts reached 1.23 × 10^3.', ['3', '10']),
    ('The count reached 1.23 × 10^6.', 'The count reached 1.23 × 10^3.', ['1.23 × 10^6']),
    ('In 95% of units the ratio was 1.2.', 'The ratio was 1.2.', ['95%']),
    ('Children received 0.9% saline.', 'Children aged 0-9 years received saline. Recruitment began 2020-01.',
     ['0.9%']),
    ('Children received 0.9% saline.', 'Aged 0-9 years, seen 12/05, 05/2019 and 31-12.', ['0.9%']),
    ('The 95% CI was reported as 95% CI 10% to 20%.', 'The upper bound was 20%.', ['10%']),
    ('The CI 10%–20% held.', 'The upper bound was 20%.', ['10%']),
    ('The CI 10%, 20% held.', 'The upper bound was 20%.', ['10%']),
    ('A 95% CI (10% to 20%) held.', 'The upper bound was 20%.', ['10%']),
    ('The dose was 9 mg.', 'The dose was 0\u00b79 mg.', ['9']),
    ('Group sizes were 24 and 19.', 'F 24/19 significance 0/001', ['24', '19']),
    ('The 95% CI was [10, 20].', 'The 95% CI was 10 to 30.', ['20']),
    ('Counts ranged from 1.23 \u00d7 10\u00b3 to 1.23 \u00d7 10\u2076.', 'Counts varied.',
     ['1.23 \u00d7 10\u00b3', '1.23 \u00d7 10\u2076']),
    ('Seventy-three units.', 'Seventy-two units.', []),
    ('73 units.', 'Seventy-two units.', ['73']),
])
def test_a_figure_stated_nowhere_cited_stays_named(statement: str, passage: str, named: list[str]) -> None:
    assert missing(statement, passage) == named


def calculated(inputs: list[dict]) -> dict:
    """Build a calculated difference with the given inputs."""
    return {'id': 'S1', 'reference_ids': ['W1'], 'outcome_result': {'estimate': {
        'text': '-24.3', 'passage_ids': ['P1'], 'origin': 'calculated',
        'calculation': {'inputs': inputs, 'formula': 'a - b', 'assumptions': []}}}}


def test_a_calculated_value_whose_inputs_come_from_cited_passages_counts_as_stated() -> None:
    result = calculated([{'name': 'a', 'value': '-21.3', 'unit': 'min', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '3.0', 'unit': 'min', 'passage_ids': ['P1']}])
    assert missing('The calculated difference was −24.3 minutes.', 'Changes were −21.3 and +3.0 minutes.',
                   results=['S1'], study_results=[result]) == []


@pytest.mark.parametrize('inputs', [[], [{'name': 'a', 'value': '-21.3', 'unit': 'min', 'passage_ids': []}]])
def test_a_calculated_value_without_a_sourced_input_counts_as_unstated(inputs: list[dict]) -> None:
    assert missing('The calculated difference was −24.3 minutes.', 'Changes were −21.3.',
                   results=['S1'], study_results=[calculated(inputs)]) == ['24.3']


def test_an_input_passage_is_cited_through_the_study_result_and_must_be_readable() -> None:
    result = calculated([{'name': 'a', 'value': '-21.3', 'unit': 'min', 'passage_ids': ['P9']},
                         {'name': 'b', 'value': '3.0', 'unit': 'min', 'passage_ids': ['P1']}])
    payload, passages = payload_for('The calculated difference was −24.3 minutes.', 'Change was +3.0.',
                                    results=['S1'], study_results=[result])
    assert uncited_figures(payload, payload['claims'][0], passages) is None
    passages['P9'] = {'id': 'P9', 'reference_id': 'W1', 'text': 'Change was −21.3.'}
    assert uncited_figures(payload, payload['claims'][0], passages) == []


def test_a_recorded_value_counts_only_when_a_passage_it_cites_states_it() -> None:
    result = {'id': 'S1', 'reference_ids': ['W1'], 'outcome_result': {'quantities': [{'kind': 'dose', 'value': {
        'text': '0.7', 'passage_ids': ['P1'], 'origin': 'reported', 'calculation': None}, 'unit': '%'}]}}
    assert missing('Versus 0.7% buffer B.', 'Versus standard buffer B.',
                   results=['S1'], study_results=[result]) == ['0.7%']
    assert missing('Versus 0.7% buffer B.', 'Versus 0.7% buffer B.', results=['S1'], study_results=[result]) == []


def pooled(statement: str, synthesis: dict, kind: str = 'derived_comparison') -> list[str] | None:
    """Check what a synthesis contributes to a claim of this kind."""
    payload, passages = payload_for(statement, 'Runs reported breaking force.', study_results=RESULTS,
                                    syntheses=[synthesis])
    payload['claims'][0]['kind'] = kind
    passages['R1-p1'] = {'id': 'R1-p1', 'reference_id': 'R1', 'text': 'Breaking force was recorded.'}
    return uncited_figures(payload, payload['claims'][0], passages)


def test_a_synthesis_vouches_only_for_the_analyses_canary_reproduced() -> None:
    statement = 'Pooled mean difference 3.0 (1.61 to 4.39; I\u00b2 50%).'
    assert pooled(statement, statistical()) == []
    assert pooled('Pooled mean difference 3.0 (1.04 to 4.96).', statistical()) == []
    off = statistical(analyses=[dict(statistical()['statistics']['analyses'][0], estimate=3.4, lower=1.9, upper=4.8)])
    assert pooled('Pooled mean difference 3.4 (1.9 to 4.8).', off) == ['3.4', '1.9', '4.8']
    assert pooled(statement, dict(statistical(), claim_ids=['C2'])) == ['3.0', '1.61', '4.39', '50%']


def test_an_estimate_a_synthesis_imports_from_a_review_counts_only_when_a_cited_passage_states_it() -> None:
    imported = dict(statistical(), explanation={'direction': 'Lower.', 'size': 'Imported review estimate 0.81.',
                                                'differences': '', 'design_and_bias': ''}, statistics=None)
    assert pooled('The review estimate was 0.81.', imported) == ['0.81']
    payload, passages = payload_for('The review estimate was 0.81.', 'The review reported RR 0.81.',
                                    study_results=RESULTS, syntheses=[imported])
    payload['claims'][0]['kind'] = 'derived_comparison'
    passages['R1-p1'] = {'id': 'R1-p1', 'reference_id': 'R1', 'text': 'Breaking force was recorded.'}
    assert uncited_figures(payload, payload['claims'][0], passages) == []


@pytest.mark.parametrize('decision', ['combined', 'kept_separate'])
def test_another_studys_result_in_a_synthesis_lends_only_a_derived_comparison_its_figures(decision: str) -> None:
    other = {'id': 'R2', 'reference_ids': ['W2'], 'passage_ids': ['P2']}
    synthesis = {'id': 'SY1', 'claim_ids': ['C1'], 'study_result_ids': ['R2'], 'grouping': {'decision': decision}}
    for kind, named in (('reported_finding', ['0.9%']), ('source_record', ['0.9%']), (None, ['0.9%']),
                        ('derived_comparison', [])):
        payload, passages = payload_for('Children received 0.9% saline.', 'Children received normal saline.',
                                        study_results=[other], syntheses=[synthesis])
        payload['claims'][0]['kind'] = kind
        passages['P2'] = {'id': 'P2', 'reference_id': 'W2', 'text': 'Children received 0.9% saline.'}
        assert uncited_figures(payload, payload['claims'][0], passages) == named


def test_a_synthesis_lends_its_reproduced_analyses_only_to_a_derived_comparison() -> None:
    assert pooled('Pooled mean difference 3.0 (1.61 to 4.39).', statistical(), kind='reported_finding') == [
        '3.0', '1.61', '4.39']


def test_a_cited_passage_without_text_leaves_the_claim_unjudged() -> None:
    payload, _ = payload_for('Versus 0.7% buffer B.', 'Versus standard buffer B.')
    assert uncited_figures(payload, payload['claims'][0], {}) is None


def bound(tmp_path: Path, statement: str, assessment: str = 'supported') -> tuple[dict, dict]:
    """Return the payload and the check recorded for its first claim."""
    payload = seed(tmp_path, text='Agent A versus standard buffer B lowered event rates in 8 runs.')
    payload['claims'][0]['text'] = statement
    raw = review()
    raw['claim_checks'][0]['assessment'] = assessment
    return payload, audit.bind(payload, raw)['claim_checks'][0]


def test_binding_faults_a_supported_claim_and_names_the_figure_and_the_claim(tmp_path: Path) -> None:
    payload, check = bound(tmp_path, 'Agent A versus 0.7% buffer B lowered event rates in 8 runs.')
    assert check['assessment'] == 'correction_needed'
    assert check['issue_types'] == ['figure_not_in_cited_passage']
    assert check['uncited_figures'] == ['0.7%']
    assert check['reviewer_reason'] == 'Synthetic inspected scope.'
    assert 'C1' in check['reason'] and '0.7%' in check['reason'] and 'drop the figure' in check['reason']
    assert audit.current(payload, payload['claims'][0], check)
    jsonschema.validate(check, {'$ref': '#/components/schemas/RecordedClaimCheck',
                                'components': {'schemas': api_contract.schemas()}})


def test_binding_keeps_a_supported_claim_whose_figures_its_passages_state(tmp_path: Path) -> None:
    _, check = bound(tmp_path, 'Agent A versus standard buffer B lowered event rates in 8 runs.')
    assert check['assessment'] == 'supported' and 'uncited_figures' not in check
    _, check = bound(tmp_path, 'Agent A versus standard buffer B lowered event rates in 7 runs.')
    assert check['assessment'] == 'correction_needed' and check['uncited_figures'] == ['7']


def test_binding_keeps_the_structural_and_independence_objections_beside_the_figure(tmp_path: Path) -> None:
    payload = seed(tmp_path, text='Agent A versus standard buffer B lowered event rates in 8 runs.')
    payload['claims'][0]['text'] = 'Agent A versus 0.7% buffer B lowered event rates in 8 runs.'
    payload['claim_review_checks'] = [{'blocking': True, 'claim_ids': ['C1'], 'message': 'Synthetic structural block.'}]
    raw = review()
    raw['claim_checks'][0]['independence_evidence_ids'] = ['E1', 'E9']
    check = audit.bind(payload, raw)['claim_checks'][0]
    assert check['assessment'] == 'correction_needed'
    assert check['issue_types'] == ['figure_not_in_cited_passage', 'other', 'unsupported_independence']
    assert check['uncited_figures'] == ['0.7%'] and check['reviewer_reason'] == 'Synthetic inspected scope.'
    assert all(text in check['reason'] for text in ('0.7%', 'Synthetic structural block.',
                                                    'Independent study support is required.'))
    jsonschema.validate(check, {'$ref': '#/components/schemas/RecordedClaimCheck',
                                'components': {'schemas': api_contract.schemas()}})


@pytest.mark.parametrize('assessment', ['correction_needed', 'unresolved'])
def test_binding_leaves_other_verdicts_as_the_auditor_recorded_them(tmp_path: Path, assessment: str) -> None:
    _, check = bound(tmp_path, 'Agent A versus 0.7% buffer B lowered event rates.', assessment)
    assert check['assessment'] == assessment and 'uncited_figures' not in check


def test_the_audit_protocol_names_the_issue_type() -> None:
    assert 'figure_not_in_cited_passage' in protocol.AUDIT_ISSUE_TYPES
    assert 'figure_not_in_cited_passage' in protocol.audit_schema()['properties']['claim_checks']['items'][
        'properties']['issue_types']['items']['enum']
    prompt = protocol.audit_prompt('Question?', 'canary')
    assert 'issue type figure_not_in_cited_passage, naming the figure' in prompt
    assert 'calculates it from inputs their own passages state' in prompt
    assert 'for a derived comparison, when a study result of a synthesis listing it records it' in prompt
    assert 'does not support a claim of another kind' in prompt
    assert 'an estimate a synthesis imports from a review needs a cited passage' in prompt


def export_finding(tmp_path: Path) -> None:
    """Publish a current finding on the same statement in both research records."""
    _, payload = completed(tmp_path)
    payload['claims'][0]['text'] = 'A synthetic attributed finding in 12 runs.'
    (tmp_path/'payload.json').write_text(json.dumps(payload))
    investigation = tmp_path/'investigation.json'
    investigation.write_text(json.dumps(dict(json.loads(investigation.read_text()), claims=payload['claims'])))
    (tmp_path/'audit.json').write_text(json.dumps(audit.bind(payload, review())))
    coverage_export.export_bundle(tmp_path)


def test_a_changed_statement_cannot_inherit_the_old_statements_missing_figures(tmp_path: Path) -> None:
    export_finding(tmp_path)
    path = tmp_path/'investigation.json'
    investigation = json.loads(path.read_text())
    investigation['claims'][0]['text'] = 'An updated finding.'
    path.write_text(json.dumps(investigation))
    coverage_export.export_bundle(tmp_path)
    check = json.loads((tmp_path/'answer.json').read_text())['source_checks'][0]
    assert check['assessment'] == 'not_checked'
    assert 'uncited_figures' not in check
    assert 'figure_not_in_cited_passage' not in check['issue_types']
    assert 'reviewer_reason' not in check
    assert 'uncited_figures' in json.loads((tmp_path/'audit.json').read_text())['claim_checks'][0]


def test_the_dashboard_shows_the_figures_and_the_original_rationale(tmp_path: Path) -> None:
    export_finding(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    assert graph['source_checks'][0]['assessment'] == 'correction_needed'
    assert graph['source_checks'][0]['uncited_figures'] == ['12']
    run_dashboard(tmp_path, graph, """
assert.match(sourceCheckHtml(graph,graph.claims[0]),/figure not in cited passage/);
assert.match(sourceCheckHtml(graph,graph.claims[0]),/Figures no cited passage states: 12/);
assert.match(sourceCheckHtml(graph,graph.claims[0]),/Original auditor rationale/);
graph.source_checks[0].uncited_figures=['0.3%'];
assert.match(sourceCheckHtml(graph,graph.claims[0]),/0[.]3 equals 30%.*18 percentage points/);
""")


def test_the_dashboard_renders_a_source_check_whose_lists_are_malformed(tmp_path: Path) -> None:
    export_finding(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    graph['source_checks'][0].update(uncited_figures='0.9%', figures_not_checked_passage_ids='P1', issue_types='other',
                                     validation_issues='broken')
    run_dashboard(tmp_path, graph, """
const html=sourceCheckHtml(graph,graph.claims[0]);
assert.match(html,/Why this assessment/);
assert.doesNotMatch(html,/Figures no cited passage states|Figures not checked|Audit output validation/);
graph.source_checks[0].uncited_figures=['12', 7, null];
assert.match(sourceCheckHtml(graph,graph.claims[0]),/Figures no cited passage states: 12</);
""")


def test_the_fault_lasts_until_a_correction_drops_the_figure_and_withholds_the_claim_at_the_limit(tmp_path: Path) -> None:
    prepared(tmp_path, rounds=3, text='Agent A was compared with standard buffer B in 8 runs.')
    raw = engine.read(tmp_path/'investigation.json')
    raw['claims'][0]['text'] = 'Agent A was compared with 0.7% buffer B in 8 runs.'
    engine.write(tmp_path/'investigation.json', raw)
    payload = engine.bind_payload(tmp_path)
    verdicts = []
    for text in ('Agent A was compared with 0.7% buffer B in 8 runs.',
                 'Agent A was compared with standard buffer B in 8 runs.',
                 'Agent A was compared with 0.7% buffer B in eight runs.'):
        bound = audit.bind(payload, audit_for(payload))
        check = bound['claim_checks'][0]
        verdicts.append((check['assessment'], check.get('uncited_figures')))
        if check['assessment'] == 'correction_needed':
            assert corrections.targets(payload, bound) == ['C1']
        revision = response(payload)
        revision['investigation']['claims'][0]['text'] = text
        proposed, _ = corrections.apply(payload, bound, revision)
        payload = engine.bind_payload(tmp_path, investigation=proposed)
    final_bound = audit.bind(payload, audit_for(payload))
    assert verdicts == [('correction_needed', ['0.7%']), ('correction_needed', ['0.7%']), ('supported', None)]
    assert final_bound['claim_checks'][0]['uncited_figures'] == ['0.7%']
    withheld, = corrections.finalize(payload, final_bound, [])['withheld_claims']
    assert withheld['final_check']['issue_types'] == ['figure_not_in_cited_passage']
    assert '0.7%' in withheld['reason'] and not corrections.links_only(withheld['final_check'])


ALTERED = [('uncited_figures', '0.7%'), ('uncited_figures', [0.7]), ('uncited_figures', None),
           ('uncited_figures', ['0.7%', '0.7%']), ('uncited_figures', []), ('uncited_figures', ['']), ('uncited_figures', ['n/a']),
           ('issue_types', 'figure_not_in_cited_passage'), ('issue_types', ['other']), ('assessment', 'supported'), ('assessment', 'unresolved'),
           ('figures_not_checked_passage_ids', ['W1-p0009']), ('reviewer_reason', None)]


def shape_of(name: str) -> dict:
    """Resolve a recorded check against the published API components."""
    return {'$ref': '#/components/schemas/' + name, 'components': {'schemas': api_contract.schemas()}}


@pytest.mark.parametrize('field, value', ALTERED)
def test_the_recorded_check_contract_refuses_an_altered_figure_list(tmp_path: Path, field: str, value: object) -> None:
    _, check = bound(tmp_path, 'Agent A versus 0.7% buffer B lowered event rates in 8 runs.')
    jsonschema.validate(check, shape_of('RecordedClaimCheck'))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(dict(check, **{field: value}), shape_of('RecordedClaimCheck'))


@pytest.mark.parametrize('value', [[], [''], ['P1', 'P1'], 'W1-p0009', [9], None])
def test_the_recorded_check_contract_refuses_an_altered_unchecked_passage_list(tmp_path: Path, value: object) -> None:
    payload = seed(tmp_path, 'Agent A versus standard buffer B lowered event rates in 8 runs.')
    payload['evidence'][0]['passage_ids'].append('W1-p0009')
    check = audit.bind(payload, review())['claim_checks'][0]
    jsonschema.validate(check, shape_of('RecordedClaimCheck'))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(dict(check, figures_not_checked_passage_ids=value), shape_of('RecordedClaimCheck'))


@pytest.mark.parametrize('field, value', ALTERED)
def test_the_exported_source_check_contract_refuses_an_altered_figure_list(tmp_path: Path, field: str, value: object) -> None:
    export_finding(tmp_path)
    check = json.loads((tmp_path/'answer.json').read_text())['source_checks'][0]
    jsonschema.validate(check, shape_of('RecordedSourceCheck'))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(dict(check, **{field: value}), shape_of('RecordedSourceCheck'))


def test_an_unknown_issue_type_from_the_auditor_stays_a_validation_failure(tmp_path: Path) -> None:
    payload = seed(tmp_path)
    raw = review()
    raw['claim_checks'][0]['issue_types'] = ['figure_not_in_cited_passages']
    check = audit.bind(payload, raw)['claim_checks'][0]
    assert (check['assessment'], check['issue_types']) == ('not_checked', [])
    raw['claim_checks'][0].update(issue_types=['figure_not_in_cited_passage'])
    assert audit.bind(payload, raw)['claim_checks'][0]['assessment'] == 'correction_needed'


@pytest.mark.parametrize('issue', ['presentation_citation_metadata', 'missing_scope'])
def test_a_supported_verdict_another_rule_faults_still_names_its_figures(tmp_path: Path, issue: str) -> None:
    payload = seed(tmp_path, 'Agent A versus standard buffer B lowered event rates in 8 runs.')
    payload['claims'][0]['text'] = 'Agent A versus 0.7% buffer B lowered event rates in 8 runs.'
    payload['claims'][0]['evidence_ids'] = []
    raw = review()
    raw['claim_checks'][0]['issue_types'] = [issue]
    if issue == 'missing_scope':
        payload['claims'][0]['evidence_ids'] = ['E1']
    check = audit.bind(payload, raw, passages=payload['evidence'][0]['verbatims'])['claim_checks'][0]
    assert check['assessment'] == 'correction_needed'
    assert check['issue_types'][0] == issue and check['issue_types'][-1] == 'figure_not_in_cited_passage'
    assert check['reviewer_reason'] == 'Synthetic inspected scope.'
    assert check['reason'].endswith('drop the figure from the claim.') and '0.7%' in check['reason']
    if issue == 'presentation_citation_metadata':
        assert 'source_version_mismatch' in check['issue_types'] and 'Linked source IDs' in check['reason']


def test_a_calculated_value_counts_only_when_each_input_is_stated_by_its_own_passage() -> None:
    result = calculated([{'name': 'a', 'value': '-21.3', 'unit': 'min', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '3.0', 'unit': 'min', 'passage_ids': ['P1']}])
    assert missing('The calculated difference was −24.3 minutes.', 'Changes were −21.3 minutes.',
                   results=['S1'], study_results=[result]) == ['24.3']


def test_binding_records_the_passages_that_left_a_claims_figures_unchecked(tmp_path: Path) -> None:
    payload = seed(tmp_path, 'Agent A versus standard buffer B lowered event rates in 8 runs.')
    payload['claims'][0]['text'] = 'Agent A versus 0.7% buffer B lowered event rates in 8 runs.'
    payload['evidence'][0]['passage_ids'].append('W1-p0009')
    raw = review()
    check = audit.bind(payload, raw)['claim_checks'][0]
    assert check['assessment'] == 'supported' and check['figures_not_checked_passage_ids'] == ['W1-p0009']
    jsonschema.validate(check, {'$ref': '#/components/schemas/RecordedClaimCheck',
                                'components': {'schemas': api_contract.schemas()}})
    (tmp_path / 'other').mkdir()
    assert 'figures_not_checked_passage_ids' not in bound(tmp_path / 'other', 'Standard buffer B in 8 runs.')[1]
    graph = {'claims': [payload['claims'][0]], 'source_checks': [dict(check, paragraph_ids=[])], 'passages': []}
    run_dashboard(tmp_path, graph, """
assert.match(sourceCheckHtml(graph,graph.claims[0]),/Figures not checked: no text at hand for cited passages W1-p0009/);
""")


@pytest.mark.parametrize('first, named', [('-21.3', []), ('-21.3 min', ['24.3']), ('21.3 (SD 33.0) min', ['24.3']),
                                          ('about twenty', ['24.3'])])
def test_non_numeric_inputs_leave_the_calculation_pending(first: str, named: list[str]) -> None:
    stated = 'Changes were −21.3 and +3.0 minutes.'
    result = calculated([{'name': 'a', 'value': first, 'unit': 'min', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': 3.0, 'unit': 'min', 'passage_ids': ['P1']}])
    assert missing('The calculated difference was −24.3 minutes.', stated,
                   results=['S1'], study_results=[result]) == named


@pytest.mark.parametrize('statement, passage, named', [
    ('The mean was 40.23 units.', 'Means were 40.2361.98 and 12.0.', []),
    ('The mean was 1.37 units.', 'The mean was 11.375 units.', ['1.37']),
    ('The mean was 1.37 units.', 'Means were 0.1.37 and 2.', ['1.37']),
    ('The change was −0.75 units.', 'The change was 20.75 (20.91, 20.59) units.', []),
    ('The change was 0.75 units.', 'The change was 20.75 (20.91, 20.59) units.', ['0.75']),
    ('The change was −0.75 units.', 'The change was 220.75 units.', ['0.75']),
    ('The change was (−0.75 units).', 'The change was 20.75 units.', ['0.75']),
    ('−0.60 (95% CI −0.76 to −0.44)', 'difference 20.60 (95% CI 20.76 to 20.44)', []),
    ('−0.60 (95% CI −0.76 to −0.44)', 'difference 20.60 (20.76 to 20.44)', []),
    ('The change was −0.6.', '20.60 (95% CI 20.44 to 20.76)', ['0.6']),
    ('The change was −0.6.', '20.60 (95% CI 20.76 to 0.44)', ['0.6']),
    ('The change was −0.6.', 'Mean BMI 20.6 (20.4, 20.8).', ['0.6']),
    ('The change was −0.6.', 'Mean BMI 20.6 (20.9, 20.7).', ['0.6']),
    ('The change was −0.6.', '220.6 (20.8, 20.4).', ['0.6']),
    ('The change was 0.6.', '20.6 (20.8, 20.4).', ['0.6']),
    ('The interval was 0.44–0.75 units.', 'The interval was 0.44 to 20.75 units.', ['0.75']),
    ('The interval was 0.44-0.75 units.', 'The interval was 0.44 to 20.75 units.', ['0.75'])])
def test_a_joined_spread_counts_only_from_the_start_of_a_number(statement: str, passage: str, named: list[str]) -> None:
    assert missing(statement, passage) == named


@pytest.mark.parametrize('statement, passage, named', [
    ('The test gave F(1,370) = 4.2.', 'Across 370 runs and 1 factor the test gave 4.2.', []),
    ('The sample held 2,500 units.', 'In 2 groups of 500 units.', ['2,500']),
    ('The sample held 2,500 units.', 'The sample held 2500 units.', []),
    ('The test gave χ2(2,370) = 4.2.', 'With 2 degrees of freedom across 370 runs the test gave 4.2.', []),
    ('Eight runs (1,760 units) were pooled.', 'Eight runs of 1 kind and 760 units were pooled.', ['1,760'])])
def test_a_comma_parts_two_stated_numbers_only_straight_after_a_bracket(statement: str, passage: str, named: list[str]) -> None:
    assert missing(statement, passage) == named


@pytest.mark.parametrize('passage, expected', [
    ('Blood pressure was 90/60 mmHg.', {90, 60}),
    ('BP 140/100, pulse 72.', {140, 100, 72}),
    ('P<0/05 and 0/83.', {'0.05', '0.83'}),
    ('A dose of 5·10⁹ units.', {5000000000}),
    ('Recruitment 2020-01-12.', {2020, 1, 12}),
    ('Blood pressure 90/60 mmHg, p < 0/001.', {90, 60, '0.001'}),
    ('Of 1/5 participants, BP was 90/60.', {1, 5, 90, 60}),
    ('The dose was 0·9 mg.', {'0.9'}),
    ('Seventy-two participants.', {72}),
    ('Twenty three and twenty-four.', {23, 24}),
    ('The 95% CI was 10 to 20 [27].', {95, 10, 20}),
    ('The range [27] was reported earlier.', set()),
    ('The range was 10 to 20 [27, 28].', {10, 20}),
    ('95% CI [10,20] [27].', {95, 10, 20}),
    ('IQR [10,200].', {10, 200}),
    ('95% CI [1.2,1.5].', {95, '1.2', '1.5'}),
    ('95% CI [1,000, 2,000].', {95, 1000, 2000}),
    ('Reported [10,20] and [5-7].', set()),
])
def test_each_passage_number_contributes_only_its_whole_value(passage: str, expected: set) -> None:
    assert values(passage) == {Fraction(value) for value in expected}


@pytest.mark.parametrize('statement, passage, expected', [
    ('Systolic pressure was 90 mmHg.', 'Blood pressure was 90/60 mmHg.', []),
    ('The 95% CI was 10 to 20 [27].', 'The interval was 10 to 20.', []),
    ('There were 27 patients.', 'The 95% CI was 10 to 20 [27].', ['27']),
    ('2 participants withdrew.', 'Seventy-two participants withdrew.', ['2']),
    ('The 95% CI was 10 to 20.', '95% CI [10,20].', []),
    ('The 95% CI was [10,20].', '95% CI [10,30].', ['20']),
    ('The dose was 0·9 mg.', 'The dose was 0.9 mg.', []),
    ('The dose was 0·9 mg.', 'The dose was 9 mg.', ['0·9']),
])
def test_the_same_number_reading_applies_on_both_sides(statement: str, passage: str, expected: list[str]) -> None:
    assert missing(statement, passage) == expected


def test_compound_words_supply_only_the_complete_number_across_all_tens() -> None:
    for tens, word in enumerate(['twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety'], 2):
        for unit, suffix in enumerate(['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'], 1):
            for separator in (' ', '-', '‐'):
                assert values(word + separator + suffix) == {10 * tens + unit}


@pytest.mark.parametrize('label', ['CI', '95% CI', 'confidence interval', 'CI (95%)', 'IQR', 'range'])
@pytest.mark.parametrize('separator', [',', ', ', '–', '-'])
def test_a_bound_pair_and_a_following_reference_have_distinct_roles(label: str, separator: str) -> None:
    phrase = f'{label} [10{separator}20] [27]'
    assert missing(phrase, 'Bounds 10 and 20.') == []
    assert missing('Measured 10, 20 and 27.', phrase) == ['27']


def test_calculations_require_whole_inputs_not_parts_of_number_words() -> None:
    result = calculated([{'name': 'a', 'value': '2', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '26.3', 'passage_ids': ['P1']}])
    for count, expected in [('Seventy-two', ['24.3']), ('Two', [])]:
        assert missing('Difference −24.3.', f'{count} and 26.3.', results=['S1'], study_results=[result]) == expected


@pytest.mark.parametrize('sign', ['', '+', '-', '−', '–'])
def test_a_sign_does_not_split_a_decimal_or_a_power(sign: str) -> None:
    assert values(f'Change {sign}0·9 mg.') == {Fraction('0.9')}
    assert values(f'Change {sign}5·10^3 units.') == {5000}
    assert missing('Change 9 mg.', f'Change {sign}0·9 mg.') == ['9']


@pytest.mark.parametrize('order', [('C1', 'C2'), ('C2', 'C1')])
def test_same_paper_different_passages_and_corrected_citations(order: tuple[str, str]) -> None:
    statement = 'Infants received nebulised 0.9% saline.'
    payload, passages = payload_for(statement, 'Infants received normal saline.')
    passages['P2'] = dict(passages['P1'], id='P2', text='Nebulised saline, 0.9%.')
    payload['study_results'] = [
        {'id': result, 'reference_ids': ['W1'], 'fields': {'value': {'passage_ids': [passage]}}}
        for result, passage in [('R1', 'P1'), ('R2', 'P2')]]
    claims = {key: dict(payload['claims'][0], id=key, study_result_ids=[result])
              for key, result in [('C1', 'R1'), ('C2', 'R2')]}
    payload['claims'] = list(claims.values())
    reader = FigureAudit(payload, passages)
    assert {key: reader.check(claims[key]).missing for key in order} == {'C1': ['0.9%'], 'C2': []}
    claims['C1']['study_result_ids'] = ['R2']
    assert reader.check(claims['C1']).missing == []
    claims['C1']['study_result_ids'] = ['R1']
    assert reader.check(claims['C1']).missing == ['0.9%']
    passages['P1']['text'] = statement
    assert FigureAudit(payload, passages).check(claims['C1']).missing == []


@pytest.mark.parametrize('source, statement, missing_numbers', [
    ('The dose was 0·9-1·2 mg.', 'The dose was 9 mg.', ['9']),
    ('95% CI 1·05-1·45.', '95% CI 1.05 to 1.45.', []),
    ('Two hundred patients were enrolled.', '2 patients were enrolled.', ['2']),
    ('Twenty–two patients were enrolled.', '2 patients were enrolled.', ['2']),
    ('There were 1 760 patients.', 'There were 760 patients.', ['760']),
    ('There were 1 760 patients.', 'There were 1760 patients.', []),
    ('Mean 40.2361.98.', 'Mean 40.23 ± 1.98.', []),
    ('Mean 40.239.', 'Mean 40.23.', ['40.23']),
])
def test_the_audit_targets_only_unsupported_readings(tmp_path: Path, source: str, statement: str, missing_numbers: list[str]) -> None:
    prepared(tmp_path, rounds=0, text=source)
    raw = engine.read(tmp_path/'investigation.json')
    raw['claims'][0]['text'] = statement
    payload = engine.bind_payload(tmp_path, investigation=raw)
    assert payload['mechanical_audit']['pass']
    bound = audit.bind(payload, audit_for(payload))
    check = bound['claim_checks'][0]
    assert check.get('uncited_figures', []) == missing_numbers
    assert corrections.targets(payload, bound) == (['C1'] if missing_numbers else [])
    assert bool(corrections.finalize(payload, bound, [])['withheld_claims']) == bool(missing_numbers)


@pytest.mark.parametrize('formula, text, expected', [
    ('a - b', '-99.9', ['99.9']),
    ('a - b', '-1e999', ['1e999']),
    ('unknown(a, b)', '-24.3', ['24.3']),
    ('a - b', '-24.3', []),
])
def test_only_a_reproduced_calculation_can_supply_a_missing_figure(formula: str, text: str, expected: list[str]) -> None:
    result = calculated([{'name': 'a', 'value': '-21.3', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '3.0', 'passage_ids': ['P1']}])
    estimate = result['outcome_result']['estimate']
    estimate.update(text=text, passage_ids=[], calculation_check={'status': 'reproduced'})
    estimate['calculation']['formula'] = formula
    statement = f'The calculated difference was {text} minutes.'
    assert missing(statement, 'Changes were −21.3 and +3.0 minutes.', results=['S1'], study_results=[result]) == expected
    assert missing(statement, 'Changes were −21.3 minutes.', results=['S1'], study_results=[result]) == [text[1:]]


@pytest.mark.parametrize('statement, passage, expected', [
    ('The trial was registered in 2011.', 'Registered June 27 2011.', []),
    ('Registered June 27 2011.', 'Registration on 27 June 2011.', []),
    ('Placebo included 120 participants.', 'Placebo 45 120', []),
    ('The interaction was F(1, 370) = 12.64.', 'F(1,370) = 12.64.', []),
    ('370 participants.', 'F(1,370) = 12.64.', []),
    ('1370 participants.', 'F(1,370) = 12.64.', ['1370']),
    ('The test gave F(1,370).', 'There were 1370 participants.', ['1', '370']),
    ('Children were aged 5 to 9 years (mean 7.2).', 'Children aged 5-9 (7.2) years.', []),
    ('The mean was 5.9.', 'Children aged 5-9 (7.2) years.', ['5.9']),
    ('The change was −0.6 (95% CI −0.8 to −0.4).', '20.6 (20.8, 20.4)', []),
    ('The range was 0.4–0.6.', '0.4 to 20.6', ['0.6']),
])
def test_context_preserves_whole_figures_on_both_sides(statement: str, passage: str, expected: list[str]) -> None:
    assert missing(statement, passage) == expected


@pytest.mark.parametrize('change, baseline', [('1.5', '21.5'), ('2.5', '22.5'), ('0.6', '20.6'), ('1.5', '21.50')])
def test_a_baseline_is_not_a_negative_change(change: str, baseline: str) -> None:
    assert missing(f'Weight changed by −{change} kg.', f'Mean BMI was {baseline} at baseline.') == [change]


@pytest.mark.parametrize('text, a, b, formula, passage, expected', [
    ('18', '30%', '12%', 'a - b', '30% and 12%', []),
    ('18%', '30', '12', 'abs(b - a)', '30% and 12%', []),
    ('21%', '30%', '12%', '(a + b) / 2', '30% and 12%', []),
    ('2.5%', '30%', '12%', 'a / b', '30% and 12%', ['2.5%']),
    ('250%', '30%', '12%', '100 * a / b', '30% and 12%', []),
    ('18%', '30 %', '12 %', 'a - b', '30% and 12%', []),
    ('19', '30%', '12%', 'a - b', '30% and 12%', ['19']),
    ('18', '30%', '12%', 'a - b', '30% only', ['18']),
    ('18', '30%%', '12%', 'a - b', '30% and 12%', ['18']),
    ('30%', '12', '40', 'a / b * 100', '12 of 40 cases', []),
    ('30 %', '12', '40', 'a / b × 100', '12 of 40 cases', []),
    ('31%', '12', '40', 'a / b * 100', '12 of 40 cases', ['31%']),
    ('30%', '12', '40', 'a / b', '12 of 40 cases', ['30%']),
    ('−24.3', '−21.3', '3.0', 'a - b', 'Changes −21.3 and 3.0', []),
    ('−24.3', '21.3', '3.0', 'a - b', 'Changes 21.3 and 3.0', ['24.3']),
    ('0.5', '880', '1,760', 'a / b', '880 of 1760 patients', []),
    ('0.5', '880', '1 760', 'a / b', '880 of 1,760 patients', []),
    ('0.5', '880', '17,60', 'a / b', '880 of 1760 patients', ['0.5']),
    ('0.5', '880', '1,760', 'a / b', '880 of 760 patients', ['0.5']),
])
def test_audit_calculations_preserve_sign_and_stated_precision(
        text: str, a: str, b: str, formula: str, passage: str, expected: list[str]) -> None:
    result = calculated([{'name': 'a', 'value': a, 'passage_ids': ['P1']},
                         {'name': 'b', 'value': b, 'passage_ids': ['P1']}])
    estimate = result['outcome_result']['estimate']
    estimate.update(text=text, passage_ids=[])
    estimate['calculation']['formula'] = formula
    original = json.dumps(result)
    assert missing(f'The result was {text}.', passage, results=['S1'], study_results=[result]) == expected
    assert json.dumps(result) == original


@pytest.mark.parametrize('statement, passage, expected', [
    ('There were 1760 participants.', 'N 1 760', []),
    ('There were 1760 participants.', 'Placebo 1 760 (48%)*', []),
    ('The placebo arm enrolled 1760 participants.', 'Placebo 1 760 (48%)', []),
    ('The control arm enrolled 12345 participants.', 'Control 12 345 (51%)', []),
    ('There were 23 and 145 participants.', 'Male 23 145 (48%)', []),
    ('There were 45 and 120 participants.', 'Total 45 120 0.32', []),
    ('There were 45120 participants.', 'Total 45 120 0.32', ['45120']),
    ('There were 45120 participants.', 'Placebo 45 120 0.32 (n)', ['45120']),
    ('There were 12345 participants.', 'Control 12  345 (51%)', ['12345']),
    ('There were 12345 participants.', 'Control 12 345 (51)', ['12345']),
    ('There were 760 participants.', 'There were 1 760 participants (48%).', ['760']),
    ('There were 760 participants.', 'Placebo 1,760 (48%)', ['760']),
])
def test_table_counts_distinguish_spacing_from_known_column_boundaries(
        statement: str, passage: str, expected: list[str]) -> None:
    assert missing(statement, passage) == expected


def test_an_ambiguous_grouped_count_cannot_supply_a_calculation_input() -> None:
    result = calculated([{'name': 'a', 'value': '1760', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '40', 'passage_ids': ['P1']}])
    result['outcome_result']['estimate']['text'] = '1720'
    assert missing('Difference 1720.', 'Placebo 1 760 (48%)\n40', results=['S1'], study_results=[result]) == ['1720']


def restatement(statement: str, texts: list[str], groups: list, *, reference: str = 'W1') -> Finding:
    """Bind a single result to numbered synthetic passages in one paper."""
    passages = {f'W1-p{i:04}': {'text': t} for i, t in enumerate(texts, 1)}
    system = {'passage_ids': list(passages)}
    result = {'id': 'R', 'reference_ids': [reference], 'fields': {'system': system},
              'outcome_result': {'groups': groups}}
    claim = {'text': statement, 'id': 'C', 'study_result_ids': ['R']}
    return FigureAudit({'study_results': [result]}, passages).check(claim)


def test_timing_preserves_direction_and_does_not_lend_the_number_to_other_occurrences() -> None:
    """A supported time and an unsupported size can have the same digits."""
    text = 'In 120 subjects, sampling began 120 minutes after dosing.'
    payload, passages = payload_for(text, 'Samples were drawn two hours later (2 hours after dosing).')
    finding = FigureAudit(payload, passages).check(payload['claims'][0])
    assert finding.missing == ['120']
    assert finding.equivalences == [{'figure': '120', 'start': text.rindex('120'),
                                    'calculation': '2 hours = 120 minutes after', 'passage_ids': ['P1']}]
    assert missing('Sampling began 120 minutes before dosing.', '2 hours after dosing.') == ['120']
    assert missing('Sampling began 120 minutes after dosing.', '12 hours after dosing.') == ['120']


def test_whole_year_upper_bound_requires_the_eligibility_limit_and_paired_strata() -> None:
    """An exclusive cutoff on its own does not establish the quoted age band."""
    rows = ['Included volunteers 21 years of age or older.', '<50 years old | ≥50 years old']
    text = 'Patients aged 21–49 participated.'
    assert restatement(text, rows, []).equivalences[0]['passage_ids'] == ['W1-p0001', 'W1-p0002']
    assert restatement(text, rows, [], reference='W2').missing == ['49']
    assert restatement(text, [rows[0], '≤50 years old | >50 years old'], []).missing == ['49']
    for unit in [' months', '-month-old', ' mo', ' weeks', '–day-old']:
        assert restatement(text.replace('49', '49' + unit), rows, []).missing == ['49']


def test_two_arm_total_requires_a_cited_pair_and_distinct_groups() -> None:
    """Keep repeated outcomes separate from a crossover or overlapping samples."""
    text = 'A comparison of 42 matched students.'
    groups = [{'group_id': i, 'denominator': {'text': n}} for i, n in [('A', '22'), ('B', '20')]]
    counts = 'Test group (n = 22) and a control group (n = 20).'
    division = 'Participants were divided into two groups.'
    pair = division + ' ' + counts
    assert restatement(text, [counts], groups).missing == ['42']
    proof = restatement(text, [division, counts], groups).equivalences[0]
    assert proof['passage_ids'] == ['W1-p0001', 'W1-p0002']
    for conflict in ['The same patients served in both conditions.', 'Patients crossed over.',
                     'Participants served as their own controls.', 'Patients overlapped between groups.']:
        assert restatement(text, [pair, conflict], groups).missing == ['42']
    for extra in ['A waitlist (n = 25).', 'Three study arms.', 'Patients completed both conditions.',
                  'Diet group (n = 22).', 'Test group (n = 24).']:
        assert restatement(text, [pair, extra], groups).missing == ['42']
    for repeated in ['The test group (n=22) responded.', 'Control group (n = 20).']:
        assert restatement(text, [pair, repeated], groups).equivalences == [proof | {'passage_ids': ['W1-p0001']}]
    three = 'An exercise group (n = 20), a diet group (n = 22) and a control group (n = 20).'
    assert restatement(text, [three], groups).missing == ['42']
    assert restatement(text, [division, three], groups).missing == ['42']
    assert restatement(text, [pair, 'Repeated measures analysis.'], groups).equivalences[0]['calculation'] == '22 + 20 = 42'
    assert restatement(text, [pair], groups, reference='W2').missing == ['42']
    for rows in [[pair, 'Overlapping groups'], ['Crossover. ' + pair], ['22 samples and 20 tests']]:
        assert restatement(text, rows, groups).missing == ['42']
    for bad in [[None], groups[:1], [groups[0], dict(groups[1], group_id='A')], [groups[0], {}]]:
        assert restatement(text, [pair], bad).missing == ['42']
    assert restatement('A total of 42 mg in students.', [pair], groups).missing == ['42']


def test_a_fraction_is_rounded_at_the_claimed_percentage_precision() -> None:
    """A denominator, an unrelated ratio or an unscaled fraction cannot supply the percent."""
    group = {'events': {'text': '3'}, 'denominator': {'text': '16'}}
    rows = ['Affected participants (3/16).']
    assert restatement('3/16 rounds to 18.8%.', rows, [group]).equivalences[0]['figure'] == '18.8%'
    for number in ['18.7%', '0.1875%', '18.80%']:
        assert restatement(f'3/16 rounds to {number}.', rows, [group]).missing == [number]
    assert restatement('3/16 rounds to 18.8%.', ['3 events. 16 visits.'], [group]).missing == ['18.8%']
    assert restatement('3/16 rounds to 18.8%.', rows, [{}]).missing == ['18.8%']


def test_denominators_require_complementary_rows_and_the_same_named_column() -> None:
    """The second arm cannot borrow the first arm's denominator."""
    rows = ['Outcome | A | B', 'Persistent pain | 3 | 5', 'Pain cessation | 8 | 6']
    groups = [{'events': {'text': n, 'passage_ids': ['W1-p0001', 'W1-p0002', 'W1-p0003']},
               'denominator': {'text': '11'}} for n in ['3', '5']]
    text = 'Pain persisted in 3 of 11 A participants and 5 of 11 B participants.'
    result = restatement(text, rows, groups)
    assert not result.missing
    assert [r['calculation'] for r in result.equivalences] == ['a · 3 + 8 = 11', 'b · 5 + 6 = 11']
    for last in ['Pain cessation | 6 | 8', 'Fever cessation | 8 | 6', 'Pain cessation | 8 | 7']:
        assert restatement(text, [*rows[:2], last], groups).missing == ['11']
    assert restatement(text, ['Outcome | B | A', *rows[1:]], groups).missing == ['11']


def test_calculation_is_visible_on_current_checks_only(tmp_path: Path) -> None:
    """Export, render and then invalidate a supported calculation without changing its audit."""
    completed(tmp_path)
    payload = seed(tmp_path, 'Sampling began one hour before dosing.')
    payload['claims'][0]['text'] = 'Sampling began 60 min before dosing.'
    investigation = tmp_path/'investigation.json'
    investigation.write_text(json.dumps(dict(json.loads(investigation.read_text()), claims=payload['claims'])))
    (tmp_path/'payload.json').write_text(json.dumps(payload))
    recorded = audit.bind(payload, review())
    check = recorded['claim_checks'][0]
    assert check['assessment'] == 'supported' and check['figure_equivalences'][0]['figure'] == '60'
    assert audit.current(payload, payload['claims'][0], check, audit=recorded)
    proof = check['figure_equivalences'][0]
    for field, value in [('figure', '90'), ('start', 0), ('calculation', '1 hour = 90 min'), ('passage_ids', ['P'])]:
        altered = dict(check, figure_equivalences=[dict(proof, **{field: value})])
        assert not audit.current(payload, payload['claims'][0], altered, audit=recorded)
    removed = dict(check)
    removed.pop('figure_equivalences')
    assert not audit.current(payload, payload['claims'][0], removed, audit=recorded)
    jsonschema.validate(check, shape_of('RecordedClaimCheck'))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(dict(check, figures_not_checked_passage_ids=['P']), shape_of('RecordedClaimCheck'))
    (tmp_path/'audit.json').write_text(json.dumps(recorded))
    coverage_export.export_bundle(tmp_path)
    graph = json.loads((tmp_path/'answer.json').read_text())
    source = graph['source_checks'][0]
    assert source['figure_equivalences'] == check['figure_equivalences']
    jsonschema.validate(source, shape_of('RecordedSourceCheck'))
    source['figure_equivalences'].extend([None, {'figure': '1', 'calculation': '<bad>', 'passage_ids': ['P']}])
    run_dashboard(tmp_path, graph, """
const html=sourceCheckHtml(graph,graph.claims[0]);
assert.match(html,/Arithmetic only for 60 · one hour = 60 min before · Cited passages W1-p0001/);
assert.match(html,/&lt;bad&gt;/);
assert.match(html,/Figure calculation unavailable/);
graph.claims[0].corrected={outcome:"revised",old_text:graph.claims[0].text};
graph.claims[0].text="Updated timing.";
assert.match(sourceCheckHtml(graph,graph.claims[0]),/60 in the original audited claim/);
""")
    investigation.write_text(investigation.read_text().replace('60 min', '90 min'))
    coverage_export.export_bundle(tmp_path)
    assert 'figure_equivalences' not in json.loads((tmp_path/'answer.json').read_text())['source_checks'][0]
    assert json.loads((tmp_path/'audit.json').read_text()) == recorded


@pytest.mark.parametrize(('source', 'right', 'wrong'), [
    ('1·5 hours', '90 minutes', '300 minutes'),
    ('twenty one hours', '1260 minutes', '60 minutes'),
    ('twenty-one hours', '1260 minutes', '60 minutes'),
    ('twenty\u00a0one hours', '1260 minutes', '60 minutes'),
    ('1,200 minutes', '20 hours', '200 hours'),
    ('90 minutes', '1.5 hours', '15 hours'),
])
def test_time_conversion_uses_whole_figures_and_preserves_claim_notation(source: str, right: str, wrong: str) -> None:
    """Check multiple requests against the same passage and isolate the next audit."""
    payload, passages = payload_for(f'Sampled {wrong} after dosing.', f'Sampled {source} after dosing.')
    reader = FigureAudit(payload, passages)
    claim = payload['claims'][0]
    assert reader.check(claim).missing == [wrong.split()[0]]
    claim['text'] = f'Sampled {right} after dosing.'
    assert reader.check(claim).equivalences[0]['calculation'] == f'{source} = {right} after'
    passages['P1']['text'] = 'No time recorded.'
    assert FigureAudit(payload, passages).check(claim).missing == [right.split()[0]]


@pytest.mark.parametrize('expression', ['1 / 2', '1⁄2', '1–2', '1 – 2', '1 to 2', 'between 1 and 2', '1 ± 2'])
def test_part_of_a_duration_is_not_a_standalone_conversion(expression: str) -> None:
    """Neither direction of conversion can isolate the last operand."""
    compound = f'Sampled {expression} hours after dosing.'
    simple = 'Sampled 120 minutes after dosing.'
    assert missing(simple, compound) == ['120']
    assert '2' in missing(compound, simple)


@pytest.mark.parametrize('word', ['SİX', 'ſix'])
def test_an_unrecognised_cardinal_never_becomes_zero(word: str) -> None:
    """Unsupported spellings must not add numeric support for zero."""
    assert missing('0 patients.', f'{word} patients.') == ['0']
    assert missing('6 patients.', 'SIX patients.') == []
    assert missing('60 minutes after.', f'{word} groups. ONE hour after.') == []


@pytest.mark.parametrize('time', ['1 hour 30 minutes', 'one hour and thirty minutes', '1 hour, 30 minutes'])
def test_an_isolated_component_cannot_support_a_duration(time: str) -> None:
    """Do not convert a compound duration by discarding its first component."""
    assert missing('Tested 0.5 hours before dosing.', f'Tested {time} before dosing.') == ['0.5']
    assert '30' in missing('Tested 1 hour and 30 minutes after dosing.', 'Tested 0.5 hours after dosing.')


def test_binding_rejects_a_fraction_of_a_compound_duration(tmp_path: Path) -> None:
    """An abbreviated first unit still belongs to the duration."""
    payload = seed(tmp_path, 'Agent A was sampled 1 h 30 min after dosing.')
    payload['claims'][0]['text'] = 'Agent A was sampled 0.5 hours after dosing.'
    bound_audit = audit.bind(payload, review())
    check = bound_audit['claim_checks'][0]
    assert check['assessment'] == 'correction_needed'
    assert check['uncited_figures'] == ['0.5']
    assert 'figure_equivalences' not in check
    assert corrections.targets(payload, bound_audit) == ['C1']


@pytest.mark.parametrize(('time', 'partial', 'tail'), [
    ('between about 1 hour and 2 hours', '120 minutes', '2'),
    ('1 hour and a further 30 minutes', '0.5 hours', '30'),
    ('1 hour and a further 2 hours', '120 minutes', '2'),
    ('1 hour then 30 minutes', '0.5 hours', '30'),
    ('1 h 30 min', '0.5 hours', '30'),
    ('1 hr. & 30 min', '0.5 hours', '30'),
    ('2 months and 3 days', '72 hours', '3'),
    ('1 yr plus 2 weeks', '14 days', '2'),
    ('1 or 2 hours', '120 minutes', '2'),
    ('1 through 2 hours', '120 minutes', '2'),
    ('between 1 hour and 2 hours', '120 minutes', '2'),
    ('1 ~ 2 hours', '120 minutes', '2'),
])
def test_neither_side_can_convert_a_duration_fragment(time: str, partial: str, tail: str) -> None:
    """Apply the same boundary check to the statement and source."""
    statement = f'Sampled {partial} after dosing.'
    passage = f'Sampled {time} after dosing.'
    assert missing(statement, passage) == [partial.split()[0]]
    assert tail in missing(passage, statement)


def test_cardinal_suffixes_and_distinct_observation_times() -> None:
    """A coordinated list of observations can support its last complete time."""
    assert missing('Tested 24 hours after dosing.', 'Tested a hundred and one days after dosing.') == ['24']
    assert missing('Tested 120 minutes after dosing.', 'Tested at 1 hour and 2 hours after dosing.') == []
    assert missing('Tested at 1 hr. and 2 h after dosing.', 'Tested at 120 minutes after dosing.') == ['1']


@pytest.mark.parametrize('division', ['Assigned to one of two groups.', 'Divided into two equal groups.'])
def test_group_total_checks_other_cited_passages_of_the_paper(division: str) -> None:
    """Additional arms and shared patients contradict an otherwise supported sum."""
    groups = [{'group_id': g, 'denominator': {'text': '21'}} for g in ('A', 'B')]
    pair = 'Test group (n = 21) and a control group (n = 21).'
    claim = 'A total of 42 participants.'
    result = restatement(claim, [division, pair], groups)
    assert not result.missing
    assert result.equivalences[0]['passage_ids'] == ['W1-p0001', 'W1-p0002']
    assert not restatement(claim, [division, pair, pair], groups).missing
    for extra in ['A waitlist group (n = 25).', 'A third arm (n = 21).', 'Twelve patients belonged to both groups.']:
        assert restatement(claim, [division, pair, extra], groups).missing == ['42']
        assert restatement(claim, [extra, division, pair], groups).missing == ['42']


@pytest.mark.parametrize('unit', ['hours', 'hr'])
@pytest.mark.parametrize('direction', ['After', 'Before'])
def test_timing_stops_at_sentence_boundary(tmp_path: Path, unit: str, direction: str) -> None:
    """A duration cannot acquire a direction from the next sentence."""
    passage = f'The infusion lasted 2 {unit}. {direction} dosing, patients rested.'
    claim = f'Agent A was sampled 120 minutes {direction.lower()} dosing.'
    payload = seed(tmp_path, passage)
    payload['claims'][0]['text'] = claim
    check = audit.bind(payload, review())['claim_checks'][0]
    assert check['assessment'] == 'correction_needed'
    assert check['uncited_figures'] == ['120']
    assert missing(passage, claim) == ['2']
    assert not missing(claim, f'Sampled 2 hr. {direction.lower()} dosing.')
    assert missing(claim, f'Sampled 2 hours. {direction.lower()} dosing.') == ['120']


def test_space_padded_units_preserve_the_complete_timing() -> None:
    """PDF whitespace cannot turn a duration into a separate observation."""
    gap = ' ' * 1500
    assert missing('Tested 120 minutes after dosing.', f'1 hour{gap}and 2 hours after dosing.') == []
    assert missing('Tested 120 minutes after dosing.', f'1 day{gap}2 hours after dosing.') == ['120']


@pytest.mark.parametrize(('recorded', 'formula', 'claim', 'expected'), [
    ('0.3%', 'a / b', '0.3%', ['0.3%']),
    ('0.3 %', 'a / b', '0.3', ['0.3']),
    ('0.3', 'a / b', '0.3', []),
    ('0.3', 'a / b', '0.3% and 0.3', ['0.3%']),
    ('0.3', 'a / b', '0.3 percent', ['0.3']),
    ('0.3%', 'a / b * 100 / 100', '0.3%', ['0.3%']),
    ('0.3%', 'a / b * 100 * 0.01', '0.3%', ['0.3%']),
    ('30%', 'a / b / 0.01', '30%', []),
    ('0.3%', 'a / b * 100 * 10**-2', '0.3%', ['0.3%']),
    ('30%', 'a / b * 10**2', '30%', []),
    ('70%', '100 - 100 * a / b', '70%', []),
    ('0.3', 'a / b', '0.3 percentage points', ['0.3']),
    ('0.3', 'a / b', '0.3 pp', ['0.3']),
    ('0.3', 'a / b', '0.3, 0.4 or 0.5%', ['0.3', '0.4', '0.5%']),
    ('0.3', 'a / b', '0.3, 0.4 and 0.5%', ['0.3', '0.4', '0.5%']),
    ('0.3', 'a / b', '0.3, 0.4, and 0.5 pp', ['0.3', '0.4', '0.5']),
    ('0.3', 'a / b', '0.3-percent', ['0.3']),
    ('0.3', 'a / b', '0.3–0.5%', ['0.3', '0.5%']),
    ('0.3', 'a / b', '0.3 to 0.5 per cent', ['0.3', '0.5']),
    ('0.3%', 'a / b + 100 - 100', '0.3%', ['0.3%']),
    ('30', '100 * a / b', '30%', []),
    ('30%', 'a / b * 100', '30%', []),
    ('0.3%', 'a / b * 100', '0.3%', ['0.3%']),
])
def test_percentage_scale_at_binding(tmp_path: Path, recorded: str, formula: str, claim: str, expected: list[str]) -> None:
    """Check both the recorded scale and the scale of each occurrence in the claim."""
    payload = seed(tmp_path, 'Events occurred in 12 of 40 participants.')
    payload['mechanical_audit'] = {'pass': True}
    result = calculated([{'name': name, 'value': value, 'passage_ids': payload['evidence'][0]['passage_ids']}
                         for name, value in [('a', '12'), ('b', '40')]])
    estimate = result['outcome_result']['estimate']
    estimate.update(text=recorded, passage_ids=[])
    estimate['calculation']['formula'] = formula
    payload['study_results'] = [result]
    payload['claims'][0].update(text=f'Risk was {claim}.', study_result_ids=['S1'])
    bound_audit = audit.bind(payload, review())
    check = bound_audit['claim_checks'][0]
    assert check.get('uncited_figures', []) == expected
    assert check['assessment'] == ('correction_needed' if expected else 'supported')
    assert corrections.targets(payload, bound_audit) == (['C1'] if expected else [])


@pytest.mark.parametrize(('row', 'expected'), [
    ('Women 1 760 2 134 3 894', []),
    ('Women 1 760  2 134  3 894', []),
    ('Women 1 760\t2 134\t3 894', []),
    ('Women 3 894 1 760 2 134', []),
    ('Women 1 760 2 134 3 894 (48%)', []),
    ('Women 1 760 2 134 3 895', ['1760', '2134', '3894']),
    ('Women 1 760 2 134', ['1760', '2134', '3894']),
    ('Women 1  760 2 134 3 894', ['1760', '2134', '3894']),
    ('Women 1\t760 2 134 3 894', ['1760', '2134', '3894']),
    ('Women 1 760 2 134 3 894 0.2', ['1760', '2134', '3894']),
])
def test_grouped_columns_need_a_matching_total(row: str, expected: list[str]) -> None:
    """Only a complete partition with an outer total warrants a second reading."""
    assert missing('The arms enrolled 1760 and 2134 women, 3894 in total.', row) == expected


def test_grouped_columns_do_not_supply_calculation_inputs() -> None:
    """Preserve column readings while excluding ambiguous alternatives from calculations."""
    row = 'Women 1 760 2 134 3 894'
    assert missing('Counts were 760 and 134.', row) == []
    assert missing('The total was 7602.', row) == ['7602']
    result = calculated([{'name': 'a', 'value': '2134', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '1760', 'passage_ids': ['P1']}])
    result['outcome_result']['estimate']['text'] = '374'
    assert missing('Difference 374.', row, results=['S1'], study_results=[result]) == ['374']


@pytest.mark.parametrize('unit', [
    'percentage point', 'percentage points', 'percentage-point', 'percentage_points', 'pct', 'pp', 'p.p.', '', None,
    'proportion (%)', 'percent reduction', '% (n/N)', '% change', '% per year', '%-points',
    '% of participants', 'percent of patients', 'percentage points of total', '% of the cohort',
])
def test_binding_preserves_a_reproduced_point_difference(tmp_path: Path, unit: str | None) -> None:
    """A numeric input can carry its percent unit separately or leave it to the cited text."""
    payload = seed(tmp_path, 'Pain persisted in 30 and 12.' if unit else 'Pain persisted in 30% and 12%.')
    payload['mechanical_audit'] = {'pass': True}
    inputs = [{'name': name, 'value': value, 'passage_ids': payload['evidence'][0]['passage_ids']}
              for name, value in [('a', '30'), ('b', '12')]]
    if unit is not None:
        for item in inputs:
            item['unit'] = unit
    result = calculated(inputs)
    result['outcome_result']['estimate'].update(text='18', passage_ids=[])
    payload['study_results'] = [result]
    payload['claims'][0].update(text='Pain fell by 18%.', study_result_ids=['S1'])
    bound_audit = audit.bind(payload, review())
    assert bound_audit['claim_checks'][0]['assessment'] == 'supported'
    assert not corrections.targets(payload, bound_audit)


@pytest.mark.parametrize(('formula', 'value', 'expected'), [
    ('100 * (1 - exp(-x))', '39%', []),
    ('100 * log(x)', '-69%', []),
    ('100 * log10(x)', '-30%', []),
    ('100 * sqrt(x)', '71%', []),
    ('100 * x**2', '25%', []),
    ('100 * (1 - exp(-x))', '33%', ['33%']),
    ('unknown(x)', '39%', ['39%']),
])
def test_scale_uncertainty_does_not_replace_reproduction(formula: str, value: str, expected: list[str]) -> None:
    """Only a sourced, reproduced result can reach the scale check."""
    result = calculated([{'name': 'x', 'value': '0.5', 'passage_ids': ['P1']}])
    estimate = result['outcome_result']['estimate']
    estimate.update(text=value, passage_ids=[])
    estimate['calculation']['formula'] = formula
    assert missing(f'Change {value}.', 'Input 0.5.', results=['S1'], study_results=[result]) == expected
    if not expected:
        assert missing(f'Change {value[:-1]}.', 'Input 0.5.', results=['S1'], study_results=[result]) == []
        assert missing(f'Change {value}.', 'Input absent.', results=['S1'], study_results=[result])


@pytest.mark.parametrize(('statement', 'expected'), [
    ('There were 28 and 30% responded.', []),
    ('There were 28 PP participants.', []),
    ('There were 28 PP patients.', []),
    ('The count rose by 28 to 30% of target.', []),
    ('The count fell by 28 to 30% of target.', []),
    ('The range was 28 to 30%.', ['28']),
])
def test_change_amount_and_percentage_endpoint(statement: str, expected: list[str]) -> None:
    """The size of a change can have a different unit from its endpoint."""
    result = calculated([{'name': name, 'value': value, 'unit': 'patients', 'passage_ids': ['P1']}
                         for name, value in [('a', '40'), ('b', '12')]])
    result['outcome_result']['estimate'].update(text='28', passage_ids=[])
    assert missing(statement, '40 and 12 patients, 30% of target.', results=['S1'], study_results=[result]) == expected


@pytest.mark.parametrize(('statement', 'formula', 'value', 'bounds', 'expected'), [
    ('Between 0.3 and 0.5% responded.', 'a / b', '0.3', '0.5%', ['0.3']),
    ('The relative risk was 0.3, 70% lower.', 'a / b', '0.3', '70% lower', []),
    ('The risk ratio was 0.3, 95 percent CI 0.1 to 0.8.', 'a / b', '0.3', '0.1 to 0.8', []),
    ('The risk ratio was 0.3, 95% two-sided CI 0.1 to 0.8.', 'a / b', '0.3', '0.1 to 0.8', []),
    ('The risk ratio was 0.3, 95% CI 0.1 to 0.8.', 'a / b', '0.3', '0.1 to 0.8', []),
    ('The difference was 28, 95% CI 20 to 36.', 'b - a', '28', '20 to 36', []),
    ('The difference was 28, 90 % confidence interval 20 to 36.', 'b - a', '28', '20 to 36', []),
    ('The risk ratio was 0.3, 95% CrI 0.1 to 0.8.', 'a / b', '0.3', '0.1 to 0.8', []),
    ('The risk was 0.3%, 95% CI 0.1 to 0.8.', 'a / b', '0.3', '0.1 to 0.8', ['0.3%']),
    ('The risks were 0.3, 0.4 and 0.5%, 95% CI 0.1 to 0.8.', 'a / b', '0.3', '0.1 to 0.8', ['0.3', '0.4', '0.5%']),
])
def test_confidence_level_does_not_lend_its_unit_to_the_estimate(
        tmp_path: Path, statement: str, formula: str, value: str, bounds: str, expected: list[str]) -> None:
    """The cited bounds and calculated estimate still need independent support."""
    payload = seed(tmp_path, f'Counts were 12 and 40. Bounds were {bounds}.')
    payload['mechanical_audit'] = {'pass': True}
    result = calculated([{'name': name, 'value': count, 'unit': 'people',
                          'passage_ids': payload['evidence'][0]['passage_ids']}
                         for name, count in [('a', '12'), ('b', '40')]])
    estimate = result['outcome_result']['estimate']
    estimate.update(text=value, passage_ids=[])
    estimate['calculation']['formula'] = formula
    payload['study_results'] = [result]
    payload['claims'][0].update(text=statement, study_result_ids=['S1'])
    bound_audit = audit.bind(payload, review())
    check = bound_audit['claim_checks'][0]
    assert check.get('uncited_figures', []) == expected
    assert check['assessment'] == ('correction_needed' if expected else 'supported')
    assert corrections.targets(payload, bound_audit) == (['C1'] if expected else [])


@pytest.mark.parametrize('source', ['12 of 40 people.', '12/40', 'Counts were 12 and 40.', '12 out of 40.',
                                    'Counts were 12 and 40. Other outcome 70%, 95% CI.'])
@pytest.mark.parametrize('units', [(None, 'people'), ('events', None), ('events', 'people'), (None, None)])
@pytest.mark.parametrize(('formula', 'value', 'expected'), [
    ('a / b', '0.3%', ['0.3%']),
    ('100 * a / b', '30%', []),
])
def test_partially_labelled_counts_still_produce_a_ratio(
        source: str, units: tuple[str | None, str | None], formula: str, value: str, expected: list[str]) -> None:
    """A missing count unit cannot supply a conversion to percentage points."""
    inputs = [{'name': name, 'value': count, 'passage_ids': ['P1']}
              for name, count in [('a', '12'), ('b', '40')]]
    for item, unit in zip(inputs, units):
        if unit:
            item['unit'] = unit
    result = calculated(inputs)
    estimate = result['outcome_result']['estimate']
    estimate.update(text=value, passage_ids=[])
    estimate['calculation']['formula'] = formula
    assert missing(f'Risk was {value}.', source, results=['S1'], study_results=[result]) == expected


@pytest.mark.parametrize('ratio_unit', ['ratio', None])
@pytest.mark.parametrize('source', [
    'Control risk was 30%.', 'Event rate (%): control 30', '30% at 30 days', '30 and 40%',
    'Control 30 at day 30. Risk was 30 percent.', 'Event rate (percent)\nControl 30',
])
def test_input_percentage_comes_from_its_own_passage(ratio_unit: str | None, source: str) -> None:
    """Changing the input citation alone changes which scale the calculation supports."""
    risk = {'name': 'a', 'value': '30', 'passage_ids': ['P1']}
    ratio = {'name': 'r', 'value': '0.5', 'unit': ratio_unit, 'passage_ids': ['P2']}
    result = calculated([risk, ratio])
    estimate = result['outcome_result']['estimate']
    estimate.update(text='15', passage_ids=[])
    estimate['calculation']['formula'] = 'a * r'
    payload, passages = payload_for('Treated risk was 15%.', source,
                                    results=['S1'], study_results=[result])
    passages['P2'] = {'text': '30 patients. Risk ratio 0.5.'}
    claim = payload['claims'][0]
    assert uncited_figures(payload, claim, passages) == []
    risk['passage_ids'] = ['P2']
    assert uncited_figures(payload, claim, passages) == ['15%']
    risk['passage_ids'] = ['P1']
    assert uncited_figures(payload, claim, passages) == []


@pytest.mark.parametrize('source', [
    '30% of 40 patients and 10% of 60 patients.',
    'Event rates (%): 30 and 10. Counts: 40 and 60 patients.',
    'At 30 days, 30% of 40 patients and 10% of 60 patients.',
])
def test_weighted_percentages_can_draw_units_from_their_passages(source: str) -> None:
    """Patient counts weight the risks without changing their scale."""
    result = calculated([{'name': k, 'value': v, 'unit': u, 'passage_ids': ['P1']} for k, v, u in [
        ('a', '30', None), ('b', '10', None), ('n', '40', 'patients'), ('m', '60', 'patients')]])
    estimate = result['outcome_result']['estimate']
    estimate.update(text='18%', passage_ids=[])
    estimate['calculation']['formula'] = '(a*n+b*m)/(n+m)'
    assert missing('Risk was 18%.', source,
                   results=['S1'], study_results=[result]) == []


@pytest.mark.parametrize('extra', ['12% withdrew.', '12% CI.', '112% change.'])
def test_a_count_cannot_borrow_a_percentage(extra: str) -> None:
    """A count remains a count even if the same digits occur elsewhere."""
    result = calculated([{'name': 'a', 'value': '12', 'passage_ids': ['P1']},
                         {'name': 'b', 'value': '40', 'unit': 'people', 'passage_ids': ['P1']}])
    estimate = result['outcome_result']['estimate']
    estimate.update(text='0.3', passage_ids=[])
    estimate['calculation']['formula'] = 'a / b'
    assert missing('Risk was 0.3%.', f'12 of 40 people. {extra}', results=['S1'], study_results=[result]) == ['0.3%']
