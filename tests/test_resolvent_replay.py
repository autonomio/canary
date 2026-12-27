import json
import os
from pathlib import Path

import httpx
import pytest

from scripts import check_resolvent_contribution as checker
from test_verified_exports import finish
from tests import resolvent_replay

from canary import bundle_connectors, coverage_runtime, export_parts, sealed_envelopes

CHECKOUT = os.environ.get(resolvent_replay.CHECKOUT)
needs_checkout = pytest.mark.skipif(not CHECKOUT, reason='no Resolvent checkout at the pinned revision')


def stated_run(workspace, monkeypatch, statement, value):
    """A sealed run whose one claim states `statement` and whose study result records `value` as its estimate."""
    write = coverage_runtime.write

    def recorded(path, raw):
        if Path(path).name == 'investigation.json' and raw.get('study_results'):
            raw['claims'][0].update(text=statement, assertion={'relation': 'comparative', 'value_type': 'quantitative',
                                                               'direction': None, 'present': None})
            raw['study_results'][0]['fields']['value']['text'] = value
        return write(path, raw)
    monkeypatch.setattr(coverage_runtime, 'write', recorded)
    workspace.mkdir()
    finish(workspace, text=f'Synthetic fixture observation. {statement} This is not research evidence.')
    sealed_envelopes.attach(workspace)
    return bundle_connectors.resolvent(workspace)


FORMS = [('Eradication was 1.22 times as likely with the synbiotic.', '1.22'),
         ('Eradication differed with the synbiotic (P = .046).', '0.046'),
         ('Eradication differed with the synbiotic (P = .107).', '0.107'),
         ('Blood loss was 995.20 mL with the synbiotic.', '995.2'),
         ('Blood loss was 1,234 mL with the synbiotic.', '1234'),
         ('The score changed by −1.5 points with the synbiotic.', '-1.5'),
         ('Counts reached 5 × 10^9 with the synbiotic.', '5000000000')]


@pytest.mark.parametrize('statement, value', FORMS)
def test_a_sealed_edition_whose_claim_writes_its_value_in_any_form_keeps_each_span_on_its_words(tmp_path, monkeypatch,
                                                                                               statement, value):
    claim = stated_run(tmp_path / 'run', monkeypatch, statement, value)['claims'][0]
    found = claim['envelope']['assertion']['value'].get('number', {})
    assert found.get('decimal', value) == value and 'state' not in found
    span = found.get('span')
    assert span is None or claim['statement'][span['start']:span['end']] == span['text']


@pytest.mark.parametrize('statement, value, text', [(*FORMS[1], '.046'), (*FORMS[2], '.107'), (*FORMS[3], '995.20')])
def test_a_leading_point_or_trailing_zeros_keep_their_span_under_1_6(tmp_path, monkeypatch, statement, value, text):
    sent = stated_run(tmp_path / 'run', monkeypatch, statement, value)
    claim = sent['claims'][0]
    start = statement.index(text)
    assert sent['schema_version'] == '1.6'
    assert claim['envelope']['assertion']['value']['number'] == {
        'decimal': value, 'span': {'start': start, 'end': start + len(text), 'text': text}}


@needs_checkout
@pytest.mark.parametrize('statement, value', FORMS)
def test_resolvent_admits_a_sealed_edition_whose_claim_writes_its_value_in_any_form(tmp_path, monkeypatch, statement, value):
    path = tmp_path / 'edition.json'
    path.write_text(json.dumps(stated_run(tmp_path / 'run', monkeypatch, statement, value)))
    assert checker.check([path], Path(CHECKOUT)) == {str(path): None}


@needs_checkout
@pytest.mark.resolvent_refuses
def test_the_checker_refuses_a_span_resolvent_does_not_read_as_its_value(tmp_path, monkeypatch):
    sent = stated_run(tmp_path / 'run', monkeypatch, FORMS[1][0], '0.046')
    number = sent['claims'][0]['envelope']['assertion']['value']['number']
    start = sent['claims'][0]['statement'].index('.046')
    number.update(decimal='0.46', span={'start': start, 'end': start + 4, 'text': '.046'})
    path = tmp_path / 'edition.json'
    path.write_text(json.dumps(sent))
    [error] = checker.check([path], Path(CHECKOUT)).values()
    assert "span '.046' does not write 0.46" in error


