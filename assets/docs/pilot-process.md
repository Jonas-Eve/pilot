# PILOT — Process

PILOT runs **workflows**: sequences of steps where a human decides, agents execute and code checks. A workflow is data
(`.pilot/workflows/<id>.json`, `python3 .pilot/pilot.py workflow show <id> [--step N]`) run by its skill as
`.pilot/pilot-link-runner.md` says. This document holds what every workflow shares; a workflow's own contract is `pilot.py contract <workflow>`.

## 1. Objects and where each lives

Everything is a file of the repository or a git branch: no GitHub issue, no label. GitHub is only used for pull requests and their CI.

| Object | Lives in | Its status lives in | It moves by |
|---|---|---|---|
| Wiki entry: vision, user flow `UF`, feature `FEAT`, persona `PERSONA` | `wiki/` | its frontmatter `status` | a workflow's PR (`pilot.py wiki set` writes it) |
| Architecture entry: overview, RFC, ADR, runbook, ticket `TICKET`/`BUG` | `architecture/` | its frontmatter `status` | a workflow's PR (`pilot.py arch set` writes it) |
| Design-system entry | the design system document | its own | the `design-system` workflow |
| Run | the branch `pilot-run/<workflow>/<name>` | its record, one file `.pilot/runs/<workflow>__<name>.json` (never on `main`: ignored, committed with `git add -f` on the run branch only; `pr open` commits its removal on the PR branch) | `pilot.py run` only |
| Claim | the branch `pilot-claim/<workflow>/<target>` | its existence | `pilot.py run start` / `run end` only |
| Cockpit snapshot | the branch `pilot-cockpit`, one file `snapshot.json` (generated, never merged, edited or deleted by hand) | its last commit | the CI `.github/workflows/pilot-cockpit.yml` only |
| Prototype | the dashboard's `protos` documents (one HTML) | the closing record of its run (accepted or rejected) | `pilot.py proto-pack` |
| Recette record | the PR of the accept workflow | the entries it marks `verified` | `pilot.py` reads it |

Nobody needs GitHub's UI: the cockpit only shows runs, claims and entries (§6); every answer and validation is given in a conversation.

## 2. Statuses

One vocabulary, written in the file's frontmatter, never by hand (except `in_progress` and `in_review`, derived from the claim branch and the open PR, never written): `pilot.py wiki set <id> --status …` / `arch set`, in the PR of the workflow that makes the change. The contract of a workflow lists the statuses it consumes and produces (`pilot.py contract`); `pilot.py contract` with no argument checks that they compose.

| Entry | Statuses | Moves |
|---|---|---|
| `FEAT`, `UF`, `RFC` | `specified` → `in_build` → `verified`; `deprecated` | `specified`: validated at the need gate (an entry reaches `main` only after it) · `in_build`: a build PR merges the first ticket of its work · `verified`: the accept PR · `deprecated`: retired, never deleted |
| `PERSONA` | `active`, `deprecated` | the need workflow |
| `ADR` | `accepted` → `superseded` | the plan and technical-frame workflows |
| `TICKET`, `BUG` | `ready` → `in_progress` → `in_review` → `merged`; `blocked`, `failed` | `ready`: written by plan (or by accept for a `BUG`) · `in_progress`: claimed by a build run · `in_review`: derived from the open PR, never written on `main` · `merged`: written in the build PR itself · `blocked`: written by a PR that finds a criterion impossible, a decision contradicted or a conflict inside `allowed_files`; nothing consumes it: the work is replanned as a new ticket by `/pilot-plan` · `failed`: written by a build PR that abandons the ticket; nothing consumes it · a ticket of a verified target is purged by the accept PR |
| Vision, overview, runbook | none | edited, never retired |

A ticket is in no pool while a `depends_on` ticket is not `merged` (`resolve` still starts it: its run waits on the `wait-deps` step until they are merged), or while another run holds a claim on an overlapping `allowed_files` without a shared lock (`pilot.py pool`, `resolve`: the gate is the script's, never an agent's).

## 3. The run

A step has a kind: human start, human gate, optional human, agent, validator, judge, code check, wait, end. The workflow's JSON says which, with typed
inputs and outputs, the agent and its task doc, the check or judge id and where a failure goes. A step carrying `only_if` is skipped by the engine when its condition does not hold.

