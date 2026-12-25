# PILOT — Process

PILOT runs **workflows**: sequences of steps where a human decides, agents execute and code checks. A workflow is data
(`.pilot/workflows/<id>.json`, `python3 .pilot/pilot.py workflow show <id> [--step N]`) run by its skill as
`.pilot/pilot-link-runner.md` says. This document holds what every workflow shares; a workflow's own contract is `pilot.py contract <workflow>`.

## 1. Objects and where each lives

Everything is a file of the repository or a git branch: no GitHub issue, no label. GitHub is only used for pull requests and their CI.

| Object | Lives in | Its state lives in | It moves by |
|---|---|---|---|
| Wiki: what the product does (vision, personas, one file per capability: requirements and their scenarios) | `wiki/` | the files themselves; `wiki/verified.json` says which requirement was verified | the PR of a change (`pilot.py change merge` applies its delta); `accept` alone writes `verified.json` |
| Architecture: how it is built (overview, guidelines, components and runbooks, design system) | `architecture/` | the files themselves | `tech`, `proto` (the design system) |
| Change: one unit of work (the delta of the wiki, the plan, its tickets) | `changes/<CHG-nnn>/` (`change.md`, `specs/<capability>.md`, `plan.md`, `VISION.md`), deleted by the PR that merges the delta | `change.md` `status`: `draft`, then `approved`; the rest is derived from git (below) | `need` writes it; `tech` writes `plan.md`; `build` adds the tickets and merges the delta |
| Ticket | a section of `plan.md`, referenced `CHG-nnn/TCK-nn` | git: the branch `ticket/<CHG-nnn>/<TCK-nn>` merged into `change/<CHG-nnn>` | the `ticket` workflow, driven by `build` |
| Run | the branch `pilot-run/<workflow>/<name>` | its record, one file `.pilot/runs/<workflow>__<name>.json` (never on `main`: ignored, committed with `git add -f` on the run branch only; `pr open` commits its removal on the PR branch) | `pilot.py run` only |
| Claim | with a cockpit, the document `claims/<workflow>__<target>` of its database; else the branch `pilot-claim/<workflow>/<target>` | its existence | `pilot.py run start` / `run end` only |
| Prototype | the dashboard's `protos` documents (one HTML) | the closing record of its run (accepted or rejected) | `pilot.py proto-pack` |
| Recette record | the PR of the accept workflow | `wiki/verified.json` | `pilot.py` reads it |

Nobody needs GitHub's UI: the cockpit only shows runs, claims and changes (§6); every answer and validation is given in a conversation.

## 2. Statuses

A change has one id series `CHG-nnn`. Only `change.md` stores a state (`draft`, then `approved` at the need gate, or by `tech` for a technical request); what a change waits for and what a requirement is are computed from files and git, never written by hand. The contract of a workflow lists the statuses it consumes and produces (`pilot.py contract`); `pilot.py contract` with no argument checks that they compose.

| Change status | Means | Reached by |
|---|---|---|
| `to_design` | validated, `changes/<ID>/` is on `main`, the technical design remains | `need` (its docs PR merges) |
| `ready` | ready to build: `plan.md` holds the technical decisions (with their gate), written for the current requirements | `tech`, `accept` (a fix change, with its tickets) |
| `in_build` | `build` holds the claim; tickets are running | `build` (claim) |
| `built` | the code and the delta are on `main` | `build` (PR merged) |
| `failed` | the work was abandoned | `build` |

A requirement is `planned` (in the delta of an open change), `implemented` (in the wiki) or `verified` (every scenario passed a recette, `accept`): the wiki never holds planned text.

A requirement is **verified** when `wiki/verified.json` holds an entry for the fingerprint of its current block: a later MODIFIED invalidates it. A ticket is **done** when its branch is merged into `change/<ID>` on `origin`, **running** while its claim exists (the document `claims/ticket__<ID>__<TCK>` with a cockpit, else the branch `pilot-claim/ticket/<ID>/<TCK>`). A ticket waits while a `depends_on` ticket is not done (`resolve` still starts it: its run waits on the `wait-deps` step), or is refused (`claim-overlap`) while another running ticket holds overlapping `allowed_paths` without a dependency or a shared lock (`pilot.py pool`, `resolve`: the gate is the script's, never an agent's).