@needs_checkout
def test_a_relative_path_is_read_from_the_callers_directory_not_the_checkout(tmp_path, monkeypatch):
    sent = stated_run(tmp_path / 'run', monkeypatch, *FORMS[0])
    (tmp_path / 'edition.json').write_text(json.dumps(sent))
    monkeypatch.chdir(tmp_path)
    assert checker.check([Path('edition.json')], Path(CHECKOUT)) == {'edition.json': None}


@needs_checkout
@pytest.mark.resolvent_refuses
@pytest.mark.parametrize('alter', [lambda sent: sent.update(claims=None), lambda sent: sent.pop('claims'),
                                   lambda sent: sent.update(id=None)], ids=['claims null', 'claims missing', 'id null'])
def test_the_checker_refuses_a_contribution_whose_shape_is_malformed(tmp_path, monkeypatch, alter):
    sent = stated_run(tmp_path / 'run', monkeypatch, *FORMS[0])
    alter(sent)
    path = tmp_path / 'edition.json'
    path.write_text(json.dumps(sent))
    [error] = checker.check([path], Path(CHECKOUT)).values()
    assert error


@needs_checkout
def test_one_file_that_cannot_be_read_leaves_every_other_file_its_own_verdict(tmp_path, monkeypatch):
    sent = stated_run(tmp_path / 'run', monkeypatch, *FORMS[0])
    first, truncated, missing, last = (tmp_path / name for name in ('a.json', 'b.json', 'c.json', 'd.json'))
    for path in (first, last):
        path.write_text(json.dumps(sent))
    truncated.write_text(json.dumps(sent)[:200])
    verdicts = checker.check([first, truncated, missing, last], Path(CHECKOUT))
    assert verdicts[str(first)] is None and verdicts[str(last)] is None
    assert verdicts[str(truncated)].startswith('JSONDecodeError') and verdicts[str(missing)].startswith('FileNotFoundError')


@needs_checkout
def test_an_unreadable_recorded_contribution_is_refused_and_the_others_still_get_their_verdicts(tmp_path, monkeypatch):
    sent = stated_run(tmp_path / 'run', monkeypatch, *FORMS[0])
    folder = tmp_path / 'replay'
    folder.mkdir()
    monkeypatch.setenv(resolvent_replay.FOLDER, str(folder))
    (folder / 'good.json').write_text(json.dumps({'test': 'tests/x.py::good', 'document': sent}))
    (folder / 'bad.json').write_text('{"test": ')
    lines = []
    reporter = type('Reporter', (), {'write_line': lambda self, line: lines.append(line)})()
    config = type('Config', (), {'pluginmanager': type('Plugins', (), {'get_plugin': lambda self, name: reporter})()})()
    session = type('Session', (), {'config': config, 'exitstatus': 0})()
    resolvent_replay.pytest_sessionfinish(session, 0)
    assert lines[0] == 'Resolvent replay: 2 contributions checked, 1 refused.'
    assert 'Recorded contribution unreadable' in lines[1] and session.exitstatus == pytest.ExitCode.TESTS_FAILED


@needs_checkout
def test_the_checker_refuses_a_checkout_at_another_revision(monkeypatch):
    monkeypatch.setattr(sealed_envelopes, 'RESOLVENT_REVISION', '0' * 40)
    with pytest.raises(checker.WrongRevision, match='Canary pins 0000'):
        checker.check([], Path(CHECKOUT))


def test_the_replay_records_each_contribution_with_the_test_that_built_it(tmp_path, monkeypatch, request):
    monkeypatch.setenv(resolvent_replay.FOLDER, str(tmp_path))
    document = {'claims': [], 'id': 'RUN-x'}
    resolvent_replay._record(document)
    resolvent_replay._record(document)
    [path] = tmp_path.glob('*.json')
    assert json.loads(path.read_text()) == {'test': request.node.nodeid, 'document': document}


@pytest.mark.parametrize('malformed', [{'id': 'RUN-x', 'claims': None}, {'id': 'RUN-x'}, [{'claims': []}], None])
def test_a_contribution_of_any_shape_is_recorded_for_the_replay(tmp_path, monkeypatch, request, malformed):
    monkeypatch.setenv(resolvent_replay.FOLDER, str(tmp_path))
    resolvent_replay._record(malformed)
    [path] = tmp_path.glob('*.json')
    assert json.loads(path.read_text()) == {'test': request.node.nodeid, 'document': malformed}


@pytest.mark.resolvent_refuses
def test_a_test_marked_to_build_refused_contributions_is_left_out_of_the_replay(tmp_path, monkeypatch):
    monkeypatch.setenv(resolvent_replay.FOLDER, str(tmp_path))
    resolvent_replay._record({'claims': [], 'id': 'RUN-x'})
    assert list(tmp_path.glob('*.json')) == []


