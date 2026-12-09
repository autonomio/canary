"""The PRISMA checklist elements an author answers, grouped as an author would meet them, with what is recorded for each."""
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict

from . import prisma

if TYPE_CHECKING:
    from . import review_history

GROUPS = [
    ('background', 'Background and framing', ['3:1', '3:2', '3:3', '3:4', '4:2', '5:2', '5:3', '5:4']),
    ('searches', 'Searches outside Canary', ['6:5', '6:6', '6:7', '6:9', '7:2', '7:3', '7:4', '7:5', '7:6', '7:7', '7:8']),
    ('selection', 'Selection and extraction outside Canary', ['8:2', '8:3', '8:8', '8:9', '9:2', '9:4', '9:5', '9:6']),
    ('outcomes', 'Outcomes and data', ['10a:2', '10a:3', '10a:4', '10b:2', '10b:3']),
    ('tools', 'Tools, investigator contact and thresholds', ['11:5', '11:7', '12:2', '12:3', '14:3', '14:4', '14:6', '15:4', '15:7']),
    ('updates', 'Review updates', ['16a:2']),
]
SHARED = {
    'contact': ('Contacting investigators',
                'How did you obtain or confirm information from study investigators, for selection, data, bias and certainty?',
                ['8:2', '9:2', '11:7', '14:6', '15:7']),
    'translation': ('Translation', 'How were reports in other languages translated, for selection and for data collection?',
                    ['8:3', '9:4']),
    'thresholds': ('Effect thresholds',
                   'What thresholds or ranges did you use to interpret the size of an effect, including for imprecision?',
                   ['12:2', '15:4']),
    'tools': ('New or adapted tools',
              'Did you develop a new tool, or adapt an existing one, to assess risk of bias in studies or from missing results?',
              ['11:5', '14:3', '14:4']),
}
ANSWERED = ('reported', 'partial')
NOT_USED = 'not_used'
STATEMENT = 'Author statement'
INTERFACES = ('dashboard', 'cli', 'mcp')
Label = Literal['Author', 'Canary record', 'Software proposal']


class _Answer(TypedDict):
    label: Label
    text: str
    evidence: list[str]
    judgement: str | None
    entry: str | None
    by: str | None
    recorded_at: str | None
    interface: str | None


class Answer(_Answer, total=False):
    proposed_by: dict


class Prefill(TypedDict):
    text: str
    evidence: list[str]
    source: str


class Question(TypedDict):
    element: str
    item: str
    title: str
    reader_question: str
    requirement: str
    status: prisma.Status
    conditional: bool
    judgements: list[str]
    shared: str | None
    answers: list[Answer]
    prefill: Prefill | None


class Group(TypedDict):
    id: str
    title: str
    elements: list[Question]


class Shared(TypedDict):
    id: str
    title: str
    question: str
    elements: list[str]
    conditional: bool
    judgements: list[str]


class Questions(TypedDict):
    edition: str
    groups: list[Group]
    shared: list[Shared]


def _split(element: str) -> tuple[str, int]:
    item, _, number = element.rpartition(':')
    return item, int(number)


def conditional(element: str) -> bool:
    """Whether the element applies only in some reviews, by the published checklist."""
    item, number = _split(element)
    definition = next(row for row in prisma.catalogue()['items'] if row['id'] == item)
    return number in definition.get('conditional_elements', ())


def judgements(element: str) -> list[str]:
    """The answers an element takes: reported or partial, and not used when the element is conditional."""
    return [*ANSWERED, NOT_USED] if conditional(element) else list(ANSWERED)


ELEMENTS = [element for _, _, elements in GROUPS for element in elements]
SHARED_BY_ELEMENT = {element: name for name, (_, _, elements) in SHARED.items() for element in elements}


def _named(decision: dict) -> str | None:
    person = decision.get('decided_by') or decision.get('proposed_by') or {}
    if not isinstance(person, dict) or not person.get('name'):
        return None
    return f"{person['name']}, {person.get('role')}" if person.get('kind') == 'person' else f"{person['name']} (software)"


