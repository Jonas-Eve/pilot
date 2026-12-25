"""The change and its plan."""
import hashlib
import os
import re
from .core import problem
from .context import has_cycle
from .lexical import COMPONENT_NAME, fill_name, globs_overlap, is_test_path, path_allowed
from .grammar import ambiguous_in, as_list, bullet, bullet_value, scenario_lines, spec_blocks, spec_formats, spec_section
from .delta import delta_operations, delta_problems, wiki_requirements


# -- the change and its plan -------------------------------------------------------------------------------
CHG_ID = re.compile(r"CHG-\d{3,}")
TCK_ID = re.compile(r"TCK-\d+")


def change_problems(doc, folder, spec_files=None, wiki=None, extra_files=()):
    """`changes/<ID>/change.md`: `folder` is the directory name, `spec_files` {capability: parsed delta} of `specs/`, `wiki` {capability: parsed wiki file}, `extra_files` the names present
    besides (`VISION.md`). What the change touches is what its folder holds: one delta per capability (`specs/personas.md` for the personas), `VISION.md`; every delta valid against its wiki file."""
    out, front = [], doc["front"]
    spec_files, wiki = spec_files or {}, wiki or {}
    if not CHG_ID.fullmatch(front.get("id", "")):
        out.append(problem("bad-id", id=front.get("id")))
    elif front["id"] != folder:
        out.append(problem("id-not-folder", id=front["id"], folder=folder))
    if front.get("status") not in ("draft", "approved"):
        out.append(problem("bad-status", value=front.get("status")))
    dep = front.get("depends_on", "")
    if dep and not CHG_ID.fullmatch(dep):
        out.append(problem("bad-depends-on", value=dep))
    skip = front.get("skip_specs")
    if skip not in (None, "", "true"):
        out.append(problem("bad-skip-specs", value=skip))
    if skip == "true":  # a change with no delta of the wiki: nothing under specs/, no VISION.md
        out += [problem("skip-specs-with-specs", capability=c) for c in sorted(spec_files)]
        out += [problem("skip-specs-with-specs", capability="VISION")] if "VISION.md" in extra_files else []
    elif not spec_files and "VISION.md" not in extra_files:
        out.append(problem("change-without-delta"))
    intent = spec_section(doc, "Intent")
    if intent is None or not intent["prose"].strip():
        out.append(problem("missing-intent"))
    for cap, delta in spec_files.items():
        if cap == "personas":
            out += [dict(p, capability=cap) for p in delta_problems(delta, wiki.get("personas"), kind="Persona")]
            continue
        base = wiki.get(cap)
        out += [dict(p, capability=cap) for p in delta_problems(delta, base, flow=(base["front"].get("kind") if base else delta["front"].get("kind")) == "flow")]
    return out


def covers_scenarios(ref, blocks):
    """The scenario ids a `covers` entry (`recherche#R4` or `recherche#R4.1`) stands for, against {capability: {requirement id: Block}}; None when it does not resolve."""
    cap, _, rest = ref.partition("#")
    reqs = blocks.get(cap)
    if reqs is None or not rest:
        return None
    rid = rest.split(".")[0]
    if rid not in reqs:
        return None
    scenarios = [c["id"] for c in reqs[rid]["children"] if c["type"] == "Scenario"]
    if "." in rest:
        return [f"{cap}#{rest}"] if rest in scenarios else None
    return [f"{cap}#{s}" for s in scenarios]


def ticket_view(block):
    """A plan ticket as a dict: scalar fields, the list fields split, `do` and `exit` as lists."""
    def val(key):
        return bullet_value(block, key) or ""
    return {"id": block["id"], "title": block["name"], "layer": val("layer"), "scope": val("scope"), "kind": val("kind") or "code",
            "covers": as_list(val("covers")), "decisions": as_list(val("decisions")), "depends_on": as_list(val("depends_on")),
            "paths": as_list(val("allowed_paths")), "context": as_list(val("context")), "check": val("check"), "design": as_list(val("design")),
            "locks": as_list(val("locks")), "components": [c.split() for c in as_list(val("components"))], "gate": val("gate"), "done": val("done"), "from": val("from"), "source": val("source"),
            "do": (bullet(block, "do") or {}).get("items", []), "exit": (bullet(block, "exit") or {}).get("items", []), "line": block["line"]}


