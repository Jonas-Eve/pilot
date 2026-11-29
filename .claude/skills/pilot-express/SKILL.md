---
name: pilot-express
description: "Runs the express workflow: a simplified path to go fast — a hotfix, a core feature, a technical need — for accounts allowed to use it. It writes provisional documentation (need and local ADR), verifies both at once, creates one story without tasks at status ready, then the build workflow builds it in the same session. The Recette stays a separate workflow."
argument-hint: "\"<request>\" [--from-report <issue>] | --resume <run issue>"
---

# PILOT — express

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `express`. The human who asks (human T) stays the counterpart of every question and the gate; the account must hold the express right (the platform decides, not this skill).

**Specific.** The express has no ticket: the runner creates its `run` issue. `--from-report N` starts from a blocking report qualified as a gap (its form and qualification are the request). An express refuses and says why when it would touch a frame, contradict an accepted ADR or guideline, or meet an open ticket on the same criteria: the request then goes through `/pilot-need`. A purely technical need has no need entry (the ADR carries its criteria): `express.check` runs without `--arg entry`. `lock` first reads `data.story` from `pilot.py run show <run>`: if set, create no other story (set its scope with `pilot.py ticket scope <story> --scope <plan scope> --globs <plan globs>` and re-run `express.lock`); otherwise it creates the story with `pilot.py ticket create --level story --type <plan ticket type> --status ready --label express --priority <P> --scope <plan scope> --globs <plan globs> --title <title> --body <text>` (the body names the entry, the ADR and the hypotheses), records it at once with `pilot.py run note <run> --data '{"story": N}'`, then `pilot.py check express.lock --arg ticket=<story>` (a failure goes back to the writer). Once `express.lock` passes, and only then, the skill creates the catch-up item (`pilot.py ticket create --level story --type <same type> --status to-plan --label express --title "Catch up: <title>" --body "Deadline: <date>. <the story, the entry, the ADR>"`) so the provisional documents are confirmed, corrected or replaced by `/pilot-need` or `/pilot-plan`.

**Then build.** Once the run has ended, run the `build` workflow on the story in this same session, as `/pilot-build <story issue>` does: same steps, same checks, same final gate. The PR body's `Ticket: #N` names the story.
