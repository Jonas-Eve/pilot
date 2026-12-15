---
name: pilot-accept
description: "Runs the accept workflow (the Recette): verifies on the deployed main, by a human or an AI, that the requirements of a capability (or one requirement) behave as their scenarios state, optionally as a persona. One PR records what passed in wiki/verified.json with the record; a failed case creates a fix change for /pilot-build."
argument-hint: "<capability | capability#R<n>> [--executant human|ai] [--persona <P<n>>] [--version <deployed version>] [--gate always|smart|never] | --resume <id> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
---

# PILOT — accept

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `accept` on the target (`pilot.py pool accept` lists the capabilities with unverified requirements). Human F validates the record when the executant is the AI and the mode `gate` opens the gate (`--gate <mode>` replaces the project's for this run, as in `/pilot-build`); with a human executant their verdict is the validation.

**Target and choices.** The target is merged on `main`. `--version` names the deployed version to test (default: the project's `version` command; it must contain the last commit that touched the capability). `--persona` orients how the cases are played, never the expected result. Without `--executant`, ask the human who plays the Recette (AI or human), proposing the project's default (`pilot.py config get executant`); the choice is stored in the run data (`pilot.py run note <run> --data '{"executant":"ai"}'`); a scenario `BY human` or `BY judgment` forces the human.

**Specific.** The `record` step writes `wiki/verified.json` and, for a failed case, a `skip_specs` change `from` the run; then `pr open --run <run>` and `pr merge <n>`. Offer `/pilot-build <CHG-nnn>` for the fix change (always proposed to the human, whatever the gate mode).
