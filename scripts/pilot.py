#!/usr/bin/env python3
"""PILOT's deterministic mechanics (assets/docs/pilot-process.md), as a CLI.

  pilot.py workflow list|show [ID] [--step S|--raw]|check   # the workflows as data, one step at a time; check validates them all
  pilot.py contract [WORKFLOW]                         # statuses a workflow consumes / claims / produces; bare: all, and whether they compose
  pilot.py pool    <workflow> [--limit N]              # tickets a workflow may take
  pilot.py resolve <workflow> <issue> [--resume]
  pilot.py claim   <workflow> <issue> --mode fresh|resume-orphaned|resume-cleared
  pilot.py run     start|show|note|advance [--override REASON]|answer|park|restore|resume|end|session   # a run: its state is one JSON comment on its issue; `advance` decides the next step by data
  pilot.py check   <id> [--arg K=V] [--run N]           # one code check of a workflow step
  pilot.py judge   <id> --input FILE [--run N]         # validates a judge's answers; --run records the outcome on the run
  pilot.py set     <issue> [--status S] [--assign-me|--unassign] [--add L]... [--remove L]... [--close] [--pr N]
  pilot.py ticket  create|scope|drop|merged # ticket creation (--scope/--globs), scope of an existing ticket, the human dropping, `merged` by hand
  pilot.py reconcile                                    # mark `merged` the tickets whose PR was merged by hand
  pilot.py derive  <issue>                              # a split story's status from its tasks, an epic's from its stories
  pilot.py pr      open [--run N]|ci|merge              # a PR, its CI verdict, the merge once green (which marks its ticket `merged`)
  pilot.py labels  sync [--dry-run]|migrate [--apply]   # create the labels; move a v5 project's tickets to v6 (dry run by default)
  pilot.py config  get|set KEY [VALUE]                  # one key of .pilot/state.json
  pilot.py event   <issue>... --action NAME             # those tickets' current state as dashboard events, no write
  pilot.py snapshot [--out FILE]                        # every open ticket as the dashboard's snapshot document
  pilot.py doctor  [--verbose] [--no-wiki]              # preflight: can the commands above work here?
  pilot.py module  list|enable|disable [NAME] [--with-requires]
  pilot.py proto-pack                                   # the prototype bundle
  pilot.py flow    doc                                  # a user flow run's document
  pilot.py wiki    index|search|describe|reindex|show|status|lint|snapshot|add|set|remove|coverage|migrate  # the wiki (wiki/, an OKF bundle)
  pilot.py arch    index|search|describe|next-number|inventory|reindex|show|lint|snapshot|add|set|remove|supersede  # architecture/
  pilot.py bootstrap --project DIR [--dry-run]          # from a clone of PILOT: bring a project on any older version to this one (`/pilot-update` step 1)

Every command takes `--repo owner/repo` (default: the git remote of the current directory) and
prints one JSON object on stdout. Exit codes: 0 done / answered, 1 refused by a precondition
(JSON says why), 2 GitHub or usage failure.

claim/set and `run` commands also return an `event`, the ready-made payload the skills forward to the
project's dashboard (pilot-link-dashboard.md).

Judgment never lives here: which agent to call and what a document says stay with the skills.
Requires the `gh` CLI and Python 3.
"""
import argparse
import concurrent.futures
import contextlib
import copy
import datetime
import glob
import hashlib
import json
import math
import os
import posixpath
import re
import secrets
import subprocess
import sys
import tempfile
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
BOOTSTRAP_COMMAND = ('PILOT_SRC=$(mktemp -d) && git clone https://github.com/Jonas-Eve/pilot "$PILOT_SRC" && '
                     'python3 "$PILOT_SRC/scripts/pilot.py" bootstrap --project . --dry-run')


def missing_companions():
    """What this file needs next to it (`pilot_checks.py`, `formats.json`, `workflows/`) and does not find: an old `/pilot-update` copied `pilot.py` alone."""
    here = os.path.dirname(os.path.abspath(__file__))
    found = {"pilot_checks.py": os.path.isfile(os.path.join(here, "pilot_checks.py")),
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
import pilot_checks  # noqa: E402  (the code checks and the formats, shipped next to this file)

# The model (assets/docs/pilot-process.md §2): levels, statuses per level, flags, and what no workflow does by itself.
LEVELS = ("epic", "story", "task")
STATUSES = ("to-plan", "planning", "planned", "ready", "building", "reviewing", "merged", "done", "wont-do")
LEVEL_STATUSES = {"epic": ("to-plan", "planning", "planned", "done", "wont-do"), "story": STATUSES,
                  "task": ("ready", "building", "reviewing", "merged", "done")}
# Transitions no workflow makes: a human dropping a ticket, or the script deriving a parent from its children.
EXTERNAL = (("status:to-plan", "status:wont-do"),
            ("status:planned", "status:building"), ("status:planned", "status:done"), ("status:building", "status:merged"))
SINKS = ("status:done", "status:wont-do")  # statuses nothing consumes
PERSONAS = ("pm", "architect", "techlead", "dev", "e2e", "qa", "designer")  # .claude/agents/pilot-<name>.md
STEP_KINDS = ("human-start", "human-gate", "human-optional", "agent", "validator", "judge", "check", "wait", "end")
OPEN_IF = ("delta-not-empty", "delta-not-empty-or-overcost", "blocked")  # when an optional human step opens


# ---- the workflows: assets/workflows/*.json (`.pilot/workflows/` in a project), expanded and checked here ----
def workflow_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "workflows"), os.path.join(here, os.pardir, "assets", "workflows")):
        if os.path.isdir(candidate):
            return os.path.normpath(candidate)
    raise Refused({"ok": False, "reason": "no-workflows", "hint": "run /pilot-update: .pilot/workflows/ is missing"})


def renumber(steps):
    """Display numbers: 1, 2, … and `5bis` for a step that is the alternative of the one before it."""
    n = 0
    for step in steps:
        if step.get("alt_of"):
            step["n"] = f"{n}bis"
        else:
            n += 1
            step["n"] = str(n)
    return steps


def patched(step, changes):
    """A step with `changes` applied: a field replaces, `on_fail` merges."""
    changes = copy.deepcopy(changes)
    if "on_fail" in changes:
        step["on_fail"] = {**step.get("on_fail", {}), **changes.pop("on_fail")}
    step.update(changes)
    return step


def fill(node, values, missing):
    """`node` with every `${name}` replaced by values[name]: a whole-string placeholder keeps the value's type, and a dict field
    whose placeholder is None disappears. A name with no value is added to `missing`."""
    if isinstance(node, str):
        whole = re.fullmatch(r"\$\{(\w+)\}", node)
        if whole:
            if whole[1] not in values:
                missing.add(whole[1])
            return copy.deepcopy(values.get(whole[1]))
        for name in re.findall(r"\$\{(\w+)\}", node):
            if name not in values:
                missing.add(name)
        return re.sub(r"\$\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), node)
    if isinstance(node, list):
        return [fill(item, values, missing) for item in node]
    if isinstance(node, dict):
        out = {}
        for key, item in node.items():
            value = fill(item, values, missing)
            if value is not None or not (isinstance(item, str) and re.fullmatch(r"\$\{\w+\}", item)):
                out[key] = value
        return out
    return node


def pattern_steps(definition, wid, params, patch, problems, drop=()):
    """The steps of a pattern with the workflow's params filled in (`id` is the workflow's), the steps it `drop`s removed and its `patch` applied by step id."""
    declared = definition.get("params", {})
    for sid in drop:
        if sid not in {s["id"] for s in definition["steps"]}:
            problems.append({"code": "unknown-anchor", "anchor": sid, "field": "drop"})
    kept = [s for s in definition["steps"] if s["id"] not in drop]
    used = set(re.findall(r"\$\{(\w+)\}", json.dumps(kept)))
    for name in sorted(set(params) - set(declared)):
        problems.append({"code": "unknown-parameter", "parameter": name})
    for name in sorted(n for n, d in declared.items() if "default" not in d and n not in params and n in used):
        problems.append({"code": "missing-parameter", "parameter": name})
    values = {"id": wid, **{n: d["default"] for n, d in declared.items() if "default" in d}, **params}
    steps = fill(copy.deepcopy(kept), values, set())
    for sid, changes in patch.items():
        step = next((s for s in steps if s["id"] == sid), None)
        if step is None:
            problems.append({"code": "unknown-anchor", "anchor": sid, "field": "patch"})
        else:
            patched(step, changes)
    return steps


def expand(raw, wid, patterns=None):
    """A workflow as the runner sees it. With a `pattern`, its own `steps` are added to the pattern's, each run after its `after` step
    (default: after the one before it, the first at the end); the pattern's steps it lists in `drop` are left out. `pattern`, `params`, `patch` and `drop` are consumed (the pattern's name stays as `built_on`); errors go in `_problems`."""
    wf, problems = copy.deepcopy(raw[wid]), []
    pattern, params, patch, drop = wf.pop("pattern", None), wf.pop("params", {}), wf.pop("patch", {}), wf.pop("drop", [])
    own = wf["steps"]
    steps = own
    if pattern is not None:
        definition = (patterns or {}).get(pattern)
        if definition is None:
            problems.append({"code": "unknown-pattern", "pattern": pattern})
        else:
            steps, anchor = pattern_steps(definition, wid, params, patch, problems, drop), None
            for step in own:
                anchor = step.pop("after", anchor if anchor is not None else steps[-1]["id"])
                at = next((i for i, s in enumerate(steps) if s["id"] == anchor), None)
                if at is None:
                    problems.append({"code": "unknown-anchor", "anchor": anchor, "step": step["id"]})
                    at = len(steps) - 1
                steps.insert(at + 1, step)
                anchor = step["id"]
    wf["steps"] = renumber(steps)
    if pattern is not None:
        wf["built_on"] = pattern  # the pattern's name, so a reader of the expanded form knows which skeleton it was built on
    if problems:
        wf["_problems"] = problems
    return wf


def workflow_steps(wfs, title_max=36):
    """What the dashboard's timeline needs of each workflow, from the expanded steps: {id: [{id, kind, agents, title}]}."""
    short = lambda text: text if len(text) <= title_max else text[:title_max - 1].rstrip() + "…"
    def row(s):
        out = {"id": s["id"], "kind": s["kind"], "agents": [a["persona"] for a in s.get("agents", [])], "title": short(s.get("title", ""))}
        if s.get("ask"):
            out["ask"] = s["ask"]  # the step that may ask a question, and the gate it opens
        return out
    return {wid: [row(s) for s in wfs[wid]["steps"]] for wid in sorted(wfs)}


def workflow_patterns(wfs):
    """The workflows built on a pattern: {id: pattern name} (the dashboard flags them, and links the pattern's page)."""
    return {wid: wfs[wid]["built_on"] for wid in sorted(wfs) if wfs[wid].get("built_on")}


def load_raw(directory=None):
    """The workflows as written ({id: data}) and the patterns they may use ({name: definition}, from `_patterns.json`)."""
    directory = directory or workflow_dir()
    raw, patterns = {}, {}
    for name in sorted(os.listdir(directory)):
        if name.endswith(".json"):
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                data = json.load(handle)
            if name == "_patterns.json":
                patterns = data
            else:
                raw[data["id"]] = data
    return raw, patterns


def load_workflows(directory=None):
    """Every workflow of the project, expanded: {id: workflow}."""
    raw, patterns = load_raw(directory)
    return {wid: expand(raw, wid, patterns) for wid in raw}


def pattern_problems(raw, patterns):
    """What is wrong with the patterns themselves: a placeholder no parameter declares, a parameter nothing uses, a pattern no workflow uses."""
    problems = []
    for name, definition in patterns.items():
        used = set(re.findall(r"\$\{(\w+)\}", json.dumps(definition["steps"])))
        declared = set(definition.get("params", {}))
        problems += [{"pattern": name, "code": "undeclared-placeholder", "parameter": p} for p in sorted(used - declared - {"id"})]
        problems += [{"pattern": name, "code": "unused-parameter", "parameter": p} for p in sorted(declared - used)]
        if not any(wf.get("pattern") == name for wf in raw.values()):
            problems.append({"pattern": name, "code": "unused-pattern"})
    return problems


def workflow_problems(wfs):
    """What is wrong with the workflows as data: structure, references, unknown personas, unimplemented checks, statuses that do not compose."""
    problems = []
    for wid, wf in wfs.items():
        ids = [s["id"] for s in wf["steps"]]

        def bad(code, step=None, **extra):
            problems.append({"workflow": wid, **({"step": step["id"]} if step else {}), "code": code, **extra})

        for prob in wf.get("_problems", []):
            problems.append({"workflow": wid, **prob})
        for dup in sorted({i for i in ids if ids.count(i) > 1}):
            bad("duplicate-step-id", id=dup)
        for step in wf["steps"]:
            if step.get("kind") not in STEP_KINDS:
                bad("unknown-kind", step, kind=step.get("kind"))
            for key in ("loop_to", "alt_of"):
                if step.get(key) and step[key] not in ids:
                    bad("unknown-target", step, field=key, target=step[key])
            targets = ([step["on_fail"]["to"]] if step.get("on_fail") else []) + [r["to"] for r in step.get("on_reject", [])]
            bad_targets = [t for t in targets if t not in ids]
            if bad_targets:
                bad("unknown-target", step, target=bad_targets[0])
            for agent in step.get("agents", []):
                if agent.get("persona") not in PERSONAS:
                    bad("unknown-persona", step, persona=agent.get("persona"))
            if step.get("on_fail") and step["on_fail"].get("then") not in ("gate", "wait"):
                bad("bad-on-fail-then", step, then=step["on_fail"].get("then"))
            if step.get("open_if") and step["open_if"] not in OPEN_IF:
                bad("unknown-open-if", step, open_if=step["open_if"])
            if step.get("ask"):
                asked = next((s for s in wf["steps"] if s["id"] == step["ask"]), None)
                if step["kind"] != "agent":
                    bad("ask-on-non-agent", step, kind=step["kind"])
                if asked is None:
                    bad("unknown-ask", step, target=step["ask"])
                elif asked["kind"] != "human-optional" or asked.get("open_if") != "blocked":
                    bad("ask-not-blocked-step", step, target=step["ask"])
            if step.get("condition") and step["kind"] != "wait":
                bad("condition-on-non-wait", step, kind=step["kind"])
            if step.get("condition") and step["condition"] not in CONDITIONS:
                bad("unknown-condition", step, condition=step["condition"])
            if step.get("only_if") and step["only_if"] not in CONDITIONS:
                bad("unknown-condition", step, condition=step["only_if"])
            if step.get("jump_only") and not any(step["id"] == r["to"] for x in wf["steps"] for r in x.get("on_reject", [])):
                bad("unreachable-jump-only", step)
            if step["kind"] == "check" and not step.get("check"):
                bad("check-without-id", step)
            if step["kind"] == "judge" and not step.get("questions"):
                bad("judge-without-questions", step)
            if step.get("check") and not step.get("action") and step["check"] not in CHECKS:
                bad("unimplemented-check", step, check=step["check"])
        asked = {s.get("ask") for s in wf["steps"]}
        for step in wf["steps"]:
            if step["kind"] == "human-optional" and step.get("open_if") == "blocked":
                if step["id"] not in asked:
                    bad("unasked-step", step)
                if not step.get("loop_to"):
                    bad("blocked-step-without-loop", step)
        if not any(s["kind"] == "end" for s in wf["steps"]):
            bad("no-end-step")
    return problems + composition_problems(wfs)


def wf_cfg(wfs, wid):
    """The claim/pool/resolve configuration of one workflow, from its contract (the `PHASES` of earlier versions)."""
    if wid not in wfs:
        raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(wfs)})
    c = wfs[wid].get("contract") or {}
    status = lambda name: f"status:{name}" if name else None
    return {"fresh": status((c.get("consumes") or [None])[0]), "inprog": status(c.get("claims")), "reclaim": None,
            "gate": bool(c.get("gate")), "containers": set(c.get("containers", ())),
            "resumable": {status(n) for n in c.get("resumable", ())}}


def workflow_contract(wfs, wid):
    """One workflow's contract: the statuses it consumes, the one it claims into, the ones it produces."""
    if wid not in wfs:
        raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(wfs)})
    c = wfs[wid].get("contract") or {}
    pre = lambda names: sorted(f"status:{n}" for n in names or ())
    return {"ok": True, "workflow": wid, "consumes": pre(set(c.get("consumes", ())) | set(c.get("resumable", ()))),
            "claims": f"status:{c['claims']}" if c.get("claims") else None, "produces": pre(c.get("produces"))}


def composition_problems(wfs):
    """The chain as the composition of the contracts: every status has a producer and a consumer, a sink apart."""
    known = {f"status:{s}" for s in STATUSES}
    produced = {b for _a, b in EXTERNAL}
    consumed = {a for a, _b in EXTERNAL}
    for wid in wfs:
        c = workflow_contract(wfs, wid)
        produced |= set(c["produces"]) | ({c["claims"]} if c["claims"] else set())
        consumed |= set(c["consumes"]) | ({c["claims"]} if c["claims"] else set())
    problems = [{"status": st, "code": "no-producer"} for st in sorted(known - produced)]
    problems += [{"status": st, "code": "no-consumer"} for st in sorted(known - consumed - set(SINKS))]
    problems += [{"status": st, "code": "unknown-status"} for st in sorted((produced | consumed) - known)]
    return problems


def transition_allowed(wfs, current, new):
    """Whether some contract admits `current` -> `new` (a workflow that consumes or claims `current` and produces or claims
    `new`, or a closing or derivation). Creation (no status yet), no change and clearing the status are always fine."""
    if not current or current == new or new == "status:none" or (current, new) in EXTERNAL:
        return True
    for wid in wfs:
        c = workflow_contract(wfs, wid)
        if current in c["consumes"] + [c["claims"]] and new in c["produces"] + [c["claims"]]:
            return True
    return False


def required_labels(wfs=None):
    return set(LABELS) | {f"run:{w}" for w in (wfs if wfs is not None else load_workflows())}


CHECKS = pilot_checks.CHECKS  # check id -> function(Ctx) -> problems: one per `check` step of the workflows
CONDITIONS = pilot_checks.CONDITIONS  # condition id -> function(Ctx) -> problems: what a `wait` step's `condition` waits for


# What a v5 label becomes (`labels migrate`); a label with no entry has no equivalent and is reported.
STATUS_MIGRATION = {"draft": "to-plan", "forming": "to-plan", "backlog": "to-plan", "in-spec": "planning", "dev-ready": "ready", "in-dev": "building",
                    "review-ready": "reviewing", "in-review": "reviewing", "changes-requested": "reviewing", "approved": "reviewing",
                    "split": "planned", "qa": "merged", "in-qa": "merged", "done": "done", "wont-do": "wont-do"}
TYPE_MIGRATION = {"type:bug": ("type:tech", "fix"), "type:e2e": ("type:tech", None)}


# name -> (color, description): the one list of PILOT labels (`pilot.py labels sync` creates them)
LABELS = {
    "type:feature": ("1D76DB", "PILOT: a ticket that changes what the product does; validated by the PM, run by human F"),
    "type:tech": ("0E8A16", "PILOT: a technical need; run by human T"),
    "level:epic": ("5319E7", "PILOT: groups stories a human wants designed together; never built itself"),
    "level:story": ("BFD4F2", "PILOT: one or more wiki entries that go together; built as is, or split into tasks"),
    "level:task": ("C2C2C2", "PILOT: a technical split of a story, only when the code checks say it does not fit"),
    "priority:P0": ("B60205", "PILOT: highest priority"),
    "priority:P1": ("D93F0B", "PILOT: medium priority"),
    "priority:P2": ("FBCA04", "PILOT: lowest priority"),
    "status:to-plan": ("BFD4F2", "PILOT: ready for the plan workflow"),
    "status:planning": ("C5DEF5", "PILOT: the plan workflow has claimed it"),
    "status:planned": ("D4C5F9", "PILOT: split into tasks; follows them"),
    "status:ready": ("BFD4F2", "PILOT: designed, ready for the build workflow"),
    "status:building": ("C5DEF5", "PILOT: the build workflow has claimed it"),
    "status:reviewing": ("FBCA04", "PILOT: implemented, being reviewed and checked before the merge"),
    "status:merged": ("0E8A16", "PILOT: merged on main, waits for the Recette"),
    "status:done": ("0E8A16", "PILOT: the Recette passed"),
    "status:wont-do": ("E4E669", "PILOT: decided not to build it"),
    "needs-human": ("B60205", "PILOT: a run waits for a human (a GitHub-side signal mirroring its record: the answer is given in a session)"),
    "on-hold": ("C2C2C2", "PILOT: deliberately paused; in no pool"),
    "can-resume": ("0E8A16", "PILOT: a human's signal that an interrupted run is safe to continue"),
    "auto-merge": ("0E8A16", "PILOT: decided at plan time: safe to merge without the build's final human gate"),
    "express": ("D93F0B", "PILOT: made by the express workflow; provisional documents await their catch-up"),
    "fix": ("F9D0C4", "PILOT: a correction ticket made by a Recette"),
    "gap": ("F9D0C4", "PILOT: depends on a ticket whose Recette is in gap"),
    "legacy": ("BDBDBD", "PILOT: could not be migrated automatically; outside every workflow and the cockpit; handled by hand, remove this label to bring it back"),
}

PRIORITY = {"priority:P0": 0, "priority:P1": 1, "priority:P2": 2}
NO_PRIORITY = 9
FLAGS = ("on-hold",)
LEGACY_HINT = "handled by hand; remove the `legacy` label to bring it back"
def split_csv(text):
    return [x.strip() for x in text.split(",") if x.strip()]


DEPENDS_RE = re.compile(r"Depends on #(\d+)")
BLOCKS_RE = re.compile(r"Blocks #(\d+)")
PROTO_MAX_BYTES = 1_000_000   # one mockup, all parts together
PROTO_PART_BYTES = 200_000     # a database document is capped at 256 KiB
PROTO_FORBIDDEN = pilot_checks.PROTO_FORBIDDEN
REMOTE_RE = re.compile(r"(?:github\.com[:/]|/git/)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
STATE_PATH = os.path.join(".pilot", "state.json")
WIKI_DIR, ARCH_DIR = pilot_checks.INDEX_ROOTS
# The optional modules a project turns on in .pilot/state.json (`modules`): the skills each owns, the modules
# it needs, the command that turns it on at first use (`use`) and the folder (if any) `doctor` expects.
MODULES = {
    "wiki": {"skills": ["pilot-wiki", "pilot-need"], "requires": [],
             "use": "/pilot-functional-frame", "dir": WIKI_DIR},
    "architecture": {"skills": ["pilot-architecture", "pilot-technical-frame"], "requires": [], "use": "/pilot-technical-frame",
                     "dir": ARCH_DIR},
    "dashboard": {"skills": ["pilot-dashboard"], "requires": [], "use": "/pilot-dashboard"},
    "design": {"skills": ["pilot-design-system"], "requires": ["dashboard"], "use": "/pilot-design-system"},
    "proto": {"skills": ["pilot-proto"], "requires": ["dashboard"], "use": "/pilot-proto"},
}
WIKI_SNAPSHOT_MAX_BYTES = 240_000  # a database document holds at most 256 KiB
RUN_TEXT_MAX = 300  # a text of a run row in the snapshot (question, branch, reason)
WIKI_STATUSES = ("proposed", "specified", "implemented", "provisional")  # the only ones a file holds
OKF_VERSION = "0.2"  # the Open Knowledge Format the wiki follows (https://github.com/GoogleCloudPlatform/open-knowledge-format)
WIKI_RESERVED = (pilot_checks.INDEX_NAME, "log.md")  # OKF: never concept files
WIKI_OKF_STATUS = {"proposed": "draft", "specified": "draft", "implemented": "stable", "provisional": "draft"}
WIKI_VERIFIER = "process:pilot-wiki"
WIKI_VERIFIERS = ("process:pilot-wiki", "process:pilot-dev", "process:pilot-qa")  # who verified: a lint, a Dev PR, a QA run
WIKI_DEFAULT_TYPE = "Behavior"
WIKI_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
WIKI_IN_DEV = ("status:building",)
WIKI_IN_REVIEW = ("status:reviewing",)
WIKI_IN_QA = ("status:merged",)  # merged, waiting for the Recette
WIKI_PRE_DEV = ("status:to-plan", "status:planning", "status:planned", "status:ready")


class GhError(Exception):
    pass


def read_modules(path=STATE_PATH):
    """The project's optional modules, from `.pilot/state.json`: {"wiki": True, ...}; {} when the file
    or the field is absent (a project from before modules has none enabled)."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    modules = data.get("modules") if isinstance(data, dict) else None
    return {k: bool(v) for k, v in modules.items()} if isinstance(modules, dict) else {}


DEFAULT_LANGUAGE = "en"
# a few of the commonest function words per language: enough to tell which of the two a paragraph is written in
LANG_WORDS = {
    "en": frozenset("the of and to in is are for with that this on be as by it from at or an not can when each".split()),
    "fr": frozenset("le la les des du de et en est un une pour avec que qui dans sur par au aux ce cette ne pas ou chaque quand".split()),
}


STATE_KEYS = ("pilotInitialized", "pilotInitializedAt", "pilotVersion", "modules", "dashboardUrl",
              "repo")  # written by init/update/dashboard, besides CONFIG_KEYS; any other key is reported by `doctor` as obsolete
CONFIG_KEYS = ("projectName", "language", "dashboardUrl", "commands", "scopes", "threshold", "executant", "gate")  # what `config` may write
COMMAND_KEYS = ("test", "rules", "e2e", "mutation", "coverage", "build", "a11y", "render", "version")  # the project's own commands the checks read results from


def config_value(key, path=STATE_PATH):
    """A dotted key of `.pilot/state.json` (`commands.test`), or None."""
    try:
        with open(path, encoding="utf-8") as handle:
            node = json.load(handle)
    except (OSError, ValueError):
        return None
    for part in key.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def config_set(key, value, path=STATE_PATH):
    """Write one dotted key of `.pilot/state.json`, leaving everything else alone. `commands.<name>` takes a shell command."""
    head, _, tail = key.partition(".")
    if head not in CONFIG_KEYS or (head == "commands" and tail not in COMMAND_KEYS):
        raise Refused({"ok": False, "reason": "unknown-key", "allowed": list(CONFIG_KEYS), "commands": list(COMMAND_KEYS)})
    if head == "gate" and (tail != "build" or value not in pilot_checks.GATE_BUILD):
        raise Refused({"ok": False, "reason": "bad-value", "key": key, "allowed": {"gate.build": list(pilot_checks.GATE_BUILD)}})
    if head == "executant" and value not in ("ai", "human"):
        raise Refused({"ok": False, "reason": "bad-value", "key": head, "allowed": ["ai", "human"]})
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if tail:
        data.setdefault(head, {})[tail] = value
    else:
        data[head] = value
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"ok": True, "key": key, "value": value}


def read_language(path=STATE_PATH):
    """The language of the project's wiki and architecture text, from `.pilot/state.json` (`language`, an ISO code such as
    "fr"); English when the file or the field is absent."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return DEFAULT_LANGUAGE
    value = data.get("language") if isinstance(data, dict) else None
    return value.strip().lower() if isinstance(value, str) and value.strip() else DEFAULT_LANGUAGE


