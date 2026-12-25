#!/usr/bin/env python3
"""Offline tests for the v14 spec grammar of scripts/pilot_lib/checks/. Run: python3 -m unittest scripts/test_spec.py"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from pilot_lib import checks as pc  # noqa: E402

CAP = """---
id: recherche
title: Search
description: Find a journey
kind: capability
personas: [P1]
---
## Purpose
Let a traveller find a journey.

## Requirements

### Requirement: R1 Accessibility filter
The system SHALL offer a "step-free" filter on the results.

#### Scenario: R1.1 Active filter
- **GIVEN** a search with 8 journeys, 3 of them step-free
- **WHEN** the traveller ticks "step-free"
- **THEN** only the 3 step-free journeys remain
- **AND** the count reads 3
- **BY** e2e

### Requirement: R2 Sort by duration
The system MUST sort by duration on request.

#### Scenario: R2.1 Sorted
- **WHEN** the traveller sorts by duration
- **THEN** the shortest journey comes first
- **BY** test
"""

PERSONAS = """---
id: personas
title: Personas
description: who
---
## Personas

### Persona: P1 Wheelchair user
- **ROLE** travels alone
- **CONSTRAINTS** needs lifts
- **FRICTIONS** broken lifts
"""

DELTA = """## ADDED Requirements

### Requirement: R3 Price filter
The system SHALL filter by price.

#### Scenario: R3.1 Cheap
- **WHEN** the traveller sets a ceiling
- **THEN** only cheaper journeys remain
- **BY** test

## MODIFIED Requirements

### Requirement: R2 Sort by duration
The system MUST sort by duration or price on request.

#### Scenario: R2.1 Sorted
- **WHEN** the traveller sorts by price
- **THEN** the cheapest journey comes first
- **BY** test

## REMOVED Requirements