def test_the_checker_refuses_to_answer_when_the_validator_gives_no_verdict_for_a_file(tmp_path, monkeypatch):
    monkeypatch.setattr(checker, 'revision', lambda checkout: sealed_envelopes.RESOLVENT_REVISION)
    first, second = tmp_path / 'a.json', tmp_path / 'b.json'
    line = json.dumps({'path': str(first), 'error': None})
    monkeypatch.setattr(checker.subprocess, 'run',
                        lambda *args, **kwargs: checker.subprocess.CompletedProcess(args, 0, line + '\n', ''))
    with pytest.raises(RuntimeError, match='no verdict for 1 of 2 files'):
        checker.check([first, second], tmp_path)


def test_a_run_export_served_in_parts_is_joined_and_checked_before_it_is_validated():
    body = export_parts.file_bytes({'id': 'RUN-x', 'claims': [], 'padding': 'x' * 5000})
    limit = 2048
    size = {'bytes': len(body), 'limit_bytes': limit, 'part_count': export_parts.count(len(body), limit)}
    manifest = export_parts.manifest(body, size)

    def serve(request):
        number = request.url.params.get('part')
        return httpx.Response(200, json=export_parts.part(body, limit, int(number)) if number else manifest)
    with httpx.Client(base_url='http://canary.test', transport=httpx.MockTransport(serve)) as client:
        assert checker.exported(client, 'run') == body
    whole = {'id': 'RUN-y', 'claims': []}
    with httpx.Client(base_url='http://canary.test', transport=httpx.MockTransport(lambda request: httpx.Response(200, json=whole))) as client:
        assert json.loads(checker.exported(client, 'run')) == whole


def test_a_contribution_that_cannot_be_written_as_json_is_recorded_as_refused(tmp_path, monkeypatch, request):
    monkeypatch.setenv(resolvent_replay.FOLDER, str(tmp_path))
    resolvent_replay._record({'claims': [], 'value': float('nan')})
    [path] = tmp_path.glob('*.json')
    recorded = json.loads(path.read_text())
    assert recorded['test'] == request.node.nodeid and recorded['unwritable'].startswith('ValueError')


def test_the_replay_records_the_compact_bytes_the_receiver_reads():
    import inspect
    if not os.environ.get(resolvent_replay.CHECKOUT):
        pytest.skip('the replay records only with a Resolvent checkout')
    assert all(inspect.unwrap(f) is not f for f in (bundle_connectors.compact, bundle_connectors.resolvent,
                                                     sealed_envelopes.embed))


@pytest.fixture(scope='module')
def built_by_a_module_fixture():
    return dict(resolvent_replay.current)


def test_a_contribution_a_module_fixture_builds_is_named_with_the_test_that_needed_it(built_by_a_module_fixture, request):
    assert built_by_a_module_fixture == {'test': request.node.nodeid, 'skip': False}


KANG = ('In Kang et al. (2021), children undergoing adenotonsillectomy for sleep apnea given single intraoperative '
        'intravenous dexamethasone versus saline placebo had lower average 0–10 visual analogue pain scores over '
        'postoperative days 0–2, with the first rating 6 hours after surgery and subsequent morning ratings: 4.55 '
        '(SD 1.78) versus 5.40 (SD 2.05), P = .046.')
YOUSEF = ('Yousef et al. (2011) reported no statistically significant difference between single perioperative intravenous '
          'dexamethasone and saline in pain categories during the first postoperative day, assessed using an objective '
          'pain scale (0–10) or visual analogue scale (0–100).')
FREEDMAN = ('In Freedman et al.’s Karachi oral-ondansetron-versus-placebo randomized trial (online 2018) in nondehydrated '
            'children aged 0.5–5 years with gastroenteritis, the placebo vomiting percentage printed for the first 4 hours '
            'of observation, 24.0%, is inconsistent with its accompanying 75/314 count, which rounds to 23.9%.')
SEOL = ('Seol et al. (2016) give conflicting postoperative transfusion rates for tranexamic acid: 40% in the full results '
        'versus 48% in the abstract, with 64% in controls in both passages.')
