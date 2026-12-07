"""Recorded assessments of bias from missing results in each synthesis, kept as review decisions."""
from html import escape
import json
import re
from typing import Any

import jsonschema

from .assessments import _actor, _current, _label, _reasons, _subjects, second_check, standing, unpinned
from .coverage_protocol import arr, enum, obj
from .evaluation import normalised_label

SUBJECT = re.compile(r'missing:(?P<synthesis>[^/\s]+)')
SUBJECT_SCHEMA_PATTERN = r'^missing:[^/\s]+$'
STATUSES = ('reported', 'outcome_omitted', 'completed_no_results', 'ongoing', 'reported_zero', 'protocol_inaccessible',
            'unclear')
PLANS = ('protocol', 'registration')


def schema() -> dict[str, Any]:
    """The assessment carried by a decision whose subject is missing:SYNTHESIS."""
    text = {'type': 'string', 'pattern': r'\S'}
    optional = {'type': ['string', 'null']}
    evidence = obj({'source': enum('study', 'review', 'register', 'other'), 'document': text, 'location': text,
                    'text': optional})
    reason = obj({'source': enum('study', 'review', 'assessor'), 'text': text, 'location': text})
    record = obj({'id': text, 'kind': enum('protocol', 'registration', 'report', 'other'), 'document': text,
                  'location': text, 'accessible': {'type': 'boolean'}})
    outcome = obj({'outcome': text, 'record': text})
    study = obj({'study_id': text, 'status': enum(*STATUSES), 'records': arr(record), 'planned': arr(outcome),
                 'reported': arr(obj({'outcome': text, 'record': text, 'value': optional})), 'omitted': arr(text),
                 'explanation': optional})
    registered = {'contains': {'properties': {'kind': {'const': 'registration'}}, 'required': ['kind']}}
    study['allOf'] = [
        {'if': {'properties': {'status': {'const': 'outcome_omitted'}}},
         'then': {'properties': {'omitted': {'minItems': 1},
                                 'records': {'allOf': [{'contains': {'properties': {'kind': enum(*PLANS),
                                                                                    'accessible': {'const': True}},
                                                                     'required': ['kind', 'accessible']}},
                                                       {'contains': {'properties': {'kind': {'const': 'report'},
                                                                                    'accessible': {'const': True}},
                                                                     'required': ['kind', 'accessible']}}]}}},
         'else': {'properties': {'omitted': {'maxItems': 0}}}},
        {'if': {'properties': {'status': enum('completed_no_results', 'ongoing')}},
         'then': {'properties': {'records': registered, 'reported': {'maxItems': 0}}}},
        {'if': {'properties': {'status': {'const': 'protocol_inaccessible'}}},
         'then': {'properties': {'records': {'contains': {'properties': {'kind': enum(*PLANS), 'accessible': {'const': False}},
                                                          'required': ['kind', 'accessible']}}}}},
        {'if': {'properties': {'status': {'const': 'reported_zero'}}},
         'then': {'properties': {'reported': {'contains': {'properties': {'value': text}, 'required': ['value']}}}}},
        {'if': {'properties': {'status': {'const': 'reported'}}},
         'then': {'properties': {'reported': {'minItems': 1}}}},
        {'if': {'properties': {'status': enum('reported', 'reported_zero')}},
         'then': {'properties': {'records': {'contains': {'properties': {'kind': {'const': 'report'},
                                                                         'accessible': {'const': True}},
                                                          'required': ['kind', 'accessible']}}}}}]
    return obj({
        'method': obj({'name': text, 'version': text, 'reference': optional}),
        'synthesis_id': text,
        'outcome': text,
        'formal_assessment': {'type': 'boolean'},
        'judgement': obj({'text': text, 'reasons': arr(reason)}),
        'answers': arr(obj({'id': text, 'text': text, 'answer': text, 'evidence': arr(evidence)})),
        'studies': arr(study),
        'search': {'anyOf': [obj({'description': text, 'sources': arr(text)}), {'type': 'null'}]},
        'access_limits': arr(obj({'record': text, 'limit': text})),
        'alternatives': arr(text),
        'impact': optional,
        'method_changes': arr(text),
        'evidence': dict(arr(evidence), minItems=1),
        'resolution': {'anyOf': [obj({'resolves': dict(arr(text), minItems=1), 'how': text}), {'type': 'null'}]},
        'basis': obj({'study_table_edition': optional}),
    })


