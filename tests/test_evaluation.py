import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from canary import evaluation
from canary.research_bundle import file_hash

LABELS = ('openalex_id,doi,pmid,lens_id,label_included,label_abstract_included\n'
          'https://openalex.org/w11,https://doi.org/10.1/in,,,1,1\n'
          'https://openalex.org/w12,,,,0,1\n'
          'https://openalex.org/w13,https://doi.org/10.1/out,,,0,0\n')
TEST_SPLIT = ['Abgaz_2023', 'Attai_2022', 'Boersma-van_Dam_2024', 'Bos_2018', 'Bosch_2021', 'Chakraborty_2023',
              'Chueca_2023', 'Donners_2021', 'Eggmann_2023', 'Hall_2011', 'Harms_2024', 'Kerschbaumer_2024b',
              'Lewowski_2021', 'Menon_2022', 'Moran_2020', 'Parodis_2023b', 'Roberts_2021', 'Seghers_2022',
              'Theobald_2021', 'Toffalini_2021', 'Tumkaya_2018', 'Walker_2018', 'van_der_Waal_2022']
NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def pinned(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return {'path': name, 'sha256': file_hash(path), 'bytes': path.stat().st_size}


@pytest.fixture
def reference(tmp_path, monkeypatch):
    synergy, yun = tmp_path / 'refs' / 'synergy', tmp_path / 'refs' / 'yun'
    reviews = [{'key': key, 'role': role, 'title': key, 'review_doi': f'10.9/{key}', 'files': [pinned(synergy, f'{key}/labels.csv', LABELS + f'https://openalex.org/w9{n},,,,0,0\n')]}
               for n, (key, role) in enumerate((('Dev_2020', 'development'), ('Held_2021', 'held_out'), ('Spare_2022', 'held_out')))]
    rows = [{'pmcid': 501, 'split': 'TEST'}, {'pmcid': 502, 'split': 'DEV'}]
    manifests = {'synergy-plus': {'id': 'synergy-plus', 'version': '3.0', 'reviews': reviews},
                 'yun-2024-rct-extraction': {'id': 'yun-2024-rct-extraction', 'version': '1bc768d',
                                             'files': [pinned(yun, 'evaluation/data/annotated_rct_dataset.json', json.dumps(rows))]}}
    monkeypatch.setattr(evaluation, 'references', lambda: manifests)
    monkeypatch.setattr(evaluation, 'data_root', lambda: tmp_path / 'data')
    return {'synergy-plus': synergy, 'yun-2024-rct-extraction': yun}


def test_the_shipped_references_are_pinned_and_hold_out_only_test_split_reviews():
    shipped = evaluation.references()
    synergy, yun = shipped['synergy-plus'], shipped['yun-2024-rct-extraction']
    assert synergy['source']['commit'] == 'd6c46f32bd0e325a64eafa9da6dd3bdb9db5579f' and synergy['version'] == '3.0'
    assert yun['source']['commit'] == '1bc768d4d098c727c9866eeff909297c38a3e84c'
    roles = {r['key']: r['role'] for r in synergy['reviews']}
    assert roles == {'Hanlon_2022': 'development', 'Abgaz_2023': 'held_out', 'Theobald_2021': 'held_out',
                     'Toffalini_2021': 'held_out', 'Tumkaya_2018': 'held_out'}
    assert all((key in TEST_SPLIT) == (role == 'held_out') for key, role in roles.items())
    assert all(r['abstract_labels'] == r['records'] and r['search_end_source'] for r in synergy['reviews'])
    assert {r['key']: r['search_end_date'] for r in synergy['reviews']} == {
        'Hanlon_2022': '2021-04-08', 'Abgaz_2023': '2021-10-28', 'Theobald_2021': '2021-01', 'Toffalini_2021': '2020-06',
        'Tumkaya_2018': '2017-04-08'}
    files = [f for m in shipped.values() for f in evaluation.reference_files(m)]
    assert len(files) == 18 and all(len(f['sha256']) == 64 and f['bytes'] > 0 for f in files)
    assert set(yun['fields']['unevaluated']) == {'unit', 'time_point'}
    assert [(r['key'], r['included'], r['stated_included']) for r in synergy['reviews'] if r['included'] != r['stated_included']] == [
        ('Abgaz_2023', 33, 34)]
    assert {r['key']: r['review_published'] for r in synergy['reviews']}['Tumkaya_2018'] == '2018-08-02'
    assert yun['answers_public_since'] == '2024-03-18' and yun['source']['pinned_commit_date'] == '2024-09-04'


def _labels(node: object) -> list[dict]:
    if isinstance(node, dict):
        found = [node] if set(node) == {'text', 'value'} else []
        return found + [x for v in node.values() for x in _labels(v)]
    if isinstance(node, list):
        return [x for v in node for x in _labels(v)]
    return []


def _shape(node: object) -> object:
    if isinstance(node, dict):
        return {k: _shape(v) for k, v in node.items() if k != 'reasons'}
    if isinstance(node, list):
        return [_shape(v) for v in node]
    return type(node).__name__


def test_the_shipped_assessment_reference_is_pinned_complete_and_consistent():
    manifest = evaluation.references()['romyasamit-2026-assessments']
    assert manifest['source']['licence'] == 'CC-BY-4.0' and manifest['answers_public_since'] == '2026-08-25'
    assert manifest['attribution']['changes'] == 'transcribed; values unchanged'
    assert manifest['transcription']['agreed'] == 304 and len(manifest['transcription']['disagreements']) == 8
    assert all(f['url'].startswith('https://') and '/' not in f['path'] for f in manifest['files'])
    assert len(manifest['known_source_issues']) == 4
    labels = evaluation.shipped_labels(manifest)
    studies = [s['key'] for s in labels['studies']]
    assert studies == ['Islek', 'Shafaghi', 'Sirvan', 'Tolone', 'Ustundag', 'Wang']
    assert all(s['openalex'].startswith('W') for s in labels['studies'])
    answers = {'Y', 'PY', 'PN', 'N', 'NI', 'NA', 'Y/PY', 'N/PN', 'Y/NI'}
    judgements = {'Low', 'Some concerns', 'High'}
    overall, given = {}, []
    for assessment in labels['bias']['assessments']:
        assert [d['domain'] for d in assessment['domains']] == ['D1', 'D2', 'D3', 'D4', 'D5']
        assert all(q['answer']['text'] in answers and q['evidence']['row'] == q['question']
                   for d in assessment['domains'] for q in d['signalling'])
        for judgement in assessment['domains'] + [assessment['overall']]:
            assert judgement['judgement']['text'] in judgements and judgement['evidence']['page'] in (2, 3)
            assert judgement['reason_given'] == bool(judgement['reasons'])
            assert all(r['source'] == 'review' and r['location'].startswith('Article, Section 3.3')
                       for r in judgement['reasons'])
            if judgement['reason_given']:
                given.append((assessment['study'], judgement.get('domain', 'overall')))
        overall[assessment['study']] = assessment['overall']['judgement']['text']
    assert overall == {'Islek': 'Some concerns', 'Shafaghi': 'High', 'Sirvan': 'Some concerns',
                       'Tolone': 'Some concerns', 'Ustundag': 'Some concerns', 'Wang': 'Some concerns'}
    assert given == [('Islek', 'D3'), ('Shafaghi', 'D3'), ('Shafaghi', 'overall'), ('Ustundag', 'D3'), ('Wang', 'D2')]
    certainty = {c['synthesis']: c for c in labels['certainty']}
    for synthesis in labels['syntheses']:
        rows = synthesis.get('study_results')
        if rows:
            events = [sum(r[arm]['events'] for r in rows) for arm in ('intervention', 'control')]
            totals = [sum(r[arm]['total'] for r in rows) for arm in ('intervention', 'control')]
            assert certainty[synthesis['key']]['events'] == {'intervention': f'{events[0]}/{totals[0]}',
                                                              'control': f'{events[1]}/{totals[1]}'}
            assert synthesis['lower'] < synthesis['estimate'] < synthesis['upper']
    assert all(m['judgement']['value'] == 'not_downgraded' and len(m['reasons']) == 3
               for m in labels['missing_results'])
    assert certainty['itt_eradication']['certainty'] == {'text': '⨁⨁◯◯ Low', 'value': 'low'}
    assert certainty['nausea_vomiting']['certainty'] == {'text': '⨁◯◯◯ Very Low', 'value': 'very_low'}
    assert certainty['diarrhea']['domains']['inconsistency'] == {'text': 'Not Serious', 'value': 'not_serious'}
    assert {s['key']: s['model']['text'] for s in labels['syntheses'] if 'model' in s}['overall_adverse_events'] == \
        'Fixed-effects Mantel–Haenszel model'
    assert all(label['value'] == evaluation.normalised_label(label['text']) for label in _labels(labels))


def test_normalised_labels_keep_only_the_words_in_lower_case():
    assert evaluation.normalised_label('⨁◯◯◯ Very Low') == 'very_low'
    assert evaluation.normalised_label('Not Serious') == evaluation.normalised_label('Not serious') == 'not_serious'
    assert evaluation.normalised_label('Y/PY') == 'y_py'


def test_the_synthetic_assessment_has_the_shipped_shape_and_a_study_passage():
    shipped = evaluation.shipped_labels(evaluation.references()['romyasamit-2026-assessments'])
    fixture = json.loads((Path(__file__).parent / 'fixtures/synthetic-assessment.json').read_text(encoding='utf-8'))
    assessment = fixture['assessment']
    assert fixture['synthetic'] is True
    assert _shape(assessment) == _shape(dict(shipped['bias']['assessments'][0], study='Synthetic'))
    sources = [r['source'] for r in assessment['domains'][0]['reasons']]
    assert assessment['domains'][0]['reason_given'] and sources == ['study', 'review']
    assert all(r['text'] and r['location'] for r in assessment['domains'][0]['reasons'])
    assert all(label['value'] == evaluation.normalised_label(label['text']) for label in _labels(assessment))


def test_shipped_labels_that_differ_from_their_pin_are_refused():
    manifest = evaluation.references()['romyasamit-2026-assessments']
    altered = dict(manifest, labels=dict(manifest['labels'], sha256='0' * 64))
    with pytest.raises(ValueError, match='do not match their pinned hash'):
        evaluation.shipped_labels(altered)


def test_a_freeze_is_written_once_and_refuses_reviews_outside_its_purpose(tmp_path, reference):
    record = evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], reference, now=NOW,
                               search_end_dates={'Held_2021': {'date': '2020-06-30', 'source': 'Review methods, p. 3'}})
    assert record['reviews'] == [{'key': 'Held_2021', 'role': 'held_out', 'title': 'Held_2021', 'review_doi': '10.9/Held_2021',
                                  'search_end_date': '2020-06-30', 'search_end_source': 'Review methods, p. 3', 'search_end_note': None}]
    assert record['extraction_split'] == 'TEST' and record['rules'] == evaluation.RULES and record['conclusion_rule'] == evaluation.CONCLUSION_RULE
    assert evaluation.read_freeze(tmp_path / 'eval') == record
    with pytest.raises(FileExistsError):
        evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], reference, now=NOW)
    with pytest.raises(ValueError, match='Dev_2020 cannot be used for a reported evaluation'):
        evaluation.freeze(tmp_path / 'other', 'reported', ['Dev_2020'], reference)
    with pytest.raises(ValueError, match='Held_2021 cannot be used for a development evaluation'):
        evaluation.freeze(tmp_path / 'other', 'development', ['Held_2021'], reference)
    with pytest.raises(ValueError, match='Unknown or no reviews: Nope'):
        evaluation.freeze(tmp_path / 'other', 'reported', ['Nope'], reference)
    with pytest.raises(ValueError, match='needs the source'):
        evaluation.freeze(tmp_path / 'other', 'reported', ['Held_2021'], reference, search_end_dates={'Held_2021': {'date': '2020-06-30'}})
    month = evaluation.freeze(tmp_path / 'month', 'reported', ['Held_2021'], reference,
                              search_end_dates={'Held_2021': {'date': '2020-06', 'source': 'Methods', 'note': 'Month only.'}})
    assert (month['reviews'][0]['search_end_date'], month['reviews'][0]['search_end_note']) == ('2020-06', 'Month only.')
    with pytest.raises(ValueError, match='ISO date'):
        evaluation.freeze(tmp_path / 'other', 'reported', ['Held_2021'], reference,
                          search_end_dates={'Held_2021': {'date': 'June 2020', 'source': 'Methods'}})
    assert not (tmp_path / 'other' / evaluation.FREEZE).exists()


