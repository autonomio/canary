# HTTP and agent interfaces

The live contract is `GET /openapi.json`, also printed by `canary api`. It describes
submission, compilation, polling, control, findings, exact source context, bundle
downloads/exports, authentication, inputs, retained actions and usage. The service
and every client use the same routes; no SDK or filesystem access is needed.

```sh
canary runs serve
canary connect
canary api > canary-openapi.json
curl -s http://127.0.0.1:8789/api/runs \
  -H 'Content-Type: application/json' \
  -d '{"spec":{"question":"How do capsid amino acid changes affect folding and yield?"}}'
curl -s http://127.0.0.1:8789/api/runs/RUN_KEY
curl -s http://127.0.0.1:8789/api/runs/RUN_KEY/bundle
```

Submission returns HTTP 201 and a run key. Poll that key while it is active; inspect
its returned controls before cancellation. Terminal execution does not certify that
the question was answered, coverage was complete, or every claim passed its audit.
A `needs_clarification` run carries the researcher's `clarification` question instead
of findings; a `failed` run carries its recorded `failure` reason.
The bundle includes original/resolved settings and limitations. See
[run lifecycle](RUN_LIFECYCLE.md) and [bundle storage/ontology](RESEARCH_BUNDLE.md).

`GET /api/runs/{key}`, `canary runs show RUN_KEY` and MCP's `canary_run` expose
`native_response_progress`. Its `phase` is `research`, `audit` or `correction`.
`observed_at` is the UTC time of the latest evidence. An `advanced` observation
records native output from the matching turn. A `closed` observation records a
native stream disconnection or a terminal turn event. Output from a retry can
establish a new advancement. `unknown` means Canary has no evidence to distinguish
advancement from a stall. Token-count events, shared usage and silence leave the
observation unchanged. The field is null when no response is tracked. The
dashboard shows the same observation alongside the run status.

A question declaration can also supply `spec.study_brief`, a text field for the study's
design, comparators, outcomes and known references. Canary preserves it with the
original declaration and uses it as research context for the submitted question.
Its eligibility and exclusion criteria bind the run: the question plan takes them
over, no publication of a type the brief excludes is admitted as core or
supporting, and the audit checks the plan and every included publication against
them. An included publication of an excluded type, such as a systematic review
when the brief excludes reviews, is a material finding with issue type
`excluded_study_type` on each claim that relies on it. Research and audit follow one precedence: the brief's
exclusions win over the question, and in any other difference the question wins and the difference is recorded.
The dashboard, `canary run` and MCP submit the same field.

For public literature runs, use `canary ask "Your question" --citation-graph`
or set `retrieval.selection: citation_graph` in the declaration. The service
ranks up to three additional candidates from the run's OpenAlex reference links
and shared keyword searches. Acquisition requires a recorded decision for each
lead. The dashboard and `research.coverage.citation_leads` show the citation
paths and pending decisions. Supply `--study-brief` on `canary ask` to add context.

To screen every retrieved, deduplicated record, use `canary ask "Your question" --screen-all`
or set `retrieval.selection: screen_all`, for public searches or a local text library. The
paper target then does not end screening. The research session lists the records still
without a decision with `POST /api/runs/{key}/tools/unscreened` (`{"limit":50}`), which
also counts screened and deferred records, and `finalize` refuses while records remain
unless `selection.json` records that access, time or budget ended the work. A research session
that ends without finalize faces the same check: the run is marked partial and `run.json`
records `screen_all_incomplete` with the number of records left unscreened. A session
stopped when model usage ran out resumes from its saved decisions, so screening continues
from the first record without one. Coverage-guided and citation-guided selection remain
the default and the alternative. Screening every record takes longer.

Use `POST /api/sources/openalex/search` with `{"query":"lake water quality","limit":15}`
for one page of candidate metadata without starting research. It honors the service's
recorded OpenAlex hold and returns the match count, upstream status and any retry
deadline. The toolbar, `canary sources search`, and MCP use the same route.

## Additional public sources

Set `retrieval.additional_sources` to any combination of `clinicaltrials`, `epo`,
`legaldatahunter` and `osf` in the existing `spec` declaration. Omission preserves OpenAlex-only
behavior. CLI `--add-source` flags and dashboard checkboxes submit this same field;
MCP receives it through the shared OpenAPI declaration. Source status and limitations
are exposed as `research.coverage.additional_sources` (`AdditionalSourceStatus`).
References retain provider-specific source kinds and metadata. These documents do
not count as full publications. See [scope, credentials and receiving semantics](OPTIONAL_SOURCES.md).

## Local text input

Set `retrieval.corpus: local_text` and `retrieval.local_text.directory` in the same
submission. Optional `retrieval.local_text.metadata` binds JSONL bibliographic
records. The service requires an explicit `CANARY_LOCAL_TEXT_ROOTS` allowlist.
See [local input, provenance and retrieval limits](LOCAL_TEXT.md). The live
OpenAPI declaration and MCP submission schema publish these fields.

## Review decisions

To see why a paper was excluded, open **Research bundle → Review decisions**.
Each entry gives the reason and cites the evidence. It shows who proposed,
made or checked the decision and whether a person or software did the work.
Reviewers supply their own names and roles.

Each new decision or correction creates an edition. Choose an earlier edition
to see what the record said at the time. You can download any edition as JSON.

| Action | Command |
| --- | --- |
| Read the latest edition | `canary decisions RUN_KEY` |
| Read an earlier edition | `canary decisions RUN_KEY --edition ENTRY_ID` |
| Submit a decision or correction | `canary decisions RUN_KEY --submit FILE` |

The dashboard accepts the same JSON file, or a file holding only the
`decision` object. For such a file it adds a new `request_id` and the
latest edition’s `last_entry`. In this example, a review requires
a measure of tensile strength. Report 17 measures stiffness alone, so the
reviewer excludes it.

```json
{
  "request_id": "screen-report-17",
  "expected_last_entry": "initial",
  "replaces": null,
  "decision": {
    "subject": "Report 17",
    "judgement": "exclude",
    "status": "accepted",
    "reason": "The review requires tensile strength. This paper reports stiffness alone.",
    "evidence": ["Report 17, Methods, paragraph 2"],
    "proposed_by": null,
    "decided_by": {"kind": "person", "name": "A. Lee", "role": "screener", "identity": "self_declared"},
    "checked_by": null
  }
}
```

Canary returns the new entry’s ID in `last_entry`. Pass that value to
`--edition` to reopen the edition. If you lose the response, send the same
request again to recover the ID.

For each new request, choose a new `request_id` and copy the latest edition’s
`last_entry` into `expected_last_entry`. To correct an earlier decision, put
that decision’s ID in `replaces`. The original stays on record. If Canary
returns HTTP 409, read the latest edition and check your request against it.

Two reviewers can record independent decisions about the same paper. Give
both decisions the same `subject_id` and leave `replaces` null. The dashboard
shows both as current. To correct a decision, put its entry ID in `replaces`.

If a new decision has neither a subject ID nor a decision to replace, Canary
uses its entry ID as its subject ID. Two such decisions called “Report A”
therefore have different IDs. The dashboard flags the shared name and keeps
the decisions separate.

Uploading the same decision-only file again after the dashboard refreshes
creates a new request. To retry an upload after losing the response, use
the original full request, including its request ID and expected edition.

Use the same subject for a correction. To fix a spelling error or change a
display name, include `subject_id` inside `decision`. Copy the subject ID shown
in the dashboard. For older entries that omit this field, follow `replaces`
back to the first decision and use its entry ID. For a new decision, you can
use the permanent ID of the report or study.

A decision request can contain up to 65,536 bytes of JSON. A larger request
returns HTTP 413. Reading decisions from a bundle with no versioned manifest
returns HTTP 400. HTTP 404 means the bundle or edition could not be found.
HTTP 411 means the request needs a Content-Length header. HTTP 500 means
Canary could not read or save the review history.

When you review an imported bundle, Canary keeps your decisions in its own
data directory under the bundle’s permanent ID. If you move the original
and import it again, its decisions follow that ID. Canary reads the bundle’s
own decisions when you import it with `POST /api/runs/import`, or on first
use if the service holds no decisions for that ID yet. Reads, new decisions
and downloads then use the service’s copy alone. To bring in decisions that
were added to the bundle folder later, import the folder again. If the
folder’s history continues the saved one, Canary adds the new entries. If
the two disagree, the import returns HTTP 409. Both histories remain intact,
and the run keeps reading the service’s copy. An import also returns HTTP 409
when the saved decisions are tied to a different `resolvent.json`, even if the
folder holds no decisions of its own. A folder imported for the first time
then stays unregistered. The download includes the saved decisions and the
original research.

Save an edition’s last entry ID separately if you need to check that the
edition is still present after restoring a backup.

Both HTTP actions use `/api/runs/{key}/review-decisions`. GET reads the latest
edition, or an earlier one if you pass `last_entry`. POST accepts the JSON
shown above. The corresponding MCP tools are `canary_review_edition` and
`canary_record_review_decision`. For the original research and audit rounds,
use `GET /api/runs/{key}/revisions/{round}/{kind}`.

## Value corrections and contribution editions

In the dashboard, choose **Correct** beside a field of a study or a study result, including a field with no value, or
**Correct what the studies share**, **Correct analysis population**, **Correct shared count**, **Correct this study's
size** or **Correct other study's size** beside a shared outcome.
Give the new value in the field's shape, cite the passages, give the reason, and answer
for each claim and summary entry that uses the record: revised with its new text, unchanged or, for a claim, withdrawn.
The form cannot be saved while one is unanswered. Canary saves your decision and the new edition together, and the page
shows the edition's number and the corrected value; a correction Canary refuses shows its reason and keeps what you
entered. If another decision changes the field while the form is open, saving shows the newer edition's value and keeps
what you entered for you to check. Cancel stops a correction that is still being checked; one already sent is recorded.
Other correction forms stay open, with their entries, when one is saved. Rebuild the envelopes to see how the correction affects the proposed grade.

`GET /api/runs/{key}/value-correction?subject=value:result:SR1/outcome_result/estimate` says what correcting one field
needs, read from the latest contribution edition: `kind` (`value`, `count`, `registration`, `label`, `shares`,
`population` or `precision_kind`), `schema`, the shape the new value takes, `current`, its value as sent in the shape a
correction gives, `edition`, `claims` and `summary`, each with its current text, which the correction
must answer for, `paired`, the study whose matching copy it also corrects, and `passages`, those the run holds from the
record's reports. Every correction cites at least one passage the run holds. It returns 400 with code `field_not_correctable` when Canary cannot correct the field or the latest
edition does not send it. The MCP tool is `canary_value_correction_form`; from the CLI,
`canary decisions KEY --field SUBJECT`.

For example, `value:study:S1/shared_with/0/outcomes/0/analysis_population` identifies the population
behind the first set of shared counts. Use `intention_to_treat`, `per_protocol`, `as_treated`, `other`,
`not_reported` or `not_applicable`. To correct what the two studies share, use
`value:study:S1/shared_with/0/shares` with `participants`, `specimens`, `experiments` or `datasets`.
Both decisions must cite a passage the run holds. Protocol 1.4 calls shared datasets `data` and
has no separate category for specimens or experiments.

When both studies record the same overlap, one correction updates both copies in the same edition.
Canary matches the studies, what they share, the outcome, population and counts, reversing the study sizes.
A population marked `not_reported` cannot establish a match, so its counts are corrected separately.
For a change to what the studies share, it matches the two links directly. Answer for the claims of both
studies and the summary entries that cite them. The edition lists each changed field under the same decision.

A value correction is a review decision that corrects one field the contribution sends: a study result's value,
precision or group figure, or a study's characteristic, group, planned variable, subject count, registration or shared
count. Filling in a value the study did not report, or changing a field's state, is a correction too. Its subject names
the field by its path in the sent record, such as `value:result:SR1/outcome_result/estimate` or
`value:study:S1/shared_with/0/outcomes/0/shared`, and its `correction` gives the new value in the shape the research
session records, with the passages that show it:

```json
{"subject": "Effect estimate of SR1", "subject_id": "value:result:SR1/outcome_result/estimate",
 "judgement": "Corrected", "status": "accepted", "reason": "Table 2 gives 4.3.", "evidence": ["W1-p0012"],
 "proposed_by": null, "decided_by": {"kind": "person", "name": "A. Reviewer", "role": "review author",
 "identity": "self_declared"}, "checked_by": null,
 "correction": {"value": {"text": "4.3", "passage_ids": ["W1-p0012"]},
                "claims": [{"claim_id": "C1", "outcome": "revised", "text": "Breaking force rose by 4.3 N."}],
                "summary": [{"index": 1, "outcome": "revised", "text": "Breaking force rose by about 4 N."}]}}
```

`claims` answers for every claim that uses the corrected study result or, for a study record, any of that study's
results: `revised` with its corrected text, `unchanged`, or `withdrawn`. `summary` answers the same way for each
executive summary entry, numbered from 1, that cites one of those claims: `revised` with its corrected text, or
`unchanged`; it can be left out when no entry cites them. The corrected value takes the shape the extraction gives that
field, and is stored as the research session records it (`text` and `passage_ids`; a value in the exported shape, with
`value` and `paragraph_ids`, is converted). Canary refuses a correction that leaves a claim or entry out, does not have
the field's shape, cites a passage the run does not hold (a calculation input's included, and each passage the
decision's `evidence` names), leaves a result field without
a passage from its own reports, fails a check the sent value passed (such as a calculation that does not reproduce), or
withdraws a claim that evidence, the executive summary or anything else still sent points at. A person
decides a correction. To change a sent correction, record a new one to the same field that replaces it; rejecting a
sent correction is refused. A proposal can replace a sent correction: it is recorded, the sent correction stays in the
edition, and the next edition is made once a person accepts or modifies it. Rejecting the proposal leaves the sent
correction in place.

A contribution edition is the complete contribution with the decided corrections applied. Edition 1 is the sealed
export, byte for byte. When recorded decisions change what is sent, Canary builds the next edition from the one before
it in the same step, runs the sealed export's final checks on it, and stores it; if the checks fail, the decisions are
refused with code `edition_refused` and nothing is recorded. A retained bundle's findings view, `canary_view.answer`,
takes the corrected studies, study results, claim text and executive summary too. A run saved before Canary recorded a verification has no
final checks, in its sealed export or its editions; a run recording a verification Canary cannot check is refused
corrections the same way. The size limit is applied when an edition is served,
described below. Decisions recorded as one batch make one
edition, and importing the bundle again brings the editions built since with their decisions. Each later edition carries `method_metadata.contribution_edition`: its number, the SHA-256 of the edition before
it, the last review entry it was built from, which fixes the whole decision history before it, and every correction
since edition 1 with its field, old and new value, claim and summary outcomes, reason and who decided. The final checks
run with the audited claim text, summary text and study records in place. Neither the audit nor the verification receipt
covers what a correction changed, and the edition says so: `contribution_edition.not_audited` lists the revised claims,
the revised summary entries and the claims whose text is audited but whose study values were corrected, with a note that
is also added to `result.limitations`; and each claim a correction touches is marked `corrected_after_audit` in its
`claim_metadata`, with `audited: false`, the decision that last revised it (or, if none did, the first that touched it)
and a note saying what the audit does not cover. The findings show corrections in the order they were decided, and
flag a synthesis that pools a corrected study result as `synthesis_uses_corrected_value`. Revised summary entries also
replace `result.summary`.

