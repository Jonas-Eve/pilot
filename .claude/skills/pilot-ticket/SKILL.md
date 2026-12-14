---
name: pilot-ticket
description: "Runs the ticket workflow on one ticket of a plan (CHG-nnn/TCK-nn), normally in a child session opened by /pilot-build: the dev writes its tests first, then the code within the ticket's allowed paths; code checks, a judge and a validator, e2e tests for an e2e ticket, then the ticket branch is rebased and merged into the change's branch. Asks a human only when a choice is covered by nothing, and for the ticket gate when the ticket is sensitive (or the mode asks)."
argument-hint: "<CHG-nnn/TCK-nn> [--gate always|smart|never] | --resume <CHG-nnn/TCK-nn> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
---

# PILOT — ticket

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `ticket`. No human is needed unless a question is raised or the ticket gate applies.

**Target.** The id given (`CHG-nnn/TCK-nn`): `resolve` (a ticket whose `depends_on` are open answers `start` with `waits_on`: the run starts and waits), then `run start ticket --target <id>` (with `--data '{"gate": "<mode>"}'` when `--gate <mode>` was given; a `--resume` keeps the gate the run started with) claims it before any work.

**Branch.** Work on `ticket/<CHG-nnn>/<TCK-nn>`, created from `origin/change/<CHG-nnn>` (`git fetch origin change/<CHG-nnn>`): the plan is on it. The `merge` step rebases the branch onto the change's branch, runs the ticket's `check` again and fast-forwards `change/<CHG-nnn>`; `push-rejected` means another ticket merged first: run the step again. `rebase-conflict` is a plan defect: never resolve it, stop and say so.

**Waiting on dependencies.** When `run advance` answers `waiting` on `ticket.deps-merged`, run `pilot.py run park`, tell the human the run is paused on `waits_on` and will be woken when the last of them merges, and end the turn.

**Specific.** Write result files under `.pilot/` (the diff ignores it and the generated `index.md`). `ticket.check` runs the configured `commands.test|rules|mutation|coverage` (or `e2e` for an e2e ticket) and the ticket's own `check` command itself and ignores the booleans you supply for them; run a command yourself only for a key not configured. Write the JSON it lists (`--arg ticket=<id>`; `test_refs` and `e2e_refs` as `path` or `path::name`, keyed by scenario id `recherche#R4.1`; it reads the diff from git itself). Give the architect validator the `rules-to-judge` of the check. The e2e tests run locally by script, never in CI.
