import copy
import json
import shutil

from canary import methods, record_flow
from canary.candidate_index import CandidateIndex
from canary.record_flow import LOG, citation, ledger, stamp
from test_coverage_runtime import work


def decision(identifier, judgement, **fields):
    return dict(work_id=identifier, decision=judgement, reason=judgement + ' on the abstract.', **fields)


def stage(counts, label):
    return next(e['text'] for e in methods.flow_entries(counts) if e['label'] == label)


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
    assert records['W1']['full_text'] == dict(eligibility='irrelevant', reason='Measures sprint power only.', studies=[],
                                              decided_by=None)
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
                                          disagreeing=[], decider='person')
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
    assert next(e['text'] for s in appendix['sections'] for e in s['entries'] if e['label'] == 'Records left unscreened') == '2'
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
    counts = record_flow.flow([], appendix['records'])['screening']
    assert (counts['awaiting'], counts['disagreeing']) == (4, 1)
    assert 'Awaiting screening: 4 (1 deferred and 1 with disagreeing decisions)' in stage(
        record_flow.flow([], appendix['records']), 'Screening')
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
                                                        reason='Measures sprint power only.', decided_by=None)]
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


def person_decision(identifier, subject, judgement):
    person = {'kind': 'person', 'name': 'A. Lee', 'role': 'screener', 'identity': 'self_declared'}
    return dict(id=identifier, replaces=None, recorded_at='2026-12-02T09:00:00+00:00', decision=dict(
        subject=subject, subject_id='screening:' + subject, judgement=judgement, status='accepted', reason='Read the abstract.',
        evidence=['Abstract'], proposed_by=None, decided_by=person, checked_by=None))


def test_the_flow_is_rebuilt_from_saved_decisions_and_one_new_decision_moves_only_its_counts(tmp_path):
    workspace = tmp_path / 'run'
    workspace.mkdir()
    with CandidateIndex(workspace) as index:
        index.add_page([work(f'W{n}') for n in range(1, 11)], 'q1', 1)
        index.add_page([work('W1'), work('W2')], 'q2', 1)
    (workspace / 'openalex-requests.json').write_text(json.dumps([
        dict(query_id='q1', round=1, status=200, matched=15, retrieved=10, requested_at='2026-12-01T09:00:00+00:00'),
        dict(query_id='q2', round=1, status=200, matched=5, retrieved=2, page_limit=1,
             ended='More results remained when fetching stopped.', requested_at='2026-12-01T09:05:00+00:00')]))
    decisions = [decision(f'W{n}', 'exclude', decided_by='software_only') for n in (4, 5)]
    decisions += [decision(f'W{n}', 'include') for n in (7, 8, 9, 10)]
    receipts = workspace / 'download-receipts'
    receipts.mkdir()
    for identifier, status in [('W7', 'unavailable'), ('W8', 'source_retrieved'), ('W9', 'source_retrieved'), ('W10', 'source_retrieved')]:
        (receipts / f'{identifier}.json').write_text(json.dumps(dict(work_id=identifier, status=status)))
    reviewed = [dict(work_id='W8', eligibility='irrelevant', reason='Reports no outcome data.'),
                dict(work_id='W9', eligibility='core', related_study_ids=['S1']),
                dict(work_id='W10', eligibility='supporting', related_study_ids=['S2'])]
    saved = json.loads(json.dumps(methods.report(dict(paper_selection=dict(
        selection=dict(decisions=decisions), reviewed_papers=reviewed)), workspace)))
    shutil.rmtree(workspace)
    people = [person_decision(f'e{n}', f'W{n}', 'exclude') for n in (1, 2, 3)]

    before = methods.with_history(copy.deepcopy(saved), people)['flow']
    assert before['identification'] == dict(matched=20, matched_partial=False, retrieved=12, retrieved_partial=False,
                                            not_fetched=8, not_fetched_bound='exact', duplicates=2, unique=10)
    assert before['screening'] == dict(screened=9, excluded=5, excluded_by={'person': 3, 'software': 2}, awaiting=1, deferred=0,
                                       disagreeing=0)
    assert before['retrieval'] == dict(sought=4, not_retrieved=1, awaiting=0, without_decision=0)
    assert before['eligibility'] == dict(assessed=3, excluded=1, undecided=0, included=2)
    assert [(c['source'], c['page_limit'], c['ended']) for c in before['cutoffs']][-1] == (
        'openalex', 1, 'More results remained when fetching stopped.')

    after = methods.with_history(copy.deepcopy(saved), people + [person_decision('e6', 'W6', 'include')])
    changed = {(stage, key) for stage in ('identification', 'screening', 'retrieval', 'eligibility')
               for key in before[stage] if before[stage][key] != after['flow'][stage][key]}
    assert changed == {('screening', 'screened'), ('screening', 'awaiting'), ('retrieval', 'sought'), ('retrieval', 'awaiting')}
    texts = {e['label']: e['text'] for s in after['sections'] if s['title'] == 'Record flow' for e in s['entries']}
    assert 'Matches never fetched: 8' in texts['Identification']
    unscreened = [e['text'] for s in after['sections'] for e in s['entries'] if e['label'] == 'Records left unscreened']
    assert [e['text'] for s in saved['sections'] for e in s['entries'] if e['label'] == 'Records left unscreened'] == ['4']
    assert unscreened == ['0']
    assert 'Excluded at screening: 5 (3 by people; 2 by software alone)' in texts['Screening']
    assert texts['Search cut-off · openalex round 1'].endswith('Planned page limit: 1\nMore results remained when fetching stopped.')


