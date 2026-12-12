"""PILOT's code checks: what a workflow's `check` steps verify, with no judgment (assets/docs/pilot-process.md §3).

`pilot.py check <id> --arg key=value …` runs one of them; `CHECKS` is the registry the workflows' `check` ids resolve to.
A check reads what it needs through a `Ctx` (the documents, the previous version of one, the vocabulary, the run's data, a
ticket) and returns a list of problems, each `{"code": …}`; none means it passes. Formats are `assets/formats.json`.
"""
import datetime
import glob
import hashlib
import html.parser
import json
import os
import posixpath
import re
import shutil
import subprocess
import unicodedata
import time

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
XREF_RE = re.compile(r"^[a-z0-9-]+#[A-Z]\d+$")
HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def problem(code, **extra):
    return {"code": code, **extra}


# ---- formats -------------------------------------------------------------------------------------------
_FORMATS = {}


def formats(root="."):
    if "f" not in _FORMATS:
        here = os.path.dirname(os.path.abspath(__file__))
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
    low = f" {text.lower()} "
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


# ---- context -------------------------------------------------------------------------------------------
class BadArg(Exception):
    """A check argument that cannot be read or parsed: `run_check` turns it into a `bad-arg` refusal."""

    def __init__(self, arg, detail):
        super().__init__(arg, detail)
        self.arg, self.detail = arg, detail


class Ctx:
    """What a check may read. `args` are the `--arg key=value` of the command; `run` is the run record's data and `record` the whole record (when given)."""

    def __init__(self, args=None, root=".", run=None, machine=None, record=None):
        self.args, self.root, self.run, self.machine, self.record = args or {}, root, run or {}, machine, record or {}

    def need(self, key):
        if key not in self.args:
            raise KeyError(key)
        return self.args[key]

    def path(self, key):
        return os.path.join(self.root, self.need(key))

    def doc(self, key):
        try:
            return read_doc(self.path(key))
        except (OSError, ValueError) as err:
            raise BadArg(key, str(err)[:200])

    def previous(self, key, ref="origin/main"):
        """The parsed document as `ref` has it, or None when it did not exist there."""
        out = subprocess.run(["git", "show", f"{ref}:{self.need(key)}"], cwd=self.root, capture_output=True, text=True)
        return parse_document(out.stdout) if out.returncode == 0 else None

    def json(self, key):
        """A JSON argument: inline JSON when it starts with `{` or `[`, else the path of a JSON file."""
        value = self.need(key)
        try:
            if value.lstrip().startswith(("{", "[")):
                return json.loads(value)
            with open(self.path(key), encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError) as err:
            raise BadArg(key, str(err)[:200])

    def ticket(self, number):
        return self.machine.gh.get_issue(int(number)) if self.machine else None


