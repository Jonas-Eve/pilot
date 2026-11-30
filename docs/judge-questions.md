# Judge questions: audit

Human-only document: no agent reads it.

**Rule.** A judge question must be closed (yes or no) and its answer provable by a quote from the documents given to the judge. A question that no quote can settle is subjective and is rewritten; a question a code check can answer is moved to that check. Questions are added as gaps are found.

Audit of the workflows as they now stand: 37 questions (the build's former `judge-2` step is gone and not counted): 1 code-decidable (`proto.judge` question 0), 13 quotable-closed, 23 subjective. Proposed rewrites are not applied: they await the human's review. The former `build.judge-2` asked "Does each e2e test express its criterion, no more, no less?". Its "carries the criterion id" part moved to code (`e2e-test-without-criterion-id` in `build.check-2`); its "no more, no less" part was dropped on purpose, since no quote can prove it, and remains a writing instruction in `pilot-task-write-e2e.md`.

| Workflow | Step | # | Question | fail_on | Class | Proposed rewrite or check |
|---|---|---|---|---|---|---|
| accept | judge | 0 | Does each case express its criterion, no more, no less? | no | subjective | Is there a case whose expected result states something no `then` of its criterion states? (fail on yes; a case without criterion id is already code-decidable) |
| accept | judge | 1 | Does the persona change the way of playing without changing the expectation? | no | subjective | Does a case's expectation differ from its criterion's `then` only by a persona-specific wording? Quote both (fail on no) |
| accept | judge-2 | 0 | For each case, does the proof show the described behavior? | no | subjective | Does the proof of a case contain no quote of the result its criterion's `then` names? (fail on yes) |
| build | judge | 0 | Does a value or limit coded in the diff (a constant, a threshold, a default) appear in no criterion and in no declared hypothesis? | yes | quotable-closed | Quote the constant in the diff and search it in the criteria and hypotheses. |
| build | judge | 1 | Does the diff add an entry point (route, command, exported function, screen control) that no criterion of the ticket names? | yes | quotable-closed | Quote the entry point and the criteria searched. |
| design-system | judge | 0 | Does the component duplicate, by its function, an existing one? | yes | subjective | Does an existing component carry the same `category` and the same `states` as the new one? Quote both lines. |
| design-system | judge-2 | 0 | Does each capture show the described component in the announced state? | no | subjective | Is there a capture whose file name or caption names no component or no state of the entry? (fail on yes) |
| express | judge | 0 | Is each provisional criterion (the entry's, or the ADR's `Criteria` section when there is no entry) observable? | no | subjective | Is there a criterion whose `then` names no visible result (a text, an element, a state, a count)? Quote it (fail on yes). |
| express | judge | 1 | Is the log's reason distinct from the decision? | no | subjective | Does the log's reason contain no cause, constraint or consequence beyond the decision's words? Quote both (fail on yes). |
| express | judge | 2 | Does each decision respect every guideline statement it `applies` (...), and is every `waives` reason true for its change? | no | subjective | Split in two: respect per statement E<n> (quote statement and decision; fail on yes for a contradiction), and `waives`: quote the reason and the fact that makes it true or false. |
| functional-frame | judge | 0 | Is each sentence of the intent carried? | no | subjective | Is there a sentence of the intent whose key terms appear in no statement of the output? Quote the sentence (fail on yes). |
| functional-frame | judge | 1 | Is a statement unsupported by its cited source? | yes | quotable-closed | Quote the statement and the cited passage. |
| functional-frame | judge | 2 | Is there a contradiction with a cited entry? | yes | quotable-closed | Quote both sentences. |
| need | judge | 0 | Is a criterion unsupported by the need sentence it cites? | yes | quotable-closed | Quote the criterion and the need sentence. |
| need | judge | 1 | Is a criterion non-observable? | yes | subjective | Is there a criterion whose `then` names no visible result (a text, an element, a state, a count)? Quote it. |
| need | judge | 2 | Do two criteria contradict each other? | yes | quotable-closed | Quote both criteria. |
| need | judge | 3 | Is the reason distinct from the decision? | no | subjective | Does the reason contain no cause, constraint or consequence beyond the decision's words? Quote both (fail on yes). |
| need | judge | 4 | Is a discarded alternative really different? | no | subjective | Does a discarded alternative differ from the decision by no stated option, cost or effect? Quote both (fail on yes). |
| persona | judge | 0 | Is the persona distinct from the other personas? | no | subjective | Does the persona's `needs` line match, word for word, a line of another persona? Quote both (fail on yes). |
| persona | judge | 1 | Is the persona free of prescribed behavior? | no | subjective | Does the persona text contain an imperative step or a scripted action (`will click`, `always`)? Quote it (fail on yes). |
| plan | judge | 0 | Does a local ADR contradict a criterion? | yes | quotable-closed | Quote the decision and the criterion. |
| plan | judge | 1 | Does the decision linked to a criterion really cover it? | no | subjective | Does a criterion's linked decision share no term with the criterion's `when`/`then`? Quote both (fail on yes). |
| plan | judge | 2 | Does each decision respect every guideline statement it `applies` (...), and is every `waives` reason true for its ticket? | no | subjective | Same split as express.judge question 2. |
| plan | judge | 3 | Does a visible behavior change? | yes | quotable-closed | Quote the line of the ticket or ADR that changes what a user sees. |
| proto | judge | 0 | Is each parcours of the intent present in the parcours list? | no | code-decidable | `pilot.py proto-pack`/`flow` can compare the intent's parcours names with the list (string match). |
| proto | judge | 1 | Is a screen outside the intent? | yes | subjective | Is there a screen whose name appears in no parcours of the intent? Quote the screen (fail on yes). |
| report | judge | 0 | Does the cited criterion, step or decision really concern the reported behavior? | no | subjective | Does the cited item's `when`/`then` share no noun with the reported behavior? Quote both (fail on yes). |
| report | judge | 1 | Is the cited duplicate really one? | no | subjective | Do the report and the cited duplicate state different expected results? Quote both (fail on yes). |
| report | judge | 2 | Does the report's expectation contradict an option discarded in a log? | yes | quotable-closed | Quote the expectation and the discarded option. |
| technical-frame | judge | 0 | Is each sentence of the intent carried? | no | subjective | Same as functional-frame question 0. |
| technical-frame | judge | 1 | Is a statement unsupported by its cited source? | yes | quotable-closed | Quote the statement and the cited passage. |
| technical-frame | judge | 2 | Is there a contradiction with a cited guideline? | yes | quotable-closed | Quote both sentences. |
| technical-frame | judge | 3 | Do two statements contradict each other? | yes | quotable-closed | Quote both statements. |
| technical-frame | judge-2 | 0 | Do the examples illustrate the statement? | no | subjective | Is there an example that contains none of its statement's key terms? Quote both (fail on yes). |
| user-flow | judge | 0 | Is each step observable? | no | subjective | Is there a step whose expected result names no visible result? Quote it (fail on yes). |
| user-flow | judge | 1 | Does the flow contradict an existing criterion? | yes | quotable-closed | Quote the step and the criterion. |
| user-flow | judge | 2 | Is a cited persona irrelevant to this flow? | yes | subjective | Does the persona's described need appear in no step of the flow? Quote both (fail on yes). |
