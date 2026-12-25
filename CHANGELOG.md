# Changelog

## v0.37.2 on 25th of December, 2026

- Fix a quantity taken from the claim's wording being anchored when no passage the claim cites states it: each dose, duration, age or sample size the claim states is sent only where a passage cited by the claim's study results, or by their studies' population, setting or groups, writes it in its unit or one it converts to, as 14 days writes 2 weeks and 25/75 mg writes 25 mg and 75 mg, a sample size wherever the whole number is written without a unit or a count of something other than people after it, as in n = 279 or 52 trial participants but not 52 full publications, and one counted in trials only where the passage writes that many trials; otherwise it is sent as `unreported` and listed as `quantity_not_in_source`, like any number no source gives. A passage only another claim cites never counts, as "0.9% saline" is unstated for a claim whose passages say only "normal saline".
- Fix a quantity a person recorded being sent as `unreported` when no passage states it: it is sent as recorded and listed as `quantity_not_in_source` with `sent` as `as_recorded`, and the dashboard says so.
- Fix a confidence level counting as stated by a result's outcome or precision text that cites no passage: that text counts only where the field cites a passage that can be read, as for quantities.

## v0.37.1 on 25th of December, 2026

- Fix a retained run's rebuilt envelopes sending a field left null as not recorded where edition 1 sent it as `not_applicable`: retention removes `investigation-schema.json`, which every build read the answer from. Sealing now records it in the bundle manifest as `null_applies`, and every build reads it there. A retained run sealed before the record is read from the SHA-256 its sealed inventory holds for that file, matched against every schema file Canary has written in `INVESTIGATION_SCHEMA_FILES`: a released schema means null applies, any other does not. A run whose hash matches none or is not text, or whose sealed inventory is not a list, is refused a rebuild with 409 `investigation_schema_unknown` and the reason; a retained run whose sealed manifest is missing or unreadable fails when the run is read, as before. An edition built for either carries the builder failure. A recorded `null_applies` that is not a boolean is not served and does not count.

## v0.37.0 on 23rd of December, 2026

- Add `allocation` to each study's characteristics in the investigation schema, with its basis and passages: `randomised`, `non_randomised`, `unclear`, or `randomised_trials_only` for a systematic review whose every pooled study is a randomised trial; and `compares_randomised_arms` (`yes`, `no` or `unclear`, null for a result that compares no groups) to each study result. Arms compared within a subgroup are `yes`; groups formed after randomisation, as by treatment received, response or adherence, are `no`. An allocation's passages are checked and listed with the study's passages; an `unclear` one may cite none, and a malformed one (not an allocation value with a text basis and a list of passage IDs) is exported without its value, read as `unclear` and listed as `malformed_allocation`. Both can be corrected, with `allocation` and `arms` correction kinds, and added to a record saved before them, `compares_randomised_arms` also as null.
- Add `design` to each claim of an envelope set: the studies the claim names with their allocation and where Canary read it, and the results with whether they compare randomised arms. The dashboard shows it as Randomisation on each claim envelope, each study's allocation in the study table and each result's randomised arms, each with its Correct control.
- Add `method_metadata.claim_envelopes.relations` to each 1.4 or later contribution edition and to `sent` in the API contract: by contribution claim ID, the relation the model recorded where the envelope sends `comparative` instead, kept for an envelope carried from the previous edition. The dashboard names those claims where it says what the edition sends.
- Fix a causal relation being sent for a comparison that is not randomised: a model's `causal` relation for a group-comparison value, or a claim whose scope names a comparator, is sent only when every study the claim names is randomised (a review only if `randomised_trials_only`) and every result it rests on compares randomised arms, whatever the result's direction or significance; otherwise it is sent as `comparative` and listed as `relation_not_randomised` with the studies and results that are not randomised. The claim names every study of its syntheses and its cited results, and a cited result Canary cannot find counts as unclear. A study recorded before `allocation` is judged by its design text, read by what it says about the assignment itself: a negation of it is `non_randomised`; quasi-random allocation (alternation, date of birth, record number), a doubt attached to it, an observational design, groups formed after randomisation, or a review that names any design besides randomised trials is `unclear`; a mention that is undescribed, negated or of another study does not count; and punctuation never changes the reading. A person's relation is sent as recorded.
- Fix an envelope set being stored or imported when its edition records other relations than the set lists, sends another relation than the set's envelope asserts, or lists a `relation_not_randomised` that disagrees with that envelope: `keep_envelopes` and an import's `check_sets` refuse it, and edition 1 is then stored without its sealed set. A malformed `relations` or `graded` in the previous edition no longer stops a failed build from keeping its envelopes.
- Change the scorer's prompt so that the relation is judged against the design: causal for a comparison of randomised arms in randomised studies is not a strengthening, whatever the result's direction. Each scored row gives the scorer the claim's `design`.

## v0.36.5 on 22nd of December, 2026

- Fix a confidence interval's level being sent when no source states it: a study result's recorded level is sent only when the result's own outcome or precision text, or a passage it cites, writes it as a confidence level, as in "LSM difference (95% CI)", "95 percent confidence interval" or "CI (95%)"; otherwise it is sent as `unreported` and listed as `level_not_in_source`, and an effect estimate's interval level likewise as `estimate_level_not_in_source`. A bound is never read as the level, as in "90% CI 95% to 99%"; a recorded 95.0 is written by 95%; a passage a correction replaced no longer vouches for a result, for the level, p-value, scale and reported-value checks alike. "CI = confidence interval" or "95% of participants" states no level, and the fi ligature PDF text keeps is read as fi.
- Drop the run's own publication count from the measurement when the claim names the inspection without an article at the start of the statement or a clause, as in ", inspection of 55 selected full publications supports" (`describes the run`); the count must be of selected, full, included or like publications, so "inspection of 40 records revealed 3 errors" still counts.

## v0.36.4 on 21st of December, 2026

- Fix one faulty record withholding every claim of a run: a study result whose field cites a passage of an undeclared reference, cites an unknown passage or reference, or has no passage now withholds only the claims linking the result and those a synthesis using it lists, so the 19 audit-supported claims of a run like the sumatriptan decision run are served and only the claim on the faulty result is withheld.
- Apply the same rule to every mechanical record check: an evidence item citing an unknown passage or premise claim, a source whose hash differs, a passage without a committed source, a duplicated claim, evidence, result or claim link ID (every record sharing it), and a faulty claim link withhold only the claims that depend on that record; a contradiction, gap, residue or next question naming an unknown record withholds nothing and is listed in `verification.run_issues`; a check that names no record still withholds every claim.
- Withhold, when a stopped session changed protected inputs without verified restoration, only the claims bound to the changed sources, through their evidence, study results, dependency links, syntheses or an audit check that inspected the source, and leave the evidence and study results read from those sources out of the active output, so a coupling or gap citing them cannot break the Resolvent export; a source is changed only when its original, canonical text, `passages/<id>.jsonl` or `download-receipts/<id>.json` changed, and a change to any other path, such as `texts/W2.selection.json`, withholds every claim; record the rule as `verification.changed_inputs_rule: dependent_claims` with `changed_inputs_traced`, and keep the rule that withheld every claim for runs finalized before it; a payload that keeps a claim bound to a changed source active, or whose recorded rule or trace differs from its changed inputs, is refused.
- Show on the dashboard and in exports whether changed inputs withheld the claims bound to them or every claim.

## v0.36.3 on 21st of December, 2026

