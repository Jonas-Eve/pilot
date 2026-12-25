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
| `drift` | finds where code and documents disagree and fixes it by PR | `wiki-init` |

## Decisions

- **Chaining.** A workflow that needs another invokes its skill. Whether in the same session or a new one is the user's choice. Each
  keeps its own run, claim and cockpit row. PILOT never creates, messages or archives a session: `run relay|told|archivable`,
  `tell_parent` and every `create_session` / `send_message` instruction go away. `run needs` and `run start --parent` stay (they are
  what links the two runs); the parent resumes as today.
- **Build.** One session. It drives one `ticket` run per ready ticket, each in its own git worktree, running the agents of the
  independent ones in parallel; `depends_on` keeps the rest sequential. `ticket` stays a workflow file (its run is what the cockpit
  shows) but is internal: no skill. A ticket's question or gate is asked in the build session while the other tickets go on.
- **Whole suite on the assembled branch.** A new `build` step after `join`, before the review, runs the project's `test`, `rules`
  and `e2e` commands on `change/<ID>`; a failure becomes correction tickets.
- **Technical request.** `tech` writes the change itself (no delta: `skip_specs`) with `plan.md` holding the decisions only; `build`
  writes the tickets. A request that only touches guidelines, components or runbooks creates no change. `tech` is optional: without
  it `build` takes the decisions.
- **Statuses of a requirement**, computed, never written: `planned` (in the delta of an open change), `implemented` (in the wiki),
  `verified` (in `wiki/verified.json` for its current fingerprint). The wiki never holds planned text.
- **Drift.** Scope: `functional`, `technical` or both, on an area or everything. The audit lists each gap with its evidence; the
  human decides per gap: fix the code, write the wiki, write a guideline / component / runbook, or leave it. No change object: the
  run makes the edits itself (code test-first, documents through the existing format checks) and opens one PR, or several as the
  human groups them. Documenting an area with no wiki is a functional drift (what `wiki-init` did).
- **Design system.** `proto` can update it from a prototype, or alone (`--edit`, `--remove`).

## Stages

1. One session: `build` drives the tickets; `pilot-ticket` skill and cross-session mechanics removed; whole-suite step.
2. `technical-frame` becomes `tech`, with the technical change.
3. `design-system` folds into `proto`.
4. `drift` replaces `wiki-init`.
5. Statuses in the cockpit, `/pilot-update` path for a project on an earlier beta, docs, maintainer review, PR.