def test_never_fetched_is_bounded_by_whichever_count_is_incomplete():
    accounted = dict(retrieved=12, retrieved_partial=False, unique=10, records=[], unscreened=[], not_retrieved=[])
    rows = [dict(attempted=True, query_id='q1', source='openalex', search='lake', matched=20),
            dict(attempted=True, query_id='q2', source='openalex', search='pond', matched=None)]
    found = record_flow.flow(rows[:1], dict(accounted, retrieved_partial=True))['identification']
    assert (found['not_fetched'], found['not_fetched_bound'], found['duplicates']) == (8, 'upper', 2)
    assert 'Matches never fetched: at most 8' in stage(record_flow.flow(rows[:1], dict(accounted, retrieved_partial=True)), 'Identification')
    assert record_flow.flow(rows, accounted)['identification']['not_fetched_bound'] == 'lower'
    both = record_flow.flow(rows, dict(accounted, retrieved_partial=True))['identification']
    assert (both['not_fetched'], both['not_fetched_bound']) == (None, 'unknown')


def test_untouched_records_are_saved_by_id_and_a_later_decision_promotes_one(tmp_path):
    selection = workspace_with_records(tmp_path)
    appendix = dict(searches=[], records=ledger(tmp_path, selection, [], 8), sections=[])
    assert 'W5' not in {r['id'] for r in appendix['records']['records']} and appendix['records']['unscreened'] == ['W5', 'W6']
    methods.settle(appendix, [person_decision('e5', 'W5', 'exclude')])
    promoted = next(r for r in appendix['records']['records'] if r['id'] == 'W5')
    assert promoted['final']['decision'] == 'exclude' and promoted['citation'].startswith('Citation not saved')
    assert appendix['records']['unscreened'] == ['W6']
    assert record_flow.flow([], appendix['records'])['screening']['awaiting'] == 2


def test_a_software_suggestion_on_an_untouched_record_stays_pending_and_visible(tmp_path):
    selection = workspace_with_records(tmp_path)
    appendix = dict(searches=[], records=ledger(tmp_path, selection, [], 8),
                    sections=[dict(title='Screening and access', entries=[])])
    software = {'kind': 'software', 'name': 'Codex CLI', 'model_version': 'm', 'prompt_reference': 'sha256:' + 'a' * 64}
    proposal = person_decision('e5', 'W5', 'exclude')
    proposal['decision'].update(status='proposed', proposed_by=software, decided_by=None)
    methods.settle(appendix, [proposal, person_decision('e6', 'W6', 'include')])
    records = {r['id']: r for r in appendix['records']['records']}
    assert (records['W5']['final']['decision'], records['W5']['final']['pending']) == (None, 'exclude')
    texts = {e['label']: e['text'] for e in appendix['sections'][0]['entries']}
    assert texts['W5 · awaiting screening'] == ('Recorded in the decision history after the appendix was saved.\n'
                                                'Software suggested exclude. No one has decided it yet.')
    assert texts['W6 · include'].endswith('Final decision: include by A. Lee, screener (self-declared), '
                                          'recorded 2026-12-02T09:00:00+00:00.')
    assert record_flow.flow([], appendix['records'])['screening']['awaiting'] == 2


