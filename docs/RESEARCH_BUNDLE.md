# Compiled research and research bundles

Canary produces a research bundle. A consumer can inspect it, render it, or admit its contents into a world model. World-model identity resolution, promotion, maintenance and retirement belong to the consumer.

## Declare, compile, run

The CLI reads a user declaration and calls the local API. The API owns the single compiler and the existing scientific workers. JSON callers use the same compiler as YAML callers; no client-side approval flag bypasses it.

```sh
canary runs serve
canary run docs/examples/research.yaml --dry-run
canary run docs/examples/research.yaml
canary bundle RUN_KEY
canary runs rerun RUN_KEY
canary bundle RUN_KEY --connector resolvent
```

The [example declaration](examples/research.yaml) records question, exact research/audit model and effort, unlimited audit duration, coverage selection, paper target, fresh retrieval and accessible full-source policy. Omitted supported fields resolve to those same defaults. Positive paper targets are required; scarcity remains a recorded research outcome. Both research and audit use Sol 6.1/xhigh in separate sessions with no time limit. Audit `budget_seconds` is omitted or null; finite limits and older Astra profiles are rejected explicitly. A [local-text source adapter](LOCAL_TEXT.md) accepts a server-side directory and optional JSONL metadata through the same declaration. Earlier research can be supplied explicitly as described below; other model profiles remain unsupported.

Compilation rejects duplicate/unknown keys, executable YAML, invalid types, incompatible settings, unsupported versions/models/effort and subagents. It performs no search, extraction or model call. Credentials stay in service configuration/Codex; the declaration has no credential or executable-hook fields. Submission allocates a fresh API-owned workspace. Auth and submission use the owner-operated local-origin boundary; there is no hosted multi-user identity system.

A normal submission compiles once, stages the accepted input, and launches the native worker. Before its scientific session starts, that worker stores the original YAML, resolved settings and compiler report in the reserved bundle. Startup failures before this point retain the staged input and service launcher log; the API labels the input staged rather than inventing a completed manifest.

Repetition uses the saved declaration/resolved settings and verifies their digest, then creates a new run ID and fresh corpus. Unsupported old settings fail explicitly. This repeats configuration, not model output, search results or a previous software installation. Actual prompts, output schemas, CLI versions/invocations, Python, engine source fingerprints and dependency-lock digest remain inspectable. No model or effort fallback is applied.

## Continue from supplied research state

The optional `research_state` object supplies the relevant existing research for the question. Set `continue_research: true` to seek new evidence using that state and avoid reselecting previously reviewed publications. Without the flag, the supplied state is background. Normal requests without these fields retain their existing behavior.

```yaml
question: Which conditions still need independent testing?
continue_research: true
research_state:
  provenance: {repository: example/world, revision: recorded-revision}
  claims: []
  references: [{id: W123, doi: '10.0000/example'}]
  reviewed_papers:
    - {work_id: W123, eligibility: core, investigated_sections: [Methods, Results]}
```

Use the same declaration with `canary run`, HTTP `spec`, or the advertised MCP submission tool. The question form also accepts research-state JSON and the continuation flag. The API freezes the state into the specification, writes `research-state.json`, and shows the supplied input in the run's research bundle. Repeating settings preserves this same supplied state; callers must submit a new state to use a newer world-model revision.

The state is nonempty JSON data (at most 10 MiB and 64 nesting levels; YAML aliases within the state are rejected), never executable instructions or automatically verified evidence. It may include claims, evidence, source passages, references, review records, gaps and provenance; nested data is preserved. A continuation requires a state. Only documented substantive reviews establish previous coverage; a discovered or cited reference is not automatically a covered paper. Scientifically necessary revisits must have recorded selection reasons.

This is an input-only continuation: models, source acquisition, the paper target, fresh evidence binding, findings format and independent audit are unchanged. Previous reviews do not count toward this run's paper target, and inherited claim/passage IDs cannot be used as fresh evidence. Earlier runs and audits remain inaccessible to the scientific sessions except for the explicitly supplied research-state data. The supplied state also remains visible in the retained bundle after working files are released.

## Storage contract, version 1

New API-owned research uses a temporary working directory. On completion the
worker commits and verifies `resolvent.json`, then releases papers, complete
extracted texts, intermediate records and scientific console/event files. The
service also releases that request's staging input, launcher log and tool files.
Canary keeps the Resolvent contribution and its SHA-256 checksum. A separate
review file holds the methods appendix and any review decisions.
Registry rows retain small operational summaries for polling
and the log; native Codex account/session storage remains vendor-managed.

New contributions remove duplicate Canary values with `method_metadata.canary_encoding`
(`format: canary.references`, `version: 1`, the version Resolvent's research-state
reader decodes). Resolvent's native `claims`, `evidence`, `sources`, uncertainty/freshness
metadata, audit limitations, gaps and residue stay readable and unchanged. The research
artifact (`canary-research.json`) and dashboard projection use in-document references
and a shared value table. The bundle manifest (`canary-bundle.json`), which Resolvent
does not read and which holds a supplied research state twice, is stored whole as
base64 xz. It is listed under `compressed` with its exact byte count and SHA-256, and
kept out of `artifacts`, the reference-packed list Resolvent's reader decodes.
Contributions retained earlier keep their recorded layout; one over the limit is packed
again on export, with native records unchanged. The API rebuilds the original values
and exact embedded JSON strings in code, checking a SHA-256 of the reconstructed
extensions and of each decompressed manifest. It rejects unsupported versions,
missing/cyclic references, compressed data that inflates beyond its recorded size or
256 MiB, and changed content; no model interprets the encoding. Consumer-added
metadata remains supported.

`GET /api/runs/{key}/exports/resolvent` and `canary bundle RUN_KEY --connector resolvent`
return compact UTF-8 JSON or a manifest for an oversized verified export. For readers requiring the previous fully expanded
Canary artifacts, use `?representation=expanded` or CLI `--representation expanded`.
The MCP export tool advertises the same optional parameter through OpenAPI.
Applications receiving a standalone compact contribution can call
`canary.bundle_encoding.expand(contribution)`; native Resolvent records require
no decoding. Consumers inspecting embedded Canary JSON must use this reader or
the expanded API response, rather than ask an agent to resolve references.
Number spelling, integers beyond JavaScript's safe range and numeric object-key
order in encoded extensions survive a browser JSON parse/stringify round trip.

The dashboard always receives reconstructed findings through the API. Bundle
details show stored/expanded byte counts and the lossless saving, plus an expanded
download for compatibility. Manifest `encoding` fields are typed in OpenAPI.
Old plain bundles remain readable; re-export can encode them without rewriting
their stored files or checksums. Encoding is omitted when it would increase size.
Very large verified research artifacts use the same numbered downloads with the
original JSON values and a file checksum. Their retained JSON escapes non-ASCII
characters to keep subsequent reads bounded. The dashboard still shows the
complete answer and the bundle manifest reports the delivered byte count.

