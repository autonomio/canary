"""Prepare a stored envelope set for the contribution that supplied its claims."""
import json
import re
from collections.abc import Callable
from copy import deepcopy

from .claim_envelopes import _validator
from .study_worth import field_key, population_key, sharing_counts, time_point, worth, worth_report


def _study_errors(study: dict, ids: set[str]) -> list[str]:
    identifier = study['id']
    identifiers = study['identifiers']
    reports = identifiers['reports']
    groups = study.get('design', {}).get('groups')
    if isinstance(groups, list) and len({group['name'] for group in groups}) != len(groups):
        return [f'{identifier} repeats a group name.']
    if sum(r['main'] for r in reports) > 1:
        return [f'{identifier} has several main reports.']
    seen = set()
    errors = []
    for link in study.get('sharing', []):
        target = link['study_id']
        if target == identifier or target not in ids:
            errors.append(f'{identifier} has an invalid sharing link to {target}.')
        for entry in link['outcomes']:
            outcome = entry['outcome']
            key = (target, field_key(link['shares']), outcome['name'], time_point(outcome['time_point']),
                   field_key(outcome.get('measurement')), population_key(entry))
            if key in seen:
                errors.append(f"{identifier} repeats a shared count for {outcome['name']}.")
            seen.add(key)
            shared, *sizes = sharing_counts(entry)
            if shared is not None and any(n is not None and shared > n for n in sizes):
                errors.append(f'{identifier} shares more than a study size with {target}.')
    return errors


def _grades(claims: list[dict], studies: list[dict], errors: list[str],
            sources: Callable[[list[str]], list[str]]) -> dict:
    ids = {s['id'] for s in studies if isinstance(s, dict) and isinstance(s.get('id'), str)}
    records = {}
    owners: dict[str, str] = {}
    invalid = set()
    for study in studies:
        identifier = study.get('id') if isinstance(study, dict) else None
        if not isinstance(identifier, str):
            errors.append('A contribution study has no identifier.')
            continue
        if identifier in records:
            errors.append(f'Two studies have the same identifier {identifier}.')
            invalid.add(identifier)
        records[identifier] = [study]
        problem = next(_validator('study').iter_errors(study), None)
        if problem:
            errors.append(f'{identifier} at {problem.json_path}: {problem.message[:160]}. Rebuild the envelopes.')
            invalid.add(identifier)
            continue
        identifiers = study['identifiers']
        keys = set(identifiers['registrations'])
        for report in identifiers['reports']:
            if 'source_ids' in report:
                report['source_ids'] = sources(report['source_ids'])
            keys.update(report[k] for k in ('doi', 'openalex', 'pmid') if k in report)
        if identifier not in keys:
            errors.append(f'{identifier} is not one of the study’s identifiers.')
            invalid.add(identifier)
        for key in sorted(keys):
            previous = owners.setdefault(key, identifier)
            if previous != identifier:
                errors.append(f'More than one study uses {key}.')
                invalid.update((previous, identifier))
        problems = _study_errors(study, ids)
        if problems:
            errors.extend(problems)
            invalid.add(identifier)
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
        if invalid.intersection(ids):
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


def prepare_each(contribution: dict, envelopes: dict) -> tuple[dict, dict, dict[str, str], dict[str, str], list[str]]:
    """Join an edition claim by claim: claims are added in order, and a claim whose envelope cannot be joined with
    those already kept goes without it, so one bad claim, or two claims that conflict, never drop the others. Each
    claim is joined with only the studies the kept envelopes name and those they share an overlap with. Returns the
    joined edition, the worth reports, the reason for each envelope left out by Canary claim ID, the reason for each
    study of the set left out by its ID, and the problems with the contribution itself that leave no claim out.
    An entry of the set that is not a claim row is left out by its position, `entry N`. Raises ValueError when no
    envelope can be joined."""
    issues = [error for error in _mapped(contribution, dict(envelopes, claims=[], studies=[]))[2]]
    general = set(issues)
    failed: dict[str, str] = {}
    rows = []
    for number, row in enumerate(envelopes['claims'], 1):
        if isinstance(row, dict) and 'envelope' in row and isinstance(row.get('claim_id'), str):
            rows.append(row)
        else:
            failed[f'entry {number}'] = 'The envelope set holds an entry that is not a claim row with an envelope.'
    envelopes = dict(envelopes, claims=rows)
    whole = _mapped(contribution, envelopes)
    if not [error for error in whole[2] if error not in general]:
        return whole[0], whole[1], failed, {}, issues
    accepted: list[dict] = [row for row in rows if row['envelope'] is None]
    best = None
    for claim_id in dict.fromkeys(row['claim_id'] for row in rows if row['envelope'] is not None):
        trial = [*accepted, *[row for row in rows if row['claim_id'] == claim_id]]
        found = _mapped(contribution, dict(envelopes, claims=trial, studies=_studies(envelopes['studies'], trial)))
        errors = [error for error in found[2] if error not in general]
        if errors:
            failed[claim_id] = ' '.join(errors)
            continue
        accepted, best = trial, found
    if best is None:
        raise ValueError(' '.join(error for error in whole[2] if error not in general))
    kept = [dict(row, envelope=None) if row.get('claim_id') in failed else row for row in rows]
    prepared, reports, _ = _mapped(contribution, dict(envelopes, claims=kept,
                                                      studies=_studies(envelopes['studies'], accepted)))
    sent = {id(study) for study in _studies(envelopes['studies'], accepted)}
    left: dict[str, str] = {}
    for study in envelopes['studies']:
        if id(study) in sent:
            continue
        key = str(study.get('id')) if isinstance(study, dict) else f'entry {envelopes["studies"].index(study) + 1}'
        alone = [error for error in _mapped(contribution, dict(envelopes, claims=[], studies=[study]))[2]
                 if error not in general]
        left[key] = ' '.join(alone) if alone else 'No sent envelope names it.'
    return prepared, reports, failed, left, issues


