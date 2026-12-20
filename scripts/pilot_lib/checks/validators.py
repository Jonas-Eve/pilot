"""The formats: `formats.json`, the frontmatter, the markdown and JSON validators."""
import json
import os
import re
from ..paths import HERE
from .core import DATE_RE, XREF_RE, problem


def with_hints(problems):
    """The problems, each with the `hint` of `.pilot/formats.json` for its code (what to write instead) when it has one and none of its own."""
    hints = formats().get("hints", {})
    return [dict(p, hint=hints[p["code"]]) if p.get("code") in hints and "hint" not in p else p for p in problems]


# ---- formats -------------------------------------------------------------------------------------------
_FORMATS = {}


def formats(root="."):
    if "f" not in _FORMATS:
        here = HERE
        for path in (os.path.join(here, "formats.json"), os.path.join(here, os.pardir, "assets", "formats.json")):
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    _FORMATS["f"] = json.load(handle)
                break
        else:
            raise FileNotFoundError("formats.json")
    return _FORMATS["f"]


def split_front(text):
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    return (m.group(1), m.group(2)) if m else ("", text)


def front_value(front, dotted):
    """A key of a frontmatter block, `pilot.scope` meaning `scope` inside the `pilot:` block (the engine's YAML subset)."""
    parts, block = dotted.split("."), front.splitlines()
    lines = block
    if len(parts) == 2:
        out, inside = [], False
        for line in block:
            if re.match(rf"^{parts[0]}\s*:\s*$", line):
                inside = True
            elif inside and re.match(r"^\s+\S", line):
                out.append(line.strip())
            elif inside:
                break
        lines = out
    for line in lines:
        m = re.match(rf"^\s*{re.escape(parts[-1])}\s*:\s*(.*)$", line)
        if m:
            return m.group(1).strip().strip('"')
    return None


def parse_document(text):
    """{"front": raw frontmatter, "body": the text after it, "sections": {name: [{"id", "fields", "raw"}]}, "prose": {name: text}}: the lines of every section
    that look like `- ID | key: value | key: value`."""
    front, body = split_front(text)
    sections, prose, name = {}, {}, None
    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            name = m.group(1)
            sections.setdefault(name, [])
            prose.setdefault(name, "")
            continue
        if name is None:
            continue
        prose[name] += line + "\n"
        if line.startswith("- "):
            cells = [c.strip() for c in line[2:].split(" | ")]
            fields = {}
            for cell in cells[1:]:
                k, _, v = cell.partition(":")
                if _:
                    fields[k.strip()] = v.strip()
            sections[name].append({"id": cells[0], "fields": fields, "raw": line})
    return {"front": front, "sections": sections, "prose": prose, "body": body}


def read_doc(path):
    with open(path, encoding="utf-8") as handle:
        return parse_document(handle.read())


def words_ambiguous(text):
    low = f" {re.sub(r'`[^`]*`', ' ', text).lower()} "  # a code span (`os.environ`) is an identifier, not prose
    return [w for w in formats()["ambiguous"] if re.search(rf"(?<![\w-]){re.escape(w.lower())}(?![\w-])", low)]


def check_type(kind, value, doc, ctx):
    """A problem code, or None, for one field value."""
    if kind.endswith("?"):
        kind = kind[:-1]
    if kind == "text":
        return None if value.strip() else "empty"
    if kind == "date":
        return None if DATE_RE.match(value) else "not-a-date"
    if kind.startswith("enum:"):
        return None if value in kind[5:].split(",") else "not-in-enum"
    if kind.startswith("re:"):
        return None if re.fullmatch(kind[3:], value.strip()) else "bad-format"
    if kind.startswith("ref:"):
        ids = {x["id"] for x in doc["sections"].get(kind[4:], [])}
        return None if all(v.strip() in ids for v in value.split(",")) else "unknown-ref"
    if kind == "xref":
        return None if XREF_RE.match(value) else "bad-xref"
    if kind == "xref|to-create":
        return None if XREF_RE.match(value) or value == "to-create" else "bad-xref"
    if kind.startswith("list:"):
        parts = [v.strip() for v in value.split(",") if v.strip()]
        if not parts:
            return "empty"
        inner = kind[5:]
        return next((c for c in (check_type(inner, p, doc, ctx) for p in parts) if c), None)
    return None


def validate_markdown(fmt_id, doc, ctx):
    """The problems of a parsed document against one markdown format."""
    fmt, problems = formats()["formats"][fmt_id], []
    for key, kind in fmt.get("frontmatter", {}).items():
        value = front_value(doc["front"], key)
        if value is None or value in ("", "[]"):
            if not kind.endswith("?"):
                problems.append(problem("missing-frontmatter", key=key))
            continue
        code = check_type(kind, value.strip("[]"), doc, ctx)
        if code:
            problems.append(problem(code, key=key, value=value))
    for name, spec in fmt["sections"].items():
        lines = doc["sections"].get(name)
        if lines is None:
            if spec.get("required"):
                problems.append(problem("missing-section", section=name))
            continue
        if spec.get("required") and not lines:
            problems.append(problem("empty-section", section=name))
        seen = set()
        for line in lines:
            lid = line["id"]
            if not re.fullmatch(spec["id"], lid):
                problems.append(problem("bad-id", section=name, line=line["raw"][:80]))
                continue
            if lid in seen:
                problems.append(problem("duplicate-id", section=name, id=lid))
            seen.add(lid)
            for field, kind in spec["fields"].items():
                value = line["fields"].get(field)
                if value is None:
                    if not kind.endswith("?"):
                        problems.append(problem("missing-field", section=name, id=lid, field=field))
                    continue
                code = check_type(kind, value, doc, ctx)
                if code:
                    problems.append(problem(code, section=name, id=lid, field=field))
                if kind.rstrip("?") == "text":
                    for word in words_ambiguous(value):
                        problems.append(problem("ambiguous-word", section=name, id=lid, word=word))
            extra = set(line["fields"]) - set(spec["fields"])
            if extra:
                problems.append(problem("unknown-field", section=name, id=lid, fields=sorted(extra)))
    return problems


def validate_json(data, schema, path="$"):
    """A mini JSON-schema check: type, required, enum, pattern, min items, items, properties."""
    problems = []
    kinds = {"object": dict, "array": list, "string": str, "number": (int, float), "boolean": bool}
    if "enum" in schema and data not in schema["enum"]:
        return [problem("not-in-enum", path=path)]
    if "type" in schema and not isinstance(data, kinds[schema["type"]]):
        return [problem("wrong-type", path=path, expected=schema["type"])]
    if isinstance(data, str) and "pattern" in schema and not re.fullmatch(schema["pattern"], data):
        problems.append(problem("bad-pattern", path=path, value=data[:60]))
    if isinstance(data, str) and schema.get("type") == "string" and not data.strip():
        problems.append(problem("empty", path=path))
    if isinstance(data, dict):
        problems += [problem("missing-field", path=path, field=k) for k in schema.get("required", []) if k not in data]
        for k, sub in schema.get("properties", {}).items():
            if k in data:
                problems += validate_json(data[k], sub, f"{path}.{k}")
    if isinstance(data, list):
        if len(data) < schema.get("min", 0):
            problems.append(problem("too-few", path=path, min=schema["min"]))
        for i, item in enumerate(data):
            problems += validate_json(item, schema.get("items", {}), f"{path}[{i}]")
    return problems
