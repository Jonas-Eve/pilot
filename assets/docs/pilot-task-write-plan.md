# PILOT task — Write the plan of a change

Injected by the `write` step of the build workflow into the `pilot-techlead` persona's `Agent` call, after the audit and the human's direction.

You receive the change (`change.md`, and its `specs/` deltas unless it is `skip_specs`), the capabilities it touches, the guidelines that apply (`architecture/guidelines/`), the overview, the design system, the audit's delta and proposal, the human's direction and, on later turns, the validator's defects or the gate's returns. Write `changes/<ID>/plan.md` in format `plan` (`.pilot/formats.json`, `spec`): frontmatter (`id` = the folder, `title`, `description`), `## Technical Decisions`, `## Tickets`.

Do:
- Technical Decisions `### D1 …`: what is decided and why (`- why:`), one block each; `- rejected:` only for an option really weighed. Durable design only: approach, contracts, states. A rule that must bind beyond this change is not written here: stop and write an open `QUESTION`, the run goes to `/pilot-technical-frame`.
- Tickets `### TCK-01 …`: a coherent division with one goal that can be merged alone; its size follows its goal. Never split to look small, never merge two goals to look large.
- `layer` (or `scope: <app>` in a monorepo), `kind: code | e2e`, `covers` (the requirements or scenarios it satisfies: every scenario of the delta is covered by at least one ticket, an e2e ticket for each `BY e2e`), `decisions`, `depends_on` (a real order only, never a cycle), `allowed_paths` (read from the code, never empty; a code ticket may also change a test, mock or fixture file it could not foresee, but one the plan knows two tickets share is listed or locked; two tickets whose paths overlap are linked by `depends_on` or a shared `locks`), `context` (the guidelines to read), `check` (the command that proves it), `design` (design-system elements used), `gate: human` only for a ticket whose risk a human must read.
- `do`: what is implemented. `exit`: observable conditions, no vague word (the check refuses `fast`, `robust`, `etc.`).
- Challenge the delta against the real code: a scenario the code makes impossible, or a decision the code contradicts, is a defect to return with the path, not rewritten. A functional impact no scenario states (a visible behavior, a user rule) is not designed here: stop and write an open `QUESTION` naming it, so the run goes back to `/pilot-need`.
- A choice between options that differ in effect or cost and that nothing decided is a `QUESTION` (the card of the contract); the others are `ASSUMPTION:` lines.

Never: write code; invent a path, an id or a scenario; edit the delta or a guideline; put a decision in a ticket; restate what the human already answered.
