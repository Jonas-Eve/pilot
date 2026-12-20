"""Wait conditions, evaluated by the engine at entry and at each resume."""
import os
import subprocess
from .core import problem
from .validators import read_doc
from .lexical import globs_overlap
from .registry import condition
from .grammar import parse_spec
from .plan import plan_tickets
from .project import change_folder_on_main, open_change_paths
from .changemech import GATE_MODES, gate_mode, git_ticket_states
from .cycle import change_docs, read_state
from .frame import CHILD_OK
from .tickets import ticket_context
from .checks_ticket import ticket_check


@condition("child-ended")
def child_ended(ctx):
    """The run (its `wait.run`) waits for a child of `waits_on.workflow` (a run whose `parent` it is): ok once the child ended with a result in `CHILD_OK`. A child still running is `child-running`, none yet `child-not-started`, one that ended otherwise `child-not-accepted`: it never resumes its parent."""
    rec = ctx.record or {}
    me, want = (rec.get("wait") or {}).get("run"), (rec.get("waits_on") or {}).get("workflow")
    kids = [i for i in (ctx.machine.list_runs() if ctx.machine else []) if i["record"].get("parent") == me and i["record"].get("workflow") == want]
    if not kids:
        return [problem("child-not-started", workflow=want)]
    if any(k["record"].get("state") == "done" and k["record"].get("result") in CHILD_OK for k in kids):
        return []
    last = kids[-1]
    if last["record"].get("state") != "done":
        return [problem("child-running", run=last["run"])]
    return [problem("child-not-accepted", run=last["run"], result=last["record"].get("result"))]


@condition("design-system-exists")
def design_system_exists(ctx):
    """The project has a design system: `architecture/design-system.md` with at least one token."""
    try:
        if read_doc(os.path.join(ctx.root, "architecture", "design-system.md"))["sections"].get("Tokens"):
            return []
    except (OSError, ValueError, KeyError):
        pass
    return [problem("design-system-missing")]


@condition("ticket.implement-applies")
def ticket_implement_applies(ctx):
    """A code ticket with no `from` branch starts at `implement`; one whose branch already carries work (a `from` branch, a replay) starts at `check`."""
    ticket = ticket_context(ctx)[2]
    return [] if ticket["kind"] == "code" and not ticket["from"] else [problem("implement-skipped", reason="e2e ticket" if ticket["kind"] != "code" else "the branch already carries work")]


@condition("ticket.e2e-applies")
def ticket_e2e_applies(ctx):
    return [] if ticket_context(ctx)[2]["kind"] == "e2e" else [problem("not-an-e2e-ticket")]


@condition("ticket.deps-merged")
def ticket_deps_merged_v14(ctx):
    """Every dependency of the ticket is merged on `change/<ID>` (a `done: legacy` one is)."""
    cid, tid, ticket, plan, _wiki, _deltas = ticket_context(ctx)
    tickets = plan_tickets(plan)
    done, _claimed = git_ticket_states(ctx.root, cid, tickets)
    legacy = {t["id"] for t in tickets if t["done"] == "legacy"}
    return [problem("depends-on-open", ticket=d) for d in ticket["depends_on"] if d not in done and d not in legacy]


@condition("build.deps-merged")
def build_deps_merged(ctx):
    """The change this one stacks on (`depends_on`) is merged: its folder is gone from origin/main (a leftover branch never counts)."""
    cid = ctx.need("change")
    _cid, plan, change, _deltas = change_docs(ctx, cid)
    dep = ((change or plan or {"front": {}})["front"].get("depends_on")) or ""
    if not dep:
        return []
    return [problem("depends-on-open", change=dep)] if change_folder_on_main(ctx.root, dep) else []


@condition("build.no-open-overlap")
def build_no_open_overlap(ctx):
    """--arg change=<CHG id>: no open change with a smaller id has a ticket whose `allowed_paths` overlap this plan's (`overlap-with-open-change`: the run waits until it is merged; the smaller id goes
    first, so two overlapping changes never wait on each other). The plan is read from `change/<ID>`, as `build.branch` pushed it; only changes whose plan is on origin are compared: a smaller change not yet planned is not seen)."""
    cid = ctx.need("change")
    shown = ""
    for ref in (f"origin/change/{cid}", f"change/{cid}"):
        got = subprocess.run(["git", "show", f"{ref}:changes/{cid}/plan.md"], cwd=ctx.root, capture_output=True, text=True)
        if got.returncode == 0:
            shown = got.stdout
            break
    if not shown:
        return []
    mine = [t for t in plan_tickets(parse_spec(shown)) if t["done"] != "legacy"]
    out = []
    for ref, globs in sorted(open_change_paths(ctx.root, cid).items()):
        other = ref.rsplit("/", 1)[-1]
        if int(other[4:]) < int(cid[4:]):
            out += [problem("overlap-with-open-change", change=other, ticket=t["id"]) for t in mine if any(globs_overlap(x, y) for x in t["paths"] for y in globs)]
    return out


@condition("build.direction-asked")
def build_direction_asked(ctx):
    """The plan's direction is asked (ok) only under the mode `always` when none was given at launch (`direction` in the run's data); a given one is used as is, `never` asks nothing, `smart` leaves it to the audit."""
    if (ctx.run or {}).get("direction"):
        return [problem("direction-given")]
    state = read_state(ctx.root)
    mode = (ctx.run or {}).get("gate") if (ctx.run or {}).get("gate") in GATE_MODES else gate_mode(state)
    return [] if mode == "always" else [problem("direction-not-asked", mode=mode)]


@condition("ticket.entry-points-unexplained")
def ticket_entry_points(ctx):
    """The ticket judge applies when the source scan found entry points no scenario or decision states."""
    return [] if any(p["code"] == "entry-point-unexplained" for p in ticket_check(ctx)) else [problem("no-entry-point-to-judge")]