**Gates.** Four human gates (need, design, ticket, final) and the accept gate follow the mode `gate` of the project (`pilot.py config`), overridable per run: `always` (default), `smart` (a gate opens only when something asks for a human: an assumption, a rework, a challenge, a modification or removal, more requirements than `smart.requirements`, a technical change or requirements amended by the design, a rule to implement, a path of `critical_paths`), `never`. A gate that opens records why (`data.gate_why`) and its card says it, one sentence per reason. Its card also carries the document to validate verbatim (`documents`: the change and its deltas, the plan, the latter with `touches`: each ticket's `allowed_paths` by app), read from the files by code. The split into tickets has no gate. The ticket gate concerns a sensitive ticket only (`gate: human` or a `critical_paths` path). Questions, escalations, blocks and `proto`'s design-system `gap` gate are never ruled by the mode.

**The design.** `tech` is required before `build`: it writes `## Technical Decisions` of the plan (never tickets; guidelines, components and runbooks only for what binds beyond the change, merged at design time) and may lightly amend the delta; `build` only adds tickets, the decisions unchanged (`decisions-changed`). `tech` records on the plan the fingerprint of the change's requirements; `build` refuses a change with no plan (`plan-missing`) or whose requirements moved since (`plan-stale`); a plan with no fingerprint is accepted.

## 3. The run

A step has a kind: human start, human gate, optional human, agent, validator, judge, code check, wait, end. The workflow's JSON says which, with typed
inputs and outputs, the agent and its task doc, the check or judge id and where a failure goes. A step carrying `only_if` is skipped by the engine when its condition does not hold.

- **Agents.** The lead (the persona that understands the need) audits, then writes. A validator is another persona that receives the deliverable alone, never the discussion. A judge has no persona: closed yes/no questions, citation required, two passes that must agree. Which code check or judge exists is data: `pilot.py check <id>`, `pilot.py judge <id>`.
- **Code before judgment.** Whatever a check can decide is a check; a judge only asks what code cannot.
- **Loops.** A code, validator or judge loop runs twice at most, then escalates (to the next gate when it opens, else the run waits for the human); `ok` after a recorded failing check or judge is refused (`check-failed`) unless overridden. A human loop has no limit. A rule that lists `codes` (a build's suite and CI) a failure whose code is none of them escalates at once: no ticket can fix it.
- **Conversation.** The human brings the choice and the ideas; the existing and proposals are given on request. The challenge opens when the audit asks: one question per turn (`run note` refuses `bad-turn`), the other points re-evaluated after each answer. A card states the problem only. Choices not asked are assumptions, recalled by `run end`.
- **Blocking and assumptions.** On an agent step that carries `ask`, a choice no decision, guideline or component covers, whose options differ in effect or cost, is a question (a card checked by code, `pilot-link-agent-contract.md`, kept as `question.card` on the run record and sent as `card` in the event; a malformed one is refused `bad-question`): the run records it and waits at the step's human-optional `ask` step (`waiting-human`); the human's answer is recorded in the run (`run answer`), the run is `answered`, and the step re-runs with it once a session takes the run (the live session that asked goes on; else `run resume`). Every other choice (and any on a step without `ask`) becomes a recorded assumption with its default, shown at the next gate.
- **The card of a gate or an escalation.** A run waiting at a human gate or after an escalation carries a `card` assembled by code (in `run show` and the event): what the human decides, with the files the run changed against the default branch (`changes`, from its last saved commit); of what an agent wrote it holds only the `dossier` (checked by code), the assumptions, the technical adjustments and, at `proto`'s `gap` gate, the elements asked about. A human's decision on a card, from the cockpit's link, is recorded by `pilot.py run reply` (refused `stale-reply` when the run is no longer at the wait the human saw: its `step` and its `wait_id`, which changes at every advance or answer).
- **Work saved.** Every `run advance`, `run note` and `run start` commits the whole working tree plus the run's record on `pilot-run/<workflow>/<name>` (without touching the current branch or index) and pushes it when a remote exists (`checkpoint`: `nothing-to-park`, or `ok`/`pushed`/`commit`; never fails the call). `run park` is the explicit form, `run restore` brings the work back onto the current branch.
- **States and session.** A run is `running`, `waiting-human` (landing on a human step, a question or an escalation: `awaiting` `{kind: gate|input|discussion|question, step, wait_id}`, none for an escalation; the next `advance` leaves it), `answered` (answer recorded, no session has taken the run yet), `waiting` (a `wait` step's coded condition is unmet, with its `reason`) or `done`. `session` records who is on it: `kind` `session|ci|unknown`, `who` (`--who <login>` of `run start|resume`, refused `bad-who` if not a GitHub login, else the environment's or the token's), `id`, `url`, `started`: informational, never a lock, and whether the session still exists is unknown. It comes from an environment adapter in `pilot.py` and decides nothing (`token` only backs `session-race`). `run start` and `resume` write it (`session-race` if another session pushed the run's branch first); a `--resume` from another session asks the human first (`pilot-link-runner.md`); `run answer` records `answered_by` only.
- **Technical adjustment.** A build may adjust its design lightly (`pilot.py plan adjust`: the plan's `## Adjustments`, over the decisions, never editing them; one naming a decision is dropped when a redesign moves it), on `change/<ID>` and in the ticket trees, recalled by `run end` and `run show`. With no impact it is not asked (`--minor`, also an assumption); else it follows the human's recorded answer. A design to rethink goes to a `tech` run the build waits for, whose decisions reach the plan and the trees at the resume.
- **Rework.** A workflow that finds a scenario impossible or a requirement wrong does not edit it: it ends, or parks (`run needs`), for a need run. `tech` alone may amend a delta lightly, shown at its gate.

## 4. Claim, resume, pool

- A run on a target **claims** it by starting: `pilot.py run start <workflow> --target <id>` returns the `claim` document the session creates first in the cockpit's database, which refuses it when it exists (`pilot.py run end <run> --result lost-race`: another run won, stand down: `pilot-link-dashboard.md`); a project without a cockpit pushes `pilot-claim/<workflow>/<id>` with the run's branch in one atomic push that refuses if the claim exists (`lost-race`). `run end` releases the claim (`claim_release`: the delete the session writes; else `release_failed` when origin refuses the branch's deletion) and `pr merge` the branches of the merged change (`pruned`, `prune_failed`); `pilot.py run prune [--apply]` lists or deletes what remains. A run that wins its claim starts on the current tree, whatever an earlier run left on its branch. After a successful end (no result or `ok`), `run end` returns `next`: the entries the finished workflow makes startable. A run with no target is named by a random id and claims nothing.
- `pilot.py pool <workflow>` lists the targets a workflow may take: not claimed, and eligible from the files and git; `pool build --of <CHG-nnn>` lists the tickets to launch (`launch`, `waiting`, `running`, `skipped`). `pilot.py resolve <workflow> <target>` says `start`, `ask-resume` (claimed: possibly still running, ask the human), `resume-orphaned` (`--resume` of a claimed target) or `stop` with the reason.
- **Needs.** A run may park on a child run of another workflow (`pilot.py run needs`: `waits_on` on the parent, `parent` on the child, condition `child-ended`); `run wake` and `run resume` evaluate it like any coded wait. What the child merged reaches the parent by code: `change/<ID>` and the ticket trees for a build's (`design_synced`), else the parent's own tree when its saved work is brought back (`refreshed`).
- **One session, several runs.** PILOT never messages or archives a session: a workflow that needs or follows another invokes its skill, a new session is opened only on the human's yes (*Next workflow*, `pilot-link-runner.md`); each keeps its own run, claim and cockpit row. `build` drives one run of the internal workflow `ticket` per ticket, each in its own git worktree (`pilot.py tree add`, beside the repository in `<root>.trees/`); a ticket run is written only from the tree that holds its branch (`wrong-tree`). The claim mirror is shared by every tree.
- **Wake.** A run parked on a coded wait (`waiting`) is woken when what it waits for is merged: `pr merge` answers `wake` (`pilot.py run wake`: the parked runs whose condition holds on the default branch, with their `resume` command).
- **Resume.** `pilot.py run resume <run>` reads the record (the working tree's, else the run branch's tip fetched from origin) and continues at the recorded step, with its loop counters and assumptions. A claimed target resumes only by an explicit `--resume`, because only a human can tell the claim is dead. The resumer takes the run, whatever the recorded session. A run that waits for a human (open question, gate, input, discussion, escalation): the resume keeps `waiting-human` and returns `ask_human` `{kind: question|gate|input|discussion|escalation, step, text?, failures?}` for the human present to answer in the conversation; `run advance` refuses with `question-open` until `run answer`. A finished run neither resumes nor answers. `run resume` returns `restore` and `branch` when work was saved. A `wait` step with a `condition` (`pilot.py workflow check` knows the ids) is evaluated at entry, at `run advance` and at each `run resume`: the run stays `waiting` with its reason until it is met.

## 5. Isolation

Every agent call is its own context. It receives only the typed documents its step lists (and, in a challenge, the thread since its last turn); no agent remembers an earlier step. Claims, statuses, checks and records are script calls, never agent reasoning.

## 6. Events and the cockpit

The cockpit shows one row per build with its tickets folded under it.

Every `run` call returns an `event`, which the skill pushes to the project's dashboard (`.pilot/pilot-link-dashboard.md`); best effort, never blocking; the `dashboard` field of a run command says what to push, and `--dashboard pushed|failed` on the next run command acknowledges how it went. A run ends with the push of `pilot-link-dashboard.md` (its event, then the entries that changed); what changes outside a skill shows at the next one.

## 7. Optional modules

`.pilot/state.json` turns a module on (`pilot.py module`): `wiki` (what the product does), `architecture` (how it is built and why), `dashboard`, `design`, `proto`. A module that is off changes nothing; every step that names it is skipped. Every agent reads `wiki` and `architecture` the same way (`.pilot/pilot-link-knowledge.md`). **When the wiki and the code disagree, the wiki is right**, and a divergence is a human's call.
