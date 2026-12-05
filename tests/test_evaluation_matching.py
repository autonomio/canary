import json
import subprocess

import jsonschema
import pytest

from canary import evaluation_matching as matching

RESULTS = [{'id': 'SR1', 'papers': ['pmc1'], 'outcome': 'Death', 'unit': None, 'time_point': '30 days',
            'groups': [{'group_id': 'G1', 'name': 'Drug A', 'value': '5', 'denominator': '50', 'passage_ids': ['P1']}]},
           {'id': 'SR2', 'papers': ['pmc2'], 'outcome': 'Pain', 'unit': 'mm', 'time_point': None, 'groups': []}]
UNMATCHED = [{'reference_id': 1, 'paper': 'pmc1', 'outcome': 'Mortality', 'intervention': 'Drug A', 'comparator': 'Placebo', 'reason': 'outcome'},
             {'reference_id': 2, 'paper': 'pmc1', 'outcome': 'Death', 'intervention': 'Drug B', 'comparator': 'Placebo', 'reason': 'arm'},
             {'reference_id': 3, 'paper': 'pmc3', 'outcome': 'Stroke', 'intervention': 'Drug A', 'comparator': 'Placebo', 'reason': 'paper'}]


def test_requests_name_each_unmatched_record_with_the_results_on_its_paper_and_no_values():
    pending = matching.requests(UNMATCHED, RESULTS)
    assert pending == [{'paper': 'pmc1', 'canary': [{'study_result_id': 'SR1', 'outcome': 'Death', 'unit': None, 'time_point': '30 days',
                                                     'groups': [{'group_id': 'G1', 'name': 'Drug A'}]}],
                        'reference': [{'reference_id': 1, 'outcome': 'Mortality', 'intervention': 'Drug A', 'comparator': 'Placebo'},
                                      {'reference_id': 2, 'outcome': 'Death', 'intervention': 'Drug B', 'comparator': 'Placebo'}]}]


def test_every_asked_record_gets_one_pairing_and_answers_for_records_not_asked_are_dropped():
    def runner(prompt, schema, matcher):
        assert prompt.startswith(matching.PROMPT)
        return {'pairings': [{'reference_id': 1, 'study_result_id': 'SR1', 'intervention_group_id': 'G1', 'comparator_group_id': 'G2',
                              'reason': 'Death is mortality.'},
                             {'reference_id': 1, 'study_result_id': None, 'intervention_group_id': None, 'comparator_group_id': None,
                              'reason': 'Second answer.'},
                             {'reference_id': 9, 'study_result_id': 'SR1', 'intervention_group_id': 'G1', 'comparator_group_id': 'G2',
                              'reason': 'Not asked.'}, 'not a pairing']}
    judged = matching.judge(matching.requests(UNMATCHED, RESULTS), {'model': 'm', 'effort': 'high'}, runner)
    assert judged['pairings'] == [
        {'reference_id': 1, 'study_result_id': 'SR1', 'intervention_group_id': 'G1', 'comparator_group_id': 'G2',
         'reason': 'Death is mortality.', 'paper': 'pmc1'},
        {'reference_id': 2, 'study_result_id': None, 'intervention_group_id': None, 'comparator_group_id': None,
         'reason': 'The model returned no pairing for this record.', 'paper': 'pmc1'}]
    assert judged['matcher']['requests'] == 1


def test_a_reference_id_the_model_returns_as_text_keeps_its_reference_type():
    def runner(prompt, schema, matcher):
        answer = {'pairings': [{'reference_id': '1', 'study_result_id': 'SR1', 'intervention_group_id': 'G1',
                                'comparator_group_id': 'G2', 'reason': 'Death is mortality.'}]}
        jsonschema.validate(answer, schema)
        return answer
    judged = matching.judge(matching.requests(UNMATCHED[:1], RESULTS), {'model': 'm', 'effort': 'high'}, runner)
    assert judged['pairings'][0]['reference_id'] == 1 and judged['pairings'][0]['study_result_id'] == 'SR1'
    assert json.loads(json.dumps(matching.SCHEMA)) == matching.SCHEMA


