"""Recorded certainty in the body of evidence for each outcome, kept as review decisions and shown wherever the finding
appears."""
from html import escape
import json
import re
from typing import Any

import jsonschema

from .assessments import (_actor, _current, _edition_changes, _label, _reasons, _subjects, second_check,
                          standing, unpinned)
from .coverage_protocol import arr, enum, obj
from .evaluation import normalised_label

SUBJECT = re.compile(r'certainty:(?P<synthesis>[^/\s]+)')
SUBJECT_SCHEMA_PATTERN = r'^certainty:[^/\s]+$'
GRADE_LEVELS = ('very_low', 'low', 'moderate', 'high')
RULE = {'name': 'GRADE level from the starting level and the recorded steps down and up', 'version': '2013',
        'implementation': 'canary-grade-1',
        'note': 'Counts the levels each recorded domain moves the rating. The assessors\' recorded rating stands; GRADE '
                'treats the domains as linked, so a rating can differ from the count by the assessors\' own call.'}
SEPARATE = ('The auditor\'s uncertainty grade for each claim is a separate judgement about one claim. Certainty here is '
            'the assessors\' rating of the body of evidence for an outcome; no rating is derived from claim grades or '
            'from the number of papers.')


def schema() -> dict[str, Any]:
    """The certainty assessment carried by a decision whose subject is certainty:SYNTHESIS."""
    text = {'type': 'string', 'pattern': r'\S'}
    optional = {'type': ['string', 'null']}
    evidence = obj({'source': enum('study', 'review', 'register', 'other'), 'document': text, 'location': text,
                    'text': optional})
    reason = obj({'source': enum('study', 'review', 'assessor'), 'text': text, 'location': text})
    domain = obj({'id': text, 'name': text, 'judgement': text, 'direction': enum('down', 'up', 'none'),
                  'steps': {'type': ['integer', 'null'], 'minimum': 0, 'maximum': 3}, 'reasons': arr(reason),
                  'evidence': arr(evidence)})
    rule = obj({'name': text, 'version': text})
    count = {'type': ['integer', 'null'], 'minimum': 0}
    return obj({
        'method': obj({'name': text, 'version': text, 'reference': optional}),
        'synthesis_id': text,
        'outcome': text,
        'study_ids': dict(arr(text), minItems=1),
        'starting_level': {'anyOf': [obj({'level': text, 'reasons': arr(reason)}), {'type': 'null'}]},
        'domains': dict(arr(domain), minItems=1),
        'rating': obj({'level': text, 'rule': rule, 'reasons': arr(reason)}),
        'levels': arr(obj({'level': text, 'meaning': text})),
        'phrases': arr(obj({'phrase': text, 'meaning': text})),
        'summary': {'anyOf': [obj({'studies': count, 'participants': count, 'relative_effect': optional,
                                   'absolute_effect': optional}), {'type': 'null'}]},
        'method_changes': arr(text),
        'evidence': dict(arr(evidence), minItems=1),
        'resolution': {'anyOf': [obj({'resolves': dict(arr(text), minItems=1), 'how': text}), {'type': 'null'}]},
        'basis': obj({'study_table_edition': optional}),
    })


def validate(decision: dict) -> None:
    """Raise ValueError unless a certainty decision carries an assessment that matches its subject and its deciders."""
    if not isinstance(decision.get('subject_id'), str) or not decision['subject_id']:
        raise ValueError('A certainty decision names its subject in subject_id, a correction included')
    found = SUBJECT.fullmatch(decision['subject_id'])
    if found is None:
        raise ValueError('A certainty subject is certainty:SYNTHESIS, the synthesis whose outcome it rates')
    assessment = decision.get('certainty')
    if assessment is None:
        raise ValueError('A certainty decision must carry its certainty assessment')
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(assessment))
    if error is not None:
        raise ValueError('Invalid certainty assessment at ' + error.json_path + ': ' + error.message[:160])
    if (decision.get('decided_by') or {}).get('kind') == 'software':
        raise ValueError('Software may only propose a certainty rating; a person decides it')
    if found['synthesis'] != assessment['synthesis_id']:
        raise ValueError('The certainty assessment names a different synthesis from its subject')
    ids = [d['id'] for d in assessment['domains']]
    if len(set(ids)) != len(ids):
        raise ValueError('Each certainty domain is judged once')
    for domain in assessment['domains']:
        if domain['direction'] == 'none' and domain['steps'] not in (0, None):
            raise ValueError(f"Domain {domain['id']} moves the rating no levels, so it records no steps")
    if len(set(assessment['study_ids'])) != len(assessment['study_ids']):
        raise ValueError('Each supporting study is named once')
    if decision.get('judgement') != assessment['rating']['level']:
        raise ValueError('The decision judgement must be the rating\'s level')


