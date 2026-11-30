# Migrating a project from an older PILOT (maintainers; no skill or agent reads this file)

Versions 6 to 11 were never shipped: a project on v3, v4 or v5 moves to the current version in one jump, with `/pilot-update`, whose step 1 is `pilot.py bootstrap`.

## Why a script outside the project

The `pilot-update` skill an old project holds is frozen: it copies `pilot.py` and `assets/docs/pilot-*.md` only, calls a labels script that no longer exists, and rewrites itself while running. So the migration cannot depend on it. `scripts/pilot_bootstrap.py` runs from a full clone of PILOT (`python3 "$PILOT_SRC/scripts/pilot.py" bootstrap --project . [--dry-run]`), is never copied into a project, and is idempotent.

The one limit: a frozen old skill cannot know the bootstrap exists. It copies the new `pilot.py` next to the old files; the new `pilot.py` then answers every command with `companions-missing` and the exact command to run. The human runs it once (dry run first); from then on the new `/pilot-update` is in place.

## What the bootstrap automates

- Files: adds or updates every PILOT-owned file (skills, agents, `.pilot/pilot.py`, `pilot_checks.py`, `formats.json`, `workflows/`, `pilot-*.md`), deletes what upstream no longer has (orphan skills, agents, docs, workflows, the GitHub Action `pilot-status-on-merge.yml`), adds `.pilot/__pycache__/` to `.gitignore`.
- Edits: a file is overwritten or deleted only if it is byte-identical to a version PILOT once committed (blob ids from the clone's git history). Anything else is kept and listed in `files.keep` and `todo`. A shallow clone cannot tell: refusal `history-unavailable` (`git fetch --unshallow`, or `--force`).
- `state.json`: drops every key `doctor` calls obsolete (`apps`, `archInitialized`, `dashboardHash`, `last*SyncAt`, `workflow`, …; the values are in the output), sets `pilotVersion`, derives `modules` when absent. `apps` is not read anywhere any more: the architect and tech lead personas look at `architecture/apps/`.
- `PILOT:*` blocks: INTRO and MAINTENANCE are replaced; ARCHITECTURE and COMMANDS only when their text is one PILOT once shipped (`assets/templates/pilot-legacy-blocks.json`, built from the history of the snippets), otherwise kept as the project's own. A file with no markers is left alone.
- GitHub (through the clone's `pilot.py` run in the project): `labels sync`, `labels migrate --apply`, `reconcile`; wiki migrate and reindex, architecture reindex, then `doctor`. Without `gh` or a resolvable repo these are reported in `todo`, nothing else stops.
- Tickets: the status and type mapping of `labels migrate`; an unmapped label (`type:poc`, `status:poc-*`) or any attention except `merged-assigned` and `reviewing-no-run` gets `legacy`. `reviewing-no-run` (a v5 review state: no run resumes it) is flagged but not shelved, `reconcile` marks it `merged` once its PR is. `type:e2e` becomes `type:tech` and is flagged `e2e-superseded` (the build writes its own e2e).

## What stays with the human or the skill

- Tickets under `legacy`, the `attention` list, `obsolete_repo_labels`.
- Entries of `wiki/` and `architecture/` still in a pre-v6 format (`rework`): the missing parts (scope, statements, decisions) need judgment, so no `arch migrate` exists; `--edit <id>` of the owning skill.
- The project's own text in ARCHITECTURE/COMMANDS blocks, edited PILOT files, markers missing from CLAUDE.md or README.md.
- Design system: v5 kept it as one JSON document in the dashboard's artifact database (`design/<owner>__<repo>`); v12 wants a `design/*.md` entry (`design-entry` format: `Tokens` with light/dark values, optional `Components`) and `/pilot-proto` waits without it. Reading the artifact database needs the artifact tools, so the `/pilot-update` skill exports it (colors, spacing, radius, type to tokens; what is uncertain is left out). The `design-system` workflow writes its entries under `design/`; the theme is generated from them. Naming by role, AA contrast, components and scope are revised by `/pilot-design-system`.
- v5 skills without equivalent (`/pilot-wiki --bootstrap`, `/pilot-architecture --bootstrap|--scaffold|--verify`): `/pilot-functional-frame`, `/pilot-technical-frame` (the update's report says so).
- The `commands` of `state.json`, the dashboard refresh, the CI paths and the PR template.
