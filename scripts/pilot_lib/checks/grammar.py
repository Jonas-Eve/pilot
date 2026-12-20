"""The v14 spec grammar (docs/openspec-redesign.md §3)."""
import hashlib
import re
from .core import problem
from .validators import formats, split_front, words_ambiguous


# ---- v14 spec grammar (docs/openspec-redesign.md §3) -----------------------------------------------------
# One parser serves the wiki, the delta, the plan, the guidelines, the overview and the vision: headings carry blocks
# (`### Requirement: R4 name`, `#### Scenario: R4.1 name`, `### TCK-01 title`), bullets carry the data.

HEAD_RE = re.compile(r"^(#{2,4})\s+(.*?)\s*$")
TYPED_RE = re.compile(r"^([A-Z][A-Za-z]*):\s*(.*)$")
BOLD_RE = re.compile(r"^-\s+\*\*([A-Z]+)\*\*\s*(.*)$")
KEY_RE = re.compile(r"^-\s+([a-z_]+):[ \t]*(.*)$")
ITEM_RE = re.compile(r"^\s+-\s+(.*)$")
BASE_RE = re.compile(r"^\s*-\s*base:\s")
GRAMMAR = ("GIVEN", "WHEN", "THEN", "AND", "BY", "REASON")
REQ_ID = re.compile(r"R\d+")
SCN_ID = re.compile(r"R(\d+)\.\d+")
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SHALL_RE = re.compile(r"\b(SHALL|MUST)\b")


def spec_formats():
    return formats()["spec"]


def front_dict(raw):
    """The frontmatter as {key: value}: `key: value` lines, a trailing ` # comment` dropped, quotes removed."""
    out = {}
    for line in raw.splitlines():
        m = re.match(r"^([A-Za-z_]+)\s*:\s*(.*?)\s*$", line)
        if m:
            out[m.group(1)] = re.sub(r"\s+#.*$", "", m.group(2)).strip().strip('"')
    return out


def as_list(value):
    """A frontmatter or bullet value as a list: `[a, b]` or `a, b`; empty or `[]` is an empty list."""
    value = (value or "").strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [x.strip() for x in value.split(",") if x.strip()]


def parse_spec(text):
    """{"front", "front_raw", "sections": [{"name", "line", "prose", "blocks": [Block]}]}; a Block is {"level", "type", "id", "name", "line", "prose", "bullets", "children", "text"}.
    `bullets` are {"key", "value", "items", "bold"}: `- **BY** e2e` (grammar, bold) or `- key: value` with `  - item` lines under it."""
    front_raw, body = split_front(text)
    offset = text[: len(text) - len(body)].count("\n")
    lines = body.splitlines()
    sections, stack, current = [], [], None
    for number, line in enumerate(lines, 1 + offset):
        m = HEAD_RE.match(line)
        if m:
            level, title = len(m.group(1)), m.group(2)
            if level == 2:
                current = {"name": title, "line": number, "prose": "", "blocks": []}
                sections.append(current)
                stack = []
                continue
            if current is None:
                continue
            typed = TYPED_RE.match(title)
            kind, rest = (typed.group(1), typed.group(2)) if typed else ("", title)
            words = rest.split(None, 1)
            block = {"level": level, "type": kind, "id": words[0] if words else "", "name": words[1] if len(words) > 1 else "", "line": number,
                     "prose": "", "bullets": [], "children": [], "text": line + "\n"}
            while stack and stack[-1]["level"] >= level:
                stack.pop()
            for parent in stack:  # a child's heading is part of its parents' text
                parent["text"] += line + "\n"
            (stack[-1]["children"] if stack else current["blocks"]).append(block)
            stack.append(block)
            continue
        if current is None:
            continue
        for b in stack:
            b["text"] += line + "\n"
        target = stack[-1] if stack else None
        if target is None:
            current["prose"] += line + "\n"
            continue
        bold, key, item = BOLD_RE.match(line), KEY_RE.match(line), ITEM_RE.match(line)
        if bold:
            target["bullets"].append({"key": bold.group(1), "value": bold.group(2).strip(), "items": [], "bold": True})
        elif key:
            target["bullets"].append({"key": key.group(1), "value": key.group(2).strip(), "items": [], "bold": False})
        elif item and target["bullets"] and not target["bullets"][-1]["bold"]:
            target["bullets"][-1]["items"].append(item.group(1).strip())
        elif line.strip():
            target["prose"] += line + "\n"
    return {"front": front_dict(front_raw), "front_raw": front_raw, "sections": sections}


def read_spec(path):
    with open(path, encoding="utf-8") as handle:
        return parse_spec(handle.read())


def spec_section(doc, name):
    return next((s for s in doc["sections"] if s["name"] == name), None)


def spec_blocks(doc, section, kind=None):
    s = spec_section(doc, section)
    return [b for b in (s["blocks"] if s else []) if kind is None or b["type"] == kind]


def bullet(block, key):
    """The first bullet of a block with that key, or None."""
    return next((b for b in block["bullets"] if b["key"] == key), None)


def bullet_value(block, key):
    b = bullet(block, key)
    return b["value"] if b else None


