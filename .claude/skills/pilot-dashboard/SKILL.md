---
name: pilot-dashboard
description: "Publishes or updates the project's PILOT dashboard: one private Claude Artifact with its own data — tickets by status, each role's queue, the workflow runs of the tickets with the time spent in each stage, the Design and Prototypes tabs (untouched by --refresh) and, when those modules are on, read-only Wiki and Architecture tabs. Renders the project's name and repo into the template, publishes it, records dashboardUrl in .pilot/state.json and seeds the ticket snapshot; run again to republish at the same address with the data kept (/pilot-update runs it with --refresh); --refresh re-reads tickets, wiki and architecture and prunes obsolete events. Run only when asked: it publishes a page. Needs the Artifact tool."
argument-hint: "[--refresh]"
disable-model-invocation: true
---

# PILOT dashboard — `pilot-dashboard`

One private Artifact per project; `.pilot/state.json` holds its
address. The workflow runs push live events to it (`.pilot/pilot-link-dashboard.md`).

## Source

Reuse `$PILOT_SRC` when `/pilot-init` or `/pilot-update` already cloned it; otherwise clone
`https://github.com/Jonas-Eve/pilot` fresh into a scratch directory. The page is
`$PILOT_SRC/assets/templates/pilot-dashboard.html.tmpl`.

## Steps

0. **The module.** `python3 .pilot/pilot.py module list` (when `.pilot/pilot.py` is there): with the `dashboard` module
   off, say so and propose turning it on (`python3 .pilot/pilot.py module enable dashboard`); on a yes go on, on a
   no stop. `design`, `proto` and the Wiki and Architecture tabs need the dashboard, so they cannot stay on without it.
1. **Preconditions.** `.pilot/state.json` exists with `pilotInitialized: true`, else stop and
   point at `/pilot-init`. The `Artifact` tool must be available, else say so and stop —
   nothing else in PILOT depends on the dashboard.
2. **Render.** Project name = `projectName` from `state.json`, HTML-escaped (`& < > " '`).
   Repo = `owner/repo` from `git config --get remote.origin.url`; it must match
   `[\w.-]+/[\w.-]+`, else stop and ask the human. Replace `{{PROJECT_NAME}}` and `{{REPO}}`
   and `{{PILOT_VERSION}}` (the contents of `$PILOT_SRC/VERSION`, shown in the page's footer) in
   the template, write the result to a temporary file, check that `{{DEPLOYED_AT}}` is the only
   `{{` left, and take its `sha256sum` — the hash is of that file, `{{DEPLOYED_AT}}` still in
   place, so the deployment date never makes two identical renders differ.
3. **Publish** (skipped by `--refresh` when the hash is unchanged). Before each publish, set the
   deployment time `now` (UTC ISO 8601, e.g. `date -u +%Y-%m-%dT%H:%M:%SZ`) and publish a copy of
   the rendered file with `{{DEPLOYED_AT}}` replaced by it (shown in the page's footer next to the
   version); the copy's hash is never the one recorded:
   - No `dashboardUrl` → ask the human to confirm creating a private artifact named
     "Cockpit <project name>", then publish the file with `icon: "board"`, a one-sentence
     `description`, and the capabilities below.
   - `dashboardUrl` set and the hash equals the `hash` of `meta/dashboard` (`ArtifactData` `get` on that URL; absent → differs) → nothing to publish; say so.
   - `dashboardUrl` set and the hash differs → `Artifact` `read` that URL, then publish the
     file to that `url` (same address, data kept) with the capabilities below. If it can't be
     read, or the read says the current user can't edit it (only its owner or an editor can
     republish), stop and say so — never create a second artifact for the project.

   Capabilities, always the full set and nothing else: `db` with rules
   `snapshots` (read `view`, write `admin`), `meta` (read `view`, write `interact`), `design`, `wiki`, `architecture`, `protos`, `protoHtml`, `flowRuns` and `events` (read `view`, write
   `interact`).
4. **Snapshot** (after a first publish, and for `--refresh`). For `--refresh`, first `python3 .pilot/pilot.py reconcile` (marks `merged`
   the tickets whose PR was merged by hand) and push the `events` it returns (`.pilot/pilot-link-dashboard.md`). `python3 .pilot/pilot.py
   snapshot --out <temp file>`, then `ArtifactData` `set` on `snapshots/<owner>__<repo>` with
   that `file_path` (`get` it first and pass `if_version` if it already exists). The snapshot carries each ticket's stage history, the runs in progress (`runs`, so the prune of step 5 never hides one) and the project's
   `modules`, which is what hides the tabs of a module that is off. When the `wiki` module is
   enabled, the same way with `python3 .pilot/pilot.py wiki snapshot --out <temp file>` on
   `wiki/<owner>__<repo>` — the Wiki tab reads it; a project without the module skips this. Likewise with the
   `architecture` module: `python3 .pilot/pilot.py arch snapshot --out <temp file>` on
   `architecture/<owner>__<repo>`, which the Architecture tab reads.
5. **Prune** (with step 4). `events` documents whose `at` is older than the snapshot's `at`
   are obsolete: list the
   collection (read it into the conversation: `out_dir` is refused for documents others may
   have written), then `delete` them in `batch`es of 50 (`if_version` each).
6. **Record**, only when step 3 published. `ArtifactData` `set` on `meta/dashboard` with
   `{hash, deployedAt, version}` (the hash of step 2, the deployment time `now` of step 3: when the
   dashboard's current version went live, not when its data was last refreshed — that is the snapshot's `at` —
   and PILOT's version of step 2; `get` first and pass `if_version` if it exists). Into `.pilot/state.json`, write only
   `dashboardUrl`, and only the first time, leaving every other field alone: a `--refresh` never leaves a change to commit.
7. **Report.** The address; created, updated or unchanged; the snapshot's ticket count, with `history_failed` or `runs_failed` when not 0 (tickets whose stage history or run comment could not be read: run `--refresh` again), and the wiki's entry count when it was published. The
   page is private until shared from the artifact's Share menu — people whose sessions should
   push events or edit the design system need the Contributor level. The page only reads the project's own data: a ticket
   changed by hand on GitHub shows up at the next `--refresh` (the page's footer says "mis à jour il y a …", the snapshot's `at`, with a "Resynchroniser" link that opens `/pilot-dashboard --refresh`; the page never says "snapshot"), so say how often to run it
   (a scheduled task works).
