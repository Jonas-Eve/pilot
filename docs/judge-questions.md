# Judge questions: audit

Human-only document: no agent reads it.

**Rule.** A judge question must be closed (yes or no) and its answer provable by a quote from the documents given to the judge. A question that no quote can settle is subjective and is rewritten or removed; a question a code check can answer is moved to that check. A kept question fails on `yes`: the judge must quote the case that makes it fail, so an absence ("no criterion states...") is asked as the existence of a case ("is there a case whose..."). Every document a question quotes is in the `in` of its step (`JudgeTests.JUDGE_INPUTS` fixes them); a document too large to be served whole is selected by script, index first.

Audit of the workflows as they now stand: 15 questions, all closed with `fail_on: yes`.

**Not moved to code, on purpose.** A contradiction (need 2, plan 1 and 2, technical-frame 1 and 2), a ticket with one goal, an `Exit` anyone can decide, an `expected` that restates its `then`, a parcours of a free-text intent: code can only pre-select by shared words, and skipping the judge on a lexical miss would lose real contradictions. The judge stays, now with its quotes checked.

**Limit.** A `yes` proves the existence of a case by its quote, never an absence: a defect the judge does not think to look for passes. An observability question (need 1) quotes the criterion or step itself, so it catches only the plainly non-observable; the human gate keeps the rest. For a `waives`, the judge checks that the statement is respected, not that the waiver's reason is true: the human reads the reason at the gate. A capture's content (design system, Recette) is read only by the human at the gate.

| Workflow | Step | # | Question | fail_on | Class | What the quote shows |
|---|---|---|---|---|---|---|
| accept | judge | 0 | Is there a case whose `expected` states a result that no `then` (or step `result`) of its `source` criterion states? | yes | closed | the case's `expected` and the `then` (or step `result`) of its source criterion |
| accept | judge-2 | 0 | Is there a case whose proof (or comment) contains no passage naming the result that the `then` of its source criterion states? | yes | closed | the case's proof or comment and the `then` of its criterion (the test plan gives the case's source). A capture's content is not text: only the human reads it, at the gate |
| build | judge | 0 | Is there an entry point added by the diff outside the test files and their fixtures (a route, a command, an exported function, a screen control; quote it) that no criterion and no RFC component names? | yes | closed | the passage the question names, quoted |
| need | judge | 0 | Is there a criterion whose `when` or `then` asserts something (a condition, a value, a result) that neither the need nor the request states? | yes | closed | the passage the question names, quoted |
| need | judge | 1 | Is there a criterion whose `then` contains no phrase naming a text, an element, a state or a count shown to the user? | yes | closed | the criterion's `then` |
| need | judge | 2 | Is there a pair of criteria, in the proposed entries or between one and an existing entry, that cannot both hold? | yes | closed | the passage the question names, quoted |
| plan | judge | 0 | Does a decision, contract, state or edge case of an RFC change what a user sees or obtains (a text, an element, a state, a count) that no targeted feature's criterion states? | yes | closed | the passage the question names, quoted |
| plan | judge | 1 | Does an RFC decision state the opposite of a criterion's `then` of a feature it targets? | yes | closed | the passage the question names, quoted |
| plan | judge | 2 | Does an RFC decision contradict a rule of an ADR whose `applies_to` meets its components? | yes | closed | the passage the question names, quoted |
| plan | judge-2 | 0 | Is there a ticket whose `Action` pursues more than one goal, so that it could not be merged alone without leaving the product broken? | yes | closed | the passage the question names, quoted |
| plan | judge-2 | 1 | Is there a ticket whose `Exit` conditions do not let anyone decide it is done? | yes | closed | the passage the question names, quoted |
| proto | judge | 0 | Is there a parcours named in the intent that is absent from the list of parcours? | yes | closed | the parcours in the intent and the list of parcours |
| technical-frame | judge | 0 | Is there a decision or a rule whose text asserts something (a term, a number, a condition) that the technical intent does not state? | yes | closed | the passage the question names, quoted |
| technical-frame | judge | 1 | Does a decision or a rule assert the opposite of a decision or a rule of an accepted ADR listed in the inputs? | yes | closed | the passage the question names, quoted |
| technical-frame | judge | 2 | Is there a pair of rules of these entries that cannot both hold? | yes | closed | the passage the question names, quoted |

## Moved to code checks

