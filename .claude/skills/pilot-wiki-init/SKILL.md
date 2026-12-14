---
name: pilot-wiki-init
description: "Writes the wiki of an existing area of the product (brownfield, once per area): the PM reads its code, tests and docs and drafts the capabilities it already delivers (requirements and scenarios), validated at one gate by human F and merged by one docs PR. \"<area>\" starts a run. Nothing to build, nothing recorded verified."
argument-hint: "\"<area>\" | --resume <run id> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
disable-model-invocation: true
---

# PILOT wiki init — `pilot-wiki-init`

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md` first: the runner file says how any workflow runs. Claims no ticket.
Run `python3 .pilot/pilot.py doctor --no-wiki` instead of the runner's first step.

Runs the **`wiki-init`** workflow: `python3 .pilot/pilot.py run start wiki-init` (no ticket); `--resume <run id>` is `run resume <id>` instead, then the runner's loop.

- **Area.** The human's text: the folder, module or domain to describe; ask for it when none was given. One run per area: a capability already in `wiki/` is not rewritten here (a change to it is `/pilot-need`).
- Specific to it: the writer may read code; the run ends by one docs PR, merged after its gate.

## Report

The PR (or "nothing to write"), what is unverified, and what only a human can do.
