"""Consumer adapters over saved bundles. No research or destination mutation."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import lru_cache
from mmap import ACCESS_READ, mmap
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import urlparse
from weakref import WeakValueDictionary

from . import (bundle_encoding, compact_bundle, contribution_privacy, export_parts, research_bundle, review_history,
               sealed_envelopes)
from .claim_freshness import unknown as unknown_freshness
from .claim_uncertainty import review as uncertainty_review
from .source_adapters import record_metadata

# The receiving contract: its validator refuses a contribution file above MAX_FILE_BYTES (10 MiB),
# and its research-state reader decodes canary.references version 1.
RESOLVENT_REVISION = '4993e7210429014cf217b0414e260156c95c8263'
CONTRIBUTION_LIMIT_BYTES = 10 * 1024 * 1024
UNCERTAINTY_POLICY = ('Resolvent candidate uncertainty is at least medium because this adapter does not '
                      'establish independent evidence. Original Canary uncertainty remains in claim_metadata.')


class ContributionTooLarge(ValueError):
    """A compact contribution above the destination file limit; nothing is exported."""

    def __init__(self, size):
        self.size, self.limit = size, CONTRIBUTION_LIMIT_BYTES
        super().__init__(f'The Resolvent contribution would be {size:,} bytes; Resolvent refuses files above '
                         f'{self.limit:,} bytes. Nothing was exported; the retained bundle keeps the research.')


class InvalidExportPart(ValueError):
    """A part was requested outside the numbered compact export."""


def contribution(value, *, size=None):
    """Describe the exact compact file and any verified parts available for it."""
    if size is None:
        size = bundle_encoding.serialized_size(value) + 1
    limit = CONTRIBUTION_LIMIT_BYTES
    info = {'bytes': size, 'limit_bytes': limit, 'within_limit': size <= limit}
    receipt = value['method_metadata'].get('verification', {})
    # Verified results with study-accounting issues omit the admission receipt version.
    if size > limit and (receipt.get('version') == 1 or receipt.get('study_accounting_issues')):
        info['part_count'] = export_parts.count(size, limit)
    return info


def compact(value, expanded=None):
    """The compact contribution: encoded as recorded, or packed again from `expanded`.

    A contribution recorded before its bundle manifest was compressed is packed again only
    when it is over the limit; its native records stay as recorded.
    """
    encoding = bundle_encoding.header(value)
    if encoding is None:
        return bundle_encoding.encode(value)
    expanded = bundle_encoding.expand(value) if expanded is None else expanded  # Only a reconstructible one.
    if 'compressed' in encoding or contribution(value)['within_limit']:
        return value
    return bundle_encoding.encode(expanded)


def _verified_export_artifact(workspace, record):
    if record['path'] == 'payload.json' and not (workspace / 'payload.json').is_file():
        raise ValueError('Recorded research payload is missing: payload.json')
    return research_bundle.verified_artifact(workspace, record)


def resolvent(workspace, *, verified_artifacts=None):
    workspace = Path(workspace)
    if compact_bundle.exists(workspace):
        return compact_bundle.read(workspace)
    bundle = research_bundle.read(workspace)
    if bundle['state'] != 'finished':
        raise ValueError('Resolvent export requires a finished versioned bundle')
    inventory = {a['path']: a for a in bundle['artifacts']}

    def checked_artifact(name):
        record = inventory[name]
        path = _verified_export_artifact(workspace, record)
        if verified_artifacts is not None:
            verified_artifacts[name] = record
        return path

    payload_path = workspace / 'payload.json'
    if 'payload.json' in inventory:
        payload = json.loads(checked_artifact('payload.json').read_text(encoding='utf-8'))
    elif payload_path.exists():
        raise ValueError('Research payload is not included in the sealed inventory')
    else:
        payload = {}
    run = json.loads((workspace/'run.json').read_text()) if (workspace/'run.json').is_file() else {}
    if (run.get('verification_version') and not payload.get('verification', {}).get('version')
            and (payload.get('claims') or payload.get('executive_summary'))):
        raise ValueError('This run has not produced a verified final claim projection; working sources remain available')
    @lru_cache(maxsize=8)
    def source_text(name):
        return checked_artifact(name).read_text(encoding='utf-8')

    def check_passage(reference, passage):
        text = source_text(reference['text_file'])
        start, end = passage.get('start'), passage.get('end')
        return (type(start) is int and type(end) is int and 0 <= start < end <= len(text)
                and text[start:end] == passage['text'])

    result = _resolvent_projection(bundle, payload, check_passage)
    if sealed_envelopes.NAME in inventory:
        sealed = json.loads(checked_artifact(sealed_envelopes.NAME).read_text(encoding='utf-8'))
        result = sealed_envelopes.contribution(result, sealed)
    return result


def _resolvent_projection(bundle, payload, check_passage):
    verified = payload.get('verification', {}).get('version') == 1
    if verified:
        from .corrections import verify_final
        verify_final(payload)
    refs = {r['id']: r for r in payload.get('references', [])}
    claims, evidence, sources, source_map, evidence_map = [], [], [], {}, {}
    source_metadata = {}
    paper_metadata = {identifier: ref["paper_metadata"] for identifier, ref in refs.items()
                      if ref.get("paper_metadata") is not None}
    originals = {a['path']: a['sha256'] for a in bundle['artifacts']}
    id_map = {'claims': {}, 'evidence': {}, 'passages': {}}
    for index, item in enumerate(payload.get('evidence', []), 1):
        identifier = item['id']
        if identifier in evidence_map:
            raise ValueError('Duplicate evidence ID in bundle')
        local_id, links = 'e' + str(index), []
        for passage in item.get('verbatims', []):
            pid, text = passage['id'], passage.get('text')
            reference = refs.get(passage.get('reference_id'))
            if not text or not reference:
                raise ValueError('Evidence has no reconstructible source passage: ' + identifier)
            start, end = passage.get('start'), passage.get('end')
            if not check_passage(reference, passage):
                raise ValueError('Verbatim slice mismatch: ' + pid)
            if (reference.get('body_sha256') != originals.get(reference.get('file')) or
                    reference.get('text_sha256') != originals.get(reference.get('text_file'))):
                raise ValueError('Source hash mismatch: ' + reference['id'])
            if pid in source_map:
                existing = sources[int(source_map[pid][1:]) - 1]
                prior = json.loads(existing['locator'])
                if existing['excerpt'] != text or prior['reference_id'] != reference['id'] or prior['start'] != start or prior['end'] != end:
                    raise ValueError('Conflicting canonical passage ID: ' + pid)
            if pid not in source_map:
                sid = 's' + str(len(sources) + 1)
                source_map[pid] = sid
                id_map['passages'][pid] = sid
                locator = {'bundle_id': bundle['id'], 'reference_id': reference['id'],
                    'text_file': reference.get('text_file'), 'start': passage.get('start'), 'end': passage.get('end'),
                    'page': passage.get('page'), 'original_file': reference.get('file'),
                    'original_sha256': originals.get(reference.get('file')), 'text_sha256': originals.get(reference.get('text_file'))}
                if reference['id'] in paper_metadata:
                    locator['paper_metadata_id'] = reference['id']
                metadata = record_metadata(reference)
                if metadata:
                    source_metadata[sid] = metadata
                    locator.update(metadata)
                sources.append({'id': sid, 'kind': 'web' if reference.get('adapter') in ('clinicaltrials', 'legaldatahunter', 'osf') else 'publication',
                    'title': reference.get('title') or reference['id'],
                    'uri': reference.get('record_url') or reference.get('url') or reference.get('doi'),
                    'date': (reference['source_metadata'].get('record_date') if isinstance(reference.get('source_metadata'), dict) else None)
                            or paper_metadata.get(reference['id'], {}).get('attributes', {}).get('publication_date')
                            or (str(reference['year']) if reference.get('year') else None),
                    'locator': json.dumps(locator, sort_keys=True), 'excerpt': text, 'access': 'inspected'})
            links.append(source_map[pid])
        if not links:
            raise ValueError('Evidence lacks verbatim: ' + identifier)
        evidence_map[identifier] = local_id
        id_map['evidence'][identifier] = local_id
        evidence.append({'id': local_id, 'kind': 'external', 'summary': item.get('interpretation') or identifier,
            'source_ids': list(dict.fromkeys(links)), 'independent': False,
            'limitations': ['Source independence is not established by this adapter.',
                           'Recorded evidence relation: ' + item.get('relation', 'unknown')], 'premise_claim_ids': []})
    audit_checks = {}
    audit = payload.get('independent_audit')
    checks = audit.get('claim_checks') if isinstance(audit, dict) else None
    for check in checks if isinstance(checks, list) else []:
        if isinstance(check, dict) and isinstance(check.get('claim_id'), str):
            audit_checks.setdefault(check['claim_id'], []).append(check)
    withheld_evidence = {e['id'] for e in payload.get('withheld_evidence', [])}
    def reviewed_uncertainty(claim):
        checks = audit_checks.get(claim['id'], [])
        check = checks[0] if len(checks) == 1 else {}
        # Evidence withheld with other claims remains this run's audited basis for the recommendation.
        reviewed = uncertainty_review(check, state=bundle['specification']['resolved'].get('research_state'),
                                      evidence_ids=evidence_map.keys() | withheld_evidence)
        if len(checks) > 1:
            reviewed['reason'] = 'Multiple recorded audit checks share this claim ID; no single uncertainty recommendation can be assigned.'
            reviewed['limitations'].append('Duplicate audit checks; inspect all rows in independent_audit before destination review.')
        if withheld_evidence & set(reviewed.get('evidence_ids', [])):
            reviewed['limitations'].append('Recommendation also cites evidence withheld from active output; see method_metadata.withheld_evidence.')
        return dict(reviewed, evidence_ids=[evidence_map[e] for e in reviewed.get('evidence_ids', []) if e in evidence_map],
                    original_evidence_ids=reviewed.get('evidence_ids', []), disposition='requires_destination_review')
    uncertainty = {'low': 'medium', 'moderate': 'medium', 'high': 'high'}
    for index, item in enumerate(payload.get('claims', []), 1):
        identifier = item['id']
        if identifier in id_map['claims']:
            raise ValueError('Duplicate claim ID in bundle')
        if not isinstance(item.get('text'), str) or not item['text'].strip():
            raise ValueError('Claim has no statement: ' + identifier)
        links = item.get('evidence_ids', [])
        if not links or any(x not in evidence_map for x in links):
            raise ValueError('Claim lacks resolvable evidence: ' + identifier)
        level = (item.get('uncertainty') or {}).get('class')
        if level not in uncertainty:
            raise ValueError('Claim lacks recorded uncertainty: ' + identifier)
        local_id = 'c' + str(index)
        id_map['claims'][identifier] = local_id
        claims.append({'id': local_id, 'class': 'derived_inference', 'statement': item['text'],
                       'uncertainty': uncertainty[level], 'evidence_ids': [evidence_map[x] for x in links]})
    summary = '\n\n'.join(x['text'] for x in payload.get('executive_summary', []) if x.get('text'))
    scope = bundle['specification']['resolved']['question']
    limitations = list(dict.fromkeys([*bundle['limitations'], *payload.get('caveats', []),
        'Candidate claim classes require Resolvent admission; this adapter assigns derived_inference without promoting canonical claims.',
        'Freshness, gaps, residue, evidence relations and audit scope are retained in the full research artifact and metadata.',
        'Preserve the accompanying neutral bundle archive for original materials; public source URLs alone do not preserve its bytes.']))
    limitations.append(UNCERTAINTY_POLICY)
    # A supplementary character widens the entire nested JSON string. Preserve the decoded
    # artifact using escapes when it is already large enough for multipart delivery.
    ascii_research = verified and any(
        item['path'] == 'payload.json' and item['bytes'] > bundle_encoding.REFERENCE_PACKING_LIMIT
        for item in bundle['artifacts'])
    result = {'schema_version': '1.0', 'id': 'RUN-' + bundle['id'].removeprefix('RB-'),
        'input_method': 'source_material', 'created_at': bundle['created_at'], 'researcher': 'Canary',
        'title': scope[:200], 'scope': scope, 'origin': {'mode': 'retrospective', 'coverage': 'partial',
            'limitations': ['A selected research corpus is not exhaustive world knowledge; the independent audit defines checked scope.']},
        'parent_run_id': None, 'brief': None,
        'result': {'summary': summary or 'Saved Canary research bundle; inspect findings and recorded completion limits.',
            'acceptance_outcomes': [], 'limitations': limitations,
            'artifacts': [{'name': 'canary-bundle.json', 'content': json.dumps(bundle, ensure_ascii=False)},
                          {'name': 'canary-research.json', 'content': json.dumps(payload, ensure_ascii=ascii_research)}]},
        'sources': sources, 'evidence': evidence, 'claims': claims, 'connectors': [], 'questions': [],
        'handoff': {'summary': 'Normalize this source contribution through Resolvent admission. Preserve provenance and retained residue. '
                    'Explicitly accept, override or defer each assessed claim_metadata.uncertainty_review with a reason; '
                    'for a matched existing claim, use recorded reassessment. A recommendation is not an applied change.'
                    + (' Source kinds and provider metadata are retained in source locators and method_metadata.source_metadata. '
                       'Distinguish posted clinical results from registry plans; OSF study plans do not establish findings; '
                       'patent disclosures are not independent empirical validation; legal texts state what a law provides or a court decided, '
                       'not empirical results. Related reports may share the same trial or patent family.'
                       if source_metadata else ''),
            'no_claims_reason': None if claims else 'No finalized claims were present in the retained research payload.',
            'suggested_follow_up': list(dict.fromkeys(q['question'] for q in payload.get('next_questions', []) if q.get('question')))},
        'method_metadata': {'producer': 'canary', 'bundle_id': bundle['id'], 'bundle_version': bundle['version'],
            'spec_sha256': bundle['specification']['spec_sha256'], 'connector': 'resolvent', 'connector_version': 3,
            'uncertainty_policy': UNCERTAINTY_POLICY,
            'destination_contract_revision': RESOLVENT_REVISION, 'id_map': id_map,
            'claim_metadata': {id_map['claims'][c['id']]: {'original_kind': c.get('kind'),
                'uncertainty': c.get('uncertainty'), 'uncertainty_review': reviewed_uncertainty(c), 'freshness': c.get('freshness') or unknown_freshness()} for c in payload.get('claims', [])},
            'evidence_relations': {evidence_map[e['id']]: e.get('relation') for e in payload.get('evidence', [])},
            **({'source_metadata': source_metadata} if source_metadata else {}),
            **({'paper_metadata': paper_metadata} if paper_metadata else {}),
            **({'additional_sources': payload['additional_sources']} if payload.get('additional_sources') else {}),
            'independent_audit': payload.get('independent_audit'), 'gaps': payload.get('gaps', []), 'residue': payload.get('residue', [])}}
    return verified_export(result, payload) if verified else result


VERIFIED_UNCERTAINTY_POLICY = ('Original low uncertainty is retained only with explicitly audited independent, inspected, '
    'addressable supporting evidence; otherwise candidate uncertainty is at least medium. '
    'Source independence is not scientific certainty. Original judgments remain in claim_metadata.')


def round_record(record):
    """A round's bound payload repeats the research graph; native metadata names it by digest instead.

    The complete hash-checked record stays in canary-research.json and the revision API.
    """
    if 'payload' not in record:
        return record
    snapshot = json.dumps(record['payload'], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return dict({k: v for k, v in record.items() if k != 'payload'},
                payload_sha256=hashlib.sha256(snapshot.encode('utf-8')).hexdigest())


def verified_export(result, payload):
    """Mechanical v5 mapping of the producer's already verified, closed graph."""
    from . import audit_validation, corrections
    from .corrections import audit_basis, pending_correction_text, stopped_text
    metadata = result['method_metadata']
    mapping = metadata['id_map']
    audit = payload['independent_audit']
    basis = audit_basis(payload)
    current = audit_validation.snapshot(basis, audit=audit) == audit.get('snapshot_sha256')
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    for source in result['sources']:
        if isinstance(source.get('uri'), str) and source['uri'].startswith('10.'):
            source['uri'] = 'https://doi.org/' + source['uri']
    source_by_id = {s['id']: s for s in result['sources']}
    native_evidence = {e['id']: e for e in result['evidence']}
    canonical_evidence = {e['id']: e for e in payload.get('evidence', [])}
    audited_evidence = {e['id']: e for e in basis.get('evidence', [])}
    independence = {}
    for item in payload.get('evidence', []):
        candidates = [c for c in audit.get('evidence_checks', []) if c.get('evidence_id') == item['id']]
        check = candidates[0] if len(candidates) == 1 else {}
        native = native_evidence[mapping['evidence'][item['id']]]
        def inspected_addressable(source_id):
            source = source_by_id[source_id]
            address = urlparse(source.get('uri') or '')
            return source.get('access') == 'inspected' and address.scheme in ('http', 'https') and bool(address.netloc)
        original_premises = set(audited_evidence.get(item['id'], item).get('premise_claim_ids', []))
        removed = original_premises - set(item.get('premise_claim_ids', []))
        independent = bool(current and check.get('assessment') == 'independent' and not check.get('validation_issue')
            and check.get('reason', '').strip() and check.get('family_basis', '').strip() and check.get('study_family_ids')
            and not original_premises and all(inspected_addressable(s) for s in native['source_ids']))
        native.update(independent=independent,
            premise_claim_ids=[mapping['claims'][i] for i in item.get('premise_claim_ids', [])],
            limitations=['Recorded evidence relation: ' + item.get('relation', 'unknown'),
                'Audited study-family assessment: ' + check.get('assessment', 'unknown') + '. ' + check.get('reason', '')])
        if removed:
            native['limitations'].append('Original evidence premises excluded: ' + ', '.join(sorted(removed))
                                         + '. Export independence requires a separate premise-free basis.')
        independence[native['id']] = dict(check, canary_evidence_id=item['id'])
    def uncertainty(value, evidence_ids):
        level = value.get('class')
        if level == 'low' and any(native_evidence[mapping['evidence'][e]]['independent'] and
                canonical_evidence[e].get('relation') == 'supports' for e in evidence_ids):
            return 'low'
        return {'low': 'medium', 'moderate': 'medium', 'high': 'high'}[level]
    for canonical, native in zip(payload.get('claims', []), result['claims']):
        native['class'] = 'observed_fact' if canonical.get('kind') == 'reported_finding' else 'derived_inference'
        native['uncertainty'] = uncertainty(canonical['uncertainty'], canonical['evidence_ids'])
        check = checks[canonical['id']]
        metadata['claim_metadata'][native['id']].update(final_verdict=check['assessment'], final_check=check,
            statement_sha256=check['statement_sha256'], claim_snapshot_sha256=check['claim_snapshot_sha256'])
    connectors = []
    for index, item in enumerate(payload.get('claim_links', []), 1):
        source, target = item['from_claim_id'], item['to_claim_id']
        # Resolvent stores dependent -> premise; Canary records prerequisite -> dependent.
        if item['kind'] == 'dependency':
            source, target = target, source
        connectors.append({'id': 'x'+str(index), 'from': mapping['claims'][source],
            'to': mapping['claims'][target], 'type': item['kind'], 'spec': item['spec'],
            'reason': item['reason'], 'uncertainty': uncertainty(item['uncertainty'], item['evidence_ids']),
            'evidence_ids': [mapping['evidence'][i] for i in item['evidence_ids']]})
    def linked(record):
        return dict(record, canary_claim_ids=record.get('claim_ids', []), canary_evidence_ids=record.get('evidence_ids', []),
            claim_ids=[mapping['claims'][i] for i in record.get('claim_ids', [])],
            evidence_ids=[mapping['evidence'][i] for i in record.get('evidence_ids', [])])
    verification = payload['verification']
    served = corrections.recorded_final_round_findings(verification)
    receipt = {k: v for k, v in verification.items() if k != 'audit_basis'}
    if receipt.get('study_accounting_issues') and (not receipt.get('study_accounting_scoped') or not result['claims']):
        # Older receipts did not record claim scope. A scoped hold cannot admit an empty result.
        del receipt['version']
    metadata.update(connector_version=5, uncertainty_policy=VERIFIED_UNCERTAINTY_POLICY,
        evidence_independence=independence,
        study_results=[dict(r, claim_ids=[mapping['claims'][c['id']] for c in payload['claims'] if r['id'] in c.get('study_result_ids', [])])
            for r in payload.get('study_results', [])],
        contradictions=[linked(r) for r in payload.get('contradictions', [])],
        withheld_claims=payload.get('withheld_claims', []), withheld_evidence=payload.get('withheld_evidence', []),
        withheld_study_results=payload.get('withheld_study_results', []),
        claim_revisions=[round_record(r) for r in payload.get('claim_revisions', [])],
        history_manifest=payload.get('history_manifest', []),
        verification=receipt)
    result['connectors'] = connectors
    result['result']['limitations'] = [line for line in result['result']['limitations'] if line != UNCERTAINTY_POLICY
        and not line.startswith('Candidate claim classes require Resolvent admission;')]
    result['result']['limitations'].extend([VERIFIED_UNCERTAINTY_POLICY,
        'Observed facts are source-attributed reported findings, bounded by the stated study and audit scope; they are not universal truths. Resolvent still owns admission.'])
    empty_reason = verification.get('claim_graph', {}).get('empty_reason')
    if empty_reason:
        result['result']['limitations'].append(empty_reason)
    result['result']['limitations'].extend(verification.get('summary_notes', []))
    result['result']['limitations'].extend(
        ['Run-level audit finding (material; names no current claim, so no claim was withheld for it): ' + str(f.get('description', ''))
         for f in verification.get('run_findings', [])]
        + ([stopped_text(verification)] if verification.get('failure') else [])
        + ([pending_correction_text(verification['pending_correction'], served)]
           if verification.get('pending_correction') else [])
        + [corrections.final_round_finding_text(row) for row in served]
        + ([] if verification.get('audit_complete') else
           ['The final independent audit did not cover its full declared scope; see method_metadata.independent_audit.']))
    result['result']['limitations'] = list(dict.fromkeys(result['result']['limitations']))
    if not result['claims'] and payload.get('withheld_claims'):
        statuses = [r.get('status') for r in payload['withheld_claims']]
        result['handoff']['no_claims_reason'] = (f"No claim passed verification: {statuses.count('withheld')} withheld, "
            f"{statuses.count('withdrawn')} withdrawn. Reasons are in method_metadata.withheld_claims.")
    return result


