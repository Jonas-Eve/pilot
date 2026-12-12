#!/usr/bin/env python3
"""Offline tests for scripts/pilot.py. Run: python3 -m unittest scripts/test_pilot.py"""
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import pilot  # noqa: E402
import pilot_checks  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
_CWD, _TMP, _ENV = None, None, {}


def setUpModule():
    """Run from an empty directory: the engine reads `.pilot/state.json` from the working directory, so a repo that has
    adopted PILOT (this one does) must not change what the tests see."""
    global _CWD, _TMP, _ENV
    _CWD, _TMP = os.getcwd(), tempfile.TemporaryDirectory()
    os.chdir(_TMP.name)
    _ENV = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(("CLAUDE_CODE_", "GITHUB_"))}  # a test names its own session


def tearDownModule():
    os.environ.update(_ENV)
    os.chdir(_CWD)
    _TMP.cleanup()


CAP = """---
id: filter
title: Filter
description: d
kind: capability
personas: [P1]
---
## Purpose
Filter journeys.

## Requirements

### Requirement: R1 Step-free filter
The system SHALL filter the accessible journeys.

#### Scenario: R1.1 Ticked
- **WHEN** I tick the filter
- **THEN** only 3 journeys remain
- **BY** test
"""
PERSONAS = """---
id: personas
title: Personas
description: d
---
## Personas

### Persona: P1 Someone
- **ROLE** someone
- **CONSTRAINTS** none
- **FRICTIONS** none
"""
DELTA = """## ADDED Requirements

### Requirement: R2 Sort
The system SHALL sort the journeys.

#### Scenario: R2.1 Sorted
- **WHEN** I sort
- **THEN** the shortest comes first
- **BY** test
"""
CHANGE = "---\nid: CHG-001\nstatus: {status}\ntargets: [filter]\n---\n## Intent\nSort journeys.\n"
PLAN_HEAD = """---
id: CHG-001
kind: functional
title: "Sort"
description: "d"
---
## Technical Decisions
### D1 Sort on the API
- why: less data
## Tickets
"""
PLAN_TICKET = """### {id} Ticket {id}
- layer: web
- kind: code
- covers: filter#R2
- decisions: D1
- depends_on: {deps}
- allowed_paths: {files}
- check: true
- do:
  - add the sort
- exit:
  - 3 journeys
"""


FEAT = """---
id: FEAT-001
title: "Filter"
description: "d"
status: {status}
userflow: UF-001
---

## Goal
- G1 | text: Filter the accessible journeys

## Criteria
- AC1 | when: I tick the filter | then: only 3 journeys remain | by: test
"""
UF = """---
id: UF-001
title: "Search"
description: "d"
status: {status}
personas: [PERSONA-001]
---

## Frame
- entry | text: the search page
- success | text: a journey is chosen

## Steps
- P1 | step: tick the filter | result: 3 journeys remain
"""
RFC = """---
id: RFC-001
title: "Filter"
description: "d"
status: {status}
targets: [FEAT-001]
---

## Decision
- D1 | text: filter on the API | why: less data

## Components
- C1 | text: web/filter
"""
TICKET = """---
id: {id}
title: "{id}"
description: "d"
status: {status}
rfc: RFC-001
depends_on: [{deps}]
allowed_files: [{files}]
shared_locks: []
---

## Action
- T1 | text: add the filter

## Covers
- V1 | ref: RFC-001#C1
- V2 | ref: FEAT-001#AC1

## Exit
- X1 | text: 3 journeys
"""


def write(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def sh(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


CARD_CHOICE = "QUESTION [choice]: web or api?\n- web | effect: one page, fast | cost: no mobile\n- api | effect: any client | cost: a week more\nRECOMMENDATION: web | why: the criterion names a page"
CARD_OPEN = "QUESTION [open]: the criterion names no limit. I understood a daily one; what is missing is the unit."


class Project:
    """A temporary project: git repository, bare origin, a wiki, and one change CHG-001 with a plan of tickets, the working directory for the test."""

    def __init__(self, test, remote=True, feat="approved", tickets=(("TCK-01", "", "web/**"), ("TCK-02", "TCK-01", "api/**")), plan=True):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "work")
        self.origin = os.path.join(self.tmp.name, "origin.git")
        os.makedirs(self.root)
        write(os.path.join(self.root, "wiki/VISION.md"), "---\nid: VISION\ntitle: V\ndescription: d\n---\n## Problem\np\n## Value\nv\n## Non-goals\nn\n")
        write(os.path.join(self.root, "wiki/filter.md"), CAP)
        write(os.path.join(self.root, "wiki/personas.md"), PERSONAS)
        write(os.path.join(self.root, "architecture/OVERVIEW.md"), "---\nid: OVERVIEW\ntitle: Overview\ndescription: the apps\n---\n## Apps\n### App: web\n- purpose: the page\n- stack: JS\n- path: web\n")
        write(os.path.join(self.root, "changes/CHG-001/change.md"), CHANGE.format(status=feat))
        write(os.path.join(self.root, "changes/CHG-001/specs/filter.md"), DELTA)
        if plan:
            write(os.path.join(self.root, "changes/CHG-001/plan.md"), PLAN_HEAD + "".join(PLAN_TICKET.format(id=i, deps=d, files=f) for i, d, f in tickets))
        write(os.path.join(self.root, ".gitignore"), ".pilot/runs/\n__pycache__/\n")
        write(os.path.join(self.root, ".pilot/state.json"), json.dumps({"modules": {"wiki": True, "architecture": True}}))
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"), ("config", "user.name", "t"), ("add", "-A"), ("commit", "-qm", "init")):
            sh(*args, cwd=self.root)
        if remote:
            sh("init", "-q", "--bare", "-b", "main", self.origin)
            sh("remote", "add", "origin", self.origin, cwd=self.root)
            sh("push", "-q", "-u", "origin", "main", cwd=self.root)
        self.previous = os.getcwd()
        os.chdir(self.root)
        test.addCleanup(os.chdir, self.previous)

    def merge_ticket(self, ticket="TCK-01", change="CHG-001"):
        """The ticket's branch merged into the change's branch, as origin has it."""
        for ref in (f"refs/remotes/origin/change/{change}", f"refs/remotes/origin/ticket/{change}/{ticket}"):
            sh("update-ref", ref, "HEAD", cwd=self.root)

    def clone(self, test):
        """A second container: a fresh clone of the origin (the ignored `.pilot/` state is not there)."""
        other = tempfile.TemporaryDirectory()
        test.addCleanup(other.cleanup)
        path = os.path.join(other.name, "clone")
        sh("clone", "-q", self.origin, path)
        sh("config", "user.email", "t@t", cwd=path)
        sh("config", "user.name", "t", cwd=path)
        return path

    def refs(self):
        return {l.split("\t")[1].replace("refs/heads/", "") for l in sh("ls-remote", "--heads", self.origin).stdout.splitlines()}


class LegacyProject:  # the v13 files (wiki entries, RFCs, tickets) the v13 wiki/architecture machinery still reads, until it is replaced
    """A v13 temporary project: git repository, bare origin, a wiki and an architecture, the working directory for the test."""

    def __init__(self, test, remote=True, feat="specified", tickets=(("TICKET-001", "ready", "", "web/**"), ("TICKET-002", "ready", "TICKET-001", "api/**"))):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "work")
        self.origin = os.path.join(self.tmp.name, "origin.git")
        os.makedirs(self.root)
        write(os.path.join(self.root, "wiki/VISION.md"), "---\nid: VISION\ntitle: \"V\"\ndescription: \"d\"\n---\n\n## Intent\n- problem | text: a problem\n- value | text: a value\n- non-goal | text: not this\n")
        write(os.path.join(self.root, "wiki/feat/FEAT-001-filter.md"), FEAT.format(status=feat))
        write(os.path.join(self.root, "wiki/uf/UF-001-search.md"), UF.format(status=feat))
        write(os.path.join(self.root, "wiki/persona/PERSONA-001-p.md"), "---\nid: PERSONA-001\ntitle: \"P\"\ndescription: \"d\"\nstatus: active\n---\n\n## Profile\n- role | text: someone\n")
        write(os.path.join(self.root, "architecture/rfc/RFC-001-filter.md"), RFC.format(status=feat))
        for ident, status, deps, files in tickets:
            write(os.path.join(self.root, f"architecture/tickets/{ident}-x.md"), TICKET.format(id=ident, status=status, deps=deps, files=files))
        write(os.path.join(self.root, ".gitignore"), ".pilot/runs/\n__pycache__/\n")
        write(os.path.join(self.root, ".pilot/state.json"), json.dumps({"modules": {"wiki": True, "architecture": True}}))
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"), ("config", "user.name", "t"), ("add", "-A"), ("commit", "-qm", "init")):
            sh(*args, cwd=self.root)
        if remote:
            sh("init", "-q", "--bare", "-b", "main", self.origin)
            sh("remote", "add", "origin", self.origin, cwd=self.root)
            sh("push", "-q", "-u", "origin", "main", cwd=self.root)
        self.previous = os.getcwd()
        os.chdir(self.root)
        test.addCleanup(os.chdir, self.previous)

    def clone(self, test):
        """A second container: a fresh clone of the origin (the ignored `.pilot/` state is not there)."""
        other = tempfile.TemporaryDirectory()
        test.addCleanup(other.cleanup)
        path = os.path.join(other.name, "clone")
        sh("clone", "-q", self.origin, path)
        sh("config", "user.email", "t@t", cwd=path)
        sh("config", "user.name", "t", cwd=path)
        return path

    def refs(self):
        return {l.split("\t")[1].replace("refs/heads/", "") for l in sh("ls-remote", "--heads", self.origin).stdout.splitlines()}


class FakeGh:
    """The pull-request calls of the engine, in memory."""

    def __init__(self, files=(), checks=None, merged=True):
        self.repo, self.files, self.merged_calls = "o/r", list(files), []
        self.runs = [{"name": "ci", "status": "completed", "conclusion": "success"}] if checks is None else checks
        self.merged = merged
        self.opened = []

    def me(self):
        return "bot"

    def open_pulls(self):
        return [{"number": 7, "head": {"ref": "work", "sha": "s"}, "html_url": "u"}]

    def create_pull(self, title, body, head, base):
        self.opened.append((title, head, base))
        return {"number": 8, "html_url": "u8", "head": {"sha": "s8"}}

    def get_pull(self, number):
        return {"number": number, "head": {"sha": "s"}, "created_at": "2020-01-01T00:00:00Z", "updated_at": "2020-01-01T00:00:00Z"}

    def check_runs(self, sha):
        return self.runs

    def pull_files(self, number):
        return self.files

    def merge_pull(self, number, method):
        self.merged_calls.append((number, method))
        return {"merged": self.merged, "sha": "abc"}

    def repo_info(self):
        return {"permissions": {"push": True}}


def cli(*argv):
    """`pilot.main` with its JSON answer parsed: (exit code, object)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = pilot.main(list(argv))
    return code, json.loads(out.getvalue())


class DashboardTemplateTests(unittest.TestCase):
    """The dashboard page keeps a copy of what the workflow data says (contracts, workflows, personas): it must equal it."""
    TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "assets" / "templates" / "pilot-dashboard.html.tmpl"

    def js(self, name):
        text = self.TEMPLATE.read_text(encoding="utf-8")
        match = re.search(r"var " + name + r"=(\{.*?\});\n", text, re.S)
        self.assertTrue(match, name)
        return json.loads(match.group(1))

    def test_contracts_equal_the_workflow_data(self):
        wfs = pilot.load_workflows()
        want = {}
        for wid in wfs:
            c = pilot.workflow_contract(wfs, wid)
            want[wid] = {"c": sorted(c["consumes"]), "k": c.get("claims"), "p": sorted(c["produces"])}
        got = {w: {"c": sorted(v["c"]), "k": v["k"], "p": sorted(v["p"])} for w, v in self.js("CONTRACTS").items()}
        self.assertEqual(got, want)

    def test_workflow_table_and_diagrams_match_the_workflows(self):
        text = self.TEMPLATE.read_text(encoding="utf-8")
        wfs = pilot.load_workflows()
        listed = re.findall(r"^  \['([a-z-]+)','/pilot-\1',", text, re.M)
        self.assertEqual(sorted(listed), sorted(wfs))
        docs = set(re.findall(r"^  '?([a-z-]+)'?:'https://claude\.ai/artifact/", text, re.M))
        patterns = {w["built_on"] for w in wfs.values() if w.get("built_on")}
        self.assertEqual(docs, set(wfs) | {"overview"} | patterns)

    def test_roles_equal_the_workflow_steps(self):
        steps = pilot.workflow_steps(pilot.load_workflows())
        want = {}
        for wid, rows in steps.items():
            for row in rows:
                role = {"agent": "lead", "validator": "validator"}.get(row["kind"])
                for agent in row["agents"]:
                    if role and role not in want.setdefault(agent, {}).setdefault(wid, []):
                        want[agent][wid].append(role)
        want = {a: {w: sorted(v) for w, v in sorted(d.items())} for a, d in sorted(want.items())}
        self.assertEqual(self.js("ROLES_IN"), want)

    def test_no_leftover_of_the_removed_model(self):
        text = self.TEMPLATE.read_text(encoding="utf-8")
        for stale in ("flowRuns", "functional-frame", "pilot-express", "pilot-report", "pilot-user-flow", "pilot-persona", "issues/", "level:", "priority:"):
            self.assertNotIn(stale, text)


class VersionBumpTests(unittest.TestCase):
    """A change to what projects copy must raise VERSION (CLAUDE.md §4). Compares with origin/main;
    skipped where that ref or git is not available."""

    SHIPPED = (".claude/skills/", ".claude/agents/", "assets/", "scripts/pilot.py", "scripts/pilot_checks.py")

    def git(self, *args):
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
        if out.returncode != 0:
            self.skipTest("git or origin/main is not available here")
        return out.stdout

    @staticmethod
    def parse(text):
        core, _, pre = text.strip().partition("-")  # a pre-release (`13.0.0-beta.2`) is below its release and above the previous beta
        beta = [int(x) for x in re.findall(r"\d+", pre)]
        return (*(int(part) for part in core.split(".")), 0 if pre else 1, *beta)

    def test_shipped_changes_come_with_a_higher_version(self):
        base = self.git("merge-base", "HEAD", "origin/main").strip()
        changed = set(self.git("diff", "--name-only", base).split()) | set(self.git("ls-files", "--others", "--exclude-standard").split())
        shipped = sorted(f for f in changed if f.startswith(self.SHIPPED))
        if not shipped:
            return
        before = self.parse(self.git("show", f"{base}:VERSION"))
        after = self.parse((ROOT / "VERSION").read_text())
        self.assertGreater(after, before, "shipped files changed (e.g. %s) but VERSION did not go up: bump it (CLAUDE.md §4)" % ", ".join(shipped[:3]))

    def test_version_file_is_a_semantic_version(self):
        self.assertRegex((ROOT / "VERSION").read_text(), r"^\d+\.\d+\.\d+(-beta\.\d+)?\n$")


class WorkflowDataTests(unittest.TestCase):
    def test_the_seven_workflows_check_and_their_contracts_compose(self):
        wfs = pilot.load_workflows()
        self.assertEqual(sorted(wfs), ["accept", "build", "design-system", "need", "proto", "technical-frame", "ticket", "wiki-init"])
        self.assertEqual(pilot.workflow_problems(wfs), [])
        self.assertEqual(pilot.composition_problems(wfs), [])

    def test_a_contract_names_only_known_statuses(self):
        for wid in pilot.load_workflows():
            c = pilot.workflow_contract(pilot.load_workflows(), wid)
            for status in c["consumes"] + c["produces"] + ([c["claims"]] if c["claims"] else []):
                self.assertIn(status, pilot.STATUSES, wid)

    def test_each_workflow_that_works_a_target_consumes_a_status(self):
        wfs = pilot.load_workflows()
        self.assertEqual({w for w in wfs if pilot.wf_cfg(wfs, w)["consumes"]}, {"ticket", "build", "accept"})

    def test_a_step_is_served_one_at_a_time(self):
        code, out = cli("workflow", "show", "ticket", "--step", "claim")
        self.assertEqual((code, out["step"]["check"]), (0, "ticket.claim"))
        code, out = cli("workflow", "show", "nope")
        self.assertEqual((code, out["reason"]), (1, "unknown-workflow"))
        self.assertEqual(cli("workflow", "check")[1]["problems"], [])

    def test_the_cli_has_no_issue_or_label_command(self):
        parser = pilot.build_parser()
        choices = next(a for a in parser._actions if a.dest == "cmd").choices
        for gone in ("claim", "set", "reconcile", "derive", "labels", "event"):
            self.assertNotIn(gone, choices)


class BuildSourceScanTests(unittest.TestCase):
    """The code side of the build's judge: what the source diff adds that no spec text states."""

    def test_test_files_and_fixtures_are_not_source(self):
        for path in ("apps/x/tests-realdb/fixtures/modeCoreActive.ts", "src/a.test.ts", "tests/test_a.py", "pkg/a_test.go", "src/__tests__/a.ts"):
            self.assertTrue(pilot_checks.TEST_PATH.search(path), path)
        self.assertFalse(pilot_checks.TEST_PATH.search("src/modes/UpdateMode.ts"))

    def test_a_number_or_a_message_no_spec_text_states_is_unexplained_and_a_stated_one_is_not(self):
        lines = {"a.ts": ["const t = 60_000;", "retries = 3", "const a = [0];", 'throw new Error("Mode refused here");', "// 99 in a comment", "import x from './a-b-c'"]}
        found = pilot_checks.unexplained_literals(lines, "the limit is 3 retries")
        self.assertEqual(sorted(v for _p, _l, v in found), ["60_000", "Mode refused here"])
        ordinary = {"a.tsx": ['"use client"', "res.status(404)", "Math.round(x * 100)", 'className="flex items-center gap-2"', 'fmt = "%Y-%m-%d %H:%M"', "const x = 5 // 10 items"]}
        self.assertEqual([v for _p, _l, v in pilot_checks.unexplained_literals(ordinary, "nothing")], ["5"])  # a status, a usual 100, a class, a directive and a comment are not inventions
        self.assertEqual(pilot_checks.unexplained_literals(lines, "wait 60 000 ms; the message mode refused here; 3 retries"), [])

    def test_the_digits_of_an_id_or_a_date_state_no_number_and_structure_is_not_a_constant(self):
        spec = "---\nid: T\ndate: 2026-12-10\n---\nTICKET-004 covers FEAT-001#AC3 and lists items, page of 25"
        self.assertEqual(sorted(pilot_checks.spec_numbers(spec)), ["25"])
        lines = {"a.py": ["RETRIES = 3", "z = a[5]", "tail = items[2:9]", "pattern = re.compile(r'\\d{3,4}')", "limit = 25", "x = [5, 6]"]}
        self.assertEqual(sorted(v for _p, _l, v in pilot_checks.unexplained_literals(lines, spec)), ["3", "5", "6"])  # the list literal's 5 and 6 are values; the index, the slice and the quantifier are not
        msg = {"a.py": ['raise ValueError(f"Bad {name} value for the limit")']}
        self.assertEqual(pilot_checks.unexplained_literals(msg, "bad value for the limit"), [])
        self.assertEqual(len(pilot_checks.unexplained_literals(msg, "something else")), 1)

    def test_a_declared_assumption_names_what_the_spec_does_not(self):
        self.assertEqual(pilot_checks.unexplained_literals({"a.py": ["TIMEOUT = 45"]}, "nothing")[0][2], "45")
        self.assertEqual(pilot_checks.unexplained_literals({"a.py": ["TIMEOUT = 45"]}, "nothing\ndeclared: the timeout is 45 seconds"), [])

    def test_an_entry_point_is_explained_by_its_name_or_the_words_of_it(self):
        lines = {"a.ts": ["export async function parseLimit(x) {", 'router.get("/modes/active", h)'], "b.py": ["def main():", "def _private():", "    def nested():"]}
        found = pilot_checks.unexplained_entry_points(lines, "a bounded limit parse")
        self.assertEqual(found, [("a.ts", "/modes/active"), ("b.py", "main")])
        self.assertEqual(pilot_checks.unexplained_entry_points(lines, "limit parse; the route /modes/active; main"), [])

    def test_docstrings_and_comments_carry_no_code(self):
        lines = ['"""A docstring with 77 and words', "still inside 88", '"""', "x = 5  # c", "# 99"]
        self.assertEqual(list(pilot_checks.code_lines(lines)), ["x = 5  # c"])


