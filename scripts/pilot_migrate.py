"""The content half of `pilot.py bootstrap` for a version 13 project (`docs/openspec-redesign.md` section 15). Maintainers' module, never copied into a project.

`plan(project)` reads the version 13 entries (`wiki/feat|uf|persona`, `architecture/rfc|adr|tickets|runbooks`, the overview, the vision) and returns what
version 14 holds instead, as `{"write": {path: text}, "delete": [paths], "notes": [...], "changes": [...]}`, without touching the disk; `apply(project, plan)` does.
No judgment is involved: a verified feature becomes a requirement of a capability (recorded as verified, `executor: legacy`), a pending one an approved change, a pending RFC the plan of its change.
"""
import datetime
import glob
import json
import os
import re
import subprocess
import unicodedata

from pilot_lib import checks as pc

KIND_PREFIX = re.compile(r"^(FEAT|UF|PERSONA|RFC|ADR|RUNBOOK|TICKET|BUG)-\d+-?")
PENDING = ("specified", "in_build")
RUN_WORKFLOWS = ("need", "plan", "build", "accept", "technical-frame", "design-system")


def slugify(text):
    plain = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", str(text).lower()).encode("ascii", "ignore").decode()).strip("-")
    return plain[:48].strip("-") or "entry"


def oneline(text):
    return " ".join(str(text or "").replace("|", "/").split())


def short(text, limit=70):
    text = oneline(text)
    cut = re.match(r"(.{1,%d}?)(?:[.:;!?]\s|$)" % limit, text)
    return (cut.group(1) if cut and cut.group(1) else text[:limit]).rstrip(" .:;,") or "untitled"


def front(doc, key):
    return (pc.front_value(doc["front"], key) or "").strip().strip('"').strip("'")


def rows(doc, section):
    return doc["sections"].get(section, [])


def texts(doc, section, key="text"):
    return [r["fields"][key] for r in rows(doc, section) if r["fields"].get(key)]


def quote(text):
    return '"' + oneline(text).replace('"', "'") + '"'


def head(ident, title, description, extra=""):
    return f"---\nid: {ident}\ntitle: {quote(title)}\ndescription: {quote(description)}\n{extra}---\n\n"


