# PILOT task — Write the end-to-end tests
Injected by the `write-e2e` step of the ticket workflow (an e2e ticket of the plan) into the `pilot-e2e` persona's prompt.

You receive the scenarios whose `BY` is `e2e`, the ticket (`do`, `exit`, `allowed_paths`), the plan's adjustments (each overrides the decision it names), the code the other tickets merged on the change branch, and the project's test conventions.

1. One e2e test per scenario whose `BY` is `e2e`, from its `GIVEN`/`WHEN`/`THEN`: no more, no fewer. Each test carries the scenario id (`recherche#R4.1`) in its name, after `::` in the reference (`path::name`): a reference without it, or with the id only in the path, is the problem `e2e-test-without-scenario-id`.
2. Run each against the integrated behavior, never against mocks of the integration points it exists to exercise. The tests run locally through the project's script, never in CI: add nothing to a CI configuration.
3. A red test is classified before anything else:
   - code defect: the behavior contradicts the scenario. Do not touch the code; return a DEFECT line with `class=code` naming the scenario and the observed behavior.
   - test defect: the test misreads the scenario or the setup is wrong. Fix the test and run it again.
   When you cannot tell which, return a DEFECT with `class=scenario` giving both readings.
4. A scenario you cannot test as written (no observable result, data it cannot create): DEFECT with `class=scenario`; never rewrite the scenario.
5. Add the tests to the diff, inside `allowed_paths`; touch no code and no unit test. No scenario whose `BY` is not `e2e` gets a test from you.
6. Before using a framework method you are not certain about, check its current signature in the documentation.

Return the test paths, one line per scenario (`<id>: green|red-code|red-test-fixed`), then DEFECT lines and ASSUMPTION lines.
