---
name: pilot-need
description: "Runs the need workflow: a request becomes the wiki entries it creates or changes (features, user flow, personas, the vision), validated by human F at one gate, merged by one docs PR (the plan then takes the `specified` features). Takes a raw request, an accepted prototype or an entry sent back for rework. --edit and --remove of a feature, user flow, persona or the vision go through it too."
argument-hint: "\"<request>\" [--proto <prototype run>] | --rework <entry id> | --edit <id> \"<change>\" | --remove <id> | --resume <run> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
---

# PILOT — need

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `need`. Human F decides at the single gate; no human T.

**Input.** The request as the human wrote it. `--proto <run>`: the prototype run must have ended `accepted` (`pilot.py run show <run>`); its parcours are the `parcours` the checks read: each must appear in a step of a user flow or in a criterion's `when`. `--rework <id>`: the entry to reframe (sent back by plan, build or accept) and the reason are the request.
`--edit <id> "<change>"`: the entry's text is part of the need, the change is the request; the run updates that id, never adds one. `--remove <id>`: the entry becomes `deprecated` through the same run (a feature is never deleted).

**Specific.** The `end` step is the merge of the docs PR: the entries are `specified`, nothing else is created.
