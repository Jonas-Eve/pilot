"""The life of a run: start, park, end, restore, resume, its parent and children, what waits."""
import os
import re
import secrets
import tempfile
from pilot_lib import checks as pilot_checks
from .constants import split_csv
from .shell import Refused, git, git_identity, git_out
from .workflows import wf_cfg
from .config import now_iso, read_state
from . import shell


class LifecycleMixin:
    def run_start(self, workflow, target=None, data=None, session_id=None, session_url=None, who=None, parent=None):
        """Start a run: a target (ids, comma separated) is claimed with the run's branch, pushed together (`lost-race` when another run holds one); a run with no
        target is named by a short random id. The run is `<workflow>/<name>`."""
        wf = self._wf(workflow)
        if data is not None and not isinstance(data, dict):
            raise Refused({"ok": False, "reason": "bad-data", "hint": "`--data` is a JSON object"})
        if (data or {}).get("gate") is not None and data["gate"] not in pilot_checks.GATE_MODES:
            raise Refused({"ok": False, "reason": "bad-gate", "allowed": list(pilot_checks.GATE_MODES)})
        targets = split_csv(target) if target else []
        if wf_cfg(self.wfs, workflow)["consumes"] and not targets:
            raise Refused({"ok": False, "reason": "target-required", "workflow": workflow, "hint": "`pilot.py pool` lists what is free"})
        name = targets[0] if len(targets) == 1 else secrets.token_hex(4)
        if not re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)?", name):
            raise Refused({"ok": False, "reason": "bad-name", "name": name})
        run = f"{workflow}/{name}"
        old = self._load(run, quiet=True)
        if old and old["state"] != "done":
            raise Refused({"ok": False, "reason": "run-in-progress", "run": run, "step": old["step"], "hint": "`pilot.py run resume`"})
        if not parent and workflow == "ticket" and targets:  # a ticket of a change being built reports to that build, whether or not its session was launched with `--parent`
            build = f"build/{targets[0].split('/')[0]}"
            held = self._load(build, quiet=True)
            if held and held["state"] != "done":
                parent = build
        if parent:
            above = self._load(parent, quiet=True)
            if not above:
                raise Refused({"ok": False, "reason": "parent-not-found", "run": parent})
            if self.needs_cycle(workflow, parent):
                raise Refused({"ok": False, "reason": "needs-cycle", "run": parent, "hint": f"{workflow} is already in the chain of runs above this one"})
        record = {"v": 2, "workflow": workflow, "target": targets, "state": "running", "step": wf["steps"][0]["id"], "history": [], "loops": {},
                  "assumptions": [], "data": data or {}, "started": now_iso(), "session": self._new_session(session_id, session_url, who),
                  **({"parent": parent} if parent else {})}
        waiting = self._enter(record, wf["steps"][0])
        self._touch(record)
        db_claims = bool(targets) and self.claims_in_db()
        if db_claims:
            self.claim_check(workflow, targets)
            record["claim_token"] = secrets.token_hex(4)
        self._fresh = self._leave_old_run_branch(run) if targets else None
        if db_claims:
            record["lease"] = self._fresh["lease"]  # in the record before it is saved: a held run is read from here until its first push
        try:
            self._run_write(run, None, record, wf["steps"][0]["id"], claim=() if db_claims else targets, hold=db_claims)  # the branch is pushed by the first write after the claim was won
        finally:
            self._fresh = None
        claim = self.claim_take(run, workflow, targets, record["session"].get("who"), record.get("claim_token")) if db_claims else []
        return {"ok": True, "run": run, "claimed": [c["path"] for c in claim] if db_claims else [self.claim_ref(workflow, t) for t in targets], "step": self.step_view(wf["steps"][0]),
                **({"claims_stale": self.claims_stale()} if db_claims and self.claims_stale() else {}),
                **({"claim": claim, "hint": f"write `claim` with db_write before anything else; refused with 409 (the target is held): `pilot.py run end {run} --result lost-race`, then stand down; another refusal is a rule of the page: say it"} if claim else {}),
                **({"waiting": {"kind": waiting, "step": wf["steps"][0]["id"]}} if waiting else {}), "event": self._run_event(run, record, "start")}

    def run_park(self, number):
        """Save the working tree on demand (a session that ends with no step to advance). Every `run advance` and `run note` already does it."""
        cid, record = self._run_comment(number)
        self._touch(record)
        saved = self._run_write(number, cid, record)
        if saved == "nothing-to-park":
            return {"ok": True, "run": number, "parked": False, "reason": "nothing-to-park"}
        return {"ok": True, "run": number, "parked": True, "branch": record.get("branch"), "commit": record.get("commit"), "pushed": saved["pushed"],
                "event": self._run_event(number, record, "park"), **({"push_error": saved["push_error"]} if "push_error" in saved else {})}

    def run_end(self, number, result=None, data=None):
        """Close a run: the record stays on its branch (a Recette's record is read from it, a prototype's verdict too) and the claims are released.
        A successful end (no result, or `ok`) also returns `next`: what the finished workflow makes startable."""
        cid, record = self._run_comment(number)
        if record.get("question"):  # an open question is a human's to answer
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"],
                           "hint": "`pilot.py run answer` first"})
        if result == "lost-race" and self.claims_in_db() and not self.unpushed(record):
            raise Refused({"ok": False, "reason": "not-held", "run": number, "hint": "`lost-race` ends a run whose claim write was refused, before any other write of the run"})
        record.update({"state": "done", "ended": now_iso(), "result": result, "step": record["step"]})
        record.pop("wait", None)
        self._touch(record)
        if data:
            record["record"] = data
        notice = self._parent_notice(number, record)
        if notice:
            record["parent_told"] = False  # until `run told`: `doctor` lists a child that ended and never reported
        released = self.release(record, number)
        if result == "lost-race" and self.claims_in_db():  # this run never started: it leaves no record, no branch and no event, which would be the winner's
            self._drop_local_run(number)
            return {"ok": True, "run": number, "result": result, "released": released, "dropped": True,
                    **({"tell_parent": notice, "hint": "tell the parent as usual; there is no `run told`: the run left no record"} if notice else {})}
        record["claims_released"] = released
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "result": result, "released": released,
                **({"claim_release": self.release_ops} if self.release_ops else {}),
                **({"claim_unchecked": self.release_unchecked, "hint_claims": "the claim is not the one this run took (or the claims were not loaded): `pilot.py claims load`, then `pilot.py claims release <workflow>/<target>` if it is stale"} if self.release_unchecked else {}),
                **({"release_failed": self.release_failed, "hint": "origin refused the deletion: `pilot.py run prune --apply`, or the command it prints"} if self.release_failed else {}), "next": self._next(record["workflow"]) if result in (None, "ok") else [],
                **({"tell_parent": notice} if notice else {}), "event": self._run_event(number, record, "end")}

    def _drop_local_run(self, number):
        """Forget a run that was only ever local: its record file and its local branch."""
        path = self.record_path(number)
        if os.path.isfile(path):
            os.remove(path)
        branch = self.run_branch(number)
        if git_out("symbolic-ref", "-q", "--short", "HEAD") != branch:
            git("branch", "-D", branch)

    def _parent_notice(self, number, record):
        """What a child run owes its parent's session when it ends, composed by code: `{parent, session_id, message}` (`session_id` None: no session known,
        the human is told); None for a run without a parent. The message is sent, then `run told` records it."""
        parent = record.get("parent")
        if not parent:
            return None
        try:
            session = self._run_comment(parent)[1].get("session") or {}
        except Refused:
            session = {}
        url = session.get("url") or ""
        sid = url.rsplit("/", 1)[-1] if "/session_" in url else session.get("id")
        assumptions = [str(a.get("text") if isinstance(a, dict) else a)[:200] for a in record.get("assumptions", [])][:5]
        message = (f"{number} ended: {record.get('result') or 'ok'}." + (" Assumptions: " + " | ".join(assumptions) + "." if assumptions else "")
                   + f" Details: `python3 .pilot/pilot.py run show {number}`. Go on with `{parent}`: `python3 .pilot/pilot.py run wake`, then its `resume`.")
        return {"parent": parent, "session_id": sid, "message": message}

    def run_archivable(self, number):
        """What a parent checks before archiving the session of an ended child run: the run is done with a result `ok`, its parent was told and the run has a session. Returns that
        `session_id`; the parent then requires the session to be idle with no unpushed work (`get_session`) before `archive_session`. A refusal says why it must not be archived."""
        _cid, record = self._run_comment(number, fresh=True)
        if record.get("state") != "done" or record.get("result") not in (None, *pilot_checks.CHILD_OK):
            raise Refused({"ok": False, "reason": "not-ended-ok", "run": number, "state": record.get("state"), "result": record.get("result")})
        if not record.get("parent"):
            raise Refused({"ok": False, "reason": "no-parent", "run": number, "hint": "only a child's session is archived, by its parent"})
        if record.get("parent_told") is False:
            raise Refused({"ok": False, "reason": "parent-not-told", "run": number, "hint": "send `tell_parent`, then `run told`"})
        url = (record.get("session") or {}).get("url") or ""
        sid = url.rsplit("/", 1)[-1] if "/session_" in url else None  # `archive_session` takes the `session_…` id of the claude.ai URL, not a local session id
        if not sid:
            raise Refused({"ok": False, "reason": "no-session", "run": number})
        return {"ok": True, "run": number, "session_id": sid}

    def run_told(self, number):
        """Record that the parent's session was told of this ended run (the message `run end` returned as `tell_parent`)."""
        cid, record = self._run_comment(number)
        if record.get("state") != "done" or record.get("parent_told") is not False:
            raise Refused({"ok": False, "reason": "nothing-to-tell", "run": number, "hint": "only an ended run with a parent that `run end` asked to report"})
        record["parent_told"] = True
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "parent_told": True}

    def run_restore(self, number):
        """Bring the parked work back onto the current branch (fetch, then fast-forward or merge) without losing local changes:
        refused when the working tree holds changes that differ from the parked ones."""
        _cid, record = self._run_comment(number)
        branch = record.get("branch")
        if not branch:
            raise Refused({"ok": False, "reason": "no-branch", "run": number, "hint": "nothing was parked: `pilot.py run park` first"})
        if self.unpushed(record):  # origin's branch is an earlier run's: this run has nothing saved there
            return {"ok": True, "run": number, "branch": branch, "commit": record.get("commit"), "merged": "nothing-pushed", "fetched": False}
        remote, local = f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"
        fetched = git("remote", "get-url", "origin").returncode == 0 and git("fetch", "-q", "origin", f"+{local}:{remote}").returncode == 0
        found = [(r, git_out("rev-parse", "--verify", "-q", r)) for r in (remote, local)]
        found = [(r, sha) for r, sha in found if sha]
        if not found:
            raise Refused({"ok": False, "reason": "branch-missing", "branch": branch})
        ref, sha = found[0]
        if len(found) == 2 and git("merge-base", "--is-ancestor", found[0][1], found[1][1]).returncode == 0:
            ref, sha = found[1]  # the local branch is ahead of (or equal to) the fetched one
        differing = []
        status = git("status", "--porcelain", "-z", "--untracked-files=all").stdout.split("\0")  # raw: the first column may be a space
        paths, skip = [], False
        for entry in status:
            if skip or not entry:
                skip = False
                continue
            paths.append(entry[3:])
            skip = entry[0] in "RC" or entry[1] in "RC"  # the next entry is the source of a rename
        for path in paths:
            mine = git_out("hash-object", path) if os.path.isfile(path) else None
            parked = git_out("rev-parse", "-q", "--verify", f"{sha}:{path}") or None
            if mine != parked:
                differing.append(path)
        if differing:
            raise Refused({"ok": False, "reason": "dirty-worktree", "paths": differing,
                           "hint": "commit, stash or move these changes first: they differ from the parked work"})
        if paths:  # identical to the parked content: nothing is lost by clearing them before the merge
            git("stash", "push", "-q", "-u", check=True)
            git("stash", "drop", "-q", check=True)
        head = git_out("rev-parse", "HEAD")
        if head == sha or git("merge-base", "--is-ancestor", sha, head).returncode == 0:
            how = "already"
        elif git("merge-base", "--is-ancestor", head, sha).returncode == 0:
            git("merge", "-q", "--ff-only", sha, check=True)
            how = "fast-forward"
        else:
            if git("merge", "-q", "--no-edit", sha, env=git_identity()).returncode:
                git("merge", "--abort")
                raise Refused({"ok": False, "reason": "merge-conflict", "branch": branch,
                               "hint": f"merge {ref} by hand, then continue the run"})
            how = "merge"
        if git("ls-files", "--error-unmatch", "--", self.RUN_DIR).returncode == 0:  # the saved branch carries the run's record: it never belongs to the work
            git("rm", "-r", "-q", "--cached", "--", self.RUN_DIR, check=True)
            git("commit", "-q", "-m", "chore(pilot): untrack the run records", env=git_identity(), check=True)
        return {"ok": True, "run": number, "branch": branch, "commit": sha, "merged": how, "fetched": fetched}

    def run_resume(self, number, session_id=None, session_url=None, who=None):
        """Where a run stopped: its step, loop counters, assumptions and answers, and the parked branch to restore. The caller's
        session takes the run, refused (`session-race`) when another session wrote its own right after (whether the
        session on the run is still alive is the skills' and the cockpit's check, not the engine's).
        A run that waits for a human (an open question, a gate, an input, a discussion, an escalation) stays `waiting-human` and
        returns `ask_human`: the caller shows it to the present human, and `run answer` or `run advance` goes on from the answer.
        A run held by a coded wait condition stays `waiting` with its reason until it is met."""
        cid, record = self._run_comment(number, fresh=True)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        was = self.awaiting(record)
        fresh = self._new_session(session_id, session_url, who)
        steps = self._wf(record["workflow"])["steps"]
        index = self._step_index(record, steps)
        waiting = None
        needs = (record.get("wait") or {}).get("condition") == "child-ended"
        if was is None and needs and (held := self._condition_problems("child-ended", number, record)):
            waiting = self._hold(record, {"id": record["step"], "condition": "child-ended"}, held)  # the child has not ended well: stays parked
        elif was is None:
            record["state"] = "running"
            record.pop("awaiting", None)
            if needs:
                record["history"].append({"step": record["step"], "at": now_iso(), "result": "ok", "auto": "child-ended"})
                record.pop("waits_on", None)
            target, problems = self._pass_waits(number, record, steps, index)  # a wait step: re-evaluated now
            if problems:
                waiting = self._hold(record, steps[target], problems)
            else:
                record.pop("wait", None)
                if target >= len(steps):
                    record["state"] = "done"
                else:
                    record["step"] = steps[target]["id"]
                    was = None if not self._enter(record, steps[target]) else self.awaiting(record)
        self._touch(record, fresh)
        self._run_write(number, cid, record)
        self._verify_session(number, record["session"])
        shown = self.run_show(number)
        if waiting:
            shown["waiting"], shown["current"] = waiting, None
        elif was is not None:
            ask = {"kind": was["kind"], "step": was["step"], "wait_id": self.wait_id(record)}
            if was["kind"] == "question":
                ask["text"] = record["question"]["text"]
            elif (record["data"] or {}).get("escalated"):
                ask["failures"] = record["data"]["escalated"]
            shown["ask_human"] = ask
        if record.get("branch"):
            shown["restore"] = f"python3 .pilot/pilot.py run restore {number}"
            shown["branch"] = record["branch"]
        return {**shown, "event": self._run_event(number, record, "resume")}

    def parent_chain(self, run):
        """The runs above `run`, nearest first: [(run, record)] following `parent` (a cycle or a missing record stops it)."""
        chain, seen = [], {run}
        while run:
            record = self._load(run, quiet=True)
            if not record or run in [c for c, _r in chain] or not record.get("parent") or record["parent"] in seen:
                break
            run = record["parent"]
            seen.add(run)
            parent = self._load(run, quiet=True)
            if not parent:
                break
            chain.append((run, parent))
        return chain

    def needs_cycle(self, workflow, run):
        """`needs-cycle` when `workflow` is the workflow of `run` or of a run above it: a workflow cannot need one already in its chain."""
        mine = (self._load(run, quiet=True) or {}).get("workflow")
        return workflow == mine or workflow in [r.get("workflow") for _c, r in self.parent_chain(run)]

    def run_needs(self, number, workflow, intent):
        """Park run `number` at its current step until a child run of `workflow` (started with `--parent <number>`) ends well: a workflow that needs another.
        Returns the `launch` command; `spawn` is `auto` (open the child's session without asking) only when the run's gate mode is `never`. `needs-cycle` when `workflow` is in the run's chain."""
        _cid, record = self._run_comment(number, fresh=True)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if workflow not in self.wfs or workflow == "ticket":
            raise Refused({"ok": False, "reason": "unknown-workflow", "workflow": workflow, "allowed": sorted(w for w in self.wfs if w != "ticket")})
        if not str(intent or "").strip():
            raise Refused({"ok": False, "reason": "intent-required"})
        if self.needs_cycle(workflow, number):
            raise Refused({"ok": False, "reason": "needs-cycle", "workflow": workflow, "hint": "a workflow cannot need one already in its chain of parents"})
        spawn = pilot_checks.spawn_decision(pilot_checks.run_gate_mode(record, read_state()), True)  # a missing workflow always asks, unless the mode is never
        record["waits_on"] = {"workflow": workflow, "intent": intent.strip(), "spawn": spawn}
        record["state"] = "waiting"
        record["wait"] = {"condition": "child-ended", "reason": "needs", "since": now_iso(), "checked": now_iso(), "run": number}
        self._touch(record)
        self._run_write(number, _cid, record)
        return {"ok": True, "run": number, "waits_on": record["waits_on"], "launch": {"command": self.spawn_command(number, record["waits_on"]), "spawn": spawn},
                "event": self._run_event(number, record, "park")}

    def spawn_command(self, number, waits_on):
        """The command that launches the child a parked run waits for."""
        intent = (waits_on.get("intent") or "").replace('"', "'")
        return f'/pilot-{waits_on["workflow"]} "{intent}" --parent {number}'

    def run_spawn_list(self):
        """The parked runs that wait for a child, with the command that launches it (`launch`, none once a child run exists) and the child's state."""
        runs = self.list_runs()
        out = []
        for item in runs:
            record = item["record"]
            if record.get("state") != "waiting" or not record.get("waits_on"):
                continue
            kids = [k for k in runs if k["record"].get("parent") == item["run"] and k["record"].get("workflow") == record["waits_on"]["workflow"]]
            kid = kids[-1] if kids else None
            row = {"run": item["run"], "waits_on": record["waits_on"], "child": kid["run"] if kid else None,
                   "child_state": (kid["record"].get("result") or kid["record"].get("state")) if kid else None}
            if not kid:
                row["launch"] = self.spawn_command(item["run"], record["waits_on"])
            out.append(row)
        return {"ok": True, "spawn": out}

    def run_wake(self):
        """The parked runs whose coded wait condition now holds on the default branch (their dependency, need or design system is merged): `wake` lists
        each with the `session_id` that holds it (None: a local or unknown session) and the `resume` command that continues it; `waiting` the others."""
        shell.fetch_coordination_refs()
        base = next((r for r in ("origin/main", "main", "origin/master", "master") if git("rev-parse", "--verify", "-q", r).returncode == 0), None)
        parked = [i for i in self.list_runs() if i["record"].get("state") == "waiting" and (i["record"].get("wait") or {}).get("condition")]
        if not base or not parked:
            return {"ok": True, "wake": [], "waiting": [{"run": i["run"], "reason": (i["record"].get("wait") or {}).get("reason")} for i in parked]}
        wake, waiting = [], []
        with tempfile.TemporaryDirectory() as tmp:
            tree = os.path.join(tmp, "base")
            if git("worktree", "add", "--detach", tree, base).returncode:
                raise Refused({"ok": False, "reason": "git-failed", "command": "git worktree add"})
            try:
                for item in parked:
                    record, wait = item["record"], item["record"]["wait"]
                    target = (record.get("target") or [""])[0]
                    ctx = pilot_checks.Ctx({"ticket": target, "change": target.split("/")[0]}, tree, record.get("data"), self, record)
                    fn = pilot_checks.CONDITIONS.get(wait["condition"])
                    try:
                        problems = [p for p in fn(ctx) if not p.get("info")] if fn else []
                    except Exception:  # e.g. the run's ticket is not on the default branch: that run stays parked, the others are still woken
                        problems = [{"code": "condition-unreadable"}]
                    if problems:
                        waiting.append({"run": item["run"], "reason": problems[0]["code"]})
                        continue
                    url = ((record.get("session") or {}).get("url")) or ""
                    wake.append({"run": item["run"], "workflow": record["workflow"], "session_id": url.rsplit("/", 1)[-1] if "/session_" in url else None,
                                 "resume": f"/pilot-{record['workflow']} --resume {item['run'].split('/', 1)[1]}"})
            finally:
                git("worktree", "remove", "--force", tree)
        return {"ok": True, "wake": wake, "waiting": waiting}
