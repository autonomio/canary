import json
from datetime import datetime, timezone
from pathlib import Path
import threading
from types import SimpleNamespace
import zipfile

import httpx
import jsonschema
import pytest

from canary import api_contract, cli, dashboard, evaluation, evaluation_results as results, methods
from canary.research_bundle import file_hash

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
SEED = 1
ENGINE = {'python': '3.12.1', 'sources': {'coverage_protocol.py': 'a' * 64, 'coverage_runtime.py': 'b' * 64}}
YUN = [{'id': 1, 'pmcid': 1, 'outcome': 'Mortality', 'intervention': 'Drug A', 'comparator': 'Placebo', 'outcome_type': 'binary',
        'split': 'TEST', 'intervention_events': '5', 'intervention_group_size': '50', 'comparator_events': '3',
        'comparator_group_size': '50'},
       {'id': 2, 'pmcid': 2, 'outcome': 'Mortality', 'intervention': 'Drug A', 'comparator': 'Placebo', 'outcome_type': 'binary',
        'split': 'TEST', 'intervention_events': '2', 'intervention_group_size': '30', 'comparator_events': '1',
        'comparator_group_size': '30'}]


def pinned(root, name):
    path = root / name
    return {'path': name, 'sha256': file_hash(path), 'bytes': path.stat().st_size}


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    synergy, yun = tmp_path / 'refs' / 'synergy', tmp_path / 'refs' / 'yun'
    (synergy / 'Held_2021').mkdir(parents=True)
    (synergy / 'Held_2021' / 'labels.csv').write_text('openalex_id,doi,pmid,lens_id,label_included,label_abstract_included\n'
                                                      'https://openalex.org/w1,,,,1,1\nhttps://openalex.org/w2,,,,1,1\n'
                                                      'https://openalex.org/w3,,,,0,0\n')
    with zipfile.ZipFile(synergy / 'Held_2021' / 'works_1.zip', 'w') as archive:
        archive.writestr('works.json', json.dumps([{'id': f'https://openalex.org/W{n}', 'title': f'Study {n}',
                                                    'publication_date': '2020-01-01'} for n in (1, 2, 3)]))
    (yun / 'evaluation/data').mkdir(parents=True)
    (yun / 'evaluation/data/annotated_rct_dataset.json').write_text(json.dumps(YUN))
    manifests = {'synergy-plus': {'id': 'synergy-plus', 'version': '3.0', 'source': {'commit': 'd6c46f3'}, 'reviews': [
                     {'key': 'Held_2021', 'role': 'held_out', 'title': 'Held', 'review_doi': '10.9/held', 'review_published': '2021-03-10',
                      'files': [pinned(synergy, 'Held_2021/labels.csv'), pinned(synergy, 'Held_2021/works_1.zip')]}]},
                 'yun-2024-rct-extraction': {'id': 'yun-2024-rct-extraction', 'version': '1bc768d', 'source': {'commit': '1bc768d'},
                                             'answers_public_since': '2024-03-18',
                                             'fields': {'unevaluated': {'unit': 'The reference records no units.',
                                                                        'time_point': 'The reference records no time point.'}},
                                             'files': [pinned(yun, 'evaluation/data/annotated_rct_dataset.json')]}}
    monkeypatch.setattr(evaluation, 'references', lambda: manifests)
    roots = {'synergy-plus': synergy, 'yun-2024-rct-extraction': yun}
    evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], roots, now=NOW)
    return tmp_path / 'eval', roots


def receipts(bundle, model='gpt-6.1-sol', effort='xhigh', engine=ENGINE):
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / 'research-receipt.json').write_text(json.dumps({'cli_version': '0.9.1', 'model': model, 'reasoning_effort': effort, 'exit_code': 0}))
    (bundle / 'research-prompt.txt').write_text(f'Question for {bundle.name}')
    (bundle / 'compile-report.json').write_text(json.dumps({'engine': engine}))
    return bundle


