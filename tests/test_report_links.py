import copy

from canary import methods
from canary.report_links import copy_read, describe, reports


def location(version, kind, name, **urls):
    return dict(version=version, source=dict(type=kind, display_name=name), **urls)


def reference(identifier, address, locations=(), **extra):
    metadata = dict(attributes=dict(primary_location=locations[0] if locations else None, locations=list(locations)))
    return dict(id=identifier, kind='fulltext', text_url=address,
                paper=dict(url='https://openalex.org/' + identifier,
                           extra=dict(paper_metadata=metadata, text_sha256='t' * 64, body_sha256='b' * 64, **extra)))


PUBLISHER = location('publishedVersion', 'journal', 'Journal of Sport', landing_page_url='https://doi.org/10.1/x')
REPOSITORY = location('acceptedVersion', 'repository', 'Europe PMC', landing_page_url='https://europepmc.org/articles/PMC123')


def graph():
    return dict(
        references=[reference('W1', 'https://www.ebi.ac.uk/europepmc/webservices/rest/PMC123/fullTextXML', [PUBLISHER, REPOSITORY]),
                    reference('W2', 'https://mirror.example.org/paper.pdf', [PUBLISHER]),
                    reference('NCT01234567', 'https://clinicaltrials.gov/study/NCT01234567', adapter='clinicaltrials',
                              source_metadata=dict(study_status='RECRUITING'))],
        studies=[dict(id='S1', citation='Lee 2020 trial', subject='participants',
                      reports=[dict(reference_id='W1', kind='primary', status='confirmed', basis='Same registration number.',
                                    passage_ids=['W1:p1']),
                               dict(reference_id='NCT01234567', kind='registration', status='confirmed', basis='Registration.')],
                      shared_with=[dict(study_id='S2', shares='participants', status='uncertain',
                                        basis='Same clinic and recruitment years.', passage_ids=['W2:p4'])]),
                 dict(id='S2', subject='participants', reports=[dict(reference_id='W2', kind='follow_up', status='uncertain',
                                                                      basis='Same first author.')])],
        passages=[dict(id='W1:p1', source_id='W1', text='Caffeine raised power.'),
                  dict(id='W2:p4', source_id='W2', text='No change in sprint time.')],
        evidence=[dict(id='E1', paragraph_id='W1:p1', quote='Caffeine raised power.'),
                  dict(id='E2', paragraph_id='W2:p4', quote='No change in sprint time.')],
        claims=[dict(id='C1', text='Caffeine helps.', evidence_ids=['E1', 'E2'])])


def test_the_copy_read_is_matched_to_the_record_location_it_came_from():
    publisher_copy, repository_copy = (copy_read(reference('W1', address, [PUBLISHER, REPOSITORY])) for address in
                                       ('https://doi.org/10.1/x/', 'https://europepmc.org/api/getPdf?pmcid=PMC123'))
    assert (publisher_copy['version'], publisher_copy['host_kind']) == ('publishedVersion', 'journal')
    assert (repository_copy['version'], repository_copy['host'], repository_copy['located']) == ('acceptedVersion', 'Europe PMC', True)
    assert describe(repository_copy) == 'W1, accepted manuscript in Europe PMC, read from europepmc.org/api/getPdf?pmcid=PMC123'
    stray = copy_read(reference('W2', 'https://mirror.example.org/paper.pdf', [PUBLISHER]))
    assert not stray['located'] and describe(stray).endswith("this copy is not among the record's listed locations")