def fingerprint(block):
    """`sha256:…` of a block's text (children included), whitespace-normalised, its `- base:` line left out: what a delta's `base` records and `verified.json` compares."""
    kept = [line for line in block["text"].splitlines() if not BASE_RE.match(line)]
    return "sha256:" + hashlib.sha256(" ".join(" ".join(kept).split()).encode("utf-8")).hexdigest()


def ambiguous_in(texts):
    return sorted({w for t in texts for w in words_ambiguous(t)})


def scenario_lines(block):
    """The grammar bullets of a scenario, in order: [(KEYWORD, text)]."""
    return [(b["key"], b["value"]) for b in block["bullets"] if b["bold"]]


def scenario_shape(lines, flow):
    """None when the GIVEN / WHEN / THEN lines are well formed, else a code. `AND` continues the previous line; a capability scenario has one WHEN, a flow may chain WHEN / THEN pairs."""
    words = [k for k, _ in lines if k in ("GIVEN", "WHEN", "THEN", "AND")]
    if not words or words[0] == "AND":
        return "scenario-shape"
    seq = [w for w in words if w != "AND"]
    i = 0
    while i < len(seq) and seq[i] == "GIVEN":
        i += 1
    pairs = 0
    while i < len(seq):
        if seq[i] != "WHEN":
            return "scenario-shape"
        i += 1
        if i >= len(seq) or seq[i] != "THEN":
            return "scenario-shape"
        while i < len(seq) and seq[i] == "THEN":
            i += 1
        pairs += 1
    if pairs == 0:
        return "scenario-shape"
    if pairs > 1 and not flow:
        return "scenario-several-when"
    return None


def _norm(text):
    return " ".join((text or "").lower().replace("\u2019", "'").split()).rstrip(".:;! ")


def filler_scenario_problems(req):
    """`generic-scenario` for each scenario of a requirement whose name or WHEN is a filler sentence (`spec.filler.scenario`): it says nothing the THEN does not, and hides which case the scenario is.
    `by-without-reason` for a scenario whose `BY` is in `spec.by_needs_reason` and that has no `- **REASON**` line saying what no test or human check can see."""
    out, filler = [], spec_formats()["filler"]["scenario"]
    for sc in (c for c in req["children"] if c["type"] == "Scenario"):
        lines = scenario_lines(sc)
        if any(k == "BY" and v in spec_formats()["by_needs_reason"] for k, v in lines) and not any(k == "REASON" and v.strip() for k, v in lines):
            out.append(problem("by-without-reason", requirement=req["id"], scenario=sc["id"]))
        whens = [v for k, v in scenario_lines(sc) if k == "WHEN"]
        if any(_norm(x) in filler for x in [sc["name"]] + whens):
            out.append(problem("generic-scenario", requirement=req["id"], scenario=sc["id"]))
        if any(_norm(v) in spec_formats()["filler"]["then"] for k, v in lines if k == "THEN"):
            out.append(problem("generic-result", requirement=req["id"], scenario=sc["id"]))
    return out


HISTORY_REF_RE = re.compile(r"(?<![\w&/#-])#\d{2,5}\b")
CODE_SPAN_RE = re.compile(r"`[^`\n]*`")


def entry_words(doc):
    """The words of an entry's sections: their prose and their blocks, front matter left out."""
    if doc is None:
        return 0
    return sum(len(s["prose"].split()) + sum(len(b["text"].split()) for b in s["blocks"]) for s in doc["sections"])


def growth_problem(code, words, before_words, limit, **extra):
    """`<code>` when an entry is over `limit` words and the run made it longer: an entry already over stays valid until it grows, and shrinking it is always allowed."""
    return [problem(code, words=words, limit=limit, **extra)] if words > limit and words > before_words else []


def capability_debt(doc):
    """What a wiki capability already holds that a run could no longer write: its generic scenarios, its `judgment` scenarios without a reason, its length over the ceiling."""
    out = [p for s in doc["sections"] for b in s["blocks"] if b["type"] == "Requirement" for p in filler_scenario_problems(b)]
    return out + growth_problem("capability-too-long", entry_words(doc), 0, spec_formats()["limits"]["wiki_entry_words"])


def unchanged_blocks(before):
    """The `(id, fingerprint)` of every block and the prose of every section of an entry as it was: what a rewrite did not touch."""
    if before is None:
        return set()
    return {("block", b["id"], fingerprint(b)) for s in before["sections"] for b in s["blocks"]} | {("prose", s["name"], s["prose"]) for s in before["sections"]}


def history_reference_problems(doc, before=None):
    """`history-reference` for each `#<number>` (a pull request or an issue) in a guideline or a runbook, code spans left out: who changed it and when lives in git, not in the rule. With `before` (the entry as it was), only what the rewrite changed."""
    out, same = [], unchanged_blocks(before)
    for section in doc["sections"]:
        for where, text, key in [(section["name"], section["prose"], ("prose", section["name"], section["prose"]))] + [(b["id"] or b["name"], b["text"], ("block", b["id"], fingerprint(b))) for b in section["blocks"]]:
            if key in same:
                continue
            refs = sorted(set(HISTORY_REF_RE.findall(CODE_SPAN_RE.sub("", text))))
            out += [problem("history-reference", at=where, ref=r) for r in refs]
    return out


