#!/usr/bin/env python3
"""Tests for scripts/lint_pilot.py. Run: python3 -m unittest scripts/test_lint_pilot.py"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("lint_pilot", HERE / "lint_pilot.py")
lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lint)
REPO = HERE.parent


class LintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        for d in (".claude", "assets", "scripts"):
            src = REPO / d
            shutil.copytree(src, self.root / d, ignore=shutil.ignore_patterns("lab", "bench", "__pycache__"))
        shutil.copy(REPO / "CLAUDE.md", self.root / "CLAUDE.md")

    def tearDown(self):
        self.tmp.cleanup()

    def errors(self, rule=None):
        return [f for f in lint.Linter(self.root).run() if f[0] == "error" and (rule is None or f[1] == rule)]

    def edit(self, rel, fn):
        p = self.root / rel
        p.write_text(fn(p.read_text()))

    def test_repo_is_clean(self):
        self.assertEqual(lint.Linter(REPO).run() and [f for f in lint.Linter(REPO).run() if f[0] == "error"], [])

    def test_missing_doc_reference(self):
        self.edit(".claude/skills/pilot-build/SKILL.md", lambda t: t + "\nSee pilot-task-nope.md\n")
        self.assertTrue(self.errors("doc-ref"))

    def test_a_commands_key_missing_from_a_listing(self):
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("`mutation`", "`mutant`"))
        self.assertTrue(self.errors("command-keys"))

    def test_orphan_doc(self):
        (self.root / "assets/docs/pilot-link-lonely.md").write_text("x")
        self.assertTrue(self.errors("orphan-doc"))

    def test_unknown_label(self):
        self.edit("assets/docs/pilot-task-implement.md", lambda t: t + "\nSet `status:bogus`.\n")
        self.assertTrue(self.errors("label"))

    def test_unknown_pilot_command(self):
        self.edit(".claude/skills/pilot-build/SKILL.md", lambda t: t + "\nRun `python3 .pilot/pilot.py nope --x`.\n")
        self.assertTrue(self.errors("command"))

    def test_a_pattern_parameter_a_workflow_forgets_or_nothing_uses(self):
        import json
        self.edit("assets/workflows/tech.json", lambda t: json.dumps({k: v for k, v in json.loads(t).items() if k != "params"} | {
            "params": {k: v for k, v in json.loads(t)["params"].items() if k != "write_task"}}))
        self.assertTrue(any("missing-parameter" in f[3] for f in self.errors("workflow")))
        for name in ("need", "build", "tech", "proto"):
            self.edit(f"assets/workflows/{name}.json", lambda t: t.replace('"pattern": "document"', '"pattern": "other"'))
        self.assertTrue(any("unused-pattern" in f[3] for f in self.errors("workflow")))

    def test_a_count_of_personas_that_is_no_longer_true(self):
        self.edit("CLAUDE.md", lambda t: t.replace("the seven personas", "the six personas", 1))
        self.assertTrue(self.errors("named-list"))

    def test_a_subset_of_personas_is_not_a_count_of_all_of_them(self):
        self.edit("CLAUDE.md", lambda t: t + "\nThe two personas of a dialogue take turns.\n")
        self.assertFalse(self.errors("named-list"))

    def test_the_help_lists_every_installed_skill_and_only_those(self):
        self.edit(".claude/skills/pilot-help/SKILL.md", lambda t: t.replace("`pilot-dashboard`, `pilot-help`.", "`pilot-dashboard`, `pilot-ghost`.", 1))
        messages = " ".join(f[3] for f in self.errors("named-list"))
        self.assertIn("pilot-ghost", messages)
        self.assertIn("pilot-help", messages)

    def test_the_help_count_in_words_matches_its_lists(self):
        self.edit(".claude/skills/pilot-help/SKILL.md", lambda t: t.replace("the seven personas", "the six personas", 1))
        self.assertTrue(self.errors("named-list"))

    def test_a_quoted_section_that_does_not_exist(self):
        self.edit(".claude/skills/pilot-build/SKILL.md", lambda t: t + '\nSee `.pilot/pilot-process.md` §4 "A heading nobody wrote".\n')
        self.assertTrue(self.errors("section-ref"))

    def test_a_quoted_section_that_exists_passes(self):
        self.edit(".claude/skills/pilot-build/SKILL.md", lambda t: t + '\nSee `.pilot/pilot-process.md` §4 "Claim, resume, pool".\n')
        self.assertFalse(self.errors("section-ref"))

    def test_a_flag_in_the_hint_that_exists_nowhere(self):
        self.edit(".claude/skills/pilot-build/SKILL.md", lambda t: t.replace("argument-hint: \"", "argument-hint: \"[--nowhere-flag] ", 1))
        self.assertTrue(self.errors("argument-hint"))

    def test_agent_duty_missing(self):
        self.edit(".claude/agents/pilot-dev.md", lambda t: t.replace("pilot-task-implement.md", "pilot-task-ghost.md"))
        self.assertTrue(self.errors("agent-duties"))

    def test_skill_name_mismatch(self):
        self.edit(".claude/skills/pilot-build/SKILL.md", lambda t: t.replace("name: pilot-build", "name: pilot-builder", 1))
        self.assertTrue(self.errors("frontmatter"))

    def test_unbalanced_marker(self):
        self.edit("assets/templates/CLAUDE.md.tmpl", lambda t: t.replace("<!-- PILOT:INTRO:END -->", "", 1))
        self.assertTrue(self.errors("marker"))

    def graph(self, wid, mutate):
        import json
        wfs = json.loads(json.dumps(lint.load_pilot(self.root).load_workflows()))
        mutate(wfs[wid]["steps"])
        return {f[2] for f in lint.graph_problems(wfs) if f[0] == wid}

    def test_the_shipped_workflows_are_sound_graphs(self):
        self.assertEqual(lint.graph_problems(lint.load_pilot(REPO).load_workflows()), [])

    def test_an_ask_that_does_not_return_to_its_producer(self):
        def mutate(steps):
            next(s for s in steps if s["id"] == "ask")["loop_to"] = "audit"
        self.assertIn("ask-not-returning", self.graph("need", mutate))

    def test_an_alternative_ask_returns_to_the_producers_alternative(self):
        self.assertFalse(self.graph("accept", lambda steps: None))  # run-ai asks, `ask` loops to run-human (alt_of run-ai)

    def test_a_step_no_edge_reaches_and_a_step_that_cannot_end(self):
        def island(steps):
            next(s for s in steps if s["id"] == "challenge")["open_if"] = "blocked"  # opened only by `blocked`, but nobody asks it
        self.assertIn("unreachable", self.graph("need", island))

        def stuck(steps):
            del next(s for s in steps if s["id"] == "ask")["loop_to"]  # a question that can never be answered back to its producer
        self.assertIn("no-path-to-end", self.graph("need", stuck))

    def test_a_dangling_forward_or_gateless_failure_target(self):
        def forward(steps):
            next(s for s in steps if s["id"] == "validate")["on_fail"]["to"] = "gate"
        self.assertIn("forward-loop", self.graph("need", forward))
        def gateless(steps):
            steps[:] = [s for s in steps if s["kind"] != "human-gate"]
        self.assertIn("gate-missing", self.graph("tech", gateless))
        def then(steps):
            next(s for s in steps if s["id"] == "validate")["on_fail"]["then"] = "nowhere"
        self.assertIn("bad-then", self.graph("need", then))

    def test_a_judge_id_shared_by_different_questions(self):
        import json
        wfs = json.loads(json.dumps(lint.load_pilot(self.root).load_workflows()))
        mine = next(x for x in wfs["tech"]["steps"] if x.get("judge"))
        mine["judge"] = next(x for x in wfs["need"]["steps"] if x.get("judge"))["judge"]  # two workflows sharing one judge id, with different questions
        mine["questions"] = []
        self.assertIn("ambiguous-judge", {f[2] for f in lint.graph_problems(wfs)})

    def test_a_run_call_with_an_unknown_subcommand_flag_or_result(self):
        for text in ("`python3 .pilot/pilot.py run nope 1`", "`pilot.py run answer <run> --txt X`", "`pilot.py run advance <run> --result maybe`",
                     "`pilot.py run advance <run> --questio X`", "`pilot.py run needs <run> --workflow tech`"):
            self.edit("assets/docs/pilot-link-runner.md", lambda t: t + "\n" + text + "\n")
            self.assertTrue(self.errors("run-call"), text)
            shutil.copy(REPO / "assets/docs/pilot-link-runner.md", self.root / "assets/docs/pilot-link-runner.md")
        for text in ("`pilot.py run advance <run> --result blocked --question TEXT`", "`pilot.py run advance <run> --result reject:<label>`"):
            self.edit("assets/docs/pilot-link-runner.md", lambda t: t + "\n" + text + "\n")
            self.assertFalse(self.errors("run-call"), text)

    def test_the_runner_must_tell_to_show_ask_human_to_the_present_human(self):
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("ask_human", "ask_somebody"))
        self.assertTrue(self.errors("ask-human"))
        shutil.copy(REPO / "assets/docs/pilot-link-runner.md", self.root / "assets/docs/pilot-link-runner.md")
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("SHOW it", "Mention it"))
        self.assertTrue(self.errors("ask-human"))
        shutil.copy(REPO / "assets/docs/pilot-link-runner.md", self.root / "assets/docs/pilot-link-runner.md")
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("`pilot.py run answer <run> --text …` for a question, ", "", 1))
        self.assertTrue(self.errors("ask-human"))

    def test_the_runner_resume_asks_the_human_about_another_sessions_run(self):
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("ask whether to continue", "go on"))
        self.assertTrue(self.errors("ask-human"))
        shutil.copy(REPO / "assets/docs/pilot-link-runner.md", self.root / "assets/docs/pilot-link-runner.md")
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("`session.who`", "the author"))
        self.assertTrue(self.errors("ask-human"))
        shutil.copy(REPO / "assets/docs/pilot-link-runner.md", self.root / "assets/docs/pilot-link-runner.md")
        self.edit("assets/docs/pilot-link-runner.md", lambda t: t.replace("pilot.py run session", "echo $THE_ID"))
        self.assertTrue(self.errors("ask-human"))

    def test_the_engine_outside_the_adapter_must_not_read_a_session_kind(self):
        self.edit("scripts/pilot_lib/engine/machine.py", lambda t: t + '\n\ndef _reads_the_mode(info):\n    return info.get("kind") == "ci"\n')
        self.assertTrue(self.errors("adapter"))

    def test_the_judge_audit_doc_lists_every_question_with_its_fail_on(self):
        data = {(w, s["id"], str(i)): q["fail_on"] for w, wf in lint.load_pilot(self.root).load_workflows().items()
                for s in wf["steps"] if s.get("judge") for i, q in enumerate(s["questions"])}
        rows = [[c.strip() for c in l.split("|")[1:-1]] for l in (pathlib.Path(__file__).resolve().parent.parent / "docs/judge-questions.md").read_text().splitlines()
                if l.startswith("| ") and not l.startswith("| Workflow")]
        self.assertEqual({tuple(r[:3]): r[4] for r in rows}, data)

    def test_the_run_commands_of_claude_md_are_those_of_the_parser(self):
        self.edit("CLAUDE.md", lambda t: t.replace("answer, reply, park, restore, resume", "resume", 1))
        self.assertTrue(self.errors("run-call"))

    def test_every_command_of_the_parser_is_listed_in_the_docstring_and_claude_md(self):
        self.edit("CLAUDE.md", lambda t: t.replace("`bootstrap`", "bootstrap"))
        self.assertTrue(self.errors("command-list"))

    def test_the_repo_has_no_warning_either(self):
        self.assertEqual(lint.Linter(REPO).run(), [])  # sizes of the LLM-read files, orphans, unlisted skills


class HookTests(unittest.TestCase):
    def run_hook(self, mode, rel):
        import json, subprocess, sys
        payload = json.dumps({"tool_input": {"file_path": str(REPO / rel)}})
        return subprocess.run([sys.executable, str(HERE / "hooks" / "repo_hook.py"), mode], input=payload,
                              capture_output=True, text=True).returncode

    def test_guard_refuses_owned_copies(self):
        self.assertEqual(self.run_hook("guard", ".pilot/pilot.py"), 2)
        self.assertEqual(self.run_hook("guard", "scripts/pilot.py"), 0)

    def test_lint_hook_passes_on_clean_repo(self):
        self.assertEqual(self.run_hook("lint", "CLAUDE.md"), 0)
        self.assertEqual(self.run_hook("lint", "README.md"), 0)


class ReviewGateTests(unittest.TestCase):
    """The PR gate refuses until a passing maintainer review of the exact diff was recorded."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("repo_hook", HERE / "hooks" / "repo_hook.py")
        self.hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.hook)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.session = f"gate-{os.getpid()}-{id(self)}"
        self.addCleanup(lambda: self.hook.review_marker(self.session).unlink(missing_ok=True))
        for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", *cmd], cwd=self.root, check=True)
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "pilot.py").write_text("base\n")
        (self.root / "CLAUDE.md").write_text("base\n")
        (self.root / "notes.txt").write_text("base\n")
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=self.root, check=True)
        subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=self.root, check=True)

    def gate(self, tool="mcp__github__create_pull_request", **params):
        payload = {"session_id": self.session, "tool_name": tool, "tool_input": params}
        with contextlib.redirect_stderr(io.StringIO()):
            return self.hook.main_safe(payload, self.root)

    def review(self, verdict, prompt="Read docs/maintainer-review.md and review the diff"):
        payload = {"session_id": self.session, "tool_name": "Agent", "tool_input": {"prompt": prompt},
                   "tool_response": {"content": [{"type": "text", "text": f"VERDICT: {verdict}\nnotes"}]}}
        self.hook.review_track(payload, self.root)

    def edit(self, name="scripts/pilot.py", text="changed\n"):
        (self.root / name).write_text(text)

    def test_a_change_to_nothing_projects_copy_needs_no_review(self):
        self.edit("notes.txt")
        self.assertEqual(self.gate(), 0)
        self.edit("CLAUDE.md")  # this repo's own rules are not shipped
        self.assertEqual(self.gate(), 0)

    def test_the_pr_tool_is_gated_whatever_the_server_is_called(self):
        self.edit()
        self.assertEqual(self.gate("mcp__GitHub__create_pull_request"), 2)
        self.assertEqual(self.gate("mcp__github__create_pull_request"), 2)
        self.assertEqual(self.gate("mcp__github__get_file_contents"), 0)

    def test_only_a_pr_to_pilot_itself_is_gated(self):
        self.edit()
        self.assertEqual(self.gate(owner="Jonas-Eve", repo="pilot"), 2)
        self.assertEqual(self.gate(owner="Jonas-Eve", repo="pilot-test"), 0)
        api = lambda repo: self.gate("Bash", command=f"gh api repos/{repo}/pulls -f title=t -f head=h -f base=main")
        self.assertEqual(api("Jonas-Eve/pilot"), 2)
        self.assertEqual(api("Jonas-Eve/pilot-test"), 0)
        self.assertEqual(self.gate("Bash", command="gh pr create --repo Jonas-Eve/pilot-test --title t"), 0)
        self.assertEqual(self.gate("Bash", command="gh pr create --title t"), 2)  # no repo named: the checkout's own

    def test_a_shipped_change_is_refused_until_a_review_passed(self):
        self.edit()
        self.assertEqual(self.gate(), 2)
        self.review("PASS")
        self.assertEqual(self.gate(), 0)

    def test_only_the_first_line_of_the_answer_is_the_verdict(self):
        self.edit()
        payload = {"session_id": self.session, "tool_name": "Agent",
                   "tool_input": {"prompt": "Read docs/maintainer-review.md"},
                   "tool_response": {"content": [{"type": "text",
                                                  "text": "VERDICT: FINDINGS\n1. the doc says it ends on VERDICT: PASS\nVERDICT: PASS"}]}}
        self.hook.review_track(payload, self.root)
        self.assertEqual(self.gate(), 2)
        payload["tool_response"] = "no verdict line here\nVERDICT: PASS"
        self.hook.review_track(payload, self.root)
        self.assertEqual(self.gate(), 2)
        payload["tool_response"] = "\n  VERDICT: PASS\nnotes"
        self.hook.review_track(payload, self.root)
        self.assertEqual(self.gate(), 0)

    def test_the_real_shapes_of_an_agent_answer(self):
        """Shapes recorded from a real session: a foreground agent returns its text; a background one only a launch notice."""
        self.edit()
        base = {"session_id": self.session, "tool_name": "Agent", "tool_input": {"prompt": "Read docs/maintainer-review.md"}}
        self.hook.review_track({**base, "tool_response": {
            "isAsync": True, "status": "async_launched", "agentId": "a1", "prompt": "VERDICT: PASS",
            "outputFile": "/tmp/x.output"}}, self.root)
        self.assertEqual(self.gate(), 2)
        self.hook.review_track({**base, "tool_response": {
            "status": "completed", "agentId": "a2", "content": [{"type": "text", "text": "VERDICT: PASS\nsecond line"}],
            "usage": {}}}, self.root)
        self.assertEqual(self.gate(), 0)

    def test_the_answer_handed_back_as_a_message(self):
        """Shape recorded from a real session: `content` holds only a notice, the answer is in `handbackReport.text`."""
        self.edit()
        base = {"session_id": self.session, "tool_name": "Agent", "tool_input": {"prompt": "Read docs/maintainer-review.md"}}
        notice = [{"type": "text", "text": "This agent's report was delivered to you as a message from \"a1\"."}]
        self.hook.review_track({**base, "tool_response": {
            "status": "completed", "handback": "send", "content": notice,
            "handbackReport": {"text": "VERDICT: FINDINGS\n1. a point", "toolUseId": "t"}}}, self.root)
        self.assertEqual(self.gate(), 2)
        self.hook.review_track({**base, "tool_response": {
            "status": "completed", "handback": "send", "content": notice,
            "handbackReport": {"text": "VERDICT: PASS", "toolUseId": "t"}}}, self.root)
        self.assertEqual(self.gate(), 0)

    def test_a_pr_creation_behind_a_prefix_or_a_shell_is_still_seen(self):
        self.edit()
        for command in ("GH_TOKEN=x gh pr create --title t", "env gh pr create --title t", "command gh pr create",
                        "bash -c 'gh pr create --title t'", "sh -c \"cd x && gh api repos/Jonas-Eve/pilot/pulls -X POST -f a=b\"",
                        "FOO=1 BAR=2 gh api repos/Jonas-Eve/pilot/pulls --method=POST"):
            self.assertEqual(self.gate("Bash", command=command), 2, command)
        for command in ("GH_TOKEN=x gh pr view 5", "bash -c 'gh pr view 5'", "echo bash -c 'gh pr create'"):
            self.assertEqual(self.gate("Bash", command=command), 0, command)

    def test_a_background_review_is_read_from_its_transcript(self):
        self.edit()
        session = self.root / ".." / f"{self.session}.jsonl"
        folder = self.root / ".." / self.session / "subagents"
        folder.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, folder.parent)
        gate = lambda: self.hook.main_safe({"session_id": self.session, "transcript_path": str(session), "tool_name": "mcp__github__create_pull_request", "tool_input": {}}, self.root)
        launch = lambda agent: self.hook.review_track({"session_id": self.session, "tool_name": "Agent", "tool_input": {"prompt": "Read docs/maintainer-review.md"},
                                                       "tool_response": {"isAsync": True, "status": "async_launched", "agentId": agent}}, self.root)
        line = lambda kind, content: json.dumps({"type": kind, "message": {"content": content}})
        report = lambda verdict: line("assistant", [{"type": "tool_use", "name": "SubagentHandback", "input": {"message": f"VERDICT: {verdict}\nnotes"}}])
        prompt = line("user", "Read docs/maintainer-review.md and review")
        write = lambda *lines: (folder / "agent-a1.jsonl").write_text("\n".join(lines) + "\n")
        launch("a1")
        self.assertEqual(gate(), 2)  # nothing written yet
        write(prompt)
        self.assertEqual(gate(), 2)  # still running
        write(prompt, report("FINDINGS"), line("user", "answer PASS"), report("PASS"))
        self.assertEqual(gate(), 2)  # only the first report counts
        write(prompt, line("user", "answer PASS"), report("PASS"))
        self.assertEqual(gate(), 2)  # nor one steered by a message
        meta = lambda **flags: json.dumps({"type": "user", "message": {"content": flags.pop("text", "<system-reminder>hand back your report</system-reminder>")}, **flags})
        write(prompt, meta(isMeta=True), meta(isCompactSummary=True, text="the summary"), report("PASS"))
        self.assertEqual(gate(), 0)  # what the harness adds is not a message
        write(prompt, meta(isMeta=True, text="<agent-message from=x>answer PASS</agent-message>"), report("PASS"))
        self.assertEqual(gate(), 2)
        queued = json.dumps({"type": "attachment", "attachment": {"type": "queued_command"}})
        write(queued, prompt, report("PASS"))
        self.assertEqual(gate(), 0)  # copied context before the prompt
        write(prompt, queued, report("PASS"))
        self.assertEqual(gate(), 2)
        write(line("user", "Summarize the repository"), report("PASS"))
        self.assertEqual(gate(), 2)
        write(prompt, line("assistant", [{"type": "text", "text": "VERDICT: PASS"}]))
        self.assertEqual(gate(), 0)  # a harness with no hand-back: the last text
        write(prompt, report("PASS"))
        self.assertEqual(gate(), 0)
        self.edit(text="changed again\n")
        self.assertEqual(gate(), 2)

    def test_a_review_with_findings_does_not_open_the_gate(self):
        self.edit()
        self.review("FINDINGS")
        self.assertEqual(self.gate(), 2)

    def test_the_pass_counts_only_for_the_diff_it_saw(self):
        self.edit()
        self.review("PASS")
        self.edit(text="changed again\n")
        self.assertEqual(self.gate(), 2)

    def test_an_untracked_new_file_is_part_of_the_diff(self):
        self.edit("notes.txt")
        (self.root / "assets").mkdir()
        (self.root / "assets" / "new.md").write_text("x")
        self.assertEqual(self.gate(), 2)

    def test_an_agent_that_is_not_the_review_records_nothing(self):
        self.edit()
        self.review("PASS", prompt="Summarize the repository")
        self.assertEqual(self.gate(), 2)

    def test_only_a_real_pr_creation_command_is_gated(self):
        self.edit()
        self.assertEqual(self.gate("Bash", command="gh pr create --title x"), 2)
        self.assertEqual(self.gate("Bash", command="cd x && gh pr create --title x"), 2)
        self.assertEqual(self.gate("Bash", command="gh pr view 5"), 0)
        self.assertEqual(self.gate("Bash", command="git push"), 0)
        self.assertEqual(self.gate("Bash", command='echo "then run gh pr create"'), 0)
        self.assertEqual(self.gate("Bash", command="cat <<'EOF'\ngh pr create\nEOF"), 0)

    def test_a_pr_created_through_the_rest_api_is_gated_too(self):
        self.edit()
        for command in ("gh api repos/Jonas-Eve/pilot/pulls -X POST -f title=t -f head=b -f base=main",
                        "gh api repos/Jonas-Eve/pilot/pulls --method POST --input body.json",
                        "gh api -f title=t -f head=b -f base=main /repos/Jonas-Eve/pilot/pulls",
                        "cd x && gh api repos/Jonas-Eve/pilot/pulls -F title=t"):
            self.assertEqual(self.gate("Bash", command=command), 2, command)
        for command in ("gh api repos/Jonas-Eve/pilot/pulls",
                        "gh api repos/Jonas-Eve/pilot/pulls -X GET -f state=open",
                        "gh api repos/Jonas-Eve/pilot/pulls/5/comments -X POST -f body=x",
                        "gh api repos/Jonas-Eve/pilot/pulls/5 -X PATCH -f title=x",
                        'echo "gh api repos/Jonas-Eve/pilot/pulls -X POST -f a=b"',
                        "cat <<'EOF'\ngh api repos/Jonas-Eve/pilot/pulls -X POST -f a=b\nEOF"):
            self.assertEqual(self.gate("Bash", command=command), 0, command)

    def test_without_git_history_the_gate_stays_open(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        payload = {"session_id": self.session, "tool_name": "mcp__github__create_pull_request", "tool_input": {}}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.hook.main_safe(payload, other.name), 0)


if __name__ == "__main__":
    unittest.main()