class JudgeTests(unittest.TestCase):
    def passes(self, answers):
        return [[{"q": i, "answer": a, "quote": "x"} for i, a in enumerate(row)] for row in answers]

    def test_two_agreeing_passes_with_quotes_pass(self):
        n = len(next(s for s in pilot.load_workflows()["need"]["steps"] if s.get("judge") == "need.judge")["questions"])
        out = pilot.judge_check(pilot.load_workflows(), "need.judge", self.passes([["no"] * n] * 2))
        self.assertTrue(out["passed"], out)

    def test_a_failing_answer_is_listed_by_its_polarity(self):
        n = len(next(s for s in pilot.load_workflows()["need"]["steps"] if s.get("judge") == "need.judge")["questions"])
        out = pilot.judge_check(pilot.load_workflows(), "need.judge", self.passes([["yes"] * n] * 2))
        self.assertTrue(out["ok"])
        self.assertEqual([f["q"] for f in out["failing"]], list(range(n)))
        self.assertFalse(out["passed"])

    def test_disagreement_a_missing_quote_and_a_bad_answer_are_problems(self):
        rows = self.passes([["no", "no", "no"], ["yes", "no", "no"]])
        rows[1][1]["quote"] = ""
        rows[0][1]["answer"] = "maybe"
        codes = {p["code"] for p in pilot.judge_check(pilot.load_workflows(), "need.judge", rows)["problems"]}
        self.assertTrue({"passes-disagree", "no-quote", "answer-not-yes-or-no"} <= codes)

    def test_a_quote_found_in_no_given_document_is_a_problem(self):
        rows = self.passes([["no"] * 3] * 2)
        rows[0][0]["quote"] = "a  quoted\npassage"
        wfs = pilot.load_workflows()
        self.assertTrue(pilot.judge_check(wfs, "need.judge", rows)["passed"])  # no documents given: not checked
        self.assertEqual({p["code"] for p in pilot.judge_check(wfs, "need.judge", rows, "other text")["problems"]}, {"quote-not-found"})
        self.assertTrue(pilot.judge_check(wfs, "need.judge", [[dict(a, quote="x") for a in r] for r in rows], "a x b")["passed"])
        rows[0][0]["quote"] = "x"
        self.assertTrue(pilot.judge_check(wfs, "need.judge", rows, "a x b")["passed"])

    def test_one_pass_or_an_unknown_judge_is_refused(self):
        with self.assertRaises(pilot.Refused):
            pilot.judge_check(pilot.load_workflows(), "need.judge", self.passes([["no", "no", "no"]]))
        with self.assertRaises(pilot.Refused):
            pilot.judge_check(pilot.load_workflows(), "nope", [[], []])

    def test_every_judge_question_fails_on_yes_and_quotes_what_its_step_is_given(self):
        for wid, wf in pilot.load_workflows().items():
            for step in wf["steps"]:
                if step.get("judge"):
                    self.assertTrue(step["in"], (wid, step["id"]))
                    self.assertTrue(all(q["fail_on"] == "yes" for q in step["questions"]), (wid, step["id"]))


