"""The code checks of the need and build workflows."""
import glob
import os
import re
from .core import problem
from .registry import check, condition
from .grammar import read_spec, scenario_lines, spec_section
from .delta import delta_operations, wiki_requirements
from .plan import covers_scenarios, critical_tickets, plan_tickets
from .docs import vision_problems
from .project import changes_dir, wiki_specs
from .changemech import change_merge, change_stamp, critical_paths_of, git_ticket_states, read_text, ticket_schedule
from .cycle import change_claim_problems, change_docs, delta_summary, gate_verdict, read_state, record_reasons, smart_limit
from .frame import csv, unstated_values
from .checks_source import spec_change, spec_plan


@check("need.check")
def need_check(ctx):
    """--arg change=<CHG id> [--arg need=<the request and the need, text>] [--arg parcours=a,b]: the change is a valid draft (`spec.change`), its VISION.md valid, no number or quoted text in a scenario that neither the
    need nor the wiki states (`value-not-in-need`), each parcours of the accepted prototype named in a scenario."""
    cid, folder = changes_dir(ctx)
    doc = read_spec(os.path.join(folder, "change.md")) if os.path.isfile(os.path.join(folder, "change.md")) else None
    if doc is None:
        return [problem("change-not-found", id=cid)]
    problems = spec_change(ctx)
    if doc["front"].get("status") != "draft":
        problems.append(problem("status-not-draft", status=doc["front"].get("status")))
    vision = os.path.join(folder, "VISION.md")
    if os.path.isfile(vision):
        problems += [dict(p, entry="VISION.md") for p in vision_problems(read_spec(vision))]
    _cid, _plan, _change, deltas = change_docs(ctx, cid)
    texts = [(cap, b["id"], " ".join(v for _k, v in scenario_lines(c)) + " " + b["prose"]) for cap, d in deltas.items() if cap != "personas"
             for op in ("ADDED", "MODIFIED") for b in delta_operations(d)[op] for c in b["children"] if c["type"] == "Scenario"]
    if ctx.args.get("need"):
        existing = "\n".join(read_text(p) for p in glob.glob(os.path.join(ctx.root, "wiki", "*.md")))
        source = str(ctx.args["need"]) + "\n" + existing
        for cap, rid, text in texts:
            problems += [problem("value-not-in-need", capability=cap, requirement=rid, value=v, hint="state it in the need, ask a QUESTION, or `run advance --override` with a reason") for v in unstated_values(text, source)]
    everything = " ".join(t for _c, _r, t in texts).lower()
    problems += [problem("parcours-not-covered", parcours=p) for p in csv(ctx, "parcours") if p.lower() not in everything]
    if doc["front"].get("skip_specs") == "true":  # a requirement the Intent cites (a bug against it) must exist in the wiki
        blocks = {cap: wiki_requirements(d) for cap, d in wiki_specs(ctx.root).items()}
        intent = spec_section(doc, "Intent")
        problems += [problem("intent-cites-unknown-requirement", ref=ref) for ref in sorted(set(re.findall(r"[a-z0-9][a-z0-9-]*#R\d+(?:\.\d+)?", (intent or {}).get("prose", ""))))
                     if covers_scenarios(ref, blocks) is None]
    return problems


@check("need.stamp")
def need_stamp(ctx):
    """--arg change=<CHG id>: writes the `base` fingerprints of the change's MODIFIED / REMOVED blocks from the current wiki (an action: the only writer of them)."""
    change_stamp(ctx.root, ctx.need("change"))
    return []


@condition("need.gate-required")
@check("need.gate-required")
def need_gate_required(ctx):
    """--arg change=<CHG id>: gate F. Under `always` it opens; under `smart` when the change is `skip_specs`, the audit had a delta (a challenge), an assumption, a rework, a MODIFIED or REMOVED block, or more requirements than `smart.requirements`."""
    def why():
        out = record_reasons(ctx)
        _cid, _plan, _change, deltas = change_docs(ctx)
        added, modified, removed = delta_summary(deltas)
        if (_change or {"front": {}})["front"].get("skip_specs") == "true":  # nothing else would show the human that the need was judged technical
            out.append("skip-specs")
        if modified or removed:
            out.append("modified-or-removed")
        if added + modified + removed > smart_limit(read_state(ctx.root), "requirements"):
            out.append("many-requirements")
        return out
    return gate_verdict(ctx, "need", why)


