---
name: pilot-tech
description: "Runs the tech design workflow. A change (CHG-nnn) from /pilot-need gets its technical decisions, which /pilot-build then splits into tickets; a free technical request creates such a change. Writes guidelines, components, runbooks or the overview in architecture/ only for what binds beyond one change (often nothing; a request about those alone creates no change). Gates by the mode `gate`, one PR."
argument-hint: "<CHG-nnn> | \"<technical request>\" | --edit <id> \"<change>\" | --remove <id> | --resume <CHG-nnn|id> [--reply <json>] [--unattended] | any form takes [--direction \"<text>\"] [--gate always|smart|never] [--parent <run>] and a trailing [--who <login>]"
---

# PILOT tech design — `pilot-tech`

Read `.pilot/pilot-link-knowledge.md`, `.pilot/pilot-link-architecture.md`, `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, `.pilot/pilot-link-wiki.md` (for a change) first: the runner file says how any workflow runs.
In the runner's first step the command is `python3 .pilot/pilot.py doctor --no-wiki`; the rest of the step (the claims) holds.

- **Module.** `python3 .pilot/pilot.py module list`: with `architecture` off or `architecture/` missing, a request about an entry says so and proposes `python3 .pilot/pilot.py module enable architecture` (on a no, stop); a change is designed without it.

Runs the **`tech`** workflow; `--resume <CHG-nnn>` resumes as the runner says for a target; a run with no target is `run resume` of `tech/<name>` (add the `tech/` when the argument lacks it), then the runner's loop. `--gate <mode>` goes in `run start --data`.

- **A change.** `CHG-nnn`: `resolve tech <id>`, then `run start tech --target <id>`. It designs an `approved` change, or redesigns one whose plan is stale or has a hole (a `build` waiting on it). `--parent <run>` goes to `run start` as is.
- **A free request.** `run start tech`. When it needs code, give the writer the next id (`pilot.py change next-id`): it creates the change. A request about an entry alone (`--edit <id>`: `arch show <id>` first, edited in place; `--remove <id>`: the intention is to delete it) creates no change, unless code enforces a removed rule: then give the writer the next id.
- **Record what was written or deleted** (a removed entry's path is in `entries`), before `check`: `pilot.py run note <run> --data '{"change": "<CHG-nnn or empty>", "entries": "<csv of architecture paths or empty>"}'`, and pass both to the checks as `--arg`. `--direction` is recorded the same way (`direction`) and given to the audit and the writer.
- **Amending the change.** A light adjustment of the delta is made in this run: show it as `git diff origin/main -- changes/<ID>/specs` at the gate. A rethink of the feature is the human's call: `run needs <run> --workflow need --intent "<what to rethink>"`; `base-changed` (another change moved a requirement) goes there too. A free request's own change is not on the default branch yet, so `need` writes another: on resume remove `changes/<ID>/`, note the new id as `change` and design that one.
- **End.** The PR holds the entries and the change with its plan. When nothing is to be written, say why and end the run: `run end <run> --result abandoned`.

## Report

The PR, the change ready for `/pilot-build` if any, what is unverified, and what only a human can do.
