import pytest

from canary import review_decisions, study_table, value_corrections

PERSON = {'kind': 'person', 'name': 'Reviewer', 'role': 'review author', 'identity': 'self_declared'}


def field(text, *passages):
    return {'text': text, 'passage_ids': list(passages or ['R1-p1'])}


def payload():
    result = {'id': 'SR1', 'study_id': 'S1', 'reference_ids': ['R1'], 'outcome': None, 'fields': {},
              'outcome_result': {'time_point': field('24 hours'), 'effect_measure': field('Mean difference'),
                                 'groups': [{'group_id': 'G1', 'value': field('4.2'), 'denominator': field('40')}],
                                 'estimate': field('4.2'), 'precision': None, 'larger_value_favours': None}}
    study = {'id': 'S1', 'citation': 'Rivera 2020', 'subject': 'participants', 'subject_count': 40,
             'reports': [{'reference_id': 'R1', 'kind': 'primary', 'status': 'confirmed', 'basis': 'Same trial.',
                          'passage_ids': ['R1-p1']}],
             'characteristics': {name: None for name in study_table.CHARACTERISTICS},
             'groups': [{'id': 'G1', 'description': field('Grid infill'), 'sample_size': field('40')}],
             'planned_variables': [], 'shared_with': [], 'registrations': []}
    return {'studies': [study],
            'study_results': [result],
            'claims': [{'id': 'C1', 'text': 'Force rose by 4.2 N.', 'study_result_ids': ['SR1'], 'evidence_ids': ['E1']},
                       {'id': 'C2', 'text': 'Unrelated.', 'study_result_ids': [], 'evidence_ids': ['E1']}],
            'evidence': [{'id': 'E1', 'premise_claim_ids': []}], 'executive_summary': []}


HELD = {'R1-p1': {'id': 'R1-p1', 'reference_id': 'R1'}, 'R1-p2': {'id': 'R1-p2', 'reference_id': 'R1'}}


def correction(subject, value, claims, status='accepted', summary=None):
    found = {'subject': 'Corrected value', 'subject_id': subject, 'judgement': 'Corrected', 'status': status,
             'reason': 'The table gives 4.3.', 'evidence': ['R1-p2'], 'proposed_by': None, 'decided_by': PERSON,
             'checked_by': None, 'correction': {'value': value, 'claims': claims}}
    if summary is not None:
        found['correction']['summary'] = summary
    return found


def revised(text='Force rose by 4.3 N.'):
    return [{'claim_id': 'C1', 'outcome': 'revised', 'text': text}]


def test_a_value_correction_is_a_review_decision_naming_its_field():
    decision = correction('value:result:SR1/outcome_result/estimate', {'text': '4.3', 'passage_ids': ['R1-p2']}, revised())
    review_decisions.validate(decision)
    with pytest.raises(ValueError, match='decided_by'):
        review_decisions.validate(dict(decision, decided_by={'kind': 'software', 'name': 'x', 'model_version': 'y',
                                                             'prompt_reference': 'z'}))
    with pytest.raises(ValueError, match='corrected text'):
        review_decisions.validate(correction('value:result:SR1/outcome_result/estimate', None,
                                             [{'claim_id': 'C1', 'outcome': 'revised', 'text': None}]))
    with pytest.raises(ValueError):
        review_decisions.validate(correction('value:claim:C1', None, []))


def test_a_correction_replaces_the_value_and_revises_each_linked_claim():
    decision = correction('value:result:SR1/outcome_result/estimate', {'text': '4.3', 'passage_ids': ['R1-p2']}, revised())
    corrected, change = value_corrections.apply(payload(), decision, HELD)
    assert corrected['study_results'][0]['outcome_result']['estimate'] == {'text': '4.3', 'passage_ids': ['R1-p2']}
    assert corrected['claims'][0]['text'] == 'Force rose by 4.3 N.'
    assert (change['field'], change['old']['text'], change['new']['text']) == ('outcome_result/estimate', '4.2', '4.3')
    assert change['claims'] == [{'claim_id': 'C1', 'outcome': 'revised', 'text': 'Force rose by 4.3 N.'}]


