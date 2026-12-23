# Cockpit: one document per object, no snapshot

Human-only design note (no agent reads it). Status: proposal, nothing implemented.

## Why

The snapshot (`snapshots/<owner>__<repo>`, one 240 KB document) dates from the GitHub-issues era. Today the repository holds every object (`changes/CHG-nnn/`, `ticket/…` and `change/…` branches, `pilot-run/…`, `pilot-claim/…`) and the cockpit only monitors them. Only a session can write the database (`ArtifactData` / `db_write`), and a session does not reliably write the snapshot: myavimobility's is from 2026-12-20 while its events are current. A stale snapshot then shows abandoned runs and old changes as live.

## Constraints measured, not assumed

- The page reads only the artifact database (CSP blocks other hosts). The engine, run from a shell, cannot write it: a session relays.
- `db_write` on a document that already exists (`set`, `merge`, `update`, `delete`) needs `ifVersion`, i.e. a read first. A relay that forgets, or reads stale, is refused. A new document needs none.
- A document holds at most 256 KiB, a call 50 ops, and calls are rate-limited.

So the model must make every write a **new document**, and the **engine, not the agent, must decide what to write**.

## Model

All collections append-only; the page folds them.

| Collection | One document per | Carries | Page keeps |
|---|---|---|---|
| `events` (exists) | run command (`start`, `advance:*`, `answer`, `park`, `resume`, `end`) | the run row (workflow, target, step, state, loops, session, question, card, result) and, when the run has a change, its `change` row | the latest per run → **runs**; the latest `change` per id → **changes** |
| `project` (new) | change of the project's configuration | modules, language, gate, workflows, workflowSteps, workflowPatterns, pilotVersion | the latest |
| `wiki`, `architecture`, `design`, `protos`, `protoHtml` (exist) | unchanged | unchanged | unchanged |

Dropped: `snapshots`, the `claims` list (the page never reads it), `truncated`/`total` (no single document grows with the project).

## Who writes

The engine returns, in `dashboard.writes`, the exact documents (`collection`, `id`, `data`) the session must create, in order. The session relays them without judgment; `--dashboard pushed|failed` and the `owed` ledger stay as they are. Rules of the list, all in code:

- every run command: its event;
- the first command after `.pilot/state.json` or the workflows changed (hash kept in the ledger): a `project` document;
- `pilot.py backfill` (run by `/pilot-dashboard` at deploy): one `events` document per live run and one per open change (`action: "sync"`), so an object that existed before the first event is shown.

No `snapshot` in `push`; the model is the same on every surface.

## Page

- Runs: latest event per run, dropped when `done`. A run with no event for 7 days is **inactive**: listed apart, never counted as in progress, never a decision card. Abandoned runs thus leave the main view with no end event.
- Changes: latest `change` row per id; `gone` removes it. `touched` (requirements touched) is carried by the `change` row of `start`, waits and `end`, and by `backfill`; other events omit it and the page keeps the last known.
- Footer age: newest event.

## Cost to watch

`events` grows by about 10 documents per run; the page already reads the whole collection. Past a few thousand documents, `pilot.py dashboard purge` lists the documents of runs ended more than 30 days ago, with their versions (`db_list`), for the session to delete. Not needed before it is measured.

## Open points

- `touched` on a change a `need` writes: carried by each `advance` that finishes `write`, or only at the gate? Gate only is enough for the board; the wiki tab already updates by entry.
- `project` hash: state.json fields only, or the whole workflow set? Whole set, so a `/pilot-update` is enough.
- A project still on the snapshot keeps working until `/pilot-update`: the page reads a snapshot if there are no `project` documents, and drops that path one version later.

## Steps

1. Engine: `dashboard.writes`, `project` document, `backfill`; tests. Link doc updated.
2. Page: fold events into runs and changes, inactive runs, `project`; remove the snapshot read; `test_dashboard.js` on the demo documents (`demo_snapshot.py` emits events and a `project` document).
3. `pilot-dashboard` skill: deploy runs `backfill`; `pilot-update`: no snapshot step.
4. Remove `pilot.py snapshot` and the snapshot compatibility path.