class FlatBundleTests(unittest.TestCase):
    def setUp(self):
        self.p = LegacyProject(self)

    def test_the_index_lists_every_entry_with_its_status_and_links(self):
        rows = {r["id"]: r for r in pilot.Wiki().index()["entries"]}
        self.assertEqual(sorted(rows), ["FEAT-001", "PERSONA-001", "UF-001", "VISION"])
        self.assertEqual((rows["FEAT-001"]["status"], rows["FEAT-001"]["userflow"]), ("specified", ["UF-001"]))
        self.assertEqual([r["id"] for r in pilot.Wiki().index("feat")["entries"]], ["FEAT-001"])
        tickets = pilot.Architecture().index("ticket")["entries"]
        self.assertEqual([(t["id"], t["status"]) for t in tickets], [("TICKET-001", "ready"), ("TICKET-002", "ready")])

    def test_the_snapshot_carries_the_sections_of_each_entry_and_the_files_of_a_ticket(self):
        feat = {r["id"]: r for r in pilot.Wiki().snapshot()["entries"]}["FEAT-001"]
        self.assertIn("Criteria", feat["sections"])
        self.assertEqual(feat["sections"]["Criteria"][0][0][:2], "AC")
        long = pilot.Flat._sections({"doc": {"sections": {"S": [{"id": "X1", "fields": {"text": "y" * 900}}] * 60}}})
        self.assertEqual((len(long["S"]), len(long["S"][0][1]["text"])), (40, 400))  # cut short: the document stays small
        tk = {r["id"]: r for r in pilot.Architecture().snapshot()["entries"]}["TICKET-001"]
        self.assertEqual(tk["allowed_files"], ["web/**"])

    def test_a_snapshot_over_the_document_limit_is_cut_into_parts_that_hold_every_entry(self):
        doc = {"kind": "wiki", "at": "t", "total": 300, "truncated": False, "entries": [{"id": f"FEAT-{n:03}", "text": "x" * 3000} for n in range(300)]}
        parts = pilot.snapshot_parts(doc)
        self.assertGreater(len(parts), 1)
        self.assertEqual([p["part"] for p in parts], list(range(1, len(parts) + 1)))
        self.assertTrue(all(p["parts"] == len(parts) and len(json.dumps(p).encode()) <= pilot.SNAPSHOT_MAX_BYTES for p in parts))
        self.assertEqual([r["id"] for p in parts for r in p["entries"]], [r["id"] for r in doc["entries"]])
        small = pilot.snapshot_parts({**doc, "entries": doc["entries"][:3]})
        self.assertEqual((len(small), small[0]["part"], small[0]["parts"]), (1, 1, 1))
        with tempfile.TemporaryDirectory() as out:
            answer = pilot.write_snapshot(doc, os.path.join(out, "w.json"))
            self.assertEqual([os.path.basename(f) for f in answer["files"]][:2], ["w.json", "w.2.json"])
            self.assertTrue(all(os.path.exists(f) for f in answer["files"]))
            self.assertEqual([d["id_suffix"] for d in answer["documents"]][:2], ["", "--2"])
            self.assertEqual([d["file"] for d in answer["documents"]], answer["files"])

    def test_a_snapshot_is_written_as_the_data_files_a_cockpit_page_loads(self):
        LegacyProject(self, remote=False)
        with tempfile.TemporaryDirectory() as out:
            answer = cli("--repo", "o/r", "wiki", "snapshot", "--data-dir", out)[1]
            self.assertEqual([f["as"] for f in answer["files"]], ["data/wiki-1.json"])
            with open(os.path.join(out, "data", "wiki-1.json"), encoding="utf-8") as handle:
                part = json.load(handle)
            self.assertEqual((part["kind"], part["part"], part["parts"], len(part["entries"])), ("wiki", 1, 1, answer["total"]))
            self.assertEqual([f["as"] for f in cli("--repo", "o/r", "arch", "snapshot", "--data-dir", out)[1]["files"]], ["data/architecture-1.json"])

    def test_the_data_files_hold_every_part_with_the_fields_the_page_checks(self):
        LegacyProject(self, remote=False)
        doc = pilot.Wiki().snapshot(unittest.mock.Mock(repo="o/r"))
        self.assertEqual(doc["repo"], "o/r")  # the page ignores a document without its repo
        with tempfile.TemporaryDirectory() as out, unittest.mock.patch.object(pilot, "SNAPSHOT_MAX_BYTES", 700):
            answer = pilot.write_snapshot_files(doc, out)
            self.assertGreater(answer["parts"], 1)
            parts = []
            for f in answer["files"]:
                with open(f["path"], encoding="utf-8") as handle:
                    parts.append(json.load(handle))
            self.assertEqual([f["as"] for f in answer["files"]], [f"data/wiki-{n}.json" for n in range(1, answer["parts"] + 1)])
            self.assertTrue(all((p["kind"], p["repo"], p["at"], p["parts"]) == ("wiki", "o/r", doc["at"], answer["parts"]) for p in parts))
            self.assertEqual(sum(len(p["entries"]) for p in parts), len(doc["entries"]))

    def test_a_sync_writes_every_entry_once_then_only_what_changed(self):
        LegacyProject(self, remote=False)
        with tempfile.TemporaryDirectory() as out:
            first = pilot.sync_plan("o/r", None, out)
            self.assertTrue(first["full"])
            self.assertEqual((first["changed"], first["deleted"]), (first["total"], 0))
            ops = [op for b in first["batches"] for op in read_json(b["file"])["ops"]]
            self.assertEqual(len(ops), first["total"])
            self.assertTrue(all(op["op"] == "set" and op["path"].split("/")[0] in ("wiki", "architecture") and "~" in op["path"] for op in ops))
            self.assertEqual(len({op["path"] for op in ops}), len(ops))  # a new id every time: no version to read before writing
            feat = next(op for op in ops if op["data"]["id"] == "FEAT-001")
            self.assertEqual((feat["data"]["kind"], feat["data"]["repo"], feat["data"]["entry"]["type"]), ("wiki-entry", "o/r", "FEAT"))
            meta = read_json(first["meta_file"])
            self.assertEqual(len(meta["entries"]), first["total"])
            nothing = pilot.sync_plan("o/r", meta, out)
            self.assertEqual((nothing["full"], nothing["changed"], nothing["deleted"], nothing["batches"]), (False, 0, 0, []))
            self.assertNotIn("meta_file", nothing)  # nothing moved: `meta/sync` stays as it is
            changed = dict(meta, entries={**meta["entries"], "wiki/FEAT-001": "stale.2020", "wiki/GONE-001": "x.2020"})  # an edited entry, a removed one
            delta = pilot.sync_plan("o/r", changed, out)
            self.assertEqual((delta["changed"], delta["deleted"]), (1, 1))
            sent = [op["data"] for b in delta["batches"] for op in read_json(b["file"])["ops"]]
            self.assertEqual(sorted((d["id"], bool(d.get("deleted"))) for d in sent), [("FEAT-001", False), ("GONE-001", True)])
            self.assertTrue(all(d["at"] == delta["at"] for d in sent))

    def test_a_sync_prunes_the_documents_an_entry_replaces_and_a_seed_prunes_them_all(self):
        LegacyProject(self, remote=False)
        with tempfile.TemporaryDirectory() as out:
            meta = read_json(pilot.sync_plan("o/r", None, out)["meta_file"])
            self.assertTrue(all(v.split(".")[1] for v in meta["entries"].values()))  # every entry has the document it lives in
            edited = dict(meta, entries={**meta["entries"], "wiki/FEAT-001": "stale.20200101000000abcd", "wiki/GONE-001": "x.20200101000000beef"})
            delta = pilot.sync_plan("o/r", edited, out)
            pruned = [op for b in delta["prune"] for op in read_json(b["file"])["ops"]]
            self.assertEqual(sorted(op["path"] for op in pruned), ["wiki/o__r~FEAT-001~20200101000000abcd", "wiki/o__r~GONE-001~20200101000000beef"])
            self.assertTrue(all(op["op"] == "delete" and op["ifVersion"] == 1 for op in pruned))
            self.assertEqual(pilot.sync_plan("o/r", meta, out)["prune"], [])  # nothing changed, nothing superseded
            seeded = pilot.sync_plan("o/r", meta, out, seed=True)
            self.assertEqual(sum(b["ops"] for b in seeded["prune"]), len(meta["entries"]))  # the files are the base: every earlier document is obsolete
            self.assertTrue(all(v.endswith(".") for v in read_json(seeded["meta_file"])["entries"].values()))

    def test_a_sync_refuses_a_bad_have_file_and_a_meta_document_over_the_limit(self):
        LegacyProject(self, remote=False)
        with tempfile.TemporaryDirectory() as out:
            bad = os.path.join(out, "have.json")
            with open(bad, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            code, answer = cli("--repo", "o/r", "sync", "--out-dir", out, "--have", bad)
            self.assertEqual((code, answer["reason"]), (1, "bad-have"))
            self.assertEqual(cli("--repo", "o/r", "sync", "--out-dir", out, "--have", os.path.join(out, "absent.json"))[1]["reason"], "bad-have")
            with unittest.mock.patch.object(pilot, "SNAPSHOT_MAX_BYTES", 50), self.assertRaises(pilot.Refused) as refused:
                pilot.sync_plan("o/r", None, out)
            self.assertEqual(refused.exception.payload["reason"], "sync-too-large")

    def test_a_sync_cuts_its_writes_into_batches_a_database_call_holds(self):
        LegacyProject(self, remote=False)
        with tempfile.TemporaryDirectory() as out, unittest.mock.patch.object(pilot, "SYNC_BATCH_OPS", 3):
            answer = pilot.sync_plan("o/r", None, out)
            self.assertGreater(len(answer["batches"]), 1)
            self.assertTrue(all(b["ops"] <= 3 for b in answer["batches"]))
            self.assertEqual(sum(b["ops"] for b in answer["batches"]), answer["total"])
        with tempfile.TemporaryDirectory() as out, unittest.mock.patch.object(pilot, "SYNC_BATCH_BYTES", 1):
            answer = pilot.sync_plan("o/r", None, out)
            self.assertTrue(all(b["ops"] == 1 for b in answer["batches"]))  # an entry never splits

    def test_a_seed_writes_the_data_files_and_the_hashes_instead_of_documents(self):
        LegacyProject(self, remote=False)
        with tempfile.TemporaryDirectory() as out:
            answer = pilot.sync_plan("o/r", None, out, seed=True)
            self.assertEqual(sorted(f["as"] for f in answer["files"]), ["data/architecture-1.json", "data/wiki-1.json"])
            self.assertEqual((answer["batches"], len(read_json(answer["meta_file"])["entries"])), ([], answer["total"]))
            with open(os.path.join(out, "data", "wiki-1.json"), encoding="utf-8") as handle:
                part = json.load(handle)
            self.assertEqual((part["at"], part["repo"]), (answer["at"], "o/r"))  # newer than the later documents; the page ignores a file without its repository

    def test_a_sync_needs_a_repository_and_skips_a_module_that_is_off(self):
        LegacyProject(self, remote=False)
        code, out = cli("sync", "--out-dir", "x")
        self.assertEqual((code, out["reason"]), (1, "no-repo"))
        with tempfile.TemporaryDirectory() as dirs:
            only = pilot.sync_plan("o/r", None, dirs, bundles=(("wiki", pilot.Wiki(os.path.join(dirs, "absent"))),))
            self.assertEqual(only["total"], 0)

    def test_the_out_and_data_dir_flags_are_exclusive(self):
        LegacyProject(self, remote=False)
        code, out = cli("--repo", "o/r", "wiki", "snapshot", "--out", "a.json", "--data-dir", "d")
        self.assertEqual((code, out["reason"]), (1, "out-and-data-dir"))
        code, out = cli("wiki", "snapshot", "--data-dir", "d")  # no remote, no --repo: the page would ignore the files
        self.assertEqual((code, out["reason"]), (1, "no-repo"))
        with unittest.mock.patch.object(pilot, "repo_or_none", return_value="o/r"):  # the repository comes from the remote
            self.assertEqual([cli(c, "snapshot")[1]["repo"] for c in ("wiki", "arch")], ["o/r", "o/r"])

    def test_show_derives_the_reverse_links(self):
        self.assertEqual(pilot.Wiki().show("UF-001")["features"], ["FEAT-001"])
        self.assertEqual(pilot.Architecture().show("RFC-001")["tickets"], ["TICKET-001", "TICKET-002"])
        with self.assertRaises(pilot.Refused):
            pilot.Wiki().show("FEAT-999")

    def test_next_id_never_reuses_a_number_git_ever_had(self):
        self.assertEqual(pilot.Wiki().next_id("feat")["next"], "FEAT-002")
        self.assertEqual(pilot.Architecture().next_id("adr")["next"], "ADR-001")
        sh("rm", "-q", "-r", "wiki/feat", cwd=self.p.root)
        write("wiki/feat/FEAT-005-z.md", FEAT.format(status="specified").replace("FEAT-001", "FEAT-005"))
        sh("add", "-A", cwd=self.p.root)
        sh("commit", "-qm", "five", cwd=self.p.root)
        os.remove("wiki/feat/FEAT-005-z.md")
        self.assertEqual(pilot.Wiki().next_id("feat")["next"], "FEAT-006")  # the number of a deleted file is not given again

    def test_set_is_the_writer_of_a_status_and_checks_it_against_the_format(self):
        out = pilot.Wiki().set("FEAT-001", status="in_build")
        self.assertEqual(out["status"], "in_build")
        self.assertIn("status: in_build", pathlib.Path("wiki/feat/FEAT-001-filter.md").read_text())
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Wiki().set("FEAT-001", status="done")
        self.assertEqual(caught.exception.payload["reason"], "bad-status")
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Wiki().set("VISION", status="specified")
        self.assertEqual(caught.exception.payload["reason"], "no-status")
        self.assertEqual(pilot.Architecture().set("TICKET-001", status="merged")["status"], "merged")

    def test_lint_finds_a_dangling_link_and_a_wrong_file_name(self):
        self.assertTrue(pilot.Wiki().lint()["ok"], pilot.Wiki().lint())
        write("wiki/feat/FEAT-002-b.md", FEAT.format(status="specified").replace("FEAT-001", "FEAT-002").replace("UF-001", "UF-404"))
        write("wiki/feat/FEAT-003-c.md", FEAT.format(status="specified").replace("FEAT-001", "FEAT-009"))
        codes = {p["code"] for p in pilot.Wiki().lint()["problems"]}
        self.assertTrue({"userflow-not-found", "id-not-in-file-name"} <= codes, codes)

    def test_search_ranks_the_title_and_the_text(self):
        self.assertEqual(pilot.Wiki().search("filter journeys")["results"][0]["id"], "FEAT-001")
        self.assertEqual(pilot.Wiki().search("zzzzzz")["results"], [])

    def test_a_missing_bundle_is_refused_with_the_command_to_run(self):
        shutil.rmtree("wiki")
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Wiki().index()
        self.assertEqual(caught.exception.payload["reason"], "wiki-absent")

    def test_a_correction_ticket_copies_the_rfc_and_files_of_its_ticket(self):
        out = pilot.Architecture().ticket_bug("TICKET-001", "FEAT-001#AC1", "the filter ignores the access flag")
        self.assertEqual((out["id"], out["rfc"]), ("BUG-001", "RFC-001"))
        bug = pilot.Architecture().show("BUG-001")
        self.assertEqual((bug["status"], bug["type"]), ("ready", "TICKET"))
        self.assertEqual(pilot_checks.ticket_files(pilot.Architecture()._find("BUG-001")["doc"]), ["web/**"])
        self.assertEqual(pilot.Architecture().next_id("bug")["next"], "BUG-002")
        with self.assertRaises(pilot.Refused):
            pilot.Architecture().ticket_bug("TICKET-404", "FEAT-001#AC1", "x")  # gone: --rfc and --files are needed

    def test_purge_deletes_only_merged_and_failed_tickets(self):
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Architecture().purge(["TICKET-001"])
        self.assertEqual(caught.exception.payload["reason"], "not-purgeable")
        pilot.Architecture().set("TICKET-001", status="merged")
        self.assertEqual(pilot.Architecture().purge(["TICKET-001"])["purged"], ["TICKET-001"])
        self.assertFalse(os.path.exists("architecture/tickets/TICKET-001-x.md"))


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self)
        self.m = pilot.Machine(None)

    def test_build_offers_the_approved_changes_whose_prerequisites_hold(self):
        out = self.m.pool("build", 5)
        self.assertEqual([c["target"] for c in out["candidates"]], ["CHG-001"])
        self.assertEqual(out["excluded"], [])
        write("changes/CHG-001/change.md", CHANGE.format(status="draft"))  # a draft change is not buildable
        out = self.m.pool("build", 5)
        self.assertEqual(out["candidates"], [])

    def test_the_gate_of_a_run_overrides_the_gate_of_the_project(self):
        gate = pilot_checks.CONDITIONS["build.plan-gate-required"]
        ask = lambda run: [p["code"] for p in gate(pilot_checks.Ctx({"change": "CHG-001"}, ".", run))]
        self.assertEqual(ask({}), [])  # the default is `always`
        self.assertEqual(ask({"gate": "never"}), ["gate-not-required"])
        pilot.config_set("gate", "never")
        self.assertEqual(ask({}), ["gate-not-required"])
        self.assertEqual(ask({"gate": "always"}), [])  # the run's choice wins over the project's
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_start("build", "CHG-001", {"gate": "sometimes"})
        self.assertEqual(caught.exception.payload["reason"], "bad-gate")
        self.m.run_start("ticket", "CHG-001/TCK-01", {"gate": "never"})  # through the run record, as the runner reads it
        self.assertEqual(self.m.run_show("ticket/CHG-001/TCK-01")["data"]["gate"], "never")
        with self.assertRaises(pilot.Refused) as caught:  # a run does not waive its own gate afterwards
            self.m.run_note("ticket/CHG-001/TCK-01", data={"gate": "never"})
        self.assertEqual(caught.exception.payload["reason"], "gate-fixed-at-start")
        for call in (lambda: self.m.run_start("ticket", "CHG-001/TCK-02", [1]), lambda: self.m.run_note("ticket/CHG-001/TCK-01", data=[1])):
            with self.assertRaises(pilot.Refused) as caught:
                call()
            self.assertEqual(caught.exception.payload["reason"], "bad-data")

    def test_the_ticket_gate_opens_only_for_a_sensitive_ticket_and_smart_adds_the_signals(self):
        gate = pilot_checks.CONDITIONS["ticket.gate-required"]

        def ask(record=None, mode=None, critical=()):
            data = {"gate": mode} if mode else {}
            state = {"critical_paths": list(critical)}
            write(".pilot/state.json", json.dumps(state))
            ctx = pilot_checks.Ctx({"ticket": "CHG-001/TCK-01"}, ".", data, None, record or {})
            return [p["code"] for p in gate(ctx)]
        self.assertEqual(ask(), ["gate-not-required"])  # `always` opens the ticket gate for a sensitive ticket only
        self.assertEqual(ask(critical=["web/**"]), [])  # TCK-01 edits web/**
        self.assertEqual(ask(critical=["api/**"]), ["gate-not-required"])
        self.assertEqual(ask(mode="never", critical=["web/**"]), ["gate-not-required"])
        self.assertEqual(ask(mode="smart"), ["gate-not-required"])  # a clean run
        self.assertEqual(ask({"assumptions": ["the default"]}, mode="smart"), [])
        self.assertEqual(ask({"loops": {"validate": 1}}, mode="smart"), [])
        self.assertEqual(ask({"loops": {"check": 2}}, mode="smart"), ["gate-not-required"])  # a failed code check is routine
        self.assertEqual(ask({"history": [{"step": "judge", "escalated": {"from": "judge"}}]}, mode="smart"), [])
        pilot.config_set("gate", "smart")
        self.assertEqual(pilot_checks.gate_mode(pilot_checks.read_state(".")), "smart")

    def test_a_claimed_target_is_out_of_the_pool(self):
        sh("branch", "pilot-claim/build/CHG-001", cwd=self.p.root)
        out = self.m.pool("build", 5)
        self.assertEqual(out["pick"], None)
        self.assertIn({"target": "CHG-001", "reason": "claimed"}, out["excluded"])

    def test_the_build_scope_lists_the_tickets_to_launch(self):
        out = self.m.build_scope("CHG-001")
        self.assertEqual([t["target"] for t in out["launch"]], ["CHG-001/TCK-01"])
        self.assertEqual(out["waiting"], {"CHG-001/TCK-02": ["TCK-01"]})
        self.assertFalse(out["complete"])
        sh("branch", "pilot-claim/ticket/CHG-001/TCK-01", cwd=self.p.root)
        sh("update-ref", "refs/remotes/origin/pilot-claim/ticket/CHG-001/TCK-01", "HEAD", cwd=self.p.root)
        out = self.m.build_scope("CHG-001")
        self.assertEqual((out["launch"], out["running"]), ([], ["CHG-001/TCK-01"]))
        self.p.merge_ticket("TCK-01")
        out = self.m.build_scope("CHG-001")
        self.assertEqual([t["target"] for t in out["launch"]], ["CHG-001/TCK-02"])
        self.assertEqual(out["skipped"], [{"target": "CHG-001/TCK-01", "reason": "done"}])

    def test_the_build_scope_of_an_unknown_change_is_refused_and_pool_of_is_for_build(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.m.build_scope("CHG-999")
        self.assertEqual(caught.exception.payload["reason"], "not-found")
        code, out = cli("pool", "ticket", "--of", "CHG-001")
        self.assertEqual((code, out["reason"]), (1, "of-is-for-build"))

    def test_a_ticket_waits_on_an_open_dependency_and_a_merged_one_is_done(self):
        self.assertEqual(self.m.resolve("ticket", "CHG-001/TCK-02")["waits_on"], ["TCK-01"])
        self.assertEqual(self.m.resolve("ticket", "CHG-001/TCK-01")["action"], "start")
        self.p.merge_ticket("TCK-01")
        self.assertEqual(self.m.resolve("ticket", "CHG-001/TCK-01")["reason"], "done")
        self.assertEqual(self.m.resolve("ticket", "CHG-001/TCK-02")["action"], "start")
        self.assertEqual(self.m.resolve("ticket", "CHG-001/TCK-09")["reason"], "not-found")

    def test_accept_takes_the_capabilities_with_unverified_requirements(self):
        self.assertEqual(self.m.resolve("accept", "filter")["action"], "start")
        self.assertEqual(self.m.resolve("accept", "filter#R1")["action"], "start")
        self.assertEqual(self.m.resolve("accept", "nowhere")["reason"], "not-found")
        self.assertEqual([c["target"] for c in self.m.pool("accept", 5)["candidates"]], ["filter"])
        out = pilot_checks.verified_update(".", ["filter#R1"], {"app_version": "1.0", "by": "human", "executor": "human", "run": "accept/filter"})
        self.assertTrue(out["ok"])
        self.assertEqual(self.m.resolve("accept", "filter")["reason"], "already-verified")

    def test_a_workflow_with_no_target_has_no_pool(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.m.pool("need", 5)
        self.assertEqual(caught.exception.payload["reason"], "workflow-works-no-target")


class RunStartTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self)
        self.m = pilot.Machine(None)

    def test_start_claims_the_target_and_pushes_the_run_branch_atomically(self):
        out = self.m.run_start("ticket", "CHG-001/TCK-01")
        self.assertEqual((out["run"], out["claimed"], out["step"]["id"]), ("ticket/CHG-001/TCK-01", ["pilot-claim/ticket/CHG-001/TCK-01"], "wait-deps"))
        self.assertTrue({"pilot-claim/ticket/CHG-001/TCK-01", "pilot-run/ticket/CHG-001/TCK-01"} <= self.p.refs())
        record = json.loads(sh("show", "pilot-run/ticket/CHG-001/TCK-01:.pilot/runs/ticket__CHG-001__TCK-01.json", cwd=self.p.root).stdout)
        self.assertEqual((record["workflow"], record["target"], record["state"]), ("ticket", ["CHG-001/TCK-01"], "running"))
        self.assertEqual(sh("ls-files", ".pilot/runs", cwd=self.p.root).stdout, "")  # the record is never on the work branch

    def test_who_typed_in_the_cockpit_owns_the_session_on_start_and_resume(self):
        self.m.run_start("ticket", "CHG-001/TCK-01", who="@Jonas-Eve")
        self.assertEqual(self.m.run_show("ticket/CHG-001/TCK-01")["session"]["who"], "Jonas-Eve")
        self.m.run_park("ticket/CHG-001/TCK-01")
        self.m.run_resume("ticket/CHG-001/TCK-01", who="someone")
        self.assertEqual(self.m.run_show("ticket/CHG-001/TCK-01")["session"]["who"], "someone")
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_start("ticket", "CHG-001/TCK-02", who="not a login!")
        self.assertEqual(caught.exception.payload["reason"], "bad-who")

    def test_a_target_is_required_where_a_workflow_works_one(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_start("ticket")
        self.assertEqual(caught.exception.payload["reason"], "target-required")

    def test_a_running_run_is_not_started_twice(self):
        self.m.run_start("ticket", "CHG-001/TCK-01")
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_start("ticket", "CHG-001/TCK-01")
        self.assertEqual(caught.exception.payload["reason"], "run-in-progress")

    def test_a_claim_taken_elsewhere_loses_the_race(self):
        other = self.p.clone(self)
        sh("push", "-q", "origin", "main:refs/heads/pilot-claim/ticket/CHG-001/TCK-01", cwd=other)
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_start("ticket", "CHG-001/TCK-01")
        self.assertEqual(caught.exception.payload["reason"], "lost-race")
        self.assertNotIn("pilot-run/ticket/CHG-001/TCK-01", self.p.refs())  # the atomic push left nothing behind

    def test_a_run_with_no_target_is_named_by_a_random_id_and_claims_nothing(self):
        out = self.m.run_start("technical-frame")
        self.assertRegex(out["run"], r"^technical-frame/[0-9a-f]{8}$")
        self.assertEqual(out["claimed"], [])
        self.assertEqual(self.m.claims(), [])

    def test_resolve_and_the_pool_see_the_claim_of_another_container(self):
        self.m.run_start("ticket", "CHG-001/TCK-01")
        other = self.p.clone(self)
        previous = os.getcwd()
        os.chdir(other)
        try:
            self.addCleanup(os.chdir, previous)
            fresh = pilot.Machine(None)
            self.assertEqual(fresh.resolve("ticket", "CHG-001/TCK-01")["action"], "ask-resume")
            self.assertEqual(fresh.resolve("ticket", "CHG-001/TCK-01", resume=True)["action"], "resume-orphaned")
            self.assertEqual(fresh.resolve("ticket", "CHG-001/TCK-02", resume=True)["action"], "stop")
        finally:
            os.chdir(previous)

    def test_end_releases_the_claim_and_keeps_the_record_on_its_branch(self):
        self.m.run_start("ticket", "CHG-001/TCK-01")
        out = self.m.run_end("ticket/CHG-001/TCK-01", "ok", {"verdict": "x"})
        self.assertEqual(out["released"], ["pilot-claim/ticket/CHG-001/TCK-01"])
        self.assertNotIn("pilot-claim/ticket/CHG-001/TCK-01", self.p.refs())
        self.assertIn("pilot-run/ticket/CHG-001/TCK-01", self.p.refs())
        self.assertEqual(self.m.run_show("ticket/CHG-001/TCK-01")["state"], "done")
        self.assertEqual(self.m.run_start("ticket", "CHG-001/TCK-01")["ok"], True)  # a finished run may start again

    def test_without_a_remote_the_claims_stay_local(self):
        sh("remote", "remove", "origin", cwd=self.p.root)
        self.m.run_start("ticket", "CHG-001/TCK-01")
        self.assertEqual([c["target"] for c in self.m.claims()], ["CHG-001/TCK-01"])
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_start("ticket", "CHG-001/TCK-01")
        self.assertEqual(caught.exception.payload["reason"], "run-in-progress")


class RunSaveAndResumeTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self)
        self.m = pilot.Machine(None)
        self.m.run_start("ticket", "CHG-001/TCK-01")
        self.run = "ticket/CHG-001/TCK-01"

    def test_a_note_saves_the_working_tree_on_the_run_branch(self):
        write("web/a.js", "code\n")
        out = self.m.run_note(self.run, assumption="the filter is a checkbox")
        self.assertTrue(out["checkpoint"]["pushed"])
        self.assertEqual(sh("show", f"pilot-run/{self.run}:web/a.js", cwd=self.p.root).stdout, "code\n")
        self.assertEqual(sh("status", "--short", cwd=self.p.root).stdout.strip(), "?? web/")  # the current branch and index are untouched

    def test_a_new_container_resumes_restores_and_goes_on(self):
        write("web/a.js", "code\n")
        self.m.run_note(self.run, assumption="a")
        other = self.p.clone(self)
        previous = os.getcwd()
        os.chdir(other)
        try:
            self.addCleanup(os.chdir, previous)
            fresh = pilot.Machine(None)
            shown = fresh.run_resume(self.run, session_id="other")
            self.assertEqual((shown["step"], shown["session"]["id"]), ("claim", "other"))
            self.assertEqual(shown["restore"], f"python3 .pilot/pilot.py run restore {self.run}")
            self.assertEqual(fresh.run_restore(self.run)["merged"], "fast-forward")
            self.assertEqual(pathlib.Path("web/a.js").read_text(), "code\n")
            self.assertEqual(sh("ls-files", ".pilot/runs", cwd=other).stdout, "")  # the record never reaches the work branch
            self.assertEqual(fresh.run_show(self.run)["assumptions"], ["a"])
        finally:
            os.chdir(previous)

    def test_a_restore_refuses_changes_that_differ_from_the_saved_work(self):
        write("web/a.js", "code\n")
        self.m.run_note(self.run, assumption="a")
        other = self.p.clone(self)
        previous = os.getcwd()
        os.chdir(other)
        try:
            self.addCleanup(os.chdir, previous)
            write("web/a.js", "other\n")
            with self.assertRaises(pilot.Refused) as caught:
                pilot.Machine(None).run_restore(self.run)
            self.assertEqual(caught.exception.payload["reason"], "dirty-worktree")
        finally:
            os.chdir(previous)

    def test_a_save_that_would_replace_unrestored_work_is_refused(self):
        write("web/a.js", "code\n")
        self.m.run_note(self.run, assumption="a")
        other = self.p.clone(self)
        previous = os.getcwd()
        os.chdir(other)
        try:
            self.addCleanup(os.chdir, previous)
            fresh = pilot.Machine(None)
            write("web/b.js", "mine\n")
            record = fresh._load(self.run)
            fresh._write_file(self.run, record)
            with self.assertRaises(pilot.Refused) as caught:
                fresh._save_work(self.run, record, "claim")
            self.assertEqual(caught.exception.payload["reason"], "restore-first")
        finally:
            os.chdir(previous)

    def test_the_session_that_pushed_second_gets_session_race(self):
        record = self.m._load(self.run)
        rival = self.p.clone(self)
        write(os.path.join(rival, "x.txt"), "x")
        sh("add", "-A", cwd=rival)
        sh("commit", "-qm", "rival", cwd=rival)
        sh("push", "-q", "origin", f"HEAD:refs/heads/pilot-run/{self.run}", "--force", cwd=rival)  # another session wrote the run's branch first
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_resume(self.run)
        self.assertIn(caught.exception.payload["reason"], ("session-race", "restore-first"))
        self.assertTrue(record)

    def test_park_saves_by_hand(self):
        write("web/a.js", "code\n")
        out = self.m.run_park(self.run)
        self.assertTrue(out["parked"] and out["pushed"])
        self.assertEqual(sh("show", f"pilot-run/{self.run}:web/a.js", cwd=self.p.root).stdout, "code\n")


class RunEngineTests(unittest.TestCase):
    """The steps: one at a time, decided by the workflow's data."""

    def setUp(self):
        self.p = Project(self, remote=False)
        self.m = pilot.Machine(None)
        self.run = "ticket/CHG-001/TCK-01"
        self.m.run_start("ticket", "CHG-001/TCK-01")
        self.m.run_advance(self.run, "ok")  # past `wait-deps`: at `claim`

    def advance(self, result="ok", **kw):
        return self.m.run_advance(self.run, result, **kw)

    def test_ok_walks_the_steps_in_order(self):
        self.assertEqual(self.advance()["step"]["id"], "implement")
        self.assertEqual(self.advance()["step"]["id"], "check")

    def test_a_failing_check_goes_back_to_the_producer_twice_then_escalates(self):
        self.advance(); self.advance()  # at `check`
        for loops in (1, 2):
            out = self.advance("fail", problems=["tests-failing: x"])
            self.assertEqual((out["step"]["id"], out["loops"]["check"]), ("implement", loops))
            self.advance()
        out = self.advance("fail", problems=["tests-failing: x"])
        self.assertEqual(out["state"], "waiting-human")
        self.assertEqual(out["waiting"]["kind"], "escalation")
        self.assertEqual(out["escalated"]["failures"], 3)

    def test_ok_after_a_recorded_failing_check_is_refused_unless_overridden(self):
        self.advance(); self.advance()
        self.m.run_outcome(self.run, "ticket.check", False, ["tests-failing"])
        with self.assertRaises(pilot.Refused) as caught:
            self.advance()
        self.assertEqual(caught.exception.payload["reason"], "check-failed")
        out = self.advance(override="the CI job could not start")
        self.assertEqual(out["step"]["id"], "validate")  # the judge applies only to an unexplained entry point
        self.assertEqual(self.m.run_show(self.run)["overrides"][0]["codes"], ["tests-failing"])

    def test_a_run_whose_dependency_is_open_waits_then_goes_on_when_it_is_merged(self):
        p = Project(self, remote=False)
        m = pilot.Machine(None)
        self.assertEqual(m.resolve("ticket", "CHG-001/TCK-02")["waits_on"], ["TCK-01"])  # started and held, not refused
        m.run_start("ticket", "CHG-001/TCK-02")
        out = m.run_advance("ticket/CHG-001/TCK-02", "ok")
        self.assertEqual((out["state"], out["waiting"]["condition"], out["waiting"]["reason"]), ("waiting", "ticket.deps-merged", "depends-on-open"))
        p.merge_ticket("TCK-01")
        self.assertEqual(m.run_resume("ticket/CHG-001/TCK-02")["step"], "claim")

    def test_wake_lists_the_parked_runs_whose_condition_holds_on_the_default_branch(self):
        p = Project(self, remote=False)
        m = pilot.Machine(None)
        m.run_start("ticket", "CHG-001/TCK-02", session_url="https://claude.ai/code/session_ABC")
        m.run_advance("ticket/CHG-001/TCK-02", "ok")  # parked on TCK-01
        self.assertEqual(m.run_wake(), {"ok": True, "wake": [], "waiting": [{"run": "ticket/CHG-001/TCK-02", "reason": "depends-on-open"}]})
        p.merge_ticket("TCK-01")
        out = m.run_wake()
        self.assertEqual(out["wake"], [{"run": "ticket/CHG-001/TCK-02", "workflow": "ticket", "session_id": "session_ABC", "resume": "/pilot-ticket --resume CHG-001/TCK-02"}])
        self.assertEqual(out["waiting"], [])
        self.assertEqual(pilot.Machine(FakeGh()).pr_merge(1)["wake"], out["wake"])  # a merge answers what it unblocks
        shutil.rmtree(os.path.join(p.root, "changes/CHG-001"))  # a parked run whose change the default branch no longer has
        sh("add", "-A", cwd=p.root)
        sh("commit", "-qm", "merged", cwd=p.root)
        self.assertEqual(m.run_wake(), {"ok": True, "wake": [], "waiting": [{"run": "ticket/CHG-001/TCK-02", "reason": "condition-unreadable"}]})
        self.assertEqual(pilot.Machine(FakeGh()).pr_merge(1)["wake"], [])
        broken = pilot.Machine(FakeGh())
        broken.run_wake = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        self.assertEqual((lambda o: (o["merged"], o["wake"], o["wake_error"]))(broken.pr_merge(1)), (True, [], "boom"))

    def test_wake_names_no_session_for_a_local_run_and_drops_a_resumed_one(self):
        p = Project(self, remote=False)
        m = pilot.Machine(None)
        m.run_start("ticket", "CHG-001/TCK-02")
        m.run_advance("ticket/CHG-001/TCK-02", "ok")
        p.merge_ticket("TCK-01")
        self.assertEqual([w["session_id"] for w in m.run_wake()["wake"]], [None])
        m.run_resume("ticket/CHG-001/TCK-02")
        self.assertEqual(m.run_wake()["wake"], [])

    def test_a_finished_run_names_what_it_makes_startable(self):
        Project(self, remote=False)
        m = pilot.Machine(None)
        self.assertEqual([(n["command"], n.get("waits_on")) for n in m._next("need")], [("/pilot-build CHG-001", None)])
        self.assertEqual(m._next("accept"), [])

    def test_next_after_need_lists_the_approved_changes_not_held_by_a_claim(self):
        Project(self, remote=False)
        m = pilot.Machine(None)
        self.assertEqual([n["command"] for n in m._next("need")], ["/pilot-build CHG-001"])
        m.claims = lambda wf=None: [{"workflow": "build", "target": "CHG-001"}] if wf == "build" else []
        self.assertEqual(m._next("need"), [])

    def test_a_build_offers_accept_for_the_capabilities_with_unverified_requirements(self):
        Project(self, remote=False)
        m = pilot.Machine(None)
        self.assertIn("/pilot-accept filter", [n["command"] for n in m._next("build")])
        m.claims = lambda wf=None: [{"workflow": "accept", "target": "filter"}] if wf == "accept" else []
        self.assertNotIn("/pilot-accept filter", [n["command"] for n in m._next("build")])

    def test_only_a_successful_end_offers_a_next(self):
        Project(self, remote=False)
        m = pilot.Machine(None)
        m.run_start("need", "CHG-001")
        self.assertEqual(m.run_end("need/CHG-001", result="rejected")["next"], [])
        for result in (None, "ok"):
            m.run_start("need", "CHG-001")
            self.assertEqual([n["command"] for n in m.run_end("need/CHG-001", result=result)["next"]], ["/pilot-build CHG-001"])
        m.run_start("need", "CHG-001")
        self.assertEqual(m.run_end("need/CHG-001", result="failed")["next"], [])

    def test_a_failed_dependency_is_not_waited_for(self):
        Project(self, remote=False)
        m = pilot.Machine(None)
        m.run_start("ticket", "CHG-001/TCK-02")
        out = m.run_advance("ticket/CHG-001/TCK-02", "ok")
        self.assertEqual((out["state"], out["waiting"]["reason"]), ("waiting", "depends-on-open"))  # TCK-01 neither merged nor failed: the ticket waits

    def test_an_override_without_a_failure_is_refused(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.advance(override="why not")
        self.assertEqual(caught.exception.payload["reason"], "override-not-needed")

    def test_a_question_waits_for_the_answer_then_the_step_reruns_with_it(self):
        self.advance()  # at `implement`, which carries `ask`
        out = self.advance("blocked", question=CARD_CHOICE)
        self.assertEqual((out["state"], out["waiting"]["kind"]), ("waiting-human", "question"))
        self.assertEqual(out["event"]["card"]["kind"], "choice")
        self.assertEqual(self.m.run_show(self.run)["question"]["card"]["kind"], "choice")
        with self.assertRaises(pilot.Refused) as caught:
            self.advance()
        self.assertEqual(caught.exception.payload["reason"], "question-open")
        with self.assertRaises(pilot.Refused):
            self.m.run_end(self.run)  # an open question is a human's to answer
        back = self.m.run_answer(self.run, "web")
        self.assertEqual((back["state"], back["step"]["id"]), ("answered", "implement"))
        self.assertEqual(back["step"]["answers"][0]["answer"], "web")

    def test_the_question_is_kept_as_a_card_and_a_malformed_one_is_refused(self):
        self.advance()
        with self.assertRaises(pilot.Refused) as caught:
            self.advance("blocked", question="web or api?")
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["problems"][0]["code"]), ("bad-question", "question-tag-missing"))
        out = self.advance("blocked", question=CARD_CHOICE)
        self.assertEqual(out["question"]["card"]["options"][1]["label"], "api")
        self.assertEqual(self.m.snapshot()["runs"][0]["card"]["kind"], "choice")

    def test_the_card_is_cut_from_its_question_line_by_the_script(self):
        self.advance()
        out = self.advance("blocked", question="- web/page.html\nASSUMPTION: a | question: b | default: c\n" + CARD_CHOICE)
        self.assertEqual(out["question"]["card"]["kind"], "choice")
        self.assertTrue(out["question"]["text"].startswith("QUESTION [choice]"))

    def test_markdown_around_the_tag_and_a_bar_inside_a_field(self):
        self.advance()
        out = self.advance("blocked", question="- web/page.html\n**QUESTION [choice]:** web or api?\n- web | effect: a | b | cost: c\n- api | effect: d | cost: e\nRECOMMENDATION: web | why: x | y")
        card = out["question"]["card"]
        self.assertEqual((card["kind"], card["point"], card["options"][0]["effect"], card["recommendation"]["why"]), ("choice", "web or api?", "a | b", "x | y"))

    def test_bold_closing_before_or_after_the_colon(self):
        for text in ("**QUESTION [open]: what is missing?**\nIt is the limit.", "**QUESTION [open]**: what is missing?\nIt is the limit."):
            card, problems = pilot_checks.parse_question(pilot_checks.question_from(text))
            self.assertEqual((problems, card["point"]), ([], "what is missing?"), text)

    def test_a_long_single_line_card_loses_nothing_it_can_keep(self):
        long_line = "QUESTION " + "word " * 120  # 600 characters on one line, no tag
        card = pilot_checks.open_card(long_line)
        self.assertEqual(len(card["point"]) + len("".join(card["body"])), len(long_line.strip()) - len("QUESTION "))

    def test_a_third_malformed_card_goes_through_as_an_open_question(self):
        self.advance()
        for attempt in (1, 2):
            with self.assertRaises(pilot.Refused) as caught:
                self.advance("blocked", question="QUESTION [choice]: which?\n- a | effect: e | cost: c")
            self.assertEqual(caught.exception.payload["attempt"], attempt)
        out = self.advance("blocked", question="QUESTION [choice]: which?\n- a | effect: e | cost: c")
        card = out["question"]["card"]
        self.assertEqual((card["kind"], card["fallback"], card["point"]), ("open", True, "which?"))
        _cid, record = self.m._run_comment(self.run)
        self.assertNotIn("question_refused", record)  # the count is cleared once a question is accepted

    def test_the_refusal_count_starts_over_when_the_step_is_left_and_the_open_fallback_is_bounded(self):
        self.advance()
        bad = "QUESTION [choice]: which?\n- a | effect: e | cost: c"
        for _ in (1, 2):
            with self.assertRaises(pilot.Refused):
                self.advance("blocked", question=bad)
        self.advance("ok")  # an assumption instead: the step is left
        _cid, record = self.m._run_comment(self.run)
        self.assertNotIn("question_refused", record)
        self.assertEqual(pilot_checks.open_card("x\n" + "y" * 5000)["body"][0], "y" * pilot_checks.QUESTION_OPEN_MAX)

    def test_a_run_waiting_on_a_question_without_a_card_still_works(self):
        self.advance()
        self.advance("blocked", question=CARD_CHOICE)
        cid, record = self.m._run_comment(self.run)
        del record["question"]["card"]  # a run recorded before the card existed
        self.m._run_write(self.run, cid, record)
        row = self.m.snapshot()["runs"][0]
        self.assertEqual((row["awaiting"]["kind"], "card" in row), ("question", False))
        self.assertNotIn("card", self.m.run_show(self.run).get("question", {}) or {})
        self.assertEqual(self.m.run_answer(self.run, "web")["state"], "answered")

    def test_a_step_that_cannot_ask_refuses_blocked(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.advance("blocked", question=CARD_OPEN)  # `claim` has no `ask`
        self.assertEqual(caught.exception.payload["reason"], "no-ask-here")

    def test_only_a_human_optional_step_is_skipped_by_hand(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.advance("skip")
        self.assertEqual(caught.exception.payload["reason"], "skip-not-allowed")

    def test_a_step_whose_only_if_does_not_hold_is_skipped_by_the_engine(self):
        steps = [s["id"] for s in pilot.load_workflows()["ticket"]["steps"]]
        self.assertIn("write-e2e", steps)
        self.assertEqual(pilot.load_workflows()["ticket"]["steps"][steps.index("write-e2e")]["only_if"], "ticket.e2e-applies")
        write("x", "x")
        record = self.m._load(self.run)
        record["step"] = "implement"
        record["history"] = []
        target, problems = self.m._pass_waits(self.run, record, pilot.load_workflows()["ticket"]["steps"], steps.index("write-e2e"))
        self.assertEqual(problems, [])
        self.assertGreater(target, steps.index("write-e2e"))
        self.assertEqual(record["history"][0]["result"], "skip")

    def test_a_step_with_a_reject_label_the_human_chose_goes_where_the_data_says(self):
        wf = pilot.load_workflows()["ticket"]
        gate = next(s for s in wf["steps"] if s["id"] == "ticket-gate")
        label = gate["on_reject"][0]["label"]
        record = self.m._load(self.run)
        record["step"] = "ticket-gate"
        self.m._write_file(self.run, record)
        with self.assertRaises(pilot.Refused) as caught:
            self.advance("reject:nope")
        self.assertEqual(caught.exception.payload["reason"], "unknown-reject")
        self.assertIn(label, caught.exception.payload["expected"])

    def test_the_last_step_ends_the_run(self):
        record = self.m._load(self.run)
        record["step"] = "end"
        self.m._write_file(self.run, record)
        self.assertEqual(self.advance()["state"], "done")

    def test_a_step_removed_by_an_update_is_named(self):
        record = self.m._load(self.run)
        record["step"] = "gone"
        self.m._write_file(self.run, record)
        with self.assertRaises(pilot.Refused) as caught:
            self.advance()
        self.assertEqual(caught.exception.payload["reason"], "step-removed")

    def test_the_run_list_and_the_snapshot_show_the_run_without_its_token(self):
        rows = self.m.run_list()["runs"]
        self.assertEqual([(r["run"], r["workflow"], r["step"]) for r in rows], [("ticket/CHG-001/TCK-01", "ticket", "claim")])
        self.assertNotIn("token", json.dumps(rows))
        doc = self.m.snapshot()
        self.assertEqual((doc["total"], [c["id"] for c in doc["changes"]], [t["id"] for t in doc["changes"][0]["tickets"]]), (1, ["CHG-001"], ["TCK-01", "TCK-02"]))
        self.assertEqual([c["target"] for c in doc["claims"]], ["CHG-001/TCK-01"])
        self.assertEqual(doc["workflows"], sorted(pilot.load_workflows()))
        self.assertEqual(doc["gate"], {"mode": "always", "critical_paths": []})  # the cockpit shows the project's mode
        pilot.config_set("gate", "smart")
        self.assertEqual(self.m.snapshot()["gate"], {"mode": "smart", "critical_paths": []})


class WaitConditionTests(unittest.TestCase):
    def test_a_wait_step_holds_until_its_condition_is_met(self):
        p = Project(self, remote=False)
        m = pilot.Machine(None)
        wfs = {"w": {"title": "t", "category": "c", "contract": {}, "steps": [
            {"id": "a", "n": "1", "kind": "agent", "title": "a"},
            {"id": "w", "n": "2", "kind": "wait", "title": "w", "condition": "design-system-exists"},
            {"id": "z", "n": "3", "kind": "end", "title": "z"}]}}
        m.wfs = wfs
        m.run_start("w")
        run = next(iter(m.list_runs()))["run"]
        out = m.run_advance(run, "ok")
        self.assertEqual((out["state"], out["waiting"]["kind"]), ("waiting", "condition"))
        del p


class PullRequestTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self, remote=False)

    def test_open_returns_the_pr_already_open_for_the_branch(self):
        gh = FakeGh()
        m = pilot.Machine(gh)
        self.assertTrue(m.pr_open("work", "t", "b")["existing"])
        self.assertEqual(m.pr_open("other", "t", "b")["pr"], 8)
        self.assertEqual(gh.opened, [("t", "other", "main")])

    def test_open_untracks_the_run_records_of_the_branch(self):
        p = Project(self)
        sh("checkout", "-q", "-b", "work", cwd=p.root)
        write(os.path.join(p.root, ".pilot/runs/build__T.json"), "{}")
        write(os.path.join(p.root, "code.txt"), "x")
        sh("add", "-A", cwd=p.root)
        sh("add", "-f", ".pilot/runs/build__T.json", cwd=p.root)
        sh("commit", "-qm", "work", cwd=p.root)
        sh("push", "-q", "origin", "work", cwd=p.root)
        gh = FakeGh()
        pilot.Machine(gh).pr_open("work", "t", "b")
        for where in ("work", "origin/work"):
            files = sh("ls-tree", "-r", "--name-only", where, cwd=p.root).stdout.split()
            self.assertIn("code.txt", files)
            self.assertNotIn(".pilot/runs/build__T.json", files)
        self.assertTrue(os.path.isfile(os.path.join(p.root, ".pilot/runs/build__T.json")))
        self.assertEqual(sh("status", "--porcelain", cwd=p.root).stdout.strip(), "")

    def test_open_untracks_the_records_even_when_the_pr_exists(self):
        p = Project(self)
        sh("checkout", "-q", "-b", "work", cwd=p.root)
        write(os.path.join(p.root, ".pilot/runs/build__T.json"), "{}")
        sh("add", "-f", ".pilot/runs/build__T.json", cwd=p.root)
        sh("commit", "-qm", "work", cwd=p.root)
        sh("push", "-q", "origin", "work", cwd=p.root)
        out = pilot.Machine(FakeGh()).pr_open("work", "t", "b")
        self.assertTrue(out["existing"])
        self.assertNotIn(".pilot/runs/build__T.json", sh("ls-tree", "-r", "--name-only", "origin/work", cwd=p.root).stdout.split())

    def test_a_failed_push_before_the_pr_is_retried(self):
        p = Project(self)
        sh("checkout", "-q", "-b", "work", cwd=p.root)
        write(os.path.join(p.root, ".pilot/runs/build__T.json"), "{}")
        sh("add", "-f", ".pilot/runs/build__T.json", cwd=p.root)
        sh("commit", "-qm", "work", cwd=p.root)
        sh("push", "-q", "origin", "work", cwd=p.root)
        hook = os.path.join(p.origin, "hooks/pre-receive")
        write(hook, "#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Machine(FakeGh()).pr_open("work", "t", "b")
        self.assertEqual(caught.exception.payload["reason"], "push-failed")
        os.remove(hook)
        pilot.Machine(FakeGh()).pr_open("work", "t", "b")
        self.assertNotIn(".pilot/runs/build__T.json", sh("ls-tree", "-r", "--name-only", "origin/work", cwd=p.root).stdout.split())

    def test_ci_verdict_green_red_and_pending(self):
        self.assertEqual(pilot.Machine(FakeGh()).pr_ci(1)["ci"], "green")
        red = FakeGh(checks=[{"name": "t", "status": "completed", "conclusion": "failure"}])
        self.assertEqual(pilot.Machine(red).pr_ci(1)["failed"], ["t"])
        wait = FakeGh(checks=[{"name": "t", "status": "in_progress", "conclusion": None}])
        self.assertEqual(pilot.Machine(wait).pr_ci(1)["ci"], "pending")

    def test_merge_needs_a_green_ci(self):
        red = FakeGh(checks=[{"name": "t", "status": "completed", "conclusion": "failure"}])
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Machine(red).pr_merge(1)
        self.assertEqual(caught.exception.payload["reason"], "ci-not-green")
        self.assertEqual(red.merged_calls, [])

    def test_a_build_pr_stays_within_the_allowed_paths_of_its_plan(self):
        ok = FakeGh(files=["web/a.js", "api/b.py", "changes/CHG-001/plan.md", "wiki/filter.md", "wiki/index.md"])
        self.assertTrue(pilot.Machine(ok).pr_merge(1, run="build/CHG-001")["merged"])
        out = FakeGh(files=["web/a.js", "docs/z.md", "other/c.js"])
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Machine(out).pr_merge(1, run="build/CHG-001")
        self.assertEqual(caught.exception.payload["reason"], "outside-allowed-files")
        self.assertEqual([p["path"] for p in caught.exception.payload["problems"]], ["docs/z.md", "other/c.js"])
        self.assertEqual(out.merged_calls, [])

    def test_quoted_allowed_files_are_read_without_their_quotes(self):
        self.assertEqual(pilot_checks.ticket_files({"front": 'allowed_files: ["a/b.py", \'c/*.py\']'}), ["a/b.py", "c/*.py"])

    def test_a_check_without_its_results_argument_reports_problems_instead_of_crashing(self):
        self.assertEqual(pilot_checks._results_problems(pilot_checks.Ctx({}, ".", {}, None), (("tests_ok", "tests-failing"),))[0]["code"], "tests-failing")

    def test_a_docs_pr_is_merged_without_a_scope(self):
        gh = FakeGh(files=["wiki/other.md"])
        self.assertTrue(pilot.Machine(gh).pr_merge(1)["merged"])

    def test_the_merge_scope_helper_alone(self):
        self.assertEqual(pilot_checks.merge_scope_problems(".", "CHG-001", ["web/x/y.js"]), [])
        self.assertEqual(pilot_checks.merge_scope_problems(".", "CHG-404", ["x"])[0]["code"], "change-not-found")


class AcceptTests(unittest.TestCase):
    """The v14 recette: cases from the scenarios, the record writing `verified.json`, a failed case creating a fix change."""
    DEPLOYED = {"contains": [], "healthy": True}

    def setUp(self):
        self.p = Project(self, remote=False)
        self.ctx = lambda **a: pilot_checks.Ctx({"target": "filter", **a}, ".", {}, None)

    def codes(self, name, **a):
        return [p["code"] for p in pilot_checks.CHECKS[name](self.ctx(**a)) if not p.get("info")]

    def test_eligibility_needs_a_deployed_version_with_the_last_commit_and_a_known_persona(self):
        self.assertEqual(self.codes("accept.eligibility"), ["deployed-missing"])
        last = sh("log", "-1", "--format=%H", "--", "wiki/filter.md", cwd=self.p.root).stdout.strip()
        ok = json.dumps({"contains": [last], "healthy": True})
        self.assertEqual(self.codes("accept.eligibility", deployed=ok), [])
        self.assertEqual(self.codes("accept.eligibility", deployed=json.dumps({"contains": [], "healthy": False})), ["not-deployed", "environment-unhealthy"])
        self.assertEqual(self.codes("accept.eligibility", deployed=ok, persona="P9"), ["unknown-persona"])
        self.assertEqual(self.codes("accept.eligibility", deployed=ok, persona="P1"), [])
        self.assertEqual(self.codes("accept.eligibility", target="nowhere", deployed=ok), ["target-not-found"])
        self.assertEqual(self.codes("accept.eligibility", target="filter#R9", deployed=ok), ["target-not-found"])
        write("wiki/filter.md", CAP.replace("- **BY** test", "- **BY** human"))
        self.assertEqual(self.codes("accept.eligibility", deployed=json.dumps({"contains": ["x"], "healthy": True}), executant="ai"), ["not-deployed", "human-required"])

    def test_the_cases_are_generated_from_the_scenarios_and_the_check_ties_each_to_its_source(self):
        self.assertEqual(self.codes("accept.check"), ["cases-missing"])
        self.assertEqual(self.codes("accept.cases"), [])
        plan = read_json(".pilot/accept/cases.json")
        self.assertEqual([(c["id"], c["source"], c["then"]) for c in plan["cases"]], [("K1_1", "filter#R1.1", ["only 3 journeys remain"])])
        self.assertEqual(self.codes("accept.check"), ["empty"])  # `how` is to be filled by the QA
        plan["cases"][0]["how"] = "as the wheelchair user"
        write(".pilot/accept/cases.json", json.dumps(plan))
        self.assertEqual(self.codes("accept.check"), [])
        plan["cases"][0]["then"] = ["something else"]
        write(".pilot/accept/cases.json", json.dumps(plan))
        self.assertEqual(self.codes("accept.check"), ["case-altered"])
        plan["cases"][0]["then"] = ["only 3 journeys remain"]
        plan["cases"].append({"id": "K9", "source": "filter#R1.9", "how": "x"})
        write(".pilot/accept/cases.json", json.dumps(plan))
        self.assertEqual(self.codes("accept.check"), ["case-without-source"])

    def _record(self, result, comment="x"):
        self.codes("accept.cases")
        plan = read_json(".pilot/accept/cases.json")
        return json.dumps({"target": "filter", "version": "1.0", "executant": "human", "ref_hash": "h", "results": [{"case": plan["cases"][0]["id"], "result": result, "proof": "p", "comment": comment}]})

    def test_the_dossier_needs_a_result_and_a_proof_per_case(self):
        self.codes("accept.cases")
        self.assertEqual(self.codes("accept.dossier", record=json.dumps({"target": "filter", "version": "1", "executant": "ai", "ref_hash": "h", "results": [{"case": "K9", "result": "ok", "proof": "p"}]})), ["case-without-result"])
        self.assertEqual(self.codes("accept.dossier", record=self._record("ok")), [])

    def test_a_passed_case_marks_its_requirement_verified_and_a_later_modification_invalidates_it(self):
        self.assertEqual(self.codes("accept.record", record=self._record("ok"), version="1.0", by="jo"), [])
        self.assertEqual(sorted(read_json("wiki/verified.json")["verified"]), ["filter#R1"])
        self.assertEqual(pilot_checks.unverified_requirements(".", "filter"), [])
        write("wiki/filter.md", CAP.replace("only 3 journeys remain", "only 2 journeys remain"))
        self.assertEqual(pilot_checks.unverified_requirements(".", "filter"), ["filter#R1"])

    def test_a_failed_case_creates_a_fix_change_validated_before_it_is_written(self):
        write("web/a.js", "x")
        sh("add", "-A", cwd=self.p.root)
        sh("commit", "-qm", "delivery", cwd=self.p.root)
        write("wiki/filter.md", CAP + "\n")  # the commit that last touched the capability also carries the code
        write("web/b.js", "y")
        sh("add", "-A", cwd=self.p.root)
        sh("commit", "-qm", "merge", cwd=self.p.root)
        out = pilot_checks.CHECKS["accept.record"](self.ctx(record=self._record("ko", "the filter hides everything")))
        self.assertEqual([p["code"] for p in out], ["fix-change-created"])
        plan = pilot_checks.read_spec("changes/CHG-002/plan.md")
        self.assertEqual((plan["front"]["kind"], plan["front"]["from"]), ("fix", "accept"))
        self.assertEqual([t["covers"] for t in pilot_checks.plan_tickets(plan)], [["filter#R1.1"]])
        self.assertFalse(os.path.exists("wiki/verified.json"))  # nothing verified

    def test_the_accept_gate_follows_the_mode_and_a_human_executor_has_none(self):
        gate = pilot_checks.CONDITIONS["accept.gate-required"]
        ask = lambda mode=None, **a: [p["code"] for p in gate(pilot_checks.Ctx({"target": "filter", **a}, ".", {"gate": mode} if mode else {}, None, {}))]
        self.assertEqual(ask(), [])
        self.assertEqual(ask(executant="human"), ["gate-not-required"])
        self.assertEqual(ask("never"), ["gate-not-required"])
        self.assertEqual(ask("smart"), ["gate-not-required"])
        self.assertEqual(ask("smart", record=self._record("ko")), [])


class BuildBranchTests(unittest.TestCase):
    def test_the_change_branch_is_created_from_main_with_the_plan_and_kept_on_a_resume(self):
        p = Project(self)
        run = lambda: [(x["code"]) for x in pilot_checks.CHECKS["build.branch"](pilot_checks.Ctx({"change": "CHG-001"}, ".", {}, None))]
        self.assertEqual(run(), ["branch-created"])
        self.assertIn("change/CHG-001", p.refs())
        self.assertIn("changes/CHG-001/plan.md", sh("ls-tree", "-r", "--name-only", "change/CHG-001", cwd=p.root).stdout)
        self.assertEqual(run(), ["branch-exists"])
        os.remove("changes/CHG-001/plan.md")
        self.assertEqual(run(), ["branch-exists"])  # the branch is there; a missing plan is only a problem before it
        shutil.rmtree("changes")
        self.assertEqual(run(), ["branch-exists"])

    def test_without_a_remote_and_without_a_plan(self):
        Project(self, remote=False)
        self.assertEqual([x["code"] for x in pilot_checks.CHECKS["build.branch"](pilot_checks.Ctx({"change": "CHG-001"}, ".", {}, None))], ["branch-created"])
        os.remove("changes/CHG-001/plan.md")
        self.assertEqual([x["code"] for x in pilot_checks.CHECKS["build.branch"](pilot_checks.Ctx({"change": "CHG-009"}, ".", {}, None))], ["plan-missing"])


class ChecksTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self, remote=False)

    def run_check(self, check_id, **args):
        return pilot_checks.CHECKS[check_id](pilot_checks.Ctx({k: str(v) for k, v in args.items()}, ".", {}, None))

    def codes(self, check_id, **args):
        return [p["code"] for p in self.run_check(check_id, **args)]

    def test_a_value_of_a_scenario_the_need_does_not_state_is_flagged_and_a_stated_one_is_not(self):
        args = dict(change="CHG-001")
        write("changes/CHG-001/specs/filter.md", DELTA.replace("the shortest comes first", "the 8 shortest come first"))
        self.assertNotIn("value-not-in-need", self.codes("need.check", **args))  # no `need`: not checked
        flagged = [p for p in self.run_check("need.check", need="sort the journeys, keep a few", **args) if p["code"] == "value-not-in-need"]
        self.assertEqual({p["value"] for p in flagged}, {"8"})
        self.assertNotIn("value-not-in-need", self.codes("need.check", need="the 8 shortest first; sort", **args))

    def test_the_value_comparison_forgives_typography_dates_step_markers_and_what_the_wiki_states(self):
        self.assertEqual(pilot_checks.unstated_values('"l\'appli" and « Prête »', "l’appli est \"prête\""), [])
        self.assertEqual(pilot_checks.unstated_values("affiche 2026-12-10 (12) step 3: ok", "le 2026-12-10"), [])
        self.assertEqual(pilot_checks.unstated_values("garde 15 minutes", "garde 15 minutes"), [])
        write("changes/CHG-001/specs/filter.md", DELTA.replace("the shortest comes first", "only 3 journeys remain"))  # `3` is stated by the wiki's R1.1
        out = self.run_check("need.check", need="sort", change="CHG-001")
        self.assertEqual([p["value"] for p in out if p["code"] == "value-not-in-need"], [])

    GUIDELINE = """---
id: retries
title: Retries
description: how calls are retried
kind: guideline
applies_to: ["web/**"]
---
## Decisions
### Decision: D1 Retry {n} times
- why: flaky network
## Rules
### Rule: R1 Show "{msg}" after the last retry
- by: {by}
"""

    def frame(self, n=7, msg="Try again later", by="rule"):
        write("architecture/guidelines/retries.md", self.GUIDELINE.format(n=n, msg=msg, by=by))
        return dict(entries="architecture/guidelines/retries.md")

    def test_a_value_of_a_guideline_decision_the_intent_does_not_state_is_flagged(self):
        args = self.frame()
        out = [p for p in self.run_check("technical-frame.check", intent="retry the call", **args) if p["code"] == "value-not-in-intent"]
        self.assertEqual({p["value"] for p in out}, {"7", "Try again later"})
        self.assertEqual(self.codes("technical-frame.check", intent="retry 7 times and show \"Try again later\"", **args), [])

    def test_the_frame_rules_are_implemented_one_for_one_and_the_gates_follow_the_mode(self):
        args = self.frame()
        self.assertEqual(self.codes("technical-frame.rules-required", **args), [])
        self.assertEqual(self.codes("technical-frame.rules-required", **self.frame(by="judgment")), ["no-rule-to-implement"])
        args = self.frame()
        res = lambda rules, ok=True: json.dumps({"rules": rules, "examples": [{"id": "e", "of": "retries#R1", "ok": True}], "violation_detected": ok})
        self.assertEqual(self.codes("technical-frame.check-2", results=res([{"id": "lint", "of": "retries#R1"}]), **args), [])
        self.assertEqual(self.codes("technical-frame.check-2", results=res([{"id": "lint", "of": "retries#R9"}]), **args), ["rule-without-implementation", "implementation-without-rule"])
        gate = pilot_checks.CONDITIONS["technical-frame.gate-required"]
        gate2 = pilot_checks.CONDITIONS["technical-frame.gate-2-required"]
        ctx = lambda mode: pilot_checks.Ctx(dict(args), ".", {"gate": mode}, {})
        self.assertEqual(gate(ctx("always")), [])
        self.assertEqual(gate(ctx("smart")), [])  # a rule `by: rule` will block every following PR
        self.assertEqual([p["code"] for p in gate(ctx("never"))], ["gate-not-required"])
        self.assertEqual(gate2(ctx("always")), [])
        self.assertEqual([p["code"] for p in gate2(ctx("never"))], ["gate-not-required"])
        self.frame(by="judgment")
        self.assertEqual([p["code"] for p in gate(ctx("smart"))], ["gate-not-required"])
        self.assertEqual([p["code"] for p in gate2(ctx("always"))], ["no-rule-to-implement"])

    def test_the_design_gates_follow_the_mode_and_smart_opens_gate_1_only_on_a_changed_element(self):
        entry = "---\nid: design-system\ntitle: DS\ndescription: d\napplies_to: [\"web/**\"]\n---\n\n## Tokens\n- color.accent | light: #0a5 | dark: #3c8\n"
        write("architecture/design-system.md", entry)
        self.assertEqual(pilot_checks.CONDITIONS["design-system.gate-required"](pilot_checks.Ctx({"entry": "architecture/design-system.md"}, ".", {"gate": "always"}, {})), [])
        self.assertEqual(pilot_checks.CONDITIONS["design-system.gate-2-required"](pilot_checks.Ctx({"entry": "architecture/design-system.md"}, ".", {"gate": "never"}, {}))[0]["code"], "gate-not-required")
        self.assertEqual(pilot_checks.CONDITIONS["design-system-exists"](pilot_checks.Ctx({}, ".", {}, None)), [])
        os.remove("architecture/design-system.md")
        self.assertEqual(pilot_checks.CONDITIONS["design-system-exists"](pilot_checks.Ctx({}, ".", {}, None))[0]["code"], "design-system-missing")

    def test_wiki_init_writes_capabilities_only_and_never_a_verified_entry(self):
        self.assertEqual(self.codes("wiki-init.check", entries="wiki/filter.md"), [])
        self.assertEqual(self.codes("wiki-init.check", entries="wiki/verified.json"), ["verified-written"])
        self.assertEqual(self.codes("wiki-init.check", entries="changes/CHG-001/change.md"), ["not-a-capability"])

    def test_the_ticket_claim_needs_its_dependencies_merged_and_refuses_a_done_ticket(self):
        self.assertEqual(self.codes("ticket.claim", ticket="CHG-001/TCK-01"), [])
        self.assertEqual(self.codes("ticket.claim", ticket="CHG-001/TCK-02"), ["depends-on-open"])  # TCK-01 is not merged
        self.p.merge_ticket("TCK-01")
        self.assertEqual(self.codes("ticket.claim", ticket="CHG-001/TCK-02"), [])
        self.assertEqual(self.codes("ticket.claim", ticket="CHG-001/TCK-01"), ["already-done"])

    def test_the_build_claim_needs_an_approved_change(self):
        self.assertEqual(self.codes("build.claim", change="CHG-001"), [])
        write("changes/CHG-001/change.md", CHANGE.format(status="draft"))
        self.assertEqual(self.codes("build.claim", change="CHG-001"), ["not-approved"])

    def test_the_ticket_check_fails_on_a_file_outside_the_ticket_and_a_scenario_without_test(self):
        write("api/b.py", "x")
        results = json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {}})
        codes = self.codes("ticket.check", ticket="CHG-001/TCK-01", results=results, base="HEAD")
        self.assertIn("outside-allowed-paths", codes)
        self.assertIn("scenario-without-test", codes)
        os.remove("api/b.py")
        write("web/a.test.js", "test('filter#R2 sorts', () => {})\n")
        results = json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {"filter#R2.1": ["web/a.test.js::filter#R2"]}})
        self.assertEqual(self.codes("ticket.check", ticket="CHG-001/TCK-01", results=results, base="HEAD"), [])

    def test_the_ticket_check_flags_an_unexplained_literal_in_source_only_and_a_declared_one_passes(self):
        write("web/a.test.js", "test('filter#R2 sorts', () => {})\nconst slow = 60000;\n")  # a test file: not scanned
        write("web/a.js", "export function applyFilter(x) {\n  return x.slice(0, 7777);\n}\n")
        results = json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {"filter#R2.1": ["web/a.test.js::filter#R2"]}})
        out = self.run_check("ticket.check", ticket="CHG-001/TCK-01", results=results, base="HEAD")
        self.assertEqual([(p["code"], p["value"]) for p in out if p["code"] == "literal-unexplained"], [("literal-unexplained", "7777")])
        ctx = pilot_checks.Ctx({"ticket": "CHG-001/TCK-01", "results": results, "base": "HEAD"}, ".", {}, None, {"assumptions": ["the page size is 7777"]})
        self.assertNotIn("literal-unexplained", [p["code"] for p in pilot_checks.CHECKS["ticket.check"](ctx)])

    def test_a_docstring_or_block_comment_edit_is_not_code_and_an_unreadable_base_is_said(self):
        write("web/a.py", '"""Doc.\n\nRetries up to 5 times.\n"""\nx = 1\n/* c */\n')
        sh("add", "-A", cwd=self.p.root); sh("commit", "-qm", "a", cwd=self.p.root)
        write("web/a.py", '"""Doc.\n\nRetries up to 6 times.\n"""\nx = 1\n')  # only the docstring line changed
        self.assertEqual(pilot_checks.added_source_lines(".", "HEAD"), {})
        write("web/b.js", "/*\n waits 45 s\n*/\nconst t = 9;\n")
        self.assertEqual(pilot_checks.added_source_lines(".", "HEAD"), {"web/b.js": ["const t = 9;"]})
        results = json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {}})
        self.assertIn("source-scan-skipped", self.codes("ticket.check", ticket="CHG-001/TCK-01", results=results, base="no-such-ref"))

    def test_the_scan_reads_the_work_against_the_branch_point_and_non_ascii_names(self):
        write("web/m.py", "TIMEOUT = 45\n")
        sh("add", "-A", cwd=self.p.root); sh("commit", "-qm", "m", cwd=self.p.root)
        sh("checkout", "-q", "-b", "work", cwd=self.p.root)
        sh("checkout", "-q", "main", cwd=self.p.root)
        write("web/m.py", "TIMEOUT = 50\n")
        sh("commit", "-qam", "main moves on", cwd=self.p.root)
        sh("checkout", "-q", "work", cwd=self.p.root)
        write("web/café.ts", "const t = 8888;\n")
        found = pilot_checks.added_source_lines(".", "main")  # main moved past the branch point: its lines are not the work's
        self.assertEqual(found, {"web/café.ts": ["const t = 8888;"]})

    def test_the_judge_applies_only_when_the_diff_adds_an_entry_point_no_spec_names(self):
        ctx = lambda: pilot_checks.Ctx({"ticket": "CHG-001/TCK-01", "base": "HEAD"}, ".", {}, None)
        cond = pilot_checks.CONDITIONS["ticket.entry-points-unexplained"]
        self.assertEqual([p["code"] for p in cond(ctx())], ["no-entry-point-to-judge"])  # nothing added: no judge
        write("web/a.js", "export function zzQuuxHandler() {}\n")
        self.assertEqual(cond(ctx()), [])

    def test_the_ticket_check_names_a_missing_ticket(self):
        with self.assertRaises(pilot_checks.BadArg):
            self.run_check("ticket.check", ticket="CHG-001/TCK-99", results="{}")

    def test_the_decision_lists_blocking_defects_only(self):
        reviews = json.dumps([{"persona": "pm", "verdict": "ok", "defects": [{"class": "x", "blocking": False, "text": "a"}, {"class": "y", "blocking": True, "text": "b"}]}])
        self.assertEqual(self.codes("build.decision", reviews=reviews), ["blocking-defect"])

    def test_the_pr_ci_check_reads_the_run_data_and_waits_no_longer_than_asked(self):
        gh = FakeGh(checks=[{"name": "t", "status": "in_progress", "conclusion": None}])
        m = pilot.Machine(gh)
        with unittest.mock.patch.object(pilot_checks, "_sleep", lambda s: None):
            out = pilot_checks.CHECKS["build.pr-ci"](pilot_checks.Ctx({"wait": "30"}, ".", {"pr": 5}, m))
        self.assertEqual(out[0]["code"], "ci-timeout")
        self.assertEqual(pilot_checks.CHECKS["build.pr-ci"](pilot_checks.Ctx({}, ".", {}, m))[0]["code"], "ci-no-pr")
        self.assertEqual(pilot_checks.CHECKS["build.pr-ci"](pilot_checks.Ctx({}, ".", {"pr": 5}, pilot.Machine(FakeGh()))), [])

    def test_the_project_tests_are_run_when_configured_and_replace_the_supplied_boolean(self):
        state = {"modules": {}, "commands": {"test": "exit 1"}}
        write(".pilot/state.json", json.dumps(state))
        write("web/a.test.js", "filter#R2.1")
        results = json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {"filter#R2.1": ["web/a.test.js"]}})
        self.assertIn("tests-failing", self.codes("ticket.check", ticket="CHG-001/TCK-01", results=results, base="HEAD"))

    def test_the_wiki_and_architecture_formats_validate_their_entries(self):
        write("wiki/feat/FEAT-002-bad.md", "---\nid: FEAT-002\ntitle: \"B\"\ndescription: \"d\"\nstatus: bogus\nuserflow: UF-001\n---\n\n## Goal\n- G1 | text: x\n")
        codes = [p["code"] for p in pilot.Wiki().lint()["problems"]]
        self.assertTrue(codes, codes)

    def test_every_check_a_workflow_step_names_exists(self):
        for wid, wf in pilot.load_workflows().items():
            for step in wf["steps"]:
                for key in ("check", "only_if", "condition"):
                    if step.get(key) and not (key == "check" and step.get("action")):
                        registry = pilot_checks.CHECKS if key == "check" else pilot_checks.CONDITIONS
                        self.assertIn(step[key], registry, (wid, step["id"], key))

    def test_the_judge_and_check_commands_record_their_outcome_on_the_run(self):
        m = pilot.Machine(None)
        m.run_start("ticket", "CHG-001/TCK-01")
        m.run_advance("ticket/CHG-001/TCK-01", "ok")  # past `wait-deps`
        code, out = cli("check", "ticket.claim", "--arg", "ticket=CHG-001/TCK-01", "--run", "ticket/CHG-001/TCK-01")
        self.assertEqual((code, out["ok"]), (0, True))
        self.assertTrue(m._load("ticket/CHG-001/TCK-01")["outcome"]["ok"])


class ProtoPackTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self, remote=False)
        self.m = pilot.Machine(None)
        self.m.run_start("proto", data={"title": "Search"})
        self.run = self.m.list_runs()[0]["run"]

    def test_a_mockup_is_split_into_parts_and_written(self):
        write("mock.html", "<html><body>" + "x" * 250_000 + "</body></html>")
        out = self.m.proto_pack(self.run, "mock.html", "out", brief="b")
        self.assertEqual(out["parts"], 2)
        with open(out["files"][0]) as handle:
            meta = json.load(handle)
        self.assertEqual((meta["kind"], meta["title"], meta["parts"]), ("proto", "Search", 2))

    def test_an_external_resource_is_refused(self):
        write("mock.html", '<html><script src="https://x.test/a.js"></script></html>')
        with self.assertRaises(pilot.Refused) as caught:
            self.m.proto_pack(self.run, "mock.html", "out")
        self.assertEqual(caught.exception.payload["reason"], "invalid-mockup")

    def test_only_a_proto_run_is_packed(self):
        self.m.run_start("technical-frame")
        other = next(r["run"] for r in self.m.list_runs() if r["run"].startswith("technical-frame/"))
        write("mock.html", "<html></html>")
        with self.assertRaises(pilot.Refused) as caught:
            self.m.proto_pack(other, "mock.html", "out")
        self.assertEqual(caught.exception.payload["reason"], "not-a-proto-run")


