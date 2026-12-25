"""Retain a standalone Resolvent contribution; release its owned working files."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil

from . import bundle_encoding, contribution_privacy

NAME = 'resolvent.json'
CHECKSUM = '.resolvent.sha256'
INPUTS = 'evaluation-inputs.json'
INPUTS_CHECKSUM = '.evaluation-inputs.sha256'
ENVELOPES = 'claim-envelopes.json'
KEPT = ('analysis-imports.json', 'analysis-imports', ENVELOPES)
RESEARCH_OUTPUTS = ('investigation.json', 'research-response.json', 'research-saved-investigation.json', 'research-receipt.json')
LIMITATION = ('Only the research bundle, exact cited excerpts and source locators/hashes are retained. '
              'Full papers and complete extracted texts are temporary working data; '
              'their bytes cannot be reconstructed from this bundle alone.')


def exists(workspace):
    return (Path(workspace) / NAME).is_file()


def read(workspace, *, expanded=False):
    workspace = Path(workspace)
    body = (workspace / NAME).read_bytes()
    verify_checksum(workspace, hashlib.sha256(body).hexdigest())
    result = json.loads(body)
    metadata = result['method_metadata']
    if metadata.get('retention', {}).get('mode') != 'bundle_only':
        raise ValueError('Unsupported retained research bundle')
    bundle_encoding.header(result)
    return bundle_encoding.expand(result) if expanded else result


def sealed_manifest_text(workspace: Path) -> str | None:
    """The research bundle manifest as it was sealed before retention, as the retained contribution keeps it, or None
    when it keeps none. A changed or unsupported retained bundle raises ValueError."""
    expanded = read(workspace, expanded=True)
    return next((a['content'] for a in expanded['result']['artifacts'] if a['name'] == 'canary-bundle.json'), None)


def sealed_manifest(workspace: Path) -> dict | None:
    """The research bundle manifest as it was sealed before retention, with every artifact it inventoried, or None when
    the retained contribution carries none."""
    kept = sealed_manifest_text(workspace)
    return None if kept is None else json.loads(kept)


def verify_checksum(workspace, sha256):
    if sha256 != (workspace / CHECKSUM).read_text().strip():
        raise ValueError('Retained research bundle changed since completion')


def payload(contribution):
    contribution = bundle_encoding.expand(contribution)
    return json.loads(next(a['content'] for a in contribution['result']['artifacts']
                           if a['name'] == 'canary-research.json'))


def manifest(workspace):
    return _manifest(workspace, read(workspace))


def _manifest(workspace, result):
    from .bundle_connectors import compact, contribution
    from .research_bundle import typed_options
    from .research_spec import verify_recorded
    decoded = bundle_encoding.expand(result)
    value = json.loads(next(a['content'] for a in decoded['result']['artifacts']
                            if a['name'] == 'canary-bundle.json'))
    verify_recorded(value['specification'])
    profile = decoded['method_metadata'].get('canary_view', {}).get('profile') or {}
    research = profile.get('roles', {}).get('research', {})
    outputs = [a for a in value['artifacts'] if a['path'] in RESEARCH_OUTPUTS] if research.get('research_output_note') else []
    envelopes = [a for a in value['artifacts'] if a['path'] == ENVELOPES and (Path(workspace) / ENVELOPES).is_file()]
    value['artifacts'] = [{'path': NAME, 'bytes': (Path(workspace) / NAME).stat().st_size,
                          'sha256': (Path(workspace) / CHECKSUM).read_text().strip()}, *outputs, *envelopes]
    value['retention'] = result['method_metadata']['retention']
    value['limitations'] = list(dict.fromkeys([*value['limitations'], LIMITATION]))
    encoding = bundle_encoding.header(result)
    if encoding is not None:
        value['encoding'] = {'format': encoding['format'], 'version': encoding['version'],
                             'stored_bytes': (Path(workspace) / NAME).stat().st_size,
                             'expanded_bytes': bundle_encoding.serialized_size(decoded)}
    # Report the delivery size and part count after any repacking of the saved layout.
    portable = contribution_privacy.portable(decoded)
    delivery = compact(result if portable is decoded else portable, portable)
    value['contribution'] = contribution(
        delivery, size=value['artifacts'][0]['bytes'] if delivery is result else None)
    try:
        contribution_privacy.check(portable)
    except ValueError as error:
        value['contribution']['delivery_error'] = str(error)
    return typed_options(value)


def projection(workspace):
    from .coverage_export import render_markdown
    from .coverage_protocol import published_question_plan
    contribution = read(workspace, expanded=True)
    saved = contribution['method_metadata']['canary_view']
    raw = payload(contribution)
    graph, run = saved['answer'], saved['run']
    if isinstance(graph.get('syntheses'), list):
        from .analysis_import import attach
        attach(workspace, graph)
    report = render_markdown(graph)
    return dict(saved, kind='question', query_net=published_question_plan(raw.get('question_plan', {})),
        coverage=graph.get('coverage', {}),
        paper_selection={'selection': raw.get('selection', {}), 'reviewed_papers': raw.get('reviewed_papers', [])},
        access={'accepted': [], 'excluded': [], 'scope_note': LIMITATION},
        seed=contribution['scope'], stopped=run.get('status'), model=run.get('model'),
        unanswered=graph.get('unanswered', []),
        synthesis_md=report + '\n' + LIMITATION + '\n' if report else None, synthesis_truncated=False,
        papers=[r['paper'] for r in graph.get('references', []) if isinstance(r.get('paper'), dict)],
        papers_total=run.get('discovered'), papers_truncated=False,
        iterations=[], assessments=[], decisions=[], retention=contribution['method_metadata']['retention'])


def record(workspace):
    return read(workspace)['method_metadata']['canary_record']


def evaluation_input(workspace, part):
    """One evaluation input this run kept when its working files were released, or None when it kept none. Runs
    retained before the inputs had their own file kept them inside resolvent.json."""
    workspace = Path(workspace)
    if (workspace / INPUTS).is_file():
        body = (workspace / INPUTS).read_bytes()
        if hashlib.sha256(body).hexdigest() != (workspace / INPUTS_CHECKSUM).read_text().strip():
            raise ValueError('Retained evaluation inputs changed since completion')
        return json.loads(body).get(part)
    return (read(workspace)['method_metadata'].get('evaluation_inputs') or {}).get(part)


def _durable(path: Path, body: bytes) -> Path:
    import os
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('wb') as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    return temporary


def retain(workspace):
    """Called only for a newly reserved API worker, after its final inventory seal.

    Commit and verify the complete output before removing any working file.
    Historical directories and the native CLI's account/session store are untouched.
    """
    from . import review_history
    workspace = Path(workspace)
    with review_history.locked(workspace):
        return _retain(workspace)


def _sealed_inventory(workspace):
    path = workspace / 'bundle.json'
    if not path.is_file():
        return None
    sealed = json.loads(path.read_text(encoding='utf-8'))
    return sealed.get('artifacts') if sealed.get('state') == 'finished' else None


def _retain(workspace):
    from . import bundle_connectors, dashboard, evaluation_results, methods, research_bundle, review_history, runs
    if exists(workspace):
        retained = manifest(workspace)
        if (workspace / '.run-reservation').is_file():
            checksum = (workspace / CHECKSUM).read_text().strip()
            appendix = None
            if (workspace / 'run.json').exists() and not review_history.has_methods(workspace):
                run = json.loads((workspace / 'run.json').read_text())
                view = dashboard.question_research_bundle(workspace, run)
                appendix = methods.report(view, workspace, _sealed_inventory(workspace))
            review_history.bind(workspace, retained['id'], checksum, appendix)
            _release(workspace, retained)
        return retained
    run_path = workspace / 'run.json'
    if run_path.is_file() and json.loads(run_path.read_text()).get('verification_failure'):
        raise ValueError('Verification stopped; working sources must remain available')
    if not (workspace / '.run-reservation').is_file():
        raise ValueError('Only a newly reserved research workspace can be released')
    contribution = bundle_connectors.resolvent(workspace)
    pending = contribution['method_metadata'].get('verification', {}).get('pending_correction', {})
    if pending.get('round_limit'):
        raise ValueError('Corrections remain pending; frozen sources must remain available')
    inventory = _sealed_inventory(workspace)
    parsed = runs.parse_bundle(workspace)
    parsed.pop('bundle', None)
    summary = dashboard.research_summary({'bundle': str(workspace)})
    kept = (json.dumps(evaluation_results.inputs(workspace), ensure_ascii=False) + '\n').encode()
    run = json.loads((workspace / 'run.json').read_text())
    view = dashboard.question_research_bundle(workspace, run)
    appendix = methods.report(view, workspace, inventory)
    # Copy only the references whose local paths are removed from the saved view.
    saved = {key: view.get(key) for key in
             ('answer', 'run', 'peer_review', 'profile', 'usage', 'source_efficiency', 'startup_error')}
    if 'references' in saved['answer']:
        references = copy.deepcopy(saved['answer']['references'])
        for reference in references:
            reference.get('paper', {}).get('extra', {}).pop('local_file', None)
            for alias in reference.get('paper', {}).get('extra', {}).get('source_aliases', []):
                alias.pop('local_file', None)
            reference['source_retention'] = 'excerpts_only'
        saved['answer'] = dict(saved['answer'], references=references)
    del view
    retention = {'mode': 'bundle_only', 'source_bytes_retained': False,
                 'verbatim_retained': True, 'limitation': LIMITATION}
    contribution['method_metadata'].update(retention=retention, canary_view=saved,
        canary_record=dict(parsed, log_files=[], retention=retention, research_summary=summary))
    contribution['result']['limitations'] = [line for line in contribution['result']['limitations']
        if not line.startswith('Preserve the accompanying neutral bundle archive')]
    contribution['result']['limitations'].append(LIMITATION)
    contribution = bundle_encoding.encode(contribution)
    temporary = workspace / (NAME + '.tmp')
    digest = hashlib.sha256()
    # An ASCII wire representation prevents an occasional supplementary character
    # from widening the whole JSON input during a later read of a large file.
    ascii_wire = bundle_encoding.prefer_multipart(contribution)
    with temporary.open('wb') as stream:
        for chunk in bundle_encoding.json_bytes(contribution, ensure_ascii=ascii_wire):
            stream.write(chunk)
            digest.update(chunk)
        stream.write(b'\n')
        digest.update(b'\n')
        stream.flush()
        import os
        os.fsync(stream.fileno())
    del saved
    checksum = digest.hexdigest()
    (workspace / INPUTS_CHECKSUM).write_text(hashlib.sha256(kept).hexdigest() + '\n')
    _durable(workspace / INPUTS, kept).replace(workspace / INPUTS)
    (workspace / CHECKSUM).write_text(checksum + '\n')
    temporary.replace(workspace / NAME)
    try:
        # Check the committed bytes against the exact data used to build the manifest.
        verify_checksum(workspace, research_bundle.file_hash(workspace / NAME))
        retained = _manifest(workspace, contribution)
        review_history.bind(workspace, retained['id'], checksum, appendix)
    except Exception:
        # Leave the working bundle available for inspection and a corrected retry.
        for name in (NAME, CHECKSUM, INPUTS, INPUTS_CHECKSUM):
            (workspace / name).unlink(missing_ok=True)
        raise
    _release(workspace, retained)
    return retained


def _release(workspace, retained):
    from . import review_history
    kept = {a['path'] for a in retained['artifacts']}
    kept.update((CHECKSUM, INPUTS, INPUTS_CHECKSUM, '.run-reservation', *KEPT, *review_history.DATABASE_FILES))
    for path in workspace.iterdir():
        if path.name in kept:
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    (workspace / '.run-reservation').unlink()
