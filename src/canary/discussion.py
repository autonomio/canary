"""The review's discussion: the recorded interpretation and implications, and its limitations kept apart by whether
they lie in the included studies or in the review's own methods."""
from html import escape
from typing import Any

import jsonschema

from .assessments import _actor, _current, _subjects, second_check, standing
from .coverage_protocol import arr, enum, obj

SUBJECT = 'discussion:review'


def _citing(schema: dict[str, Any]) -> dict[str, Any]:
    """The same part, which may also name the recorded material it cites."""
    schema['properties']['cites'] = arr({'type': 'string', 'pattern': r'\S'})
    return schema


def schema() -> dict[str, Any]:
    """The discussion carried by a decision whose subject is discussion:review. A drafted discussion names, in each
    part's cites, the recorded entries and saved-review paths that part draws on."""
    text = {'type': 'string', 'pattern': r'\S'}
    optional = {'type': ['string', 'null']}
    evidence = obj({'source': enum('study', 'review', 'register', 'other'), 'document': text, 'location': text,
                    'text': optional})
    return obj({
        'interpretation': {'anyOf': [_citing(obj({'text': text, 'other_evidence': arr(evidence)})), {'type': 'null'}]},
        'limitations': arr(_citing(obj({'kind': enum('evidence', 'review'), 'text': text, 'impact': optional,
                                         'evidence': arr(evidence)}))),
        'implications': _citing(obj({'practice': optional, 'policy': optional, 'research': optional})),
        'resolution': {'anyOf': [obj({'resolves': dict(arr(text), minItems=1), 'how': text}), {'type': 'null'}]},
    })


def validate(decision: dict) -> None:
    """Raise ValueError unless a discussion decision carries a discussion a person decided."""
    if decision.get('subject_id') != SUBJECT:
        raise ValueError(f'A discussion decision names its subject as {SUBJECT}, a correction included')
    discussion = decision.get('discussion')
    if discussion is None:
        raise ValueError('A discussion decision must carry its discussion')
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(discussion))
    if error is not None:
        raise ValueError('Invalid discussion at ' + error.json_path + ': ' + error.message[:160])
    if (decision.get('decided_by') or {}).get('kind') == 'software':
        raise ValueError('Software may only propose a discussion; a person decides it')


def _view(row: dict) -> dict:
    decision = row['decision']
    return {'entry_id': row['id'], 'recorded_at': row['recorded_at'], 'replaces': row.get('replaces'),
            'status': decision['status'], 'standing': standing(decision, second_check(row)),
            'proposer': _actor(decision.get('proposed_by')), 'proposed_by': decision.get('proposed_by'),
            'decided_by': decision.get('decided_by'), 'reason': decision['reason'], 'evidence': decision['evidence'],
            **decision['discussion']}


def _evidence_limits(certainty: dict, bias: dict) -> list[dict]:
    from .certainty import rated
    found = []
    for row, entry in rated(certainty):
        for domain in entry['domains']:
            if domain['direction'] == 'down':
                why = ' '.join(r['text'] for r in domain['reasons'])
                found.append({'text': f"{entry['outcome']}: {domain['name']} ({domain['judgement']['text']})." + (f' {why}' if why else ''),
                              'source': 'recorded', 'entry_id': entry['entry_id']})
    for study in bias.get('studies') or []:
        for subject in study.get('assessments') or []:
            for entry in subject.get('current') or []:
                if entry.get('counts_as_review_assessment') and entry.get('overall') and \
                        entry['overall']['judgement']['value'] != 'low':
                    found.append({'text': f"{study['study_id']}: risk of bias {entry['overall']['judgement']['text']} "
                                          f"({entry['method']['name']}).", 'source': 'recorded',
                                  'entry_id': entry['entry_id']})
    return found


def _review_limits(view: dict, ledger: dict | None) -> list[dict]:
    from .prisma import selection_summary
    found = [{'text': line, 'source': 'canary_record', 'entry_id': None, 'path': '/coverage/discovered_candidates'}
             for line in selection_summary(view)]
    queries = ((view.get('coverage') or {}).get('search_progress') or {}).get('queries') or {}
    unfinished = [k for k, q in queries.items() if isinstance(q, dict) and q.get('complete') is not True]
    if unfinished:
        found.append({'text': f"{len(unfinished)} of {len(queries)} searches did not run to completion "
                              f"({', '.join(unfinished)}).", 'source': 'canary_record', 'entry_id': None,
                      'path': '/coverage/search_progress/queries'})
    unheld = [r for r in (ledger or {}).get('unheld') or [] if isinstance(r, dict)]
    if unheld:
        found.append({'text': f"Canary holds no text of {len(unheld)} included "
                              f"{'report' if len(unheld) == 1 else 'reports'} "
                              f"({', '.join(str(r.get('id')) for r in unheld)}); people read "
                              f"{'it' if len(unheld) == 1 else 'them'} and Canary could not check what was taken from "
                              f"{'it' if len(unheld) == 1 else 'them'}.", 'source': 'canary_record', 'entry_id': None,
                      'path': '/methods/records/unheld'})
    return found


