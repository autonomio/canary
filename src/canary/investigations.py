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
         'informal': 'Informal exploration of heterogeneity', 'funnel_plot': 'Funnel plot',
         'asymmetry_test': 'Funnel plot asymmetry test', 'not_done': 'Not done'}
FAMILIES = {'heterogeneity': ('subgroup', 'meta_regression', 'informal'), 'sensitivity': ('sensitivity',),
            'small_study_effects': ('funnel_plot', 'asymmetry_test')}
VARIABLES = {'study': 'study-level variable', 'within_study': 'within-study contrasts',
             'mixed': 'a combination of study-level variables and within-study contrasts'}


SYMBOLS = {'≤': 'le', '≥': 'ge', '≠': 'ne', '<=': 'le', '>=': 'ge', '!=': 'ne', '<>': 'ne', '<': 'lt', '>': 'gt',
           '=': 'eq', '±': 'pm', '%': 'pct', '+': 'plus'}
MINUS = re.compile(r'(?<![^\W_])[-−](?=\d)')


def slug(name: str) -> str:
    """An analysis ID from its name: letters, digits and the words for comparison symbols and a minus sign joined by
    hyphens, as the dashboard also makes it."""
    text = MINUS.sub(' minus ', unicodedata.normalize('NFC', name).lower())
    for symbol, word in SYMBOLS.items():
        text = text.replace(symbol, f' {word} ')
    return re.sub(r'[\W_]+', '-', text).strip('-')


def head(analysis: dict) -> dict | None:
    """The entry a new version of an analysis replaces: its standing decision when no other entry replaces it, else its
    latest open proposal."""
    replaced = {e['replaces'] for e in [*analysis['current'], *analysis['proposals']] if e.get('replaces')}
    return next((e for group in (analysis['current'], analysis['proposals']) for e in reversed(group)
                 if e['entry_id'] not in replaced), None)


