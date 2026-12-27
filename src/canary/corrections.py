"""Consumer-neutral correction state and supported-only final claim projection."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from copy import deepcopy

import jsonschema

from . import audit_validation, coverage_protocol as protocol

VERSION = 1
# Rule 5 deduplicates excluded premise links and separates unknown IDs from withheld records.
# Older payloads keep their recorded projection.
PROJECTION = 5
PREMISE_PROJECTION = 6
SYNTHESIS_PROJECTION = 7
NAMED_CLAIMS = audit_validation.STUDY_ACCOUNTING_RULE
CHANGED_INPUTS_RULE = 'dependent_claims'
FINAL_ROUND_RULE = 'claim_relationship_only'
SOURCE_TREES = ('papers', 'texts', 'passages', 'download-receipts')


def schema(minimum_responses=1, investigation=None):
    decision = protocol.obj({
        'claim_id': protocol.S, 'action': protocol.enum('revise', 'withdraw', 'dispute'),
        'reason': protocol.S, 'passage_ids': protocol.SS, 'replacement_claim_ids': protocol.SS})
    return protocol.obj({'responses': dict(protocol.arr(decision), minItems=minimum_responses,
        description='Exactly one decision for each flagged claim and for any other changed or removed claim.'),
        'investigation': investigation or protocol.investigation_schema()})


def blocking_issues(payload):
    """Mechanical failures shared by every claim, such as source hash or graph defects."""
    mechanical = payload.get("mechanical_audit") or {}
    return mechanical.get("claim_blocking_issues", mechanical.get("issues", ["Source binding was not checked"])
        if mechanical.get("pass") is not True else [])


def study_accounting_scopes(payload, audit):
    """Keep the original messages for bundles saved before the issues carried scope."""
    from .study_table import _rows, message, recorded_accounting_issues

    replay = payload.get('replay_study_accounting') is True
    legacy = {}
    findings = {}
    if replay:
        for record in recorded_accounting_issues(payload.get('studies'), _rows(payload.get('reviewed_papers'))):
            legacy.setdefault(message(record), []).append(record)
        for finding in _rows(audit.get('findings')):
            if finding.get('scope') == 'study_accounting' and finding.get('severity') == 'material':
                findings.setdefault(finding.get('id'), []).append(finding)

    for issue in (payload.get('mechanical_audit') or {}).get('study_accounting_issues', []):
        if not isinstance(issue, dict):
            matching = legacy.get(issue, []) if isinstance(issue, str) else []
            if len(matching) != 1:
                yield issue, None
                continue
            issue = matching[0]
        study_ids = set(issue.get('study_ids', [])) ^ set(issue.get('review_study_ids', []))
        reference_ids = {issue['reference_id']} if 'reference_id' in issue else set()
        if 'study_id' in issue:
            study_id = issue['study_id']
            if isinstance(study_id, str):
                study_ids.add(study_id)
            reference_ids.update(report['reference_id'] for study in _rows(payload.get('studies'))
                                 if study.get('id') == study_id for report in _rows(study.get('reports'))
                                 if isinstance(report.get('reference_id'), str))
        yield message(issue), {'reference_ids': reference_ids, 'study_ids': study_ids}
    for finding in audit.get('study_accounting_findings', []):
        scope = finding if isinstance(finding, dict) else None
        label = finding['id'] if scope is not None else finding
        matching = findings.get(label, [])
        if scope is None and len(matching) == 1:
            scope = matching[0]
        yield 'Study table: material audit finding ' + label, scope


def named_rule(audit: object) -> bool:
    """Whether an audit was bound under the rule that scopes a study-table finding to the claims it names. An audit
    bound before 0.36.2 governs its projections, and a continuation from it, under the traced rule until a fresh audit
    is bound."""
    return isinstance(audit, dict) and audit.get('study_accounting_rule') == NAMED_CLAIMS


def pooled_results(payload: dict, *, every_synthesis: bool = False) -> dict[str, set[str]]:
    """Study results each claim relies on through a synthesis: a combined synthesis passes its results to the
    derived comparisons it lists, and every_synthesis passes any synthesis's results to every claim it lists."""
    claims = {claim['id']: claim.get('kind') for claim in payload.get('claims') or []}
    found = {}
    for synthesis in payload.get('syntheses') or []:
        grouping = synthesis.get('grouping')
        pooled = isinstance(grouping, dict) and grouping.get('decision') == 'combined'
        if not (pooled or every_synthesis):
            continue
        for claim_id in synthesis.get('claim_ids', []):
            if claim_id in claims and (every_synthesis or claims[claim_id] == 'derived_comparison'):
                found.setdefault(claim_id, set()).update(synthesis.get('study_result_ids', []))
    return found


def study_accounting_effects(payload, audit, *, every_synthesis=False, named=None):
    """Trace affected study records to evidence, study results and the claims that rely on them.

    A finding that names current claims affects only those claims, and keeps the evidence and study results any other
    claim links; a mechanical study accounting issue, which names no claim, is traced, and an audit finding naming no
    current claim stays a run finding (see run_findings). Payloads finalized before 0.36.2 traced every finding, which
    named=False reproduces; by default the audit's own rule applies (see named_rule). A combined synthesis passes its
    results to the derived comparisons stating its pooled result. Before 0.34.2 a synthesis passed them to every claim
    it lists, which every_synthesis reproduces for checkpoints recorded then.
    """
    from .study_table import result_passage_ids

    named = named_rule(audit) if named is None else named
    scopes = [(reason, scope) for reason, scope in study_accounting_scopes(payload, audit) if scope is not None]
    affected_claims, affected_evidence, affected_results = {}, set(), set()
    if not scopes:
        return affected_claims, affected_evidence, affected_results

    evidence_checks = {check['evidence_id']: check for check in audit.get('evidence_checks', [])}
    claim_checks = {check['claim_id']: check for check in audit.get('claim_checks', [])}
    claims = payload.get('claims', [])
    linked_evidence = {claim['id']: set(claim.get('evidence_ids', [])) for claim in claims}
    linked_results = {claim['id']: set(claim.get('study_result_ids', [])) for claim in claims}
    for link in payload.get('claim_links', []):
        if link['kind'] == 'dependency' and link['to_claim_id'] in linked_evidence:
            linked_evidence[link['to_claim_id']].update(link.get('evidence_ids', []))
    for claim_id, result_ids in pooled_results(payload, every_synthesis=every_synthesis).items():
        linked_results[claim_id].update(result_ids)

    for reason, scope in scopes:
        references = set(scope.get('reference_ids', []))
        passages = set(scope.get('passage_ids', []))
        studies = set(scope.get('study_ids', []))
        evidence_ids = set()
        for item in payload.get('evidence', []):
            check = evidence_checks.get(item['id'], {})
            family_checked = check.get('assessment') in ('independent', 'same_study_family')
            if (passages.intersection(item.get('passage_ids', []))
                    or studies.intersection(check.get('study_family_ids', []))
                    or ((family_checked or not passages) and references.intersection(item.get('reference_ids', [])))
                    or (family_checked and references.intersection(check.get('reference_ids', [])))):
                evidence_ids.add(item['id'])
        result_ids = {row['id'] for row in payload.get('study_results', [])
                      if row.get('study_id') in studies or references.intersection(row.get('reference_ids', []))
                      or passages.intersection(result_passage_ids([row]))}
        listed = set(scope.get('claim_ids', []))
        if named and listed & linked_evidence.keys():
            others = [identifier for identifier in linked_evidence if identifier not in listed]
            evidence_ids -= {e for identifier in others for e in linked_evidence[identifier]}
            result_ids -= {r for identifier in others for r in linked_results[identifier]}
            hit = [claim['id'] for claim in claims if claim['id'] in listed]
        else:
            hit = [claim['id'] for claim in claims
                   if claim['id'] in listed or linked_evidence[claim['id']] & evidence_ids
                   or linked_results[claim['id']] & result_ids
                   or passages.intersection(claim_checks.get(claim['id'], {}).get('passage_ids', []))]
        for identifier in hit:
            affected_claims.setdefault(identifier, []).append(reason)
        affected_evidence.update(evidence_ids)
        affected_results.update(result_ids)
    return affected_claims, affected_evidence, affected_results


