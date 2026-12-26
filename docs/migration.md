# Migrating a project from an older PILOT (maintainers; no skill or agent reads this file)

Version 14 migrates from version 13 only (`13.x` to `14.0.0`): the converters of older layouts are gone, a project older than 13 goes through the last 13.x first (`pilot.py bootstrap` refuses with `older-than-13`). The migration is `/pilot-update`, whose step 1 is `pilot.py bootstrap`.

## Why a script outside the project

The `pilot-update` skill an old project holds is frozen: it copies `pilot.py` and `assets/docs/pilot-*.md` only, calls a labels script that no longer exists, and rewrites itself while running. So the migration cannot depend on it. `scripts/pilot_bootstrap.py` runs from a full clone of PILOT (`python3 "$PILOT_SRC/scripts/pilot.py" bootstrap --project . [--dry-run]`), is never copied into a project, and is idempotent.

The one limit: a frozen old skill cannot know the bootstrap exists. It copies the new `pilot.py` next to the old files; the new `pilot.py` then answers every command with `companions-missing` and the exact command to run. The human runs it once (dry run first); from then on the new `/pilot-update` is in place.

## What the bootstrap automates

- Files, `state.json`, `PILOT:*` blocks: as before (PILOT-owned files replaced or deleted only when byte-identical to a version PILOT once committed; `gate.build` becomes `gate`, `features` meaning `always`, and `critical_paths` is added; INTRO and MAINTENANCE replaced, ARCHITECTURE and COMMANDS only when their text is one in `pilot-legacy-blocks.json`).
- Content (`scripts/pilot_migrate.py`, no judgment involved; the design is `docs/openspec-redesign.md` section 15):
  - a `verified` feature becomes `wiki/<slug>.md` (slug from the file name), one requirement `R1` ("The system SHALL satisfy this feature: ..."), one scenario per criterion, rule and edge case (rules and edge cases `BY judgment`), and an entry of `wiki/verified.json` with `executor: legacy`, `by: migration`; a `verified` flow becomes a `kind: flow` capability crossing its verified features (`BY human`); a `deprecated` entry is deleted;
  - the vision becomes prose sections (`Problem`, `Value`, `Non-goals`, principles as blocks); the active personas become blocks of `wiki/personas.md`;
  - a `specified` or `in_build` feature is not delivered reality: it becomes an `approved` change `changes/CHG-nnn/` (one `specs/<slug>.md` ADDED); a pending RFC becomes one change whose `specs/` files are the features and flows it covers, with a converted `plan.md` (decisions with their `why` and `rejected`, the components, contracts and states as one design decision, every ticket of the RFC: merged ones `done: legacy`, the others to run, `allowed_files` to `allowed_paths`, `shared_locks` to `locks`, `Covers` to `covers`, the branch of a version 13 `pilot-run/build/<ticket>` as `from`); an RFC with no pending target is a `skip_specs` change; the rest of the pending features get a change with no plan;
  - an accepted ADR becomes `architecture/guidelines/<slug>.md` (`architecture/apps/<app>/guidelines/` for an app's), a superseded one is deleted; a runbook becomes a `kind: runbook` guideline; the overview gets the version 14 blocks, `architecture/design-system.md` moves to `design/design-system.md` (also from an earlier version 14);
  - the version 13 files are deleted (git keeps them); `build.plan-check` runs on every converted plan, then `wiki lint`, `arch lint` and `doctor`.
- Idempotent: a second run finds nothing in the version 13 layout and writes nothing; change ids continue after every id ever used.

## What stays with the human

- `/pilot-build <CHG-nnn>` on each migrated change, `/pilot-tech <CHG-nnn>` first when it has no plan; a plan that fails `plan.check` (the todo says which) is fixed before its tickets run.
- The mechanical statements of the converted requirements: `/pilot-need --rework`; the lint findings (ambiguous words) on the converted text.
- The abandoned version 13 run branches (`need`, `plan`, `build`, `accept`, `technical-frame`, `design-system`), the `pilot-claim/*` branches and the open version 13 PRs: listed in the todo with the commands, never touched by the script (no GitHub call).
- The project's own text in ARCHITECTURE/COMMANDS blocks, edited PILOT files, markers missing from CLAUDE.md or README.md, the `commands` of `state.json` (`commands.test` is the `check` of every migrated ticket).
- A `wiki/personas.md` written by hand must carry the frontmatter `id`, `title` and `description` (since beta.34, `wiki lint` refuses it otherwise); the migration writes all three.
