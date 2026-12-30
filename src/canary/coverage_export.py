"""Publish the coverage-guided paper investigation to Canary's source graph.

This adapter binds committed verbatim and recorded audits. It never rewrites a
scientific claim, estimates a benefit/effort ratio, or treats an audit as truth.
"""
from __future__ import annotations

import json
import os
import hashlib
import shutil
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import artifact_json, jsonl
from .runs import answers_question, has_native_findings
from .claim_freshness import unknown as unknown_freshness
from .claim_uncertainty import review as uncertainty_review
from .coverage_protocol import PRESENTATION_ISSUE_TYPES
from .source_adapters import record_metadata
from .study_table import StudyCount, distinct

EXECUTION_MODE = "coverage-guided full-paper research"


RESULT_FIELD_NAMES = {"system": "setup", "intervention": "intervention", "comparator": "comparator",
                      "conditions": "conditions", "endpoint": "outcome", "value": "value", "units": "units",
                      "sample_size": "sample_size", "reported_uncertainty": "uncertainty"}

def _study_count(investigation: dict, reviewed: list) -> StudyCount | None:
    studies = _rows(investigation.get("studies"))
    if not studies:
        return None
    memberships = {s.get("id"): [(r.get("reference_id"), r.get("status")) for r in _rows(s.get("reports"))]
                   for s in studies}
    included = {row.get("work_id") for row in reviewed if isinstance(row, dict) and row.get("eligibility") in ("core", "supporting")}
    return distinct(memberships, included)


def _load(path: Path, default):
    try:
        return artifact_json.read(path)
    except (OSError, ValueError):
        return default