def test_duplicate_returns_count_repeats_within_a_page_and_ignore_a_reimported_page(tmp_path):
    with CandidateIndex(tmp_path) as index:
        index.add_page([work('W1'), work('W1'), work('W2')], 'q1', 1, 1)
        index.add_page([work('W1'), work('W1'), work('W2')], 'q1', 1, 1)
        index.add_page([work('W2')], 'q1', 1, 2)
    (tmp_path / 'selection.json').write_text(json.dumps(dict(decisions=[decision('W1', 'include'), decision('W2', 'include')])))
    records = {r['id']: r for r in ledger(tmp_path, json.loads((tmp_path / 'selection.json').read_text()), [], 4)['records']}
    assert (records['W1']['duplicate_retrievals'], records['W2']['duplicate_retrievals']) == (1, 1)


def test_a_rejected_software_exclusion_is_not_a_final_exclusion(tmp_path):
    selection = workspace_with_records(tmp_path)
    appendix = dict(searches=[], records=ledger(tmp_path, selection, [], 8), sections=[dict(title='Screening and access', entries=[
        methods.entry('W1 · include', 'Included.'), methods.entry('W3 · exclude', 'Excluded.')])])
    software = {'kind': 'software', 'name': 'Codex CLI', 'model_version': 'm', 'prompt_reference': 'sha256:' + 'a' * 64}
    proposal = person_decision('e1', 'W1', 'exclude')
    proposal['decision'].update(status='proposed', proposed_by=software, decided_by=None)
    rejection = dict(person_decision('e2', 'W1', 'exclude'), replaces='e1')
    rejection['decision'].update(status='rejected', proposed_by=software)
    overruling = person_decision('e3', 'W3', 'exclude')
    overruling['decision'].update(status='rejected')
    entries = [proposal, rejection, overruling]
    methods.settle(appendix, entries)
    records = {r['id']: r for r in appendix['records']['records']}
    assert (records['W1']['final']['decision'], records['W1']['final']['decider']) == ('include', 'session')
    assert records['W3']['final']['decision'] is None
    counts = record_flow.flow([], appendix['records'])['screening']
    assert 'person' not in counts['excluded_by'] and counts['excluded'] == 0
    texts = {e['label']: e['text'] for e in appendix['sections'][0]['entries']}
    assert 'A. Lee, screener (self-declared) rejected exclude, recorded 2026-12-02T09:00:00+00:00.' in texts['W1 · include']
    assert texts['W3 · exclude'].endswith('rejected exclude, recorded 2026-12-02T09:00:00+00:00.\nNo replacement decision was recorded.')
    roles = {e['label']: e['text'] for e in methods.recorded_roles(entries + [person_decision('e4', 'W1', 'include')])}
    assert not any('disagree' in text for text in roles.values())


def test_retrieval_attempts_count_whatever_the_screening_state(tmp_path):
    selection = workspace_with_records(tmp_path)
    receipts = tmp_path / 'download-receipts'
    (receipts / 'W3.json').write_text(json.dumps(dict(work_id='W3', status='unavailable', started_at='2026-12-01T10:07:00+00:00')))
    (receipts / 'W4.json').write_text(json.dumps(dict(work_id='W4', status='unavailable', started_at='2026-12-01T10:08:00+00:00')))
    (receipts / 'W5.json').write_text(json.dumps(dict(work_id='W5', status='source_retrieved', started_at='2026-12-01T10:09:00+00:00')))
    accounted = ledger(tmp_path, selection, [], 8)
    counts = record_flow.flow([], accounted)
    assert {row['id'] for row in accounted['not_retrieved']} == {'W2', 'W3', 'W4'}
    assert counts['retrieval'] == dict(sought=5, not_retrieved=3, awaiting=2, without_decision=2)
    assert (counts['screening']['excluded'], counts['screening']['awaiting']) == (1, 3)
    assert 'Fetched without a recorded screening decision: 2' in stage(counts, 'Retrieval')


def full_report(identifier, subject, judgement, reason='Read the methods.', status='accepted', name='A. Lee'):
    row = person_decision(identifier, subject, judgement)
    row['decision'].update(subject_id='full-report:' + subject, status=status, reason=reason,
                           decided_by={'kind': 'person', 'name': name, 'role': 'screener', 'identity': 'self_declared'})
    return row


