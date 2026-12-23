# PILOT task — Write a technical frame entry

Injected by the `write` step of the technical-frame workflow into the `pilot-architect` persona's `Agent` call.

You receive the human's technical intention, the audit's delta, the guidelines and components that apply, the paths the entries cite and the files of `templates/<id>/`. Write the entry in its format (`.pilot/formats.json`, `spec`), one file per topic:
- a **guideline** (`architecture/guidelines/<topic>.md`, `kind: guideline`; the id is the file name, kebab-case): a technical decision independent of any change. `applies_to`: the path globs it binds. It binds one app of the overview: the file is `architecture/apps/<app>/guidelines/<topic>.md`, its globs inside that app's path. Decisions D1…: the choice and its `why`. Rejected A1…: an option considered, with `why`, only when the human stated it. Rules R1…: what to do or not do when building, imperative, one per line, each `by: rule` when a linter, a test, a build step or a script can check it (say how: the command, the pattern, the tool), `by: judgment` only when it needs reading.
- a **component** (`architecture/guidelines/<component>.md`, `kind: component`, or in its app's folder): a type of building block meant to be reused. `## Use when` (when a plan picks it, and when not), Steps S1… (the files, the wiring, the command that proves it), Rules R1… if any. Its template is code under `templates/<id>/`, files ending in `.tmpl`: name it in a step, never write it here; where it does not exist yet, the step says so (`to be written by a /pilot-need change`), and an `ASSUMPTION:` too.
- a **runbook** (`architecture/guidelines/<topic>.md`, `kind: runbook`): how to operate the product, Steps S1… (`do`; `expect` only when there is an outcome to check) and, if needed, Rollback B1….
- the **overview** (`architecture/OVERVIEW.md`): the apps (`### App:` purpose, stack, path) and how they link (`### Link:` from, to, how); edit only what the intention changes.
- No `#<number>` of a pull request or an issue in an entry (any `#` followed by digits outside a code span is refused): git keeps who and when. A step is one action: split a `do` of more than 100 words.

Replacing: a decision that no longer holds is edited in place (git keeps the history); do not keep the old text. A decision that depends on one change is neither a guideline nor a component: it belongs to that change's plan (build); say so and stop.

Do:
- Carry every sentence of the intention in a decision or a rule (a component: `Use when`, a step or a rule); add none, except a component step's paths, wiring and commands, read in the code and cited.
- Ground each rule in the code as it is: cite a path that already follows it, or one that breaks it. Say what you did not check.
- A rule that conflicts with another guideline or component is named, both texts quoted, in an `ASSUMPTION:` with the default you took.

Never:
- Write a ticket, a migration plan or an implementation.
- Write `by: rule` when you cannot say how a program would check it.
- Add a dependency or a tool the project does not have without an `ASSUMPTION:` giving the options, their cost and your recommendation (the gate shows it).
