"""`pilot.py bootstrap --project DIR`: bring a project on any older PILOT to this version, from a clone of PILOT.

Not copied into projects: it runs from the clone, so it needs nothing the project's frozen `/pilot-update` has. It plans first, then applies
(`--dry-run` stops after the plan): the PILOT-owned files, the obsolete ones, `.pilot/state.json`, the `PILOT:*` blocks of CLAUDE.md and
README.md; then the wiki (version 12 entries that map cleanly are converted, the others moved to `wiki/legacy/`) and the architecture
(version 12 ADRs become RFCs, guidelines ADRs, the rest moves to `architecture/legacy/`), checked by their own lint. A file is overwritten or deleted only when it is byte-identical
to a version PILOT once shipped (the clone's git history says so); one the project edited is kept and reported. Idempotent. No GitHub call:
version 13 has no issue and no label; the open tickets of version 12 are the human's to close.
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
import pilot_checks  # noqa: E402

BLOCKS = ("INTRO", "MAINTENANCE", "ARCHITECTURE", "COMMANDS")
OWNED_BLOCKS = ("INTRO", "MAINTENANCE")  # PILOT's alone: always replaced; the other two may hold the project's own text
COCKPIT_WORKFLOW = ".github/workflows/pilot-cockpit.yml"  # keeps the branch `pilot-cockpit` current: the snapshot the page reads
OBSOLETE_FILES = (".github/workflows/pilot-status-on-merge.yml",)  # the merge is the workflow's now (`pr merge`, `reconcile`)
SUCCESSORS = {"pilot-discovery": "/pilot-need", "pilot-spec": "/pilot-plan", "pilot-dev": "/pilot-build", "pilot-review": "/pilot-build (its review steps)",
              "pilot-qa": "/pilot-accept", "pilot-auto": "nothing: each workflow is driven on its own", "pilot-design": "/pilot-design-system",
              "pilot-flow": "/pilot-need", "pilot-functional-frame": "/pilot-need", "pilot-user-flow": "/pilot-need", "pilot-persona": "/pilot-need",
              "pilot-express": "/pilot-need then /pilot-plan then /pilot-build", "pilot-report": "/pilot-need (a request) or a BUG ticket from /pilot-accept"}
LOST_FLAGS = {"pilot-wiki --bootstrap": "/pilot-need", "pilot-architecture --bootstrap|--scaffold|--verify": "/pilot-technical-frame"}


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
    out[COCKPIT_WORKFLOW] = os.path.join(src, "assets", "github", "pilot-cockpit.yml")
    for kind, ext, target in (("workflows", ".json", ".pilot/workflows/"), ("docs", ".md", ".pilot/")):
        folder = os.path.join(src, "assets", kind)
        for f in sorted(os.listdir(folder)):
            if f.endswith(ext) and (kind == "workflows" or f.startswith("pilot-")):
                out[target + f] = os.path.join(folder, f)
    return out


def present_owned(project):
    """The project's files that look PILOT-owned (by place and name), whether or not the clone still has them."""
    found = set(OBSOLETE_FILES) | {COCKPIT_WORKFLOW}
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
    text = pathlib.Path(ignore).read_text(encoding="utf-8") if os.path.isfile(ignore) else ""
    for line in (".pilot/__pycache__/", ".pilot/runs/"):  # the runs' records are committed on their own branches only
        if line not in text.split():
            text += ("" if not text or text.endswith("\n") else "\n") + line + "\n"
    with open(ignore, "w", encoding="utf-8") as handle:
        handle.write(text)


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


LEGACY = "legacy"  # the folder of `wiki/` and `architecture/` that holds what version 12 had and 13 does not read: git keeps the history
FEAT_STATUS = {"proposed": "specified", "specified": "specified", "provisional": "specified", "implemented": "verified"}
UF_STATUS = {"proposed": "specified", "specified": "specified", "implemented": "verified"}


