---
name: pilot-build
description: "Runs the build workflow on a ready ticket file, or on an RFC, a feature or a user flow (one session per ready ticket): the dev writes its tests first, then the code within the ticket's allowed files; code checks, a judge and a validator, then a review of the local diff by the PM, architect and designer where they apply, e2e tests, and finally one PR that only has to pass the CI before the script merges it. Asks a human only when a choice is covered by nothing, to confirm the sessions an RFC, a feature or a flow opens, and for the final gate before the merge unless the project or the run waives it."
argument-hint: "[<TICKET-nnn | BUG-nnn | RFC-nnn | FEAT-nnn | UF-nnn>] [--gate always|features|smart|never] | --resume <TICKET-nnn> [--reply <json>] [--unattended]"
---

# PILOT — build

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `build`. No human is needed unless a question is raised or the final gate applies.

**Target.** The id given, else `pilot.py pool build`: a ticket file at `ready` whose `depends_on` are merged and that no claim holds. `resolve` (a ticket whose `depends_on` are open answers `start` with `waits_on`: the run starts and waits), then `run start build --target <id>` (with `--data '{"gate": "<mode>"}'` when `--gate <mode>` was given: it replaces the project's `gate.build` for this run; a `--resume` keeps the gate the run started with) claims it before any work.

**An RFC, a feature or a user flow.** Given such an id, skip `resolve` and `run start`: `pilot.py pool build --of <id>` lists what to launch: `launch` (each ticket with its `waits_on`), `skipped` (claimed, merged, not ready, a failed dependency), `rfcs_without_tickets` (they need `/pilot-plan`). Nothing to launch: say why and stop. Else show the list and its count, ask for confirmation, then open one session per ticket with `create_session`, passing `source_url` (this project's repository, `git config --get remote.origin.url`) and its default branch as `source_revision`: without them the session starts in an empty directory and finds neither the skill nor the ticket. Its prompt starts with words, never a slash: "Run the PILOT build workflow on <TICKET-nnn>: /pilot-build <TICKET-nnn>", followed by `--gate <mode>` when one was given. No `create_session`: print the commands, one per ticket. This session starts no run of its own.

**Waiting on dependencies.** When `run advance` answers `waiting` on `ticket-deps-merged`, run `pilot.py run park`, call `subscribe_pr_activity` on the open PR of each ticket in `waits_on` (`pilot-run/build/<ticket>`), tell the human the run is paused on them, and end the turn. On the event that merges the last of them, `run resume <run>` and go on; a dependency that ends `failed` is refused by the claim check, not waited for.

**Specific.** Write result files under `.pilot/` (the diff ignores it and the generated `index.md`). The checks run the configured `commands.test|rules|mutation|coverage` (build.check) and `commands.e2e` (build.check-2) themselves and ignore the booleans you supply for them; run a command yourself only for a key not configured. Write the JSON `build.check` lists (`--arg ticket=<id>`; `test_refs` as `path` or `path::name`, keyed by criterion id `FEAT-001#AC1`; it reads the diff from git itself). Give the architect reviewer the `rules-to-judge` of `pilot.py check build.rules --arg ticket=<id>`. The e2e tests run locally by script, never in CI.

**Statuses.** Before the PR, write the ticket `merged` and, where still `specified`, its RFC and the features and user flows it targets `in_build` (`pilot.py wiki set` / `arch set`): the PR carries them. Open the PR only after the review, the e2e tests when required and every check have passed (`pilot.py pr open --run <run>`), then `pr merge <n>`, the only merge.

**The dossier.** A refusal `bad-dossier` of `run note --data '{"dossier": …}'` at `report` lists the defects of its six headings: have the techlead rewrite it (still malformed after two refusals, it is kept and shown as unchecked).
