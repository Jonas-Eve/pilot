# PILOT link — the project's architecture

Read by the persona calls of the `tech`, `proto`, `build` and `ticket` workflows and by the build's reviewers, when the project's `architecture` module is enabled.
It is the project's source of truth for how the product is built and why: **when an entry and the code disagree, a human arbitrates, never silently**, whichever of the two is wrong.
Technical only: *how* and *why*, never what the product does (that is the wiki).

**Files.** `architecture/` (and the design system beside it), the grammar of `.pilot/formats.json` (`spec`), checked by code.

| File | What it is |
|---|---|
| `architecture/OVERVIEW.md` | the apps (`### App: <name>`: purpose, stack, `path`) and how they link (`### Link:` from, to, how); the app ids are the vocabulary of a ticket's `scope` |
| `architecture/guidelines/<topic>.md` (`architecture/apps/<app>/guidelines/` when it binds one app) | `kind: guideline`: `applies_to` path globs (`**` for the whole repository; a scope word such as `project` is refused, `applies-to-not-a-glob`), decisions `D<n>` each with its `why`, rules `R<n>` each `by: rule` (a tool checks it: linter, test, build step) or `by: judgment` (asked to the architect in each build's review), rejected alternatives `A<n>` |
| the same folder | `kind: component`: a type of building block the code is made of (a tool, a route, a screen), with `applies_to`: `## Use when` (what a plan reads to choose it), steps `S<n>` to create one, optional rules; its files to copy are `templates/<id>/**/*.tmpl` at the repository root (code, written by a ticket; the suffix is removed on scaffold), `{{name}}` snake_case and `{{Name}}` PascalCase in paths and contents |
| the same folder | `kind: runbook`: how to operate the product (deploy, provision, onboard a client), steps `S<n>` (`do`, optional `expect`: a checkable outcome, never "the step completes") and rollback `B<n>`; no workflow runs it |
| `design/design-system.md` | the tokens, components and usage rules (`Rules`: what a person sees and does), the structured lines `- id | key: value` (the only format that has them); written by `proto` alone |

There is no status: an entry on `main` is in force, a decision that changes is edited in place (git keeps the history). A guideline or a component binds every file its `applies_to` meets; a decision that belongs to one change is in that change's plan, not here. A rule `by: rule` is implemented once by `tech` and tied to its entry by id (`api-errors#R1`).

**Apps.** A repository with several apps lists them in the overview. `appCommands.<app>.<key>` overrides `commands.<key>` for the apps a ticket's `allowed_paths` fall in (`assets/docs/pilot-link-runner.md`, Project commands). A guideline or a component for one app sits in that app's folder and its `applies_to` stays inside the app's path (`applies-to-outside-app`); an app folder the overview does not declare is refused (`app-not-declared`).

**Reading.** `arch index [--type overview|guideline|runbook|design]` (components are listed as guidelines), `arch search "<words>"`, `arch show <id>` (the id is the file's `id`; a guideline or a component shows its rules), `arch lint`. `arch scaffold <component> --name <name>` creates the files of one, none when a file exists. Runbooks are read on demand, never carried in a prompt.

**Who changes what.** `tech` alone writes guidelines, components, runbooks and the overview; `proto` alone writes `design/design-system.md`; the decisions of one change are in its plan (`plan.md`, written by `tech`), not here; a build never edits these files. Every change goes through one PR opened and merged by script after its gate; nothing is committed to `main` directly.

**A divergence between an entry and the code** is never settled by an agent: put it to the human when one is live, else where the step can ask return an open `QUESTION`, otherwise record an `ASSUMPTION:`, quoting both. The human decides that the code is wrong (a change for `/pilot-need`), the entry is out of date (`/pilot-tech --edit`), or the code must change on purpose (a technical change for `/pilot-need`).
