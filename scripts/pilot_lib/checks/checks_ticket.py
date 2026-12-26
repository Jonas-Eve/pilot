"""The code checks of the ticket workflow (a child run)."""
import os
import re
import subprocess
import tempfile
from .core import DESIGN_FILE, problem
from .lexical import globs_overlap, path_allowed
from .registry import check, condition
from .grammar import bullet_value, parse_spec, read_spec, scenario_lines, spec_blocks
from .plan import critical_tickets, depends_closure, plan_tickets
from .docs import rule_refs
from .changemech import critical_paths_of, git_ticket_states
from .cycle import change_docs, gate_verdict, read_state, record_reasons
from .project import rendered_templates
from .source import added_source_lines, is_test_path, without_template_lines, unexplained_entry_points, unexplained_literals
from .frame import command_problems, command_targets, git_diff_paths, is_generated_index, jsonarg, project_command, run_project_command, tautological_lines, test_ref_problem
from .tickets import _remote, applicable_guidelines, ticket_context, ticket_scenarios


@check("ticket.claim")
def ticket_claim(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn>: the ticket is in the plan, not done, its dependencies are merged on the change branch (`depends-on-open`: the run waits), and no ticket another child claimed overlaps its
    `allowed_paths` without a dependency or a shared lock (`claim-overlap`)."""
    cid, tid, ticket, plan, _wiki, _deltas = ticket_context(ctx)
    tickets = plan_tickets(plan)
    done, claimed = git_ticket_states(ctx.root, cid, tickets)
    out = []
    if ticket["done"] == "legacy" or tid in done:
        out.append(problem("already-done", ticket=tid))
    out += [problem("depends-on-open", ticket=d) for d in ticket["depends_on"] if d not in done and not next((t for t in tickets if t["id"] == d and t["done"] == "legacy"), None)]
    closure = depends_closure(tickets)
    for other in tickets:
        if other["id"] in claimed and other["id"] != tid and other["id"] not in closure.get(tid, ()) and tid not in closure.get(other["id"], ()) and not set(other["locks"]) & set(ticket["locks"]):
            if any(globs_overlap(a, b) for a in ticket["paths"] for b in other["paths"]):
                out.append(problem("claim-overlap", ticket=other["id"]))
    return out


def _checkout_change(root, cid, ref):
    """Leave the tree detached on `ref` (the change's branch). A file of `changes/<ID>/` this tree wrote (untracked or modified), identical to the branch's,
    would block git: it is put back first. The error text, or None."""
    listed = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--no-renames", "--", f"changes/{cid}", "architecture", DESIGN_FILE, "wiki"], cwd=root, capture_output=True, text=True).stdout
    for line in listed.splitlines():
        flag, path = line[:2], line[3:]
        full = os.path.join(root, path)
        there = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=root, capture_output=True)
        if there.returncode or not os.path.isfile(full):
            continue
        with open(full, "rb") as handle:
            if there.stdout != handle.read():
                continue
        if flag == "??":
            os.remove(full)
        else:
            subprocess.run(["git", "checkout", "-q", "HEAD", "--", path], cwd=root, capture_output=True)
    moved = subprocess.run(["git", "checkout", "-q", "--detach", ref], cwd=root, capture_output=True, text=True)
    return None if moved.returncode == 0 else moved.stderr.strip()[-200:]


def restore_change(root, cid):
    """Once `build.merge-delta` removed `changes/<ID>/` from `change/<ID>`, a build sent back for corrections gets it back: the folder and the wiki files
    the delta changed, as they were, committed on the branch and written in this tree (the delta is merged again later). [] or the problem."""
    remote = _remote(root)
    def git(*a):
        return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True)
    if remote:
        git("fetch", "-q", "origin")
    refs = [r for r in ((f"origin/change/{cid}",) if remote else ()) + (f"change/{cid}",) if not git("rev-parse", "--verify", "-q", r).returncode]
    if not refs:
        return []
    ref = refs[0]
    if len(refs) == 2 and not git("merge-base", "--is-ancestor", refs[0], refs[1]).returncode:
        ref = refs[1]
    if not git("cat-file", "-e", f"{ref}:changes/{cid}/plan.md").returncode:
        return []
    gone = git("log", "-1", "--diff-filter=D", "--format=%H", ref, "--", f"changes/{cid}/plan.md").stdout.strip()
    if not gone:
        return []
    files = {p: git("show", f"{gone}^:{p}").stdout for p in git("ls-tree", "-r", "--name-only", f"{gone}^", "--", f"changes/{cid}").stdout.split()}
    for path in git("diff", "--name-only", "--no-renames", f"{gone}^", gone, "--", "wiki").stdout.split():
        was = git("show", f"{gone}^:{path}")
        files[path] = None if was.returncode else was.stdout
    if ref == f"change/{cid}" and remote:
        git("push", "-q", "origin", f"{ref}:refs/heads/change/{cid}")
        git("fetch", "-q", "origin")
    failed = commit_files(root, cid, files, True, f"chore(pilot): {cid} back for corrections")
    if failed:
        return failed
    write_files(root, files)
    return []


@check("build.branch")
def build_branch(ctx):
    """--arg change=<CHG id>: an action, after the split. Creates `change/<ID>` from the default branch when it does not exist (resume: it is kept) with `changes/<ID>/plan.md` committed on it, and pushes it
    (the tickets' trees start from it). On an existing branch, a `plan.md` of this tree that only adds tickets to the branch's (correction tickets) is committed and pushed to it (`plan-updated`)."""
    cid = ctx.need("change")
    root, remote = ctx.root, _remote(ctx.root)
    plan = os.path.join(root, "changes", cid, "plan.md")
    if remote:
        subprocess.run(["git", "fetch", "-q", "origin"], cwd=root, capture_output=True)
    have = subprocess.run(["git", "rev-parse", "--verify", "-q", f"refs/remotes/origin/change/{cid}" if remote else f"refs/heads/change/{cid}"], cwd=root, capture_output=True).returncode == 0
    if have:
        source = f"origin/change/{cid}" if remote else f"change/{cid}"
        there = subprocess.run(["git", "show", f"{source}:changes/{cid}/plan.md"], cwd=root, capture_output=True, text=True)
        added = set()
        if os.path.isfile(plan) and there.returncode == 0:
            mine = {t["id"] for t in plan_tickets(read_spec(plan))}
            theirs = {t["id"] for t in plan_tickets(parse_spec(there.stdout))}
            added = mine - theirs if theirs <= mine else set()
        if there.returncode and not os.path.isfile(plan):
            return [problem("plan-missing", change=cid)]
        if not added:
            return [problem("branch-exists", info=True, branch=f"change/{cid}")]
    if not os.path.isfile(plan):
        return [problem("plan-missing", change=cid)]
    failed = commit_plan(root, cid, read_text(plan), have, f"chore(pilot): the plan of {cid}")
    if failed:
        return failed
    return [problem("plan-updated", info=True, tickets=sorted(added)) if have else problem("branch-created", info=True, branch=f"change/{cid}")]


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def commit_plan(root, cid, text, have, message):
    """`commit_files` of `changes/<ID>/plan.md` alone."""
    return commit_files(root, cid, {f"changes/{cid}/plan.md": text}, have, message)


def write_files(root, files):
    """{path: text, or None to delete} written under `root`."""
    for path, text in files.items():
        full = os.path.join(root, path)
        if text is None:
            if os.path.isfile(full):
                os.remove(full)
            continue
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as handle:
            handle.write(text)


def commit_files(root, cid, files, have, message):
    """Commit `files` ({path: text or None}) on `change/<ID>` (made from the default branch unless `have`) and push it, in a throwaway worktree. [] or the problem."""
    remote = _remote(root)
    base = (f"origin/change/{cid}" if remote else f"change/{cid}") if have else next((r for r in (("origin/main", "origin/master") if remote else ()) + ("main", "master") if subprocess.run(["git", "rev-parse", "--verify", "-q", r], cwd=root, capture_output=True).returncode == 0), None)
    if base is None:
        return [problem("no-default-branch")]
    with tempfile.TemporaryDirectory() as tmp:
        tree = os.path.join(tmp, "tree")
        how = ["--detach"] if have else ["-B", f"change/{cid}"]
        made = subprocess.run(["git", "worktree", "add", "-q", *how, tree, base], cwd=root, capture_output=True, text=True)
        if made.returncode:
            return [problem("git-failed", detail=made.stderr.strip()[-200:])]
        try:
            write_files(tree, files)
            env = {**os.environ, "GIT_AUTHOR_NAME": "pilot", "GIT_AUTHOR_EMAIL": "pilot@localhost", "GIT_COMMITTER_NAME": "pilot", "GIT_COMMITTER_EMAIL": "pilot@localhost"}
            entries = [p for p in files if not p.startswith(f"changes/{cid}/")]  # architecture entries a needed run merged
            subprocess.run(["git", "add", "-A", "-f", "--", f"changes/{cid}", *entries], cwd=tree, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-q", "-m", message], cwd=tree, capture_output=True, env=env)
            if remote:
                pushed = subprocess.run(["git", "push", "-q", "origin", f"HEAD:refs/heads/change/{cid}"], cwd=tree, capture_output=True, text=True)
                if pushed.returncode:
                    return [problem("push-failed", detail=pushed.stderr.strip()[-200:])]
            if have:
                subprocess.run(["git", "update-ref", f"refs/heads/change/{cid}", "HEAD"], cwd=tree, capture_output=True)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", tree], cwd=root, capture_output=True)
    return []


def _section(text, name):
    """The `## <name>` section of a markdown text, heading included ("" when absent)."""
    found = re.search(rf"^## {re.escape(name)}[ \t]*\n(?:(?!## ).*\n?)*", text, re.M)
    return found.group(0) if found else ""


def plan_adjusted(text, line):
    """`text` with `line` added to its `## Adjustments` section: a light technical adjustment of a build. The decisions stay as `tech` wrote them."""
    entry = f"- {line}\n"
    old = _section(text, "Adjustments")
    if not old:
        return text.rstrip("\n") + f"\n## Adjustments\n{entry}"
    return text if entry in old else text.replace(old, old.rstrip("\n") + "\n" + entry, 1)


def block_body(block):
    return block["text"].strip() + "".join(block_body(c) for c in block["children"])


def decision_blocks(text):
    """{decision id: its whole text} of a plan."""
    return {b["id"]: block_body(b) for b in spec_blocks(parse_spec(text), "Technical Decisions")}


def plan_redesigned(text, designed):
    """`text` with the decisions and the requirements fingerprint of `designed` (the plan `tech` rewrote on main), its tickets kept. An adjustment is dropped only when
    a decision it names moved: the others still hold, tickets may be built on them."""
    new = _section(designed, "Technical Decisions")
    if not new:
        return text
    old = _section(text, "Technical Decisions")
    new = new.rstrip("\n") + "\n"
    text = text.replace(old, new, 1) if old else text.rstrip("\n") + "\n" + new
    was, now = decision_blocks(f"## Technical Decisions\n{old.partition(chr(10))[2]}"), decision_blocks(new)
    moved = {d for d, body in was.items() if now.get(d) != body}
    adjustments = _section(text, "Adjustments")
    if adjustments and moved:
        kept = [l for l in adjustments.splitlines()[1:] if l.strip() and not moved & set(re.findall(r"\bD\d+\b", l))]
        text = text.replace(adjustments, "## Adjustments\n" + "".join(f"{l}\n" for l in kept) if kept else "")
    mark = re.search(r"^requirements:.*$", designed, re.M)
    if mark:
        text = re.sub(r"^requirements:.*$", lambda _m: mark.group(0), text, count=1, flags=re.M) if re.search(r"^requirements:", text, re.M) else text.replace("---\n", f"---\n{mark.group(0)}\n", 1)
    return text


def adjustment_lines(text):
    return [l.strip()[2:] for l in _section(text, "Adjustments").splitlines()[1:] if l.strip().startswith("- ")]


def publish_plan(root, cid, transform, message, extra=None, take_default=False):
    """Apply `transform` to the plan of change `cid` where a build reads it: the main tree's copy, `change/<ID>` (committed, pushed) and every ticket tree (rebased
    onto it, local work kept). `extra` {path: text or None} are the other files of the change to carry with it; `take_default` then merges the default branch into
    `change/<ID>` (what a needed run merged: the merged tickets stay its ancestors). {"branch": bool, "trees": [updated], "stale": [trees
    that would not rebase]} or {"problems": [...]}."""
    remote = _remote(root)
    def git(*a, at=root):
        return subprocess.run(["git", *a], cwd=at, capture_output=True, text=True)
    if remote:
        git("fetch", "-q", "origin")
    main = os.path.dirname(os.path.realpath(os.path.join(root, git("rev-parse", "--git-common-dir").stdout.strip())))
    local = os.path.join(main, "changes", cid, "plan.md")
    ref = f"origin/change/{cid}" if remote else f"change/{cid}"
    there = git("show", f"{ref}:changes/{cid}/plan.md")
    if os.path.isfile(local):
        mine = read_text(local)
        if not there.returncode and not {t["id"] for t in plan_tickets(parse_spec(there.stdout))} <= {t["id"] for t in plan_tickets(parse_spec(mine))}:
            mine = there.stdout  # an older copy: the branch holds tickets it lacks
        write_files(main, {f"changes/{cid}/plan.md": transform(mine)})
    write_files(main, extra or {})
    out = {"branch": False, "trees": [], "stale": []}
    if there.returncode:
        return out
    files = {p: t for p, t in (extra or {}).items() if (lambda got: (got.stdout if not got.returncode else None) != t)(git("show", f"{ref}:{p}"))}
    text = transform(there.stdout)
    if text != there.stdout:
        files[f"changes/{cid}/plan.md"] = text
    if files:
        failed = commit_files(root, cid, files, True, message)
        if failed:
            return {"problems": failed}
        out["branch"] = True
    if take_default:
        failed = _merge_default(root, cid)
        if failed:
            return {"problems": failed}
    path = None
    for line in git("worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = line[9:]
        elif line.startswith(f"branch refs/heads/ticket/{cid}/"):
            if git("rebase", "--autostash", ref, at=path).returncode:
                git("rebase", "--abort", at=path)
                out["stale"].append(path)
            else:
                out["trees"].append(path)
    return out


def _merge_default(root, cid):
    """Merge the default branch into `change/<ID>`, in a throwaway worktree, and push it. A conflict in `architecture/` or the design system takes the default branch, in `changes/<ID>/` the
    branch (it already holds the new design); any other is `merge-conflict`, the human's."""
    remote = _remote(root)
    def git(*a, at=root):
        return subprocess.run(["git", *a], cwd=at, capture_output=True, text=True,
                              env={**os.environ, "GIT_EDITOR": "true", "GIT_AUTHOR_NAME": "pilot", "GIT_AUTHOR_EMAIL": "pilot@localhost", "GIT_COMMITTER_NAME": "pilot", "GIT_COMMITTER_EMAIL": "pilot@localhost"})
    base = next((r for r in (("origin/main", "origin/master") if remote else ()) + ("main", "master") if not git("rev-parse", "--verify", "-q", r).returncode), None)
    ref = f"origin/change/{cid}" if remote else f"change/{cid}"
    if base is None or not git("merge-base", "--is-ancestor", base, ref).returncode:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        tree = os.path.join(tmp, "tree")
        made = git("worktree", "add", "-q", "--detach", tree, ref)
        if made.returncode:
            return [problem("git-failed", detail=made.stderr.strip()[-200:])]
        try:
            if git("merge", "-q", "--no-ff", "-m", f"chore(pilot): {cid} takes the default branch", base, at=tree).returncode:
                hit = git("diff", "--name-only", "--diff-filter=U", at=tree).stdout.split()
                if not hit or any(not (p.startswith((f"changes/{cid}/", "architecture/")) or p == DESIGN_FILE) for p in hit):
                    return [problem("merge-conflict", branch=f"change/{cid}", files=hit)]
                for p in hit:
                    side = "--theirs" if p.startswith("architecture/") or p == DESIGN_FILE else "--ours"
                    git("add", "-f", p, at=tree) if not git("checkout", side, p, at=tree).returncode else git("rm", "-q", p, at=tree)
                if git("commit", "-q", "--no-edit", at=tree).returncode:
                    return [problem("merge-conflict", branch=f"change/{cid}", files=hit)]
            if remote:
                pushed = git("push", "-q", "origin", f"HEAD:refs/heads/change/{cid}", at=tree)
                if pushed.returncode:
                    return [problem("push-failed", detail=pushed.stderr.strip()[-200:])]
            git("update-ref", f"refs/heads/change/{cid}", "HEAD", at=tree)
        finally:
            git("worktree", "remove", "--force", tree)
    return []


def _rebase_keeping_plan(tree, base, cid):
    """Rebase the tree onto `base`. The only conflicts resolved are those of what a needed run merged and the branch carried over (`sync_design`):
    in `architecture/` and the design system the default branch wins; in `changes/<ID>/` the branch wins, only when it then holds the default branch's requirements and decisions. False: aborted."""
    folder, env = f"changes/{cid}", {**os.environ, "GIT_EDITOR": "true"}
    def git(*a):
        return subprocess.run(["git", *a], cwd=tree, capture_output=True, text=True, env=env)
    done, resolved = git("rebase", base), False
    while done.returncode:
        hit = git("diff", "--name-only", "--diff-filter=U").stdout.split()
        if not hit or any(not (p.startswith((folder + "/", "architecture/")) or p == DESIGN_FILE) for p in hit):
            break
        for p in hit:
            side = "--ours" if p.startswith("architecture/") or p == DESIGN_FILE else "--theirs"  # in a rebase, "ours" is the base
            if git("checkout", side, p).returncode:
                git("rm", "-q", p)
            else:
                git("add", "-f", p)
        resolved = resolved or any(p.startswith(folder + "/") for p in hit)
        done = git("rebase", "--skip") if not git("diff", "--cached", "--name-only").stdout.strip() else git("rebase", "--continue")
    if done.returncode:
        git("rebase", "--abort")
        return False
    if not resolved:
        return True
    same = not git("diff", "--name-only", base, "HEAD", "--", f"{folder}/change.md", f"{folder}/specs").stdout.strip()
    decisions = lambda ref: _section(git("show", f"{ref}:{folder}/plan.md").stdout, "Technical Decisions").strip()
    return same and decisions(base) == decisions("HEAD")


@check("build.rebase")
def build_rebase(ctx):
    """--arg change=<CHG id>: an action. Rebases `change/<ID>` onto origin/main (a conflict is `rebase-conflict`: the run parks for the human), pushes it (`--force-with-lease`)
    and leaves the working tree on it (detached, safe to run again), so the wiki update and the run's PR carry the tickets' code. A tree that cannot move there is `checkout-failed`."""
    root, remote, cid = ctx.root, _remote(ctx.root), ctx.need("change")
    if remote and subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=root, capture_output=True).returncode != 0:
        return [problem("fetch-failed", branch="main")]
    base = "origin/main" if remote else "main"
    if remote and subprocess.run(["git", "fetch", "-q", "origin", f"+refs/heads/change/{cid}:refs/remotes/origin/change/{cid}"], cwd=root, capture_output=True).returncode != 0:
        listed = subprocess.run(["git", "ls-remote", "--heads", "origin", f"change/{cid}"], cwd=root, capture_output=True, text=True)
        if listed.returncode != 0 or listed.stdout.strip():
            return [problem("fetch-failed", branch=f"change/{cid}")]
    source = f"origin/change/{cid}" if remote else f"change/{cid}"
    tip = subprocess.run(["git", "rev-parse", "--verify", "-q", source], cwd=root, capture_output=True, text=True).stdout.strip()
    if not tip:
        return [problem("change-branch-missing", branch=f"change/{cid}")]
    with tempfile.TemporaryDirectory() as tmp:
        tree = os.path.join(tmp, "tree")
        if subprocess.run(["git", "worktree", "add", "-q", "--detach", tree, tip], cwd=root, capture_output=True).returncode != 0:
            return [problem("rebase-failed", detail="worktree")]
        try:
            if not _rebase_keeping_plan(tree, base, cid):
                return [problem("rebase-conflict", base=base)]
            new = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree, capture_output=True, text=True).stdout.strip()
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", tree], cwd=root, capture_output=True)
    if remote and new != tip:
        pushed = subprocess.run(["git", "push", "-q", f"--force-with-lease=refs/heads/change/{cid}:{tip}", "origin", f"{new}:refs/heads/change/{cid}"], cwd=root, capture_output=True, text=True)
        if pushed.returncode != 0:
            return [problem("push-failed", detail=pushed.stderr.strip()[-200:])]
    if subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip() != new:
        error = _checkout_change(root, cid, new)  # detached: a second pass (the retry of merge-delta) starts from the branch's own tip
        if error:
            return [problem("checkout-failed", branch=f"change/{cid}", detail=error)]
    subprocess.run(["git", "update-ref", f"refs/heads/change/{cid}", new], cwd=root, check=True)
    return []


