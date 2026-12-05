"""Recorded assessments of study bias, kept as review decisions and read beside the studies they judge."""
from itertools import product
import re
from typing import Any

import jsonschema

from .coverage_protocol import arr, enum, obj
from .evaluation import normalised_label

SUBJECT = re.compile(r'bias:(?P<study>[^/\s]+)(?:/result:(?P<result>[^/\s]+))?(?:/domain:(?P<domain>[^/\s]+))?')
PROPOSED = 'proposed, not checked'
NO_REASON = {'review author': 'No reason given by the review authors'}
NO_REASON_DEFAULT = 'No reason given by the assessor'
RULE = {'name': 'RoB 2 algorithm for individually randomized trials, effect of assignment to intervention',
        'version': '2019-08-22', 'implementation': 'canary-rob2-1',
        'note': 'Computed from the recorded signalling answers. RoB 2 lets assessors judge high risk overall when several '
                'domains have some concerns, so an overall difference can be the assessors\' own call.'}
ANSWERS = ('Y', 'PY', 'PN', 'N', 'NI', 'NA')
YES, NO = {'Y', 'PY'}, {'N', 'PN'}
LOW, SOME, HIGH = 'Low', 'Some concerns', 'High'


def schema() -> dict[str, Any]:
    """The assessment carried by a decision whose subject is a study, result or domain under bias:."""
    text = {'type': 'string', 'pattern': r'\S'}
    optional = {'type': ['string', 'null']}
    evidence = obj({'source': enum('study', 'review', 'register', 'other'), 'document': text, 'location': text,
                    'text': optional})
    reason = obj({'source': enum('study', 'review', 'assessor'), 'text': text, 'location': text})
    question = obj({'id': text, 'text': text, 'answer': text, 'evidence': arr(evidence)})
    domain = obj({'id': text, 'name': text, 'questions': arr(question), 'judgement': text, 'reasons': arr(reason),
                  'evidence': arr(evidence)})
    rule = obj({'name': text, 'version': text})
    return obj({
        'method': obj({'name': text, 'version': text, 'reference': optional}),
        'level': enum('study', 'result'),
        'study_id': text,
        'result': {'anyOf': [obj({'study_result_id': optional, 'outcome': text, 'description': optional}),
                             {'type': 'null'}]},
        'outcomes': dict(arr(text), minItems=1),
        'effect': optional,
        'domains': dict(arr(domain), minItems=1),
        'overall': {'anyOf': [obj({'judgement': text, 'rule': rule, 'reasons': arr(reason)}), {'type': 'null'}]},
        'method_changes': arr(text),
        'evidence': dict(arr(evidence), minItems=1),
        'resolution': {'anyOf': [obj({'resolves': dict(arr(text), minItems=1), 'how': text}), {'type': 'null'}]},
        'basis': obj({'study_table_edition': optional}),
    })


def validate(decision: dict) -> None:
    """Raise ValueError unless a bias decision carries an assessment that matches its subject and its deciders."""
    if not decision.get('subject_id'):
        raise ValueError('A bias decision names its subject in subject_id, a correction included')
    found = SUBJECT.fullmatch(decision['subject_id'])
    if found is None:
        raise ValueError('A bias subject is bias:STUDY, bias:STUDY/result:RESULT, or either followed by /domain:DOMAIN')
    assessment = decision.get('assessment')
    if assessment is None:
        raise ValueError('A bias decision must carry its assessment')
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(assessment))
    if error is not None:
        raise ValueError('Invalid assessment at ' + error.json_path + ': ' + error.message[:160])
    if (decision.get('decided_by') or {}).get('kind') == 'software':
        raise ValueError('Software may only propose a bias assessment; a person decides it')
    if found['study'] != assessment['study_id']:
        raise ValueError('The assessment names a different study from its subject')
    result = assessment['result']
    if (assessment['level'] == 'result') != (result is not None):
        raise ValueError('A result-level assessment names its result, and only it does')
    if found['result'] is not None and (result is None or found['result'] not in (
            result['study_result_id'], normalised_label(result['outcome']))):
        raise ValueError('The assessment names a different result from its subject')
    ids = [d['id'] for d in assessment['domains']]
    if len(set(ids)) != len(ids):
        raise ValueError('Each domain is assessed once')
    for domain in assessment['domains']:
        questions = [q['id'] for q in domain['questions']]
        if len(set(questions)) != len(questions):
            raise ValueError(f"Each question of domain {domain['id']} is answered once")
    if found['domain'] is not None:
        if ids != [found['domain']] or assessment['overall'] is not None:
            raise ValueError('A domain subject assesses that one domain and no overall judgement')
        judgement = assessment['domains'][0]['judgement']
    else:
        if assessment['overall'] is None:
            raise ValueError('An assessment of a study or result gives its overall judgement and the rule behind it')
        judgement = assessment['overall']['judgement']
    if decision['judgement'] != judgement:
        raise ValueError('The decision judgement must be the assessment\'s judgement')