def screening_run(tmp_path, name='screen', **settings):
    bundle = receipts(tmp_path / name, **settings)
    (bundle / 'candidates.jsonl').write_text('\n'.join(json.dumps({'id': f'W{n}'}) for n in (1, 2, 3, 9)) + '\n')
    (bundle / 'paper-selection.json').write_text(json.dumps({'selection': {'decisions': [
        {'work_id': 'W1', 'decision': 'include'}, {'work_id': 'W2', 'decision': 'exclude', 'reason': 'Off topic'},
        {'work_id': 'W9', 'decision': 'include'}], 'selected_for_review_ids': ['W1']}}))
    return bundle


def extraction_run(tmp_path, outcome='Mortality', **settings):
    bundle = receipts(tmp_path / 'extract', **settings)
    (bundle / 'answer.json').write_text(json.dumps({
        'references': [{'id': 'R1', 'paper': {'url': 'https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1/'}}],
        'protocol_outcomes': [{'id': 'O1', 'name': outcome}],
        'studies': [{'id': 'S1', 'groups': [{'id': 'G1', 'description': {'value': 'Drug A', 'paragraph_ids': []}},
                                            {'id': 'G2', 'description': {'value': 'Placebo', 'paragraph_ids': []}}]}],
        'study_results': [{'id': 'SR1', 'study_id': 'S1', 'reference_ids': ['R1'], 'outcome': {'id': 'O1'},
                           'outcome_result': {'groups': [{'group_id': 'G1', 'value': {'value': '5', 'paragraph_ids': ['R1-p1']},
                                                          'denominator': {'value': '50', 'paragraph_ids': ['R1-p1']}},
                                                         {'group_id': 'G2', 'value': None,
                                                          'denominator': {'value': '50', 'paragraph_ids': ['R1-p1']}}]}}]}))
    (bundle / 'references.json').write_text(json.dumps([{'id': 'W2', 'url': 'https://www.ncbi.nlm.nih.gov/pmc/articles/PMC2/'}]))
    (bundle / 'paper-selection.json').write_text(json.dumps({'selection': {}, 'reviewed_papers': [{'work_id': 'R1'}, {'work_id': 'W2'}]}))
    return bundle


def test_a_result_records_the_configuration_scores_disagreements_and_limits_once(tmp_path, frozen):
    folder, roots = frozen
    saved = results.record(folder, roots, [{'bundle': screening_run(tmp_path), 'kind': 'screening', 'review': 'Held_2021'},
                                           {'bundle': extraction_run(tmp_path), 'kind': 'extraction'}], now=NOW)
    assert saved['id'].startswith('EV-') and (folder / 'results' / f"{saved['id']}.json").is_file()
    assert saved['configuration'] == {'role': 'research', 'tool': 'Codex CLI', 'version': '0.9.1', 'model': 'gpt-6.1-sol',
                                      'effort': 'xhigh', 'prompt_template_sha256': 'a' * 64,
                                      'engine_sha256': results.digest(ENGINE),
                                      'engine_sources_sha256': results.digest({'coverage_runtime.py': 'b' * 64}),
                                      'python': '3.12.1', 'dependency_lock_sha256': None}
    assert len(saved['prompt_sha256']) == 2 and saved['prompt_sha256'][0] != saved['prompt_sha256'][1]
    assert saved['scope'] == {'purpose': 'reported', 'reviews': ['Held_2021'], 'modes': ['coverage-guided'], 'extraction_split': 'TEST',
                              'extraction_sample': None}
    assert saved['references'] == [{'id': 'synergy-plus', 'version': '3.0', 'commit': 'd6c46f3'},
                                   {'id': 'yun-2024-rct-extraction', 'version': '1bc768d', 'commit': '1bc768d'}]
    assert (saved['screening'][0]['screening']['rate']['found'], saved['screening'][0]['screening']['rate']['total']) == (1, 2)
    assert [(d['kind'], d.get('id'), d.get('field')) for d in saved['disagreements']] == [
        ('wrongly_excluded', 'w2', None), ('canary_exclude_reference_include', 'w2', None), ('extraction_missing', None, 'events')]
    assert (saved['extraction']['on_papers_read'], saved['extraction']['results']['matched']['total']) == (2, 2)
    assert saved['outside_reference'] == [{'review': 'Held_2021', 'mode': 'coverage-guided', 'retained': ['w9']}]
    assert saved['resolutions'] == [] and saved['unresolved'] == [
        {'kind': 'unmatched_result', 'reference_id': 2, 'paper': 'pmc2', 'outcome': 'Mortality', 'intervention': 'Drug A',
         'comparator': 'Placebo', 'reason': 'paper'}]
    assert saved['limits'] == [
        'Unit is not evaluated: The reference records no units.',
        'Time point is not evaluated: The reference records no time point.',
        "Standard deviations are not evaluated: This run's study table predates group standard deviations, so it has none to compare.",
        'Extraction names are matched exactly; differently worded outcomes and groups count as unmatched.',
        'Retrieval for Held_2021 is pending: The reference review has no documented search end date in this freeze.',
        'The comparison of selection modes for Held_2021 is pending: Screen-all selection has not been scored on this review.',
        "Held_2021's included studies are public from 2021-03-10, when the review was published.",
        'The extraction annotations are public from 2024-03-18.',
        'Publication dates show when the answers became public; whether a model saw them in training is unknown.']
    assert results._verified(json.loads((folder / 'results' / f"{saved['id']}.json").read_text()))
    assert results.shown_limits(saved) == saved['limits'] and results.one_review(saved['scope']) is None
    with pytest.raises(FileExistsError):
        results.record(folder, roots, [{'bundle': screening_run(tmp_path), 'kind': 'screening', 'review': 'Held_2021'},
                                       {'bundle': extraction_run(tmp_path), 'kind': 'extraction'}], now=NOW)


