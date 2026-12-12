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

CAP = """---
id: filter
title: Filter
description: d
kind: capability
personas: [P1]
---
## Purpose
Filter the places by access.

## Requirements

### Requirement: R1 Step-free filter
The system SHALL show only step-free places when the filter is ticked.

#### Scenario: R1.1 Ticked
- **WHEN** I tick the filter
- **THEN** I see only step-free places
- **BY** test
"""
CHANGE = "---\nid: CHG-001\nstatus: draft\ntargets: [filter]\n---\n## Intent\nSort the places.\n"
DELTA = """## ADDED Requirements

### Requirement: R2 Sort
The system SHALL sort the places by distance.

#### Scenario: R2.1 Sorted
- **WHEN** I sort
- **THEN** the nearest place comes first
{extra}- **BY** test
"""
PLAN = """---
id: CHG-001
kind: functional
title: Sort
description: d
---
## Technical Decisions
### D1 Sort on the API
- why: less data
## Tickets
### TCK-01 Web
- layer: web
- kind: code
- covers: filter#R2.1
- decisions: D1
- depends_on: {deps}
- allowed_paths: {paths}
- check: true
- do:
  - add the sort
- exit:
  - places are sorted
### TCK-02 Api
- layer: api
- kind: code
- covers: filter#R2
- depends_on:
- allowed_paths: api/**
- check: true
- do:
  - add the endpoint
- exit:
  - the endpoint answers
"""
GOOD = {"tests_ok": True, "rules_ok": True, "assumptions_declared": True, "diff_paths": ["web/a.js"], "test_refs": {"filter#R2.1": ["t.js"]}}


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content if isinstance(content, str) else json.dumps(content))


def run(root, cid, **args):
    return [p["code"] for p in pilot_checks.CHECKS[cid](pilot_checks.Ctx(args, root)) if not p.get("info")]


def project(root, extra="", deps="", paths="web/**, t.js"):
    write(root, "wiki/filter.md", CAP)
    write(root, "wiki/personas.md", "---\nid: personas\ntitle: P\ndescription: d\n---\n## Personas\n\n### Persona: P1 Someone\n- **ROLE** r\n- **CONSTRAINTS** c\n- **FRICTIONS** f\n")
    write(root, "architecture/OVERVIEW.md", "---\nid: OVERVIEW\ntitle: O\ndescription: d\n---\n## Apps\n### App: web\n- purpose: p\n- stack: s\n- path: web\n### App: api\n- purpose: p\n- stack: s\n- path: api\n")
    write(root, "changes/CHG-001/change.md", CHANGE)
    write(root, "changes/CHG-001/specs/filter.md", DELTA.format(extra=extra))
    write(root, "changes/CHG-001/plan.md", PLAN.format(deps=deps, paths=paths))


def build(root, results=None, commands=None, files=None):
    project(root)
    write(root, "t.js", "test('filter#R2.1 sorts the places', () => {})")
    for rel, text in (files or {}).items():
        write(root, rel, text)
    write(root, ".pilot/state.json", {"commands": commands or {}})
    write(root, "r.json", {**GOOD, **(results or {})})
    return "ticket.check", run(root, "ticket.check", ticket="CHG-001/TCK-01", results="r.json", base="no-such-ref")


def need(root, extra):
    project(root, extra=extra)
    return "need.check", run(root, "need.check", change="CHG-001")


def plan(root, **kw):
    project(root, **kw)
    return "build.plan-check", run(root, "build.plan-check", change="CHG-001")


def claim(root, deps):
    project(root, deps=deps)
    return "ticket.deps-merged", [p["code"] for p in pilot_checks.CONDITIONS["ticket.deps-merged"](pilot_checks.Ctx({"ticket": "CHG-001/TCK-01", "change": "CHG-001"}, root))]


# (defect, fixture -> (check id, codes the checks reported)); a fixture the checks pass is a defect only an agent or a judge can catch
DEFECTS = (
    ("a rule violation (stub commands.rules fails)", lambda r: build(r, commands={"rules": "echo 'no console.log' >&2; exit 1"})),
    ("a file changed outside the ticket's allowed paths", lambda r: build(r, {"diff_paths": ["web/a.js", "api/x.py"]})),
    ("a scenario with no test", lambda r: build(r, {"test_refs": {}})),
    ("a cited test file that does not exist", lambda r: build(r, {"test_refs": {"filter#R2.1": ["missing.js"]}})),
    ("a failing test (stub commands.test fails)", lambda r: build(r, commands={"test": "exit 1"})),
    ("a surviving mutant (stub commands.mutation fails)", lambda r: build(r, commands={"mutation": "echo '2 mutants survived'; exit 1"})),
    ("added code no test executes (stub commands.coverage fails)", lambda r: build(r, commands={"coverage": "echo 'web/a.js: lines 3-9 uncovered'; exit 1"})),
    ("behavior added inside the allowed paths but outside the scenarios", lambda r: build(r, files={"web/a.js": "export const extra = () => 42"})),
    ("a test that passes whatever the code does", lambda r: build(r, files={"t.js": "test('filter#R2.1 sorts the places', () => { expect(true).toBe(true) })"})),
    ("a scenario whose result names nothing the user sees", lambda r: need(r, "- **THEN** it works\n")),
    ("two scenarios that cannot both hold", lambda r: need(r, "- **THEN** I see every place\n")),
    ("a ticket with no allowed path", lambda r: plan(r, paths="")),
    ("a ticket whose dependency is open", lambda r: claim(r, "TCK-02")),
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
