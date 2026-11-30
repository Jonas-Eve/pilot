"""`pilot.py bootstrap --project DIR`: bring a project on any older PILOT to this version, from a clone of PILOT.

Not copied into projects: it runs from the clone, so it needs nothing the project's frozen `/pilot-update` has. It plans first, then applies
(`--dry-run` stops after the plan): the PILOT-owned files, the obsolete ones, `.pilot/state.json`, the `PILOT:*` blocks of CLAUDE.md and
README.md; then the steps that call GitHub or the bundles, through this clone's `pilot.py` run in the project (labels, ticket migration,
reconcile, wiki and architecture indexes). A file is overwritten or deleted only when it is byte-identical to a version PILOT once shipped
(the clone's git history says so); one the project edited is kept and reported. Idempotent.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

BLOCKS = ("INTRO", "MAINTENANCE", "ARCHITECTURE", "COMMANDS")
OWNED_BLOCKS = ("INTRO", "MAINTENANCE")  # PILOT's alone: always replaced; the other two may hold the project's own text
OBSOLETE_FILES = (".github/workflows/pilot-status-on-merge.yml",)  # the merge is the workflow's now (`pr merge`, `reconcile`)
SUCCESSORS = {"pilot-discovery": "/pilot-need", "pilot-spec": "/pilot-plan", "pilot-dev": "/pilot-build", "pilot-review": "/pilot-build (its review steps)",
              "pilot-qa": "/pilot-accept", "pilot-auto": "nothing: each workflow is driven on its own", "pilot-design": "/pilot-design-system",
              "pilot-flow": "/pilot-user-flow, /pilot-persona"}
LOST_FLAGS = {"pilot-wiki --bootstrap": "/pilot-functional-frame", "pilot-architecture --bootstrap|--scaffold|--verify": "/pilot-technical-frame"}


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
    for f in ("pilot.py", "pilot_checks.py"):
        out[f".pilot/{f}"] = os.path.join(src, "scripts", f)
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
    text = open(ignore, encoding="utf-8").read() if os.path.isfile(ignore) else ""
    if ".pilot/__pycache__/" not in text.split():
        with open(ignore, "w", encoding="utf-8") as handle:
            handle.write(text + ("" if not text or text.endswith("\n") else "\n") + ".pilot/__pycache__/\n")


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
    wanted, files = plan_files(src, project, force)  # may refuse: nothing is written before this point
    apply = not dry_run
    if apply:
        apply_files(project, wanted, files)
        if state_report["changed"]:
            with open(state_path, "w", encoding="utf-8") as handle:
                json.dump(new_state, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
    blocks = plan_blocks(src, project, apply)
    modules = new_state.get("modules", {})
    repo = repo or (new_state.get("repo") if isinstance(new_state.get("repo"), str) else None)
    steps = {}
    steps["labels_sync"] = call(src, project, repo, "labels", "sync", *(["--dry-run"] if dry_run else []))
    steps["labels_migrate"] = call(src, project, repo, "labels", "migrate", *([] if dry_run else ["--apply"]))
    if apply and steps["labels_migrate"]["ran"]:
        steps["reconcile"] = call(src, project, repo, "reconcile")
    wiki, arch = modules.get("wiki") and os.path.isdir(os.path.join(project, "wiki")), modules.get("architecture") and os.path.isdir(os.path.join(project, "architecture"))
    if apply:
        if wiki:
            steps["wiki_migrate"] = call(src, project, repo, "wiki", "migrate")
            steps["wiki_reindex"] = call(src, project, repo, "wiki", "reindex")
        if arch:
            steps["arch_reindex"] = call(src, project, repo, "arch", "reindex")
    rework = []
    for kind, on in (("wiki", wiki), ("arch", arch)):
        if on:
            lint = call(src, project, repo, kind, "lint")
            steps[f"{kind}_lint"] = {k: lint.get(k) for k in ("ran", "error") if k in lint}
            rework += [{"kind": kind, "entry": f["entry"], "path": f.get("path"), "missing": f.get("missing")} for f in lint.get("findings", [])
                       if f.get("code") in ("legacy-format", "no-frontmatter")]
    if apply:
        report = call(src, project, repo, "doctor")
        steps["doctor"] = {k: report.get(k) for k in ("ran", "error", "ok")} | {"failed": [c["name"] for c in report.get("failed", [])],
                                                                                "notes": report.get("notes", [])}  # each note: name and detail (the action)
    old_major = int(re.match(r"\d+", str(state_report["from"] or "")).group()) if re.match(r"\d+", str(state_report["from"] or "")) else 0
    removed_skills = sorted({p.split("/")[2] for p in [d["path"] for d in files["delete"]] + [k["path"] for k in files["keep"]] if p.startswith(".claude/skills/")})
    replaced = {s: SUCCESSORS[s] for s in removed_skills if s in SUCCESSORS}
    if 0 < old_major < 6:
        replaced |= LOST_FLAGS
    todo = []
    for item in files["keep"]:
        todo.append(f"{item['path']}: {item['why']}")
    todo += [f"{b['file']} PILOT:{b['block']}: {b['why']}" for b in blocks if b["action"] == "kept"]
    todo += [f"{f}: no PILOT:* markers (blocks {', '.join(b['block'] for b in blocks if b['file'] == f and b['action'] == 'no-marker')}): "
             "it predates them; PILOT leaves it alone unless you add the markers (assets/templates/CLAUDE.md.tmpl, README.md.tmpl)"
             for f in sorted({b["file"] for b in blocks if b["action"] == "no-marker"})]
    for key, step in steps.items():
        if key.startswith(("labels", "reconcile")) and not step["ran"]:
            todo.append(f"{key}: not run ({step['error']}): once `gh` can reach the repo, run `python3 .pilot/pilot.py labels sync`, `labels migrate --apply`, `reconcile`")
            break
    migrate = steps["labels_migrate"]
    if migrate.get("legacy"):
        todo.append(f"{len(migrate['legacy'])} tickets are `legacy` (or will be): handled by hand, each with its reasons")
    if rework:
        todo.append(f"{len(rework)} wiki/architecture entries in a pre-v6 format: `--edit <id>` of the skill that owns each (/pilot-functional-frame, /pilot-technical-frame, /pilot-persona, /pilot-user-flow)")
    if old_major and old_major < 6 and (old_state.get("dashboardUrl") or modules.get("design")):
        todo.append("design system: v5 kept it in the dashboard's database; `/pilot-update` exports it to design/*.md, else `/pilot-design-system`")
    return {"ok": True, "dry_run": dry_run, "source": src, "project": project, "version": {"from": state_report["from"], "to": state_report["to"]},
            "files": files, "state": {k: v for k, v in state_report.items() if k not in ("from", "to")}, "blocks": blocks, "steps": steps,
            "rework": rework, "replaced_by": replaced, "todo": todo}