def test_differently_worded_names_are_paired_by_the_frozen_model_without_values(tmp_path, frozen):
    _, roots = frozen
    folder = tmp_path / 'matched'
    evaluation.freeze(folder, 'reported', ['Held_2021'], roots, matcher={'model': 'judge-model', 'effort': 'high'}, now=NOW)
    asked = []

    def runner(prompt, schema, matcher):
        asked.append((prompt, matcher))
        return {'pairings': [{'reference_id': 1, 'study_result_id': 'SR1', 'intervention_group_id': 'G1',
                              'comparator_group_id': 'G2', 'reason': 'Death is mortality.'}]}
    saved = results.record(folder, roots, [{'bundle': extraction_run(tmp_path, outcome='Death'), 'kind': 'extraction'}],
                           now=NOW, runner=runner)
    prompt, matcher = asked[0]
    assert len(asked) == 1 and matcher == {'model': 'judge-model', 'effort': 'high'}
    assert '"Death"' in prompt and '"Mortality"' in prompt and '"value"' not in prompt and '"denominator"' not in prompt
    extraction = saved['extraction']
    assert extraction['results']['matched_by'] == {'name': 0, 'judge': 1}
    assert extraction['judged'] == [{'reference_id': 1, 'study_result_id': 'SR1', 'intervention_group_id': 'G1',
                                     'comparator_group_id': 'G2', 'reason': 'Death is mortality.', 'paper': 'pmc1', 'accepted': True,
                                     'reference': {'outcome': 'Mortality', 'intervention': 'Drug A', 'comparator': 'Placebo'},
                                     'canary': {'outcome': 'Death', 'intervention': 'Drug A', 'comparator': 'Placebo'}}]
    assert extraction['matcher'] == {'model': 'judge-model', 'effort': 'high', 'prompt_sha256': results.digest(results.evaluation_matching.PROMPT),
                                     'schema_sha256': results.digest(results.evaluation_matching.SCHEMA), 'requests': 1}
    assert extraction['fields']['events']['agree'] == 1
    assert not any(line.startswith('Extraction names are matched exactly') for line in saved['limits'])


def analysis(estimate, lower, upper):
    return {'analyses': [{'primary': True, 'estimate': estimate, 'lower': lower, 'upper': upper}]}


def mode_run(tmp_path, name, included, synthesis):
    bundle = screening_run(tmp_path, name)
    (bundle / 'paper-selection.json').write_text(json.dumps({'selection': {'decisions': [
        {'work_id': w, 'decision': 'include'} for w in included], 'selected_for_review_ids': []}}))
    (bundle / 'answer.json').write_text(json.dumps({'references': [{'id': w, 'paper': {'url': f'https://openalex.org/{w}'}} for w in included],
                                                   'study_results': [{'id': 'R1', 'reference_ids': included}], 'syntheses': [synthesis]}))
    return bundle