def detect_language(text):
    """`en` or `fr` when the text clearly is one of them, else None (too short, mixed, or another language)."""
    words = re.findall(r"[a-zà-ÿ]+", text.lower())
    scores = {lang: sum(1 for w in words if w in vocab) for lang, vocab in LANG_WORDS.items()}
    best, other = sorted(scores, key=scores.get, reverse=True)
    if scores[best] >= 4 and scores[best] > 2 * scores[other]:
        return best
    return None


def module_registry(modules):
    """Every known module with whether it is on, what it needs, its skills and its first-use command."""
    return {name: {"enabled": bool(modules.get(name)), "requires": meta["requires"], "skills": meta["skills"],
                   "use": meta["use"]} for name, meta in MODULES.items()}


def state_modules(path=STATE_PATH):
    """The `modules` field of `.pilot/state.json` as it stands, or None when the file or the field is absent
    (a project from before modules: the dashboard then shows every tab)."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    modules = data.get("modules") if isinstance(data, dict) else None
    return {k: bool(v) for k, v in modules.items()} if isinstance(modules, dict) else None


def set_module(name, enabled, path=STATE_PATH, with_requires=False):
    """Turn a module on or off in `.pilot/state.json`, leaving every other field alone. Turning one on needs
    the modules it requires to be on (`with_requires` turns them on too); turning one off is refused while an
    enabled module requires it."""
    if name not in MODULES:
        raise Refused({"ok": False, "reason": "unknown-module", "expected": list(MODULES)})
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise Refused({"ok": False, "reason": "no-state", "hint": "run /pilot-init"})
    modules = data.get("modules") if isinstance(data.get("modules"), dict) else {}
    if enabled:
        pending, missing = [name], []
        while pending:
            for needed in MODULES[pending.pop()]["requires"]:
                if not modules.get(needed) and needed not in missing:
                    missing.append(needed)
                    pending.append(needed)
        if missing and not with_requires:
            raise Refused({"ok": False, "reason": "requires", "missing": missing,
                           "hint": "--with-requires turns them on too"})
        for needed in missing:
            modules[needed] = True
    else:
        by = [n for n, meta in MODULES.items() if modules.get(n) and name in meta["requires"]]
        if by:
            raise Refused({"ok": False, "reason": "required-by", "by": by})
    modules[name] = bool(enabled)
    data["modules"] = modules
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return {"ok": True, "modules": {k: bool(v) for k, v in modules.items()}}


class GhClient:
    def __init__(self, repo):
        self.repo = repo
        self._me = None

    def _run(self, path, params=None, method="GET", body=None):
        cmd = ["gh", "api", "-X", method, path]
        if body is not None:
            cmd += ["--input", "-"]
        for key, value in (params or {}).items():
            cmd += ["-f", f"{key}={value}"]
        proc = subprocess.run(
            cmd, input=json.dumps(body) if body is not None else None,
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise GhError((proc.stderr or proc.stdout).strip())
        return proc.stdout

    def _pages(self, path, params=None, per_page=100, max_pages=50):
        """All items of a list endpoint. Pages are requested by number: `gh --paginate` follows
        links that use numeric repository ids, which Claude Code sessions' proxy refuses."""
        out = []
        for page in range(1, max_pages + 1):
            data = json.loads(self._run(path, {**(params or {}), "per_page": per_page, "page": page}))
            out.extend(data)
            if len(data) < per_page:
                break
        return out

    def issues_with_label(self, label):
        items = self._pages(f"repos/{self.repo}/issues", {"state": "open", "labels": label})
        return [i for i in items if "pull_request" not in i]

    def open_issues(self):
        items = self._pages(f"repos/{self.repo}/issues", {"state": "open"})
        return [i for i in items if "pull_request" not in i]

    def open_pulls(self):
        return self._pages(f"repos/{self.repo}/pulls", {"state": "open"})

    def closed_pulls(self):
        """The last 200 closed PRs (a merged one carries `merged_at`)."""
        return self._pages(f"repos/{self.repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"}, max_pages=2)

    def pull_files(self, number):
        """The paths a PR changes (the first 300)."""
        return [f["filename"] for f in self._pages(f"repos/{self.repo}/pulls/{number}/files", max_pages=3)]

    def closed_with_label(self, label):
        items = self._pages(f"repos/{self.repo}/issues", {"state": "closed", "labels": label})
        return [i for i in items if "pull_request" not in i]

    def get_issue(self, number):
        """The raw issue (a PR carries a `pull_request` key), or None when it doesn't exist."""
        try:
            return json.loads(self._run(f"repos/{self.repo}/issues/{number}"))
        except GhError as err:
            if "404" in str(err) or "Not Found" in str(err):
                return None
            raise

    def is_open(self, number):
        """True while the issue still blocks what depends on it, False once it is closed or merged/done/wont-do (a merged ticket stays
        open until its Recette), None when it can't be read."""
        try:
            issue = self.get_issue(number)
        except (GhError, ValueError):
            return None
        if issue is None:
            return None
        names = {l["name"] if isinstance(l, dict) else l for l in issue.get("labels", [])}
        return issue.get("state") == "open" and not names & {"status:merged", "status:done", "status:wont-do"}

    def comments(self, number):
        return [c.get("body") or "" for c in self._pages(f"repos/{self.repo}/issues/{number}/comments")]

    def sub_issues(self, number):
        return self._pages(f"repos/{self.repo}/issues/{number}/sub_issues")

    def issue_events(self, number):
        """The ticket's label events (`labeled`/`unlabeled`), oldest first."""
        items = self._pages(f"repos/{self.repo}/issues/{number}/events", max_pages=5)
        return [e for e in items if e.get("event") in ("labeled", "unlabeled")]

    def repo_info(self):
        return json.loads(self._run(f"repos/{self.repo}"))

    def label_names(self):
        return {l["name"] for l in self._pages(f"repos/{self.repo}/labels")}

    def me(self):
        if self._me is None:
            self._me = json.loads(self._run("user"))["login"]
        return self._me

    def patch_issue(self, number, body):
        return json.loads(self._run(f"repos/{self.repo}/issues/{number}", method="PATCH", body=body))

    def post_comment(self, number, text):
        self._run(f"repos/{self.repo}/issues/{number}/comments", method="POST", body={"body": text})

    def comment_items(self, number):
        return [{"id": c["id"], "body": c.get("body") or ""} for c in self._pages(f"repos/{self.repo}/issues/{number}/comments")]

    def patch_comment(self, comment_id, text):
        self._run(f"repos/{self.repo}/issues/comments/{comment_id}", method="PATCH", body={"body": text})

    def create_issue(self, title, body, labels, assignees):
        return json.loads(self._run(f"repos/{self.repo}/issues", method="POST",
                                    body={"title": title, "body": body, "labels": labels, "assignees": assignees}))

    def create_pull(self, title, body, head, base):
        return json.loads(self._run(f"repos/{self.repo}/pulls", method="POST", body={"title": title, "body": body, "head": head, "base": base}))

    def get_pull(self, number):
        return json.loads(self._run(f"repos/{self.repo}/pulls/{number}"))

    def check_runs(self, sha):
        """The check runs of a commit (the CI): [{name, status, conclusion}]."""
        items = json.loads(self._run(f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100")).get("check_runs", [])
        return [{"name": c["name"], "status": c["status"], "conclusion": c.get("conclusion")} for c in items]

    def merge_pull(self, number, method):
        return json.loads(self._run(f"repos/{self.repo}/pulls/{number}/merge", method="PUT", body={"merge_method": method}))

    def add_sub_issue(self, parent, child_id):
        self._run(f"repos/{self.repo}/issues/{parent}/sub_issues", method="POST", body={"sub_issue_id": child_id})

    def upsert_label(self, name, color, description, exists):
        body = {"color": color, "description": description[:100]}
        if exists:
            self._run(f"repos/{self.repo}/labels/{name}", method="PATCH", body=body)
        else:
            self._run(f"repos/{self.repo}/labels", method="POST", body={"name": name, **body})


def stage_history(events, labels):
    """What the dashboard's work view needs of a ticket's label events: `h`, the statuses it went through
    with the time it entered each (`[[status, at], ...]`, a repeated status dropped)."""
    history = []
    for e in sorted(events, key=lambda e: str(e.get("created_at", ""))):
        name = str((e.get("label") or {}).get("name", ""))
        at = str(e.get("created_at", ""))
        if e.get("event") == "labeled" and name.startswith("status:"):
            status = name[len("status:"):]
            if not history or history[-1][0] != status:
                history.append([status, at])
    out = {}
    current = next((l[len("status:"):] for l in labels if l.startswith("status:")), "")
    if not history or history[-1][0] != current:  # a history that does not end on the current status is incomplete (events cap): nothing of it is trusted
        return out
    out["h"] = history
    return out


LEGACY_CLOSE_RE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)[ \t]*:?[ \t]*#(\d+)", re.I)  # read by `reconcile` only: a PR open before the `Ticket:` line replaced `Closes #N`
UNTICKETED_LIMIT = 10  # merged PRs `doctor` looks at for code merged outside the workflow
DOC_PATHS = ("wiki/", "architecture/", "docs/", ".pilot/", ".claude/skills/pilot-", ".claude/agents/pilot-")  # a PR changing only these (or any .md) is documentation
TICKET_RE = re.compile(r"^[ \t]*Ticket:[ \t]*#(\d+)", re.M)  # the PR body line that names its ticket; never a GitHub closing keyword: the ticket closes at `done`


def trailing_number(url):
    tail = str(url or "").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def normalize(raw):
    return {
        "number": raw["number"],
        "title": raw.get("title", ""),
        "state": str(raw.get("state", "open")).lower(),
        "labels": {(l["name"] if isinstance(l, dict) else l) for l in raw.get("labels", [])},
        "assignees": [a["login"] for a in raw.get("assignees", [])],
        "body": raw.get("body") or "",
        "created_at": raw.get("created_at", ""),
        "is_pr": "pull_request" in raw,
        "parent": trailing_number(raw.get("parent_issue_url")),
    }


def status_of(labels):
    return next((l for l in sorted(labels) if l.startswith("status:")), "")


def priority_rank(labels):
    return min((PRIORITY[l] for l in labels if l in PRIORITY), default=NO_PRIORITY)


def public(issue, **extra):
    prio = next((l for l in sorted(issue["labels"]) if l in PRIORITY), "")
    out = {"number": issue["number"], "title": issue["title"],
           "status": status_of(issue["labels"]), "priority": prio}
    out.update(extra)
    return out


def entry_hash(entry):
    """What a flow run remembers of an entry: a short hash of its title and prose, so a later change is seen."""
    return hashlib.sha256((entry["title"] + "\n" + entry["text"]).encode("utf-8")).hexdigest()[:12]


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


HUMAN_WAITS = {"human-gate": "gate", "human-start": "input", "human-optional": "discussion"}  # step kind -> what the run awaits there


# ---- ADAPTER:START -- execution-environment adapter ----------------------------------------------------------------
# How this process identifies itself. Replace or extend it for another runner (CI, another agent host): one more function in
# SESSION_ADAPTERS. Nothing outside this block may read a session's `kind`: the run machinery never branches on the mode
# (`lint_pilot.py` checks it); the session block it fills is informational and decides nothing.
def _adapter_github_actions(env):
    if env.get("GITHUB_ACTIONS") != "true":
        return None
    rid, repo = env.get("GITHUB_RUN_ID") or None, env.get("GITHUB_REPOSITORY")
    server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    return {"kind": "ci", "id": rid, "url": f"{server}/{repo}/actions/runs/{rid}" if rid and repo else None,
            "who": env.get("GITHUB_ACTOR") or None}


def _adapter_claude_code_remote(env):
    remote = env.get("CLAUDE_CODE_REMOTE_SESSION_ID") or ""
    if remote.startswith("cse_") and len(remote) > 4:
        return {"kind": "session", "id": remote, "url": "https://claude.ai/code/session_" + remote[4:], "who": None}
    return None


def _adapter_claude_code_local(env):
    if env.get("CLAUDE_CODE_SESSION_ID"):
        return {"kind": "session", "id": env["CLAUDE_CODE_SESSION_ID"], "url": None, "who": None}  # a local CLI session has no web URL
    return None


SESSION_ADAPTERS = (_adapter_github_actions, _adapter_claude_code_remote, _adapter_claude_code_local)  # the first that answers wins


def session_info(environ=None, session_id=None, session_url=None):
    """Who is running this call, from the environment alone: {kind: ci|session|unknown, id, url, who} (`who` is only known to
    some adapters; the caller completes it with the GitHub login). Explicit `session_id`/`session_url` win over the environment.
    Never reads an email, an account or an organization."""
    env = os.environ if environ is None else environ
    info = next((got for got in (adapter(env) for adapter in SESSION_ADAPTERS) if got), None) \
        or {"kind": "unknown", "id": None, "url": None, "who": None}
    if session_id or session_url:
        info["kind"] = "session" if info["kind"] == "unknown" else info["kind"]
        info["id"], info["url"] = session_id or info["id"], session_url or info["url"]
    return info
# ---- ADAPTER:END ---------------------------------------------------------------------------------------------------


SNAPSHOT_MAX_BYTES = 240_000  # a database document holds at most 256 KiB


class Refused(Exception):
    """A precondition failed: the JSON payload explains, exit status 1."""

    def __init__(self, payload):
        super().__init__(payload.get("reason", "refused"))
        self.payload = payload


def git(*args, env=None, check=False):
    """One git call in the working directory; `check` raises a Refused naming the failed command."""
    done = subprocess.run(["git", *args], capture_output=True, text=True, env={**os.environ, **(env or {})})
    if check and done.returncode:
        raise Refused({"ok": False, "reason": "git-failed", "command": "git " + " ".join(args[:2]), "error": done.stderr.strip()[-300:]})
    return done


def git_out(*args, env=None, check=False):
    return git(*args, env=env, check=check).stdout.strip()


def git_identity():
    """An author for a commit PILOT makes, only when the project has none configured."""
    if git_out("config", "user.email"):
        return {}
    return {"GIT_AUTHOR_NAME": "pilot", "GIT_AUTHOR_EMAIL": "pilot@localhost", "GIT_COMMITTER_NAME": "pilot", "GIT_COMMITTER_EMAIL": "pilot@localhost"}


def step_following(record, steps, i):
    """The index of the step after `i` (an alternative the executant does not take is skipped; so is a human-optional step that only a
    `blocked` result opens, and a step with `jump_only`, which only a `reject` jump reaches)."""
    def following(i):
        j = i + 1
        if j + 1 < len(steps) and steps[j + 1].get("alt_of") == steps[j]["id"]:  # entering alternatives: one runs
            return j + 1 if record["data"].get("executant") == "human" else j
        if j < len(steps) and steps[j].get("alt_of") == steps[i]["id"]:  # leaving the first alternative: skip the other
            return j + 1
        return j
    target = following(i)
    while target < len(steps) and (steps[target].get("jump_only") or steps[target]["kind"] == "human-optional" and steps[target].get("open_if") == "blocked"):
        target = following(target)
    return target


class Machine:
    def __init__(self, gh, workflows=None, state_path=STATE_PATH, environ=None):
        self.gh = gh
        self.state_path = state_path
        self.environ = environ  # None: the process environment (`session_info`)
        self.wfs = workflows if workflows is not None else load_workflows()
        self._open = {}
        self._parent_bodies = {}

    def _cfg(self, workflow):
        cfg = wf_cfg(self.wfs, workflow)
        if not cfg["inprog"]:
            raise Refused({"ok": False, "reason": "workflow-claims-no-ticket", "workflow": workflow})
        return cfg

    # ---- shared checks -------------------------------------------------------------------
    def open_state(self, number):
        if number not in self._open:
            self._open[number] = self.gh.is_open(number)
        return self._open[number]

    def split_story_body(self, number):
        """(the raw parent, None when it cannot be read; its body when it is a `level:story`, else '' — an Epic's line is not inherited)."""
        if number not in self._parent_bodies:
            try:
                found = self.gh.get_issue(number)
            except (GhError, ValueError):
                found = None
            names = [l["name"] if isinstance(l, dict) else l for l in (found or {}).get("labels", [])]
            self._parent_bodies[number] = (found, (found.get("body") or "") if found and "level:story" in names else "")
        return self._parent_bodies[number]

    def blocking_dependencies(self, issue):
        """Open (or unreadable) 'Depends on #N' references in the issue body, and in its parent story's: a split story keeps
        the line its own spec recorded and its tasks inherit it. A parent that cannot be read counts as open."""
        body, unreadable = issue["body"], []
        if issue.get("parent"):
            found, parent_text = self.split_story_body(issue["parent"])
            if found is None:
                unreadable.append(issue["parent"])
            body += "\n" + parent_text
        return sorted({int(m) for m in DEPENDS_RE.findall(body) if self.open_state(int(m)) is not False} | set(unreadable))

    def blocks_open_ticket(self, issue):
        """True when a 'Blocks #M' comment on this issue points at a still-open M."""
        for body in self.gh.comments(issue["number"]):
            for m in BLOCKS_RE.findall(body):
                if self.open_state(int(m)) is True:
                    return True
        return False

    # ---- pool ----------------------------------------------------------------------------
    def pool(self, phase, limit, only=None):
        cfg = self._cfg(phase)
        candidates, excluded, raws = [], [], {}

        def reject(issue, reason, **extra):
            excluded.append(public(issue, reason=reason, **extra))

        def consider(issue, pool):
            if "legacy" in issue["labels"]:
                return reject(issue, "legacy")
            for flag in FLAGS:
                if flag in issue["labels"]:
                    return reject(issue, flag)
            deps = self.blocking_dependencies(issue)
            if deps:
                return reject(issue, "depends-on-open", depends_on=deps)
            candidates.append(dict(issue, pool=pool))

        def raw_issues(label):
            found = [i for i in self.gh.issues_with_label(label) if only is None or i["number"] in only]
            raws.update({i["number"]: i for i in found})
            return found

        for raw in raw_issues(cfg["fresh"]):
            issue = normalize(raw)
            if issue["assignees"]:
                reject(issue, "assigned")
            else:
                consider(issue, "fresh")
        for raw in raw_issues(cfg["inprog"]):
            issue = normalize(raw)
            if "can-resume" in issue["labels"] or "legacy" in issue["labels"]:
                consider(issue, "resumable")  # a `legacy` ticket is rejected there with its own reason
            else:
                reject(issue, "in-progress-without-can-resume")
        if cfg["reclaim"]:
            for raw in raw_issues(cfg["reclaim"]):
                consider(normalize(raw), "reclaimable")

        candidates.sort(key=lambda c: (priority_rank(c["labels"]), c["created_at"]))
        if candidates:
            top = priority_rank(candidates[0]["labels"])
            tier = [c for c in candidates if priority_rank(c["labels"]) == top]
            for c in tier:
                c["blocks"] = self.blocks_open_ticket(c)
            tier.sort(key=lambda c: (not c["blocks"], c["created_at"]))
            candidates = tier + [c for c in candidates if priority_rank(c["labels"]) != top]

        shown = [public(c, pool=c["pool"], created_at=c["created_at"],
                        blocks_open_ticket=c.get("blocks")) for c in candidates]
        if shown and only is None:  # the pick is resolved here, from what was listed: the caller acts on `action` at once
            checked = self.resolve_raw(phase, shown[0]["number"], False, raws[shown[0]["number"]])
            shown[0] = {**shown[0], "action": checked["action"], **({"reason": checked["reason"]} if "reason" in checked else {})}
        return {"pick": shown[0] if shown else None, "candidates": shown[:limit],
                "candidate_count": len(shown),
                "excluded": sorted(excluded, key=lambda e: e["number"])}

    # ---- resolve -------------------------------------------------------------------------
    def open_tree(self, number):
        """Open tickets under an Epic/split story, at most two hops (epic -> story -> task)."""
        found = []
        for child in self.gh.sub_issues(number):
            if child.get("state") != "open":
                continue
            found.append(child["number"])
            labels = normalize(child)["labels"]
            if "status:planned" in labels:
                found += [g["number"] for g in self.gh.sub_issues(child["number"])
                          if g.get("state") == "open"]
        return found

    def resolve(self, phase, number, resume=False):
        self._cfg(phase)
        return self.resolve_raw(phase, number, resume, self.gh.get_issue(number))

    def resolve_raw(self, phase, number, resume, raw):
        return self._resolve(phase, number, resume, raw)

    def _resolve(self, phase, number, resume, raw):
        cfg = self._cfg(phase)
        if raw is None:
            return {"action": "stop", "reason": "not-found", "issue": number}
        issue = normalize(raw)
        labels, status = issue["labels"], status_of(issue["labels"])
        base = {"issue": number, "status": status}
        if issue["state"] != "open":
            return {"action": "stop", "reason": "closed", **base}
        if issue["is_pr"]:
            return {"action": "manual", "reason": "pr-number", **base}
        if "legacy" in labels:
            return {"action": "stop", "reason": "legacy", "hint": LEGACY_HINT, **base}
        if status and status[len("status:"):] not in STATUSES:
            return {"action": "stop", "reason": "legacy-status", "hint": "a pre-v6 status label: run `pilot.py labels migrate`", **base}
        if not resume:
            kind = ("epic" if "level:epic" in labels else
                    "planned" if "level:story" in labels and status == "status:planned" else None)
            if kind in cfg["containers"]:
                tree = self.open_tree(number)
                if tree:
                    found = self.pool(phase, 5, only=set(tree))
                    return {"action": "descend", "via": number, "pick": found["pick"],
                            "candidate_count": found["candidate_count"]}
        flags = sorted(f for f in FLAGS if f in labels)
        assigned = issue["assignees"]
        if resume:
            if status in cfg["resumable"] and assigned and not flags:
                return {"action": "resume-orphaned", **base}
            return {"action": "stop", "reason": "resume-mismatch", "flags": flags,
                    "assignees": assigned, **base}
        if flags:
            return {"action": "stop", "reason": "flagged", "flags": flags, **base}
        if status == cfg["inprog"]:
            if "can-resume" in labels:
                return {"action": "resume-cleared", **base}
            if assigned:
                return {"action": "ask-resume", "assignees": assigned, **base}
            return {"action": "stop", "reason": "in-progress-unassigned",
                    "hint": "no assignee and no can-resume: a human adds can-resume to hand it to a sweep, or sets the status back", **base}
        if cfg["reclaim"] and status == cfg["reclaim"]:
            return {"action": "reclaim", **base}
        if status == cfg["fresh"]:
            if assigned:
                return {"action": "stop", "reason": "assigned", "assignees": assigned, **base}
            if cfg["gate"]:
                deps = self.blocking_dependencies(issue)
                if deps:
                    return {"action": "stop", "reason": "depends-on-open", "depends_on": deps, **base}
            return {"action": "claim-fresh", **base}
        return {"action": "stop", "reason": "wrong-status", **base}

    # ---- preflight -----------------------------------------------------------------------
    def unticketed_merges(self, default_branch=None, limit=UNTICKETED_LIMIT):
        """Among the last `limit` PRs merged into the default branch (ticketed ones count toward the window), those with no `Ticket: #N` line that
        change more than documentation (`DOC_PATHS`): code that reached the default branch outside the workflow. A PR whose files cannot be read is listed."""
        merged = sorted((pr for pr in self.gh.closed_pulls() if pr.get("merged_at")
                         and (not default_branch or (pr.get("base") or {}).get("ref", default_branch) == default_branch)),
                        key=lambda pr: pr["merged_at"], reverse=True)[:limit]
        found = []
        for pr in merged:
            if TICKET_RE.search(pr.get("body") or "") or LEGACY_CLOSE_RE.search(pr.get("body") or ""):
                continue
            try:
                files = self.gh.pull_files(pr["number"])
            except (GhError, ValueError):
                files = None
            if files is None or not all(f.startswith(DOC_PATHS) or f.endswith(".md") for f in files):
                found.append(pr["number"])
        return sorted(found)

    def doctor(self, wiki_dir=WIKI_DIR, modules=None):
        """Cheap checks that the other commands can work here; changes nothing.

        Cannot prove a write will be allowed (a session may restrict writes that the GitHub
        account itself could make); it checks what the account and the repo say.
        """
        checks = []

        def check(name, ok, detail=""):
            checks.append({"name": name, "ok": bool(ok), "detail": detail})
            return bool(ok)

        check("python>=3.8", sys.version_info >= (3, 8), sys.version.split()[0])
        login = None
        try:
            login = self.gh.me()
            check("github-api", True, f"authenticated as {login}")
        except (GhError, ValueError, FileNotFoundError, KeyError) as err:
            check("github-api", False, str(err) or "gh CLI not found, or `gh api user` fails (`gh auth status` can be wrong behind a token-swapping proxy: check `gh api user`)")
        if login:
            try:
                info = self.gh.repo_info()
                check("repo-readable", True, info.get("full_name", ""))
                perms = info.get("permissions") or {}
                check("repo-write-permission", perms.get("push") or perms.get("admin"),
                      "the account can push (a session may still restrict writes)"
                      if perms.get("push") or perms.get("admin")
                      else "read-only access: claim/set would be refused")
                missing = sorted(required_labels(self.wfs) - self.gh.label_names())
                check("pilot-labels", not missing,
                      "all present" if not missing else
                      f"{len(missing)} missing (run /pilot-update): " + ", ".join(missing[:6])
                      + ("…" if len(missing) > 6 else ""))
                checks[-1]["missing"] = missing
                held = sorted(i["number"] for i in self.gh.issues_with_label("legacy"))
                check("legacy-tickets", True, "none" if not held else
                      f"{len(held)} open tickets labelled `legacy` (does not fail): " + ", ".join(f"#{n}" for n in held[:20])
                      + ("…" if len(held) > 20 else "") + f"; {LEGACY_HINT}")
                checks[-1].update(count=len(held), issues=held[:20])
                shut = sorted(i["number"] for i in self.gh.closed_with_label("status:merged"))
                check("merged-closed", True, "none" if not shut else
                      f"{len(shut)} tickets `merged` closed by GitHub (does not fail): " + ", ".join(f"#{n}" for n in shut[:20])
                      + ("…" if len(shut) > 20 else "") + "; a `merged` ticket stays open until its Recette: `gh issue reopen <n>`")
                checks[-1].update(count=len(shut), issues=shut[:20])
                closing = sorted(p["number"] for p in self.gh.open_pulls() if re.search(r"^\s*Closes\s+#\d", p.get("body") or "", re.M | re.I))
                check("open-pr-closes", True, "none" if not closing else
                      f"{len(closing)} open PRs still carry a `Closes #N` line (does not fail): " + ", ".join(f"#{n}" for n in closing[:20])
                      + "; GitHub would close the ticket at the merge, before `pr merge` marks it `merged`: edit each body to `Ticket: #N`")
                checks[-1].update(count=len(closing), prs=closing[:20])
                stale = []
                for i in self.gh.issues_with_label("run:express"):  # an express run left mid-build by a version before 10 names a step the workflow no longer has
                    try:
                        step = self._run_comment(i["number"])[1].get("step")
                    except (Refused, ValueError):
                        continue
                    if step not in {x["id"] for x in self.wfs["express"]["steps"]}:
                        stale.append(i["number"])
                check("express-runs-obsolete", True, "none" if not stale else
                      f"{len(stale)} open `run:express` issues stand at a step the express workflow no longer has (does not fail): "
                      + ", ".join(f"#{n}" for n in stale[:20]) + "; end each with `pilot.py run end <n> --result abandoned` and, if its story exists, continue it with `/pilot-build`")
                checks[-1].update(count=len(stale), issues=stale[:20])
                outside = self.unticketed_merges(info.get("default_branch"))
                check("unticketed-merges", True, "none" if not outside else
                      f"{len(outside)} of the last {UNTICKETED_LIMIT} merged PRs with no `Ticket: #N` line change more than documentation (does not fail): "
                      + ", ".join(f"#{n}" for n in outside) + "; code merged outside the workflow is not covered by the criteria")
                checks[-1].update(count=len(outside), prs=outside)
            except (GhError, ValueError) as err:
                check("repo-readable", False, str(err))
        if modules is None:
            modules = read_modules()
        for name, meta in MODULES.items():
            folder = wiki_dir if name == "wiki" else meta.get("dir")
            if modules.get(name) and folder:
                check(name, os.path.isdir(folder),
                      f"{folder}/ found" if os.path.isdir(folder) else
                      f"the {name} module is enabled but {folder}/ is missing: run {meta['use']}")
        try:
            with open(STATE_PATH, encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            state = {}
        legacy = []
        for name, cls, folder in (("wiki", Wiki, wiki_dir), ("architecture", Architecture, ARCH_DIR)):
            if modules.get(name) and os.path.isdir(folder):
                legacy += [{**l, "path": f"{folder}/{l['path']}"} for l in cls(folder).legacy()]
        if legacy or any(modules.get(n) for n in ("wiki", "architecture")):
            check("legacy-documents", True, "none" if not legacy else
                  f"{len(legacy)} entries in a pre-v6 format (does not fail): rework each with `--edit <id>` of /pilot-functional-frame, "
                  "/pilot-technical-frame, /pilot-persona or /pilot-user-flow; `wiki lint`/`arch lint` list the missing parts")
            checks[-1].update(count=len(legacy), paths=[l["path"] for l in legacy[:10]])
        if modules.get("wiki") or modules.get("architecture"):
            absent = [path for name, path in (("wiki", f"{wiki_dir}/vocabulary.md"), ("architecture", f"{ARCH_DIR}/scopes.md"))
                      if modules.get(name) and not pilot_checks.scope_terms(".", (path,))]
            check("scope-vocabulary", True, "present" if not absent else
                  "missing or without any term (does not fail, but need.check, plan.check and express.check refuse with `no-scope-vocabulary` while no term exists): " + ", ".join(absent) + "; create it through /pilot-functional-frame (wiki/vocabulary.md) "
                  "and /pilot-technical-frame (architecture/scopes.md): the audits propose scopes from it")
            checks[-1]["missing"] = absent
        try:
            tracked = subprocess.run(["git", "ls-files", ".pilot/__pycache__"], capture_output=True, text=True, timeout=10).stdout.split()
        except (OSError, subprocess.SubprocessError):
            tracked = []
        if tracked:
            check("pycache-tracked", True, ".pilot/__pycache__ is tracked by git (does not fail): `git rm -r --cached .pilot/__pycache__` "
                  "and add `.pilot/__pycache__/` to .gitignore")
        template = next((p for p in (".github/pull_request_template.md", ".github/PULL_REQUEST_TEMPLATE.md") if os.path.exists(p)), None)
        with open(template, encoding="utf-8") if template else contextlib.nullcontext() as handle:
            closes = bool(handle and re.search(r"^\s*Closes\s+#", handle.read(), re.M | re.I))
        if closes:
            check("pr-template-closes", True, f"{template} still has a `Closes #` line (does not fail): GitHub would close the ticket at "
                  "the merge, before `pr merge` or `reconcile` can mark it `merged`; replace it with `Ticket: #`")
        legacy_action = ".github/workflows/pilot-status-on-merge.yml"
        if os.path.exists(legacy_action):
            check("legacy-merge-workflow", True, f"{legacy_action} still exists (does not fail): the merge is the workflow's now (`pr merge`, `reconcile`); "
                  "`/pilot-update` deletes it on confirmation")
        unknown = sorted(k for k in state if k not in STATE_KEYS and k not in CONFIG_KEYS) if isinstance(state, dict) else []
        check("state-keys", not unknown, "all known" if not unknown else
              "obsolete keys of .pilot/state.json, remove them: " + ", ".join(unknown))
        if not pilot_checks.project_command(".", "test"):
            check("test-command", True, "`commands.test` is not configured (does not fail): the build then trusts the agent's `tests_ok` instead of running the tests; "
                  'set it: `python3 .pilot/pilot.py config set commands.test "<command>"`')
        failed = [c for c in checks if not c["ok"]]
        notes = [{"name": c["name"], "detail": c["detail"]} for c in checks if c["ok"] and "(does not fail" in c["detail"]]
        return {"ok": not failed, "login": login, "failed": failed, "notes": notes, "checks": checks}  # `notes`: what passes but wants a human's eye, shown without --verbose

    # ---- dashboard payloads --------------------------------------------------------------
    def _event(self, issue, action, phase=None, pr=None):
        event = {"kind": "ticket", "n": issue["number"], "title": issue["title"],
                 "labels": sorted(issue["labels"]), "assignees": issue["assignees"],
                 "state": issue["state"], "action": action, "phase": phase,
                 "by": self.gh.me(), "at": now_iso()}
        if issue.get("parent"):
            event["parent"] = issue["parent"]  # lets the dashboard nest a ticket created since its snapshot
        if pr:
            event["pr"] = pr
        return event

    def events(self, numbers, action, phase=None):
        events = []
        for number in numbers:
            raw = self.gh.get_issue(number)
            if raw is None:
                raise Refused({"ok": False, "reason": "not-found", "issue": number})
            events.append(self._event(normalize(raw), action, phase))
        return {"ok": True, "issues": list(numbers), "events": events}

    def snapshot(self):
        """Every open ticket as the dashboard's `snapshots/<owner>__<repo>` document."""
        rows, prs = [], {}
        for pr in self.gh.open_pulls():  # the open PR of a ticket: `Ticket: #<issue>` in its body
            for num in TICKET_RE.findall(pr.get("body") or ""):
                prs[int(num)] = max(prs.get(int(num), 0), pr["number"])
        hidden = {}  # parent -> legacy children: outside the cockpit, not even in a count
        for raw in self.gh.open_issues():
            t = normalize(raw)
            if "legacy" in t["labels"]:
                if t["parent"]:
                    hidden[t["parent"]] = hidden.get(t["parent"], 0) + 1
                continue
            row = {"n": t["number"], "t": t["title"], "l": sorted(t["labels"]),
                   "u": raw.get("updated_at", "")}
            if t["assignees"]:
                row["a"] = t["assignees"][0]
            if t["number"] in prs:
                row["r"] = prs[t["number"]]
            parent = str(raw.get("parent_issue_url") or "").rsplit("/", 1)[-1]
            if parent.isdigit():
                row["p"] = int(parent)  # parent issue number: lets the dashboard nest sub-issues
            summary = raw.get("sub_issues_summary") or {}
            if summary.get("total"):
                row["k"] = [summary.get("completed", 0), summary["total"]]  # sub-issues done / total
            rows.append(row)
        for row in rows:
            if row["n"] in hidden and "k" in row:
                row["k"][1] -= hidden[row["n"]]
                if row["k"][1] <= 0:
                    del row["k"]
        self._add_history(rows)
        runs = self._run_rows(rows)
        rows.sort(key=lambda r: r["u"], reverse=True)
        doc = {"repo": self.gh.repo, "at": now_iso(), "source": "pilot.py", "total": len(rows),
               "truncated": False, "issues": rows, "runs": runs}
        modules = state_modules()
        if modules is not None:
            doc["modules"] = modules  # the dashboard's tabs follow the modules a project has on
        doc["language"] = read_language()  # the dashboard opens in it (a reader can switch)
        doc["workflows"] = sorted(self.wfs)  # the dashboard shows the workflows this project runs
        doc["workflowSteps"] = workflow_steps(self.wfs)  # and, per workflow, the steps its timeline walks through
        doc["workflowPatterns"] = workflow_patterns(self.wfs)  # and which of them are built on a pattern
        while len(json.dumps(doc, ensure_ascii=False).encode()) > SNAPSHOT_MAX_BYTES and (rows or runs):
            if len(rows) > 1:
                del rows[max(1, len(rows) * 9 // 10):]
                kept = {r["n"] for r in rows}
                runs[:] = [r for r in runs if r["n"] in kept]
            else:
                del runs[len(runs) * 9 // 10:]
                if not runs:
                    break
            doc["truncated"] = True
        return doc

    @staticmethod
    def _run_row(number, record):
        """A run in progress as the cockpit needs it (compact, never the private session `token`); None for a finished run."""
        if record.get("state") in (None, "done"):
            return None
        cut = lambda s: str(s or "")[:RUN_TEXT_MAX]
        row = {"n": number, "workflow": record.get("workflow"), "step": record.get("step"), "state": record["state"]}
        history = record.get("history") or []
        if history and history[-1].get("at"):
            row["at"] = history[-1]["at"]  # when the run last moved: "waiting since"
        asked = (record.get("question") or {}).get("text")
        awaiting = Machine.awaiting(record)
        if awaiting:
            row["awaiting"] = {"kind": awaiting["kind"], "step": awaiting["step"]}
            if asked:
                row["awaiting"]["text"] = cut(asked)
        if asked:
            row["question"] = cut(asked)
        escalated = (record.get("data") or {}).get("escalated")
        if escalated:
            row["escalated"] = {k: escalated[k] for k in ("from", "failures") if k in escalated}
        session = record.get("session")
        if session:
            row["session"] = {k: session.get(k) for k in ("kind", "who", "url", "started")}
        if record.get("branch"):
            row["branch"] = cut(record["branch"])
        if record.get("loops"):
            row["loops"] = record["loops"]
        if record.get("wait"):
            row["reason"] = cut(record["wait"].get("reason"))
        return row

    def _run_rows(self, rows):
        """Best effort: the runs in progress of the open tickets (those with no status or `planned` are skipped unless they carry a `run:*` label)
        and of the open `run:*` issues, read from their run comments (a ticket with none is skipped); `runs_failed` counts the comments that could not be read."""
        failed = []
        def read(row):
            status = next((l[len("status:"):] for l in row["l"] if l.startswith("status:")), "")
            if not any(l.startswith("run:") for l in row["l"]) and (not status or status == "planned"):
                return None
            try:
                return self._run_row(row["n"], self._run_comment(row["n"])[1])
            except Refused:
                return None
            except (GhError, ValueError, AttributeError, TypeError, KeyError):
                failed.append(row["n"])
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            out = [r for r in pool.map(read, rows) if r]
        self.runs_failed = len(failed)
        return sorted(out, key=lambda r: r["n"])

    def _add_history(self, rows):
        """Best effort: the work view's `h` for every ticket in a status that is worked on (an Epic or
        a split story only holds sub-issues). A ticket whose events cannot be read has no history; `history_failed`
        counts them so that a throttled run is reported, not published as complete."""
        failed = []
        def history(row):
            status = next((l[len("status:"):] for l in row["l"] if l.startswith("status:")), "")
            if not status or status == "planned":
                return
            try:
                row.update(stage_history(self.gh.issue_events(row["n"]), row["l"]))
            except (GhError, ValueError):
                failed.append(row["n"])
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(history, rows))
        self.history_failed = len(failed)

    # ---- writes --------------------------------------------------------------------------
    def _write(self, number, labels, assignees=None, extra=None):
        body = {"labels": sorted(labels)}
        if assignees is not None:
            body["assignees"] = assignees
        body.update(extra or {})
        return normalize(self.gh.patch_issue(number, body))

    def claim(self, phase, number, mode):
        cfg = self._cfg(phase)
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"claimed": False, "reason": "not-found", "issue": number})
        issue = normalize(raw)
        labels, status = set(issue["labels"]), status_of(issue["labels"])
        me = self.gh.me()

        def refuse(reason, **extra):
            raise Refused({"claimed": False, "reason": reason, "issue": number, "status": status,
                           "assignees": issue["assignees"], **extra})

        if issue["state"] != "open":
            refuse("closed")
        if "legacy" in labels:
            refuse("legacy", hint=LEGACY_HINT)
        new_assignees = [me]
        if mode == "fresh":
            if status != cfg["fresh"] or issue["assignees"]:
                refuse("not-claimable", expected=cfg["fresh"])
            labels = labels - {cfg["fresh"]} | {cfg["inprog"]}
        elif mode == "resume-orphaned":
            if status not in cfg["resumable"] or not issue["assignees"]:
                refuse("not-claimable", expected=sorted(cfg["resumable"]))
        elif mode == "resume-cleared":
            if status != cfg["inprog"] or "can-resume" not in labels:
                refuse("not-claimable", expected=cfg["inprog"] + " + can-resume")
            new_assignees = None  # already claimed: only the one-time signal is consumed
        else:
            refuse("unknown-mode")
        flags = {f for f in FLAGS if f in labels}
        if flags:
            refuse("flagged", flags=sorted(flags))
        labels.discard("can-resume")
        self._write(number, labels, new_assignees)
        after = normalize(self.gh.get_issue(number))
        if new_assignees is not None and after["assignees"] != new_assignees:
            raise Refused({"claimed": False, "reason": "lost-race", "issue": number,
                           "assignees": after["assignees"]})
        return {"claimed": True, "mode": mode, "issue": number, "assignee": me,
                "status": status_of(after["labels"]), "labels": sorted(after["labels"]),
                "event": self._event(after, "claim:" + mode, phase)}

    def set(self, number, status=None, assign=None, add=(), remove=(), close=False, pr=None):
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        labels = set(normalize(raw)["labels"])
        before = status_of(labels)
        if status is not None:
            name = status[len("status:"):] if status.startswith("status:") else status
            if name != "none" and name not in STATUSES:
                raise Refused({"ok": False, "reason": "unknown-status", "status": status,
                               "allowed": list(STATUSES)})
            labels = {l for l in labels if not l.startswith("status:")}
            if name != "none":
                labels.add(f"status:{name}")
            close = close or name == "done"  # a ticket closes at `done`, never before
        labels |= set(add)
        labels -= set(remove)
        assignees = [self.gh.me()] if assign == "me" else [] if assign == "none" else None
        extra = {"state": "closed", "state_reason": "completed"} if close else None
        after = self._write(number, labels, assignees, extra)
        result = {"ok": True, "issue": number, "status": status_of(after["labels"]),
                  "labels": sorted(after["labels"]), "assignees": after["assignees"],
                  "state": after["state"], "event": self._event(after, "set", pr=pr)}
        if result["status"] == "status:done" and "level:story" in after["labels"]:  # the Recette of a story passes for its merged tasks too: they close with it
            closed = [self.set(c["number"], "done") for c in (normalize(c) for c in self.gh.sub_issues(number))
                      if status_of(c["labels"]) == "status:merged" and c["state"] == "open"
                      and ("type:tech" in c["labels"]) == ("type:tech" in after["labels"])]  # a tech task of a feature story keeps its own Recette (human T)
            if closed:
                result["tasks_done"] = [c["issue"] for c in closed]
                result["tasks_done_events"] = [c["event"] for c in closed]
        if not transition_allowed(self.wfs, before, result["status"]):
            result["warning"] = {"code": "unexpected-transition", "from": before, "to": result["status"],
                                 "hint": "no workflow contract (`pilot.py contract`) takes a ticket from one to the other"}
        return result

    def proto_pack(self, number, html_path, out_dir, brief=None, height=None):
        """Check a prototype's mockup and write the cockpit documents for it: proto-<n>.json (the
        metadata, `protos/p<n>`) and protoHtml-<n>-<k>.json (the parts, `protoHtml/<n>-<k>`)."""
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        issue = normalize(raw)
        if "run:proto" not in issue["labels"]:
            raise Refused({"ok": False, "reason": "not-a-proto-run", "issue": number})
        with open(html_path, encoding="utf-8") as handle:
            html = handle.read()
        size = len(html.encode("utf-8"))
        problems = []
        if not html.strip():
            problems.append("the mockup is empty")
        if size > PROTO_MAX_BYTES:
            problems.append(f"the mockup is {size} bytes, the limit is {PROTO_MAX_BYTES}")
        scan = re.sub(r'xmlns(?::\w+)?\s*=\s*"[^"]*"', "", html)  # an XML namespace is not a resource
        for pattern, label in PROTO_FORBIDDEN:
            if pattern.search(scan):
                problems.append("it contains " + label)
        if problems:
            raise Refused({"ok": False, "reason": "invalid-mockup", "issue": number, "problems": problems})
        parts, current, used = [], [], 0
        for char in html:
            width = len(char.encode("utf-8"))
            if used + width > PROTO_PART_BYTES:
                parts.append("".join(current))
                current, used = [], 0
            current.append(char)
            used += width
        parts.append("".join(current))
        os.makedirs(out_dir, exist_ok=True)
        files = []
        meta = {"kind": "proto", "n": number, "repo": self.gh.repo, "title": issue["title"],
                "brief": (brief or "").strip()[:600], "parts": len(parts), "bytes": size, "at": now_iso()}
        if height:
            meta["height"] = max(200, min(900, int(height)))
        docs = [(f"proto-{number}.json", meta)]
        docs += [(f"protoHtml-{number}-{k}.json", {"n": number, "k": k, "html": text}) for k, text in enumerate(parts)]
        for name, doc in docs:
            path = os.path.join(out_dir, name)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
            files.append(path)
        return {"ok": True, "issue": number, "parts": len(parts), "bytes": size, "files": files}

    def _set_signal(self, number, on, comment=None, adopt=False):
        """The `needs-human` label, a GitHub-side signal mirroring a run that waits for a human; nothing reads it back. Best effort:
        the run record is the truth, so a failure never fails a call. True when it went through (the comment, if any, first).
        With `adopt` (a record that never said what it mirrored, e.g. written before v7) the label already as wanted is kept
        as it is, without a second comment."""
        try:
            raw = self.gh.get_issue(number)
            if raw is None:
                return False
            labels = normalize(raw)["labels"]
            if ("needs-human" in labels) == on:
                return True  # already as wanted (no second comment for an adopted record)
            if on and comment:
                self.gh.post_comment(number, comment)
            self._write(number, (labels | {"needs-human"}) if on else (labels - {"needs-human"}))
            return True
        except (Refused, GhError, ValueError):
            return False

    # ---- runs: one JSON comment on the run's issue, advanced by the workflow's own data -------------------------
    RUN_MARK = "<!-- pilot:run -->"

    def _wf(self, workflow):
        if workflow not in self.wfs:
            raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(self.wfs)})
        return self.wfs[workflow]

    def _run_comment(self, number):
        found = None
        for item in self.gh.comment_items(number):
            if item["body"].startswith(self.RUN_MARK):
                found = item
        if found is None:
            raise Refused({"ok": False, "reason": "no-run", "issue": number})
        body = found["body"][len(self.RUN_MARK):]
        fence = re.search(r"```json\s*(.*?)\s*```", body, re.S)  # a footer or a signature after the fence (added by a bot or a harness) is not part of the record
        return found["id"], json.loads(fence.group(1) if fence else body.strip())

    def _run_write(self, number, comment_id, record):
        self._sync_signal(number, record)
        text = self.RUN_MARK + "\n```json\n" + json.dumps(record, ensure_ascii=False, indent=1) + "\n```"
        if comment_id is None:
            self.gh.post_comment(number, text)
        else:
            self.gh.patch_comment(comment_id, text)

    def _run_event(self, number, record, action):
        event = {"kind": "run", "n": number, "workflow": record["workflow"], "step": record["step"], "state": record["state"],
                 "loops": record["loops"], "action": action, "by": self.gh.me(), "at": now_iso()}
        if record.get("question"):
            event["question"] = record["question"]["text"]  # the open question the run waits on, shown by the dashboard
        if record.get("branch"):
            event["branch"] = record["branch"]  # where the run's work in progress is parked
        if (record.get("data") or {}).get("escalated"):
            event["escalated"] = record["data"]["escalated"]  # a check, judge or validator out of loops: the run waits for a human
        if record.get("result"):
            event["result"] = record["result"]  # a finished run's outcome (a prototype's accepted or rejected), shown by the dashboard
        if record.get("wait"):
            event["reason"] = record["wait"]["reason"]  # a coded wait condition not met yet
        if record.get("awaiting"):
            event["awaiting"] = record["awaiting"]  # what the human is asked at a human step: {kind: gate|input|discussion|question, step}
        session = record.get("session")
        if session:  # who is on the run, for the cockpit: never more than these fields
            event["session"] = {k: session.get(k) for k in ("kind", "who", "url", "started")}
            if session.get("answered_by"):
                event["session"]["answered_by"] = session["answered_by"].get("who")
        return event

    # ---- the session on a run, and the work saved after each step ------------------------------------------------
    def _enter(self, record, step):
        """A run that lands on a human step waits for the human there: `waiting-human` and what it awaits (gate, input, discussion).
        A step a `blocked` result opens is the question's wait, set by the caller."""
        kind = HUMAN_WAITS.get(step["kind"])
        if kind and record["state"] == "running":
            record["state"], record["awaiting"] = "waiting-human", {"kind": kind, "step": step["id"]}
        return kind

    @staticmethod
    def awaiting(record):
        """What a `waiting-human` run waits for: {kind: question|gate|input|discussion|escalation, step}; None when it does not."""
        if record["state"] != "waiting-human":
            return None
        if record.get("question"):
            return {"kind": "question", "step": record["step"]}
        if record.get("awaiting"):
            return dict(record["awaiting"])
        return {"kind": "escalation", "step": record["step"]}

    def _verify_session(self, number, mine):
        """After writing the session block, read the run back: the recorded session must be the caller's, else another session
        wrote after it and holds the run (`session-race`)."""
        _cid, record = self._run_comment(number)
        got = record.get("session") or {}
        if got.get("token") != mine.get("token") or got.get("started") != mine.get("started"):  # the token is this call's own, whatever the adapter knew
            raise Refused({"ok": False, "reason": "session-race", "run": number, "who": got.get("who"),
                           "url": got.get("url"), "hint": "another session took the run first: leave it to that session"})

    def _new_session(self, session_id=None, session_url=None):
        info = session_info(self.environ, session_id, session_url)
        try:
            login = self.gh.me()
        except (GhError, ValueError):
            login = None
        now = now_iso()
        return {**info, "who": info["who"] or login,
                "started": now, "token": secrets.token_hex(8)}

    def _touch(self, record, fresh=None):
        """`fresh` replaces the session block (a run start or resume); a run recorded before sessions existed adopts the caller's."""
        if fresh is not None or not record.get("session"):
            record["session"] = fresh or self._new_session()

    def _condition_problems(self, condition, number, record):
        """The problems of a coded condition (none: it holds, or the id is unknown). It reads the working tree, the project's config and
        the ticket of run `number`."""
        fn = pilot_checks.CONDITIONS.get(condition)
        if fn is None:
            return []
        ctx = pilot_checks.Ctx({"ticket": str(number)}, ".", record.get("data"), self)
        return [p for p in fn(ctx) if not p.get("info")]

    def _wait_condition(self, step, number, record):
        """The problems of a wait step's coded condition (none: met, or the step has no condition)."""
        return self._condition_problems(step.get("condition"), number, record)

    def _pass_waits(self, number, record, steps, target):
        """From `target`, pass every wait step whose coded condition is met (recorded in the history) and skip every step whose `only_if`
        condition does not hold; stop at a wait step that is not met. Returns (target, problems): problems is [] when the run goes on."""
        while target is not None and target < len(steps):
            step = steps[target]
            if step["kind"] == "wait" and step.get("condition"):
                problems = self._wait_condition(step, number, record)
                if problems:
                    return target, problems
                entry = {"result": "ok", "auto": step["condition"]}
            elif step.get("only_if") and self._condition_problems(step["only_if"], number, record):
                entry = {"result": "skip", "auto": step["only_if"]}
            else:
                break
            record["history"].append({"step": step["id"], "at": now_iso(), **entry})
            target = step_following(record, steps, target)
        return target, []

    def _hold(self, record, step, problems):
        """The run waits for a coded condition: its state, the reason (the first problem's code) and since when."""
        reason = problems[0]["code"]
        since = (record.get("wait") or {}).get("since") if (record.get("wait") or {}).get("condition") == step["condition"] else None
        record["state"] = "waiting"
        record["wait"] = {"condition": step["condition"], "reason": reason, "since": since or now_iso(), "checked": now_iso()}
        return {"kind": "condition", "step": step["id"], "condition": step["condition"], "reason": reason}

    def checkpoint(self, number, record, step):
        """The work saved after a step: `_save_work` on `pilot-run/<n>`, never failing the call. `nothing-to-park` when there is
        no repository or nothing to save; else {ok, pushed, commit} (ok false with a reason when git refused)."""
        try:
            saved = self._save_work(number, record, step, always_push=False)
        except Refused as err:
            if err.payload.get("reason") == "not-a-git-repo":
                return "nothing-to-park"
            return {"ok": False, "reason": err.payload.get("reason"), "pushed": False, "commit": None}
        except Exception as err:  # a checkpoint never fails the step that asked for it
            return {"ok": False, "reason": f"error: {err}"[:200], "pushed": False, "commit": None}
        if saved is None:
            return "nothing-to-park"
        return {"ok": True, "pushed": saved["pushed"], "commit": saved["commit"],
                **({"push_error": saved["error"]} if saved["error"] else {})}

    @staticmethod
    def step_view(step):
        """What a runner needs to run one step: no prose, only the fields that decide what to do."""
        keep = ("id", "n", "kind", "title", "actor", "agents", "task", "ask", "check", "judge", "questions", "open_if", "loop_to",
                "alt_of", "on_fail", "on_reject", "condition", "only_if", "jump_only", "in", "out")
        return {**{k: step[k] for k in keep if k in step}, **({"may_ask": True} if step.get("ask") else {})}

    @classmethod
    def step_out(cls, record, step):
        """`step_view` plus the human's answers the step must receive: those to a question it asked, or that were routed to it."""
        view = cls.step_view(step)
        answers = [a for a in record.get("answers", []) if step["id"] in (a["step"], a.get("to"))]
        if answers:
            view["answers"] = answers
        return view

    def run_start(self, workflow, issue=None, title=None, data=None, session_id=None, session_url=None):
        wf = self._wf(workflow)
        record = {"v": 1, "workflow": workflow, "state": "running", "step": wf["steps"][0]["id"], "history": [], "loops": {},
                  "assumptions": [], "data": data or {}, "started": now_iso(),
                  "session": self._new_session(session_id, session_url)}
        if issue is None:
            made = self.gh.create_issue(f"run:{workflow} {title or ''}".strip(), "A PILOT run. Its state is the JSON comment below.",
                                        [f"run:{workflow}"], [self.gh.me()])
            issue = made["number"]
        else:
            raw = self.gh.get_issue(issue)
            if raw is None:
                raise Refused({"ok": False, "reason": "not-found", "issue": issue})
            if "legacy" in normalize(raw)["labels"]:
                raise Refused({"ok": False, "reason": "legacy", "issue": issue, "hint": LEGACY_HINT})
            try:
                _cid, old = self._run_comment(issue)
                if old["state"] != "done" and old["workflow"] == workflow:
                    raise Refused({"ok": False, "reason": "run-in-progress", "issue": issue, "step": old["step"],
                                   "hint": "`pilot.py run resume`"})
            except Refused as err:
                if err.payload.get("reason") != "no-run":
                    raise
        waiting = self._enter(record, wf["steps"][0])
        self._touch(record)
        self._run_write(issue, None, record)
        self._verify_session(issue, record["session"])
        return {"ok": True, "run": issue, "step": self.step_view(wf["steps"][0]),
                **({"waiting": {"kind": waiting, "step": wf["steps"][0]["id"]}} if waiting else {}),
                "event": self._run_event(issue, record, "start")}

    @staticmethod
    def _step_index(record, steps, step_id=None):
        """The index of the run's recorded step (or `step_id`) in the workflow, `step-removed` when an update took it away."""
        want = step_id or record["step"]
        for i, x in enumerate(steps):
            if x["id"] == want:
                return i
        raise Refused({"ok": False, "reason": "step-removed", "step": want, "workflow": record["workflow"],
                       "hint": "the workflow no longer has this step: `pilot.py run end` this run, then start it again"})

    def run_show(self, number):
        _cid, record = self._run_comment(number)
        step = next((s for s in self._wf(record["workflow"])["steps"] if s["id"] == record["step"]), None)
        overrides = [{"step": h["step"], "reason": h["override"]["reason"], "codes": h["override"]["codes"], "at": h["at"]}
                     for h in record.get("history", []) if h.get("override")]
        return {"ok": True, "run": number, "overrides": overrides, **record, "current": self.step_out(record, step) if step else None}

    def run_note(self, number, assumption=None, data=None):
        """Record an assumption (with its default, shown at the gate) or a value the later steps need (e.g. the executant)."""
        cid, record = self._run_comment(number)
        for a in ([assumption] if isinstance(assumption, str) else assumption or []):
            record["assumptions"].append(a)
        record["data"].update(data or {})
        self._touch(record)
        checkpoint = self.checkpoint(number, record, record["step"])
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "assumptions": len(record["assumptions"]), "data": record["data"], "checkpoint": checkpoint}

    OUTCOME_CODES = 8

    def run_outcome(self, number, ident, ok, codes):
        """Record on run `number` the outcome of check or judge `ident` when it is the CURRENT step's (`ok`, the first problem `codes`):
        `run advance` then refuses `ok` after a failure (`check-failed`) and `fail` takes the codes as problems. Returns the record or None."""
        cid, record = self._run_comment(number)
        step = next((x for x in self._wf(record["workflow"])["steps"] if x["id"] == record["step"]), None)
        if not step or ident not in (step.get("check"), step.get("judge")) or record["state"] == "done":
            return None
        record["outcome"] = {"step": step["id"], "id": ident, "ok": bool(ok), "codes": [str(c)[:60] for c in codes][:self.OUTCOME_CODES]}
        self._run_write(number, cid, record)
        return record["outcome"]

    def run_advance(self, number, result, note=None, question=None, problems=None, override=None):
        """The next step after the current one, decided by the workflow's data: ok, skip, loop (a human revised: back to the
        step that audits), fail (a check, judge or validator: back to the producer, twice at most, then the gate or a wait),
        reject:<label> (a gate sends the work back where its label says) or blocked (the agent step's `ask` is open: the run
        waits for `run answer`; only a step that carries `ask`). A human-optional step opened only by `blocked` is skipped here.
        `problems` (with `fail`: the failing check's, judge's or validator's, `code: message`) are kept, truncated, in the escalation
        when the loops are spent; `failures` there is the retries spent (`loops`) plus the failure that escalated.
        `override` (a non-empty reason, with `ok`) is a human advancing past a recorded failing outcome of a check or judge; it is kept in the history with who and when."""
        cid, record = self._run_comment(number)
        wf = self._wf(record["workflow"])
        steps = wf["steps"]
        index = self._step_index(record, steps)
        cur = steps[index]
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if record.get("question"):
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"],
                           "hint": "`pilot.py run answer` records the human's answer first"})
        if result == "blocked":
            if not cur.get("ask"):
                raise Refused({"ok": False, "reason": "no-ask-here", "step": cur["id"],
                               "hint": "this step cannot ask: record an assumption with `run note --assumption` and go on"})
            if not (question or "").strip():
                raise Refused({"ok": False, "reason": "question-required", "step": cur["id"]})
        if result == "skip" and cur["kind"] != "human-optional":  # the engine skips an `only_if` step itself; only an optional step is the runner's to skip
            raise Refused({"ok": False, "reason": "skip-not-allowed", "step": cur["id"], "kind": cur["kind"],
                           "hint": "only a `human-optional` step is skipped by hand; run the step, or its `only_if` skips it"})
        outcome = record.pop("outcome", None)  # what `check`/`judge --run` last recorded: it concerns one step only
        if outcome and outcome.get("step") != cur["id"]:
            outcome = None
        if outcome and not outcome["ok"]:
            if result == "ok" and cur["kind"] in ("check", "judge") and not (override or "").strip():
                raise Refused({"ok": False, "reason": "check-failed", "step": cur["id"], "codes": outcome["codes"],
                               "hint": "the last `--run` outcome of this step failed: `--result fail`, run it again once corrected, or a human's `--override \"<reason>\"`"})
            if result == "fail" and not problems:
                problems = outcome["codes"]
        record["history"].append({"step": cur["id"], "result": result, "at": now_iso(), **({"note": note} if note else {})})
        if (override or "").strip():
            if result != "ok" or not (outcome and not outcome["ok"]):
                raise Refused({"ok": False, "reason": "override-not-needed", "step": cur["id"],
                               "hint": "`--override` goes with `--result ok` after a recorded failing check or judge outcome"})
            record["history"][-1]["override"] = {"reason": override.strip(), "codes": outcome["codes"], "by": self.gh.me()}
        escalated = record["data"].pop("escalated", None)  # a human decided: the failures stay in the history only
        if escalated:
            record["history"][-1]["escalated"] = escalated

        def jump(step_id):
            i = next(i for i, s in enumerate(steps) if s["id"] == step_id)
            if record["data"].get("executant") == "human" and i + 1 < len(steps) and steps[i + 1].get("alt_of") == step_id:
                return i + 1  # a jump back to the AI alternative lands on the human one when the human is the executant
            return i

        held = None
        if result == "ok" and cur["kind"] == "wait" and cur.get("condition"):  # a coded wait: the engine evaluates it, never the runner
            problems = self._wait_condition(cur, number, record)
            if problems:
                record["history"].pop()
                record["state"] = "waiting"
                held = self._hold(record, cur, problems)
                return self._advance_out(number, cid, record, steps, cur, result, index, held)
        record.pop("wait", None)
        record.pop("awaiting", None)
        record["state"] = "running"
        target = None
        if result in ("ok", "skip"):
            target = step_following(record, steps, index)
            if cur["kind"] == "end":
                record["state"] = "done"
                target = None
        elif result == "blocked":
            record["question"] = {"step": cur["id"], "text": question.strip(), "at": now_iso()}
            record["state"] = "waiting-human"
            target = jump(cur["ask"])
        elif result == "loop":
            if not cur.get("loop_to"):
                raise Refused({"ok": False, "reason": "no-loop", "step": cur["id"]})
            target = jump(cur["loop_to"])
        elif result == "fail":
            kept = trim_problems(problems)
            rule = cur.get("on_fail")
            if not rule:
                raise Refused({"ok": False, "reason": "no-on-fail", "step": cur["id"]})
            count = record["loops"].get(cur["id"], 0)
            if count < rule.get("max", 2):
                record["loops"][cur["id"]] = count + 1
                target = jump(rule["to"])
            elif rule.get("then") == "gate":
                target = next((i for i in range(index + 1, len(steps)) if steps[i]["kind"] == "human-gate"), None)
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, **({"problems": kept} if kept else {})}
                if target is None:
                    record["state"] = "waiting-human"
            else:
                record["state"] = "waiting-human"
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, **({"problems": kept} if kept else {})}
        elif result.startswith("reject:"):
            label = result.split(":", 1)[1]
            rule = next((r for r in cur.get("on_reject", []) if r["label"] == label), None)
            if not rule:
                raise Refused({"ok": False, "reason": "unknown-reject", "step": cur["id"],
                               "expected": [r["label"] for r in cur.get("on_reject", [])]})
            if rule.get("note") and not (note or "").strip():
                raise Refused({"ok": False, "reason": "note-required", "step": cur["id"], "label": label,
                               "hint": "`--note` carries the human's remark to the step it returns to"})
            target = jump(rule["to"])
            if (note or "").strip():  # the human's remark goes with the work, to the step it returns to
                kept = [a for a in record.get("answers", []) if (a.get("to"), a.get("from")) != (rule["to"], cur["id"])]  # the latest remark replaces the earlier one for the same return
                record["answers"] = kept + [{"step": rule["to"], "to": rule["to"], "from": cur["id"], "text": note.strip(), "at": now_iso()}]
        else:
            raise Refused({"ok": False, "reason": "unknown-result", "expected": ["ok", "skip", "loop", "fail", "blocked", "reject:<label>"]})
        if record["state"] == "running" and target is not None:
            target, problems = self._pass_waits(number, record, steps, target)
            if problems:
                held = self._hold(record, steps[target], problems)
        if target is not None and target >= len(steps):
            record["state"], target = "done", None
        if target is not None:
            record["step"] = steps[target]["id"]
            self._enter(record, steps[target])
            if record.get("question"):
                record["awaiting"] = {"kind": "question", "step": record["step"]}
        return self._advance_out(number, cid, record, steps, cur, result, target, held)

    def _advance_out(self, number, cid, record, steps, cur, result, target, held=None):
        """Write the run after an advance (session, checkpoint) and build the call's answer."""
        if held is not None:  # `target` is the index of the wait step the run holds at
            target = next(i for i, s in enumerate(steps) if s["id"] == held["step"])
            record["step"] = held["step"]
        self._touch(record)
        checkpoint = self.checkpoint(number, record, cur["id"])
        self._run_write(number, cid, record)
        out = {"ok": True, "run": number, "from": cur["id"], "state": record["state"], "loops": record["loops"],
               "checkpoint": checkpoint, "event": self._run_event(number, record, "advance:" + result)}
        if held is not None:
            out["waiting"] = held
        elif record["state"] == "running" and target is not None:
            out["step"] = self.step_out(record, steps[target])
        elif (record.get("awaiting") or {}).get("kind") in HUMAN_WAITS.values() and target is not None:  # a human step: the run waits there
            out["step"] = self.step_out(record, steps[target])
            out["waiting"] = dict(record["awaiting"])
        if record["state"] == "waiting-human" and not (record.get("awaiting") or {}).get("kind") in HUMAN_WAITS.values():
            if record.get("question"):
                out["question"] = record["question"]
                out["step"] = self.step_view(steps[target])
                out["waiting"] = {"kind": "question", "step": record["step"], "from": cur["id"], "text": record["question"]["text"]}
            else:
                out["escalated"] = record["data"].get("escalated")
                out["waiting"] = {"kind": "escalation", "from": cur["id"], **(record["data"].get("escalated") or {})}
        return out

    def _sync_signal(self, number, record):
        """The signal follows the record: raised when the run waits for a human at a question, a gate or an escalation (with an explanatory
        comment, the GitHub notification, for a question and an escalation only), removed when it does not. `record["signal"]` says
        what was last mirrored (absent: unknown, as in a record written before v7, so the label is reconciled once), so a repeated call
        neither comments twice nor flaps the label; a failure is retried at the next write."""
        was = self.awaiting(record)
        want = was is not None and was["kind"] in ("question", "gate", "escalation")
        if "signal" in record and want == bool(record["signal"]):
            return
        comment = None
        if want and was["kind"] == "escalation":
            e = record["data"].get("escalated") or {}
            comment = (f"PILOT run {record['workflow']} stopped at `{record['step']}`: `{e.get('from')}` failed {e.get('failures')} times, "
                       f"beyond its loops.\n\n" + "".join(f"- {p}\n" for p in e.get("problems") or []) + f"\nA human decides in a session: `--resume {number}` of the workflow shows it "
                       f"(`python3 .pilot/pilot.py run resume {number}`), and the run goes on from its record.")
        elif want and was["kind"] == "question":
            q = record["question"]
            comment = (f"PILOT run {record['workflow']} waits at `{q['step']}`: {q['text']}\n\n"
                       f"Answer in a session: `--resume {number}` of the workflow shows the question (`python3 .pilot/pilot.py run resume {number}`) "
                       f"and `run answer {number}` records the answer; the run resumes from its record.")
        if self._set_signal(number, want, comment, adopt="signal" not in record):
            record["signal"] = want

    def run_answer(self, number, text):
        """The human's answer to the open question: kept in the run's `answers`, the question cleared and its signal removed,
        the run `answered` at the step the ask step loops to (the one that asked), which receives the answers. The answerer does
        not own the run: only `answered_by` is recorded; the live session that asked goes on (its next advance makes the run
        `running` again), else `run resume` does."""
        cid, record = self._run_comment(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        question = record.get("question")
        if not question:
            raise Refused({"ok": False, "reason": "no-question", "run": number})
        if not (text or "").strip():
            raise Refused({"ok": False, "reason": "text-required"})
        steps = self._wf(record["workflow"])["steps"]
        ask = steps[self._step_index(record, steps)]
        target = steps[self._step_index(record, steps, ask.get("loop_to") or question["step"])]
        record["answers"] = record.get("answers", []) + [{"step": question["step"], "to": target["id"], "question": question["text"],
                                                           "answer": text.strip(), "at": now_iso()}]
        record["history"].append({"step": ask["id"], "result": "answer", "at": now_iso()})
        del record["question"]
        record.pop("awaiting", None)
        if target.get("alt_of"):
            record["data"]["executant"] = "human"  # the AI executant asked: the human takes over
        record["state"], record["step"] = "answered", target["id"]
        session = record.get("session")
        if not session:  # a run recorded before sessions existed
            session = record["session"] = {"kind": "unknown", "who": None, "id": None, "url": None, "started": None,
                                           "state": "waiting"}
        try:
            session["answered_by"] = {"who": self.gh.me(), "at": now_iso()}
        except (GhError, ValueError):
            session["answered_by"] = {"who": None, "at": now_iso()}
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "state": "answered", "step": self.step_out(record, target),
                "event": self._run_event(number, record, "answer")}

    def _save_work(self, number, record, step, always_push=True):
        """Save the working tree of a run: one commit on `pilot-run/<n>` (built from the whole working tree without touching the
        current branch or index), pushed when a remote exists, and recorded in `record` (the caller writes it). None when there is
        nothing to save. Raises Refused where git cannot (`not-a-git-repo`, `no-commit`, `restore-first`). An already pushed
        branch is not pushed again unless `always_push`."""
        branch = f"pilot-run/{number}"
        if git("rev-parse", "--is-inside-work-tree").returncode:
            raise Refused({"ok": False, "reason": "not-a-git-repo"})
        head = git_out("rev-parse", "--verify", "-q", "HEAD")
        if not head:
            raise Refused({"ok": False, "reason": "no-commit", "hint": "the repository has no commit to park the work on"})
        tip = git_out("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            git("read-tree", "HEAD", env=env, check=True)
            git("add", "-A", env=env, check=True)
            tree = git_out("write-tree", env=env)
        if not tip and git("remote", "get-url", "origin").returncode == 0:  # a new container: the earlier park is on the remote only
            remote = f"refs/remotes/origin/{branch}"
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:{remote}")
            parked = git_out("rev-parse", "--verify", "-q", remote)
            if parked and git("merge-base", "--is-ancestor", parked, head).returncode and tree not in (
                    git_out("rev-parse", f"{head}^{{tree}}"), git_out("rev-parse", f"{parked}^{{tree}}")):
                raise Refused({"ok": False, "reason": "restore-first", "branch": branch,
                               "hint": "this tree never restored the parked work: parking it would replace that work; `pilot.py run restore` first"})
        base = tip or head
        committed = False
        if tree != git_out("rev-parse", f"{head}^{{tree}}") and tree != git_out("rev-parse", f"{base}^{{tree}}"):
            message = f"wip(run {number}): {record['workflow']} {step}"
            commit = git_out("commit-tree", tree, "-p", base, "-m", message, env=git_identity(), check=True)
            git("update-ref", f"refs/heads/{branch}", commit, check=True)
            tip, committed = commit, True
        if not tip:
            return None
        pushed, error = False, None
        if git("remote", "get-url", "origin").returncode:
            error = "no-remote"
        elif not always_push and not committed and (record.get("parked") or {}).get("pushed") and record.get("commit") == tip:
            pushed = True  # saved and pushed by an earlier step: nothing new to send
        else:
            done = git("push", "-u", "origin", branch)
            pushed, error = done.returncode == 0, (done.stderr.strip()[-300:] if done.returncode else None)
        record.update({"branch": branch, "commit": tip, "parked": {"at": now_iso(), "step": record["step"], "pushed": pushed}})
        return {"branch": branch, "commit": tip, "committed": committed, "pushed": pushed, "error": error}

    def run_park(self, number):
        """Save the working tree on demand (a session that ends with no step to advance): `_save_work`, recorded in the run.
        Every `run advance` and `run note` already does it, so this is only the explicit form."""
        cid, record = self._run_comment(number)
        saved = self._save_work(number, record, record["step"])
        if saved is None:
            return {"ok": True, "run": number, "parked": False, "reason": "nothing-to-park"}
        self._touch(record)
        self._run_write(number, cid, record)
        out = {"ok": True, "run": number, "parked": True, "branch": saved["branch"], "commit": saved["commit"],
               "committed": saved["committed"], "pushed": saved["pushed"], "event": self._run_event(number, record, "park")}
        if saved["error"]:
            out["push_error"] = saved["error"]
        return out

    def run_restore(self, number):
        """Bring the parked work back onto the current branch (fetch, then fast-forward or merge) without losing local changes:
        refused when the working tree holds changes that differ from the parked ones."""
        _cid, record = self._run_comment(number)
        branch = record.get("branch")
        if not branch:
            raise Refused({"ok": False, "reason": "no-branch", "run": number, "hint": "nothing was parked: `pilot.py run park` first"})
        remote, local = f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"
        fetched = git("remote", "get-url", "origin").returncode == 0 and git("fetch", "-q", "origin", f"+{local}:{remote}").returncode == 0
        found = [(r, git_out("rev-parse", "--verify", "-q", r)) for r in (remote, local)]
        found = [(r, sha) for r, sha in found if sha]
        if not found:
            raise Refused({"ok": False, "reason": "branch-missing", "branch": branch})
        ref, sha = found[0]
        if len(found) == 2 and git("merge-base", "--is-ancestor", found[0][1], found[1][1]).returncode == 0:
            ref, sha = found[1]  # the local branch is ahead of (or equal to) the fetched one
        differing = []
        status = git("status", "--porcelain", "-z", "--untracked-files=all").stdout.split("\0")  # raw: the first column may be a space
        paths, skip = [], False
        for entry in status:
            if skip or not entry:
                skip = False
                continue
            paths.append(entry[3:])
            skip = entry[0] in "RC" or entry[1] in "RC"  # the next entry is the source of a rename
        for path in paths:
            mine = git_out("hash-object", path) if os.path.isfile(path) else None
            parked = git_out("rev-parse", "-q", "--verify", f"{sha}:{path}") or None
            if mine != parked:
                differing.append(path)
        if differing:
            raise Refused({"ok": False, "reason": "dirty-worktree", "paths": differing,
                           "hint": "commit, stash or move these changes first: they differ from the parked work"})
        if paths:  # identical to the parked content: nothing is lost by clearing them before the merge
            git("stash", "push", "-q", "-u", check=True)
            git("stash", "drop", "-q", check=True)
        head = git_out("rev-parse", "HEAD")
        if head == sha or git("merge-base", "--is-ancestor", sha, head).returncode == 0:
            how = "already"
        elif git("merge-base", "--is-ancestor", head, sha).returncode == 0:
            git("merge", "-q", "--ff-only", sha, check=True)
            how = "fast-forward"
        else:
            if git("merge", "-q", "--no-edit", sha, env=git_identity()).returncode:
                git("merge", "--abort")
                raise Refused({"ok": False, "reason": "merge-conflict", "branch": branch,
                               "hint": f"merge {ref} by hand, then continue the run"})
            how = "merge"
        return {"ok": True, "run": number, "branch": branch, "commit": sha, "merged": how, "fetched": fetched}

    def run_resume(self, number, session_id=None, session_url=None):
        """Where a run stopped: its step, loop counters, assumptions and answers, and the parked branch to restore. The caller's
        session takes the run, refused (`session-race`) when another session wrote its own right after (whether the
        session on the run is still alive is the skills' and the cockpit's check, not the engine's).
        A run that waits for a human (an open question, a gate, an input, a discussion, an escalation) stays `waiting-human` and
        returns `ask_human`: the caller shows it to the present human, and `run answer` or `run advance` goes on from the answer.
        A run held by a coded wait condition stays `waiting` with its reason until it is met."""
        if self.gh.get_issue(number) is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        cid, record = self._run_comment(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        was = self.awaiting(record)
        fresh = self._new_session(session_id, session_url)
        steps = self._wf(record["workflow"])["steps"]
        index = self._step_index(record, steps)
        waiting = None
        if was is None:
            record["state"] = "running"
            record.pop("awaiting", None)
            target, problems = self._pass_waits(number, record, steps, index)  # a wait step: re-evaluated now
            if problems:
                waiting = self._hold(record, steps[target], problems)
            else:
                record.pop("wait", None)
                if target >= len(steps):
                    record["state"] = "done"
                else:
                    record["step"] = steps[target]["id"]
                    was = None if not self._enter(record, steps[target]) else self.awaiting(record)
        self._touch(record, fresh)
        self._run_write(number, cid, record)
        self._verify_session(number, record["session"])
        shown = self.run_show(number)
        if waiting:
            shown["waiting"], shown["current"] = waiting, None
        elif was is not None:
            ask = {"kind": was["kind"], "step": was["step"]}
            if was["kind"] == "question":
                ask["text"] = record["question"]["text"]
            elif (record["data"] or {}).get("escalated"):
                ask["failures"] = record["data"]["escalated"]
            shown["ask_human"] = ask
        if record.get("branch"):
            shown["restore"] = f"python3 .pilot/pilot.py run restore {number}"
            shown["branch"] = record["branch"]
        return {**shown, "event": self._run_event(number, record, "resume")}

    def run_end(self, number, result=None, data=None):
        """Close a run: the record stays as the last comment (a Recette's record is read from it, a prototype's verdict too);
        a run issue is closed, a ticket is left to its own status."""
        cid, record = self._run_comment(number)
        if record.get("question"):  # an open question is a human's to answer: ending would leave a flag and a question on a finished run
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"],
                           "hint": "`pilot.py run answer` first"})
        record.update({"state": "done", "ended": now_iso(), "result": result, "step": record["step"]})
        record.pop("wait", None)
        self._touch(record)
        if data:
            record["record"] = data
        self._run_write(number, cid, record)
        raw = normalize(self.gh.get_issue(number))
        if not any(l.startswith("level:") for l in raw["labels"]):
            self._write(number, raw["labels"], [], {"state": "closed", "state_reason": "completed"})
        return {"ok": True, "run": number, "result": result, "event": self._run_event(number, record, "end")}

    # ---- tickets: the two human closings, and the statuses derived from the children --------------------------
    def ticket_create(self, level, kind, title, body, status, parent=None, priority=None, labels=(), scope=(), globs=()):
        """Create an epic, story or task as a GitHub issue (a story points to its entries in its body; nothing is copied), under `parent`
        as a native sub-issue. The status must exist for the level. `scope` (vocabulary terms) and `globs` (paths the build may change) are stored
        in the body as `Scope:` / `Globs:` lines (`pilot_checks.scope_lines`): the build reads its scope from them."""
        if kind is None and parent:  # a task defaults to its parent's type
            raw_parent = self.gh.get_issue(parent)
            kind = next((l[5:] for l in sorted(normalize(raw_parent)["labels"]) if l in ("type:feature", "type:tech")), None) if raw_parent else None
        if level not in LEVELS or kind not in ("feature", "tech"):
            raise Refused({"ok": False, "reason": "bad-level-or-type", "levels": list(LEVELS), "types": ["feature", "tech"]})
        if status not in LEVEL_STATUSES[level]:
            raise Refused({"ok": False, "reason": "status-not-for-level", "level": level, "allowed": list(LEVEL_STATUSES[level])})
        names = [f"level:{level}", f"type:{kind}", f"status:{status}", *labels] + ([f"priority:{priority}"] if priority else [])
        body = "\n".join(x for x in (body, pilot_checks.scope_lines(scope, globs)) if x)
        made = self.gh.create_issue(title, body, names, [])
        if parent:
            self.gh.add_sub_issue(parent, made["id"])
        issue = normalize(made)
        return {"ok": True, "issue": issue["number"], "labels": sorted(issue["labels"]), "event": self._event(issue, "created")}

    def ticket_scope(self, number, scope, globs):
        """Store a scope and globs in an existing ticket's body (the lines `ticket create` writes), replacing the ones it already holds: an unsplit story at planning."""
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        kept = pilot_checks.SCOPE_LINE_RE.sub("", raw.get("body") or "").rstrip()
        self.gh.patch_issue(number, {"body": "\n".join(x for x in (kept, pilot_checks.scope_lines(scope, globs)) if x)})
        return {"ok": True, "issue": number, "scope": list(scope), "globs": list(globs)}

    def ticket_merged(self, number):
        """A ticket whose PR merged: `merged` and unassigned (the Recette takes unassigned tickets only), a ticket still `building` or `reviewing`,
        then its parent derived. Idempotent. The ticket stays open until `done`: one GitHub closed at the merge is reopened. A `legacy` ticket is refused."""
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        issue = normalize(raw)
        status = status_of(issue["labels"])
        if "legacy" in issue["labels"]:
            raise Refused({"ok": False, "reason": "legacy", "issue": number, "hint": LEGACY_HINT})
        if status not in ("status:building", "status:reviewing", "status:merged"):
            raise Refused({"ok": False, "reason": "wrong-status", "issue": number, "status": status})
        out = self.set(number, "merged", "none", (), ()) if status != "status:merged" else {"ok": True, "issue": number, "status": status}
        if issue["state"] == "closed":
            self._write(number, set(normalize(self.gh.get_issue(number))["labels"]), None, {"state": "open"})
        if issue.get("parent"):
            out["parent"] = self.derive(issue["parent"])
        return out

    def ticket_drop(self, number):
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        issue = normalize(raw)
        status = status_of(issue["labels"])
        if status != "status:to-plan":
            raise Refused({"ok": False, "reason": "wrong-status", "issue": number, "status": status, "expected": ["status:to-plan"]})
        return self.set(number, "wont-do", None, (), (), close=True)

    def derive(self, number):
        """The status of a split story (from its tasks) or of an epic (from its stories), written when it changed."""
        raw = self.gh.get_issue(number)
        if raw is None:
            raise Refused({"ok": False, "reason": "not-found", "issue": number})
        issue = normalize(raw)
        status = status_of(issue["labels"])
        children = [c for c in (normalize(c) for c in self.gh.sub_issues(number)) if "legacy" not in c["labels"]]
        if "level:story" in issue["labels"] and status in ("status:planned", "status:building", "status:merged") and children:
            states = [status_of(c["labels"]) for c in children]
            if all(s in ("status:merged", "status:done") for s in states):
                new = "merged"
            elif any(s in ("status:building", "status:reviewing", "status:merged", "status:done") for s in states):
                new = "building"
            else:
                new = "planned"
        elif "level:epic" in issue["labels"] and status == "status:planned" and children:
            done = all(status_of(c["labels"]) in ("status:done", "status:wont-do") for c in children)
            new = "done" if done else "planned"
        else:
            return {"ok": True, "issue": number, "status": status, "changed": False}
        if f"status:{new}" == status:
            return {"ok": True, "issue": number, "status": status, "changed": False}
        return {**self.set(number, new), "changed": True}

    # ---- pull requests: the carrier of a change, and the CI's verdict ------------------------------------------
    def pr_open(self, branch, title, body, base="main"):
        """Open the PR of `branch`; one already open for that branch (a rework replays the chain) is returned as it is, `existing: true`."""
        for pull in self.gh.open_pulls():
            if (pull.get("head") or {}).get("ref") == branch:
                return {"ok": True, "pr": pull["number"], "url": pull.get("html_url", ""), "head": (pull.get("head") or {}).get("sha", ""),
                        "existing": True}
        made = self.gh.create_pull(title, body, branch, base)
        return {"ok": True, "pr": made["number"], "url": made.get("html_url", ""), "head": (made.get("head") or {}).get("sha", "")}

    def pr_ci(self, number):
        """The CI's verdict on a PR now: `pending`, `green` or `red` (`pilot_checks.ci_verdict`)."""
        pull = self.gh.get_pull(number)
        return {"ok": True, "pr": number, **pilot_checks.ci_verdict(pull, self.gh.check_runs(pull["head"]["sha"]))}

    def pr_merge(self, number, method="squash", require_ticket=False):
        """Merge a PR whose CI is green (the only way a PR is merged: the workflow's, after its final gate when there is one), then mark the
        tickets its body names (`Ticket: #N`; with `require_ticket`, the build's, refused before merging without one) `merged` and derive their parents. A ticket not in `building`/`reviewing` is listed in `left`."""
        verdict, waited = self.pr_ci(number), 0
        while verdict.get("ci_reason") and waited < pilot_checks.CI_WAIT:  # no check registered yet (a young PR): wait for the grace period, bounded
            pilot_checks._sleep(pilot_checks.CI_POLL)
            waited += pilot_checks.CI_POLL
            verdict = self.pr_ci(number)
        if verdict["ci"] != "green":
            raise Refused({"ok": False, "reason": "ci-not-green", **verdict})
        body = self.gh.get_pull(number).get("body") or ""
        if require_ticket and not TICKET_RE.search(body):
            raise Refused({"ok": False, "reason": "no-ticket-line", "pr": number,
                           "hint": "the PR body needs a `Ticket: #N` line, which is how its ticket becomes `merged`; add it, then merge"})
        done = self.gh.merge_pull(number, method)
        out = {"ok": True, "pr": number, "merged": bool(done.get("merged")), "sha": done.get("sha", "")}
        if out["merged"]:
            out.update(self._mark_merged(TICKET_RE.findall(body)))
        return out

    def _mark_merged(self, numbers):
        """`ticket_merged` for each number: {tickets: [numbers marked or already merged], left: [{issue, reason}], events}."""
        tickets, left, events = [], [], []
        for number in sorted({int(n) for n in numbers}):
            try:
                got = self.ticket_merged(number)
            except Refused as err:
                left.append({"issue": number, "reason": err.payload.get("reason")})
                continue
            tickets.append(number)
            events += [e["event"] for e in (got, got.get("parent") or {}) if e.get("event")]
        return {"tickets": tickets, "left": left, "events": events}

    def reconcile(self):
        """A PR merged by hand on GitHub: every ticket in `building` or `reviewing` that the body (`Ticket: #N`) of a recently closed, merged PR names
        (or a legacy `Closes|Fixes|Resolves #N`, here only) is marked `merged` (the last 200 closed PRs). One GitHub closed at the merge (a leftover `Closes #N`), whether still `building`/`reviewing`
        or already `merged`, is reopened: it stays open until its Recette. A ticket's open build run is ended `merged-by-hand` (`runs_ended`; `runs_open` when a question blocks it). Idempotent."""
        open_now = {normalize(r)["number"] for r in self.gh.open_issues()
                    if status_of(normalize(r)["labels"]) in ("status:building", "status:reviewing")}
        shut = {r["number"] for label in ("status:building", "status:reviewing", "status:merged") for r in self.gh.closed_with_label(label)}
        named = {int(n) for pr in self.gh.closed_pulls() if pr.get("merged_at") for n in (*TICKET_RE.findall(pr.get("body") or ""), *LEGACY_CLOSE_RE.findall(pr.get("body") or ""))}
        out = self._mark_merged(named & (open_now | shut))
        merged_open = {normalize(r)["number"] for r in self.gh.open_issues() if status_of(normalize(r)["labels"]) == "status:merged"}
        reconciled = set(out["tickets"]) | (named & merged_open)  # a run left open by a question is retried at the next call
        ended, still_open = [], []
        for number in sorted(reconciled):
            try:
                _cid, record = self._run_comment(number)
            except Refused:
                continue
            if record["state"] == "done" or record["workflow"] != "build":
                continue
            try:
                out["events"].append(self.run_end(number, "merged-by-hand")["event"])
                ended.append(number)
            except Refused:
                still_open.append(number)
        return {"ok": True, **out, "runs_ended": ended, "runs_open": still_open}

    def migrate_labels(self, apply=False):
        """Move the open tickets of a v5 project to the v6 labels: statuses (`STATUS_MIGRATION`), `type:bug`/`type:e2e`, an epic with no
        status to `planned`. A prototype ticket, or any label with no equivalent, is only reported; a `workflow:*` label on an open ticket is
        listed under `obsolete` and removed by `apply` (the one removal beyond the mapping); a repo label that no longer exists in `LABELS` is
        listed in `obsolete_repo_labels` and never deleted. A `needs-human` with no run record is a `flag-legacy` attention, a ticket moved to `reviewing` a `reviewing-no-run` one (no `legacy`: `reconcile` marks it `merged`), a `type:e2e` one an `e2e-superseded` one. A ticket with an unmapped label or any attention is listed under `legacy`;
        `apply` adds the `legacy` label to it (a human handles it by hand). Dry run unless `apply`."""
        changes, unmapped, attention, obsolete, legacy = [], [], [], [], []
        for raw in self.gh.open_issues():
            labels = set(normalize(raw)["labels"])
            if "legacy" in labels:  # already handed to a human: nothing more to report or change
                continue
            first_attention = len(attention)
            add, remove, stuck = set(), set(), []
            old_flow = sorted(l for l in labels if l.startswith("workflow:"))
            if old_flow:
                obsolete.append({"issue": raw["number"], "labels": old_flow})
                remove.update(old_flow)
            if "needs-human" in labels:
                try:
                    self._run_comment(raw["number"])
                except Refused:
                    attention.append({"issue": raw["number"], "code": "flag-legacy",
                                      "do": f"a flag with no run record: a human decides, removes the `needs-human` label, then restarts with "
                                            f"`pilot.py set {raw['number']} --status ready|to-plan --unassign`"})
            for label in sorted(labels):
                if label.startswith("status:"):
                    name = label[len("status:"):]
                    if name in STATUSES:
                        continue
                    if name in STATUS_MIGRATION:
                        remove.add(label)
                        # a v5 bug waiting for its spec has its criteria in the wiki already: the fix goes straight to the build
                        target = "ready" if "type:bug" in labels and name in ("backlog", "in-spec") else STATUS_MIGRATION[name]
                        add.add(f"status:{target}")
                    else:
                        stuck.append(label)
                elif label in TYPE_MIGRATION:
                    new, flag = TYPE_MIGRATION[label]
                    remove.add(label)
                    add |= {new} | ({flag} if flag else set())
                elif label == "type:poc":
                    stuck.append(label)
            if "level:epic" in labels and not any(l.startswith("status:") for l in labels):
                add.add("status:planned")
            if stuck:
                unmapped.append({"issue": raw["number"], "labels": stuck})
            if add or remove:
                changes.append({"issue": raw["number"], "remove": sorted(remove), "add": sorted(add - labels)})
                assigned = normalize(raw)["assignees"]
                old_status = next((l[len("status:"):] for l in remove if l.startswith("status:")), None)
                if "status:merged" in add and assigned:  # accept's pool takes unassigned tickets only: the assignee is cleared on apply
                    attention.append({"issue": raw["number"], "code": "merged-assigned", "unassign": True,
                                      "do": "its assignee is removed by --apply: the Recette pool only takes unassigned tickets"})
                elif old_status in ("in-dev", "in-spec") and assigned:  # v5 work in progress has no run record
                    again = "ready" if old_status == "in-dev" or "type:bug" in labels else "to-plan"  # a v5 bug in spec is `ready` after the apply
                    attention.append({"issue": raw["number"], "code": "no-run",
                                      "do": "no run record: `run resume` would say no-run; restart it with "
                                            f"`pilot.py set {raw['number']} --status {again} --unassign`"})
                elif old_status == "changes-requested":
                    attention.append({"issue": raw["number"], "code": "no-reclaim",
                                      "do": "`reviewing` is reclaimed by no workflow: rebuild it with "
                                            f"`pilot.py set {raw['number']} --status ready --unassign`, or leave it until its PR merges"})
                elif "status:reviewing" in add and "status:reviewing" not in labels:  # v5 review states: no build run, so nothing resumes it
                    attention.append({"issue": raw["number"], "code": "reviewing-no-run",
                                      "do": "no run record: no workflow picks a `reviewing` ticket up; `pilot.py reconcile` marks it `merged` once its PR is merged, "
                                            f"or rebuild it with `pilot.py set {raw['number']} --status ready --unassign`"})
            if "type:e2e" in labels:
                attention.append({"issue": raw["number"], "code": "e2e-superseded",
                                  "do": "the build writes its own e2e tests: close this ticket (`gh issue close`), or remove `legacy` to build it anyway"})
            reasons = (["unmapped"] if stuck else []) + [a["code"] for a in attention[first_attention:] if a["code"] not in ("merged-assigned", "reviewing-no-run")]  # --apply fixes the first itself; `reconcile` picks up the second
            if reasons:
                legacy.append({"issue": raw["number"], "reasons": reasons})
        if apply:
            unassign = {a["issue"] for a in attention if a.get("unassign")}
            marked = {l["issue"] for l in legacy}
            for change in changes:
                current = set(normalize(self.gh.get_issue(change["issue"]))["labels"])
                extra = {"legacy"} if change["issue"] in marked else set()
                self._write(change["issue"], current - set(change["remove"]) | set(change["add"]) | extra, [] if change["issue"] in unassign else None)
                marked.discard(change["issue"])
            for number in sorted(marked):
                self._write(number, set(normalize(self.gh.get_issue(number))["labels"]) | {"legacy"})
        repo_old = sorted(l for l in self.gh.label_names() if l not in LABELS and (
            (l.startswith("status:") and l[len("status:"):] not in STATUSES) or l in TYPE_MIGRATION or l == "type:poc" or l.startswith("workflow:")))
        out = {"ok": True, "applied": apply, "changes": changes, "unmapped": unmapped, "attention": attention, "obsolete": obsolete,
               "legacy": legacy, "obsolete_repo_labels": repo_old}
        if legacy:
            out["legacy_note"] = ("`--apply` adds the `legacy` label to these tickets (kept out of every workflow and of the cockpit, handled by hand); "
                                  "a human brings one back by removing the label" if not apply else
                                  "these tickets now carry `legacy`: handled by hand; a human brings one back by removing the label")
        if obsolete:
            out["obsolete_note"] = "`--apply` removes these `workflow:*` labels from the open tickets (the only removal beyond the status and type mapping)"
        if repo_old:
            out["obsolete_repo_hint"] = "the tool never deletes a repo label: the human may, with `gh label delete <name>`"
        return out

    def sync_labels(self, dry_run=False):
        """Create or update every PILOT label (idempotent); never touches .pilot/state.json.
        A dry run lists what it would create and update and writes nothing."""
        names = required_labels(self.wfs)
        have = self.gh.label_names()
        if dry_run:
            return {"ok": True, "dry_run": True, "labels": len(names), "create": sorted(names - have), "update": sorted(names & have)}
        for name in sorted(names):
            color, description = LABELS.get(name, ("EDEDED", f"PILOT: a run of the {name.split(':', 1)[-1]} workflow"))
            self.gh.upsert_label(name, color, description, name in have)
        return {"ok": True, "labels": len(names)}


