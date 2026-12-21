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