def test_full_report_decisions_change_the_presented_full_text_outcomes(tmp_path):
    selection = workspace_with_records(tmp_path)
    reviewed = [dict(work_id='W1', eligibility='core', related_study_ids=['S1']),
                dict(work_id='W2', eligibility='supporting', related_study_ids=['S2']),
                dict(work_id='W3', eligibility='core', related_study_ids=['S3'])]
    accounted = ledger(tmp_path, selection, reviewed, 8)
    appendix = dict(searches=[], records=accounted, sections=[
        dict(title='Screening and access', entries=[]),
        dict(title='Full-text outcomes', entries=methods.outcome_entries(accounted))])
    saved = json.dumps(appendix)
    methods.settle(appendix, [full_report('e1', 'W1', 'exclude', 'No outcome data.'),
                              full_report('e2', 'W2', 'include'), full_report('e3', 'W2', 'exclude', name='B. Ortiz'),
                              full_report('e4', 'W3', 'include')])
    records = {r['id']: r for r in appendix['records']['records']}
    assert records['W1']['full_text'] == dict(eligibility='irrelevant', reason='No outcome data.', studies=['S1'],
                                              decided_by='A. Lee, screener (self-declared)',
                                              read_by=['A. Lee, screener (self-declared)'])
    assert records['W2']['full_text']['eligibility'] == 'uncertain'
    assert records['W2']['full_text']['reason'].startswith('The current full-report decisions disagree: include by A. Lee')
    assert records['W3']['full_text']['eligibility'] == 'core'
    assert appendix['records']['studies'] == dict(core=1, core_reports=1, background=0, background_reports=0)
    texts = {e['label']: e['text'] for e in appendix['sections'][1]['entries']}
    assert texts['W1 · excluded after full-text review'].endswith(
        'Reason: No outcome data.\nDecided by A. Lee, screener (self-declared).')
    assert texts['Studies included'] == 'Core evidence: 1 study from 1 report. Background: 0 studies from 0 reports.'
    assert record_flow.flow([], appendix['records'])['eligibility'] == dict(assessed=3, excluded=1, undecided=1, included=1)
    assert json.loads(saved)['records']['studies']['core'] == 2


def test_a_damaged_index_row_or_selection_file_does_not_lose_the_rest(tmp_path):
    selection = workspace_with_records(tmp_path)
    with CandidateIndex(tmp_path) as index:
        index.db.execute("UPDATE works SET record='not valid JSON' WHERE id='W2'")
        index.db.commit()
    accounted = ledger(tmp_path, selection, [], 8)
    assert accounted['unique'] == 6 and accounted['unscreened'] == ['W5', 'W6']
    records = {r['id']: r for r in accounted['records']}
    assert records['W1']['citation'].startswith('Authors unknown (2026). Synthetic source W1')
    assert records['W2']['citation'] == 'Authors unknown (n.d.). Untitled record.'
    assert records['W1']['found_in'] and records['W2']['found_in'] == []
    (tmp_path / 'selection.json').write_text('{"decisions": [')
    assert stamp(tmp_path) == 0


def test_the_flow_text_and_diagram_share_one_table_and_an_update_separates_earlier_from_new(tmp_path):
    selection = workspace_with_records(tmp_path)
    (tmp_path / 'run.json').write_text(json.dumps(dict(research_state=dict(continue_research=True))))
    (tmp_path / 'research-state.json').write_text(json.dumps(dict(reviewed_papers=[
        dict(work_id='W1', eligibility='core', related_study_ids=['S1']), dict(work_id='W9', eligibility='irrelevant')])))
    reviewed = [dict(work_id='W1', eligibility='core', related_study_ids=['S1']),
                dict(work_id='W2', eligibility='supporting', related_study_ids=['S2'])]
    graph = dict(studies=[dict(id='S1', reports=[dict(reference_id='W1', kind='primary', status='confirmed')]),
                          dict(id='S2', reports=[dict(reference_id='W2', kind='primary', status='confirmed')])])
    appendix = methods.with_history(methods.report(dict(answer=graph, paper_selection=dict(selection=selection, reviewed_papers=reviewed)),
                                                   tmp_path), [])
    counts = appendix['flow']
    assert counts['template'].startswith('PRISMA 2020 flow diagram for updated reviews')
    assert counts['update'] == dict(earlier_reports=1, new_reports=1, earlier_studies=1, new_studies=1)
    assert counts['final'] and counts['differences'] == []
    text = {e['label']: e['text'] for s in appendix['sections'] if s['title'] == 'Record flow' for e in s['entries']}
    for row in counts['table']:
        assert f"{row['label']}: {row['value']}" in text[row['stage']].splitlines()
    assert 'Distinct studies: 2' in text['Included'] and 'Newly found studies: 1' in text['Included']
    assert 'Not final' not in text
    graph['studies'][1]['reports'][0]['status'] = 'disputed'
    unsettled = methods.with_history(methods.report(dict(answer=graph, paper_selection=dict(selection=selection, reviewed_papers=reviewed)),
                                                    tmp_path), [])['flow']
    assert unsettled['update'] == dict(earlier_reports=1, new_reports=1, earlier_studies=None, new_studies=None)
    assert {r['label']: r['value'] for r in unsettled['table'] if r['stage'] == 'Included'} == {
        'Reports included': '2', 'Distinct studies': 'not known', 'Reports from the earlier review': '1',
        'Newly found reports': '1', 'Studies from the earlier review': 'not known', 'Newly found studies': 'not known'}


