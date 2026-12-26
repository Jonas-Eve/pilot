"""`pilot.py bootstrap --project DIR`: bring a version 13 project to this version, from a clone of PILOT.

Not copied into projects: it runs from the clone, so it needs nothing the project's frozen `/pilot-update` has. It plans first, then applies
(`--dry-run` stops after the plan): the PILOT-owned files, the obsolete ones, `.pilot/state.json`, the `PILOT:*` blocks of CLAUDE.md and
README.md; then the content (`pilot_migrate.py`: the version 13 wiki and architecture entries become capabilities, changes with their plans and guidelines),
checked by `build.plan-check`, `wiki lint`, `arch lint` and `doctor`. A file is overwritten or deleted only when it is byte-identical
to a version PILOT once shipped (the clone's git history says so); one the project edited is kept and reported. Idempotent. No GitHub call.
A project older than 13 is refused (`older-than-13`): it goes through the last 13.x first.
"""
import hashlib
import json
import glob
import os
import pathlib
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pilot_lib import checks as pilot_checks  # noqa: E402
import pilot_migrate  # noqa: E402

BLOCKS = ("INTRO", "MAINTENANCE", "ARCHITECTURE", "COMMANDS")
OWNED_BLOCKS = ("INTRO", "MAINTENANCE")  # PILOT's alone: always replaced; the other two may hold the project's own text
OBSOLETE_FILES = (".github/workflows/pilot-status-on-merge.yml", ".pilot/pilot_checks.py", ".github/workflows/pilot-cockpit.yml")  # the merge is the workflow's now (`pr merge`, `reconcile`); the cockpit reads the database only
SUCCESSORS = {"pilot-discovery": "/pilot-need", "pilot-spec": "/pilot-build", "pilot-plan": "/pilot-tech (the design), then /pilot-build", "pilot-dev": "/pilot-build", "pilot-review": "/pilot-build (its review steps)",
              "pilot-qa": "/pilot-accept", "pilot-auto": "nothing: each workflow is driven on its own", "pilot-design": "/pilot-proto --edit",
              "pilot-flow": "/pilot-need", "pilot-functional-frame": "/pilot-need", "pilot-user-flow": "/pilot-need", "pilot-persona": "/pilot-need",
              "pilot-technical-frame": "/pilot-tech", "pilot-design-system": "/pilot-proto --edit", "pilot-ticket": "/pilot-build (it runs the tickets)", "pilot-wiki-init": "nothing for now",
              "pilot-express": "/pilot-need, /pilot-tech, then /pilot-build", "pilot-report": "/pilot-need (a request) or a fix change from /pilot-accept",
              "pilot-wiki": "the reading rules in CLAUDE.md (wiki index, search, show)", "pilot-architecture": "the reading rules in CLAUDE.md (arch index, search, show)"}


class Refusal(Exception):
    def __init__(self, payload):
        super().__init__(payload.get("reason"))
        self.payload = payload


def blob_id(path):
    with open(path, "rb") as handle:
        data = handle.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def same(a, b):
    with open(a, "rb") as x, open(b, "rb") as y:
        return x.read() == y.read()


