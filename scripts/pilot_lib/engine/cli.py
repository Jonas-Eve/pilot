"""The commands: the parser and what each runs."""
import argparse
import glob
import json
import os
import subprocess
import time
from pilot_lib import checks as pilot_checks
from .constants import ARCH_DIR, BOOTSTRAP_COMMAND, EXTERNAL, MODULES, REMOTE_RE, SINKS, WIKI_DIR, split_csv
from .shell import Refused
from .workflows import CHECKS, composition_problems, load_raw, load_workflows, pattern_problems, workflow_contract, workflow_problems
from .gh import GhError
from .config import CONFIG_KEYS, STATE_KEYS, config_set, config_value, module_registry, project_hash, read_language, read_modules, read_state, set_module
from .adapter import session_info
from .bundles import Architecture, Wiki
from .scaffold import scaffold
from .snapshot import sync_plan, write_snapshot, write_snapshot_files
from .machine import Machine
from .shell import git_out


def repo_from_remote(url):
    match = REMOTE_RE.search(url.strip())
    return f"{match.group(1)}/{match.group(2)}" if match else None


def resolve_repo():
    """owner/repo of the current directory, from the git remote.

    `gh repo view` is avoided: it uses GraphQL, which Claude Code sessions block.
    """
    proc = subprocess.run(["git", "config", "--get", "remote.origin.url"],
                          capture_output=True, text=True)
    repo = repo_from_remote(proc.stdout) if proc.returncode == 0 else None
    if not repo:
        raise GhError("cannot resolve the repository from remote.origin.url; pass --repo owner/repo")
    return repo


def repo_or_none():
    try:
        return resolve_repo()
    except GhError:
        return None


def run_contract(args):
    wfs = load_workflows()
    if args.workflow:
        return workflow_contract(wfs, args.workflow)
    problems = composition_problems(wfs)
    return {"ok": not problems, "workflows": {w: workflow_contract(wfs, w) for w in sorted(wfs) if (wfs[w].get("contract") or {})},
            "external": [list(t) for t in EXTERNAL], "sinks": list(SINKS), "problems": problems}


def run_workflow(args):
    wfs = load_workflows()
    if args.action == "list":
        return {"ok": True, "workflows": [{"id": w, "title": wf["title"], "category": wf["category"], "steps": len(wf["steps"])}
                                          for w, wf in sorted(wfs.items())]}
    if args.action == "check":
        problems = workflow_problems(wfs) + pattern_problems(*load_raw())
        return {"ok": not problems, "workflows": len(wfs), "problems": problems}
    if args.id not in wfs:
        raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(wfs)})
    wf = wfs[args.id]
    if getattr(args, "raw", False):
        return {"ok": True, "workflow": args.id, "raw": load_raw()[0][args.id]}
    if args.step:
        step = next((s for s in wf["steps"] if args.step in (s["id"], s["n"])), None)
        if step is None:
            raise Refused({"ok": False, "reason": "unknown-step", "expected": [s["id"] for s in wf["steps"]]})
        return {"ok": True, "workflow": args.id, "step": Machine.step_view(step)}
    return {"ok": True, "workflow": args.id, "title": wf["title"], "category": wf["category"], "contract": wf.get("contract"),
            "steps": [Machine.step_view(s) for s in wf["steps"]]}


def _flat(text):
    return " ".join(str(text or "").split())


def judge_findings(out):
    """What a failing judge says, one line each, for the step that corrects and the human: the question, then the passages quoted."""
    lines = []
    for f in out["failing"] + [dict(p, text="the two passes disagree") for p in out["problems"] if p["code"] == "passes-disagree"]:
        quoted = " ; ".join("« %s »%s" % (p["quote"][:300], " against « %s »" % p["against"][:300] if p.get("against") else "") for p in f["passages"][:2])
        lines.append(f"q{f['q']} ({f['text']}): {quoted}")
    return lines