def _study_problem(study: dict) -> str | None:
    records = {r['id']: r for r in study['records']}
    plans = [r for r in study['records'] if r['kind'] in PLANS]
    reports = [r for r in study['records'] if r['kind'] == 'report']
    cited = [o['record'] for o in [*study['planned'], *study['reported']]]
    if any(r not in records for r in cited):
        return 'names an outcome from a record it does not list'
    for planned_outcome in study['planned']:
        if records[planned_outcome['record']]['kind'] not in PLANS:
            return (f"names planned outcome {planned_outcome['outcome']} from "
                    f"{records[planned_outcome['record']]['document']}, which is not a protocol or registration")
    for reported_outcome in study['reported']:
        record = records[reported_outcome['record']]
        if record['kind'] != 'report':
            return f"names reported outcome {reported_outcome['outcome']} from {record['document']}, which is not a report"
        if not record['accessible']:
            return (f"names reported outcome {reported_outcome['outcome']} from {record['document']}, which could not be "
                    'opened')
    planned = {normalised_label(o['outcome']) for o in study['planned']}
    reported = {normalised_label(o['outcome']) for o in study['reported']}
    status = study['status']
    if status == 'outcome_omitted':
        if not study['omitted']:
            return 'is marked as omitting an outcome but names none'
        if not any(r['accessible'] for r in plans) or not any(r['accessible'] for r in reports):
            return 'omits an outcome, so it cites both an accessible protocol or registration and an accessible report'
        for name in study['omitted']:
            if normalised_label(name) not in planned or normalised_label(name) in reported:
                return f'omits {name}, which must be planned and absent from the report'
            plans_of = [records[o['record']] for o in study['planned'] if normalised_label(o['outcome']) == normalised_label(name)]
            if not any(r['accessible'] for r in plans_of):
                return f'omits {name}, so it cites an accessible protocol or registration that plans it'
    elif study['omitted']:
        return 'names omitted outcomes but is not marked as omitting one'
    if status == 'protocol_inaccessible' and not any(not r['accessible'] for r in plans):
        return 'has an inaccessible protocol, so it cites the protocol or registration it could not open'
    if status in ('completed_no_results', 'ongoing'):
        if not any(r['kind'] == 'registration' for r in study['records']):
            return f"is {status.replace('_', ' ')}, so it cites its registration"
        if study['reported']:
            return f"is {status.replace('_', ' ')}, so it reports no result"
    if status == 'reported_zero' and not any(o['value'] for o in study['reported']):
        return 'reported a result of zero, so it records the reported value'
    if status == 'reported' and not study['reported']:
        return 'is marked as reporting the outcome but records no reported result'
    return None


def validate(decision: dict) -> None:
    """Raise ValueError unless a missing-results decision matches its subject, its studies and its deciders."""
    if not isinstance(decision.get('subject_id'), str) or not decision['subject_id']:
        raise ValueError('A missing-results decision names its subject in subject_id, a correction included')
    found = SUBJECT.fullmatch(decision['subject_id'])
    if found is None:
        raise ValueError('A missing-results subject is missing:SYNTHESIS, the synthesis it assesses')
    assessment = decision.get('missing_results')
    if assessment is None:
        raise ValueError('A missing-results decision must carry its missing_results assessment')
    shape = schema()
    shape['properties']['studies'] = arr({k: v for k, v in shape['properties']['studies']['items'].items() if k != 'allOf'})
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(shape).iter_errors(assessment))
    if error is not None:
        raise ValueError('Invalid missing-results assessment at ' + error.json_path + ': ' + error.message[:160])
    if (decision.get('decided_by') or {}).get('kind') == 'software':
        raise ValueError('Software may only propose a missing-results assessment; a person decides it')
    if found['synthesis'] != assessment['synthesis_id']:
        raise ValueError('The missing-results assessment names a different synthesis from its subject')
    ids = [s['study_id'] for s in assessment['studies']]
    if len(set(ids)) != len(ids):
        raise ValueError('Each study is assessed once for missing results')
    for study in assessment['studies']:
        problem = _study_problem(study)
        if problem:
            raise ValueError(f"Study {study['study_id']} {problem}")
    if decision.get('judgement') != assessment['judgement']['text']:
        raise ValueError('The decision judgement must be the assessment\'s judgement')


