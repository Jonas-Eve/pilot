"""The v14 change mechanics: what `pilot.py change` does, as functions of a project root."""
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
from .core import problem
from .grammar import BASE_RE, bullet_value, fingerprint, parse_spec, read_spec, spec_blocks, spec_section
from .delta import apply_delta, delta_operations, next_ids, stamp_base, wiki_requirements
from .plan import CHG_ID, requirements_fingerprint
from .docs import is_verified, verified_dump, verified_problems, vision_problems
from .project import wiki_specs


# -- v14 change mechanics: what `pilot.py change …` does, as functions of a project root -------------------------
GATE_MODES = ("always", "smart", "never")  # `gate` of .pilot/state.json: when the human gates of a run open
CLAIM_TICKET = "pilot-claim/ticket/%s/%s"
CLAIM_MIRROR = "pilot-claims.json"  # inside `.git`: the claims of a project whose claims live in the cockpit's database, as the session last loaded them


def claims_in_db(root):
    """The claims of a project with a cockpit (`dashboardUrl` in its state, the `dashboard` module not off) are documents of its database; else branches."""
    try:
        with open(os.path.join(root, ".pilot", "state.json"), encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and bool(state.get("dashboardUrl")) and (state.get("modules") or {}).get("dashboard") is not False


def claim_mirror(root):
    """{"<workflow>/<target>": {"run", "path"}} of the claims held in the cockpit's database, as `pilot.py claims load` and the runs of this checkout last left them;
    None when the project keeps its claims as branches."""
    git_dir = _git(root, "rev-parse", "--git-common-dir").strip()  # shared by every worktree
    if not git_dir:
        return None
    try:
        with open(os.path.join(root, git_dir, CLAIM_MIRROR), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _git(root, *args):
    out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    return out.stdout if out.returncode == 0 else ""


def change_ids_ever(root):
    """Every `CHG-nnn` that exists on disk, in a branch name or anywhere in the history of `changes/`: an id is never reused."""
    found = set()
    for name in os.listdir(os.path.join(root, "changes")) if os.path.isdir(os.path.join(root, "changes")) else []:
        found.update(re.findall(r"CHG-\d+", name))
    found.update(re.findall(r"CHG-\d+", _git(root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")))
    found.update(re.findall(r"CHG-\d+", _git(root, "log", "--all", "--name-only", "--format=", "--", "changes")))
    return found


def change_next_id(root):
    used = [int(i[4:]) for i in change_ids_ever(root)]
    return "CHG-%03d" % (max(used, default=0) + 1)


def change_dirs(root):
    base = os.path.join(root, "changes")
    return sorted(d for d in os.listdir(base) if CHG_ID.fullmatch(d) and os.path.isdir(os.path.join(base, d))) if os.path.isdir(base) else []


def change_summary(root, cid):
    """One open change as a row: id, kind, status, title, targets, whether a plan exists, from `changes/<ID>/` on disk."""
    folder = os.path.join(root, "changes", cid)
    row = {"id": cid, "kind": "functional", "status": None, "title": "", "targets": [], "has_plan": os.path.isfile(os.path.join(folder, "plan.md")), "stale": False, "touched": []}
    if os.path.isfile(os.path.join(folder, "change.md")):
        doc = read_spec(os.path.join(folder, "change.md"))
        row.update(status=doc["front"].get("status"), depends_on=doc["front"].get("depends_on") or None,
                   kind="technical" if doc["front"].get("skip_specs") == "true" else "functional")
        if doc["front"].get("from"):
            row["from"] = doc["front"]["from"]
        if os.path.isfile(os.path.join(folder, "VISION.md")):
            row["targets"].append("VISION")
        intent = spec_section(doc, "Intent")
        row["title"] = ((intent or {}).get("prose") or "").strip().splitlines()[0][:120] if intent and intent["prose"].strip() else ""
        for path in sorted(glob.glob(os.path.join(folder, "specs", "*.md"))):
            cap = os.path.basename(path)[:-3]
            row["targets"].append(cap)
            ops = delta_operations(read_spec(path))
            row["touched"] += [f"{cap}#{b['id']}" for op in ops for b in ops[op]]
    if row["has_plan"]:
        front = read_spec(os.path.join(folder, "plan.md"))["front"]
        row["title"] = front.get("title") or row["title"]
        row["stale"] = bool(front.get("requirements")) and front["requirements"] != requirements_fingerprint(folder)  # `build` refuses it (`plan-stale`)
    return row


DETAIL_MAX, DETAIL_TEXT, DETAIL_NAME, DETAIL_BYTES = 60, 600, 120, 30_000  # the session may have to copy the document into its write


def change_detail(root, cid):
    """What the cockpit's page of one change shows: its intent, the requirements its deltas add, modify or remove, and its technical decisions. Bounded in count and in length."""
    folder = os.path.join(root, "changes", cid)
    out = {"intent": "", "vision": [], "requirements": [], "personas": [], "decisions": []}
    shortened = []  # whether anything was cut: the page says it shows a part only

    def cut(text, length=DETAIL_TEXT):
        text = (text or "").strip()
        shortened.extend([True] if len(text) > length else [])
        return text[:length]
    if os.path.isfile(os.path.join(folder, "change.md")):
        out["intent"] = cut((spec_section(read_spec(os.path.join(folder, "change.md")), "Intent") or {}).get("prose"))
    if os.path.isfile(os.path.join(folder, "VISION.md")):  # the whole vision as the change would have it
        for section in read_spec(os.path.join(folder, "VISION.md"))["sections"]:
            text = " · ".join([section["prose"].strip()] * bool(section["prose"].strip()) + [b["name"] for b in section["blocks"]])
            out["vision"].append({"name": cut(section["name"], DETAIL_NAME), "text": cut(text)})
    for path in sorted(glob.glob(os.path.join(folder, "specs", "*.md"))):
        cap = os.path.basename(path)[:-3]
        for op, blocks in delta_operations(read_spec(path)).items():
            shortened.extend(True for b in blocks if len(b["children"]) > DETAIL_MAX)
            if cap == "personas":  # a persona is bullets, not a requirement: its own list
                out["personas"] += [{"id": b["id"], "op": op, "name": cut(b["name"], DETAIL_NAME), "text": cut(" · ".join(f"{x['key']}: {x['value']}" for x in b["bullets"] if x["key"] != "base"))} for b in blocks]
                continue
            out["requirements"] += [{"id": f"{cap}#{b['id']}", "op": op, "name": cut(b["name"], DETAIL_NAME), "text": cut(b["prose"] or bullet_value(b, "REASON")),
                                     "scenarios": [cut(c["name"], DETAIL_NAME) for c in b["children"]][:DETAIL_MAX]} for b in blocks]
    if os.path.isfile(os.path.join(folder, "plan.md")):
        blocks = spec_blocks(read_spec(os.path.join(folder, "plan.md")), "Technical Decisions")
        out["decisions"] = [{"id": b["id"], "name": cut(b["name"], DETAIL_NAME), "why": cut(bullet_value(b, "why"))} for b in blocks]
    rows = lambda: sum(len(v) for v in out.values() if isinstance(v, list))
    total = rows()
    out = {k: v[:DETAIL_MAX] if isinstance(v, list) else v for k, v in out.items()}
    size = lambda: len(json.dumps(out, ensure_ascii=False).encode())
    for r in out["requirements"]:  # too big to be written: the scenarios go first, then the texts
        if size() <= DETAIL_BYTES:
            break
        shortened.extend([True] if r["scenarios"] else [])
        r["scenarios"] = []
    for length in (200, 0):
        if size() > DETAIL_BYTES:
            for row in out["vision"] + out["requirements"] + out["personas"] + out["decisions"]:
                for key in ("text", "why"):
                    if key in row:
                        row[key] = cut(row[key], length)
    while size() > DETAIL_BYTES:  # still too big: the last rows of the longer list go
        max(out["decisions"], out["requirements"], out["personas"], key=len).pop()
    if total > rows():
        out["omitted"] = total - rows()  # the page says it shows a part only
    if shortened:
        out["shortened"] = True
    return out


def open_changes(root):
    return [change_summary(root, cid) for cid in change_dirs(root)]


def open_deltas(root, capability, exclude=""):
    """The parsed deltas of the other open changes on one capability, read from disk."""
    out = []
    for cid in change_dirs(root):
        path = os.path.join(root, "changes", cid, "specs", capability + ".md")
        if cid != exclude and os.path.isfile(path):
            out.append(read_spec(path))
    return out


def next_requirement_id(root, capability):
    path = os.path.join(root, "wiki", capability + ".md")
    return next_ids(read_spec(path) if os.path.isfile(path) else None, open_deltas(root, capability))


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def write_text(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _on_default(root, path):
    """The text of `path` on the default branch, None when it is not there."""
    git = lambda *args: subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    ref = next((r for r in ("origin/main", "origin/master", "main", "master") if not git("rev-parse", "--verify", "-q", r).returncode), None)
    shown = git("show", f"{ref}:{path}") if ref else None
    return shown.stdout if shown and not shown.returncode else None


def _block_text(block):
    return [l for l in block["text"].strip().splitlines() if not BASE_RE.match(l)] + [l for child in block["children"] for l in _block_text(child)]


def _kept_bases(root, cid, path, rewritten):
    """{id: base} of the delta blocks the default branch's copy of `path` (a spec file of the change) already stamped. `rewritten`: a block whose text is no longer
    that copy's is not kept (`need` wrote it against the current wiki)."""
    there = _on_default(root, f"changes/{cid}/specs/{os.path.basename(path)}")
    if there is None:
        return {}
    blocks = lambda text: {b["id"]: b for op in ("MODIFIED", "REMOVED") for b in delta_operations(parse_spec(text))[op]}
    now = blocks(read_text(path))
    return {rid: base for rid, b in blocks(there).items() if rid in now and (base := bullet_value(b, "base")) and not (rewritten and _block_text(b) != _block_text(now[rid]))}


def stale_bases(root, cid, rewritten=False):
    """`base-changed` for each block whose kept base (`_kept_bases`) is no longer the default branch's wiki requirement: another change moved it under this one."""
    out = []
    for path in sorted(glob.glob(os.path.join(root, "changes", cid, "specs", "*.md"))):
        cap = os.path.basename(path)[:-3]
        kept = _kept_bases(root, cid, path, rewritten)
        wiki = _on_default(root, f"wiki/{cap}.md") if kept else None
        now = wiki_requirements(parse_spec(wiki), "Persona" if cap == "personas" else "Requirement") if wiki else {}
        out += [problem("base-changed", capability=cap, requirement=rid, hint="another change moved it under this one: rewrite the block against the current wiki" if rewritten else
                        "another change moved it under this one: `run needs <run> --workflow need`")
                for rid, base in kept.items() if rid not in now or fingerprint(now[rid]) != base]
    return out


def change_stamp(root, cid, rewritten=False):
    """Write the `- base:` lines of every spec file of the change: the only writer of them. A block the default branch's delta already stamped keeps that base
    (`rewritten`: only while its text is unchanged), the others take the current wiki's. Returns the files rewritten."""
    wrote = []
    for path in sorted(glob.glob(os.path.join(root, "changes", cid, "specs", "*.md"))):
        cap = os.path.basename(path)[:-3]
        wiki_path = os.path.join(root, "wiki", cap + ".md")
        kind = "Persona" if cap == "personas" else "Requirement"
        wiki = read_spec(wiki_path) if os.path.isfile(wiki_path) else None
        old = read_text(path)
        new = stamp_base(old, wiki, kind, _kept_bases(root, cid, path, rewritten))
        if new != old:
            write_text(path, new)
            wrote.append(os.path.relpath(path, root))
    return wrote


def change_changed(root, cid):
    """The scenarios of the change's ADDED and MODIFIED requirements: `changed` [{id, text}] those the wiki does not hold as written, `unchanged` the ids restated as they are
    (a MODIFIED block repeats the whole requirement). A requirement whose statement changed is listed in `statements`."""
    changed, unchanged, statements = [], [], []
    flat = lambda block: " ".join(block["text"].split())
    for path in sorted(glob.glob(os.path.join(root, "changes", cid, "specs", "*.md"))):
        cap = os.path.basename(path)[:-3]
        if cap == "personas":
            continue
        wiki_path = os.path.join(root, "wiki", cap + ".md")
        held = wiki_requirements(read_spec(wiki_path)) if os.path.isfile(wiki_path) else {}
        ops = delta_operations(read_spec(path))
        for block in ops["ADDED"] + ops["MODIFIED"]:
            old = held.get(block["id"])
            before = {c["id"]: flat(c) for c in (old or {}).get("children", [])}
            if not old or " ".join(old["prose"].split()) != " ".join(block["prose"].split()):
                statements.append({"id": f"{cap}#{block['id']}", "text": block["prose"].strip()})
            for child in block["children"]:
                if child["type"] != "Scenario":
                    continue
                if before.get(child["id"]) == flat(child):
                    unchanged.append(f"{cap}#{child['id']}")
                else:
                    changed.append({"id": f"{cap}#{child['id']}", "text": child["text"].strip()})
    return {"changed": changed, "unchanged": unchanged, "statements": statements}


def change_merge(root, cid, dry_run=False):
    """Apply the change's deltas to the wiki: each capability file merged (or created), `personas.md`, `VISION.md` replaced, then `changes/<ID>/` removed. Nothing is written when any
    delta is refused (a `base` that moved, an id that does not resolve): `{"ok": False, "problems": …}`. Returns the paths written and removed."""
    folder = os.path.join(root, "changes", cid)
    if not os.path.isdir(folder):
        return {"ok": False, "reason": "change-not-found", "id": cid}
    writes, problems = {}, []
    for path in sorted(glob.glob(os.path.join(folder, "specs", "*.md"))):
        cap = os.path.basename(path)[:-3]
        wiki_path = os.path.join(root, "wiki", cap + ".md")
        kind = "Persona" if cap == "personas" else "Requirement"
        old = read_text(wiki_path) if os.path.isfile(wiki_path) else None
        new, found = apply_delta(old, read_text(path), kind)
        problems += [dict(p, capability=cap) for p in found]
        if not found:
            writes[os.path.relpath(wiki_path, root)] = new
    vision = os.path.join(folder, "VISION.md")
    if os.path.isfile(vision):
        found = vision_problems(read_spec(vision))
        problems += [dict(p, capability="VISION") for p in found]
        if not found:
            writes["wiki/VISION.md"] = read_text(vision)
    if problems:
        return {"ok": False, "reason": "merge-refused", "problems": problems}
    if not dry_run:
        for rel, text in writes.items():
            write_text(os.path.join(root, rel), text)
        shutil.rmtree(folder)
    return {"ok": True, "id": cid, "written": sorted(writes), "removed": f"changes/{cid}", "dry_run": dry_run}


def gate_mode(state):
    """The project's gate mode from the parsed `.pilot/state.json`: `always` (default), `smart` or `never`; the v13 `gate.build` is read too, `features` meaning `always`."""
    gate = (state or {}).get("gate")
    if isinstance(gate, dict):
        gate = gate.get("build")
    return "always" if gate in (None, "features") else gate if gate in GATE_MODES else "always"


def run_gate_mode(record, state):
    """The gate mode of a run: its own (`data.gate`, set at start) else the project's."""
    mode = ((record or {}).get("data") or {}).get("gate")
    return mode if mode in GATE_MODES else gate_mode(state)


def spawn_decision(mode, important):
    """Whether the caller opens the needed workflow's skill without asking (`auto`) or asks first (`ask`): `never` never asks, `always` always, `smart` only when what is launched `important`ly asks for a human."""
    return "auto" if mode == "never" or (mode == "smart" and not important) else "ask"


def critical_paths_of(state):
    value = (state or {}).get("critical_paths") or []
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def ticket_schedule(tickets, done=(), failed=(), claimed=()):
    """What the parent of a build does next, from the plan's tickets and what is known of each: `launch` (every dependency done, not claimed, not done), `done`, `running` (claimed),
    `waiting` {ticket: the dependencies still open}, `blocked` {ticket: the failed or blocked dependency} (the block propagates; independent branches go on), `failed`.
    A ticket with `done: legacy` counts as done."""
    done = set(done) | {t["id"] for t in tickets if t["done"] == "legacy"}
    failed, claimed = set(failed), set(claimed)
    by_id = {t["id"]: t for t in tickets}
    blocked, changed = {}, True
    while changed:
        changed = False
        for t in tickets:
            if t["id"] in done or t["id"] in blocked or t["id"] in failed:
                continue
            bad = next((d for d in t["depends_on"] if d in failed or d in blocked), None)
            if bad:
                blocked[t["id"]] = bad
                changed = True
    launch, waiting, running = [], {}, []
    for t in tickets:
        tid = t["id"]
        if tid in done or tid in failed or tid in blocked:
            continue
        if tid in claimed:
            running.append(tid)
            continue
        open_deps = [d for d in t["depends_on"] if d not in done and d in by_id]
        if open_deps:
            waiting[tid] = open_deps
        else:
            launch.append(tid)
    return {"launch": launch, "running": running, "waiting": waiting, "blocked": blocked, "failed": sorted(failed), "done": sorted(done & set(by_id)),
            "complete": all(t["id"] in done for t in tickets)}


def git_ticket_states(root, cid, tickets):
    """({done ids}, {claimed ids}) read from the git remote: a ticket is done once `origin/ticket/<ID>/<TCK>` is merged into `origin/change/<ID>`, claimed while its claim exists
    (the claim document of the mirror, else the branch `pilot-claim/ticket/<ID>/<TCK>`)."""
    done, claimed = set(), set()
    mirror = (claim_mirror(root) or {}) if claims_in_db(root) else None
    refs = set(_git(root, "for-each-ref", "--format=%(refname)", "refs/remotes/origin").split())
    change_ref = f"refs/remotes/origin/change/{cid}"
    for t in tickets:
        branch = f"refs/remotes/origin/ticket/{cid}/{t['id']}"
        if (f"ticket/{cid}/{t['id']}" in mirror) if mirror is not None else (f"refs/remotes/origin/{CLAIM_TICKET % (cid, t['id'])}" in refs):
            claimed.add(t["id"])
        if branch in refs and change_ref in refs and subprocess.run(["git", "merge-base", "--is-ancestor", branch, change_ref], cwd=root).returncode == 0:
            done.add(t["id"])
            claimed.discard(t["id"])
    return done, claimed


def verified_update(root, keys, meta, today=None):
    """Record the requirements (`capability#R<n>`) a recette verified: one entry each, its fingerprint the current block's; entries whose requirement no longer exists are dropped.
    `meta` has `app_version`, `by`, `executor`, `persona`, `run`. Written canonically to `wiki/verified.json`, the only writer of it."""
    path = os.path.join(root, "wiki", "verified.json")
    data = json.loads(read_text(path)) if os.path.isfile(path) else {"version": 1, "verified": {}}
    specs = wiki_specs(root)
    entries = {k: e for k, e in data["verified"].items() if k.split("#")[0] in specs and k.split("#")[1] in wiki_requirements(specs[k.split("#")[0]])}
    missing = []
    for key in keys:
        cap, _, rid = key.partition("#")
        block = wiki_requirements(specs[cap]).get(rid) if cap in specs else None
        if block is None:
            missing.append(key)
            continue
        entries[key] = {"fingerprint": fingerprint(block), "app_version": meta["app_version"], "date": today or datetime.date.today().isoformat(), "by": meta["by"],
                        "executor": meta["executor"], "persona": meta.get("persona"), "run": meta["run"]}
    if missing:
        return {"ok": False, "reason": "requirement-not-found", "keys": missing}
    text = verified_dump({"version": 1, "verified": entries})
    problems = verified_problems(text, specs)
    if problems:
        return {"ok": False, "reason": "invalid-entry", "problems": problems}
    write_text(path, text)
    return {"ok": True, "file": "wiki/verified.json", "recorded": sorted(keys), "total": len(entries)}


def unverified_requirements(root, capability):
    """The requirements of a capability with no `verified.json` entry for their current fingerprint, in order."""
    specs = wiki_specs(root)
    path = os.path.join(root, "wiki", "verified.json")
    entries = json.loads(read_text(path))["verified"] if os.path.isfile(path) else {}
    return [f"{capability}#{rid}" for rid, b in wiki_requirements(specs[capability]).items() if not is_verified(entries.get(f"{capability}#{rid}"), b)] if capability in specs else []
