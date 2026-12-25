"""The claims, the pool and what a workflow can start: who holds a target, what is eligible, the next workflows."""
import calendar
import json
import os
import time
from pilot_lib import checks as pilot_checks
from .shell import Refused, git, git_out
from .config import now_iso
from . import shell


class ClaimsMixin:
    @staticmethod
    def claim_ref(workflow, target):
        return f"pilot-claim/{workflow}/{target}"

    @staticmethod
    def claims_in_db():
        """The claims of a project with a cockpit are documents of its database (`claims/<workflow>__<target>`, written by the session: created only when absent, so the
        second of two runs is refused); a project without one keeps them as branches."""
        return pilot_checks.claims_in_db(".")

    @staticmethod
    def claim_path(workflow, target):
        return f"claims/{workflow}__{target.replace('/', '__')}"

    def _mirror_save(self, mirror):
        git_dir = git_out("rev-parse", "--git-common-dir")
        if git_dir:
            with open(os.path.join(git_dir, pilot_checks.CLAIM_MIRROR), "w", encoding="utf-8") as handle:
                json.dump(mirror, handle, ensure_ascii=False, sort_keys=True)

    def claims_load(self, path):
        """Replace the mirror by the claims a session read from the database (`db_list` of `claims`, saved to a file, one JSON document a line)."""
        mirror, docs, skipped = {}, 0, 0
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = [line for line in handle if line.strip()]
        for line in lines:
            start = line.find("{")
            try:
                doc = json.loads(line[start:]) if start >= 0 else None
            except ValueError:
                doc = None
            if not isinstance(doc, dict) or "data" not in doc:
                skipped += 1
                continue
            docs += 1
            data = doc.get("data") or {}
            if isinstance(data, dict) and data.get("workflow") and data.get("target"):
                mirror[f"{data['workflow']}/{data['target']}"] = {"run": data.get("run"), "token": data.get("token"), "path": self.claim_path(data["workflow"], data["target"])}
        if skipped and not docs:
            raise Refused({"ok": False, "reason": "unreadable-claims", "file": path, "hint": "the file is `db_list` of `claims` saved with `as_file`: one JSON document a line"})
        held = sorted(mirror)
        mirror["$loaded"] = {"at": now_iso()}
        self._mirror_save(mirror)
        return {"ok": True, "claims": len(held), "held": held, **({"skipped": skipped} if skipped else {})}

    def claims_stale(self):
        """With a cockpit: why the mirror may not say what the database holds (never loaded in this checkout, or loaded more than ten minutes ago), else None."""
        if not self.claims_in_db():
            return None
        loaded = ((pilot_checks.claim_mirror(".") or {}).get("$loaded") or {}).get("at")
        if not loaded:
            return "the claims were never loaded in this checkout: `pilot.py claims load` first"
        try:
            age = time.time() - calendar.timegm(time.strptime(loaded, "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            return "the claims were loaded at an unreadable time: `pilot.py claims load` again"
        return f"the claims were loaded {int(age // 60)} min ago: `pilot.py claims load` again" if age > 600 else None

    def claim_release_stale(self, key):
        """`<workflow>/<target>`: the delete a session writes to free a claim whose run is gone (and the mirror forgets it)."""
        mirror = pilot_checks.claim_mirror(".") or {}
        workflow, _, target = key.partition("/")
        if key not in mirror:
            raise Refused({"ok": False, "reason": "not-claimed", "claim": key, "hint": "`pilot.py claims load` first, from the database"})
        path = self.claim_path(workflow, target)
        mirror.pop(key)
        self._mirror_save(mirror)
        return {"ok": True, "released": path, "claim_release": [{"op": "delete", "path": path, "ifVersion": 1}]}

    def claim_check(self, workflow, targets):
        held = [self.claim_path(workflow, t) for t in targets if f"{workflow}/{t}" in (pilot_checks.claim_mirror(".") or {})]
        if held:
            stale = self.claims_stale()
            raise Refused({"ok": False, "reason": "lost-race", "claim": held, **({"hint": f"{stale}, then try again"} if stale else {})})

    def claim_take(self, run, workflow, targets, who=None, token=None):
        """The `set` ops a session writes first when a run starts (refused, as the target is held: the run ends `lost-race`); the mirror holds them from now."""
        mirror = pilot_checks.claim_mirror(".") or {}
        ops = []
        for target in targets:
            path = self.claim_path(workflow, target)
            mirror[f"{workflow}/{target}"] = {"run": run, "token": token, "path": path}
            ops.append({"op": "set", "path": path, "data": {"workflow": workflow, "target": target, "run": run, "token": token, "at": now_iso(), **({"who": who} if who else {})}})
        self._mirror_save(mirror)
        return ops

    def claims(self, workflow=None):
        """[{workflow, target, branch}] of the claim branches, on origin when there is one (else local); with a cockpit, [{workflow, target, run, claim}] of the mirror."""
        if self.claims_in_db():
            return [{"workflow": k.split("/", 1)[0], "target": k.split("/", 1)[1], "run": v.get("run"), "claim": v.get("path")}
                    for k, v in sorted((pilot_checks.claim_mirror(".") or {}).items()) if "/" in k and (workflow is None or k.split("/", 1)[0] == workflow)]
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
            problems = pilot_checks.change_claim_problems(".", target) + pilot_checks.plan_ready_problems(".", target)
            codes = sorted((p["code"] for p in problems), key=lambda c: c == "depends-on-open")  # a refusal before a wait
            return (False, codes[0]) if codes else (True, "")
        if workflow == "tech":
            if not pilot_checks.CHG_ID.fullmatch(target) or not os.path.isdir(os.path.join("changes", target)):
                return False, "not-found"
            codes = [p["code"] for p in pilot_checks.change_claim_problems(".", target) if p["code"] != "depends-on-open"]
            return (False, codes[0]) if codes else (True, "")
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
            return sorted(r["id"] for r in pilot_checks.open_changes(".") if r["status"] == "approved" and r["has_plan"])
        if workflow == "tech":  # an `approved` change still to design, or whose requirements moved since
            return sorted(r["id"] for r in pilot_checks.open_changes(".") if r["status"] == "approved" and pilot_checks.plan_ready_problems(".", r["id"]))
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

    def build_scope(self, of):
        """The tickets a build of change `of` launches: `launch` (every dependency merged, not claimed), `waiting` ({ticket: open dependencies}: launched when they merge), `running`, `skipped` with the reason
        (done, blocked by a failed dependency, failed), from the plan and git. The build session starts them all."""
        self._cfg("build")
        shell.fetch_coordination_refs()
        plan = self._plan_of(of) if pilot_checks.CHG_ID.fullmatch(of) else None
        if plan is None:
            raise Refused({"ok": False, "reason": "not-found", "target": of})
        tickets = pilot_checks.plan_tickets(plan)
        done, claimed = pilot_checks.git_ticket_states(".", of, tickets)
        sched = pilot_checks.ticket_schedule(tickets, done, (), claimed)
        skipped = [{"target": f"{of}/{t}", "reason": "done"} for t in sched["done"]] + [{"target": f"{of}/{t}", "reason": "dep-failed"} for t in sorted(sched["blocked"])]
        return {"phase": "build", "of": of,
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
                return {"action": "resume-orphaned", **base} if record else {"action": "stop", "reason": "claim-without-run", **base,
                                                                                **({"hint": f"if the run is gone: `pilot.py claims release {workflow}/{target}`, then write its `claim_release`"} if self.claims_in_db() else {})}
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

    def release(self, record, run=None):
        """Delete the claim branches of a run (local and origin); with a cockpit, forget its claims in the mirror and keep in `release_ops` the deletes the session writes
        (none for a run that lost the race: the claim in the database is the winner's)."""
        released, self.release_failed, self.release_ops, self.release_unchecked = [], [], [], []
        if self.claims_in_db():
            mirror = pilot_checks.claim_mirror(".") or {}
            token = record.get("claim_token")
            for target in record.get("target") or []:
                key, path = f"{record['workflow']}/{target}", self.claim_path(record["workflow"], target)
                entry = mirror.get(key) or {}
                if record.get("result") == "lost-race":  # the claim is the winner's: never deleted from here
                    if token and entry.get("token") == token:
                        mirror[key] = {"run": "?", "path": path}  # unknown until the next `load`; no run's end deletes it
                    released.append(path)
                elif not token or entry.get("token") != token:  # not in the mirror, or another run holds it now: a delete could free that one's claim
                    self.release_unchecked.append(path)
                else:
                    mirror.pop(key, None)
                    self.release_ops.append({"op": "delete", "path": path, "ifVersion": 1})
                    released.append(path)
            self._mirror_save(mirror)
            return released
        for target in record.get("target") or []:
            ref = self.claim_ref(record["workflow"], target)
            git("branch", "-D", ref)
            if git("remote", "get-url", "origin").returncode == 0 and git("push", "origin", "--delete", ref).returncode and git_out("ls-remote", "--heads", "origin", ref):
                self.release_failed.append(ref)  # still on origin: `prune` lists it with the command that removes it
            released.append(ref)
        return released

    def _next(self, workflow):
        """What a finished `workflow` run makes startable, from the files: `[{workflow, target, command, waits_on?}]`, free targets only (need: the approved
        changes to design; tech: those to build; build: the capabilities to accept)."""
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

    NEXT = {"need": ("tech",), "tech": ("build",), "build": ("accept",)}  # workflow -> the workflows its products feed
