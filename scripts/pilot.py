#!/usr/bin/env python3
"""PILOT's deterministic mechanics (assets/docs/pilot-process.md), as a CLI.

  pilot.py workflow list|show [ID] [--step S|--raw]|check   # the workflows as data, one step at a time; check validates them all
  pilot.py contract [WORKFLOW]                         # statuses a workflow consumes / claims / produces; bare: all, and whether they compose
  pilot.py pool    <workflow> [--limit N] [--of ID [--gate MODE]]    # the targets a workflow may take now; `build --of` the tickets of a change (CHG-nnn)
  pilot.py resolve <workflow> <target> [--resume]
  pilot.py run     start [--who L] [--parent R]|needs|spawn-list|list|wake|show|note|advance [--override REASON]|answer|relay|told|archivable|reply|park|restore|resume [--who L]|prune [--apply] [--change ID]|end [--dashboard pushed|failed]|session   # a run: one record, saved on the branch `pilot-run/<workflow>/<name>`; `advance` decides the next step by data
  # a run command that returns an `event` also returns `dashboard` (what to push to the cockpit) when the project has one; `run end --dashboard pushed|failed` acknowledges how the earlier pushes went (else `dashboard_unreported`)
  pilot.py check   <id> [--arg K=V] [--run R]           # one code check of a workflow step
  pilot.py judge   <id> --input FILE [--run R]         # validates a judge's answers; --run records the outcome on the run
  pilot.py pr      open [--run R]|ci|merge [--run R]    # a PR, its CI verdict, the merge once green (answers `wake`: the parked runs it unblocks)
  pilot.py change  next-id|list|next-req|stamp|merge|schedule|verified   # a v14 change (changes/<ID>/): ids, base fingerprints, the merge into the wiki, the tickets to launch, the verified record
  pilot.py config  get|set KEY [VALUE]                  # one key of .pilot/state.json (commands.<key>, appCommands.<app>.<key>, language, ...)
  pilot.py snapshot [--out FILE]                        # the tickets, runs and claims as the dashboard's snapshot document
  pilot.py sync    --out-dir DIR [--have FILE] [--seed]  # the wiki and architecture entries that changed since the last sync, as ready-made database writes (the dashboard's incremental refresh)
  pilot.py doctor  [--verbose] [--no-wiki]              # preflight: can the commands above work here?
  pilot.py module  list|enable|disable [NAME] [--with-requires]
  pilot.py proto-pack                                   # the prototype bundle
  pilot.py wiki    index|show|search|lint|debt|snapshot  # the wiki (wiki/: VISION, personas, one file per capability)
  pilot.py arch    index|show|search|lint|debt|snapshot  # architecture/ (OVERVIEW, guidelines, runbooks, design system)
  pilot.py bootstrap --project DIR [--dry-run]          # from a clone of PILOT: bring a version 13 project to this one (an older one goes through the last 13.x first) (`/pilot-update` step 1)

Every command prints one JSON object on stdout. Exit codes: 0 done / answered, 1 refused by a precondition
(JSON says why), 2 GitHub or usage failure. `run` commands also return an `event`, the ready-made payload the skills forward
to the project's dashboard (pilot-link-dashboard.md). Only `pr` (and `doctor`, `snapshot`, a `*.pr-ci` check) call GitHub, through the `gh` CLI.

Judgment never lives here: which agent to call and what a document says stay with the skills.
Requires `git` and Python 3.
"""
import argparse
import concurrent.futures
import contextlib
import copy
import datetime
import fnmatch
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

# The model (assets/docs/pilot-process.md §2): one status vocabulary, written in the files and read by the contracts.
STATUSES = ("approved", "planned", "in_build", "merged", "verified", "failed")  # the lifecycle of a change, derived (nothing stores it but `change.md`'s draft / approved)
EXTERNAL = ()  # transitions no workflow makes: none, every status change is a workflow's
SINKS = ("verified", "failed")  # statuses nothing consumes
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
                if step.get("before"):  # inserted ahead of a pattern step (a claim comes before the first step)
                    target = step.pop("before")
                    at = next((i for i, s in enumerate(steps) if s["id"] == target), None)
                    if at is None:
                        problems.append({"code": "unknown-anchor", "anchor": target, "step": step["id"]})
                        at = 0
                    steps.insert(at, step)
                    anchor = step["id"]
                    continue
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
    """The claim/pool/resolve configuration of one workflow, from its contract."""
    if wid not in wfs:
        raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(wfs)})
    c = wfs[wid].get("contract") or {}
    return {"consumes": list(c.get("consumes") or []), "claims": c.get("claims"), "gate": bool(c.get("gate")),
            "resumable": set(c.get("resumable") or ())}


def workflow_contract(wfs, wid):
    """One workflow's contract: the statuses it consumes, the one it claims into, the ones it produces."""
    if wid not in wfs:
        raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(wfs)})
    c = wfs[wid].get("contract") or {}
    return {"ok": True, "workflow": wid, "consumes": sorted(set(c.get("consumes", ())) | set(c.get("resumable", ()))),
            "claims": c.get("claims") or None, "produces": sorted(c.get("produces") or ())}


def composition_problems(wfs):
    """The chain as the composition of the contracts: every status has a producer and a consumer, a sink apart."""
    known = set(STATUSES)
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


CHECKS = pilot_checks.CHECKS  # check id -> function(Ctx) -> problems: one per `check` step of the workflows
CONDITIONS = pilot_checks.CONDITIONS  # condition id -> function(Ctx) -> problems: what a `wait` step's `condition` waits for


def split_csv(text):
    return [x.strip() for x in text.split(",") if x.strip()]