def test_reports_keep_record_copy_and_study_apart_and_flag_ongoing_registry_studies():
    linked = reports(graph())
    assert linked['W1']['copy']['record'] == 'https://openalex.org/W1'
    assert linked['W1']['studies'] == [dict(study_id='S1', match='confirmed', basis='Same registration number.')]
    assert linked['W2']['studies'] == [dict(study_id='S2', match='uncertain', basis='Same first author.')]
    assert linked['NCT01234567']['ongoing'] and linked['NCT01234567']['studies'][0]['study_id'] == 'S1'
    texts = {e['label']: e['text'] for e in methods.report_entries(linked)}
    assert texts['Ongoing registry studies'] == 'NCT01234567.'
    assert texts['W1 · report read'].splitlines() == [
        'Database record: https://openalex.org/W1',
        'Copy read: W1, accepted manuscript in Europe PMC, read from www.ebi.ac.uk/europepmc/webservices/rest/PMC123/fullTextXML',
        'File SHA-256: ' + 'b' * 64, 'Text SHA-256: ' + 't' * 64, 'Study S1: match confirmed. Same registration number.']
    assert texts['W2 · report read'].endswith('Study S2: match uncertain. Same first author.')
    assert texts['NCT01234567 · report read'].endswith('Registry status: RECRUITING, still under way')


def test_each_quotation_names_the_copy_it_was_read_from():
    data = graph()
    claim = methods.claim_entries(data, reports(data))[0]
    assert [p['document'] for p in claim['passages']] == [
        'W1, accepted manuscript in Europe PMC, read from www.ebi.ac.uk/europepmc/webservices/rest/PMC123/fullTextXML',
        "W2, read from mirror.example.org/paper.pdf; this copy is not among the record's listed locations"]


def test_the_appendix_saves_the_report_links_and_lists_them(tmp_path):
    appendix = methods.report(dict(answer=graph()), tmp_path)
    assert set(appendix['reports']) == {'W1', 'W2', 'NCT01234567'}
    section = next(s for s in appendix['sections'] if s['title'] == 'Reports and studies')
    assert [e['label'] for e in section['entries']][:3] == ['Distinct studies', 'Ongoing registry studies', 'W1 · report read']


def decision(identifier, report, judgement, reason, name='A. Lee', status='accepted'):
    person = {'kind': 'person', 'name': name, 'role': 'reviewer', 'identity': 'self_declared'}
    return dict(id=identifier, replaces=None, recorded_at='2026-12-02T09:00:00+00:00', decision=dict(
        subject=report, subject_id='study-match:' + report, judgement=judgement, status=status, reason=reason,
        evidence=['Methods'], proposed_by=None, decided_by=person, checked_by=None))


def entries_of(appendix):
    return {e['label']: e for s in appendix['sections'] if s['title'] == 'Reports and studies' for e in s['entries']}


def test_each_study_gives_the_evidence_for_its_reports_and_shared_subjects_apart(tmp_path):
    appendix = methods.report(dict(answer=graph()), tmp_path)
    study = entries_of(appendix)['S1 · study']
    assert study['text'].splitlines() == ['Lee 2020 trial', 'Report W1 (primary report): match confirmed. Same registration number.',
                                          'Report NCT01234567 (registration): match confirmed. Registration.']
    assert [(p['text'], p['document']) for p in study['passages']] == [(
        'Caffeine raised power.', 'W1, accepted manuscript in Europe PMC, read from www.ebi.ac.uk/europepmc/webservices/rest/PMC123/fullTextXML')]
    shared = entries_of(appendix)['S1 · shares participants with S2']
    assert shared['text'] == 'Status: uncertain. Same clinic and recruitment years.'
    assert appendix['studies']['S2']['reports'][0]['kind'] == 'follow_up'