def _mapped(contribution: dict, envelopes: dict) -> tuple[dict, dict, list[str]]:
    """`_map`, with an envelope or study that breaks it reported as an error instead of raised."""
    try:
        return _map(contribution, envelopes)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return contribution, {}, [f'{type(error).__name__}: {str(error)[:300]}']


def _studies(studies: list, rows: list[dict]) -> list:
    """The study records the envelopes in `rows` name, by design or assessment, with every study they share an overlap
    with. An entry that is not a record cannot be named and is never included."""
    named: set = set()
    for row in rows:
        envelope = row.get('envelope') if isinstance(row, dict) else None
        if not isinstance(envelope, dict):
            continue
        design = envelope.get('design') if isinstance(envelope.get('design'), dict) else {}
        listed = design.get('study_ids') if isinstance(design.get('study_ids'), list) else []
        assessed = envelope.get('assessments') if isinstance(envelope.get('assessments'), list) else []
        named |= {key for key in listed if isinstance(key, str)}
        named |= {a['study_id'] for a in assessed
                  if isinstance(a, dict) and isinstance(a.get('study_id'), str)}
    records: dict = {}
    for study in studies:
        if isinstance(study, dict) and isinstance(study.get('id'), str):
            records.setdefault(study['id'], []).append(study)
    pending = list(named)
    while pending:
        for study in records.get(pending.pop(), []):
            for link in study.get('sharing') or []:
                if isinstance(link, dict) and isinstance(link.get('study_id'), str) and link['study_id'] not in named:
                    named.add(link['study_id'])
                    pending.append(link['study_id'])
    return [s for s in studies if isinstance(s, dict) and isinstance(s.get('id'), str) and s['id'] in named]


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

    def sources(values: list[str]) -> list[str]:
        found = []
        for paper in values:
            if paper not in papers:
                errors.append(f'No contribution source for paper {paper}.')
                continue
            found.extend(papers[paper])
        return list(dict.fromkeys(found))

    def group(identifier: str) -> str | None:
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
        mapped = list(dict.fromkeys(filter(None, map(group, provenance.get('evidence_ids', [])))))
        expected = set(claims[local].get('evidence_ids', []))
        if set(mapped) != expected:
            errors.append(f"Evidence for {row['claim_id']} differs from the contribution claim: "
                          + ', '.join(sorted(set(mapped) ^ expected)) + '.')
        if 'evidence_ids' in provenance:
            provenance['evidence_ids'] = [key for key in mapped if key in expected]
        named = envelope.get('design', {}).get('study_ids', [])
        for assessment in envelope.get('assessments', []):
            if 'study_id' in assessment and assessment['study_id'] not in named:
                errors.append(f"Assessment for {row['claim_id']} names a study outside its design: {assessment['study_id']}.")
        if 'source_ids' in provenance:
            provenance['source_ids'] = sources(provenance['source_ids'])
        claims[local]['envelope'] = envelope
    prepared = dict(contribution, claims=list(claims.values()), studies=studies)
    reports = _grades(prepared['claims'], studies, errors, sources)
    return prepared, reports, list(dict.fromkeys(errors))


def preview(body: bytes, envelopes: dict) -> dict:
    """Show the 1.4 references separately from the IDs used to navigate Canary's evidence, joined claim by claim as an
    edition joins them, naming each envelope and study left out with the reason."""
    from .sealed_envelopes import bare, protocol
    try:
        original = json.loads(body)
        if protocol(original):
            original = bare(original)
    except ValueError as error:
        return {'error': str(error)}
    prepared, reports, errors = _mapped(original, envelopes)
    try:
        _, _, failed, left, issues = prepare_each(original, envelopes)
        partial = True
    except (ValueError, KeyError, TypeError, AttributeError):
        failed, left, issues, partial = {}, {}, [], False
    ids = prepared['method_metadata']['id_map']['claims']
    by_id = {c['id']: c for c in prepared['claims']}
    grades = {c['id']: c['uncertainty'] for c in original['claims']}
    claims = {key: {'id': local, 'provenance': by_id[local].get('envelope', {}).get('provenance', {}),
                    'worth': reports.get(local), 'uncertainty': by_id[local]['uncertainty'],
                    'original_uncertainty': grades[local]}
              for key, local in ids.items() if local in by_id}
    found: dict = {'claims': claims}
    if errors:
        found.update(error=' '.join(errors), partial=partial)
    if failed:
        found['not_mapped'] = failed
    if left:
        found['studies_left_out'] = left
    if issues:
        found['contribution_issues'] = issues
    return found