def claim_issues(payload, audit, *, every_synthesis=False, named=None):
    """Source-binding and study-accounting failures that affect individual claims."""
    mechanical = payload.get("mechanical_audit") or {}
    found = {} if mechanical.get("pass") is True else deepcopy(mechanical.get("claim_issues") or {})
    mismatches = audit_validation.passage_issues(payload)
    if mismatches:
        for check in audit.get("claim_checks", []):
            for passage_id in dict.fromkeys(check.get("passage_ids", [])):
                if passage_id in mismatches:
                    found.setdefault(check["claim_id"], []).append("Audit cites a mismatched passage: " + passage_id)
    accounting, _, _ = study_accounting_effects(payload, audit, every_synthesis=every_synthesis, named=named)
    for identifier, issues in accounting.items():
        found.setdefault(identifier, []).extend(issues)
    return found


def evidence_issues(payload):
    """Mechanical source-binding failures by evidence ID."""
    return (payload.get('mechanical_audit') or {}).get('evidence_issues', {})


def study_result_issues(payload):
    return (payload.get('mechanical_audit') or {}).get('study_result_issues', {})


def run_findings(payload, audit):
    """Material findings naming no current or audited claim: disclosed for the run, never a claim verdict."""
    # A stopped later audit leaves an earlier audit final; claims it checked were since corrected, not unknown.
    known = {c['id'] for c in payload.get('claims', [])} | {c.get('claim_id') for c in audit.get('claim_checks', [])}
    return [deepcopy(f) for f in audit.get('findings', [])
            if f.get('severity') == 'material' and not set(f.get('claim_ids') or []) & known]


def withheld_only(payload, active, withdrawn=(), *, rule=PROJECTION, pooled=False):
    """Evidence and study-result IDs that only withheld or withdrawn claims, or their dropped links, use. With pooled,
    an active claim also uses the results it relies on through a synthesis, the rule of audits bound from 0.36.2."""
    active = set(active)
    claims = payload.get('claims') or []
    links = payload.get('claim_links') or []
    retired = [c for c in claims if c['id'] not in active] + [r['claim'] for r in withdrawn]
    broken_evidence = set(evidence_issues(payload)) if rule >= 4 else set()
    def kept(link):
        return ({link.get('from_claim_id'), link.get('to_claim_id')} <= active
                and broken_evidence.isdisjoint(link.get('evidence_ids', [])))
    # Contradiction, gap and residue records keep their evidence while they name an active claim or no claim.
    records = [r for name in ('contradictions', 'gaps', 'residue') for r in payload.get(name) or []]
    def live(record):
        return not record.get('claim_ids') or bool(set(record['claim_ids']) & active)
    used = {e for c in claims if c['id'] in active for e in c.get('evidence_ids', [])}
    used.update(e for r in links if kept(r) for e in r.get('evidence_ids', []))
    used.update(e for r in records if live(r) for e in r.get('evidence_ids', []))
    hidden = {e for c in retired for e in c.get('evidence_ids', [])}
    hidden.update(e for r in links if not kept(r) for e in r.get('evidence_ids', []))
    hidden.update(e for r in records if not live(r) for e in r.get('evidence_ids', []))
    results = {s for c in claims if c['id'] in active for s in c.get('study_result_ids', [])}
    if pooled:
        results.update(s for claim_id, found in pooled_results(payload).items() if claim_id in active for s in found)
    return hidden - used, {s for c in retired for s in c.get('study_result_ids', [])} - results


def projection(payload):
    return payload.get('verification', {}).get('projection_version', 1)


def projected_evidence(payload, active, withdrawn=(), rule=PROJECTION, *, premise_checks=None, excluded=()):
    rows = payload.get("evidence") or []
    counts = Counter(e["id"] for e in rows)
    hidden = withheld_only(payload, active, withdrawn, rule=rule)[0] if rule >= 2 else set()
    hidden.update(evidence_issues(payload), excluded)
    reviewed_evidence = {e for claim in payload.get('claims', []) if claim['id'] in active
                         and (premise_checks or {}).get(claim['id'], {}).get('assessment') == 'supported'
                         for e in claim['evidence_ids']}
    projected = []
    for row in rows:
        if counts[row['id']] != 1 or row['id'] in hidden:
            continue
        premises = row.get('premise_claim_ids', [])
        if set(premises) <= active:
            projected.append(row)
        elif row['id'] in reviewed_evidence:
            projected.append(dict(row, premise_claim_ids=[p for p in premises if p in active]))
    return projected


def projected_results(payload, active, withdrawn=(), *, excluded=(), pooled=False):
    _, hidden = withheld_only(payload, active, withdrawn, pooled=pooled)
    hidden.update(study_result_issues(payload), excluded)
    return [r for r in payload.get('study_results') or [] if r['id'] not in hidden]


def evidence_premises(payload):
    """Index the evidence for each recorded premise-to-dependent pair."""
    evidence = {e['id']: e for e in payload.get('evidence') or []}
    bindings = [(c['id'], c.get('evidence_ids', [])) for c in payload.get('claims') or []]
    bindings.extend((link['to_claim_id'], link.get('evidence_ids', []))
                    for link in payload.get('claim_links') or [] if link.get('kind') == 'dependency')
    premises = {}
    for dependent, evidence_ids in bindings:
        for identifier in evidence_ids:
            for premise in evidence.get(identifier, {}).get('premise_claim_ids', []):
                if premise != dependent:
                    premises.setdefault((premise, dependent), {})[identifier] = None
    return premises


def project_claim_graph(payload, active, active_evidence, *, rule=PROJECTION, premise_checks=None):
    """Project both forms of recorded dependency, preserving explicit link assessments."""
    recorded = payload.get('claim_links') or []
    known_claims = {c['id'] for c in payload.get('claims') or []}
    known_evidence = {e['id'] for e in payload.get('evidence') or []}
    links, dropped = [], []
    dropped_dependencies = set()
    premises = evidence_premises(payload)

    def record_drop(source, target, kind, evidence_ids, link_id=None):
        missing_claims = {source, target} - active
        missing_evidence = set(evidence_ids) - active_evidence
        row = {'link_id': link_id, 'from_claim_id': source, 'to_claim_id': target, 'kind': kind}
        if rule >= 5:
            unknown_claims = missing_claims - known_claims
            unknown_evidence = missing_evidence - known_evidence
            if unknown_claims:
                row['unknown_claim_ids'] = sorted(unknown_claims)
                missing_claims -= unknown_claims
            if unknown_evidence:
                row['unknown_evidence_ids'] = sorted(unknown_evidence)
                missing_evidence -= unknown_evidence
        row.update(withheld_claim_ids=sorted(missing_claims), withheld_evidence_ids=sorted(missing_evidence))
        check = (premise_checks or {}).get(target, {})
        if kind == 'dependency' and source in check.get('excluded_premise_ids', []):
            row['reason'] = premise_reason(check)
            if target in active:
                row['excluded_premise_evidence_ids'] = sorted(
                    active_evidence & premises.get((source, target), {}).keys())
        dropped.append(row)

    for link in recorded:
        source, target = link['from_claim_id'], link['to_claim_id']
        if {source, target} <= active and set(link['evidence_ids']) <= active_evidence:
            links.append(deepcopy(link))
        else:
            record_drop(source, target, link['kind'], link['evidence_ids'], link['id'])
            if link['kind'] == 'dependency':
                dropped_dependencies.add((source, target))

    kept_dependencies = {(link['from_claim_id'], link['to_claim_id']) for link in links if link['kind'] == 'dependency'}
    used_ids = {link['id'] for link in recorded}
    next_id = 1
    for (premise, dependent), evidence_ids in premises.items():
        if (premise, dependent) in kept_dependencies:
            continue
        available = [identifier for identifier in evidence_ids if identifier in active_evidence]
        if {premise, dependent} - active or not available:
            if rule < 5 or (premise, dependent) not in dropped_dependencies:
                record_drop(premise, dependent, 'dependency', evidence_ids)
            continue
        while f'premise-{next_id}' in used_ids:
            next_id += 1
        links.append({'id': f'premise-{next_id}', 'from_claim_id': premise, 'to_claim_id': dependent,
                      'kind': 'dependency', 'spec': 'structural:weak:outward',
                      'reason': f'Evidence {", ".join(available)} records {premise} as a premise for {dependent}.',
                      'uncertainty': {'class': 'high', 'score': 3,
                                      'rationale': 'The evidence premise has no separate relationship assessment.'},
                      'evidence_ids': available})
        next_id += 1

    empty_reason = None
    if len(active) > 1 and not links:
        empty_reason = ('All recorded claim relationships were excluded during verification.' if dropped else
                        'The audited research recorded no relationships between distinct claims.')
    return links, {'empty_reason': empty_reason, 'dropped_links': dropped}