def _level(text: str | None) -> int | None:
    value = normalised_label(text or '')
    return GRADE_LEVELS.index(value) if value in GRADE_LEVELS else None


def algorithm(assessment: dict) -> dict:
    """The GRADE level the starting level and the recorded steps reach, beside the recorded rating."""
    start = _level((assessment['starting_level'] or {}).get('level'))
    applies = normalised_label(assessment['method']['name']) == 'grade' and start is not None and all(
        d['direction'] == 'none' or isinstance(d['steps'], int) for d in assessment['domains'])
    if not applies:
        return {'applies': False, 'rule': RULE, 'level': None}
    moved = sum(-(d['steps'] or 0) if d['direction'] == 'down' else (d['steps'] or 0) if d['direction'] == 'up' else 0
                for d in assessment['domains'])
    return {'applies': True, 'rule': RULE, 'level': GRADE_LEVELS[max(0, min(3, start + moved))]}


def _entry_view(row: dict) -> dict:
    decision, assessment = row['decision'], row['decision']['certainty']
    computed = algorithm(assessment)
    rating = assessment['rating']
    level = computed['level']

    def words(reasons: list[dict]) -> dict:
        return _reasons(reasons, decision)
    return {'entry_id': row['id'], 'subject_id': row['subject'], 'recorded_at': row['recorded_at'],
            'replaces': row.get('replaces'), 'status': decision['status'],
            'standing': standing(decision, second_check(row)), 'second_person_check': second_check(row) is None,
            'counts_as_review_assessment': decision['status'] in ('accepted', 'modified')
                                           and (decision.get('decided_by') or {}).get('kind') == 'person',
            'proposed_by': decision.get('proposed_by'), 'proposer': _actor(decision.get('proposed_by')),
            'decided_by': decision.get('decided_by'), 'checked_by': decision.get('checked_by'),
            'reason': decision['reason'], 'decision_evidence': decision['evidence'],
            'method': assessment['method'], 'synthesis_id': assessment['synthesis_id'], 'outcome': assessment['outcome'],
            'study_ids': assessment['study_ids'],
            'starting_level': None if assessment['starting_level'] is None else {
                'level': _label(assessment['starting_level']['level']), **words(assessment['starting_level']['reasons'])},
            'domains': [{'id': d['id'], 'name': d['name'], 'judgement': _label(d['judgement']), 'direction': d['direction'],
                         'steps': d['steps'], **words(d['reasons']), 'evidence': d['evidence']}
                        for d in assessment['domains']],
            'rating': {'level': _label(rating['level']), 'rule': rating['rule'], **words(rating['reasons']),
                       'algorithm': None if level is None else {
                           'level': _label(level.replace('_', ' ').capitalize()),
                           'differs': level != normalised_label(rating['level'])}},
            'levels': assessment['levels'], 'phrases': assessment['phrases'], 'summary': assessment['summary'],
            'method_changes': assessment['method_changes'], 'evidence': assessment['evidence'],
            'resolution': assessment['resolution'], 'basis': assessment['basis'],
            'algorithm_rule': computed['rule'] if computed['applies'] else None}


def _substance(assessment: dict) -> str:
    return json.dumps({k: v for k, v in assessment.items() if k not in ('basis', 'resolution')}, sort_keys=True)


def _judged(assessment: dict) -> tuple:
    return (normalised_label(assessment['rating']['level']),
            tuple((d['id'], normalised_label(d['judgement'])) for d in assessment['domains']))


