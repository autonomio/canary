"""Answer the PRISMA checklist's author-only elements from the CLI, one at a time or in a guided pass, through the API."""
from argparse import Namespace
import secrets
import sys
from collections.abc import Callable
from urllib.parse import quote

Request = Callable[..., dict]
CHOICES = {'r': 'reported', 'p': 'partial', 'n': 'not_used'}
LABELS = {'reported': 'answered', 'partial': 'partly answered', 'not_used': "didn't apply"}


def _request_id() -> str:
    return 'cli-' + secrets.token_hex(12)


def _post(request: Request, root: str, person: dict, answers: list[dict]) -> dict:
    latest = request('GET', root + '/review-decisions')['last_entry']
    return request('POST', root + '/prisma/answers', json={'request_id': _request_id(), 'expected_last_entry': latest,
                                                          'by': person, 'interface': 'cli', 'answers': answers})


def _person(args: Namespace) -> dict:
    if not args.by or not args.role:
        raise ValueError('Name the person answering with --by and --role')
    return {'name': args.by, 'role': args.role}


def run(args: Namespace, request: Request) -> dict | None:
    """Read the questions, record one answer, or run the guided pass; the guided pass prints as it goes."""
    root = '/api/runs/' + quote(args.key, safe='')
    if args.questions:
        return request('GET', root + '/prisma/questions')
    if args.guided:
        guided(request, root)
        return None
    if not args.judgement or not args.text:
        raise ValueError('Give the answer with --judgement and --text')
    shared = request('GET', root + '/prisma/questions')['shared']
    answer: dict = {'question' if args.answer in {s['id'] for s in shared} else 'element': args.answer,
                    'judgement': args.judgement, 'text': args.text}
    if args.evidence:
        answer['evidence'] = args.evidence
    if args.replaces:
        answer['replaces'] = args.replaces
    receipt = _post(request, root, _person(args), [answer])
    result = receipt['results'][0]
    if result['status'] != 'saved':
        raise ValueError(f"{args.answer}: {result['error']}")
    return receipt


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return 'q'


def _choose(judgements: list[str]) -> str | None:
    options = ' · '.join(f'[{key}] {LABELS[value]}' for key, value in CHOICES.items() if value in judgements)
    while True:
        picked = _ask(f'  {options} · [Enter] skip · [q] stop: ').lower()
        if picked in ('', 'q'):
            return picked or None
        if CHOICES.get(picked) in judgements:
            return CHOICES[picked]


def guided(request: Request, root: str) -> None:
    """Go through the shared questions and then each unanswered element, saving each answer as it is given."""
    if not sys.stdin.isatty():
        raise ValueError('--guided needs a terminal; use --answer to record answers from a script')
    found = request('GET', root + '/prisma/questions')
    total = sum(len(g['elements']) for g in found['groups'])
    print(f"{total} element{'' if total == 1 else 's'} only an author can answer. "
          'Each answer is saved when you give it; press Enter to skip one or q to stop.')
    name = _ask('Your name: ')
    role = _ask('Your role [author]: ') or 'author'
    if not name or name == 'q':
        print('Stopped. Nothing was recorded.')
        return
    person = {'name': name, 'role': role}
    elements = {q['element']: q for g in found['groups'] for q in g['elements']}
    unanswered = {key for key, q in elements.items() if q['status'] == 'missing' and not any(a['label'] == 'Author' for a in q['answers'])}
    steps: list[tuple[str, dict, str]] = []
    for shared in found['shared']:
        if set(shared['elements']) <= unanswered:
            steps.append(('question', shared, f"{shared['title']} (answers {', '.join(shared['elements'])})"))
            unanswered -= set(shared['elements'])
    for group in found['groups']:
        steps.extend(('element', q, f"{group['title']} · {q['element']} {q['title']}") for q in group['elements']
                     if q['element'] in unanswered)
    saved = skipped = failed = 0
    for index, (kind, step, heading) in enumerate(steps, 1):
        print(f'\n[{index}/{len(steps)}] {heading}')
        print('  ' + (step['question'] if kind == 'question' else step['requirement']))
        prefill = step.get('prefill') if kind == 'element' else None
        if prefill:
            print(f"  Canary record · {prefill['source']}:\n    " + prefill['text'].replace('\n', '\n    '))
        judgement = _choose(step['judgements'])
        if judgement == 'q':
            break
        if judgement is None:
            skipped += 1
            continue
        offered = prefill if judgement != 'not_used' else None
        hint = ' [Enter] keeps the Canary record' if offered else ''
        text = _ask(('  Why did it not apply?' if judgement == 'not_used' else '  Your answer:') + hint + ' ')
        if text.lower() == 'q':
            break
        answer: dict = {kind: step['id' if kind == 'question' else 'element'], 'judgement': judgement,
                        'text': text or (offered['text'] if offered else '')}
        if not text and offered:
            answer['evidence'] = offered['evidence']
        if not answer['text']:
            print('  No answer given; skipped.')
            skipped += 1
            continue
        result = _post(request, root, person, [answer])['results'][0]
        if result['status'] == 'saved':
            saved += 1
            print(f"  Saved as {LABELS[judgement]}.")
        else:
            failed += 1
            print(f"  Not saved: {result['error']}")
    reached = saved + skipped + failed
    print(f'\n{saved} saved · {skipped} skipped' + (f' · {failed} not saved' if failed else '')
          + f' · {len(steps) - reached} not reached.')