def relationship_omissions(payload, proposed, responses, audit):
    """Preserve each recorded relationship unless it was retired or identified for repair."""
    revisions = {i: row for i, row in responses.items() if row['action'] == 'revise'}
    parents = {child: parent for parent, row in revisions.items() for child in row['replacement_claim_ids']}
    retained = {parents.get(claim['id'], claim['id']) for claim in proposed['claims']}
    link_repairs, premise_repairs = defaultdict(set), defaultdict(set)
    for check in audit.get('claim_checks', []):
        claim_id = check['claim_id']
        if (check.get('assessment') != 'correction_needed'
                or 'claim_relationship' not in check.get('issue_types', [])
                or not revisions.get(claim_id, {}).get('passage_ids')):
            continue
        for repair in check.get('relationship_repairs', []):
            if 'claim_link_id' in repair:
                link_repairs[repair['claim_link_id']].add(claim_id)
            else:
                premise_repairs[repair['evidence_id'], repair['premise_claim_id']].add(claim_id)

    def endpoints(link):
        return link['from_claim_id'], link['to_claim_id']

    old_links = payload.get('claim_links') or []
    links = {link['id']: link for link in proposed['claim_links']}
    surviving_links = []
    evidence_claims = defaultdict(set)
    for claim in payload['claims']:
        for identifier in claim.get('evidence_ids', []):
            evidence_claims[identifier].add(claim['id'])
    for row in old_links:
        source, target = endpoints(row)
        for identifier in row.get('evidence_ids', []):
            evidence_claims[identifier].update((source, target))
        replacement = links.get(row['id'])
        if (replacement and replacement['kind'] == row['kind']
                and tuple(parents.get(i, i) for i in endpoints(replacement)) == (source, target)):
            surviving_links.append(row)
        elif {source, target} <= retained and link_repairs[row['id']].isdisjoint((source, target)):
            yield f'{row["kind"]} {source} → {target} from claim link {row["id"]}'

    def repaired(identifier, premise):
        claims = premise_repairs[identifier, premise]
        return premise in claims or not claims.isdisjoint(evidence_claims[identifier])

    evidence = {row['id']: row for row in proposed['evidence']}
    reported = set()
    for row in payload.get('evidence') or []:
        identifier = row['id']
        if identifier in evidence:
            premises = {parents.get(i, i) for i in evidence[identifier]['premise_claim_ids']}
            for premise in row.get('premise_claim_ids', []):
                if premise in retained and premise not in premises and not repaired(identifier, premise):
                    reported.add((identifier, premise))
                    yield f'premise {premise} from evidence {identifier}'

    # Keep the claim relationship when its underlying evidence is replaced. A removed explicit link
    # no longer binds evidence to its target, and coupling alone creates no directed premise.
    prior = dict(payload, claim_links=surviving_links)
    premises = {tuple(parents.get(i, i) for i in pair) for pair in evidence_premises(proposed)}
    for (source, target), evidence_ids in evidence_premises(prior).items():
        if {source, target} <= retained and (source, target) not in premises:
            missing = [i for i in evidence_ids if (i, source) not in reported and not repaired(i, source)]
            if missing:
                yield f'premise {source} → {target} from evidence {", ".join(missing)}'


def bound_records(payload):
    """Each claim with every record it relies on, keyed by claim ID.

    Its claim links and their evidence, its evidence, its study results, the syntheses that list it and the results
    they pool, the studies of those results and syntheses, the references these cite and its premise claims. A
    synthesis that does not list the claim is not among them, as for changed_records.
    """
    pooled, dependencies = pooled_results(payload, every_synthesis=True), claim_dependencies(payload)
    return {c.get('id'): claim_records(payload, c, pooled, dependencies) for c in payload.get('claims') or []}


def claim_records(payload, claim, pooled, dependencies):
    """One claim's bound records, given pooled_results with every_synthesis and claim_dependencies of the payload."""
    identifier = claim.get('id')
    links = [link for link in payload.get('claim_links') or []
             if identifier in (link.get('from_claim_id'), link.get('to_claim_id'))]
    evidence_ids = {*(claim.get('evidence_ids') or []), *(i for link in links for i in link.get('evidence_ids') or [])}
    evidence = [e for e in payload.get('evidence') or [] if e.get('id') in evidence_ids]
    result_ids = {*(claim.get('study_result_ids') or []), *pooled.get(identifier, set())}
    syntheses = [s for s in payload.get('syntheses') or [] if identifier in (s.get('claim_ids') or [])]
    result_ids.update(i for s in syntheses for i in s.get('study_result_ids') or [])
    results = [r for r in payload.get('study_results') or [] if r.get('id') in result_ids]
    study_ids = {r.get('study_id') for r in results} | {i for s in syntheses for i in s.get('study_ids') or []}
    studies = [s for s in payload.get('studies') or [] if s.get('id') in study_ids]
    cited = {i for row in (*evidence, *results, *studies, *syntheses) for i in row.get('reference_ids') or []}
    premises = dependencies.get(identifier, set())
    return {'claim': claim, 'evidence': evidence, 'study_results': results, 'syntheses': syntheses, 'studies': studies,
            'references': [r for r in payload.get('references') or [] if r.get('id') in cited], 'claim_links': links,
            'premises': [c for c in payload.get('claims') or [] if c.get('id') in premises]}


def audited_rounds(history):
    """Each recorded audit round with the payload it checked."""
    checked = None
    for entry in history:
        if entry.get('kind') in ('research', 'correction') and isinstance(entry.get('payload'), dict):
            checked = entry['payload']
        elif entry.get('kind') == 'audit' and isinstance(entry.get('audit'), dict) and checked is not None:
            yield entry['round'], checked, entry['audit']


def links_only(check):
    """The audit faults only the records between claims: claim_relationship is its one substantive issue type.

    Wording and split cues are set aside as for a supported claim; a citation presentation issue is not, since a
    supported claim carrying one is checked against its linked source editions and has its source date hidden.
    """
    cues = set(protocol.PRESENTATION_ISSUE_TYPES) - set(protocol.CITATION_PRESENTATION_ISSUE_TYPES)
    kinds = set(check.get('issue_types') or []) - cues
    return check.get('assessment') == 'correction_needed' and kinds == {'claim_relationship'}


def final_round_findings(payload, audit, history, flagged):
    """Claims served with the final audit's open objection when the round limit leaves no correction round.

    A claim qualifies when the final audit faults only its links to other claims, raises no material finding,
    record check, structural block or failed independence requirement against it, and an earlier audit judged it
    supported with the claim and every record it relies on (see bound_records) unchanged since. Each audit's
    independence requirement is judged on its own, by the final audit's evidence checks. The premise projection still
    decides whether it is served.
    """
    rounds = list(audited_rounds(history))
    if not rounds or rounds[-1][2] != audit or blocking_issues(payload):
        return []
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    scoped = claim_issues(payload, audit)
    named = {i for f in audit.get('findings', []) if f.get('severity') == 'material' for i in f.get('claim_ids') or []}
    named.update(i for r in payload.get('claim_review_checks') or [] if r.get('blocking') for i in r['claim_ids'])
    found, bound, earlier_bound = [], bound_records(payload), {}
    for claim in payload.get('claims', []):
        identifier, check = claim['id'], checks.get(claim['id'], {})
        if (identifier not in flagged or identifier in named or scoped.get(identifier) or not links_only(check)
                or not audit_validation.current(payload, claim, check, audit=audit)):
            continue
        for number, checked, _ in rounds[:-1]:
            if number not in earlier_bound:
                earlier_bound[number] = bound_records(checked)
        def holds(required, claim=claim):
            return not (required and audit_validation.independence_issues(payload, claim, audit, required))
        rows = [(number, row) for number, checked, earlier in rounds[:-1]
                for row in earlier.get('claim_checks', []) if row.get('claim_id') == identifier
                and row.get('assessment') == 'supported' and earlier_bound[number].get(identifier) == bound[identifier]
                and audit_validation.current(checked, claim, row, audit=earlier)
                and holds(row.get('independence_evidence_ids'))]
        if rows and holds(check.get('independence_evidence_ids')):
            found.append({'claim_id': identifier, 'supported_audit_round': rows[-1][0],
                          'final_audit_round': rounds[-1][0], 'issue_types': list(check.get('issue_types', [])),
                          'reason': check.get('reason', '')})
    return found