def subject(synthesis: str, analysis_id: str) -> str:
    """The label of an analysis's decisions, the same whatever its kind."""
    return f'Analysis {analysis_id} · {synthesis}'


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
            'level': text, 'study_ids': arr(text), 'estimate': optional, 'interval': optional, 'heterogeneity': optional})),
            minItems=1)},
        'meta_regression': {**explored, 'study_ids': arr(text), 'terms': dict(arr(obj({
            'term': text, 'estimate': optional, 'precision': optional, 'p': optional})), minItems=1)},
        'informal': {'method': text, 'factors': text, 'results': optional},
        'sensitivity': {'change': text, 'result': optional, 'robustness': optional,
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
    if found['analysis'] != slug(analysis['name']):
        raise ValueError(f"The subject's analysis ID must be {slug(analysis['name'])!r}, the ID of its name")
    if decision.get('judgement') != analysis['kind']:
        raise ValueError('The decision judgement must be the kind of analysis')
    if (decision.get('decided_by') or {}).get('kind') == 'software':
        raise ValueError('Software may only propose an investigation; a person decides it')


def _entry(row: dict) -> dict:
    decision = row['decision']
    return {'entry_id': row['id'], 'recorded_at': row['recorded_at'], 'replaces': row.get('replaces'),
            'status': decision['status'], 'standing': standing(decision, second_check(row)),
            'decided': decision['status'] in ('accepted', 'modified') and (decision.get('decided_by') or {}).get('kind') == 'person',
            'proposer': _actor(decision.get('proposed_by')), 'proposed_by': decision.get('proposed_by'),
            'decided_by': decision.get('decided_by'),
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


def _exact(p: str | None) -> bool:
    """Whether a P is exact: a number, or a bound at or below 0.001."""
    found = re.fullmatch(r'\s*(?:[pP]\s*)?(<=|=|<|≤)?\s*(\d*\.?\d+(?:[eE][-+]?\d+)?)\s*', p or '') if len(p or '') <= 40 else None
    return bool(found) and (found[1] in (None, '=') or float(found[2]) <= 0.001)


def _planned(e: dict) -> str:
    return {True: 'pre-specified', False: 'not pre-specified', None: 'not stated whether pre-specified'}[e['pre_specified']]


def _levels(e: dict) -> list[str]:
    return [g['level'] for g in e['subgroups']] if e['kind'] == 'subgroup' else [t['term'] for t in e['terms']]


def _results(e: dict) -> str:
    if e['kind'] == 'subgroup':
        return '; '.join(f"{g['level']} {g['estimate'] or 'not reported'}" + (f" ({g['interval']})" if g['interval'] else '')
                         for g in e['subgroups']) + (f"; interaction P {e['interaction_p']}" if e['interaction_p'] else '')
    return '; '.join(f"{t['term']} {t['estimate'] or 'not reported'}" + (f" ({t['precision']})" if t['precision'] else '')
                     + (f", P {t['p']}" if t['p'] else '') for t in e['terms'])


def _studies(e: dict) -> str:
    if e['kind'] == 'subgroup':
        return '; '.join(f"{g['level']}: {', '.join(g['study_ids']) or 'not recorded'}" for g in e['subgroups'])
    return ', '.join(e['study_ids']) or 'not recorded'


def _unestimated(e: dict) -> list[str]:
    parts = e['subgroups'] if e['kind'] == 'subgroup' else e['terms']
    missing = [p['level' if e['kind'] == 'subgroup' else 'term'] for p in parts if not p['estimate']]
    return [f"the estimate of {', '.join(missing)}"] if missing else []


def _subgroup_gaps(e: dict) -> list[str]:
    return [*_unestimated(e), *([] if _exact(e['interaction_p']) else ['the exact interaction P']),
            *([] if all(g['interval'] for g in e['subgroups']) else ["each subgroup's precision"]),
            *([] if all(g['heterogeneity'] or len(g['study_ids']) == 1 for g in e['subgroups']) else
              ["each subgroup's heterogeneity"])]


EXPLORED = ('subgroup', 'meta_regression')
RULES = {
    '13e:1': (lambda e: e['kind'] in EXPLORED, lambda e: f"{NAMES[e['kind']]} by {e['factor']}.", lambda e: []),
    '13e:2': (lambda e: e['kind'] in EXPLORED,
              lambda e: f"Factor {e['factor']}, levels {', '.join(_levels(e))}."
                        + (f" Expected: {e['expected_direction']}" if e['expected_direction'] else ''),
              lambda e: [] if e['expected_direction'] or e['pre_specified'] is False else
              ['the direction of effect modification expected, and why']),
    '13e:3': (lambda e: e['kind'] in EXPLORED, lambda e: f"Uses {VARIABLES[e['variable_level']]}." if e['variable_level'] else '',
              lambda e: [] if e['variable_level'] else ['whether it uses study-level variables or within-study contrasts']),
    '13e:4': (lambda e: e['kind'] in EXPLORED, lambda e: f"Compared by {e['comparison']}." if e['comparison'] else '',
              lambda e: [] if e['comparison'] else ['how the effects were compared']),
    '13e:6': (lambda e: e['kind'] in FAMILIES['heterogeneity'], lambda e: f"{NAMES[e['kind']]} by {e.get('factor') or e['factors']}, {_planned(e)}.",
              lambda e: [] if e['pre_specified'] is not None else ['whether it was pre-specified']),
    '13f:1': (lambda e: e['kind'] == 'sensitivity', lambda e: f"{e['change']}.", lambda e: []),
    '13f:2': (lambda e: e['kind'] == 'sensitivity', lambda e: f"{e['change']}, {_planned(e)}.",
              lambda e: [] if e['pre_specified'] is not None else ['whether it was pre-specified']),
    '13e:5': (lambda e: e['kind'] == 'informal', lambda e: f"{e['method']}, by {e['factors']}.", lambda e: []),
    '20c:1': (lambda e: e['kind'] in EXPLORED, lambda e: f"{_results(e)}.", _unestimated),
    '20c:2': (lambda e: e['kind'] in EXPLORED, lambda e: f"{_studies(e)}.",
              lambda e: [] if (all(g['study_ids'] for g in e['subgroups']) if e['kind'] == 'subgroup' else e['study_ids'])
              else ['the studies contributing to each subgroup']),
    '20c:3': (lambda e: e['kind'] in FAMILIES['heterogeneity'], lambda e: e['interpretation'] or '',
              lambda e: [] if e['interpretation'] else ['how the result was interpreted, given the risk of confounding']),
    '20c:4': (lambda e: e['kind'] == 'subgroup', lambda e: f"{_results(e)}.", _subgroup_gaps),
    '20c:5': (lambda e: e['kind'] == 'meta_regression', lambda e: f"{_results(e)}.",
              lambda e: [*_unestimated(e), *([] if all(_exact(t['p']) for t in e['terms']) else ['the exact P of each coefficient']),
                         *([] if all(t['precision'] for t in e['terms']) else ['the precision of each coefficient'])]),
    '20c:6': (lambda e: e['kind'] == 'informal', lambda e: e['results'] or '',
              lambda e: [] if e['results'] else ['the results observed']),
    '20d:1': (lambda e: e['kind'] == 'sensitivity', lambda e: f"{e['change']}: {e['result'] or 'result not reported'}.",
              lambda e: [] if e['result'] else ['the result']),
    '20d:2': (lambda e: e['kind'] == 'sensitivity', lambda e: f"{e['change']}: {e['robustness']}" if e['robustness'] else f"{e['change']}.",
              lambda e: [] if e['robustness'] else ['how robust the main analysis was']),
    '21:3': (lambda e: e['kind'] == 'funnel_plot',
             lambda e: f"Funnel plot ({e['figure']}) of {e['effect_estimate']} against {e['precision_measure']}."
                       + (f" Contours at {e['contours']}." if e['contours'] else ''), lambda e: []),
    '21:4': (lambda e: e['kind'] == 'asymmetry_test',
             lambda e: f"{e['test']}: P {e['p']}" + (f", {e['statistic']}" if e['statistic'] else '') + '.',
             lambda e: [] if _exact(e['p']) else ['the exact P']),
    '21:5': (lambda e: e['kind'] == 'sensitivity' and e['explores_missing_results'],
             lambda e: ' '.join(filter(None, [f"{e['change']}: {e['result'] or 'result not reported'}.",
                                              f"Against the primary analysis: {e['robustness']}" if e['robustness'] else '',
                                              e['interpretation']])),
             lambda e: [*([] if e['result'] else ['the result']),
                        *([] if e['robustness'] else ['how it compares with the primary analysis']),
                        *([] if e['interpretation'] else ['the limitations of the method'])]),
}
FAMILY = {key: 'heterogeneity' if key[:3] in ('13e', '20c') else 'small_study_effects' if key in ('21:3', '21:4')
          else 'sensitivity' for key in RULES}


def checklist_answers(reviewed: dict) -> dict[str, tuple[str, list[dict]]]:
    """PRISMA answers for 13e, 13f, 20c, 20d and 21:3 to 21:5. Each element gets one line per decided analysis it
    applies to, complete when none leaves anything unrecorded; not-done records make an element inapplicable when no
    analysis answers it and every synthesis has one, and partial while a synthesis has neither."""
    answers = {}
    analyses = [(row['synthesis_id'], a) for row in reviewed['syntheses'] for a in row['analyses']]
    for key, (applies, say, gaps) in RULES.items():
        lines, cited, partial, answered, declined, done = [], [], False, False, set(), set()
        for synthesis, analysis in analyses:
            relevant = [e for e in analysis['current'] if e['decided']
                        and (applies(e) or e['kind'] == 'not_done' and e['covers'] == FAMILY[key])]
            for e in relevant if analysis['disputed'] else relevant[-1:]:
                if e['kind'] == 'not_done':
                    lines.append(f"{synthesis}: not done, because {e['reason']}")
                else:
                    missing = gaps(e)
                    said = ' '.join(filter(None, [say(e), f"Not recorded: {'; '.join(missing)}." if missing else '']))
                    lines.append(f"{synthesis} {analysis['name']}: {said}")
                    answered, partial = True, partial or bool(missing)
                cited.append(e['entry_id'])
                if not analysis['disputed']:
                    (declined if e['kind'] == 'not_done' else done).add(synthesis)
            if analysis['disputed'] and relevant:
                lines.append(f"{synthesis} {analysis['name']}: the current entries disagree and no resolution is recorded.")
                cited.extend(e['entry_id'] for e in analysis['current'] if e['entry_id'] not in cited)
                answered = partial = True
        for synthesis in sorted(done & declined):
            lines.append(f"{synthesis}: an analysis is recorded and the same analyses are recorded as not done.")
            partial = True
        silent = [row['synthesis_id'] for row in reviewed['syntheses'] if row['synthesis_id'] not in declined]
        if lines and not answered and silent:
            lines.append(f"Nothing is recorded for {', '.join(silent)}.")
            partial = True
        if lines:
            status = 'inapplicable' if not answered and not partial else 'partial' if partial else 'complete'
            answers[key] = (status, [{'text': '\n'.join(lines), 'evidence': cited, 'supplier': 'author'}])
    return answers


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