def describe(study: dict) -> str:
    """One study's place in the gap, in words that keep each kind of missing result apart."""
    records = {r['id']: r for r in study['records']}

    def where(identifier: str) -> str:
        record = records[identifier]
        return f"{record['document']}, {record['location']}"
    status = study['status']
    if status == 'outcome_omitted':
        parts = []
        for name in study['omitted']:
            plan = next(o['record'] for o in study['planned'] if normalised_label(o['outcome']) == normalised_label(name))
            report = next((o['record'] for o in study['reported']),
                          next((r['id'] for r in study['records'] if r['kind'] == 'report'), None))
            parts.append(f"{name} was planned in {where(plan)} and is absent from "
                         f"{where(report) if report else 'the published report'}")
        return 'Outcome omitted: ' + '; '.join(parts) + '.'
    if status == 'completed_no_results':
        plan = next(r for r in study['records'] if r['kind'] == 'registration')
        return f"Completed; no results located ({plan['document']}, {plan['location']})."
    if status == 'ongoing':
        plan = next(r for r in study['records'] if r['kind'] == 'registration')
        return f"Ongoing; no results yet ({plan['document']}, {plan['location']})."
    if status == 'reported_zero':
        value = next(o for o in study['reported'] if o['value'])
        return f"Reported a result of zero for {value['outcome']}: {value['value']} ({where(value['record'])})."
    if status == 'protocol_inaccessible':
        plan = next(r for r in study['records'] if r['kind'] in PLANS and not r['accessible'])
        return (f"Protocol inaccessible ({plan['document']}, {plan['location']}); whether any planned outcome went "
                'unreported is unknown.')
    if status == 'reported':
        return 'Reported the outcome: ' + '; '.join(f"{o['outcome']} ({where(o['record'])})" for o in study['reported']) + '.'
    return 'Unclear whether results are missing.'


def _entry_view(row: dict) -> dict:
    decision, assessment = row['decision'], row['decision']['missing_results']
    return {'entry_id': row['id'], 'subject_id': row['subject'], 'recorded_at': row['recorded_at'],
            'replaces': row.get('replaces'), 'status': decision['status'],
            'standing': standing(decision, second_check(row)), 'second_person_check': second_check(row) is None,
            'counts_as_review_assessment': decision['status'] in ('accepted', 'modified')
                                           and (decision.get('decided_by') or {}).get('kind') == 'person',
            'proposed_by': decision.get('proposed_by'), 'proposer': _actor(decision.get('proposed_by')),
            'decided_by': decision.get('decided_by'), 'checked_by': decision.get('checked_by'),
            'reason': decision['reason'], 'decision_evidence': decision['evidence'],
            'method': assessment['method'], 'synthesis_id': assessment['synthesis_id'], 'outcome': assessment['outcome'],
            'formal_assessment': assessment['formal_assessment'],
            'judgement': {**_label(assessment['judgement']['text']), **_reasons(assessment['judgement']['reasons'], decision)},
            'answers': assessment['answers'],
            'studies': [dict(s, description=describe(s)) for s in assessment['studies']],
            'search': assessment['search'], 'access_limits': assessment['access_limits'],
            'alternatives': assessment['alternatives'], 'impact': assessment['impact'],
            'method_changes': assessment['method_changes'], 'evidence': assessment['evidence'],
            'resolution': assessment['resolution'], 'basis': assessment['basis']}


def _substance(assessment: dict) -> str:
    return json.dumps({k: v for k, v in assessment.items() if k not in ('basis', 'resolution')}, sort_keys=True)


def _judged(assessment: dict) -> tuple:
    return (normalised_label(assessment['judgement']['text']),
            tuple(sorted((s['study_id'], s['status'], tuple(sorted(s['omitted']))) for s in assessment['studies'])))


def _synthesis_changes(editions: list[dict], since: str | None, synthesis: str) -> list[str]:
    if since is None or unpinned(editions, since) is not None:
        return []
    numbers = [e.get('sha256') for e in editions]
    return [f"Study table edition {edition.get('number')} changed synthesis {synthesis} "
            f"({', '.join(change.get('fields') or []) or 'its record'})."
            for edition in editions[numbers.index(since) + 1:] for change in edition.get('changes') or []
            if change.get('synthesis_id') == synthesis]