- Have the scorer judge scope against the claim's own words: a score is `strengthened` only when the scope the envelope asserts states more than the claim's statement says, so a claim broader than its evidence is no longer marked as an envelope error; the scorer prompt and its SHA-256 change, so a setup naming the old prompt must be replaced.
- Return `scoring_refused` from `GET /api/runs/{key}/measurement`, why the service would refuse to run the scorer a started setup names, such as an older prompt or a newer edition; the dashboard shows it, hides the scoring button and offers the form that records a new setup in place of the old one.
- Drop, in the measurement, the run's own publication counts written as "the coverage-guided inspection of 52 relevant full publications" or "this 52-publication review" (`describes the run`), a year after "online" inside a citation's brackets or after "published online" (`publication year`), and a number inside a trial or review registration identifier written in a format the study table accepts for its registry, as `NCT01234567`, `NCT:01234567`, `EudraCT 2020-000123-45` or `PROSPERO CRD: 420251009838` (`registration code`); a registry name inside another word, as `ALBUMIN-5%`, before numbers outside its format, as "NCT 15/30", or before a value with a percent sign, decimal or unit, as "NTR:100%", drops nothing.
- List in `unreadable_decisions` a score that names no measured row, instead of leaving it out unseen: a number the drop rules now drop, with the reason, a claim whose ID several claims share, or a number the claims do not write; several standing scores on such a number are still listed in `standing_conflicts`.

## v0.36.2 on 21st of December, 2026

- Fix a study-table finding that names claims withholding every claim that relies on its records: it now withholds only the claims it names, and keeps the evidence and study results any other claim links, including a study result a surviving derived comparison relies on through a combined synthesis; a mechanical study accounting issue is still traced to every claim relying on its records, and an audit finding that names no current claim stays a run finding.
- Check under the named rule that a payload serves every claim the rule allows, whether or not premise audits ran, so a payload relabelled to the rule after being finalized under the trace is refused.
- Record the rule on each audit as `study_accounting_rule: named_claims`, copied to the run's `verification.study_accounting_rule`; an audit bound before 0.36.2, a correction checkpoint or continuation resting on one, and earlier audits whose summaries are reused keep the rule that traced every finding, so recorded runs still verify, and a payload whose recorded rule differs from its final audit's is refused.
- Fix a withheld claim taking a pooled study result out of the active output while a derived comparison stating the pooled result stays, for audits bound from 0.36.2.
- Show on the dashboard which rule withheld claims for each run's study accounting findings.

## v0.36.1 on 19th of December, 2026

- Fix a restart refused right after a session finishes: a session now gives up its claim in the same step that writes its final status, so once a measurement scoring session or an assessment draft reads finished, starting the same one again no longer answers 409 `scoring_running` or `draft_running`; a draft whose proposal awaits a decision still answers `proposal_open`.
- Fix a session's start response reading finished while its claim was still held: the response is now the receipt written at the start, so it always reads `pending`, and only the session's own receipt reports it finished.

## v0.36.0 on 19th of December, 2026

- Take a claim's value from the own study result whose outcome numbers it writes when it rests on several of its own results, with no synthesis or one that records no statistics: the result whose estimate, interval, group values, counts, spreads or value fields the claim writes most, with their signs, gives the value, its interval and test as a single result does, and the claim lists `own_result_chosen`; a result competes only when the claim writes two or more places of its numbers, so one coincidental number such as "51 publications", "p < 0.05", a lone interval bound or an age never picks it, each place counts once, a dose, an age, a confidence level or a p-value never counts, a result whose estimate the claim writes on its own outside a range outweighs interval bounds, a tie or an unwritten sign picks none, and none is picked when people recorded the claim's assertion, so the value stays unknown as before.
- Judge the measurement on the numbers the envelopes anchor: envelope and Values errors are both counted on anchored numbers, the margin is 1% of the anchored numbers, the agreeing anchored and unanchored rows are drawn and weighted apart, `agreeing_weights` replacing `agreeing_weight`, and coverage, `anchored` beside `values_covered`, is reported and no longer a pass condition; `values_check` says that a pass retires the Values check for the anchored numbers only and keeps it running on the rest, and estimates its errors on the unanchored numbers, which judge nothing; the dashboard says when the envelopes anchor no number and so judge nothing.
- Show the new pass rule, the Values check's reach and the chosen own result on the dashboard.

## v0.35.0 on 19th of December, 2026

- Send new contribution editions under Resolvent contribution protocol 1.6, pinned to Resolvent `d7b5c1f` (core 1.25.0), which CI also checks every contribution against; 1.4 and 1.5 editions keep the revisions they were recorded and sealed under, and a sealed 1.6 edition 1 is read as 1.6.
- Keep the span of a value written with a leading point or trailing zeros, as `.046`, `.107`, `995.20` or `95.0`, as 1.6 reads it: the same sign and an equal value, so "995.20" never anchors 9952 and ".107" never anchors -0.107.
- Send a study result's confidence level as a number with its span when the claim writes it once before `% CI` or `% confidence interval`, as in `98.6% CI`; a recorded level not above 0 and at most 100 is sent as unknown and listed as `level_out_of_range`.
- Add each `scale` the claim names to the outcome, as "0–10 visual analogue pain scores" or "an objective pain scale (0–10)", with its ends' signed values and spans and its name, only when a linked result's outcome, units or a passage it cites writes a range with the same values; otherwise it is listed as `scale_not_in_result`, and a reversed range as `scale_reversed`.
- Send a `reported_values` value for a claim that says, without negating it, that its sources give one quantity inconsistently, as Freedman's printed 24.0% beside a 75/314 count that rounds to 23.9%, or Seol's 40% in the full results against 48% in the abstract: each value with its sign, place, unit and basis, sent only when a passage the claim's results cite writes the same signed value, or for a calculated value, sent once and placed where the claim names its place, writes its count and the count gives it; otherwise the value is unknown, each failure is listed and so is `reported_values_not_sent`. An assertion people's decisions set or a pooled synthesis value is never replaced.
- Count scale ends, written levels and reported values as stated parts in the measurement, so each is anchored where the claim writes it.
- Show each scale, written level and reported value on the dashboard, and word each new issue.

## v0.34.8 on 18th of December, 2026

- Check every contribution the test suite builds, including the compact bytes the receiver reads, with Resolvent's own validator at the pinned revision; CI checks out that revision and fails on a refusal, naming the test that built it. A sealed run whose claim writes its value as `.046` for 0.046 is the regression case Resolvent refused.
- Add `scripts/check_resolvent_contribution.py` to check contribution files, or a finished run's export through the API, against a Resolvent checkout at the pinned revision.

## v0.34.7 on 17th of December, 2026

- Carry an imported pooled estimate, with its interval and confidence level, from the one study result its imported synthesis reads it from.
- Read a percentage the claim writes as a group's `proportion` when the group's recorded events over its total, rounded half up to the places written, give it, as 16.8% for 20/119; otherwise it is unknown.
- Put the claim's own time point in the asserted scope as a duration with its span when a linked result records it as its time point, as "during the first 4 hours"; durations may be written in hours, and a window may put its unit first, as in "postoperative days 0–2".
- Send a stated test the study result's text does not hold, such as P>0.05, when a passage the result cites states the same comparison and value, as a table cell `>0.05` or "p>0.05" does, outside a sentence that sets the significance threshold, as "P<0.05 was considered significant" does; otherwise it stays unstated and `test_not_in_result` is listed.
- Drop, in the measurement, a year alone in brackets directly after a capitalised name, as in "Freedman (2006)" or "Weiss (2006)", as a publication year whether or not that author has a reference in the run, and the number of a design name, as in N-of-1, with the reason `design name`.
- Fix a synthesis that records no statistics, such as a narrative, SWiM or imported one, replacing the claim's own study result: the claim's value and uncertainty now come from its own result, so the numbers it states anchor; several results of its own give an unknown value listed as `several_results_synthesis_without_statistics`.
- Fix a range of ages after a word for people, as in "Children 3 months–5 years", being read as a duration; it is an age, and when its ends have different units it is two age limits, each leaving the other end unstated.
- Fix the upper bound of a range such as `0.23–0.71` being read as negative and left unstated.
- Fix the span check accepting spans Resolvent 1.5 refuses, which made Resolvent reject the whole contribution: a span is now sent only when its text writes the decimal as Resolvent's admission reads it, so "995.20" never states 9952 or 995.2 and ".107" never states 0.107; such a value goes without its span, listed as `span_check_failed`.
- Fix a cited value counting as a p-value after another statistic, as the 0.05 of "RR = 0.05 (P = 0.84)"; it counts only after a P or when it opens its table cell or line.
- Fix an imported pooled estimate being labelled `calculated`; its derivation now comes from the study result it was read from.
- Fix a stated test or time window being missed before a full stop or comma, as in "p>0.05." or "days 0–2,".
- Fix a group proportion the text reader computes from counts being attributed to a result field; its origin is `text_checked`.

