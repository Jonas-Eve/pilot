---
name: pilot-dashboard
description: "Publishes or updates the project's PILOT dashboard: one private Claude Artifact with its own data — a board where each change (with its tickets) sits at its stage with the command that takes it, and each run no open card stands for has its own card (a waiting run is answered on the page its card opens), the Design tab, the Prototypes tab (untouched by --refresh) and, when those modules are on, read-only Wiki and Architecture tabs. Renders the project's name and repo into the template, publishes it and writes the project's data. --refresh updates the data without republishing an unchanged page."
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
   point at `/pilot-init`. A tool that publishes an artifact from files (`publish_files`, or the `Artifact` tool) must be available, else say so and stop —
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
   version); the copy's hash is never the one recorded. Publish with `publish_files` as `index.html`, in patch mode
   and never `replace` (it keeps the artifact's other files, `data/` included), or with `Artifact` where it is the only tool:
   - No `dashboardUrl` → ask the human to confirm creating a private artifact named
     "Cockpit <project name>", then publish the file (no `slug`) with `icon: "board"`, a one-sentence
     `description`, and the capabilities below.
   - `dashboardUrl` set and the hash equals the `hash` of `meta/dashboard` (`ArtifactData` `get` on that URL; absent → differs) → nothing to publish; say so.
   - `dashboardUrl` set and the hash differs → read that artifact (`get_artifact`, or `Artifact` `read`), then publish the
     file to it (`slug` and `base_version`, or that `url`; same address, data kept) with the capabilities below. If it can't be
     read, or the read says the current user can't edit it (only its owner or an editor can
     republish), stop and say so — never create a second artifact for the project.

   Capabilities, always the full set and nothing else: `db` with rules
   `meta`, `project` (the project's configuration), `claims` (the targets held by a run), `design`, `wiki`, `architecture`, `protos`, `protoHtml` and `events` (each read `view`, write
   `interact`).
4. **Data** (after a first publish, and for `--refresh`). `python3 .pilot/pilot.py backfill --out-dir <temp dir>` writes the `project` document (modules, language, gate, workflows and their steps: what hides the tabs of a module that is off),
   a `sync` event per run in progress (so the prune of step 5 never hides one) and one per open change (its tickets and their states, the requirements it touches; and its `change-detail` document: intent, requirements, decisions; none for the change of a live run, listed in `keep`). Each file of its `batches` holds `{ops}`:
   pass its `ops` unchanged to one database write (new documents, no version to read). With the `wiki` or `architecture` module on, sync the entries (the tabs read them): `get` `meta/sync` into `<temp dir>/have.json` (`ArtifactData` `get`, or `db_get` with `as_file`; absent → no `--have`), then `python3 .pilot/pilot.py sync --out-dir <temp dir> [--have <temp dir>/have.json]`. It compares every entry with the `entries` of `meta/sync` and writes only what changed, or everything on a first sync.
   - Each file of `batches` holds `{ops}`: pass its `ops` unchanged to one database write (new documents, no version to read). Then `set` `meta/sync` with the content of `meta_file` when the answer has one (`if_version` if it exists), then write the files of `prune` the same way, ignoring a refusal.
   - A first sync of a large project (`full`, `total` in the hundreds) costs every entry through the conversation. Where `publish_files` is there, run `sync --seed` instead: it writes the whole wiki and architecture as `data/<kind>-<n>.json` (parts of at most 240 KB, each entry with its sections cut short): publish its `files` (`slug`, `base_version` from `get_artifact`, patch mode, naming only them; `remove` the `data/<kind>-<n>.json` it no longer lists), `set` `meta/sync` with its `meta_file`, and write its `prune` files. The documents of later syncs lay over those files.
5. **Prune** (with step 4). `events` documents whose id starts with an epoch below the backfill's `stamp` (the backfill restated every live run and change: what an older
   document still shows, a merged or deleted change for one, is wrong), and every `project` document but the newest, are obsolete; but keep the newest `…detail__<CHG>` of each change in the answer's `keep`: list the
   collection (read it into the conversation: `out_dir` is refused for documents others may
   have written), then `delete` them in `batch`es of 50 (`if_version` each).
6. **Record**, only when step 3 published. `ArtifactData` `set` on `meta/dashboard` with
   `{hash, deployedAt, version}` (the hash of step 2, the deployment time `now` of step 3: when the
   dashboard's current version went live, not when its data was last refreshed — that is the backfill's `at` —
   and PILOT's version of step 2; `get` first and pass `if_version` if it exists). Into `.pilot/state.json`, write only
   `dashboardUrl`, and only the first time, leaving every other field alone: a `--refresh` never leaves a change to commit.
7. **Report.** The address; created, updated or unchanged; the backfill's change and run counts, and the wiki's and architecture's entry counts when published. The
   page is private until shared from the artifact's Share menu — people whose sessions should
   push events or edit the design system need the Contributor level. The page follows the runs by itself (the events the sessions write to the database); a file
   changed by hand shows up at the next run's sync, or at `--refresh`; nothing needs scheduling.