EXPORTERS = {'resolvent': resolvent}


@dataclass(frozen=True)
class _MultipartExport:
    body: bytes | Path
    manifest: dict
    artifacts: tuple[dict, ...]

    def response(self, part):
        if part is None:
            return dict(self.manifest)
        count = self.manifest['part_count']
        if part > count:
            raise InvalidExportPart(f'This export has {count} numbered parts')
        limit = self.manifest['limit_bytes']
        if isinstance(self.body, Path):
            with self.body.open('rb') as stream, mmap(stream.fileno(), 0, access=ACCESS_READ) as body:
                return export_parts.part(body, limit, part)
        return export_parts.part(self.body, limit, part)


class ExportCache:
    """Share one multipart build per sealed revision for the lifetime of the service."""

    def __init__(self):
        self._lock = Lock()
        self._workspace_locks = WeakValueDictionary()
        self._entries = {}
        self._directory = None

    def close(self):
        with self._lock:
            if self._directory is not None:
                self._directory.cleanup()

    def compact(self, workspace, connector, exporter, part):
        workspace = Path(workspace).resolve()
        if not workspace.is_dir():
            return _compact_response(_build_compact(exporter(workspace), part), part)
        with self._lock:
            lock = self._workspace_locks.setdefault(workspace, Lock())
        with lock, review_history.locked(workspace, shared=True):
            retained = compact_bundle.exists(workspace)
            path = workspace / (compact_bundle.NAME if retained else 'bundle.json')
            if not path.is_file():
                return _compact_response(_build_compact(exporter(workspace), part), part)
            sha256 = research_bundle.file_hash(path)
            run = workspace / 'run.json'
            run_sha256 = None
            if retained:
                compact_bundle.verify_checksum(workspace, sha256)
            elif run.is_file():
                run_sha256 = research_bundle.file_hash(run)
            revision = (retained, sha256, run_sha256, CONTRIBUTION_LIMIT_BYTES)
            key = (workspace, connector)
            with self._lock:
                current = self._entries.get(key)
            if current is not None:
                stored_revision, stored = current
                if stored_revision == revision and stored.body.is_file():
                    if not retained:
                        # Recheck the compiled inputs and the artifacts used to build this export.
                        research_bundle.read(workspace)
                        for record in stored.artifacts:
                            _verified_export_artifact(workspace, record)
                    return stored.response(part)
                with self._lock:
                    del self._entries[key]
                with suppress(OSError):
                    stored.body.unlink()
            artifacts = {}
            result = _build_compact(exporter(workspace, verified_artifacts=artifacts), part,
                                    artifacts.values(), retained=(path, sha256) if retained else None,
                                    spool=lambda: self._file_path(key))
            if isinstance(result, _MultipartExport):
                # If temporary storage is unavailable, the request can still use the verified bytes.
                with suppress(OSError):
                    self._save(key, revision, result)
            return _compact_response(result, part)

    def _file_path(self, key):
        workspace, connector = key
        name = hashlib.sha256(os.fsencode(workspace) + b'\0' + connector.encode()).hexdigest()
        with self._lock:
            if self._directory is None:
                self._directory = TemporaryDirectory(prefix='canary-multipart-')
            return Path(self._directory.name) / name

    def _save(self, key, revision, result):
        path = self._file_path(key)
        try:
            if isinstance(result.body, Path):
                if result.body != path:
                    shutil.copyfile(result.body, path)
            else:
                path.write_bytes(result.body)
        except OSError:
            with suppress(OSError):
                path.unlink()
            raise
        with self._lock:
            self._entries[key] = (revision, replace(result, body=path))


