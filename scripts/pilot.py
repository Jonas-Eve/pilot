#!/usr/bin/env python3
"""PILOT's deterministic mechanics (assets/docs/pilot-process.md), as a CLI.

  pilot.py workflow list|show [ID] [--step S|--raw]|check   # the workflows as data, one step at a time; check validates them all
  pilot.py contract [WORKFLOW]                         # statuses a workflow consumes / claims / produces; bare: all, and whether they compose
  pilot.py pool    <workflow> [--limit N] [--of ID]               # the targets a workflow may take now; `build --of` the tickets of a change (CHG-nnn)
  pilot.py resolve <workflow> <target> [--resume]
  pilot.py claims  load FILE|release <workflow>/<target>   # with a cockpit, the claims are documents of its database: `load` their mirror from a `db_list` file, `release` a stale one
  pilot.py plan    adjust --run R --text T [--minor] | --run R --decline   (a light technical adjustment of a build)
  pilot.py tree    add|remove --ticket CHG-nnn/TCK-nn | --name N   (worktrees: several runs at once)
  pilot.py run     start [--who L] [--parent R]|needs|spawn-list|list|wake|show|note|advance [--override REASON]|ask|answer|reply|park|restore|resume [--who L]|prune [--apply] [--change ID]|end|session   # a run: one record, saved on the branch `pilot-run/<workflow>/<name>`; `advance` decides the next step by data
  # a run command that returns an `event` also returns `dashboard` (what to push to the cockpit) when the project has one; `--dashboard pushed|failed` on advance|ask|answer|park|resume|reply|end acknowledges how the earlier pushes went (a count of the unacknowledged ones is `dashboard.owed`; `run end` without it: `dashboard_unreported`)
  pilot.py check   <id> [--arg K=V] [--run R]           # one code check of a workflow step
  pilot.py judge   <id> --input FILE [--run R]         # validates a judge's answers; --run records the outcome on the run
  pilot.py pr      open [--run R]|ci|merge [--run R]    # a PR, its CI verdict, the merge once green (answers `wake`: the parked runs it unblocks)
  pilot.py change  next-id|list|next-req|stamp|changed|merge|schedule|verified   # a v14 change (changes/<ID>/): ids, base fingerprints, the merge into the wiki, the tickets to launch, the verified record
  pilot.py config  get|set KEY [VALUE]                  # one key of .pilot/state.json (commands.<key>, appCommands.<app>.<key>, language, ...)
  pilot.py backfill --out-dir DIR                       # the project document, a `sync` event per run in progress and per open change, each change's `change-detail` (not for a live run's), as ready-made database writes (the dashboard's deploy)
  pilot.py sync    --out-dir DIR [--have FILE] [--seed]  # the wiki and architecture entries that changed since the last sync, as ready-made database writes (the dashboard's incremental refresh)
  pilot.py doctor  [--verbose] [--no-wiki]              # preflight: can the commands above work here?
  pilot.py module  list|enable|disable [NAME] [--with-requires]
  pilot.py proto-pack                                   # the prototype bundle
  pilot.py wiki    index|show|search|lint|debt|snapshot  # the wiki (wiki/: VISION, personas, one file per capability)
  pilot.py arch    index|show|search|lint|debt|snapshot  # architecture/ (OVERVIEW, guidelines, components, runbooks) and design/design-system.md
  pilot.py arch    applicable [--paths P] [--entries F]  # the guidelines and components that apply
  pilot.py arch    scaffold COMPONENT --name NAME       # a component's files, from templates/COMPONENT/
  pilot.py bootstrap --project DIR [--dry-run]          # from a clone of PILOT: bring a version 13 project to this one (an older one goes through the last 13.x first) (`/pilot-update` step 1)

Every command prints one JSON object on stdout. Exit codes: 0 done / answered, 1 refused by a precondition
(JSON says why), 2 GitHub or usage failure. `run` commands also return an `event`, the ready-made payload the skills forward
to the project's dashboard (pilot-link-dashboard.md). Only `pr` (and `doctor`, `backfill`, a `*.pr-ci` check) call GitHub, through the `gh` CLI.

Judgment never lives here: which agent to call and what a document says stay with the skills.
Requires `git` and Python 3.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
BOOTSTRAP_COMMAND = ('PILOT_SRC=$(mktemp -d) && git clone https://github.com/Jonas-Eve/pilot "$PILOT_SRC" && '
                     'python3 "$PILOT_SRC/scripts/pilot.py" bootstrap --project . --dry-run')


def missing_companions():
    """What this file needs next to it (`pilot_lib/`, `formats.json`, `workflows/`) and does not find: an old `/pilot-update` copied `pilot.py` alone."""
    here = os.path.dirname(os.path.abspath(__file__))
    found = {"pilot_lib/": os.path.isfile(os.path.join(here, "pilot_lib", "__init__.py")),
             "formats.json": any(os.path.isfile(os.path.join(here, *p, "formats.json")) for p in ((), (os.pardir, "assets"))),
             "workflows/": any(os.path.isdir(os.path.join(here, *p, "workflows")) for p in ((), (os.pardir, "assets")))}
    return [name for name, ok in found.items() if not ok]


def refuse_companions():
    print(json.dumps({"ok": False, "reason": "companions-missing", "missing": missing_companions(),
                      "hint": "this .pilot/pilot.py is newer than the rest of .pilot/ (an old /pilot-update copied it alone): from the project root, run the "
                              "bootstrap from a clone of PILOT, review its dry run, then run it again without --dry-run",
                      "command": BOOTSTRAP_COMMAND}, ensure_ascii=False))
    return 1


if missing_companions() and __name__ == "__main__":
    sys.exit(refuse_companions())
import pilot_lib.engine as _engine  # noqa: E402  (the engine, shipped next to this file)

globals().update({_name: _value for _name, _value in vars(_engine).items() if not _name.startswith("__")})


def main(argv=None):
    if missing_companions():
        return refuse_companions()
    args = build_parser().parse_args(argv)
    try:
        repo = (args.repo or resolve_repo()) if needs_github(args) else (args.repo or repo_or_none()) if args.cmd in ("doctor", "backfill", "sync") or (args.cmd in ("wiki", "arch") and args.bundle_cmd == "snapshot") else None
        result = run(args, GhClient(repo) if repo else None)
    except Refused as refusal:
        print(json.dumps(refusal.payload, ensure_ascii=False))
        return 1
    except (GhError, FileNotFoundError, ValueError) as err:
        print(json.dumps({"error": str(err) or "gh CLI not found"}))
        return 2
    except OSError as err:  # an unreadable or unwritable path given on the command line
        print(json.dumps({"ok": False, "reason": "bad-arg", "detail": str(err)[:200]}))
        return 1
    print(json.dumps({"repo": repo, **result} if repo else result, ensure_ascii=False))
    return 1 if result.get("ok") is False and args.cmd in ("doctor", "wiki", "arch", "contract", "workflow", "check", "judge", "bootstrap", "change") else 0


if __name__ == "__main__":
    sys.exit(main())