def test_a_recorded_decision_joins_or_splits_a_report_and_keeps_the_earlier_match(tmp_path):
    saved = methods.report(dict(answer=graph()), tmp_path)
    joined = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W2', 'S1', 'The follow-up reports the same 40 riders.')])
    assert 'S2' not in joined['studies'] and [m['reference_id'] for m in joined['studies']['S1']['reports']] == ['W1', 'NCT01234567', 'W2']
    assert joined['reports']['W2']['studies'] == [dict(study_id='S1', match='confirmed', basis='The follow-up reports the same 40 riders.')]
    text = entries_of(joined)['S1 · study']['text']
    assert ('Joined W2 to study S1 by A. Lee, reviewer (self-declared), recorded 2026-12-02T09:00:00+00:00: '
            'The follow-up reports the same 40 riders. Before: study S2, match uncertain (Same first author).') in text.splitlines()
    split = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W1', 'separate', 'Different riders.')])
    assert [m['reference_id'] for m in split['studies']['W1']['reports']] == ['W1']
    assert 'Split W1 into its own study' in entries_of(split)['S1 · study']['text']
    disputed = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W2', 'S1', 'Same riders.'),
                                                          decision('e2', 'W2', 'separate', 'Different years.', name='B. Ortiz')])
    assert disputed['studies']['S2']['reports'][0]['match'] == 'disputed'
    assert ('Recorded decisions on W2 disagree: S1 by A. Lee, reviewer (self-declared) (Same riders); separate by B. Ortiz, '
            'reviewer (self-declared) (Different years).') in entries_of(disputed)['S2 · study']['text'].splitlines()
    rejected = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W2', 'S1', 'Same riders.', status='rejected')])
    assert rejected['studies'] == saved['studies']
    unknown = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W2', 'S9', 'Same riders.')])
    assert set(unknown['studies']) == {'S1', 'S2'} and unknown['studies']['S2']['reports'][0]['match'] == 'uncertain'
    assert ('A recorded decision by A. Lee, reviewer (self-declared) joins W2 to study S9, which is not among the recorded '
            'studies, so the match stands as recorded. Reason given: Same riders.') in entries_of(unknown)['S2 · study']['text'].splitlines()


def test_a_join_retires_shares_with_the_emptied_study_and_a_dispute_lands_on_an_unlinked_report(tmp_path):
    saved = methods.report(dict(answer=graph()), tmp_path)
    joined = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W2', 'S1', 'Same riders.')])
    assert joined['studies']['S1']['shared_with'] == []
    labels = entries_of(joined)
    assert 'S1 · shares participants with S2' not in labels
    assert ("The participants shared with S2 are no longer a separate link: S2's reports were joined to S1."
            in labels['S1 · study']['text'])
    data = graph()
    data['studies'].append(dict(id='S3', subject='participants', reports=[dict(reference_id='W9', kind='primary', status='confirmed')]))
    data['studies'][0]['shared_with'].append(dict(study_id='S2', shares='datasets', status='confirmed', basis='', passage_ids=[]))
    moved = methods.with_history(copy.deepcopy(methods.report(dict(answer=data), tmp_path)),
                                 [decision('e1', 'W2', 'S3', 'Same dataset as the W9 cohort.')])
    assert {link['study_id'] for link in moved['studies']['S1']['shared_with']} == {'S3'}
    disputed = methods.with_history(copy.deepcopy(saved), [decision('e1', 'W7', 'S1', 'Same riders.'),
                                                          decision('e2', 'W7', 'separate', 'Different years.', name='B. Ortiz')])
    assert disputed['studies']['W7']['reports'][0]['match'] == 'disputed'
    assert 'Recorded decisions on W7 disagree' in entries_of(disputed)['W7 · study']['text']


def trial(status):
    return dict(references=[reference('W1', 'https://doi.org/10.1/x', [PUBLISHER]), reference('W2', 'https://doi.org/10.1/y')],
                studies=[dict(id='S1', citation='Lee trial', reports=[
                    dict(reference_id='W1', kind='primary', status='confirmed', basis='Registration NCT01234567.'),
                    dict(reference_id='W2', kind='follow_up', status=status, basis='Same registration and riders.')])],
                passages=[], evidence=[], claims=[])


