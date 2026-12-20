"""The claims, the pool and what a workflow can start: who holds a target, what is eligible, the next workflows."""
import os
from pilot_lib import checks as pilot_checks
from .shell import Refused, git, git_out
from .config import read_state
from . import shell


class ClaimsMixin:
    @staticmethod
    def claim_ref(workflow, target):
        return f"pilot-claim/{workflow}/{target}"

    def claims(self, workflow=None):
        """[{workflow, target, branch}] of the claim branches, on origin when there is one (else local)."""
        refs = set()
        remote = git("ls-remote", "--heads", "origin", "pilot-claim/*") if git("remote", "get-url", "origin").returncode == 0 else None
        if remote is not None and remote.returncode == 0:
            refs |= {line.split("\t")[1][len("refs/heads/"):] for line in remote.stdout.splitlines() if "\t" in line}
        refs |= set(git_out("for-each-ref", "--format=%(refname:short)", "refs/heads/pilot-claim/").split())
        out = []
        for ref in sorted(refs):
            parts = ref.split("/", 2)
            if len(parts) == 3 and (workflow is None or parts[1] == workflow):
                out.append({"workflow": parts[1], "target": parts[2], "branch": ref})
        return out

    def _plan_of(self, cid):
        """The parsed plan of a change (working tree), or None."""
        path = os.path.join("changes", cid, "plan.md")
        return pilot_checks.read_spec(path) if os.path.isfile(path) else None

    def _eligible(self, workflow, target):
        """(ok, reason): whether `target` may be worked by `workflow` now, from the files. A claim is not looked at here."""
        if workflow == "build":
            if not pilot_checks.CHG_ID.fullmatch(target) or not os.path.isdir(os.path.join("changes", target)):
                return False, "not-found"
            problems = [p["code"] for p in pilot_checks.change_claim_problems(".", target)]
            return (False, problems[0]) if problems else (True, "")
        if workflow == "ticket":
            cid, _, tid = target.partition("/")
            plan = self._plan_of(cid) if pilot_checks.CHG_ID.fullmatch(cid) else None
            ticket = next((t for t in pilot_checks.plan_tickets(plan) if t["id"] == tid), None) if plan else None
            if ticket is None:
                return False, "not-found"
            tickets = pilot_checks.plan_tickets(plan)
            done, _claimed = pilot_checks.git_ticket_states(".", cid, tickets)
            if ticket["done"] == "legacy" or tid in done:
                return False, "done"
            open_deps = [d for d in ticket["depends_on"] if d not in done and not next((t for t in tickets if t["id"] == d and t["done"] == "legacy"), None)]
            return (False, "depends-on-open") if open_deps else (True, "")
        if workflow == "accept":
            cap, _, rid = target.partition("#")
            path = os.path.join("wiki", cap + ".md")
            if not os.path.isfile(path):
                return False, "not-found"
            reqs = pilot_checks.wiki_requirements(pilot_checks.read_spec(path))
            if rid and rid not in reqs:
                return False, "not-found"
            if not pilot_checks.unverified_requirements(".", cap) or (rid and f"{cap}#{rid}" not in pilot_checks.unverified_requirements(".", cap)):
                return False, "already-verified"
            return True, ""
        return False, "unknown-workflow"

    def _candidates(self, workflow):
        if workflow == "build":  # an `approved` change (change.md) on main
            return sorted(r["id"] for r in pilot_checks.open_changes(".") if r["status"] == "approved")
        if workflow == "accept":
            return sorted(c for c in pilot_checks.wiki_specs(".") if pilot_checks.unverified_requirements(".", c))
        return []

    def pool(self, workflow, limit):
        """The targets `workflow` may take, in id order (the oldest first): not claimed, eligible from the files."""
        self._cfg(workflow)
        held = {c["target"] for c in self.claims(workflow)}
        candidates, excluded = [], []
        for target in self._candidates(workflow):
            ok, reason = (False, "claimed") if target in held else self._eligible(workflow, target)
            (candidates if ok else excluded).append({"target": target} if ok else {"target": target, "reason": reason})
        return {"pick": candidates[0] if candidates else None, "candidates": candidates[:limit], "candidate_count": len(candidates), "excluded": excluded}

    def build_scope(self, of, gate=None):
        """The tickets a build of change `of` launches: `launch` (every dependency merged, not claimed), `waiting` ({ticket: open dependencies}: launched when they merge), `running`, `skipped` with the reason
        (done, blocked by a failed dependency, failed), from the plan and git. `spawn` says whether the caller asks before opening the sessions (`pilot_lib.checks.spawn_decision`: `gate` is the
        run's mode, else the project's; `smart` asks only when a ticket to launch is sensitive)."""
        self._cfg("build")
        shell.fetch_coordination_refs()
        plan = self._plan_of(of) if pilot_checks.CHG_ID.fullmatch(of) else None
        if plan is None:
            raise Refused({"ok": False, "reason": "not-found", "target": of})
        tickets = pilot_checks.plan_tickets(plan)
        done, claimed = pilot_checks.git_ticket_states(".", of, tickets)
        sched = pilot_checks.ticket_schedule(tickets, done, (), claimed)
        skipped = [{"target": f"{of}/{t}", "reason": "done"} for t in sched["done"]] + [{"target": f"{of}/{t}", "reason": "dep-failed"} for t in sorted(sched["blocked"])]
        state = read_state()
        sensitive = bool(pilot_checks.critical_tickets([t for t in tickets if t["id"] in sched["launch"]], pilot_checks.critical_paths_of(state))) or any(t["gate"] == "human" for t in tickets if t["id"] in sched["launch"])
        return {"phase": "build", "of": of, "spawn": pilot_checks.spawn_decision(gate if gate in pilot_checks.GATE_MODES else pilot_checks.gate_mode(state), sensitive),
                "launch": [{"target": f"{of}/{t}", "waits_on": []} for t in sched["launch"]],
                "waiting": {f"{of}/{t}": deps for t, deps in sched["waiting"].items()}, "running": [f"{of}/{t}" for t in sched["running"]], "skipped": skipped, "complete": sched["complete"]}

    def resolve(self, workflow, target, resume=False):
        """What to do with a target: `start` (free and eligible), `ask-resume` (claimed: possibly still running), `resume-orphaned` (`--resume` of a claimed one), or `stop` and why."""
        self._cfg(workflow)
        run = f"{workflow}/{target}"
        base = {"target": target, "run": run}
        if any(c["target"] == target for c in self.claims(workflow)):
            record = self._load(run, quiet=True)
            if resume:
                return {"action": "resume-orphaned", **base} if record else {"action": "stop", "reason": "claim-without-run", **base}
            return {"action": "ask-resume", "who": ((record or {}).get("session") or {}).get("who"), **base}
        if resume:
            return {"action": "stop", "reason": "resume-mismatch", **base}
        ok, reason = self._eligible(workflow, target)
        if reason == "depends-on-open":  # a transient block: the run starts and waits (the `wait-deps` step), it is not refused
            if workflow == "ticket":
                cid, _, tid = target.partition("/")
                plan = self._plan_of(cid)
                tickets = pilot_checks.plan_tickets(plan)
                done, _c = pilot_checks.git_ticket_states(".", cid, tickets)
                waits = [d for d in next(t for t in tickets if t["id"] == tid)["depends_on"] if d not in done]
            else:
                waits = [(pilot_checks.change_summary(".", target).get("depends_on") or "")]
            return {"action": "start", "waits_on": waits, **base}
        return {"action": "start", **base} if ok else {"action": "stop", "reason": reason, **base}

    def release(self, record):
        """Delete the claim branches of a run (local and origin)."""
        released, self.release_failed = [], []
        for target in record.get("target") or []:
            ref = self.claim_ref(record["workflow"], target)
            git("branch", "-D", ref)
            if git("remote", "get-url", "origin").returncode == 0 and git("push", "origin", "--delete", ref).returncode and git_out("ls-remote", "--heads", "origin", ref):
                self.release_failed.append(ref)  # still on origin: `prune` lists it with the command that removes it
            released.append(ref)
        return released

    def _next(self, workflow):
        """What a finished `workflow` run makes startable, from the files: `[{workflow, target, command, waits_on?}]`, free targets only (need: the approved
        changes to build; build: the capabilities to accept)."""
        out = []
        for nxt in self.NEXT.get(workflow, ()):
            held = {c["target"] for c in self.claims(nxt)}
            for target in self._candidates(nxt):
                if target in held:
                    continue
                step = self.resolve(nxt, target)
                if step["action"] == "start":
                    out.append({"workflow": nxt, "target": target, "command": f"/pilot-{nxt} {target}", **({"waits_on": step["waits_on"]} if step.get("waits_on") else {})})
        return out

    NEXT = {"need": ("build",), "build": ("accept",)}  # workflow -> the workflows its products feed
