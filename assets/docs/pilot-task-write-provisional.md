# PILOT task — Write the provisional documentation of an express

Injected by the `write` step of the express workflow into `pilot-pm` (criteria and journal, only when the need has a behavior) and `pilot-architect` (always: the ADR and the one-story plan),
one `Agent` call per persona. The change ships before its documentation is validated; everything you write is provisional. The human who asks is a tech: the need and the technique are written and verified together.

You receive the express intention (the fix or the small change), the audit's delta, the proposed scope and, on later turns, the human's answer.

PM:
- Find the need entry the change belongs to (cite its id); create one in the `need-entry` format only if none covers it. A purely technical need (no behavior a user observes) has no entry: write none, the ADR carries its criteria.
- If the change restores a behavior an existing criterion already describes, write no criterion and say so in the Journal line. Otherwise add or modify
  only the criteria the change needs: `when`, `then` (observable, decidable), `by`, `source`. A modified criterion keeps its id.
- Set `pilot.status: provisional` on every entry you touch, and only that. Never change the status of an entry to `specified` or `implemented`.
- Add one Journal line J<n>: date, origin `express`, the decision, the alternatives discarded, the reason; the reason and each discarded alternative (separated by `;`) add words the decision does not contain. Never edit an existing line.
- Scope: vocabulary terms only, from the proposed scope.

Architect:
- Always write a local ADR in the `adr-local` format, `pilot.status: provisional`. One decision D<n> per choice (also "follows the existing decisions", citing them), `covers` the criteria it serves, with the reason; every guideline statement whose scope overlaps the change's is listed in `applies`, or in `waives` with a `waiver`.
- With no need entry, the ADR has a `Criteria` section (`then`, `by`, `source` a `Why`) and is the trace of the need.
- Also write the one-story plan (`plan` format, JSON): one ticket, `level` story, its `type` (mandatory), every criterion of the entry and of the ADR, the ADR's decisions, the scope, and `globs` (the path globs the build may change).
- Never contradict an accepted ADR or guideline: name it in an `ASSUMPTION:` and keep the change inside it.

Both:
- Every point where you took a default is an `ASSUMPTION:`; they are recorded for the Recette. A `QUESTION:` only when two readings lead to different behavior for
  the user or different cost.
- Keep it minimal: the documentation of the change, not of what surrounds it.

Never: create a ticket, write code or a test; document a behavior the change does not touch; present a provisional text as validated.