def requirement_problems(req, flow=False, where=""):
    """The problems of one `### Requirement:` block (statement, scenarios, BY), each tagged with its id."""
    out, rid = [], req["id"]
    tag = {"requirement": rid, **({"entry": where} if where else {})}
    if not REQ_ID.fullmatch(rid):
        out.append(problem("bad-requirement-id", **tag))
    if not req["name"].strip():
        out.append(problem("requirement-without-name", **tag))
    if not SHALL_RE.search(req["prose"]):
        out.append(problem("requirement-without-shall", **tag))
    scenarios = [c for c in req["children"] if c["type"] == "Scenario"]
    if not scenarios:
        out.append(problem("requirement-without-scenario", **tag))
    seen = set()
    texts = [req["prose"]]
    for sc in scenarios:
        stag = {**tag, "scenario": sc["id"]}
        m = SCN_ID.fullmatch(sc["id"])
        if not m or (REQ_ID.fullmatch(rid) and m.group(1) != rid[1:]):
            out.append(problem("bad-scenario-id", **stag))
        if sc["id"] in seen:
            out.append(problem("duplicate-scenario-id", **stag))
        seen.add(sc["id"])
        code = scenario_shape(scenario_lines(sc), flow)
        if code:
            out.append(problem(code, **stag))
        by = [v for k, v in scenario_lines(sc) if k == "BY"]
        if len(by) != 1 or by[0] not in spec_formats()["by"]:
            out.append(problem("scenario-without-by" if not by else "bad-by", **stag, value=by[0] if by else None))
        texts += [v for _, v in scenario_lines(sc)] + [sc["name"]]
    out += [problem("ambiguous-word", **tag, word=w) for w in ambiguous_in(texts)]
    out += [problem("unknown-block", **tag, block=c["type"] + ":" + c["id"]) for c in req["children"] if c["type"] != "Scenario"]
    return out


def capability_problems(doc, stem=None, personas=None, capabilities=None):
    """A `wiki/<capability>.md` (or a flow): frontmatter, Purpose, unique requirements with their scenarios. `personas` and `capabilities` are the ids that exist."""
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
    if kind not in spec_formats()["capability_kinds"]:
        out.append(problem("bad-kind", value=kind))
    purpose = spec_section(doc, "Purpose")
    if purpose is None or not purpose["prose"].strip():
        out.append(problem("missing-purpose"))
    reqs = spec_section(doc, "Requirements")
    if reqs is None:
        out.append(problem("missing-section", section="Requirements"))
        blocks = []
    else:
        blocks = [b for b in reqs["blocks"]]
        out += [problem("unknown-block", block=b["type"] + ":" + b["id"]) for b in blocks if b["type"] != "Requirement"]
    seen = set()
    for req in (b for b in blocks if b["type"] == "Requirement"):
        if req["id"] in seen:
            out.append(problem("duplicate-requirement-id", requirement=req["id"]))
        seen.add(req["id"])
        out += requirement_problems(req, flow=kind == "flow")
    if personas is not None:
        out += [problem("persona-not-found", id=p) for p in as_list(front.get("personas")) if p not in personas]
    if kind == "flow":
        crossed = as_list(front.get("capabilities"))
        if not crossed:
            out.append(problem("flow-without-capabilities"))
        if capabilities is not None:
            out += [problem("capability-not-found", id=c) for c in crossed if c not in capabilities]
    return out


def persona_block_problems(b):
    out = []
    if not re.fullmatch(r"P\d+", b["id"]):
        out.append(problem("bad-persona-id", id=b["id"]))
    if not b["name"].strip():
        out.append(problem("persona-without-name", id=b["id"]))
    for key in ("ROLE", "CONSTRAINTS", "FRICTIONS"):
        if not (bullet_value(b, key) or "").strip():
            out.append(problem("missing-field", id=b["id"], field=key))
    out += [problem("unknown-field", id=b["id"], field=x["key"]) for x in b["bullets"] if x["key"] not in ("ROLE", "CONSTRAINTS", "FRICTIONS", "TEST")]
    out += [problem("ambiguous-word", id=b["id"], word=w) for w in ambiguous_in([x["value"] for x in b["bullets"]])]
    return out


def persona_problems(doc):
    """`wiki/personas.md`: `### Persona: P<n> <name>` blocks with ROLE, CONSTRAINTS, FRICTIONS (TEST optional); no scenario, no BY."""
    out, seen = [], set()
    out += [problem("missing-frontmatter", key=k) for k in ("id", "title", "description") if not doc["front"].get(k)]
    for section in doc["sections"]:
        for b in section["blocks"]:
            if b["type"] != "Persona":
                out.append(problem("unknown-block", block=b["type"] + ":" + b["id"]))
                continue
            if b["id"] in seen:
                out.append(problem("duplicate-persona-id", id=b["id"]))
            seen.add(b["id"])
            out += persona_block_problems(b)
    if not seen:
        out.append(problem("no-persona"))
    return out
