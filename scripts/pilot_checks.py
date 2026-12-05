"""PILOT's code checks: what a workflow's `check` steps verify, with no judgment (assets/docs/pilot-process.md §3).

`pilot.py check <id> --arg key=value …` runs one of them; `CHECKS` is the registry the workflows' `check` ids resolve to.
A check reads what it needs through a `Ctx` (the documents, the previous version of one, the vocabulary, the run's data, a
ticket) and returns a list of problems, each `{"code": …}`; none means it passes. Formats are `assets/formats.json`.
"""
import datetime
import glob
import html.parser
import json
import os
import re
import subprocess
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
    """{"front": raw frontmatter, "sections": {name: [{"id", "fields", "raw"}]}, "prose": {name: text}}: the lines of every section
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
    return {"front": front, "sections": sections, "prose": prose}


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
        if inner == "scope":
            vocab = ctx.scopes()
            return None if all(p in vocab for p in parts) else "unknown-scope"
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


SCOPE_FILES = ("wiki/vocabulary.md", "architecture/scopes.md")


def scope_terms(root, rels=SCOPE_FILES):
    """The scope terms (`Terms` entry ids) of the vocabulary files that exist under `root`; a missing file and a file with no entry both give none."""
    terms = set()
    for rel in rels:
        path = os.path.join(root, rel)
        if os.path.exists(path):
            terms |= {x["id"] for x in read_doc(path)["sections"].get("Terms", [])}
    return terms


class Ctx:
    """What a check may read. `args` are the `--arg key=value` of the command; `run` is the run record's data (when given)."""

    def __init__(self, args=None, root=".", run=None, machine=None):
        self.args, self.root, self.run, self.machine = args or {}, root, run or {}, machine
        self._scopes = None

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

    def scopes(self):
        if self._scopes is None:
            terms = scope_terms(self.root)
            self._scopes = terms
        return self._scopes

    def no_vocabulary(self):
        """The one blocking problem of a project with no scope term at all (every `scope` would read as `unknown-scope`), else `[]`."""
        if self.scopes():
            return []
        return [problem("no-scope-vocabulary", message="no scope vocabulary: architecture/scopes.md holds no term; "
                        "create it with /pilot-technical-frame (architecture/scopes.md), then rerun")]

    def ticket(self, number):
        return self.machine.gh.get_issue(int(number)) if self.machine else None


# ---- shared rules --------------------------------------------------------------------------------------
def journal_problems(doc, previous):
    """Journal lines are append-only: the previous lines unchanged and in place; a modified entry gains at least one new line."""
    now = [x["raw"] for x in doc["sections"].get("Journal", [])]
    if previous is None:
        return []
    before = [x["raw"] for x in previous["sections"].get("Journal", [])]
    problems = []
    if now[:len(before)] != before:
        problems.append(problem("journal-rewritten"))
    changed = {k: [x["raw"] for x in v] for k, v in doc["sections"].items() if k != "Journal"} != \
              {k: [x["raw"] for x in v] for k, v in previous["sections"].items() if k != "Journal"}
    if changed and len(now) <= len(before):
        problems.append(problem("journal-line-missing"))
    return problems


def overlaps(scope_a, scope_b):
    return bool(set(scope_a) & set(scope_b))


def no_undeclared_overlap(doc, ctx, others_key="accepted", replaces_key="replaces"):
    """An accepted entry whose scope overlaps this one's must be replaced by it (`replaces` in the frontmatter)."""
    scope = [s.strip() for s in (front_value(doc["front"], "pilot.scope") or "").strip("[]").split(",") if s.strip()]
    replaces = {s.strip() for s in (front_value(doc["front"], "replaces") or "").strip("[]").split(",") if s.strip()}
    try:
        accepted = json.loads(ctx.args.get(others_key, "[]"))
    except ValueError:
        accepted = []
    return [problem("overlaps-accepted", id=a["id"]) for a in accepted if overlaps(scope, a.get("scope", [])) and a["id"] not in replaces]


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


def journal_restates(doc, previous, discarded=False):
    """For each Journal line the document adds to `previous` (all of them when there is none): `log-reason-restates-decision` when its reason says nothing the decision's words do not;
    with `discarded`, `discarded-restates-decision` for each alternative the decision's words already hold."""
    found = []
    for line in doc["sections"].get("Journal", [])[len((previous or {"sections": {}})["sections"].get("Journal", [])):]:
        f = line["fields"]
        decision = tokens(f.get("decision", ""))
        if restates(tokens(f.get("reason", "")), decision):
            found.append(problem("log-reason-restates-decision", id=line["id"]))
        if discarded:
            for alt in re.split(r"[;\n]", f.get("discarded", "")):
                words = tokens(alt)
                if words and restates(words, decision):
                    found.append(problem("discarded-restates-decision", id=line["id"], alternative=alt.strip()[:80]))
    return found


