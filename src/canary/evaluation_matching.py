"""Names a language model pairs for extraction scoring when the reference and Canary word an outcome or group differently."""
from collections.abc import Callable
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .research_spec import digest

PROMPT = (
    'You pair names for an evaluation of extracted trial results. Each request is one paper. For each reference record, '
    'decide whether one of Canary\'s results on the same paper reports the same outcome, and which of that result\'s groups '
    'are the reference\'s intervention and comparator. Wording, abbreviation and detail may differ; pair them only when '
    'they name the same outcome and the same two groups. A different measure of the same condition, a different time point '
    'stated in the name, or a subgroup is not the same outcome. Values are deliberately left out; do not infer them. If no '
    'result reports that outcome for those two groups, give null for every identifier. Give exactly one pairing for every '
    'reference record, with a one-sentence reason.\n\nRequest:\n')
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['pairings'], 'properties': {'pairings': {
    'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                               'required': ['reference_id', 'study_result_id', 'intervention_group_id', 'comparator_group_id', 'reason'],
                               'properties': {'reference_id': {'type': 'string'},
                                              'study_result_id': {'type': ['string', 'null']},
                                              'intervention_group_id': {'type': ['string', 'null']},
                                              'comparator_group_id': {'type': ['string', 'null']},
                                              'reason': {'type': 'string'}}}}}}
Runner = Callable[[str, dict, dict], dict]


def requests(unmatched: list[dict], results: list[dict]) -> list[dict]:
    """One request per paper Canary extracted results from, naming the reference records no result matched by name."""
    found = {}
    for row in unmatched:
        if row['reason'] not in ('outcome', 'arm'):
            continue
        request = found.setdefault(row['paper'], {'paper': row['paper'], 'reference': [], 'canary': [
            {'study_result_id': r['id'], 'outcome': r['outcome'], 'unit': r.get('unit'), 'time_point': r.get('time_point'),
             'groups': [{'group_id': g['group_id'], 'name': g['name']} for g in r['groups']]}
            for r in results if row['paper'] in r['papers']]})
        request['reference'].append({'reference_id': row['reference_id'], 'outcome': row['outcome'],
                                     'intervention': row['intervention'], 'comparator': row['comparator']})
    return [found[paper] for paper in sorted(found)]


def codex(prompt: str, schema: dict, matcher: dict) -> dict:
    """One isolated, read-only Codex session that returns the pairings as JSON matching the schema."""
    from .coverage_runtime import command_line
    executable = os.environ.get('CANARY_CODEX_EXECUTABLE') or shutil.which('codex')
    if not executable:
        raise ValueError('Codex is not installed, so names cannot be paired')
    with tempfile.TemporaryDirectory(prefix='canary-matching-') as folder:
        folder = Path(folder)
        shape, output = folder / 'schema.json', folder / 'output' / 'pairings.json'
        output.parent.mkdir()
        shape.write_text(json.dumps(schema), encoding='utf-8')
        command = command_line(executable, matcher['model'], matcher['effort'], folder, shape, output,
                               writable_output_directory=output.parent)
        finished = subprocess.run(command, input=prompt, text=True, cwd=folder, capture_output=True, timeout=1800)
        if finished.returncode or not output.is_file():
            raise ValueError(f'Name pairing failed: {(finished.stderr or finished.stdout).strip()[-500:]}')
        return json.loads(output.read_text(encoding='utf-8'))


def judge(pending: list[dict], matcher: dict, runner: Runner | None = None) -> dict:
    """Pairings for every reference record in the requests, each kept with the request that produced it."""
    runner = runner or codex
    pairings = []
    for request in pending:
        asked = {str(r['reference_id']): r['reference_id'] for r in request['reference']}
        answered = {}
        for pairing in runner(PROMPT + json.dumps(request, ensure_ascii=False, indent=1), SCHEMA, matcher).get('pairings', []):
            if isinstance(pairing, dict) and str(pairing.get('reference_id')) in asked:
                answered.setdefault(str(pairing['reference_id']), pairing)
        for key, reference_id in asked.items():
            pairing = answered.get(key) or {'study_result_id': None, 'intervention_group_id': None, 'comparator_group_id': None,
                                            'reason': 'The model returned no pairing for this record.'}
            pairings.append({name: pairing.get(name) for name in SCHEMA['properties']['pairings']['items']['required']}
                            | {'reference_id': reference_id, 'paper': request['paper']})
    return {'matcher': {'model': matcher['model'], 'effort': matcher['effort'], 'prompt_sha256': digest(PROMPT),
                        'schema_sha256': digest(SCHEMA), 'requests': len(pending)}, 'pairings': pairings}