def _where(graph: dict, synthesis: dict | None) -> tuple[list[str], list[int]]:
    """The claims that state this synthesis's finding and the summary paragraphs that cite them."""
    if synthesis is None:
        return [], []
    results = set(synthesis.get('study_result_ids') or [])
    claims = list(dict.fromkeys([*(synthesis.get('claim_ids') or []),
                                 *(c['id'] for c in graph.get('claims') or [] if isinstance(c, dict)
                                   and isinstance(c.get('id'), str) and results & set(c.get('study_result_ids') or []))]))
    summary = [n for n, paragraph in enumerate(graph.get('executive_summary') or [], 1)
               if isinstance(paragraph, dict) and set(paragraph.get('claim_ids') or []) & set(claims)]
    return claims, summary


def _synthesis_changes(editions: list[dict], since: str | None, synthesis: str) -> list[str]:
    if since is None:
        return []
    numbers = [e.get('sha256') for e in editions]
    if since not in numbers:
        return []
    return [f"Study table edition {edition.get('number')} changed synthesis {synthesis} "
            f"({', '.join(change.get('fields') or []) or 'its record'})."
            for edition in editions[numbers.index(since) + 1:] for change in edition.get('changes') or []
            if change.get('synthesis_id') == synthesis]


def review(graph: dict, entries: list[dict], bias: dict | None = None, last_entry: str | None = None,
           missing: dict | None = None) -> dict:
    """Every recorded certainty rating beside its synthesis, with where the finding appears and inputs changed since."""
    syntheses = {s['id']: s for s in graph.get('syntheses') or [] if isinstance(s, dict) and isinstance(s.get('id'), str)}
    editions = [e for e in graph.get('study_table_editions') or [] if isinstance(e, dict)]
    readable, unreadable = _subjects(entries, 'certainty:')
    by_subject: dict[str, list[dict]] = {}
    for row in readable:
        by_subject.setdefault(row['subject'], []).append(row)
    bias_changed = {}
    for study in (bias or {}).get('studies') or []:
        for found in study.get('assessments') or []:
            if found.get('changed') or found.get('disputed'):
                bias_changed.setdefault(study['study_id'], []).append(found['subject_id'])
    views: dict[str, dict] = {}
    flags = []
    for subject, history in by_subject.items():
        decided, proposals, earlier = _current(history, 'certainty')
        latest = (decided or history)[-1]['decision']['certainty']
        identifier = latest['synthesis_id']
        synthesis = syntheses.get(identifier)
        changes, notes = [], []
        for row in decided:
            pinned = row['decision']['certainty']['basis']['study_table_edition']
            changes.extend(_synthesis_changes(editions, pinned, identifier))
            for study in row['decision']['certainty']['study_ids']:
                changes.extend(_edition_changes(editions, pinned, study,
                                                set(synthesis.get('study_result_ids') or []) if synthesis else None))
            note = unpinned(editions, pinned, 'rating')
            notes.extend([note] if note else [])
        changes = list(dict.fromkeys(changes))
        look_again = list(dict.fromkeys([*notes, *changes]))
        binding = []
        if synthesis is not None:
            contributing = set(synthesis.get('study_ids') or [])
            rated = set(latest['study_ids'])
            binding.extend({'kind': 'study_left', 'study_id': s,
                            'text': f'Study {s} supports this rating but does not contribute to synthesis {identifier}.'}
                           for s in sorted(rated - contributing))
            binding.extend({'kind': 'study_added', 'study_id': s,
                            'text': f'Study {s} contributes to synthesis {identifier} but this rating does not name it.'}
                           for s in sorted(contributing - rated))
        bias_notes = [f"The bias assessment {name} of study {s}, which supports this rating, changed or is disputed."
                      for s in latest['study_ids'] for name in bias_changed.get(s, [])]
        from .missing_results import link
        gap = link(missing, identifier)
        gap_notes = [f"The missing-results assessment {gap['subject_id']} of this synthesis changed or is disputed."] \
            if gap and (gap['changed'] or gap['disputed']) else []
        disputed = len({_judged(row['decision']['certainty']) for row in decided}) > 1
        standing_now = {_substance(row['decision']['certainty']) for row in decided}
        changed = [row for row in earlier if row['decision']['status'] not in ('proposed', 'rejected')
                   and _substance(row['decision']['certainty']) not in standing_now]
        claims, summary = _where(graph, synthesis)
        reason = None
        if notes and not (changes or binding or bias_notes or gap_notes):
            flags.append({'kind': 'look_again', 'target': {'kind': 'certainty', 'id': subject}, 'subject_id': subject,
                          'reason': ' '.join(notes)})
        if changes or binding or bias_notes or gap_notes:
            reason = f'An input to the certainty rating of {identifier} changed after it was recorded.'
            flags.append({'kind': 'look_again', 'target': {'kind': 'certainty', 'id': subject}, 'subject_id': subject,
                          'reason': ' '.join([*notes, *changes, *(b['text'] for b in binding), *bias_notes, *gap_notes])})
        elif changed:
            reason = f'The certainty rating of {identifier} changed after this was written.'
        elif disputed:
            reason = f'The certainty rating of {identifier} has disagreeing current decisions and no recorded resolution.'
        dependents = []
        if reason is not None:
            dependents = ([{'kind': 'claim', 'id': c} for c in claims]
                          + [{'kind': 'summary_paragraph', 'id': str(n)} for n in summary]
                          + [{'kind': 'evidence_table', 'id': identifier}, {'kind': 'abstract', 'id': identifier},
                             {'kind': 'discussion', 'id': 'review'}])
            flags.extend({'kind': 'look_again', 'target': item, 'subject_id': subject, 'reason': reason}
                         for item in dependents)
        views[identifier] = {
            'subject_id': subject, 'synthesis_id': identifier, 'outcome': latest['outcome'],
            'current': [_entry_view(row) for row in decided], 'proposals': [_entry_view(row) for row in proposals],
            'earlier': [_entry_view(row) for row in earlier], 'disputed': disputed,
            'dispute': 'The current certainty ratings disagree. No resolution was recorded.' if disputed else None,
            'resolutions': [_entry_view(row) for row in decided if row['decision']['certainty']['resolution']],
            'look_again': look_again, 'binding': binding, 'bias_changes': bias_notes, 'missing_results': gap,
            'missing_changes': gap_notes,
            'dependents_to_recheck': dependents, 'claim_ids': claims, 'summary_paragraphs': summary}
    rows = []
    for identifier, synthesis in syntheses.items():
        found = views.pop(identifier, None)
        claims, summary = _where(graph, synthesis)
        rows.append({'synthesis_id': identifier, 'outcome': synthesis.get('outcome'), 'study_ids': synthesis.get('study_ids') or [],
                     'certainty': found, 'rated': bool(found and not found['disputed'] and any(e['counts_as_review_assessment'] for e in found['current'])), 'claim_ids': claims,
                     'summary_paragraphs': summary})
    return {'last_entry': last_entry, 'separate_from': SEPARATE, 'syntheses': rows, 'unattached': list(views.values()),
            'unreadable': unreadable, 'flags': flags,
            'counts': {'syntheses': len(rows), 'rated': sum(r['rated'] for r in rows),
                       'proposals_not_checked': sum(len(r['certainty']['proposals']) for r in rows if r['certainty']),
                       'disputed': sum(bool(r['certainty'] and r['certainty']['disputed']) for r in rows)}}


