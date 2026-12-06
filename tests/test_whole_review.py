import copy
import io
import json
from pathlib import Path
import re
import zipfile

import httpx
import jsonschema

from canary import (api_contract, bundle_connectors, cli, command_client, compact_bundle, coverage_export, dashboard,
                    evaluation_results, mcp_server, methods, prisma, research_bundle, research_spec, review_history, runs)
from canary.candidate_index import CandidateIndex
import romyasamit_review as fixture
from test_analysis_import import analysis, checked
from test_assessments import SOFTWARE, authors, post, saved
from test_coverage_evidence_ui import run_dashboard
from test_coverage_runtime import work
from test_prisma_abstract import drafted, recorded_work
from test_record_flow import decision as selection_decision
from test_research_bundle import DECLARATION, completed, seed
from test_study_table import VERSIONS, result, result_kinds
import test_review_decisions_api

review_client = test_review_decisions_api.review_client
EVALUATION = 'EV-dcd68a5b48ba'
PERSON = {'kind': 'person', 'name': 'A. Lee', 'role': 'screener', 'identity': 'self_declared'}


def screened(record, judgement, reason='Read the title and abstract.'):
    return {'subject': f'{record} · screening', 'subject_id': f'screening:{record}', 'judgement': judgement,
            'status': 'accepted', 'reason': reason, 'evidence': ['Title and abstract'], 'proposed_by': None,
            'decided_by': PERSON, 'checked_by': None}


def flowing(path):
    path.mkdir()
    completed(path)
    with CandidateIndex(path) as index:
        index.add_page([work(f'W{n}') for n in range(1, 11)], 'q1', 1)
        index.add_page([work('W1'), work('W2')], 'q2', 1)
    (path / 'openalex-requests.json').write_text(json.dumps([
        dict(query_id='q1', round=1, status=200, matched=15, retrieved=10, requested_at='2026-12-01T09:00:00+00:00'),
        dict(query_id='q2', round=1, status=200, matched=5, retrieved=2, requested_at='2026-12-01T09:05:00+00:00')]))
    decisions = [selection_decision(f'W{n}', 'exclude', decided_by='software_only') for n in (4, 5)]
    decisions += [selection_decision(f'W{n}', 'include') for n in (7, 8)]
    (path / 'selection.json').write_text(json.dumps({'decisions': decisions}))
    (path / '.run-reservation').touch()
    coverage_export.export_bundle(path)
    research_bundle.seal(path)


def cli_reads(monkeypatch, dispatch):
    httpx_client = httpx.Client
    monkeypatch.setattr(command_client.httpx, 'Client',
                        lambda **kwargs: httpx_client(transport=httpx.MockTransport(dispatch), **kwargs))


def anchors(page):
    return set(re.findall(r' id="([^"]+)"', page)), set(re.findall(r' href="#([^"]+)"', page))


def cited(report):
    return {e for item in report['items'] for element in item['elements'] for p in element['passages'] for e in p['evidence']}