def contrast(fg, bg):
    """WCAG contrast ratio of two #rgb / #rrggbb colors."""
    def lum(c):
        c = c.lstrip("#")
        c = "".join(ch * 2 for ch in c) if len(c) == 3 else c
        out = []
        for i in (0, 2, 4):
            v = int(c[i:i + 2], 16) / 255
            out.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]
    a, b = sorted((lum(fg), lum(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def has_cycle(edges):
    """Whether a {node: [nodes it depends on]} graph has a cycle."""
    state = {}

    def visit(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        if any(visit(m) for m in edges.get(n, []) if m in edges):
            return True
        state[n] = 2
        return False
    return any(visit(n) for n in edges)


# ---- lexical comparisons: the checks that stand in for subjective judge questions (their choices: docs/judge-questions.md) ----
STOP_WORDS = frozenset("""le la les un une des du de et ou au aux en dans sur pour par avec ce cet cette ces sa son ses qui que dont est sont
être été il elle ils elles on se the an of to in on for by with and or is are be been it its this that these those as at from if then than""".split())
TOKEN_MIN = 3
STEM_MIN = 4
STEM_PLURALS = ("es", "s")
STEM_SUFFIXES = ("ation", "ively", "ment", "ive", "ing", "ed", "ly")
RESTATE_JACCARD = 0.8
INTENT_COVERAGE = 0.7
PERSONA_JACCARD = 0.8
PRESCRIPTIVE = (r"\b(?:va|vont|doit|doivent|devra|devront)\s+(?:cliquer|taper|appuyer|ouvrir|saisir|sélectionner|choisir)\b",
                r"\b(?:will|must|should|shall)\s+(?:click|tap|press|open|type|enter|select|choose)\b")
PRESCRIPTIVE_START = r"(?:click|tap|press|cliquez|appuyez|tapez|ouvrez|saisissez|sélectionnez|choisissez)\b"


def stem(word):
    """The word without a plural `es`/`s` (never `s` after an `s`), then without the first of `STEM_SUFFIXES` that leaves a stem of at least `STEM_MIN` letters, then without a final `e` when
    at least `STEM_MIN` letters remain."""
    for group in (STEM_PLURALS, STEM_SUFFIXES):
        for suffix in group:
            if word.endswith(suffix) and len(word) - len(suffix) >= STEM_MIN and not (group is STEM_PLURALS and word.endswith("ss")):
                word = word[:-len(suffix)]
                break
    return word[:-1] if word.endswith("e") and len(word) - 1 >= STEM_MIN else word


def tokens(text):
    """The set of content words of a text: lowercase, at least `TOKEN_MIN` letters, without the French and English stop words, stemmed by `stem`."""
    return {stem(w) for w in re.findall(r"[^\W_]+", text.lower()) if len(w) >= TOKEN_MIN and w not in STOP_WORDS}


def norm(text):
    return " ".join(re.findall(r"[^\W_]+", text.lower()))


def jaccard(a, b):
    return len(a & b) / len(a | b) if a | b else 0.0


def restates(words, base):
    """Whether the words add nothing to the base: all contained in it, or overlapping it by at least `RESTATE_JACCARD`."""
    return words <= base or jaccard(words, base) >= RESTATE_JACCARD


class _Screens(html.parser.HTMLParser):
    """The `data-screen` elements of a page, each with whether a `data-parcours` marker sits on it or inside it."""
    VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.stack, self.screens = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        screen = {"name": a["data-screen"], "marked": "data-parcours" in a} if a.get("data-screen") else None
        if screen:
            self.screens.append(screen)
        if "data-parcours" in a:
            for _tag, open_screen in self.stack:
                if open_screen:
                    open_screen["marked"] = True
        if tag not in self.VOID:
            self.stack.append((tag, screen))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def screens_without_parcours(page):
    """The names of the screens no parcours crosses: no `data-parcours` marker on or inside the screen, and its name quoted nowhere else in the page (nothing links to it)."""
    parser = _Screens()
    parser.feed(page)
    return [s["name"] for s in parser.screens
            if not s["marked"] and len(re.findall(r"[\"']" + re.escape(s["name"]) + r"[\"']", page)) <= 1]


# ---- the registry --------------------------------------------------------------------------------------
CHECKS = {}
NEEDS_GH = set()  # checks that read a ticket
CONDITIONS = {}  # condition id -> function(Ctx) -> problems: what a `wait` step's `condition` waits for ([] = met)
PROTO_FORBIDDEN = (
    (re.compile(r"https?://", re.I), "an external URL (the mockup must be self-contained)"),
    (re.compile(r"""(?:src|href|action|poster)\s*=\s*["']?\s*//""", re.I), "a protocol-relative URL"),
    (re.compile(r"@import", re.I), "@import"),
    (re.compile(r"<\s*(?:iframe|object|embed|link|base)\b", re.I), "an iframe, object, embed, link or base element"),
    (re.compile(r"<\s*meta[^>]+http-equiv\s*=\s*[\"']?refresh", re.I), "a meta refresh"),
)
PROTO_BYTES = 200_000


INDEX_NAME = "index.md"  # the file `reindex` writes in every folder of the wiki and architecture bundles
INDEX_ROOTS = ("wiki", "architecture")  # the bundles' folders: an `index.md` under one is generated, never a ticket's work


def is_generated_index(path):
    """The `index.md` that `reindex` generates in `wiki/` and `architecture/` (any depth): not a ticket's work, so the diff check ignores it."""
    return os.path.basename(path) == INDEX_NAME and path.split("/")[0] in INDEX_ROOTS


CI_GRACE = 90  # seconds a PR whose head is younger than this waits for its first check run: none registered yet is not "no check"


def ci_verdict(pull, runs, now=None):
    """The CI's verdict on a PR now, from its `pull` and the check `runs` of its head: {ci: pending|green|red, failed, waiting, ci_reason?}. No check at all counts as green
    (a docs-only PR runs none) once the PR's last update (`updated_at`, which a push moves) is older than `CI_GRACE`; before, `pending` with `ci_reason: no-check-yet`."""
    failed = [r["name"] for r in runs if r["status"] == "completed" and r["conclusion"] not in ("success", "neutral", "skipped")]
    waiting = [r["name"] for r in runs if r["status"] != "completed"]
    out = {"ci": "red" if failed else "pending" if waiting else "green", "failed": failed, "waiting": waiting}
    stamps = [pull.get(k) for k in ("created_at", "updated_at") if pull.get(k)]
    if not runs and stamps:
        try:
            since = max(datetime.datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc) for t in stamps)
        except ValueError:
            return out
        if ((now or datetime.datetime.now(datetime.timezone.utc)) - since).total_seconds() < CI_GRACE:
            out.update(ci="pending", ci_reason="no-check-yet")
    return out


def check(cid, gh=False):
    def register(fn):
        CHECKS[cid] = fn
        if gh:
            NEEDS_GH.add(cid)
        return fn
    return register


def condition(cid):
    def register(fn):
        CONDITIONS[cid] = fn
        return fn
    return register


def csv(ctx, key, default=""):
    return [x.strip() for x in ctx.args.get(key, default).split(",") if x.strip()]


def jsonarg(ctx, key, default=None):
    """A JSON argument (inline or the path of a JSON file), parsed."""
    return ctx.json(key) if key in ctx.args else default


WIKI_KINDS = (("VISION", "vision", "wiki/VISION.md"), ("FEAT", "feat", "wiki/feat"), ("UF", "uf", "wiki/uf"), ("PERSONA", "persona", "wiki/persona"))


def wiki_kind(rel):
    """(type prefix, format id) of a wiki entry from its file name, or None."""
    name = os.path.basename(rel)
    if name == "VISION.md":
        return "VISION", "vision"
    m = re.match(r"^(FEAT|UF|PERSONA)-\d+(?:-[a-z0-9-]+)?\.md$", name)
    return (m.group(1), m.group(1).lower()) if m else None


def wiki_ids(root, skip=()):
    """{id: path} of the vision, features, user flows and personas under `root`/wiki, `skip` paths left out."""
    found = {}
    for prefix, _fmt, where in WIKI_KINDS:
        paths = [os.path.join(root, where)] if where.endswith(".md") else sorted(glob.glob(os.path.join(root, where, "*.md")))
        for path in paths:
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.exists(path) and rel not in skip and wiki_kind(rel):
                found.setdefault(front_value(read_doc(path)["front"], "id") or "", rel)
    return found


def section_texts(doc, sections):
    """[(section id, line id, text)] of the lines of those sections: every field of the line, joined."""
    return [(sec, x["id"], " ".join(str(v) for v in x["fields"].values())) for sec in sections for x in doc["sections"].get(sec, [])]


def raw_texts(root, rels):
    return "\n".join(open(os.path.join(root, r), encoding="utf-8", errors="replace").read() for r in rels if os.path.isfile(os.path.join(root, r))).lower()


def fold(text):
    """A text compared as written by a person: NFKC, typographic quotes and apostrophes made plain, lowercase, one space between words."""
    text = unicodedata.normalize("NFKC", text).translate({0x2019: "'", 0x2018: "'", 0x201C: '"', 0x201D: '"', 0xAB: '"', 0xBB: '"'})
    return " ".join(text.lower().split())


def committed_text(root, rel):
    """The text of an entry as the default branch has it (what a rewrite starts from), or ''."""
    for ref in ("origin/main", "main", "origin/master", "master"):
        out = subprocess.run(["git", "show", f"{ref}:{rel}"], cwd=root, capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout.lower()
    return ""


def unstated_values(text, source):
    """The numbers (other than 0, 1, 2, -1; not a date, an id or a step marker) and the quoted texts (`"…"`, `«…»`, two characters or more) of `text` that `source` does not state."""
    low, numbers = fold(source), spec_numbers(source)
    plain = re.sub(r"(?i)\b(step|étape|etape|case|cas|point)\s+\d+|\(\d+\)", "", re.sub(r"(?<=\d)[ \u202f\u00a0,_](?=\d{3}\b)", "", text))
    found = [n for n in re.findall(r"(?<![\w#-])\d+(?:\.\d+)?(?![\w]|-\d{2}\b)", plain) if n not in TRIVIAL_NUMBERS and n not in numbers]
    found += [q for q in (a or b for a, b in re.findall(r'"([^"\n]{2,})"|«\s*([^»\n]{2,}?)\s*»', text)) if fold(q) not in low]
    return found


@check("need.check")
def need_check(ctx):
    """--arg entries=<csv of wiki paths: the entries the run writes> [--arg parcours=a,b: the accepted prototype's parcours] [--arg need=<the request and the need, text>]
    With `need`, a number or a quoted text of a criterion, rule, edge case or step that neither the need nor an existing entry states is `value-not-in-need`."""
    paths, problems, docs = csv(ctx, "entries"), [], {}
    for rel in paths:
        kind = wiki_kind(rel)
        if not kind:
            problems.append(problem("not-a-wiki-entry", entry=rel))
            continue
        try:
            docs[rel] = read_doc(os.path.join(ctx.root, rel))
        except OSError:
            problems.append(problem("entry-not-found", entry=rel))
            continue
        problems += [dict(p, entry=rel) for p in validate_markdown(kind[1], docs[rel], ctx)]
        ident = front_value(docs[rel]["front"], "id") or ""
        if kind[0] != "VISION" and not os.path.basename(rel).startswith(f"{ident}-") and os.path.basename(rel) != f"{ident}.md":
            problems.append(problem("id-not-in-file-name", entry=rel, id=ident))
        want = {"FEAT": "specified", "UF": "specified", "PERSONA": "active"}.get(kind[0])
        if want and front_value(docs[rel]["front"], "status") != want:
            problems.append(problem("status-not-" + want, entry=rel))
        if kind[0] == "VISION":
            have = {x["id"] for x in docs[rel]["sections"].get("Intent", [])}
            problems += [problem("vision-lacks", entry=rel, id=i) for i in ("problem", "value") if i not in have]
    others = wiki_ids(ctx.root, skip=set(paths))
    ids = {}
    for rel, doc in docs.items():
        ident = front_value(doc["front"], "id") or ""
        if ident in others or ident in ids:
            problems.append(problem("duplicate-entry-id", entry=rel, id=ident, other=others.get(ident) or ids[ident]))
        ids[ident] = rel
    if ctx.args.get("need"):
        source = str(ctx.args["need"]) + "\n" + raw_texts(ctx.root, [r for r in others.values()]) + "\n".join(committed_text(ctx.root, r) for r in docs)  # a rewrite keeps what its entry already stated
        for rel, doc in docs.items():
            for sec, line_id, text in section_texts(doc, ("Criteria", "Rules", "Edge cases", "Steps")):
                problems += [problem("value-not-in-need", entry=rel, id=line_id, value=v, hint="state it in the need, ask a QUESTION, or `run advance --override` with a reason") for v in unstated_values(text, source)]
    known = set(others) | set(ids)
    texts = [(x["fields"].get("step") or "") + " " + (x["fields"].get("when") or "") for d in docs.values() for sec in ("Steps", "Criteria") for x in d["sections"].get(sec, [])]
    problems += [problem("parcours-not-covered", parcours=p) for p in csv(ctx, "parcours") if not any(p.lower() in t.lower() for t in texts)]
    for rel, doc in docs.items():
        kind = wiki_kind(rel)
        if kind and kind[0] == "FEAT":
            flow = front_value(doc["front"], "userflow")
            if flow not in (None, "", "null") and flow not in known:
                problems.append(problem("userflow-not-found", entry=rel, userflow=flow))
        if kind and kind[0] == "UF":
            raw = front_value(doc["front"], "personas") or ""
            problems += [problem("persona-not-found", entry=rel, persona=x) for x in re.findall(r"PERSONA-\d+", raw) if x not in known]
    return problems


def frame_entries(ctx):
    """[(path, parsed doc)] of the `entries` argument: guidelines, runbooks and the overview, read from the working tree (unreadable ones are left to `spec.guideline`)."""
    out = []
    for rel in csv(ctx, "entries"):
        try:
            out.append((rel, read_spec(os.path.join(ctx.root, rel))))
        except OSError:
            continue
    return out


def guideline_paths(root):
    return sorted(glob.glob(os.path.join(root, "architecture", "guidelines", "*.md")) + glob.glob(os.path.join(root, "architecture", "apps", "*", "guidelines", "*.md")))


def decision_text(doc):
    """The text of the decisions and rules of a guideline: name, prose and every bullet."""
    return " ".join(" ".join([b["name"], b["prose"]] + [str(x["value"]) for x in b["bullets"]]) for sec in ("Decisions", "Rules") for b in spec_blocks(doc, sec))


@check("technical-frame.check")
def frame_check(ctx):
    """--arg entries=<csv of architecture paths: guidelines, runbooks, the overview> [--arg intent=<text>]
    Each entry is valid in its format (`guideline_problems`, `overview_problems`) and a guideline's id is its file name; the intent is not empty; with `intent`, a number or a quoted text of a decision or a rule that neither the intent nor a guideline the run does not write states is `value-not-in-intent`."""
    problems, written = [], set(csv(ctx, "entries"))
    for rel, doc in frame_entries(ctx):
        if rel == "architecture/OVERVIEW.md":
            problems += [dict(p, entry=rel) for p in overview_problems(doc, ctx.root)]
        elif re.match(r"architecture/(apps/[^/]+/)?guidelines/[^/]+\.md$", rel):
            problems += spec_guideline(Ctx({"entries": rel}, ctx.root, {}, None))
        else:
            problems.append(problem("not-an-expected-entry", entry=rel, expected=["architecture/OVERVIEW.md", "architecture/guidelines/<topic>.md"]))
    if not str(ctx.args.get("intent", "x")).strip():
        problems.append(problem("intent-missing"))
    elif ctx.args.get("intent"):
        others = [os.path.relpath(p, ctx.root).replace(os.sep, "/") for p in guideline_paths(ctx.root)]
        source = str(ctx.args["intent"]) + "\n" + raw_texts(ctx.root, [r for r in others if r not in written]) + "\n".join(committed_text(ctx.root, rel) for rel in written)  # the guidelines the run does not write, and what a guideline it rewrites already stated
        for rel, doc in frame_entries(ctx):
            if rel != "architecture/OVERVIEW.md" and (doc["front"].get("kind") == "guideline"):
                problems += [problem("value-not-in-intent", entry=rel, value=v, hint="state it in the intent, ask a QUESTION, or `run advance --override` with a reason") for v in unstated_values(decision_text(doc), source)]
    return problems


def frame_rules(ctx):
    """{`<guideline>#R<n>`: by} of the rules of the `entries` guidelines."""
    out = {}
    for _rel, doc in frame_entries(ctx):
        gid = doc["front"].get("id", "")
        for b in spec_blocks(doc, "Rules", "Rule"):
            out[f"{gid}#{b['id']}"] = bullet_value(b, "by")
    return out


@condition("technical-frame.rules-required")
@check("technical-frame.rules-required")
def rules_required(ctx):
    """--arg entries=<csv of architecture paths>: ok when a guideline among them has a rule `by: rule` (a rule to implement), else `no-rule-to-implement`."""
    return [] if "rule" in frame_rules(ctx).values() else [problem("no-rule-to-implement")]


def frame_gate(ctx, name, always):
    def why():
        out = record_reasons(ctx)
        if "rule" in frame_rules(ctx).values():
            out.append("rule-by-rule")
        return out
    return gate_verdict(ctx, "technical-frame." + name, why, always)


@condition("technical-frame.gate-required")
@check("technical-frame.gate-required")
def frame_gate_required(ctx):
    """--arg entries: gate 1. Under `always` it opens; under `smart` on a challenge, an assumption, a rework, or a rule `by: rule` (it will block every following PR)."""
    return frame_gate(ctx, "gate", True)


@condition("technical-frame.gate-2-required")
@check("technical-frame.gate-2-required")
def frame_gate_2_required(ctx):
    """--arg entries: gate 2, only with a rule to implement (`rules-required`); then ruled by the mode `gate` like gate 1."""
    return frame_gate(ctx, "gate-2", "rule" in frame_rules(ctx).values()) if "rule" in frame_rules(ctx).values() else [problem("no-rule-to-implement")]


@check("wiki-init.check")
def wiki_init_check(ctx):
    """--arg entries=<csv of wiki capability paths>: each is a valid capability (`spec.capability`), under `wiki/` and not `verified.json` (`verified-written`: nothing is verified before a recette), each requirement has a scenario."""
    rels = csv(ctx, "entries")
    out = [problem("verified-written", entry=r) for r in rels if os.path.basename(r) == "verified.json"]
    rels = [r for r in rels if os.path.basename(r) != "verified.json"]
    out += [problem("not-a-capability", entry=r) for r in rels if not re.fullmatch(r"wiki/[a-z0-9-]+\.md", r)]
    rels = [r for r in rels if re.fullmatch(r"wiki/[a-z0-9-]+\.md", r)]
    out += spec_capability(Ctx({"entries": ",".join(rels)}, ctx.root, {}, None))
    return out


@condition("wiki-init.gate-required")
@check("wiki-init.gate-required")
def wiki_init_gate_required(ctx):
    """Gate: under `always` it opens; under `smart` on an assumption, a rework or an escalation (the judge already demands the evidence of each requirement)."""
    return gate_verdict(ctx, "wiki-init", lambda: record_reasons(ctx))


@check("technical-frame.check-2")
def rule_check(ctx):
    """--arg entries=<csv of guideline paths> --arg results=<json: rules [{id, of}], examples [{id, of, ok}], violation_detected>: each rule `by: rule` (`api-errors#R1`) has a rule of the project"""
    res, problems = jsonarg(ctx, "results"), []
    rules = frame_rules(ctx)
    by_rule = {i for i, by in rules.items() if by == "rule"}
    covered = {r.get("of") for r in res.get("rules", [])}
    problems += [problem("rule-without-implementation", id=i) for i in sorted(by_rule - covered)]
    problems += [problem("implementation-without-rule", id=r.get("id")) for r in res.get("rules", []) if r.get("of") not in rules]
    problems += [problem("example-fails", id=e.get("id")) for e in res.get("examples", []) if not e.get("ok")]
    if not res.get("rules"):
        problems.append(problem("empty-rule"))
    if not res.get("violation_detected"):
        problems.append(problem("injected-violation-not-detected"))
    return problems


ARCH_KINDS = (("OVERVIEW", "overview", "architecture/OVERVIEW.md"), ("RFC", "rfc", "architecture/rfc"), ("ADR", "adr", "architecture/adr"),
              ("TICKET", "ticket", "architecture/tickets"), ("RUNBOOK", "runbook", "architecture/runbooks"))


APP_RE = r"[a-z0-9][a-z0-9-]*"  # the name of an app in the overview
COMMAND_KEYS = ("test", "rules", "e2e", "mutation", "coverage", "build", "a11y", "render", "version")  # the project's own commands the checks read results from
PER_APP_KEYS = ("test", "rules", "e2e", "mutation", "coverage")  # the commands an app may have of its own: those a build runs for the apps its ticket touches
APP_KINDS = ("RFC", "ADR")  # the types that may sit in `architecture/apps/<app>/<folder>/` when they concern one app


def arch_dirs(root, where, prefix, bundle=""):
    """The folders holding one architecture type: its own (`where` under `root`) and, for an ADR or an RFC, those of each app (`<bundle>/apps/<app>/<folder>`; `bundle` is
    the architecture folder under `root`, empty when `root` is it)."""
    dirs = [os.path.join(root, where)]
    if prefix in APP_KINDS:
        dirs += sorted(glob.glob(os.path.join(root, bundle, "apps", "*", os.path.basename(where))))
    return dirs


def arch_kind(rel):
    """(type prefix, format id) of an architecture entry from its file name, or None. A `BUG-` file is a ticket."""
    name = os.path.basename(rel)
    if name == "OVERVIEW.md":
        return "OVERVIEW", "overview"
    m = re.match(r"^(RFC|ADR|TICKET|BUG|RUNBOOK)-\d+(?:-[a-z0-9-]+)?\.md$", name)
    if not m:
        return None
    return ("TICKET", "ticket") if m.group(1) == "BUG" else (m.group(1), m.group(1).lower())


def arch_docs(root, only=None, skip=()):
    """{id: (path, parsed doc)} of the architecture entries under `root` (of type `only` when given), `skip` paths left out."""
    found = {}
    for prefix, _fmt, where in ARCH_KINDS:
        if only and prefix != only:
            continue
        paths = [os.path.join(root, where)] if where.endswith(".md") else [p for d in arch_dirs(root, where, prefix, "architecture") for p in sorted(glob.glob(os.path.join(d, "*.md")))]
        for path in paths:
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.exists(path) and rel not in skip and arch_kind(rel):
                doc = read_doc(path)
                found.setdefault(front_value(doc["front"], "id") or rel, (rel, doc))
    return found


def wiki_docs(root):
    """{id: (path, parsed doc)} of the wiki entries under `root`."""
    found = {}
    for prefix, _fmt, where in WIKI_KINDS:
        paths = [os.path.join(root, where)] if where.endswith(".md") else sorted(glob.glob(os.path.join(root, where, "*.md")))
        for path in paths:
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.exists(path) and wiki_kind(rel):
                doc = read_doc(path)
                found.setdefault(front_value(doc["front"], "id") or rel, (rel, doc))
    return found


def front_list(doc, key):
    """The ids in a frontmatter list (`[A-1, B-2]`) or a single one."""
    return re.findall(r"[A-Z]+-\d+", front_value(doc["front"], key) or "")


def feature_ids(wiki, targets):
    """The feature ids the targets (feature or user-flow ids) stand for: a user flow expands to the features that point to it."""
    out = []
    for t in targets:
        if t.startswith("UF-"):
            out += sorted(i for i, (_p, d) in wiki.items() if i.startswith("FEAT-") and front_value(d["front"], "userflow") == t)
        else:
            out.append(t)
    return out


def glob_prefix(pattern):
    return re.split(r"[*?\[]", pattern, maxsplit=1)[0].rstrip("/")


def globs_overlap(a, b):
    """Whether two path globs may name the same file: one's literal directory prefix contains the other's (conservative)."""
    pa, pb = glob_prefix(a), glob_prefix(b)
    return pa.startswith(pb) or pb.startswith(pa)


def arch_validate(ctx, rels, kinds, problems, docs):
    """Validate each path against its format, the id in the file name and the status; fill `docs` {id: (path, doc)}."""
    for rel in rels:
        kind = arch_kind(rel)
        if not kind or kind[0] not in kinds:
            problems.append(problem("not-an-expected-entry", entry=rel, expected=sorted(kinds)))
            continue
        try:
            doc = read_doc(os.path.join(ctx.root, rel))
        except OSError:
            problems.append(problem("entry-not-found", entry=rel))
            continue
        problems += [dict(p, entry=rel) for p in validate_markdown(kind[1], doc, ctx)]
        problems += folder_problems(overview_apps(ctx.root), rel, doc, kind[0])
        ident = front_value(doc["front"], "id") or ""
        name = os.path.basename(rel)
        if kind[0] != "OVERVIEW" and not (name.startswith(f"{ident}-") or name == f"{ident}.md"):
            problems.append(problem("id-not-in-file-name", entry=rel, id=ident))
        if ident in docs:
            problems.append(problem("duplicate-entry-id", entry=rel, id=ident))
        docs[ident] = (rel, doc)


@check("plan.eligibility")
def plan_eligibility(ctx):
    """[--arg targets=<FEAT/UF ids; none = a technical need>] [--arg claimed=<ids another plan run holds>]"""
    wiki, problems = wiki_docs(ctx.root), []
    targets = csv(ctx, "targets")
    for t in targets:
        if t not in wiki:
            problems.append(problem("target-not-found", id=t))
        elif t.startswith("UF-") and not feature_ids(wiki, [t]):
            problems.append(problem("flow-has-no-feature", id=t))
    feats = feature_ids(wiki, [t for t in targets if t in wiki])
    problems += [problem("feature-not-specified", id=f, status=front_value(wiki[f][1]["front"], "status")) for f in feats
                 if f in wiki and front_value(wiki[f][1]["front"], "status") != "specified"]
    problems += [problem("already-claimed", id=c) for c in csv(ctx, "claimed") if c in set(feats) | set(targets)]
    for rid, (rel, doc) in arch_docs(ctx.root, "RFC").items():
        if front_value(doc["front"], "status") == "in_build" and set(front_list(doc, "targets")) & (set(feats) | set(targets)):
            problems.append(problem("rfc-in-build", rfc=rid))
    return problems


@check("plan.check")
def plan_check(ctx):
    """--arg rfcs=<paths> [--arg adrs=<paths>] [--arg overview=<path>] --arg orientation=<text|none>"""
    problems, docs = [], {}
    rfcs, adrs = {}, {}
    arch_validate(ctx, csv(ctx, "rfcs"), ("RFC",), problems, rfcs)
    arch_validate(ctx, csv(ctx, "adrs"), ("ADR",), problems, adrs)
    arch_validate(ctx, csv(ctx, "overview"), ("OVERVIEW",), problems, docs)
    wiki, known_adrs = wiki_docs(ctx.root), arch_docs(ctx.root, "ADR")
    for rid, (rel, doc) in rfcs.items():
        if front_value(doc["front"], "status") != "specified":
            problems.append(problem("status-not-specified", entry=rel))
        problems += [problem("ticket-field-in-rfc", entry=rel, field=f) for f in ("allowed_files", "shared_locks", "depends_on") if f in doc["front"]]
        for t in front_list(doc, "targets"):
            if t not in wiki:
                problems.append(problem("target-not-found", entry=rel, id=t))
            elif any(front_value(wiki[f][1]["front"], "status") != "specified" for f in feature_ids(wiki, [t])):
                problems.append(problem("target-not-specified", entry=rel, id=t))
    for aid, (rel, doc) in adrs.items():
        if front_value(doc["front"], "status") != "accepted":
            problems.append(problem("status-not-accepted", entry=rel))
        old = front_value(doc["front"], "replaces")
        if old not in (None, "", "null") and not ((old in known_adrs and front_value(known_adrs[old][1]["front"], "status") == "accepted") or old in adrs):
            problems.append(problem("replaces-unknown", entry=rel, id=old))
    if str(ctx.args.get("orientation", "")).strip() == "":
        problems.append(problem("orientation-missing"))
    return problems


@check("plan.check-2")
def plan_check_2(ctx):
    """--arg tickets=<paths> --arg rfcs=<paths of the plan's RFCs>"""
    problems, tickets, rfcs = [], {}, {}
    arch_validate(ctx, csv(ctx, "tickets"), ("TICKET",), problems, tickets)
    arch_validate(ctx, csv(ctx, "rfcs"), ("RFC",), [], rfcs)
    wiki, existing = wiki_docs(ctx.root), arch_docs(ctx.root, "TICKET", skip=set(csv(ctx, "tickets")))
    elements = {}
    for rid, (_rel, doc) in rfcs.items():
        for sec in ("Components", "Contracts", "States"):
            elements.update({f"{rid}#{x['id']}": rid for x in doc["sections"].get(sec, [])})
        for f in feature_ids(wiki, front_list(doc, "targets")):
            if f in wiki:
                elements.update({f"{f}#{x['id']}": rid for x in wiki[f][1]["sections"].get("Criteria", [])})
    cited, deps, files, locks = set(), {}, {}, {}
    for tid, (rel, doc) in tickets.items():
        if front_value(doc["front"], "status") != "ready":
            problems.append(problem("status-not-ready", entry=rel))
        if front_value(doc["front"], "rfc") not in rfcs and front_value(doc["front"], "rfc") not in arch_docs(ctx.root, "RFC"):
            problems.append(problem("rfc-not-found", entry=rel, id=front_value(doc["front"], "rfc")))
        for v in doc["sections"].get("Covers", []):
            ref = v["fields"].get("ref", "")
            cited.add(ref)
            if ref not in elements:
                problems.append(problem("unknown-ref", entry=rel, ref=ref))
        deps[tid] = front_list(doc, "depends_on")
        files[tid] = ticket_files(doc)
        rpair = rfcs.get(front_value(doc["front"], "rfc")) or arch_docs(ctx.root, "RFC").get(front_value(doc["front"], "rfc"))
        if rpair and front_apps(rpair[1]):
            got, loose = files_apps(overview_apps(ctx.root), files[tid])
            problems += [problem("ticket-outside-rfc-apps", entry=rel, app=a) for a in got if a not in front_apps(rpair[1])]
            problems += [problem("ticket-file-in-no-app", entry=rel)] if loose else []
        locks[tid] = {x.strip() for x in (front_value(doc["front"], "shared_locks") or "").strip("[]").split(",") if x.strip()}
        problems += [problem("unknown-dependency", ticket=tid, depends=d) for d in deps[tid] if d not in tickets and d not in existing]
    problems += [problem("uncovered", ref=e, rfc=r) for e, r in sorted(elements.items()) if e not in cited]
    if has_cycle({t: [d for d in ds if d in tickets] for t, ds in deps.items()}):
        problems.append(problem("dependency-cycle"))
    ids = sorted(tickets)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if any(globs_overlap(x, y) for x in files[a] for y in files[b]) and b not in deps[a] and a not in deps[b] and not locks[a] & locks[b]:
                problems.append(problem("overlap-without-dependency", tickets=[a, b]))
    return problems


GATE_BUILD = ("always", "features", "never", "smart")  # `gate.build` of .pilot/state.json: when the build ends on a human's final gate


QUESTION_KINDS = ("yes-no", "choice", "open")
QUESTION_MAX_OPTIONS = 3  # a closed question stays simple: past this, it is an open one
QUESTION_FIELD_MAX = 160  # a point, an effect, a cost, a reason: one sentence (agents write 80 to 150 characters; measured on ten cards)
QUESTION_LABEL_MAX = 40
QUESTION_OPEN_MAX = 1600  # the body of an open question: the point, what is understood, what is missing
QUESTION_RETRIES = 2      # a malformed card is refused this many times for a step; the next one goes through as an open question


def question_from(text):
    """The agent's return from its first `QUESTION` line on (the paths and `ASSUMPTION:` lines before it are not the question); the text as is when it has none."""
    match = re.search(r"(?m)^[ \t*_#>]*(QUESTION\b)", str(text or ""))  # `**QUESTION [choice]:**` as an agent may format it
    return str(text)[match.start(1):].strip() if match else str(text or "").strip()


def open_card(text):
    """A card that failed its checks three times, kept as an open question so that no agent loops on the format: the first line is the point
    (without a `QUESTION [kind]:` tag), the rest the body, cut to the open limit. `fallback` tells the cockpit it was not checked."""
    lines = [l.strip() for l in str(text or "").strip().splitlines() if l.strip()]
    first = re.sub(r"^QUESTION\s*(\[[^\]]*\])?\s*:?\s*", "", lines[0]).lstrip("*_ ") if lines else ""
    point, rest = first[:QUESTION_FIELD_MAX * 2], first[QUESTION_FIELD_MAX * 2:]  # a long first line goes on in the body
    body = "\n".join(([rest] if rest else []) + lines[1:])[:QUESTION_OPEN_MAX]  # bounded: the whole text stays in `question.text`
    return {"kind": "open", "point": point, "body": body.split("\n") if body else [], "fallback": True}


DOSSIER_SECTIONS = ("Change", "Criteria", "Checks", "Assumptions", "Risks", "PR")
DOSSIER_SECTION_MAX = 600  # characters of one section on the cockpit's card
DOSSIER_RETRIES = 2
_DOSSIER_HEAD = re.compile(r"^\s*(?:#{1,6}\s+(" + "|".join(DOSSIER_SECTIONS) + r")(?![A-Za-z0-9_])\s*:?\s*(.*)|(?:[-*]\s+)?\*\*(" + "|".join(DOSSIER_SECTIONS) + r")(?::\*\*|\*\*\s*:)\s*(.*))$")


def parse_dossier(text):
    """The dossier of a human gate (`pilot-task-write-dossier.md`) as `(sections, problems)`: `sections` maps each heading of DOSSIER_SECTIONS
    to its text (`## Change` or `**Change**: …`, nothing else is a heading, in any order); it is None when `problems` is not empty."""
    sections, current, problems = {}, None, []
    for line in str(text or "").splitlines():
        head = _DOSSIER_HEAD.match(line)
        if head:
            current, rest = (head.group(1), head.group(2)) if head.group(1) else (head.group(3), head.group(4))
            if current in sections:
                problems.append({"code": "dossier-section-twice", "section": current})
            sections.setdefault(current, [])
            if rest and rest.strip():
                sections[current].append(rest.strip())
        elif current and line.strip():
            sections[current].append(line.strip())
    for name in DOSSIER_SECTIONS:
        if name not in sections:
            problems.append({"code": "dossier-section-missing", "section": name})
        elif not sections[name]:
            problems.append({"code": "dossier-section-empty", "section": name})
        elif len("\n".join(sections[name])) > DOSSIER_SECTION_MAX:
            problems.append({"code": "dossier-section-too-long", "section": name, "max": DOSSIER_SECTION_MAX})
    if problems:
        return None, problems
    return {name: "\n".join(sections[name]) for name in DOSSIER_SECTIONS}, []


def parse_question(text):
    """The card of a QUESTION an agent asks, as `(card, problems)`; `card` is None when `problems` is not empty.

        QUESTION [yes-no|choice|open]: <the point, one sentence>
        - <option> | effect: <one sentence> | cost: <one sentence>      (yes-no: `yes` and `no`; choice: 2 to 3; open: none)
        RECOMMENDATION: <an option> | why: <one sentence>              (required unless open)

    An `open` question has a free body (the point, what is understood, what is missing; bullets are text) and no option."""
    problems, lines = [], [l.strip() for l in str(text or "").strip().splitlines() if l.strip()]
    head = re.match(r"^QUESTION\s*\[([\w-]+)\]\s*[*_]*\s*:\s*(.*)$", lines[0]) if lines else None
    if not head or head.group(1) not in QUESTION_KINDS:
        return None, [{"code": "question-tag-missing", "expected": f"QUESTION [{'|'.join(QUESTION_KINDS)}]: <the point>"}]
    kind, point = head.group(1), head.group(2).strip().strip("*_ ")
    options, recommendation, body = [], None, []
    for line in lines[1:]:
        if line.startswith("- ") and kind != "open":  # an open body is free: a bulleted list of what is missing is text
            cells = [c.strip() for c in line[2:].split("|")]
            fields, last = {}, None
            for c in cells[1:]:
                k, _, v = c.partition(":")
                if k.strip().lower() in ("effect", "cost"):
                    last = k.strip().lower()
                    fields[last] = v.strip()
                elif last:  # a `|` inside a sentence: the cell goes on with the field before it
                    fields[last] += " | " + c
            if not cells[0] or not fields.get("effect") or not fields.get("cost"):
                problems.append({"code": "option-malformed", "line": line[:80], "expected": "- <option> | effect: … | cost: …"})
                continue
            options.append({"label": cells[0], "effect": fields["effect"], "cost": fields["cost"]})
        elif re.match(r"^RECOMMENDATION\s*:", line):
            cells = [c.strip() for c in line.split(":", 1)[1].split("|")]
            why_at = next((i for i, c in enumerate(cells) if i and c.lower().startswith("why")), None)
            why = " | ".join([cells[why_at].partition(":")[2].strip()] + cells[why_at + 1:]) if why_at else ""
            if recommendation:
                problems.append({"code": "recommendation-twice"})
            recommendation = {"option": cells[0], "why": why}
        else:
            body.append(line)
    if not point and not (kind == "open" and body):
        problems.append({"code": "question-point-missing"})
    if kind == "open":
        if recommendation:
            problems.append({"code": "open-has-recommendation", "hint": "an open question has no recommendation; closed questions are yes-no or choice"})
        if len(" ".join([point] + body)) > QUESTION_OPEN_MAX:
            problems.append({"code": "open-too-long", "max": QUESTION_OPEN_MAX})
    else:
        if body:
            problems.append({"code": "extra-text", "line": body[0][:80], "hint": "a closed question is the point, its options and a recommendation only"})
        if len(point) > QUESTION_FIELD_MAX:
            problems.append({"code": "field-too-long", "field": "point", "max": QUESTION_FIELD_MAX})
        for i, o in enumerate(options, 1):
            for f in ("effect", "cost"):
                if len(o[f]) > QUESTION_FIELD_MAX:
                    problems.append({"code": "field-too-long", "field": f"option {i} {f}", "max": QUESTION_FIELD_MAX})
            if len(o["label"]) > QUESTION_LABEL_MAX:
                problems.append({"code": "field-too-long", "field": f"option {i} label", "max": QUESTION_LABEL_MAX})
        labels = [o["label"].lower() for o in options]
        if kind == "yes-no" and sorted(labels) != ["no", "yes"]:
            problems.append({"code": "yes-no-options", "hint": "a yes-no question has exactly the options `yes` and `no`; otherwise it is a choice, or open"})
        if kind == "choice":
            if len(options) < 2:
                problems.append({"code": "too-few-options", "min": 2})
            if len(options) > QUESTION_MAX_OPTIONS:
                problems.append({"code": "too-many-options", "max": QUESTION_MAX_OPTIONS, "hint": "past three options the question is open"})
        if {"other", "answer"} & set(labels):
            problems.append({"code": "option-label-reserved", "hint": "`other` and `answer` are the replies a human can always give: name the option otherwise"})
        if len(set(labels)) < len(labels) or len({(o["effect"].lower(), o["cost"].lower()) for o in options}) < len(options):
            problems.append({"code": "options-not-distinct", "hint": "two options with the same label, or the same effect and cost, are not a choice"})
        if not recommendation:
            problems.append({"code": "recommendation-missing"})
        else:
            if recommendation["option"].lower() not in labels:
                problems.append({"code": "recommendation-unknown", "option": recommendation["option"][:40]})
            if not recommendation["why"]:
                problems.append({"code": "recommendation-why-missing"})
            elif len(recommendation["why"]) > QUESTION_FIELD_MAX:
                problems.append({"code": "field-too-long", "field": "why", "max": QUESTION_FIELD_MAX})
    if problems:
        return None, problems
    card = {"kind": kind, "point": point}
    if kind == "open":
        card["body"] = body
    else:
        card["options"] = options
        card["recommendation"] = recommendation
    return card, []


def read_gate_build(root="."):
    """`gate.build` of the project's `.pilot/state.json`: a known mode, else `always`."""
    try:
        with open(os.path.join(root, ".pilot", "state.json"), encoding="utf-8") as handle:
            mode = ((json.load(handle) or {}).get("gate") or {}).get("build")
    except (OSError, ValueError, AttributeError):
        mode = None
    return mode if mode in GATE_BUILD else "always"


def find_ticket(ctx):
    """(id, parsed doc) of `--arg ticket=<TICKET-nnn | BUG-nnn | path>`."""
    key = ctx.need("ticket")
    for tid, (rel, doc) in arch_docs(ctx.root, "TICKET").items():
        if key in (tid, rel):
            return tid, doc
    raise BadArg("ticket", f"no ticket file {key}")


def overview_apps(root):
    """{app: path} of the apps `architecture/OVERVIEW.md` lists (its `Apps` lines with a `path`), the path without `./` or a trailing slash."""
    return overview_apps_at(os.path.join(root, "architecture", "OVERVIEW.md"))


def overview_apps_at(path):
    """`overview_apps` of the overview file at `path`."""
    return overview_apps_in(read_doc(path)) if os.path.isfile(path) else {}


def overview_apps_in(doc):
    """`overview_apps` of an overview already parsed."""
    out = {}
    for line in doc["sections"].get("Apps", []):
        where = str(line["fields"].get("path", "")).strip().strip("`").strip()
        if where and where not in (".", "./"):
            out[line["id"]] = re.sub(r"^\./|/+$", "", where)
    return out


APP_HOMES = ("apps", "packages", "services")  # the folders a monorepo usually keeps its apps in


def app_candidates(root):
    """{path: how found} of the folders that look like apps of a monorepo: the `workspaces` of package.json, the packages of pnpm-workspace.yaml, else the folders under
    `apps/`, `packages/` and `services/`. Only a hint: whether one is an app is the human's, at the technical frame's gate."""
    patterns, how = [], {}
    try:
        with open(os.path.join(root, "package.json"), encoding="utf-8") as handle:
            ws = (json.load(handle) or {}).get("workspaces") or []
        patterns += [(p, "package.json workspaces") for p in (ws.get("packages", []) if isinstance(ws, dict) else ws) if isinstance(p, str)]
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(os.path.join(root, "pnpm-workspace.yaml"), encoding="utf-8") as handle:
            patterns += [(m.group(1), "pnpm-workspace.yaml") for m in re.finditer(r"(?m)^\s*-\s*['\"]?([^'\"#\n]+?)['\"]?\s*$", handle.read())]
    except OSError:
        pass
    if not patterns:
        patterns = [(f"{h}/*", "folder " + h + "/") for h in APP_HOMES]
    for pattern, why in patterns:
        if pattern.startswith("!"):
            continue
        for path in sorted(glob.glob(os.path.join(root, pattern.rstrip("/")))):
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.isdir(path) and not any(part.startswith(".") or part == "node_modules" for part in rel.split("/")):
                how.setdefault(rel, why)
    return how


def undeclared_apps(root):
    """The candidates (`app_candidates`) no app of the overview covers, when there are several candidates (a single one is not a monorepo)."""
    found = app_candidates(root)
    declared = list(overview_apps(root).values())
    return {p: w for p, w in found.items() if not any(p == d or p.startswith(d + "/") for d in declared)} if len(found) > 1 else {}


def files_apps(apps, files):
    """([apps], loose) the path globs `files` fall in: each file belongs to the app with the longest path containing its literal prefix; `loose` when one belongs to none."""
    found, loose = set(), False
    for f in files:
        pre = glob_prefix(f)
        hit = [a for a, p in apps.items() if pre == p or pre.startswith(p + "/")]
        if hit:
            found.add(max(hit, key=lambda a: len(apps[a])))
        else:
            loose = True
    return sorted(found), loose


def front_apps(doc):
    """The apps an RFC or an ADR names in its `apps` frontmatter list (empty: it concerns the whole project)."""
    return [x.strip() for x in (front_value(doc["front"], "apps") or "").strip("[]").split(",") if x.strip()]


def folder_problems(apps_map, rel, doc, prefix):
    """The problems of the placement of an RFC or an ADR (`rel` from the project root or from `architecture/`): its folder is the app's when `apps` names one app,
    the transverse one otherwise; each app is in the overview; an ADR's `applies_to` stays within its apps' paths."""
    if prefix not in APP_KINDS:
        return []
    names, problems = front_apps(doc), []
    rel = re.sub(r"^architecture/", "", rel)
    expected = f"apps/{names[0]}/{prefix.lower()}" if len(names) == 1 else prefix.lower()
    if posixpath.dirname(rel) != expected:
        problems.append(problem("wrong-folder", entry=rel, expected=f"architecture/{expected}"))
    problems += [problem("unknown-app", entry=rel, app=a) for a in names if a not in apps_map]
    if prefix == "ADR" and names and all(a in apps_map for a in names):
        globs = (front_value(doc["front"], "applies_to") or "").strip("[]").replace(" ", "").split(",")
        problems += [problem("applies-to-outside-apps", entry=rel, glob=g) for g in globs if g
                     and not any(glob_prefix(g) == apps_map[a] or glob_prefix(g).startswith(apps_map[a] + "/") for a in names)]
    return problems


def ticket_files(doc):
    return [x.strip().strip("\"'") for x in (front_value(doc["front"], "allowed_files") or "").strip("[]").split(",") if x.strip().strip("\"'")]


def ticket_criteria(ctx, doc):
    """{"FEAT-001#AC1": fields} of the criteria a ticket covers (its `Covers` lines naming a feature criterion); a missing one has no fields (`{}`)."""
    wiki, found = wiki_docs(ctx.root), {}
    for line in doc["sections"].get("Covers", []):
        ref = line["fields"].get("ref", "")
        entry, _, cid = ref.partition("#")
        if entry.startswith("FEAT-"):
            rows = {x["id"]: x["fields"] for x in (wiki[entry][1]["sections"].get("Criteria", []) if entry in wiki else [])}
            found[ref] = rows.get(cid, {})
    return found


def applicable_adrs(ctx, doc):
    """{id: parsed ADR} of the accepted ADRs whose `applies_to` may meet the ticket's `allowed_files`."""
    files = ticket_files(doc)
    return {i: d for i, (_p, d) in arch_docs(ctx.root, "ADR").items() if front_value(d["front"], "status") == "accepted"
            and any(globs_overlap(a, f) for a in (front_value(d["front"], "applies_to") or "").strip("[]").replace(" ", "").split(",") if a for f in files)}


def adr_rules(adrs):
    """{"rule": [ids], "judgment": [{id, says}]} of the rules of those ADRs (`ADR-001#R1`), by how each is verified."""
    found = {"rule": [], "judgment": []}
    for aid, d in sorted(adrs.items()):
        for r in d["sections"].get("Rules", []):
            f = r["fields"]
            if (f.get("by") or "judgment") == "rule":
                found["rule"].append(f"{aid}#{r['id']}")
            else:
                found["judgment"].append({"id": f"{aid}#{r['id']}", "says": f.get("text", "")})
    return found


def smart_gate_reasons(ctx):
    """Why a human has something to decide at the final gate (`gate.build` smart): the run escalated, the dev recorded an assumption, a judge or the validator sent the work back,
    or a criterion the ticket covers is verified `by: judgment` (no test checks it). Empty: nothing asks for one."""
    rec, why = ctx.record or {}, []
    if (ctx.run or {}).get("escalated") or any(h.get("escalated") for h in rec.get("history") or []):  # a resolved escalation stays in the history only
        why.append("escalated")
    if rec.get("assumptions"):
        why.append("assumption")
    if any((rec.get("loops") or {}).get(step) for step in ("judge", "validate")):
        why.append("rework")
    if any((c.get("by") or "").strip() == "judgment" for c in ticket_criteria(ctx, find_ticket(ctx)[1]).values()):
        why.append("judgment")
    return why


@condition("build.gate-required")
@check("build.gate-required")
def gate_required(ctx):
    """--arg ticket=<id>: the build's final human gate applies to this ticket (ok), or `gate-not-required` says why not. `gate.build` of `.pilot/state.json` is `always` (default),
    `features` (only a ticket that covers a feature criterion), `smart` (only when a human has something to decide: see `smart_gate_reasons`) or `never`; the `gate` of the run's data (`run start --data`) overrides it for that run."""
    mode = read_gate_build(ctx.root)
    src = "gate.build"
    if (ctx.run or {}).get("gate") in GATE_BUILD:
        mode, src = ctx.run["gate"], "the run's gate"
    if mode == "never":
        return [problem("gate-not-required", reason=f"{src} is never")]
    if mode == "features" and not ticket_criteria(ctx, find_ticket(ctx)[1]):
        return [problem("gate-not-required", reason=f"{src} is features and the ticket covers no feature criterion")]
    if mode == "smart" and not smart_gate_reasons(ctx):
        return [problem("gate-not-required", reason=f"{src} is smart and nothing asks for a human: no escalation, no assumption, no rework by a judge or validator, no criterion verified by judgment")]
    return []


@condition("build.e2e-required")
@check("build.e2e-required")
def e2e_required(ctx):
    """--arg ticket=<id>: the build's e2e steps apply (ok) when a criterion the ticket covers is verified `by: e2e`, else `e2e-not-required`."""
    crit = ticket_criteria(ctx, find_ticket(ctx)[1])
    if any((c.get("by") or "").strip() == "e2e" for c in crit.values()):
        return []
    return [problem("e2e-not-required", reason="no criterion of the ticket is verified by e2e")]


def claim_branches(root):
    """The ids of the tickets a run claimed (`pilot-claim/build/<id>`: on origin, and here for a project with no remote), or None when git cannot say."""
    local = subprocess.run(["git", "for-each-ref", "--format=%(refname:short)", "refs/heads/pilot-claim/build/"], cwd=root, capture_output=True, text=True)
    if local.returncode != 0:
        return None
    found = {ref.rsplit("/", 1)[-1] for ref in local.stdout.split()}
    has_remote = subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True, text=True).returncode == 0
    if has_remote:
        out = subprocess.run(["git", "ls-remote", "--heads", "origin", "pilot-claim/build/*"], cwd=root, capture_output=True, text=True)
        if out.returncode != 0:
            return None
        found |= {ref.rsplit("/", 1)[-1] for line in out.stdout.splitlines() for ref in line.split()[1:]}
    return sorted(found)


@check("build.claim")
def build_claim(ctx):
    """--arg ticket=<id>: the ticket is `ready`, its `depends_on` tickets are merged (a purged one was), its RFC is not deprecated, every criterion it covers exists and is `specified`
    or `in_build` (`verified` too for a `BUG-` ticket), and no ticket another run claimed has overlapping `allowed_files` without a dependency or a shared lock."""
    tid, doc = find_ticket(ctx)
    tickets, problems = {i: d for i, (_p, d) in arch_docs(ctx.root, "TICKET").items()}, []
    if front_value(doc["front"], "status") != "ready":
        problems.append(problem("not-ready", status=front_value(doc["front"], "status")))
    for dep in front_list(doc, "depends_on"):
        status = front_value(tickets[dep]["front"], "status") if dep in tickets else "merged"
        if status != "merged":
            problems.append(problem("depends-on-failed" if status == "failed" else "depends-on-open", ticket=dep, status=status))
    rfcs = {i: d for i, (_p, d) in arch_docs(ctx.root, "RFC").items()}
    rfc = front_value(doc["front"], "rfc")
    if rfc not in rfcs or front_value(rfcs[rfc]["front"], "status") == "deprecated":
        problems.append(problem("rfc-unusable", rfc=rfc))
    okay = {"specified", "in_build"} | ({"verified"} if tid.startswith("BUG-") else set())
    wiki = wiki_docs(ctx.root)
    for ref in ticket_criteria(ctx, doc):
        entry = ref.split("#")[0]
        if entry not in wiki or front_value(wiki[entry][1]["front"], "status") not in okay:
            problems.append(problem("criteria-not-ready", ref=ref))
    taken = claim_branches(ctx.root)
    if taken is None:
        problems.append(problem("claims-unreadable", info=True))
    mine = ticket_files(doc)
    locks = {x.strip() for x in (front_value(doc["front"], "shared_locks") or "").strip("[]").split(",") if x.strip()}
    for other in taken or []:
        if other == tid or other not in tickets:
            continue
        theirs = ticket_files(tickets[other])
        shared = locks & {x.strip() for x in (front_value(tickets[other]["front"], "shared_locks") or "").strip("[]").split(",") if x.strip()}
        if any(globs_overlap(a, b) for a in mine for b in theirs) and not shared and other not in front_list(doc, "depends_on") and tid not in front_list(tickets[other], "depends_on"):
            problems.append(problem("claim-overlap", ticket=other))
    return problems


def rule_unconfigured(ctx, doc):
    """Whether an app the ticket touches (the project when none) has no `commands.rules`."""
    return any(not project_command(ctx.root, "rules", a) for a in command_targets(ctx.root, ticket_files(doc)))


@check("build.rules")
def build_rules(ctx):
    """--arg ticket=<id>: the rules of the ADRs that apply, by how each is verified: `rules-by-rule` (run by `commands.rules`: no question) and `rules-to-judge` (the exact list the architect
    reviews), both `info`; `rule-unconfigured` fails when a rule is `by: rule` and `commands.rules` is not configured."""
    found = adr_rules(applicable_adrs(ctx, find_ticket(ctx)[1]))
    problems = []
    if found["rule"]:
        problems.append(problem("rules-by-rule", info=True, rules=found["rule"]))
        if rule_unconfigured(ctx, find_ticket(ctx)[1]):
            problems.append(problem("rule-unconfigured", rules=found["rule"]))
    if found["judgment"]:
        problems.append(problem("rules-to-judge", info=True, rules=found["judgment"]))
    return problems


def _results_problems(ctx, rules):
    res = jsonarg(ctx, "results") or {}
    return [problem(code, **({"detail": res.get(key)} if res.get(key) not in (None, True) else {})) for key, code in rules if not res.get(key)]


COMMAND_TIMEOUT = 900  # seconds a project command may run before the check fails it
TAIL_CHARS = 600


def project_command(root, key, app=None):
    """`appCommands.<app>.<key>` of `.pilot/state.json` when `app` has its own, else `commands.<key>`: the command string, or None when absent or empty (nothing is then executed)."""
    try:
        with open(os.path.join(root, ".pilot", "state.json"), encoding="utf-8") as handle:
            state = json.load(handle) or {}
        commands, mine = state.get("commands") or {}, (state.get("appCommands") or {}).get(app) if app else None
    except (OSError, ValueError, AttributeError):
        return None
    for value in ((mine or {}).get(key) if isinstance(mine, dict) else None, commands.get(key)):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def command_targets(root, files):
    """The apps whose commands a change to `files` runs: each app its paths fall in, and None (the project's own command) for a file in no app or when the project has no apps."""
    apps, loose = files_apps(overview_apps(root), files or [])
    return apps + ([None] if loose or not apps else [])


def has_command(root, key):
    """Whether `commands.<key>` is configured for the project or for any app (`appCommands`)."""
    try:
        with open(os.path.join(root, ".pilot", "state.json"), encoding="utf-8") as handle:
            apps = (json.load(handle) or {}).get("appCommands") or {}
    except (OSError, ValueError, AttributeError):
        return False
    return bool(project_command(root, key) or any(project_command(root, key, a) for a in apps))


def run_project_command(root, command):
    """Run a project command from the project root: (ok, exit code or "timeout", tail of its output). Who can edit `.pilot/state.json` controls what runs here."""
    try:
        out = subprocess.run(command, shell=True, cwd=root, capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, "timeout", f"no exit after {COMMAND_TIMEOUT}s"
    return out.returncode == 0, out.returncode, ((out.stdout or "") + (out.stderr or ""))[-TAIL_CHARS:].strip()


def command_problems(ctx, specs, files=None):
    """specs: (command key, problem code). The problems of the configured commands that fail, and the keys that ran: the command's result replaces the one the runner supplied.
    `files` are the change's path globs: the command of each app they fall in runs (the project's own when an app has none, once each), so a failure names its app.
    When one target ran a `test`, `rules` or `e2e` command and another has none, that one is `command-unconfigured`: the supplied boolean no longer covers it."""
    problems, ran = [], set()
    for key, code in specs:
        seen, targets = set(), command_targets(ctx.root, files)
        if key in ("test", "rules", "e2e") and any(project_command(ctx.root, key, a) for a in targets):
            problems += [problem("command-unconfigured", command=key, **({"app": a} if a else {})) for a in targets if not project_command(ctx.root, key, a)]
        for app in targets:
            command = project_command(ctx.root, key, app)
            if command and command not in seen:
                seen.add(command)
                ran.add(key)
                ok, status, tail = run_project_command(ctx.root, command)
                if not ok:
                    problems.append(problem(code, command=key, **({"app": app} if app else {}), detail=f"exit {status}: {tail}" if tail else f"exit {status}"))
    return problems, ran


def git_diff_paths(root, base):
    """The paths the work changed against `base`: the commits (`git diff --name-only <base>...HEAD`), the working tree and the untracked files.
    None when git cannot say (not a repository, unknown base)."""
    def git(*args):
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        return out.stdout.splitlines() if out.returncode == 0 else None
    parts = [git("diff", "--name-only", f"{base}...HEAD"), git("diff", "--name-only", "HEAD"), git("ls-files", "--others", "--exclude-standard")]
    return None if parts[0] is None else sorted({p for part in parts for p in (part or [])})


def test_ref_problem(root, ref):
    """A test reference is `path` or `path::name`: the path is a file of the working tree (inside it), and the name, when given, appears in that file's text."""
    path, _, name = ref.partition("::")
    full = os.path.realpath(os.path.join(root, path))
    if not (full.startswith(os.path.realpath(root) + os.sep) and os.path.isfile(full)):
        return "test-ref-missing"
    if name:
        with open(full, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        for part in name.split("::"):  # `Class::test`, and a parametrised id `test[a-b]` is its base name
            if part.split("[", 1)[0] not in text:
                return "test-name-not-found"
    return None


def merge_scope_problems(root, change_id, files):
    """The `outside-allowed-files` problems of a build PR: its `files` (paths) must stay within the union of the `allowed_paths` of the plan's tickets, the change's own
    folder, the wiki (the merged delta), the architecture (its guidelines) and the generated indexes."""
    from fnmatch import fnmatch
    plan_path = os.path.join(root, "changes", change_id, "plan.md")
    if not os.path.isfile(plan_path):
        return [problem("change-not-found", id=change_id)]
    allowed = [g for t in plan_tickets(read_spec(plan_path)) for g in t["paths"]]
    ok = lambda p: p.startswith((f"changes/{change_id}/", "wiki/", "architecture/")) or is_generated_index(p) or any(fnmatch(p, g) for g in allowed)  # noqa: E731
    return [problem("outside-allowed-files", path=p) for p in files if not ok(p)]


# ---- the source diff against the spec: what build may add that no criterion, RFC element or declared assumption states ------------------
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|__mocks__|mocks?|fixtures?|e2e|specs?|tests-[\w-]+)(/|$)|(^|/)(test_[^/]*|[^/]*_test\.\w+|[^/]*\.(test|spec)\.\w+|conftest\.py)$")
SOURCE_EXT = (".py", ".js", ".jsx", ".mjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".swift", ".vue", ".svelte")
TRIVIAL_NUMBERS = {"0", "1", "2", "-1"}
ENTRY_PATTERNS = (
    re.compile(r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var|interface|type|enum)\s+(\w+)"),
    re.compile(r"\b(?:app|router|server|api|fastify)\.(?:get|post|put|patch|delete|all)\(\s*[\"'`]([^\"'`]+)"),
    re.compile(r"^(?:async\s+)?def\s+([A-Za-z]\w*)\s*\("), re.compile(r"^class\s+([A-Za-z]\w*)"),
    re.compile(r"^@\w+\.(?:route|get|post|put|patch|delete)\(\s*[\"']([^\"']+)"), re.compile(r"\.add_parser\(\s*[\"']([^\"']+)"),
    re.compile(r"^func\s+([A-Z]\w*)\s*\("))


def code_lines_indexed(lines):
    """[(index, line)] of the lines that carry code: comments (line and block), docstrings and imports left out. The state runs over all the lines given."""
    inside, block = None, False
    for n, line in enumerate(lines):
        text = line.strip()
        if block:
            block = "*/" not in text
            continue
        if text.startswith("/*") and "*/" not in text:
            block = True
            continue
        for quote in ('"""', "\'\'\'"):
            if inside == quote or (inside is None and quote in text):
                if text.count(quote) % 2:
                    inside = None if inside == quote else quote
                text = ""
                break
        if inside or not text or text.startswith(("//", "#", "*", "/*", "--", "import ", "from ", "export {", "export *")) or "require(" in text:
            continue
        yield n, line


def code_lines(lines):
    return (line for _n, line in code_lines_indexed(lines))


def added_source_lines(root, base):
    """{path: [added line of code]} of the source files the work changed against `base` (tests, fixtures, `.pilot/` and non-source files left out; an untracked file is wholly added).
    A line inside a docstring or a block comment is not code, judged on the whole file. None when git cannot say."""
    def git(*args):
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        return out.stdout if out.returncode == 0 else None
    fork = (git("merge-base", base, "HEAD") or "").strip()  # the work's own lines: against where the branch left `base`, not its tip
    diff = git("-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-renames", fork) if fork else None
    if diff is None:
        return None
    touched, path, header = {}, None, False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, header = None, True
        elif header and line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            header = False
            match = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)
            if match and path:
                start, count = int(match.group(1)), int(match.group(2) if match.group(2) is not None else 1)
                touched.setdefault(path, set()).update(range(start - 1, start - 1 + count))
    for rel in (git("ls-files", "-z", "--others", "--exclude-standard") or "").split("\0"):
        if not rel:
            continue
        touched[rel] = None  # wholly added
    found = {}
    for rel, added in touched.items():
        if not rel.endswith(SOURCE_EXT) or TEST_PATH.search(rel) or rel.startswith(".pilot/"):
            continue
        try:
            with open(os.path.join(root, rel), encoding="utf-8") as handle:
                lines = handle.read().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        kept = [line for n, line in code_lines_indexed(lines) if added is None or n in added]
        if kept:
            found[rel] = kept
    return found


def spec_text(ctx, doc):
    """What the build may rely on, as one lower-cased text: the ticket, its RFC, the features it covers, the applicable ADRs and the assumptions the run declared."""
    arch, wiki, parts = arch_docs(ctx.root), wiki_docs(ctx.root), []
    rfc = front_value(doc["front"], "rfc")
    rels = [arch[rfc][0]] if rfc in arch else []
    rels += [wiki[line["fields"].get("ref", "").partition("#")[0]][0] for line in doc["sections"].get("Covers", []) if line["fields"].get("ref", "").partition("#")[0] in wiki]
    rels += [arch[i][0] for i in applicable_adrs(ctx, doc) if i in arch]
    for rel in rels + [find_ticket(ctx)[0] and arch[find_ticket(ctx)[0]][0]]:
        try:
            with open(os.path.join(ctx.root, rel), encoding="utf-8") as handle:
                parts.append(re.sub(r"\A---\n.*?\n---\n", "", handle.read(), count=1, flags=re.S))  # the front matter (ids, dates) states nothing
        except OSError:
            continue
    parts += [str(a) for a in (ctx.record.get("assumptions") or [])]
    return "\n".join(parts).lower()


def spec_numbers(text):
    """The numbers a spec text states: standalone ones, not the digits of an id (`TICKET-004`, `AC3`) or of a date."""
    return set(re.findall(r"(?<![\w#-])\d+(?:\.\d+)?(?![\w]|-\d{2}\b)", re.sub(r"(?<=\d)[ \u202f\u00a0,_](?=\d{3}\b)", "", text)))


LITERAL_TOKEN = re.compile(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'|`[^`]*`|(//.*|#.*)|(?<![\w.$#])(-?\d+(?:_\d+)*(?:\.\d+)?)(?![\w.])")
MESSAGE_SINK = re.compile(r"\b(throw|raise|Error|Exception|message|msg|title|label|toast|alert|console|logger|log|warn|print)\b", re.I)
COMMON_NUMBERS = {"100", "1000", "60", "24", "1024"}


def unexplained_literals(lines_by_path, spec):
    """[(path, line, value)] of the numbers (other than 0, 1, 2, -1, the usual 100, 1000, 60, 24, 1024 and an HTTP status) and the messages (a string of two words or more on a line that throws, logs or sets a text)
    the added code writes, whose value no spec text states. A comment's content is not code."""
    numbers, found = spec_numbers(spec), []
    for path, lines in sorted(lines_by_path.items()):
        for line in code_lines(lines):
            for match in LITERAL_TOKEN.finditer(line):
                text, number = (match.group(1) or match.group(2) or "").strip(), match.group(4)
                if number:
                    before = line[:match.start()]
                    if re.search(r"\{\s*(\d+\s*,\s*)?$", before) or ((depth := before.count("[") - before.count("]")) > 0 and re.search(r"[\w)\]]\[[^\[\]]*$", before)):
                        continue  # a regex quantifier, an index or a slice bound is structure, not a constant
                    value = number.replace("_", "")
                    status = re.search(r"status|statusCode", line, re.I) and 100 <= abs(int(float(value))) <= 599
                    if value not in TRIVIAL_NUMBERS | COMMON_NUMBERS and value.lstrip("-") not in numbers and not status:
                        found.append((path, line.strip()[:160], number))
                elif len(text.split()) >= 2 and re.search(r"[A-Za-z]", text) and MESSAGE_SINK.search(line):
                    fixed = [f.strip().lower() for f in re.split(r"\$?\{[^}]*\}|%[sdr]", text) if len(f.strip()) >= 3]  # an interpolated message: its fixed fragments
                    if any(f not in spec for f in fixed):
                        found.append((path, line.strip()[:160], text))
    return found


def unexplained_entry_points(lines_by_path, spec):
    """[(path, name)] of the entry points the added code declares (an export, a route, a command, a top-level definition) whose name no spec text carries: the whole name, or every word of it."""
    words = set(re.findall(r"[a-z0-9]+", spec))
    found = []
    for path, lines in sorted(lines_by_path.items()):
        for line in code_lines(lines):
            for pattern in ENTRY_PATTERNS:
                match = pattern.search(line)
                if not match:
                    continue
                name = match.group(1)
                if name.lower() in spec:
                    continue
                tokens = [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name.replace("/", " ")) if len(t) >= 3]
                if any(not any(w.startswith(t[:5]) for w in words) for t in tokens):
                    found.append((path, name))
    return sorted(set(found))


@condition("build.entry-points-unexplained")
def entry_points_unexplained(ctx):
    """The judge applies (ok) when the source diff adds an entry point no spec text names; else `no-entry-point-unexplained`: nothing is left for a judge to read."""
    lines = added_source_lines(ctx.root, ctx.args.get("base", "origin/main"))
    if lines is None or unexplained_entry_points(lines, spec_text(ctx, find_ticket(ctx)[1])):
        return []
    return [problem("no-entry-point-unexplained")]


@check("build.check")
def build_check(ctx):
    """--arg ticket=<id> --arg results=<json: tests_ok, rules_ok, assumptions_declared, test_refs {criterion id: ["path" | "path::name"]}, diff_paths (used only when git cannot answer)> [--arg base=origin/main]
    The diff is computed here from git against `base` and must stay within the ticket's `allowed_files` (`outside-allowed-files`). Each criterion the ticket covers whose `by` is `test` (the default)
    has a test reference naming an existing file, and the name after `::` appears in it. The project's `commands.test`, `commands.rules`, `commands.mutation` (`mutants-survived`) and `commands.coverage`
    (`changed-lines-uncovered`), when configured, are run here and replace `tests_ok` / `rules_ok`; a rule `by: rule` of an applicable ADR with no `commands.rules` is `rule-unconfigured`."""
    res = jsonarg(ctx, "results")
    _tid, doc = find_ticket(ctx)
    problems, ran = command_problems(ctx, (("test", "tests-failing"), ("rules", "rules-failing"), ("mutation", "mutants-survived"), ("coverage", "changed-lines-uncovered")), ticket_files(doc))
    supplied = (("tests_ok", "tests-failing", "test"), ("rules_ok", "rules-failing", "rules"))
    problems += _results_problems(ctx, tuple((k, c) for k, c, cmd in supplied if cmd not in ran) + (("assumptions_declared", "assumptions-undeclared"),))
    if adr_rules(applicable_adrs(ctx, doc))["rule"] and rule_unconfigured(ctx, doc):
        problems.append(problem("rule-unconfigured"))
    from fnmatch import fnmatch
    diff = git_diff_paths(ctx.root, ctx.args.get("base", "origin/main"))
    if diff is None:
        diff = res.get("diff_paths", [])
        problems.append(problem("diff-from-supplied-paths", info=True))  # git could not answer: the diff below is the dev's own list
    root = os.path.realpath(ctx.root)
    results_arg = str(ctx.args.get("results", ""))
    own = os.path.relpath(os.path.realpath(os.path.join(root, results_arg)), root) if results_arg and not results_arg.lstrip().startswith(("{", "[")) else None  # the results file this check reads and PILOT's own `.pilot/` files are not the work
    diff = [p for p in diff if os.path.normpath(p) != own and not p.startswith(".pilot/") and not is_generated_index(p)]
    files = ticket_files(doc)
    problems += [problem("outside-allowed-files", path=p) for p in diff if not any(fnmatch(p, g) for g in files)]
    refs = res.get("test_refs", {})
    for cid, fields in ticket_criteria(ctx, doc).items():
        if (fields.get("by") or "test").strip() != "test":
            continue
        if not refs.get(cid):
            problems.append(problem("criterion-without-test", id=cid))
        for ref in refs.get(cid) or []:
            code = test_ref_problem(ctx.root, ref)
            if code:
                problems.append(problem(code, id=cid, ref=ref))
    added = added_source_lines(ctx.root, ctx.args.get("base", "origin/main"))
    if added is None:
        problems.append(problem("source-scan-skipped", info=True, reason="git cannot diff against the base: literals and entry points are not scanned"))
    elif added:
        spec = spec_text(ctx, doc)
        problems += [problem("literal-unexplained", path=p, line=ln, value=v, hint="state it in a criterion or the RFC, or declare it: `run note --assumption`") for p, ln, v in unexplained_literals(added, spec)]
        problems += [problem("entry-point-unexplained", info=True, path=p, name=n) for p, n in unexplained_entry_points(added, spec)]  # the judge reads these
    return problems


@check("build.check-2")
def e2e_check(ctx):
    """--arg ticket=<id> --arg results=<json: e2e_ok, e2e_refs {criterion id: [tests]}>: each criterion the ticket covers with `by: e2e` has a test reference carrying that id (`FEAT-001#AC1`) in its name (`path::name`: a reference without `::` is a problem)"""
    res = jsonarg(ctx, "results")
    res["criteria_e2e"] = [c for c, f in ticket_criteria(ctx, find_ticket(ctx)[1]).items() if (f.get("by") or "").strip() == "e2e"]
    problems, ran = command_problems(ctx, (("e2e", "e2e-failing"),), ticket_files(find_ticket(ctx)[1]))  # a configured `commands.e2e` is run here, the supplied `e2e_ok` is then ignored
    if "e2e" not in ran:
        problems += _results_problems(ctx, (("e2e_ok", "e2e-failing"),))
    refs = res.get("e2e_refs", {})
    problems += [problem("criterion-without-e2e", id=c) for c in res.get("criteria_e2e", []) if not refs.get(c)]
    return problems + [problem("e2e-test-without-criterion-id", id=c, ref=ref) for c in res.get("criteria_e2e", []) for ref in refs.get(c) or []
                       if "::" not in str(ref) or not re.search(r"(?<![\w-])" + re.escape(c) + r"(?!\d)", str(ref).split("::", 1)[1])]


@check("build.decision")
def review_decision(ctx):
    """--arg reviews=<json: [{persona, verdict, defects: [{class, blocking, text}]}]>: the blocking defects, by class"""
    return [problem("blocking-defect", persona=r.get("persona"), class_=d.get("class"), text=str(d.get("text", ""))[:120])
            for r in jsonarg(ctx, "reviews", []) for d in r.get("defects", []) if d.get("blocking")]


CI_WAIT, CI_POLL = 600, 15  # seconds: how long a `*.pr-ci` check waits for the CI, and the interval between two reads
_sleep = time.sleep  # replaced by the tests


@check("build.pr-ci", gh=True)
def pr_ci_check(ctx):
    """[--arg pr=N: else the PR `pr open --run` noted in the run] [--arg wait=<seconds>, default `CI_WAIT`]: waits while the CI is pending or has no check yet, then the
    verdict of `pilot.py pr ci`: green (ok), `ci-red` (`failed` lists the checks, at once), `ci-timeout` (still not settled when `wait` is spent), `ci-no-pr` (no PR known)."""
    number = ctx.args.get("pr") or ctx.run.get("pr")
    if not number:
        return [problem("ci-no-pr", hint="`pilot.py pr open --run <run>` notes the PR in the run, or pass --arg pr=<n>")]
    wait, waited = int(ctx.args.get("wait", CI_WAIT)), 0
    while True:
        verdict = ctx.machine.pr_ci(int(number))
        if verdict["ci"] == "green":
            return []
        if verdict["ci"] == "red":
            return [problem("ci-red", failed=verdict["failed"])]
        if waited >= wait:
            return [problem("ci-timeout", last="ci-no-check-yet" if verdict.get("ci_reason") else "ci-pending", waiting=verdict["waiting"], waited=waited)]
        _sleep(CI_POLL)
        waited += CI_POLL


CHECKS["design-system.pr-ci"] = CHECKS["technical-frame.pr-ci"] = pr_ci_check
NEEDS_GH.update(("design-system.pr-ci", "technical-frame.pr-ci"))


CASES_PATH = os.path.join(".pilot", "accept", "cases.json")
SCENARIO_KEY = re.compile(r"[a-z][a-z0-9-]*#R\d+\.\d+")


def accept_scope(ctx):
    """(capability, [requirement ids], {`cap#R4.1`: scenario block with its requirement}) of `--arg target=<capability | capability#R4>`: the requirements not yet verified for their current block."""
    target = ctx.need("target")
    cap, _, rid = target.partition("#")
    path = os.path.join(ctx.root, "wiki", cap + ".md")
    if not os.path.isfile(path):
        raise BadArg("target", f"no capability {cap}")
    reqs = wiki_requirements(read_spec(path))
    if rid and rid not in reqs:
        raise BadArg("target", f"no requirement {target}")
    pending = {k.split("#")[1] for k in unverified_requirements(ctx.root, cap)}
    ids = [r for r in reqs if (r == rid if rid else r in pending)]
    scenarios = {f"{cap}#{c['id']}": {"requirement": r, "block": c} for r in ids for c in reqs[r]["children"] if c["type"] == "Scenario"}
    return cap, ids, scenarios


def scenario_case(key, info):
    block = info["block"]
    return {"id": "K" + key.split("#")[1][1:].replace(".", "_"), "source": key, "scenario": block["name"], "given": steps_of(block, "GIVEN"), "when": steps_of(block, "WHEN"),
            "then": steps_of(block, "THEN") + steps_of(block, "AND"), "by": (steps_of(block, "BY") or ["test"])[0], "how": ""}


def steps_of(block, keyword):
    """The texts of the `**KEYWORD**` lines of a scenario block, in order."""
    out = []
    for line in block["text"].splitlines():
        m = re.match(r"\s*[-*]\s+\*\*" + keyword + r"\*\*\s*(.*)$", line)
        if m:
            out.append(m.group(1).strip())
    return out


@check("accept.eligibility")
def accept_eligibility(ctx):
    """--arg target=<capability | capability#R4> --arg deployed=<json: version, contains [commits], healthy> [--arg persona=P3] --arg executant=human|ai
    The target exists on the wiki and has requirements to verify (`already-verified` otherwise), the deployed version contains the last commit that touched the capability (`not-deployed`),
    the environment is healthy, the persona exists, an AI executant is refused (`human-required`) when a scenario is `BY human`."""
    try:
        cap, ids, scenarios = accept_scope(ctx)
    except BadArg as err:
        return [problem("target-not-found", detail=str(err))]
    problems = []
    if not ids:
        problems.append(problem("already-verified", capability=cap))
    dep = jsonarg(ctx, "deployed")
    if dep is None:
        return problems + [problem("deployed-missing")]
    last = _git(ctx.root, "log", "-1", "--format=%H", "--", f"wiki/{cap}.md").strip()
    if last and last not in set(dep.get("contains", [])):
        problems.append(problem("not-deployed", commit=last))
    if not dep.get("healthy", True):
        problems.append(problem("environment-unhealthy"))
    persona = ctx.args.get("persona")
    if persona and persona != "none" and persona not in persona_ids(ctx.root):
        problems.append(problem("unknown-persona", persona=persona))
    if ctx.args.get("executant") == "ai" and any(case["by"] == "human" for case in (scenario_case(k, v) for k, v in scenarios.items())):
        problems.append(problem("human-required"))
    return problems


@check("accept.cases")
def accept_cases(ctx):
    """--arg target=<capability | capability#R4>: an action. Writes `.pilot/accept/cases.json`, one case per scenario of the requirements to verify, GIVEN / WHEN / THEN copied verbatim; the QA only adds `how`."""
    cap, ids, scenarios = accept_scope(ctx)
    cases = [scenario_case(k, v) for k, v in scenarios.items()]
    write_text(os.path.join(ctx.root, CASES_PATH), json.dumps({"target": ctx.need("target"), "cases": cases}, ensure_ascii=False, indent=1) + "\n")
    return [problem("cases-written", info=True, cases=len(cases), requirements=ids)]


@check("accept.check")
def accept_plan_check(ctx):
    """--arg target=<capability | capability#R4>: the case file (`.pilot/accept/cases.json`) ties each case to a scenario (`case-without-source`), has one per scenario (`scenario-without-case`) and leaves
    GIVEN / WHEN / THEN as written (`case-altered`)."""
    path = os.path.join(ctx.root, CASES_PATH)
    if not os.path.isfile(path):
        return [problem("cases-missing")]
    plan = json.loads(read_text(path))
    problems = validate_json(plan, formats()["formats"]["recipe-plan"]["json"])
    if problems:
        return problems
    _cap, _ids, scenarios = accept_scope(ctx)
    wanted = {k: scenario_case(k, v) for k, v in scenarios.items()}
    got = {c["source"]: c for c in plan["cases"]}
    out = [problem("case-without-source", source=s) for s in sorted(set(got) - set(wanted))] + [problem("scenario-without-case", source=s) for s in sorted(set(wanted) - set(got))]
    out += [problem("case-altered", source=s) for s in sorted(set(got) & set(wanted)) if any(got[s].get(f) != wanted[s][f] for f in ("given", "when", "then", "by"))]
    return out


@check("accept.dossier")
def accept_dossier(ctx):
    """--arg record=<json or path to a JSON file>: every case of `.pilot/accept/cases.json` has a result, with its proof or a comment."""
    rec = jsonarg(ctx, "record")
    problems = validate_json(rec, formats()["formats"]["recipe-record"]["json"])
    if problems:
        return problems
    plan = json.loads(read_text(os.path.join(ctx.root, CASES_PATH)))
    done = {r["case"]: r for r in rec["results"]}
    for case in plan["cases"]:
        r = done.get(case["id"])
        if r is None:
            problems.append(problem("case-without-result", case=case["id"]))
        elif not (r.get("proof") or r.get("comment")):
            problems.append(problem("result-without-proof", case=case["id"]))
    return problems


@condition("accept.gate-required")
@check("accept.gate-required")
def accept_gate_required(ctx):
    """--arg target --arg record=<json>: with an AI executor only (a human's verdict is the validation). `always` opens it; `smart` opens on a failed case, an assumption to settle or a rework."""
    if ctx.args.get("executant") == "human":
        return [problem("gate-not-required", gate="accept", reason="a human executor decides")]
    rec = jsonarg(ctx, "record", {}) or {}
    failed = any(r.get("result") == "ko" for r in rec.get("results", []))
    return gate_verdict(ctx, "accept", lambda: (["failed-case"] if failed else []) + record_reasons(ctx))


def run_name(ctx):
    """`<workflow>/<target>` of the run a check belongs to, from its record (`accept` when the check runs outside one)."""
    rec = ctx.record or {}
    return f"{rec['workflow']}/{(rec.get('target') or [''])[0]}" if rec.get("workflow") else "accept"


def fix_plan_text(cid, run, title, failures):
    """The `plan.md` of the `kind: fix` change a recette creates: one ticket per failed scenario."""
    lines = ["---", f"id: {cid}", "kind: fix", f"title: {title}", f"description: corrections of the recette {run}", f"from: {run}", "---", "## Intent", f"Fix the scenarios that failed the recette {run}.", "## Technical Decisions", "## Tickets"]
    for n, f in enumerate(failures, 1):
        lines += [f"### TCK-{n:02d} Fix {f['source']}", "- layer: code", "- kind: code", f"- covers: {f['source']}", "- depends_on:", f"- allowed_paths: {', '.join(f['paths'])}",
                  f"- check: {f['check']}", "- do:", f"  - make the scenario pass: {f['comment']}", "- exit:", f"  - the scenario {f['source']} passes"]
    return "\n".join(lines) + "\n"


@check("accept.record")
def accept_record(ctx):
    """--arg target --arg record=<json> --arg version=<app version> [--arg by=<login>]: an action. The scenarios whose cases passed mark their requirement `verified` (every scenario of a requirement ok) in `wiki/verified.json`;
    the failed ones create a `kind: fix` change (one ticket per failed scenario, `allowed_paths` the files the delivering commit touched), checked by the plan checks before it is written."""
    rec = jsonarg(ctx, "record")
    cap, ids, scenarios = accept_scope(ctx)
    plan = json.loads(read_text(os.path.join(ctx.root, CASES_PATH)))
    results = {r["case"]: r for r in rec["results"]}
    failed = [c for c in plan["cases"] if results.get(c["id"], {}).get("result") != "ok"]
    failed_reqs = {c["source"].split("#")[1].split(".")[0] for c in failed}
    ok_keys = [f"{cap}#{r}" for r in ids if r not in failed_reqs]
    out = []
    if ok_keys:
        meta = {"app_version": ctx.args.get("version", ""), "by": ctx.args.get("by", rec.get("validated_by", "")), "executor": rec["executant"], "persona": rec.get("persona"), "run": run_name(ctx)}
        res = verified_update(ctx.root, ok_keys, meta)
        if not res["ok"]:
            return [problem("verified-not-written", **{k: v for k, v in res.items() if k != "ok"})]
        out.append(problem("verified", info=True, requirements=ok_keys))
    if failed:
        last = _git(ctx.root, "log", "-1", "--format=%H", "--", f"wiki/{cap}.md").strip()
        files = [f for f in _git(ctx.root, "show", "--name-only", "--format=", last).split() if not f.startswith(("wiki/", "changes/", "architecture/"))] if last else []
        if not files:
            return out + [problem("no-allowed-paths", capability=cap, hint="no file of the delivering commit is code: the human names the paths")]
        paths = sorted({os.path.dirname(f) + "/**" if os.path.dirname(f) else f for f in files})
        check_cmd = project_command(ctx.root, "test") or "true"
        cid = change_next_id(ctx.root)
        rows = [{"source": c["source"], "paths": paths, "check": check_cmd, "comment": results.get(c["id"], {}).get("comment") or "see the recette record"} for c in failed]
        text = fix_plan_text(cid, run_name(ctx), f"Fix {cap}", rows)
        doc = parse_spec(text)
        found = plan_problems(doc, cid, None, wiki_specs(ctx.root), {}, None, None, {})
        if found:
            return out + [problem("fix-plan-invalid", problems=[p["code"] for p in found])]
        write_text(os.path.join(ctx.root, "changes", cid, "plan.md"), text)
        out.append(problem("fix-change-created", info=True, change=cid, tickets=len(rows)))
    return out


def component_duplicates(doc, previous):
    """`component-duplicate` for each pair of components of one category with the same non-empty tokens, when one of the two is new or changed since `previous`."""
    def shape(d):
        return {c["id"]: (c["fields"].get("category"), frozenset(x.strip() for x in c["fields"].get("tokens", "").split(",") if x.strip()))
                for c in (d or {"sections": {}})["sections"].get("Components", [])}
    now, before = shape(doc), shape(previous)
    ids = sorted(now)
    return [problem("component-duplicate", components=[a, b]) for i, a in enumerate(ids) for b in ids[i + 1:]
            if now[a] == now[b] and now[a][1] and (before.get(a) != now[a] or before.get(b) != now[b])]


@check("design-system.check")
def design_check(ctx):
    """--arg entry=<path>"""
    doc = ctx.doc("entry")
    problems = validate_markdown("design-entry", doc, ctx)
    problems += [problem("missing-frontmatter", key=k) for k in ("id", "title", "description") if not front_value(doc["front"], k)]
    tokens = {t["id"]: t["fields"] for t in doc["sections"].get("Tokens", [])}
    for tid, f in tokens.items():
        for theme in ("light", "dark"):
            if f.get(theme) is None:
                problems.append(problem("theme-incomplete", token=tid, theme=theme))
        on = f.get("on")
        if on:
            if on not in tokens:
                problems.append(problem("unknown-token", token=tid, on=on))
                continue
            for theme in ("light", "dark"):
                fg, bg = f.get(theme, ""), tokens[on].get(theme, "")
                if HEX_RE.match(fg) and HEX_RE.match(bg) and contrast(fg, bg) < 4.5:
                    problems.append(problem("contrast-below-aa", token=tid, on=on, theme=theme, ratio=round(contrast(fg, bg), 2)))
    seen = {}
    for tid, f in tokens.items():
        key = (f.get("light"), f.get("dark"))
        if key in seen:
            problems.append(problem("duplicate-value", tokens=[seen[key], tid]))
        seen[key] = tid
    required = formats()["formats"]["design-entry"]["required_states"]
    for c in doc["sections"].get("Components", []):
        have = {s.strip() for s in c["fields"].get("states", "").split(",")}
        missing = [s for s in required.get(c["fields"].get("category"), []) if s not in have]
        if missing:
            problems.append(problem("states-missing", component=c["id"], states=missing))
        problems += [problem("unknown-token", component=c["id"], token=t.strip()) for t in c["fields"].get("tokens", "").split(",")
                     if t.strip() and t.strip() not in tokens]
    problems += component_duplicates(doc, ctx.previous("entry"))
    return problems


def design_gate(ctx, name, always, extra):
    def why():
        out = record_reasons(ctx)
        if extra(ctx):
            out.append("existing-element-changed" if name == "gate" else "uncovered")
        return out
    return gate_verdict(ctx, "design-system." + name, why, always)


def design_elements(doc):
    """{id: (category, tokens, states, light, dark)} of the tokens and components of a design-system document (None: {})."""
    out = {}
    for sec in ("Tokens", "Components"):
        for x in (doc or {"sections": {}})["sections"].get(sec, []):
            out[x["id"]] = tuple(sorted(x["fields"].items()))
    return out


def design_entry_changed(ctx):
    """Whether the entry modifies or removes a token or a component that `main` already has."""
    before = design_elements(ctx.previous("entry"))
    now = design_elements(ctx.doc("entry"))
    return any(now.get(i) != v for i, v in before.items())


@condition("design-system.gate-required")
@check("design-system.gate-required")
def design_gate_required(ctx):
    """--arg entry=<path>: gate 1. Under `always` it opens; under `smart` on a challenge, an assumption, a rework, or a change to an existing token or component (a plain addition passes)."""
    return design_gate(ctx, "gate", True, design_entry_changed)


@condition("design-system.gate-2-required")
@check("design-system.gate-2-required")
def design_gate_2_required(ctx):
    """--arg entry=<path>: gate 2. Under `always` it opens; under `smart` on a challenge, an assumption or a rework."""
    return design_gate(ctx, "gate-2", True, lambda _ctx: False)


@check("design-system.check-2")
def design_results_check(ctx):
    """--arg results=<json: build_ok, theme_identical, a11y_violations [], rules_ok, examples_ok, rule_nonempty> --arg entry=<path> --arg captures=<json list of the capture file names>:
    `capture-missing` for each state of each component of the entry with no capture whose name starts with `<Component>-<state>` (any case, any extension)"""
    res = jsonarg(ctx, "results")
    problems = _results_problems(ctx, (("build_ok", "build-failing"), ("theme_identical", "theme-edited-by-hand"),
                                       ("rules_ok", "rules-failing"), ("examples_ok", "examples-failing"), ("rule_nonempty", "empty-rule")))
    names = [os.path.splitext(os.path.basename(str(c)))[0].lower() for c in ctx.json("captures")]
    for c in ctx.doc("entry")["sections"].get("Components", []):
        for state in (s.strip() for s in c["fields"].get("states", "").split(",") if s.strip()):
            if not any(n.startswith(f"{c['id']}-{state}".lower()) for n in names):
                problems.append(problem("capture-missing", component=c["id"], state=state))
    return problems + [problem("a11y-violation", detail=v) for v in res.get("a11y_violations", [])]


@check("proto.check")
def proto_check(ctx):
    """--arg html=<path> --arg parcours=a,b [--arg render=<json: tap_ok, contrast_ok, keyboard_ok, unreachable []>] [--arg tokens=<design entry path>]"""
    with open(ctx.path("html"), encoding="utf-8") as handle:
        html = handle.read()
    problems = []
    if not html.strip():
        problems.append(problem("empty"))
    if len(html.encode("utf-8")) > PROTO_BYTES:
        problems.append(problem("too-large", bytes=len(html.encode("utf-8"))))
    scan = re.sub(r'xmlns(?::\w+)?\s*=\s*"[^"]*"', "", html)
    problems += [problem("not-self-contained", what=label) for pattern, label in PROTO_FORBIDDEN if pattern.search(scan)]
    if not re.search(r"<meta[^>]+name=[\"']viewport", html, re.I):
        problems.append(problem("no-viewport"))
    covered = set(re.findall(r'data-parcours="([^"]+)"', html))
    covered = {p for group in covered for p in group.split()}
    problems += [problem("parcours-without-screen", parcours=p) for p in csv(ctx, "parcours") if p not in covered]
    problems += [problem("screen-without-parcours", screen=s) for s in screens_without_parcours(html)]
    render = jsonarg(ctx, "render", None)
    if render is None:
        problems.append(problem("not-rendered"))
    else:
        problems += [problem(code) for key, code in (("tap_ok", "tap-targets-below-44px"), ("contrast_ok", "contrast-below-aa"),
                                                      ("keyboard_ok", "not-keyboard-usable")) if not render.get(key)]
        problems += [problem("unreachable", what=u) for u in render.get("unreachable", [])]
    if "tokens" in ctx.args:
        tokens = ctx.doc("tokens")["sections"].get("Tokens", [])
        known = {v.lower() for t in tokens for v in (t["fields"].get("light"), t["fields"].get("dark")) if v}
        used = sorted({c.lower() for c in re.findall(r"#[0-9a-fA-F]{3,6}\b", html)} - known)
        if used:
            problems.append({"code": "outside-design-system", "values": used, "info": True})
    return problems


# ---- wait conditions (evaluated by the engine at entry and at each resume) -------------------------------
@condition("ticket-deps-merged")
def ticket_deps_merged(ctx):
    """Every `depends_on` ticket of the run's ticket is `merged` (a purged one was). A `failed` one is not waited for: `build.claim` refuses it right after."""
    tid, doc = find_ticket(ctx)
    tickets = {i: d for i, (_p, d) in arch_docs(ctx.root, "TICKET").items()}
    return [problem("depends-on-open", ticket=dep, status=front_value(tickets[dep]["front"], "status")) for dep in front_list(doc, "depends_on")
            if dep in tickets and front_value(tickets[dep]["front"], "status") not in ("merged", "failed")]


@condition("design-system-exists")
def design_system_exists(ctx):
    """The project has a design system: `architecture/design-system.md` with at least one token."""
    try:
        if read_doc(os.path.join(ctx.root, "architecture", "design-system.md"))["sections"].get("Tokens"):
            return []
    except (OSError, ValueError, KeyError):
        pass
    return [problem("design-system-missing")]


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


def block_text(block):
    """What the grammar and the checks read of a block: its heading, prose and bullets, children included."""
    return block["text"]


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
                out += [dict(p, operation=op) for p in (requirement_problems(b, flow) if kind == "Requirement" else persona_block_problems(b))]
                continue
            if wiki is None:
                out.append(problem("capability-not-found", **tag))
            elif b["id"] not in existing:
                out.append(problem("requirement-not-found", **tag))
            if op == "MODIFIED":
                out += [dict(p, operation=op) for p in (requirement_problems(b, flow) if kind == "Requirement" else persona_block_problems(b))]
            elif not (bullet_value(b, "REASON") or "").strip():
                out.append(problem("removed-without-reason", **tag))
            if require_base:
                base = bullet_value(b, "base")
                if base is None:
                    out.append(problem("base-missing", **tag))
                elif b["id"] in existing and base != fingerprint(existing[b["id"]]):
                    out.append(problem("base-changed", **tag))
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


def stamp_base(delta_text, wiki, kind="Requirement"):
    """The delta's text with the `- base: <fingerprint>` line written under each MODIFIED / REMOVED heading (replacing a previous one), from the current wiki. Written by code, never by the agent."""
    doc = parse_spec(delta_text)
    existing = wiki_requirements(wiki, kind) if wiki else {}
    todo = [b for op in ("MODIFIED", "REMOVED") for b in delta_operations(doc)[op] if b["id"] in existing]
    for b in sorted(todo, key=lambda x: -x["line"]):  # bottom first: the line numbers above stay valid
        body = [l for l in b["text"].splitlines() if not BASE_RE.match(l)]
        head = [body[0], "- base: " + fingerprint(existing[b["id"]])]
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


def apply_delta(wiki_text, delta_text, kind="Requirement"):
    """(new wiki text, problems): ADDED blocks appended to `## Requirements`, MODIFIED replaced, REMOVED deleted, the `base` fingerprints checked against `wiki_text` (`base-changed`
    refuses the merge). `wiki_text` None is a new capability: `new_capability_text`."""
    delta = parse_spec(delta_text)
    if wiki_text is None:
        problems = delta_problems(delta, None, kind=kind) if kind == "Requirement" else [problem("capability-not-found")]
        return (new_capability_text(delta_text) if not problems else None), problems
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


# -- the change and its plan -------------------------------------------------------------------------------
CHG_ID = re.compile(r"CHG-\d{3,}")
TCK_ID = re.compile(r"TCK-\d+")
SPECIAL_TARGETS = ("VISION", "personas")


def change_problems(doc, folder, spec_files=None, wiki=None, extra_files=()):
    """`changes/<ID>/change.md`: `folder` is the directory name, `spec_files` {capability: parsed delta} of `specs/`, `wiki` {capability: parsed wiki file}, `extra_files` the names present
    besides (`VISION.md`). One spec file per capability target and no other; every delta valid against its wiki file."""
    out, front = [], doc["front"]
    spec_files, wiki = spec_files or {}, wiki or {}
    if not CHG_ID.fullmatch(front.get("id", "")):
        out.append(problem("bad-id", id=front.get("id")))
    elif front["id"] != folder:
        out.append(problem("id-not-folder", id=front["id"], folder=folder))
    if front.get("status") not in ("draft", "approved"):
        out.append(problem("bad-status", value=front.get("status")))
    dep = front.get("depends_on", "")
    if dep and not CHG_ID.fullmatch(dep):
        out.append(problem("bad-depends-on", value=dep))
    targets = as_list(front.get("targets"))
    if not targets:
        out.append(problem("missing-frontmatter", key="targets"))
    intent = spec_section(doc, "Intent")
    if intent is None or not intent["prose"].strip():
        out.append(problem("missing-intent"))
    caps = [t for t in targets if t not in SPECIAL_TARGETS]
    out += [problem("spec-missing", capability=c) for c in caps if c not in spec_files]
    out += [problem("spec-not-targeted", capability=c) for c in spec_files if c not in caps and c != "personas"]
    if "VISION" in targets and "VISION.md" not in extra_files:
        out.append(problem("vision-file-missing"))
    if "VISION.md" in extra_files and "VISION" not in targets:
        out.append(problem("vision-not-targeted"))
    if "personas" in targets and "personas" not in spec_files:
        out.append(problem("spec-missing", capability="personas"))
    for cap, delta in spec_files.items():
        if cap == "personas":
            out += [dict(p, capability=cap) for p in delta_problems(delta, wiki.get("personas"), kind="Persona")]
            continue
        base = wiki.get(cap)
        out += [dict(p, capability=cap) for p in delta_problems(delta, base, flow=(base["front"].get("kind") if base else delta["front"].get("kind")) == "flow")]
    return out


def covers_scenarios(ref, blocks):
    """The scenario ids a `covers` entry (`recherche#R4` or `recherche#R4.1`) stands for, against {capability: {requirement id: Block}}; None when it does not resolve."""
    cap, _, rest = ref.partition("#")
    reqs = blocks.get(cap)
    if reqs is None or not rest:
        return None
    rid = rest.split(".")[0]
    if rid not in reqs:
        return None
    scenarios = [c["id"] for c in reqs[rid]["children"] if c["type"] == "Scenario"]
    if "." in rest:
        return [f"{cap}#{rest}"] if rest in scenarios else None
    return [f"{cap}#{s}" for s in scenarios]


def ticket_view(block):
    """A plan ticket as a dict: scalar fields, the list fields split, `do` and `exit` as lists."""
    def val(key):
        return bullet_value(block, key) or ""
    return {"id": block["id"], "title": block["name"], "layer": val("layer"), "scope": val("scope"), "kind": val("kind") or "code",
            "covers": as_list(val("covers")), "decisions": as_list(val("decisions")), "depends_on": as_list(val("depends_on")),
            "paths": as_list(val("allowed_paths")), "context": as_list(val("context")), "check": val("check"), "design": as_list(val("design")),
            "locks": as_list(val("locks")), "gate": val("gate"), "done": val("done"), "from": val("from"), "source": val("source"),
            "do": (bullet(block, "do") or {}).get("items", []), "exit": (bullet(block, "exit") or {}).get("items", []), "line": block["line"]}


def plan_tickets(doc):
    return [ticket_view(b) for sec in ("Tickets", "Corrections") for b in spec_blocks(doc, sec)]


def depends_closure(tickets):
    """{id: set of every ticket it depends on, transitively}."""
    direct = {t["id"]: set(t["depends_on"]) for t in tickets}
    out = {}
    for tid in direct:
        seen, todo = set(), list(direct[tid])
        while todo:
            d = todo.pop()
            if d not in seen:
                seen.add(d)
                todo += list(direct.get(d, ()))
        out[tid] = seen
    return out


def plan_fingerprint(text):
    """`sha256:…` of a plan with its `## Corrections` section left out: recorded at the gate T, checked again at the closing."""
    kept, skip = [], False
    for line in text.splitlines():
        m = re.match(r"^##\s+(.*?)\s*$", line)
        if m:
            skip = m.group(1) == "Corrections"
        if not skip:
            kept.append(line)
    return "sha256:" + hashlib.sha256(" ".join(" ".join(kept).split()).encode("utf-8")).hexdigest()


def critical_tickets(tickets, critical_paths):
    """The ids of the tickets whose `allowed_paths` meet a `critical_paths` glob of the project: they get a ticket gate, imposed by code."""
    return sorted(t["id"] for t in tickets if any(globs_overlap(p, c) for p in t["paths"] for c in critical_paths))


def plan_problems(doc, folder, change=None, wiki=None, deltas=None, apps=None, design=None, open_paths=None):
    """`changes/<ID>/plan.md` against what surrounds it. `change` is the parsed change.md (None for a technical or fix change), `wiki` {capability: parsed file}, `deltas` {capability: parsed delta},
    `apps` the app ids of the overview (vocabulary of `scope`), `design` the set of token and component ids of the design system (None: not checked), `open_paths` {branch: [globs]} the other open changes."""
    out, front = [], doc["front"]
    wiki, deltas, open_paths = wiki or {}, deltas or {}, open_paths or {}
    kind = front.get("kind")
    if not CHG_ID.fullmatch(front.get("id", "")):
        out.append(problem("bad-id", id=front.get("id")))
    elif front["id"] != folder:
        out.append(problem("id-not-folder", id=front["id"], folder=folder))
    for key in ("title", "description"):
        if not front.get(key):
            out.append(problem("missing-frontmatter", key=key))
    if kind not in spec_formats()["plan_kinds"]:
        out.append(problem("bad-kind", value=kind))
    if kind == "fix" and not front.get("from"):
        out.append(problem("fix-without-origin"))
    if kind == "functional" and change is None:
        out.append(problem("functional-without-change"))
    if kind in ("technical", "fix"):
        intent = spec_section(doc, "Intent")
        if intent is None or not intent["prose"].strip():
            out.append(problem("missing-intent"))
        if deltas:
            out.append(problem("delta-in-" + kind + "-change"))
    dep = front.get("depends_on", "")
    if dep and not CHG_ID.fullmatch(dep):
        out.append(problem("bad-depends-on", value=dep))
    # decisions
    decisions = {}
    for b in spec_blocks(doc, "Technical Decisions"):
        if not re.fullmatch(r"D\d+", b["id"]):
            out.append(problem("bad-decision-id", id=b["id"]))
        if b["id"] in decisions:
            out.append(problem("duplicate-decision-id", id=b["id"]))
        decisions[b["id"]] = b
        if not (bullet_value(b, "why") or "").strip():
            out.append(problem("decision-without-why", id=b["id"]))
    tickets = plan_tickets(doc)
    ids = [t["id"] for t in tickets]
    if not spec_blocks(doc, "Tickets"):
        out.append(problem("no-tickets"))
    seen = set()
    for t in tickets:
        if t["id"] in seen:
            out.append(problem("duplicate-ticket-id", ticket=t["id"]))
        seen.add(t["id"])
    # blocks
    blocks = {cap: wiki_requirements(d) for cap, d in wiki.items()}
    blocks_with_delta = {cap: dict(blocks.get(cap, {})) for cap in set(blocks) | set(deltas)}
    delta_scn = {}
    for cap, d in deltas.items():
        ops = delta_operations(d)
        for op in ("ADDED", "MODIFIED"):
            for b in ops[op]:
                blocks_with_delta[cap][b["id"]] = b
                delta_scn.update({f"{cap}#{c['id']}": c for c in b["children"] if c["type"] == "Scenario"})
    plan_sc = set(delta_scn)
    covered, by_e2e = set(), set()
    for t in tickets:
        tag = {"ticket": t["id"]}
        if not TCK_ID.fullmatch(t["id"]):
            out.append(problem("bad-ticket-id", **tag))
        if not (t["layer"] or t["scope"]):
            out.append(problem("ticket-without-layer", **tag))
        if t["scope"] and apps is not None and t["scope"] not in apps:
            out.append(problem("scope-not-an-app", **tag, scope=t["scope"]))
        if t["kind"] not in spec_formats()["ticket_kinds"]:
            out.append(problem("bad-ticket-kind", **tag, value=t["kind"]))
        legacy = t["done"] == "legacy"
        if not t["check"].strip():
            out.append(problem("ticket-without-check", **tag))
        if not t["paths"]:
            out.append(problem("ticket-without-paths", **tag))
        if not legacy and not t["do"]:
            out.append(problem("ticket-without-do", **tag))
        if not legacy and not t["exit"]:
            out.append(problem("ticket-without-exit", **tag))
        out += [problem("ambiguous-word", **tag, word=w) for w in ambiguous_in(t["exit"])]
        out += [problem("unknown-dependency", **tag, depends=d) for d in t["depends_on"] if d not in ids]
        out += [problem("unknown-decision", **tag, decision=d) for d in t["decisions"] if d not in decisions]
        if t["done"] not in ("", "legacy"):
            out.append(problem("bad-done", **tag, value=t["done"]))
        if t["gate"] not in ("", "human"):
            out.append(problem("bad-gate", **tag, value=t["gate"]))
        for ref in t["covers"]:
            got = covers_scenarios(ref, blocks_with_delta)
            if got is None:
                out.append(problem("unknown-ref", **tag, ref=ref))
                continue
            covered.update(got)
        if design is not None:
            out += [problem("design-system-missing", **tag, element=e) for e in t["design"] if e not in design]
    # the closure and cycles
    direct = {t["id"]: [d for d in t["depends_on"] if d in ids] for t in tickets}
    if has_cycle(direct):
        out.append(problem("dependency-cycle"))
        closure = {}
    else:
        closure = depends_closure(tickets)
    # decisions implemented
    used = {d for t in tickets for d in t["decisions"]}
    out += [problem("decision-not-implemented", id=d) for d in decisions if d not in used]
    # coverage of the change's scenarios
    if kind == "technical":
        out += [problem("technical-covers-new-scenario", scenario=s) for s in sorted(covered & plan_sc)]
    required = set(plan_sc) if kind == "functional" else set()
    out += [problem("scenario-not-covered", scenario=s) for s in sorted(required - covered)]
    # e2e
    scenario_by = {}
    for cap, reqs in blocks_with_delta.items():
        for r in reqs.values():
            for c in r["children"]:
                if c["type"] == "Scenario":
                    scenario_by[f"{cap}#{c['id']}"] = [v for k, v in scenario_lines(c) if k == "BY"]
    pool = set(plan_sc) if kind == "functional" else covered
    e2e_needed = {s for s in pool if "e2e" in scenario_by.get(s, [])}
    e2e = [t for t in tickets if t["kind"] == "e2e"]
    if e2e_needed:
        if len(e2e) != 1:
            out.append(problem("e2e-ticket-count", count=len(e2e)))
        for t in e2e[:1]:
            others = {x["id"] for x in tickets if x["id"] != t["id"]}
            if closure and others - closure.get(t["id"], set()):
                out.append(problem("e2e-not-last", ticket=t["id"], missing=sorted(others - closure[t["id"]])))
            got = set()
            for ref in t["covers"]:
                got.update(covers_scenarios(ref, blocks_with_delta) or [])
            out += [problem("e2e-not-covered", ticket=t["id"], scenario=s) for s in sorted(e2e_needed - got)]
    elif e2e:
        out.append(problem("e2e-ticket-without-scenario", ticket=e2e[0]["id"]))
    # parallel disjointness
    live = [t for t in tickets if t["done"] != "legacy"]
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if b["id"] in closure.get(a["id"], ()) or a["id"] in closure.get(b["id"], ()) or set(a["locks"]) & set(b["locks"]):
                continue
            if any(globs_overlap(x, y) for x in a["paths"] for y in b["paths"]):
                out.append(problem("overlap-without-dependency", tickets=[a["id"], b["id"]]))
    for t in live:
        for branch, globs in sorted(open_paths.items()):
            if any(globs_overlap(x, y) for x in t["paths"] for y in globs):
                out.append(problem("overlap-with-open-change", ticket=t["id"], branch=branch))
    # corrections
    for t in [ticket_view(b) for b in spec_blocks(doc, "Corrections")]:
        if t["source"] not in ("review", "ci", "gate"):
            out.append(problem("bad-correction-source", ticket=t["id"], value=t["source"]))
    return out


# -- guidelines, runbooks, overview, vision, verified record -------------------------------------------------
def guideline_problems(doc, stem=None, app_path=None, rule_by=None):
    """`architecture/guidelines/<topic>.md` (or an app's): a guideline has `applies_to` globs and decisions with a `why`, rules each `by: rule|judgment`; a runbook has steps (and rollbacks)."""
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
    if kind == "guideline":
        globs = as_list(front.get("applies_to"))
        if not globs:
            out.append(problem("missing-frontmatter", key="applies_to"))
        if app_path:
            out += [problem("applies-to-outside-app", glob=g, app=app_path) for g in globs if not (g == app_path or g.startswith(app_path.rstrip("/") + "/"))]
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
        for letter, blocks, keys in (("S", steps, ("do", "expect")), ("B", spec_blocks(doc, "Rollback", "Rollback"), ("do",))):
            seen = set()
            for b in blocks:
                if not re.fullmatch(letter + r"\d+", b["id"]):
                    out.append(problem("bad-block-id", id=b["id"]))
                if b["id"] in seen:
                    out.append(problem("duplicate-id", id=b["id"]))
                seen.add(b["id"])
                out += [problem("missing-field", id=b["id"], field=k) for k in keys if not (bullet_value(b, k) or "").strip()]
    return out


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


# -- reading the project -------------------------------------------------------------------------------------
NON_CAPABILITY = ("VISION.md", "personas.md", "index.md")


def wiki_specs(root):
    """{capability: parsed file} of `wiki/*.md` (the vision, the personas and the index left out)."""
    out = {}
    for path in sorted(glob.glob(os.path.join(root, "wiki", "*.md"))):
        if os.path.basename(path) not in NON_CAPABILITY:
            out[os.path.basename(path)[:-3]] = read_spec(path)
    return out


def persona_ids(root):
    path = os.path.join(root, "wiki", "personas.md")
    return set(wiki_requirements(read_spec(path), "Persona")) if os.path.isfile(path) else set()


def overview_app_paths(root):
    """{app id: path} of the overview's `### App:` blocks."""
    path = os.path.join(root, "architecture", "OVERVIEW.md")
    if not os.path.isfile(path):
        return {}
    return {b["id"]: bullet_value(b, "path") or "" for b in spec_blocks(read_spec(path), "Apps", "App")}


def design_ids(root):
    """The token and component ids of `architecture/design-system.md`, or None when there is none."""
    path = os.path.join(root, "architecture", "design-system.md")
    if not os.path.isfile(path):
        return None
    doc = read_doc(path)
    return {x["id"] for sec in ("Tokens", "Components") for x in doc["sections"].get(sec, [])}


def open_change_paths(root, exclude=""):
    """{branch: [allowed_paths globs]} of the `change/*` branches open on origin (their plan.md), `exclude` being the change itself."""
    out = subprocess.run(["git", "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/change"], cwd=root, capture_output=True, text=True)
    paths = {}
    for ref in out.stdout.split():
        cid = ref.rsplit("/", 1)[-1]
        if cid == exclude or not CHG_ID.fullmatch(cid):
            continue
        shown = subprocess.run(["git", "show", f"{ref}:changes/{cid}/plan.md"], cwd=root, capture_output=True, text=True)
        if shown.returncode == 0:
            paths[ref] = sorted({g for t in plan_tickets(parse_spec(shown.stdout)) if t["done"] != "legacy" for g in t["paths"]})
    return paths


def spec_read(ctx, key):
    try:
        return read_spec(ctx.path(key))
    except (OSError, ValueError) as err:
        raise BadArg(key, str(err)[:200])


def changes_dir(ctx):
    cid = ctx.need("change")
    return cid, os.path.join(ctx.root, "changes", cid)


@check("spec.capability")
def spec_capability(ctx):
    """--arg entries=<csv of wiki capability paths>"""
    out, specs, personas = [], wiki_specs(ctx.root), persona_ids(ctx.root)
    for rel in csv(ctx, "entries"):
        try:
            doc = read_spec(os.path.join(ctx.root, rel))
        except OSError:
            out.append(problem("entry-not-found", entry=rel))
            continue
        out += [dict(p, entry=rel) for p in capability_problems(doc, os.path.basename(rel)[:-3], personas, set(specs) | {os.path.basename(r)[:-3] for r in csv(ctx, "entries")})]
    return out


@check("spec.persona")
def spec_persona(ctx):
    """--arg entry=<path of wiki/personas.md>"""
    return persona_problems(spec_read(ctx, "entry"))


@check("spec.change")
def spec_change(ctx):
    """--arg change=<CHG id>: `changes/<ID>/change.md`, its `specs/` and `VISION.md`."""
    cid, folder = changes_dir(ctx)
    doc = read_spec(os.path.join(folder, "change.md"))
    specs = {os.path.basename(p)[:-3]: read_spec(p) for p in sorted(glob.glob(os.path.join(folder, "specs", "*.md")))}
    extra = [n for n in os.listdir(folder) if n != "change.md"]
    return change_problems(doc, cid, specs, wiki_specs(ctx.root) | ({"personas": read_spec(os.path.join(ctx.root, "wiki", "personas.md"))} if os.path.isfile(os.path.join(ctx.root, "wiki", "personas.md")) else {}), extra)


@check("spec.plan")
def spec_plan(ctx):
    """--arg change=<CHG id> [--arg critical=<csv of globs>]: `changes/<ID>/plan.md` against the change, the wiki, the overview, the design system and the other open changes."""
    cid, folder = changes_dir(ctx)
    plan = read_spec(os.path.join(folder, "plan.md"))
    change = read_spec(os.path.join(folder, "change.md")) if os.path.isfile(os.path.join(folder, "change.md")) else None
    deltas = {os.path.basename(p)[:-3]: read_spec(p) for p in sorted(glob.glob(os.path.join(folder, "specs", "*.md"))) if os.path.basename(p) != "personas.md"}
    apps = set(overview_app_paths(ctx.root)) or None
    return plan_problems(plan, cid, change, wiki_specs(ctx.root), deltas, apps, design_ids(ctx.root), open_change_paths(ctx.root, cid))


@check("spec.guideline")
def spec_guideline(ctx):
    """--arg entries=<csv of guideline or runbook paths>"""
    out, apps = [], overview_app_paths(ctx.root)
    for rel in csv(ctx, "entries"):
        try:
            doc = read_spec(os.path.join(ctx.root, rel))
        except OSError:
            out.append(problem("entry-not-found", entry=rel))
            continue
        m = re.match(r"architecture/apps/([^/]+)/guidelines/", rel)
        out += [dict(p, entry=rel) for p in guideline_problems(doc, os.path.basename(rel)[:-3], apps.get(m.group(1)) if m else None)]
        if m and m.group(1) not in apps:
            out.append(problem("app-not-declared", entry=rel, app=m.group(1)))
    return out


@check("spec.overview")
def spec_overview(ctx):
    """--arg entry=<path of architecture/OVERVIEW.md>"""
    return overview_problems(spec_read(ctx, "entry"), ctx.root)


@check("spec.vision")
def spec_vision(ctx):
    """--arg entry=<path of wiki/VISION.md>"""
    return vision_problems(spec_read(ctx, "entry"))


@check("spec.verified")
def spec_verified(ctx):
    """--arg entry=<path of wiki/verified.json>"""
    try:
        with open(ctx.path("entry"), encoding="utf-8") as handle:
            text = handle.read()
    except OSError as err:
        raise BadArg("entry", str(err)[:200])
    return verified_problems(text, wiki_specs(ctx.root))


# -- v14 change mechanics: what `pilot.py change …` does, as functions of a project root -------------------------
GATE_MODES = ("always", "smart", "never")  # `gate` of .pilot/state.json: when the human gates of a run open
CLAIM_TICKET = "pilot-claim/ticket/%s/%s"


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
    row = {"id": cid, "kind": "functional", "status": None, "title": "", "targets": [], "has_plan": os.path.isfile(os.path.join(folder, "plan.md")), "touched": []}
    if os.path.isfile(os.path.join(folder, "change.md")):
        doc = read_spec(os.path.join(folder, "change.md"))
        row.update(status=doc["front"].get("status"), targets=as_list(doc["front"].get("targets")), depends_on=doc["front"].get("depends_on") or None)
        intent = spec_section(doc, "Intent")
        row["title"] = ((intent or {}).get("prose") or "").strip().splitlines()[0][:120] if intent and intent["prose"].strip() else ""
        for path in sorted(glob.glob(os.path.join(folder, "specs", "*.md"))):
            cap = os.path.basename(path)[:-3]
            ops = delta_operations(read_spec(path))
            row["touched"] += [f"{cap}#{b['id']}" for op in ops for b in ops[op]]
    if row["has_plan"]:
        plan = read_spec(os.path.join(folder, "plan.md"))
        row["kind"] = plan["front"].get("kind", row["kind"])
        row["title"] = plan["front"].get("title") or row["title"]
        row["depends_on"] = plan["front"].get("depends_on") or row.get("depends_on")
    return row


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


def change_stamp(root, cid):
    """Write the `- base:` lines of every spec file of the change from the current wiki: the only writer of them. Returns the files rewritten."""
    wrote = []
    for path in sorted(glob.glob(os.path.join(root, "changes", cid, "specs", "*.md"))):
        cap = os.path.basename(path)[:-3]
        wiki_path = os.path.join(root, "wiki", cap + ".md")
        kind = "Persona" if cap == "personas" else "Requirement"
        wiki = read_spec(wiki_path) if os.path.isfile(wiki_path) else None
        old = read_text(path)
        new = stamp_base(old, wiki, kind)
        if new != old:
            write_text(path, new)
            wrote.append(os.path.relpath(path, root))
    return wrote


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
    """({done ids}, {claimed ids}) read from the git remote: a ticket is done once `origin/ticket/<ID>/<TCK>` is merged into `origin/change/<ID>`, claimed while `pilot-claim/ticket/<ID>/<TCK>` exists."""
    done, claimed = set(), set()
    refs = set(_git(root, "for-each-ref", "--format=%(refname)", "refs/remotes/origin").split())
    change_ref = f"refs/remotes/origin/change/{cid}"
    for t in tickets:
        branch = f"refs/remotes/origin/ticket/{cid}/{t['id']}"
        if f"refs/remotes/origin/{CLAIM_TICKET % (cid, t['id'])}" in refs:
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


# -- v14 cycle: gates by mode, and the checks of need, build and ticket ------------------------------------------
SMART_DEFAULTS = {"requirements": 3, "tickets": 4}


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
        return [] if always else [problem("gate-not-required", gate=name, reason="no rule of the mode always opens this gate")]
    why = smart_reasons()
    return [] if why else [problem("gate-not-required", gate=name, reason="the gate mode is smart and nothing asks for a human", reasons=[])]


def record_reasons(ctx):
    """The signals of a run record that open a smart gate: an escalation, an assumption, a rework by a judge or the validator, a challenge."""
    rec, why = ctx.record or {}, []
    if (ctx.run or {}).get("escalated") or any(h.get("escalated") for h in rec.get("history") or []):
        why.append("escalated")
    if rec.get("assumptions"):
        why.append("assumption")
    if any((rec.get("loops") or {}).get(step) for step in ("judge", "validate")):
        why.append("rework")
    if any(h.get("step") == "challenge" for h in rec.get("history") or []):
        why.append("challenge")
    return why


def change_docs(ctx, cid=None):
    """(cid, plan, change, deltas) of `--arg change=<ID>` read from the working tree: plan and change are parsed docs or None, deltas {capability: parsed}."""
    cid = cid or ctx.need("change")
    folder = os.path.join(ctx.root, "changes", cid)
    if not os.path.isdir(folder):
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


@check("need.check")
def need_check(ctx):
    """--arg change=<CHG id> [--arg need=<the request and the need, text>] [--arg parcours=a,b]: the change is a valid draft (`spec.change`), its VISION.md valid, no number or quoted text in a scenario that neither the
    need nor the wiki states (`value-not-in-need`), each parcours of the accepted prototype named in a scenario."""
    cid, folder = changes_dir(ctx)
    doc = read_spec(os.path.join(folder, "change.md")) if os.path.isfile(os.path.join(folder, "change.md")) else None
    if doc is None:
        return [problem("change-not-found", id=cid)]
    problems = spec_change(ctx)
    if doc["front"].get("status") != "draft":
        problems.append(problem("status-not-draft", status=doc["front"].get("status")))
    vision = os.path.join(folder, "VISION.md")
    if os.path.isfile(vision):
        problems += [dict(p, entry="VISION.md") for p in vision_problems(read_spec(vision))]
    _cid, _plan, _change, deltas = change_docs(ctx, cid)
    texts = [(cap, b["id"], " ".join(v for _k, v in scenario_lines(c)) + " " + b["prose"]) for cap, d in deltas.items() if cap != "personas"
             for op in ("ADDED", "MODIFIED") for b in delta_operations(d)[op] for c in b["children"] if c["type"] == "Scenario"]
    if ctx.args.get("need"):
        existing = "\n".join(read_text(p) for p in glob.glob(os.path.join(ctx.root, "wiki", "*.md")))
        source = str(ctx.args["need"]) + "\n" + existing
        for cap, rid, text in texts:
            problems += [problem("value-not-in-need", capability=cap, requirement=rid, value=v, hint="state it in the need, ask a QUESTION, or `run advance --override` with a reason") for v in unstated_values(text, source)]
    everything = " ".join(t for _c, _r, t in texts).lower()
    problems += [problem("parcours-not-covered", parcours=p) for p in csv(ctx, "parcours") if p.lower() not in everything]
    return problems


@check("need.stamp")
def need_stamp(ctx):
    """--arg change=<CHG id>: writes the `base` fingerprints of the change's MODIFIED / REMOVED blocks from the current wiki (an action: the only writer of them)."""
    change_stamp(ctx.root, ctx.need("change"))
    return []


@condition("need.gate-required")
@check("need.gate-required")
def need_gate_required(ctx):
    """--arg change=<CHG id>: gate F. Under `always` it opens; under `smart` when the audit had a delta (a challenge), an assumption, a rework, a MODIFIED or REMOVED block, or more requirements than `smart.requirements`."""
    def why():
        out = record_reasons(ctx)
        _cid, _plan, _change, deltas = change_docs(ctx)
        added, modified, removed = delta_summary(deltas)
        if modified or removed:
            out.append("modified-or-removed")
        if added + modified + removed > smart_limit(read_state(ctx.root), "requirements"):
            out.append("many-requirements")
        return out
    return gate_verdict(ctx, "need", why)


def change_claim_problems(root, cid):
    """The eligibility of a change for `build`: its folder, its status when functional, a `depends_on` change still open (`depends-on-open`, which the run waits for)."""
    folder = os.path.join(root, "changes", cid)
    if not os.path.isdir(folder):
        return [problem("change-not-found", id=cid)]
    out = []
    plan = read_spec(os.path.join(folder, "plan.md")) if os.path.isfile(os.path.join(folder, "plan.md")) else None
    change = read_spec(os.path.join(folder, "change.md")) if os.path.isfile(os.path.join(folder, "change.md")) else None
    if change is not None and change["front"].get("status") != "approved":
        out.append(problem("not-approved", status=change["front"].get("status")))
    if change is None and plan is None:
        out.append(problem("change-without-change-or-plan", id=cid))
    if change is None and plan is not None and plan["front"].get("kind") == "functional":
        out.append(problem("functional-without-change", id=cid))
    dep = (change or plan or {"front": {}})["front"].get("depends_on") or (plan or {"front": {}})["front"].get("depends_on")
    if dep and os.path.isdir(os.path.join(root, "changes", dep)):
        out.append(problem("depends-on-open", change=dep))
    return out


@check("build.claim")
def build_claim(ctx):
    """--arg change=<CHG id>: the change is eligible for build: a functional change is `approved`, a stacked change's `depends_on` is merged (else `depends-on-open`: the run waits)."""
    return change_claim_problems(ctx.root, ctx.need("change"))


@condition("build.plan-missing")
@check("build.plan-missing")
def plan_missing(ctx):
    """--arg change=<CHG id>: the plan phase applies (ok) when the change has no valid plan; a valid one (`spec.plan` passes) skips it: `plan-exists`."""
    cid = ctx.need("change")
    if not os.path.isfile(os.path.join(ctx.root, "changes", cid, "plan.md")):
        return []
    return [problem("plan-exists", reason="a valid plan already exists")] if not spec_plan(ctx) else []


@check("build.plan-check")
def plan_check_v14(ctx):
    """--arg change=<CHG id>: the plan against the change, the wiki, the overview, the design system and the other open changes (`spec.plan`), a `critical` ticket list as info."""
    out = spec_plan(ctx)
    cid, plan, _change, _deltas = change_docs(ctx)
    if plan is not None:
        crit = critical_tickets(plan_tickets(plan), critical_paths_of(read_state(ctx.root)))
        if crit:
            out.append(problem("critical-tickets", info=True, tickets=crit))
    return out


@condition("build.plan-gate-required")
@check("build.plan-gate-required")
def plan_gate_required(ctx):
    """--arg change=<CHG id>: gate T on the plan. `always` opens; `smart` on an assumption, a rework, more tickets than `smart.tickets`, several layers, or a ticket in `critical_paths`."""
    def why():
        out = record_reasons(ctx)
        _cid, plan, _change, _deltas = change_docs(ctx)
        tickets = plan_tickets(plan) if plan else []
        if len(tickets) > smart_limit(read_state(ctx.root), "tickets"):
            out.append("many-tickets")
        if len({t["layer"] or t["scope"] for t in tickets}) > 1:
            out.append("several-layers")
        if critical_tickets(tickets, critical_paths_of(read_state(ctx.root))):
            out.append("critical-path")
        return out
    return gate_verdict(ctx, "plan", why)


@condition("build.tickets-done")
@check("build.tickets-done")
def tickets_done(ctx):
    """--arg change=<CHG id> [--arg failed=<csv>]: every ticket of the plan is merged on the change branch (ok), else `tickets-open` lists those not done, `tickets-failed` those the run records say failed."""
    _cid, plan, _change, _deltas = change_docs(ctx)
    tickets = plan_tickets(plan) if plan else []
    done, claimed = git_ticket_states(ctx.root, ctx.need("change"), tickets)
    sched = ticket_schedule(tickets, done, csv(ctx, "failed"), claimed)
    if sched["complete"]:
        return []
    out = [problem("tickets-open", tickets=[t["id"] for t in tickets if t["id"] not in sched["done"]], launch=sched["launch"], running=sched["running"])]
    if sched["failed"] or sched["blocked"]:
        out.append(problem("tickets-failed", failed=sched["failed"], blocked=sorted(sched["blocked"])))
    return out


@check("build.merge-delta")
def build_merge_delta(ctx):
    """--arg change=<CHG id>: an action. Merges the change's deltas into the wiki and removes `changes/<ID>/` (all or nothing: a `base` that moved is `base-changed`, the run goes back to the need)."""
    out = change_merge(ctx.root, ctx.need("change"))
    return [] if out.get("ok") else out.get("problems") or [problem(out.get("reason", "merge-refused"))]


@condition("build.final-gate-required")
@check("build.final-gate-required")
def final_gate_required(ctx):
    """--arg change=<CHG id>: the final gate T. `always` opens; `smart` on an escalation, an assumption, a rework, or a scenario the change verifies `BY judgment`."""
    def why():
        out = record_reasons(ctx)
        _cid, _plan, _change, deltas = change_docs(ctx)
        for d in deltas.values():
            for blocks in delta_operations(d).values():
                if any("judgment" in [v for k, v in scenario_lines(c) if k == "BY"] for b in blocks for c in b["children"] if c["type"] == "Scenario"):
                    out.append("judgment")
                    return out
        return out
    return gate_verdict(ctx, "final", why)


# -- the ticket workflow (a child run) --------------------------------------------------------------------------
def ticket_context(ctx):
    """(change id, ticket id, ticket view, plan, wiki, deltas) of `--arg ticket=<CHG-nnn/TCK-nn>`."""
    key = ctx.need("ticket")
    cid, _, tid = key.partition("/")
    cid, plan, change, deltas = change_docs(ctx, cid)
    if plan is None:
        raise BadArg("ticket", f"no plan in changes/{cid}")
    ticket = next((t for t in plan_tickets(plan) if t["id"] == tid), None)
    if ticket is None:
        raise BadArg("ticket", f"no ticket {tid} in the plan of {cid}")
    return cid, tid, ticket, plan, wiki_specs(ctx.root), deltas


def ticket_scenarios(ticket, wiki, deltas):
    """{`capability#R4.1`: {"by": [..], "block": scenario}} of the scenarios a ticket covers (the delta's version of a requirement wins over the wiki's)."""
    blocks = {cap: wiki_requirements(d) for cap, d in wiki.items()}
    for cap, d in deltas.items():
        for op in ("ADDED", "MODIFIED"):
            for b in delta_operations(d)[op]:
                blocks.setdefault(cap, {})[b["id"]] = b
    out = {}
    for ref in ticket["covers"]:
        for sid in covers_scenarios(ref, blocks) or []:
            cap, _, scn = sid.partition("#")
            block = next((c for c in blocks[cap][scn.split(".")[0]]["children"] if c["id"] == scn), None)
            out[sid] = {"by": [v for k, v in scenario_lines(block) if k == "BY"] if block else [], "block": block}
    return out


@check("ticket.claim")
def ticket_claim(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn>: the ticket is in the plan, not done, its dependencies are merged on the change branch (`depends-on-open`: the run waits), and no ticket another child claimed overlaps its
    `allowed_paths` without a dependency or a shared lock (`claim-overlap`)."""
    cid, tid, ticket, plan, _wiki, _deltas = ticket_context(ctx)
    tickets = plan_tickets(plan)
    done, claimed = git_ticket_states(ctx.root, cid, tickets)
    out = []
    if ticket["done"] == "legacy" or tid in done:
        out.append(problem("already-done", ticket=tid))
    out += [problem("depends-on-open", ticket=d) for d in ticket["depends_on"] if d not in done and not next((t for t in tickets if t["id"] == d and t["done"] == "legacy"), None)]
    closure = depends_closure(tickets)
    for other in tickets:
        if other["id"] in claimed and other["id"] != tid and other["id"] not in closure.get(tid, ()) and tid not in closure.get(other["id"], ()) and not set(other["locks"]) & set(ticket["locks"]):
            if any(globs_overlap(a, b) for a in ticket["paths"] for b in other["paths"]):
                out.append(problem("claim-overlap", ticket=other["id"]))
    return out


@condition("ticket.implement-applies")
def ticket_implement_applies(ctx):
    """A code ticket with no `from` branch starts at `implement`; one whose branch already carries work (a `from` branch, a replay) starts at `check`."""
    ticket = ticket_context(ctx)[2]
    return [] if ticket["kind"] == "code" and not ticket["from"] else [problem("implement-skipped", reason="e2e ticket" if ticket["kind"] != "code" else "the branch already carries work")]


@condition("ticket.e2e-applies")
def ticket_e2e_applies(ctx):
    return [] if ticket_context(ctx)[2]["kind"] == "e2e" else [problem("not-an-e2e-ticket")]


@condition("ticket.deps-merged")
def ticket_deps_merged_v14(ctx):
    """Every dependency of the ticket is merged on `change/<ID>` (a `done: legacy` one is)."""
    cid, tid, ticket, plan, _wiki, _deltas = ticket_context(ctx)
    tickets = plan_tickets(plan)
    done, _claimed = git_ticket_states(ctx.root, cid, tickets)
    legacy = {t["id"] for t in tickets if t["done"] == "legacy"}
    return [problem("depends-on-open", ticket=d) for d in ticket["depends_on"] if d not in done and d not in legacy]


@condition("build.deps-merged")
def build_deps_merged(ctx):
    """The change this one stacks on (`depends_on`) is merged: its folder is gone from the tree and its branch from origin."""
    cid = ctx.need("change")
    _cid, plan, change, _deltas = change_docs(ctx, cid)
    dep = ((change or plan or {"front": {}})["front"].get("depends_on")) or ""
    if not dep:
        return []
    ref = subprocess.run(["git", "for-each-ref", f"refs/remotes/origin/change/{dep}"], cwd=ctx.root, capture_output=True, text=True).stdout.strip()
    return [problem("depends-on-open", change=dep)] if os.path.isdir(os.path.join(ctx.root, "changes", dep)) or ref else []


@condition("build.direction-asked")
def build_direction_asked(ctx):
    """The plan's direction is asked (ok) only under the mode `always` when none was given at launch (`direction` in the run's data); a given one is used as is, `never` asks nothing, `smart` leaves it to the audit."""
    if (ctx.run or {}).get("direction"):
        return [problem("direction-given")]
    state = read_state(ctx.root)
    mode = (ctx.run or {}).get("gate") if (ctx.run or {}).get("gate") in GATE_MODES else gate_mode(state)
    return [] if mode == "always" else [problem("direction-not-asked", mode=mode)]


@check("build.branch")
def build_branch(ctx):
    """--arg change=<CHG id>: an action, after the plan gate. Creates `change/<ID>` from the default branch when it does not exist (resume: it is kept) with `changes/<ID>/plan.md` committed on it, and pushes it
    (the tickets' children start from it)."""
    cid = ctx.need("change")
    root, remote = ctx.root, _remote(ctx.root)
    plan = os.path.join(root, "changes", cid, "plan.md")
    if remote:
        subprocess.run(["git", "fetch", "-q", "origin"], cwd=root, capture_output=True)
    have = subprocess.run(["git", "rev-parse", "--verify", "-q", f"refs/remotes/origin/change/{cid}" if remote else f"refs/heads/change/{cid}"], cwd=root, capture_output=True).returncode == 0
    if have:
        return [problem("branch-exists", info=True, branch=f"change/{cid}")]
    if not os.path.isfile(plan):
        return [problem("plan-missing", change=cid)]
    base = next((r for r in (("origin/main", "origin/master") if remote else ()) + ("main", "master") if subprocess.run(["git", "rev-parse", "--verify", "-q", r], cwd=root, capture_output=True).returncode == 0), None)
    if base is None:
        return [problem("no-default-branch")]
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tree = os.path.join(tmp, "tree")
        made = subprocess.run(["git", "worktree", "add", "-q", "-B", f"change/{cid}", tree, base], cwd=root, capture_output=True, text=True)
        if made.returncode:
            return [problem("git-failed", detail=made.stderr.strip()[-200:])]
        try:
            os.makedirs(os.path.join(tree, "changes", cid), exist_ok=True)
            shutil.copy(plan, os.path.join(tree, "changes", cid, "plan.md"))
            env = {**os.environ, "GIT_AUTHOR_NAME": "pilot", "GIT_AUTHOR_EMAIL": "pilot@localhost", "GIT_COMMITTER_NAME": "pilot", "GIT_COMMITTER_EMAIL": "pilot@localhost"}
            subprocess.run(["git", "add", "-A", "--", f"changes/{cid}/plan.md"], cwd=tree, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-q", "-m", f"chore(pilot): the plan of {cid}"], cwd=tree, capture_output=True, env=env)
            if remote:
                pushed = subprocess.run(["git", "push", "-q", "origin", f"change/{cid}"], cwd=tree, capture_output=True, text=True)
                if pushed.returncode:
                    return [problem("push-failed", detail=pushed.stderr.strip()[-200:])]
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", tree], cwd=root, capture_output=True)
    return [problem("branch-created", info=True, branch=f"change/{cid}")]


@check("build.rebase")
def build_rebase(ctx):
    """An action: rebases `change/<ID>` onto origin/main (a conflict is `rebase-conflict`: the run parks for the human)."""
    root = ctx.root
    if _remote(root) and subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=root, capture_output=True).returncode != 0:
        return [problem("fetch-failed", branch="main")]
    base = "origin/main" if _remote(root) else "main"
    if subprocess.run(["git", "rebase", base], cwd=root, capture_output=True, text=True).returncode != 0:
        subprocess.run(["git", "rebase", "--abort"], cwd=root, capture_output=True)
        return [problem("rebase-conflict", base=base)]
    return []


def applicable_guidelines(root, paths):
    """{id: parsed} of the guidelines (`architecture/guidelines/*.md` and an app's) whose `applies_to` globs overlap `paths`."""
    found = {}
    for path in sorted(glob.glob(os.path.join(root, "architecture", "guidelines", "*.md")) + glob.glob(os.path.join(root, "architecture", "apps", "*", "guidelines", "*.md"))):
        doc = read_spec(path)
        if doc["front"].get("kind") == "guideline" and any(globs_overlap(g, p) for g in as_list(doc["front"].get("applies_to")) for p in paths):
            found[doc["front"].get("id", os.path.basename(path)[:-3])] = doc
    return found


@check("ticket.check")
def ticket_check(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn> --arg results=<json: test_refs {`cap#R1.1`: [path::name]}, e2e_refs, assumptions_declared> [--arg base=origin/change/<ID>]
    The project's `test`, `rules`, `mutation`, `coverage` commands (and the ticket's own `check` command) run here; the diff stays within the ticket's `allowed_paths`; each covered scenario `BY test` has a test
    reference naming an existing file (and its name), each `BY e2e` one an e2e reference carrying the scenario id; a rule `by: rule` of an applicable guideline with no `commands.rules` is `rule-unconfigured`;
    a literal or entry point no scenario, decision or declared assumption states is `literal-unexplained` (the judge reads the entry points)."""
    from fnmatch import fnmatch
    cid, tid, ticket, plan, wiki, deltas = ticket_context(ctx)
    res = jsonarg(ctx, "results", {}) or {}
    specs = (("test", "tests-failing"), ("rules", "rules-failing"), ("mutation", "mutants-survived"), ("coverage", "changed-lines-uncovered"))
    if ticket["kind"] == "e2e":
        specs = (("e2e", "e2e-failing"),)
    problems, ran = command_problems(ctx, specs, ticket["paths"])
    if ticket["check"].strip():
        ok, status, tail = run_project_command(ctx.root, ticket["check"])
        if not ok:
            problems.append(problem("ticket-check-failing", detail=f"exit {status}: {tail}" if tail else f"exit {status}"))
    rules = {gid: rule_refs(doc) for gid, doc in applicable_guidelines(ctx.root, ticket["paths"]).items()}
    if any(rules.values()) and not any(project_command(ctx.root, "rules", a) for a in command_targets(ctx.root, ticket["paths"])):
        problems.append(problem("rule-unconfigured", rules=sorted(r for v in rules.values() for r in v)))
    judged = [f"{gid}#{b['id']}" for gid, doc in applicable_guidelines(ctx.root, ticket["paths"]).items() for b in spec_blocks(doc, "Rules", "Rule") if bullet_value(b, "by") == "judgment"]
    if judged:
        problems.append(problem("rules-to-judge", info=True, rules=judged))
    base = ctx.args.get("base", f"origin/change/{cid}")
    diff = git_diff_paths(ctx.root, base)
    if diff is None:
        diff = res.get("diff_paths", [])
        problems.append(problem("diff-from-supplied-paths", info=True))
    diff = [p for p in diff if not p.startswith(".pilot/") and not is_generated_index(p)]
    problems += [problem("outside-allowed-paths", path=p) for p in diff if not any(fnmatch(p, g) or (g.endswith("/**") and p.startswith(g[:-2])) for g in ticket["paths"])]
    scenarios = ticket_scenarios(ticket, wiki, deltas)
    refs, e2e_refs = res.get("test_refs", {}), res.get("e2e_refs", {})
    for sid, info in scenarios.items():
        by = (info["by"] or ["test"])[0]
        if by == "test" and ticket["kind"] == "code":
            if not refs.get(sid):
                problems.append(problem("scenario-without-test", id=sid))
            problems += [problem(code, id=sid, ref=ref) for ref in refs.get(sid) or [] for code in [test_ref_problem(ctx.root, ref)] if code]
        if by == "e2e" and ticket["kind"] == "e2e":
            if not e2e_refs.get(sid):
                problems.append(problem("scenario-without-e2e", id=sid))
            problems += [problem("e2e-test-without-scenario-id", id=sid, ref=ref) for ref in e2e_refs.get(sid) or []
                         if "::" not in str(ref) or sid not in str(ref).split("::", 1)[1]]
    if not res.get("assumptions_declared", True):
        problems.append(problem("assumptions-undeclared"))
    added = added_source_lines(ctx.root, base) if ticket["kind"] == "code" else []
    if added is None:
        problems.append(problem("source-scan-skipped", info=True, reason="git cannot diff against the base"))
    elif added:
        text = [d["name"] + " " + d["prose"] for d in spec_blocks(plan, "Technical Decisions")] + [" ".join(t["do"] + t["exit"]) for t in plan_tickets(plan)]
        for info in scenarios.values():
            text += [v for _k, v in scenario_lines(info["block"])] if info["block"] else []
        spec = "\n".join(text + [str(a) for a in (ctx.record.get("assumptions") or [])]).lower()
        problems += [problem("literal-unexplained", path=p, line=ln, value=v, hint="state it in a scenario or a decision, or declare it: `run note --assumption`") for p, ln, v in unexplained_literals(added, spec)]
        problems += [problem("entry-point-unexplained", info=True, path=p, name=n) for p, n in unexplained_entry_points(added, spec)]
    return problems


@condition("ticket.entry-points-unexplained")
def ticket_entry_points(ctx):
    """The ticket judge applies when the source scan found entry points no scenario or decision states."""
    return [] if any(p["code"] == "entry-point-unexplained" for p in ticket_check(ctx)) else [problem("no-entry-point-to-judge")]


@condition("ticket.gate-required")
@check("ticket.gate-required")
def ticket_gate_required(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn>: the ticket gate (only a sensitive ticket: `gate: human` or a path in `critical_paths`, imposed by code). `always` opens for a sensitive ticket; `smart` also for an assumption or a rework."""
    _cid, _tid, ticket, _plan, _wiki, _deltas = ticket_context(ctx)
    sensitive = ticket["gate"] == "human" or bool(critical_tickets([ticket], critical_paths_of(read_state(ctx.root))))
    return gate_verdict(ctx, "ticket", lambda: (["sensitive"] if sensitive else []) + record_reasons(ctx), always=sensitive)


def _remote(root):
    return subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True, text=True).returncode == 0


@check("ticket.merge")
def ticket_merge(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn>: an action, serialized by the push. Rebases the ticket branch onto `change/<ID>` (a conflict is `rebase-conflict`: a plan defect, never resolved automatically), runs the ticket's
    `check` command again (the base moved under the code), then fast-forwards `change/<ID>` to it (`push-rejected` when another ticket merged first: run again)."""
    cid, tid, ticket, _plan, _wiki, _deltas = ticket_context(ctx)
    root, remote = ctx.root, _remote(ctx.root)
    base = f"origin/change/{cid}" if remote else f"change/{cid}"
    if remote and subprocess.run(["git", "fetch", "-q", "origin", f"change/{cid}"], cwd=root, capture_output=True).returncode != 0:
        return [problem("fetch-failed", branch=f"change/{cid}")]
    if subprocess.run(["git", "rebase", base], cwd=root, capture_output=True, text=True).returncode != 0:
        subprocess.run(["git", "rebase", "--abort"], cwd=root, capture_output=True)
        return [problem("rebase-conflict", base=base)]
    if ticket["check"].strip():
        ok, status, tail = run_project_command(root, ticket["check"])
        if not ok:
            return [problem("ticket-check-failing", after="rebase", detail=f"exit {status}: {tail}" if tail else f"exit {status}")]
    if remote:
        pushed = subprocess.run(["git", "push", "origin", f"HEAD:refs/heads/change/{cid}"], cwd=root, capture_output=True, text=True)
        if pushed.returncode != 0:
            return [problem("push-rejected", detail=pushed.stderr.strip()[-200:])]
        subprocess.run(["git", "push", "-q", "--force-with-lease", "origin", f"HEAD:refs/heads/ticket/{cid}/{tid}"], cwd=root, capture_output=True)
    else:
        if subprocess.run(["git", "merge-base", "--is-ancestor", f"change/{cid}", "HEAD"], cwd=root).returncode != 0:
            return [problem("push-rejected", detail="not a fast-forward")]
        subprocess.run(["git", "update-ref", f"refs/heads/change/{cid}", "HEAD"], cwd=root, check=True)
    return []