def judge_check(wfs, jid, passes, docs=None):
    """A judge's answers are valid when both passes answer every question with yes or no and a quote, and agree. The failing
    questions are those answered the way their `fail_on` says. With `docs` (the texts the judge was given), a quote found in none of them is `quote-not-found`:
    the answer is invalid, as the task doc says."""
    step = next((s for wf in wfs.values() for s in wf["steps"] if s.get("judge") == jid), None)
    if step is None:
        raise Refused({"ok": False, "reason": "unknown-judge", "expected": sorted(s["judge"] for wf in wfs.values() for s in wf["steps"] if s.get("judge"))})
    questions, problems, passages = step["questions"], [], {}
    if not isinstance(passes, list) or len(passes) != 2:
        raise Refused({"ok": False, "reason": "two-passes-required"})
    answers = []
    for n, one in enumerate(passes, 1):
        by_q = {a.get("q"): a for a in one if isinstance(a, dict)}
        row = {}
        for i, q in enumerate(questions):
            a = by_q.get(i)
            if a is None:
                if q.get("when") is None:
                    problems.append({"code": "unanswered", "pass": n, "q": i})
                continue
            if a.get("answer") not in ("yes", "no"):
                problems.append({"code": "answer-not-yes-or-no", "pass": n, "q": i})
            elif not _flat(a.get("quote")):
                problems.append({"code": "no-quote", "pass": n, "q": i})
            elif q.get("pair") and a["answer"] == "yes" and _flat(a.get("against")) in ("", _flat(a.get("quote"))):
                problems.append({"code": "no-against", "pass": n, "q": i})
            else:
                quoted = ("quote", "against") if q.get("pair") and a["answer"] == "yes" else ("quote",)
                lost = [_flat(a[k]) for k in quoted if docs is not None and _flat(a[k]) not in docs]
                if lost:
                    problems.append({"code": "quote-not-found", "pass": n, "q": i, "quote": lost[0][:120]})
                else:
                    row[i] = a["answer"]
                    if a["answer"] == q["fail_on"]:
                        passage = {k: _flat(a[k]) for k in quoted}
                        if passage not in passages.setdefault(i, []):
                            passages[i].append(passage)
        answers.append(row)
    for i in sorted(set(answers[0]) & set(answers[1])):
        if answers[0][i] != answers[1][i]:
            problems.append({"code": "passes-disagree", "q": i, "passages": passages.get(i, [])})
    failing = [{"q": i, "text": questions[i]["q"], "passages": passages.get(i, [])} for i in sorted(set(answers[0]) & set(answers[1]))
               if answers[0][i] == answers[1][i] == questions[i]["fail_on"]]
    return {"ok": not problems, "judge": jid, "problems": problems, "failing": failing, "passed": not problems and not failing}