def test_filling_in_an_unreported_value_is_a_correction_and_a_state_can_be_corrected_too():
    filled = correction('value:study:S1/characteristics/funding', {'text': 'Public grant.', 'passage_ids': ['R1-p2']},
                        [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}])
    corrected, change = value_corrections.apply(payload(), filled, HELD)
    assert corrected['studies'][0]['characteristics']['funding']['text'] == 'Public grant.' and change['old'] is None
    stated = correction('value:result:SR1/outcome_result/estimate',
                        {'state': 'measured_not_reported', 'basis': 'Only a figure.', 'passage_ids': []},
                        [{'claim_id': 'C1', 'outcome': 'withdrawn', 'text': None}])
    corrected, _ = value_corrections.apply(payload(), stated, HELD)
    assert [c['id'] for c in corrected['claims']] == ['C2']


@pytest.mark.parametrize('subject,value,message', [
    ('value:result:SR1/outcome_result/estimate', {'text': '4.3', 'passage_ids': ['R9-p1']}, 'passages the run does not hold'),
    ('value:result:SR1/outcome_result/estimate', {'text': '4.3', 'passage_ids': []}, 'fails a check'),
    ('value:result:SR1/outcome_result/estimate', 4.3, 'shape of this field'),
    ('value:result:SR1/outcome_result/estimate', {'text': '4.2', 'passage_ids': ['R1-p1']}, 'already sent'),
    ('value:result:SR9/outcome_result/estimate', {'text': '4.3', 'passage_ids': ['R1-p2']}, 'No single sent'),
    ('value:result:SR1/outcome_result/groups/3/value', {'text': '4.3', 'passage_ids': ['R1-p2']}, 'does not exist'),
    ('value:result:SR1/study_id', 'S2', 'cannot correct this field'),
    ('value:result:SR1/outcome_result/estimate',
     {'text': '4.3', 'passage_ids': [], 'origin': 'calculated',
      'calculation': {'inputs': [{'name': 'a', 'value': '2', 'unit': 'N', 'passage_ids': ['R1-p1']}],
                      'formula': 'a * 2', 'assumptions': []}}, 'does not reproduce'),
    ('value:result:SR1/outcome_result/estimate',
     {'text': '4', 'passage_ids': [], 'origin': 'calculated',
      'calculation': {'inputs': [{'name': 'a', 'value': '2', 'unit': 'N', 'passage_ids': ['NOT-HELD']}],
                      'formula': 'a * 2', 'assumptions': []}}, 'passages the run does not hold: NOT-HELD'),
    ('value:study:S1/groups/0/sample_size',
     {'text': '4.3', 'passage_ids': ['R1-p2'], 'origin': 'calculated',
      'calculation': {'inputs': [{'name': 'a', 'value': '2', 'unit': '', 'passage_ids': ['R1-p1']}],
                      'formula': 'a * 2', 'assumptions': []}}, 'shape of this field'),
    ('value:result:SR1/fields/dose', {'text': '6 mg', 'passage_ids': []}, 'cites the passage it is read from'),
    ('value:result:SR1/fields/dose', {'text': '6 mg', 'passage_ids': ['R2-p1']}, 'outside its reports: R2-p1'),
    ('value:result:SR1/fields/dose', {'state': 'unclear', 'basis': 'x', 'passage_ids': []}, 'shape of this field'),
])
def test_a_correction_that_fails_an_extraction_check_is_refused(subject, value, message):
    held = payload()
    held['study_results'][0]['fields'] = {'dose': field('5 mg')}
    with pytest.raises(ValueError, match=message):
        value_corrections.apply(held, correction(subject, value, revised()), dict(HELD, **{'R2-p1': {'id': 'R2-p1', 'reference_id': 'R2'}}))