PROTO_MAX_BYTES = 1_000_000   # one mockup, all parts together
PROTO_PART_BYTES = 200_000     # a database document is capped at 256 KiB
PROTO_FORBIDDEN = pilot_checks.PROTO_FORBIDDEN
REMOTE_RE = re.compile(r"(?:github\.com[:/]|/git/)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
STATE_PATH = os.path.join(".pilot", "state.json")
WIKI_DIR, ARCH_DIR = pilot_checks.INDEX_ROOTS
# The optional modules a project turns on in .pilot/state.json (`modules`): the skills each owns, the modules
# it needs, the command that turns it on at first use (`use`) and the folder (if any) `doctor` expects.
MODULES = {
    "wiki": {"skills": ["pilot-need", "pilot-wiki-init"], "requires": [], "use": "/pilot-need", "dir": WIKI_DIR},
    "architecture": {"skills": ["pilot-technical-frame"], "requires": [], "use": "/pilot-technical-frame", "dir": ARCH_DIR},
    "dashboard": {"skills": ["pilot-dashboard"], "requires": [], "use": "/pilot-dashboard"},
    "design": {"skills": ["pilot-design-system"], "requires": ["dashboard"], "use": "/pilot-design-system"},
    "proto": {"skills": ["pilot-proto"], "requires": ["dashboard"], "use": "/pilot-proto"},
}
RUN_TEXT_MAX = 300  # a text of a run row in the snapshot (question, branch, reason)
CARD_DOC_MAX, CARD_DOCS = 12000, 8  # what a gate card carries of a document to validate: characters of each, how many documents
CARD_ITEM_MAX, CARD_ITEMS, CARD_FILES = 160, 8, 12  # a line of a gate card (an assumption, a problem, a need), how many of them, and how many changed files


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
CONFIG_KEYS = ("projectName", "language", "dashboardUrl", "commands", "appCommands", "executant", "gate", "critical_paths", "smart")  # what `config` may write
COMMAND_KEYS = pilot_checks.COMMAND_KEYS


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
    """Write one dotted key of `.pilot/state.json`, leaving everything else alone. `commands.<name>` takes a shell command, `appCommands.<app>.<name>` one for an app of the overview."""
    head, _, tail = key.partition(".")
    app, _, name = tail.rpartition(".") if head == "appCommands" else ("", "", tail)
    if head not in CONFIG_KEYS or (head == "commands" and tail not in COMMAND_KEYS) or (head == "appCommands" and (name not in pilot_checks.PER_APP_KEYS or not re.fullmatch(pilot_checks.APP_RE, app))):
        raise Refused({"ok": False, "reason": "unknown-key", "allowed": list(CONFIG_KEYS), "commands": list(COMMAND_KEYS), "appCommands": list(pilot_checks.PER_APP_KEYS)})
    if head == "gate" and (tail or value not in pilot_checks.GATE_MODES):
        raise Refused({"ok": False, "reason": "bad-value", "key": key, "allowed": {"gate": list(pilot_checks.GATE_MODES)}})
    if head == "smart" and (tail not in ("requirements", "tickets") or not str(value).isdigit()):
        raise Refused({"ok": False, "reason": "bad-value", "key": key, "allowed": {"smart.requirements": "a number", "smart.tickets": "a number"}})
    if head == "critical_paths":
        value = split_csv(value) if isinstance(value, str) else value
    if head == "executant" and value not in ("ai", "human"):
        raise Refused({"ok": False, "reason": "bad-value", "key": head, "allowed": ["ai", "human"]})
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if app:
        data.setdefault(head, {}).setdefault(app, {})[name] = value
    elif tail:
        data.setdefault(head, {})[tail] = int(value) if head == "smart" else value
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
    """The GitHub REST calls PILOT still makes: the pull requests, their CI and the account. Everything else is files and git branches."""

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

    def open_pulls(self):
        return self._pages(f"repos/{self.repo}/pulls", {"state": "open"})

    def pull_files(self, number):
        """The paths a PR changes (the first 300)."""
        return [f["filename"] for f in self._pages(f"repos/{self.repo}/pulls/{number}/files", max_pages=3)]

    def repo_info(self):
        return json.loads(self._run(f"repos/{self.repo}"))

    def me(self):
        if self._me is None:
            self._me = json.loads(self._run("user"))["login"]
        return self._me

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

    def delete_branch(self, ref):
        self._run(f"repos/{self.repo}/git/refs/heads/{ref}", method="DELETE")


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


def snapshot_parts(doc):
    """A wiki or architecture snapshot cut into documents of at most SNAPSHOT_MAX_BYTES: same fields, a slice of `entries`, `part` and `parts`."""
    size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
    base = size({**doc, "entries": [], "part": 1000, "parts": 1000})
    slices, current, used = [], [], base
    for row in doc["entries"]:
        cost = size(row) + 1
        if current and used + cost > SNAPSHOT_MAX_BYTES:
            slices.append(current)
            current, used = [], base
        current.append(row)
        used += cost
    slices.append(current)
    return [{**doc, "entries": rows, "part": n, "parts": len(slices)} for n, rows in enumerate(slices, 1)]


def write_snapshot_files(doc, directory):
    """Write the parts of `doc` as `<directory>/data/<kind>-<n>.json`, the files a cockpit page loads from beside itself. `files` lists them as `publish_files` takes them."""
    os.makedirs(os.path.join(directory, "data"), exist_ok=True)
    files = []
    for part in snapshot_parts(doc):
        name = f"data/{doc['kind']}-{part['part']}.json"
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            json.dump(part, handle, ensure_ascii=False, separators=(",", ":"))
        files.append({"as": name, "path": os.path.join(directory, name)})
    return {"ok": True, "files": files, "parts": len(files), "total": doc["total"], "truncated": doc["truncated"]}


def write_snapshot(doc, out):
    """Write the parts of `doc`: part 1 to `out`, part n to `out` with `.n` before its extension. The files are listed in the answer."""
    root, ext = os.path.splitext(out)
    files, documents = [], []
    for part in snapshot_parts(doc):
        path = out if part["part"] == 1 else f"{root}.{part['part']}{ext}"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(part, handle, ensure_ascii=False, separators=(",", ":"))
        files.append(path)
        documents.append({"file": path, "id_suffix": "" if part["part"] == 1 else f"--{part['part']}"})
    return {"ok": True, "file": out, "files": files, "documents": documents, "parts": len(files), "total": doc["total"], "truncated": doc["truncated"]}


SYNC_BATCH_OPS, SYNC_BATCH_BYTES = 50, 60_000  # a `db_write` holds at most 50 ops; the bytes keep one call small enough to pass through a conversation


def entry_hash(row):
    return hashlib.sha1(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:10]


def sync_plan(repo, have, out_dir, seed=False, bundles=None):
    """The entries of the wiki and the architecture that differ from the last sync (`have`: the `meta/sync` document, its `entries` `{"<kind>/<id>": "<hash>.<stamp>"}`).
    Each changed entry is one small database document `<repo>~<id>~<stamp>` (of `kind` `<kind>-entry`, so a page that predates them ignores it; a new id every time: no version to read, the page keeps the latest `at` of an id),
    a removed one a `deleted` document; the document an entry replaces is deleted in a `prune` batch (a created document has version 1). With `seed`, no entry
    document: the whole bundle as the page's `data/<kind>-<n>.json` files, the base the documents overlay, and every earlier document pruned."""
    at = now_iso()
    old = (have or {}).get("entries") or {}
    stamp_of = lambda value: value.split(".", 1)[1] if "." in value else ""
    current, rows_by_kind = {}, {}
    for kind, bundle in (bundles or (("wiki", Wiki()), ("architecture", Architecture()))):
        try:
            doc = bundle.snapshot()
        except Refused:
            continue  # the module is off or the folder absent: its entries count as removed
        apps = doc.get("apps")
        rows = [dict(r, app_map=apps) if r.get("type") == "OVERVIEW" and isinstance(apps, dict) else r for r in doc["entries"]]
        rows_by_kind[kind] = {**doc, "repo": repo, "at": at, "entries": rows}
        for row in rows:
            current[f"{kind}/{row['id']}"] = (kind, row, entry_hash(row))
    prefix = (repo or "local").replace("/", "__")
    stamp = re.sub(r"\D", "", at)
    doc_path = lambda key, tag: f"{key.split('/', 1)[0]}/{prefix}~{key.split('/', 1)[1]}~{tag}"
    entries = {}
    for key, (kind, row, digest) in current.items():
        entries[key] = f"{digest}." if seed else (f"{digest}.{stamp}{digest[:4]}" if old.get(key, "").split(".")[0] != digest else old[key])
    meta = {"repo": repo, "at": at, "entries": entries}
    if len(json.dumps(meta, separators=(",", ":")).encode()) > SNAPSHOT_MAX_BYTES:
        raise Refused({"ok": False, "reason": "sync-too-large", "entries": len(entries), "hint": "meta/sync holds one line per entry in one document"})
    answer = {"ok": True, "repo": repo, "at": at, "total": len(current), "full": not old}
    os.makedirs(out_dir, exist_ok=True)

    def write_batches(ops, name):
        batches, chunk, used = [], [], 0
        for op in ops + [None]:
            cost = len(json.dumps(op, ensure_ascii=False, separators=(",", ":")).encode()) if op else 0
            if op is None or (chunk and (len(chunk) >= SYNC_BATCH_OPS or used + cost > SYNC_BATCH_BYTES)):
                if chunk:
                    path = os.path.join(out_dir, f"{name}-{len(batches) + 1}.json")
                    with open(path, "w", encoding="utf-8") as handle:
                        json.dump({"ops": chunk}, handle, ensure_ascii=False, separators=(",", ":"))
                    batches.append({"file": path, "ops": len(chunk), "bytes": os.path.getsize(path)})
                chunk, used = [], 0
            if op is not None:
                chunk.append(op)
                used += cost
        return batches

    superseded = [k for k in old if stamp_of(old[k]) and (seed or k not in current or old[k].split(".")[0] != entries[k].split(".")[0])]
    prune = [{"op": "delete", "path": doc_path(k, stamp_of(old[k])), "ifVersion": 1} for k in superseded]
    meta_file = os.path.join(out_dir, "sync-meta.json")
    if seed or any(old.get(k) != v for k, v in entries.items()) or len(old) != len(entries):  # `meta/sync` is rewritten only when an entry moved
        with open(meta_file, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, ensure_ascii=False, separators=(",", ":"))
    else:
        meta_file = None
    if seed:
        files = []
        for doc in rows_by_kind.values():
            files += write_snapshot_files(doc, out_dir)["files"]
        return {**answer, "files": files, "changed": len(current), "deleted": 0, "batches": [], "prune": write_batches(prune, "prune"), "meta_file": meta_file}
    ops = [{"op": "set", "path": doc_path(key, entries[key].split(".", 1)[1]), "data": {"kind": f"{kind}-entry", "repo": repo, "id": row["id"], "at": at, "entry": row}}
           for key, (kind, row, digest) in current.items() if old.get(key, "").split(".")[0] != digest]
    gone = [k for k in old if k not in current]
    ops += [{"op": "set", "path": doc_path(k, f"{stamp}gone"), "data": {"kind": f"{k.split('/', 1)[0]}-entry", "repo": repo, "id": k.split("/", 1)[1], "at": at, "deleted": True}} for k in gone]
    return {**answer, "changed": len(ops) - len(gone), "deleted": len(gone), "batches": write_batches(ops, "sync"), "prune": write_batches(prune, "prune"), **({"meta_file": meta_file} if meta_file else {})}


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


def fetch_coordination_refs():
    """Bring the branches a run reads from origin (change, ticket and claim branches), whatever the clone's own refspec: a session opened on `change/<ID>` has a single-branch
    clone, where a plain `git fetch origin` never brings the ticket branches that say a dependency is merged."""
    if git("remote", "get-url", "origin").returncode == 0:
        git("fetch", "-q", "origin")
        git("fetch", "-q", "origin", *(f"+refs/heads/{b}/*:refs/remotes/origin/{b}/*" for b in ("change", "ticket", "pilot-claim")))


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
    def __init__(self, gh=None, workflows=None, state_path=STATE_PATH, environ=None):
        self.gh = gh  # the GitHub client, only for pull requests and the account: None where no remote is needed
        self.state_path = state_path
        self.environ = environ  # None: the process environment (`session_info`)
        self.wfs = workflows if workflows is not None else load_workflows()
        self._race = False

    # ---- identity, claims, pool, resolve -------------------------------------------------------------------
    def _me(self):
        """Who acts: the GitHub login when a client is there, else git's user name; never fails."""
        try:
            if self.gh:
                return self.gh.me()
        except (GhError, ValueError, OSError):
            pass
        return git_out("config", "user.name") or None

    def _cfg(self, workflow):
        cfg = wf_cfg(self.wfs, workflow)
        if not cfg["consumes"]:
            raise Refused({"ok": False, "reason": "workflow-works-no-target", "workflow": workflow})
        return cfg

    @staticmethod
    def claim_ref(workflow, target):
        return f"pilot-claim/{workflow}/{target}"

    def claims(self, workflow=None):
        """[{workflow, target, branch}] of the claim branches, on origin when there is one (else local)."""
        refs = set()
        remote = git("ls-remote", "--heads", "origin", "pilot-claim/*") if git("remote", "get-url", "origin").returncode == 0 else None
        if remote is not None and remote.returncode == 0:
            refs |= {line.split("\t")[1][len("refs/heads/"):] for line in remote.stdout.splitlines() if "\t" in line}
        refs |= set(git_out("for-each-ref", "--format=%(refname:short)", "refs/heads/pilot-claim/").split())
        out = []
        for ref in sorted(refs):
            parts = ref.split("/", 2)
            if len(parts) == 3 and (workflow is None or parts[1] == workflow):
                out.append({"workflow": parts[1], "target": parts[2], "branch": ref})
        return out

    def _plan_of(self, cid):
        """The parsed plan of a change (working tree), or None."""
        path = os.path.join("changes", cid, "plan.md")
        return pilot_checks.read_spec(path) if os.path.isfile(path) else None

    def _eligible(self, workflow, target):
        """(ok, reason): whether `target` may be worked by `workflow` now, from the files. A claim is not looked at here."""
        if workflow == "build":
            if not pilot_checks.CHG_ID.fullmatch(target) or not os.path.isdir(os.path.join("changes", target)):
                return False, "not-found"
            problems = [p["code"] for p in pilot_checks.change_claim_problems(".", target)]
            return (False, problems[0]) if problems else (True, "")
        if workflow == "ticket":
            cid, _, tid = target.partition("/")
            plan = self._plan_of(cid) if pilot_checks.CHG_ID.fullmatch(cid) else None
            ticket = next((t for t in pilot_checks.plan_tickets(plan) if t["id"] == tid), None) if plan else None
            if ticket is None:
                return False, "not-found"
            tickets = pilot_checks.plan_tickets(plan)
            done, _claimed = pilot_checks.git_ticket_states(".", cid, tickets)
            if ticket["done"] == "legacy" or tid in done:
                return False, "done"
            open_deps = [d for d in ticket["depends_on"] if d not in done and not next((t for t in tickets if t["id"] == d and t["done"] == "legacy"), None)]
            return (False, "depends-on-open") if open_deps else (True, "")
        if workflow == "accept":
            cap, _, rid = target.partition("#")
            path = os.path.join("wiki", cap + ".md")
            if not os.path.isfile(path):
                return False, "not-found"
            reqs = pilot_checks.wiki_requirements(pilot_checks.read_spec(path))
            if rid and rid not in reqs:
                return False, "not-found"
            if not pilot_checks.unverified_requirements(".", cap) or (rid and f"{cap}#{rid}" not in pilot_checks.unverified_requirements(".", cap)):
                return False, "already-verified"
            return True, ""
        return False, "unknown-workflow"

    def _candidates(self, workflow):
        if workflow == "build":  # an `approved` change (change.md) on main
            return sorted(r["id"] for r in pilot_checks.open_changes(".") if r["status"] == "approved")
        if workflow == "accept":
            return sorted(c for c in pilot_checks.wiki_specs(".") if pilot_checks.unverified_requirements(".", c))
        return []

    def pool(self, workflow, limit):
        """The targets `workflow` may take, in id order (the oldest first): not claimed, eligible from the files."""
        self._cfg(workflow)
        held = {c["target"] for c in self.claims(workflow)}
        candidates, excluded = [], []
        for target in self._candidates(workflow):
            ok, reason = (False, "claimed") if target in held else self._eligible(workflow, target)
            (candidates if ok else excluded).append({"target": target} if ok else {"target": target, "reason": reason})
        return {"pick": candidates[0] if candidates else None, "candidates": candidates[:limit], "candidate_count": len(candidates), "excluded": excluded}

    def build_scope(self, of, gate=None):
        """The tickets a build of change `of` launches: `launch` (every dependency merged, not claimed), `waiting` ({ticket: open dependencies}: launched when they merge), `running`, `skipped` with the reason
        (done, blocked by a failed dependency, failed), from the plan and git. `spawn` says whether the caller asks before opening the sessions (`pilot_checks.spawn_decision`: `gate` is the
        run's mode, else the project's; `smart` asks only when a ticket to launch is sensitive)."""
        self._cfg("build")
        fetch_coordination_refs()
        plan = self._plan_of(of) if pilot_checks.CHG_ID.fullmatch(of) else None
        if plan is None:
            raise Refused({"ok": False, "reason": "not-found", "target": of})
        tickets = pilot_checks.plan_tickets(plan)
        done, claimed = pilot_checks.git_ticket_states(".", of, tickets)
        sched = pilot_checks.ticket_schedule(tickets, done, (), claimed)
        skipped = [{"target": f"{of}/{t}", "reason": "done"} for t in sched["done"]] + [{"target": f"{of}/{t}", "reason": "dep-failed"} for t in sorted(sched["blocked"])]
        state = read_state()
        sensitive = bool(pilot_checks.critical_tickets([t for t in tickets if t["id"] in sched["launch"]], pilot_checks.critical_paths_of(state))) or any(t["gate"] == "human" for t in tickets if t["id"] in sched["launch"])
        return {"phase": "build", "of": of, "spawn": pilot_checks.spawn_decision(gate if gate in pilot_checks.GATE_MODES else pilot_checks.gate_mode(state), sensitive),
                "launch": [{"target": f"{of}/{t}", "waits_on": []} for t in sched["launch"]],
                "waiting": {f"{of}/{t}": deps for t, deps in sched["waiting"].items()}, "running": [f"{of}/{t}" for t in sched["running"]], "skipped": skipped, "complete": sched["complete"]}

    def resolve(self, workflow, target, resume=False):
        """What to do with a target: `start` (free and eligible), `ask-resume` (claimed: possibly still running), `resume-orphaned` (`--resume` of a claimed one), or `stop` and why."""
        self._cfg(workflow)
        run = f"{workflow}/{target}"
        base = {"target": target, "run": run}
        if any(c["target"] == target for c in self.claims(workflow)):
            record = self._load(run, quiet=True)
            if resume:
                return {"action": "resume-orphaned", **base} if record else {"action": "stop", "reason": "claim-without-run", **base}
            return {"action": "ask-resume", "who": ((record or {}).get("session") or {}).get("who"), **base}
        if resume:
            return {"action": "stop", "reason": "resume-mismatch", **base}
        ok, reason = self._eligible(workflow, target)
        if reason == "depends-on-open":  # a transient block: the run starts and waits (the `wait-deps` step), it is not refused
            if workflow == "ticket":
                cid, _, tid = target.partition("/")
                plan = self._plan_of(cid)
                tickets = pilot_checks.plan_tickets(plan)
                done, _c = pilot_checks.git_ticket_states(".", cid, tickets)
                waits = [d for d in next(t for t in tickets if t["id"] == tid)["depends_on"] if d not in done]
            else:
                waits = [(pilot_checks.change_summary(".", target).get("depends_on") or "")]
            return {"action": "start", "waits_on": waits, **base}
        return {"action": "start", **base} if ok else {"action": "stop", "reason": reason, **base}

    # ---- the run record: one file, saved on the run's branch ------------------------------------------------
    RUN_DIR = os.path.join(".pilot", "runs")

    @classmethod
    def record_path(cls, run):
        return os.path.join(cls.RUN_DIR, run.replace("/", "__") + ".json")

    @staticmethod
    def run_branch(run):
        return f"pilot-run/{run}"

    def _load(self, run, fresh=False, quiet=False):
        """The run's record: the file of the working tree, or (`fresh`, or no such file) the tip of its branch, fetched from origin first."""
        path = self.record_path(run)
        if not fresh and os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        branch = self.run_branch(run)
        if git("remote", "get-url", "origin").returncode == 0:
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            shown = git("show", f"{ref}:{path.replace(os.sep, '/')}")
            if shown.returncode == 0:
                return json.loads(shown.stdout)
        if not fresh and os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        if quiet:
            return None
        raise Refused({"ok": False, "reason": "no-run", "run": run})

    def list_runs(self):
        """[{run, record}] of every run branch (local and origin)."""
        refs = set(git_out("for-each-ref", "--format=%(refname:short)", "refs/heads/pilot-run/").split())
        if git("remote", "get-url", "origin").returncode == 0:
            remote = git("ls-remote", "--heads", "origin", "pilot-run/*")
            if remote.returncode == 0:
                refs |= {line.split("\t")[1][len("refs/heads/"):] for line in remote.stdout.splitlines() if "\t" in line}
        found = []
        for ref in sorted(refs):
            run = ref[len("pilot-run/"):]
            try:
                record = self._load(run, quiet=True)
            except (ValueError, OSError):
                record = None
            if record:
                found.append({"run": run, "record": record})
        return found

    def _run_comment(self, run, fresh=False):
        """(None, record) of a run: the name is kept from the days the record was an issue comment."""
        return None, self._load(run, fresh=fresh)

    def _write_file(self, run, record):
        path = self.record_path(run)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=1)
            handle.write("\n")

    def _run_write(self, run, cid, record, step=None, claim=()):
        """Save the record and the working tree after a change: the file, then one commit on `pilot-run/<run>` (pushed), the file again with where it went.
        Never fails the call, except a claim lost to another run or a push another session won (`session-race`). Returns what `checkpoint` of a step answered."""
        self._race = False
        self._write_file(run, record)
        try:
            saved = self._save_work(run, record, step or record["step"], always_push=True, claim=claim)
        except Refused as err:
            if err.payload.get("reason") in ("lost-race",):
                raise
            saved = None if err.payload.get("reason") == "not-a-git-repo" else {"error": err.payload.get("reason"), "pushed": False, "commit": None}
        except Exception as err:  # saving never fails the step that asked for it
            saved = {"error": f"error: {err}"[:200], "pushed": False, "commit": None}
        self._write_file(run, record)
        if saved is None:
            return "nothing-to-park"
        self._race = bool(saved.get("error") and re.search(r"rejected|non-fast-forward|fetch first", str(saved["error"])))
        return {"ok": not saved.get("error") or saved.get("pushed", False), "pushed": saved.get("pushed", False), "commit": saved.get("commit"),
                **({"push_error": saved["error"]} if saved.get("error") else {})}

    def _verify_session(self, run, mine):
        """After a take-over's write: refused (`session-race`) when the push lost to another session's."""
        if getattr(self, "_race", False):
            raise Refused({"ok": False, "reason": "session-race", "run": run,
                           "hint": "another session wrote the run's branch first: leave the run to it, or `run resume` again after it stops"})

    def run_list(self):
        """The runs in progress: {run, workflow, state, step, awaiting, who}."""
        rows = []
        for item in self.list_runs():
            row = self._run_row(item["run"], item["record"], (self.wfs.get(item["record"].get("workflow")) or {}).get("steps"))
            if row:
                rows.append(row)
        return {"ok": True, "runs": rows}

    def spawn_command(self, number, waits_on):
        """The command that launches the child a parked run waits for."""
        intent = (waits_on.get("intent") or "").replace('"', "'")
        return f'/pilot-{waits_on["workflow"]} "{intent}" --parent {number}'

    def run_needs(self, number, workflow, intent):
        """Park run `number` at its current step until a child run of `workflow` (started with `--parent <number>`) ends well: a workflow that needs another.
        Returns the `launch` command; `spawn` is `auto` (open the child's session without asking) only when the run's gate mode is `never`. `needs-cycle` when `workflow` is in the run's chain."""
        _cid, record = self._run_comment(number, fresh=True)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if workflow not in self.wfs or workflow == "ticket":
            raise Refused({"ok": False, "reason": "unknown-workflow", "workflow": workflow, "allowed": sorted(w for w in self.wfs if w != "ticket")})
        if not str(intent or "").strip():
            raise Refused({"ok": False, "reason": "intent-required"})
        if self.needs_cycle(workflow, number):
            raise Refused({"ok": False, "reason": "needs-cycle", "workflow": workflow, "hint": "a workflow cannot need one already in its chain of parents"})
        spawn = pilot_checks.spawn_decision(pilot_checks.run_gate_mode(record, read_state()), True)  # a missing workflow always asks, unless the mode is never
        record["waits_on"] = {"workflow": workflow, "intent": intent.strip(), "spawn": spawn}
        record["state"] = "waiting"
        record["wait"] = {"condition": "child-ended", "reason": "needs", "since": now_iso(), "checked": now_iso(), "run": number}
        self._touch(record)
        self._run_write(number, _cid, record)
        return {"ok": True, "run": number, "waits_on": record["waits_on"], "launch": {"command": self.spawn_command(number, record["waits_on"]), "spawn": spawn},
                "event": self._run_event(number, record, "park")}

    def run_spawn_list(self):
        """The parked runs that wait for a child, with the command that launches it (`launch`, none once a child run exists) and the child's state."""
        runs = self.list_runs()
        out = []
        for item in runs:
            record = item["record"]
            if record.get("state") != "waiting" or not record.get("waits_on"):
                continue
            kids = [k for k in runs if k["record"].get("parent") == item["run"] and k["record"].get("workflow") == record["waits_on"]["workflow"]]
            kid = kids[-1] if kids else None
            row = {"run": item["run"], "waits_on": record["waits_on"], "child": kid["run"] if kid else None,
                   "child_state": (kid["record"].get("result") or kid["record"].get("state")) if kid else None}
            if not kid:
                row["launch"] = self.spawn_command(item["run"], record["waits_on"])
            out.append(row)
        return {"ok": True, "spawn": out}

    def run_wake(self):
        """The parked runs whose coded wait condition now holds on the default branch (their dependency, need or design system is merged): `wake` lists
        each with the `session_id` that holds it (None: a local or unknown session) and the `resume` command that continues it; `waiting` the others."""
        fetch_coordination_refs()
        base = next((r for r in ("origin/main", "main", "origin/master", "master") if git("rev-parse", "--verify", "-q", r).returncode == 0), None)
        parked = [i for i in self.list_runs() if i["record"].get("state") == "waiting" and (i["record"].get("wait") or {}).get("condition")]
        if not base or not parked:
            return {"ok": True, "wake": [], "waiting": [{"run": i["run"], "reason": (i["record"].get("wait") or {}).get("reason")} for i in parked]}
        wake, waiting = [], []
        with tempfile.TemporaryDirectory() as tmp:
            tree = os.path.join(tmp, "base")
            if git("worktree", "add", "--detach", tree, base).returncode:
                raise Refused({"ok": False, "reason": "git-failed", "command": "git worktree add"})
            try:
                for item in parked:
                    record, wait = item["record"], item["record"]["wait"]
                    target = (record.get("target") or [""])[0]
                    ctx = pilot_checks.Ctx({"ticket": target, "change": target.split("/")[0]}, tree, record.get("data"), self, record)
                    fn = pilot_checks.CONDITIONS.get(wait["condition"])
                    try:
                        problems = [p for p in fn(ctx) if not p.get("info")] if fn else []
                    except Exception:  # e.g. the run's ticket is not on the default branch: that run stays parked, the others are still woken
                        problems = [{"code": "condition-unreadable"}]
                    if problems:
                        waiting.append({"run": item["run"], "reason": problems[0]["code"]})
                        continue
                    url = ((record.get("session") or {}).get("url")) or ""
                    wake.append({"run": item["run"], "workflow": record["workflow"], "session_id": url.rsplit("/", 1)[-1] if "/session_" in url else None,
                                 "resume": f"/pilot-{record['workflow']} --resume {item['run'].split('/', 1)[1]}"})
            finally:
                git("worktree", "remove", "--force", tree)
        return {"ok": True, "wake": wake, "waiting": waiting}

    def release(self, record):
        """Delete the claim branches of a run (local and origin)."""
        released, self.release_failed = [], []
        for target in record.get("target") or []:
            ref = self.claim_ref(record["workflow"], target)
            git("branch", "-D", ref)
            if git("remote", "get-url", "origin").returncode == 0 and git("push", "origin", "--delete", ref).returncode and git_out("ls-remote", "--heads", "origin", ref):
                self.release_failed.append(ref)  # still on origin: `prune` lists it with the command that removes it
            released.append(ref)
        return released

    PRUNE_PATTERNS = ("change/{c}", "ticket/{c}/*", "pilot-claim/build/{c}", "pilot-claim/ticket/{c}/*", "pilot-run/build/{c}", "pilot-run/ticket/{c}/*")

    def prune(self, apply=False, only=None, spare=None):
        """The branches a merged change left on origin: `change/<ID>`, its `ticket/<ID>/*`, and the claim and run branches of its build and tickets, for every change
        whose `changes/<ID>/` is no longer on origin/main (`only`: that one; `spare`: a run still open, whose own branch and claim stay). Lists them; `apply` deletes them. What origin refuses to delete is `failed`,
        with the command a person with the right can run."""
        if git("remote", "get-url", "origin").returncode:
            return {"ok": True, "changes": [], "branches": [], "deleted": [], "failed": []}
        if git("fetch", "-q", "origin", "main").returncode or not git_out("rev-parse", "--verify", "-q", "refs/remotes/origin/main"):
            return {"ok": False, "reason": "no-origin-main", "hint": "without origin/main no change can be told merged: nothing is listed or deleted"}
        heads = [line.split("\t")[1][len("refs/heads/"):] for line in git_out("ls-remote", "--heads", "origin").splitlines() if "\t" in line]
        ids = sorted({m.group(1) for h in heads for m in [re.match(r"(?:change|ticket|pilot-claim/build|pilot-claim/ticket|pilot-run/build|pilot-run/ticket)/(CHG-\d+)", h)] if m})
        ids = [c for c in ids if (not only or c == only) and git("rev-parse", "--verify", "-q", f"origin/main:changes/{c}").returncode]
        keep = {f"pilot-run/{spare}", f"pilot-claim/{spare}"} if spare else set()
        branches = sorted(h for c in ids for h in heads if h not in keep and any(fnmatch.fnmatchcase(h, pat.format(c=c)) for pat in self.PRUNE_PATTERNS))
        out = {"ok": True, "changes": ids, "branches": branches, "deleted": [], "failed": []}
        if apply:
            for ref in branches:
                done = git("push", "origin", "--delete", ref)
                (out["deleted"] if done.returncode == 0 else out["failed"]).append(ref)
                if done.returncode == 0:
                    git("branch", "-D", ref)
        if out["failed"] or (branches and not apply):
            out["command"] = "git push origin --delete " + " ".join(out["failed"] or branches)
        return out

    def doctor(self, wiki_dir=WIKI_DIR, modules=None):
        """Cheap checks that the other commands can work here; changes nothing."""
        checks = []

        def check(name, ok, detail=""):
            checks.append({"name": name, "ok": bool(ok), "detail": detail})
            return bool(ok)

        check("python>=3.8", sys.version_info >= (3, 8), sys.version.split()[0])
        check("git-repository", git("rev-parse", "--is-inside-work-tree").returncode == 0, "the runs and the claims are git branches")
        remote = git("remote", "get-url", "origin").returncode == 0
        check("git-remote", remote, "origin" if remote else "no `origin`: claims and runs stay local (does not fail)")
        checks[-1]["ok"] = True
        login = None
        if self.gh:
            try:
                login = self.gh.me()
                check("github-api", True, f"authenticated as {login}")
                info = self.gh.repo_info()
                perms = info.get("permissions") or {}
                check("repo-write-permission", perms.get("push") or perms.get("admin"),
                      "the account can push" if perms.get("push") or perms.get("admin") else "read-only access: a run could not push its branches")
            except (GhError, ValueError, FileNotFoundError, KeyError) as err:
                check("github-api", False, str(err) or "gh CLI not found, or `gh api user` fails")
        if modules is None:
            modules = read_modules()
        for name, meta in MODULES.items():
            folder = wiki_dir if name == "wiki" else meta.get("dir")
            if modules.get(name) and folder:
                check(name, os.path.isdir(folder), f"{folder}/ found" if os.path.isdir(folder) else f"the {name} module is enabled but {folder}/ is missing: run {meta['use']}")
        try:
            with open(STATE_PATH, encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            state = {}
        ignored = git("check-ignore", "-q", self.RUN_DIR + "/x.json").returncode == 0
        check("runs-ignored", ignored or not os.path.isdir(".git"), "`.pilot/runs/` is ignored" if ignored else
              "`.pilot/runs/` is not in .gitignore (does not fail): a run's record would be committed with the work; add it")
        checks[-1]["ok"] = True
        old = sorted(p for pattern in ("wiki/feat/*.md", "wiki/uf/*.md", "wiki/persona/*.md", "architecture/adr/*.md", "architecture/rfc/*.md", "architecture/tickets/*.md", "architecture/runbooks/*.md")
                     for p in glob.glob(pattern))
        if old:
            check("v13-layout", True, f"{len(old)} files in the layout of version 13 (does not fail): `python3 .pilot/pilot.py bootstrap` migrates them")
            checks[-1]["paths"] = old[:10]
        unknown = sorted(k for k in state if k not in STATE_KEYS and k not in CONFIG_KEYS) if isinstance(state, dict) else []
        check("state-keys", not unknown, "all known" if not unknown else "obsolete keys of .pilot/state.json, remove them: " + ", ".join(unknown))
        if not pilot_checks.has_command(".", "test"):
            check("test-command", True, "`commands.test` is not configured (does not fail): the build then trusts the agent's `tests_ok` instead of running the tests; "
                  'set it: `python3 .pilot/pilot.py config set commands.test "<command>"`')
        undeclared = pilot_checks.undeclared_apps(".")
        if undeclared:
            check("apps-undeclared", True, f"{len(undeclared)} folders look like apps but the overview does not list them (does not fail): `/pilot-technical-frame` writes its `Apps` "
                  "(path included); with it, the guidelines get a folder per app and `appCommands.<app>.<key>` applies")
            checks[-1]["paths"] = sorted(undeclared)[:10]
        untold = [i["run"] for i in self.list_runs() if i["record"].get("parent_told") is False]
        if untold:
            check("parent-not-told", True, f"{len(untold)} ended runs never reported to their parent's session (does not fail): the parent waits; send each `tell_parent` message of "
                  "`run end`, then `run told <run>`: " + ", ".join(untold[:10]))
        failed = [c for c in checks if not c["ok"]]
        notes = [{"name": c["name"], "detail": c["detail"]} for c in checks if c["ok"] and "(does not fail" in c["detail"]]
        return {"ok": not failed, "login": login, "failed": failed, "notes": notes, "checks": checks}

    def snapshot(self):
        """The cockpit's document: the open changes (each with its tickets and their git state), the runs in progress, the claims, and what the project runs."""
        changes = []
        for row in pilot_checks.open_changes("."):
            plan_path = os.path.join("changes", row["id"], "plan.md")
            tickets = pilot_checks.plan_tickets(pilot_checks.read_spec(plan_path)) if row["has_plan"] else []
            done, claimed = pilot_checks.git_ticket_states(".", row["id"], tickets)
            row["tickets"] = [{"id": t["id"], "t": t["title"], "kind": t["kind"], "depends_on": t["depends_on"], "state": "merged" if t["id"] in done else "claimed" if t["id"] in claimed else "open"} for t in tickets]
            changes.append(row)
        runs = self.run_list()["runs"]
        state = read_state()
        doc = {"repo": getattr(self.gh, "repo", None), "at": now_iso(), "source": "pilot.py", "total": len(changes), "truncated": False,
               "changes": changes, "runs": runs, "claims": self.claims()}
        modules = state_modules()
        if modules is not None:
            doc["modules"] = modules
        doc["language"] = read_language()
        doc["gate"] = {"mode": pilot_checks.gate_mode(state), "critical_paths": pilot_checks.critical_paths_of(state)}
        doc["workflows"] = sorted(self.wfs)
        doc["workflowSteps"] = workflow_steps(self.wfs)
        doc["workflowPatterns"] = workflow_patterns(self.wfs)
        while len(json.dumps(doc, ensure_ascii=False).encode()) > SNAPSHOT_MAX_BYTES and (changes or runs):
            del changes[len(changes) * 9 // 10:]
            del runs[len(runs) * 9 // 10:]
            doc["truncated"] = True
        doc["total"] = len(changes)
        return doc

    def parent_chain(self, run):
        """The runs above `run`, nearest first: [(run, record)] following `parent` (a cycle or a missing record stops it)."""
        chain, seen = [], {run}
        while run:
            record = self._load(run, quiet=True)
            if not record or run in [c for c, _r in chain] or not record.get("parent") or record["parent"] in seen:
                break
            run = record["parent"]
            seen.add(run)
            parent = self._load(run, quiet=True)
            if not parent:
                break
            chain.append((run, parent))
        return chain

    def needs_cycle(self, workflow, run):
        """`needs-cycle` when `workflow` is the workflow of `run` or of a run above it: a workflow cannot need one already in its chain."""
        mine = (self._load(run, quiet=True) or {}).get("workflow")
        return workflow == mine or workflow in [r.get("workflow") for _c, r in self.parent_chain(run)]

    def run_start(self, workflow, target=None, data=None, session_id=None, session_url=None, who=None, parent=None):
        """Start a run: a target (ids, comma separated) is claimed with the run's branch, pushed together (`lost-race` when another run holds one); a run with no
        target is named by a short random id. The run is `<workflow>/<name>`."""
        wf = self._wf(workflow)
        if data is not None and not isinstance(data, dict):
            raise Refused({"ok": False, "reason": "bad-data", "hint": "`--data` is a JSON object"})
        if (data or {}).get("gate") is not None and data["gate"] not in pilot_checks.GATE_MODES:
            raise Refused({"ok": False, "reason": "bad-gate", "allowed": list(pilot_checks.GATE_MODES)})
        targets = split_csv(target) if target else []
        if wf_cfg(self.wfs, workflow)["consumes"] and not targets:
            raise Refused({"ok": False, "reason": "target-required", "workflow": workflow, "hint": "`pilot.py pool` lists what is free"})
        name = targets[0] if len(targets) == 1 else secrets.token_hex(4)
        if not re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)?", name):
            raise Refused({"ok": False, "reason": "bad-name", "name": name})
        run = f"{workflow}/{name}"
        old = self._load(run, quiet=True)
        if old and old["state"] != "done":
            raise Refused({"ok": False, "reason": "run-in-progress", "run": run, "step": old["step"], "hint": "`pilot.py run resume`"})
        if not parent and workflow == "ticket" and targets:  # a ticket of a change being built reports to that build, whether or not its session was launched with `--parent`
            build = f"build/{targets[0].split('/')[0]}"
            held = self._load(build, quiet=True)
            if held and held["state"] != "done":
                parent = build
        if parent:
            above = self._load(parent, quiet=True)
            if not above:
                raise Refused({"ok": False, "reason": "parent-not-found", "run": parent})
            if self.needs_cycle(workflow, parent):
                raise Refused({"ok": False, "reason": "needs-cycle", "run": parent, "hint": f"{workflow} is already in the chain of runs above this one"})
        record = {"v": 2, "workflow": workflow, "target": targets, "state": "running", "step": wf["steps"][0]["id"], "history": [], "loops": {},
                  "assumptions": [], "data": data or {}, "started": now_iso(), "session": self._new_session(session_id, session_url, who),
                  **({"parent": parent} if parent else {})}
        waiting = self._enter(record, wf["steps"][0])
        self._touch(record)
        self._fresh = self._leave_old_run_branch(run) if targets else None
        try:
            self._run_write(run, None, record, wf["steps"][0]["id"], claim=targets)
        finally:
            self._fresh = None
        return {"ok": True, "run": run, "claimed": [self.claim_ref(workflow, t) for t in targets], "step": self.step_view(wf["steps"][0]),
                **({"waiting": {"kind": waiting, "step": wf["steps"][0]["id"]}} if waiting else {}), "event": self._run_event(run, record, "start")}

    def _leave_old_run_branch(self, run):
        """A run that starts and wins its claim begins on the current tree: the `pilot-run/<run>` an earlier, ended or abandoned run left (here or on origin) is
        not its base. Drops the local branch and returns {"lease": sha or ""} of origin's, which the first save overwrites (`--force-with-lease` on that sha)."""
        branch = self.run_branch(run)
        if git_out("symbolic-ref", "-q", "--short", "HEAD") != branch:
            git("branch", "-D", branch)
        if git("remote", "get-url", "origin").returncode:
            return {"lease": ""}
        git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        return {"lease": git_out("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}")}

    def _save_work(self, run, record, step, always_push=True, claim=()):
        """Save the working tree of a run: one commit on `pilot-run/<run>` (built from the whole working tree and the run's record, without touching the
        current branch or index), pushed when a remote exists with the claim branches of `claim` (atomically: one that exists makes the push fail, `lost-race`),
        and noted in `record` (the caller writes it). None when there is nothing to save. Raises Refused where git cannot."""
        branch = self.run_branch(run)
        if git("rev-parse", "--is-inside-work-tree").returncode:
            raise Refused({"ok": False, "reason": "not-a-git-repo"})
        head = git_out("rev-parse", "--verify", "-q", "HEAD")
        if not head:
            raise Refused({"ok": False, "reason": "no-commit", "hint": "the repository has no commit to park the work on"})
        tip = git_out("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        remote_url = git("remote", "get-url", "origin").returncode == 0
        refs = [self.claim_ref(record["workflow"], t) for t in claim]
        for ref in refs:  # a claim held in this clone
            if git_out("rev-parse", "--verify", "-q", f"refs/heads/{ref}"):
                raise Refused({"ok": False, "reason": "lost-race", "claim": ref})
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            git("read-tree", "HEAD", env=env, check=True)
            git("add", "-A", env=env, check=True)
            git("add", "-f", "--", self.record_path(run), env=env, check=True)
            tree = git_out("write-tree", env=env)
        fresh = getattr(self, "_fresh", None)
        if not tip and remote_url and not fresh:  # a new container: the earlier save is on the remote only
            remote = f"refs/remotes/origin/{branch}"
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:{remote}")
            saved = git_out("rev-parse", "--verify", "-q", remote)
            if saved and git("merge-base", "--is-ancestor", saved, head).returncode and tree not in (
                    git_out("rev-parse", f"{head}^{{tree}}"), git_out("rev-parse", f"{saved}^{{tree}}")):
                raise Refused({"ok": False, "reason": "restore-first", "branch": branch,
                               "hint": "this tree never restored the saved work: saving it would replace that work; `pilot.py run restore` first"})
        base = tip or head
        committed = False
        if tree != git_out("rev-parse", f"{base}^{{tree}}"):
            parents = ["-p", base]
            if tip and head != tip and git("merge-base", "--is-ancestor", head, tip).returncode:  # the tree moved onto a newer base (the rebased change): the branch joins it, so its PR merges against that base
                parents += ["-p", head]
            commit = git_out("commit-tree", tree, *parents, "-m", f"wip(run {run}): {record['workflow']} {step}", env=git_identity(), check=True)
            git("update-ref", f"refs/heads/{branch}", commit, check=True)
            tip, committed = commit, True
        if not tip:
            return None
        pushed, error = False, None
        if not remote_url:
            error = "no-remote"
            for ref in refs:
                git("update-ref", f"refs/heads/{ref}", tip, check=True)
        elif not always_push and not committed and (record.get("parked") or {}).get("pushed") and record.get("commit") == tip:
            pushed = True
        else:
            specs = [f"{tip}:refs/heads/{branch}"] + [f"{tip}:refs/heads/{ref}" for ref in refs]
            lease = [f"--force-with-lease=refs/heads/{ref}:" for ref in refs]
            if fresh and refs:  # the first save of a run that won its claim replaces what an earlier run left on its branch
                lease.append(f"--force-with-lease=refs/heads/{branch}:{fresh['lease']}")
            done = git("push", "--atomic", *lease, "-u", "origin", *specs) if refs else git("push", "-u", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
            pushed, error = done.returncode == 0, (done.stderr.strip()[-300:] if done.returncode else None)
            if refs and not pushed:
                raise Refused({"ok": False, "reason": "lost-race", "claim": refs, "detail": error})
            if refs:
                for ref in refs:
                    git("update-ref", f"refs/heads/{ref}", tip)
        record.update({"branch": branch, "commit": tip, "parked": {"at": now_iso(), "step": record["step"], "pushed": pushed}})
        return {"branch": branch, "commit": tip, "committed": committed, "pushed": pushed, "error": error}

    def run_park(self, number):
        """Save the working tree on demand (a session that ends with no step to advance). Every `run advance` and `run note` already does it."""
        cid, record = self._run_comment(number)
        self._touch(record)
        saved = self._run_write(number, cid, record)
        if saved == "nothing-to-park":
            return {"ok": True, "run": number, "parked": False, "reason": "nothing-to-park"}
        return {"ok": True, "run": number, "parked": True, "branch": record.get("branch"), "commit": record.get("commit"), "pushed": saved["pushed"],
                "event": self._run_event(number, record, "park"), **({"push_error": saved["push_error"]} if "push_error" in saved else {})}

    def run_end(self, number, result=None, data=None):
        """Close a run: the record stays on its branch (a Recette's record is read from it, a prototype's verdict too) and the claims are released.
        A successful end (no result, or `ok`) also returns `next`: what the finished workflow makes startable."""
        cid, record = self._run_comment(number)
        if record.get("question"):  # an open question is a human's to answer
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"],
                           "hint": "`pilot.py run answer` first"})
        record.update({"state": "done", "ended": now_iso(), "result": result, "step": record["step"]})
        record.pop("wait", None)
        self._touch(record)
        if data:
            record["record"] = data
        notice = self._parent_notice(number, record)
        if notice:
            record["parent_told"] = False  # until `run told`: `doctor` lists a child that ended and never reported
        released = self.release(record)
        record["claims_released"] = released
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "result": result, "released": released,
                **({"release_failed": self.release_failed, "hint": "origin refused the deletion: `pilot.py run prune --apply`, or the command it prints"} if self.release_failed else {}), "next": self._next(record["workflow"]) if result in (None, "ok") else [],
                **({"tell_parent": notice} if notice else {}), "event": self._run_event(number, record, "end")}

    def _parent_notice(self, number, record):
        """What a child run owes its parent's session when it ends, composed by code: `{parent, session_id, message}` (`session_id` None: no session known,
        the human is told); None for a run without a parent. The message is sent, then `run told` records it."""
        parent = record.get("parent")
        if not parent:
            return None
        try:
            session = self._run_comment(parent)[1].get("session") or {}
        except Refused:
            session = {}
        url = session.get("url") or ""
        sid = url.rsplit("/", 1)[-1] if "/session_" in url else session.get("id")
        assumptions = [str(a.get("text") if isinstance(a, dict) else a)[:200] for a in record.get("assumptions", [])][:5]
        message = (f"{number} ended: {record.get('result') or 'ok'}." + (" Assumptions: " + " | ".join(assumptions) + "." if assumptions else "")
                   + f" Details: `python3 .pilot/pilot.py run show {number}`. Go on with `{parent}`: `python3 .pilot/pilot.py run wake`, then its `resume`.")
        return {"parent": parent, "session_id": sid, "message": message}

    def run_archivable(self, number):
        """What a parent checks before archiving the session of an ended child run: the run is done with a result `ok`, its parent was told and the run has a session. Returns that
        `session_id`; the parent then requires the session to be idle with no unpushed work (`get_session`) before `archive_session`. A refusal says why it must not be archived."""
        _cid, record = self._run_comment(number, fresh=True)
        if record.get("state") != "done" or record.get("result") not in (None, *pilot_checks.CHILD_OK):
            raise Refused({"ok": False, "reason": "not-ended-ok", "run": number, "state": record.get("state"), "result": record.get("result")})
        if not record.get("parent"):
            raise Refused({"ok": False, "reason": "no-parent", "run": number, "hint": "only a child's session is archived, by its parent"})
        if record.get("parent_told") is False:
            raise Refused({"ok": False, "reason": "parent-not-told", "run": number, "hint": "send `tell_parent`, then `run told`"})
        url = (record.get("session") or {}).get("url") or ""
        sid = url.rsplit("/", 1)[-1] if "/session_" in url else None  # `archive_session` takes the `session_…` id of the claude.ai URL, not a local session id
        if not sid:
            raise Refused({"ok": False, "reason": "no-session", "run": number})
        return {"ok": True, "run": number, "session_id": sid}

    def run_told(self, number):
        """Record that the parent's session was told of this ended run (the message `run end` returned as `tell_parent`)."""
        cid, record = self._run_comment(number)
        if record.get("state") != "done" or record.get("parent_told") is not False:
            raise Refused({"ok": False, "reason": "nothing-to-tell", "run": number, "hint": "only an ended run with a parent that `run end` asked to report"})
        record["parent_told"] = True
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "parent_told": True}

    NEXT = {"need": ("build",), "build": ("accept",)}  # workflow -> the workflows its products feed

    def _next(self, workflow):
        """What a finished `workflow` run makes startable, from the files: `[{workflow, target, command, waits_on?}]`, free targets only (need: the approved
        changes to build; build: the capabilities to accept)."""
        out = []
        for nxt in self.NEXT.get(workflow, ()):
            held = {c["target"] for c in self.claims(nxt)}
            for target in self._candidates(nxt):
                if target in held:
                    continue
                step = self.resolve(nxt, target)
                if step["action"] == "start":
                    out.append({"workflow": nxt, "target": target, "command": f"/pilot-{nxt} {target}", **({"waits_on": step["waits_on"]} if step.get("waits_on") else {})})
        return out

    def pr_merge(self, number, method="squash", run=None):
        """Merge a PR whose CI is green (the only way a PR is merged: the workflow's, after its final gate when there is one). A build run's PR is refused
        (`outside-allowed-files`) when it changes a file outside the `allowed_paths` of its plan's tickets (and the change's own files, and test files)."""
        pull = self.gh.get_pull(number)
        if pull.get("merged"):  # merged by hand meanwhile: nothing to merge, the run goes on
            return {"ok": True, "pr": number, "merged": True, "already": True, "sha": pull.get("merge_commit_sha") or ""}
        verdict, waited = self.pr_ci(number), 0
        while verdict.get("ci_reason") and waited < pilot_checks.CI_WAIT:  # no check registered yet (a young PR): wait for the grace period, bounded
            pilot_checks._sleep(pilot_checks.CI_POLL)
            waited += pilot_checks.CI_POLL
            verdict = self.pr_ci(number)
        if verdict["ci"] != "green":
            raise Refused({"ok": False, "reason": "ci-not-green", **verdict})
        if run and run.startswith("build/"):
            problems = pilot_checks.merge_scope_problems(".", run.split("/", 1)[1], self.gh.pull_files(number))
            if problems:
                raise Refused({"ok": False, "reason": "outside-allowed-files", "pr": number, "problems": problems})
        done = self.gh.merge_pull(number, method)
        out = {"ok": True, "pr": number, "merged": bool(done.get("merged")), "sha": done.get("sha", "")}
        if out["merged"]:
            head = (pull.get("head") or {}).get("ref")
            if head and head != (pull.get("base") or {}).get("ref") and ((pull.get("head") or {}).get("repo") or {}).get("full_name") == self.gh.repo:
                try:  # the PR's branch is spent (best effort)
                    self.gh.delete_branch(head)
                    out["deleted"] = head
                except Exception:
                    pass
        if out["merged"]:  # the merged change's branches are spent: the build run's change, or the changes whose folder this PR removed (best effort)
            try:
                ids = {run.split("/", 1)[1]} if run and run.startswith("build/") else {m.group(1) for f in self.gh.pull_files(number) for m in [re.match(r"changes/(CHG-\d+)/", f)] if m}
                pruned = [self.prune(apply=True, only=c, spare=run) for c in sorted(ids)]  # the build run is still open: its `run end` saves its branch again
                if any(p["branches"] for p in pruned):
                    out["pruned"] = [b for p in pruned for b in p["deleted"]]
                    if any(p["failed"] for p in pruned):
                        out["prune_failed"] = [b for p in pruned for b in p["failed"]]
            except Exception:
                pass
        if out["merged"]:  # what this merge unblocks: the parked runs to wake (best effort, the merge stands)
            try:
                out["wake"] = self.run_wake()["wake"]
            except Exception as err:  # the merge stands; the merging session tells the human to resume the parked runs
                out["wake"], out["wake_error"] = [], (err.payload.get("reason") if isinstance(err, Refused) else str(err)[:200])
        return out

    # ---- the run: state, steps, the session on it -------------------------------------------------------------
    def _wf(self, workflow):
        if workflow not in self.wfs:
            raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(self.wfs)})
        return self.wfs[workflow]

    def _run_event(self, number, record, action):
        event = {"kind": "run", "run": number, "workflow": record["workflow"], "step": record["step"], "state": record["state"],
                 "loops": record["loops"], "action": action, "by": self._me(), "at": now_iso()}
        if record.get("target"):
            event["target"] = record["target"]
        if record.get("question"):
            event["question"] = record["question"]["text"]  # the open question the run waits on, shown by the dashboard
            if record["question"].get("card"):
                event["card"] = record["question"]["card"]
        gate = Machine.gate_card(record, (self.wfs.get(record["workflow"]) or {}).get("steps"))  # a run on a workflow no longer shipped still ends and parks
        if gate:
            event["card"] = gate
        if record.get("branch"):
            event["branch"] = record["branch"]  # where the run's work in progress is parked
        if (record.get("data") or {}).get("escalated"):
            event["escalated"] = record["data"]["escalated"]  # a check, judge or validator out of loops: the run waits for a human
        if record.get("result"):
            event["result"] = record["result"]  # a finished run's outcome (a prototype's accepted or rejected), shown by the dashboard
        if record.get("wait"):
            event["reason"] = record["wait"]["reason"]  # a coded wait condition not met yet
        if record["state"] == "waiting-human":
            event["wait_id"] = self.wait_id(record)  # which wait it is: `run reply` refuses a reply written for another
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

    @staticmethod
    def wait_id(record):
        """Changes at every advance, answer or end of a step: a reply written for one wait cannot be applied to a later wait at the same step."""
        return str(len(record.get("history") or []))

    def _new_session(self, session_id=None, session_url=None, who=None):
        """`who`, the login the human typed in the cockpit (it launched the session), wins over what the environment or the token says."""
        info = session_info(self.environ, session_id, session_url)
        who = (who or "").strip().lstrip("@")
        if who and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", who):
            raise Refused({"ok": False, "reason": "bad-who", "hint": f"--who {who!r} is not a GitHub login"})
        now = now_iso()
        return {**info, "who": who or info["who"] or self._me(),
                "started": now, "token": secrets.token_hex(8)}

    def _touch(self, record, fresh=None):
        """`fresh` replaces the session block (a run start or resume); a run recorded before sessions existed adopts the caller's."""
        if fresh is not None or not record.get("session"):
            record["session"] = fresh or self._new_session()

    def _condition_problems(self, condition, number, record):
        """The problems of a coded condition (none: it holds, or the id is unknown). It reads the working tree, the project's config and
        the ticket of run `number`."""
        return [p for p in self._condition_raw(condition, record)[0] if not p.get("info")]

    def _condition_raw(self, condition, record):
        """(what a coded condition returns, the Ctx it ran in): a gate that opens leaves `ctx.gate_opened` (why)."""
        fn = pilot_checks.CONDITIONS.get(condition)
        target = (record.get("target") or [""])[0]
        ctx = pilot_checks.Ctx({"ticket": target, "change": target.split("/")[0]}, ".", record.get("data"), self, record)
        return (list(fn(ctx)) if fn else []), ctx

    def _wait_condition(self, step, number, record):
        """The problems of a wait step's coded condition (none: met, or the step has no condition). Origin is fetched first: a condition reads `refs/remotes/origin`,
        and a session's clone may predate the merge it waits for."""
        fetch_coordination_refs()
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
            elif step.get("only_if"):
                raw, ctx = self._condition_raw(step["only_if"], record)
                if any(not p.get("info") for p in raw):
                    entry = {"result": "skip", "auto": step["only_if"]}
                else:
                    opened = getattr(ctx, "gate_opened", None)
                    if opened:  # the gate opens: remember why, for its card
                        record.setdefault("data", {}).setdefault("gate_why", {})[step["id"]] = {"mode": opened["mode"], "reasons": list(opened["reasons"])}
                    break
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
        keep = {"run": record["wait"]["run"]} if (record.get("wait") or {}).get("run") else {}  # a needs park keeps the run it belongs to
        record["wait"] = {"condition": step["condition"], "reason": reason, "since": since or now_iso(), "checked": now_iso(), **keep}
        return {"kind": "condition", "step": step["id"], "condition": step["condition"], "reason": reason}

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

    @staticmethod
    def _step_index(record, steps, step_id=None):
        """The index of the run's recorded step (or `step_id`) in the workflow, `step-removed` when an update took it away."""
        want = step_id or record["step"]
        for i, x in enumerate(steps):
            if x["id"] == want:
                return i
        raise Refused({"ok": False, "reason": "step-removed", "step": want, "workflow": record["workflow"],
                       "hint": "the workflow no longer has this step: `pilot.py run end` this run, then start it again"})

    @staticmethod
    def changes_card(record):
        """What the run changed, for the human who validates it, by code: the files of the run's last saved commit against the default branch
        (`.pilot/` left out), at most CARD_FILES, each with its status and, for a wiki or architecture entry, its title. None where the commit is not in this clone."""
        commit = record.get("commit")
        if not commit or git("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            return None
        base = next((m for m in (git_out("merge-base", commit, ref) for ref in ("origin/main", "main", "origin/master", "master")) if m), None)
        if not base:
            return None
        listed = git_out("diff", "--name-status", "--no-renames", "-z", base, commit).split("\0")
        rows = [(listed[i], listed[i + 1]) for i in range(0, len(listed) - 1, 2) if not listed[i + 1].startswith(".pilot/")]
        files = []
        for status, path in rows[:CARD_FILES]:
            entry = {"path": path, "status": status[:1]}
            if status[:1] != "D" and path.endswith(".md") and path.split("/")[0] in ("wiki", "architecture"):
                front, _body = pilot_checks.split_front(git_out("show", f"{commit}:{path}"))
                title = pilot_checks.front_value(front, "title")
                if title:
                    entry["title"] = str(title)[:CARD_ITEM_MAX]
            files.append(entry)
        return {"total": len(rows), "files": files, "branch": record.get("branch")} if rows else None

    @staticmethod
    def gate_documents(record, step):
        """The documents a human validates at a gate, read by code from the run's last saved commit (else the working tree), verbatim: the change and its deltas
        where the step takes a WIKI, the plan where it takes a PLAN. [{path, text, truncated}] bounded by CARD_DOC_MAX and CARD_DOCS."""
        kinds = {kind for kind, _what in step.get("in") or []}
        if not kinds & {"WIKI", "PLAN"}:
            return []
        commit = record.get("commit")
        if commit and git("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            commit = None
        if commit:
            names = git_out("ls-tree", "-r", "--name-only", commit, "--", "changes").splitlines()
        else:
            names = sorted(os.path.relpath(os.path.join(d, f), ".").replace(os.sep, "/") for d, _s, fs in os.walk("changes") for f in fs)
        target = (record.get("target") or [""])[0]
        if re.fullmatch(r"CHG-\d+", target):
            ids = [target]
        else:  # a run that works no target (need) writes a change main does not have yet
            on_main = set()
            for ref in ("origin/main", "main", "origin/master", "master"):
                if git("rev-parse", "--verify", "-q", ref).returncode == 0:
                    base = (git_out("merge-base", commit, ref) if commit else "") or ref  # what main had when the run began
                    on_main = set(git_out("ls-tree", "-r", "--name-only", base, "--", "changes").splitlines())
                    break
            ids = sorted({n.split("/")[1] for n in names if n not in on_main and re.fullmatch(r"changes/CHG-\d+/.*", n)})
        out = []
        for cid in ids:
            folder = f"changes/{cid}"
            wanted = (["change.md"] + sorted(n[len(folder) + 1:] for n in names if n.startswith(f"{folder}/specs/") and n.endswith(".md")) if "WIKI" in kinds else []) + (
                ["plan.md"] if "PLAN" in kinds else [])
            for name in wanted:
                path = f"{folder}/{name}"
                if path not in names or len(out) >= CARD_DOCS:
                    continue
                if commit:
                    text = git("show", f"{commit}:{path}").stdout
                else:
                    with open(path, encoding="utf-8") as handle:
                        text = handle.read()
                out.append({"path": path, "text": text[:CARD_DOC_MAX], "truncated": len(text) > CARD_DOC_MAX})
        return out

    @staticmethod
    def gate_display(card):
        """The gate as the human reads it, in markdown, to print verbatim: the title, why a human decides, the documents to validate in full, the assumptions."""
        if card.get("kind") != "gate":
            return None
        out = [f"## {card.get('title') or 'Gate'}"]
        if card.get("why"):
            out += ["", "**Why a human decides**"] + [f"- {t}" for t in card["why"]]
        for doc in card.get("documents") or []:
            out += ["", f"### {doc['path']}" + (" (truncated)" if doc.get("truncated") else ""), "", "````markdown", doc["text"].rstrip("\n"), "````"]
        if card.get("assumptions"):
            out += ["", "**Assumptions**"] + [f"- {a}" for a in card["assumptions"]]
        return "\n".join(out)

    @staticmethod
    def gate_card(record, steps):
        """What a human decides at a gate or after an escalation, bounded for the snapshot: assembled by code from the run, never written by an agent
        except the dossier (checked by `pilot_checks.parse_dossier`). None when the run waits for no gate or escalation."""
        awaiting = Machine.awaiting(record)
        if not awaiting or awaiting["kind"] not in ("gate", "escalation"):
            return None
        cut = lambda s: str(s or "")[:CARD_ITEM_MAX]
        data = record.get("data") or {}
        if awaiting["kind"] == "escalation":
            escalated = data.get("escalated") or {}
            return {"kind": "escalation", "from": escalated.get("from"), "failures": escalated.get("failures"),
                    "problems": [cut(p) for p in (escalated.get("problems") or [])[:CARD_ITEMS]]}
        step = next((x for x in steps or [] if x["id"] == record.get("step")), None)
        if step is None:  # the workflow is no longer shipped, or the step is gone: no hollow card
            return None
        card = {"kind": "gate", "step": record.get("step"), "title": step.get("title"),
                "choices": [{"result": "ok", "label": "validate", "note": False}] + [
                    {"result": "reject:" + r["label"], "label": r["label"], "to": r.get("to"), "note": bool(r.get("note"))} for r in step.get("on_reject") or []],
                "needs": [cut(": ".join(map(str, n))) for n in (step.get("in") or [])[:CARD_ITEMS]],
                "assumptions": [cut(a) for a in (record.get("assumptions") or [])[:CARD_ITEMS]]}
        documents = Machine.gate_documents(record, step)
        if documents:
            card["documents"] = documents  # what the human validates, verbatim: never a session's account of it
        why = (data.get("gate_why") or {}).get(record.get("step"))
        if why:
            card["why"] = [cut(t) for t in pilot_checks.gate_reason_texts(why.get("mode"), why.get("reasons") or [])[:CARD_ITEMS]]  # why a human decides here, from the gate's condition
        overrides = sum(1 for h in record.get("history") or [] if h.get("override"))
        if overrides:
            card["overrides"] = overrides
        escalated = data.get("escalated")
        if escalated:  # a check, judge or validator out of loops with `then: gate`: the human decides at the gate, with what failed
            card["escalated"] = {"from": escalated.get("from"), "failures": escalated.get("failures"),
                                 "problems": [cut(p) for p in (escalated.get("problems") or [])[:CARD_ITEMS]]}
        if data.get("pr") is not None:
            card["pr"] = data["pr"]
        changes = Machine.changes_card(record)
        if changes:
            card["changes"] = changes
        if data.get("dossier"):
            sections, _problems = pilot_checks.parse_dossier(data["dossier"])
            card["dossier"] = sections if sections else {"unchecked": str(data["dossier"])[:pilot_checks.DOSSIER_SECTION_MAX * 2]}
        return card

    @staticmethod
    def _run_row(number, record, steps=None):
        """A run in progress as the cockpit needs it (compact, never the private session `token`); None for a finished run."""
        if record.get("state") in (None, "done"):
            return None
        cut = lambda s: str(s or "")[:RUN_TEXT_MAX]
        row = {"run": number, "workflow": record.get("workflow"), "step": record.get("step"), "state": record["state"]}
        if record.get("target"):
            row["target"] = record["target"]  # the entries the run works on: the cockpit shows it on their cards
        history = record.get("history") or []
        if history and history[-1].get("at"):
            row["at"] = history[-1]["at"]  # when the run last moved: "waiting since"
        asked = (record.get("question") or {}).get("text")
        awaiting = Machine.awaiting(record)
        if awaiting:
            row["awaiting"] = {"kind": awaiting["kind"], "step": awaiting["step"], "wait_id": Machine.wait_id(record)}
            if asked:
                row["awaiting"]["text"] = cut(asked)
        if asked:
            row["question"] = cut(asked)
            if record["question"].get("card"):
                row["card"] = record["question"]["card"]  # the checked card (bounded by the parser): what the cockpit will render as buttons
        gate = Machine.gate_card(record, steps)
        if gate:
            row["card"] = gate  # the gate's or escalation's dossier, assembled by code (bounded): what the cockpit shows the human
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
        if record.get("parent"):
            row["parent"] = record["parent"]
        if record.get("waits_on"):
            row["waits_on"] = {k: cut(v) for k, v in record["waits_on"].items()}
        return row

    def run_show(self, number):
        _cid, record = self._run_comment(number)
        step = next((s for s in self._wf(record["workflow"])["steps"] if s["id"] == record["step"]), None)
        overrides = [{"step": h["step"], "reason": h["override"]["reason"], "codes": h["override"]["codes"], "at": h["at"]}
                     for h in record.get("history", []) if h.get("override")]
        gate = Machine.gate_card(record, self._wf(record["workflow"])["steps"])
        return {"ok": True, "run": number, "overrides": overrides, **record, **({"card": gate, "display": Machine.gate_display(gate)} if gate else {}),
                "current": self.step_out(record, step) if step else None}

    def run_note(self, number, assumption=None, data=None):
        """Record an assumption (with its default, shown at the gate) or a value the later steps need (e.g. the executant).
        A `dossier` string noted at build's `report` step is checked (`bad-dossier` twice, then kept and shown unchecked)."""
        if data is not None and not isinstance(data, dict):
            raise Refused({"ok": False, "reason": "bad-data", "hint": "`--data` is a JSON object"})
        if "gate" in (data or {}):
            raise Refused({"ok": False, "reason": "gate-fixed-at-start", "hint": "`run start build --data '{\"gate\": ...}'` is the only way: a run does not waive its own gate"})
        cid, record = self._run_comment(number)
        if isinstance((data or {}).get("dossier"), str) and record.get("step") == "report":
            _sections, problems = pilot_checks.parse_dossier(data["dossier"])
            tries = (record.get("dossier_refused") or 0) + 1
            if problems and tries <= pilot_checks.DOSSIER_RETRIES:  # the third malformed dossier is kept, shown unchecked: no agent loops on the format
                record["dossier_refused"] = tries
                self._run_write(number, cid, record)
                raise Refused({"ok": False, "reason": "bad-dossier", "problems": problems, "attempt": tries,
                               "hint": "write the dossier under the headings of `pilot-task-write-dossier.md`: " + ", ".join(pilot_checks.DOSSIER_SECTIONS)})
            record.pop("dossier_refused", None)
        for a in ([assumption] if isinstance(assumption, str) else assumption or []):
            record["assumptions"].append(a)
        record["data"].update(data or {})
        self._touch(record)
        checkpoint = self._run_write(number, cid, record)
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
        self._write_file(number, record)
        return record["outcome"]

    def run_advance(self, number, result, note=None, question=None, problems=None, override=None):
        """The next step after the current one, decided by the workflow's data: ok, skip, loop (a human revised: back to the
        step that audits), fail (a check, judge or validator: back to the producer, twice at most, then the gate or a wait),
        reject:<label> (a gate sends the work back where its label says) or blocked (the agent step's `ask` is open: the run
        waits for `run answer`; only a step that carries `ask`; its `question` is a `QUESTION [yes-no|choice|open]` card checked by code,
        refused `bad-question` twice per step, the next malformed one kept as an open question). A human-optional step opened only by `blocked` is skipped here.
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
        refused = record.get("question_refused")  # cleared only by a non-blocked advance from the step: a run that ends keeps it, and is over
        if result != "blocked" and refused and refused.pop(cur["id"], None) is not None and not refused:
            record.pop("question_refused")  # the step was left without a question: its count of refused cards starts over
        if result == "blocked":
            if not cur.get("ask"):
                raise Refused({"ok": False, "reason": "no-ask-here", "step": cur["id"],
                               "hint": "this step cannot ask: record an assumption with `run note --assumption` and go on"})
            if not (question or "").strip():
                raise Refused({"ok": False, "reason": "question-required", "step": cur["id"]})
            question = pilot_checks.question_from(question)
            card, card_problems = pilot_checks.parse_question(question)
            refused = record.setdefault("question_refused", {})
            if card_problems:
                tries = refused.get(cur["id"], 0) + 1
                if tries <= pilot_checks.QUESTION_RETRIES:  # a third malformed card goes through as an open question: no agent loops on the format
                    refused[cur["id"]] = tries
                    self._run_write(number, cid, record)
                    raise Refused({"ok": False, "reason": "bad-question", "step": cur["id"], "problems": card_problems, "attempt": tries,
                                   "hint": "write the card as `pilot-link-agent-contract.md` says: QUESTION [yes-no|choice|open], its options, a RECOMMENDATION; in doubt, open. "
                                           + ("The next card that fails is kept as an open question." if tries == pilot_checks.QUESTION_RETRIES else "")})
                card = pilot_checks.open_card(question)
            refused.pop(cur["id"], None)
            if not refused:
                record.pop("question_refused")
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
            record["history"][-1]["override"] = {"reason": override.strip(), "codes": outcome["codes"], "by": self._me()}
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
            record["question"] = {"step": cur["id"], "text": question.strip(), "card": card, "at": now_iso()}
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
        checkpoint = self._run_write(number, cid, record, cur["id"])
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
        session["answered_by"] = {"who": self._me(), "at": now_iso()}
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "state": "answered", "step": self.step_out(record, target),
                "event": self._run_event(number, record, "answer")}

    def run_relay(self, number):
        """Where a child run's open question goes first: its parent run (the change's build, for a ticket), with what the change already knows
        (the plan's technical decisions, the answers recorded in the parent and in its other children), so the parent answers from it or asks the human.
        The reply is a plain `run answer` on the child. `parent` and `session` are null when there is no parent to relay to."""
        _cid, record = self._run_comment(number)
        question = record.get("question")
        if not question:
            raise Refused({"ok": False, "reason": "no-question", "run": number})
        parent = record.get("parent")
        out = {"ok": True, "run": number, "question": question, "parent": None, "session": None, "known": []}
        if not parent:
            return out
        try:
            parent_record = self._run_comment(parent)[1]
        except Refused:
            return out
        out["parent"], out["session"] = parent, parent_record.get("session")
        change = parent.split("/", 1)[1] if "/" in parent else ""
        plan = self._plan_of(change) if pilot_checks.CHG_ID.fullmatch(change) else None
        for b in pilot_checks.spec_blocks(plan, "Technical Decisions") if plan else []:
            out["known"].append({"source": f"plan {b['id']}", "text": f"{b['name']}: {pilot_checks.bullet_value(b, 'why') or ''}".strip()})
        for item in self.list_runs():
            rec = item["record"]
            if item["run"] == number or not (item["run"] == parent or rec.get("parent") == parent):
                continue
            for a in rec.get("answers", []):
                out["known"].append({"source": f"answer in {item['run']}", "question": a["question"], "text": a["answer"]})
        return out

    def run_reply(self, number, step, wait_id, choice, text=None):
        """A human's decision, recorded in one call (from the cockpit's prefilled link): `step` and `wait_id` (`Machine.wait_id`) are those of the wait
        the human saw, refused `stale-reply` when the run has moved since, even back to the same step. A question: `choice` is an option's label of its card, `other` (with `text`) or,
        for an open question, `answer` (with `text`): it goes through `run answer`. A gate: `choice` is a `result` of its card (`ok`, `reject:<label>`;
        `text` is the remark, required where the card says so): it goes through `run advance`. Any other wait is decided in a session."""
        _cid, record = self._run_comment(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        awaiting = self.awaiting(record)
        if not awaiting:
            raise Refused({"ok": False, "reason": "not-waiting", "run": number, "state": record["state"]})
        if awaiting["step"] != step or self.wait_id(record) != str(wait_id):
            raise Refused({"ok": False, "reason": "stale-reply", "run": number, "step": step, "awaiting": awaiting,
                           "hint": "the run is not where the reply was written: show `run resume`'s `ask_human` and ask again"})
        text = (text or "").strip()
        if awaiting["kind"] == "question":
            card = record["question"].get("card") or {"kind": "open"}
            if card["kind"] == "open":
                expected = ["answer"]
            else:
                expected = [o["label"] for o in card["options"]] + ["other"]
            if choice not in expected:
                raise Refused({"ok": False, "reason": "bad-choice", "run": number, "expected": expected})
            if not text and choice in ("answer", "other"):
                raise Refused({"ok": False, "reason": "text-required", "run": number})
            answer = text if choice in ("answer", "other") else choice + (f" — {text}" if text else "")
            return self.run_answer(number, answer)
        if awaiting["kind"] == "gate":
            card = self.gate_card(record, self._wf(record["workflow"])["steps"])
            choices = {c["result"]: c for c in (card or {}).get("choices", [])}
            if choice not in choices:
                raise Refused({"ok": False, "reason": "bad-choice", "run": number, "expected": list(choices)})
            if choices[choice]["note"] and not text:
                raise Refused({"ok": False, "reason": "note-required", "run": number, "choice": choice})
            return self.run_advance(number, choice, note=text or None)
        raise Refused({"ok": False, "reason": "reply-unsupported", "run": number, "kind": awaiting["kind"],
                       "hint": "an escalation, an input or a discussion is decided in a session: `run resume`"})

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
        if git("ls-files", "--error-unmatch", "--", self.RUN_DIR).returncode == 0:  # the saved branch carries the run's record: it never belongs to the work
            git("rm", "-r", "-q", "--cached", "--", self.RUN_DIR, check=True)
            git("commit", "-q", "-m", "chore(pilot): untrack the run records", env=git_identity(), check=True)
        return {"ok": True, "run": number, "branch": branch, "commit": sha, "merged": how, "fetched": fetched}

    def run_resume(self, number, session_id=None, session_url=None, who=None):
        """Where a run stopped: its step, loop counters, assumptions and answers, and the parked branch to restore. The caller's
        session takes the run, refused (`session-race`) when another session wrote its own right after (whether the
        session on the run is still alive is the skills' and the cockpit's check, not the engine's).
        A run that waits for a human (an open question, a gate, an input, a discussion, an escalation) stays `waiting-human` and
        returns `ask_human`: the caller shows it to the present human, and `run answer` or `run advance` goes on from the answer.
        A run held by a coded wait condition stays `waiting` with its reason until it is met."""
        cid, record = self._run_comment(number, fresh=True)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        was = self.awaiting(record)
        fresh = self._new_session(session_id, session_url, who)
        steps = self._wf(record["workflow"])["steps"]
        index = self._step_index(record, steps)
        waiting = None
        needs = (record.get("wait") or {}).get("condition") == "child-ended"
        if was is None and needs and (held := self._condition_problems("child-ended", number, record)):
            waiting = self._hold(record, {"id": record["step"], "condition": "child-ended"}, held)  # the child has not ended well: stays parked
        elif was is None:
            record["state"] = "running"
            record.pop("awaiting", None)
            if needs:
                record["history"].append({"step": record["step"], "at": now_iso(), "result": "ok", "auto": "child-ended"})
                record.pop("waits_on", None)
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
            ask = {"kind": was["kind"], "step": was["step"], "wait_id": self.wait_id(record)}
            if was["kind"] == "question":
                ask["text"] = record["question"]["text"]
            elif (record["data"] or {}).get("escalated"):
                ask["failures"] = record["data"]["escalated"]
            shown["ask_human"] = ask
        if record.get("branch"):
            shown["restore"] = f"python3 .pilot/pilot.py run restore {number}"
            shown["branch"] = record["branch"]
        return {**shown, "event": self._run_event(number, record, "resume")}

    def proto_pack(self, run, html_path, out_dir, brief=None, height=None):
        """Check a prototype's mockup and write the cockpit documents for it: proto-<name>.json (the metadata, `protos/p<name>`) and
        protoHtml-<name>-<k>.json (the parts, `protoHtml/<name>-<k>`)."""
        _cid, record = self._run_comment(run)
        if record.get("workflow") != "proto":
            raise Refused({"ok": False, "reason": "not-a-proto-run", "run": run})
        name = run.split("/", 1)[1]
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
            raise Refused({"ok": False, "reason": "invalid-mockup", "run": run, "problems": problems})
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
        meta = {"kind": "proto", "n": name, "repo": getattr(self.gh, "repo", None), "title": str((record.get("data") or {}).get("title") or name),
                "brief": (brief or "").strip()[:600], "parts": len(parts), "bytes": size, "at": now_iso()}
        if height:
            meta["height"] = max(200, min(900, int(height)))
        docs = [(f"proto-{name}.json", meta)]
        docs += [(f"protoHtml-{name}-{k}.json", {"n": name, "k": k, "html": text}) for k, text in enumerate(parts)]
        for fname, doc in docs:
            path = os.path.join(out_dir, fname)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
            files.append(path)
        return {"ok": True, "run": run, "parts": len(parts), "bytes": size, "files": files}

    def pr_open(self, branch, title, body, base="main"):
        """Open the PR of `branch`; one already open for that branch (a rework replays the chain) is returned as it is, `existing: true`.
        The run records, force-added on the work branch, never belong to the PR: a commit on `branch` untracks them first."""
        self._untrack_records(branch)
        for pull in self.gh.open_pulls():
            if (pull.get("head") or {}).get("ref") == branch:
                return {"ok": True, "pr": pull["number"], "url": pull.get("html_url", ""), "head": (pull.get("head") or {}).get("sha", ""),
                        "existing": True}
        made = self.gh.create_pull(title, body, branch, base)
        return {"ok": True, "pr": made["number"], "url": made.get("html_url", ""), "head": (made.get("head") or {}).get("sha", "")}

    def _untrack_records(self, branch):
        """Commit on the local `branch` (pushed when it has an upstream remote) the removal of `.pilot/runs/` from its tree; nothing when it holds none."""
        tip = git_out("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        if not tip or not git_out("ls-tree", "-r", "--name-only", tip, "--", self.RUN_DIR):
            return
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            git("read-tree", tip, env=env, check=True)
            git("rm", "-r", "-q", "--cached", "--", self.RUN_DIR, env=env, check=True)
            tree = git_out("write-tree", env=env)
        commit = git_out("commit-tree", tree, "-p", tip, "-m", "chore(pilot): untrack the run records", env=git_identity(), check=True)
        if git("remote", "get-url", "origin").returncode == 0:  # pushed first: a failed push leaves the local branch as it was, and a retry pushes again
            pushed = git("push", "-q", "origin", f"{commit}:refs/heads/{branch}")
            if pushed.returncode:
                raise Refused({"ok": False, "reason": "push-failed", "branch": branch, "detail": pushed.stderr.strip()[-300:]})
        git("update-ref", f"refs/heads/{branch}", commit, check=True)
        if git_out("symbolic-ref", "-q", "--short", "HEAD") == branch:  # the checked-out branch: its index follows, the files stay
            git("rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", self.RUN_DIR)

    def pr_ci(self, number):
        """The CI's verdict on a PR now: `pending`, `green` or `red` (`pilot_checks.ci_verdict`)."""
        pull = self.gh.get_pull(number)
        return {"ok": True, "pr": number, **pilot_checks.ci_verdict(pull, self.gh.check_runs(pull["head"]["sha"]))}


class Bundle:
    """A bundle of markdown files in the v14 grammar (`wiki/` or `architecture/`): one entry per file, its id the frontmatter `id`. Read-only: a change of an entry
    goes through a workflow. Subclasses list their files (`_files`) and say what a type's lint is (`_problems`)."""

    ABSENT = "bundle-absent"
    SECTION_BLOCKS, SECTION_TEXT = 40, 400  # what a snapshot gets of an entry: at most so many blocks per section, so many characters per field

    def __init__(self, root):
        self.root = root

    def _files(self):
        """[(type, path)] of the entries, sorted."""
        return []

    def parse(self):
        """Every entry: {id, type, kind, path (under the root), abs, title, description, text, doc}."""
        if not os.path.isdir(self.root):
            raise Refused({"ok": False, "reason": self.ABSENT, "dir": self.root, "hint": "run /pilot-init"})
        entries = []
        for typ, path in self._files():
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            doc = pilot_checks.parse_spec(text)
            front = doc["front"]
            rel = os.path.relpath(path, self.root).replace(os.sep, "/")
            entries.append({"id": front.get("id") or os.path.basename(path)[:-3], "type": typ, "kind": front.get("kind") or "", "path": rel, "abs": path,
                            "title": front.get("title") or "", "description": front.get("description") or "", "text": text, "doc": doc})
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
        return {k: e[k] for k in ("id", "type", "title", "description", "path")} | ({"kind": e["kind"]} if e["kind"] else {})

    def index(self, type=None):
        """Every entry in one line: id, type, title, description, path."""
        rows = [self._view(e) for e in self.parse() if not type or e["type"] == type.upper()]
        return {"ok": True, "total": len(rows), "entries": rows}

    def show(self, ident, gh=None):
        e = self._find(ident)
        return {"ok": True, **self._view(e), "text": e["text"], **self._derived(e)}

    def _derived(self, e):
        return {}

    def search(self, query, limit=8):
        terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
        scored = []
        for e in self.parse():
            low = e["text"].lower()
            score = sum(low.count(t) + 3 * e["title"].lower().count(t) + 2 * e["description"].lower().count(t) for t in terms)
            if score:
                scored.append((score, e))
        scored.sort(key=lambda x: (-x[0], x[1]["id"]))
        return {"ok": True, "query": query, "results": [self._view(e) | {"score": sc} for sc, e in scored[:limit]]}

    def _problems(self, e, entries):
        return []

    def lint(self, gh=None):
        """The mechanical checks, no judgment: each entry against its format (the same functions as the workflows' checks), ids unique."""
        entries, problems, ids = self.parse(), [], {}
        for e in entries:
            problems += [dict(p, entry=e["path"]) for p in self._problems(e, entries)]
            if e["id"] in ids:
                problems.append({"code": "duplicate-entry-id", "entry": e["path"], "id": e["id"], "other": ids[e["id"]]})
            ids[e["id"]] = e["path"]
        return {"ok": not problems, "total": len(entries), "problems": pilot_checks.with_hints(problems)}

    def _debt(self, e):
        return []

    def debt(self):
        """What the entries hold that a run could no longer write (the rules on new content, applied to the whole entry): per code, and per entry with the worst first. Never a failure: it measures.
        Measured: a wiki capability, an architecture guideline or runbook; never the vision, the personas, the overview or the design system. A maintainer's tool, so no skill or link doc lists it."""
        rows, codes = [], {}
        for e in self.parse():
            found = self._debt(e)
            if found:
                by = {}
                for p in found:
                    by[p["code"]] = by.get(p["code"], 0) + 1
                    codes[p["code"]] = codes.get(p["code"], 0) + 1
                rows.append({"entry": e["path"], "count": len(found), "codes": by})
        rows.sort(key=lambda r: (-r["count"], r["entry"]))
        return {"ok": True, "total": len(rows), "entries": rows, "codes": dict(sorted(codes.items(), key=lambda kv: -kv[1]))}

    @classmethod
    def _sections(cls, e):
        """The entry's blocks as `{section: [{type, id, name, fields: {key: text}, children: [ids]}]}`, cut short: a snapshot carries them, never the whole file."""
        cut = lambda v: str(v)[:cls.SECTION_TEXT]
        out = {}
        for s in e["doc"]["sections"]:
            rows = [{"type": b["type"], "id": b["id"], "name": cut(b["name"]), "fields": {x["key"]: cut(x["value"]) for x in b["bullets"] if x["value"]},
                     "children": [c["id"] for c in b["children"]]} | ({"prose": cut(b["prose"].strip())} if b["prose"].strip() else {}) for b in s["blocks"][:cls.SECTION_BLOCKS]]
            if rows or s["prose"].strip():
                out[s["name"]] = rows
        return out

    def snapshot(self, gh=None):
        rows = [self._view(e) | self._row_extra(e) | {"sections": self._sections(e)} for e in self.parse()]
        return {"kind": self.__class__.__name__.lower(), "repo": getattr(gh, "repo", None), "at": now_iso(), "total": len(rows), "truncated": False,
                "entries": rows} | self._snapshot_extra()

    def _row_extra(self, e):
        return {}

    def _snapshot_extra(self):
        return {}


class Wiki(Bundle):
    """The wiki: `VISION.md`, `personas.md` and one file per capability (or flow); the verified record is read, never listed."""
    ABSENT = "wiki-absent"

    def __init__(self, root=None):
        super().__init__(root or WIKI_DIR)

    def _files(self):
        out = []
        for path in sorted(glob.glob(os.path.join(self.root, "*.md"))):
            name = os.path.basename(path)
            if name == pilot_checks.INDEX_NAME:
                continue
            out.append(({"VISION.md": "VISION", "personas.md": "PERSONAS"}.get(name, "CAPABILITY"), path))
        return out

    def _verified(self):
        try:
            with open(os.path.join(self.root, "verified.json"), encoding="utf-8") as handle:
                return json.load(handle).get("verified") or {}
        except (OSError, ValueError, AttributeError):
            return {}

    def _derived(self, e):
        if e["type"] == "CAPABILITY":
            blocks = pilot_checks.wiki_requirements(e["doc"])
            verified = self._verified()
            return {"requirements": [{"id": rid, "name": b["name"], "scenarios": [c["id"] for c in b["children"] if c["type"] == "Scenario"],
                                      "verified": f"{e['id']}#{rid}" in verified} for rid, b in blocks.items()]}
        if e["type"] == "PERSONAS":
            return {"personas": [{"id": pid, "name": b["name"]} for pid, b in pilot_checks.wiki_requirements(e["doc"], "Persona").items()]}
        return {}

    def _row_extra(self, e):
        return {"verified": sorted(k.split("#", 1)[1] for k in self._verified() if k.split("#", 1)[0] == e["id"])} if e["type"] == "CAPABILITY" else {}

    def _debt(self, e):
        return pilot_checks.capability_debt(e["doc"]) if e["type"] == "CAPABILITY" else []

    def _problems(self, e, entries):
        stem = os.path.basename(e["path"])[:-3]
        if e["type"] == "VISION":
            return pilot_checks.vision_problems(e["doc"])
        if e["type"] == "PERSONAS":
            return pilot_checks.persona_problems(e["doc"])
        personas = {pid for x in entries if x["type"] == "PERSONAS" for pid in pilot_checks.wiki_requirements(x["doc"], "Persona")}
        return pilot_checks.capability_problems(e["doc"], stem, personas, {os.path.basename(x["path"])[:-3] for x in entries if x["type"] == "CAPABILITY"})


class Architecture(Bundle):
    """The architecture: `OVERVIEW.md`, `design-system.md` and the guidelines and runbooks (`guidelines/`, and `apps/<app>/guidelines/` for one app)."""
    ABSENT = "architecture-absent"

    def __init__(self, root=None):
        super().__init__(root or ARCH_DIR)

    def _files(self):
        out = [("OVERVIEW", os.path.join(self.root, "OVERVIEW.md")), ("DESIGN", os.path.join(self.root, "design-system.md"))]
        out = [(t, p) for t, p in out if os.path.isfile(p)]
        paths = sorted(glob.glob(os.path.join(self.root, "guidelines", "*.md")) + glob.glob(os.path.join(self.root, "apps", "*", "guidelines", "*.md")))
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                kind = pilot_checks.front_dict(pilot_checks.split_front(handle.read())[0]).get("kind")
            out.append(("RUNBOOK" if kind == "runbook" else "GUIDELINE", path))
        return out

    def _apps(self):
        path = os.path.join(self.root, "OVERVIEW.md")
        if not os.path.isfile(path):
            return {}
        return {b["id"]: pilot_checks.bullet_value(b, "path") or "" for b in pilot_checks.spec_blocks(pilot_checks.read_spec(path), "Apps", "App")}

    def _row_extra(self, e):
        m = re.match(r"apps/([^/]+)/guidelines/", e["path"])
        return {"apps": [m.group(1)]} if m else {}

    def _snapshot_extra(self):
        return {"apps": self._apps()}

    def _derived(self, e):
        if e["type"] == "GUIDELINE":
            return {"rules": [{"id": b["id"], "by": pilot_checks.bullet_value(b, "by")} for b in pilot_checks.spec_blocks(e["doc"], "Rules", "Rule")]}
        return {}

    def _debt(self, e):
        return pilot_checks.fresh_entry_problems(e["doc"]) if e["type"] in ("GUIDELINE", "RUNBOOK") else []

    def _problems(self, e, entries):
        root = os.path.dirname(os.path.abspath(self.root))
        if e["type"] == "OVERVIEW":
            return pilot_checks.overview_problems(e["doc"], root)
        if e["type"] == "DESIGN":
            return pilot_checks.validate_markdown("design-entry", pilot_checks.parse_document(e["text"]), pilot_checks.Ctx())
        m = re.match(r"apps/([^/]+)/guidelines/", e["path"])
        apps = self._apps()
        out = pilot_checks.guideline_problems(e["doc"], os.path.basename(e["path"])[:-3], apps.get(m.group(1)) if m else None)
        return out + ([{"code": "app-not-declared", "app": m.group(1)}] if m and m.group(1) not in apps else [])


def trim_problems(problems, most=5, width=120):
    """The last problems an escalation shows the human: at most `most`, each cut to `width` characters."""
    return [p if len(p) <= width else p[:width - 1] + "…" for p in (str(x).strip() for x in (problems or [])) if p][:most]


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


def repo_or_none():
    try:
        return resolve_repo()
    except GhError:
        return None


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


def judge_check(wfs, jid, passes, docs=None):
    """A judge's answers are valid when both passes answer every question with yes or no and a quote, and agree. The failing
    questions are those answered the way their `fail_on` says. With `docs` (the texts the judge was given), a quote found in none of them is `quote-not-found`:
    the answer is invalid, as the task doc says."""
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
            elif docs is not None and " ".join(str(a["quote"]).split()) not in docs:
                problems.append({"code": "quote-not-found", "pass": n, "q": i, "quote": " ".join(str(a["quote"]).split())[:120]})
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
    machine = Machine(gh) if (gh or args.run) else None
    shown = machine.run_show(args.run) if machine and args.run else {}
    try:
        problems = fn(pilot_checks.Ctx(given, ".", shown.get("data") or {}, machine, shown))
    except KeyError as err:
        raise Refused({"ok": False, "reason": "missing-arg", "arg": str(err).strip("'\"")})
    except pilot_checks.BadArg as err:
        raise Refused({"ok": False, "reason": "bad-arg", "arg": err.arg, "detail": err.detail})
    failing = [p for p in problems if not p.get("info")]
    if machine and args.run:
        machine.run_outcome(args.run, args.id, not failing, [p["code"] for p in failing])
    return {"ok": not failing, "check": args.id, "problems": pilot_checks.with_hints(problems)}


def run_module(args):
    if args.action == "list":
        return {"ok": True, "modules": module_registry(read_modules()), "language": read_language()}
    if not args.name:
        raise Refused({"ok": False, "reason": "module-name-required", "expected": list(MODULES)})
    return set_module(args.name, args.action == "enable", with_requires=args.with_requires)


def build_parser():
    parser = argparse.ArgumentParser(prog="pilot.py", description=__doc__.split("\n")[0])
    parser.add_argument("--repo", help="owner/repo (default: git remote of the current directory)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *a, **k: _add(*a, parents=[common], **k)
    try:
        phases = sorted(w for w, wf in load_workflows().items() if (wf.get("contract") or {}).get("consumes"))
    except Refused:
        phases = []
    p = sub.add_parser("pool", help="the targets a workflow may take now (not claimed, eligible from the files)")
    p.add_argument("phase", choices=phases)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--of", metavar="ID", help="build only: the tickets to launch for a change (CHG-nnn), instead of the next one")
    p.add_argument("--gate", choices=pilot_checks.GATE_MODES, help="with --of: the run's gate mode, which decides whether the sessions are opened without asking (`spawn`)")
    p = sub.add_parser("resolve", help="what to do with a target: start, ask-resume, resume-orphaned or stop")
    p.add_argument("phase", choices=phases)
    p.add_argument("target")
    p.add_argument("--resume", action="store_true")
    p = sub.add_parser("proto-pack")
    p.add_argument("run", help="the prototype's run (proto/<name>)")
    p.add_argument("--html", required=True, help="the mockup, one self-contained HTML file")
    p.add_argument("--out", required=True, help="directory for the documents to write to the cockpit")
    p.add_argument("--brief")
    p.add_argument("--height", type=int)
    p = sub.add_parser("snapshot")
    p.add_argument("--out", help="write the document to this file and print only a summary")
    p = sub.add_parser("sync")
    p.add_argument("--out-dir", required=True, help="directory for the batches of database writes (`sync-<n>.json`, each `{ops}`) and the new `meta/sync` document (`sync-meta.json`)")
    p.add_argument("--have", help="the `meta/sync` document as last written (JSON file); absent: everything is new")
    p.add_argument("--seed", action="store_true", help="write the whole wiki and architecture as `data/<kind>-<n>.json` files for the page instead of database writes")
    p = sub.add_parser("doctor")
    p.add_argument("--verbose", action="store_true", help="list every check, not only failures")
    p.add_argument("--no-wiki", action="store_true", help="skip the wiki check (a wiki skill repairing a missing wiki/)")
    p = sub.add_parser("module")
    p.add_argument("action", choices=["list", "enable", "disable"])
    p.add_argument("name", nargs="?", choices=list(MODULES))
    p.add_argument("--with-requires", action="store_true", help="enable: turn the modules it needs on too")
    p = sub.add_parser("contract", help="a workflow's contract (consumes, claims, produces), or all of them and the check that they compose")
    p.add_argument("workflow", nargs="?")
    p = sub.add_parser("workflow", help="the workflows as data: list them, show one (or one step), check them")
    p.add_argument("action", choices=["list", "show", "check"])
    p.add_argument("id", nargs="?")
    p.add_argument("--step", help="show: one step, in the form a runner needs (id or number)")
    p.add_argument("--raw", action="store_true", help="show: the source (pattern, params, own steps) instead of the expanded workflow")
    p = sub.add_parser("run", help="a run of a workflow: its record is one file, saved on the branch pilot-run/<workflow>/<name>")
    rs = p.add_subparsers(dest="run_cmd", required=True)
    w = rs.add_parser("start", parents=[common])
    w.add_argument("workflow")
    w.add_argument("--target", help="what it works (ids, comma separated): claimed with the run's branch; none: the run is named by a random id")
    w.add_argument("--data", help="JSON object kept in the run (e.g. the executant; on build, {\"gate\": \"always|smart|never\"} replaces the gate mode for this run)")
    w.add_argument("--session-id", help="overrides the id the environment gives the session")
    w.add_argument("--session-url", help="overrides the URL the environment gives the session")
    w.add_argument("--who", help="the GitHub login recorded as the session's owner (the one typed in the cockpit), instead of the token's")
    w.add_argument("--parent", help="the run that waits for this one (`run needs`): recorded as `parent`; refused `needs-cycle` when this workflow is already in the chain above it")
    rs.add_parser("session", help="the session this process would record on a run (kind, id, url), read from the environment")
    rs.add_parser("list", parents=[common], help="the runs in progress")
    w = rs.add_parser("needs", parents=[common], help="park a run until a child run of another workflow ends well (the link of a workflow that needs another)")
    w.add_argument("run")
    w.add_argument("--workflow", required=True)
    w.add_argument("--intent", required=True, help="the child's prefilled intent")
    rs.add_parser("spawn-list", parents=[common], help="the runs waiting for a child, with the command that launches it")
    rs.add_parser("wake", parents=[common], help="the parked runs whose wait condition now holds on the default branch, with the session to wake")
    w = rs.add_parser("show", parents=[common])
    w.add_argument("run")
    w = rs.add_parser("note", parents=[common], help="record an assumption, or a value later steps need")
    w.add_argument("run")
    w.add_argument("--assumption", action="append", help="repeatable: every one is kept, in order")
    w.add_argument("--data", help="JSON object merged into the run's data (build's `report` step: {\"dossier\": TEXT}, checked, `bad-dossier`)")
    w = rs.add_parser("advance", parents=[common], help="the next step, decided by the workflow's data")
    w.add_argument("run")
    w.add_argument("--result", required=True, help="ok | skip | loop | fail | blocked | reject:<label>")
    w.add_argument("--note")
    w.add_argument("--override", help="with --result ok: a human's reason to advance past the recorded failing outcome of a check or judge (kept in the history)")
    w.add_argument("--question", help="with --result blocked: the QUESTION card from its QUESTION line on (pilot-link-agent-contract.md; only a step that carries `ask`); refused `bad-question` up to twice, then kept as an open question")
    w.add_argument("--problem", action="append", help="with --result fail: a `code: message` of the failing check, judge or validator (repeatable)")
    w = rs.add_parser("answer", parents=[common], help="the human's answer to the run's open question; the run continues")
    w.add_argument("run")
    w.add_argument("--text", required=True)
    w = rs.add_parser("relay", parents=[common], help="where a child run's open question goes first: its parent run, with what the change already knows (plan decisions, earlier answers)")
    w.add_argument("run")
    w = rs.add_parser("told", parents=[common], help="record that the parent's session received the `tell_parent` message of this ended run")
    w.add_argument("run")
    w = rs.add_parser("archivable", parents=[common], help="the session of an ended child run that its parent may archive (refused: why it must not)")
    w.add_argument("run")
    w = rs.add_parser("reply", parents=[common], help="a human's decision from the cockpit: answer the open question or decide the gate, if the run is still at --step")
    w.add_argument("run")
    w.add_argument("--step", required=True, help="the step the human saw the run waiting at (`stale-reply` when it moved)")
    w.add_argument("--wait-id", required=True, help="the `wait_id` of the wait the human saw (`stale-reply` when the run waits again at the same step)")
    w.add_argument("--choice", required=True, help="question: an option's label, `other` or `answer` (open); gate: `ok` or `reject:<label>`")
    w.add_argument("--text", help="the free answer (`other`, `answer`) or the remark (a gate's `reject`, an option's addition)")
    w = rs.add_parser("park", parents=[common], help="commit the run's working tree on pilot-run/<run> and push it")
    w.add_argument("run")
    w = rs.add_parser("restore", parents=[common], help="bring the saved branch back onto the current branch")
    w.add_argument("run")
    w = rs.add_parser("resume", parents=[common])
    w.add_argument("run")
    w.add_argument("--session-id", help="overrides the id the environment gives the session")
    w.add_argument("--session-url", help="overrides the URL the environment gives the session")
    w.add_argument("--who", help="the GitHub login recorded as the session's owner (the one typed in the cockpit), instead of the token's")
    w = rs.add_parser("prune", parents=[common], help="the branches a merged change left on origin (change, ticket, claim, run); --apply deletes them")
    w.add_argument("--apply", action="store_true")
    w.add_argument("--change", help="only this change")
    w = rs.add_parser("end", parents=[common])
    w.add_argument("run")
    w.add_argument("--result", help="e.g. accepted, rejected, ok, ko")
    w.add_argument("--record", help="a JSON file kept in the run's record (a Recette's record)")
    w.add_argument("--dashboard", choices=("pushed", "failed"), help="how the run's pushes before its end to the project's dashboard went (`pilot-link-dashboard.md`)")
    p = sub.add_parser("pr", help="open a PR, read its CI verdict, merge it once the CI is green")
    ps = p.add_subparsers(dest="pr_cmd", required=True)
    w = ps.add_parser("open", parents=[common])
    w.add_argument("--branch", required=True)
    w.add_argument("--title", required=True)
    w.add_argument("--body", default="")
    w.add_argument("--base", default="main")
    w.add_argument("--run", help="the run to note the PR number in (`data.pr`), which a `*.pr-ci` check then reads")
    w = ps.add_parser("ci", parents=[common])
    w.add_argument("number", type=int)
    w = ps.add_parser("merge", parents=[common])
    w.add_argument("number", type=int)
    w.add_argument("--method", choices=["squash", "rebase", "merge"], default="squash")
    w.add_argument("--run", help="the build run the PR belongs to: its files must stay within the `allowed_paths` of its plan's tickets (and the change's own files, and test files)")
    p = sub.add_parser("change", help="a change (changes/<ID>/): ids, the open ones, base fingerprints, the merge into the wiki, the tickets to launch, the verified record")
    cs = p.add_subparsers(dest="change_cmd", required=True)
    cs.add_parser("next-id", parents=[common], help="the next free CHG id, never one git ever had")
    cs.add_parser("list", parents=[common], help="the open changes (changes/ on disk): kind, status, targets, requirements touched")
    w = cs.add_parser("next-req", parents=[common], help="the next free requirement id of a capability, counting the open changes")
    w.add_argument("capability")
    w = cs.add_parser("stamp", parents=[common], help="write the `base` fingerprints of a change's MODIFIED / REMOVED blocks (the only writer of them)")
    w.add_argument("id")
    w = cs.add_parser("merge", parents=[common], help="apply a change's deltas to the wiki and delete changes/<ID>/ (refused when a base moved)")
    w.add_argument("id")
    w.add_argument("--dry-run", action="store_true")
    w = cs.add_parser("schedule", parents=[common], help="the tickets of a plan to launch, wait for or block, from git (done, claimed) and --failed")
    w.add_argument("id")
    w.add_argument("--failed", default="", help="csv of failed ticket ids (from the run records)")
    w = cs.add_parser("verified", parents=[common], help="record the requirements a recette verified, or list the unverified ones of a capability")
    w.add_argument("--record", default="", help="csv of capability#R<n> that passed")
    w.add_argument("--unverified", metavar="CAPABILITY")
    w.add_argument("--by")
    w.add_argument("--executor", choices=["ai", "human"])
    w.add_argument("--app-version")
    w.add_argument("--persona")
    w.add_argument("--run")
    p = sub.add_parser("config", help="read or write one key of .pilot/state.json (commands.test, appCommands.<app>.test, language, …)")
    p.add_argument("action", choices=["get", "set"])
    p.add_argument("key")
    p.add_argument("value", nargs="?")
    p = sub.add_parser("bootstrap", help="from a clone of PILOT: move a version 13 project to this one (files, state, blocks, wiki and architecture entries)")
    p.add_argument("--project", required=True, help="the project's root directory")
    p.add_argument("--dry-run", action="store_true", help="list what it would do, write nothing")
    p.add_argument("--force", action="store_true", help="overwrite or delete PILOT-owned files even when the project edited them or the history cannot tell")
    p = sub.add_parser("check", help="run one code check of a workflow step")
    p.add_argument("id")
    p.add_argument("--arg", action="append", default=[], metavar="KEY=VALUE", help="what the check reads (paths, JSON files, ids)")
    p.add_argument("--run", help="the run whose data the check may read, and whose current step records its outcome")
    p = sub.add_parser("judge", help="validate a judge's answers: every question answered twice, with a quote, passes agreeing")
    p.add_argument("id")
    p.add_argument("--input", required=True, help="the JSON file of the two passes")
    p.add_argument("--run", help="record the outcome on this run's current step")
    p.add_argument("--doc", action="append", default=[], help="a file holding a document the judge was given (repeatable): every quote must be found in them")
    p = sub.add_parser("wiki")
    p.add_argument("--dir", default=WIKI_DIR, help="the wiki directory (default: wiki)")
    ws = p.add_subparsers(dest="bundle_cmd", required=True)
    w = ws.add_parser("index", help="every entry in one line: id, type, title, description, path")
    w.add_argument("--type", choices=["vision", "personas", "capability"])
    w = ws.add_parser("show", help="one entry's text, with a capability's requirements (and which are verified) or the personas' ids")
    w.add_argument("id")
    w = ws.add_parser("search", help="the entries that best match some words")
    w.add_argument("query")
    w.add_argument("--limit", type=int, default=8)
    ws.add_parser("lint", help="mechanical checks, no judgment")
    ws.add_parser("debt", help="what the entries hold that a run could no longer write: per rule and per entry, worst first")
    w = ws.add_parser("snapshot", help="every entry as the dashboard's wiki document")
    w.add_argument("--out", help="write the document to this file and print only a summary")
    w.add_argument("--data-dir", help="write the parts as DIR/data/wiki-N.json, the files the cockpit page loads from beside itself")
    p = sub.add_parser("arch")
    p.add_argument("--dir", default=ARCH_DIR, help="the architecture directory (default: architecture)")
    ws = p.add_subparsers(dest="bundle_cmd", required=True)
    w = ws.add_parser("index", help="every entry in one line: id, type, title, description, path")
    w.add_argument("--type", choices=["overview", "guideline", "runbook", "design"])
    w = ws.add_parser("show", help="one entry's text, with a guideline's rules")
    w.add_argument("id")
    w = ws.add_parser("search", help="the entries that best match some words")
    w.add_argument("query")
    w.add_argument("--limit", type=int, default=8)
    ws.add_parser("lint", help="mechanical checks, no judgment")
    ws.add_parser("debt", help="what the entries hold that a run could no longer write: per rule and per entry, worst first")
    w = ws.add_parser("snapshot", help="every entry as the dashboard's architecture document")
    w.add_argument("--out", help="write the document to this file and print only a summary")
    w.add_argument("--data-dir", help="write the parts as DIR/data/architecture-N.json, the files the cockpit page loads from beside itself")
    return parser


def judge_run_outcome(args, gh, out):
    codes = [p["code"] for p in out["problems"]] + [f"judge-q{f['q']}" for f in out["failing"]]
    Machine(gh).run_outcome(args.run, args.id, out["passed"], codes)


def run_bundle(args, gh):
    bundle = Wiki(args.dir) if args.cmd == "wiki" else Architecture(args.dir)
    cmd = args.bundle_cmd
    if cmd == "index":
        return bundle.index(args.type)
    if cmd == "show":
        return bundle.show(args.id, gh)
    if cmd == "search":
        return bundle.search(args.query, args.limit)
    if cmd == "lint":
        return bundle.lint(gh)
    if cmd == "debt":
        return bundle.debt()
    if cmd == "snapshot":
        doc = bundle.snapshot(gh)
        if (args.data_dir or args.out) and not doc.get("repo"):
            raise Refused({"ok": False, "reason": "no-repo", "hint": "the cockpit page ignores a snapshot without its repository: give --repo or run in a clone with a GitHub remote"})
        if args.data_dir and args.out:
            raise Refused({"ok": False, "reason": "out-and-data-dir", "hint": "give --out or --data-dir, not both"})
        if args.data_dir:
            return write_snapshot_files(doc, args.data_dir)
        if not args.out:
            return doc
        return write_snapshot(doc, args.out)
    raise Refused({"ok": False, "reason": "unknown-command", "command": cmd})


def dashboard_push(out, cmd, reported):
    """What the session owes the dashboard after a run command: the `event` it returns is a document of the cockpit's database (`pilot-link-dashboard.md`), and a snapshot
    when the run waits for a human or ends. Added only when the project has a `dashboardUrl` and does not turn the module off; `run end` also says when the session
    never reported how the earlier pushes went (`--dashboard`: an acknowledgement, nothing is stored; the end's own push is the session's last)."""
    state = read_state()
    url = state.get("dashboardUrl")
    if not url or (state.get("modules") or {}).get("dashboard") is False or not isinstance(out, dict) or not out.get("event"):
        return out
    event = out["event"]
    snapshot = event["state"] in ("waiting-human", "waiting") or event["action"] == "end"
    out["dashboard"] = {"url": url, "push": ["event", "snapshot"] if snapshot else ["event"]}
    if cmd == "end" and reported is None:
        out["dashboard_unreported"] = True
        out["hint"] = (out.get("hint", "") + " " if out.get("hint") else "") + "`--dashboard pushed|failed` was not passed: push this end event and snapshot, and say in the final report whether the cockpit is up to date"
    return out


def run_runs(args, gh):
    out = _run_runs(args, gh)
    return dashboard_push(out, args.run_cmd, getattr(args, "dashboard", None))  # any run command that returns an `event`


def _run_runs(args, gh):
    machine = Machine(gh)
    cmd = args.run_cmd
    if cmd == "session":  # what the adapter records as `session` for this process: the id a `--resume` compares with the run's
        return {"ok": True, "session": session_info()}
    if cmd == "list":
        return machine.run_list()
    if cmd == "wake":
        return machine.run_wake()
    if cmd == "start":
        return machine.run_start(args.workflow, args.target, json.loads(args.data) if args.data else None, args.session_id, args.session_url, args.who, args.parent)
    if cmd == "needs":
        return machine.run_needs(args.run, args.workflow, args.intent)
    if cmd == "spawn-list":
        return machine.run_spawn_list()
    if cmd == "show":
        return machine.run_show(args.run)
    if cmd == "note":
        return machine.run_note(args.run, args.assumption, json.loads(args.data) if args.data else None)
    if cmd == "advance":
        return machine.run_advance(args.run, args.result, args.note, args.question, args.problem, args.override)
    if cmd == "answer":
        return machine.run_answer(args.run, args.text)
    if cmd == "relay":
        return machine.run_relay(args.run)
    if cmd == "told":
        return machine.run_told(args.run)
    if cmd == "prune":
        return machine.prune(apply=args.apply, only=args.change)
    if cmd == "archivable":
        return machine.run_archivable(args.run)
    if cmd == "reply":
        return machine.run_reply(args.run, args.step, args.wait_id, args.choice, args.text)
    if cmd == "park":
        return machine.run_park(args.run)
    if cmd == "restore":
        return machine.run_restore(args.run)
    if cmd == "resume":
        return machine.run_resume(args.run, args.session_id, args.session_url, args.who)
    record = None
    if args.record:
        record = read_json_arg(args.record, "record")
    return machine.run_end(args.run, args.result, record)


def needs_github(args):
    if args.cmd == "check":
        return args.id in pilot_checks.NEEDS_GH
    return args.cmd == "pr"


def read_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def run_change(args):
    """`pilot.py change …`: the file and git mechanics of a v14 change, in `pilot_checks`."""
    root = "."
    if args.change_cmd == "next-id":
        return {"ok": True, "next": pilot_checks.change_next_id(root)}
    if args.change_cmd == "list":
        return {"ok": True, "changes": pilot_checks.open_changes(root)}
    if args.change_cmd == "next-req":
        return {"ok": True, "capability": args.capability, "next": pilot_checks.next_requirement_id(root, args.capability)}
    if args.change_cmd == "stamp":
        return {"ok": True, "id": args.id, "written": pilot_checks.change_stamp(root, args.id)}
    if args.change_cmd == "merge":
        return pilot_checks.change_merge(root, args.id, args.dry_run)
    if args.change_cmd == "schedule":
        plan = os.path.join(root, "changes", args.id, "plan.md")
        if not os.path.isfile(plan):
            raise Refused({"ok": False, "reason": "plan-not-found", "id": args.id})
        tickets = pilot_checks.plan_tickets(pilot_checks.read_spec(plan))
        done, claimed = pilot_checks.git_ticket_states(root, args.id, tickets)
        return {"ok": True, "id": args.id, "gate": pilot_checks.gate_mode(read_state()), "critical": pilot_checks.critical_tickets(tickets, pilot_checks.critical_paths_of(read_state())),
                **pilot_checks.ticket_schedule(tickets, done, split_csv(args.failed), claimed)}
    if args.unverified:
        return {"ok": True, "capability": args.unverified, "unverified": pilot_checks.unverified_requirements(root, args.unverified)}
    missing = [k for k in ("by", "executor", "app_version", "run") if not getattr(args, k)]
    if not args.record or missing:
        raise Refused({"ok": False, "reason": "missing-argument", "need": ["--record"] + [f"--{m.replace('_', '-')}" for m in missing]})
    return pilot_checks.verified_update(root, split_csv(args.record), {"by": args.by, "executor": args.executor, "app_version": args.app_version, "persona": args.persona, "run": args.run})


def run(args, gh):
    if args.cmd == "config":
        if args.action == "get":
            return {"ok": True, "key": args.key, "value": config_value(args.key)}
        if args.value is None:
            raise Refused({"ok": False, "reason": "value-required"})
        return config_set(args.key, args.value)
    if args.cmd == "module":
        return run_module(args)
    if args.cmd == "change":
        return run_change(args)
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
    if args.cmd == "workflow":
        return run_workflow(args)
    if args.cmd == "judge":
        docs = None
        if args.doc:
            try:
                docs = " ".join(" ".join(open(path, encoding="utf-8").read().split()) for path in args.doc)
            except OSError as err:
                raise Refused({"ok": False, "reason": "doc-unreadable", "error": str(err)[:200]})
        out = judge_check(load_workflows(), args.id, read_json_arg(args.input, "input"), docs)
        if args.run:
            judge_run_outcome(args, gh, out)
        return out
    if args.cmd == "check":
        return run_check(args, gh)
    if args.cmd == "run":
        return run_runs(args, gh)
    if args.cmd in ("wiki", "arch"):
        return run_bundle(args, gh)
    machine = Machine(gh)
    if args.cmd == "pool" and args.gate and not args.of:
        raise Refused({"ok": False, "reason": "gate-is-for-of"})
    if args.cmd == "pool" and args.of:
        if args.phase != "build":
            raise Refused({"ok": False, "reason": "of-is-for-build"})
        return machine.build_scope(args.of, args.gate)
    if args.cmd == "pool":
        return {"phase": args.phase, **machine.pool(args.phase, args.limit)}
    if args.cmd == "resolve":
        return machine.resolve(args.phase, args.target, args.resume)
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
        return machine.pr_ci(args.number) if args.pr_cmd == "ci" else machine.pr_merge(args.number, args.method, args.run)
    if args.cmd == "proto-pack":
        return machine.proto_pack(args.run, args.html, args.out, args.brief, args.height)
    if args.cmd == "snapshot":
        doc = machine.snapshot()
        if not args.out:
            return doc
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        return {"ok": True, "file": args.out, "total": doc["total"], "truncated": doc["truncated"]}
    if args.cmd == "sync":
        have = None
        if args.have:
            try:
                with open(args.have, encoding="utf-8") as handle:
                    have = json.load(handle)
                if not isinstance(have, dict):
                    raise ValueError("not an object")
            except (OSError, ValueError) as err:
                raise Refused({"ok": False, "reason": "bad-have", "detail": str(err)[:200], "hint": "pass the meta/sync document as a JSON file, or leave --have out for a full sync"})
        if not (gh and gh.repo):
            raise Refused({"ok": False, "reason": "no-repo", "hint": "pass --repo OWNER/NAME or run in a clone with a GitHub remote"})
        return sync_plan(gh.repo, have, args.out_dir, args.seed)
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
        repo = (args.repo or resolve_repo()) if needs_github(args) else (args.repo or repo_or_none()) if args.cmd in ("doctor", "snapshot", "sync") or (args.cmd in ("wiki", "arch") and args.bundle_cmd == "snapshot") else None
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