def test_each_screen_all_synthesis_gets_one_pairing_to_a_known_coverage_guided_synthesis_or_none():
    using = [{'id': 'S1', 'outcome': 'Recall', 'comparison': 'A vs B', 'method': 'narrative', 'effect_measure': None,
              'direction': 'Favours A', 'estimate': {'estimate': 1, 'lower': 0.5, 'upper': 1.5}, 'reference_ids': ['w1']},
             {'id': 'S2', 'outcome': 'Speed', 'comparison': 'A vs B', 'method': None, 'effect_measure': None, 'direction': None,
              'estimate': None, 'reference_ids': ['w2']}]
    guided = [{'id': 'G1', 'outcome': 'Memory', 'comparison': 'B vs A', 'method': None, 'effect_measure': None, 'direction': 'Favours A',
               'estimate': None, 'reference_ids': []}]
    asked = []

    def runner(prompt, schema, matcher):
        asked.append(prompt)
        answer = {'pairings': [{'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'reversed', 'direction': 'same',
                                'reason': 'Recall is memory.'},
                               {'synthesis_id': 'S2', 'coverage_synthesis_id': 'G9', 'orientation': 'same', 'direction': 'same',
                                'reason': 'Invented.'}]}
        jsonschema.validate(answer, schema)
        return answer
    judged = matching.judge_syntheses('Held_2021', using, guided, {'model': 'm', 'effort': 'high'}, runner)
    assert judged['pairings'] == [
        {'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'reversed', 'direction': 'same', 'reason': 'Recall is memory.'},
        {'synthesis_id': 'S2', 'coverage_synthesis_id': None, 'orientation': 'same', 'direction': 'same', 'reason': 'Invented.'}]
    request = json.loads(asked[0][len(matching.SYNTHESIS_PROMPT):])
    assert request['review'] == 'Held_2021' and 'estimate' not in json.dumps(request) and 'reference_ids' not in json.dumps(request)
    assert judged['matcher']['prompt_sha256'] == matching.digest(matching.SYNTHESIS_PROMPT)
    silent = matching.judge_syntheses('Held_2021', using[:1], guided, {'model': 'm', 'effort': 'high'}, lambda *_: {'pairings': []})
    assert silent['pairings'] == [{'synthesis_id': 'S1', 'coverage_synthesis_id': None, 'orientation': 'unclear', 'direction': 'unclear',
                                   'reason': 'The model returned no pairing for this synthesis.'}]


def test_an_answer_that_is_not_an_object_leaves_every_record_without_a_pairing():
    for answer in ([], 'pairings', {'pairings': 'none'}):
        judged = matching.judge(matching.requests(UNMATCHED[:1], RESULTS), {'model': 'm', 'effort': 'high'}, lambda *_: answer)
        assert [p['study_result_id'] for p in judged['pairings']] == [None]
        silent = matching.judge_syntheses('Held_2021', [{'id': 'S1', 'outcome': 'Recall', 'comparison': None, 'method': None,
                                                          'effect_measure': None, 'direction': None}], [],
                                          {'model': 'm', 'effort': 'high'}, lambda *_: answer)
        assert silent['pairings'][0]['coverage_synthesis_id'] is None


def test_a_pairing_session_that_runs_out_of_time_is_a_scoring_error(monkeypatch, tmp_path):
    monkeypatch.setenv('CANARY_CODEX_EXECUTABLE', str(tmp_path / 'codex'))

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs['timeout'])
    monkeypatch.setattr(matching.subprocess, 'run', slow)
    with pytest.raises(ValueError, match='did not finish within 1800 seconds'):
        matching.codex('prompt', matching.SCHEMA, {'model': 'm', 'effort': 'high'})


def test_the_pairing_session_can_write_only_its_answer_and_has_no_network(monkeypatch, tmp_path):
    monkeypatch.setenv('CANARY_CODEX_EXECUTABLE', str(tmp_path / 'codex'))
    seen = []

    def run(command, **kwargs):
        seen.append(command)
        output = command[command.index('-o') + 1]
        with open(output, 'w', encoding='utf-8') as stream:
            stream.write('{"pairings": []}')
        return subprocess.CompletedProcess(command, 0, '', '')
    monkeypatch.setattr(matching.subprocess, 'run', run)
    assert matching.codex('prompt', matching.SCHEMA, {'model': 'm', 'effort': 'high'}) == {'pairings': []}
    options = ' '.join(seen[0])
    assert 'network={enabled=false}' in options and 'network_access=true' not in options and 'web_search="disabled"' in options
