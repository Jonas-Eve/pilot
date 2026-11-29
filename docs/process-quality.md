# Process quality (maintainers; no skill or agent reads this file)

Principle: the agent no longer says what is true. What code can verify, code verifies; the AI layers keep only what no code can decide.

## Project commands run by the checks

`build.check` runs `commands.test`, `commands.rules` and `commands.mutation` itself (`build.check-2` runs `commands.e2e`) and uses their exit code; the output tail goes into the problem's `detail`.
A key that is not configured (absent or empty) executes nothing and keeps the value the runner supplied. `commands.*` come from `.pilot/state.json`: whoever can edit that file controls what the checks execute
(shell, from the project root, 15 minutes at most per command). `mutation` is optional and exits non-zero when mutants survive the changed code (stryker, mutmut… wrapped by the project).

## Changes made outside the process

`pilot.py doctor` carries the non-failing note `unticketed-merges`: among the last 10 PRs merged into the default branch (`closed_pulls`), those whose body has no `Ticket: #N` line (nor a legacy `Closes #N`)
and that change more than documentation (a changed-files call on those few PRs only; documentation is `wiki/`, `architecture/`, `docs/`, `.pilot/`, PILOT's own skills and agents, or any `.md`; a PR whose files cannot be read is listed).
It lists their numbers: code merged outside the workflow is not covered by the criteria. Not done: a drift signal between the commit recorded at `implemented` and later commits on an entry's scope (the entries record no commit).