INPUTS = {'certainty:': 'certainty rating', 'bias:': 'bias assessment'}


def _changed_since(entries: list[dict], decided: list[dict]) -> list[tuple[str, str]]:
    """Ratings and bias assessments recorded after the material the decided discussion rests on, as (entry, reason): after
    the draft it accepts or edits was written, or else after the decision."""
    from .review_history import subject_id
    if not decided:
        return []
    position = {row['id']: n for n, row in enumerate(entries)}
    rows = {row['id']: row for row in entries}

    def basis(row: dict) -> tuple[int, bool]:
        drafted = rows.get(row.get('replaces') or '')
        if drafted is not None and drafted['decision'].get('status') == 'proposed':
            return position[drafted['id']], True
        return position.get(row['id'], -1), False
    since, drafted = max(basis(row) for row in decided)
    moment = 'the discussion draft was written' if drafted else 'the discussion was decided'

    subjects: dict[str, str] = {}
    found = []
    for n, row in enumerate(entries):
        try:
            subject = subjects[row['id']] = subject_id(row, subjects.get(row.get('replaces'), row['id']))
            status = row['decision']['status']
        except (KeyError, TypeError, AttributeError):
            continue
        kind = next((name for prefix, name in INPUTS.items() if isinstance(subject, str) and subject.startswith(prefix)), None)
        if n > since and kind and status not in ('proposed', 'rejected'):
            found.append((row['id'], f"The {kind} {subject.partition(':')[2]} was recorded after {moment} "
                                     f"(entry {row['id'][:12]})."))
    return found


def review(entries: list[dict], certainty: dict, bias: dict, view: dict, ledger: dict | None) -> dict:
    """The recorded discussion beside the limitations Canary can name, split by where each one lies. A rating or bias
    assessment recorded after the discussion was decided flags it."""
    readable, unreadable = _subjects(entries, SUBJECT)
    decided, proposals, earlier = _current(readable, 'discussion') if readable else ([], [], [])
    current = [_view(row) for row in decided]
    recorded = [lim for d in current for lim in d['limitations']]
    changed = _changed_since(entries, decided)
    look_again = list(dict.fromkeys([*(f['reason'] for f in certainty.get('flags') or []
                                       if f['target'] == {'kind': 'discussion', 'id': 'review'}),
                                     *(reason for _, reason in changed)]))
    return {'subject_id': SUBJECT, 'current': current, 'proposals': [_view(row) for row in proposals],
            'earlier': [_view(row) for row in earlier], 'disputed': len(current) > 1, 'unreadable': unreadable,
            'limitations': {
                'evidence': [*({'text': lim['text'] + (f" Impact: {lim['impact']}" if lim['impact'] else ''),
                                'source': 'discussion', 'entry_id': None} for lim in recorded if lim['kind'] == 'evidence'),
                             *_evidence_limits(certainty, bias)],
                'review': [*({'text': lim['text'] + (f" Impact: {lim['impact']}" if lim['impact'] else ''),
                              'source': 'discussion', 'entry_id': None} for lim in recorded if lim['kind'] == 'review'),
                           *_review_limits(view, ledger)]},
            'look_again': [f'The discussion was recorded before this changed: {reason}' for reason in look_again],
            'changed_inputs': [entry for entry, _ in changed]}


def response_schema() -> dict[str, Any]:
    """The discussion part of the certainty read action."""
    text, optional = {'type': 'string'}, {'type': ['string', 'null']}
    limit = {'type': 'object', 'required': ['text', 'source', 'entry_id'], 'additionalProperties': False,
             'properties': {'text': text, 'source': enum('discussion', 'recorded', 'canary_record'), 'entry_id': optional,
                            'path': text}}
    evidence = obj({'source': text, 'document': text, 'location': text, 'text': optional})
    entry = obj({'entry_id': text, 'recorded_at': text, 'replaces': optional, 'status': text, 'standing': text,
                 'proposer': optional, 'proposed_by': {'type': ['object', 'null']}, 'decided_by': {'type': ['object', 'null']},
                 'reason': text, 'evidence': arr(text),
                 'interpretation': {'anyOf': [_citing(obj({'text': text, 'other_evidence': arr(evidence)})), {'type': 'null'}]},
                 'limitations': arr(_citing(obj({'kind': enum('evidence', 'review'), 'text': text, 'impact': optional,
                                                 'evidence': arr(evidence)}))),
                 'implications': _citing(obj({'practice': optional, 'policy': optional, 'research': optional})),
                 'resolution': {'anyOf': [obj({'resolves': arr(text), 'how': text}), {'type': 'null'}]}})
    unreadable = obj({'entry_id': text, 'subject_id': text, 'problem': text})
    return obj({'subject_id': text, 'current': arr(entry), 'proposals': arr(entry), 'earlier': arr(entry),
                'disputed': {'type': 'boolean'}, 'unreadable': arr(unreadable),
                'limitations': obj({'evidence': arr(limit), 'review': arr(limit)}), 'look_again': arr(text),
                'changed_inputs': arr(text)})


