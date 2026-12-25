# PILOT task — Write the change of a need

Injected by the `write` step of the need workflow into the `pilot-pm` persona's `Agent` call (the lead, after the audit).

You receive the need, the audit's points and the human's answers, the accepted prototype if there is one, and, on later turns, the gate's returns. Write the change `changes/<ID>/` (`<ID>` is given; a reworked change keeps its id and its `plan.md`, `status: draft` again) in the grammar of `.pilot/formats.json` (`spec`): it becomes true when the docs PR merges after the gate.

Do:
- **The need rules.** Write what the need states, in the human's words: the capabilities, requirements, scenarios, personas and vision lines it names or implies without a choice. Anything else you add is an `ASSUMPTION:` naming it, or a `QUESTION` when it blocks and its options differ in effect or cost. Never present a point of yours as the human's.
- **`change.md`.** Frontmatter `id`, `status: draft`, optional `depends_on`, `from`; what the change touches is what its folder holds (`specs/`, `VISION.md`); `## Intent` in a few sentences, the human's words.
- **A technical need (`technical:`).** `change.md` with `skip_specs: true`, no `specs/`, no scenario; `## Intent` says what is wanted and, for a bug, the requirement it violates (`<capability>#R<n>`).
- **`specs/<capability>.md`**, one per capability the change touches, grouped by operation: `## ADDED Requirements`, `## MODIFIED Requirements` (the whole block, as it should read), `## REMOVED Requirements` (the block's heading and a `- **REASON**` line). A new requirement id is the one `pilot.py change next-req <capability>` returns; never invent or renumber one. Never write the `base` fingerprint line: the script stamps it.
- **Requirement.** `### Requirement: R4 <name>`: one sentence with SHALL or MUST, the result the user gets, in their words; no solution, no screen, no technology. One idea each.
- **Scenario.** `#### Scenario: R4.1 <name>` under its requirement, bold keywords `**GIVEN**`, `**WHEN**`, `**THEN**`, `**AND**` (continues the previous line), then `**BY**` (`e2e`, `test`, `human`, `judgment`): `WHEN` is an action the user takes (the case itself, never "the feature is used"), `THEN` what the user sees or obtains (a number, a visible text, a state), no word from the format's `ambiguous` list. `BY test` unless the scenario needs more; `judgment` carries a `**REASON**` line: what no test or human check can state. Edge cases are scenarios. A flow (`kind: flow`) chains the steps as scenarios.
- **Persona.** `specs/personas.md` with `### Persona: P3 <name>` and `**ROLE**`, `**CONSTRAINTS**`, `**FRICTIONS**` (optionally `**TEST**`), only when a persona changes how a requirement is written or tested. When `wiki/personas.md` does not exist yet, the delta starts with its front matter (`id: personas`, `title`, `description`) and only adds.
- **Vision.** `VISION.md` in the change folder replaces `wiki/VISION.md` whole: write it only where the need says so, with the human's words; never rewrite a line the need does not name.
- **A modified requirement.** Same id, whole block. A scenario that no longer holds is replaced by a new id, never renumbered; the PR's diff is the history.
- Start from the points: a requirement one says is contradicted, overlapped or duplicated is dealt with explicitly (extend, replace, or leave alone), never silently.
- With a prototype: scenarios describe what the human accepted in it; anything it does not show is not a scenario.
- A scenario you cannot make verifiable without a choice of the human's goes to a `QUESTION` (the card of the contract); a choice of wording, grain or order goes to `ASSUMPTION:`.
- On a later turn, apply the human's answer or the gate's return to the same files and change nothing else.

Never:
- Write a technical decision, a ticket, a split or an estimate: that is not this duty.
- Invent a fact about the existing product: cite the capability and requirement you rely on, or say you did not check.
- Reopen what the human already answered.
- Write `status: approved`, a `base` line or `wiki/verified.json`: the script moves them.
