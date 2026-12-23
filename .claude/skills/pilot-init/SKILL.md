---
name: pilot-init
description: "One-time bootstrap of a project adopting PILOT: asks for the project name, a short functional vision and the project's own commands, copies the skills, agents, workflows and canonical docs from github.com/Jonas-Eve/pilot, renders CLAUDE.md and README.md from templates, creates `wiki/VISION.md` when the wiki module is on, adds a default pull request template if none exists, and enables the optional modules asked for (wiki, architecture, dashboard, design, proto) with the content language. Refuses to run twice. Use to start using PILOT in a project that has not run it."
argument-hint: "[project name] [functional vision] [--modules wiki,architecture,dashboard,design,proto | --no-modules] [--language en|fr|…]"
disable-model-invocation: true
---

# PILOT bootstrap — `pilot-init`

The one-time setup that makes the rest of PILOT usable in a project. Where this skill is not
available yet, see `README.md`'s "Installing in a project".

## Source

Clone `https://github.com/Jonas-Eve/pilot` once into a scratch directory (`mktemp -d`, or this
session's scratch directory) — call it `$PILOT_SRC` — and use that clone for every step.

## State marker

`.pilot/state.json` at the project root:

```json
{
  "pilotInitialized": true,
  "pilotInitializedAt": "<ISO8601>",
  "pilotVersion": "<$PILOT_SRC/VERSION>",
  "projectName": "<name>",
  "repo": "<owner>/<repo>",
  "language": "en",
  "modules": {"wiki": <bool>, "architecture": <bool>, "dashboard": <bool>, "design": <bool>, "proto": <bool>},
  "commands": {}
}
```

`commands`, `gate`, `language`, `projectName` and `dashboardUrl` are written with
`python3 .pilot/pilot.py config set <key> <value>`; `/pilot-dashboard` adds `dashboardUrl` only.

## Steps

1. **Prior run.** If `.pilot/state.json` exists with `pilotInitialized: true`, stop and report:
   PILOT is already initialized ("<projectName>", <pilotInitializedAt>); `/pilot-update` picks up
   PILOT's own changes; the vision is `wiki/VISION.md`. Write nothing.

2. **Inputs.** Project name and functional vision (2-5 sentences) from the arguments, else ask.
   **Modules** (`.pilot/pilot-process.md` §7): `wiki`, `architecture`, `dashboard`, `design` and `proto`
   (the last two need `dashboard`); `--modules`/`--no-modules`, else ask (recommend `wiki` and `dashboard`
   for a project with a product to describe); a module whose prerequisite is missing brings it along.
   **Language** of wiki and architecture text (`--language`, English by default).
   **The project's commands** the code checks read: `test`, `rules`, `e2e`, `mutation` (optional, exits non-zero when mutants survive), `coverage` (optional, exits non-zero when changed lines are uncovered), `build`, `a11y`, `render`,
   `version` — ask once for those it has, leave the others unset; a project with several apps (`architecture/OVERVIEW.md`) may give an app its own `test`, `rules`, `e2e`, `mutation` or `coverage` (`config set appCommands.<app>.<key> "<cmd>"`). Optionally the gate mode, `gate` (`always` by default, `smart` or `never`: `python3 .pilot/pilot.py config set gate <value>`; `critical_paths` lists the globs that keep a ticket's gate open under `smart`).

3. **Existing root docs.** If `CLAUDE.md` or `README.md` already exists, never overwrite silently: show what
   would change and ask whether to overwrite or skip that file.

4. **Skills and agents.** Copy every directory of `$PILOT_SRC/.claude/skills/` to `.claude/skills/` and every
   file of `$PILOT_SRC/.claude/agents/` to `.claude/agents/`, verbatim. PILOT-owned from here on, including
   `pilot-init` and `pilot-update`: never hand-edited; `/pilot-update` re-copies them.

5. **Templates.** Render `$PILOT_SRC/assets/templates/CLAUDE.md.tmpl` and `README.md.tmpl`: `{{PROJECT_NAME}}`,
   `{{FUNCTIONAL_VISION}}`, and each `{{PILOT_<NAME>_<CLAUDE|README>}}` placeholder with the verbatim content of
   the matching `pilot-<name>-{claude,readme}.md.tmpl` (INTRO, MAINTENANCE, ARCHITECTURE, COMMANDS), keeping their
   `<!-- PILOT:*:START -->`/`END` markers (`/pilot-update` looks for them). Write to the project root,
   respecting step 3.

6. **PILOT files.** Into `.pilot/` (create it), verbatim, PILOT-owned, `chmod +x` the scripts:
   `$PILOT_SRC/scripts/pilot.py` and the folder `$PILOT_SRC/scripts/pilot_lib/` (recursively, keeping `engine/` and `checks/`, never a `__pycache__`, to `.pilot/pilot_lib/`); `$PILOT_SRC/assets/formats.json`;
   `$PILOT_SRC/assets/workflows/*.json` to `.pilot/workflows/`; every `$PILOT_SRC/assets/docs/pilot-*.md`; `$PILOT_SRC/assets/github/pilot-cockpit.yml` to `.github/workflows/pilot-cockpit.yml` (it keeps the cockpit current: without GitHub Actions the cockpit shows the last `/pilot-dashboard --refresh`; a push refused for lack of the workflows permission: leave that file out and tell the human to add it).
   Add `.pilot/**/__pycache__/` and `.pilot/runs/` (the runs' records, committed only on their own branches) to the project's `.gitignore` (create it, or append the lines once); never copy a `__pycache__`.

7. **PR template.** If none of `.github/pull_request_template.md`, `.github/PULL_REQUEST_TEMPLATE.md`,
   `PULL_REQUEST_TEMPLATE.md`, `docs/PULL_REQUEST_TEMPLATE.md` exists, copy
   `$PILOT_SRC/assets/github/pull_request_template.md` to `.github/pull_request_template.md`; if one exists,
   show what would be added and ask. A one-time scaffold: the project's own afterwards, `/pilot-update` never
   touches it.

8. **State.** Write `.pilot/state.json` (schema above; set the commands with `config set`).

9. **Wiki** (module on). If there is no `wiki/VISION.md`, create it from the vision the human gives, in format `vision`
   (`.pilot/formats.json`, `spec`: prose sections `## Problem`, `## Value`, `## Non-goals`, optionally `## Principles`), in the wiki's language. Nothing else is created: `changes/`, `wiki/personas.md` and the capabilities appear with the first change. Project-owned afterwards; suggest `/pilot-need` for the first requirements, or `/pilot-wiki-init <area>` for a product that already has code.

10. **Architecture** (module on). Create nothing: `/pilot-technical-frame` writes the overview, the guidelines, the components and the runbooks (project-owned afterwards). Suggest it, first when `doctor` notes `apps-undeclared` (several folders look like apps: the overview's `Apps` declares them, then each may have its own commands).

11. **Tell the human, editing nothing of their CI:** exclude the docs-only paths (`wiki/`, `architecture/`)
    (and `changes/`) from the project's CI (`paths-ignore`), and never run the e2e tests in CI (a script runs them locally).

12. **Report.** Run `python3 .pilot/pilot.py doctor` and include its result; what was created or skipped; offer
    `/pilot-dashboard` when the `dashboard` module is on (publishes a page: only if accepted).
