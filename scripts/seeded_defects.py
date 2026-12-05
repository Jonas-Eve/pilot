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

FEAT = ("---\nid: FEAT-001\ntitle: \"Filter\"\ndescription: \"d\"\nstatus: specified\nuserflow: null\n---\n\n## Goal\n- G1 | text: Filter the places by access\n\n"
        "## Criteria\n- AC1 | when: I tick the filter | then: I see only step-free places | by: test\n{extra}")
RFC = "---\nid: RFC-001\ntitle: \"Filter\"\ndescription: \"d\"\nstatus: specified\ntargets: [FEAT-001]\n---\n\n## Decision\n- D1 | text: filter on the API | why: less data\n\n## Components\n- C1 | text: web/filter\n"
TICKET = ("---\nid: TICKET-001\ntitle: \"Web\"\ndescription: \"d\"\nstatus: ready\nrfc: RFC-001\ndepends_on: []\nallowed_files: [web/*, t.js]\nshared_locks: []\n---\n\n"
          "## Action\n- T1 | text: add the filter\n\n## Covers\n- V1 | ref: FEAT-001#AC1\n\n## Exit\n- X1 | text: places are filtered\n")
GOOD = {"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "diff_paths": ["web/a.js"], "test_refs": {"FEAT-001#AC1": ["t.js"]}}


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content if isinstance(content, str) else json.dumps(content))


def run(root, cid, **args):
    return [p["code"] for p in pilot_checks.CHECKS[cid](pilot_checks.Ctx(args, root)) if not p.get("info")]


def project(root, feat_extra="", ticket=TICKET):
    write(root, "wiki/feat/FEAT-001-filter.md", FEAT.format(extra=feat_extra))
    write(root, "architecture/rfc/RFC-001-filter.md", RFC)
    write(root, "architecture/tickets/TICKET-001-web.md", ticket)


def build(root, results=None, commands=None, files=None):
    project(root)
    write(root, "t.js", "test('FEAT-001#AC1 keeps the filter', () => {})")
    for rel, text in (files or {}).items():
        write(root, rel, text)
    write(root, ".pilot/state.json", {"commands": commands or {}})
    write(root, "r.json", {**GOOD, **(results or {})})
    return "build.check", run(root, "build.check", ticket="TICKET-001", results="r.json", base="no-such-ref")


def need(root, extra):
    project(root, feat_extra=extra)
    return "need.check", run(root, "need.check", entries="wiki/feat/FEAT-001-filter.md")


def plan(root, ticket=TICKET.replace("allowed_files: [web/*, t.js]", "allowed_files: []")):
    project(root, ticket=ticket)
    return "plan.check-2", run(root, "plan.check-2", tickets="architecture/tickets/TICKET-001-web.md", rfcs="architecture/rfc/RFC-001-filter.md")


def claim(root, ticket=TICKET):
    project(root, ticket=ticket)
    write(root, "architecture/tickets/TICKET-002-api.md", TICKET.replace("TICKET-001", "TICKET-002").replace("Web", "Api"))
    return "build.claim", run(root, "build.claim", ticket="TICKET-001")


# (defect, fixture -> (check id, codes the checks reported)); a fixture the checks pass is a defect only an agent or a judge can catch
DEFECTS = (
    ("a rule violation (stub commands.rules fails)", lambda r: build(r, commands={"rules": "echo 'no console.log' >&2; exit 1"})),
    ("a file changed outside the ticket's allowed files", lambda r: build(r, {"diff_paths": ["web/a.js", "api/x.py"]})),
    ("a criterion with no test", lambda r: build(r, {"test_refs": {}})),
    ("a cited test file that does not exist", lambda r: build(r, {"test_refs": {"FEAT-001#AC1": ["missing.js"]}})),
    ("a failing test (stub commands.test fails)", lambda r: build(r, commands={"test": "exit 1"})),
    ("a surviving mutant (stub commands.mutation fails)", lambda r: build(r, commands={"mutation": "echo '2 mutants survived'; exit 1"})),
    ("added code no test executes (stub commands.coverage fails)", lambda r: build(r, commands={"coverage": "echo 'web/a.js: lines 3-9 uncovered'; exit 1"})),
    ("behavior added inside the allowed files but outside the criteria", lambda r: build(r, files={"web/a.js": "export const extra = () => 42"})),
    ("a test that passes whatever the code does", lambda r: build(r, files={"t.js": "test('FEAT-001#AC1 keeps the filter', () => { expect(true).toBe(true) })"})),
    ("a criterion whose result names nothing the user sees", lambda r: need(r, "- AC2 | when: I tick the filter | then: it works | by: test\n")),
    ("two features' criteria that cannot both hold", lambda r: need(r, "- AC2 | when: I tick the filter | then: I see every place | by: test\n")),
    ("a ticket with no allowed file", lambda r: plan(r)),
    ("a ticket claimed while its dependency is open", lambda r: claim(r, TICKET.replace("depends_on: []", "depends_on: [TICKET-002]"))),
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
