"""PRISMA 2020 reporting checklist for saved reviews."""
from functools import lru_cache
from html import escape
from typing import Literal, TypedDict
from importlib.resources import files
import json

from . import prisma_abstract, prisma_records, review_history
from .prisma_abstract import Availability, Title


@lru_cache(maxsize=1)
def catalogue() -> dict:
    """Load the versioned checklist shipped with Canary."""
    return json.loads(files('canary').joinpath('prisma_2020.json').read_text(encoding='utf-8'))


Status = Literal['complete', 'partial', 'missing', 'inapplicable']


class _Passage(TypedDict):
    text: str
    evidence: list[str]
    supplier: Literal['run', 'author']


class Passage(_Passage, total=False):
    by: str
    interface: Literal['dashboard', 'cli', 'mcp', 'file_import', 'not_recorded']


class Element(TypedDict):
    basis: str
    requirement: str
    status: Status
    location: str | None
    passages: list[Passage]


class Item(TypedDict):
    reader_question: str
    heading: str
    id: str
    title: str
    status: Status
    elements: list[Element]
    missing_elements: list[str]
    see_also: list[str]


class Count(TypedDict):
    label: str
    value: int | None
    evidence: str | None


LinkKind = Literal['saved_review', 'methods', 'disclosure', 'checklist_item', 'decision', 'passage', 'external', 'statement']


class Link(TypedDict):
    item: str
    element: int
    evidence: str
    kind: LinkKind
    resolved: bool | None


class LinkCheck(TypedDict):
    edition: str
    checked: int
    resolved: int
    unresolved: list[Link]
    unchecked: list[Link]


class Report(TypedDict):
    title: Title | None
    availability: list[Availability]
    selection_summary: list[str]
    counts: list[Count]
    version: str
    citation: str
    license: str
    sources: list[str]
    question: str
    edition: str
    items: list[Item]
    links: LinkCheck


def counts(coverage: dict, known: dict | None = None) -> list[Count]:
    """List the five review counts, preserving unknown totals; counts from the methods appendix replace the run's own."""
    result = []
    settled = {'included_report_count': 'reports', 'included_study_count': 'studies', 'participant_count': 'participants'}
    for label, field in [('Unique candidate records', 'discovered_candidates'),
                         ('Included reports', 'included_report_count'),
                         ('Reviewed publications', 'reviewed_papers'),
                         ('Included studies', 'included_study_count'),
                         ('Participants', 'participant_count')]:
        if known is not None and field in settled:
            value, path = known[settled[field]], '/methods/study_count'
        else:
            value, path = coverage.get(field), '/coverage/' + field
        recorded = type(value) is int and value >= 0
        result.append(Count(label=label, value=value if recorded else None, evidence=path if recorded else None))
    return result


def count_text(count: Count) -> str:
    """Format a review count with its unit."""
    value = count['value']
    return f"{count['label']}: {value:,}" if value is not None else count['label'] + ': unknown'


def selection_summary(view: dict) -> list[str]:
    """Describe how many discovered records remained unassessed."""
    coverage = view.get('coverage', {})
    total, assessed = coverage.get('discovered_candidates'), coverage.get('assessed_candidates')
    if type(total) is int and type(assessed) is int and 0 <= assessed < total:
        return [f'Canary assessed {assessed:,} of the {total:,} records it found.',
                f'The remaining {total - assessed:,} records may include relevant papers.']
    return []


