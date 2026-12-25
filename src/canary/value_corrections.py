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
               rf'outcome_result/groups/{_INDEX}/(value|events|standard_deviation|denominator)',
               r'outcome_result/timing/value', rf'outcome_result/quantities/{_INDEX}/(value|low|high)', r'fields/[^/]+'],
    'study': [r'characteristics/[^/]+', rf'groups/{_INDEX}/(description|sample_size)', rf'planned_variables/{_INDEX}/value']}
_COUNTS = {'study': [r'subject_count', rf'shared_with/{_INDEX}/outcomes/{_INDEX}/(shared|size|other_size)']}
_REGISTRATIONS = {'study': [rf'registrations/{_INDEX}/(registry|registry_name|number)']}
_LABELS = {'result': [r'outcome_result/outcome_kind', rf'outcome_result/groups/{_INDEX}/role',
                      r'outcome_result/timing/(unit|from|from_other)',
                      rf'outcome_result/quantities/{_INDEX}/(kind|subject|statistic|unit|analysis_population)']}
_SKIPPED = ('document_versions', 'calculation_check', 'number_fits', 'identifiers')
_POINTERS = ('claims', 'study_results', 'withheld_claims', 'withheld_evidence', 'withheld_study_results', 'claim_revisions',
             'independent_audit', 'verification', 'history_manifest', 'audit_basis')


def schema() -> dict[str, Any]:
    """The correction carried by a decision whose subject is value:result:ID/PATH or value:study:ID/PATH."""
    claim = obj({'claim_id': {'type': 'string', 'pattern': r'\S'}, 'outcome': enum(*OUTCOMES),
                 'text': {'type': ['string', 'null']}})
    entry = obj({'index': {'type': 'integer', 'minimum': 1}, 'outcome': enum('revised', 'unchanged'),
                 'text': {'type': ['string', 'null']}})
    found = obj({'value': {}, 'claims': arr(claim), 'summary': arr(entry)})
    found['required'] = ['value', 'claims']
    return found


def summary_entries(payload: dict, claims: list[str]) -> list[int]:
    """The executive summary entries, numbered from 1, that cite any of `claims`."""
    rows = payload.get('executive_summary')
    return [index for index, row in enumerate(rows if isinstance(rows, list) else [], 1)
            if isinstance(row, dict) and set(row.get('claim_ids') or []) & set(claims)]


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
    indexes = [e['index'] for e in correction.get('summary', [])]
    if len(set(indexes)) != len(indexes):
        raise ValueError('A value correction names each executive summary entry once')
    for entry in correction.get('summary', []):
        revised = entry['outcome'] == 'revised'
        if revised != (isinstance(entry['text'], str) and bool(entry['text'].strip())):
            raise ValueError(f"Summary entry {entry['index']}: a revised entry gives its corrected text, and only a revised one")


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
    if 'value' in found and 'passage_ids' in found and 'state' not in found and 'name' not in found and 'basis' not in found:
        found['text'] = found.pop('value')
    return found


def _kind(record: str, path: str) -> str | None:
    if record == 'study' and path == 'characteristics/allocation':
        return 'allocation'
    if record == 'result' and path == 'compares_randomised_arms':
        return 'arms'
    for kind, table in (('value', _VALUES), ('count', _COUNTS), ('registration', _REGISTRATIONS), ('label', _LABELS)):
        if any(re.fullmatch(pattern, path) for pattern in table.get(record, [])):
            return kind
    if record == 'study' and re.fullmatch(rf'shared_with/{_INDEX}/shares', path):
        return 'shares'
    if record == 'study' and re.fullmatch(rf'shared_with/{_INDEX}/outcomes/{_INDEX}/analysis_population', path):
        return 'population'
    if record == 'result' and path == 'outcome_result/precision/kind':
        return 'precision_kind'
    if record == 'result' and path in ('outcome_result/timing', 'outcome_result/quantities'):
        return 'label'
    return None


