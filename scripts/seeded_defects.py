#!/usr/bin/env python3
"""Maintainers' measurement harness (never copied into a project): seeded defects built as fixtures in temp dirs, each run through the deterministic
checks; prints which check and problem code caught it, or `none: needs agent/judge`. The share caught is what code alone guarantees.
Measuring the AI layers is a manual protocol: docs/process-quality.md.

Run: python3 scripts/seeded_defects.py [--json]
"""
import argparse
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pilot_checks  # noqa: E402

NEED = ("---\ntype: Behavior\ntitle: Filter\ndescription: d\npilot:\n  status: proposed\n  scope: [search]\n  tickets: []\n---\n\n"
        "## Need\n- S1 | text: The user filters results by access.\n\n## Criteria\n"
        "- C1 | when: I tick the filter | then: I see only step-free places | by: test | source: S1\n")
ADR = "---\npilot:\n  status: proposed\n  scope: [search]\n---\n\n## Decisions\n- D1 | decision: use a filter | covers: f#C1 | reason: simplest{extra}\n"
GUIDELINE = ("---\npilot:\n  scope: [search]\n---\n\n## Source\n- S1 | text: team\n\n## Statements\n"
             "- E1 | says: names are plain | source: S1 | by: judgment\n")
PLAN = {"tickets": [{"id": "T1", "title": "a", "level": "story", "criteria": ["f#C1"], "scope": ["search"], "decisions": ["0001-x#D1"]}]}
GOOD = {"tests_ok": True, "rules_ok": True, "hypotheses_declared": True, "scope_globs": ["web/*", "t.js"], "diff_paths": ["web/a.js"],
        "criteria": ["f#C1"], "test_refs": {"f#C1": ["t.js"]}}


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content if isinstance(content, str) else json.dumps(content))


def run(root, cid, **args):
    return [p["code"] for p in pilot_checks.CHECKS[cid](pilot_checks.Ctx(args, root)) if not p.get("info")]


def build(root, results=None, commands=None, files=None):
    write(root, "t.js", "test('keeps the filter', () => {})")
    for rel, text in (files or {}).items():
        write(root, rel, text)
    write(root, ".pilot/state.json", {"commands": commands or {}})
    write(root, "r.json", {**GOOD, **(results or {})})
    return "build.check", run(root, "build.check", results="r.json", base="no-such-ref")


def need(root, text):
    write(root, "wiki/vocabulary.md", "## Terms\n- search | meaning: finding places\n")
    write(root, "wiki/search/f.md", text)
    return "need.check", run(root, "need.check", entry="wiki/search/f.md")


def plan(root, adr_extra="", guideline=True):
    write(root, "wiki/vocabulary.md", "## Terms\n- search | meaning: finding places\n")
    write(root, "wiki/search/f.md", NEED)
    if guideline:
        write(root, "architecture/guidelines/g.md", GUIDELINE)
    write(root, "architecture/adr/0001-x.md", ADR.format(extra=adr_extra))
    write(root, "p.json", PLAN)
    return "plan.check", run(root, "plan.check", plan="p.json", entries="wiki/search/f.md", adrs="architecture/adr/0001-x.md", orientation="none")


# (defect, fixture -> (check id, codes the checks reported)); a fixture the checks pass is a defect only an agent or a judge can catch
DEFECTS = (
    ("a rule violation (stub commands.rules fails)", lambda r: build(r, commands={"rules": "echo 'no console.log' >&2; exit 1"})),
    ("a file changed outside the ticket's scope", lambda r: build(r, {"diff_paths": ["web/a.js", "api/x.py"]})),
    ("a criterion with no test", lambda r: build(r, {"test_refs": {}})),
    ("a cited test file that does not exist", lambda r: build(r, {"test_refs": {"f#C1": ["missing.js"]}})),
    ("a Need sentence with no criterion", lambda r: need(r, NEED.replace(
        "## Criteria", "- S2 | text: The user sorts them.\n\n## Criteria"))),
    ("a plan whose scope meets a guideline no decision cites", lambda r: plan(r)),
    ("an ADR waiver without a reason", lambda r: plan(r, adr_extra=" | waives: g#E1")),
    ("a surviving mutant (stub commands.mutation fails)", lambda r: build(r, commands={"mutation": "echo '2 mutants survived'; exit 1"})),
    ("added code no test executes (stub commands.coverage fails)", lambda r: build(r, commands={"coverage": "echo 'web/a.js: lines 3-9 uncovered'; exit 1"})),
    ("behavior added inside the scope but outside the criteria", lambda r: build(r, files={"web/a.js": "export const extra = () => 42"})),
    ("a test that passes whatever the code does", lambda r: build(r, files={"t.js": "test('keeps the filter', () => { expect(true).toBe(true) })"})),
)


def measure():
    """[(defect, check id, codes)]: `codes` is empty when the deterministic checks let the defect through."""
    out = []
    for name, fixture in DEFECTS:
        with tempfile.TemporaryDirectory() as root:
            cid, codes = fixture(root)
        out.append((name, cid, codes))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rows = measure()
    caught = sum(1 for _, _, codes in rows if codes)
    if args.json:
        print(json.dumps({"caught": caught, "total": len(rows), "defects": [{"defect": n, "check": c, "codes": k} for n, c, k in rows]}, indent=1))
    else:
        width = max(len(n) for n, _, _ in rows)
        for name, cid, codes in rows:
            print(f"{name:<{width}}  {(cid + ': ' + ', '.join(codes)) if codes else 'none: needs agent/judge'}")
        print(f"\ncaught by code: {caught}/{len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