def read_json_arg(path, arg):
    """The JSON file a CLI argument names, or a `bad-arg` refusal."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as err:
        raise Refused({"ok": False, "reason": "bad-arg", "arg": arg, "detail": str(err)[:200]})


def run_check(args, gh):
    """`check <id> --arg key=value … [--run N]`: the problems the check finds (those flagged `info` do not fail it)."""
    fn = CHECKS.get(args.id)
    if fn is None:
        raise Refused({"ok": False, "reason": "unimplemented-check", "check": args.id, "implemented": sorted(CHECKS)})
    if any("=" not in a for a in args.arg):
        raise Refused({"ok": False, "reason": "bad-arg", "arg": next(a for a in args.arg if "=" not in a), "detail": "expected key=value"})
    given = dict(a.split("=", 1) for a in args.arg)
    machine = Machine(gh) if (gh or args.run) else None
    if args.run:
        machine._run_to_write(args.run)  # refused (`wrong-tree`) before the check reads this tree's files
    shown = machine.run_show(args.run) if machine and args.run else {}
    try:
        problems = fn(pilot_checks.Ctx(given, ".", shown.get("data") or {}, machine, shown))
    except KeyError as err:
        raise Refused({"ok": False, "reason": "missing-arg", "arg": str(err).strip("'\"")})
    except pilot_checks.BadArg as err:
        raise Refused({"ok": False, "reason": "bad-arg", "arg": err.arg, "detail": err.detail})
    failing = [p for p in problems if not p.get("info")]
    if machine and args.run:
        machine.run_outcome(args.run, args.id, not failing, [p["code"] for p in failing])
    return {"ok": not failing, "check": args.id, "problems": pilot_checks.with_hints(problems)}


def run_module(args):
    if args.action == "list":
        return {"ok": True, "modules": module_registry(read_modules()), "language": read_language()}
    if not args.name:
        raise Refused({"ok": False, "reason": "module-name-required", "expected": list(MODULES)})
    return set_module(args.name, args.action == "enable", with_requires=args.with_requires)


def build_parser():
    parser = argparse.ArgumentParser(prog="pilot.py", description=__doc__.split("\n")[0])
    parser.add_argument("--repo", help="owner/repo (default: git remote of the current directory)")
    dash = argparse.ArgumentParser(add_help=False)
    dash.add_argument("--dashboard", choices=("pushed", "failed"), help="how the pushes owed so far to the project's dashboard went (`pilot-link-dashboard.md`); clears what `dashboard.owed` counts")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *a, **k: _add(*a, parents=[common], **k)
    try:
        phases = sorted(w for w, wf in load_workflows().items() if (wf.get("contract") or {}).get("consumes"))
    except Refused:
        phases = []
    p = sub.add_parser("pool", help="the targets a workflow may take now (not claimed, eligible from the files)")
    p.add_argument("phase", choices=phases)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--of", metavar="ID", help="build only: the tickets to launch for a change (CHG-nnn), instead of the next one")
    p = sub.add_parser("claims", help="the claims held in the cockpit's database: `load` their mirror from a `db_list` file, `release` a stale one")
    cs = p.add_subparsers(dest="claims_cmd", required=True)
    w = cs.add_parser("load", help="replace the mirror by the claims a session listed from the database (one JSON document a line)")
    w.add_argument("file")
    w = cs.add_parser("release", help="the delete that frees a claim whose run is gone: <workflow>/<target>")
    w.add_argument("claim")
    p = sub.add_parser("resolve", help="what to do with a target: start, ask-resume, resume-orphaned or stop")
    p.add_argument("phase", choices=phases)
    p.add_argument("target")
    p.add_argument("--resume", action="store_true")
    p = sub.add_parser("proto-pack")
    p.add_argument("run", help="the prototype's run (proto/<name>)")
    p.add_argument("--html", required=True, help="the mockup, one self-contained HTML file")
    p.add_argument("--out", required=True, help="directory for the documents to write to the cockpit")
    p.add_argument("--brief")
    p.add_argument("--height", type=int)
    p = sub.add_parser("backfill")
    p.add_argument("--out-dir", required=True, help="directory for the batches of database writes (`backfill-<n>.json`, each `{ops}`): the project document, a `sync` event per run in progress and per open change, each change's `change-detail` (not for a live run's)")
    p = sub.add_parser("sync")
    p.add_argument("--out-dir", required=True, help="directory for the batches of database writes (`sync-<n>.json`, each `{ops}`) and the new `meta/sync` document (`sync-meta.json`)")
    p.add_argument("--have", help="the `meta/sync` document as last written (JSON file); absent: everything is new")
    p.add_argument("--seed", action="store_true", help="write the whole wiki and architecture as `data/<kind>-<n>.json` files for the page instead of database writes")
    p = sub.add_parser("doctor")
    p.add_argument("--verbose", action="store_true", help="list every check, not only failures")
    p.add_argument("--no-wiki", action="store_true", help="skip the wiki check (a wiki skill repairing a missing wiki/)")
    p = sub.add_parser("module")
    p.add_argument("action", choices=["list", "enable", "disable"])
    p.add_argument("name", nargs="?", choices=list(MODULES))
    p.add_argument("--with-requires", action="store_true", help="enable: turn the modules it needs on too")
    p = sub.add_parser("contract", help="a workflow's contract (consumes, claims, produces), or all of them and the check that they compose")
    p.add_argument("workflow", nargs="?")
    p = sub.add_parser("workflow", help="the workflows as data: list them, show one (or one step), check them")
    p.add_argument("action", choices=["list", "show", "check"])
    p.add_argument("id", nargs="?")
    p.add_argument("--step", help="show: one step, in the form a runner needs (id or number)")
    p.add_argument("--raw", action="store_true", help="show: the source (pattern, params, own steps) instead of the expanded workflow")
    p = sub.add_parser("tree", help="the git worktrees that let several runs work at once")
    p.add_argument("action", choices=("add", "remove"))
    p.add_argument("--ticket", help="CHG-nnn/TCK-nn: the tree of that ticket, on its branch")
    p.add_argument("--name", help="the tree of a needed workflow's run, on the default branch")
    p = sub.add_parser("plan", help="a build's plan")
    ps = p.add_subparsers(dest="plan_cmd", required=True)
    w = ps.add_parser("adjust", parents=[common], help="record a light technical adjustment of a build, in the plan, on change/<ID> and in the ticket trees")
    w.add_argument("--run", required=True)
    w.add_argument("--text")
    w.add_argument("--decline", action="store_true", help="the human's answer approves no change: use it up")
    w.add_argument("--minor", action="store_true", help="no impact: not asked to the human, recorded as an assumption too")
    p = sub.add_parser("run", help="a run of a workflow: its record is one file, saved on the branch pilot-run/<workflow>/<name>")
    rs = p.add_subparsers(dest="run_cmd", required=True)
    w = rs.add_parser("start", parents=[common])
    w.add_argument("workflow")
    w.add_argument("--target", help="what it works (ids, comma separated): claimed with the run's branch; none: the run is named by a random id")
    w.add_argument("--data", help="JSON object kept in the run (e.g. the executant; on build, {\"gate\": \"always|smart|never\"} replaces the gate mode for this run)")
    w.add_argument("--session-id", help="overrides the id the environment gives the session")
    w.add_argument("--session-url", help="overrides the URL the environment gives the session")
    w.add_argument("--who", help="the GitHub login recorded as the session's owner (the one typed in the cockpit), instead of the token's")
    w.add_argument("--parent", help="the run that waits for this one (`run needs`): recorded as `parent`; refused `needs-cycle` when this workflow is already in the chain above it")
    rs.add_parser("session", help="the session this process would record on a run (kind, id, url), read from the environment")
    rs.add_parser("list", parents=[common], help="the runs in progress")
    w = rs.add_parser("needs", parents=[common], help="park a run until a child run of another workflow ends well (the link of a workflow that needs another)")
    w.add_argument("run")
    w.add_argument("--workflow", required=True)
    w.add_argument("--intent", required=True, help="the child's prefilled intent")
    rs.add_parser("spawn-list", parents=[common], help="the runs waiting for a child, with the command that launches it")
    rs.add_parser("wake", parents=[common], help="the parked runs whose wait condition now holds on the default branch, with the `resume` command")
    w = rs.add_parser("show", parents=[common])
    w.add_argument("run")
    w = rs.add_parser("note", parents=[common], help="record an assumption, or a value later steps need")
    w.add_argument("run")
    w.add_argument("--assumption", action="append", help="repeatable: every one is kept, in order")
    w.add_argument("--data", help="JSON object merged into the run's data (build's `report` step: {\"dossier\": TEXT}, checked, `bad-dossier`)")
    w = rs.add_parser("advance", parents=[common, dash], help="the next step, decided by the workflow's data")
    w.add_argument("run")
    w.add_argument("--result", required=True, help="ok | skip | loop | fail | blocked | reject:<label>")
    w.add_argument("--note")
    w.add_argument("--override", help="with --result ok: a human's reason to advance past the recorded failing outcome of a check or judge (kept in the history)")
    w.add_argument("--question", help="with --result blocked: the QUESTION card from its QUESTION line on (pilot-link-agent-contract.md; only a step that carries `ask`); refused `bad-question` up to twice, then kept as an open question")
    w.add_argument("--problem", action="append", help="with --result fail: a `code: message` of the failing check, judge or validator (repeatable)")
    w = rs.add_parser("ask", parents=[common, dash], help="a build or ticket run puts a technical adjustment to the human, at any step (`plan adjust` needs the answer)")
    w.add_argument("run")
    w.add_argument("--question", required=True, help="the card: QUESTION [yes-no|open], the problem only")
    w = rs.add_parser("answer", parents=[common, dash], help="the human's answer to the run's open question; the run continues")
    w.add_argument("run")
    w.add_argument("--text", required=True)
    w = rs.add_parser("reply", parents=[common, dash], help="a human's decision from the cockpit: answer the open question or decide the gate, if the run is still at --step")
    w.add_argument("run")
    w.add_argument("--step", required=True, help="the step the human saw the run waiting at (`stale-reply` when it moved)")
    w.add_argument("--wait-id", required=True, help="the `wait_id` of the wait the human saw (`stale-reply` when the run waits again at the same step)")
    w.add_argument("--choice", required=True, help="question: an option's label, `other` or `answer` (open); gate: `ok` or `reject:<label>`")
    w.add_argument("--text", help="the free answer (`other`, `answer`) or the remark (a gate's `reject`, an option's addition)")
    w = rs.add_parser("park", parents=[common, dash], help="commit the run's working tree on pilot-run/<run> and push it")
    w.add_argument("run")
    w = rs.add_parser("restore", parents=[common], help="bring the saved branch back onto the current branch")
    w.add_argument("run")
    w = rs.add_parser("resume", parents=[common, dash])
    w.add_argument("run")
    w.add_argument("--session-id", help="overrides the id the environment gives the session")
    w.add_argument("--session-url", help="overrides the URL the environment gives the session")
    w.add_argument("--who", help="the GitHub login recorded as the session's owner (the one typed in the cockpit), instead of the token's")
    w = rs.add_parser("prune", parents=[common], help="the branches a merged change left on origin (change, ticket, claim, run); --apply deletes them")
    w.add_argument("--apply", action="store_true")
    w.add_argument("--change", help="only this change")
    w = rs.add_parser("end", parents=[common, dash])
    w.add_argument("run")
    w.add_argument("--result", help="e.g. accepted, rejected, ok, ko")
    w.add_argument("--record", help="a JSON file kept in the run's record (a Recette's record)")
    p = sub.add_parser("pr", help="open a PR, read its CI verdict, merge it once the CI is green")
    ps = p.add_subparsers(dest="pr_cmd", required=True)
    w = ps.add_parser("open", parents=[common])
    w.add_argument("--branch", required=True)
    w.add_argument("--title", required=True)
    w.add_argument("--body", default="")
    w.add_argument("--base", default="main")
    w.add_argument("--run", help="the run to note the PR number in (`data.pr`), which a `*.pr-ci` check then reads")
    w = ps.add_parser("ci", parents=[common])
    w.add_argument("number", type=int)
    w = ps.add_parser("merge", parents=[common])
    w.add_argument("number", type=int)
    w.add_argument("--method", choices=["squash", "rebase", "merge"], default="squash")
    w.add_argument("--run", help="the build run the PR belongs to: its files must stay within the `allowed_paths` of its plan's tickets (and the change's own files, and test files)")
    p = sub.add_parser("change", help="a change (changes/<ID>/): ids, the open ones, base fingerprints, the merge into the wiki, the tickets to launch, the verified record")
    cs = p.add_subparsers(dest="change_cmd", required=True)
    cs.add_parser("next-id", parents=[common], help="the next free CHG id, never one git ever had")
    cs.add_parser("list", parents=[common], help="the open changes (changes/ on disk): kind, status, targets, requirements touched")
    w = cs.add_parser("next-req", parents=[common], help="the next free requirement id of a capability, counting the open changes")
    w.add_argument("capability")
    w = cs.add_parser("stamp", parents=[common], help="write the `base` fingerprints of a change's MODIFIED / REMOVED blocks (the only writer of them)")
    w.add_argument("id")
    w = cs.add_parser("changed", parents=[common], help="the scenarios a change adds or modifies, apart from those its MODIFIED blocks only restate")
    w.add_argument("id")
    w = cs.add_parser("merge", parents=[common], help="apply a change's deltas to the wiki and delete changes/<ID>/ (refused when a base moved)")
    w.add_argument("id")
    w.add_argument("--dry-run", action="store_true")
    w = cs.add_parser("schedule", parents=[common], help="the tickets of a plan to launch, wait for or block, from git (done, claimed) and --failed")
    w.add_argument("id")
    w.add_argument("--failed", default="", help="csv of failed ticket ids (from the run records)")
    w = cs.add_parser("verified", parents=[common], help="record the requirements a recette verified, or list the unverified ones of a capability")
    w.add_argument("--record", default="", help="csv of capability#R<n> that passed")
    w.add_argument("--unverified", metavar="CAPABILITY")
    w.add_argument("--by")
    w.add_argument("--executor", choices=["ai", "human"])
    w.add_argument("--app-version")
    w.add_argument("--persona")
    w.add_argument("--run")
    p = sub.add_parser("config", help="read or write one key of .pilot/state.json (commands.test, appCommands.<app>.test, language, …)")
    p.add_argument("action", choices=["get", "set"])
    p.add_argument("key")
    p.add_argument("value", nargs="?")
    p = sub.add_parser("bootstrap", help="from a clone of PILOT: move a version 13 project to this one (files, state, blocks, wiki and architecture entries)")
    p.add_argument("--project", required=True, help="the project's root directory")
    p.add_argument("--dry-run", action="store_true", help="list what it would do, write nothing")
    p.add_argument("--force", action="store_true", help="overwrite or delete PILOT-owned files even when the project edited them or the history cannot tell")
    p = sub.add_parser("check", help="run one code check of a workflow step")
    p.add_argument("id")
    p.add_argument("--arg", action="append", default=[], metavar="KEY=VALUE", help="what the check reads (paths, JSON files, ids)")
    p.add_argument("--run", help="the run whose data the check may read, and whose current step records its outcome")
    p = sub.add_parser("judge", help="validate a judge's answers: every question answered twice, with a quote, passes agreeing")
    p.add_argument("id")
    p.add_argument("--input", required=True, help="the JSON file of the two passes")
    p.add_argument("--run", help="record the outcome on this run's current step")
    p.add_argument("--doc", action="append", default=[], help="a file holding a document the judge was given (repeatable): every quote must be found in them")
    p = sub.add_parser("wiki")
    p.add_argument("--dir", default=WIKI_DIR, help="the wiki directory (default: wiki)")
    ws = p.add_subparsers(dest="bundle_cmd", required=True)
    w = ws.add_parser("index", help="every entry in one line: id, type, title, description, path")
    w.add_argument("--type", choices=["vision", "personas", "capability"])
    w = ws.add_parser("show", help="one entry's text, with a capability's requirements (and which are verified) or the personas' ids")
    w.add_argument("id")
    w = ws.add_parser("search", help="the entries that best match some words")
    w.add_argument("query")
    w.add_argument("--limit", type=int, default=8)
    ws.add_parser("lint", help="mechanical checks, no judgment")
    ws.add_parser("debt", help="what the entries hold that a run could no longer write: per rule and per entry, worst first")
    w = ws.add_parser("snapshot", help="every entry as the dashboard's wiki document")
    w.add_argument("--out", help="write the document to this file and print only a summary")
    w.add_argument("--data-dir", help="write the parts as DIR/data/wiki-N.json, the files the cockpit page loads from beside itself")
    p = sub.add_parser("arch")
    p.add_argument("--dir", default=ARCH_DIR, help="the architecture directory (default: architecture)")
    ws = p.add_subparsers(dest="bundle_cmd", required=True)
    w = ws.add_parser("index", help="every entry in one line: id, type, title, description, path")
    w.add_argument("--type", choices=["overview", "guideline", "runbook", "design"])
    w = ws.add_parser("show", help="one entry's text, with a guideline's or a component's rules")
    w.add_argument("id")
    w = ws.add_parser("search", help="the entries that best match some words")
    w.add_argument("query")
    w.add_argument("--limit", type=int, default=8)
    ws.add_parser("lint", help="mechanical checks, no judgment")
    ws.add_parser("debt", help="what the entries hold that a run could no longer write: per rule and per entry, worst first")
    w = ws.add_parser("scaffold", help="create a component's files from templates/<component>/")
    w.add_argument("component")
    w.add_argument("--name", required=True, help="snake_case")
    w = ws.add_parser("applicable", help="the guidelines and components whose `applies_to` meets some paths or the `applies_to` of some entries (those entries left out)")
    w.add_argument("--paths", default="")
    w.add_argument("--entries", default="")
    w = ws.add_parser("snapshot", help="every entry as the dashboard's architecture document")
    w.add_argument("--out", help="write the document to this file and print only a summary")
    w.add_argument("--data-dir", help="write the parts as DIR/data/architecture-N.json, the files the cockpit page loads from beside itself")
    return parser


def applicable_entries(root, paths, entries):
    given = [pilot_checks.read_spec(os.path.join(root, e))["front"] for e in entries]
    paths = paths + [p for front in given for p in pilot_checks.as_list(front.get("applies_to"))]
    skip = {front.get("id") for front in given}
    found = [i for i in pilot_checks.applicable_guidelines(root, paths) if i not in skip]
    files = sorted(glob.glob(os.path.join(root, "architecture", "guidelines", "*.md")) + glob.glob(os.path.join(root, "architecture", "apps", "*", "guidelines", "*.md")))
    return {"ok": True, "paths": paths, "files": [os.path.relpath(f, root) for f in files if pilot_checks.read_spec(f)["front"].get("id", os.path.basename(f)[:-3]) in found]}


def judge_run_outcome(args, gh, out):
    codes = [p["code"] for p in out["problems"]] + [f"judge-q{f['q']}" for f in out["failing"]]
    Machine(gh).run_outcome(args.run, args.id, out["passed"], codes, judge_findings(out))


def run_bundle(args, gh):
    bundle = Wiki(args.dir) if args.cmd == "wiki" else Architecture(args.dir)
    cmd = args.bundle_cmd
    if cmd == "index":
        return bundle.index(args.type)
    if cmd == "show":
        return bundle.show(args.id, gh)
    if cmd == "search":
        return bundle.search(args.query, args.limit)
    if cmd == "lint":
        return bundle.lint(gh)
    if cmd == "applicable":
        root = os.path.dirname(os.path.abspath(args.dir))
        return applicable_entries(root, split_csv(args.paths), split_csv(args.entries))
    if cmd == "scaffold":
        root = os.path.dirname(os.path.abspath(args.dir))
        return scaffold(args.component, args.name, pilot_checks.component_entries(root), root)
    if cmd == "debt":
        return bundle.debt()
    if cmd == "snapshot":
        doc = bundle.snapshot(gh)
        if (args.data_dir or args.out) and not doc.get("repo"):
            raise Refused({"ok": False, "reason": "no-repo", "hint": "the cockpit page ignores a snapshot without its repository: give --repo or run in a clone with a GitHub remote"})
        if args.data_dir and args.out:
            raise Refused({"ok": False, "reason": "out-and-data-dir", "hint": "give --out or --data-dir, not both"})
        if args.data_dir:
            return write_snapshot_files(doc, args.data_dir)
        if not args.out:
            return doc
        return write_snapshot(doc, args.out)
    raise Refused({"ok": False, "reason": "unknown-command", "command": cmd})


def _stale(machine):
    """`claims_stale` (why) when the claims of a project with a cockpit may not be the database's: the answer then may list a held target as free."""
    why = machine.claims_stale()
    return {"claims_stale": why} if why else {}