@check("build.claim")
def build_claim(ctx):
    """--arg change=<CHG id>: the change is eligible for build: a functional change is `approved`, a stacked change's `depends_on` is merged (else `depends-on-open`: the run waits)."""
    return change_claim_problems(ctx.root, ctx.need("change"))


@condition("build.plan-missing")
@check("build.plan-missing")
def plan_missing(ctx):
    """--arg change=<CHG id>: the plan phase applies (ok) when the change has no valid plan; a valid one (`spec.plan` passes) skips it: `plan-exists`, unless this run wrote it."""
    cid = ctx.need("change")
    if not os.path.isfile(os.path.join(ctx.root, "changes", cid, "plan.md")):
        return []
    if any(h.get("step") == "write" and h.get("result") != "skip" for h in (ctx.record or {}).get("history") or []):
        return []  # this run wrote the plan: its checks, judge and validator still apply
    return [problem("plan-exists", reason="a valid plan already exists")] if not spec_plan(ctx) else []


@check("build.plan-check")
def plan_check_v14(ctx):
    """--arg change=<CHG id>: the plan against the change, the wiki, the overview and the design system (`spec.plan`), a `critical` ticket list as info."""
    out = spec_plan(ctx)
    cid, plan, _change, _deltas = change_docs(ctx)
    if plan is not None:
        crit = critical_tickets(plan_tickets(plan), critical_paths_of(read_state(ctx.root)))
        if crit:
            out.append(problem("critical-tickets", info=True, tickets=crit))
    return out


@condition("build.plan-gate-required")
@check("build.plan-gate-required")
def plan_gate_required(ctx):
    """--arg change=<CHG id>: gate T on the plan. `always` opens; `smart` on an assumption, a rework, more tickets than `smart.tickets`, several layers, or a ticket in `critical_paths`."""
    def why():
        out = record_reasons(ctx)
        _cid, plan, _change, _deltas = change_docs(ctx)
        tickets = plan_tickets(plan) if plan else []
        if len(tickets) > smart_limit(read_state(ctx.root), "tickets"):
            out.append("many-tickets")
        if len({t["layer"] or t["scope"] for t in tickets}) > 1:
            out.append("several-layers")
        if critical_tickets(tickets, critical_paths_of(read_state(ctx.root))):
            out.append("critical-path")
        return out
    return gate_verdict(ctx, "plan", why)


@condition("build.tickets-done")
@check("build.tickets-done")
def tickets_done(ctx):
    """--arg change=<CHG id> [--arg failed=<csv>]: every ticket of the plan is merged on the change branch (ok), else `tickets-open` lists those not done, `tickets-failed` those the run records say failed."""
    _cid, plan, _change, _deltas = change_docs(ctx)
    tickets = plan_tickets(plan) if plan else []
    done, claimed = git_ticket_states(ctx.root, ctx.need("change"), tickets)
    sched = ticket_schedule(tickets, done, csv(ctx, "failed"), claimed)
    if sched["complete"]:
        return []
    out = [problem("tickets-open", tickets=[t["id"] for t in tickets if t["id"] not in sched["done"]], launch=sched["launch"], running=sched["running"])]
    if sched["failed"] or sched["blocked"]:
        out.append(problem("tickets-failed", failed=sched["failed"], blocked=sorted(sched["blocked"])))
    return out


@check("build.merge-delta")
def build_merge_delta(ctx):
    """--arg change=<CHG id>: an action. Merges the change's deltas into the wiki and removes `changes/<ID>/` (all or nothing: a `base` that moved is `base-changed`, the run goes back to the need)."""
    out = change_merge(ctx.root, ctx.need("change"))
    return [] if out.get("ok") else out.get("problems") or [problem(out.get("reason", "merge-refused"))]


@condition("build.final-gate-required")
@check("build.final-gate-required")
def final_gate_required(ctx):
    """--arg change=<CHG id>: the final gate T. `always` opens; `smart` on an escalation, an assumption, a rework, or a scenario the change verifies `BY judgment`."""
    def why():
        out = record_reasons(ctx)
        _cid, _plan, _change, deltas = change_docs(ctx, history=True)  # the merged delta already removed the folder
        for d in deltas.values():
            for blocks in delta_operations(d).values():
                if any("judgment" in [v for k, v in scenario_lines(c) if k == "BY"] for b in blocks for c in b["children"] if c["type"] == "Scenario"):
                    out.append("judgment")
                    return out
        return out
    return gate_verdict(ctx, "final", why)