class ConfigAndModuleTests(unittest.TestCase):
    def setUp(self):
        self.p = Project(self, remote=False)

    def test_config_reads_and_writes_one_key(self):
        self.assertEqual(cli("config", "set", "commands.test", "make test")[0], 0)
        self.assertEqual(cli("config", "get", "commands.test")[1]["value"], "make test")
        self.assertEqual(cli("config", "set", "bogus", "x")[0], 1)
        self.assertEqual(cli("config", "set", "executant", "ai")[0], 0)  # accept's default executant
        self.assertEqual(cli("config", "set", "executant", "robot")[0], 1)
        self.assertEqual(cli("config", "set", "threshold", "5")[0], 1)  # the split of tickets is gone with its key

    def test_a_module_that_needs_another_is_refused_unless_asked(self):
        code, out = cli("module", "enable", "design")
        self.assertEqual(code, 1)
        self.assertEqual(cli("module", "enable", "design", "--with-requires")[0], 0)
        self.assertTrue(pilot.read_modules()["dashboard"])


OVERVIEW = "---\nid: OVERVIEW\ntitle: \"O\"\ndescription: \"d\"\n---\n\n## Apps\n- web | purpose: the site. | stack: JS. | path: web\n- api | purpose: the server. | stack: Python. | path: api/\n"


