import json
import os
from pathlib import Path

import pytest

from scripts import check_resolvent_contribution as checker
from test_verified_exports import finish
from tests import resolvent_replay

from canary import bundle_connectors, coverage_runtime, sealed_envelopes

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
    finish(workspace)
    sealed_envelopes.attach(workspace)
    return bundle_connectors.resolvent(workspace)


FORMS = [('Eradication was 1.22 times as likely with the synbiotic.', '1.22'),
         ('Eradication differed with the synbiotic (P = .046).', '0.046'),
         ('Blood loss was 995.20 mL with the synbiotic.', '995.2'),
         ('Blood loss was 1,234 mL with the synbiotic.', '1234'),
         ('The score changed by −1.5 points with the synbiotic.', '-1.5'),
         ('Counts reached 5 × 10^9 with the synbiotic.', '5000000000')]


@pytest.mark.parametrize('statement, value', FORMS)
def test_a_sealed_edition_whose_claim_writes_its_value_in_any_form_is_one_resolvent_admits(tmp_path, monkeypatch,
                                                                                         statement, value):
    sent = stated_run(tmp_path / 'run', monkeypatch, statement, value)
    claim = sent['claims'][0]
    found = claim['envelope']['assertion']['value']
    assert found.get('number', {}).get('decimal', value) == value and 'state' not in found.get('number', {})
    span = found.get('number', {}).get('span')
    assert span is None or claim['statement'][span['start']:span['end']] == span['text']
    if CHECKOUT:
        path = tmp_path / 'edition.json'
        path.write_text(json.dumps(sent))
        assert checker.check([path], Path(CHECKOUT)) == {str(path): None}


@needs_checkout
@pytest.mark.resolvent_refuses
def test_the_checker_refuses_a_span_resolvent_does_not_read_as_its_value(tmp_path, monkeypatch):
    sent = stated_run(tmp_path / 'run', monkeypatch, FORMS[1][0], '0.046')
    number = sent['claims'][0]['envelope']['assertion']['value']['number']
    start = sent['claims'][0]['statement'].index('.046')
    number['span'] = {'start': start, 'end': start + 4, 'text': '.046'}
    path = tmp_path / 'edition.json'
    path.write_text(json.dumps(sent))
    [error] = checker.check([path], Path(CHECKOUT)).values()
    assert "span '.046' does not write 0.046" in error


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
    resolvent_replay._record({'id': 'not a contribution'})
    assert len(list(tmp_path.glob('*.json'))) == 1


@pytest.mark.resolvent_refuses
def test_a_test_marked_to_build_refused_contributions_is_left_out_of_the_replay(tmp_path, monkeypatch):
    monkeypatch.setenv(resolvent_replay.FOLDER, str(tmp_path))
    resolvent_replay._record({'claims': [], 'id': 'RUN-x'})
    assert list(tmp_path.glob('*.json')) == []