def _label_schema(path: str) -> dict:
    """The shape the extraction gives a classifying field of a result, such as a group's role or a quantity's unit, or
    the whole typed time point or list of quantities, each value of which may also be a cited text."""
    from .coverage_protocol import _quantities_schema, _timing_schema, _value_schema, investigation_schema
    if path in ('outcome_result/timing', 'outcome_result/quantities'):
        value = {'anyOf': [_value_schema(), obj({'text': {'type': 'string'}, 'passage_ids': arr({'type': 'string'})})]}
        return _timing_schema(value) if path.endswith('timing') else _quantities_schema(value)
    node = investigation_schema()['properties']['study_results']['items']['properties']['outcome_result']['anyOf'][0]
    for part in path.split('/')[1:]:
        if 'anyOf' in node:
            node = node['anyOf'][0]
        node = node['items'] if node.get('type') == 'array' else node['properties'][part] if not part.isdigit() else node
    return node


def _field_schema(record: str, kind: str, path: str) -> dict:
    """The shape the extraction gives this field; a result value may also be a cited text saved before calculations."""
    from .coverage_protocol import ALLOCATIONS, RANDOMISED_ARMS, _precision_schema, _state_schema, _value_schema
    from .study_table import ANALYSIS_POPULATIONS, PRECISION_KINDS, REGISTRIES, SUBJECTS
    field = obj({'text': {'type': 'string'}, 'passage_ids': arr({'type': 'string'})})
    if kind == 'count':
        return {'anyOf': [{'type': 'integer', 'minimum': 0}, {'type': 'null'}]}
    if kind == 'shares':
        return enum(*SUBJECTS[:-1])
    if kind == 'population':
        return enum(*ANALYSIS_POPULATIONS)
    if kind == 'precision_kind':
        return enum(*PRECISION_KINDS)
    if kind == 'label':
        return _label_schema(path)
    if kind == 'allocation':
        return obj({'value': enum(*ALLOCATIONS), 'basis': {'type': 'string'}, 'passage_ids': arr({'type': 'string'})})
    if kind == 'arms':
        return {'anyOf': [enum(*RANDOMISED_ARMS), {'type': 'null'}]}
    if kind == 'registration':
        return {'registry': enum(*REGISTRIES), 'registry_name': {'type': ['string', 'null']},
                'number': {'type': 'string', 'pattern': r'\S'}}[path.rsplit('/', 1)[1]]
    if record == 'study' or re.fullmatch(r'outcome_result/(qualitative|time_point|effect_measure)', path):
        return {'anyOf': [field, _state_schema(), {'type': 'null'}]}
    if path.startswith('fields/'):
        return {'anyOf': [field, {'type': 'null'}]}
    value = {'anyOf': [_value_schema(), field]}
    return _precision_schema(value) if path == 'outcome_result/precision' else value


def _shape(record: str, kind: str, path: str, value: Any) -> None:
    error = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(_field_schema(record, kind, path)).iter_errors(value))
    if error is not None:
        raise ValueError('The corrected value does not have the shape of this field: ' + error.message[:160])


def _cites(node: Any) -> list[str]:
    if isinstance(node, list):
        return [pid for item in node for pid in _cites(item)]
    if not isinstance(node, dict):
        return []
    own = [pid for pid in node.get('passage_ids', []) if isinstance(pid, str)] \
        if isinstance(node.get('passage_ids'), list) else []
    return own + [pid for key, value in node.items() if key != 'passage_ids' for pid in _cites(value)]


def _calculations(node: Any) -> list[dict]:
    if isinstance(node, list):
        return [found for item in node for found in _calculations(item)]
    if not isinstance(node, dict):
        return []
    own = [node] if node.get('origin') == 'calculated' else []
    return own + [found for value in node.values() for found in _calculations(value)]


ADDABLE = rf'outcome_result/(outcome_kind|timing|quantities|groups/{_INDEX}/(role|events))|compares_randomised_arms|characteristics/allocation'


def _locate(record: dict, path: list[str], *, adding: bool = False) -> tuple[Any, str | int]:
    """The container holding the field at `path` and its key; with `adding`, a field its record predates, such as a
    group's events in a result saved before groups recorded them, is located where it would be."""
    parent: Any = record
    for step in path[:-1]:
        parent = _step(parent, step)
    last = path[-1]
    key: str | int = int(last) if isinstance(parent, list) and last.isdigit() else last
    if isinstance(parent, list) and not (isinstance(key, int) and key < len(parent)) or \
            isinstance(parent, dict) and key not in parent and not adding or not isinstance(parent, (dict, list)):
        raise ValueError('The corrected field does not exist in the sent record: ' + '/'.join(path))
    return parent, key


