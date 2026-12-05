---
name: pilot-need
description: "Runs the need workflow: a request becomes the wiki entries it creates or changes (features, user flow, personas, the vision), validated by human F at one gate, merged by one docs PR, and one story at to-plan for the plan. Takes a raw request, an accepted prototype, an entry sent back for rework, or a report qualified as uncovered. --edit and --remove of a feature, user flow, persona or the vision go through it too."
argument-hint: "\"<request>\" [--proto <prototype run issue>] | --rework <run issue> | --from-report <issue> | --edit <id> \"<change>\" | --remove <id> | --resume <run issue>"
---

# PILOT — need

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `need`. Human F decides at the single gate; no human T.

**Input.** The request as the human wrote it. `--proto N`: the prototype run must have ended `accepted` (`pilot.py run show N`); its parcours are the `parcours` the checks read: each must appear in a step of a user flow or in a criterion's `when`. `--rework N`: the run N carries the question card and the entries to rework; start from them. `--from-report`: the report's qualification and form are the request.
`--edit <id> "<change>"`: the entry's text is part of the need, the change is the request; the run updates that id, never adds one. `--remove <id>`: the entry becomes `deprecated` through the same run (a feature is never deleted).

**Specific.** The `end` step merges the entries at `specified` by the docs PR, then creates one story with `pilot.py ticket create` (`--status to-plan`; the body only lists the features created or changed, one id per line under `Entries:`). No epic, no grouping gate.
