---
name: pilot-need
description: "Runs the need workflow: a request becomes a change (changes/CHG-nnn/: the requirements and scenarios it adds, modifies or removes per capability, the personas and the vision it touches), validated by human F at one gate (when the mode `gate` opens it), merged by one docs PR; /pilot-tech then designs it and /pilot-build builds it. Takes a raw request, an accepted prototype or a change sent back for rework. Also the way to change or retire a requirement, a persona or the vision."
argument-hint: "\"<request>\" [--proto <prototype run>] [--gate always|smart|never] | --rework <CHG-nnn> | --resume <run> [--reply <json>] [--unattended] | any form takes [--parent <run>] and a trailing [--who <login>]"
---

# PILOT — need

Read `.pilot/pilot-process.md`, `.pilot/pilot-link-runner.md`, `.pilot/pilot-link-knowledge.md` and `.pilot/pilot-link-wiki.md`, then run workflow `need`: `python3 .pilot/pilot.py run start need` (no target; `--data '{"gate": "<mode>"}'` when `--gate` was given), the change id is `pilot.py change next-id`, except with `--rework <CHG-nnn>`: that id, its `changes/<ID>/` rewritten in place. Human F decides at the single gate; no human T.

**Input.** The request as the human wrote it. `--proto <run>`: the prototype run must have ended `accepted` (`pilot.py run show <run>`); its parcours are the `parcours` the checks read: each must appear in a scenario. `--rework <CHG-nnn>`: the change to reframe (sent back by build or accept) and the reason are the request. Changing or retiring an existing requirement, persona or the vision is an ordinary request: the change MODIFIES or REMOVES it (a REMOVED block carries its reason).

**Not a change.** When the audit asks that the request is a rule of the code or an interface element and the human agrees, end the run (`run end <run> --result abandoned`) and offer `/pilot-tech` (a rule of the code) or `/pilot-proto` (an interface element) with the request.

**Specific.** The `end` step is the merge of the docs PR: the change is `approved` on `main`, nothing else is created. The next workflow is `/pilot-tech <CHG-nnn>`.
