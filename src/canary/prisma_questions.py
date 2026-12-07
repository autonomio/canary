"""The PRISMA checklist elements an author answers, grouped as an author would meet them, with what is recorded for each."""
from typing import Literal, TypedDict

from . import prisma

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
Label = Literal['Author', 'Canary record', 'Software proposal']


class Answer(TypedDict):
    label: Label
    text: str
    evidence: list[str]
    judgement: str | None
    entry: str | None
    by: str | None
    recorded_at: str | None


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


def _person(decision: dict) -> str | None:
    person = decision.get('decided_by') or decision.get('proposed_by') or {}
    if not isinstance(person, dict) or not person.get('name'):
        return None
    return f"{person['name']}, {person.get('role')}" if person.get('kind') == 'person' else f"{person['name']} (software)"


def _proposals(entries: list[dict]) -> dict[str, list[Answer]]:
    from .methods import _history, _superseded
    by_subject, replaced, proposals = _history(entries)
    found: dict[str, list[Answer]] = {}
    for subject, rows in by_subject.items():
        if not subject.startswith('prisma:'):
            continue
        for row in rows:
            decision = row['decision']
            if (row['id'] not in proposals or (decision.get('proposed_by') or {}).get('kind') != 'software'
                    or _superseded(row['id'], replaced, set())):
                continue
            found.setdefault(subject.removeprefix('prisma:'), []).append(Answer(
                label='Software proposal', text=decision['reason'], evidence=list(decision['evidence']),
                judgement=decision['judgement'], entry=row['id'], by=_person(decision), recorded_at=row.get('recorded_at')))
    return found


def collect(report: prisma.Report, entries: list[dict]) -> Questions:
    """Every element an author can answer, with its current answers and who supplied each."""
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
                                          by=_person(decision), recorded_at=row.get('recorded_at')))
                else:
                    answers.append(Answer(label='Canary record', text=passage['text'], evidence=passage['evidence'],
                                          judgement=None, entry=None, by=None, recorded_at=None))
            questions.append(Question(element=key, item=item['id'], title=item['title'], reader_question=item['reader_question'],
                                      requirement=element['requirement'], status=element['status'], conditional=conditional(key),
                                      judgements=judgements(key), shared=SHARED_BY_ELEMENT.get(key),
                                      answers=[*answers, *proposed.get(key, [])]))
        groups.append(Group(id=identifier, title=title, elements=questions))
    shared = [Shared(id=name, title=title, question=question, elements=members,
                     conditional=all(conditional(e) for e in members),
                     judgements=[*ANSWERED, NOT_USED] if all(conditional(e) for e in members) else list(ANSWERED))
              for name, (title, question, members) in SHARED.items()]
    return Questions(edition=report['edition'], groups=groups, shared=shared)