def _step(node: Any, step: str) -> Any:
    if isinstance(node, list) and step.isdigit() and int(step) < len(node):
        return node[int(step)]
    if isinstance(node, dict) and step in node and isinstance(node[step], (dict, list)):
        return node[step]
    raise ValueError('The corrected field does not exist in the sent record: ' + step)


def held_passages(payload: dict, workspace=None) -> dict[str, dict]:
    """The passages a correction may cite: those the contribution quotes, and the run's own passages that still match
    their source text."""
    found = {}
    def walk(node):
        if isinstance(node, dict):
            for item in node.get('verbatims', []) if isinstance(node.get('verbatims'), list) else []:
                if isinstance(item, dict) and isinstance(item.get('id'), str):
                    found[item['id']] = item
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(payload)
    if workspace is not None:
        from pathlib import Path
        from . import jsonl
        root = Path(workspace)
        references = {r['id']: r for r in payload.get('references', []) if isinstance(r, dict) and r.get('text_file')}
        texts = {}
        for path in sorted((root / 'passages').glob('*.jsonl')):
            for row in jsonl.records(path):
                reference = references.get(row.get('reference_id'))
                if reference is None or row.get('id') in found:
                    continue
                if row['reference_id'] not in texts:
                    source = root / reference['text_file']
                    texts[row['reference_id']] = source.read_text(encoding='utf-8') if source.is_file() else ''
                start, end = row.get('start'), row.get('end')
                if type(start) is int and type(end) is int and texts[row['reference_id']][start:end] == row.get('text'):
                    found[row['id']] = row
    return found


WARNINGS = ('proportion_disagrees_with_counts',)


def _issues(payload: dict, record: str, identifier: str, held: dict[str, dict]) -> set[str]:
    from .study_table import STATED_POPULATIONS, issues, result_issues
    studies = _session(payload.get('studies', []))
    passages = {pid: {'reference_id': row.get('reference_id')} for pid, row in held.items()}
    if record == 'result':
        results = [r for r in _session(payload.get('study_results', [])) if r.get('id') == identifier]
        found = result_issues(results, studies, versions=None, passages=passages)
    else:
        references = {r.get('reference_id'): {} for s in studies for r in s.get('reports', []) if isinstance(r, dict)}
        found = [i for i in issues(studies, references=references, passages=passages, reviews=[], plan=None)
                 if i.get('study_id') == identifier or identifier in i.get('study_ids', [])]
    keys = set()
    for issue in found:
        if issue['kind'] in WARNINGS:
            continue
        if issue['kind'] == 'shared_population_unstated':
            pair = {k: v for k, v in issue.items() if k != 'analysis_populations'}
            for side, populations in issue['analysis_populations'].items():
                if any(p not in STATED_POPULATIONS for p in populations):
                    keys.add(repr(sorted(dict(pair, unstated_side=side).items())))
        else:
            keys.add(repr(sorted(issue.items())))
    return keys


def linked_claims(payload: dict, record: str, identifier: str) -> list[str]:
    """The claims a correction must answer for: those using the result, or any result of the study."""
    results = {identifier} if record == 'result' else {
        r.get('id') for r in payload.get('study_results', []) if isinstance(r, dict) and r.get('study_id') == identifier}
    return [c['id'] for c in payload.get('claims') or [] if isinstance(c, dict) and isinstance(c.get('id'), str)
            and isinstance(c.get('study_result_ids'), list) and set(c['study_result_ids']) & results]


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


def _reciprocal(studies: list[dict], row: dict, path: list[str]) -> tuple[dict, list[str]] | None:
    """Find the matching copy of the same observation, reversing the two study sizes."""
    from .study_table import STATED_POPULATIONS, _outcome_name
    link = row['shared_with'][int(path[1])]
    if not isinstance(link, dict):
        return None
    matches = []
    for other in studies:
        if not isinstance(other, dict) or other.get('id') != link.get('study_id') or other is row:
            continue
        for i, back in enumerate(other.get('shared_with') if isinstance(other.get('shared_with'), list) else []):
            if not isinstance(back, dict) or back.get('study_id') != row['id'] or back.get('shares') != link.get('shares'):
                continue
            prefix = ['shared_with', str(i)]
            if path[-1] == 'shares':
                matches.append((other, prefix + ['shares']))
                continue
            entry = link['outcomes'][int(path[3])]
            population = entry.get('analysis_population')
            if population is not None and population not in STATED_POPULATIONS:
                return None
            reverse = {'size': 'other_size', 'other_size': 'size'}
            fields = ('analysis_population', 'shared', 'size', 'other_size')
            for j, candidate in enumerate(back.get('outcomes') or []):
                if _outcome_name(entry.get('outcome')) != _outcome_name(candidate.get('outcome')):
                    continue
                if all(entry.get(k) == candidate.get(reverse.get(k, k)) for k in fields):
                    field = reverse.get(path[-1], path[-1])
                    if field in candidate:
                        matches.append((other, prefix + ['outcomes', str(j), field]))
    return matches[0] if len(matches) == 1 else None