@check("build.suite")
def build_suite(ctx):
    """--arg change=<CHG id>: an action, once every ticket is merged. Checks out the assembled `change/<ID>` (detached) and runs the whole `test` and `rules`
    commands, and `e2e` when the plan has an e2e ticket (after `commands.setup` when declared). A failure becomes correction tickets."""
    root, cid = ctx.root, ctx.need("change")
    _cid, plan, _change, _deltas = change_docs(ctx, cid)
    tickets = plan_tickets(plan) if plan else []
    if _remote(root) and subprocess.run(["git", "fetch", "-q", "origin", f"+refs/heads/change/{cid}:refs/remotes/origin/change/{cid}"], cwd=root, capture_output=True).returncode != 0:
        return [problem("fetch-failed", branch=f"change/{cid}")]
    source = f"origin/change/{cid}" if _remote(root) else f"change/{cid}"
    error = _checkout_change(root, cid, source)
    if error:
        return [problem("checkout-failed", branch=f"change/{cid}", detail=error)]
    setup = project_command(root, "setup")
    if setup:
        ok, status, tail = run_project_command(root, setup)
        if not ok:
            return [problem("setup-failed", detail=f"exit {status}: {tail}")]
    paths = [p for t in tickets for p in t["paths"]]
    specs = [("test", "tests-failing"), ("rules", "rules-failing")]
    if any(t["kind"] == "e2e" for t in tickets):
        specs.append(("e2e", "e2e-failing"))
    problems, ran = command_problems(ctx, specs, paths)
    problems += [problem("command-unconfigured", command=key) for key, _code in specs
                 if key != "rules" and key not in ran and not any(p.get("command") == key for p in problems)]
    return problems


