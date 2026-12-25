---
name: pilot-tech
description: "Runs the tech design workflow. A change (CHG-nnn) from /pilot-need gets its technical decisions, which /pilot-build then splits into tickets; a free technical request creates such a change. Writes guidelines, components, runbooks or the overview in architecture/ only for what binds beyond one change (often nothing; a request about those alone creates no change). Gates by the mode `gate`, one PR."
argument-hint: "<CHG-nnn> | \"<technical request>\" | --edit <id> \"<change>\" [--direction \"<text>\"] [--gate always|smart|never] | --resume <run id> [--reply <json>] [--unattended] | any form takes [--parent <run>] and a trailing [--who <login>]"
---

# PILOT tech design — `pilot-tech`

Read `.pilot/pilot-link-knowledge.md`, `.pilot/pilot-link-architecture.md`, `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md` first: the runner file says how any workflow runs.
Run `python3 .pilot/pilot.py doctor --no-wiki` instead of the runner's first step.

- **Module.** `python3 .pilot/pilot.py module list`: with `architecture` off or `architecture/` missing, a request about an entry says so and proposes `python3 .pilot/pilot.py module enable architecture` (on a no, stop); a change is designed without it.

Runs the **`tech`** workflow; `--resume <run id>` is `run resume <id>` instead, then the runner's loop. `--gate <mode>` goes in `run start --data`.

- **A change.** `CHG-nnn`: `resolve tech <id>`, then `run start tech --target <id>`. It designs an `approved` change, or redesigns one whose plan is stale or has a hole (a `build` waiting on it). `--parent <run>` goes to `run start` as is.
- **A free request.** `run start tech`. When it needs code, the writer creates the change: `changes/$(pilot.py change next-id)/` with `change.md` (`status: draft`, `skip_specs: true`, the request as `## Intent`) and `plan.md`. A request about an entry alone (`--edit <id>`: `arch show <id>` first, edited in place) creates no change.
- **Record what was written**, before `check`: `pilot.py run note <run> --data '{"change": "<CHG-nnn or empty>", "entries": "<csv of architecture paths or empty>"}'`, and pass both to the checks as `--arg`. `--direction` is recorded the same way (`direction`) and given to the audit and the writer.
- **Amending the change.** A light adjustment of the delta is made in this run: show it as `git diff origin/main -- changes/<ID>/specs` at the gate. A rethink of the feature is the human's call: `run needs <run> --workflow need`.
- **End.** A change created here is set `status: approved` before the PR is merged; the PR holds the entries and the change with its plan.

## Report

The PR (or "nothing to change"), the change ready for `/pilot-build` if any, what is unverified, and what only a human can do.