def rated(reviewed: dict) -> list[tuple[dict, dict]]:
    """Each synthesis with its one standing rating a person decided, undisputed."""
    found = []
    for row in reviewed['syntheses']:
        certainty = row['certainty']
        if certainty is None or certainty['disputed']:
            continue
        decided = [e for e in certainty['current'] if e['counts_as_review_assessment']]
        if decided:
            found.append((row, decided[-1]))
    return found


def statement(row: dict, entry: dict) -> str:
    """The rating in one line, as it appears beside the finding."""
    return (f"Certainty of the evidence for {entry['outcome']} ({entry['method']['name']}): "
            f"{entry['rating']['level']['text']}")


def response_schema() -> dict[str, Any]:
    """The typed response of the certainty read action."""
    from .discussion import response_schema as discussion_schema
    text, optional = {'type': 'string'}, {'type': ['string', 'null']}
    actor = {'type': ['object', 'null']}
    label = obj({'text': text, 'value': text})
    reasons = {'reasons': arr({'type': 'object'}), 'reason_given': {'type': 'boolean'}, 'reason_text': optional}
    domain = obj({'id': text, 'name': text, 'judgement': label, 'direction': enum('down', 'up', 'none'),
                  'steps': {'type': ['integer', 'null']}, **reasons, 'evidence': arr({'type': 'object'})})
    algorithmic = {'anyOf': [obj({'level': label, 'differs': {'type': 'boolean'}}), {'type': 'null'}]}
    entry = obj({'entry_id': text, 'subject_id': text, 'recorded_at': text, 'replaces': optional, 'status': text,
                 'standing': text, 'second_person_check': {'type': 'boolean'},
                 'counts_as_review_assessment': {'type': 'boolean'}, 'proposed_by': actor, 'proposer': optional,
                 'decided_by': actor, 'checked_by': actor, 'reason': text, 'decision_evidence': arr(text),
                 'method': {'type': 'object'}, 'synthesis_id': text, 'outcome': text, 'study_ids': arr(text),
                 'starting_level': {'anyOf': [obj({'level': label, **reasons}), {'type': 'null'}]},
                 'domains': arr(domain),
                 'rating': obj({'level': label, 'rule': {'type': 'object'}, **reasons, 'algorithm': algorithmic}),
                 'levels': arr({'type': 'object'}), 'phrases': arr({'type': 'object'}),
                 'summary': {'type': ['object', 'null']}, 'method_changes': arr(text), 'evidence': arr({'type': 'object'}),
                 'resolution': {'type': ['object', 'null']}, 'basis': {'type': 'object'},
                 'algorithm_rule': {'type': ['object', 'null']}})
    target = obj({'kind': text, 'id': text})
    binding = obj({'kind': enum('study_left', 'study_added'), 'study_id': text, 'text': text})
    subject = obj({'subject_id': text, 'synthesis_id': text, 'outcome': text, 'current': arr(entry),
                   'proposals': arr(entry), 'earlier': arr(entry), 'disputed': {'type': 'boolean'}, 'dispute': optional,
                   'resolutions': arr(entry), 'look_again': arr(text), 'binding': arr(binding),
                   'bias_changes': arr(text), 'missing_results': {'type': ['object', 'null']},
                   'missing_changes': arr(text),
                   'dependents_to_recheck': arr(target), 'claim_ids': arr(text),
                   'summary_paragraphs': arr({'type': 'integer'})})
    synthesis = obj({'synthesis_id': text, 'outcome': optional, 'study_ids': arr(text),
                     'certainty': {'anyOf': [subject, {'type': 'null'}]}, 'rated': {'type': 'boolean'},
                     'claim_ids': arr(text), 'summary_paragraphs': arr({'type': 'integer'})})
    flag = obj({'kind': text, 'target': target, 'subject_id': text, 'reason': text})
    counts = obj({name: {'type': 'integer', 'minimum': 0}
                  for name in ('syntheses', 'rated', 'proposals_not_checked', 'disputed')})
    unreadable = obj({'entry_id': text, 'subject_id': text, 'problem': text})
    return obj({'key': text, 'last_entry': optional, 'separate_from': text, 'syntheses': arr(synthesis),
                'unattached': arr(subject), 'unreadable': arr(unreadable), 'flags': arr(flag), 'counts': counts,
                'discussion': discussion_schema()})


