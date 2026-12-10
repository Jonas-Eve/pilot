---
name: pilot-accept
description: "Runs the accept workflow (the Recette): verifies on the deployed main, by a human or an AI, that a built feature, user flow or RFC behaves as described, optionally as a persona. One PR marks what passed `verified`, purges the target's tickets and carries the record; a failed criterion gets a correction ticket."
argument-hint: "<FEAT-nnn | UF-nnn | RFC-nnn> [--executant human|ai] [--persona <PERSONA-nnn>] [--version <deployed version>] | --resume <id> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
---

# PILOT — accept

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `accept`. Human F (feature, user flow) or human T (RFC) validates the record when the executant is the AI; with a human executant their verdict is the validation.

**Target and choices.** The target is at `in_build` and every ticket of its work is `merged`. `--version` names the deployed version to test (default: the project's `version` command). `--persona` orients the cases. Without `--executant`, ask the human who plays the Recette (AI or human), proposing the project's default (`pilot.py config get executant`); the choice is stored in the run data (`pilot.py run note <run> --data '{"executant":"ai"}'`); a criterion `by: human` or `by: judgment` forces the human. The persona only orients how the cases are played, never the expected result.

**Specific.** The deployed version comes from the project's `version` command; it must contain the merges. The record is the PR body. At the end: for a failed criterion, `pilot.py ticket bug <TICKET> --criterion <FEAT-nnn#ACn> --comment …` writes a `BUG-` file at `ready`; on ok, `pilot.py wiki set <id> --status verified` (a user flow once all its features are) and `arch set RFC-nnn --status verified` (once all its targets are); the PR deletes the target's merged and failed ticket files. Then `pr open --run <run>` and `pr merge <n>`.
