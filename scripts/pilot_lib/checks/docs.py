"""Guidelines, runbooks, overview, vision and the verified record."""
import json
import os
import re
from .core import DATE_RE, problem
from .lexical import WHOLE_PROJECT_TERMS
from .grammar import KEBAB, REQ_ID, _norm, ambiguous_in, as_list, bullet_value, entry_words, fingerprint, growth_problem, history_reference_problems, spec_blocks, spec_formats, spec_section, unchanged_blocks
from .delta import wiki_requirements


# -- guidelines, runbooks, overview, vision, verified record -------------------------------------------------
def applies_to_problems(front, app_path=None):
    """The `applies_to` of a guideline or a component: globs, inside its app for one app's entry."""
    globs = as_list(front.get("applies_to"))
    out = [problem("missing-frontmatter", key="applies_to")] if not globs else []
    out += [problem("applies-to-not-a-glob", glob=g) for g in globs if g.strip().lower() in WHOLE_PROJECT_TERMS]  # a scope word (`project`) names no file: `**` binds the whole repository
    if app_path:
        out += [problem("applies-to-outside-app", glob=g, app=app_path) for g in globs if not (g == app_path or g.startswith(app_path.rstrip("/") + "/"))]
    return out


def guideline_problems(doc, stem=None, app_path=None, rule_by=None):
    """`architecture/guidelines/<topic>.md` (or an app's): a guideline has `applies_to` globs and decisions with a `why`, rules each `by: rule|judgment`; a runbook has steps (and rollbacks); a component says when to use it and the steps to create one, with `applies_to` and optional rules."""
    out, front = [], doc["front"]
    if not front.get("id"):
        out.append(problem("missing-frontmatter", key="id"))
    elif stem is not None and front["id"] != stem:
        out.append(problem("id-not-file-name", id=front["id"], file=stem))
    elif not KEBAB.fullmatch(front["id"]):
        out.append(problem("bad-id", id=front["id"]))
    for key in ("title", "description"):
        if not front.get(key):
            out.append(problem("missing-frontmatter", key=key))
    kind = front.get("kind")
    if kind not in spec_formats()["guideline_kinds"]:
        out.append(problem("bad-kind", value=kind))
        return out
    if kind == "component":
        out += applies_to_problems(front, app_path)
        if not (spec_section(doc, "Use when") or {}).get("prose", "").strip():
            out.append(problem("missing-section", section="Use when"))
        steps = spec_blocks(doc, "Steps", "Step")
        if not steps:
            out.append(problem("no-step"))
        for b in steps:
            if not (bullet_value(b, "do") or "").strip():
                out.append(problem("missing-field", id=b["id"], field="do"))
        for b in spec_blocks(doc, "Rules", "Rule"):
            if bullet_value(b, "by") not in spec_formats()["rule_by"]:
                out.append(problem("rule-without-by", id=b["id"], value=bullet_value(b, "by")))
        out += [problem("ambiguous-word", id=b["id"], word=w) for b in spec_blocks(doc, "Rules", "Rule") for w in ambiguous_in([b["name"], b["prose"]])]
        for letter, got in (("S", [b["id"] for b in steps]), ("R", [b["id"] for b in spec_blocks(doc, "Rules", "Rule")])):
            out += [problem("bad-block-id", id=i) for i in got if not re.fullmatch(letter + r"\d+", i)]
            out += [problem("duplicate-id", id=i) for i in sorted({i for i in got if got.count(i) > 1})]
    elif kind == "guideline":
        out += applies_to_problems(front, app_path)
        decisions = spec_blocks(doc, "Decisions", "Decision")
        if not decisions:
            out.append(problem("no-decision"))
        ids = {"D": [], "R": [], "A": []}
        for b in decisions:
            ids["D"].append(b["id"])
            if not (bullet_value(b, "why") or "").strip():
                out.append(problem("decision-without-why", id=b["id"]))
        rules = spec_blocks(doc, "Rules", "Rule")
        for b in rules:
            ids["R"].append(b["id"])
            if bullet_value(b, "by") not in spec_formats()["rule_by"]:
                out.append(problem("rule-without-by", id=b["id"], value=bullet_value(b, "by")))
        for b in spec_blocks(doc, "Rejected", "Rejected"):
            ids["A"].append(b["id"])
            if not (bullet_value(b, "why") or "").strip():
                out.append(problem("rejected-without-why", id=b["id"]))
        for letter, got in ids.items():
            out += [problem("bad-block-id", id=i) for i in got if not re.fullmatch(letter + r"\d+", i)]
            out += [problem("duplicate-id", id=i) for i in sorted({i for i in got if got.count(i) > 1})]
        out += [problem("ambiguous-word", id=b["id"], word=w) for b in rules for w in ambiguous_in([b["name"], b["prose"]])]
    else:
        steps = spec_blocks(doc, "Steps", "Step")
        if not steps:
            out.append(problem("no-step"))
        for letter, blocks, keys in (("S", steps, ("do",)), ("B", spec_blocks(doc, "Rollback", "Rollback"), ("do",))):
            seen = set()
            for b in blocks:
                if not re.fullmatch(letter + r"\d+", b["id"]):
                    out.append(problem("bad-block-id", id=b["id"]))
                if b["id"] in seen:
                    out.append(problem("duplicate-id", id=b["id"]))
                seen.add(b["id"])
                out += [problem("missing-field", id=b["id"], field=k) for k in keys if not (bullet_value(b, k) or "").strip()]
    return out


