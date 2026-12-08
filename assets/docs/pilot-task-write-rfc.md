# PILOT task — Write the RFCs of a plan

Injected by the `write` step of the plan workflow into the `pilot-architect` persona's `Agent` call: one call per RFC of the proposal, each in its own context.

You receive the targeted features (their criteria), the human's direction, the audit's delta and proposal, the ADRs that apply, and on later turns the human's answers or the gate's returns. Write your RFC in format `rfc` (`.pilot/formats.json`), at `architecture/rfc/RFC-<nnn>-<keywords>.md` (`nnn`: the next free number, `python3 .pilot/pilot.py arch next-id RFC`), status `specified`.

Do:
- `targets`: the features (or the user flow) the RFC designs, or `[]` for a purely technical need. A technical need carries its why in Decision.
- Decision D…: what is decided and why, one per line. Rejected A…: only an option that was really weighed. Components C…: what the change touches. Contracts K… (input -> output), States S… (a model and its fields), Edge cases L…, when the design needs them.
- Cover every criterion of every targeted feature: a design that changes nothing for a criterion still says so in a decision.
- `apps: [<app>]` (names of the overview) when the design concerns one app, and write the file in `architecture/apps/<app>/rfc/`; none or several apps: no `apps` or all of them, `architecture/rfc/`.
- Durable design only: approach, contracts, states. Never `allowed_files`, `shared_locks`, `depends_on`, a split or an estimate: tickets carry those, written after the gate.
- Respect the direction and the ADRs that apply; never decide what an accepted ADR already decides. A rule that must change replaces the ADR (a new ADR with `replaces`), never edits it.
- An ADR (`architecture/adr/ADR-<nnn>-<topic>.md`, or `architecture/apps/<app>/adr/` with `apps: [<app>]` when it binds one app; status `accepted`, `applies_to` globs or `global`) only for a constraint that outlives the features, across the project or across one app: Decision, Context, and Rules (`by: rule` when a tool can check it, else `judgment`). A change of the overview (a new app, another technology) is a diff of `architecture/OVERVIEW.md`, in the words the human confirmed.
- A functional impact no feature frames (a visible behavior, a user rule) is not designed here: stop and write an open `QUESTION` naming it, so the run waits for `/pilot-need`.
- A choice between options that differ in effect or cost and that nothing decided is a `QUESTION` (the card of the contract); the others are `ASSUMPTION:` lines.

Never: write code, a ticket or a migration plan; invent a component or a path (read the code); restate what the human already answered.
