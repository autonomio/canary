"""Author disclosures for a review: its description, rationale, registration, protocol, amendments, support, interests and materials."""
import ipaddress
import re
from typing import Literal, TypedDict
from urllib.parse import urlsplit

FIELDS = {
    'description': ('Review description', ('stated',)),
    'rationale': ('Rationale', ('stated',)),
    'registration': ('Registration', ('registered', 'unregistered')),
    'protocol': ('Protocol location', ('available', 'not_prepared')),
    'amendments': ('Amendments and their reasons', ('stated', 'none')),
    'support': ('Financial and other support', ('stated', 'none')),
    'sponsor_roles': ('Role of funders and sponsors', ('stated', 'none')),
    'competing_interests': ('Competing interests', ('stated', 'none')),
    'interest_management': ('How competing interests were managed', ('stated', 'none')),
    'materials:forms': ('Data collection forms', ('public', 'on_request', 'not_available')),
    'materials:extracted_data': ('Data extracted from included studies', ('public', 'on_request', 'not_available')),
    'materials:analysis_data': ('Data used for the analyses', ('public', 'on_request', 'not_available')),
    'materials:code': ('Analytic code', ('public', 'on_request', 'not_available')),
    'materials:other': ('Other materials', ('public', 'on_request', 'not_available')),
}
PREFIX = 'disclosure:'
ATTRIBUTION = 'Author statement'
EMAIL = re.compile(r'[^@\s]+@[^@\s]+\.[^@\s]+')
JUDGEMENTS = {'stated': 'Stated', 'none': 'None declared', 'registered': 'Registered', 'unregistered': 'Not registered',
              'available': 'Available', 'not_prepared': 'No protocol was prepared', 'public': 'Publicly available',
              'on_request': 'Available on request', 'not_available': 'Not available'}


class Statement(TypedDict):
    judgement: str
    text: str
    public_links: list[str]
    other_locations: list[str]
    source: Literal['declaration', 'decision']
    entry: str | None
    by: str | None
    recorded_at: str | None
    warning: str | None


class Disclosure(TypedDict):
    field: str
    label: str
    status: Literal['answered', 'unanswered', 'disagreeing']
    statements: list[Statement]


def public_link(value: object) -> bool:
    """Whether a location is a link a reader can open: an HTTPS address on a public host, not a local path."""
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https' or not host:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return '.' in host and not host.endswith(('.localhost', '.local', '.internal', '.lan', '.home', '.test'))


def validate(decision: dict) -> None:
    """Raise ValueError if a disclosure decision names an unknown field or a judgement that field does not take."""
    subject = decision.get('subject_id')
    if not isinstance(subject, str) or not subject.startswith(PREFIX):
        return
    field = subject.removeprefix(PREFIX)
    if field not in FIELDS:
        raise ValueError(f"Unknown disclosure {field!r}; use one of {', '.join(FIELDS)}.")
    allowed = FIELDS[field][1]
    if decision.get('judgement') not in allowed:
        raise ValueError(f"A {field} disclosure takes the judgement {' or '.join(allowed)}.")


def _statement(judgement: str, text: str, locations: list, source: str, **fields) -> Statement:
    links = [str(item).strip() for item in locations if public_link(item)]
    others = [str(item).strip() for item in locations if str(item).strip() and not public_link(item)]
    warning = None
    if judgement in ('public', 'available', 'registered') and not links:
        warning = 'No public link was supplied. A local path or description does not show that readers can open it.'
    if judgement == 'on_request' and not links and not any(EMAIL.search(item) for item in [text or '', *others]):
        warning = 'No contact was given. Name who handles requests and how to reach them.'
    return Statement(judgement=judgement, text=text, public_links=links, other_locations=others, source=source,
                     entry=fields.get('entry'), by=fields.get('by'), recorded_at=fields.get('recorded_at'), warning=warning)


def declared(spec: dict | None, versions: list[dict] | None) -> dict[str, list[Statement]]:
    """Read the disclosures already supplied with a review: its declared registration, rationale and amendments."""
    result: dict[str, list[Statement]] = {}
    registration = (spec or {}).get('registration') if isinstance(spec, dict) else None
    if isinstance(registration, dict) and registration.get('status') == 'registered':
        text = f"{registration.get('registry')}, {registration.get('identifier')}" + (
            f", registered on {registration['registered_on']}" if registration.get('registered_on') else '')
        result['registration'] = [_statement('registered', text, [registration.get('record_url') or ''], 'declaration')]
    elif isinstance(registration, dict) and registration.get('status') == 'unregistered':
        result['registration'] = [_statement('unregistered', 'Declared unregistered in the research declaration.', [], 'declaration')]
    versions = [v for v in versions or [] if isinstance(v, dict)]
    if versions:
        rationale = (versions[0].get('plan') or {}).get('rationale')
        texts = [rationale] if isinstance(rationale, str) else [t for t in rationale or [] if isinstance(t, str)] \
            if isinstance(rationale, list) else []
        if any(t.strip() for t in texts):
            result['rationale'] = [_statement('stated', '\n'.join(t for t in texts if t.strip()), [], 'declaration')]
        changes = [f"Amendment {v['number'] - 1}, recorded {v.get('recorded_at') or 'at an unrecorded time'}, "
                   f"{(v.get('stage') or 'stage not recorded').lower()}: changed {', '.join(v.get('changed') or []) or 'the plan'}. "
                   f"Reason: {(v.get('reason') or 'not recorded').rstrip('.')}." for v in versions[1:] if isinstance(v.get('number'), int)]
        result['amendments'] = [_statement('stated', '\n'.join(changes), [], 'declaration')] if changes else \
            [_statement('none', 'The protocol history records no amendment.', [], 'declaration')]
    return result


