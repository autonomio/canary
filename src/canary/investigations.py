"""The analyses run beside each synthesis to explore heterogeneity, test robustness and look for small-study effects,
kept as review decisions."""
import json
import re
import unicodedata
from typing import Any

import jsonschema

from .assessments import _actor, _current, _subjects, second_check, standing
from .coverage_protocol import arr, enum, obj

SUBJECT = re.compile(r'investigation:(?P<synthesis>[^:/\s]+):(?P<analysis>[^:/\s]+)')
SUBJECT_SCHEMA_PATTERN = r'^investigation:[^:/\s]+:[^:/\s]+$'
NAMES = {'subgroup': 'Subgroup analysis', 'meta_regression': 'Meta-regression', 'sensitivity': 'Sensitivity analysis',
         'funnel_plot': 'Funnel plot', 'asymmetry_test': 'Funnel plot asymmetry test', 'not_done': 'Not done'}
FAMILIES = {'heterogeneity': ('subgroup', 'meta_regression'), 'sensitivity': ('sensitivity',),
            'small_study_effects': ('funnel_plot', 'asymmetry_test')}
VARIABLES = {'study': 'study-level variable', 'within_study': 'within-study contrasts',
             'mixed': 'a combination of study-level variables and within-study contrasts'}


def slug(name: str) -> str:
    """An analysis ID from its name: letters and digits joined by hyphens, as the dashboard also makes it."""
    words = re.sub(r'[\W_]+', '-', unicodedata.normalize('NFC', name).lower()).strip('-')
    return words[:60].strip('-')


def schema() -> dict[str, Any]:
    """The analysis carried by a decision whose subject is investigation:SYNTHESIS:ANALYSIS. Each kind records its own
    fields; text a person left unrecorded is null."""
    text = {'type': 'string', 'pattern': r'\S'}
    optional = {'type': ['string', 'null']}
    flag = {'type': ['boolean', 'null']}
    common = {'synthesis_id': text, 'name': text, 'pre_specified': flag, 'interpretation': optional,
              'software': optional,
              'resolution': {'anyOf': [obj({'resolves': dict(arr(text), minItems=1), 'how': text}), {'type': 'null'}]}}
    explored = {'factor': text, 'variable_level': {'enum': [*VARIABLES, None]}, 'expected_direction': optional,
                'comparison': optional}
    kinds = {
        'subgroup': {**explored, 'interaction_p': optional, 'subgroups': dict(arr(obj({
            'level': text, 'study_ids': arr(text), 'estimate': text, 'interval': optional, 'heterogeneity': optional})),
            minItems=1)},
        'meta_regression': {**explored, 'study_ids': arr(text), 'terms': dict(arr(obj({
            'term': text, 'estimate': text, 'precision': optional, 'p': optional})), minItems=1)},
        'sensitivity': {'change': text, 'result': text, 'robustness': optional,
                        'explores_missing_results': {'type': 'boolean'}},
        'funnel_plot': {'figure': text, 'effect_estimate': text, 'precision_measure': text, 'contours': optional},
        'asymmetry_test': {'test': text, 'p': text, 'statistic': optional},
        'not_done': {'covers': enum(*FAMILIES), 'reason': text},
    }
    return {'oneOf': [obj({'kind': {'const': kind}, **common, **fields}) for kind, fields in kinds.items()]}


def validate(decision: dict) -> None:
    """Raise ValueError unless an investigation decision matches its subject and a person decided it."""
    found = SUBJECT.fullmatch(str(decision.get('subject_id') or ''))
    if found is None:
        raise ValueError('An investigation subject is investigation:SYNTHESIS:ANALYSIS, a correction included')
    analysis = decision.get('investigation')
    if not isinstance(analysis, dict):
        raise ValueError('An investigation decision must carry its investigation')
    shape = schema()
    kind = next((s for s in shape['oneOf'] if s['properties']['kind']['const'] == analysis.get('kind')), None)
    if kind is None:
        raise ValueError(f"An investigation is one of: {', '.join(NAMES)}")
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(kind).iter_errors(analysis))
    if error is not None:
        raise ValueError('Invalid investigation at ' + error.json_path + ': ' + error.message[:160])
    if found['synthesis'] != analysis['synthesis_id']:
        raise ValueError('The investigation names a different synthesis from its subject')
    if decision.get('judgement') != analysis['kind']:
        raise ValueError('The decision judgement must be the kind of analysis')
    if (decision.get('decided_by') or {}).get('kind') == 'software':
        raise ValueError('Software may only propose an investigation; a person decides it')