def frame_intent_problems(doc, intent):
    """`intent-sentence-not-in-source` for each sentence of the intent that no Source sentence carries (contained in one, or `INTENT_COVERAGE` of its words found in the Sources together),
    `source-without-statement` for each Source sentence no statement cites (but one that names an entry the frontmatter `replaces`)."""
    sources = [s["fields"].get("text", "") for s in doc["sections"].get("Source", [])]
    joined, pool, found = " ".join(norm(s) for s in sources), tokens(" ".join(sources)), []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", intent):
        words = tokens(sentence)
        if words and norm(sentence) not in joined and len(words & pool) / len(words) < INTENT_COVERAGE:
            found.append(problem("intent-sentence-not-in-source", sentence=sentence.strip()[:120]))
    cited = {x.strip() for s in doc["sections"].get("Statements", []) for x in (s["fields"].get("source") or "").split(",")}
    replaced = [norm(r) for r in (front_value(doc["front"], "replaces") or "").strip("[]").split(",") if r.strip()]
    for s in doc["sections"].get("Source", []):
        if s["id"] not in cited and not any(r in norm(s["fields"].get("text", "")) for r in replaced):
            found.append(problem("source-without-statement", id=s["id"]))
    return found


def intent_arg(ctx):
    """The `intent` argument: the text itself, or the path of a file holding it."""
    value = ctx.need("intent")
    path = os.path.join(ctx.root, value)
    if "\n" not in value and len(value) < 255 and os.path.isfile(path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    return value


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


def entry_ids(doc, section):
    return [x["id"] for x in doc["sections"].get(section, [])]


def open_tickets_on(ctx, entry_paths, exclude=None):
    """Open tickets other than `exclude` that an entry lists (`pilot.tickets`) and that are being planned, built or reviewed."""
    busy, found = ("status:planning", "status:building", "status:reviewing"), []
    if not ctx.machine:
        return found
    for rel in entry_paths:
        doc = read_doc(os.path.join(ctx.root, rel))
        for n in re.findall(r"\d+", front_value(doc["front"], "pilot.tickets") or ""):
            if exclude is not None and int(n) == int(exclude):
                continue
            raw = ctx.ticket(n)
            labels = {l["name"] if isinstance(l, dict) else l for l in (raw or {}).get("labels", [])}
            if raw and raw.get("state") == "open" and labels & set(busy):
                found.append(int(n))
    return sorted(set(found))


def criteria_of(ctx, paths):
    """{"<entry id>#C1": {"by": …}} for the entries at `paths`."""
    out = {}
    for rel in paths:
        doc = read_doc(os.path.join(ctx.root, rel))
        eid = os.path.splitext(os.path.basename(rel))[0]
        for c in doc["sections"].get("Criteria", []):
            out[f"{eid}#{c['id']}"] = c["fields"]
    return out


# ---- documents of the need, frame and plan workflows ---------------------------------------------------
def uncited_need_problems(doc):
    """`need-sentence-without-criterion` for each Need sentence no criterion's `source` cites."""
    cited = {x.strip() for c in doc["sections"].get("Criteria", []) for x in (c["fields"].get("source") or "").split(",")}
    return [problem("need-sentence-without-criterion", id=s["id"]) for s in doc["sections"].get("Need", []) if s["id"] not in cited]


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


@check("need.check")
def need_check(ctx):
    """--arg entries=<csv of wiki paths: the entries the run writes> [--arg parcours=a,b: the accepted prototype's parcours]"""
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


def frame_check(ctx):
    """--arg entry=<path> --arg intent=<the intent's text, or the path of a file holding it> [--arg accepted=<json: [{id, scope}]>]"""
    doc = ctx.doc("entry")
    return validate_markdown("frame", doc, ctx) + no_undeclared_overlap(doc, ctx) + frame_intent_problems(doc, intent_arg(ctx))


CHECKS["functional-frame.check"] = frame_check
CHECKS["technical-frame.check"] = frame_check


@check("technical-frame.check-2")
def rule_check(ctx):
    """--arg entry=<path> --arg results=<json: rules [{id, of}], examples [{id, of, kind, ok}], violation_detected>"""
    doc, res, problems = ctx.doc("entry"), jsonarg(ctx, "results"), []
    by_rule = {s["id"] for s in doc["sections"].get("Statements", []) if s["fields"].get("by") == "rule"}
    covered = {r.get("of") for r in res.get("rules", [])}
    problems += [problem("statement-without-rule", id=i) for i in sorted(by_rule - covered)]
    known = set(entry_ids(doc, "Statements"))
    problems += [problem("rule-without-statement", id=r.get("id")) for r in res.get("rules", []) if r.get("of") not in known]
    problems += [problem("example-fails", id=e.get("id")) for e in res.get("examples", []) if not e.get("ok")]
    if not res.get("rules"):
        problems.append(problem("empty-rule"))
    if not res.get("violation_detected"):
        problems.append(problem("injected-violation-not-detected"))
    return problems


def load_guidelines(root):
    """({guideline id: {"scope": [...], "statements": [{id, by, says}]}}, ambiguous ids) of the guidelines in force (not `proposed`, `provisional` or `superseded`; no `pilot.status` counts as in force)
    in architecture/guidelines/*.md and architecture/apps/<app>/guidelines/*.md."""
    guidelines, ambiguous = {}, set()
    for path in sorted(glob.glob(os.path.join(root, "architecture", "guidelines", "*.md"))
                       + glob.glob(os.path.join(root, "architecture", "apps", "*", "guidelines", "*.md"))):
        try:
            doc = read_doc(path)
        except (OSError, ValueError):
            continue
        if (front_value(doc["front"], "pilot.status") or "").strip() in ("proposed", "provisional", "superseded"):  # only what is in force binds a plan or a build (as `arch index --active`)
            continue
        scope = [x.strip() for x in (front_value(doc["front"], "pilot.scope") or "").strip("[]").split(",") if x.strip()]
        gid = os.path.splitext(os.path.basename(path))[0]
        if gid in guidelines:  # an id is unique across the whole bundle: two files with one stem make a reference ambiguous
            ambiguous.add(gid)
        guidelines[gid] = {"scope": scope, "statements": [{"id": s["id"], "by": s["fields"].get("by", "judgment"), "says": s["fields"].get("says", "")}
                                                          for s in doc["sections"].get("Statements", [])]}
    return guidelines, ambiguous


def guideline_problems(ctx, tickets, cited, fresh=frozenset()):
    """Each statement of the guidelines (architecture/guidelines/*.md and architecture/apps/<app>/guidelines/*.md) whose scope overlaps a ticket's is applied or waived (`applies`, `waives` + `waiver`)
    by a decision the ticket lists; a reference to an unknown guideline statement is a problem. Only a ticket with a decision of an ADR written in this plan (`fresh`: status `proposed`, or `provisional` for an express)
    is held to it: a ticket that cites only ADRs already accepted is not, and its uncovered statements are reported as the `info` problem `guideline-unchecked`."""
    guidelines, ambiguous = load_guidelines(ctx.root)
    known = {f"{g}#{e}" for g, info in guidelines.items() for e in (x["id"] for x in info["statements"])}
    problems = [problem("guideline-id-ambiguous", id=g) for g in sorted(ambiguous)]
    problems += [problem("unknown-guideline-ref", decision=d, ref=r) for d, refs in sorted(cited.items()) for r in refs if r not in known]
    for t in tickets:
        done = {r for d in t.get("decisions", []) for r in cited.get(d, [])}
        code = {"info": False} if any(d in fresh for d in t.get("decisions", [])) else {"info": True}
        problems += [problem("guideline-without-decision" if not code["info"] else "guideline-unchecked", ticket=t["id"], id=f"{g}#{e}", **({"info": True} if code["info"] else {})) for g, info in guidelines.items()
                     if overlaps(info["scope"], t["scope"]) for e in (x["id"] for x in info["statements"]) if f"{g}#{e}" not in done]
    return problems


ARCH_KINDS = (("OVERVIEW", "overview", "architecture/OVERVIEW.md"), ("RFC", "rfc", "architecture/rfc"), ("ADR", "adr", "architecture/adr"),
              ("TICKET", "ticket", "architecture/tickets"), ("RUNBOOK", "runbook", "architecture/runbooks"))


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
        paths = [os.path.join(root, where)] if where.endswith(".md") else sorted(glob.glob(os.path.join(root, where, "*.md")))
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
    return re.split(r"[*?\[]", pattern, 1)[0].rstrip("/")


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
        files[tid] = [x.strip() for x in (front_value(doc["front"], "allowed_files") or "").strip("[]").split(",") if x.strip()]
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


GATE_BUILD = ("always", "features", "never")  # `gate.build` of .pilot/state.json: when the build ends on a human's final gate


@condition("build.gate-required")
@check("build.gate-required", gh=True)
def gate_required(ctx):
    """--arg ticket=N: the build's final human gate applies to this ticket (ok), or `gate-not-required` says why not. `gate.build` of
    `.pilot/state.json` is `always` (default), `features` (only a `type:feature` ticket) or `never`; the `auto-merge` label waives it for the ticket."""
    try:
        with open(os.path.join(ctx.root, ".pilot", "state.json"), encoding="utf-8") as handle:
            mode = ((json.load(handle) or {}).get("gate") or {}).get("build")
    except (OSError, ValueError, AttributeError):
        mode = None
    if mode == "never":
        return [problem("gate-not-required", reason="gate.build is never")]
    raw = ctx.ticket(ctx.need("ticket")) or {}
    labels = {l["name"] if isinstance(l, dict) else l for l in raw.get("labels", [])}
    if not any(l.startswith("level:") for l in labels):  # unreadable, or not a ticket: the gate stays
        return [problem("ticket-unreadable", ticket=ctx.need("ticket"), info=True)]  # `info`: not a reason to skip the gate
    if "auto-merge" in labels:
        return [problem("gate-not-required", reason="the ticket is auto-merge")]
    if mode == "features" and "type:feature" not in labels:
        return [problem("gate-not-required", reason="gate.build is features and the ticket is not a feature")]
    return []


CRITERION_REF_RE = re.compile(r"[\w.-]+#C\d+")


def ticket_criteria(ctx, raw):
    """{"<id>#C1": fields} of the ticket, or None when they cannot be determined: the criteria of the wiki entries listing the ticket in `pilot.tickets`
    and of the `architecture/…md` ADRs its body cites, narrowed to the ids its body names (a task carries a subset)."""
    number, found = int(ctx.need("ticket")), {}
    for base, only_listing in (("wiki", True), ("architecture", False)):
        for path in glob.glob(os.path.join(ctx.root, base, "**", "*.md"), recursive=True):
            rel = os.path.relpath(path, ctx.root).replace(os.sep, "/")
            try:
                doc = read_doc(path)
                listed = number in [int(n) for n in re.findall(r"\d+", front_value(doc["front"], "pilot.tickets") or "")]
            except (OSError, ValueError):
                return None
            if listed if only_listing else rel in (raw.get("body") or ""):
                found.update(criteria_of(ctx, [rel]))
    named = set(CRITERION_REF_RE.findall(raw.get("body") or "")) & set(found)
    return {c: found[c] for c in named} if named else found or None


@condition("build.e2e-required")
@check("build.e2e-required", gh=True)
def e2e_required(ctx):
    """--arg ticket=N: the build's e2e steps apply (ok) when a criterion of the ticket is verified `by: e2e`, else `e2e-not-required`; criteria that cannot be determined keep the steps."""
    raw = ctx.ticket(ctx.need("ticket")) or {}
    if not any((l["name"] if isinstance(l, dict) else l).startswith("level:") for l in raw.get("labels", [])):
        return [problem("ticket-unreadable", ticket=ctx.need("ticket"), info=True)]
    crit = ticket_criteria(ctx, raw)
    if crit is None:
        return [problem("criteria-unreadable", ticket=ctx.need("ticket"), info=True)]  # `info`: not a reason to skip
    if any((c.get("by") or "").strip() == "e2e" for c in crit.values()):
        return []
    return [problem("e2e-not-required", reason="no criterion of the ticket is verified by e2e")]


@check("build.claim", gh=True)
def build_claim(ctx):
    """--arg ticket=N [--arg entries=<paths> --arg adrs=<paths>]: criteria ready (or in gap for a fix, provisional for an express), ADRs accepted, dependencies merged, no other open ticket on them"""
    raw = ctx.ticket(ctx.need("ticket"))
    labels = {l["name"] if isinstance(l, dict) else l for l in (raw or {}).get("labels", [])}
    problems = []
    if raw is None or not labels & {"status:ready", "status:building"}:  # claimed first: already `building`
        problems.append(problem("not-ready"))
    okay = {"specified", "provisional"} if "fix" not in labels else {"specified", "implemented", "provisional"}
    for rel in csv(ctx, "entries"):
        doc = read_doc(os.path.join(ctx.root, rel))
        if front_value(doc["front"], "pilot.status") not in okay:
            problems.append(problem("criteria-not-ready", entry=rel))
    for rel in csv(ctx, "adrs"):
        status = front_value(read_doc(os.path.join(ctx.root, rel))["front"], "pilot.status")
        if status not in ("accepted",) + (("provisional",) if "express" in labels else ()):
            problems.append(problem("adr-not-accepted", adr=rel, status=status))
    if ctx.machine and raw:
        from pilot import normalize  # the engine's own normalisation of an issue
        deps = ctx.machine.blocking_dependencies(normalize(raw))
        problems += [problem("depends-on-open", ticket=d) for d in deps]
    problems += [problem("other-ticket-on-criteria", ticket=n) for n in open_tickets_on(ctx, csv(ctx, "entries"), ctx.args.get("ticket"))]
    return problems


def _results_problems(ctx, rules):
    res = jsonarg(ctx, "results")
    return [problem(code, **({"detail": res.get(key)} if res.get(key) not in (None, True) else {})) for key, code in rules if not res.get(key)]


COMMAND_TIMEOUT = 900  # seconds a project command may run before the check fails it
TAIL_CHARS = 600


def project_command(root, key):
    """`commands.<key>` of `.pilot/state.json`: the command string, or None when it is absent or empty (nothing is then executed)."""
    try:
        with open(os.path.join(root, ".pilot", "state.json"), encoding="utf-8") as handle:
            value = ((json.load(handle) or {}).get("commands") or {}).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return value.strip() if isinstance(value, str) and value.strip() else None


def run_project_command(root, command):
    """Run a project command from the project root: (ok, exit code or "timeout", tail of its output). Who can edit `.pilot/state.json` controls what runs here."""
    try:
        out = subprocess.run(command, shell=True, cwd=root, capture_output=True, text=True, timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, "timeout", f"no exit after {COMMAND_TIMEOUT}s"
    return out.returncode == 0, out.returncode, ((out.stdout or "") + (out.stderr or ""))[-TAIL_CHARS:].strip()


def command_problems(ctx, specs):
    """specs: (command key, problem code). The problems of the configured commands that fail, and the keys that ran: the command's result replaces the one the runner supplied."""
    problems, ran = [], set()
    for key, code in specs:
        command = project_command(ctx.root, key)
        if command:
            ran.add(key)
            ok, status, tail = run_project_command(ctx.root, command)
            if not ok:
                problems.append(problem(code, command=key, detail=f"exit {status}: {tail}" if tail else f"exit {status}"))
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


SCOPE_LINE_RE = re.compile(r"^(Scope|Globs): *(.*?) *$", re.M)


def scope_lines(scope=(), globs=()):
    """The ticket body lines that store a ticket's scope terms and path globs (`Scope: a, b`, `Globs: web/*, api/x.py`); read back by `ticket_scope`."""
    return "\n".join(f"{key}: {', '.join(v)}" for key, v in (("Scope", scope), ("Globs", globs)) if v)


def ticket_scope(body):
    """{"scope": [terms], "globs": [globs]} stored in a ticket body by `scope_lines`: a key is present only when its line is."""
    return {k.lower(): [x.strip() for x in v.split(",") if x.strip()] for k, v in SCOPE_LINE_RE.findall(body or "")}


def build_scope(ctx, results=None):
    """(scope terms, path globs, problems) of the build: from the ticket (`--arg ticket=N`) where its body stores them, the dev's `scope_globs` of the results
    and the runner's `--arg scope=<csv>` only for what it does not (`scope-not-stored`, `info`)."""
    stored = ticket_scope((ctx.ticket(ctx.args["ticket"]) or {}).get("body")) if "ticket" in ctx.args else {}
    terms = stored.get("scope", csv(ctx, "scope"))
    globs = stored.get("globs", (results or {}).get("scope_globs", []))
    missing = [k for k in ("scope", "globs") if k not in stored]
    return terms, globs, [problem("scope-not-stored", info=True, missing=missing)] if missing else []


def guidelines_report(ctx, scope=None):
    """The statements of the guidelines whose scope overlaps `--arg scope=<csv>`, by how each is verified: `guidelines-by-rule` (satisfied when `commands.rules` passes: no question)
    and `guidelines-to-judge` (the exact list the architect reviews), both `info`; `guideline-rule-unconfigured` fails when a statement is verified by `rules` and `commands.rules` is not configured."""
    scope, found = csv(ctx, "scope") if scope is None else scope, {"rule": [], "judgment": []}
    for gid, info in sorted(load_guidelines(ctx.root)[0].items()):
        if overlaps(info["scope"], scope):
            for st in info["statements"]:
                found["rule" if st["by"] == "rule" else "judgment"].append({"id": f"{gid}#{st['id']}", "says": st["says"]})
    problems = []
    if found["rule"]:
        problems.append(problem("guidelines-by-rule", info=True, statements=[x["id"] for x in found["rule"]]))
        if not project_command(ctx.root, "rules"):
            problems.append(problem("guideline-rule-unconfigured", statements=[x["id"] for x in found["rule"]]))
    if found["judgment"]:
        problems.append(problem("guidelines-to-judge", info=True, statements=found["judgment"]))
    return problems


@check("build.guidelines", gh=True)
def build_guidelines(ctx):
    """--arg ticket=N (its stored scope terms; `--arg scope=<csv>` only when the ticket stores none, see `build_scope`): see `guidelines_report`."""
    terms, _, problems = build_scope(ctx)
    return (guidelines_report(ctx, terms) if terms else []) + [p for p in problems if "scope" in p["missing"]]  # nothing stored, nothing supplied: `scope-not-stored`, no list


@check("build.check", gh=True)
def build_check(ctx):
    """--arg results=<json: tests_ok, rules_ok, hypotheses_declared, scope_globs (fallback only), criteria (the ids whose `by` is test), test_refs {id: ["path" | "path::name"]}, diff_paths (used only when git cannot answer)> [--arg base=origin/main]
    The diff is computed here from git against `base`; `results.diff_paths` is a fallback only when git cannot answer. A test reference names an existing file, and the name after `::` appears in it.
    The project's `commands.test`, `commands.rules` and `commands.mutation` (`mutants-survived`) and `commands.coverage` (`changed-lines-uncovered`), when configured, are run here and replace `tests_ok` / `rules_ok`; one that is not configured keeps the supplied value.
    --arg ticket=N: the scope terms (`guideline-rule-unconfigured`, see `build.guidelines`) and the path globs the diff must stay within are those stored in the ticket body; the dev's `scope_globs` and
    `--arg scope=<csv>` serve only for what the ticket does not store (`scope-not-stored`, `info`); the ticket's globs win over a wider dev list."""
    res = jsonarg(ctx, "results")
    problems, ran = command_problems(ctx, (("test", "tests-failing"), ("rules", "rules-failing"), ("mutation", "mutants-survived"), ("coverage", "changed-lines-uncovered")))
    supplied = (("tests_ok", "tests-failing", "test"), ("rules_ok", "rules-failing", "rules"))
    problems += _results_problems(ctx, tuple((k, c) for k, c, cmd in supplied if cmd not in ran) + (("hypotheses_declared", "hypotheses-undeclared"),))
    terms, globs, scope_problems = build_scope(ctx, res)
    problems += scope_problems
    if terms:
        problems += [p for p in guidelines_report(ctx, terms) if p["code"] == "guideline-rule-unconfigured"]
    from fnmatch import fnmatch
    diff = git_diff_paths(ctx.root, ctx.args.get("base", "origin/main"))
    if diff is None:
        diff = res.get("diff_paths", [])
        problems.append(problem("diff-from-supplied-paths", info=True))  # git could not answer: the diff below is the dev's own list
    root = os.path.realpath(ctx.root)
    results_arg = str(ctx.args.get("results", ""))
    own = os.path.relpath(os.path.realpath(os.path.join(root, results_arg)), root) if results_arg and not results_arg.lstrip().startswith(("{", "[")) else None  # the results file this check reads (absolute, `./x`, symlink) and PILOT's own `.pilot/` files are not the work
    diff = [p for p in diff if os.path.normpath(p) != own and not p.startswith(".pilot/") and not is_generated_index(p)]
    problems += [problem("outside-scope", path=p) for p in diff if globs and not any(fnmatch(p, g) for g in globs)]
    refs = res.get("test_refs", {})
    problems += [problem("criterion-without-test", id=c) for c in res.get("criteria", []) if not refs.get(c)]
    for c in res.get("criteria", []):
        for ref in refs.get(c) or []:
            code = test_ref_problem(ctx.root, ref)
            if code:
                problems.append(problem(code, id=c, ref=ref))
    return problems


@check("build.check-2")
def e2e_check(ctx):
    """--arg results=<json: e2e_ok, criteria_e2e (the ids whose `by` is e2e), e2e_refs {id: [tests]}>: each test reference of a criterion carries that id (`<entry>#C<n>`) in its name (`path::name`: a reference without `::` is a problem)"""
    res = jsonarg(ctx, "results")
    problems, ran = command_problems(ctx, (("e2e", "e2e-failing"),))  # a configured `commands.e2e` is run here, the supplied `e2e_ok` is then ignored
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


@check("express.lock", gh=True)
def express_lock(ctx):
    """--arg ticket=N [--arg entry=<path of the provisional need entry: absent for a purely technical need>]: the story the express created is a `level:story` at `status:ready` labelled `express`, its body stores a `Scope:` (the build reads its scope from it), and the entry lists it in `pilot.tickets` (`ticket-not-in-entry`: the build finds its entries from there)."""
    raw = ctx.ticket(ctx.need("ticket")) or {}
    labels = {l["name"] if isinstance(l, dict) else l for l in raw.get("labels", [])}
    if not any(l.startswith("level:") for l in labels):
        return [problem("ticket-unreadable", ticket=ctx.need("ticket"))]
    problems = [problem(code) for code, ok in (("not-a-story", "level:story" in labels), ("not-ready", "status:ready" in labels),
                                               ("not-express", "express" in labels)) if not ok]
    if ctx.args.get("entry"):
        listed = re.findall(r"\d+", front_value(read_doc(ctx.path("entry"))["front"], "pilot.tickets") or "")
        if str(int(ctx.need("ticket"))) not in listed:
            problems.append(problem("ticket-not-in-entry"))
    return problems + ([] if ticket_scope(raw.get("body")).get("scope") else [problem("scope-not-stored")])


@check("express.check")
def express_check(ctx):
    """--arg adr=<path of the provisional ADR> --arg plan=<json or path: the one-story plan> [--arg entry=<path of the provisional need entry: absent for a purely technical need, whose criteria live in the ADR>] [--arg changed_paths=<json list>]
    Need side (when there is an entry): format, provisional status, journal, no frame touched, each Need sentence cited, no open ticket on it. Technique side: the ADR is provisional, the plan is one story with a `type` (`plan-type-missing`), and `plan.check` runs on it (every ticket's `scope` non-empty: `plan-scope-empty`, checked before `express.lock` creates anything)
    (criteria in the ticket, decisions cover them, unknown refs, guideline coverage)."""
    entry, problems = ctx.args.get("entry"), []
    if ctx.no_vocabulary():
        return ctx.no_vocabulary()
    if entry:
        doc = ctx.doc("entry")
        problems += validate_markdown("need-entry", doc, ctx)
        problems += uncited_need_problems(doc)
        if front_value(doc["front"], "pilot.status") != "provisional":
            problems.append(problem("not-provisional"))
        previous = ctx.previous("entry")
        problems += journal_problems(doc, previous)
        problems += journal_restates(doc, previous, discarded=True)
        problems += no_undeclared_overlap(doc, ctx)
        problems += [problem("ticket-open-on-criteria", ticket=n) for n in open_tickets_on(ctx, [entry])]
    adr = read_doc(ctx.path("adr"))
    if (front_value(adr["front"], "pilot.status") or "").strip() != "provisional":
        problems.append(problem("adr-not-provisional"))
    if not entry and not adr["sections"].get("Criteria"):
        problems.append(problem("nothing-to-verify"))  # no entry and no criterion of its own in the ADR
    frames = ("architecture/guidelines/", "architecture/overview", "architecture/scopes", "wiki/vocabulary", "design/")
    problems += [problem("frame-modified", path=p) for p in jsonarg(ctx, "changed_paths", []) if p.startswith(frames)]
    plan = jsonarg(ctx, "plan")
    tickets = plan.get("tickets") if isinstance(plan, dict) else None
    if isinstance(tickets, list) and (len(tickets) != 1 or any(not isinstance(t, dict) or t.get("level") != "story" for t in tickets)):
        problems.append(problem("not-one-story"))
    if isinstance(tickets, list) and len(tickets) == 1 and isinstance(tickets[0], dict) and not tickets[0].get("type"):
        problems.append(problem("plan-type-missing"))  # `ticket create --type` is required and a story has no parent to inherit it from
    sub = Ctx({"plan": ctx.args["plan"], "entries": entry or "", "adrs": ctx.args["adr"], "orientation": "express"}, ctx.root, ctx.run, ctx.machine)
    return problems + plan_check(sub)


@check("persona.check")
def persona_check(ctx):
    """--arg entry=<path>: the format, then `persona-near-duplicate` (its whole text overlaps another persona's of wiki/persona/ by `PERSONA_JACCARD` or more; a file that cannot be read is skipped)
    and `persona-prescribes-behavior` (each sentence of a line is checked for a phrase of `PRESCRIPTIVE`; a leading `PRESCRIPTIVE_START` imperative only on the first sentence of the line)"""
    doc = ctx.doc("entry")
    problems = validate_markdown("persona", doc, ctx)
    own = os.path.splitext(os.path.basename(ctx.need("entry")))[0]

    def whole(d):
        parts = []
        for lines in d["prose"].values():
            for line in lines.splitlines():
                cells = line[2:].split(" | ") if line.startswith("- ") else None
                if cells and re.match(r"^[A-Z]+\d+$", cells[0].strip()):  # an entry line `ID | field: value`: the id and the field names are not content
                    parts.append(" ".join(re.sub(r"^[a-z_]+:\s*", "", c.strip()) for c in cells[1:]))
                else:
                    parts.append(line)
        return tokens(" ".join(parts))
    words = whole(doc)
    for path in sorted(glob.glob(os.path.join(ctx.root, "wiki", "persona", "*.md"))):
        other = os.path.splitext(os.path.basename(path))[0]
        if other == own or not words:
            continue
        try:
            theirs = whole(read_doc(path))
        except (OSError, UnicodeDecodeError):
            continue
        if jaccard(words, theirs) >= PERSONA_JACCARD:
            problems.append(problem("persona-near-duplicate", persona=other))
    for lines in doc["prose"].values():
        for line in lines.splitlines():
            text = (line.split("text:", 1)[-1] if line.startswith("- ") else line).strip().lower()
            for i, sentence in enumerate(re.split(r"(?<=[.!?;])\s+", text)):
                sentence = sentence.strip()
                hit = next((m.group(0) for p in PRESCRIPTIVE if (m := re.search(p, sentence))), None)
                if not hit and i == 0:
                    hit = (re.match(PRESCRIPTIVE_START, sentence) or [None])[0]
                if hit:
                    problems.append(problem("persona-prescribes-behavior", phrase=hit))
    return problems


@check("user-flow.check")
def user_flow_check(ctx):
    """--arg entry=<path>"""
    doc = ctx.doc("entry")
    problems = validate_markdown("user-flow", doc, ctx)
    problems += journal_problems(doc, ctx.previous("entry"))
    steps = {s["id"]: s for s in doc["sections"].get("Steps", [])}
    created = {c["fields"].get("from") for c in doc["sections"].get("Candidates", [])}
    problems += [problem("to-create-without-candidate", step=i) for i, s in steps.items() if s["fields"].get("source") == "to-create" and i not in created]
    for p in (front_value(doc["front"], "pilot.personas") or "").strip("[]").split(","):
        if p.strip() and not os.path.exists(os.path.join(ctx.root, "wiki", "persona", f"{p.strip()}.md")):
            problems.append(problem("unknown-persona", persona=p.strip()))
    return problems


@check("report.check")
def report_check(ctx):
    """--arg form=<json or path to a JSON file> [--arg known_versions=<json list>]"""
    form = jsonarg(ctx, "form")
    problems = validate_json(form, formats()["formats"]["report-form"]["json"])
    known = jsonarg(ctx, "known_versions", None)
    if not problems and known is not None and form["seen"] not in known and not DATE_RE.match(form["seen"]):
        problems.append(problem("unknown-version", seen=form["seen"]))
    shot = form.get("screenshot") if isinstance(form, dict) else None
    if shot and not (os.path.exists(os.path.join(ctx.root, shot)) and os.path.getsize(os.path.join(ctx.root, shot)) > 0):
        problems.append(problem("screenshot-unreadable", path=shot))
    return problems


@check("report.check-2")
def report_qualification_check(ctx):
    """--arg qualification=<json: kind, cites [ids], severity, scope [terms]> --arg known_ids=<json list>"""
    q, problems = jsonarg(ctx, "qualification"), []
    if q.get("kind") not in ("gap", "uncovered", "technical", "conform", "duplicate"):
        problems.append(problem("kind-missing"))
    if q.get("severity") not in ("blocking", "major", "minor"):
        problems.append(problem("severity-missing"))
    known = set(jsonarg(ctx, "known_ids", []))
    problems += [problem("cited-id-unknown", id=c) for c in q.get("cites", []) if c not in known]
    if q.get("kind") in ("gap", "conform", "duplicate") and not q.get("cites"):
        problems.append(problem("nothing-cited"))
    problems += [problem("unknown-scope", scope=s) for s in q.get("scope", []) if s not in ctx.scopes()]
    return problems


@check("accept.eligibility")
def accept_eligibility(ctx):
    """--arg deployed=<json: version, contains [commits], healthy> --arg merges=<json list of commits> [--arg persona=id] --arg executant=human|ai [--arg criteria_by=<json list>]"""
    dep, problems = jsonarg(ctx, "deployed"), []
    contained = set(dep.get("contains", []))
    problems += [problem("merge-not-deployed", commit=c) for c in jsonarg(ctx, "merges", []) if c not in contained]
    if not dep.get("healthy", True):
        problems.append(problem("environment-unhealthy"))
    persona = ctx.args.get("persona")
    if persona and persona != "none" and not os.path.exists(os.path.join(ctx.root, "wiki", "persona", f"{persona}.md")):
        problems.append(problem("unknown-persona", persona=persona))
    if ctx.args.get("executant") == "ai" and {"human", "judgment"} & set(jsonarg(ctx, "criteria_by", [])):
        problems.append(problem("human-required"))
    return problems


@check("accept.check")
def accept_plan_check(ctx):
    """--arg plan=<json or path to a JSON file> --arg criteria=<json list of the ids or steps the plan must cover>"""
    plan = jsonarg(ctx, "plan")
    problems = validate_json(plan, formats()["formats"]["recipe-plan"]["json"])
    if problems:
        return problems
    wanted = set(jsonarg(ctx, "criteria", []))
    sources = {c["source"] for c in plan["cases"]}
    return [problem("case-without-source", source=s) for s in sorted(sources - wanted)] + \
           [problem("criterion-without-case", id=c) for c in sorted(wanted - sources)]


@check("accept.dossier")
def accept_dossier(ctx):
    """--arg record=<json or path to a JSON file> --arg plan=<json or path to a JSON file>"""
    rec, plan = jsonarg(ctx, "record"), jsonarg(ctx, "plan")
    problems = validate_json(rec, formats()["formats"]["recipe-record"]["json"])
    if problems:
        return problems
    done = {r["case"]: r for r in rec["results"]}
    for case in plan["cases"]:
        r = done.get(case["id"])
        if r is None:
            problems.append(problem("case-without-result", case=case["id"]))
        elif not (r.get("proof") or r.get("comment")):
            problems.append(problem("result-without-proof", case=case["id"]))
    return problems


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
@condition("design-system-exists")
def design_system_exists(ctx):
    """The project has a design system: a document under `design/` in the `design-entry` format with at least one token."""
    found = []
    for base, _dirs, files in os.walk(os.path.join(ctx.root, "design")):
        found += [os.path.join(base, f) for f in sorted(files) if f.endswith(".md")]
    for path in sorted(found):
        try:
            if read_doc(path)["sections"].get("Tokens"):
                return []
        except (OSError, ValueError, KeyError):
            continue
    return [problem("design-system-missing")]