class AppsTests(unittest.TestCase):
    """A repository with several apps: commands per app, ADR and RFC folders per app, the apps of an entry."""

    def setUp(self):
        self.p = LegacyProject(self, remote=False)
        write("architecture/OVERVIEW.md", OVERVIEW)

    def codes(self, check_id, **args):
        return [p["code"] for p in pilot_checks.CHECKS[check_id](pilot_checks.Ctx({k: str(v) for k, v in args.items()}, ".", {}, None))]

    def rfc(self, apps, where):
        ident = re.search(r"RFC-\d+", where).group(0)
        text = RFC.format(status="specified").replace("id: RFC-001", "id: " + ident, 1).replace("status: specified\n", "status: specified\napps: [%s]\n" % apps, 1)
        write(where, text)

    def test_config_takes_a_command_per_app_of_the_overview(self):
        self.assertEqual(cli("config", "set", "appCommands.web.test", "npm test")[0], 0)
        self.assertEqual(cli("config", "get", "appCommands.web.test")[1]["value"], "npm test")
        self.assertEqual(cli("config", "set", "appCommands.web.bogus", "x")[0], 1)
        self.assertEqual(cli("config", "set", "commands.web.test", "x")[0], 1)  # per-app commands have their own key

    def test_doctor_notes_folders_that_look_like_apps_the_overview_does_not_list(self):
        os.makedirs("packages/web"); os.makedirs("packages/api"); os.makedirs("packages/node_modules")
        self.assertEqual(sorted(pilot_checks.undeclared_apps(".")), ["packages/api", "packages/web"])
        names = lambda: [n["name"] for n in pilot.Machine().doctor()["notes"]]
        self.assertIn("apps-undeclared", names())
        write("architecture/OVERVIEW.md", OVERVIEW.replace("path: web", "path: packages/web").replace("path: api/", "path: packages/api"))
        self.assertEqual(pilot_checks.undeclared_apps("."), {})
        self.assertNotIn("apps-undeclared", names())

    def test_the_workspaces_of_package_json_name_the_candidates(self):
        write("package.json", json.dumps({"workspaces": ["libs/*"]}))
        os.makedirs("libs/a"); os.makedirs("libs/b"); os.makedirs("packages/zzz")
        self.assertEqual(sorted(pilot_checks.app_candidates(".")), ["libs/a", "libs/b"])  # the declared workspaces, not the usual folders
        os.remove("package.json")
        self.assertEqual(pilot_checks.undeclared_apps("."), {})  # a single candidate (packages/zzz) is not a monorepo
        os.makedirs("packages/one")
        self.assertEqual(sorted(pilot_checks.undeclared_apps(".")), ["packages/one", "packages/zzz"])

    def test_the_command_of_the_apps_the_ticket_touches_runs_and_a_failure_names_its_app(self):
        write(".pilot/state.json", json.dumps({"modules": {}, "commands": {"test": "exit 0"}, "appCommands": {"api": {"test": "exit 1"}}}))
        write("web/a.test.js", "FEAT-001#AC1")
        write("api/a.test.py", "FEAT-001#AC1")
        results = lambda ref: json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {"FEAT-001#AC1": [ref]}})
        self.assertNotIn("tests-failing", self.codes("build.check", ticket="TICKET-001", results=results("web/a.test.js"), base="HEAD"))  # web: the project's `test`
        out = pilot_checks.CHECKS["build.check"](pilot_checks.Ctx({"ticket": "TICKET-002", "results": results("api/a.test.py"), "base": "HEAD"}, ".", {}, None))
        failing = [p for p in out if p["code"] == "tests-failing"]
        self.assertEqual([p.get("app") for p in failing], ["api"])

    def test_only_the_commands_a_build_runs_can_be_set_per_app_and_an_app_may_be_named_like_a_command(self):
        self.assertEqual(cli("config", "set", "appCommands.web.build", "x")[0], 1)
        self.assertEqual(cli("config", "set", "appCommands.web.e2e", "x")[0], 0)
        self.assertEqual(cli("config", "set", "appCommands.e2e.test", "y")[0], 0)  # an app named `e2e` (as in a real monorepo) does not clash with `commands.e2e`
        write("architecture/OVERVIEW.md", OVERVIEW + "- e2e | purpose: x. | stack: y. | path: e2e\n")
        self.assertEqual(pilot.Architecture().lint()["problems"], [])
        self.assertEqual(pilot_checks.project_command(".", "test", "e2e"), "y")

    def test_an_app_touched_with_a_loose_file_needs_the_projects_rules_command_too(self):
        write(".pilot/state.json", json.dumps({"modules": {}, "appCommands": {"web": {"rules": "exit 0"}}}))
        self.assertFalse(pilot_checks.rule_unconfigured(pilot_checks.Ctx({}, ".", {}, None), {"front": "allowed_files: [web/**]", "sections": {}}))
        self.assertTrue(pilot_checks.rule_unconfigured(pilot_checks.Ctx({}, ".", {}, None), {"front": "allowed_files: [web/**, docs/**]", "sections": {}}))  # docs/** is in no app

    def test_a_target_without_a_command_is_refused_when_another_has_one(self):
        write(".pilot/state.json", json.dumps({"modules": {}, "appCommands": {"web": {"test": "exit 0"}}}))
        write("web/a.test.js", "FEAT-001#AC1")
        write("architecture/tickets/TICKET-001-x.md", open("architecture/tickets/TICKET-001-x.md").read().replace("web/**", "web/**, docs/**"))
        results = json.dumps({"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "test_refs": {"FEAT-001#AC1": ["web/a.test.js"]}})
        out = pilot_checks.CHECKS["build.check"](pilot_checks.Ctx({"ticket": "TICKET-001", "results": results, "base": "HEAD"}, ".", {}, None))
        self.assertIn("command-unconfigured", [p["code"] for p in out])  # docs/** is in no app and the project has no `test`

    def test_the_e2e_command_of_the_apps_a_ticket_touches_runs_and_names_the_failing_app(self):
        write(".pilot/state.json", json.dumps({"modules": {}, "appCommands": {"api": {"e2e": "exit 1"}}}))
        out = pilot_checks.CHECKS["build.check-2"](pilot_checks.Ctx({"ticket": "TICKET-002", "results": json.dumps({"e2e_ok": True})}, ".", {}, None))
        self.assertEqual([p.get("app") for p in out if p["code"] == "e2e-failing"], ["api"])

    def test_a_ticket_in_no_app_is_refused_when_its_rfc_names_apps(self):
        self.rfc("web", "architecture/apps/web/rfc/RFC-001-filter.md")
        os.remove("architecture/rfc/RFC-001-filter.md")
        write("architecture/tickets/TICKET-001-x.md", open("architecture/tickets/TICKET-001-x.md").read().replace("web/**", "web/**, docs/**"))
        codes = self.codes("plan.check-2", tickets="architecture/tickets/TICKET-001-x.md", rfcs="architecture/apps/web/rfc/RFC-001-filter.md")
        self.assertIn("ticket-file-in-no-app", codes)

    def test_an_app_without_its_own_rules_command_uses_the_projects_and_none_is_unconfigured(self):
        self.assertTrue(pilot_checks.has_command(".", "rules") is False)
        write(".pilot/state.json", json.dumps({"modules": {}, "appCommands": {"web": {"rules": "exit 0"}}}))
        self.assertTrue(pilot_checks.has_command(".", "rules"))
        self.assertEqual(pilot_checks.project_command(".", "rules", "web"), "exit 0")
        self.assertIsNone(pilot_checks.project_command(".", "rules", "api"))

    def test_an_rfc_for_one_app_lives_in_its_folder_and_the_others_at_the_top(self):
        self.rfc("web", "architecture/rfc/RFC-002-web.md")
        self.assertIn("wrong-folder", [p["code"] for p in pilot.Architecture().lint()["problems"]])
        os.makedirs("architecture/apps/web/rfc")
        os.rename("architecture/rfc/RFC-002-web.md", "architecture/apps/web/rfc/RFC-002-web.md")
        entries = pilot.Architecture().index()["entries"]
        self.assertIn("RFC-002", [e["id"] for e in entries])  # found in the app's folder
        self.assertEqual(pilot.Architecture().lint()["problems"], [])
        self.rfc("web, api", "architecture/rfc/RFC-003-both.md")
        self.assertEqual(pilot.Architecture().lint()["problems"], [])  # two apps: transverse

    def test_an_rfc_names_only_apps_of_the_overview_and_an_adr_stays_in_their_paths(self):
        self.rfc("mobile", "architecture/apps/mobile/rfc/RFC-002-m.md")
        self.assertIn("unknown-app", [p["code"] for p in pilot.Architecture().lint()["problems"]])
        os.remove("architecture/apps/mobile/rfc/RFC-002-m.md")
        adr = "---\nid: ADR-001\ntitle: \"A\"\ndescription: \"d\"\nstatus: accepted\napps: [web]\napplies_to: [api/**]\nreplaces: null\n---\n\n## Context\n- C1 | text: c\n\n## Decision\n- D1 | text: d | why: w\n"
        write("architecture/apps/web/adr/ADR-001-x.md", adr)
        self.assertIn("applies-to-outside-apps", [p["code"] for p in pilot.Architecture().lint()["problems"]])

    def test_a_ticket_outside_its_rfcs_apps_is_refused_by_the_plan_check(self):
        self.rfc("web", "architecture/apps/web/rfc/RFC-001-filter.md")
        os.remove("architecture/rfc/RFC-001-filter.md")
        codes = self.codes("plan.check-2", tickets="architecture/tickets/TICKET-002-x.md", rfcs="architecture/apps/web/rfc/RFC-001-filter.md")
        self.assertIn("ticket-outside-rfc-apps", codes)  # TICKET-002 edits api/**

    def test_next_id_counts_the_apps_folders_and_the_snapshot_names_the_apps(self):
        self.rfc("api", "architecture/apps/api/rfc/RFC-007-api.md")
        self.assertEqual(pilot.Architecture().next_id("RFC")["next"], "RFC-008")
        snap = pilot.Architecture().snapshot()
        by_id = {e["id"]: e for e in snap["entries"]}
        self.assertEqual(snap["apps"], {"web": "web", "api": "api"})
        self.assertEqual(by_id["RFC-007"]["apps"], ["api"])
        self.assertEqual(by_id["TICKET-001"]["apps"], ["web"])
        self.assertEqual(by_id["TICKET-002"]["apps"], ["api"])
        self.assertNotIn("apps", by_id["RFC-001"])


class DoctorTests(unittest.TestCase):
    def test_doctor_passes_in_a_project_with_a_remote_and_names_what_does_not_fail(self):
        Project(self)
        out = pilot.Machine(FakeGh()).doctor()
        self.assertTrue(out["ok"], out["failed"])
        self.assertEqual(out["login"], "bot")
        self.assertIn("test-command", [n["name"] for n in out["notes"]])

    def test_doctor_fails_outside_a_repository_and_warns_without_a_remote(self):
        Project(self, remote=False)
        out = pilot.Machine(None).doctor()
        self.assertTrue(out["ok"])
        self.assertEqual([c for c in out["checks"] if c["name"] == "git-remote"][0]["ok"], True)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, previous)
        self.assertFalse(pilot.Machine(None).doctor()["ok"])

    def test_doctor_reports_obsolete_state_keys_and_a_v12_layout(self):
        Project(self, remote=False)
        write(".pilot/state.json", json.dumps({"modules": {"wiki": True}, "oldKey": 1}))
        write("wiki/some-domain/old.md", "---\ntype: Behavior\n---\n")
        out = pilot.Machine(None).doctor()
        self.assertEqual([f["name"] for f in out["failed"]], ["state-keys"])
        self.assertIn("v12-layout", [n["name"] for n in out["notes"]])

    def test_a_record_that_could_be_committed_is_noted(self):
        Project(self, remote=False)
        os.remove(".gitignore")
        notes = [n["name"] for n in pilot.Machine(None).doctor()["notes"]]
        self.assertIn("runs-ignored", notes)


class CliTests(unittest.TestCase):
    def test_the_cli_drives_a_run_and_prints_one_json_object_per_call(self):
        Project(self)
        self.assertEqual(cli("pool", "build")[1]["pick"], {"target": "CHG-001"})
        code, out = cli("run", "start", "ticket", "--target", "CHG-001/TCK-01")
        self.assertEqual((code, out["run"]), (0, "ticket/CHG-001/TCK-01"))
        self.assertEqual(cli("run", "advance", "ticket/CHG-001/TCK-01", "--result", "ok")[1]["step"]["id"], "claim")
        self.assertEqual(cli("run", "advance", "ticket/CHG-001/TCK-01", "--result", "ok")[1]["step"]["id"], "implement")
        self.assertEqual(cli("run", "list")[1]["runs"][0]["step"], "implement")
        self.assertEqual(cli("run", "end", "ticket/CHG-001/TCK-01", "--result", "ok")[0], 0)
        self.assertEqual(cli("run", "show", "ticket/CHG-404/TCK-01")[1]["reason"], "no-run")

    def test_the_wiki_and_architecture_commands(self):
        LegacyProject(self, remote=False)
        self.assertEqual(cli("wiki", "next-id", "feat")[1]["next"], "FEAT-002")
        self.assertEqual(cli("wiki", "set", "FEAT-001", "--status", "in_build")[1]["status"], "in_build")
        self.assertEqual(cli("arch", "index", "--type", "rfc")[1]["total"], 1)
        self.assertTrue(cli("arch", "lint")[1]["ok"])
        self.assertEqual(cli("ticket", "bug", "TICKET-001", "--criterion", "FEAT-001#AC1", "--comment", "fix it")[1]["id"], "BUG-001")
        self.assertEqual(cli("arch", "snapshot")[1]["total"], 4)  # the RFC, two tickets and the BUG
        with tempfile.TemporaryDirectory() as out:
            answer = cli("--repo", "o/r", "wiki", "snapshot", "--out", os.path.join(out, "w.json"))[1]
            self.assertEqual((answer["file"], answer["files"][0], answer["documents"][0]["id_suffix"]), (os.path.join(out, "w.json"),) * 2 + ("",))

    def test_a_companion_missing_next_to_the_script_is_refused(self):
        with unittest.mock.patch.object(pilot, "missing_companions", return_value=["formats.json"]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(pilot.main(["workflow", "list"]), 1)
        self.assertEqual(json.loads(out.getvalue())["reason"], "companions-missing")


class DocsMatchTheEngineTests(unittest.TestCase):
    def test_the_process_doc_lists_every_status_the_engine_knows(self):
        text = (ROOT / "assets/docs/pilot-process.md").read_text()
        for status in pilot.STATUSES:
            self.assertIn(f"`{status}`", text, status)

    def test_no_shipped_doc_still_speaks_of_issues_labels_or_claim_commands(self):
        stale = re.compile(r"pilot\.py (?:claim|set|reconcile|derive|labels|event)\b|`needs-human`|`status:[a-z-]+`|index --(?:depth|active)")
        for path in list((ROOT / ".claude").rglob("*.md")) + list((ROOT / "assets/docs").glob("*.md")):
            self.assertIsNone(stale.search(path.read_text()), str(path))


OLD_BEHAVIOR = """---
type: Behavior
title: Filter by access
description: d
pilot:
  status: implemented
  scope: [search]
  tickets: []
---

## Need
- S1 | text: The user filters results by access.

## Criteria
- C1 | when: I tick the filter | then: I see only step-free places | by: e2e | source: S1
- C2 | when: I untick it | then: I see every place | by: test | source: S1

## Outside
- O1 | text: sorting
"""
OLD_FLOW = """---
type: UserFlow
title: Find a route
pilot:
  status: specified
  scope: [search]
  personas: [marie]
---

## Steps
- P1 | step: open the search | result: the form shows | source: to-create
- P2 | step: tick the filter | result: only step-free places remain | source: filter#C1
"""
OLD_PERSONA = "---\ntype: Persona\ntitle: Marie\n---\n\n## Usage\n- U1 | text: uses a wheelchair\n- U2 | text: reads on a phone\n- U3 | text: hates detours\n- U4 | text: travels at rush hour\n"


class BootstrapTests(unittest.TestCase):
    def project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = tmp.name
        write(os.path.join(root, ".pilot/state.json"), json.dumps({"pilotInitialized": True, "pilotVersion": "12.4.0", "modules": {"wiki": True, "architecture": True}, "scopes": ["a"]}))
        write(os.path.join(root, "wiki/search/filter.md"), OLD_BEHAVIOR)
        write(os.path.join(root, "wiki/user-flow/route.md"), OLD_FLOW)
        write(os.path.join(root, "wiki/persona/marie.md"), OLD_PERSONA)
        write(os.path.join(root, "wiki/search/untyped.md"), "---\ntitle: Sort results\n---\n\n## Need\n- S1 | text: Results are sorted.\n\n## Criteria\n- C1 | when: I sort | then: the order changes | by: e2e | source: S1\n")
        write(os.path.join(root, "wiki/search/zz-naming.md"), "---\ntype: Frame\ntitle: Naming rules\npilot:\n  status: specified\n---\n\n## Source\n- S1 | text: One word per concept.\n\n## Statements\n- E1 | says: a place is always called a stop | source: S1 | by: rule\n- E2 | says: labels stay short | source: S1 | by: judgment\n")
        write(os.path.join(root, "wiki/vocabulary.md"), "## Terms\n- search | meaning: finding\n")
        write(os.path.join(root, "wiki/VISION.md"), "---\nid: VISION\ntitle: \"V\"\ndescription: \"d\"\n---\n\n## Intent\n- problem | text: p\n- value | text: v\n- non-goal | text: n\n")
        write(os.path.join(root, "architecture/adr/0001-x.md"), "---\npilot:\n  status: accepted\n---\n\n## Decisions\n- D1 | decision: a | covers: filter#C1 | reason: b\n")
        write(os.path.join(root, "architecture/guidelines/g.md"), "---\ntitle: Layering\npilot:\n  scope: [api, web]\n---\n\n## Source\n- S1 | text: the team agreed\n\n## Statements\n- E1 | says: no db call in a view | by: rule\n- E2 | says: name things well\n")
        write(os.path.join(root, "architecture/adr/0002-cache.md"), "---\ntitle: Cache\npilot:\n  status: accepted\n  scope: [api]\n---\n\n## Decisions\n- D1 | decision: cache in memory | covers: api#C1 | reason: speed\n")
        write(os.path.join(root, "architecture/adr/0003-wip.md"), "---\npilot:\n  status: provisional\n---\n\n## Decisions\n- D1 | decision: a | covers: filter#C1 | reason: b\n")
        write(os.path.join(root, "architecture/runbooks/deploy.md"), "## How\nrun it\n")
        write(os.path.join(root, "architecture/scopes.md"), "## Terms\n- api | meaning: the api\n")
        return root

    def boot(self, root, **kw):
        import pilot_bootstrap
        return pilot_bootstrap.bootstrap(root, kw.get("dry_run", False), True, None, pilot.STATE_KEYS + pilot.CONFIG_KEYS)

    def test_the_cockpit_workflow_is_installed_replaced_and_never_deleted(self):
        root = self.project()
        path = os.path.join(root, ".github/workflows/pilot-cockpit.yml")
        out = self.boot(root)
        self.assertIn(".github/workflows/pilot-cockpit.yml", out["files"]["add"])
        self.assertTrue(os.path.isfile(path))
        write(path, "name: stale\n")
        out = self.boot(root)
        self.assertNotIn(".github/workflows/pilot-cockpit.yml", [d["path"] for d in out["files"]["delete"]])
        self.assertIn(".github/workflows/pilot-cockpit.yml", out["files"]["update"] + [k["path"] for k in out["files"]["keep"]])
        self.assertNotEqual(pathlib.Path(path).read_text(encoding="utf-8"), "name: stale\n")  # `boot` forces: the stale copy is replaced

    def test_the_cockpit_workflow_names_the_run_and_claim_branches_the_engine_uses(self):
        text = (ROOT / "assets/github/pilot-cockpit.yml").read_text(encoding="utf-8")
        source = (ROOT / "scripts/pilot.py").read_text(encoding="utf-8")
        page = (ROOT / "assets/templates/pilot-dashboard.html.tmpl").read_text(encoding="utf-8")
        for prefix in ("pilot-run/", "pilot-claim/"):
            self.assertIn(f'f"{prefix}', source)
            self.assertIn(f"startsWith(github.ref_name, '{prefix}')", text)
            self.assertIn(f"startsWith(github.event.ref, '{prefix}')", text)
        self.assertIn("HEAD:refs/heads/pilot-cockpit", text)
        group = re.search(r"group: \$\{\{ \((.*)\) && 'pilot-cockpit' \|\| 'pilot-cockpit-ignored' \}\}", text)
        self.assertEqual(group.group(1), re.search(r"    if: (.*)\n", text).group(1))  # what the job skips never enters the group of the runs that write
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("cancel-in-progress: false", text)  # the writes of the snapshot are serialized, never cancelled by an event the job skips
        self.assertIn("ref:'refs/heads/pilot-cockpit'", page)
        self.assertIn("path:'snapshot.json'", page)

    def test_doctor_does_not_flag_the_legacy_folders_after_the_migration(self):
        root = self.project()
        self.boot(root)
        cwd = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        out = pilot.Machine().doctor()
        self.assertNotIn("v12-layout", [n["name"] for n in out.get("notes", [])])

    def test_a_guideline_of_one_app_becomes_an_adr_in_that_apps_folder(self):
        root = self.project()
        write(os.path.join(root, "architecture/overview.md"), "---\ntitle: Overview\n---\n\n## api\nPurpose: the server.\nStack: Python.\n")
        write(os.path.join(root, "architecture/apps/api/guidelines/rules.md"), "---\ntitle: Api rules\n---\n\n## Source\n- S1 | text: agreed\n\n## Statements\n- E1 | says: no raw sql | by: rule\n")
        out = self.boot(root)
        self.assertTrue(out["ok"], out)
        (name,) = os.listdir(os.path.join(root, "architecture/apps/api/adr"))
        self.assertTrue(name.endswith("-api-rules.md"), name)
        adr = pathlib.Path(root, "architecture/apps/api/adr", name).read_text()
        self.assertIn("applies_to: [apps/api/**]", adr)
        self.assertIn("apps: [api]", adr)
        cwd = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        self.assertEqual([p for p in pilot.Architecture().lint()["problems"] if "wrong-folder" in str(p) or "unknown-app" in str(p)], [])
        self.assertTrue([n for n in os.listdir(os.path.join(root, "architecture/adr")) if n.endswith("-layering.md")])  # a scope naming two apps stays transverse

    def test_a_dry_run_plans_and_writes_nothing(self):
        root = self.project()
        out = self.boot(root, dry_run=True)
        self.assertEqual(len(out["steps"]["wiki"]["converted"]), 5)
        self.assertTrue(os.path.isfile(os.path.join(root, "wiki/search/filter.md")))
        self.assertFalse(os.path.exists(os.path.join(root, "wiki/feat")))

    def test_version_12_entries_become_version_13_ones_and_the_rest_goes_to_legacy(self):
        root = self.project()
        out = self.boot(root)
        self.assertTrue(out["ok"])
        files = sorted(os.path.relpath(os.path.join(b, f), root).replace(os.sep, "/") for b, _d, fs in os.walk(os.path.join(root, "wiki")) for f in fs)
        self.assertEqual(files, ["wiki/VISION.md", "wiki/feat/FEAT-001-filter-by-access.md", "wiki/feat/FEAT-002-sort-results.md", "wiki/feat/FEAT-003-naming-rules.md",
                                 "wiki/legacy/persona/marie.md", "wiki/legacy/search/filter.md", "wiki/legacy/search/untyped.md", "wiki/legacy/search/zz-naming.md",
                                 "wiki/legacy/user-flow/route.md", "wiki/legacy/vocabulary.md", "wiki/persona/PERSONA-001-marie.md", "wiki/uf/UF-001-find-a-route.md"])
        naming = pathlib.Path(root, "wiki/feat/FEAT-003-naming-rules.md").read_text()  # a frame entry: its statements are the criteria
        self.assertIn("- AC1 | when: the rule applies | then: a place is always called a stop | by: test", naming)
        self.assertIn("- AC2 | when: the rule applies | then: labels stay short | by: judgment", naming)
        feat = pathlib.Path(root, "wiki/feat/FEAT-001-filter-by-access.md").read_text()
        self.assertIn("status: verified", feat)
        self.assertIn("userflow: UF-001", feat)  # the flow whose step cites `filter#C1`
        self.assertIn("- AC2 | when: I untick it | then: I see every place | by: test", feat)
        self.assertIn("## Out of scope", feat)
        uf = pathlib.Path(root, "wiki/uf/UF-001-find-a-route.md").read_text()
        self.assertIn("personas: [PERSONA-001]", uf)
        self.assertIn("- success | text: only step-free places remain", uf)
        persona = pathlib.Path(root, "wiki/persona/PERSONA-001-marie.md").read_text()
        self.assertIn("- role | text: uses a wheelchair", persona)
        self.assertIn("- frictions | text: hates detours; travels at rush hour", persona)
        self.assertEqual(sorted(os.listdir(os.path.join(root, "architecture/legacy"))), ["adr", "guidelines", "runbooks", "scopes.md"])
        self.assertEqual(sorted(os.listdir(os.path.join(root, "architecture/adr"))), ["ADR-001-cache.md", "ADR-002-layering.md"])
        rfc = pathlib.Path(root, "architecture/rfc/RFC-001-0001-x.md").read_text()
        self.assertIn("status: verified", rfc)  # its target is a verified feature
        self.assertIn("targets: [FEAT-001]", rfc)
        self.assertIn("- D1 | text: a | why: b", rfc)
        layering = pathlib.Path(root, "architecture/adr/ADR-002-layering.md").read_text()
        self.assertIn("applies_to: [api, web]", layering)
        self.assertIn("- R1 | text: no db call in a view | by: rule", layering)
        self.assertIn("- R2 | text: name things well | by: judgment", layering)
        self.assertIn("applies_to: [api]", pathlib.Path(root, "architecture/adr/ADR-001-cache.md").read_text())  # covers no converted entry: an ADR
        self.assertTrue(os.path.isfile(os.path.join(root, "architecture/legacy/adr/0003-wip.md")))  # provisional: not a decision in force
        self.assertEqual(out["steps"]["wiki_lint"]["problems"], [])
        self.assertEqual(out["steps"]["arch_lint"]["problems"], [])
        self.assertTrue(out["steps"]["arch_lint"]["ok"])

    def test_entries_written_as_prose_are_converted_too(self):
        root = self.project()
        shutil_rm = __import__("shutil").rmtree
        for sub in ("wiki/search", "wiki/user-flow", "wiki/persona", "architecture/adr", "architecture/guidelines", "wiki/vocabulary.md", "wiki/VISION.md"):
            path = os.path.join(root, sub)
            shutil_rm(path) if os.path.isdir(path) else os.remove(path)
        write(os.path.join(root, "wiki/search/by-name.md"), "---\ntype: Behavior\ntitle: Search by name\ndescription: A traveler searches by name.\npilot:\n  status: implemented\n---\n\nThe match ignores case. Only names are searched.\n")
        write(os.path.join(root, "wiki/persona/marie.md"), "---\ntype: Persona\ntitle: Marie\n---\n\nMarie uses a screen reader. She types short commands. She needs plain words. She hates detours.\n")
        write(os.path.join(root, "wiki/user-flow/find.md"), "---\ntype: UserFlow\ntitle: Find\ndescription: d\npilot:\n  status: implemented\n---\n\nGoal: find the nearest place. Personas: marie. Starts: the command line. 1. Run a search -> places are listed. 2. Read the first line -> it names the place.\n")
        write(os.path.join(root, "wiki/product/vision.md"), "---\ntype: Vision\ntitle: Vision\ndescription: It finds accessible places.\n---\n\nbody\n")
        write(os.path.join(root, "architecture/overview.md"), "---\ntitle: Overview\n---\n\n## app\n\nPurpose: search places.\n\nStack: Python.\n")
        write(os.path.join(root, "architecture/guidelines/stdlib.md"), "---\ntype: Guideline\ntitle: Stdlib only\ndescription: No dependency.\n---\n\nAdd no third-party dependency.\n")
        write(os.path.join(root, "architecture/guidelines/index.md"), "- [stdlib](stdlib.md)\n")
        write(os.path.join(root, "architecture/adr/0001-x.md"), "---\ntype: ADR\ntitle: Std\ndescription: why\npilot:\n  status: proposed\n---\n\n## Context\n\nIt must run offline.\n\n## Decision\n\nUse the standard library.\n\n## Alternatives rejected\n\n- **click**: needs an install.\n\n## Consequences\n\n- Forbidden: any third-party runtime dependency.\n")
        out = self.boot(root)
        self.assertEqual(out["steps"]["wiki_lint"]["problems"], [])
        self.assertEqual(out["steps"]["arch_lint"]["problems"], [])
        read = lambda rel: pathlib.Path(root, rel).read_text()
        self.assertIn("- AC2 | when: the feature is used | then: Only names are searched. | by: judgment", read("wiki/feat/FEAT-001-search-by-name.md"))
        self.assertIn("- frictions | text: She needs plain words; She hates detours", read("wiki/persona/PERSONA-001-marie.md"))
        flow = read("wiki/uf/UF-001-find.md")
        self.assertIn("personas: [PERSONA-001]", flow)
        self.assertIn("- P2 | step: Read the first line | result: it names the place", flow)
        self.assertIn("- success | text: find the nearest place", flow)
        self.assertIn("- value | text: It finds accessible places.", read("wiki/VISION.md"))
        self.assertIn("- app | purpose: search places. | stack: Python. | path: .", read("architecture/OVERVIEW.md"))
        self.assertIn("- R1 | text: Add no third-party dependency. | by: judgment", read("architecture/adr/ADR-002-stdlib-only.md"))
        adr = read("architecture/adr/ADR-001-std.md")  # a prose ADR, `proposed` on main: in force
        self.assertIn("- A1 | option: click | why: needs an install.", adr)
        self.assertIn("- R1 | text: Forbidden: any third-party runtime dependency. | by: judgment", adr)
        write(os.path.join(root, "architecture/runbooks/ship.md"), "---\ntitle: Ship\n---\n\nHow to ship.\n\n## Steps\n\n1. Tag the release -> the tag exists\n2. Run the publish job\n\n## Rollback\n\n- Revert the tag\n")
        write(os.path.join(root, "architecture/runbooks/notes.md"), "---\ntitle: Notes\n---\n")
        out = self.boot(root)
        self.assertEqual(out["steps"]["arch_lint"]["problems"], [])
        runbook = read("architecture/runbooks/RUNBOOK-002-ship.md")
        self.assertIn("- S1 | do: Tag the release | expect: the tag exists", runbook)
        self.assertIn("- S2 | do: Run the publish job | expect: the step completes without error", runbook)
        self.assertIn("- B1 | do: Revert the tag", runbook)
        self.assertTrue(os.path.isfile(os.path.join(root, "architecture/legacy/runbooks/notes.md")))  # no step in it: kept, not converted
        self.assertTrue(os.path.isfile(os.path.join(root, "architecture/legacy/guidelines/index.md")))  # a generated index is moved, never converted

    def test_the_shapes_of_a_real_project_are_converted(self):
        root = self.project()
        write(os.path.join(root, "architecture/overview.md"), "---\ntitle: Platform\n---\n\n## The apps\n\n| App | Stack | Role | Overview |\n|---|---|---|---|\n| `api` | Node | Gateway | none |\n| web | React | The client | none |\n")
        write(os.path.join(root, "architecture/adr/0009-heading-suffix.md"), "---\ntype: ADR\ntitle: Suffix\ndescription: d\npilot:\n  status: accepted\n---\n\n## Context\n\nWhy.\n\n## Decision (#12)\n\n- Keep `filter` as is.\n- Rates: | Route | Limit |\n|---|---|\n| a | 5 |\n")
        write(os.path.join(root, "architecture/adr/0010-free-headings.md"), "---\ntype: ADR\ntitle: Free\ndescription: d\npilot:\n  status: accepted\n---\n\n## Naming\n\nUse slugs.\n\n## Deletion\n\nLeave a tombstone.\n")
        out = self.boot(root)
        self.assertEqual(out["steps"]["arch_lint"]["problems"], [])
        read = lambda rel: pathlib.Path(root, rel).read_text()
        overview = read("architecture/OVERVIEW.md")
        self.assertIn("- api | purpose: Gateway | stack: Node | path: .", overview)
        self.assertIn("- web | purpose: The client | stack: React | path: .", overview)
        rfc = next(pathlib.Path(root, "architecture/rfc").glob("RFC-*-suffix.md")).read_text()  # the id in backticks cites a converted feature
        self.assertIn("targets: [FEAT-001]", rfc)
        self.assertIn("- D1 | text: Keep `filter` as is.", rfc)
        self.assertNotIn("|---|", rfc)
        free = next(pathlib.Path(root, "architecture/adr").glob("ADR-*-free.md")).read_text()  # no Decision heading: each section's paragraphs are decisions
        self.assertIn("- D1 | text: Use slugs. | why: Naming", free)
        self.assertIn("- D2 | text: Leave a tombstone. | why: Deletion", free)

    def test_every_converted_entry_says_what_it_holds_in_its_frontmatter(self):
        root = self.project()
        out = self.boot(root)
        self.assertEqual(out["steps"]["wiki_lint"]["problems"], [])
        feat = pathlib.Path(root, "wiki/feat/FEAT-001-filter-by-access.md").read_text()
        self.assertIn("description: \"d\"", feat)  # the version 12 description is kept
        self.assertIn("description: \"only step-free places remain\"", pathlib.Path(root, "wiki/uf/UF-001-find-a-route.md").read_text())  # else the goal
        index = {e["id"]: e["description"] for e in json.loads(json.dumps(pilot.Wiki(os.path.join(root, "wiki")).index()))["entries"]}
        self.assertTrue(all(index.values()), index)

    def test_the_state_and_the_gitignore_follow_the_new_version(self):
        root = self.project()
        self.boot(root)
        state = json.loads(pathlib.Path(root, ".pilot/state.json").read_text())
        self.assertNotIn("scopes", state)
        self.assertEqual(state["pilotVersion"], (ROOT / "VERSION").read_text().strip())
        self.assertIn(".pilot/runs/", pathlib.Path(root, ".gitignore").read_text().split())

    def test_it_is_idempotent_and_never_reuses_an_id(self):
        root = self.project()
        self.boot(root)
        again = self.boot(root)
        self.assertEqual(again["steps"]["wiki"], {"converted": [], "moved": []})
        self.assertEqual(again["steps"]["architecture"], {"converted": [], "moved": []})
        write(os.path.join(root, "wiki/search/other.md"), OLD_BEHAVIOR.replace("Filter by access", "Other"))
        out = self.boot(root)
        self.assertEqual([c["id"] for c in out["steps"]["wiki"]["converted"]], ["FEAT-004"])

    def test_the_todo_says_what_is_left_to_the_human(self):
        todo = " ".join(self.boot(self.project())["todo"])
        for needle in ("wiki/legacy/", "architecture/legacy/", "/pilot-technical-frame", "gh label delete"):
            self.assertIn(needle, todo)

    def test_a_project_that_never_ran_pilot_is_refused(self):
        import pilot_bootstrap
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with self.assertRaises(pilot_bootstrap.Refusal) as caught:
            pilot_bootstrap.bootstrap(tmp.name, True, True, None, pilot.STATE_KEYS)
        self.assertEqual(caught.exception.payload["reason"], "not-initialized")


class WorkflowPagesTests(unittest.TestCase):
    def test_the_generator_writes_one_page_per_workflow_the_pattern_and_the_overview(self):
        with tempfile.TemporaryDirectory() as out:
            done = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflow_pages.py"), "--out", out], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            names = set(pilot.load_workflows()) | {"document", "overview"}
            self.assertEqual({n[:-5] for n in os.listdir(out) if n.endswith(".html")} & names, names)


class SeededDefectsTests(unittest.TestCase):
    def test_the_code_checks_catch_what_they_claim_and_the_rest_is_left_to_agents(self):
        import seeded_defects
        rows = {name: codes for name, _cid, codes in seeded_defects.measure()}
        self.assertEqual(rows["a scenario with no test"], ["scenario-without-test"])
        self.assertIn("outside-allowed-paths", rows["a file changed outside the ticket's allowed paths"])
        self.assertEqual(rows["a ticket whose dependency is open"], ["depends-on-open"])
        self.assertEqual(rows["a test that passes whatever the code does"], [])  # only a judge or a reviewer sees it
        self.assertGreaterEqual(sum(1 for codes in rows.values() if codes), 9)


DOSSIER = ("**Change**: the CLI prints at most N places.\n**Criteria**: FEAT-009#AC1 covered by test_limit.\n## Checks\nTests, rules and CI green.\n"
           "- **Assumptions**: the limit applies after the sort.\n**Risks**: PR is green but e2e was skipped.\n**PR**: #12")


class ReplyTests(unittest.TestCase):
    """A human's decision from the cockpit, applied in one call and refused when the run has moved."""

    def setUp(self):
        self.p = Project(self, remote=False)
        self.m = pilot.Machine(None)
        self.run = "ticket/CHG-001/TCK-01"
        self.m.run_start("ticket", "CHG-001/TCK-01")
        self.m.run_advance(self.run, "ok")
        self.m.run_advance(self.run, "ok")  # at `implement`

    def ask(self, card):
        out = self.m.run_advance(self.run, "blocked", question=card)
        return out["waiting"]["step"] if "waiting" in out else self.m.run_show(self.run)["step"]

    def wait_id(self):
        return pilot.Machine.wait_id(self.m.run_show(self.run))

    def reply(self, step, choice, text=None, wait_id=None):
        return self.m.run_reply(self.run, step, self.wait_id() if wait_id is None else wait_id, choice, text)

    def refused(self, *args, **kw):
        with self.assertRaises(pilot.Refused) as caught:
            self.reply(*args, **kw)
        return caught.exception.payload

    def test_an_option_of_the_card_answers_the_question(self):
        step = self.ask(CARD_CHOICE)
        out = self.reply(step, "web", "keep it light")
        self.assertEqual(out["state"], "answered")
        self.assertEqual(self.m.run_show(self.run)["answers"][0]["answer"], "web — keep it light")

    def test_other_and_an_open_answer_need_a_text(self):
        step = self.ask(CARD_CHOICE)
        self.assertEqual(self.refused(step, "other")["reason"], "text-required")
        self.assertEqual(self.reply(step, "other", "a third way")["state"], "answered")
        step = self.ask(CARD_OPEN)
        self.assertEqual(self.refused(step, "answer")["reason"], "text-required")
        self.assertEqual(self.refused(step, "web")["expected"], ["answer"])
        self.assertEqual(self.reply(step, "answer", "daily")["state"], "answered")

    def test_the_wait_id_is_on_the_event_the_row_and_resume(self):
        step = self.ask(CARD_CHOICE)
        row = next(r for r in self.m.run_list()["runs"] if r["run"] == self.run)
        _cid, record = self.m._run_comment(self.run)
        wait_id = self.wait_id()
        self.assertEqual((row["awaiting"]["wait_id"], self.m._run_event(self.run, record, "advance:blocked")["wait_id"]), (wait_id, wait_id))
        self.assertEqual(self.m.run_resume(self.run)["ask_human"]["wait_id"], wait_id)

    def test_a_choice_that_is_not_on_the_card_is_refused(self):
        step = self.ask(CARD_CHOICE)
        payload = self.refused(step, "mobile")
        self.assertEqual((payload["reason"], payload["expected"]), ("bad-choice", ["web", "api", "other"]))

    def test_a_reply_written_for_another_step_is_stale(self):
        step = self.ask(CARD_CHOICE)
        payload = self.refused("ticket-gate", "web")
        self.assertEqual((payload["reason"], payload["awaiting"]["step"]), ("stale-reply", step))
        self.reply(step, "web")  # the run moved on: the same reply is now refused
        self.assertEqual(self.refused(step, "web")["reason"], "not-waiting")

    def test_a_run_not_waiting_or_done_takes_no_reply(self):
        self.assertEqual(self.refused("implement", "ok")["reason"], "not-waiting")
        self.m.run_end(self.run, "ko")
        self.assertEqual(self.refused("implement", "ok")["reason"], "run-done")

    def test_the_wait_id_does_not_change_while_the_run_only_parks_or_resumes(self):
        self.ask(CARD_CHOICE)
        before = self.wait_id()
        self.m.run_resume(self.run)
        self.m.run_park(self.run)
        self.assertEqual(self.wait_id(), before)

    def test_a_yes_no_card_is_answered_by_yes_or_no(self):
        yes_no = "QUESTION [yes-no]: keep the old route?\n- yes | effect: no break | cost: two routes\n- no | effect: one route | cost: clients break\nRECOMMENDATION: yes | why: nothing asks to drop it"
        step = self.ask(yes_no)
        self.assertEqual(self.refused(step, "maybe")["expected"], ["yes", "no", "other"])
        self.reply(step, "yes")
        self.assertEqual(self.m.run_show(self.run)["answers"][0]["answer"], "yes")

    def test_an_old_reply_cannot_decide_a_later_wait_at_the_same_step(self):
        self._at_final_gate()
        old = self.wait_id()
        self.reply("ticket-gate", "reject:modification", "fix it")  # back to `implement`
        self._at_final_gate()  # the run reaches the final gate again, with another dossier
        payload = self.refused("ticket-gate", "ok", wait_id=old)
        self.assertEqual(payload["reason"], "stale-reply")
        self.assertEqual(self.reply("ticket-gate", "ok")["step"]["id"], "merge")  # the new wait's own wait_id works

    def _at_final_gate(self):
        cid, record = self.m._run_comment(self.run)
        record.update({"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"}})
        self.m._run_write(self.run, cid, record)

    def test_a_gate_is_decided_through_the_cards_choices(self):
        self._at_final_gate()
        self.assertEqual(self.refused("ticket-gate", "approve")["reason"], "bad-choice")
        self.assertEqual(self.refused("ticket-gate", "reject:modification")["reason"], "note-required")
        out = self.reply("ticket-gate", "reject:modification", "the limit must apply after the sort")
        self.assertEqual(out["step"]["id"], "implement")

    def test_approving_a_gate_goes_on_to_the_merge(self):
        self._at_final_gate()
        self.assertEqual(self.reply("ticket-gate", "ok")["step"]["id"], "merge")

    def test_an_escalation_is_not_decided_by_a_reply(self):
        run = lambda r="ok", **kw: self.m.run_advance(self.run, r, **kw)
        run()  # `check`
        for _ in range(2):
            run("fail", problems=["tests-failing: x"]); run()
        run("fail", problems=["tests-failing: x"])
        payload = self.refused("check", "ok")
        self.assertEqual((payload["reason"], payload["kind"]), ("reply-unsupported", "escalation"))


class GateCardTests(unittest.TestCase):
    """What a human decides at a gate or after an escalation: assembled by code, the dossier checked."""

    def setUp(self):
        self.p = Project(self, remote=False)
        self.m = pilot.Machine(None)
        self.run = "ticket/CHG-001/TCK-01"
        self.m.run_start("ticket", "CHG-001/TCK-01")
        self.steps = self.m._wf("ticket")["steps"]

    def test_every_gate_choice_label_has_a_cockpit_text(self):
        """A button of a human gate is translated by the cockpit: its label is a key of GATE_CHOICE, else it would show raw."""
        tmpl = (ROOT / "assets" / "templates" / "pilot-dashboard.html.tmpl").read_text(encoding="utf-8")
        block = re.search(r"var GATE_CHOICE=\{(.*?)\n\};", tmpl, re.S).group(1)
        known = set(re.findall(r"^\s+(\w+):\[", block, re.M))
        wanted = {"validate"}
        for path in sorted((ROOT / "assets" / "workflows").glob("*.json")):
            if path.name.startswith("_"):
                continue
            for step in self.m._wf(path.stem)["steps"]:
                if step.get("kind") == "human-gate":
                    wanted |= {r["label"] for r in step.get("on_reject") or []}
        self.assertEqual(wanted - known, set())

    def _at_report(self):
        """Put the run on build's `report` step."""
        cid, record = self.m._run_comment(self.run)
        record["step"] = "report"
        self.m._run_write(self.run, cid, record)

    def test_a_gate_card_lists_what_the_run_changed_against_the_default_branch(self):
        write(os.path.join(self.p.root, "wiki/feat/FEAT-009-new.md"), '---\nid: FEAT-009\ntitle: "A new feature"\ndescription: "d"\nstatus: specified\n---\n')
        write(os.path.join(self.p.root, "src/app.py"), "print(1)\n")
        cid, record = self.m._run_comment(self.run)
        record.update({"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"}})
        self.m._run_write(self.run, cid, record)
        _cid, record = self.m._run_comment(self.run)
        changes = pilot.Machine.gate_card(record, self.steps)["changes"]
        files = {f["path"]: f for f in changes["files"]}
        self.assertEqual(files["wiki/feat/FEAT-009-new.md"], {"path": "wiki/feat/FEAT-009-new.md", "status": "A", "title": "A new feature"})
        self.assertEqual(files["src/app.py"]["status"], "A")
        self.assertFalse([p for p in files if p.startswith(".pilot/")])  # the run's own record is not a change to validate
        self.assertEqual((changes["total"], changes["branch"]), (len(files), record["branch"]))

    def test_the_changes_are_bounded_and_absent_without_a_saved_commit(self):
        for n in range(pilot.CARD_FILES + 3):
            write(os.path.join(self.p.root, f"src/f{n}.py"), "x\n")
        cid, record = self.m._run_comment(self.run)
        record.update({"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"}})
        self.m._run_write(self.run, cid, record)
        _cid, record = self.m._run_comment(self.run)
        changes = pilot.Machine.gate_card(record, self.steps)["changes"]
        self.assertEqual((len(changes["files"]), changes["total"]), (pilot.CARD_FILES, pilot.CARD_FILES + 3))
        record["commit"] = "0" * 40  # a commit this clone does not hold: no changes, no failure
        self.assertNotIn("changes", pilot.Machine.gate_card(record, self.steps))

    def test_the_dossier_parses_whatever_the_markup(self):
        sections, problems = pilot_checks.parse_dossier(DOSSIER)
        self.assertEqual((problems, list(sections)), ([], list(pilot_checks.DOSSIER_SECTIONS)))
        self.assertEqual(sections["Risks"], "PR is green but e2e was skipped.")  # a body line that starts with a heading word is text
        self.assertEqual(sections["Checks"], "Tests, rules and CI green.")

    def test_a_dossier_names_every_defect(self):
        codes = lambda t: sorted((p["code"], p.get("section")) for p in pilot_checks.parse_dossier(t)[1])
        self.assertIn(("dossier-section-missing", "Risks"), codes(DOSSIER.replace("**Risks**", "**Danger**")))
        self.assertIn(("dossier-section-empty", "PR"), codes(DOSSIER.replace("**PR**: #12", "**PR**:")))
        self.assertIn(("dossier-section-twice", "Change"), codes(DOSSIER + "\n**Change**: again"))
        self.assertIn(("dossier-section-too-long", "Checks"), codes(DOSSIER.replace("Tests, rules and CI green.", "x" * 700)))

    def test_a_bad_dossier_is_refused_twice_then_kept_unchecked(self):
        self._at_report()
        for attempt in (1, 2):
            with self.assertRaises(pilot.Refused) as caught:
                self.m.run_note(self.run, data={"dossier": "just prose"})
            self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["attempt"]), ("bad-dossier", attempt))
        self.m.run_note(self.run, data={"dossier": "just prose"})  # the third one goes through
        self.assertEqual(self.m.run_show(self.run)["data"]["dossier"], "just prose")
        self.m.run_note(self.run, data={"dossier": DOSSIER})
        self.assertNotIn("dossier_refused", self.m.run_show(self.run))

    def test_a_gate_card_is_assembled_from_the_run(self):
        self.m.run_note(self.run, assumption="the limit applies after the sort", data={"pr": 12, "dossier": DOSSIER})
        record = self.m.run_show(self.run)
        record.update({"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"}})
        card = pilot.Machine.gate_card(record, self.steps)
        self.assertEqual((card["kind"], card["step"], card["pr"]), ("gate", "ticket-gate", 12))
        self.assertEqual([c["result"] for c in card["choices"]], ["ok", "reject:modification"])
        self.assertTrue(card["choices"][1]["note"])
        self.assertEqual(card["assumptions"], ["the limit applies after the sort"])
        self.assertEqual(card["dossier"]["PR"], "#12")
        self.assertTrue(any(n.startswith("REPORT: ") for n in card["needs"]))

    def _at_final_gate(self):
        """Put the run, persisted, on build's final gate with its dossier."""
        self.m.run_note(self.run, assumption="the limit applies after the sort", data={"pr": 12})
        cid, record = self.m._run_comment(self.run)
        record.update({"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"}})
        record["data"]["dossier"] = DOSSIER
        self.m._run_write(self.run, cid, record)

    def test_a_gate_card_is_the_same_in_run_show_the_event_and_the_row(self):
        self._at_final_gate()
        shown = self.m.run_show(self.run)["card"]
        _cid, record = self.m._run_comment(self.run)
        row = next(r for r in self.m.run_list()["runs"] if r["run"] == self.run)
        self.assertEqual((shown["kind"], shown["pr"], shown["dossier"]["PR"]), ("gate", 12, "#12"))
        self.assertEqual(self.m._run_event(self.run, record, "advance:ok")["card"], shown)
        self.assertEqual(row["card"], shown)

    def test_a_gate_reached_after_an_escalation_keeps_what_failed(self):
        record = {"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"},
                  "data": {"escalated": {"from": "judge", "failures": 3, "problems": ["criterion-uncovered: " + "x" * 300]}}}
        card = pilot.Machine.gate_card(record, self.steps)
        self.assertEqual((card["kind"], card["escalated"]["from"], card["escalated"]["failures"]), ("gate", "judge", 3))
        self.assertLessEqual(len(card["escalated"]["problems"][0]), pilot.CARD_ITEM_MAX)

    def test_a_dossier_line_starting_with_a_heading_word_is_text(self):
        text = DOSSIER.replace("**Risks**: PR is green but e2e was skipped.", "**Risks**: e2e skipped\n- PR: not opened yet\nChecks: none")
        sections, problems = pilot_checks.parse_dossier(text)
        self.assertEqual(problems, [])
        self.assertEqual(sections["Risks"], "e2e skipped\n- PR: not opened yet\nChecks: none")

    def test_a_heading_that_only_starts_with_a_section_name_is_not_that_section(self):
        for bad in ("## Changes", "## Changelog"):
            codes = [(p["code"], p.get("section")) for p in pilot_checks.parse_dossier(DOSSIER.replace("**Change**:", bad + "\n"))[1]]
            self.assertIn(("dossier-section-missing", "Change"), codes, bad)

    def test_a_dossier_is_checked_only_at_the_report_step(self):
        out = self.m.run_note(self.run, data={"dossier": "just prose"})  # the run is at `wait-deps`
        self.assertTrue(out["ok"])

    def test_a_dossier_kept_unchecked_is_marked_so_on_the_card(self):
        record = {"state": "waiting-human", "step": "ticket-gate", "awaiting": {"kind": "gate", "step": "ticket-gate"}, "data": {"dossier": "just prose"}}
        self.assertEqual(pilot.Machine.gate_card(record, self.steps)["dossier"], {"unchecked": "just prose"})

    def test_an_escalation_card_names_the_step_and_its_problems(self):
        run = lambda r="ok", **kw: self.m.run_advance(self.run, r, **kw)
        run(); run(); run()  # at `check`
        for _ in range(2):
            run("fail", problems=["tests-failing: x"]); run()
        out = run("fail", problems=["tests-failing: x" + "y" * 300])
        card = out["event"]["card"]
        self.assertEqual((card["kind"], card["from"], card["failures"]), ("escalation", "check", 3))
        self.assertTrue(all(len(p) <= pilot.CARD_ITEM_MAX for p in card["problems"]))
        self.assertEqual(self.m.run_show(self.run)["card"], card)
        row = next(r for r in self.m.run_list()["runs"] if r["run"] == self.run)
        self.assertEqual(row["card"], card)

    def test_the_event_of_a_run_on_a_removed_workflow_is_still_built(self):
        self._at_final_gate()
        _cid, record = self.m._run_comment(self.run)
        self.m.wfs.pop("ticket")
        event = self.m._run_event(self.run, record, "park")
        self.assertEqual(event["step"], "ticket-gate")
        self.assertNotIn("card", event)

    def test_a_run_not_waiting_at_a_gate_has_no_card(self):
        self.assertIsNone(pilot.Machine.gate_card(self.m.run_show(self.run), self.steps))
        self.assertNotIn("card", next(r for r in self.m.run_list()["runs"] if r["run"] == self.run))


