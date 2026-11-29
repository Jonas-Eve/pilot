---
name: pilot-build
description: "Runs the build workflow on a ready ticket: the dev writes its tests first, then the code; a validator, code checks and a judge, then a review of the local diff by the PM, architect and designer where they apply, e2e tests, and finally one PR that only has to pass the CI before the script merges it. Asks a human only when a choice is covered by nothing, and for the final gate before the merge unless the project or the ticket waives it."
argument-hint: "[<ticket issue>] | --resume <issue>"
---

# PILOT — build

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `build`. No human is needed unless a question is raised or the final gate applies.

**Target.** First `pilot.py reconcile` (a dependency merged by hand otherwise leaves its dependents `depends-on-open`; push its `events`). The number given, else `pilot.py pool build`: a story left unsplit or a task, `ready`, no open "Depends on #N". `resolve`, then `claim build <issue> --mode …` before any work.

**Specific.** Write result files under `.pilot/` (the diff ignores it). The checks read the project's results: the checks run the configured `commands.test|rules|mutation|coverage` (build.check) and `commands.e2e` (build.check-2) themselves and ignore the booleans you supply for them; run a command yourself only for a key not configured. Write the JSON the checks list (`build.check`: pass `--arg scope=<ticket scope terms>` too, and give the architect reviewer the `guidelines-to-judge` of `pilot.py check build.guidelines --arg scope=<terms>`; `scope_globs` and `test_refs` as `path` or `path::name`; it reads the diff from git itself; the dev's `diff_paths` is a fallback only when git cannot answer). The e2e tests run locally by script, never in CI. Before the PR, flip each entry whose last open criterion this ticket completes to `implemented` (`pilot.py wiki set <id> --status implemented`). Open the PR only after the review, the e2e tests and every check have passed (`pilot.py pr open`, its body carrying a `Ticket: #<issue>` line; a PR already open is reused with its body unchanged); wait for the CI (`pilot.py pr ci`). Then `pr merge <n> --require-ticket`, the only merge: it marks the ticket `merged` (open until the Recette) and derives its parent; push the `events` it returns. On `no-ticket-line` (a PR opened before the rule), add the line (`gh pr edit <n> --body "$(gh pr view <n> --json body -q .body)"$'\n\nTicket: #<issue>'`) and merge again.
