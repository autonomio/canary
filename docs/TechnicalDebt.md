# Technical debt

## TD-001: a cited passage's significance threshold can vouch for a claim's p-value (closed)

Origin: Greybeard pre-PR review of #471.

`envelope_text._cited_test` sends a claim's stated test, such as P<0.05, when any passage the study result cites writes
the same comparison and value. A methods sentence that sets the threshold, as in "P<0.05 was considered significant",
meets that rule though it reports no comparison. Whether such a sentence should count is a decision for the project
owner; until it is made, the rule is applied as written.

Closed in #472: a match in a sentence with "considered", "significant at", "set at", "level of significance" or α does
not count, so the test stays unstated and `test_not_in_result` is listed. Of the tests the five measured runs send from
cited passages, a gastroenteritis table cell and a melatonin results sentence, neither changes.

## TD-002: the Resolvent replay checks each edition alone, not the chain of editions

Origin: pr-prep integrity review of #473.

The replay runs every contribution the suite builds through Resolvent's submission schema and `validate_submission`.
Resolvent also checks a run's editions together in `check_editions`: each replaces the one before by its digest, a
question keeps its wording, and each admitted edition keeps its closure. That check reads admission state (closures and
canonical questions) that a contribution alone does not carry, so the replay does not run it. Canary's own tests cover
the digest chain; no Canary test has ever checked it with Resolvent's code.

## TD-003: a record naming an unknown claim lists that ID as a withheld claim

Origin: Greybeard pre-PR review of #487.

When a contradiction, gap or residue record names a claim ID that no claim carries, finalizing moves the ID to the
record's `withheld_claim_ids`, as it does for a claim that was withheld, and the dashboard shows it under "Withheld
claims". The ID never named a claim. The run issues list the unknown reference (`G1: unknown claim C9`), so the fault
stays visible, but the record's label is wrong. This was so before #487, which made such records withhold nothing
instead of every claim; changing the label changes the projection `verify_final` replays, so it needs its own rule.

## TD-004: no check re-derives a sealed envelope's confidence level from its sources

Origin: pr-prep integrity review of #490.

An envelope's confidence level is read from the study result and the passages it cites when the envelope is built
(`envelope_text.level_in_sources`). Nothing that reads a sealed edition later rebuilds that decision: a stored level
with a span is checked against the claim's statement (`claim_envelopes.check_span`), but a plain decimal level, or an
edition with its `level_not_in_source` issue removed, is accepted as stored. This was so before #490, which sent every
recorded level whether a source stated it or not. Closing it needs the edition check to rebuild envelopes from the
sealed bundle and compare them.

## TD-005: an outcome time point from the claim's words is not checked against the passages it cites

Origin: Greybeard pre-PR review of #497. A claim's own time point, sent at `/outcome/time_point` with origin
`claim_field`, is kept when a linked study result records the same typed time point, and never checked against the
passages the claim cites. The quantity rule of #497 covers doses, durations, ages and sample sizes in the asserted scope
only. This was so on main before #497.

## TD-006: a recorded claim check accepts any issue type string

Origin: pr-prep integrity review of #498. `RecordedClaimCheck` and `RecordedSourceCheck` type `issue_types` as an array
of strings, so a recorded check naming an issue type `AUDIT_ISSUE_TYPES` does not list passes the API contract. Binding
an audit already turns an unknown type into a validation failure; the contract does not pin it. This was so on main
before #498.

## TD-007: a year inside a bracket that closes after it is read as a citation

Origin: pr-prep review of #498. `measurement.name_number` names a year directly followed by a closing bracket as a
publication year, so the end date of a bracketed study period, as in (March 2013–June 2014), is checked neither by the
measurement nor by the cited-figure check, which passes over every number `name_number` names. This was so on main
before #498.
