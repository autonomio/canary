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