def test_the_saved_review_is_read_through_every_interface_and_its_citations_resolve_before_and_after_an_amendment(
        tmp_path, monkeypatch, capsys, review_client):
    client, registry, _, dispatch = review_client
    workspace, key, last, before = saved(tmp_path, client, registry)
    catalog = mcp_server.tool_catalog(api_contract.document())
    read = {}
    for tool, path in [('canary_prisma_checklist', 'prisma/checklist'), ('canary_methods_appendix', 'prisma/methods'),
                       ('canary_review_assessments', 'assessments'), ('canary_review_certainty', 'certainty'),
                       ('canary_review_missing_results', 'missing-results'), ('canary_syntheses', 'syntheses'),
                       ('canary_research', 'research')]:
        response = client.get(f'/api/runs/{key}/{path}')
        assert response.status_code == 200, (path, response.json())
        assert catalog[tool]['path'] == '/api/runs/{key}/' + path
        jsonschema.validate(response.json(), catalog[tool]['tool'].outputSchema)
        read[path] = response.json()
    cli_reads(monkeypatch, dispatch)
    assert cli.main(['checklist', key]) == 0
    assert json.loads(capsys.readouterr().out) == read['prisma/checklist']

    checklist = read['prisma/checklist']
    links = checklist['links']
    assert links['edition'] == checklist['edition'] == last
    assert links['unresolved'] == [] and links['unchecked'] == [] and links['checked'] == links['resolved'] > 100
    page = client.get(f'/api/runs/{key}/prisma/report')
    assert page.status_code == 200 and page.text.startswith('<!doctype html>')
    ids, targets = anchors(page.text)
    assert targets and targets <= ids
    assert f'{links["resolved"]} of {links["checked"]} citations resolve against edition {last}.' in page.text

    first = next(s for s in read['assessments']['studies'] if s['study_id'] == 'S3')['assessments'][0]['current'][0]['entry_id']
    assert first in cited(checklist)
    corrected = copy.deepcopy(authors(workspace, 'Sirvan'))
    corrected['reason'] = 'Corrected after rereading Supplementary Table S2.'
    amended = post(client, key, 'amend-sirvan', last, corrected, replaces=first)
    after = client.get(f'/api/runs/{key}/prisma/checklist').json()
    assert after['edition'] == after['links']['edition'] == amended != last
    assert after['links']['unresolved'] == [] and after['links']['checked'] == after['links']['resolved']
    assert amended in cited(after) and first not in cited(after)
    ids, targets = anchors(client.get(f'/api/runs/{key}/prisma/report').text)
    assert targets <= ids

    earlier = client.get(f'/api/runs/{key}/review-decisions', params={'last_entry': last}).json()
    assert earlier['last_entry'] == last and amended not in {e['id'] for e in earlier['entries']}
    view = dashboard.research_bundle(workspace)
    appendix = methods.with_history(copy.deepcopy(read['prisma/methods']), earlier['entries'])
    replay = prisma.report(view, dict(entries=earlier['entries'], last_entry=last), appendix)
    assert replay['links']['edition'] == last and replay['links']['unresolved'] == [] and first in cited(replay)
    broken = copy.deepcopy(replay)
    damaged_element = broken['items'][0]['elements'][0]
    damaged_element['passages'] = [*damaged_element['passages'],
                                   dict(text='Damaged', supplier='run', evidence=['/answer/absent', '/methods/absent', 'no-such-passage'])]
    assert [(link['item'], link['kind'], link['evidence']) for link in prisma.links(broken, view, appendix, earlier['entries'])['unresolved']] == [
        ('1', 'saved_review', '/answer/absent'), ('1', 'methods', '/methods/absent'), ('1', 'passage', 'no-such-passage')]
    assert bundle_connectors.resolvent(workspace) == before
    broken_check = prisma.links(broken, view, appendix, earlier['entries'])
    run_dashboard(tmp_path, {'after': after, 'broken': dict(after, links=broken_check)}, f'''
const shown=checklistHtml(graph.after,"review");
assert.match(shown,/<h2>Citations<\\/h2>/);
assert.match(shown,/{after['links']['resolved']} of {after['links']['checked']} citations resolve against <a href="[^"]+last_entry={amended}">edition {amended[:12]}<\\/a>/);
assert.match(shown,/data-links-unresolved="0"/);
const damaged=checklistHtml(graph.broken,"review");
assert.match(damaged,/3 citations do not resolve/);
assert.match(damaged,/Source passage · <code>no-such-passage<\\/code>/);
''')