Historical: some entries below name checks of workflows removed in v13 (express, functional-frame, user-flow, persona); their rules now live in the `need` workflow's checks.

Question numbers below are those of the earlier audit. The choices are constants of `scripts/pilot_checks.py` (`STOP_WORDS`, `TOKEN_MIN`, `STEM_MIN`, `STEM_PLURALS`, `STEM_SUFFIXES`, `RESTATE_JACCARD`, `INTENT_COVERAGE`, `PERSONA_JACCARD`, `PRESCRIPTIVE`, `PRESCRIPTIVE_START`); a word is a run of letters of at least 3 characters, lowercase, outside the French and English stop words (negations are kept), stemmed in three ordered steps, each only if at least `STEM_MIN` letters remain: a plural `es`/`s` (`STEM_PLURALS`, never `s` after `ss`), then the first matching entry of `STEM_SUFFIXES` (-ation, -ively, -ment, -ive, -ing, -ed, -ly), then a final `e`, so "insensitive" and "insensitively" match; a short word whose plural `STEM_MIN` blocks (`boxes` vs `box`) does not meet its singular (a conservative false negative). Each is conservative: a check fails only on what is plainly wrong, and what it cannot see stays with the validator and the gate.

- design-system, former judge question 0 (duplicate component): `component-duplicate` in `design-system.check`, two components with one `category` and the same non-empty `tokens`, one of them new or changed since `origin/main`. A duplicate with other tokens is left to the validator and the gate.
- design-system, former judge-2 question 0 (captures): `capture-missing` in `design-system.check-2`, each state of each component needs a capture whose file name starts with `<Component>-<state>` (`--arg entry`, `--arg captures`). A capture of the right name that shows something else is left to the human at gate 2.
- technical-frame question 0 (intent carried; formerly also functional-frame, removed in v13): `intent-sentence-not-in-source` (a sentence of `--arg intent` is contained in no Source sentence, and fewer than 70% of its words are in the Sources together) and `source-without-statement` (a Source sentence no statement cites, except one naming an entry of `replaces`), in `technical-frame.check`. A statement that cites a Source and says something else is the judge's question 1.
- build former question 0 (a literal no spec text states): `literal-unexplained` in `build.check`, a number (other than 0, 1, 2, -1) or a prose string of the source diff (tests, fixtures, comments, imports left out) that no ticket, RFC, covered feature, applicable ADR or declared assumption states. Build is the compiler of the intermediate language: an undeclared constant is an error, `run note --assumption` declares it.
- build question (an entry point no spec text names): `entry-point-unexplained` in `build.check` lists the added exports, routes, commands and top-level definitions whose name no spec text carries; the judge runs (`only_if` `build.entry-points-unexplained`) only on that list, never on a diff with none.
- need question 0 and technical-frame question 0, the values: `value-not-in-need` (`need.check`, with `--arg need`) and `value-not-in-intent` (`technical-frame.check`), a number or a quoted text of a criterion, rule, edge case, step, decision or ADR rule that neither the need or the intent nor an existing entry states. The judge keeps the words that assert something without a value.
- Every judge, the quotes: `pilot.py judge --doc FILE` checks that each quote is found in the documents given (`quote-not-found`), as the task doc says; a quote invented by the judge no longer fails a run.
- proto question 1 (screen outside the intent): `screen-without-parcours` in `proto.check`, a `data-screen` with no `data-parcours` on or inside it whose name is quoted nowhere else in the page (nothing links to it). A parcours inflated with an unrelated screen passes.

The persona workflow and the design-system workflow have no judge step left (`drop` in their data).

## Removed

- accept judge question 1 (the persona changes the way of playing, not the expectation): redundant with question 0, which already compares each case's expectation with its criterion.
- technical-frame judge-2 (examples illustrate the statement): `technical-frame.check-2` runs the rule on the examples (`example-fails`, `injected-violation-not-detected`, `statement-without-rule`); a `pass` example unrelated to its statement is the one thing lost. The step is gone.
- The build judge's `Diff tests` input: no question reads it.

## Kept as judge questions on purpose

- plan question 1 (the decision covers the criterion): code cannot compare a technical decision with a functional criterion; the question quotes both.
- proto question 0 (each parcours of the intent is listed): the intent is free text, so code cannot extract its parcours; `parcours-without-screen` already checks the list against the HTML.
