"""The v14 cycle: gates by mode."""
import atexit
import glob
import json
import os
import shutil
import subprocess
import tempfile
from .core import problem
from .plan import requirements_fingerprint
from .context import BadArg
from .grammar import read_spec
from .delta import delta_operations
from .changemech import GATE_MODES, _git, gate_mode


# -- v14 cycle: gates by mode, and the checks of need, build and ticket ------------------------------------------
SMART_DEFAULTS = {"requirements": 3}


def read_state(root="."):
    try:
        with open(os.path.join(root, ".pilot", "state.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def smart_limit(state, key):
    value = (state.get("smart") or {}).get(key)
    return value if isinstance(value, int) and value > 0 else SMART_DEFAULTS[key]


def gate_verdict(ctx, name, smart_reasons, always=True):
    """[] when the gate `name` opens, else a `gate-not-required` problem saying why. The mode is the run's `gate` (set at start) else the project's `gate`: `always` opens the gate by its base rule (`always`:
    whether that rule holds), `smart` when `smart_reasons()` is not empty, `never` never."""
    state = read_state(ctx.root)
    mode = (ctx.run or {}).get("gate") if (ctx.run or {}).get("gate") in GATE_MODES else gate_mode(state)
    if mode == "never":
        return [problem("gate-not-required", gate=name, reason="the gate mode is never")]
    if mode == "always":
        if not always:
            return [problem("gate-not-required", gate=name, reason="no rule of the mode always opens this gate")]
        ctx.gate_opened = {"gate": name, "mode": mode, "reasons": smart_reasons()}
        return []
    why = smart_reasons()
    if not why:
        return [problem("gate-not-required", gate=name, reason="the gate mode is smart and nothing asks for a human", reasons=[])]
    ctx.gate_opened = {"gate": name, "mode": mode, "reasons": why}  # the gate opens: its card says why (`gate_reason_texts`)
    return []


GATE_REASONS = {
    "escalated": "a check or the validator ran out of loops",
    "assumption": "the run recorded an assumption a human should confirm",
    "rework": "a judge or the validator sent the work back, or a judge left something open",
    "challenge": "the audit asked a question about the request",
    "skip-specs": "the change was judged technical (no delta of the wiki): nothing else shows the human that call",
    "modified-or-removed": "the change modifies or removes an existing requirement",
    "many-requirements": "the change touches more requirements than the `smart.requirements` limit",
    "change-amended": "the design amends the change's requirements: compare them with what was asked",
    "judgment": "a scenario is verified `BY judgment`: only a human can check it",
    "rule-by-rule": "the entry has a rule to implement in code",
    "failed-case": "a case of the recette failed",
    "sensitive": "the ticket is marked `gate: human` or touches a critical path",
    "existing-element-changed": "an existing design-system element changes",
    "uncovered": "a design-system need is not covered by an existing element",
}


def gate_reason_texts(mode, reasons):
    """The sentences a gate card shows for why a human decides: one per reason code, or the mode itself when only the mode opened it."""
    texts = [GATE_REASONS.get(r, r) for r in reasons]
    return texts or ([f"the project's gate mode is {mode}"] if mode else [])


def record_reasons(ctx):
    """The signals of a run record and of its ticket runs that open a smart gate: an escalation, an assumption, a rework by a judge or the validator, a challenge."""
    rec, why = ctx.record or {}, []
    under = ctx.machine.runs_under(f"{rec['workflow']}/{rec['target'][0]}") if ctx.machine and rec.get("target") else []
    records = [rec] + [r for r in under if r.get("workflow") == "ticket"]
    if (ctx.run or {}).get("escalated") or any((r.get("data") or {}).get("escalated") or any(h.get("escalated") for h in r.get("history") or []) for r in records):
        why.append("escalated")
    if any(r.get("assumptions") for r in records):
        why.append("assumption")
    if any((r.get("loops") or {}).get(step) for r in records for step in ("judge", "judge-2", "validate")) or any((r.get("data") or {}).get("judge_notes") for r in records):
        why.append("rework")
    if any(h.get("step") == "challenge" and h.get("result") != "skip" for h in rec.get("history") or []):
        why.append("challenge")
    return why


def designed_plan(root, cid):
    """The text of the change's plan as the default branch holds it (`tech`'s decisions): the branch checked out may carry a run's parked edits.
    Else `HEAD`'s; None when neither has it."""
    for ref in ("origin/main", "origin/master", "main", "master", "HEAD"):
        shown = subprocess.run(["git", "show", f"{ref}:changes/{cid}/plan.md"], cwd=root, capture_output=True, text=True)
        if shown.returncode == 0:
            return shown.stdout
    return None


def change_folder(root, cid, history=False):
    """The folder of a change, or None: `changes/<cid>/` of the working tree, else (the merged delta removed it from the branch) a copy of it exported from
    the commit before the one that deleted it, so the checks that run after `build.merge-delta` (the final gate, the PR's scope) still read the plan."""
    folder = os.path.join(root, "changes", cid)
    if os.path.isdir(folder) or not history:
        return folder if os.path.isdir(folder) else None
    gone = _git(root, "log", "-1", "--diff-filter=D", "--format=%H", "--", f"changes/{cid}/").strip()
    if not gone:
        return None
    tmp = tempfile.mkdtemp(prefix="pilot-change-")
    atexit.register(shutil.rmtree, tmp, True)
    packed = subprocess.run(["git", "archive", f"{gone}^", f"changes/{cid}"], cwd=root, capture_output=True)
    if packed.returncode or subprocess.run(["tar", "-x", "-C", tmp], input=packed.stdout, capture_output=True).returncode:
        return None
    return os.path.join(tmp, "changes", cid)


def change_docs(ctx, cid=None, history=False):
    """(cid, plan, change, deltas) of `--arg change=<ID>` (`history`: `change_folder`): plan and change are parsed docs or None, deltas {capability: parsed}."""
    cid = cid or ctx.need("change")
    folder = change_folder(ctx.root, cid, history)
    if not folder:
        raise BadArg("change", f"no change folder changes/{cid}")
    one = lambda name: read_spec(os.path.join(folder, name)) if os.path.isfile(os.path.join(folder, name)) else None  # noqa: E731
    deltas = {os.path.basename(p)[:-3]: read_spec(p) for p in sorted(glob.glob(os.path.join(folder, "specs", "*.md")))}
    return cid, one("plan.md"), one("change.md"), deltas


def delta_summary(deltas):
    """(added, modified, removed) counts of requirement blocks over the capability deltas (personas left out)."""
    counts = {"ADDED": 0, "MODIFIED": 0, "REMOVED": 0}
    for cap, d in deltas.items():
        if cap != "personas":
            for op, blocks in delta_operations(d).items():
                counts[op] += len(blocks)
    return counts["ADDED"], counts["MODIFIED"], counts["REMOVED"]


def plan_ready_problems(root, cid):
    """What `build` needs from `tech`: a plan (`plan-missing`) written for the change's current requirements (`plan-stale`; a plan with no recorded fingerprint is accepted)."""
    folder = os.path.join(root, "changes", cid)
    path = os.path.join(folder, "plan.md")
    if not os.path.isfile(path):
        return [problem("plan-missing", change=cid, hint=f"run /pilot-tech {cid}")]
    recorded = read_spec(path)["front"].get("requirements")
    if recorded and recorded != requirements_fingerprint(folder):
        return [problem("plan-stale", change=cid, hint=f"the requirements moved since the design: run /pilot-tech {cid}")]
    return []


def change_claim_problems(root, cid):
    """The eligibility of a change for `build`: its folder, its `change.md` (always), its status `approved`, a `depends_on` change still open (`depends-on-open`, which the run waits for)."""
    folder = os.path.join(root, "changes", cid)
    if not os.path.isdir(folder):
        return [problem("change-not-found", id=cid)]
    path = os.path.join(folder, "change.md")
    if not os.path.isfile(path):
        return [problem("change-without-change-md", id=cid)]
    front = read_spec(path)["front"]
    out = [problem("not-approved", status=front.get("status"))] if front.get("status") != "approved" else []
    dep = front.get("depends_on")
    if dep and os.path.isdir(os.path.join(root, "changes", dep)):
        out.append(problem("depends-on-open", change=dep))
    return out