def targets(payload, audit, *, every_synthesis=False, named=None):
    known = {c['id'] for c in payload.get('claims', [])}
    selected = {c['claim_id'] for c in audit.get('claim_checks', []) if c.get('assessment') != 'supported'}
    selected.update(known - {c['claim_id'] for c in audit.get('claim_checks', [])})
    for finding in audit.get('findings', []):
        if finding.get('severity') == 'material':
            # Unknown or absent IDs never widen a finding to every claim; see run_findings.
            selected.update(set(finding.get('claim_ids') or []) & known)
    if blocking_issues(payload):
        selected.update(known)
    selected.update(identifier for identifier, issues in
                    claim_issues(payload, audit, every_synthesis=every_synthesis, named=named).items() if issues)
    selected.update(i for r in (payload.get('claim_review_checks') or []) if r.get('blocking') for i in r['claim_ids'])
    return [c['id'] for c in payload.get('claims', []) if c['id'] in selected]


def apply(payload, audit, response, *, investigation=None):
    """Require explicit lineage for every rewrite, split or withdrawal.

    A rejection names every problem with its claim and passage IDs, so one retry can fix them all.
    """
    # Report missing decisions alongside other defects once the records are safe to inspect.
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(protocol.saved_schema(schema(minimum_responses=0, investigation=investigation))).iter_errors(response))
    if error is not None:
        raise ValueError('Correction response does not match its schema at '
                         + ('/'.join(map(str, error.absolute_path)) or 'the top level') + ': ' + error.message[:300])
    old = {c['id']: c for c in payload['claims']}
    proposed = deepcopy(response['investigation'])
    new = {c['id']: c for c in proposed['claims']}
    problems = []
    def named(text, identifiers):
        if identifiers:
            problems.append(text + ': ' + ', '.join(identifiers))
    named('executive summary paragraphs without claim IDs',
          [str(index) for index, paragraph in enumerate(proposed['executive_summary'], 1) if not paragraph['claim_ids']])
    for index, paragraph in enumerate(proposed['executive_summary'], 1):
        named(f'executive summary paragraph {index} references missing claims',
              sorted(set(paragraph['claim_ids']) - new.keys()))
    named('claim IDs used more than once', sorted({i for claims in (payload['claims'], proposed['claims'])
                                                  for i, n in Counter(c['id'] for c in claims).items() if n > 1}))
    counts = Counter(r['claim_id'] for r in response['responses'])
    named('more than one response for', sorted(i for i, n in counts.items() if n > 1))
    named('responses name claims that do not exist', sorted(counts.keys() - old.keys()))
    unanswered = [i for i in targets(payload, audit) if i not in counts]
    if not counts and not unanswered:
        problems.append('at least one claim decision is required')
    named('flagged claims without a response', unanswered)
    responses = {r['claim_id']: r for r in response['responses'] if r['claim_id'] in old}
    passages = {p['id'] for e in payload.get('evidence', []) for p in e.get('verbatims', [])}
    # The caller supplies all canonical IDs for source-based disputes/revisions.
    passages.update(payload.get('canonical_passage_ids', []))
    owned, withdrawn = Counter(), []
    for identifier, record in responses.items():
        if not record['reason'].strip():
            problems.append(identifier + ' gives no reason')
        named(identifier + ' cites passage IDs that are not source passages of this run',
              [p for p in record['passage_ids'] if p not in passages])
        replacements = record['replacement_claim_ids']
        if len(set(replacements)) != len(replacements):
            problems.append(identifier + ' repeats a replacement ID')
        if record['action'] == 'withdraw':
            if replacements or identifier in new:
                problems.append(identifier + ' is withdrawn but stays active or names replacements')
            withdrawn.append({'claim': deepcopy(old[identifier]), 'reason': record['reason'], 'status': 'withdrawn',
                'evidence': [deepcopy(e) for e in payload.get('evidence', []) if e['id'] in old[identifier].get('evidence_ids', [])],
                'study_results': [deepcopy(r) for r in payload.get('study_results', []) if r['id'] in old[identifier].get('study_result_ids', [])],
                'final_check': next((deepcopy(c) for c in audit.get('claim_checks', []) if c['claim_id'] == identifier), {})})
        elif record['action'] == 'dispute':
            if replacements or new.get(identifier) != old[identifier] or not record['passage_ids']:
                problems.append(identifier + ' is disputed, so it must stay unchanged, name no replacements and cite source passages')
        else:
            if not replacements or any(i not in new or i in old and i != identifier for i in replacements):
                problems.append(identifier + ' is revised, so it must name its replacement claims in the proposed '
                                'investigation without taking another claim ID')
            if identifier in new and identifier not in replacements:
                problems.append(identifier + ' is revised and stays active, so it must name itself as a replacement')
            owned.update(replacements)
    named('replacement claims with more than one parent', sorted(i for i, n in owned.items() if n != 1))
    named('changed or removed claims without a response', [i for i, c in old.items() if new.get(i) != c and i not in responses])
    named('new claims without a revision parent', sorted(i for i in new.keys() - old.keys() if i not in owned))
    named('recorded relationships missing from the proposed investigation',
          list(relationship_omissions(payload, proposed, responses, audit)))
    if problems:
        raise ValueError('Correction response rejected: ' + '; '.join(problems))
    return proposed, withdrawn


def listed(paths, shown=5):
    return ', '.join(paths[:shown]) + (f' and {len(paths) - shown} more' if len(paths) > shown else '')


def pending_correction_text(pending, served=()):
    """The round-limit note naming the pending claims, which of them stay withheld and which are served."""
    carried = list(dict.fromkeys(r.get('claim_id') for r in served))
    withheld = [i for i in pending['claim_ids'] if i not in carried]
    text = (f"Correction round limit reached ({pending['round_limit']}). "
            f"Pending claim IDs from audit round {pending['audit_round']}: {', '.join(pending['claim_ids'])}.")
    if withheld:
        text += (f" {', '.join(withheld) if carried else 'They'} remain withheld with their last findings until cleared"
                 " by an independent audit.")
    if carried:
        text += (f" {', '.join(carried)} {'is' if len(carried) == 1 else 'are'} served with the final audit's open"
                 " finding: an earlier audit supported each, it is unchanged since, and the final audit faulted only"
                 " its links to other claims.")
    return text


def final_round_finding_text(row):
    """The answer and export line for a claim served with the final audit's open objection."""
    supported, final = row.get('supported_audit_round'), row.get('final_audit_round')
    return (f"Served with an open final-round audit finding: {row.get('claim_id')} (supported in "
            f"{'an earlier audit round' if supported is None else f'audit round {supported}'}, unchanged since; "
            f"{'the final audit' if final is None else f'audit round {final}'} faulted only its links to other claims)"
            f": {row.get('reason') or 'no reason recorded'}")


def changed_sources(payload, changed):
    """The IDs of the references whose own files changed, or None when a changed path is no file a reference names:
    its original, its canonical text, its passages or its download receipt."""
    files = {}
    for reference in payload.get('references') or []:
        if isinstance(reference, dict) and isinstance(reference.get('id'), str):
            identifier = reference['id']
            for path in (reference.get('file'), reference.get('text_file'), f'passages/{identifier}.jsonl',
                         f'download-receipts/{identifier}.json'):
                if isinstance(path, str) and path.split('/', 1)[0] in SOURCE_TREES:
                    files[path] = identifier
    if any(path not in files for path in changed):
        return None
    return {files[path] for path in changed}


def _verbatims(row):
    fields = (row.get('fields') or {}).values()
    return [*(row.get('verbatims') or []), *(v for f in fields if isinstance(f, dict) for v in f.get('verbatims') or [])]