def checklist_answers(discussed: dict) -> dict[str, tuple[str, list[dict]]]:
    """PRISMA answers for item 23 from the decided discussion and the limitations Canary can name, and abstract item 10
    from the decided discussion's interpretation and implications."""
    answers: dict[str, tuple[str, list[dict]]] = {}
    if not discussed['current'] and not any(r['source'] == 'recorded' for r in discussed['limitations']['evidence']):
        return answers
    current = discussed['current'][-1] if discussed['current'] and not discussed['disputed'] else None
    ids = [current['entry_id']] if current else []

    def passage(text: str, evidence: list[str]) -> dict:
        return {'text': text, 'evidence': evidence, 'supplier': 'author'}
    if current and current['interpretation']:
        other = '; '.join(f"{e['document']}, {e['location']}" for e in current['interpretation']['other_evidence'])
        answers['23a:1'] = ('complete' if other else 'partial',
                            [passage(current['interpretation']['text'] + (f"\nOther evidence: {other}" if other else
                                                                          '\nNo other evidence was cited.'), ids)])
    for key, kind in (('23b:1', 'evidence'), ('23c:1', 'review')):
        rows = discussed['limitations'][kind]
        authored = [r for r in rows if r['source'] != 'canary_record']
        cited = list(dict.fromkeys([*(ids if any(r['source'] == 'discussion' for r in authored) else []),
                                    *(r['entry_id'] for r in authored if r['entry_id'])]))
        passages = [passage('\n'.join(r['text'] for r in authored), cited)] if authored and cited else []
        passages.extend({'text': r['text'], 'evidence': [r['path']], 'supplier': 'run'}
                        for r in rows if r['source'] == 'canary_record')
        if passages:
            recorded = any(r['source'] == 'discussion' for r in rows)
            answers[key] = ('complete' if recorded else 'partial', passages)
    if current:
        implications = current['implications']
        policy = [f"{name.capitalize()}: {implications[name]}" for name in ('practice', 'policy') if implications[name]]
        if policy:
            answers['23d:1'] = ('complete', [passage('\n'.join(policy), ids)])
        if implications['research']:
            answers['23d:2'] = ('complete', [passage(implications['research'], ids)])
        main = [f"Implications for {'future research' if name == 'research' else name}: {implications[name]}"
                for name in ('practice', 'policy', 'research') if implications[name]]
        if current['interpretation'] or main:
            said = [current['interpretation']['text']] if current['interpretation'] else []
            flagged = [{'text': 'Look again: ' + '\n'.join(discussed['look_again']),
                        'evidence': discussed.get('changed_inputs') or [], 'supplier': 'run'}] if discussed['look_again'] else []
            answers['abstract-10:1'] = ('complete' if said and main and not flagged else 'partial',
                                        [passage('\n'.join([*said, *main]), ids), *flagged])
    return answers


def html(discussed: dict) -> list[str]:
    """The report's discussion section. When the current entries disagree, each one is shown under that notice."""
    lines = ['<section id="discussion"><h2>Discussion</h2>']
    lines.extend('<p>Look again: ' + escape(note) + '</p>' for note in discussed['look_again'])
    entries = discussed['current']
    if discussed['disputed']:
        lines.append('<p>The current discussion entries disagree. No resolution was recorded. Each is shown below.</p>')
    if not entries:
        lines.append('<p>No interpretation or implications were recorded.</p>')
    for current in entries:
        lines.append(f"<h3>Entry {escape(current['entry_id'])}</h3><p>{escape(current['standing'])}.</p>")
        if current['interpretation']:
            lines.append('<h4>Interpretation</h4><p>' + escape(current['interpretation']['text']) + '</p>')
            if current['interpretation']['other_evidence']:
                lines.append('<p>Other evidence: ' + escape('; '.join(f"{e['document']}, {e['location']}"
                                                                     for e in current['interpretation']['other_evidence'])) + '</p>')
        lines.append('<h4>Implications</h4>')
        for name in ('practice', 'policy', 'research'):
            lines.append(f"<p>{name.capitalize()}: {escape(current['implications'][name] or 'Not recorded')}</p>")
    labels = {'discussion': 'recorded in the discussion', 'recorded': 'from a recorded assessment',
              'canary_record': 'from Canary’s record of the review'}
    for kind, title in (('evidence', 'Limitations of the evidence'), ('review', 'Limitations of the review')):
        rows = discussed['limitations'][kind]
        lines.append(f'<h3>{title}</h3>')
        lines.append('<ul>' + ''.join(f"<li>{escape(r['text'])} <small>({escape(labels[r['source']])})</small></li>"
                                      for r in rows) + '</ul>' if rows else '<p>None recorded.</p>')
    lines.append('</section>')
    return lines