def split_frontmatter(text):
    """(block, rest): the YAML between the opening and the closing `---` line, and what follows the closing
    line; (None, text) when the file has no frontmatter."""
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:])
    return None, text


def _y_split(inner):
    parts, cur, quote = [], "", None
    for ch in inner:
        if quote:
            cur += ch
            if ch == quote and not cur.endswith("\\" + quote):
                quote = None
        elif ch in "\"'":
            quote = ch
            cur += ch
        elif ch == ",":
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def _y_close(v, closer):
    """`v` cut after its closing bracket, when what follows is blank or a `# comment`."""
    end = v.rfind(closer)
    rest = v[end + 1:].strip() if end > 0 else "x"
    if end <= 0 or (rest and not rest.startswith("#")):
        raise ValueError("unterminated YAML value: " + v)
    return v[:end + 1]


def _y_scalar(raw):
    v = raw.strip()
    if v in ("", "null", "~") or v.startswith("#"):
        return None
    if v[0] == '"':
        try:
            value, end = json.JSONDecoder().raw_decode(v)
        except ValueError:
            raise ValueError("bad quoted string: " + v)
        if v[end:].strip() and not v[end:].strip().startswith("#"):
            raise ValueError("bad quoted string: " + v)
        return value
    if v[0] == "'":
        m = re.match(r"^'((?:[^']|'')*)'\s*(?:#.*)?$", v)
        if not m:
            raise ValueError("bad quoted string: " + v)
        return m.group(1).replace("''", "'")
    if v[0] == "[":
        inner = _y_close(v, "]")[1:-1]
        return [_y_scalar(x) for x in _y_split(inner)] if inner.strip() else []
    if v[0] == "{":
        inner = _y_close(v, "}")[1:-1]
        out = {}
        for part in _y_split(inner) if inner.strip() else []:
            m = re.match(r"^\s*([A-Za-z_][\w.\-]*)\s*:(?:\s+(.*))?$", part)
            if not m:
                raise ValueError("unsupported YAML value: " + v)
            out[m.group(1)] = _y_scalar(m.group(2) or "")
        return out
    if v[0] in "&*!|>":
        raise ValueError("unsupported YAML value: " + v)
    v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
    if v in ("true", "false"):
        return v == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


