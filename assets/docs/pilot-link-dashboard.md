# PILOT link — pushing live events to the project's dashboard

Read by the skills that run a workflow (`pilot-need|plan|build|accept|technical-frame|design-system|proto`) and by `pilot-dashboard`.
Best-effort only: the repository (its files and its `pilot-run/`, `pilot-claim/` branches) stays the source of truth; a push that fails or is skipped never blocks or changes a run.

**When.** `.pilot/state.json` has `dashboardUrl`, does not turn the `dashboard` module off (`modules.dashboard` set to `false`), and the dashboard's database tool is available. Else skip everything below, silently. Once.

**What to push** (to the dashboard at `dashboardUrl`):
- Every `event` returned by `.pilot/pilot.py run start|advance|answer|park|resume|end` (`kind: "run"`): a new document in the `events` collection, id `<epoch milliseconds>-<workflow>__<name>` (the run `<workflow>/<name>`), body = the event as returned, unchanged. Always a new document. A `run` event carries the workflow, its `target` (the entries the run works on), step, state, `action` (`start`, `advance:<result>`, `answer`, `park`, `resume`, `end`), the open question's text (`question`) and its checked card (`card`: `kind`, `point`, then `options` and `recommendation` (yes-no, choice) or `body` (open, with `fallback` when it was not a valid card); the snapshot's run row carries it too) while the run waits on one, `awaiting` (what a human step asks: gate, input, discussion, question), `session` (kind, who, url, started, answered_by) and, for a coded wait, `reason`, `branch` once its work is parked and, once the run ended, its result: the cockpit's runs and prototypes read them. A `waiting-human` run is shown, never answered, by the cockpit: with a `question` or an `awaiting` it names what is asked, without either it is an escalation; the human answers in a session.
  - A run waiting at a gate or after an escalation also carries a `card` assembled by code (the snapshot's run row too). Gate: `kind: "gate"`, `step`, `title`, `choices` (`result` `ok` or `reject:<label>`, `label`, `to`, `note`: whether a remark is required), `needs`, `assumptions`, `escalated` (`from`, `failures`, `problems`: a failure the gate inherits), `overrides` (a count), `pr` (its number) and `dossier` (the six sections, or `unchecked` text when it was not a valid dossier). Escalation: `kind: "escalation"`, `from`, `failures`, `problems`.
- At the end of a run, one snapshot (`.pilot/pilot.py snapshot`) and the sync of the wiki and architecture entries that changed (`.pilot/pilot.py sync`), pushed as `pilot-dashboard` says (step 4).

The dashboard's database also holds the `meta` collection (read `view`, write `interact`): `meta/dashboard` and `meta/sync` (the hashes of the entries last sent) are `pilot-dashboard`'s own bookkeeping, written by its step 4 only, never pushed here.

Never read the dashboard back or retry; mention a failure only in the final report.