def checklist_answers(reviewed: dict) -> dict[str, tuple[str, list[dict]]]:
    """PRISMA answers for items 15 and 22 and the abstract, from decided certainty ratings only."""
    found = rated(reviewed)
    if not found:
        return {}
    entries = [e for _, e in found]
    ids = [e['entry_id'] for e in entries]

    def passage(text: str) -> dict:
        return {'text': text, 'evidence': list(dict.fromkeys(ids)), 'supplier': 'author'}
    methods = sorted({f"{e['method']['name']} (version {e['method']['version']})"
                      + (f". {e['method']['reference']}" if e['method']['reference'] else '') for e in entries})
    factors = list(dict.fromkeys(d['name'] for e in entries for d in e['domains']))
    rules = sorted({f"{e['rating']['rule']['name']} (version {e['rating']['rule']['version']})" for e in entries})
    levels = list(dict.fromkeys(f"{lv['level']}: {lv['meaning']}" for e in entries for lv in e['levels']))
    phrases = list(dict.fromkeys(f"\"{p['phrase']}\": {p['meaning']}" for e in entries for p in e['phrases']))
    changes = list(dict.fromkeys(c for e in entries for c in e['method_changes']))
    people = sorted({_actor(e['decided_by']) for e in entries})
    checked = sum(1 for e in entries if e['second_person_check'])
    disputed = [r['certainty']['subject_id'] for r in reviewed['syntheses'] if r['certainty'] and r['certainty']['disputed']]
    proposals = [p for r in reviewed['syntheses'] if r['certainty'] for p in r['certainty']['proposals']
                 if (p['proposed_by'] or {}).get('kind') == 'software']
    adopted = [e for e in entries if (e['proposed_by'] or {}).get('kind') == 'software']
    software = sorted({_actor(e['proposed_by']) for e in [*proposals, *adopted]})
    starting = [f"{e['outcome']}: started at {e['starting_level']['level']['text']}"
                + (f" ({' '.join(r['text'] for r in e['starting_level']['reasons'])})" if e['starting_level']['reasons'] else '')
                for e in entries if e['starting_level']]
    by_outcome = [f"{e['outcome']} ({row['synthesis_id']}): {e['rating']['level']['text']}"
                  + (f"; {e['summary']['studies']} studies" if (e['summary'] or {}).get('studies') is not None else '')
                  + (f", {e['summary']['participants']} participants" if (e['summary'] or {}).get('participants') is not None else '')
                  for row, e in found]
    reasons = []
    for _, e in found:
        moved = [d for d in e['domains'] if d['direction'] != 'none']
        for d in moved:
            why = ' '.join(r['text'] for r in d['reasons']) or d['reason_text']
            reasons.append(f"{e['outcome']}, {d['name']} ({d['judgement']['text']}, rated {d['direction']}"
                           + (f" {d['steps']} level{'s' if d['steps'] != 1 else ''}" if d['steps'] else '') + f"): {why}")
        overall = ' '.join(r['text'] for r in e['rating']['reasons'])
        if overall:
            reasons.append(f"{e['outcome']}, overall: {overall}")
    places = []
    for row, e in found:
        where = ['the synthesis', 'the evidence summary table', 'the abstract', 'the HTML report']
        if row['summary_paragraphs']:
            where.append('executive summary paragraph' + ('s ' if len(row['summary_paragraphs']) > 1 else ' ')
                         + ', '.join(map(str, row['summary_paragraphs'])))
        if row['claim_ids']:
            where.append('claim' + ('s ' if len(row['claim_ids']) > 1 else ' ') + ', '.join(row['claim_ids']))
        places.append(f"{e['outcome']}: shown in {', '.join(where)}.")
    process = [f"Decided by {', '.join(people)}. {checked} of {len(entries)} ratings were checked by a second person.",
               *dict.fromkeys(e['reason'] for e in entries)]
    if disputed:
        process.append(f"{len(disputed)} ratings have disagreeing current decisions with no recorded resolution "
                       f"({', '.join(disputed)}).")
    answers = {
        '15:1': ('complete', [passage('; '.join(methods))]),
        '15:2': ('complete', [passage('Factors considered: ' + '; '.join(factors) + '.')]),
        '15:3': ('complete' if levels else 'partial', [passage('\n'.join(
            ['Overall level by: ' + '; '.join(rules), *starting,
             *(['Levels: ' + '; '.join(levels)] if levels else ['No definition of each level was recorded.'])]))]),
        '15:5': ('complete', [passage('\n'.join(changes) if changes else 'No change to the method was recorded.')]),
        '15:6': ('complete' if not disputed else 'partial', [passage('\n'.join(process))]),
        '15:8': ('complete', [passage(
            f"Software proposed {len(proposals) + len(adopted)} ratings ({'; '.join(software)}): {len(adopted)} decided "
            f"by a person, {len(proposals)} still proposed, not checked. A proposal counts only once a person decides it."
            if software else 'No automation tool proposed or made these ratings.')]),
        '15:9': ('complete', [passage('Each rating is reported with its synthesis, in an evidence summary table with '
                                      'reasons as footnotes, in the abstract and beside the executive summary '
                                      'paragraphs that state the finding.')]),
        '22:1': ('complete' if all(r['rated'] for r in reviewed['syntheses']) else 'partial', [passage('\n'.join(by_outcome))]),
        '22:2': ('complete' if reasons else 'partial',
                 [passage('\n'.join(reasons) if reasons else 'No reason for rating down or up was recorded.')]),
        '22:3': ('complete', [passage('\n'.join(places))]),
        'abstract-9:1': ('partial', [passage('Certainty of the evidence: ' + '; '.join(
            f"{e['outcome']} {e['rating']['level']['text'].lower()}" for _, e in found) + '.')]),
    }
    if phrases:
        answers['15:10'] = ('complete', [passage('\n'.join(phrases))])
    return answers