def test_a_real_difference_is_decided_by_the_frozen_rule_with_differently_named_syntheses_paired_by_the_model(tmp_path, frozen):
    _, roots = frozen
    folder = tmp_path / 'modes'
    evaluation.freeze(folder, 'reported', ['Held_2021'], roots, matcher={'model': 'judge-model', 'effort': 'high'}, now=NOW)
    guided = mode_run(tmp_path, 'guided', ['W1'], {'id': 'G1', 'outcome': 'Memory', 'comparison': 'Training vs none',
                                                   'study_result_ids': ['R1'], 'statistics': analysis(0.3, 0.1, 0.5), 'effect_measure': 'Standardised mean difference'})
    everything = mode_run(tmp_path, 'all', ['W1', 'W2'], {'id': 'S1', 'outcome': 'Recall', 'comparison': 'Training vs none',
                                                          'study_result_ids': ['R1'], 'statistics': analysis(-0.2, -0.4, -0.1), 'effect_measure': 'Standardised mean difference'})
    asked = []

    def runner(prompt, schema, matcher):
        asked.append(prompt)
        return {'pairings': [{'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'same', 'direction': 'opposite',
                              'reason': 'Recall is memory.'}]}
    saved = results.record(folder, roots, [{'bundle': guided, 'kind': 'screening', 'review': 'Held_2021'},
                                           {'bundle': everything, 'kind': 'screening', 'review': 'Held_2021', 'mode': 'screen-all'}],
                           now=NOW, runner=runner)
    conclusion = saved['comparisons']['Held_2021']['conclusion']
    assert len(asked) == 1 and (conclusion['material'], conclusion['added']) == (True, ['w2'])
    assert saved['limits'][-1] == 'The comparison of selection modes covers one review, Held_2021.'
    assert results.shown_limits(saved) == saved['limits']
    assert [(r['kind'], r['review'], r['mode'], r['revision']) for r in saved['run_revisions']] == [
        ('screening', 'Held_2021', 'coverage-guided', None), ('screening', 'Held_2021', 'screen-all', None)]
    assert saved['scorer_revision'] is None or set(saved['scorer_revision']) == {'commit', 'modified'}
    assert conclusion['rule'] == evaluation.CONCLUSION_RULE and conclusion['matcher']['model'] == 'judge-model'
    assert {k: conclusion['syntheses'][0][k] for k in ('counterpart_id', 'paired_by', 'compared_by', 'direction_changed', 'significance_changed')} == {
        'counterpart_id': 'G1', 'paired_by': 'model', 'compared_by': 'estimates', 'direction_changed': True, 'significance_changed': False}


def test_the_model_judges_stated_directions_of_syntheses_matched_by_name(tmp_path, frozen):
    _, roots = frozen
    folder = tmp_path / 'stated'
    evaluation.freeze(folder, 'reported', ['Held_2021'], roots, matcher={'model': 'judge-model', 'effort': 'high'}, now=NOW)
    named = {'outcome': 'Recall', 'comparison': 'Training vs none', 'study_result_ids': ['R1']}
    guided = mode_run(tmp_path, 'guided', ['W1'], dict(named, id='G1', explanation={'direction': 'Favours training'}))
    everything = mode_run(tmp_path, 'all', ['W1', 'W2'], dict(named, id='S1', explanation={'direction': 'No benefit'}))
    asked = []

    def runner(prompt, schema, matcher):
        asked.append(prompt)
        return {'pairings': [{'synthesis_id': 'S1', 'coverage_synthesis_id': 'G1', 'orientation': 'same', 'direction': 'opposite',
                              'reason': 'Opposite findings.'}]}
    saved = results.record(folder, roots, [{'bundle': guided, 'kind': 'screening', 'review': 'Held_2021'},
                                           {'bundle': everything, 'kind': 'screening', 'review': 'Held_2021', 'mode': 'screen-all'}],
                           now=NOW, runner=runner)
    entry = saved['comparisons']['Held_2021']['conclusion']['syntheses'][0]
    assert len(asked) == 1 and (entry['paired_by'], entry['compared_by'], entry['direction_changed']) == ('name', 'stated directions', True)


