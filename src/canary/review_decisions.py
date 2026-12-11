from typing import Any

import jsonschema

from .coverage_protocol import arr, enum, obj


def schema() -> dict[str, Any]:
    """Describe the evidence, judgement and participants required for a decision."""
    text = {'type': 'string', 'pattern': r'\S'}
    person = obj({'kind': enum('person'), 'name': text, 'role': text, 'identity': enum('self_declared')})
    software = obj({'kind': enum('software'), 'name': text, 'model_version': text, 'prompt_reference': text})
    actor = {'type':'object', 'if':{'properties':{'kind':{'const':'software'}}},
             'then':software, 'else':person}
    empty = {'type': 'null'}
    optional_actor = {'type':['object','null'], 'if':{'type':'object'}, 'then':actor}
    optional_checker = {'type':['object','null'], 'if':{'type':'object'}, 'then':person}
    result = obj({'subject': text, 'judgement': text, 'status': enum('proposed', 'accepted', 'modified', 'rejected'),
                  'reason': text, 'evidence': dict(arr(text), minItems=1),
                  'proposed_by': optional_actor, 'decided_by': optional_actor, 'checked_by': optional_checker})
    result['properties']['subject_id'] = text
    rules = []
    for prefix, field, pattern, carried, _ in _assessed():
        result['properties'][field] = carried()
        named = {'type': 'string', 'pattern': pattern}
        rules.extend([{'if': {'properties': {'subject': {'pattern': '^' + prefix}}, 'required': ['subject'],
                              'not': {'required': ['subject_id']}},
                       'then': {'required': ['subject_id']}},
                      {'if': {'properties': {'subject_id': {'pattern': '^' + prefix}}, 'required': ['subject_id']},
                       'then': {'required': [field], 'properties': {'subject_id': named}}},
                      {'if': {'required': [field]},
                       'then': {'required': ['subject_id'], 'properties': {'subject_id': named}}},
                      {'if': {'required': [field], 'not': {'properties': {'status': {'const': 'proposed'}}}},
                       'then': {'properties': {'decided_by': person}}}])
    result.update({'if': {'properties': {'status': {'const': 'proposed'}}},
                   'then': {'properties': {'proposed_by': actor, 'decided_by': empty}},
                   'else': {'properties': {'decided_by': actor}},
                   'allOf': rules})
    return result


def _assessed() -> list[tuple]:
    """Each kind of recorded assessment: its subject prefix, the field that carries it, its subject pattern, its
    schema and its validator."""
    from . import (assessments, certainty, claim_envelopes, discussion, investigations, measurement, missing_results,
                   value_corrections)
    return [('bias:', 'assessment', assessments.SUBJECT_SCHEMA_PATTERN, assessments.schema, assessments.validate),
            ('certainty:', 'certainty', certainty.SUBJECT_SCHEMA_PATTERN, certainty.schema, certainty.validate),
            ('missing:', 'missing_results', missing_results.SUBJECT_SCHEMA_PATTERN, missing_results.schema,
             missing_results.validate),
            ('discussion:', 'discussion', '^' + discussion.SUBJECT + '$', discussion.schema, discussion.validate),
            ('investigation:', 'investigation', investigations.SUBJECT_SCHEMA_PATTERN, investigations.schema, investigations.validate),
            ('value:', 'correction', value_corrections.SUBJECT_SCHEMA_PATTERN, value_corrections.schema,
             value_corrections.validate),
            ('envelope:', 'envelope', claim_envelopes.SUBJECT_SCHEMA_PATTERN, claim_envelopes.schema, claim_envelopes.validate),
            ('measurement:', 'measurement', measurement.SUBJECT_SCHEMA_PATTERN, measurement.schema, measurement.validate)]


def validate(decision: object) -> None:
    """Raise ValueError if a decision cannot be recorded under the shared schema."""
    if isinstance(decision, dict):
        subject = str(decision.get('subject_id') or decision.get('subject') or '')
        for prefix, field, _, _, check in _assessed():
            if subject.startswith(prefix) or field in decision:
                check(decision)
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(decision))
    if error is not None:
        raise ValueError('Invalid review decision at ' + error.json_path + ': ' + error.message[:160])
    from .disclosures import validate as disclosure
    disclosure(decision)
