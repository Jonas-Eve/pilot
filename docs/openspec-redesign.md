# Redesign inspired by OpenSpec — decisions so far

Human-only (no agent reads it). Status: reflection, nothing implemented. Migration of existing projects: §15; cockpit: §16.

## 1. Why

PILOT's determinism is right; it has too many files (12 formats: `vision`, `persona`, `uf`, `feat`, `rfc`, `adr`, `ticket`, `overview`, `runbook`, `design-entry`, `recipe-plan`, `recipe-record`).
OpenSpec's idea to take: only what is durable is a file; what is passing through lives in one change folder, merged into the durable truth at the end.

Taken from OpenSpec: the Requirement / Scenario grammar, the delta (ADDED / MODIFIED / REMOVED), a deterministic merge script.
Not taken: SHALL as the only check of a statement's quality (kept, but `by:` stays), archive-as-storage (PILOT keeps statuses and structured checks).

## 2. Files

```
wiki/                            durable truth of the behaviour
  VISION.md                      one short file, optional; changed through a change (`changes/<ID>/VISION.md` replaces it whole)
  personas.md                    one file, one `### Persona: P<n> <name>` block each
  <capability>.md                Requirements + Scenarios; `kind: capability | flow`
  verified.json                  machine-written record of the verified requirements (never by hand)

architecture/                    durable technical truth
  OVERVIEW.md                    apps, stack, links
  guidelines/<topic>.md          replaces adr + runbook + technical frame; rules with `by: rule|judgment`
  design-system.md               unchanged

changes/<ID>/                    passing through; deleted at the merge (the PR and git keep the record)
  change.md                      frontmatter, `## Intent` (the proposal)
  specs/<capability>.md          the delta of one capability, same syntax as the wiki file (ADDED / MODIFIED / REMOVED Requirements)
  plan.md                        technical decisions + tickets (TCK-01…) as sections

.pilot/                          state, workflows, formats.json, pilot.py (unchanged role)
```

Disappear as files: `rfc` (its decisions go to `plan.md`; a transverse one is set by `technical-frame`, which alone writes `guidelines/`), `ticket` (a section of `plan.md`), `feat` and `uf` (one capability format), `persona` (one file), `runbook` and `adr` (guidelines), `recipe-plan` (a file of the change folder during the recette; `recipe-record` stays the closing PR comment).

**User flow kept**: a flow is a capability with `kind: flow`, its steps are chained scenarios, `capabilities: [a, b]` lists those it crosses (code checks each exists); the recette can play it end to end.

**Status is not stored in the wiki** (`specified / in_build / verified` go): "in progress" = an open change touches the requirement; "verified" = the recette recorded it.

## 3. Formats

All keywords of the grammar are English and fixed (`Requirement`, `Scenario`, `SHALL`, `MUST`, `GIVEN`, `WHEN`, `THEN`, `AND`, `BY`); the prose of a project's wiki follows its `language` setting. The syntax is OpenSpec's, verbatim, plus three thin additions: the id as the first word of a name, a `BY` line per scenario, and the `base` fingerprint written by `pilot.py`. Human-readable formats use headings and bullets; only pure data lists (overview, design-system tokens) keep the `- id | key: value` lines.

### Capability (`wiki/<capability>.md`)

```
---
id: recherche                  # = the file name, kebab-case
title: ...
description: one line, shown in the generated index
kind: capability               # or flow
capabilities: [recherche, favoris]   # flow only: those it crosses
personas: [P3]                 # optional
---
## Purpose
## Out of scope                # optional
## Requirements

### Requirement: R4 Accessibility filter
The system SHALL offer a "step-free" filter on the results.

#### Scenario: R4.1 Active filter
- **GIVEN** a search with 8 journeys, 3 of them step-free
- **WHEN** the traveller ticks "step-free"
- **THEN** only the 3 step-free journeys remain
- **BY** e2e
```

Checks: file name = `id`; non-empty `description` and `## Purpose`; unique `R<n>`; each requirement has SHALL or MUST and at least one scenario; each scenario id is `R<n>.<m>` under its requirement, has at least one WHEN and one THEN in the order GIVEN, WHEN, THEN (AND continues the previous line), and a `BY` among `e2e`, `test`, `human`, `judgment`; ambiguous words (lists of `formats.json`); every cited persona and every capability of a flow exists. A flow may chain several WHEN / THEN pairs in a scenario, a capability scenario has one WHEN. Edge cases are scenarios. The `id` as first word of a name is the key (a retitled requirement keeps its id, so `covers`, the recette and the e2e tests keep pointing at it); an e2e test title must cite its scenario (`recherche#R4.1`), which lets a code check verify that every `BY e2e` scenario has a test. The index (`wiki/index.md`) is generated.

### Persona (`wiki/personas.md`)

`### Persona: P3 <name>` with bullets `- **ROLE**`, `- **CONSTRAINTS**`, `- **FRICTIONS**` (and an optional `- **TEST**` angle for the recette). No scenario, no `BY`: the grammar check depends on the block type, the add / modify / remove mechanism is the same for every block with an id.

### Change (`changes/<ID>/`): the delta, as OpenSpec lays it out

```
changes/CHG-012/
  change.md
  specs/recherche.md
  specs/favoris.md
```

`change.md`:
```
---
id: CHG-012
status: draft            # draft -> approved (gate F)
depends_on: CHG-011      # optional, stacked change
skip_specs: true         # optional: a change with no delta of the wiki (refactor, tooling, a bug against an existing requirement)
from: <accept run id>    # optional: the recette that created it
---
## Intent
```

`specs/<capability>.md` has the same heading levels and syntax as the wiki file, grouped by operation:
```
## ADDED Requirements
### Requirement: R4 ...
## MODIFIED Requirements
### Requirement: R2 ...      (whole block; `pilot.py` writes its `base` fingerprint line)
## REMOVED Requirements
### Requirement: R3 Price sort
- **REASON** replaced by R2
```

Checks: `change.md` frontmatter; non-empty Intent; at least one delta (`specs/<capability>.md` or `VISION.md`) unless `skip_specs: true`, which excludes both (`change-without-delta`, `skip-specs-with-specs`); at least one block in each; ADDED id must not exist in the wiki, MODIFIED / REMOVED id must exist; same grammar as the wiki, so one parser serves both and the merge is a block against a block. Ids are proposed by `pilot.py` (next free id of the capability, counting open changes), the agent does not invent them. No `RENAMED` operation: a retitle is a MODIFIED. A change is one unit: one need run, one gate F, one plan, one build run, one PR; the cockpit shows one card per change (capabilities as chips, counts of added / modified / removed requirements per capability, the delta of each capability on unfolding, then the ticket progress), and `build` takes the change, never one capability. A need too big is split into two changes. A change with `skip_specs: true` (see §14) has no `specs/` and no `VISION.md`: its folder holds `change.md` and, after `build`'s plan phase, `plan.md`.

### Plan (`changes/<ID>/plan.md`)

Frozen after the gate T, except `## Corrections`, which only a script appends to.

```
---
id: CHG-012                    # = the folder; one series for every change
title: ...
description: ...
---
## Technical Decisions
### D1 Filter on the server side
Prose.
- why: ...
- rejected: option, and why    # optional

## Tickets
### TCK-01 Step-free filter in the journeys API
- layer: api                   # or scope: <app> in a monorepo
- kind: code                   # code | e2e
- covers: recherche#R4.1, recherche#R4.2     # a requirement or one scenario
- decisions: D1
- depends_on:                  # empty or TCK ids
- allowed_paths: src/api/**, tests/api/**
- context: architecture/guidelines/api.md
- check: pnpm --filter api test
- design:                      # optional: design-system elements used
- locks:                       # optional: shared locks
- gate: human                  # optional: ticket gate asked by the techlead
- done: legacy                 # migration only: already built before the migration
- from: <branch>                # migration only: the v13 PR branch whose work the ticket continues
- do:
  - ...
- exit:
  - ...

## Corrections                 # appended by script, same ticket format + `- source: review | ci | gate`
```