def _proposals(entries: list[dict], *, answered_too: bool = False) -> dict[str, list[Answer]]:
    """The open software proposals by element, leaving out elements an author has answered unless `answered_too`."""
    from .methods import _history, _superseded
    by_subject, replaced, proposals = _history(entries)
    answered = set() if answered_too else set(prisma._declarations(entries))
    found: dict[str, list[Answer]] = {}
    for subject, rows in by_subject.items():
        if not subject.startswith('prisma:') or subject.removeprefix('prisma:') in answered:
            continue
        for row in rows:
            decision = row['decision']
            if (row['id'] not in proposals or (decision.get('proposed_by') or {}).get('kind') != 'software'
                    or _superseded(row['id'], replaced, set())):
                continue
            found.setdefault(subject.removeprefix('prisma:'), []).append(Answer(
                label='Software proposal', text=decision['reason'], evidence=list(decision['evidence']),
                judgement=decision['judgement'], entry=row['id'], by=_named(decision), recorded_at=row.get('recorded_at'),
                interface=row.get('interface'), proposed_by=decision['proposed_by']))
    return found


def unanswered(entries: list[dict]) -> list[str]:
    """The elements only an author answers that have neither an author's answer nor an open software proposal."""
    answered = set(prisma._declarations(entries)) | set(_proposals(entries))
    return [element for element in ELEMENTS if element not in answered]


def requirement(element: str) -> str:
    """What the published checklist asks of an element."""
    item, number = _split(element)
    return next(row for row in prisma.catalogue()['items'] if row['id'] == item)['elements'][number - 1]


def _texts(value: object) -> list[str]:
    found = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [text.strip() for text in found if isinstance(text, str) and text.strip()]


def prefills(view: dict, appendix: dict | None) -> dict[str, Prefill]:
    """Answers Canary's own record suggests for an author to confirm, each naming the record it comes from."""
    from .methods import translation_text
    found: dict[str, Prefill] = {}
    appendix = appendix if isinstance(appendix, dict) else {}
    listed = appendix.get('protocol_versions')
    versions = [(index, v) for index, v in enumerate(listed if isinstance(listed, list) else []) if isinstance(v, dict)]
    if versions:
        first, original = versions[0]
        plan = original.get('plan')
        rationale = _texts(plan.get('rationale') if isinstance(plan, dict) else None)
        author = original.get('author') if isinstance(original.get('author'), str) and original['author'].strip() else None
        if rationale:
            written = f'written by {author}' if author and author != 'Not recorded' else 'its author not recorded'
            number = original['number'] if type(original.get('number')) is int else 1
            found['3:2'] = Prefill(text='\n'.join(rationale), evidence=[f'/methods/protocol_versions/{first}/plan/rationale'],
                                   source=f'The rationale in protocol version {number}, {written}')
    changed = [(index, v) for index, v in versions[1:] if isinstance(v.get('changed'), list) and 'outcomes' in v['changed']]
    if changed:
        found['10a:3'] = Prefill(
            text='\n'.join(f"Amendment {v['number'] - 1 if type(v.get('number')) is int else index}, recorded "
                           f"{v.get('recorded_at') or 'at an unrecorded time'}: changed the outcomes. "
                           f"Reason: {str(v.get('reason') or 'not recorded').rstrip('.')}." for index, v in changed),
            evidence=[f'/methods/protocol_versions/{index}' for index, _ in changed],
            source='Protocol amendments that changed the outcomes')
    answer = view.get('answer')
    syntheses = answer.get('syntheses') if isinstance(answer, dict) else None
    groups = []
    for index, synthesis in enumerate(syntheses if isinstance(syntheses, list) else []):
        grouping = synthesis.get('grouping') if isinstance(synthesis, dict) else None
        if not isinstance(grouping, dict) or not _texts(grouping.get('reason')):
            continue
        name = next(iter(_texts(synthesis.get('name')) or _texts(synthesis.get('id'))), f'Synthesis {index + 1}')
        decision = 'combined' if grouping.get('decision') == 'combined' else 'kept separate'
        groups.append((index, f"{name}: {decision}. Reason: {_texts(grouping['reason'])[0].rstrip('.')}."))
    if groups:
        found['5:4'] = Prefill(text='\n'.join(text for _, text in groups),
                               evidence=[f'/answer/syntheses/{index}/grouping' for index, _ in groups],
                               source='The grouping recorded for each synthesis')
    selection = (view.get('paper_selection') or {}).get('selection') if isinstance(view.get('paper_selection'), dict) else None
    method = selection.get('translation_method') if isinstance(selection, dict) else None
    if method:
        for element in ('8:3', '9:4'):
            found[element] = Prefill(text=translation_text(method), evidence=['/paper_selection/selection/translation_method'],
                                     source='The translation method recorded for the run')
    update = (appendix.get('flow') or {}).get('update') if isinstance(appendix.get('flow'), dict) else None
    if isinstance(update, dict) and type(update.get('earlier_reports')) is int and type(update.get('new_reports')) is int:
        studies = update.get('earlier_studies'), update.get('new_studies')
        text = (f"This review updates an earlier Canary run. It includes {update['earlier_reports']:,} reports from that review "
                f"and {update['new_reports']:,} newly found.")
        if all(type(n) is int for n in studies):
            text += f" It includes {studies[0]:,} studies from that review and {studies[1]:,} new studies."
        found['16a:2'] = Prefill(text=text, evidence=['/methods/flow/update'], source='The record flow of the earlier Canary run')
    return found