def test_a_freeze_needs_the_pinned_files_of_its_reviews_and_detects_later_edits(tmp_path, reference):
    (reference['synergy-plus'] / 'Spare_2022' / 'labels.csv').unlink()
    record = evaluation.freeze(tmp_path / 'dev', 'development', ['Dev_2020'], reference, now=NOW)
    assert record['extraction_split'] == 'DEV' and record['reviews'][0]['search_end_date'] is None
    (reference['synergy-plus'] / 'Held_2021' / 'labels.csv').write_text(LABELS.replace(',1,1', ',0,0'))
    with pytest.raises(ValueError, match='synergy-plus does not match'):
        evaluation.freeze(tmp_path / 'held', 'reported', ['Held_2021'], reference)
    assert [(p['path'], p['problem']) for p in evaluation.verify(evaluation.references()['synergy-plus'], reference['synergy-plus'])] == [
        ('Held_2021/labels.csv', 'changed'), ('Spare_2022/labels.csv', 'missing')]
    saved = json.loads((tmp_path / 'dev' / evaluation.FREEZE).read_text())
    saved['reviews'][0]['search_end_date'] = '2030-01-01'
    (tmp_path / 'dev' / evaluation.FREEZE).write_text(json.dumps(saved))
    with pytest.raises(ValueError, match='changed after it was frozen'):
        evaluation.read_freeze(tmp_path / 'dev')