def test_two_reports_of_one_trial_count_as_one_study_only_once_the_match_is_settled(tmp_path):
    from canary.coverage_export import _study_count
    disputed = methods.report(dict(answer=trial('disputed')), tmp_path)
    assert disputed['study_count'] == dict(count=None, included_reports=2, reasons=[
        'The match of report W2 to study S1 is disputed and has no recorded resolution.'], uncertain=[])
    assert entries_of(disputed)['Distinct studies']['text'] == (
        'Unknown for 2 included reports.\nThe match of report W2 to study S1 is disputed and has no recorded resolution.')
    resolved = methods.with_history(copy.deepcopy(disputed), [decision('e1', 'W2', 'S1', 'Same registration and riders.')])
    assert resolved['study_count'] == dict(count=1, included_reports=2, reasons=[], uncertain=[])
    assert entries_of(resolved)['Distinct studies']['text'] == '1 study from 2 included reports.'
    assert 'Report W2 (follow-up): match confirmed. Same registration and riders.' in entries_of(resolved)['S1 · study']['text']
    investigation = dict(studies=trial('confirmed')['studies'])
    reviewed = [dict(work_id='W1', eligibility='core'), dict(work_id='W2', eligibility='supporting'),
                dict(work_id='W3', eligibility='irrelevant')]
    assert _study_count(investigation, reviewed) == resolved['study_count']
    assert _study_count(dict(studies=trial('disputed')['studies']), reviewed) == disputed['study_count']
    missing = _study_count(investigation, [*reviewed, dict(work_id='W4', eligibility='core')])
    assert missing == dict(count=None, included_reports=3, reasons=['Report W4 is not linked to a study.'], uncertain=[])
    unknown = _study_count(dict(studies=trial(None)['studies']), reviewed)
    assert unknown == dict(count=None, included_reports=2, reasons=[
        'The match of report W2 to study S1 has no recognized status.'], uncertain=[])
    assert _study_count({}, reviewed) is None


def test_review_round_keeps_uncertainty_provenance_and_retires_every_emptied_study(tmp_path):
    saved = methods.report(dict(answer=graph()), tmp_path)
    assert saved['study_count']['uncertain'] == ['The match of report W2 to study S2 is uncertain.']
    assert entries_of(saved)['Distinct studies']['text'].splitlines()[1:] == ['The match of report W2 to study S2 is uncertain.']
    shared = entries_of(saved)['S1 · shares participants with S2']['passages']
    assert shared == [dict(source='W2:p4', text='No change in sprint time.',
                           document="W2, read from mirror.example.org/paper.pdf; this copy is not among the record's listed locations")]
    data = graph()
    data['studies'][1]['shared_with'] = [dict(study_id='S3', shares='datasets', status='confirmed', basis='Same registry.', passage_ids=[])]
    data['studies'].append(dict(id='S3', subject='participants', reports=[dict(reference_id='W9', kind='primary', status='confirmed')]))
    joined = methods.with_history(methods.report(dict(answer=data), tmp_path), [decision('e1', 'W2', 'S1', 'Same riders.')])
    assert 'S2' not in joined['studies']
    assert all(link['study_id'] != 'S2' for study in joined['studies'].values() for link in study['shared_with'])
    assert [link['study_id'] for link in joined['studies']['S1']['shared_with']] == ['S3']
    assert 'The datasets S2 shared with S3 now belong to S1, where its reports were joined.' in entries_of(joined)['S1 · study']['text']


def test_an_empty_study_table_keeps_the_flow_count_unknown(tmp_path):
    import json
    from canary.candidate_index import CandidateIndex
    from test_coverage_runtime import work
    with CandidateIndex(tmp_path) as index:
        index.add_page([work('W1')], 'q1', 1)
    (tmp_path / 'selection.json').write_text(json.dumps(dict(decisions=[dict(work_id='W1', decision='include')])))
    appendix = methods.with_history(methods.report(dict(answer=dict(studies=[]), paper_selection=dict(
        reviewed_papers=[dict(work_id='W1', eligibility='core')])), tmp_path), [])
    assert appendix['studies'] == {} and appendix['study_count']['count'] is None
    included = {row['label']: row['value'] for row in appendix['flow']['table'] if row['stage'] == 'Included'}
    assert included == {'Reports included': '1', 'Distinct studies': 'not known'}