### Requirement: R1 Accessibility filter
- **REASON** replaced by R3
"""


def codes(problems):
    return sorted({p["code"] for p in problems})


class ParserTests(unittest.TestCase):
    def test_blocks_bullets_and_ids(self):
        doc = pc.parse_spec(CAP)
        self.assertEqual(doc["front"]["id"], "recherche")
        reqs = pc.wiki_requirements(doc)
        self.assertEqual(list(reqs), ["R1", "R2"])
        self.assertEqual(reqs["R1"]["name"], "Accessibility filter")
        scenario = reqs["R1"]["children"][0]
        self.assertEqual(scenario["id"], "R1.1")
        self.assertEqual([k for k, _ in pc.scenario_lines(scenario)], ["GIVEN", "WHEN", "THEN", "AND", "BY"])

    def test_lowercase_bullets_with_nested_items(self):
        doc = pc.parse_spec("## Tickets\n### TCK-01 Title\n- layer: api\n- depends_on:\n- do:\n  - one\n  - two\n")
        t = pc.plan_tickets(doc)[0]
        self.assertEqual((t["layer"], t["depends_on"], t["do"]), ("api", [], ["one", "two"]))

    def test_fingerprint_ignores_whitespace_and_base_line(self):
        a = pc.wiki_requirements(pc.parse_spec(CAP))["R2"]
        b = pc.wiki_requirements(pc.parse_spec(CAP.replace("The system MUST", "The   system\nMUST ")))["R2"]
        self.assertEqual(pc.fingerprint(a), pc.fingerprint(b))
        c = pc.wiki_requirements(pc.parse_spec(CAP.replace("### Requirement: R2 Sort by duration\n", "### Requirement: R2 Sort by duration\n- base: sha256:x\n")))["R2"]
        self.assertEqual(pc.fingerprint(a), pc.fingerprint(c))
        d = pc.wiki_requirements(pc.parse_spec(CAP.replace("shortest", "longest")))["R2"]
        self.assertNotEqual(pc.fingerprint(a), pc.fingerprint(d))


class CapabilityTests(unittest.TestCase):
    def check(self, text, **kw):
        return pc.capability_problems(pc.parse_spec(text), "recherche", **kw)

    def test_valid(self):
        self.assertEqual(self.check(CAP, personas={"P1"}), [])

    def test_requirement_checks(self):
        self.assertIn("requirement-without-shall", codes(self.check(CAP.replace("SHALL offer", "offers"))))
        self.assertIn("duplicate-requirement-id", codes(self.check(CAP.replace("R2 Sort", "R1 Sort"))))
        self.assertIn("bad-scenario-id", codes(self.check(CAP.replace("R2.1", "R9.1"))))
        self.assertIn("scenario-without-by", codes(self.check(CAP.replace("- **BY** test\n", ""))))
        self.assertIn("bad-by", codes(self.check(CAP.replace("**BY** test", "**BY** magic"))))
        self.assertIn("requirement-without-scenario", codes(self.check(CAP.split("#### Scenario: R2.1")[0])))

    def test_scenario_shape(self):
        self.assertIn("scenario-shape", codes(self.check(CAP.replace("- **WHEN** the traveller sorts by duration\n", ""))))
        self.assertIn("scenario-shape", codes(self.check(CAP.replace("- **THEN** the shortest journey comes first\n", ""))))
        swapped = CAP.replace("- **WHEN** the traveller sorts by duration\n- **THEN** the shortest journey comes first\n", "- **THEN** the shortest journey comes first\n- **WHEN** the traveller sorts by duration\n")
        self.assertIn("scenario-shape", codes(self.check(swapped)))
        two = CAP.replace("- **BY** test", "- **WHEN** again\n- **THEN** again\n- **BY** test")
        self.assertIn("scenario-several-when", codes(self.check(two)))

    def test_flow_may_chain_pairs(self):
        flow = CAP.replace("kind: capability", "kind: flow\ncapabilities: [recherche]").replace("- **BY** test", "- **WHEN** again\n- **THEN** again\n- **BY** test")
        self.assertEqual(self.check(flow, personas={"P1"}, capabilities={"recherche"}), [])
        self.assertIn("capability-not-found", codes(self.check(flow, personas={"P1"}, capabilities=set())))
        self.assertIn("flow-without-capabilities", codes(self.check(flow.replace("capabilities: [recherche]", ""), personas={"P1"})))

    def test_front_and_purpose(self):
        self.assertIn("id-not-file-name", codes(pc.capability_problems(pc.parse_spec(CAP), "other")))
        self.assertIn("missing-purpose", codes(self.check(CAP.replace("Let a traveller find a journey.", ""))))
        self.assertIn("missing-frontmatter", codes(self.check(CAP.replace("description: Find a journey\n", ""))))
        self.assertIn("bad-kind", codes(self.check(CAP.replace("kind: capability", "kind: thing"))))
        self.assertIn("persona-not-found", codes(self.check(CAP, personas=set())))

    def test_ambiguous_word(self):
        self.assertIn("ambiguous-word", codes(self.check(CAP.replace("shortest", "quickly the shortest"))))


class PersonaTests(unittest.TestCase):
    def test_valid_and_invalid(self):
        self.assertEqual(pc.persona_problems(pc.parse_spec(PERSONAS)), [])
        self.assertIn("missing-field", codes(pc.persona_problems(pc.parse_spec(PERSONAS.replace("- **FRICTIONS** broken lifts\n", "")))))
        self.assertIn("duplicate-persona-id", codes(pc.persona_problems(pc.parse_spec(PERSONAS + PERSONAS.split("## Personas")[1]))))


class DeltaTests(unittest.TestCase):
    wiki = pc.parse_spec(CAP)

    def test_valid_delta(self):
        self.assertEqual(pc.delta_problems(pc.parse_spec(DELTA), self.wiki), [])

    def test_a_result_that_names_nothing_is_refused_and_a_tautological_test_is_seen(self):
        vague = DELTA.replace("- **THEN** only cheaper journeys remain", "- **THEN** it works.")
        self.assertEqual(sorted(p["scenario"] for p in pc.delta_problems(pc.parse_spec(vague), self.wiki) if p["code"] == "generic-result"), ["R3.1"])
        self.assertNotIn("generic-result", codes(pc.delta_problems(pc.parse_spec(DELTA), self.wiki)))
        with tempfile.TemporaryDirectory() as root:
            pathlib.Path(root, "t.py").write_text("def test_a():\n    assert True\n\ndef test_b():\n    assert compute() == 3\n")
            pathlib.Path(root, "t.js").write_text("test('a', () => { expect(true).toBe(true) })\ntest('b', () => { expect(f()).toBe(3) })\nexpect(2).toBe(3)\n")
            self.assertEqual(pc.tautological_lines(root, "t.py"), [2])
            self.assertEqual(pc.tautological_lines(root, "t.js"), [1])
            self.assertEqual(pc.tautological_lines(root, "missing.py"), [])
            pathlib.Path(root, "c.py").write_text("# the handler must assert True\nx = 1  # assert True\nself.assertTrue(True)\n")
            pathlib.Path(root, "c.js").write_text("// we must assert true\nawait expect(true).toBe(true)\n")
            self.assertEqual(pc.tautological_lines(root, "c.py"), [3])  # a comment is not an assertion
            self.assertEqual(pc.tautological_lines(root, "c.js"), [2])

    def test_generic_scenario_is_refused_in_what_is_written_now(self):
        generic = DELTA.replace("#### Scenario: R3.1 Cheap\n- **WHEN** the traveller sets a ceiling", "#### Scenario: R3.1 The feature is used\n- **WHEN** the feature is used.")
        self.assertEqual(sorted(p["scenario"] for p in pc.delta_problems(pc.parse_spec(generic), self.wiki) if p["code"] == "generic-scenario"), ["R3.1"])
        self.assertIn("generic-scenario", codes(pc.delta_problems(pc.parse_spec(generic.replace("R3.1", "R2.1").replace("R3 Price", "R2 Price")), self.wiki)))  # MODIFIED too
        self.assertNotIn("generic-scenario", codes(pc.capability_problems(pc.parse_spec(CAP.replace("the traveller ticks", "the feature is used")))))  # what exists is left alone

    def test_judgment_needs_a_reason_in_a_delta_only(self):
        judged = DELTA.replace("#### Scenario: R3.1 Cheap\n- **WHEN** the traveller sets a ceiling\n- **THEN** only cheaper journeys remain\n- **BY** test", "#### Scenario: R3.1 Cheap\n- **WHEN** the traveller sets a ceiling\n- **THEN** only cheaper journeys remain\n- **BY** judgment")
        self.assertEqual([p["scenario"] for p in pc.delta_problems(pc.parse_spec(judged), self.wiki) if p["code"] == "by-without-reason"], ["R3.1"])
        reasoned = judged.replace("- **BY** judgment", "- **BY** judgment\n- **REASON** the order of the results is read by a person, no assertion states it")
        self.assertEqual(pc.delta_problems(pc.parse_spec(reasoned), self.wiki), [])
        self.assertEqual(pc.delta_problems(pc.parse_spec(judged.replace("- **BY** judgment", "- **BY** human")), self.wiki), [])
        self.assertNotIn("by-without-reason", codes(pc.capability_problems(pc.parse_spec(CAP.replace("- **BY** test", "- **BY** judgment")))))  # what exists is left alone

    def test_a_capability_may_not_grow_past_its_ceiling(self):
        limit = pc.spec_formats()["limits"]["wiki_entry_words"]
        filler = "Scenario text. " * 6
        big = DELTA.replace("- **THEN** only cheaper journeys remain", "- **THEN** " + ("word " * limit))
        self.assertIn("capability-too-long", codes(pc.delta_problems(pc.parse_spec(big), self.wiki)))
        long_wiki = pc.parse_spec(CAP.replace("- **THEN** the shortest journey comes first", "- **THEN** " + ("word " * (limit + 50))))
        small = DELTA.split("## REMOVED")[0]
        self.assertIn("capability-too-long", codes(pc.delta_problems(pc.parse_spec(small), long_wiki)))  # it grows
        shrink = "## MODIFIED Requirements\n\n### Requirement: R2 Sort by duration\nThe system MUST sort.\n\n#### Scenario: R2.1 Sorted\n- **WHEN** the traveller sorts\n- **THEN** the shortest first\n- **BY** test\n- **REASON** none\n"
        self.assertNotIn("capability-too-long", codes(pc.delta_problems(pc.parse_spec(shrink), long_wiki)))  # it shrinks: an old long entry stays valid

    def test_existence_rules(self):
        self.assertIn("added-id-exists", codes(pc.delta_problems(pc.parse_spec(DELTA.replace("R3 Price filter", "R2 Price filter").replace("R3.1", "R2.1")), self.wiki)))
        self.assertIn("requirement-not-found", codes(pc.delta_problems(pc.parse_spec(DELTA.replace("### Requirement: R1 Accessibility", "### Requirement: R7 Accessibility")), self.wiki)))
        self.assertIn("removed-without-reason", codes(pc.delta_problems(pc.parse_spec(DELTA.replace("- **REASON** replaced by R3\n", "")), self.wiki)))
        self.assertIn("empty-delta", codes(pc.delta_problems(pc.parse_spec("## Notes\nx\n"), self.wiki)))

    def test_new_capability_needs_front_and_purpose(self):
        new = "---\nid: favoris\ntitle: Fav\ndescription: d\nkind: capability\n---\n## Purpose\nKeep favourites.\n\n" + DELTA.split("## MODIFIED")[0]
        self.assertEqual(pc.delta_problems(pc.parse_spec(new), None), [])
        self.assertIn("missing-purpose", codes(pc.delta_problems(pc.parse_spec(new.replace("Keep favourites.", "")), None)))
        self.assertIn("capability-not-found", codes(pc.delta_problems(pc.parse_spec(DELTA), None)))

    def test_base_stamp_and_guard(self):
        stamped = pc.stamp_base(DELTA, self.wiki)
        self.assertEqual(stamped.count("- base: sha256:"), 2)
        self.assertEqual(pc.delta_problems(pc.parse_spec(stamped), self.wiki, require_base=True), [])
        self.assertIn("base-missing", codes(pc.delta_problems(pc.parse_spec(DELTA), self.wiki, require_base=True)))
        moved = pc.parse_spec(CAP.replace("shortest", "longest"))
        self.assertIn("base-changed", codes(pc.delta_problems(pc.parse_spec(stamped), moved, require_base=True)))
        self.assertEqual(pc.stamp_base(stamped, self.wiki), stamped)  # idempotent

    def test_apply_delta(self):
        stamped = pc.stamp_base(DELTA, self.wiki)
        text, problems = pc.apply_delta(CAP, stamped)
        self.assertEqual(problems, [])
        reqs = pc.wiki_requirements(pc.parse_spec(text))
        self.assertEqual(list(reqs), ["R2", "R3"])
        self.assertIn("sorts by price", text)
        self.assertNotIn("base:", text)
        self.assertEqual(pc.capability_problems(pc.parse_spec(text), "recherche", personas={"P1"}), [])

    def test_apply_refuses_a_moved_wiki(self):
        stamped = pc.stamp_base(DELTA, self.wiki)
        text, problems = pc.apply_delta(CAP.replace("shortest", "longest"), stamped)
        self.assertIn("base-changed", codes(problems))

    def test_apply_creates_a_new_capability(self):
        new = "---\nid: favoris\ntitle: Fav\ndescription: d\nkind: capability\n---\n## Purpose\nKeep favourites.\n\n" + DELTA.split("## MODIFIED")[0]
        text, problems = pc.apply_delta(None, new)
        self.assertEqual(problems, [])
        self.assertEqual(pc.capability_problems(pc.parse_spec(text), "favoris"), [])

    def test_persona_delta(self):
        delta = "## ADDED Personas\n\n### Persona: P2 Senior\n- **ROLE** r\n- **CONSTRAINTS** c\n- **FRICTIONS** f\n"
        text, problems = pc.apply_delta(PERSONAS, delta, kind="Persona")
        self.assertEqual(problems, [])
        self.assertEqual(list(pc.wiki_requirements(pc.parse_spec(text), "Persona")), ["P1", "P2"])

    def test_next_id_counts_open_deltas(self):
        self.assertEqual(pc.next_ids(self.wiki), "R3")
        self.assertEqual(pc.next_ids(self.wiki, [pc.parse_spec(DELTA)]), "R4")


PLAN = """---
id: CHG-012
title: Price filter
description: filter journeys by price
---
## Technical Decisions
### D1 Filter on the server side
Prose.
- why: one source of truth
## Tickets
### TCK-01 Price filter in the API
- layer: api
- kind: code
- covers: recherche#R3
- decisions: D1
- depends_on:
- allowed_paths: src/api/**
- context: architecture/guidelines/api.md
- check: pnpm test
- do:
  - add the filter
- exit:
  - the filter is applied
### TCK-02 End to end
- layer: web
- kind: e2e
- covers: recherche#R3.1
- depends_on: TCK-01
- allowed_paths: tests/e2e/**
- check: pnpm e2e
- do:
  - write the test
- exit:
  - the test passes
"""
DELTA_E2E = DELTA.split("## MODIFIED")[0].replace("**BY** test", "**BY** e2e")
CHANGE = "---\nid: CHG-012\nstatus: approved\n---\n## Intent\nFilter by price.\n"


class PersonaFrontmatterTests(unittest.TestCase):
    def test_a_personas_file_needs_id_title_and_description(self):
        text = "---\nid: personas\ntitle: P\n---\n## Personas\n\n### Persona: P1 Someone\n- **ROLE** r\n- **CONSTRAINTS** c\n- **FRICTIONS** f\n"
        self.assertEqual([(p["code"], p["key"]) for p in pc.persona_problems(pc.parse_spec(text))], [("missing-frontmatter", "description")])


class ChangeTests(unittest.TestCase):
    wiki = {"recherche": pc.parse_spec(CAP)}

    def test_valid_change(self):
        specs = {"recherche": pc.parse_spec(pc.stamp_base(DELTA, self.wiki["recherche"]))}
        self.assertEqual(pc.change_problems(pc.parse_spec(CHANGE), "CHG-012", specs, self.wiki), [])

    def test_spec_file_rules(self):
        change = pc.parse_spec(CHANGE)
        self.assertIn("change-without-delta", codes(pc.change_problems(change, "CHG-012", {}, self.wiki)))
        self.assertIn("id-not-folder", codes(pc.change_problems(change, "CHG-013", {"recherche": pc.parse_spec(DELTA)}, self.wiki)))
        self.assertIn("bad-status", codes(pc.change_problems(pc.parse_spec(CHANGE.replace("approved", "merged")), "CHG-012", {"recherche": pc.parse_spec(DELTA)}, self.wiki)))
        self.assertIn("missing-intent", codes(pc.change_problems(pc.parse_spec(CHANGE.replace("Filter by price.", "")), "CHG-012", {"recherche": pc.parse_spec(DELTA)}, self.wiki)))

    def test_what_a_change_touches_is_what_its_folder_holds(self):
        change = pc.parse_spec(CHANGE)
        self.assertEqual(codes(pc.change_problems(change, "CHG-012", {}, self.wiki, ["VISION.md"])), [])  # the vision alone is a delta
        self.assertEqual(codes(pc.change_problems(change, "CHG-012", {"recherche": pc.parse_spec(DELTA)}, self.wiki, ["VISION.md"])), [])


class PlanTests(unittest.TestCase):
    wiki = {"recherche": pc.parse_spec(CAP)}
    deltas = {"recherche": pc.parse_spec(DELTA_E2E)}
    change = pc.parse_spec(CHANGE)

    def check(self, text=PLAN, **kw):
        kw.setdefault("deltas", self.deltas)
        kw.setdefault("change", self.change)
        return pc.plan_problems(pc.parse_spec(text), "CHG-012", wiki=self.wiki, **kw)

    def test_valid_plan(self):
        self.assertEqual(self.check(), [])

    def test_ticket_fields(self):
        for needle, code in (("- check: pnpm test\n", "ticket-without-check"), ("- allowed_paths: src/api/**\n", "ticket-without-paths"), ("- layer: api\n", "ticket-without-layer"),
                             ("- do:\n  - add the filter\n", "ticket-without-do"), ("- exit:\n  - the filter is applied\n", "ticket-without-exit")):
            self.assertIn(code, codes(self.check(PLAN.replace(needle, "", 1))), code)
        self.assertIn("ambiguous-word", codes(self.check(PLAN.replace("the filter is applied", "the filter is applied quickly"))))
        self.assertIn("unknown-dependency", codes(self.check(PLAN.replace("depends_on: TCK-01", "depends_on: TCK-09"))))
        self.assertIn("dependency-cycle", codes(self.check(PLAN.replace("- depends_on:\n- allowed_paths: src", "- depends_on: TCK-02\n- allowed_paths: src"))))
        self.assertIn("bad-ticket-kind", codes(self.check(PLAN.replace("kind: code", "kind: magic"))))

    def test_decisions(self):
        self.assertIn("decision-without-why", codes(self.check(PLAN.replace("- why: one source of truth\n", ""))))
        self.assertIn("decision-not-implemented", codes(self.check(PLAN.replace("- decisions: D1\n", ""))))
        self.assertIn("unknown-decision", codes(self.check(PLAN.replace("decisions: D1", "decisions: D4"))))

    def test_coverage(self):
        self.assertIn("scenario-not-covered", codes(self.check(PLAN.replace("covers: recherche#R3\n", "covers: recherche#R2\n").replace("covers: recherche#R3.1", "covers: recherche#R2.1"))))
        self.assertIn("unknown-ref", codes(self.check(PLAN.replace("covers: recherche#R3\n", "covers: recherche#R9\n"))))
        self.assertIn("unknown-ref", codes(self.check(PLAN.replace("covers: recherche#R3\n", "covers: nope#R1\n"))))

    def test_e2e_ticket(self):
        self.assertIn("e2e-ticket-count", codes(self.check(PLAN.replace("kind: e2e", "kind: code"))))
        self.assertIn("e2e-not-last", codes(self.check(PLAN.replace("- depends_on: TCK-01\n- allowed_paths: tests", "- depends_on:\n- allowed_paths: tests"))))
        self.assertIn("e2e-not-covered", codes(self.check(PLAN.replace("covers: recherche#R3.1", "covers: recherche#R2.1"))))
        no_e2e = {"recherche": pc.parse_spec(DELTA.split("## MODIFIED")[0])}
        self.assertIn("e2e-ticket-without-scenario", codes(self.check(deltas=no_e2e)))
        solo = PLAN.split("### TCK-02")[0]
        self.assertEqual(self.check(solo, deltas=no_e2e), [])

    def test_parallel_disjointness(self):
        overlap = PLAN.replace("allowed_paths: tests/e2e/**", "allowed_paths: src/api/e2e/**").replace("- depends_on: TCK-01\n", "- depends_on:\n")
        self.assertIn("overlap-without-dependency", codes(self.check(overlap)))
        locked = overlap.replace("- check: pnpm test\n", "- check: pnpm test\n- locks: db\n").replace("- check: pnpm e2e\n", "- check: pnpm e2e\n- locks: db\n")
        self.assertNotIn("overlap-without-dependency", codes(self.check(locked)))
        dependent = PLAN.replace("allowed_paths: tests/e2e/**", "allowed_paths: src/api/e2e/**")
        self.assertNotIn("overlap-without-dependency", codes(self.check(dependent)))

    def test_an_overlap_with_an_open_change_is_a_wait_not_a_plan_defect(self):
        self.assertNotIn("overlap-with-open-change", codes(self.check()))

    def test_design_and_scope(self):
        with_design = PLAN.replace("- check: pnpm test\n", "- check: pnpm test\n- design: FilterChip, color.accent\n")
        self.assertIn("design-system-missing", codes(self.check(with_design, design={"color.accent"})))
        self.assertEqual(self.check(with_design, design={"color.accent", "FilterChip"}), [])
        scoped = PLAN.replace("- layer: api\n", "- scope: backend\n")
        self.assertIn("scope-not-an-app", codes(self.check(scoped, apps={"api"})))

    def test_the_components_of_a_ticket_exist_and_meet_its_paths(self):
        named = lambda value: PLAN.replace("- check: pnpm test\n", f"- check: pnpm test\n- components: {value}\n")  # noqa: E731
        entry = lambda glob, *files: {"applies_to": [glob], "files": list(files)}  # noqa: E731
        components = {"api-route": entry("src/api/**", "src/api/{{name}}.py", "tests/test_{{name}}.py"), "screen": entry("web/**"), "stray": entry("src/api/**", "lib/{{Name}}.py")}
        self.assertEqual(self.check(named("api-route get_places"), components=components), [])
        self.assertIn("unknown-component", codes(self.check(named("api-tool get_places"), components=components)))
        self.assertIn("component-outside-paths", codes(self.check(named("screen places"), components=components)))
        self.assertIn("bad-component", codes(self.check(named("api-route"), components=components)))
        self.assertIn("bad-component", codes(self.check(named("api-route GetPlaces"), components=components)))
        self.assertIn("e2e-ticket-with-component", codes(self.check(PLAN.replace("- check: pnpm e2e\n", "- check: pnpm e2e\n- components: api-route get_places\n"), components=components)))
        self.assertIn("template-outside-paths", codes(self.check(named("stray get_places"), components=components)))

    def test_legacy_ticket_is_not_run_but_covers(self):
        legacy = PLAN.replace("- do:\n  - add the filter\n- exit:\n  - the filter is applied\n", "- done: legacy\n")
        self.assertEqual(self.check(legacy), [])

    def test_a_change_with_no_delta_of_the_wiki(self):
        tech_plan = "---\nid: CHG-012\ntitle: t\ndescription: d\n---\n## Tickets\n### TCK-01 Upgrade\n- layer: api\n- covers: recherche#R2\n- allowed_paths: src/**\n- check: c\n- do:\n  - x\n- exit:\n  - y\n"
        skip = pc.parse_spec("---\nid: CHG-012\nstatus: approved\nskip_specs: true\n---\n## Intent\nUpgrade.\n")
        plain = pc.parse_spec("---\nid: CHG-012\nstatus: approved\n---\n## Intent\nUpgrade.\n")
        plan = lambda change, **kw: codes(pc.plan_problems(pc.parse_spec(tech_plan), "CHG-012", change, self.wiki, **kw))
        self.assertEqual(plan(skip), [])
        self.assertIn("delta-in-skip-specs-change", plan(skip, deltas=self.deltas))
        self.assertIn("plan-without-change", plan(None))
        self.assertIn("scenario-not-covered", plan(plain, deltas=self.deltas))  # a change with deltas needs every new scenario covered
        e2e = tech_plan.replace("recherche#R2", "recherche#R1")
        self.assertIn("e2e-ticket-count", codes(pc.plan_problems(pc.parse_spec(e2e), "CHG-012", skip, self.wiki)))  # R1.1 is BY e2e: covering it needs the e2e ticket

    def test_skip_specs_excludes_specs_and_is_otherwise_required_to_hold_a_delta(self):
        def change(front):
            return pc.parse_spec("---\nid: CHG-012\nstatus: draft\n" + front + "---\n## Intent\nI.\n")
        run = lambda front, specs=None: codes(pc.change_problems(change(front), "CHG-012", specs or {}, self.wiki))
        self.assertEqual(run("skip_specs: true\n"), [])
        self.assertIn("skip-specs-with-specs", run("skip_specs: true\n", {"recherche": self.deltas["recherche"]}))
        self.assertIn("skip-specs-with-specs", codes(pc.change_problems(change("skip_specs: true\n"), "CHG-012", {}, self.wiki, ["VISION.md"])))
        self.assertIn("bad-skip-specs", run("skip_specs: yes\n"))
        self.assertIn("change-without-delta", run(""))  # no delta and no `skip_specs`: a forgotten delta

    def test_corrections_and_fingerprint(self):
        corr = PLAN + "## Corrections\n### TCK-03 Fix\n- layer: api\n- source: review\n- covers: recherche#R3\n- allowed_paths: src/api/**\n- check: c\n- depends_on: TCK-01\n- do:\n  - x\n- exit:\n  - y\n"
        self.assertEqual(pc.plan_fingerprint(PLAN), pc.plan_fingerprint(corr))
        self.assertNotEqual(pc.plan_fingerprint(PLAN), pc.plan_fingerprint(PLAN.replace("add the filter", "add it")))
        self.assertIn("bad-correction-source", codes(self.check(corr.replace("source: review", "source: whim"))))

    def test_critical_tickets(self):
        tickets = pc.plan_tickets(pc.parse_spec(PLAN))
        self.assertEqual(pc.critical_tickets(tickets, ["src/api/auth/**"]), ["TCK-01"])
        self.assertEqual(pc.critical_tickets(tickets, ["infra/**"]), [])


GUIDELINE = """---
id: api-errors
title: API errors
description: how the API reports errors
kind: guideline
applies_to: apps/api/**
---
## Decisions
### Decision: D1 Errors follow RFC 7807
Prose.
- why: one shape for clients
## Rules
### Rule: R1 Every error response carries a type URI
- by: rule
### Rule: R2 Messages are readable
- by: judgment
## Rejected
### Rejected: A1 Free-form messages
- why: clients cannot parse them
"""
RUNBOOK = """---
id: release
title: Release
description: how to release
kind: runbook
---
## Steps
### Step: S1 Tag
- do: git tag
- expect: tag exists
## Rollback
### Rollback: B1 Revert
- do: git revert
"""


class GuidelineTests(unittest.TestCase):
    def check(self, text, **kw):
        return pc.guideline_problems(pc.parse_spec(text), **kw)

    def test_valid(self):
        self.assertEqual(self.check(GUIDELINE, stem="api-errors"), [])
        self.assertEqual(self.check(RUNBOOK, stem="release"), [])

    def test_guideline_rules(self):
        self.assertIn("missing-frontmatter", codes(self.check(GUIDELINE.replace("applies_to: apps/api/**\n", ""))))
        self.assertIn("decision-without-why", codes(self.check(GUIDELINE.replace("- why: one shape for clients\n", ""))))
        self.assertIn("rule-without-by", codes(self.check(GUIDELINE.replace("- by: rule\n", ""))))
        self.assertIn("duplicate-id", codes(self.check(GUIDELINE.replace("R2 Messages", "R1 Messages"))))
        self.assertIn("id-not-file-name", codes(self.check(GUIDELINE, stem="other")))
        self.assertIn("applies-to-not-a-glob", codes(self.check(GUIDELINE.replace("applies_to: apps/api/**", "applies_to: project"))))
        self.assertNotIn("applies-to-not-a-glob", codes(self.check(GUIDELINE.replace("applies_to: apps/api/**", "applies_to: **"))))
        self.assertNotIn("applies-to-not-a-glob", codes(self.check(GUIDELINE.replace("applies_to: apps/api/**", "applies_to: api"))))  # a bare folder name is a path
        self.assertIn("no-decision", codes(self.check(GUIDELINE.split("## Rules")[0].split("### Decision")[0])))
        self.assertIn("ambiguous-word", codes(self.check(GUIDELINE.replace("are readable", "are simple"))))

    def test_filler_and_history_in_a_runbook_or_guideline(self):
        self.assertEqual(self.check(RUNBOOK.replace("- expect:", "- skip:"), stem="release"), [])  # `expect` is optional
        fresh = lambda text: codes(pc.fresh_entry_problems(pc.parse_spec(text)))
        for text in ("The step completes without error.", "the step completes", "The step completes successfully", "It works"):
            self.assertIn("filler-expect", fresh(RUNBOOK.replace("- expect: tag exists", "- expect: " + text)), text)
        self.assertIn("history-reference", fresh(GUIDELINE.replace("one shape for clients", "one shape for clients (#746)")))
        self.assertIn("history-reference", fresh(RUNBOOK.replace("- do: ", "- do: after #747 ", 1)))
        self.assertEqual(codes(self.check(GUIDELINE.replace("one shape for clients", "one shape for clients (#746)"), stem="api-errors")), [])  # an existing entry is still valid
        self.assertEqual(codes(self.check(RUNBOOK.replace("- expect: tag exists", "- expect: the step completes without error"), stem="release")), [])
        old = GUIDELINE.replace("one shape for clients", "one shape for clients (#746)")
        edited = old.replace("Messages are readable", "Messages are readable and short")  # R2 changes, D1 keeps its old reference
        self.assertEqual(codes(pc.fresh_entry_problems(pc.parse_spec(edited), pc.parse_spec(old))), [])
        self.assertIn("history-reference", codes(pc.fresh_entry_problems(pc.parse_spec(edited.replace("clients cannot parse", "clients cannot parse (#12)")), pc.parse_spec(old))))
        long_old = RUNBOOK.replace("- do: git tag", "- do: " + "word " * 500)
        self.assertEqual(pc.fresh_entry_problems(pc.parse_spec(long_old), pc.parse_spec(long_old)), [])  # an untouched long step stays
        self.assertIn("step-too-long", codes(pc.fresh_entry_problems(pc.parse_spec(long_old.replace("word word", "word other word")), pc.parse_spec(long_old))))
        gmax = pc.spec_formats()["limits"]["guideline_entry_words"]
        bloated = GUIDELINE.replace("Prose.", "Prose. " + "word " * gmax)
        self.assertIn("entry-too-long", codes(pc.fresh_entry_problems(pc.parse_spec(bloated), pc.parse_spec(GUIDELINE))))
        self.assertNotIn("entry-too-long", codes(pc.fresh_entry_problems(pc.parse_spec(bloated), pc.parse_spec(bloated))))  # already long, not grown
        self.assertNotIn("entry-too-long", codes(pc.fresh_entry_problems(pc.parse_spec(bloated.replace("word word", "word")), pc.parse_spec(bloated))))  # shrunk
        limit = pc.spec_formats()["limits"]["step_words"]
        self.assertNotIn("step-too-long", fresh(RUNBOOK.replace("- do: git tag", "- do: " + "word " * limit)))
        self.assertIn("step-too-long", fresh(RUNBOOK.replace("- do: git tag", "- do: " + "word " * (limit + 1))))
        self.assertEqual(codes(self.check(RUNBOOK.replace("- do: git tag", "- do: " + "word " * 500), stem="release")), [])  # an existing long step stays valid
        for name, lst in pc.spec_formats()["filler"].items():
            if isinstance(lst, list):
                self.assertTrue(all(x == pc._norm(x) for x in lst), name)  # a filler entry is written the way `_norm` reads text
        for fine in ("see `#123` in code", "colour `#333`", "ADR 0060", "FEAT-086#AC3", "api#R1", "issue-7"):
            self.assertEqual([p for p in pc.fresh_entry_problems(pc.parse_spec(GUIDELINE.replace("one shape for clients", "one shape for clients: " + fine))) if p["code"] == "history-reference"], [], fine)

    def test_app_guideline_stays_in_its_app(self):
        self.assertEqual(self.check(GUIDELINE, app_path="apps/api"), [])
        self.assertIn("applies-to-outside-app", codes(self.check(GUIDELINE, app_path="apps/mobile")))

    def test_runbook_rules(self):
        self.assertIn("no-step", codes(self.check(RUNBOOK.split("## Steps")[0])))
        self.assertIn("missing-field", codes(self.check(RUNBOOK.replace("- do: git tag\n", ""))))

    def test_rule_refs(self):
        self.assertEqual(pc.rule_refs(pc.parse_spec(GUIDELINE)), ["api-errors#R1"])


OVERVIEW = """---
id: OVERVIEW
title: Overview
description: the apps
---
## Apps
### App: api
- purpose: serves journeys
- stack: Node 22, Fastify
- path: apps/api
### App: mobile
- purpose: the traveller's app
- stack: Expo
- path: apps/mobile
## Links
### Link: L1 mobile to api
- from: mobile
- to: api
- how: REST over HTTPS
"""


class OverviewVisionTests(unittest.TestCase):
    def test_overview(self):
        with tempfile.TemporaryDirectory() as root:
            for p in ("apps/api", "apps/mobile"):
                os.makedirs(os.path.join(root, p))
            self.assertEqual(pc.overview_problems(pc.parse_spec(OVERVIEW), root), [])
            self.assertIn("app-path-not-found", codes(pc.overview_problems(pc.parse_spec(OVERVIEW.replace("apps/mobile", "apps/nope")), root)))
        self.assertIn("link-unknown-app", codes(pc.overview_problems(pc.parse_spec(OVERVIEW.replace("- to: api", "- to: ghost")))))
        self.assertIn("duplicate-app-id", codes(pc.overview_problems(pc.parse_spec(OVERVIEW.replace("App: mobile", "App: api")))))
        self.assertIn("no-app", codes(pc.overview_problems(pc.parse_spec(OVERVIEW.split("## Apps")[0]))))
        self.assertIn("missing-field", codes(pc.overview_problems(pc.parse_spec(OVERVIEW.replace("- stack: Expo\n", "")))))

    def test_vision(self):
        vision = "---\nid: VISION\ntitle: v\ndescription: d\n---\n## Problem\np\n## Value\nv\n## Non-goals\nn\n## Principles\n### Principle: G1 Calm\nProse.\n"
        self.assertEqual(pc.vision_problems(pc.parse_spec(vision)), [])
        self.assertIn("empty-section", codes(pc.vision_problems(pc.parse_spec(vision.replace("## Value\nv\n", "## Value\n")))))
        self.assertIn("missing-section", codes(pc.vision_problems(pc.parse_spec(vision.replace("## Non-goals\nn\n", "")))))
        self.assertIn("duplicate-id", codes(pc.vision_problems(pc.parse_spec(vision + "### Principle: G1 Again\nx\n"))))


class VerifiedTests(unittest.TestCase):
    wiki = {"recherche": pc.parse_spec(CAP)}

    def entry(self, **kw):
        e = {"fingerprint": "sha256:" + "a" * 64, "app_version": "1.0.0", "date": "2026-12-12", "by": "someone", "executor": "ai", "persona": None, "run": "r1"}
        return {**e, **kw}

    def text(self, entries):
        return pc.verified_dump({"version": 1, "verified": entries})

    def test_valid_and_canonical(self):
        self.assertEqual(pc.verified_problems(self.text({"recherche#R1": self.entry()}), self.wiki), [])
        messy = json.dumps({"version": 1, "verified": {"recherche#R1": self.entry()}})
        self.assertIn("not-canonical", codes(pc.verified_problems(messy, self.wiki)))

    def test_field_rules(self):
        self.assertIn("requirement-not-found", codes(pc.verified_problems(self.text({"recherche#R9": self.entry()}), self.wiki)))
        self.assertIn("requirement-not-found", codes(pc.verified_problems(self.text({"ghost#R1": self.entry()}), self.wiki)))
        self.assertIn("bad-fingerprint", codes(pc.verified_problems(self.text({"recherche#R1": self.entry(fingerprint="x")}), self.wiki)))
        self.assertIn("bad-executor", codes(pc.verified_problems(self.text({"recherche#R1": self.entry(executor="bot")}), self.wiki)))
        self.assertIn("not-a-date", codes(pc.verified_problems(self.text({"recherche#R1": self.entry(date="12/12")}), self.wiki)))
        self.assertIn("not-json", codes(pc.verified_problems("{")))
        self.assertEqual(pc.verified_problems(self.text({"recherche#R1": self.entry(executor="legacy", by="migration")}), self.wiki), [])

    def test_verified_follows_the_fingerprint(self):
        block = pc.wiki_requirements(self.wiki["recherche"])["R2"]
        self.assertTrue(pc.is_verified(self.entry(fingerprint=pc.fingerprint(block)), block))
        self.assertFalse(pc.is_verified(self.entry(), block))
        self.assertFalse(pc.is_verified(None, block))


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


class ProjectReadingTests(unittest.TestCase):
    def write(self, root, rel, text):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        pathlib.Path(path).write_text(text, encoding="utf-8")

    def test_spec_guideline_judges_only_what_the_run_changed(self):
        old = GUIDELINE.replace("one shape for clients", "one shape for clients (#746)")
        with tempfile.TemporaryDirectory() as root:
            self.write(root, "architecture/OVERVIEW.md", OVERVIEW)
            os.makedirs(os.path.join(root, "apps/api"))
            os.makedirs(os.path.join(root, "apps/mobile"))
            self.write(root, "architecture/guidelines/api-errors.md", old)
            git = lambda *a: subprocess.run(["git", "-c", "user.email=a@b.c", "-c", "user.name=t", *a], cwd=root, check=True, capture_output=True)  # noqa: E731
            git("init", "-q", "-b", "main")
            git("add", "-A")
            git("commit", "-q", "-m", "x")
            ctx = pc.Ctx(args={"entries": "architecture/guidelines/api-errors.md"}, root=root)
            self.assertEqual(pc.CHECKS["spec.guideline"](ctx), [])  # untouched: the old reference stays
            self.write(root, "architecture/guidelines/api-errors.md", old.replace("Messages are readable", "Messages are readable and short"))
            self.assertEqual(pc.CHECKS["spec.guideline"](ctx), [])  # another block edited
            self.write(root, "architecture/guidelines/api-errors.md", old.replace("clients cannot parse", "clients cannot parse (#12)"))
            self.assertIn("history-reference", codes(pc.CHECKS["spec.guideline"](ctx)))

    def test_checks_read_the_project(self):
        with tempfile.TemporaryDirectory() as root:
            self.write(root, "wiki/recherche.md", CAP)
            self.write(root, "wiki/personas.md", PERSONAS)
            self.write(root, "architecture/OVERVIEW.md", OVERVIEW)
            os.makedirs(os.path.join(root, "apps/api"))
            os.makedirs(os.path.join(root, "apps/mobile"))
            self.write(root, "changes/CHG-012/change.md", CHANGE)
            self.write(root, "changes/CHG-012/specs/recherche.md", pc.stamp_base(DELTA_E2E, pc.parse_spec(CAP)))
            self.write(root, "changes/CHG-012/plan.md", PLAN.replace("- layer: api", "- scope: api").replace("- layer: web", "- scope: mobile"))
            ctx = lambda **a: pc.Ctx(args=a, root=root)  # noqa: E731
            self.assertEqual(pc.CHECKS["spec.capability"](ctx(entries="wiki/recherche.md")), [])
            self.write(root, "wiki/vague.md", CAP.replace("id: recherche", "id: vague").replace('the traveller ticks "step-free"', "the feature is used"))
            self.assertIn("generic-scenario", codes(pc.CHECKS["spec.capability"](ctx(entries="wiki/vague.md"))))  # a brownfield entry is written now
            self.assertEqual(pc.CHECKS["spec.persona"](ctx(entry="wiki/personas.md")), [])
            self.assertEqual(pc.CHECKS["spec.overview"](ctx(entry="architecture/OVERVIEW.md")), [])
            self.assertEqual(pc.CHECKS["spec.change"](ctx(change="CHG-012")), [])
            self.assertEqual(pc.CHECKS["spec.plan"](ctx(change="CHG-012")), [])
            self.write(root, "changes/CHG-012/plan.md", PLAN.replace("- layer: api", "- scope: api").replace("- layer: web", "- scope: mobile").replace("- check: pnpm test", "- components: no-such block\n- check: pnpm test", 1))
            self.assertIn("unknown-component", codes(pc.CHECKS["spec.plan"](ctx(change="CHG-012"))))
            self.write(root, "architecture/guidelines/api-errors.md", GUIDELINE)
            self.assertEqual(pc.CHECKS["spec.guideline"](ctx(entries="architecture/guidelines/api-errors.md")), [])
            self.write(root, "architecture/apps/ghost/guidelines/x.md", GUIDELINE.replace("api-errors", "x"))
            self.assertIn("app-not-declared", codes(pc.CHECKS["spec.guideline"](ctx(entries="architecture/apps/ghost/guidelines/x.md"))))
            self.write(root, "wiki/verified.json", pc.verified_dump({"version": 1, "verified": {}}))
            self.assertEqual(pc.CHECKS["spec.verified"](ctx(entry="wiki/verified.json")), [])

    def test_open_change_paths_reads_origin_branches(self):
        with tempfile.TemporaryDirectory() as root:
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.email", "t@t")
            git(root, "config", "user.name", "t")
            self.write(root, "changes/CHG-011/plan.md", PLAN.replace("CHG-012", "CHG-011"))
            git(root, "add", "-A")
            git(root, "commit", "-qm", "x")
            git(root, "update-ref", "refs/remotes/origin/change/CHG-011", "HEAD")
            self.assertEqual(pc.open_change_paths(root, "CHG-012"), {"origin/change/CHG-011": ["src/api/**", "tests/e2e/**"]})
            self.assertEqual(pc.open_change_paths(root, "CHG-011"), {})
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")  # `changes/CHG-011/` is on origin/main: still open
            self.assertEqual(list(pc.open_change_paths(root, "CHG-012")), ["origin/change/CHG-011"])
            git(root, "rm", "-rq", "changes/CHG-011")
            git(root, "commit", "-qm", "merged: the folder is gone")
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
            self.assertEqual(pc.open_change_paths(root, "CHG-012"), {})  # a leftover branch of a merged change is not an open change

    def test_an_open_change_with_a_smaller_id_that_overlaps_makes_the_build_wait(self):
        with tempfile.TemporaryDirectory() as root:
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.email", "t@t")
            git(root, "config", "user.name", "t")
            self.write(root, "changes/CHG-011/plan.md", PLAN.replace("CHG-012", "CHG-011"))  # its folder is on main: open
            self.write(root, "changes/CHG-012/plan.md", PLAN)
            self.write(root, "changes/CHG-013/plan.md", PLAN.replace("CHG-012", "CHG-013"))
            git(root, "add", "-A")
            git(root, "commit", "-qm", "x")
            for cid in ("CHG-011", "CHG-012", "CHG-013"):
                git(root, "update-ref", f"refs/remotes/origin/change/{cid}", "HEAD")
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
            wait = lambda cid: pc.CONDITIONS["build.no-open-overlap"](pc.Ctx(args={"change": cid}, root=root))  # noqa: E731
            self.assertEqual({p["change"] for p in wait("CHG-012")}, {"CHG-011"})  # a smaller id goes first
            self.assertEqual({p["change"] for p in wait("CHG-013")}, {"CHG-011", "CHG-012"})
            self.assertEqual(wait("CHG-011"), [])  # and never waits on a bigger one: no deadlock
            git(root, "rm", "-rq", "changes/CHG-011")
            git(root, "commit", "-qm", "CHG-011 merged")
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")  # its branch is still on origin: only the folder counts
            self.assertEqual({p["change"] for p in wait("CHG-012")}, set())

    def test_a_stacked_change_is_merged_once_its_folder_is_gone_whatever_branch_is_left(self):
        with tempfile.TemporaryDirectory() as root:
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.email", "t@t")
            git(root, "config", "user.name", "t")
            self.write(root, "changes/CHG-012/change.md", CHANGE.replace("\n---\n", "\ndepends_on: CHG-011\n---\n", 1))
            self.write(root, "changes/CHG-012/plan.md", PLAN)
            git(root, "add", "-A")
            git(root, "commit", "-qm", "x")
            git(root, "update-ref", "refs/remotes/origin/change/CHG-011", "HEAD")  # the leftover branch of the merged change
            self.assertEqual(pc.CONDITIONS["build.deps-merged"](pc.Ctx(args={"change": "CHG-012"}, root=root)), [])
            os.makedirs(os.path.join(root, "changes/CHG-011"))
            self.assertEqual([p["code"] for p in pc.CONDITIONS["build.deps-merged"](pc.Ctx(args={"change": "CHG-012"}, root=root))], ["depends-on-open"])
            os.rmdir(os.path.join(root, "changes/CHG-011"))
            self.write(root, "changes/CHG-011/plan.md", PLAN.replace("CHG-012", "CHG-011"))  # a stale tree still holds the folder; origin/main no longer does
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
            self.assertEqual(pc.CONDITIONS["build.deps-merged"](pc.Ctx(args={"change": "CHG-012"}, root=root)), [])


class ChangeMechanicsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "t@t")
        git(self.root, "config", "user.name", "t")
        self.write("wiki/recherche.md", CAP)
        self.write("wiki/personas.md", PERSONAS)
        self.write("changes/CHG-012/change.md", CHANGE)
        self.write("changes/CHG-012/specs/recherche.md", DELTA)
        self.write("changes/CHG-012/specs/personas.md", "## ADDED Personas\n\n### Persona: P2 Senior\n- **ROLE** r\n- **CONSTRAINTS** c\n- **FRICTIONS** f\n")
        self.write("changes/CHG-012/VISION.md", "---\nid: VISION\ntitle: v\ndescription: d\n---\n## Problem\np\n## Value\nv\n## Non-goals\nn\n")
        self.write("changes/CHG-012/plan.md", PLAN)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        pathlib.Path(path).write_text(text, encoding="utf-8")

    def technical(self, intent="Upgrade the HTTP client."):
        shutil = __import__("shutil")
        shutil.rmtree(os.path.join(self.root, "changes", "CHG-012"))
        self.write("changes/CHG-012/change.md", f"---\nid: CHG-012\nstatus: draft\nskip_specs: true\n---\n## Intent\n{intent}\n")

    def test_a_change_with_skip_specs_is_a_technical_change_end_to_end(self):
        self.technical()
        self.assertEqual(pc.open_changes(self.root)[0]["kind"], "technical")
        ctx = lambda args=None, state=None: pc.Ctx({"change": "CHG-012", **(args or {})}, self.root, state or {}, None, {})
        self.assertEqual(pc.CHECKS["need.check"](ctx()), [])
        self.assertEqual(pc.change_claim_problems(self.root, "CHG-012")[0]["code"], "not-approved")  # still a draft
        self.write("changes/CHG-012/change.md", "---\nid: CHG-012\nstatus: approved\nskip_specs: true\n---\n## Intent\nUpgrade the HTTP client.\n")
        self.assertEqual(pc.change_claim_problems(self.root, "CHG-012"), [])
        merged = pc.change_merge(self.root, "CHG-012", dry_run=True)
        self.assertEqual((merged["ok"], merged["written"]), (True, []))  # nothing to apply to the wiki

    def test_the_gate_of_a_technical_need_opens_under_smart_but_not_under_never(self):
        self.technical()
        gate = lambda mode: [p["code"] for p in pc.CHECKS["need.gate-required"](pc.Ctx({"change": "CHG-012"}, self.root, {"gate": mode}, None, {}))]
        self.assertEqual(gate("smart"), [])  # [] = the gate is required
        self.assertEqual(gate("never"), ["gate-not-required"])

    def test_a_technical_intent_cites_a_requirement_that_exists(self):
        self.technical("Fix the bug against recherche#R1.1.")
        run = lambda: [p["code"] for p in pc.CHECKS["need.check"](pc.Ctx({"change": "CHG-012"}, self.root, {}, None, {}))]
        self.assertEqual(run(), [])
        self.technical("Fix the bug against recherche#R9.")
        self.assertEqual(run(), ["intent-cites-unknown-requirement"])

    def test_a_change_without_change_md_is_not_eligible(self):
        os.remove(os.path.join(self.root, "changes", "CHG-012", "change.md"))
        self.assertEqual(pc.change_claim_problems(self.root, "CHG-012")[0]["code"], "change-without-change-md")

    def test_next_id_is_never_reused(self):
        self.assertEqual(pc.change_next_id(self.root), "CHG-013")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "x")
        shutil_rmtree = __import__("shutil").rmtree
        shutil_rmtree(os.path.join(self.root, "changes"))
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "merged")
        self.assertEqual(pc.change_next_id(self.root), "CHG-013")  # CHG-012 is in the history
        git(self.root, "branch", "change/CHG-020")
        self.assertEqual(pc.change_next_id(self.root), "CHG-021")

    def test_list_and_next_requirement(self):
        rows = pc.open_changes(self.root)
        self.assertEqual([r["id"] for r in rows], ["CHG-012"])
        self.assertEqual(rows[0]["status"], "approved")
        self.assertIn("recherche#R3", rows[0]["touched"])
        self.assertEqual(rows[0]["title"], "Price filter")
        self.assertEqual(pc.next_requirement_id(self.root, "recherche"), "R4")  # R3 is added by the open change
        self.assertEqual(pc.next_requirement_id(self.root, "favoris"), "R1")

    def test_stamp_then_merge(self):
        wrote = pc.change_stamp(self.root, "CHG-012")
        self.assertEqual(wrote, ["changes/CHG-012/specs/recherche.md"])
        self.assertEqual(pc.change_stamp(self.root, "CHG-012"), [])
        dry = pc.change_merge(self.root, "CHG-012", dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(os.path.isdir(os.path.join(self.root, "changes", "CHG-012")))
        out = pc.change_merge(self.root, "CHG-012")
        self.assertEqual(out["written"], ["wiki/VISION.md", "wiki/personas.md", "wiki/recherche.md"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "changes", "CHG-012")))
        text = pathlib.Path(self.root, "wiki/recherche.md").read_text()
        self.assertIn("R3 Price filter", text)
        self.assertNotIn("R1 Accessibility", text)
        self.assertEqual(pc.capability_problems(pc.parse_spec(text), "recherche", personas={"P1", "P2"}), [])
        self.assertIn("P2 Senior", pathlib.Path(self.root, "wiki/personas.md").read_text())

    def test_the_first_personas_are_created_by_a_change_and_need_their_front_matter(self):
        os.remove(os.path.join(self.root, "wiki/personas.md"))
        self.write("changes/CHG-012/specs/personas.md", "---\nid: personas\ntitle: Personas\ndescription: Qui\n---\n## ADDED Personas\n\n### Persona: P1 Marie\n- **ROLE** r\n- **CONSTRAINTS** c\n- **FRICTIONS** f\n")
        pc.change_stamp(self.root, "CHG-012")
        out = pc.change_merge(self.root, "CHG-012")
        self.assertTrue(out["ok"], out)
        text = pathlib.Path(self.root, "wiki/personas.md").read_text()
        self.assertIn("P1 Marie", text)
        self.assertEqual(pc.persona_problems(pc.parse_spec(text)), [])
        bare = "## ADDED Personas\n\n### Persona: P1 Marie\n- **ROLE** r\n- **CONSTRAINTS** c\n- **FRICTIONS** f\n"
        self.assertEqual(sorted(p["key"] for p in pc.delta_problems(pc.parse_spec(bare), None, kind="Persona")), ["description", "id", "title"])
        modifying = bare.replace("ADDED", "MODIFIED")
        self.assertIn("capability-not-found", codes(pc.delta_problems(pc.parse_spec(modifying), None, kind="Persona")))

    def test_merge_is_refused_without_writing_when_the_wiki_moved(self):
        pc.change_stamp(self.root, "CHG-012")
        self.write("wiki/recherche.md", CAP.replace("shortest", "longest"))
        out = pc.change_merge(self.root, "CHG-012")
        self.assertFalse(out["ok"])
        self.assertIn("base-changed", codes(out["problems"]))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "changes", "CHG-012")))
        self.assertIn("longest", pathlib.Path(self.root, "wiki/recherche.md").read_text())
        self.assertNotIn("P2 Senior", pathlib.Path(self.root, "wiki/personas.md").read_text())

    def test_merge_refuses_an_unstamped_change(self):
        self.assertIn("base-missing", codes(pc.change_merge(self.root, "CHG-012")["problems"]))

    def test_schedule(self):
        tickets = pc.plan_tickets(pc.parse_spec(PLAN))
        first = pc.ticket_schedule(tickets)
        self.assertEqual((first["launch"], first["waiting"]), (["TCK-01"], {"TCK-02": ["TCK-01"]}))
        mid = pc.ticket_schedule(tickets, done=["TCK-01"])
        self.assertEqual(mid["launch"], ["TCK-02"])
        self.assertTrue(pc.ticket_schedule(tickets, done=["TCK-01", "TCK-02"])["complete"])
        failed = pc.ticket_schedule(tickets, failed=["TCK-01"])
        self.assertEqual((failed["launch"], failed["blocked"]), ([], {"TCK-02": "TCK-01"}))
        running = pc.ticket_schedule(tickets, claimed=["TCK-01"])
        self.assertEqual((running["launch"], running["running"]), ([], ["TCK-01"]))
        legacy = pc.plan_tickets(pc.parse_spec(PLAN.replace("- do:\n  - add the filter\n- exit:\n  - the filter is applied\n", "- done: legacy\n")))
        self.assertEqual(pc.ticket_schedule(legacy)["launch"], ["TCK-02"])

    def test_schedule_reads_git(self):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")
        git(self.root, "update-ref", "refs/remotes/origin/change/CHG-012", "HEAD")
        git(self.root, "update-ref", "refs/remotes/origin/ticket/CHG-012/TCK-01", "HEAD")
        git(self.root, "update-ref", "refs/remotes/origin/pilot-claim/ticket/CHG-012/TCK-02", "HEAD")
        done, claimed = pc.git_ticket_states(self.root, "CHG-012", pc.plan_tickets(pc.parse_spec(PLAN)))
        self.assertEqual((done, claimed), ({"TCK-01"}, {"TCK-02"}))

    def test_verified_record(self):
        meta = {"by": "me", "executor": "human", "app_version": "1.0.0", "run": "accept/x"}
        out = pc.verified_update(self.root, ["recherche#R1", "recherche#R2"], meta, today="2026-12-12")
        self.assertTrue(out["ok"])
        self.assertEqual(pc.unverified_requirements(self.root, "recherche"), [])
        self.assertEqual(pc.verified_problems(pathlib.Path(self.root, "wiki/verified.json").read_text(), pc.wiki_specs(self.root)), [])
        self.write("wiki/recherche.md", CAP.replace("shortest", "longest"))  # R2 changes: no longer verified
        self.assertEqual(pc.unverified_requirements(self.root, "recherche"), ["recherche#R2"])
        self.assertFalse(pc.verified_update(self.root, ["recherche#R9"], meta)["ok"])
        self.write("wiki/recherche.md", CAP.split("### Requirement: R2")[0])  # R2 removed: its entry is dropped by the next record
        pc.verified_update(self.root, ["recherche#R1"], meta, today="2026-12-12")
        self.assertEqual(list(json.loads(pathlib.Path(self.root, "wiki/verified.json").read_text())["verified"]), ["recherche#R1"])

    def test_gate_mode_and_critical_paths(self):
        self.assertEqual(pc.gate_mode({}), "always")
        self.assertEqual(pc.gate_mode({"gate": "smart"}), "smart")
        self.assertEqual(pc.gate_mode({"gate": {"build": "never"}}), "never")
        self.assertEqual(pc.gate_mode({"gate": {"build": "features"}}), "always")
        self.assertEqual(pc.gate_mode({"gate": "bogus"}), "always")
        self.assertEqual(pc.critical_paths_of({"critical_paths": ["a/**", 3]}), ["a/**"])


class ChangeCommandTests(unittest.TestCase):
    """`pilot.py change …` end to end, from a project directory."""

    def run_cli(self, root, *argv):
        import contextlib
        import io
        import pilot
        here = os.getcwd()
        os.chdir(root)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = pilot.main(list(argv))
            return code, json.loads(out.getvalue())
        finally:
            os.chdir(here)

    def test_commands(self):
        with tempfile.TemporaryDirectory() as root:
            git(root, "init", "-q", "-b", "main")
            for rel, text in (("wiki/recherche.md", CAP), ("changes/CHG-001/change.md", CHANGE.replace("CHG-012", "CHG-001")), ("changes/CHG-001/specs/recherche.md", DELTA)):
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                pathlib.Path(path).write_text(text, encoding="utf-8")
            self.assertEqual(self.run_cli(root, "change", "next-id")[1]["next"], "CHG-002")
            self.assertEqual(self.run_cli(root, "change", "next-req", "recherche")[1]["next"], "R4")
            self.assertEqual(self.run_cli(root, "change", "list")[1]["changes"][0]["id"], "CHG-001")
            self.assertEqual(self.run_cli(root, "change", "merge", "CHG-001")[0], 1)  # not stamped
            self.assertEqual(self.run_cli(root, "change", "stamp", "CHG-001")[1]["written"], ["changes/CHG-001/specs/recherche.md"])
            code, out = self.run_cli(root, "change", "merge", "CHG-001")
            self.assertEqual((code, out["ok"]), (0, True))
            self.assertEqual(self.run_cli(root, "change", "verified", "--unverified", "recherche")[1]["unverified"], ["recherche#R2", "recherche#R3"])
            code, out = self.run_cli(root, "change", "verified", "--record", "recherche#R2", "--by", "me", "--executor", "ai", "--app-version", "1", "--run", "r")
            self.assertEqual(out["recorded"], ["recherche#R2"])
            self.assertEqual(self.run_cli(root, "change", "verified", "--record", "recherche#R2")[0], 1)  # arguments missing

    def test_config_gate_modes(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.run_cli(root, "config", "set", "gate", "smart")[1]["ok"], True)
            self.assertEqual(self.run_cli(root, "config", "get", "gate")[1]["value"], "smart")
            self.assertEqual(self.run_cli(root, "config", "set", "gate", "sometimes")[0], 1)
            self.assertEqual(self.run_cli(root, "config", "set", "critical_paths", "auth/**,billing/**")[1]["value"], ["auth/**", "billing/**"])
            self.assertEqual(self.run_cli(root, "config", "set", "smart.requirements", "6")[1]["ok"], True)
            self.assertEqual(self.run_cli(root, "config", "set", "smart.requirements", "many")[0], 1)


if __name__ == "__main__":
    unittest.main()
