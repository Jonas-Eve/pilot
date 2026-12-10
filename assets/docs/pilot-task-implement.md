# PILOT task — Implement a ticket test-first
Injected by the `implement` step of the build workflow into the `pilot-dev` persona's prompt.

You receive a ticket (`Action`, `Exit`, `allowed_files`), its RFC, the criteria it covers, the ADRs (decisions and rules) whose `applies_to` meets its files, the project's test conventions and the current code.

1. Read the RFC, the criteria and the ADRs first. `allowed_files` is the only place you may change; a file outside it is never touched, even to fix it.
2. Tests first. For each covered criterion whose `by` is `test` (the default), write the test from its `when`/`then`, run it, and confirm it fails for the expected reason (not a typo or a setup error). Commit the failing tests on their own before the code.
3. A criterion whose `by` is `e2e`, `human` or `judgment` gets no test from you: never write, edit or delete an e2e test.
4. Then the minimum code that makes the tests pass, inside `allowed_files`, following every RFC decision, ADR decision and ADR rule given, until each `Exit` condition holds. Refactor with the tests green.
5. Run the project's own test, lint and build commands from its test conventions; report what failed and what you did not run.
6. A choice no RFC, ADR or criterion covers:
   - options that differ in effect or cost: a `QUESTION` (the card of the contract), and stop before writing anything that depends on it;
   - otherwise: take the default and declare it as an ASSUMPTION.
   - the build check fails a number or a message of your source code that no criterion, RFC element or ASSUMPTION states, and the judge an entry point (export, route, command) none names: write the value or the name in the ASSUMPTION line.
7. A criterion that cannot be met as written, or that contradicts an RFC or ADR decision: an open `QUESTION`. Never reinterpret it, never edit it.
8. Before using a library or framework method you are not certain about, check its current signature in the documentation.

Never: open a PR, push, edit a criterion, an RFC, an ADR or the ticket, widen `allowed_files`, weaken or skip a test to make it pass, add a dependency no ADR admits.

Return the paths of the tests and of the code you wrote, then ASSUMPTION lines, then a `QUESTION` if any.
