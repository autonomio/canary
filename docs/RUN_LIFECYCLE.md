# Research commands and lifecycle

The HTTP service owns application actions. `canary ask`, `run`, `bundle`, `auth`,
registry/log/control commands and retained compatibility commands are clients.
`canary runs serve` is service bootstrap. Clients never launch a research worker,
query a provider or read a local run registry to satisfy an application action.

```sh
canary ask "How do capsid amino acid changes affect folding and yield?"
canary runs show RUN_KEY
canary runs log RUN_KEY --tail 30
canary runs cancel RUN_KEY
canary runs interrupt-correction RUN_KEY --round N
canary bundle RUN_KEY
```

During correction, `canary runs show RUN_KEY` reports the active round and deadline.
The dashboard's **Stop correction** action and `POST /api/runs/{key}/interrupt-correction`
both target that round. An interrupted or expired correction is recorded as a failed round.
Canary finishes the bundle with claims supported by the last valid audit.
If the shared native server cannot confirm the correction turn stopped during
cleanup, Canary stops that server before finalizing. Other turns on the same
server can lose their connection. The correction receipt records this escalation.
If the server already exited, the receipt and dashboard report that separately.
The startup transport observes the correction stop while sending or waiting on a
native request. A stopped resume attempts to archive the original thread.

Submission is asynchronous and returns a run key. All commands accept `--port`;
`CANARY_RUNS_PORT` supplies the default. `ask --out` is replaced by service-owned
storage; retrieve the bundle through the API. YAML submissions/repetitions retain
the compiled models, reasoning effort, paper target and audit budget. Neither the
client nor cancellation changes the scientific reasoning settings or admits findings.

## Native run control

`POST /api/runs/{key}/cancel` requests cancellation and returns HTTP 202. The service
records the request, stops active deterministic tool workers, then the native worker
and its descendants (including separate process sessions). PID birth identities
prevent a stale registry row from targeting a reused PID. The native worker preserves
committed scientific files and available usage receipts, exports the partial view,
and seals a bundle when cleanup completes. Forced termination can leave an unsealed
partial bundle; it is never represented as scientific acceptance.

`cancelling` means work is stopping; `cancelled` is terminal. The dashboard offers
Cancel for live service-owned native workers. Container pause/resume remains the
retained container action and is not shown for native workers. Repeated reads do not
turn missing usage into zero or make a partial audit complete.

Native process ownership is recorded before the API returns the run key. On restart,
the service checks the recorded process identity instead of inferring liveness from
an old `researching` file. Dead workers with unfinished manifests become interrupted;
live workers remain observable and cancellable without their original in-memory
Popen handle. Detached orchestration workers survive a service restart. New
scientific sessions use the [API-owned shared Codex runtime](SHARED_CODEX.md); a
shared turn ends if its owning service stops, with partial work preserved and no
automatic scientific retry. API tools also require the service to be available.

If the run shows **Resume finalization**, use it to finish publishing from its
saved audit checkpoint without repeating research. When the run reports
`can_resume_finalization: true`, API clients can send an empty JSON object to
`POST /api/runs/{key}/resume-finalization`. For a cancelled run with a saved
verified result and unfinished bundle, **Finish saving verified results** uses
the same action. It checks the original audit and compiled inputs, keeps the
cancellation, and completes packaging without starting research or another audit.
If the run summary was never saved, the worker requires the saved audit to match
the immutable bound audit for the recorded round. The export still requires a
finished inventory and verifies its recorded sources.

Transient model capacity (`server_overloaded`) is the one native error a role waits out:
the service pauses it with a bounded backoff, then resumes the same native session on the
same model and account. While a role waits, the run keeps its status and
`GET /api/runs/{key}` (CLI `canary runs show`, MCP `canary_run`) adds `capacity_pause`: the
role, the native error, when the session resumes and how much of the pause bound is used.
The dashboard badge reads "Waiting for model capacity", and `canary runs log` shows each
pause and resumption. Details are in [shared execution](SHARED_CODEX.md).

A capacity resume or a correction continuation runs on the Canary release installed at that time, which can be
later than the release the run started on. Its session still accepts records written under the investigation
schema the run started with: each record may have the fields of either schema, and only fields both require are
required. Canary reads that schema from the run's `investigation-schema.json` (a correction continuation copies
it from the checkpoint) and uses it only when its SHA-256 matches a schema a release wrote, listed in
`coverage_protocol.INVESTIGATION_SCHEMAS`; otherwise the current schema applies. `canary runs log` shows when a
session accepts the earlier schema.

## Terminal outcomes

`GET /api/runs/{key}` (CLI `canary runs show`, MCP `canary_run`) says why a question run
stopped, not only that it stopped:

- `needs_clarification`: the researcher stopped because the question cannot be researched
  as asked. `clarification` holds `{question, reason}` for a person, `answered` is false and
  nothing is bound or audited. Answer the question, then submit a revised question as a new
  run. The dashboard shows the question on the answer page and in the question list.