def test_a_matcher_needs_a_model_and_an_effort(tmp_path, frozen):
    _, roots = frozen
    with pytest.raises(ValueError, match='model and a reasoning effort'):
        evaluation.freeze(tmp_path / 'bad', 'reported', ['Held_2021'], roots, matcher={'model': 'judge-model'}, now=NOW)


def test_runs_with_different_configurations_or_missing_settings_are_refused(tmp_path, frozen):
    folder, roots = frozen
    with pytest.raises(ValueError, match='once per selection mode'):
        results.record(folder, roots, [{'bundle': screening_run(tmp_path), 'kind': 'screening', 'review': 'Held_2021'},
                                       {'bundle': screening_run(tmp_path, 'again'), 'kind': 'screening', 'review': 'Held_2021',
                                        'mode': 'coverage-guided'}])
    with pytest.raises(ValueError, match='different configurations'):
        results.record(folder, roots, [{'bundle': screening_run(tmp_path), 'kind': 'screening', 'review': 'Held_2021'},
                                       {'bundle': extraction_run(tmp_path, effort='high'), 'kind': 'extraction'}])
    with pytest.raises(ValueError, match='does not record prompt_template_sha256, engine_sha256, engine_sources_sha256, python'):
        results.configuration(screening_run(tmp_path, 'bare', engine={}))
    with pytest.raises(ValueError, match='no research session receipt'):
        results.configuration(tmp_path)


def published_result(tmp_path, frozen, monkeypatch):
    folder, roots = frozen
    saved = results.record(folder, roots, [{'bundle': screening_run(tmp_path), 'kind': 'screening', 'review': 'Held_2021'}], now=NOW)
    shipped = tmp_path / 'package'
    (shipped / 'evaluations' / 'results').mkdir(parents=True)
    (shipped / 'evaluations' / 'results' / f"{saved['id']}.json").write_bytes((folder / 'results' / f"{saved['id']}.json").read_bytes())
    monkeypatch.setattr(results, 'files', lambda package: shipped)
    return saved, shipped