## v0.34.6 on 17th of December, 2026

- Fix envelopes tying a dose, duration or age to another quantity's number: a quantity placed on the one place the claim writes its decimal loses that span when the words after it name another unit, and is listed as `value_unit_mismatch`, so a single dose is no longer anchored to the 1 of "1 hour" or "1–6 years".
- Fix two asserted quantities sharing one span, as a duration and a dose on the 1 of "1 mg": only the one whose unit the words name keeps it, and the others are listed as `value_shared_span`.
- Say on the dashboard which words a quantity was kept off and why.

## v0.34.5 on 17th of December, 2026

- Fix the measurement reading citation years as measured numbers: a year after "online" in a citation, as in "(online 2018)", in a two-author citation whose first author is one of the run's references, as in "Carter and Fedorowicz (2012)", and in brackets whose citation text continues after a comma or semicolon, as in "Collinson et al. (2020, CD003048.pub4)", is now dropped as a publication year.
- Fix the measurement reading a strain written after a culture-collection code, as in DSM 17938 or MTCC 5856, or after a microbial species and a strain's name, as in Escherichia coli Nissle 1917, as a measured number; it is dropped as a strain or product code, and doses such as "Ondansetron 0.15 milligrams" or "Amoxicillin 250–500 mg" stay rows.
- Drop numbers that count the run's own publications, as in "this review of 54 full publications", with the reason `describes the run`; the sources cannot hold them. A count in a review the run cites stays a row.
- Fix the measurement's `no_number_invented` check failing on numbers no envelope carries; only anchored rows count as invented, and the others are listed in the result's `unanchored_invented` and on the dashboard as the Values check's concern.

## v0.34.4 on 17th of December, 2026

- Fix a research run failing outright when both research outputs carry evidence without passage IDs; Canary now chooses between them by its usual rules as if that evidence were valid, and the mechanical audit isolates each such record: the claims that rely on it go to correction while a round remains and are withheld with it at the round limit, while the other claims are served. The research output note names the records. A run that already failed this way can resume from its preserved research instead of being rerun.

## v0.34.3 on 17th of December, 2026

- Fix the premise-projection check refusing a run finalized before 0.34.2 whose study-table finding reached claims through a synthesis, which stopped its measurement, claim envelopes and Resolvent export; a run recorded under projection rule 6 is replayed under whichever synthesis rule gives its served claims, the current one or the one before 0.34.2, and runs finalized with premise audits now record rule 7, which is replayed under the current rule only.

## v0.34.2 on 17th of December, 2026

- Fix a study-table finding withholding every claim of a synthesis that uses the affected study result, though a claim about another trial's own result in that synthesis does not rely on it; the finding now reaches the claims it names, the claims linked directly to an affected study result or evidence item, and the `derived_comparison` claims that state a `combined` synthesis's pooled result when the affected result is pooled in it. A run paused at the correction round limit before this release can still continue its corrections; the continuation starts from its recorded audit round and chooses its targets under the new rule.

## v0.34.1 on 16th of December, 2026

- Fix the study membership check counting a study that records a review only as an `other` report or a `secondary_analysis` of its trial, as a correction does when the study table represents the trials a review pools, as a mismatch; the mismatch withheld every claim relying on those studies at the correction round limit though the audit supported them, since no correction can change the review's own list of studies. A review's own report must still sit in exactly the studies its review names.
- Name each study report's kind in the study table, including reports whose text Canary does not hold, and mark a review's reports in a study as secondary when every one is; a run whose recorded check counted such a report as a mismatch says that its recorded verdict stands.

## v0.34.0 on 16th of December, 2026

