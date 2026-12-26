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
        if wf_cfg(self.wfs, workflow)["consumes"] and not wf_cfg(self.wfs, workflow)["optional_target"] and not targets:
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
                  "assumptions": [], "data": {**({"mode": "design"} if parent and workflow == "proto" else {}), **(data or {})}, "started": now_iso(), "session": self._new_session(session_id, session_url, who),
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
        cid, record = self._run_to_write(number)
        self._touch(record)
        saved = self._run_write(number, cid, record)
        if saved == "nothing-to-park":
            return {"ok": True, "run": number, "parked": False, "reason": "nothing-to-park"}
        return {"ok": True, "run": number, "parked": True, "branch": record.get("branch"), "commit": record.get("commit"), "pushed": saved["pushed"],
                "event": self._run_event(number, record, "park"), **({"push_error": saved["push_error"]} if "push_error" in saved else {})}

    def runs_under(self, run):
        """The records of the runs whose parent is `run`."""
        return [item["record"] for item in self.list_runs() if item["record"].get("parent") == run]

    def carried(self, run, record=None):
        """What `run` recalls of itself and the runs under it: {adjustments, assumptions (of its ticket runs)}, without the adjustments a redesign dropped."""
        record = record or self._load(run, quiet=True) or {}
        under = self.runs_under(run)
        parent = self._load(record["parent"], quiet=True) if record.get("parent") else None
        dropped = {a for r in [record, parent or {}] + under for a in (r.get("data") or {}).get("dropped_adjustments") or []}
        adjustments = [a for r in [record] + under for a in (r.get("data") or {}).get("adjustments") or [] if a not in dropped]
        gone = {f"technical adjustment: {a}" for a in dropped}
        assumptions = [a for r in [record] + [u for u in under if u.get("workflow") == "ticket"] for a in r.get("assumptions") or [] if a not in gone]
        return {"adjustments": list(dict.fromkeys(adjustments)), "assumptions": list(dict.fromkeys(assumptions))}

    def judge_notes(self, run, record):
        """What a judge still refused when `run`, or a run under it, went on past it (`judge_under`: kept from the runs under it before they were pruned)."""
        notes = [f"{step}: {line}" for r in [record] + self.runs_under(run) for step, lines in ((r.get("data") or {}).get("judge_notes") or {}).items() for line in lines]
        return list(dict.fromkeys(notes + ((record.get("data") or {}).get("judge_under") or [])))

    def adjustments(self, run, record=None):
        """The technical adjustments of `run` and the runs under it (a build and its tickets)."""
        return self.carried(run, record)["adjustments"]

    def keep_carried(self, run):
        """Copy onto `run`'s record what it recalls of the runs under it."""
        if not self._load(run, quiet=True):
            return
        cid, record = self._run_comment(run)
        found = self.carried(run, record)
        own = record["data"].get("judge_notes") or {}
        under = [n for n in self.judge_notes(run, record) if not any(n == f"{step}: {line}" for step, lines in own.items() for line in lines)]
        kept = found != {"adjustments": record["data"].get("adjustments") or [], "assumptions": record.get("assumptions") or []}
        if kept or under != (record["data"].get("judge_under") or []):
            if under:
                record["data"]["judge_under"] = under
            record["data"]["adjustments"], record["assumptions"] = found["adjustments"], found["assumptions"]
            self._touch(record)
            self._run_write(run, cid, record)

    def plan_adjust(self, number, text=None, minor=False, decline=False):
        """Record a light technical adjustment of a build or ticket run: in the plan's `## Adjustments` (the only way a build moves its design, the decisions stay
        `tech`'s), carried to `change/<ID>` and the ticket trees, and recalled at the run's end. `minor` (no impact: not asked) records it as an assumption too;
        otherwise it is the human's choice, refused without a recorded answer. `decline`: the answer approves no change, it is used up and the plan is left as it is.
        A question is never ruled by the gate mode."""
        cid, record = self._run_comment(number)
        self.check_tree(number, record)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if record["workflow"] not in ("build", "ticket") or not record.get("target"):
            raise Refused({"ok": False, "reason": "not-a-build-run", "run": number})
        # the answer to `run ask`, or to the QUESTION of the step still re-running with it
        asked = next((a for a in reversed(record.get("answers") or []) if a.get("question") and not a.get("used") and (a.get("adjust") or a.get("to") == record["step"])), None)
        if not minor and (record.get("question") or not asked):
            raise Refused({"ok": False, "reason": "no-human-answer", "run": number,
                           "hint": "put it to the human (`run ask`) and record the answer (`run answer`) first: one answer, one adjustment; `--minor` only for a change with no impact"})
        if decline:
            if minor or not asked:
                raise Refused({"ok": False, "reason": "no-human-answer", "run": number, "hint": "`--decline` uses up a recorded answer"})
            asked["used"] = True
            self._touch(record)
            self._run_write(number, cid, record)
            return {"ok": True, "run": number, "declined": True}
        line = " ".join(str(text or "").split())
        if not line:
            raise Refused({"ok": False, "reason": "text-required"})
        change = record["target"][0].split("/")[0]
        done = pilot_checks.publish_plan(".", change, lambda plan: pilot_checks.plan_adjusted(plan, line), f"chore(pilot): adjust the plan of {change}")
        if done.get("problems"):
            raise Refused({"ok": False, "reason": done["problems"][0]["code"], "problems": done["problems"]})

        def readopt(other):
            data = other["data"]
            data["dropped_adjustments"] = [a for a in data.get("dropped_adjustments", []) if a != line]

        readopt(record)
        if record.get("parent"):
            held = self._load(record["parent"], quiet=True)
            if held and line in held["data"].get("dropped_adjustments", []):
                self._on_build(record["parent"], readopt)
        if not minor:
            asked["used"] = True
        kept = record["data"].setdefault("adjustments", [])
        if line not in kept:
            kept.append(line)
            if minor:
                record["assumptions"].append(f"technical adjustment: {line}")
        self._touch(record)
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "adjustment": line, **done}

    @staticmethod
    def _default_change(change):
        """{path: text} of `changes/<ID>/` on the default branch, {} when it is not there."""
        for ref in ("origin/main", "origin/master", "main", "master"):
            names = git("ls-tree", "-r", "--name-only", ref, "--", f"changes/{change}").stdout.split()
            if names:
                return {name: git("show", f"{ref}:{name}").stdout for name in names}
        return {}

    def design_stale(self, record):
        """True when the plan on the default branch was written for other requirements than those there now (a `need` run moved them)."""
        change = (record.get("target") or [""])[0].split("/")[0]
        shell.fetch_coordination_refs()
        files = self._default_change(change) if change else {}
        recorded = pilot_checks.parse_spec(files.get(f"changes/{change}/plan.md", ""))["front"].get("requirements")
        if not recorded:
            return False
        with tempfile.TemporaryDirectory() as tmp:
            pilot_checks.write_files(tmp, files)
            return recorded != pilot_checks.requirements_fingerprint(os.path.join(tmp, "changes", change))

    @staticmethod
    def _moved_on_default(since, prefix):
        """{path: text, None when deleted} of what the default branch changed under `prefix` since `since` left it."""
        for ref in ("origin/main", "origin/master", "main", "master"):
            base = git_out("merge-base", since, ref)
            if base:
                listed = git("diff", "--name-status", "--no-renames", base, ref, "--", prefix).stdout.splitlines()
                return {path: None if flag == "D" else git("show", f"{ref}:{path}").stdout for flag, path in (line.split("\t", 1) for line in listed)}
        return {}

    def _refresh(self, number, cid, record):
        """Apply a pending `data.refresh`: the files a needed run changed on the default branch replace this run's (never `plan.md`). The paths written."""
        prefix = (record.get("data") or {}).pop("refresh", None)
        if not prefix:
            return []
        shell.fetch_coordination_refs()  # a run with no target claimed nothing: nothing has fetched the needed run's merge
        files = {p: t for p, t in self._moved_on_default(record.get("commit") or "HEAD", prefix).items() if not p.endswith("/plan.md")}
        pilot_checks.write_files(".", files)
        self._touch(record)
        self._run_write(number, cid, record)
        return sorted(files)

    def sync_design(self, record):
        """After a `need`, `tech` or `proto` run a build waited for: the change and the architecture as the default branch now holds them (requirements,
        decisions, entries) reach `change/<ID>` and the ticket trees. When tickets already exist, `redesigned` names the decisions and requirements that moved, each to be taken up by a ticket not done yet."""
        change = (record.get("target") or [""])[0].split("/")[0]
        if record["workflow"] not in ("build", "ticket") or not change:
            return None
        shell.fetch_coordination_refs()
        files = self._default_change(change)
        plan_path = f"changes/{change}/plan.md"
        designed = files.pop(plan_path, None)
        if designed is None:
            return None
        ref = next((r for r in (f"origin/change/{change}", f"change/{change}") if not git("rev-parse", "--verify", "-q", r).returncode), None)
        show = lambda path: git("show", f"{ref}:{path}").stdout if ref else ""
        held = [n for n in git("ls-tree", "-r", "--name-only", ref, "--", f"changes/{change}").stdout.split() if "/specs/" in n] if ref else []
        extra = {**{n: None for n in held if n not in files}, **files}
        if ref:
            for prefix in ("architecture", pilot_checks.DESIGN_FILE):
                extra.update(self._moved_on_default(ref, prefix))
        before = show(plan_path) or (pilot_checks.read_text(plan_path) if os.path.isfile(plan_path) else "")
        left = pilot_checks.adjustment_lines(pilot_checks.plan_redesigned(before, designed))
        dropped = [l for l in pilot_checks.adjustment_lines(before) if l not in left]
        redesigned = None
        tickets = pilot_checks.plan_tickets(pilot_checks.parse_spec(show(plan_path)))
        if tickets:
            body = pilot_checks.block_body
            was, now = pilot_checks.decision_blocks(show(plan_path)), pilot_checks.decision_blocks(designed)
            requirements = []
            for path, text in extra.items():  # `extra` also holds the spec files the default branch no longer has
                if "/specs/" not in path or path.endswith("/personas.md"):
                    continue
                def states(source):
                    ops = pilot_checks.delta_operations(pilot_checks.parse_spec(source))
                    return {b["id"]: f"{op}\n{body(b)}" for op in ("ADDED", "MODIFIED", "REMOVED") for b in ops[op]}
                before, after = states(show(path)), states(text or "")
                requirements += [f"{os.path.basename(path)[:-3]}#{rid}" for rid in {**before, **after} if before.get(rid) != after.get(rid)]
            decisions = [d for d, body in now.items() if was.get(d) != body]
            if decisions or requirements:
                done, _claimed = pilot_checks.git_ticket_states(".", change, tickets)
                redesigned = {"decisions": decisions, "requirements": requirements, "done": sorted(done)}
        out = pilot_checks.publish_plan(".", change, lambda plan: pilot_checks.plan_redesigned(plan, designed), f"chore(pilot): the new design of {change}", extra, take_default=True)
        if not out.get("problems"):
            self._drop_adjustments(record, dropped)
            if redesigned:
                out["redesigned"] = {**redesigned, "dropped": dropped}
        return out

    def redesign_build(self, number, record, redesigned):
        """Send the build of the change back to its `corrections` step (from `join` on: a build that has not reached it is held there later) with what must be ticketed.
        Returns True when `record` is that build's (the caller writes it); a ticket's redesign moves its build's record here."""
        change = record["target"][0].split("/")[0]
        build, mine = (number, True) if record["workflow"] == "build" else (f"build/{change}", False)
        if mine:
            self._send_back(record, redesigned)
            return True
        self._on_build(build, lambda other: self._send_back(other, redesigned))
        return False

    def _on_build(self, build, change):
        """Apply `change` to the record of `build` and save it, from a ticket's session."""
        here = os.getcwd()  # the build's record and work are the main tree's: written from a ticket tree they would carry its files
        os.chdir(os.path.dirname(os.path.realpath(git_out("rev-parse", "--git-common-dir", check=True))))
        try:
            cid, other = self._run_comment(build, fresh=True)
            if other["state"] != "done":
                change(other)
                self._touch(other)
                self._run_write(build, cid, other)
        finally:
            os.chdir(here)

    @staticmethod
    def _drop_adjustments(record, lines):
        """A redesign took `lines` out of the plan: `adjustments` recalls them no more, whichever run of the change recorded them."""
        if lines:
            data = record["data"]
            data["dropped_adjustments"] = [*data.get("dropped_adjustments", []), *(l for l in lines if l not in data.get("dropped_adjustments", []))]
            data["adjustments"] = [a for a in data.get("adjustments", []) if a not in lines]

    def _send_back(self, record, redesigned):
        if record["state"] == "done":
            return  # an ended build stays ended: a ticket resumed after it cannot bring it back
        redesigned = dict(redesigned)
        self._drop_adjustments(record, redesigned.pop("dropped", []))
        ids = [s["id"] for s in self._wf("build")["steps"]]
        old = record["data"].get("redesigned")
        if old:  # what the earlier redesign moved and no ticket took up stays to be ticketed
            change = record["target"][0].split("/")[0]
            plan = next((p.stdout for ref in (f"origin/change/{change}", f"change/{change}") if not (p := git("show", f"{ref}:changes/{change}/plan.md")).returncode), "")
            tickets = pilot_checks.plan_tickets(pilot_checks.parse_spec(plan))
            for p in pilot_checks.redesign_not_ticketed({"redesigned": old}, tickets):
                key = "decisions" if "decision" in p else "requirements"
                value = p.get("decision") or p.get("requirement")
                if value not in redesigned[key]:
                    redesigned = {**redesigned, key: [*redesigned[key], value]}
        record["data"]["redesigned"] = redesigned
        if ids.index(record["step"]) >= ids.index("corrections"):
            record["step"], question = "corrections", record.get("question")
            if question:  # the question stays to be answered: the run goes on at `corrections` after it
                question["step"], question["back"] = "corrections", {"state": "running", "awaiting": None}
                record["state"], record["awaiting"] = "waiting-human", {"kind": "question", "step": "corrections"}
                record.pop("wait", None)
            elif (record.get("wait") or {}).get("condition") != "child-ended":  # a build waiting on its own child stays parked
                record["state"] = "running"
                record.pop("awaiting", None)
                record.pop("wait", None)

    def run_end(self, number, result=None, data=None):
        """Close a run: the record stays on its branch (a Recette's record is read from it, a prototype's verdict too) and the claims are released.
        A successful end (no result, or `ok`) also returns `next`: what the finished workflow makes startable."""
        cid, record = self._run_to_write(number)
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
        released = self.release(record, number)
        if result == "lost-race" and self.claims_in_db():  # this run never started: it leaves no record, no branch and no event, which would be the winner's
            self._drop_local_run(number)
            return {"ok": True, "run": number, "result": result, "released": released, "dropped": True}
        record["claims_released"] = released
        self._run_write(number, cid, record)
        carried = {**self.carried(number, record), "judge": self.judge_notes(number, record)}
        return {"ok": True, "run": number, "result": result, "released": released,
                **({"claim_release": self.release_ops} if self.release_ops else {}),
                **({"claim_unchecked": self.release_unchecked, "hint_claims": "the claim is not the one this run took (or the claims were not loaded): `pilot.py claims load`, then `pilot.py claims release <workflow>/<target>` if it is stale"} if self.release_unchecked else {}),
                **({"release_failed": self.release_failed, "hint": "origin refused the deletion: `pilot.py run prune --apply`, or the command it prints"} if self.release_failed else {}), "next": self._next(record["workflow"]) if result in (None, "ok") else [],
                **{k: v for k, v in carried.items() if v},
                "event": self._run_event(number, record, "end")}

    def _drop_local_run(self, number):
        """Forget a run that was only ever local: its record file and its local branch."""
        path = self.record_path(number)
        if os.path.isfile(path):
            os.remove(path)
        branch = self.run_branch(number)
        if git_out("symbolic-ref", "-q", "--short", "HEAD") != branch:
            git("branch", "-D", branch)

    def run_restore(self, number, prefer_head=False):
        """Bring the parked work back onto the current branch (fetch, then fast-forward or merge) without losing local changes:
        refused when the working tree holds changes that differ from the parked ones."""
        cid, record = self._run_to_write(number)
        branch = record.get("branch")
        if not branch:
            raise Refused({"ok": False, "reason": "no-branch", "run": number, "hint": "nothing was parked: `pilot.py run park` first"})
        if self.unpushed(record):  # origin's branch is an earlier run's: this run has nothing saved there
            refreshed = self._refresh(number, cid, record)
            return {"ok": True, "run": number, "branch": branch, "commit": record.get("commit"), "merged": "nothing-pushed", "fetched": False, **({"refreshed": refreshed} if refreshed else {})}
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
            theirs = ("-X", "ours") if prefer_head or (record.get("data") or {}).get("refresh") else ()  # a needed run's work wins over the parked one
            if git("merge", "-q", "--no-edit", *theirs, sha, env=git_identity()).returncode:
                git("merge", "--abort")
                raise Refused({"ok": False, "reason": "merge-conflict", "branch": branch,
                               "hint": f"merge {ref} by hand, then continue the run"})
            how = "merge"
        if git("ls-files", "--error-unmatch", "--", self.RUN_DIR).returncode == 0:  # the saved branch carries the run's record: it never belongs to the work
            git("rm", "-r", "-q", "--cached", "--", self.RUN_DIR, check=True)
            git("commit", "-q", "-m", "chore(pilot): untrack the run records", env=git_identity(), check=True)
        refreshed = self._refresh(number, cid, record)
        return {"ok": True, "run": number, "branch": branch, "commit": sha, "merged": how, "fetched": fetched, **({"refreshed": refreshed} if refreshed else {})}

    def run_resume(self, number, session_id=None, session_url=None, who=None):
        """Where a run stopped: its step, loop counters, assumptions and answers, and the parked branch to restore. The caller's
        session takes the run, refused (`session-race`) when another session wrote its own right after (whether the
        session on the run is still alive is the skills' and the cockpit's check, not the engine's).
        A run that waits for a human (an open question, a gate, an input, a discussion, an escalation) stays `waiting-human` and
        returns `ask_human`: the caller shows it to the present human, and `run answer` or `run advance` goes on from the answer.
        A run held by a coded wait condition stays `waiting` with its reason until it is met."""
        cid, record = self._run_to_write(number, fresh=True)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        was = self.awaiting(record)
        if (was is None and (record.get("waits_on") or {}).get("workflow") == "need" and record["workflow"] in ("build", "ticket")
                and not self._condition_problems("child-ended", number, record) and self.design_stale(record)):
            parked = self.run_needs(number, "tech", "the requirements moved: redesign")  # `tech` is required: `need` alone never reaches a build
            return {**parked, "reason": "plan-stale"}
        fresh = self._new_session(session_id, session_url, who)
        steps = self._wf(record["workflow"])["steps"]
        index = self._step_index(record, steps)
        restored = False
        waiting, synced = None, None
        needs = (record.get("wait") or {}).get("condition") == "child-ended"
        if was is None and needs and (held := self._condition_problems("child-ended", number, record)):
            waiting = self._hold(record, {"id": record["step"], "condition": "child-ended"}, held)  # the child has not ended well: stays parked
        elif was is None:
            record["state"] = "running"
            record.pop("awaiting", None)
            if needs:
                waited = (record.get("waits_on") or {}).get("workflow")
                if record["workflow"] not in ("build", "ticket"):  # its own tree takes what the child merged, once the saved work is back
                    change = (record.get("target") or [""])[0] or record["data"].get("change") or ""
                    prefix = {"need": change and f"changes/{change}", "tech": "architecture", "proto": pilot_checks.DESIGN_FILE}.get(waited)
                    if waited == "need" and record["workflow"] == "tech" and not (change and self._default_change(change)):
                        prefix = "changes"  # a free request's change is not merged: `need` wrote another, under a new id
                    if prefix:
                        record["data"]["refresh"] = prefix
                if waited in ("tech", "need", "proto"):
                    if record["workflow"] in ("build", "ticket") and record.get("branch"):
                        try:
                            self.run_restore(number, prefer_head=True)  # sync_design then takes the tickets from `change/<ID>`
                            restored = True
                        except Refused:  # this tree holds work of its own: left as it is, `run restore` stays to be run
                            pass
                    synced = self.sync_design(record)
                    if synced and synced.get("problems"):
                        raise Refused({"ok": False, "reason": synced["problems"][0]["code"], "problems": synced["problems"]})
                    if synced and synced.get("redesigned") and self.redesign_build(number, record, synced["redesigned"]):
                        index = self._step_index(record, steps)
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
        refreshed = [] if record.get("branch") else self._refresh(number, cid, record)
        shown = self.run_show(number)
        if restored:
            shown.pop("restore", None)
        pending = [{"question": a["question"], "answer": a["answer"]} for a in record.get("answers") or [] if a.get("adjust") and not a.get("used")]
        if pending:  # the adjustment these answers allow is still to make (`plan adjust`)
            shown["adjust_pending"] = pending
        if refreshed:
            shown["refreshed"] = refreshed
        if waiting:
            shown["waiting"], shown["current"] = waiting, None
        elif was is not None:
            ask = {"kind": was["kind"], "step": was["step"], "wait_id": self.wait_id(record)}
            if was["kind"] == "question":
                ask["text"] = record["question"]["text"]
            elif (record["data"] or {}).get("escalated"):
                ask["failures"] = record["data"]["escalated"]
            shown["ask_human"] = ask
        if record.get("branch") and not restored:
            shown["restore"] = f"python3 .pilot/pilot.py run restore {number}"
            shown["branch"] = record["branch"]
        return {**shown, **({"design_synced": synced} if synced else {}), "event": self._run_event(number, record, "resume")}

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
        Returns the `launch` command; `spawn` is `auto` (invoke the child's skill without asking) only when the run's gate mode is `never`. `needs-cycle` when `workflow` is in the run's chain."""
        _cid, record = self._run_to_write(number, fresh=True)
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
        flag = " --edit" if waits_on["workflow"] == "proto" else ""  # a needed prototype run is its design-system entry
        parent, _, target = number.partition("/")
        change = target.split("/")[0] if parent in ("build", "ticket", "tech") and target.startswith("CHG-") else ""  # a child works its parent's change, never a new one
        if not change and parent == "tech":
            change = ((self._load(number, quiet=True) or {}).get("data") or {}).get("change") or ""  # a free request names the change it wrote
            change = change if change and self._default_change(change) else ""  # still only on this run's branch: `need` cannot rework it
        if change and waits_on["workflow"] == "tech":
            return f'/pilot-tech {change} --direction "{intent}" --parent {number}'
        if change and waits_on["workflow"] == "need":
            return f'/pilot-need "{intent}" --rework {change} --parent {number}'
        return f'/pilot-{waits_on["workflow"]}{flag} "{intent}" --parent {number}'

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

    @staticmethod
    def worktrees():
        """{branch: path} of the branches checked out in a worktree of this repository."""
        found, path = {}, None
        for line in git_out("worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("branch refs/heads/") and path:
                found[line[len("branch refs/heads/"):]] = path
        return found

    def _run_to_write(self, number, fresh=False):
        """`_run_comment` for a command that changes the run: refused (`wrong-tree`) before it has done anything."""
        cid, record = self._run_comment(number, fresh=fresh)
        self.check_tree(number, record)
        return cid, record

    def check_tree(self, run, record):
        """A ticket run whose branch is checked out in a worktree is written from that worktree only, and no other run from a ticket's worktree
        (`wrong-tree`): saving from another tree would put that tree's files on the run's branch."""
        if record.get("workflow") != "ticket" or not record.get("target"):
            here = os.path.realpath(git_out("rev-parse", "--show-toplevel") or ".")
            main = os.path.dirname(os.path.realpath(git_out("rev-parse", "--git-common-dir") or "."))
            if here.startswith(main + ".trees" + os.sep) and any(b.startswith("ticket/") and os.path.realpath(p) == here for b, p in self.worktrees().items()):
                raise Refused({"ok": False, "reason": "wrong-tree", "run": run, "path": main, "hint": f"run this command from {main}"})
            return
        path = self.worktrees().get(f"ticket/{record['target'][0]}")
        if path and os.path.realpath(path) != os.path.realpath(git_out("rev-parse", "--show-toplevel")):
            raise Refused({"ok": False, "reason": "wrong-tree", "run": run, "path": path, "hint": f"run this command from {path}"})

    def tree_add(self, ticket=None, name=None):
        """A worktree next to the repository (`<root>.trees/<name>`), so that several runs work at once: of `ticket` (CHG-nnn/TCK-nn) on its branch
        `ticket/<ID>/<TCK>` (made from `change/<ID>` when new), else (`name`, a needed workflow) detached on the default branch. An existing one is returned
        as it is. `commands.setup`, when declared, runs once in a new tree."""
        if not ticket and not name:
            raise Refused({"ok": False, "reason": "tree-target-required"})
        label = (ticket or name).replace("/", "-")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", label):
            raise Refused({"ok": False, "reason": "bad-name", "name": ticket or name})
        common = os.path.realpath(git_out("rev-parse", "--git-common-dir", check=True))
        root = os.path.dirname(common)
        path = os.path.join(root + ".trees", label)
        git("worktree", "prune")
        branch = f"ticket/{ticket}" if ticket else None
        held = self.worktrees().get(branch) if branch else None
        if name and not ticket and os.path.isdir(path):  # a needed workflow's tree is reused: it must start from the default branch again
            if [l for l in git("-C", path, "status", "--porcelain").stdout.splitlines() if not l[3:].startswith(".pilot/")]:
                raise Refused({"ok": False, "reason": "tree-dirty", "path": path, "hint": "another run left work there: commit or discard it first"})
            shell.fetch_coordination_refs()
            latest = next((r for r in ("origin/main", "origin/master", "main", "master") if not git("rev-parse", "--verify", "-q", r).returncode), None)
            if latest:
                git("-C", path, "checkout", "-q", "--detach", latest)
        if held or os.path.isdir(path):
            return {"ok": True, "path": held or path, "existing": True}
        shell.fetch_coordination_refs()
        have = lambda ref: git("rev-parse", "--verify", "-q", ref).returncode == 0
        if ticket:
            cid = ticket.split("/")[0]
            if have(f"refs/heads/{branch}"):
                args = [path, branch]
            else:
                base = next((r for r in (f"refs/remotes/origin/{branch}", f"refs/remotes/origin/change/{cid}", f"refs/heads/change/{cid}") if have(r)), None)
                if not base:
                    raise Refused({"ok": False, "reason": "change-branch-missing", "branch": f"change/{cid}"})
                args = ["--no-track", "-b", branch, path, base]
        else:
            base = next((r for r in ("origin/main", "origin/master", "main", "master") if have(r)), None)
            if not base:
                raise Refused({"ok": False, "reason": "no-default-branch"})
            args = ["--detach", path, base]
        git("worktree", "add", "-q", *args, check=True)
        out = {"ok": True, "path": path, "existing": False}
        setup = pilot_checks.project_command(path, "setup")
        if setup:
            ok, status, tail = pilot_checks.run_project_command(path, setup)
            if not ok:
                git("worktree", "remove", "--force", path, check=True)  # an existing tree is reused without setup: leave none half made
                if "-b" in args:
                    git("branch", "-q", "-D", branch)
                raise Refused({"ok": False, "reason": "setup-failed", "detail": f"exit {status}: {tail}"})
        return out

    def tree_remove(self, ticket=None, name=None):
        """Remove the worktree of `tree add`; refused (`tree-dirty`) while it holds changes its run has not merged or saved."""
        label = (ticket or name or "").replace("/", "-")
        common = os.path.realpath(git_out("rev-parse", "--git-common-dir", check=True))
        path = os.path.join(os.path.dirname(common) + ".trees", label)
        if not label or not os.path.isdir(path):
            return {"ok": True, "removed": False}
        dirty = [l[3:] for l in git("-C", path, "status", "--porcelain").stdout.splitlines() if not l[3:].startswith(".pilot/")]
        if dirty:
            raise Refused({"ok": False, "reason": "tree-dirty", "path": path, "paths": dirty[:20], "hint": "commit or discard them first"})
        git("worktree", "remove", "--force", path, check=True)
        return {"ok": True, "removed": True, "path": path}

    def resume_command(self, workflow, name):
        """The command that continues a run: an internal workflow (no skill of its own) is resumed through the skill that drives it."""
        return f"/pilot-{(self.wfs.get(workflow) or {}).get('driven_by') or workflow} --resume {name}"

    def run_wake(self):
        """The parked runs whose coded wait condition now holds on the default branch (their dependency or need is merged): `wake` lists
        each with the `resume` command that continues it; `waiting` the others."""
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
                    wake.append({"run": item["run"], "workflow": record["workflow"],
                                 "resume": self.resume_command(record["workflow"], item["run"].split("/", 1)[1])})
            finally:
                git("worktree", "remove", "--force", tree)
        return {"ok": True, "wake": wake, "waiting": waiting}
