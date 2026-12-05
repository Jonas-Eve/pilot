# Migrating a project from an older PILOT (maintainers; no skill or agent reads this file)

Versions 6 to 11 were never shipped: a project on v3, v4, v5 or v12 moves to the current version in one jump, with `/pilot-update`, whose step 1 is `pilot.py bootstrap`.

## Why a script outside the project

The `pilot-update` skill an old project holds is frozen: it copies `pilot.py` and `assets/docs/pilot-*.md` only, calls a labels script that no longer exists, and rewrites itself while running. So the migration cannot depend on it. `scripts/pilot_bootstrap.py` runs from a full clone of PILOT (`python3 "$PILOT_SRC/scripts/pilot.py" bootstrap --project . [--dry-run]`), is never copied into a project, and is idempotent.

The one limit: a frozen old skill cannot know the bootstrap exists. It copies the new `pilot.py` next to the old files; the new `pilot.py` then answers every command with `companions-missing` and the exact command to run. The human runs it once (dry run first); from then on the new `/pilot-update` is in place.

## What the bootstrap automates

- Files: adds or updates every PILOT-owned file (skills, agents, `.pilot/pilot.py`, `pilot_checks.py`, `formats.json`, `workflows/`, `pilot-*.md`), deletes what upstream no longer has (orphan skills, agents, docs, workflows, the GitHub Action `pilot-status-on-merge.yml`), adds `.pilot/__pycache__/` and `.pilot/runs/` to `.gitignore`.
- Edits: a file is overwritten or deleted only if it is byte-identical to a version PILOT once committed (blob ids from the clone's git history). Anything else is kept and listed in `files.keep` and `todo`. A shallow clone cannot tell: refusal `history-unavailable` (`git fetch --unshallow`, or `--force`).
- `state.json`: drops every key `doctor` calls obsolete (`apps`, `archInitialized`, `dashboardHash`, `scopes`, `last*SyncAt`, `workflow`, …; the values are in the output), sets `pilotVersion`, derives `modules` when absent.
- `PILOT:*` blocks: INTRO and MAINTENANCE are replaced; ARCHITECTURE and COMMANDS only when their text is one PILOT once shipped (`assets/templates/pilot-legacy-blocks.json`, built from the history of the snippets), otherwise kept as the project's own. A file with no markers is left alone.
- Wiki (version 12 to 13, no judgment involved): a `Behavior` entry becomes a `FEAT` (`Need` to `Goal`, `Outside` to `Out of scope`, `Criteria` kept without their `source`, `status` `implemented` to `verified`, any other to `specified`, `userflow` the flow whose steps cite it), a `UserFlow` a `UF` (`Frame` from its first and last steps, personas mapped), a `Persona` a `PERSONA` (its `Usage` lines become `role`, `constraints`, `frictions` in order). Ids continue after the project's own and are never reused. The version 12 file moves to `wiki/legacy/`, as does every other file version 13 does not read (vocabulary, generated indexes, unknown types).
- Architecture: every version 12 file (`adr/NNNN-*.md`, `guidelines/`, `scopes.md`, `apps/`, indexes) moves to `architecture/legacy/`. Nothing is converted: an ADR now carries rules and `applies_to`, which only judgment can write.
- Then `wiki lint`, `arch lint` and `doctor` of this version run in the project.

## What stays with the human or the skill

- The version 12 GitHub issues and labels: version 13 has neither and nothing migrates them. The human closes the open tickets and deletes the labels (`gh label delete`); the features at `specified` that still need building go through `/pilot-plan`.
- The converted entries' lint findings, and what `wiki/legacy/` and `architecture/legacy/` still hold: `/pilot-need` and `/pilot-technical-frame` (the overview, the ADRs with their rules, the runbooks) write from them.
- The project's own text in ARCHITECTURE/COMMANDS blocks, edited PILOT files, markers missing from CLAUDE.md or README.md.
- Design system: v5 kept it as one JSON document in the dashboard's artifact database (`design/<owner>__<repo>`); the `/pilot-update` skill exports it to a `design/*.md` entry (`design-entry` format: `Tokens` with light/dark values, optional `Components`) and `/pilot-proto` waits without it. Naming by role, AA contrast and components are revised by `/pilot-design-system`.
- v5 skills without equivalent (`/pilot-wiki --bootstrap`, `/pilot-architecture --bootstrap|--scaffold|--verify`): `/pilot-need`, `/pilot-technical-frame` (the update's report says so).
- The `commands` of `state.json`, the dashboard refresh, the CI paths and the PR template.
