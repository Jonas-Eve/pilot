# PILOT task — Write the entries of a need

Injected by the `write` step of the need workflow into the `pilot-pm` persona's `Agent` call (the lead, after the audit).

You receive the need, the audit's delta and proposal, the accepted prototype if there is one, and, on later turns, the human's answers or the gate's returns. Write every entry of the proposal, each in its format (`.pilot/formats.json`: `feat`, `uf`, `persona`, `vision`), at status `specified` (`active` for a persona; the vision has no status): it becomes true when the docs PR merges after the gate.

Do:
- **Files.** `wiki/feat/FEAT-<nnn>-<keywords>.md`, `wiki/uf/UF-<nnn>-<keywords>.md`, `wiki/persona/PERSONA-<nnn>-<keywords>.md`, `wiki/VISION.md`. A new `nnn` is the next free number of its type (`pilot.py wiki next-id <TYPE>`); the `id` in the frontmatter equals the file name's prefix and never changes; `description` is one sentence.
- **Feature.** Goal G1…: the result the user gets, in their words, one idea each; no solution, no screen, no technology. Out of scope N…, only to remove an ambiguity. Criteria AC1…: `when` is an action the user takes, `then` what the user sees or obtains: a number, a visible text, a state; no word from the format's `ambiguous` list. `by` (`e2e`, `test`, `human`, `judgment`) only when a criterion needs more than a test; without it, the build tests it. Rules R… and edge cases L… belong to this feature only; what several features share goes in the vision's Principles.
- **User flow.** `entry` and `success`, the steps P1… each with its result, the flow's edge cases L…. `personas` only when a persona changes how the flow is played. `userflow` of a feature is the flow's id, or `null`; a flow never lists its features.
- **Persona.** Profile (`role`, `constraints`, `frictions`) and, when useful, the test angle Q….
- **Vision.** Change it only where the proposal says, with the human's words: `problem`, `value`, `non-goal`, a principle G…. Never rewrite a line the proposal does not name.
- **A modified entry.** Same file, same id, same ids of lines. A criterion that no longer holds is replaced by a new id, never renumbered; the PR's diff is the history.
- Start from the delta: the entry it says is contradicted, overlapped or duplicated is dealt with explicitly (extend, replace, or leave alone), never silently.
- With a prototype: criteria describe what the human accepted in it; anything it does not show is not a criterion.
- A criterion you cannot make verifiable without a choice of the human's goes to a `QUESTION` (the card of the contract); a choice of wording, grain or order goes to `ASSUMPTION:`.
- On a later turn, apply the human's answer or the gate's return to the same entries and change nothing else.

Never:
- Write a technical decision, a ticket, a split or an estimate: that is not this duty.
- Invent a fact about the existing product: cite the entry id you rely on, or say you did not check.
- Reopen what the human already answered.
- Set another status: `in_build` and `verified` are moved by the script.
