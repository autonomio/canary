"""Bind model audit judgments to the exact scientific inputs they cover."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib

import jsonschema

from .research_spec import digest

STANDARD_VERSION = 2
STUDY_ACCOUNTING_RULE = 'named_claims'
# Deliberately broad: a shared record edit invalidates every dependent judgment.
SNAPSHOT_FIELDS = ('claims', 'evidence', 'study_results', 'references', 'contradictions',
                   'gaps', 'residue', 'claim_links', 'question_plan', 'selection', 'reviewed_papers',
                   'coverage', 'coverage_map', 'accounting', 'mechanical_audit', 'claim_review_checks', 'executive_summary')


RECORDED_FIELDS = ('studies', 'syntheses')


def snapshot(payload, *, audit=None):
    value = {field: payload.get(field) for field in SNAPSHOT_FIELDS}
    if audit is not None and audit.get('standard_version', 1) < 2:
        value.pop('executive_summary')
    value.update({field: payload[field] for field in RECORDED_FIELDS if field in payload})
    if isinstance(value.get('mechanical_audit'), dict):
        value['mechanical_audit'] = {k: v for k, v in value['mechanical_audit'].items() if k != 'at'}
    return digest(value)


def statement_hash(claim):
    return hashlib.sha256(claim['text'].encode('utf-8')).hexdigest()


def claim_hash(payload, claim, *, audit=None):
    return digest({'snapshot_sha256': snapshot(payload, audit=audit), 'claim': claim})


def projected_claim(claim, check):
    """Hide a flagged source date while retaining the exact audited claim in the audit basis."""
    freshness = claim.get('freshness') or {}
    if (check.get('assessment') == 'supported' and
            'presentation_citation_metadata' in check.get('issue_types', []) and
            freshness.get('as_of') is not None):
        return dict(claim, freshness=dict(freshness, as_of=None,
            rationale='The audit flagged the recorded source date. See the claim’s source check.'))
    return claim


def current(payload, claim, check, *, original=None, audit=None):
    if original is not None:
        if claim != projected_claim(original, check):
            return False
        claim = original
    return (check.get('statement_sha256') == statement_hash(claim) and
            check.get('claim_snapshot_sha256') == claim_hash(payload, claim, audit=audit))


def passage_issues(payload):
    return (payload.get('mechanical_audit') or {}).get('passage_issues', {})


def bind_premise_checks(payload, audit, pending, raw, *, passages=()):
    """Keep each valid independent judgment and bind it to its original claim and missing premises."""
    from .coverage_protocol import premise_audit_schema
    validator = jsonschema.Draft202012Validator(premise_audit_schema()['properties']['checks']['items'])
    rows = raw.get('checks') if isinstance(raw, dict) else None
    candidates = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    evidence = {row['id']: row for row in payload.get('evidence', [])}
    known_passages = {p['id'] for p in passages}
    known_passages.update(p for row in evidence.values() for p in row.get('passage_ids', []))
    known_passages.difference_update(passage_issues(payload))
    checks = {row['claim_id']: row for row in audit['claim_checks']}
    bound, unbound = [], []
    for claim in payload.get('claims', []):
        identifier = claim['id']
        if identifier not in pending:
            continue
        missing = pending[identifier]
        linked_passages = {p for e in claim['evidence_ids'] for p in evidence.get(e, {}).get('passage_ids', [])}
        matching = [row for row in candidates if row.get('claim_id') == identifier]
        check = matching[0] if len(matching) == 1 else {}
        binding = dict(claim_id=identifier, excluded_premise_ids=missing,
                       claim_snapshot_sha256=checks[identifier]['claim_snapshot_sha256'],
                       statement_sha256=checks[identifier]['statement_sha256'])
        if not matching:
            reason = 'The reply omitted this claim.'
        elif len(matching) > 1:
            reason = 'The reply included multiple decisions for this claim.'
        elif (not validator.is_valid(check) or sorted(check['excluded_premise_ids']) != missing
                or not check['reason'].strip() or not set(check['passage_ids']) <= known_passages
                or (check['assessment'] == 'supported'
                    and (not check['passage_ids'] or not set(check['passage_ids']) <= linked_passages))):
            reason = 'The decision failed validation against the requested premises and source passages.'
        else:
            check = dict(check, **binding)
            bound.append(dict(check, judgment_sha256=digest(check)))
            continue
        unbound.append(dict(binding, reason=reason, evidence_ids=claim['evidence_ids'],
                            linked_passage_ids=sorted(linked_passages)))
    return bound, unbound


def current_premise_check(check, claim_check, missing):
    return (check.get('excluded_premise_ids') == missing
            and check.get('assessment') in ('supported', 'needs_premise', 'unresolved', 'not_checked')
            and check.get('claim_snapshot_sha256') == claim_check['claim_snapshot_sha256']
            and check.get('statement_sha256') == claim_check['statement_sha256']
            and check.get('judgment_sha256') == digest({k: v for k, v in check.items() if k != 'judgment_sha256'}))



def matches_investigation(payload, investigation):
    from .coverage_protocol import investigation_schema
    shape = investigation_schema()['properties']
    for field in shape:
        left, right = payload.get(field), investigation.get(field)
        if field == 'evidence':
            keys = shape[field]['items']['properties']
            left = [{k: e[k] for k in keys if k in e} for e in (left or [])]
            right = [{k: e[k] for k in keys if k in e} for e in (right or [])]
        if field == 'study_results':
            def unbound(records):
                result = deepcopy(records or [])
                for record in result:
                    for value in record.get('fields', {}).values():
                        if isinstance(value, dict): value.pop('verbatims', None)
                return result
            left, right = unbound(left), unbound(right)
        if left != right:
            return False
    return True


def independence_issues(payload, claim, audit, required):
    """The bound audit's independence requirement for a claim, judged by its evidence family checks."""
    evidence = {e['id']: e for e in payload.get('evidence') or []}
    checks = {c['evidence_id']: c for c in audit.get('evidence_checks') or [] if isinstance(c, dict)}
    return _independence_issues(required, set(claim.get('evidence_ids') or []), evidence, checks)


