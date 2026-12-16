"""CLI: question in, cited review out."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from dataclasses import replace
from pathlib import Path

import httpx

from . import runs as runsmod
from .revise import revise_from_journal
from .journal import Journal, emit
from .lifecycle import Lifecycle
from .muse_client import MuseClient, RequestBlocked
from .source_adapters import NAMES as ADDITIONAL_SOURCES
from .spec import Cancelled, InvalidSpec, RunBudget, RunSpec


def _drafting(parser, target: str, what: str) -> None:
    asked = parser.add_mutually_exclusive_group()
    asked.add_argument("--draft", metavar=target, help=f"draft {what} for a person to decide, and wait for it")
    asked.add_argument("--read-draft", metavar="DRAFT_ID", help="read an assessment draft's receipt")


def _post_assess(journal: Journal, out_dir: str, enabled: bool, outcome: str,
                 client: MuseClient) -> None:
    """Auxiliary post-completion assessment: never fails completed research."""
    from . import report
    if not enabled:
        return
    try:
        Lifecycle(journal, out_dir, assess_enabled=True).finish_assessment(
            outcome, client, code_revision=report.code_revision())
    except (RequestBlocked, Cancelled) as e:
        emit(journal, "lifecycle", "assess-aborted",
             f"{type(e).__name__}: {str(e)[:200]}")


def _journal_failure(out_dir: str | None, cmd: str, error: BaseException) -> None:
    """Append a terminal failure event to the run's own journal.

    Best-effort: error reporting must never fail because journaling
    did. Skips sealed history (immutable) and missing journals (the run
    never started). Redaction and fsync come from Journal.note.
    """
    if not out_dir:
        return
    journal_path = Path(out_dir) / "journal.jsonl"
    if not journal_path.is_file():
        return
    try:
        journal = Journal.load(journal_path)
        if any(note.event == "sealed" for note in journal.notes):
            return
        journal.path = journal_path
        if journal.notes:
            journal.run_id = journal.notes[-1].run_id
        journal.note(cmd, "failed", f"{type(error).__name__}: {error}"[:500])
    except Exception:
        pass


def review(spec: RunSpec, assess: bool = False) -> str:
    from . import fulltext, rank, report, retrieval, synthesize
    run_id = report.begin_run(spec.out_dir, spec, "review")
    j = Journal(Path(spec.out_dir) / "journal.jsonl", run_id=run_id)
    emit(j, "review", "start", spec.question[:200])
    rspec = spec.research_spec()
    started = time.monotonic()
    with httpx.Client(headers={"User-Agent": "Canary/0.1"}) as http:
        papers, retrieval_report = retrieval.retrieve_with_report(rspec, http)
    emit(j, "review", "retrieved",
         f"{len(papers)} candidates in {time.monotonic() - started:.1f}s")
    for name, outcome in retrieval_report["providers"].items():
        if outcome["outcome"] != "ok":
            emit(j, "review", "provider-failed", f"{name}: {outcome['error']}")
    warning = retrieval_report["warning"]
    if warning:
        emit(j, "review", "coverage-warning", warning[:300])
    if not papers:
        raise RuntimeError("no papers found for this question")
    ranked = rank.rerank(rspec.question, papers, len(papers))
    report.record_retrieval(spec.out_dir, spec.question, ranked, retrieval_report)
    top = ranked[:rspec.max_papers]
    with httpx.Client(headers={"User-Agent": "Canary/0.1"}) as http:
        top, _ = fulltext.enrich(top, http, spec.max_fulltext, j)
    client = MuseClient(budget=RunBudget.from_spec(spec))
    started = time.monotonic()
    synth = synthesize.synthesize_scaled(rspec.question, top, client)
    batches = synth.validation.get("batches", 1)
    calls = synth.validation.get("model_calls", 1)
    emit(j, "review", "synthesized",
         f"{len(top)} papers, cited {len(synth.cited)}, {calls} calls "
         f"in {time.monotonic() - started:.1f}s"
         + (f", {batches} batches" if batches and batches > 1 else ""))
    for marker in synth.validation.get("dangling_citations", []):
        emit(j, "review", "dangling-citation", f"[{marker}] points at no paper")
    for problem in synth.validation.get("rejected", []):
        emit(j, "review", "claim-rejected", problem[:250])
    supported = [c for c in synth.claims if c.support in ("supported", "partial")]
    if not synth.cited and not supported:
        raise RuntimeError("retrieved material does not support an answer to this question")
    _post_assess(j, spec.out_dir, assess,
                 f"review: cited {len(synth.cited)}, {len(supported)} grounded claims",
                 client)
    path = report.write_bundle(spec.out_dir, rspec, top, synth, j, warning)
    return str(path / "review.md")


def argument_parser():
    ap = argparse.ArgumentParser(prog="canary", description="Canary research toolkit.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser('api',help='print the live OpenAPI contract')
    sub.add_parser('mcp',help='serve stdio agent tools over the same HTTP API')
    connect = sub.add_parser('connect', help='reuse Codex login or sign in; start the local service if needed')
    connect.add_argument('--device', action='store_true', help='use a device code (headless service)')
    protocol = sub.add_parser("protocol", help="export the dated protocol for a research run")
    protocol.add_argument("key", help="research run key")
    studies = sub.add_parser("studies", help="read the studies behind a review's reports")
    studies.add_argument("key", help="research run key")
    syntheses = sub.add_parser("syntheses", help="read how a review's studies were combined into findings")
    syntheses.add_argument("key", help="research run key")
    assessments = sub.add_parser("assessments", help="read the recorded bias assessments beside a review's studies")
    assessments.add_argument("key", help="research run key")
    _drafting(assessments, "RESULT_ID", "a risk-of-bias assessment of a study result")
    certainty = sub.add_parser("certainty", help="read the recorded certainty of the evidence for each outcome and the discussion")
    certainty.add_argument("key", help="research run key")
    _drafting(certainty, "SYNTHESIS_ID", "a certainty rating for a synthesis's outcome")
    explored = sub.add_parser("investigations", help="read the heterogeneity, sensitivity and small-study-effect analyses recorded beside each synthesis")
    explored.add_argument("key", help="research run key")
    explored.add_argument("--import", dest="import_csv", metavar="CSV", help="import the analyses an analysis program exported as CSV")
    explored.add_argument("--synthesis", help="the synthesis the imported analyses belong to")
    explored.add_argument("--kind", choices=["subgroup", "meta_regression", "sensitivity"], help="what each CSV row is")
    explored.add_argument("--factor", help="the factor, for a CSV without a factor column")
    explored.add_argument("--pre-specified", choices=["yes", "no"], help="whether the protocol planned these analyses, for rows that do not say")
    explored.add_argument("--by", help="the name of the person importing")
    explored.add_argument("--role", help="the role of the person importing, such as author")
    missing = sub.add_parser("missing-results", help="read the recorded assessments of bias from missing results for each synthesis")
    missing.add_argument("key", help="research run key")
    _drafting(missing, "SYNTHESIS_ID", "an assessment of bias from missing results for a synthesis")
    analyses = sub.add_parser("analyses", help="read or import analyses run outside Canary for a review's syntheses")
    analyses.add_argument("key", help="research run key")
    analyses.add_argument("--import", dest="import_file", help="analysis file (JSON) to import")
    evaluations = sub.add_parser("evaluations", help="list published evaluations against reference reviews, or read one")
    evaluations.add_argument("evaluation_id", nargs="?", help="evaluation identifier, such as EV-0123456789ab")
    methods = sub.add_parser("methods", help="read the methods appendix for a saved review")
    methods.add_argument("key", help="research run key")
    discussion = sub.add_parser("discussion", help="draft the review's discussion for a person to decide, or read a draft")
    discussion.add_argument("key", help="research run key")
    asked = discussion.add_mutually_exclusive_group(required=True)
    asked.add_argument("--draft", action="store_true", help="draft the discussion from the recorded material and wait for it")
    asked.add_argument("--read", metavar="DRAFT_ID", help="read a draft's receipt")
    documents = sub.add_parser("documents", help="list, upload or read an author's protocol, registration record or manuscript for a run")
    documents.add_argument("key", help="research run key")
    held = documents.add_mutually_exclusive_group()
    held.add_argument("--upload", metavar="FILE", help="upload a PDF, text or markdown document")
    held.add_argument("--read", metavar="DOCUMENT_ID", help="read one document with its passages")
    held.add_argument("--propose", metavar="DOCUMENT_ID", help="propose checklist answers from a stored document and wait for them")
    documents.add_argument("--kind", choices=["protocol", "registration", "manuscript"], help="what the uploaded document is")
    checklist = sub.add_parser("checklist", help="read the PRISMA checklist for a saved review, or answer its author-only elements")
    checklist.add_argument("key", help="research run key")
    mode = checklist.add_mutually_exclusive_group()
    mode.add_argument("--questions", action="store_true", help="list the elements an author can answer, with their current answers")
    mode.add_argument("--answer", metavar="ELEMENT", help="answer one element, such as 8:2, or a shared question: contact, translation, thresholds or tools")
    mode.add_argument("--guided", action="store_true", help="go through the unanswered elements in a terminal; skip any or stop at any point")
    checklist.add_argument("--judgement", choices=["reported", "partial", "not_used"], help="the answer's judgement; not_used says a conditional element did not apply")
    checklist.add_argument("--text", help="the answer, or the reason it did not apply")
    checklist.add_argument("--evidence", action="append", help="a record or location the answer cites; repeat for more")
    checklist.add_argument("--replaces", help="the entry ID of the answer being changed")
    checklist.add_argument("--by", help="the name of the person answering")
    checklist.add_argument("--role", help="the role of the person answering, such as author")
    decisions = sub.add_parser("decisions", help="read a review edition or submit a recorded decision")
    decisions.add_argument("key", help="research run key")
    options = decisions.add_mutually_exclusive_group()
    options.add_argument("--edition", help="show the edition ending at this entry ID")
    options.add_argument("--submit", metavar="FILE", help="submit a decision request from a JSON file")
    options.add_argument("--field", metavar="SUBJECT",
                         help="show what correcting one field needs, named value:result:ID/PATH or value:study:ID/PATH")
    measure = sub.add_parser("measurement", help="read the measurement of a finished run, record its setup, or score a number")
    measure.add_argument("key", help="research run key")
    task = measure.add_mutually_exclusive_group()
    task.add_argument("--setup", metavar="FILE", help="record the Values verdicts from a JSON file, with --seed")
    task.add_argument("--score", metavar="ROW", help="score one number, named CLAIM/NUMBER/OCCURRENCE")
    task.add_argument("--run-scorer", action="store_true",
                      help="have the scorer the setup names score every number it has not scored")
    measure.add_argument("--seed", type=int, help="the seed the sample of agreeing rows is drawn with")
    measure.add_argument("--builder-model", help="with --setup, name the scorer Canary offers, giving the model that "
                                                 "wrote the envelope builder, which the scorer must not be")
    measure.add_argument("--value", choices=["right", "wrong"], help="whether the number matches the source")
    measure.add_argument("--number-role", choices=["right", "wrong", "no_envelope_value"],
                         help="whether the envelope gives the number its right role")
    measure.add_argument("--scope", choices=["fine", "strengthened", "no_envelope_value"],
                         help="whether the envelope's scope is faithful or strengthened")
    measure.add_argument("--invented", action="store_true", help="the number is not in the source at all")
    measure.add_argument("--evidence", action="append", help="a passage or location the score rests on; repeat for more")
    measure.add_argument("--reason", help="why the number was scored so")
    measure.add_argument("--by", help="the name of the person recording it")
    measure.add_argument("--role", help="the role of the person recording it")
    measure.add_argument("--port", type=int, default=None)
    bundle = sub.add_parser("bundle", help="read a research bundle or connector handoff through the API")
    bundle.add_argument("key")
    bundle.add_argument("--round", type=int, help="read one recorded scientific round")
    bundle.add_argument("--phase", choices=["research","audit","correction"], help="record kind for --round")
    bundle.add_argument("--connector", choices=['resolvent'])
    bundle.add_argument("--representation", choices=['compact','expanded'], default='compact',
                        help='connector JSON: compact file or export parts manifest (default), or expanded for reading')
    bundle.add_argument("--part", type=int, help="download one numbered part of a compact export")
    bundle.add_argument("--editions", action="store_true", help="list the contribution editions and their corrections")
    bundle.add_argument("--edition", type=int, help="download the exact bytes of one contribution edition")
    bundle.add_argument("--envelopes", action="store_true",
                        help="list every claim with its claim envelope in Resolvent protocol 1.4, or why it has none")
    bundle.add_argument("--rebuild-envelopes", action="store_true",
                        help="rebuild the claim envelopes with the current builder; a changed builder or changed envelopes "
                             "make a new contribution edition")
    bundle.add_argument("--port", type=int, default=None)
    claim_recheck = sub.add_parser("recheck", help="recheck withheld claims from a Canary archive or verification export")
    recheck_actions = claim_recheck.add_subparsers(dest="recheck_cmd", required=True)
    submit = recheck_actions.add_parser("start", help="upload an archive or export and submit selected withheld claim IDs")
    submit.add_argument("input")
    submit.add_argument("claim_ids", nargs="+")
    receipt = recheck_actions.add_parser("show", help="read the current recheck receipt")
    receipt.add_argument("id")
    receipt.add_argument("--contribution", action="store_true", help="export the completed recheck as a contribution")
    for action in (submit, receipt):
        action.add_argument("--port", type=int, default=None)
    compiled = sub.add_parser("run", help="compile a YAML declaration and submit it through the API")
    compiled.add_argument("declaration", help="research YAML file")
    compiled.add_argument("--dry-run", action="store_true", help="compile only; no research or provider calls")
    compiled.add_argument("--port", type=int, default=None)
    auth = sub.add_parser("auth", help="Codex authentication through the local API")
    auth_sub = auth.add_subparsers(dest="auth_cmd", required=True)
    login = auth_sub.add_parser("login", help="sign in on the service host")
    login.add_argument("--device", action="store_true", help="use a device code (headless service)")
    usage = auth_sub.add_parser("usage", help="provider-reported rate-limit windows for the connected account")
    for command in (login, auth_sub.add_parser("status"), auth_sub.add_parser("logout"), usage):
        command.add_argument("--port", type=int, default=None)
        if command is not login:
            command.add_argument("--json", action="store_true")
    sources = sub.add_parser("sources", help="operator source access through the local API")
    sources_sub = sources.add_subparsers(dest="sources_cmd", required=True)
    recheck = sources_sub.add_parser("openalex-recheck", help="recheck the recorded OpenAlex hold after access changes; releases only the actual allowance hold on a successful fresh response")
    recheck.add_argument("--port", type=int, default=None)
    recheck.add_argument("--json", action="store_true")
    keyword = sources_sub.add_parser("search", help="browse one OpenAlex result page without starting research")
    keyword.add_argument("query")
    keyword.add_argument("--limit", type=int, default=15)
    keyword.add_argument("--port", type=int, default=None)
    ask = sub.add_parser("ask", help="coverage-guided full-paper research with independent audit")
    ask.add_argument("question", help="research question in plain words")
    ask.add_argument("--out", default="./out/question", help="deprecated; the API allocates research storage")
    ask.add_argument("--minimum-papers", type=int, default=50)
    selection = ask.add_mutually_exclusive_group()
    selection.add_argument('--citation-graph', action='store_true', help='screen citation leads before acquiring sources')
    selection.add_argument('--screen-all', action='store_true',
                           help='screen every retrieved, deduplicated record; the paper target does not end screening')
    ask.add_argument('--protocol-author', help='name the human author of the review protocol')
    ask.add_argument('--study-brief', help='optional study design and scope')
    ask.add_argument('--add-source', action='append', choices=list(ADDITIONAL_SOURCES), default=[],
                     help='add a public source alongside OpenAlex; repeat for multiple sources')
    r = sub.add_parser("review", help="run a cited literature review")
    r.add_argument("question", help="research question in plain words")
    r.add_argument("--max-papers", type=int, default=10)
    r.add_argument("--max-fulltext", type=int, default=2,
                   help="top-N arXiv papers enriched with broker PDF text (0 disables)")
    r.add_argument("--year-from", type=int, default=None)
    r.add_argument("--out", default="./out")
    r.add_argument("--assess", action="store_true",
                   help="persist a post-completion assessment (never revises code)")
    a = sub.add_parser("analyze", help="test a hypothesis against a CSV file")
    a.add_argument("csv", help="local CSV input uploaded to the service")
    a.add_argument("--target", required=True, help="target column to predict")
    a.add_argument("--question", default="", help="research question in plain words")
    a.add_argument("--out", default="./out")
    a.add_argument("--assess", action="store_true",
                   help="persist a post-completion assessment (never revises code)")
    lo = sub.add_parser("cycle", help="unattended run: answers become next questions")
    lo.add_argument("question", help="seed research question in plain words")
    lo.add_argument("--csv", default=None, help="optional dataset for analyze iterations")
    lo.add_argument("--target", default=None, help="target column (with --csv)")
    lo.add_argument("--max-iterations", type=int, default=3)
    lo.add_argument("--max-reseeds", type=int, default=1,
                    help="fresh-seed restarts when a leg ends with no supported claims")
    lo.add_argument("--max-fulltext", type=int, default=2,
                    help="top-N arXiv papers enriched with broker PDF text per review (0 disables)")
    lo.add_argument("--max-papers", type=int, default=5)
    lo.add_argument("--out", default="./out")
    lo.add_argument("--maintenance", action="store_true", help="assess and patch mid-run and post-run")
    lo.add_argument("--profile", default="dev", choices=["dev", "prod"],
                    help="prod runs on main only (dev may use any branch)")
    lo.add_argument("--check-cmd", default=None,
                    help="eval-gate command for revision (default: pytest -q)")
    lo.add_argument("--revise-rounds", type=int, default=1)
    lo.add_argument("--max-calls", type=int, default=25, help="hard model-call budget")
    lo.add_argument("--max-tokens", type=int, default=20000000, help="hard token budget")
    lo.add_argument("--wall-time-s", type=int, default=1800, help="hard wall-time budget in seconds")
    lo.add_argument("--repo", default=".", help="repo checkout to revise (container workspace)")
    lo.add_argument("--assess", action="store_true",
                    help="persist a post-completion assessment (never revises code)")
    lo.add_argument("--bandit-mode", default="off", choices=["off", "fixed", "learning", "frozen"],
                    help="retrieval-strategy experiment: off (default), fixed, learning, frozen")
    lo.add_argument("--bandit-dir", default=None,
                    help="policy dir (required for learning/frozen); learning must live "
                         "inside --out so it exports (e.g. $OUT/bandit); frozen may read "
                         "a staged prior (stage snapshot.json + observations.jsonl, "
                         "then point here at /inputs)")
    lo.add_argument("--bandit-seed", type=int, default=0, help="selector RNG seed")
    lo.add_argument("--bandit-eps", type=float, default=0.1, help="exploration rate 0-0.5")
    im = sub.add_parser("revise", help="assess a past run's journal and patch")
    im.add_argument("--run-dir", required=True, help="bundle dir containing journal.jsonl")
    im.add_argument("--repo", default=".", help="repo checkout to revise")
    im.add_argument("--rounds", type=int, default=1)
    im.add_argument("--profile", default="dev", choices=["dev", "prod"],
                    help="prod runs on main only (dev may use any branch)")
    im.add_argument("--check-cmd", default=None,
                    help="eval-gate command for revision (default: pytest -q)")
    im.add_argument("--out", default=None, help="optional dir for assessment.md")
    ins = sub.add_parser("inspect", help="report a bundle's status without executing anything")
    ins.add_argument("bundle", help="registered run key or bundle directory on the service host")
    rs = sub.add_parser("resume", help="continue an interrupted cycle bundle")
    rs.add_argument("bundle", help="registered run key or bundle directory on the service host")
    rs.add_argument("--fork", default=None, help="continue into a new dir (must not exist)")
    rs.add_argument("--expect-revision", default=None,
                    help="continue a restart_required leg research-only on this accepted revision")
    am = sub.add_parser("assess", help="assess a run's journal without changing any code")
    am.add_argument("--run-dir", required=True, help="bundle dir containing journal.jsonl")
    am.add_argument("--out", default=None, help="dir for assessment records (default: run dir)")
    pb = sub.add_parser("publish", help="maintainer-only export of a recorded round")
    pb.add_argument("--repo", default=".", help="repo checkout holding the promotion store")
    pb.add_argument("--run-dir", default=None, help="bundle dir containing journal.jsonl")
    pb.add_argument("--round", default="latest", help="recorded round id to publish")
    pb.add_argument("--bundle", default=None,
                    help="container export bundle to publish from (instead of --run-dir)")
    rn = sub.add_parser("runs", help="named runs: list, inspect, serve, control")
    rnsub = rn.add_subparsers(dest="runs_cmd", required=True)
    rnsub.add_parser("list", help="table of registered runs")
    rnsub.add_parser("footprint", help="show configured server-side research roots and scan receipt")
    rnsub.add_parser("discover", help="index existing research under configured server roots")
    rs = rnsub.add_parser("status", help="API runtime, storage and extraction status")
    rs.add_argument("--port", type=int, default=None)
    sh = rnsub.add_parser("show", help="full record for one run")
    sh.add_argument("key", help="registry key")
    lg = rnsub.add_parser("log", help="print a run's raw log")
    lg.add_argument("key", help="registry key")
    lg.add_argument("--tail", type=int, default=200)
    lg.add_argument("--stream", default="all", choices=["all", "timeline", "console"])
    sv = rnsub.add_parser("serve", help="serve the dashboard + control API (foreground)")
    sv.add_argument("--port", type=int, default=None)
    sv.add_argument("--host", default="127.0.0.1", help="bind address; keep published API access private")
    sv.add_argument("--no-dashboard", action="store_true", help="serve the API without browser assets")
    st = rnsub.add_parser("start", help="launch a named run via the daemon")
    st.add_argument("--name", required=True)
    st.add_argument("--brief", default="")
    st.add_argument("--port", type=int, default=None)
    st.add_argument("argv", nargs=argparse.REMAINDER,
                    help="launcher args after -- (must start with the launcher)")
    for verb in ("pause", "unpause", "cancel"):
        pv = rnsub.add_parser(verb, help=f"{verb} a live run's container")
        pv.add_argument("key", help="registry key")
        pv.add_argument("--port", type=int, default=None)
    resume = rnsub.add_parser("resume", help="resume a capacity-paused scientific phase")
    resume.add_argument("key", help="registry key")
    resume.add_argument("--port", type=int, default=None)
    interrupt = rnsub.add_parser("interrupt-correction", help="stop a correction round and keep audited findings")
    interrupt.add_argument("key", help="registry key")
    interrupt.add_argument("--round", type=int, required=True, help="active correction round from runs show")
    interrupt.add_argument("--port", type=int, default=None)
    continuation = rnsub.add_parser("continue-corrections", help="continue pending corrections from a frozen checkpoint")
    continuation.add_argument("key", help="registry key")
    resume_finalization = rnsub.add_parser("resume-finalization", help="finish a question run from saved research or audit")
    resume_finalization.add_argument("key", help="registry key")
    rr = rnsub.add_parser("rerun", help="relaunch a run's recorded spec as a new run")
    rr.add_argument("key", help="registry key")
    rr.add_argument("--name", default="")
    rr.add_argument("--brief", default="")
    rr.add_argument("--port", type=int, default=None)
    ad = rnsub.add_parser("adopt", help="register an existing bundle dir")
    ad.add_argument("--bundle", required=True, help="bundle directory on the service host")
    ad.add_argument("--name", default="")
    ad.add_argument("--brief", default="")
    for command_parser in list(sub.choices.values()) + list(rnsub.choices.values()):
        if command_parser not in (rn, auth, sources) and not any(action.dest == 'port' for action in command_parser._actions):
            command_parser.add_argument('--port', type=int, default=None)
    return ap


def _main(argv: list[str] | None = None, *, service_owned=False) -> int:
    args = argument_parser().parse_args(argv)
    if args.cmd == 'connect':
        from .connect_cli import run
        return run(args, _runs_port(args))
    if args.cmd == 'mcp':
        from .mcp_server import main as mcp_main
        return mcp_main(_runs_port(args))
    if args.cmd == 'sources':
        from .command_client import run
        return run(args, _runs_port(args))
    if not service_owned and args.cmd not in ('auth', 'run', 'bundle') and not (args.cmd == 'runs' and args.runs_cmd == 'serve'):
        from .command_client import run
        return run(args, _runs_port(args))
    if args.cmd == "bundle":
        from .research_cli import fetch_bundle
        return fetch_bundle(args, _runs_port(args))
    if args.cmd == "run":
        from .research_cli import run as compiled_run
        return compiled_run(args, _runs_port(args))
    if args.cmd == "auth":
        from .auth_cli import run as auth_run
        return auth_run(args, _runs_port(args))
    if args.cmd == "ask":
        from .coverage_runtime import run as coverage_run
        from .coverage_export import export_bundle as coverage_export
        workspace = Path(args.out)
        if workspace.exists() and (not workspace.is_dir() or any(workspace.iterdir())):
            print("Research requires a new empty workspace; existing data was not changed.", file=sys.stderr)
            return 1
        owns_workspace = False
        def reserved():
            nonlocal owns_workspace
            owns_workspace = True
        try:
            coverage_run(args.question, args.out, minimum_papers=args.minimum_papers,
                         on_reserved=reserved)
        except Exception as error:
            print(f"Research failed: {error}", file=sys.stderr)
            return 1
        finally:
            if owns_workspace and (workspace / "run.json").is_file():
                coverage_export(args.out)
        print(str(Path(args.out).resolve() / "answer.json"))
        return 0
    if args.cmd == "inspect":
        from . import report
        print(json.dumps(report.read_bundle(args.bundle), indent=2, default=str))
        return 0
    if args.cmd == "resume":
        from .cycle import ResumeError
        try:
            path = resume_bundle(args)
        except ResumeError as e:
            print(f"canary: cannot resume: {e}", file=sys.stderr)
            return 2
        except Exception as e:  # honest failure, never fake output
            _journal_failure(args.bundle, "resume", e)
            print(f"canary: error: {e}", file=sys.stderr)
            return 1
        print(path)
        return 0
    if args.cmd == "assess":
        try:
            path = assess_only(args.run_dir, args.out)
        except Exception as e:  # honest failure, never fake output
            print(f"canary: error: {e}", file=sys.stderr)
            return 1
        print(path)
        return 0
    if args.cmd == "publish":
        try:
            if args.bundle:
                url = publish_bundle(args.repo, args.bundle)
            elif args.run_dir:
                url = publish_recorded(args.repo, args.run_dir, args.round)
            else:
                print("canary: error: publish needs --bundle or --run-dir",
                      file=sys.stderr)
                return 2
        except Exception as e:
            print(f"canary: error: {e}", file=sys.stderr)
            return 1
        print(url)
        return 0
    if args.cmd == "runs":
        return runs_cmd(args)
    try:
        spec = build_spec(args)
        bandit = build_bandit(args)
        check_cmd = parse_check_cmd(getattr(args, "check_cmd", None))
    except InvalidSpec as e:
        print(f"canary: invalid input: {e}", file=sys.stderr)
        return 2
    try:
        if args.cmd == "review":
            path = review(spec, assess=args.assess)
        elif args.cmd == "analyze":
            path = analyze(spec, assess=args.assess)
        elif args.cmd == "revise":
            path = revise(args.run_dir, args.repo, args.rounds, args.out,
                          profile=args.profile, check_cmd=check_cmd)
        else:
            path = cycle(spec, args.repo, assess=args.assess, bandit=bandit,
                         check_cmd=check_cmd)
    except Exception as e:  # honest failure, never fake output
        owned_out = spec.out_dir if spec is not None else args.out
        _journal_failure(owned_out, args.cmd, e)
        print(f"canary: error: {e}", file=sys.stderr)
        return 1
    print(path)
    return 0


def build_spec(args) -> RunSpec | None:
    """Validate CLI arguments into a RunSpec before any external call."""
    if args.cmd == "revise":
        return None
    if args.cmd == "review":
        return RunSpec(question=args.question, max_papers=args.max_papers,
                       max_fulltext=args.max_fulltext,
                       year_from=args.year_from, out_dir=args.out)
    if args.cmd == "analyze":
        question = args.question.strip() or f"what predicts {args.target}?"
        return RunSpec(question=question, csv=args.csv, target=args.target, out_dir=args.out)
    return RunSpec(question=args.question, csv=args.csv, target=args.target,
                   max_iterations=args.max_iterations, max_papers=args.max_papers,
                   maintenance=args.maintenance, profile=args.profile,
                   revise_rounds=args.revise_rounds,
                   max_reseeds=getattr(args, "max_reseeds", 1),
                   max_fulltext=getattr(args, "max_fulltext", 2),
                   max_model_calls=args.max_calls, max_tokens=args.max_tokens,
                   wall_time_s=args.wall_time_s, out_dir=args.out)


def parse_check_cmd(raw: str | None) -> list[str] | None:
    """Operator-owned eval-gate command. None keeps the pytest default."""
    if raw is None or not raw.strip():
        return None
    try:
        parts = shlex.split(raw)
    except ValueError as e:
        raise InvalidSpec(f"check-cmd is not parseable: {e}") from e
    if not parts:
        return None
    return parts


def build_bandit(args):
    """Validate bandit flags into a config, or None when the experiment is off."""
    from .strategy import BanditConfig

    mode = getattr(args, "bandit_mode", "off")
    if mode == "off":
        return None
    try:
        return BanditConfig(mode=mode, epsilon=args.bandit_eps, seed=args.bandit_seed,
                            policy_dir=args.bandit_dir)
    except (TypeError, ValueError) as e:
        raise InvalidSpec(f"bandit config: {e}") from e


def cycle(spec: RunSpec, repo: str = ".", assess: bool = False, bandit=None,
          check_cmd: list[str] | None = None) -> str:
    from . import cycle as cyclemod, report
    run_id = report.begin_run(spec.out_dir, spec, "cycle")
    j = Journal(Path(spec.out_dir) / "journal.jsonl", run_id=run_id)
    outbox: dict = {}
    budget = RunBudget.from_spec(spec)
    client = MuseClient(budget=budget)
    res = cyclemod.run_cycle(
        spec.question, spec.csv, spec.target, spec.max_iterations, spec.max_papers,
        client, journal=j, maintenance=spec.maintenance,
        revise_rounds=spec.revise_rounds, repo_root=repo, outbox=outbox,
        spec=spec, budget=budget, record_dir=spec.out_dir, bandit=bandit,
        check_cmd=check_cmd,
    )
    if assess and not spec.maintenance:  # maintenance already persists assessments
        stopped = getattr(res.stopped, "value", res.stopped)
        _post_assess(j, spec.out_dir, True,
                     f"{len(res.iterations)} iterations, stopped={stopped}", client)
        # Post-assessment spends from the same budget after run_cycle
        # snapshotted usage: refresh so run.json reconciles (Issue #56).
        res = replace(res, usage=budget.usage_summary())
    path = report.write_cycle_bundle(spec.out_dir, spec.question, res, j, spec,
                                     outbox.get("revision"))
    if spec.maintenance and outbox.get("revision"):
        emit(j, "publish", "deferred",
             "export is a separate maintainer action: run `canary publish` explicitly")
        j.save(path / "journal.jsonl")
    manifest = report.read_bundle(spec.out_dir)["manifest"] or {}
    if manifest.get("status") == "restart_required":
        from .schedule import supervise

        supervise(spec.out_dir)  # fresh-worker legs in new processes
    return str(path / "synthesis.md")


def resume_bundle(args) -> str:
    from . import cycle as cyclemod, report
    from .cycle import ResumeError
    if getattr(args, "fork", None) and getattr(args, "expect_revision", None):
        raise ResumeError("--fork and --expect-revision are exclusive")
    if getattr(args, "expect_revision", None):
        res, journal, spec, out = cyclemod.resume_after_revision(
            args.bundle, MuseClient(), expect_revision=args.expect_revision)
    else:
        res, journal, spec, out = cyclemod.resume_cycle(args.bundle, MuseClient(),
                                                       fork_dir=args.fork)
    path = report.write_cycle_bundle(out, spec.question, res, journal, spec)
    return str(path / "synthesis.md")


def assess_only(run_dir: str, out: str | None) -> str:
    """Assess a past run's journal. Reads and writes records; changes no code.

    Never calls require_revision_trust: there is nothing to authorize, because
    no patch, subprocess, or tree mutation can happen on this path.
    """
    from . import report
    from .assess import assess_journal
    from .memory import Memory

    jr = Journal.load(Path(run_dir) / "journal.jsonl")
    outcome = f"past run at {run_dir}: {len(jr)} notes"
    for cand in ("run.json", "provenance.json"):
        p = Path(run_dir) / cand
        if p.exists():
            outcome += f"; {cand}={p.read_text(encoding='utf-8')[:800]}"
            break
    dest = Path(out or run_dir) / "assessments"
    memory = Memory(dest / "memory.jsonl")
    record = assess_journal(jr.notes, jr.text(max_chars=60000), outcome, MuseClient(),
                            memory=memory, out_dir=dest,
                            code_revision=report.code_revision())
    jr.save(Path(out or run_dir) / "journal.jsonl")
    print(f"assess: {record.id} status={record.status} "
          f"proposals={len(record.proposals)} calls={record.calls_spent}")
    return str(dest / f"{record.id}.md")


def publish_recorded(repo: str, run_dir: str, round_id: str = "latest") -> str:
    """Maintainer-only export of a recorded revision round. Separate process.

    The worker never calls this: it requires GITHUB_TOKEN, which the worker
    refuses to hold. The round's doc/report are rebuilt from the store record.
    """
    from . import promote as promotemod
    from .github_ops import GitHub, resolve_repo, resolve_token
    from .revise import load_round, new_run_id, publish_round

    store = promotemod.Store(Path(repo) / "runs" / "promotions")
    doc, rep = load_round(store, round_id)
    jr = Journal.load(Path(run_dir) / "journal.jsonl")
    gh = GitHub(resolve_token(), resolve_repo(repo))
    pub = publish_round(repo, new_run_id(), doc, rep, jr, gh)
    jr.save(Path(run_dir) / "journal.jsonl")
    print(f"publish: issue={pub.issue_url or 'none'} pr={pub.pr_url or 'none'} "
          f"merged={pub.merged}")
    return pub.pr_url or pub.issue_url or ""


def publish_bundle(repo: str, bundle: str) -> str:
    """Maintainer-only bridge: kept guest diffs from an export bundle to PR.

    The worker never calls this: it requires GITHUB_TOKEN, which the worker
    refuses to hold. The bundle is scan-gated and every kept diff is
    verified against its candidate manifest before anything is applied.
    """
    from .github_ops import GitHub, resolve_repo, resolve_token
    from .revise import new_run_id, publish_container_bundle

    jr = Journal.load(Path(bundle) / "journal.jsonl")
    gh = GitHub(resolve_token(), resolve_repo(repo))
    pub = publish_container_bundle(repo, bundle, new_run_id(), jr, gh)
    jr.save(Path(bundle) / "journal.jsonl")
    print(f"publish: issue={pub.issue_url or 'none'} pr={pub.pr_url or 'none'} "
          f"merged={pub.merged}")
    return pub.pr_url or pub.issue_url or ""


def _runs_registry() -> str:
    return os.environ.get("CANARY_RUNS_REGISTRY", str(runsmod.REGISTRY))


def _runs_port(args) -> int:
    if getattr(args, "port", None):
        return args.port
    try:
        return int(os.environ.get("CANARY_RUNS_PORT", "8789"))
    except ValueError:
        return 8789


def _runs_post(port: int, path: str, payload: dict):
    try:
        r = httpx.post(f"http://127.0.0.1:{port}{path}", json=payload, timeout=30.0)
    except httpx.HTTPError:
        return None, ("runsd is not serving on 127.0.0.1:"
                      f"{port} — start it with: canary runs serve --port {port}")
    if r.status_code >= 400:
        try:
            return None, r.json().get("error", f"HTTP {r.status_code}")
        except ValueError:
            return None, f"HTTP {r.status_code}"
    return r.json(), ""


def runs_cmd(args) -> int:
    """Named-runs control surface (local reads + daemon actions)."""
    from . import dashboard as dashboardmod

    cmd = args.runs_cmd
    if cmd == "serve":
        dashboardmod.serve(_runs_port(args), host=args.host, dashboard_enabled=not args.no_dashboard)
        return 0
    if cmd == 'status':
        try:
            response = httpx.get(f'http://127.0.0.1:{_runs_port(args)}/api/status', timeout=10, trust_env=False)
            response.raise_for_status()
            print(json.dumps(response.json(), indent=2))
            return 0
        except (httpx.HTTPError, ValueError):
            print('Canary API unavailable; start it with: canary runs serve', file=sys.stderr)
            return 1
    if cmd == "list":
        rows = runsmod.load(_runs_registry())
        print(f"{'KEY':28} {'STATUS':12} {'KIND':8} NAME")
        for row in rows:
            print(f"{row.get('key', '?'):28} {row.get('status', '?'):12} "
                  f"{row.get('kind', '?'):8} {row.get('name', '')}")
        return 0
    if cmd == "show":
        row = runsmod.get(args.key, _runs_registry())
        if row is None:
            print(f"canary: unknown run {args.key}", file=sys.stderr)
            return 1
        print(json.dumps(row, indent=1))
        return 0
    if cmd == "log":
        row = runsmod.get(args.key, _runs_registry())
        if row is None:
            print(f"canary: unknown run {args.key}", file=sys.stderr)
            return 1
        bundle = row.get("bundle", "")
        if args.stream in ("all", "timeline"):
            for ev in dashboardmod.merged_timeline(bundle, args.tail):
                print(f"{ev['t']} s{ev['seq']} [{ev['source']}:"
                      f"{ev['phase']}/{ev['event']}] {ev['detail']}")
        if args.stream in ("all", "console"):
            console = dashboardmod.console_tail(bundle, args.tail)
            if console["present"]:
                print("--- console ---")
                print("\n".join(console["lines"]))
            else:
                print(f"--- console: {console['note']}")
        return 0
    if cmd == "adopt":
        if not Path(args.bundle).is_dir():
            print(f"canary: not a directory: {args.bundle}", file=sys.stderr)
            return 1
        row = runsmod.adopt_bundle(args.bundle, args.name, args.brief,
                                   _runs_registry())
        print(f"adopted {row['key']}: {row['name']} [{row['status']}]")
        return 0
    port = _runs_port(args)
    if cmd == "start":
        argv = list(args.argv or [])
        if argv and argv[0] == "--":
            argv = argv[1:]
        data, err = _runs_post(port, "/api/runs",
                               {"name": args.name, "brief": args.brief, "argv": argv,
                                "env": runsmod.ambient_launch_env()})
        if err:
            print(f"canary: error: {err}", file=sys.stderr)
            return 1
        print(f"launched {data['key']}")
        return 0
    if cmd in ("pause", "unpause", "cancel"):
        data, err = _runs_post(port, f"/api/runs/{args.key}/{cmd}", {})
        if err:
            print(f"canary: error: {err}", file=sys.stderr)
            return 1
        print(f"{args.key}: {data['status']}")
        return 0
    if cmd == "rerun":
        data, err = _runs_post(port, f"/api/runs/{args.key}/rerun",
                               {"name": args.name, "brief": args.brief})
        if err:
            print(f"canary: error: {err}", file=sys.stderr)
            return 1
        print(f"relaunched {args.key} as {data['key']}")
        return 0
    print(f"canary: unknown runs command {cmd}", file=sys.stderr)
    return 2


def analyze(spec: RunSpec, assess: bool = False) -> str:
    from . import analysis, data as datamod, cycle as cyclemod, modeling, report
    run_id = report.begin_run(spec.out_dir, spec, "analyze")
    j = Journal(Path(spec.out_dir) / "journal.jsonl", run_id=run_id)
    emit(j, "analyze", "start", f"{spec.csv} target={spec.target}")
    if analysis.classify_analysis(spec.question) == "causal":
        emit(j, "analyze", "causal-refused", spec.question[:200])
        raise RuntimeError(analysis.CAUSAL_REFUSAL)
    df = datamod.load_csv(spec.csv)
    prep = datamod.prepare(df, spec.target, seed=cyclemod.split_seed(spec.csv, spec.target,
                                                                    spec.question))
    emit(j, "analyze", "prepared", f"{prep.profile.n_rows} rows, {prep.profile.task}")
    res = modeling.run(prep)
    emit(j, "analyze", "modeled", f"{res.best} test={res.best_test} baseline={res.baseline_test}")
    report.record_analysis_inputs(spec.out_dir, spec.question, spec.csv, spec.target, prep, res)
    client = MuseClient(budget=RunBudget.from_spec(spec))
    findings = analysis.narrate(spec.question, prep, res, client)
    emit(j, "analyze", "narrated", f"warnings={len(res.warnings)}")
    _post_assess(j, spec.out_dir, assess,
                 f"analyze: {res.best} test={res.best_test} baseline={res.baseline_test}",
                 client)
    path = report.write_analysis_bundle(spec.out_dir, spec.question, spec.csv, spec.target,
                                        prep, res, findings, j)
    return str(path / "analysis.md")


def revise(run_dir: str, repo: str, rounds: int, out: str | None,
           profile: str = "dev", check_cmd: list[str] | None = None) -> str:
    from .revise import require_prod_branch

    require_prod_branch(repo, profile)  # prod runs on main only, before any work
    jr = Journal.load(Path(run_dir) / "journal.jsonl")
    outcome = f"past run at {run_dir}: {len(jr)} notes"
    for cand in ("run.json", "provenance.json"):
        p = Path(run_dir) / cand
        if p.exists():
            outcome += f"; {cand}={p.read_text(encoding='utf-8')[:800]}"
            break
    doc, rep = revise_from_journal(jr.text(), outcome, repo, MuseClient(), rounds=rounds,
                                   journal=jr, check_cmd=check_cmd)
    dest = Path(out or run_dir)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "assessment.md").write_text(doc.markdown + "\n", encoding="utf-8")
    jr.save(dest / "journal.jsonl")
    print(f"revise: kept={rep.kept} reverted={rep.reverted} skipped={rep.skipped}")
    emit(jr, "publish", "deferred",
         "export is a separate maintainer action: run `canary publish` explicitly")
    jr.save(dest / "journal.jsonl")
    return str(dest / "assessment.md")


def main(argv=None) -> int:
    return _main(argv)


def engine_main(argv=None) -> int:
    """Internal API-owned legacy worker adapter; never a public CLI entry point."""
    return _main(argv, service_owned=True)


if __name__ == "__main__":
    raise SystemExit(main())