- **Agents.** The lead (the persona that understands the need) audits, then writes. A validator is another persona that receives the deliverable alone, never the discussion. A judge has no persona: closed yes/no questions, citation required, two passes that must agree. Which code check or judge exists is data: `pilot.py check <id>`, `pilot.py judge <id>`.
- **Code before judgment.** Whatever a check can decide is a check; a judge only asks what code cannot.
- **Loops.** A code, validator or judge loop runs twice at most, then escalates (to the gate, else a question to the human); `ok` after a recorded failing check or judge is refused (`check-failed`) unless overridden. A human loop has no limit.
- **Challenge.** The script opens it only when the auditor's delta is not empty. A loop between the human and the auditor; each turn receives the delta and the messages since the auditor's last turn.
- **Blocking and assumptions.** On an agent step that carries `ask`, a choice no decision or guideline covers, whose options differ in effect or cost, is a question (a card checked by code, `pilot-link-agent-contract.md`, kept as `question.card` on the run record and sent as `card` in the event and the snapshot; a malformed one is refused `bad-question`): the run records it and waits at the step's human-optional `ask` step (`waiting-human`); the human's answer is recorded in the run (`run answer`), the run is `answered`, and the step re-runs with it once a session takes the run (the live session that asked goes on; else `run resume`). Every other choice (and any on a step without `ask`) becomes a recorded assumption with its default, shown at the next gate.
- **The card of a gate or an escalation.** A run waiting at a human gate or after an escalation carries a `card` assembled by code (in `run show`, the event and the snapshot row): what the human decides, with the files the run changed against the default branch (`changes`, from its last saved commit); only its `dossier` comes from an agent, checked by code. A human's decision on a card, from the cockpit's link, is recorded by `pilot.py run reply` (refused `stale-reply` when the run is no longer at the wait the human saw: its `step` and its `wait_id`, which changes at every advance or answer).
- **Work saved.** Every `run advance`, `run note` and `run start` commits the whole working tree plus the run's record on `pilot-run/<workflow>/<name>` (without touching the current branch or index) and pushes it when a remote exists (`checkpoint`: `nothing-to-park`, or `ok`/`pushed`/`commit`; never fails the call). `run park` is the explicit form, `run restore` brings the work back onto the current branch.
- **States and session.** A run is `running`, `waiting-human` (landing on a human step, a question or an escalation: `awaiting` `{kind: gate|input|discussion|question, step, wait_id}`, none for an escalation; the next `advance` leaves it), `answered` (answer recorded, no session has taken the run yet), `waiting` (a `wait` step's coded condition is unmet, with its `reason`) or `done`. `session` records who is on it: `kind` `session|ci|unknown`, `who` (`--who <login>` of `run start|resume`, refused `bad-who` if not a GitHub login, else the environment's or the token's), `id`, `url`, `started`: informational, never a lock, and whether the session still exists is unknown. It comes from an environment adapter in `pilot.py` and decides nothing (`token` only backs `session-race`). `run start` and `resume` write it (`session-race` if another session pushed the run's branch first); a `--resume` from another session asks the human first (`pilot-link-runner.md`); `run answer` records `answered_by` only.
- **Rework.** A workflow that finds a criterion impossible or an entry wrong does not edit it: it ends and a human starts a need run for it.

## 4. Claim, resume, pool

- A run on a target **claims** it by starting: `pilot.py run start <workflow> --target <id>` pushes `pilot-claim/<workflow>/<id>` and the run's branch in one atomic push that refuses if the claim exists (`lost-race`: another run won, stand down). `run end` deletes the claim, and after a successful end (no result or `ok`) returns `next`: the entries the finished workflow makes startable. A run with no target is named by a random id and claims nothing.
- `pilot.py pool <workflow>` lists the targets a workflow may take: not claimed, and eligible from the files (statuses and dependencies); `pool build --of <id>` lists the tickets to launch for an RFC, a feature or a user flow. `pilot.py resolve <workflow> <target>` says `start`, `ask-resume` (claimed: possibly still running, ask the human), `resume-orphaned` (`--resume` of a claimed target) or `stop` with the reason.
- **Wake.** A run parked on a coded wait (`waiting`) is woken when what it waits for is merged: `pr merge` answers `wake` (`pilot.py run wake`: the parked runs whose condition holds on the default branch, with their session and `resume` command).
- **Resume.** `pilot.py run resume <run>` reads the record (the working tree's, else the run branch's tip fetched from origin) and continues at the recorded step, with its loop counters and assumptions. A claimed target resumes only by an explicit `--resume`, because only a human can tell the claim is dead. The resumer takes the run, whatever the recorded session. A run that waits for a human (open question, gate, input, discussion, escalation): the resume keeps `waiting-human` and returns `ask_human` `{kind: question|gate|input|discussion|escalation, step, text?, failures?}` for the human present to answer in the conversation; `run advance` refuses with `question-open` until `run answer`. A finished run neither resumes nor answers. `run resume` returns `restore` and `branch` when work was saved. A `wait` step with a `condition` (`pilot.py workflow check` knows the ids) is evaluated at entry, at `run advance` and at each `run resume`: the run stays `waiting` with its reason until it is met.

## 5. Isolation

Every agent call is its own context. It receives only the typed documents its step lists (and, in a challenge, the thread since its last turn); no agent remembers an earlier step. Claims, statuses, checks and records are script calls, never agent reasoning.

## 6. Events and the cockpit

Every `run` call returns an `event`, which the skill pushes to the project's dashboard (`.pilot/pilot-link-dashboard.md`); best effort, never blocking. A run ends with the push of `pilot-link-dashboard.md` (a snapshot, then the entries that changed); what changes outside a skill shows at the next one.

## 7. Optional modules

`.pilot/state.json` turns a module on (`pilot.py module`): `wiki` (what the product does), `architecture` (how it is built and why), `dashboard`, `design`, `proto`. A module that is off changes nothing; every step that names it is skipped. Every agent reads `wiki` and `architecture` the same way (`.pilot/pilot-link-knowledge.md`). **When the wiki and the code disagree, the wiki is right**, and a divergence is a human's call.