def changed_records(payload, changed, audit=None, premise_audits=()):
    """The claims, evidence and study results bound to the changed sources, or None when a change names no source.
    A claim is bound through its evidence, its study results, a dependency link's evidence, a synthesis it states, or
    a supporting or premise check that inspected one of those sources or a passage whose source is not recorded."""
    sources = changed_sources(payload, changed)
    if sources is None:
        return None
    rows = [*(payload.get('evidence') or []), *(payload.get('study_results') or [])]
    passages = {v.get('id'): v.get('reference_id') for row in rows for v in _verbatims(row)}
    def bound(row):
        return bool(sources & (set(row.get('reference_ids') or []) | {v.get('reference_id') for v in _verbatims(row)}))
    evidence = {e['id'] for e in payload.get('evidence') or [] if bound(e)}
    results = {r['id'] for r in payload.get('study_results') or [] if bound(r)}
    claims = {c['id'] for c in payload.get('claims') or []
              if evidence & set(c.get('evidence_ids') or []) or results & set(c.get('study_result_ids') or [])}
    claims.update(link.get('to_claim_id') for link in payload.get('claim_links') or []
                  if link.get('kind') == 'dependency' and evidence & set(link.get('evidence_ids') or []))
    claims.update(identifier for record in payload.get('syntheses') or [] if results & set(record.get('study_result_ids') or [])
                  for identifier in record.get('claim_ids') or [])
    def inspected(check):
        return bool(sources & set(check.get('reference_ids') or [])) or any(
            passages.get(p) in sources or p not in passages for p in check.get('passage_ids') or [])
    checks = [*((audit or {}).get('claim_checks') or []), *(c for batch in premise_audits for c in batch.get('checks') or [])]
    claims.update(check.get('claim_id') for check in checks if isinstance(check, dict) and inspected(check))
    return {'claims': claims, 'evidence': evidence, 'study_results': results}


def _changed(verification):
    stopped = verification.get('stopped') or {}
    if not stopped.get('changed_inputs') or stopped.get('inputs_restored'):
        return None
    return stopped['changed_inputs']


def changed_scope(verification, payload, audit=None):
    """Claims withheld for changed protected inputs: None when every claim is, under the rule the run was finalized with."""
    changed = _changed(verification)
    if not changed:
        return set()
    if verification.get('changed_inputs_rule') != CHANGED_INPUTS_RULE:
        return None
    found = changed_records(payload, changed, audit, verification.get('premise_audits') or [])
    return None if found is None else found['claims']


def changed_exclusions(verification, payload, audit=None):
    """The evidence and study result IDs the active output leaves out for changed protected inputs: those bound to the
    changed sources, every one when a change names no source, and none on runs finalized before the rule."""
    changed = _changed(verification)
    if not changed or verification.get('changed_inputs_rule') != CHANGED_INPUTS_RULE:
        return set(), set()
    found = changed_records(payload, changed, audit, verification.get('premise_audits') or [])
    if found is None:
        return {e['id'] for e in payload.get('evidence') or []}, {r['id'] for r in payload.get('study_results') or []}
    return found['evidence'], found['study_results']


def stopped_text(verification):
    """How a stopped verification left the claims, as reports and exports state it."""
    stopped = verification.get('stopped')
    if not stopped:  # Finalized before verification.stopped was recorded, when a stop withheld every claim.
        return 'Verification stopped: ' + str(verification['failure']) + '. Every claim was withheld; working sources are kept.'
    changed = stopped.get('changed_inputs', [])
    kept = ('No audit completed, so every claim was withheld.' if stopped['audit_round'] is None else
            f"Only claims audit round {stopped['audit_round']} passed, unchanged since, stay active; every other claim was withheld.")
    if changed:
        if stopped.get('inputs_restored'):
            kept = (f"Protected inputs changed ({', '.join(changed)}). The writer is unverified. "
                    'Canary restored them and rejected the round. ' + kept)
        elif verification.get('changed_inputs_rule') == CHANGED_INPUTS_RULE and verification.get('changed_inputs_traced'):
            kept = (f"Protected inputs changed ({listed(changed)}). The writer is unverified. Claims bound to those sources "
                    'were withheld. ' + kept)
        else:
            kept = f"Protected inputs changed ({listed(changed)}). The writer is unverified. Every claim was withheld."
    return (f"Verification stopped: {verification['failure']}. {stopped['kind'].capitalize()} round {stopped['round']} "
            f"did not finish. {kept} Working sources are kept.")


def problem(payload, audit, response, *, investigation=None):
    """Why apply() would reject this response, or None."""
    try:
        apply(payload, audit, response, investigation=investigation)
    except ValueError as error:
        return str(error)
    return None


def supported_summary(subject, supported, round_index):
    """Project paragraphs individually and record their positions in the original summary."""
    kept, notes = [], []
    rows = subject.get('executive_summary')
    for index, row in enumerate(rows if isinstance(rows, list) else [], 1):
        text = row.get('text') if isinstance(row, dict) else None
        ids = row.get('claim_ids') if isinstance(row, dict) else None
        if not isinstance(text, str) or not text.strip():
            reason = 'No paragraph text was recorded.'
        elif not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids):
            reason = 'The paragraph lacks valid claim IDs.'
        elif missing := list(dict.fromkeys(i for i in ids if i not in supported)):
            reason = f"Claims {', '.join(missing)} lack unchanged support for this paragraph."
        else:
            kept.append(row)
            continue
        location = f' (audit round {round_index})' if round_index is not None else ''
        notes.append(f'Summary paragraph {index}{location} omitted. {reason}')
    return kept, notes


def claim_dependencies(payload):
    dependencies = {c['id']: set() for c in payload.get('claims', [])}
    for premise, dependent in evidence_premises(payload):
        if dependent in dependencies:
            dependencies[dependent].add(premise)
    for link in payload.get('claim_links') or []:
        if link.get('kind') == 'dependency' and link.get('to_claim_id') in dependencies:
            dependencies[link['to_claim_id']].add(link.get('from_claim_id'))
    return dependencies


def claim_projection(payload, checks, flagged, *, audit, blocked=False, premise_audits=(), close=True, carried=()):
    """Replay the independent premise checks in dependency order.

    Claims in carried are served with the final audit's open objection; they count as available premises.
    """
    eligible_ids = {c['id'] for c in payload.get('claims', []) if not blocked and (c['id'] in carried
        or c['id'] not in flagged and checks.get(c['id'], {}).get('assessment') == 'supported'
        and audit_validation.current(payload, c, checks[c['id']], audit=audit))}
    dependencies = claim_dependencies(payload)
    decisions = {}
    batches = iter(premise_audits)
    while True:
        pending = {identifier: sorted(premises - eligible_ids)
                   for identifier, premises in dependencies.items()
                   if identifier in eligible_ids and premises - eligible_ids
                   and premises - eligible_ids != set(decisions.get(identifier, {}).get('excluded_premise_ids', []))}
        if not pending:
            break
        requested = pending.copy()
        # A partial reply keeps this set of premise exclusions fixed for the next attempt.
        for batch in batches:
            for identifier, missing in list(pending.items()):
                check = next((c for c in batch['checks'] if c['claim_id'] == identifier), {})
                if audit_validation.current_premise_check(check, checks[identifier], missing):
                    decisions[identifier] = check
                    del pending[identifier]
            if not batch.get('pending_checks'):
                break
        else:
            if not close:
                break
        for identifier in requested:
            if identifier in pending:
                decisions.pop(identifier, None)
            if decisions.get(identifier, {}).get('assessment') != 'supported':
                eligible_ids.remove(identifier)
    return eligible_ids, dependencies, decisions, pending


def premise_reason(check):
    labels = {'supported': 'Independent audit judged the claim to stand without',
              'needs_premise': 'Independent audit judged the claim to need',
              'unresolved': 'Independent audit could not establish support without',
              'not_checked': 'No valid independent audit established support without'}
    return (labels[check['assessment']] + ' premise claims ' + ', '.join(check['excluded_premise_ids'])
            + '. ' + check['reason'])


def carry_checkpoint_summary(proposed, history, audit_round, *, premise_audits=(), served=None):
    """Return omitted checkpoint prose to the new audit if its cited claims have not changed.

    served is the claims the checkpoint's answer served, as recorded; prose citing only those was served with them.
    Without it, as for a pause saved before it was kept, the checkpoint's projection is replayed.
    """
    checkpoint = next((r['payload'] for r in reversed(history) if r['round'] == audit_round
                       and r['kind'] in ('research', 'correction') and isinstance(r.get('payload'), dict)), None)
    audit = next((r['audit'] for r in reversed(history) if r['round'] == audit_round
                  and r['kind'] == 'audit' and isinstance(r.get('audit'), dict)), {})
    if checkpoint is None or audit.get('snapshot_sha256') != audit_validation.snapshot(checkpoint, audit=audit):
        return proposed, {}
    original_claims = {c['id']: c for c in checkpoint['claims']}
    current_claims = {c['id']: c for c in proposed['claims']}
    checks = {c['claim_id']: c for c in audit['claim_checks']}
    prior_support = set(served) if served is not None else claim_projection(
        checkpoint, checks, set(targets(checkpoint, audit)), audit=audit, premise_audits=premise_audits)[0]
    valid, _ = supported_summary(checkpoint, original_claims, audit_round)
    summary = list(proposed['executive_summary'])
    seen = {(row['text'], frozenset(row['claim_ids'])) for row in summary}
    added, omitted = [], []
    for index, row in enumerate(checkpoint.get('executive_summary') or [], 1):
        if row not in valid:
            continue
        ids = frozenset(row['claim_ids'])
        key = (row['text'], ids)
        if ids <= prior_support or key in seen:
            continue
        changed = sorted(i for i in ids if current_claims.get(i) != original_claims[i])
        if changed:
            omitted.append(f"Checkpoint summary paragraph {index} (audit round {audit_round}) omitted. "
                           f"Linked claims changed or were removed ({', '.join(changed)}).")
            continue
        summary.append(row)
        seen.add(key)
        added.append({'checkpoint_paragraph': index, 'audit_paragraph': len(summary)})
    if not added and not omitted:
        return proposed, {}
    return dict(proposed, executive_summary=summary), {'audit_round': audit_round, 'added': added, 'omitted': omitted}


