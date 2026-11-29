# PILOT — Process

PILOT runs **workflows**: sequences of steps where a human decides, agents execute and code checks. A workflow is data
(`.pilot/workflows/<id>.json`, `python3 .pilot/pilot.py workflow show <id> [--step N]`) run by its skill as
`.pilot/pilot-link-runner.md` says. This document holds what every workflow shares; a workflow's own contract is `pilot.py contract <workflow>`.

## 1. Objects and where each lives

| Object | Lives in | Its status lives in | It moves by |
|---|---|---|---|
| Document: wiki entry, guideline, ADR, design-system entry, persona, user flow | a file under `wiki/`, `architecture/` | its frontmatter, stable statuses only (wiki: `proposed`, `specified`, `implemented`, `provisional`; architecture: `proposed`, `accepted`, `superseded`); in-flight ones (`rework`, recetted, in gap) are derived from tickets, runs and records (`pilot.py wiki status`) | the docs PR its workflow ends with, opened and merged by the script |
| Ticket: epic, story, task | a GitHub issue | a `status:` label | `pilot.py` only |
| Run | the ticket it works, else a `run` issue the script creates and closes | one JSON comment (`<!-- pilot:run -->`) | `pilot.py run` only |
| Prototype | the dashboard's `protos` documents (one HTML) | the closing comment of its run (accepted or rejected) | `pilot.py proto-pack` |
| Recette record | the closing comment of a Recette run, never edited | derived marks (`recetted`, `gap`) | `pilot.py` reads it |

Nobody needs GitHub's UI: `pilot.py` is the only reader and writer of tickets and runs, and the cockpit only shows them (§6): every answer and validation is given in a conversation.

## 2. Labels

- `run:<workflow>` marks a run issue. `level:epic|story|task`, set at creation, never recomputed; a story's tasks and an epic's stories are native GitHub sub-issues. Depth stops at three levels.
- `type:feature|tech`: who validates and reviews, and who runs the Recette (human F for feature, human T for tech). A task defaults to its story's.
- `status:`, one at a time, derived by script from the children, the entries and the merge — never set by hand except the two human closings (`pilot.py ticket close-forming`):

| Level | Statuses, in order |
|---|---|
| epic | `forming` → `to-plan` → `planning` → `planned` → `done` (or `wont-do`) |
| story | `forming` → `to-plan` → `planning` → `ready` (unsplit) or `planned` (split) → `building` → `reviewing` → `merged` → `done` (or `wont-do`) |
| task | `ready` → `building` → `reviewing` → `merged` → `done` |

  `forming`: still takes entries until a human closes it. `merged`: the PR is merged (`pilot.py pr merge`; `reconcile` for one merged by hand) and the ticket, still open, awaits the Recette (a split story is `merged` when all its tasks are). `done`: the Recette passed; the script closes the ticket. `wont-do`: a human dropped an epic or story from `forming` or `to-plan`; a task has none.
