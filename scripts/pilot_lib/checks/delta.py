"""The delta of a change against the wiki."""
import re
from .core import problem
from .grammar import BASE_RE, REQ_ID, bullet_value, capability_problems, entry_words, filler_scenario_problems, fingerprint, growth_problem, parse_spec, persona_block_problems, requirement_problems, spec_formats, spec_section


# -- the delta ---------------------------------------------------------------------------------------------
def delta_operations(doc):
    """{"ADDED": [Block], "MODIFIED": [...], "REMOVED": [...]} from the `## <OP> Requirements` sections of a delta file."""
    out = {op: [] for op in spec_formats()["operations"]}
    for section in doc["sections"]:
        m = re.fullmatch(r"(ADDED|MODIFIED|REMOVED) (?:Requirements|Personas)", section["name"])
        if m:
            out[m.group(1)] += section["blocks"]
    return out


def wiki_requirements(doc, kind="Requirement"):
    """{id: Block} of the blocks of that type (`Requirement`, `Persona`) in a wiki file."""
    return {b["id"]: b for s in doc["sections"] for b in s["blocks"] if b["type"] == kind}


def delta_problems(delta, wiki=None, flow=False, require_base=False, kind="Requirement"):
    """A `changes/<ID>/specs/<capability>.md` against the wiki file of the capability (None when the capability is new): ADDED ids absent, MODIFIED / REMOVED ids present,
    the grammar of every ADDED / MODIFIED block, a REASON on each REMOVED, at least one block, no id twice; with `require_base`, each MODIFIED / REMOVED carries the current `base`."""
    out, ops = [], delta_operations(delta)
    noun = "Personas" if kind == "Persona" else "Requirements"
    other = [s["name"] for s in delta["sections"] if not re.fullmatch(r"(ADDED|MODIFIED|REMOVED) " + noun, s["name"]) and not (kind == "Requirement" and s["name"] == "Purpose" and wiki is None)]
    out += [problem("unknown-section", section=n) for n in other]
    if not any(ops.values()):
        out.append(problem("empty-delta"))
    existing = wiki_requirements(wiki, kind) if wiki else {}
    if wiki is None and kind == "Requirement":  # a new capability: the delta carries its front matter and Purpose, and adds only
        out += [p for p in capability_problems({"front": delta["front"], "sections": [s for s in delta["sections"] if s["name"] == "Purpose"]}) if p["code"] in ("missing-frontmatter", "bad-id", "bad-kind", "missing-purpose")]
    if wiki is None and kind == "Persona":  # `wiki/personas.md` does not exist yet: the delta carries its front matter and adds only
        out += [problem("missing-frontmatter", key=k) for k in ("id", "title", "description") if not delta["front"].get(k)]
        if delta["front"].get("id") not in (None, "personas"):
            out.append(problem("id-not-file-name", id=delta["front"]["id"], file="personas"))
    seen = set()
    for op, blocks in ops.items():
        for b in blocks:
            tag = {"operation": op, "requirement": b["id"]}
            if b["type"] != kind:
                out.append(problem("unknown-block", **tag, block=b["type"]))
                continue
            if b["id"] in seen:
                out.append(problem("duplicate-requirement-id", **tag))
            seen.add(b["id"])
            if op == "ADDED":
                if b["id"] in existing:
                    out.append(problem("added-id-exists", **tag))
                out += [dict(p, operation=op) for p in (requirement_problems(b, flow) + filler_scenario_problems(b) if kind == "Requirement" else persona_block_problems(b))]
                continue
            if wiki is None:
                out.append(problem("capability-not-found", **tag))
            elif b["id"] not in existing:
                out.append(problem("requirement-not-found", **tag))
            if op == "MODIFIED":
                out += [dict(p, operation=op) for p in (requirement_problems(b, flow) + filler_scenario_problems(b) if kind == "Requirement" else persona_block_problems(b))]
            elif not (bullet_value(b, "REASON") or "").strip():
                out.append(problem("removed-without-reason", **tag))
            if require_base:
                base = bullet_value(b, "base")
                if base is None:
                    out.append(problem("base-missing", **tag))
                elif b["id"] in existing and base != fingerprint(existing[b["id"]]):
                    out.append(problem("base-changed", **tag))
    if kind == "Requirement":
        old = sum(len(b["text"].split()) for op in ("MODIFIED", "REMOVED") for b in ops[op] if b["id"] in existing)
        new = sum(len(b["text"].split()) for op in ("ADDED", "MODIFIED") for b in ops[op])
        before = entry_words(wiki)
        out += growth_problem("capability-too-long", before - old + new, before, spec_formats()["limits"]["wiki_entry_words"])
    return out


