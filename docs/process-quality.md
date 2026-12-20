# Process quality (maintainers; no skill or agent reads this file)

Principle: the agent no longer says what is true. What code can verify, code verifies; the AI layers keep only what no code can decide.

## Project commands run by the checks

`build.check` runs `commands.test`, `commands.rules`, `commands.mutation` and `commands.coverage` itself (`build.check-2` runs `commands.e2e`) and uses their exit code; the output tail goes into the problem's `detail`.
A key that is not configured (absent or empty) executes nothing and keeps the value the runner supplied. `commands.*` come from `.pilot/state.json`: whoever can edit that file controls what the checks execute
(shell, from the project root, 15 minutes at most per command). `mutation` is optional and exits non-zero when mutants survive the changed code (stryker, mutmut… wrapped by the project); `coverage` is optional and exits non-zero when the lines the ticket changed are not covered by tests (diff-cover… or a wrapper).

## Changes made outside the process

`pilot.py doctor` carries the non-failing note `unticketed-merges`: among the last 10 PRs merged into the default branch (`closed_pulls`), those whose body has no `Ticket: #N` line (nor a legacy `Closes #N`)
and that change more than documentation (a changed-files call on those few PRs only; documentation is `wiki/`, `architecture/`, `docs/`, `.pilot/`, PILOT's own skills and agents, or any `.md`; a PR whose files cannot be read is listed).
It lists their numbers: code merged outside the workflow is not covered by the criteria. Not done: a drift signal listing entries whose scope paths changed after `verifiedCommit` outside a ticket PR. The commit is recorded (`pilot.verifiedCommit`), but a scope term maps to no path: a vocabulary term has only a `meaning` (`formats.json`), and a ticket's `scope_globs` are supplied by the dev at build time, never stored. A mapping would have to be invented, so none is.

## Measurement: seeded defects

`python3 scripts/seeded_defects.py` (maintainers only, never copied; tested in `scripts/test_pilot.py`) builds each seeded defect as a fixture in a temp directory, runs the deterministic checks on it and prints
defect → the check and problem code that caught it, or `none: needs agent/judge`. Seeded, with the check that catches each (`ticket.check`, `need.check`, `build.plan-check`, `ticket.deps-merged`):
a rule violation (stub `commands.rules`), a file outside the ticket's allowed paths, a scenario with no test, a cited test file that does not exist, a failing test (stub `commands.test`), a surviving mutant (stub `commands.mutation`),
added code no test executes (stub `commands.coverage`), a requirement with no SHALL or MUST, a scenario with no BY, a vague word in a result, a filler WHEN, a requirement added under an id the wiki holds,
a ticket covering a scenario no capability states, a scenario no ticket covers, a ticket with no allowed path, a ticket whose dependency is open; plus four that code cannot see:
behavior added inside the allowed paths but outside the scenarios, a test that passes whatever the code does, a scenario whose result names nothing the user sees, two scenarios that cannot both hold.
It measures the share of seeded defects code alone catches (18/20 today): a lower number after a change means a check regressed; a defect to add is one a real build let through. The version 13 defects (a `Need` sentence without criterion, a guideline no decision cites, a persona that copies another, a screen no parcours crosses, …) are no longer seeded: their checks went with the version 13 formats.

Measuring the AI layers is a manual protocol, not automated: take a ready ticket, inject the same defects (especially the two the code lets through) into the implementer's output of a real build, run the workflow to the end,
and count, per defect, which layer stopped it (code check, judge, validator, architect/PM/designer reviewer, human gate) or that none did. Repeat over several tickets and report catches per layer; a defect no layer stops is the gap to close
by a new check if code can decide it, by a sharper question otherwise.

`run advance --override "<reason>"` is a rule of trust: nothing can tell that a human, rather than the agent, typed it. The engine guarantees only that the reason and the discarded outcome (its codes) are recorded in the run's history, and the runner doc's written rule (`pilot-link-runner.md`) limits its use to a human's explicit instruction.

Known gap: no layer any longer checks that an e2e test says what its criterion says; only the criterion id in the test name is checked (`build.check-2`). Not measured by `seeded_defects.py` yet.