def collect(report: prisma.Report, entries: list[dict], view: dict | None = None, appendix: dict | None = None) -> Questions:
    """Every element an author can answer, with its current answers, who supplied each, and any answer Canary's record
    suggests for the author to confirm."""
    suggested = prefills(view or {}, appendix)
    elements = {f"{item['id']}:{n}": (item, element) for item in report['items'] for n, element in enumerate(item['elements'], 1)}
    rows = {entry['id']: entry for entry in entries}
    proposed = _proposals(entries)
    groups = []
    for identifier, title, members in GROUPS:
        questions = []
        for key in members:
            item, element = elements[key]
            answers = []
            for passage in element['passages']:
                if passage['supplier'] == 'author':
                    row = rows.get(passage['evidence'][0]) or {}
                    decision = row.get('decision') or {}
                    answers.append(Answer(label='Author', text=passage['text'], evidence=passage['evidence'][1:],
                                          judgement=decision.get('judgement'), entry=passage['evidence'][0],
                                          by=_named(decision), recorded_at=row.get('recorded_at'),
                                          interface=row.get('interface')))
                else:
                    answers.append(Answer(label='Canary record', text=passage['text'], evidence=passage['evidence'],
                                          judgement=None, entry=None, by=None, recorded_at=None, interface=None))
            questions.append(Question(element=key, item=item['id'], title=item['title'], reader_question=item['reader_question'],
                                      requirement=element['requirement'], status=element['status'], conditional=conditional(key),
                                      judgements=judgements(key), shared=SHARED_BY_ELEMENT.get(key),
                                      answers=[*answers, *proposed.get(key, [])], prefill=suggested.get(key)))
        groups.append(Group(id=identifier, title=title, elements=questions))
    shared = [Shared(id=name, title=title, question=question, elements=members,
                     conditional=all(conditional(e) for e in members),
                     judgements=[*ANSWERED, NOT_USED] if all(conditional(e) for e in members) else list(ANSWERED))
              for name, (title, question, members) in SHARED.items()]
    return Questions(edition=report['edition'], groups=groups, shared=shared)


class Result(TypedDict):
    index: int
    element: str | None
    question: str | None
    status: Literal['saved', 'invalid']
    entries: list[str]
    error: str | None


