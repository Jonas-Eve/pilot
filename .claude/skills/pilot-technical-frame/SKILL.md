---
name: pilot-technical-frame
description: "Creates or changes an entry of the project's technical frame, kept in architecture/: an ADR (a transverse decision and its rules), a runbook (how to operate the product) or the overview. \"<concern>\" creates; --edit <id> \"<change>\" changes entry <id>. Runs the `technical-frame` workflow (architect leads the discussion, code checks, judge, validator, a first gate on the entry, then the implementation of its `by: rule` rules and a second gate only if there are any, one PR). Works no ticket; the RFCs and ticket files are written by /pilot-plan; questions about the architecture are /pilot-architecture."
argument-hint: "\"<concern>\" | --edit <id> \"<change>\" | --resume <run id> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
disable-model-invocation: true
---

# PILOT technical frame — `pilot-technical-frame`

Read `.pilot/pilot-link-knowledge.md`, `.pilot/pilot-link-architecture.md`, `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md` first: the runner file says how any workflow runs. Claims no ticket.
Run `python3 .pilot/pilot.py doctor --no-wiki` instead of the runner's first step.

- **Module.** `python3 .pilot/pilot.py module list`: with `architecture` off or `architecture/` missing, say so and propose `python3 .pilot/pilot.py module enable architecture`; on a yes go on, on a no stop.

Runs the **`technical-frame`** workflow: `python3 .pilot/pilot.py run start technical-frame` (no ticket); `--resume <run id>` is `run resume <id>` instead, then the runner's loop.

- **Intention.** The human's text: the concern, or the change to entry `<id>` (`arch show <id>` first; a `superseded` ADR is history, say so and stop: a new ADR replaces it). A free text with no flag is the same run; ask for the intention when none was given. An ADR that comes with one feature is not written here: point at `/pilot-plan`.
- Specific to it: the run ends by one PR, merged only after its gate(s); an ADR that replaces another sets the old one `superseded`.

## Report

The PR (or "nothing to change"), what is unverified, and what only a human can do.
