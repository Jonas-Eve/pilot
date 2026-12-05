#!/usr/bin/env python3
"""Offline tests for scripts/pilot.py. Run: python3 -m unittest scripts/test_pilot.py"""
import copy
import datetime
import importlib.util
import json
import pathlib
import re
import shutil
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import pilot  # noqa: E402
import pilot_checks  # noqa: E402


_CWD, _TMP, _ENV = None, None, {}


def setUpModule():
    """Run from an empty directory: the engine reads `.pilot/state.json` from the working directory, so a repo that has
    adopted PILOT (this one does) must not change what the tests see. Tests that need the repo use paths from __file__."""
    global _CWD, _TMP, _ENV
    _CWD, _TMP = os.getcwd(), tempfile.TemporaryDirectory()
    os.chdir(_TMP.name)
    _ENV = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(("CLAUDE_CODE_", "GITHUB_"))}  # a test names its own session


def tearDownModule():
    os.environ.update(_ENV)
    os.chdir(_CWD)
    _TMP.cleanup()


def issue(number, labels=(), body="", assignees=(), created="2026-01-01T00:00:00Z",
          state="open", pr=False):
    raw = {
        "number": number, "title": f"t{number}", "state": state, "body": body,
        "labels": [{"name": l} for l in labels],
        "assignees": [{"login": a} for a in assignees], "created_at": created,
    }
    if pr:
        raw["pull_request"] = {}
    return raw


def without_legacy(report):
    """A lint report minus its `legacy-format` warnings: the fixtures of most tests are minimal entries, not v6 documents."""
    return {**report, "findings": [f for f in report["findings"] if f["code"] != "legacy-format"]}


class FakeGh:
    """In-memory GitHub: applies PATCHes, records writes in order."""

    def __init__(self, issues, comments=None, subs=None, me="bot"):
        self.repo = "o/r"
        self.store = {i["number"]: copy.deepcopy(i) for i in issues}
        self.comment_map, self.subs, self._me = comments or {}, subs or {}, me
        self.calls, self.posted, self.after_patch = [], [], None

    def issues_with_label(self, label):
        return [copy.deepcopy(i) for i in self.store.values()
                if i["state"] == "open" and "pull_request" not in i
                and label in [l["name"] for l in i["labels"]]]

    def get_issue(self, number):
        return copy.deepcopy(self.store.get(number))

    def is_open(self, number):
        found = self.store.get(number)
        if found is None:
            return None
        names = {l["name"] if isinstance(l, dict) else l for l in found.get("labels", [])}
        return found["state"] == "open" and not names & {"status:merged", "status:done", "status:wont-do"}

    def comments(self, number):
        return self.comment_map.get(number, [])

    def sub_issues(self, number):
        return [copy.deepcopy(self.store[n]) for n in self.subs.get(number, [])]

    def issue_events(self, number):
        return list(getattr(self, "events", {}).get(number, []))

    def me(self):
        if self._me is None:
            raise pilot.GhError("gh: not authenticated")
        return self._me

    def open_issues(self):
        return [copy.deepcopy(i) for i in self.store.values()
                if i["state"] == "open" and "pull_request" not in i]

    def open_pulls(self):
        return [copy.deepcopy(i) for i in self.store.values()
                if i["state"] == "open" and "pull_request" in i]

    def closed_pulls(self):
        return copy.deepcopy(getattr(self, "closed", []))

    def pull_files(self, number):
        files = getattr(self, "files", {}).get(number)
        if files is None:
            raise pilot.GhError("no files")
        return list(files)

    def closed_with_label(self, label):
        return [copy.deepcopy(i) for i in self.store.values()
                if i["state"] == "closed" and "pull_request" not in i and label in [l["name"] for l in i["labels"]]]

    def repo_info(self):
        return {"full_name": "o/r", "permissions": getattr(self, "perms", {"push": True})}

    def label_names(self):
        return set(getattr(self, "labels", pilot.required_labels()))

    def patch_issue(self, number, body):
        target = self.store[number]
        if "labels" in body:
            target["labels"] = [{"name": l} for l in body["labels"]]
        if "assignees" in body:
            target["assignees"] = [{"login": a} for a in body["assignees"]]
        if "state" in body:
            target["state"] = body["state"]
        if "body" in body:
            target["body"] = body["body"]
        self.calls.append(("patch", number, body))
        if self.after_patch:
            self.after_patch(self)
        return copy.deepcopy(target)

    def post_comment(self, number, text):
        self.posted.append((number, text))
        self.calls.append(("comment", number))
        self.cid = getattr(self, "cid", 0) + 1
        self.run_comments = getattr(self, "run_comments", {})
        self.run_comments.setdefault(number, []).append({"id": self.cid, "body": text})

    def comment_items(self, number):
        return list(getattr(self, "run_comments", {}).get(number, []))

    def patch_comment(self, comment_id, text):
        for items in getattr(self, "run_comments", {}).values():
            for c in items:
                if c["id"] == comment_id:
                    c["body"] = text

    def create_issue(self, title, body, labels, assignees):
        number = max(self.store, default=0) + 1
        self.store[number] = issue(number, labels, body=body, assignees=assignees)
        self.store[number]["title"] = title
        self.store[number]["id"] = 1000 + number
        return copy.deepcopy(self.store[number])

    def add_sub_issue(self, parent, child_id):
        child = next(n for n, i in self.store.items() if i.get("id") == child_id)
        self.subs.setdefault(parent, []).append(child)


def machine(issues, **kw):
    gh = FakeGh(issues, **kw)
    return pilot.Machine(gh), gh


def names(raw):
    return sorted(l["name"] for l in raw["labels"])


class WikiCoverageTests(unittest.TestCase):
    ENTRY = """---
type: Behavior
title: Filter
description: d
status: draft
pilot:
  status: proposed
  tickets: []
---

## Need
- S1 | text: The user filters by access.
- S2 | text: The user sorts by distance.

## Criteria
- C1 | when: I tick the filter | then: I see step-free places | by: e2e | source: S1
- C2 | when: I sort | then: nearest first | by: test | source: S9
"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = pathlib.Path(self._tmp.name)
        (self.top / "wiki" / "search").mkdir(parents=True)
        self.file = self.top / "wiki" / "search" / "filter.md"
        self.file.write_text(self.ENTRY)
        self.wiki = pilot.Wiki(str(self.top / "wiki"))

    def git(self, *args):
        subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=self.top, check=True, capture_output=True)

    def test_each_sentence_lists_its_criteria_and_the_gaps_are_named(self):
        out = self.wiki.coverage("filter")
        self.assertEqual([c["id"] for c in out["sentences"][0]["criteria"]], ["C1"])
        self.assertEqual(out["uncovered"], ["S2"])
        self.assertEqual([c["id"] for c in out["orphans"]], ["C2"])
        self.assertEqual(self.wiki.coverage("search/filter.md")["entry"], "filter")
        self.assertNotIn("previous", out)
        with self.assertRaises(pilot.Refused):
            self.wiki.coverage("nope")

    def test_the_criteria_added_removed_and_changed_since_a_ref_are_listed(self):
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-qm", "i")
        self.file.write_text(self.ENTRY.replace("step-free places", "only step-free places").replace(
            "- C2 |", "- C3 | when: w | then: t | by: test | source: S2\n- C2x |"))
        out = self.wiki.coverage("filter", "HEAD")["previous"]
        self.assertEqual([c["id"] for c in out["added"]], ["C3", "C2x"])
        self.assertEqual([c["id"] for c in out["changed"]], ["C1"])
        self.assertEqual([c["id"] for c in out["removed"]], ["C2"])
        self.assertFalse(self.wiki.coverage("filter", "no-such-ref")["previous"]["exists"])


class WikiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name) / "wiki"
        self.root.mkdir()
        self.entry("search/search-filter.md", "specified", [12, 15], "Filter by accessibility",
                   "The user can filter results.", body="The user can filter results.")
        self.entry("search/search-sort.md", "implemented", [3], "Sort results", "Nearest place first.",
                   stamp=("2026-01-01T00:00:00Z", "abc123"))
        self.wiki = pilot.Wiki(str(self.root))
        self.wiki.reindex()

    def raw(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def entry(self, rel, status, tickets=(), title=None, description="A rule.", body="", stamp=None, okf=None, extra=""):
        okf = okf or pilot.WIKI_OKF_STATUS.get(status, "draft")
        lines = ["---", "type: Behavior", f"title: {title or rel}", f"description: {description}", f"status: {okf}"]
        if extra:
            lines.append(extra)
        if stamp:
            lines += ["verified:", "  by: process:pilot-wiki", f"  at: {stamp[0]}"]
        lines += ["pilot:", f"  status: {status}", "  tickets: [" + ", ".join(map(str, tickets)) + "]"]
        if stamp:
            lines.append(f"  verifiedCommit: {stamp[1]}")
        self.raw(rel, "\n".join(lines) + "\n---\n" + (("\n" + body + "\n") if body else ""))

    def text(self, rel):
        return (self.root / rel).read_text()

    def codes(self, report):
        return sorted(f["code"] for f in report["findings"])

    def lint(self, *issues):
        return without_legacy(self.wiki.lint(FakeGh(list(issues) or [issue(12), issue(15), issue(3)])))

    # ---- the YAML subset ---------------------------------------------------------------
    def test_frontmatter_subset_parses_scalars_lists_and_one_nested_block(self):
        got = pilot.parse_frontmatter('type: Behavior\n# a comment\ntitle: "A: quoted"\ntags: [a, "b, c", 3]\nok: true\nnone:\n'
                                      'pilot:\n  status: specified\n  tickets: [12, 15]\n'.replace("\\n", "\n"))
        self.assertEqual(got, {"type": "Behavior", "title": "A: quoted", "tags": ["a", "b, c", 3], "ok": True, "none": None,
                               "pilot": {"status": "specified", "tickets": [12, 15]}})

    def test_frontmatter_outside_the_subset_is_refused_not_misread(self):
        for block in ("verified:\n  - by: x\n    at: y", "a: {b: c", "a: 1\na: 2", "a:\n  b:\n    c: 1\n  d: 2",
                      "not a mapping", "title: \"unterminated"):
            with self.assertRaises(ValueError, msg=block):
                pilot.parse_frontmatter(block)

    def test_frontmatter_accepts_flow_mappings_and_inline_comments_as_valid_okf_has_them(self):
        got = pilot.parse_frontmatter('type: Metric  # a comment\ngenerated: { by: human:me, at: 2026-06-20T14:30:00Z }\n'
                                      'title: "Quoted" # trailing\ntags: [a, b]  # more\nempty: {}\nsingle: \'it\'\'s\'\n')
        self.assertEqual(got, {"type": "Metric", "generated": {"by": "human:me", "at": "2026-06-20T14:30:00Z"},
                               "title": "Quoted", "tags": ["a", "b"], "empty": {}, "single": "it's"})

    def test_dump_and_parse_round_trip_including_awkward_strings(self):
        data = {"type": "Behavior", "title": "Colon: inside", "description": "- starts with a dash", "n": "12", "t": "true", "e": "",
                "hash": "a #b", "list": [1, "x y"], "pilot": {"status": "specified", "tickets": []}}
        self.assertEqual(pilot.parse_frontmatter(pilot.dump_frontmatter(data).rstrip("\n")), data)

    def test_split_frontmatter_keeps_what_follows_the_closing_line(self):
        self.assertEqual(pilot.split_frontmatter("---\na: 1\n---\n\nBody\n"), ("a: 1", "\nBody\n"))
        self.assertEqual(pilot.split_frontmatter("no front\n"), (None, "no front\n"))
        self.assertEqual(pilot.split_frontmatter("---\nunclosed\n"), (None, "---\nunclosed\n"))

    # ---- reading -------------------------------------------------------------------------
    def test_index_lists_entries_with_their_description_and_status(self):
        out = self.wiki.index()
        self.assertEqual([e["id"] for e in out["entries"]], ["search-filter", "search-sort"])
        first, second = out["entries"]
        self.assertEqual((first["path"], first["status"], first["tickets"], first["description"]),
                         ("search/search-filter.md", "specified", [12, 15], "The user can filter results."))
        self.assertEqual((second["verifiedAt"], second["verifiedCommit"]), ("2026-01-01T00:00:00Z", "abc123"))
        self.assertEqual(out["problems"], 0)

    def test_index_filters_by_ticket(self):
        self.assertEqual([e["id"] for e in self.wiki.index(15)["entries"]], ["search-filter"])
        self.assertEqual(self.wiki.index(99)["entries"], [])

    def test_absent_wiki_is_refused_with_the_init_hint(self):
        with self.assertRaises(pilot.Refused) as caught:
            pilot.Wiki(str(self.root / "nope")).index()
        self.assertEqual(caught.exception.payload["reason"], "wiki-absent")

    def test_index_and_log_files_are_not_concepts(self):
        self.raw("search/log.md", "# Directory Update Log\n")
        self.assertEqual([e["id"] for e in self.wiki.index()["entries"]], ["search-filter", "search-sort"])

    def test_unreadable_entries_are_reported(self):
        self.raw("bad/no-front.md", "# just prose\n")
        self.raw("bad/list-of-maps.md", "---\ntype: Behavior\nverified:\n  - by: x\n    at: y\npilot:\n  status: proposed\n---\n")
        self.raw("bad/no-type.md", "---\ntitle: T\npilot:\n  status: proposed\n  tickets: [1]\n---\n")
        self.entry("bad/derived.md", "in-dev", [1])
        self.entry("bad/tickets.md", "proposed", [], okf="draft", extra="")
        self.raw("bad/tickets.md", "---\ntype: Behavior\ndescription: d\nstatus: draft\npilot:\n  status: proposed\n  tickets: [twelve]\n---\n")
        self.entry("bad/stamp.md", "implemented", [1])
        self.raw("bad/stamp.md", self.text("bad/stamp.md").replace("pilot:", "verified:\n  by: x\n  at: 2026-01-01T00:00:00Z\npilot:"))
        self.entry("bad/mismatch.md", "implemented", [1], okf="draft")
        self.entry("bad/nodesc.md", "proposed", [1], description="")
        self.raw("bad/nodesc.md", self.text("bad/nodesc.md").replace("description: \n", ""))
        self.entry("bad/UpperCase.md", "proposed", [1])
        self.raw("bad/pilot-string.md", "---\ntype: Behavior\npilot: yes\n---\n")
        report = self.lint(*[issue(n) for n in (1, 3, 12, 15)])
        for code in ("no-frontmatter", "bad-frontmatter", "missing-type", "bad-status", "bad-tickets", "partial-stamp",
                     "status-mismatch", "missing-description", "bad-id", "bad-pilot"):
            self.assertIn(code, self.codes(report))
        self.assertIn("derived", next(f for f in report["findings"] if f["code"] == "bad-status")["message"])

    def test_valid_okf_the_script_cannot_read_is_tolerated_in_a_concept_it_does_not_manage(self):
        self.raw("search/sources.md", "---\ntype: Reference\nsources:\n  - resource: https://example.com\n    id: a\n---\n\nText.\n")
        self.wiki.reindex()
        self.assertEqual(self.lint()["findings"], [])
        self.assertEqual(self.wiki.index()["problems"], 0)
        self.assertIn("[sources](sources.md)", self.text("search/index.md"))

    def test_an_absent_okf_status_means_stable(self):
        self.entry("search/no-status.md", "implemented", [3], "No status", "d")
        self.raw("search/no-status.md", self.text("search/no-status.md").replace("status: stable\n", ""))
        self.wiki.reindex()
        self.assertEqual(self.lint()["findings"], [])
        self.entry("search/spec-no-status.md", "specified", [12], "Spec", "d")
        self.raw("search/spec-no-status.md", self.text("search/spec-no-status.md").replace("status: draft\n", ""))
        self.wiki.reindex()
        self.assertEqual([f["code"] for f in self.lint()["findings"]], ["status-mismatch"])

    def test_a_concept_pilot_does_not_manage_is_indexed_and_never_checked(self):
        self.raw("search/glossary.md", "---\ntype: Reference\ntitle: Glossary\ndescription: Words.\n---\n\nText.\n")
        self.wiki.reindex()
        self.assertEqual(self.lint()["findings"], [])
        self.assertIn("[Glossary](glossary.md) - Words.", self.text("search/index.md"))
        self.assertEqual(self.wiki.snapshot(FakeGh([issue(12), issue(15), issue(3)]))["total"], 2)
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.set("glossary", status="proposed")
        self.assertEqual(caught.exception.payload["reason"], "not-a-pilot-entry")

    # ---- indexes --------------------------------------------------------------------------
    def test_reindex_writes_one_index_per_folder_and_the_root_carries_the_okf_version(self):
        self.assertEqual(self.text("index.md"), '---\nokf_version: "0.2"\n---\n# Wiki\n\n* [search](search/) - 2 entries\n')
        self.assertEqual(self.text("search/index.md"),
                         "# search\n\n* [Filter by accessibility](search-filter.md) - The user can filter results.\n"
                         "* [Sort results](search-sort.md) - Nearest place first.\n")
        self.assertEqual(self.wiki.reindex(), [])

    def test_a_stale_or_missing_index_is_a_lint_finding_that_reindex_fixes(self):
        (self.root / "search/index.md").write_text("# search\n")
        (self.root / "index.md").unlink()
        report = self.lint()
        self.assertEqual(self.codes(report), ["stale-index", "stale-index"])
        self.wiki.reindex()
        self.assertEqual(self.lint()["findings"], [])

    # ---- writing --------------------------------------------------------------------------
    def test_set_rewrites_only_the_frontmatter_and_keeps_unknown_keys_and_the_body(self):
        self.entry("search/with-extra.md", "specified", [20], "Extra", "Has extras.", body="Body stays\n\nexactly.", extra="custom: keep me")
        before = self.text("search/with-extra.md")
        out = self.wiki.set("with-extra", status="implemented", add=[21], remove=[20])
        self.assertEqual((out["status"], out["tickets"]), ("implemented", [21]))
        after = self.text("search/with-extra.md")
        self.assertEqual(after.split("---\n", 2)[2], before.split("---\n", 2)[2])
        self.assertIn("custom: keep me", after)
        self.assertIn("status: stable", after)
        self.assertEqual(pilot.parse_frontmatter(pilot.split_frontmatter(after)[0])["pilot"]["tickets"], [21])

    def test_set_stamp_records_time_and_commit_and_clear_stamp_forgets_them(self):
        out = self.wiki.set("search-sort", stamp="deadbeef")
        self.assertEqual(out["verifiedCommit"], "deadbeef")
        self.assertRegex(out["verifiedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIn("by: process:pilot-wiki", self.text("search/search-sort.md"))
        out = self.wiki.set("search-sort", status="specified", clear_stamp=True)
        self.assertEqual((out["verifiedAt"], out["verifiedCommit"]), ("", ""))
        self.assertNotIn("verified", self.text("search/search-sort.md"))
        self.assertEqual(self.wiki.index()["problems"], 0)

    def test_set_updates_title_and_description_and_the_index_follows(self):
        self.wiki.set("search-filter", title="Filter places", description="New one-liner.")
        self.assertIn("* [Filter places](search-filter.md) - New one-liner.", self.text("search/index.md"))

    def test_set_refuses_a_derived_status_an_unknown_entry_and_an_unreadable_file(self):
        for derived in ("in-dev", "verified"):
            with self.assertRaises(pilot.Refused) as caught:
                self.wiki.set("search-filter", status=derived)
            self.assertEqual(caught.exception.payload["reason"], "bad-status")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.set("nope", status="proposed")
        self.assertEqual(caught.exception.payload["reason"], "entry-not-found")
        self.raw("search/broken.md", "---\ntype: Behavior\nverified:\n  - by: x\n    at: y\n---\n")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.set("broken", status="proposed")
        self.assertEqual(caught.exception.payload["reason"], "unreadable-frontmatter")
        self.assertIn("- by: x", self.text("search/broken.md"))

    def test_add_creates_the_file_the_body_and_the_indexes(self):
        self.wiki.add("flows/booking-start.md", "Start a booking", "A booking starts from a place.", "proposed", [7], "Body text.")
        self.assertEqual(self.text("flows/booking-start.md"),
                         "---\ntype: Behavior\ntitle: Start a booking\ndescription: A booking starts from a place.\nstatus: draft\n"
                         "pilot:\n  status: proposed\n  tickets: [7]\n---\n\nBody text.\n")
        self.assertIn("[flows](flows/)", self.text("index.md"))
        self.assertIn("[Start a booking](booking-start.md)", self.text("flows/index.md"))
        self.assertEqual(self.wiki.index()["problems"], 0)
        self.assertEqual(self.lint(issue(7), issue(12), issue(15), issue(3))["findings"], [])

    def test_add_refuses_duplicates_and_bad_input(self):
        for args, reason in ((("other/search-sort.md", "T", "d", "proposed"), "duplicate-id"),
                             (("x/Bad_Id.md", "T", "d", "proposed"), "bad-path"),
                             (("x/ok-id.txt", "T", "d", "proposed"), "bad-path"),
                             (("../x/ok-id.md", "T", "d", "proposed"), "bad-path"),
                             (("x/index.md", "T", "d", "proposed"), "bad-path"),
                             (("x/ok-id.md", "T", "d", "in-dev"), "bad-status"),
                             (("x/ok-id.md", "", "d", "proposed"), "title-and-description-required"),
                             (("x/ok-id.md", "T", " ", "proposed"), "title-and-description-required")):
            with self.assertRaises(pilot.Refused) as caught:
                self.wiki.add(*args)
            self.assertEqual(caught.exception.payload["reason"], reason, args)

    def test_remove_deletes_an_entry_of_any_status_and_its_empty_folder(self):
        self.wiki.add("tmp/one.md", "One", "d", "proposed", [7])
        self.wiki.remove("one")
        self.assertFalse((self.root / "tmp").exists())
        self.assertNotIn("tmp", self.text("index.md"))
        self.wiki.remove("search-sort")  # implemented: a retired entry is deleted, not kept
        self.assertFalse((self.root / "search" / "search-sort.md").exists())

    def test_remove_is_refused_while_another_entry_cites_it_and_for_the_vision(self):
        self.wiki.add("search/by-name.md", "By name", "d", "proposed", [9], body="See [filter](search-filter.md).")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.remove("search-filter")
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["citedBy"]), ("cited", ["by-name"]))
        self.wiki.remove("by-name")
        self.wiki.remove("search-filter")
        self.wiki.add("product/vision.md", "Vision", "What it is.", typ="Vision", body="Why.")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.remove("vision")
        self.assertEqual(caught.exception.payload["reason"], "vision-never-removed")

    def test_a_persona_a_flow_names_is_not_removed(self):
        self.wiki.add("persona/marie.md", "Marie", "A user.", typ="Persona", body="Low vision.")
        self.wiki.add("user-flow/find.md", "Find", "Search.", "implemented", typ="UserFlow", body="Personas: marie")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.remove("marie")
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["citedBy"]), ("cited", ["find"]))

    def test_a_vision_and_a_persona_carry_no_status(self):
        for args in (("product/vision.md", "V", "d", "implemented"), ("persona/p.md", "P", "d", "implemented")):
            with self.assertRaises(pilot.Refused) as caught:
                self.wiki.add(*args, typ="Vision" if "vision" in args[0] else "Persona")
            self.assertEqual(caught.exception.payload["reason"], "status-not-allowed")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.add("persona/q.md", "Q", "d", "proposed", typ="Persona")
        self.assertEqual(caught.exception.payload["reason"], "status-not-allowed")

    def test_a_stamp_says_who_verified_and_only_a_known_verifier_is_accepted(self):
        self.wiki.set("search-sort", stamp="abc", by="process:pilot-qa")
        self.assertIn("by: process:pilot-qa", self.text("search/search-sort.md"))
        rows = {r["id"]: r for r in self.wiki.snapshot(FakeGh([]))["entries"]}
        self.assertEqual(rows["search-sort"]["verifiedBy"], "process:pilot-qa")
        self.assertEqual(rows["search-filter"]["verifiedBy"], "")
        self.wiki.set("search-sort", stamp="def")
        self.assertIn("by: process:pilot-wiki", self.text("search/search-sort.md"))
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.set("search-sort", stamp="ghi", by="somebody")
        self.assertEqual(caught.exception.payload["reason"], "bad-verifier")
        parse = pilot.build_parser().parse_args
        self.assertEqual(parse(["wiki", "set", "x", "--stamp", "abc", "--by", "process:pilot-dev"]).by, "process:pilot-dev")

    def test_a_stamp_is_written_only_on_an_implemented_entry_that_code_verifies(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.set("search-filter", stamp="abc")  # specified
        self.assertEqual(caught.exception.payload["reason"], "stamp-needs-status")
        self.wiki.set("search-filter", status="implemented", stamp="abc")
        self.wiki.add("user-flow/f.md", "F", "d", "implemented", typ="UserFlow")
        with self.assertRaises(pilot.Refused) as caught:
            self.wiki.set("f", stamp="abc")
        self.assertEqual(caught.exception.payload["reason"], "never-stamped")

    def test_there_is_no_deprecated_status_any_more(self):
        self.entry("search/old.md", "implemented", [3])
        old = self.root / "search" / "old.md"
        old.write_text(old.read_text().replace("status: implemented", "status: deprecated").replace("status: stable", "status: deprecated"))
        self.wiki.reindex()
        report = self.lint(issue(3, ["status:done"], state="closed"), issue(12, ["status:building"]), issue(15, ["status:forming"]))
        self.assertIn("bad-status", self.codes(report))
        self.assertFalse(report["ok"])
        for call in (lambda: self.wiki.set("search-filter", status="deprecated"),
                     lambda: self.wiki.add("search/new.md", "N", "d", "deprecated")):
            with self.assertRaises(pilot.Refused) as caught:
                call()
            self.assertEqual(caught.exception.payload["reason"], "bad-status")
        self.assertNotIn("deprecated", pilot.WIKI_STATUSES + pilot.ARCH_STATUSES)

    # ---- derived status ---------------------------------------------------------------------
    def derived(self, entry_id, *issues):
        return self.wiki.status(FakeGh(list(issues)), [entry_id])["entries"][0]

    def test_derived_status_is_the_most_advanced_open_ticket(self):
        self.assertEqual(self.derived("search-filter", issue(12, ["status:building"]), issue(15, ["status:forming"]))["derived"], "in-dev")
        self.assertEqual(self.derived("search-filter", issue(12, ["status:building"]), issue(15, ["status:reviewing"]))["derived"], "in-review")
        self.assertEqual(self.derived("search-filter", issue(12, ["status:reviewing"]), issue(15, ["status:forming"]))["derived"], "in-review")
        out = self.derived("search-filter", issue(12, ["status:merged"]), issue(15, ["status:reviewing"]))
        self.assertEqual((out["derived"], out["display"]), ("in-qa", "specified · in-qa"))
        self.assertEqual(self.derived("search-filter", issue(12, ["status:forming"]), issue(15, ["status:forming"]))["derived"], "")

    def test_verified_needs_an_implemented_stamped_entry_and_a_done_feature_story(self):
        done = issue(3, ["type:feature", "level:story", "status:done"], state="closed")
        self.assertEqual(self.derived("search-sort", done)["display"], "implemented · verified")
        for labels in (["type:tech", "level:story", "status:done"], ["type:feature", "level:task", "status:done"]):
            self.assertEqual(self.derived("search-sort", issue(3, labels, state="closed"))["derived"], "")

    def test_verified_also_needs_a_lint_stamp(self):
        done = issue(12, ["type:feature", "level:story", "status:done"], state="closed")
        self.wiki.set("search-filter", status="implemented")
        self.assertEqual(self.derived("search-filter", done, issue(15, state="closed"))["derived"], "")
        self.wiki.set("search-filter", stamp="abc123")
        self.assertEqual(self.derived("search-filter", done, issue(15, state="closed"))["derived"], "verified")

    def test_derived_tickets_carry_their_level_and_a_missing_ticket_is_not_fatal(self):
        out = self.derived("search-filter", issue(12, ["level:task", "status:building"]), issue(15, ["level:story", "status:planned"]))
        self.assertEqual([t["level"] for t in out["tickets"]], ["task", "story"])
        self.assertEqual(self.derived("search-sort")["tickets"], [{"number": 3, "missing": True}])

    def test_show_returns_the_text_and_the_overlay(self):
        out = self.wiki.show("search-filter", FakeGh([issue(12, ["status:building"]), issue(15)]))
        self.assertEqual((out["text"], out["derived"]["display"]), ("The user can filter results.", "specified · in-dev"))

    # ---- lint -------------------------------------------------------------------------------
    def test_lint_is_clean_on_a_coherent_wiki(self):
        report = self.lint(issue(12, ["status:building"]), issue(15, ["status:forming"]), issue(3, ["status:done"], state="closed"))
        self.assertEqual(report, {"ok": True, "entries": 2, "findings": []})

    def test_a_vision_entry_needs_no_ticket_and_lints_clean(self):
        self.wiki.add("product/vision.md", "Vision", "What the product is, for whom and by which principles.",
                      body="A travel assistant for people with disabilities.", typ="Vision")
        self.assertIn("type: Vision", self.text("product/vision.md"))
        report = self.lint(issue(12, ["status:building"]), issue(15, ["status:forming"]), issue(3, ["status:done"], state="closed"))
        self.assertEqual(report, {"ok": True, "entries": 3, "findings": []})

    def test_lint_flags_duplicates_orphaned_promises_and_reopened_work(self):
        self.entry("elsewhere/search-sort.md", "proposed", [])
        self.wiki.reindex()
        report = self.lint(issue(12, state="closed"), issue(15, state="closed"), issue(3, ["status:forming"]))
        self.assertEqual(self.codes(report), sorted(
            ["duplicate-id", "duplicate-id", "no-ticket", "orphaned-promise", "implemented-but-reopened"]))

    def test_lint_flags_an_unknown_ticket_and_spares_an_open_pr(self):
        self.assertEqual(self.codes(self.lint(issue(3, ["status:done"], state="closed"), issue(12, ["status:forming"]))), ["unknown-ticket"])
        self.assertEqual(self.lint(issue(12), issue(15), issue(3, ["status:reviewing"]))["findings"], [])

    # ---- snapshot -----------------------------------------------------------------------------
    def test_snapshot_carries_entries_derived_status_and_text(self):
        gh = FakeGh([issue(12, ["status:building"]), issue(15, ["status:forming"]), issue(3, ["status:done"], state="closed")])
        doc = self.wiki.snapshot(gh)
        self.assertEqual((doc["kind"], doc["repo"], doc["total"], doc["truncated"]), ("wiki", "o/r", 2, False))
        first, second = doc["entries"]
        self.assertEqual((first["id"], first["path"], first["display"], first["tickets"], first["description"]),
                         ("search-filter", "search/search-filter.md", "specified · in-dev", [12, 15], "The user can filter results."))
        self.assertEqual(first["text"], "The user can filter results.")
        self.assertEqual(first["type"], "Behavior")  # the dashboard tells persona and user-flow entries apart by it
        self.assertEqual((second["id"], second["verifiedAt"], second["text"]), ("search-sort", "2026-01-01T00:00:00Z", ""))

    def test_snapshot_shortens_then_drops_text_to_fit_a_database_document(self):
        for i in range(250):
            self.entry(f"big/e{i}.md", "implemented", [], f"E{i}", "d", body="x" * 1500)
        doc = self.wiki.snapshot(FakeGh([issue(12), issue(15), issue(3)]))
        self.assertTrue(doc["truncated"])
        self.assertLessEqual(len(json.dumps(doc, ensure_ascii=False).encode("utf-8")), pilot.WIKI_SNAPSHOT_MAX_BYTES)
        self.assertEqual(doc["total"], 252)

    # ---- migration from the earlier page format -------------------------------------------------
    OLD = ("# Search\n\nIntro prose.\n\n## Filter by accessibility {#search-filter}\n"
           "<!-- wiki: status=specified tickets=#12,#15 verifiedAt= verifiedCommit= -->\n\nThe user can filter results. More text.\n\n"
           "## A plain section\n\nNot an entry.\n\n## Sort results {#search-sort}\n"
           "<!-- wiki: status=implemented tickets=#3 verifiedAt=2026-01-01T00:00:00Z verifiedCommit=abc123 -->\n\nNearest first.\n"
           "\n## Odd {#odd}\n<!-- wiki: status=in-dev tickets=#1 verifiedAt= verifiedCommit= -->\n")

    def test_migrate_converts_old_pages_into_okf_files(self):
        legacy = pathlib.Path(self._tmp.name) / "old"
        (legacy / "search").mkdir(parents=True)
        (legacy / "search/matching.md").write_text(self.OLD)
        (legacy / "README.md").write_text("# Wiki\n\nIntro.\n")
        out = pilot.Wiki(str(legacy)).migrate()
        self.assertEqual(sorted(out["created"]), ["search/search-filter.md", "search/search-sort.md"])
        self.assertEqual(sorted(out["removed"]), ["README.md", "search/matching.md"])
        self.assertEqual(len(out["skipped"]), 1)
        self.assertIn("odd", out["skipped"][0])
        text = (legacy / "search/search-sort.md").read_text()
        fm = pilot.parse_frontmatter(pilot.split_frontmatter(text)[0])
        self.assertEqual((fm["status"], fm["pilot"], fm["verified"]["at"], fm["description"]),
                         ("stable", {"status": "implemented", "tickets": [3], "verifiedCommit": "abc123"}, "2026-01-01T00:00:00Z", "Nearest first."))
        self.assertEqual(pilot.parse_frontmatter(pilot.split_frontmatter((legacy / "search/search-filter.md").read_text())[0])["description"],
                         "The user can filter results.")
        self.assertTrue((legacy / "index.md").exists() and (legacy / "search/index.md").exists())
        self.assertFalse((legacy / "search/matching.md").exists())
        self.assertEqual(pilot.Wiki(str(legacy)).migrate()["created"], [])

    # ---- the command line ------------------------------------------------------------------------
    def test_offline_commands_need_no_repository(self):
        parser = pilot.build_parser()
        for argv, needs in ((["wiki", "index"], False), (["wiki", "reindex"], False), (["wiki", "migrate"], False),
                            (["wiki", "remove", "x"], False), (["wiki", "add", "a/b.md", "--title", "T", "--description", "d", "--status", "proposed"], False),
                            (["wiki", "set", "x", "--stamp", "c"], False), (["wiki", "lint"], True), (["wiki", "show", "x"], True),
                            (["wiki", "status"], True), (["wiki", "snapshot"], True), (["pool", "build"], True)):
            self.assertEqual(pilot.needs_github(parser.parse_args(argv)), needs, argv)

    def test_repo_flag_is_accepted_after_a_wiki_subcommand(self):
        self.assertEqual(pilot.build_parser().parse_args(["wiki", "lint", "--repo", "o/r"]).repo, "o/r")

    def test_main_runs_index_without_a_repo_and_an_absent_wiki_exits_1(self):
        def call(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = pilot.main(list(argv))
            return code, json.loads(out.getvalue())
        code, doc = call("wiki", "--dir", str(self.root), "index")
        self.assertEqual((code, len(doc["entries"]), "repo" in doc), (0, 2, False))
        code, doc = call("wiki", "--dir", str(self.root / "missing"), "index")
        self.assertEqual((code, doc["reason"]), (1, "wiki-absent"))


class SnapshotModulesTests(unittest.TestCase):
    """The snapshot document carries the project's modules, so the dashboard's tabs can follow them."""

    def snapshot_in(self, state):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            os.chdir(tmp)
            try:
                if state is not None:
                    os.makedirs(".pilot")
                    pathlib.Path(".pilot/state.json").write_text(json.dumps(state))
                return pilot.Machine(FakeGh([issue(1, ["status:forming"])])).snapshot()
            finally:
                os.chdir(old)

    def test_the_modules_field_is_copied_into_the_snapshot(self):
        doc = self.snapshot_in({"projectName": "p", "modules": {"wiki": True, "design": False}})
        self.assertEqual(doc["modules"], {"wiki": True, "design": False})

    def test_the_snapshot_carries_the_project_language_english_by_default(self):
        self.assertEqual(self.snapshot_in({"projectName": "p", "language": "fr"})["language"], "fr")
        self.assertEqual(self.snapshot_in({"projectName": "p"})["language"], "en")

    def test_the_snapshot_carries_the_steps_of_every_workflow_within_the_size_limit(self):
        doc = self.snapshot_in({"projectName": "p"})
        wfs = pilot.load_workflows()
        steps = doc["workflowSteps"]
        self.assertEqual(sorted(steps), sorted(wfs))
        self.assertEqual([x["id"] for x in steps["express"]], [x["id"] for x in wfs["express"]["steps"]])  # the expanded steps
        self.assertEqual(steps["plan"][2], {"id": "audit", "kind": "agent", "agents": ["architect", "techlead"], "title": "Auditor"})
        for rows in steps.values():
            for x in rows:
                self.assertLessEqual({"id", "kind", "agents", "title"}, set(x))
                self.assertLessEqual(set(x), {"id", "kind", "agents", "title", "ask"})
                self.assertLessEqual(len(x["title"]), 36)
        self.assertLess(len(json.dumps(steps, ensure_ascii=False).encode()), pilot.SNAPSHOT_MAX_BYTES // 8)

    def test_the_snapshot_flags_the_workflows_built_on_a_pattern(self):
        doc = self.snapshot_in({"projectName": "p"})
        raw, patterns = pilot.load_raw()
        want = {wid: data["pattern"] for wid, data in raw.items() if data.get("pattern")}
        self.assertEqual(doc["workflowPatterns"], want)
        self.assertEqual(sorted(want), ["design-system", "express", "functional-frame", "need", "persona", "proto", "technical-frame", "user-flow"])
        self.assertEqual(set(want.values()), set(patterns))
        for wid in ("plan", "build", "accept", "report"):
            self.assertNotIn(wid, doc["workflowPatterns"])
        self.assertEqual(pilot.load_workflows()["need"]["built_on"], "document")  # the expanded form keeps the pattern's name
        self.assertNotIn("built_on", pilot.load_workflows()["build"])

    def test_a_state_without_the_field_or_without_a_state_adds_nothing(self):
        self.assertNotIn("modules", self.snapshot_in({"projectName": "p"}))
        self.assertNotIn("modules", self.snapshot_in(None))


class ArchitectureTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name) / "architecture"
        self.root.mkdir()
        self.arch = pilot.Architecture(str(self.root))

    def add(self, rel, status, **kw):
        return self.arch.add(rel, kw.get("title", rel), kw.get("description", "A rule."), status, [], "")

    def text(self, rel):
        return (self.root / rel).read_text()

    def codes(self):
        return sorted(f["code"] for f in without_legacy(self.arch.lint())["findings"])

    def test_type_follows_the_folder_and_status_maps_to_okf(self):
        self.add("adr/0001-a.md", "accepted")
        self.add("overview.md", "accepted")
        self.add("guidelines/testing.md", "proposed")
        self.assertIn("type: ADR", self.text("adr/0001-a.md"))
        self.assertIn("status: stable", self.text("adr/0001-a.md"))
        self.assertIn("type: Architecture", self.text("overview.md"))
        self.assertIn("type: Guideline", self.text("guidelines/testing.md"))
        self.assertIn("status: draft", self.text("guidelines/testing.md"))

    def test_root_index_is_titled_and_versioned(self):
        self.add("overview.md", "accepted")
        index = self.text("index.md")
        self.assertIn('okf_version: "0.2"', index)
        self.assertIn("# Architecture", index)

    def test_verify_stamps_an_accepted_guideline_or_adr_and_refuses_one_not_in_force(self):
        self.add("guidelines/layering.md", "accepted")
        self.add("adr/0001-a.md", "accepted")
        self.add("guidelines/draft.md", "proposed")
        self.add("adr/0002-b.md", "accepted")
        self.arch.set("layering", stamp="abc1234")
        before = self.text("adr/0001-a.md").split("---", 2)[2]
        self.arch.set("0001-a", stamp="abc1234")
        self.assertEqual(self.text("adr/0001-a.md").split("---", 2)[2], before)  # a stamp never edits the decision
        rows = {r["id"]: r for r in self.arch.snapshot("o/r")["entries"]}
        self.assertTrue(rows["layering"]["verifiedAt"] and rows["0001-a"]["verifiedAt"])  # what the cockpit's chip reads
        self.assertEqual(self.arch.show("layering")["verifiedCommit"], "abc1234")
        self.assertEqual(self.arch.show("0001-a")["verifiedCommit"], "abc1234")
        with self.assertRaises(pilot.Refused):
            self.arch.set("draft", stamp="abc1234")
        self.arch.supersede("0002-b", "0001-a")
        with self.assertRaises(pilot.Refused):
            self.arch.set("0001-a", stamp="def5678")

    def test_accepting_a_proposed_entry_puts_it_in_force_and_lints_clean(self):
        self.add("adr/0001-a.md", "proposed")
        self.add("guidelines/layering.md", "proposed")
        self.assertEqual([e["id"] for e in self.arch.index(active=True)["entries"]], [])
        self.arch.set("0001-a", status="accepted")
        self.arch.set("layering", status="accepted")
        self.assertEqual(sorted(e["id"] for e in self.arch.index(active=True)["entries"]), ["0001-a", "layering"])
        self.assertEqual(self.codes(), [])

    def test_supersede_links_both_ways_and_lints_clean(self):
        self.add("adr/0001-a.md", "accepted")
        self.add("adr/0002-b.md", "proposed")
        self.assertEqual(self.arch.supersede("0002-b", "0001-a")["supersedes"], "0001-a")
        old = self.text("adr/0001-a.md")
        self.assertIn("status: deprecated", old)
        self.assertIn("supersededBy: 0002-b", old)
        self.assertIn("supersedes: 0001-a", self.text("adr/0002-b.md"))
        self.assertEqual(self.arch.show("0001-a")["supersededBy"], "0002-b")
        self.assertEqual(self.codes(), [])

    def test_supersede_refuses_a_non_accepted_target_and_itself(self):
        self.add("adr/0001-a.md", "proposed")
        self.add("adr/0002-b.md", "proposed")
        with self.assertRaises(pilot.Refused) as ctx:
            self.arch.supersede("0002-b", "0001-a")
        self.assertEqual(ctx.exception.payload["reason"], "not-accepted")
        with self.assertRaises(pilot.Refused):
            self.arch.supersede("0001-a", "0001-a")

    def test_lint_flags_a_superseded_entry_without_successor(self):
        self.add("adr/0001-a.md", "superseded")
        self.assertIn("missing-supersededBy", self.codes())

    def test_remove_only_proposed(self):
        self.add("adr/0001-a.md", "accepted")
        self.add("adr/0002-b.md", "proposed")
        with self.assertRaises(pilot.Refused):
            self.arch.remove("0001-a")
        self.assertTrue(self.arch.remove("0002-b")["ok"])
        self.assertFalse((self.root / "adr/0002-b.md").exists())

    def test_a_runbook_is_an_entry_read_on_demand_never_carried_in_a_prompt(self):
        self.add("guidelines/layering.md", "accepted")
        self.add("runbooks/deploy.md", "accepted", description="How a release goes out.")
        self.add("apps/web/runbooks/provision.md", "accepted", description="How the web app is provisioned.")
        self.assertIn("type: Runbook", self.text("runbooks/deploy.md"))
        self.assertIn("type: Runbook", self.text("apps/web/runbooks/provision.md"))
        everything = [e["id"] for e in self.arch.index()["entries"]]
        in_force = [e["id"] for e in self.arch.index(active=True)["entries"]]
        self.assertEqual(sorted(everything), ["deploy", "layering", "provision"])
        self.assertEqual(in_force, ["layering"])  # what a phase prompt carries leaves runbooks out
        self.assertIn("deploy", [e["id"] for e in self.arch.search("release")["results"]])  # but they are found on demand
        self.assertEqual(self.codes(), [])
        self.assertEqual(self.arch.snapshot("o/r")["total"], 3)
        outline = self.arch.outline("", active=True)
        self.assertNotIn("runbooks", [f["path"].strip("/") for f in outline.get("folders", [])])

    def test_a_reference_entry_is_carried_in_force_and_stamped_against_the_code(self):
        self.add("guidelines/layering.md", "accepted")
        self.add("reference/data-model.md", "accepted", description="The tables and their relations.")
        self.add("apps/web/reference/stack.md", "accepted", description="Framework and versions of the web app.")
        self.assertIn("type: Reference", self.text("reference/data-model.md"))
        self.assertIn("type: Reference", self.text("apps/web/reference/stack.md"))
        in_force = sorted(e["id"] for e in self.arch.index(active=True)["entries"])
        self.assertEqual(in_force, ["data-model", "layering", "stack"])  # unlike a runbook, a phase prompt lists it
        self.arch.set("data-model", stamp="abc1234")
        shown = self.arch.show("data-model")
        self.assertTrue(shown["verifiedAt"])
        self.assertEqual(shown["verifiedCommit"], "abc1234")
        rows = {r["id"]: r for r in self.arch.snapshot("o/r")["entries"]}
        self.assertTrue(rows["data-model"]["verifiedAt"])
        self.assertEqual(rows["layering"]["verifiedAt"], "")
        self.assertEqual(self.codes(), [])

    def test_add_refuses_a_path_outside_the_layout(self):
        for bad in ("notes.md", "wiki/x.md", "adr/sub/x.md"):
            with self.assertRaises(pilot.Refused) as ctx:
                self.add(bad, "accepted")
            self.assertEqual(ctx.exception.payload["reason"], "bad-path")

    def test_active_index_drops_history_and_stays_short(self):
        self.add("adr/0001-a.md", "accepted")
        self.add("adr/0002-b.md", "proposed")
        self.arch.supersede("0002-b", "0001-a")
        self.add("guidelines/layering.md", "accepted", description="Domain never imports adapters.")
        rows = self.arch.index(active=True)["entries"]
        self.assertEqual(sorted(r["id"] for r in rows), ["layering"])
        self.assertTrue(all(set(r) == {"id", "path", "description", "status"} for r in rows))
        self.assertEqual(len(self.arch.index()["entries"]), 3)

    def test_remove_deletes_what_is_not_history_and_refuses_the_rest(self):
        self.add("adr/0001-a.md", "accepted")
        self.add("adr/0002-b.md", "proposed")
        self.add("adr/0003-c.md", "proposed")
        self.add("guidelines/layering.md", "accepted", description="Domain never imports adapters.")
        self.add("overview.md", "accepted", description="The apps.")
        self.arch.supersede("0002-b", "0001-a")
        for entry, reason in (("0001-a", "superseded-is-history"), ("overview", "overview-never-removed")):
            with self.assertRaises(pilot.Refused) as caught:
                self.arch.remove(entry)
            self.assertEqual(caught.exception.payload["reason"], reason)
        self.arch.set("0003-c", status="accepted")
        with self.assertRaises(pilot.Refused) as caught:
            self.arch.remove("0003-c")  # an accepted ADR is retired by a new one that supersedes it
        self.assertEqual(caught.exception.payload["reason"], "accepted-adr")
        self.arch.remove("layering")
        self.assertFalse((self.root / "guidelines" / "layering.md").exists())

    def test_a_proposed_entry_is_not_in_force_so_a_phase_prompt_does_not_carry_it(self):
        self.add("guidelines/layering.md", "accepted", description="Domain never imports adapters.")
        self.add("guidelines/draft.md", "proposed", description="A rule nobody accepted yet.")
        self.add("adr/0001-x.md", "proposed", description="A decision still to take.")
        self.assertEqual([r["id"] for r in self.arch.index(active=True)["entries"]], ["layering"])
        self.assertEqual(sorted(r["id"] for r in self.arch.index()["entries"]), ["0001-x", "draft", "layering"])
        self.assertIn("draft", [e["id"] for e in self.arch.search("nobody")["results"]])  # still found on demand
        self.assertEqual(self.arch.show("draft")["status"], "proposed")

    def test_a_provisional_adr_is_valid_draft_and_not_in_force(self):
        self.add("adr/0001-x.md", "provisional")
        self.add("guidelines/layering.md", "accepted")
        self.assertEqual(self.codes(), [])
        self.assertEqual([r["id"] for r in self.arch.index(active=True)["entries"]], ["layering"])
        self.assertEqual(self.arch.show("0001-x")["status"], "provisional")

    def test_active_index_grows_one_row_per_entry_without_bodies(self):
        for n in range(30):
            self.arch.add("guidelines/rule-%02d.md" % n, "T", "One rule.", "accepted", [], "B" * 2000)
        out = json.dumps(self.arch.index(active=True))
        self.assertNotIn("BBBB", out)
        self.assertLess(len(out), 30 * 200)

    def test_snapshot_carries_links_and_needs_no_github(self):
        self.add("adr/0001-a.md", "accepted")
        self.add("adr/0002-b.md", "proposed")
        self.arch.supersede("0002-b", "0001-a")
        doc = self.arch.snapshot("o/r")
        rows = {r["id"]: r for r in doc["entries"]}
        self.assertEqual((doc["kind"], doc["repo"], doc["total"]), ("architecture", "o/r", 2))
        self.assertEqual((rows["0001-a"]["status"], rows["0001-a"]["supersededBy"], rows["0002-b"]["supersedes"]),
                         ("superseded", "0002-b", "0001-a"))
        args = pilot.build_parser().parse_args(["arch", "snapshot"])
        self.assertFalse(pilot.needs_github(args))

    def test_a_monorepo_keeps_each_app_in_its_own_subfolder(self):
        self.add("overview.md", "accepted")
        self.add("guidelines/layering.md", "accepted")
        self.add("apps/web/web-overview.md", "accepted")
        self.add("apps/web/guidelines/a11y.md", "accepted")
        self.add("apps/api/guidelines/pagination.md", "accepted")
        self.add("apps/api/adr/0003-store.md", "accepted")
        self.assertIn("type: Architecture", self.text("apps/web/web-overview.md"))
        self.assertIn("type: ADR", self.text("apps/api/adr/0003-store.md"))
        self.assertIn("type: Guideline", self.text("apps/web/guidelines/a11y.md"))
        for bad in ("apps/web/overview.md", "apps/web/notes.md", "apps/Web/guidelines/x.md", "apps/web/deep/guidelines/x.md",
                    "apps/web/guidelines/sub/x.md", "apps/guidelines/x.md"):
            with self.assertRaises(pilot.Refused, msg=bad):
                self.add(bad, "accepted")

    def test_an_app_view_is_the_transversal_entries_plus_that_apps(self):
        for rel in ("overview.md", "guidelines/layering.md", "apps/web/guidelines/a11y.md", "apps/api/guidelines/pagination.md"):
            self.add(rel, "accepted")
        ids = lambda **kw: sorted(r["id"] for r in self.arch.index(active=True, **kw)["entries"])
        self.assertEqual(ids(), ["a11y", "layering", "overview", "pagination"])
        self.assertEqual(ids(app="web"), ["a11y", "layering", "overview"])
        self.assertEqual(ids(app="api"), ["layering", "overview", "pagination"])
        self.assertEqual([r["id"] for r in self.arch.search("pagination", app="web")["results"]], [])
        self.assertEqual([r["id"] for r in self.arch.search("pagination", app="api")["results"]], ["pagination"])
        outline = self.arch.outline("", app="web")
        self.assertEqual([(f["path"], f["entries"]) for f in outline["folders"]], [("apps", 1), ("guidelines", 1)])
        self.assertEqual([f["path"] for f in self.arch.outline("apps", app="web")["folders"]], ["apps/web"])

    def test_adr_numbers_run_across_the_whole_bundle(self):
        self.assertEqual(self.arch.next_number()["next"], "0001")
        self.add("adr/0001-a.md", "accepted")
        self.add("apps/api/adr/0004-b.md", "accepted")
        self.assertEqual(self.arch.next_number()["next"], "0005")

    def test_the_same_id_in_two_places_is_refused_and_found_by_lint(self):
        self.add("guidelines/testing.md", "accepted")
        with self.assertRaises(pilot.Refused) as ctx:
            self.add("apps/web/guidelines/testing.md", "accepted")
        self.assertEqual(ctx.exception.payload["reason"], "duplicate-id")
        (self.root / "apps/web/guidelines").mkdir(parents=True)
        (self.root / "apps/web/guidelines/testing.md").write_text((self.root / "guidelines/testing.md").read_text())
        self.assertIn("duplicate-id", self.codes())

    def test_cli_app_filter_and_next_number_need_no_github(self):
        parser = pilot.build_parser()
        args = parser.parse_args(["arch", "index", "--active", "--app", "web"])
        self.assertEqual((args.app, pilot.needs_github(args)), ("web", False))
        self.assertFalse(pilot.needs_github(parser.parse_args(["arch", "next-number"])))
        self.assertEqual(parser.parse_args(["arch", "search", "x", "--app", "api"]).app, "api")
        with self.assertRaises(SystemExit):
            parser.parse_args(["wiki", "index", "--app", "web"])

    def test_inventory_outlines_what_the_project_has_without_reading_it_whole(self):
        base = pathlib.Path(self._tmp.name)
        (base / "docs").mkdir()
        (base / "docs/layers.md").write_text("# Layers\n\nThe domain never imports adapters.\n" + "more\n" * 400)
        (base / "apps/web/docs").mkdir(parents=True)
        (base / "apps/web/README.md").write_text("# Web\n\nThe React front end.\n")
        (base / "apps/web/docs/state.md").write_text("# State\n\nOne store per page.\n")
        (base / "apps/api").mkdir()
        (base / ".pilot").mkdir()
        (base / ".pilot/state.json").write_text(json.dumps({"apps": [{"name": "worker", "purpose": "jobs", "stack": "node"}]}))
        (base / "CLAUDE.md").write_text("x\n<!-- PILOT:ARCHITECTURE:START -->\nThree apps.\n<!-- PILOT:ARCHITECTURE:END -->\n"
                                        "<!-- PILOT:COMMANDS:START -->\n_Not yet defined — run `/pilot-init-archi`_\n<!-- PILOT:COMMANDS:END -->\n")
        (base / "README.md").write_text("<!-- PILOT:ARCHITECTURE:START -->\nSee `architecture/` (`/pilot-architecture`).\n<!-- PILOT:ARCHITECTURE:END -->\n")
        out = self.arch.inventory(str(base))
        self.assertEqual(out["apps"], ["api", "web", "worker"])
        rows = {d["path"]: d for d in out["docs"]}
        self.assertEqual(sorted(rows), ["apps/web/README.md", "apps/web/docs/state.md", "docs/layers.md"])
        self.assertEqual((rows["docs/layers.md"]["title"], rows["docs/layers.md"]["summary"], rows["docs/layers.md"]["app"]),
                         ("Layers", "The domain never imports adapters.", ""))
        self.assertEqual(rows["apps/web/docs/state.md"]["app"], "web")
        self.assertNotIn("more", json.dumps(out))
        self.assertEqual(out["blocks"], {"CLAUDE.md:ARCHITECTURE": "filled", "CLAUDE.md:COMMANDS": "placeholder",
                                         "README.md:ARCHITECTURE": "pointer", "README.md:COMMANDS": "absent"})
        self.assertFalse(pilot.needs_github(pilot.build_parser().parse_args(["arch", "inventory"])))

    def test_reindex_creates_the_folder_a_module_needs(self):
        base = pathlib.Path(self._tmp.name)
        for cls, name in ((pilot.Wiki, "fresh-wiki"), (pilot.Architecture, "fresh-arch")):
            bundle = cls(str(base / name))
            with self.assertRaises(pilot.Refused):
                bundle.index()  # reading an absent bundle is refused
            self.assertEqual(bundle.reindex(), ["index.md"])
            self.assertIn('okf_version: "0.2"', (base / name / "index.md").read_text())
            self.assertEqual(bundle.index()["entries"], [])

    def test_cli_needs_no_github(self):
        args = pilot.build_parser().parse_args(["arch", "lint"])
        self.assertFalse(pilot.needs_github(args))


class ReadingContractTests(unittest.TestCase):
    """The port the agents and skills depend on: index, search, show, outline. Whatever sits behind it (ranking,
    caches) may change; these keys and shapes may only grow."""

    def bundles(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        wiki = pilot.Wiki(os.path.join(tmp.name, "wiki"))
        arch = pilot.Architecture(os.path.join(tmp.name, "architecture"))
        os.makedirs(wiki.root)
        os.makedirs(arch.root)
        wiki.add("search/search-by-name.md", "Search by name", "Places are found by part of their name.", "implemented", [1],
                 "A traveler types part of a place name and the matching places are listed. See [sorting](sort-results.md).")
        wiki.add("search/sort-results.md", "Sort results", "Results come nearest first.", "specified", [2], "Nearest first.")
        wiki.add("output/csv.md", "CSV export", "An option prints the result as CSV.", "proposed", [3], "One header line then one row per place.")
        arch.add("overview.md", "Overview", "The apps and how they relate.", "accepted", [], "One CLI.")
        arch.add("guidelines/layering.md", "Layering", "The domain never imports adapters.", "accepted", [], "Domain stays pure. See [ADR](../adr/0001-store.md).")
        arch.add("adr/0001-store.md", "Catalog stored", "The catalog is stored, not computed.", "accepted", [], "Stored for speed.")
        return [wiki, arch]

    def test_every_bundle_answers_the_same_contract(self):
        for b in self.bundles():
            first = b.index(active=True)["entries"][0]
            self.assertEqual(set(first), {"id", "path", "description", "status"})
            out = b.outline("")
            self.assertEqual(set(out), {"ok", "dir", "under", "description", "folders", "entries"})
            self.assertTrue(all(set(f) == {"path", "description", "entries"} for f in out["folders"]))
            hit = b.search("name places")["results"]
            if hit:
                self.assertEqual(set(hit[0]), {"id", "path", "description", "status", "score", "snippet"})
            self.assertEqual(set(b.search("anything")), {"ok", "query", "total", "results"})

    def test_outline_is_one_level_with_counts_and_descriptions(self):
        wiki = self.bundles()[0]
        wiki.describe("search", "Finding and ordering places.")
        out = wiki.outline("")
        self.assertEqual([(f["path"], f["entries"], f["description"]) for f in out["folders"]],
                         [("output", 1, ""), ("search", 2, "Finding and ordering places.")])
        self.assertEqual(out["entries"], [])
        self.assertEqual([e["id"] for e in wiki.outline("search")["entries"]], ["search-by-name", "sort-results"])
        self.assertIn("Finding and ordering places. (2 entries)", pathlib.Path(wiki.root, "index.md").read_text())
        with self.assertRaises(pilot.Refused):
            wiki.outline("nope")

    def test_describe_survives_a_reindex_and_rejects_bad_text(self):
        wiki = self.bundles()[0]
        wiki.describe("search", "Finding places.")
        wiki.describe("", "The product's behavior.")
        wiki.reindex()
        self.assertEqual(wiki.outline("")["description"], "The product's behavior.")
        self.assertEqual(wiki.outline("")["folders"][1]["description"], "Finding places.")
        self.assertIn('okf_version: "0.2"', pathlib.Path(wiki.root, "index.md").read_text())
        for bad in ("", 'a "quote"', "x" * 161):
            with self.assertRaises(pilot.Refused):
                wiki.describe("search", bad)
        with self.assertRaises(pilot.Refused):
            wiki.describe("nope", "x")

    def test_search_ranks_title_over_text_and_filters_history(self):
        wiki, arch = self.bundles()
        self.assertEqual(wiki.search("name")["results"][0]["id"], "search-by-name")
        self.assertEqual([r["id"] for r in wiki.search("nearest")["results"]], ["sort-results", "search-by-name"][:1])
        self.assertEqual([r["id"] for r in wiki.search("csv", under="search")["results"]], [])
        self.assertTrue(wiki.search("traveler")["results"][0]["snippet"].startswith("A traveler types"))
        arch.add("adr/0002-compute.md", "Catalog computed", "Compute the catalog.", "proposed", [], "Computed on demand.")
        arch.supersede("0002-compute", "0001-store")
        self.assertNotIn("0001-store", [r["id"] for r in arch.search("catalog")["results"]])
        self.assertIn("0001-store", [r["id"] for r in arch.search("catalog", include_history=True)["results"]])
        with self.assertRaises(pilot.Refused):
            wiki.search("the of")

    def test_search_folds_accents_and_plurals(self):
        wiki = self.bundles()[0]
        wiki.add("search/acces.md", "Accès de plain-pied", "Les lieux accessibles sont filtrés.", "specified", [4], "Filtre.")
        self.assertEqual(wiki.search("acces lieu")["results"][0]["id"], "acces")
        self.assertEqual(wiki.search("places")["results"][0]["id"], "search-by-name")

    def test_show_lists_what_an_entry_cites_and_what_cites_it(self):
        wiki, arch = self.bundles()
        shown = arch.show("layering")
        self.assertEqual([l["id"] for l in shown["links"]], ["0001-store"])
        self.assertEqual([l["id"] for l in arch.show("0001-store")["backlinks"]], ["layering"])
        by_name = wiki.show("search-by-name", FakeGh([issue(1)]))
        self.assertEqual([l["id"] for l in by_name["links"]], ["sort-results"])
        self.assertEqual([l["id"] for l in wiki.show("sort-results", FakeGh([issue(2)]))["backlinks"]], ["search-by-name"])
        wiki.add("x/y.md", "Y", "Cites outside.", "proposed", [9], "See [it](../elsewhere/z.md).")
        self.assertEqual(wiki.show("y", FakeGh([issue(9)]))["external"], ["../elsewhere/z.md"])

    def test_lint_warns_about_size_without_failing(self):
        wiki = self.bundles()[0]
        wiki.add("search/long.md", "Long", "d" * 170, "proposed", [5], "word " * 450)
        report = without_legacy(wiki.lint(FakeGh([issue(1), issue(2), issue(3), issue(5)])))
        codes = sorted(f["code"] for f in report["findings"] if f.get("level") == "warn")
        self.assertEqual(codes, ["long-description", "long-entry"])
        self.assertTrue(report["ok"])

    def test_what_a_first_look_costs_does_not_grow_with_the_bundle(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sizes = []
        for count in (30, 300):
            root = os.path.join(tmp.name, "w%d" % count)
            os.makedirs(root)
            wiki = pilot.Wiki(root)
            for n in range(count):
                wiki.add("domain-%d/entry-%03d.md" % (n % 10, n), "Entry %d" % n, "Rule number %d of the product." % n,
                         "implemented", [1], "Some prose about rule %d. " % n * 20)
            for d in range(10):
                wiki.describe("domain-%d" % d, "Area number %d." % d)
            first = len(json.dumps(wiki.outline("")))
            hits = len(json.dumps(wiki.search("rule product", limit=8)))
            sizes.append((first, hits, len(json.dumps(wiki.index(active=True)))))
        self.assertLess(abs(sizes[1][0] - sizes[0][0]), 40)  # only the counts' digits differ
        self.assertLess(sizes[1][1], 8 * 400)  # a search is bounded by its limit
        self.assertGreater(sizes[1][2], 5 * sizes[0][2] // 2)  # the flat index is what grows
        self.assertLess(sizes[1][0] * 10, sizes[1][2])  # the outline is a small fraction of it

    def test_cli_reads_without_github(self):
        for argv in (["wiki", "search", "x"], ["wiki", "index", "--depth", "1"], ["arch", "describe", "", "x"], ["wiki", "describe", "a", "b"]):
            self.assertFalse(pilot.needs_github(pilot.build_parser().parse_args(argv)))


class LanguageTests(unittest.TestCase):
    EN = "The traveler can filter the results to the places that are step-free, and the list is sorted by distance when it is shown."
    FR = "Le voyageur peut filtrer les résultats sur les lieux de plain-pied, et la liste est triée par distance quand elle est affichée."

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def bundle(self, language):
        root = pathlib.Path(self._tmp.name) / ("wiki-" + str(language))
        bundle = pilot.Wiki(str(root), language=language)
        bundle.reindex()
        bundle.add("search/filter.md", "Filter", "One rule.", "proposed", [1], self.FR)
        bundle.add("search/sort.md", "Sort", "Another rule.", "proposed", [2], self.EN)
        return bundle

    def codes(self, bundle):
        return sorted((f["entry"], f["code"]) for f in bundle.lint(FakeGh([issue(1), issue(2)]))["findings"] if f["code"] == "other-language")

    def test_english_when_the_state_names_no_language(self):
        base = pathlib.Path(self._tmp.name)
        self.assertEqual(pilot.read_language(str(base / "absent.json")), "en")
        (base / "s.json").write_text(json.dumps({"language": " FR "}))
        self.assertEqual(pilot.read_language(str(base / "s.json")), "fr")
        (base / "e.json").write_text(json.dumps({"projectName": "x"}))
        self.assertEqual(pilot.read_language(str(base / "e.json")), "en")

    def test_detection_needs_a_clear_signal(self):
        self.assertEqual(pilot.detect_language(self.EN), "en")
        self.assertEqual(pilot.detect_language(self.FR), "fr")
        self.assertIsNone(pilot.detect_language("Search by name"))
        self.assertIsNone(pilot.detect_language("Das ist ein deutscher Satz ohne Hinweis darauf."))

    def test_lint_warns_about_the_other_language_without_failing(self):
        english = self.bundle("en")
        self.assertEqual(self.codes(english), [("filter", "other-language")])
        self.assertTrue(english.lint(FakeGh([issue(1), issue(2)]))["ok"])
        self.assertEqual(self.codes(self.bundle("fr")), [("sort", "other-language")])

    def test_another_language_is_not_judged(self):
        self.assertEqual(self.codes(self.bundle("de")), [])

    def test_module_list_says_the_language(self):
        self.assertEqual(pilot.run_module(pilot.build_parser().parse_args(["module", "list"]))["language"], pilot.read_language())


    def test_reading_doc_tells_search_terms_to_follow_the_project_language(self):
        doc = (pathlib.Path(__file__).resolve().parent.parent / "assets/docs/pilot-link-knowledge.md").read_text(encoding="utf-8")
        self.assertIn("write its terms in the project's language", doc)
        self.assertIn("fall back to `index --depth 1`", doc)


class ExpressSkillStatesWhereStateLivesTests(unittest.TestCase):
    def test_the_skill_names_the_run_note_keys_the_plan_file_and_the_delta_rule(self):
        text = (pathlib.Path(__file__).resolve().parent.parent / ".claude" / "skills" / "pilot-express" / "SKILL.md").read_text(encoding="utf-8")
        for needed in ('"intent"', '"scope"', '"delta"', ".pilot/express-<run>-plan.json", "--arg plan=", "Delta: nothing", "no-scope-vocabulary"):
            self.assertIn(needed, text)


class SocleFormatsTests(unittest.TestCase):
    """The formats of the v13 socle: wiki (vision, uf, feat, persona) and architecture (rfc, adr, ticket, overview, runbook)."""

    FEAT = "---\nid: FEAT-001\ntitle: \"Filtrer\"\nstatus: specified\nuserflow: null\n---\n\n## Goal\n- G1 | text: filtrer\n\n## Criteria\n- AC1 | when: je coche | then: 3 trajets restent\n"
    TICKET = ("---\nid: TICKET-001\ntitle: \"T\"\nstatus: ready\nrfc: RFC-001\ndepends_on: []\nallowed_files: [web/**]\nshared_locks: []\n---\n\n"
              "## Action\n- T1 | text: ajoute\n\n## Covers\n- V1 | ref: RFC-001#C1\n- V2 | ref: FEAT-001#AC1\n\n## Exit\n- X1 | text: 3 trajets\n")
    RFC = ("---\nid: RFC-001\ntitle: \"R\"\nstatus: specified\ntargets: []\n---\n\n## Decision\n- D1 | text: a | why: b\n\n"
           "## Components\n- C1 | text: web\n")
    ADR = ("---\nid: ADR-001\ntitle: \"A\"\nstatus: accepted\napplies_to: [global]\nreplaces: null\n---\n\n## Context\n- C1 | text: x\n\n"
           "## Decision\n- D1 | text: a | why: b\n\n## Rules\n- R1 | text: un test avant le code | by: judgment\n")

    def problems(self, fmt, text):
        return pilot_checks.validate_markdown(fmt, pilot_checks.parse_document(text), pilot_checks.Ctx())

    def codes(self, fmt, text):
        return sorted(p["code"] for p in self.problems(fmt, text))

    def test_well_formed_entries_pass(self):
        for fmt, text in (("feat", self.FEAT), ("ticket", self.TICKET), ("rfc", self.RFC), ("adr", self.ADR)):
            self.assertEqual(self.problems(fmt, text), [], fmt)

    def test_a_feature_needs_a_flow_reference_a_criterion_and_a_known_status(self):
        self.assertEqual(self.codes("feat", self.FEAT.replace("userflow: null", "userflow: flow-1")), ["bad-format"])
        self.assertIn("missing-section", self.codes("feat", self.FEAT.replace("## Criteria\n- AC1 | when: je coche | then: 3 trajets restent\n", "")))
        self.assertEqual(self.codes("feat", self.FEAT.replace("status: specified", "status: draft")), ["not-in-enum"])
        self.assertIn("duplicate-id", self.codes("feat", self.FEAT + "- AC1 | when: a | then: b\n"))

    def test_a_ticket_covers_cite_an_element_of_the_rfc_or_a_criterion_and_it_has_files(self):
        self.assertEqual(self.codes("ticket", self.TICKET.replace("RFC-001#C1", "C1")), ["bad-format"])
        self.assertEqual(self.codes("ticket", self.TICKET.replace("allowed_files: [web/**]", "allowed_files: []")), ["missing-frontmatter"])
        self.assertEqual(self.codes("ticket", self.TICKET.replace("status: ready", "status: closed")), ["not-in-enum"])

    def test_the_rfc_has_no_ticket_fields_and_the_adr_replaces_nothing_or_an_adr(self):
        self.assertEqual(self.codes("rfc", self.RFC + "\n## Split\n- B1 | text: x\n"), [])  # an unknown section is ignored; the format never asks for one
        self.assertEqual(self.codes("adr", self.ADR.replace("replaces: null", "replaces: RFC-001")), ["bad-format"])
        self.assertEqual(self.codes("adr", self.ADR.replace("by: judgment", "by: guess")), ["not-in-enum"])


class VersionBumpTests(unittest.TestCase):
    """A change to what projects copy must raise VERSION (CLAUDE.md §4). Compares with origin/main;
    skipped where that ref or git is not available."""

    ROOT = pathlib.Path(__file__).resolve().parent.parent
    SHIPPED = (".claude/skills/", ".claude/agents/", "assets/", "scripts/pilot.py", "scripts/pilot_checks.py")

    def git(self, *args):
        out = subprocess.run(["git", *args], cwd=self.ROOT, capture_output=True, text=True)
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
        after = self.parse((self.ROOT / "VERSION").read_text())
        self.assertGreater(after, before, "shipped files changed (e.g. %s) but VERSION did not go up from %s: bump it (CLAUDE.md §4)"
                           % (", ".join(shipped[:3]), ".".join(map(str, before))))


class VersionTests(unittest.TestCase):
    def test_version_file_is_a_semantic_version(self):
        text = pathlib.Path(__file__).with_name("..").resolve().joinpath("VERSION").read_text()
        self.assertRegex(text, r"^\d+\.\d+\.\d+(-beta\.\d+)?\n$")


class FlowRunDocTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wiki = pilot.Wiki(root=self.tmp.name)
        for pid in ("marie", "paul"):
            self.wiki.add(f"persona/{pid}.md", pid.title(), "A user.", body="Low vision.", typ="Persona")
        self.wiki.add("user-flow/find.md", "Find a place", "Search.", "implemented", body="Personas: marie, paul", typ="UserFlow")
        self.wiki.add("search/sort.md", "Sort", "Sorted.", "implemented")

    @staticmethod
    def run_of(pid, *results, session="started"):
        return {"persona": pid, "session": session, "steps": [{"n": i + 1, "result": r} for i, r in enumerate(results)]}

    def doc(self, *runs, bugs=(), flow="find"):
        data = {"flow": flow, "personas": list(runs), "report": {"bugs": [{"ticket": b} for b in bugs]}, "reportUrl": "https://claude.ai/artifact/x"}
        return pilot.flow_run_doc(self.wiki, "o/r", data)

    def test_the_result_is_the_worst_of_the_personas(self):
        ok, untestable = self.run_of("marie", "passed", "passed"), self.run_of("paul", "passed", "untestable")
        bad = self.run_of("paul", "passed", "failed")
        self.assertEqual(self.doc(ok)["result"], "passed")
        self.assertEqual(self.doc(ok, untestable)["result"], "partial")
        self.assertEqual(self.doc(untestable, bad)["result"], "failed")
        self.assertEqual(self.doc(self.run_of("marie", "passed", "untestable", session="started"), self.run_of("paul", session="not-started"))["result"], "partial")

    def test_the_document_names_each_persona_with_its_result_steps_and_the_bugs(self):
        doc = self.doc(self.run_of("marie", "passed", "failed"), self.run_of("paul", "passed", "passed"), bugs=(7, 9))
        self.assertEqual((doc["kind"], doc["repo"], doc["flow"], doc["bugs"], doc["report"]), ("flowRun", "o/r", "find", [7, 9], "https://claude.ai/artifact/x"))
        marie, paul = doc["personas"]
        self.assertEqual((marie["id"], marie["result"], marie["steps"]), ("marie", "failed", {"passed": 1, "failed": 1, "untestable": 0}))
        self.assertEqual((paul["id"], paul["result"]), ("paul", "passed"))

    def test_hashes_follow_the_text_of_the_flow_and_of_each_persona_and_match_the_snapshot(self):
        before = self.doc(self.run_of("marie", "passed"))
        rows = {r["id"]: r for r in self.wiki.snapshot(FakeGh([]))["entries"]}
        self.assertEqual((before["hash"], before["personas"][0]["hash"]), (rows["find"]["hash"], rows["marie"]["hash"]))
        path = os.path.join(self.tmp.name, "persona", "marie.md")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace("Low vision.", "Blind."))
        after = self.doc(self.run_of("marie", "passed"))
        self.assertEqual(after["hash"], before["hash"])
        self.assertNotEqual(after["personas"][0]["hash"], before["personas"][0]["hash"])

    def test_a_run_that_played_no_step_writes_nothing_and_a_sloppy_ticket_number_does_not_crash(self):
        with self.assertRaises(pilot.Refused) as refused:
            self.doc(self.run_of("marie", session="not-started"), self.run_of("paul", "untestable"))
        self.assertEqual(refused.exception.payload["reason"], "nothing-run")
        doc = self.doc(self.run_of("marie", "passed"), bugs=("#12", "x", 0, 5))
        self.assertEqual(doc["bugs"], [12, 5])
        for bad in ("nope", [1], {"flow": "find", "personas": ["marie"]}):
            with self.assertRaises(pilot.Refused):
                pilot.flow_run_doc(self.wiki, "o/r", bad)

    def test_the_cli_add_takes_the_type_from_the_folder_and_show_reports_it(self):
        parse = pilot.build_parser().parse_args
        self.assertIsNone(parse(["wiki", "add", "user-flow/x.md", "--title", "T", "--description", "D", "--status", "implemented"]).type)
        self.wiki.add("user-flow/x.md", "T", "D", "implemented", typ=None)
        self.assertEqual(self.wiki.show("x", FakeGh([]))["type"], "UserFlow")

    def test_the_folder_sets_the_type_of_a_new_entry(self):
        self.wiki.add("persona/zoe.md", "Zoe", "A user.")
        self.wiki.add("user-flow/buy.md", "Buy", "A journey.", "proposed", tickets=[3])
        self.wiki.add("top-level.md", "Top", "A rule.", "implemented")
        kinds = {e["id"]: e["type"] for e in self.wiki.parse()}
        self.assertEqual((kinds["zoe"], kinds["buy"], kinds["top-level"], kinds["sort"]), ("Persona", "UserFlow", "Behavior", "Behavior"))

    def test_only_an_implemented_flow_is_played(self):
        for status in ("proposed", "specified"):
            self.wiki.add(f"user-flow/{status}.md", status, "Not built yet.", status, body="Personas: marie", typ="UserFlow")
            with self.assertRaises(pilot.Refused) as refused:
                self.doc(self.run_of("marie", "passed"), flow=status)
            self.assertEqual(refused.exception.payload["reason"], "flow-not-playable")

    def test_it_refuses_what_is_not_a_flow_or_a_persona_or_has_no_run(self):
        for flow, runs, reason in (("nope", [self.run_of("marie", "passed")], "not-a-user-flow"), ("sort", [self.run_of("marie", "passed")], "not-a-user-flow"),
                                   ("find", [self.run_of("sort", "passed")], "not-a-persona"), ("find", [], "no-persona-run")):
            with self.assertRaises(pilot.Refused) as refused:
                self.doc(*runs, flow=flow)
            self.assertEqual(refused.exception.payload["reason"], reason)


if __name__ == "__main__":
    unittest.main()


class ProtoPackTests(unittest.TestCase):
    def pack(self, html, **kw):
        import os
        import tempfile
        m, _ = machine([issue(7, ["run:proto"])])
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "m.html")
            with open(src, "w", encoding="utf-8") as handle:
                handle.write(html)
            out = os.path.join(tmp, "out")
            got = m.proto_pack(7, src, out, **kw)
            docs = {}
            for path in got["files"]:
                with open(path, encoding="utf-8") as handle:
                    docs[os.path.basename(path)] = json.load(handle)
            return got, docs

    def test_a_small_mockup_is_one_part_with_its_metadata(self):
        got, docs = self.pack("<!doctype html><p>hi</p>", brief="  Test the alert  ", height=5000)
        self.assertEqual((got["parts"], got["bytes"]), (1, len("<!doctype html><p>hi</p>")))
        meta = docs["proto-7.json"]
        self.assertEqual((meta["kind"], meta["n"], meta["repo"], meta["title"], meta["parts"], meta["brief"], meta["height"]),
                         ("proto", 7, "o/r", "t7", 1, "Test the alert", 900))
        self.assertEqual(docs["protoHtml-7-0.json"], {"n": 7, "k": 0, "html": "<!doctype html><p>hi</p>"})

    def test_a_large_mockup_is_split_in_parts_that_fit_and_join_back(self):
        html = "<p>" + "é" * 150_000 + "</p>"          # 2 bytes a character: ~300 KB
        got, docs = self.pack(html)
        self.assertEqual(got["parts"], 2)
        joined = "".join(docs[f"protoHtml-7-{k}.json"]["html"] for k in range(got["parts"]))
        self.assertEqual(joined, html)
        for k in range(got["parts"]):
            self.assertLessEqual(len(docs[f"protoHtml-7-{k}.json"]["html"].encode("utf-8")), pilot.PROTO_PART_BYTES)
        self.assertEqual(docs["proto-7.json"]["parts"], 2)

    def test_an_external_resource_is_refused_but_an_xml_namespace_is_not(self):
        self.pack('<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>')
        for bad in ('<img src="https://x.test/a.png">', '<p>https://x.test</p>', '<script src="//cdn.test/a.js"></script>',
                    '<style>@import url(a.css)</style>', '<iframe src="a"></iframe>', '<link rel="stylesheet" href="a.css">',
                    '<meta http-equiv="refresh" content="0;url=a">'):
            with self.assertRaises(pilot.Refused) as caught:
                self.pack(bad)
            self.assertEqual(caught.exception.payload["reason"], "invalid-mockup", bad)

    def test_too_big_or_empty_is_refused(self):
        for html in ("a" * (pilot.PROTO_MAX_BYTES + 1), "   "):
            with self.assertRaises(pilot.Refused) as caught:
                self.pack(html)
            self.assertTrue(caught.exception.payload["problems"])

    def test_only_a_prototype_has_a_mockup(self):
        m, _ = machine([issue(7, ["status:ready"])])
        with self.assertRaises(pilot.Refused) as caught:
            m.proto_pack(7, "x", "y")
        self.assertEqual(caught.exception.payload["reason"], "not-a-proto-run")


class DocsMatchTheEngineTests(unittest.TestCase):
    """What the skills and docs tell an agent to run is what `pilot.py` accepts: a command, a sub-command, a flag, a status."""

    ROOT = pathlib.Path(__file__).resolve().parent.parent
    SNIPPET = re.compile(r"`([^`\n]*\bpilot\.py\s+[^`\n]+)`")

    @staticmethod
    def sub_parsers(parser):
        import argparse
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action.choices
        return None

    def problems(self, snippet, parser):
        text = re.sub(r'"[^"]*"|\'[^\']*\'', " ", snippet.split("pilot.py", 1)[1]).replace("…", " ")
        if "|" in text.split("--")[0]:
            return []  # a family of commands written once (`claim|set|flag`)
        tokens = text.split()
        node, path, out = parser, [], []
        i = 0
        while i < len(tokens) and not tokens[i].startswith(("-", "<", "[", "$", "(")):
            subs = self.sub_parsers(node)
            if not subs:
                break
            word = tokens[i].rstrip(",.;:)")
            if word not in subs:
                if not re.fullmatch(r"[a-z][a-z-]*", word):
                    break
                return [f"`{' '.join(path + [word])}` is not a command"]
            node, path, i = subs[word], path + [word], i + 1
        known = {o for a in node._actions for o in a.option_strings} | {"--repo"}
        for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", text):
            if flag not in known:
                out.append(f"`{' '.join(path)}` has no {flag}")
        for action in node._actions:
            if "--status" in action.option_strings and action.choices:
                m = re.search(r"--status\s+([a-z]+)\b", text)
                if m and m.group(1) not in action.choices:
                    out.append(f"`{' '.join(path)} --status {m.group(1)}`: not one of {', '.join(action.choices)}")
        return out

    def test_every_pilot_py_command_a_skill_or_doc_names_exists(self):
        parser = pilot.build_parser()
        found, bad = 0, []
        for path in sorted(self.ROOT.glob(".claude/skills/*/SKILL.md")) + sorted(self.ROOT.glob("assets/docs/*.md")):
            for snippet in self.SNIPPET.findall(path.read_text(encoding="utf-8")):
                found += 1
                bad += [f"{path.relative_to(self.ROOT)}: {p}  ({snippet.strip()[:90]})" for p in self.problems(snippet, parser)]
        self.assertGreater(found, 80, "the scan found too few commands: the pattern no longer matches the docs")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_the_runner_routes_a_question_through_the_run_never_through_a_flag(self):
        runner = (self.ROOT / "assets/docs/pilot-link-runner.md").read_text(encoding="utf-8")
        for needle in ("run advance <run> --result blocked --question", "run answer", "run park", "run restore"):
            self.assertIn(needle, runner)
        self.assertNotIn("pilot.py flag", runner)
        args = pilot.build_parser().parse_args(["run", "advance", "1", "--result", "blocked", "--question", "Q?"])
        self.assertEqual((args.result, args.question), ("blocked", "Q?"))
        self.assertEqual(pilot.build_parser().parse_args(["run", "answer", "1", "--text", "A"]).text, "A")
        self.assertEqual(pilot.build_parser().parse_args(["run", "park", "1"]).run_cmd, "park")
        self.assertEqual(pilot.build_parser().parse_args(["run", "restore", "1"]).run_cmd, "restore")

    def test_the_check_catches_a_removed_flag_a_wrong_command_and_a_gone_status(self):
        parser = pilot.build_parser()
        self.assertEqual(self.problems("python3 .pilot/pilot.py wiki set <id> --status implemented --stamp <commit>", parser), [])
        self.assertEqual(len(self.problems("python3 .pilot/pilot.py wiki set <id> --status deprecated", parser)), 1)
        self.assertEqual(len(self.problems("python3 .pilot/pilot.py wiki deprecate <id>", parser)), 1)
        self.assertEqual(len(self.problems("python3 .pilot/pilot.py wiki remove <id> --force", parser)), 1)


class ProcessReferencesTests(unittest.TestCase):
    """Sections move between the generic file, the link docs and the skills; no citation may be left pointing at one that
    is gone, whether it names a section of pilot-process.md or a titled section of another doc."""

    ROOT = pathlib.Path(__file__).resolve().parent.parent

    @staticmethod
    def flat(text):
        return re.sub(r"\s+", " ", text.replace("`", ""))

    def family(self):
        files = list((self.ROOT / ".claude/skills").glob("*/SKILL.md")) + list((self.ROOT / ".claude/agents").glob("*.md"))
        files += list((self.ROOT / "assets/docs").glob("*.md")) + list((self.ROOT / "assets/templates").glob("*.tmpl"))
        files += [self.ROOT / "README.md", self.ROOT / "CLAUDE.md"]
        return files

    def headings(self, path):
        """What a citation can name: a heading, a bullet's label (`- `status:done` — ...`) or a bold lead-in."""
        text = path.read_text()
        found = [self.flat(l.lstrip("#").strip()) for l in text.split("\n") if re.match(r"^#{1,4} ", l)]
        found += [self.flat(m.group(1)) for m in re.finditer(r"(?m)^\s*- (.+?) —", text)]
        found += [self.flat(m.group(1)) for m in re.finditer(r"\*\*([^*]+?)\*\*", text, flags=re.S)]
        return found

    def test_every_cited_section_of_the_generic_file_exists(self):
        process = self.ROOT / "assets/docs/pilot-process.md"
        heads = self.headings(process)
        numbers = {m.group(1) for h in heads for m in [re.match(r"(\d+)\. ", h)] if m}
        bad = []
        for f in self.family():
            text = re.sub(r"\s+", " ", f.read_text())
            cites = [(m.group(1), m.group(2)) for m in re.finditer(r"pilot-process\.md`? ?§(\d+)(?: \"([^\"]+)\")?", text)]
            cites += [(m.group(1), m.group(2)) for m in re.finditer(r"§(\d+) \"([^\"]+)\"", text)]  # a titled citation names process.md even bare
            for num, title in cites:
                if num not in numbers:
                    bad.append((f.name, "§" + num))
                elif title and not any(self.flat(title).rstrip(".").lower() in h.lower() for h in heads):
                    bad.append((f.name, "§%s %s" % (num, title)))
        self.assertEqual(bad, [])

    def test_every_cited_title_of_another_doc_exists_there(self):
        bad = []
        for f in self.family():
            text = re.sub(r"\s+", " ", f.read_text())
            for m in re.finditer(r"`(\.pilot/pilot-[\w-]+\.md|\.claude/skills/[\w-]+/SKILL\.md)` \"([^\"]+)\"", text):
                ref, title = m.group(1), m.group(2)
                dest = self.ROOT / (ref.replace(".pilot/", "assets/docs/") if ref.startswith(".pilot/") else ref)
                if not dest.exists():
                    bad.append((f.name, ref))
                elif not any(self.flat(title).lower() in h.lower() for h in self.headings(dest)):
                    bad.append((f.name, ref, title))
        self.assertEqual(bad, [])

    def test_skill_descriptions_stay_short(self):
        """A description sits in the context of every session of a consuming project, invoked or not: the mechanics
        belong in the body, which is loaded only when the skill runs. A skill with `disable-model-invocation: true` is
        launched by its command only and its description is not carried, so only the others count towards the total;
        the six workflows of the Run category are the ones an agent may start on its own: they must stay model-invocable."""
        sizes, carried = {}, {}
        for f in (self.ROOT / ".claude/skills").glob("*/SKILL.md"):
            text = f.read_text()
            m = re.search(r"^description: (.*)$", text, re.M)
            sizes[f.parent.name] = len(m.group(1).encode())
            if not re.search(r"^disable-model-invocation: true$", text, re.M):
                carried[f.parent.name] = sizes[f.parent.name]
        self.assertEqual({k: v for k, v in sizes.items() if v > 1500}, {})
        self.assertLess(sum(carried.values()), 8_000)
        for name in ("pilot-need", "pilot-plan", "pilot-build", "pilot-accept", "pilot-report", "pilot-express"):
            self.assertIn(name, carried)

    def test_the_generic_file_stays_small(self):
        size = (self.ROOT / "assets/docs/pilot-process.md").stat().st_size
        self.assertLess(size, 10_000, "pilot-process.md is loaded by every workflow run; move what only some read into a link doc or a skill")


class SkillStepsTests(unittest.TestCase):
    """The numbered steps of every skill: in order within a section, no duplicate, and every `step N` a skill cites exists."""

    ROOT = pathlib.Path(__file__).resolve().parent.parent
    STEP = re.compile(r"^(\d+(?:-bis|[a-z])?)\.\s")
    REF = re.compile(r"(?<![\w`/.-])steps? (\d+(?:-bis|[a-z])?)(?:\s*[-–]\s*(\d+[a-z]?))?")

    @staticmethod
    def key(step):
        m = re.match(r"(\d+)(-bis|[a-z])?$", step)
        suffix = m.group(2) or ""
        return (int(m.group(1)), 0 if not suffix else 1 if suffix == "-bis" else 2 + ord(suffix))

    def sections(self, text):
        """Each `## ` section of a skill with the step ids it numbers, in file order."""
        out, current = [], ("", [])
        for line in text.splitlines():
            if line.startswith("## "):
                out.append(current)
                current = (line, [])
            m = self.STEP.match(line)
            if m:
                current[1].append(m.group(1))
        out.append(current)
        return [(title, ids) for title, ids in out if ids]

    def skills(self):
        return sorted(self.ROOT.glob(".claude/skills/pilot-*/SKILL.md"))

    def test_steps_are_numbered_in_order_with_no_duplicate_in_each_section(self):
        bad = []
        for path in self.skills():
            for title, ids in self.sections(path.read_text(encoding="utf-8")):
                if len(set(ids)) != len(ids):
                    bad.append(f"{path.parent.name} {title!r}: a step number is used twice: {ids}")
                keys = [self.key(i) for i in ids]
                if keys != sorted(keys):
                    bad.append(f"{path.parent.name} {title!r}: steps out of order: {ids}")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_every_step_a_skill_cites_exists_in_it(self):
        bad = []
        for path in self.skills():
            text = path.read_text(encoding="utf-8")
            sections = self.sections(text)
            ids = [i for _t, group in sections for i in group]
            if len(sections) != 1 or len(set(ids)) != len(ids):
                continue  # several numbered sections (`--edit`, `--remove`…): "step 2" is ambiguous, order is still checked above
            known = set(ids)
            body = text.split("\n## ", 1)[1] if "\n## " in text else text
            for m in self.REF.finditer(body):
                before = body[max(0, m.start() - 70):m.start()]
                if re.search(r"(SKILL\.md|\.md`?)[^.\n]{0,40}$", before) or "`pilot-" in before[-30:]:
                    continue  # another skill's or a doc's step
                for ref in (m.group(1), m.group(2)):
                    if ref and ref not in known:
                        bad.append(f"{path.parent.name}: cites step {ref}, which it does not number (…{body[max(0, m.start() - 40):m.end() + 10]!r})")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_the_check_catches_an_order_a_duplicate_and_a_missing_step(self):
        text = "## Steps\n\n1. a\n2. b\n2b. c\n2a. d\n2a. e\n3. see step 9\n"
        (_title, ids), = self.sections(text)
        self.assertEqual(ids, ["1", "2", "2b", "2a", "2a", "3"])
        self.assertNotEqual([self.key(i) for i in ids], sorted(self.key(i) for i in ids))
        self.assertEqual(len(set(ids)), 5)
        self.assertLess(self.key("2"), self.key("2-bis"))
        self.assertLess(self.key("2-bis"), self.key("2a"))


class DemoSnapshotTests(unittest.TestCase):
    """scripts/demo_snapshot.py feeds the demo dashboard: its document must look like pilot.py's."""

    def setUp(self):
        demo_spec = importlib.util.spec_from_file_location("demo_snapshot", pathlib.Path(__file__).with_name("demo_snapshot.py"))
        self.demo = importlib.util.module_from_spec(demo_spec)
        demo_spec.loader.exec_module(self.demo)
        self.doc = self.demo.snapshot()

    def test_the_demo_snapshot_has_every_module_on(self):
        self.assertEqual(self.doc["modules"], {name: True for name in pilot.MODULES})

    def test_wiki_document_has_the_shape_of_wiki_snapshot(self):
        doc = self.demo.wiki_document()
        self.assertEqual((doc["kind"], doc["repo"], doc["total"], doc["truncated"]), ("wiki", "Jonas-Eve/pilot", len(doc["entries"]), False))
        self.assertLessEqual(len(json.dumps(doc, ensure_ascii=False).encode()), pilot.WIKI_SNAPSHOT_MAX_BYTES)
        keys = {"id", "type", "hash", "title", "description", "path", "status", "derived", "display", "tickets", "verifiedAt", "verifiedBy", "text"}
        for row in doc["entries"]:
            self.assertEqual(set(row), keys)
            self.assertIn(row["status"], (*pilot.WIKI_STATUSES, ""))  # "" : an entry with no status yet
            self.assertIn(row["derived"], ("", "in-dev", "in-review", "in-qa", "verified"))

    def test_document_has_the_snapshot_shape_and_fits_a_database_document(self):
        self.assertEqual((self.doc["repo"], self.doc["truncated"], self.doc["total"]), ("Jonas-Eve/pilot", False, len(self.doc["issues"])))
        self.assertLessEqual(len(json.dumps(self.doc, ensure_ascii=False).encode()), pilot.SNAPSHOT_MAX_BYTES)
        numbers = [r["n"] for r in self.doc["issues"]]
        self.assertEqual(len(numbers), len(set(numbers)))
        for row in self.doc["issues"]:
            self.assertTrue({"n", "t", "l", "u"} <= set(row))

    def test_parents_progress_and_every_status_are_covered(self):
        rows = {r["n"]: r for r in self.doc["issues"]}
        for row in rows.values():
            if "p" in row:
                self.assertIn(row["p"], rows)
            if "k" in row:
                self.assertLessEqual(row["k"][0], row["k"][1])
        labels = {l for r in rows.values() for l in r["l"]}
        self.assertTrue({f"status:{s}" for s in pilot.STATUSES if s not in ("done", "wont-do")} <= labels)  # open tickets only
        self.assertTrue({"needs-human", "on-hold", "can-resume", "express", "fix", "gap", "run:proto"} <= labels)
        self.assertTrue(labels <= set(pilot.LABELS) | {f"status:{s}" for s in pilot.STATUSES} | {"needs-human", "on-hold", "can-resume", "express", "fix", "gap", "run:proto", "run:technical-frame", "run:design-system", "run:persona", "run:user-flow", "run:functional-frame"})
        self.assertTrue(any("level:epic" in r["l"] and "k" in r for r in rows.values()))
        self.assertTrue(any("r" in r for r in rows.values()) and any("a" in r for r in rows.values()))
        self.assertEqual(self.doc["workflows"], sorted(self.demo.WORKFLOWS))
        self.assertEqual(self.doc["workflowSteps"], pilot.workflow_steps(pilot.load_workflows()))
        admin = {"technical-frame", "design-system", "persona", "user-flow", "functional-frame"}
        runs = self.demo.live_documents().values()
        for state in ("running", "waiting-human"):
            self.assertTrue(any(d["kind"] == "run" and d["workflow"] in admin and d["state"] == state for d in runs), state)

    def test_live_documents(self):
        docs = self.demo.live_documents()
        self.assertEqual({d["kind"] for d in docs.values()}, {"ticket", "run"})
        for doc in docs.values():
            if doc["kind"] == "run":
                self.assertIn(doc["workflow"], self.doc["workflows"])
                self.assertIn(doc["state"], ("running", "waiting-human", "answered", "waiting", "done"))

    def test_the_demo_runs_cover_every_row_of_the_button_table_with_only_the_fields_the_engine_writes(self):
        runs = [d for d in self.demo.live_documents().values() if d["kind"] == "run"]
        self.assertNotIn("sessionStaleMinutes", self.doc)
        self.assertNotIn("sessionWaitingMinutes", self.doc)
        for d in runs:
            if d.get("session"):
                self.assertLessEqual(set(d["session"]), {"kind", "who", "url", "started", "answered_by"})
        def wait(d):
            if d["state"] != "waiting-human":
                return d["state"]
            return d.get("awaiting", {}).get("kind") or "escalation"
        cases = {(wait(d), d["session"]["who"] if d.get("session") else None) for d in runs if d["state"] != "done"}
        for state in ("running", "question", "gate", "discussion", "escalation", "answered", "waiting"):
            self.assertTrue(any(c[0] == state for c in cases), state)
        for who in ("alice", "bob", "carol"):  # the viewer's own sessions, and other people's
            self.assertTrue(any(c[1] == who for c in cases), who)
        self.assertIn(("running", "alice"), cases)
        self.assertIn(("question", "alice"), cases)
        self.assertIn(("question", "carol"), cases)
        self.assertIn(("escalation", "bob"), cases)
        self.assertIn(("escalation", None), cases)      # no session block: legacy
        self.assertIn(("gate", "alice"), cases)
        self.assertIn(("discussion", "carol"), cases)   # a persona run waiting at its challenge
        self.assertIn(("answered", "alice"), cases)
        self.assertTrue(any(d["state"] == "waiting" and d["reason"] == "design-system-missing" for d in runs))
        self.assertTrue(any(d["state"] == "done" for d in runs if d.get("session")))
        self.assertTrue(any(d["session"]["kind"] == "ci" and d["session"]["url"].startswith("https://github.com/") for d in runs if d.get("session")))
        persona = [d for d in runs if d["workflow"] == "persona" and d["state"] == "waiting-human"]
        self.assertEqual([(d["step"], d["awaiting"]["kind"]) for d in persona], [("challenge", "discussion")])


class WorkflowDataTests(unittest.TestCase):
    def test_the_twelve_workflows_load_and_check_out(self):
        wfs = pilot.load_workflows()
        self.assertEqual(sorted(wfs), ["accept", "build", "design-system", "express", "functional-frame", "need",
                                       "persona", "plan", "proto", "report", "technical-frame", "user-flow"])
        self.assertEqual(pilot.workflow_problems(wfs), [])

    def test_express_is_an_intake_that_ends_at_the_story_the_build_then_builds(self):
        wfs = pilot.load_workflows()
        express = [s["id"] for s in wfs["express"]["steps"]]
        self.assertEqual(express, ["start", "audit", "challenge", "write", "ask", "check", "judge", "validate", "gate", "lock", "end"])
        self.assertFalse([i for i in express if i.startswith("build-")])  # the build is the build workflow, not steps of this one
        self.assertEqual(pilot.workflow_contract(wfs, "express")["produces"], ["status:ready"])
        self.assertEqual(next(s for s in wfs["express"]["steps"] if s["id"] == "check")["check"], "express.check")

    def test_the_contracts_compose_and_a_missing_producer_is_found(self):
        wfs = pilot.load_workflows()
        self.assertEqual(pilot.composition_problems(wfs), [])
        wfs["plan"]["contract"]["produces"] = []
        codes = {(p["status"], p["code"]) for p in pilot.composition_problems(wfs)}
        self.assertIn(("status:planned", "no-producer"), codes)

    def test_a_transition_is_admitted_by_a_contract_or_a_closing(self):
        wfs = pilot.load_workflows()
        self.assertTrue(pilot.transition_allowed(wfs, "status:ready", "status:building"))
        self.assertTrue(pilot.transition_allowed(wfs, "status:forming", "status:to-plan"))
        self.assertTrue(pilot.transition_allowed(wfs, None, "status:ready"))
        self.assertFalse(pilot.transition_allowed(wfs, "status:ready", "status:done"))

    def test_problems_name_what_is_wrong(self):
        wfs = pilot.load_workflows()
        step = wfs["need"]["steps"][3]
        step["on_fail"] = {"to": "nowhere", "max": 2, "then": "gate"}
        step["agents"] = [{"persona": "wizard"}]
        step["check"] = "need.nothing"
        wfs["need"]["steps"][1]["kind"] = "oops"
        codes = {p["code"] for p in pilot.workflow_problems(wfs)}
        self.assertTrue({"unknown-target", "unknown-persona", "unknown-kind"} <= codes)

    def test_numbers_follow_alternatives(self):
        steps = pilot.renumber([{"id": "a"}, {"id": "b"}, {"id": "c", "alt_of": "b"}, {"id": "d"}])
        self.assertEqual([s["n"] for s in steps], ["1", "2", "2bis", "3"])

    def test_a_step_view_carries_no_prose(self):
        wfs = pilot.load_workflows()
        view = pilot.Machine.step_view(wfs["build"]["steps"][5])
        self.assertNotIn("doc", view)
        self.assertEqual(view["kind"], "validator")
        out = pilot.run_workflow(types.SimpleNamespace(action="show", id="build", step="validate"))
        self.assertEqual(out["step"]["id"], "validate")
        with self.assertRaises(pilot.Refused):
            pilot.run_workflow(types.SimpleNamespace(action="show", id="nope", step=None))


class PatternTests(unittest.TestCase):
    PATTERNS = {"doc": {"params": {"who": {"default": "Human F"}, "lead": {}, "text": {}, "ask": {"default": None}, "w": {}},
                        "steps": [{"id": "start", "kind": "human-start", "actor": "${who}", "out": "${text}"},
                                  {"id": "${w}", "kind": "agent", "agents": [{"persona": "${lead}"}], "ask": "${ask}",
                                   "on_fail": {"to": "start", "max": 2, "then": "gate"}},
                                  {"id": "gate", "kind": "human-gate", "title": "Gate of ${id}"}]}}

    def expand(self, **wf):
        raw = {"x": {"id": "x", "pattern": "doc", "steps": [], **wf}}
        return pilot.expand(raw, "x", self.PATTERNS)

    def test_a_pattern_is_filled_with_defaults_params_and_the_workflow_id(self):
        wf = self.expand(params={"lead": "pm", "text": [["TEXT", "t"]], "w": "write"})
        steps = wf["steps"]
        self.assertEqual([s["id"] for s in steps], ["start", "write", "gate"])
        self.assertEqual(steps[0], {"id": "start", "kind": "human-start", "actor": "Human F", "out": [["TEXT", "t"]], "n": "1"})
        self.assertEqual(steps[1]["agents"], [{"persona": "pm"}])
        self.assertNotIn("ask", steps[1])  # a None parameter drops its field
        self.assertEqual(steps[2]["title"], "Gate of x")
        self.assertNotIn("_problems", wf)
        for key in ("pattern", "params", "patch"):
            self.assertNotIn(key, wf)

    def test_own_steps_follow_their_anchor_or_the_step_before_and_a_patch_changes_a_step(self):
        wf = self.expand(params={"lead": "pm", "text": [], "w": "write", "ask": "q"},
                         patch={"write": {"on_fail": {"then": "q"}, "title": "T"}},
                         steps=[{"id": "q", "kind": "human-optional", "after": "write"}, {"id": "end", "kind": "end", "after": "gate"}, {"id": "end2", "kind": "end"}])
        self.assertEqual([s["id"] for s in wf["steps"]], ["start", "write", "q", "gate", "end", "end2"])
        self.assertEqual([s["n"] for s in wf["steps"]], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual(wf["steps"][1]["on_fail"], {"to": "start", "max": 2, "then": "q"})  # on_fail merges
        self.assertEqual(wf["steps"][1]["title"], "T")

    def test_a_workflow_drops_a_step_of_the_pattern_and_the_parameters_only_that_step_used(self):
        patterns = {"doc": {"params": {"a": {}, "b": {}}, "steps": [{"id": "s", "kind": "human-start", "title": "${a}"}, {"id": "j", "kind": "judge", "questions": "${b}", "on_fail": {"to": "s"}},
                                                                   {"id": "g", "kind": "human-gate"}]}}
        raw = {"x": {"id": "x", "title": "X", "category": "admin", "pattern": "doc", "params": {"a": "t"}, "drop": ["j"], "steps": []}}
        wf = pilot.expand(raw, "x", patterns)
        self.assertEqual([(s["id"], s["n"]) for s in wf["steps"]], [("s", "1"), ("g", "2")])
        self.assertNotIn("_problems", wf)
        self.assertNotIn("drop", wf)
        raw["x"]["drop"] = ["ghost"]
        self.assertIn({"code": "unknown-anchor", "anchor": "ghost", "field": "drop"}, pilot.expand(raw, "x", patterns)["_problems"])
        raw["x"]["drop"] = []
        self.assertIn({"code": "missing-parameter", "parameter": "b"}, pilot.expand(raw, "x", patterns)["_problems"])

    def test_errors_are_reported_as_problems(self):
        def codes(**wf):
            raw = {"x": {"id": "x", "title": "X", "category": "admin", **{"steps": [], **wf}}}
            found = pilot.workflow_problems({"x": pilot.expand(raw, "x", self.PATTERNS)})
            return {(p["code"], p.get("parameter") or p.get("anchor") or p.get("pattern")) for p in found if "code" in p}
        ok = {"lead": "pm", "text": [], "w": "w"}
        self.assertIn(("unknown-pattern", "nope"), codes(pattern="nope"))
        self.assertIn(("missing-parameter", "lead"), codes(pattern="doc", params={"text": [], "w": "w"}))
        self.assertIn(("unknown-parameter", "extra"), codes(pattern="doc", params={**ok, "extra": 1}))
        self.assertIn(("unknown-anchor", "nowhere"), codes(pattern="doc", params=ok, steps=[{"id": "e", "kind": "end", "after": "nowhere"}]))
        self.assertIn(("unknown-anchor", "ghost"), codes(pattern="doc", params=ok, patch={"ghost": {}}))

    def test_pattern_problems_find_an_undeclared_placeholder_an_unused_parameter_and_an_unused_pattern(self):
        patterns = {"p": {"params": {"a": {}, "b": {}}, "steps": [{"id": "${a}", "title": "${c} ${id}"}]}, "unused": {"params": {}, "steps": []}}
        found = {(p["pattern"], p["code"], p.get("parameter")) for p in pilot.pattern_problems({"x": {"pattern": "p"}}, patterns)}
        self.assertEqual(found, {("p", "undeclared-placeholder", "c"), ("p", "unused-parameter", "b"), ("unused", "unused-pattern", None)})

    def test_the_shipped_patterns_are_used_and_the_source_of_a_workflow_is_served(self):
        raw, patterns = pilot.load_raw()
        self.assertEqual(pilot.pattern_problems(raw, patterns), [])
        self.assertNotIn("document", pilot.load_workflows())  # a pattern is not a workflow
        out = pilot.run_workflow(types.SimpleNamespace(action="show", id="persona", step=None, raw=True))
        self.assertEqual(out["raw"]["pattern"], "document")
        self.assertEqual(pilot.run_workflow(types.SimpleNamespace(action="check", id=None, step=None, raw=False))["problems"], [])
        steps = pilot.run_workflow(types.SimpleNamespace(action="show", id="persona", step=None, raw=False))["steps"]
        self.assertEqual([s["id"] for s in steps][:3], ["start", "audit", "challenge"])


def ticket(number, status="ready", level="story", labels=(), **kw):
    return issue(number, [f"status:{status}", f"level:{level}", "type:feature", *labels], **kw)


def normalize_assignees(raw):
    return [a["login"] for a in raw.get("assignees", [])]


class PoolTests(unittest.TestCase):
    def test_fresh_unassigned_tickets_in_priority_then_age_order(self):
        m, _ = machine([ticket(1, labels=["priority:P1"], created="2026-01-01T00:00:00Z"),
                        ticket(2, labels=["priority:P0"], created="2026-02-01T00:00:00Z"),
                        ticket(3, labels=["priority:P0"], created="2026-01-15T00:00:00Z")])
        found = m.pool("build", 5)
        self.assertEqual([c["number"] for c in found["candidates"]], [3, 2, 1])
        self.assertEqual(found["pick"]["action"], "claim-fresh")

    def test_flags_dependencies_assignees_and_unrelated_statuses_are_excluded(self):
        m, _ = machine([ticket(1, labels=["needs-human"]), ticket(2, labels=["on-hold"]), ticket(3, assignees=["x"]),  # the signal label decides nothing
                        ticket(4, body="Depends on #9"), issue(9, ["status:ready", "level:story"]), ticket(5, status="done"),
                        ticket(6, status="merged")])
        found = m.pool("build", 5)
        reasons = {e["number"]: e["reason"] for e in found["excluded"]}
        self.assertEqual(reasons, {2: "on-hold", 3: "assigned", 4: "depends-on-open"})
        self.assertEqual(sorted(c["number"] for c in found["candidates"]), [1, 9])

    def test_a_task_created_without_a_type_takes_its_parents(self):
        m, gh = machine([issue(1, ["level:story", "type:tech", "status:planned"])])
        made = m.ticket_create("task", None, "t", "b", "ready", parent=1)
        self.assertIn("type:tech", made["labels"])
        with self.assertRaises(pilot.Refused):
            m.ticket_create("task", None, "t", "b", "ready")  # no parent, no type

    def test_reconcile_marks_merged_and_reopens_a_ticket_github_closed_at_the_merge(self):
        m, gh = machine([ticket(5, status="reviewing", state="closed")])
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5"}]
        out = m.reconcile()
        self.assertEqual(out["tickets"], [5])
        self.assertEqual((gh.store[5]["state"], "status:merged" in names(gh.store[5])), ("open", True))

    def test_a_merged_ticket_is_unassigned_so_the_recette_pool_takes_it(self):
        for how in ("merge", "reconcile"):
            m, gh = machine([ticket(5, status="reviewing", assignees=["bot"])])
            if how == "merge":
                gh.get_pull = lambda n: {"number": n, "head": {"sha": "a"}, "body": "Ticket: #5"}
                gh.check_runs = lambda sha: []
                gh.merge_pull = lambda n, method: {"merged": True, "sha": "d"}
                m.pr_merge(9)
            else:
                gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5"}]
                m.reconcile()
            self.assertEqual(normalize_assignees(gh.store[5]), [])  # the Recette takes unassigned tickets only

    def test_a_ticket_closed_at_the_merge_while_already_merged_is_reopened(self):
        m, gh = machine([ticket(5, status="merged", state="closed")])
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5"}]
        self.assertEqual(m.reconcile()["tickets"], [5])
        self.assertEqual(gh.store[5]["state"], "open")
        m, gh = machine([ticket(5, status="reviewing")])  # `Ticket: #N` next to `Closes #N`: GitHub closes it after the script marked it merged
        gh.get_pull = lambda n: {"number": n, "head": {"sha": "a"}, "body": "Ticket: #5\nCloses #5"}
        gh.check_runs = lambda sha: []
        gh.merge_pull = lambda n, method: gh.store[5].update(state="closed") or {"merged": True, "sha": "d"}
        m.pr_merge(9)
        self.assertEqual(gh.store[5]["state"], "open")  # reopened at once when GitHub had closed it before the marking
        gh.store[5]["state"] = "closed"  # ... or closed right after it
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5\nCloses #5"}]
        m.reconcile()
        self.assertEqual((gh.store[5]["state"], "status:merged" in names(gh.store[5])), ("open", True))

    def test_reconcile_ends_the_open_build_run_of_a_ticket_merged_by_hand(self):
        m, gh = machine([ticket(5, status="reviewing"), ticket(6, status="reviewing")])
        for n in (5, 6):
            m.run_start("build", n)
            c, r = m._run_comment(n)  # waiting at the final gate, the signal raised
            r.update(step="final-gate", state="waiting-human", awaiting={"kind": "gate", "step": "final-gate"})
            m._run_write(n, c, r)
        self.assertIn("needs-human", names(gh.store[5]))
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5\nTicket: #6"}]
        _cid, rec = m._run_comment(6)
        rec["question"] = {"step": rec["step"], "text": "Q?", "at": "x"}
        m._run_write(6, _cid, rec)
        out = m.reconcile()
        self.assertEqual((out["runs_ended"], out["runs_open"]), ([5], [6]))
        self.assertEqual(m._run_comment(5)[1]["result"], "merged-by-hand")
        self.assertNotIn("needs-human", names(gh.store[5]))
        self.assertEqual(m.reconcile()["runs_ended"], [])

    def test_reconcile_ends_a_run_left_open_by_a_question_once_it_is_answered(self):
        m, gh = machine([ticket(5, status="reviewing")])
        m.run_start("build", 5)
        c, r = m._run_comment(5)
        r.update(step="final-gate", state="waiting-human", awaiting={"kind": "gate", "step": "final-gate"},
                 question={"step": "final-gate", "text": "Q?", "at": "x"})
        m._run_write(5, c, r)
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5"}]
        self.assertEqual(m.reconcile()["runs_open"], [5])  # the ticket is `merged` now, the run still open
        c, r = m._run_comment(5)
        r.pop("question")
        m._run_write(5, c, r)
        self.assertEqual(m.reconcile()["runs_ended"], [5])  # the second call still reaches the run

    def test_reconcile_ignores_a_run_issue_that_is_not_the_merged_tickets_build(self):
        m, gh = machine([issue(1, ["run:express"]), ticket(5, status="building")])
        m.run_start("express", 1)
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5"}]
        out = m.reconcile()
        self.assertEqual((out["tickets"], out["runs_ended"]), ([5], []))
        self.assertNotEqual(m._run_comment(1)[1]["state"], "done")

    def test_reconcile_reads_a_legacy_closing_keyword_but_pr_merge_does_not(self):
        for state in ("open", "closed"):
            m, gh = machine([ticket(5, status="building", state=state)])
            gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "closes #5"}]
            self.assertEqual(m.reconcile()["tickets"], [5])
            self.assertEqual((gh.store[5]["state"], "status:merged" in names(gh.store[5])), ("open", True))
        m, gh = machine([ticket(5, status="building")])
        gh.get_pull = lambda n: {"number": n, "head": {"sha": "a"}, "body": "Closes #5"}
        gh.check_runs = lambda sha: []
        with self.assertRaises(pilot.Refused):
            m.pr_merge(9, require_ticket=True)

    def test_a_legacy_ticket_is_left_by_the_merge_and_reconcile(self):
        m, gh = machine([ticket(5, status="reviewing", labels=["legacy"])])
        gh.closed = [{"number": 9, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #5"}]
        out = m.reconcile()
        self.assertEqual((out["tickets"], out["left"]), ([], [{"issue": 5, "reason": "legacy"}]))
        self.assertIn("status:reviewing", names(gh.store[5]))
        with self.assertRaises(pilot.Refused):
            m.ticket_merged(5)

    def test_the_final_gate_refuses_a_reject_without_a_remark(self):
        m, gh = machine([ticket(5, status="reviewing")])
        m.run_start("build", 5)
        cid, rec = m._run_comment(5)
        rec["step"] = "final-gate"
        m._run_write(5, cid, rec)
        for label in ("review", "modification"):
            with self.assertRaises(pilot.Refused) as caught:
                m.run_advance(5, "reject:" + label, note="  ")
            self.assertEqual(caught.exception.payload["reason"], "note-required")
        self.assertEqual(m.run_advance(5, "reject:review", note="ask the architect")["step"]["id"], "extra-review")

    def test_a_story_set_done_closes_its_merged_tasks_with_it(self):
        gh_issues = [ticket(1, status="merged"), ticket(2, status="merged", level="task"), ticket(3, status="building", level="task")]
        m, gh = machine(gh_issues, subs={1: [2, 3]})
        out = m.set(1, "done")
        self.assertEqual(out["tasks_done"], [2])
        self.assertEqual([e["n"] for e in out["tasks_done_events"]], [2])
        self.assertEqual((gh.store[1]["state"], gh.store[2]["state"], gh.store[3]["state"]), ("closed", "closed", "open"))
        self.assertIn("status:done", names(gh.store[2]))
        m, gh = machine([ticket(1, status="merged"), ticket(2, status="merged", level="task", labels=["type:tech"])], subs={1: [2]})
        m.gh.store[2]["labels"] = [l for l in m.gh.store[2]["labels"] if l["name"] != "type:feature"]
        self.assertNotIn("tasks_done", m.set(1, "done"))  # a tech task of a feature story waits for human T's own Recette
        self.assertEqual(gh.store[2]["state"], "open")

    def test_a_dependency_on_a_merged_ticket_is_resolved_though_the_issue_is_still_open(self):
        m, _ = machine([ticket(4, body="Depends on #9"), issue(9, ["status:merged", "level:story"]),
                        ticket(5, body="Depends on #8"), issue(8, ["status:building", "level:story"])])
        found = m.pool("build", 5)
        reasons = {e["number"]: e["reason"] for e in found["excluded"]}
        self.assertEqual(reasons.get(5), "depends-on-open")
        self.assertNotIn(4, reasons)

    def test_a_resumable_ticket_needs_can_resume(self):
        m, _ = machine([ticket(1, status="building", assignees=["x"], labels=["can-resume"]),
                        ticket(2, status="building", assignees=["x"])])
        found = m.pool("build", 5)
        self.assertEqual([c["number"] for c in found["candidates"]], [1])
        self.assertEqual(found["candidates"][0]["pool"], "resumable")
        self.assertEqual(found["excluded"][0]["reason"], "in-progress-without-can-resume")

    def test_a_workflow_that_claims_nothing_has_no_pool(self):
        m, _ = machine([])
        with self.assertRaises(pilot.Refused):
            m.pool("report", 5)


class ResolveTests(unittest.TestCase):
    def test_stop_reasons(self):
        m, _ = machine([ticket(1, state="closed"), ticket(2, labels=["on-hold"]), ticket(3, status="merged"),
                        issue(4, ["status:ready"], pr=True), ticket(5, assignees=["x"])])
        self.assertEqual(m.resolve("build", 99)["reason"], "not-found")
        self.assertEqual(m.resolve("build", 1)["reason"], "closed")
        self.assertEqual(m.resolve("build", 2)["reason"], "flagged")
        self.assertEqual(m.resolve("build", 3)["reason"], "wrong-status")
        self.assertEqual(m.resolve("build", 4)["action"], "manual")
        self.assertEqual(m.resolve("build", 5)["reason"], "assigned")

    def test_claim_resume_and_the_dependency_gate(self):
        m, _ = machine([ticket(1), ticket(2, body="Depends on #1"), ticket(3, status="building", labels=["can-resume"], assignees=["x"]),
                        ticket(4, status="building", assignees=["x"])])
        self.assertEqual(m.resolve("build", 1)["action"], "claim-fresh")
        self.assertEqual(m.resolve("build", 2)["reason"], "depends-on-open")
        self.assertEqual(m.resolve("build", 3)["action"], "resume-cleared")
        self.assertEqual(m.resolve("build", 4)["action"], "ask-resume")
        self.assertEqual(m.resolve("build", 4, resume=True)["action"], "resume-orphaned")
        self.assertEqual(m.resolve("plan", 1)["reason"], "wrong-status")  # not to-plan

    def test_an_epic_or_a_planned_story_descends_into_its_open_tasks(self):
        m, _ = machine([issue(1, ["level:epic", "status:planned"]), ticket(2, status="planned", labels=[]),
                        ticket(3, level="task"), ticket(4, level="task", state="closed")], subs={1: [2], 2: [3, 4]})
        out = m.resolve("build", 1)
        self.assertEqual((out["action"], out["pick"]["number"]), ("descend", 3))


class ClaimTests(unittest.TestCase):
    def test_a_fresh_claim_assigns_and_swaps_the_status_in_one_write(self):
        m, gh = machine([ticket(1)])
        out = m.claim("build", 1, "fresh")
        self.assertTrue(out["claimed"])
        self.assertEqual(names(gh.store[1]), ["level:story", "status:building", "type:feature"])
        self.assertEqual(gh.store[1]["assignees"], [{"login": "bot"}])
        self.assertEqual(out["event"]["action"], "claim:fresh")
        self.assertEqual(len([c for c in gh.calls if c[0] == "patch"]), 1)

    def test_refusals(self):
        m, _ = machine([ticket(1, assignees=["x"]), ticket(2, labels=["on-hold"]), ticket(3, status="merged"), ticket(4, state="closed")])
        for number, reason in ((1, "not-claimable"), (2, "flagged"), (3, "not-claimable"), (4, "closed"), (9, "not-found")):
            with self.assertRaises(pilot.Refused) as caught:
                m.claim("build", number, "fresh")
            self.assertEqual(caught.exception.payload["reason"], reason)

    def test_a_lost_race_is_reported(self):
        m, gh = machine([ticket(1)])
        gh.after_patch = lambda g: g.store[1].update(assignees=[{"login": "other"}])
        with self.assertRaises(pilot.Refused) as caught:
            m.claim("build", 1, "fresh")
        self.assertEqual(caught.exception.payload["reason"], "lost-race")

    def test_resume_modes(self):
        m, gh = machine([ticket(1, status="building", assignees=["x"]), ticket(2, status="building", assignees=["x"], labels=["can-resume"])])
        self.assertTrue(m.claim("build", 1, "resume-orphaned")["claimed"])
        self.assertEqual(gh.store[1]["assignees"], [{"login": "bot"}])
        out = m.claim("build", 2, "resume-cleared")
        self.assertNotIn("can-resume", out["labels"])
        self.assertEqual(gh.store[2]["assignees"], [{"login": "x"}])  # already claimed: only the signal is consumed


class SetTests(unittest.TestCase):
    def test_status_swap_unassign_and_close(self):
        m, gh = machine([ticket(1, status="building", assignees=["x"])])
        out = m.set(1, "reviewing", "none", close=True)
        self.assertEqual((out["status"], out["assignees"], out["state"]), ("status:reviewing", [], "closed"))
        self.assertNotIn("warning", out)

    def test_unknown_status_and_unexpected_transitions(self):
        m, _ = machine([ticket(1)])
        with self.assertRaises(pilot.Refused):
            m.set(1, "dev-ready")
        self.assertEqual(m.set(1, "done")["warning"]["code"], "unexpected-transition")

    def test_assignees_are_left_alone_unless_asked(self):
        m, gh = machine([ticket(1, assignees=["x"])])
        m.set(1, "building")
        self.assertEqual(gh.store[1]["assignees"], [{"login": "x"}])


class SignalTests(unittest.TestCase):
    def test_the_signal_helper_comments_first_and_sets_or_clears_the_label(self):
        m, gh = machine([ticket(1)])
        self.assertTrue(m._set_signal(1, True, "why and what is needed"))
        self.assertEqual([c[0] for c in gh.calls], ["comment", "patch"])  # comment first
        self.assertIn("needs-human", names(gh.store[1]))
        self.assertTrue(m._set_signal(1, False))
        self.assertNotIn("needs-human", names(gh.store[1]))
        self.assertFalse(m._set_signal(99, True, "no such issue"))  # best effort: never raises

    def test_flag_and_unflag_are_not_commands(self):
        for cmd in ("flag", "unflag"):
            with self.assertRaises(SystemExit):
                pilot.build_parser().parse_args([cmd, "1", "--comment", "x"])

    def test_a_ticket_with_the_label_and_no_run_is_an_ordinary_ticket(self):
        m, _ = machine([ticket(1, labels=["needs-human"])])
        self.assertEqual(m.resolve("build", 1)["action"], "claim-fresh")
        self.assertEqual(m.claim("build", 1, "fresh")["claimed"], True)


class RunTests(unittest.TestCase):
    def start(self, workflow="need", **kw):
        m, gh = machine([])
        return m, gh, m.run_start(workflow, **kw)

    def test_a_run_without_a_ticket_gets_its_own_issue_and_one_json_comment(self):
        m, gh, out = self.start(title="search")
        n = out["run"]
        self.assertIn("run:need", names(gh.store[n]))
        self.assertEqual(gh.store[n]["assignees"], [{"login": "bot"}])
        self.assertEqual(out["step"]["id"], "start")
        shown = m.run_show(n)
        self.assertEqual((shown["state"], shown["current"]["id"]), ("waiting-human", "start"))  # a human step: the run waits there
        self.assertEqual((shown["awaiting"], out["waiting"]), ({"kind": "input", "step": "start"},) * 2)
        self.assertEqual((out["event"]["state"], out["event"]["awaiting"]), ("waiting-human", {"kind": "input", "step": "start"}))
        self.assertEqual(m.run_advance(n, "ok")["state"], "running")  # the human's result: the run leaves the wait
        self.assertNotIn("awaiting", m.run_show(n))

    def test_a_second_run_on_a_ticket_in_progress_is_refused(self):
        m, gh = machine([ticket(1)])
        m.run_start("plan", 1)
        with self.assertRaises(pilot.Refused) as caught:
            m.run_start("plan", 1)
        self.assertEqual(caught.exception.payload["reason"], "run-in-progress")

    def advance_to(self, m, n, target, results):
        for r in results:
            out = m.run_advance(n, r)
        self.assertEqual(m.run_show(n)["step"], target)
        return out

    def test_skip_is_refused_on_any_step_but_a_human_optional_one(self):
        m, gh, out = self.start()
        n = out["run"]
        m.run_advance(n, "ok")  # audit: an agent step
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "skip")
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["step"], caught.exception.payload["kind"]),
                         ("skip-not-allowed", "audit", "agent"))
        self.assertEqual(m.run_show(n)["step"], "audit")
        self.advance_to(m, n, "challenge", ["ok"])
        self.assertEqual(m.run_advance(n, "skip")["state"], "running")  # human-optional: the runner's to skip

    def test_ok_skip_and_loop_follow_the_data(self):
        m, gh, out = self.start()
        n = out["run"]
        self.advance_to(m, n, "challenge", ["ok", "ok"])
        out = m.run_advance(n, "loop")  # a human revised the need: back to the audit
        self.assertEqual(out["step"]["id"], "audit")
        self.advance_to(m, n, "write", ["ok", "skip"])

    def test_a_failing_validator_returns_twice_then_opens_the_gate(self):
        m, gh, out = self.start()
        n = out["run"]
        self.advance_to(m, n, "check", ["ok", "ok", "skip", "ok"])  # the question step is skipped by the engine
        for expected in (1, 2):
            out = m.run_advance(n, "fail")
            self.assertEqual((out["step"]["id"], out["loops"]["check"]), ("write", expected))
            m.run_advance(n, "ok")
        out = m.run_advance(n, "fail")
        self.assertEqual(out["step"]["id"], "gate")
        self.assertEqual((out["state"], out["waiting"]), ("waiting-human", {"kind": "gate", "step": "gate"}))  # the gate is a human's
        self.assertEqual(m.run_show(n)["data"]["escalated"], {"from": "check", "failures": 3})  # the gate shows the failures
        self.assertEqual(m.run_advance(n, "ok")["state"], "running")
        self.assertNotIn("escalated", m.run_show(n)["data"])  # the human decided: history only

    def test_without_a_gate_the_escalation_waits_for_a_human(self):
        m, gh = machine([ticket(1)])
        n = m.run_start("build", 1)["run"]
        self.advance_to(m, n, "check", ["ok", "ok"])
        for _ in range(2):
            m.run_advance(n, "fail")
            m.run_advance(n, "ok")
        out = m.run_advance(n, "fail")
        self.assertEqual(out["state"], "waiting-human")
        self.assertEqual(out["escalated"]["from"], "check")
        self.assertNotIn("step", out)

    def test_a_gate_sends_the_work_where_its_label_says(self):
        m, gh, out = self.start()
        n = out["run"]
        self.advance_to(m, n, "gate", ["ok", "ok", "skip", "ok", "ok", "ok", "ok"])
        self.assertEqual(m.run_advance(n, "reject:wording")["step"]["id"], "write")
        self.advance_to(m, n, "gate", ["ok", "ok", "ok", "ok"])
        self.assertEqual(m.run_advance(n, "reject:substance")["step"]["id"], "start")
        with self.assertRaises(pilot.Refused):
            m.run_advance(n, "reject:nonsense")

    def test_the_executant_picks_the_alternative_and_skips_the_other(self):
        for executant, expected in (("human", "run-human"), ("ai", "run-ai")):
            m, gh = machine([ticket(1, status="merged")])
            n = m.run_start("accept", 1, data={"executant": executant})["run"]
            for _ in range(3):
                m.run_advance(n, "ok")  # eligibility, plan, checks of the plan
            self.assertEqual(m.run_advance(n, "ok")["step"]["id"], expected)
            self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "dossier")  # the other alternative is skipped

    def test_an_end_closes_a_run_issue_but_not_a_ticket(self):
        m, gh, out = self.start()
        n = out["run"]
        m.run_end(n, "ok")
        self.assertEqual(gh.store[n]["state"], "closed")
        m2, gh2 = machine([ticket(1, status="merged")])
        t = m2.run_start("accept", 1)["run"]
        m2.run_end(t, "ok", {"version": "1"})
        self.assertEqual(gh2.store[1]["state"], "open")
        self.assertEqual(m2.run_show(1)["record"], {"version": "1"})
        with self.assertRaises(pilot.Refused):
            m2.run_advance(1, "ok")

    def test_a_stray_needs_human_label_does_not_refuse_a_resume(self):
        m, gh = machine([ticket(1, labels=["needs-human"])])
        m.run_start("plan", 1)
        self.assertEqual(m.run_resume(1)["state"], "running")

    def test_an_assumption_and_data_are_kept(self):
        m, gh, out = self.start()
        n = out["run"]
        m.run_note(n, assumption="default: 3 words max", data={"executant": "ai"})
        shown = m.run_show(n)
        self.assertEqual(shown["assumptions"], ["default: 3 words max"])
        self.assertEqual(shown["data"]["executant"], "ai")


class AskDataTests(unittest.TestCase):
    """`ask`: the agent steps that may stop to ask a human, and the human-optional step that takes the question."""

    ASKING = {("build", "implement"), ("need", "write"), ("plan", "write"), ("express", "write"),
              ("proto", "build"), ("technical-frame", "implement"), ("design-system", "implement"), ("accept", "run-ai")}

    def test_the_agent_steps_that_may_ask_are_exactly_the_validated_list(self):
        wfs = pilot.load_workflows()
        found = {(wid, s["id"]) for wid, wf in wfs.items() for s in wf["steps"] if s.get("ask")}
        self.assertEqual(found, self.ASKING)
        for wid, sid in found:
            step = next(s for s in wfs[wid]["steps"] if s["id"] == sid)
            ask = next(s for s in wfs[wid]["steps"] if s["id"] == step["ask"])
            self.assertEqual((step["kind"], ask["kind"], ask["open_if"]), ("agent", "human-optional", "blocked"))
        express = {s["id"]: s for s in wfs["express"]["steps"]}
        self.assertEqual(express["write"]["ask"], "ask")

    def test_every_blocked_step_is_named_by_an_ask_and_loops_back(self):
        for wid, wf in pilot.load_workflows().items():
            asked = {s.get("ask") for s in wf["steps"]}
            for s in wf["steps"]:
                if s.get("open_if") == "blocked":
                    self.assertIn(s["id"], asked, (wid, s["id"]))
                    self.assertTrue(s.get("loop_to"))

    def test_the_accept_question_hands_over_to_the_human_executant(self):
        steps = {s["id"]: s for s in pilot.load_workflows()["accept"]["steps"]}
        self.assertEqual((steps["run-ai"]["ask"], steps["ask"]["loop_to"], steps["run-human"]["alt_of"]), ("ask", "run-human", "run-ai"))

    def test_no_step_id_is_left_in_french(self):
        ids = {s["id"] for wf in pilot.load_workflows().values() for s in wf["steps"]}
        self.assertEqual(ids & {"idee", "attente-du-design-system", "proto-accepte", "question-du-designer"}, set())
        self.assertEqual([s["id"] for s in pilot.load_workflows()["proto"]["steps"]][-2:], ["wait-design-system", "end"])

    def codes(self, mutate):
        wfs = pilot.load_workflows()
        mutate(wfs)
        return {p["code"] for p in pilot.workflow_problems(wfs)}

    def test_workflow_check_reports_an_ask_that_names_nothing(self):
        def unknown(w):
            w["build"]["steps"][1]["ask"] = "nowhere"
        self.assertIn("unknown-ask", self.codes(unknown))

    def test_workflow_check_reports_an_ask_that_names_a_step_not_opened_by_blocked(self):
        def wrong(w):
            w["build"]["steps"][1]["ask"] = "validate"
        self.assertIn("ask-not-blocked-step", self.codes(wrong))

        def other_open_if(w):
            next(s for s in w["need"]["steps"] if s["id"] == "ask")["open_if"] = "delta-not-empty"
        self.assertIn("ask-not-blocked-step", self.codes(other_open_if))

    def test_workflow_check_reports_ask_on_a_step_that_is_not_an_agent(self):
        def not_agent(w):
            next(s for s in w["need"]["steps"] if s["id"] == "check")["ask"] = "ask"
        self.assertIn("ask-on-non-agent", self.codes(not_agent))

    def test_workflow_check_reports_a_blocked_step_no_ask_names(self):
        def drop(w):
            del next(s for s in w["plan"]["steps"] if s["id"] == "write")["ask"]
        self.assertIn("unasked-step", self.codes(drop))

    def test_workflow_check_reports_a_blocked_step_that_loops_nowhere(self):
        def no_loop(w):
            del next(s for s in w["plan"]["steps"] if s["id"] == "ask")["loop_to"]
        self.assertIn("blocked-step-without-loop", self.codes(no_loop))


class RunQuestionTests(unittest.TestCase):
    """A question is a gate of the run: recorded, answered through the run, never an agent stop."""

    def build_run(self, to="implement"):
        m, gh = machine([ticket(1, status="building", assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        out = m.run_advance(n, "ok")
        self.assertEqual(out["step"]["id"], to)
        return m, gh, n

    def test_blocked_records_the_question_waits_and_signals(self):
        m, gh, n = self.build_run()
        out = m.run_advance(n, "blocked", question="Which currency rounding?")
        self.assertEqual((out["state"], out["step"]["id"]), ("waiting-human", "ask"))
        self.assertEqual(out["checkpoint"], "nothing-to-park")  # no repository here: the engine saves nothing and says so
        self.assertEqual(out["waiting"], {"kind": "question", "step": "ask", "from": "implement", "text": "Which currency rounding?"})
        shown = m.run_show(n)
        self.assertEqual((shown["state"], shown["step"]), ("waiting-human", "ask"))
        self.assertEqual({k: shown["question"][k] for k in ("step", "text")}, {"step": "implement", "text": "Which currency rounding?"})
        self.assertIn("at", shown["question"])
        self.assertIn("needs-human", names(gh.store[1]))
        self.assertTrue(any("Which currency rounding?" in text for _n, text in gh.posted if "pilot:run" not in text))  # the visible comment
        self.assertEqual(out["event"]["question"], "Which currency rounding?")

    def test_blocked_is_refused_where_the_step_cannot_ask(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "ok")  # validate
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "blocked", question="?")
        self.assertEqual(caught.exception.payload["reason"], "no-ask-here")
        self.assertIn("--assumption", caught.exception.payload["hint"])
        self.assertEqual(m.run_show(n)["state"], "running")
        self.assertNotIn("needs-human", names(gh.store[1]))

    def test_blocked_needs_its_question(self):
        m, gh, n = self.build_run()
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "blocked", question="  ")
        self.assertEqual(caught.exception.payload["reason"], "question-required")

    def test_a_failure_to_label_does_not_fail_the_call(self):
        m, gh, n = self.build_run()

        def broken(*_a, **_k):
            raise pilot.GhError("gh: label denied")
        gh.patch_issue = broken
        out = m.run_advance(n, "blocked", question="Which rounding?")
        self.assertEqual(out["state"], "waiting-human")
        self.assertFalse(m._run_comment(n)[1].get("signal"))  # not mirrored: retried at the next write
        self.assertEqual(m.run_show(n)["question"]["text"], "Which rounding?")

    def test_a_record_without_signal_adopts_the_label_without_a_second_comment_and_clears_a_stale_one(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")
        cid, record = m._run_comment(n)
        del record["signal"]  # written before v7: the label is there, the record does not say so
        m._run_write(n, cid, record)
        self.assertEqual(sum(1 for num, t in gh.posted if num == n and "waits at" in t), 1)  # still one comment: not posted again
        self.assertTrue(m._run_comment(n)[1]["signal"])
        m.run_answer(n, "Round half up")
        cid, record = m._run_comment(n)
        record["state"] = "running"
        del record["signal"]
        m._run_write(n, cid, record)
        self.assertNotIn("needs-human", names(gh.store[n]))  # a stale label of a run that no longer waits is removed

    def test_nothing_advances_while_a_question_is_open(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "ok")
        self.assertEqual(caught.exception.payload["reason"], "question-open")

    def test_resume_shows_the_open_question_label_or_not_and_advance_stays_refused(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")
        for label in (True, False):
            if not label:
                gh.store[1]["labels"] = [l for l in gh.store[1]["labels"] if l["name"] != "needs-human"]  # a human removed the label by hand
            out = m.run_resume(n)
            self.assertEqual(out["state"], "waiting-human")
            self.assertEqual(out["ask_human"], {"kind": "question", "step": "ask", "text": "Which rounding?"})
            with self.assertRaises(pilot.Refused) as caught:
                m.run_advance(n, "ok")
            self.assertEqual(caught.exception.payload["reason"], "question-open")
            with self.assertRaises(pilot.Refused) as caught:
                m.run_end(n, "ok")
            self.assertEqual(caught.exception.payload["reason"], "question-open")
        self.assertEqual(m.run_show(n)["state"], "waiting-human")

    def test_a_label_added_or_removed_by_hand_changes_nothing(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")
        gh.store[1]["labels"] = [l for l in gh.store[1]["labels"] if l["name"] != "needs-human"]
        self.assertEqual(m.run_resume(n)["state"], "waiting-human")  # the record is the truth
        self.assertNotIn("needs-human", names(gh.store[1]))  # and a resume that moves nothing does not touch the label
        m.run_answer(n, "Half up")
        gh.store[1]["labels"].append({"name": "needs-human"})  # a stray label on a run that is not waiting
        self.assertEqual(m.run_resume(n)["state"], "running")

    def test_the_signal_is_idempotent_one_comment_and_no_flapping(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")
        comments = sum(1 for _n, text in gh.posted if "pilot:run" not in text)
        patches = sum(1 for c in gh.calls if c[0] == "patch")
        for _ in range(3):
            m.run_resume(n)
            m.run_note(n, assumption="- a | question: b | default: c")
        self.assertEqual(comments, sum(1 for _n, text in gh.posted if "pilot:run" not in text))
        self.assertEqual(patches, sum(1 for c in gh.calls if c[0] == "patch"))
        self.assertIn("needs-human", names(gh.store[1]))

    def test_the_answer_lives_in_the_run_and_the_producer_reruns_with_it(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")
        out = m.run_answer(n, "Round half up")
        self.assertEqual((out["state"], out["step"]["id"]), ("answered", "implement"))
        self.assertEqual([(a["step"], a["question"], a["answer"]) for a in out["step"]["answers"]], [("implement", "Which rounding?", "Round half up")])
        self.assertNotIn("needs-human", names(gh.store[1]))
        self.assertFalse(any("Round half up" in text for _n, text in gh.posted if "pilot:run" not in text))  # the removal adds no comment
        shown = m.run_show(n)
        self.assertNotIn("question", shown)
        self.assertEqual(shown["current"]["answers"][0]["answer"], "Round half up")
        self.assertIn("at", shown["answers"][0])
        resumed = m.run_resume(n)  # a session loss loses nothing: the record has the answer
        self.assertEqual((resumed["state"], resumed["current"]["answers"][0]["answer"]), ("running", "Round half up"))
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "check")
        self.assertNotIn("answers", m.run_show(n)["current"])  # only the step that asked receives them

    def test_an_answer_needs_a_question_and_a_text(self):
        m, gh, n = self.build_run()
        with self.assertRaises(pilot.Refused) as caught:
            m.run_answer(n, "anything")
        self.assertEqual(caught.exception.payload["reason"], "no-question")
        m.run_advance(n, "blocked", question="Which rounding?")
        with self.assertRaises(pilot.Refused) as caught:
            m.run_answer(n, " ")
        self.assertEqual(caught.exception.payload["reason"], "text-required")

    def test_the_answer_survives_a_failure_to_unlabel_and_the_next_write_retries(self):
        m, gh, n = self.build_run()
        m.run_advance(n, "blocked", question="Which rounding?")

        def broken(*_a, **_k):
            raise pilot.GhError("gh: denied")
        gh.patch_issue = broken
        out = m.run_answer(n, "Half up")
        self.assertEqual(out["state"], "answered")
        self.assertTrue(m._run_comment(n)[1]["signal"])  # still mirrored: retried at the next write
        self.assertEqual(m.run_show(n)["answers"][0]["answer"], "Half up")

    def test_a_run_without_a_ticket_signals_on_its_own_issue(self):
        m, gh = machine([])
        n = m.run_start("need", title="x")["run"]
        for result in ("ok", "ok", "skip"):
            m.run_advance(n, result)
        self.assertEqual(m.run_show(n)["step"], "write")
        m.run_advance(n, "blocked", question="Which audience?")
        self.assertIn("needs-human", names(gh.store[n]))
        self.assertEqual(m.run_show(n)["step"], "ask")
        self.assertEqual(m.run_answer(n, "Adults")["step"]["id"], "write")
        self.assertNotIn("needs-human", names(gh.store[n]))

    def test_the_engine_skips_a_step_only_blocked_opens(self):
        m, gh, n = self.build_run()
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "check")  # implement -> ask is skipped
        m2, gh2 = machine([])
        n2 = m2.run_start("express", title="x")["run"]
        for result in ("ok", "ok", "skip"):
            m2.run_advance(n2, result)
        self.assertEqual(m2.run_advance(n2, "ok")["step"]["id"], "check")  # write -> ask is skipped

    def test_each_asking_workflow_routes_the_question_and_the_answer(self):
        cases = (("plan", "write", "ask"), ("proto", "build", "ask"), ("technical-frame", "implement", "ask"),
                 ("design-system", "implement", "ask"))
        for wid, producer, ask in cases:
            m, gh = machine([])
            n = m.run_start(wid, title="x")["run"]
            cid, record = m._run_comment(n)
            record["step"] = producer
            m._run_write(n, cid, record)
            self.assertEqual(m.run_advance(n, "blocked", question="Q?")["step"]["id"], ask, wid)
            self.assertEqual(m.run_answer(n, "A")["step"]["id"], producer, wid)

    def test_a_question_on_the_ai_recette_hands_the_run_to_the_human_executant(self):
        m, gh = machine([ticket(1, status="merged")])
        n = m.run_start("accept", 1, data={"executant": "ai"})["run"]
        for _ in range(4):
            m.run_advance(n, "ok")  # eligibility, plan, checks of the plan, judge
        self.assertEqual(m.run_show(n)["step"], "run-ai")
        out = m.run_advance(n, "blocked", question="Which persona logs in?")
        self.assertEqual((out["state"], out["step"]["id"]), ("waiting-human", "ask"))
        out = m.run_answer(n, "The persona with a wheelchair")
        self.assertEqual((out["state"], out["step"]["id"]), ("answered", "run-human"))
        self.assertEqual(out["step"]["answers"][0]["answer"], "The persona with a wheelchair")
        self.assertEqual(m.run_show(n)["data"]["executant"], "human")
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "dossier")  # the question step is skipped after the human executant

    def test_an_accept_run_that_starts_human_never_meets_the_question_step(self):
        m, gh = machine([ticket(1, status="merged")])
        n = m.run_start("accept", 1, data={"executant": "human"})["run"]
        for _ in range(5):
            out = m.run_advance(n, "ok")
        self.assertEqual(out["step"]["id"], "dossier")


class ParkTests(unittest.TestCase):
    """`run park` saves the work of a run on `pilot-run/<n>`; `run restore` brings it back: real git, a local bare remote."""

    def sh(self, cwd, *args):
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                              env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def write(self, cwd, name, text):
        path = os.path.join(cwd, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def read(cwd, name):
        with open(os.path.join(cwd, name), encoding="utf-8") as handle:
            return handle.read()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote = os.path.join(self.tmp.name, "remote.git")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)
        self.sh(self.tmp.name, "init", "-q", "--bare", self.remote)
        self.sh(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        self.sh(self.work, "init", "-q")
        self.sh(self.work, "symbolic-ref", "HEAD", "refs/heads/main")
        self.write(self.work, "a.txt", "one\n")
        self.write(self.work, ".gitignore", "ignored.txt\n")
        self.sh(self.work, "add", "-A")
        self.sh(self.work, "commit", "-q", "-m", "init")
        self.sh(self.work, "remote", "add", "origin", self.remote)
        self.sh(self.work, "push", "-q", "-u", "origin", "main")
        self.here = os.getcwd()
        self.addCleanup(os.chdir, self.here)
        os.chdir(self.work)
        self.m, self.gh = machine([ticket(1, status="building", assignees=["bot"])])
        self.n = self.m.run_start("build", 1)["run"]
        self.m.run_advance(self.n, "ok")

    def clone(self):
        other = os.path.join(self.tmp.name, "other")
        self.sh(self.tmp.name, "clone", "-q", self.remote, other)
        return other

    def test_park_commits_what_is_not_ignored_on_the_run_branch_and_pushes_it(self):
        self.write(self.work, "a.txt", "two\n")
        self.write(self.work, "src/b.txt", "new\n")
        self.write(self.work, "ignored.txt", "secret\n")
        out = self.m.run_park(self.n)
        self.assertEqual((out["parked"], out["branch"], out["committed"], out["pushed"]), (True, f"pilot-run/{self.n}", True, True))
        self.assertEqual(self.sh(self.work, "log", "-1", "--format=%s", out["branch"]), f"wip(run {self.n}): build implement")
        files = self.sh(self.work, "ls-tree", "-r", "--name-only", out["branch"]).split()
        self.assertIn("src/b.txt", files)
        self.assertNotIn("ignored.txt", files)
        self.assertEqual(self.sh(self.work, "show", f"{out['branch']}:a.txt"), "two")
        self.assertEqual(self.sh(self.remote, "rev-parse", out["branch"]), out["commit"])  # pushed
        # the current branch, its index and the working tree are untouched
        self.assertEqual(self.sh(self.work, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(self.sh(self.work, "diff", "--cached", "--name-only"), "")
        self.assertEqual(self.read(self.work, "a.txt"), "two\n")
        shown = self.m.run_show(self.n)
        self.assertEqual((shown["branch"], shown["commit"], shown["parked"]["pushed"]), (out["branch"], out["commit"], True))

    def test_parking_twice_without_a_change_adds_no_commit_and_a_clean_tree_parks_nothing(self):
        nothing = self.m.run_park(self.n)
        self.assertEqual((nothing["parked"], nothing["reason"]), (False, "nothing-to-park"))
        self.assertEqual(self.sh(self.work, "branch", "--list", f"pilot-run/{self.n}"), "")
        self.write(self.work, "a.txt", "two\n")
        first = self.m.run_park(self.n)
        second = self.m.run_park(self.n)
        self.assertEqual((second["committed"], second["commit"]), (False, first["commit"]))
        self.write(self.work, "a.txt", "three\n")
        third = self.m.run_park(self.n)
        self.assertEqual(self.sh(self.work, "rev-parse", f"{third['commit']}^"), first["commit"])  # history stacks

    def test_a_clean_tree_never_overwrites_work_already_parked(self):
        self.write(self.work, "a.txt", "two\n")
        first = self.m.run_park(self.n)
        self.sh(self.work, "checkout", "-q", "a.txt")  # a new session starts clean, before restoring
        again = self.m.run_park(self.n)
        self.assertEqual((again["committed"], again["commit"]), (False, first["commit"]))

    def test_without_a_remote_the_work_is_still_committed_and_the_push_says_why(self):
        self.sh(self.work, "remote", "remove", "origin")
        self.write(self.work, "a.txt", "two\n")
        out = self.m.run_park(self.n)
        self.assertEqual((out["parked"], out["pushed"], out["push_error"]), (True, False, "no-remote"))
        self.assertEqual(self.sh(self.work, "show", f"{out['branch']}:a.txt"), "two")

    def test_a_refused_push_is_reported_not_raised(self):
        self.sh(self.work, "remote", "set-url", "origin", os.path.join(self.tmp.name, "missing.git"))
        self.write(self.work, "a.txt", "two\n")
        out = self.m.run_park(self.n)
        self.assertEqual((out["parked"], out["pushed"]), (True, False))
        self.assertTrue(out["push_error"])

    def test_every_advance_and_note_saves_the_work_on_the_run_branch(self):
        self.write(self.work, "src/one.txt", "step 1\n")
        out = self.m.run_advance(self.n, "ok")
        cp = out["checkpoint"]
        self.assertEqual((cp["ok"], cp["pushed"]), (True, True))
        self.assertEqual(self.sh(self.remote, "rev-parse", f"pilot-run/{self.n}"), cp["commit"])
        self.assertIn("src/one.txt", self.sh(self.work, "ls-tree", "-r", "--name-only", cp["commit"]).split())
        self.assertEqual(self.m.run_show(self.n)["commit"], cp["commit"])  # recorded in the run
        self.write(self.work, "src/two.txt", "note time\n")
        noted = self.m.run_note(self.n, assumption="- x | question: y | default: z")["checkpoint"]
        self.assertIn("src/two.txt", self.sh(self.work, "ls-tree", "-r", "--name-only", noted["commit"]).split())
        self.assertEqual(self.sh(self.work, "rev-parse", f"{noted['commit']}^"), cp["commit"])  # history stacks, one commit per change
        again = self.m.run_note(self.n, data={"k": 1})["checkpoint"]  # nothing changed: nothing new, nothing pushed again
        self.assertEqual((again["commit"], again["pushed"]), (noted["commit"], True))

    def test_a_clean_tree_checkpoints_nothing(self):
        self.assertEqual(self.m.run_advance(self.n, "ok")["checkpoint"], "nothing-to-park")
        self.assertEqual(self.m.run_note(self.n, data={"k": 1})["checkpoint"], "nothing-to-park")

    def test_a_checkpoint_never_fails_the_step(self):
        self.sh(self.work, "remote", "set-url", "origin", os.path.join(self.tmp.name, "missing.git"))
        self.write(self.work, "a.txt", "two\n")
        out = self.m.run_advance(self.n, "ok")
        self.assertEqual((out["ok"], out["checkpoint"]["ok"], out["checkpoint"]["pushed"]), (True, True, False))
        self.assertTrue(out["checkpoint"]["push_error"])
        self.sh(self.work, "remote", "remove", "origin")
        self.write(self.work, "a.txt", "three\n")
        out = self.m.run_advance(self.n, "ok")
        self.assertEqual((out["ok"], out["checkpoint"]["pushed"], out["checkpoint"]["push_error"]), (True, False, "no-remote"))
        self.assertEqual(self.sh(self.work, "show", f"pilot-run/{self.n}:a.txt"), "three")
        self.assertEqual(self.m.run_show(self.n)["step"], "judge")  # the run moved on all the same

    def test_a_checkpoint_before_restoring_is_reported_not_raised(self):
        self.write(self.work, "a.txt", "parked work\n")
        self.m.run_advance(self.n, "ok")
        other = self.clone()  # a new container that has not restored yet
        os.chdir(other)
        self.write(other, "b.txt", "fresh\n")
        out = self.m.run_advance(self.n, "ok")
        self.assertEqual((out["ok"], out["checkpoint"]["ok"], out["checkpoint"]["reason"]), (True, False, "restore-first"))
        self.assertEqual(self.sh(self.remote, "show", f"pilot-run/{self.n}:a.txt"), "parked work")  # the parked work is intact

    def test_a_question_then_a_session_loss_loses_neither_the_answer_nor_the_work(self):
        self.write(self.work, "a.txt", "half done\n")
        out = self.m.run_advance(self.n, "blocked", question="Which rounding?")
        self.assertEqual((out["checkpoint"]["ok"], out["checkpoint"]["pushed"]), (True, True))  # the engine saved it at the advance
        parked = self.m.run_park(self.n)
        self.assertEqual((parked["committed"], parked["commit"]), (False, out["checkpoint"]["commit"]))
        self.m.run_answer(self.n, "Half up")
        other = self.clone()  # a new container: a fresh clone of main
        os.chdir(other)
        resumed = self.m.run_resume(self.n)  # a new container: nothing says the earlier session is gone
        self.assertEqual((resumed["branch"], resumed["restore"]), (parked["branch"], f"python3 .pilot/pilot.py run restore {self.n}"))
        self.assertEqual(resumed["current"]["answers"][0]["answer"], "Half up")
        restored = self.m.run_restore(self.n)
        self.assertEqual((restored["merged"], restored["commit"]), ("fast-forward", parked["commit"]))
        self.assertEqual(self.read(other, "a.txt"), "half done\n")

    def test_restore_refuses_a_working_tree_that_differs_and_accepts_one_that_matches(self):
        self.write(self.work, "a.txt", "two\n")
        self.write(self.work, "b.txt", "new\n")
        self.m.run_park(self.n)
        other = self.clone()
        os.chdir(other)
        self.write(other, "a.txt", "mine\n")
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_restore(self.n)
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["paths"]), ("dirty-worktree", ["a.txt"]))
        self.assertEqual(self.read(other, "a.txt"), "mine\n")  # nothing was touched
        self.write(other, "a.txt", "two\n")  # the same content as the parked one
        self.write(other, "b.txt", "new\n")
        out = self.m.run_restore(self.n)
        self.assertEqual(out["merged"], "fast-forward")
        self.assertEqual(self.read(other, "b.txt"), "new\n")
        self.assertEqual(self.sh(other, "status", "--porcelain"), "")

    def test_restore_merges_when_the_branch_moved_on_and_keeps_both(self):
        self.write(self.work, "b.txt", "parked\n")
        self.m.run_park(self.n)
        other = self.clone()
        self.write(other, "c.txt", "main moved\n")
        self.sh(other, "add", "-A")
        self.sh(other, "commit", "-q", "-m", "main moved")
        os.chdir(other)
        out = self.m.run_restore(self.n)
        self.assertEqual(out["merged"], "merge")
        self.assertTrue(os.path.exists(os.path.join(other, "b.txt")) and os.path.exists(os.path.join(other, "c.txt")))
        self.assertEqual(self.m.run_restore(self.n)["merged"], "already")

    def test_restore_without_a_park_or_a_branch_is_refused(self):
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_restore(self.n)
        self.assertEqual(caught.exception.payload["reason"], "no-branch")
        cid, record = self.m._run_comment(self.n)
        record["branch"] = "pilot-run/999"
        self.m._run_write(self.n, cid, record)
        with self.assertRaises(pilot.Refused) as caught:
            self.m.run_restore(self.n)
        self.assertEqual(caught.exception.payload["reason"], "branch-missing")

    def test_run_end_deletes_nothing(self):
        self.write(self.work, "a.txt", "two\n")
        parked = self.m.run_park(self.n)
        self.m.run_end(self.n, "ok")
        self.assertEqual(self.sh(self.work, "rev-parse", parked["branch"]), parked["commit"])
        self.assertEqual(self.sh(self.remote, "rev-parse", parked["branch"]), parked["commit"])


class WorkflowGraphEngineTests(unittest.TestCase):
    """The graph `lint_pilot.workflow_edges` reads from the workflow data is the one `run_advance` and `run_answer` walk."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("lint_pilot", pathlib.Path(__file__).resolve().parent / "lint_pilot.py")
        cls.lint = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.lint)

    def land(self, m, wid, step, data=None, loops=None, question=None):
        n = m.run_start(wid, title="x")["run"]
        cid, record = m._run_comment(n)
        record.update({"step": step, "data": data or {}, "loops": loops or {}})
        if question:
            record.update({"question": question, "state": "waiting-human"})
        m._run_write(n, cid, record)
        return n

    DESIGN = "design/system.md"

    def with_design_system(self, present):
        """The coded condition of a wait step reads the working tree: a design system (a `design-entry` with a token) or none."""
        if present:
            os.makedirs("design", exist_ok=True)
            with open(self.DESIGN, "w", encoding="utf-8") as handle:
                handle.write("# Design system\n\n## Tokens\n\n- color.primary | light: #112233 | dark: #ddeeff\n")
        elif os.path.exists(self.DESIGN):
            os.remove(self.DESIGN)

    def outcome(self, out):
        if out["state"] == "waiting":
            return out["waiting"]["step"]  # held at a wait step by its coded condition
        if out["state"] == "done":
            return self.lint.DONE
        return self.lint.WAIT if out["state"] == "waiting-human" and "waiting" in out and out["waiting"]["kind"] == "escalation" else out["step"]["id"]

    def test_every_transition_of_every_workflow_is_the_one_the_engine_makes(self):
        wfs = pilot.load_workflows()
        for wid, wf in wfs.items():
            edges = self.lint.workflow_edges(wf["steps"])
            steps = wf["steps"]
            for i, s in enumerate(steps):
                results = [r for (sid, r) in edges if sid == s["id"]]
                for result in results:
                    for executant in ("ai", "human"):
                        with self.subTest(workflow=wid, step=s["id"], result=result, executant=executant):
                            self.addCleanup(self.with_design_system, False)
                            self.with_design_system(s["kind"] == "wait")  # a wait step leaves when its condition is met; others run without
                            m, gh = machine([])
                            data = {"executant": executant}
                            if result == "answer":
                                n = self.land(m, wid, s["id"], data, question={"step": next(a["id"] for a in steps if a.get("ask") == s["id"]), "text": "Q?", "at": "x"})
                                out = m.run_answer(n, "A")
                                got = {out["step"]["id"]}
                            elif result == "fail":
                                rule = s["on_fail"]
                                again = self.land(m, wid, s["id"], data)
                                first = self.outcome(m.run_advance(again, "fail"))
                                spent = self.land(m, wid, s["id"], data, loops={s["id"]: rule.get("max", 2)})
                                last = self.outcome(m.run_advance(spent, "fail"))
                                alt = next((x["id"] for x in steps if x.get("alt_of") == rule["to"]), None)
                                self.assertEqual(first, alt if executant == "human" and alt else rule["to"])
                                got = {first, last}
                            else:
                                n = self.land(m, wid, s["id"], data)
                                args = {"question": "Q?"} if result == "blocked" else {"note": "remark"} if result.startswith("reject:") else {}
                                got = {self.outcome(m.run_advance(n, result, **args))}
                            self.assertLessEqual(got, edges[(s["id"], result)])
                # the graph offers no transition the engine would refuse, and no result goes unmodelled
                m, gh = machine([])
                for result in ("loop", "blocked", "fail", "skip"):
                    if (s["id"], result) not in edges and not (result == "skip" and s["kind"] == "human-optional"):
                        n = self.land(m, wid, s["id"])
                        with self.assertRaises(pilot.Refused, msg=f"{wid}.{s['id']} {result}"):
                            m.run_advance(n, result, **({"question": "Q?"} if result == "blocked" else {}))


class CrossSessionResumeTests(unittest.TestCase):
    """A session ends, another one answers: the run continues from its record with nothing lost.

    A session is a fresh working directory (a new `git clone` of a local bare remote, as a new container has) driven through the
    CLI of `pilot-link-runner.md` (every call builds its own `Machine`); the GitHub side (`FakeGh`: issue, labels, comments, the
    `<!-- pilot:run -->` comment) and the remote are the only things sessions share."""

    EDGE = ("workflow", "started", "loops", "assumptions", "data")

    class Session:
        def __init__(self, case, path, sid=None):
            self.case, self.dir, self.sid = case, path, sid

        def cli(self, *argv, env=None):
            os.chdir(self.dir)
            args = pilot.build_parser().parse_args([str(a) for a in argv])
            named = {"CLAUDE_CODE_REMOTE_SESSION_ID": self.sid} if self.sid else {}
            try:
                with unittest.mock.patch.dict(os.environ, {**named, **(env or {})}):
                    return pilot.run(args, self.case.gh)
            except pilot.Refused as refusal:
                return refusal.payload

        def run(self, *argv):
            return self.cli("run", *argv)

        def ok(self, *argv):
            out = self.run(*argv)
            self.case.assertTrue(out.get("ok"), out)
            return out

        def asked(self, kind, number, step=None):
            """`run resume` of a run that waits for a human: not refused, it returns `ask_human` and the run stays `waiting-human`."""
            out = self.ok("resume", number)
            self.case.assertEqual(out["state"], "waiting-human", out)
            self.case.assertEqual(out["ask_human"]["kind"], kind, out)
            if step:
                self.case.assertEqual(out["ask_human"]["step"], step, out)
            return out

        def refused(self, reason, *argv):
            out = self.run(*argv)
            self.case.assertEqual((out.get("ok"), out.get("reason")), (False, reason), out)
            return out

        def write(self, name, text):
            self.case.write(self.dir, name, text)

        def read(self, name):
            return self.case.read(self.dir, name)

        def exists(self, name):
            return os.path.exists(os.path.join(self.dir, name))

        def advance(self, n, *plan):
            """`run advance` with each result, checking the step it returns (or the state when it ends the run)."""
            out = None
            for result, expect in plan:
                out = self.ok("advance", n, "--result", result)
                self.case.assertEqual(out["step"]["id"] if "step" in out else out["state"], expect, out)
            return out

    sh = ParkTests.sh
    write = ParkTests.write
    read = staticmethod(ParkTests.read)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote = os.path.join(self.tmp.name, "remote.git")
        seed = os.path.join(self.tmp.name, "seed")
        os.makedirs(seed)
        self.sh(self.tmp.name, "init", "-q", "--bare", self.remote)
        self.sh(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        self.sh(seed, "init", "-q")
        self.sh(seed, "symbolic-ref", "HEAD", "refs/heads/main")
        self.write(seed, "a.txt", "one\n")
        self.sh(seed, "add", "-A")
        self.sh(seed, "commit", "-q", "-m", "init")
        self.sh(seed, "remote", "add", "origin", self.remote)
        self.sh(seed, "push", "-q", "-u", "origin", "main")
        self.seed = seed
        self.gh = FakeGh([ticket(1, status="building", assignees=["bot"]), ticket(2, status="merged"),
                          ticket(3, status="building", assignees=["bot"])])
        self.here = os.getcwd()
        self.addCleanup(os.chdir, self.here)
        self.count = 0

    def session(self):
        """A new container: a fresh clone of `main`, a new process (no `Machine` survives a call)."""
        self.count += 1
        path = os.path.join(self.tmp.name, f"session{self.count}")
        self.sh(self.tmp.name, "clone", "-q", self.remote, path)
        return self.Session(self, path, f"cse_test{self.count}")

    def end(self, session):
        """The session is gone with its container: its working tree is deleted, only GitHub and the remote remain. Nothing marks
        the run: a later session just resumes it (whether the first is alive is the skills' and the cockpit's check)."""
        os.chdir(self.tmp.name)
        shutil.rmtree(session.dir)

    def labels(self, number=1):
        return names(self.gh.store[number])

    def kept(self, before, after):
        """What a resume must carry over: the identity of the run, loops, assumptions, data, and every history and answer entry so far."""
        for key in self.EDGE:
            self.assertEqual(after[key], before[key], key)
        for key in ("history", "answers"):
            self.assertEqual(after.get(key, [])[:len(before.get(key, []))], before.get(key, []), key)

    def drafted(self, s):
        s.write("src/draft.py", "def rounding():\n    pass  # half done\n")
        s.write("a.txt", "one\ndraft line\n")

    def build_until_question(self, s, issue=1, workflow="build"):
        """Session 1 of the build: steps, assumptions, data, loops, a draft in the tree, then the agent's QUESTION."""
        n = s.ok("start", workflow, "--issue", issue)["run"]
        s.advance(n, ("ok", "implement"))
        s.ok("note", n, "--assumption", "- locale fr-FR | question: which locale? | default: fr-FR")
        s.ok("note", n, "--data", '{"executant": "ai", "scope": "checkout"}')
        s.advance(n, ("ok", "check"), ("fail", "implement"))  # one loop spent
        three = s.ok("note", n, "--assumption", "- A | question: a | default: a", "--assumption", "- B | question: b | default: b",
                     "--assumption", "- C | question: c | default: c")
        self.assertEqual(three["assumptions"], 4)  # the first one, then A, B, C: none dropped
        s.ok("note", n, "--assumption", "- keep the legacy field | question: drop it? | default: keep")
        self.drafted(s)
        out = s.ok("advance", n, "--result", "blocked", "--question", "Which rounding for amounts: half up or banker's?")
        self.assertEqual((out["state"], out["step"]["id"]), ("waiting-human", "ask"))
        self.assertIn("needs-human", self.labels())
        self.assertEqual((out["checkpoint"]["ok"], out["checkpoint"]["pushed"]), (True, True))  # the draft is saved by the advance itself
        return n

    BUILD_REST = (("ok", "check"), ("ok", "judge"), ("ok", "validate"), ("ok", "review"), ("ok", "decision"), ("ok", "e2e"),
                  ("ok", "check-2"), ("ok", "pr-ci"), ("ok", "report"), ("ok", "final-gate"), ("ok", "merge"))

    # ---- a. the whole protocol across a lost session ------------------------------------------------------------
    def test_a_question_answered_in_a_new_session_resumes_with_nothing_lost(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        parked = s1.ok("park", n)
        self.assertEqual((parked["parked"], parked["pushed"]), (True, True))
        before = s1.ok("show", n)
        self.end(s1)

        s2 = self.session()  # a new container
        self.assertFalse(s2.exists("src/draft.py"))
        shown = s2.ok("show", n)
        self.assertEqual((shown["state"], shown["step"], shown["question"]["step"]), ("waiting-human", "ask", "implement"))
        self.assertEqual(shown["question"]["text"], "Which rounding for amounts: half up or banker's?")
        self.assertIn("needs-human", self.labels())
        self.assertNotEqual(s2.cli("resolve", "build", 1).get("reason"), "flagged")  # the label decides nothing
        self.assertEqual(s2.cli("resolve", "build", 1, "--resume")["action"], "resume-orphaned")
        self.assertTrue(s2.cli("claim", "build", 1, "--mode", "resume-orphaned")["claimed"])
        asked = s2.asked("question", 1, "ask")  # a resume is not refused: it shows the question to the human present
        self.assertEqual((asked["ask_human"]["text"],), (shown["question"]["text"],))
        self.assertEqual((asked["restore"], asked["branch"]), (f"python3 .pilot/pilot.py run restore {n}", f"pilot-run/{n}"))
        s2.refused("question-open", "advance", n, "--result", "ok")  # nothing moves until the answer

        answered = s2.ok("answer", n, "--text", "Half up, always")  # what the cockpit command does
        self.assertEqual((answered["state"], answered["step"]["id"]), ("answered", "implement"))
        self.assertNotIn("needs-human", self.labels())
        restored = s2.ok("restore", n)
        self.assertEqual((restored["merged"], restored["commit"]), ("fast-forward", parked["commit"]))
        self.assertEqual(s2.read("src/draft.py"), "def rounding():\n    pass  # half done\n")
        self.assertEqual(s2.read("a.txt"), "one\ndraft line\n")
        resumed = s2.ok("resume", n)
        self.assertEqual(resumed["restore"], f"python3 .pilot/pilot.py run restore {n}")
        self.assertEqual(resumed["current"]["id"], "implement")
        self.assertEqual([(a["step"], a["question"], a["answer"]) for a in resumed["current"]["answers"]],
                         [("implement", "Which rounding for amounts: half up or banker's?", "Half up, always")])
        self.assertEqual(resumed["loops"], {"check": 1})
        self.kept(before, s2.ok("show", n))
        self.assertEqual(s2.ok("show", n)["assumptions"], before["assumptions"])
        self.assertEqual(s2.ok("show", n)["data"], {"executant": "ai", "scope": "checkout"})
        # the work goes on to the end of the workflow, the answers only reach the step that asked
        s2.advance(n, *self.BUILD_REST)
        self.assertNotIn("answers", s2.ok("show", n)["current"])
        s2.ok("end", n, "--result", "ok")
        final = s2.ok("show", n)
        self.assertEqual((final["state"], final["assumptions"], final["loops"]), ("done", before["assumptions"], {"check": 1}))
        self.assertEqual(len(final["answers"]), 1)

    def test_the_two_assumptions_are_still_shown_at_the_gate_after_a_lost_session(self):
        s1 = self.session()
        n = s1.ok("start", "need", "--title", "search")["run"]
        s1.advance(n, ("ok", "audit"), ("ok", "challenge"), ("skip", "write"))
        s1.ok("note", n, "--assumption", "- audience adults | question: which audience? | default: adults")
        out = s1.ok("advance", n, "--result", "blocked", "--question", "Which scope?")
        self.assertEqual(out["step"]["id"], "ask")
        s1.write("wiki/draft.md", "# draft\n")
        s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        self.assertEqual(s2.ok("answer", n, "--text", "Whole catalog")["step"]["id"], "write")
        s2.ok("restore", n)
        self.assertTrue(s2.exists("wiki/draft.md"))
        s2.ok("note", n, "--assumption", "- tone neutral | question: which tone? | default: neutral")
        s2.advance(n, ("ok", "check"), ("ok", "judge"), ("ok", "validate"), ("ok", "gate"))
        gate = s2.ok("show", n)
        self.assertEqual(gate["current"]["kind"], "human-gate")
        self.assertEqual([a.split(" |")[0] for a in gate["assumptions"]], ["- audience adults", "- tone neutral"])
        self.assertEqual(gate["answers"][0]["answer"], "Whole catalog")
        s2.advance(n, ("ok", "group"), ("ok", "check-2"), ("ok", "gate-2"), ("ok", "end"))
        s2.ok("end", n, "--result", "ok")

    # ---- b. two stops in a row ------------------------------------------------------------------------------------
    def test_a_second_session_that_only_looks_and_stops_neither_overwrites_nor_loses_the_park(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        first = s1.ok("park", n)
        before = s1.ok("show", n)
        self.end(s1)

        s2 = self.session()  # looks, cannot do anything, stops: a clean tree parks nothing and keeps the record's branch
        s2.asked("question", 1)
        idle = s2.ok("park", n)
        self.assertEqual((idle["parked"], idle["reason"]), (False, "nothing-to-park"))
        record = s2.ok("show", n)
        self.assertEqual((record["branch"], record["commit"]), (first["branch"], first["commit"]))
        self.end(s2)

        s3 = self.session()
        s3.ok("answer", n, "--text", "Banker's")
        s3.ok("restore", n)
        self.assertEqual(s3.read("src/draft.py"), "def rounding():\n    pass  # half done\n")
        self.kept(before, s3.ok("resume", n))

    def test_a_second_park_after_a_restore_keeps_the_first_work_and_adds_the_new(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        first = s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        s2.ok("restore", n)
        again = s2.ok("park", n)  # restored and untouched: nothing new, the first park stands
        self.assertEqual((again["parked"], again.get("reason")), (False, "nothing-to-park"))
        s2.write("src/more.py", "more = 1\n")  # new work after the restore (the answer is still awaited)
        second = s2.ok("park", n)
        self.assertEqual((second["committed"], second["pushed"]), (True, True))
        self.assertEqual(self.sh(s2.dir, "rev-parse", f"{second['commit']}^"), first["commit"])
        self.end(s2)
        s3 = self.session()
        s3.ok("answer", n, "--text", "Half up")
        s3.ok("restore", n)
        self.assertEqual((s3.read("src/more.py"), s3.read("src/draft.py")), ("more = 1\n", "def rounding():\n    pass  # half done\n"))

    def test_a_park_before_restoring_never_replaces_the_parked_work_by_a_tree_that_lacks_it(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        first = s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        s2.write("src/other.py", "other = 1\n")  # new files in a tree that never restored the parked work
        refused = s2.refused("restore-first", "park", n)
        self.assertIn("restore", refused["hint"])
        self.assertEqual(s2.ok("show", n)["commit"], first["commit"])  # the record still points at the parked work
        self.assertEqual(self.sh(self.remote, "rev-parse", first["branch"]), first["commit"])
        self.assertEqual(s2.refused("dirty-worktree", "restore", n)["paths"], ["src/other.py"])  # restore never clobbers it either
        os.remove(os.path.join(s2.dir, "src/other.py"))  # the human sets it aside, then the protocol goes on
        self.assertEqual(s2.ok("restore", n)["merged"], "fast-forward")
        self.assertEqual(s2.read("src/draft.py"), "def rounding():\n    pass  # half done\n")

    def test_the_answer_given_in_session_two_is_found_by_session_three_which_restores_and_continues(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        s1.ok("park", n)
        before = s1.ok("show", n)
        self.end(s1)
        s2 = self.session()
        s2.ok("answer", n, "--text", "Half up")
        self.end(s2)  # stopped right after the answer, before restoring anything
        s3 = self.session()
        resumed = s3.ok("resume", n)
        self.assertIn("restore", resumed)
        s3.ok("restore", n)
        self.assertEqual(s3.read("a.txt"), "one\ndraft line\n")
        self.assertEqual(resumed["current"]["answers"][0]["answer"], "Half up")
        self.kept(before, resumed)

    # ---- before the park: what is and is not lost -----------------------------------------------------------------
    def test_a_session_that_dies_mid_step_loses_at_most_that_steps_files(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.advance(n, ("ok", "implement"))
        s1.write("src/step1.py", "done in step 1\n")
        out = s1.ok("advance", n, "--result", "ok")  # validate: the checkpoint saves step 1's files
        self.assertEqual((out["checkpoint"]["ok"], out["checkpoint"]["pushed"]), (True, True))
        s1.write("src/step2.py", "half written\n")  # the session dies in the middle of this step
        before = s1.ok("show", n)
        self.end(s1)  # no `run park`, no later advance
        s2 = self.session()
        resumed = s2.ok("resume", n)
        self.assertEqual(resumed["restore"], f"python3 .pilot/pilot.py run restore {n}")
        s2.ok("restore", n)
        self.assertEqual(s2.read("src/step1.py"), "done in step 1\n")  # the earlier step is on the branch
        self.assertFalse(s2.exists("src/step2.py"))  # the loss is the unfinished step's files, and only them
        self.kept(before, s2.ok("show", n))

    def test_a_session_that_dies_before_its_first_checkpoint_keeps_the_record_and_loses_the_draft(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.write("src/draft.py", "never saved\n")
        before = s1.ok("show", n)
        self.end(s1)
        s2 = self.session()
        resumed = s2.ok("resume", n)
        self.assertNotIn("restore", resumed)
        self.assertFalse(s2.exists("src/draft.py"))
        s2.refused("no-branch", "restore", n)
        self.kept(before, s2.ok("show", n))

    # ---- c. the label is only a signal -----------------------------------------------------------------------------
    def test_a_label_removed_by_hand_does_not_let_a_new_session_resume_before_the_answer(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        s1.ok("park", n)
        self.end(s1)
        self.gh.store[1]["labels"] = [l for l in self.gh.store[1]["labels"] if l["name"] != "needs-human"]
        s2 = self.session()
        s2.asked("question", 1)  # the label is a signal only: the question is in the record
        self.assertEqual(s2.ok("show", n)["state"], "waiting-human")
        answered = s2.ok("answer", n, "--text", "Half up")  # unlabelling an absent label is harmless
        self.assertEqual(answered["step"]["id"], "implement")
        self.assertEqual(s2.ok("resume", n)["current"]["answers"][0]["answer"], "Half up")

    def test_a_labelling_failure_never_loses_the_question_for_the_next_session(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.advance(n, ("ok", "implement"))
        real = self.gh.patch_issue
        self.gh.patch_issue = lambda *a, **k: (_ for _ in ()).throw(pilot.GhError("gh: label denied"))
        out = s1.ok("advance", n, "--result", "blocked", "--question", "Which rounding?")
        self.assertEqual(out["state"], "waiting-human")
        self.gh.patch_issue = real
        s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        self.assertNotIn("needs-human", self.labels())  # the signal never existed ...
        shown = s2.ok("show", n)
        self.assertEqual(shown["question"]["text"], "Which rounding?")  # ... the question did
        s2.asked("question", 1)
        self.assertEqual(s2.ok("answer", n, "--text", "Half up")["step"]["id"], "implement")

    def test_a_label_put_by_hand_blocks_no_resume_in_a_new_session(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.advance(n, ("ok", "implement"))
        self.gh.store[1]["labels"].append({"name": "needs-human"})  # nothing but a human's stray label
        self.end(s1)
        s2 = self.session()
        self.assertEqual(s2.cli("resolve", "build", 1, "--resume")["action"], "resume-orphaned")
        self.assertEqual(s2.ok("resume", 1)["current"]["id"], "implement")

    # ---- d. escalation: no question, a failure beyond its loops -----------------------------------------------------
    def test_an_escalation_resumes_in_a_new_session_at_the_failed_step_with_its_counters(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.advance(n, ("ok", "implement"), ("ok", "check"))
        s1.ok("note", n, "--assumption", "- default retry 3 | question: how many? | default: 3")
        s1.advance(n, ("fail", "implement"), ("ok", "check"), ("fail", "implement"), ("ok", "check"))
        self.drafted(s1)
        out = s1.ok("advance", n, "--result", "fail")  # third failure: beyond max loops
        self.assertEqual((out["state"], out["checkpoint"]["pushed"], out["waiting"]["kind"], out["waiting"]["from"]), ("waiting-human", True, "escalation", "check"))
        self.assertNotIn("question", out)
        # no gate: the stop is signalled like a question, naming the way back
        self.assertIn("needs-human", self.labels())
        self.assertTrue(any(f"run resume {n}" in text for _n, text in self.gh.posted if "pilot:run" not in text))
        self.assertEqual(s1.ok("park", n)["parked"], True)  # an explicit park after the checkpoint changes nothing
        before = s1.ok("show", n)
        self.end(s1)
        s2 = self.session()
        shown = s2.ok("show", n)
        self.assertEqual((shown["state"], shown["step"], shown["data"]["escalated"]["from"]), ("waiting-human", "check", "check"))
        resumed = s2.asked("escalation", n, "check")  # shown to the human present, who decides; the run stays waiting
        self.assertEqual((resumed["current"]["id"], resumed["loops"]), ("check", {"check": 2}))
        self.assertEqual(resumed["ask_human"]["failures"], {"from": "check", "failures": 3})
        self.assertEqual(resumed["restore"], f"python3 .pilot/pilot.py run restore {n}")
        s2.ok("restore", n)
        self.assertEqual(s2.read("a.txt"), "one\ndraft line\n")
        self.assertEqual(resumed["assumptions"], before["assumptions"])
        self.assertIn("needs-human", self.labels())  # lifted when the run goes on, not by looking
        self.kept(before, resumed)
        again = s2.ok("advance", n, "--result", "fail")  # counters are kept: no extra loops are granted
        self.assertEqual((again["state"], again["waiting"]["kind"]), ("waiting-human", "escalation"))
        self.assertEqual(s2.ok("show", n)["history"][-1]["escalated"], {"from": "check", "failures": 3})  # the earlier one is history now
        ok = s2.ok("advance", n, "--result", "ok")  # the human decided: the run goes on
        self.assertEqual((ok["state"], ok["step"]["id"]), ("running", "judge"))
        self.assertNotIn("needs-human", self.labels())
        self.assertNotIn("escalated", s2.ok("show", n)["data"])

    def test_the_engine_saves_the_work_at_every_step_and_whenever_the_run_waits(self):
        s = self.session()
        n = s.ok("start", "build", "--issue", 1)["run"]
        s.advance(n, ("ok", "implement"))
        s.write("src/one.py", "1\n")
        self.assertTrue(s.ok("advance", n, "--result", "blocked", "--question", "Q?")["checkpoint"]["pushed"])  # a question
        self.assertNotIn("park", s.ok("answer", n, "--text", "A"))
        s.advance(n, ("ok", "check"), ("fail", "implement"), ("ok", "check"), ("fail", "implement"), ("ok", "check"))
        s.write("src/two.py", "2\n")
        self.assertTrue(s.ok("advance", n, "--result", "fail")["checkpoint"]["pushed"])  # an escalation
        text = (pathlib.Path(pilot.__file__).resolve().parent.parent / "assets/docs/pilot-link-runner.md").read_text()
        self.assertNotIn("`pilot.py run park <run>` before anything else", text)  # the runner no longer parks by hand at each wait

    # ---- e. accept: the AI executant asks, the human takes over ---------------------------------------------------
    def test_an_accept_question_hands_over_to_the_human_executant_in_a_new_session(self):
        s1 = self.session()
        n = s1.ok("start", "accept", "--issue", 2, "--data", '{"executant": "ai"}')["run"]
        s1.advance(n, ("ok", "plan-cases"), ("ok", "check"), ("ok", "judge"), ("ok", "run-ai"))
        s1.ok("note", n, "--assumption", "- Chrome only | question: which browser? | default: Chrome")
        s1.write("recette/notes.md", "case 1 passed\n")
        out = s1.ok("advance", n, "--result", "blocked", "--question", "Which persona logs in?")
        self.assertEqual(out["step"]["id"], "ask")
        s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        answered = s2.ok("answer", n, "--text", "The wheelchair persona")
        self.assertEqual((answered["step"]["id"], answered["step"]["answers"][0]["answer"]), ("run-human", "The wheelchair persona"))
        self.end(s2)
        s3 = self.session()
        resumed = s3.ok("resume", n)
        s3.ok("restore", n)
        self.assertEqual(s3.read("recette/notes.md"), "case 1 passed\n")
        self.assertEqual((resumed["current"]["id"], resumed["data"]["executant"]), ("run-human", "human"))
        s3.advance(n, ("ok", "dossier"), ("ok", "judge-2"), ("ok", "gate"))
        self.assertEqual(len(s3.ok("show", n)["assumptions"]), 1)
        s3.advance(n, ("ok", "record"))
        s3.ok("end", n, "--result", "ok")

    # ---- g. a step without `ask` ----------------------------------------------------------------------------------
    def test_a_step_without_ask_refuses_blocked_and_the_assumption_path_works_across_sessions(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.advance(n, ("ok", "implement"), ("ok", "check"))
        refused = s1.run("advance", n, "--result", "blocked", "--question", "Which one?")
        self.assertEqual((refused["ok"], refused["reason"]), (False, "no-ask-here"))
        self.assertNotIn("needs-human", self.labels())
        s1.ok("note", n, "--assumption", "- took the default | question: which one? | default: A")
        s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        shown = s2.ok("show", n)
        self.assertEqual((shown["state"], shown["step"], "question" in shown), ("running", "check", False))
        self.assertEqual(s2.ok("resume", 1)["assumptions"], ["- took the default | question: which one? | default: A"])
        s2.advance(n, *self.BUILD_REST[1:])
        s2.ok("end", n, "--result", "ok")
        self.assertEqual(len(s2.ok("show", n)["assumptions"]), 1)

    def test_a_blocked_without_a_question_is_refused_and_leaves_no_trace_for_the_next_session(self):
        s1 = self.session()
        n = s1.ok("start", "build", "--issue", 1)["run"]
        s1.advance(n, ("ok", "implement"))
        s1.refused("question-required", "advance", n, "--result", "blocked", "--question", " ")
        self.end(s1)
        s2 = self.session()
        shown = s2.ok("show", n)
        self.assertEqual((shown["state"], shown["step"], len(shown["history"])), ("running", "implement", 1))

    # ---- h. a working tree that is not the parked one -------------------------------------------------------------
    def test_a_dirty_tree_that_differs_from_the_parked_work_is_refused_and_nothing_is_lost(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        parked = s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        s2.write("a.txt", "my own edit\n")
        s2.write("scratch.txt", "mine\n")
        s2.ok("answer", n, "--text", "Half up")
        refused = s2.refused("dirty-worktree", "restore", n)
        self.assertEqual(refused["paths"], ["a.txt", "scratch.txt"])  # whatever differs from the parked tree, untracked included
        self.assertEqual((s2.read("a.txt"), s2.read("scratch.txt")), ("my own edit\n", "mine\n"))
        self.assertEqual(self.sh(self.remote, "rev-parse", parked["branch"]), parked["commit"])
        self.assertEqual(s2.ok("show", n)["answers"][0]["answer"], "Half up")
        self.sh(s2.dir, "checkout", "-q", "a.txt")  # the human moves their edits away, then it restores
        os.remove(os.path.join(s2.dir, "scratch.txt"))
        self.assertEqual(s2.ok("restore", n)["merged"], "fast-forward")
        self.assertEqual(s2.read("a.txt"), "one\ndraft line\n")

    def test_a_main_that_moved_on_is_merged_and_a_real_conflict_is_refused_without_losing_either_side(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        parked = s1.ok("park", n)
        self.end(s1)
        # main moves on (another file): the parked work is merged in
        self.write(self.seed, "other.txt", "main moved\n")
        self.sh(self.seed, "add", "-A")
        self.sh(self.seed, "commit", "-q", "-m", "main moved")
        self.sh(self.seed, "push", "-q", "origin", "main")
        s2 = self.session()
        self.assertEqual(s2.ok("restore", n)["merged"], "merge")
        self.assertTrue(s2.exists("other.txt") and s2.exists("src/draft.py"))
        self.end(s2)
        # main changes the very line the draft changed: refused, the tree is left clean and the branch intact
        self.write(self.seed, "a.txt", "one\nmain line\n")
        self.sh(self.seed, "add", "-A")
        self.sh(self.seed, "commit", "-q", "-m", "main edits a.txt")
        self.sh(self.seed, "push", "-q", "origin", "main")
        s3 = self.session()
        refused = s3.refused("merge-conflict", "restore", n)
        self.assertEqual(refused["branch"], parked["branch"])
        self.assertEqual(self.sh(s3.dir, "status", "--porcelain"), "")
        self.assertEqual(s3.read("a.txt"), "one\nmain line\n")
        self.assertEqual(self.sh(self.remote, "rev-parse", parked["branch"]), parked["commit"])  # the parked work is intact for a manual merge

    # ---- resolve: how a new session meets the ticket --------------------------------------------------------------
    def test_a_new_session_asks_before_resuming_whatever_the_label_says(self):
        s1 = self.session()
        n = self.build_until_question(s1)
        s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        self.assertEqual(s2.cli("resolve", "build", 1)["action"], "ask-resume")  # the label decides nothing
        s2.ok("answer", n, "--text", "Half up")
        # an in-progress claim is never taken over silently: a human decides (`ask-resume` or `--resume`)
        self.assertEqual(s2.cli("resolve", "build", 1)["action"], "ask-resume")
        self.assertEqual(s2.cli("resolve", "build", 1, "--resume")["action"], "resume-orphaned")
        self.assertEqual(s2.ok("resume", 1)["current"]["id"], "implement")

    # ---- i. every workflow that asks, patterns included ----------------------------------------------------------
    def test_every_asking_workflow_returns_the_answer_to_its_producer_in_a_new_session(self):
        for wid, wf in pilot.load_workflows().items():
            asks = [s for s in wf["steps"] if s.get("ask")]
            for producer in asks:
                with self.subTest(workflow=wid, producer=producer["id"]):
                    self.gh = FakeGh([ticket(1, status="ready"), ticket(2, status="merged"), ticket(3, status="building", assignees=["bot"])])
                    for ref in self.sh(self.remote, "for-each-ref", "--format=%(refname)", "refs/heads/pilot-run").split():
                        self.sh(self.remote, "update-ref", "-d", ref)  # a new GitHub, run numbers start again
                    s1 = self.session()
                    n = s1.ok("start", wid, "--title", "x")["run"]
                    cid, record = pilot.Machine(self.gh)._run_comment(n)
                    record["step"] = producer["id"]  # the walk to it is covered above: land on the producer
                    record["data"]["executant"] = "ai"
                    pilot.Machine(self.gh)._run_write(n, cid, record)
                    s1.ok("note", n, "--assumption", "- a | question: q | default: d")
                    s1.write("draft.txt", wid)
                    out = s1.ok("advance", n, "--result", "blocked", "--question", "Q?")
                    self.assertEqual(out["step"]["id"], producer["ask"])
                    s1.ok("park", n)
                    self.end(s1)
                    s2 = self.session()
                    s2.asked("question", n, producer["ask"])
                    answered = s2.ok("answer", n, "--text", "A")
                    target = next(s for s in wf["steps"] if s["id"] == next(a for a in wf["steps"] if a["id"] == producer["ask"])["loop_to"])
                    self.assertEqual(answered["step"]["id"], target["id"])
                    self.assertEqual(answered["step"]["answers"][0]["step"], producer["id"])
                    s2.ok("restore", n)
                    self.assertEqual(s2.read("draft.txt"), wid)
                    resumed = s2.ok("resume", n)
                    self.assertEqual(resumed["assumptions"], ["- a | question: q | default: d"])
                    self.assertEqual(resumed["current"]["answers"][0]["answer"], "A")
                    self.end(s2)

    def test_a_document_workflow_without_ask_refuses_blocked_and_keeps_its_assumption_to_the_gate(self):
        s1 = self.session()
        n = s1.ok("start", "functional-frame", "--title", "frame")["run"]
        s1.advance(n, ("ok", "audit"), ("ok", "challenge"), ("skip", "write"))
        s1.refused("no-ask-here", "advance", n, "--result", "blocked", "--question", "?")
        s1.ok("note", n, "--assumption", "- glossary in French | question: language? | default: French")
        s1.write("wiki/frame.md", "# frame\n")
        s1.ok("park", n)
        self.end(s1)
        s2 = self.session()
        s2.ok("resume", n)  # the lost session still looks alive
        s2.ok("restore", n)
        s2.advance(n, ("ok", "check"), ("ok", "judge"), ("ok", "validate"), ("ok", "gate"))
        self.assertEqual([a.split(" |")[0] for a in s2.ok("show", n)["assumptions"]], ["- glossary in French"])
        self.assertTrue(s2.exists("wiki/frame.md"))


class SessionTests(unittest.TestCase):
    """The run records the session that works it (kind, who, id, url, started, state) for the cockpit and the skills to read
    (the engine never judges whether it is alive), and an answer records who answered without taking the run."""

    REMOTE = {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_abc123"}

    def mk(self, env=None, me="alice", issues=None):
        m, gh = machine(issues if issues is not None else [ticket(1, status="building", assignees=["bot"])], me=me)
        m.environ = dict(self.REMOTE if env is None else env)
        return m, gh

    def as_session(self, m, env, me=None):
        m.environ = env
        if me:
            m.gh._me = me

    def test_the_environment_names_the_session(self):
        self.assertEqual(pilot.session_info({"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "99", "GITHUB_SERVER_URL": "https://github.com",
                                             "GITHUB_REPOSITORY": "o/r", "GITHUB_ACTOR": "ci-bot", "CLAUDE_CODE_SESSION_ID": "x"}),
                         {"kind": "ci", "id": "99", "url": "https://github.com/o/r/actions/runs/99", "who": "ci-bot"})
        self.assertEqual(pilot.session_info({"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_abc", "CLAUDE_CODE_SESSION_ID": "local"}),
                         {"kind": "session", "id": "cse_abc", "url": "https://claude.ai/code/session_abc", "who": None})
        self.assertEqual(pilot.session_info({"CLAUDE_CODE_SESSION_ID": "local-1"}),
                         {"kind": "session", "id": "local-1", "url": None, "who": None})  # a local CLI session has no web URL
        self.assertEqual(pilot.session_info({"CLAUDE_CODE_REMOTE_SESSION_ID": "other", "ANTHROPIC_EMAIL": "a@b.c"}),
                         {"kind": "unknown", "id": None, "url": None, "who": None})
        self.assertEqual(pilot.session_info({})["kind"], "unknown")
        self.assertEqual(pilot.session_info({"GITHUB_ACTIONS": "false", "GITHUB_RUN_ID": "1"})["kind"], "unknown")

    def test_a_start_records_who_and_where_and_nothing_else(self):
        m, gh = self.mk(env={**self.REMOTE, "CLAUDE_CODE_USER_EMAIL": "a@b.c", "CLAUDE_CODE_ORGANIZATION_UUID": "org-1"})
        out = m.run_start("build", 1)
        session = m._run_comment(1)[1]["session"]
        self.assertEqual(set(session), {"kind", "who", "id", "url", "started", "token"})
        self.assertEqual((session["kind"], session["who"], session["id"], session["url"]),
                         ("session", "alice", "cse_abc123", "https://claude.ai/code/session_abc123"))
        self.assertNotIn("a@b.c", json.dumps(m._run_comment(1)[1]))
        self.assertEqual(out["event"]["session"], {k: session[k] for k in ("kind", "who", "url", "started")})
        self.assertNotIn("token", out["event"]["session"])

    def test_ci_has_its_actor_and_the_runs_url_and_explicit_flags_win(self):
        m, _gh = self.mk(env={"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "7", "GITHUB_REPOSITORY": "o/r", "GITHUB_ACTOR": "ci-bot"})
        m.run_start("build", 1)
        s = m._run_comment(1)[1]["session"]
        self.assertEqual((s["kind"], s["who"], s["url"]), ("ci", "ci-bot", "https://github.com/o/r/actions/runs/7"))
        m2, _ = self.mk(env={})
        m2.run_start("build", 1, session_id="cse_zz", session_url="https://claude.ai/code/session_zz")
        s = m2._run_comment(1)[1]["session"]
        self.assertEqual((s["kind"], s["id"], s["url"]), ("session", "cse_zz", "https://claude.ai/code/session_zz"))

    def test_the_session_follows_the_run(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        started = m._run_comment(n)[1]["session"]["started"]
        m.run_advance(n, "ok")
        s = m._run_comment(n)[1]["session"]
        self.assertEqual((s["started"], "state" in s, "last_seen" in s), (started, False, False))  # nothing moves it but a resume
        m.run_note(n, assumption="- a | question: b | default: c")
        out = m.run_advance(n, "blocked", question="Which?")
        self.assertEqual(out["event"]["state"], "waiting-human")
        m.run_answer(n, "A")
        m.run_advance(n, "ok")
        m.run_end(n, "ok")

    def test_an_answer_records_who_answered_and_does_not_take_the_run(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        m.run_advance(n, "blocked", question="Which?")
        self.as_session(m, {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_other"}, me="bob")
        out = m.run_answer(n, "A")
        record = m._run_comment(n)[1]
        self.assertEqual((record["state"], out["state"]), ("answered", "answered"))
        self.assertEqual((record["session"]["id"], record["session"]["who"]), ("cse_abc123", "alice"))
        self.assertEqual(record["session"]["answered_by"]["who"], "bob")
        self.assertEqual(out["event"]["session"]["answered_by"], "bob")
        self.assertEqual(out["event"]["state"], "answered")

    def test_an_answered_run_goes_on_through_the_live_session_or_a_resume(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        m.run_advance(n, "blocked", question="Which?")
        m.run_answer(n, "A")  # the live session asked the human in conversation and records the answer itself
        self.assertEqual(m.run_advance(n, "ok")["state"], "running")  # its next advance flips the state back
        m.run_advance(n, "fail")  # back to the producer, which asks again
        m.run_advance(n, "blocked", question="Again?")
        self.as_session(m, {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_other"}, me="bob")
        m.run_answer(n, "B")
        resumed = m.run_resume(n)  # the engine never judges the asking session: whoever answered, a resume takes the run
        self.assertEqual(resumed["state"], "running")
        s = m._run_comment(n)[1]["session"]
        self.assertEqual((s["id"], s["who"]), ("cse_other", "bob"))
        self.assertNotIn("answered_by", s)  # a new session block
        m.run_end(n, "ok")  # an answered run can also be ended
        m2, _ = self.mk()
        k = m2.run_start("build", 1)["run"]
        m2.run_advance(k, "ok")
        m2.run_advance(k, "blocked", question="Q?")
        m2.run_answer(k, "A")
        self.assertEqual(m2.run_end(k, "ok")["event"]["state"], "done")

    def test_a_resume_by_another_session_or_user_just_takes_the_run(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        self.as_session(m, {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_second"})  # the same user, another session
        out = m.run_resume(n)  # the engine does not judge the recorded session: the skills ask the human
        self.assertEqual(out["state"], "running")
        got = m._run_comment(n)[1]["session"]
        self.assertEqual((got["id"], got["who"], got["url"]), ("cse_second", "alice", "https://claude.ai/code/session_second"))
        self.as_session(m, {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_third"}, me="bob")  # another user
        self.assertEqual(m.run_resume(n)["state"], "running")
        self.assertEqual(m._run_comment(n)[1]["session"]["who"], "bob")
        self.as_session(m, dict(self.REMOTE), me="alice")  # the first one comes back
        self.assertEqual(m.run_resume(n)["state"], "running")
        m.run_end(n, "ok")

    def test_a_waiting_run_resumed_by_another_session_registers_it_and_shows_the_question(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        m.run_advance(n, "blocked", question="Which?")  # the session waits for its human
        self.as_session(m, {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_second"}, me="bob")
        out = m.run_resume(n)
        self.assertEqual((out["state"], out["ask_human"]["kind"], out["session"]["who"]), ("waiting-human", "question", "bob"))

    def test_the_session_thresholds_are_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".pilot", "state.json")
            for key in ("sessionStaleMinutes", "sessionWaitingMinutes"):
                with self.assertRaises(pilot.Refused) as caught:
                    pilot.config_set(key, "5", path)
                self.assertEqual(caught.exception.payload["reason"], "unknown-key")
            m, _gh = self.mk()
            snapshot = m.snapshot()
            self.assertFalse({"sessionStaleMinutes", "sessionWaitingMinutes"} & set(snapshot))

    def test_a_footer_added_to_the_run_comment_does_not_break_its_reading(self):
        """A bot or a harness may append a signature after the record's fence: the record still reads, writes and advances."""
        m, gh = self.mk()
        footer = "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_"
        real_post, real_patch = gh.post_comment, gh.patch_comment
        gh.post_comment = lambda number, text: real_post(number, text + footer)
        gh.patch_comment = lambda cid, text: real_patch(cid, text + footer)
        n = m.run_start("build", 1)["run"]
        before = m.run_show(n)["step"]
        m.run_advance(n, "ok")
        self.assertNotEqual(m.run_show(n)["step"], before)
        self.assertIn("Generated by", next(iter(gh.run_comments.values()))[0]["body"])  # the footer is really there

    def test_a_resume_that_loses_the_race_for_the_session_is_refused(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        m.run_advance(n, "blocked", question="Which?")
        real = gh.patch_comment

        def rival_writes_after(cid, text):  # another session writes its own block right after ours
            real(cid, text)
            _cid, record = m._run_comment(n)
            record["session"] = {**record["session"], "id": "cse_rival", "who": "carol", "token": "rival", "started": "2099-01-01T00:00:00Z"}
            real(cid, m.RUN_MARK + "\n```json\n" + json.dumps(record) + "\n```")
        gh.patch_comment = rival_writes_after
        self.as_session(m, {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_second"}, me="bob")
        with self.assertRaises(pilot.Refused) as caught:
            m.run_resume(n)
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["who"]), ("session-race", "carol"))
        self.assertEqual(m._run_comment(n)[1]["session"]["id"], "cse_rival")  # the winner keeps the run; no signal was touched
        gh.patch_comment = real

    def test_the_race_check_works_when_the_adapter_knows_nothing(self):
        m, gh = self.mk(env={})  # no adapter answers: kind unknown, no id
        n = m.run_start("build", 1)["run"]
        session = m._run_comment(n)[1]["session"]
        self.assertEqual((session["kind"], session["id"], len(session["token"])), ("unknown", None, 16))
        m.run_advance(n, "ok")
        real = gh.patch_comment

        def rival_writes_after(cid, text):
            real(cid, text)
            _cid, record = m._run_comment(n)
            record["session"] = {**record["session"], "token": "rival"}
            real(cid, m.RUN_MARK + "\n```json\n" + json.dumps(record) + "\n```")
        gh.patch_comment = rival_writes_after
        with self.assertRaises(pilot.Refused) as caught:
            m.run_resume(n)
        self.assertEqual(caught.exception.payload["reason"], "session-race")
        gh.patch_comment = real
        self.assertNotEqual(pilot.Machine._new_session(m)["token"], pilot.Machine._new_session(m)["token"])  # one per invocation

    def test_adapters_are_one_ordered_lookup(self):
        self.assertEqual(pilot.session_info({"GITHUB_ACTIONS": "true", "CLAUDE_CODE_REMOTE_SESSION_ID": "cse_x"})["kind"], "ci")
        calls = []
        orig = pilot.SESSION_ADAPTERS
        pilot.SESSION_ADAPTERS = (lambda env: calls.append(1) or {"kind": "other", "id": "z", "url": None, "who": None},) + orig
        try:
            self.assertEqual(pilot.session_info({"CLAUDE_CODE_SESSION_ID": "x"})["kind"], "other")  # one more entry, nothing else changes
        finally:
            pilot.SESSION_ADAPTERS = orig

    def test_a_start_that_loses_the_race_for_the_session_is_refused(self):
        m, gh = self.mk()
        real = gh.post_comment

        def rival_posts_after(number, text):
            real(number, text)
            _cid, record = m._run_comment(number)
            record["session"] = {**record["session"], "id": "cse_rival", "who": "carol", "token": "rival"}
            real(number, m.RUN_MARK + "\n```json\n" + json.dumps(record) + "\n```")
        gh.post_comment = rival_posts_after
        with self.assertRaises(pilot.Refused) as caught:
            m.run_start("build", 1)
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["who"]), ("session-race", "carol"))

    def test_a_human_step_is_a_wait_and_a_resume_shows_it_to_the_human_present(self):
        m, gh = self.mk(issues=[])
        n = m.run_start("need", title="x")["run"]
        out = m.run_resume(n)  # a human-start: the conversation is the input
        self.assertEqual((out["state"], out["ask_human"], out["current"]["id"]), ("waiting-human", {"kind": "input", "step": "start"}, "start"))
        out = m.run_advance(n, "ok")
        self.assertEqual((out["state"], out["step"]["id"]), ("running", "audit"))
        out = m.run_advance(n, "ok")  # challenge: a discussion (the runner skips it when the delta is empty)
        self.assertEqual((out["state"], out["waiting"]), ("waiting-human", {"kind": "discussion", "step": "challenge"}))
        again = m.run_resume(n)
        self.assertEqual(again["ask_human"], {"kind": "discussion", "step": "challenge"})
        self.assertEqual(m.run_advance(n, "skip")["state"], "running")  # a skipped optional step is not a wait
        for _ in range(3):
            m.run_advance(n, "ok")
        out = m.run_advance(n, "ok")
        self.assertEqual((out["step"]["id"], out["state"]), ("gate", "waiting-human"))

    def test_a_gate_resume_shows_the_gate_with_the_failures_that_opened_it(self):
        m, gh = self.mk(issues=[])
        n = m.run_start("need", title="x")["run"]
        for result in ("ok", "ok", "skip", "ok"):
            m.run_advance(n, result)
        for _ in range(2):
            m.run_advance(n, "fail")
            m.run_advance(n, "ok")
        out = m.run_advance(n, "fail")
        self.assertEqual((out["state"], out["step"]["id"], out["waiting"]["kind"]), ("waiting-human", "gate", "gate"))
        self.assertNotIn("signal", out)  # a gate needs no flag: the cockpit shows it
        resumed = m.run_resume(n)
        self.assertEqual(resumed["ask_human"], {"kind": "gate", "step": "gate", "failures": {"from": "check", "failures": 3}})
        self.assertEqual((resumed["state"], resumed["current"]["id"]), ("waiting-human", "gate"))
        self.assertEqual(m.run_advance(n, "reject:wording")["state"], "running")

    def test_a_run_recorded_before_the_waits_enters_the_human_step_on_resume(self):
        m, gh = self.mk(issues=[])
        n = m.run_start("need", title="x")["run"]
        cid, record = m._run_comment(n)
        record.update({"state": "running"})
        record.pop("awaiting")
        m._run_write(n, cid, record)
        self.assertEqual(m.run_resume(n)["ask_human"]["kind"], "input")

    def test_a_run_recorded_before_sessions_resumes_and_adopts_the_caller(self):
        m, gh = self.mk()
        n = m.run_start("build", 1)["run"]
        cid, record = m._run_comment(n)
        del record["session"]
        m._run_write(n, cid, record)
        self.assertEqual(m.run_resume(n)["state"], "running")
        self.assertEqual(m._run_comment(n)[1]["session"]["who"], "alice")


class WaitConditionTests(unittest.TestCase):
    """A `wait` step with a `condition` is evaluated by the engine: `waiting` with its reason until it is met."""

    def setUp(self):
        self.here = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.here)
        self.m, self.gh = machine([])

    def design_system(self):
        os.makedirs("design", exist_ok=True)
        with open("design/system.md", "w", encoding="utf-8") as handle:
            handle.write("# Design system\n\n## Tokens\n\n- color.primary | light: #112233 | dark: #ddeeff\n")

    def at_wait(self):
        n = self.m.run_start("proto", title="x")["run"]
        cid, record = self.m._run_comment(n)
        record["step"] = "gate"
        self.m._run_write(n, cid, record)
        return n

    def test_the_condition_is_data_registered_and_checked(self):
        step = next(x for x in self.m.wfs["proto"]["steps"] if x["id"] == "wait-design-system")
        self.assertEqual(step["condition"], "design-system-exists")
        self.assertIn("design-system-exists", pilot.CONDITIONS)
        wfs = copy.deepcopy(self.m.wfs)
        wfs["proto"]["steps"][[x["id"] for x in wfs["proto"]["steps"]].index("wait-design-system")]["condition"] = "nope"
        wfs["proto"]["steps"][0]["condition"] = "design-system-exists"
        codes = {(p["step"], p["code"]) for p in pilot.workflow_problems(wfs) if p["workflow"] == "proto"}
        self.assertIn(("wait-design-system", "unknown-condition"), codes)
        self.assertIn((wfs["proto"]["steps"][0]["id"], "condition-on-non-wait"), codes)
        self.assertEqual(pilot.workflow_problems(self.m.wfs), [])

    def test_entering_the_wait_without_a_design_system_holds_the_run_with_a_reason(self):
        n = self.at_wait()
        out = self.m.run_advance(n, "ok")
        self.assertEqual((out["state"], out["waiting"]), ("waiting", {"kind": "condition", "step": "wait-design-system",
                                                                      "condition": "design-system-exists", "reason": "design-system-missing"}))
        self.assertNotIn("step", out)
        self.assertEqual(out["event"]["reason"], "design-system-missing")
        self.assertEqual((self.m.run_show(n)["state"], self.m.run_show(n)["step"]), ("waiting", "wait-design-system"))
        again = self.m.run_advance(n, "ok")  # the runner cannot skip it: the engine evaluates
        self.assertEqual((again["state"], again["waiting"]["reason"]), ("waiting", "design-system-missing"))
        self.assertEqual([h["step"] for h in self.m._run_comment(n)[1]["history"]].count("wait-design-system"), 0)

    def test_a_resume_re_evaluates_and_goes_on_once_the_design_system_exists(self):
        n = self.at_wait()
        self.m.run_advance(n, "ok")
        held = self.m.run_resume(n)
        self.assertEqual((held["state"], held["waiting"]["reason"]), ("waiting", "design-system-missing"))
        self.design_system()
        went = self.m.run_resume(n)
        self.assertEqual((went["state"], went["step"], went.get("waiting")), ("running", "end", None))
        self.assertNotIn("wait", self.m._run_comment(n)[1])
        self.assertTrue(any(h.get("auto") == "design-system-exists" for h in self.m._run_comment(n)[1]["history"]))

    def test_an_advance_on_the_wait_step_proceeds_when_it_is_met_and_a_met_wait_is_passed_at_entry(self):
        n = self.at_wait()
        self.m.run_advance(n, "ok")
        self.design_system()
        out = self.m.run_advance(n, "ok")
        self.assertEqual((out["state"], out["step"]["id"]), ("running", "end"))
        k = self.at_wait()  # the design system exists when the run reaches the wait: no pause at all
        out = self.m.run_advance(k, "ok")
        self.assertEqual((out["state"], out["step"]["id"]), ("running", "end"))

    def test_a_document_without_a_token_is_not_a_design_system(self):
        os.makedirs("design")
        with open("design/notes.md", "w", encoding="utf-8") as handle:
            handle.write("# Notes\n\nNothing here.\n")
        out = self.m.run_advance(self.at_wait(), "ok")
        self.assertEqual(out["waiting"]["reason"], "design-system-missing")


class RecordedOutcomeTests(unittest.TestCase):
    """`check`/`judge --run N` record their outcome on the run's current step: `ok` after a failure is refused, `fail` takes the codes."""

    def setUp(self):
        self.here = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.here)

    def at(self, workflow, step, labels):
        m, gh = machine([issue(1, [*labels, "level:story", "type:feature"], assignees=["bot"])])
        n = m.run_start(workflow, 1)["run"]
        cid, record = m._run_comment(n)
        record["step"] = step
        m._run_write(n, cid, record)
        return m, gh, n

    def cli(self, gh, *argv):
        return pilot.run(pilot.build_parser().parse_args(list(argv)), gh)

    def eligibility(self, gh, n):
        return self.cli(gh, "check", "plan.eligibility", "--arg", "ticket=1", "--arg", "entries=", "--run", str(n))

    def test_a_failing_check_refuses_ok_and_the_record_is_cleared_by_the_next_advance(self):
        m, gh, n = self.at("plan", "eligibility", ["status:ready"])
        self.assertFalse(self.eligibility(gh, n)["ok"])
        self.assertEqual(m.run_show(n)["outcome"], {"step": "eligibility", "id": "plan.eligibility", "ok": False, "codes": ["not-to-plan"]})
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "ok")
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["codes"]), ("check-failed", ["not-to-plan"]))
        self.assertEqual(m.run_show(n)["step"], "eligibility")

    def test_an_override_with_a_reason_advances_past_a_failing_outcome_and_is_recorded(self):
        m, gh, n = self.at("plan", "eligibility", ["status:ready"])
        self.assertFalse(self.eligibility(gh, n)["ok"])
        for bad in (None, "  "):
            with self.assertRaises(pilot.Refused) as caught:
                m.run_advance(n, "ok", override=bad)
            self.assertEqual(caught.exception.payload["reason"], "check-failed")
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "fail", override="billing")
        self.assertEqual(caught.exception.payload["reason"], "override-not-needed")
        m.run_advance(n, "ok", override="job could not start: billing")
        self.assertNotEqual(m.run_show(n)["step"], "eligibility")
        entry = next(h for h in m.run_show(n)["history"] if h.get("override"))
        self.assertEqual((entry["step"], entry["override"]["reason"], entry["override"]["by"], entry["override"]["codes"]),
                         ("eligibility", "job could not start: billing", "bot", ["not-to-plan"]))
        self.assertTrue(entry["at"])
        shown = m.run_show(n)["overrides"]
        self.assertEqual([(o["step"], o["reason"], o["codes"]) for o in shown], [("eligibility", "job could not start: billing", ["not-to-plan"])])
        self.assertTrue(shown[0]["at"])

    def test_a_run_stopped_at_a_step_the_workflow_no_longer_has_is_refused_cleanly(self):
        m, gh, n = self.at("plan", "eligibility", ["status:ready"])
        cid, record = m._run_comment(n)
        record["step"] = "gone"
        record["question"] = {"step": "gone", "text": "q", "at": "x"}
        m._run_write(n, cid, record)
        for call in (lambda: m.run_advance(n, "ok"), lambda: m.run_resume(n), lambda: m.run_answer(n, "a")):
            with self.assertRaises(pilot.Refused) as caught:
                call()
            self.assertEqual(caught.exception.payload["reason"], "step-removed")

    def test_a_passing_record_accepts_ok_and_no_record_keeps_today_s_behaviour(self):
        m, gh, n = self.at("plan", "eligibility", ["status:planning"])
        self.assertTrue(self.eligibility(gh, n)["ok"])
        self.assertTrue(m.run_show(n)["outcome"]["ok"])
        self.assertEqual(m.run_advance(n, "ok")["from"], "eligibility")
        self.assertNotIn("outcome", m.run_show(n))
        m, gh, n = self.at("plan", "eligibility", ["status:ready"])
        self.assertTrue(m.run_advance(n, "ok")["ok"])  # no `--run` call: the result is the runner's, as before

    def test_a_check_of_another_step_records_nothing_and_a_later_pass_replaces_a_failure(self):
        m, gh, n = self.at("plan", "check", ["status:ready"])
        self.assertFalse(self.eligibility(gh, n)["ok"])  # not this step's check
        self.assertNotIn("outcome", m.run_show(n))
        m, gh, n = self.at("plan", "eligibility", ["status:ready"])
        self.eligibility(gh, n)
        gh.store[1]["labels"] = [{"name": "status:planning"}, {"name": "level:story"}]
        self.eligibility(gh, n)
        self.assertTrue(m.run_advance(n, "ok")["ok"])

    def test_fail_without_problem_takes_the_recorded_codes(self):
        m, gh, n = self.at("build", "check", ["status:building"])
        cid, record = m._run_comment(n)
        record["loops"]["check"] = 2  # the retries are spent: the escalation shows the problems
        m._run_write(n, cid, record)
        m.run_outcome(n, "build.check", False, ["tests-failing", "scope-outside-globs"])
        out = m.run_advance(n, "fail")
        self.assertEqual(out["escalated"]["problems"], ["tests-failing", "scope-outside-globs"])
        m, gh, n = self.at("build", "check", ["status:building"])
        cid, record = m._run_comment(n)
        record["loops"]["check"] = 2
        m._run_write(n, cid, record)
        m.run_outcome(n, "build.check", False, ["tests-failing"])
        self.assertEqual(m.run_advance(n, "fail", problems=["mine"])["escalated"]["problems"], ["mine"])  # an explicit --problem wins

    def test_a_judge_that_does_not_pass_is_recorded_too(self):
        m, gh, n = self.at("build", "judge", ["status:building"])
        rows = [[{"q": i, "answer": a, "quote": "x"} for i, a in enumerate(["yes", "no"])]] * 2
        with open("in.json", "w") as handle:
            json.dump(rows, handle)
        out = self.cli(gh, "judge", "build.judge", "--input", "in.json", "--run", str(n))
        self.assertFalse(out["passed"])
        self.assertFalse(m.run_show(n)["outcome"]["ok"])
        with self.assertRaises(pilot.Refused) as caught:
            m.run_advance(n, "ok")
        self.assertEqual(caught.exception.payload["reason"], "check-failed")
        m.run_advance(n, "ok", override="the judge agents were unavailable")  # a judge step accepts the override too
        self.assertEqual(next(h for h in m.run_show(n)["history"] if h.get("override"))["step"], "judge")
        self.assertTrue(pilot.needs_github(pilot.build_parser().parse_args(["judge", "build.judge", "--input", "x", "--run", "1"])))
        self.assertFalse(pilot.needs_github(pilot.build_parser().parse_args(["judge", "build.judge", "--input", "x"])))


class E2eRequiredTests(unittest.TestCase):
    """The build's e2e steps (`e2e`, `check-2`) are skipped by the engine unless a criterion of the ticket is verified by e2e."""

    def setUp(self):
        self.here = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.here)

    def write(self, rel, text):
        os.makedirs(os.path.dirname(rel), exist_ok=True)
        with open(rel, "w", encoding="utf-8") as handle:
            handle.write(text)

    def entry(self, by, tickets="[1]", name="filter"):
        self.write(f"wiki/search/{name}.md", NEED.replace("by: e2e", f"by: {by}").replace("tickets: []", f"tickets: {tickets}"))

    def after_decision(self, body="", labels=("level:story", "type:feature")):
        m, gh = machine([issue(1, ["status:building", *labels], body=body, assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        cid, record = m._run_comment(n)
        record["step"] = "decision"
        m._run_write(n, cid, record)
        return m.run_advance(n, "ok")["step"]["id"], m, n

    def test_the_two_e2e_steps_carry_the_condition(self):
        steps = {s["id"]: s for s in pilot.load_workflows()["build"]["steps"]}
        self.assertEqual([steps[i].get("only_if") for i in ("e2e", "check-2")], ["build.e2e-required"] * 2)
        self.assertNotIn("judge-2", steps)
        self.assertIs(pilot_checks.CONDITIONS["build.e2e-required"], pilot_checks.CHECKS["build.e2e-required"])

    def test_a_ticket_with_an_e2e_criterion_keeps_the_e2e_steps(self):
        self.entry("e2e")
        self.assertEqual(self.after_decision()[0], "e2e")

    def test_a_ticket_without_an_e2e_criterion_skips_them_to_the_pr(self):
        self.entry("test")
        step, m, n = self.after_decision()
        self.assertEqual(step, "pr-ci")
        skipped = [h["step"] for h in m.run_show(n)["history"] if h.get("auto") == "build.e2e-required"]
        self.assertEqual(skipped, ["e2e", "check-2"])

    def test_the_criteria_of_a_cited_adr_count_and_a_task_keeps_its_subset(self):
        self.entry("test")
        adr = "---\npilot:\n  status: accepted\n---\n\n## Criteria\n- C1 | when: w | then: t | by: e2e | source: S1\n"
        self.write("architecture/adr/0001-x.md", adr)
        self.assertEqual(self.after_decision()[0], "pr-ci")  # the ADR is not cited by the ticket
        self.assertEqual(self.after_decision("ADR: architecture/adr/0001-x.md")[0], "e2e")
        self.assertEqual(self.after_decision("ADR: architecture/adr/0001-x.md\nCriteria: filter#C1")[0], "pr-ci")  # the subset it names has no e2e

    def test_undeterminable_criteria_never_skip(self):
        self.assertEqual(self.after_decision()[0], "e2e")  # no entry lists the ticket
        self.entry("test", tickets="[2]")
        self.assertEqual(self.after_decision()[0], "e2e")  # an entry of another ticket
        self.entry("test")
        self.assertEqual(self.after_decision(labels=("type:feature",))[0], "e2e")  # unreadable as a ticket
        self.write("wiki/search/broken.md", "---\npilot: [\n")
        self.assertIn(self.after_decision()[0], ("e2e", "pr-ci"))  # a broken document never raises


class FinalGateTests(unittest.TestCase):
    """The build's final human gate: `build.gate-required` (config `gate.build`, type, `auto-merge`) decides, the engine skips what does not apply."""

    def setUp(self):
        self.here = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.here)

    def mode(self, value):
        if value:
            pilot.config_set("gate.build", value)

    def at(self, step, labels=(), workflow="build", mode=None):
        self.mode(mode)
        kind = [] if any(l.startswith("type:") for l in labels) else ["type:feature"]
        m, gh = machine([issue(1, ["status:reviewing", "level:story", *kind, *labels], assignees=["bot"])])
        n = m.run_start(workflow, 1)["run"]
        cid, record = m._run_comment(n)
        record["step"] = step
        m._run_write(n, cid, record)
        return m, n

    def after_ci(self, labels=(), mode=None, workflow="build"):
        m, n = self.at("pr-ci", labels, workflow, mode)
        return m, n, m.run_advance(n, "ok"), ""

    def test_the_gate_and_its_dossier_come_after_the_ci_by_default(self):
        m, n, out, p = self.after_ci()
        self.assertEqual((out["step"]["id"], out["state"]), (p + "report", "running"))  # the extra review is never entered by an ok
        out = m.run_advance(n, "ok")
        self.assertEqual((out["step"]["id"], out["state"], out["waiting"]["kind"]), ("final-gate", "waiting-human", "gate"))
        self.assertEqual(out["event"]["awaiting"], {"kind": "gate", "step": "final-gate"})
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "merge")

    def test_the_config_refuses_a_gate_value_or_key_it_does_not_know(self):
        for key, value in (("gate.build", "sometimes"), ("gate.other", "always")):
            with self.subTest(key=key), self.assertRaises(pilot.Refused) as caught:
                pilot.config_set(key, value)
            self.assertEqual(caught.exception.payload["reason"], "bad-value")

    def test_gate_never_is_honoured_even_when_the_ticket_cannot_be_read(self):
        pilot.config_set("gate.build", "never")
        m, _ = machine([issue(99, ["run:express"])])
        self.assertEqual([p["code"] for p in m._condition_problems("build.gate-required", 404, {"data": {}})], ["gate-not-required"])

    def test_an_unreadable_ticket_keeps_the_gate_instead_of_skipping_it(self):
        pilot.config_set("gate.build", "features")
        m, n = self.at("pr-ci", ["type:tech"], "build", "features")
        m.gh.store[n]["labels"] = [l for l in m.gh.store[n]["labels"] if not l["name"].startswith("level:")]  # not a ticket any more
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "report")

    def test_the_dossier_is_recorded_in_the_run_for_the_gate(self):
        m, n, _out, _p = self.after_ci()
        m.run_note(n, data={"dossier": "## Change\nA filter."})
        self.assertEqual(m.run_show(n)["data"]["dossier"], "## Change\nA filter.")

    def test_no_gate_when_the_project_says_never_or_the_ticket_is_auto_merge_or_not_a_feature_under_features(self):
        for labels, mode in (((), "never"), (["auto-merge"], "always"), (["auto-merge"], None), (["type:tech"], "features")):
            with self.subTest(labels=labels, mode=mode):
                m, n, out, _p = self.after_ci(labels, mode)
                self.assertEqual(out["step"]["id"], "merge")
                skipped = [(h["step"], h["result"]) for h in m._run_comment(n)[1]["history"] if h.get("auto")]
                self.assertEqual(skipped, [("report", "skip"), ("final-gate", "skip")])
        for labels, mode in ((["type:feature"], "features"), (["auto-merge"], "features")):  # `features` keeps the gate of a feature; auto-merge waives it
            m, n, out, _p = self.after_ci(labels, mode)
            self.assertEqual(out["step"]["id"], "merge" if "auto-merge" in labels else "report")

    def test_a_modification_request_returns_to_the_implementer_with_the_remark_and_the_loops_are_kept(self):
        m, n = self.at("final-gate")
        cid, record = m._run_comment(n)
        record["loops"] = {"check": 1}
        m._run_write(n, cid, record)
        out = m.run_advance(n, "reject:modification", note="Rename the filter label")
        self.assertEqual((out["step"]["id"], out["loops"]), ("implement", {"check": 1}))
        self.assertEqual([(a["from"], a["text"]) for a in out["step"]["answers"]], [("final-gate", "Rename the filter label")])
        m, n = self.at("final-gate")
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "merge")  # an approval carries no remark

    def test_a_second_remark_to_the_same_step_replaces_the_first(self):
        m, n = self.at("final-gate")
        m.run_advance(n, "reject:review", note="pm: is the copy right?")
        m.run_advance(n, "ok")
        m.run_advance(n, "ok")
        out = m.run_advance(n, "reject:review", note="architect: is it reversible?")
        self.assertEqual([a["text"] for a in out["step"]["answers"]], ["architect: is it reversible?"])

    def test_an_extra_review_returns_to_the_dossier_then_the_gate(self):
        m, n = self.at("final-gate")
        out = m.run_advance(n, "reject:review", note="architect: is the migration reversible?")
        self.assertEqual((out["step"]["id"], out["step"]["kind"], out["step"]["task"]), ("extra-review", "agent", "review-diff"))
        self.assertEqual({a["persona"] for a in out["step"]["agents"]}, {"pm", "architect", "designer", "qa"})
        self.assertEqual(out["step"]["answers"][0]["text"], "architect: is the migration reversible?")
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "report")
        self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "final-gate")

    def test_a_resume_at_a_step_the_config_now_waives_skips_it(self):
        m, n = self.at("report")
        pilot.config_set("gate.build", "never")
        out = m.run_resume(n)
        self.assertEqual((out["state"], out["step"]), ("running", "merge"))

    def test_the_gate_reads_the_labels_of_the_ticket_the_build_runs_on(self):
        pilot.config_set("gate.build", "features")
        m, _ = machine([issue(1, ["status:reviewing", "level:story", "type:feature"]), issue(2, ["status:reviewing", "level:story", "type:tech"])])
        self.assertEqual(m._condition_problems("build.gate-required", 1, {"data": {}}), [])  # a feature: the gate applies
        self.assertEqual([p["code"] for p in m._condition_problems("build.gate-required", 2, {"data": {}})], ["gate-not-required"])  # a tech story: waived
        m, _ = machine([issue(3, ["status:reviewing", "level:story", "type:tech", "express"])])
        self.assertEqual([p["code"] for p in m._condition_problems("build.gate-required", 3, {"data": {}})], ["gate-not-required"])  # an express story is a story like another

    def test_the_gate_stays_when_the_ticket_cannot_be_read_or_is_a_run_issue(self):
        pilot.config_set("gate.build", "features")
        m, _ = machine([issue(99, ["run:express"])])
        self.assertEqual(m._condition_problems("build.gate-required", 99, {"data": {}}), [])  # no problem to act on: the step is not skipped
        self.assertEqual(m._condition_problems("build.gate-required", 404, {"data": {}}), [])

    def test_the_workflow_data_is_coherent_about_the_gate(self):
        wfs = pilot.load_workflows()
        self.assertEqual(pilot.workflow_problems(wfs), [])
        steps = wfs["build"]["steps"]
        ids = [s["id"] for s in steps]
        self.assertEqual(ids[ids.index("pr-ci"):], ["pr-ci", "extra-review", "report", "final-gate", "merge"])
        broken = copy.deepcopy(wfs)
        next(s for s in broken["build"]["steps"] if s["id"] == "final-gate")["on_reject"] = [{"label": "modification", "to": "implement"}]
        self.assertIn("unreachable-jump-only", [p["code"] for p in pilot.workflow_problems(broken)])
        next(s for s in broken["build"]["steps"] if s["id"] == "report")["only_if"] = "nope"
        self.assertIn("unknown-condition", [p["code"] for p in pilot.workflow_problems(broken)])


class RunLifecycleTests(unittest.TestCase):
    def test_a_step_that_may_ask_says_so_in_one_field_and_a_step_that_may_not_does_not(self):
        m, gh = machine([ticket(1, status="building", assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        self.assertTrue(m.run_advance(n, "ok")["step"]["may_ask"])  # implement
        self.assertNotIn("may_ask", m.run_advance(n, "ok")["step"])  # validate
        self.assertTrue(pilot.run_workflow(types.SimpleNamespace(action="show", id="build", step="implement"))["step"]["may_ask"])
        for wf in pilot.load_workflows().values():
            for s in wf["steps"]:
                self.assertEqual(pilot.Machine.step_view(s).get("may_ask", False), bool(s.get("ask")))

    def accept(self, executant):
        m, gh = machine([ticket(1, status="merged")])
        n = m.run_start("accept", 1, data={"executant": executant})["run"]
        for _ in range(4):
            m.run_advance(n, "ok")  # eligibility, plan-cases, check, judge
        return m, gh, n

    def test_a_jump_back_to_the_ai_alternative_lands_on_the_human_one_when_the_human_executes(self):
        for executant, executes in (("human", "run-human"), ("ai", "run-ai")):
            m, gh, n = self.accept(executant)
            self.assertEqual(m.run_show(n)["step"], executes)  # the forward path
            self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "dossier")
            self.assertEqual(m.run_advance(n, "fail")["step"]["id"], executes)  # on_fail of dossier
            m.run_advance(n, "ok")
            m.run_advance(n, "ok")  # judge-2
            self.assertEqual(m.run_advance(n, "fail")["step"]["id"], executes)  # on_fail of judge-2
            for _ in range(3):
                m.run_advance(n, "ok")
            self.assertEqual(m.run_show(n)["step"], "gate")
            self.assertEqual(m.run_advance(n, "reject:execution")["step"]["id"], executes)  # on_reject of the gate
            self.assertEqual(m.run_advance(n, "ok")["step"]["id"], "dossier")  # and the forward path still skips the other

    def test_a_finished_run_neither_ends_resumes_nor_answers_and_an_open_question_is_not_ended(self):
        m, gh = machine([ticket(1, status="building", assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        m.run_advance(n, "blocked", question="Which one?")
        with self.assertRaises(pilot.Refused) as caught:
            m.run_end(n, "ok")
        self.assertEqual(caught.exception.payload["reason"], "question-open")
        self.assertEqual(m.run_show(n)["state"], "waiting-human")
        m.run_answer(n, "that one")
        m.run_end(n, "ok")
        for call in (lambda: m.run_answer(n, "again"), lambda: m.run_resume(n)):
            with self.assertRaises(pilot.Refused) as caught:
                call()
            self.assertEqual(caught.exception.payload["reason"], "run-done")
        cid, record = m._run_comment(n)  # even a finished record that still carries a question reads as done first
        record["question"] = {"step": "implement", "text": "?", "at": "x"}
        m._run_write(n, cid, record)
        for call in (lambda: m.run_answer(n, "again"), lambda: m.run_resume(n)):
            with self.assertRaises(pilot.Refused) as caught:
                call()
            self.assertEqual(caught.exception.payload["reason"], "run-done")

    def test_an_escalation_without_a_gate_is_signalled_shown_on_resume_and_lifted_by_the_advance(self):
        m, gh = machine([ticket(1, status="building", assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        for _ in range(2):
            m.run_advance(n, "ok")
            m.run_advance(n, "fail")
        m.run_advance(n, "ok")
        out = m.run_advance(n, "fail")
        self.assertEqual((out["state"], out["waiting"]["kind"]), ("waiting-human", "escalation"))
        self.assertIn("needs-human", names(gh.store[1]))
        with self.assertRaises(pilot.Refused) as caught:
            m.run_answer(n, "x")
        self.assertEqual(caught.exception.payload["reason"], "no-question")
        resumed = m.run_resume(n)  # shown to the human present: the run keeps waiting, the flag stays
        self.assertEqual((resumed["state"], resumed["ask_human"]["kind"], resumed["ask_human"]["failures"]), ("waiting-human", "escalation", {"from": "check", "failures": 3}))
        self.assertIn("needs-human", names(gh.store[1]))
        out = m.run_advance(n, "ok")  # the human decided: the run goes on and the signal is lifted
        self.assertEqual((out["state"], "escalated" in m.run_show(n)["data"]), ("running", False))
        self.assertNotIn("needs-human", names(gh.store[1]))
        self.assertEqual(m.run_resume(n)["state"], "running")

    def test_an_escalation_keeps_the_last_problems_truncated_and_shows_them_where_the_human_looks(self):
        m, gh = machine([ticket(1, status="building", assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        m.run_advance(n, "ok")
        for _ in range(2):
            m.run_advance(n, "ok")
            m.run_advance(n, "fail", problems=["old-problem: earlier"])
        m.run_advance(n, "ok")
        long = "missing-test: " + "x" * 300
        out = m.run_advance(n, "fail", problems=[long] + ["p%d: m" % i for i in range(8)])
        problems = out["waiting"]["problems"]
        self.assertEqual((len(problems), len(problems[0]), problems[1]), (5, 120, "p0: m"))  # the last failure's, capped and cut
        self.assertEqual(out["waiting"]["failures"], 3)
        self.assertEqual(out["loops"], {"check": 2})  # retries spent: the escalating failure is the third, not a retry
        shown = m.run_resume(n)["ask_human"]["failures"]
        self.assertEqual((shown["failures"], shown["problems"]), (3, problems))
        self.assertTrue(any("p0: m" in text for _n, text in gh.posted if "pilot:run" not in text))  # the needs-human mirror comment

    def test_the_failure_rule_names_gate_or_wait_only(self):
        wfs = pilot.load_workflows()
        wfs["build"]["steps"][3]["on_fail"]["then"] = "ask"
        self.assertIn("bad-on-fail-then", {p["code"] for p in pilot.workflow_problems(wfs)})


class SnapshotRunsTests(unittest.TestCase):
    """The snapshot carries the runs in progress (read from the run comments), so a refresh that prunes older events never hides one."""

    def setup(self):
        m, gh = machine([ticket(1, status="building", level="task"), ticket(2, status="building", level="task"),
                         ticket(3, status="building", level="task"), ticket(4, status="ready", level="task"), ticket(5, status="planned")])
        gh.issue_events = lambda n: []
        return m, gh

    def test_in_progress_runs_are_compact_rows_without_the_token_and_done_ones_are_left_out(self):
        m, gh = self.setup()
        a = m.run_start("build", 1, session_url="https://claude.ai/code/session_x")["run"]
        m.run_advance(a, "ok")
        m.run_advance(a, "blocked", question="Q" * 500)
        b = m.run_start("build", 2)["run"]
        c = m.run_start("build", 3)["run"]
        m.run_end(c, "ok")
        free = m.run_start("need", title="x")["run"]
        doc = m.snapshot()
        rows = {r["n"]: r for r in doc["runs"]}
        self.assertEqual(sorted(rows), sorted([a, b, free]))  # c is done; 4 and 5 have no run comment (skipped, not failed)
        self.assertEqual(m.runs_failed, 0)
        r = rows[a]
        self.assertEqual((r["workflow"], r["state"], r["awaiting"]["kind"], r["awaiting"]["step"]), ("build", "waiting-human", "question", "ask"))
        self.assertEqual((len(r["question"]), len(r["awaiting"]["text"])), (pilot.RUN_TEXT_MAX, pilot.RUN_TEXT_MAX))
        self.assertEqual(set(r["session"]), {"kind", "who", "url", "started"})
        self.assertEqual(r["session"]["url"], "https://claude.ai/code/session_x")
        self.assertIn("at", r)
        self.assertNotIn("token", json.dumps(doc["runs"]))
        self.assertEqual(rows[b]["state"], "running")

    def test_an_escalation_row_carries_its_failures(self):
        m, gh = self.setup()
        n = m.run_start("build", 1)["run"]
        cid, record = m._run_comment(n)
        record["state"] = "waiting-human"
        record["data"]["escalated"] = {"from": "check", "failures": 3}
        m._run_write(n, cid, record)
        row = m.snapshot()["runs"][0]
        self.assertEqual((row["awaiting"], row["escalated"]), ({"kind": "escalation", "step": record["step"]}, {"from": "check", "failures": 3}))

    def test_a_run_comment_that_cannot_be_read_is_counted_and_never_fails_the_snapshot(self):
        m, gh = self.setup()
        good = m.run_start("build", 1)["run"]
        m.run_start("build", 2)
        real = gh.comment_items
        def flaky(number):
            if number == 2:
                raise pilot.GhError("gh: throttled")
            if number == 3:
                return [{"id": 9, "body": m.RUN_MARK + "\n```json\nnot json\n```"}]
            return real(number)
        gh.comment_items = flaky
        doc = m.snapshot()
        self.assertEqual([r["n"] for r in doc["runs"]], [good])
        self.assertEqual(m.runs_failed, 2)  # 2 (throttled) and 3 (unreadable)

    def test_the_size_limit_shrinks_the_runs_with_the_tickets(self):
        m, gh = self.setup()
        for n in (1, 2, 3):
            m.run_start("build", n)
        full = m.snapshot()
        size = len(json.dumps(full, ensure_ascii=False).encode())
        with unittest.mock.patch.object(pilot, "SNAPSHOT_MAX_BYTES", size - 50):
            doc = m.snapshot()
        self.assertTrue(doc["truncated"])
        self.assertLess(len(doc["issues"]), len(full["issues"]))
        self.assertLessEqual(len(json.dumps(doc, ensure_ascii=False).encode()), size - 50)
        kept = {r["n"] for r in doc["issues"]}
        self.assertTrue({r["n"] for r in doc["runs"]} <= kept)


class SignalKindsTests(unittest.TestCase):
    def wait(self, m, n, kind):
        cid, record = m._run_comment(n)
        record["state"], record["awaiting"] = "waiting-human", {"kind": kind, "step": record["step"]}
        m._run_write(n, cid, record)

    def test_a_gate_sets_the_label_without_a_comment_and_leaving_the_wait_removes_it(self):
        m, gh = machine([ticket(1, status="building", level="task")])
        n = m.run_start("build", 1)["run"]
        self.wait(m, n, "gate")
        self.assertIn("needs-human", names(gh.store[1]))
        self.assertFalse([1 for _n, text in gh.posted if "pilot:run" not in text])  # a gate needs no notification comment
        cid, record = m._run_comment(n)
        record["state"] = "running"
        record.pop("awaiting")
        m._run_write(n, cid, record)
        self.assertNotIn("needs-human", names(gh.store[1]))

    def test_an_input_or_a_discussion_sets_no_label(self):
        for kind in ("input", "discussion"):
            m, gh = machine([ticket(1, status="building", level="task")])
            n = m.run_start("build", 1)["run"]
            self.wait(m, n, kind)
            self.assertNotIn("needs-human", names(gh.store[1]), kind)

    def test_ending_a_run_removes_the_signal(self):
        m, gh = machine([ticket(1, status="building", level="task")])
        n = m.run_start("build", 1)["run"]
        self.wait(m, n, "gate")
        cid, record = m._run_comment(n)
        record.pop("awaiting")
        m._run_write(n, cid, record)
        self.assertEqual(m.run_end(n, "ok")["event"]["state"], "done")
        self.assertNotIn("needs-human", names(gh.store[1]))


class TicketTests(unittest.TestCase):
    def test_a_ticket_is_created_at_a_status_its_level_has_and_linked_under_its_parent(self):
        m, gh = machine([issue(1, ["level:epic", "status:forming"])])
        out = m.ticket_create("story", "feature", "Filter", "Entries: search-filter", "forming", parent=1, priority="P1", labels=["express"])
        self.assertEqual(set(out["labels"]), {"level:story", "type:feature", "status:forming", "priority:P1", "express"})
        self.assertEqual(gh.subs[1], [out["issue"]])
        self.assertEqual(out["event"]["action"], "created")
        for level, status in (("task", "forming"), ("epic", "ready")):
            with self.assertRaises(pilot.Refused):
                m.ticket_create(level, "tech", "x", "", status)

    def test_a_tickets_scope_and_globs_are_stored_in_its_body_and_read_back(self):
        m, gh = machine([ticket(1, status="planning", level="story")])
        out = m.ticket_create("task", "tech", "x", "Entries: f", "ready", scope=["search", "export"], globs=["web/*", "api/x.py"])
        body = gh.store[out["issue"]]["body"]
        self.assertEqual(pilot_checks.ticket_scope(body), {"scope": ["search", "export"], "globs": ["web/*", "api/x.py"]})
        self.assertTrue(body.startswith("Entries: f\n"))
        self.assertEqual(pilot_checks.ticket_scope(gh.store[m.ticket_create("task", "tech", "y", "b", "ready")["issue"]]["body"]), {})
        m.ticket_scope(out["issue"], ["search"], [])  # replaced, not appended
        self.assertEqual(pilot_checks.ticket_scope(gh.store[out["issue"]]["body"]), {"scope": ["search"]})
        self.assertEqual(gh.store[out["issue"]]["body"].count("Scope:"), 1)
        self.assertEqual(gh.store[out["issue"]]["body"].count("Globs:"), 0)

    def test_a_merged_pr_moves_its_ticket_and_derives_the_parent(self):
        m, gh = machine([ticket(1, status="planned"), ticket(2, status="reviewing", level="task"), ticket(3, status="merged", level="task"),
                         ticket(4, status="ready")], subs={1: [2, 3]})
        gh.store[2]["parent_issue_url"] = "https://api.github.com/repos/o/r/issues/1"
        out = m.ticket_merged(2)
        self.assertEqual((out["status"], out["parent"]["status"]), ("status:merged", "status:merged"))
        self.assertEqual(m.ticket_merged(2)["status"], "status:merged")  # idempotent
        with self.assertRaises(pilot.Refused):
            m.ticket_merged(4)

    def test_the_two_human_closings(self):
        m, gh = machine([ticket(1, status="forming"), ticket(2, status="to-plan"), ticket(3, status="ready")])
        self.assertEqual(m.ticket_close_forming(1)["status"], "status:to-plan")
        self.assertEqual(m.ticket_close_forming(2, drop=True)["state"], "closed")
        for number, drop in ((2, False), (3, True)):
            with self.assertRaises(pilot.Refused):
                m.ticket_close_forming(number, drop=drop)

    def test_a_split_story_follows_its_tasks_and_an_epic_its_stories(self):
        m, gh = machine([ticket(1, status="planned"), ticket(2, status="ready", level="task"), ticket(3, status="ready", level="task")],
                        subs={1: [2, 3]})
        self.assertFalse(m.derive(1)["changed"])
        gh.store[2]["labels"] = [{"name": "status:building"}, {"name": "level:task"}]
        self.assertEqual(m.derive(1)["status"], "status:building")
        for n in (2, 3):
            gh.store[n]["labels"] = [{"name": "status:merged"}, {"name": "level:task"}]
        self.assertEqual(m.derive(1)["status"], "status:merged")
        m2, gh2 = machine([issue(1, ["level:epic", "status:planned"]), ticket(2, status="merged"), ticket(3, status="done", state="closed")], subs={1: [2, 3]})
        self.assertEqual(m2.derive(1)["status"], "status:planned")  # a story that is merged, open or closed, is not done
        gh2.store[2]["labels"] = [{"name": "status:done"}]
        self.assertEqual(m2.derive(1)["status"], "status:done")
        self.assertEqual(gh2.store[1]["state"], "closed")

    def test_a_ticket_stays_open_while_merged_and_closes_at_done(self):
        m, gh = machine([ticket(1, status="reviewing")])
        self.assertEqual(m.set(1, "merged")["state"], "open")
        self.assertEqual(m.set(1, "done")["state"], "closed")
        self.assertEqual(gh.store[1]["state"], "closed")


class MergedTicketTests(unittest.TestCase):
    def test_a_merged_ticket_is_open_so_the_snapshot_and_the_recette_run_still_see_it(self):
        m, gh = machine([ticket(1, status="reviewing"), ticket(2, status="merged")])
        m.set(1, "merged")
        self.assertEqual({r["n"]: r["l"] for r in m.snapshot()["issues"]}[1], ["level:story", "status:merged", "type:feature"])
        self.assertEqual(m.run_start("accept", 1)["run"], 1)  # the Recette starts on the open, merged ticket
        m.set(1, "done")
        self.assertEqual({r["n"] for r in m.snapshot()["issues"]}, {2})  # `done` closed it: out of the cockpit's open list


class PullRequestTests(unittest.TestCase):
    def machine(self, runs):
        m, gh = machine([])
        gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "body": "Ticket: #1"}
        gh.check_runs = lambda sha: runs
        gh.create_pull = lambda title, body, head, base: {"number": 7, "html_url": "u", "head": {"sha": "abc"}}
        gh.merge_pull = lambda n, method: {"merged": True, "sha": "def"}
        return m

    def test_pr_open_returns_the_pr_already_open_for_the_branch(self):
        m = self.machine([])
        m.gh.store[5] = {**issue(5, ["x"], pr=True), "head": {"ref": "feat/x", "sha": "aaa"}, "html_url": "u5"}
        got = m.pr_open("feat/x", "t", "b")
        self.assertEqual((got["pr"], got.get("existing")), (5, True))
        self.assertEqual(m.pr_open("feat/y", "t", "b")["pr"], 7)

    def test_pr_merge_is_refused_before_merging_when_the_body_names_no_ticket(self):
        m = self.machine([])
        m.gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "body": "Summary only"}
        merged = []
        m.gh.merge_pull = lambda n, method: merged.append(n) or {"merged": True, "sha": "d"}
        with self.assertRaises(pilot.Refused) as caught:
            m.pr_merge(7, require_ticket=True)
        self.assertEqual(caught.exception.payload["reason"], "no-ticket-line")
        self.assertEqual(merged, [])
        self.assertTrue(m.pr_merge(7)["merged"])  # a docs PR names no ticket: it merges

    def test_the_ci_verdict_is_green_pending_or_red(self):
        done = {"name": "t", "status": "completed", "conclusion": "success"}
        self.assertEqual(self.machine([]).pr_ci(7)["ci"], "green")  # a docs-only PR runs no check
        self.assertEqual(self.machine([done]).pr_ci(7)["ci"], "green")
        self.assertEqual(self.machine([done, {"name": "b", "status": "in_progress", "conclusion": None}]).pr_ci(7)["ci"], "pending")
        red = self.machine([done, {"name": "b", "status": "completed", "conclusion": "failure"}]).pr_ci(7)
        self.assertEqual((red["ci"], red["failed"]), ("red", ["b"]))

    def test_no_check_yet_on_a_young_pr_is_pending_and_on_an_old_one_green(self):
        now = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
        young = {"created_at": "2026-01-01T11:59:30Z", "updated_at": "2026-01-01T11:59:30Z"}
        old = {"created_at": "2026-01-01T11:00:00Z", "updated_at": "2026-01-01T11:00:00Z"}
        self.assertEqual(pilot_checks.ci_verdict(young, [], now)["ci"], "pending")
        self.assertEqual(pilot_checks.ci_verdict(young, [], now)["ci_reason"], "no-check-yet")
        self.assertEqual(pilot_checks.ci_verdict(old, [], now)["ci"], "green")
        self.assertEqual(pilot_checks.ci_verdict({**old, "updated_at": "2026-01-01T11:59:59Z"}, [], now)["ci"], "pending")  # a recent push
        done = {"name": "t", "status": "completed", "conclusion": "success"}
        self.assertEqual(pilot_checks.ci_verdict(young, [done], now)["ci"], "green")
        m = self.machine([])
        stamp = pilot.now_iso()
        m.gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "created_at": stamp, "updated_at": stamp}
        self.assertEqual((m.pr_ci(7)["ci"], m.pr_ci(7)["ci_reason"]), ("pending", "no-check-yet"))

    def ci_check(self, runs, pull=None, run=None, **args):
        m = self.machine(runs)
        m.gh.get_pull = lambda n, pull=pull: {"number": n, "head": {"sha": "abc"}, **(pull or {})}
        slept = []
        with unittest.mock.patch.object(pilot_checks, "_sleep", slept.append):
            got = pilot_checks.CHECKS["build.pr-ci"](pilot_checks.Ctx(args, ".", run, m))
        return [p["code"] for p in got], slept

    def test_the_pr_ci_check_waits_itself_and_fails_on_red_timeout_or_no_pr(self):
        ok = [{"name": "t", "status": "completed", "conclusion": "success"}]
        bad = [{"name": "t", "status": "completed", "conclusion": "failure"}]
        queued = [{"name": "t", "status": "queued", "conclusion": None}]
        stamp = pilot.now_iso()
        self.assertEqual(self.ci_check(ok, pr="7"), ([], []))
        self.assertEqual(self.ci_check(bad, pr="7"), (["ci-red"], []))  # red is immediate: no wait
        self.assertEqual(self.ci_check(queued, pr="7", wait="30"), (["ci-timeout"], [pilot_checks.CI_POLL] * 2))
        self.assertEqual(self.ci_check([], {"created_at": stamp, "updated_at": stamp}, pr="7", wait="15")[0], ["ci-timeout"])
        self.assertEqual(self.ci_check([], pr="7"), ([], []))  # an old PR with no check at all is green
        self.assertEqual(self.ci_check(ok, run={"pr": 7}), ([], []))  # the PR `pr open --run` noted
        self.assertEqual(self.ci_check(ok), (["ci-no-pr"], []))
        # pending, then green: the check polls and passes
        m = self.machine(queued)
        m.gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}}
        slept = []
        def settle(seconds):
            slept.append(seconds)
            m.gh.check_runs = lambda sha: ok
        with unittest.mock.patch.object(pilot_checks, "_sleep", settle):
            self.assertEqual(pilot_checks.CHECKS["build.pr-ci"](pilot_checks.Ctx({"pr": "7"}, ".", None, m)), [])
        self.assertEqual(len(slept), 1)
        for cid in ("build.pr-ci", "design-system.pr-ci", "technical-frame.pr-ci"):
            self.assertIn(cid, pilot_checks.CHECKS)
            self.assertIn(cid, pilot_checks.NEEDS_GH)

    def test_pr_open_with_a_run_notes_the_pr_in_it(self):
        m, gh = machine([ticket(1, status="building", assignees=["bot"])])
        n = m.run_start("build", 1)["run"]
        gh.create_pull = lambda title, body, head, base: {"number": 9, "html_url": "u", "head": {"sha": "abc"}}
        out = pilot.run(pilot.build_parser().parse_args(["pr", "open", "--branch", "b", "--title", "t", "--run", str(n)]), gh)
        self.assertEqual(out["pr"], 9)
        self.assertEqual(m.run_show(n)["data"]["pr"], 9)
        made = []
        gh.create_pull = lambda title, body, head, base: made.append(1) or {"number": 10, "html_url": "u", "head": {"sha": "abc"}}
        with self.assertRaises(pilot.Refused):
            pilot.run(pilot.build_parser().parse_args(["pr", "open", "--branch", "c", "--title", "t", "--run", "999"]), gh)
        m.run_end(n, "ok")
        with self.assertRaises(pilot.Refused) as caught:
            pilot.run(pilot.build_parser().parse_args(["pr", "open", "--branch", "c", "--title", "t", "--run", str(n)]), gh)
        self.assertEqual(caught.exception.payload["reason"], "run-done")
        self.assertEqual(made, [])  # no PR was created for an unknown or finished run

    def test_a_merge_refused_for_the_ci_keeps_ci_not_green_and_names_the_cause_apart(self):
        m = self.machine([])
        stamp = pilot.now_iso()
        m.gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "body": "", "created_at": stamp, "updated_at": stamp}
        with unittest.mock.patch.object(pilot_checks, "_sleep", lambda s: None), unittest.mock.patch.object(pilot_checks, "CI_WAIT", 0):
            with self.assertRaises(pilot.Refused) as caught:
                m.pr_merge(7)
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["ci_reason"]), ("ci-not-green", "no-check-yet"))

    def test_the_merge_waits_out_the_no_check_yet_period_and_refuses_when_it_never_ends(self):
        stamp = pilot.now_iso()
        young = {"created_at": stamp, "updated_at": stamp}
        m = self.machine([])
        m.gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "body": "", **young}
        slept = []
        def settle(seconds):
            slept.append(seconds)
            m.gh.check_runs = lambda sha: [{"name": "t", "status": "completed", "conclusion": "success"}]
        with unittest.mock.patch.object(pilot_checks, "_sleep", settle):
            self.assertTrue(m.pr_merge(7)["merged"])
        self.assertEqual(len(slept), 1)
        m = self.machine([])
        m.gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "body": "", **young}
        slept = []
        with unittest.mock.patch.object(pilot_checks, "_sleep", slept.append), unittest.mock.patch.object(pilot_checks, "CI_WAIT", 30):
            with self.assertRaises(pilot.Refused) as caught:
                m.pr_merge(7)
        self.assertEqual((caught.exception.payload["reason"], caught.exception.payload["ci_reason"], len(slept)), ("ci-not-green", "no-check-yet", 2))

    def merging(self, body, issues):
        m, gh = machine(issues)
        gh.get_pull = lambda n: {"number": n, "head": {"sha": "abc"}, "body": body}
        gh.check_runs = lambda sha: []
        gh.merge_pull = lambda n, method: {"merged": True, "sha": "def"}
        return m, gh

    def test_the_merge_marks_the_tickets_the_body_names_merged_and_derives_the_parent(self):
        m, gh = self.merging("Summary\n\n## PILOT ticket\n\nTicket: #2\n", [ticket(1, status="planned"), ticket(2, status="reviewing", level="task"),
                                                                       ticket(3, status="ready")])
        gh.subs[1] = [2]
        gh.store[2]["parent_issue_url"] = "https://api.github.com/repos/o/r/issues/1"
        out = m.pr_merge(7)
        self.assertEqual((out["tickets"], out["left"]), ([2], []))
        self.assertEqual(names(gh.store[2]), ["level:task", "status:merged", "type:feature"])
        self.assertEqual(gh.store[2]["state"], "open")  # the ticket stays open until its Recette
        self.assertIn("status:merged", names(gh.store[1]))
        self.assertEqual(len(out["events"]), 2)

    def test_a_ticket_in_another_status_is_left_and_a_closing_keyword_names_nothing(self):
        m, gh = self.merging("Ticket: #3\nCloses #2", [ticket(2, status="reviewing"), ticket(3, status="ready")])
        out = m.pr_merge(7)
        self.assertEqual((out["tickets"], [l["issue"] for l in out["left"]]), ([], [3]))
        self.assertIn("status:reviewing", names(gh.store[2]))
        m, gh = self.merging("Ticket: #2", [ticket(2, status="reviewing")])
        gh.merge_pull = lambda n, method: {"merged": False}
        self.assertNotIn("tickets", m.pr_merge(7))

    def test_a_pr_merged_by_hand_is_reconciled_and_the_open_prs_ticket_is_shown(self):
        m, gh = machine([ticket(1, status="reviewing"), ticket(2, status="building"), ticket(3, status="reviewing"), ticket(4, status="ready"),
                         issue(9, ["x"], body="Ticket: #4", pr=True)])
        gh.closed = [{"number": 5, "merged_at": "2026-01-01T00:00:00Z", "body": "Ticket: #1\nTicket: #4"},
                     {"number": 6, "merged_at": None, "body": "Ticket: #2"}]
        out = m.reconcile()
        self.assertEqual((out["tickets"], out["left"]), ([1], []))  # #4 is not in building or reviewing, #2's PR was closed unmerged
        self.assertIn("status:merged", names(gh.store[1]))
        self.assertEqual(m.reconcile()["tickets"], [])
        self.assertEqual(next(r for r in m.snapshot()["issues"] if r["n"] == 4)["r"], 9)

    def test_a_pr_is_merged_only_on_green(self):
        self.assertTrue(self.machine([]).pr_merge(7)["merged"])
        with self.assertRaises(pilot.Refused) as caught:
            self.machine([{"name": "b", "status": "queued", "conclusion": None}]).pr_merge(7)
        self.assertEqual(caught.exception.payload["reason"], "ci-not-green")
        self.assertEqual(self.machine([]).pr_open("br", "t", "b")["pr"], 7)


class ConfigTests(unittest.TestCase):
    def test_a_dotted_key_is_written_without_touching_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".pilot", "state.json")
            pilot.config_set("language", "fr", path)
            pilot.config_set("commands.test", "npm test", path)
            self.assertEqual(pilot.config_value("commands.test", path), "npm test")
            self.assertEqual(pilot.config_value("language", path), "fr")
            for key in ("nope", "commands.deploy", "executant"):
                with self.assertRaises(pilot.Refused):
                    pilot.config_set(key, "x", path)
            pilot.config_set("executant", "human", path)
            self.assertEqual(pilot.config_value("executant", path), "human")
            pilot.config_set("gate.build", "features", path)
            self.assertEqual(pilot.config_value("gate.build", path), "features")
            for key, value in (("gate.build", "sometimes"), ("gate.deploy", "never")):
                with self.assertRaises(pilot.Refused):
                    pilot.config_set(key, value, path)


class LabelMigrationTests(unittest.TestCase):
    def test_v5_labels_become_v6_labels_and_the_rest_is_reported(self):
        m, gh = machine([issue(1, ["status:dev-ready", "type:feature", "level:story"]), issue(2, ["status:in-review", "type:bug", "level:task"]),
                         issue(3, ["level:epic", "type:feature"]), issue(4, ["type:poc", "status:poc-review"]), issue(5, ["status:ready", "type:tech"])])
        dry = m.migrate_labels()
        by = {c["issue"]: c for c in dry["changes"]}
        self.assertEqual(by[1]["add"], ["status:ready"])
        self.assertEqual((by[2]["add"], by[2]["remove"]), (["fix", "status:reviewing", "type:tech"], ["status:in-review", "type:bug"]))
        self.assertEqual(by[3]["add"], ["status:planned"])
        m2, _ = machine([issue(8, ["status:backlog", "type:bug", "level:task"]), issue(9, ["status:in-spec", "type:bug", "level:task"]),
                         issue(10, ["status:backlog", "type:feature", "level:story"])])
        got = {c["issue"]: c["add"] for c in m2.migrate_labels()["changes"]}
        self.assertEqual((got[8], got[9]), (["fix", "status:ready", "type:tech"], ["fix", "status:ready", "type:tech"]))  # a bug goes straight to the build
        self.assertEqual(got[10], ["status:to-plan"])  # a story still waits for its plan
        self.assertNotIn(5, by)  # already v6
        self.assertEqual(sorted(dry["unmapped"][0]["labels"]), ["status:poc-review", "type:poc"])
        self.assertIn("status:dev-ready", names(gh.store[1]))  # a dry run writes nothing
        m.migrate_labels(apply=True)
        self.assertEqual(names(gh.store[1]), ["level:story", "status:ready", "type:feature"])

    def test_what_a_migration_cannot_make_resumable_is_listed_and_a_merged_ticket_is_unassigned_on_apply(self):
        m, gh = machine([issue(1, ["status:in-qa", "type:feature", "level:story"], assignees=["bot"]),
                         issue(2, ["status:in-dev", "type:feature", "level:story"], assignees=["bot"]),
                         issue(3, ["status:changes-requested", "type:feature", "level:task"], assignees=["bot"]),
                         issue(4, ["status:in-dev", "type:feature", "level:story"]),  # unassigned: the pool takes it as it is
                         issue(5, ["status:in-spec", "type:bug", "level:task"], assignees=["bot"]),
                         issue(6, ["status:in-spec", "type:feature", "level:story"], assignees=["bot"])])
        dry = m.migrate_labels()
        got = {a["issue"]: a["code"] for a in dry["attention"]}
        self.assertEqual(got, {1: "merged-assigned", 2: "no-run", 3: "no-reclaim", 5: "no-run", 6: "no-run"})
        self.assertIn("set 5 --status ready --unassign", next(a["do"] for a in dry["attention"] if a["issue"] == 5))  # a v5 bug in spec is `ready`
        self.assertIn("set 6 --status to-plan --unassign", next(a["do"] for a in dry["attention"] if a["issue"] == 6))
        self.assertIn("set 2 --status ready --unassign", next(a["do"] for a in dry["attention"] if a["issue"] == 2))
        self.assertEqual(gh.store[1]["assignees"], [{"login": "bot"}])  # a dry run writes nothing
        m.migrate_labels(apply=True)
        self.assertEqual((gh.store[1]["assignees"], gh.store[2]["assignees"]), ([], [{"login": "bot"}]))  # only the merged one is cleared
        marked = {l["issue"]: l["reasons"] for l in dry["legacy"]}
        self.assertNotIn(1, marked)  # a merged ticket is fixed by --apply itself: it stays in PILOT
        self.assertEqual(marked, {2: ["no-run"], 3: ["no-reclaim"], 5: ["no-run"], 6: ["no-run"]})


OLD_BEHAVIOR = """---
type: Behavior
title: Search places by name
description: A traveler searches places by part of their name.
status: stable
pilot:
  status: implemented
  tickets: [1]
---

A traveler searches places by part of their name. The match is a case-insensitive substring match on the place name.
"""
OLD_PERSONA = """---
type: Persona
title: Marie, 61, keyboard only
description: Retired librarian, uses only the keyboard and a screen reader.
status: stable
pilot:
  status: implemented
  tickets: []
---

Marie, 61, uses a screen reader and never a mouse.
"""
OLD_FLOW = """---
type: UserFlow
title: Find the nearest step-free place
description: From a name search to the nearest step-free place.
status: stable
pilot:
  status: implemented
  tickets: []
---

Goal: find the nearest place with step-free access. Personas: marie-keyboard-only. 1. Run a search -> only step-free places are listed.
"""
OLD_GUIDELINE = """---
type: Guideline
title: Standard library only
description: Depend on nothing but the Python standard library.
status: stable
pilot:
  status: accepted
  tickets: []
---

Add no third-party dependency.
"""
OLD_ADR = """---
type: ADR
title: Depend only on the Python standard library
description: accessplaces uses nothing but the Python standard library.
status: draft
pilot:
  status: proposed
  tickets: []
---

## Context

The tool must run offline.

## Decision

Standard library only.
"""
NEW_BEHAVIOR = """---
type: Behavior
title: Search places by name
description: A traveler searches places by part of their name.
status: stable
pilot:
  status: implemented
  scope: [search]
  tickets: [1]
---

## Need

- S1 | text: A traveler searches places by part of their name.

## Criteria

- C1 | when: the traveler types part of a name | then: the matching places are listed | by: test | source: S1
"""


class LegacyDocumentTests(unittest.TestCase):
    """Documents written before v6 lack parts of their format: reported as `legacy-format` (a warning), counted by `doctor`, never converted."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.old = os.getcwd()
        os.chdir(self._tmp.name)
        self.addCleanup(os.chdir, self.old)
        for rel, text in (("wiki/search/search-by-name.md", OLD_BEHAVIOR), ("wiki/search/filter.md", NEW_BEHAVIOR),
                          ("wiki/persona/marie.md", OLD_PERSONA), ("wiki/user-flow/nearest.md", OLD_FLOW),
                          ("architecture/guidelines/stdlib-only.md", OLD_GUIDELINE), ("architecture/adr/0001-stdlib.md", OLD_ADR)):
            path = pathlib.Path(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.wiki, self.arch = pilot.Wiki("wiki"), pilot.Architecture("architecture")
        self.wiki.reindex()
        self.arch.reindex()

    def found(self, report):
        return {f["entry"]: f for f in report["findings"] if f["code"] == "legacy-format"}

    def test_lint_names_what_each_old_entry_lacks_and_still_passes(self):
        report = self.wiki.lint(FakeGh([issue(1)]))
        got = self.found(report)
        self.assertEqual(sorted(got), ["marie", "nearest", "search-by-name"])  # the conforming entry is not reported
        self.assertEqual(got["search-by-name"]["missing"], ["pilot.scope", "Need", "Criteria"])
        self.assertEqual(got["marie"]["missing"], ["Usage"])
        self.assertEqual(got["nearest"]["missing"], ["pilot.scope", "pilot.personas", "Steps"])
        self.assertEqual({f.get("level") for f in got.values()}, {"warn"})
        self.assertTrue(report["ok"])  # a warning: the other findings' pass/fail is unchanged
        arch = self.found(self.arch.lint())
        self.assertEqual(arch["stdlib-only"]["missing"], ["pilot.scope", "Source", "Statements"])
        self.assertEqual(arch["0001-stdlib"]["missing"], ["pilot.scope", "Decisions"])

    def test_doctor_counts_them_without_failing(self):
        m, _gh = machine([])
        got = m.doctor(modules={"wiki": True, "architecture": True})
        check = next(c for c in got["checks"] if c["name"] == "legacy-documents")
        self.assertTrue(check["ok"])
        self.assertEqual(check["count"], 5)
        self.assertIn("wiki/persona/marie.md", check["paths"])
        self.assertIn("/pilot-user-flow", check["detail"])
        self.assertIn("legacy-documents", [n["name"] for n in got["notes"]])  # shown without --verbose
        self.assertTrue(got["ok"], got)

    def test_doctor_lists_at_most_ten_paths_and_says_none_when_all_conform(self):
        for n in range(12):
            pathlib.Path(f"wiki/persona/p{n}.md").write_text(OLD_PERSONA, encoding="utf-8")
        m, _gh = machine([])
        check = next(c for c in m.doctor(modules={"wiki": True})["checks"] if c["name"] == "legacy-documents")
        self.assertEqual((check["count"], len(check["paths"])), (15, 10))
        for path in pathlib.Path("wiki").rglob("*.md"):
            if path.name != "filter.md" and path.name != "index.md":
                path.unlink()
        self.wiki.reindex()
        check = next(c for c in m.doctor(modules={"wiki": True})["checks"] if c["name"] == "legacy-documents")
        self.assertEqual((check["count"], check["detail"]), (0, "none"))

    def test_no_module_no_check(self):
        m, _gh = machine([])
        self.assertNotIn("legacy-documents", [c["name"] for c in m.doctor(modules={})["checks"]])


class LegacyLabelTests(unittest.TestCase):
    def test_a_flag_with_no_run_record_is_a_legacy_attention_and_a_run_flag_is_not(self):
        m, gh = machine([issue(1, ["status:ready", "type:feature", "level:story", "needs-human"]),
                         issue(2, ["status:building", "type:feature", "level:story", "needs-human"])])
        gh.run_comments = {2: [{"id": 1, "body": m.RUN_MARK + "\n```json\n{}\n```"}]}
        dry = m.migrate_labels()
        legacy = [a for a in dry["attention"] if a["code"] == "flag-legacy"]
        self.assertEqual([a["issue"] for a in legacy], [1])
        self.assertIn("removes the `needs-human` label", legacy[0]["do"])
        self.assertIn("set 1 --status ready|to-plan --unassign", legacy[0]["do"])
        self.assertEqual(dry["changes"], [])  # a flag alone changes nothing

    def test_workflow_labels_are_listed_and_removed_on_apply_only(self):
        m, gh = machine([issue(1, ["status:ready", "type:tech", "level:task", "workflow:build", "workflow:qa"]), issue(2, ["status:ready", "type:tech", "level:task"])])
        dry = m.migrate_labels()
        self.assertEqual(dry["obsolete"], [{"issue": 1, "labels": ["workflow:build", "workflow:qa"]}])
        self.assertIn("workflow:*", dry["obsolete_note"])
        self.assertIn("workflow:build", names(gh.store[1]))  # a dry run writes nothing
        m.migrate_labels(apply=True)
        self.assertEqual(names(gh.store[1]), ["level:task", "status:ready", "type:tech"])

    def test_obsolete_repo_labels_are_listed_and_never_deleted(self):
        m, gh = machine([])
        old = {"status:in-dev", "status:poc-review", "type:poc", "type:bug", "type:e2e", "workflow:build", "run:need", "my-own-label"}
        gh.labels = set(pilot.LABELS) | old
        gh.delete_label = lambda name: self.fail("a repo label is never deleted by the tool")
        for apply in (False, True):
            got = m.migrate_labels(apply=apply)
            self.assertEqual(got["obsolete_repo_labels"], ["status:in-dev", "status:poc-review", "type:bug", "type:e2e", "type:poc", "workflow:build"])
        self.assertIn("gh label delete", got["obsolete_repo_hint"])
        gh.labels = set(pilot.LABELS)
        self.assertEqual(m.migrate_labels()["obsolete_repo_labels"], [])

    def test_resolve_names_a_legacy_status_instead_of_a_wrong_one(self):
        for old in ("status:dev-ready", "status:in-dev", "status:qa"):
            m, _gh = machine([issue(5, [old, "type:feature", "level:story"])])
            for resume in (False, True):
                got = m.resolve("build", 5, resume)
                self.assertEqual((got["action"], got["reason"]), ("stop", "legacy-status"))
                self.assertIn("labels migrate", got["hint"])
        m, _gh = machine([issue(5, ["status:merged", "type:feature", "level:story"])])
        self.assertEqual(m.resolve("build", 5)["reason"], "wrong-status")  # a v6 status keeps the generic answer


class LegacyTicketTests(unittest.TestCase):
    """A ticket `labels migrate` cannot migrate gets `legacy`: outside every workflow and the cockpit, handled by hand."""
    def mk(self):
        return machine([issue(1, ["status:poc-review", "type:poc", "type:feature", "level:story"]),
                        issue(2, ["status:ready", "type:feature", "level:story", "needs-human"]),
                        issue(3, ["status:in-dev", "type:feature", "level:story"], assignees=["bot"]),
                        issue(4, ["status:building", "type:feature", "level:story", "needs-human"]),
                        issue(5, ["status:dev-ready", "type:feature", "level:story"])])

    def test_the_dry_run_lists_what_it_cannot_migrate_and_writes_nothing(self):
        m, gh = self.mk()
        gh.run_comments = {4: [{"id": 1, "body": m.RUN_MARK + "\n```json\n{}\n```"}]}
        dry = m.migrate_labels()
        self.assertEqual({l["issue"]: l["reasons"] for l in dry["legacy"]}, {1: ["unmapped"], 2: ["flag-legacy"], 3: ["no-run"]})
        self.assertIn("--apply", dry["legacy_note"])
        self.assertTrue(all("legacy" not in names(i) for i in gh.store.values()))
        self.assertTrue(dry["attention"] and dry["unmapped"])  # the other outputs stay

    def test_apply_labels_them_keeps_the_mapping_and_is_idempotent(self):
        m, gh = self.mk()
        gh.run_comments = {4: [{"id": 1, "body": m.RUN_MARK + "\n```json\n{}\n```"}]}
        m.migrate_labels(apply=True)
        self.assertEqual([n for n, i in gh.store.items() if "legacy" in names(i)], [1, 2, 3])
        self.assertIn("status:building", names(gh.store[3]))  # the mapping is kept
        self.assertIn("status:ready", names(gh.store[5]))
        self.assertNotIn("legacy", names(gh.store[5]))
        writes = len(gh.calls)
        again = m.migrate_labels(apply=True)
        self.assertEqual((again["legacy"], len(gh.calls)), ([], writes))

    def test_an_already_migrated_ticket_with_a_flag_and_no_run_is_picked_up_next_time(self):
        m, gh = machine([issue(1, ["status:building", "type:feature", "level:story", "needs-human"])])
        self.assertEqual(m.migrate_labels()["changes"], [])
        m.migrate_labels(apply=True)
        self.assertEqual(names(gh.store[1]), ["legacy", "level:story", "needs-human", "status:building", "type:feature"])

    def test_no_command_offers_or_takes_a_legacy_ticket(self):
        m, gh = machine([issue(1, ["status:ready", "type:feature", "level:story", "legacy"]),
                         issue(2, ["status:ready", "type:feature", "level:story"])])
        found = m.pool("build", 5)
        self.assertEqual([c["number"] for c in found["candidates"]], [2])
        self.assertEqual([(e["number"], e["reason"]) for e in found["excluded"]], [(1, "legacy")])
        got = m.resolve("build", 1)
        self.assertEqual((got["action"], got["reason"]), ("stop", "legacy"))
        self.assertIn("remove the `legacy` label", got["hint"])
        self.assertEqual(m.resolve("build", 1, True)["reason"], "legacy")
        for call in (lambda: m.claim("build", 1, "fresh"), lambda: m.run_start("build", 1)):
            with self.assertRaises(pilot.Refused) as caught:
                call()
            self.assertEqual(caught.exception.payload["reason"], "legacy")
            self.assertIn("remove the `legacy` label", caught.exception.payload["hint"])
        self.assertNotIn("legacy", [c["number"] for c in m.pool("build", 5, only={2})["candidates"]])
        m2, _gh2 = machine([issue(7, ["status:building", "type:tech", "level:task", "legacy", "needs-human"])])
        self.assertEqual([(e["number"], e["reason"]) for e in m2.pool("build", 5)["excluded"]], [(7, "legacy")])  # its own reason, not the in-progress one
        self.assertEqual(m.set(1, "ready", add=["on-hold"])["issue"], 1)  # a human's explicit command still works

    def test_the_cockpit_never_receives_it_not_even_in_a_count(self):
        m, gh = machine([issue(1, ["status:planned", "type:feature", "level:story"]), issue(2, ["status:ready", "level:task", "legacy"]),
                         issue(3, ["status:ready", "level:task"])], subs={1: [2, 3]})
        gh.store[1]["sub_issues_summary"] = {"total": 2, "completed": 0}
        gh.store[2]["parent_issue_url"] = gh.store[3]["parent_issue_url"] = "https://api.github.com/repos/o/r/issues/1"
        gh.issue_events = lambda n: []
        doc = m.snapshot()
        self.assertEqual(([r["n"] for r in doc["issues"]], doc["total"]), ([1, 3], 2))
        self.assertEqual(next(r for r in doc["issues"] if r["n"] == 1)["k"], [0, 1])

    def test_derive_ignores_a_legacy_child(self):
        m, gh = machine([ticket(1, status="planned"), ticket(2, status="ready", level="task"), ticket(3, status="merged", level="task")],
                        subs={1: [2, 3]})
        gh.store[2]["labels"].append({"name": "legacy"})
        self.assertEqual(m.derive(1)["status"], "status:merged")
        m2, _gh2 = machine([ticket(1, status="planned"), ticket(2, status="building", level="task")], subs={1: [2]})
        _gh2.store[2]["labels"].append({"name": "legacy"})
        self.assertFalse(m2.derive(1)["changed"])  # only legacy children: its own status stays

    def test_doctor_lists_an_express_run_left_at_a_step_the_workflow_no_longer_has(self):
        m, gh = machine([issue(1, ["run:express"]), issue(2, ["run:express"])])
        m.run_start("express", 1)
        m.run_start("express", 2)
        c, r = m._run_comment(2)
        r["step"] = "build-implement"  # a run of version 9, left mid-build
        m._run_write(2, c, r)
        check = next(c for c in m.doctor(modules={})["checks"] if c["name"] == "express-runs-obsolete")
        self.assertEqual((check["ok"], check["issues"]), (True, [2]))
        note = next(n for n in m.doctor(modules={})["notes"] if n["name"] == "express-runs-obsolete")
        self.assertIn("pilot.py run end <n> --result abandoned", note["detail"])  # the note carries its action

    def test_doctor_lists_them_without_failing_and_sync_knows_the_label(self):
        m, gh = machine([issue(n, ["legacy"]) for n in range(1, 26)])
        got = m.doctor(modules={})
        check = next(c for c in got["checks"] if c["name"] == "legacy-tickets")
        self.assertTrue(got["ok"] and check["ok"])
        self.assertEqual((check["count"], len(check["issues"])), (25, 20))
        self.assertIn("remove the `legacy` label", check["detail"])
        m0, _g = machine([])
        self.assertEqual(next(c for c in m0.doctor(modules={})["checks"] if c["name"] == "legacy-tickets")["detail"], "none")
        self.assertIn("legacy", pilot.required_labels(m.wfs))
        gh.labels = set()
        self.assertIn("legacy", m.sync_labels(dry_run=True)["create"])


class LabelsTests(unittest.TestCase):
    def test_a_sync_dry_run_lists_what_it_would_do_and_writes_nothing(self):
        m, gh = machine([])
        gh.labels = {"needs-human", "status:ready"}
        gh.upsert_label = lambda *a: self.fail("a dry run writes nothing")
        out = m.sync_labels(dry_run=True)
        self.assertTrue(out["dry_run"])
        self.assertEqual(out["update"], ["needs-human", "status:ready"])
        self.assertIn("run:need", out["create"])
        self.assertEqual(len(out["create"]) + len(out["update"]), out["labels"])

    def test_sync_creates_the_missing_labels_and_patches_the_others(self):
        m, gh = machine([])
        created, patched = [], []
        gh.label_names = lambda: {"needs-human"}
        gh.upsert_label = lambda name, color, description, exists: (patched if exists else created).append(name)
        out = m.sync_labels()
        self.assertEqual(patched, ["needs-human"])
        self.assertEqual(out["labels"], len(created) + 1)
        self.assertIn("run:need", created)
        self.assertEqual(len(pilot.required_labels(m.wfs)), len(pilot.LABELS) + 12)

    def test_sync_leaves_the_state_file_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            before = json.dumps({"pilotVersion": "7.0.0", "lastLabelsSyncAt": "old"})
            with open(path, "w") as f:
                f.write(before)
            m, gh = machine([])
            m.state_path = path
            gh.label_names = lambda: set()
            gh.upsert_label = lambda *a: None
            m.sync_labels()
            with open(path) as f:
                self.assertEqual(f.read(), before)

    def test_every_status_has_a_label_and_no_old_one_remains(self):
        for status in pilot.STATUSES:
            self.assertIn(f"status:{status}", pilot.LABELS)
        self.assertFalse([l for l in pilot.LABELS if l in ("type:bug", "type:e2e", "type:poc", "status:in-dev", "status:qa")])


class DoctorTests(unittest.TestCase):
    def report(self, **attrs):
        m, gh = machine([])
        for key, value in attrs.items():
            setattr(gh, key, value)
        return m.doctor(modules={})

    def test_all_good(self):
        got = self.report()
        self.assertTrue(got["ok"], got)

    def test_an_unconfigured_test_command_is_noted_with_its_fix_and_a_configured_one_is_not(self):
        here = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                got = self.report()
                note = next(n for n in got["notes"] if n["name"] == "test-command")
                self.assertTrue(got["ok"])
                self.assertIn("config set commands.test", note["detail"])
                pilot.config_set("commands.test", "pytest -q")
                self.assertNotIn("test-command", [n["name"] for n in self.report()["notes"]])
            finally:
                os.chdir(here)

    def test_a_merged_ticket_closed_by_github_is_noted_without_failing(self):
        m, gh = machine([ticket(1, status="merged", state="closed"), ticket(2, status="merged")])
        got = m.doctor(modules={})
        note = next(c for c in got["checks"] if c["name"] == "merged-closed")
        self.assertTrue(got["ok"])
        self.assertEqual(note["issues"], [1])
        self.assertIn("gh issue reopen", note["detail"])

    def test_missing_labels_and_read_only_access_are_reported(self):
        got = self.report(labels=pilot.required_labels() - {"status:ready", "needs-human"})
        self.assertEqual([c["name"] for c in got["failed"]], ["pilot-labels"])
        self.assertIn("2 missing", got["failed"][0]["detail"])
        self.assertEqual(got["failed"][0]["missing"], ["needs-human", "status:ready"])
        many = sorted(pilot.required_labels())[:12]
        got = self.report(labels=pilot.required_labels() - set(many))
        self.assertEqual(got["failed"][0]["missing"], many)  # the detail stays short, the list is whole
        self.assertIn("…", got["failed"][0]["detail"])
        self.assertEqual([c["name"] for c in self.report(perms={"push": False})["failed"]], ["repo-write-permission"])


class DoctorStateKeysTests(unittest.TestCase):
    def test_unticketed_merges_lists_code_merged_outside_the_workflow(self):
        m, gh = machine([])

        def pr(n, body, day, base="main"):
            return {"number": n, "body": body, "merged_at": f"2026-01-{day:02d}T00:00:00Z", "base": {"ref": base}}
        gh.closed = [pr(1, "Ticket: #5", 1), pr(2, "hotfix", 2), pr(3, "docs", 3), pr(4, "wiki", 4), pr(5, "elsewhere", 5, base="dev"),
                     pr(6, "unreadable", 6), {"number": 7, "body": "", "merged_at": None, "base": {"ref": "main"}}, pr(8, "Closes #3", 8)]
        gh.files = {2: ["api/x.py"], 3: ["README.md", "docs/a.txt"], 4: ["wiki/f.md", "architecture/adr/1.md"], 5: ["api/y.py"]}
        self.assertEqual(m.unticketed_merges("main"), [2, 6])  # 1 and 8 name a ticket, 3 and 4 are documentation, 5 is another branch, 7 is not merged
        self.assertEqual(m.unticketed_merges("main", limit=2), [6])  # the window is the 2 newest merged (8, ticketed, and 6): a ticketed PR counts toward it
        self.assertEqual(m.unticketed_merges(None), [2, 5, 6])
        got = m.doctor(modules={})
        note = next(c for c in got["checks"] if c["name"] == "unticketed-merges")
        self.assertTrue(note["ok"])
        self.assertIn("not covered by the criteria", note["detail"])
        self.assertEqual(note["prs"], [2, 5, 6])

    def test_an_obsolete_state_key_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs(".pilot")
                with open(".pilot/state.json", "w") as f:
                    json.dump({"pilotVersion": "6.0.0", "language": "en", "workflow": {"profile": "lean"}}, f)
                m, _gh = machine([])
                got = m.doctor(modules={})
            finally:
                os.chdir(old)
        self.assertEqual([c["name"] for c in got["failed"]], ["state-keys"])
        self.assertIn("workflow", got["failed"][0]["detail"])

    def test_the_keys_init_update_and_the_dashboard_write_are_known_and_the_old_ones_are_not(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs(".pilot")
                with open(".pilot/state.json", "w") as f:
                    json.dump({"pilotVersion": "6.0.0", "repo": "o/r", "executant": "ai",
                               "apps": [], "archInitialized": True}, f)
                m, _gh = machine([])
                got = m.doctor(modules={})
            finally:
                os.chdir(old)
        detail = got["failed"][0]["detail"]
        self.assertIn("apps, archInitialized", detail)
        self.assertNotIn("repo", detail.split(": ", 1)[1])


    def test_the_six_volatile_stamps_are_reported_as_obsolete_keys(self):
        stamps = ["lastLabelsSyncAt", "lastProcessDocSyncAt", "lastIntroSyncAt", "lastSkillsSyncAt", "dashboardSyncedAt", "dashboardHash"]
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs(".pilot")
                with open(".pilot/state.json", "w") as f:
                    json.dump({"pilotVersion": "7.0.0", "repo": "o/r", "dashboardUrl": "u", **{k: "x" for k in stamps}}, f)
                m, _gh = machine([])
                got = m.doctor(modules={})
            finally:
                os.chdir(old)
        detail = got["failed"][0]["detail"].split(": ", 1)[1]
        self.assertEqual(sorted(detail.split(", ")), sorted(stamps))


class NoStampDocsTests(unittest.TestCase):
    def test_init_and_update_docs_write_no_stamp_into_state_json(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        stamps = ["lastLabelsSyncAt", "lastProcessDocSyncAt", "lastIntroSyncAt", "lastSkillsSyncAt", "dashboardSyncedAt", "dashboardHash"]
        files = list((root / ".claude/skills").glob("*/SKILL.md")) + list((root / "assets/docs").glob("pilot-*.md")) + list((root / "assets/templates").glob("*"))
        for p in files:
            text = p.read_text(encoding="utf-8")
            for key in stamps:
                self.assertNotIn(key, text, f"{p.name} names the obsolete state.json stamp {key}")


class DashboardPayloadTests(unittest.TestCase):
    def test_events_carry_the_ticket_state_and_the_parent(self):
        m, gh = machine([ticket(1), ticket(2, level="task")], subs={1: [2]})
        events = m.events([2], "created", "plan")["events"]
        self.assertEqual((events[0]["n"], events[0]["action"], events[0]["phase"]), (2, "created", "plan"))
        run = m.run_start("plan", 1)["event"]
        self.assertEqual((run["kind"], run["workflow"], run["step"]), ("run", "plan", "eligibility"))
        self.assertNotIn("result", run)
        self.assertEqual(m.run_end(1, "accepted")["event"]["result"], "accepted")

    def test_the_dashboard_routes_a_status_by_the_contracts(self):
        """The template's CONTRACTS table is what `pilot.py contract` prints for the workflows that take a ticket status."""
        page = (pathlib.Path(__file__).resolve().parent.parent / "assets" / "templates" / "pilot-dashboard.html.tmpl").read_text(encoding="utf-8")
        table = json.loads(re.search(r"var CONTRACTS=(\{.*\});", page).group(1))
        m, _gh = machine([])
        self.assertEqual(set(table), {"need", "plan", "build", "accept"})
        for wf, row in table.items():
            got = pilot.workflow_contract(m.wfs, wf)
            self.assertEqual((set(row["c"]), row["k"], set(row["p"])), (set(got["consumes"]), got["claims"], set(got["produces"])), wf)


class RunEventFieldsTests(unittest.TestCase):
    def test_a_parked_branch_and_an_escalation_ride_on_the_event(self):
        m, _gh = machine([ticket(1)])
        event = m._run_event(1, {"workflow": "build", "step": "check", "state": "waiting-human", "loops": {}, "branch": "pilot-run/1",
                                 "data": {"escalated": {"from": "check", "failures": 3}}}, "advance:fail")
        self.assertEqual((event["branch"], event["escalated"]["failures"]), ("pilot-run/1", 3))
        plain = m._run_event(1, {"workflow": "build", "step": "check", "state": "running", "loops": {}, "data": {}}, "advance:ok")
        self.assertNotIn("branch", plain)
        self.assertNotIn("escalated", plain)


class DashboardRolesTests(unittest.TestCase):
    def test_the_help_roles_are_the_workflow_data(self):
        """The template's ROLES_IN table (who leads, validates or reviews in which workflow) is derived from the workflow files."""
        page = (pathlib.Path(__file__).resolve().parent.parent / "assets" / "templates" / "pilot-dashboard.html.tmpl").read_text(encoding="utf-8")
        table = json.loads(re.search(r"var ROLES_IN=(\{.*?\});\n", page).group(1))
        want = {}
        for wf_id, wf in pilot.load_workflows().items():
            for step in wf["steps"]:
                for agent in step.get("agents") or []:
                    role = "reviewer" if step["id"] in ("review", "extra-review") else "validator" if step["kind"] == "validator" else "lead"
                    roles = want.setdefault(agent["persona"], {}).setdefault(wf_id, [])
                    if role not in roles:
                        roles.append(role)
        self.assertEqual(table, want)

    def test_the_diagram_links_are_the_workflow_ids_plus_the_overview(self):
        """The template's WF_DOCS table (workflow id -> the URL of its diagram, plus `overview` and one page per pattern) has exactly the workflow data's ids and patterns."""
        page = (pathlib.Path(__file__).resolve().parent.parent / "assets" / "templates" / "pilot-dashboard.html.tmpl").read_text(encoding="utf-8")
        body = re.search(r"var WF_DOCS=\{(.*?)\n\};", page, re.S).group(1)
        pairs = re.findall(r"""^\s*'?([a-z-]+)'?:\s*'([^']*)'""", body, re.M)
        self.assertEqual(len(pairs), len(dict(pairs)), "a key twice")
        raw, patterns = pilot.load_raw()
        self.assertEqual(set(dict(pairs)), set(pilot.load_workflows()) | {"overview"} | set(patterns))
        for key, url in pairs:
            self.assertRegex(url, r"^https://claude\.ai/artifact/[A-Za-z0-9]+$", key)


class JudgeTests(unittest.TestCase):
    def passes(self, answers):
        return [[{"q": i, "answer": a, "quote": "x"} for i, a in enumerate(row)] for row in answers]

    def test_two_agreeing_passes_with_quotes_pass(self):
        wfs = pilot.load_workflows()
        out = pilot.judge_check(wfs, "build.judge", self.passes([["no", "no"], ["no", "no"]]))
        self.assertTrue(out["passed"], out)

    def test_a_failing_answer_is_listed_by_its_polarity(self):
        wfs = pilot.load_workflows()
        out = pilot.judge_check(wfs, "build.judge", self.passes([["yes", "yes"], ["yes", "yes"]]))
        self.assertTrue(out["ok"])
        self.assertEqual([f["q"] for f in out["failing"]], [0, 1])
        self.assertFalse(out["passed"])

    def test_disagreement_a_missing_quote_and_a_bad_answer_are_problems(self):
        wfs = pilot.load_workflows()
        rows = self.passes([["no", "no"], ["yes", "no"]])
        rows[1][1]["quote"] = ""
        rows[0][1]["answer"] = "maybe"
        codes = {p["code"] for p in pilot.judge_check(wfs, "build.judge", rows)["problems"]}
        self.assertEqual(codes, {"passes-disagree", "no-quote", "answer-not-yes-or-no"})

    def test_the_build_judge_asks_two_closed_questions_all_failing_on_yes(self):
        step = next(s for s in pilot.load_workflows()["build"]["steps"] if s.get("judge") == "build.judge")
        self.assertEqual([q["fail_on"] for q in step["questions"]], ["yes"] * 2)
        self.assertIn("two", step["actor"])
        self.assertEqual(len(step["questions"]), 2)
        text = " ".join(q["q"] for q in step["questions"]).lower()
        self.assertNotIn("have no test", text)  # criterion-without-test is a code check (build.check)
        self.assertIn("hypothes", text)  # the value-or-limit question reads the declared hypotheses
        self.assertIn("entry point", text)
        self.assertNotIn("no more, no less", text)
        self.assertNotIn("criterion id", text)  # a test name is a string match for a code check

    def test_the_express_judge_reads_the_adr_and_asks_the_guideline_question(self):
        wfs = pilot.load_workflows()
        step = next(s for s in wfs["express"]["steps"] if s.get("judge") == "express.judge")
        self.assertEqual(len(step["questions"]), 2)
        self.assertIn("ADR", [i[0] for i in step["in"]])
        self.assertIn("two", step["actor"])
        row = [{"q": i, "answer": "no", "quote": "x"} for i in range(2)]
        self.assertTrue(pilot.judge_check(wfs, "express.judge", [row, row])["passed"])

    JUDGE_INPUTS = {("accept", "judge"): ("CRITERIA", "TEST"), ("accept", "judge-2"): ("CRITERIA", "TEST", "REPORT", "PROOF"), ("build", "judge"): ("CRITERIA", "CODE", "TEXT"),
                    ("express", "judge"): ("TEXT", "CRITERIA", "ADR"), ("functional-frame", "judge"): ("TEXT", "WIKI GLOBAL", "WIKI GLOBAL"),
                    ("technical-frame", "judge"): ("TEXT", "GLOBAL ARCHITECTURE", "GLOBAL ARCHITECTURE"), ("need", "judge"): ("TEXT", "WIKI"),
                    ("plan", "judge"): ("WIKI", "TICKET", "ADR", "GLOBAL ARCHITECTURE"), ("proto", "judge"): ("TEXT", "PROTO", "TEXT"),
                    ("report", "judge"): ("REPORT", "REPORT", "WIKI", "REPORT"), ("user-flow", "judge"): ("TEXT", "WIKI", "WIKI")}

    def test_every_judge_step_is_given_the_documents_its_questions_quote(self):
        steps = {(wid, s["id"]): s for wid, wf in pilot.load_workflows().items() for s in wf["steps"] if s.get("judge")}
        self.assertEqual(set(steps), set(self.JUDGE_INPUTS))
        for key, step in steps.items():
            self.assertEqual([t for t, _ in step["in"]], list(self.JUDGE_INPUTS[key]), key)
            self.assertTrue(all(q["fail_on"] == "yes" for q in step["questions"]), key)
        text = lambda *key: " ".join(d for _, d in steps[key]["in"]).lower()
        self.assertIn("test plan", text("accept", "judge-2"))
        self.assertIn("guideline", text("plan", "judge"))
        self.assertIn("cites", text("report", "judge"))
        self.assertIn("duplicate", text("report", "judge"))
        self.assertIn("journal", text("report", "judge"))
        self.assertIn("criteria", text("user-flow", "judge"))
        self.assertIn("statements", text("technical-frame", "judge"))
        self.assertNotIn("Diff tests", [d for _, d in steps["build", "judge"]["in"]])

    def test_the_judge_questions_left_to_judgment_are_those_no_code_check_decides(self):
        wfs = pilot.load_workflows()
        self.assertNotIn("persona.judge", [s.get("judge") for s in wfs["persona"]["steps"]])
        self.assertEqual([s["id"] for s in wfs["design-system"]["steps"] if s["kind"] == "judge"], [])
        self.assertEqual([s["id"] for s in wfs["technical-frame"]["steps"] if s["kind"] == "judge"], ["judge"])
        self.assertEqual([len(s["questions"]) for wid in ("accept", "build", "express", "functional-frame", "need", "plan", "proto", "report", "technical-frame", "user-flow")
                          for s in wfs[wid]["steps"] if s["kind"] == "judge"], [1, 1, 2, 2, 2, 3, 4, 1, 3, 3, 2])

    def test_a_question_that_applies_only_sometimes_may_stay_unanswered(self):
        wfs = pilot.load_workflows()
        n = len(next(s for s in wfs["plan"]["steps"] if s.get("judge") == "plan.judge")["questions"])
        row = [{"q": i, "answer": "no", "quote": "x"} for i in range(3)]  # the last one is conditional
        self.assertTrue(pilot.judge_check(wfs, "plan.judge", [row, row])["ok"])
        self.assertEqual(n, 4)
        with self.assertRaises(pilot.Refused):
            pilot.judge_check(wfs, "plan.judge", [row])
        with self.assertRaises(pilot.Refused):
            pilot.judge_check(wfs, "nope", [row, row])


NEED = """---
type: Behavior
title: Filter
description: d
pilot:
  status: proposed
  scope: [search]
  tickets: []
---

## Need
- S1 | text: The user filters results by access.

## Criteria
- C1 | when: I tick the filter | then: I see only step-free places | by: e2e | source: S1
"""


class ChecksTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = self.dir.name
        os.makedirs(os.path.join(self.root, "wiki"))
        with open(os.path.join(self.root, "wiki", "vocabulary.md"), "w") as handle:
            handle.write("## Terms\n- search | meaning: finding places\n- export | meaning: leaving\n")

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text if isinstance(text, str) else json.dumps(text))
        return rel

    def run_check(self, cid, **args):
        ctx = pilot_checks.Ctx({k: v for k, v in args.items()}, self.root)
        ctx.previous = lambda key, ref="origin/main": None
        return [p["code"] for p in pilot_checks.CHECKS[cid](ctx) if p["code"] not in ("diff-from-supplied-paths", "scope-not-stored")]  # the info notes: no git base, no ticket

    def test_the_claim_checks_accept_the_status_the_claim_just_set(self):
        """The skill claims before the run's first step: `plan.eligibility` and `build.claim` meet the ticket already `planning` / `building`."""
        def codes(cid, status, **args):
            ctx = pilot_checks.Ctx({"ticket": "1", **args}, self.root)
            ctx.previous = lambda key, ref="origin/main": None
            ctx.ticket = lambda n: {"labels": [{"name": status}, {"name": "level:story"}]}
            ctx.open_tickets = lambda *a, **k: []
            return [p["code"] for p in pilot_checks.CHECKS[cid](ctx)]
        for status in ("status:to-plan", "status:planning"):
            self.assertNotIn("not-to-plan", codes("plan.eligibility", status, entries=""))
        self.assertIn("not-to-plan", codes("plan.eligibility", "status:ready", entries=""))
        for status in ("status:ready", "status:building"):
            self.assertNotIn("not-ready", codes("build.claim", status, entries="", adrs=""))
        self.assertIn("not-ready", codes("build.claim", "status:merged", entries="", adrs=""))

    def test_a_well_formed_need_entry_passes_and_its_faults_are_named(self):
        self.write("wiki/search/f.md", NEED)
        self.assertEqual(self.run_check("need.check", entry="wiki/search/f.md"), [])
        bad = NEED.replace("by: e2e | source: S1", "by: maybe | source: S9").replace("scope: [search]", "scope: [nowhere]") + "- C2 | when: quickly\n"
        self.write("wiki/search/g.md", bad)
        codes = self.run_check("need.check", entry="wiki/search/g.md")
        self.assertTrue({"not-in-enum", "unknown-ref", "unknown-scope", "missing-field"} <= set(codes), codes)

    def test_a_need_sentence_no_criterion_cites_is_a_failure(self):
        two = NEED.replace("## Criteria", "- S2 | text: the places come with their distance\n\n## Criteria", 1) if "- S2" not in NEED else NEED
        self.write("wiki/search/f.md", two)
        self.assertEqual(self.run_check("need.check", entry="wiki/search/f.md"), ["need-sentence-without-criterion"])
        self.write("wiki/search/g.md", two.replace("source: S1", "source: S1, S2"))
        self.assertEqual(self.run_check("need.check", entry="wiki/search/g.md"), [])

    def test_a_project_with_no_scope_vocabulary_gets_one_clear_problem_not_an_unknown_scope_per_term(self):
        os.remove(os.path.join(self.root, "wiki", "vocabulary.md"))
        self.write("wiki/search/f.md", NEED)
        self.write("architecture/adr/0001-x.md", "---\npilot:\n  status: provisional\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: x | covers: f#C1 | reason: y\n")
        self.write("p.json", {"tickets": [{"id": "T1", "title": "a", "level": "story", "type": "feature", "criteria": ["f#C1"], "scope": ["search"]}]})
        self.assertEqual(self.run_check("need.check", entry="wiki/search/f.md"), ["no-scope-vocabulary"])
        self.assertEqual(self.run_check("plan.check", plan="p.json", entries="wiki/search/f.md", adrs="architecture/adr/0001-x.md", orientation="none"), ["no-scope-vocabulary"])
        self.assertEqual(self.run_check("express.check", adr="architecture/adr/0001-x.md", plan="p.json"), ["no-scope-vocabulary"])
        message = pilot_checks.Ctx({}, self.root).no_vocabulary()[0]["message"]
        for named in ("wiki/vocabulary.md", "architecture/scopes.md", "/pilot-functional-frame", "/pilot-technical-frame"):
            self.assertIn(named, message)

    def test_ambiguous_words_are_found_in_a_text_field(self):
        self.write("wiki/search/f.md", NEED.replace("see only step-free places", "quickly see step-free places"))
        self.assertIn("ambiguous-word", self.run_check("need.check", entry="wiki/search/f.md"))

    def test_the_journal_is_append_only_and_a_change_needs_a_line(self):
        old = pilot_checks.parse_document(NEED + "\n## Journal\n- J1 | date: 2026-01-01 | origin: a | decision: b | discarded: c | reason: d\n")
        same = NEED + "\n## Journal\n- J1 | date: 2026-01-01 | origin: a | decision: b | discarded: c | reason: d\n"
        self.assertEqual(pilot_checks.journal_problems(pilot_checks.parse_document(same), old), [])
        rewritten = same.replace("decision: b", "decision: z")
        self.assertEqual(pilot_checks.journal_problems(pilot_checks.parse_document(rewritten), old)[0]["code"], "journal-rewritten")
        changed = same.replace("then: I see only", "then: I see just")
        self.assertEqual(pilot_checks.journal_problems(pilot_checks.parse_document(changed), old)[0]["code"], "journal-line-missing")

    def test_a_proto_parcours_without_a_criterion_is_not_covered(self):
        self.write("wiki/search/f.md", NEED + "")
        self.assertEqual(self.run_check("need.check", entry="wiki/search/f.md", parcours="p1"), ["parcours-not-covered"])
        self.write("wiki/search/h.md", NEED.replace("source: S1", "source: S1 | flow: p1"))
        self.assertEqual(self.run_check("need.check", entry="wiki/search/h.md", parcours="p1"), [])

    def test_a_plan_places_every_criterion_once_without_a_cycle(self):
        self.write("wiki/search/f.md", NEED)
        entries = "wiki/search/f.md"
        plan = {"tickets": [{"id": "T1", "title": "a", "level": "story", "criteria": ["f#C1"], "scope": ["search"]}]}
        adr = "---\npilot:\n  status: proposed\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: use a filter | covers: f#C1 | reason: simplest\n"
        self.write("architecture/adr/0001-x.md", adr)
        self.write("p.json", plan)
        ok = dict(plan="p.json", entries=entries, adrs="architecture/adr/0001-x.md", orientation="none")
        self.assertEqual(self.run_check("plan.check", **ok), [])
        self.write("p.json", {"tickets": [{**plan["tickets"][0], "scope": []}]})  # no Scope: stored, guideline checks off
        self.assertEqual(self.run_check("plan.check", **ok), ["plan-scope-empty"])
        self.write("p.json", plan)
        plan["tickets"].append({"id": "T2", "title": "b", "level": "task", "criteria": ["f#C1"], "scope": ["search"], "depends": ["T3"]})
        plan["tickets"].append({"id": "T3", "title": "c", "level": "task", "criteria": [], "scope": ["search"], "depends": ["T2"]})
        self.write("p.json", plan)
        codes = set(self.run_check("plan.check", **ok))
        self.assertTrue({"criterion-in-several-tickets", "dependency-cycle", "task-without-verifiable-criterion"} <= codes, codes)
        self.assertEqual(self.run_check("plan.check", **{**ok, "orientation": ""})[-1], "orientation-missing")

    def test_a_guideline_statement_is_applied_or_waived_by_a_decision_of_the_ticket(self):
        self.write("wiki/search/f.md", NEED)
        self.write("architecture/guidelines/g.md", "---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.write("p.json", {"tickets": [{"id": "T1", "title": "a", "level": "story", "criteria": ["f#C1"], "scope": ["search"], "decisions": ["0001-x#D1"]}]})
        ok = dict(plan="p.json", entries="wiki/search/f.md", adrs="architecture/adr/0001-x.md", orientation="none")

        def codes(extra):
            self.write("architecture/adr/0001-x.md", "---\npilot:\n  status: proposed\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: x | covers: f#C1 | reason: y" + extra + "\n")
            return [(p["code"], p.get("id") or p.get("ref")) for p in pilot_checks.CHECKS["plan.check"](pilot_checks.Ctx(dict(ok), self.root))]
        self.assertEqual(codes(""), [("guideline-without-decision", "g#E1")])  # an ADR without the field fails clearly
        self.assertEqual(codes(" | applies: g#E1"), [])
        self.assertEqual(codes(" | waives: g#E1 | waiver: not a screen"), [])
        self.assertEqual(codes(" | waives: g#E1"), [("waiver-without-reason", "0001-x#D1")])
        self.assertIn(("unknown-guideline-ref", "g#E9"), codes(" | applies: g#E1, g#E9"))
        self.write("architecture/apps/web/guidelines/h.md", "---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.assertEqual(codes(" | applies: g#E1"), [("guideline-without-decision", "h#E1")])  # an app guideline is required too
        self.assertEqual(codes(" | applies: g#E1, h#E1"), [])  # and can be cited
        self.write("architecture/apps/web/guidelines/g.md", "---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.assertIn(("guideline-id-ambiguous", "g"), codes(" | applies: g#E1, h#E1"))
        self.write("architecture/apps/web/guidelines/g.md", "---\npilot:\n  scope: [search]\n  status: superseded\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.write("architecture/apps/web/guidelines/h.md", "---\npilot:\n  scope: [search]\n  status: proposed\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.assertEqual(codes(" | applies: g#E1"), [])  # a superseded and a proposed guideline bind nothing, and the ambiguity is gone with the superseded copy
        os.remove(os.path.join(self.root, "architecture/apps/web/guidelines/g.md"))  # one `g` again
        self.write("architecture/apps/web/guidelines/h.md", "---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.write("architecture/adr/0001-x.md", "---\npilot:\n  status: accepted\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: x | covers: f#C1 | reason: y\n")  # an ADR already accepted: not held to the rule
        ctx = pilot_checks.Ctx(dict(ok), self.root)
        found = [(p["code"], bool(p.get("info"))) for p in pilot_checks.CHECKS["plan.check"](ctx)]
        self.assertEqual(found, [("guideline-unchecked", True), ("guideline-unchecked", True)])  # reported, never failing

    def test_a_plan_ticket_has_a_type_and_auto_merge_needs_automated_criteria(self):
        self.write("wiki/search/f.md", NEED)  # its only criterion is verified by e2e
        adr = "---\npilot:\n  status: proposed\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: x | covers: f#C1 | reason: y\n"
        self.write("architecture/adr/0001-x.md", adr)
        ticket = {"id": "T1", "title": "a", "level": "story", "criteria": ["f#C1"], "scope": ["search"]}
        ok = dict(plan="p.json", entries="wiki/search/f.md", adrs="architecture/adr/0001-x.md", orientation="none")
        for extra, expected in (({"type": "tech"}, []), ({"type": "feature", "auto_merge": True}, []), ({"type": "bug"}, ["not-in-enum"]),
                                ({"auto_merge": "yes"}, ["wrong-type"])):
            self.write("p.json", {"tickets": [{**ticket, **extra}]})
            self.assertEqual(self.run_check("plan.check", **ok), expected)
        self.write("wiki/search/f.md", NEED.replace("by: e2e", "by: human"))
        self.write("p.json", {"tickets": [{**ticket, "auto_merge": True}]})
        self.assertEqual(self.run_check("plan.check", **ok), ["auto-merge-needs-automated-criteria"])
        self.write("wiki/search/f.md", NEED)
        self.write("p.json", {"tickets": [{**ticket, "criteria": [], "auto_merge": True}]})
        self.assertIn("auto-merge-needs-automated-criteria", self.run_check("plan.check", **ok))  # no criterion, nothing automated to rely on

    def test_the_final_gate_applies_from_the_config_the_type_and_the_auto_merge_label(self):
        def required(mode, labels):
            with open(os.path.join(self.root, ".pilot", "state.json"), "w") as handle:
                json.dump({"gate": {"build": mode}} if mode else {}, handle)
            ctx = pilot_checks.Ctx({"ticket": "1"}, self.root)
            ctx.ticket = lambda n: {"labels": [{"name": l} for l in ["level:task", *labels]]}
            return [p["reason"] for p in pilot_checks.CHECKS["build.gate-required"](ctx)]
        os.makedirs(os.path.join(self.root, ".pilot"))
        feature, tech = ["type:feature"], ["type:tech"]
        self.assertEqual(required(None, feature), [])  # default: always
        self.assertEqual(required("always", tech), [])
        self.assertEqual(required("always", feature + ["auto-merge"]), ["the ticket is auto-merge"])
        self.assertEqual(required("features", feature), [])
        self.assertEqual(len(required("features", tech)), 1)
        self.assertEqual(required("features", feature + ["auto-merge"]), ["the ticket is auto-merge"])
        self.assertEqual(required("never", feature), ["gate.build is never"])
        self.assertEqual(required("nonsense", tech), [])  # an unknown value never waives the gate
        self.assertIs(pilot_checks.CONDITIONS["build.gate-required"], pilot_checks.CHECKS["build.gate-required"])

    def test_a_task_over_the_threshold_and_a_needless_split(self):
        self.write("wiki/search/f.md", NEED)
        plan = {"tickets": [{"id": "T1", "title": "a", "level": "task", "criteria": ["f#C1"], "scope": ["search"]}]}
        adr = "---\npilot:\n  status: proposed\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: x | covers: f#C1 | reason: y\n"
        self.write("architecture/adr/0001-x.md", adr)
        self.write("p.json", plan)
        self.write("s.json", {"T1": 50})
        base = dict(plan="p.json", entries="wiki/search/f.md", adrs="architecture/adr/0001-x.md", orientation="none", sizes="s.json")
        self.assertIn("split-not-needed", self.run_check("plan.check", threshold="100", **base))
        self.assertIn("task-too-large", self.run_check("plan.check", threshold="10", **base))

    def test_build_checks_read_the_projects_results(self):
        good = {"tests_ok": True, "rules_ok": True, "hypotheses_declared": True, "diff_paths": ["web/a.js"], "scope_globs": ["web/*"],
                "criteria": ["f#C1"], "test_refs": {"f#C1": ["t.js"]}}
        self.write("t.js", "test('keeps the filter', () => {})")
        self.write("r.json", good)
        self.assertEqual(self.run_check("build.check", results="r.json"), [])  # no git here: the supplied diff_paths stand in
        self.write("r.json", {**good, "tests_ok": False, "diff_paths": ["api/x.py"], "test_refs": {}})
        self.assertEqual(sorted(self.run_check("build.check", results="r.json")), ["criterion-without-test", "outside-scope", "tests-failing"])
        self.write("e.json", {"e2e_ok": True, "criteria_e2e": ["f#C1"], "e2e_refs": {}})
        self.assertEqual(self.run_check("build.check-2", results="e.json"), ["criterion-without-e2e"])
        for ref, want in (("e2e/f.spec.js::f#C1 keeps the filter", []), ("e2e/f.spec.js::keeps the filter", ["e2e-test-without-criterion-id"]),
                          ("e2e/f.spec.js", ["e2e-test-without-criterion-id"]), ("e2e/f#C1.spec.js", ["e2e-test-without-criterion-id"]),  # the id in the path alone does not count
                          ("e2e/f.spec.js::f#C10 keeps the filter", ["e2e-test-without-criterion-id"]),
                          ("e2e/f.spec.js::af#C1 keeps the filter", ["e2e-test-without-criterion-id"]),
                          ("e2e/f.spec.js::prefix-f#C1 keeps the filter", ["e2e-test-without-criterion-id"])):
            self.write("e.json", {"e2e_ok": True, "criteria_e2e": ["f#C1"], "e2e_refs": {"f#C1": [ref]}})
            self.assertEqual(self.run_check("build.check-2", results="e.json"), want, ref)

    def commands(self, **cmds):
        self.write(".pilot/state.json", {"commands": cmds})

    def build_codes(self, results=None, **args):
        good = {"tests_ok": True, "rules_ok": True, "hypotheses_declared": True}
        self.write("r.json", {**good, **(results or {})})
        ctx = pilot_checks.Ctx({"results": "r.json", "base": "no-such-ref", **args}, self.root)
        return [p for p in pilot_checks.CHECKS["build.check"](ctx) if p["code"] not in ("diff-from-supplied-paths", "scope-not-stored")]

    def test_build_check_runs_the_projects_test_and_rules_commands_itself(self):
        self.commands(test="echo boom >&2; exit 3", rules="exit 0")
        found = self.build_codes()  # the supplied booleans are true: the command's exit code decides
        self.assertEqual([p["code"] for p in found], ["tests-failing"])
        self.assertIn("exit 3: boom", found[0]["detail"])
        self.commands(test="exit 0", rules="exit 1")
        self.assertEqual([p["code"] for p in self.build_codes({"tests_ok": False})], ["rules-failing"])  # a passing command overrides a supplied false
        self.commands(test="exit 0", rules="exit 0")
        self.assertEqual(self.build_codes({"tests_ok": False, "rules_ok": False}), [])

    def test_a_command_that_is_not_configured_keeps_the_supplied_value_and_nothing_runs(self):
        marker = os.path.join(self.root, "ran")
        self.commands(test="", rules="   ", mutation=f"touch {marker}; exit 1")
        self.assertEqual([p["code"] for p in self.build_codes({"tests_ok": False, "rules_ok": False})], ["mutants-survived", "tests-failing", "rules-failing"])
        self.assertEqual([p["code"] for p in self.build_codes()], ["mutants-survived"])  # the mutation command is the only one configured
        self.assertTrue(os.path.exists(marker))
        os.remove(marker)
        self.commands(mutation="")
        self.assertEqual(self.build_codes(), [])
        self.assertFalse(os.path.exists(marker))

    def test_a_command_that_hangs_fails_the_check_after_the_timeout(self):
        self.commands(test="sleep 5")
        with unittest.mock.patch.object(pilot_checks, "COMMAND_TIMEOUT", 0.3):
            found = self.build_codes()
        self.assertEqual([(p["code"], p["detail"].startswith("exit timeout")) for p in found], [("tests-failing", True)])

    def test_surviving_mutants_fail_build_check_with_the_output_tail(self):
        self.commands(mutation="echo '3 mutants survived'; exit 1")
        found = self.build_codes()
        self.assertEqual([p["code"] for p in found], ["mutants-survived"])
        self.assertIn("3 mutants survived", found[0]["detail"])
        self.commands(mutation="exit 0")
        self.assertEqual(self.build_codes(), [])

    def test_uncovered_changed_lines_fail_build_check_with_the_output_tail(self):
        self.commands(coverage="echo 'a.js: 3-9 uncovered'; exit 1")
        found = self.build_codes()
        self.assertEqual([p["code"] for p in found], ["changed-lines-uncovered"])
        self.assertIn("a.js: 3-9 uncovered", found[0]["detail"])
        self.commands(coverage="exit 0")
        self.assertEqual(self.build_codes(), [])
        self.commands(coverage="")  # not configured: nothing runs
        self.assertEqual(self.build_codes(), [])

    def test_build_check_2_runs_the_e2e_command_when_configured(self):
        self.write("e.json", {"e2e_ok": True, "criteria_e2e": [], "e2e_refs": {}})
        self.commands(e2e="exit 1")
        self.assertEqual(self.run_check("build.check-2", results="e.json"), ["e2e-failing"])
        self.write("e.json", {"e2e_ok": False, "criteria_e2e": [], "e2e_refs": {}})
        self.commands(e2e="exit 0")
        self.assertEqual(self.run_check("build.check-2", results="e.json"), [])
        self.commands()
        self.assertEqual(self.run_check("build.check-2", results="e.json"), ["e2e-failing"])

    def guideline(self, name, scope, statements, app=None):
        rows = "".join(f"- E{i} | says: {says} | source: S1 | by: {by}\n" for i, (says, by) in enumerate(statements, 1))
        base = f"architecture/apps/{app}/guidelines" if app else "architecture/guidelines"
        self.write(f"{base}/{name}.md", f"---\npilot:\n  scope: [{scope}]\n---\n\n## Source\n- S1 | text: team\n\n## Statements\n{rows}")

    def test_build_guidelines_lists_the_statements_by_how_they_are_verified(self):
        self.guideline("naming", "search", [("names are plain", "judgment"), ("no console log", "rule")])
        self.guideline("layers", "search", [("domain imports nothing", "rule")], app="web")
        self.guideline("other", "export", [("never listed", "judgment")])
        self.commands(rules="exit 0")
        ctx = pilot_checks.Ctx({"scope": "search"}, self.root)
        found = {p["code"]: p for p in pilot_checks.CHECKS["build.guidelines"](ctx)}
        self.assertEqual(sorted(found), ["guidelines-by-rule", "guidelines-to-judge", "scope-not-stored"])  # `scope` supplied, none stored
        self.assertEqual(found["guidelines-by-rule"]["statements"], ["layers#E1", "naming#E2"])
        self.assertEqual(found["guidelines-to-judge"]["statements"], [{"id": "naming#E1", "says": "names are plain"}])
        self.assertTrue(all(p["info"] for p in found.values()))

    def test_a_statement_verified_by_rules_needs_the_rules_command(self):
        self.guideline("naming", "search", [("no console log", "rule"), ("names are plain", "judgment")])
        ctx = pilot_checks.Ctx({"scope": "search"}, self.root)
        found = pilot_checks.CHECKS["build.guidelines"](ctx)
        self.assertIn(("guideline-rule-unconfigured", None), [(p["code"], p.get("info")) for p in found])
        self.assertEqual([p["code"] for p in self.build_codes(scope="search")], ["guideline-rule-unconfigured"])
        self.assertEqual(self.build_codes(), [])  # without a scope, build.check asks nothing about guidelines
        self.commands(rules="exit 0")
        self.assertEqual(self.build_codes(scope="search"), [])

    def test_the_express_lock_needs_a_ready_express_story_that_stores_its_scope(self):
        def codes(labels, body):
            ctx = pilot_checks.Ctx({"ticket": "7"}, self.root)
            ctx.ticket = lambda n: {"labels": [{"name": l} for l in labels], "body": body}
            return [p["code"] for p in pilot_checks.CHECKS["express.lock"](ctx)]
        good = ["level:story", "status:ready", "express"]
        self.assertEqual(codes(good, "Scope: search"), [])
        self.assertEqual(codes(good, "Entries: f"), ["scope-not-stored"])
        self.assertEqual(codes(["level:task", "status:forming"], "Scope: search"), ["not-a-story", "not-ready", "not-express"])
        self.assertEqual(codes([], ""), ["ticket-unreadable"])
        self.assertIn("express.lock", pilot_checks.NEEDS_GH)

    def test_the_express_lock_needs_the_entry_to_list_the_story(self):
        def codes(tickets):
            self.write("e.md", f"---\npilot:\n  tickets: {tickets}\n---\n\n## Need\n")
            ctx = pilot_checks.Ctx({"ticket": "7", "entry": "e.md"}, self.root)
            ctx.ticket = lambda n: {"labels": [{"name": l} for l in ("level:story", "status:ready", "express")], "body": "Scope: search"}
            return [p["code"] for p in pilot_checks.CHECKS["express.lock"](ctx)]
        self.assertEqual(codes("[3, 7]"), [])
        self.assertEqual(codes("[3, 17]"), ["ticket-not-in-entry"])
        self.assertEqual(codes("[]"), ["ticket-not-in-entry"])

    def test_the_build_reads_its_scope_from_the_ticket(self):
        body = {"body": "Entries: f\nScope: search\nGlobs: web/*, t.js"}
        self.guideline("naming", "search", [("no console log", "rule")])
        self.guideline("other", "export", [("no console log", "rule")])
        self.write("r.json", {"tests_ok": True, "rules_ok": True, "hypotheses_declared": True, "diff_paths": ["web/a.js", "api/x.py"],
                              "scope_globs": ["web/*", "api/*"]})  # the dev's list is wider than the ticket's

        def found(ticket_body, **args):
            ctx = pilot_checks.Ctx({"results": "r.json", "base": "no-such-ref", "ticket": "7", **args}, self.root)
            ctx.ticket = lambda n: {"body": ticket_body}
            return [(p["code"], p.get("path") or p.get("missing")) for p in pilot_checks.CHECKS["build.check"](ctx) if p["code"] != "diff-from-supplied-paths"]
        self.assertEqual(found(body["body"], scope="export"), [("guideline-rule-unconfigured", None), ("outside-scope", "api/x.py")])  # the ticket's terms and globs win
        self.assertEqual(found("Entries: f"), [("scope-not-stored", ["scope", "globs"])])  # fallback on the dev's globs
        self.assertEqual(found("Scope: search", scope="export"), [("scope-not-stored", ["globs"]), ("guideline-rule-unconfigured", None)])
        ctx = pilot_checks.Ctx({"ticket": "7"}, self.root)
        ctx.ticket = lambda n: body
        self.assertEqual([p["statements"] for p in pilot_checks.CHECKS["build.guidelines"](ctx) if p["code"] == "guidelines-by-rule"], [["naming#E1"]])
        ctx.ticket = lambda n: {"body": "none"}  # an old ticket: no raise, `scope-not-stored` and no guideline list
        self.assertEqual([(p["code"], p["missing"]) for p in pilot_checks.CHECKS["build.guidelines"](ctx)], [("scope-not-stored", ["scope", "globs"])])
        ctx.args["scope"] = "search"  # the runner's fallback is still honoured
        self.assertEqual(sorted(p["code"] for p in pilot_checks.CHECKS["build.guidelines"](ctx)), ["guideline-rule-unconfigured", "guidelines-by-rule", "scope-not-stored"])

    def test_a_cited_test_exists_and_its_name_is_in_the_file(self):
        self.write("t.js", "test('keeps the filter', () => {})")
        base = {"tests_ok": True, "rules_ok": True, "hypotheses_declared": True, "criteria": ["f#C1"]}

        def codes(ref):
            self.write("r.json", {**base, "test_refs": {"f#C1": [ref]}})
            return self.run_check("build.check", results="r.json")
        self.assertEqual(codes("t.js"), [])
        self.assertEqual(codes("t.js::keeps the filter"), [])
        self.assertEqual(codes("t.js::other"), ["test-name-not-found"])
        self.write("test_x.py", "class TestFoo:\n    def test_bar(self): pass\n")
        self.assertEqual(codes("test_x.py::TestFoo::test_bar"), [])  # a class-qualified id
        self.assertEqual(codes("test_x.py::TestFoo::test_bar[a-b]"), [])  # a parametrised id
        self.assertEqual(codes("test_x.py::TestFoo::test_baz"), ["test-name-not-found"])
        self.assertEqual(codes("nope.js"), ["test-ref-missing"])
        self.assertEqual(codes("../t.js"), ["test-ref-missing"])

    def test_the_diff_comes_from_git_not_from_the_agents_results(self):
        def git(*a):
            subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *a], cwd=self.root, check=True, capture_output=True)
        self.write("web/a.js", "1")
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-qm", "base")
        git("checkout", "-q", "-b", "work")
        self.write("web/b.js", "2")
        git("add", "-A")
        git("commit", "-qm", "in scope")
        self.write("api/x.py", "3")  # untracked, outside the scope
        self.write("t.js", "test('x')")
        self.write("r.json", {"tests_ok": True, "rules_ok": True, "hypotheses_declared": True, "scope_globs": ["web/*", "t.js"],
                              "diff_paths": ["web/b.js"], "criteria": ["f#C1"], "test_refs": {"f#C1": ["t.js"]}})
        self.write(".pilot/state.json", {})  # PILOT's own files and the results file read by the check are not the work
        for generated in ("wiki/index.md", "wiki/search/index.md", "architecture/index.md", "architecture/adr/index.md"):
            self.write(generated, "# generated")  # the index.md of the bundles' reindex are not the work either
        self.write("docs/index.md", "# a real file")  # outside the bundles, an index.md is the work
        ctx = pilot_checks.Ctx({"results": "r.json", "base": "main"}, self.root)
        self.assertEqual([(p["code"], p.get("path")) for p in pilot_checks.CHECKS["build.check"](ctx) if p["code"] != "scope-not-stored"], [("outside-scope", "api/x.py"), ("outside-scope", "docs/index.md")])
        ctx = pilot_checks.Ctx({"results": os.path.join(os.path.realpath(self.root), "r.json"), "base": "main"}, self.root)  # absolute path inside the repo
        self.assertEqual([p.get("path") for p in pilot_checks.CHECKS["build.check"](ctx) if p["code"] != "scope-not-stored"], ["api/x.py", "docs/index.md"])
        ctx = pilot_checks.Ctx({"results": "./r.json", "base": "main"}, self.root)
        self.assertEqual([p.get("path") for p in pilot_checks.CHECKS["build.check"](ctx) if p["code"] != "scope-not-stored"], ["api/x.py", "docs/index.md"])
        ctx = pilot_checks.Ctx({"results": "r.json", "base": "no-such-ref"}, self.root)  # git cannot answer: the supplied list stands in
        self.assertEqual([p["code"] for p in pilot_checks.CHECKS["build.check"](ctx) if not p.get("info")], [])
        self.assertIn("diff-from-supplied-paths", [p["code"] for p in pilot_checks.CHECKS["build.check"](ctx)])  # and it says so

    def test_the_review_decision_lists_blocking_defects_by_class(self):
        self.write("rv.json", [{"persona": "pm", "verdict": "changes", "defects": [{"class": "criterion", "blocking": True, "text": "x"},
                                                                                    {"class": "code", "blocking": False, "text": "y"}]}])
        self.assertEqual(self.run_check("build.decision", reviews="rv.json"), ["blocking-defect"])

    def test_contrast_and_states_in_a_design_entry(self):
        entry = ("---\npilot:\n  scope: [search]\n---\n\n## Tokens\n- color.text | light: #000000 | dark: #ffffff | on: color.bg\n"
                 "- color.bg | light: #ffffff | dark: #000000\n- color.soft | light: #cccccc | dark: #333333 | on: color.bg\n"
                 "\n## Components\n- Button | category: action | states: default,hover | tokens: color.text,color.nope\n")
        self.write("d.md", entry)
        codes = self.run_check("design-system.check", entry="d.md")
        self.assertIn("contrast-below-aa", codes)
        self.assertIn("states-missing", codes)
        self.assertIn("unknown-token", codes)
        self.assertAlmostEqual(pilot_checks.contrast("#000", "#fff"), 21.0, 1)

    def test_a_proto_must_be_self_contained_and_rendered(self):
        self.write("p.html", '<meta name="viewport" content="width=device-width"><div data-parcours="p1">x</div>')
        self.write("rd.json", {"tap_ok": True, "contrast_ok": True, "keyboard_ok": True})
        self.assertEqual(self.run_check("proto.check", html="p.html", parcours="p1", render="rd.json"), [])
        self.write("p.html", '<img src="https://x.test/a.png"><div>x</div>')
        codes = self.run_check("proto.check", html="p.html", parcours="p1")
        self.assertTrue({"not-self-contained", "no-viewport", "parcours-without-screen", "not-rendered"} <= set(codes), codes)

    def test_a_report_form_and_its_qualification(self):
        form = {"steps": ["open", "tick"], "expected": "a", "observed": "b", "seen": "1.2.0", "felt": "major"}
        self.write("f.json", form)
        self.assertEqual(self.run_check("report.check", form="f.json"), [])
        self.write("f.json", {**form, "steps": [], "felt": "huge"})
        self.assertTrue({"too-few", "not-in-enum"} <= set(self.run_check("report.check", form="f.json")))
        self.write("q.json", {"kind": "gap", "cites": ["f#C9"], "severity": "major", "scope": ["search"]})
        self.write("k.json", ["f#C1"])
        self.assertEqual(self.run_check("report.check-2", qualification="q.json", known_ids="k.json"), ["cited-id-unknown"])

    def test_the_recipe_plan_and_record(self):
        plan = {"target": "s1", "cases": [{"id": "K1", "source": "f#C1", "expected": "x"}]}
        self.write("pl.json", plan)
        self.write("cr.json", ["f#C1", "f#C2"])
        self.assertEqual(self.run_check("accept.check", plan="pl.json", criteria="cr.json"), ["criterion-without-case"])
        record = {"target": "s1", "version": "1", "executant": "ai", "ref_hash": "h", "results": [{"case": "K1", "result": "ok"}]}
        self.write("rc.json", record)
        self.assertEqual(self.run_check("accept.dossier", record="rc.json", plan="pl.json"), ["result-without-proof"])
        self.write("rc.json", {**record, "results": [{"case": "K1", "result": "ok", "proof": "shot.png"}]})
        self.assertEqual(self.run_check("accept.dossier", record="rc.json", plan="pl.json"), [])

    EXPRESS_ADR = "---\npilot:\n  status: provisional\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: use a filter | covers: f#C1 | reason: simplest\n"
    EXPRESS_PLAN = {"tickets": [{"id": "T1", "title": "a", "level": "story", "type": "feature", "criteria": ["f#C1"], "scope": ["search"], "decisions": ["0001-x#D1"]}]}

    def express(self, entry="wiki/search/f.md", **extra):
        args = dict(adr="architecture/adr/0001-x.md", plan="p.json", **extra)
        if entry:
            args["entry"] = entry
        return self.run_check("express.check", **args)

    def test_an_express_checks_its_need_and_its_technique_together(self):
        prov = NEED.replace("status: proposed", "status: provisional")
        self.write("wiki/search/f.md", prov)
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR)
        self.write("p.json", self.EXPRESS_PLAN)
        self.assertEqual(self.express(), [])
        self.write("wiki/search/f.md", NEED)  # need side: not provisional
        self.assertEqual(self.express(), ["not-provisional"])
        self.write("wiki/search/f.md", prov)
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR.replace("provisional", "accepted"))  # technique side: the ADR is provisional
        self.assertEqual(self.express(), ["adr-not-provisional"])
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR.replace("covers: f#C1", "covers: f#C9"))  # a decision covers no criterion of the entry
        self.assertEqual(self.express(), ["criterion-without-decision"])
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR)
        self.write("p.json", {"tickets": [{**self.EXPRESS_PLAN["tickets"][0], "criteria": []}]})  # the ticket carries no criterion
        self.assertEqual(self.express(), ["criterion-in-no-ticket"])
        self.write("p.json", {"tickets": [{**self.EXPRESS_PLAN["tickets"][0], "level": "task"}, {**self.EXPRESS_PLAN["tickets"][0], "id": "T2", "criteria": []}]})
        self.assertIn("not-one-story", self.express())
        self.write("p.json", {"tickets": [{**self.EXPRESS_PLAN["tickets"][0], "scope": []}]})
        self.assertEqual(self.express(), ["plan-scope-empty"])
        self.write("p.json", {"tickets": [{k: v for k, v in {**self.EXPRESS_PLAN["tickets"][0]}.items() if k != "type"}]})
        self.assertEqual(self.express(), ["plan-type-missing"])  # the story has no parent to inherit a type from

    def test_an_express_adr_binds_the_guidelines_like_a_proposed_one(self):
        self.write("wiki/search/f.md", NEED.replace("status: proposed", "status: provisional"))
        self.write("architecture/guidelines/g.md", "---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: a\n\n## Statements\n- E1 | says: x | source: S1 | by: judgment\n")
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR)
        self.write("p.json", self.EXPRESS_PLAN)
        self.assertEqual(self.express(), ["guideline-without-decision"])
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR.rstrip("\n") + " | applies: g#E1\n")
        self.assertEqual(self.express(), [])

    def test_a_purely_technical_express_has_no_entry_its_adr_carries_the_criteria(self):
        adr = ("---\npilot:\n  status: provisional\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: pin the driver | covers: 0001-x#C1 | reason: drift\n\n"
               "## Why\n- W1 | text: the driver drifted\n\n## Criteria\n- C1 | then: the build uses the pinned driver | by: test | source: W1\n")
        self.write("architecture/adr/0001-x.md", adr)
        self.write("p.json", {"tickets": [{"id": "T1", "title": "a", "level": "story", "type": "tech", "criteria": ["0001-x#C1"], "scope": ["search"], "decisions": ["0001-x#D1"]}]})
        self.assertEqual(self.express(entry=None), [])
        self.write("architecture/adr/0001-x.md", adr.split("## Criteria")[0].replace("covers: 0001-x#C1", "covers: f#C1"))
        self.write("p.json", {"tickets": [{"id": "T1", "title": "a", "level": "story", "criteria": [], "scope": ["search"], "decisions": ["0001-x#D1"]}]})
        self.assertIn("nothing-to-verify", self.express(entry=None))  # no entry and no criterion: nothing to verify

    def test_an_express_may_not_touch_a_frame(self):
        self.write("wiki/search/f.md", NEED.replace("status: proposed", "status: provisional"))
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR)
        self.write("p.json", self.EXPRESS_PLAN)
        self.write("ch.json", ["architecture/guidelines/x.md"])
        self.assertEqual(self.express(changed_paths="ch.json"), ["frame-modified"])

    def test_an_express_need_sentence_no_criterion_cites_is_a_failure(self):
        prov = NEED.replace("status: proposed", "status: provisional")
        two = prov.replace("## Criteria", "- S2 | text: the places come with their distance\n\n## Criteria", 1)
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR)
        self.write("p.json", self.EXPRESS_PLAN)
        self.write("wiki/search/f.md", two)
        self.assertEqual(self.express(), ["need-sentence-without-criterion"])
        self.write("wiki/search/f.md", two.replace("source: S1", "source: S1, S2"))
        self.assertEqual(self.express(), [])

    def test_a_frame_may_not_overlap_an_accepted_entry_without_replacing_it(self):
        text = ("---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: from the human\n\n## Statements\n- E1 | says: filters exist | source: S1 | by: judgment\n")
        self.write("wiki/search/fr.md", text)
        accepted = '[{"id": "old", "scope": ["search"]}]'
        self.assertEqual(self.run_check("functional-frame.check", entry="wiki/search/fr.md", intent="From the human.", accepted=accepted), ["overlaps-accepted"])
        self.write("wiki/search/fr.md", text.replace("pilot:", "replaces: [old]\npilot:"))
        self.assertEqual(self.run_check("functional-frame.check", entry="wiki/search/fr.md", intent="From the human.", accepted=accepted), [])

    def test_a_persona_needs_its_usage_lines(self):
        self.write("wiki/persona/marie.md", "## Usage\n- U1 | text: zoom at 200 percent on a phone\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/marie.md"), [])
        self.write("wiki/persona/marie.md", "Low vision.\n")
        self.assertNotEqual(self.run_check("persona.check", entry="wiki/persona/marie.md"), [])

    def test_a_user_flow_cites_existing_personas_and_covers_each_to_create_step(self):
        flow = ("---\npilot:\n  scope: [search]\n  personas: [marie]\n  status: specified\n---\n\n## Steps\n"
                "- P1 | step: opens the search | result: the field is focused | source: to-create\n")
        self.write("wiki/user-flow/find.md", flow)
        self.assertEqual(sorted(self.run_check("user-flow.check", entry="wiki/user-flow/find.md")),
                         ["to-create-without-candidate", "unknown-persona"])
        self.write("wiki/persona/marie.md", "## Usage\n- U1 | text: zoom\n")
        self.write("wiki/user-flow/find.md", flow + "\n## Candidates\n- K1 | from: P1 | request: focus the search field | state: candidate\n")
        self.assertEqual(self.run_check("user-flow.check", entry="wiki/user-flow/find.md"), [])

    def journal(self, decision, discarded, reason):
        return NEED + f"\n## Journal\n- J1 | date: 2025-01-01 | origin: S1 | decision: {decision} | discarded: {discarded} | reason: {reason}\n"

    def test_a_log_reason_and_a_discarded_alternative_must_add_something_to_the_decision(self):
        def codes(*line):
            self.write("wiki/search/f.md", self.journal(*line))
            return self.run_check("need.check", entry="wiki/search/f.md")
        self.assertEqual(codes("use a filter", "a sort", "one control is enough"), [])
        self.assertEqual(codes("use a filter on access", "a sort", "use a filter"), ["log-reason-restates-decision"])
        self.assertEqual(codes("use a filter on access", "a sort", "Filter on access, use it"), ["log-reason-restates-decision"])
        self.assertEqual(codes("use a filter", "use a filter", "one control is enough"), ["discarded-restates-decision"])
        self.assertEqual(codes("use a filter", "a sort; a filter use", "one control is enough"), ["discarded-restates-decision"])
        self.assertEqual(codes("utiliser un filtre", "un tri par distance", "un seul contrôle suffit"), [])
        self.assertEqual(codes("utiliser un filtre", "un tri", "utiliser le filtre"), ["log-reason-restates-decision"])

    def test_a_stemmed_word_matches_its_variants_but_different_decisions_still_pass(self):
        def codes(*line):
            self.write("wiki/search/f.md", self.journal(*line))
            return self.run_check("need.check", entry="wiki/search/f.md")
        self.assertEqual(codes("treat the filter insensitively to case", "a sort", "insensitive filter treats case"), ["log-reason-restates-decision"])
        self.assertEqual(pilot_checks.tokens("insensitive insensitively"), {"insensit"})
        self.assertEqual(len(pilot_checks.tokens("place places hundred hundreds")), 2)
        self.assertNotEqual(pilot_checks.tokens("boxes"), pilot_checks.tokens("box"))  # known conservative false negative
        self.assertEqual(codes("sort places by distance", "a filter", "walking distance matters most to seniors"), [])
        self.assertEqual(codes("use a filter on access", "a sort", "keeps listed results short"), [])

    def test_only_the_lines_a_modification_adds_to_the_log_are_compared(self):
        self.write("wiki/search/f.md", self.journal("use a filter", "a sort", "use a filter") + "- J2 | date: 2025-02-01 | origin: S1 | decision: add a tag | discarded: a badge | reason: it reads faster\n")
        ctx = pilot_checks.Ctx({"entry": "wiki/search/f.md"}, self.root)
        ctx.previous = lambda key, ref="origin/main": pilot_checks.parse_document(self.journal("use a filter", "a sort", "use a filter"))
        self.assertEqual([p["code"] for p in pilot_checks.CHECKS["need.check"](ctx)], [])
        ctx.previous = lambda key, ref="origin/main": None
        self.assertEqual([p["code"] for p in pilot_checks.CHECKS["need.check"](ctx)], ["log-reason-restates-decision"])

    def test_an_express_log_reason_is_compared_with_its_decision_too(self):
        self.write("architecture/adr/0001-x.md", self.EXPRESS_ADR)
        self.write("p.json", self.EXPRESS_PLAN)
        prov = NEED.replace("status: proposed", "status: provisional")
        self.write("wiki/search/f.md", prov + "\n## Journal\n- J1 | date: 2025-01-01 | origin: S1 | decision: use a filter | discarded: a sort | reason: use a filter\n")
        self.assertEqual(self.express(), ["log-reason-restates-decision"])
        self.write("wiki/search/f.md", prov + "\n## Journal\n- J1 | date: 2025-01-01 | origin: S1 | decision: use a filter | discarded: a sort | reason: one control is enough\n")
        self.assertEqual(self.express(), [])
        self.write("wiki/search/f.md", prov + "\n## Journal\n- J1 | date: 2025-01-01 | origin: S1 | decision: use a filter | discarded: use a filter | reason: one control is enough\n")
        self.assertEqual(self.express(), ["discarded-restates-decision"])

    FRAME = ("---\n{front}pilot:\n  scope: [search]\n---\n\n## Source\n{source}\n## Statements\n"
             "- E1 | says: places can be filtered | source: S1 | by: judgment\n")

    def frame(self, source, intent, front=""):
        self.write("wiki/search/fr.md", self.FRAME.format(front=front, source=source))
        return self.run_check("functional-frame.check", entry="wiki/search/fr.md", intent=intent)

    def test_every_sentence_of_the_intent_is_carried_by_a_source_sentence_and_every_source_is_cited(self):
        one = "- S1 | text: Places can be filtered by access.\n"
        self.assertEqual(self.frame(one, "Places can be filtered by access."), [])
        self.assertEqual(self.frame(one, "Places can be filtered by access. Results are sorted by distance."), ["intent-sentence-not-in-source"])
        self.assertEqual(self.frame(one, "places CAN be filtered, by access!"), [])
        self.assertEqual(self.frame(one + "- S2 | text: Results are sorted by distance.\n", "Places can be filtered by access."), ["source-without-statement"])
        self.assertEqual(self.frame(one + "- S2 | text: Replaces the entry old.\n", "Places can be filtered by access.", front="replaces: [old]\n"), [])
        self.write("intent.txt", "Places can be filtered by access.\nResults are sorted by distance.\n")
        self.assertEqual(self.run_check("technical-frame.check", entry="wiki/search/fr.md", intent="intent.txt"), ["intent-sentence-not-in-source"])
        with self.assertRaises(KeyError):
            self.run_check("technical-frame.check", entry="wiki/search/fr.md")

    def test_a_persona_is_not_a_near_duplicate_and_prescribes_no_behavior(self):
        usage = "## Usage\n- U1 | text: reads on a phone at 200 percent zoom with a screen reader\n"
        self.write("wiki/persona/marie.md", usage)
        self.write("wiki/persona/paul.md", "## Usage\n- U1 | text: uses a desktop keyboard only, no pointer\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), [])
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/marie.md"), [])  # never its own twin
        self.write("wiki/persona/paul.md", usage.replace("reads", "Reads"))
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), ["persona-near-duplicate"])
        for text in ("will click the first result", "doit cliquer sur le premier résultat", "Click the first result", "Cliquez sur le lien"):
            self.write("wiki/persona/paul.md", f"## Usage\n- U1 | text: {text}\n")
            self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), ["persona-prescribes-behavior"], text)
        self.write("wiki/persona/paul.md", "## Usage\n- U1 | text: never uses a mouse; Type 2 diabetes, tires after an hour at the screen\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), [])

    def test_a_persona_duplicate_is_compared_on_its_whole_text_and_every_prescriptive_sentence_is_reported(self):
        usage = "## Usage\n- U1 | text: reads on a phone at 200 percent zoom with a screen reader\n"
        self.write("wiki/persona/marie.md", usage + "## Context\nretired teacher, lives alone, travels by train\n")
        with open(os.path.join(self.root, "wiki/persona/old.md"), "wb") as handle:
            handle.write(b"\xff\xfe\x00bad")
        self.write("wiki/persona/paul.md", usage + "- U2 | text: tired\n## Context\nretired teacher, lives alone, travels by train\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), ["persona-near-duplicate"])
        self.write("wiki/persona/marie.md", "## Context\n- retired teacher lives alone nearby rides trains daily: buses\n")
        self.write("wiki/persona/paul.md", "## Context\n- retired teacher lives alone nearby rides trains daily: walks\n")
        self.assertIn("persona-near-duplicate", self.run_check("persona.check", entry="wiki/persona/paul.md"))
        self.write("wiki/persona/marie.md", usage)
        self.write("wiki/persona/e1.md", "## Usage\n- U1 | text:\n")
        self.write("wiki/persona/e2.md", "## Usage\n- U1 | text:\n")
        self.assertNotIn("persona-near-duplicate", self.run_check("persona.check", entry="wiki/persona/e2.md"))
        os.remove(os.path.join(self.root, "wiki/persona/e1.md"))
        os.remove(os.path.join(self.root, "wiki/persona/e2.md"))
        self.write("wiki/persona/empty.md", "## Usage\n- U1 | text:  \n")
        self.write("wiki/persona/paul.md", "## Usage\n- U1 | text: uses a desktop keyboard only\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), [])
        self.write("wiki/persona/marie.md", "## Context\n- retired teacher lives alone\n")
        self.write("wiki/persona/paul.md", "## Context\n- retired teacher lives alone\n")
        self.assertIn("persona-near-duplicate", self.run_check("persona.check", entry="wiki/persona/paul.md"))
        self.write("wiki/persona/marie.md", usage)
        self.write("wiki/persona/paul.md", "## Usage\n- U1 | text: Reads slowly. Press coverage rarely reaches her.\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), [])
        self.write("wiki/persona/paul.md", "## Usage\n- U1 | text: will click the result. Then must open the menu; types fast\n")
        self.assertEqual(self.run_check("persona.check", entry="wiki/persona/paul.md"), ["persona-prescribes-behavior"] * 2)

    def test_every_screen_of_a_proto_is_crossed_by_a_parcours(self):
        def codes(page):
            self.write("p.html", '<meta name="viewport" content="x">' + page)
            self.write("rd.json", {"tap_ok": True, "contrast_ok": True, "keyboard_ok": True})
            return self.run_check("proto.check", html="p.html", parcours="find", render="rd.json")
        home = '<div data-screen="home"><br><input><button data-parcours="find">go</button></div>'
        self.assertEqual(codes(home), [])
        self.assertEqual(codes(home + '<div data-screen="orphan"><p>x</p></div>'), ["screen-without-parcours"])
        self.assertEqual(codes(home + '<div data-screen="done"><p>x</p></div><script>show("done")</script>'), [])  # a screen something links to
        self.assertEqual(codes('<div data-screen="home" data-parcours="find"><p>x</p></div>'), [])
        self.assertEqual(codes('<div data-screen="home"><div><section><b>x</b></section></div></div><button data-parcours="find">go</button>'), ["screen-without-parcours"])

    DESIGN = ("---\npilot:\n  scope: [search]\n---\n\n## Tokens\n- color.text | light: #000000 | dark: #ffffff\n- color.bg | light: #ffffff | dark: #000000\n"
              "- color.mark | light: #111111 | dark: #eeeeee\n\n## Components\n- Button | category: feedback | states: default | tokens: color.text,color.bg\n{extra}")

    def test_two_components_of_one_category_with_the_same_tokens_are_a_duplicate_when_one_is_new(self):
        def codes(extra):
            self.write("d.md", self.DESIGN.format(extra=extra))
            return self.run_check("design-system.check", entry="d.md")
        self.assertEqual(codes("- Chip | category: feedback | states: default | tokens: color.mark,color.bg\n"), [])
        self.assertEqual(codes("- Chip | category: feedback | states: default | tokens: color.bg,color.text\n"), ["component-duplicate"])
        self.assertEqual(codes("- Chip | category: container | states: default | tokens: color.bg,color.text\n"), [])
        self.write("d.md", self.DESIGN.format(extra="- Chip | category: feedback | states: default | tokens: color.bg,color.text\n"))
        ctx = pilot_checks.Ctx({"entry": "d.md"}, self.root)
        ctx.previous = lambda key, ref="origin/main": pilot_checks.read_doc(os.path.join(self.root, "d.md"))  # both already there: not the change's fault
        self.assertEqual([p["code"] for p in pilot_checks.CHECKS["design-system.check"](ctx)], [])

    def test_each_state_of_each_component_has_a_capture_named_after_it(self):
        self.write("d.md", self.DESIGN.format(extra="- Field | category: input | states: default,focus | tokens: color.bg\n"))
        self.write("res.json", {"build_ok": True, "theme_identical": True, "rules_ok": True, "examples_ok": True, "rule_nonempty": True, "a11y_violations": []})

        def codes(*names):
            return self.run_check("design-system.check-2", results="res.json", entry="d.md", captures=json.dumps(list(names)))
        self.assertEqual(codes("shots/Button-default-dark.png", "field-default.png", "Field-focus.PNG"), [])
        self.assertEqual(codes("Button-default.png", "Field-default.png"), ["capture-missing"])
        self.assertEqual(codes("Button-default.png", "Fieldset-focus.png", "Field-default.png"), ["capture-missing"])
        with self.assertRaises(KeyError):
            self.run_check("design-system.check-2", results="res.json", entry="d.md")

    def test_every_check_a_workflow_names_is_implemented_or_an_action(self):
        wfs = pilot.load_workflows()
        for wid, wf in wfs.items():
            for step in wf["steps"]:
                if step.get("check") and not step.get("action"):
                    self.assertIn(step["check"], pilot.CHECKS, (wid, step["id"]))

    def test_info_problems_do_not_fail_a_check(self):
        self.write("p.html", '<meta name="viewport" content="x"><div data-parcours="p1" style="color:#123456">x</div>')
        self.write("rd.json", {"tap_ok": True, "contrast_ok": True, "keyboard_ok": True})
        self.write("t.md", "## Tokens\n- color.a | light: #ffffff | dark: #000000\n")
        self.assertEqual(self.run_check("proto.check", html="p.html", parcours="p1", render="rd.json", tokens="t.md"), ["outside-design-system"])


class SeededDefectsTests(unittest.TestCase):
    """scripts/seeded_defects.py (maintainers' measurement harness): each seeded defect is caught by the expected code, and a clean build is not flagged."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("seeded_defects", pathlib.Path(__file__).resolve().parent / "seeded_defects.py")
        cls.sd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.sd)

    def test_each_seeded_defect_is_caught_by_the_expected_code_or_left_to_the_agents(self):
        expected = {"a rule violation": "rules-failing", "outside the ticket's scope": "outside-scope", "a criterion with no test": "criterion-without-test",
                    "does not exist": "test-ref-missing", "no criterion": "need-sentence-without-criterion", "no decision cites": "guideline-without-decision",
                    "waiver without a reason": "waiver-without-reason", "surviving mutant": "mutants-survived", "no test executes": "changed-lines-uncovered",
                    "restates the decision": "log-reason-restates-decision", "decision already holds": "discarded-restates-decision", "copies another": "persona-near-duplicate",
                    "prescribes a behavior": "persona-prescribes-behavior", "no parcours crosses": "screen-without-parcours",
                    "no Source sentence carries": "intent-sentence-not-in-source", "no statement cites": "source-without-statement",
                    "duplicates another": "component-duplicate", "no capture": "capture-missing"}
        rows = self.sd.measure()
        for name, cid, codes in rows:
            want = next((c for k, c in expected.items() if k in name), None)
            if want:
                self.assertEqual(codes, [want], name)
            else:
                self.assertEqual(codes, [], name)  # only an agent or a judge can see it
        self.assertEqual(sum(1 for _, _, codes in rows if codes), len(expected))

    def test_a_clean_build_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.sd.build(root, commands={"test": "exit 0", "rules": "exit 0", "mutation": "exit 0", "coverage": "exit 0"})[1], [])

    def test_the_table_is_printed(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.sd.main([])
        self.assertIn("none: needs agent/judge", out.getvalue())
        self.assertIn("caught by code: 18/20", out.getvalue())


class FormatsTests(unittest.TestCase):
    def test_every_format_is_well_formed(self):
        for fid, fmt in pilot_checks.formats()["formats"].items():
            self.assertTrue("sections" in fmt or "json" in fmt, fid)
            for name, spec in fmt.get("sections", {}).items():
                self.assertTrue(spec["id"] and spec["fields"], (fid, name))
                re.compile(spec["id"])

    def test_a_json_format_is_checked_by_type_required_enum_and_pattern(self):
        schema = pilot_checks.formats()["formats"]["plan"]["json"]
        self.assertEqual(pilot_checks.validate_json({"tickets": []}, schema)[0]["code"], "too-few")
        bad = {"tickets": [{"id": "x", "title": "", "level": "epic", "criteria": ["nope"], "scope": []}]}
        self.assertTrue({"bad-pattern", "not-in-enum", "empty"} <= {p["code"] for p in pilot_checks.validate_json(bad, schema)})

    def test_the_document_parser_reads_sections_and_lines(self):
        doc = pilot_checks.parse_document(NEED)
        self.assertEqual(doc["sections"]["Criteria"][0]["fields"]["by"], "e2e")
        self.assertEqual(pilot_checks.front_value(doc["front"], "pilot.scope"), "[search]")

    def test_there_is_no_cycle_in_a_chain_and_there_is_one_in_a_loop(self):
        self.assertFalse(pilot_checks.has_cycle({"a": ["b"], "b": []}))
        self.assertTrue(pilot_checks.has_cycle({"a": ["b"], "b": ["a"]}))


class CheckArgumentTests(unittest.TestCase):
    """A check or judge argument is inline JSON or a file; a bad one is a refusal, never a traceback."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.old = os.getcwd()
        os.chdir(self.dir.name)
        self.addCleanup(os.chdir, self.old)

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pilot.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_run_session_prints_what_the_adapter_records_without_any_github_call(self):
        env = {"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_abc"}
        with unittest.mock.patch.dict(os.environ, env):
            code, out = self.call("run", "session")
        self.assertEqual((code, out["session"]["id"], out["session"]["url"]), (0, "cse_abc", "https://claude.ai/code/session_abc"))
        self.assertEqual(out["session"], pilot.session_info(env))
        with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "5"}):
            self.assertEqual(self.call("run", "session")[1]["session"]["id"], "5")  # the CI's own id, not the variable the prose used to name

    def test_ctx_json_takes_inline_json_or_a_path(self):
        pathlib.Path("f.json").write_text('{"a": 1}', encoding="utf-8")
        self.assertEqual(pilot_checks.Ctx({"x": ' {"a": 2}'}, ".").json("x"), {"a": 2})
        self.assertEqual(pilot_checks.Ctx({"x": "[1]"}, ".").json("x"), [1])
        self.assertEqual(pilot_checks.Ctx({"x": "f.json"}, ".").json("x"), {"a": 1})

    def test_an_inline_json_form_does_not_crash(self):
        code, out = self.call("check", "report.check", "--arg", "form=" + json.dumps({"title": "x" * 5000}))
        self.assertNotIn("error", out)
        self.assertIn("problems", out)

    def test_a_bad_check_argument_is_a_bad_arg_refusal(self):
        pathlib.Path("bad.json").write_text("{nope", encoding="utf-8")
        for value in ("missing.json", "bad.json", "{nope", "x" * 5000):
            code, out = self.call("check", "report.check", "--arg", "form=" + value)
            self.assertEqual((code, out["ok"], out["reason"], out["arg"]), (1, False, "bad-arg", "form"), value)
            self.assertTrue(out["detail"])
        code, out = self.call("check", "report.check", "--arg", "noequals")
        self.assertEqual((code, out["reason"]), (1, "bad-arg"))

    def test_a_bad_judge_input_is_a_bad_arg_refusal(self):
        code, out = self.call("judge", "need.judge", "--input", "missing.json")
        self.assertEqual((code, out["reason"], out["arg"]), (1, "bad-arg", "input"))
        pathlib.Path("bad.json").write_text("{nope", encoding="utf-8")
        code, out = self.call("judge", "need.judge", "--input", "bad.json")
        self.assertEqual((code, out["reason"]), (1, "bad-arg"))


class DoctorScopeVocabularyTests(unittest.TestCase):
    def doctor(self, modules, files=(), empty=()):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs("wiki")
                os.makedirs("architecture")
                for rel in files:
                    pathlib.Path(rel).write_text("## Terms\n" if rel in empty else "## Terms\n- search | meaning: finding places\n", encoding="utf-8")
                m, _gh = machine([])
                return m.doctor(modules=modules)
            finally:
                os.chdir(old)

    def test_missing_files_are_listed_without_failing(self):
        got = self.doctor({"wiki": True, "architecture": True})
        check = next(c for c in got["checks"] if c["name"] == "scope-vocabulary")
        self.assertTrue(check["ok"])
        self.assertEqual(check["missing"], ["wiki/vocabulary.md", "architecture/scopes.md"])
        self.assertIn("/pilot-technical-frame (architecture/scopes.md): the audits propose scopes from it", check["detail"])
        self.assertTrue(got["ok"], got)

    def test_the_notes_are_in_the_default_output_not_only_with_verbose(self):
        got = self.doctor({"wiki": True, "architecture": True})
        names = {n["name"] for n in got["notes"]}
        self.assertIn("scope-vocabulary", names)
        self.assertIn("no-scope-vocabulary", next(n for n in got["notes"] if n["name"] == "scope-vocabulary")["detail"])
        clean = self.doctor({"wiki": True, "architecture": True}, ["wiki/vocabulary.md", "architecture/scopes.md"])
        self.assertNotIn("scope-vocabulary", {n["name"] for n in clean["notes"]})

    def test_present_files_and_modules_off(self):
        got = self.doctor({"wiki": True, "architecture": True}, ["wiki/vocabulary.md", "architecture/scopes.md"])
        check = next(c for c in got["checks"] if c["name"] == "scope-vocabulary")
        self.assertEqual((check["missing"], check["detail"]), ([], "present"))
        got = self.doctor({"wiki": True}, [])
        self.assertEqual(next(c for c in got["checks"] if c["name"] == "scope-vocabulary")["missing"], ["wiki/vocabulary.md"])
        self.assertNotIn("scope-vocabulary", [c["name"] for c in self.doctor({})["checks"]])

    def test_an_existing_vocabulary_without_terms_is_absent(self):
        got = self.doctor({"wiki": True, "architecture": True}, ["wiki/vocabulary.md", "architecture/scopes.md"], empty=("wiki/vocabulary.md",))
        check = next(c for c in got["checks"] if c["name"] == "scope-vocabulary")
        self.assertEqual(check["missing"], ["wiki/vocabulary.md"])
        self.assertTrue(check["ok"])

    def test_a_tracked_pycache_is_noted_without_failing(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                subprocess.run(["git", "init", "-q"], check=True)
                os.makedirs(".pilot/__pycache__")
                pathlib.Path(".pilot/__pycache__/x.pyc").write_text("x")
                subprocess.run(["git", "add", "-f", ".pilot/__pycache__/x.pyc"], check=True)
                m, _gh = machine([])
                got = m.doctor(modules={})
            finally:
                os.chdir(old)
        check = next(c for c in got["checks"] if c["name"] == "pycache-tracked")
        self.assertTrue(check["ok"])
        self.assertTrue(got["ok"], got)

    def test_doctor_notes_an_open_pr_that_still_closes_its_ticket(self):
        m, _gh = machine([issue(7, ["x"], body="Summary\n\nCloses #2", pr=True), issue(8, ["x"], body="Ticket: #3", pr=True)])
        got = m.doctor(modules={})
        check = next(c for c in got["checks"] if c["name"] == "open-pr-closes")
        self.assertTrue(check["ok"])
        self.assertEqual(check["prs"], [7])

    def test_doctor_notes_the_removed_merge_workflow_file(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs(".github/workflows")
                pathlib.Path(".github/workflows/pilot-status-on-merge.yml").write_text("name: x\n")
                m, _gh = machine([])
                got = m.doctor(modules={})
            finally:
                os.chdir(old)
        self.assertTrue(next(c for c in got["checks"] if c["name"] == "legacy-merge-workflow")["ok"])

    def test_doctor_notes_an_old_pr_template_that_closes_the_ticket(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs(".github")
                pathlib.Path(".github/pull_request_template.md").write_text("## PILOT ticket\n\nCloses #\n")
                m, _gh = machine([])
                got = m.doctor(modules={})
            finally:
                os.chdir(old)
        check = next(c for c in got["checks"] if c["name"] == "pr-template-closes")
        self.assertTrue(check["ok"])  # a note, never a failure
        self.assertIn("Ticket: #", check["detail"] if "detail" in check else str(check))


class BootstrapTests(unittest.TestCase):
    """`pilot.py bootstrap`: a project on an old PILOT moves to this one, from a clone, without overwriting what the project edited."""
    ROOT = pathlib.Path(__file__).resolve().parent.parent
    OLD_PROCESS = "old process doc\n"
    OLD_ACTION = "on: pull_request\n"

    def git(self, cwd, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src, self.project = pathlib.Path(tmp.name) / "src", pathlib.Path(tmp.name) / "project"
        for rel in (".claude", "assets"):
            shutil.copytree(self.ROOT / rel, self.src / rel, ignore=shutil.ignore_patterns("__pycache__"))
        (self.src / "scripts").mkdir()
        for name in ("pilot.py", "pilot_checks.py", "pilot_bootstrap.py"):
            shutil.copy(self.ROOT / "scripts" / name, self.src / "scripts" / name)
        shutil.copy(self.ROOT / "VERSION", self.src / "VERSION")
        # the clone's history: an old commit with files PILOT shipped once, then the current tree
        self.git(self.src, "init", "-q")
        current = {}
        for rel, text in (("assets/docs/pilot-process.md", self.OLD_PROCESS), ("assets/docs/pilot-task-gone.md", "gone\n"),
                          (".claude/skills/pilot-spec/SKILL.md", "old spec skill\n"), (".github/workflows/pilot-status-on-merge.yml", self.OLD_ACTION),
                          ("scripts/pilot.py", "# old pilot.py\n")):
            path = self.src / rel
            current[rel] = path.read_bytes() if path.exists() else None
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git(self.src, "add", "-A")
        self.git(self.src, "commit", "-qm", "old")
        for rel, data in current.items():
            path = self.src / rel
            if data is None:
                path.unlink()
            else:
                path.write_bytes(data)
        for gone in (".claude/skills/pilot-spec", ".github"):
            shutil.rmtree(self.src / gone, ignore_errors=True)
        self.git(self.src, "add", "-A")
        self.git(self.src, "commit", "-qm", "new")
        self.make_project()

    def write(self, rel, text):
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def make_project(self):
        legacy = json.loads((self.ROOT / "assets/templates/pilot-legacy-blocks.json").read_text())
        self.write(".pilot/state.json", json.dumps({
            "pilotInitialized": True, "pilotVersion": "5.3.0", "projectName": "x", "language": "fr", "modules": {"wiki": False, "architecture": False, "dashboard": False, "design": False, "proto": False},
            "lastLabelsSyncAt": "a", "dashboardHash": "h", "dashboardSyncedAt": "t", "workflow": {"profile": "lean"}, "apps": [{"name": "api"}], "archInitialized": True,
            "commands": {"test": "pytest"}}))
        self.write(".pilot/pilot.py", "# old pilot.py\n")
        self.write(".pilot/pilot-process.md", self.OLD_PROCESS)  # a version PILOT shipped: safe to update
        self.write(".pilot/pilot-task-gone.md", "gone\n")  # shipped once, removed since: deleted
        self.write(".pilot/pilot-task-mine.md", "my own task doc\n")  # never shipped: kept
        self.write(".claude/skills/pilot-spec/SKILL.md", "old spec skill\n")
        self.write(".claude/skills/pilot-help/SKILL.md", "edited by the project\n")  # an upstream file the project edited: kept
        self.write(".github/workflows/pilot-status-on-merge.yml", self.OLD_ACTION)
        self.write("CLAUDE.md", "# P\n\n<!-- PILOT:INTRO:START -->\nold intro\n<!-- PILOT:INTRO:END -->\n\n<!-- PILOT:ARCHITECTURE:START -->\n"
                   + legacy["ARCHITECTURE"]["claude"][0] + "\n<!-- PILOT:ARCHITECTURE:END -->\n\n<!-- PILOT:COMMANDS:START -->\nnpm test, my own commands\n"
                   "<!-- PILOT:COMMANDS:END -->\n\nmy prose\n")
        self.write("README.md", "# P\n\nno markers here\n")

    def snapshot(self):
        return {str(p.relative_to(self.project)): p.read_bytes() for p in sorted(self.project.rglob("*")) if p.is_file()}

    def run_cli(self, *extra, script=None):
        out = subprocess.run([sys.executable, str(script or self.src / "scripts/pilot.py"), "bootstrap", "--project", str(self.project), *extra],
                             capture_output=True, text=True, cwd=self.project)
        return out.returncode, json.loads(out.stdout.strip().splitlines()[-1])

    def test_a_dry_run_reports_and_changes_nothing(self):
        before = self.snapshot()
        code, got = self.run_cli("--dry-run")
        self.assertEqual((code, got["ok"], got["dry_run"]), (0, True, True))
        self.assertEqual(self.snapshot(), before)
        self.assertIn(".pilot/pilot-task-gone.md", [d["path"] for d in got["files"]["delete"]])
        self.assertIn(".github/workflows/pilot-status-on-merge.yml", [d["path"] for d in got["files"]["delete"]])
        self.assertEqual(got["version"]["from"], "5.3.0")

    def test_files_state_and_blocks_are_migrated_and_what_the_project_edited_is_kept(self):
        code, got = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual((self.project / ".pilot/pilot.py").read_bytes(), (self.src / "scripts/pilot.py").read_bytes())
        for rel in (".pilot/pilot_checks.py", ".pilot/formats.json", ".pilot/workflows/_patterns.json", ".pilot/workflows/build.json", ".claude/skills/pilot-update/SKILL.md"):
            self.assertTrue((self.project / rel).is_file(), rel)
        self.assertEqual((self.project / ".pilot/pilot-process.md").read_bytes(), (self.src / "assets/docs/pilot-process.md").read_bytes())
        for gone in (".pilot/pilot-task-gone.md", ".claude/skills/pilot-spec", ".github/workflows/pilot-status-on-merge.yml"):
            self.assertFalse((self.project / gone).exists(), gone)
        self.assertEqual((self.project / ".claude/skills/pilot-help/SKILL.md").read_text(), "edited by the project\n")
        self.assertEqual((self.project / ".pilot/pilot-task-mine.md").read_text(), "my own task doc\n")
        self.assertEqual(sorted(k["path"] for k in got["files"]["keep"]), [".claude/skills/pilot-help/SKILL.md", ".pilot/pilot-task-mine.md"])
        self.assertTrue(any("pilot-help" in t for t in got["todo"]))
        self.assertEqual(got["replaced_by"]["pilot-spec"], "/pilot-plan")
        state = json.loads((self.project / ".pilot/state.json").read_text())
        self.assertEqual(state["pilotVersion"], (self.src / "VERSION").read_text().strip())
        self.assertEqual(sorted(state), ["commands", "language", "modules", "pilotInitialized", "pilotVersion", "projectName"])
        self.assertEqual(got["state"]["removed_keys"]["apps"], [{"name": "api"}])  # reported before it is dropped
        claude = (self.project / "CLAUDE.md").read_text()
        self.assertNotIn("old intro", claude)
        self.assertEqual(claude.count("PILOT:INTRO:START"), 1)
        self.assertIn("npm test, my own commands", claude)  # the project's own COMMANDS text stays
        arch = (self.src / "assets/templates/pilot-architecture-claude.md.tmpl").read_text().strip()
        self.assertIn(arch, claude)  # an old pointer is replaced
        self.assertIn("my prose", claude)
        by = {(b["file"], b["block"]): b["action"] for b in got["blocks"]}
        self.assertEqual((by["CLAUDE.md", "INTRO"], by["CLAUDE.md", "ARCHITECTURE"], by["CLAUDE.md", "COMMANDS"], by["README.md", "INTRO"]),
                         ("replaced", "replaced", "kept", "no-marker"))
        self.assertIn(".pilot/__pycache__/", (self.project / ".gitignore").read_text())
        self.assertFalse(got["steps"]["labels_migrate"]["ran"])  # no GitHub here: said, not a traceback
        self.assertTrue(any("labels" in t for t in got["todo"]))

    def test_the_doctor_notes_keep_their_detail_which_names_the_action(self):
        sys.path.insert(0, str(self.src / "scripts"))
        self.addCleanup(sys.path.remove, str(self.src / "scripts"))
        import pilot_bootstrap
        note = {"name": "express-runs-obsolete", "detail": "1 run (does not fail): #2; end each with `pilot.py run end <n> --result abandoned`"}
        real = pilot_bootstrap.call
        fake = lambda src, project, repo, *args: ({"ran": True, "ok": True, "failed": [], "notes": [note]} if args == ("doctor",) else real(src, project, repo, *args))
        with unittest.mock.patch.object(pilot_bootstrap, "call", fake):
            got = pilot_bootstrap.bootstrap(str(self.project), False, False, None, pilot.STATE_KEYS + pilot.CONFIG_KEYS)
        self.assertEqual(got["steps"]["doctor"]["notes"], [note])
        self.assertIn("run end <n> --result abandoned", got["steps"]["doctor"]["notes"][0]["detail"])

    def test_a_state_with_unexpected_types_still_ends_in_a_json_report(self):
        for version, modules in ((5, None), (None, "wiki"), ([5], [])):
            self.make_project()
            state = json.loads((self.project / ".pilot/state.json").read_text())
            state.update(pilotVersion=version, modules=modules, repo=7)
            self.write(".pilot/state.json", json.dumps(state))
            code, got = self.run_cli()
            self.assertEqual((code, got["ok"]), (0, True), got)
            self.assertEqual(got["version"]["to"], (self.src / "VERSION").read_text().strip())
            self.assertEqual(json.loads((self.project / ".pilot/state.json").read_text())["pilotVersion"], got["version"]["to"])
            self.assertIsInstance(json.loads((self.project / ".pilot/state.json").read_text())["modules"], dict)

    def test_a_second_run_changes_nothing(self):
        self.run_cli()
        after_first = self.snapshot()
        code, got = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), after_first)
        self.assertEqual([len(got["files"][k]) for k in ("add", "update", "delete")], [0, 0, 0])
        self.assertFalse(got["state"]["changed"])
        self.assertNotIn("replaced", [b["action"] for b in got["blocks"]])

    def test_without_the_clones_history_an_edit_cannot_be_told_from_an_old_version(self):
        shutil.rmtree(self.src / ".git")
        before = self.snapshot()
        code, got = self.run_cli()
        self.assertEqual((code, got["reason"]), (1, "history-unavailable"))
        self.assertEqual(self.snapshot(), before)  # refused before any write
        code, got = self.run_cli("--force")
        self.assertEqual(code, 0)
        self.assertEqual((self.project / ".claude/skills/pilot-help/SKILL.md").read_bytes(), (self.src / ".claude/skills/pilot-help/SKILL.md").read_bytes())

    def test_it_refuses_a_project_without_pilot_and_a_run_from_a_project(self):
        (self.project / ".pilot/state.json").write_text("{}")
        self.assertEqual(self.run_cli("--dry-run")[1]["reason"], "not-initialized")
        self.make_project()
        self.run_cli()
        code, got = self.run_cli(script=self.project / ".pilot/pilot.py")  # the project's own copy has no clone around it
        self.assertEqual((code, got["reason"]), (1, "run-from-clone"))

    def test_a_pilot_py_copied_alone_says_what_to_run(self):
        alone = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, alone, True)
        shutil.copy(self.ROOT / "scripts/pilot.py", alone / "pilot.py")
        for argv in (["doctor"], ["labels", "migrate"], ["--help"]):
            out = subprocess.run([sys.executable, str(alone / "pilot.py"), *argv], capture_output=True, text=True)
            got = json.loads(out.stdout)
            self.assertEqual((out.returncode, got["reason"]), (1, "companions-missing"))
            self.assertEqual(got["missing"], ["pilot_checks.py", "formats.json", "workflows/"])
            self.assertIn("pilot.py\" bootstrap --project .", got["command"])
            self.assertNotIn("Traceback", out.stderr)

    def test_legacy_block_texts_are_old_ones_and_never_the_current_snippet(self):
        legacy = json.loads((self.ROOT / "assets/templates/pilot-legacy-blocks.json").read_text())
        for name, audiences in legacy.items():
            for audience, texts in audiences.items():
                current = " ".join((self.ROOT / f"assets/templates/pilot-{name.lower()}-{audience}.md.tmpl").read_text().split())
                self.assertTrue(texts)
                self.assertNotIn(current, texts)
                self.assertTrue(all(t == " ".join(t.split()) and not t.startswith("{{") for t in texts))

    def test_a_ticket_moved_to_reviewing_or_an_old_e2e_ticket_is_flagged(self):
        m, gh = machine([issue(1, ["status:review-ready", "type:feature", "level:task"]), issue(2, ["status:dev-ready", "type:e2e", "level:task"]),
                         issue(3, ["status:changes-requested", "type:feature", "level:task"], assignees=["bot"])])
        got = m.migrate_labels()
        codes = sorted((a["issue"], a["code"]) for a in got["attention"])
        self.assertEqual(codes, [(1, "reviewing-no-run"), (2, "e2e-superseded"), (3, "no-reclaim")])  # the third keeps its own code only
        self.assertIn("reconcile", next(a["do"] for a in got["attention"] if a["issue"] == 1))
        legacy = {l["issue"] for l in got["legacy"]}
        self.assertEqual(legacy, {2, 3})  # the reviewing one waits for `reconcile`, it is not shelved
        m.migrate_labels(apply=True)
        self.assertNotIn("legacy", names(gh.store[1]))
        self.assertIn("legacy", names(gh.store[2]))
        self.assertIn("type:tech", names(gh.store[2]))
