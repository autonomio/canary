# PRISMA pilot, 6 December 2026

The PRISMA pilot is the whole-review acceptance of [issue #217](https://github.com/autonomio/canary/issues/217): one saved review read end to end through the API, with each part of the report traced to the record behind it. The dated checklist it produced is [`validation/prisma-pilot-20261206.json`](../validation/prisma-pilot-20261206.json), and [`tests/test_whole_review.py`](../tests/test_whole_review.py) runs every check offline.

## The saved review

The pilot review is the [Romyasamit et al. 2026](https://doi.org/10.3390/life16091409) meta-analysis of six trials of synbiotics added to *Helicobacter pylori* eradication therapy, saved as [the acceptance fixture](../tests/romyasamit_review.py). It holds the review authors' own judgements, recorded as their decisions:
- a RoB 2 assessment of the intention-to-treat result of each of the six trials;
- a publication-bias judgement and a GRADE rating for ITT eradication (six trials) and for overall adverse events (three trials).

Each trial's result comes from the review's forest plots. Canary holds the text of four of the trials, under CC BY. For Islek and Shafaghi it records that the report was read by people and that Canary holds no text of it.

The test reads the checklist, the methods appendix, the HTML report, the three kinds of assessment, the syntheses and the research view through the API, and checks each response against its published schema and MCP tool. The CLI prints the same checklist the API returns.

## What the pilot checks

- **Assessments.** Every assessment leads to its method, the review passage it cites and the recorded decision behind it. Each synthesis leads to its studies, and each study to its results for that outcome. The ITT rating leads to claim C2, which states the finding in the executive summary. A software proposal stays "proposed, not checked" and is counted apart. Reports Canary holds no text of stay listed as study table issues.
- **Checklist citations.** Every piece of evidence a populated checklist answer cites resolves against the edition the checklist names. That covers fields of the saved review, sections of the methods appendix, disclosures, other checklist items, recorded decisions and source passages. All 140 resolved. Correcting one RoB 2 assessment produces a new edition: the checklist then cites the correction, and the earlier edition still resolves with the original. A deliberately broken citation is listed as unresolved, in the checklist response, the dashboard and the HTML report.
- **Decisions, compaction and the flow.** A synthetic run with twelve search returns records two screening decisions, is compacted, and has one decision amended. Both editions stay readable, the source evidence is unchanged, and the record flow rebuilt offline from the downloaded archive matches the one the API serves. The Resolvent contribution is byte-for-byte the same before and after the amendment, and compaction leaves its sources, claims and evidence unchanged.
- **Cancelled and older runs.** A cancelled run and an older compacted run without session records each serve their evidence, methods appendix and checklist.
- **Shared definitions.** One outcome's unit, time point and effect measure run from the protocol through the study table to an imported analysis. Changing the import's time point is reported as a mismatch.
- **Unfinished work.** An interrupted query and unfinished screening each withhold the systematic-review label and name the unfinished step. A completed run earns the label.
- **Screening and extraction.** [`EV-dcd68a5b48ba`](../src/canary/evaluations/results/EV-dcd68a5b48ba.json) compares coverage-guided and screen-all selection on the same Theobald 2021 records. The comparison uses a rule frozen before either run, and scores extraction separately against Yun et al. 2024. The test checks the following:
  - the freeze came first;
  - the result names Canary 0.11.0 and the model configuration it tested;
  - each denominator and each unresolved case is present;
  - the limits include "The comparison of selection modes covers one review, Theobald_2021." The dashboard and the methods appendix show that line from the result's recorded scope.
- **Evaluation citations.** A Canary run on the configuration `EV-dcd68a5b48ba` tested cites it in the methods appendix. A run on a different model states "This configuration has not been evaluated." and names what differs. The Romyasamit review records no research configuration and cites no evaluation.

The same checks ran on 6 December 2026 against a running Canary service, through HTTP, the CLI and MCP, with the dashboard checked in a browser. Copies of the two Theobald 2021 runs scored in `EV-dcd68a5b48ba` were imported too. Their methods appendices cite it with the single-review limit, and their checklists resolve 3,022 and 2,098 citations, with none unresolved.

## Remaining limitations

- The imported-analysis mismatch and the unfinished runs are checked offline only. The API refuses analysis imports into adopted runs, and the interrupted and unfinished cases are built from saved records rather than served runs.
- The two 2 November runs ([registry sources](../validation/optional-sources-20261102.json), [with the patent source](../validation/optional-sources-epo-20261102.json)) are kept as receipts of their settings. Their bundles are unavailable, so their reports cannot be re-rendered.
- `EV-dcd68a5b48ba` compares the selection modes on one review, Theobald 2021, with one configuration: Codex CLI 0.164.0, gpt-6.1-sol at xhigh, Canary 0.11.0. It records no Git revision. Runs started from now on record the revision they started from, and results recorded from now on name it beside the revision that scored them. Extraction is scored on 20 of the 110 TEST articles, with units, time points and standard deviations unevaluated; the runs it scored predate group standard deviations, which the study table records from 0.20.0 ([#372](https://github.com/autonomio/canary/issues/372)).
- Most bias judgements in the reference review have no stated reason: 26 of the 30 RoB 2 domain judgements and 5 of the 6 overall judgements. Canary shows "No reason given by the review authors" for each.
- Independent human assessment of the review's scientific quality is deferred.
- The four open questions on who makes the judgement calls for study bias, combining studies, missing results and certainty are undecided ([#371](https://github.com/autonomio/canary/issues/371)). Every assessment in the pilot is the review authors' published judgement, recorded once, and no second person checked any of them in Canary.
- Most checklist items are missing or partial: 4 complete, 15 partial and 35 missing. The Romyasamit review was never a Canary run, so it holds no disclosures, search records, screening ledger, data extraction or statistical synthesis run by Canary. Its trial results come from the review's forest plots, and Canary holds no text of two of the six trials.

## Recording a review for the checklist

Authors complete the checklist by recording decisions with `POST /api/runs/{key}/review-decisions`, `canary decisions KEY --submit FILE` or the MCP tool `canary_record_review_decision`. Each decision names the person who made it, and software can only propose one.
- **Disclosures** answer items 24 to 27 and the abstract's funding and registration, as `disclosure:` decisions: the review description and rationale, registration, protocol location, amendments, support and the funders' roles, competing interests and how they were managed, and where the forms, data, code and other materials can be found.
- **Screening and full-report decisions**, as `screening:` and `full-report:` decisions, complete the record flow in the [methods appendix](RESEARCH_BUNDLE.md).
- **Assessments** answer items 11, 14, 15 and 18 to 23: `bias:` for each included study or result, `missing:` for each synthesis, `certainty:` for each outcome, and `discussion:review` for the interpretation, limitations and implications. Canary can draft the discussion as a proposal citing only recorded material (`POST /api/runs/{key}/discussion/drafts`); it answers 23a–23d and abstract item 10 only once a person accepts or edits it. The [API reference](API.md) gives each schema.
- **Checklist answers** an author states directly are `prisma:` decisions naming the item and element, such as `prisma:24a:1`. The 42 elements only an author can answer are listed by `GET /api/runs/{key}/prisma/questions` and answered with `POST /api/runs/{key}/prisma/answers`, in the dashboard checklist, with `canary checklist KEY --answer` or `--guided`, or through MCP, with no data file.

Read `GET /api/runs/{key}/prisma/checklist` afterwards. Its `links` field lists any citation that does not resolve against the current edition. The HTML report at `GET /api/runs/{key}/prisma/report` is the document to share.