def test_the_appendix_cites_a_reported_evaluation_only_for_the_configuration_it_tested(tmp_path, frozen, monkeypatch):
    saved, shipped = published_result(tmp_path, frozen, monkeypatch)
    config = {'role': 'research', 'tool': 'Codex CLI', 'version': '0.9.1', 'model': 'gpt-6.1-sol', 'effort': 'xhigh'}
    same = receipts(tmp_path / 'later-run')
    line, cited = methods.evaluation_line(config, same)
    url = cited['url']
    assert cited['id'] == saved['id'] and line == (f"Evaluated in {saved['id']} on held-out reviews (synergy-plus 3.0, yun-2024-rct-extraction 1bc768d): "
                    'Held_2021 coverage-guided, retrieval not scored, screening 1/2.')
    assert url == f"https://github.com/autonomio/canary/blob/main/src/canary/evaluations/results/{saved['id']}.json"
    newer = receipts(tmp_path / 'newer-engine', engine={**ENGINE, 'sources': {**ENGINE['sources'], 'coverage_runtime.py': 'c' * 64}})
    assert methods.evaluation_line(config, newer)[0].endswith("screening 1/2. This run's other engine files differ from that evaluation.")
    interpreter = receipts(tmp_path / 'new-python', engine={**ENGINE, 'python': '3.13.0', 'dependency_lock_sha256': 'e' * 64})
    assert methods.evaluation_line(config, interpreter)[0].endswith(
        "This run's Python version and dependency lock differ from that evaluation.")
    changed = receipts(tmp_path / 'new-prompt', engine={**ENGINE, 'sources': {**ENGINE['sources'], 'coverage_protocol.py': 'd' * 64}})
    assert methods.evaluation_line(dict(config, model='gpt-7'), changed) == (
        f"This configuration has not been evaluated. {saved['id']} tested a different model and prompt template.", None)
    assert methods.evaluation_line(config, None) == ('This configuration has not been evaluated.', None)
    older = dict(json.loads((shipped / 'evaluations' / 'results' / f"{saved['id']}.json").read_text()), url='https://example.org/old')
    older = dict(older, id='EV-older', recorded_at='2026-01-01T00:00:00+00:00')
    both = results.citation(results.configuration_from(config, {'engine': ENGINE}), [dict(saved, url='https://example.org/new'), older])
    assert [r['id'] for r in both['results']] == [saved['id'], 'EV-older'] and both['engine_differences'] == {saved['id']: [], 'EV-older': []}
    monkeypatch.setattr(results, 'published', lambda: [dict(saved, url='https://example.org/new'), older])
    line, cited = methods.evaluation_line(config, same)
    assert line.split('\n')[1].startswith('Evaluated in EV-older') and cited['url'] == 'https://example.org/new'
    assert methods.evaluation_line(dict(config, effort='high'), same)[0] == (
        f"This configuration has not been evaluated. {saved['id']} tested a different effort; EV-older tested a different effort.")
    monkeypatch.undo()
    monkeypatch.setattr(results, 'files', lambda package: shipped)
    (same / 'research-receipt.json').write_text(json.dumps({'cli_version': '0.9.1', 'model': 'gpt-6.1-sol', 'reasoning_effort': 'xhigh',
                                                            'exit_code': 0, 'response_retry': True}))
    view = {'run': {}, 'answer': {}}
    cited = [e for e in methods.automation_entries(view, {}, same) if e['label'].startswith(methods.ROLES['research'])]
    assert cited[0]['url'] is None and cited[0]['evaluation'] is None and 'This configuration has not been evaluated.' in cited[0]['text']
    (same / 'research-receipt.json').write_text(json.dumps({'cli_version': '0.9.1', 'model': 'gpt-6.1-sol', 'reasoning_effort': 'xhigh', 'exit_code': 0}))
    cited = [e for e in methods.automation_entries(view, {}, same) if e['label'].startswith(methods.ROLES['research'])]
    assert cited[0]['url'] == url and cited[0]['evaluation'] == saved['id'] and f"Evaluated in {saved['id']}" in cited[0]['text']
    record = json.loads((shipped / 'evaluations' / 'results' / f"{saved['id']}.json").read_text())
    (shipped / 'evaluations' / 'results' / f"{saved['id']}.json").write_text(json.dumps(dict(record, scope=dict(record['scope'], purpose='development'))))
    with pytest.raises(ValueError, match='does not match its identifier'):
        results.published()
    development = dict(record, scope=dict(record['scope'], purpose='development'))
    assert results.citation(results.configuration_from(config, {'engine': ENGINE}), [development]) == {'status': 'untested', 'results': [], 'differences': {}}


def test_published_evaluations_are_served_by_the_api_and_cli(tmp_path, frozen, monkeypatch, capsys):
    saved, _ = published_result(tmp_path, frozen, monkeypatch)
    server = dashboard.make_server(0, root=tmp_path / 'service', registry=tmp_path / 'service' / 'registry.json')
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', timeout=20) as client:
            listed = client.get('/api/evaluations').json()['evaluations']
            assert [(e['id'], e['scope']['purpose'], e['screening'][0]['screening']['found']) for e in listed] == [(saved['id'], 'reported', 1)]
            one = client.get(f"/api/evaluations/{saved['id']}")
            assert one.status_code == 200 and one.json()['sha256'] == saved['sha256'] and one.json()['url'].endswith(f"{saved['id']}.json")
            jsonschema.validate(one.json(), api_contract.schemas()['Evaluation'])
            missing = client.get('/api/evaluations/EV-000000000000')
            assert (missing.status_code, missing.json()['code']) == (404, 'unknown_evaluation')
            paths = client.get('/openapi.json').json()['paths']
            assert paths['/api/evaluations']['get']['x-canary-mcp']['name'] == 'canary_evaluations'
            assert paths['/api/evaluations/{evaluation_id}']['get']['x-canary-mcp']['readOnly'] is True
        assert cli.main(['evaluations', saved['id'], '--port', str(server.server_port)]) == 0
        assert json.loads(capsys.readouterr().out)['id'] == saved['id']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_canary_ships_no_unverified_results():
    assert all(Path(r['url']).name == r['id'] + '.json' for r in results.published())