def test_a_correction_sent_in_the_exported_shape_is_stored_as_the_session_records_it():
    unchanged = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    funding = correction('value:study:S1/characteristics/funding', {'value': 'Public grant.', 'paragraph_ids': ['R1-p2']},
                         unchanged)
    corrected, change = value_corrections.apply(payload(), funding, HELD)
    stored = corrected['studies'][0]['characteristics']['funding']
    assert stored == change['new'] == {'text': 'Public grant.', 'passage_ids': ['R1-p2']}
    assert study_table.export(corrected['studies'])[0]['characteristics']['funding'] == {
        'value': 'Public grant.', 'paragraph_ids': ['R1-p2']}
    calculated = {'value': '0.12', 'paragraph_ids': [], 'origin': 'calculated',
                  'calculation': {'inputs': [{'name': 'mean', 'value': '12.5', 'unit': 'kgf', 'paragraph_ids': ['R1-p2']}],
                                  'formula': 'mean * 9.81 / 1000', 'assumptions': ['Standard gravity.']}}
    corrected, _ = value_corrections.apply(payload(), correction('value:result:SR1/outcome_result/estimate', calculated,
                                                                 revised()), HELD)
    estimate = corrected['study_results'][0]['outcome_result']['estimate']
    assert estimate['text'] == '0.12' and estimate['calculation']['inputs'][0]['passage_ids'] == ['R1-p2']
    assert study_table.calculation_check(estimate)['status'] == 'reproduced'


def test_each_claim_using_the_record_must_be_answered():
    value = {'text': '4.3', 'passage_ids': ['R1-p2']}
    with pytest.raises(ValueError, match='missing C1'):
        value_corrections.apply(payload(), correction('value:result:SR1/outcome_result/estimate', value, []), HELD)
    with pytest.raises(ValueError, match='not linked C2'):
        value_corrections.apply(payload(), correction('value:result:SR1/outcome_result/estimate', value,
                                                      revised() + [{'claim_id': 'C2', 'outcome': 'unchanged', 'text': None}]), HELD)
    with pytest.raises(ValueError, match='missing C1'):
        value_corrections.apply(payload(), correction('value:study:S1/groups/0/sample_size', value, []), HELD)


def test_a_claim_still_pointed_at_cannot_be_withdrawn():
    held = payload()
    held['evidence'][0]['premise_claim_ids'] = ['C1']
    held['executive_summary'] = [{'text': 'Force rose.', 'claim_ids': ['C1']}]
    with pytest.raises(ValueError, match='/evidence/0/premise_claim_ids, /executive_summary/0/claim_ids'):
        value_corrections.apply(held, correction('value:result:SR1/outcome_result/estimate',
                                                 {'text': '4.3', 'passage_ids': ['R1-p2']},
                                                 [{'claim_id': 'C1', 'outcome': 'withdrawn', 'text': None}],
                                                 summary=[{'index': 1, 'outcome': 'unchanged', 'text': None}]), HELD)


def test_each_summary_entry_citing_an_answered_claim_is_answered_and_revised_in_place():
    held = payload()
    held['executive_summary'] = [{'text': 'Force rose by 4.2 N.', 'claim_ids': ['C1']}, {'text': 'Other.', 'claim_ids': ['C9']}]
    value = {'text': '4.3', 'passage_ids': ['R1-p2']}
    with pytest.raises(ValueError, match='each executive summary entry citing a claim using this record: missing 1'):
        value_corrections.apply(held, correction('value:result:SR1/outcome_result/estimate', value, revised()), HELD)
    with pytest.raises(ValueError, match='not citing one 2'):
        value_corrections.apply(held, correction('value:result:SR1/outcome_result/estimate', value, revised(),
                                                 summary=[{'index': 1, 'outcome': 'unchanged', 'text': None},
                                                          {'index': 2, 'outcome': 'unchanged', 'text': None}]), HELD)
    with pytest.raises(ValueError, match='a revised entry gives its corrected text'):
        value_corrections.validate(correction('value:result:SR1/outcome_result/estimate', value, revised(),
                                              summary=[{'index': 1, 'outcome': 'revised', 'text': ' '}]))
    corrected, change = value_corrections.apply(held, correction(
        'value:result:SR1/outcome_result/estimate', value, revised(),
        summary=[{'index': 1, 'outcome': 'revised', 'text': 'Force rose by 4.3 N.'}]), HELD)
    assert [row['text'] for row in corrected['executive_summary']] == ['Force rose by 4.3 N.', 'Other.']
    assert change['summary'] == [{'index': 1, 'outcome': 'revised', 'text': 'Force rose by 4.3 N.'}]
    assert held['executive_summary'][0]['text'] == 'Force rose by 4.2 N.'