def _slug(text):
    plain = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()).strip("-")
    cut = plain[:40]
    if len(plain) > 40 and plain[40] != "-" and "-" in cut:
        cut = cut.rsplit("-", 1)[0]  # no word cut in half
    return cut.strip("-") or "entry"


def _cell(text):
    return " ".join(str(text).replace("|", "/").split())


def _row(ident, **fields):
    return f"- {ident} | " + " | ".join(f"{k}: {_cell(v)}" for k, v in fields.items() if v not in (None, ""))


def _scalar(doc, key):
    return (pilot_checks.front_value(doc["front"], key) or "").strip().strip('"').strip("'")


def _content_files(project, folder, recognized):
    """The `.md` files under `<project>/<folder>` that version 13 does not read (not in `legacy/`, not named like one of its entries): [(relative path, parsed doc)]."""
    root = os.path.join(project, folder)
    found = []
    for path in sorted(glob.glob(os.path.join(root, "**", "*.md"), recursive=True)):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        if rel.split("/")[0] == LEGACY or rel == "VISION.md" or recognized(rel):
            continue
        with open(path, encoding="utf-8") as handle:
            found.append((rel, pilot_checks.parse_document(handle.read())))
    return found


def description_of(doc):
    return _scalar(doc, "description")


def _with_desc(front, description):
    """`front` with a `description` line after its `title` line."""
    return re.sub(r"(?m)^(title: .*)$", lambda m: m.group(1) + f'\ndescription: "{description}"', front, count=1)


def _desc(doc, *fallbacks):
    """The one-line `description` of a converted entry: the version 12 one, else the first fallback that has text (cut at a sentence or 160 characters)."""
    for text in (description_of(doc), *fallbacks):
        text = " ".join(str(text or "").replace('"', "'").split())
        if text:
            cut = re.match(r"(.{1,160}?[.!?])(?:\s|$)", text)
            return cut.group(1) if cut else text[:160].rsplit(" ", 1)[0] if len(text) > 160 else text
    return ""


def _table_line(line):
    """A markdown table row as `a / b / c`, its separator row as nothing; any other line unchanged."""
    if not line.startswith("|"):
        return line
    cells = [c.strip() for c in line.strip("|").split("|")]
    return "" if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) else " / ".join(c for c in cells if c)


def _section(doc, *names):
    """The prose of the first `##` heading that starts with one of `names` (`Decision (#162)` is a `Decision`), else empty."""
    for heading, text in doc["prose"].items():
        if heading.lower().startswith(tuple(n.lower() for n in names)):
            return text
    return ""


def _paragraphs(doc):
    """The prose of a version 12 entry as paragraphs: blank-line separated, each bullet its own item (a line that follows it belongs to it), headings and table separators left out."""
    out = []
    for block in re.split(r"\n\s*\n", doc.get("body", "")):
        items = []
        for raw in block.splitlines():
            line = _table_line(raw.strip())
            if not line or raw.startswith("#"):
                continue
            if line.startswith(("- ", "* ")):
                items.append(line[2:].strip())
            elif items:
                items[-1] += " " + line
            else:
                items.append(line)
        out += items
    return out


def _sentences(doc):
    """The prose of a version 12 entry as sentences."""
    return [x.strip() for p in _paragraphs(doc) for x in re.split(r"(?<=[.!?])\s+(?=[A-Z`*])", p) if x.strip()]


def _prose_flow(doc):
    """(goal, entry, [(step, result)], [persona stems]) of a version 12 flow written as `Goal: … Personas: … Starts: … 1. step -> result. 2. …`."""
    text = " ".join(_paragraphs(doc))
    steps = [(a.strip(), b.strip().rstrip(".")) for a, b in re.findall(r"\d+\.\s+(.+?)\s*->\s*(.+?)(?=\s\d+\.\s|$)", text)]
    one = lambda key: (re.search(rf"{key}:\s*(.+?)\.(?=\s|$)", text) or [None, ""])[1].strip()
    return one("Goal"), one("Starts"), steps, [x.strip() for x in re.split(r"[,;]", one("Personas")) if x.strip()]


