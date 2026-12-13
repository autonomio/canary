"""Claim envelopes built when a run is sealed, carried by its edition 1 under Resolvent contribution protocol 1.4."""
import copy
import json
import os
from pathlib import Path
from typing import Any

Record = dict[str, Any]

NAME = 'claim-envelopes.json'
PROTOCOL = '1.4'
RESOLVENT_REVISION = '2a43775b0f15a422c87ed86a6f32cdc79d2ed845'
NOT_BUILT = ('Canary could not build claim envelopes when this run was sealed, so its claims are sent without them: '
             'method_metadata.claim_envelopes gives the reason. Rebuilding the envelopes adds them as a later edition.')


def build(workspace: Path) -> Record:
    """The run's envelope set built from the sealed bundle before any person's decision, or the failure that stopped
    it. A failure is recorded, never raised: sealing must not depend on the envelope builder."""
    from . import claim_envelopes, dashboard, methods
    from . import research_bundle as bundle_store
    try:
        manifest = bundle_store.read(workspace)
        view = dashboard.research_bundle(workspace)
        appendix = methods.for_bundle(workspace, manifest, None, view)
        ledger = methods.with_history(appendix, []).get('records') if appendix else None
        built = claim_envelopes.read(view, workspace, [], ledger, None, editions=[])
        built = {key: value for key, value in built.items() if key != 'edition'}
        return dict(built, edition={'number': 1})
    except Exception as error:
        return {'protocol': PROTOCOL, 'edition': {'number': 1},
                'failure': {'error': f'{type(error).__name__}: {str(error)[:600]}'}}


def attach(workspace: Path) -> None:
    """Write the envelope set beside a run sealed as finished and seal the run again, so the bundle's inventory pins
    the set's bytes and marks edition 1 as a protocol 1.4 contribution."""
    from . import compact_bundle
    from . import research_bundle as bundle_store
    workspace = Path(workspace).resolve()
    if compact_bundle.exists(workspace) or bundle_store.read(workspace)['state'] != 'finished':
        return
    found = build(workspace)
    temporary = workspace / (NAME + '.tmp')
    temporary.write_text(json.dumps(found, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(temporary, workspace / NAME)
    bundle_store.seal(workspace)


def contribution(result: Record, sealed: Record) -> Record:
    """Edition 1 under protocol 1.4: the 1.0 contribution `result` with every field it sends, numbered as edition 1,
    with each claim's envelope and the studies they name mapped onto the contribution's own IDs. When the envelopes
    were not built, or cannot be mapped, the claims go without them and the reason is listed."""
    from . import contribution_envelopes
    document = copy.deepcopy(result)
    document.update(schema_version=PROTOCOL, edition={'number': 1, 'replaces_sha256': None})
    reason = sealed.get('failure', {}).get('error')
    if reason is None:
        try:
            document, _ = contribution_envelopes.prepare(document, sealed)
        except (ValueError, KeyError, TypeError) as error:
            reason = 'The envelopes could not be mapped onto this contribution: ' + str(error)[:600]
    if not document.get('studies'):
        document.pop('studies', None)
    claims = document['claims']
    status = {'protocol': PROTOCOL, 'built_at': 'sealing', 'built': reason is None, 'claims': len(claims),
              'with_envelope': sum('envelope' in claim for claim in claims)}
    if reason is not None:
        status['reason'] = reason
        document['result']['limitations'] = [*document['result']['limitations'], NOT_BUILT]
    document['method_metadata'] = dict(document['method_metadata'], claim_envelopes=status,
                                       destination_contract_revision=RESOLVENT_REVISION)
    return document