PROJECT_KEY = "$project"  # the ledger's entry for the configuration last emitted (the others are runs and `$detail:<change>` hashes)


def _owed_file():
    git_dir = git_out("rev-parse", "--git-common-dir")  # one ledger for every worktree of the checkout
    return os.path.join(git_dir, "pilot-dashboard-owed.json") if git_dir else None


def _owed(run, reported):
    """The ledger of this checkout (inside `.git`, never committed): how many events of `run` the session has not yet said it pushed.
    Returns what was owed before this command, then counts this one; `reported` clears the earlier ones."""
    path = _owed_file()
    if not path:
        return 0
    try:
        with open(path) as f:
            ledger = json.load(f)
    except (OSError, ValueError):
        ledger = {}
    before = 0 if reported else ledger.get(run, 0)
    ledger[run] = before + 1
    try:
        with open(path, "w") as f:
            json.dump(ledger, f)
    except OSError:
        pass
    return before


def _doc_write(key, doc, file_name, doc_path, reported, again=False):
    """A document owed to the cockpit when it differs from the one last emitted in this checkout under `key` (the ledger keeps its hash; a `failed` report forgets it), or `again`.
    Written to a file inside `.git` so that the session passes it on without reading it; None when nothing changed."""
    path = _owed_file()
    if not path:
        return None
    digest = project_hash(doc)
    try:
        with open(path) as f:
            ledger = json.load(f)
    except (OSError, ValueError):
        ledger = {}
    if reported == "failed":
        ledger.pop(key, None)
    if ledger.get(key) == digest and not again:
        return None
    ledger[key] = digest
    file = os.path.join(os.path.dirname(path), file_name)
    try:
        with open(file, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
        with open(path, "w") as handle:
            json.dump(ledger, handle)
    except OSError:
        return None
    return {"path": doc_path(digest), "file": os.path.abspath(file)}


def _project_write(gh, reported):
    """The `project` document: the configuration (modules, language, gate, workflows)."""
    return _doc_write(PROJECT_KEY, Machine(gh).project_doc(), "pilot-dashboard-project.json", lambda d: f"project/{int(time.time() * 1000)}-{d[:8]}", reported)


def _detail_write(gh, event, reported):
    """The `change-detail` document of the open change the event is about. Owed again, changed or not, at the start of a run other than a ticket's (its build restates it): the page reads only the latest events,
    and an unchanged change's content must not fall out of them."""
    cid = (event.get("change") or {}).get("id")
    if not cid or not os.path.isdir(os.path.join("changes", cid)):
        return None
    return _doc_write(f"$detail:{cid}", Machine(gh).detail_doc(cid), f"pilot-dashboard-detail-{cid}.json", lambda d: f"events/{int(time.time() * 1000)}-detail__{cid}", reported,
                      again=event.get("workflow") != "ticket" and event.get("action") == "start")


def dashboard_push(out, cmd, reported, gh=None):
    """What the session owes the dashboard after a run command: the documents to create in the cockpit's database (`pilot-link-dashboard.md`), listed by code so that
    nothing is left to judgment: the `event` it returns, the `project` document when the configuration changed, and the change's `change-detail` when its content changed, or again at the start of a run other than a ticket's. Added only when the project has a `dashboardUrl`
    and does not turn the module off, as the first key (a session that cuts the output still sees it). `owed` counts the earlier commands of the run (in this
    checkout) whose pushes no `--dashboard` reported; `run end` also says so when none was."""
    state = read_state()
    url = state.get("dashboardUrl")
    if not url or (state.get("modules") or {}).get("dashboard") is False or not isinstance(out, dict) or not out.get("event"):
        return out
    event = out["event"]
    writes = [{"path": f"events/{int(time.time() * 1000)}-{str(event.get('run', 'run')).replace('/', '__')}", "from": "event"}]
    owed = _owed(event.get("run", ""), reported)
    project = _project_write(gh, reported)
    if project:
        writes.append(project)
    detail = _detail_write(gh, event, reported)
    if detail:
        writes.append(detail)
    dash = {"url": url, "writes": writes}
    if owed:
        dash["owed"] = owed
        dash["hint"] = f"{owed} earlier event(s) of this run were never reported as pushed: say how they went with `--dashboard pushed|failed` on a run command (never push an event twice)"
    out = {"dashboard": dash, **out}
    if cmd == "end" and reported is None:
        out["dashboard_unreported"] = True
        out["hint"] = (out.get("hint", "") + " " if out.get("hint") else "") + "`--dashboard pushed|failed` was not passed: push this end event, and say in the final report whether the push worked"
    return out


def run_runs(args, gh):
    out = _run_runs(args, gh)
    return dashboard_push(out, args.run_cmd, getattr(args, "dashboard", None), gh)  # any run command that returns an `event`


def _run_runs(args, gh):
    machine = Machine(gh)
    cmd = args.run_cmd
    if cmd == "session":  # what the adapter records as `session` for this process: the id a `--resume` compares with the run's
        return {"ok": True, "session": session_info()}
    if cmd == "list":
        return machine.run_list()
    if cmd == "wake":
        return machine.run_wake()
    if cmd == "start":
        return machine.run_start(args.workflow, args.target, json.loads(args.data) if args.data else None, args.session_id, args.session_url, args.who, args.parent)
    if cmd == "needs":
        return machine.run_needs(args.run, args.workflow, args.intent)
    if cmd == "spawn-list":
        return machine.run_spawn_list()
    if cmd == "show":
        return machine.run_show(args.run)
    if cmd == "note":
        return machine.run_note(args.run, args.assumption, json.loads(args.data) if args.data else None)
    if cmd == "advance":
        return machine.run_advance(args.run, args.result, args.note, args.question, args.problem, args.override)
    if cmd == "ask":
        return machine.run_ask(args.run, args.question)
    if cmd == "answer":
        return machine.run_answer(args.run, args.text)
    if cmd == "prune":
        return machine.prune(apply=args.apply, only=args.change)
    if cmd == "reply":
        return machine.run_reply(args.run, args.step, args.wait_id, args.choice, args.text)
    if cmd == "park":
        return machine.run_park(args.run)
    if cmd == "restore":
        return machine.run_restore(args.run)
    if cmd == "resume":
        return machine.run_resume(args.run, args.session_id, args.session_url, args.who)
    record = None
    if args.record:
        record = read_json_arg(args.record, "record")
    return machine.run_end(args.run, args.result, record)


def needs_github(args):
    if args.cmd == "check":
        return args.id in pilot_checks.NEEDS_GH
    return args.cmd == "pr"


def run_change(args):
    """`pilot.py change …`: the file and git mechanics of a v14 change, in `pilot_lib/checks/` (`changemech.py`)."""
    root = "."
    if args.change_cmd == "next-id":
        return {"ok": True, "next": pilot_checks.change_next_id(root)}
    if args.change_cmd == "list":
        return {"ok": True, "changes": pilot_checks.open_changes(root)}
    if args.change_cmd == "next-req":
        return {"ok": True, "capability": args.capability, "next": pilot_checks.next_requirement_id(root, args.capability)}
    if args.change_cmd == "stamp":
        return {"ok": True, "id": args.id, "written": pilot_checks.change_stamp(root, args.id)}
    if args.change_cmd == "changed":
        return {"ok": True, "id": args.id, **pilot_checks.change_changed(root, args.id)}
    if args.change_cmd == "merge":
        return pilot_checks.change_merge(root, args.id, args.dry_run)
    if args.change_cmd == "schedule":
        plan = os.path.join(root, "changes", args.id, "plan.md")
        if not os.path.isfile(plan):
            raise Refused({"ok": False, "reason": "plan-not-found", "id": args.id})
        tickets = pilot_checks.plan_tickets(pilot_checks.read_spec(plan))
        done, claimed = pilot_checks.git_ticket_states(root, args.id, tickets)
        return {"ok": True, "id": args.id, "gate": pilot_checks.gate_mode(read_state()), "critical": pilot_checks.critical_tickets(tickets, pilot_checks.critical_paths_of(read_state())),
                **pilot_checks.ticket_schedule(tickets, done, split_csv(args.failed), claimed)}
    if args.unverified:
        return {"ok": True, "capability": args.unverified, "unverified": pilot_checks.unverified_requirements(root, args.unverified)}
    missing = [k for k in ("by", "executor", "app_version", "run") if not getattr(args, k)]
    if not args.record or missing:
        raise Refused({"ok": False, "reason": "missing-argument", "need": ["--record"] + [f"--{m.replace('_', '-')}" for m in missing]})
    return pilot_checks.verified_update(root, split_csv(args.record), {"by": args.by, "executor": args.executor, "app_version": args.app_version, "persona": args.persona, "run": args.run})


def run(args, gh):
    if args.cmd == "config":
        if args.action == "get":
            return {"ok": True, "key": args.key, "value": config_value(args.key)}
        if args.value is None:
            raise Refused({"ok": False, "reason": "value-required"})
        return config_set(args.key, args.value)
    if args.cmd == "module":
        return run_module(args)
    if args.cmd == "change":
        return run_change(args)
    if args.cmd == "bootstrap":
        try:
            import pilot_bootstrap
        except ModuleNotFoundError:
            raise Refused({"ok": False, "reason": "run-from-clone", "hint": "bootstrap runs from a clone of PILOT, not from a project's .pilot/",
                           "command": BOOTSTRAP_COMMAND})
        try:
            return pilot_bootstrap.bootstrap(args.project, args.dry_run, args.force, args.repo, STATE_KEYS + CONFIG_KEYS)
        except pilot_bootstrap.Refusal as refusal:
            raise Refused(refusal.payload)
    if args.cmd == "contract":
        return run_contract(args)
    if args.cmd == "workflow":
        return run_workflow(args)
    if args.cmd == "judge":
        docs = None
        if args.doc:
            try:
                docs = " ".join(" ".join(open(path, encoding="utf-8").read().split()) for path in args.doc)
            except OSError as err:
                raise Refused({"ok": False, "reason": "doc-unreadable", "error": str(err)[:200]})
        if args.run:
            Machine(gh)._run_to_write(args.run)
        out = judge_check(load_workflows(), args.id, read_json_arg(args.input, "input"), docs)
        if args.run:
            judge_run_outcome(args, gh, out)
        return out
    if args.cmd == "check":
        return run_check(args, gh)
    if args.cmd == "run":
        return run_runs(args, gh)
    if args.cmd in ("wiki", "arch"):
        return run_bundle(args, gh)
    machine = Machine(gh)
    if args.cmd == "plan":
        return machine.plan_adjust(args.run, args.text, args.minor, args.decline)
    if args.cmd == "tree":
        return (machine.tree_add if args.action == "add" else machine.tree_remove)(args.ticket, args.name)
    if args.cmd == "pool" and args.of:
        if args.phase != "build":
            raise Refused({"ok": False, "reason": "of-is-for-build"})
        return {**machine.build_scope(args.of), **_stale(machine)}
    if args.cmd == "pool":
        return {"phase": args.phase, **machine.pool(args.phase, args.limit), **_stale(machine)}
    if args.cmd == "resolve":
        return {**machine.resolve(args.phase, args.target, args.resume), **_stale(machine)}
    if args.cmd == "claims":
        return machine.claims_load(args.file) if args.claims_cmd == "load" else machine.claim_release_stale(args.claim)
    if args.cmd == "pr":
        if args.pr_cmd == "open":
            if args.run:
                _cid, record = machine._run_to_write(args.run)  # refused for an absent run or the wrong tree, before any PR is opened
                if record["state"] == "done":
                    raise Refused({"ok": False, "reason": "run-done", "run": args.run})
            out = machine.pr_open(args.branch, args.title, args.body, args.base)
            if args.run:
                machine.run_note(args.run, data={"pr": out["pr"]})
            return out
        return machine.pr_ci(args.number) if args.pr_cmd == "ci" else machine.pr_merge(args.number, args.method, args.run)
    if args.cmd == "proto-pack":
        return machine.proto_pack(args.run, args.html, args.out, args.brief, args.height)
    if args.cmd == "backfill":
        return machine.backfill(args.out_dir)
    if args.cmd == "sync":
        have = None
        if args.have:
            try:
                with open(args.have, encoding="utf-8") as handle:
                    have = json.load(handle)
                if not isinstance(have, dict):
                    raise ValueError("not an object")
            except (OSError, ValueError) as err:
                raise Refused({"ok": False, "reason": "bad-have", "detail": str(err)[:200], "hint": "pass the meta/sync document as a JSON file, or leave --have out for a full sync"})
        if not (gh and gh.repo):
            raise Refused({"ok": False, "reason": "no-repo", "hint": "pass --repo OWNER/NAME or run in a clone with a GitHub remote"})
        return sync_plan(gh.repo, have, args.out_dir, args.seed)
    if args.cmd == "doctor":
        report = machine.doctor(WIKI_DIR, {} if args.no_wiki else None)
        if not args.verbose:
            report.pop("checks")
        return report
    raise SystemExit(f"unknown command {args.cmd}")
