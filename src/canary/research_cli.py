"""Read a user declaration; all compilation, artifacts and execution belong to the API."""
import json
from pathlib import Path
import sys

import httpx

from .api_client import endpoint


def run(args, port):
    try:
        source = Path(args.declaration).read_text(encoding='utf-8')
        path = '/api/runs/compile' if args.dry_run else '/api/runs'
        with httpx.Client(base_url=endpoint(port), timeout=30, trust_env=False) as client:
            response = client.post(path, json={'yaml': source})
        data = response.json()
        if response.is_error:
            print(data.get('error', f'HTTP {response.status_code}'), file=sys.stderr)
            return 1
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    except (OSError, UnicodeError) as error:
        print(f'Cannot read research declaration: {error}', file=sys.stderr)
    except httpx.HTTPError:
        print(f'Cannot reach the API. Start it with: canary runs serve --port {port}', file=sys.stderr)
    except ValueError:
        print('The API returned an invalid response.', file=sys.stderr)
    return 1


def fetch_bundle(args, port):
    from urllib.parse import quote
    if getattr(args, 'rebuild_envelopes', False):
        if args.connector or args.round is not None or args.phase is not None or args.part is not None or \
                getattr(args, 'editions', False) or getattr(args, 'edition', None) is not None or args.envelopes:
            print('--rebuild-envelopes takes no other bundle option', file=sys.stderr)
            return 1
        try:
            with httpx.Client(base_url=endpoint(port), timeout=120, trust_env=False) as client:
                response = client.post('/api/runs/' + quote(args.key, safe='') + '/claim-envelopes/rebuild', json={})
            if response.is_error:
                print(response.json().get('error', f'HTTP {response.status_code}'), file=sys.stderr)
                return 1
            found = response.json()
            rebuild, edition = found['rebuild'], found['edition']
            reasons = ': ' + ', '.join(rebuild['reasons']) if rebuild['reasons'] else ''
            print(f"{rebuild['outcome'].replace('_', ' ')}{reasons}; contribution edition {edition['number']}, "
                  f"envelopes {edition['envelopes_sha256']}")
            return 0
        except (httpx.HTTPError, ValueError, KeyError):
            print('Cannot rebuild the claim envelopes through the API.', file=sys.stderr)
            return 1
    if getattr(args, 'envelopes', False):
        if args.connector or args.round is not None or args.phase is not None or args.part is not None or \
                getattr(args, 'editions', False) or getattr(args, 'edition', None) is not None:
            print('--envelopes takes no other bundle option', file=sys.stderr)
            return 1
        try:
            with httpx.Client(base_url=endpoint(port), timeout=60, trust_env=False) as client:
                response = client.get('/api/runs/' + quote(args.key, safe='') + '/claim-envelopes')
            if response.is_error:
                print(response.json().get('error', f'HTTP {response.status_code}'), file=sys.stderr)
                return 1
            print(json.dumps(response.json(), ensure_ascii=False, indent=2))
            return 0
        except (httpx.HTTPError, ValueError):
            print('Cannot read the claim envelopes from the API.', file=sys.stderr)
            return 1
    if getattr(args, 'editions', False) or getattr(args, 'edition', None) is not None:
        if args.connector or args.round is not None or args.phase is not None or args.part is not None or \
                (args.editions and args.edition is not None):
            print('--editions and --edition N take no other bundle option', file=sys.stderr)
            return 1
        suffix = '/contribution-editions' + ('' if args.edition is None else f'/{args.edition}')
        try:
            with httpx.Client(base_url=endpoint(port), timeout=30, trust_env=False) as client:
                response = client.get('/api/runs/' + quote(args.key, safe='') + suffix)
            if response.is_error:
                print(response.json().get('error', f'HTTP {response.status_code}'), file=sys.stderr)
                return 1
            if args.edition is None:
                print(json.dumps(response.json(), ensure_ascii=False, indent=2))
            else:
                stream = getattr(sys.stdout, 'buffer', None)
                if stream is None:
                    sys.stdout.write(response.content.decode('utf-8'))
                else:
                    stream.write(response.content)
            return 0
        except (httpx.HTTPError, ValueError):
            print('Cannot read the contribution editions from the API.', file=sys.stderr)
            return 1
    suffix = '/exports/' + args.connector if args.connector else '/bundle'
    if args.round is not None or args.phase is not None:
        if args.round is None or args.round < 0 or args.phase is None or args.connector:
            print('Revision reads require --round N --phase research|audit|correction and no connector', file=sys.stderr)
            return 1
        suffix = f'/revisions/{args.round}/{args.phase}'
    if not args.connector and args.representation != 'compact':
        print('--representation requires --connector', file=sys.stderr)
        return 1
    if args.part is not None and not args.connector:
        print('--part requires --connector', file=sys.stderr)
        return 1
    params = {'representation': args.representation} if args.connector else {}
    if args.part is not None:
        params['part'] = args.part
    try:
        with httpx.Client(base_url=endpoint(port), timeout=30, trust_env=False) as client:
            response = client.get('/api/runs/' + quote(args.key, safe='') + suffix, params=params)
        value = response.json()
        if response.is_error:
            print(value.get('error', f'HTTP {response.status_code}'), file=sys.stderr)
            return 1
        if args.connector:
            body = response.content + b'\n'
            stream = getattr(sys.stdout, 'buffer', None)
            if stream is None:
                sys.stdout.write(body.decode('utf-8'))
            else:
                stream.write(body)
        else:
            print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (httpx.HTTPError, ValueError):
        print('Cannot read the research bundle from the API.', file=sys.stderr)
        return 1