class Receipt(TypedDict):
    last_entry: str
    saved: int
    results: list[Result]


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Expected {label}')
    return value.strip()


def _element(value: object) -> str:
    if not isinstance(value, str) or value not in ELEMENTS:
        raise ValueError(f'{value!r} is not an element only an author answers; see GET /prisma/questions for the 42 that are')
    return value


def _person(by: object) -> dict:
    if not isinstance(by, dict) or set(by) - {'name', 'role'}:
        raise ValueError('Expected the person answering, with a name and role')
    return {'kind': 'person', 'name': _text(by.get('name'), 'the name of the person answering'),
            'role': _text(by.get('role'), 'the role of the person answering'), 'identity': 'self_declared'}


def decision(element: str, judgement: str, text: str, evidence: list[str], person: dict, *, correction: bool) -> dict:
    """An author's answer to one element, as the review decision that records it."""
    return {'subject': 'PRISMA ' + element, 'subject_id': 'prisma:' + element, 'judgement': judgement,
            'status': 'modified' if correction else 'accepted', 'reason': text, 'evidence': evidence,
            'proposed_by': None, 'decided_by': person, 'checked_by': None}


def _evidence(answer: dict) -> list[str]:
    evidence = answer.get('evidence', [STATEMENT])
    if not isinstance(evidence, list) or not evidence:
        raise ValueError('Expected evidence as a list of records or locations')
    return [_text(item, 'each piece of evidence as text') for item in evidence]


def _replaces(answer: dict) -> str | None:
    replaces = answer.get('replaces')
    if replaces is not None and not isinstance(replaces, str):
        raise ValueError('Expected the entry ID of the answer being changed')
    return replaces


def _element_answer(answer: dict, person: dict, batch: 'review_history.Batch', entries: list[dict]) -> list[str]:
    """One element's answer. It replaces the element's open software proposal when it names no entry, and keeps that
    proposal's proposer."""
    element = _element(answer.get('element'))
    judgement = answer.get('judgement')
    if judgement not in judgements(element):
        raise ValueError(f"Element {element} takes the judgement {' or '.join(judgements(element))}")
    replaces = _replaces(answer) or _open_proposal(entries, element)
    found = decision(element, judgement, _text(answer.get('text'), 'the answer text'), _evidence(answer), person,
                     correction=replaces is not None)
    return [batch.record(_deciding(found, entries, replaces), replaces=replaces)]


def _open_proposal(entries: list[dict], element: str) -> str | None:
    """The latest open software proposal for an element, which an author's answer that names nothing replaces."""
    open_proposals = _proposals(entries, answered_too=True).get(element) or []
    return open_proposals[-1]['entry'] if open_proposals else None


def _deciding(found: dict, entries: list[dict], replaces: str | None) -> dict:
    """An answer that replaces a software proposal keeps its proposer, and is accepted when it keeps the proposal's
    judgement, text and evidence, or modified otherwise."""
    proposal = next((row['decision'] for row in entries if row['id'] == replaces), {})
    if proposal.get('status') != 'proposed' or (proposal.get('proposed_by') or {}).get('kind') != 'software':
        return found
    same = all(found[k] == proposal.get(k) for k in ('judgement', 'reason', 'evidence'))
    return dict(found, proposed_by=proposal['proposed_by'], status='accepted' if same else 'modified')


def _derived(entries: list[dict], shared: str) -> dict[str, str]:
    """The standing answer each element took from a shared answer, by element: the latest correction of the element
    answer that cited the statement, whoever made it and whatever it cites."""
    from .methods import _history
    by_subject, replaced, proposals = _history(entries)
    rows = {row['id']: row for row in entries}
    found = {}
    for subject, history in by_subject.items():
        for row in history:
            if (not subject.startswith('prisma:') or row['id'] in proposals
                    or row['decision']['evidence'][:1] != [shared]):
                continue
            current = row['id']
            while replaced.get(current) and replaced[current] not in proposals:
                current = replaced[current]
            if rows[current]['decision']['status'] != 'rejected':
                found[subject.removeprefix('prisma:')] = current
    return found