def test_a_saved_appendix_cites_an_evaluation_published_after_the_run_finished(tmp_path, frozen, monkeypatch):
    config = {'role': 'research', 'tool': 'Codex CLI', 'version': '0.9.1', 'model': 'gpt-6.1-sol', 'effort': 'xhigh'}
    kept = {'configuration': results.configuration_from(config, {'engine': ENGINE}), 'prompt_sha256': 'f' * 64}
    head = 'Tool: Codex CLI\nModel: gpt-6.1-sol\nSession completed.\nNo separate check of this step was recorded.'

    def saved(*texts):
        return {'question': 'q', 'searches': [], 'sections': [{'title': 'Automation and checks', 'entries': [
            {'label': label, 'text': text, 'passages': [], 'url': None} for label, text in texts]}]}

    before = saved(('Screening and extraction', head + '\nNo matching evaluation was recorded.'))
    monkeypatch.setattr(results, 'files', lambda package: tmp_path / 'unpublished')
    assert methods.recited(before, kept)['sections'][0]['entries'][0]['text'] == head + '\nThis configuration has not been evaluated.'
    published, _ = published_result(tmp_path, frozen, monkeypatch)
    audit = 'Tool: Codex CLI\nNo separate check of this step was recorded.\nNo matching evaluation was recorded.'
    retried = head + '\n' + methods.RETRIED + '\nNo matching evaluation was recorded.'
    after = methods.recited(saved(('Screening and extraction', head + '\nNo matching evaluation was recorded.'),
                                  ('Audit of claims and evidence · Round 0', audit),
                                  ('Screening and extraction · Round 1', retried)), kept)
    after['sections'][0]['entries'].append({'label': 'Translation', 'text': {'screening': 'English abstracts.'}, 'passages': [], 'url': None})
    after = methods.recited(after, kept)
    research, other, round_one, translation = after['sections'][0]['entries']
    assert translation['text'] == 'Screening: English abstracts.'
    assert research['text'].startswith(head + f"\nEvaluated in {published['id']} on held-out reviews")
    assert research['evaluation'] == published['id'] and research['url'].endswith(f"{published['id']}.json")
    assert other['text'] == audit and other['evaluation'] is None and round_one['text'] == retried
    unrecorded = saved(('Screening and extraction', head + '\nNo matching evaluation was recorded.'))
    assert methods.recited(unrecorded, None)['sections'][0]['entries'][0] == {
        'label': 'Screening and extraction', 'text': head + '\nThis configuration has not been evaluated.', 'passages': [],
        'url': None, 'evaluation': None}
    current = saved((methods.ROLES['research'], head + '\nNo matching evaluation was recorded.'))
    assert methods.recited(current, None)['sections'][0]['entries'][0]['text'] == head + '\nThis configuration has not been evaluated.'
    assert methods.ROLES['research'] == 'Screening, extraction and grouping of studies into syntheses'
    retried_first = saved(('Screening and extraction', retried))
    assert methods.recited(retried_first, kept)['sections'][0]['entries'][0]['text'] == retried
    older = dict(saved(('Who checked the findings', 'Audit status: partial.')), protocol_versions=[])
    jsonschema.validate(methods.recited(older, kept), api_contract.schemas()['MethodsAppendix'])


def test_an_unverified_shipped_result_leaves_the_rest_of_the_appendix_readable(monkeypatch):
    def broken():
        raise ValueError('Evaluation result EV-1.json does not match its identifier')
    monkeypatch.setattr(results, 'published', broken)
    config = {'role': 'research', 'tool': 'Codex CLI', 'version': '0.9.1', 'model': 'gpt-6.1-sol', 'effort': 'xhigh'}
    assert methods.cite(results.configuration_from(config, {'engine': ENGINE})) == (
        'This configuration has not been evaluated. Evaluation result EV-1.json does not match its identifier.', None)


