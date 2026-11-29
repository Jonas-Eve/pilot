# PILOT link — pushing live events to the project's dashboard

Read by the skills that run a workflow (`pilot-need|plan|build|accept|report|express|functional-frame|technical-frame|design-system|proto|persona|user-flow`) and by `pilot-dashboard`.
Best-effort only: GitHub and the run records stay the source of truth; a push that fails or is skipped never blocks or changes a run.

**When.** `.pilot/state.json` has `dashboardUrl`, does not turn the `dashboard` module off (`modules.dashboard` set to `false`), and the dashboard's database tool is available. Else skip everything below, silently. Once.

**What to push** (to the dashboard at `dashboardUrl`):
- Every `event` returned by `.pilot/pilot.py claim|set|flag|unflag`, and by `run start|advance|answer|park|resume|end` (`kind: "run"`), and every entry of the `events`
  list of `event` (several tickets: one `ArtifactData` `batch`): a new document in the `events` collection, id `<epoch milliseconds>-<issue
  number>`, body = the event as returned, unchanged. Always a new document. A `run` event carries the workflow, step, state, `action` (`start`, `advance:<result>`, `answer`, `park`, `resume`, `end`), the open question's text (`question`) while the run waits on one, `awaiting` (what a human step asks: gate, input, discussion, question), `session` (kind, who, url, state, answered_by) and, for a coded wait, `reason`, `branch` once its work is parked and, once the run ended, its result: the cockpit's runs and prototypes read them. A `waiting-human` run is shown, never answered, by the cockpit: with a `question` or an `awaiting` it names what is asked, without either it is an escalation; the human answers in a session.
- At the end of a run, one snapshot (`.pilot/pilot.py snapshot`), pushed as `pilot-dashboard` says.

Never read the dashboard back or retry; mention a failure only in the final report.

**Session liveness (cockpit only).** The page declares the `mcp` capability for the connector `Claude Code Remote`, tool `get_session` alone, and asks it, for the viewer's own unfinished runs, whether the recorded session is alive (PENDING, RUNNING, IDLE), dead (ARCHIVED or not found) or unknown (anything else, including no connector). It is optional: without it every session reads "not checked".
