import json

from canary import methods
from canary.candidate_index import CandidateIndex
from canary.record_flow import LOG, citation, ledger, stamp
from test_coverage_runtime import work


def decision(identifier, judgement, **fields):
    return dict(work_id=identifier, decision=judgement, reason=judgement + ' on the abstract.', **fields)


def workspace_with_records(tmp_path):
    with CandidateIndex(tmp_path) as index:
        index.add_page([work(f'W{n}') for n in range(1, 7)], 'q1', 1)
        index.add_page([work('W1'), work('W2')], 'q2', 1)
    selection = dict(decisions=[decision('W1', 'include'), decision('W2', 'include'),
                                decision('W3', 'exclude', decided_by='software_only'), decision('W4', 'defer')])
    (tmp_path / 'selection.json').write_text(json.dumps(selection))
    receipts = tmp_path / 'download-receipts'
    receipts.mkdir()
    (receipts / 'W1.json').write_text(json.dumps(dict(work_id='W1', status='source_retrieved', started_at='2026-12-01T10:05:00+00:00')))
    (receipts / 'W2.json').write_text(json.dumps(dict(work_id='W2', status='unavailable', started_at='2026-12-01T10:06:00+00:00')))
    (tmp_path / 'download-history').mkdir()
    (tmp_path / 'download-history' / 'W2-a.json').write_text(json.dumps(dict(work_id='W2', status='unavailable', started_at='2026-12-01T10:01:00+00:00')))
    return selection


def test_each_screening_decision_is_dated_when_canary_first_reads_it(tmp_path):
    selection = workspace_with_records(tmp_path)
    assert stamp(tmp_path) == 4 and stamp(tmp_path) == 0
    selection['decisions'][3] = decision('W4', 'exclude', decided_by='software_only')
    (tmp_path / 'selection.json').write_text(json.dumps(selection))
    assert stamp(tmp_path) == 1
    lines = [json.loads(line) for line in (tmp_path / LOG).read_text().splitlines()]
    assert [(line['work_id'], line['decision']) for line in lines][-2:] == [('W4', 'defer'), ('W4', 'exclude')]
    assert all(line['recorded_at'] for line in lines)


def test_the_ledger_accounts_for_each_record_from_search_to_full_text(tmp_path):
    selection = workspace_with_records(tmp_path)
    stamp(tmp_path)
    reviewed = [dict(work_id='W1', eligibility='irrelevant', reason='Measures sprint power only.')]
    accounted = ledger(tmp_path, selection, reviewed, 8)
    records = {record['id']: record for record in accounted['records']}
    assert (accounted['retrieved'], accounted['unique'], accounted['unscreened']) == (8, 6, ['W5', 'W6'])
    assert records['W1']['duplicate_retrievals'] == 1 and records['W3']['duplicate_retrievals'] == 0
    assert records['W1']['citation'] == 'Authors unknown (2026). Synthetic source W1. https://doi.org/10.999/W1'
    assert records['W1']['full_text'] == dict(eligibility='irrelevant', reason='Measures sprint power only.', studies=[])
    assert records['W2']['retrieval'] == dict(status='unavailable', reason=None, attempted_at='2026-12-01T10:06:00+00:00', attempts=2)
    assert records['W3']['screening']['decided_by'] == 'software_only' and records['W3']['screening']['recorded_at']
    assert records['W4']['screening']['decision'] == 'defer' and records['W4']['retrieval'] is None


def test_the_final_exclusion_names_who_made_it_and_any_software_suggestion(tmp_path):
    selection = workspace_with_records(tmp_path)
    stamp(tmp_path)
    appendix = dict(records=ledger(tmp_path, selection, [], 8), sections=[dict(title='Screening and access', entries=[
        methods.entry('W3 · exclude', 'Excluded.'), methods.entry('W4 · defer', 'Deferred.')])])
    software = {'kind': 'software', 'name': 'Codex CLI', 'model_version': 'm', 'prompt_reference': 'sha256:' + 'a' * 64}
    person = {'kind': 'person', 'name': 'A. Lee', 'role': 'screener', 'identity': 'self_declared'}

    def row(identifier, subject, status, **actors):
        body = dict(subject=subject, subject_id='screening:' + subject, judgement='exclude', status=status, reason='Wrong outcome.',
                    evidence=['Abstract'], proposed_by=None, decided_by=None, checked_by=None)
        body.update(actors)
        return dict(id=identifier, replaces=None, recorded_at='2026-12-02T09:00:00+00:00', decision=body)

    methods.settle(appendix, [row('e1', 'W3', 'accepted', proposed_by=software, decided_by=person),
                              row('e2', 'W4', 'proposed', proposed_by=software)])
    records = {record['id']: record for record in appendix['records']['records']}
    assert records['W3']['final'] == dict(decision='exclude', decided_by='A. Lee, screener (self-declared)',
                                          recorded_at='2026-12-02T09:00:00+00:00', software_suggested=True, pending=None,
                                          disagreeing=[])
    assert records['W4']['final']['decided_by'] == 'the research session' and records['W4']['final']['pending'] == 'exclude'
    assert records['W1']['final']['decision'] == 'include'
    texts = {e['label']: e['text'] for e in appendix['sections'][0]['entries']}
    assert '\nFinal decision: defer by the research session, recorded 20' in texts['W4 · defer']
    assert texts['W3 · exclude'].endswith('Final decision: exclude by A. Lee, screener (self-declared), '
                                          'recorded 2026-12-02T09:00:00+00:00, after a software suggestion.')
    assert texts['W4 · defer'].endswith('Software suggested exclude. No one has decided it yet.')


