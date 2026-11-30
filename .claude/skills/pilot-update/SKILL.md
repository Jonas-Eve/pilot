---
name: pilot-update
description: "Re-syncs everything PILOT-owned in a project from a fresh clone of github.com/Jonas-Eve/pilot — skills, agents, .pilot/ scripts, formats.json, workflows and docs, the PILOT:* marked blocks of CLAUDE.md/README.md, the GitHub labels, and the dashboard artifact when the project has one. Diffs and confirms before overwriting each file (no merge: local edits are lost), flags and removes what no longer exists upstream, and for a major release tells how to migrate existing tickets. Use periodically, or when PILOT may have changed upstream."
disable-model-invocation: true
---

# PILOT maintenance — `pilot-update`

The ongoing maintenance command, safe to run repeatedly. Its order, which you tell the human up front: update the files, `doctor`,
`labels sync` (after `--dry-run`), `labels migrate` dry run, the human's go, `labels migrate --apply`, then what `attention` and
`legacy-documents` list. A project coming from v3 or v5 does not work until `labels migrate --apply` is done.

## Source

Clone (or `git pull` a scratch clone of) `https://github.com/Jonas-Eve/pilot` fresh into a scratch
directory, `$PILOT_SRC`, and use it for every step. Never reuse a stale one.

## What is PILOT-owned

Copied verbatim by `pilot-init`, overwritten here with no merge:

| Project path | Source in `$PILOT_SRC` |
|---|---|
| `.claude/skills/<name>/`, `.claude/agents/pilot-*.md` | `.claude/skills/`, `.claude/agents/` |
| `.pilot/pilot.py`, `.pilot/pilot_checks.py` | `scripts/` |
| `.pilot/formats.json` | `assets/formats.json` |
| `.pilot/workflows/*.json` | `assets/workflows/` |
| `.pilot/pilot-*.md` | `assets/docs/pilot-*.md` |
| `PILOT:*` blocks of `CLAUDE.md`/`README.md` | `assets/templates/pilot-<name>-{claude,readme}.md.tmpl` |
| the dashboard artifact | `assets/templates/pilot-dashboard.html.tmpl` |

Never touched: the project's own skills and agents (no match upstream), `wiki/`, `architecture/`,
`.github/pull_request_template.md`, anything outside the markers, `.pilot/state.json` beyond step 8.

## Steps

1. **Preconditions.** `.pilot/state.json` must exist with `pilotInitialized: true`, else point at `/pilot-init`.
   An express run still open before v10 ended mid-build in the old model: finish or abandon it before updating (`pilot.py doctor` lists such runs as `express-runs-obsolete` afterwards).
   Note the current `pilotVersion` for the report; when it equals `$PILOT_SRC/VERSION`, say so and only re-sync what differs.

2. **Sync files.** For every PILOT-owned path of the table (each glob is its own set, however many files exist):
   missing locally: copy it, report it as new (`chmod +x` the scripts); different: show the diff and ask before
   overwriting; identical: nothing. A decline never blocks another file or step.
   Never copy a `__pycache__` directory; add `.pilot/__pycache__/` to `.gitignore` when the line is missing.
   **Orphans:** any local `.claude/skills/pilot-*`, `.claude/agents/pilot-*.md`, `.pilot/workflows/*.json` or
   `.pilot/pilot-*.md` with nothing matching upstream is flagged and deleted only on confirmation, without guessing
   a replacement. Also the workflow file `doctor` lists as `legacy-merge-workflow`: delete it on confirmation. Remove the obsolete keys of `state.json` that `pilot.py doctor` lists (step 8 leaves every other field alone).

3. **Marked blocks.** For `(CLAUDE.md, INTRO)`, `(README.md, INTRO)`, `(CLAUDE.md, MAINTENANCE)`: no
   `<!-- PILOT:<name>:START -->` marker means the file predates the convention: report and skip (unless the
   human asks for a one-time fixup). With markers, diff the content between them against the template snippet and
   ask before replacing; text outside the markers is never touched. `PILOT:ARCHITECTURE` and `PILOT:COMMANDS` may hold the
   project's own content: replace one only while it still holds the placeholder or an earlier copy of the pointer (a block
   between its `PILOT:<name>:START`/`END` markers that PILOT wrote: always replaced). Any other `PILOT:<name>` marker the templates gain is treated the same way.

4. **Labels.** `python3 .pilot/pilot.py labels sync --dry-run` (lists what it would create and update), then
   `python3 .pilot/pilot.py labels sync` (create-or-update, never delete; writes nothing to `state.json`).
   If `gh` is unavailable, give the human the commands and go on.

