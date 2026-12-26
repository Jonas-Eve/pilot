"""The source diff against the spec: what a build may add that no scenario states."""
import os
import re
import subprocess
import time
from .core import DESIGN_FILE, problem
from .context import BadArg
from .registry import NEEDS_GH
from .grammar import read_spec
from .delta import wiki_requirements
from .lexical import TEST_PATH, is_test_path
from .changemech import unverified_requirements
from .cycle import gate_verdict, record_reasons


# ---- the source diff against the spec: what build may add that no scenario, change element or declared assumption states ------------------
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


def without_template_lines(added, rendered):
    """The added lines a component's template did not write: {path: lines} minus, per path, the lines of `rendered` ({path: text})."""
    out = {}
    for path, lines in added.items():
        generated = {line.strip() for line in rendered.get(path, "").splitlines()}
        kept = [line for line in lines if line.strip() not in generated]
        if kept:
            out[path] = kept
    return out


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


CI_WAIT, CI_POLL = 600, 15  # seconds: how long a `*.pr-ci` check waits for the CI, and the interval between two reads
_sleep = time.sleep  # replaced by the tests


NEEDS_GH.update(("proto.pr-ci", "tech.pr-ci"))


RECORD_PATH = ".pilot/accept/record.json"  # the record `accept.dossier` passed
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


def run_name(ctx):
    """`<workflow>/<target>` of the run a check belongs to, from its record (`accept` when the check runs outside one)."""
    rec = ctx.record or {}
    return f"{rec['workflow']}/{(rec.get('target') or [''])[0]}" if rec.get("workflow") else "accept"


def fix_texts(cid, run, title, failures):
    """(`change.md`, `plan.md`) of the change a recette creates for its failed scenarios: `skip_specs`, `from` the run, one ticket per failed scenario."""
    change = "\n".join(["---", f"id: {cid}", "status: approved", "skip_specs: true", f"from: {run}", "---", "## Intent", f"Fix the scenarios that failed the recette {run}."]) + "\n"
    lines = ["---", f"id: {cid}", f"title: {title}", f"description: corrections of the recette {run}", "---", "## Technical Decisions", "## Tickets"]
    for n, f in enumerate(failures, 1):
        lines += [f"### TCK-{n:02d} Fix {f['source']}", "- layer: code", "- kind: code", f"- covers: {f['source']}", "- depends_on:", f"- allowed_paths: {', '.join(f['paths'])}",
                  f"- check: {f['check']}", "- do:", f"  - make the scenario pass: {f['comment']}", "- exit:", f"  - the scenario {f['source']} passes"]
    return change, "\n".join(lines) + "\n"


def component_duplicates(doc, previous):
    """`component-duplicate` for each pair of components of one category with the same non-empty tokens, when one of the two is new or changed since `previous`."""
    def shape(d):
        return {c["id"]: (c["fields"].get("category"), frozenset(x.strip() for x in c["fields"].get("tokens", "").split(",") if x.strip()))
                for c in (d or {"sections": {}})["sections"].get("Components", [])}
    now, before = shape(doc), shape(previous)
    ids = sorted(now)
    return [problem("component-duplicate", components=[a, b]) for i, a in enumerate(ids) for b in ids[i + 1:]
            if now[a] == now[b] and now[a][1] and (before.get(a) != now[a] or before.get(b) != now[b])]


def design_gate(ctx, name, always, extra):
    def why():
        out = record_reasons(ctx)
        if extra(ctx):
            out.append("existing-element-changed" if name == "gate" else "uncovered")
        return out
    return gate_verdict(ctx, "proto." + name, why, always)


def design_elements(doc):
    """{id: (category, tokens, states, light, dark)} of the tokens, components and rules of a design-system document (None: {})."""
    out = {}
    for sec in ("Tokens", "Components", "Rules"):
        for x in (doc or {"sections": {}})["sections"].get(sec, []):
            out[x["id"]] = tuple(sorted(x["fields"].items()))
    return out


def design_entry_changed(ctx):
    """Whether the entry modifies or removes a token, a component or a rule that `main` already has."""
    ctx.args.setdefault("entry", DESIGN_FILE)  # the engine passes none unless the run noted one
    if not os.path.isfile(ctx.path("entry")):
        return True
    before = design_elements(ctx.previous("entry"))
    now = design_elements(ctx.doc("entry"))
    return any(now.get(i) != v for i, v in before.items())