Canary measures the compact export as UTF-8 JSON followed by one newline. At up
to 10 MiB it returns the single file. Above 10 MiB, a verified export returns a
`canary.export-parts.v1` manifest with the total byte count, cap, part count and
SHA-256 of the complete file. The run's bundle manifest reports these delivery
options in `contribution`, including `part_count` when the file is split.
Fetch parts 1 through `part_count` with `?part=N` on the same export URL, with
`canary bundle RUN_KEY --connector resolvent --part N`, or with the `part`
argument of `canary_export`. The dashboard links to the manifest and each part.

Each part is a JSON file within the cap and contains a base64 slice of the
compact export and that slice's SHA-256. Pass the parsed manifest and the parsed
parts in numeric order to `canary.export_parts.assemble(manifest, parts)`. It
checks the count, order, slice sizes and checksums, and the complete file's
checksum before returning the original UTF-8 bytes. The parts are transport
files. The reassembled connector JSON retains its original size, findings and
uncertainty. To recover a run previously refused for size, request the export for
the same run key. The saved files and verification are reused.

Oversized compact contributions without a version 1 verification receipt return
HTTP 422 `contribution_too_large` with `bytes` and `limit_bytes`. The expanded
representation is a size-unbounded reading copy. Compressing the bundle manifest
removes repetition of supplied research state, and native round records name each
bound payload snapshot by digest.
The [offline replay](../validation/bundle-references-20261030/results.json) records
size and component CPU measurements, exact value/embedded-string round trips and
unchanged native records. It makes no full-question runtime or scientific-quality claim.

The JSON includes the original/resolved YAML settings, bound research payload,
claims/evidence/verbatim/reference links, uncertainty, freshness, gaps, residue,
audit scope and usage, plus the existing researcher-facing projection. No new
model call or scientific reinterpretation is performed during packaging. The
projection lets the dashboard read the same bundle as downstream consumers.