- `declined` records a model safety decline in a successfully completed research turn.
  The accepted investigation explicitly carries `decline: {"reason": "model_safety"}`.
  The run has `answered: false`, `audit_status: not_run` and no resumable work. The
  dashboard shows "Declined for safety" in the question list and on the answer page.
  An ordinary empty result follows the usual lifecycle regardless of its caveat text.
  A native provider policy stop is reported through `native_error`.
- `failed`: the run could not complete. `failure` holds the recorded reason verbatim;
  `native_error` adds the native Codex terminal error when one was recorded. The dashboard's
  Run issue view shows the recorded reason before any log inference. `answered` is true only
  when the run committed claims; claim-free summary text from a stopped run is not an answer.
- `cancelled` and `interrupted` keep their meanings above.

A stopped run without a recorded audit reports `audit_status: not_run`; `pending` means the
run is still active. An audit session that ran and then exited nonzero, timed out or returned no
accepted final response (a verified completion receipt, or the full result from a backend without the
receipt schema) reports `audit_status: failed` (`cancelled` when stopped by the
service). The run is `partial` with `verification.failure` and `verification.stopped` set. No verdict
from the stopped session is accepted: only claims an earlier completed audit passed, unchanged since,
stay active. The same holds when a correction round fails; the claims the audit flagged stay withheld.
A correction that changes protected inputs is rejected. Canary restores the pre-round inputs and
records the affected paths in `verification.stopped.changed_inputs`. When `inputs_restored` is true,
claims passed by the last completed audit stay active. Changes without verified restoration withhold
the claims bound to the changed sources: a source's original, canonical text, `passages/<id>.jsonl` or
`download-receipts/<id>.json`, read through the claim's evidence, study results, dependency links, syntheses or the
audit checks that inspected it. Evidence and study results read from those sources leave the active output. Every claim
is withheld when a change names any other path; `verification.changed_inputs_rule` records this rule. Canary restores the research's `coverage-map.json` without stopping either kind of round
and records the restoration in `restored_inputs` in the round history.

## Scientific tools

The native scientist/auditor receives a run-scoped HTTP tool command:

```sh
python -m canary.tools_cli --run RUN_KEY discover --plan question-plan-draft.json
python -m canary.tools_cli --run RUN_KEY acquire --ids W123 W456
python -m canary.tools_cli --run RUN_KEY catalog
python -m canary.tools_cli --run RUN_KEY source W123 --match "yield" --context 2
```

Each calls `POST /api/runs/{key}/tools/{action}`. The service resolves the workspace;
the caller supplies a question plan or selected IDs, never a source-body location or
provider credential. Discover/acquire/finalize and active source-read receipts execute
in tracked API-owned tool processes. Acquisition retains concurrent per-paper workers,
cursor history and individual failures. Research waits for its already-running source
tools before binding findings. Cancellation stops those processes before snapshotting.
During audit and correction only `catalog` and `source` run; discover, acquire and finalize
return an error naming the phase.
Finished sources remain readable without appending to sealed scientific artifacts.

`catalog` returns typed `AgentReference` rows, and `acquire` receipts carry the same row, so
tool output never carries the complete paper metadata snapshot; see
[paper metadata](RESEARCH_BUNDLE.md#paper-metadata) for the fields. Fifty rows for 100-author
papers print in under 40,000 bytes. Native tool output can be truncated, so the research
prompt asks agents to read larger catalogs with code.

Network access is enabled for the native workspace sandbox so these local HTTP calls
can reach the service. This follows the [Codex network configuration](https://learn.chatgpt.com/docs/agent-approvals-security).
The fixed Sol 6.1/xhigh research and audit profiles, disabled delegation, source rules and
independent audit remain unchanged. The legacy `coverage_runtime` command also relays
through the API; its `--workspace` is an explicit service-host directory reference.
Prefer run IDs. Thread-usage inspection calls `/api/usage/threads/{id}`; the service
reads its shared credential/session context. `/api/log` and run-scoped receipts
retain their existing accounting views.

## Retained compatibility workflows and inputs

`POST /api/actions` accepts `{command, options}` for review/analyze/cycle/inspect/
resume/assess/revise/publish. The existing parser validates command fields and types;
the API launches its existing engine adapter asynchronously. Inspect returns a record
without launching science. These are retained workflows, not alternative model profiles
for the current compiled research path. Existing revision/promotion refusals remain.

`POST /api/inputs` accepts an octet-stream with Content-Length and returns an input ID.
The analysis CLI uploads its CSV, then references `input:<id>`; it does not assume the
client file exists on the service host. Engine outputs always use a new service-owned
workspace. Compatibility workflows that modify a historical bundle copy it first;
the original scientific files remain unchanged. Their accepted input/action packet is
retained so the API can repeat the action.

`POST /api/runs/import` accepts an explicit `server_path` plus optional name/brief.
`canary runs adopt --bundle SERVER_PATH` uses it. Existing registrations are reused
without erasing live ownership. Inspect/resume/assess may reference a registered run
key or an explicit service-host bundle directory. General browser uploads of whole
bundles are not implied by a client-side path. Local-footprint discovery follows in #125.

Engine unit tests call the internal engine adapter explicitly. Public command tests
exercise real HTTP requests, input uploads and source retrieval separately. Process
tests use synthetic workers/descendants and never constitute live scientific evidence.
