"""Run registry: every run gets a name, a brief, and one dashboard row.

Registry lives at runs/registry.json (local-only, gitignored). The daemon
and launcher register container runs at start/finish; adopt() takes in
older bundles. Writes are atomic (tmp + replace); reads tolerate a
missing file. Bundle parsing is defensive: missing files yield empty
lists and "unknown" fields, never an exception.
"""
from __future__ import annotations

import glob
import fcntl
import hashlib
import html
import json
import math
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from . import jsonl
from .processes import FINALIZATION_TIMEOUT_SECONDS
from .runtime_paths import data_root

ROOT = data_root()
# Overridable so tests and alternate checkouts isolate their registry; the
# daemon exports it for launcher children so hooks land in the same file.
REGISTRY = Path(os.environ.get("CANARY_RUNS_REGISTRY", ROOT / "runs" / "registry.json"))
# Operator env passthrough for launches (advanced mode; default runs need
# none of it). Daemon-managed vars (OUT, RUN_*, registry) are never passed.
LAUNCH_ENV_KEYS = ("CANARY_STAGE", "CANARY_TIMEOUT_S", "CANARY_WHEELS")
LAUNCH_ENV_MAXLEN = 2000


def sanitize_launch_env(env) -> dict:
    """Allowlisted launch env or ValueError; the launcher rechecks semantics."""
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise ValueError("env must be an object of KEY: value strings")
    clean = {}
    for key, value in env.items():
        if key not in LAUNCH_ENV_KEYS:
            raise ValueError(f"env key not allowed: {key!r}")
        if not isinstance(value, str) or len(value) > LAUNCH_ENV_MAXLEN:
            raise ValueError(f"env value for {key} must be a string <= 2000 chars")
        clean[key] = value
    return clean


def ambient_launch_env() -> dict:
    """Allowlisted keys from this process's environment (launcher hook)."""
    return {k: v for k in LAUNCH_ENV_KEYS if (v := os.environ.get(k))}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def load(path: str | Path = REGISTRY) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