YAML_KEY_RE = re.compile(r"^([A-Za-z_][\w.\-]*):(?:[ \t]+(.*))?$")


def parse_frontmatter(block):
    """The YAML subset PILOT writes and reads: `key: scalar`, `key: [a, b]`, and one level of nested
    `key:` + indented `sub: scalar` lines. Anything else (a list of mappings, a flow mapping, deeper nesting)
    raises ValueError: such a file is left alone, never rewritten."""
    data, lines, i = {}, block.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t":
            raise ValueError("unexpected indentation: " + line.strip())
        match = YAML_KEY_RE.match(line.rstrip())
        if not match:
            raise ValueError("not a `key: value` line: " + line.strip())
        key, rest = match.group(1), match.group(2)
        if key in data:
            raise ValueError("duplicate key " + key)
        if rest is not None and rest.strip():
            data[key] = _y_scalar(rest)
            continue
        nested = []
        while i < len(lines) and (not lines[i].strip() or lines[i][0] in " \t"):
            if lines[i].strip():
                nested.append(lines[i])
            i += 1
        if not nested:
            data[key] = None
        elif nested[0].lstrip().startswith("- "):
            if any(": " in n or n.rstrip().endswith(":") for n in nested):
                raise ValueError(f"{key}: a list of mappings is not supported")
            data[key] = [_y_scalar(n.lstrip()[2:]) for n in nested]
        else:
            sub = {}
            indent = len(nested[0]) - len(nested[0].lstrip())
            for n in nested:
                if len(n) - len(n.lstrip()) != indent:
                    raise ValueError(f"{key}: nesting deeper than one level is not supported")
                m = YAML_KEY_RE.match(n.strip())
                if not m:
                    raise ValueError(f"{key}: not a `key: value` line: " + n.strip())
                sub[m.group(1)] = _y_scalar(m.group(2) or "")
            data[key] = sub
    return data