def _items(text):
    """The numbered or bulleted items of a text, else its paragraphs."""
    found = [re.sub(r"\*\*", "", m.group(1)).strip() for m in re.finditer(r"^\s*(?:\d+[.)]|[-*])\s+(.+)$", text, re.M)]
    return found or _paragraphs({"body": text})


def convert_wiki(project):
    """The plan for `wiki/`: the version 12 entries that map to a version 13 one are written (`convert`), every other file is moved (`move`).
    Behavior (or an entry without a type) and frame entry -> FEAT (Need or Source -> Goal, Outside -> Out of scope, Criteria kept without `source`), UserFlow -> UF (Frame from its first and last steps),
    Persona -> PERSONA (Usage -> Profile). A feature points to the flow whose steps cite it; ids continue after the project's own."""
    def v13(rel):
        return pilot_checks.wiki_kind(rel) and rel.split("/")[0] in ("feat", "uf", "persona")
    files = _content_files(project, "wiki", v13)
    taken = {kind: [int(m.group(1)) for i in pilot_checks.wiki_docs(project) for m in [re.fullmatch(kind + r"-(\d+)", i)] if m] for kind in ("FEAT", "UF", "PERSONA")}
    ids, kinds = {}, {"Persona": "PERSONA", "UserFlow": "UF", "Behavior": "FEAT"}

    def kind_of(doc):
        """A version 12 entry without a `type` is a Behavior; a frame entry (shared rules: `Statements`) becomes a feature too; the vision and the vocabulary are not entries."""
        t = _scalar(doc, "type") or ("Behavior" if "Criteria" in doc["sections"] or "Need" in doc["sections"] else "")
        return kinds.get(t) or ("FEAT" if t != "Vision" and "Statements" in doc["sections"] else None)
    for rel, doc in files:  # a stable id per file, in path order
        kind = kind_of(doc)
        if kind:
            taken[kind].append(max(taken[kind], default=0) + 1)
            ids[rel] = f"{kind}-{taken[kind][-1]:03d}"
    stem = lambda rel: os.path.splitext(os.path.basename(rel))[0]
    by_stem = {stem(rel): ident for rel, ident in ids.items()}
    flow_of = {}
    for rel, doc in files:
        if ids.get(rel, "").startswith("UF-"):
            for row in doc["sections"].get("Steps", []):
                flow_of.setdefault(row["fields"].get("source", "").split("#")[0], ids[rel])
    plan = []
    vision = None if os.path.exists(os.path.join(project, "wiki", "VISION.md")) else next((rel for rel, doc in files if _scalar(doc, "type") == "Vision"), None)
    for rel, doc in files:
        ident = ids.get(rel)
        if rel == vision:  # the version 12 vision: its description is the `value`; the problem and the non-goals are for `/pilot-need` to write
            text = _scalar(doc, "description") or next((x.strip() for x in _paragraphs(doc)), "") or _scalar(doc, "title")
            plan.append({"action": "convert", "from": f"wiki/{rel}", "to": "wiki/VISION.md", "id": "VISION", "archive": f"wiki/{LEGACY}/{rel}",
                         "text": f"---\nid: VISION\ntitle: \"Vision\"\ndescription: \"{_desc(doc, text)}\"\n---\n\n## Intent\n{_row('value', text=text)}\n"})
            continue
        if not ident:
            plan.append({"action": "move", "from": f"wiki/{rel}", "to": f"wiki/{LEGACY}/{rel}"})
            continue
        title = _scalar(doc, "title") or stem(rel)
        old_status = _scalar(doc, "pilot.status")
        sec = doc["sections"]
        if ident.startswith("PERSONA-"):
            texts = [r["fields"].get("text", "") for r in sec.get("Usage", []) if r["fields"].get("text")] or _sentences(doc) or [title]
            roles = ["role", "constraints", "frictions"]
            rows = [_row(roles[i], text=t) for i, t in enumerate(texts[:2])] + ([_row("frictions", text="; ".join(x.rstrip(".") for x in texts[2:]))] if texts[2:] else [])
            body = "## Profile\n" + "\n".join(rows) + "\n"
            front, fb = f"id: {ident}\ntitle: \"{title}\"\nstatus: active", texts[0]
        elif ident.startswith("UF-"):
            steps = [(r["fields"].get("step"), r["fields"].get("result")) for r in sec.get("Steps", [])]
            stems = [x.strip() for x in re.split(r",", (pilot_checks.front_value(doc["front"], "pilot.personas") or "").strip("[]")) if x.strip()]
            goal, entry = "", ""
            if not steps:  # a flow written as prose
                goal, entry, steps, stems = _prose_flow(doc)
            personas = [by_stem[x] for x in stems if x in by_stem]
            frame = [_row("entry", text=entry or (steps[0][0] if steps else title)), _row("success", text=goal or (steps[-1][1] if steps else title))]
            steps = steps or [(title, description_of(doc) or title)]
            body = "## Frame\n" + "\n".join(frame) + "\n\n## Steps\n" + "\n".join(_row(f"P{i}", step=a, result=b) for i, (a, b) in enumerate(steps, 1)) + "\n"
            fb = goal or (steps[-1][1] if steps else title)
            front = f"id: {ident}\ntitle: \"{title}\"\nstatus: {UF_STATUS.get(old_status, 'specified')}" + (f"\npersonas: [{', '.join(personas)}]" if personas else "")
        else:
            frame = "Statements" in sec and "Criteria" not in sec  # a frame entry: each statement becomes a criterion
            goals = [r["fields"].get("text", "") for r in sec.get("Source" if frame else "Need", []) if r["fields"].get("text")] or [description_of(doc) or title]
            crit = ([_row(f"AC{i}", when="the rule applies", then=r["fields"].get("says"), by="test" if r["fields"].get("by") == "rule" else "judgment") for i, r in enumerate(sec["Statements"], 1)]
                    if frame else [_row(f"AC{i}", when=r["fields"].get("when"), then=r["fields"].get("then"), by=r["fields"].get("by") or "test") for i, r in enumerate(sec.get("Criteria", []), 1)])
            if not crit:  # a feature written as prose: each sentence is a criterion to confirm
                crit = [_row(f"AC{i}", when="the feature is used", then=t, by="judgment") for i, t in enumerate(_sentences(doc) or [description_of(doc) or title], 1)]
            body = "## Goal\n" + "\n".join(_row(f"G{i}", text=t) for i, t in enumerate(goals, 1)) + "\n"
            out = [r["fields"].get("text", "") for r in sec.get("Outside", []) if r["fields"].get("text")]
            if out:
                body += "\n## Out of scope\n" + "\n".join(_row(f"N{i}", text=t) for i, t in enumerate(out, 1)) + "\n"
            body += "\n## Criteria\n" + "\n".join(crit) + "\n"
            fb = goals[0]
            front = f"id: {ident}\ntitle: \"{title}\"\nstatus: {FEAT_STATUS.get(old_status, 'specified')}\nuserflow: {flow_of.get(stem(rel), 'null')}"
        folder = {"PERSONA": "persona", "UF": "uf", "FEAT": "feat"}[ident.split("-")[0]]
        plan.append({"action": "convert", "from": f"wiki/{rel}", "to": f"wiki/{folder}/{ident}-{_slug(title)}.md", "id": ident, "text": f"---\n{_with_desc(front, _desc(doc, fb))}\n---\n\n{body}",
                     "archive": f"wiki/{LEGACY}/{rel}"})
    return plan


