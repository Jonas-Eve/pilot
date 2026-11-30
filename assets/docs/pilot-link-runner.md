# PILOT link — running a workflow

Read by the skill of every workflow, named as the workflow's id (`pilot-need`, `pilot-plan`, `pilot-build`, `pilot-accept`, `pilot-report`, `pilot-express`, `pilot-functional-frame`,
`pilot-technical-frame`, `pilot-design-system`, `pilot-proto`, `pilot-persona`, `pilot-user-flow`). A skill names its workflow; this file says how any workflow runs. Never read the whole
JSON: `pilot.py` serves one step at a time.

## Start (once per run)

1. `python3 .pilot/pilot.py doctor` once per session; stop on a failure and say which; relay its `notes` (they pass but want a human's eye).
2. A workflow that works a ticket takes the number given, else `pilot.py pool <workflow>` and its `pick`; `pilot.py resolve <workflow> <issue>` says what to do with it:
   `claim-fresh` or `resume-cleared` (`pilot.py claim <workflow> <issue> --mode …` before any work; `resume-cleared` then goes on with `run resume`), `descend`,
   `ask-resume` (in progress and assigned, so possibly still running: report it and ask the human to re-run with `--resume <issue>` or to add `can-resume`),
   or a `stop` reason (report it; a run waiting on a question, gate or escalation is reached through `ask-resume` and `--resume <issue>`, which shows it).
   An argument `--resume <issue>` first compares the run's recorded session with this session's own: when the `session.id` of `pilot.py run show <issue>` differs from the `id` that `pilot.py run session` prints, tell the human who started it (`session.who`) and ask whether to continue; go on only on a yes. Then it means `resolve <workflow> <issue> --resume` (`resume-orphaned`), then `claim <workflow> <issue> --mode resume-orphaned`, then `run resume <issue>`; for a workflow that works no ticket, `--resume <run issue>` is `run resume <issue>` alone.
3. `pilot.py run start <workflow> [--issue N] [--data '{"executant":"ai"}']` — or `pilot.py run resume <issue>` for a run that stopped. Both return the step to run and record the session themselves: pass nothing. A resume of parked work returns `restore`: run it (`pilot.py run restore <run>`) before the step and before any `run park` (a park refuses with `restore-first` while the tree lacks the parked work).
4. **`run resume` returned `ask_human`** (`kind` `question|gate|input|discussion|escalation`, `step`, `text`, `failures`): the run waits for the human present, who answers here, in this conversation. SHOW it verbatim: the question's `text`; for a gate, the documents of `in` after `pilot.py run restore <run>` and the recorded assumptions; for an escalation, `failures` (`from`, `failures`: the retries spent in `loops` plus the failure that escalated, and the last `problems`); an `input` or `discussion` (a human start, a challenge) is just the conversation. Then record the human's answer: `pilot.py run answer <run> --text …` for a question, `pilot.py run advance <run> --result …` after a gate, an input or a discussion; after an escalation, redo the step the human decided on, then `run advance` with its result. Never answer in the human's place.

## The loop

For the step returned: `pilot.py workflow show <workflow> --step <id>` if you need it again. Run it by its `kind`, then `pilot.py run advance <run> --result …` (`--result fail` takes one `--problem "code: message"` per problem of the failing check, judge or validator, omitted after a `check`/`judge --run` that failed: the recorded codes are used; the escalation shows them), which returns the next
step (or `waiting-human` with its `waiting` reason, or `done`). An escalation (`waiting.kind` `escalation`: a check, judge or validator out of loops, no question) is a wait. `needs-human` mirrors a waiting run (`pilot-process.md` §2); a later `pilot.py run resume <run>` shows the wait. Landing on a human step is a wait (`waiting.kind` `gate|input|discussion`): the human's result is the next advance. The engine saves the work (`checkpoint`) at every advance; `pilot.py run park <run>` only to save by hand when no advance follows. Push every `event` a `pilot.py` call returns to the cockpit (`.pilot/pilot-link-dashboard.md`).

| kind | what you do | result to advance with |
|---|---|---|
| `human-start` | ask the human for the step's `in` (or take it from the call), write what `out` says | `ok` |
| `agent` | one `Agent` call per persona of `agents`, in order: persona `pilot-<persona>`, the task doc `.pilot/pilot-task-<task>.md`, `.pilot/pilot-link-agent-contract.md`, the documents of `in`, the step's `answers` when it has some, and the step's `may_ask: true` when it has it (the step carries `ask`) — nothing else | `ok`, or `blocked` with `--question TEXT` (only a step that carries `ask`) |
| `validator` | as an agent, given the deliverable alone (never the discussion or the producer's reasoning) | `ok` if it lists no defect, else `fail` |
| `judge` | two `Agent` calls without a persona: `.pilot/pilot-task-judge.md`, the contract, the step's `questions` and the documents; then `pilot.py judge <judge> --input FILE --run <run>` | `ok` if `passed`, else `fail` |
| `check` | `pilot.py check <check> --arg key=value … --run <run>` (`--run` records the outcome: `ok` after a failure is refused, `check-failed`; the arguments are in the check's docstring, `pilot_checks.py`); a step flagged `action` is a script: run what its `out` says with `pilot.py` (claim, ticket, `pr open --run <run>`, `pr merge`, labels); one whose `check` is a `*.pr-ci` runs by `check` once `pr open` has passed, never `pr ci`: the check waits for the CI itself (`*.pr-ci` and `pr merge` can last up to 10 minutes: run them with a timeout of at least 600000 ms, or a shorter `--arg wait=<s>` and run again on `ci-timeout`) | `ok` if `ok`, else `fail` (a `pr-ci` check's `ci-timeout` is not the change's fault: run it again, with a longer `wait` if needed, and advance on the new result; `--result fail` only for `ci-red`; two timeouts in a row: ask the human) |
| any step with `only_if` or `jump_only` | the engine decides whether it is served (skipped when `only_if` does not hold; a `jump_only` step is reached only through a `reject`); once served, run it by its kind; `skip` is refused (`skip-not-allowed`) on any kind but `human-optional` | as its kind |
| `human-optional` | `delta-not-empty` (the audit's delta is not empty): open it, else `skip`; `delta-not-empty-or-overcost` (plan): the same, and also open it when the audit names an extra cost or an impossible criterion. `blocked`: never yours to open or skip, `run advance` skips it and `blocked` opens it: show the human the QUESTION card (`run show`), then `pilot.py run answer <run> --text …` | `ok` (continue), `loop` (the human revised: back to `loop_to`) or `skip` |
| `human-gate` | show the documents of `in`, the recorded assumptions and `overrides` (`pilot.py run show`) and the checks and judges' reports; the human validates or sends back | `ok` or `reject:<label>` among the step's `on_reject`, with the human's remark as `--note`: the step it returns to receives it |
| `wait` | the engine evaluates its `condition`: `run advance` and `run resume` answer `waiting` with the `reason` until it is met, then go on; stop and say what is missing | `ok` |
| `end` | write what `out` says; `pilot.py run end <run> --result …` | — |

An alternative (`alt_of`) is chosen by the run's `executant`; the other is skipped. A challenge is a loop: each turn gives the auditor the delta and the messages since its last turn.

## What an agent returns, and what you do with it

- **Assumptions** (`ASSUMPTION:` lines): `pilot.py run note <run> --assumption TEXT` (the flag repeats, one per assumption); the gate shows them.
- **A QUESTION**: `pilot.py run advance <run> --result blocked --question TEXT` (the card: point, options with effect and cost, recommendation). Ask the human now when one is live: `run answer` with the reply, then go on with the step it returns (the next advance makes the run `running` again). No human present → stop, the engine already saved the work; `needs-human` signals the question, and a later session `run resume`s, which shows it (`ask_human`). A refusal `no-ask-here`: the step cannot ask, record the choice as an assumption.
- **A defect list or a verdict**: a validator's or reviewer's defects go back to the producer (`fail`); the producer corrects or contests with arguments, and a contested defect goes to the gate (or to the human where there is none).
- **A failed check or judge that is not the change's fault** (a CI job that could not start): `run advance <run> --result ok --override "<reason>"` passes the recorded outcome, kept in the history; only on a human's explicit instruction in the conversation.
- Outputs are files in the working tree; a document workflow ends by one docs PR (`pilot.py pr open --run <run>`, then `pr merge` once the gate has passed).

## Finish

`pilot.py run end`, a `derive` of the parent ticket where a task or story changed (`pilot.py derive <parent>`), then one snapshot push to the cockpit. Report the outcome, what is unverified, and what only a human can do.

## Project commands

A check that reads the project's results (tests, rules, e2e, build, accessibility, a prototype's render, the deployed version) takes them from the commands of `.pilot/state.json`
(`pilot.py config get commands.test`; keys `test`, `rules`, `e2e`, `mutation` (optional: exits non-zero when mutants survive), `coverage` (optional: exits non-zero when lines the ticket changed are not covered by tests), `build`, `a11y`, `render`, `version`). Run the command and write the JSON its check lists, except for `test`, `rules`, `mutation`, `coverage` and `e2e` when declared: `build.check` and `build.check-2` run them and ignore the supplied booleans. A command the project has not
declared: ask the human once, then `pilot.py config set commands.<key> "<command>"`. A check never guesses a result it could not obtain: it fails with the missing command named.