def apply(payload: dict, decision: dict, held: dict[str, dict] | None = None) -> tuple[dict, dict]:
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
    new = _session(correction['value'])
    _shape(record, kind, joined, new)
    if kind == 'count' and new is not None:
        new = int(new)
    collection = 'study_results' if record == 'result' else 'studies'
    rows = [r for r in payload.get(collection, []) if isinstance(r, dict) and r.get('id') == identifier]
    if len(rows) != 1:
        raise ValueError(f'No single sent {"study result" if record == "result" else "study"} {identifier}')
    known = held_passages(payload) if held is None else held
    cited = list(dict.fromkeys(_cites(new)))
    missing = [pid for pid in cited if pid not in known]
    if missing:
        raise ValueError('The corrected value cites passages the run does not hold: ' + ', '.join(missing))
    if kind in ('population', 'shares') and not decision.get('evidence'):
        raise ValueError('A correction to shared studies must cite a passage the run holds')
    if kind == 'arms' and not decision.get('evidence'):
        raise ValueError('A correction to whether a result compares randomised arms must cite a passage the run holds')
    if kind == 'label' and not decision.get('evidence'):
        raise ValueError('A correction to how a result is classified must cite a passage the run holds')
    unheld = [str(pid) for pid in decision.get('evidence') or [] if not isinstance(pid, str) or pid not in known]
    if unheld:
        raise ValueError('A value correction\'s evidence names passages the run holds; it does not hold: ' + ', '.join(unheld))
    if path[0] == 'fields' and new is not None:
        declared = rows[0].get('reference_ids') or []
        if not new.get('passage_ids'):
            raise ValueError('A corrected result field cites the passage it is read from')
        outside = [pid for pid in new['passage_ids'] if known[pid].get('reference_id') not in declared]
        if outside:
            raise ValueError('The corrected result field cites passages outside its reports: ' + ', '.join(outside))
    from .study_table import calculation_check
    for calculated in _calculations(new):
        check = calculation_check(calculated)
        if check is not None and check['status'] == 'not_reproduced':
            raise ValueError(f"The corrected calculation does not reproduce its value; Canary computes {check['computed']}")
    corrected = deepcopy(payload)
    row = next(r for r in corrected[collection] if isinstance(r, dict) and r.get('id') == identifier)
    parent, key = _locate(row, path, adding=bool(re.fullmatch(ADDABLE, joined)))
    old = deepcopy(parent.get(key)) if isinstance(parent, dict) else deepcopy(parent[key])
    if (not isinstance(parent, dict) or key in parent) and _session(old) == new:
        raise ValueError('The corrected value is the value already sent')
    affected = [identifier]
    paired = None
    if path[0] == 'shared_with' and (match := _reciprocal(corrected[collection], row, path)):
        other, reverse = match
        affected.append(other['id'])
        counterpart, field = _locate(other, reverse)
        counterpart[field] = new
        paired = {'id': other['id'], 'field': '/'.join(reverse)}
    parent[key] = deepcopy(new)
    if isinstance(old, dict) and 'verbatims' in old and isinstance(parent[key], dict):
        parent[key]['verbatims'] = [known[pid] for pid in parent[key].get('passage_ids', [])]
    added = sorted(issue for item in affected for issue in
                   _issues(corrected, record, item, known) - _issues(payload, record, item, known))
    if added:
        raise ValueError('The corrected value fails a check the sent value passes: ' + '; '.join(added)[:400])
    linked = list(dict.fromkeys(c for item in affected for c in linked_claims(payload, record, item)))
    answered = {c['claim_id']: c for c in correction['claims']}
    if sorted(answered) != sorted(linked):
        left, extra = sorted(set(linked) - set(answered)), sorted(set(answered) - set(linked))
        raise ValueError('The correction must answer for each claim using this record'
                         + (': missing ' + ', '.join(left) if left else '') + (': not linked ' + ', '.join(extra) if extra else ''))
    entries = summary_entries(payload, linked)
    summarised = {e['index']: e for e in correction.get('summary', [])}
    if sorted(summarised) != entries:
        left, extra = sorted(set(entries) - set(summarised)), sorted(set(summarised) - set(entries))
        raise ValueError('The correction must answer for each executive summary entry citing a claim using this record'
                         + (': missing ' + ', '.join(map(str, left)) if left else '')
                         + (': not citing one ' + ', '.join(map(str, extra)) if extra else ''))
    for index, entry in summarised.items():
        if entry['outcome'] == 'revised':
            corrected['executive_summary'][index - 1]['text'] = entry['text']
    withdrawn = {c for c, a in answered.items() if a['outcome'] == 'withdrawn'}
    for claim in corrected.get('claims', []):
        if answered.get(claim['id'], {}).get('outcome') == 'revised':
            claim['text'] = answered[claim['id']]['text']
    corrected['claims'] = [c for c in corrected.get('claims', []) if c['id'] not in withdrawn]
    for claim in sorted(withdrawn):
        held = pointers(corrected, claim)
        if held:
            raise ValueError(f'Claim {claim} cannot be withdrawn while {", ".join(held)} still points at it')
    change = {'record': record, 'id': identifier, 'field': joined, 'old': old, 'new': deepcopy(new),
              'claims': [{'claim_id': c, 'outcome': answered[c]['outcome'], 'text': answered[c]['text']} for c in linked],
              'summary': [{'index': i, 'outcome': summarised[i]['outcome'], 'text': summarised[i]['text']} for i in entries]}
    if paired:
        change['paired'] = paired
    return corrected, change


