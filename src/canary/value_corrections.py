"""Corrections to a value the contribution sends, recorded as review decisions after the run is sealed."""
from copy import deepcopy
import re
from typing import Any

import jsonschema

from .coverage_protocol import arr, enum, obj

SUBJECT = re.compile(r'value:(?P<record>result|study):(?P<id>[^/\s]+)(?P<path>(?:/[^/\s]+)+)')
SUBJECT_SCHEMA_PATTERN = r'^value:(result|study):[^/\s]+(/[^/\s]+)+$'
OUTCOMES = ('revised', 'unchanged', 'withdrawn')
_INDEX = r'[0-9]+'
_VALUES = {
    'result': [r'outcome_result/(qualitative|time_point|effect_measure|estimate)',
               r'outcome_result/precision(/(level|low|high|number|text))?',
               rf'outcome_result/groups/{_INDEX}/(value|standard_deviation|denominator)', r'fields/[^/]+'],
    'study': [r'characteristics/[^/]+', rf'groups/{_INDEX}/(description|sample_size)', rf'planned_variables/{_INDEX}/value']}
_COUNTS = {'study': [r'subject_count', rf'shared_with/{_INDEX}/outcomes/{_INDEX}/(shared|size|other_size)']}
_REGISTRATIONS = {'study': [rf'registrations/{_INDEX}/(registry|registry_name|number)']}
_SKIPPED = ('document_versions', 'calculation_check', 'number_fits', 'identifiers')
_POINTERS = ('claims', 'study_results', 'withheld_claims', 'withheld_evidence', 'withheld_study_results', 'claim_revisions',
             'independent_audit', 'verification', 'history_manifest', 'audit_basis')


def schema() -> dict[str, Any]:
    """The correction carried by a decision whose subject is value:result:ID/PATH or value:study:ID/PATH."""
    claim = obj({'claim_id': {'type': 'string', 'pattern': r'\S'}, 'outcome': enum(*OUTCOMES),
                 'text': {'type': ['string', 'null']}})
    return obj({'value': {}, 'claims': arr(claim)})


def validate(decision: dict) -> None:
    """Raise ValueError when a value correction cannot be recorded, whatever the run holds."""
    subject = str(decision.get('subject_id') or decision.get('subject') or '')
    if not SUBJECT.fullmatch(subject):
        raise ValueError('A value correction names its field as value:result:ID/PATH or value:study:ID/PATH')
    correction = decision.get('correction')
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(correction))
    if error is not None:
        raise ValueError('Invalid value correction at ' + error.json_path + ': ' + error.message[:160])
    named = [c['claim_id'] for c in correction['claims']]
    if len(set(named)) != len(named):
        raise ValueError('A value correction names each claim once')
    for claim in correction['claims']:
        revised = claim['outcome'] == 'revised'
        if revised != (isinstance(claim['text'], str) and bool(claim['text'].strip())):
            raise ValueError(f"Claim {claim['claim_id']}: a revised claim gives its corrected text, and only a revised one")


def target(subject: str) -> tuple[str, str, list[str]]:
    """The record kind, record ID and path a value correction names."""
    found = SUBJECT.fullmatch(subject)
    if found is None:
        raise ValueError('Not a value correction subject: ' + subject)
    return found['record'], found['id'], found['path'].strip('/').split('/')


def _session(node):
    """A sent value or record in the shape the research session records, so the extraction checks apply."""
    if isinstance(node, list):
        return [_session(item) for item in node]
    if not isinstance(node, dict):
        return node
    found = {}
    for key, value in node.items():
        if key in _SKIPPED:
            continue
        found['passage_ids' if key == 'paragraph_ids' else key] = _session(value)
    if 'value' in found and 'passage_ids' in found and 'state' not in found and 'name' not in found:
        found['text'] = found.pop('value')
    return found


def _kind(record: str, path: str) -> str | None:
    for kind, table in (('value', _VALUES), ('count', _COUNTS), ('registration', _REGISTRATIONS)):
        if any(re.fullmatch(pattern, path) for pattern in table.get(record, [])):
            return kind
    if record == 'result' and path == 'outcome_result/precision/kind':
        return 'precision_kind'
    return None


def _shape(kind: str, path: str, value: Any) -> None:
    from .coverage_protocol import _precision_schema, _state_schema, _value_schema
    from .study_table import PRECISION_KINDS, REGISTRIES
    field = obj({'text': {'type': 'string'}, 'passage_ids': arr({'type': 'string'})})
    shapes = {'value': {'anyOf': [_value_schema(), field, _state_schema()]},
              'count': {'anyOf': [{'type': 'integer', 'minimum': 0}, {'type': 'null'}]},
              'precision_kind': enum(*PRECISION_KINDS)}
    if kind == 'value' and path == 'outcome_result/precision':
        shape = _precision_schema(_value_schema())
    elif kind == 'registration':
        shape = {'registry': enum(*REGISTRIES), 'registry_name': {'type': ['string', 'null']},
                 'number': {'type': 'string', 'pattern': r'\S'}}[path.rsplit('/', 1)[1]]
    else:
        shape = shapes[kind]
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(shape).iter_errors(_session(value)))
    if error is not None:
        raise ValueError('The corrected value does not have the shape of this field: ' + error.message[:160])


def _locate(record: dict, path: list[str]) -> tuple[Any, str | int]:
    parent: Any = record
    for step in path[:-1]:
        parent = _step(parent, step)
    last = path[-1]
    key: str | int = int(last) if isinstance(parent, list) and last.isdigit() else last
    if isinstance(parent, list) and not (isinstance(key, int) and key < len(parent)) or \
            isinstance(parent, dict) and key not in parent or not isinstance(parent, (dict, list)):
        raise ValueError('The corrected field does not exist in the sent record: ' + '/'.join(path))
    return parent, key


