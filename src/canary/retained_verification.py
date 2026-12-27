"""Apply current study-accounting scope to a sealed, previously unadmitted export."""
from __future__ import annotations

import hashlib
import json
import sys

from . import audit_validation, bundle_connectors, bundle_encoding, corrections, revision_artifacts


def replay_study_accounting(original_bytes):
    """Derive a separate contribution from the exact archive, without a new scientific verdict."""
    original = bundle_encoding.expand(json.loads(original_bytes))
    metadata = original['method_metadata']
    receipt = metadata['verification']
    if (metadata.get('producer') != 'canary' or metadata.get('connector_version') != 5
            or 'version' in receipt or not receipt.get('study_accounting_issues')
            or receipt.get('study_accounting_scoped') or not original.get('claims')):
        raise ValueError('Replay requires a retained export held for legacy study accounting')
    artifacts = original['result']['artifacts']
    if sorted(row['name'] for row in artifacts) != ['canary-bundle.json', 'canary-research.json']:
        raise ValueError('Replay requires the original native artifacts')
    saved = {row['name']: json.loads(row['content']) for row in artifacts}
    bundle, payload = saved['canary-bundle.json'], saved['canary-research.json']
    verification = payload['verification']
    audit = payload['independent_audit']
    history = payload['claim_revisions']
    if (bundle['state'] != 'finished' or bundle['id'] != metadata['bundle_id']
            or original['id'] != 'RUN-' + bundle['id'].removeprefix('RB-')
            or audit != metadata['independent_audit']
            or receipt != {key: value for key, value in verification.items() if key not in ('version', 'audit_basis')}
            or revision_artifacts.inventory(history) != payload['history_manifest']):
        raise ValueError('Replay input differs from its retained audit or bundle binding')
    corrections.verify_final(payload)
    basis = verification['audit_basis']
    if audit_validation.snapshot(basis, audit=audit) != audit.get('snapshot_sha256'):
        raise ValueError('Retained audit basis differs from its recorded snapshot')
    # The replay marker is kept outside the hash-bound scientific fields. The verifier
    # reconstructs the legacy scopes from those same fields whenever it checks the projection.
    subject = {**payload, **{key: value for key, value in basis.items() if value is not None},
               'replay_study_accounting': True}
    scopes = list(corrections.study_accounting_scopes(subject, audit))
    if ([message for message, _ in scopes] != receipt['study_accounting_issues']
            or any(scope is None for _, scope in scopes)):
        raise ValueError('Cannot resolve a recorded study-accounting scope from the archive')
    withheld = {row['claim']['id']: row for row in payload['withheld_claims']}
    final = corrections.finalize(
        subject, audit, history,
        withdrawn=[row for row in withheld.values() if row['status'] == 'withdrawn'],
        failure=verification.get('failure'), stopped=verification.get('stopped'),
        premise_audits=verification.get('premise_audits', []), pending=verification.get('pending_correction'),
        final_round_rule=verification.get('final_round_rule'))
    if 'pending_correction' in verification:
        final['verification']['pending_correction'] = verification['pending_correction']
    prior_claims = {row['id']: row for row in payload['claims']}
    prior_evidence = {row['id']: row for row in payload['evidence']}
    if (any(prior_claims.get(row['id']) != row or row['id'] in withheld for row in final['claims'])
            or any(row['id'] not in prior_evidence for row in final['evidence'])):
        raise ValueError('Replay would introduce a new or changed candidate')
    final['withheld_claims'] = [withheld.get(row['claim']['id'], row) for row in final['withheld_claims']]
    sources = {row['id']: row for row in original['sources']}
    passages = metadata['id_map']['passages']

    def retained_passage(reference, passage):
        source = sources.get(passages.get(passage['id']))
        if source is None or source['excerpt'] != passage['text']:
            return False
        locator = json.loads(source['locator'])
        return all(locator[key] == expected for key, expected in {
            'bundle_id': bundle['id'], 'reference_id': reference['id'],
            'text_file': reference['text_file'], 'start': passage['start'], 'end': passage['end'],
            'page': passage.get('page'), 'original_file': reference['file'],
            'original_sha256': reference['body_sha256'],
        }.items())

    candidate = bundle_connectors._resolvent_projection(bundle, final, retained_passage)
    candidate['method_metadata']['retained_verification'] = {
        'version': 1, 'original_export_sha256': hashlib.sha256(original_bytes).hexdigest(),
    }
    if 'retention' in metadata:
        candidate['method_metadata']['retention'] = metadata['retention']
        candidate['result']['limitations'] = [
            line for line in candidate['result']['limitations']
            if not line.startswith('Preserve the accompanying neutral bundle archive')
        ]
        candidate['result']['limitations'].append(metadata['retention']['limitation'])
    return bundle_encoding.encode(candidate)


def main():
    expected = sys.argv[1]
    original = sys.stdin.buffer.read()
    try:
        if hashlib.sha256(original).hexdigest() != expected:
            raise ValueError('Retained export digest differs')
        candidate = replay_study_accounting(original)
    except (ValueError, KeyError, TypeError):
        sys.exit(3)
    sys.stdout.buffer.write((bundle_encoding.dumps(candidate) + '\n').encode('utf-8'))


if __name__ == '__main__':
    main()