def field_form(payload: dict, subject: str, held: dict[str, dict]) -> dict:
    """What a person needs to correct the field `subject` names in `payload`, the latest contribution edition: the
    field's kind and the shape its new value takes, its value as sent, the claims and executive summary entries the
    correction must answer for, the study whose matching copy it also corrects, and the passages the run holds from
    the record's reports.

    Raises ValueError when Canary cannot correct the field or the record does not send it."""
    record, identifier, path = target(subject)
    joined = '/'.join(path)
    kind = _kind(record, joined)
    if kind is None:
        raise ValueError('Canary cannot correct this field: ' + joined)
    collection = 'study_results' if record == 'result' else 'studies'
    rows = [r for r in payload.get(collection, []) if isinstance(r, dict) and r.get('id') == identifier]
    if len(rows) != 1:
        raise ValueError(f'No single sent {"study result" if record == "result" else "study"} {identifier}')
    row = deepcopy(rows[0])
    parent, key = _locate(row, path, adding=bool(re.fullmatch(ADDABLE, joined)))
    current = parent.get(key) if isinstance(parent, dict) else parent[key]
    affected, paired = [identifier], None
    if path[0] == 'shared_with' and (match := _reciprocal(payload.get(collection, []), rows[0], path)):
        affected.append(match[0]['id'])
        paired = {'id': match[0]['id'], 'field': '/'.join(match[1])}
    linked = list(dict.fromkeys(c for item in affected for c in linked_claims(payload, record, item)))
    texts = {c.get('id'): c.get('text') for c in payload.get('claims') or [] if isinstance(c, dict)}
    summary = payload.get('executive_summary') or []
    if record == 'result':
        found_ids = rows[0].get('reference_ids')
        references = set(found_ids) if isinstance(found_ids, list) else set()
    else:
        reports = rows[0].get('reports')
        references = {r.get('reference_id') for r in reports if isinstance(r, dict)} if isinstance(reports, list) else set()
    passages = [{'id': pid, 'reference_id': found.get('reference_id'), 'text': str(found.get('text') or '')[:400]}
                for pid, found in held.items() if found.get('reference_id') in references]
    return {'subject_id': subject, 'record': record, 'id': identifier, 'field': joined, 'kind': kind,
            'schema': _field_schema(record, kind, joined), 'current': _session(current),
            'claims': [{'claim_id': c, 'text': texts.get(c)} for c in linked],
            'summary': [{'index': i, 'text': summary[i - 1].get('text')} for i in summary_entries(payload, linked)],
            'paired': paired, 'passages': passages}