def plan_tickets(doc):
    return [ticket_view(b) for sec in ("Tickets", "Corrections") for b in spec_blocks(doc, sec)]


def depends_closure(tickets):
    """{id: set of every ticket it depends on, transitively}."""
    direct = {t["id"]: set(t["depends_on"]) for t in tickets}
    out = {}
    for tid in direct:
        seen, todo = set(), list(direct[tid])
        while todo:
            d = todo.pop()
            if d not in seen:
                seen.add(d)
                todo += list(direct.get(d, ()))
        out[tid] = seen
    return out


def plan_fingerprint(text):
    """`sha256:…` of a plan with its `## Corrections` section left out: recorded at the gate T, checked again at the closing."""
    kept, skip = [], False
    for line in text.splitlines():
        m = re.match(r"^##\s+(.*?)\s*$", line)
        if m:
            skip = m.group(1) in ("Corrections", "Adjustments")
        if not skip:
            kept.append(line)
    return "sha256:" + hashlib.sha256(" ".join(" ".join(kept).split()).encode("utf-8")).hexdigest()


def requirements_fingerprint(folder):
    """`sha256:…` of the requirements a change states (its deltas, whitespace folded): what `tech.stamp` records on the plan and `build` compares. None without a delta."""
    specs = os.path.join(folder, "specs")
    names = sorted(n for n in os.listdir(specs) if n.endswith(".md")) if os.path.isdir(specs) else []
    if not names:
        return None
    parts = []
    for name in names:
        with open(os.path.join(specs, name), encoding="utf-8") as handle:
            parts.append(name + " " + " ".join(handle.read().split()))
    return "sha256:" + hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def tech_plan_problems(doc, folder):
    """The plan as `tech` leaves it: frontmatter and `## Technical Decisions` (each with its why); the tickets are `build`'s."""
    out, front = [], doc["front"]
    if not CHG_ID.fullmatch(front.get("id", "")):
        out.append(problem("bad-id", id=front.get("id")))
    elif front["id"] != folder:
        out.append(problem("id-not-folder", id=front["id"], folder=folder))
    out += [problem("missing-frontmatter", key=k) for k in ("title", "description") if not front.get(k)]
    if spec_section(doc, "Technical Decisions") is None:
        out.append(problem("missing-decisions-section"))
    seen = set()
    for b in spec_blocks(doc, "Technical Decisions"):
        if not re.fullmatch(r"D\d+", b["id"]):
            out.append(problem("bad-decision-id", id=b["id"]))
        if b["id"] in seen:
            out.append(problem("duplicate-decision-id", id=b["id"]))
        seen.add(b["id"])
        if not (bullet_value(b, "why") or "").strip():
            out.append(problem("decision-without-why", id=b["id"]))
    return out


def decisions_text(doc):
    """The decisions of a plan as one comparable string."""
    return "|".join(" ".join(" ".join([b["id"], b["name"], b["prose"]] + [f"{x.get('key')}={x.get('value')}" for x in b["bullets"]]).split()) for b in spec_blocks(doc, "Technical Decisions"))


def critical_tickets(tickets, critical_paths):
    """The ids of the tickets whose `allowed_paths` meet a `critical_paths` glob of the project: they get a ticket gate, imposed by code."""
    return sorted(t["id"] for t in tickets if any(globs_overlap(p, c) for p in t["paths"] for c in critical_paths))