def _run_answers(view: dict) -> dict:
    answers = {}
    def add(key, text, path, status='partial'):
        if isinstance(text, str) and text.strip():
            answers[key] = (status, [dict(text=text.strip(), evidence=[path], supplier='run')])

    graph = view.get('answer', {})
    question = graph.get('question')
    if question == '?':
        question = None
    add('4:1', question, '/answer/question')
    add('abstract-2:1', question, '/answer/question', 'complete')
    plan = view.get('query_net', {})
    selection = view.get('paper_selection', {}).get('selection', {})
    add('8:4', selection.get('approach'), '/paper_selection/selection/approach')
    add('6:2', view.get('run', {}).get('search_scope'), '/run/search_scope')
    eligibility = plan.get('eligibility')
    if isinstance(eligibility, dict):
        text = '\n'.join(f'{role}: {rule}' for role, rule in eligibility.items() if isinstance(rule, str) and rule.strip())
        add('5:1', text, '/query_net/eligibility')
        add('abstract-3:1', text, '/query_net/eligibility')
    queries = (view.get('coverage', {}).get('search_progress') or {}).get('queries', {})
    if isinstance(queries, dict):
        passages = []
        attempted = False
        for identifier, query in queries.items():
            if not isinstance(query, dict) or not isinstance(query.get('search'), str) or not query['search'].strip():
                continue
            pages = query.get('pages')
            if query.get('complete') is True:
                state = 'Completed'
            elif type(pages) is int and pages > 0:
                state = 'Started'
            elif query.get('failure_status') or query.get('failure'):
                state = 'Attempted'
            else:
                state = 'Planned (no recorded attempt)'
            if state != 'Planned (no recorded attempt)':
                attempted = True
            if type(pages) is int and pages >= 0:
                state += f' · {pages} page' + ('' if pages == 1 else 's')
            if query.get('failure_status'):
                state += f" · HTTP {query['failure_status']}"
            elif isinstance(query.get('failure'), str) and query['failure']:
                state += ' · ' + query['failure']
            pointer = identifier.replace('~', '~0').replace('/', '~1')
            passages.append(Passage(text=f"{identifier} · {state}\n{query['search']}",
                                    evidence=['/coverage/search_progress/queries/' + pointer], supplier='run'))
        if passages:
            answers['7:1'] = ('partial' if attempted else 'missing', passages)
    summaries = []
    for paragraph in graph.get('executive_summary', []):
        summary = paragraph.get('text') if isinstance(paragraph, dict) else paragraph
        if isinstance(summary, str) and summary.strip():
            summaries.append(summary)
    add('abstract-8:1', '\n'.join(summaries), '/answer/executive_summary')
    outcomes = plan.get('outcomes', [])
    if isinstance(outcomes, list):
        names = (o.get('name') if isinstance(o, dict) else o for o in outcomes)
        add('10a:1', '\n'.join(name for name in names if isinstance(name, str)), '/query_net/outcomes')
    limitations = selection.get('selection_limitations')
    if isinstance(limitations, list):
        limitations = '\n'.join(text for text in limitations if isinstance(text, str) and text.strip())
    add('23c:1', limitations, '/paper_selection/selection/selection_limitations')
    next_questions = [q['question'] for q in graph.get('next_questions', [])
                      if isinstance(q, dict) and isinstance(q.get('question'), str)]
    add('23d:2', '\n'.join(next_questions), '/answer/next_questions')
    for index, result in enumerate(graph.get('study_results', [])):
        fields = result.get('fields', {}) if isinstance(result, dict) else {}
        for key, field in [('17:2', 'setup'), ('19:1', 'value')]:
            value = fields.get(field)
            if isinstance(value, dict) and isinstance(value.get('value'), str) and value['value'].strip():
                path = f'/answer/study_results/{index}/fields/{field}/value'
                _, passages = answers.setdefault(key, ('partial', []))
                same = next((p for p in passages if p['text'] == value['value']), None) if key == '17:2' else None
                if same is not None:
                    same['evidence'].extend(e for e in [path, *value.get('paragraph_ids', [])] if e not in same['evidence'])
                else:
                    passages.append(dict(text=value['value'], evidence=[path, *value.get('paragraph_ids', [])], supplier='run'))
    for key, field in [('abstract-7:1', 'included_study_count'), ('abstract-7:2', 'participant_count')]:
        total = view.get('coverage', {}).get(field)
        if type(total) is int and total >= 0:
            add(key, str(total), '/coverage/'+field, 'complete')
    return answers


