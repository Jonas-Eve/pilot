#!/usr/bin/env python3
"""Mechanical coherence checks for this repo (maintainers of PILOT only; never copied into a project).

Automates the checks CLAUDE.md §3 asks for by hand (cross-references, persona/task-doc lists, label vocabulary,
marked blocks, size of the LLM-read files). No judgment: a finding is either an error (exit 1) or a warning.

Run: python3 scripts/lint_pilot.py [--root DIR] [--json]
"""
import argparse
import importlib.util
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SIZE_WARN = {"skill": 26000, "agent": 5000, "doc": 30000}  # bytes: past it, a file loaded on every run deserves a look
LABEL_RE = re.compile(r"`((?:status|type|level|priority|run):[a-z0-9-]+)`")
DOC_RE = re.compile(r"pilot-(?:task|link)-[a-z0-9-]+\.md")
NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split())}
PERSONAS_RE = re.compile(r"\b(%s)\s+personas\b" % "|".join(NUMBER_WORDS), re.I)
OF_THE_RE = re.compile(r"\bof the (%s)\b" % "|".join(NUMBER_WORDS), re.I)
DOC_SECTION_RE = re.compile(r"`(?:\.pilot/(pilot-[a-z-]+\.md)|\.claude/skills/([a-z-]+)/SKILL\.md)`(?:\s+§[\d.]+)?\s+\"([^\"\n]{4,})\"")
COMMAND_RE = re.compile(r"python3 \.pilot/pilot\.py\s+([a-z][a-z-]*)")
RUN_CALL_RE = re.compile(r"pilot\.py\s+run\s+([a-z][a-z-]*)([^`\n]*)")
RESULT_RE = re.compile(r"--result\s+([A-Za-z:<>]+)")
MARKER_RE = re.compile(r"<!-- PILOT:([A-Z_]+):(START|END) -->")


