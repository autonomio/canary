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
        studies=[dict(id='S1', reports=[dict(reference_id='W1', match='confirmed', basis='Same registration number.'),
                                        dict(reference_id='NCT01234567', match='confirmed', basis='Registration.')])],
        passages=[dict(id='W1:p1', source_id='W1'), dict(id='W2:p4', source_id='W2')],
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
    assert linked['W2']['studies'] == [] and linked['NCT01234567']['ongoing']
    texts = {e['label']: e['text'] for e in methods.report_entries(linked)}
    assert texts['Ongoing registry studies'] == 'NCT01234567.'
    assert texts['W1 · report read'].splitlines() == [
        'Database record: https://openalex.org/W1',
        'Copy read: W1, accepted manuscript in Europe PMC, read from www.ebi.ac.uk/europepmc/webservices/rest/PMC123/fullTextXML',
        'File SHA-256: ' + 'b' * 64, 'Text SHA-256: ' + 't' * 64, 'Study S1: match confirmed. Same registration number.']
    assert texts['W2 · report read'].endswith('No study was recorded for this report.')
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
    assert [e['label'] for e in section['entries']][:2] == ['Ongoing registry studies', 'W1 · report read']