def history_blobs(src):
    """Every file version PILOT ever committed (git blob ids), or None when the clone has no usable history."""
    def git(*args):
        return subprocess.run(["git", "-C", src, *args], capture_output=True, text=True)
    if git("rev-parse", "--git-dir").returncode != 0 or git("rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        return None
    log = git("log", "--all", "--no-renames", "--no-abbrev", "--raw", "--format=", "--diff-filter=AM")
    if log.returncode != 0:
        return None
    return {line.split()[3] for line in log.stdout.splitlines() if line.startswith(":")}


def wanted_files(src):
    """project-relative path -> its source in the clone: everything PILOT-owned."""
    out = {}
    skills = os.path.join(src, ".claude", "skills")
    for name in sorted(os.listdir(skills)):
        for base, dirs, files in os.walk(os.path.join(skills, name)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                full = os.path.join(base, f)
                out[".claude/skills/" + os.path.relpath(full, skills).replace(os.sep, "/")] = full
    agents = os.path.join(src, ".claude", "agents")
    for f in sorted(os.listdir(agents)):
        if f.startswith("pilot-") and f.endswith(".md"):
            out[f".claude/agents/{f}"] = os.path.join(agents, f)
    out[".pilot/pilot.py"] = os.path.join(src, "scripts", "pilot.py")
    lib = os.path.join(src, "scripts", "pilot_lib")
    for base, dirs, files in os.walk(lib):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(files):
            if f.endswith(".py"):
                out[".pilot/pilot_lib/" + os.path.relpath(os.path.join(base, f), lib).replace(os.sep, "/")] = os.path.join(base, f)
    out[".pilot/formats.json"] = os.path.join(src, "assets", "formats.json")
    for kind, ext, target in (("workflows", ".json", ".pilot/workflows/"), ("docs", ".md", ".pilot/")):
        folder = os.path.join(src, "assets", kind)
        for f in sorted(os.listdir(folder)):
            if f.endswith(ext) and (kind == "workflows" or f.startswith("pilot-")):
                out[target + f] = os.path.join(folder, f)
    return out


def present_owned(project):
    """The project's files that look PILOT-owned (by place and name), whether or not the clone still has them."""
    found = set(OBSOLETE_FILES)
    for base, dirs, files in os.walk(os.path.join(project, ".claude", "skills")):
        if base == os.path.join(project, ".claude", "skills"):
            dirs[:] = [d for d in dirs if d.startswith("pilot-")]
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        found |= {os.path.relpath(os.path.join(base, f), project).replace(os.sep, "/") for f in files}
    for base, dirs, files in os.walk(os.path.join(project, ".pilot", "pilot_lib")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        found |= {os.path.relpath(os.path.join(base, f), project).replace(os.sep, "/") for f in files if f.endswith(".py")}
    for folder, ok in ((".claude/agents", lambda f: f.startswith("pilot-") and f.endswith(".md")), (".pilot/workflows", lambda f: f.endswith(".json")),
                       (".pilot", lambda f: f.startswith("pilot-") and f.endswith(".md"))):
        path = os.path.join(project, folder)
        if os.path.isdir(path):
            found |= {f"{folder}/{f}" for f in os.listdir(path) if ok(f) and os.path.isfile(os.path.join(path, f))}
    return {f for f in found if os.path.isfile(os.path.join(project, f))}


def plan_files(src, project, force):
    wanted = wanted_files(src)
    plan = {"add": [], "update": [], "delete": [], "keep": [], "unchanged": 0}
    known = []  # computed once, only when a file differs

    def unmodified(path):
        if force:
            return True
        if not known:
            known.append(history_blobs(src))
        if known[0] is None:
            raise Refusal({"ok": False, "reason": "history-unavailable",
                           "hint": "the clone of PILOT has no full git history, so a project's edit cannot be told from an old version: "
                                   "`git fetch --unshallow` in the clone, or --force to overwrite and delete every PILOT-owned file regardless"})
        return blob_id(path) in known[0]

    for rel, origin in wanted.items():
        path = os.path.join(project, rel)
        if not os.path.isfile(path):
            plan["add"].append(rel)
        elif same(origin, path):
            plan["unchanged"] += 1
        elif unmodified(path):
            plan["update"].append(rel)
        else:
            plan["keep"].append({"path": rel, "why": "edited by the project: compare with the clone's file, or --force"})
    for rel in sorted(present_owned(project) - set(wanted)):
        path = os.path.join(project, rel)
        if unmodified(path):
            with open(path, encoding="utf-8", errors="replace") as handle:
                plan["delete"].append({"path": rel, "lines": len(handle.read().splitlines())})
        else:
            plan["keep"].append({"path": rel, "why": "no longer in PILOT but edited by the project: delete it by hand, or --force"})
    return wanted, plan


def apply_files(project, wanted, plan):
    for rel in plan["add"] + plan["update"]:
        path = os.path.join(project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copyfile(wanted[rel], path)
        if rel.endswith(".py"):
            os.chmod(path, 0o755)
    for item in plan["delete"]:
        path = os.path.join(project, item["path"])
        os.remove(path)
        folder = os.path.dirname(path)
        while folder != project and os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
            folder = os.path.dirname(folder)
    ignore = os.path.join(project, ".gitignore")
    text = pathlib.Path(ignore).read_text(encoding="utf-8") if os.path.isfile(ignore) else ""
    for line in (".pilot/**/__pycache__/", ".pilot/runs/"):  # `**`: pilot_lib has its own __pycache__ folders; the runs' records are committed on their own branches only
        if line not in text.split():
            text += ("" if not text or text.endswith("\n") else "\n") + line + "\n"
    with open(ignore, "w", encoding="utf-8") as handle:
        handle.write(text)


def move_design(project, apply):
    """The design system of an earlier version 14 (or 13) project leaves `architecture/` for `design/`: (moved, todo)."""
    old, new = "architecture/design-system.md", "design/design-system.md"
    source, target = os.path.join(project, old), os.path.join(project, new)
    if not os.path.isfile(source):
        return [], []
    if os.path.isfile(target):
        return [], [f"{old} and {new} both exist: keep {new}, merge into it what it lacks, delete {old}"]
    if apply:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.replace(source, target)
    # the project's own files that still name the old path (PILOT's copies are replaced by the update)
    found = subprocess.run(["git", "-C", project, "grep", "-l", "-F", old, "--", ".", ":!.pilot", ":!.claude"], capture_output=True, text=True).stdout.splitlines()
    return [f"{old} -> {new}"], [f"these files name {old}, now {new}: {', '.join(found)}"] if found else []


def plan_state(src, project, state_keys):
    path = os.path.join(project, ".pilot", "state.json")
    try:
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = None
    if not isinstance(state, dict) or state.get("pilotInitialized") is not True:
        raise Refusal({"ok": False, "reason": "not-initialized", "hint": "no initialized PILOT in this project: run /pilot-init", "project": project})
    with open(os.path.join(src, "VERSION"), encoding="utf-8") as handle:
        version = handle.read().strip()
    new = {k: v for k, v in state.items() if k in state_keys}
    if not isinstance(new.get("modules"), dict):  # absent or of an unexpected type: derived below
        new.pop("modules", None)
    removed = {k: v for k, v in state.items() if k not in state_keys}
    derived = False
    if "modules" not in new:  # predates the modules
        has_dashboard = bool(state.get("dashboardUrl"))
        new["modules"] = {"wiki": False, "architecture": bool(state.get("archInitialized")), "dashboard": has_dashboard, "design": has_dashboard, "proto": has_dashboard}
        derived = True
    if isinstance(new.get("gate"), dict):  # version 13: `gate.build`; version 14: one mode, `features` being `always`
        old = new["gate"].get("build")
        new["gate"] = "always" if old in (None, "features") else old
        new.setdefault("critical_paths", [])
    new["pilotVersion"] = version
    return path, state, new, {"from": None if state.get("pilotVersion") is None else str(state.get("pilotVersion")), "to": version, "removed_keys": removed, "modules_derived": derived,
                              "changed": new != state}


def legacy_blocks(src):
    try:
        with open(os.path.join(src, "assets", "templates", "pilot-legacy-blocks.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def squash(text):
    return " ".join(text.split())


def plan_blocks(src, project, apply):
    """The `PILOT:*` blocks of CLAUDE.md and README.md. INTRO and MAINTENANCE are PILOT's: replaced. ARCHITECTURE and COMMANDS only while they
    hold a copy PILOT once shipped (a placeholder or an old pointer); anything else is the project's own text and is kept."""
    legacy = legacy_blocks(src)
    report = []
    for fname, audience in (("CLAUDE.md", "claude"), ("README.md", "readme")):
        path = os.path.join(project, fname)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        for name in BLOCKS:
            template = os.path.join(src, "assets", "templates", f"pilot-{name.lower()}-{audience}.md.tmpl")
            if not os.path.isfile(template):
                continue
            with open(template, encoding="utf-8") as handle:
                snippet = handle.read().strip()
            pattern = re.compile(rf"(<!-- PILOT:{name}:START -->\n)(.*?)(\n?<!-- PILOT:{name}:END -->)", re.S)
            found = pattern.search(text)
            if not found:
                report.append({"file": fname, "block": name, "action": "no-marker", "why": "the file predates the markers: add them by hand to get the block"})
                continue
            current = found.group(2).strip()
            if current == snippet:
                report.append({"file": fname, "block": name, "action": "unchanged"})
            elif name in OWNED_BLOCKS or squash(current) in legacy.get(name, {}).get(audience, []) or not current:
                text = text[:found.start(2)] + snippet + text[found.end(2):]
                report.append({"file": fname, "block": name, "action": "replaced"})
            else:
                report.append({"file": fname, "block": name, "action": "kept", "why": "the project's own text, not a copy PILOT shipped: "
                               "compare it with the clone's assets/templates by hand"})
        if apply:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
    return report


def call(src, project, repo, *args):
    """This clone's pilot.py, run in the project: its one JSON object, or {"ran": False, "error": ...}."""
    cmd = [sys.executable, os.path.join(src, "scripts", "pilot.py"), *(["--repo", repo] if repo else []), *args]
    try:
        out = subprocess.run(cmd, cwd=project, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as err:
        return {"ran": False, "error": str(err)[:200]}
    try:
        data = json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ran": False, "error": (out.stderr or out.stdout)[-200:]}
    if not isinstance(data, dict) or ("error" in data and "ok" not in data) or data.get("ok") is False and "reason" in data:
        return {"ran": False, "error": str(data.get("error") or data.get("reason"))[:200], "detail": data}
    return {"ran": True, **data}


def runs_in_progress(project):
    """The unfinished runs of a version 14 project, read from their branches: a new workflow set may not resume them."""
    out = []
    for name in pilot_migrate.git_refs(project, "refs/remotes/origin/pilot-run", "refs/heads/pilot-run"):
        workflow, _, run = name.partition("/")[2].partition("/")
        for ref in (f"origin/{name}", name):
            shown = subprocess.run(["git", "show", f"{ref}:.pilot/runs/{workflow}__{run.replace('/', '__')}.json"], cwd=project, capture_output=True, text=True)
            if shown.returncode:
                continue
            if json.loads(shown.stdout).get("state") != "done":
                out.append(f"{workflow}/{run}")
            break
    return out


def bootstrap(project, dry_run=False, force=False, repo=None, state_keys=()):
    src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    project = os.path.abspath(project)
    if not all(os.path.isdir(os.path.join(src, p)) for p in (".claude/skills", "assets/workflows")) or not os.path.isfile(os.path.join(src, "VERSION")):
        raise Refusal({"ok": False, "reason": "run-from-clone", "hint": "bootstrap runs from a full clone of PILOT (scripts/pilot.py), not from a project's .pilot/"})
    if not os.path.isdir(project):
        raise Refusal({"ok": False, "reason": "no-project", "project": project})
    if os.path.realpath(project) == os.path.realpath(src):
        raise Refusal({"ok": False, "reason": "project-is-the-clone", "hint": "give the project's root, not the clone"})
    state_path, old_state, new_state, state_report = plan_state(src, project, state_keys)
    before = re.match(r"\d+", str(state_report["from"] or ""))
    if before and int(before.group()) < 13:
        raise Refusal({"ok": False, "reason": "older-than-13", "from": state_report["from"], "hint": "a project older than 13 goes through the last 13.x of PILOT first (`git checkout` its last tag, run its `pilot.py bootstrap`), then this version"})
    wanted, files = plan_files(src, project, force)  # may refuse: nothing is written before this point
    apply = not dry_run
    if apply:
        apply_files(project, wanted, files)
        if state_report["changed"]:
            with open(state_path, "w", encoding="utf-8") as handle:
                json.dump(new_state, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
    blocks = plan_blocks(src, project, apply)
    content = pilot_migrate.plan(project)
    if apply:
        pilot_migrate.apply(project, content)
    moved, design_todo = move_design(project, apply)
    steps = {"content": {"written": sorted(content["write"]), "deleted": sorted(content["delete"]), "changes": content["changes"], "moved": moved}}
    if apply:
        problems = {}
        for item in content["changes"]:
            if os.path.isfile(os.path.join(project, "changes", item["id"], "plan.md")):
                res = call(src, project, None, "check", "build.plan-check", "--arg", f"change={item['id']}")
                found = [p.get("code") for p in res.get("problems", []) if not p.get("info")]
                if found:
                    problems[item["id"]] = sorted(set(found))
        steps["content"]["plan_check"] = problems
        for kind, folder in (("wiki", "wiki"), ("arch", "architecture")):
            if os.path.isdir(os.path.join(project, folder)):
                lint = call(src, project, None, kind, "lint")
                steps[f"{kind}_lint"] = {"ran": lint["ran"], "ok": lint.get("ok"), "problems": [{k: p.get(k) for k in ("code", "entry")} for p in lint.get("problems", [])][:20]}
        report = call(src, project, None, "doctor")
        steps["doctor"] = {k: report.get(k) for k in ("ran", "error", "ok")} | {"failed": [c["name"] for c in report.get("failed", [])],
                                                                                "notes": report.get("notes", [])}  # each note: name and detail (the action)
    running = runs_in_progress(project)
    removed_skills = sorted({p.split("/")[2] for p in [d["path"] for d in files["delete"]] + [k["path"] for k in files["keep"]] if p.startswith(".claude/skills/")})
    replaced = {s: SUCCESSORS[s] for s in removed_skills if s in SUCCESSORS}
    todo = list(design_todo)
    if running:
        todo.append("runs in progress may not resume on the new workflows: finish or abandon them before updating (" + ", ".join(running) + ")")
    for item in files["keep"]:
        todo.append(f"{item['path']}: {item['why']}")
    todo += [f"{b['file']} PILOT:{b['block']}: {b['why']}" for b in blocks if b["action"] == "kept"]
    todo += [f"{f}: no PILOT:* markers (blocks {', '.join(b['block'] for b in blocks if b['file'] == f and b['action'] == 'no-marker')}): "
             "it predates them; PILOT leaves it alone unless you add the markers (assets/templates/CLAUDE.md.tmpl, README.md.tmpl)"
             for f in sorted({b["file"] for b in blocks if b["action"] == "no-marker"})]
    if content["changes"]:
        todo.append(f"{len(content['changes'])} change(s) migrated from the pending features and RFCs ({', '.join(c['id'] + ' <- ' + c['from'] for c in content['changes'])}): run `/pilot-build <CHG-nnn>` on each, `/pilot-tech <CHG-nnn>` first when it has no plan; "
                    "a plan converted from an RFC keeps its decisions and tickets (merged ones are `done: legacy`), `plan.check` is the first thing the build runs")
    if content["write"]:
        todo.append("the mechanical statements of the converted requirements (one `R1` per feature: \"The system SHALL satisfy this feature: ...\") are to polish with `/pilot-need --rework`; a verified feature carries over as verified (legacy)")
    if content["runs"]:
        todo.append("version 13 runs of workflows that no longer exist cannot resume; delete their branches once you are done with them: " + ", ".join(f"`git push origin --delete {r}`" for r in content["runs"]) + " (their targets are migrated above)")
    if content["claims"]:
        todo.append("version 13 claim branches (`pilot-claim/*`) mean nothing now: " + ", ".join(f"`git push origin --delete {c}`" for c in content["claims"]))
    todo.append("open version 13 PRs of `need`, `technical-frame`, `design-system` or a recette are in the old format: close them and relaunch the version 14 command; the label and issue left over from version 12 can be deleted (`gh label delete <name>`)")
    if steps.get("content", {}).get("plan_check"):
        todo.append("`plan.check` fails on the converted plans (" + "; ".join(f"{k}: {', '.join(v)}" for k, v in steps["content"]["plan_check"].items()) + "): `/pilot-build <CHG-nnn>` re-runs it and the tech lead fixes the plan before the gate")
    findings = {k: len(steps[k + "_lint"]["problems"]) for k in ("wiki", "arch") if k + "_lint" in steps and steps[k + "_lint"].get("problems")}
    if findings:
        todo.append("lint findings on the converted entries (" + ", ".join(f"{k}: {n}" for k, n in findings.items()) + "): `python3 .pilot/pilot.py wiki lint` and `arch lint` list them (ambiguous words, empty fields); the text is the project's own, so they are fixed by hand or through the workflows")
    return {"ok": True, "dry_run": dry_run, "source": src, "project": project, "version": {"from": state_report["from"], "to": state_report["to"]},
            "files": files, "state": {k: v for k, v in state_report.items() if k not in ("from", "to")}, "blocks": blocks, "steps": steps,
            "replaced_by": replaced, "runs_in_progress": running, "todo": todo}
