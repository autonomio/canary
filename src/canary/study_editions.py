"""Dated editions of the study table and the claims that used each one."""
import hashlib
import json
from collections import Counter
from pathlib import Path

from .coverage_runtime import now, read, write
from .research_spec import digest
from .study_table import (CHARACTERISTICS, PRECISION_PARTS, _rows, _values, allocation_record, document_versions, field_state,
                          typed_precision, value_documents)

FILE = 'study-table-editions.json'


def _cited(record, keys):
    return {**{k: record.get(k) for k in keys}, 'passages': list(record.get('passage_ids', []))} if isinstance(record, dict) else None


def _value(field, owners, references):
    if not isinstance(field, dict):
        return None
    if field_state(field):
        return {'state': field['state'], 'basis': field.get('basis'), 'passages': list(field.get('passage_ids', []))}
    calculation = field.get('calculation') if isinstance(field.get('calculation'), dict) else None
    return {'text': field.get('text'), 'origin': field.get('origin'),
            'calculation': {'formula': calculation.get('formula'), 'assumptions': calculation.get('assumptions', []),
                            'inputs': [_cited(i, ('name', 'value', 'unit')) for i in _rows(calculation.get('inputs'))]}
            if calculation else None,
            'documents': [v['text_sha256'] for v in value_documents(field, owners, references)],
            'passages': list(field.get('passage_ids', []))}


def _entries(pairs):
    """One field per key; entries that share a key are kept together in a stable order."""
    grouped = {}
    for key, value in pairs:
        grouped.setdefault(key, []).append(value)
    return {key: values[0] if len(values) == 1 else sorted(values, key=lambda v: json.dumps(v, sort_keys=True))
            for key, values in grouped.items()}


def _without_passages(value):
    if isinstance(value, dict):
        return {k: _without_passages(v) for k, v in value.items() if k != 'passages'}
    if isinstance(value, list):
        return [_without_passages(v) for v in value]
    return value


def _details(result, owners, references):
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    details = {name: _value(recorded.get(name), owners, references) for name in ('qualitative', 'time_point', 'effect_measure')}
    details['availability'] = _cited(recorded.get('availability'), ('status', 'basis'))
    details['larger value favours'] = _cited(recorded.get('larger_value_favours'), ('group_id', 'basis'))
    details.update({name: _value(value, owners, references) for name, value in _values(result)})
    precision = recorded.get('precision')
    if typed_precision(precision):
        details['precision'] = {'kind': precision['kind'],
                                **{part: details.pop('precision ' + part) for part in PRECISION_PARTS}}
    fields = result.get('fields') if isinstance(result.get('fields'), dict) else {}
    details.update({name: _value(field, owners, references) for name, field in fields.items() if name != 'units'})
    details.update(_labels(recorded))
    if 'compares_randomised_arms' in result:
        details['compares randomised arms'] = result['compares_randomised_arms']
    return details


def _labels(recorded):
    """The words #420 records beside a result's numbers, each only when the result records it, so a result saved
    before them keeps its details: the outcome kind, each group's role, the typed time point's unit and start, and each
    quantity's unit, subject, statistic and analysis population."""
    labels = {'outcome kind': recorded['outcome_kind']} if 'outcome_kind' in recorded else {}
    labels.update({f"group {g.get('group_id')} role": g.get('role') for g in _rows(recorded.get('groups')) if 'role' in g})
    timing = recorded.get('timing')
    if isinstance(timing, dict):
        labels.update({f'timing {name}': timing.get(name) for name in ('unit', 'from', 'from_other')})
    for index, quantity in enumerate(_rows(recorded.get('quantities'))):
        labels.update({f"quantity {index + 1} {quantity.get('kind')} {name.replace('_', ' ')}": quantity.get(name)
                       for name in ('unit', 'subject', 'statistic', 'analysis_population')})
    return {key: value if isinstance(value, (str, type(None))) else json.dumps(value, sort_keys=True)
            for key, value in labels.items()}


def _study(study, owners, references):
    characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
    reports = _rows(study.get('reports'))
    record = {'citation': study.get('citation'), 'subject': study.get('subject'), 'subject_count': study.get('subject_count'),
              'reports': [_cited(r, ('reference_id', 'status', 'basis')) for r in reports],
              'documents': [v['text_sha256'] for v in document_versions([r.get('reference_id') for r in reports], references)]}
    if 'registrations' in study:
        record['registrations'] = [_cited(r, ('registry', 'registry_name', 'number')) for r in _rows(study.get('registrations'))]
    record.update({name: _value(characteristics.get(name), owners, references) for name in CHARACTERISTICS})
    allocation = allocation_record(study)
    if allocation is not None:
        record['allocation'] = _cited(allocation, ('value', 'basis'))
    groups = _rows(study.get('groups'))
    repeated = {key for key, count in Counter(g.get('id') for g in groups).items() if count > 1}
    single = [g for g in groups if g.get('id') not in repeated]
    record.update(_entries([*((f"group {g.get('id')} description", _value(g.get('description'), owners, references)) for g in single),
                            *((f"group {g.get('id')} sample size", _value(g.get('sample_size'), owners, references)) for g in single),
                            *((f"group {g.get('id')}", {'description': _value(g.get('description'), owners, references),
                                                        'sample size': _value(g.get('sample_size'), owners, references)})
                              for g in groups if g.get('id') in repeated),
                            *((f"variable {v.get('name')}", _value(v.get('value'), owners, references))
                              for v in _rows(study.get('planned_variables'))),
                            *((f"shared with {link.get('study_id')} ({link.get('shares')})",
                               dict(_cited(link, ('shares', 'status', 'basis')),
                                    **({'outcomes': [dict(_cited(o, ('outcome', 'shared', 'size', 'other_size', 'basis')), **({'analysis_population': o['analysis_population']} if isinstance(o, dict) and 'analysis_population' in o else {}))
                                                     for o in _rows(link.get('outcomes'))]} if 'outcomes' in link else {})))
                              for link in _rows(study.get('shared_with')))]))
    return record