def html(reviewed: dict) -> list[str]:
    """Report sections with the evidence summary table and each outcome's rating, reasons and notices."""
    def where(items: list[dict]) -> str:
        return '; '.join(escape(f"{e['document']}, {e['location']}") for e in items)

    def why(part: dict) -> str:
        return ('<br>'.join(escape(f"{r['text']} ({r['location']}; from the {r['source']})") for r in part['reasons'])
                or escape(part['reason_text'] or ''))

    def cell(value: object) -> str:
        return escape('Not recorded' if value is None else str(value))

    def notices(found: dict) -> list[str]:
        lines = ['<p>' + escape(found['dispute']) + '</p>'] if found['dispute'] else []
        lines.extend('<p>Look again: ' + escape(note) + '</p>' for note in found['look_again'])
        lines.extend('<p>' + escape(b['text']) + '</p>' for b in found['binding'])
        lines.extend('<p>' + escape(note) + '</p>' for note in [*found['bias_changes'], *found['missing_changes']])
        if found['missing_results']:
            gap = found['missing_results']
            lines.append(f"<p>Missing results: {escape(gap['judgement'] or ('disputed' if gap['disputed'] else 'not decided'))} "
                         f"({escape(gap['subject_id'])}).</p>")
        if found['dependents_to_recheck']:
            lines.append('<p>Look again at ' + escape(', '.join(f"{d['kind'].replace('_', ' ')} {d['id']}"
                                                                for d in found['dependents_to_recheck'])) + '.</p>')
        return lines

    def entry(e: dict) -> list[str]:
        lines = [f"<h4>{escape(e['outcome'])} · {escape(e['method']['name'])} {escape(e['method']['version'])} · "
                 f"{escape(e['rating']['level']['text'])} · {escape(e['standing'])}</h4>"]
        if e['proposer']:
            lines.append(f"<p>Proposed by {escape(e['proposer'])}.</p>")
        lines.append(f"<p>Entry {escape(e['entry_id'])}, recorded {escape(e['recorded_at'])}. Supporting studies: "
                     f"{escape(', '.join(e['study_ids']))}. {escape(e['reason'])}</p>")
        if e['starting_level']:
            lines.append(f"<p>Starting level: {escape(e['starting_level']['level']['text'])}. {why(e['starting_level'])}</p>")
        lines.append('<table><thead><tr><th>Domain</th><th>Judgement</th><th>Effect on the rating</th><th>Reasons</th>'
                     '<th>Evidence</th></tr></thead><tbody>')
        for d in e['domains']:
            moved = 'none' if d['direction'] == 'none' else f"{d['direction']} {d['steps'] if d['steps'] is not None else 'by an unrecorded number of'} level(s)"
            lines.append(f"<tr><td>{escape(d['name'])}</td><td>{escape(d['judgement']['text'])}</td><td>{escape(moved)}</td>"
                         f"<td>{why(d)}</td><td>{where(d['evidence'])}</td></tr>")
        rule, algorithmic = e['rating']['rule'], e['rating']['algorithm']
        lines.append(f"<tr><td>Rating · {escape(rule['name'])} (version {escape(rule['version'])})</td>"
                     f"<td>{escape(e['rating']['level']['text'])}</td><td>"
                     + (f"GRADE count from the recorded steps: {escape(algorithmic['level']['text'])}. The recorded rating stands."
                        if algorithmic and algorithmic['differs'] else '') + f"</td><td>{why(e['rating'])}</td><td></td></tr>")
        lines.append('</tbody></table>')
        if e['levels']:
            lines.append('<p>Levels: ' + escape('; '.join(f"{lv['level']}: {lv['meaning']}" for lv in e['levels'])) + '</p>')
        if e['phrases']:
            lines.append('<p>Phrases: ' + escape('; '.join(f"\"{p['phrase']}\": {p['meaning']}" for p in e['phrases'])) + '</p>')
        lines.append('<p>Evidence: ' + where(e['evidence']) + '</p>')
        if e['method_changes']:
            lines.append('<p>Changes to the method: ' + escape('; '.join(e['method_changes'])) + '</p>')
        if e['resolution']:
            lines.append(f"<p>Resolves {escape(', '.join(e['resolution']['resolves']))}: {escape(e['resolution']['how'])}</p>")
        return lines

    lines = ['<section id="certainty"><h2>Certainty of the evidence by outcome</h2>', '<p>' + escape(reviewed['separate_from']) + '</p>']
    table = rated(reviewed)
    if table:
        lines.append('<table id="evidence-summary"><caption>Evidence summary</caption><thead><tr><th>Outcome</th>'
                     '<th>Studies</th><th>Participants</th><th>Relative effect</th><th>Absolute effect</th>'
                     '<th>Certainty</th><th>Reasons</th></tr></thead><tbody>')
        for row, e in table:
            summary = e['summary'] or {}
            down = '; '.join(f"{d['name']}: {d['judgement']['text']}" for d in e['domains'] if d['direction'] != 'none')
            lines.append(f"<tr><td>{escape(e['outcome'])}</td><td>{cell(summary.get('studies'))}</td>"
                         f"<td>{cell(summary.get('participants'))}</td><td>{cell(summary.get('relative_effect'))}</td>"
                         f"<td>{cell(summary.get('absolute_effect'))}</td><td>{escape(e['rating']['level']['text'])}</td>"
                         f"<td>{escape(down or 'Not rated down or up')}</td></tr>")
        lines.append('</tbody></table>')
    for row in reviewed['syntheses']:
        lines.append(f"<article id=\"certainty-{escape(row['synthesis_id'])}\"><h3>{escape(row['synthesis_id'])} · "
                     f"{escape(row['outcome'] or 'Outside the planned outcomes')}</h3>")
        found = row['certainty']
        if found is None:
            lines.append('<p>No certainty rating was recorded for this outcome.</p>')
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
        lines.append(f"<article><h3>Certainty rating for {escape(found['synthesis_id'])}, a synthesis not in the review</h3>")
        lines.extend(notices(found))
        for e in [*found['current'], *found['proposals']]:
            lines.extend(entry(e))
        lines.append('</article>')
    for row in reviewed['unreadable']:
        lines.append(f"<p>Entry {escape(row['entry_id'])} ({escape(row['subject_id'])}) could not be read as a certainty "
                     f"rating and is shown in the decision history only: {escape(row['problem'])}</p>")
    lines.append('</section>')
    return lines


def read(view: dict, entries: list[dict], ledger: dict | None, last_entry: str | None) -> dict:
    """Certainty by outcome with the review's discussion, from a saved review and its decision history."""
    from . import assessments, discussion, missing_results
    graph = view.get('answer') or {}
    bias = assessments.review(graph, entries, ledger, last_entry)
    missing = missing_results.review(graph, entries, last_entry)
    found = review(graph, entries, bias, last_entry, missing)
    found['discussion'] = discussion.review(entries, found, bias, view, ledger)
    return found
