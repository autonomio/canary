# Changelog

## v0.10.0 on 3rd of December, 2026

- Add links between reports and studies. For each report Canary read, the methods appendix keeps the database record, the copy read (its address, the record location and version it matches, and the hashes of its file and text) and the study apart, and each quotation names the copy it came from. Ongoing trial registry studies are flagged. Each study lists its reports by kind, such as registration, interim report or follow-up, with the status and evidence for each match, and keeps shared participants or datasets separate from study identity. Recorded decisions can join a report to a study or split it off, with the earlier match and the reason kept; disagreeing decisions mark the match disputed. The distinct-study count stays unknown until every included report has a settled match, and `independent_study_count` follows the same count. The Record flow section and the dashboard diagram are drawn from one table, name the PRISMA 2020 template for a new or updated review, count databases and registers apart, separate earlier from newly found reports and studies in an updated review, and stay a draft while any stage does not reconcile.

## v0.9.0 on 2nd of December, 2026

- Add a record of each retrieved record's path through the review. The methods appendix records where each record was found, how many times it was returned, its dated screening decision, its retrieval attempts and its full-text decision, and names who made the final decision and whether software suggested it. A Full-text outcomes section lists reports excluded after full-text review with citations and reasons, reports sought but not retrieved, and included studies counted as core evidence or background. A Record flow section and a dashboard diagram count records at each stage from the saved searches and decisions, separating matches never fetched, duplicates, exclusions by people and by software, and records still awaiting a decision, and state each search's cut-off. A decision recorded later moves only the counts it affects.
- Add an opt-in mode that screens every retrieved record, with `canary ask --screen-all`, `retrieval.selection: screen_all` or the dashboard's Screen every record option. Screening continues past the paper target, resumes from the first record without a decision after a usage stop, and the appendix states the method requested and recorded, what ended the work and what remained.

## v0.8.0 on 2nd of December, 2026

- Add search execution and reviewer roles to the methods appendix. Each search round shows its source, the request as submitted, filters, page limit, totals, dates and how it ended, and whether the search was proposed in the original protocol or an amendment, continued an earlier round, repeated earlier terms or was added after results were seen. Registry, local and citation searches are included, and each screened record names the searches and rounds that found it. Readers can see who or what screened, checked, extracted and assessed each record, how many screening sessions ran, where recorded decisions disagree or were resolved, and where reviewer independence is unknown. Each automated step gives its tool version, model, reasoning effort and prompt template hash, and says whether software made, suggested or checked a decision.
- Fix methods appendix entries in the dashboard so each detail sits on its own line, times are readable and long request addresses fold.

## v0.7.0 on 30th of November, 2026

- Add evaluations of Canary against reference reviews. Each evaluation is frozen with its reference data and scoring rules before any run is scored. It records how many included studies Canary found and kept at screening, and how many study results it copied correctly, with denominators, 95% intervals, errors and limits. A review's methods appendix cites the published evaluation that tested its configuration, or states that the configuration has not been evaluated, and the citation opens the result in the dashboard. Evaluations are available from `canary evaluations`, `GET /api/evaluations` and MCP.

## v0.6.0 on 27th of November, 2026

- Add a study table. Readers can see which reports describe each study, how sure the match is and what each study measured, with every value linked to its passage and to the copy of the report it came from. Results follow the outcome definitions in the protocol, keep calculations reproducible and show missing results explicitly. Each edition of the table is kept, and claims that used a changed value are flagged. The research model names each planned outcome in words and Canary links it to the protocol. The table, its results, outcome definitions and editions are available from the dashboard, `canary studies` and `GET /api/runs/{key}/studies`.

## v0.5.0 on 27th of November, 2026

- Add dated review protocols. Canary saves the plan before it searches and records each amendment with its reason and timing. Readers can see what changed, who approved each version and whether the review was registered. The dated protocol downloads from the dashboard, CLI and API.

## v0.4.0 on 26th of November, 2026

- Add a methods appendix to the PRISMA dashboard. Readers can see which searches ran, why screening stopped and which passages support each claim. The appendix travels with the review archive.

## v0.3.0 on 26th of November, 2026

- Add a PRISMA checklist to finished reviews. Readers can find each recorded answer, see what is missing and trace author statements to the reviewer. The checklist is available in the dashboard, CLI and API and as a standalone HTML report.

## v0.2.0 on 26th of November, 2026

- Add a history of review decisions. Readers can see why a paper was included or excluded, who made the decision and what evidence they cited.
- Add access to earlier editions and corrections through the dashboard, CLI, HTTP API and MCP.
