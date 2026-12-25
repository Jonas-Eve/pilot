# Six workflows, one session — design of the 14.0.0 rework

Human-only: no skill or agent reads this. Delivered as one PR; `VERSION` stays `14.0.0-beta.N` and rises at each stage.

## Workflows

| id (skill `pilot-<id>`) | Does | Replaces |
|---|---|---|
| `need` | a request becomes a change: the delta of the wiki | `need` |
| `tech` | technical design: guidelines, components, runbooks, overview; and/or the technical decisions of a change | `technical-frame` |
| `proto` | prototype and design system | `proto`, `design-system` |
| `build` | tickets, run in one session, then one PR | `build`, `ticket` |
| `accept` | QA on the deployed main | `accept` |
| `drift` (TODO) | finds where code and documents disagree and fixes it by PR | |

## Decisions

- **Chaining.** A workflow that needs another invokes its skill. Whether in the same session or a new one is the user's choice. Each
  keeps its own run, claim and cockpit row. PILOT never messages or archives a session, and creates one only on the human's yes (below): `run relay|told|archivable`,
  `tell_parent` and every other `create_session` / `send_message` instruction go away. `run needs` and `run start --parent` stay (they are
  what links the two runs); the parent resumes as today.
- **Build.** One session. It drives one `ticket` run per ready ticket, each in its own git worktree, running the agents of the
  independent ones in parallel; `depends_on` keeps the rest sequential. `ticket` stays a workflow file (its run is what the cockpit
  shows) but is internal: no skill. A ticket's question or gate is asked in the build session while the other tickets go on.
- **Whole suite on the assembled branch.** A new `build` step after `join`, before the review, runs the project's `test`, `rules`
  and `e2e` commands on `change/<ID>`; a failure becomes correction tickets.
- **Technical request.** `tech` writes the change itself (no delta: `skip_specs`) with `plan.md` holding the decisions only; `build`
  writes the tickets. A request that only touches guidelines, components or runbooks creates no change. `tech` is required: every change goes `need` → `tech` →
  `build`, and `build` refuses a change with no plan. It only splits the plan into tickets and runs them. A fix change of `accept`
  carries its plan already.
- **Guidelines are written by `tech` only.** `tech` delivers the plan's decisions and, only when something is transverse, the
  guidelines, components or runbooks in `architecture/`; often none. `build` never writes them: a constraint that binds beyond the
  change parks the run on `tech` (`run needs`): a safety net that should not be used.
- **Guidelines land at design time.** `tech` merges them to `main` before the code follows them; gaps with existing code are
  `drift`'s. An abandoned change's rule is retired with `tech`.
- **Stale plan.** The plan records the fingerprint of the change's requirements; `build` refuses a plan whose fingerprint moved
  and sends it back to `tech` (a code check). The fingerprint is optional for now: a plan without one is accepted.
- **Statuses of a requirement**, computed, never written: `planned` (in the delta of an open change), `implemented` (in the wiki),
  `verified` (in `wiki/verified.json` for its current fingerprint). The wiki never holds planned text.
- **Drift.** Scope: `functional`, `technical` or both, on an area or everything. The audit lists each gap with its evidence; the
  human decides per gap: fix the code, write the wiki, write a guideline / component / runbook, or leave it. No change object: the
  run makes the edits itself (code test-first, documents through the existing format checks) and opens one PR, or several as the
  human groups them. TODO, not built. `wiki-init` is removed without replacement.
- **Design system.** `proto` can update it from a prototype, or alone (`--edit`, `--remove`).

- **Change statuses** (never "planned", which is a requirement's): `to design` (created by `need`), `ready to build` (plan
  validated), `in build`, `built`.
- **`drift` and verification.** A drift code fix puts the requirements it touches back to `implemented` (the one writer of
  `verified.json` besides `accept`, and it only removes). A `build` that breaks an untouched requirement is left to tests and `accept`.

- **No gate on the ticket split.** The plan gate is in `tech`; `build`'s tickets are checked by code and read by an agent, and only
  a sensitive ticket has a human gate.
- **`tech` may amend the change.** A light adjustment of the delta is made in `tech`, shown as a diff at its gate, and the
  fingerprint is taken after it. A major one, where the feature has to be rethought, goes back to `need`; the human decides which.

- **Cockpit, parallel tickets.** One row per `build` with its tickets folded under it (grouped by the change id in the ticket id);
  folded unless a ticket waits for the human, such a build sorted first and its question visible folded; progress `n/m`; "open the
  session" once, on the build; a finished build keeps its row.

- **Next workflow.** At the end of a workflow the human chooses: here, a new session (`create_session` on the same repository, only
  on their yes; without the tool, print the command) or later. No report back, no relay. Offered only once the finished
  workflow's PR is merged (never while a PR is open or the run unmerged); a workflow with no PR offers it at its successful end.

- **Conversation.** In `need`, `tech`, `proto` and `drift` (and whenever `build` or `accept` asks), the human brings the choice and
  the ideas. The AI describes what exists only on request, proposes only on request, and keeps the whole coherent: blockers,
  inconsistencies and holes, one question at a time, the rest re-evaluated after each answer (kept, reworded or dropped).

  A `build` question states the problem only: no options, no recommendation unless asked. Small details stay recorded
  assumptions (default taken, shown at the gates), and every run ends by recalling, from the run record (code), those it took.

- **Design system gap in `proto`.** An element missing from, or inconsistent with, the design system is asked in the run: create
  or change it there, or adapt the mockup. No pause for another workflow.
  The design-system changes are merged (PR) when the prototype is accepted; on a rejection the human says which to keep, and only
  those are merged.

- **Build adjusts the design.** A light technical adjustment is `build`'s own (`pilot.py plan adjust`, written in the plan's
  `## Adjustments`, carried by code to `change/<ID>` and the ticket trees, recalled at the end of the run and in the dossier). A
  really small one with no impact is not asked; one whose options differ in effect or cost is a question stating the problem only,
  never ruled by the gate mode. `build` goes back to `tech` only when the design has to be seriously rethought, the human's call.
  It still writes no guideline. (This replaces "a hole the plan left parks the run on `tech`".)

## Stages

1. One session: `build` drives the tickets; `pilot-ticket` skill and cross-session mechanics removed; whole-suite step.
2. `technical-frame` becomes `tech`, with the technical change.
3. `design-system` folds into `proto`; `build` adjusts the design itself.
4. `wiki-init` is removed, without replacement (user decision). TODO, later: `drift`, to be validated with the user first.
5. Statuses in the cockpit, docs (done, beta.52); then maintainer review, PR. No migration: the format of a change stays; finish the runs in progress before updating.
6. The conversation rules above, in every workflow (done, beta.53).
7. After the merge: regenerate the workflow diagram pages (`scripts/workflow_pages.py`) and update the published artifacts (and the demo cockpit).
