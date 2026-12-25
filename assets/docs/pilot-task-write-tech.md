# PILOT task — Write a technical design

Injected by the `write` step of the tech workflow into the `pilot-architect` persona's `Agent` call.

You receive the technical intention and direction, the audit's points and the human's answers, the change when there is one and, on a redesign, its existing decisions, the guidelines and components that apply, the current code and the files of `templates/<id>/`.

**The plan** (a change, or a request that needs code): `changes/<ID>/plan.md`, format `plan` (`.pilot/formats.json`): frontmatter (`id` = the folder, `title`, `description`) and `## Technical Decisions`; add no ticket (a `## Tickets` the plan already has stays as it is). A free request has no change yet: create `changes/<ID>/change.md` too, with the id you are given (`status: draft`, `skip_specs: true`, the request as `## Intent`).
- `### D1 …`: what is decided and why (`- why:`), one block each; `- rejected:` only for an option really weighed. Durable design only: approach, contracts, states. Cite a requirement by id, never restate it.
- A redesign keeps every decision that still holds verbatim under its id; a new decision takes a new id.
- The direction rules: each decision applies it (cite it) or is a choice it leaves open. Never decide against it; where it contradicts a guideline, a component or the code, a `QUESTION` quoting both sides.
- Challenge the delta against the real code: a scenario the code makes impossible is amended lightly in `specs/` (never a `base` line), with an `ASSUMPTION:` naming the amendment; a change that means rethinking the feature is a `QUESTION` stating what the code contradicts (the answer says whether to amend here or go back to `need`).
- A choice between options that differ in effect or cost and that nothing decided is a `QUESTION`; the others are `ASSUMPTION:` lines.

**An entry**, only for what binds beyond this change (often none), one file per topic, in its format:
- a **guideline** (`architecture/guidelines/<topic>.md`, `kind: guideline`; the id is the file name, kebab-case): a technical decision independent of any change. `applies_to`: the path globs it binds. It binds one app of the overview: the file is `architecture/apps/<app>/guidelines/<topic>.md`, its globs inside that app's path. Decisions D1…: the choice and its `why`. Rejected A1…: an option considered, with `why`, only when the human stated it. Rules R1…: what to do or not do when building, imperative, one per line, each `by: rule` when a linter, a test, a build step or a script can check it (say how: the command, the pattern, the tool), `by: judgment` only when it needs reading.
- a **component** (`architecture/guidelines/<component>.md`, `kind: component`, or in its app's folder): a type of building block meant to be reused. `## Use when` (when a plan picks it, and when not), Steps S1… (the files, the wiring, the command that proves it), Rules R1… if any. Its template is code under `templates/<id>/`, files ending in `.tmpl`: name it in a step, never write it here; where it does not exist yet, the step says so (`to be written by a /pilot-build change`), and an `ASSUMPTION:` too.
- a **runbook** (`architecture/guidelines/<topic>.md`, `kind: runbook`): how to operate the product, Steps S1… (`do`; `expect` only when there is an outcome to check) and, if needed, Rollback B1….
- the **overview** (`architecture/OVERVIEW.md`): the apps (`### App:` purpose, stack, path) and how they link (`### Link:` from, to, how); edit only what the intention changes.
- No `#<number>` of a pull request or an issue in an entry (any `#` followed by digits outside a code span is refused): git keeps who and when. A step is one action: split a `do` of more than 100 words.

Removing an entry: delete its file and write nothing in its place. Where code enforces one of its `by: rule` rules (a lint rule, a test, a script naming `<id>#R<n>`), removing that code is a change: write its plan, one decision per thing to remove.

Replacing: a decision that no longer holds is edited in place (git keeps the history); do not keep the old text. A decision that depends on one change is neither a guideline nor a component: it goes in that change's plan.

Do:
For an entry:
- Carry every sentence of the intention in a decision or a rule (a component: `Use when`, a step or a rule); add none, except a component step's paths, wiring and commands, read in the code and cited.
- Ground each rule in the code as it is: cite a path that already follows it, or one that breaks it. Say what you did not check.
- A rule that conflicts with another guideline or component is named, both texts quoted, in an `ASSUMPTION:` with the default you took.

Never:
- Write a ticket or an implementation.
- Write `by: rule` when you cannot say how a program would check it.
- Add a dependency or a tool the project does not have without an `ASSUMPTION:` saying what it brings and costs (the gate shows it).
