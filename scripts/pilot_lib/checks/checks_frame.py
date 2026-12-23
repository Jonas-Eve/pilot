"""The code checks of the technical frame."""
import os
import re
from .core import problem
from .context import Ctx
from .registry import check, condition
from .docs import overview_problems
from .cycle import gate_verdict, record_reasons
from .frame import committed_text, csv, decision_text, frame_entries, frame_gate, frame_rules, guideline_paths, jsonarg, raw_texts, unstated_values
from .checks_source import spec_capability, spec_guideline


@check("technical-frame.check")
def frame_check(ctx):
    """--arg entries=<csv of architecture paths: guidelines, components, runbooks, the overview> [--arg intent=<text>]
    Each entry is valid in its format (`guideline_problems`, `overview_problems`) and a guideline's or a component's id is its file name; the intent is not empty; with `intent`, a number or a quoted text of a decision, a rule or a component's `Use when` that neither the intent nor a guideline the run does not write states is `value-not-in-intent`."""
    problems, written = [], set(csv(ctx, "entries"))
    for rel, doc in frame_entries(ctx):
        if rel == "architecture/OVERVIEW.md":
            problems += [dict(p, entry=rel) for p in overview_problems(doc, ctx.root)]
        elif re.match(r"architecture/(apps/[^/]+/)?guidelines/[^/]+\.md$", rel):
            problems += spec_guideline(Ctx({"entries": rel}, ctx.root, {}, None))
        else:
            problems.append(problem("not-an-expected-entry", entry=rel, expected=["architecture/OVERVIEW.md", "architecture/guidelines/<topic>.md"]))
    if not str(ctx.args.get("intent", "x")).strip():
        problems.append(problem("intent-missing"))
    elif ctx.args.get("intent"):
        others = [os.path.relpath(p, ctx.root).replace(os.sep, "/") for p in guideline_paths(ctx.root)]
        source = str(ctx.args["intent"]) + "\n" + raw_texts(ctx.root, [r for r in others if r not in written]) + "\n".join(committed_text(ctx.root, rel) for rel in written)  # the guidelines the run does not write, and what a guideline it rewrites already stated
        for rel, doc in frame_entries(ctx):
            if rel != "architecture/OVERVIEW.md" and doc["front"].get("kind") in ("guideline", "component"):
                problems += [problem("value-not-in-intent", entry=rel, value=v, hint="state it in the intent, ask a QUESTION, or `run advance --override` with a reason") for v in unstated_values(decision_text(doc), source)]
    return problems


@condition("technical-frame.rules-required")
@check("technical-frame.rules-required")
def rules_required(ctx):
    """--arg entries=<csv of architecture paths>: ok when an entry among them has a rule `by: rule` (a rule to implement), else `no-rule-to-implement`."""
    return [] if "rule" in frame_rules(ctx).values() else [problem("no-rule-to-implement")]


@condition("technical-frame.gate-required")
@check("technical-frame.gate-required")
def frame_gate_required(ctx):
    """--arg entries: gate 1. Under `always` it opens; under `smart` on a challenge, an assumption, a rework, or a rule `by: rule` (it will block every following PR)."""
    return frame_gate(ctx, "gate", True)


@condition("technical-frame.gate-2-required")
@check("technical-frame.gate-2-required")
def frame_gate_2_required(ctx):
    """--arg entries: gate 2, only with a rule to implement (`rules-required`); then ruled by the mode `gate` like gate 1."""
    return frame_gate(ctx, "gate-2", "rule" in frame_rules(ctx).values()) if "rule" in frame_rules(ctx).values() else [problem("no-rule-to-implement")]


@check("wiki-init.check")
def wiki_init_check(ctx):
    """--arg entries=<csv of wiki capability paths>: each is a valid capability (`spec.capability`), under `wiki/` and not `verified.json` (`verified-written`: nothing is verified before a recette), each requirement has a scenario."""
    rels = csv(ctx, "entries")
    out = [problem("verified-written", entry=r) for r in rels if os.path.basename(r) == "verified.json"]
    rels = [r for r in rels if os.path.basename(r) != "verified.json"]
    out += [problem("not-a-capability", entry=r) for r in rels if not re.fullmatch(r"wiki/[a-z0-9-]+\.md", r)]
    rels = [r for r in rels if re.fullmatch(r"wiki/[a-z0-9-]+\.md", r)]
    out += spec_capability(Ctx({"entries": ",".join(rels)}, ctx.root, {}, None))
    return out


@condition("wiki-init.gate-required")
@check("wiki-init.gate-required")
def wiki_init_gate_required(ctx):
    """Gate: under `always` it opens; under `smart` on an assumption, a rework or an escalation (the judge already demands the evidence of each requirement)."""
    return gate_verdict(ctx, "wiki-init", lambda: record_reasons(ctx))


@check("technical-frame.check-2")
def rule_check(ctx):
    """--arg entries=<csv of guideline or component paths> --arg results=<json: rules [{id, of}], examples [{id, of, ok}], violation_detected>: each rule `by: rule` (`api-errors#R1`) has a rule of the project"""
    res, problems = jsonarg(ctx, "results"), []
    rules = frame_rules(ctx)
    by_rule = {i for i, by in rules.items() if by == "rule"}
    covered = {r.get("of") for r in res.get("rules", [])}
    problems += [problem("rule-without-implementation", id=i) for i in sorted(by_rule - covered)]
    problems += [problem("implementation-without-rule", id=r.get("id")) for r in res.get("rules", []) if r.get("of") not in rules]
    problems += [problem("example-fails", id=e.get("id")) for e in res.get("examples", []) if not e.get("ok")]
    if not res.get("rules"):
        problems.append(problem("empty-rule"))
    if not res.get("violation_detected"):
        problems.append(problem("injected-violation-not-detected"))
    return problems