class QuestionCardTests(unittest.TestCase):
    def parse(self, text):
        return pilot_checks.parse_question(text)

    def codes(self, text):
        return [p["code"] for p in self.parse(text)[1]]

    def test_the_three_kinds_parse(self):
        yn = "QUESTION [yes-no]: keep the old route?\n- yes | effect: no break | cost: two routes\n- no | effect: one route | cost: clients break\nRECOMMENDATION: yes | why: nothing asks to drop it"
        self.assertEqual(self.parse(yn)[0]["recommendation"]["option"], "yes")
        self.assertEqual(self.parse(CARD_CHOICE)[0]["kind"], "choice")
        self.assertEqual(self.parse(CARD_OPEN)[0]["kind"], "open")

    def test_a_closed_question_stays_simple(self):
        four = "QUESTION [choice]: which?\n" + "".join(f"- o{i} | effect: e{i} | cost: c{i}\n" for i in range(4)) + "RECOMMENDATION: o0 | why: x"
        self.assertIn("too-many-options", self.codes(four))
        same = "QUESTION [choice]: which?\n- a | effect: e | cost: c\n- b | effect: e | cost: c\nRECOMMENDATION: a | why: x"
        self.assertIn("options-not-distinct", self.codes(same))
        same_yes_no = "QUESTION [yes-no]: keep?\n- yes | effect: e | cost: c\n- no | effect: e | cost: c\nRECOMMENDATION: yes | why: x"
        self.assertIn("options-not-distinct", self.codes(same_yes_no))
        three_in_yes_no = "QUESTION [yes-no]: which?\n- yes | effect: e | cost: c\n- maybe | effect: f | cost: d\nRECOMMENDATION: yes | why: x"
        self.assertIn("yes-no-options", self.codes(three_in_yes_no))
        long = "QUESTION [yes-no]: " + "x" * 200 + "\n- yes | effect: e | cost: c\n- no | effect: f | cost: d\nRECOMMENDATION: yes | why: x"
        self.assertIn("field-too-long", self.codes(long))

    def test_an_option_cannot_take_a_reserved_reply_as_its_label(self):
        card = "QUESTION [choice]: which?\n- other | effect: e | cost: c\n- api | effect: f | cost: d\nRECOMMENDATION: api | why: x"
        self.assertIn("option-label-reserved", self.codes(card))

    def test_a_recommendation_is_required_and_names_an_option(self):
        base = "QUESTION [yes-no]: keep?\n- yes | effect: e | cost: c\n- no | effect: f | cost: d"
        self.assertIn("recommendation-missing", self.codes(base))
        self.assertIn("recommendation-unknown", self.codes(base + "\nRECOMMENDATION: later | why: x"))
        self.assertIn("recommendation-twice", self.codes(base + "\nRECOMMENDATION: yes | why: x\nRECOMMENDATION: no | why: y"))
        self.assertIn("recommendation-why-missing", self.codes(base + "\nRECOMMENDATION: yes"))
        self.assertIn("field-too-long", self.codes(base + "\nRECOMMENDATION: yes | why: " + "x" * 300))

    def test_an_open_question_has_no_options_and_the_tag_is_required(self):
        self.assertIn("open-has-recommendation", self.codes(CARD_OPEN + "\nRECOMMENDATION: a | why: x"))
        self.assertEqual(self.parse(CARD_OPEN + "\n- the unit\n- the window")[0]["body"], ["- the unit", "- the window"])
        self.assertEqual(self.codes("web or api?"), ["question-tag-missing"])
        self.assertEqual(self.codes("QUESTION [maybe]: x"), ["question-tag-missing"])


if __name__ == "__main__":
    unittest.main()