def _list(value):
    return [x.strip() for x in (value or "").strip().strip("[]").split(",") if x.strip()]


def convert_architecture(project, wiki_plan=()):
    """The plan for `architecture/`. A version 12 local ADR (`adr/NNNN-*.md`) that covers or cites (`wiki/<domain>/<id>.md`, or the id in backticks) converted wiki entries becomes an RFC
    (Decisions -> Decision, the entries -> `targets`); one that names none becomes an ADR. A guideline (`guidelines/`, `apps/<app>/guidelines/`) becomes an ADR
    (its statements, or else the paragraphs of its text, -> Rules; `pilot.scope` -> `applies_to`). The overview becomes `OVERVIEW.md` when its `## <app>` sections
    carry `Purpose:` and `Stack:`. The runbooks become `RUNBOOK`s (their numbered or bulleted items -> `Steps`, `-> result` -> `expect`, a `Rollback` section -> `Rollback`; a runbook with no step moves). Reference, scopes, apps files and indexes move to `architecture/legacy/`.
    A `proposed` or `provisional` entry sits on `main`, so it passed its gate: it counts as in force."""
    def v13(rel):
        return pilot_checks.arch_kind(rel) is not None
    files = _content_files(project, "architecture", v13)
    taken = {kind: [int(m.group(1)) for i in pilot_checks.arch_docs(project) for m in [re.fullmatch(kind + r"-(\d+)", i)] if m] for kind in ("RFC", "ADR", "RUNBOOK")}
    stem = lambda rel: os.path.splitext(os.path.basename(rel))[0]
    target_of = {stem(i["from"]): i["id"] for i in wiki_plan if i["action"] == "convert" and i["id"] != "VISION"}
    target_status = {i["id"]: (re.search(r"^status: (\w+)", i["text"], re.M) or [None, "specified"])[1] for i in wiki_plan if i["action"] == "convert" and i["id"] != "VISION"}
    plan = []
    have_overview = os.path.exists(os.path.join(project, "architecture", "OVERVIEW.md"))
    for rel, doc in files:
        parts = rel.split("/")
        old = _scalar(doc, "pilot.status") or "accepted"
        scope = _list(pilot_checks.front_value(doc["front"], "pilot.scope"))
        guideline = parts[0] == "guidelines" and len(parts) == 2 or parts[0] == "apps" and len(parts) == 4 and parts[2] == "guidelines"
        if guideline and parts[0] == "apps" and parts[1] not in scope:
            scope.append(parts[1])
        title = _scalar(doc, "title") or stem(rel)
        description = _scalar(doc, "description")
        sec = doc["sections"]
        kind = None
        if os.path.basename(rel) == "index.md":  # a generated index
            plan.append({"action": "move", "from": f"architecture/{rel}", "to": f"architecture/{LEGACY}/{rel}"})
            continue
        if rel == "overview.md" and not have_overview:
            apps = []
            for name, text in doc["prose"].items():
                purpose = re.search(r"^Purpose:\s*(.+)$", text, re.M)
                stack = re.search(r"^Stack:\s*(.+)$", text, re.M)
                if purpose and stack:
                    where = f"apps/{_slug(name)}" if os.path.isdir(os.path.join(project, "architecture", "apps", _slug(name))) else "."
                    apps.append(_row(_slug(name), purpose=purpose.group(1), stack=stack.group(1), path=where))
            if not apps:  # a table `| App | Stack | Role | … |`
                header = None
                for line in doc["body"].splitlines():
                    if not line.strip().startswith("|"):
                        header = None
                        continue
                    cells = [c.strip() for c in line.strip().strip("|").split("|")]
                    if header is None:
                        header = [c.lower() for c in cells] if {"app", "stack"} <= {c.lower() for c in cells} and any(c.lower() in ("role", "purpose") for c in cells) else None
                    elif header and not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and len(cells) >= len(header):
                        row = dict(zip(header, cells))
                        name = _slug(row["app"].strip("`*"))
                        where = next((f"{d}/{name}" if d else name for d in ("apps", "") if os.path.isdir(os.path.join(project, d, name))), ".")
                        apps.append(_row(name, purpose=row.get("role") or row.get("purpose"), stack=row["stack"], path=where))
            if apps:
                plan.append({"action": "convert", "from": "architecture/overview.md", "to": "architecture/OVERVIEW.md", "id": "OVERVIEW", "archive": f"architecture/{LEGACY}/overview.md",
                             "text": f"---\nid: OVERVIEW\ntitle: \"{title}\"\ndescription: \"{_desc(doc, title)}\"\n---\n\n## Apps\n" + "\n".join(apps) + "\n"})
                have_overview = True
                continue
        if parts[-2:-1] == ["runbooks"] and (len(parts) == 2 or parts[0] == "apps"):
            blocks = re.split(r"(?m)^##\s+", doc["body"])
            rollback = [b for b in blocks[1:] if b.lower().startswith("rollback")]
            steps = _items("\n".join([blocks[0]] + [b for b in blocks[1:] if not b.lower().startswith("rollback")]))
            if steps:
                taken["RUNBOOK"].append(max(taken["RUNBOOK"], default=0) + 1)
                ident = f"RUNBOOK-{taken['RUNBOOK'][-1]:03d}"
                rows = []
                for i, t in enumerate(steps, 1):
                    do, expect = re.split(r"\s(?:->|→)\s", t, maxsplit=1) if re.search(r"\s(?:->|→)\s", t) else (t, "")
                    rows.append(_row(f"S{i}", do=do, expect=expect or "the step completes without error"))
                text = f"---\nid: {ident}\ntitle: \"{title}\"\ndescription: \"{_desc(doc, steps[0])}\"\n---\n\n## Steps\n" + "\n".join(rows) + "\n"
                back = [x for b in rollback for x in _items(b.partition("\n")[2])]
                if back:
                    text += "\n## Rollback\n" + "\n".join(_row(f"B{i}", do=t) for i, t in enumerate(back, 1)) + "\n"
                plan.append({"action": "convert", "from": f"architecture/{rel}", "to": f"architecture/runbooks/{ident}-{_slug(title)}.md", "id": ident, "text": text,
                             "archive": f"architecture/{LEGACY}/{rel}"})
                continue
        rules = [(r["fields"].get("says"), r["fields"].get("by")) for r in sec.get("Statements", [])] or [(t, "judgment") for t in _paragraphs(doc)]
        if guideline and rules:
            kind = "ADR"
        elif parts[0] == "adr" and len(parts) == 2 and (sec.get("Decisions") or _section(doc, "Decision") or doc["prose"]):
            refs = [x.split("#")[0] for r in sec.get("Decisions", []) for x in _list(r["fields"].get("covers"))]
            refs += re.findall(r"wiki/(?:[\w-]+/)+([\w-]+)\.md|`([\w-]+)`", doc["body"]) and [x or y for x, y in re.findall(r"wiki/(?:[\w-]+/)+([\w-]+)\.md|`([\w-]+)`", doc["body"])]
            targets = sorted({target_of[x] for x in refs if x in target_of})
            kind = "RFC" if targets else "ADR"
        if not kind:
            plan.append({"action": "move", "from": f"architecture/{rel}", "to": f"architecture/{LEGACY}/{rel}"})
            continue
        taken[kind].append(max(taken[kind], default=0) + 1)
        ident = f"{kind}-{taken[kind][-1]:03d}"
        why = lambda r: r["fields"].get("reason") or "kept from version 12"
        adr_front = f"id: {ident}\ntitle: \"{title}\"\nstatus: {'superseded' if old == 'superseded' else 'accepted'}\napplies_to: [{', '.join(scope or ['project'])}]\nreplaces: null"
        if kind == "RFC" or not guideline:  # a local ADR: Decisions rows, or prose (Context, Decision, Alternatives rejected, Consequences)
            para = lambda *names: _paragraphs({"body": _section(doc, *names)})
            if sec.get("Decisions"):
                ctx = [r["fields"].get("text", "") for r in sec.get("Why", []) if r["fields"].get("text")] or [description or f"migrated from version 12 ({rel})"]
                decisions = [(r["fields"].get("decision"), why(r)) for r in sec["Decisions"]]
            else:
                ctx = para("Context") or [description or f"migrated from version 12 ({rel})"]
                decisions = ([(t, description or ctx[0]) for t in para("Decision")]
                             or [(x, h) for h, text in doc["prose"].items() for x in _paragraphs({"body": text}) if h.lower() != "context"] or [(title, ctx[0])])
            decision = "## Decision\n" + "\n".join(_row(f"D{n}", text=t, why=w) for n, (t, w) in enumerate(decisions, 1))
        if kind == "RFC":
            seen = [target_status[t] for t in targets]
            status = "deprecated" if old == "superseded" else ("verified" if all(x == "verified" for x in seen) else "in_build" if any(x in ("verified", "in_build") for x in seen) else "specified")
            body = decision + f"\n\n## Components\n{_row('C1', text=f'migrated from version 12 ({rel}): the components were not recorded, see {LEGACY}/{rel}')}\n"
            front = f"id: {ident}\ntitle: \"{title}\"\nstatus: {status}\ntargets: [{', '.join(targets)}]"
            folder = "rfc"
        elif guideline:
            ctx = [r["fields"].get("text", "") for r in sec.get("Source", []) if r["fields"].get("text")] or [description or f"migrated from version 12 ({rel})"]
            body = ("## Context\n" + "\n".join(_row(f"C{i}", text=t) for i, t in enumerate(ctx, 1)) + "\n\n## Decision\n" + _row("D1", text=title, why=description or ctx[0]) + "\n\n## Rules\n"
                    + "\n".join(_row(f"R{i}", text=t, by=by if by in ("rule", "judgment") else "judgment") for i, (t, by) in enumerate(rules, 1)) + "\n")
            front, folder = adr_front, "adr"
        else:  # a local ADR that names no converted entry: a technical decision
            rows = ["## Context\n" + "\n".join(_row(f"C{i}", text=t) for i, t in enumerate(ctx, 1)), decision]
            alt = [(re.sub(r"\*\*", "", t).partition(": ")[0], re.sub(r"\*\*", "", t).partition(": ")[2] or t) for t in para("Alternatives", "Rejected")]
            if alt:
                rows.append("## Rejected\n" + "\n".join(_row(f"A{i}", option=o, why=w) for i, (o, w) in enumerate(alt, 1)))
            forbidden = [t for t in para("Consequences") if t.startswith("Forbidden:")]
            if forbidden:
                rows.append("## Rules\n" + "\n".join(_row(f"R{i}", text=t, by="judgment") for i, t in enumerate(forbidden, 1)))
            body = "\n\n".join(rows) + "\n"
            front, folder = adr_front, "adr"
        plan.append({"action": "convert", **({"app": scope[0]} if guideline and len(scope) == 1 else {}), "from": f"architecture/{rel}", "to": f"architecture/{folder}/{ident}-{_slug(title)}.md", "id": ident, "text": f"---\n{_with_desc(front, _desc(doc, decisions[0][0] if kind == 'RFC' or not guideline else title))}\n---\n\n{body}",
                     "archive": f"architecture/{LEGACY}/{rel}"})
    return _app_folders(project, plan)