def _y_text(s):
    if (s == "" or s != s.strip() or "\n" in s or ": " in s or " #" in s or s[0] in "-?:,[]{}#&*!|>'\"%@`"
            or s in ("true", "false", "null", "~") or re.fullmatch(r"-?\d+", s)):
        return json.dumps(s, ensure_ascii=False)
    return s


def _y_value(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_y_value(x) for x in v) + "]"
    return _y_text(str(v))


def dump_frontmatter(data):
    out = []
    for key, value in data.items():
        if isinstance(value, dict):
            if value:
                out.append(f"{key}:")
                out += [f"  {k}: {_y_value(v)}" for k, v in value.items()]
        else:
            out.append(f"{key}: {_y_value(value)}")
    return "\n".join(out) + "\n"


def trim_problems(problems, most=5, width=120):
    """The last problems an escalation shows the human: at most `most`, each cut to `width` characters."""
    return [p if len(p) <= width else p[:width - 1] + "…" for p in (str(x).strip() for x in (problems or [])) if p][:most]


class Bundle:
    """The engine of an OKF bundle that PILOT writes (the wiki, the architecture): one entry per file, a YAML frontmatter
    (`type`, `title`, `description`, `status`, `verified`, and PILOT's own `pilot:` block with the finer
    status, the tickets and the verified commit), a prose body, and an `index.md` per folder this class keeps
    up to date. This class is the only writer of the frontmatter. The statuses a file holds are
    STATUSES; a subclass may derive more (the wiki's in-flight ones, from ticket labels), never written."""

    DIR = WIKI_DIR
    TITLE = "Wiki"
    ABSENT = "wiki-absent"
    ABSENT_HINT = "run /pilot-functional-frame (it turns the wiki module on and creates wiki/)"
    PATH_HINT = "<domain>/<id>.md, the id in lowercase letters, digits and dashes"
    STATUSES = WIKI_STATUSES
    OKF_STATUS = WIKI_OKF_STATUS
    DEFAULT_TYPE = WIKI_DEFAULT_TYPE
    DERIVED_NAMES = ("in-dev", "in-review", "in-qa", "verified")  # in-flight names a file never holds
    STATUSLESS = ("Vision", "Persona")  # types that carry no status: they promise no behavior
    NEVER_STAMPED = ("Vision", "Persona", "UserFlow")  # nothing in the code verifies them
    STAMP_STATUS = "implemented"  # a stamp is written only on an entry in this status

    def __init__(self, root=None, language=None):
        self.root = root or self.DIR
        self._language = language

    # ---- reading --------------------------------------------------------------------------
    def _concept_files(self):
        if not os.path.isdir(self.root):
            raise Refused({"ok": False, "reason": self.ABSENT, "dir": self.root,
                           "hint": self.ABSENT_HINT})
        found = []
        for base, _dirs, names in os.walk(self.root):
            found.extend(os.path.join(base, n) for n in names if n.endswith(".md") and n not in WIKI_RESERVED)
        return sorted(found)

    def _rel(self, path):
        return os.path.relpath(path, self.root).replace(os.sep, "/")

    def parse(self):
        """Every concept file of the bundle as an entry (readable or not)."""
        entries = []
        for path in self._concept_files():
            rel = self._rel(path)
            stem = posixpath.splitext(posixpath.basename(rel))[0]
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            block, rest = split_frontmatter(text)
            entry = {"id": stem, "path": rel, "abs": path, "title": stem, "description": "", "type": "",
                     "status": "", "tickets": [], "verifiedAt": "", "verifiedBy": "", "verifiedCommit": "", "managed": False,
                     "fm": None, "rest": rest, "text": rest.strip(), "problems": []}
            entries.append(entry)
            if block is None:
                entry["problems"].append(("no-frontmatter", "an OKF concept starts with a `---` YAML block"))
                continue
            try:
                fm = parse_frontmatter(block)
            except ValueError as err:
                # valid OKF the script cannot read is fine for a concept it does not manage; only an entry that
                # carries a `pilot:` block must be readable (it is the script that rewrites it)
                if re.search(r"(?m)^pilot:", block):
                    entry["problems"].append(("bad-frontmatter", str(err)))
                continue
            entry["fm"] = fm
            self._read_fields(entry, fm)
        return entries

    def _read_fields(self, entry, fm):
        add = entry["problems"].append
        if not fm.get("type"):
            add(("missing-type", "`type` is the one required frontmatter key"))
        entry["type"] = str(fm.get("type") or "")
        entry["title"] = str(fm.get("title") or entry["id"])
        entry["description"] = str(fm.get("description") or "")
        pilot = fm.get("pilot")
        if pilot is None:
            return  # a concept PILOT does not manage: indexed, never checked
        if not isinstance(pilot, dict):
            add(("bad-pilot", "`pilot:` must be a block of `key: value` lines"))
            return
        entry["managed"] = True
        if not WIKI_ID_RE.match(entry["id"]):
            add(("bad-id", "the file name (the id) is lowercase letters, digits and dashes"))
        status = pilot.get("status")
        if not status:
            if entry["type"] not in self.STATUSLESS:
                add(("missing-status", "no `pilot.status`"))
        elif status not in self.STATUSES:
            add(("bad-status", f"status {status!r} is not one of {', '.join(self.STATUSES)}"
                 + (" (derived, never written)" if status in self.DERIVED_NAMES else "")))
        else:
            entry["status"] = status
            if (fm.get("status") or "stable") != self.OKF_STATUS[status]:  # OKF: no `status` means stable
                add(("status-mismatch", f"`status` is {fm.get('status') or 'absent (stable)'!r}, {self.OKF_STATUS[status]!r} expected for {status}"))
        tickets = pilot.get("tickets") or []
        if not isinstance(tickets, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in tickets):
            add(("bad-tickets", "`pilot.tickets` is a list of ticket numbers, e.g. [12, 15]"))
        else:
            entry["tickets"] = list(tickets)
        verified = fm.get("verified")
        entry["verifiedAt"] = str(verified.get("at") or "") if isinstance(verified, dict) else ""
        entry["verifiedBy"] = str(verified.get("by") or "") if isinstance(verified, dict) else ""
        entry["verifiedCommit"] = str(pilot.get("verifiedCommit") or "")
        if bool(entry["verifiedAt"]) != bool(entry["verifiedCommit"]):
            add(("partial-stamp", "`verified.at` and `pilot.verifiedCommit` go together"))
        if not entry["description"]:
            add(("missing-description", "the index shows each entry's one-sentence `description`"))

    def _removal_refusal(self, entry):
        """(reason, hint) when an entry is never deleted, or None."""
        return None

    def _extra_citers(self, entry, entries):
        """Ids of entries that cite this one other than by a link."""
        return []

    @staticmethod
    def _view(entry):
        return {"id": entry["id"], "title": entry["title"], "description": entry["description"],
                "path": entry["path"], "status": entry["status"], "tickets": entry["tickets"],
                "verifiedAt": entry["verifiedAt"], "verifiedCommit": entry["verifiedCommit"]}

    def _find(self, entry_id):
        found = [e for e in self.parse() if e["id"] == entry_id]
        if not found:
            raise Refused({"ok": False, "reason": "entry-not-found", "id": entry_id})
        if len(found) > 1:
            raise Refused({"ok": False, "reason": "duplicate-id", "id": entry_id,
                           "paths": sorted(e["path"] for e in found)})
        return found[0]

    LIVE = ()  # statuses that are history, left out of a `--active` index and of a search
    ACTIVE_LEFT_OUT = ()  # types read on demand, never carried in a prompt: left out of a `--active` index too
    ACTIVE_LEFT_OUT_STATUS = ()  # statuses not yet in force: left out of a `--active` index, found by search and show

    def _left_out(self, entry):
        """Whether a `--active` index (what a phase prompt carries) leaves an entry out."""
        return (entry["status"] in self.LIVE or entry["status"] in self.ACTIVE_LEFT_OUT_STATUS
                or entry["type"] in self.ACTIVE_LEFT_OUT)
    MAX_DESCRIPTION = 160  # characters: the line an index shows
    MAX_WORDS = 400  # words of prose in one entry: one concept per file, short enough to open without cost
    ROW = ("id", "path", "description", "status")

    def _max_words(self, entry):
        return self.MAX_WORDS

    @staticmethod
    def _under(entry, under):
        under = (under or "").strip("/")
        return not under or entry["path"].startswith(under + "/")

    def _brief(self, entry):
        return {k: entry[k] for k in self.ROW}

    def _scoped(self, entry, app):
        """Whether an entry is in view for `app` (a bundle with no per-app content shows everything)."""
        return True

    def index(self, ticket=None, active=False, under=None, app=None):
        """Every entry; `active` keeps only what is in force and shrinks each row to id, path, description and
        status (a line an agent can carry in its prompt, then open the entries that bear on its task); `under`
        keeps the entries below one folder."""
        entries = self.parse()
        shown = [e for e in entries if (ticket is None or ticket in e["tickets"]) and self._under(e, under)
                 and self._scoped(e, app)
                 and not (active and self._left_out(e))]
        rows = [self._brief(e) if active else self._view(e) for e in shown]
        return {"ok": True, "dir": self.root, "entries": rows,
                "problems": sum(len(e["problems"]) for e in entries)}

    def outline(self, under="", active=False, app=None):
        """One level of the bundle: the sub-folders of `under` (each with its description and how many entries it
        holds below it) and the entries sitting directly in it. A fixed-size first look, however big the bundle."""
        under = (under or "").strip("/")
        counts, direct, known = {}, [], not under
        for e in self.parse():
            if (active and self._left_out(e)) or not self._scoped(e, app):
                continue
            folder = posixpath.dirname(e["path"])
            if under and not (folder == under or folder.startswith(under + "/")):
                continue
            known = True
            rest = folder[len(under):].lstrip("/")
            if rest:
                name = rest.split("/")[0]
                counts[name] = counts.get(name, 0) + 1
            else:
                direct.append(self._brief(e))
        if not known:
            raise Refused({"ok": False, "reason": "unknown-folder", "folder": under})
        folders = [{"path": posixpath.join(under, n), "description": self._folder_description(posixpath.join(under, n)),
                    "entries": counts[n]} for n in sorted(counts)]
        return {"ok": True, "dir": self.root, "under": under, "description": self._folder_description(under),
                "folders": folders, "entries": direct}

    # ---- search ---------------------------------------------------------------------------
    _STOP = frozenset("a an and are as at be by de des du el en et for from il in is la le les of on or the to un une "
                      "with".split())

    @classmethod
    def _terms(cls, text):
        folded = unicodedata.normalize("NFKD", str(text).lower())
        words = re.findall(r"[a-z0-9]+", "".join(c for c in folded if not unicodedata.combining(c)))
        return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if len(w) > 1 and w not in cls._STOP]

    def search(self, query, under="", limit=8, include_history=False, app=None):
        """The entries that best match some words, ranked (title, description, tags and id weigh more than the
        text; rarer words weigh more), each with a one-line extract. Lexical and deterministic."""
        terms = sorted(set(self._terms(query)))
        if not terms:
            raise Refused({"ok": False, "reason": "empty-query"})
        limit = max(1, min(int(limit), 25))
        pool = [e for e in self.parse() if self._under(e, under) and self._scoped(e, app)
                and (include_history or e["status"] not in self.LIVE)]
        docs = []
        for e in pool:
            tags = (e["fm"] or {}).get("tags") or []
            tags = tags if isinstance(tags, list) else [tags]
            fields = ((3, e["title"]), (2, e["description"]), (2, " ".join(map(str, tags))), (2, e["id"].replace("-", " ")),
                      (1, e["text"]))
            tf = {}
            for weight, text in fields:
                for t in self._terms(text):
                    tf[t] = tf.get(t, 0) + weight
            docs.append((e, tf))
        size = len(docs) or 1
        df = {t: sum(1 for _e, tf in docs if t in tf) for t in terms}
        scored = []
        for e, tf in docs:
            score = sum((1 + math.log(tf[t])) * math.log(1 + size / df[t]) for t in terms if t in tf)
            if score > 0:
                scored.append((-score, e["path"], e))
        scored.sort(key=lambda x: (x[0], x[1]))
        rows = [{**self._brief(e), "score": round(-neg, 2), "snippet": self._snippet(e, terms)}
                for neg, _p, e in scored[:limit]]
        return {"ok": True, "query": query, "total": len(scored), "results": rows}

    def _snippet(self, entry, terms):
        best, hits = "", 0
        for line in re.split(r"(?<=[.!?])\s+|\n+", entry["text"]):
            n = len(set(self._terms(line)) & set(terms))
            if n > hits:
                best, hits = line.strip(), n
        return best[:157] + "..." if len(best) > 160 else best

    # ---- links ----------------------------------------------------------------------------
    _LINK_RE = re.compile(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)")

    def _stems(self, entry):
        return [posixpath.splitext(posixpath.basename(t))[0] for t in self._LINK_RE.findall(entry["rest"])
                if not t.startswith(("http://", "https://"))]

    def _related(self, entry, entries):
        """What an entry cites and what cites it, inside the bundle; links that leave it are listed as paths."""
        by_id = {e["id"]: e for e in entries}
        links, external = [], []
        for target in self._LINK_RE.findall(entry["rest"]):
            if target.startswith(("http://", "https://")):
                continue
            stem = posixpath.splitext(posixpath.basename(target))[0]
            if stem == entry["id"]:
                continue
            if stem in by_id:
                other = by_id[stem]
                row = {"id": stem, "path": other["path"], "title": other["title"]}
                if row not in links:
                    links.append(row)
            elif target not in external:
                external.append(target)
        back = [{"id": e["id"], "path": e["path"], "title": e["title"]} for e in entries
                if e["id"] != entry["id"] and entry["id"] in self._stems(e)]
        return {"links": links, "backlinks": back, "external": external}

    # ---- folder descriptions --------------------------------------------------------------
    def _folder_description(self, folder):
        path = os.path.join(self.root, folder, pilot_checks.INDEX_NAME)
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as handle:
            block, _rest = split_frontmatter(handle.read())
        try:
            fm = parse_frontmatter(block) if block is not None else {}
        except ValueError:
            return ""
        return str(fm.get("description") or "")

    def describe(self, folder, description):
        """Give a folder (or the bundle, with '') the one sentence an outline shows next to it."""
        folder = (folder or "").strip("/")
        description = " ".join(description.split())
        if not description or '"' in description or "\\" in description or len(description) > self.MAX_DESCRIPTION:
            raise Refused({"ok": False, "reason": "bad-description",
                           "hint": f"one sentence of at most {self.MAX_DESCRIPTION} characters, no quote or backslash"})
        entries = self.parse()
        if folder and not any(self._under(e, folder) for e in entries):
            raise Refused({"ok": False, "reason": "unknown-folder", "folder": folder})
        self._set_folder_description(folder, description)
        return {"ok": True, "folder": folder, "description": description, "changed": self.reindex(entries)}

    def _set_folder_description(self, folder, description):
        path = os.path.join(self.root, folder, pilot_checks.INDEX_NAME)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(self._index_head(folder, description) + "\n")

    @staticmethod
    def _index_head(folder, description):
        lines = []
        if folder == "":
            lines.append(f'okf_version: "{OKF_VERSION}"')
        if description:
            lines.append("description: " + json.dumps(description, ensure_ascii=False))
        return "---\n" + "\n".join(lines) + "\n---" if lines else ""

    @property
    def language(self):
        if self._language is None:
            self._language = read_language()
        return self._language

    def _language_findings(self, entries):
        """Warnings: an entry clearly written in English or French when the project's language is the other one."""
        if self.language not in LANG_WORDS:
            return []
        out = []
        for e in entries:
            found = detect_language(e["description"] + " " + e["text"])
            if found and found != self.language:
                out.append({"entry": e["id"], "path": e["path"], "level": "warn", "code": "other-language",
                            "message": f"written in {found}, the project's language is {self.language} (`language` in .pilot/state.json)"})
        return out

    def _size_findings(self, entries):
        """Warnings, never errors: a description longer than an index line, a concept too long to be one concept."""
        out = []
        for e in entries:
            where = {"entry": e["id"], "path": e["path"], "level": "warn"}
            if len(e["description"]) > self.MAX_DESCRIPTION:
                out.append({**where, "code": "long-description",
                            "message": f"{len(e['description'])} characters; an index line stays under {self.MAX_DESCRIPTION}"})
            words, limit = len(e["text"].split()), self._max_words(e)
            if words > limit:
                out.append({**where, "code": "long-entry",
                            "message": f"{words} words; one concept per file, split it or tighten it ({limit} at most)"})
        return out

    LEGACY_FORMATS = {}  # entry type -> the format of `assets/formats.json` a v6 entry of that type follows

    def legacy(self, entries=None):
        """The managed entries still in a pre-v6 format: [{entry, path, format, missing}], `missing` being the frontmatter keys
        and sections the format requires that the file lacks. Only what is absent counts: an invalid value is the checks' business."""
        out = []
        for e in self.parse() if entries is None else entries:
            fmt = self.LEGACY_FORMATS.get(e["type"])
            if not fmt or not e["managed"]:
                continue
            with open(e["abs"], encoding="utf-8") as handle:
                doc = pilot_checks.parse_document(handle.read())
            missing = [p.get("key") or p.get("section") for p in pilot_checks.validate_markdown(fmt, doc, pilot_checks.Ctx(root=os.getcwd()))
                       if p.get("code") in ("missing-frontmatter", "missing-section")]
            if missing:
                out.append({"entry": e["id"], "path": e["path"], "format": fmt, "missing": missing})
        return out

    def _legacy_findings(self, entries):
        """Warnings, never errors: an entry written before v6 lacks parts of its format; only its workflow's `--edit` can rework it."""
        return [{"entry": l["entry"], "path": l["path"], "level": "warn", "code": "legacy-format", "format": l["format"], "missing": l["missing"],
                 "message": f"pre-v6 format, missing {', '.join(l['missing'])}: rework it with its skill's `--edit {l['entry']}`"}
                for l in self.legacy(entries)]

    @staticmethod
    def _report(entries, findings):
        return {"ok": not [f for f in findings if f.get("level") != "warn"], "entries": len(entries), "findings": findings}

    # ---- index.md files -------------------------------------------------------------------
    def _generated_indexes(self, entries):
        """{folder relative to the root ('' for the root): the text its index.md should have}."""
        by_dir, dirs = {}, {""}
        for e in entries:
            d = posixpath.dirname(e["path"])
            by_dir.setdefault(d, []).append(e)
            while d:
                dirs.add(d)
                d = posixpath.dirname(d)
        out = {}
        for d in sorted(dirs):
            lines = ["# " + (posixpath.basename(d) or self.TITLE), ""]
            for sub in sorted(x for x in dirs if x and posixpath.dirname(x) == d):
                n = sum(1 for e in entries if e["path"].startswith(sub + "/"))
                count = f"{n} entr{'y' if n == 1 else 'ies'}"
                about = self._folder_description(sub)
                lines.append(f"* [{posixpath.basename(sub)}]({posixpath.basename(sub)}/) - " + (f"{about} ({count})" if about else count))
            for e in sorted(by_dir.get(d, []), key=lambda x: x["path"]):
                lines.append(f"* [{e['title']}]({posixpath.basename(e['path'])})" + (f" - {e['description']}" if e["description"] else ""))
            head = self._index_head(d, self._folder_description(d))
            out[d] = (head + "\n" if head else "") + "\n".join(lines) + "\n"
        return out

    def reindex(self, entries=None):
        """Write the index.md of every folder (and the root's, which carries `okf_version`); returns the files
        that changed. An index.md in a folder that no longer holds an entry is removed."""
        os.makedirs(self.root, exist_ok=True)  # turning a module on creates its folder: reindex is how
        entries = self.parse() if entries is None else entries
        wanted, changed = self._generated_indexes(entries), []
        for d, text in wanted.items():
            path = os.path.join(self.root, d, pilot_checks.INDEX_NAME)
            old = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    old = handle.read()
            if old != text:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                changed.append(self._rel(path))
        for base, _dirs, names in os.walk(self.root, topdown=False):
            d = os.path.relpath(base, self.root).replace(os.sep, "/")
            d = "" if d == "." else d
            if pilot_checks.INDEX_NAME in names and d not in wanted:
                os.remove(os.path.join(base, pilot_checks.INDEX_NAME))
                changed.append(posixpath.join(d, pilot_checks.INDEX_NAME))
            if d and not os.listdir(base):
                os.rmdir(base)
        return sorted(changed)

    def derive(self, entry, gh, cache):
        """The in-flight overlay of one entry, from its tickets: the most advanced of in-dev < in-review <
        in-qa among its open tickets, or `verified` for a stamped implemented entry whose feature story is done."""
        seen, rank, verified = [], 0, False
        for number in entry["tickets"]:
            if number not in cache:
                cache[number] = gh.get_issue(number)
            raw = cache[number]
            if raw is None:
                seen.append({"number": number, "missing": True})
                continue
            ticket = normalize(raw)
            status = status_of(ticket["labels"])
            level = next((l[6:] for l in sorted(ticket["labels"]) if l.startswith("level:")), "")
            seen.append({"number": number, "state": ticket["state"], "status": status, "level": level})
            if ticket["state"] == "open":
                for lvl, group in ((1, WIKI_IN_DEV), (2, WIKI_IN_REVIEW), (3, WIKI_IN_QA)):
                    if status in group:
                        rank = max(rank, lvl)
            elif {"type:feature", "level:story", "status:done"} <= ticket["labels"]:
                verified = True
        overlay = ("", "in-dev", "in-review", "in-qa")[rank]
        if not overlay and verified and entry["status"] == "implemented" and entry["verifiedAt"]:
            overlay = "verified"
        shown = entry["status"] + (f" · {overlay}" if overlay else "")
        return {"id": entry["id"], "status": entry["status"], "derived": overlay, "display": shown,
                "tickets": seen}

    def _managed(self, entries):
        return [e for e in entries if e["managed"]]

    def status(self, gh, ids=()):
        entries = self._managed(self.parse())
        wanted = [e for e in entries if not ids or e["id"] in ids]
        missing = sorted(set(ids) - {e["id"] for e in wanted})
        if missing:
            raise Refused({"ok": False, "reason": "entry-not-found", "id": missing[0]})
        cache = {}
        return {"ok": True, "entries": [self.derive(e, gh, cache) for e in wanted]}

    def show(self, entry_id, gh):
        entry = self._find(entry_id)
        return {"ok": True, **self._view(entry), "type": entry["type"], "text": entry["text"], "derived": self.derive(entry, gh, {}),
                **self._related(entry, self.parse())}

    def lint(self, gh):
        """The mechanical checks (no judgment): an unreadable entry, a duplicate id, a stale index.md, a promise
        whose tickets are all closed, an implemented entry whose ticket went back before dev."""
        entries = self.parse()
        findings, seen, cache = [], {}, {}
        for e in entries:
            seen.setdefault(e["id"], []).append(e)
        for e in entries:
            where = {"entry": e["id"], "path": e["path"]}
            findings += [{**where, "code": c, "message": m} for c, m in e["problems"]]
            if len(seen[e["id"]]) > 1:
                findings.append({**where, "code": "duplicate-id", "message": "this id is used by %d files" % len(seen[e["id"]])})
            if not e["managed"] or e["status"] not in ("proposed", "specified", "implemented"):
                continue
            if e["status"] in ("proposed", "specified") and not e["tickets"]:
                findings.append({**where, "code": "no-ticket", "message": f"a {e['status']} entry lists no ticket"})
            states = []
            for number in e["tickets"]:
                if number not in cache:
                    cache[number] = gh.get_issue(number)
                raw = cache[number]
                if raw is None:
                    findings.append({**where, "code": "unknown-ticket", "message": f"#{number} does not exist"})
                    continue
                states.append((number, normalize(raw)))
            if e["status"] in ("proposed", "specified") and states and all(t["state"] == "closed" for _n, t in states):
                findings.append({**where, "code": "orphaned-promise",
                                 "message": "every ticket is closed but the entry is still " + e["status"]})
            if e["status"] == "implemented":
                for number, t in states:
                    if t["state"] == "open" and status_of(t["labels"]) in WIKI_PRE_DEV:
                        findings.append({**where, "code": "implemented-but-reopened",
                                         "message": f"#{number} is back at {status_of(t['labels'])}"})
        for d, text in self._generated_indexes(entries).items():
            path = os.path.join(self.root, d, pilot_checks.INDEX_NAME)
            current = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    current = handle.read()
            if current != text:
                findings.append({"path": self._rel(path), "code": "stale-index",
                                 "message": "run `python3 .pilot/pilot.py wiki reindex`"})
        return self._report(entries, findings + self._size_findings(entries) + self._language_findings(entries) + self._legacy_findings(entries))

    def snapshot(self, gh):
        """Every managed entry as the dashboard's wiki document: frontmatter fields, derived status and the
        entry's text (shortened, then dropped, to keep the document under a database document's size)."""
        cache, rows = {}, []
        for e in self._managed(self.parse()):
            d = self.derive(e, gh, cache)
            rows.append({"id": e["id"], "type": e["type"], "hash": entry_hash(e), "title": e["title"], "description": e["description"], "path": e["path"],
                         "status": e["status"], "derived": d["derived"], "display": d["display"],
                         "tickets": e["tickets"], "verifiedAt": e["verifiedAt"], "verifiedBy": e["verifiedBy"], "text": e["text"]})
        doc = {"kind": "wiki", "repo": gh.repo, "at": now_iso(), "total": len(rows), "truncated": False, "entries": rows}
        return self._fit(doc, rows)

    @staticmethod
    def _fit(doc, rows):
        """Shorten, then drop, the entries' text until the document fits a database document."""
        full = [r["text"] for r in rows]
        for cap in (1500, 400, 0):
            for r, text in zip(rows, full):
                r["text"] = text[:cap]
            doc["truncated"] = any(len(t) > cap for t in full)
            if len(json.dumps(doc, ensure_ascii=False).encode("utf-8")) <= WIKI_SNAPSHOT_MAX_BYTES:
                break
        return doc

    # ---- writing --------------------------------------------------------------------------
    @staticmethod
    def _write(path, fm, rest):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("---\n" + dump_frontmatter(fm) + "---\n" + rest)

    def _editable(self, entry_id):
        entry = self._find(entry_id)
        if entry["fm"] is None:
            raise Refused({"ok": False, "reason": "unreadable-frontmatter", "id": entry_id,
                           "problems": [m for _c, m in entry["problems"]]})
        if not entry["managed"]:
            raise Refused({"ok": False, "reason": "not-a-pilot-entry", "id": entry_id})
        return entry

    def set(self, entry_id, status=None, add=(), remove=(), stamp=None, clear_stamp=False, title=None, description=None, by=None):
        """The only writer of an entry's frontmatter (unknown keys are kept as they are). `stamp` is the commit
        a lint verified the entry against; `clear_stamp` forgets it when the entry's text changed."""
        entry = self._editable(entry_id)
        if status is not None and status not in self.STATUSES:
            raise Refused({"ok": False, "reason": "bad-status", "expected": list(self.STATUSES),
                           **({"hint": ", ".join(self.DERIVED_NAMES) + " are derived, never written"} if self.DERIVED_NAMES else {})})
        if status is not None and entry["type"] in self.STATUSLESS:
            raise Refused({"ok": False, "reason": "status-not-allowed", "id": entry_id, "hint": f"a {entry['type']} carries no status"})
        if by is not None and by not in WIKI_VERIFIERS:
            raise Refused({"ok": False, "reason": "bad-verifier", "expected": list(WIKI_VERIFIERS)})
        if stamp:
            if entry["type"] in self.NEVER_STAMPED:
                raise Refused({"ok": False, "reason": "never-stamped", "id": entry_id, "hint": f"nothing in the code verifies a {entry['type']}"})
            if (status or entry["status"]) != self.STAMP_STATUS:
                raise Refused({"ok": False, "reason": "stamp-needs-status", "id": entry_id, "status": status or entry["status"],
                               "hint": f"an entry is verified when it is {self.STAMP_STATUS}"})
        fm = entry["fm"]
        pilot = dict(fm["pilot"])
        if status:
            pilot["status"] = status
            fm["status"] = self.OKF_STATUS[status]
        tickets = [n for n in entry["tickets"] if n not in set(remove)]
        tickets += [n for n in add if n not in tickets]
        pilot["tickets"] = tickets
        if title:
            fm["title"] = title
        if description:
            fm["description"] = description
        if clear_stamp:
            fm.pop("verified", None)
            pilot.pop("verifiedCommit", None)
        if stamp:
            fm["verified"] = {"by": by or WIKI_VERIFIER, "at": now_iso()}
            pilot["verifiedCommit"] = stamp
        fm["pilot"] = pilot
        self._write(entry["abs"], fm, entry["rest"])
        self.reindex()
        after = self._find(entry_id)
        return {"ok": True, "id": entry_id, "status": after["status"], "tickets": after["tickets"],
                "verifiedAt": after["verifiedAt"], "verifiedCommit": after["verifiedCommit"]}

    def _path_ok(self, rel):
        return True

    def add(self, path, title, description, status=None, tickets=(), body="", typ=None):
        """Create an entry: `<domain>/<id>.md` under the wiki root, then refresh the indexes."""
        rel = path.replace(os.sep, "/")
        stem = posixpath.splitext(posixpath.basename(rel))[0]
        if (not rel.endswith(".md") or rel.startswith("/") or ".." in rel.split("/")
                or posixpath.basename(rel) in WIKI_RESERVED or not WIKI_ID_RE.match(stem)):
            raise Refused({"ok": False, "reason": "bad-path", "path": path,
                           "hint": self.PATH_HINT})
        if not self._path_ok(rel):
            raise Refused({"ok": False, "reason": "bad-path", "path": path, "hint": self.PATH_HINT})
        kind = typ or self._type_of(rel)
        if kind in self.STATUSLESS:
            if status:
                raise Refused({"ok": False, "reason": "status-not-allowed", "hint": f"a {kind} carries no status"})
        elif status not in self.STATUSES:
            raise Refused({"ok": False, "reason": "bad-status", "expected": list(self.STATUSES)})
        if not title.strip() or not description.strip():
            raise Refused({"ok": False, "reason": "title-and-description-required"})
        os.makedirs(self.root, exist_ok=True)
        entries = self.parse()
        if any(e["id"] == stem for e in entries):
            raise Refused({"ok": False, "reason": "duplicate-id", "id": stem})
        target = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        fm = {"type": kind, "title": title.strip(), "description": description.strip()}
        if status:
            fm["status"] = self.OKF_STATUS[status]
        fm["pilot"] = ({"status": status} if status else {}) | {"tickets": list(tickets)}
        self._write(target, fm, ("\n" + body.strip() + "\n") if body.strip() else "")
        self.reindex()
        return {"ok": True, "id": stem, "path": rel, "status": status or ""}

    def _max_words(self, entry):
        return {"ADR": 600, "Architecture": 800, "Runbook": 1500, "UserFlow": 800}.get(entry["type"], self.MAX_WORDS)

    def _type_of(self, rel):
        return self.DEFAULT_TYPE

    def remove(self, entry_id):
        """Delete an entry: a retired entry is gone, not kept as history. Refused while another entry cites it, and
        for the entries a bundle never deletes."""
        entry = self._editable(entry_id)
        refusal = self._removal_refusal(entry)
        if refusal:
            raise Refused({"ok": False, "reason": refusal[0], "id": entry_id, "hint": refusal[1]})
        entries = self.parse()
        cited = sorted({c["id"] for c in self._related(entry, entries)["backlinks"]} | set(self._extra_citers(entry, entries)))
        if cited:
            raise Refused({"ok": False, "reason": "cited", "id": entry_id, "citedBy": cited,
                           "hint": "edit or remove the entries that cite it first"})
        os.remove(entry["abs"])
        self.reindex()
        return {"ok": True, "id": entry_id, "removed": entry["path"]}

    def migrate(self):
        """Convert a wiki written in the earlier format (several `## Title {#id}` entries per page, each followed by
        a `<!-- wiki: ... -->` line) into OKF files, one per entry, and write the indexes."""
        head_re = re.compile(r"^##\s+(.+?)\s*\{#([a-z0-9][a-z0-9-]*)\}\s*$")
        meta_re = re.compile(r"^<!--\s*wiki:\s*(.*?)\s*-->\s*$")
        if not os.path.isdir(self.root):
            raise Refused({"ok": False, "reason": "wiki-absent", "dir": self.root})
        created, removed, skipped = [], [], []
        for base, _dirs, names in sorted(os.walk(self.root)):
            for name in sorted(names):
                if not name.endswith(".md") or name in WIKI_RESERVED:
                    continue
                path = os.path.join(base, name)
                with open(path, encoding="utf-8") as handle:
                    text = handle.read()
                if split_frontmatter(text)[0] is not None:
                    continue
                lines, found, fenced = text.split("\n"), [], False
                for n, line in enumerate(lines):
                    if line.lstrip().startswith(("```", "~~~")):
                        fenced = not fenced
                    head = None if fenced else head_re.match(line)
                    if head and n + 1 < len(lines) and meta_re.match(lines[n + 1]):
                        found.append((n, head.group(1), head.group(2), dict(re.findall(r"(\w+)=(\S*)", meta_re.match(lines[n + 1]).group(1)))))
                rel_dir = posixpath.dirname(self._rel(path)) or "general"
                if not found and name == "README.md" and base == self.root:
                    os.remove(path)
                    removed.append(self._rel(path))
                    continue
                if not found:
                    skipped.append(self._rel(path))
                    continue
                for k, (n, title, eid, meta) in enumerate(found):
                    end = found[k + 1][0] if k + 1 < len(found) else len(lines)
                    cut = next((m for m in range(n + 2, end) if lines[m].startswith("## ")), end)
                    body = "\n".join(lines[n + 2:cut]).strip()
                    first = re.split(r"(?<=[.!?])\s", body.replace("\n", " "), maxsplit=1)[0].strip() if body else ""
                    status = meta.get("status", "")
                    if status not in self.STATUSES:
                        skipped.append(f"{self._rel(path)}#{eid} (status {status!r})")
                        continue
                    target = os.path.join(self.root, *rel_dir.split("/"), eid + ".md")
                    if os.path.exists(target):
                        skipped.append(f"{self._rel(path)}#{eid} (already exists)")
                        continue
                    tickets = [int(t) for t in re.findall(r"#(\d+)", meta.get("tickets", ""))]
                    pilot = {"status": status, "tickets": tickets}
                    fm = {"type": self.DEFAULT_TYPE, "title": title, "description": (first or title)[:300],
                          "status": self.OKF_STATUS[status]}
                    if meta.get("verifiedAt") and meta.get("verifiedCommit"):
                        fm["verified"] = {"by": WIKI_VERIFIER, "at": meta["verifiedAt"]}
                        pilot["verifiedCommit"] = meta["verifiedCommit"]
                    fm["pilot"] = pilot
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    self._write(target, fm, ("\n" + body + "\n") if body else "")
                    created.append(self._rel(target))
                os.remove(path)
                removed.append(self._rel(path))
        changed = self.reindex()
        return {"ok": True, "created": created, "removed": removed, "skipped": skipped, "indexes": changed}


