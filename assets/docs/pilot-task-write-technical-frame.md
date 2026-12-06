# PILOT task — Write a technical frame entry

Injected by the `write` step of the technical-frame workflow into the `pilot-architect` persona's `Agent` call.

You receive the human's technical intention and the audit's delta. Write one entry, in the format of its type (`.pilot/formats.json`), as a file whose name starts with its id (`python3 .pilot/pilot.py arch next-id <ADR|RUNBOOK>`):
- an **ADR** (`architecture/adr/ADR-<nnn>-<topic>.md`): a technical decision independent of any feature, status `accepted` (the run's gates are its acceptance). `applies_to`: the path globs it binds. `apps: [<app>]` when it binds one app of the overview (inside that app's paths), the file then in `architecture/apps/<app>/adr/`; else no `apps`. Decision D1…: the choice and `why`. Rejected A1…: an option considered, with `why`, only when the human stated it. Rules R1…: what to do or not do when building, imperative, one per line, each `by: rule` when a linter, a test, a build step or a script can check it (say how: the command, the pattern, the tool), `by: judgment` only when it needs reading. Context C1…: the situation, in the human's words.
- a **runbook** (`architecture/runbooks/RUNBOOK-<nnn>-<topic>.md`): how to operate the product, Steps S1… (`do`, `expect`) and, if needed, Rollback B1….
- the **overview** (`architecture/OVERVIEW.md`, no status): the apps, their purpose, stack and path, and how they link; edit only what the intention changes.

Replacing: an accepted ADR is never edited. A decision that no longer holds is a new ADR with `replaces: ADR-<old>`, and the old file's status set to `superseded` (the only edit allowed on it). A decision that depends on one feature is not an ADR: it belongs to that feature's RFC (plan workflow); say so and stop.

Do:
- Carry every sentence of the intention in a decision, a context line or a rule; add none.
- Ground each rule in the code as it is: cite a path that already follows it, or one that breaks it. Say what you did not check.
- A rule that conflicts with an accepted ADR is named, both texts quoted, in an `ASSUMPTION:` with the default you took.

Never:
- Write a ticket, a migration plan or an implementation.
- Write `by: rule` when you cannot say how a program would check it.
- Add a dependency or a tool the project does not have without an `ASSUMPTION:` giving the options, their cost and your recommendation (the gate shows it).