def next_ids(wiki, deltas=(), prefix="R"):
    """The next free requirement id of a capability: after the wiki's and those of the open deltas (parsed delta docs)."""
    used = [int(b["id"][1:]) for b in wiki_requirements(wiki).values() if REQ_ID.fullmatch(b["id"])] if wiki else []
    for d in deltas:
        used += [int(b["id"][1:]) for blocks in delta_operations(d).values() for b in blocks if REQ_ID.fullmatch(b["id"])]
    return "%s%d" % (prefix, max(used, default=0) + 1)


def _replace_lines(text, block, new_text):
    """`text` with the lines of `block` (found by its heading line) replaced by `new_text` (None removes them)."""
    lines = text.splitlines(keepends=True)
    start = block["line"] - 1
    end = start + block["text"].count("\n")
    return "".join(lines[:start]) + (new_text if new_text is not None else "") + "".join(lines[end:])


def stamp_base(delta_text, wiki, kind="Requirement", kept=None):
    """The delta's text with the `- base: <fingerprint>` line written under each MODIFIED / REMOVED heading (replacing a previous one), from the current wiki. `kept` {id: base} are written as given. Written by code, never by the agent."""
    doc = parse_spec(delta_text)
    existing = wiki_requirements(wiki, kind) if wiki else {}
    kept = kept or {}
    todo = [b for op in ("MODIFIED", "REMOVED") for b in delta_operations(doc)[op] if b["id"] in existing or b["id"] in kept]
    for b in sorted(todo, key=lambda x: -x["line"]):  # bottom first: the line numbers above stay valid
        body = [l for l in b["text"].splitlines() if not BASE_RE.match(l)]
        head = [body[0], "- base: " + (kept.get(b["id"]) or fingerprint(existing[b["id"]]))]
        delta_text = _replace_lines(delta_text, b, "\n".join(head + body[1:]) + "\n")
    return delta_text


def new_capability_text(delta_text):
    """The wiki file of a new capability: the delta's front matter and Purpose, its ADDED blocks as `## Requirements`."""
    delta = parse_spec(delta_text)
    front = "---\n" + delta["front_raw"].strip("\n") + "\n---\n"
    purpose = spec_section(delta, "Purpose")
    parts = [front, "## Purpose\n" + (purpose["prose"].strip("\n") + "\n" if purpose else ""), "## Requirements\n"]
    parts += [b["text"].rstrip("\n") + "\n" for b in delta_operations(delta)["ADDED"]]
    return "\n".join(parts)


def new_personas_text(delta_text):
    """`wiki/personas.md` when none exists: the delta's front matter and its ADDED personas as `## Personas`."""
    delta = parse_spec(delta_text)
    front = "---\n" + delta["front_raw"].strip("\n") + "\n---\n"
    return "\n".join([front, "## Personas\n"] + [b["text"].rstrip("\n") + "\n" for b in delta_operations(delta)["ADDED"]])


def apply_delta(wiki_text, delta_text, kind="Requirement"):
    """(new wiki text, problems): ADDED blocks appended to `## Requirements`, MODIFIED replaced, REMOVED deleted, the `base` fingerprints checked against `wiki_text` (`base-changed`
    refuses the merge). `wiki_text` None is a new capability (`new_capability_text`) or the first personas (`new_personas_text`)."""
    delta = parse_spec(delta_text)
    if wiki_text is None:
        problems = delta_problems(delta, None, kind=kind)
        return ((new_capability_text if kind == "Requirement" else new_personas_text)(delta_text) if not problems else None), problems
    wiki = parse_spec(wiki_text)
    flow = wiki["front"].get("kind") == "flow"
    problems = delta_problems(delta, wiki, flow=flow, require_base=True, kind=kind)
    if problems:
        return wiki_text, problems
    ops, existing = delta_operations(delta), wiki_requirements(wiki, kind)
    text = wiki_text
    for op in ("REMOVED", "MODIFIED"):
        for d in sorted(ops[op], key=lambda x: -existing[x["id"]]["line"]):
            cur = parse_spec(text)
            block = wiki_requirements(cur, kind)[d["id"]]
            if op == "REMOVED":
                text = _replace_lines(text, block, None)
            else:
                body = [l for l in d["text"].splitlines() if not BASE_RE.match(l)]
                text = _replace_lines(text, block, "\n".join(body).rstrip("\n") + "\n\n")
    if ops["ADDED"]:
        cur = parse_spec(text)
        section = spec_section(cur, "Personas" if kind == "Persona" else "Requirements")
        added = "\n".join("\n".join(l for l in b["text"].splitlines()).rstrip("\n") + "\n" for b in ops["ADDED"])
        lines = text.splitlines(keepends=True)
        last = max([section["line"]] + [b["line"] + b["text"].count("\n") - 1 for b in section["blocks"]])
        end = last
        text = "".join(lines[:end]).rstrip("\n") + "\n\n" + added + "".join(lines[end:])
    return re.sub(r"\n{3,}", "\n\n", text).rstrip("\n") + "\n", []