def _app_folders(project, plan):
    """A guideline of one app (`apps/<app>/guidelines/`, or a scope naming one app) that the overview knows with a path becomes an ADR of that app: `apps: [<app>]`,
    `applies_to` the app's path, the file in `architecture/apps/<app>/adr/`. The others stay transverse (a version 12 scope named apps, not paths)."""
    apps = pilot_checks.overview_apps(project)
    for item in plan:
        if item.get("id") == "OVERVIEW" and item["action"] == "convert":
            apps = pilot_checks.overview_apps_in(pilot_checks.parse_document(item["text"]))
    for item in plan:
        app = item.pop("app", None)
        if app and app in apps and item["to"].startswith("architecture/adr/"):
            item["text"] = re.sub(r"(?m)^applies_to: .*$", lambda _m: f"applies_to: [{apps[app]}/**]\napps: [{app}]", item["text"], count=1)
            item["to"] = f"architecture/apps/{app}/adr/" + posixpath.basename(item["to"])
    return plan


def apply_content(project, plan):
    for item in plan:
        src = os.path.join(project, item["from"])
        dst = os.path.join(project, item["archive"] if item["action"] == "convert" else item["to"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if item["action"] == "convert":
            path = os.path.join(project, item["to"])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(item["text"])
        shutil.move(src, dst)
        folder = os.path.dirname(src)
        while folder != project and os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
            folder = os.path.dirname(folder)


def summary(plan):
    return {"converted": [{k: i[k] for k in ("from", "to", "id")} for i in plan if i["action"] == "convert"],
            "moved": [{k: i[k] for k in ("from", "to")} for i in plan if i["action"] == "move"]}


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
    wiki_plan = convert_wiki(project) if os.path.isdir(os.path.join(project, "wiki")) else []
    arch_plan = convert_architecture(project, wiki_plan) if os.path.isdir(os.path.join(project, "architecture")) else []
    if apply:
        apply_content(project, wiki_plan + arch_plan)
    steps = {"wiki": summary(wiki_plan), "architecture": summary(arch_plan)}
    if apply:
        for kind, folder in (("wiki", "wiki"), ("arch", "architecture")):
            if os.path.isdir(os.path.join(project, folder)):
                lint = call(src, project, None, kind, "lint")
                steps[f"{kind}_lint"] = {"ran": lint["ran"], "ok": lint.get("ok"), "problems": [{k: p.get(k) for k in ("code", "entry")} for p in lint.get("problems", [])][:20]}
        report = call(src, project, None, "doctor")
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
    moved = [i for i in wiki_plan if i["action"] == "move"]
    if moved:
        todo.append(f"{len(moved)} wiki files version 13 does not read were moved to wiki/{LEGACY}/ (vocabulary, indexes, unknown types): `/pilot-need` rewrites what you still want from them")
    if wiki_plan and any(i["action"] == "convert" for i in wiki_plan):
        todo.append(f"{sum(1 for i in wiki_plan if i['action'] == 'convert')} wiki entries were converted (Behavior or frame entry -> FEAT, UserFlow -> UF, Persona -> PERSONA): read them once, a persona's Usage became role / constraints / frictions in order")
    if any(i["action"] == "convert" for i in arch_plan):
        todo.append(f"{sum(1 for i in arch_plan if i['action'] == 'convert')} architecture entries were converted (local ADR -> RFC, or ADR when it covers no entry; guideline -> ADR with its Rules): read them once, "
                    "an RFC's Components say they were not recorded, and a guideline's Decision is its title")
    if any(i["action"] == "move" for i in arch_plan):
        todo.append(f"{sum(1 for i in arch_plan if i['action'] == 'move')} architecture files (reference, scopes, indexes, runbooks with no step, files with no decision in them) were moved to architecture/{LEGACY}/: "
                    "`/pilot-technical-frame` writes the overview, the runbooks and any ADR you still want from them")
    findings = {k: len(steps[k + "_lint"]["problems"]) for k in ("wiki", "arch") if k + "_lint" in steps and steps[k + "_lint"].get("problems")}
    if findings:
        todo.append("lint findings on the converted entries (" + ", ".join(f"{k}: {n}" for k, n in findings.items()) + "): `python3 .pilot/pilot.py wiki lint` and `arch lint` list them (ambiguous words, empty fields); the text is the project's own, so they are fixed by hand or through the workflows")
    todo.append("version 12 tickets and labels are not migrated (version 13 has neither issues nor labels): close the open ones on GitHub, delete the labels (`gh label delete <name>`), "
                "and run `/pilot-plan` on the features at `specified` that still need building")
    if old_major and old_major < 6 and (old_state.get("dashboardUrl") or modules.get("design")):
        todo.append("design system: v5 kept it in the dashboard's database; `/pilot-update` exports it to design/*.md, else `/pilot-design-system`")
    return {"ok": True, "dry_run": dry_run, "source": src, "project": project, "version": {"from": state_report["from"], "to": state_report["to"]},
            "files": files, "state": {k: v for k, v in state_report.items() if k not in ("from", "to")}, "blocks": blocks, "steps": steps,
            "replaced_by": replaced, "todo": todo}
