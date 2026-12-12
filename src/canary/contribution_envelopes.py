"""Prepare a stored envelope set for the contribution that supplied its claims."""
from copy import deepcopy
import json
import re

from .study_worth import worth, worth_report


def _grades(claims, studies):
    records = {study['id']: [study] for study in studies}
    if len(records) != len(studies):
        raise ValueError('Two studies have the same identifier. Check the study records.')
    owners = {}
    for study in studies:
        identifiers = study['identifiers']
        keys = [study['id'], *identifiers.get('registrations', [])]
        for report in identifiers['reports']:
            keys.extend(report[k] for k in ('doi', 'openalex', 'pmid') if k in report)
        for key in keys:
            if owners.setdefault(key, study['id']) != study['id']:
                raise ValueError(f'More than one study uses {key}')
    reports = {}
    for claim in claims:
        envelope = claim.get('envelope', {})
        design = envelope.get('design')
        if design is None:
            continue
        ids = design.get('study_ids', [])
        for identifier in ids:
            if identifier not in records:
                raise ValueError(f'No contribution study for {identifier}')
        found = worth(ids, envelope.get('outcome'), records, owners)
        report = worth_report(found, owners)
        reports[claim['id']] = report
        if claim['uncertainty'] == 'low' and not report['at_least_1_8']:
            claim['uncertainty'] = 'medium'
    return reports


def prepare(contribution: dict, envelopes: dict) -> tuple[dict, dict]:
    """Join an edition without changing either the sealed contribution or the stored envelopes."""
    names = contribution['method_metadata']['id_map']
    claims = {row['id']: dict(row) for row in contribution['claims']}
    evidence = {row['id'] for row in contribution['evidence']}
    papers: dict[str, list[str]] = {}
    for source in contribution['sources']:
        try:
            locator = json.loads(source['locator'])
            papers.setdefault(locator['reference_id'], []).append(source['id'])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Cannot identify the paper for contribution source {source['id']}") from error

    def sources(values):
        found = []
        for paper in values:
            if paper not in papers:
                raise ValueError(f'No contribution source for paper {paper}')
            found.extend(papers[paper])
        return list(dict.fromkeys(found))

    def group(identifier):
        groups = names['evidence']
        key, _, suffix = identifier.rpartition('.')
        local = groups.get(identifier)
        if local is None and re.fullmatch(r'[0-9]+(?:~[0-9]+)?', suffix):
            local = groups.get(key)
        if local not in evidence:
            raise ValueError(f'No contribution evidence for {identifier}')
        return local

    studies = deepcopy(envelopes['studies'])
    for study in studies:
        for report in study['identifiers']['reports']:
            if 'source_ids' in report:
                report['source_ids'] = sources(report['source_ids'])
    for row in envelopes['claims']:
        if row['envelope'] is None:
            continue
        local = names['claims'].get(row['claim_id'])
        if local not in claims:
            raise ValueError(f"No contribution claim for {row['claim_id']}")
        if 'envelope' in claims[local]:
            raise ValueError(f"More than one envelope for {row['claim_id']}")
        envelope = deepcopy(row['envelope'])
        provenance = envelope.get('provenance', {})
        if 'evidence_ids' in provenance:
            provenance['evidence_ids'] = list(dict.fromkeys(map(group, provenance['evidence_ids'])))
        if 'source_ids' in provenance:
            provenance['source_ids'] = sources(provenance['source_ids'])
        claims[local]['envelope'] = envelope
    prepared = dict(contribution, claims=list(claims.values()), studies=studies)
    reports = _grades(prepared['claims'], studies)
    return prepared, reports


def preview(body: bytes, envelopes: dict) -> dict:
    """Show the 1.4 references separately from the IDs used to navigate Canary's evidence."""
    try:
        original = json.loads(body)
        prepared, reports = prepare(original, envelopes)
    except ValueError as error:
        return {'error': str(error)}
    ids = prepared['method_metadata']['id_map']['claims']
    by_id = {c['id']: c for c in prepared['claims']}
    grades = {c['id']: c['uncertainty'] for c in original['claims']}
    return {'claims': {key: {'id': local, 'provenance': by_id[local].get('envelope', {}).get('provenance', {}),
                             'worth': reports.get(local), 'uncertainty': by_id[local]['uncertainty'],
                             'original_uncertainty': grades[local]}
                       for key, local in ids.items() if local in by_id}}
