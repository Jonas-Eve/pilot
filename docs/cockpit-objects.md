# Cockpit: one document per object, no snapshot

Human-only design note (no agent reads it). Status: implemented in 14.0.0-beta.44.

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
| `events` | a change's content changed, or a run other than a ticket's starts on it; `backfill` | `change-detail`: intent, requirements, decisions (at most 30 kB) | the latest per change → the change's page |
| `project` (new) | change of the project's configuration | modules, language, gate, workflows, workflowSteps, workflowPatterns, pilotVersion | the latest |
| `wiki`, `architecture`, `design`, `protos`, `protoHtml` (exist) | unchanged | unchanged | unchanged |

Dropped: `snapshots`, the `claims` list (the page never reads it), `truncated`/`total` (no single document grows with the project).

## Who writes

The engine returns, in `dashboard.writes`, the exact documents (`path`, and `from: "event"` or `file`) the session must create, in order. The session relays them without judgment; `--dashboard pushed|failed` and the `owed` ledger stay as they are. Rules of the list, all in code:

- every run command: its event;
- the first command after `.pilot/state.json` or the workflows changed (hash kept in the ledger): a `project` document;
- the change of the event: its `change-detail`, when its content changed or a run other than a ticket's starts;
- `pilot.py backfill --out-dir DIR` (run by `/pilot-dashboard` at deploy): the `project` document, one `events` document per live run and, per open change, its row (`action: "sync"`) and its `change-detail`, as batches of `{ops}`, so an object that existed before the first event is shown.

No `snapshot` in `push`; the model is the same on every surface.

## Page

- Runs: latest event per run, dropped when `done`. A run with no event for 7 days is **inactive**: listed apart, never counted as in progress, never a decision card. Abandoned runs thus leave the main view with no end event.
- Changes: latest `change` row per id; `gone` removes it. `touched` (requirements touched) is carried by the `change` row of `start`, waits and `end`, and by `backfill`; other events omit it and the page keeps the last known.
- Footer age: newest event.

## Cost to watch

`events` grows by about 10 documents per run, plus the `change-detail` of its change (up to 30 kB). The page reads the latest `EVENT_WINDOW` (1000) and shows a banner when the window is full. Each deploy or `--refresh` runs `backfill` (it restates every live run and open change, a run keeping its own last activity in `lastAt`), then prunes the `events` documents whose id's epoch is below the backfill's `stamp` (but the newest `change-detail` of each change of a live run, which `backfill` does not restate and lists in `keep`) and every `project` document but the newest. An object that is no longer live (a change merged outside PILOT, deleted by hand) thus leaves at the next deploy.

## Decisions

- `touched` is carried by the `change` row of a start, a wait and an end, and by `backfill`; the page keeps the last one seen for a row without it.
- A `change-detail` write that was never reported is re-emitted only when the content changes or a run other than a ticket's starts on the change.
- The `project` hash covers the whole configuration (modules, language, gate, workflows and their steps): a `/pilot-update` changes it.
- The snapshot is removed outright: no compatibility path. A project republishes its page with `/pilot-dashboard` after `/pilot-update`.
- Claims (beta.46): with a cockpit, a claim is the document `claims/<workflow>__<target>`, which the database creates only where none exists (measured: a second `set` without `ifVersion` is refused with 409), so it is the lock and no branch holds it. The engine cannot reach the database: the session loads the claims into a mirror (`.git/pilot-claims.json`, `pilot.py claims load`), writes the `claim` that `run start` returns first and the `claim_release` that `run end` returns; a run that lost the race releases nothing. A claim document is never rewritten (version 1), so its delete is deterministic. A run's own state stays on its branch (`pilot-run/...`, the work it parks); a project with no cockpit keeps `pilot-claim/...` branches. No lease: a claim whose run is dead is freed by `run end` or `claims release`.

- A run's own last activity travels as `lastAt` in its `sync` event, whose `at` is the backfill's time (so it sorts with the newest events); inactivity, age and order read `lastAt` first.
- A `project` write that was never reported is not re-emitted until the configuration changes; a page published before the update refuses it (run `/pilot-dashboard`).

## Steps (all in beta.44)

1. Engine: `dashboard.writes`, `project` document, `backfill`; tests. Link doc updated.
2. Page: events folded into runs and changes, inactive runs, `project`; the snapshot read removed; `test_dashboard.js` on the demo documents.
3. `pilot-dashboard` skill: deploy runs `backfill`; prune by the backfill's time.
4. `pilot.py snapshot` removed.