def project_summary(payload, audit, history, active):
    """Prefer the final completed audit's subject, then eligible prose from an earlier audit."""
    subjects = {r['round']: r for r in history
                if r['kind'] in ('research', 'correction') and isinstance(r.get('payload'), dict)}
    audits = [(r['round'], r['audit']) for r in reversed(history)
              if r['kind'] == 'audit' and isinstance(r.get('audit'), dict)]
    final_round = next((number for number, reviewed in audits if reviewed == audit), None)
    current = {c['id']: c for c in payload.get('claims', []) if c['id'] in active}

    def unchanged(subject):
        return {c['id']: c for c in subject.get('claims', []) if current.get(c['id']) == c}

    record = subjects.get(final_round, {})
    subject = record.get('payload', payload)
    paragraphs, notes = (supported_summary(subject, unchanged(subject), final_round)
        if audit_validation.snapshot(subject, audit=audit) == audit.get('snapshot_sha256') else ([], []))
    carryover = record.get('summary_carryover')
    if isinstance(carryover, dict):
        omitted, added = carryover.get('omitted'), carryover.get('added')
        if isinstance(omitted, list):
            notes.extend(note for note in omitted if isinstance(note, str))
        if paragraphs and isinstance(added, list):
            rows = subject['executive_summary']
            for entry in added:
                if not isinstance(entry, dict):
                    continue
                index, prior_index = entry.get('audit_paragraph'), entry.get('checkpoint_paragraph')
                if (type(index) is int and type(prior_index) is int and type(carryover.get('audit_round')) is int
                        and 1 <= index <= len(rows) and rows[index - 1] in paragraphs):
                    notes.append(f"Checkpoint summary paragraph {prior_index} "
                                 f"(audit round {carryover['audit_round']}) restored after audit round {final_round}.")
    if paragraphs:
        return paragraphs, notes
    if current and final_round is not None:
        for number, earlier in audits:
            if number >= final_round or number not in subjects:
                continue
            subject = subjects[number]['payload']
            candidates = unchanged(subject)
            if (audit.get('standard_version', 1) >= 2 > earlier.get('standard_version', 1)
                    or earlier.get('snapshot_sha256') != audit_validation.snapshot(subject, audit=earlier)):
                continue
            flagged = set(targets(subject, earlier))
            supported = {check['claim_id'] for check in earlier['claim_checks']
                         if check['claim_id'] in candidates and check['claim_id'] not in flagged
                         and audit_validation.current(subject, candidates[check['claim_id']], check, audit=earlier)}
            paragraphs, omitted = supported_summary(subject, supported, number)
            notes.extend(omitted)
            if paragraphs:
                notes.append(f'Using summary paragraphs from audit round {number} whose linked claims remain supported.')
                return paragraphs, notes
    notes.append('Answer pending. No summary paragraph rests only on supported claims.')
    return [], notes


def finalize(payload, audit, history, withdrawn=(), *, failure=None, stopped=None, premise_audits=(), pending=None,
             final_round_rule=FINAL_ROUND_RULE, continued_from=None):
    """Keep failed claims visible, while closing the active graph over supported claims.

    A stopped verification (failure, and where it stopped) keeps the claims the last completed audit passed,
    unchanged since; nothing from the stopped session is accepted. Changed protected inputs block the
    projection unless the worker restored the audited inputs. When the round limit leaves claims pending, the
    final-round rule serves those the final audit faults only for their links to other claims, with the
    objection recorded; a replay passes the rule its run was finalized with, or None. A continued run passes the
    round it continued from, which is recorded before the result is verified.
    """
    original = deepcopy(payload)
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    flagged = set(targets(payload, audit))
    accepted, withheld = [], deepcopy(list(withdrawn))
    mechanical_issues = blocking_issues(payload)
    scoped_issues = claim_issues(payload, audit)
    changed = stopped.get('changed_inputs') if failure and stopped and not stopped.get('inputs_restored') else None
    records = changed_records(payload, changed, audit, premise_audits) if changed else None
    touched = (None if records is None else records['claims']) if changed else set()
    rule_applies = bool(pending) and not failure and final_round_rule == FINAL_ROUND_RULE
    open_findings = final_round_findings(payload, audit, history, flagged) if rule_applies else []
    eligible_ids, dependencies, premise_checks, _ = claim_projection(
        payload, checks, flagged | (touched or set()), audit=audit, blocked=bool(mechanical_issues) or touched is None,
        premise_audits=premise_audits, carried={r['claim_id'] for r in open_findings})
    open_findings = [r for r in open_findings if r['claim_id'] in eligible_ids]
    rule = SYNTHESIS_PROJECTION if premise_audits else PROJECTION
    pending_premises = {check['claim_id']: check['reason']
                        for check in (premise_audits[-1].get('pending_checks', []) if premise_audits else [])}
    for claim in payload.get('claims', []):
        check = checks.get(claim['id'], {})
        eligible = claim['id'] in eligible_ids
        if eligible:
            accepted.append(deepcopy(audit_validation.projected_claim(claim, check)))
        else:
            material = [f.get('description', '') for f in audit.get('findings', []) if f.get('severity') == 'material'
                and claim['id'] in (f.get('claim_ids') or [])]
            reason = (('Protected inputs changed after the last completed audit: ' + listed(changed)
                       if changed and (touched is None or claim['id'] in touched) else None)
                or ('Source binding checks failed: ' + '; '.join(mechanical_issues) if mechanical_issues else None)
                or ('Claim record checks failed: ' + '; '.join(scoped_issues[claim['id']]) if scoped_issues.get(claim['id']) else None)
                or ('Material finding remains: ' + '; '.join(material) if material else None)
                or (premise_reason(premise_checks[claim['id']]) if claim['id'] in premise_checks else None)
                or ('Premise verification pending. ' + pending_premises[claim['id']] if claim['id'] in pending_premises else None)
                or (check.get('reason') if rule >= PREMISE_PROJECTION and check.get('assessment') != 'supported' else None)
                or ('Depends on withheld or unknown premise claims: ' + ', '.join(sorted(dependencies[claim['id']] - eligible_ids)) if dependencies[claim['id']] - eligible_ids else None)
                or (check.get('reason') if check.get('assessment') != 'supported' else None)
                or ('No completed audit checked this claim' if not check else None)
                or 'The claim verdict is stale or a claim record check failed')
            if failure:
                reason = 'Verification stopped (' + failure + '). ' + reason
            withheld.append({'claim': deepcopy(claim), 'status': 'withheld',
                'reason': reason, 'final_check': deepcopy(check),
                'evidence': [deepcopy(e) for e in payload.get('evidence', []) if e['id'] in claim.get('evidence_ids', [])],
                'study_results': [deepcopy(r) for r in payload.get('study_results', []) if r['id'] in claim.get('study_result_ids', [])]})
    active = {c['id'] for c in accepted}
    scoped = {issue for issues in scoped_issues.values() for issue in issues}
    scoped.update(audit_validation.passage_issues(payload).values())
    accounting = list(study_accounting_scopes(payload, audit))
    _, affected_evidence, affected_results = study_accounting_effects(payload, audit)
    if changed:
        affected_evidence = affected_evidence | ({e['id'] for e in payload.get('evidence', [])} if records is None else records['evidence'])
        affected_results = affected_results | ({r['id'] for r in payload.get('study_results', [])} if records is None
                                               else records['study_results'])
    # Entire shared snapshots were audited. Keep the basis for verifiable hashes after filtering.
    final = deepcopy(payload)
    final.update(claims=accepted, withheld_claims=withheld, claim_revisions=deepcopy(history),
        independent_audit=deepcopy(audit), verification={'version': VERSION, 'projection_version': rule,
            **({'study_accounting_rule': NAMED_CLAIMS} if named_rule(audit) else {}),
            **({'premise_audits': deepcopy(premise_audits)} if premise_audits else {}),
            'audit_basis': {**{k: original.get(k) for k in audit_validation.SNAPSHOT_FIELDS},
                            **{k: original[k] for k in audit_validation.RECORDED_FIELDS if k in original},
                            **({'replay_study_accounting': True} if original.get('replay_study_accounting') else {})},
            'candidate_claims': len(payload.get('claims', [])) + len(withdrawn),
            'supported_claims': len(accepted), 'withheld_claims': len(withheld),
            'withheld_share': len(withheld)/(len(accepted)+len(withheld)) if accepted or withheld else 0,
            'correction_rounds': sum(h.get('kind') == 'correction' for h in history),
            'audit_complete': audit.get('audit_complete', False), 'failure': failure,
            **({'stopped': deepcopy(stopped)} if failure and stopped else {}),
            **({'changed_inputs_rule': CHANGED_INPUTS_RULE, 'changed_inputs_traced': touched is not None} if changed else {}),
            **({'pending_correction': deepcopy(pending)} if pending else {}),
            **({'continued_from': deepcopy(continued_from)} if continued_from else {}),
            **({'final_round_rule': FINAL_ROUND_RULE, 'final_round_findings': open_findings} if rule_applies else {}),
            'run_issues': [issue for issue in (payload.get('mechanical_audit') or {}).get('issues', [])
                           if issue not in mechanical_issues and issue not in scoped],
            'run_findings': run_findings(payload, audit),
            **({'study_accounting_issues': [message for message, _ in accounting]} if accounting else {}),
            **({'study_accounting_scoped': True} if accounting and all(scope is not None for _, scope in accounting) else {})})
    # Evidence and study results excluded from the active graph remain in the retained research.
    final['evidence'] = projected_evidence(payload, active, withdrawn, premise_checks=premise_checks, excluded=affected_evidence)
    active_evidence = {e['id'] for e in final['evidence']}
    final['withheld_evidence'] = [e for e in payload.get('evidence', []) if e['id'] not in active_evidence]
    final['study_results'] = projected_results(payload, active, withdrawn, excluded=affected_results,
                                               pooled=named_rule(audit))
    final['withheld_study_results'] = [r for r in payload.get('study_results', []) if r not in final['study_results']]
    summary, notes = project_summary(payload, audit, history, active)
    final['executive_summary'] = deepcopy(summary)
    if notes:
        final['verification']['summary_notes'] = notes
    for name in ('contradictions', 'gaps', 'residue'):
        for record in final.get(name, []):
            removed = [i for i in record.get('claim_ids', []) if i not in active]
            record['claim_ids'] = [i for i in record.get('claim_ids', []) if i in active]
            if removed:
                record['withheld_claim_ids'] = removed
            missing = [i for i in record.get('evidence_ids', []) if i not in active_evidence]
            record['evidence_ids'] = [i for i in record.get('evidence_ids', []) if i in active_evidence]
            if missing:
                record['withheld_evidence_ids'] = missing
    final['claim_links'], final['verification']['claim_graph'] = project_claim_graph(
        payload, active, active_evidence, rule=rule, premise_checks=premise_checks)
    from .revision_artifacts import inventory
    final['history_manifest'] = inventory(history)
    final['research_status'] = 'verified_research_with_withheld_claims'
    verify_final(final)
    return final