def collect(saved: dict[str, list[Statement]] | None, entries: list[dict]) -> list[Disclosure]:
    """Every disclosure field with what the declaration and the decision history say, keeping unanswered fields."""
    from .methods import _actor, _history, _standing
    by_subject, replaced, proposals = _history(entries)
    result = []
    for field, (label, _) in FIELDS.items():
        statements = list((saved or {}).get(field, []))
        for row in _standing(by_subject.get(PREFIX + field, []), replaced, proposals):
            decision = row['decision']
            if (decision.get('decided_by') or {}).get('kind') != 'person':
                continue
            by = _actor(decision.get('decided_by'))
            name = (decision.get('decided_by') or {}).get('name')
            places = [item for item in decision.get('evidence') or [] if item not in (ATTRIBUTION, f'Statement by {name}')]
            statement = _statement(str(decision['judgement']), decision['reason'], places,
                                   'decision', entry=row['id'], by=by, recorded_at=row.get('recorded_at'))
            if statement['judgement'] not in FIELDS[field][1]:
                statement['warning'] = f"The judgement {statement['judgement']!r} is not one this disclosure takes."
            statements.append(statement)
        recorded = [s for s in statements if s['source'] == 'decision']
        current = recorded or statements
        status = 'unanswered' if not current else 'disagreeing' if len(
            {(s['judgement'], s['text'], tuple(s['public_links'])) for s in recorded}) > 1 else 'answered'
        result.append(Disclosure(field=field, label=label, status=status, statements=statements))
    return result


def statement_lines(statement: Statement) -> list[str]:
    """The statement as a reader sees it: what was said, the links a reader can open and the other locations given."""
    heading = JUDGEMENTS.get(statement['judgement'], statement['judgement'])
    lines = [f"{heading}: {statement['text']}" if statement['text'] else heading + '.']
    lines.extend(f"Public link: {link}" for link in statement['public_links'])
    lines.extend((f"Contact: {location}" if statement['judgement'] == 'on_request' and EMAIL.fullmatch(location)
                  else f"Location given: {location} (not a public link)") for location in statement['other_locations'])
    return lines + ([statement['warning']] if statement['warning'] else [])


ITEMS = {'24a:1': 'registration', '24b:1': 'protocol', '24c:1': 'amendments', '25:1': 'support', '25:2': 'sponsor_roles',
         '26:1': 'competing_interests', '26:2': 'interest_management'}
MATERIALS = [field for field in FIELDS if field.startswith('materials:')]


def checklist_answers(disclosed: list[Disclosure]) -> dict[str, tuple[str, list[dict]]]:
    """Answer PRISMA items 24 to 27 from the disclosures; an unanswered field stays missing."""
    fields = {item['field']: item for item in disclosed}
    if set(fields) != set(FIELDS):
        return {}

    def passages(*names: str) -> list[dict]:
        return [dict(text='\n'.join([f"{fields[name]['label']} · " + statement_lines(statement)[0], *statement_lines(statement)[1:]]),
                     evidence=[statement['entry'], *statement['public_links'], *statement['other_locations']]
                     if statement['entry'] else ['/disclosures/' + name], supplier='author' if statement['entry'] else 'run')
                for name in names for statement in fields[name]['statements']]

    def status(name: str) -> str:
        item = fields[name]
        if item['status'] != 'answered':
            return 'missing' if item['status'] == 'unanswered' else 'partial'
        return 'partial' if any(s['warning'] for s in item['statements']) else 'complete'

    answers = {key: (status(name), passages(name)) for key, name in ITEMS.items() if fields[name]['statements']}
    interests = fields['competing_interests']
    if '26:2' not in answers and interests['status'] == 'answered' and all(s['judgement'] == 'none' for s in interests['statements']):
        answers['26:2'] = ('inapplicable', passages('competing_interests'))
    answered = [name for name in MATERIALS if fields[name]['statements']]
    if answered:
        answers['27:1'] = ('complete' if all(fields[name]['status'] == 'answered' for name in MATERIALS) else 'partial',
                           passages(*answered))
        for key, judgement in (('27:2', 'public'), ('27:3', 'on_request')):
            chosen = [name for name in answered if any(s['judgement'] == judgement for s in fields[name]['statements'])]
            if chosen:
                answers[key] = ('complete' if all(status(name) == 'complete' for name in chosen) else 'partial', passages(*chosen))
            elif len(answered) == len(MATERIALS):
                answers[key] = ('inapplicable', passages(*answered))
    return answers