def test_counts_and_registrations_are_corrected_with_their_own_checks():
    value_corrections.apply(payload(), correction('value:study:S1/subject_count', 42,
                                                  [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]), HELD)
    with pytest.raises(ValueError, match='shape of this field'):
        value_corrections.apply(payload(), correction('value:study:S1/subject_count', -1,
                                                      [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]), HELD)
    registered = payload()
    registered['studies'][0]['registrations'] = [{'registry': 'nct', 'registry_name': None, 'number': 'NCT01234567',
                                                  'passage_ids': ['R1-p1']}]
    with pytest.raises(ValueError, match='registration_number_format'):
        value_corrections.apply(registered, correction('value:study:S1/registrations/0/number', 'NCT0123',
                                                       [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]), HELD)


def test_a_correction_s_evidence_names_passages_the_run_holds_even_for_a_scalar_value():
    count = correction('value:study:S1/subject_count', 42, [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}])
    corrected, _ = value_corrections.apply(payload(), count, HELD)
    assert corrected['studies'][0]['subject_count'] == 42
    for evidence in (['R9-p1'], ['R1-p2', 'Table 2 of the report']):
        with pytest.raises(ValueError, match='evidence names passages the run holds'):
            value_corrections.apply(payload(), dict(count, evidence=evidence), HELD)
    estimate = correction('value:result:SR1/outcome_result/estimate', {'text': '4.3', 'passage_ids': ['R1-p2']}, revised())
    with pytest.raises(ValueError, match='R9-p1'):
        value_corrections.apply(payload(), dict(estimate, evidence=['R1-p2', 'R9-p1']), HELD)


def shared_studies():
    data = payload()
    first = data['studies'][0]
    first['shared_with'] = [{'study_id': 'S2', 'shares': 'participants', 'status': 'confirmed',
                             'basis': 'Same cohort.', 'passage_ids': ['R1-p1'],
                             'outcomes': [{'outcome': 'Strength', 'shared': 2, 'size': 40, 'other_size': 40,
                                           'analysis_population': 'intention_to_treat', 'basis': 'Table 1',
                                           'passage_ids': ['R1-p1']}]}]
    data['studies'].append(dict(first, id='S2', shared_with=[], reports=[]))
    return data


def test_shared_population_corrections_need_a_known_value_passage_and_every_claim():
    data = shared_studies()
    name = 'value:study:S1/shared_with/0/outcomes/0/analysis_population'
    decision = correction(name, 'per_protocol', revised())
    updated, change = value_corrections.apply(data, decision, HELD)
    assert change['old'] == 'intention_to_treat' and change['new'] == 'per_protocol'
    assert updated['studies'][0]['shared_with'][0]['outcomes'][0]['analysis_population'] == 'per_protocol'
    for bad, error in [(dict(decision, evidence=[]), 'cite a passage'),
                       (dict(decision, evidence=['missing']), 'does not hold'),
                       (correction(name, 'all', revised()), 'shape'),
                       (correction(name, 'as_treated', []), 'missing C1')]:
        with pytest.raises(ValueError, match=error):
            value_corrections.apply(data, bad, HELD)