`GET /api/runs/{key}/contribution-editions` lists the editions; `GET /api/runs/{key}/contribution-editions/{number}`
returns the bytes identified by the listed `sha256`. An edition above the file size Resolvent accepts is stored, listed with its `bytes`
and `within_limit: false`, and refused whole with the export's `contribution_too_large` response. The MCP tools are `canary_contribution_editions` and `canary_contribution_edition`,
and `canary bundle KEY --editions` and `canary bundle KEY --edition N` do the same from the command line. The export at
`/api/runs/{key}/exports/resolvent` serves edition 1.

The edition list omits any correction that contains a local path or account name. When this happens,
`corrections_withheld` gives the number omitted from that edition. The local review history keeps
the full corrections. Canary refuses the download of an edition that contains private details.

Older compact runs saved the workspace path in `method_metadata.canary_record.bundle`. Canary omits
that field from download copies. For these copies, `sha256`, `previous_sha256` and `bytes` describe
the downloads. The list also gives `sealed_sha256` for the original stored edition. The envelope set
and the findings view still identify the stored edition. New runs omit the path before sealing.

## Claim envelopes

The dashboard and API show which contribution IDs each envelope would use under protocol 1.4.
`built.export.claims` maps each Canary claim to its contribution ID and provenance. Evidence items
share their group's ID. After grouping, the evidence must match the evidence on that claim.
Each assessment that names a study must refer to one in the claim's design. A paper maps to all the passages cited from it, including in study reports.
If a reference has no counterpart, `built.export.error` names each missing reference. The preview still
shows the IDs it could match and the grades. Any missing reference prevents a 1.4 contribution from being prepared.
For claims with a study design, `worth` shows how much independent evidence remains after overlap.
It gives each pair’s counts and the exact threshold decision. A claim with low uncertainty goes to medium
if its studies are unknown or worth less than 1.8. The dashboard shows the grade proposed for 1.4
beside the claim. If a shared outcome has no unambiguous follow-up time, Resolvent counts the two studies as fully overlapping.
The original IDs remain in the stored envelopes. A run sealed before the switch to protocol 1.4 still downloads
under protocol 1.0; a run sealed after it sends the mapped envelopes in its edition bytes, as
[Envelopes in the edition](#envelopes-in-the-edition) describes.

Canary uses the [same calculation as Resolvent](https://github.com/autonomio/resolvent/blob/b763776/scripts/worth.py).
The copy in `study_worth.py` comes from `b763776` (#111, core 1.22.0), and `worth.py` is unchanged at the pinned receiver, `d7b5c1f` (#116, core 1.25.0): two time points match when
their values and units are equal and their starts are the same or either start is unstated, so a claim's own time point
matches the shared counts the study results record. Two named starts are the same when their names are equal ignoring
case or one ends with the other as whole words, as "discharge" and "emergency-department discharge". The 1.6 definitions in `resolvent_envelope_1_6.json` come from
the pinned receiver's [schema](https://github.com/autonomio/resolvent/blob/d7b5c1f/docs/schemas/submission.schema.json).
Their license is in `src/canary/RESOLVENT-LICENSE.txt`.

Every value the test suite builds through the exporter, the edition builder and the compact encoder, whatever its
shape, is checked by [Resolvent's own validator](https://github.com/autonomio/resolvent/blob/d7b5c1f/scripts/model.py#L375) at the pinned
receiver, `sealed_envelopes.RESOLVENT_REVISION`: its submission schema, then `validate_submission`, the checks Resolvent
runs on a contribution before admitting it. Each edition is checked alone; the chain of editions is not
([TD-002](TechnicalDebt.md)). A test marked `resolvent_refuses` builds refused contributions on purpose and is left
out. CI checks out autonomio/resolvent at that revision, and a contribution it refuses, or one that cannot be written
as JSON, fails the run, naming the test that built it. Locally, set `CANARY_RESOLVENT_CHECKOUT` to a
checkout at the pinned revision; without one the replay is skipped. `scripts/check_resolvent_contribution.py` checks
contribution files, read from the caller's directory, or a finished run's export through the API with `--run`, its
parts joined; each file gets its own verdict, and one that cannot be read or parsed is refused. Resolvent's core is not
an installable package, so Canary cannot call the validator at export time. The pin moves together with each protocol
release, and the CI checkout follows it.

A claim envelope is the record Resolvent's contribution protocol 1.6, as 1.4 and 1.5 before it, keeps for one claim: the scope it asserts and the
scope its studies observed, its outcome, its assertion (relation, value and uncertainty), the studies behind it, its
provenance and the assessments decided for them. `GET /api/runs/{key}/claim-envelopes` lists every claim of a finished
run with its envelope, or `envelope: null` and the `reason` it has none. The envelopes are built from the latest
contribution edition, named in `edition` by its number and SHA-256, so a corrected value or a revised claim is the one
enveloped and a withdrawn claim has no envelope. The study records the envelopes name are in `studies`; a study
record that does not meet the 1.6 schema, or cannot be built from what the study records, is listed in
`studies_not_sent` with its errors, and no envelope names it: a
claim citing it lists `study_record_not_sent` and sends no assessment of it. The MCP tool is
`canary_claim_envelopes`, and `canary bundle KEY --envelopes` prints the same response. A run that has not finished
returns 409 `envelopes_unavailable`.

Reading envelopes serves the set stored with the newest edition that has one; a read never builds envelopes or makes an
edition. A run sealed under protocol 1.4 serves the set built when it was sealed until an edition is stored. A finished
run with no stored set returns 409 `envelopes_not_built`; when its latest edition was sent under 1.4 without envelopes,
the error names why and `sent` gives that edition's record. The builder's fingerprint is the
SHA-256 of every file in the installed Canary package, since the builder reaches most of the package through its
imports. `built` names the fingerprint of the code that last built or checked the set and of the current code,
`older_builder` when they differ, the decisions recorded since the set was built, and the latest edition, which is
later than `edition` when a correction made an edition after the set. A new fingerprint means the envelopes may be out
of date, not that they changed, and the dashboard says so: "Envelopes may be out of date: built by older code", with a
Rebuild button. `POST
/api/runs/{key}/claim-envelopes/rebuild` with the body `{}`, `canary bundle KEY --rebuild-envelopes` and the MCP tool
`canary_rebuild_claim_envelopes` build them. An edition changes only when what it sends changes: envelopes that differ from the
stored set go to a new contribution edition sending the same contribution, recorded as software with Canary's version
and the fingerprint and the reasons (`envelope builder changed` when the code changed); envelopes equal to the stored
set make no edition and record a check of the edition number, the fingerprint, Canary's version and the time, which
clears `older_builder`. Under protocol 1.4 the edition's bytes are what is sent, so a rebuild that leaves them unchanged
also makes no edition, whatever changed in the set: a decision whose reason alone was reworded, or a new builder that
sends the same envelopes. The check records the last decision it covers in `built.checked_through`, and
`built.decisions_since` lists only later ones. `built.set_builder_sha256` names the code that built the stored set; when it differs from
`builder_sha256`, the dashboard says the edition sends the same envelopes and that the set's issues, anchors and
passages are as that code found them. When the builder fails at a correction, any difference outside the claims,
study results, studies and syntheses leaves every claim without an envelope, and rows sharing an ID are compared
together. Each claim's `decision` is read from the review history, with its
current `reason`, who decided and when; the stored set keeps the wording as of its edition, and when it names other
entries than the history now does the claim also gives them as `stored_decision`. `decision_text` says so and names
the edition the stored set belongs to, and the dashboard shows the decision under **Person's decision** with that
note. The response adds `rebuild`, whose `outcome` is `new_edition`,
`stored` or `unchanged`, with its `reasons`. A stored or imported envelope set is refused unless it names the edition it is filed under and its builder, and
an import keeps the other side's rebuild checks. When a set is stored or imported, it is also refused unless the
edition records in `claim_envelopes.relations` exactly the relations the set lists, each for a claim that sends
`comparative`. The contribution editions list gives each edition's envelope set
SHA-256 only after the same check; a set that fails it is listed with `envelopes_sha256` null and the reason in
`envelopes_refused`, and the other editions are listed as usual. An import is refused when any of its decisions has no
subject or status. Rebuilding, and recording a decision that makes an edition, return 409
`install_mismatch` while Canary's installed version differs from its source's `pyproject.toml`. The decisions that can
change an envelope are those recording an envelope part, a risk-of-bias, missing-results or certainty assessment, or a
value correction. A proposed assessment changes the envelope's note on it, so it counts; an envelope or correction
proposal, and the rejection of one, change none.

For durations, the builder separates outcome differences, changes, confidence intervals and limits, and group
means or medians from treatment and follow-up periods. Age, dose and sample-size statistics stay in scope.
A bare mean needs a matching pair of group values. When the result omits its unit, an explicit comparison
such as “a mean of 14 versus 11 hours” can still identify the pair. Equal means require two matching groups.
Treatment and baseline durations keep their own positions even when the outcome repeats the numbers.
The builder checks a bare median against both group values and the unit. If group values are absent for
a median measure, both numbers must appear in a comparison row or a labelled median column.

Each displaced statistic is listed as `effect_in_scope` with its numbers and unit. The assertion uses the
result's checked estimate, precision and groups. The continuous group field `mean` cannot represent a median.
When only the group medians are stated and the difference is absent, the estimate stays unreported.
A scope number cannot supply a missing estimate or resolve conflicting results.

The research model records each claim's asserted scope and assertion with the claim, from protocol 0.25.0 on; runs
before that send them as unknown. From 0.30.0 the asserted scope also records each dose, duration, age and sample size
the statement writes, as a value or range with its unit and its words in the statement, and the outcome time point it
writes, typed, with its start. When linked results give different counts for the same observed subject, unit and analysis
population, the scope gives an unknown count and lists `no_single_observed_sample_size`. Each count stays with its
study result. The builder sends asserted quantities first, each with origin `claim_field`, and reads the
statement's text only for a claim that records none; a quantity the text reader finds that no recorded one holds is
listed as `text_disagrees_with_field`. A recorded quantity that reaches beyond what the linked results observed, such
as a wider age range or a longer duration, is listed as `scope_strengthened`, and one no result observes as
`asserted_quantity_not_observed`; both are sent as the claim records them. Each number of an asserted quantity, read
from the claim's words or recorded by the claim, is sent only where a passage cited by the claim's study results, or by
their studies' population, setting or groups, writes it in the quantity's unit or one it converts to, as 14 days or aged
14 days writes 2 weeks, 0.9% or 0.9 per cent saline writes 0.9 % and 25/75 mg writes 25 mg and 75 mg, 500 mcg/kg writes
0.5 mg/kg, each with the quantity's rate per weight or volume and its period: 5 mg/mL never writes 5 mg/kg/day or 5 mg;
5 mg/kg/day is written by 5 mg/kg daily, once daily, once a day or per day, never by twice daily; a quantity that gives
no period, as 5 mg/kg or 900 mg, is written with any; a rate may be written as /kg, per kg, CAF/kg or kg⁻¹ (·kg−1,
.kg–1), a frequency after route words such as orally, or as qd, bid, tid, qid or every 12 hours, per dose restates the
dose, a word naming no unit ends the rate, as in 2 weeks per protocol or 2 weeks/cycle, and litres and m2 are read, as
in mg/L and mg/m2; a period may be written after the unit, in brackets or before the number in its clause, as in a daily
dose of 5 mg, and a passage that writes none does not count against one; and a claim that writes 6 mg/kg holds a
quantity read as 6 mg to that rate; a number counts after ± its spread or a bracketed one, as in 216 (105–434) days,
after its unit, as in week 10, and in words, as in one month or two doses; a sample size counts wherever the whole
number is written without a unit or a count of something other than people in the words joined to it, as in n = 279,
27/35, 185 of the 385 infants or 52 trial participants, never in 52 full publications or for the 8 in "8 trials,
1760 infants"; one counted in trials counts only where the passage writes that many trials. Otherwise it is sent as
`unreported` and listed as `quantity_not_in_source` with the quantity's kind, subject, number and unit, so it anchors
nothing, or as `quantity_sources_unreadable` with the same fields when no passage the claim cites has text; a passage
only another claim cites never counts, nor does a result's text field. A quantity every standing decision on the claim
records alike is sent as recorded, even where the decisions differ on another field, and still listed, with `sent` as
`as_recorded`; one a decision leaves out stays the research model's. A quantity matches one observed by kind, unit and
value; how its subject is worded does not decide. A sample size the statement writes as a group's total in the group
comparison matches only that group's recorded total, by role, or the results' whole total, so it cannot pass on the
other arm's; a group that records no role takes the one its description gives, as in the group comparison. A time point
no linked result records as its typed time point is listed as `time_point_not_in_result`; a start named as another, such
as discharge, matches a result counted from a start of the same name, ignoring case, or from one whose name ends with it
as whole words, as emergency-department discharge, the rule of Resolvent's worth; "hospital discharge" does not match
"emergency-department discharge". Otherwise the claim's recorded time point is the outcome's `time_point`, with origin
`claim_field` and its value's span in the statement, in place of one taken from the results, which can differ across the
studies of a synthesis; the scope's `time` stays the claim's words. A duration the statement writes that a linked result
records as its time point, as "during the first 4 hours" for a result timed "First 4 hours from initiation of oral
rehydration", is also an asserted duration with its span and origin `text_checked`, unless an asserted quantity or the
outcome's typed time point already holds its words; durations may be written in hours, and a window may put its unit
first, as in "postoperative days 0–2". A malformed quantity or time point, or one whose words the statement does not
write, is listed as `asserted_quantity_malformed` or `asserted_time_point_malformed` and left out. Each number an
envelope sends is exact decimal text: a value read from a source keeps the text it was recorded with, a calculated value
drops trailing zeros its arithmetic left, as in 3 for 3.0000000000, and a value recorded as a JSON number is the
shortest decimal that reads back as it, with no exponent. A person's `envelope:CLAIM` decision may leave the quantities
and time point out, and the model's stand. A person records or corrects them with a review decision whose subject ID is
`envelope:CLAIM` and which carries an `envelope` object holding `asserted_scope`, `assertion` or both. A decision stands
until an accepted or modified entry replaces it, directly or through proposals to replace it, or a rejection replaces it
directly; rejecting a proposal leaves the decision it would have replaced standing. Each standing decision replaces the
part it records, and `recorded_by` says which each came from. Standing decisions that record different values for one
part are listed as `envelope_decisions_disagree`: the asserted scope's differing fields are sent as `unknown` naming
each entry's value, and so are the assertion's: the fields people agree on are kept, and a differing relation, value
type, direction or presence is sent as `unknown` naming each entry's value. A differing value type sends the value as
`unknown`, never one inferred from a study result. The issue's `fields` names every differing field with that note,
including a direction or presence the value has no place for, as a quantitative value does not. `recorded_by` says
`people disagree`. Claims that share one ID carry `claim_occurrence`; a decision on that ID cannot say which it means,
so it is not applied and each such claim lists `claim_id_ambiguous`. A study result or study ID recorded more than once
names no one record, so it is never resolved to one: the claim lists `ambiguous_study_result` or `ambiguous_study`, a
shared study's population is unknown, and the study is not named.

The relation and value type come from that record. A causal relation the model recorded for a comparison, a
group-comparison value or a scope naming a comparator, is sent only when the comparison is randomised, whatever its
result: every study the claim names is `randomised`, or a review that is `randomised_trials_only`, and every study
result it rests on has `compares_randomised_arms` `yes`. Otherwise it is sent as `comparative`; the claim lists
`relation_not_randomised` with the `recorded` and `sent` relation and the `studies` and `results` that are not
randomised, and the edition keeps the recorded one in `method_metadata.claim_envelopes.relations` by contribution claim
ID. The claim names every study of the syntheses it belongs to and of the results it cites, and a cited result Canary
cannot find counts as unclear. A study's allocation is read from `characteristics.allocation`, whose passages are
checked like any characteristic's; a malformed one (not an allocation value with a text basis and a list of passage IDs)
is exported without its value, read as `unclear` and listed as `malformed_allocation`. For a study recorded before
Canary asked for it, allocation is read from its design text, with Unicode hyphens and spaces read as plain ones. A
mention of the assignment is randomised, randomisation, RCT, randomly or at random assigned or allocated, random
assignment or allocation, or an allocation that was random. A mention does not count when a description of it follows
(not described, reported, stated, specified or documented), when a negation and at most one word precede it (not, no,
without, never, lack of), or when it names another study (a planned, future, prior or parent trial, or a pilot or
feasibility study for one). A doubt makes the text `unclear`, unless it is not a review and negates the assignment: one
after a mention of randomisation, allocation, assignment or the random sequence, or their details, procedure, method,
process, schedule, sequence or status (not established, unclear, unknown, unverified, unresolved, questionable,
disputed, predictable, conflicting, inconsistent), with any punctuation between, or one directly before a mention, as
unclear whether or not clearly randomised. A review (a systematic, narrative, literature, scoping, umbrella or Cochrane
review, a review of trials or studies, a meta-analysis, a synthesis of studies, or pooled or reviewed trials) is
`randomised_trials_only` when it says it is of randomised studies or RCTs and names no other design, negation or doubt,
and `unclear` otherwise. Any other study is `non_randomised` when it negates the assignment (non- or un-randomised,
nonrandom, not randomised, without formal randomisation, randomisation was not performed, randomisation: no); `unclear`
when it is quasi-, pseudo- or semi-randomised, allocates by alternation, date of birth, record number, day of the week
or admission date, carries a doubt, names an observational design (observational, case-control, cross-sectional,
before-after, historical control, interrupted time series), or compares groups formed after randomisation (adherent and
non-adherent participants, compliers, responders or completers, by treatment received, as treated); `randomised` when a
mention counts; and `unclear` otherwise. A result recorded before `compares_randomised_arms` was asked is judged by its
study alone. Each claim row's `design` lists the studies with their `allocation` and where it was read (`allocation`,
`design` or `no_study_record`), and the results with `compares_randomised_arms` (`not_recorded` before it was asked). A
relation a person
recorded is sent as recorded. The value type picks the value: the estimate for `quantitative`,
the effect measure and estimate for `distributional`, the reported range for `interval`, the result in words for
`qualitative`, and the claim's own record for `directional` and `boolean`. With no type recorded, an estimate gives
`quantitative` and a result in words `qualitative`. A synthesis that records no statistics, such as a narrative, SWiM
or imported one, never replaces the claim's own study results: one result gives the value as above, and several give an
unknown value listed as `several_results_synthesis_without_statistics`, unless the claim writes the outcome numbers of
one of its own results: its estimate, interval, group values, counts, spreads and sizes, or its value and reported
uncertainty fields, at more places in the statement than any other result's and at two places or more, so one number
that happens to equal a result's, such as "51 publications", "p < 0.05", a lone interval bound or an age, never picks
it, and a claim that writes only an estimate keeps its value unknown. A place counts once however many of a result's
numbers it writes, as 1.20 writes both 1.2 and 1.20, and a place that writes a dose, an age, a confidence level or a
p-value, as in "0.15–0.30 mg/kg", "a 0.15-mg dose", "mean age was 6.5 years", "ages 6–12", "95% CI" or "p < 0.05",
never counts. When the claim writes some
result's estimate on its own, outside a range, only such results compete, so an interval bound such as the 1.65 of
"1.22 (95% CI 0.88–1.65)" never outweighs the estimate written. No result is picked when people's decisions recorded the claim's assertion. That result then gives the value as a single result does, and the
claim lists `own_result_chosen` with the result used and the results it rests on. The same holds for several results and
no synthesis, otherwise listed as `several_results_without_synthesis`. Without that, the value stays unknown unless the synthesis is imported and reads its
published estimate from one study result: that result gives the value, its interval and level, as a single result does. A claim resting on a synthesis takes the pooled estimate of its
primary analysis only when Canary reproduced it; otherwise no number is sent and the claim lists
`pooled_estimate_not_reproduced`. Its value type picks from the synthesis too: the pooled estimate for `quantitative`,
the analysis's bounds for `interval`, the effect measure and pooled estimate for `distributional`, the synthesis in words
for `qualitative`, and the claim's own record for `directional` and `boolean`; a numeric type the synthesis has no
statistics for is unknown and listed as `value_type_not_in_result`. Once a contribution edition corrects a study result
the synthesis used, no pooled value is sent and the claim lists `synthesis_uses_corrected_value`. Each number takes the span of the one place the claim writes its exact decimal text, as a whole number: a minus, minus
sign or en dash before it belongs to it unless it joins a range after another number, as in 0.23–0.71; and a value followed by more digits or by an exponent such as `e-3` or `×10`
is not written there, nor is an exponent's own digits or the 10 of `×10`. A number written with a power of ten, such
as `5 × 10^9`, `1,000 x 10^6`, `5×10⁹`, `5e9` or `−1.5 × 10^-3`, takes the span of those words when its signed value
equals the decimal exactly. A span is sent only when its text writes the decimal as Resolvent 1.6's admission reads
it: the same sign and value, with thousands separators in groups of three, a minus sign written as U+2212 or a leading
plus allowed, so a bare decimal point or trailing zeros, as `.046` for 0.046, 995.20 for a recorded 995.2 or 95.0 for a
recorded 95, keep their span. Any other written form keeps its value and goes without a span, listed as `span_check_failed`, so Resolvent
never refuses the contribution over it. A p-value written with a power of ten is read whole, so `p = 2.3e-5` is `0.000023`. These are the
same forms the assertion keeps a number for, so a number kept is a number anchored. An assertion keeps no number
from words of the other sign. A dose, duration or age of the asserted scope placed this way
loses the span when the words after it, or after the second number of a range it opens, name another unit: a time
unit, a mass or volume such as mg or mL (or milligrams), IU, CFU, dose or %. A recorded rate such as mg/kg accepts its
first unit. The quantity then lists `value_unit_mismatch` with the words read, range and unit included, as `text`, such
as "1–6 years" or "1 to 6 years", so a
dose recorded as "a single dose" is never tied to the 1 of "1 hour", while "3 consecutive days" keeps its span. When
two asserted quantities still hold the same span, only the one whose unit the words name keeps it; when neither or
both do, both keep no span and each lists `value_shared_span` with the paths of the others under `with`. An assertion
value on the same words as a quantity keeps its span.

A binary group's `proportion` is a percentage the statement writes, outside its p-values and confidence levels, that the
group's recorded events over its recorded total give when rounded half up to the places written, as 16.8% for 20/119;
it is sent with that span only when exactly one place matches and no other group's counts match the same place,
otherwise it is unknown.

A group comparison also carries the effect `estimate` the claim states, under protocol 1.5 and later: the study result's
recorded estimate, its effect measure and its confidence interval, each kept where the statement writes it, by value,
so a calculated `1.3100` is tied to the claim's `1.31`. The measure is one of 1.5's seven names, as `Risk ratio` or
`RR` gives `risk_ratio`, or else `{"other": ...}` in the result's words; words that say it is not reported, unknown or
not applicable are no measure. The interval is sent only when the statement writes both bounds, alone or as one range such as
`0.23–0.71` or `−0.4 to 0.05`, and its level only when the statement writes it as the interval's, as in `98.6% CI` or `95% confidence interval`;
otherwise the level is `unreported`. When the comparison carries the estimate, or leaves out one Resolvent would
refuse or one its calculation does not reproduce, it replaces a `quantitative` value read from that one study result,
and the interval moves from the assertion's uncertainty into the estimate. A value a person records, or a synthesis's
pooled value, is never replaced; an estimate the result does not record, does not reproduce or gives no measure
for is still listed. A number after a ratio's name and followed by a unit, as `HR 72 bpm`, is not read as an
estimate the claim writes. A claim that states the estimate
and no group number keeps it as its `quantitative` value. A calculated estimate that its own recorded calculation
does not reproduce is not sent (`estimate_not_reproduced`); one the result records no measure for is not sent
(`estimate_measure_not_recorded`), and the claim keeps the result's number and interval; and an estimate the statement writes that the result does not record is listed as
`estimate_not_in_result`. An estimate Resolvent would refuse is left out and listed, and the rest of the envelope is
still sent: a risk, odds or hazard ratio or a ratio of means whose value or interval low is not above 0
(`estimate_not_above_zero`), an interval running high to low (`estimate_interval_reversed`) and a level not above 0
and at most 100 (`estimate_level_out_of_range`). Only one bound written is `estimate_interval_partly_stated`, and the
estimate goes without its interval. A p-value may be compared by `=`, `<`, `>`, `≤` or `≥`; `<=` and `>=` read as `≤`
and `≥`, and the result's text, or else a passage the result cites, must hold the same comparison and value, with or
without a P before them, as a table cell `>0.05` or "p>0.05" does. A match in a passage's sentence that sets the
significance threshold, one with "considered", "significant at", "set at", "level of significance" or α, as in
"P<0.05 was considered significant", does not count; otherwise the test stays unstated and `test_not_in_result` is listed. A p-value written as a power of ten without
its caret, as `2 × 10-5`, or as a bare power of ten, as `10^-5`, is listed as `test_unreadable` and not sent.
No recorded number is tied to the digits of a p-value, or of a confidence level other than the interval's own, so a
ratio of 0.16 is not found in `p = 0.16`, nor a proportion of 95% in `95% CI`.
A value the claim does not write, or writes in more than one place, keeps no span and is listed, and each span is
checked against the statement before it is served. `counts.values_without_span` counts the values with no span.

Under protocol 1.6 a study result's confidence interval in the assertion's uncertainty carries its `level` as a number
with its span when the claim writes it once before `% CI` or `% confidence interval`, as in `98.6% CI`; a level the claim
does not write stays a plain decimal, and a recorded level not above 0 and at most 100 is sent as `unknown` and listed
as `level_out_of_range`. A level is sent only when a passage the study result cites, or its own outcome or precision
text where that field cites a passage that can be read, states it as a confidence level: the number before `% CI`,
`% CIs`, `% C.I.` or `% confidence interval`, limit or level, with `percent` for `%`, as in "LSM difference (95% CI)",
or after the interval's name, as in "CI 95%", "CI (95%)" or "confidence interval of 95%", when that name gives no level
of its own. A bound is never the level, as the 95% in "90% CI 95% to 99%" or "CI 95%–99%" is not; a recorded 95.0 is
written by 95%. Only the passages the result cites now are read, never one a correction replaced. Otherwise it is sent
as `unreported` and listed as `level_not_in_source`,
like any number the source does not give; "CI = confidence interval" or "95% of participants" states no level. An effect
estimate's interval level is read the same way and listed as `estimate_level_not_in_source`. The outcome carries each `scale` the claim names: a range written before words ending in scale
or score, as in "0–10 visual analogue pain scores", or in brackets after them, as in "an objective pain scale (0–10)",
with its ends' signed values and spans, as −3 to +3, and its `name` when words other than articles precede scale or score. A range joined to those
words by and, of, years, days or the like is no scale. A scale is sent only when a linked study result's outcome, units
or a passage it cites writes a range with the same values, as 0.0–10.0 for 0–10; otherwise it is listed as `scale_not_in_result`, and one whose low is not
below its high as `scale_reversed`. A claim that calls its sources inconsistent, conflicting or discrepant, a conflict
of interest aside and unless no, not, never, without, nor, neither or n't negates that word within the three words
before it in its sentence, gets a `reported_values` value, unless people's decisions set its assertion or it takes a
synthesis's pooled value, which are never replaced: each value it places in the abstract, the full results or main text (`body`), a table or a
figure, each value it says was printed or reported, keeping that word as `{"other": ...}`, and each value it says a
count rounds to or gives, as one `calculated` entry placed where the claim names a place right after it, or else with
the value before it; each value keeps its sign, and a value written with % has the unit `percent`. A reported value is
sent only when a passage the claim's study results cite writes the same signed value, as 40.0% for 40% or −5 for −5 and
never 5, and a calculated one
only when such a passage writes the count and the count, rounded half up to the decimals written, gives it. A claim
gives two to four such values. When any value fails, or more than four remain, the value is `unknown`: each failure is
listed as `reported_value_not_in_passage` or `calculated_value_not_given`, with `reported_values_not_sent`. The same
value at the same place is sent once. Either way the value the claim had before, with its uncertainty and test, is
not sent. A rebuilt run's measurement counts each scale end, written
level and reported value as a stated part, so each is anchored where the claim writes it.

A field the study records as measured but not reported is sent as `unreported`, an unclear one as `unknown`, one not
measured as `not_applicable` with the note "not measured", and one that does not apply as `not_applicable`. A field left
null is sent as `not_applicable` only when the run started on a released investigation schema, which records why a field
has no value; otherwise it is not recorded. Sealing records that answer in the bundle manifest as `null_applies`, so
every later build of the run reads it there after retention removes `investigation-schema.json`. A recorded value that
is not a boolean is not served and does not count. A retained run sealed before the record is read from the SHA-256 its
sealed inventory holds for that file, matched against every schema file Canary has written; one whose hash matches none
or is not text, or whose sealed inventory is not a list, is refused a rebuild with 409 `investigation_schema_unknown`. A
retained run whose sealed manifest is missing or unreadable fails when the run is read, as before. An edition built for
either carries the builder failure with its reason. Study results that record different values or states for one field
send `unknown` with each in the note; a list field is their union only when every result that records it names values.
Each result keeps the unit it reports; the protocol's unit is sent only when the result reports none, and a result
reporting another unit is listed as `unit_differs_from_protocol`. A risk-of-bias, missing-results or certainty
assessment that is only proposed or disputed is sent as not assessed with the reason. The passages and report copies
behind each value travel beside the envelope in `passages`, and anything Canary could not send is listed in the claim's
`issues`. The Resolvent export is unchanged; the envelopes are served beside it.

## Envelopes in the edition

A run sealed under Resolvent contribution protocol 1.4 or later sends its claim envelopes in the bytes of each contribution
edition. When a run is sealed, Canary builds its envelopes before any decision, writes them to `claim-envelopes.json`
and seals the bundle again, so its inventory pins that file. Edition 1 is then the export with `schema_version` `1.6`,
or the `1.5` or `1.4` that `claim-envelopes.json` was written under, so an edition 1 sent before the move to 1.6 keeps
its bytes, with
`edition` `{"number": 1, "replaces_sha256": null}`, every field a 1.0 export sends, and each claim's envelope and the
study records they name mapped onto the contribution's own IDs. A run sealed before the switch keeps its 1.0 edition 1
byte for byte; Resolvent admits a 1.4 edition of such a run only after
[autonomio/resolvent#100](https://github.com/autonomio/resolvent/issues/100).

Each later edition of a 1.4, 1.5 or 1.6 run is sent under 1.6, pinned to Resolvent `d7b5c1f` (core 1.25.0), so a
rebuilt envelope may carry an estimate, a written level, scales and reported values; the editions of one run may move
from 1.4 or 1.5 to 1.6. Edition 1 keeps the receiver revision it was sealed under, recorded in `claim-envelopes.json` as `destination_contract_revision`, so its bytes and digest stay the same when Canary moves its pin; a set sealed before the field names `a01f077` for 1.5, `2a43775` for 1.4 and `d7b5c1f` for 1.6. It names the one it follows in `edition.replaces_sha256` by Resolvent's digest: the
SHA-256 of that edition's JSON with sorted keys, no whitespace and UTF-8. `method_metadata.contribution_edition`
keeps naming it by the SHA-256 of its bytes in `previous_sha256`. A correction edition rebuilds the envelopes from
the corrected edition and the decisions recorded through it, and stores the set with the edition. An explicit rebuild
of a 1.4, 1.5 or 1.6 run whose latest edition does not already carry the rebuilt envelopes makes a new edition carrying them, with
the reason `envelopes not sent with this edition` when that edition was sent without them. Envelopes that cannot be
mapped onto the contribution make no edition, and the rebuild returns 409 `envelopes_not_mapped`.

`method_metadata.claim_envelopes` says what an edition sends: `built_at` (`sealing`, `correction` or `rebuild`),
`built`, the `builder` by Canary version and fingerprint, the number of `claims` and of those `with_envelope`, and in
`graded` the uncertainty each claim had before worth grading lowered it. `relations` names, by claim, the relation the model recorded where the
envelope sends `comparative` instead. When the builder that made an edition's
envelopes differs from the one that made the previous edition's, the edition's `provenance` names both reasons,
`value corrections recorded` and `envelope builder changed`, the correction entries in `entry_ids`, the builder in
`recorded_by`, and both fingerprints in `builder_sha256`, so a difference the new builder makes is not read as part of
the correction. A retained run keeps `claim-envelopes.json` and its archive carries it, so an imported copy reads the
envelopes sealed with the run.

Building envelopes never stops sealing or a decision. When the builder fails, or its envelopes cannot be mapped, the
edition is sent without them: at sealing no claim has one. At a correction a claim keeps its previous envelope only
when nothing its envelope reads changed: its own record, its study results, those of the syntheses that name it, their
studies and every study linked to them by a shared overlap. A change to the protocol outcomes, to the shared outcome
names and follow-up times read across all results, or another decision since the previous edition that can change an
envelope leaves every claim without one. The edition keeps only the study records the kept envelopes name, with those
they share an overlap with. A failure message that names a local path or account is sent as its exception type alone,
and the message goes to the service log. `built` is false, `reason` gives the failure, `not_sent`
lists each claim sent without an envelope with that reason, and the edition's limitations say so. An explicit rebuild
sends the missing envelopes as a later edition. The claim envelope response adds `sent`, this record for the latest
edition with its number, or null when that edition is sent under an older protocol; the dashboard shows it beside the
envelopes.

Claims are added in order, and an envelope that cannot be joined with those already kept, alone or because it
conflicts with an earlier claim's, goes without it and the others are sent: a claim the
contribution has is listed in `method_metadata.claim_envelopes.not_sent`, a Canary claim it lacks in `unmapped`, each
with the reason, and the limitations say so. An entry of the set that is not a claim row is listed in `unmapped` by
its position, `entry N`, and the rest are sent. Each claim is checked with only the studies its envelope names and those
they share an overlap with, so a bad study or contribution source reaches only the claims that use it, and the edition
sends the studies the sent envelopes name; any other entry of the set is listed in `studies_left_out` with why, and a
problem with the contribution itself that leaves no claim out, such as a source whose paper cannot be read, in
`contribution_issues`. Only when no envelope can be mapped is the edition sent without any.
Sealing a finished run and attaching its envelopes happen under one hold of the bundle lock, and a run whose edition 1
a decision stored first keeps that edition, with the reason in the service log. The contribution editions list gives each edition's `protocol`, and under 1.4 or later its `edition` record and
`envelopes` status. An import whose 1.4, 1.5 or 1.6 editions do not each name their own number and the canonical-JSON digest of
the edition before them, an edition that cannot be read, or one sent under an older protocol after a 1.4, 1.5 or 1.6 edition is
refused. A rebuild makes an edition when anything it sends would change: the claims
with their envelopes, the studies, the limitations or the envelope status other than when, by which code and under which of 1.4, 1.5 and 1.6 it
was built. When the builder fails in any way, a correction still makes its
edition; its envelopes travel in the bytes and are not stored as a set.

Each read of the claim envelopes, `GET /api/runs/{key}/claim-envelopes` and the rebuild's response, also runs the number
check that marks a claim unsupported when it is written, with citation markers taken out, on the numbers of the claim's
statement that no envelope value carries: a number no quote of the evidence the claim cites writes is listed once among
the claim's issues as `number_not_in_evidence` with the number and the claim ID. A number an envelope value's span
covers is not checked, since the envelope answers for it, nor is one the measurement drops as naming something rather
than measuring it, such as a publication year, a count of the run's own publications or a registration code, so the
check judges the numbers the measurement judges, and a withdrawn claim is not checked. The check is read at each request
and never stored: it is not part of an envelope set, its bytes, its counts or its SHA-256, so it never makes a
contribution edition or changes a rebuild's outcome, and an envelope set stored before it is served with it. The
response's `served_issues` names the kind, how many it lists and how many served claims have any issue, which the
dashboard shows as the claims with issues, saying the numbers it lists are read by the current code and not by the code
that built the set; the stored `counts` stay as stored. A stored issue, envelope part or span Canary cannot read is kept
as stored and passed over, so one malformed claim never fails the response. The claim, its support and the sealed
contribution edition stay as they are, and the check when a claim is written is unchanged.

## Measurement

A measurement is a person's check of the numbers in a finished run's claims against the source papers, scored beside
the Values check's verdicts for the same claims. `GET /api/runs/{key}/measurement` returns one row per number in each
claim, named `CLAIM/NUMBER/OCCURRENCE`, such as `C4/1.22/2` for the second 1.22 in claim C4. A number is a run of digits
with optional thousands separators and decimals; citation markers and notation such as the 10 of `×10` are skipped. Each
row carries the claim's statement, the number and its span, the envelope value that anchors it (its path, decimal text,
relation, value type and uncertainty kind) or `anchor: null`, the observed and asserted scope when anchored, the source
passages with the anchoring field's passages first, and the Values verdict. The MCP tool is `canary_measurement`.

A person starts the measurement with a review decision whose subject ID is `measurement:setup` and whose `measurement`
object names the contribution edition being scored by its number and SHA-256, the seed and the Values verdicts:

```json
{"edition_number": 2, "edition_sha256": "…", "seed": 7, "claim_ids": "canary",
 "verdicts": [{"claim_id": "C4", "number": "1.22", "occurrence": 1, "verdict": "pass"}]}
```

A new setup replaces the standing one. The CLI and dashboard refuse to record or accept one while the run has an
edition newer than the one its envelopes are stored with, until they are rebuilt; a setup recorded behind the
latest edition through the API reads `edition_changed`. A number written with a bare decimal point, such as `.03`, is a row named by
that text. A verdict is `pass`, `fail` or `not_covered`. `claim_ids` is `canary` for Canary's claim IDs, or `contribution` for the
local IDs of the Resolvent export, which are mapped back through its claim ID map. A verdict that names no claim or no
number is listed in `unmatched_verdicts`; claims that share one ID are listed in `claims_sharing_id` and give no rows.
A row disagrees when the envelope anchors the number and Values does not pass it, or Values passes it and no envelope
anchors it. The sample is every disagreeing row and a tenth of the agreeing rows, rounded up, drawn with the seed, so the
same setup always draws the same rows.

Each sampled row is scored with a review decision whose subject ID is `measurement:ROW` and whose `measurement` object
holds the edition's SHA-256 and four judgements: `value` right or wrong against the source, `role` right or wrong,
`scope` fine or strengthened, strengthened when the scope the envelope asserts states more than the claim's words,
as a broader population or a longer duration than the statement gives, and `invented` when the number is not in the
source at all. A claim broader than its evidence is scored fine there, since the envelope carries the claim's own words. A row with no envelope value
scores role and scope as `no_envelope_value`. The latest standing score of a row counts; a score recorded for another
edition does not, and never hides a score for the edition set up. A score that says a row has no envelope value when
the envelope anchors it, or one when it does not, is listed in `unreadable_decisions` and does not count; the CLI
refuses it and, like the dashboard, replaces the row's `score_entry`. A score proposed by software counts until a person decides it, and each row's `scored_by` names who
scored it: the person, or the software and its model. The result's `scored_by` counts the rows scored by a person and by
software, with the models, and its `label` says `scored by software`, `partly scored by software`, `scored by a person`
or `not scored`; the dashboard shows "Scored by software" when software scored any row. Only measurement rows count a
software proposal: a setup proposed by software is listed in `proposed_setup` and counts once a person accepts it, and
every other decision kind counts a software proposal only once a person accepts it.

Some numbers are not rows: publication years, isotope labels, strain or product codes, registration codes, table or
figure labels, the number of a design name, as in N-of-1, and numbers that describe the run are listed in `dropped` with
the reason. A registration code is a number inside a trial or review registration identifier written in a format the study
table accepts for its registry (NCT and eight digits, EudraCT as 2020-000123-45, PROSPERO CRD and eleven or twelve
digits, IRCT as 201601180261001N1, and so on), or in a looser form claims write for some, as CTRI/2023/12/ABC123,
or for a registry the study table does not list (KCT, TCTR, NTR, JPRN). The name is joined to the number or
separated by a space, colon, hash or hyphen (NTR, whose numbers are short, only joined or by a colon, hash or
hyphen), as in NCT01234567, "NCT:01234567", "EudraCT 2020-000123-45", "PROSPERO CRD: 420251009838" or
"ISRCTN: 12345678". A registry name inside another word, as in ALBUMIN-5%, or followed by numbers outside its
format, as in "NCT 15/30", names no registry, and an identifier followed by a percent sign, a decimal or a unit is
a measurement, as in "NTR:100%"; those numbers stay. A strain code is a number joined to letters, as in
B94, or written after a culture-collection code, as in DSM 17938 or MTCC 5856, or, as a whole number of three or more
digits with no unit or range after it, after a microbial genus or its initial, a species and a strain's name, as in
Escherichia coli Nissle 1917 or E. coli Nissle 1917; a dose stays a row, as in "Ondansetron 4 mg", "Children received
Ondansetron 0.15 milligrams" or "Amoxicillin 250–500 mg". A unit is written short or in full, as mg or milligrams. A
number describes the run when it counts the run's own publications, and "this", "the recorded" or "the present" names
the run's review itself, as in "this review of 54 full publications", "the recorded inspection of 51 relevant full
publications" or "the coverage-guided inspection of 52 relevant full publications", or when the count is joined to its
noun after "this", as in "this 52-publication review"; the sources cannot hold it. A count in a review the run cites, as in "this study cites a review of 54
publications", stays a row. A year is a publication year after "et al.", in a citation such as "(Wang 2024)"
or "Wang 2024's", alone in brackets after such a citation, as in "Marchetti et al.'s (2016)" or "Marchetti (2016)", with a letter after it or among several years, as in (2016a) or (2016, 2018), or after a word the first author of one of the run's references is cited by, when that reference's year is the year or within 1 of it, as online and print years often differ,
as in "Shafaghi 2016 in Iranian patients" or "Freedman (2019)" with a 2018 reference, or alone in brackets directly after a capitalised name, four digits from 1900 to 2099 and
nothing else inside, whether or not that author has a reference in the run, as in "Weiss (2006)" but not "(2000 mg)". A reference's first author is cited by every word before the comma of "Surname, Given", or else the last word that
is not a suffix such as Jr., with the word before it when the last word could be initials, as in "Wang XY". A year
whose first author's surname comes before it, alone or before "et al.", carries `cites`: the surname as written and
`years`, the reference's year when it is the year written, else every reference year within 1 of it. A year is also a publication year after "online" in a citation, as in "(online 2018)", "Freedman online 2018" or
"(2018; online 2017)", and after "published online", as in "(published online in 2024)"; in a
two-author citation whose first author is cited, as in "Carter and Fedorowicz (2012)" or "Carter–Fedorowicz's (2012)";
and in brackets whose citation text continues after a comma or semicolon, as in "Collinson et al. (2020,
CD003048.pub4)". A year
after a month name, as in "May 2016", is a date. A dropped number is neither a row nor covered by Values, so it leaves
both coverage counts, `anchored` and `values_covered`; the dashboard lists each with its reason, its words and its Values verdict. The result's `anchored_by_origin` counts the anchors that come from a study result
field, `result_field`, from a quantity or time point the claim records it asserts, `claim_field`, and from the text reader,
`text_checked`.

The `result` counts an envelope error for an anchored row whose value or role is wrong, whose scope is strengthened or
whose number is invented, and a Values error for an anchored row Values passes whose value is wrong or invented, so both
counts answer for the same numbers: the ones the envelopes anchor. A disagreeing row
counts once. The agreeing rows an envelope anchors and those none anchors are drawn apart, a tenth of each rounded up,
and an agreeing row counts as many rows of its own group as were drawn per row, `agreeing_weights` `anchored` and
`unanchored`. Counts and rates
are exact fractions, with a percentage of the anchored numbers. The outcome is `pass` when every check holds: envelope
errors are at most Values errors plus 1% of the anchored numbers (`margin`), no number an envelope carries is invented,
and no scope is strengthened. Coverage, `anchored` beside `values_covered`, is reported and is no check. `values_check`
says what a pass retires: the Values check stops for the `retired_for` anchored numbers and keeps running on the
`kept_for` rest; before a pass it keeps running on every number. Its `errors_on_unanchored` estimates the Values check's
errors on the numbers no envelope anchors, which judge nothing, and the dashboard says when the envelopes anchor no
number, so the checks judge nothing and retire nothing. A claim whose assertion people's decisions set never lists
`own_result_chosen`. It is `fail` when any check fails, `incomplete` while a
sampled row is unscored, and `edition_changed` once the run has a newer edition than the one scored, which needs a new
setup; a later edition counts even when it has no stored envelopes yet. `confirmed_envelope_errors` lists the rows to
fix. `invented` lists the anchored rows scored invented; `unanchored_invented` lists the rows scored invented that no
envelope carries, which the Values check, not the envelopes, answers for. Each row's `score_entry` names the decision that scores it, which a new score replaces. The response's `last_entry` is the review
history's last entry, which a new score sends as `expected_last_entry`. Measurement decisions that
cannot be read are listed in `unreadable_decisions`, and so is a score on the setup's edition that names no
measured row: a number the drop rules now drop, with the reason, a claim whose ID several claims share, or a number
the claims do not write. Decisions on one subject that stand side by side are listed in
`standing_conflicts`, and the latest of them counts. Passage lines that are not UTF-8, or not a passage with an ID
and text, are listed in `unreadable_passages` by file and line. `built` repeats the envelopes' record of how they
were built.

### The scorer

A setup can name a scorer in its `scorer` object: the model, its version and reasoning effort, the SHA-256 of its
prompt, the model that researched the run and the model that wrote the envelope builder. The scorer must be neither of
those two, compared without case or surrounding spaces; a setup naming either is refused. The measurement response's
`offered_scorer` gives the scorer Canary runs, `gpt-6.3-astra` at effort `high`, with its prompt, the prompt's SHA-256
and the run's research model, read from the run, or null when the run records none. A setup whose `research_model` is
not the run's counts no scorer proposal, and `result.review.problem` says why. `scoring_refused` says why the service
would refuse to run the scorer a started setup names, such as a scorer prompt it no longer runs after an upgrade or a
newer edition, or is null; the dashboard then hides the scoring button, shows the reason and offers the form that
records a new setup in place of the old one.

Under such a setup every row is scored, so `sample` holds every row and each agreeing row counts once.
`POST /api/runs/{key}/measurement/scoring` with `{}` starts a scoring session and returns its receipt with status 202;
`GET /api/runs/{key}/measurement/scoring/{scoring_id}` reads it; the MCP tools are `canary_measurement_scoring_start`
and `canary_measurement_scoring`. The scorer reads, for each row it has not scored, the form a person fills in without
the Values verdict: the statement with the number marked between ⟦ and ⟧, the anchoring envelope value or null, the
observed and asserted scope, and the source passages. It scores up to 40 rows per session, and each session's scores
are recorded before the next begins, each as a `measurement:ROW` decision with status `proposed`, its reason, the
row's passages as evidence and `proposed_by` naming the scorer: `name` is the model, `model_version` its version and
`prompt_reference` `sha256:` and the prompt's SHA-256. A score the reply gives in the wrong shape, for a row not
offered, twice, with role and scope `no_envelope_value` when the row has an envelope value or only one of them when it
has none, or without a reason is listed in the receipt's `left_out`, and the session is asked once to correct them.
Each score is recorded on its own, so one that cannot be recorded is listed in `left_out` and the rest are kept; a
session that ends with numbers unscored says how many in its `note`.
Starting a session while one runs for the run answers 409 `scoring_running`. The start's response always reads
`pending`; once `GET .../measurement/scoring/{scoring_id}` reads the session finished, a new one can start. A setup without a scorer, or a scorer
whose prompt this service does not run, answers 409 `scoring_unavailable`. Only the named scorer's proposals count; a
software proposal from any other model, version or prompt is listed in `unreadable_decisions`.

`result.review` says which rows a person reviews. Once the scorer has scored every row, the rows it marks right, with
value and role right, scope fine and nothing invented, are sampled with the setup's seed: a tenth, rounded up, and at
least five, or all of them when there are fewer. A person reviews every row it marks wrong and every sampled row. When
a person scores any row the scorer marked right wrong, sampled or not, every row it marked right goes to review,
`escalated` is true and `found_wrong` names those rows. A row whose scorer score a person rejected without scoring it
is listed in `rejected` and goes to review. The scorer's score of a row is its first proposal from the named scorer
that fits the row, and it is the score both the sample and the result use, so a later proposal cannot change either. A
proposal that says the row has an envelope value when it has none, or none when it has one, is listed in
`unreadable_decisions` and the scorer scores the row again. A person's accepted or changed score replaces the
scorer's; it counts as a review only when it is recorded after the scorer's score, so a score a person recorded
before the scorer ran still leaves the row to review. The review gives its `state`, `waiting_for_scorer`,
`reviewing` or `complete`; how many rows the scorer scored, `scored_by_scorer`, and those it has not, `waiting`; the
rows it marked wrong, `flagged`; how many it marked right; the rows `sampled`; those it marked right that a person
found wrong, `found_wrong`; those whose score a person rejected, `rejected`; how many rows are to review and how many a person reviewed; the rows still `unreviewed`; reviews beyond the plan; and the rows
whose score a person `changed`. The outcome stays `incomplete` until the review is complete. Each row carries the
scorer's score in `scorer_score` with its entry, proposer and reason, why it is reviewed in `review` (`flagged`,
`sampled`, `escalated`, `rejected` or null; the first that applies, in that order), whether a person `reviewed` it,
whether a person `rejected` the scorer's score without scoring it, and whether the person `changed` the scorer's score.
Only a rejection of the scorer's score, or a person's accepted or changed score, retires it; an entry that replaces it
with any other status leaves it standing.

`canary measurement KEY --setup FILE --seed N` records the setup from a file holding `claim_ids` and `verdicts`, with
the edition read from the run; `--builder-model NAME` adds the scorer Canary offers, naming the model that wrote the
envelope builder. `canary measurement KEY --run-scorer` starts a scoring session and prints its receipt. `canary measurement KEY --score ROW --value right --number-role right --scope fine`
records a score, with `--invented`, `--evidence` and `--reason`; both take `--by NAME --role ROLE`. Without either it
prints the measurement. The dashboard shows it under the run's answer: the setup form, which offers the scorer, the
result and its checks, the scorer and its review with a button that has it score the numbers it has not, and a form for
each number to review with its passages, the scorer's score and reason, and a button that accepts it.

## Risk-of-bias assessments

A risk-of-bias assessment is a review decision whose subject ID begins with `bias:` and
which carries an `assessment` object: the judgement of whether a flaw in a study could have
distorted its result, with the method, the answers and the evidence behind it. It lives in the
same decision history as every other review decision, so it has editions, corrections,
independent entries and checks in the same way.

The subject ID names what was judged. Every bias decision gives it in `subject_id`, a correction
included; the inherited subject described under [Review decisions](#review-decisions) is not used
for assessments.

| Subject ID | What it judges |
| --- | --- |
| `bias:S1` | The whole study S1 |
| `bias:S1/result:R4` | Result R4 of study S1, by its study result ID |
| `bias:S1/result:h_pylori_eradication_itt` | A result named by its outcome, when Canary holds no extraction of it |
| `bias:S1/result:R4/domain:D3` | One domain of that result, without an overall judgement |

The `assessment` object records:

- `method`: the tool's name, version and reference, such as RoB 2, version 2019.
- `level`: `study` or `result`, with `result` giving the outcome and, when Canary extracted it,
  the study result ID. `outcomes` lists the outcomes the judgement affects.
- `effect`: the effect assessed, such as assignment to intervention.
- `domains`: each domain's questions and answers, its judgement, its reasons and its evidence.
  A reason names its source: the study, the review or the assessor.
- `overall`: the overall judgement, the versioned rule that produced it, and its reasons.
- `method_changes`: any change to the method, in the assessors' words.
- `evidence`: where the judgement can be checked, by document and location.
- `resolution`: for an entry that settles a disagreement, the entries it settles and how.
- `basis`: the study table edition the assessment was made against.

The decision's `judgement` is the overall judgement, or the domain's judgement for a domain
subject. Software may propose an assessment, with status `proposed`, `proposed_by` naming the
software, model version and prompt reference, and `decided_by` null. Software cannot decide
one: a person decides it by recording an entry that replaces the proposal. A second person's
check is its own entry, which replaces the decided one and names the checker in `checked_by`.
Canary has no step in which its research or audit model drafts or decides an assessment.

To read every assessment beside its study, run `canary assessments RUN_KEY`, call
`GET /api/runs/{key}/assessments` or use the MCP tool `canary_review_assessments`. For each
study the response gives:

- whether Canary read a text of each report. A report counts as read when the study table records
  a kept copy of it, or when an anchored passage comes from it, which still holds after a retained
  run keeps only excerpts; `retained` says which. A reference with metadata alone does not count,
  and a study with no report known to be read or unheld reads `unknown`. A report Canary holds no text of shows
  **No text held by Canary**, the reason, where Canary looked and when, and who read it instead.
  Canary's own extraction and passages are unavailable for that study; the assessments people
  recorded still show, attributed to them.
  `status_replaces` lists the study-table issues this status covers, such as the report not
  being a saved source or citing no passage, so the study is not shown with a defect.
- the current assessments, open proposals and earlier entries for each subject. Every
  proposal reads **proposed, not checked** and never counts as the review's assessment.
  `counts_as_review_assessment` is true only for an accepted or modified entry a person decided.
  `proposer` names whoever proposed the entry, software with its model and prompt or a person.
  `second_person_check` is true only for an entry that replaces an earlier one and whose checker
  is a person other than the decider; otherwise `standing` says why a recorded check is not counted.
  A proposal replaced by any later entry is closed, and a proposal never counts as checked.
- each judgement's reasons, or "No reason given by the review authors" when the review authors
  recorded none. Canary never writes a reason for them.
- for a RoB 2 assessment whose `effect` names the effect of assignment, the judgement the RoB 2 algorithm reaches
  from the recorded answers, beside each domain and the overall judgement, with `differs` true
  where the two disagree. The recorded judgement stands. Only the domain's own signalling questions
  are read. Combined answers such as `Y/PY` count only when every reading leads to the same
  judgement. With no effect recorded, or another effect, no algorithmic judgement is shown.
- disputes: current entries that disagree on any domain or overall, until a standing accepted or
  modified entry whose `resolution` names them settles them. A rejected or replaced resolution
  settles nothing.
- `binding`: how a result-level assessment's result was found in the study table. A result
  named by `study_result_id` must belong to the assessed study in the assessment's edition, and a
  later move to another study shows in `look_again`; an outcome is matched against
  the study's results in every saved edition, so added and removed results count. Each note has
  a `kind`: `unknown_result` or `other_study` for a result the table does not give to this study,
  `no_result` when no result of the study has the outcome, and `several_results` when the outcome
  matches more than one. The assessment is shown either way.
- `look_again`: study table editions that changed the study, one of the assessment's results, or
  for a whole-study assessment any result of the study, after the assessment's edition. When an assessment's content changes, or its current entries
  disagree, `dependents_to_recheck` names the claims and syntheses that use the assessed result,
  or any of the study's results for a whole-study assessment. Canary flags them and changes
  nothing itself.

`unattached` lists assessments of a study that is not in the study table, and `unreadable` lists
any `bias:` entry that cannot be read as an assessment, with the reason. Both are shown in the
dashboard and the HTML report; neither stops the other assessments from being read. Replacing an
entry with the same assessment, such as a second person's check against a later edition, flags
nothing downstream.

The decision schema states the same rules as the endpoint: a `bias:` subject needs `subject_id`
and an `assessment`, and an `assessment` needs a `bias:` subject. A result-level assessment's
subject names its result, as `bias:STUDY/result:RESULT`; a study-level one does not.

The auditor's uncertainty grade for a claim is a separate judgement. Changing it leaves every
assessment and its links intact, and no assessment is derived from it.

The PRISMA checklist answers items 11 and 18, and adds the overall judgements to the abstract's
limitations, from decided assessments only. The abstract counts each assessed result once and names
results whose current assessments disagree. The HTML report shows each study's assessments with
their proposer, each domain's evidence, the signalling answers and their evidence, the overall
rule with its version, the notices above, earlier entries in a collapsible history, and the status
of its reports with where and when Canary looked. Assessments are not part of the Resolvent export.

## Bias from missing results

An assessment of bias from missing results is a review decision whose subject ID is
`missing:SYNTHESIS`. It carries a `missing_results` object: whether results missing from the
studies could change the synthesis, with the method and version, whether a formal tool was used
and its answers, the judgement with its reasons, what was searched for missing results, the
records that could not be opened, other explanations for the gap, how the gap might affect the
synthesis, the evidence and the study table edition it was made against. Proposals, corrections,
disputes, resolutions and checks work as for the other assessments; software only proposes.

Each study the assessment considers has one status, and the records it cites:

- `outcome_omitted`: an outcome planned in an accessible protocol or registration is absent from
  a published report Canary could open. Both records are cited and the omitted outcome is named.
  A reported outcome always cites the report it was read from, and that report must have been
  opened.
- `protocol_inaccessible`: the protocol or registration could not be opened, so whether any
  planned outcome went unreported is unknown.
- `completed_no_results` and `ongoing`: a registered study with no located results, told apart
  by whether it has finished. Each cites its registration (a protocol alone is not enough) and
  records no result.
- `reported_zero`: the report gives a result of zero, with the reported value.
- `reported` and `unclear`.

To read them, run `canary missing-results RUN_KEY`, call `GET /api/runs/{key}/missing-results`
or use the MCP tool `canary_review_missing_results`. Each study carries a `description` that
keeps these cases apart in words. When the assessment lists studies, a study contributing to
the synthesis that it does not consider is listed under `binding`. An assessment with no study
list judges the synthesis as a whole, as the GRADE publication-bias domain does, and lists none. A correction, a disagreement or a change to the
synthesis flags the certainty rating of that synthesis, the evidence summary table and the
abstract; each certainty rating names the missing-results assessment it rests on under
`missing_results`. The PRISMA checklist answers items 14 and 21 from decided assessments, and the
HTML report shows each synthesis's assessment. They are not part of the Resolvent export.

## Heterogeneity, sensitivity and small-study analyses

An analysis run beside a synthesis is a review decision whose subject ID is
`investigation:SYNTHESIS:ANALYSIS`, where `ANALYSIS` is its name in lower-case words joined by
hyphens, whatever its length, with `<`, `>`, `≤` or `<=`, `≥` or `>=`, `≠`, `!=` or `<>`, `=`, `±`, `%` and `+`
written as `lt`, `gt`, `le`, `ge`, `ne`, `eq`, `pm`, `pct` and `plus`, and a minus sign before a number as `minus`; a decision whose subject does not match its name is refused. It carries an `investigation` object with its `kind`, the `synthesis_id`, a `name`, whether
it was `pre_specified` (true, false or null when not stated), an optional `interpretation` and
`software`, and a `resolution` when it settles a disagreement. Each kind adds only its own fields:

| Kind | Fields |
|---|---|
| `subgroup` | `factor`, `variable_level` (`study`, `within_study`, `mixed` or null), `expected_direction`, `comparison` (how the subgroups were compared), `interaction_p`, and `subgroups`, each with its `level`, `study_ids`, `estimate`, `interval` and `heterogeneity` |
| `meta_regression` | `factor`, `variable_level`, `expected_direction`, `comparison`, `study_ids`, and `terms`, each with its `term`, `estimate`, `precision` and `p` |
| `informal` | the `method` used without a formal statistical test, such as tables by subpopulation, its `factors` and their levels, and the `results` observed |
| `sensitivity` | `change`, `result`, `robustness` (how it compares with the primary analysis) and whether it `explores_missing_results` |
| `funnel_plot` | `figure` (where the plot is), `effect_estimate`, `precision_measure` and the `contours` of a contour-enhanced plot |
| `asymmetry_test` | `test`, `p` and an optional `statistic` |
| `not_done` | which family it `covers` (`heterogeneity`, including informal methods, `sensitivity` or `small_study_effects`) and the `reason` |

Values are kept as written. Software only proposes; a person decides. A correction replaces an
entry and keeps the original as an earlier version, and two people standing on different versions
is a disagreement until a resolution settles it, as for the other assessments. To read them, run
`canary investigations RUN_KEY`, call `GET /api/runs/{key}/investigations` or use the MCP tool
`canary_review_investigations`. Each synthesis lists its analyses with the `current` entries, open
`proposals`, `earlier` versions and whether they are `disputed`; analyses naming a synthesis the
review does not record are listed under `unattached`.

The PRISMA checklist answers 13e, 13f, 20c, 20d and 21:3–21:5, 13e:5 and 20c:6 from informal explorations, from decided, undisputed analyses
of the review's syntheses, through one table, `investigations.RULES`, that gives each element the
analyses it applies to, what it says of each and what it still lacks. Each element has one passage
with a line per analysis, starting with its synthesis ID and name and citing its entry. An element is
complete when no analysis leaves anything unrecorded and partial otherwise. A disagreement makes it
partial, listing and citing every standing entry, a not-done record among them. A P is exact when it is a number or a bound at or below 0.001. 13e:2 asks for the expected
direction of effect modification, and why, unless the analysis was not pre-specified. 20c:4 needs no
heterogeneity for a subgroup of one study. 21:5 answers from sensitivity analyses that explore the
impact of missing results, and needs their result, their comparison with the primary analysis and the limitations of
the method. A synthesis with both an analysis that answers an element and a not-done record covering it leaves the
element partial. A disagreement cites every current entry of the analysis. A `not_done` record adds its reason to each element of its family, which is
inapplicable when no analysis answers it and every synthesis has such a record, and partial, naming the others,
while a synthesis has neither. An estimate or result recorded as null is not reported, and leaves 20c, 20d or
21:5 partial.

### Importing an analysis program's CSV export

`POST /api/runs/{key}/investigations/import` (MCP `canary_import_investigations`; CLI
`canary investigations KEY --import FILE --synthesis ID --kind KIND --by NAME --role ROLE
[--factor F] [--pre-specified yes|no]`) records the subgroup analyses, meta-regressions or
sensitivity analyses in one CSV for one synthesis, each as a decision by the named person, in one
edition. The request gives the `request_id`, `expected_last_entry`, `by`, `interface`,
`synthesis_id`, `kind`, the `csv` text and its `file_name`, and optionally a `factor` and
`pre_specified` for rows that do not state them. A stale edition is refused with 409 and saves
nothing; resending a request returns the same receipt, and reusing its `request_id` for a different file, longer or
shorter, is refused with 409 and saves nothing. Each saved entry cites the file name and the CSV's SHA-256, so a
different file under the same `request_id` differs from what was saved, even in lines that were not imported. A
request that saved nothing recorded nothing, so its `request_id` stays free.

Columns are read by name, ignoring case; the delimiter is a comma, semicolon or tab, whichever the
header uses most. Each line is one record:

| Field | Column names |
|---|---|
| analysis | `analysis`, `model`, `name` |
| factor | `factor`, `moderator`, `covariate` |
| level | `level`, `subgroup`, `group` |
| term | `term`, or R's unnamed first column |
| studies | `studies`, `study_ids` (separated by `;` or `,`) |
| estimate | `estimate`, `est`, `effect`, `b`, `coef` |
| precision | `interval`, `ci`, `95% ci`; or `lower`/`ci.lb`/`ci_lower`/`conf.low` with `upper`/`ci.ub`/`ci_upper`/`conf.high`; or `se`/`std.error` |
| p | `p`, `pval`, `p.value` |
| heterogeneity | `i2`/`i^2`/`i.squared` and `tau2`/`tau^2`/`tau.squared` |
| interaction P | `interaction_p`, `p_interaction`, `qmp` |
| comparison | `comparison`, `test` |
| change, result, robustness | `change`/`description`, `result`, `robustness` |
| pre-specified | `pre_specified`, `planned` (yes or no) |

A subgroup row is one level and needs a factor and a level; rows group into one
analysis by their analysis, else their factor. A meta-regression row is one term and needs a term; rows group by their analysis, else their factor, so a metafor
`coef(summary(model))` export is one model, and the intercept is skipped. A sensitivity row is one
analysis and needs a change; an estimate stands for its result when it gives none. A row without its estimate or
result is saved with that value as not reported, so the checklist shows the gap. Two columns giving one field
different values, such as `estimate` and `est`, leave that field blank, and it is not filled in from another
column or from the request: a conflicting result stays blank beside an estimate, a conflicting interval beside a
standard error, and a conflicting pre-specification beside the request's `pre_specified`. An analysis's ID is its
name, as for decisions; names differing only in case are one analysis. `NA`, `NaN` and `null` are
blank. The receipt gives each line as `saved`, `replaced`, `skipped` or `invalid` with the reason, and gives a
saved line's missing or conflicting values as its `error`,
and lists the columns it did not read. A line that cannot be read, lacks what its kind needs,
repeats a level, term or analysis, or belongs to an analysis whose rows disagree on the factor,
interaction P, comparison or pre-specification is reported and the others are saved. An analysis
recorded before gets a new version from the file, and the earlier one stays readable; the new version keeps any
resolution the one it replaces carried and settles every other standing entry; it replaces the standing decision, or the
latest open proposal when one replaces that decision; one standing as
another kind, or whose current entries disagree, is reported instead. A request body is at most
64 KiB.

## Certainty of the evidence by outcome

A certainty rating is a review decision whose subject ID is `certainty:SYNTHESIS`. It carries a
`certainty` object: how much confidence to place in the body of evidence for that synthesis's
outcome, with the method and version, the supporting studies, the starting level and its
reasons, each domain's judgement with its direction (`down`, `up` or `none`), the number of
levels it moves the rating, its reasons and evidence, the rating with the versioned rule that
produced it, the definition of each level and any stock phrases used in the report, the
evidence summary (studies, participants, relative and absolute effect), any change to the
method, and the study table edition it was made against. It lives in the same decision history
as the bias assessments, with the same proposals, corrections, disputes, resolutions and
checks: software can only propose a rating, a proposal reads **proposed, not checked** and
never counts, and a check counts only when a different person records it in a later entry.

To read every rating beside its synthesis, run `canary certainty RUN_KEY`, call
`GET /api/runs/{key}/certainty` or use the MCP tool `canary_review_certainty`. For each
synthesis the response gives:

- the current ratings, open proposals and earlier entries, with each reason or "No reason given
  by the review authors" when the authors recorded none.
- for GRADE with a recorded starting level, the level the starting level and the recorded steps
  reach, beside the rating with `differs` true where they disagree. The recorded rating stands.
- where the finding appears: the claims that state it (`claim_ids`) and the executive summary
  paragraphs that cite them (`summary_paragraphs`).
- `binding`: a supporting study that does not contribute to the synthesis (`study_left`), or a
  contributing study the rating does not name (`study_added`).
- `look_again`: study table editions that changed the synthesis, one of its results or a
  supporting study after the rating's edition, and `bias_changes` for a bias assessment of a
  supporting study that changed or is disputed.
- `dependents_to_recheck`: when an input changes, the rating is corrected, or its current
  entries disagree, the claims, summary paragraphs, evidence summary table, abstract and
  discussion that carry the finding. Canary flags them and changes nothing itself.

`unattached` lists ratings for a synthesis that is not in the review, and `unreadable` lists any
`certainty:` entry that cannot be read, with the reason.

No rating is derived from the auditor's uncertainty grades for claims or from the number of
papers: a review with claim grades and no certainty decision has no outcome rating. The claim
grade stays a separate judgement about one claim.

The response's `discussion` holds the review's discussion, a decision with subject ID
`discussion:review` carrying a `discussion` object: the interpretation with the other evidence
it is read against, the limitations the authors record, each marked `evidence` or `review`, and
the implications for practice, policy and research. Beside the recorded limitations it lists the
ones Canary can name, kept apart by where they lie: limitations of the evidence from the
domains each decided rating was rated down for and from studies at more than low risk of bias,
and limitations of the review from Canary's own record, such as records found but not
assessed, searches that did not run to completion and included reports Canary holds no text of.
When a rating is flagged, the discussion reads that it was recorded before the change. A certainty
rating or bias assessment decided after the discussion, or after the draft it accepts or edits was written, and not a
proposal or a rejection, flags it the same way, and
`changed_inputs` lists those entries; abstract item 10 then turns partial and shows the same note, citing
them.

`POST /api/runs/{key}/discussion/drafts` with an empty object asks Canary to draft the discussion
(MCP `canary_draft_discussion`). The draft draws only on the review's recorded certainty ratings and
bias assessments, the limitations Canary names, the executive summary and the claims. Each part names
the items it draws on in `cites`, by entry ID or saved-review path, and a draft that cites anything
else, has a part missing or of the wrong shape, or has a limitation with no text, is returned to the session once
and otherwise not proposed. A draft that finishes after a person decided the discussion, or after the ratings, assessments or limitations it
draws on changed, is not proposed either. A finished draft is recorded as a
`discussion:review` decision with status `proposed`, proposed by software Canary with its model and a
prompt reference, never the prompt text. It answers nothing until a person decides it. The call returns
a receipt at once; read it with `GET /api/runs/{key}/discussion/drafts/{draft_id}` (MCP
`canary_discussion_draft`): `status` is `pending`, `complete`, `failed` or `interrupted`, `edition` is the
edition it drew on, `inputs` counts what it was given, and `entry` is the proposal it recorded.
`canary discussion KEY --draft` requests a draft and waits for it, printing the receipt, and
`canary discussion KEY --read DRAFT_ID` reads one. Other clients, such as Galley for its review papers,
request a draft through the same action.

The PRISMA checklist answers items 15, 22 and 23 and adds each rating to the abstract's
limitations, from decided entries only. Abstract item 10 takes the decided discussion's interpretation and
its implications for practice, policy and future research; it is complete when both are recorded. The HTML report carries an evidence summary table with
the reasons beside each rating, each outcome's rating in full, and the discussion. Ratings and
the discussion are not part of the Resolvent export.

## Drafted assessments

`POST /api/runs/{key}/assessment-drafts` (MCP `canary_draft_assessment`) asks Canary to draft one assessment of a
finished review as a software proposal: `kind` `bias` with a study result's ID as `target` drafts a result-level RoB 2
assessment, and `kind` `missing_results` or `certainty` with a synthesis ID drafts its missing-results assessment or its
GRADE certainty rating. The session reads only the target's records (the study result and its study, or the synthesis
with its study results and studies, and for certainty the decided bias and missing-results assessments of those studies)
and the passages they cite, each by its ID, and writes the kind's own assessment object. A synthesis's studies are the ones
it names in `study_ids`, with any the study table does not hold listed under `not_in_table`; a missing-results draft must give such a
study the status unclear, with no records or outcomes. Canary sets the fields that bind it to its
target: the study and result, or the synthesis and its outcome, and the study-table edition; a missing-results draft
records no search and no access limits, since its session searches nothing. A draft that does not have the
kind's shape, or that has any location, in evidence, reasons or records, outside the input, that is not a valid decision of its kind, or, for a synthesis, that leaves out or adds a study, is
returned to the session once with every problem and otherwise not proposed; so is one that finishes after a person decided
its subject or after the records it drew on changed. A finished draft is recorded as a `proposed` decision on its subject,
under the subject's recorded name, proposed by software Canary with its model and a prompt reference, never the prompt
text. A bias draft uses a result's outcome name as its subject when an assessment is already recorded so. It counts
nowhere until a person accepts, edits or rejects it. The call returns a receipt at once; read it with
`GET /api/runs/{key}/assessment-drafts/{draft_id}` (MCP `canary_assessment_draft`): `status` is `pending`, `complete`,
`failed` or `interrupted`, with the `kind`, `target`, the `edition` it drew on and the `entry` it recorded. An unknown
target returns 404, a synthesis that names no studies 400, and a review that is not finished 409. While a draft for the
same target is being written, or a proposal on its subject awaits a decision, another is refused with 409 (`draft_running`
or `proposal_open`) before any session starts; starting a draft reserves its target, so simultaneous requests start one
session. The start's response always reads `pending`; once `GET .../assessment-drafts/{draft_id}` reads a draft
finished, its target is free of `draft_running`, though `proposal_open` still holds while its proposal awaits a decision. A draft that finishes after another proposal was recorded on its subject is not proposed. `GET /api/runs/{key}/assessment-drafts` (MCP `canary_assessment_drafts`) lists the drafts still being
written, and the dashboard follows them after a reload.

Drafts are made only on request. From the CLI, `canary assessments KEY --draft RESULT_ID`,
`canary missing-results KEY --draft SYNTHESIS_ID` and `canary certainty KEY --draft SYNTHESIS_ID` request one and wait,
printing the receipt, and `--read-draft DRAFT_ID` reads one. In the dashboard, each study result in the study table has a
button to draft its risk-of-bias assessment, and each synthesis has buttons to draft its missing-results assessment and
its certainty rating; the button shows the draft running and, when it was not made, why. A draft that finishes while
a form is open on the run appears once that form is saved or closed, so writing in progress is kept. An edit's evidence is
the locations of the edited assessment.

The methods appendix's reviewer roles list, under Drafted assessments, every accepted or edited risk-of-bias,
missing-results or certainty decision that software proposed and that still stands, naming the software with its model and prompt reference
and the person who decided it, and say that these drafts have not been tested, since no published evaluation covers them
yet.

In the dashboard, each open proposal of these three kinds, drafted by Canary or proposed by anyone else, shows as
proposed, not checked, with its proposer and three actions. Accept records the proposal as the named person's `accepted`
decision; Edit opens its assessment as JSON to change before saving it as `modified`; Reject asks why and records
`rejected`. Each replaces the proposal through `POST /api/runs/{key}/review-decisions` and keeps its `proposed_by`, so the
software stays named as the proposer.

## Findings and exact source reconstruction

A recorded claim check or exported source check can include `figure_equivalences`.
These calculations check arithmetic only. The auditor judges the meaning.
A timing must stand alone or be a distinct observation in a same-unit list.
An extra arm or overlapping membership in the cited paper prevents a two-arm sum.
Each entry gives the written `figure`, its zero-based `start` in Unicode code
points in the audited claim, the `calculation` and the cited `passage_ids`.
Two occurrences of the same figure can have different calculations. A check
can also list `uncited_figures` for unsupported occurrences. A result calculated as a ratio cannot supply a
percentage with the same digits. For an input without a unit, Canary infers
a percentage only when its own cited passages consistently give that number
as a percentage. If only a table heading gives the unit or the same number
appears with different units, the auditor judges the scale. A trailing percentage unit applies to a range such as “between 0.3 and 0.5%”
or a comma-separated list ending in “and” or “or”. A single comma or
conjunction leaves the first number’s unit to the auditor.
A confidence level such as `95% CI` supplies no unit to the preceding estimate.
If missing units or a nonlinear formula leave the scale uncertain, the auditor
judges the scale. The result must still reproduce from cited inputs. If any cited text
is unavailable, `figures_not_checked_passage_ids` lists the gaps and the
check reports no calculations. The claim snapshot hash covers the recorded
calculations when present. A stale source check omits them. After a contribution
correction the source check still describes the original audited claim.

`research.answer` is the researcher-facing graph. Follow these IDs:

```text
claim.evidence_ids → answer.evidence[].id
evidence.paragraph_id → answer.passages[].id
passage.source_id → answer.references[].id
```

Request `/api/runs/{key}/sources/{source_id}/context?paragraph_id=ID&scope=section`
to read the selected quotation inside its saved section/page. Use `scope=paper` for
the full saved readable paper. `offset_verified`, `text_complete`, `warning` and
binding issues stay visible. `local_file_url` retrieves the saved original; it never
substitutes an abstract when full text is missing. Resolve relative URLs against the
API origin, not the application's frontend origin. Source offsets address canonical
extracted Unicode text; PDF originals have their own content hash and page context.

New completed requests retain the research bundle and release working papers and
full text. `bundle.retention.mode` is `bundle_only`. When the verified compact
export exceeds 10 MiB, the export endpoint returns a manifest. Download its
numbered files with `?part=N` and verify the reassembled file against the
manifest. See [export and recovery](RESEARCH_BUNDLE.md#storage-contract-version-1).

The same bundle contains the dashboard projection and repeat settings. Source
context then returns
`scope: excerpts`, `text_complete: false`, `offset_verified: false` and no local
file link. Cited verbatim, source URLs, hashes and recorded offsets remain; full
original bytes are not part of this retention contract. Active requests and
historical full-workspace bundles still expose saved full-source context.

OpenAPI publishes the existing `GeneratedInvestigation`, `GeneratedClaim`,
`GeneratedEvidence`, `Gap`, `Residue`, `StudyResult`, `Contradiction`, `NextQuestion`,
`Freshness` and audit schemas. Current generation requires claim uncertainty and
freshness. Recorded API views also preserve legacy/incomplete values and provenance
failures; their looser recorded-record schemas do not silently repair old research.
Residue retains relevant material without a resolution requirement.

The log is `GET /api/log`: start/end, duration, papers, answer availability and token
accounting. Unknown values remain null. Input includes cached input; cached tokens
are a subset, not an additional charge to add to total input. Native output includes
reasoning where reported. The original usage receipts/profile remain in the bundle.

## MCP

Start the HTTP service first. Configure any stdio MCP client with:

```json
{"mcpServers":{"canary":{"command":"canary","args":["mcp"]}}}
```

Or run `canary mcp --port 8789`. The relay fetches `/openapi.json` at initialization;
its tool names/input/output schemas come from that live contract. It only calls HTTP:
it has no scientific worker, provider or artifact-file implementation. Calls return
structured JSON and preserve HTTP errors as tool errors. It does not start the service
or authenticate on initialization. Authentication tools return the native challenge;
a human completes login. Cancellation, compilation, question submission, inspection,
findings, source context, bundles, exports and usage use the same service actions.

The [official Python SDK's supported 1.x line](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)
preserves Canary's Python 3.10 support; the dependency is bounded below 2 because
[SDK 2 requires Python 3.11](https://py.sdk.modelcontextprotocol.io/). No model
inference or separate orchestration is introduced by the adapter.

## Another application or host

`CANARY_API_URL` selects an explicit HTTP(S) origin for CLI/MCP clients, otherwise
they use loopback and `--port`/`CANARY_RUNS_PORT`. The full origin takes precedence
over the loopback port. URL credentials, query strings and path prefixes are not
supported. Native workers are explicitly pointed at their owning service.

The API remains an owner-operated private service; this adds no hosted multi-user
account system. For backend-to-backend traffic using another Host authority, set
`CANARY_ALLOWED_HOSTS` on the service to the exact authorities, such as
`canary:8789`. Defaults remain loopback. Compose passes this setting through.

`GET /api/connection` (MCP: `canary_connection`) reports the service-host Codex
version, authentication method and resolved credential store. Login challenges are
excluded. `canary connect` reuses an existing login or starts API-owned sign-in;
only a stopped local service is bootstrapped. See [connection and authentication](AUTH.md).

For a separate browser frontend, set `CANARY_ALLOWED_ORIGINS`, for example
`http://localhost:3000`. CORS is opt-in, with exact origins and JSON preflight support.
Native login/status/logout do not receive cross-origin browser access; use the
CLI/service authentication flow. Host and origin configuration belong to the service,
not a submitted research declaration. Keep the deployment's access boundary private.

`tests/test_api_contract.py` exercises the real HTTP service and stdio MCP client:
compile → submit → findings → claim/evidence/passage → broader context → original
material, without reading the research filesystem in the client. Its science is
explicitly synthetic; the subsequent deployment proof records live research separately.

Question submissions also accept optional `research_state` (a JSON object, at most 10 MiB) and `continue_research` (boolean, default false), under `spec` or alongside `kind: question`. A true continuation flag requires a nonempty state. The API preserves the exact starting state; the CLI YAML declaration and MCP contract expose the same fields. See [continuation inputs](RESEARCH_BUNDLE.md#continue-from-supplied-research-state) for paper-coverage and unchanged-workflow semantics.

### PRISMA checklist

For a finished review, open **PRISMA** on the research overview. The checklist opens first in a new
browser tab with the same colour theme. Select
a status to filter the list. Expand an item to see the question in plain English.
The recorded passages, their sources and any missing answers appear together.
Item 2 shows all twelve abstract entries with their answers and groups unreported details under each entry. A path such as `/answer/question` refers to the saved
research view. An entry ID refers to the review’s decision history.

`canary checklist RUN_KEY` and `GET /api/runs/{key}/prisma/checklist` return
the same checklist as JSON. The corresponding agent action is
`canary_prisma_checklist`. Use `GET /api/runs/{key}/prisma/report` to read or
save the linked HTML report. The saved file includes the cited reviewer decisions and their evidence so readers can follow the links offline. Both views are generated from the saved review
and its latest decision edition.

Canary answers the elements its own records cover, each citing the record it comes from:
- the date each source was last searched, the registers searched and any citation search (6:1, 6:3, 6:8);
- who screened, checked and extracted, and the language model that did so with its evaluation (8:1, 8:5, 9:1, 9:3);
- the other variables sought and the effect measure for each outcome (10b:1, 12:1);
- how studies were grouped, data prepared and shown, and how each synthesis was computed or summarised (13a–13d);
- the record flow, who excluded records, and each report excluded after full-text review with its reason (16a:1, 16a:3, 16b:1);
- each included study's citation, and each result's group statistics, estimate, precision, source and any computed value
  (17:1, 19:1, 19:2, 19:4, 19:5); a continuous result's group statistics, for a
  mean difference, a standardised one or group means that are not a ratio, are complete only with each group's standard
  deviation;
- the studies behind each synthesis, its result, heterogeneity and direction (20a, 20b);
- the components of a missing-results tool and how risk of bias was assessed (14:2, abstract item 5).

An answer is complete only when the record covers everything the element asks; otherwise it is partial and says what is
not recorded. When the record is absent, an element that is not conditional stays missing and names the absent record,
with nothing to cite; an element that applies only in some reviews gets no such note. In the dashboard, an answer of
more than eight lines shows its first six, with the rest one click away; the HTML report shows every line.

The checklist's `links` field follows every piece of evidence a populated answer cites, in the main
and abstract checklists, against the edition named in `edition`. A path resolves into the saved
research view, a `/methods/` path into the methods appendix and a `/disclosures/` path to a
disclosure; an entry ID resolves to a decision in that edition, an item ID to a checklist item and a
passage ID to a passage of the saved sources. `checked` and `resolved` count them, `unresolved`
lists each one that does not resolve with its item, element and kind, and `unchecked` lists public
links and authors' statements, which lie outside the saved review. The dashboard and the HTML report
show the same counts and lists. Each new decision makes a new edition, and the check runs against it
when the checklist is next read.

`GET /api/runs/{key}/prisma/questions` lists the elements only an author can answer, in six groups:
background and framing (3, 4:2, 5:2–5:4), searches outside Canary (6:5–6:7, 6:9, 7:2–7:8), selection
and extraction outside Canary (8:2, 8:3, 8:8, 8:9, 9:2, 9:4–9:6), outcomes and data (10a:2–10a:4,
10b:2, 10b:3), tools, investigator contact and thresholds (11:5, 11:7, 12:2, 12:3, 14:3, 14:4, 14:6,
15:4, 15:7) and review updates (16a:2). Each element gives its requirement and current status, whether it
is conditional, the judgements it takes (`reported` and `partial`, and `not_used` for a conditional
element), the shared question it belongs to, and its current answers. Each answer is labelled
`Author`, `Canary record` or `Software proposal`, with the entry and person behind it. `shared` lists the
questions asked once for several elements: contacting investigators (8:2, 9:2, 11:7, 14:6, 15:7),
translation (8:3, 9:4), effect thresholds (12:2, 15:4) and new or adapted tools (11:5, 14:3, 14:4).
From the CLI, `canary checklist KEY --questions` lists them, and `canary checklist KEY --answer ELEMENT
--judgement JUDGEMENT --text TEXT --by NAME --role ROLE` records one answer, where `ELEMENT` is an element
such as `8:2` or a shared question such as `contact`; add `--evidence` for each record it cites and
`--replaces` to change an earlier answer. `canary checklist KEY --guided` goes through the shared questions
and then each unanswered element in a terminal, offering any prefill, and saves each answer as it is given:
press Enter to skip one or `q` to stop. The agent actions are `canary_prisma_questions` and `canary_record_prisma_answers`. An agent records an
answer only when the person gives it, and names that person in `by` as the one who decided.

Where Canary's own record suggests an answer, the element's `prefill` gives its `text`, the `evidence` it
comes from and its `source`: the rationale in the first protocol version, naming who wrote it (3:2); the
grouping and reason recorded for each synthesis (5:4); the recorded translation method (8:3, 9:4); the
protocol amendments that changed the outcomes (10a:3); and, when the review updates an earlier Canary run,
the reports and studies from that review and those newly found (16a:2). A prefill is a suggestion until a
person confirms it: send its text and evidence as that person's answer, and the answer cites its source.

`POST /api/runs/{key}/prisma/answers` records one person's answers in one edition. Send `request_id`
(no spaces or colons), `expected_last_entry`, `by` with the person's `name` and `role`, and `answers`,
each with `element` (one of the 42 listed by the questions, such as `8:2`), `judgement`, `text` and optional
`evidence` and `replaces`. Each answer
becomes a `prisma:ITEM:N` review decision decided by that person; without `evidence` it cites
`Author statement`. A prefill is never kept as the reason an element did not apply. The receipt gives the new `last_entry`, how many were `saved`, and a result for each
answer with its entries or the reason it was not recorded. An invalid answer is reported and the others
are saved. A stale `expected_last_entry` returns 409 and saves nothing, and resending the same request
returns the same receipt. Change an answer by naming its entry in `replaces`; the original stays readable.
Send `interface` as `dashboard`, `cli` or `mcp`: the interface the answers came through, kept with each
entry. `POST /api/runs/{key}/review-decisions` takes an optional `interface` too, and `canary decisions
KEY --submit FILE` and the dashboard's JSON import send `file_import`; the MCP server sends `mcp` itself,
so its tools do not ask for it. Each author passage in the checklist names its person (`by`) and
`interface`, `not_recorded` for a decision recorded before interfaces were kept, and the HTML report
names both beside each recorded decision.

To answer a shared question once, send `question` (`contact`, `translation`, `thresholds` or `tools`)
instead of `element`. Canary records the statement as a `prisma-question:NAME` decision, then a decision
for each element the question covers, citing that statement first. A shared question takes `not_used`
only when every element it covers is conditional, as translation and new or adapted tools are. To change
a shared answer, name the statement's entry in `replaces`: each element answer taken from it is corrected
with it, and the shared answer and its element answers are saved together or not at all.

Use an accepted review decision to supply an author’s answer. In `decision`,
use a subject ID of the form `prisma:24a:1` for the first essential element of
item 24a. Abstract subjects use the same convention, such as
`prisma:abstract-7:2`. Name the person who decided, give the answer in
`reason`, and identify the supporting records in `evidence`. Use `reported`
for an answer the author confirms covers the element, or `partial` for an
incomplete answer. The report attributes that assessment to the author.

Use `not_used` when the authors know a method was never used, and
`archive_missing` when the record is unavailable. For `inapplicable`, explain
which feature of the review question or design rules the element out. For
example, a review of polymer specimens has no human participants. A blank
field leaves the element missing. Correct an earlier declaration with
`replaces`; competing declarations stay visible until resolved.

#### Author documents

Many author answers are already written in a review's protocol, its registration record or a manuscript.
`POST /api/runs/{key}/documents` stores one for a run: send its `kind` (`protocol`, `registration` or
`manuscript`), its `file_name`, and either the `input_id` of a file uploaded to `/api/inputs` or the `text`
of a text or markdown file, in a body of at most 64 KiB (a larger body is refused with 413). A PDF is read for its text; any other file must be UTF-8 text or markdown. A document of up to 20 MiB is kept with its SHA-256 under the ID `KIND-` and the first
16 characters of that hash, so the same file uploaded again is the same document, and its text is split into
passages at blank lines, each with an ID such as `protocol-…-p0003` and its PDF page; a PDF's page markers give each
passage its page and are not passages themselves. A PDF with no text,
such as a scan, is refused as needing its text recognised, a PDF that cannot be parsed as unreadable, and a
text file with no words as having no text. `GET /api/runs/{key}/documents` lists a run's documents, with any whose
stored record cannot be read, or no longer matches the size and SHA-256 of its original bytes, under `unreadable` with the
reason; reading or proposing from such a document returns 500
with the code `unreadable_document`, and uploading the same file again rebuilds it. The research archive from
`GET /api/runs/{key}/bundle/archive` carries each readable document under `author-documents/ID/`, as its original
bytes and its record, so the passages an answer cites travel with it. Importing the unpacked archive through
`POST /api/runs/import` keeps each document whose bytes match its ID and whose record, passages included, is what
those bytes give, and names any other under
`documents_not_kept`.
`GET /api/runs/{key}/documents/{document_id}` returns one with its passages under `text`. From the CLI,
`canary documents KEY` lists them, `canary documents KEY --upload FILE --kind KIND` uploads one and
`--read DOCUMENT_ID` reads one; the MCP tools are `canary_author_documents`, `canary_author_document` and
`canary_upload_author_document`, which sends the text.

`POST /api/runs/{key}/documents/{document_id}/proposals` (MCP `canary_propose_document_answers`; CLI
`canary documents KEY --propose DOCUMENT_ID`, which waits) asks Canary to propose answers from one stored
document to the elements only an author answers that have neither an author's answer nor an open proposal; the run's
review must be finished, or the request is refused with 409.
It runs a model session that reads only the document's passages and those elements, and returns a receipt at
once; read it with `GET /api/runs/{key}/documents/{document_id}/proposals/{proposal_id}` (MCP
`canary_document_proposals`): `status` is `pending`, `complete`, `failed` or `interrupted`, `document` is the
document it reads, and any other document ID in the path returns 404; `edition` is the edition it drew on,
`entries` the proposals it recorded, `left_out` why each other answer in the reply was not proposed, and `note` why
there are none, including when everything the document
answers was answered or proposed while the session ran. Each answer is a
`prisma:ITEM:N` decision with status `proposed`, its judgement, its text as the reason and the passages it
rests on as evidence, proposed by software Canary with its model and a prompt reference, never the prompt
text. An answer without the answer's shape, or one that names an element not offered or already answered in the reply, a judgement the element does
not take, no text, or a passage that is not in the document is left out with its reason, and the session is asked
once to correct every such answer; the others are proposed. A reply none of whose answers can be proposed fails. An
element a person answers, or another session proposes, meanwhile is left out and named under `left_out`. In the
checklist, an accepted or edited proposal's answer names the person and the software that proposed it. A proposal
answers nothing until a person decides it: accept it by recording the same decision as `accepted` by that
person with `replaces` naming the proposal, edit it as `modified`, or reject it as `rejected`. Once an element has an
author's answer, its open proposals are no longer offered. An author's answer that names no entry, from any client and
including a shared question's answer for each of its elements, replaces the element's open proposal; each keeps the proposal's
`proposed_by`, which the questions list gives with every software proposal. A rejected
proposal stays in the history and leaves its element unanswered. Through `POST /api/runs/{key}/prisma/answers`, an
answer that `replaces` a software proposal keeps the software as its proposer and is recorded as `accepted` when its
judgement, text and evidence are the proposal's, or `modified` otherwise.

In the dashboard, the checklist's author panel lists the run's documents with a Propose answers button and uploads
a new one. Each proposal shows its text, judgement and the passages it cites, quoted with the file and passage
number, beside Accept, Edit and Reject; an accepted answer keeps quoting its passages.

#### Disclosures

Authors record what PRISMA items 24 to 27 ask them to disclose as review decisions with a subject ID
of the form `disclosure:FIELD`. The fields are `description`, `rationale`, `registration`, `protocol`, `amendments`,
`support`, `sponsor_roles`, `competing_interests`, `interest_management` and, for each kind of
material, `materials:forms`, `materials:extracted_data`, `materials:analysis_data`,
`materials:code` and `materials:other`. Put the statement in `reason` and each link or location in
`evidence`; an entry of `Author statement` attributes the statement and is not a location. The judgement says what kind of answer it is:

| Field | Judgement |
| --- | --- |
| `description`, `rationale` | `stated` |
| `registration` | `registered` or `unregistered` |
| `protocol` | `available` or `not_prepared` |
| `amendments`, `support`, `sponsor_roles`, `competing_interests`, `interest_management` | `stated` or `none` |
| each `materials:` field | `public`, `on_request` or `not_available` |

Canary refuses an unknown field or a judgement the field does not take with HTTP 400. Only an
HTTPS address on a public host counts as a public link. A local path, a private address or a
description is kept as a location readers cannot open, and a `public`, `available` or `registered`
answer without a public link is flagged. An `on_request` answer names its contact as an email address, in the statement or as a location,
or gives a public link such as a request form; without one it is flagged and item 27 stays partial.
Only an email address location is shown as the contact. Canary also reads what the review already supplied: the
declared registration, the protocol's rationale and each recorded protocol amendment with its
stage and reason. A compacted review saved before disclosures existed still reads the rationale and
amendments from its saved protocol; its declared registration appears under Protocol registration.
A saved declaration that cannot be read is named as such, and its registration is not shown as
unanswered.

The methods appendix lists every field in its **Disclosures** section, with where each statement
came from, and says how to record one. An unanswered field says so. Statements that disagree
are all shown. The checklist answers items 24a, 24b, 24c, 25, 26 and 27 from the same
disclosures; an unanswered field leaves its element missing. In the dashboard, **Review
decisions** has a form that records a disclosure through the same endpoint.

#### Abstract

The checklist fills the twelve abstract items from the same record as the methods appendix, so
their figures agree with it:

| Item | Answered from |
| --- | --- |
| 1 Title | The `description` disclosure and the recorded search and screening work, as below |
| 2 Objectives, 3 Eligibility | The review question and the eligibility rules in the plan |
| 4 Information sources | Each source searched and its last search date, from the search records |
| 6 Synthesis | Each recorded synthesis, its method and how results are displayed |
| 7 Included studies | The distinct-study count and subject totals, and the setting of each study result |
| 8 Results | The review summary; per synthesis, its studies and participants, primary summary estimate with its 95% interval, and the direction of the result |
| 9 Limitations | The review's caveats and selection limits |
| 11 Funding | The `support` disclosure |
| 12 Registration | The `registration` disclosure |

A total the record cannot settle stays open: when the distinct-study count is unknown, the
included studies and participants stay missing and the answer gives the reviewed paper count,
which is not a study count. The participant total also stays missing when a counted study, such as
one a reviewer split into its own study, has no subject total in the review. Studies that count
specimens, experiments, datasets or other units are listed apart as other units, never as
participants; a study with no recorded kind of subject leaves the participant total open. A statistical synthesis without a primary analysis says that no
summary estimate was recorded. When no synthesis combined results statistically, the
meta-analysis element is inapplicable. An unanswered funding or registration disclosure is
shown as such. Items 5 and 10 rely on author answers.

The response's `title` is the draft title: `text`, `description`, `systematic` and `unfinished`.
The draft is the authors' description; `text` is null until one is recorded. Canary adds the
systematic-review label, `DESCRIPTION: a systematic review`, and sets `systematic`, only when every
planned search finished, every additional source was searched in full, the number of records
after duplicates were removed is known and every one of them has an include or exclude decision,
every included report sought has a recorded outcome (an eligibility decision after full-text
review, or not retrieved, which the record flow reports as such), and the work
did not stop at a paper target, a time limit or a usage limit. A deferred record still awaits a
decision, and a report seen only as a preview has no eligibility decision, as in the record flow,
until a reviewer records one. Otherwise `unfinished` names
each step still open, such as a search that stopped after two pages, records awaiting a decision or
reports awaiting full-text review. The label
follows only the recorded work, so changing an evaluation score has no effect, and a resumed run
gains it once its work is complete.
For a compacted review whose saved appendix predates this record, Canary reads the search
progress from the saved review. Without a record flow, Canary cannot match decisions to the
retrieved records, so it never adds the label; it still reports the records found after removing
duplicates, the include and exclude decisions, deferred records and included records without a
full-text review. Items 1 and abstract 1 give the same answer. The methods appendix carries the search progress it
used as `planned`. The dashboard shows the draft above the counts, and the HTML report includes it.

The response's `availability` lists each kind of material from the disclosures, with its public
links and any other location given, and what the review bundle keeps: its verbatim passages,
how many sources carry a DOI or public link, and whether full papers were retained. A saved copy
of a paper is a local file and does not give readers public access. The dashboard shows this
under **Materials and what the bundle keeps**, and the HTML report includes it.

Current runs count unique candidate records and reviewed publications. The distinct-study count and participant totals come from the methods appendix and stay unknown until the record settles them. Reviewers can supply study and participant totals as attributed answers to abstract item 7. Ordinary coverage summaries show the totals recorded by the run. The checklist keeps all five units visible. A candidate record, a
report, a reviewed publication, an included study and a participant each
have a separate total. An absent total appears as unknown. Later author
statements about studies or participants appear beside the recorded counts
and link to the corresponding decision.

### Methods appendix

Open **PRISMA → Methods appendix** on the research overview, or run
`canary methods RUN_KEY`. The API serves the same sections at
`GET /api/runs/{key}/prisma/methods`; the downloaded archive's `methods-appendix.json`
holds the same appendix, decision history included. Each claim appears beside the passages
cited in the saved review. Reading the appendix makes no provider requests.

Each search round lists the terms as proposed, the protocol version that proposed them
and the request as Canary submitted it, with its filters and page limit. It gives the
matches the source reported, the records retrieved, the dates of the first and last
request and why the search stopped. A round that resumes an earlier one and a search that
repeats another's terms say so. A search is marked as added after earlier results were seen
only when a protocol amendment recorded after those results introduced it; a planned search
that first ran late is not.
Each screening decision names the searches and rounds that returned its record. A citation
search lists its anchors, its date, the records it examined and the leads it found, and a
record it listed says which anchors it cites.

The appendix's `records` field accounts for every retrieved record. It gives the rows the
searches returned, the unique records left after duplicates were merged and, for each record
Canary screened, fetched or read, its citation, the searches that returned it, how many of
those returns were duplicates, its screening decision with the time Canary first recorded it,
its retrieval attempts and its full-text decision. Records never touched are listed by ID in
`unscreened`; a screening decision or software suggestion recorded for one later moves it into
`records` without a citation and adds its entry to the screening section. Duplicate returns
count every return of a record, including repeats within one page; importing the same page
again does not add to them. Deferred records keep their decision. Each record's `final` decision names who made it:
the research session, software alone, or a person from the decision history, and whether a
person decided after a software suggestion. A software suggestion no one has decided yet is
shown as pending. When the current decisions disagree, `final` has no decision and lists the
disagreeing decisions. `retrieved_partial` is true when a search round's retrieved count is a
lower bound or missing, so the total is at least `retrieved`. The screening entries show the
same dates, retrieval outcomes and final decisions.

`excluded_after_reading` lists each report excluded after full-text review with its citation
and reason. `not_retrieved` lists reports that were sought but never retrieved, with the last
retrieval status and the number of attempts. `studies` counts included studies and their
reports separately for core evidence and background; a study is core evidence when any of its
reports is. The **Full-text outcomes** section of the appendix shows the same lists and counts.
A current `full-report:W123` decision in the decision history replaces the saved full-text
outcome when the appendix is read: `exclude` or `irrelevant` excludes the report with the
decision's reason and decider, `core` or `supporting` sets its role, and `include` keeps the
saved role or counts it as background. Disagreeing current decisions leave the report assessed
without a decision. The saved appendix is not changed.

The appendix's `flow` field counts records at each stage, rebuilt from the saved searches and
decisions each time the appendix is read, so a decision recorded later moves only the counts
it affects. `identification` gives the matches the sources reported, the records fetched,
the matches never fetched, the duplicates removed and the unique records; a count marked
partial is a lower bound. `not_fetched_bound` says whether the never-fetched count is exact,
a `lower` bound (some match counts are missing), an `upper` bound (the fetched count is a
lower bound) or `unknown` when both are incomplete. `screening` gives the records screened, those excluded with who
excluded them (`person`, `software` alone or the research `session`) and those awaiting
screening. `retrieval` gives the reports sought, those not retrieved, those awaiting
retrieval or full-text review and those fetched without a recorded screening decision; a fetch
attempt counts whatever the record's screening state. `eligibility` gives the reports assessed, excluded, left
without a decision and included, and `studies` the included studies by evidence role.
`cutoffs` lists each search round's last search, planned page limit and how it ended.
`screening.deferred` and `screening.disagreeing` count deferred records and records whose
current decisions disagree among those awaiting screening. `method` gives
the selection method requested and the one the research session recorded, `ended_by` as the
session recorded it (`complete`, `access`, `time`, `budget` or `paper_target`), any stop the
runtime recorded (`interrupted`: `budget` or `time`) and how many usage stops the session
resumed after (`budget_stops`). The **Record flow** section says what remained at that point. `table` lists every stage's rows (stage, label, value and whether the row is a side box), and
both the dashboard diagram and the **Record flow** section are drawn from it, so they agree at
each stage. `template` names the PRISMA 2020 flow diagram used: for a new or an updated review
with searches of databases and registers (`sources` counts each; ClinicalTrials.gov and OSF
are registers, other sources databases). In an updated review, a run that continues an earlier
one, `update` splits the included reports and studies into those from the earlier review and
those newly found; the study split is null while the distinct-study count is unknown. A source
kind is counted once any of its sources reported a match count, zero included. `differences` lists stages whose counts do not reconcile, such as more
screening decisions than unique records; while any remain, `final` is false and the flow is
shown as a draft.

The appendix's `reports` field keeps each report Canary read apart from its database record
and its study. For each report it gives the database record, the copy read (its address, the
record location it matches with that location's version and host, or that it matches none of
them, and the hashes of its file and text), the studies the report was matched to with each
match's status and basis, and, for a trial registry record, the registry's recruitment status.
**Reports and studies** lists the same, and names registry studies still under way. Each
quotation under **Claims and supporting passages** carries `document`, naming the copy it was
read from.

The appendix's `studies` field gives each study with every report matched to it: the report's
kind (registration, protocol, interim, primary, follow-up, secondary analysis or other), the
match status (confirmed, uncertain or disputed), its basis and the quoted passages. What a study
shares with another, such as participants or a dataset, is listed apart from the reports that
identify it. Investigations saved before 0.10.0 have no report kind; Canary still reads,
resumes and corrects them, and the appendix says the kind is not stated. A decision with subject ID `study-match:W123` records a person's resolution: its
judgement names the study the report belongs to, or `separate` to split it into its own study,
and its reason is kept. The current resolution is applied when the appendix is read, the report's
match becomes confirmed, and the study notes who resolved it, when, why and what the match was
before. Disagreeing current resolutions mark the match disputed.

`study_count` gives the number of distinct studies behind the included reports (those whose
full-text decision is core or supporting), or `null` with the reasons when any included report is
missing a study link, linked to more than one study, or has a disputed or unrecognized match
status. An uncertain match yields a provisional count, and `uncertain` lists each one beside it.
Canary recomputes the count whenever it serves the appendix, so a recorded resolution updates it,
and **Distinct studies** heads **Reports and studies**.

New coverage exports with recorded studies include the same summary shape under
`research.coverage.study_count`, based on the saved studies and all core or supporting
full-text decisions, including decisions for publications outside the reviewed-publication tally.
The legacy `research.coverage.independent_study_count` is an integer for confirmed distinct
studies and `null` for provisional or unknown counts. Read `study_count` for the
provisional value and its uncertainty, or the reasons the count is unknown. A confirmed
distinct-study count gives no count of independent experiments when cross-study reuse
is unknown. Older exports may contain the legacy field alone.

**Reviewer roles** names who or what screened the records, checked the full reports,
extracted data and assessed bias, and whether anyone tried to confirm missing data with
study authors. To record a person's part in one of these steps, submit a review decision
whose subject ID names the step and the item: `screening:W123`, `full-report:W123`,
`extraction:S1`, `bias:S1` ([with its assessment](#risk-of-bias-assessments)) or `author-contact:S1`. The appendix lists every decision
for that subject with who proposed, decided and checked it. Two reviewers who decide
the same subject independently keep separate entries. A decision that settles their
disagreement replaces one of them, and the appendix notes current decisions that
still disagree. A proposed replacement leaves the earlier decision current until
someone decides it, directly or by replacing the proposal. When the history records a step,
that step's summary points to the listed items instead of reporting the step as absent. Each decision says whether software made it, software suggested it
and a person decided, and whether a person or software checked it.

The appendix counts screening sessions. A run screened by its research session alone has
one, and its claim audit is not counted as a second. The decision history records who
decided, not in which session, so **Recorded screening decision-makers** separately counts
and names each person or tool that decided a `screening:` subject. Where two
reviewers decided the same subject separately, the appendix marks their independence
unknown, because the record does not say whether either saw the other's decision.

Under **Automation and checks**, each session gives its tool, version, model, reasoning
effort, prompt SHA-256 and the SHA-256 of the prompt template in `coverage_protocol.py`.
It says whether the session made decisions, checked claims or revised them, or, when it
stopped with an error or its round produced no accepted result, what it was asked to do.
Each audit and correction session is judged by its own round. The research session states
whether the audit checked all or some of its claims, whether only an earlier round did,
or whether none did. A recorded
translation method states that no published Canary evaluation has tested translation,
and names the evaluation cited for the research session.
