# Changelog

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
