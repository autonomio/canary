"""Prepare a stored envelope set for the contribution that supplied its claims."""
from copy import deepcopy
import json
import re

from .study_worth import worth, worth_report


def _grades(claims, studies, errors):
    records = {study['id']: [study] for study in studies}
    if len(records) != len(studies):
        errors.append('Two studies have the same identifier. Check the study records.')
        return {}
    owners = {}
    for study in studies:
        identifiers = study['identifiers']
        keys = [study['id'], *identifiers.get('registrations', [])]
        for report in identifiers['reports']:
            keys.extend(report[k] for k in ('doi', 'openalex', 'pmid') if k in report)
        for key in keys:
            if owners.setdefault(key, study['id']) != study['id']:
                errors.append(f'More than one study uses {key}.')
                return {}
    reports = {}
    for claim in claims:
        envelope = claim.get('envelope', {})
        design = envelope.get('design')
        if design is None:
            continue
        ids = design.get('study_ids', [])
        missing = [key for key in ids if key not in records]
        if missing:
            errors.extend(f'No contribution study for {key}.' for key in missing)
            continue
        found = worth(ids, envelope.get('outcome'), records, owners)
        report = worth_report(found, owners)
        reports[claim['id']] = report
        if claim['uncertainty'] == 'low' and not report['at_least_1_8']:
            claim['uncertainty'] = 'medium'
    return reports


def prepare(contribution: dict, envelopes: dict) -> tuple[dict, dict]:
    """Join an edition without changing either the sealed contribution or the stored envelopes."""
    prepared, reports, errors = _map(contribution, envelopes)
    if errors:
        raise ValueError(' '.join(errors))
    return prepared, reports


def _map(contribution: dict, envelopes: dict) -> tuple[dict, dict, list[str]]:
    errors = []
    names = contribution['method_metadata']['id_map']
    claims = {row['id']: dict(row) for row in contribution['claims']}
    evidence = {row['id'] for row in contribution['evidence']}
    papers: dict[str, list[str]] = {}
    for source in contribution['sources']:
        try:
            locator = json.loads(source['locator'])
            papers.setdefault(locator['reference_id'], []).append(source['id'])
        except (KeyError, TypeError, ValueError):
            errors.append(f"Cannot identify the paper for contribution source {source['id']}.")

    def sources(values):
        found = []
        for paper in values:
            if paper not in papers:
                errors.append(f'No contribution source for paper {paper}.')
                continue
            found.extend(papers[paper])
        return list(dict.fromkeys(found))

    def group(identifier):
        groups = names['evidence']
        key, _, suffix = identifier.rpartition('.')
        local = groups.get(identifier)
        if local is None and re.fullmatch(r'[0-9]+(?:~[0-9]+)?', suffix):
            local = groups.get(key)
        if local not in evidence:
            errors.append(f'No contribution evidence for {identifier}.')
            return None
        return local

    studies = deepcopy(envelopes['studies'])
    for study in studies:
        for report in study['identifiers']['reports']:
            if 'source_ids' in report:
                report['source_ids'] = sources(report['source_ids'])
    ambiguous = set()
    for row in envelopes['claims']:
        if row['envelope'] is None:
            continue
        local = names['claims'].get(row['claim_id'])
        if local not in claims:
            errors.append(f"No contribution claim for {row['claim_id']}.")
            continue
        if 'envelope' in claims[local] or local in ambiguous:
            errors.append(f"More than one envelope for {row['claim_id']}.")
            ambiguous.add(local)
            claims[local].pop('envelope', None)
            continue
        envelope = deepcopy(row['envelope'])
        provenance = envelope.get('provenance', {})
        if 'evidence_ids' in provenance:
            provenance['evidence_ids'] = list(dict.fromkeys(filter(None, map(group, provenance['evidence_ids']))))
        if 'source_ids' in provenance:
            provenance['source_ids'] = sources(provenance['source_ids'])
        claims[local]['envelope'] = envelope
    prepared = dict(contribution, claims=list(claims.values()), studies=studies)
    reports = _grades(prepared['claims'], studies, errors)
    return prepared, reports, list(dict.fromkeys(errors))


def preview(body: bytes, envelopes: dict) -> dict:
    """Show the 1.4 references separately from the IDs used to navigate Canary's evidence."""
    try:
        original = json.loads(body)
        prepared, reports, errors = _map(original, envelopes)
    except ValueError as error:
        return {'error': str(error)}
    ids = prepared['method_metadata']['id_map']['claims']
    by_id = {c['id']: c for c in prepared['claims']}
    grades = {c['id']: c['uncertainty'] for c in original['claims']}
    claims = {key: {'id': local, 'provenance': by_id[local].get('envelope', {}).get('provenance', {}),
                    'worth': reports.get(local), 'uncertainty': by_id[local]['uncertainty'],
                    'original_uncertainty': grades[local]}
              for key, local in ids.items() if local in by_id}
    if errors:
        return {'claims': claims, 'error': ' '.join(errors)}
    return {'claims': claims}
