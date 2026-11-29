# PILOT link — pushing live events to the project's dashboard

Read by the skills that run a workflow (`pilot-need|plan|build|accept|report|express|functional-frame|technical-frame|design-system|proto|persona|user-flow`) and by `pilot-dashboard`.
Best-effort only: GitHub and the run records stay the source of truth; a push that fails or is skipped never blocks or changes a run.

**When.** `.pilot/state.json` has `dashboardUrl`, does not turn the `dashboard` module off (`modules.dashboard` set to `false`), and the dashboard's database tool is available. Else skip everything below, silently. Once.

**What to push** (to the dashboard at `dashboardUrl`):
- Every `event` returned by `.pilot/pilot.py claim|set`, and by `run start|advance|answer|park|resume|end` (`kind: "run"`), and every entry of the `events`
  list of `event` (several tickets: one `ArtifactData` `batch`): a new document in the `events` collection, id `<epoch milliseconds>-<issue
  number>`, body = the event as returned, unchanged. Always a new document. A `run` event carries the workflow, step, state, `action` (`start`, `advance:<result>`, `answer`, `park`, `resume`, `end`), the open question's text (`question`) while the run waits on one, `awaiting` (what a human step asks: gate, input, discussion, question), `session` (kind, who, url, started, answered_by) and, for a coded wait, `reason`, `branch` once its work is parked and, once the run ended, its result: the cockpit's runs and prototypes read them. The snapshot also carries the `runs` in progress (read from their run comments, without the session `token`), so a refresh that prunes older events never hides one: a newer event overrides its row, a `done` one removes it. A `waiting-human` run is shown, never answered, by the cockpit: with a `question` or an `awaiting` it names what is asked, without either it is an escalation; the human answers in a session. On GitHub the `needs-human` label is only a signal the engine sets while a run waits at a question, a gate or an escalation, and removes when it moves on.
- At the end of a run, one snapshot (`.pilot/pilot.py snapshot`), pushed as `pilot-dashboard` says.

The dashboard's database also holds the `meta` collection (read `view`, write `interact`): `meta/dashboard` is `pilot-dashboard`'s own bookkeeping, never pushed here.

Never read the dashboard back or retry; mention a failure only in the final report.
