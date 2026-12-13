---
name: pilot-build
description: "Runs the build workflow on an approved change (CHG-nnn): the tech lead writes the plan (decisions and tickets, checked by code, a judge and a validator), human T decides at one gate; then one child session per ticket runs the ticket workflow; a global review by the PM, architect and designer, corrections, the delta merged into the wiki, one PR that passes the CI, and the final gate. Asks a human only for the direction, the gates the mode opens, and a choice covered by nothing."
argument-hint: "[<CHG-nnn>] [--direction \"<text>\"] [--gate always|smart|never] [--spawn ask|auto] | --resume <CHG-nnn> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
---

# PILOT — build

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `build`.

**Target.** The id given, else `pilot.py pool build`: an `approved` change on `main` (a `skip_specs` change has no delta of the wiki: its plan only has to keep the existing scenarios passing). `resolve` (a stacked change whose `depends_on` is open answers `start` with `waits_on`), then `run start build --target <id>` (with `--data '{"gate": "<mode>"}'` when `--gate <mode>` was given: it replaces the project's `gate` for this run, every gate of it) claims it before any work. A plan already valid on `change/<ID>` skips the design phase.

**The plan phase.** The tech lead and the architect audit, the tech lead writes `changes/<ID>/plan.md`, code and a judge check it, the dev or architect validates it, human T decides (when the mode opens the gate). `--direction` is used as is under every mode; without it, it is asked under `always`, "no direction" under `never`, and under `smart` it is "no direction" unless the audit judges one is needed. After the gate, `build.branch` creates `change/<ID>` with the plan.

**Launching the tickets.** `pilot.py pool build --of <ID>` returns `launch` (each ready ticket with its `waits_on`), `waiting`, `running`, `skipped`. Show the list and its count (`--spawn ask`, the default: ask for confirmation; `--spawn auto`: go on), then open one session per ticket with `create_session`, passing `source_url` (this project's repository, `git config --get remote.origin.url`) and `change/<ID>` as `source_revision`: without them the session starts in an empty directory and finds neither the skill nor the plan. Its prompt starts with words, never a slash: "Run the PILOT ticket workflow on <CHG-nnn/TCK-nn>: /pilot-ticket <CHG-nnn/TCK-nn>", followed by `--gate <mode>` and `--who <login>` when given. Record each opened session with `pilot.py run note`. No `create_session`: print the commands, one per ticket. A lost call is repaired by `run resume`: the pool is recomputed and lists only what no claim holds.

**Questions of the tickets.** A ticket asks its own question, in its session. While the tickets run, for each running ticket whose `pilot.py run list` row is `waiting-human` on a question, `pilot.py run relay <ticket run>` gives its card and `known` (the plan's decisions, the answers already recorded in this build and its tickets). Show the question to the human here; offer an answer only when `known` holds the information, else offer none. The reply is `pilot.py run answer <ticket run> --text …` (the first answer, from this session, the ticket's or the cockpit, wins: `no-question` after it), then tell the ticket's session (`session.id` of `run relay`) to go on, or leave it to `run resume`.

**Joining.** The `join` step waits for every ticket (`build.tickets-done`): park the run (`pilot.py run park`), say what is pending and end the turn; a ticket's merge wakes it (`run wake`). A failed ticket is reported with `pool build --of <ID>`'s `skipped` reasons; only a human decides to abandon the change.

**Closing.** Review of the change's diff by the PM, architect and designer where they apply; blocking defects, a CI failure or a modification asked at the final gate become correction tickets (the `corrections` step: appended to `## Corrections`, run by the same ticket workflow, at most two rounds); then `build.rebase` onto `main`, `build.merge-delta` (applies the delta to the wiki, deletes `changes/<ID>/`), one PR (`pilot.py pr open --run <run>`, then `pr merge <n>`, the only merge), and the final gate when the mode opens it.

**The dossier.** A refusal `bad-dossier` of `run note --data '{"dossier": …}'` at `report` lists the defects of its six headings: have the techlead rewrite it (still malformed after two refusals, it is kept and shown as unchecked).