def _options(answer: str | None) -> set[str] | None:
    if not isinstance(answer, str):
        return None
    tokens = {part.strip().upper() for part in answer.split('/')}
    return tokens if tokens and tokens <= set(ANSWERS) else None


def _d1(a: dict) -> str | None:
    q1, q2, q3 = a.get('1.1'), a.get('1.2'), a.get('1.3')
    if q2 in NO:
        return HIGH
    if q2 in YES:
        if q3 in YES:
            return SOME
        if q3 in NO | {'NI'}:
            return LOW if q1 in YES | {'NI'} else SOME if q1 in NO else None
        return None
    if q2 == 'NI':
        return HIGH if q3 in YES else SOME if q3 in NO | {'NI'} else None
    return None


def _d2(a: dict) -> str | None:
    q1, q2, q3, q4, q5, q6, q7 = (a.get(f'2.{n}') for n in range(1, 8))
    if q1 in NO and q2 in NO:
        first = LOW
    elif q1 is None or q2 is None:
        first = None
    elif q3 in NO:
        first = LOW
    elif q3 == 'NI':
        first = SOME
    elif q3 in YES:
        if q4 in NO:
            first = SOME
        elif q4 in YES | {'NI'}:
            first = SOME if q5 in YES else HIGH if q5 in NO | {'NI'} else None
        else:
            first = None
    else:
        first = None
    if q6 in YES:
        second = LOW
    elif q6 in NO | {'NI'}:
        second = SOME if q7 in NO else HIGH if q7 in YES | {'NI'} else None
    else:
        second = None
    if first is None or second is None:
        return None
    return HIGH if HIGH in (first, second) else LOW if first == second == LOW else SOME


def _d3(a: dict) -> str | None:
    q1, q2, q3, q4 = (a.get(f'3.{n}') for n in range(1, 5))
    if q1 in YES:
        return LOW
    if q1 not in NO | {'NI'}:
        return None
    if q2 in YES:
        return LOW
    if q2 not in NO:
        return None
    if q3 in NO:
        return LOW
    if q3 not in YES | {'NI'}:
        return None
    return SOME if q4 in NO else HIGH if q4 in YES | {'NI'} else None


def _d4(a: dict) -> str | None:
    q1, q2, q3, q4, q5 = (a.get(f'4.{n}') for n in range(1, 6))
    if q1 in YES or (q1 in NO | {'NI'} and q2 in YES):
        return HIGH
    if q1 not in NO | {'NI'} or q2 not in NO | {'NI'}:
        return None
    settled = LOW if q2 in NO else SOME
    if q3 in NO or (q3 in YES | {'NI'} and q4 in NO):
        return settled
    if q3 in YES | {'NI'} and q4 in YES | {'NI'}:
        return HIGH if q5 in YES | {'NI'} else SOME if q5 in NO else None
    return None


def _d5(a: dict) -> str | None:
    q1, q2, q3 = (a.get(f'5.{n}') for n in range(1, 4))
    if q2 in YES or q3 in YES:
        return HIGH
    if q2 not in NO | {'NI'} or q3 not in NO | {'NI'}:
        return None
    if 'NI' in (q2, q3):
        return SOME
    return LOW if q1 in YES else SOME if q1 in NO | {'NI'} else None


RULES = {'D1': _d1, 'D2': _d2, 'D3': _d3, 'D4': _d4, 'D5': _d5}


def rob2_domain(domain: str, answers: dict[str, str]) -> str | None:
    """The RoB 2 judgement the recorded answers lead to, or None when they are missing or allow more than one."""
    rule = RULES.get(domain)
    if rule is None:
        return None
    choices = {}
    for question, answer in answers.items():
        options = _options(answer)
        if options is None:
            return None
        choices[question] = sorted(options)
    keys = list(choices)
    found = {rule(dict(zip(keys, combination))) for combination in product(*(choices[k] for k in keys))}
    return found.pop() if len(found) == 1 and None not in found else None