def test_every_shared_outcome_value_can_be_corrected_with_its_extraction_schema():
    from canary.coverage_protocol import _studies_schema
    studies = _studies_schema({})['items']['properties']
    fields = studies['shared_with']['items']['properties']['outcomes']['items']['properties']
    for name in fields.keys() - {'outcome', 'basis', 'passage_ids'}:
        path = 'shared_with/0/outcomes/0/' + name
        kind = value_corrections._kind('study', path)
        assert kind, name
        assert value_corrections._field_schema('study', kind, path) == fields[name]


def test_every_extracted_study_and_result_value_has_a_correction_path():
    from canary.coverage_protocol import investigation_schema
    fields = investigation_schema()['properties']
    study = fields['studies']['items']['properties']
    result = fields['study_results']['items']['properties']
    outcome = result['outcome_result']['anyOf'][0]['properties']

    def paths(record, prefix, properties, *metadata):
        for field in properties.keys() - set(metadata):
            assert value_corrections._kind(record, prefix + field), prefix + field

    paths('study', '', study, 'id', 'citation', 'subject', 'reports', 'registrations', 'characteristics',
          'groups', 'planned_variables', 'shared_with')
    paths('study', 'characteristics/', study['characteristics']['properties'])
    paths('study', 'registrations/0/', study['registrations']['items']['properties'], 'passage_ids')
    paths('study', 'groups/0/', study['groups']['items']['properties'], 'id')
    paths('study', 'planned_variables/0/', study['planned_variables']['items']['properties'], 'name')
    paths('result', '', result, 'id', 'reference_ids', 'result_type', 'fields', 'version_or_cohort_note',
          'study_id', 'outcome', 'outcome_result')
    paths('result', 'fields/', result['fields']['properties'])
    paths('result', 'outcome_result/', outcome, 'availability', 'protocol_agreement', 'groups', 'estimate_basis',
          'larger_value_favours', 'timing', 'quantities')
    paths('result', 'outcome_result/groups/0/', outcome['groups']['items']['properties'], 'group_id')
    paths('result', 'outcome_result/timing/', outcome['timing']['anyOf'][0]['properties'])
    paths('result', 'outcome_result/quantities/0/', outcome['quantities']['items']['properties'])
    paths('result', 'outcome_result/precision/', outcome['precision']['anyOf'][0]['properties'])


def test_every_exported_study_value_has_a_working_correction():
    from canary import claim_envelopes, contribution_editions

    data = shared_studies()
    first = data['studies'][0]
    first['characteristics'].update(design=field('Trial'), population=field('Adults'),
                                    sample_size=field('40'), funding=field('University'))
    first['registrations'] = [{'registry': 'nct', 'registry_name': None, 'number': 'NCT01234567',
                               'passage_ids': ['R1-p1']}]
    first['reports'][0]['identifiers'] = {'doi': '10.1000/example', 'openalex': 'W123', 'pmid': '123'}
    data['study_results'][0]['outcome'] = {'name': 'Strength'}

    def sent(payload):
        study = contribution_editions._exported(payload['studies'][0])
        results = contribution_editions._exported(payload['study_results'])
        outcomes, _ = claim_envelopes._shared_outcomes([], results)
        keys = {'S1': claim_envelopes.study_key(study), 'S2': 'pmid:456'}
        return claim_envelopes.study_record(study, keys, claim_envelopes.Values(True), outcomes)

    def leaves(node, prefix=''):
        if isinstance(node, (list, dict)) and node:
            for key, value in (enumerate(node) if isinstance(node, list) else node.items()):
                yield from leaves(value, f'{prefix}/{key}')
        else:
            yield prefix, node

    identifiers = {'/sharing/0/study_id', '/sharing/0/outcomes/0/outcome/name',
                   '/identifiers/reports/0/main', '/identifiers/reports/0/source_ids/0',
                   '/identifiers/reports/0/doi', '/identifiers/reports/0/openalex', '/identifiers/reports/0/pmid'}
    before = dict(leaves(sent(data)))
    covered = set()
    shared = 'study:S1/shared_with/0/outcomes/0/'
    for path, value in [
        ('study:S1/registrations/0/number', 'NCT07654321'),
        ('study:S1/characteristics/design', field('Cohort')),
        ('study:S1/characteristics/population', field('Older adults')),
        ('study:S1/characteristics/sample_size', field('41')),
        ('study:S1/characteristics/funding', field('Foundation')),
        ('study:S1/shared_with/0/shares', 'datasets'),
        ('result:SR1/outcome_result/time_point', field('48 hours')),
        (shared + 'analysis_population', 'per_protocol'),
        (shared + 'shared', 3), (shared + 'size', 41), (shared + 'other_size', 42),
    ]:
        updated, _ = value_corrections.apply(data, correction('value:' + path, value, revised()), HELD)
        after = dict(leaves(sent(updated)))
        if path.endswith('/shares'):
            assert after['/sharing/0/shares'] == 'data'
        assert after.keys() == before.keys(), path
        changed = {key for key in before if after[key] != before[key]}
        assert changed, path
        covered.update(changed)
    assert before.keys() - identifiers == covered


