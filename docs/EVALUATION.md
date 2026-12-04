# Evaluation against reference reviews

An evaluation measures how often Canary finds the studies a published review included, keeps them at screening and copies their results correctly. Canary is scored against reference sets labelled by other people. The [code regression suite](../evalpack/README.md) is a separate check on Canary's own software.

## Reference sets

Each reference set is pinned by commit and file hash in a manifest shipped with Canary under `src/canary/evaluations/`. The manifest records the source, licence, how the labels were assembled, where to inspect them and the date the answers became public.

**Screening: SYNERGY+ 3.0.** The [SYNERGY+ dataset](https://github.com/asreview/synergy-dataset/tree/synergy_plus_v3.0) holds the records each published systematic review screened, keyed by OpenAlex work. `label_included` marks the records the review included after full-text screening. `label_abstract_included` marks the records that passed title and abstract screening, where the source data recorded that stage. The pin is tag `synergy_plus_v3.0` (commit `d6c46f3`), Dataverse doi:10.34894/DDCVCV version 3.0 and the `synergy-dataset==2.2` package. The labels are CC0.

| Review | Role | Records | Included | Search end | Field |
| --- | --- | ---: | ---: | --- | --- |
| Hanlon_2022 | development | 206 | 16 | 2021-04-08 | Frailty in rheumatoid arthritis |
| Abgaz_2023 | held out | 733 | 33 | 2021-10-28 | Monolith decomposition into microservices |
| Theobald_2021 | held out | 351 | 35 | 2021-01 | Self-regulated learning training |
| Toffalini_2021 | held out | 725 | 37 | 2020-06 | Dyslexia treatment |
| Tumkaya_2018 | held out | 721 | 52 | 2017-04-08 | Drosophila short-term memory genetics |

Included counts are the records marked `label_included = 1` in each label file, which is what is scored. Abgaz_2023's `metadata.json` states 34; its label file marks 33. Each held-out review is in the dataset's own test split, and each has title and abstract labels for every record. The development review is used to build and check the scorers; reported results use held-out reviews only.

**Extraction: Yun et al. 2024.** The [annotated RCT outcomes](https://github.com/hyesunyun/llm-meta-analysis/tree/1bc768d4d098c727c9866eeff909297c38a3e84c/evaluation/data) name a PubMed Central article, an outcome, an intervention and a comparator. They give events and group size per arm for binary outcomes, or mean, standard deviation and group size for continuous outcomes. Two annotators labelled each record independently and settled differences by consensus. Records marked `DEV` are for development and records marked `TEST` are held out. The records state no units or time points, so those fields are reported as unevaluated. The pin is commit `1bc768d`.

## Freezing an evaluation

An evaluation is frozen before any run is scored. `canary.evaluation.freeze` writes `freeze.json` once into the evaluation's folder and refuses to overwrite it. The freeze holds:

- its purpose, development or reported, and the reviews in scope; a reported evaluation accepts held-out reviews only;
- the full reference manifests, so a later manifest change leaves the frozen scope as it was;
- each review's search end date with the source it was taken from;
- the scoring rules below, and the rule for comparing conclusions between selection modes;
- the extraction split: `DEV` for development, `TEST` for reported evaluations.
- the language model and reasoning effort that pair differently worded extraction names, when one is used.

Freezing checks the local copy of each reference against its pinned hashes. The freeze carries a SHA-256 of its contents, and reading it back refuses a file edited after freezing.

## Scoring rules

**Screening.** Canary retains a record when it includes it at screening or selects it for full-text review. Against `label_included`, the score is how many studies the reference review finally included that Canary retained, out of those Canary retrieved. A record retained and later excluded after reading still counts as retained at screening. Against `label_abstract_included`, Canary's decisions are compared with the title and abstract decisions where the reference records them. A record Canary selected for full-text review passed title and abstract screening, because Canary records a selected record's later outcome in the same decision: `defer` when the report could not be obtained, `exclude` when the copy it read was ineligible. Deferred records and records without a decision are counted as unscreened. Rates carry a Wilson 95% interval.

**Retrieval.** Retrieval is measured against the studies the reference review included that were published on or before its search end date. SYNERGY+ records no search dates, so each manifest entry quotes the sentence in the review's methods section that gives the date, with its location. Theobald_2021 gives a month only, and Toffalini_2021 states the publication window it covered rather than the day it searched; a month-precision date keeps studies published in that month. Theobald_2021 and Tumkaya_2018 were read in an author manuscript and a preprint. A freeze takes these dates unless it is given others. A review without a documented date has no retrieval score. Included studies Canary found but could not obtain are reported apart from studies it never found.

**Extraction.** A Canary result is matched to a reference record by paper, then outcome, then arm, before any number is compared. Outcome and arm names match when they are equal after case folding and removing punctuation and repeated spaces. A reference record that matches more than one Canary result, or a Canary result that more than one reference record matches, is listed as ambiguous and not scored, including two comparisons drawn from one multi-arm result. Reference records repeating the same article, outcome, intervention and comparator are listed as duplicates and not scored. Events and group sizes agree when the integers are equal. Means agree within half a unit in the last decimal the reference reports. Standard deviations are not compared, because Canary records one value and one denominator per group. A reference record that no Canary result matches by name, on a paper Canary extracted results from, is put to the language model frozen with the evaluation. The model sees the reference record's outcome, intervention and comparator, and the outcome, unit, time point and group names of every Canary result on that paper, without any values. It pairs the record with one result and two of its groups, or with none, and gives a reason. A pairing is used only when that result is on the same paper and the two groups are different groups of it; a pairing never replaces a match by name. Every pairing is published with the model, reasoning effort and a hash of the prompt. Without a frozen model, differently worded names count as unmatched. A field the reference leaves empty is not scored, and a value Canary gives for it is listed. A value the reference gives and Canary omits is a missing value, counted apart from wrong values.

**Comparing selection modes.** Each run writes its own searches, so two runs of one review retrieve different records. The modes are compared on the studies the reference review included that both runs retrieved. Each run's retrieval is still scored on its own records, and included studies only one run retrieved are listed apart. The rule for what counts as a real difference to the review's answer is recorded in the freeze before either mode runs. By default it is `CONCLUSION_RULE`: screen-all makes a real difference only when it retains a study the reference review included that coverage-guided selection did not, and a screen-all synthesis using that study differs from the coverage-guided synthesis of the same comparison in direction or in statistical significance. Direction and significance come from the primary estimates on the analysis scale, where no effect is zero, when both syntheses record one; otherwise the directions the two syntheses state are compared and significance is not. A synthesis with no coverage-guided counterpart leaves the answer undetermined.

## Screening and retrieval scores

`canary.evaluation_screening.score` scores one run of one frozen review. It reads the decisions the run saved, which `run_record` collects from the bundle: the retrieved records in `candidates.jsonl`, the screening decisions and full-text selections in `paper-selection.json`, and the reports Canary could not obtain in `access.json`. Reference records are matched to retrieved records by OpenAlex work, then DOI.

- `retrieval`: found out of the included studies published on or before the search end date, listing each study found or missed and those Canary found but could not obtain. Studies published after the date, and studies whose publication date the reference does not record, are listed apart and left out of the rate. Without a search end date the status is `pending`.
- `screening`: retained out of the included studies this run retrieved, listing each retained, wrongly excluded and unscreened study with the decision, its reason and who made it.
- `abstract_screening`: agreement between Canary's title and abstract decision and the reference's, as four lists (both include, both exclude, and each disagreement), with the records left out because the reference has no label or Canary neither selected the record nor recorded include or exclude. A record selected for full-text review counts as included here.
- `outside_reference`: retrieved records the reference does not list, and those Canary retained.

Each score names the freeze and its hash, the selection mode and a hash of the saved decisions, so the figures can be recomputed from the same inputs. `compare` places two modes side by side when both were scored against the same freeze and review. It scores each mode on the included studies both runs retrieved, lists the studies only one mode retained and the included studies only one run retrieved, and counts the records each run retrieved alone. It stays `pending` until both modes have been scored. Its `conclusion` applies the frozen rule. Each screening score keeps the run's syntheses with the reference studies their results come from. Syntheses with the same outcome and comparison, ignoring case and spacing, are paired by name. The others, and name-matched pairs that lack an estimate on either side, are put to the frozen language model, which sees the outcome, comparison, method, effect measure and stated direction of each synthesis, without estimates. It names the coverage-guided counterpart or none, whether the comparison is in the same or reversed order, and whether the stated directions agree, with a reason. A reversed order flips the coverage-guided estimate before the signs are compared. `conclusion` lists each synthesis that uses a study only screen-all kept, how it was paired and compared, both values and whether direction and significance changed, and gives `material` as true, false or undetermined with a verdict. A verdict of no real difference names significance as agreeing only when every synthesis was compared by its estimates. It is `pending` when either run kept no syntheses.

## Extraction scores

`canary.evaluation_extraction.score` compares a run's study results with the frozen split of the extraction reference. `run_results` reads them from the bundle's `answer.json`: each result's papers (by reference ID, DOI, OpenAlex work and any PubMed Central identifier in its URL or local file name), its outcome, unit, time point and groups, where each group's name is the study's group description.

The papers a run read are those it obtained and recorded a full-paper review of in `paper-selection.json`, whether or not it extracted any result from them, together with the papers its results name. `papers_read` gives their identifiers by reference ID, DOI, OpenAlex work and PubMed Central identifier, taken from the saved references and download receipts. Only reference records on papers the run read are scored; the rest are counted as `not_read`. Duplicates and ambiguous matches are listed and left out. Each remaining reference record is matched when one Canary result on the same paper has the same outcome and a group named for each arm. `results.matched` is that count with a Wilson interval, and each unmatched record is listed with its reason: `paper` when Canary read the paper and extracted no result from it, `outcome` when no result on the paper has that outcome, and `arm` when no result names both arms. Given `judged`, the pairings a language model returned, a record still unmatched by name takes its pairing when the pairing names a result on the same paper and two different groups of it. `results.matched_by` counts matches by name and by the model, and `judged` lists every pairing with the names it joined, its reason and whether it was used. An unmatched record the model was asked about carries the model's reason. `canary.evaluation_matching` builds one request per paper and runs the frozen model in an isolated read-only Codex session; `evaluation_results.record` uses it when the freeze names a model.

For matched records, `fields` gives agreements, wrong values, missing values and values the reference leaves empty, by field: events and group size for binary outcomes, mean and group size for continuous ones. Canary's group value is compared with events or the mean, and its denominator with the group size. Every result other than an agreement is listed with the reference record, the Canary result and group, both values and the passages behind Canary's value. A unit or time point is compared only when the reference records one; otherwise it is listed under `unevaluated` with the reason. The reference's standard deviations are also listed there, because Canary's study table records one value and one denominator per group.

## Results

`canary.evaluation_results.record` scores a set of runs against one freeze and saves the result once as `results/EV-<hash>.json` in the evaluation's folder. The identifier is the first 12 characters of the SHA-256 of the result, and the file also carries the full hash. A result records:

- the freeze, the reference sets with their versions and commits, and the scope: purpose, reviews, selection modes and extraction split;
- the configuration tested: tool and version, model, reasoning effort, prompt template (the SHA-256 of `coverage_protocol.py`), the other engine sources, the Python version and the dependency lock, each from `compile-report.json`, plus each run's saved prompt hash and the installed Canary version;
- the screening, retrieval and extraction scores, and the mode comparison for each review;
- the disagreements (wrongly excluded studies, title and abstract disagreements, wrong and missing extracted values), resolutions, unresolved cases (unscreened studies, ambiguous matches, duplicate reference records, unmatched results) and records Canary retained that the reference does not list;
- its limits: unevaluated fields, pending retrievals and comparisons, and when each answer became public.

A finished run keeps a single `resolvent.json` and releases its working files. Before the release, Canary stores in that file the screening record, the study results, the papers the run read and the research configuration exactly as the scorers read them, so a finished run scores the same as it did before release. A run released before it kept these inputs is refused for scoring.

Runs with different configurations are refused; each configuration gets its own result. A published result is committed under `src/canary/evaluations/results/` and read from `https://github.com/autonomio/canary/blob/main/src/canary/evaluations/results/<id>.json`. Canary refuses a shipped result whose contents no longer match its identifier and hash. `GET /api/evaluations` lists the results with their headline figures, `GET /api/evaluations/{evaluation_id}` returns one in full, and `canary evaluations [ID]` and the MCP tools `canary_evaluations` and `canary_evaluation` read the same routes.

The methods appendix cites every reported result whose research configuration matches the review's, newest first, and names any of the other engine sources, Python version or dependency lock that differ from each. A result keeps the scope it was recorded with; when the model, prompt template or tool changes, the appendix states "This configuration has not been evaluated." and names what changed. Development results are never cited. A finished review's appendix is saved when the run ends, so Canary restates its evaluation from the research settings the run kept each time the appendix is read; a result published after the run is cited too.

In the dashboard, the citation opens the result inside the review's PRISMA view, at `#research/<key>/evaluation/<id>`. The view shows what was tested, the reference data and its versions, the Canary version and engine, model, reasoning effort, prompt hashes and evaluation ID, each rate with its denominator and 95% interval, each review's search end date with the source it was taken from, the reference results on papers the run read and on papers it did not read, the records Canary retained that the reference does not list, the errors and unresolved cases, and the limits.

## Keeping the answers out of the run

`canary.evaluation.isolation` lists the ways reference answers could reach a run:

- `reference_reachable`: a local reference copy sits inside the run's workspace or Canary's data root;
- `reference_file_in_run`: a workspace file is byte-identical to a pinned reference file;
- `reference_labels_in_run`: a workspace text file carries the reference's label columns as a CSV or TSV header or a JSON key, such as `label_included,` or `"intervention_events":`;
- `answer_in_input`: a run input (`research.yaml`, `run-spec.json`, `compile-report.json`) names a record the reference included or passed at screening, by OpenAlex work, DOI or PubMed Central identifier.

Records Canary retrieves itself name included studies by design, so they are not checked for identifiers. The identifiers are read only from reference files that still match the hashes frozen with the evaluation; a changed file stops the check.

## Exposure to model training data

Each published review lists its included studies, so those answers are public from the review's publication date: Tumkaya_2018 from 2018-08-02, Toffalini_2021 from 2021-03-10, Theobald_2021 from 2021-05-15, Hanlon_2022 from 2022-09-20 and Abgaz_2023 from 2023-06-23. The pinned SYNERGY+ label files date from 2026-08-27 at the latest. The Yun et al. annotation file is public from its first commit on 2024-03-18. These dates establish when the answers became public. They cannot establish whether a model saw them during training.