def test_a_result_scored_on_a_frozen_sample_says_how_the_articles_were_drawn(tmp_path, frozen):
    _, roots = frozen
    folder = tmp_path / 'sampled'
    evaluation.freeze(folder, 'reported', ['Held_2021'], roots, extraction_sample={'size': 1, 'seed': SEED}, now=NOW)
    saved = results.record(folder, roots, [{'bundle': extraction_run(tmp_path), 'kind': 'extraction'}], now=NOW)
    assert saved['scope']['extraction_sample'] == {'size': 1, 'seed': SEED, 'of': 2, 'method': evaluation.SAMPLE_METHOD}
    assert saved['extraction']['papers'] == ['pmc1'] and saved['extraction']['reference_records'] == 1
    assert ('Extraction is scored on 1 of the 2 articles in the TEST split, drawn at random with seed '
            f'{SEED} when the evaluation was frozen.') in saved['limits']


def test_the_recorded_revision_names_the_checkout_and_whether_it_was_modified(monkeypatch):
    from canary import research_bundle
    calls = []

    def run(command, **kwargs):
        calls.append(command[3])
        return SimpleNamespace(returncode=0, stdout='abc123\n' if command[-1] == 'HEAD' else ' M src/canary/prisma.py\n')
    monkeypatch.setattr(research_bundle, 'distribution', lambda name: SimpleNamespace(read_text=lambda file: None))
    monkeypatch.setattr(research_bundle.subprocess, 'run', run)
    assert research_bundle.canary_revision() == {'commit': 'abc123', 'modified': True}
    assert calls == ['ls-files', 'rev-parse', 'status']
    monkeypatch.setattr(research_bundle.subprocess, 'run', lambda command, **kwargs: SimpleNamespace(
        returncode=1 if command[3] == 'ls-files' else 0, stdout='abc123\n'))
    assert research_bundle.canary_revision() is None
    monkeypatch.setattr(research_bundle, 'distribution', lambda name: SimpleNamespace(
        read_text=lambda file: json.dumps({'url': 'https://github.com/autonomio/canary', 'vcs_info': {'vcs': 'git', 'commit_id': 'def456'}})))
    assert research_bundle.canary_revision() == {'commit': 'def456', 'modified': None}
    monkeypatch.setattr(research_bundle, 'distribution', lambda name: SimpleNamespace(read_text=lambda file: None))
    monkeypatch.setattr(research_bundle.subprocess, 'run', lambda command, **kwargs: SimpleNamespace(returncode=128, stdout=''))
    assert research_bundle.canary_revision() is None


def test_a_result_names_the_revision_each_run_started_from_apart_from_the_scoring_revision(tmp_path, frozen, monkeypatch):
    folder, roots = frozen
    started = {'commit': 'a' * 40, 'modified': False}
    bundle = screening_run(tmp_path)
    report = json.loads((bundle / 'compile-report.json').read_text())
    (bundle / 'compile-report.json').write_text(json.dumps(dict(report, canary_revision=started)))
    monkeypatch.setattr(results, 'canary_revision', lambda: {'commit': 'b' * 40, 'modified': True})
    saved = results.record(folder, roots, [{'bundle': bundle, 'kind': 'screening', 'review': 'Held_2021'}], now=NOW)
    assert saved['run_revisions'] == [{'kind': 'screening', 'review': 'Held_2021', 'mode': 'coverage-guided', 'revision': started}]
    assert saved['scorer_revision'] == {'commit': 'b' * 40, 'modified': True}
    assert results.summary(saved)['run_revisions'] == saved['run_revisions']
    jsonschema.validate(dict(saved, url='https://example.org', shown_limits=[]), api_contract.schemas()['Evaluation'])


def test_the_revision_a_run_started_from_survives_compaction(tmp_path):
    from canary import compact_bundle
    from test_compact_bundle import prepared
    prepared(tmp_path)
    recorded = json.loads((tmp_path / 'compile-report.json').read_text())['canary_revision']
    assert recorded == results.run_revision(tmp_path)
    assert recorded is None or set(recorded) == {'commit', 'modified'}
    compact_bundle.retain(tmp_path)
    assert not (tmp_path / 'compile-report.json').exists()
    assert results.run_revision(tmp_path) == recorded