def _shared_answer(answer: dict, person: dict, batch: 'review_history.Batch', entries: list[dict]) -> list[str]:
    name = answer.get('question')
    if not isinstance(name, str) or name not in SHARED:
        raise ValueError(f"Unknown shared question {name!r}; use one of {', '.join(SHARED)}")
    title, _, members = SHARED[name]
    allowed = [*ANSWERED, NOT_USED] if all(conditional(e) for e in members) else list(ANSWERED)
    judgement = answer.get('judgement')
    if judgement not in allowed:
        raise ValueError(f"The {title.lower()} question takes the judgement {' or '.join(allowed)}")
    text, evidence, replaces = _text(answer.get('text'), 'the answer text'), _evidence(answer), _replaces(answer)
    derived = _derived(entries, replaces) if replaces else {}
    statement = {'subject': 'PRISMA shared question · ' + title, 'subject_id': 'prisma-question:' + name,
                 'judgement': judgement, 'status': 'modified' if replaces else 'accepted', 'reason': text,
                 'evidence': evidence, 'proposed_by': None, 'decided_by': person, 'checked_by': None}
    with batch.together():
        shared = batch.record(statement, replaces=replaces)
        replacing = {element: derived.get(element) or _open_proposal(entries, element) for element in members}
        return [shared, *(batch.record(_deciding(decision(element, judgement, text, [shared, *evidence], person,
                                                          correction=replacing[element] is not None),
                                                 entries, replacing[element]), replaces=replacing[element])
                          for element in members)]


def record(workspace: str | Path, body: object, *, store: Path | None = None) -> Receipt:
    """Record one person's answers to checklist elements in one edition. A shared question's answer is recorded once and
    answers each of its elements, citing that statement. An answer that cannot be recorded is reported and the others
    are saved."""
    from . import review_history
    if not isinstance(body, dict) or set(body) != {'request_id', 'expected_last_entry', 'by', 'answers', 'interface'}:
        raise ValueError('Expected a request ID, the last entry, the person answering, their answers and the interface')
    if body['interface'] not in INTERFACES:
        raise ValueError(f"Expected the interface as one of {', '.join(INTERFACES)}")
    person = _person(body['by'])
    answers = body['answers']
    if not isinstance(answers, list) or not 1 <= len(answers) <= 200:
        raise ValueError('Expected between 1 and 200 answers')
    results: list[Result] = []
    with review_history.batch(workspace, request_id=body['request_id'], expected_last_entry=body['expected_last_entry'],
                              store=store, interface=body['interface']) as batch:
        entries = batch.entries()
        for index, answer in enumerate(answers):
            shape = answer if isinstance(answer, dict) else {}
            element = shape.get('element') if isinstance(shape.get('element'), str) else None
            question = shape.get('question') if isinstance(shape.get('question'), str) else None
            try:
                if not shape or set(shape) - {'element', 'question', 'judgement', 'text', 'evidence', 'replaces'} or \
                        ('element' in shape) == ('question' in shape):
                    raise ValueError('Expected an answer to one element or one shared question, with a judgement, text '
                                     'and optional evidence and replaces')
                saved = (_element_answer(shape, person, batch, entries) if 'element' in shape
                         else _shared_answer(shape, person, batch, entries))
            except review_history.ReviewStorageError:
                raise
            except ValueError as error:
                results.append(Result(index=index, element=element, question=question, status='invalid', entries=[],
                                      error=str(error)[:300]))
            else:
                results.append(Result(index=index, element=element, question=question, status='saved', entries=saved,
                                      error=None))
        last = batch.last_entry
    return Receipt(last_entry=last, saved=sum(r['status'] == 'saved' for r in results), results=results)