def audit_basis(payload):
    """Validate final content against its audited basis without inventing a new verdict."""
    basis = payload.get('verification', {}).get('audit_basis')
    if not isinstance(basis, dict):
        return payload
    # Reinsert only the exact records filtered by finalization, never new or edited facts.
    current = deepcopy(basis)
    active = {c['id']: c for c in payload.get('claims', [])}
    known = {c['id'] for c in basis.get('claims', [])}
    withheld = {r['claim']['id'] for r in payload.get('withheld_claims', [])}
    withdrawn = [r for r in payload.get('withheld_claims', []) if r.get('status') == 'withdrawn']
    rule = projection(payload)
    audit = payload.get('independent_audit', {})
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    _, affected_evidence, affected_results = study_accounting_effects(basis, audit)
    changed_evidence, changed_results = changed_exclusions(payload.get('verification', {}), basis, audit)
    affected_evidence, affected_results = affected_evidence | changed_evidence, affected_results | changed_results
    premise_checks = {}
    if rule >= PREMISE_PROJECTION:
        _, _, premise_checks, _ = recorded_premise_projection(payload, basis)
    current['claims'] = []
    for claim in basis.get('claims', []):
        identifier = claim['id']
        delivered = active.get(identifier, claim)
        projected = audit_validation.projected_claim(claim, checks.get(identifier, {}))
        current['claims'].append(claim if delivered == projected else delivered)
    current['claims'].extend(c for identifier, c in active.items() if identifier not in known)
    if known - active.keys() - withheld:
        current['claims'] = payload.get('claims', [])  # Undocumented removal is not a valid projection.
    for field in (*audit_validation.SNAPSHOT_FIELDS, *audit_validation.RECORDED_FIELDS):
        if field in ('claims', 'executive_summary'):
            continue
        expected = deepcopy(basis.get(field))
        if field == 'evidence':
            expected = projected_evidence(basis, active.keys(), withdrawn, rule, premise_checks=premise_checks,
                                          excluded=affected_evidence)
        elif field == 'study_results' and rule >= 2:
            expected = projected_results(basis, active.keys(), withdrawn, excluded=affected_results,
                                         pooled=named_rule(audit))
        elif field in ('contradictions', 'gaps', 'residue') and isinstance(expected, list):
            for record in expected:
                removed = [i for i in record.get('claim_ids', []) if i not in active]
                record['claim_ids'] = [i for i in record.get('claim_ids', []) if i in active]
                if removed:
                    record['withheld_claim_ids'] = removed
                kept_evidence = {e['id'] for e in payload.get('evidence', [])}
                missing = [i for i in record.get('evidence_ids', []) if i not in kept_evidence]
                record['evidence_ids'] = [i for i in record.get('evidence_ids', []) if i in kept_evidence]
                if missing:
                    record['withheld_evidence_ids'] = missing
        elif field == 'claim_links':
            evidence_ids = {e['id'] for e in payload.get('evidence', [])}
            if rule >= 3:
                expected, _ = project_claim_graph(basis, active.keys(), evidence_ids, rule=rule, premise_checks=premise_checks)
            else:
                expected = [r for r in (expected or []) if r.get('from_claim_id') in active and r.get('to_claim_id') in active
                    and set(r.get('evidence_ids', [])) <= evidence_ids]
        if payload.get(field) != expected:
            current[field] = payload.get(field)
    return current


def recorded_premise_projection(payload, basis):
    """Replay the premise projection under the synthesis rule the served claims were finalized with.

    Rule 6 payloads may have been finalized before 0.34.2, which withheld every claim of a synthesis a study-table
    finding reached; they are replayed under that rule when it gives the served claims. Every other payload, and a
    rule 6 payload neither rule matches, is replayed under the current rule.
    """
    verification = payload['verification']
    audit = payload['independent_audit']
    touched = changed_scope(verification, basis, audit)
    blocked = touched is None
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    served = {c['id'] for c in payload.get('claims', [])}
    carried = final_round_carried(payload, basis, audit)
    found = []
    for every_synthesis in (False, True)[:2 if projection(payload) == PREMISE_PROJECTION else 1]:
        found.append(claim_projection(basis, checks, set(targets(basis, audit, every_synthesis=every_synthesis)) | (touched or set()), audit=audit,
                                      blocked=blocked, premise_audits=verification.get('premise_audits', []),
                                      carried=carried))
        if found[-1][0] == served:
            return found[-1]
    return found[0]


def recorded_final_round_findings(verification):
    """The recorded final-round rows with a claim ID, passing over malformed rows; none without the rule."""
    rows = verification.get('final_round_findings')
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get('claim_id'), str)] \
        if verification.get('final_round_rule') == FINAL_ROUND_RULE and isinstance(rows, list) else []