@check("ticket.check")
def ticket_check(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn> --arg results=<json: test_refs {`cap#R1.1`: [path::name]}, e2e_refs, assumptions_declared> [--arg base=origin/change/<ID>]
    The project's `test`, `rules`, `mutation`, `coverage` commands (and the ticket's own `check` command) run here; the diff stays within the ticket's `allowed_paths`; each covered scenario `BY test` has a test
    reference naming an existing file (and its name), each `BY e2e` one an e2e reference carrying the scenario id; a rule `by: rule` of an applicable guideline or component with no `commands.rules` is `rule-unconfigured`;
    a literal or entry point no scenario, decision or declared assumption states is `literal-unexplained` (the judge reads the entry points; the lines the templates of its `components` wrote are not scanned)."""
    cid, tid, ticket, plan, wiki, deltas = ticket_context(ctx)
    res = jsonarg(ctx, "results", {}) or {}
    specs = (("test", "tests-failing"), ("rules", "rules-failing"), ("mutation", "mutants-survived"), ("coverage", "changed-lines-uncovered"))
    if ticket["kind"] == "e2e":
        specs = (("e2e", "e2e-failing"),)
    problems, ran = command_problems(ctx, specs, ticket["paths"])
    if ticket["check"].strip():
        ok, status, tail = run_project_command(ctx.root, ticket["check"])
        if not ok:
            problems.append(problem("ticket-check-failing", detail=f"exit {status}: {tail}" if tail else f"exit {status}"))
    rules = {gid: rule_refs(doc) for gid, doc in applicable_guidelines(ctx.root, ticket["paths"]).items()}
    if any(rules.values()) and not any(project_command(ctx.root, "rules", a) for a in command_targets(ctx.root, ticket["paths"])):
        problems.append(problem("rule-unconfigured", rules=sorted(r for v in rules.values() for r in v)))
    judged = [f"{gid}#{b['id']}" for gid, doc in applicable_guidelines(ctx.root, ticket["paths"]).items() for b in spec_blocks(doc, "Rules", "Rule") if bullet_value(b, "by") == "judgment"]
    if judged:
        problems.append(problem("rules-to-judge", info=True, rules=judged))
    base = ctx.args.get("base", f"origin/change/{cid}")
    diff = git_diff_paths(ctx.root, base)
    if diff is None:
        diff = res.get("diff_paths", [])
        problems.append(problem("diff-from-supplied-paths", info=True))
    diff = [p for p in diff if not p.startswith(".pilot/") and not is_generated_index(p)]
    problems += [problem("outside-allowed-paths", path=p) for p in diff if not (ticket["kind"] == "code" and is_test_path(p)) and not path_allowed(p, ticket["paths"])]
    scenarios = ticket_scenarios(ticket, wiki, deltas)
    refs, e2e_refs = res.get("test_refs", {}), res.get("e2e_refs", {})
    for sid, info in scenarios.items():
        by = (info["by"] or ["test"])[0]
        if by == "test" and ticket["kind"] == "code":
            if not refs.get(sid):
                problems.append(problem("scenario-without-test", id=sid))
            problems += [problem(code, id=sid, ref=ref) for ref in refs.get(sid) or [] for code in [test_ref_problem(ctx.root, ref)] if code]
            problems += [problem("tautological-test", id=sid, path=path, line=n) for path in sorted({str(r).partition("::")[0] for r in refs.get(sid) or []}) for n in tautological_lines(ctx.root, path)]
        if by == "e2e" and ticket["kind"] == "e2e":
            if not e2e_refs.get(sid):
                problems.append(problem("scenario-without-e2e", id=sid))
            problems += [problem("e2e-test-without-scenario-id", id=sid, ref=ref) for ref in e2e_refs.get(sid) or []
                         if "::" not in str(ref) or sid not in str(ref).split("::", 1)[1]]
    if not res.get("assumptions_declared", True):
        problems.append(problem("assumptions-undeclared"))
    added = added_source_lines(ctx.root, base) if ticket["kind"] == "code" else []
    if added:
        added = without_template_lines(added, rendered_templates(ctx.root, ticket["components"]))
    if added is None:
        problems.append(problem("source-scan-skipped", info=True, reason="git cannot diff against the base"))
    elif added:
        text = [d["name"] + " " + d["prose"] for d in spec_blocks(plan, "Technical Decisions")] + [" ".join(t["do"] + t["exit"]) for t in plan_tickets(plan)]
        for info in scenarios.values():
            text += [v for _k, v in scenario_lines(info["block"])] if info["block"] else []
        text.append(_section(read_text(os.path.join(ctx.root, "changes", cid, "plan.md")), "Adjustments"))
        spec = "\n".join(text + [str(a) for a in (ctx.record.get("assumptions") or [])]).lower()
        problems += [problem("literal-unexplained", path=p, line=ln, value=v, hint="state it in a scenario or a decision, or declare it: `run note --assumption`") for p, ln, v in unexplained_literals(added, spec)]
        problems += [problem("entry-point-unexplained", info=True, path=p, name=n) for p, n in unexplained_entry_points(added, spec)]
    return problems


@condition("ticket.gate-required")
@check("ticket.gate-required")
def ticket_gate_required(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn>: the ticket gate (only a sensitive ticket: `gate: human` or a path in `critical_paths`, imposed by code). `always` opens for a sensitive ticket; `smart` also for an assumption or a rework."""
    _cid, _tid, ticket, _plan, _wiki, _deltas = ticket_context(ctx)
    sensitive = ticket["gate"] == "human" or bool(critical_tickets([ticket], critical_paths_of(read_state(ctx.root))))
    return gate_verdict(ctx, "ticket", lambda: (["sensitive"] if sensitive else []) + record_reasons(ctx), always=sensitive)