def test_each_assessment_traces_to_its_method_source_and_decision_and_a_finding_to_its_studies(tmp_path, review_client):
    client, registry, _, _ = review_client
    workspace, key, last, _ = saved(tmp_path, client, registry)
    proposal = copy.deepcopy(authors(workspace, 'Islek'))
    proposal.update(status='proposed', proposed_by=SOFTWARE, decided_by=None, reason='Fixture proposal; no model produced it.')
    last = post(client, key, 'proposal', last, proposal)
    recorded = {e['id']: e for e in client.get(f'/api/runs/{key}/review-decisions').json()['entries']}

    def traced(entry, method):
        assert entry['entry_id'] in recorded and entry['subject_id'] == recorded[entry['entry_id']]['decision']['subject_id']
        assert entry['decided_by']['kind'] == 'person' and entry['counts_as_review_assessment'] is True
        assert entry['method']['name'] == method and entry['decision_evidence'] == recorded[entry['entry_id']]['decision']['evidence']

    bias = client.get(f'/api/runs/{key}/assessments').json()
    assert bias['counts'] == {'studies': 6, 'assessed': 6, 'proposals_not_checked': 1, 'disputed': 0}
    for study in bias['studies']:
        [assessment] = study['assessments']
        [entry] = assessment['current']
        traced(entry, 'RoB 2')
        for domain in entry['domains']:
            assert domain['evidence'] and all(e['document'].startswith('Romyasamit et al. 2026') for e in domain['evidence'])
    islek = next(s for s in bias['studies'] if s['study_id'] == 'S1')
    assert islek['canary_reading'] == 'unavailable' and islek['assessments'][0]['proposals'][0]['standing'] == 'proposed, not checked'

    gaps = {s['synthesis_id']: s for s in client.get(f'/api/runs/{key}/missing-results').json()['syntheses']}
    rated = {s['synthesis_id']: s for s in client.get(f'/api/runs/{key}/certainty').json()['syntheses']}
    syntheses = {s['id']: s for s in client.get(f'/api/runs/{key}/syntheses').json()['syntheses']}
    studies = client.get(f'/api/runs/{key}/studies').json()
    results = {r['id']: r for r in studies['results']}
    assert set(gaps) == set(rated) == set(syntheses) == set(fixture.SYNTHESES)
    for synthesis_id, synthesis in syntheses.items():
        [gap] = gaps[synthesis_id]['missing_results']['current']
        traced(gap, 'GRADE publication-bias domain')
        assert gap['evidence'] and gap['evidence'][0]['document'].startswith('Romyasamit et al. 2026')
        [rating] = rated[synthesis_id]['certainty']['current']
        traced(rating, 'GRADE')
        assert rating['study_ids'] == synthesis['study_ids'] == gaps[synthesis_id]['study_ids']
        assert {results[r]['study_id'] for r in synthesis['study_result_ids']} == set(synthesis['study_ids'])
        assert all(results[r]['outcome']['name'] == synthesis['outcome'] for r in synthesis['study_result_ids'])
    claim = next(c for c in client.get(f'/api/runs/{key}/research').json()['research']['answer']['claims'] if c['id'] == 'C2')
    itt = rated['itt_eradication']
    assert itt['claim_ids'] == syntheses['itt_eradication']['claim_ids'] == [claim['id']]
    assert itt['certainty']['current'][0]['rating']['level']['value'] == 'low'
    assert {issue['kind'] for issue in studies['issues'] if issue.get('study_id') in ('S1', 'S2')} >= {'missing_study_report'}


def test_decisions_survive_compaction_and_amendment_with_the_flow_rebuilt_offline_and_the_contribution_unchanged(
        tmp_path, review_client):
    client, registry, _, _ = review_client
    workspace = tmp_path / 'review'
    flowing(workspace)
    key = runs.adopt_bundle(workspace, 'Saved review', '', registry)['key']
    route = f'/api/runs/{key}/review-decisions'
    sealed = client.get(f'/api/runs/{key}/exports/resolvent')
    assert sealed.status_code == 200
    first = client.post(route, json={'request_id': 'w1', 'expected_last_entry': 'initial',
                                     'decision': screened('W1', 'exclude')}).json()['last_entry']
    second = client.post(route, json={'request_id': 'w2', 'expected_last_entry': first,
                                      'decision': screened('W2', 'exclude')}).json()['last_entry']
    screening = client.get(f'/api/runs/{key}/prisma/methods').json()['flow']['screening']
    assert screening['excluded_by'] == {'person': 2, 'software': 2}
    original = client.get(route).json()
    evidence = client.get(f'/api/runs/{key}/research').json()['research']['answer']['evidence']

    compact_bundle.retain(workspace)
    assert compact_bundle.exists(workspace)
    contribution = client.get(f'/api/runs/{key}/exports/resolvent')
    assert all(json.loads(contribution.content)[field] == json.loads(sealed.content)[field] for field in ('sources', 'claims', 'evidence'))
    amended = client.post(route, json={'request_id': 'w1-amended', 'expected_last_entry': second, 'replaces': first,
                                       'decision': screened('W1', 'include', 'Rereading the abstract: it reports sprint times.')})
    assert amended.status_code == 200, amended.json()
    current = client.get(route).json()
    kept = client.get(route, params={'last_entry': second}).json()
    assert (kept['last_entry'], kept['entries']) == (original['last_entry'], original['entries']) and kept['base_sha256']
    assert current['entries'][:2] == original['entries'] and current['entries'][-1]['replaces'] == first
    assert client.get(f'/api/runs/{key}/research').json()['research']['answer']['evidence'] == evidence
    flow = client.get(f'/api/runs/{key}/prisma/methods').json()['flow']
    assert flow['screening']['excluded_by'] == {'person': 1, 'software': 2}

    with zipfile.ZipFile(io.BytesIO(client.get(f'/api/runs/{key}/bundle/archive').content)) as archive:
        downloaded = json.loads(archive.read('review-decisions.json'))
        appendix = json.loads(archive.read('methods-appendix.json'))
    assert downloaded == current
    assert methods.with_history(appendix, downloaded['entries'])['flow'] == flow
    assert methods.with_history(appendix, original['entries'])['flow']['screening'] == screening
    assert client.get(f'/api/runs/{key}/exports/resolvent').content == contribution.content