def final_round_carried(payload, basis, audit):
    """Every claim the recorded final-round rule carries into the premise projection, before premise checks."""
    verification = payload['verification']
    if (verification.get('final_round_rule') != FINAL_ROUND_RULE or not verification.get('pending_correction')
            or verification.get('failure')):
        return set()
    history = payload.get('claim_revisions', [])
    return {r['claim_id'] for r in final_round_findings(basis, audit, history, set(targets(basis, audit)))}


def same_record(recorded, expected):
    """The two records are equal as JSON, so true or 1.0 never stands for the whole number 1."""
    return json.dumps(recorded, sort_keys=True) == json.dumps(expected, sort_keys=True)


def pending_matches(pending, payload, audit, history, first_round=0):
    """The pending correction is exactly the one the writer records: the final audit's round, the round limit that
    reached it from the first round and the claims it flags. A first round that is not a whole number matches
    nothing."""
    rounds = list(audited_rounds(history))
    if not rounds or not isinstance(first_round, int) or isinstance(first_round, bool):
        return False
    last = rounds[-1][0]
    return any(same_record(pending, {'round_limit': last - first_round, 'audit_round': last,
                                     'claim_ids': list(dict.fromkeys(targets(payload, audit, every_synthesis=rule)))})
               for rule in (False, True))


def verify_final(payload):
    if payload.get('verification', {}).get('version') != VERSION:
        raise ValueError('A verified final payload is required')
    basis = audit_basis(payload)
    audit = payload.get('independent_audit', {})
    checks = {c['claim_id']: c for c in audit.get('claim_checks', [])}
    if len(checks) != len(audit.get('claim_checks', [])):
        raise ValueError('Final audit has ambiguous duplicate claim checks')
    claims = payload.get('claims', [])
    active = {c['id'] for c in claims}
    evidence = {e['id']: e for e in payload.get('evidence', [])}
    results = {r['id'] for r in payload.get('study_results', [])}
    _, affected_evidence, affected_results = study_accounting_effects(basis, audit)
    if affected_evidence & evidence.keys() or affected_results & results:
        raise ValueError('Active output retains evidence or study results with unresolved study accounting')
    verification = payload['verification']
    stopped = verification.get('stopped') or {}
    changed = stopped.get('changed_inputs') if verification.get('failure') and not stopped.get('inputs_restored') else None
    snapshot = verification.get('audit_basis') if isinstance(verification.get('audit_basis'), dict) else basis
    recorded = {k: verification[k] for k in ('changed_inputs_rule', 'changed_inputs_traced') if k in verification}
    if recorded and (not changed or recorded.get('changed_inputs_rule') != CHANGED_INPUTS_RULE):
        raise ValueError('The recorded changed-inputs rule differs from the stopped verification')
    if verification.get('changed_inputs_rule') == CHANGED_INPUTS_RULE and (
            verification.get('changed_inputs_traced') is not (changed_sources(snapshot, changed) is not None)):
        raise ValueError('The recorded changed-inputs trace differs from the changed inputs')
    touched = changed_scope(verification, snapshot, audit)
    changed_evidence, changed_results = changed_exclusions(verification, snapshot, audit)
    if changed_evidence & evidence.keys() or changed_results & results:
        raise ValueError('Active output keeps evidence or study results bound to protected inputs changed after the last completed audit')
    affected_evidence, affected_results = affected_evidence | changed_evidence, affected_results | changed_results
    if active and touched is None or active & (touched or set()):
        raise ValueError('Active output keeps a claim bound to protected inputs changed after the last completed audit')
    if verification.get('study_accounting_rule') != (NAMED_CLAIMS if named_rule(audit) else None):
        raise ValueError('The recorded study accounting rule differs from the final audit')
    if verification.get('study_accounting_scoped'):
        accounting = list(study_accounting_scopes(basis, audit))
        if (not accounting or any(scope is None for _, scope in accounting)
                or verification.get('study_accounting_issues') != [message for message, _ in accounting]):
            raise ValueError('Study accounting findings differ from their recorded scope')
    flagged = set(targets(basis, audit))
    rule_name = verification.get('final_round_rule')
    if rule_name not in (None, FINAL_ROUND_RULE) or (rule_name is None and 'final_round_findings' in verification):
        raise ValueError('The recorded final-round rule is unknown or incomplete')
    if rule_name and (not verification.get('pending_correction') or verification.get('failure')
                      or not same_record(verification.get('final_round_findings'), [
                          r for r in final_round_findings(basis, audit, payload.get('claim_revisions', []), flagged)
                          if r['claim_id'] in active])):
        raise ValueError('Claims served with a final-round finding differ from the recorded audits')
    first_round = (verification.get('continued_from') or {}).get('audit_round', 0)
    if rule_name and not pending_matches(verification['pending_correction'], basis, audit,
                                         payload.get('claim_revisions', []), first_round):
        raise ValueError('The recorded pending correction differs from the final audit')
    carried = {r['claim_id'] for r in recorded_final_round_findings(verification)}
    originals = {c['id']: c for c in basis.get('claims', [])}
    if len(active) != len(claims) or len(evidence) != len(payload.get('evidence', [])):
        raise ValueError('Final claims and evidence require unique IDs')
    for claim in claims:
        check = checks.get(claim['id'], {})
        if ((claim['id'] not in carried and (claim['id'] in flagged or check.get('assessment') != 'supported')) or
                not audit_validation.current(basis, claim, check, original=originals.get(claim['id']), audit=audit)):
            raise ValueError('Active claim lacks a current supported audit: ' + claim['id'])
        if not claim.get('evidence_ids') or not set(claim['evidence_ids']) <= evidence.keys():
            raise ValueError('Active claim has missing evidence: ' + claim['id'])
        if claim.get('kind') == 'reported_finding' and not set(claim.get('study_result_ids', [])) & results:
            raise ValueError('Empirical claim has no linked study result: ' + claim['id'])
    if audit.get('standard_version', 1) >= 2:
        expected_summary, _ = project_summary(basis, audit, payload.get('claim_revisions', []), active)
        if payload.get('executive_summary') != expected_summary:
            raise ValueError('Final executive summary differs from its audited projection')
    if evidence.keys() & evidence_issues(basis).keys():
        raise ValueError('Active output retains evidence that failed source binding')
    if results & study_result_issues(basis).keys():
        raise ValueError('Active output retains study results that failed source binding')
    if any(not set(e.get('premise_claim_ids', [])) <= active for e in evidence.values()):
        raise ValueError('Active evidence refers to a withheld premise')
    rule = projection(payload)
    hidden_evidence, hidden_results = withheld_only(basis, active,
        [r for r in payload.get('withheld_claims', []) if r.get('status') == 'withdrawn'], rule=rule,
        pooled=named_rule(audit))
    if rule >= 2 and (hidden_evidence & evidence.keys() or hidden_results & results):
        raise ValueError('Active output keeps evidence or study results used only by withheld claims or dropped links')
    if rule >= 3:
        recorded = payload['verification'].get('audit_basis')
        if not isinstance(recorded, dict):
            raise ValueError('Final claim graph requires its recorded audit basis')
        summary = payload['verification'].get('claim_graph')
        reason = summary.get('empty_reason') if isinstance(summary, dict) else None
        if len(active) > 1 and not payload.get('claim_links') and not reason:
            raise ValueError('Final claim graph is empty without a recorded reason')
        premise_checks = {}
        if rule >= PREMISE_PROJECTION or named_rule(audit):
            expected_active, _, premise_checks, _ = recorded_premise_projection(payload, recorded)
            withdrawn = [r for r in payload.get('withheld_claims', []) if r.get('status') == 'withdrawn']
            if active != expected_active or payload['evidence'] != projected_evidence(
                    recorded, active, withdrawn, rule, premise_checks=premise_checks, excluded=affected_evidence):
                raise ValueError('Final claims and evidence differ from their audited premise projection')
        links, expected_summary = project_claim_graph(
            recorded, active, evidence.keys(), rule=rule, premise_checks=premise_checks)
        if links != payload.get('claim_links') or summary != expected_summary:
            raise ValueError('Final claim graph differs from its audited projection')
    for link in payload.get('claim_links', []):
        if not jsonschema.Draft202012Validator(protocol.investigation_schema()['properties']['claim_links']['items']).is_valid(link):
            raise ValueError('Claim link lacks its typed scientific basis')
        if not {link.get('from_claim_id'), link.get('to_claim_id')} <= active or not set(link.get('evidence_ids', [])) <= evidence.keys():
            raise ValueError('Claim link refers outside the active graph')