class Wiki:
    """The functional wiki: the vision, user flows, features and personas, one markdown file each (formats `vision`, `uf`, `feat`, `persona`
    of `formats.json`), the file name starting with the id. The frontmatter is flat (`id`, `title`, `status`, + `userflow` or `personas`);
    this class is the only writer of `status` and `title`. A user flow's features and a persona's flows are derived from the links the
    features and flows carry, never stored."""

    FOLDERS = {"FEAT": "feat", "UF": "uf", "PERSONA": "persona"}

    def __init__(self, root=None):
        self.root = root or WIKI_DIR

    def _statuses(self, kind):
        return pilot_checks.formats()["formats"][kind.lower()]["frontmatter"]["status"][5:].split(",")

    def parse(self):
        """Every entry: {id, type, path (under the wiki folder), abs, title, status, userflow, personas, text, problems}."""
        if not os.path.isdir(self.root):
            raise Refused({"ok": False, "reason": "wiki-absent", "dir": self.root, "hint": "run /pilot-init (it creates wiki/)"})
        paths = [os.path.join(self.root, "VISION.md")] + [q for d in self.FOLDERS.values() for q in sorted(glob.glob(os.path.join(self.root, d, "*.md")))]
        entries = []
        for path in paths:
            if not os.path.exists(path):
                continue
            rel = os.path.relpath(path, self.root).replace(os.sep, "/")
            kind = pilot_checks.wiki_kind(rel)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            doc = pilot_checks.parse_document(text)
            fv = lambda key: pilot_checks.front_value(doc["front"], key)
            entry = {"id": fv("id") or "", "type": kind[0] if kind else "", "path": rel, "abs": path, "title": fv("title") or "", "status": fv("status") or "",
                     "userflow": fv("userflow") if fv("userflow") not in (None, "", "null") else None,
                     "personas": re.findall(r"PERSONA-\d+", fv("personas") or ""), "text": text, "problems": []}
            if not kind:
                entry["problems"].append("not-a-wiki-entry")
            entries.append(entry)
        return entries

    def _find(self, ident):
        found = [e for e in self.parse() if e["id"] == ident]
        if not found:
            raise Refused({"ok": False, "reason": "entry-not-found", "id": ident})
        if len(found) > 1:
            raise Refused({"ok": False, "reason": "duplicate-id", "id": ident, "paths": sorted(e["path"] for e in found)})
        return found[0]

    @staticmethod
    def _view(e):
        return {k: e[k] for k in ("id", "type", "title", "status", "path")} | ({"userflow": e["userflow"]} if e["type"] == "FEAT" else {}) | (
            {"personas": e["personas"]} if e["type"] == "UF" else {})

    def index(self, type=None):
        """Every entry in one line: id, type, title, status, its link (a feature's flow, a flow's personas). No GitHub call."""
        rows = [self._view(e) for e in self.parse() if not type or e["type"] == type.upper()]
        return {"ok": True, "total": len(rows), "entries": rows}

    def next_id(self, kind):
        kind = kind.upper()
        if kind not in self.FOLDERS:
            raise Refused({"ok": False, "reason": "unknown-type", "expected": sorted(self.FOLDERS)})
        used = [int(m.group(1)) for e in self.parse() if e["type"] == kind for m in [re.fullmatch(rf"{kind}-(\d+)", e["id"])] if m]
        # a number is never reused: the highest of the files in the wiki and of the ids git ever had under the folder
        log = subprocess.run(["git", "log", "--all", "--name-only", "--format=", "--", f"{self.root}/{self.FOLDERS[kind]}"], capture_output=True, text=True)
        used += [int(n) for n in re.findall(rf"{kind}-(\d+)", log.stdout)] if log.returncode == 0 else []
        n = max(used, default=0) + 1
        return {"ok": True, "type": kind, "next": f"{kind}-{n:03d}"}

    def show(self, ident, gh=None):
        e = self._find(ident)
        out = {"ok": True, **self._view(e), "text": e["text"]}
        entries = self.parse()
        if e["type"] == "UF":
            out["features"] = [x["id"] for x in entries if x["type"] == "FEAT" and x["userflow"] == e["id"]]
        if e["type"] == "PERSONA":
            out["flows"] = [x["id"] for x in entries if x["type"] == "UF" and e["id"] in x["personas"]]
        return out

    def search(self, query, limit=8):
        terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
        scored = []
        for e in self.parse():
            low = e["text"].lower()
            score = sum(low.count(t) + 3 * e["title"].lower().count(t) for t in terms)
            if score:
                scored.append((score, e))
        scored.sort(key=lambda x: (-x[0], x[1]["id"]))
        return {"ok": True, "query": query, "results": [self._view(e) | {"score": sc} for sc, e in scored[:limit]]}

    def set(self, ident, status=None, title=None):
        """Rewrite `status` and/or `title` in an entry's frontmatter: the only writer of them."""
        e = self._find(ident)
        if status is not None and e["type"] == "VISION":
            raise Refused({"ok": False, "reason": "vision-has-no-status", "id": ident})
        if status is not None and status not in self._statuses(pilot_checks.wiki_kind(e["path"])[1]):
            raise Refused({"ok": False, "reason": "bad-status", "id": ident, "expected": self._statuses(pilot_checks.wiki_kind(e["path"])[1])})
        block, rest = pilot_checks.split_front(e["text"])
        for key, value in (("status", status), ("title", title)):
            if value is None:
                continue
            line = f'{key}: "{value}"' if key == "title" else f"{key}: {value}"
            block, n = re.subn(rf"(?m)^{key}\s*:.*$", lambda _m: line, block, count=1)
            if not n:
                raise Refused({"ok": False, "reason": "no-frontmatter-key", "id": ident, "key": key})
        with open(e["abs"], "w", encoding="utf-8") as handle:
            handle.write(f"---\n{block}\n---\n{rest}")
        return {"ok": True, **self._view(self._find(ident))}

    def lint(self, gh=None):
        """The mechanical checks, no judgment: each entry against its format, id in the file name, ids unique, links that resolve."""
        entries, problems = self.parse(), []
        ids = {}
        for e in entries:
            kind = pilot_checks.wiki_kind(e["path"])
            if not kind:
                problems.append({"code": "not-a-wiki-entry", "entry": e["path"]})
                continue
            doc = pilot_checks.parse_document(e["text"])
            problems += [dict(p, entry=e["path"]) for p in pilot_checks.validate_markdown(kind[1], doc, pilot_checks.Ctx())]
            name = posixpath.basename(e["path"])
            if kind[0] != "VISION" and not (name.startswith(f"{e['id']}-") or name == f"{e['id']}.md"):
                problems.append({"code": "id-not-in-file-name", "entry": e["path"], "id": e["id"]})
            if e["id"] in ids:
                problems.append({"code": "duplicate-entry-id", "entry": e["path"], "id": e["id"], "other": ids[e["id"]]})
            ids[e["id"]] = e["path"]
        for e in entries:
            if e["userflow"] and e["userflow"] not in ids:
                problems.append({"code": "userflow-not-found", "entry": e["path"], "userflow": e["userflow"]})
            problems += [{"code": "persona-not-found", "entry": e["path"], "persona": p} for p in e["personas"] if p not in ids]
        return {"ok": not problems, "total": len(entries), "problems": problems}

    def snapshot(self, gh=None):
        rows = [self._view(e) for e in self.parse()]
        return {"kind": "wiki", "at": now_iso(), "total": len(rows), "truncated": False, "entries": rows}

    def legacy(self):
        return []