def test_correcting_what_studies_share_checks_the_link_and_evidence():
    data = shared_studies()
    name = 'value:study:S1/shared_with/0/shares'
    decision = correction(name, 'datasets', revised())
    for bad, error in [(dict(decision, evidence=[]), 'cite a passage'),
                       (correction(name, 'unknown', revised()), 'shape'),
                       (correction(name, 'datasets', []), 'missing C1')]:
        with pytest.raises(ValueError, match=error):
            value_corrections.apply(data, bad, HELD)
    links = data['studies'][0]['shared_with']
    links.append(dict(links[0], shares='datasets'))
    with pytest.raises(ValueError, match='duplicate_shared_link'):
        value_corrections.apply(data, decision, HELD)


@pytest.mark.parametrize('field,reverse,value', [('size', 'other_size', 49), ('other_size', 'size', 50),
                                                ('analysis_population', 'analysis_population', 'per_protocol'),
                                                ('shared', 'shared', 3)])
def test_matching_shared_counts_change_together(field: str, reverse: str, value: str | int) -> None:
    from copy import deepcopy

    data = shared_studies()
    first, second = data['studies']
    second['shared_with'] = [dict(deepcopy(first['shared_with'][0]), study_id='S1')]
    second['shared_with'][0]['outcomes'][0]['outcome'] = '  STRENGTH '
    prefix = 'shared_with/0/outcomes/0/'
    decision = correction('value:study:S2/' + prefix + field, value, [])
    with pytest.raises(ValueError, match='missing C1'):
        value_corrections.apply(data, decision, HELD)
    decision['correction']['claims'] = revised()
    updated, change = value_corrections.apply(data, decision, HELD)
    assert change['paired'] == {'id': 'S1', 'field': prefix + reverse}
    for row, name in zip(updated['studies'], [reverse, field]):
        assert row['shared_with'][0]['outcomes'][0][name] == value


@pytest.mark.parametrize('field,value', [('shared', 41.0), ('size', 1.0), ('other_size', 1.0)])
def test_integral_json_corrections_cannot_exceed_either_size(field: str, value: float) -> None:
    name = 'value:study:S1/shared_with/0/outcomes/0/' + field
    with pytest.raises(ValueError, match='shared_count_exceeds_size'):
        value_corrections.apply(shared_studies(), correction(name, value, revised()), HELD)