A retained bundle keeps `resolvent.json` with its checksum, the review decision history and
`evaluation-inputs.json` with its own checksum. The evaluation inputs hold what Canary needs to
score the run against a reference set: the screening record, study results, papers read and
research configuration. They are not exported to Resolvent. The archive download includes them;
runs retained before 0.13.0 keep them inside `resolvent.json`. [Evaluation](EVALUATION.md#results)

`retention.mode: bundle_only` and `source_bytes_retained: false` make the boundary
explicit in the API, CLI/MCP responses and frontend. Exact cited excerpts and
source locators/hashes are retained. Original full-paper bytes and complete text
cannot be reconstructed from the compact bundle alone; open the original source
URL for broader context. The context API returns `scope: excerpts`,
`text_complete: false`, and no local original URL. It does not present retained
quotes as a complete paper or reverify their offsets against absent full text.

Canary writes each review decision to `review-decisions.sqlite3`. When it clears
the working files, it records the checksum of the stored `resolvent.json` in the
decision history. Later corrections point back to the entries they amend. The
bundle ID and the last entry ID together identify an edition.

When you import a bundle, Canary checks its decisions against the history
in its data directory. If one history continues the other, Canary keeps the
longer history. If they disagree, the import reports a conflict and both
copies are preserved. Reads, further decisions and downloads use the
service’s copy and leave the bundle folder untouched. Canary reads the
folder again only on the next import, or on first use when the service has
no copy yet. Full and compact copies of the same bundle share one decision history
under its permanent ID. In the downloaded JSON, `base_sha256` gives the
verified checksum of `resolvent.json` for a compact copy. The full copy has
no such file, so the field is null. The archived SQLite database keeps the
compact checksum once Canary has recorded it, whichever copy you download.

[Risk-of-bias assessments](API.md#risk-of-bias-assessments), [assessments of bias from missing
results](API.md#bias-from-missing-results), [certainty ratings and the
discussion](API.md#certainty-of-the-evidence-by-outcome) are review decisions too, stored in the
same history with their method, answers, judgements, rules and evidence. They are not part of
`resolvent.json`.

The Canary archive includes the database and a copy you can read as JSON
(`review-decisions.json`). You can download the history even when the research
exceeds Resolvent’s 10 MiB export limit. [How to read or correct a decision](API.md#review-decisions).

Canary checks every earlier decision before saving another. In a local test,
saving 1,000 short decisions one at a time took 7.7 seconds and required 500,500
entry hashes. The cost grows with the square of the number of decisions.
Any faster write path must still detect a change to an earlier entry before
accepting another decision. Reading or downloading an edition also checks the
entries it contains. Reads share the bundle and history locks, so several
reads of one run proceed at once. Importing a bundle with decisions checks
both histories once more.

The retained bundle is checked before any working files are released. A failed
commit/export preserves the workspace. Only newly reserved API workers enter this
path; historical research, protected scientific artifacts, and externally supplied
local corpus files are preserved. Existing full-workspace bundles remain readable.

While a request is active, and in historical full-workspace bundles, these paths
remain the working format:

```text
bundle.json                  Version, persistent bundle ID, snapshot state, settings, artifact inventory, null_applies
research.yaml                Exact submitted YAML (generated YAML for JSON/question callers)
run-spec.json                Fully resolved settings; stable SHA-256 identity
compile-report.json          Compiler version/checks, bundle identity/time and engine fingerprints
run.json                     Execution outcome; answer availability and audit scope remain separate
question-plan.json           Question concepts, search branches, eligibility and screening instructions
selection.json               Candidate dispositions and selection rationale
coverage-map.json            Coverage and remaining needs
reviewed-papers.json          Actual source-reading record
papers/                      Saved original materials
texts/                       Canonical extracted text
passages/                    IDs, source IDs, text offsets, page markers and exact verbatim
payload.json                 Raw bound research graph, references and independent audit
investigation.json           Original scientific model output
answer.json, answer.md       Researcher-facing projection/report
research-*, audit-*           Prompts, schemas, events, invocations and usage receipts
profile.json                 Recorded scientific timing/usage
```

The manifest uses `format: canary.research-bundle`, `version: 1`, a persistent `RB-<uuid>` ID, `created_at`, `state`, `execution`, `specification`, `artifacts` and `limitations`. An artifact has a relative path, byte count and SHA-256. Compilation inputs are inventoried at initialization; the complete working inventory is sealed once the worker finishes, including failed runs. After release the API derives the manifest from the retained output and lists only `resolvent.json` as a downloadable artifact. The original construction inventory remains provenance metadata, not a promise that discarded files are available. `finished` describes a terminal snapshot, not scientific acceptance. Execution status, unanswered scope and incomplete audits remain explicit.

The artifact inventory retains research files recursively, including CSV tables, figures, helper scripts and source/receipt directories. It excludes the manifest itself, hidden files/directories, credential filenames, temporary files, bytecode/dependency directories and symlinks. Service registry/staging/launcher logs and native Codex's own account/session store remain outside this directory; per-run scientific events and usage receipts are inside. There is no automatic machine-wide index: the current registry and the deferred local-footprint work are distinct (see #125).

The writer reserves new workspaces and never replaces prior source bodies. Input hashes are checked on bundle reads; artifacts are hash-checked before download/export. Downloading the ZIP streams its file contents instead of loading all papers into memory. These are inspectable filesystem snapshots, not protection against an operator rewriting both files and their checksums. Original and extracted text hashes differ by design. Exact passage reconstruction is `canonical_text[start:end]`; visual tables/figures and scientific interpretation still require original-source inspection and audit.

Old runs are `legacy_unversioned` with no fabricated YAML/specification. Their existing findings remain readable. Damaged/unsupported manifests are labeled invalid while the existing research projection remains available. No historical scientific files are rewritten to add this format.

New question plans put screeners’ operational instructions in an optional
`screening_instructions` string array alongside `eligibility`. The research
API and `query-net.json` retain `eligibility.core`, `eligibility.supporting`
and `eligibility.exclusion` for protocol consumers. For the legacy mixed
criterion reported in #201, the published view moves the known instruction
into that array. The original plan and sealed artifacts preserve the recorded text.

Optional `clinicaltrials`, `epo`, `legaldatahunter` and `osf` sources are additive to the default
OpenAlex corpus. Their requested-source status and typed reference metadata survive
payload binding, dashboard projection and compact Resolvent export. Registry plans,
posted results, patent disclosures and legal texts retain their distinct meanings and do not
inflate paper counts. See [the optional-source contract](OPTIONAL_SOURCES.md).

## Findings

The shared researcher-facing heading is **Findings**. Current payloads retain their separate typed arrays:

| Type | Meaning | Connections and required context |
| --- | --- | --- |
| Claim | Attributed statement from the reviewed material | Uncertainty, freshness, evidence IDs and study-result IDs |
| Gap | What the scoped investigation cannot answer | Basis, claim IDs, evidence IDs, and `needed_to_resolve` |
| Residue | Relevant material that is neither a claim nor a gap, retained so it is not lost | Basis, claim IDs, evidence IDs, why it matters and scope; no required resolution or follow-up test |

Evidence records carry interpretation and a supports/qualifies/contradicts relation, separately from their verbatim. The chain is claim → evidence → canonical passage → reference → saved original. An evidence record without passage IDs is isolated rather than failing the run: when both research outputs carry one, Canary chooses between the saved investigation and the final response by its usual rules as if those records were valid, the mechanical audit records `Evidence lacks verbatim` for the record and each claim that relies on it, those claims go to correction while a round remains, and at the round limit they are withheld with the record while the other claims are served. The research output note names the records. A run that failed this way before can resume from its preserved research. Gap/residue links use the same IDs; links can be empty where their basis is a scoped limitation rather than a quoted assertion. An absence statement applies to the inspected scope, not all literature. Contradictions retain linked claims/evidence; next questions retain gap/residue IDs. Older residue follow-up fields remain visible as legacy metadata.

Every newly generated claim requires ordinal uncertainty (`low=1`, `moderate=2`, `high=3`, rationale) and `freshness`:

```json
{"policy":"unknown","as_of":null,"review_after":null,"triggers":[],"rationale":"No defensible review horizon is available."}
```

Freshness policies are `scheduled`, `event_driven`, `historical`, `unknown`. `as_of` is the source claim's date scope (ISO date or null), not today's extraction date. Scheduled review requires an ISO `review_after`; event-driven review requires triggers. Historical/unknown/event-driven records have no scheduled date. Passing a horizon means reassessment is due, not that the claim becomes false. Do not invent dates or TTLs. Legacy claims display unknown freshness. The frontend separates uncertainty from review horizons; it does not lower confidence, hide claims, start a review or rewrite a bundle when a date passes.

## API/client contract

| Action | Request | Response |
| --- | --- | --- |
| Compile only | `POST /api/runs/compile` with `{"yaml":"..."}` or `{"spec":{...}}` | Exact source YAML, resolved spec, digest, compiler version/checks; no worker |
| Submit | `POST /api/runs` with the same declaration plus optional name/brief | New key, spec digest, bundle URL; asynchronous worker |
| Read bundle | `GET /api/runs/{key}/bundle` | Versioned bundle record and the existing research projection |
| Read artifact | `GET /api/runs/{key}/bundle/artifacts/{relative_path}` | Hash-checked bytes; paths outside the recorded bundle are refused |
| Download archive | `GET /api/runs/{key}/bundle/archive` | Finished snapshot ZIP with manifest and inventoried artifacts |
| Repeat settings | `POST /api/runs/{key}/rerun` with `{}` | A distinct run using the saved compiled settings |
| Scientific round record | `GET /api/runs/{key}/revisions/{round}/{kind}` | Hash-checked original research, audit or correction record; survives source cleanup |
| Consumer handoff | `GET /api/runs/{key}/exports/resolvent` | Compact contribution within 10 MiB, or a verified export manifest with numbered part downloads |

Invalid declarations return HTTP 400 with `code: invalid_research_spec` and located field issues. Compile/submit declarations require JSON; foreign browser origins/hosts are refused. Existing research/source endpoints remain usable. The frontend now loads the bundle endpoint and renders the API's projection, original/resolved settings, repeat action, artifact links and export actions. It never reads local run files directly.

Packaging and [run lifecycle](RUN_LIFECYCLE.md) now cover installation, native cancellation
and public CLI migration. OpenAPI/MCP and the login-free local-footprint dashboard
remain subsequent slices. The primary README remains the final delivery step in
[the API-first map](API_FIRST.md).

## Resolvent pilot and further consumers

Canary keeps the workspace location in the local run registry. New compact contributions omit that path.
Before delivering a contribution, Canary checks the expanded records, including the embedded JSON files,
for absolute local paths and local account details. In quoted source text and provider metadata, it still checks
explicit machine path forms, prose path labels and structured path fields, while allowing ambiguous slash notation.
This includes retained answer passages, excerpts in admitted source records and code examples within quotations.
The check also applies to claim rechecks, numbered editions and multipart downloads. A failed check stops
delivery and preserves the sealed bytes. For older compact runs Canary removes
the workspace field from download copies and links each copy to the preceding download by its hash.
The originals remain unchanged in storage and may contain the workspace path in the ZIP.


The selected pilot is [autonomio/resolvent](https://github.com/autonomio/resolvent), contract revision `4993e7210429014cf217b0414e260156c95c8263` for a 1.0 export and `d7b5c1fa4a5678737fc4f4b1d130396cf84244eb` (Resolvent core 1.25.0) for a protocol 1.4, 1.5 or 1.6 edition. The 1.0 validator accepts files up to 10 MiB; the earlier pin `7d7e2da29b97814a70b42bd7bf442ee455b3da09` accepted 2 MiB. The old `Vaquum/Resolvent` URL redirects to the predecessor world model. The adapter normalizes a finished bundle into the current [source-material submission](https://github.com/autonomio/resolvent/blob/4993e7210429014cf217b0414e260156c95c8263/docs/contracts/activity/model_input_source.json), validated in tests against the pinned destination schema. No new topic research or canonical world-model write occurs during export.

The handoff uses a stable `RUN-<bundle uuid>` ID, deterministic local ID mappings and exact source excerpts/offsets/hashes. Connector **version 5** maps the producer's supported-only final graph, as version 4 did; it differs only in how round records are listed (below). Audited `reported_finding` records with linked study results become source-attributed `observed_fact` candidates; recommendations, documentary `source_record` records and other interpretations remain `derived_inference`. This records the stated study observation, not universal truth or consumer admission.

Evidence is independent only with a current explicit audit judgment, inspected/addressable source support and a study-family basis. Different URLs or an auditor session never establish independence. Evidence depending on premise claims is not promoted to independent. Original `low` uncertainty stays low only with independent inspected **supporting** evidence; otherwise `low`/`moderate` map to `medium` and `high` stays `high`. Original uncertainty/freshness and the final verdict, statement hash and scientific snapshot hash remain in `method_metadata.claim_metadata`.

Only source-justified within-run dependency/coupling links become native connectors, retaining their spec, reason, uncertainty and evidence. The neutral producer withholds claims depending on withheld premises and closes all active claim, evidence and connector references before the adapter runs. Evidence and study results used only by withheld or withdrawn claims are absent from active `evidence`, `sources` and `study_results`; they stay in `withheld_evidence`, `withheld_study_results` and each withheld claim record, and an auditor's uncertainty recommendation may still cite them. Such payloads record `verification.projection_version: 2`, and verification rejects reintroduced withheld-only records. Payloads finalized earlier record no projection version and keep their recorded projection. Typed `study_results`, linked `contradictions`, evidence-family judgments, `withheld_claims`, `withheld_study_results`, `claim_revisions` and `history_manifest` are first-class method metadata. In version 5, each `claim_revisions` round record omits its bound `payload` snapshot, which repeats the research graph, and names it by `payload_sha256` (SHA-256 of its key-sorted compact JSON); the complete hash-checked records stay in `canary-research.json` and the revision API. Run-level audit findings (`verification.run_findings`), a stopped verification and an incomplete final audit are restated in `result.limitations`. The adapter does not decide scientific acceptance or links to existing world-model claims.

Historical version 2/3 bundles remain readable with their original conservative mapping: all candidates `derived_inference`, independence unestablished and uncertainty at least medium. Retained historical exports are not rewritten to acquire version 4 judgments, and retained version 4 exports keep their complete round records.

A consumer that already holds an immutable, pre-scope export can run the
offline worker `python -I -m canary.retained_verification <original-export-sha256>`
with that export on standard input. It writes a separate projection to standard
output. It resolves the old ledger diagnostics against retained records and
reapplies the recorded independent audit. Only previously supported candidates
can survive. The original bundle and round records keep their historical
meaning, and the new artifact's `retained_verification.original_export_sha256`
binds the replay to the exact input. A result with no remaining candidate has
no admission receipt version. Exit 3 means the original digest or replay failed
verification.

Resolvent currently has no native residue or claim-freshness field. Those records are preserved losslessly in the research artifact/metadata rather than converted into claims or resolution tasks. Its receiving admission process must account for them. Gaps likewise remain typed in the retained artifact. No acceptance criteria, pre-research brief or world-model relationships are invented to fill fields.

Resolvent's contribution protocol 1.6, as 1.4 and 1.5 before it, gives each claim an envelope: its asserted and observed scope, outcome, assertion, studies, provenance and assessments. Under 1.6 an envelope may also carry a confidence level the claim writes with its span, the scales its outcome is measured on and the values a claim says its sources report inconsistently; [the API guide](API.md#claim-envelopes) gives when each is sent and the issue listed when it is not. Canary builds one per claim from the latest contribution edition and serves them at `GET /api/runs/{key}/claim-envelopes`, described in [the API guide](API.md#claim-envelopes). A run sealed after the switch to 1.4 also sends them in each edition's bytes, beginning with edition 1, built at sealing; [the API guide](API.md#envelopes-in-the-edition) describes how later editions carry them and what an edition sends when the builder fails. A run sealed before the switch keeps its 1.0 export.

Pass the resulting JSON as `input-artefacts/RUN-<uuid>.json` to a chosen compatible world-model repository. Resolvent's PR-side admission supplies dispositions, runs `scripts/world_control.py` and its compiler, and owns independent review and publication. Its generic template is not a destination for research data. The JSON is the retained handoff; an accompanying paper archive is not required for ingestion. Original full papers are not included in a compact bundle. Historical full-workspace archives remain available where they were retained. This delivery supplies normalization/export, not an unrequested publication to a destination repository.

Further adapters can consume this same bundle version using small mapping functions; there is no plugin framework or destination-specific field in the producer format. Representative adjacent systems are [Graphiti](https://github.com/getzep/graphiti) (temporal knowledge-graph episodes, including structured JSON), [Cognee](https://docs.cognee.ai/api-reference/introduction) (document ingestion followed by graph construction), and [Mem0](https://docs.mem0.ai/api-reference/memory/add-memories) (agent memory with optional inference). These are integration comparisons, not a measured adoption ranking. A connector must preserve source material, uncertainty, freshness, scoped gaps and residue even when the destination's default ingestion would extract or rewrite facts.

Vectorization/embeddings of bundle artifacts are explicitly deferred in #126. A vector index is a derived retrieval view and must never replace the exact research bundle or source chain.

### Disposable receiving proof

The verifier supports historical full-workspace bundles and compact contributions.
Historical archives permit original-material reconstruction. Compact contributions
permit exact retained-excerpt and locator/hash checks, with that narrower verification
scope explicitly recorded; discarded originals cannot be reconstructed. Use an empty disposable clone of `autonomio/resolvent` at the pinned revision for the export's protocol, not the template repository as a data destination; the verifier refuses another revision. A protocol 1.4, 1.5 or 1.6 edition is received at Resolvent core 1.25.0 (`d7b5c1fa4a5678737fc4f4b1d130396cf84244eb`), which reads claim envelopes, their stated estimates, levels, scales and reported values, accepts a span written with a bare decimal point or trailing zeros, and matches time points as the worth calculation in Canary does, a less specific named start such as "discharge" included; an earlier receiver refuses them, or can grade a claim on its own time point lower than Canary does. A 1.4 or 1.5 edition still records the contract revision it was sealed under, `2a43775b0f15a422c87ed86a6f32cdc79d2ed845` for 1.4 and `b763776e717f3938f4479b2b6ec84f078cced045` or `a01f077a03b6e1a4d0a6e32c477fb2a68088fa25` for 1.5. A 1.0 export needs the earlier pin (`4993e7210429014cf217b0414e260156c95c8263`). A contribution recorded against an older pin is received at its protocol's pin too, and the receipt names both and the protocol. Supply explicit admission decisions under its existing contract:

```sh
python scripts/verify_resolvent_receiver.py --api http://127.0.0.1:8789 \
  --run RUN_KEY --receiver /tmp/disposable-resolvent \
  --decisions /tmp/admission-decisions.json --output /tmp/new-receipt-directory
```

The verifier downloads the sealed manifest, handoff and original archive through Canary's API. It verifies every artifact hash and checks every handed-off verbatim. Historical
full-workspace archives permit reconstruction from exact canonical slices; compact
contributions are checked against their retained evidence passages and locators. It runs the receiving repository's research-state reader on the exact file and records whether it decodes the research artifact Canary reconstructs; admission does not need it, but otherwise that receiver reports the run's coverage as unknown. It then invokes the receiving repository's actual dry run, apply, closure compiler and idempotent retry. It retains the original ZIP, supplied decisions and command receipts. It never generates review decisions, starts research, submits a PR or certifies scientific quality.

The synthetic receiving proof on revision `7d7e2da29b97814a70b42bd7bf442ee455b3da09` exercised one explicitly synthetic low-uncertainty claim, preserved its original uncertainty and exact passage, and passed all four receiving operations. This establishes the integration path; a live bundle proof is recorded separately from fixtures.

The [receiving replay](../validation/resolvent-receiver-20261105/results.json) on the 1.0 pinned revision received a 2.93 MB synthetic contribution and a 7.97 MB one retained in the earlier layout and recorded against the earlier pin. The receiver's reader decoded both research artifacts, and dry run, apply, closure compiler and idempotent retry passed. The same 2.93 MB file fails at the earlier pin with `File exceeds the 2 MiB contribution limit`. With `CANARY_RESOLVENT_RECEIVER` set to a Resolvent clone, `tests/test_contribution_limit.py` runs this receiving path for a 2.9 MB contribution; without it, that test is skipped.

The [live receiving receipt](../validation/resolvent-receiver-20261025.json) uses the
new 50-paper PLA bundle: 16 candidates and 141 exact verbatims were transported
through HTTP with all inventoried bytes verified. In the disposable empty model,
one bounded historical claim (C02, the Rismalia tensile table) was admitted after
its exact table and surrounding page were inspected; 15 candidates were explicitly
deferred for later receiving-side admission. They remain in the original contribution,
research artifact and retained ZIP. Actual dry run, apply, closure compiler and
idempotent retry passed. The canonical record retained the submitted statement,
class and consumer uncertainty. This proves ingestion without inventing independent
semantic approval or publishing data into the template repository. The producer's
scientific audit was partial at its time budget and remains part of the handoff.


New native audits require standalone claims, typed defects and source-based evidence-independence assessments. `ScientificAudit` describes generation; `RecordedClaimCheck` and `EvidenceIndependence` expose saved judgments through the research API and its CLI/MCP clients. Verdicts carry `statement_sha256` and `claim_snapshot_sha256`; changes to shared scientific input invalidate them. Older audits remain readable and do not acquire retrospective hashes or new scientific judgments.


`audit.max_correction_rounds` defaults to 3; 0 performs an audit and withholds anything uncleared without a correction turn. At the limit, a claim faulted only for its links to other claims, supported by an earlier audit and unchanged since, is served with the open finding (see `verification.final_round_rule` in [COVERAGE_RUNTIME.md](COVERAGE_RUNTIME.md)). This limits revision rounds, not research or audit duration. The API's scientific execution request accepts `role: correction` with a server-authorized `round`; callers cannot select a thread, model, prompt or artifact path. CLI and MCP clients consume the same research contract.

`audit.correction_seconds` sets the wall-clock limit for each correction round, including
native retries and pauses. The default is 28,800 seconds (8 hours) and the range is
1–86,400 seconds (up to 24 hours). Repeating a saved run honors its recorded deadline.
Canary reports stream reconnects in correction status and receipts, and a round can
keep recovering until its deadline. If the deadline expires or a researcher stops
the round, Canary records the reason and finalizes from the last valid audit.

Final bundles expose `verification`, `withheld_claims` and `claim_revisions`. A fresh audit covers every revised/shared input; SHA-256 bindings remain verifiable against the recorded `verification.audit_basis` after filtering. The original investigation and all round records remain immutable scientific history. The dashboard shows counts/share withheld, per-claim history, split lineage and reasons. Original historical bundles retain their prior semantics; they are never retroactively corrected or filtered. New runs that fail before final projection cannot export raw claims.


`history_manifest` records the SHA-256 of each immutable scientific record. Research records retain the exact original JSON bytes as `source_json`; audit records retain both raw model output and its validated, hash-bound judgments, including the inspected context passages. `canary bundle RUN_KEY --round 0 --phase research` and MCP `canary_revision` read the same API record after compaction. The dashboard links those records and shows provisional correction/audit progress plus within-run relationships. No additional full-paper bytes are implied by a retained record.

## Paper metadata

New OpenAlex discovery responses retain a version 1 `paper_metadata` snapshot on each acquired source reference. The snapshot has `provider`, `provider_id`, `retrieved_at` (the metadata response time), and `attributes` with the original OpenAlex names and values. It includes publication date/year, citation counts by year and normalized impact, identifiers, authorships/ORCID/affiliations, venue/locations, type/language, topics/keywords/study-design tags, retraction flag, access/licence/version metadata, funders/awards and referenced-work IDs. The existing discovery request selects these fields; no additional model or provider call is introduced.

Unavailable fields are `null`; `0`, `false` and empty lists retain their provider meanings. Publication dates describe the provider's primary version. Author coverage is that of the discovery response and may be truncated by OpenAlex. A false retraction flag is not assurance that no correction or retraction exists; citation counts are index-specific observations, not reliability scores. Classifier tags are not verified full-paper study assessments.

The researcher source inspector exposes the snapshot and its provenance through the existing API projection, at `answer.references[].paper.extra.paper_metadata`. Resolvent exports retain one map at `method_metadata.paper_metadata`, keyed by Canary reference ID. Every exported source locator includes `paper_metadata_id` when a snapshot exists; claims reach it through their evidence and source links. Source dates prefer the recorded publication date over publication year. Compact and expanded exports preserve the same metadata, including after working files are released. Paper metadata was introduced in connector version 3; the verified-claims profile uses version 4. The destination's native schema is unchanged.

Agents receive allowlisted `AgentReference` rows, not complete references, in the `catalog` tool (live and retained), `/tools/acquire` receipts, `catalog.jsonl`, `audit-input.json` and `correction-input.json`. A row holds identity, the first three authors with `authors_total`, the original file, page and extraction status, and any local-text or additional-source fields. From the snapshot it carries only `publication_date` (full-date `as_of` and freshness checks), `type` (publication accounting) and `is_retracted` (the flag the source inspector alerts on), with `null` and `false` unchanged; rows without a recorded snapshot omit them. Citation metrics are excluded because counts are not reliability evidence, and study-design tags because they are unverified; authorships, locations, funders, referenced works, hashes and URLs are excluded too. `references.json`, `download-receipts/`, `payload.json`, bundles and exports keep complete references. The guarantee covers tool output and named agent inputs, not every workspace file: agents can still open complete download receipts and `references.json` during a run. New runs record `agent_paper_metadata_fields` in `run.json`. The source inspector states which snapshot fields those source rows carried and that the complete record remained readable, and says when a run did not record the fields.

Historical bundles remain readable, with metadata explicitly shown as not recorded. Export does not refresh, backfill or infer metadata. Full-text extraction and additional provider enrichment are outside this metadata contract.


Operational verification failure keeps the full working workspace, including original papers and failed-round receipts/checkpoints. Claims the last completed audit passed, unchanged since, stay active; every other claim is explicitly withheld, rather than silently compacted into an apparently completed scientific result. `verification.stopped` names the phase and round that did not finish and the audit round the active claims rest on. Completed reviews still compact normally. The round history and report show failed/cancelled attempts and their source scope; they do not fabricate a supported verdict.

### Methods appendix

The full ZIP includes `methods-appendix.json`. The dashboard and
`canary methods RUN_KEY` read the same appendix. Before releasing the
working files, Canary saves it in `review-decisions.sqlite3` and binds that
file to the compact bundle. The Resolvent contribution keeps its existing format.

New runs record only the endpoint for search requests. Saved paper links keep query
parameters that identify the paper. Canary removes login details, fragments and
recognised credential or signing parameters from those links. ZIPs and individual artifact downloads preserve the sealed
files byte for byte. Older receipts can therefore contain full addresses. Original papers
and raw provider responses can also contain links as supplied by their authors or providers.

Each search round lists the exact terms, the source’s match count, the
number of records retrieved and the last recorded request. A paper found by
two queries counts in each query. Older reviews can show a match count
without a retrieval count or date.

A session receipt identifies the software that ran. The appendix gives the
SHA-256 of the saved prompt and leaves out its text, which Canary writes from the
review question and its own template. Prompts in a compact review and its ZIP
can reveal the operator’s username through the path to the Python interpreter.
A review can supply
`methods-evaluations.json`, an array with one HTTPS `url` and one
`configuration` per evaluation. The role, tool, version, model, effort
and prompt SHA-256 must all match the session for its citation to appear.
If the receipt records a retry or a capacity pause, the appendix withholds
the citation because the evaluation covers only the initial prompt.
For the research session, the appendix also checks the evaluations shipped
with Canary. It cites a reported evaluation whose tool, version, model,
effort and prompt template (the SHA-256 of `coverage_protocol.py` in the
run's `compile-report.json`) match, with its reference sets and screening
figures, and names any of the other engine sources, Python version or
dependency lock that differ. When none matches, it names the settings each
reported evaluation tested differently. [Evaluation](EVALUATION.md#results)

### Review protocols

Canary saves the first accepted protocol before it fetches search results. The methods
appendix shows the original plan and each amendment. An outcome has a stable identifier
for its name, unit, time point and effect measure. A change to any of these gives it a
new identifier. The version digest identifies the whole dated plan.

Use **Download dated protocol** in the dashboard or run `canary protocol RUN_KEY` to
export the recorded versions for registration. The API serves the same JSON at
`GET /api/runs/{key}/prisma/protocol`. It becomes available once discovery has
accepted the first draft and remains available after compaction.

The declaration can include `registration: {status: unregistered}`. For a registered
review, supply `status: registered`, `registry` and `identifier`. To cite a registration
date, supply `registered_on` as a quoted calendar date and `record_url` as the public
registry link. Omission leaves the status unknown. Canary records local times for each
version. The cited registry record is the independent source for the registration date.

The optional `protocol_author` in the review declaration names the human author.
You can enter it under **Study brief** in the dashboard or with `canary ask --protocol-author`.
A review without a supplied name has no byline.

A decision with subject ID `protocol:<version digest>` records approval or rejection
of that version. Its decision history identifies the reviewer and the time of the
decision. A software draft on its own carries no approval.

### Studies

A study is the group of participants, specimens, experiments or datasets behind one or more
reports. Registrations, interim reports and follow-ups of the same study are listed together.
Each report shows whether its match to the study is confirmed, uncertain or disputed, with the
basis and passages for that match. Subjects shared by separate studies are recorded in
`shared_with` and leave the study identity unchanged. From 0.24.0 each link lists, for each outcome both studies
report with shared subjects, how many subjects are shared and how many count in each study's result for that outcome,
with null for a number the reports do not give. A shared count larger than either size is flagged as
`shared_count_exceeds_size`, and two records of one pair that give different numbers for an outcome, analysis
population and kind of shared subject as `shared_counts_disagree`. From 0.26.0 each entry names the analysis population
its three numbers come from in `analysis_population`: `intention_to_treat`, `per_protocol`, `as_treated`, `other`,
`not_reported` or `not_applicable`. A report giving both intention-to-treat and per-protocol numbers gives one entry for
each, so two entries for one outcome are a duplicate only when they name the same population. The two studies of a pair
that record an outcome from different sets of stated populations are flagged as `shared_populations_differ`; when
either side leaves a population unstated, records `not_reported` or records a value outside the list, the records cannot be matched and are flagged as
`shared_population_unstated` instead, even when both sides record the same such value, and their counts are not
compared. Entries saved before 0.26.0, where both sides name no population, are compared as before. The Resolvent export has no place for the population.

From 0.24.0 each study lists its `registrations`: each registration number the reports give, with its registry, such
as `nct` or `isrctn` (or `other` with the registry's name), and the passages that show it. Canary checks each number
against its registry's format, such as NCT followed by eight digits, and flags one that does not fit as
`registration_number_format`, keeping it as recorded; the export marks it with `number_fits`. A registration recorded
for two studies is flagged as `registration_in_two_studies`: a listed registry's registration is its registry and number,
and an `other` registration is also told apart by its registry name. Each exported report carries `identifiers`: its DOI,
OpenAlex work ID and PubMed ID, filled from the reference metadata and null when unknown.

Each study records its citation, design, setting, population, sample size, follow-up, funding,
groups and the other variables named in the protocol. Each value cites passages from the
study's own reports, or is null when the reports do not give it.

Open **Studies** in the dashboard, run `canary studies RUN_KEY` or call
`GET /api/runs/{key}/studies`. The response holds the studies, their results with the copy,
calculation and check behind each value, the protocol outcome definitions and every edition of
the table. A subject total counts each study once. It stays unknown when a
study does not report its count or when studies share subjects. Defects in the study records,
such as an included report with no study, are listed with the table and in the mechanical
audit. These issues preserve the independent claim verdicts. If included report
membership disagrees with the study table, or the independent audit records a
material study accounting defect with inspected passages, the run is partial.
A review's own report must sit in exactly the studies its review names. A study that
records the review only as an `other` report or a `secondary_analysis` of its trial,
as when the study table represents the trials a review pools, adds to the review's
studies without a disagreement, and the dashboard marks those reports as secondary,
whether or not Canary holds their text. A study that also records the review as any
other kind of report must be one the review names. A run checked before this rule
keeps its recorded mismatches, and the dashboard says so beside each such report.
A finding that names current claims affects only the claims it names. Its report, study
and passage IDs still say which evidence and study results it reaches; those are withheld
unless another claim links them, so a claim the finding leaves out keeps the records it
cites, including a study result a surviving derived comparison relies on through a combined
synthesis. Under the same rule a withheld claim never takes such a pooled result out of the active
output while that comparison stays. Each audit bound from 0.36.2 records `study_accounting_rule: named_claims`, and a run's
`verification.study_accounting_rule` copies its final audit's. Every projection follows the rule of the
audit it replays: an audit bound before 0.36.2, a correction checkpoint resting on one, a continuation
that stops before a fresh audit, and earlier audits whose summaries are reused all keep the rule that
traced the finding
to the claims that rely on those records: the claims it names, the claims linked
directly to an affected study result or evidence item, and the derived comparisons that
state a combined synthesis's pooled result when an affected result is pooled in it. Under
that rule a claim about another study's own result is not affected because both sit in one
synthesis. A study accounting issue with no named claims, from the mechanical audit, is
still traced that way. A run finalized before 0.34.2 keeps the answer it recorded under the earlier rule, which
withheld every claim of such a synthesis. Runs finalized with premise audits from 0.34.3
record `verification.projection_version: 7` and are checked under the current rule only;
a version 6 run is checked under whichever rule gives its served claims.
A finding that names no claim, such
as a defect in the count of reviewed publications, is a run finding: it is
reported with the run and withholds no claim. Unresolved affected claims and their dependent
claims are withheld through the existing claim projection. The Resolvent
export keeps the findings and carries a version 1 receipt for any remaining
supported claims. Saved results whose findings lack recorded scope keep their
original admission hold.

A report Canary holds no text of can still belong to an included study when people read it and
recorded its inclusion, through `screening:` and `full-report:` decisions. Its download receipt
gives the reason, such as closed access or a licence that does not let Canary keep the text, and
may list in `looked` where Canary looked, when, and what it found. The study table, the methods
appendix, the dashboard and the HTML report show **No text held by Canary** beside the study,
with that reason and who read the report. The report is never shown as a defect, dropped or
counted as read by Canary. The record flow counts it as assessed and included, adds a line for
reports with no text held by Canary, and notes how many included reports have none. Canary's own
extraction and passages are unavailable for that study.

Each study result names its study. A result for a planned outcome also names the outcome as the
latest protocol version words it. Canary links that name to the outcome ID and the SHA-256 of that
protocol version when it checks, records and exports the table; the saved investigation keeps the
name. A name that matches no outcome, or more than one, is listed with the table. The result records the time point, effect measure,
each group's value, standard deviation (for a continuous outcome) and denominator, the effect estimate and its
precision, and which group a larger value favours. Precision is typed by its kind: a confidence interval with its level
and bounds, a standard deviation or standard error with its number, an interquartile range with its quartiles, a range
with its minimum and maximum, or `other` with the precision exactly as reported, for a rarer form such as a coefficient of
variation. An `other` always has its text, and Canary flags one without it as `other_precision_without_text`. A ± value
whose kind the study does not say has the kind `not_reported` and keeps its number; Canary never treats it as a standard
deviation, and a calculation that does records the assumption. A confidence interval always has its level, or the
level's state when the study does not say it; one without either is flagged as `confidence_level_missing`. Each part is
a value with its own passages, and results saved before 0.24.0 keep precision as one value as reported.

From 0.24.0, a study characteristic, group description or size, planned variable or result value with no value has a
state instead: `not_measured` when the study did not measure it, `measured_not_reported` when it was measured but the
report does not give it, or `unclear`, each with its basis and any passages that show it. The export gives the state,
basis and `paragraph_ids` in place of `value`, and a study that reports no precision gives the precision a state. Null
means the field does not apply, such as a standard deviation for a binary outcome. Fields saved before 0.24.0 are null
whenever no value was recorded, whatever the reason. A standard deviation the study gives only as a group's
standard error or confidence interval is calculated from it and the group size, and Canary re-runs that calculation like
any other. Where that protocol version defines a unit, Canary compares the
result's unit with it, treating equivalent units such as N/mm² and MPa as the same, and lists a
different or missing unit with the study table. For the time point and effect measure, each
result states whether the study's matches the protocol, differs or is not reported, and explains
a difference; results that differ are listed with the study table. A result that cites an
earlier protocol version is listed as citing a superseded version; the definitions it used stay
readable. The export includes
`protocol_outcomes`, the outcome definitions of every recorded protocol version.

Each outcome value is marked reported or calculated. A calculated value keeps every published
input with its unit and passages, the formula over the input names and each assumption. Canary
re-runs formulas written with `+ - * / **` and `sqrt`, `log`, `log10`, `exp` or `abs`, and checks
the result at the precision of the recorded value, so 1e-3 must lie within 0.0005 of the result.
A value it cannot reproduce is listed with the study table. Any other calculation, or a recorded
value that is not a plain number, keeps its inputs and formula and is shown as pending
verification.

Every study has a result for every outcome in the latest protocol version. Its status is
reported, not measured, measured but not reported, or unclear, with the basis and passages.
Not measured and measured but not reported need a passage. A result given in words keeps the
study's wording. A planned outcome without a result in a study is listed with the study table.

Each study and study result lists the copy of every report it cites, by the SHA-256 of the saved
text and of the original file. Each outcome value names only the copies its own passages and
calculation inputs come from.

Canary records an edition of the study table after the research round and after each correction
round that changes it. An edition holds every recorded detail of each result: values with their
origin and calculation, unit, time point, effect measure, availability, wording, and the passages
and report copies behind each value. It also holds each study's citation, subject and count, its reports with
their match status and report copies, characteristics, groups, planned variables and shared
subjects, the edition number, SHA-256
and time, and the latest wording and results of each claim written while it was current; a claim
removed meanwhile is kept, marked withdrawn, and is not counted as using a result. The
export names the edition behind the current synthesis. Each later edition lists
the results that were added, removed or changed, the study details that changed, the claims and
summary paragraphs that used them in that edition or the one before, and the claims that still
use them and were not revised afterwards. Those claims
are also listed in the mechanical audit. A change to cited passages alone opens an edition but
does not flag claims. Earlier editions stay readable in
`study_table_editions`.

Each synthesis records how study results became one finding. It names the planned outcome, the
comparison, the study results it draws on, whether they were combined or kept separate and why,
and the syntheses a group was kept apart from, such as a six-week result kept apart from a
six-month one. It also records the time points, effect measure, how missing values were treated,
the method and how results are displayed, and the claims that state the finding. A synthesis in
words explains the direction of the findings, their size where results report it, important
differences between studies and how design or bias affects interpretation. SWiM, used to summarise
quantitative intervention effects without meta-analysis, also names its technique, how results
were prioritised and its limitations. The research model makes the grouping decision; the export
names each contributing study once. The methods appendix names this among the research session's
jobs, and its **Syntheses** section says, for each synthesis, who grouped it, the software and
version the research session recorded, whether Canary's own recomputation matched, the SHA-256 of
Canary's pooling code recorded when the run was compiled, and each imported analysis kept as
recorded. Canary checks that the results exist and report the synthesis
outcome, that a combined synthesis uses each study once, that named syntheses and claims exist,
that every grouping gives a reason and that a synthesis in words carries each part of its
explanation. A SWiM summary of effect estimates needs at least one result that reports one; vote
counting and combined p-values do not. A statistical synthesis records the rationale for its model,
the software and version, the code run, one estimate and standard error per contributing result,
each analysis with its estimate, 95% interval, Q, I² and τ², the direction of the combined effect,
and any subgroup, meta-regression or sensitivity analyses with their results. Each input and analysis figure is exact
decimal text, so `0.10` stays `0.10` and is checked to two decimal places; syntheses saved before 0.24.0 keep plain
numbers. A figure written any other way, such as `1e-3` or `+0.4`, is flagged as `figure_not_decimal`, and an analysis
using it, as an input or as one of its own figures, is never marked reproduced: its status is `not_decimal`. Canary reruns
inverse-variance fixed-effect and DerSimonian–Laird random-effects analyses from those inputs,
using each study once, and flags a reported figure it cannot reproduce. Further reports of a study
with the same values are left out and named; reports of one study with different values stop the
rerun. Fixed-effect analyses must report Q and I², random-effects analyses also τ². The export
carries Canary's result as `reproduction`.

Each result also records what its estimate compares (`estimate_basis`): independent groups compared without
adjustment, the same participants (paired, crossover or repeated measures), an adjusted estimate, another comparison, or
not reported. When the synthesis pools a mean difference (or difference in means) or a standardised mean difference,
Canary also computes each input whose result compares independent groups from that result's two groups, wherever both record a numeric mean, a positive standard deviation and
a size of at least two: the mean difference with the standard error √(SD₁²/n₁ + SD₂²/n₂); Cohen's d, the difference over
the pooled standard deviation; or Hedges' g, d corrected by 1 − 3/(4(n₁ + n₂) − 9), each with the standard error
√((n₁ + n₂)/(n₁n₂) + effect²/(2(n₁ + n₂))). A synthesis naming Cohen's d or Hedges' g is checked against that one; a
standardised mean difference that names neither stands if it matches either. An input whose estimate, taken either way round, or whose standard error differs
from that is flagged as `statistics_input_differs_from_groups`, with the value recorded and the value computed.

An analysis run outside Canary is imported for a synthesis with `POST /api/runs/{key}/analyses`
or `canary analyses RUN_KEY --import FILE`. The file is JSON naming the synthesis, outcome, unit,
time point, effect measure, software and version, one estimate and standard error per study result,
and each analysis with its estimate, 95% interval, Q, I² and τ². Canary keeps the file unchanged
under its SHA-256 with the study table edition current at import, and reports three checks each
time the run is read, so an import into a finished run is checked without rewriting its saved
answer. Inputs match when each study is used once and each result's study, outcome, unit, time
point, effect measure and estimate agree with the latest study table edition. The study table's
precision may be a standard deviation, interval or other form, so standard errors are
listed as unverified beside it, with the precision in words and the input check reads unverified rather than matched. Imports
are kept when a finished run is compacted, and compacted runs accept new imports. Each read checks
that the stored file still has its SHA-256 and runs the checks on that file; a missing or changed
file, or an import whose study table edition the run does not have, is flagged. Reported figures
are compared at the precision they were given, so 1.6 matches 1.614. Reproduced means Canary's own rerun of the inputs
gives the reported figures. An analysis Canary does not rerun is flagged with the reason: an
input without a finite estimate and positive standard error, one study given different values, or a
model other than inverse-variance fixed effect or DerSimonian–Laird random effects. A missing Q, I²
or τ² is flagged too. Stale names each input result that a later study table edition changed.
Imports are listed in `analysis_imports`, under the synthesis in the dashboard, and by
`GET /api/runs/{key}/analyses`. The full bundle ZIP carries `analysis-imports.json` and each
stored file under `analysis-imports/`, including imports made after the run finished or was
compacted. Syntheses are kept in each study table edition.
A synthesis left unchanged after a result it uses changed is flagged with the result and fields
that changed. Open **Syntheses** in the dashboard, run `canary syntheses RUN_KEY` or call
`GET /api/runs/{key}/syntheses`.