@contextmanager
def _registry_lock(path: str | Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _save_locked(rows: list[dict], path: str | Path) -> None:
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(rows, indent=1) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save(rows: list[dict], path: str | Path = REGISTRY) -> None:
    with _registry_lock(path):
        _save_locked(rows, path)


def _upsert_locked(row: dict, path: str | Path) -> dict:
    rows = [r for r in load(path) if r.get("key") != row["key"]]
    rows.append(row)
    rows.sort(key=lambda r: str(r.get("started_at", "")))
    _save_locked(rows, path)
    return row


def upsert(row: dict, path: str | Path = REGISTRY) -> dict:
    with _registry_lock(path):
        return _upsert_locked(row, path)


def get(key: str, path: str | Path = REGISTRY) -> dict | None:
    return next((r for r in load(path) if r.get("key") == key), None)


def register_start(key: str, name: str, brief: str, kind: str = "?",
                   bundle: str = "", container: str = "", launch: str = "",
                   path: str | Path = REGISTRY,
                   launch_argv: list[str] | None = None,
                   launch_env: dict | None = None,
                   status: str = "running", run_spec_path: str = "", action_spec_path: str = "", worker: dict | None = None) -> dict:
    return upsert({"key": key, "name": name, "brief": brief, "run_id": "?",
                   "kind": kind, "status": status, "started_at": utcnow(),
                   "ended_at": None, "bundle": bundle, "container": container,
                   "launch": launch, "launch_argv": list(launch_argv or []),
                   "launch_env": dict(launch_env or {}), "run_spec_path": run_spec_path,
                   "action_spec_path": action_spec_path,
                   "worker": worker, "seed": "?", "profile": "?",
                   "maintenance": False, "model": "?", "usage": {},
                   "iterations": [], "improvements": [], "tally": {}}, path)


def register_finish(key: str, status: str = "done", bundle: str = "",
                    container: str = "", path: str | Path = REGISTRY) -> dict | None:
    with _registry_lock(path):
        rows = load(path)
        current = next((r for r in rows if r.get("key") == key), None)
        if current is None:
            return None
        if current.get("status") not in _ACTIVE_STATUS:
            return current  # terminal rows are immutable; late writers no-op
        target = Path(bundle or current.get("bundle", ""))
        recorded_end = None
        if target.is_dir():
            parsed = parse_bundle(target)
            if not parsed.get('ended_at_estimated') and _timestamp(parsed.get('ended_at')):
                recorded_end = parsed['ended_at']
            current.update({k: v for k, v in parsed.items()
                            if k != "bundle" and v not in (None, "?", {})})
            current["bundle"] = str(target)
        if status != "done" or current.get("status") in _ACTIVE_STATUS:
            current["status"] = status  # failed/interrupted win; done defers to bundle
        current["ended_at"] = recorded_end or utcnow()
        staged = current.get('run_spec_path')
        if staged and (status in (FINALIZATION_TIMED_OUT, 'interrupted') or
                       status == 'failed' and current.get('resuming_finalization')):
            from . import finalization
            progress = finalization.state(staged)
            current['finalization'] = progress
            current['can_resume_finalization'] = bool(progress and progress['audit_round'] is not None)
            if status == 'failed' and current['can_resume_finalization']:
                current['failure'] = 'Finalization resume failed. The validated audit checkpoint remains available.'
        else:
            current.pop('finalization', None)
            current.pop('can_resume_finalization', None)
        if status in ('done', 'cancelled'):
            current.pop('resuming_finalization', None)
        if status == FINALIZATION_TIMED_OUT:
            progress = current.get('finalization')
            detail = f" during {progress['phase'].replace('_', ' ')}" if progress else ''
            current.update(ended_at=utcnow(), duration_seconds=None, timing_source='registry',
                           failure=f'Processing after an audit or correction exceeded {FINALIZATION_TIMEOUT_SECONDS} seconds{detail}. '
                                   'Saved evidence remains available.')
            start = _timestamp(current.get('started_at'))
            if start:
                current['duration_seconds'] = (_timestamp(current['ended_at']) - start).total_seconds()
        current["ended_at_estimated"] = False
        if container:
            current["container"] = container
        return _upsert_locked(current, path)


def adopt_bundle(bundle: str | Path, name: str = "", brief: str = "",
                 path: str | Path = REGISTRY) -> dict:
    bundle = Path(bundle).resolve()
    parsed = parse_bundle(bundle)
    row = {"key": bundle.name, "adopted": True,
           "name": name or f"{bundle.name} — {parsed['kind']} run",
           "brief": brief or f"Seed: {parsed['seed']} (backfilled, no brief recorded)",
           "launch": "", "container": parsed.pop("container", None)}
    row.update(parsed)
    return upsert(row, path)


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def journal_events(bundle: str | Path) -> list[dict]:
    events = []
    try:
        lines = list(jsonl.lines(Path(bundle) / "journal.jsonl"))
    except OSError:
        return events
    for line in lines:
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def ops_events(bundle: str | Path) -> list[dict]:
    events = []
    try:
        lines = list(jsonl.lines(Path(bundle) / "ops.jsonl"))
    except OSError:
        return events
    for line in lines:
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def _iterations(bundle: Path, finished: bool) -> list[dict]:
    iters = []
    for path in sorted(glob.glob(str(bundle / "iterations" / "iter*.json"))):
        d = _load_json(Path(path), {})
        if not isinstance(d, dict):
            continue
        iters.append({"n": d.get("n"), "kind": d.get("kind", "?"),
                      "question": d.get("question", "?")})
    iters.sort(key=lambda i: (i["n"] is None, i["n"]))
    for pos, item in enumerate(iters):
        item["status"] = "done" if (finished or pos < len(iters) - 1) else "active"
    return iters


def _improvements(bundle: Path) -> list[dict]:
    """One entry per code-change proposal, newest evidence first.

    Candidate records carry the eval verdict; assessment proposals without
    a candidate record never reached eval (diff failed or round aborted).
    PR linkage arrives with the publish bridge (#66); until then every
    entry is honestly unfiled.
    """
    found: dict[str, dict] = {}
    for path in sorted(glob.glob(str(bundle / "assessments" / "candidates" / "*.json"))):
        d = _load_json(Path(path), {})
        if not isinstance(d, dict):
            continue
        pid = str(d.get("proposal_id", Path(path).stem))
        found[pid] = {"id": pid, "target": d.get("target", "?"),
                      "status": d.get("status", "?"),
                      "reason": str(d.get("detail", ""))[:300],
                      "pr_url": None, "merged": False}
    for path in sorted(glob.glob(str(bundle / "assessments" / "assess-*.json"))):
        d = _load_json(Path(path), {})
        if not isinstance(d, dict):
            continue
        for p in d.get("proposals", []) or []:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id", "?"))
            if pid in found:
                continue
            found[pid] = {"id": pid, "target": p.get("target", "?"),
                          "status": "not-evaluated",
                          "reason": str(p.get("change", ""))[:300],
                          "pr_url": None, "merged": False}
    return [found[k] for k in sorted(found)]


def _revised_tally(events: list[dict]) -> dict:
    tally = {"kept": 0, "reverted": 0, "skipped": 0}
    for ev in events:
        if ev.get("event") not in ("revised", "mid-revised"):
            continue
        for part in str(ev.get("detail", "")).replace(",", " ").split():
            if "=" not in part:
                continue
            key, _, value = part.partition("=")
            if key in tally:
                try:
                    tally[key] += int(value)
                except ValueError:
                    pass
    return tally


def parse_bundle(bundle: str | Path) -> dict:
    """Bundle directory → dashboard row fields (no registry I/O)."""
    bundle = Path(bundle)
    from . import compact_bundle
    if compact_bundle.exists(bundle):
        return dict(compact_bundle.record(bundle), bundle=str(bundle))
    manifest = _load_json(bundle / "manifest.json", {})
    run = _load_json(bundle / "run.json", {})
    if not isinstance(manifest, dict):
        manifest = {}
    if not isinstance(run, dict):
        run = {}
    spec = manifest.get("spec", {})
    if not isinstance(spec, dict):
        spec = {}
    events = journal_events(bundle)
    native_question = run.get("kind") == "question"
    status = manifest.get("status") or (run.get("status") if native_question else run.get("stopped")) or "unknown"
    if not isinstance(status, str):
        status = "unknown"
    finished = status not in ("unknown", "started", "starting", "running", "in_progress", "paused", "")
    usage = run.get("usage", {})
    if not isinstance(usage, dict):
        usage = {}
    record = {
        "run_id": manifest.get("run_id", "?"),
        "kind": manifest.get("kind", run.get("kind", "?")),
        "status": status,
        "started_at": manifest.get("started_at"),
        "ended_at": manifest.get("finished_at"),
        "seed": spec.get("question", run.get("seed", "?")),
        "profile": spec.get("profile", "?"),
        "maintenance": bool(spec.get("maintenance", False)),
        "model": run.get("model", "?"),
        "reasoning_effort": run.get("reasoning_effort"),
        "usage": {"model_calls": usage.get("model_calls", 0),
                  "tokens": usage.get("tokens", 0)},
        "iterations": _iterations(bundle, finished),
        "improvements": _improvements(bundle),
        "tally": _revised_tally(events),
        "bundle": str(bundle),
        "log_files": [str(bundle / name) for name in
                      ("journal.jsonl", "ops.jsonl", "console.log")
                      if (bundle / name).exists()],
    }
    if native_question:
        record.update(run_id=run.get("run_id", bundle.name), kind="question",
                      seed=run.get("question", "?"), started_at=run.get("generated_at"),
                      profile="question", maintenance=False,
                      usage=question_usage(run),
                      source_usage_before=run.get("usage_before", {}),
                      source_usage_after=run.get("usage_after", {}))
        research = _load_json(bundle / "research-receipt.json", {})
        record["capacity_hold"] = run.get("capacity_hold") if status == "capacity_paused" else None
        record["native_error"] = (record["capacity_hold"] or {}).get("native_error")
        if record["native_error"] is None and isinstance(research, dict):
            record["native_error"] = research.get("native_error")
        # Recorded explanations for terminal outcomes.
        record["failure"] = run.get("failure") if isinstance(run.get("failure"), str) else None
        record["clarification"] = run.get("clarification") if isinstance(run.get("clarification"), dict) else None
        decline = run.get("decline")
        record["decline"] = decline if status == "declined" and isinstance(decline, dict) else None
    receipt = _load_json(Path(str(bundle) + ".receipt.json"), {})
    if isinstance(receipt, dict) and receipt:
        record["container"] = receipt.get("NAME")
        record["exit_code"] = receipt.get("RC")
        record["git_rev"] = receipt.get("GIT_REV")
        if not manifest and not native_question:
            # Exec probes ship no canary bundle; the receipt is the record.
            record["kind"] = "exec"
            rc = receipt.get("RC")
            record["status"] = ("done" if rc == "0" else
                                "failed" if rc not in (None, "") else "unknown")
            for field, epoch in (("started_at", "STARTED"), ("ended_at", "FINISHED")):
                try:
                    record[field] = datetime.fromtimestamp(
                        int(receipt[epoch]), tz=timezone.utc).isoformat()
                except (KeyError, TypeError, ValueError):
                    pass
    record.update(_bundle_log_metrics(bundle, run, manifest, events, record))
    return record


_ACTIVE_STATUS = {'indexing_local_text', None, "", "unknown", "started", "starting", "running", "in_progress", "paused", "cancelling", "planning", "researching", "reading", "acquiring", "auditing", "correcting", "finalizing"}
FINALIZATION_TIMED_OUT = "finalization_timed_out"
_FAILURE_STATUS = {"failed", "interrupted", "cancelled", "provider_blocked", "invalid_input", FINALIZATION_TIMED_OUT}
_LOG_FIELDS = ("started_at", "ended_at", "duration_seconds", "papers_covered", "papers_acquired", "answered",
               "input_tokens", "output_tokens", "cached_tokens", "timing_source",
               "ended_at_estimated", "papers_core", "papers_supporting", "target_papers", "audit_status", "preview_suspected_sources", "decline")


def _timestamp(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def question_usage(run: dict) -> dict:
    receipts = run.get("receipts") if isinstance(run.get("receipts"), list) else []
    totals = [r.get("usage", {}).get("total_tokens") if isinstance(r, dict) and isinstance(r.get("usage"), dict) else None
              for r in receipts]
    tokens = sum(totals) if totals and all(type(value) is int and value >= 0 for value in totals) else None
    return {"model_calls": _count(run.get("llm_calls")), "tokens": tokens,
            "keyword_requests": run.get("keyword_requests", 0), "receipts_available": len(receipts)}


def _seconds(value) -> float | None:
    if type(value) not in (int, float) or value < 0:
        return None
    try:
        converted = float(value)
        return converted if math.isfinite(converted) else None
    except OverflowError:
        return None


def _receipt_tokens(receipts) -> dict:
    """Missing per-call counts make that aggregate unknown, never silently zero."""
    result = dict(input_tokens=None, output_tokens=None, cached_tokens=None)
    if not isinstance(receipts, list) or not receipts:
        return result
    fields = {"input_tokens": [], "output_tokens": [], "cached_tokens": []}
    for receipt in receipts:
        usage = receipt.get("usage", {}) if isinstance(receipt, dict) else {}
        if not isinstance(usage, dict):
            usage = {}
        prompt = _count(usage.get("prompt_tokens", usage.get("input_tokens")))
        output = _count(usage.get("completion_tokens", usage.get("output_tokens")))
        details = usage.get("prompt_tokens_details", usage.get("input_tokens_details", {}))
        if not isinstance(details, dict):
            details = {}
        cached = _count(usage.get("prompt_cache_hit_tokens", details.get("cached_tokens")))
        if cached is not None and (prompt is None or cached > prompt):
            cached = None
        fields["input_tokens"].append(prompt)
        fields["output_tokens"].append(output)
        fields["cached_tokens"].append(cached)
    return {key: sum(values) if all(value is not None for value in values) else None
            for key, values in fields.items()}


def _reviewed_papers(bundle: Path, run: dict) -> int | None:
    """Distinct selected sources in legacy iteration provenance, not discovery hits."""
    iterations = run.get("iterations", [])
    if not isinstance(iterations, list):
        iterations = []
    iterations = [i for i in iterations if isinstance(i, dict)]
    # Older durable bundles keep provenance in separate iteration files.
    iterations += [d for p in sorted((bundle / "iterations").glob("iter*.json"))
                   if isinstance(d := _load_json(p, {}), dict)]
    identities = set()
    recorded = False
    sources_by_title = {}
    for iteration in iterations:
        sources = iteration.get("sources", [])
        for source in sources if isinstance(sources, list) else []:
            if isinstance(source, dict) and isinstance(source.get("title"), str):
                sources_by_title[source["title"].strip().casefold()] = source
    for iteration in iterations:
        if iteration.get("kind") != "review" or not isinstance(iteration.get("papers"), list):
            continue
        recorded = True
        for paper in iteration["papers"]:
            source = paper if isinstance(paper, dict) else sources_by_title.get(str(paper).strip().casefold(), {})
            if isinstance(source, dict):
                identity = source.get("ref") or source.get("doi") or source.get("id") or source.get("title")
            else:
                identity = None
            # The old writer persisted the selected paper titles as its source records.
            identity = identity or (paper if isinstance(paper, str) else None)
            if isinstance(identity, str) and identity.strip():
                identities.add(identity.strip().casefold())
    return len(identities) if recorded else None


def has_native_findings(answer) -> bool:
    """A native report requires recorded claim or summary text, not a file stub."""
    if not isinstance(answer, dict):
        return False
    claims = answer.get("claims", [])
    summary = answer.get("executive_summary", [])
    rows = [c for c in claims if isinstance(c, dict)] if isinstance(claims, list) else []
    rows += summary if isinstance(summary, list) else []
    return any(isinstance(text, str) and bool(text.strip()) for item in rows
               for text in [item.get("text") if isinstance(item, dict) else item])


def answers_question(answer, status) -> bool:
    """Recorded findings that answer the question.

    Clarification and safety declines do not answer the question. A stopped run's claim-free summary
    is unbound prose, not a finding; claims it committed remain available.
    """
    return _answers_question(status, bool(_text_claims(answer)), has_native_findings(answer))


def _answers_question(status, has_claims, has_findings) -> bool:
    if status in _FAILURE_STATUS or str(status).startswith("failed"):
        return has_claims
    return status not in ("needs_clarification", "declined") and has_findings


def _text_claims(answer):
    claims = answer.get("claims") if isinstance(answer, dict) else None
    return [c for c in claims if isinstance(c, dict) and isinstance(c.get("text"), str)
            and c["text"].strip()] if isinstance(claims, list) else []


SUMMARY_EXCERPT_CHARS = 420


def synthesis_excerpt(markdown: str) -> str:
    # The cycle report wraps the answer in execution metadata and a trail.
    text = re.split(r"(?m)^## (?:Trail|Unanswered)\b", markdown, maxsplit=1)[0]
    text = re.sub(r"(?m)^# Unattended run:.*$", "", text)
    text = re.sub(r"(?m)^\*\*Final Report:.*\*\*\s*$", "", text)
    text = re.sub(r"(?m)^_(?:Iterations:|model calls:).*_$", "", text)
    text = text.replace("_No final synthesis: see stopped reason and unanswered questions._", "")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]*>", "", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)", "", text)
    text = re.sub(r"[*_`~]", "", text)
    text = " ".join(html.unescape(text).split())
    if len(text) > SUMMARY_EXCERPT_CHARS:
        return text[:SUMMARY_EXCERPT_CHARS].rsplit(" ", 1)[0] + "…"
    return text