ARCH_STATUSES = ("proposed", "provisional", "accepted", "superseded")  # `provisional`: an express ADR, not in force until its catch-up
ARCH_OKF_STATUS = {"proposed": "draft", "provisional": "draft", "accepted": "stable", "superseded": "deprecated"}  # OKF has no "superseded": a replaced entry is `deprecated` there


class Architecture(Bundle):
    """The architecture module's bundle: `architecture/overview.md`, `guidelines/<id>.md` (rules to respect),
    `reference/<id>.md` (how the code is built today: stack and versions, data model, structure), `adr/<NNNN-title>.md` (why a choice was made) and `runbooks/<id>.md`
    (how to operate: deploy, onboard; read on demand, never carried in a prompt).
    Same OKF files, same frontmatter writer, same indexes as the wiki; its own statuses (an ADR is accepted, then
    deprecated or superseded by a later one, and never edited in between), no ticket-driven checks."""
    TITLE = "Architecture"
    ABSENT = "architecture-absent"
    ABSENT_HINT = "run /pilot-technical-frame (it turns the architecture module on and creates architecture/)"
    PATH_HINT = ("overview.md, guidelines/<id>.md, reference/<id>.md, adr/<NNNN-title>.md or runbooks/<id>.md; for one app of a monorepo, the same under "
                 "apps/<app>/ with its overview named <app>-overview.md (an id is unique across the whole bundle)")

    @staticmethod
    def _layout_ok(parts, app=None):
        if len(parts) == 1:
            return parts[0] == ("overview.md" if app is None else f"{app}-overview.md")
        return len(parts) == 2 and parts[0] in ("guidelines", "reference", "adr", "runbooks")

    def _path_ok(self, rel):
        parts = rel.split("/")
        if parts[0] == "apps":
            return len(parts) >= 3 and bool(WIKI_ID_RE.match(parts[1])) and self._layout_ok(parts[2:], parts[1])
        return self._layout_ok(parts)

    def _scoped(self, entry, app):
        """The transversal entries plus those of one app (`apps/<app>/…`); none of the other apps'."""
        if not app:
            return True
        parts = entry["path"].split("/")
        return parts[0] != "apps" or (len(parts) > 1 and parts[1] == app)

    INVENTORY_MAX = 200

    def inventory(self, root="."):
        """What the project already has that could become architecture entries, as outlines only — a path, a size, a
        title, a first line — so a first look costs nothing however much there is: the apps, `docs/**` and each app's own
        `README.md`/`CLAUDE.md`/`docs/**`, and whether the `PILOT:ARCHITECTURE`/`PILOT:COMMANDS` blocks of `CLAUDE.md`
        and `README.md` are placeholders, pointers or the project's own content."""
        apps = set()
        apps_dir = os.path.join(root, "apps")
        if os.path.isdir(apps_dir):
            apps |= {n for n in os.listdir(apps_dir) if os.path.isdir(os.path.join(apps_dir, n)) and not n.startswith(".")}
        try:
            with open(os.path.join(root, STATE_PATH), encoding="utf-8") as handle:
                listed = json.load(handle).get("apps")
            apps |= {a["name"] for a in listed if isinstance(a, dict) and a.get("name")} if isinstance(listed, list) else set()
        except (OSError, ValueError, AttributeError):
            pass
        found = []
        candidates = []
        for base, _dirs, names in os.walk(os.path.join(root, "docs")):
            candidates += [os.path.join(base, n) for n in names if n.endswith(".md")]
        for app in sorted(apps):
            for name in ("README.md", "CLAUDE.md"):
                candidates.append(os.path.join(apps_dir, app, name))
            for base, _dirs, names in os.walk(os.path.join(apps_dir, app, "docs")):
                candidates += [os.path.join(base, n) for n in names if n.endswith(".md")]
        for path in sorted(set(candidates)):
            if not os.path.isfile(path):
                continue
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
            title = next((l.lstrip("# ").strip() for l in text.split("\n") if l.startswith("#")), "")
            first = next((l.strip() for l in text.split("\n") if l.strip() and not l.startswith(("#", "---", "<!--"))), "")
            parts = rel.split("/")
            found.append({"path": rel, "bytes": len(text.encode("utf-8")), "title": title[:120], "summary": first[:160],
                          "app": parts[1] if parts[0] == "apps" and len(parts) > 2 else ""})
        blocks = {}
        for name in ("CLAUDE.md", "README.md"):
            try:
                with open(os.path.join(root, name), encoding="utf-8") as handle:
                    text = handle.read()
            except OSError:
                continue
            for marker in ("ARCHITECTURE", "COMMANDS"):
                m = re.search(r"<!-- PILOT:%s:START -->\n(.*?)\n<!-- PILOT:%s:END -->" % (marker, marker), text, flags=re.S)
                if not m:
                    state = "absent"
                elif "pilot-init-archi" in m.group(1):
                    state = "placeholder"
                elif "/pilot-architecture" in m.group(1) or "architecture/" in m.group(1):
                    state = "pointer"
                else:
                    state = "filled"
                blocks[f"{name}:{marker}"] = state
        return {"ok": True, "apps": sorted(apps), "docs": found[:self.INVENTORY_MAX], "truncated": len(found) > self.INVENTORY_MAX,
                "blocks": blocks}

    def next_number(self):
        """The next free ADR number, counted across the whole bundle (an app's ADRs share the sequence)."""
        used = [int(m.group(1)) for e in self.parse() for m in [re.match(r"(\d{4})-", e["id"])] if m]
        return {"ok": True, "next": "%04d" % (max(used, default=0) + 1)}
    DIR = ARCH_DIR
    STATUSES = ARCH_STATUSES
    STATUSLESS = ()
    NEVER_STAMPED = ()
    STAMP_STATUS = "accepted"
    OKF_STATUS = ARCH_OKF_STATUS
    DEFAULT_TYPE = "Guideline"
    LEGACY_FORMATS = {"Guideline": "frame", "ADR": "adr-local"}
    DERIVED_NAMES = ()
    LIVE = ("superseded",)

    def _removal_refusal(self, entry):
        if entry["id"] == "overview":
            return ("overview-never-removed", "the root overview is edited, never removed")
        if entry["type"] == "ADR" and entry["status"] == "accepted":
            return ("accepted-adr", "an accepted ADR is retired by a new one that supersedes it (the plan workflow writes it)")
        if entry["status"] == "superseded":
            return ("superseded-is-history", "a superseded ADR stays as the history of the decision that replaced it")
        return None
    ACTIVE_LEFT_OUT = ("Runbook",)
    ACTIVE_LEFT_OUT_STATUS = ("proposed", "provisional")

    def _type_of(self, rel):
        parts = rel.split("/")
        stem = posixpath.splitext(parts[-1])[0]
        if "adr" in parts[:-1]:
            return "ADR"
        if "runbooks" in parts[:-1]:
            return "Runbook"
        if "reference" in parts[:-1]:
            return "Reference"
        return "Architecture" if stem == "overview" or stem.endswith("-overview") else self.DEFAULT_TYPE

    def show(self, entry_id, gh=None):
        entry = self._find(entry_id)
        pilot = (entry["fm"] or {}).get("pilot") or {}
        return {"ok": True, **self._view(entry), "type": entry["type"], "text": entry["text"],
                "supersedes": pilot.get("supersedes") or "", "supersededBy": pilot.get("supersededBy") or "",
                **self._related(entry, self.parse())}

    def snapshot(self, repo):
        """Every managed entry as the dashboard's architecture document (no GitHub call): frontmatter fields, the
        supersession links and the entry's text, shortened to fit."""
        rows = []
        for e in self._managed(self.parse()):
            fm = e["fm"]["pilot"] if isinstance(e.get("fm"), dict) and isinstance(e["fm"].get("pilot"), dict) else {}
            rows.append({"id": e["id"], "title": e["title"], "description": e["description"], "path": e["path"],
                         "status": e["status"], "tickets": e["tickets"], "supersedes": str(fm.get("supersedes") or ""),
                         "supersededBy": str(fm.get("supersededBy") or ""), "verifiedAt": e["verifiedAt"], "verifiedBy": e["verifiedBy"], "text": e["text"]})
        doc = {"kind": "architecture", "repo": repo, "at": now_iso(), "total": len(rows), "truncated": False,
               "entries": rows}
        return self._fit(doc, rows)

    def supersede(self, new_id, old_id):
        """A new ADR replaces an accepted one: the old becomes `superseded` (and links forward), the new links back."""
        if new_id == old_id:
            raise Refused({"ok": False, "reason": "same-entry", "id": new_id})
        new, old = self._editable(new_id), self._editable(old_id)
        if old["status"] != "accepted":
            raise Refused({"ok": False, "reason": "not-accepted", "id": old_id, "status": old["status"],
                           "hint": "only an accepted entry is superseded"})
        if new["status"] not in ("proposed", "accepted"):
            raise Refused({"ok": False, "reason": "cannot-supersede-with", "id": new_id, "status": new["status"]})
        old_fm, new_fm = old["fm"], new["fm"]
        old_fm["status"] = self.OKF_STATUS["superseded"]
        old_fm["pilot"] = {**old_fm["pilot"], "status": "superseded", "supersededBy": new_id}
        new_fm["pilot"] = {**new_fm["pilot"], "supersedes": old_id}
        self._write(old["abs"], old_fm, old["rest"])
        self._write(new["abs"], new_fm, new["rest"])
        self.reindex()
        return {"ok": True, "id": new_id, "supersedes": old_id}

    def lint(self, gh=None):
        """The mechanical checks (no judgment, no GitHub): an unreadable entry, a duplicate id, a stale index.md, and
        supersession that does not hold together (a superseded entry with no successor, a link to nothing)."""
        entries = self.parse()
        findings, seen = [], {}
        for e in entries:
            seen.setdefault(e["id"], []).append(e)
        by_id = {e["id"]: e for e in entries if e["managed"]}
        for e in entries:
            where = {"entry": e["id"], "path": e["path"]}
            findings += [{**where, "code": c, "message": m} for c, m in e["problems"]]
            if len(seen[e["id"]]) > 1:
                findings.append({**where, "code": "duplicate-id", "message": "this id is used by %d files" % len(seen[e["id"]])})
            if not e["managed"]:
                continue
            pilot = e["fm"]["pilot"]
            by, sup = pilot.get("supersededBy") or "", pilot.get("supersedes") or ""
            if e["status"] == "superseded" and not by:
                findings.append({**where, "code": "missing-supersededBy", "message": "a superseded entry names the one that replaces it"})
            if by and (by not in by_id or by_id[by]["fm"]["pilot"].get("supersedes") != e["id"]):
                findings.append({**where, "code": "supersession-mismatch", "message": f"{by} does not say it supersedes this entry"})
            if by and e["status"] != "superseded":
                findings.append({**where, "code": "supersession-mismatch", "message": "supersededBy is set but the status is not superseded"})
            if sup and (sup not in by_id or by_id[sup]["status"] != "superseded" or by_id[sup]["fm"]["pilot"].get("supersededBy") != e["id"]):
                findings.append({**where, "code": "supersession-mismatch", "message": f"{sup} is not a superseded entry pointing back here"})
        for d, text in self._generated_indexes(entries).items():
            path = os.path.join(self.root, d, pilot_checks.INDEX_NAME)
            current = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    current = handle.read()
            if current != text:
                findings.append({"path": self._rel(path), "code": "stale-index", "message": "run `python3 .pilot/pilot.py arch reindex`"})
        return self._report(entries, findings + self._size_findings(entries) + self._language_findings(entries) + self._legacy_findings(entries))

    def migrate(self):
        raise Refused({"ok": False, "reason": "not-applicable", "hint": "the architecture bundle has no earlier format"})


def repo_from_remote(url):
    match = REMOTE_RE.search(url.strip())
    return f"{match.group(1)}/{match.group(2)}" if match else None


def resolve_repo():
    """owner/repo of the current directory, from the git remote.

    `gh repo view` is avoided: it uses GraphQL, which Claude Code sessions block.
    """
    proc = subprocess.run(["git", "config", "--get", "remote.origin.url"],
                          capture_output=True, text=True)
    repo = repo_from_remote(proc.stdout) if proc.returncode == 0 else None
    if not repo:
        raise GhError("cannot resolve the repository from remote.origin.url; pass --repo owner/repo")
    return repo