def rob2_overall(judgements: list[str | None]) -> str | None:
    """The overall judgement RoB 2 gives from its domain judgements."""
    if len(judgements) != 5 or None in judgements:
        return None
    return HIGH if HIGH in judgements else LOW if set(judgements) == {LOW} else SOME


def applies(assessment: dict) -> bool:
    """Whether Canary's RoB 2 algorithm applies: RoB 2, D1 to D5, and the effect of assignment."""
    effect = (assessment.get('effect') or '').lower()
    return (normalised_label(assessment['method']['name']) == 'rob_2'
            and {d['id'] for d in assessment['domains']} <= set(RULES) and 'adher' not in effect)


def algorithm(assessment: dict) -> dict:
    """RoB 2's judgement of each domain and overall from the recorded answers, beside the recorded judgements."""
    if not applies(assessment):
        return {'applies': False, 'rule': RULE, 'domains': {}, 'overall': None}
    domains = {d['id']: rob2_domain(d['id'], {q['id']: q['answer'] for q in d['questions']}) for d in assessment['domains']}
    overall = rob2_overall([domains.get(f'D{n}') for n in range(1, 6)]) if assessment['overall'] is not None else None
    return {'applies': True, 'rule': RULE, 'domains': domains, 'overall': overall}


def _label(text: str) -> dict:
    return {'text': text, 'value': normalised_label(text)}


def _no_reason(decision: dict) -> str:
    actor = decision.get('decided_by') or decision.get('proposed_by') or {}
    return NO_REASON.get(str(actor.get('role') or '').lower(), NO_REASON_DEFAULT)


def _actor(value: dict | None) -> str | None:
    if not isinstance(value, dict):
        return None
    if value.get('kind') == 'software':
        return f"software {value.get('name')} ({value.get('model_version')}, prompt {value.get('prompt_reference')})"
    return f"{value.get('name')}, {value.get('role')} (self-declared)"


def standing(decision: dict) -> str:
    """How far an assessment has got: a proposal no one has decided, a decision, or a decision a person checked."""
    if decision['status'] == 'proposed':
        return PROPOSED
    if decision['status'] == 'rejected':
        return 'rejected by ' + (_actor(decision.get('decided_by')) or 'an unnamed person')
    words = 'decided by ' + (_actor(decision.get('decided_by')) or 'an unnamed person')
    if (decision.get('proposed_by') or {}).get('kind') == 'software':
        words += ' after a proposal by ' + _actor(decision['proposed_by'])
    if (decision.get('checked_by') or {}).get('kind') == 'person':
        words += ', checked by ' + _actor(decision['checked_by'])
    else:
        words += ', not checked by a second person'
    return words


def _reasons(reasons: list[dict], decision: dict) -> dict:
    return {'reasons': reasons, 'reason_given': bool(reasons), 'reason_text': None if reasons else _no_reason(decision)}


def _entry_view(row: dict, computed: dict) -> dict:
    decision, assessment = row['decision'], row['decision']['assessment']
    domains = []
    for domain in assessment['domains']:
        algorithmic = computed['domains'].get(domain['id'])
        domains.append({'id': domain['id'], 'name': domain['name'], 'judgement': _label(domain['judgement']),
                        **_reasons(domain['reasons'], decision), 'evidence': domain['evidence'],
                        'questions': [dict(q, answer=_label(q['answer'])) for q in domain['questions']],
                        'algorithm': None if algorithmic is None else {
                            'judgement': _label(algorithmic),
                            'differs': normalised_label(algorithmic) != normalised_label(domain['judgement'])}})
    overall = assessment['overall']
    overall_view = None
    if overall is not None:
        overall_view = {'judgement': _label(overall['judgement']), 'rule': overall['rule'],
                        **_reasons(overall['reasons'], decision),
                        'algorithm': None if computed['overall'] is None else {
                            'judgement': _label(computed['overall']),
                            'differs': normalised_label(computed['overall']) != normalised_label(overall['judgement'])}}
    return {'entry_id': row['id'], 'subject_id': row['subject'], 'recorded_at': row['recorded_at'],
            'replaces': row.get('replaces'), 'status': decision['status'], 'standing': standing(decision),
            'counts_as_review_assessment': decision['status'] in ('accepted', 'modified')
                                           and (decision.get('decided_by') or {}).get('kind') == 'person',
            'proposed_by': decision.get('proposed_by'), 'decided_by': decision.get('decided_by'),
            'checked_by': decision.get('checked_by'), 'reason': decision['reason'], 'decision_evidence': decision['evidence'],
            'method': assessment['method'], 'level': assessment['level'], 'study_id': assessment['study_id'],
            'result': assessment['result'], 'outcomes': assessment['outcomes'], 'effect': assessment['effect'],
            'domains': domains, 'overall': overall_view, 'method_changes': assessment['method_changes'],
            'evidence': assessment['evidence'], 'resolution': assessment['resolution'],
            'basis': assessment['basis'], 'algorithm_rule': computed['rule'] if computed['applies'] else None}