def _status(statuses: list[Status]) -> Status:
    if all(s == 'inapplicable' for s in statuses):
        return 'inapplicable'
    if all(s in ('complete', 'inapplicable') for s in statuses):
        return 'complete'
    return 'partial' if any(s in ('complete', 'partial') for s in statuses) else 'missing'


def report(view: dict, edition: dict, appendix: dict | None = None) -> Report:
    """Build the checklist from a saved review, its methods appendix with the disclosures, and its decision history."""
    from .assessments import checklist_answers as assessed, review
    from . import certainty, discussion, investigations, missing_results
    from .disclosures import checklist_answers
    data = catalogue()
    reviewed = review(view.get('answer') or {}, edition['entries'], (appendix or {}).get('records'), edition['last_entry'])
    answers = {**_run_answers(view), **prisma_abstract.answers(view, appendix),
               **checklist_answers((appendix or {}).get('disclosures') or [])}
    for key, found in prisma_records.answers(view, appendix, edition['entries']).items():
        if key in answers:
            answers[key] = (answers[key][0] if found[0] == 'missing' else found[0], [*answers[key][1], *found[1]])
        else:
            answers[key] = found
    rated = certainty.read(view, edition['entries'], (appendix or {}).get('records'), edition['last_entry'])
    missing = missing_results.review(view.get('answer') or {}, edition['entries'], edition['last_entry'])
    explored = investigations.review(view.get('answer') or {}, edition['entries'], edition['last_entry'])
    for found in (assessed(reviewed), missing_results.checklist_answers(missing), certainty.checklist_answers(rated),
                  discussion.checklist_answers(rated['discussion']), investigations.checklist_answers(explored)):
        for key, (status, passages) in found.items():
            answers[key] = (answers[key][0], [*answers[key][1], *passages]) if key in answers else (status, passages)
    declarations = _declarations(edition['entries'])
    items: list[Item] = []
    for definition in data['items']:
        number = definition['id']
        elements: list[Element] = []
        for i, requirement in enumerate(definition['elements'], 1):
            key = f'{number}:{i}'
            status, passages = answers.get(key, ('missing', []))
            basis = 'saved_run' if passages else 'not_recorded'
            if key in declarations:
                statements = declarations[key]
                passages = [*passages, *(p for _, p in statements)]
                basis = statements[0][0] if len(statements) == 1 else 'unresolved_decisions'
                if basis == 'reported' or (basis == 'not_used' and number in ('24a', '24b', 'abstract-12')):
                    status = 'complete'
                elif basis == 'inapplicable' or (basis == 'not_used' and i in definition.get('conditional_elements', ())):
                    status = 'inapplicable'
                elif basis == 'archive_missing':
                    status = 'missing'
                else:
                    status = 'partial'
            location = f'#answer-{number}-{i}' if passages else None
            elements.append(dict(requirement=requirement, basis=basis, status=status, location=location, passages=passages))
        items.append(dict(reader_question=definition['reader_question'], id=number, title=definition['title'], heading=data['headings'][definition['heading']],
                          status=_status([e['status'] for e in elements]),
                          elements=elements, see_also=definition.get('see_also', []),
                          missing_elements=[e['requirement'] for e in elements if e['status'] in ('partial', 'missing')]))
    abstract = [row for row in items if row['id'].startswith('abstract-')]
    abstract_item = next(row for row in items if row['id'] == '2')
    abstract_element = abstract_item['elements'][0]
    abstract_status = _status([row['status'] for row in abstract])
    abstract_item['status'] = abstract_element['status'] = abstract_status
    abstract_item['missing_elements'] = [row['id'] + ' · ' + row['title'] for row in abstract
                                        if row['status'] in ('partial', 'missing')]
    if not abstract_element['passages']:
        abstract_element['basis'] = 'abstract_checklist'
        abstract_element['location'] = '#answer-2-1'
        abstract_element['passages'] = [Passage(text='See the twelve abstract items below.',
                                                evidence=abstract_item['see_also'], supplier='run')]
    known = prisma_abstract.totals(view, appendix) if appendix is not None else None
    result = Report(title=prisma_abstract.title(appendix, view) if appendix is not None else None, availability=prisma_abstract.availability(view, appendix), selection_summary=selection_summary(view),
                    counts=counts(view.get('coverage', {}), known), version=data['version'], citation=data['citation'], license=data['license'], sources=data['sources'],
                question=view.get('answer', {}).get('question') or 'Research review', edition=edition['last_entry'], items=items)
    result['links'] = links(result, view, appendix, edition['entries'])
    validate(result)
    return result


