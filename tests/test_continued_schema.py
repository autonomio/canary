"""A run continued on a later release keeps accepting the records it wrote under the schema it started with."""
from copy import deepcopy
import hashlib
import json

from jsonschema import Draft202012Validator
import pytest

from canary import audit_validation, corrections, coverage_protocol as protocol, dashboard
from canary.coverage_runtime import write
from test_corrections import audit_for, prepared, response


def example(schema):
    """The simplest value the schema accepts, with one record in every list."""
    if 'anyOf' in schema:
        return example(schema['anyOf'][0])
    if 'enum' in schema:
        return schema['enum'][0]
    kind = schema.get('type')
    kind = kind[0] if isinstance(kind, list) else kind
    if kind == 'object':
        return {name: example(schema['properties'][name]) for name in schema.get('required', [])}
    if kind == 'array':
        return [example(schema['items']) for _ in range(max(1, schema.get('minItems', 0)))]
    return {'string': 'Synthetic', 'integer': schema.get('minimum', 0), 'number': schema.get('minimum', 0),
            'boolean': False, 'null': None}[kind]


def later(schema):
    """The schema as a later release that requires a new field on every claim."""
    result = deepcopy(schema)
    claim = result['properties']['claims']['items']
    claim['properties']['provenance'] = protocol.S
    claim['required'].append('provenance')
    return result


@pytest.fixture
def continued(tmp_path, monkeypatch):
    """A workspace that started on the current release and is now continued by a later one."""
    started = protocol.investigation_schema()
    write(tmp_path / 'investigation-schema.json', started)
    monkeypatch.setattr(protocol, 'investigation_schema', lambda: later(started))
    return tmp_path, started


def test_the_current_investigation_schema_is_listed():
    digest = protocol.schema_digest(protocol.investigation_schema())
    assert digest in protocol.INVESTIGATION_SCHEMAS, (
        f'investigation_schema() changed: add "{digest}" with its release to INVESTIGATION_SCHEMAS, so runs that '
        'start on this release can continue on later ones.')


def test_a_new_run_gets_the_current_schema(tmp_path):
    current = protocol.investigation_schema()
    write(tmp_path / 'investigation-schema.json', current)
    assert protocol.run_investigation_schema(tmp_path) == current
    assert protocol.run_investigation_schema(tmp_path / 'never-started') == current
    assert dashboard.note_earlier_investigation_schema(tmp_path, 'research') is None


def test_an_edited_starting_schema_is_not_trusted(tmp_path):
    loose = protocol.investigation_schema()
    loose['properties']['claims']['items']['required'] = []
    for edited in (loose, {'type': 'object'}, []):
        write(tmp_path / 'investigation-schema.json', edited)
        assert protocol.started_investigation_schema(tmp_path) is None
        assert protocol.run_investigation_schema(tmp_path) == protocol.investigation_schema()
    (tmp_path / 'investigation-schema.json').write_text('{', encoding='utf-8')
    assert protocol.started_investigation_schema(tmp_path) is None


def test_a_continued_run_keeps_records_written_under_its_starting_schema(continued):
    workspace, started = continued
    earlier = example(started)
    assert Draft202012Validator(started).is_valid(earlier) and earlier['claims']
    strict = Draft202012Validator(protocol.investigation_schema())
    shape = Draft202012Validator(protocol.run_investigation_schema(workspace))
    newer_claim = dict(earlier['claims'][0], id='C2', provenance='Synthetic provenance.')
    assert not strict.is_valid(earlier)
    assert shape.is_valid(earlier)
    assert shape.is_valid(dict(earlier, claims=[newer_claim]))
    assert shape.is_valid(dict(earlier, claims=[*earlier['claims'], newer_claim]))
    assert not shape.is_valid(dict(earlier, claims=[dict(newer_claim, kind='rumour')]))
    assert not shape.is_valid(dict(earlier, claims=[dict(newer_claim, unknown='field')]))
    assert not shape.is_valid({key: value for key, value in earlier.items() if key != 'claims'})


