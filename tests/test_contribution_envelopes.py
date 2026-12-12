import json

import pytest

from canary.contribution_envelopes import prepare, preview


def edition():
    return {'claims': [{'id': 'c1', 'uncertainty': 'low'}, {'id': 'c2', 'uncertainty': 'high'}],
            'evidence': [{'id': 'e1'}],
            'sources': [{'id': sid, 'locator': json.dumps({'reference_id': 'W2'})} for sid in ('s1', 's2')],
            'method_metadata': {'id_map': {'claims': {'C1': 'c1', 'C2': 'c2', 'C3': 'c3'}, 'evidence': {'E-X': 'e1'}}}}


def stored():
    return {'claims': [{'claim_id': 'C1', 'envelope': {
                'provenance': {'evidence_ids': ['E-X.1~1', 'E-X.3', 'E-X'], 'source_ids': ['W2']}}},
            {'claim_id': 'C2', 'envelope': None}, {'claim_id': 'C3', 'envelope': None}],
            'studies': [{'id': 'pmid:1', 'identifiers': {'reports': [{'source_ids': ['W2']}]}}]}


def test_mapping_uses_the_edition_and_leaves_the_stored_ids_alone():
    original, envelopes = edition(), stored()
    mapped = prepare(original, envelopes)
    expected = {'evidence_ids': ['e1'], 'source_ids': ['s1', 's2']}
    assert mapped['claims'][0]['envelope']['provenance'] == expected
    assert mapped['studies'][0]['identifiers']['reports'][0]['source_ids'] == expected['source_ids']
    assert mapped['claims'][1:] == original['claims'][1:]
    assert preview(json.dumps(original).encode(), envelopes)['claims']['C1']['id'] == 'c1'
    assert (original, envelopes) == (edition(), stored())


@pytest.mark.parametrize('missing', ['E-X.1~1', 'W2', 'C1', 'W3'])
def test_unresolved_references_stop_preparation_and_name_the_missing_id(missing):
    doc, rows = edition(), stored()
    if missing == 'E-X.1~1':
        doc['evidence'] = []
    elif missing == 'C1':
        doc['claims'] = []
    elif missing == 'W2':
        doc['sources'] = []
    else:
        rows['studies'][0]['identifiers']['reports'][0]['source_ids'] = [missing]
    with pytest.raises(ValueError, match=missing):
        prepare(doc, rows)
    assert missing in preview(json.dumps(doc).encode(), rows)['error']
