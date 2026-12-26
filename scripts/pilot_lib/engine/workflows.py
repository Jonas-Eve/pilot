"""The workflows: assets/workflows/*.json (`.pilot/workflows/` in a project), expanded and checked."""
import copy
import json
import os
import re
from pilot_lib import checks as pilot_checks
from ..paths import HERE
from .constants import EXTERNAL, OPEN_IF, PERSONAS, SINKS, STATUSES, STEP_KINDS
from .shell import Refused


# ---- the workflows: assets/workflows/*.json (`.pilot/workflows/` in a project), expanded and checked here ----
def workflow_dir():
    here = HERE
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
            if step.get("on_fail") and step["on_fail"].get("then") not in ("gate", "wait", "next"):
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
            "resumable": set(c.get("resumable") or ()), "optional_target": bool(c.get("optional_target"))}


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
