"""Claim envelopes carried in the bytes of each contribution edition under Resolvent contribution protocol 1.4: built
when a run is sealed for edition 1, again for each correction edition, and by an explicit rebuild."""
import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any

Record = dict[str, Any]

NAME = 'claim-envelopes.json'
PROTOCOL = '1.4'
RESOLVENT_REVISION = '2a43775b0f15a422c87ed86a6f32cdc79d2ed845'
NOT_BUILT = ('Canary could not build claim envelopes for this contribution edition, so the claims listed in '
             'method_metadata.claim_envelopes.not_sent go without them, each with the reason. Rebuilding the envelopes '
             'adds them as a later edition.')


def digest(value: Any) -> str:
    """Resolvent's digest of a record: the SHA-256 of its canonical JSON, with sorted keys, no whitespace and UTF-8."""
    text = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def protocol(document: Record) -> bool:
    """Whether a contribution edition is sent under protocol 1.4."""
    return document.get('schema_version') == PROTOCOL


def build(workspace: Path, entries: list[Record] | None = None, last_entry: str | None = None, *,
          store: Path | None = None, editions: list[Record] | None = None) -> Record:
    """A run's envelope set built from its finished bundle, the decisions in `entries` and the edition rows in
    `editions`, or the failure that stopped it. A failure is returned, never raised: neither sealing nor recording a
    decision may depend on the envelope builder."""
    from . import claim_envelopes, dashboard, methods
    from . import research_bundle as bundle_store
    entries = entries or []
    try:
        manifest = bundle_store.read(workspace)
        view = dashboard.research_bundle(workspace)
        appendix = methods.for_bundle(workspace, manifest, store, view)
        ledger = methods.with_history(appendix, entries).get('records') if appendix else None
        return claim_envelopes.read(view, workspace, entries, ledger, last_entry, store=store, editions=editions or [])
    except Exception as error:
        return {'protocol': PROTOCOL, 'failure': {'error': f'{type(error).__name__}: {str(error)[:600]}'}}