def _entry(row: dict) -> dict:
    decision = row['decision']
    return {'entry_id': row['id'], 'recorded_at': row['recorded_at'], 'replaces': row.get('replaces'),
            'status': decision['status'], 'standing': standing(decision, second_check(row)),
            'decided': decision['status'] in ('accepted', 'modified') and (decision.get('decided_by') or {}).get('kind') == 'person',
            'proposer': _actor(decision.get('proposed_by')), 'decided_by': decision.get('decided_by'),
            'reason': decision['reason'], **decision['investigation']}


def _substance(entry: dict) -> str:
    return json.dumps(entry['decision']['investigation'] | {'resolution': None}, sort_keys=True)


def review(graph: dict, entries: list[dict], last_entry: str | None = None) -> dict:
    """Every recorded analysis beside its synthesis: the standing entries, open proposals, earlier versions and whether
    the standing entries disagree."""
    readable, unreadable = _subjects(entries, 'investigation:')
    histories: dict[str, list[dict]] = {}
    for row in readable:
        histories.setdefault(row['subject'], []).append(row)
    analyses: dict[str, list[dict]] = {}
    for subject, history in histories.items():
        decided, proposals, earlier = _current(history, 'investigation')
        found = SUBJECT.fullmatch(subject)
        latest = (decided or proposals or history)[-1]['decision']['investigation']
        analyses.setdefault(found['synthesis'], []).append({
            'subject_id': subject, 'analysis_id': found['analysis'], 'kind': latest['kind'], 'name': latest['name'],
            'current': [_entry(r) for r in decided], 'proposals': [_entry(r) for r in proposals],
            'earlier': [_entry(r) for r in earlier], 'disputed': len({_substance(r) for r in decided}) > 1})
    syntheses = [s for s in graph.get('syntheses') or [] if isinstance(s, dict) and isinstance(s.get('id'), str)]
    rows = [{'synthesis_id': s['id'], 'outcome': s.get('outcome'), 'analyses': analyses.pop(s['id'], [])} for s in syntheses]
    unattached = [a for found in analyses.values() for a in found]
    listed = [a for r in rows for a in r['analyses']]
    return {'last_entry': last_entry, 'syntheses': rows, 'unattached': unattached, 'unreadable': unreadable,
            'counts': {'analyses': len(listed), 'disputed': sum(a['disputed'] for a in listed),
                       'proposals_not_checked': sum(len(a['proposals']) for a in listed)}}


def response_schema() -> dict[str, Any]:
    """The typed response of the investigations read action."""
    text, optional = {'type': 'string'}, {'type': ['string', 'null']}
    entry = {'type': 'object', 'required': ['entry_id', 'recorded_at', 'replaces', 'status', 'standing', 'decided', 'kind'],
             'properties': {'entry_id': text, 'recorded_at': text, 'replaces': optional, 'status': text, 'standing': text,
                            'decided': {'type': 'boolean'}, 'kind': enum(*NAMES)}}
    analysis = obj({'subject_id': text, 'analysis_id': text, 'kind': enum(*NAMES), 'name': text, 'current': arr(entry),
                    'proposals': arr(entry), 'earlier': arr(entry), 'disputed': {'type': 'boolean'}})
    synthesis = obj({'synthesis_id': text, 'outcome': optional, 'analyses': arr(analysis)})
    counts = obj({k: {'type': 'integer', 'minimum': 0} for k in ('analyses', 'disputed', 'proposals_not_checked')})
    unreadable = obj({'entry_id': text, 'subject_id': text, 'problem': text})
    return obj({'key': text, 'last_entry': optional, 'syntheses': arr(synthesis), 'unattached': arr(analysis),
                'unreadable': arr(unreadable), 'counts': counts})