def test_cancelled_and_older_runs_report_the_evidence_they_have(tmp_path, review_client):
    client, registry, _, _ = review_client
    cancelled = tmp_path / 'cancelled'
    cancelled.mkdir()
    research_bundle.initialize(cancelled, research_spec.compile_research(DECLARATION))
    seed(cancelled)
    research_bundle.write_json(cancelled / 'run.json', {'kind': 'question', 'question': 'Synthetic fixture question?',
                                                        'status': 'cancelled', 'answered': False})
    (cancelled / '.run-reservation').touch()
    coverage_export.export_bundle(cancelled)
    research_bundle.seal(cancelled)
    older = tmp_path / 'older'
    older.mkdir()
    completed(older)
    (older / '.run-reservation').touch()
    coverage_export.export_bundle(older)
    research_bundle.seal(older)
    compact_bundle.retain(older)
    (older / review_history.NAME).unlink()
    for path, label in [(cancelled, 'Cancelled'), (older, 'Older')]:
        key = runs.adopt_bundle(path, label, '', registry)['key']
        research = client.get(f'/api/runs/{key}/research')
        assert research.status_code == 200
        assert [e['id'] for e in research.json()['research']['answer']['evidence']] == ['E1']
        assert research.json()['research']['run']['status'] == ('cancelled' if path == cancelled else 'answered')
        appendix = client.get(f'/api/runs/{key}/prisma/methods')
        assert appendix.status_code == 200, appendix.json()
        if path == older:
            assert appendix.json()['sections'][0]['entries'][0]['label'] == 'Older bundle'
        checklist = client.get(f'/api/runs/{key}/prisma/checklist')
        assert checklist.status_code == 200 and checklist.json()['links']['unresolved'] == []


def test_one_outcome_definition_runs_from_the_protocol_through_the_study_table_to_the_imported_analysis():
    [outcome] = VERSIONS[-1]['outcomes']
    row = result()
    assert row['outcome'] == {'id': outcome['id'], 'protocol_version': VERSIONS[-1]['sha256']}
    assert result_kinds([row]) == []
    imported = analysis()
    assert (imported['outcome'], imported['unit'], imported['time_point'], imported['effect_measure'].lower()) == (
        outcome['name'], outcome['unit'], outcome['time_point'], outcome['effect_measure'])
    assert checked(imported)['inputs_match']['mismatches'] == []
    changed = checked(analysis(time_point='6 months'))
    assert changed['inputs_match']['status'] == 'mismatched'
    assert {(m['field'], m['imported']) for m in changed['inputs_match']['mismatches']} == {('time_point', '6 months')}


