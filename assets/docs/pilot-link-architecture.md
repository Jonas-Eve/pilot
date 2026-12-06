# PILOT link — the project's architecture

Read by `pilot-architecture` (consultation), by the persona calls of the `technical-frame` and `plan` workflows and by the build's reviewers, when the project's `architecture` module is enabled.
It is the project's source of truth for how the product is built and why: **when an entry and the code disagree, a human arbitrates, never silently**, whichever of the two is wrong.
Technical only: *how* and *why*, never what the product does (that is the wiki).

**Files.** Five types, one markdown file each, the file name starting with the entry's id; the formats are in `.pilot/formats.json`, the checks validate them.

| Type | File | What it is | Status |
|---|---|---|---|
| Overview | `architecture/OVERVIEW.md` | the apps or services: purpose, stack, path, how they link | none (one file, edited in place) |
| ADR | `architecture/adr/ADR-<nnn>-<topic>.md` (`architecture/apps/<app>/adr/` when `apps` names one app) | a technical decision independent of any feature: decision, why, rules `by: rule` or `by: judgment`, `applies_to` globs | `accepted`, `superseded` |
| RFC | `architecture/rfc/RFC-<nnn>-<keywords>.md` (`architecture/apps/<app>/rfc/` when `apps` names one app) | the design of one or more features: decisions, components, contracts, states, edge cases; `targets` the features or flows | `specified`, `in_build`, `verified`, `deprecated` |
| Ticket | `architecture/tickets/TICKET-<nnn>-<keywords>.md` (`BUG-` for a correction) | a coherent division of an RFC: `allowed_files`, `depends_on`, what it covers, exit conditions | `ready`, `in_progress`, `blocked`, `in_review`, `merged`, `failed` |
| Runbook | `architecture/runbooks/RUNBOOK-<nnn>-<topic>.md` | how to operate the product (deploy, provision, onboard a client), step by step; no workflow runs it | none |

**Where a decision sits.** An ADR is a decision, independent of any feature, that binds all future code of the project or of one app (a layering, a security rule, a tool; a "transverse" constraint, in the workflows, is one no feature owns); an RFC decision belongs to its features and ends with them. An ADR is never cited by an RFC: its rules apply to any file its `applies_to` meets. A rule a tool can enforce is `by: rule` (run by `commands.rules`); the others are asked to the architect in each build's review.

**Apps.** A repository with several apps lists them in the overview (`Apps`: name, purpose, stack, `path`). An ADR or an RFC for one app carries `apps: [<app>]` and sits in that app's folder; for none or several, it carries no `apps` or several, and sits in the top folder. `pilot.py arch lint` and the plan and frame checks refuse the wrong folder (`wrong-folder`), an app the overview lacks (`unknown-app`), an ADR whose `applies_to` leaves its apps' paths and a ticket outside its RFC's apps. Ids stay unique across the folders; changing the scope moves the file, same id. A ticket's apps are those its `allowed_files` fall in. A wiki entry has no app: it reaches them through the RFCs that target it. `commands.<app>.<key>` overrides `commands.<key>` for the apps a build touches; an app is not named like a command key (`app-name-reserved`) (`assets/docs/pilot-link-runner.md`, Project commands).

**Statuses.** An accepted ADR is never edited: a later one `replaces` it and the old one becomes `superseded`. An RFC is `in_build` once its first ticket merged and `verified` when the Recette passed. A ticket's `merged` is written by the build's PR; `in_progress` and `in_review` are derived from the claim branch and the open PR; accept's PR deletes the merged and failed tickets of its target (git keeps them). Only the scripts write a status (`python3 .pilot/pilot.py arch set <id> --status …`).

**Reading.** `arch index [--type adr|rfc|ticket|runbook]`, `arch search "<words>"`, `arch show <id>`, `arch next-id <ADR|RFC|TICKET|RUNBOOK>` (a number is never reused), `arch lint`. Runbooks are read on demand, never carried in a prompt.

**Who changes what.** The `technical-frame` workflow writes ADRs, runbooks and the overview; `plan` writes RFCs, the ADRs a transverse constraint calls for, and the tickets; `build` and `accept` change statuses. Every change goes through one docs or code PR opened and merged by script after its gate; nothing is committed to `main` directly.

**A divergence between an entry and the code** is never settled by an agent: put it to the human when one is live, else where the step can ask return a `QUESTION:`, otherwise record an `ASSUMPTION:`, quoting both. The human decides that the code is wrong (a correction ticket), the entry is out of date (`/pilot-technical-frame --edit`, or `/pilot-plan`), or the code must change on purpose (a technical need stated to `/pilot-plan`).