@check("ticket.merge")
def ticket_merge(ctx):
    """--arg ticket=<CHG-nnn/TCK-nn>: an action, serialized by the push. Rebases the ticket branch onto `change/<ID>` (a conflict is `rebase-conflict`: a plan defect, never resolved automatically), runs the ticket's
    `check` command again (the base moved under the code), then fast-forwards `change/<ID>` to it (`push-rejected` when another ticket merged first: run again)."""
    cid, tid, ticket, _plan, _wiki, _deltas = ticket_context(ctx)
    root, remote = ctx.root, _remote(ctx.root)
    base = f"origin/change/{cid}" if remote else f"change/{cid}"
    if remote and subprocess.run(["git", "fetch", "-q", "origin", f"change/{cid}"], cwd=root, capture_output=True).returncode != 0:
        return [problem("fetch-failed", branch=f"change/{cid}")]
    if subprocess.run(["git", "rebase", base], cwd=root, capture_output=True, text=True).returncode != 0:
        subprocess.run(["git", "rebase", "--abort"], cwd=root, capture_output=True)
        return [problem("rebase-conflict", base=base)]
    if ticket["check"].strip():
        ok, status, tail = run_project_command(root, ticket["check"])
        if not ok:
            return [problem("ticket-check-failing", after="rebase", detail=f"exit {status}: {tail}" if tail else f"exit {status}")]
    if remote:
        pushed = subprocess.run(["git", "push", "origin", f"HEAD:refs/heads/change/{cid}"], cwd=root, capture_output=True, text=True)
        if pushed.returncode != 0:
            return [problem("push-rejected", detail=pushed.stderr.strip()[-200:])]
        subprocess.run(["git", "push", "-q", "--force-with-lease", "origin", f"HEAD:refs/heads/ticket/{cid}/{tid}"], cwd=root, capture_output=True)
    else:
        if subprocess.run(["git", "merge-base", "--is-ancestor", f"change/{cid}", "HEAD"], cwd=root).returncode != 0:
            return [problem("push-rejected", detail="not a fast-forward")]
        subprocess.run(["git", "update-ref", f"refs/heads/change/{cid}", "HEAD"], cwd=root, check=True)
    return []