def test_a_correction_continuation_keeps_claims_written_under_the_starting_schema(tmp_path, monkeypatch):
    (tmp_path / 'run').mkdir()
    payload, _ = prepared(tmp_path / 'run')
    check = audit_validation.bind(payload, audit_for(payload, 'correction_needed'))
    continued_response = response(payload)
    workspace = tmp_path / 'continued'
    started = protocol.investigation_schema()
    write(workspace / 'investigation-schema.json', started)
    monkeypatch.setattr(protocol, 'investigation_schema', lambda: later(started))
    with pytest.raises(ValueError, match='provenance'):
        corrections.apply(payload, check, continued_response)
    shape = protocol.run_investigation_schema(workspace)
    proposed, _ = corrections.apply(payload, check, continued_response, investigation=shape)
    assert 'provenance' not in proposed['claims'][0]
    assert corrections.schema(1, investigation=shape)['properties']['investigation'] == shape


def test_the_timeline_says_when_a_session_accepts_its_starting_schema(continued):
    workspace, started = continued
    release = protocol.INVESTIGATION_SCHEMAS[protocol.schema_digest(started)]
    assert dashboard.note_earlier_investigation_schema(workspace, 'audit', 1) is None
    text = dashboard.note_earlier_investigation_schema(workspace, 'correction', 2)
    assert text == (f"This run started on Canary {release}. Its correction session still accepts records written "
                    "under that release's investigation schema.")
    assert [(row['phase'], row['event'], row['detail']) for row in dashboard.merged_timeline(workspace)] == [
        ('correction', 'earlier_investigation_schema', text)]


def test_compatible_schema_merges_field_by_field():
    old = protocol.obj({'id': protocol.S, 'kind': protocol.enum('a', 'b'), 'value': protocol.S,
                        'rows': protocol.arr(protocol.obj({'x': protocol.S}))})
    new = protocol.obj({'id': protocol.S, 'kind': protocol.enum('a', 'c'), 'value': protocol.obj({'text': protocol.S}),
                        'rows': protocol.arr(protocol.obj({'x': protocol.S, 'y': protocol.S})), 'z': {'type': 'integer'}})
    shape = Draft202012Validator(protocol.compatible_schema(new, old))
    assert shape.is_valid({'id': '1', 'kind': 'b', 'value': 'v', 'rows': [{'x': '1'}]})
    assert shape.is_valid({'id': '1', 'kind': 'c', 'value': {'text': 'v'}, 'rows': [{'x': '1', 'y': '2'}], 'z': 1})
    assert shape.is_valid({'id': '1', 'kind': 'a', 'value': 'v', 'rows': [{'x': '1'}, {'x': '2', 'y': '3'}]})
    assert not shape.is_valid({'id': '1', 'kind': 'd', 'value': 'v', 'rows': []})
    assert not shape.is_valid({'id': '1', 'kind': 'a', 'value': 'v', 'rows': [], 'extra': 1})
    assert not shape.is_valid({'kind': 'a', 'value': 'v', 'rows': []})
    assert not shape.is_valid({'id': '1', 'kind': 'a', 'value': 1, 'rows': []})
    assert protocol.compatible_schema(new, new) is new


def test_compatible_schema_keeps_list_types_and_differently_typed_enums_whole():
    shape = Draft202012Validator(protocol.compatible_schema({'type': ['number', 'null']},
                                                            {'type': ['number', 'string', 'null']}))
    assert shape.is_valid(1.5) and shape.is_valid(None) and shape.is_valid('text')
    assert not shape.is_valid(True)
    scores = Draft202012Validator(protocol.compatible_schema({'type': 'integer', 'enum': [1, 2]},
                                                             {'type': 'string', 'enum': ['low']}))
    assert scores.is_valid(2) and scores.is_valid('low')
    assert not scores.is_valid('2') and not scores.is_valid(3)


def test_the_current_schema_file_is_listed_and_records_why_a_field_has_no_value(tmp_path):
    current = protocol.investigation_schema()
    write(tmp_path / 'investigation-schema.json', current)
    sha256 = hashlib.sha256((tmp_path / 'investigation-schema.json').read_bytes()).hexdigest()
    assert protocol.INVESTIGATION_SCHEMA_FILES.get(sha256) == protocol.schema_digest(current), (
        f'investigation_schema() changed: add "{sha256}" with its digest to INVESTIGATION_SCHEMA_FILES, so a retained '
        'run started on this release rebuilds its envelopes.')
    assert 'measured_not_reported' in json.dumps(current)
    assert set(protocol.INVESTIGATION_SCHEMAS) <= set(protocol.INVESTIGATION_SCHEMA_FILES.values())