def _step(node: Any, step: str) -> Any:
    if isinstance(node, list) and step.isdigit() and int(step) < len(node):
        return node[int(step)]
    if isinstance(node, dict) and step in node and isinstance(node[step], (dict, list)):
        return node[step]
    raise ValueError('The corrected field does not exist in the sent record: ' + step)


def _passages(payload: dict) -> dict[str, dict]:
    return {p['id']: {'reference_id': p.get('reference_id', p.get('source_id'))}
            for p in payload.get('passages', []) if isinstance(p, dict) and isinstance(p.get('id'), str)}


def _issues(payload: dict, record: str, identifier: str) -> list[tuple]:
    from .study_table import issues, result_issues
    studies = _session(payload.get('studies', []))
    passages = _passages(payload)
    if record == 'result':
        results = [r for r in _session(payload.get('study_results', [])) if r.get('id') == identifier]
        found = result_issues(results, studies, versions=None, passages=passages)
    else:
        references = {r.get('reference_id'): {} for s in studies for r in s.get('reports', []) if isinstance(r, dict)}
        found = [i for i in issues(studies, references=references, passages=passages, reviews=[], plan=None)
                 if i.get('study_id') == identifier or identifier in i.get('study_ids', [])]
    return sorted(repr(sorted(i.items())) for i in found)


def linked_claims(payload: dict, record: str, identifier: str) -> list[str]:
    """The claims a correction must answer for: those using the result, or any result of the study."""
    results = {identifier} if record == 'result' else {
        r.get('id') for r in payload.get('study_results', []) if isinstance(r, dict) and r.get('study_id') == identifier}
    return [c['id'] for c in payload.get('claims', []) if set(c.get('study_result_ids') or []) & results]


def pointers(payload: dict, claim: str) -> list[str]:
    """Where anything the contribution still sends points at a claim, other than the claim and its results."""
    found = []
    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                if key.endswith('claim_ids') and isinstance(value, list) and claim in value or \
                        key.endswith('claim_id') and value == claim:
                    found.append(path + '/' + key)
                elif not (path == '' and key in _POINTERS):
                    walk(value, path + '/' + key)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f'{path}/{index}')
    walk(payload, '')
    return found


def apply(payload: dict, decision: dict) -> tuple[dict, dict]:
    """The payload with one correction applied, checked as an extracted value is, and what it changed.

    Raises ValueError when the field cannot be corrected, the value fails a check the original passed, the claims
    linked to the record are not each answered, or a withdrawn claim is still pointed at."""
    subject = decision.get('subject_id') or decision['subject']
    record, identifier, path = target(subject)
    correction = decision['correction']
    joined = '/'.join(path)
    kind = _kind(record, joined)
    if kind is None:
        raise ValueError('Canary cannot correct this field: ' + joined)
    _shape(kind, joined, correction['value'])
    collection = 'study_results' if record == 'result' else 'studies'
    rows = [r for r in payload.get(collection, []) if isinstance(r, dict) and r.get('id') == identifier]
    if len(rows) != 1:
        raise ValueError(f'No single sent {"study result" if record == "result" else "study"} {identifier}')
    known = _passages(payload)
    cited = [pid for pid in _session(correction['value']).get('passage_ids', [])] \
        if isinstance(correction['value'], dict) else []
    missing = [pid for pid in cited if pid not in known]
    if missing:
        raise ValueError('The corrected value cites passages the run does not hold: ' + ', '.join(missing))
    before = _issues(payload, record, identifier)
    corrected = deepcopy(payload)
    row = next(r for r in corrected[collection] if isinstance(r, dict) and r.get('id') == identifier)
    parent, key = _locate(row, path)
    old = deepcopy(parent[key])
    if old == correction['value']:
        raise ValueError('The corrected value is the value already sent')
    parent[key] = deepcopy(correction['value'])
    if kind == 'value' and record == 'result':
        from .study_table import calculation_check
        check = calculation_check(_session(correction['value']))
        if check is not None and check['status'] == 'not_reproduced':
            raise ValueError(f"The corrected calculation does not reproduce its value; Canary computes {check['computed']}")
    added = sorted(set(_issues(corrected, record, identifier)) - set(before))
    if added:
        raise ValueError('The corrected value fails a check the sent value passes: ' + '; '.join(added)[:400])
    linked = linked_claims(payload, record, identifier)
    answered = {c['claim_id']: c for c in correction['claims']}
    if sorted(answered) != sorted(linked):
        left, extra = sorted(set(linked) - set(answered)), sorted(set(answered) - set(linked))
        raise ValueError('The correction must answer for each claim using this record'
                         + (': missing ' + ', '.join(left) if left else '') + (': not linked ' + ', '.join(extra) if extra else ''))
    withdrawn = {c for c, a in answered.items() if a['outcome'] == 'withdrawn'}
    for claim in corrected.get('claims', []):
        if answered.get(claim['id'], {}).get('outcome') == 'revised':
            claim['text'] = answered[claim['id']]['text']
    corrected['claims'] = [c for c in corrected.get('claims', []) if c['id'] not in withdrawn]
    for claim in sorted(withdrawn):
        held = pointers(corrected, claim)
        if held:
            raise ValueError(f'Claim {claim} cannot be withdrawn while {", ".join(held)} still points at it')
    change = {'record': record, 'id': identifier, 'field': joined, 'old': old, 'new': deepcopy(correction['value']),
              'claims': [{'claim_id': c, 'outcome': answered[c]['outcome'], 'text': answered[c]['text']} for c in linked]}
    return corrected, change
