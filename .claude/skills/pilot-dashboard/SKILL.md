---
name: pilot-dashboard
description: "Publishes or updates the project's PILOT dashboard: one private Claude Artifact with its own data — a board where each user flow, feature, RFC and ticket sits at its stage with the command that takes it, the runs in progress with their sessions, the Design and Prototypes tabs (untouched by --refresh) and, when those modules are on, read-only Wiki and Architecture tabs. Renders the project's name and repo into the template, publishes it and pushes the snapshots. --refresh updates the data without republishing an unchanged page."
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
   Publish the page with `publish_files` (`as: index.html`, `slug`, `base_version` from `get_artifact`, patch mode, never `replace`): it keeps the artifact's other files, `data/` included. Where only a one-file `Artifact` tool exists, step 4's database fallback applies.
   - No `dashboardUrl` → ask the human to confirm creating a private artifact named
     "Cockpit <project name>", then publish the file with `icon: "board"`, a one-sentence
     `description`, and the capabilities below.
   - `dashboardUrl` set and the hash equals the `hash` of `meta/dashboard` (`ArtifactData` `get` on that URL; absent → differs) → nothing to publish; say so.
   - `dashboardUrl` set and the hash differs → `Artifact` `read` that URL, then publish the
     file to that `url` (same address, data kept) with the capabilities below. If it can't be
     read, or the read says the current user can't edit it (only its owner or an editor can
     republish), stop and say so — never create a second artifact for the project.

   Capabilities, always the full set and nothing else: `db` with rules
   `snapshots` (read `view`, write `admin`), `meta` (read `view`, write `interact`), `design`, `wiki`, `architecture`, `protos`, `protoHtml` and `events` (read `view`, write
   `interact`).
4. **Snapshot** (after a first publish, and for `--refresh`). `python3 .pilot/pilot.py
   snapshot --out <temp file>`, then `ArtifactData` `set` on `snapshots/<owner>__<repo>` with
   that `file_path` (`get` it first and pass `if_version` if it already exists). The snapshot carries the tickets (id, title, status, RFC, dependencies), the runs in progress (`runs` with their `target`, so the prune of step 5 never hides one), the claims and the project's
   `modules`, which is what hides the tabs of a module that is off. When the `wiki` module is
   enabled, `python3 .pilot/pilot.py wiki snapshot --data-dir <temp dir>`; likewise `python3 .pilot/pilot.py arch snapshot --data-dir <temp dir>` with the `architecture` module (a project without the module skips it). They write the entries (each with its sections, cut short) as parts of at most 240 KB, `<temp dir>/data/wiki-<n>.json` and `data/architecture-<n>.json`, which the Wiki and Architecture tabs and the detail page of an entry load from beside the page. Publish the `files` of both answers with `publish_files` on the artifact's `slug`, `base_version` from `get_artifact` and its default patch mode, naming only them (the page and its other files are kept). `list_files` gives the `data/<kind>-<n>.json` already there: `remove` those the answers no longer list, and all of a kind's files when its module is off. The page shows the newer of these files and the database's `wiki` and `architecture` documents. When the session's tool publishes one file only, write the snapshot to the database instead: `--out <temp file>` cuts it into parts too, and the answer's `documents` are each `set` on `<collection>/<owner>__<repo><id_suffix>` with its `file`, and `delete` any `<owner>__<repo>--<n>` document the answer does not list.
5. **Prune** (with step 4). `events` documents whose `at` is older than the snapshot's `at`
   are obsolete: list the
   collection (read it into the conversation: `out_dir` is refused for documents others may
   have written), then `delete` them in `batch`es of 50 (`if_version` each).
6. **Record**, only when step 3 published. `ArtifactData` `set` on `meta/dashboard` with
   `{hash, deployedAt, version}` (the hash of step 2, the deployment time `now` of step 3: when the
   dashboard's current version went live, not when its data was last refreshed — that is the snapshot's `at` —
   and PILOT's version of step 2; `get` first and pass `if_version` if it exists). Into `.pilot/state.json`, write only
   `dashboardUrl`, and only the first time, leaving every other field alone: a `--refresh` never leaves a change to commit.
7. **Report.** The address; created, updated or unchanged; the snapshot's ticket and run counts, and the wiki's and architecture's entry counts when published. The
   page is private until shared from the artifact's Share menu — people whose sessions should
   push events or edit the design system need the Contributor level. The page only reads the project's own data: a file
   changed by hand shows up at the next `--refresh`, so say how often to run it
   (a scheduled task works).