def plan_problems(doc, folder, change=None, wiki=None, deltas=None, apps=None, design=None, components=None):
    """`changes/<ID>/plan.md` against what surrounds it. `change` is the parsed change.md (required: a change with `skip_specs: true` has no delta of the wiki), `wiki` {capability: parsed file}, `deltas` {capability: parsed delta},
    `apps` the app ids of the overview (vocabulary of `scope`), `design` the set of token and component ids of the design system, `components` {component entry id: its `applies_to` globs and template `files`} (None: not checked)."""
    out, front = [], doc["front"]
    wiki, deltas = wiki or {}, deltas or {}
    if not CHG_ID.fullmatch(front.get("id", "")):
        out.append(problem("bad-id", id=front.get("id")))
    elif front["id"] != folder:
        out.append(problem("id-not-folder", id=front["id"], folder=folder))
    for key in ("title", "description"):
        if not front.get(key):
            out.append(problem("missing-frontmatter", key=key))
    if change is None:
        out.append(problem("plan-without-change"))
    skip = change is not None and change["front"].get("skip_specs") == "true"
    if skip and deltas:
        out.append(problem("delta-in-skip-specs-change"))
    # decisions
    decisions = {}
    for b in spec_blocks(doc, "Technical Decisions"):
        if not re.fullmatch(r"D\d+", b["id"]):
            out.append(problem("bad-decision-id", id=b["id"]))
        if b["id"] in decisions:
            out.append(problem("duplicate-decision-id", id=b["id"]))
        decisions[b["id"]] = b
        if not (bullet_value(b, "why") or "").strip():
            out.append(problem("decision-without-why", id=b["id"]))
    tickets = plan_tickets(doc)
    ids = [t["id"] for t in tickets]
    if not spec_blocks(doc, "Tickets"):
        out.append(problem("no-tickets"))
    seen = set()
    for t in tickets:
        if t["id"] in seen:
            out.append(problem("duplicate-ticket-id", ticket=t["id"]))
        seen.add(t["id"])
    # blocks
    blocks = {cap: wiki_requirements(d) for cap, d in wiki.items()}
    blocks_with_delta = {cap: dict(blocks.get(cap, {})) for cap in set(blocks) | set(deltas)}
    delta_scn = {}
    for cap, d in deltas.items():
        ops = delta_operations(d)
        for op in ("ADDED", "MODIFIED"):
            for b in ops[op]:
                blocks_with_delta[cap][b["id"]] = b
                delta_scn.update({f"{cap}#{c['id']}": c for c in b["children"] if c["type"] == "Scenario"})
    plan_sc = set(delta_scn)
    covered, by_e2e = set(), set()
    for t in tickets:
        tag = {"ticket": t["id"]}
        if not TCK_ID.fullmatch(t["id"]):
            out.append(problem("bad-ticket-id", **tag))
        if not (t["layer"] or t["scope"]):
            out.append(problem("ticket-without-layer", **tag))
        if t["scope"] and apps is not None and t["scope"] not in apps:
            out.append(problem("scope-not-an-app", **tag, scope=t["scope"]))
        if t["kind"] not in spec_formats()["ticket_kinds"]:
            out.append(problem("bad-ticket-kind", **tag, value=t["kind"]))
        legacy = t["done"] == "legacy"
        if not t["check"].strip():
            out.append(problem("ticket-without-check", **tag))
        if not t["paths"]:
            out.append(problem("ticket-without-paths", **tag))
        if not legacy and not t["do"]:
            out.append(problem("ticket-without-do", **tag))
        if not legacy and not t["exit"]:
            out.append(problem("ticket-without-exit", **tag))
        out += [problem("ambiguous-word", **tag, word=w) for w in ambiguous_in(t["exit"])]
        out += [problem("unknown-dependency", **tag, depends=d) for d in t["depends_on"] if d not in ids]
        out += [problem("unknown-decision", **tag, decision=d) for d in t["decisions"] if d not in decisions]
        if t["done"] not in ("", "legacy"):
            out.append(problem("bad-done", **tag, value=t["done"]))
        if t["gate"] not in ("", "human"):
            out.append(problem("bad-gate", **tag, value=t["gate"]))
        for ref in t["covers"]:
            got = covers_scenarios(ref, blocks_with_delta)
            if got is None:
                out.append(problem("unknown-ref", **tag, ref=ref))
                continue
            covered.update(got)
        if design is not None:
            out += [problem("design-system-missing", **tag, element=e) for e in t["design"] if e not in design]
        if t["components"] and t["kind"] == "e2e":
            out.append(problem("e2e-ticket-with-component", **tag))
        for words in t["components"]:
            if len(words) != 2 or not COMPONENT_NAME.fullmatch(words[1]):
                out.append(problem("bad-component", **tag, value=" ".join(words)))
            elif components is not None and words[0] not in components:
                out.append(problem("unknown-component", **tag, component=words[0]))
            elif components is not None and not any(globs_overlap(p, g) for p in t["paths"] for g in components[words[0]]["applies_to"]):
                out.append(problem("component-outside-paths", **tag, component=words[0]))
            elif components is not None:
                for path in components[words[0]]["files"]:
                    path = fill_name(path, words[1])
                    if not (t["kind"] == "code" and is_test_path(path)) and not path_allowed(path, t["paths"]):
                        out.append(problem("template-outside-paths", **tag, component=words[0], path=path))
    # the closure and cycles
    direct = {t["id"]: [d for d in t["depends_on"] if d in ids] for t in tickets}
    if has_cycle(direct):
        out.append(problem("dependency-cycle"))
        closure = {}
    else:
        closure = depends_closure(tickets)
    # decisions implemented
    used = {d for t in tickets for d in t["decisions"]}
    out += [problem("decision-not-implemented", id=d) for d in decisions if d not in used]
    # coverage of the change's scenarios
    if skip:
        out += [problem("technical-covers-new-scenario", scenario=s) for s in sorted(covered & plan_sc)]
    required = set() if skip else set(plan_sc)
    out += [problem("scenario-not-covered", scenario=s) for s in sorted(required - covered)]
    # e2e
    scenario_by = {}
    for cap, reqs in blocks_with_delta.items():
        for r in reqs.values():
            for c in r["children"]:
                if c["type"] == "Scenario":
                    scenario_by[f"{cap}#{c['id']}"] = [v for k, v in scenario_lines(c) if k == "BY"]
    pool = covered if skip else set(plan_sc)
    e2e_needed = {s for s in pool if "e2e" in scenario_by.get(s, [])}
    e2e = [t for t in tickets if t["kind"] == "e2e"]
    if e2e_needed:
        if len(e2e) != 1:
            out.append(problem("e2e-ticket-count", count=len(e2e)))
        for t in e2e[:1]:
            others = {x["id"] for x in tickets if x["id"] != t["id"]}
            if closure and others - closure.get(t["id"], set()):
                out.append(problem("e2e-not-last", ticket=t["id"], missing=sorted(others - closure[t["id"]])))
            got = set()
            for ref in t["covers"]:
                got.update(covers_scenarios(ref, blocks_with_delta) or [])
            out += [problem("e2e-not-covered", ticket=t["id"], scenario=s) for s in sorted(e2e_needed - got)]
    elif e2e:
        out.append(problem("e2e-ticket-without-scenario", ticket=e2e[0]["id"]))
    # parallel disjointness
    live = [t for t in tickets if t["done"] != "legacy"]
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if b["id"] in closure.get(a["id"], ()) or a["id"] in closure.get(b["id"], ()) or set(a["locks"]) & set(b["locks"]):
                continue
            if any(globs_overlap(x, y) for x in a["paths"] for y in b["paths"]):
                out.append(problem("overlap-without-dependency", tickets=[a["id"], b["id"]]))
    # corrections
    for t in [ticket_view(b) for b in spec_blocks(doc, "Corrections")]:
        if t["source"] not in ("review", "ci", "gate"):
            out.append(problem("bad-correction-source", ticket=t["id"], value=t["source"]))
    return out
