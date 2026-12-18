"""Check contributions with Resolvent's own validator from a checkout at the revision Canary pins."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from canary import export_parts, sealed_envelopes

VALIDATE = '''import json, sys
from pathlib import Path
from scripts import model
schema = model.checked_validator(model.read_data(Path('docs/schemas/submission.schema.json')))
for path in sys.argv[1:]:
    try:
        document = json.loads(Path(path).read_text(encoding='utf-8'))
        errors = sorted(schema.iter_errors(document), key=lambda e: str(list(e.path)))
        if errors:
            raise model.Invalid(f'{list(errors[0].path)}: {errors[0].message}')
        model.validate_submission(document, {}, {})
        print(json.dumps({'path': path, 'error': None}))
    except Exception as error:
        print(json.dumps({'path': path, 'error': f'{type(error).__name__}: {error}'}))
'''


class WrongRevision(ValueError):
    """The Resolvent checkout is not at the revision Canary pins."""


def revision(checkout: Path) -> str:
    """The commit a Resolvent checkout has checked out."""
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=checkout, text=True).strip()


def check(paths: list[Path], checkout: Path) -> dict[str, str | None]:
    """Resolvent's verdict on each contribution file in `paths`, by path: None when its submission schema and
    `validate_submission` admit it, otherwise the first refusal, a file that cannot be read or parsed included. Paths are
    read from the caller's directory, never the checkout's. Raises WrongRevision when `checkout` is not at
    `sealed_envelopes.RESOLVENT_REVISION`, and RuntimeError when the validator does not give a verdict for every file."""
    checkout = Path(checkout).resolve()
    found = revision(checkout)
    if found != sealed_envelopes.RESOLVENT_REVISION:
        raise WrongRevision(f'The Resolvent checkout is at {found}; Canary pins {sealed_envelopes.RESOLVENT_REVISION}.')
    if not paths:
        return {}
    given = {str(Path(path).resolve()): str(path) for path in paths}
    result = subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, ""); exec(sys.stdin.read())',
                             *given], input=VALIDATE, cwd=checkout, text=True, capture_output=True, check=False)
    if result.returncode != 0:
        raise RuntimeError('Resolvent\'s validator did not run: ' + (result.stderr.strip().splitlines() or ['no output'])[-1])
    verdicts = {}
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('path') in given:
            verdicts[given[row['path']]] = row.get('error')
    missing = [str(path) for path in paths if str(path) not in verdicts]
    if missing:
        raise RuntimeError(f'Resolvent\'s validator gave no verdict for {len(missing)} of {len(paths)} files.')
    return verdicts


def exported(client: httpx.Client, run: str) -> bytes:
    """A finished run's Resolvent export as the API behind `client` serves it, its numbered parts joined and checked
    when it is served in parts."""
    def get(**params: int) -> httpx.Response:
        response = client.get(f'/api/runs/{run}/exports/resolvent', params=params)
        response.raise_for_status()
        return response
    response = get()
    manifest = response.json()
    if manifest.get('format') != export_parts.MANIFEST_FORMAT:
        return response.content
    parts = [get(part=number).json() for number in range(1, manifest['part_count'] + 1)]
    return export_parts.assemble(manifest, parts)


def main() -> int:
    """Check the files and runs named on the command line; exit 1 when Resolvent refuses any."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resolvent', required=True, help='a Resolvent checkout at the revision Canary pins')
    parser.add_argument('files', nargs='*', type=Path, help='contribution files')
    parser.add_argument('--api', default='http://127.0.0.1:8789')
    parser.add_argument('--run', action='append', default=[], help='a finished run whose export to check')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        paths = list(args.files)
        with httpx.Client(base_url=args.api, timeout=120, trust_env=False) as client:
            for run in args.run:
                path = Path(folder) / f'{run}.json'
                path.write_bytes(exported(client, run))
                paths.append(path)
        try:
            verdicts = check(paths, Path(args.resolvent))
        except WrongRevision as error:
            parser.exit(2, f'{error}\n')
    for path, error in verdicts.items():
        print(f'{"refused" if error else "admitted"}  {path}' + (f'\n  {error}' if error else ''))
    return 1 if any(verdicts.values()) else 0


if __name__ == '__main__':
    sys.exit(main())