LEVELED = 'Vomiting was less likely with ondansetron (RR 0.41, 98.6% CI 0.23 to 0.71).'
ZEROED = 'Vomiting was less likely with ondansetron (RR 0.41, 95.0% CI 0.23 to 0.71).'
SIGNED = 'Mean pain change conflicts: −5 in the abstract versus −7 in the main text.'
LIKERT = 'Mood improved on a −3 to +3 Likert scale with the synbiotic.'


def quoted_rows():
    from test_claim_envelopes import bound, built, claim, result, scaled

    precision = {'kind': 'confidence_interval', 'level': bound('98.6'), 'low': bound('0.23'), 'high': bound('0.71')}
    leveled, _ = built({'claims': [claim(text=LEVELED)],
                        'study_results': [result(precision=precision, estimate=dict(bound('0.41', 'W1-p1'), origin='reported'))]})
    zeroed, _ = built({'claims': [claim(text=ZEROED)],
                       'study_results': [result(precision=dict(precision, level=bound('95')),
                                                estimate=dict(bound('0.41', 'W1-p1'), origin='reported'))]})
    rows = {'kang': (scaled(KANG, units='Pain, 0–10 VAS'), ['0', '10']),
            'yousef': (scaled(YOUSEF, units='OPS 0–10; VAS 0–100'), ['0', '10', '100']),
            'likert': (scaled(LIKERT, units='Mood, −3 to 3'), ['−3', '+3']),
            'level': (leveled[0], ['98.6', '0.41', '0.23', '0.71']),
            'zeroed': (zeroed[0], ['95.0', '0.41', '0.23', '0.71'])}
    for name, text, passage, numbers in (
            ('freedman', FREEDMAN, 'Overall, 24.0% of children (75/314) in the placebo group vomited.', ['24.0', '23.9']),
            ('seol', SEOL, 'Transfusion was lower (48%) than in controls (64%). Results: 40% vs. 64%; p=0.016.', ['40', '48']),
            ('signed', SIGNED, 'Abstract: change −5 (SD 5). Results: change -7.0 (SD 7).', ['−5', '−7'])):
        recorded = result()
        recorded['fields']['outcome'] = bound('Outcome', 'W1-p9')
        found, _ = built({'claims': [claim(text=text, assertion={'relation': 'descriptive', 'value_type': 'qualitative'})],
                          'study_results': [recorded]}, passage_text={'W1-p9': passage})
        rows[name] = (found[0], numbers)
    return rows


def test_the_issues_quoted_claims_anchor_their_scales_levels_and_reported_values():
    for name, (row, numbers) in quoted_rows().items():
        spans = [n['span']['text'] for n in _spanned(row['envelope'])]
        for number in numbers:
            assert number in spans, (name, number)
        assert row['anchors']['values'] == row['anchors']['anchored'], name


def _spanned(found):
    if isinstance(found, dict):
        return ([found] if 'span' in found and 'decimal' in found else []) + [n for v in found.values() for n in _spanned(v)]
    if isinstance(found, list):
        return [n for v in found for n in _spanned(v)]
    return []


@needs_checkout
def test_resolvent_admits_the_issues_quoted_claims_with_their_scales_levels_and_reported_values(tmp_path, monkeypatch):
    rows = quoted_rows()
    for name, (row, _) in rows.items():
        sent = stated_run(tmp_path / name, monkeypatch, *FORMS[0])
        target = sent['claims'][0]
        target['statement'] = row['statement']
        target['envelope']['assertion'] = row['envelope']['assertion']
        target['envelope']['outcome'] = {k: v for k, v in row['envelope']['outcome'].items() if k in ('name', 'scale')}
        path = tmp_path / f'{name}.json'
        path.write_text(json.dumps(sent))
        monkeypatch.chdir(tmp_path)
        assert checker.check([Path(path.name)], Path(CHECKOUT)) == {path.name: None}, name
    assert rows['freedman'][0]['envelope']['assertion']['value']['type'] == 'reported_values'
    assert rows['seol'][0]['envelope']['assertion']['value']['type'] == 'reported_values'
    assert [e['value']['decimal'] for e in rows['signed'][0]['envelope']['assertion']['value']['entries']] == ['-5', '-7']
    assert [(s['low']['decimal'], s['high']['decimal']) for s in rows['likert'][0]['envelope']['outcome']['scale']] == [
        ('-3', '3')]
    assert rows['zeroed'][0]['envelope']['assertion']['uncertainty']['level']['span']['text'] == '95.0'
    assert [s.get('name') for s in rows['yousef'][0]['envelope']['outcome']['scale']] == ['objective pain scale',
                                                                                          'visual analogue scale']