def contents(investigation, references, owners=None):
    """What an edition fixes: every recorded detail of each result and each study."""
    owners = owners or {}
    results = {}
    for result in _rows(investigation.get('study_results')):
        results[result.get('id')] = {
            'study_id': result.get('study_id'), 'outcome': result.get('outcome'),
            'unit': _value((result.get('fields') or {}).get('units'), owners, references),
            'documents': document_versions(result.get('reference_ids', []), references),
            **_details(result, owners, references)}
    studies = {study.get('id'): _study(study, owners, references) for study in _rows(investigation.get('studies'))}
    if 'syntheses' not in investigation:
        return {'results': results, 'studies': studies}
    from .synthesis import record as synthesis_record
    return {'results': results, 'studies': studies,
            'syntheses': _entries((s.get('id'), synthesis_record(s)) for s in _rows(investigation.get('syntheses')))}


def _claims(investigation):
    return {claim.get('id'): {'text_sha256': hashlib.sha256(str(claim.get('text', '')).encode('utf-8')).hexdigest(),
                              'study_result_ids': list(claim.get('study_result_ids', []))}
            for claim in _rows(investigation.get('claims'))}


def _users(identifier, claims):
    return sorted((claim for claim, record in claims.items()
                   if not record.get('withdrawn') and identifier in record['study_result_ids']), key=str)


def _summary_indexes(summary, claim_ids):
    return [index for index, entry in enumerate(summary if isinstance(summary, list) else [], 1)
            if isinstance(entry, dict) and set(entry.get('claim_ids', [])) & set(claim_ids)]


def _changes(before, after, claims, earlier_claims, summary):
    changes = []
    for identifier in dict.fromkeys([*before['results'], *after['results']]):
        old, new = before['results'].get(identifier), after['results'].get(identifier)
        if old == new:
            continue
        fields = sorted(key for key in (old or {}).keys() | (new or {}).keys() if (old or {}).get(key) != (new or {}).get(key))
        using = _users(identifier, claims)
        affected = sorted(set(_users(identifier, earlier_claims)) | set(using), key=str)
        cited_only = _without_passages(old) == _without_passages(new)
        changes.append({'study_result_id': identifier, 'added': old is None, 'removed': new is None, 'fields': fields,
                        'before': old, 'after': new, 'claim_ids': affected, 'passages_only': cited_only,
                        'unrevised_claim_ids': [] if cited_only else [c for c in using if c in earlier_claims
                                                and claims[c]['text_sha256'] == earlier_claims[c]['text_sha256']],
                        'summary_indexes': _summary_indexes(summary, affected)})
    for section, owner in (('studies', 'study_id'), ('syntheses', 'synthesis_id')):
        earlier, later = before.get(section) or {}, after.get(section) or {}
        for identifier in dict.fromkeys([*earlier, *later]):
            old, new = (value if value is None or isinstance(value, dict) else {'entries': value}
                        for value in (earlier.get(identifier), later.get(identifier)))
            if old != new:
                fields = sorted(key for key in (old or {}).keys() | (new or {}).keys() if (old or {}).get(key) != (new or {}).get(key))
                changes.append({owner: identifier, 'added': old is None, 'removed': new is None,
                                'fields': fields, 'before': old, 'after': new})
    return changes


def record(workspace: Path, investigation: dict, references: dict, owners: dict | None = None) -> dict:
    """Add an edition when the table changes; otherwise keep the latest wording of each claim on the current one."""
    path = Path(workspace) / FILE
    editions = read(path, [])
    table = contents(investigation, references, owners)
    sha = digest(table)
    claims = _claims(investigation)
    if not editions or editions[-1]['sha256'] != sha:
        previous = editions[-1] if editions else None
        editions.append({'number': len(editions) + 1, 'sha256': sha, 'previous': previous['sha256'] if previous else None,
                         'recorded_at': now(), **table, 'claims': claims,
                         'changes': _changes(previous, table, claims, previous['claims'],
                                             investigation.get('executive_summary')) if previous else []})
        write(path, editions)
    else:
        kept = {claim: dict(record, withdrawn=True) for claim, record in editions[-1]['claims'].items() if claim not in claims}
        if {**kept, **claims} != editions[-1]['claims']:
            editions[-1]['claims'] = {**kept, **claims}
            write(path, editions)
    current = editions[-1]
    return {'number': current['number'], 'sha256': current['sha256']}


def history(workspace: Path) -> list[dict]:
    """Every recorded edition of the study table, oldest first."""
    return read(Path(workspace) / FILE, [])


def stale_claims(editions, investigation):
    """Current claims that still use a value an edition changed, without having been revised since."""
    current = _claims(investigation)
    found = []
    for earlier, edition in zip(editions, editions[1:]):
        for change in edition.get('changes', []):
            if change.get('passages_only'):
                continue
            for claim in change.get('claim_ids', []):
                if claim in current and claim in earlier['claims'] and \
                        change['study_result_id'] in current[claim]['study_result_ids'] and \
                        current[claim]['text_sha256'] == earlier['claims'][claim]['text_sha256']:
                    found.append({'kind': 'claim_uses_changed_value', 'claim_id': claim,
                                  'study_result_id': change['study_result_id'], 'edition': edition['number'],
                                  'fields': change['fields'],
                                  'summary_indexes': _summary_indexes(investigation.get('executive_summary'), [claim])})
    return found