@dataclass(frozen=True)
class AnswerMetadata:
    question: str = ""
    synthesis_excerpt: str = ""
    has_synthesis: bool = False
    claims_count: int = 0
    supported_claims_count: int = 0
    unanswered_count: int = 0
    gaps_count: int = 0
    residue_count: int = 0
    fulltext_references: int | None = None

    @property
    def has_findings(self) -> bool:
        return bool(self.claims_count or self.has_synthesis)


def _answer_metadata(graph) -> AnswerMetadata:
    if not isinstance(graph, dict):
        return AnswerMetadata()

    def rows(name):
        value = graph.get(name)
        return value if isinstance(value, list) else []

    claims = _text_claims(graph)
    prose = " ".join(text for p in rows("executive_summary")
                     for text in [p.get("text") if isinstance(p, dict) else p] if isinstance(text, str)).strip()
    references = graph.get("references")
    # The legacy estimate counts distinct reviewed full-text sources when all reference types are known.
    fulltext_references = None
    if (isinstance(references, list) and (graph.get("executive_summary") or graph.get("claims"))
            and all(isinstance(ref, dict) and isinstance(ref.get("id"), str)
                    and ref["id"] and ref.get("kind") in ("fulltext", "abstract") for ref in references)):
        fulltext_references = len({ref["id"] for ref in references if ref["kind"] == "fulltext"})
    return AnswerMetadata(
        question=graph.get("question") if isinstance(graph.get("question"), str) else "",
        synthesis_excerpt=synthesis_excerpt(prose), has_synthesis=bool(prose), claims_count=len(claims),
        supported_claims_count=sum(bool(c.get("evidence_ids")) for c in claims),
        unanswered_count=len(rows("unanswered")), gaps_count=len(rows("gaps")),
        residue_count=len(rows("residue")), fulltext_references=fulltext_references)