def _found(value: object, parts: list[str]) -> bool:
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return False
    return True


def links(result: Report, view: dict, appendix: dict | None, entries: list[dict]) -> LinkCheck:
    """Follow every piece of evidence a populated checklist answer cites to the saved review, its methods appendix,
    the recorded decisions of the edition the checklist names, or the passages of the saved sources."""
    decisions = {entry['id'] for entry in entries}
    items = {item['id'] for item in result['items']}
    answer = view.get('answer') if isinstance(view.get('answer'), dict) else {}
    passages = {p.get('id') for p in answer.get('passages') or [] if isinstance(p, dict)}
    disclosed = {d.get('field') for d in (appendix or {}).get('disclosures') or [] if isinstance(d, dict)}
    found: list[Link] = []
    for item in result['items']:
        for number, element in enumerate(item['elements'], 1):
            for passage in element['passages']:
                for position, evidence in enumerate(passage['evidence']):
                    parts = [part.replace('~1', '/').replace('~0', '~') for part in evidence.split('/')[1:]]
                    if evidence.startswith(('http://', 'https://')):
                        kind, resolved = 'external', None
                    elif evidence.startswith('/methods/'):
                        kind, resolved = 'methods', _found(appendix or {}, parts[1:])
                    elif evidence.startswith('/disclosures/'):
                        kind, resolved = 'disclosure', len(parts) == 2 and parts[1] in disclosed
                    elif evidence.startswith('/'):
                        kind, resolved = 'saved_review', _found(view, parts)
                    elif evidence in items:
                        kind, resolved = 'checklist_item', True
                    elif evidence in decisions or (passage['supplier'] == 'author' and position == 0):
                        kind, resolved = 'decision', evidence in decisions
                    elif passage['supplier'] == 'author':
                        kind, resolved = 'statement', None
                    else:
                        kind, resolved = 'passage', evidence in passages
                    found.append(Link(item=item['id'], element=number, evidence=evidence, kind=kind, resolved=resolved))
    return LinkCheck(edition=result['edition'], checked=sum(link['resolved'] is not None for link in found),
                     resolved=sum(link['resolved'] is True for link in found),
                     unresolved=[link for link in found if link['resolved'] is False],
                     unchecked=[link for link in found if link['resolved'] is None])


def _declarations(entries: list[dict]) -> dict[str, list[tuple[str, Passage]]]:
    declarations: dict[str, list[tuple[str, Passage]]] = {}
    subjects: dict[str, str] = {}
    replaced = {entry['replaces'] for entry in entries if entry.get('replaces')}
    for entry in entries:
        d = entry['decision']
        predecessor = entry.get('replaces')
        subject = review_history.subject_id(entry, subjects.get(predecessor, entry['id']) if predecessor else entry['id'])
        subjects[entry['id']] = subject
        if (entry['id'] in replaced or not subject.startswith('prisma:') or
                d['status'] not in ('accepted', 'modified') or (d.get('decided_by') or {}).get('kind') != 'person' or
                d['judgement'] not in ('reported', 'partial', 'not_used', 'archive_missing', 'inapplicable')):
            continue
        if not d['reason'].strip() or not any(str(e).strip() for e in d['evidence']):
            continue
        person, software = d['decided_by'], d.get('proposed_by') or {}
        proposed = f"; proposed by {software.get('name')} ({software.get('model_version')})" if software.get('kind') == 'software' else ''
        passage = Passage(text=d['reason'], evidence=[entry['id'], *d['evidence']], supplier='author',
                          by=f"{person.get('name')}, {person.get('role')}{proposed}", interface=entry.get('interface') or 'not_recorded')
        declarations.setdefault(subject.removeprefix('prisma:'), []).append((d['judgement'], passage))
    return declarations


