"""Prepare a stored envelope set for the contribution that supplied its claims."""
from copy import deepcopy
import json
import re


def prepare(contribution: dict, envelopes: dict) -> dict:
    """Join an edition without changing either the sealed contribution or the stored envelopes."""
    names = contribution['method_metadata']['id_map']
    claims = {row['id']: dict(row) for row in contribution['claims']}
    evidence = {row['id'] for row in contribution['evidence']}
    papers: dict[str, list[str]] = {}
    for source in contribution['sources']:
        locator = json.loads(source['locator'])
        papers.setdefault(locator['reference_id'], []).append(source['id'])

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
    return dict(contribution, claims=list(claims.values()), studies=studies)


def preview(body: bytes, envelopes: dict) -> dict:
    """Show the 1.4 references separately from the IDs used to navigate Canary's evidence."""
    try:
        prepared = prepare(json.loads(body), envelopes)
    except ValueError as error:
        return {'error': str(error)}
    ids = prepared['method_metadata']['id_map']['claims']
    by_id = {c['id']: c for c in prepared['claims']}
    return {'claims': {key: {'id': local, 'provenance': by_id[local].get('envelope', {}).get('provenance', {})}
                       for key, local in ids.items() if local in by_id}}