@dataclass
class _AnswerCacheEntry:
    lock: Lock = field(default_factory=Lock)
    version: tuple | None = None
    metadata: AnswerMetadata = field(default_factory=AnswerMetadata)
    read_at: float = 0.0


ANSWER_CACHE_IDLE_SECONDS = 600.0
ANSWER_CACHE_PRUNE_SECONDS = 60.0
_answer_cache: dict[Path, _AnswerCacheEntry] = {}
_answer_cache_lock = Lock()
_answer_cache_pruned = 0.0


def _forget_answer(path: Path, entry: _AnswerCacheEntry) -> None:
    with _answer_cache_lock:
        if _answer_cache.get(path) is entry:
            del _answer_cache[path]


def answer_metadata(bundle: Path) -> AnswerMetadata:
    """Share only derived fields across polls, with one decoder per changed answer. An answer that is gone is
    forgotten, an answer no poll has read for ANSWER_CACHE_IDLE_SECONDS is dropped, and an answer decoded just
    before retention removes it is still returned."""
    global _answer_cache_pruned
    path = (bundle / "answer.json").absolute()
    now = time.monotonic()
    with _answer_cache_lock:
        if now - _answer_cache_pruned >= ANSWER_CACHE_PRUNE_SECONDS:
            for idle in [p for p, e in _answer_cache.items() if now - e.read_at >= ANSWER_CACHE_IDLE_SECONDS]:
                del _answer_cache[idle]
            _answer_cache_pruned = now
        entry = _answer_cache.get(path)
        if entry is None:
            entry = _answer_cache[path] = _AnswerCacheEntry()
        entry.read_at = now

    def version():
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    with entry.lock:
        try:
            before = version()
        except OSError:
            _forget_answer(path, entry)
            return AnswerMetadata()
        if entry.version == before:
            return entry.metadata
        try:
            metadata = _answer_metadata(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            if not path.exists():
                _forget_answer(path, entry)
            return AnswerMetadata()
        try:
            after = version()
        except OSError:
            _forget_answer(path, entry)
            return metadata
        if before == after:
            entry.version, entry.metadata = before, metadata
        return metadata


def settled_audit_status(status, audit_status):
    """A stopped run that recorded no audit will not receive one: not_run, never pending."""
    if audit_status == "pending" and status not in _ACTIVE_STATUS and status not in ("activity_unverified", "capacity_paused"):
        return "not_run"
    return audit_status


def _has_answer(bundle: Path, run: dict, status: str, answer: AnswerMetadata | None = None) -> bool:
    if run.get("execution_mode") == "coverage-guided full-paper research":
        # Answer availability is independent of coverage target or audit status.
        answer = answer if answer is not None else answer_metadata(bundle)
        return _answers_question(status, bool(answer.claims_count), answer.has_findings)
    if status in _FAILURE_STATUS or str(status).startswith("failed"):
        return False
    if run.get("kind") == "question":
        answer = answer if answer is not None else answer_metadata(bundle)
        return run.get("status") == "answered" and answer.has_findings
    try:
        text = (bundle / "synthesis.md").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(text) and "No final synthesis" not in text


def _bundle_log_metrics(bundle: Path, run: dict, manifest: dict,
                        events: list[dict], record: dict) -> dict:
    profile = _load_json(bundle / "profile.json", {})
    if not isinstance(profile, dict):
        profile = {}
    native = run.get("kind") == "question"
    coverage_guided = run.get("execution_mode") == "coverage-guided full-paper research"
    answer = answer_metadata(bundle) if native or coverage_guided else AnswerMetadata()
    profile_start = _timestamp(profile.get("started_at"))
    profile_end = _timestamp(profile.get("ended_at", profile.get("finished_at")))
    start = profile_start or _timestamp(record.get("started_at"))
    timing_source = "profile" if profile_start else "run" if native else "manifest"
    if start is None:
        for event in events:
            if event.get("event") == "start" and event.get("phase") in ("question", "cycle"):
                start = _timestamp(event.get("ts"))
                if start:
                    timing_source = "journal"
                    break
    if start is None and native:
        start = _timestamp(run.get("generated_at"))
        timing_source = "run"
    end = profile_end or _timestamp(record.get("ended_at")) or _timestamp(run.get("ended_at"))
    terminal = record.get("status") not in _ACTIVE_STATUS
    if end is None:
        terminal_events = {"answered", "error", "failed", "done", "completed", "sealed", "cancelled", "interrupted"}
        for event in reversed(events):
            if event.get("event") in terminal_events and event.get("phase") in ("question", "cycle", "bundle"):
                end = _timestamp(event.get("ts"))
                if end:
                    if timing_source != "profile":
                        timing_source = "journal"
                    break
    wall = _seconds(profile.get("wall_seconds"))
    estimated = False
    if end is None and terminal and start and wall is not None:
        try:
            end = start + timedelta(seconds=wall)
            estimated = True
        except OverflowError:
            pass
    duration = None
    if wall is not None and (estimated or (profile_start and profile_end and profile_end >= profile_start)):
        duration = wall
        timing_source = "profile"
    elif start and end and end >= start:
        duration = (end - start).total_seconds()
    papers = _reviewed_papers(bundle, run) if not native else None
    acquired = _count(run.get("accepted")) if native else None
    if native:
        if acquired is None:
            access = _load_json(bundle / "access.json", {})
            accepted = access.get("accepted") if isinstance(access, dict) else None
            if isinstance(accepted, list):
                acquired = len(accepted)
        # Final full-answer assembly follows processing of every source. A
        # failed extraction or source-review-only replay does not establish that
        # all acquired copies were read. Duplicate source copies count once.
        if run.get("execution_mode") != "saved source-review replay":
            papers = answer.fulltext_references
    if coverage_guided:
        # Source graph includes reviewed and cited context; only committed substantive
        # review records establish a reviewed-paper count.
        papers = _count(run.get("papers_reviewed"))
        acquired = _count(run.get("available_unique_sources"))
    tokens = _receipt_tokens(run.get("receipts", profile.get("receipts")))
    return {"started_at": start.isoformat() if start else None,
            "ended_at": end.isoformat() if end else None,
            "duration_seconds": duration, "timing_source": timing_source if start or end or duration is not None else None,
            "ended_at_estimated": estimated, "papers_covered": papers, "papers_acquired": acquired,
            "answered": _has_answer(bundle, run, record.get("status", "unknown"), answer),
            "papers_core": _count(run.get("papers_core")),
            "papers_supporting": _count(run.get("papers_supporting")),
            "target_papers": _count(run.get("target_papers")), "audit_status": run.get("audit_status"),
            "preview_suspected_sources": _count(run.get("preview_suspected_sources")), **tokens}


def log_rows(path: str | Path = REGISTRY, root: str | Path = ROOT) -> list[dict]:
    """Read saved run metrics without launcher polling or registry mutation."""
    result = []
    for row in load(path):
        bundle = Path(row["bundle"]) if row.get("bundle") else None
        if bundle and not bundle.is_absolute():
            bundle = Path(root) / bundle
        parsed = (row if row.get('retention', {}).get('mode') == 'bundle_only' else
                  parse_bundle(bundle) if bundle and bundle.is_dir() else {})
        entry = {key: row.get(key) for key in ("key", "name", "kind", "status")}
        known_failure = parsed.get("kind") == "question" and (
            row.get("status") == FINALIZATION_TIMED_OUT or
            row.get("status") in _FAILURE_STATUS and parsed.get("status") in _ACTIVE_STATUS)
        if parsed.get("kind") == "question" and not known_failure:
            entry["status"] = parsed.get("status", row.get("status"))
        entry["model"] = parsed.get("model", row.get("model"))
        entry["reasoning_effort"] = parsed.get("reasoning_effort", row.get("reasoning_effort"))
        entry.update({field: parsed.get(field, row.get(field)) for field in _LOG_FIELDS})
        if known_failure:
            entry["ended_at"] = row.get("ended_at")
        if row.get("status") == FINALIZATION_TIMED_OUT:
            entry.update(duration_seconds=row.get("duration_seconds"), timing_source=row.get("timing_source"),
                         ended_at_estimated=False)
        entry["audit_status"] = settled_audit_status(entry["status"], entry["audit_status"])
        if entry["ended_at_estimated"] and not row.get("ended_at_estimated") and _timestamp(row.get("ended_at")):
            entry.update(ended_at=row["ended_at"], ended_at_estimated=False, duration_seconds=None)
        # Launcher timestamps remain available for bundles that have no research timing.
        for field in ("started_at", "ended_at"):
            if not _timestamp(entry.get(field)):
                value = _timestamp(row.get(field))
                entry[field] = value.isoformat() if value else None
        if entry["duration_seconds"] is None:
            start, end = _timestamp(entry["started_at"]), _timestamp(entry["ended_at"])
            if start and end and end >= start:
                entry["duration_seconds"] = (end - start).total_seconds()
                entry["timing_source"] = "registry"
        entry["answered"] = bool(entry.get("answered"))
        if (str(row.get("status", "")) in _FAILURE_STATUS or str(row.get("status", "")).startswith("failed")) and parsed.get("profile") != "question":
            entry["answered"] = False
        entry["ended_at_estimated"] = bool(entry.get("ended_at_estimated"))
        result.append(entry)
    return sorted(result, key=lambda row: row["started_at"] or "", reverse=True)


def _research_identity(bundle: Path, run: dict | None = None) -> tuple:
    run = run if run is not None else _load_json(bundle / "run.json", {})
    if not isinstance(run, dict):
        run = {}
    manifest = _load_json(bundle / "manifest.json", {})
    if not isinstance(manifest, dict):
        manifest = {}
    kind = run.get("kind", manifest.get("kind"))
    events = journal_events(bundle)
    journal_start = next((e.get("ts") for e in events
                          if e.get("phase") == kind and e.get("event") == "start" and _timestamp(e.get("ts"))), None)
    start = (run.get("generated_at") if kind == "question" else manifest.get("started_at")) or journal_start
    if _timestamp(start):
        spec = manifest.get("spec", {})
        spec = spec if isinstance(spec, dict) else {}
        seed = run.get("question", run.get("seed", spec.get("question", "")))
        return kind, str(seed).strip(), _timestamp(start).isoformat()
    return "bundle", str(bundle.resolve())


def _research_richness(bundle: Path, run: dict) -> tuple:
    run = run if isinstance(run, dict) else {}
    files = ("answer.json", "access.json", "source-recovery.json", "profile.json", "synthesis.md", "journal.jsonl")
    answer = _load_json(bundle / "answer.json", {})
    answer_size = len(json.dumps(answer)) if isinstance(answer, dict) and answer else 0
    receipts = run.get("receipts", [])
    archived = any(word in str(bundle).lower() for word in ("archive", "backup", "before", "draft"))
    return (sum((bundle / name).is_file() for name in files), answer_size,
            len(receipts) if isinstance(receipts, list) else 0, not archived)


def import_research_bundles(root: str | Path, path: str | Path = REGISTRY) -> dict:
    """Explicit, idempotent import of executed question/cycle bundles, including failures.

    Execution timestamps identify copies. Richer artifacts win; operator keys/names
    survive. No filesystem modification time is treated as research execution time.
    """
    with _registry_lock(path):
        root = Path(root).resolve()
        rows = load(path)
        groups = {}
        skipped = 0
        for run_path in sorted(root.rglob("run.json")):
            run = _load_json(run_path, {})
            bundle = run_path.parent.resolve()
            manifest = _load_json(bundle / "manifest.json", {})
            if not isinstance(run, dict) or not isinstance(manifest, dict):
                skipped += 1
                continue
            kind = run.get("kind", manifest.get("kind"))
            events = journal_events(bundle)
            executed = any(e.get("phase") == kind and e.get("event") == "start" and _timestamp(e.get("ts")) for e in events)
            executed = executed or bool(_timestamp(manifest.get("started_at")) and manifest.get("run_id"))
            profile = _load_json(bundle / "profile.json", {})
            profile = profile if isinstance(profile, dict) else {}
            executed = executed or bool(_timestamp(run.get("generated_at")) and
                                        (run.get("receipts") or _timestamp(profile.get("started_at"))))
            if kind not in ("question", "cycle") or not executed:
                skipped += 1
                continue
            identity = _research_identity(bundle, run)
            current = groups.get(identity)
            if current is None or _research_richness(bundle, run) > _research_richness(*current):
                groups[identity] = (bundle, run)
        existing = {}
        for index, row in enumerate(rows):
            if row.get("bundle"):
                bundle = Path(row["bundle"])
                if not bundle.is_absolute():
                    bundle = Path(path).resolve().parent.parent / bundle
                existing[_research_identity(bundle)] = index
        added, refreshed = [], []
        keys = {row.get("key") for row in rows}
        for identity, (bundle, run) in sorted(groups.items(), key=lambda item: str(item[0])):
            parsed = parse_bundle(bundle)
            if identity in existing:
                index = existing[identity]
                original = rows[index]
                original_bundle = Path(original.get("bundle", ""))
                if not original_bundle.is_absolute():
                    original_bundle = Path(path).resolve().parent.parent / original_bundle
                if original_bundle.is_dir() and _research_richness(original_bundle, _load_json(original_bundle / "run.json", {})) > _research_richness(bundle, run):
                    parsed = parse_bundle(original_bundle)
                updated = dict(original)
                for field, value in parsed.items():
                    if field in _LOG_FIELDS or field == "bundle" or field not in updated or updated[field] in (None, "?", {}):
                        updated[field] = value
                if updated != original:
                    rows[index] = updated
                    refreshed.append(original["key"])
                continue
            relative = bundle.relative_to(root).as_posix()
            key = "research-" + re.sub(r"[^a-z0-9]+", "-", relative.lower()).strip("-")
            if key in keys:
                key += "-" + hashlib.sha256(relative.encode()).hexdigest()[:8]
            keys.add(key)
            row = {"key": key, "name": relative, "brief": f"Seed: {parsed['seed']} (historical research)",
                   "launch": "", "container": None, **parsed}
            rows.append(row)
            added.append(key)
        if added or refreshed:
            rows.sort(key=lambda row: str(row.get("started_at") or ""))
            _save_locked(rows, path)
        return {"added": added, "refreshed": refreshed,
                "research_executions": len(groups), "skipped": skipped}