5. **Modules and config.** `python3 .pilot/pilot.py module list`. A `state.json` with no `modules` predates them:
   in step 8 set `dashboard` on when it has a `dashboardUrl` (with `design` and `proto`), `wiki` off. Say which
   modules exist (`.pilot/pilot-process.md` §7) and that each is turned on by its own skill; enable nothing here,
   never change `wiki/` or `architecture/`. With `wiki` on and `wiki/` missing, `doctor` fails until `/pilot-functional-frame`
   repairs it; with entries in the earlier format (`wiki lint` reporting `no-frontmatter`), offer
   `python3 .pilot/pilot.py wiki migrate`. The content of the `PILOT:ARCHITECTURE` block stays and keeps working.
   For each of `commands` (test, rules, e2e, mutation, coverage, build, a11y, render, version) the project has and `state.json` lacks, ask the human
   (hints: CI files, package manifests, the tests directory; `mutation` and `coverage` are optional, each exits non-zero when mutants survive or changed lines are uncovered), then `python3 .pilot/pilot.py config set commands.<key> "<cmd>"`
   (same for `threshold`).
   Tell the human that the build's final gate (`gate.build`) defaults to `always`: `pilot.py config set gate.build never|features` to change.

6. **Migrate existing tickets** (when `labels migrate` reports tickets to move).
   Tell the human: `python3 .pilot/pilot.py labels migrate` is the migration step: a dry run that shows how the old
   `status:` and `type:` labels map to the new ones and lists what it cannot map; `--apply` writes. Run the dry run,
   include its output in the report, run `--apply` only if the human agrees, and leave the unmapped tickets to them.
   Its `attention` list names what no workflow picks up as it is, each with the command (`merged-assigned`, `no-run`, `no-reclaim`, `flag-legacy`: a `needs-human` with no run record). Report them, never decide for the human. A `needs-human` a person set by hand to hold a ticket no longer holds it: tell them to use `on-hold`. A v5 bug in backlog or in spec migrates to `ready` (its criteria are already in the wiki), not to `to-plan`.
   Its `legacy` list names the tickets it cannot migrate (an unmapped label, or any `attention`): `--apply` adds the `legacy` label to them, which takes them out of every
   workflow and of the cockpit; a human handles them by hand (`doctor`'s `legacy-tickets` lists them) and brings one back by removing the label. `--apply` also removes the obsolete `workflow:*` labels
   from the open tickets (the dry run says so). `obsolete_repo_labels` lists the old repo labels: report them, and leave their deletion
   (`gh label delete <name>`) to the human; the tool never deletes one.
   Also remind them to exclude the docs-only paths (`wiki/`, `architecture/`) from the project's CI and never to run the e2e tests in
   CI, and to compare their `.github/pull_request_template.md` with `$PILOT_SRC/assets/github/pull_request_template.md` (`doctor`'s `pr-template-closes` and `open-pr-closes` flag a leftover `Closes #` line in the template or in an open PR's body: offer to replace it with `Ticket: #`; a ticket GitHub already closed at a merge is marked `merged` and reopened by `pilot.py reconcile`).

7. **Dashboard.** Only with a `dashboardUrl`: after asking, run `/pilot-dashboard --refresh` (reusing
   `$PILOT_SRC`); it republishes at the same address when the template changed. A refusal or failure never blocks
   the rest. Without one, mention that `/pilot-dashboard` can create it.

8. **State.** Write only `pilotVersion` (`$PILOT_SRC/VERSION`) and `modules` (step 5, only when absent) in
   `.pilot/state.json`; leave every other field alone, no sync timestamp.

9. **Report.** Version from and to; run `python3 .pilot/pilot.py doctor` and include its result (a failed
   labels check, whose `missing` lists every label, means step 4 did not complete). Its non-failing `legacy-tickets` check lists the tickets labelled `legacy` (tell the human they are theirs to handle by hand). Its non-failing `legacy-documents` check counts
   the wiki and architecture entries still in a pre-v6 format (`wiki lint`/`arch lint` give each one's missing parts as `legacy-format`):
   tell the human to rework them, never convert them yourself, with `--edit <id>` of `/pilot-functional-frame`, `/pilot-technical-frame`,
   `/pilot-persona` or `/pilot-user-flow`. Its non-failing `scope-vocabulary` check lists the missing or term-less `wiki/vocabulary.md` / `architecture/scopes.md` (a v3/v5 project has neither):
   tell the human to create them through `/pilot-functional-frame` and `/pilot-technical-frame`, the audits propose scopes from them. Its non-failing `merged-closed` note lists `merged` tickets GitHub closed (they stay open until their Recette: `gh issue reopen <n>`); `python3 .pilot/pilot.py reconcile` marks `merged` a ticket whose PR a human merged by hand. A non-failing `pycache-tracked` note means `.pilot/__pycache__` is committed: `git rm -r --cached` it. Then what was added, updated, orphaned (removed or not), declined, and the migration status.