- Add a **Correct** control beside each correctable field of the study table and each study result, including one with no value, such as a group's empty sample size or a result's empty words, and beside what two studies share and each shared outcome's population and counts, opening a form for that field: its new value in the field's own shape (a value with its passages, a state with its basis, a precision kind and its parts, a count, one of the field's values, or any shape as JSON), the passages it cites from those the run holds, the reason and the person deciding.
- List in the form every claim using the record and every executive summary entry citing one, each with its current text, to answer revised, unchanged or, for a claim, withdrawn; it cannot be saved while one is unanswered. A correction Canary refuses shows the reason in the form and keeps what was entered; one saved after another decision changed the field shows the newer edition's value and keeps what was entered; a recorded one shows the new edition's number and the corrected value without reloading the page, and other open correction forms keep their entries. Cancel stops a correction still being checked. Each part of a precision is recorded as a value with its origin and calculation, a state with its basis, or not recorded, and cites its own passages.
- Add `GET /api/runs/{key}/value-correction?subject=…` (MCP `canary_value_correction_form`, CLI `canary decisions KEY --field SUBJECT`): the field's kind and the shape its new value takes, its value in the latest contribution edition, the claims and summary entries the correction must answer for, the study whose matching copy it also corrects, and the passages the run holds from the record's reports.

## v0.33.0 on 16th of December, 2026

- Match a claim's time point counted from a named start to a result's when one name ends with the other as whole words, as "discharge" and "emergency-department discharge", in the envelope's time-point check and in worth, the rule of Resolvent #110; "hospital discharge" still does not match "emergency-department discharge".
- Read a year after the first author's surname of one of the run's references as a publication year when the reference's year is within 1 of it, as "Freedman (2019)" with a 2018 reference, and drop it from the anchored rows and the Values coverage alike.
- Add `cites` to a dropped publication year whose first author's surname comes before it, alone or before "et al.": the surname and `years`, the reference's year, or every reference year within 1 when the year written is none.
- Pin contribution editions to Resolvent `b763776` (core 1.22.0), which applies the same named-start rule.
- Keep edition 1 sent to the receiver revision it was sealed under, so moving the pin leaves its bytes and the digest its corrections name unchanged.
- Show the numbers the measurement drops in the dashboard, each with its reason, its words, its Values verdict and the reference a year cites.

## v0.32.0 on 15th of December, 2026

- Send contribution editions under Resolvent contribution protocol 1.5, pinned to Resolvent `a01f077` (core 1.21.0). Edition 1 of a newly sealed run is 1.5, edition 1 of a run sealed under 1.4 stays 1.4 byte for byte, and a later edition of a 1.4 run is sent under 1.5 so a rebuilt envelope may carry a stated estimate; a rebuild that changes only the protocol makes no edition.
- Send in a group comparison the effect `estimate` a claim states: the study result's recorded estimate, measure and confidence interval, each kept where the statement writes it, by value, the interval only when it writes both bounds, alone or as one range such as 0.23–0.71, and its level only when it writes it as the interval's, as `95% CI`; never replace a value a person records or a synthesis's pooled value.
- Leave out and list an estimate Resolvent would refuse, and still send the groups: a ratio whose value or interval low is not above 0 (`estimate_not_above_zero`), an interval running high to low (`estimate_interval_reversed`) and a level outside 0 to 100 (`estimate_level_out_of_range`). List a calculated estimate its own calculation does not reproduce (`estimate_not_reproduced`), one with no recorded measure (`estimate_measure_not_recorded`), keeping the result's number, one the result does not record (`estimate_not_in_result`) and an interval with one bound written (`estimate_interval_partly_stated`).
- Read a p-value compared by `>`, `≤` or `≥` as well as `=` and `<`, with `<=` and `>=` read as `≤` and `≥`, sent only when the result's text holds the same comparison and value; list one written as a power of ten without its caret, as `2 × 10-5`, or as a bare power of ten, as `10^-5`, as `test_unreadable`.
- Match asserted quantities by kind, unit and value, not by how their subject is worded, and a group's size only to its own arm's total or the whole.
- Send the claim's recorded time point as the outcome's, with origin `claim_field` and its span in the statement; a start named as another, such as discharge, matches only a result counted from a start of the same name.
- Match a group's size to its arm by the role its description gives when the result records none, as the group comparison does.
- Tie no recorded number to the digits of a p-value, or of a confidence level other than the interval's own.
- Match a claim's time point to a study's shared counts when the value and unit are equal and the starts are equal or either is unstated, so the claim's own time point does not turn a known overlap into complete overlap; two different stated starts still do not match. The pinned receiver `a01f077` applies the same rule.
- Send every number as the exact decimal text recorded, never formatted from a float.
- Read a year in its own brackets after a citation, as "Marchetti et al.'s (2016)" or "Marchetti (2016)", with a letter after it, as (2016a), or among several years, as (2016, 2018), as a publication year in the measurement.
- Show the estimate a claim states, and why one is left out, in the claim envelope.

## v0.31.0 on 15th of December, 2026

- Name a scorer in the measurement setup, with its model, version, reasoning effort, prompt SHA-256, the run's research model and the model that wrote the envelope builder; refuse a scorer that is either of those two models.
- Add `POST /api/runs/{key}/measurement/scoring` and `GET /api/runs/{key}/measurement/scoring/{scoring_id}`, with the MCP tools `canary_measurement_scoring_start` and `canary_measurement_scoring`, to have `gpt-6.3-astra` score every number from the row form a person fills in, without the Values verdict, recording each score as a software proposal naming the scorer model, its version and its prompt's SHA-256.
- Count only the named scorer's proposals under such a setup, and list a software proposal from any other model, version or prompt in `unreadable_decisions`.
- Send to a person every number the scorer marks wrong, every number whose scorer score a person rejected, and a seeded tenth, at least five, of those it marks right, and every number it marks right once any of them turns out wrong; keep the result `incomplete` until they are reviewed. The scorer's first score that fits a number counts in both the sample and the result, so a later one cannot move either, and a person's score counts as a review only when recorded after the scorer's.
- Record each scorer score on its own, so one that cannot be recorded is listed and the rest are kept.
- Add `review` to the measurement result, with how many numbers the scorer scored, how many a person reviewed and which scores the person changed, and give each row the scorer's score, why it is reviewed, whether a person reviewed it and whether the person changed it.
- Add `offered_scorer` and `scoring` to `Measurement`, and `--builder-model` and `--run-scorer` to `canary measurement`.
- Show the scorer, its review and each number's scorer score in the dashboard, offer the scorer in the setup form, and accept a scorer's score in one click.

## v0.30.0 on 14th of December, 2026

- Record each group's role, its events for a binary outcome, the outcome kind, the time point typed with its value, unit and start, and each dose, duration, age and sample size of a study result, with passages and per-field states. Runs started on the previous schema keep reading.
- Check recorded counts: events above their total, a fractional or negative count, a reversed range and a fractional sample size are study issues. Correct each new value, and each role, kind, unit and start with a cited passage; a correction can add a field a result saved earlier lacks, or set the typed time point or the quantities whole.
- Build envelope numbers from the recorded fields first. The text reader supplies only what a result does not record, each number's origin says which, and a number the statement writes that disagrees with a recorded field is listed as `text_disagrees_with_field` and never preferred. Recorded events above their total or not a whole count are listed and not sent. A role the study does not state stays unstated.
- Require a claim to link every study result whose numbers it states, and flag a claim that writes an unlinked result's numbers in the mechanical claim checks and the audit, under the new issue type `unlinked_study_result`.
- Show the new fields, issues and number origins in the study table and the claim envelope.
- Score a binary result's recorded events in the extraction evaluation, and give them with the proportion in PRISMA item 19, which follows the recorded outcome kind.
- Fix a claim linking study results with different time points losing its envelope: the time point is unknown, with each result's named.
- Add `unlinked_result_numbers`, with its `study_result_id` and `numbers`, to `ClaimReviewCheck` in the API contract.
- Send a negative recorded mean, such as a mean change, in the envelope with its sign.
- Read a recorded dose, duration, age or sample size written with a power of ten, such as 5 × 10^9 CFU. List a group's value, total or standard deviation that is no plain decimal, a percentage above 100 and a proportion its own events and total cannot give.
- Fix shared participant counts no longer matching a claim whose results record a typed time point: each result's time point is the one its claims' outcome takes, typed when recorded, and these must agree, as must the words of the protocol and the results.
- Read a duration the statement writes that is a linked result's time point, typed or in words, as that time point instead of an asserted duration missing from the result.
- List a binary group's proportion that its own events and total do not give, rounded half up to the places it is recorded to, as `proportion_disagrees_with_counts` in the study table and on the envelope, when the result's unit is a share or none; a rate or a count is not compared, and a correction that leaves the two apart is kept and shows the warning.
- Compare a recorded fraction of one written to fewer places, such as 0.8, with a percentage at its own precision.
- Give doses the statement writes alike, as "amoxicillin 500 mg plus clarithromycin 500 mg", the subjects in the order it names them, and none when the statement writes one number for several.
- Read a comma only as a thousands separator, so a recorded decimal comma such as 1,5 mg is listed as not a plain decimal instead of read as 15.
- Compare a percentage written before its count, as 75% (27/35), with the recorded proportion; a difference written before both groups' counts, as 18.3% (27/35 vs 20/34), is not read as a share.
- Record in each claim's `asserted_scope` the doses, durations, ages and sample sizes its statement writes, each a value or range with its unit and its words in the statement, and the outcome `time_point` it writes, typed with its start.
- Send a claim's recorded quantities first in the asserted scope, with origin `claim_field`; read the statement's text only for a claim that records none, and list a quantity the text gives that no recorded one holds.
- List a recorded asserted quantity that reaches beyond what the linked results observed, such as a wider age range or a longer duration, as `scope_strengthened`, one no result observes as `asserted_quantity_not_observed`, and a time point no linked result records as `time_point_not_in_result`.
- Count anchors from claim fields in the measurement's `anchored_by_origin`.
- Compare quantities in the unit each is counted in: days and weeks in days, months and years in months, a mass in mg with any rate kept, as in 900 mg/day, and people in participants; a claim's sample size is also held by its result's group totals or the results' sizes added.
- Make a change to a group's role, the outcome kind, the typed time point's unit or start, or a quantity's unit, subject, statistic or population a new study table edition, so corrections to them reach the change history.
- Declare each envelope number's `origins` in `ClaimEnvelopes`. List a recorded number longer than 1.4 allows, a malformed quantity row and a malformed typed time point instead of losing the envelope or sending part of it.

## v0.29.0 on 13th of December, 2026

- Send claim envelopes under Resolvent contribution protocol 1.4. A run sealed from now on builds its envelopes at sealing and sends them in edition 1, with every field a 1.0 export sends. A run sealed earlier keeps its 1.0 edition 1 byte for byte until Resolvent admits 1.4 editions of such runs (autonomio/resolvent#100).
- Add `edition` to 1.4 editions: each later edition names the one it follows by Resolvent's canonical-JSON digest in `replaces_sha256`.
- Rebuild the envelopes when a correction makes an edition of a 1.4 run, and store them with it. When the builder changed since the previous edition, its `provenance` names both reasons and both fingerprints.
- Keep sealing and decisions independent of the envelope builder. A builder failure sends the edition without envelopes for the claims affected, keeps the previous envelopes of claims a correction did not touch, and lists each claim with the reason in `method_metadata.claim_envelopes.not_sent`. A rebuild sends them as a later edition.
- Add `sent` to `GET /api/runs/{key}/claim-envelopes`, the rebuild response and the dashboard: what the latest edition sends, when its envelopes were built and by which builder, and each claim sent without one. A sealed 1.4 run serves its sealed envelopes before any edition is stored.
- Make a 1.4 edition only when its bytes change. A rebuild after a reworded decision reason, or by a new builder that sends the same envelopes, records a check through the latest decision in `built.checked_through` instead.
- Serve each claim's envelope decision from the review history with its current reason, who decided and when, in the API and under **Person's decision** in the dashboard, noting that the stored set holds the wording as of its edition.
- Send every envelope that can be mapped: one that cannot is listed with its reason in `not_sent` or `unmapped`, and the others still go.
- Hold the bundle lock while sealing builds the envelopes, and keep an edition 1 a decision stored first.
- Add `protocol`, `edition` and `envelopes` to each listed contribution edition, and refuse an import whose 1.4 editions do not follow one another.
- Keep a retained run's `claim-envelopes.json` in its archive, so an imported copy reads its sealed envelopes and can be corrected.
- Add 409 `envelopes_not_mapped` to the rebuild: envelopes that cannot be mapped onto the contribution make no edition.

## v0.28.0 on 12th of December, 2026

- Preview how Resolvent 1.4 will read each claim. The dashboard shows which evidence and studies support it and whether the studies overlap too much for low uncertainty. The current export protocol stays the same.
- Correct the analysis population, shared counts and what two studies share from the study table. When both studies record the same overlap, one correction updates both records in a new edition.
- Keep workspace paths out of contributions. Downloads omit the workspace field from older runs and leave the sealed files intact. Canary refuses a download if it detects another local path or a local account name.

## v0.27.1 on 11th of December, 2026

- Fix the measurement keeping a year after a reference's first author, as in "Shafaghi 2016 in Iranian patients", as a row: a year after a word the first author of one of the run's references published that year is cited by is a publication year. The words are those before the comma of "Surname, Given", or else the last word that is not a suffix such as Jr., with the word before it when the last word could be initials; accents, letters such as Ø and curly apostrophes are folded, a name may hold an apostrophe, as in O'Brien, and a year after a month name is a date.
- Fix the measurement failing on a research view whose references or passages are not a list.

## v0.27.0 on 11th of December, 2026

- Add the measurement: `GET /api/runs/{key}/measurement`, the MCP tool `canary_measurement` and `canary measurement KEY`. Each number in a finished run's claims becomes a row named `CLAIM/NUMBER/OCCURRENCE`, with the envelope value that anchors it, its scope, its source passages and the Values verdict for it. A `measurement:setup` review decision records the Values verdicts, keyed by Canary's or the contribution's claim IDs, the seed and the edition scored; every row where the envelope and Values disagree and a tenth of the agreeing rows are drawn with the seed.
- Add `measurement:ROW` review decisions with which a person scores a number's value, role and scope against the source and marks it invented, and the result: estimated envelope and Values errors, the four checks, the confirmed envelope errors, and the outcome `pass`, `fail`, `incomplete` or `edition_changed`.
- Add the measurement to the dashboard, with a setup form, the result and a scoring form for each sampled number.
- Add stored envelope sets: a contribution edition's claim envelopes are built once, stored with the edition under their own SHA-256 and served from the store. Each edition in `GET /api/runs/{key}/contribution-editions` names its `envelopes_sha256`, and `GET /api/runs/{key}/claim-envelopes` names it beside the edition's.
- Add editions made for envelopes: when new builder code or a decision changes the envelopes, a new edition sending the same contribution takes them. Its `provenance` names the reasons (`envelope builder changed`, `envelope decisions recorded`), the decisions and the builder as software, with Canary's version and the builder's SHA-256.
- Add the 1.4 group comparison, test and scope quantities to claim envelopes. An assertion now carries only the numbers its statement writes: a value or uncertainty bound the statement does not write is `unreported`, and a claim that states each group's events, totals and proportions sends those instead of a calculated ratio. Each group's role comes from an exact match of its description with the result's intervention or comparator text, and is unknown otherwise.
- Add a text reader for the measurement trial, until the research protocol records these numbers (#420): it reads each group's numbers, the p-value and every dose, duration and age from the statement and keeps one only when the study result holds it. Each envelope number's origin, `result_field` or `text_checked`, is listed in the claim's `origins`.
- Add `dropped` to the measurement: publication years, isotope labels, strain or product codes and table or figure labels are not rows, and each is listed with its reason. Add `anchored_by_origin` to the result, counting anchors from result fields and from the text reader.
- Add spans for numbers written with a power of ten: a span such as `5 × 10^9`, `5×10⁹` or `5e9` ties its words to the decimal when its value equals the decimal exactly, and the text reader gives a dose written that way its span.
- Add `POST /api/runs/{key}/claim-envelopes/rebuild`, `canary bundle KEY --rebuild-envelopes`, the `canary_rebuild_claim_envelopes` MCP tool and a dashboard button: rebuilding is the only way envelopes are built and stored, and changed envelopes make a new contribution edition recorded as software.
- Add `built` to claim envelopes: the builder that made them, whether it is older than the current one, the decisions recorded since and the latest edition. The dashboard shows envelopes that may be out of date instead of rebuilding them.
- Add software-scored measurement rows: a software proposal no entry has replaced scores its row until a person decides it, each row names who scored it, and the result's `scored_by` counts rows scored by a person and by software, with the models, and its `label` and the dashboard say "scored by software" when software scored any. Only measurement rows count a software proposal; every other decision kind counts one only once a person accepts it. Add `proposed_setup` and an Accept setup button for a setup proposed by software.
- Fix the dashboard not redrawing a run's answer when only its claim envelopes changed.
- Fix reading claim envelopes or the measurement building envelopes and making contribution editions: a read only serves the newest stored set, so editing the code on disk no longer leaves editions in real runs.
- Fix a contribution edition recording a stale Canary version: no edition is made while the installed version metadata differs from the checkout's `pyproject.toml`.
- Fix the measurement showing no source passage text for a sealed run, whose passages live in its research view rather than in passage files.
- Fix recording a value correction from a stale install dropping the connection: it returns 409 `install_mismatch`, as rebuilding does.
- Fix the text reader stopping a whole rebuild on a zero-padded number such as `07 days`.
- Fix the text reader taking the first event count that rounds to a group's proportion: it takes the count the statement writes over the group's total.
- Fix a p-value in a claim on several study results being reported as missing from a result; it lists `test_without_one_result`, and an unsent test is no longer counted as read from the text.
- Fix a year after a capitalised ordinary word, as in "Among 1999 adults", being dropped as a publication year.
- Fix the measurement: a score for another edition no longer hides one for the edition set up, a later edition without envelopes yields `edition_changed`, a new dashboard score replaces the earlier one through the row's `score_entry`, unreadable decisions and passage lines are listed instead of hidden or failing the request, and unsaved score forms survive a reload.
- Fix discussion and investigation decisions marking envelopes stale and making editions, and an imported envelope set hiding the last rebuild check of a later edition.
- Fix the text reader reading a number inside a grouped one, such as the 120 of 1,120, rounding a half down when matching an event count to its percentage, reading "week 12" as a twelve-week duration, and naming a dose after whatever word preceded it.
- Fix a proposal, or the rejection of one, counting as an envelope change, and an unreadable `pyproject.toml` version letting a stale install make editions.
- Fix the dashboard's score form sending the newest history entry instead of the one it was drawn from, so two scorers saving at once now conflict; the measurement's `last_entry` carries it. Unreadable measurement decisions and passage lines are shown.
- Fix a group's number being read from a dose, duration or age the statement writes, and a grouped mantissa such as `1,000 x 10^6` stopping the rebuild.
- Fix the measurement: a passage file that is not UTF-8 fails only its lines, a score contradicting whether its row is anchored is listed and not counted, and the CLI refuses such a score and replaces the row's earlier score.
- Fix the text reader reading only the exponent of a dose written as `5e9 CFU` and skipping `5×10⁹ CFU`, and blanking an assertion value written with a power of ten or a bare decimal point.
- Fix the measurement skipping numbers written as `.03`, dropping years after any capitalised word (a year is a publication year only after "et al." or in a citation such as "(Wang 2024)" or "Wang 2024's"), keeping two standing setups silently, and recording a setup for an edition older than the run's latest.
- Fix a stored envelope set being served without checking that it names its edition and builder, and an import losing the other side's rebuild checks; an assessment's proposal now counts as an envelope change, as it changes the envelope's note.
- Fix the envelope builder's fingerprint missing the code it imports: it is now the SHA-256 of the whole installed package. An edition changes only when what it sends changes, so a rebuild by new code that gives the same envelopes records a check (edition, fingerprint, version, time) and clears the flag, now worded "Envelopes may be out of date: built by older code", instead of making an edition.
- Fix an import taking a decision without a subject or status, which then broke envelope reads, and the contribution editions list giving an envelope set's SHA-256 without checking the set.
- Fix a number written with a power of ten, a bare decimal point or a grouped mantissa being kept in the assertion but left without a span, so its measurement row had no anchor; a p-value such as `p = 2.3e-5` being read as `2.3`; an assertion keeping `0.03` from `−.03`; and a first import accepting an envelope set filed under another edition.
- Fix a score from an earlier edition being listed as a conflict with one for the edition set up, an older imported rebuild check replacing a newer local one, a version line with a trailing comment blanking the source version, a capitalised word followed by a year and a comma or bracket being taken for a citation, and a setup proposed for an older edition being offered for acceptance.
- Fix an imported envelope set being filed under an edition it does not name, the dashboard losing unsaved score forms on a rebuild or an unsaved setup on a refresh, and a person's proposed setup being labelled as proposed by software.

## v0.26.0 on 11th of December, 2026

- Add the analysis population of each shared count: intention to treat, per protocol, as treated, another population, not reported or not applicable. Shared counts are compared within one population, so an intention-to-treat and a per-protocol entry for one outcome are neither duplicates nor a disagreement. Two studies that record one overlap from different stated populations are flagged as `shared_populations_differ`; when either side leaves the population unstated, not reported or malformed, the pair is flagged as `shared_population_unstated` and its counts are not compared, even when both sides record the same such value. Every shared-count issue and the study table name the population.
- Add publications read in full whose eligibility stays uncertain to the run's accounting, as `uncertain_publications` and `uncertain_publication_ids`, counted once per publication and apart from the core and supporting count. The coverage view repeats them as `uncertain_papers` and `uncertain_paper_ids`, and the dashboard shows the count beside the core and supporting counts.
- Add the study brief's exclusions as binding: research writes them into the question plan and admits no excluded publication type as core or supporting, and the audit checks the plan and every included publication against them, recording `excluded_study_type` on each claim that relies on one. The brief's exclusions take precedence over the question; in any other difference the question wins and the difference is recorded.
- Fix an audit finding that names no current claim withholding every claim that uses the papers it lists. It stays a run finding and changes no claim's verdict.
- Fix the audit session started through the service receiving the research instructions for the study brief instead of the audit's, and build the audit prompt in one place for the service and the worker.
- Fix a malformed shared outcome or population failing every study issue of the run; it is read as unstated.

## v0.25.0 on 10th of December, 2026

- Add `GET /api/runs/{key}/claim-envelopes`, the MCP tool `canary_claim_envelopes` and `canary bundle KEY --envelopes`: every claim of a finished run with its claim envelope in Resolvent's contribution protocol 1.4, built from the latest contribution edition and naming its number and SHA-256, or the reason it has none, with the 1.4 study records the envelopes name and the passages behind each value.
- Add each claim's asserted scope and its assertion's relation and value type to the research protocol, and the `envelope:CLAIM` review decision with which a person records or corrects them.
- Add the span of each value in the claim's words: the one place the claim writes its exact decimal text, checked against the claim before it is served. A value with no span, or with several places, is listed and still sent.
- Add `envelope_decisions_disagree`, `unit_differs_from_protocol` and `study_record_not_sent` to a claim's issues: standing envelope decisions that record different values for one part send those values as `unknown` naming each entry, a result keeps the unit it reports, and no envelope names a study whose 1.4 record is not sent.
- Add each claim's envelope to its finding on the dashboard, with its values marked in the claim's words, its asserted and observed scope and its issues.

## v0.24.0 on 9th of December, 2026

- Add the kind of each study result's precision: a confidence interval with its level and bounds, a standard deviation or standard error, an interquartile range, a range with its minimum and maximum, a ± value whose kind the study does not state (`not_reported`, never treated as a standard deviation), or `other` with the precision exactly as reported. Each part has its own passages. A confidence interval without its level or the level's state is flagged, and so is an `other` without its text. Results saved before 0.24.0 keep precision as one value.
- Add a state to each study characteristic, group description and size, planned variable and result value that has no value: not measured, measured but not reported, or unclear, with its basis and passages. Null now means the field does not apply.
- Add each study's registrations, with their registry and passages, each checked against its registry's format, such as NCT followed by eight digits. A number that does not fit, a registry outside the list without a name, and one registration recorded for two studies are flagged. Each report gets its DOI, OpenAlex work ID and PubMed ID from its reference metadata.
- Add, for each outcome two studies share subjects for, the number of shared subjects and each study's size. A shared count larger than either size, and two records of one pair that disagree, are flagged.
- Add value corrections: a person's review decision that corrects, fills in or changes the state of any field the contribution sends, citing passages the run holds, and gives each claim using that record, and each executive summary entry citing one of those claims, its corrected text or unchanged; a claim can also be withdrawn. Canary refuses one that fails a check the sent value passed, leaves a claim out, or withdraws a claim something still points at.
- Add contribution editions. Edition 1 is the sealed export, byte for byte. Each time recorded decisions change what is sent, Canary builds the next edition from the one before it, runs the sealed export's final checks on it, stores it and lists every correction since edition 1, with the SHA-256 of the edition before it and the last review entry it was built from. Each edition says that neither the audit nor the verification receipt covers the corrected values, revised claims and revised summary entries, and marks each claim a correction touched with `audited: false`. A correction whose edition cannot be built is refused with code `edition_refused`; an edition above the 10 MiB file limit is stored and refused whole with `contribution_too_large`. Available through `GET /api/runs/{key}/contribution-editions`, `/contribution-editions/{number}`, `canary bundle KEY --editions` and `--edition N`, and MCP. The Resolvent export endpoint is unchanged.
- Add corrected values, revised and withdrawn claims, and syntheses that used a value since corrected to the dashboard.
- Fix synthesis statistics being checked as numbers: each input and analysis figure is now exact decimal text, so 0.10 is checked to two decimal places. A figure written any other way, such as 1e-3, is flagged and the analysis using it is never marked reproduced.

## v0.23.1 on 9th of December, 2026

- Fix every discussion draft, document proposal and assessment draft being cancelled before its model session started. A draft's session runs under the draft's id, which the service refused to start unless it named an active run.
- Fix risk-of-bias and certainty assessments in the dashboard squeezing their judgements into a column a few letters wide. Each domain is shown as a block with its judgement, reasons and evidence, and RoB 2 judgements are coloured by level.
- Fix a proposed checklist answer showing inside the box labelled Answer before anyone had accepted it, and align the rows of the author's documents and the upload form.
- Fix the methods appendix's Drafted assessments entry showing its first drafted assessment in bold. The note that the drafts have not been tested comes first.

## v0.23.0 on 9th of December, 2026

- Add `POST /api/runs/{key}/assessment-drafts`, `GET /api/runs/{key}/assessment-drafts/{draft_id}`, the MCP tools `canary_draft_assessment` and `canary_assessment_draft`, and `--draft` and `--read-draft` on `canary assessments`, `canary missing-results` and `canary certainty`: on request, Canary drafts a risk-of-bias assessment for a study result, or a missing-results assessment or certainty rating for a synthesis, citing the records and passages it rests on, as a software proposal with the model and a prompt reference. A draft counts nowhere until a person decides it.
- Add Accept, Edit and Reject to each proposed risk-of-bias, missing-results and certainty assessment in the dashboard, recording the person's decision and keeping the software as proposer, and buttons to request a draft beside each study result and synthesis.
- Add a Drafted assessments entry to the methods appendix, naming the software that drafted each decided assessment and saying the drafts have not been tested.

## v0.22.0 on 9th of December, 2026

- Add `POST /api/runs/{key}/documents`, `GET /api/runs/{key}/documents`, `GET /api/runs/{key}/documents/{document_id}`, `canary documents KEY` and the MCP tools `canary_upload_author_document`, `canary_author_documents` and `canary_author_document`: an author's protocol, registration record or manuscript, as a PDF, text or markdown file, kept with its SHA-256 and split into passages that can be cited. The research archive carries the documents, and importing it restores them.
- Add `POST /api/runs/{key}/documents/{document_id}/proposals`, `canary documents KEY --propose DOCUMENT_ID` and the MCP tools `canary_propose_document_answers` and `canary_document_proposals`: Canary proposes answers to the checklist elements only an author answers from a stored document, each citing the passages it rests on, as software proposals with the model and a prompt reference. A proposal answers nothing until a person accepts it; a rejected proposal stays on record and leaves its element unanswered.
- Add the author's documents to the checklist's author panel in the dashboard, with each proposed answer shown beside the passages it quotes, to accept, edit or reject as a named person.

## v0.21.0 on 8th of December, 2026

- Add the subgroup analyses, meta-regressions, sensitivity analyses, funnel plots and asymmetry tests run on each synthesis, each recorded as a person's decision beside it with only the fields its kind needs. A correction keeps the original as an earlier version, and two people standing on different versions is a disagreement. An analysis can be recorded as not done, with the reason. Available through `canary investigations`, `GET /api/runs/{key}/investigations` and MCP.
- Add `POST /api/runs/{key}/investigations/import`, `canary investigations KEY --import FILE` and the MCP tool `canary_import_investigations`: the subgroup, meta-regression or sensitivity analyses in an analysis program's CSV export, read by column name, including metafor's. Each line that cannot be read is reported with the reason and the rest are imported; an analysis imported again gets a new version.
- Add PRISMA 13e, 13f, 20c, 20d and 21:3 to 21:5 from those analyses, one line per analysis naming its synthesis. An element is complete when no analysis leaves anything it asks for unrecorded, and analyses recorded as not done make the elements they cover inapplicable.
- Add a row to each synthesis on the dashboard to record, change and import these analyses.

## v0.20.0 on 7th of December, 2026

- Add each group's standard deviation to the study table. For a continuous outcome the session records it as reported, or calculates it from a group's standard error or confidence interval and size, with the calculation Canary re-runs. The dashboard shows it beside each group's value and size. Runs started on an earlier release keep the schema they started with.
- Add PRISMA 19:1 from each result's group statistics: each group's value and size, and for a continuous outcome its mean, standard deviation and size, citing each value. A continuous result is complete only with every group's standard deviation.
- Add what each result's effect estimate compares: independent groups, the same participants, an adjusted estimate, another comparison or not reported. The dashboard shows it.
- Add a check, for results comparing independent groups, of each input a mean-difference or standardised-mean-difference synthesis pools against the mean difference or Hedges' g, with its standard error, computed from the result's two groups. An input that differs is flagged with the recorded and computed values.
- Add standard deviations to extraction evaluations of runs that record them, compared like means. Evaluations of earlier runs list them as not compared.

## v0.19.0 on 7th of December, 2026

- Add `POST /api/runs/{key}/discussion/drafts`, `GET /api/runs/{key}/discussion/drafts/{draft_id}`, `canary discussion KEY --draft` and the MCP tools `canary_draft_discussion` and `canary_discussion_draft`: Canary drafts the review's interpretation, limitations and implications from its recorded certainty ratings, bias assessments, named limitations, executive summary and claims. Each part cites the items it draws on, a draft citing anything else is not proposed, and the draft is recorded as a `discussion:review` proposal with its model and prompt reference.
- Add the draft to the dashboard's discussion panel as "Proposed, not checked", with what each part draws on. A named person accepts it, edits it, which records `modified`, or rejects it, and the proposal stays on record. A person can also write the discussion without a draft.
- Add abstract item 10, from the decided discussion's interpretation and implications.
- Add a flag on the decided discussion and abstract item 10 when a certainty rating or bias assessment is recorded after the discussion was decided.
- Fix a cancelled run sometimes showing claims its audit had withheld. The service's stop signal could interrupt the worker while it wrote the cancelled audit's result; that write is now shielded and the worker stops itself afterwards.

## v0.18.0 on 7th of December, 2026

- Add `GET /api/runs/{key}/prisma/questions`, `canary checklist KEY --questions` and the MCP tool `canary_prisma_questions`: the 42 checklist elements only an author can answer, in six groups, each with whether it is conditional, the judgements it takes, its current answers labelled Author, Canary record or Software proposal with the person behind each, the shared question it belongs to and any prefill.
- Add `POST /api/runs/{key}/prisma/answers`, `canary checklist KEY --answer` and the MCP tool `canary_record_prisma_answers`: one named person's answers in one edition, each a `prisma:ITEM:N` review decision. An invalid answer is reported and the rest are saved, a stale edition returns 409, and a resent request returns the same receipt. An agent records an answer only when the person gives it, and names that person as the decider.
- Add shared questions, asked once for the elements they cover: contacting investigators (8:2, 9:2, 11:7, 14:6, 15:7), translation (8:3, 9:4), effect thresholds (12:2, 15:4) and new or adapted tools (11:5, 14:3, 14:4). One answer records a decision for each element, each citing the same statement, and changing it changes them together.
- Add prefills from Canary's own record for an author to confirm: the protocol's rationale and who wrote it (3:2), the synthesis groupings and their reasons (5:4), the translation method (8:3, 9:4), the amendments that changed the outcomes (10a:3), and the earlier review's reports and studies when the review updates a Canary run (16a:2). A confirmed prefill cites its source.
- Add author answers to the dashboard checklist: Answer on each unanswered element, Didn't apply with a reason on a conditional one, Use this answer for a prefill, Change answer, which keeps the original, and Answer the gaps, a guided pass that can be skipped or left at any point. Name and role are remembered in the browser. Add `canary checklist KEY --guided` for the same pass in a terminal.
- Add the interface each review decision came through (dashboard, CLI, MCP or file import) to its entry. Each author answer in the checklist and the HTML report names its person and interface.
- Fix the dashboard checklist numbering elements by their position in the list shown rather than in the checklist when earlier elements were not reported.

## v0.17.1 on 7th of December, 2026

- Fix the run list's answer cache growing with every answer path it had read. An answer that is gone is forgotten, and an answer no poll has read for ten minutes is dropped, so runs that are still polled stay cached however many there are.
- Fix a run read reporting no answer when retention released `answer.json` just after its findings were read. The findings read are returned.

## v0.17.0 on 7th of December, 2026

- Add PRISMA checklist answers from Canary's own records: search dates, registers and citation searches (6); who screened and extracted and the language model that did so (8, 9); other variables and effect measures (10b, 12); synthesis grouping, preparation, display and methods (13a–13d); the record flow, exclusions and excluded reports (16a, 16b); study citations and each result's estimate, source and computed values (17, 19); the studies, results, heterogeneity and direction of each synthesis (20a, 20b); the missing-results tool's components (14:2) and the bias method in the abstract. Each answer cites its record and is complete only when the record covers the element. When the record is absent, an element that is not conditional stays missing with a note naming the absent record, which has nothing to cite.
- Add a fold to checklist answers longer than eight lines in the dashboard, showing the first six, and show each line of a multi-line answer on its own. Jumping to a checklist item highlights it briefly instead of drawing a focus box.
- Fix the record flow's counts showing without thousands separators in the methods appendix, the checklist and the HTML report.
- Fix the research overview naming its evidence count as passages. The header now gives the claims, the evidence items and the passages kept verbatim, the same passage count the PRISMA materials panel gives.

## v0.16.0 on 6th of December, 2026

- Add a check of every citation behind the PRISMA checklist's answers. The checklist's `links` field follows each one, in the main and abstract checklists, to the saved review, the methods appendix, a disclosure, another checklist item, a recorded decision in the edition the checklist names, or a source passage. It lists any that do not resolve, and the public links and authors' statements it cannot check. The dashboard checklist and the HTML report show the same counts and lists.
- Record the Canary revision a run starts from in its compile report, and keep it through compaction with the run's other evaluation inputs. New evaluation results name each run's revision and, separately, the revision that scored them: the commit Canary was installed from and whether its checkout had uncommitted changes. A result comparing both selection modes on one review now states that the comparison covers that review. The API, dashboard and methods appendix show `shown_limits`, which adds that line to results recorded before it, such as `EV-dcd68a5b48ba`, and leaves the stored result and its identifier unchanged.
- Add the PRISMA pilot: an end-to-end acceptance of the Romyasamit et al. 2026 review through the API, CLI and MCP, with synthetic runs for compaction, amendment, the record flow, shared definitions and unfinished work. Add its dated checklist, `validation/prisma-pilot-20261206.json`, its remaining limitations and instructions for authors recording a review.

## v0.15.0 on 6th of December, 2026

- Add assessments of bias from missing results to the review decision history. A `missing:` decision carries the method and version, whether a formal tool was used and its answers, the judgement with its reasons, what was searched, access limits, other explanations, how the gap might affect the synthesis and the study table edition. Each study it considers is marked as reporting the outcome, omitting a planned outcome (citing both the protocol or registration and the report), having an inaccessible protocol, completed with no located results, ongoing, reporting zero, or unclear, and is described in words that keep these apart. Software can only propose one.
- Add `canary missing-results`, `GET /api/runs/{key}/missing-results` and the MCP tool `canary_review_missing_results`, the assessment beside each synthesis in the dashboard, PRISMA items 14 and 21, and the HTML report. Each certainty rating names the missing-results assessment it rests on, and a corrected or disputed one flags the rating, the evidence summary table and the abstract.
- Add the review authors' publication-bias judgements for ITT eradication and overall adverse events to the acceptance fixture.

## v0.14.0 on 5th of December, 2026

- Add certainty ratings by outcome to the review decision history. A `certainty:` decision carries the method and version, the supporting studies, the starting level, each domain's judgement with its direction, levels and reasons, the rating with its versioned rule, the meaning of each level, any stock phrases, the evidence summary and the study table edition it was made against. Software can only propose one. `canary certainty`, `GET /api/runs/{key}/certainty` and the MCP tool `canary_review_certainty` show each rating beside its synthesis, the claims and summary paragraphs that state the finding, and, for GRADE, the level the recorded steps reach beside the recorded one. A removed or added study, a changed result or synthesis, a changed bias assessment of a supporting study, or a corrected rating flags the claims, summary paragraphs, evidence summary table, abstract and discussion for another look. No rating is derived from claim grades or paper counts.
- Add the review's discussion as a `discussion:review` decision with the interpretation and the other evidence it is read against, limitations marked as the evidence's or the review's, and implications for practice, policy and research, shown beside the limitations Canary can name from the recorded ratings, bias assessments and its own record of the review.
- Add certainty and the discussion to the dashboard's syntheses, executive summary and a Certainty and discussion panel, to PRISMA items 15, 22 and 23 and the abstract, and to the HTML report with an evidence summary table.
- Add the review authors' GRADE ratings for ITT eradication and overall adverse events to the acceptance fixture, with both syntheses and each trial's results as the review reports them.
- Fix a bias assessment naming its result by outcome finding no result when the study table links that result to a protocol outcome.

## v0.13.0 on 5th of December, 2026

- Add risk-of-bias assessments to the review decision history. A `bias:` decision carries the method and version, the study or result it judges and the outcomes it affects, each domain's questions, answers, judgement, reasons and evidence, the overall judgement with the versioned rule that produced it, any change to the method, and the study table edition it was made against. Software can only propose one; it reads proposed, not checked, until a person decides it, and a second person's check is its own entry. `canary assessments`, `GET /api/runs/{key}/assessments` and the MCP tool `canary_review_assessments` show each assessment beside its study with open proposals, disputes and their resolution, "No reason given by the review authors" where none was recorded, and, for RoB 2, the judgement the RoB 2 algorithm reaches from the recorded answers beside the recorded one. A change to a study, result or assessment flags what depends on it for another look. The dashboard's study table, PRISMA items 11 and 18, the abstract's limitations and the HTML report show them. A result-level assessment is checked against its own result across every saved study table edition, and a report counts as held only when a kept copy is recorded. The auditor's uncertainty grade for a claim stays separate.
- Add the status No text held by Canary for a report people read and included when Canary holds no text of it, with the reason, where Canary looked and when, and who read it. The study table, the methods appendix, the record flow, the dashboard and the HTML report show it beside the study instead of a defect, and the flow counts the report as included without counting it as read by Canary.
- Add the Romyasamit et al. 2026 reference set of risk-of-bias, missing-results and certainty assessments, and a saved review of its six trials as the acceptance fixture, holding the four CC BY trial texts.
- Fix newly retained runs exporting their evaluation inputs to Resolvent. The screening record, study results, papers read and research configuration kept for scoring now go to `evaluation-inputs.json` beside `resolvent.json`, with their own checksum, and into the archive download. Runs retained earlier still score from the inputs inside `resolvent.json` and are left unchanged.
- Fix the methods appendix naming the research session's job as screening and extraction only. It now names grouping studies into syntheses too, and a Syntheses section says who grouped each synthesis, how a statistical synthesis was computed and checked, with the SHA-256 of Canary's pooling code that new runs record, and which imported analyses were kept as recorded. Appendices saved by earlier runs keep their label and gain the section when read.

## v0.12.0 on 5th of December, 2026

- Add the first reported evaluation, `EV-dcd68a5b48ba`. It tests gpt-6.1-sol at reasoning effort xhigh on the held-out review Theobald_2021 with coverage-guided and with screen-all selection, and on 20 of the 110 TEST articles of the Yun et al. extraction reference, drawn at random with a seed fixed when the evaluation was frozen. Coverage-guided selection retrieved 17 of the 35 included studies and retained 10 of the 17 it retrieved; screen-all retrieved 11 and retained 5; 66 of 101 reference results were matched. The methods appendix cites it for each selection mode, with the extraction figure.
- Add the comparison of selection modes on the included studies both runs retrieved, and the frozen rule that decides whether screen-all changed a review's answer. A synthesis's estimate is compared only when its effect measure puts it on the analysis scale; otherwise its stated direction is.
- Add pairing of differently worded extraction outcomes and arms by a language model frozen with the evaluation, which sees names only, never values.
- Add a random sample of the extraction split, drawn when the evaluation is frozen, and score only its articles.
- Add `scripts/yun_library.py`, which builds the extraction reference's local text library from PubMed Central.
- Fix screening scores so a record Canary tried and failed to obtain counts as selected for full-text review.
- Fix extraction scores so a value is read as the number it starts with, such as `61.07 (95% CI 55.42–66.71)`, and so a result's outcome is the one its study table row names.
- Fix the evaluation view's error lists to name the paper, the Canary result and the selection mode.

## v0.11.0 on 3rd of December, 2026

- Add author disclosures to a review. Authors record the review's description, rationale, registration, protocol location, amendments and their reasons, financial and other support, the role of funders and sponsors, competing interests and how they were managed, and where each kind of material can be found, from the dashboard's Review decisions form or as `disclosure:FIELD` decisions. Canary also reads the registration, rationale and amendments the review already supplied. The methods appendix lists every field, keeps an unanswered one visible and shows statements that disagree. Only an HTTPS address on a public host counts as a public link; a local path is kept as a location readers cannot open. Material shared on request is flagged until a contact is given. Checklist items 24 to 27 are answered from the disclosures.
- Add the PRISMA 2020 for Abstracts answers to the checklist, drawn from the same record as the methods appendix: each source searched and its last search date, each synthesis, the distinct-study count and participant totals, the setting of each study, each synthesis's studies, participants, summary estimate and direction, the review's limitations, and the funding and registration disclosures. A total the record cannot settle stays open, so a paper count never stands in for a study count, and an unanswered disclosure says so. A Materials and what the bundle keeps panel states where readers can get each material and whether the bundle keeps passages, source links or full papers.
- Add a draft title to the checklist and the HTML report. The draft is the authors' description, and Canary adds the systematic-review label only when the saved records show every planned search finished and every retrieved record left after removing duplicates was screened. Otherwise it names each unfinished step, such as a search that stopped after five pages or records awaiting a decision; an evaluation score has no effect.
- Fix the Review decisions dialog staying open when the page changes.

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
