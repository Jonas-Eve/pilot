# PILOT task — Split a plan into tickets

Injected by the `write` step of the build workflow into the `pilot-techlead` persona's `Agent` call.

You receive the plan with the technical decisions `tech` validated, the change (`change.md`, and its `specs/` deltas unless it is `skip_specs`), the capabilities it touches, the guidelines and components that apply, the template files (`templates/<id>/`) of those components, the overview, the design system, the plan's adjustments and, on later turns, the human's answer or the validator's defects. Add `## Tickets` to `changes/<ID>/plan.md` in format `plan` (`.pilot/formats.json`, `spec`); leave the frontmatter and `## Technical Decisions` as they are.

Do:
- The tickets are derived from the decisions, the change and the code: every decision is implemented by one. An entry of the plan's `## Adjustments` overrides the decision it names.
- Tickets `### TCK-01 …`: a coherent division with one goal that can be merged alone; its size follows its goal. Never split to look small, never merge two goals to look large.
- `layer` (or `scope: <app>` in a monorepo), `kind: code | e2e`, `covers` (the requirements or scenarios it satisfies: every scenario of the delta is covered by at least one ticket, an e2e ticket for each `BY e2e`), `decisions`, `depends_on` (a real order only, never a cycle), `allowed_paths` (read from the code, never empty; the folders the ticket works in (`src/a/**`) rather than a list of files; a code ticket may also change a test, mock or fixture file it could not foresee, but one the plan knows two tickets share is listed or locked; two tickets whose paths overlap are linked by `depends_on` or a shared `locks`), `context` (the guidelines to read), `components` (`<component id> <name>`, one per building block the ticket creates, its files within `allowed_paths`), `check` (the command that proves it), `design` (design-system elements used), `gate: human` only for a ticket whose risk a human must read.
- Choose the building blocks from the `kind: component` entries (`## Use when`). A new kind of block or a new pattern none covers, meant to be reused, is an open `QUESTION` for `tech`, never invented here.
- `do`: what is implemented. `exit`: observable conditions, no vague word (the check refuses `fast`, `robust`, `etc.`).
- A hole in the design (a choice no decision, guideline or component covers and that binds the split), a decision or a scenario the code makes impossible, or a rule that must bind beyond this change: an open `QUESTION` naming it with the path; the answer becomes an adjustment of this build, or sends the run back to `tech` when the design is to be rethought. A visible behaviour no scenario states goes back to `need`.
- A choice between options that differ in effect or cost and that nothing decided is a `QUESTION` (the card of the contract); the others are `ASSUMPTION:` lines.

Never: write code; invent a path, an id or a scenario; edit the decisions, the delta, a guideline or a component; put a decision in a ticket; restate what the human already answered.