def test_reference_answers_must_not_reach_the_run(tmp_path, reference):
    record = evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], reference, now=NOW)
    workspace = tmp_path / 'run'
    workspace.mkdir()
    (workspace / 'research.yaml').write_text('question: frailty\nnotes: W13 and w1 and pmc5011 are fine\n')
    (workspace / 'candidates.jsonl').write_text('{"id": "W11", "doi": "10.1/in"}\n')
    shutil.copy(tmp_path / 'eval' / evaluation.FREEZE, workspace / evaluation.FREEZE)
    (workspace / 'manifest.json').write_text(json.dumps(evaluation.references()))
    assert evaluation.isolation(record, reference, workspace) == []
    assert evaluation.answers(record, reference) == {'https://openalex.org/w11', 'https://doi.org/10.1/in',
                                                     'https://openalex.org/w12', 'pmc501'}
    (workspace / 'run-spec.json').write_text('{"seed": ["https://doi.org/10.1/IN", "W12", "PMC501"]}')
    (workspace / 'context').mkdir()
    (workspace / 'context' / 'copy.csv').write_bytes((reference['synergy-plus'] / 'Held_2021' / 'labels.csv').read_bytes())
    (workspace / 'context' / 'notes.txt').write_text('id,Label_Included\nW11,1\n')
    assert evaluation.isolation(record, reference, workspace) == [
        {'kind': 'reference_file_in_run', 'path': 'context/copy.csv', 'reference_path': 'Held_2021/labels.csv'},
        {'kind': 'reference_labels_in_run', 'path': 'context/notes.txt'},
        {'kind': 'answer_in_input', 'path': 'run-spec.json', 'identifiers': ['10.1/in', 'pmc501', 'w12']}]
    other = tmp_path / 'other-run'
    shutil.copytree(reference['synergy-plus'], other / 'refs')
    found = evaluation.isolation(record, {**reference, 'synergy-plus': other / 'refs'}, other)
    assert found[0] == {'kind': 'reference_reachable', 'reference': 'synergy-plus', 'path': str((other / 'refs').resolve())}
    assert {f['kind'] for f in found[1:]} == {'reference_file_in_run'}
    shutil.copytree(reference['yun-2024-rct-extraction'], tmp_path / 'data' / 'yun')
    shared = {**reference, 'yun-2024-rct-extraction': tmp_path / 'data' / 'yun'}
    clean = tmp_path / 'clean-run'
    clean.mkdir()
    assert evaluation.isolation(record, shared, clean) == [
        {'kind': 'reference_reachable', 'reference': 'yun-2024-rct-extraction', 'path': str((tmp_path / 'data' / 'yun').resolve())}]


def test_answers_are_read_only_from_the_files_frozen_with_the_evaluation(tmp_path, reference):
    record = evaluation.freeze(tmp_path / 'eval', 'reported', ['Held_2021'], reference, now=NOW)
    workspace = tmp_path / 'run'
    workspace.mkdir()
    (workspace / 'run-spec.json').write_text('{"seed": "w13"}')
    (reference['synergy-plus'] / 'Held_2021' / 'labels.csv').write_text(LABELS.replace(',0,0', ',1,1'))
    with pytest.raises(ValueError, match='synergy-plus no longer matches the files frozen'):
        evaluation.isolation(record, reference, workspace)
    (reference['synergy-plus'] / 'Spare_2022' / 'labels.csv').write_text('changed')
    (reference['synergy-plus'] / 'Held_2021' / 'labels.csv').write_text(LABELS + 'https://openalex.org/w91,,,,0,0\n')
    assert evaluation.isolation(record, reference, workspace) == []
