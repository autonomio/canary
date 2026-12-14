"""Read the measurement, record its setup from a Values file, record a person's score of one number, or have the
scorer the setup names score the numbers, through the API."""
import hashlib
import json
import secrets
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

Request = Callable[..., dict]


def _person(args: Namespace) -> dict:
    if not args.by or not args.role:
        raise ValueError('Name the person recording it with --by and --role')
    return {'kind': 'person', 'name': args.by, 'role': args.role, 'identity': 'self_declared'}


def _post(request: Request, root: str, decision: dict, replaces: str | None = None,
          latest: str | None = None) -> dict:
    latest = latest or request('GET', root + '/review-decisions')['last_entry']
    return request('POST', root + '/review-decisions', json={'request_id': 'cli-' + secrets.token_hex(12),
                                                             'expected_last_entry': latest, 'interface': 'cli',
                                                             'decision': decision,
                                                             **({'replaces': replaces} if replaces else {})})


def _decision(subject: str, judgement: str, reason: str, evidence: list[str], person: dict, body: dict) -> dict:
    return {'subject': subject, 'subject_id': subject, 'judgement': judgement, 'status': 'accepted', 'reason': reason,
            'evidence': evidence, 'proposed_by': None, 'decided_by': person, 'checked_by': None, 'measurement': body}


def run(args: Namespace, request: Request) -> dict:
    """Read the measurement, or record its setup or one score."""
    root = '/api/runs/' + quote(args.key, safe='')
    found = request('GET', root + '/measurement')
    if args.setup:
        if args.seed is None:
            raise ValueError('Record the seed the sample is drawn with: --seed N')
        raw = Path(args.setup).read_bytes()
        values = json.loads(raw)
        edition = found['edition']
        if edition.get('number') is None:
            raise ValueError('The run has no contribution edition to measure')
        latest = (found.get('built') or {}).get('latest_edition')
        if latest is not None and latest > edition['number']:
            raise ValueError(f'The run is at edition {latest} but its envelopes are stored with edition '
                             f"{edition['number']}; rebuild them with canary bundle KEY --rebuild-envelopes first")
        body = {'edition_number': edition['number'], 'edition_sha256': edition['sha256'], 'seed': args.seed,
                'claim_ids': values.get('claim_ids'), 'verdicts': values.get('verdicts')}
        if args.builder_model:
            offered = found['offered_scorer']
            if not offered.get('research_model'):
                raise ValueError('The run records no research model, so a scorer cannot be named for it')
            body['scorer'] = {k: offered[k] for k in ('model', 'version', 'reasoning_effort', 'prompt_sha256',
                                                      'research_model')}
            body['scorer']['builder_model'] = args.builder_model
        digest = hashlib.sha256(raw).hexdigest()
        return _post(request, root, _decision(
            'measurement:setup', f"Measure edition {edition['number']} with seed {args.seed}",
            f'Values verdicts from {Path(args.setup).name}', [f'{Path(args.setup).name} sha256:{digest}'],
            _person(args), body), found.get('setup_entry'), found.get('last_entry'))
    if args.score:
        rows = {r['id']: r for r in found.get('rows', [])}
        if found.get('state') != 'started':
            raise ValueError('Record the measurement setup before scoring')
        if args.score not in rows:
            raise ValueError(f'{args.score} is not a row of this measurement')
        if not args.value or not args.scope or not args.number_role:
            raise ValueError('Score the number with --value, --number-role and --scope')
        row = rows[args.score]
        if (row['anchor'] is None) != (args.number_role == 'no_envelope_value' and args.scope == 'no_envelope_value'):
            raise ValueError(f'{args.score} has {"no" if row["anchor"] is None else "an"} envelope value; score its role '
                             'and scope as no_envelope_value exactly when it has none')
        body = {'edition_sha256': found['scored_edition']['sha256'], 'value': args.value, 'role': args.number_role,
                'scope': args.scope, 'invented': args.invented}
        evidence = args.evidence or [p['id'] for p in row['passages']] or ['The source papers']
        return _post(request, root, _decision(
            'measurement:' + args.score, f'value {args.value}, role {args.number_role}, scope {args.scope}'
            + (', invented' if args.invented else ''), args.reason or 'Scored against the source passages.',
            evidence, _person(args), body), row.get('score_entry'), found.get('last_entry'))
    if args.run_scorer:
        return request('POST', root + '/measurement/scoring', json={})
    return found