Ticket fields are lowercase `key: value` bullets (metadata read by code); `do` and `exit` are nested lists; the bold keywords stay reserved to the scenario grammar. A ticket is referenced from outside as `CHG-012/TCK-01`.

Checks: frontmatter (`id` = the folder; the change has a `change.md`: a plan has no `kind`, the change decides whether it has deltas); each decision `D<n>` has a `why` and is implemented by at least one ticket (`decisions`), which replaces the RFC's coverage of every component, contract and state (the behaviour is covered scenario by scenario, a useful contract goes in the prose of a decision); each ticket has `layer` (or `scope`), `check`, `allowed_paths`, at least one `do` and one `exit`, `depends_on` that exist without cycle, no ambiguous word in `exit`; every added or modified scenario of the change is covered by a ticket (`covers` resolves in the wiki and in `specs/`); a `technical` plan covers only existing scenarios and modifies none; exactly one `kind: e2e` ticket, depending on every other ticket and covering every `BY e2e` scenario, iff there is one; two tickets with no dependency path between them have disjoint `allowed_paths`, or a common lock, and no overlap with the `change/*` branches open on `origin`; a `design` element absent from `design-system.md` parks the run (`needs`); a ticket whose `allowed_paths` meet `critical_paths` gets a ticket gate automatically; a ticket with `done: legacy` is not run, counts as done for the join and the dependencies and still covers its scenarios; the plan's fingerprint, `## Corrections` excluded, is recorded at the gate T and checked again at the closing.

**Ids and branches**: one series `CHG-nnn` for the three kinds of change (allocated by `pilot.py`, next free across `main` and the open branches); the change branch is `change/CHG-012`, a ticket's is `ticket/CHG-012/TCK-01` (git cannot hold `change/CHG-012` and `change/CHG-012/TCK-01` together).

### Guideline and runbook (`architecture/guidelines/<topic>.md`, or `architecture/apps/<app>/guidelines/<topic>.md` for one app)

The folder says the scope (no `apps` field). One file type, `kind: guideline | runbook`.

```
---
id: api-errors                 # = the file name, kebab-case
title: ...
description: one line, shown in the generated index
kind: guideline
applies_to: apps/api/**, apps/mobile/src/net/**   # guideline only: path globs
---
## Context                     # optional
## Decisions
### Decision: D1 Errors follow RFC 7807
Prose.
- why: ...
## Rules                       # optional
### Rule: R1 Every error response carries a `type` URI
- by: rule                     # rule | judgment
## Rejected                    # optional
### Rejected: A1 Free-form error messages
- why: ...
```

A runbook has the same header (no `applies_to`) and `## Steps` (`### Step: S1 <title>` with `- do:` and `- expect:`) and an optional `## Rollback` (`### Rollback: B1 <title>` with `- do:`).

Checks: file name = `id`; non-empty `description`; valid `kind`; a guideline has `applies_to` (path globs; for an app's guideline they stay within the app's `path`) and at least one decision, a runbook at least one step; each decision has a `why`; each rule has a valid `by`; ids unique per type (`D`, `R`, `A`, `S`, `B`); ambiguous words in the rules; each `by: rule` rule is implemented by a project rule that cites it (`api-errors#R1`, in the name or the comment of the lint rule or test) and conversely (checked by `check-2` of `technical-frame`). No `status`, `replaces` or `superseded`: a replaced guideline is edited or deleted, git keeps the history. Context and rejected alternatives are optional. A guideline is referenced as `api-errors#R1`. The plan reads the guidelines whose `applies_to` globs overlap its tickets' `allowed_paths` (selected by script, index first), as the ADRs are selected today.

### Overview (`architecture/OVERVIEW.md`)