def _subjects(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    from .review_decisions import validate as decision_valid
    from .review_history import subject_id
    found, unreadable, subjects = [], [], {}
    for row in entries:
        try:
            subjects[row['id']] = subject = subject_id(row, subjects.get(row.get('replaces'), row['id']))
        except (KeyError, TypeError, AttributeError):
            continue
        if not subject.startswith('bias:'):
            continue
        try:
            decision_valid(dict(row['decision'], subject_id=subject))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            unreadable.append({'entry_id': row['id'], 'subject_id': subject, 'problem': str(error)[:300]})
            continue
        found.append(dict(row, subject=subject))
    return found, unreadable


def _current(history: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Split one subject's entries into standing decisions, open proposals and the entries settled since."""
    replaced: dict[str, str] = {}
    resolved: set[str] = set()
    for row in history:
        if row.get('replaces'):
            replaced[row['replaces']] = row['id']
    proposals = {row['id'] for row in history if row['decision']['status'] == 'proposed'}
    for row in history:
        resolution = row['decision']['assessment']['resolution']
        if resolution and row['id'] not in proposals:
            resolved.update(resolution['resolves'])

    def superseded(identifier: str) -> bool:
        successor = replaced.get(identifier)
        while successor is not None:
            if successor not in proposals:
                return True
            successor = replaced.get(successor)
        return False
    decided = [row for row in history if row['id'] not in proposals and not superseded(row['id'])
               and row['id'] not in resolved and row['decision']['status'] != 'rejected']
    open_proposals = [row for row in history if row['id'] in proposals and not superseded(row['id'])
                      and row['id'] not in resolved]
    earlier = [row for row in history if row not in decided and row not in open_proposals]
    return decided, open_proposals, earlier


def _judged(assessment: dict) -> tuple:
    overall = assessment['overall']
    return (normalised_label(overall['judgement']) if overall else None,
            tuple((d['id'], normalised_label(d['judgement'])) for d in assessment['domains']))


def _edition_changes(editions: list[dict], since: str | None, study: str, result: str | None) -> list[str]:
    if since is None:
        return ['This assessment names no study table edition, so later changes to its study cannot be checked.'] \
            if editions else []
    numbers = [e.get('sha256') for e in editions]
    if since not in numbers:
        return [f'The study table edition {since[:12]} this assessment was made against is not in the saved history.']
    found = []
    for edition in editions[numbers.index(since) + 1:]:
        for change in edition.get('changes') or []:
            if change.get('study_id') == study or (result is not None and change.get('study_result_id') == result):
                found.append(f"Study table edition {edition.get('number')} changed "
                             f"{'study ' + study if change.get('study_id') == study else 'result ' + str(result)} "
                             f"({', '.join(change.get('fields') or []) or 'its record'}).")
    return found


def replaced(issue: dict, study: str, unheld: set[str]) -> bool:
    """Whether a study-table issue only says Canary holds no text of a report people read, which the status says."""
    return issue.get('study_id') == study and (
        issue.get('field') in {'report ' + str(r) for r in unheld}
        or (issue.get('kind') == 'missing_study_report' and issue.get('reference_id') in unheld))


def _reading(study: dict, references: set[str], unheld: dict[str, dict], issues: list[dict]) -> dict:
    reports = []
    for report in study.get('reports') or []:
        identifier = report.get('reference_id')
        if identifier in references:
            reports.append({'reference_id': identifier, 'held': True, 'read_by': 'Canary'})
        elif identifier in unheld:
            row = unheld[identifier]
            reports.append({'reference_id': identifier, 'held': False, 'status': 'No text held by Canary',
                            'reason': row.get('reason'), 'looked': row.get('looked') or [],
                            'attempted_at': row.get('attempted_at'),
                            'read_by': row.get('decided_by') or 'people not named in the record'})
        else:
            reports.append({'reference_id': identifier, 'held': None, 'read_by': None})
    held = [r for r in reports if r['held']]
    without = {r['reference_id'] for r in reports if r['held'] is False}
    return {'reports': reports, 'status_replaces': [i for i in issues if replaced(i, study['id'], without)],
            'canary_reading': 'available' if held else 'unavailable',
            'canary_reading_note': None if held else
            'Canary holds no text of this study, so its own extraction and passages are unavailable for it.'}


def review(graph: dict, entries: list[dict], ledger: dict | None = None, last_entry: str | None = None) -> dict:
    """Every recorded bias assessment beside its study, with proposals, disputes and inputs changed since."""
    studies = [s for s in graph.get('studies') or [] if isinstance(s, dict) and isinstance(s.get('id'), str)]
    results = {r['id']: r for r in graph.get('study_results') or [] if isinstance(r, dict) and isinstance(r.get('id'), str)}
    references = {r['id'] for r in graph.get('references') or [] if isinstance(r, dict) and isinstance(r.get('id'), str)}
    unheld = {r['id']: r for r in (ledger or {}).get('unheld') or [] if isinstance(r, dict)}
    editions = [e for e in graph.get('study_table_editions') or [] if isinstance(e, dict)]
    issues = [i for i in graph.get('binding_issues') or [] if isinstance(i, dict) and i.get('section') == 'studies']
    claims = [c for c in graph.get('claims') or [] if isinstance(c, dict)]
    syntheses = [s for s in graph.get('syntheses') or [] if isinstance(s, dict)]
    by_subject: dict[str, list[dict]] = {}
    readable, unreadable = _subjects(entries)
    for row in readable:
        by_subject.setdefault(row['subject'], []).append(row)
    views: dict[str, list[dict]] = {}
    flags = []
    for subject_name, history in by_subject.items():
        decided, proposals, earlier = _current(history)
        def view(row: dict) -> dict:
            return _entry_view(row, algorithm(row['decision']['assessment']))
        current = [view(row) for row in decided]
        study = current[0]['study_id'] if current else view(history[-1])['study_id']
        judgements = {(c['overall'] or c['domains'][0])['judgement']['value'] for c in current}
        result_id = (history[-1]['decision']['assessment']['result'] or {}).get('study_result_id')
        look_again = []
        for row in decided:
            look_again.extend(_edition_changes(editions, row['decision']['assessment']['basis']['study_table_edition'],
                                               study, result_id))
        standing_now = {_judged(row['decision']['assessment']) for row in decided}
        changed = [row for row in earlier if row['decision']['status'] not in ('proposed', 'rejected')
                   and _judged(row['decision']['assessment']) not in standing_now]
        dependents = []
        if changed:
            own = {r for r, value in results.items() if value.get('study_id') == study} | ({result_id} - {None})
            dependents = ([{'kind': 'claim', 'id': c['id']} for c in claims if own & set(c.get('study_result_ids') or [])]
                          + [{'kind': 'synthesis', 'id': s['id']} for s in syntheses
                             if own & set(s.get('study_result_ids') or []) or study in (s.get('study_ids') or [])])
            for item in dependents:
                flags.append({'kind': 'look_again', 'target': item, 'subject_id': subject_name,
                              'reason': f"The bias assessment {subject_name} changed after this {item['kind']} was written."})
        record = {'subject_id': subject_name, 'study_id': study, 'current': current,
                  'proposals': [view(row) for row in proposals], 'earlier': [view(row) for row in earlier],
                  'disputed': len(judgements) > 1,
                  'dispute': None if len(judgements) <= 1 else
                  'The current assessments disagree. No resolution was recorded.',
                  'resolutions': [view(row) for row in history if row['decision']['assessment']['resolution']
                                  and row['decision']['status'] != 'proposed'],
                  'look_again': look_again, 'dependents_to_recheck': dependents}
        if look_again:
            flags.append({'kind': 'look_again', 'target': {'kind': 'assessment', 'id': subject_name},
                          'subject_id': subject_name, 'reason': ' '.join(look_again)})
        views.setdefault(study, []).append(record)
    rows = []
    for study in studies:
        found = views.pop(study['id'], [])
        rows.append({'study_id': study['id'], 'citation': study.get('citation'), **_reading(study, references, unheld, issues),
                     'assessments': found, 'assessed': any(a['current'] for a in found)})
    return {'last_entry': last_entry, 'separate_from': 'The auditor\'s uncertainty grade for each claim is a separate '
                                                      'judgement, kept in the claim and never read from or written to '
                                                      'these assessments.',
            'studies': rows, 'unattached': [a for found in views.values() for a in found], 'unreadable': unreadable,
            'flags': flags,
            'counts': {'studies': len(rows), 'assessed': sum(r['assessed'] for r in rows),
                       'proposals_not_checked': sum(len(a['proposals']) for r in rows for a in r['assessments']),
                       'disputed': sum(a['disputed'] for r in rows for a in r['assessments'])}}


def response_schema() -> dict[str, Any]:
    """The typed response of the assessments read action."""
    text, optional = {'type': 'string'}, {'type': ['string', 'null']}
    actor = {'type': ['object', 'null']}
    label = obj({'text': text, 'value': text})
    algorithmic = {'anyOf': [obj({'judgement': label, 'differs': {'type': 'boolean'}}), {'type': 'null'}]}
    reasons = {'reasons': arr({'type': 'object'}), 'reason_given': {'type': 'boolean'}, 'reason_text': optional}
    domain = obj({'id': text, 'name': text, 'judgement': label, **reasons, 'evidence': arr({'type': 'object'}),
                  'questions': arr({'type': 'object'}), 'algorithm': algorithmic})
    overall = {'anyOf': [obj({'judgement': label, 'rule': {'type': 'object'}, **reasons, 'algorithm': algorithmic}),
                         {'type': 'null'}]}
    entry = obj({'entry_id': text, 'subject_id': text, 'recorded_at': text, 'replaces': optional, 'status': text,
                 'standing': text, 'counts_as_review_assessment': {'type': 'boolean'}, 'proposed_by': actor,
                 'decided_by': actor, 'checked_by': actor, 'reason': text, 'decision_evidence': arr(text),
                 'method': {'type': 'object'}, 'level': text, 'study_id': text, 'result': {'type': ['object', 'null']},
                 'outcomes': arr(text), 'effect': optional, 'domains': arr(domain), 'overall': overall,
                 'method_changes': arr(text), 'evidence': arr({'type': 'object'}),
                 'resolution': {'type': ['object', 'null']}, 'basis': {'type': 'object'},
                 'algorithm_rule': {'type': ['object', 'null']}})
    target = obj({'kind': text, 'id': text})
    subject_view = obj({'subject_id': text, 'study_id': text, 'current': arr(entry), 'proposals': arr(entry),
                        'earlier': arr(entry), 'disputed': {'type': 'boolean'}, 'dispute': optional,
                        'resolutions': arr(entry), 'look_again': arr(text), 'dependents_to_recheck': arr(target)})
    report = {'type': 'object', 'required': ['reference_id', 'held', 'read_by'],
              'properties': {'reference_id': optional, 'held': {'type': ['boolean', 'null']}, 'read_by': optional,
                             'status': text, 'reason': optional, 'looked': arr({'type': 'object'}),
                             'attempted_at': optional}, 'additionalProperties': False}
    study = obj({'study_id': text, 'citation': optional, 'reports': arr(report), 'status_replaces': arr({'type': 'object'}),
                 'canary_reading': enum('available', 'unavailable'), 'canary_reading_note': optional,
                 'assessments': arr(subject_view), 'assessed': {'type': 'boolean'}})
    flag = obj({'kind': text, 'target': target, 'subject_id': text, 'reason': text})
    counts = obj({name: {'type': 'integer', 'minimum': 0}
                  for name in ('studies', 'assessed', 'proposals_not_checked', 'disputed')})
    unreadable = obj({'entry_id': text, 'subject_id': text, 'problem': text})
    return obj({'key': text, 'last_entry': optional, 'separate_from': text, 'studies': arr(study),
                'unattached': arr(subject_view), 'unreadable': arr(unreadable), 'flags': arr(flag), 'counts': counts})


def _decided(reviewed: dict) -> list[dict]:
    return [entry for study in reviewed['studies'] for found in study['assessments'] for entry in found['current']
            if entry['counts_as_review_assessment']]


def checklist_answers(reviewed: dict) -> dict[str, tuple[str, list[dict]]]:
    """PRISMA answers for items 11 and 18 and the abstract's limitations, from decided assessments only."""
    decided = _decided(reviewed)
    if not decided:
        return {}
    def passage(text: str, evidence: list[str]) -> dict:
        return {'text': text, 'evidence': list(dict.fromkeys(evidence)), 'supplier': 'author'}
    ids = [e['entry_id'] for e in decided]
    tools = sorted({f"{e['method']['name']} (version {e['method']['version']})"
                    + (f". {e['method']['reference']}" if e['method']['reference'] else '') for e in decided})
    domains = list(dict.fromkeys(f"{d['id']}: {d['name']}" for e in decided for d in e['domains']))
    rules = sorted({f"{e['overall']['rule']['name']} (version {e['overall']['rule']['version']})"
                    for e in decided if e['overall']})
    changes = list(dict.fromkeys(c for e in decided for c in e['method_changes']))
    people = sorted({_actor(e['decided_by']) for e in decided})
    checked = sum(1 for e in decided if (e['checked_by'] or {}).get('kind') == 'person')
    disputed = [a for s in reviewed['studies'] for a in s['assessments'] if a['disputed']]
    resolved = [r for s in reviewed['studies'] for a in s['assessments'] for r in a['resolutions']]
    process = [f"Decided by {', '.join(people)}. {checked} of {len(decided)} assessments were checked by a second person.",
               *dict.fromkeys(e['reason'] for e in decided)]
    if disputed:
        process.append(f"{len(disputed)} assessments have disagreeing current decisions with no recorded resolution.")
    process.extend(f"Resolved {', '.join(r['resolution']['resolves'])}: {r['resolution']['how']}" for r in resolved)
    proposals = [p for s in reviewed['studies'] for a in s['assessments'] for p in a['proposals']
                 if (p['proposed_by'] or {}).get('kind') == 'software']
    adopted = [e for e in decided if (e['proposed_by'] or {}).get('kind') == 'software']
    software = sorted({_actor(e['proposed_by']) for e in [*proposals, *adopted]})
    tables, reasons = [], []
    for study in reviewed['studies']:
        for found in study['assessments']:
            for e in found['current']:
                if not e['counts_as_review_assessment']:
                    continue
                result = e['result']['outcome'] if e['result'] else 'whole study'
                tables.append(f"{study['study_id']} · {study['citation'] or 'citation not recorded'} · {result}: "
                              + '; '.join(f"{d['id']} {d['judgement']['text']}" for d in e['domains'])
                              + (f"; overall {e['overall']['judgement']['text']}" if e['overall'] else ''))
                for d in [*e['domains'], *([dict(e['overall'], id='Overall')] if e['overall'] else [])]:
                    why = ' '.join(r['text'] for r in d['reasons']) or d['reason_text']
                    reasons.append(f"{study['study_id']} {d['id']} ({d['judgement']['text']}): {why}")
    levels = [e['overall']['judgement']['text'] for e in decided if e['overall']]
    summary = ', '.join(f"{levels.count(level)} {level.lower()}" for level in dict.fromkeys(levels))
    answers = {
        '11:1': ('complete', [passage('; '.join(tools), ids)]),
        '11:2': ('complete', [passage('\n'.join(domains), ids)]),
        '11:3': ('complete' if rules else 'partial',
                 [passage('An overall judgement was made by: ' + '; '.join(rules) if rules
                          else 'No overall judgement was recorded.', ids)]),
        '11:4': ('complete', [passage('\n'.join(changes) if changes else 'No change to the method was recorded.', ids)]),
        '11:6': ('complete' if not disputed else 'partial', [passage('\n'.join(process), ids)]),
        '11:8': ('complete', [passage(
            f"Software proposed {len(proposals) + len(adopted)} assessments ({'; '.join(software)}): "
            f"{len(adopted)} decided by a person, {len(proposals)} still proposed, not checked. A proposal counts only "
            'once a person decides it.' if software else 'No automation tool proposed or made these assessments.', ids)]),
        '18:1': ('complete' if all(s['assessed'] for s in reviewed['studies']) else 'partial',
                 [passage('\n'.join(tables), ids)]),
        '18:2': ('complete' if all(d['reason_given'] for e in decided for d in [*e['domains'], *([e['overall']] if e['overall'] else [])])
                 else 'partial',
                 [passage('\n'.join(reasons), ids)]),
    }
    if levels:
        answers['abstract-9:1'] = ('partial', [passage(f"Risk of bias ({', '.join(sorted({e['method']['name'] for e in decided}))}), "
                                                       f"overall: {summary} of {len(levels)} assessed results.", ids)])
    return answers


def html(reviewed: dict) -> list[str]:
    """Report sections showing each study's reading status and its assessments, proposals and disputes."""
    from html import escape

    def where(items: list[dict]) -> str:
        return '; '.join(escape(f"{e['document']}, {e['location']}") for e in items)

    def judged(part: dict, label: str) -> str:
        line = f"<tr><td>{escape(label)}</td><td>{escape(part['judgement']['text'])}</td><td>"
        algorithmic = part.get('algorithm')
        if algorithmic and algorithmic['differs']:
            line += f"RoB 2 algorithm from the recorded answers: {escape(algorithmic['judgement']['text'])}. The recorded judgement stands."
        line += '</td><td>' + ('<br>'.join(escape(f"{r['text']} ({r['location']})") for r in part['reasons'])
                               or escape(part['reason_text'] or '')) + '</td></tr>'
        return line

    def entry(e: dict) -> list[str]:
        result = e['result']
        lines = [f"<h4>{escape(e['method']['name'])} {escape(e['method']['version'])} · "
                 f"{escape(result['outcome'] if result else 'whole study')} · {escape(e['standing'])}</h4>",
                 f"<p>Entry {escape(e['entry_id'])}, recorded {escape(e['recorded_at'])}. {escape(e['reason'])}</p>",
                 '<table><thead><tr><th>Domain</th><th>Judgement</th><th>RoB 2 algorithm</th><th>Reasons</th></tr></thead><tbody>']
        lines.extend(judged(d, f"{d['id']} {d['name']}") for d in e['domains'])
        if e['overall']:
            lines.append(judged(e['overall'], 'Overall · ' + e['overall']['rule']['name']))
        lines.append('</tbody></table>')
        lines.append('<p>Evidence: ' + where(e['evidence']) + '</p>')
        if e['method_changes']:
            lines.append('<p>Changes to the method: ' + escape('; '.join(e['method_changes'])) + '</p>')
        if e['resolution']:
            lines.append(f"<p>Resolves {escape(', '.join(e['resolution']['resolves']))}: {escape(e['resolution']['how'])}</p>")
        return lines

    lines = ['<section id="risk-of-bias"><h2>Risk of bias in individual studies</h2>',
             '<p>' + escape(reviewed['separate_from']) + '</p>']
    for study in reviewed['studies']:
        lines.append(f"<article id=\"bias-{escape(study['study_id'])}\"><h3>{escape(study['study_id'])} · "
                     f"{escape(study['citation'] or 'citation not recorded')}</h3>")
        for report in study['reports']:
            if report['held'] is False:
                lines.append(f"<p>{escape(report['status'])} for report {escape(report['reference_id'])}: "
                             f"{escape(report['reason'] or 'no reason recorded')}. Read by {escape(report['read_by'])}, "
                             'not by Canary.</p>')
        if study['canary_reading_note']:
            lines.append('<p>' + escape(study['canary_reading_note']) + '</p>')
        if not study['assessments']:
            lines.append('<p>No assessment was recorded for this study.</p>')
        for found in study['assessments']:
            if found['dispute']:
                lines.append('<p>' + escape(found['dispute']) + '</p>')
            for note in found['look_again']:
                lines.append('<p>Look again: ' + escape(note) + '</p>')
            for e in found['current']:
                lines.extend(entry(e))
            for e in found['proposals']:
                lines.extend(entry(e))
        lines.append('</article>')
    for found in reviewed['unattached']:
        lines.append(f"<article><h3>Assessment of {escape(found['study_id'])}, a study not in the study table</h3>")
        for e in [*found['current'], *found['proposals']]:
            lines.extend(entry(e))
        lines.append('</article>')
    for row in reviewed['unreadable']:
        lines.append(f"<p>Entry {escape(row['entry_id'])} ({escape(row['subject_id'])}) could not be read as an "
                     f"assessment and is shown in the decision history only: {escape(row['problem'])}</p>")
    lines.append('</section>')
    return lines