def review(graph: dict, entries: list[dict], last_entry: str | None = None) -> dict:
    """Every recorded missing-results assessment beside its synthesis, with inputs changed since."""
    syntheses = {s['id']: s for s in graph.get('syntheses') or [] if isinstance(s, dict) and isinstance(s.get('id'), str)}
    editions = [e for e in graph.get('study_table_editions') or [] if isinstance(e, dict)]
    readable, unreadable = _subjects(entries, 'missing:')
    by_subject: dict[str, list[dict]] = {}
    for row in readable:
        by_subject.setdefault(row['subject'], []).append(row)
    views: dict[str, dict] = {}
    flags = []
    for subject, history in by_subject.items():
        decided, proposals, earlier = _current(history, 'missing_results')
        latest = (decided or history)[-1]['decision']['missing_results']
        identifier = latest['synthesis_id']
        synthesis = syntheses.get(identifier)
        changes, notes = [], []
        for row in decided:
            pinned = row['decision']['missing_results']['basis']['study_table_edition']
            changes.extend(_synthesis_changes(editions, pinned, identifier))
            note = unpinned(editions, pinned)
            notes.extend([note] if note else [])
        changes, notes = list(dict.fromkeys(changes)), list(dict.fromkeys(notes))
        assessed = {s['study_id'] for s in latest['studies']}
        binding = [{'kind': 'study_unassessed', 'study_id': s,
                    'text': f'Study {s} contributes to synthesis {identifier} but this assessment does not consider it.'}
                   for s in sorted(set((synthesis or {}).get('study_ids') or []) - assessed)] if latest['studies'] else []
        disputed = len({_judged(row['decision']['missing_results']) for row in decided}) > 1
        standing_now = {_substance(row['decision']['missing_results']) for row in decided}
        changed = [row for row in earlier if row['decision']['status'] not in ('proposed', 'rejected')
                   and _substance(row['decision']['missing_results']) not in standing_now]
        if notes and not (changes or binding):
            flags.append({'kind': 'look_again', 'target': {'kind': 'missing_results', 'id': subject},
                          'subject_id': subject, 'reason': ' '.join(notes)})
        reason = None
        if changes or binding:
            reason = f'An input to the missing-results assessment of {identifier} changed after it was recorded.'
            flags.append({'kind': 'look_again', 'target': {'kind': 'missing_results', 'id': subject},
                          'subject_id': subject, 'reason': ' '.join([*notes, *changes, *(b['text'] for b in binding)])})
        elif changed:
            reason = f'The missing-results assessment of {identifier} changed after this was recorded.'
        elif disputed:
            reason = (f'The missing-results assessment of {identifier} has disagreeing current decisions and no '
                      'recorded resolution.')
        dependents = []
        if reason is not None:
            dependents = [{'kind': 'certainty', 'id': f'certainty:{identifier}'},
                          {'kind': 'evidence_table', 'id': identifier}, {'kind': 'abstract', 'id': identifier}]
            flags.extend({'kind': 'look_again', 'target': item, 'subject_id': subject, 'reason': reason}
                         for item in dependents)
        views[identifier] = {
            'subject_id': subject, 'synthesis_id': identifier, 'outcome': latest['outcome'],
            'current': [_entry_view(row) for row in decided], 'proposals': [_entry_view(row) for row in proposals],
            'earlier': [_entry_view(row) for row in earlier], 'disputed': disputed,
            'dispute': 'The current missing-results assessments disagree. No resolution was recorded.' if disputed else None,
            'resolutions': [_entry_view(row) for row in decided if row['decision']['missing_results']['resolution']],
            'look_again': [*notes, *changes], 'binding': binding, 'dependents_to_recheck': dependents,
            'changed': bool(changed or changes or binding)}
    rows = []
    for identifier, synthesis in syntheses.items():
        found = views.pop(identifier, None)
        rows.append({'synthesis_id': identifier, 'outcome': synthesis.get('outcome'), 'study_ids': synthesis.get('study_ids') or [],
                     'missing_results': found,
                     'assessed': bool(found and not found['disputed']
                                      and any(e['counts_as_review_assessment'] for e in found['current']))})
    return {'last_entry': last_entry, 'syntheses': rows, 'unattached': list(views.values()), 'unreadable': unreadable,
            'flags': flags,
            'counts': {'syntheses': len(rows), 'assessed': sum(r['assessed'] for r in rows),
                       'proposals_not_checked': sum(len(r['missing_results']['proposals']) for r in rows if r['missing_results']),
                       'disputed': sum(bool(r['missing_results'] and r['missing_results']['disputed']) for r in rows)}}