def attach(workspace: Path) -> None:
    """Write the envelope set beside a run sealed as finished and seal the run again, so the bundle's inventory pins
    the set's bytes and marks edition 1 as a protocol 1.4 contribution."""
    from . import compact_bundle, contribution_editions
    from . import research_bundle as bundle_store
    workspace = Path(workspace).resolve()
    if compact_bundle.exists(workspace) or bundle_store.read(workspace)['state'] != 'finished':
        return
    found = build(workspace)
    try:
        made_by = contribution_editions.builder()
    except Exception as error:
        made_by = {'kind': 'software', 'name': 'canary', 'version': None, 'builder_sha256': None,
                   'error': f'{type(error).__name__}: {str(error)[:200]}'}
    found = dict(found, edition={'number': 1}, builder=made_by)
    temporary = workspace / (NAME + '.tmp')
    temporary.write_text(json.dumps(found, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(temporary, workspace / NAME)
    bundle_store.seal(workspace)


def contribution(result: Record, sealed: Record) -> Record:
    """Edition 1 under protocol 1.4: the 1.0 contribution `result` with every field it sends, numbered as edition 1,
    carrying the envelopes built at sealing."""
    document = copy.deepcopy(result)
    document.update(schema_version=PROTOCOL, edition={'number': 1, 'replaces_sha256': None})
    document['method_metadata'] = dict(document['method_metadata'], destination_contract_revision=RESOLVENT_REVISION)
    made_by = sealed.get('builder') if isinstance(sealed.get('builder'), dict) else {}
    return embed(document, sealed, made_by, 'sealing')


def bare(document: Record) -> Record:
    """A 1.4 edition without its envelopes and studies, each claim at the uncertainty it had before worth grading."""
    document = copy.deepcopy(document)
    status = document['method_metadata'].pop('claim_envelopes', None) or {}
    graded = status.get('graded') or {}
    for claim in document['claims']:
        claim.pop('envelope', None)
        if claim['id'] in graded:
            claim['uncertainty'] = graded[claim['id']]
    document.pop('studies', None)
    document['result']['limitations'] = [line for line in document['result']['limitations'] if line != NOT_BUILT]
    return document


def embed(document: Record, found: Record, made_by: Record, built_at: str, *,
          kept: Record | None = None, touched: set[str] | None = None) -> Record:
    """`document`, a 1.4 edition, carrying the envelope set `found`, mapped onto the contribution's own IDs. When the
    set was not built or cannot be mapped, `kept`, the edition this one follows, gives its envelopes and studies to
    every claim outside `touched`; each claim left without one is listed with the reason."""
    previous = copy.deepcopy(document if kept is None else kept)
    document = bare(document)
    ungraded = {claim['id']: claim['uncertainty'] for claim in document['claims']}
    reason = (found.get('failure') or {}).get('error')
    if reason is not None:
        reason = 'The envelope builder failed: ' + reason
    else:
        from . import contribution_envelopes
        try:
            document, _ = contribution_envelopes.prepare(document, found)
        except (ValueError, KeyError, TypeError) as error:
            reason = 'The envelopes could not be mapped onto this contribution: ' + str(error)[:600]
    graded = {}
    if reason is None:
        graded = {claim['id']: ungraded[claim['id']] for claim in document['claims']
                  if claim['id'] in ungraded and claim['uncertainty'] != ungraded[claim['id']]}
    elif kept is not None:
        held = {claim['id']: claim for claim in previous['claims'] if 'envelope' in claim}
        earlier = (previous['method_metadata'].get('claim_envelopes') or {}).get('graded') or {}
        for claim in document['claims']:
            if claim['id'] in held and claim['id'] not in (touched or set()):
                claim['envelope'] = held[claim['id']]['envelope']
                claim['uncertainty'] = held[claim['id']]['uncertainty']
                if claim['id'] in earlier:
                    graded[claim['id']] = earlier[claim['id']]
        if any('envelope' in claim for claim in document['claims']) and previous.get('studies'):
            document['studies'] = previous['studies']
    if not document.get('studies'):
        document.pop('studies', None)
    claims = document['claims']
    status = {'protocol': PROTOCOL, 'built_at': built_at, 'built': reason is None,
              'builder': {k: made_by.get(k) for k in ('version', 'builder_sha256')},
              'claims': len(claims), 'with_envelope': sum('envelope' in claim for claim in claims)}
    if graded:
        status['graded'] = graded
    if reason is not None:
        status['reason'] = reason
        status['not_sent'] = [{'claim_id': claim['id'], 'reason': reason} for claim in claims if 'envelope' not in claim]
        document['result']['limitations'] = [*document['result']['limitations'], NOT_BUILT]
    document['method_metadata'] = dict(document['method_metadata'], claim_envelopes=status)
    return document


def status(document: Record) -> Record | None:
    """What a 1.4 edition says about the envelopes it carries, or None for an edition sent under an older protocol."""
    if not protocol(document):
        return None
    return document['method_metadata'].get('claim_envelopes')


def sealed(workspace: Path) -> Record | None:
    """The envelope set built when the run was sealed, checked against the SHA-256 the sealed inventory records for
    it, or None for a run sealed before the switch to protocol 1.4."""
    from . import compact_bundle
    from . import research_bundle as bundle_store
    workspace = Path(workspace).resolve()
    if compact_bundle.exists(workspace):
        expanded = compact_bundle.read(workspace, expanded=True)
        inventory = json.loads(next(a['content'] for a in expanded['result']['artifacts']
                                    if a['name'] == 'canary-bundle.json'))['artifacts']
    else:
        inventory = bundle_store.read(workspace)['artifacts']
    record = next((a for a in inventory if a['path'] == NAME), None)
    if record is None:
        return None
    return json.loads(bundle_store.verified_artifact(workspace, record).read_text(encoding='utf-8'))