def export(workspace, connector, *, representation='compact', part=None, cache=None):
    """Return one compact file, a parts manifest, a numbered part, or the expanded reading copy."""
    if connector not in EXPORTERS:
        raise ValueError('Unsupported connector: ' + connector)
    if representation not in ('compact', 'expanded'):
        raise ValueError('Unsupported bundle representation')
    if part is not None and (representation != 'compact' or type(part) is not int or part < 1):
        raise InvalidExportPart('Export part must be a positive integer in the compact representation')
    exporter = EXPORTERS[connector]
    if representation == 'expanded':
        expanded = contribution_privacy.portable(bundle_encoding.expand(exporter(workspace)))
        contribution_privacy.check(expanded)
        return expanded
    if cache is not None:
        return cache.compact(workspace, connector, exporter, part)
    return _compact_response(_build_compact(exporter(workspace), part), part)


def _compact_response(result, part):
    return result.response(part) if isinstance(result, _MultipartExport) else result


def _build_compact(result, part, artifacts=(), *, retained=None, spool=None):
    expanded = bundle_encoding.expand(result)
    portable = contribution_privacy.portable(expanded)
    contribution_privacy.check(portable)
    packed = compact(result if portable is expanded else portable, portable)
    if retained is not None and packed is result:
        path, sha256 = retained
        size = contribution(packed, size=path.stat().st_size)
        if 'part_count' in size:
            return _MultipartExport(path, export_parts.manifest(None, size, sha256=sha256), tuple(artifacts))
    else:
        size = contribution(packed)
        if 'part_count' in size:
            if spool is not None:
                with suppress(OSError):
                    path = spool()
                    try:
                        with path.open('w', encoding='utf-8', newline='') as stream:
                            json.dump(packed, stream, ensure_ascii=False, separators=(',', ':'))
                            stream.write('\n')
                        sha256 = research_bundle.file_hash(path)
                    except OSError:
                        path.unlink(missing_ok=True)
                        raise
                    return _MultipartExport(path, export_parts.manifest(None, size, sha256=sha256), tuple(artifacts))
            body = export_parts.file_bytes(packed)
            return _MultipartExport(body, export_parts.manifest(body, size), tuple(artifacts))
    if part is not None:
        raise InvalidExportPart('This export has 0 numbered parts')
    if not size['within_limit']:
        raise ContributionTooLarge(size['bytes'])
    return packed