def load_pilot(root):
    spec = importlib.util.spec_from_file_location("pilot_engine", root / "scripts" / "pilot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DONE, WAIT = "<done>", "<wait>"


def workflow_edges(steps):
    """The transitions `Machine.run_advance` makes, read from the data: {(step id, result): {next step id | DONE | WAIT}}.
    A step opened only by `blocked`, or `jump_only` (a `reject` leads to it), is skipped by ok/skip; a step with `only_if` may be skipped too (`skip` is the runner's on a `human-optional` step only); `answer` is the ask step's exit (`run answer`); both executants of an
    alternative are walked. `test_pilot.py` checks these against the engine itself."""
    edges, ids = {}, [s["id"] for s in steps]

    def add(step, result, target):
        edges.setdefault((step["id"], result), set()).add(target)

    def following(i, executant):
        j = i + 1
        if j + 1 < len(steps) and steps[j + 1].get("alt_of") == steps[j]["id"]:
            return j + 1 if executant == "human" else j
        if j < len(steps) and steps[j].get("alt_of") == steps[i]["id"]:
            return j + 1
        return j

    def opened_by_blocked(i):
        return i < len(steps) and steps[i]["kind"] == "human-optional" and steps[i].get("open_if") == "blocked"

    def landing(step_id, executant):  # a jump back to the AI alternative lands on the human one when the human is the executant
        j = ids.index(step_id) + 1 if step_id in ids else len(steps)
        return steps[j]["id"] if executant == "human" and j < len(steps) and steps[j].get("alt_of") == step_id else step_id

    for i, s in enumerate(steps):
        for executant in ("ai", "human"):
            if s.get("loop_to"):
                add(s, "loop", landing(s["loop_to"], executant))
            rule = s.get("on_fail")
            if rule:
                add(s, "fail", landing(rule["to"], executant))
            for r in s.get("on_reject", []):
                add(s, "reject:" + r["label"], landing(r["to"], executant))
            target, reachable = following(i, executant), []
            while opened_by_blocked(target) or target < len(steps) and steps[target].get("jump_only"):
                target = following(target, executant)
            reachable.append(target)
            while target < len(steps) and steps[target].get("only_if"):  # the engine skips it when its condition does not hold
                target = following(target, executant)
                reachable.append(target)
            for result in () if opened_by_blocked(i) else ("ok", "skip") if s["kind"] == "human-optional" else ("ok",):
                for t in reachable:
                    add(s, result, DONE if s["kind"] == "end" or t >= len(steps) else ids[t])
        if s.get("ask"):
            add(s, "blocked", s["ask"])
        if s["kind"] == "human-optional" and s.get("open_if") == "blocked" and s.get("loop_to"):
            add(s, "answer", s["loop_to"])
        rule = s.get("on_fail")
        if rule:
            gate = next((x["id"] for x in steps[i + 1:] if x["kind"] == "human-gate"), None)
            add(s, "fail", (gate or WAIT) if rule.get("then") == "gate" else WAIT)
    return edges


def graph_problems(wfs):
    """Invariants of every workflow as a graph: findings as (workflow, step, code, message)."""
    found = []
    for wid, wf in wfs.items():
        steps = wf["steps"]
        by_id = {s["id"]: i for i, s in enumerate(steps)}
        edges = workflow_edges([s for s in steps])

        def bad(step, code, msg):
            found.append((wid, step["id"] if step else "", code, msg))

        for i, s in enumerate(steps):
            if s.get("alt_of") and by_id.get(s["alt_of"]) != i - 1:
                bad(s, "alt-not-adjacent", f"`{s['id']}` is an alternative of `{s['alt_of']}`, which must be the step just before it")
            for field, target in [("loop_to", s.get("loop_to")), ("on_fail.to", (s.get("on_fail") or {}).get("to"))] + \
                    [(f"on_reject[{r['label']}]", r["to"]) for r in s.get("on_reject", [])]:
                if target in by_id and by_id[target] >= i:
                    bad(s, "forward-loop", f"{field} -> `{target}` does not go back")
            rule = s.get("on_fail")
            if rule and rule.get("then") not in ("gate", "wait"):
                bad(s, "bad-then", f"on_fail.then is `{rule.get('then')}`: `gate` or `wait`")
            if rule and rule.get("then") == "gate" and not any(x["kind"] == "human-gate" for x in steps[i + 1:]):
                bad(s, "gate-missing", "on_fail.then `gate` but no human gate follows: the run would wait with no gate")
            if s.get("ask"):
                asked = steps[by_id[s["ask"]]] if s["ask"] in by_id else None
                producers = {s["id"]} | {x["id"] for x in steps if x.get("alt_of") == s["id"]}
                if asked is not None and asked.get("loop_to") not in producers:
                    bad(s, "ask-not-returning", f"`{s['ask']}` loops to `{asked.get('loop_to')}`, not back to `{s['id']}` or its alternative")
        reached, todo = set(), [steps[0]["id"]]
        while todo:
            cur = todo.pop()
            if cur in reached or cur not in by_id:
                continue
            reached.add(cur)
            todo += [t for (sid, _r), ts in edges.items() if sid == cur for t in ts if t not in (DONE, WAIT)]
        for s in steps:
            if s["id"] not in reached:
                bad(s, "unreachable", "no ok/skip/loop/fail/reject/blocked path from the first step reaches it")
        ends, grew = {s["id"] for s in steps if (s["id"], "ok") in edges and DONE in edges[(s["id"], "ok")]}, True
        while grew:  # a step is safe when an ok/skip/answer path leads from it to the end of the run
            grew = False
            for (sid, result), ts in edges.items():
                if sid not in ends and result in ("ok", "skip", "answer") and ts & ends:
                    ends.add(sid)
                    grew = True
        for s in steps:
            if s["id"] in reached and s["id"] not in ends:
                bad(s, "no-path-to-end", "no ok path leads from this step to the end of the run")
    by_judge = {}
    for wf in wfs.values():
        for s in wf["steps"]:
            if s.get("judge"):
                by_judge.setdefault(s["judge"], []).append(s["questions"])
    for jid, qs in sorted(by_judge.items()):  # steps sharing a judge must ask the same questions
        if any(q != qs[0] for q in qs):
            found.append(("", "", "ambiguous-judge", f"judge id {jid} is used with different questions: `pilot.py judge` finds only the first"))
    return found


def frontmatter(text):
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None
    out = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        if _ and not line.startswith(" "):
            out[k.strip()] = v.strip().strip('"')
    return out


class Linter:
    def __init__(self, root):
        self.root = root
        self.findings = []  # (level, rule, file, message)

    def add(self, level, rule, path, msg):
        self.findings.append((level, rule, str(path.relative_to(self.root)) if isinstance(path, pathlib.Path) else path, msg))

    def files(self):
        r = self.root
        skills = sorted((r / ".claude/skills").glob("*/SKILL.md"))
        agents = sorted((r / ".claude/agents").glob("pilot-*.md"))
        docs = sorted((r / "assets/docs").glob("pilot-*.md"))
        return skills, agents, docs

    def check_frontmatter(self, skills, agents):
        for p in skills:
            fm = frontmatter(p.read_text())
            if fm is None or not fm.get("description"):
                self.add("error", "frontmatter", p, "missing frontmatter or description")
            elif fm.get("name") != p.parent.name:
                self.add("error", "frontmatter", p, f"name '{fm.get('name')}' != directory '{p.parent.name}'")
            elif not p.parent.name.startswith("pilot-"):
                self.add("error", "prefix", p, "a project-local skill needs the pilot- prefix")
        for p in agents:
            fm = frontmatter(p.read_text())
            if fm is None or not fm.get("description"):
                self.add("error", "frontmatter", p, "missing frontmatter or description")
            elif fm.get("name") != p.stem:
                self.add("error", "frontmatter", p, f"name '{fm.get('name')}' != file '{p.stem}'")

    def check_doc_refs(self, skills, agents, docs):
        existing = {p.name for p in docs}
        consumers = skills + agents + docs
        cited = {}
        for wf in load_pilot(self.root).load_workflows().values():
            for step in wf["steps"]:
                if step.get("task"):
                    cited.setdefault(f"pilot-task-{step['task']}.md", set()).add(f"workflows/{wf['id']}.json")
        for p in consumers:
            for name in set(DOC_RE.findall(p.read_text())):
                if name == p.name:
                    continue
                cited.setdefault(name, set()).add(p.name)
                if name not in existing:
                    self.add("error", "doc-ref", p, f"cites {name}, which does not exist in assets/docs/")
        for p in docs:
            if p.name.startswith(("pilot-task-", "pilot-link-")) and p.name not in cited:
                self.add("error", "orphan-doc", p, "no skill, agent or doc cites it")

    def check_agents(self, agents, docs):  # the identity files: what a duties paragraph may and may not hold
        existing = {p.name for p in docs}
        for p in agents:
            body = p.read_text()
            at = body.rfind("Your duties")
            if at < 0:
                self.add("error", "agent-duties", p, "no 'Your duties' paragraph listing its task docs")
                continue
            block = body[at:]  # the closing paragraph: duties line(s) and the skim-the-others reminder
            if "\n\n" in block.rstrip() and block.count("\n\n") > 1:
                self.add("warning", "agent-duties", p, "the duties paragraph should end the file")
            listed = set(re.findall(r"pilot-task-[a-z0-9-]+\.md", block))
            if not listed:
                self.add("error", "agent-duties", p, "duties paragraph cites no pilot-task-*.md")
            for name in listed - existing:
                self.add("error", "agent-duties", p, f"duty {name} does not exist")
            for name in set(re.findall(r"pilot-task-[a-z0-9-]+\.md", body[:at])):
                self.add("warning", "agent-duties", p, f"{name} is cited outside the duties paragraph (a persona carries identity only)")

    def check_workflows(self, skills, agents, docs):
        """The workflow data against the files it names: its own problems, the task docs, the personas and their duty lists, a skill per workflow."""
        mod = load_pilot(self.root)
        wfs = mod.load_workflows()
        for prob in mod.workflow_problems(wfs) + mod.pattern_problems(*mod.load_raw()):
            self.add("error", "workflow", "assets/workflows", json.dumps(prob, ensure_ascii=False))
        existing, names = {p.name for p in docs}, {p.stem for p in agents}
        duties = {}
        for wid, wf in wfs.items():
            for step in wf["steps"]:
                if step.get("task") and f"pilot-task-{step['task']}.md" not in existing:
                    self.add("error", "workflow", f"assets/workflows/{wid}.json", f"step {step['id']} names task {step['task']}, which has no doc")
                for agent in step.get("agents", []):
                    if f"pilot-{agent['persona']}" not in names:
                        self.add("error", "workflow", f"assets/workflows/{wid}.json", f"step {step['id']} names persona {agent['persona']}, which has no file")
                    elif step.get("task"):
                        duties.setdefault(agent["persona"], set()).add(f"pilot-task-{step['task']}.md")
        for p in agents:
            persona = p.stem[len("pilot-"):]
            listed = set(re.findall(r"pilot-task-[a-z0-9-]+\.md", p.read_text()[p.read_text().rfind("Your duties"):]))
            if listed != duties.get(persona, set()):
                self.add("error", "agent-duties", p, f"lists {sorted(listed - duties.get(persona, set())) or 'nothing extra'} not given to it by a workflow and misses "
                         f"{sorted(duties.get(persona, set()) - listed) or 'nothing'}")
        have = {p.parent.name for p in skills}
        for wid in wfs:
            if f"pilot-{wid}" not in have:
                self.add("error", "workflow", f"assets/workflows/{wid}.json", f"no skill runs it (pilot-{wid})")
        for name, meta in mod.MODULES.items():
            for skill in meta["skills"]:
                if skill not in have:
                    self.add("error", "module", "scripts/pilot.py", f"module {name} lists skill {skill}, which does not exist")
        try:
            json.loads((self.root / "assets/formats.json").read_text())
        except (OSError, ValueError) as err:
            self.add("error", "formats", "assets/formats.json", str(err))

    def check_runner_asks_the_human(self, skills):
        """A run that waits for a human is shown to the human present, never answered elsewhere: the runner doc says how to handle
        `ask_human` (every kind it can carry) and the answer calls; every human step kind is a wait of the engine; a `--resume` from another session asks the human."""
        mod = load_pilot(self.root)
        runner = self.root / "assets/docs/pilot-link-runner.md"
        text = runner.read_text() if runner.exists() else ""
        if "ask_human" not in text or not re.search(r"SHOW it", text):
            self.add("error", "ask-human", runner, "the runner doc must cite `ask_human` and tell to SHOW it to the present human")
        for kind in ("question", "gate", "input", "discussion", "escalation"):
            if not re.search(rf"\b{kind}\b", text.split("ask_human", 1)[-1][:700]):
                self.add("error", "ask-human", runner, f"the runner's `ask_human` rule does not name the kind `{kind}`")
        if not re.search(r"session\.who", text) or not re.search(r"ask whether to continue", text):
            self.add("error", "ask-human", runner, "the runner's `--resume` step must tell the human who started the run (`session.who`) and ask whether to continue when the recorded session is not the current one")
        if not re.search(r"pilot\.py run session", text):
            self.add("error", "ask-human", runner, "the runner's `--resume` step must say where this session's own id comes from (`pilot.py run session`, never an environment variable)")
        for call in ("run answer", "run advance"):
            if call not in text.split("ask_human", 1)[-1][:1500]:
                self.add("error", "ask-human", runner, f"the runner's `ask_human` rule does not say to record the answer with `{call}`")
        for wid, wf in mod.load_workflows().items():
            for step in wf["steps"]:
                if step["kind"].startswith("human-") and step["kind"] not in mod.HUMAN_WAITS:
                    self.add("error", "ask-human", f"assets/workflows/{wid}.json", f"step {step['id']} is a `{step['kind']}` the engine does not enter as a wait")

    SESSION_KIND_READ = re.compile(r"\b(session|info|got|held|fresh|mine|sess)\w*(\[\"kind\"\]|\.get\(\"kind\"\))")

    def check_engine_is_mode_independent(self):
        """Only the execution-environment adapter of `pilot.py` (between its ADAPTER markers) may read a session's `kind`."""
        path = self.root / "scripts/pilot.py"
        text = path.read_text() if path.exists() else ""
        outside = re.sub(r"# ---- ADAPTER:START.*?# ---- ADAPTER:END[^\n]*\n", "", text, flags=re.S)
        if outside == text:
            self.add("error", "adapter", path, "the session adapter block (ADAPTER:START ... ADAPTER:END) is missing")
        for n, line in enumerate(outside.splitlines(), 1):
            if self.SESSION_KIND_READ.search(line):
                self.add("error", "adapter", path, f"outside the adapter, near line {n}: the engine reads a session's kind: {line.strip()[:80]}")

    SIGNAL_READERS = {"_set_signal", "migrate_labels"}
    SIGNAL_TABLES = {"LABELS"}
    NEEDS_HUMAN_DECIDES = re.compile(
        r"needs-human[^.\n]{0,80}\b(?:out of (?:the )?pools?|excluded|exclude[sd]?|blocks?|blocked|refus\w*|stops?)\b"
        r"|\b(?:pools?|resolve|claim|resume)\b[^.\n]{0,60}\b(?:exclude\w*|refus\w*|skip\w*)\b[^.\n]{0,40}needs-human", re.I)
    REMOVED_COMMAND_RE = re.compile(r"pilot\.py\s+(?:flag|unflag)\b")

    def check_needs_human_is_not_a_gate_in_docs(self, files):
        """A doc or skill never says `needs-human` takes a ticket out of the pools or blocks resolve/claim/resume (it is a signal), nor cites the removed `pilot.py flag|unflag`."""
        for p in files:
            for n, line in enumerate(p.read_text().splitlines(), 1):
                if self.NEEDS_HUMAN_DECIDES.search(line):
                    self.add("error", "needs-human", p, f"line {n}: `needs-human` decides nothing (pools, resolve, claim, resume ignore it): {line.strip()[:90]}")
                if self.REMOVED_COMMAND_RE.search(line):
                    self.add("error", "removed-command", p, f"line {n}: `pilot.py flag`/`unflag` no longer exist: {line.strip()[:90]}")

    def check_needs_human_is_a_signal(self):
        """`needs-human` mirrors a waiting run on GitHub: no decision of `pilot.py` or `pilot_checks.py` reads it, only the signal helper
        (which writes it) and the label migration (a flag with no run record goes to `legacy`) name it in code."""
        import ast
        for name in ("pilot.py", "pilot_checks.py"):
            path = self.root / "scripts" / name
            if not path.exists():
                continue
            tree = ast.parse(path.read_text())
            for stmt in tree.body:  # module level: only the label taxonomy (LABELS) may name it
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
                if not targets or any(isinstance(t, ast.Name) and t.id in self.SIGNAL_TABLES for t in targets):
                    continue
                for node in ast.walk(stmt):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and "needs-human" in node.value:
                        self.add("error", "needs-human", path, f"line {node.lineno}, at module level: `needs-human` is a signal, no decision input (FLAGS, a pool filter…) may name it")
            for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                if fn.name in self.SIGNAL_READERS:
                    continue
                doc = ast.get_docstring(fn, clean=False)
                for node in ast.walk(fn):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and "needs-human" in node.value and node.value != doc:
                        self.add("error", "needs-human", path, f"line {node.lineno}, in `{fn.name}`: `needs-human` is a signal, no decision may name it (only `_set_signal` and `migrate_labels`)")

    def check_workflow_graph(self):
        for wid, step, code, msg in graph_problems(load_pilot(self.root).load_workflows()):
            self.add("error", "workflow-graph", f"assets/workflows/{wid}.json" if wid else "assets/workflows", f"[{code}] {step}: {msg}")

    def check_run_calls(self, files):
        """Every `pilot.py run <sub> …` a doc or skill tells to run names a real subcommand, its real flags, and (advance) a real result."""
        parser = load_pilot(self.root).build_parser()
        top = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
        subs = next(a for a in top["run"]._actions if isinstance(a, argparse._SubParsersAction)).choices
        cited = set()
        for p in files:
            for sub, tail in RUN_CALL_RE.findall(p.read_text()):
                if sub not in subs:
                    self.add("error", "run-call", p, f"`pilot.py run {sub}` is not a subcommand of `pilot.py run`")
                    continue
                cited.add(sub)
                flags = {o for a in subs[sub]._actions for o in a.option_strings}
                for flag in re.findall(r"--[a-z][a-z-]*", tail):
                    if flag not in flags:
                        self.add("error", "run-call", p, f"`pilot.py run {sub}` has no {flag}")
                if sub == "advance":
                    for value in RESULT_RE.findall(tail):
                        if value not in ("ok", "skip", "loop", "fail", "blocked", "reject:<label>") and not value.startswith("reject:"):
                            self.add("error", "run-call", p, f"`run advance --result {value}` is not a result of the engine")
        self.check_claude_run_list(subs)
        for sub in sorted(set(subs) - cited):
            self.add("error", "run-call", "assets/docs", f"`pilot.py run {sub}` exists but no skill or doc tells to run it")

    def check_claude_run_list(self, subs):
        """CLAUDE.md's `run (…)` list of the `pilot.py` paragraph names exactly the subcommands of `pilot.py run`."""
        text = (self.root / "CLAUDE.md").read_text() if (self.root / "CLAUDE.md").exists() else ""
        m = re.search(r"`run` \(([a-z, ]+(?:\[[^\]]*\][a-z, ]*)*)[:)]", text)
        listed = set(re.split(r",\s*", re.sub(r"\s*\[[^\]]*\]", "", m.group(1)).strip())) if m else None  # a `[--flag]` after a name is not part of it
        if listed is not None and listed != set(subs):
            self.add("error", "run-call", "CLAUDE.md", f"lists the run commands {sorted(listed)} but `pilot.py run` has {sorted(subs)}")

    def check_command_keys(self):
        """The keys of `commands` (`COMMAND_KEYS` of pilot.py) are all named where they are listed: the runner doc, `pilot-init`, `pilot-update`."""
        keys = load_pilot(self.root).COMMAND_KEYS
        for rel in ("assets/docs/pilot-link-runner.md", ".claude/skills/pilot-init/SKILL.md", ".claude/skills/pilot-update/SKILL.md"):
            text = (self.root / rel).read_text() if (self.root / rel).exists() else ""
            absent = [k for k in keys if not re.search(rf"\b{k}\b", text)]
            if absent:
                self.add("error", "command-keys", rel, f"does not list the commands keys {absent} of pilot.py")

    def check_labels(self, files):
        mod = load_pilot(self.root)
        known = set(mod.required_labels())
        for p in files:
            for lab in sorted(set(LABEL_RE.findall(p.read_text()))):
                if lab not in known:
                    self.add("error", "label", p, f"`{lab}` is not in the label taxonomy of scripts/pilot.py")

    def check_commands(self, files):
        """Every `python3 .pilot/pilot.py <command>` a skill, doc or refusal message tells to run is a command pilot.py has."""
        mod = load_pilot(self.root)
        parser = mod.build_parser()
        known = set(next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices)
        for p in files + [self.root / "scripts" / "pilot.py"]:
            for cmd in sorted(set(COMMAND_RE.findall(p.read_text()))):
                if cmd not in known:
                    self.add("error", "command", p, f"`pilot.py {cmd}` is not a command of scripts/pilot.py")

    def check_named_lists(self, skills, agents, files):
        """Counts written in words, and the lists `pilot-help` spells out, against what is really there."""
        skill_names = {p.parent.name for p in skills}
        for p in files:
            text = p.read_text()
            for m in PERSONAS_RE.finditer(text):
                said = NUMBER_WORDS[m.group(1).lower()]
                if said >= 5 and said != len(agents):  # "two personas" is a subset; five or more claims the whole set
                    self.add("error", "named-list", p, f"says '{m.group(0)}' but there are {len(agents)} agents in .claude/agents/")
        claude = self.root / "CLAUDE.md"
        if claude.exists():
            m = re.search(r"All (%s) carry the `pilot-`" % "|".join(NUMBER_WORDS), claude.read_text(), re.I)
            if m and NUMBER_WORDS[m.group(1).lower()] != len(skill_names):
                self.add("error", "named-list", claude, f"says 'All {m.group(1)}' skills but there are {len(skill_names)}")
        helper = self.root / ".claude/skills/pilot-help/SKILL.md"
        if helper.exists():
            text = helper.read_text()
            start = text.find("in these categories")
            end = text.find("Then the optional modules", start)
            if start >= 0 < end:
                listed = set(re.findall(r"`(pilot-[a-z-]+)`", text[start:end]))
                if listed != skill_names:
                    self.add("error", "named-list", helper,
                             f"its categories name {sorted(listed - skill_names) or 'nothing extra'} not installed and miss "
                             f"{sorted(skill_names - listed) or 'nothing'} of .claude/skills/")
                for m in OF_THE_RE.finditer(text[end:end + 700]):
                    if NUMBER_WORDS[m.group(1).lower()] != len(listed):
                        self.add("error", "named-list", helper,
                                 f"says 'of the {m.group(1)}' but lists {len(listed)} commands")

    def check_section_refs(self, files):
        """`.pilot/pilot-x.md` (or a skill's SKILL.md) followed by a quoted heading: the quoted text must be in that file."""
        root = self.root
        for p in files:
            for m in DOC_SECTION_RE.finditer(p.read_text()):
                doc, skill, quoted = m.groups()
                target = root / "assets/docs" / doc if doc else root / ".claude/skills" / skill / "SKILL.md"
                if not target.exists():
                    continue  # a missing file is `doc-ref`'s business
                norm = lambda s: re.sub(r"[\s*_`]+", " ", s).strip().lower()
                if norm(quoted.rstrip(".,;:")) not in norm(target.read_text()):
                    self.add("error", "section-ref", p, f'cites "{quoted}" in {doc or skill + "/SKILL.md"}, which does not contain it')

    def check_argument_hints(self, skills):
        """A flag in a skill's `argument-hint` exists in the skill's body or in a doc (the process, a link doc)."""
        docs = "".join(p.read_text() for p in (self.root / "assets/docs").glob("pilot-*.md"))
        for p in skills:
            text = p.read_text()
            m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
            if not m:
                continue
            hint = re.search(r"^argument-hint:\s*(.*)$", m.group(1), re.M)
            for flag in sorted(set(re.findall(r"--[a-z][a-z-]+", hint.group(1) if hint else ""))):
                if flag not in m.group(2) and flag not in docs:
                    self.add("error", "argument-hint", p, f"argument-hint offers {flag}, which neither the skill nor a doc mentions")

    def check_templates(self):
        tdir = self.root / "assets/templates"
        for name in ("CLAUDE.md.tmpl", "README.md.tmpl"):
            p = tdir / name
            if not p.exists():
                self.add("error", "template", p if isinstance(p, pathlib.Path) else name, "missing")
                continue
            text = p.read_text()
            marks = MARKER_RE.findall(text)
            starts = [n for n, k in marks if k == "START"]
            ends = [n for n, k in marks if k == "END"]
            if sorted(starts) != sorted(ends):
                self.add("error", "marker", p, f"unbalanced PILOT markers: START {sorted(starts)} / END {sorted(ends)}")
            for n in starts:
                kind = "claude" if name.startswith("CLAUDE") else "readme"
                if not (tdir / f"pilot-{n.lower()}-{kind}.md.tmpl").exists():
                    self.add("error", "marker", p, f"marker {n} has no canonical snippet pilot-{n.lower()}-{kind}.md.tmpl")
            outside = MARKER_RE.sub("\x00", re.sub(r"<!-- PILOT:[A-Z_]+:START -->.*?<!-- PILOT:[A-Z_]+:END -->", "\x00", text, flags=re.S))
            for i, ln in enumerate(outside.splitlines(), 1):
                if re.search(r"/pilot-[a-z]+|\.pilot/", ln):
                    self.add("error", "marker", p, f"bare PILOT reference outside a PILOT:<name> block: {ln.strip()[:70]}")

    def check_sizes(self, skills, agents, docs):
        for kind, group in (("skill", skills), ("agent", agents), ("doc", docs)):
            for p in group:
                n = len(p.read_bytes())
                if n > SIZE_WARN[kind]:
                    self.add("warning", "size", p, f"{n} bytes > {SIZE_WARN[kind]} — read on every run; keep it essential-only")

    def check_command_lists(self):
        """Every command of the parser is in the docstring of `pilot.py` and in CLAUDE.md's list of its commands."""
        mod = load_pilot(self.root)
        known = sorted(next(a for a in mod.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices)
        doc = mod.__doc__ or ""
        text = (self.root / "CLAUDE.md").read_text() if (self.root / "CLAUDE.md").exists() else ""
        for cmd in known:
            if not re.search(rf"^\s+pilot\.py\s+{re.escape(cmd)}\b", doc, re.M):
                self.add("error", "command-list", "scripts/pilot.py", f"the docstring does not list the command `{cmd}`")
            if f"`{cmd}`" not in text:
                self.add("error", "command-list", "CLAUDE.md", f"§2 does not list the command `{cmd}` of pilot.py")

    def check_claude_md(self, skills):
        text = (self.root / "CLAUDE.md").read_text() if (self.root / "CLAUDE.md").exists() else ""
        for p in skills:
            if f"`{p.parent.name}`" not in text:
                self.add("warning", "claude-md", "CLAUDE.md", f"skill {p.parent.name} is not mentioned in §2")

    def run(self):
        skills, agents, docs = self.files()
        llm_read = skills + agents + docs
        self.check_frontmatter(skills, agents)
        self.check_doc_refs(skills, agents, docs)
        self.check_agents(agents, docs)
        self.check_workflows(skills, agents, docs)
        self.check_workflow_graph()
        self.check_runner_asks_the_human(skills)
        self.check_labels(llm_read)
        self.check_commands(llm_read)
        self.check_command_keys()
        self.check_command_lists()
        self.check_run_calls(llm_read)
        mentions = llm_read + [p for p in (self.root / "CLAUDE.md", self.root / "README.md") if p.exists()]
        self.check_named_lists(skills, agents, mentions)
        self.check_section_refs(llm_read)
        self.check_argument_hints(skills)
        self.check_templates()
        self.check_engine_is_mode_independent()
        self.check_needs_human_is_a_signal()
        self.check_needs_human_is_not_a_gate_in_docs(mentions + sorted((self.root / "assets/templates").glob("*")))
        self.check_sizes(skills, agents, docs)
        self.check_claude_md(skills)
        return self.findings


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    findings = Linter(pathlib.Path(args.root).resolve()).run()
    errors = [f for f in findings if f[0] == "error"]
    if args.json:
        print(json.dumps([dict(zip(("level", "rule", "file", "message"), f)) for f in findings], indent=1))
    else:
        for lvl, rule, path, msg in findings:
            print(f"{lvl.upper():7} [{rule}] {path}: {msg}")
        print(f"{len(errors)} error(s), {len(findings) - len(errors)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