def test_a_citation_names_the_first_author_and_marks_further_authors():
    names = [{'author': {'display_name': name}} for name in ('A. Lee', 'B. Ortiz', 'C. Diaz')]
    assert citation(dict(authorships=names[:2], publication_year=2020, display_name='Caffeine')) == 'A. Lee and B. Ortiz (2020). Caffeine.'
    assert citation(dict(authorships=names, display_name='Caffeine')) == 'A. Lee et al. (n.d.). Caffeine.'


def test_the_appendix_saves_the_ledger_and_dates_each_screening_entry(tmp_path):
    selection = workspace_with_records(tmp_path)
    stamp(tmp_path)
    appendix = methods.report(dict(paper_selection=dict(selection=selection, reviewed_papers=[])), tmp_path)
    assert appendix['records']['unique'] == 6 and appendix['records']['unscreened'] == ['W5', 'W6']
    texts = {e['label']: e['text'] for s in appendix['sections'] if s['title'] == 'Screening and access' for e in s['entries']}
    assert 'Decision first recorded: 20' in texts['W3 · exclude']
    assert 'Retrieval: unavailable, last attempted 2026-12-01T10:06:00+00:00 after 2 attempts' in texts['W2 · include']


def test_disagreeing_current_decisions_leave_the_record_without_a_final_decision(tmp_path):
    selection = workspace_with_records(tmp_path)
    appendix = dict(records=ledger(tmp_path, selection, [], 8), sections=[dict(title='Screening and access', entries=[
        methods.entry('W3 · exclude', 'Excluded.')])])

    def row(identifier, judgement, name):
        person = {'kind': 'person', 'name': name, 'role': 'screener', 'identity': 'self_declared'}
        return dict(id=identifier, replaces=None, recorded_at='2026-12-02T09:00:00+00:00', decision=dict(
            subject='W3', subject_id='screening:W3', judgement=judgement, status='accepted', reason='Read.',
            evidence=['Abstract'], proposed_by=None, decided_by=person, checked_by=None))

    methods.settle(appendix, [row('e1', 'exclude', 'A. Lee'), row('e2', 'include', 'B. Ortiz')])
    final = next(r for r in appendix['records']['records'] if r['id'] == 'W3')['final']
    assert (final['decision'], final['decided_by']) == (None, None)
    assert final['disagreeing'] == ['exclude by A. Lee, screener (self-declared)', 'include by B. Ortiz, screener (self-declared)']
    text = appendix['sections'][0]['entries'][0]['text']
    assert 'Final decision:' not in text and text.endswith('No final decision: the current decisions disagree '
                                                          '(exclude by A. Lee, screener (self-declared); include by B. Ortiz, screener (self-declared)).')


def test_a_partial_round_count_marks_the_retrieved_total_as_a_lower_bound(tmp_path):
    selection = workspace_with_records(tmp_path)
    assert ledger(tmp_path, selection, [], 8, True)['retrieved_partial']
    assert not ledger(tmp_path, selection, [], 8)['retrieved_partial']


def test_full_text_exclusions_failed_retrieval_and_studies_by_evidence_role_are_listed(tmp_path):
    selection = workspace_with_records(tmp_path)
    receipts = tmp_path / 'download-receipts'
    for identifier in ('W3', 'W4'):
        (receipts / f'{identifier}.json').write_text(json.dumps(dict(work_id=identifier, status='downloaded_full_paper')))
    reviewed = [dict(work_id='W1', eligibility='irrelevant', reason='Measures sprint power only.'),
                dict(work_id='W3', eligibility='core', related_study_ids=['S1']),
                dict(work_id='W4', eligibility='core', related_study_ids=['S1']),
                dict(work_id='W5', eligibility='supporting')]
    accounted = ledger(tmp_path, selection, reviewed, 8)
    assert accounted['excluded_after_reading'] == [dict(id='W1', citation=accounted['records'][0]['citation'],
                                                        reason='Measures sprint power only.')]
    assert [(row['id'], row['status'], row['attempts']) for row in accounted['not_retrieved']] == [('W2', 'unavailable', 2)]
    assert accounted['studies'] == dict(core=1, core_reports=2, background=1, background_reports=1)
    texts = {e['label']: e['text'] for e in methods.outcome_entries(accounted)}
    assert texts['Studies included'] == 'Core evidence: 1 study from 2 reports. Background: 1 study from 1 report.'
    assert texts['W1 · excluded after full-text review'].endswith('\nReason: Measures sprint power only.')
    assert texts['W2 · not retrieved'].endswith('Retrieval: unavailable after 2 attempts.')
    assert (texts['Reports excluded after full-text review'], texts['Reports sought but not retrieved']) == ('1', '1')


def test_a_background_report_does_not_demote_a_core_study(tmp_path):
    selection = workspace_with_records(tmp_path)
    reviewed = [dict(work_id='W3', eligibility='supporting', related_study_ids=['S1']),
                dict(work_id='W4', eligibility='core', related_study_ids=['S1'])]
    assert ledger(tmp_path, selection, reviewed, 8)['studies'] == dict(core=1, core_reports=2, background=0, background_reports=0)