def build_parser():
    parser = argparse.ArgumentParser(prog="pilot.py", description=__doc__.split("\n")[0])
    parser.add_argument("--repo", help="owner/repo (default: git remote of the current directory)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *a, **k: _add(*a, parents=[common], **k)
    try:
        phases = sorted(w for w, wf in load_workflows().items() if (wf.get("contract") or {}).get("claims"))
    except Refused:
        phases = []
    p = sub.add_parser("pool")
    p.add_argument("phase", choices=phases)
    p.add_argument("--limit", type=int, default=5)
    p = sub.add_parser("resolve")
    p.add_argument("phase", choices=phases)
    p.add_argument("issue", type=int)
    p.add_argument("--resume", action="store_true")
    p = sub.add_parser("claim")
    p.add_argument("phase", choices=phases)
    p.add_argument("issue", type=int)
    p.add_argument("--mode", required=True,
                   choices=["fresh", "resume-orphaned", "resume-cleared"])
    p = sub.add_parser("set")
    p.add_argument("issue", type=int)
    p.add_argument("--status", help="a status name (e.g. building) or 'none'")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--assign-me", action="store_true")
    group.add_argument("--unassign", action="store_true")
    p.add_argument("--add", action="append", default=[])
    p.add_argument("--remove", action="append", default=[])
    p.add_argument("--close", action="store_true")
    p.add_argument("--pr", type=int, help="the open PR of this ticket, forwarded in the event")
    p = sub.add_parser("proto-pack")
    p.add_argument("issue", type=int, help="the prototype's run issue")
    p.add_argument("--html", required=True, help="the mockup, one self-contained HTML file")
    p.add_argument("--out", required=True, help="directory for the documents to write to the cockpit")
    p.add_argument("--brief")
    p.add_argument("--height", type=int)
    p = sub.add_parser("event")
    p.add_argument("issues", type=int, nargs="+")
    p.add_argument("--action", required=True, help="what happened, e.g. created or approved")
    p.add_argument("--phase", help="e.g. discovery")
    p = sub.add_parser("snapshot")
    p.add_argument("--out", help="write the document to this file and print only a summary (with `history_failed` and `runs_failed`: the tickets whose stage history or run comment could not be read)")
    p = sub.add_parser("doctor")
    p.add_argument("--verbose", action="store_true", help="list every check, not only failures")
    p.add_argument("--no-wiki", action="store_true", help="skip the wiki check (a wiki skill repairing a missing wiki/)")
    p = sub.add_parser("flow")
    p.add_argument("action", choices=["doc"], help="doc: the dashboard's `flowRuns` document of a run of a user flow")
    p.add_argument("--in", dest="input", required=True, metavar="FILE", help='{"flow": ID, "personas": [each persona run], "report": the consolidation, "reportUrl": …}')
    p.add_argument("--out", help="write the document to this file and print only a summary")
    p.add_argument("--dir", default=WIKI_DIR, help="the wiki folder")
    p = sub.add_parser("module")
    p.add_argument("action", choices=["list", "enable", "disable"])
    p.add_argument("name", nargs="?", choices=list(MODULES))
    p.add_argument("--with-requires", action="store_true", help="enable: turn the modules it needs on too")
    def index_flags(w, app=False):
        if app:
            w.add_argument("--app", metavar="APP", help="the transversal entries plus those of this app (apps/<APP>/…)")
        w.add_argument("--active", action="store_true", help="only what is in force, one short row each")
        w.add_argument("--under", metavar="FOLDER", help="only the entries below this folder")
        w.add_argument("--depth", type=int, choices=[1], help="one level: the sub-folders (description, entry count) and the entries directly here")

    def read_cmds(ws, app=False):
        w = ws.add_parser("search", help="the entries that best match some words, ranked, with an extract")
        w.add_argument("query")
        if app:
            w.add_argument("--app", metavar="APP", help="the transversal entries plus those of this app")
        w.add_argument("--under", metavar="FOLDER")
        w.add_argument("--limit", type=int, default=8)
        w.add_argument("--all", action="store_true", help="include entries that are history (superseded)")
        w = ws.add_parser("describe", help="the one sentence an outline shows next to a folder ('' for the bundle)")
        w.add_argument("folder")
        w.add_argument("description")

    p = sub.add_parser("contract", help="a workflow's contract (consumes, claims, produces), or all of them and the check that they compose")
    p.add_argument("workflow", nargs="?")
    p = sub.add_parser("workflow", help="the workflows as data: list them, show one (or one step), check them")
    p.add_argument("action", choices=["list", "show", "check"])
    p.add_argument("id", nargs="?")
    p.add_argument("--step", help="show: one step, in the form a runner needs (id or number)")
    p.add_argument("--raw", action="store_true", help="show: the source (pattern, params, own steps) instead of the expanded workflow")
    p = sub.add_parser("run", help="a run of a workflow: its state is one JSON comment on its issue")
    rs = p.add_subparsers(dest="run_cmd", required=True)
    w = rs.add_parser("start", parents=[common])
    w.add_argument("workflow")
    w.add_argument("--issue", type=int, help="the ticket it works (default: a new `run` issue)")
    w.add_argument("--title")
    w.add_argument("--data", help="JSON object kept in the run (e.g. the executant)")
    w.add_argument("--session-id", help="overrides the id the environment gives the session")
    w.add_argument("--session-url", help="overrides the URL the environment gives the session")
    rs.add_parser("session", help="the session this process would record on a run (kind, id, url), read from the environment: no GitHub call")
    w = rs.add_parser("show", parents=[common])
    w.add_argument("issue", type=int)
    w = rs.add_parser("note", parents=[common], help="record an assumption, or a value later steps need")
    w.add_argument("issue", type=int)
    w.add_argument("--assumption", action="append", help="repeatable: every one is kept, in order")
    w.add_argument("--data", help="JSON object merged into the run's data")
    w = rs.add_parser("advance", parents=[common], help="the next step, decided by the workflow's data")
    w.add_argument("issue", type=int)
    w.add_argument("--result", required=True, help="ok | skip | loop | fail | blocked | reject:<label>")
    w.add_argument("--note")
    w.add_argument("--override", help="with --result ok: a human's reason to advance past the recorded failing outcome of a check or judge (kept in the history)")
    w.add_argument("--question", help="with --result blocked: the question (only a step that carries `ask`)")
    w.add_argument("--problem", action="append", help="with --result fail: a `code: message` of the failing check, judge or validator (repeatable)")
    w = rs.add_parser("answer", parents=[common], help="the human's answer to the run's open question; the run continues")
    w.add_argument("issue", type=int)
    w.add_argument("--text", required=True)
    w = rs.add_parser("park", parents=[common], help="commit the run's working tree on pilot-run/<n> and push it")
    w.add_argument("issue", type=int)
    w = rs.add_parser("restore", parents=[common], help="bring the parked branch back onto the current branch")
    w.add_argument("issue", type=int)
    w = rs.add_parser("resume", parents=[common])
    w.add_argument("issue", type=int)
    w.add_argument("--session-id", help="overrides the id the environment gives the session")
    w.add_argument("--session-url", help="overrides the URL the environment gives the session")
    w = rs.add_parser("end", parents=[common])
    w.add_argument("issue", type=int)
    w.add_argument("--result", help="e.g. accepted, rejected, ok, ko")
    w.add_argument("--record", help="a JSON file kept in the run's last comment (a Recette's record)")
    p = sub.add_parser("ticket", help="create a ticket, or the two human closings of one")
    ts = p.add_subparsers(dest="ticket_cmd", required=True)
    w = ts.add_parser("create", parents=[common])
    w.add_argument("--level", required=True, choices=list(LEVELS))
    w.add_argument("--type", default=None, choices=["feature", "tech"], dest="kind", help="default: the parent's type")
    w.add_argument("--title", required=True)
    w.add_argument("--body", default="")
    w.add_argument("--status", required=True)
    w.add_argument("--parent", type=int)
    w.add_argument("--priority", choices=["P0", "P1", "P2"])
    w.add_argument("--label", action="append", default=[], help="express, fix, gap, auto-merge")
    w.add_argument("--scope", default="", help="csv of the ticket's scope terms, stored in the body for the build")
    w.add_argument("--globs", default="", help="csv of the path globs the build may change, stored in the body")
    w = ts.add_parser("scope", parents=[common], help="store a scope and globs in an existing ticket's body")
    w.add_argument("issue", type=int)
    w.add_argument("--scope", default="")
    w.add_argument("--globs", default="")
    for name in ("drop", "merged"):
        w = ts.add_parser(name, parents=[common])
        w.add_argument("issue", type=int)
    p = sub.add_parser("pr", help="open a PR, read its CI verdict, merge it once the CI is green")
    ps = p.add_subparsers(dest="pr_cmd", required=True)
    w = ps.add_parser("open", parents=[common])
    w.add_argument("--branch", required=True)
    w.add_argument("--title", required=True)
    w.add_argument("--body", default="")
    w.add_argument("--base", default="main")
    w.add_argument("--run", type=int, help="the run to note the PR number in (`data.pr`), which a `*.pr-ci` check then reads")
    w = ps.add_parser("ci", parents=[common])
    w.add_argument("number", type=int)
    w = ps.add_parser("merge", parents=[common])
    w.add_argument("number", type=int)
    w.add_argument("--method", choices=["squash", "rebase", "merge"], default="squash")
    w.add_argument("--require-ticket", action="store_true", help="refuse before merging when the PR body has no `Ticket: #N` line (the build's merge)")
    p = sub.add_parser("config", help="read or write one key of .pilot/state.json (commands.test, language, …)")
    p.add_argument("action", choices=["get", "set"])
    p.add_argument("key")
    p.add_argument("value", nargs="?")
    p = sub.add_parser("reconcile", help="mark `merged` the tickets in building or reviewing whose PR was merged by hand on GitHub")
    p = sub.add_parser("derive", help="a split story's status from its tasks, an epic's from its stories")
    p.add_argument("issue", type=int)
    p = sub.add_parser("labels", help="create or update every PILOT label, or move a v5 project's tickets to the v6 labels")
    p.add_argument("action", choices=["sync", "migrate"])
    p.add_argument("--apply", action="store_true", help="migrate: write the changes (default: a dry run)")
    p.add_argument("--dry-run", action="store_true", help="sync: list the labels it would create and update, write nothing")
    p = sub.add_parser("bootstrap", help="from a clone of PILOT: move a project on any older version to this one (files, state, blocks, labels, tickets)")
    p.add_argument("--project", required=True, help="the project's root directory")
    p.add_argument("--dry-run", action="store_true", help="list what it would do, write nothing")
    p.add_argument("--force", action="store_true", help="overwrite or delete PILOT-owned files even when the project edited them or the history cannot tell")
    p = sub.add_parser("check", help="run one code check of a workflow step")
    p.add_argument("id")
    p.add_argument("--arg", action="append", default=[], metavar="KEY=VALUE", help="what the check reads (paths, JSON files, ids)")
    p.add_argument("--run", type=int, help="the run whose data the check may read, and whose current step records its outcome")
    p = sub.add_parser("judge", help="validate a judge's answers: every question answered twice, with a quote, passes agreeing")
    p.add_argument("id")
    p.add_argument("--input", required=True, help="the JSON file of the two passes")
    p.add_argument("--run", type=int, help="record the outcome on this run's current step")
    p = sub.add_parser("wiki")
    p.add_argument("--dir", default=WIKI_DIR, help="the wiki directory (default: wiki)")
    ws = p.add_subparsers(dest="bundle_cmd", required=True)
    w = ws.add_parser("index", help="every entry in one line: id, type, title, status, its link (no GitHub call)")
    w.add_argument("--type", choices=["vision", "feat", "uf", "persona"])
    w = ws.add_parser("show", help="one entry's text, with a flow's features or a persona's flows")
    w.add_argument("id")
    w = ws.add_parser("next-id", help="the next free id of a type (FEAT, UF, PERSONA), never one git ever had")
    w.add_argument("type", choices=["feat", "uf", "persona"])
    w = ws.add_parser("search", help="the entries that best match some words")
    w.add_argument("query")
    w.add_argument("--limit", type=int, default=8)
    ws.add_parser("lint", help="mechanical checks, no judgment")
    w = ws.add_parser("snapshot", help="every entry as the dashboard's wiki document")
    w.add_argument("--out", help="write the document to this file and print only a summary")
    w = ws.add_parser("set", help="rewrite an entry's status or title (the only writer of them)")
    w.add_argument("id")
    w.add_argument("--status")
    w.add_argument("--title")
    p = sub.add_parser("arch")
    p.add_argument("--dir", default=ARCH_DIR, help="the architecture directory (default: architecture)")
    ws = p.add_subparsers(dest="bundle_cmd", required=True)
    read_cmds(ws, app=True)
    w = ws.add_parser("index", help="every entry: id, path, description, status (no GitHub call)")
    w.add_argument("--ticket", type=int, help=argparse.SUPPRESS)
    index_flags(w, app=True)
    ws.add_parser("reindex", help="write the index.md of every folder")
    w = ws.add_parser("snapshot", help="every entry as the dashboard's architecture document (no GitHub call)")
    w.add_argument("--out", help="write the document to this file and print only a summary")
    ws.add_parser("next-number", help="the next free ADR number, counted across the whole bundle")
    ws.add_parser("inventory", help="what the project already has that could become entries: apps, docs, the CLAUDE.md/README.md blocks (outlines only)")
    w = ws.add_parser("show", help="one entry's text; an ADR also its supersession")
    w.add_argument("id")
    ws.add_parser("lint", help="mechanical checks, no judgment")
    w = ws.add_parser("add", help="create an entry file (overview.md, guidelines/<id>.md, reference/<id>.md, adr/<NNNN-title>.md or runbooks/<id>.md)")
    w.add_argument("path")
    w.add_argument("--title", required=True)
    w.add_argument("--description", required=True, help="one sentence, shown in the index")
    w.add_argument("--status", required=True, choices=list(ARCH_STATUSES))
    w.add_argument("--type", default=None)
    w.add_argument("--ticket", type=int, action="append", default=[])
    w.add_argument("--body", default="")
    w = ws.add_parser("set", help="rewrite an entry's frontmatter (the only writer of it)")
    w.add_argument("id")
    w.add_argument("--status", choices=list(ARCH_STATUSES))
    w.add_argument("--title")
    w.add_argument("--description")
    w.add_argument("--add-ticket", type=int, action="append", default=[])
    w.add_argument("--remove-ticket", type=int, action="append", default=[])
    w.add_argument("--stamp", metavar="COMMIT", help="verified = now, pilot.verifiedCommit = COMMIT")
    w.add_argument("--by", choices=list(WIKI_VERIFIERS), help="who verified the entry (default: process:pilot-wiki)")
    w.add_argument("--clear-stamp", action="store_true")
    w = ws.add_parser("remove", help="delete an entry (refused while another entry cites it)")
    w.add_argument("id")
    w = ws.add_parser("supersede", help="an accepted ADR is replaced by a new one")
    w.add_argument("new")
    w.add_argument("old")
    return parser


def run_wiki(args, gh):
    wiki, cmd = Wiki(args.dir), args.bundle_cmd
    if cmd == "index":
        return wiki.index(args.type)
    if cmd == "next-id":
        return wiki.next_id(args.type)
    if cmd == "show":
        return wiki.show(args.id, gh)
    if cmd == "search":
        return wiki.search(args.query, args.limit)
    if cmd == "lint":
        return wiki.lint(gh)
    if cmd == "snapshot":
        doc = wiki.snapshot(gh)
        if not args.out:
            return doc
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        return {"ok": True, "file": args.out, "total": doc["total"], "truncated": doc["truncated"]}
    return wiki.set(args.id, args.status, args.title)


def run_bundle(args, gh):
    if args.cmd == "wiki":
        return run_wiki(args, gh)
    wiki = Architecture(args.dir)
    if args.bundle_cmd == "coverage":
        return wiki.coverage(args.id, args.previous_ref)
    if args.bundle_cmd == "index":
        app = getattr(args, "app", None)
        if args.depth:
            return wiki.outline(args.under or "", args.active, app)
        return wiki.index(args.ticket, args.active, args.under, app)
    if args.bundle_cmd == "next-number":
        return wiki.next_number()
    if args.bundle_cmd == "inventory":
        return wiki.inventory()
    if args.bundle_cmd == "search":
        return wiki.search(args.query, args.under or "", args.limit, args.all, getattr(args, "app", None))
    if args.bundle_cmd == "describe":
        return wiki.describe(args.folder, args.description)
    if args.bundle_cmd == "show":
        return wiki.show(args.id, gh)
    if args.bundle_cmd == "status":
        return wiki.status(gh, args.ids)
    if args.bundle_cmd == "lint":
        return wiki.lint(gh)
    if args.bundle_cmd == "snapshot":
        doc = wiki.snapshot(gh) if args.cmd == "wiki" else wiki.snapshot(args.repo or resolve_repo())
        if not args.out:
            return doc
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        return {"ok": True, "file": args.out, "total": doc["total"], "truncated": doc["truncated"]}
    if args.bundle_cmd == "add":
        return wiki.add(args.path, args.title, args.description, args.status, args.ticket, args.body, args.type)
    if args.bundle_cmd == "reindex":
        return {"ok": True, "changed": wiki.reindex()}
    if args.bundle_cmd == "remove":
        return wiki.remove(args.id)
    if args.bundle_cmd == "migrate":
        return wiki.migrate()
    if args.bundle_cmd == "supersede":
        return wiki.supersede(args.new, args.old)
    return wiki.set(args.id, args.status, args.add_ticket, args.remove_ticket, args.stamp, args.clear_stamp,
                    args.title, args.description, args.by)


def run_contract(args):
    wfs = load_workflows()
    if args.workflow:
        return workflow_contract(wfs, args.workflow)
    problems = composition_problems(wfs)
    return {"ok": not problems, "workflows": {w: workflow_contract(wfs, w) for w in sorted(wfs) if (wfs[w].get("contract") or {})},
            "external": [list(t) for t in EXTERNAL], "sinks": list(SINKS), "problems": problems}


def run_workflow(args):
    wfs = load_workflows()
    if args.action == "list":
        return {"ok": True, "workflows": [{"id": w, "title": wf["title"], "category": wf["category"], "steps": len(wf["steps"])}
                                          for w, wf in sorted(wfs.items())]}
    if args.action == "check":
        problems = workflow_problems(wfs) + pattern_problems(*load_raw())
        return {"ok": not problems, "workflows": len(wfs), "problems": problems}
    if args.id not in wfs:
        raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(wfs)})
    wf = wfs[args.id]
    if getattr(args, "raw", False):
        return {"ok": True, "workflow": args.id, "raw": load_raw()[0][args.id]}
    if args.step:
        step = next((s for s in wf["steps"] if args.step in (s["id"], s["n"])), None)
        if step is None:
            raise Refused({"ok": False, "reason": "unknown-step", "expected": [s["id"] for s in wf["steps"]]})
        return {"ok": True, "workflow": args.id, "step": Machine.step_view(step)}
    return {"ok": True, "workflow": args.id, "title": wf["title"], "category": wf["category"], "contract": wf.get("contract"),
            "steps": [Machine.step_view(s) for s in wf["steps"]]}


def judge_check(wfs, jid, passes):
    """A judge's answers are valid when both passes answer every question with yes or no and a quote, and agree. The failing
    questions are those answered the way their `fail_on` says."""
    step = next((s for wf in wfs.values() for s in wf["steps"] if s.get("judge") == jid), None)
    if step is None:
        raise Refused({"ok": False, "reason": "unknown-judge", "expected": sorted(s["judge"] for wf in wfs.values() for s in wf["steps"] if s.get("judge"))})
    questions, problems = step["questions"], []
    if not isinstance(passes, list) or len(passes) != 2:
        raise Refused({"ok": False, "reason": "two-passes-required"})
    answers = []
    for n, one in enumerate(passes, 1):
        by_q = {a.get("q"): a for a in one if isinstance(a, dict)}
        row = {}
        for i, q in enumerate(questions):
            a = by_q.get(i)
            if a is None:
                if q.get("when") is None:
                    problems.append({"code": "unanswered", "pass": n, "q": i})
                continue
            if a.get("answer") not in ("yes", "no"):
                problems.append({"code": "answer-not-yes-or-no", "pass": n, "q": i})
            elif not str(a.get("quote") or "").strip():
                problems.append({"code": "no-quote", "pass": n, "q": i})
            else:
                row[i] = a["answer"]
        answers.append(row)
    for i in sorted(set(answers[0]) & set(answers[1])):
        if answers[0][i] != answers[1][i]:
            problems.append({"code": "passes-disagree", "q": i})
    failing = [{"q": i, "text": questions[i]["q"]} for i in sorted(set(answers[0]) & set(answers[1]))
               if answers[0][i] == answers[1][i] == questions[i]["fail_on"]]
    return {"ok": not problems, "judge": jid, "problems": problems, "failing": failing, "passed": not problems and not failing}


def read_json_arg(path, arg):
    """The JSON file a CLI argument names, or a `bad-arg` refusal."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as err:
        raise Refused({"ok": False, "reason": "bad-arg", "arg": arg, "detail": str(err)[:200]})


def run_check(args, gh):
    """`check <id> --arg key=value … [--run N]`: the problems the check finds (those flagged `info` do not fail it)."""
    fn = CHECKS.get(args.id)
    if fn is None:
        raise Refused({"ok": False, "reason": "unimplemented-check", "check": args.id, "implemented": sorted(CHECKS)})
    if any("=" not in a for a in args.arg):
        raise Refused({"ok": False, "reason": "bad-arg", "arg": next(a for a in args.arg if "=" not in a), "detail": "expected key=value"})
    given = dict(a.split("=", 1) for a in args.arg)
    machine = Machine(gh) if gh else None
    run = machine.run_show(args.run)["data"] if machine and args.run else {}
    try:
        problems = fn(pilot_checks.Ctx(given, ".", run, machine))
    except KeyError as err:
        raise Refused({"ok": False, "reason": "missing-arg", "arg": str(err).strip("'\"")})
    except pilot_checks.BadArg as err:
        raise Refused({"ok": False, "reason": "bad-arg", "arg": err.arg, "detail": err.detail})
    failing = [p for p in problems if not p.get("info")]
    if machine and args.run:
        machine.run_outcome(args.run, args.id, not failing, [p["code"] for p in failing])
    return {"ok": not failing, "check": args.id, "problems": problems}


def run_runs(args, gh):
    machine = Machine(gh)
    cmd = args.run_cmd
    if cmd == "session":  # what the adapter records as `session` for this process: the id a `--resume` compares with the run's
        return {"ok": True, "session": session_info()}
    if cmd == "start":
        return machine.run_start(args.workflow, args.issue, args.title, json.loads(args.data) if args.data else None,
                                 args.session_id, args.session_url)
    if cmd == "show":
        return machine.run_show(args.issue)
    if cmd == "note":
        return machine.run_note(args.issue, args.assumption, json.loads(args.data) if args.data else None)
    if cmd == "advance":
        return machine.run_advance(args.issue, args.result, args.note, args.question, args.problem, args.override)
    if cmd == "answer":
        return machine.run_answer(args.issue, args.text)
    if cmd == "park":
        return machine.run_park(args.issue)
    if cmd == "restore":
        return machine.run_restore(args.issue)
    if cmd == "resume":
        return machine.run_resume(args.issue, args.session_id, args.session_url)
    record = None
    if args.record:
        record = read_json_arg(args.record, "record")
    return machine.run_end(args.issue, args.result, record)


def needs_github(args):
    if args.cmd == "run" and args.run_cmd == "session":
        return False
    if args.cmd in ("check", "judge") and args.run:
        return True
    if args.cmd == "check":
        return args.id in pilot_checks.NEEDS_GH
    if args.cmd in ("module", "contract", "flow", "workflow", "judge", "config", "bootstrap"):
        return False
    if args.cmd in ("arch", "wiki"):
        return False
    return True


FLOW_RESULTS = ("passed", "partial", "failed")


def persona_result(run):
    """One persona's run: `failed` if a step failed, `partial` if a step was untestable or the session did not start."""
    steps = run.get("steps") or []
    if any(x.get("result") == "failed" for x in steps):
        return "failed"
    if run.get("session") == "not-started" or not steps or any(x.get("result") != "passed" for x in steps):
        return "partial"
    return "passed"


def flow_run_doc(wiki, repo, data):
    """The `flowRuns` document of a run: what the dashboard shows on the flow (when it was played, by which personas,
    with what result) and what lets it see the flow or a persona changed since. No GitHub call, no judgment."""
    if not isinstance(data, dict):
        raise Refused({"ok": False, "reason": "bad-input", "hint": "the input is one JSON object"})
    by_id = {e["id"]: e for e in wiki.parse()}
    flow = by_id.get(data.get("flow"))
    if flow is None or flow["type"] != "UserFlow":
        raise Refused({"ok": False, "reason": "not-a-user-flow", "id": data.get("flow")})
    if flow["status"] != "implemented":
        raise Refused({"ok": False, "reason": "flow-not-playable", "id": flow["id"], "hint": "only an implemented flow is played"})
    personas = []
    for run in data.get("personas") or []:
        if not isinstance(run, dict):
            raise Refused({"ok": False, "reason": "bad-input", "hint": "each persona run is a JSON object"})
        entry = by_id.get(run.get("persona"))
        if entry is None or entry["type"] != "Persona":
            raise Refused({"ok": False, "reason": "not-a-persona", "id": run.get("persona")})
        steps = run.get("steps") or []
        personas.append({"id": entry["id"], "hash": entry_hash(entry), "result": persona_result(run),
                         "steps": {k: sum(1 for x in steps if x.get("result") == k) for k in ("passed", "failed", "untestable")}})
    if not personas:
        raise Refused({"ok": False, "reason": "no-persona-run"})
    if not any(x["steps"]["passed"] + x["steps"]["failed"] for x in personas):
        raise Refused({"ok": False, "reason": "nothing-run", "hint": "no step was played: the flow's last result is kept"})
    results = [x["result"] for x in personas]
    bugs = []
    for b in (data.get("report") or {}).get("bugs") or []:
        try:
            n = int(str(b.get("ticket") if isinstance(b, dict) else b).lstrip("#"))
        except ValueError:
            continue
        if n > 0:
            bugs.append(n)
    return {"kind": "flowRun", "repo": repo, "flow": flow["id"], "at": now_iso(), "hash": entry_hash(flow),
            "result": next(r for r in ("failed", "partial", "passed") if r in results),
            "personas": personas, "bugs": bugs, "report": str(data.get("reportUrl") or "")}


def run_flow(args):
    data = read_json_arg(args.input, "input")
    doc = flow_run_doc(Wiki(args.dir), args.repo or resolve_repo(), data)
    if not args.out:
        return doc
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
    return {"ok": True, "file": args.out, "flow": doc["flow"], "result": doc["result"]}


def run_module(args):
    if args.action == "list":
        return {"ok": True, "modules": module_registry(read_modules()), "language": read_language()}
    if not args.name:
        raise Refused({"ok": False, "reason": "module-name-required", "expected": list(MODULES)})
    return set_module(args.name, args.action == "enable", with_requires=args.with_requires)


def run(args, gh):
    if args.cmd == "config":
        if args.action == "get":
            return {"ok": True, "key": args.key, "value": config_value(args.key)}
        if args.value is None:
            raise Refused({"ok": False, "reason": "value-required"})
        return config_set(args.key, args.value)
    if args.cmd == "module":
        return run_module(args)
    if args.cmd == "bootstrap":
        try:
            import pilot_bootstrap
        except ModuleNotFoundError:
            raise Refused({"ok": False, "reason": "run-from-clone", "hint": "bootstrap runs from a clone of PILOT, not from a project's .pilot/",
                           "command": BOOTSTRAP_COMMAND})
        try:
            return pilot_bootstrap.bootstrap(args.project, args.dry_run, args.force, args.repo, STATE_KEYS + CONFIG_KEYS)
        except pilot_bootstrap.Refusal as refusal:
            raise Refused(refusal.payload)
    if args.cmd == "contract":
        return run_contract(args)
    if args.cmd == "flow":
        return run_flow(args)
    if args.cmd == "workflow":
        return run_workflow(args)
    if args.cmd == "judge":
        out = judge_check(load_workflows(), args.id, read_json_arg(args.input, "input"))
        if args.run:
            codes = [p["code"] for p in out["problems"]] + [f"judge-q{f['q']}" for f in out["failing"]]
            Machine(gh).run_outcome(args.run, args.id, out["passed"], codes)
        return out
    if args.cmd == "check":
        return run_check(args, gh)
    if args.cmd == "run":
        return run_runs(args, gh)
    if args.cmd in ("wiki", "arch"):
        return run_bundle(args, gh)
    machine = Machine(gh)
    if args.cmd == "pool":
        return {"phase": args.phase, **machine.pool(args.phase, args.limit)}
    if args.cmd == "resolve":
        return machine.resolve(args.phase, args.issue, args.resume)
    if args.cmd == "claim":
        return machine.claim(args.phase, args.issue, args.mode)
    if args.cmd == "set":
        assign = "me" if args.assign_me else "none" if args.unassign else None
        return machine.set(args.issue, args.status, assign, args.add, args.remove, args.close, args.pr)
    if args.cmd == "ticket":
        if args.ticket_cmd == "create":
            return machine.ticket_create(args.level, args.kind, args.title, args.body, args.status, args.parent, args.priority, args.label,
                                         split_csv(args.scope), split_csv(args.globs))
        if args.ticket_cmd == "scope":
            return machine.ticket_scope(args.issue, split_csv(args.scope), split_csv(args.globs))
        if args.ticket_cmd == "merged":
            return machine.ticket_merged(args.issue)
        return machine.ticket_drop(args.issue)
    if args.cmd == "derive":
        return machine.derive(args.issue)
    if args.cmd == "reconcile":
        return machine.reconcile()
    if args.cmd == "pr":
        if args.pr_cmd == "open":
            if args.run:
                _cid, record = machine._run_comment(args.run)  # refused for an absent run, before any PR is opened
                if record["state"] == "done":
                    raise Refused({"ok": False, "reason": "run-done", "run": args.run})
            out = machine.pr_open(args.branch, args.title, args.body, args.base)
            if args.run:
                machine.run_note(args.run, data={"pr": out["pr"]})
            return out
        return machine.pr_ci(args.number) if args.pr_cmd == "ci" else machine.pr_merge(args.number, args.method, args.require_ticket)
    if args.cmd == "labels":
        return machine.migrate_labels(args.apply) if args.action == "migrate" else machine.sync_labels(args.dry_run)
    if args.cmd == "proto-pack":
        return machine.proto_pack(args.issue, args.html, args.out, args.brief, args.height)
    if args.cmd == "event":
        return machine.events(args.issues, args.action, args.phase)
    if args.cmd == "snapshot":
        doc = machine.snapshot()
        if not args.out:
            return doc
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        return {"ok": True, "file": args.out, "total": doc["total"], "truncated": doc["truncated"],
                "history_failed": machine.history_failed, "runs_failed": machine.runs_failed}
    if args.cmd == "doctor":
        report = machine.doctor(WIKI_DIR, {} if args.no_wiki else None)
        if not args.verbose:
            report.pop("checks")
        return report
    raise SystemExit(f"unknown command {args.cmd}")


def main(argv=None):
    if missing_companions():
        return refuse_companions()
    args = build_parser().parse_args(argv)
    try:
        repo = (args.repo or resolve_repo()) if needs_github(args) else None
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
    return 1 if result.get("ok") is False and args.cmd in ("doctor", "wiki", "arch", "contract", "workflow", "check", "judge", "bootstrap") else 0


if __name__ == "__main__":
    sys.exit(main())