def decided(reviewed: dict) -> list[tuple[dict, dict]]:
    """Each synthesis with its one standing assessment a person decided, undisputed."""
    found = []
    for row in reviewed['syntheses']:
        view = row['missing_results']
        if row['assessed']:
            found.append((row, [e for e in view['current'] if e['counts_as_review_assessment']][-1]))
    return found


def link(reviewed: dict | None, synthesis: str) -> dict | None:
    """The missing-results assessment a certainty rating of this synthesis rests on, for the rating to name."""
    for row in (reviewed or {}).get('syntheses') or []:
        if row['synthesis_id'] == synthesis and row['missing_results']:
            view = row['missing_results']
            entry = next((e for e in reversed(view['current']) if e['counts_as_review_assessment']), None)
            return {'subject_id': view['subject_id'], 'judgement': entry['judgement']['text'] if entry and not view['disputed'] else None,
                    'disputed': view['disputed'], 'changed': view['changed']}
    return None


def response_schema() -> dict[str, Any]:
    """The typed response of the missing-results read action."""
    text, optional = {'type': 'string'}, {'type': ['string', 'null']}
    actor = {'type': ['object', 'null']}
    judgement = obj({'text': text, 'value': text, 'reasons': arr({'type': 'object'}), 'reason_given': {'type': 'boolean'},
                     'reason_text': optional})
    study = {'type': 'object', 'required': ['study_id', 'status', 'description'],
             'properties': {'study_id': text, 'status': enum(*STATUSES), 'description': text}}
    entry = obj({'entry_id': text, 'subject_id': text, 'recorded_at': text, 'replaces': optional, 'status': text,
                 'standing': text, 'second_person_check': {'type': 'boolean'},
                 'counts_as_review_assessment': {'type': 'boolean'}, 'proposed_by': actor, 'proposer': optional,
                 'decided_by': actor, 'checked_by': actor, 'reason': text, 'decision_evidence': arr(text),
                 'method': {'type': 'object'}, 'synthesis_id': text, 'outcome': text, 'formal_assessment': {'type': 'boolean'},
                 'judgement': judgement, 'answers': arr({'type': 'object'}), 'studies': arr(study),
                 'search': {'type': ['object', 'null']}, 'access_limits': arr({'type': 'object'}),
                 'alternatives': arr(text), 'impact': optional, 'method_changes': arr(text),
                 'evidence': arr({'type': 'object'}), 'resolution': {'type': ['object', 'null']}, 'basis': {'type': 'object'}})
    target = obj({'kind': text, 'id': text})
    binding = obj({'kind': enum('study_unassessed'), 'study_id': text, 'text': text})
    subject = obj({'subject_id': text, 'synthesis_id': text, 'outcome': text, 'current': arr(entry),
                   'proposals': arr(entry), 'earlier': arr(entry), 'disputed': {'type': 'boolean'}, 'dispute': optional,
                   'resolutions': arr(entry), 'look_again': arr(text), 'binding': arr(binding),
                   'dependents_to_recheck': arr(target), 'changed': {'type': 'boolean'}})
    synthesis = obj({'synthesis_id': text, 'outcome': optional, 'study_ids': arr(text),
                     'missing_results': {'anyOf': [subject, {'type': 'null'}]}, 'assessed': {'type': 'boolean'}})
    flag = obj({'kind': text, 'target': target, 'subject_id': text, 'reason': text})
    counts = obj({name: {'type': 'integer', 'minimum': 0}
                  for name in ('syntheses', 'assessed', 'proposals_not_checked', 'disputed')})
    unreadable = obj({'entry_id': text, 'subject_id': text, 'problem': text})
    return obj({'key': text, 'last_entry': optional, 'syntheses': arr(synthesis), 'unattached': arr(subject),
                'unreadable': arr(unreadable), 'flags': arr(flag), 'counts': counts})