def fresh_entry_problems(doc, before=None):
    """What an entry a run writes or changes must not carry, though an existing one may (`guideline_problems` validates both): a filler `expect`, a `#<number>` of a pull request or an issue, a step whose `do` is over `spec.limits.step_words` words (split it into steps).
    With `before` (the entry as the default branch has it), a block the run left as it was is not judged: editing one rule of an old entry does not make the run clean the rest."""
    filler, same = spec_formats()["filler"]["expect"], unchanged_blocks(before)
    new = lambda b: ("block", b["id"], fingerprint(b)) not in same  # noqa: E731
    out = [problem("filler-expect", id=b["id"]) for b in spec_blocks(doc, "Steps", "Step") if new(b) and _norm(bullet_value(b, "expect")) in filler]
    limit = spec_formats()["limits"]["step_words"]
    for b in (x for x in spec_blocks(doc, "Steps", "Step") + spec_blocks(doc, "Rollback", "Rollback") if new(x)):
        words = len((bullet_value(b, "do") or "").split())
        if words > limit:
            out.append(problem("step-too-long", id=b["id"], words=words, limit=limit))
    out += growth_problem("entry-too-long", entry_words(doc), entry_words(before), spec_formats()["limits"]["guideline_entry_words"])
    return out + history_reference_problems(doc, before)


def rule_refs(doc):
    """The `<guideline>#R<n>` references of the `by: rule` rules of a guideline: what a project's lint rule or test must cite."""
    gid = doc["front"].get("id", "")
    return [f"{gid}#{b['id']}" for b in spec_blocks(doc, "Rules", "Rule") if bullet_value(b, "by") == "rule"]


def overview_problems(doc, root=None):
    """`architecture/OVERVIEW.md`: `### App:` blocks (purpose, stack, path) and `### Link:` blocks (from, to, how)."""
    out, front = [], doc["front"]
    for key in ("id", "title", "description"):
        if not front.get(key):
            out.append(problem("missing-frontmatter", key=key))
    apps = spec_blocks(doc, "Apps", "App")
    if not apps:
        out.append(problem("no-app"))
    names = [b["id"] for b in apps]
    out += [problem("bad-app-id", id=n) for n in names if not KEBAB.fullmatch(n)]
    out += [problem("duplicate-app-id", id=n) for n in sorted({n for n in names if names.count(n) > 1})]
    for b in apps:
        for key in ("purpose", "stack", "path"):
            if not (bullet_value(b, key) or "").strip():
                out.append(problem("missing-field", id=b["id"], field=key))
        path = bullet_value(b, "path")
        if root is not None and path and not os.path.exists(os.path.join(root, path)):
            out.append(problem("app-path-not-found", id=b["id"], path=path))
    for b in spec_blocks(doc, "Links", "Link"):
        for key in ("from", "to"):
            if bullet_value(b, key) not in names:
                out.append(problem("link-unknown-app", id=b["id"], field=key, value=bullet_value(b, key)))
        if not (bullet_value(b, "how") or "").strip():
            out.append(problem("missing-field", id=b["id"], field="how"))
    return out


def vision_problems(doc):
    out, front = [], doc["front"]
    for key in ("id", "title", "description"):
        if not front.get(key):
            out.append(problem("missing-frontmatter", key=key))
    for name in ("Problem", "Value", "Non-goals"):
        s = spec_section(doc, name)
        if s is None or not (s["prose"].strip() or s["blocks"]):
            out.append(problem("missing-section" if s is None else "empty-section", section=name))
    principles = spec_blocks(doc, "Principles", "Principle")
    ids = [b["id"] for b in principles]
    out += [problem("bad-block-id", id=i) for i in ids if not re.fullmatch(r"G\d+", i)]
    out += [problem("duplicate-id", id=i) for i in sorted({i for i in ids if ids.count(i) > 1})]
    out += [problem("ambiguous-word", id=b["id"], word=w) for b in principles for w in ambiguous_in([b["name"], b["prose"]])]
    return out


FP_RE = re.compile(r"sha256:[0-9a-f]{64}")


def verified_dump(data):
    """The canonical text of `wiki/verified.json`: sorted keys, two-space indent, one entry per block, a trailing newline."""
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def verified_problems(text, wiki=None):
    """`wiki/verified.json` (JSON text): version, entries keyed `<capability>#R<n>` that exist in `wiki` ({capability: parsed}), valid fields, canonical text."""
    try:
        data = json.loads(text)
    except ValueError:
        return [problem("not-json")]
    out = []
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("verified"), dict):
        return [problem("bad-shape")]
    if text != verified_dump(data):
        out.append(problem("not-canonical"))
    for key, e in data["verified"].items():
        tag = {"key": key}
        cap, _, rid = key.partition("#")
        if not REQ_ID.fullmatch(rid):
            out.append(problem("bad-key", **tag))
        elif wiki is not None and (cap not in wiki or key[len(cap) + 1:] not in wiki_requirements(wiki[cap])):
            out.append(problem("requirement-not-found", **tag))
        if not isinstance(e, dict):
            out.append(problem("bad-entry", **tag))
            continue
        if not FP_RE.fullmatch(str(e.get("fingerprint", ""))):
            out.append(problem("bad-fingerprint", **tag))
        if not DATE_RE.match(str(e.get("date", ""))):
            out.append(problem("not-a-date", **tag))
        for field in ("by", "app_version", "run"):
            if not str(e.get(field, "")).strip():
                out.append(problem("missing-field", **tag, field=field))
        if e.get("executor") not in spec_formats()["executors"]:
            out.append(problem("bad-executor", **tag, value=e.get("executor")))
        persona = e.get("persona")
        if persona is not None and not re.fullmatch(r"P\d+", str(persona)):
            out.append(problem("bad-persona", **tag))
    return out


def is_verified(entry, block):
    """A requirement is verified when its record exists and its fingerprint is the current block's."""
    return bool(entry) and entry.get("fingerprint") == fingerprint(block)