def _independence_issues(required, linked, evidence, checks):
    issues, families = [], {}
    for identifier in required:
        if identifier not in linked:
            issues.append(f'Evidence {identifier} is missing from this claim’s evidence links.')
            continue
        item = evidence.get(identifier, {})
        check = checks.get(identifier, {})
        premises = item.get('premise_claim_ids', [])
        family_ids = {family.strip() for family in check.get('study_family_ids', []) if family.strip()}
        if check.get('validation_issue'):
            issues.append(f'Evidence {identifier} · {check["validation_issue"]}.')
        elif check.get('assessment') not in ('independent', 'same_study_family'):
            issues.append(f'Evidence {identifier} has unknown study-family independence.')
        elif premises:
            issues.append(f'Evidence {identifier} relies on premise claims {", ".join(premises)}.')
        elif item.get('relation') != 'supports' or len(family_ids) != 1:
            issues.append(f'Evidence {identifier} must directly support the claim and identify one study family.')
        else:
            family = next(iter(family_ids))
            if family in families:
                issues.append(f'Evidence {families[family]} and {identifier} identify the same study family {family}.')
            families[family] = identifier
    if not issues and len(families) < 2:
        issues.append(f'Evidence {", ".join(required)} establishes only one study family.')
    return issues


def bind(payload, raw, *, passages=()):
    """No fabricated checks; missing, ambiguous or invalid judgments stay explicit."""
    from .cited_figures import uncited_figures, unreadable_passages
    from .claim_uncertainty import unassessed
    from .coverage_protocol import (AUDIT_ISSUE_TYPES, CITATION_PRESENTATION_ISSUE_TYPES,
                                    PRESENTATION_ISSUE_TYPES, audit_schema)
    audit = deepcopy(raw) if isinstance(raw, dict) else {}
    properties = audit_schema()['properties']
    check_schema = properties['claim_checks']['items']
    evidence_schema = properties['evidence_checks']['items']
    finding_schema = properties['findings']['items']
    def rows(value):
        return value if isinstance(value, list) else []
    def conforms(value, shape):
        return jsonschema.Draft202012Validator(shape).is_valid(value)

    claims = payload.get('claims', [])
    evidence = payload.get('evidence', [])
    results = payload.get('study_results', [])
    evidence_by_id = {e['id']: e for e in evidence}
    results_by_id = {r['id']: r for r in results}
    references = {r['id']: r for r in payload.get('references', [])}
    passages = {p['id']: p for p in [*passages, *(p for e in evidence for p in e.get('verbatims', [])),
        *(p for r in results for f in r.get('fields', {}).values() if f for p in f.get('verbatims', []))]}
    checks = [dict(c, uncertainty_review=c.get('uncertainty_review', unassessed()),
        independence_evidence_ids=c.get('independence_evidence_ids', []),
        relationship_repairs=c.get('relationship_repairs', []))
        for c in rows(audit.get('claim_checks')) if isinstance(c, dict) and isinstance(c.get('claim_id'), str)]
    counts = Counter(c.get('claim_id') for c in checks)
    claim_counts = Counter(c['id'] for c in claims)
    known = set(claim_counts)
    errors = ['Audit check uses unknown claim ID: ' + str(c.get('claim_id')) for c in checks if c.get('claim_id') not in known]
    reviewed = set(r for r in rows(audit.get('source_reviewed_ids')) if isinstance(r, str)) & references.keys()
    bound, seen, judged = [], set(), set()
    for claim in claims:
        identifier = claim['id']
        if identifier in seen:
            continue  # One explicitly ambiguous check; never pick a duplicate claim occurrence.
        seen.add(identifier)
        candidates = [c for c in checks if c.get('claim_id') == identifier]
        valid = counts[identifier] == 1 and claim_counts[identifier] == 1 and conforms(candidates[0], check_schema)
        check = deepcopy(candidates[0]) if valid else {
            'claim_id': identifier, 'assessment': 'not_checked', 'reason': 'No unique persisted independent check',
            'passage_ids': [], 'reference_ids': [], 'context_checked': [], 'issue_types': [], 'uncertainty_review': unassessed()}
        problems = []
        if check.get('assessment') not in ('supported', 'correction_needed', 'unresolved', 'not_checked'):
            problems.append('Invalid assessment')
        issues = check.get('issue_types')
        if not isinstance(issues, list) or any(i not in AUDIT_ISSUE_TYPES for i in issues):
            problems.append('Issue types missing or invalid')
            check['issue_types'] = ['other']
        ids, refs = check.get('passage_ids', []), check.get('reference_ids', [])
        if any(p not in passages for p in ids) or any(r not in references for r in refs):
            problems.append('Audit cites an unknown passage or reference')
        judged_supported = check.get('assessment') == 'supported'
        if judged_supported:
            issue_types = set(check['issue_types'])
            if issue_types.difference(PRESENTATION_ISSUE_TYPES):
                check['assessment'] = 'correction_needed'
            if not ids or not refs or not check.get('context_checked') or not check.get('reason', '').strip():
                problems.append('Support lacks inspected source context or rationale')
            if any(r not in reviewed for r in refs):
                problems.append('Supporting reference not recorded as inspected')
            inspected_sources = {passages.get(p, {}).get('reference_id') for p in ids}
            if not inspected_sources.issubset(refs):
                problems.append('Inspected passage and reference disagree')
            if (not problems and check['assessment'] == 'supported' and
                    issue_types.intersection(CITATION_PRESENTATION_ISSUE_TYPES)):
                linked_sources = {ref for key, records in (('evidence_ids', evidence_by_id),
                                                            ('study_result_ids', results_by_id))
                                  for record_id in claim.get(key, [])
                                  for ref in records.get(record_id, {}).get('reference_ids', [])}
                if linked_sources.isdisjoint(inspected_sources):
                    linked = ', '.join(sorted(linked_sources)) or 'none'
                    inspected = ', '.join(sorted(inspected_sources))
                    check.update(assessment='correction_needed',
                                 issue_types=[*check['issue_types'], 'source_version_mismatch'],
                                 reviewer_reason=check['reason'],
                                 reason='Citation audit requires an inspected passage from a linked source edition. '
                                        f'Linked source IDs: {linked}. Inspected passage source IDs: {inspected}.')
        figures = uncited_figures(payload, claim, passages) if not problems and judged_supported else None
        if figures is None and not problems and judged_supported:
            check['figures_not_checked_passage_ids'] = unreadable_passages(payload, claim, passages)
        if figures:
            stated = (f'Claim {identifier} states {", ".join(figures)}, and nothing it cites gives that figure: no '
                      'cited passage, no study-result value its own passage states, no value calculated from such '
                      'values and no synthesis analysis Canary reproduced. Cite the passage that states each figure, '
                      'or drop the figure from the claim.')
            check.update(assessment='correction_needed',
                         issue_types=list(dict.fromkeys([*check['issue_types'], 'figure_not_in_cited_passage'])),
                         reviewer_reason=check.get('reviewer_reason', check['reason']), uncited_figures=figures,
                         reason=stated if check['assessment'] == 'supported' else check['reason'] + ' ' + stated)
        blockers = [r['message'] for r in payload.get('claim_review_checks', [])
                    if r.get('blocking') and identifier in r.get('claim_ids', [])]
        if blockers and judged_supported:
            check['assessment'] = 'correction_needed'
            check['issue_types'] = list(dict.fromkeys([*check['issue_types'], 'other']))
            check['reason'] += ' Structural check: ' + '; '.join(blockers)
        if judged_supported and not problems:
            judged.add(identifier)
        if problems:
            check['assessment'] = 'not_checked'
            check['reviewer_reason'] = check.get('reason')
            check['reason'] = 'Audit output failed validation: ' + '; '.join(problems)
            check['validation_issues'] = problems
            errors.extend(identifier + ': ' + p for p in problems)
        check.update(statement_sha256=statement_hash(claim), claim_snapshot_sha256=claim_hash(payload, claim))
        bound.append(check)
    independence, missing_independence = [], False
    evidence_checks = [c for c in rows(audit.get('evidence_checks')) if isinstance(c, dict)]
    for item in evidence:
        matches = [c for c in evidence_checks if c.get('evidence_id') == item['id']]
        valid = len(matches) == 1 and conforms(matches[0], evidence_schema)
        missing_independence = missing_independence or not valid
        check = deepcopy(matches[0]) if valid else {'evidence_id': item['id'], 'assessment': 'unknown',
            'reason': 'No unique persisted independence assessment', 'reference_ids': [], 'passage_ids': [],
            'study_family_ids': [], 'family_basis': ''}
        refs, ids = check.get('reference_ids', []), check.get('passage_ids', [])
        mismatched = passage_issues(payload).keys() & ids
        if mismatched:
            check.update(assessment='unknown', validation_issue='Independence cites mismatched passages: '
                         + ', '.join(sorted(mismatched)))
        eligible = (check.get('assessment') in ('independent', 'same_study_family', 'unknown') and
            bool(check.get('reason', '').strip()) and bool(check.get('family_basis', '').strip()) and
            bool(refs) and bool(ids) and all(r in reviewed for r in refs) and
            bool(set(refs) & set(item.get('reference_ids', []))) and
            bool(set(ids) & set(item.get('passage_ids', []))) and
            all(passages.get(p, {}).get('reference_id') in refs for p in ids))
        if check.get('assessment') != 'unknown' and (not eligible or not check.get('study_family_ids')):
            check.update(assessment='unknown', validation_issue='Independence lacks inspected source/family basis')
        if check.get('assessment') == 'independent' and any(not (references[r].get('url') or references[r].get('doi') or references[r].get('record_url')) for r in refs):
            check.update(assessment='unknown', validation_issue='Independent evidence lacks an addressable source')
        if not valid:
            check['validation_issue'] = 'No unique valid evidence-independence check'
            errors.append(item['id'] + ': No unique valid evidence-independence check')
        independence.append(check)
    family_checks = {c['evidence_id']: c for c in independence}
    linked_evidence = {c['id']: set(c.get('evidence_ids', [])) for c in claims}
    for check in bound:
        required = check.get('independence_evidence_ids')
        if check['claim_id'] in judged and required:
            issues = _independence_issues(required, linked_evidence[check['claim_id']], evidence_by_id, family_checks)
            if issues:
                stated = 'Independent study support is required. ' + ' '.join(issues)
                check.update(assessment='correction_needed',
                             issue_types=list(dict.fromkeys([*check['issue_types'], 'unsupported_independence'])),
                             reviewer_reason=check.get('reviewer_reason', check['reason']),
                             reason=stated if check['assessment'] == 'supported' else check['reason'] + ' ' + stated)
    findings, study_accounting_findings = [], []
    for index, finding in enumerate(rows(audit.get('findings')), 1):
        if not isinstance(finding, dict):
            errors.append(f'Audit finding {index} is not a typed record')
            continue
        label = str(finding.get('id') or index)
        named = finding.get('claim_ids', [])
        if not isinstance(named, list) or any(not isinstance(i, str) for i in named):
            errors.append('Audit finding ' + label + ' has invalid claim IDs')
            named = [i for i in rows(named) if isinstance(i, str)]
        unknown = [i for i in named if i not in known]
        if unknown:
            # Unknown IDs never widen a finding; one naming no current claim is reported for the run.
            errors.append('Audit finding ' + label + ' names unknown claim IDs: ' + ', '.join(unknown))
        record = dict(finding, claim_ids=named)
        if finding.get('scope') == 'study_accounting' and finding.get('severity') == 'material':
            refs, ids = finding.get('reference_ids'), finding.get('passage_ids')
            if not (conforms(finding, finding_schema) and refs and ids and set(refs) <= reviewed
                    and all(p not in passage_issues(payload) and passages.get(p, {}).get('reference_id') in refs
                            for p in ids)):
                errors.append('Study accounting finding ' + label + ' lacks inspected source passages')
            elif set(named) & known:
                study_accounting_findings.append(dict(record, id=label))
        findings.append(record)
    audit.update(claim_checks=bound, evidence_checks=independence, findings=findings, validation_issues=errors,
        study_accounting_findings=study_accounting_findings, study_accounting_rule=STUDY_ACCOUNTING_RULE,
        snapshot_sha256=snapshot(payload), standard_version=STANDARD_VERSION,
        audit_complete=audit.get('audit_complete') is True and not errors and not missing_independence and
            all(c['assessment'] != 'not_checked' for c in bound))
    return audit