INTERFACE_NAMES = {'dashboard': 'Recorded in the dashboard', 'cli': 'Recorded with the CLI', 'mcp': 'Recorded through MCP',
                   'file_import': 'Imported from a file', 'not_recorded': 'Interface not recorded'}


class ChecklistValidationError(ValueError):
    """The generated checklist disagrees with the published catalogue."""


def validate(result: Report) -> None:
    """Check exported rows and their answer targets against the published catalogue."""
    expected = {r['id']: r for r in catalogue()['items']}
    ids = [r['id'] for r in result['items']]
    if len(ids) != len(expected) or set(ids) != set(expected):
        raise ChecklistValidationError('Missing, duplicate or unexpected PRISMA checklist ID')
    for row in result['items']:
        requirements = expected[row['id']]['elements']
        if [e['requirement'] for e in row['elements']] != requirements:
            raise ChecklistValidationError(f"Incorrect essential elements for PRISMA item {row['id']}")
        for i, element in enumerate(row['elements'], 1):
            target = f"#answer-{row['id']}-{i}" if element['passages'] else None
            if element['location'] != target or (element['status'] in ('complete', 'inapplicable') and not target):
                raise ChecklistValidationError(f"Missing or incorrect answer location for PRISMA item {row['id']}")


def html(result: Report, entries: list[dict] | None = None, assessed: dict | None = None, rated: dict | None = None,
         missing: dict | None = None) -> str:
    """Render a standalone checklist with the cited reviewer decisions."""
    lines = ['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
             '<title>PRISMA checklist</title><style>body{font:1rem/1.5 system-ui;max-width:68rem;margin:2rem auto;padding:0 1rem}'
             'td,th{padding:.4rem .7rem;text-align:left;vertical-align:top}article{margin:1rem 0}blockquote{white-space:pre-wrap}</style><main>',
             '<h1>PRISMA checklist</h1>', '<p>' + escape(result['question']) + '</p>']
    draft = result['title']
    if draft is not None:
        lines.append('<h2>Draft title</h2><p><strong>' + escape(draft['text'] or 'No review description was recorded.') + '</strong></p>')
        if not draft['systematic']:
            lines.append('<p>The systematic-review label is withheld until the recorded work supports it.</p>')
        if draft['unfinished']:
            lines.append('<p>Unfinished work</p><ul>' + ''.join('<li>' + escape(line) + '</li>' for line in draft['unfinished']) + '</ul>')
    lines.extend(['<h2>Abstract</h2>', '<p>Counts recorded by the run</p>',
                  '<p>' + ' · '.join(escape(count_text(c)) for c in result['counts']) + '</p>'])
    check = result['links']
    lines.append('<h2>Citations</h2><p>' + escape(f"{check['resolved']} of {check['checked']} citations resolve against edition "
                                                   f"{check['edition']}.") + '</p>')
    for title, rows in (('Citations that do not resolve', check['unresolved']),
                        ('Citations outside the saved review, not checked', check['unchecked'])):
        if rows:
            lines.append('<p>' + escape(title) + '</p><ul>' + ''.join(
                '<li>' + escape(f"{r['item']}, element {r['element']} · {r['kind'].replace('_', ' ')} · {r['evidence']}") + '</li>'
                for r in rows) + '</ul>')
    lines.append('<h2>Materials and what the bundle keeps</h2><dl>')
    for row in result['availability']:
        lines.append('<dt>' + escape(row['label']) + '</dt><dd>' + '<br>'.join(escape(line) for line in row['text'].split('\n')) + '</dd>')
    lines.append('</dl>')
    included = next(item for item in result['items'] if item['id'] == 'abstract-7')
    for label, element in zip(('Included studies', 'Participants'), included['elements'][:2]):
        for passage in element['passages']:
            if passage['supplier'] == 'author':
                lines.append('<p>' + label + ' · author statement: <a href="' + '#decision-' + escape(passage['evidence'][0])
                             + '">' + escape(passage['text']) + '</a></p>')
    lines.append('<table><thead><tr><th>Item</th><th>Reporting status</th><th>Recorded answers</th></tr></thead><tbody>')
    sections = []
    decisions = {entry['id']: entry['decision'] for entry in entries or []}
    cited_decisions: dict[str, Passage] = {}
    last_heading = None
    for item in result['items']:
        links = []
        if item['heading'] != last_heading:
            last_heading = item['heading']
            lines.append('<tr><th colspan="3">' + escape(item['heading']) + '</th></tr>')
        title = escape(item['id'] + ' · ' + item['title'])
        sections.append(f'<section id="item-{item["id"]}"><h2>{title}</h2>')
        for i, element in enumerate(item['elements'], 1):
            anchor = f'answer-{item["id"]}-{i}'
            if element['location']:
                links.append(f'<a href="#{anchor}">Element {i}</a>')
            sections.append(f'<article id="{anchor}"><strong>{escape(element["status"].capitalize())}</strong> · '
                            + escape(element['requirement']))
            for p in element['passages']:
                attribution = ''
                if p['supplier'] == 'author':
                    entry = p['evidence'][0]
                    cited_decisions[entry] = p
                    attribution = f'<a href="#decision-{escape(entry)}">Recorded decision</a>'
                sections.append(attribution + '<blockquote>' + escape(p['text']) + '</blockquote><p>' + escape(p['supplier'].capitalize())
                                + ' · ' + escape(' · '.join(p['evidence']) or 'nothing recorded to cite') + '</p>')
            if element['basis'] not in ('saved_run', 'reported', 'abstract_checklist'):
                sections.append('<p>' + escape(element['basis'].replace('_', ' ').capitalize()) + '</p>')
            sections.append('</article>')
        if item['see_also']:
            sections.append('<p>' + ' · '.join(f'<a href="#item-{n}">{n}</a>' for n in item['see_also']) + '</p>')
        sections.append('</section>')
        lines.append(f'<tr><td><a href="#item-{item["id"]}">{title}</a></td><td>{item["status"].capitalize()}</td>'
                     + '<td>' + ' · '.join(links) + '</td></tr>')
    if assessed is not None:
        from .assessments import html as assessment_sections
        sections.extend(assessment_sections(assessed))
    if missing is not None:
        from .missing_results import html as missing_sections
        sections.extend(missing_sections(missing))
    if rated is not None:
        from . import certainty, discussion
        sections.extend(certainty.html(rated))
        sections.extend(discussion.html(rated['discussion']))
    if cited_decisions:
        sections.append('<section><h2>Recorded decisions</h2>')
        for entry_id, passage in cited_decisions.items():
            decision = decisions.get(entry_id, {})
            person = decision.get('decided_by') or {}
            sections.append(f'<article id="decision-{escape(entry_id)}"><h3>Reviewer decision</h3>')
            if person.get('name'):
                sections.append('<p>' + escape(person['name']) + ' · ' + escape(decision['judgement']) + ' · '
                                + escape(INTERFACE_NAMES.get(passage.get('interface') or 'not_recorded', '')) + '</p>')
            sections.append('<p>' + escape(passage['text']) + '</p><p>' +
                            escape(' · '.join(passage['evidence'])) + '</p></article>')
        sections.append('</section>')
    return '\n'.join([*lines, '</tbody></table>', *sections, '<footer>Adapted from ' + escape(result['citation']),
                      ' · '.join('<a href="' + escape(url) + '">' + label + '</a>'
                                 for url, label in zip(result['sources'], ['Main and expanded checklists', 'Abstract checklist'])),
                      '<a href="' + escape(result['license']) + '">CC BY 4.0</a></footer></main></html>'])