def checklist_answers(reviewed: dict) -> dict[str, tuple[str, list[dict]]]:
    """PRISMA answers for items 14 and 21, from decided assessments only."""
    found = decided(reviewed)
    if not found:
        return {}
    entries = [e for _, e in found]
    ids = [e['entry_id'] for e in entries]

    def passage(text: str) -> dict:
        return {'text': text, 'evidence': list(dict.fromkeys(ids)), 'supplier': 'author'}
    methods = sorted({f"{e['method']['name']} (version {e['method']['version']})"
                      + (f". {e['method']['reference']}" if e['method']['reference'] else '')
                      + ('' if e['formal_assessment'] else ', without a formal tool') for e in entries})
    people = sorted({_actor(e['decided_by']) for e in entries})
    checked = sum(1 for e in entries if e['second_person_check'])
    disputed = [r['missing_results']['subject_id'] for r in reviewed['syntheses']
                if r['missing_results'] and r['missing_results']['disputed']]
    proposals = [p for r in reviewed['syntheses'] if r['missing_results'] for p in r['missing_results']['proposals']
                 if (p['proposed_by'] or {}).get('kind') == 'software']
    adopted = [e for e in entries if (e['proposed_by'] or {}).get('kind') == 'software']
    software = sorted({_actor(e['proposed_by']) for e in [*proposals, *adopted]})
    searches = list(dict.fromkeys(f"{e['search']['description']}" + (f" ({', '.join(e['search']['sources'])})"
                                                                     if e['search']['sources'] else '')
                                  for e in entries if e['search']))
    process = [f"Decided by {', '.join(people)}. {checked} of {len(entries)} assessments were checked by a second person.",
               *dict.fromkeys(e['reason'] for e in entries), *(f'Searched for missing results: {s}' for s in searches)]
    if disputed:
        process.append(f"{len(disputed)} assessments have disagreeing current decisions with no recorded resolution "
                       f"({', '.join(disputed)}).")
    by_synthesis = []
    for row, e in found:
        why = ' '.join(r['text'] for r in e['judgement']['reasons']) or e['judgement']['reason_text']
        lines = [f"{e['outcome']} ({row['synthesis_id']}): {e['judgement']['text']}. {why}",
                 *(f"  {s['study_id']}: {s['description']}" for s in e['studies']),
                 *(f"  Access limit: {a['record']}: {a['limit']}" for a in e['access_limits']),
                 *(f"  Other explanation: {a}" for a in e['alternatives']),
                 *([f"  Effect on the synthesis: {e['impact']}"] if e['impact'] else [])]
        by_synthesis.append('\n'.join(lines))
    answers = {
        '14:1': ('complete', [passage('; '.join(methods))]),
        '14:5': ('complete' if not disputed else 'partial', [passage('\n'.join(process))]),
        '14:7': ('complete', [passage(
            f"Software proposed {len(proposals) + len(adopted)} assessments ({'; '.join(software)}): {len(adopted)} "
            f"decided by a person, {len(proposals)} still proposed, not checked."
            if software else 'No automation tool proposed or made these assessments.')]),
        '21:1': ('complete' if all(r['assessed'] for r in reviewed['syntheses']) else 'partial',
                 [passage('\n'.join(by_synthesis))]),
    }
    tools = [e for e in entries if e['formal_assessment'] and e['answers']]
    if tools:
        lines = []
        for e in tools:
            why = ' '.join(r['text'] for r in e['judgement']['reasons']) or e['judgement']['reason_text']
            lines.extend([f"{e['outcome']} · {e['method']['name']} (version {e['method']['version']}): "
                          + '; '.join(f"{a['id']} {a['text']}" for a in e['answers']) + '.',
                          f"  Overall judgement {e['judgement']['text']}: {why}"])
        answers['14:2'] = ('complete' if all(e['judgement']['reasons'] for e in tools) else 'partial', [passage('\n'.join(lines))])
    elif entries and not any(e['formal_assessment'] for e in entries):
        answers['14:2'] = ('inapplicable', [passage('No existing tool was used: ' + '; '.join(methods) + '.')])
    if tools:
        answers['21:2'] = ('complete', [passage('\n'.join(
            f"{e['outcome']}: " + '; '.join(f"{a['id']} {a['text']}: {a['answer']}" for a in e['answers']) for e in tools))])
    return answers


