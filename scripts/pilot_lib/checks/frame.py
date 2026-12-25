"""Helpers of the tech and design-system checks, and of the wait conditions."""
import datetime
import glob
import json
import os
import re
import subprocess
import unicodedata
from .core import problem
from .lexical import glob_prefix
from .grammar import bullet_value, read_spec, spec_blocks, spec_formats, spec_section
from .plan import plan_tickets
from .cycle import change_folder, gate_verdict, record_reasons
from .source import TRIVIAL_NUMBERS, is_test_path, spec_numbers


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


def csv(ctx, key, default=""):
    return [x.strip() for x in ctx.args.get(key, default).split(",") if x.strip()]


def jsonarg(ctx, key, default=None):
    """A JSON argument (inline or the path of a JSON file), parsed."""
    return ctx.json(key) if key in ctx.args else default


def raw_texts(root, rels):
    return "\n".join(open(os.path.join(root, r), encoding="utf-8", errors="replace").read() for r in rels if os.path.isfile(os.path.join(root, r))).lower()


def fold(text):
    """A text compared as written by a person: NFKC, typographic quotes and apostrophes made plain, lowercase, one space between words."""
    text = unicodedata.normalize("NFKC", text).translate({0x2019: "'", 0x2018: "'", 0x201C: '"', 0x201D: '"', 0xAB: '"', 0xBB: '"'})
    return " ".join(text.lower().split())


def committed_raw(root, rel):
    """The text of an entry as the default branch has it, or None when it has none."""
    for ref in ("origin/main", "main", "origin/master", "master"):
        out = subprocess.run(["git", "show", f"{ref}:{rel}"], cwd=root, capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout
    return None


def committed_text(root, rel):
    """The text of an entry as the default branch has it (what a rewrite starts from), or ''."""
    return (committed_raw(root, rel) or "").lower()


def unstated_values(text, source):
    """The numbers (other than 0, 1, 2, -1; not a date, an id or a step marker) and the quoted texts (`"…"`, `«…»`, two characters or more) of `text` that `source` does not state."""
    low, numbers = fold(source), spec_numbers(source)
    plain = re.sub(r"(?i)\b(step|étape|etape|case|cas|point)\s+\d+|\(\d+\)", "", re.sub(r"(?<=\d)[ \u202f\u00a0,_](?=\d{3}\b)", "", text))
    found = [n for n in re.findall(r"(?<![\w#-])\d+(?:\.\d+)?(?![\w]|-\d{2}\b)", plain) if n not in TRIVIAL_NUMBERS and n not in numbers]
    found += [q for q in (a or b for a, b in re.findall(r'"([^"\n]{2,})"|«\s*([^»\n]{2,}?)\s*»', text)) if fold(q) not in low]
    return found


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
    """The text of the decisions and rules of a guideline or a component (name, prose and every bullet) and a component's `Use when`; not its steps, whose paths and commands come from the code (the judge reads them)."""
    when = spec_section(doc, "Use when")
    return (when["prose"] + " " if when else "") + " ".join(" ".join([b["name"], b["prose"]] + [str(x["value"]) for x in b["bullets"]]) for sec in ("Decisions", "Rules") for b in spec_blocks(doc, sec))


def frame_rules(ctx):
    """{`<id>#R<n>`: by} of the rules of the `entries` guidelines and components."""
    out = {}
    for _rel, doc in frame_entries(ctx):
        gid = doc["front"].get("id", "")
        for b in spec_blocks(doc, "Rules", "Rule"):
            out[f"{gid}#{b['id']}"] = bullet_value(b, "by")
    return out


def frame_gate(ctx, name, always, extra=()):
    def why():
        out = record_reasons(ctx)
        if "rule" in frame_rules(ctx).values():
            out.append("rule-by-rule")
        return out + list(extra)
    return gate_verdict(ctx, "tech." + name, why, always)


APP_RE = r"[a-z0-9][a-z0-9-]*"  # the name of an app in the overview
COMMAND_KEYS = ("test", "rules", "e2e", "mutation", "coverage", "build", "a11y", "render", "version")  # the project's own commands the checks read results from
PER_APP_KEYS = ("test", "rules", "e2e", "mutation", "coverage")  # the commands an app may have of its own: those a build runs for the apps its ticket touches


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


def overview_apps(root):
    """{app: path} of the apps `architecture/OVERVIEW.md` lists (its `Apps` lines with a `path`), the path without `./` or a trailing slash."""
    return overview_apps_at(os.path.join(root, "architecture", "OVERVIEW.md"))


def overview_apps_at(path):
    """`overview_apps` of the (v14) overview file at `path`: its `### App:` blocks."""
    return overview_apps_of(read_spec(path)) if os.path.isfile(path) else {}


def overview_apps_of(doc):
    """`overview_apps` of the parsed (v14) overview."""
    paths = {b["id"]: (bullet_value(b, "path") or "").strip().strip("`").strip() for b in spec_blocks(doc, "Apps", "App")}
    return {name: re.sub(r"^\./|/+$", "", where) for name, where in paths.items() if where and where not in (".", "./")}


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


def tautological_lines(root, path):
    """[line number] of the lines of a test file that assert what is true whatever the code does (`spec.tautological_tests`: `expect(true).toBe(true)`, `assert True`); an unreadable file has none."""
    full = os.path.realpath(os.path.join(root, path))
    if not (full.startswith(os.path.realpath(root) + os.sep) and os.path.isfile(full)):
        return []
    patterns = [re.compile(p) for p in spec_formats()["tautological_tests"]]
    with open(full, encoding="utf-8", errors="replace") as handle:
        return [n for n, line in enumerate(handle, 1) if any(p.search(line.strip()) for p in patterns)]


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
    folder, the wiki (the merged delta), the architecture (its guidelines), the generated indexes and the test files (`is_test_path`)."""
    from fnmatch import fnmatch
    folder = change_folder(root, change_id, history=True)
    plan_path = os.path.join(folder or "", "plan.md")
    if not folder or not os.path.isfile(plan_path):
        return [problem("change-not-found", id=change_id)]
    allowed = [g for t in plan_tickets(read_spec(plan_path)) for g in t["paths"]]
    ok = lambda p: p.startswith((f"changes/{change_id}/", "wiki/", "architecture/")) or is_generated_index(p) or is_test_path(p) or any(fnmatch(p, g) for g in allowed)  # noqa: E731
    return [problem("outside-allowed-files", path=p) for p in files if not ok(p)]


# ---- wait conditions (evaluated by the engine at entry and at each resume) -------------------------------
CHILD_OK = ("accepted", "merged", "ok")
