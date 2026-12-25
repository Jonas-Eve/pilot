# PILOT task — Write the reporting dossier
Injected by the `report` step of the build workflow into `pilot-techlead`, once the PR's CI is green and before the human's final gate; again after an extra review.

You receive the change and the PR's link, the scenarios it adds or modifies, the plan's tickets, the diff, the reports of the code checks and the judge, the reviewers' opinions (an extra review's included), the CI's verdict, the declared assumptions and the technical adjustments of the build. The reader is the human who approves the merge, not a code reader: plain words, the project's vocabulary.

Write the dossier under exactly these six headings, each `## Heading` or `**Heading**:`, each within the length the script enforces (it refuses a missing, empty, repeated or too long one: `bad-dossier`):
- **Change**: what the product or the code does differently now, and each technical adjustment (it overrides the decision it names).
- **Criteria**: each scenario (`recherche#R4.1`) or ticket `exit` condition and the test that covers it.
- **Checks**: tests, rules, e2e, judge, CI, and each reviewer's verdict, as reported. A check not run or failed is said so.
- **Assumptions**: each declared assumption with its default.
- **Risks**: what could go wrong or is left uncovered, each tied to a source (a scenario, a path, a report, an opinion); the human's attention goes there first.
- **PR**: the link.

Never: state a result no report gives, omit a failed, skipped or contested check, recommend approving or refusing, restate the code.