def test_a_searched_register_with_no_matches_is_shown_beside_the_databases():
    rows = [dict(query_id='q1', source='openalex', search='s', attempted=True, matched=12),
            dict(query_id='q1', source='clinicaltrials', search='s', attempted=True, matched=0)]
    ledger_ = dict(retrieved=0, unique=0, retrieved_partial=False, records=[], unscreened=[])
    counts = record_flow.flow(rows, ledger_)
    assert counts['sources'] == dict(databases=12, registers=0)
    assert [r['label'] for r in counts['table'] if r['stage'] == 'Identification'][1:3] == ['From databases', 'From registers']
    assert record_flow.flow(rows[:1], ledger_)['sources'] == dict(databases=12, registers=None)


def test_a_damaged_earlier_research_state_is_read_as_far_as_it_goes(tmp_path):
    (tmp_path / 'run.json').write_text(json.dumps(dict(research_state=['continue_research'])))
    assert record_flow.previous(tmp_path) is None
    (tmp_path / 'run.json').write_text(json.dumps(dict(research_state=dict(continue_research=True))))
    (tmp_path / 'research-state.json').write_text(json.dumps(dict(reviewed_papers=[
        dict(work_id='W1', eligibility='core', related_study_ids='S1'),
        dict(work_id='W2', eligibility='supporting', related_study_ids=['S2', 7]), 'not a row'])))
    assert record_flow.previous(tmp_path) == dict(reports=['W1', 'W2'], studies=['S2'])
    (tmp_path / 'research-state.json').write_text('{"reviewed_papers": [')
    assert record_flow.previous(tmp_path) is None


def test_an_unexplained_difference_between_stages_keeps_the_flow_a_draft(tmp_path):
    selection = workspace_with_records(tmp_path)
    selection['decisions'].append(decision('W99', 'exclude'))
    counts = record_flow.flow([], ledger(tmp_path, selection, [], 8))
    assert counts['template'].startswith('PRISMA 2020 flow diagram for new reviews') and counts['update'] is None
    assert counts['differences'] == ['7 records were screened or await screening, but 6 unique records were fetched.']
    assert not counts['final']
    assert stage(counts, 'Not final') == ('The stages disagree, so this flow is a draft:\n'
                                          '7 records were screened or await screening, but 6 unique records were fetched.')


def test_a_report_people_read_without_canary_is_unheld_with_or_without_a_receipt():
    people = dict(eligibility='core', reason='Included by the review authors.', studies=['S1'], decided_by='A. Lee',
                  read_by=['A. Lee'], read_by_canary=False)
    read = dict(people, read_by_canary=True)
    records = [dict(id='W1', citation='One', retrieval=None, full_text=people),
               dict(id='W2', citation='Two', retrieval=dict(status='unavailable', reason='closed access',
                                                            attempted_at='2026-12-05', attempts=1), full_text=people),
               dict(id='W3', citation='Three', retrieval=None, full_text={k: v for k, v in read.items() if k != 'read_by_canary'})]
    found = {row['id']: row for row in record_flow.outcomes(records)['unheld']}
    assert set(found) == {'W1', 'W2'}
    assert found['W1']['reason'] == 'Canary has no record of trying to retrieve it' and found['W2']['reason'] == 'closed access'