Blocks, like the other formats (the `- id | key: value` lines remain only for the design system's tokens, a compact table).

```
---
id: OVERVIEW
title: ...
description: ...
---
## Apps
### App: api
- purpose: ...
- stack: Node 22, Fastify, Postgres
- path: apps/api

## Links                       # optional
### Link: L1 mobile to api
- from: mobile
- to: api
- how: REST over HTTPS
```

Checks: at least one app; unique kebab-case app ids; non-empty `purpose`, `stack` and `path`; the `path` exists in the repo; each link has a `from` and a `to` that are app ids and a `how`; each `architecture/apps/<app>/` folder matches a declared app. The app ids are the vocabulary of a ticket's `scope` (monorepo): a plan check requires it to be one of them. A guideline's `applies_to` are path globs, not scope terms.

### Design system (`design-system.md`)

Unchanged in substance: tokens and components are data, so they keep the compact `- id | key: value` lines (the only format that does).

```
---
id: design-system
title: ...
description: ...
applies_to: apps/web/src/**      # path globs: the screens the "tokens only" rule binds
---
## Tokens
- color.accent | light: #0a5 | dark: #3c8 | on: color.onAccent
## Components
- FilterChip | category: action | states: default, hover, focus, active, disabled | tokens: color.accent, space.2
```

Checks (existing): schema, `applies_to` present, token ids `family.name` and component ids `PascalCase`, `light` and `dark` complete, AA contrast computed for each pair, referenced tokens exist, each component declares the states its category requires (`required_states` of `formats.json`: e.g. `action` needs default, hover, focus, active, disabled). Changes: no status (a line present is in force); `id`, `title` and `description` in the frontmatter, so the file appears in the generated index; the `design:` field of a ticket cites its tokens and components, which the plan checks exist (else the run parks, `needs`).

### Vision (`wiki/VISION.md`)

Prose sections instead of the `- id | key: value` lines; principles are blocks with an id.

```
---
id: VISION
title: ...
description: ...
---
## Problem
## Value
## Non-goals
## Principles                   # optional
### Principle: G1 <title>
Prose.
```

Checks: `Problem`, `Value` and `Non-goals` non-empty; unique `G<n>`; ambiguous words in the principles. The audits read it ("gap with the vision", flagged, never blocking). It is changed through a change: `changes/<ID>/VISION.md` holds the whole new text and replaces the file at the merge (the gate F shows the git diff); the change holds `VISION.md`.

### Verified record (`wiki/verified.json`)

Written only by `pilot.py` in the PR of a recette, never by hand (like the generated theme files). One entry per requirement, present only when every scenario of the requirement was played `ok`:

```
{
  "version": 1,
  "verified": {
    "recherche#R4": {
      "fingerprint": "sha256:…",      # of the requirement block, scenarios included (whitespace-normalised): the `base` of the merge guard
      "app_version": "1.8.2",
      "date": "2026-12-12",
      "by": "<github login>",
      "executor": "ai | human",
      "persona": "P3",                # or null
      "run": "<accept run id>"
    }
  }
}
```

Checks (JSON schema + code): keys `<capability>#R<n>` that exist in the wiki; `fingerprint`, `date`, `by`, `executor` valid; sorted keys and one entry per block with a stable indentation, so two recette PRs on different requirements merge without conflict. A requirement is **verified** when its entry exists and its `fingerprint` equals the current block's, so a later MODIFIED silently invalidates it; entries whose key no longer exists are dropped by the next recette PR. The cockpit reads this file; the record itself stays the PR body.

## 4. Cycle

| Step | Skill | Persona | Does | Output |
|---|---|---|---|---|
| 0 (optional) | `/pilot-proto` | designer | prototype for a UI whose "good" is unknown; writes nothing in the wiki | accepted prototype, input of the need |
| 1 | `/pilot-need` | PM (validator: architect) | reads the wiki of the capabilities the need touches, writes the change (`change.md` and `specs/`); code checks; validator; **gate F** | approved delta; the wiki is not touched |
| 2 | `/pilot-build` | techlead, then one dev per ticket | writes `plan.md`; **gate T**; runs the tickets; global review; e2e; `merge_delta.py` | one PR |
| 3 (optional) | `/pilot-accept` | QA | plays `BY human` / `BY e2e` scenarios on the deployed main, optionally as a persona | record as PR comment, a `skip_specs` change `from` the run with one ticket per failure |

Aside: there is no `/pilot-express`: a small change follows the standard flow with `--gate smart` (see §9); `/pilot-wiki-init` (once per existing domain, brownfield); admin skills (`technical-frame`, `design-system`) edit the guidelines and the design system outside the cycle.

**Decided, flow `need`** (steps 1, 3, 5 identical; 2 reads the open changes; 4 writes only the delta; 6–8 on the delta's grammar; 9 shows the delta as the diff): the run ends on a docs PR that merges `changes/<ID>/` (`change.md` and `specs/`) at `approved` into `main`, so every other need sees the open changes. A change thus costs two PRs: the delta's, then the delivery's (code, wiki update by `merge_delta.py`, change folder deleted). `--remove` writes REMOVED blocks (no `deprecated` status, history stays in git). The contract becomes "produces an `approved` change".

`pilot-need` keeps its name. It decides **what** (the delta, the only functional work); `pilot-build` decides **how** (decisions and tickets). A purely technical change (refactor, dependency, a bug against an existing requirement) is a change too: `need` writes its `change.md` with `skip_specs: true` (see §14).

## 5. `build` = plan + build, one workflow (`build`)

0. Eligibility (code): a `functional` change is `approved` and its `changes/<ID>/` is merged on `origin/main` (else `build` refuses and names the need to finish); a `technical` or `fix` change has its `plan.md` on `change/<ID>` or is created by `build` at start.
1. The techlead reads the change (`change.md`, `specs/`) and the guidelines, produces `plan.md`; code checks; **gate T**.
2. Orchestration split in two (see "Decided, launching children" below): `pilot.py` (code) decides **which** tickets start, the parent session (the LLM, mechanically) opens the sessions. The parent starts **every** executable ticket at once, one child session per ticket (`create_session`, workflow `ticket`), with no cap on parallelism (the dependency graph and the disjoint `allowed_paths` are the only limit). Each child is a top-level session with its own runner (it calls its own agents), its run state is pushed on its `pilot-run/…` branch so the parent and the dashboard see it, and a blocked child (question, failure) waits for the human in its own session while its independent siblings go on. When a child ends, the parent is woken (`run wake`) and starts the tickets that were waiting on it. After the rebase onto `change/<ID>` and before the fast-forward, the child re-runs its `check` (the base moved under its code).
3. All tickets `DONE`: global review (PM, architect, designer where they apply), e2e, `merge_delta.py`, one PR.

Rules, all code:
- **ready**: every `depends_on` is `DONE`;
- **blocked by**: a `depends_on` is `FAILED` or `BLOCKED`; the block propagates, independent branches continue;
- **conflict**: refused at plan time (see §3);
- **partial end**: some tickets `FAILED`, the run parks and the human chooses (retry a ticket, edit the plan, give up); nothing is decided automatically. `/pilot-build --ticket TCK-02` replays one ticket.

Two workflows: `build` (parent: plan phase, gate T, dispatch, wait, closing: global review, e2e, PR to `main`, final gate, `merge_delta.py`) and `ticket` (child: claim on `ticket/<ID>/TCK-n`, implement tests first, code checks + `check`, judge, techlead validation, serialized rebase + fast-forward onto `change/<ID>`; no PR, no human gate).

A ticket whose branch already carries work at the start of its child run (a `from` branch, or a replay) starts at `check` instead of `implement`: if the code passes, the run goes on to the judge, the validator and the merge; if not, the normal failure path sends it back to `implement`, which continues from the existing code. With a `from` branch, `claim` creates the ticket branch from it (rebased onto `change/<ID>`) and closes the old PR with a comment pointing at the change.

Consequences: reviews move from the ticket to the whole change (cheaper; a defect is found later, confirmed); the orchestrator keeps no state in memory (the cloud container is ephemeral): the state is in `.pilot/runs/`, `run resume` continues; it reads only statuses, never diffs.

**Decided, flow `ticket`** (child): steps `claim` (branch `ticket/<ID>/TCK-n`, atomic claim push; `wait-deps` and the eligibility checks move to the parent), `implement` (tests first from the `covers` scenarios, only its `context`), `ask`, `check` (project commands + the ticket's `check` + diff inside `allowed_paths`, blocking), `judge`, `validate` (techlead), `merge` (serialized rebase onto `change/<ID>`, `check` again, fast-forward, wake the parent). A failure loops to `implement` twice, then waits for the human. Confirmed: the PM / architect / designer review runs once on the whole change in the parent; the human's answer to `ask` is kept in the child's run and carried by the parent's dossier (a transverse one becomes a guideline proposal at closing); after a late failure the parent replays the ticket that owns the failing scenario (deduced from `covers`) and, by code, its dependents.

**Decided, launching children** (tickets, `needs` children, an `accept` fix; the v13 `build` already works this way): `pilot.py` never opens a session (an MCP tool belongs to the session, not to a script). It computes and records: `pilot.py pool build --of <ID>` returns `launch` (each ready ticket with its `waits_on`), `skipped` (claimed, done, blocked, a failed dependency), and the same shape serves a `needs` child (`pilot.py run spawn-list`: workflow, prefilled intent, parent run). The parent's skill then does one fixed action, no judgment: show the list and its count or go on (the `spawn` value, `ask` or `auto`, comes from the run's gate mode since beta.23), call `create_session` once per entry with `source_url` and `source_revision` (the repository's remote and `change/<ID>`, else the child starts in an empty directory) and a prompt that starts with words, never a slash (\"Run the PILOT ticket workflow on CHG-012/TCK-01: /pilot-ticket CHG-012/TCK-01\", plus `--gate <mode>` and `--who <login>`), and records each opened session in the run (`pilot.py run note`, so the claim and the cockpit link the child). The truth never depends on that call: the child's **claim** (`pilot-claim/ticket/<ID>/TCK-n`, atomic push) prevents a double launch, and `pool build` run again lists only what is not claimed, so a parent that crashed halfway, or two parents, relaunch nothing twice. Hence: a lost call is repaired by `run resume` (the pool is recomputed), not by memory. **Without `create_session`** (local CLI, an environment that lacks the tool), the skill prints the commands, one per ticket, for the human to start in their own sessions; the parked parent resumes by the same coded condition (§10), so the cycle works, only the fan-out is manual. The child ends and wakes the parent by `run wake` / `pr merge` as today; the parent reads statuses from the run branches, never a message. Added in the plan checks and the doc of the skill: the launch prompt is the only text a child receives, so it carries no assumption beyond the ticket id.

**Decided, e2e**: writing the e2e tests is the last ticket of the plan (`kind: e2e`, depends on every other ticket, covers every `BY e2e` scenario, persona `e2e`, task `write-e2e` chosen by `pilot.py` from `kind`). A plan check requires exactly one such ticket iff the delta has a `BY e2e` scenario. A red test is classed by the agent: a test defect it fixes, a code defect blocks the ticket and the parent replays the owner of the scenario then the e2e ticket. The parent keeps: global review (after the e2e ticket, on a diff that includes the tests), PR and CI, dossier, final gate, merge. Later, one e2e ticket per capability may be allowed.

**Decided, closing of the parent**: `join` (every child `done`, e2e ticket included; else wait, or partial end parks the run) → `review` (PM, architect, designer in parallel on the whole diff `change/<ID>` against `main`; the designer only when interface files are touched, chosen by script; each opinion approves or requests changes classed `code`, `test` or `scenario`) → `decision` (code) → `rebase` of `change/<ID>` on `origin/main` (a conflict parks the run for the human) → `merge-delta` (`merge_delta.py`: ADDED added, MODIFIED replaced, REMOVED removed, `base` fingerprints checked against the wiki of the rebased `main`; a changed block sends the run back to the need) → `pr-ci` (PR `change/<ID>` → `main`, squash, CI awaited) → optional `extra-review` (a persona the human asks for, blocks nothing) → `dossier` (techlead: what changed, scenarios covered, checks and judge, the assumptions of every child, the wiki diff, the skipped gates, the PR link) → `final-gate` (human T, ruled by the mode) → `merge` (`pr merge` squash: refused if the diff leaves the union of the plan's `allowed_paths`, the updated wiki and the change folder; deletes the change and child branches and `changes/<ID>/`; wakes the stacked changes that waited for it).

**Decided, correction tickets**: anything found at closing that needs no human decision (a blocking review defect, a CI failure, a modification asked at the final gate) becomes a **correction ticket** written by the techlead (blocking defect, class, scenario concerned), appended by script to a `## Corrections` section of `plan.md` (the part validated at the plan gate stays frozen), checked by code (format, `covers` exists, `allowed_paths` inside the plan's union) and run by the same `ticket` workflow in its own child session; a correction ticket touching a `critical_paths` path gets the ticket gate. When the corrections are merged, the e2e ticket is replayed and the run goes back to `review`; at most 2 rounds, then an escalation to the human. Only what needs a human decision (an impossible scenario, a contradicted decision, a change outside the plan's scope) is a question.

**Decided, flow `accept`** (the recette):
- **Target**: a capability, a flow or one requirement (`recherche#R4`); without argument, the unverified requirements of a capability (computed); `--pr <n>` takes the requirements changed by that PR's merge, deduced from the wiki diff (the delta of a merged change no longer exists). Eligibility (code): the target exists on `main`, the deployed version contains the last commit that touched it (`git merge-base --is-ancestor`), the persona (`P3`) exists; same claim `pilot-claim/accept/<target>`.
- **Steps**: `plan-cases` (the case list is generated by script, one case per scenario, GIVEN / WHEN / THEN copied verbatim; the QA only adds the persona's way of playing it) → `check` (each case tied to its source `capability#R4` + scenario name, no case without source, no source without case; the first judge question disappears: the expectation is the THEN itself) → `run-ai` or `run-human` → `ask` → `dossier` (one page: result and proof per case, tested version, fingerprint of each requirement) → `judge-2` (a case whose proof names no result its scenario states?) → `gate` → `record`.
- **Gate**: with an AI executor it follows the mode `gate` (a fifth gate): under `smart` it opens only on a failed case, a build assumption to settle or a proof judged insufficient; with a human executor there is no gate, their verdict is the validation.
- **"Verified"** is computed, not a status: a requirement is verified when a record exists for the same fingerprint of its block (the one of the merge guard), so a later MODIFIED invalidates it. The records are one machine-written file, `wiki/verified.json` (requirement, fingerprint, version, date, by whom), carried by the recette's PR with the record in its body; the tickets purge disappears.
- **A failed case** is a bug: the script creates a change `CHG-<n>` whose `change.md` (`skip_specs: true`, `from` the recette run) and `plan.md` have one ticket per failed scenario (`covers` the requirement, `allowed_paths` taken from the files the delivering PR touched), validated by the plan checks before the branch is created (otherwise nothing is created and the human is told). A gap qualified "wrong expectation", or a flow bug with no matching requirement, goes back to `/pilot-need`.
- **Launching the fix**: by hand, or proposed as a child session (`/pilot-build CHG-<n>`; `/pilot-build` without argument takes the next waiting change through `pilot.py pool build`, which lists the `change/*` branches with a ready plan); the build is always proposed, never launched on its own, and inherits the recette's `gate` mode (the launch warning then also lists the build's skipped gates). Questions and escalations always wait for the human. The same `kind: fix` entry could take a bug reported outside a recette (`pilot.py ticket bug` to adapt later).

**Decided, `build` starts from an existing plan**: when a valid `plan.md` exists on `change/<ID>` at start (the plan checks pass, whoever wrote it: a recette's change, a human, a resumed run) the design phase is skipped (`orientation`, audit, write, tickets, their judge and validator). Still run: the claim, the plan checks (also at plan creation by the recette: fail fast; and again at start, since the plan may have been edited and the overlap with the other open changes depends on the time), the plan gate by the mode, then the whole execution and closing. The ticket judge is skipped only for a script-generated `kind: fix` plan (one scenario per ticket); a hand-written plan keeps it. For a `kind: fix` ticket the techlead still validates the implementation in the child and the global review still runs; no one reviews the definition of the ticket (its `allowed_paths` is checked by the overlap check and the review, and the plan gate shows it under `always`).

**Decided, flow `technical-frame`** (admin; `--edit` / `--remove` as today):
- **Single writer of `guidelines/`**: `technical-frame` alone writes (and implements the rules of) the guidelines. `build` only reads them; when its audit finds a constraint that binds beyond the change, it sends the run to `technical-frame`, like a functional impact it sends to `need`. A plan therefore never writes or changes a guideline.
- **One type**: `guidelines/<topic>.md` with `kind: guideline | runbook` replaces the ADR and the runbook (blocks with an id: decision with its why, rules `by: rule | judgment`, steps and rollback for a runbook; `applies_to` in the frontmatter). `OVERVIEW.md` stays its own file, edited by the same workflow. **No `accepted` / `superseded` status**: a replaced or removed guideline is deleted, git keeps the history, like a REMOVED block.
- **Steps** (otherwise unchanged): `start` (human T intent) → `audit` (architect; reads the overview and the guidelines whose `applies_to` meets the intent) → `challenge` → `write` (architect) → `check` (format, id in the file name, `applies_to`, each rule `by:`, the replaced guideline exists) → `judge` (a decision or rule saying more than the intent? opposite to a listed guideline? two rules that cannot both hold?) → `validate` (techlead) → `gate 1` → `implement` (dev: linter, test or build constraint for each `by: rule` rule) → `ask` → `check-2` (each `by: rule` rule implemented and tied to a guideline rule, examples, injected violation detected, replay on history, existing violations per folder) → `validate-2` → `pr-ci` → `gate 2` → `merge`. A remediation work is a technical need for `/pilot-build`.
- **Gates follow the mode `gate`**: gate 1 (entries) under `smart` opens when the audit's delta is not empty, an assumption was made, a rework happened or a guideline is removed or replaced; gate 2 (verification) exists only when there are `by: rule` rules (as today) and, under `smart`, opens only when existing violations are left to freeze or a rule stayed at `judgment`; under `never` neither opens.

**Decided, flow `design-system`** (admin; `--edit` / `--remove` as today): same shape as `technical-frame`. Steps unchanged (`start` human F, `audit` designer, `challenge`, `build` designer with its demo page, `check` with the computed AA contrast, `validate` architect, `gate 1`, `theme` generated by script, `implement` dev with the rule "tokens only", `ask`, `check-2`, `validate-2` techlead, `pr-ci`, `gate 2`, `merge`). Changes: no `accepted` status (an entry present in `design-system.md` is in force, removing a token or a component deletes its line); `design-system` alone writes `design-system.md` (a prototype's elements "to integrate" give it its intent; bringing existing screens into compliance changes no behaviour, so it is a technical need that enters `build` directly); both gates follow the mode `gate` (gate 1 under `smart` opens when the audit's delta is not empty, an assumption, a rework, or the entry modifies or removes an existing token or component; a plain addition passes; gate 2 under `smart` opens only when existing screens in gap are left to freeze or a component has an uncovered state; under `never` neither); the format stays structured lines (the tokens and states are data read by code: contrast computed, theme generated). Detection of a need for it: see §10 (`design: [..]` field of a ticket).

**Decided, nothing to build**: a change that adds, modifies or removes no requirement and no scenario (only personas, the vision, or both) has nothing to build: its `need` PR applies it at once (`merge_delta.py` runs there) and no change folder stays open. A change with at least one requirement block goes through `build` as described.

## 6. Git

- `build` creates `change/<ID>` from `main`; one PR per change, squash by default.
- Each ticket works on `ticket/<ID>/TCK-02`, created from the current state of `change/<ID>` after its parents merged.
- A green ticket (checks, `check`, diff inside its `allowed_paths`) is rebased on `change/<ID>` then fast-forwarded: linear history, no merge commit; merges are serialized by `pilot.py`.
- A rebase conflict inside a run is a plan defect: the ticket goes `BLOCKED`, never an automatic resolution.
- At the end: rebase of `change/<ID>` on `origin/main`; if it fails, the run parks for the human. `merge_delta.py` adds its own commit on the branch before the PR.
- One branch per change also in a monorepo or with several apps: `allowed_paths` separates the layers, not branches.

## 7. Several changes in flight

By default `pilot-need` reads the wiki (the delivered reality), but `pilot.py` gives it the open changes that touch the same capabilities (id, title, requirements touched; read-only), and ids are reserved across open deltas.

- **Independent** (default): no MODIFIED / REMOVED on a requirement already targeted by an open change (a check).
- **Stacked**: `depends_on: CHG-011`; the PM reads the previous delta as if applied; merges happen in that order only.
- **Merge guard**: each MODIFIED / REMOVED records the fingerprint (`base`, written by `pilot.py`, not by the agent) of the wiki block it was written against. If the block changed before `merge_delta.py` runs, the merge is refused and the run goes back to the need, instead of overwriting silently.

## 8. Deterministic mechanics to build

- `pilot_checks.py`: grammar of Requirement / Persona / Scenario, ADDED / MODIFIED / REMOVED consistency against the wiki, overlap check between open changes, plan checks (coverage, parallel disjointness), `check` run per ticket, diff outside `allowed_paths` blocks the next step (`allowed_files` in v13: `pr merge` already refuses an out-of-scope diff, so extend rather than create).
- The delta merge (`pilot.py change merge <ID>`, code in `pilot_checks.py`, no separate `merge_delta.py` script to copy): runs only when 100 % of the tickets are `DONE`; creates the capability file if the domain is new; adds the ADDED, replaces the MODIFIED, removes the REMOVED (generic over any block with an id); verifies the `base` fingerprints; leaves the change folder to be deleted by the merge (no `merged` status exists).
- `pilot.py change`: `next-id` (never reused: disk, branches and the history of `changes/`), `list`, `next-req` (counts the open changes on disk; two needs not yet merged to `main` may propose the same id, the merge then refuses an ADDED id that exists), `stamp` (the only writer of `base`), `merge` (all or nothing), `schedule` (ready / waiting / blocked / running from git and the failed list), `verified` (the only writer of `verified.json`); `config set gate always|smart|never`, `critical_paths` (csv) and `smart.requirements|tickets` (thresholds); the serialized ticket merge into the change branch comes with the `ticket` workflow.
- Workflows: `need`, `build`, `ticket`, `accept`, the admin ones.

## 9. Gates

**Four gates**, the only ones the mode `gate` rules: **need** (human F), **plan** (human T, decisions and split together), **ticket** (only a ticket the plan marks sensitive, in the child, between `validate` and `merge`), **final** (human T, in the parent, before the merge to `main`).

**Mode** `gate`: `always` (default: each gate opens by its base rule), `smart` (a gate opens only when a human has something to decide), `never` (no gate opens). `features` is dropped. Set in the project config, overridden per run with `--gate`. The rule of `smart` is computed by code, per gate; thresholds in the config (defaults: 3 requirements, 4 tickets):
- need: the audit's delta is not empty, an assumption, a rework by the judge or the validator, a MODIFIED or REMOVED block, or more than N requirements; a single ADDED with no signal passes;
- plan: an assumption, a rework, a transverse decision (which the audit sends to `technical-frame` instead), more than N tickets or several layers, a ticket in `critical_paths`;
- ticket: marked sensitive (`critical_paths` of the project config matched by its `allowed_paths`, imposed by code and not removable by an agent, or `gate: human` set by the techlead and visible at the plan gate), an assumption, a rework;
- final: an escalation, an assumption, a rework, a `BY judgment` scenario, aggregated over every ticket and the global review.

Under `never` the `critical_paths` no longer protect (`smart` honors them). Guards: a skipped gate is recorded `gate-not-required` with its reason and listed in the PR dossier; `--gate never` prints the gates it will skip before starting; the PR to `main` still goes through CI.

**Not gates, never ruled by the mode** (questions and blocks): `challenge`, `ask`, an escalation after two failures of one check, a partial end, an impossible scenario or a contradicted decision. The human inputs: the request (`start` of need) is always asked; the plan's direction, when given as an argument at launch, is used as is under every mode; otherwise it is asked as today under `always`, is "no direction" under `never` (never asked), and under `smart` it is "no direction" unless the audit (architect + techlead) judges one is needed, in which case it raises a question card. The gates of `accept` and of the admin workflows follow the mode as well (§5); `proto`'s acceptance gate is unchanged.

There is no express path: a small change follows the standard flow (`need`, then `build`) with `--gate smart`, which skips every gate that has nothing to decide, and its plan has one ticket.

## 10. A workflow that needs another workflow

> **Superseded (beta.23):** `--spawn` was removed; the run's gate mode decides (`pilot_checks.spawn_decision`): `never` opens a child without asking, `always` always asks, `smart` asks for a missing workflow and for tickets only when one is sensitive.

One generic mechanism, the same parent / child link `build` already uses for its tickets.
- **Detection**: by judgment, the audit of `build` (architect and techlead) puts a line "impact on the frame" in its delta with the workflow to run: `need` (a functional impact no delta frames), `technical-frame` (a constraint that binds beyond the change), `design-system` (an interface element missing or to change); `challenge` opens on it (a discussion, not ruled by the mode). By code, a UI ticket may list `design: [FilterChip, color.accent]`: the ticket checks fail with `design-system-missing` when an element is absent from `design-system.md`. `proto` detects the same gap at its gate (elements outside the design system decided "to integrate").
- **Outcome**: the run parks (`waiting`, reason `needs`, `waits_on` = workflow + intent) and proposes to the human to launch that workflow in a child session (`create_session`, prompt `/pilot-<workflow> "<prefilled intent>"`). `--spawn ask` (default) proposes; `--spawn auto` launches without asking (the session is still opened by the parent's skill with `create_session`, or the command printed when the tool is absent, see §5) (also used by `accept` for a `kind: fix` build). A refusal leaves the run parked and the human decides (run it themselves, change the intent, give up).
- **The child is an ordinary run**: its workflow is unchanged, its gates, questions and discussions are those of a manual launch (the mode `gate` does not make it autonomous), it shows in the cockpit; its record only gains a `parent` field, and the parent's a `waits_on`, so the cockpit shows the link. A parent waiting for a child is visible, and so are a child's tickets.
- **Resume**: the source of truth is a coded condition (the child run ended `accepted` / merged, read on `origin`), evaluated at the entry of the wait, at each `run wake` and at each `run resume`. The `run wake` that `pr merge` answers and a message from the child's session to the parent's session (if it is alive) are nudges, never the truth. If the parent session is gone (container reclaimed), the cockpit shows "ready to resume" and any session can `run resume`. On resume the parent fetches `origin/main`, rebases `change/<ID>` on it (it only carries the plan) and replays the step that detected the need (`loop_to`), not the start.
- **Guards** (code): no cycle (a workflow cannot need one already in its chain of parents); a child rejected or abandoned never resumes its parent, which stays parked for the human.
- **Replaces** the per-flow notes: `proto` waiting for the design system (`wait-design-system`), the redirections of `build` to `need` / `technical-frame` / `design-system`, and the flags `--fix auto` and `--frame auto` (one setting, `--spawn ask|auto`). The ticket children of `build` are the same link, launched automatically.

## 11. Skills

13 today, 11 after: removed `pilot-plan` (merged into `pilot-build`), `pilot-wiki` and `pilot-architecture` (read-only skills that only added a discipline: read the index first, cite the path, say "not covered" instead of filling from the code); added `pilot-wiki-init` (brownfield, once per domain). Kept: `pilot-need`, `pilot-build`, `pilot-accept`, `pilot-proto`, `pilot-design-system`, `pilot-technical-frame`, `pilot-wiki-init`, `pilot-init`, `pilot-update`, `pilot-dashboard`, `pilot-help`. The three reading rules move to the `PILOT:INTRO` marked block of a project's `CLAUDE.md` (re-synced by `/pilot-update`); the commands `pilot.py wiki` and `pilot.py arch` stay, the workflows use them to select their entries ("by script, index first"), and so do the link docs `pilot-link-wiki.md`, `pilot-link-architecture.md` and `pilot-link-knowledge.md`.

## 12. The remaining skills and the personas

- **`pilot-wiki-init <area>`** (brownfield, once per domain): a small workflow from the `document` pattern (`start` human: the area, `write` PM reading the code, tests and docs of that area, `check`, `judge`, `validate` architect, `gate`, `end`); it is the only wiki writer allowed to read code. It drafts `wiki/<capability>.md` files (Purpose, Requirements, Scenarios; `BY test` when a test states it, `BY human` otherwise), the judge asks per requirement for a citation of the code or test that states it (a requirement with no evidence fails), the gate follows the mode `gate`, and the PR merges the files directly (nothing to build). It writes no `verified.json` entry: nothing is verified before a recette.
- **`pilot-update`**: same role (re-sync the project's copies with this repo, delete what no longer exists upstream, re-sync the marked blocks); the `PILOT:INTRO` block gains the three reading rules of §11; the file-level migration of existing projects (`pilot.py bootstrap`) is specified in §15.
- **`pilot-help`**: same role (read-only); it lists the 11 skills, the flag `--gate always|smart|never` (`--spawn` superseded, §10), and a goal-to-command table updated to the new cycle.
- **`pilot-init`**: renders the new skeleton: `wiki/` (`VISION.md`, `personas.md`, `verified.json`), `architecture/` (`OVERVIEW.md`, `guidelines/`, `design-system.md` when the module is on), `changes/`, `.pilot/` (state with `gate` and `critical_paths`, workflows, `formats.json`).
- **`pilot-dashboard` (cockpit)**: one card per change (§3), the parent / child links of §10, the verified state of each requirement from `verified.json`, the gates skipped by the mode.
- **Personas** (`pm`, `architect`, `techlead`, `dev`, `e2e`, `qa`, `designer`): unchanged; their duties are the task docs of the new workflow data, and the lint keeps checking the lists. `qa` prepares less (the case list is generated by code).

## 13. Implementation order (proposal, to confirm)

On a work branch, `VERSION` at `X.0.0-beta.N`, one step per PR: (1) `formats.json` and `pilot_checks.py`: the grammar parser (capability, delta, plan, guideline, overview, vision, persona), fingerprints, the plan checks, with their tests; (2) `merge_delta.py` and `pilot.py` (change ids, change branches, `needs` links, gate modes, `critical_paths`, `verified.json`, pool); (3) the workflow data (`need`, `build`, `ticket`, `accept`, `technical-frame`, `design-system`, `proto`, `wiki-init`) with their task docs and persona lists; (4) the skills, templates, cockpit and `pilot-help`; (5) the migration of existing projects (`bootstrap`); then the major release.

**Implementation status** (branch `claude/brave-babbage-6mzsi7`, `VERSION` 14.0.0-beta.N):
- Step 1 done (beta.1): the grammar parser, fingerprints, `stamp_base`, `apply_delta` and the checks of every format, registered as `spec.*` checks in `pilot_checks.py` (`scripts/test_spec.py`, run in CI); `formats.json` gains a `spec` block of enums. The v13 formats and checks are untouched until step 3.
- Step 2 done (beta.2): `pilot.py change next-id|list|next-req|stamp|merge|schedule|verified` and `config set gate|critical_paths|smart.*` (the code lives in `pilot_checks.py`, there is no `merge_delta.py`). Not yet wired: the run engine (`Machine`: claims, pool, resolve, wake) still serves the v13 targets.
- Step 3 done (beta.5): done: the engine on changes (`pool`, `resolve`, `build_scope`, eligibility for `build`, `ticket`, `accept`, contract statuses, snapshot of changes), the workflow data of `need`, `build` (with `build.branch`: `change/<ID>` created with the plan after gate T), `ticket` and `accept` (cases generated by script, `accept.record` writes `verified.json` and a `kind: fix` change), `plan.json` removed, the gate modes per gate, the task docs (`write-plan`, `write-corrections`, `write-need`, `implement`, `write-e2e`, `review-diff`, `write-dossier`, `recipe-*`, `audit`, `validate`), the persona lists, `pilot-process.md`, the runner link doc, the skills `pilot-build` and `pilot-ticket` (`pilot-plan` removed), `scripts/seeded_defects.py`, and the tests (`test_pilot.py` on a v14 `Project` fixture; the v13 files stay in `LegacyProject` for the v13 `wiki` / `arch` commands until step 4 replaces them).
- Step 3 later parts (beta.4, beta.5): `technical-frame` on guidelines (`technical-frame.check`, `check-2`, `rules-required`, gates by mode), `design-system` gates by mode and `architecture/design-system.md`, `wiki-init` (workflow, check, task doc, skill), the `needs` link (`run needs`, `run start --parent`, `run spawn-list`, condition `child-ended`, resume replays the parked step; the skills that detect a need and open the child session come with step 4), `pilot.py wiki`/`arch` reading capabilities and guidelines (v14 `Bundle`; `next-id` and `set` gone), the `ticket` command and the dead v13 checks removed, `pilot-link-wiki|architecture|knowledge.md`, `pilot-task-write-technical-frame|implement-rule.md`. The bootstrap tests of the v12 to v13 conversion are skipped until step 5 rewrites `bootstrap`; `pilot.py doctor` flags the v13 layout. Still v13 until step 4: the skills (need, accept, technical-frame, design-system, proto, wiki, architecture, init, update, dashboard), the templates, the cockpit page and the published diagram pages.
- Step 4 done (beta.6): the skills (`pilot-need`, `pilot-accept` rewritten; `pilot-wiki` and `pilot-architecture` removed; `pilot-init`, `pilot-update`, `pilot-dashboard`, `pilot-help`, `pilot-design-system`, `pilot-technical-frame`, `pilot-proto` aligned), the intro/architecture/commands templates and `pilot-legacy-blocks.json`, the cockpit page (one card per change, stages To plan / Design / Ready / In progress / In review / Blocked, To verify and Verified derived from the capabilities' verified requirements, ticket rows in the card, wiki and architecture tabs of the v14 entries; gate modes always|smart|never), `scripts/demo_snapshot.py`, `scripts/test_dashboard.js` (131 checks), `pilot-cockpit.yml` (open `change/*` branches laid over the default branch so plans are seen), README. The workflow diagram pages regenerate with `scripts/workflow_pages.py` but are published by hand (the wiki-init page still shares technical-frame's URL in the cockpit). Left for step 5: `pilot_bootstrap.py` (v13 to v14), the legacy v13 formats of `formats.json` it converts from, `WIKI_KINDS`/`ARCH_KINDS`.
- Step 5 done (beta.7): `scripts/pilot_migrate.py` (v13 entries to capabilities, `verified.json`, changes with converted plans, guidelines; section 15) run by `pilot_bootstrap.py`, which now refuses a project older than 13 (`older-than-13`), converts `gate.build` to `gate`, checks each converted plan with `build.plan-check`, and lists run/claim branches and v13 PRs to clean up; `BootstrapTests` rewritten on a v13 fixture; `pilot-update` skill and `docs/migration.md` rewritten. Dead v13 formats and helpers removed (beta.8). Left: release `14.0.0` after the cockpit tests.
- Beta.8-10: dead v13 formats and helpers removed; one example of each case per workflow in the demo; `run relay` (a child's open question shown by its parent run, with what the change already holds); technical changes: `change.md` carries `skip_specs: true` (no `targets`, no `specs/`), `plan.md` has no `kind`/`Intent`/`from`, `need` writes the technical change (PM audit `technical:`, judge question, gate F open under `always` and `smart`, cited requirement checked), a recette's failed case and a migrated RFC with no target create the same kind of change, `build` always starts from an approved `change.md` (§14.1).
- Beta.34: `formats.json` declares every v14 document under `documents` (kept equal to the checks by `DocumentFormatTests`); `change.md` no longer carries `targets` (the folder says what the change touches: `specs/*.md`, `VISION.md`; the cockpit's `targets` is derived from it; a `targets:` key in an open change is ignored); `change-without-delta` replaces `missing-frontmatter targets`, `spec-missing`, `spec-not-targeted`, `vision-file-missing`, `vision-not-targeted`. `wiki/personas.md` now requires `id`, `title` and `description` like the vision (`persona_problems`; the migration's `personas_text` writes all three).
- Beta.36: `pilot.py` and `pilot_checks.py` are split into `scripts/pilot_lib/` (`engine/`, `checks/`, one module per concern, copied as `.pilot/pilot_lib/`); `pilot.py` stays the entry point and `pilot_checks.py` is gone (a project's old copy is deleted by the update). The code before this entry that names `pilot_checks.py` is now in `pilot_lib/checks/`. The dead first `entry_hash` of `pilot.py` (shadowed by the snapshot's) is dropped.
- Beta.37: `Machine` is split into mixins (`engine/claims.py`, `records.py`, `views.py`, `lifecycle.py`, `advance.py`, `pullrequests.py`; method bodies unchanged); the coordination-refs fetch is called as `shell.fetch_coordination_refs()`. A change can create `wiki/personas.md` (its delta carries the front matter). `generic-result` refuses a THEN that says nothing, `tautological-test` a test asserting what is true whatever the code does (18/20 seeded defects caught by code).
- Beta.38: the human frames, the AI audits and does not propose. The `audit` task no longer carries a `resolution` nor (need) a proposal: it lists contradictions, overlaps and gaps with a `consequence`, then `existing` lines (how the existing behaves, facts only); it gives options only when the human asks in the challenge. The writers transcribe the need (`write-need`) or the build direction (`write-plan`) and declare anything they add as an `ASSUMPTION:` or a `QUESTION`. Wording only: no code change; the `direction` of build is the technical framing.
- Beta.39: the plan gate shows, by code, each ticket's `allowed_paths` grouped under the apps of the overview (`plan_touches`, also in the card's plan document); the tech lead writes folders rather than file lists.

## 14. Decided questions

1. **A purely technical change** (refactor, dependency, a bug against a requirement the wiki already states) is a change with `skip_specs: true` in its `change.md`, as OpenSpec marks a change with no spec delta: no `specs/`, no `VISION.md`, an `## Intent` (for a bug, citing `<capability>#R<n>`, checked to exist). `need` writes it: the audit of the PM classifies the need (`technical:`; a doubt is a question, without an answer it is functional; a durable rule or an interface element goes to `technical-frame` / `design-system`), the judge refuses `skip_specs` on an Intent that asks for something observable, the architect validates, and gate F opens under `always` and `smart` (the classification is the thing to decide) and not under `never`. `build` takes it like any approved change: its plan carries no `kind`, a plan of a `skip_specs` change modifies no scenario and its tickets only cover existing ones (non-regression), `merge_delta` has nothing to merge and closes the change. A recette's failed case creates the same kind of change (`from` the run).
2. **Personas**: one `wiki/personas.md`; it can be split later without changing the format (the delta works on blocks with an id).
3. **One change for several capabilities**: since the OpenSpec layout is adopted, one `specs/<capability>.md` per capability touched under one `change.md`; a need too big to read at once is split into two changes.

## 15. Migration (v13 to v14)

The migration starts from v13 only (`13.x` to `14.0.0`): the v12-to-v13 converters of `scripts/pilot_bootstrap.py` (prose wiki, prose ADRs, Behavior flows) are deleted, and `docs/migration.md` says that an older project goes through the last v13 first. `pilot.py bootstrap` keeps its frame: dry run first, a file replaced or deleted only if byte-identical to a version PILOT once committed, `state.json` cleaned, the `PILOT:*` blocks re-synced (the outgoing text of a changed snippet goes into `pilot-legacy-blocks.json`), then `wiki lint`, `arch lint` and `doctor`.

Converted without judgment:
- `FEAT` `verified` → `wiki/<slug>.md` (slug taken from the file name), one requirement `R1` per feature (statement built from its goal, "The system SHALL satisfy this feature: …"), one scenario per criterion (`when` → WHEN, `then` → THEN, `by` → BY, no GIVEN); rules `R` and edge cases `L` become `by: judgment` scenarios (as the v12-to-v13 migration did).
- `FEAT` `specified` or `in_build` → not in the wiki (it describes the delivered reality) but an `approved` change `changes/CHG-nnn/` that adds the capability; `FEAT` `deprecated` → deleted (git keeps it).
- `UF` → a `kind: flow` capability (steps as a chained scenario, `capabilities` = the features pointing at it); active `PERSONA-nnn` → blocks of `wiki/personas.md`; `VISION.md` → prose sections, principles as blocks.
- Accepted `ADR` and `runbook` → `architecture/guidelines/<slug>.md` (`architecture/apps/<app>/guidelines/` kept for an app's); `superseded` ADRs → deleted; `OVERVIEW.md` → `### App:` and `### Link:` blocks; `design-system.md` gains `id`, `title`, `description`.
- `state.json`: `gate.build` → `gate` (`features` → `always`), empty `critical_paths`; skills `plan`, `wiki`, `architecture` deleted when unmodified, `pilot-wiki-init` added; `pilot-cockpit.yml` replaced.

Work in progress is migrated too (nothing is refused):
- a `FEAT` `specified` with no RFC → an `approved` change with no plan (`build` plans it); a `FEAT` `in_build` → one change per RFC (its `specs/` files are the capabilities of its features) with a **converted plan**: the RFC's decisions `D` with their `why` and its alternatives `A` as `rejected`, its components, contracts, states and edge cases as one prose decision "Design elements (migrated from RFC-xxx)"; its tickets `ready`, `in_progress`, `in_review`, `blocked` or `failed` all become tickets to run (`allowed_files` → `allowed_paths`, `shared_locks` → `locks`, `Action` → `do`, `Exit` → `exit`, `Covers` → `covers` with a criterion `AC2` becoming `<slug>#R1.2`, `layer` taken from the app whose path holds the files, `check` = the project's `commands.test`); its `merged` tickets stay in the plan with `done: legacy`. `plan.check` runs at the end of the migration and its failures (e.g. a decision no ticket implements) go to the `todo`; the plan goes through the plan gate when `/pilot-build` starts.
- v13 runs not done for `need`, `plan`, `build`, `accept`, `technical-frame` and `design-system` are abandoned (their steps no longer exist, they cannot resume): their targets are migrated as above, their run branches are listed in the `todo`; `proto` runs are kept (the workflow does not change, `need` still reads an accepted prototype).
- A ticket with an open v13 build PR is migrated: its plan ticket carries `- from: <the PR branch>` (a file change only; the migration touches nothing on the remote), and at its first run the ticket starts at `check` on that work (§5); a ticket with no PR is restarted from scratch, its in-flight work is lost. The PRs of the other workflows (a `need`'s docs, a `technical-frame`'s rules, a `design-system`'s theme, a recette's record) are in the v13 format: listed in the `todo`, the human closes them and relaunches the v14 command. The `pilot-claim/*` branches are not touched either: listed with the commands.

Left to the human (the `todo`): polish the mechanical SHALL statements with `/pilot-need --edit`; the ambiguous words the lint reports; delete the `pilot-claim/*` branches, the abandoned run branches and the labels and issues that no longer mean anything (commands listed); decide the open PRs; run `/pilot-build` on each migrated change.

Decided: (1) one requirement per feature rather than per criterion (safe statements; `verified` and `covers` are per feature until a `need --edit` splits it); (2) a `verified` feature carries over (its `fingerprint` computed by the migration from the converted requirement block, so a later MODIFIED invalidates it) to `verified.json` with `executor: "legacy"` and `by: "migration"` (shown as "verified (legacy)" in the cockpit), the v13 records being PR bodies a machine cannot read; (3) `specified` and `in_build` features become approved changes, never wiki capabilities; (4) pending RFCs and tickets are converted as above, nothing is dropped; (5) the migration does not refuse while work is open.

## 16. Cockpit

**Iso in features**: nothing the cockpit does today is dropped. Same Artifact with its own database (`snapshots`, `events`, `meta`, `wiki`, `architecture`, `design`, `protos`), same feeding (an event per run step, a snapshot and an incremental `sync` at the end of a run, `pilot-cockpit.yml` writing the snapshot on the branch `pilot-cockpit` that the page re-reads every minute), same tabs (Work, Prototypes, Wiki, Design, Architecture), same two roles, same filtering counters and "my runs" filter, same urgent sort (waiting-human first), the command that takes each card, the runs with their sessions, the gate and question cards assembled by code, the collapsible stages. Gates are still answered in the session of the run. The Design and Prototypes tabs and the feeding mechanics are not touched. What changes is the data model the board and the cards are drawn from.

**Board, same stages**, drawn from changes instead of features, RFCs and tickets:

| Today | In v14 (a change, `CHG-nnn`) |
|---|---|
| To plan (features / flows `specified`) | To plan: `approved` changes with no plan |
| Design (RFC in design) | Design: the plan phase of `build` is running (design, ticket checks, plan gate) |
| Ready (ticket `ready`) | Ready: a change with a valid plan not yet taken (a recette's change, a migrated change) |
| In progress (ticket `in_progress`) | In progress: the ticket child sessions are running |
| In review | In review: the closing (global review, PR, CI, final gate) |
| Blocked (`blocked`, `failed`) | Blocked: a failed ticket, a partial end, a parent parked on `needs` |
| To verify | To verify: delivered changes whose requirements are not verified |
| Verified strip | Verified: the requirements whose `verified.json` entry matches the current fingerprint ("verified (legacy)" for a migrated one) |

The counters keep their meaning (`plan`, `ready`, `doing` = in progress and in review, `blocked`, `accept`, awaiting a human). The roles keep their stages (`produit`: to plan, to verify, the Wiki; `tech`: the build stages, Architecture).

**Decided, display rules** (a first version, to adjust once it runs in the demo cockpit):
- **One card per change for its whole life**: the need running or done, the plan, the build, the closing, the recette, until verified. Before the change is written, the `need` run is what is shown. A `technical` or `fix` change starts at the plan.
- **Tickets stay in the card's detail** (progress bar, one row per ticket with run, session, state). A ticket waiting for a human (question, ticket gate, failure) also raises its own card in Blocked, linked to its change, which disappears when the ticket resumes or ends. Healthy tickets raise none.
- **After the merge**: the card goes to To verify, then leaves the board for the Verified strip when every requirement of the change has a matching `verified.json` entry.
- **No card for the other workflows** (`technical-frame`, `design-system`, `proto`, `accept`, `wiki-init`): they stay in their tabs and in the runs list. Exception: a workflow launched because a parent waits for it (`needs`) raises a transient card in Blocked, linked to the parent like a blocked ticket, which disappears when its run ends; the parent keeps its "waits for <workflow>: <intent>" badge. Links are clickable both ways; "ready to resume" shows when the parent's session is gone. The snapshot carries `parent` and `waits_on` on each run.
- **Open point**: `changes/<ID>/` is deleted at the merge, so the delivered change (id, title, requirements, merged PR) must be kept to show To verify; the cockpit database (snapshots, events) or the merged `change/<ID>` PR can serve, to settle when the snapshot is built.

**The card of a change** replaces the cards of features, RFCs and tickets: id and title, kind, the capabilities as chips (`targets`, derived from `specs/*.md` and `VISION.md`; for a `skip_specs` change, deduced from the capabilities its tickets `covers`), the counts of requirements added, modified and removed, a progress bar over its tickets, the "waits for a human" badge, the parent / child links (`needs`), and on unfolding the delta of each capability, the tickets as rows (what a ticket card shows today: its run, its session, its state, its dependencies) and the gates skipped by the mode. A technical or fix change shows its intent instead of a delta.

**Wiki and Architecture tabs**: capabilities with their requirements and the verified state of each; `OVERVIEW.md` and the guidelines (no ADR, RFC or runbook entries).

**Snapshot**: `changes` (id, kind, status, targets, counts, tickets with their runs) replaces `tickets`; plus `verified`, `gate` (the mode instead of `gate.build`) and `critical_paths`; the runs, claims, modules, language and workflow lists stay. The plan of an open change lives on its `change/<ID>` branch, not on `main`: the snapshot reads the open `change/*` branches of the origin, and `pilot-cockpit.yml` fetches them at its checkout. The state of the tickets comes from the run records, as the runs do today.

**Language**: the labels of the page are written in English as the source and French is the translation shown according to `language` (the pairs `L(fr, en)` are inverted: mechanical, no visible effect for French users).