def html(reviewed: dict) -> list[str]:
    """Report section with each synthesis's missing-results assessment, its studies and notices."""
    def where(items: list[dict]) -> str:
        return '; '.join(escape(f"{e['document']}, {e['location']}") for e in items)

    def notices(found: dict) -> list[str]:
        lines = ['<p>' + escape(found['dispute']) + '</p>'] if found['dispute'] else []
        lines.extend('<p>Look again: ' + escape(note) + '</p>' for note in found['look_again'])
        lines.extend('<p>' + escape(b['text']) + '</p>' for b in found['binding'])
        if found['dependents_to_recheck']:
            lines.append('<p>Look again at ' + escape(', '.join(f"{d['kind'].replace('_', ' ')} {d['id']}"
                                                                for d in found['dependents_to_recheck'])) + '.</p>')
        return lines

    def entry(e: dict) -> list[str]:
        why = ('<br>'.join(escape(f"{r['text']} ({r['location']}; from the {r['source']})") for r in e['judgement']['reasons'])
               or escape(e['judgement']['reason_text'] or ''))
        lines = [f"<h4>{escape(e['outcome'])} · {escape(e['method']['name'])} {escape(e['method']['version'])}"
                 f"{'' if e['formal_assessment'] else ' (no formal tool)'} · {escape(e['judgement']['text'])} · "
                 f"{escape(e['standing'])}</h4>"]
        if e['proposer']:
            lines.append(f"<p>Proposed by {escape(e['proposer'])}.</p>")
        lines.append(f"<p>Entry {escape(e['entry_id'])}, recorded {escape(e['recorded_at'])}. {escape(e['reason'])}</p>")
        lines.append(f'<p>Reasons: {why}</p>')
        if e['studies']:
            lines.append('<ul>' + ''.join(f"<li>{escape(s['study_id'])}: {escape(s['description'])}"
                                          + (f" {escape(s['explanation'])}" if s['explanation'] else '') + '</li>'
                                          for s in e['studies']) + '</ul>')
        if e['answers']:
            lines.append('<ul>' + ''.join(f"<li>{escape(a['id'])} {escape(a['text'])}: {escape(a['answer'])}"
                                          + (f" ({where(a['evidence'])})" if a['evidence'] else '') + '</li>'
                                          for a in e['answers']) + '</ul>')
        if e['search']:
            lines.append(f"<p>Searched: {escape(e['search']['description'])}"
                         + (f" ({escape(', '.join(e['search']['sources']))})" if e['search']['sources'] else '') + '</p>')
        lines.extend(f"<p>Access limit: {escape(a['record'])}: {escape(a['limit'])}</p>" for a in e['access_limits'])
        lines.extend(f"<p>Other explanation: {escape(a)}</p>" for a in e['alternatives'])
        if e['impact']:
            lines.append(f"<p>Effect on the synthesis: {escape(e['impact'])}</p>")
        lines.append('<p>Evidence: ' + where(e['evidence']) + '</p>')
        if e['method_changes']:
            lines.append('<p>Changes to the method: ' + escape('; '.join(e['method_changes'])) + '</p>')
        if e['resolution']:
            lines.append(f"<p>Resolves {escape(', '.join(e['resolution']['resolves']))}: {escape(e['resolution']['how'])}</p>")
        return lines

    lines = ['<section id="missing-results"><h2>Bias from missing results by synthesis</h2>']
    for row in reviewed['syntheses']:
        lines.append(f"<article id=\"missing-{escape(row['synthesis_id'])}\"><h3>{escape(row['synthesis_id'])} · "
                     f"{escape(row['outcome'] or 'Outside the planned outcomes')}</h3>")
        found = row['missing_results']
        if found is None:
            lines.append('<p>No assessment of bias from missing results was recorded for this synthesis.</p>')
        else:
            lines.extend(notices(found))
            for e in [*found['current'], *found['proposals']]:
                lines.extend(entry(e))
            if found['earlier']:
                lines.append(f"<details><summary>Earlier entries for {escape(found['subject_id'])} ({len(found['earlier'])})</summary>")
                for e in found['earlier']:
                    lines.extend(entry(e))
                lines.append('</details>')
        lines.append('</article>')
    for found in reviewed['unattached']:
        lines.append(f"<article><h3>Missing-results assessment for {escape(found['synthesis_id'])}, a synthesis not in the review</h3>")
        lines.extend(notices(found))
        for e in [*found['current'], *found['proposals']]:
            lines.extend(entry(e))
        lines.append('</article>')
    for row in reviewed['unreadable']:
        lines.append(f"<p>Entry {escape(row['entry_id'])} ({escape(row['subject_id'])}) could not be read as a "
                     f"missing-results assessment and is shown in the decision history only: {escape(row['problem'])}</p>")
    lines.append('</section>')
    return lines