def slurp(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def read_all(project, pattern):
    out = []
    for path in sorted(glob.glob(os.path.join(project, pattern), recursive=True)):
        if os.path.basename(path) in ("index.md", "README.md"):
            continue
        rel = os.path.relpath(path, project).replace(os.sep, "/")
        if "/legacy/" in f"/{rel}":
            continue  # a version 12 tree kept for reference: already converted to the entries read here
        out.append((rel, pc.read_doc(path)))
    return out


def unique(slug, taken):
    base, n = slug, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    taken.add(slug)
    return slug


def by_of(value):
    return value if value in ("e2e", "test", "human", "judgment") else "judgment"


# -- capabilities --------------------------------------------------------------------------------------------
def scenario(rid, n, name, lines, by):
    body = "\n".join(f"- **{k}** {oneline(v)}" for k, v in lines)
    return f"#### Scenario: {rid}.{n} {short(name, 60)}\n{body}\n- **BY** {by}\n"


def feature_capability(doc, slug, ident):
    """(file text, {v13 criterion id: scenario id}, goal) of a version 13 feature, as one requirement `R1` of a capability."""
    goals = texts(doc, "Goal") or [front(doc, "description") or front(doc, "title")]
    scenarios, mapping = [], {}

    def add(old, name, lines, by):
        mapping[old] = f"R1.{len(scenarios) + 1}"
        scenarios.append(scenario("R1", len(scenarios) + 1, name, lines, by))
    for r in rows(doc, "Criteria"):
        f = r["fields"]
        add(r["id"], f.get("when") or r["id"], [("WHEN", f.get("when") or "the feature is used"), ("THEN", f.get("then") or goals[0])], by_of(f.get("by")))
    for r in rows(doc, "Rules"):
        add(r["id"], r["fields"].get("text", r["id"]), [("WHEN", "the rule applies"), ("THEN", r["fields"].get("text") or goals[0])], "judgment")
    for r in rows(doc, "Edge cases"):
        add(r["id"], r["fields"].get("case", r["id"]), [("WHEN", r["fields"].get("case") or "the case happens"), ("THEN", r["fields"].get("then") or goals[0])], "judgment")
    if not scenarios:
        add("AC1", "The feature is used", [("WHEN", "the feature is used"), ("THEN", goals[0])], "judgment")
    block = f"### Requirement: R1 {short(front(doc, 'title') or goals[0])}\nThe system SHALL satisfy this feature: {oneline(goals[0])}.\n\n" + "\n".join(scenarios)
    purpose = "\n".join(oneline(g) for g in goals)
    outside = texts(doc, "Out of scope")
    return purpose, ("## Out of scope\n" + "\n".join(f"- {oneline(t)}" for t in outside) + "\n\n") if outside else "", block, mapping, goals[0]


def flow_capability(doc, slug, crossed):
    steps = [(r["fields"].get("step"), r["fields"].get("result")) for r in rows(doc, "Steps")] or [(front(doc, "title"), front(doc, "description") or front(doc, "title"))]
    goal = (texts(doc, "Frame") or [front(doc, "description") or front(doc, "title")])
    mapping, scenarios = {}, []
    lines = []
    for i, (step, result) in enumerate(steps, 1):
        mapping[f"P{i}"] = "R1.1"
        lines += [("WHEN", step or "the step happens"), ("THEN", result or "the step completes")]
    scenarios.append(scenario("R1", 1, "The flow from start to end", lines, "human"))
    for r in rows(doc, "Edge cases"):
        mapping[r["id"]] = f"R1.{len(scenarios) + 1}"
        scenarios.append(scenario("R1", len(scenarios) + 1, r["fields"].get("case", r["id"]), [("WHEN", r["fields"].get("case") or "the case happens"), ("THEN", r["fields"].get("then") or "the flow recovers")], "judgment"))
    title = front(doc, "title")
    block = f"### Requirement: R1 {short(title)}\nThe system SHALL let the traveller complete this flow: {oneline(goal[0])}.\n\n" + "\n".join(scenarios)
    return oneline(" ".join(goal)), block, mapping


def capability_text(slug, title, description, kind, purpose, outside, block, extra=""):
    return head(slug, title, description, f"kind: {kind}\n{extra}") + f"## Purpose\n{purpose}\n\n{outside}## Requirements\n\n{block}"


def persona_id(ident):
    return "P" + str(int(re.search(r"\d+", ident).group()))


def personas_text(docs):
    blocks = []
    for _rel, doc in docs:
        if front(doc, "status") == "deprecated":
            continue
        prof = {r["id"]: r["fields"].get("text", "") for r in rows(doc, "Profile")}
        test = "; ".join(texts(doc, "Test angle"))
        none = "not recorded in version 13"
        lines = [f"- **ROLE** {oneline(prof.get('role') or none)}", f"- **CONSTRAINTS** {oneline(prof.get('constraints') or none)}", f"- **FRICTIONS** {oneline(prof.get('frictions') or none)}"]
        if test:
            lines.append(f"- **TEST** {oneline(test)}")
        blocks.append(f"### Persona: {persona_id(front(doc, 'id'))} {short(front(doc, 'title'))}\n" + "\n".join(lines) + "\n")
    return head("personas", "Personas", "The people the product serves.") + "## Personas\n\n" + "\n".join(blocks) if blocks else None


def vision_text(doc):
    def part(kind):
        return "\n".join(oneline(t) for r in rows(doc, "Intent") if r["id"] == kind for t in [r["fields"].get("text")] if t) or "Not recorded in version 13."
    out = head("VISION", front(doc, "title") or "Vision", front(doc, "description") or part("value")) + f"## Problem\n{part('problem')}\n\n## Value\n{part('value')}\n\n## Non-goals\n{part('non-goal')}\n"
    principles = rows(doc, "Principles")
    if principles:
        out += "\n## Principles\n" + "".join(f"\n### Principle: {r['id']} {short(r['fields'].get('text'))}\n{oneline(r['fields'].get('text'))}\n" for r in principles)
    return out


# -- architecture ----------------------------------------------------------------------------------------------
def block(kind, ident, name, prose="", **bullets):
    out = f"### {kind}: {ident}" + (f" {short(name)}" if name is not None else "") + "\n"
    if prose and oneline(prose) != short(name):
        out += oneline(prose) + "\n"
    for k, v in bullets.items():
        if v not in (None, ""):
            out += f"- {k}: {oneline(v)}\n"
    return out


def guideline_text(slug, doc, applies_to):
    title = front(doc, "title") or slug
    decisions = rows(doc, "Decision")
    parts = [head(slug, title, front(doc, "description") or (decisions[0]["fields"].get("text") if decisions else title), f"kind: guideline\napplies_to: {', '.join(applies_to)}\n")]
    context = texts(doc, "Context")
    if context:
        parts.append("## Context\n" + "\n".join(oneline(t) for t in context) + "\n\n")
    parts.append("## Decisions\n\n" + "\n".join(block("Decision", r["id"], r["fields"].get("text"), r["fields"].get("text"), why=r["fields"].get("why") or "kept from version 13") for r in decisions) + "\n")
    if rows(doc, "Rules"):
        parts.append("## Rules\n\n" + "\n".join(block("Rule", r["id"], r["fields"].get("text"), r["fields"].get("text"), by=r["fields"].get("by") if r["fields"].get("by") in ("rule", "judgment") else "judgment") for r in rows(doc, "Rules")) + "\n")
    if rows(doc, "Rejected"):
        parts.append("## Rejected\n\n" + "\n".join(block("Rejected", r["id"], r["fields"].get("option"), "", why=r["fields"].get("why") or "kept from version 13") for r in rows(doc, "Rejected")))
    return "".join(parts)


def runbook_text(slug, doc):
    title = front(doc, "title") or slug
    steps = rows(doc, "Steps")
    out = head(slug, title, front(doc, "description") or title, "kind: runbook\n") + "## Steps\n\n" + "\n".join(block("Step", r["id"], r["fields"].get("do"), "", do=r["fields"].get("do"), expect=r["fields"].get("expect")) for r in steps) + "\n"
    if rows(doc, "Rollback"):
        out += "\n## Rollback\n\n" + "\n".join(block("Rollback", r["id"], r["fields"].get("do"), "", do=r["fields"].get("do")) for r in rows(doc, "Rollback"))
    return out


def overview_text(doc):
    apps = "\n".join(block("App", r["id"], None, "", purpose=r["fields"].get("purpose") or "not recorded", stack=r["fields"].get("stack") or "not recorded", path=r["fields"].get("path") or ".") for r in rows(doc, "Apps"))
    out = head("OVERVIEW", front(doc, "title") or "Overview", front(doc, "description") or "The apps of the project and how they talk.") + "## Apps\n\n" + apps + "\n"
    if rows(doc, "Links"):
        out += "\n## Links\n\n" + "\n".join(block("Link", r["id"], f"{r['fields'].get('from')} to {r['fields'].get('to')}", "", **{"from": r["fields"].get("from"), "to": r["fields"].get("to"), "how": r["fields"].get("how")}) for r in rows(doc, "Links")) + "\n"
    return out


# -- changes, plans --------------------------------------------------------------------------------------------
def git_refs(project, *patterns):
    out = subprocess.run(["git", "for-each-ref", "--format=%(refname)", *patterns], cwd=project, capture_output=True, text=True)
    return sorted({r.split("/", 3)[-1] if r.startswith("refs/remotes/") else r.split("/", 2)[-1] for r in out.stdout.split()}) if out.returncode == 0 else []


def design_elements(rfc):
    out = []
    for section, label in (("Components", "component"), ("Contracts", "contract"), ("States", "state"), ("Edge cases", "edge case")):
        for r in rows(rfc, section):
            f = r["fields"]
            out.append(f"{label} {r['id']}: " + oneline(" ; ".join(str(v) for v in f.values())))
    return out


def plan_text(cid, rfc, rfc_id, tickets, caps, mapping, apps, check, branches):
    """The converted plan of an RFC. `tickets` = [(old id, doc)], `mapping` {old ref: new ref}."""
    decisions = rows(rfc, "Decision")
    alts = "; ".join(f"{oneline(r['fields'].get('option'))}: {oneline(r['fields'].get('why'))}" for r in rows(rfc, "Rejected"))
    ids = {old: f"TCK-{i:02d}" for i, (old, _d) in enumerate(tickets, 1)}
    out = head(cid, front(rfc, "title") or rfc_id, front(rfc, "description") or front(rfc, "title") or rfc_id)
    out += "## Technical Decisions\n\n"
    numbers = []
    for r in decisions:
        numbers.append(r["id"])
        out += f"### {r['id']} {short(r['fields'].get('text'))}\n{oneline(r['fields'].get('text'))}\n- why: {oneline(r['fields'].get('why') or 'kept from version 13')}\n"
        out += f"- rejected: {alts}\n" if alts and r is decisions[0] else ""
        out += "\n"
    elems = design_elements(rfc)
    if elems or not decisions:
        n = f"D{len(decisions) + 1}"
        numbers.append(n)
        out += f"### {n} Design elements (migrated from {rfc_id})\n" + oneline(" | ".join(elems) or "no design element recorded") + "\n- why: the RFC listed them; they are the design the tickets implement\n"
    out += "\n## Tickets\n"
    todo = [numbers[0]] if numbers else []
    for old, doc in tickets:
        status = front(doc, "status")
        files = pc.as_list(front(doc, "allowed_files"))
        layer = next((a for a, path in apps.items() if any(f.startswith(path.rstrip("/") + "/") or f == path for f in files)), "") or (next(iter(apps), "") if len(apps) == 1 else "") or "project"
        covers = []
        for r in rows(doc, "Covers"):
            new = mapping.get(r["fields"].get("ref", ""))
            if new and new not in covers:
                covers.append(new)
        deps = [ids[d] for d in pc.as_list(front(doc, "depends_on")) if d in ids]
        out += f"\n### {ids[old]} {short(front(doc, 'title') or old)}\n- layer: {layer}\n- kind: code\n"
        out += f"- covers: {', '.join(covers)}\n" if covers else ""
        out += f"- decisions: {', '.join(numbers)}\n" if status != "merged" and old == next((o for o, d in tickets if front(d, 'status') != 'merged'), None) else ""
        out += f"- depends_on: {', '.join(deps)}\n" if deps else "- depends_on:\n"
        out += f"- allowed_paths: {', '.join(files) or 'none'}\n- check: {check}\n"
        if front(doc, "shared_locks"):
            out += f"- locks: {', '.join(pc.as_list(front(doc, 'shared_locks')))}\n"
        if status == "merged":
            out += "- done: legacy\n"
        branch = next((b for b in branches if b.endswith("/" + old)), "")
        if branch and status != "merged":
            out += f"- from: {branch}\n"
        out += "- do:\n" + "".join(f"  - {oneline(t)}\n" for t in (texts(doc, "Action") or [front(doc, "title") or old]))
        out += "- exit:\n" + "".join(f"  - {oneline(t)}\n" for t in (texts(doc, "Exit") or ["the check passes"]))
    return out, ids


def change_text(cid, targets, intent):
    """`change.md` of a migrated change: `targets` (the capabilities it touches; the folder's `specs/` files say so) empty means no delta of the wiki: the marker is `skip_specs: true`."""
    marker = "" if targets else "skip_specs: true\n"
    return f"---\nid: {cid}\nstatus: approved\n{marker}---\n\n## Intent\n{oneline(intent)}\n"


def plan(project, version=None):
    """Everything version 14 holds instead of the version 13 entries of `project`; nothing is written."""
    result = {"write": {}, "delete": [], "notes": [], "changes": [], "converted": [], "runs": [], "claims": []}
    wiki_feat, wiki_uf, wiki_persona = (read_all(project, f"wiki/{k}/*.md") for k in ("feat", "uf", "persona"))
    arch = {k: read_all(project, f"architecture/{pat}") for k, pat in (("rfc", "**/rfc/*.md"), ("adr", "**/adr/*.md"), ("ticket", "tickets/*.md"), ("runbook", "runbooks/*.md"))}
    vision_path = os.path.join(project, "wiki", "VISION.md")
    vision = pc.read_doc(vision_path) if re.search(r"^- (problem|value|non-goal) \|", slurp(vision_path), re.M) else None
    overview_path = os.path.join(project, "architecture", "OVERVIEW.md")
    overview_text_ = slurp(overview_path)
    overview = pc.read_doc(overview_path) if "## Apps" in overview_text_ and "### App:" not in overview_text_ else None
    if not (wiki_feat or wiki_uf or wiki_persona or any(arch.values()) or vision or overview):
        return result
    state = {}
    try:
        with open(os.path.join(project, ".pilot", "state.json"), encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        pass
    check = ((state.get("commands") or {}).get("test") or "").strip()
    if not check:
        check = "make test"
        result["notes"].append("`commands.test` is not set: the migrated tickets run `make test` as their check (`pilot.py config set commands.test ...`, then edit the plans)")
    apps = {}
    if overview:
        apps = {r["id"]: r["fields"].get("path", ".") for r in rows(overview, "Apps")}
    else:
        try:
            apps = pc.overview_app_paths(project)
        except Exception:
            apps = {}
    write, delete, taken = result["write"], result["delete"], set()
    for path in glob.glob(os.path.join(project, "wiki", "*.md")):
        taken.add(os.path.basename(path)[:-3])
    # personas and vision
    pers = personas_text(wiki_persona)
    if pers and not os.path.isfile(os.path.join(project, "wiki", "personas.md")):
        write["wiki/personas.md"] = pers
    if vision:
        write["wiki/VISION.md"] = vision_text(vision)
    delete += [rel for rel, _ in wiki_persona]
    # capabilities: verified go to the wiki, pending ones are the specs of a change
    slug_of, caps, mapping, goals = {}, {}, {}, {}
    for rel, doc in wiki_feat + wiki_uf:
        ident = front(doc, "id")
        slug = unique(slugify(KIND_PREFIX.sub("", os.path.splitext(os.path.basename(rel))[0]) or front(doc, "title")), taken)
        slug_of[ident] = slug
    feats_of = {}
    for rel, doc in wiki_feat:
        feats_of.setdefault(front(doc, "userflow"), []).append(front(doc, "id"))
    docs = {front(doc, "id"): (rel, doc) for rel, doc in wiki_feat + wiki_uf}
    pending = {}  # id -> (slug, front text parts)
    verified = []
    for ident, (rel, doc) in docs.items():
        status, slug = front(doc, "status"), slug_of[ident]
        delete.append(rel)
        if status == "deprecated":
            continue
        if ident.startswith("FEAT-"):
            purpose, outside, req, mp, goal = feature_capability(doc, slug, ident)
            kind, extra = "capability", ""
        else:
            crossed = [slug_of[f] for f in feats_of.get(ident, []) if f in docs and front(docs[f][1], "status") == "verified"] if status == "verified" else [slug_of[f] for f in feats_of.get(ident, []) if f in docs and front(docs[f][1], "status") in PENDING]
            purpose, req, mp = flow_capability(doc, slug, crossed)
            outside, kind = "", "flow"
            goal = purpose
            extra = f"capabilities: [{', '.join(crossed)}]\n"
            if not crossed:
                result["notes"].append(f"the flow `{slug}` crosses no feature in version 13 (no feature names it as its `userflow`): list its capabilities in `capabilities:` (`/pilot-need --rework`), `wiki lint` flags it until then")
        personas = [persona_id(p) for p in pc.as_list(front(doc, "personas"))]
        extra += f"personas: [{', '.join(personas)}]\n" if personas else ""
        for old, new in mp.items():
            mapping[f"{ident}#{old}"] = f"{slug}#{new}"
        text = capability_text(slug, front(doc, "title") or slug, front(doc, "description") or goal, kind, purpose, outside, req, extra)
        if status == "verified":
            write[f"wiki/{slug}.md"] = text
            verified.append((slug, text))
        elif status in PENDING:
            pending[ident] = (slug, front(doc, "title") or slug, req, text)
    if verified:
        today = datetime.date.today().isoformat()
        entries = {}
        for slug, text in verified:
            block_ = pc.wiki_requirements(pc.parse_spec(text)).get("R1")
            if block_:
                entries[f"{slug}#R1"] = {"fingerprint": pc.fingerprint(block_), "app_version": "legacy", "date": today, "by": "migration", "executor": "legacy", "persona": None, "run": "migration"}
        vpath = os.path.join(project, "wiki", "verified.json")
        if not os.path.isfile(vpath):
            write["wiki/verified.json"] = pc.verified_dump({"version": 1, "verified": entries})
    # RFCs -> changes
    next_n = int(pc.change_next_id(project)[4:])
    claimed = set()
    tickets_of = {}
    for rel, doc in arch["ticket"]:
        tickets_of.setdefault(front(doc, "rfc"), []).append((front(doc, "id"), doc))
        delete.append(rel)
    branches = git_refs(project, "refs/remotes/origin/pilot-run/build", "refs/heads/pilot-run/build")
    for rel, rfc in sorted(arch["rfc"], key=lambda x: front(x[1], "id")):
        delete.append(rel)
        rid = front(rfc, "id")
        if front(rfc, "status") not in PENDING:
            continue
        targets = []
        for t in pc.as_list(front(rfc, "targets")):
            for ident in [t] + (feats_of.get(t, []) if t.startswith("UF-") else []):
                if ident in pending and ident not in claimed:
                    claimed.add(ident)
                    targets.append(ident)
        cid = f"CHG-{next_n:03d}"
        next_n += 1
        slugs = [pending[i][0] for i in targets]
        tks = sorted(tickets_of.get(rid, []))
        ptext, ids = plan_text(cid, rfc, rid, tks, slugs, mapping, apps, check, branches)
        base = f"changes/{cid}/"
        titles = ", ".join(pending[i][1] for i in targets) or oneline(front(rfc, "title"))
        write[base + "change.md"] = change_text(cid, slugs, f"Migrated from version 13 ({rid}): deliver {titles}. {oneline(front(rfc, 'description'))}")
        for i in targets:
            slug, _t, req, _text = pending[i]
            write[f"{base}specs/{slug}.md"] = "## ADDED Requirements\n\n" + req
        write[base + "plan.md"] = ptext
        result["changes"].append({"id": cid, "from": rid, "targets": slugs, "tickets": len(tks), "kind": "functional" if slugs else "technical"})
    for ident, (slug, title, req, _text) in pending.items():
        if ident in claimed:
            continue
        cid = f"CHG-{next_n:03d}"
        next_n += 1
        write[f"changes/{cid}/change.md"] = change_text(cid, [slug], f"Migrated from version 13 ({ident}, not built yet): deliver {title}.")
        write[f"changes/{cid}/specs/{slug}.md"] = "## ADDED Requirements\n\n" + req
        result["changes"].append({"id": cid, "from": ident, "targets": [slug], "tickets": 0, "kind": "functional"})
    # guidelines, runbooks, overview
    for rel, doc in arch["adr"]:
        delete.append(rel)
        if front(doc, "status") == "superseded":
            continue
        parts = rel.split("/")
        app = parts[2] if parts[0] == "architecture" and len(parts) >= 3 and parts[1] == "apps" else (parts[1] if parts[0] == "apps" else "")
        folder = f"architecture/apps/{app}/guidelines" if app else "architecture/guidelines"
        slug = unique(slugify(KIND_PREFIX.sub("", os.path.splitext(os.path.basename(rel))[0]) or front(doc, "title")), taken)
        applies = [pc.WHOLE_PROJECT if g.strip().lower() in pc.WHOLE_PROJECT_TERMS else g for g in pc.as_list(front(doc, "applies_to"))] or [pc.WHOLE_PROJECT]
        write[f"{folder}/{slug}.md"] = guideline_text(slug, doc, applies)
    for rel, doc in arch["runbook"]:
        delete.append(rel)
        slug = unique(slugify(KIND_PREFIX.sub("", os.path.splitext(os.path.basename(rel))[0]) or front(doc, "title")), taken)
        write[f"architecture/guidelines/{slug}.md"] = runbook_text(slug, doc)
    if overview:
        write["architecture/OVERVIEW.md"] = overview_text(overview)
    result["converted"] = sorted(write)
    # what the human still decides
    runs = [r for r in git_refs(project, "refs/remotes/origin/pilot-run", "refs/heads/pilot-run") if r.split("/")[1:2] and r.split("/")[1] in RUN_WORKFLOWS]
    claims = git_refs(project, "refs/remotes/origin/pilot-claim", "refs/heads/pilot-claim")
    result["runs"], result["claims"] = runs, claims
    return result


def apply(project, plan_):
    for rel, text in plan_["write"].items():
        path = os.path.join(project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    for rel in plan_["delete"]:
        path = os.path.join(project, rel)
        if os.path.isfile(path):
            os.remove(path)
        folder = os.path.dirname(path)
        while folder != project and os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
            folder = os.path.dirname(folder)