def test_an_interrupted_query_and_unfinished_screening_are_reported_and_a_completed_run_earns_the_title(tmp_path):
    complete, _ = drafted(*recorded_work(tmp_path / 'complete', range(1, 5)))
    assert complete['title']['systematic'] is True and complete['title']['unfinished'] == []
    assert complete['title']['text'].endswith(': a systematic review')
    interrupted, _ = drafted(*recorded_work(tmp_path / 'interrupted', range(1, 5), pages=2, complete=False))
    assert interrupted['title']['systematic'] is False
    assert interrupted['title']['unfinished'] == ['Search q1 on OpenAlex is unfinished: it stopped after 2 pages.']
    assert 'Search q1 on OpenAlex is unfinished' in prisma.html(interrupted)
    waiting, _ = drafted(*recorded_work(tmp_path / 'waiting', [1, 2, 3]))
    assert waiting['title']['systematic'] is False
    assert waiting['title']['unfinished'] == ['Screening is unfinished: 1 retrieved record awaits a decision.']


def test_the_published_evaluation_compares_both_selection_modes_on_the_same_records_under_a_rule_set_in_advance(
        tmp_path, monkeypatch, capsys, review_client):
    client, _, _, dispatch = review_client
    listed = client.get('/api/evaluations').json()['evaluations']
    summary = next(e for e in listed if e['id'] == EVALUATION)
    result = client.get(f'/api/evaluations/{EVALUATION}').json()
    jsonschema.validate(result, api_contract.schemas()['Evaluation'])
    assert result['freeze']['frozen_at'] < result['recorded_at'] and result['scope']['purpose'] == 'reported'
    assert result['canary_version'] == '0.11.0'
    assert {k: result['configuration'][k] for k in ('tool', 'version', 'model', 'effort')} == {
        'tool': 'Codex CLI', 'version': 'codex-cli 0.164.0', 'model': 'gpt-6.1-sol', 'effort': 'xhigh'}
    assert all(result['configuration'][k] for k in ('prompt_template_sha256', 'engine_sha256', 'dependency_lock_sha256'))
    assert result['scope']['reviews'] == ['Theobald_2021'] and result['scope']['modes'] == ['coverage-guided', 'screen-all']
    comparison = result['comparisons']['Theobald_2021']
    assert comparison['status'] == 'scored' and comparison['denominator'].startswith('11 studies')
    assert comparison['conclusion']['rule'] and comparison['conclusion']['verdict'].startswith('No real difference')
    for score in result['screening']:
        assert score['retrieval']['rate']['total'] == 35 and 'excluded' in score['screening'] and 'unscreened' in score['screening']
    assert {u['kind'] for u in result['unresolved']} >= {'unscreened', 'ambiguous_match', 'unmatched_result'}
    assert result['extraction']['results']['denominator'].startswith('101 reference results')
    assert set(result['extraction']['unevaluated']) == {'unit', 'time_point', 'standard_deviation'}
    single = 'The comparison of selection modes covers one review, Theobald_2021.'
    assert single not in result['limits'] and result['shown_limits'] == [*result['limits'], single]
    assert summary['shown_limits'] == result['shown_limits'] and summary['canary_version'] == '0.11.0'
    assert evaluation_results.shown_limits(result) == result['shown_limits']
    line, cited = methods.cite(result['configuration'])
    assert cited['id'] == EVALUATION and f'Evaluated in {EVALUATION}' in line and line.endswith(single)
    run_dashboard(tmp_path, result, r'''
const shown=evaluationHtml(graph);
assert.match(shown,/<dt>Canary revision of each run<\/dt><dd>Not recorded<\/dd>/);
assert.match(shown,/<dt>Canary revision that scored the runs<\/dt><dd>Not recorded<\/dd>/);
assert.match(shown,/<li>The comparison of selection modes covers one review, Theobald_2021\.<\/li>/);
const later=evaluationHtml({...graph,run_revisions:[{kind:"screening",review:"Theobald_2021",mode:"screen-all",revision:{commit:"0123456789abcdef",modified:false}}],
  scorer_revision:{commit:"fedcba9876543210",modified:true}});
assert.match(later,/<p>Theobald_2021 · screen-all · <code title="0123456789abcdef">0123456789ab<\/code><\/p>/);
assert.match(later,/<code title="fedcba9876543210">fedcba987654<\/code> · with uncommitted changes/);
''')
    cli_reads(monkeypatch, dispatch)
    assert cli.main(['evaluations', EVALUATION]) == 0
    assert json.loads(capsys.readouterr().out)['shown_limits'][-1] == single


