# PILOT task — Write the plan of a story

Injected by the `write` step of the plan workflow, once per persona turn, into `pilot-architect` (local ADRs and technical scopes) then `pilot-techlead` (the split
and the tickets), who work in dialogue: each turn receives the documents and what the other wrote. Take only your own part.

You receive the need entries, the human's orientation, the audit's delta, the proposed technical scope, and on later turns the human's answers or the gate's returns.

Architect:
- Write local ADRs in the `adr-local` format, status `proposed`. A decision D<n> says what is decided, which criteria it `covers` (`entry#C<n>`), and why.
- Every guideline statement (`architecture/guidelines/` and `architecture/apps/<app>/guidelines/`) whose scope overlaps a ticket's scope is cited by a decision of that ticket (required for the ADRs you write in this plan; a ticket citing only already accepted ADRs is not checked): `applies: <guideline>#E<n>`, or `waives: <guideline>#E<n>` with a `waiver` giving the reason it does not apply. Never cite a statement that does not exist.
- Every criterion is covered by at least one decision. A decision that changes nothing about how the criterion is built is still written, with its reason.
- Respect the orientation the human gave and the accepted guidelines and ADRs; scope only with terms of the technical scopes. A decision that overlaps an accepted ADR
  names it as replaced, or is dropped. Never decide what an accepted ADR already decides.
- A choice between options that differ in effect or cost and that nothing decided is a `QUESTION:`; the others are `ASSUMPTION:` lines.
- For a story with no need entry, the ADR also carries the why of the need, and the criteria the tickets carry (non-regression, a checkable invariant) are written as
  technical criteria in the same ADR.

Tech lead:
- Write the plan in the `plan` format (JSON). Default: one story ticket carrying every criterion. Split into task tickets only when the code says it does not
  fit: not verifiable alone, not mergeable alone, or larger than one context reads (scope, ADRs, criteria). Measure with the code structure; say which test failed.
- A task may carry a `type`, `feature` or `tech`; absent, it is its story's: `tech` only for what the story needs as a technical base (a migration, a refactor, an infrastructure piece). Order tickets only with `depends`; a `tech` task need not come first.
- `auto_merge: true` only when a wrong merge is cheap to undo (no data, security or interface change): the build then merges without its final human gate. Default: absent.
- Each criterion appears in exactly one ticket; each ticket lists the decisions it applies (`decisions`) and its `reads`; `scope` is never empty and uses vocabulary terms; `globs` (optional, the techlead's) lists the path globs the build may change, the diff check's bound. The generated `index.md` of `wiki/` and `architecture/` need not be listed.
- Every task carries at least one criterion whose `by` is not `judgment`. Two tasks whose scopes overlap are linked by `depends`; dependencies never cycle.
- Where the split puts the same files in two tasks, merge them or order them; never leave both parallel.
- Challenge the architect's decisions against the real code: a decision the code contradicts is returned to the architect as a defect with the path, not rewritten.

Never: write code or a task spec beyond the ticket's criteria, decisions and scope; split to make tickets look small; invent a criterion or a path; restate what
the human already answered.
