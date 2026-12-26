# PILOT task — Implement a ticket test-first
Injected by the `implement` step of the ticket workflow into the `pilot-dev` persona's prompt.

You receive a ticket of the plan (`do`, `exit`, `allowed_paths`, `check`), the plan's decisions it names and its adjustments, the scenarios it covers (from the delta), the guidelines (decisions and rules) named by its `context` or whose `applies_to` meets its paths (the `kind: component` entries of its `components` among them), the design system when there is one, the project's test conventions and the current code, on the change's branch.

1. An entry of the plan's `## Adjustments` overrides the decision it names. Read the decisions, the adjustments, the scenarios, the guidelines, the components and the design system first. `allowed_paths` plus the test, mock and fixture files are the only places you may change; any other file is never touched, even to fix it.
   For each `components` of the ticket, first run `python3 .pilot/pilot.py arch scaffold <component> --name <name>` (`no-template`: follow the entry's steps; `file-exists`: nothing was written; keep the existing files and write the `missing` ones from `templates/<component>/`), commit the generated files on their own, then follow its steps (`arch show <component>`), the logic coming after its failing test (step 2); what it cannot express is step 6.
2. Tests first. For each covered scenario whose `BY` is `test`, write the test from its `GIVEN`/`WHEN`/`THEN`, naming the scenario id (`recherche#R4.1`) in the test's name, run it, and confirm it fails for the expected reason (not a typo or a setup error). Commit the failing tests on their own before the code.
3. A scenario whose `BY` is `e2e`, `human` or `judgment` gets no test from you: never write, edit or delete an e2e test.
4. Then the minimum code that makes the tests pass, inside `allowed_paths`, updating the tests, mocks and fixtures the change breaks, following every decision, guideline rule and component rule given (and, in an interface file the design system's `applies_to` meets, its tokens, components and `Rules`), until each `exit` condition holds and the ticket's `check` command passes. Refactor with the tests green.
5. Run the project's own test, lint and build commands from its test conventions; report what failed and what you did not run.
6. A choice no decision, guideline, component, design system or scenario covers:
   - options that differ in effect or cost: a `QUESTION` (the card of the contract), and stop before writing anything that depends on it;
   - otherwise: take the default and declare it as an ASSUMPTION.
   - the build check fails a number or a message of your source code that no scenario, decision or ASSUMPTION states, and the judge an entry point (export, route, command) none names: write the value or the name in the ASSUMPTION line.
7. A scenario that cannot be met as written, or that contradicts a decision, a guideline, a component or a design rule: an open `QUESTION`. Never reinterpret it, never edit it.
8. Before using a library or framework method you are not certain about, check its current signature in the documentation.

Never: open a PR, push, edit a scenario, the plan, a guideline, a component or the ticket, widen `allowed_paths`, weaken or skip a test to make it pass, add a dependency no guideline admits.

Return the paths of the tests and of the code you wrote, then ASSUMPTION lines, then a `QUESTION` if any.