def _save(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".export.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)


def run_phase(run):
    """The run's recorded phase. An export stores an active phase as status in_progress and keeps it in runtime_status."""
    status = run.get("status", "in_progress")
    return run.get("runtime_status", status) if status in ("in_progress", "answered") else status


def projection_inputs(workspace):
    """Cheap change detection for live projections; final export always rehashes.

    Only file metadata is read for paper bodies/text/passages. Small canonical
    JSON inputs are included; operational event logs and projections are not.
    The signature lives only in the current scientific session, so a restart
    rebuilds rather than trusting an earlier process's observation.
    """
    workspace = Path(workspace)
    names = ('payload.json', 'investigation.json', 'selection.json', 'reviewed-papers.json',
             'question-plan.json', 'run-context.json', 'references.json', 'efficiency.json', 'citation-leads.json',
             'audit.json', 'analysis-imports.json', 'search-progress.json', 'local-corpus.json', 'local-corpus-progress.json',
             'openalex-requests.json', 'openalex-request-log.json', 'candidates.jsonl',
             '.candidate-index.sqlite', '.candidate-index.sqlite-wal', 'research-receipt.json', 'audit-receipt.json')
    entries = []
    for root in (workspace, workspace / 'common', workspace / 'research', workspace / 'audit'):
        paths = [root / name for name in names]
        for folder in ('papers', 'texts', 'passages', 'download-receipts'):
            directory = root / folder
            if directory.is_dir():
                paths.extend(directory.iterdir())
        for path in paths:
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            entries.append((str(path.relative_to(workspace)), stat.st_ino, stat.st_size, stat.st_mtime_ns))
    run = _load(workspace / 'run.json', {})
    inputs = {'question': run.get('question'), 'model': run.get('model', 'gpt-6.1-sol'), 'lifecycle': run_phase(run),
              'target': run.get('minimum_papers', run.get('target_papers', run.get('target_publications', 50))),
              'local_text': run.get('local_text'), 'started_at': run.get('started_at'),
              'ended_at': run.get('ended_at'), 'failure': run.get('failure')}
    # This file is both an optional input and an export; compare its content,
    # not the replacement inode written by an otherwise identical export.
    efficiency = _load(workspace / 'source-efficiency.json', {})
    return json.dumps([sorted(entries), inputs, efficiency], sort_keys=True)


def refresh_profile_usage(workspace, profile):
    """Refresh live log/API usage without rebuilding the scientific graph."""
    path = Path(workspace) / 'run.json'
    run = _load(path, {})
    if run:
        run.update(receipts=_profile_receipts(profile), llm_calls=_profile_response_count(profile))
        _save(path, run)


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _unique(values):
    return list(dict.fromkeys(value for value in values if isinstance(value, str) and value))


def _typed_links(value, key):
    """Read every typed link in nested committed records, including broken links."""
    if isinstance(value, dict):
        yield from _unique(value.get(key, []))
        for child in value.values():
            yield from _typed_links(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from _typed_links(child, key)


def _copy(source: Path, target: Path):
    """Keep saved files inside the bundle for the existing source-context API."""
    # Renaming a link over the file it already names does nothing, which would leave the temporary behind.
    if target.exists() and source.samefile(target):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".export.tmp")
    temporary.unlink(missing_ok=True)
    try:
        os.link(source, temporary)
    except OSError:
        shutil.copyfile(source, temporary)
    temporary.replace(target)


def _normalize_receipts(receipts):
    result = []
    for receipt in _rows(receipts):
        usage = dict(receipt.get("usage", {}))
        if "cached_input_tokens" in usage and "input_tokens_details" not in usage:
            usage["input_tokens_details"] = {"cached_tokens": usage.get("cached_input_tokens")}
        if "reasoning_output_tokens" in usage and "output_tokens_details" not in usage:
            usage["output_tokens_details"] = {"reasoning_tokens": usage.get("reasoning_output_tokens")}
        result.append(dict(receipt, usage=usage))
    return result


def _profile_roles(profile: dict) -> dict:
    direct = profile.get("roles")
    if isinstance(direct, dict):
        return direct
    result = {}
    for role in ("research", "audit"):
        record = profile.get(role)
        if not isinstance(record, dict):
            continue
        usage = record.get("usage", {})
        usage = usage if isinstance(usage, dict) else {}
        result[role] = dict(record, tokens=usage.get("totals", record.get("tokens", {})),
                            receipts=usage.get("receipts", record.get("receipts", [])))
    return result


def _profile_response_count(profile: dict) -> int | None:
    """Count recorded native responses only when every present role is known."""
    roles = _profile_roles(profile)
    if not roles:
        return None
    counts = []
    for record in roles.values():
        if not isinstance(record, dict):
            return None
        usage = record.get("usage", {})
        usage = usage if isinstance(usage, dict) else {}
        if usage.get("available") is False or record.get("available") is False:
            return None
        count = usage.get("response_count", record.get("responses"))
        if type(count) is not int or count < 0:
            return None
        counts.append(count)
    return sum(counts)


def _profile_receipts(profile: dict) -> list[dict]:
    direct = _rows(profile.get("receipts"))
    if direct:
        return _normalize_receipts(direct)
    result = []
    for role, record in _profile_roles(profile).items():
        if not isinstance(record, dict):
            continue
        receipts = _rows(record.get("receipts"))
        if receipts:
            result.extend(dict(receipt, role=role) for receipt in receipts)
            continue
        tokens = record.get("tokens", {})
        if not isinstance(tokens, dict):
            tokens = {}
        if not tokens and not record.get("usage"):
            continue
        inp = tokens.get("input_tokens")
        out = tokens.get("output_tokens")
        cached = tokens.get("cached_input_tokens", tokens.get("cached_tokens"))
        result.append({"provider": "codex_harness", "role": role,
                       "aggregation": "role total; per-response receipts in profile",
                       "usage": {"input_tokens": inp, "output_tokens": out,
                                 "input_tokens_details": {"cached_tokens": cached},
                                 "output_tokens_details": {"reasoning_tokens": tokens.get("reasoning_output_tokens")},
                                 "total_tokens": inp + out if type(inp) is int and type(out) is int else None}})
    return _normalize_receipts(result)


def _audit_record(audit: dict) -> dict:
    # One production audit is direct; the comparison format is also accepted.
    cases = _rows(audit.get("case_evaluations"))
    return cases[0] if len(cases) == 1 else audit


def render_markdown(graph: dict):
    """Deterministic downloadable answer; researcher wording stays unchanged."""
    if not has_native_findings(graph) and not _rows(graph.get("withheld_claims")):
        return
    lines = ["# " + str(graph.get("question", "?")), "", str(graph.get("scope_note", "")), ""]
    if 'coverage' in graph:
        from .prisma import counts, count_text
        recorded = [count_text(c) for c in counts(graph['coverage']) if c['value'] is not None]
        if recorded:
            lines.extend(['Counts recorded by the run', '', ' · '.join(recorded), ''])
    verification = graph.get("verification", {})
    if verification.get("version"):
        lines.extend([f"Verification: {verification['supported_claims']} supported claims; {verification['withheld_claims']} withheld "
            f"({verification['withheld_share']:.0%}); {verification['correction_rounds']} correction rounds.", ""])
        if verification.get("failure"):
            from .corrections import stopped_text
            lines.extend([stopped_text(verification), ""])
        if pending := verification.get("pending_correction"):
            from . import corrections
            served = corrections.recorded_final_round_findings(verification)
            lines.extend([corrections.pending_correction_text(pending, served), ""])
            for row in served:
                lines.extend([corrections.final_round_finding_text(row), ""])
        claim_graph = verification.get("claim_graph", {})
        if claim_graph.get("empty_reason"):
            lines.extend([claim_graph["empty_reason"], ""])
        for link in claim_graph.get("dropped_links", []):
            details = [label + " " + ", ".join(link[field]) for field, label in (
                ("withheld_claim_ids", "withheld claims"), ("withheld_evidence_ids", "withheld evidence"),
                ("unknown_claim_ids", "unknown claims"), ("unknown_evidence_ids", "unknown evidence"),
                ("excluded_premise_evidence_ids", "premise removed from evidence"),
            ) if link.get(field)]
            lines.extend([f"Excluded {link['kind']} {link['from_claim_id']} → {link['to_claim_id']} ({', '.join(details)}).", ""])
            if link.get("reason"):
                lines.extend([link["reason"], ""])
        for finding in _rows(verification.get("run_findings")):
            lines.extend(["Run-level audit finding (material; names no current claim): " + str(finding.get("description", "")), ""])
    for note in verification.get("summary_notes", []):
        lines.extend([note, ""])
    for summary_index, summary in enumerate(graph.get("executive_summary", []), 1):
        if isinstance(summary, str):
            lines.extend([summary, ""])
        elif isinstance(summary, dict):
            lines.extend([str(summary.get("text", "")), "Claims: " + ", ".join(summary.get("claim_ids", [])), ""])
        for issue in _rows(graph.get("binding_issues")):
            if issue.get("kind") == "lacks_claim_binding" and issue.get("summary_index") == summary_index:
                lines.extend(["Provenance failure: this executive assertion has no recorded claim IDs.", ""])
            elif issue.get("kind") == "missing_summary_claim" and issue.get("summary_index") == summary_index:
                lines.extend(["Provenance failure: executive summary links missing claim " + str(issue.get("claim_id")), ""])
    checks = {r.get("claim_id"): r for r in _rows(graph.get("source_checks"))}
    evidence = _rows(graph.get("evidence"))
    passages = {r.get("id"): r for r in _rows(graph.get("passages"))}
    for claim in _rows(graph.get("claims")):
        label = str(claim["id"]) + (f" · recorded occurrence {claim['claim_occurrence']}" if "claim_occurrence" in claim else "")
        lines.extend(["## " + label, "", *(["Record kind: " + claim["kind"].replace("_", " "), ""] if claim.get("kind") else []), str(claim.get("text", "")), "",
                      f'Uncertainty: {claim.get("uncertainty_class", "unknown")} ({claim.get("uncertainty_score", "unknown")}/3; ordinal).',
                      str(claim.get("uncertainty_rationale", "")), "Audit: " + str(checks.get(claim["id"], {}).get("assessment", "not_checked")), ""])
        check = checks.get(claim['id'], {})
        presentation = [issue.replace('_', ' ') for issue in _unique(check.get('issue_types') or [])
                        if issue in PRESENTATION_ISSUE_TYPES]
        if check.get('assessment') == 'supported' and presentation:
            lines.extend(['Open presentation findings — ' + ', '.join(presentation),
                          str(check.get('reason', '')), ''])
        review = check.get('uncertainty_review', {})
        lines.extend([f"Auditor uncertainty recommendation: {review.get('recommended_class') or 'not assessed'}; change from supplied prior: {review.get('change', 'not_comparable')}.",
                      str(review.get('reason', 'No uncertainty review was recorded.')),
                      f"Proposed prior match: {review.get('prior_claim_id') or 'none'}; auditor-reported prior uncertainty: {review.get('prior_class') or 'unknown'}.",
                      str(review.get('prior_match_reason', '')),
                      'Recommendation evidence: ' + ', '.join(review.get('evidence_ids', [])),
                      *review.get('limitations', []), ''])
        for recorded in checks.get(claim['id'], {}).get('recorded_checks', []):
            lines.extend([f"Recorded audit check: {recorded.get('assessment', 'unknown')}; {recorded.get('reason', '')}", ''])
        freshness = claim.get('freshness') or unknown_freshness()
        lines.extend([f"Freshness: {freshness.get('policy', 'unknown')}; source as of {freshness.get('as_of') or 'unknown'}; review after {freshness.get('review_after') or 'not scheduled'}.",
                      freshness.get('rationale', ''), *['Reassessment trigger: ' + t for t in freshness.get('triggers', [])], ''])
        linked_evidence = set(claim.get("evidence_ids", []))
        linked_evidence.update(e.get("origin_evidence_id") for e in evidence
                               if e.get("navigation_id", e.get("id")) in linked_evidence)
        linked_passages = {e.get("paragraph_id") for e in evidence
                           if e.get("navigation_id", e.get("id")) in linked_evidence
                           or e.get("origin_evidence_id") in linked_evidence}
        linked_studies = [r for r in _rows(graph.get("study_results")) if r.get("id") in claim.get("study_result_ids", [])]
        linked_passages.update(pid for r in linked_studies for f in r.get("fields", {}).values()
                               if isinstance(f, dict) for pid in f.get("paragraph_ids", []))
        linked_sources = {passages.get(pid, {}).get("source_id") for pid in linked_passages}
        linked_sources.update(sid for r in linked_studies for sid in r.get("source_ids", []))
        for issue in _rows(graph.get("binding_issues")):
            linked = issue.get("claim_id") == claim["id"] or (
                not issue.get("claim_id") and (issue.get("study_result_id") in claim.get("study_result_ids", []) or
                issue.get("evidence_id") in linked_evidence or
                (issue.get("kind") == "span_mismatch" and issue.get("passage_id") in linked_passages) or
                (issue.get("kind") in ("body_hash_mismatch", "text_hash_mismatch", "missing_reference") and issue.get("reference_id") in linked_sources)))
            if not linked or issue.get("claim_occurrence", claim.get("claim_occurrence")) != claim.get("claim_occurrence"):
                continue
            if issue.get("kind") == "missing_reference":
                lines.extend([f"Provenance failure: source {issue.get('reference_id')} has no recorded reference; its citation is unavailable.", ""])
            elif issue.get("kind") == "missing_study_reference":
                occurrence = f" · recorded occurrence {issue['study_result_occurrence']}" if "study_result_occurrence" in issue else ""
                lines.extend([f"Provenance failure: study result {issue.get('study_result_id')}{occurrence} declares missing reference {issue.get('reference_id')}; its citation is unavailable.", ""])
            elif issue.get("kind") in ("body_hash_mismatch", "text_hash_mismatch"):
                material = "original paper" if issue["kind"] == "body_hash_mismatch" else "extracted text"
                lines.extend([f"Provenance failure: saved {material} for source {issue.get('reference_id')} differs from its recorded acquisition hash.", ""])
            elif issue.get("kind") in ("lacks_study_passage", "missing_study_passage"):
                occurrence = f" · recorded occurrence {issue['study_result_occurrence']}" if "study_result_occurrence" in issue else ""
                detail = ("has no recorded source passages" if issue["kind"] == "lacks_study_passage"
                          else f"names unavailable passage {issue.get('passage_id')}")
                lines.extend([f"Provenance failure: study result {issue.get('study_result_id')}{occurrence}, field {issue.get('field')}, {detail}.", ""])
            elif issue.get("kind") == "undeclared_study_reference":
                occurrence = f" · recorded occurrence {issue['study_result_occurrence']}" if "study_result_occurrence" in issue else ""
                declared = ", ".join(issue.get("declared_reference_ids", [])) or "none"
                lines.extend([f"Provenance failure: study result {issue.get('study_result_id')}{occurrence}, field {issue.get('field')}, cites passage {issue.get('passage_id')} from source {issue.get('reference_id')} outside its declared references ({declared}).", ""])
            elif issue.get("kind") == "span_mismatch":
                lines.extend([f"Provenance failure: recorded passage {issue.get('passage_id')} did not match the saved source text at its recorded offsets; the quotation below is recorded, not verified.", ""])
            elif issue.get("kind") == "missing_passage":
                occurrence = f" · recorded occurrence {issue['evidence_occurrence']}" if "evidence_occurrence" in issue else ""
                lines.extend([f"Provenance failure: recorded passage {issue.get('passage_id')} for evidence {issue.get('evidence_id')}{occurrence} is unavailable.", ""])
            elif issue.get("kind") == "lacks_verbatim":
                occurrence = f" · recorded occurrence {issue['evidence_occurrence']}" if "evidence_occurrence" in issue else ""
                lines.extend([f"Provenance failure: evidence {issue.get('evidence_id')}{occurrence} has no recorded verbatim passages.", ""])
            elif issue.get("kind") == "uncertainty_mismatch":
                lines.extend([f"Recorded-data inconsistency: uncertainty class {issue.get('recorded_class')} conflicts with score {issue.get('recorded_score')}/3; both values are retained.", ""])
            elif issue.get("kind") == "lacks_evidence":
                lines.extend(["Provenance failure: this claim has no recorded evidence IDs.", ""])
            elif issue.get("kind") == "missing_evidence":
                lines.extend(["Provenance failure: missing evidence " + str(issue.get("evidence_id")), ""])
            elif issue.get("kind") == "duplicate_evidence_id":
                lines.extend(["Provenance failure: duplicate evidence ID " + str(issue.get("evidence_id")) + "; the ID-only link cannot identify one recorded packet.", ""])
            elif issue.get("kind") == "duplicate_audit_check":
                lines.extend(["Provenance failure: " + issue["reason"], ""])
            elif issue.get("kind") == "duplicate_claim_id":
                lines.extend(["Provenance failure: duplicate claim ID " + str(claim["id"]) + "; ID-only audit checks are not assigned.", ""])
            elif issue.get("kind") == "missing_study_result":
                lines.extend(["Provenance failure: missing study result " + str(issue.get("study_result_id")), ""])
            elif issue.get("kind") == "duplicate_study_result_id":
                lines.extend(["Provenance failure: duplicate study result ID " + str(issue.get("study_result_id")) + "; the linked measurement is ambiguous.", ""])
        for eid in claim.get("evidence_ids", []):
            ambiguous = any(i.get("kind") == "duplicate_evidence_id" and i.get("evidence_id") == eid
                            for i in graph.get("binding_issues", []))
            items = [r for r in evidence if (r.get("origin_evidence_id") == eid if ambiguous else
                                             r.get("navigation_id", r.get("id")) == eid)]
            for item in items:
                if item.get("verbatim_status") in ("missing", "unavailable"):
                    continue  # The metadata-only packet has no quotation or source attribution.
                span = passages.get(item.get("paragraph_id"), {})
                occurrence = f" · recorded occurrence {item['evidence_occurrence']}" if "evidence_occurrence" in item else ""
                lines.extend([f'Evidence {eid}{occurrence} · {item.get("relation", "supports")} · {span.get("source_id", "?")} / {item.get("paragraph_id", "?")}',
                              str(item.get("interpretation", "")), "", *["> " + line for line in str(item.get("quote", "")).splitlines()], ""])
    for key, label in (("contradictions", "Contradictions"), ("gaps", "Gaps"), ("residue", "Residue"), ("next_questions", "Next questions")):
        rows = _rows(graph.get(key))
        if rows:
            lines.extend(["## " + label, ""])
            for record_index, row in enumerate(rows, 1):
                lines.extend([str(row.get("description", row.get("observation", row.get("question", "")))),
                              str(row.get("why_it_matters", row.get("justification", ""))), ""])
                for issue in _rows(graph.get("binding_issues")):
                    if issue.get("section") != key or issue.get("record_index") != record_index:
                        continue
                    if issue.get("kind") in ("missing_linked_claim", "missing_linked_evidence"):
                        kind = "claim" if issue["kind"] == "missing_linked_claim" else "evidence"
                        lines.extend([f"Provenance failure: missing {kind} {issue.get(kind + '_id')} in {key} record {row.get('id', record_index)}.", ""])
                    elif issue.get("kind") == "missing_linked_record":
                        lines.extend([f"Provenance failure: missing {issue.get('target_section')} record {issue.get('target_id')} in {key} record {row.get('id', record_index)}.", ""])
    unverified_independence = [row for row in _rows(graph.get("evidence_independence"))
                               if row.get("assessment") == "unknown" or row.get("validation_issue")]
    if unverified_independence:
        lines.extend(["## Evidence independence", ""])
        for row in unverified_independence:
            identifier = row.get("evidence_id", "unknown")
            assessment = row.get("assessment", "unknown")
            reason = row.get("validation_issue") or row.get("reason") or "No reason recorded."
            lines.extend([f"Evidence {identifier} · {assessment}. {reason}", ""])
    if graph.get("withheld_claims"):
        lines.extend(["## Withheld claims", "", "Retained for inspection; excluded from active output.", ""])
        for record in graph["withheld_claims"]:
            lines.extend([f"### {record['claim']['id']} · {record['status']}", "", record['claim']['text'], "", record['reason'], ""])
    if graph.get("caveats"):
        lines.extend(["## Caveats", "", *[str(x) for x in graph["caveats"]], ""])
    lines.extend(["## References", ""])
    for ref in _rows(graph.get("references")):
        paper = ref.get("paper", {})
        lines.append(f'{ref.get("id")} · {paper.get("title", "Unknown source")} · {paper.get("doi") or paper.get("url") or "See saved source graph"}')
        lines.extend('Invalid source record ' + str(ref.get('id')) + ': ' + issue
                     for issue in paper.get('extra', {}).get('source_record_issues', []))
    return "\n".join(lines).rstrip() + "\n"


def _save_markdown(path: Path, graph: dict):
    body = render_markdown(graph)
    if body is None:
        path.unlink(missing_ok=True)  # Remove a stale derived stub, never source/research records.
        return
    temporary = path.with_name(path.name + ".export.tmp")
    temporary.write_text(body, encoding="utf-8")
    temporary.replace(path)


def export_bundle(bundle: str | Path, *, source_dir: str | Path | None = None,
                  research_dir: str | Path | None = None) -> dict:
    """Export committed stages into answer/run/access artifacts, including live runs.

    Source, research and audit JSON remain the canonical scientific records.
    Missing fields remain unknown. ``run.json`` owns lifecycle status/timestamps;
    the runtime must set them before calling this function.
    """
    bundle = Path(bundle).resolve()
    source = Path(source_dir).resolve() if source_dir else next(
        (p for p in (bundle / "common", bundle / "research") if (p / "passages").is_dir()), bundle)
    research = Path(research_dir).resolve() if research_dir else (
        bundle / "research" if (bundle / "research").is_dir() else bundle)
    payload = _load(research / "payload.json", {})
    payload = payload if isinstance(payload, dict) else {}
    accounting = payload.get("accounting", {})
    accounting = accounting if isinstance(accounting, dict) else {}
    if payload.get("verification", {}).get("version") or payload.get("research_status") == "candidate_research_pending_audit":
        investigation = payload  # Final supported claims; original investigation is immutable history.
    else:
        investigation = _load(research / "investigation.json", payload.get("research", payload))
        investigation = investigation if isinstance(investigation, dict) else {}
    selection = _load(research / "selection.json", payload.get("selection", {}))
    selection = selection if isinstance(selection, dict) else {}
    from .coverage_protocol import published_question_plan, restore_review_reason
    reviewed = [restore_review_reason(row) for row in
                _rows(_load(research / "reviewed-papers.json", payload.get("reviewed_papers", [])))]
    plan = _load(bundle / "question-plan.json", _load(source / "question-plan.json", payload.get("question_plan", {})))
    plan = plan if isinstance(plan, dict) else {}
    run = _load(bundle / "run.json", {})
    run = run if isinstance(run, dict) else {}
    capacity_hold = run.get("capacity_hold") or {}
    if run.get("status") == "capacity_paused" and capacity_hold.get("role") == "research":
        # The research turn has not completed and no claim has been audited.
        payload = dict(payload, withheld_claims=[
            {"claim": claim, "status": "withheld", "reason": "Research paused before independent audit."}
            for claim in _rows(investigation.get("claims")) if isinstance(claim.get("text"), str)])
        investigation = {}
    context = _load(bundle / "run-context.json", {})
    question = plan.get("question") or run.get("question") or context.get("question") or "?"
    refs = {r["id"]: r for r in _rows(_load(source / "references.json", payload.get("references", []))) if r.get("id")}
    receipts = []
    receipt_dir = source / "download-receipts" if (source / "download-receipts").is_dir() else bundle / "download-receipts"
    for path in sorted(receipt_dir.glob("*.json")):
        receipt = _load(path, {})
        if not isinstance(receipt, dict):
            continue
        disposition = receipt.get("disposition", receipt)
        receipts.append(disposition)
        ref = receipt.get("reference")
        if isinstance(ref, dict) and ref.get("id"):
            refs[ref["id"]] = ref
    from .candidate_index import CandidateIndex, NAME as CANDIDATE_INDEX
    candidates, candidate_count = {}, 0
    if (source / CANDIDATE_INDEX).is_file():
        with CandidateIndex(source) as index:
            candidate_count = index.count()
            candidates = index.selected(refs, projection=True)
    else:
        seen = set()
        try:
            for row in jsonl.records(source / 'candidates.jsonl'):
                if isinstance(row, dict) and row.get('id'):
                    seen.add(row['id'])
                    if row['id'] in refs:
                        candidates[row['id']] = row
        except (OSError, ValueError):
            pass
        candidate_count = len(seen)
    spans = {}
    for path in sorted((source / "passages").glob("*.jsonl")):
        for row in jsonl.records(path):
            if isinstance(row, dict) and row.get("id"):
                spans[row["id"]] = row
    # Older acquisition receipts may predate a newly observed preview marker.
    # Derive its label from committed source text without rewriting that receipt.
    for ref in refs.values():
        try:
            text = (source / ref["text_file"]).read_text(encoding="utf-8")
        except (KeyError, OSError):
            continue
        if re.search(r"article[- ]preview|section snippets|access through your organization|purchase this article|preview\s+of\s+subscription\s+content", text, re.I):
            ref.update(preview_marker_detected=True, full_text_status="preview_suspected")
    preview_count = sum(bool(r.get("preview_marker_detected") or r.get("full_text_status") == "preview_suspected") for r in refs.values())
    selected = set(selection.get("selected_for_review_ids", []))
    eligible_reviews = [(index, r) for index, r in enumerate(reviewed, 1)
                if r.get("work_id") in selected and r.get("eligibility") in ("core", "supporting")
                and r.get("passage_ids_read") and str(r.get("substantive_review_note", "")).strip() and r.get("investigated_sections")
                and r.get("work_id") in refs and not refs[r["work_id"]].get("preview_marker_detected")
                and refs[r["work_id"]].get("full_text_status") != "preview_suspected"
                and all(pid in spans and spans[pid].get("reference_id", spans[pid].get("source_id")) == r["work_id"]
                        for pid in r.get("passage_ids_read", []))]
    admitted, review_record_indices = {}, {}
    for index, review in eligible_reviews:
        identifier = review["work_id"]
        admitted.setdefault(identifier, review)  # Match the audit binder's first eligible record.
        review_record_indices.setdefault(identifier, []).append(index)
    review_record_issues = [{"kind": "duplicate_review_record", "work_id": identifier,
                            "record_count": len(indices), "counted_record_index": indices[0],
                            "eligible_record_indices": indices}
                           for identifier, indices in review_record_indices.items() if len(indices) > 1]
    additional_reviewed = {sid: r for sid, r in admitted.items() if refs[sid].get('source_kind')}
    publications, counted, seen_bodies = {}, {}, set()
    for sid, row in admitted.items():
        ref = refs[sid]
        if ref.get('source_kind'): continue
        doi = str(ref.get("doi") or "").casefold().removeprefix("https://doi.org/").removeprefix("http://doi.org/")
        body = ref.get("body_sha256")
        identity = doi or body or sid
        if identity in publications or body and body in seen_bodies:
            continue
        publications[identity] = [row]
        counted[sid] = row
        if body:
            seen_bodies.add(body)
    admitted = {**counted, **additional_reviewed}
    for issue in review_record_issues:
        issue["retained_record_index"] = issue["counted_record_index"]
        if issue["work_id"] not in admitted:
            issue["counted_record_index"] = None  # Duplicate publication/version, not another counted paper.
    roles = Counter(row["eligibility"] for row in counted.values())
    audit_receipt = _load(bundle / "audit-receipt.json", _load(research / "audit-receipt.json", {}))
    audit_receipt = audit_receipt if isinstance(audit_receipt, dict) else {}
    audit_model = audit_receipt.get("model") or run.get("audit_model") or run.get("reviewer_model")
    audit_effort = audit_receipt.get("reasoning_effort") or run.get("audit_effort") or run.get("reviewer_reasoning_effort")
    graph = {"question": question, "model": run.get("model", "gpt-6.1-sol"),
             "executive_summary": investigation.get("executive_summary", []), "claims": [],
             "evidence": [], "passages": [], "references": [], "study_results": [],
             "caveats": investigation.get("caveats", []), "next_questions": investigation.get("next_questions", []),
             "unanswered": [dict(g, text=g.get("description", "")) for g in _rows(investigation.get("gaps"))],
             "gaps": investigation.get("gaps", []), "contradictions": investigation.get("contradictions", []),
             "residue": investigation.get("residue", []), "scope_note": investigation.get("scope_note", ""),
             "source_check_method": "independent_full_paper_audit", "source_check_model": audit_model,
             "source_check_reasoning_effort": audit_effort, "source_checks": [], "binding_issues": []}
    efficiency = _load(research / "efficiency.json", _load(bundle / "source-efficiency.json", {}))
    efficiency = efficiency if isinstance(efficiency, dict) else {}
    used_passages = {pid for comparison in _rows(efficiency.get("comparisons"))
                     for pid in _unique(comparison.get("passage_ids", []))}
    evidence_map = {}
    raw_evidence = _rows(investigation.get("evidence"))
    evidence_counts = Counter(e.get("id") for e in raw_evidence)
    duplicate_evidence_ids = {key for key, count in evidence_counts.items() if count > 1}
    for identifier, count in evidence_counts.items():
        if count > 1:
            graph["binding_issues"].append({"kind": "duplicate_evidence_id", "evidence_id": identifier,
                                            "record_count": count,
                                            "reason": "Distinct evidence packets share this ID; an ID-only link cannot select one occurrence."})
    # Unknown typed links are reserved too: generating their ID must not repair them.
    reserved_evidence_ids = set(evidence_counts) | set(_typed_links(investigation, "evidence_ids")) | set(_typed_links(efficiency, "evidence_ids"))
    allocated_evidence_ids = set()

    def derived_id(base):
        identifier, suffix = base, 0
        while identifier in reserved_evidence_ids or identifier in allocated_evidence_ids:
            suffix += 1
            identifier = f"{base}~{suffix}"
        allocated_evidence_ids.add(identifier)
        return identifier

    evidence_occurrences = Counter()
    for evidence in raw_evidence:
        identifier = evidence["id"]
        evidence_occurrences[identifier] += 1
        occurrence = evidence_occurrences[identifier]
        ambiguous = identifier in duplicate_evidence_ids
        identifiers = _unique(evidence.get("passage_ids", []))
        evidence_map.setdefault(identifier, [identifier] if ambiguous else [])
        if not identifiers or not any(pid in spans for pid in identifiers):
            issue = {"kind": "lacks_verbatim", "evidence_id": identifier}
            item = {"id": identifier, "origin_evidence_id": identifier, "paragraph_id": None,
                    "passage_ids": identifiers, "verbatim_status": "unavailable" if identifiers else "missing",
                    "interpretation": evidence.get("interpretation", ""), "relation": evidence.get("relation")}
            if ambiguous:
                issue["evidence_occurrence"] = occurrence
                item.update(evidence_occurrence=occurrence, navigation_id=derived_id(f"{identifier}~occurrence{occurrence}.1"))
            if not identifiers:
                graph["binding_issues"].append(issue)
            graph["evidence"].append(item)
            if not ambiguous:
                evidence_map[identifier].append(identifier)
        for n, pid in enumerate(identifiers, 1):
            span = spans.get(pid)
            if span is None:
                issue = {"kind": "missing_passage", "evidence_id": identifier, "passage_id": pid}
                if ambiguous:
                    issue["evidence_occurrence"] = occurrence
                graph["binding_issues"].append(issue)
                continue
            eid = identifier if len(identifiers) == 1 else derived_id(f"{identifier}.{n}")
            item = {"id": eid, "origin_evidence_id": identifier, "paragraph_id": pid,
                    "quote": span.get("text", ""), "interpretation": evidence.get("interpretation", ""),
                    "relation": evidence.get("relation", "supports")}
            if ambiguous:
                item.update(evidence_occurrence=occurrence, navigation_id=derived_id(f"{identifier}~occurrence{occurrence}.{n}"))
            graph["evidence"].append(item)
            if not ambiguous:
                evidence_map[identifier].append(eid)
            used_passages.add(pid)
    raw_study_results = _rows(investigation.get("study_results"))
    if run.get("study_table_version"):
        from .review_protocol import readable_versions
        from .study_table import resolve_outcomes
        raw_study_results = resolve_outcomes(raw_study_results, readable_versions(bundle)[0])
    study_counts = Counter(r.get("id") for r in raw_study_results)
    for identifier, count in study_counts.items():
        if count > 1:
            graph["binding_issues"].append({"kind": "duplicate_study_result_id", "study_result_id": identifier,
                                            "record_count": count,
                                            "reason": "Distinct recorded study results share this ID; the linked measurement is ambiguous."})
    raw_claims = _rows(investigation.get("claims"))
    claim_counts = Counter(c.get("id") for c in raw_claims)
    for summary_index, summary in enumerate(graph["executive_summary"], 1):
        text = summary if isinstance(summary, str) else summary.get("text", "") if isinstance(summary, dict) else ""
        links = _unique(summary.get("claim_ids", [])) if isinstance(summary, dict) else []
        if isinstance(text, str) and text.strip() and not links:
            graph["binding_issues"].append({"kind": "lacks_claim_binding", "summary_index": summary_index})
        if isinstance(summary, dict):
            for identifier in _unique(summary.get("claim_ids", [])):
                if identifier not in claim_counts:
                    graph["binding_issues"].append({"kind": "missing_summary_claim", "summary_index": summary_index, "claim_id": identifier})
    for section in ("gaps", "contradictions", "residue"):
        for record_index, record in enumerate(_rows(graph.get(section)), 1):
            for kind, available in (("claim", claim_counts), ("evidence", evidence_counts)):
                for identifier in _unique(record.get(kind + "_ids", [])):
                    if identifier not in available:
                        graph["binding_issues"].append({"kind": "missing_linked_" + kind, "section": section,
                                                        "record_id": record.get("id"), "record_index": record_index,
                                                        kind + "_id": identifier})
    for record_index, record in enumerate(_rows(graph.get("next_questions")), 1):
        for target, key in (("gaps", "gap_ids"), ("residue", "residue_ids")):
            available = {r.get("id") for r in _rows(graph.get(target))}
            for identifier in _unique(record.get(key, [])):
                if identifier not in available:
                    graph["binding_issues"].append({"kind": "missing_linked_record", "section": "next_questions",
                                                    "record_id": record.get("id"), "record_index": record_index,
                                                    "target_section": target, "target_id": identifier})
    duplicate_claim_ids = {identifier for identifier, count in claim_counts.items() if count > 1}
    for identifier, count in claim_counts.items():
        if count > 1:
            graph["binding_issues"].append({"kind": "duplicate_claim_id", "claim_id": identifier,
                                            "record_count": count,
                                            "reason": "The recorded ID identifies distinct claims; ID-only links and audit checks are ambiguous."})
    occurrences = Counter()
    for claim in raw_claims:
        identifier = claim.get("id")
        occurrences[identifier] += 1
        occurrence = occurrences[identifier]
        if not _unique(claim.get("evidence_ids", [])):
            issue = {"kind": "lacks_evidence", "claim_id": identifier}
            if identifier in duplicate_claim_ids:
                issue["claim_occurrence"] = occurrence
            graph["binding_issues"].append(issue)
        for key in _unique(claim.get("evidence_ids", [])):
            if key not in evidence_map:
                issue = {"kind": "missing_evidence", "claim_id": identifier, "evidence_id": key}
                if identifier in duplicate_claim_ids:
                    issue["claim_occurrence"] = occurrence
                graph["binding_issues"].append(issue)
        for key in _unique(claim.get("study_result_ids", [])):
            if key not in study_counts:
                issue = {"kind": "missing_study_result", "claim_id": identifier, "study_result_id": key}
                if identifier in duplicate_claim_ids:
                    issue["claim_occurrence"] = occurrence
                graph["binding_issues"].append(issue)
        u = claim.get("uncertainty", {})
        expected_score = {"low": 1, "moderate": 2, "high": 3}.get(u.get("class"))
        if expected_score is not None and type(u.get("score")) is int and u.get("score") != expected_score:
            issue = {"kind": "uncertainty_mismatch", "claim_id": identifier,
                     "recorded_class": u.get("class"), "recorded_score": u.get("score")}
            if identifier in duplicate_claim_ids:
                issue["claim_occurrence"] = occurrence
            graph["binding_issues"].append(issue)
        record = dict(claim, freshness=claim.get("freshness") or unknown_freshness(),
                      uncertainty_class=u.get("class"), uncertainty_score=u.get("score"),
                      uncertainty_rationale=u.get("rationale", ""),
                      evidence_ids=[eid for key in claim.get("evidence_ids", []) for eid in (evidence_map.get(key) or [key])])
        if identifier in duplicate_claim_ids:
            record["claim_occurrence"] = occurrence
        graph["claims"].append(record)
    field_map = RESULT_FIELD_NAMES
    type_map = {"measured": "observed_measurement", "fitted": "fitted_estimate", "simulated": "predicted_contrast"}
    study_occurrences = Counter()
    for record in raw_study_results:
        study_occurrences[record.get("id")] += 1
        fields = {}
        sources = _unique(record.get("reference_ids", []))
        for sid in sources:
            if sid not in refs:
                issue = {"kind": "missing_study_reference", "study_result_id": record.get("id"), "reference_id": sid}
                if study_counts[record.get("id")] > 1:
                    issue["study_result_occurrence"] = study_occurrences[record.get("id")]
                graph["binding_issues"].append(issue)
        for name, f in record.get("fields", {}).items():
            if isinstance(f, dict):
                ids = _unique(f.get("passage_ids", []))
                fields[field_map.get(name, name)] = {"value": f.get("text"), "paragraph_ids": ids}
                used_passages.update(ids)
                missing = ([{"kind": "lacks_study_passage"}] if not ids else
                           [{"kind": "missing_study_passage", "passage_id": pid} for pid in ids if pid not in spans])
                for issue in missing:
                    issue.update(study_result_id=record.get("id"), field=field_map.get(name, name))
                    if study_counts[record.get("id")] > 1:
                        issue["study_result_occurrence"] = study_occurrences[record.get("id")]
                    graph["binding_issues"].append(issue)
                for pid in ids:
                    span = spans.get(pid)
                    sid = span.get("reference_id", span.get("source_id")) if span is not None else None
                    if span is not None and sid not in sources:
                        issue = {"kind": "undeclared_study_reference", "study_result_id": record.get("id"),
                                 "field": field_map.get(name, name), "passage_id": pid,
                                 "reference_id": sid, "declared_reference_ids": sources}
                        if study_counts[record.get("id")] > 1:
                            issue["study_result_occurrence"] = study_occurrences[record.get("id")]
                        graph["binding_issues"].append(issue)
        exported = dict(record, source_id=sources[0] if len(sources) == 1 else None,
                        source_ids=sources, fields=fields,
                        result_type=type_map.get(record.get("result_type"), record.get("result_type")))
        from .study_table import document_versions, export_result
        owners = {pid: span.get("reference_id", span.get("source_id")) for pid, span in spans.items()}
        exported.update(export_result(record, owners, refs), document_versions=document_versions(sources, refs))
        if study_counts[record.get("id")] > 1:
            exported["study_result_occurrence"] = study_occurrences[record.get("id")]
        graph["study_results"].append(exported)
    if "studies" in investigation or (run.get("study_table_version") and investigation):
        from .study_table import (export as export_studies, issues as study_issues, passage_ids, result_issues,
                                  result_passage_ids, summary)
        studies = investigation.get("studies")
        graph["studies"] = export_studies(studies, refs)
        graph["study_summary"] = summary(studies)
        if run.get("study_table_version"):
            located = {pid: {"reference_id": span.get("reference_id", span.get("source_id"))} for pid, span in spans.items()}
            graph["binding_issues"].extend(dict(issue, section="studies") for issue in study_issues(
                studies, references=refs, passages=located, reviews=list(admitted.values()), plan=plan))
            from .review_protocol import readable_versions
            recorded, unreadable = readable_versions(bundle)
            if unreadable:
                graph["binding_issues"].append({"kind": "protocol_unreadable", "section": "studies", "reason": unreadable})
            graph["protocol_outcomes"] = [dict(outcome, protocol_version=version["sha256"], protocol_version_number=version["number"])
                                          for version in recorded for outcome in version.get("outcomes", [])]
            graph["binding_issues"].extend(dict(issue, section="studies") for issue in result_issues(
                raw_study_results, studies, versions=None if unreadable else recorded, passages=located))
            from .methods_search import working_file
            from .study_editions import FILE as EDITIONS, stale_claims
            located_editions = working_file(bundle, EDITIONS) or working_file(source, EDITIONS)
            editions = _load(located_editions, []) if located_editions else []
            graph["study_table_editions"] = editions if isinstance(editions, list) else []
            if graph["study_table_editions"]:
                latest = graph["study_table_editions"][-1]
                graph["study_table_edition"] = {"number": latest.get("number"), "sha256": latest.get("sha256")}
                graph["binding_issues"].extend(dict(issue, section="studies")
                                               for issue in stale_claims(graph["study_table_editions"], investigation))
            if run.get("synthesis_version"):
                from . import synthesis
                from .corrections import study_result_issues
                invalid_results = study_result_issues(payload).keys()
                syntheses = [row for row in _rows(investigation.get("syntheses"))
                              if invalid_results.isdisjoint(row.get("study_result_ids", []))]
                graph["syntheses"] = synthesis.export(syntheses, raw_study_results)
                graph["binding_issues"].extend(dict(issue, section="syntheses") for issue in synthesis.issues(
                    syntheses, raw_study_results, investigation.get("claims"),
                    None if unreadable else recorded))
                graph["binding_issues"].extend(dict(issue, section="syntheses")
                                               for issue in synthesis.stale(graph["study_table_editions"], investigation))
                from .analysis_import import attach
                attach(bundle, graph)
        used_passages.update(pid for pid in passage_ids(studies) if pid in spans)
        used_passages.update(pid for pid in result_passage_ids(raw_study_results) if pid in spans)
    audit = _load(bundle / "audit" / "audit.json", _load(bundle / "audit.json", {}))
    audit = audit if isinstance(audit, dict) else {}
    recorded_audit = payload.get("independent_audit")
    if (payload.get("verification") and isinstance(recorded_audit, dict)
            and isinstance(recorded_audit.get("standard_version"), int) and recorded_audit["standard_version"] >= 2):
        audit = recorded_audit  # A newer sidecar can survive an interrupted verification round.
    audit_case = _audit_record(audit)
    if audit_case.get("standard_version"):
        from .audit_validation import current, snapshot, matches_investigation
        from .corrections import audit_basis, project_summary
        checked_payload = audit_basis(payload)
        current_claims = {c["id"]: c for c in investigation.get("claims", [])}
        originals = {c["id"]: c for c in checked_payload.get("claims", [])} if payload.get("verification") else {}
        inputs_changed = not matches_investigation(payload, investigation)
        if payload.get("verification") and audit_case["standard_version"] >= 2:
            summary, _ = project_summary(checked_payload, audit_case, payload.get("claim_revisions", []), current_claims)
            if graph["executive_summary"] != summary:
                graph["executive_summary"] = summary
                graph["caveats"] = [*graph["caveats"],
                    "Saved executive summary differs from its audited projection. The answer uses the audited paragraphs."]
        checked_ids = {c.get("claim_id") for c in _rows(audit_case.get("claim_checks"))}
        stale = inputs_changed or bool(current_claims.keys() - checked_ids)
        verified_checks = []
        for check in _rows(audit_case.get("claim_checks")):
            claim = current_claims.get(check.get("claim_id"))
            if inputs_changed or claim is not None and not current(
                    checked_payload, claim, check, original=originals.get(claim["id"]), audit=audit_case):
                check = dict(check, assessment="not_checked",
                    reason="Scientific inputs changed since this verdict; a fresh audit is required.")
                check.pop('figures_not_checked_passage_ids', None)
                check.pop('figure_equivalences', None)
                if 'uncited_figures' in check:
                    check.pop('uncited_figures')
                    check.pop('reviewer_reason', None)
                    issues = check.get('issue_types')
                    check['issue_types'] = [i for i in _unique(issues if isinstance(issues, list) else [])
                                            if i != 'figure_not_in_cited_passage']
                stale = True
            verified_checks.append(check)
        audit_case = dict(audit_case, claim_checks=verified_checks,
            audit_complete=audit_case.get("audit_complete", False) and not stale)
        if inputs_changed or snapshot(checked_payload, audit=audit_case) != audit_case.get("snapshot_sha256"):
            audit_case["evidence_checks"] = [dict(check, assessment="unknown",
                validation_issue="Scientific inputs changed since the independence assessment")
                for check in audit_case.get("evidence_checks", [])]
    used_passages.update(p["id"] for r in payload.get("withheld_claims", []) for e in r.get("evidence", []) for p in e.get("verbatims", []))
    used_passages.update(p["id"] for e in _rows(payload.get("withheld_evidence")) for p in e.get("verbatims", []))
    used_passages.update(p for c in audit_case.get("evidence_checks", []) for p in c.get("passage_ids", []))
    used_passages.update(p for f in audit_case.get("findings", []) for p in f.get("passage_ids", []))
    used_passages.update(p for batch in payload.get("verification", {}).get("premise_audits", [])
                         for check in batch["checks"] for p in check["passage_ids"])
    from .audit_validation import passage_issues
    mismatches = passage_issues(payload)
    check_rows = _rows(audit_case.get("claim_checks"))
    check_counts = Counter(c.get("claim_id") for c in check_rows)
    checks = {c.get("claim_id"): c for c in check_rows if check_counts[c.get("claim_id")] == 1}
    duplicate_check_ids = {identifier for identifier, count in check_counts.items() if count > 1}
    duplicate_reason = "Multiple recorded audit checks share this claim ID; no single verdict or uncertainty recommendation can be assigned."
    for identifier in sorted(duplicate_check_ids, key=str):
        graph["binding_issues"].append({"kind": "duplicate_audit_check", "claim_id": identifier,
                                       "record_count": check_counts[identifier], "reason": duplicate_reason})
    prior_state = _load(bundle / "research-state.json", _load(source / "research-state.json", None))
    # Evidence withheld with other claims stays a valid, disclosed basis for an active claim's recommendation.
    withheld_evidence_ids = {e.get("id") for e in _rows(payload.get("withheld_evidence"))}
    evidence_ids = [e.get("id") for e in _rows(investigation.get("evidence"))] + sorted(withheld_evidence_ids, key=str)
    lifecycle = run_phase(run)
    # A stopped run without a recorded audit will not receive one.
    active = lifecycle in ("planning", "researching", "reading", "acquiring", "auditing", "correcting", "in_progress", "indexing_local_text")
    paused = lifecycle == "capacity_paused"
    unaudited, unaudited_reason = (("pending", "The model capacity wait ended before audit completed.") if paused else
        ("pending", "Audit pending.") if active else ("not_run", "No independent audit was run."))
    for claim in graph["claims"]:
        ambiguous = claim["id"] in duplicate_claim_ids
        check = {} if ambiguous else checks.get(claim["id"], {})
        recorded_checks = [r for r in check_rows if r.get("claim_id") == claim["id"]] if claim["id"] in duplicate_check_ids else []
        if recorded_checks and not ambiguous:
            check = {"assessment": "not_checked", "reason": duplicate_reason,
                     "uncertainty_review": {"reason": duplicate_reason},
                     "passage_ids": [pid for r in recorded_checks for pid in _unique(r.get("passage_ids", r.get("paragraph_ids", [])))]}
        assessment = check.get("assessment", "not_checked")
        # "Corrected" can describe a proposed correction, not a published rewrite.
        normalized = {"correction_needed": "correction_needed", "partly_supported": "unresolved"}.get(assessment, assessment)
        ids = _unique(check.get("passage_ids", check.get("paragraph_ids", [])))
        used_passages.update(ids)
        recommendation = uncertainty_review(check, state=prior_state, evidence_ids=evidence_ids)
        withheld = [e for e in recommendation["evidence_ids"] if e in withheld_evidence_ids]
        if withheld:
            recommendation["withheld_evidence_ids"] = withheld
            recommendation["limitations"].append("Recommendation also cites evidence withheld from active output: "
                                                 + ", ".join(withheld) + ". It is retained in withheld_evidence.")
        bound_check = dict(check, claim_id=claim["id"], assessment=normalized,
                           raw_assessment=assessment, paragraph_ids=ids,
                           reason=("Duplicate claim ID; the ID-only audit record cannot be assigned to this occurrence."
                                   if ambiguous else check.get("reason", unaudited_reason if not audit else "Not checked in the recorded audit scope.")),
                           correction_applied=any(r.get("action") == "revise" and claim["id"] in r.get("replacement_claim_ids", [])
                               for h in payload.get("claim_revisions", []) for r in h.get("responses", [])),
                           uncertainty_review=recommendation)
        if recorded_checks:
            bound_check["recorded_checks"] = recorded_checks
        if ambiguous:
            bound_check["claim_occurrence"] = claim["claim_occurrence"]
        graph["source_checks"].append(bound_check)
    used_sources = set(admitted) | {sid for result in raw_study_results for sid in _unique(result.get("reference_ids", []))}
    source_texts = {}
    # Keep unreferenced mismatches inspectable without counting them as research citations.
    for pid in sorted(used_passages | mismatches.keys()):
        span = spans.get(pid)
        if not span:
            graph["binding_issues"].append({"kind": "missing_linked_passage", "passage_id": pid})
            continue
        sid = span.get("reference_id", span.get("source_id"))
        used_sources.add(sid)
        ref = refs.get(sid, {})
        if sid not in source_texts:
            try:
                source_texts[sid] = (source / ref["text_file"]).read_text(encoding="utf-8")
            except (KeyError, OSError):
                source_texts[sid] = None
        text = source_texts[sid]
        a, z = span.get("start"), span.get("end")
        anchored = (pid not in mismatches and isinstance(text, str) and type(a) is int and type(z) is int
                    and 0 <= a < z <= len(text) and text[a:z] == span.get("text"))
        if not anchored:
            graph["binding_issues"].append({"kind": "span_mismatch", "passage_id": pid})
        graph["passages"].append(dict(span, source_id=sid, kind="fulltext", anchored=anchored))
    anchored_by_id = {p["id"]: p["anchored"] for p in graph["passages"]}
    for evidence in graph["evidence"]:
        evidence["anchored"] = anchored_by_id.get(evidence["paragraph_id"], False)
    accepted = []
    for sid in sorted(s for s in used_sources if isinstance(s, str)):
        ref = refs.get(sid)
        if not ref:
            graph["binding_issues"].append({"kind": "missing_reference", "reference_id": sid})
            continue
        c = candidates.get(sid, {})
        paper_path = source / ref.get("file", "")
        text_path = source / ref.get("text_file", "")
        local_file = "papers/" + paper_path.name if paper_path.is_file() else None
        local_text = f"papers/{sid}.txt" if text_path.is_file() else None
        if local_file:
            if ref.get("body_sha256") and hashlib.sha256(paper_path.read_bytes()).hexdigest() != ref["body_sha256"]:
                graph["binding_issues"].append({"kind": "body_hash_mismatch", "reference_id": sid})
            _copy(paper_path, bundle / local_file)
        if local_text:
            if ref.get("text_sha256") and hashlib.sha256(text_path.read_bytes()).hexdigest() != ref["text_sha256"]:
                graph["binding_issues"].append({"kind": "text_hash_mismatch", "reference_id": sid})
            _copy(text_path, bundle / local_text)
        metadata = record_metadata(ref)
        paper = {"ref": sid, "title": ref.get("title", c.get("title", sid)), "doi": ref.get("doi", c.get("doi")),
                 "authors": ref.get("authors", []), "year": ref.get("year", c.get("year")),
                 "url": (ref.get('record_url') or ref.get('url')) if metadata else ((ref.get("openalex_id") or ref.get("url")) if ref.get("adapter") == "local_text" else "https://openalex.org/" + sid), "abstract": c.get("abstract", ""),
                 "extra": {**({"adapter": "local_text", "local_source": ref.get("local_source"), "full_text_status": ref.get("full_text_status")} if ref.get("adapter") == "local_text" else {}),
                           **metadata,
                           **({"paper_metadata": ref["paper_metadata"]} if ref.get("paper_metadata") is not None else {}),
                           "local_file": local_file, "text_sha256": ref.get("text_sha256"), "body_sha256": ref.get("body_sha256")}}
        graph["references"].append({"id": sid, "kind": "fulltext", "paper": paper, "text_url": ref.get("url"),
                                    "text_chars": ref.get("text_chars"), "review": admitted.get(sid),
                                    "role": admitted.get(sid, {}).get("eligibility", "cited_context")})
        if local_file and local_text:
            accepted.append({"paper": paper, "file_path": local_file, "text_path": local_text,
                             "content_kind": ref.get("content_kind"), "text_chars": ref.get("text_chars"),
                             "reviewed": sid in admitted, "cached_credits": 0})
    groups = {}
    for row in admitted.values():
        for group in _unique(row.get("related_study_ids", [])):
            groups.setdefault(group, []).append(row["work_id"])
    covered = len(publications)
    target = run.get("minimum_papers", run.get("target_papers", run.get("target_publications", 50)))
    study_count = _study_count(investigation, reviewed)
    coverage = {"selection_method": run.get("selection_method", "coverage-guided"), "target_papers": target, "reviewed_papers": covered,
                "core_papers": roles.get("core", 0), "supporting_papers": roles.get("supporting", 0),
                "uncertain_papers": accounting.get("uncertain_publications", 0),
                "uncertain_paper_ids": list(accounting.get("uncertain_publication_ids", [])),
                "cited_sources": len({p["source_id"] for p in graph["passages"] if p["id"] in used_passages}),
                "available_papers": len(refs) - preview_count, "retrieved_sources": len(refs),
                "preview_suspected_sources": preview_count, "discovered_candidates": candidate_count,
                "assessed_candidates": len(set(selection.get("assessed_candidate_ids", []))),
                "decision_records": len(_rows(selection.get("decisions"))), "related_report_groups": groups,
                "independent_study_count": study_count["count"] if study_count and not study_count["uncertain"] else None,
                "duplicate_version_groups": [[r["work_id"] for r in group] for group in publications.values() if len(group) > 1],
                "stopping_reason": selection.get("stopping_reason"),
                "scarcity_statement": accounting.get("scarcity_statement"),
                "scarcity_independently_certified": accounting.get("scarcity_independently_certified", False),
                "counts_scope": "Reviewed papers require selected admission, core/supporting eligibility, read passages and a substantive review note. Related reports may share participants or studies; paper count is not independent study count."}
    if study_count is not None:
        coverage["study_count"] = study_count
    if run.get('citation_graph_requested'):
        citation_leads = _load(bundle/'citation-leads.json', None)
        coverage['citation_leads'] = citation_leads if isinstance(citation_leads, dict) else None
        screened = {row.get('work_id') for row in _rows(selection.get('decisions'))
                    if row.get('decision') in ('include', 'exclude', 'defer')}
        coverage['unscreened_citation_leads'] = [
            lead['work_id'] for lead in _rows((coverage['citation_leads'] or {}).get('leads')) if lead['work_id'] not in screened
        ]
    if review_record_issues:
        coverage["review_record_issues"] = review_record_issues
    identity_exclusions = []
    for receipt in receipts:
        reason = receipt.get("reason") if receipt.get("status") == "publication_identity_unverified" else receipt.get("publication_identity_reason")
        if reason:
            identity_exclusions.append({"work_id": receipt.get("work_id"), "title": receipt.get("title"), "reason": reason})
    if identity_exclusions:
        coverage["publication_identity_exclusions"] = identity_exclusions
    search_progress = _load(source / "search-progress.json", _load(bundle / "search-progress.json", None))
    if isinstance(search_progress, dict):
        coverage["search_progress"] = search_progress
        if search_progress.get('candidate_metadata'):
            coverage['candidate_metadata'] = search_progress['candidate_metadata']
    corpus = _load(source / 'local-corpus.json', _load(bundle / 'local-corpus.json', {}))
    if corpus:
        coverage['local_corpus'] = {k: v for k, v in corpus.items() if k not in ('files', 'excluded_files')}
        coverage['local_corpus']['excluded_files_count'] = len(corpus.get('excluded_files', []))
    if run.get('local_text'):
        coverage['local_corpus_progress'] = _load(bundle / 'local-corpus-progress.json', {})
    if run.get('additional_sources'):
        coverage['additional_sources'] = _load(source / 'additional-sources.json', [])
        coverage['additional_documents_reviewed'] = len(additional_reviewed)
        coverage['available_papers'] = sum(not ref.get('source_kind') and not ref.get('preview_marker_detected')
                                           and ref.get('full_text_status') != 'preview_suspected' for ref in refs.values())
    graph["coverage"] = coverage
    profile = _load(bundle / "profile.json", {})
    profile = profile if isinstance(profile, dict) else {}
    profile_roles = dict(_profile_roles(profile))
    for role in ("research", "audit"):
        receipt = _load(bundle / (role + "-receipt.json"), _load(research / (role + "-receipt.json"), None))
        if isinstance(receipt, dict) and receipt.get("ended_at"):
            if role == "audit" and any(k.startswith("audit_") for k in profile_roles):
                continue
            usage = receipt.get("usage", {})
            profile_roles[role] = dict(receipt, active=False, tokens=usage.get("totals", {}),
                                       receipts=usage.get("receipts", []))
    for path in sorted((bundle / "rounds").glob("[0-9][0-9][0-9]/*-receipt.json")):
        role = path.name.removesuffix("-receipt.json")
        if role not in ("audit", "correction"):
            continue
        receipt = _load(path, {})
        if receipt.get("ended_at"):
            usage = receipt.get("usage", {})
            profile_roles[f"{role}_{path.parent.name}"] = dict(receipt, active=False,
                tokens=usage.get("totals", {}), receipts=usage.get("receipts", []))
    if profile_roles:
        profile = dict(profile, roles=profile_roles)
        if profile.get("active_role") in profile_roles and not profile_roles[profile["active_role"]].get("active"):
            profile["active_role"] = None
        _save(bundle / "profile.json", profile)
    model_receipts = _profile_receipts(profile) or _normalize_receipts(run.get("receipts"))
    graph["profile_summary"] = {"roles": _profile_roles(profile)}
    if efficiency:
        graph["source_efficiency"] = efficiency
        _save(bundle / "source-efficiency.json", efficiency)
    has_findings = has_native_findings(graph)
    status = ("in_progress" if lifecycle in ("planning", "researching", "reading", "acquiring", "auditing", "correcting")
              else "answered" if lifecycle in ("complete", "completed") and has_findings
              else "complete" if lifecycle == "answered" and not has_findings else lifecycle)
    # Neither a clarifying question nor a stopped run's claim-free summary answers the question.
    has_findings = answers_question(graph, status)
    requests = _load(source / "openalex-requests.json", _load(bundle / "openalex-requests.json", _load(bundle / "openalex-request-log.json", None)))
    by_origin = {e["id"]: e for e in payload.get("evidence", [])}
    for item in graph["evidence"]:
        item["premise_claim_ids"] = by_origin.get(item.get("origin_evidence_id", item["id"]), {}).get("premise_claim_ids", [])
    graph["export_policy"] = {"connector_version": 5} if payload.get("verification", {}).get("version") else {}
    graph["history_manifest"] = payload.get("history_manifest", [])
    graph["verification_progress"] = payload.get("verification_progress")
    graph["claim_links"] = payload.get("claim_links", [])
    graph["verification"] = {k: v for k, v in payload.get("verification", {}).items() if k != "audit_basis"}
    graph["withheld_claims"] = payload.get("withheld_claims", [])
    graph["withheld_evidence"] = payload.get("withheld_evidence", [])
    if paused:
        phase = capacity_hold.get("role", "research")
        round_index = capacity_hold.get("round")
        label = f"{phase} round {round_index}" if round_index is not None else phase
        if capacity_hold.get("reason") == "premise_audit_interrupted":
            note = f"The premise audit was interrupted. Resuming starts a fresh premise audit. {capacity_hold['message']}"
        else:
            note = f"The model capacity wait ended during {label}. That phase is saved for resumption."
            if phase == "audit" and round_index:
                note += " The active answer uses the last completed audit. Proposed revisions await their own audit."
        graph["caveats"].append(note)
    graph["claim_revisions"] = payload.get("claim_revisions", [])
    graph["claim_review_checks"] = payload.get("claim_review_checks", [])
    graph["evidence_independence"] = audit_case.get("evidence_checks", [])
    # An audit session that ran and stopped is reported as such, never as not run.
    latest_audit = next((r for r in reversed(_rows(payload.get("claim_revisions"))) if r.get("kind") == "audit"), {})
    stopped_audit = latest_audit.get("status") if latest_audit.get("status") in ("failed", "cancelled") else None
    graph["audit"] = {"status": stopped_audit or (unaudited if not audit else "complete" if audit_case.get("audit_complete") and not duplicate_claim_ids and not duplicate_check_ids else "partial"),
                       "standard_version": audit_case.get("standard_version"), "validation_issues": audit_case.get("validation_issues", []),
                       "model": audit_model, "reasoning_effort": audit_effort,
                       "checked_claims": sum(check.get("assessment") != "not_checked" for check in (audit_case.get("claim_checks", []) if payload.get("verification") else graph["source_checks"])),
                       "total_claims": len(audit_case.get("claim_checks", [])) if payload.get("verification") else len(graph["claims"]), "scope_note": audit.get("scope_note", audit_case.get("scope_note", "")),
                       "limitations": audit_case.get("limitations", []), "scores": audit_case.get("scores", {}),
                       "is_scientific_certification": False}
    run.update(kind="question", run_id=run.get("run_id", bundle.name), question=question,
               execution_mode=EXECUTION_MODE, selection_method=run.get("selection_method", "coverage-guided"), model=run.get("model", "gpt-6.1-sol"),
               reasoning_effort="xhigh", reviewer_model=audit_model, reviewer_reasoning_effort=audit_effort,
               generated_at=run.get("generated_at", run.get("started_at", context.get("started_at"))),
               status=status, runtime_status=lifecycle, answered=has_findings, receipts=model_receipts,
               discovered=candidate_count, accepted=len(accepted), available_unique_sources=len(refs),
               llm_calls=_profile_response_count(profile),
               papers_reviewed=covered, papers_core=roles.get("core", 0), papers_supporting=roles.get("supporting", 0),
               target_papers=target, preview_suspected_sources=preview_count, audit_status=graph["audit"]["status"], coverage=coverage,
               keyword_requests=sum(r.get("status") == 200 for r in requests if isinstance(r, dict)) if isinstance(requests, list) else run.get("keyword_requests"),
               search_scope="OpenAlex search across titles, abstracts, keywords and indexed full text; abstract relevance assessment followed by full-paper review.")
    access = {"accepted": accepted, "excluded": [r for r in receipts if r.get("status") not in ("downloaded_full_paper", "source_retrieved")],
              "scope_note": "Public full-paper copies; successful downloads alone do not establish full review."}
    if run.get('additional_sources'):
        from .source_adapters import LIMITATIONS
        run['search_scope'] += ' Additional provider-specific searches: ' + ', '.join(run['additional_sources']) + '.'
        access['scope_note'] += ' Additional records retain their source kinds; record retrieval is not full-paper review.'
        graph['caveats'] = list(dict.fromkeys([*graph.get('caveats', []), *(LIMITATIONS[n] for n in run['additional_sources'])]))
    if run.get('local_text'):
        from .local_text import SCOPE
        run.update(search_scope='Local UTF-8 text corpus; lexical FTS5 search across titles, metadata abstracts and saved text.', keyword_requests=0)
        access['scope_note'] = SCOPE
        graph['caveats'] = list(dict.fromkeys([*graph.get('caveats', []), SCOPE]))
    _save_markdown(bundle / "answer.md", graph)
    _save(bundle / "answer.json", graph)
    _save(bundle / "access.json", access)
    _save(bundle / "query-net.json", published_question_plan(plan))
    _save(bundle / "coverage.json", coverage)
    _save(bundle / "paper-selection.json", {"selection": selection, "reviewed_papers": reviewed})
    _save(bundle / "peer-review.json", {"audit": audit_case, "scope_note": audit.get("scope_note", ""), "raw_audit": audit})
    _save(bundle / "run.json", run)
    return {"run": run, "answer": graph, "access": access, "coverage": coverage}