def test_the_dated_pilot_checklist_answers_every_item_and_its_citations_resolved():
    root = Path(__file__).resolve().parents[1]
    pilot = json.loads((root / 'validation' / 'prisma-pilot-20261206.json').read_text(encoding='utf-8'))
    catalogue = prisma.catalogue()
    assert pilot['date'] == '2026-12-06' and pilot['checklist_version'] == catalogue['version']
    assert [(i['id'], i['title']) for i in pilot['items']] == [(i['id'], i['title']) for i in catalogue['items']]
    assert {i['status'] for i in pilot['items']} <= {'complete', 'partial', 'missing', 'inapplicable'}
    assert all(i['missing_elements'] or i['status'] in ('complete', 'inapplicable') for i in pilot['items'])
    assert pilot['citations'] == {'checked': 140, 'resolved': 140, 'unresolved': 0, 'unchecked': 0}
    guide = (root / 'docs' / 'PRISMA_PILOT.md').read_text(encoding='utf-8')
    for target in ('../validation/prisma-pilot-20261206.json', '../tests/test_whole_review.py', '../tests/romyasamit_review.py',
                   f'../src/canary/evaluations/results/{EVALUATION}.json', '../validation/optional-sources-20261102.json',
                   '../validation/optional-sources-epo-20261102.json'):
        assert f']({target})' in guide and (root / 'docs' / target).resolve().is_file()
    counts = {s: sum(i['status'] == s for i in pilot['items']) for s in ('complete', 'partial', 'missing')}
    assert f"{counts['complete']} complete, {counts['partial']} partial and {counts['missing']} missing" in guide


def configured(path, model):
    tested = next(r for r in evaluation_results.published() if r['id'] == EVALUATION)['configuration']
    path.mkdir()
    completed(path)
    report = json.loads((path / 'compile-report.json').read_text())
    report['engine']['sources']['coverage_protocol.py'] = tested['prompt_template_sha256']
    (path / 'compile-report.json').write_text(json.dumps(report))
    (path / 'research-receipt.json').write_text(json.dumps({'cli_version': tested['version'], 'model': model,
                                                            'reasoning_effort': tested['effort'], 'exit_code': 0}))
    (path / 'research-prompt.txt').write_text('Synthetic fixture question?')
    (path / '.run-reservation').touch()
    coverage_export.export_bundle(path)
    research_bundle.seal(path)
    return tested


def appendix_entries(client, key):
    response = client.get(f'/api/runs/{key}/prisma/methods')
    assert response.status_code == 200, response.json()
    return [e for s in response.json()['sections'] for e in s['entries']]


def test_the_methods_appendix_cites_the_evaluation_only_for_the_configuration_it_tested(tmp_path, review_client):
    client, registry, _, _ = review_client
    single = 'The comparison of selection modes covers one review, Theobald_2021.'
    tested = configured(tmp_path / 'tested', 'gpt-6.1-sol')
    configured(tmp_path / 'untested', 'gpt-6-astra')
    _, review, _, _ = saved(tmp_path, client, registry)
    keys = {name: runs.adopt_bundle(tmp_path / name, name, '', registry)['key'] for name in ('tested', 'untested')}

    [cited] = [e for e in appendix_entries(client, keys['tested']) if e['evaluation']]
    assert tested['model'] == 'gpt-6.1-sol' and cited['evaluation'] == EVALUATION
    assert cited['url'].endswith(f'/src/canary/evaluations/results/{EVALUATION}.json')
    assert f'Evaluated in {EVALUATION} on held-out reviews' in cited['text'] and single in cited['text']

    untested = appendix_entries(client, keys['untested'])
    assert not any(e['evaluation'] or e['url'] for e in untested)
    [stated] = [e for e in untested if 'evaluated' in e['text']]
    assert stated['text'].endswith(f'This configuration has not been evaluated. {EVALUATION} tested a different model.')
    assert 'Evaluated in' not in stated['text']

    adopted = appendix_entries(client, review)
    assert not any(e['evaluation'] for e in adopted)
    assert not any(EVALUATION in e['text'] or 'evaluated' in e['text'] for e in adopted)