def test_unreported_populations_do_not_identify_the_same_observation() -> None:
    from copy import deepcopy

    data = shared_studies()
    first, second = data['studies']
    first['shared_with'][0]['outcomes'][0]['analysis_population'] = 'not_reported'
    second['shared_with'] = [dict(deepcopy(first['shared_with'][0]), study_id='S1')]
    decision = correction('value:study:S1/shared_with/0/outcomes/0/shared', 3.0, revised())
    updated, change = value_corrections.apply(data, decision, HELD)
    assert 'paired' not in change
    assert updated['studies'][1] == second
    assert type(change['new']) is int


def test_correct_each_unreported_population_without_changing_the_other_study() -> None:
    from copy import deepcopy

    data = shared_studies()
    first, second = data['studies']
    first['shared_with'][0]['outcomes'][0]['analysis_population'] = 'not_reported'
    second['shared_with'] = [dict(deepcopy(first['shared_with'][0]), study_id='S1')]
    path = '/shared_with/0/outcomes/0/analysis_population'
    one = correction('value:study:S1' + path, 'per_protocol', revised())
    partial, _ = value_corrections.apply(data, one, HELD)
    assert partial['studies'][1] == second
    conflict = correction('value:study:S2' + path, 'as_treated', [])
    with pytest.raises(ValueError, match='shared_populations_differ'):
        value_corrections.apply(partial, conflict, HELD)
    two = correction('value:study:S2' + path, 'per_protocol', [])
    updated, _ = value_corrections.apply(partial, two, HELD)
    assert all(s['shared_with'][0]['outcomes'][0]['analysis_population'] == 'per_protocol'
               for s in updated['studies'])


def test_a_studys_allocation_and_whether_a_result_compares_randomised_arms_are_corrected_and_added():
    claims = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    allocation = {'value': 'non_randomised', 'basis': 'Assigned by clinic.', 'passage_ids': ['R1-p2']}
    corrected, change = value_corrections.apply(payload(), correction('value:study:S1/characteristics/allocation',
                                                                        allocation, claims), HELD)
    assert corrected['studies'][0]['characteristics']['allocation'] == allocation and change['new'] == allocation
    with pytest.raises(ValueError, match='shape of this field'):
        value_corrections.apply(payload(), correction('value:study:S1/characteristics/allocation',
                                                      dict(allocation, value='random'), claims), HELD)
    corrected, change = value_corrections.apply(payload(), correction('value:result:SR1/compares_randomised_arms', 'no',
                                                                        claims), HELD)
    assert corrected['study_results'][0]['compares_randomised_arms'] == 'no' and change['old'] is None
    with pytest.raises(ValueError, match='must cite a passage'):
        value_corrections.apply(payload(), dict(correction('value:result:SR1/compares_randomised_arms', 'no', claims),
                                                evidence=[]), HELD)
    form = value_corrections.field_form(payload(), 'value:result:SR1/compares_randomised_arms', HELD)
    assert form['kind'] == 'arms' and form['schema'] == {'anyOf': [{'type': 'string', 'enum': ['yes', 'no', 'unclear']},
                                                                   {'type': 'null'}]}


def test_an_absent_randomised_arms_flag_can_be_corrected_to_null_and_an_unheld_allocation_passage_is_refused():
    claims = [{'claim_id': 'C1', 'outcome': 'unchanged', 'text': None}]
    corrected, change = value_corrections.apply(payload(), correction('value:result:SR1/compares_randomised_arms', None,
                                                                        claims), HELD)
    assert 'compares_randomised_arms' in corrected['study_results'][0] and corrected['study_results'][0]['compares_randomised_arms'] is None
    with pytest.raises(ValueError, match='already sent'):
        value_corrections.apply(corrected, correction('value:result:SR1/compares_randomised_arms', None, claims), HELD)
    with pytest.raises(ValueError, match='undeclared_study_report'):
        value_corrections.apply(payload(), correction('value:study:S1/characteristics/allocation',
                                                      {'value': 'randomised', 'basis': 'b', 'passage_ids': ['R9-p1']}, claims),
                                dict(HELD, **{'R9-p1': {'id': 'R9-p1', 'reference_id': 'R9'}}))
