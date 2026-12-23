"""Helpers of the ticket workflow."""
import glob
import os
import subprocess
from .context import BadArg
from .lexical import globs_overlap
from .grammar import as_list, read_spec, scenario_lines
from .delta import delta_operations, wiki_requirements
from .plan import covers_scenarios, plan_tickets
from .project import wiki_specs
from .cycle import change_docs


# -- the ticket workflow (a child run) --------------------------------------------------------------------------
def ticket_context(ctx):
    """(change id, ticket id, ticket view, plan, wiki, deltas) of `--arg ticket=<CHG-nnn/TCK-nn>`."""
    key = ctx.need("ticket")
    cid, _, tid = key.partition("/")
    cid, plan, change, deltas = change_docs(ctx, cid)
    if plan is None:
        raise BadArg("ticket", f"no plan in changes/{cid}")
    ticket = next((t for t in plan_tickets(plan) if t["id"] == tid), None)
    if ticket is None:
        raise BadArg("ticket", f"no ticket {tid} in the plan of {cid}")
    return cid, tid, ticket, plan, wiki_specs(ctx.root), deltas


def ticket_scenarios(ticket, wiki, deltas):
    """{`capability#R4.1`: {"by": [..], "block": scenario}} of the scenarios a ticket covers (the delta's version of a requirement wins over the wiki's)."""
    blocks = {cap: wiki_requirements(d) for cap, d in wiki.items()}
    for cap, d in deltas.items():
        for op in ("ADDED", "MODIFIED"):
            for b in delta_operations(d)[op]:
                blocks.setdefault(cap, {})[b["id"]] = b
    out = {}
    for ref in ticket["covers"]:
        for sid in covers_scenarios(ref, blocks) or []:
            cap, _, scn = sid.partition("#")
            block = next((c for c in blocks[cap][scn.split(".")[0]]["children"] if c["id"] == scn), None)
            out[sid] = {"by": [v for k, v in scenario_lines(block) if k == "BY"] if block else [], "block": block}
    return out


def applicable_guidelines(root, paths):
    """{id: parsed} of the guidelines and components (`architecture/guidelines/*.md` and an app's) whose `applies_to` globs overlap `paths`."""
    found = {}
    for path in sorted(glob.glob(os.path.join(root, "architecture", "guidelines", "*.md")) + glob.glob(os.path.join(root, "architecture", "apps", "*", "guidelines", "*.md"))):
        doc = read_spec(path)
        if doc["front"].get("kind") in ("guideline", "component") and any(globs_overlap(g, p) for g in as_list(doc["front"].get("applies_to")) for p in paths):
            found[doc["front"].get("id", os.path.basename(path)[:-3])] = doc
    return found


def _remote(root):
    return subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True, text=True).returncode == 0