- Flags, beside the status: `needs-human` (a GitHub-side signal the engine sets while a run waits at a question, a gate or an escalation, removed when it moves on; the run record is the truth, only `labels migrate` reads it), `on-hold` (paused for something larger), `can-resume` (a human's signal that an interrupted run is safe to continue), `express`, `auto-merge` (set by plan: the build skips its final human gate; `gate.build` of `state.json`, `always` by default, `features` or `never`, decides too: `pilot.py check build.gate-required`), `fix` (a correction ticket: from a Recette, or a migrated v5 bug), `gap` (depends on a ticket whose Recette is in gap). `legacy`: not auto-migrated; in no workflow, pool or cockpit; handled by hand until a human removes it.
- `priority:P0|P1|P2` orders the pool; never on an epic.
- A ticket carrying `on-hold`, or with an open "Depends on #N" (one per line; `merged` counts as met), is in no pool; the gate is `pilot.py`'s, never an agent's.

## 3. The run

A step has a kind: human start, human gate, optional human, agent, validator, judge, code check, wait, end. The workflow's JSON says which, with typed
inputs and outputs, the agent and its task doc, the check or judge id and where a failure goes.

- **Agents.** The lead (the persona that understands the need) audits, then writes. A validator is another persona that receives the deliverable alone, never the discussion. A judge has no persona: closed yes/no questions, citation required, two passes that must agree. Which code check or judge exists is data: `pilot.py check <id>`, `pilot.py judge <id>`.
- **Code before judgment.** Whatever a check can decide is a check; a judge only asks what code cannot.
- **Loops.** A loop through code, a validator or a judge runs twice at most, then escalates (a gate opens with the failures; without a gate, a question goes to the human concerned). A loop through a human has no limit.
- **Challenge.** The script opens it only when the auditor's delta is not empty. A loop between the human and the auditor; each turn receives the delta and the messages since the auditor's last turn.
- **Blocking and assumptions.** On an agent step that carries `ask`, a choice no decision or guideline covers, whose options differ in effect or cost, is a question: the run records it and waits at the step's human-optional `ask` step (`waiting-human`); the human's answer is recorded in the run (`run answer`), the run is `answered`, and the step re-runs with it once a session takes the run (the live session that asked goes on; else `run resume`). `needs-human` only signals it. Every other choice (and any on a step without `ask`) becomes a recorded assumption with its default, shown at the next gate.
- **Work saved.** Every `run advance` and `run note` commits the working tree on `pilot-run/<n>` and pushes it when a remote exists (`checkpoint`: `nothing-to-park`, or `ok`/`pushed`/`commit`; never fails the call). `run park` is the explicit form, `run restore` brings the work back.
- **States and session.** A run is `running`, `waiting-human` (landing on a human step, a question or an escalation: `awaiting` `{kind: gate|input|discussion|question, step}`, none for an escalation; the next `advance` leaves it), `answered` (answer recorded, no session has taken the run yet), `waiting` (a `wait` step's coded condition is unmet, with its `reason`) or `done`. `session` records who is on it: `kind` `session|ci|unknown`, `who` (GitHub login), `id`, `url`, `started`: informational, never a lock, and whether the session still exists is unknown. It comes from an environment adapter in `pilot.py` and decides nothing (`token` only backs `session-race`). The environment names the session; `run start` and `resume` write it (and read it back: `session-race` if another session wrote after); a `--resume` from another session asks the human first (`pilot-link-runner.md`); `run answer` records `answered_by` only.
- **Rework.** A workflow that finds a criterion impossible or an entry wrong does not edit it: it opens a need run carrying the question card; the entry is `rework` while that run is open.
- **Provisional.** An express writes provisional documents; `pilot.py` creates the catch-up item.
- **Hierarchy.** The need workflow groups entries into stories and stories into an epic; the plan workflow splits a story into tasks only when the code checks say it does not fit. Documents and tickets are never copied into each other; a story points to its entries.

## 4. Claim, resume, pool

- A workflow that works a ticket **claims** it first: `pilot.py claim <workflow> <issue> --mode …` sets the assignee and the in-progress status in one write, then re-reads; a different assignee afterwards means another run won, so stand down.
- `pilot.py pool <workflow>` lists claimable tickets: fresh (the workflow's pre-claim status, unassigned) and resumable (in-progress with `can-resume`); highest priority, then blocks, then oldest.
- **Resume.** `pilot.py run resume <issue>` reads the run comment and continues at the recorded step, with its loop counters and assumptions. An orphaned claim (assigned, in progress) resumes only by an explicit `--resume` or `can-resume`, because only a human can tell it is dead. The resumer takes the run, whatever the recorded session. A run that waits for a human (open question, gate, input, discussion, escalation): the resume keeps `waiting-human` and returns `ask_human` `{kind: question|gate|input|discussion|escalation, step, text?, failures?}` for the human present to answer in the conversation; `run advance` refuses with `question-open` until `run answer`. A finished run neither resumes nor answers. `run resume` returns `restore` and `branch` when work was parked. A `wait` step with a `condition` (`pilot.py workflow check` knows the ids) is evaluated at entry, at `run advance` and at each `run resume`: the run stays `waiting` with its reason until it is met. A workflow with no ticket creates its `run` issue.

## 5. Isolation

Every agent call is its own context. It receives only the typed documents its step lists (and, in a challenge, the thread since its last turn); no agent remembers an earlier step. Claim, labels, statuses, checks and records are script calls, never agent reasoning.

## 6. Events and the cockpit

Every `pilot.py` write returns an `event`, step transitions of a run included, which the skill pushes to the project's dashboard (`.pilot/pilot-link-dashboard.md`); best effort, never blocking. A run ends with a snapshot; what changes outside a skill shows at the next one.

## 7. Optional modules

`.pilot/state.json` turns a module on (`pilot.py module`): `wiki` (what the product does), `architecture` (how it is built and why), `dashboard`, `design`, `proto`. A module that is off changes nothing; every step that names it is skipped. Every agent reads `wiki` and `architecture` the same way (`.pilot/pilot-link-knowledge.md`). **When the wiki and the code disagree, the wiki is right**, and a divergence is a human's call.
