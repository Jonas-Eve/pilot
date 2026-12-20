"""The run machine: claims, runs, gates, resume, pool."""
import fnmatch
import glob
import json
import os
import re
import secrets
import sys
import tempfile
from pilot_lib import checks as pilot_checks
from .constants import CARD_DOCS, CARD_DOC_MAX, CARD_FILES, CARD_ITEMS, CARD_ITEM_MAX, MODULES, PROTO_FORBIDDEN, PROTO_MAX_BYTES, PROTO_PART_BYTES, RUN_TEXT_MAX, STATE_PATH, WIKI_DIR, split_csv
from .shell import Refused, fetch_coordination_refs, git, git_identity, git_out, step_following, trim_problems
from .workflows import load_workflows, wf_cfg, workflow_patterns, workflow_steps
from .gh import GhError
from .config import CONFIG_KEYS, HUMAN_WAITS, STATE_KEYS, now_iso, read_language, read_modules, read_state, state_modules
from .adapter import session_info
from .snapshot import SNAPSHOT_MAX_BYTES


class Machine:
    def __init__(self, gh=None, workflows=None, state_path=STATE_PATH, environ=None):
        self.gh = gh  # the GitHub client, only for pull requests and the account: None where no remote is needed
        self.state_path = state_path
        self.environ = environ  # None: the process environment (`session_info`)
        self.wfs = workflows if workflows is not None else load_workflows()
        self._race = False

    # ---- identity, claims, pool, resolve -------------------------------------------------------------------
    def _me(self):
        """Who acts: the GitHub login when a client is there, else git's user name; never fails."""
        try:
            if self.gh:
                return self.gh.me()
        except (GhError, ValueError, OSError):
            pass
        return git_out("config", "user.name") or None

    def _cfg(self, workflow):
        cfg = wf_cfg(self.wfs, workflow)
        if not cfg["consumes"]:
            raise Refused({"ok": False, "reason": "workflow-works-no-target", "workflow": workflow})
        return cfg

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
        fetch_coordination_refs()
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

    # ---- the run record: one file, saved on the run's branch ------------------------------------------------
    RUN_DIR = os.path.join(".pilot", "runs")

    @classmethod
    def record_path(cls, run):
        return os.path.join(cls.RUN_DIR, run.replace("/", "__") + ".json")

    @staticmethod
    def run_branch(run):
        return f"pilot-run/{run}"

    def _load(self, run, fresh=False, quiet=False):
        """The run's record: the file of the working tree, or (`fresh`, or no such file) the tip of its branch, fetched from origin first."""
        path = self.record_path(run)
        if not fresh and os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        branch = self.run_branch(run)
        if git("remote", "get-url", "origin").returncode == 0:
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            shown = git("show", f"{ref}:{path.replace(os.sep, '/')}")
            if shown.returncode == 0:
                return json.loads(shown.stdout)
        if not fresh and os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        if quiet:
            return None
        raise Refused({"ok": False, "reason": "no-run", "run": run})

    def list_runs(self):
        """[{run, record}] of every run branch (local and origin)."""
        refs = set(git_out("for-each-ref", "--format=%(refname:short)", "refs/heads/pilot-run/").split())
        if git("remote", "get-url", "origin").returncode == 0:
            remote = git("ls-remote", "--heads", "origin", "pilot-run/*")
            if remote.returncode == 0:
                refs |= {line.split("\t")[1][len("refs/heads/"):] for line in remote.stdout.splitlines() if "\t" in line}
        found = []
        for ref in sorted(refs):
            run = ref[len("pilot-run/"):]
            try:
                record = self._load(run, quiet=True)
            except (ValueError, OSError):
                record = None
            if record:
                found.append({"run": run, "record": record})
        return found

    def _run_comment(self, run, fresh=False):
        """(None, record) of a run: the name is kept from the days the record was an issue comment."""
        return None, self._load(run, fresh=fresh)

    def _write_file(self, run, record):
        path = self.record_path(run)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=1)
            handle.write("\n")

    def _run_write(self, run, cid, record, step=None, claim=()):
        """Save the record and the working tree after a change: the file, then one commit on `pilot-run/<run>` (pushed), the file again with where it went.
        Never fails the call, except a claim lost to another run or a push another session won (`session-race`). Returns what `checkpoint` of a step answered."""
        self._race = False
        self._write_file(run, record)
        try:
            saved = self._save_work(run, record, step or record["step"], always_push=True, claim=claim)
        except Refused as err:
            if err.payload.get("reason") in ("lost-race",):
                raise
            saved = None if err.payload.get("reason") == "not-a-git-repo" else {"error": err.payload.get("reason"), "pushed": False, "commit": None}
        except Exception as err:  # saving never fails the step that asked for it
            saved = {"error": f"error: {err}"[:200], "pushed": False, "commit": None}
        self._write_file(run, record)
        if saved is None:
            return "nothing-to-park"
        self._race = bool(saved.get("error") and re.search(r"rejected|non-fast-forward|fetch first", str(saved["error"])))
        return {"ok": not saved.get("error") or saved.get("pushed", False), "pushed": saved.get("pushed", False), "commit": saved.get("commit"),
                **({"push_error": saved["error"]} if saved.get("error") else {})}

    def _verify_session(self, run, mine):
        """After a take-over's write: refused (`session-race`) when the push lost to another session's."""
        if getattr(self, "_race", False):
            raise Refused({"ok": False, "reason": "session-race", "run": run,
                           "hint": "another session wrote the run's branch first: leave the run to it, or `run resume` again after it stops"})

    def run_list(self):
        """The runs in progress: {run, workflow, state, step, awaiting, who}."""
        rows = []
        for item in self.list_runs():
            row = self._run_row(item["run"], item["record"], (self.wfs.get(item["record"].get("workflow")) or {}).get("steps"))
            if row:
                rows.append(row)
        return {"ok": True, "runs": rows}

    def spawn_command(self, number, waits_on):
        """The command that launches the child a parked run waits for."""
        intent = (waits_on.get("intent") or "").replace('"', "'")
        return f'/pilot-{waits_on["workflow"]} "{intent}" --parent {number}'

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
        fetch_coordination_refs()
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

    PRUNE_PATTERNS = ("change/{c}", "ticket/{c}/*", "pilot-claim/build/{c}", "pilot-claim/ticket/{c}/*", "pilot-run/build/{c}", "pilot-run/ticket/{c}/*")

    def prune(self, apply=False, only=None, spare=None):
        """The branches a merged change left on origin: `change/<ID>`, its `ticket/<ID>/*`, and the claim and run branches of its build and tickets, for every change
        whose `changes/<ID>/` is no longer on origin/main (`only`: that one; `spare`: a run still open, whose own branch and claim stay). Lists them; `apply` deletes them. What origin refuses to delete is `failed`,
        with the command a person with the right can run."""
        if git("remote", "get-url", "origin").returncode:
            return {"ok": True, "changes": [], "branches": [], "deleted": [], "failed": []}
        if git("fetch", "-q", "origin", "main").returncode or not git_out("rev-parse", "--verify", "-q", "refs/remotes/origin/main"):
            return {"ok": False, "reason": "no-origin-main", "hint": "without origin/main no change can be told merged: nothing is listed or deleted"}
        heads = [line.split("\t")[1][len("refs/heads/"):] for line in git_out("ls-remote", "--heads", "origin").splitlines() if "\t" in line]
        ids = sorted({m.group(1) for h in heads for m in [re.match(r"(?:change|ticket|pilot-claim/build|pilot-claim/ticket|pilot-run/build|pilot-run/ticket)/(CHG-\d+)", h)] if m})
        ids = [c for c in ids if (not only or c == only) and git("rev-parse", "--verify", "-q", f"origin/main:changes/{c}").returncode]
        keep = {f"pilot-run/{spare}", f"pilot-claim/{spare}"} if spare else set()
        branches = sorted(h for c in ids for h in heads if h not in keep and any(fnmatch.fnmatchcase(h, pat.format(c=c)) for pat in self.PRUNE_PATTERNS))
        out = {"ok": True, "changes": ids, "branches": branches, "deleted": [], "failed": []}
        if apply:
            for ref in branches:
                done = git("push", "origin", "--delete", ref)
                (out["deleted"] if done.returncode == 0 else out["failed"]).append(ref)
                if done.returncode == 0:
                    git("branch", "-D", ref)
        if out["failed"] or (branches and not apply):
            out["command"] = "git push origin --delete " + " ".join(out["failed"] or branches)
        return out

    def doctor(self, wiki_dir=WIKI_DIR, modules=None):
        """Cheap checks that the other commands can work here; changes nothing."""
        checks = []

        def check(name, ok, detail=""):
            checks.append({"name": name, "ok": bool(ok), "detail": detail})
            return bool(ok)

        check("python>=3.8", sys.version_info >= (3, 8), sys.version.split()[0])
        check("git-repository", git("rev-parse", "--is-inside-work-tree").returncode == 0, "the runs and the claims are git branches")
        remote = git("remote", "get-url", "origin").returncode == 0
        check("git-remote", remote, "origin" if remote else "no `origin`: claims and runs stay local (does not fail)")
        checks[-1]["ok"] = True
        login = None
        if self.gh:
            try:
                login = self.gh.me()
                check("github-api", True, f"authenticated as {login}")
                info = self.gh.repo_info()
                perms = info.get("permissions") or {}
                check("repo-write-permission", perms.get("push") or perms.get("admin"),
                      "the account can push" if perms.get("push") or perms.get("admin") else "read-only access: a run could not push its branches")
            except (GhError, ValueError, FileNotFoundError, KeyError) as err:
                check("github-api", False, str(err) or "gh CLI not found, or `gh api user` fails")
        if modules is None:
            modules = read_modules()
        for name, meta in MODULES.items():
            folder = wiki_dir if name == "wiki" else meta.get("dir")
            if modules.get(name) and folder:
                check(name, os.path.isdir(folder), f"{folder}/ found" if os.path.isdir(folder) else f"the {name} module is enabled but {folder}/ is missing: run {meta['use']}")
        try:
            with open(STATE_PATH, encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            state = {}
        ignored = git("check-ignore", "-q", self.RUN_DIR + "/x.json").returncode == 0
        check("runs-ignored", ignored or not os.path.isdir(".git"), "`.pilot/runs/` is ignored" if ignored else
              "`.pilot/runs/` is not in .gitignore (does not fail): a run's record would be committed with the work; add it")
        checks[-1]["ok"] = True
        old = sorted(p for pattern in ("wiki/feat/*.md", "wiki/uf/*.md", "wiki/persona/*.md", "architecture/adr/*.md", "architecture/rfc/*.md", "architecture/tickets/*.md", "architecture/runbooks/*.md")
                     for p in glob.glob(pattern))
        if old:
            check("v13-layout", True, f"{len(old)} files in the layout of version 13 (does not fail): `python3 .pilot/pilot.py bootstrap` migrates them")
            checks[-1]["paths"] = old[:10]
        unknown = sorted(k for k in state if k not in STATE_KEYS and k not in CONFIG_KEYS) if isinstance(state, dict) else []
        check("state-keys", not unknown, "all known" if not unknown else "obsolete keys of .pilot/state.json, remove them: " + ", ".join(unknown))
        if not pilot_checks.has_command(".", "test"):
            check("test-command", True, "`commands.test` is not configured (does not fail): the build then trusts the agent's `tests_ok` instead of running the tests; "
                  'set it: `python3 .pilot/pilot.py config set commands.test "<command>"`')
        undeclared = pilot_checks.undeclared_apps(".")
        if undeclared:
            check("apps-undeclared", True, f"{len(undeclared)} folders look like apps but the overview does not list them (does not fail): `/pilot-technical-frame` writes its `Apps` "
                  "(path included); with it, the guidelines get a folder per app and `appCommands.<app>.<key>` applies")
            checks[-1]["paths"] = sorted(undeclared)[:10]
        untold = [i["run"] for i in self.list_runs() if i["record"].get("parent_told") is False]
        if untold:
            check("parent-not-told", True, f"{len(untold)} ended runs never reported to their parent's session (does not fail): the parent waits; send each `tell_parent` message of "
                  "`run end`, then `run told <run>`: " + ", ".join(untold[:10]))
        failed = [c for c in checks if not c["ok"]]
        notes = [{"name": c["name"], "detail": c["detail"]} for c in checks if c["ok"] and "(does not fail" in c["detail"]]
        return {"ok": not failed, "login": login, "failed": failed, "notes": notes, "checks": checks}

    def snapshot(self):
        """The cockpit's document: the open changes (each with its tickets and their git state), the runs in progress, the claims, and what the project runs."""
        changes = []
        for row in pilot_checks.open_changes("."):
            plan_path = os.path.join("changes", row["id"], "plan.md")
            tickets = pilot_checks.plan_tickets(pilot_checks.read_spec(plan_path)) if row["has_plan"] else []
            done, claimed = pilot_checks.git_ticket_states(".", row["id"], tickets)
            row["tickets"] = [{"id": t["id"], "t": t["title"], "kind": t["kind"], "depends_on": t["depends_on"], "state": "merged" if t["id"] in done else "claimed" if t["id"] in claimed else "open"} for t in tickets]
            changes.append(row)
        runs = self.run_list()["runs"]
        state = read_state()
        doc = {"repo": getattr(self.gh, "repo", None), "at": now_iso(), "source": "pilot.py", "total": len(changes), "truncated": False,
               "changes": changes, "runs": runs, "claims": self.claims()}
        modules = state_modules()
        if modules is not None:
            doc["modules"] = modules
        doc["language"] = read_language()
        doc["gate"] = {"mode": pilot_checks.gate_mode(state), "critical_paths": pilot_checks.critical_paths_of(state)}
        doc["workflows"] = sorted(self.wfs)
        doc["workflowSteps"] = workflow_steps(self.wfs)
        doc["workflowPatterns"] = workflow_patterns(self.wfs)
        while len(json.dumps(doc, ensure_ascii=False).encode()) > SNAPSHOT_MAX_BYTES and (changes or runs):
            del changes[len(changes) * 9 // 10:]
            del runs[len(runs) * 9 // 10:]
            doc["truncated"] = True
        doc["total"] = len(changes)
        return doc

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
        self._fresh = self._leave_old_run_branch(run) if targets else None
        try:
            self._run_write(run, None, record, wf["steps"][0]["id"], claim=targets)
        finally:
            self._fresh = None
        return {"ok": True, "run": run, "claimed": [self.claim_ref(workflow, t) for t in targets], "step": self.step_view(wf["steps"][0]),
                **({"waiting": {"kind": waiting, "step": wf["steps"][0]["id"]}} if waiting else {}), "event": self._run_event(run, record, "start")}

    def _leave_old_run_branch(self, run):
        """A run that starts and wins its claim begins on the current tree: the `pilot-run/<run>` an earlier, ended or abandoned run left (here or on origin) is
        not its base. Drops the local branch and returns {"lease": sha or ""} of origin's, which the first save overwrites (`--force-with-lease` on that sha)."""
        branch = self.run_branch(run)
        if git_out("symbolic-ref", "-q", "--short", "HEAD") != branch:
            git("branch", "-D", branch)
        if git("remote", "get-url", "origin").returncode:
            return {"lease": ""}
        git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        return {"lease": git_out("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}")}

    def _save_work(self, run, record, step, always_push=True, claim=()):
        """Save the working tree of a run: one commit on `pilot-run/<run>` (built from the whole working tree and the run's record, without touching the
        current branch or index), pushed when a remote exists with the claim branches of `claim` (atomically: one that exists makes the push fail, `lost-race`),
        and noted in `record` (the caller writes it). None when there is nothing to save. Raises Refused where git cannot."""
        branch = self.run_branch(run)
        if git("rev-parse", "--is-inside-work-tree").returncode:
            raise Refused({"ok": False, "reason": "not-a-git-repo"})
        head = git_out("rev-parse", "--verify", "-q", "HEAD")
        if not head:
            raise Refused({"ok": False, "reason": "no-commit", "hint": "the repository has no commit to park the work on"})
        tip = git_out("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        remote_url = git("remote", "get-url", "origin").returncode == 0
        refs = [self.claim_ref(record["workflow"], t) for t in claim]
        for ref in refs:  # a claim held in this clone
            if git_out("rev-parse", "--verify", "-q", f"refs/heads/{ref}"):
                raise Refused({"ok": False, "reason": "lost-race", "claim": ref})
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            git("read-tree", "HEAD", env=env, check=True)
            git("add", "-A", env=env, check=True)
            git("add", "-f", "--", self.record_path(run), env=env, check=True)
            tree = git_out("write-tree", env=env)
        fresh = getattr(self, "_fresh", None)
        if not tip and remote_url and not fresh:  # a new container: the earlier save is on the remote only
            remote = f"refs/remotes/origin/{branch}"
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:{remote}")
            saved = git_out("rev-parse", "--verify", "-q", remote)
            if saved and git("merge-base", "--is-ancestor", saved, head).returncode and tree not in (
                    git_out("rev-parse", f"{head}^{{tree}}"), git_out("rev-parse", f"{saved}^{{tree}}")):
                raise Refused({"ok": False, "reason": "restore-first", "branch": branch,
                               "hint": "this tree never restored the saved work: saving it would replace that work; `pilot.py run restore` first"})
        base = tip or head
        committed = False
        if tree != git_out("rev-parse", f"{base}^{{tree}}"):
            parents = ["-p", base]
            if tip and head != tip and git("merge-base", "--is-ancestor", head, tip).returncode:  # the tree moved onto a newer base (the rebased change): the branch joins it, so its PR merges against that base
                parents += ["-p", head]
            commit = git_out("commit-tree", tree, *parents, "-m", f"wip(run {run}): {record['workflow']} {step}", env=git_identity(), check=True)
            git("update-ref", f"refs/heads/{branch}", commit, check=True)
            tip, committed = commit, True
        if not tip:
            return None
        pushed, error = False, None
        if not remote_url:
            error = "no-remote"
            for ref in refs:
                git("update-ref", f"refs/heads/{ref}", tip, check=True)
        elif not always_push and not committed and (record.get("parked") or {}).get("pushed") and record.get("commit") == tip:
            pushed = True
        else:
            specs = [f"{tip}:refs/heads/{branch}"] + [f"{tip}:refs/heads/{ref}" for ref in refs]
            lease = [f"--force-with-lease=refs/heads/{ref}:" for ref in refs]
            if fresh and refs:  # the first save of a run that won its claim replaces what an earlier run left on its branch
                lease.append(f"--force-with-lease=refs/heads/{branch}:{fresh['lease']}")
            done = git("push", "--atomic", *lease, "-u", "origin", *specs) if refs else git("push", "-u", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
            pushed, error = done.returncode == 0, (done.stderr.strip()[-300:] if done.returncode else None)
            if refs and not pushed:
                raise Refused({"ok": False, "reason": "lost-race", "claim": refs, "detail": error})
            if refs:
                for ref in refs:
                    git("update-ref", f"refs/heads/{ref}", tip)
        record.update({"branch": branch, "commit": tip, "parked": {"at": now_iso(), "step": record["step"], "pushed": pushed}})
        return {"branch": branch, "commit": tip, "committed": committed, "pushed": pushed, "error": error}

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
        record.update({"state": "done", "ended": now_iso(), "result": result, "step": record["step"]})
        record.pop("wait", None)
        self._touch(record)
        if data:
            record["record"] = data
        notice = self._parent_notice(number, record)
        if notice:
            record["parent_told"] = False  # until `run told`: `doctor` lists a child that ended and never reported
        released = self.release(record)
        record["claims_released"] = released
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "result": result, "released": released,
                **({"release_failed": self.release_failed, "hint": "origin refused the deletion: `pilot.py run prune --apply`, or the command it prints"} if self.release_failed else {}), "next": self._next(record["workflow"]) if result in (None, "ok") else [],
                **({"tell_parent": notice} if notice else {}), "event": self._run_event(number, record, "end")}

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

    NEXT = {"need": ("build",), "build": ("accept",)}  # workflow -> the workflows its products feed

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

    def pr_merge(self, number, method="squash", run=None):
        """Merge a PR whose CI is green (the only way a PR is merged: the workflow's, after its final gate when there is one). A build run's PR is refused
        (`outside-allowed-files`) when it changes a file outside the `allowed_paths` of its plan's tickets (and the change's own files, and test files)."""
        pull = self.gh.get_pull(number)
        if pull.get("merged"):  # merged by hand meanwhile: nothing to merge, the run goes on
            return {"ok": True, "pr": number, "merged": True, "already": True, "sha": pull.get("merge_commit_sha") or ""}
        verdict, waited = self.pr_ci(number), 0
        while verdict.get("ci_reason") and waited < pilot_checks.CI_WAIT:  # no check registered yet (a young PR): wait for the grace period, bounded
            pilot_checks._sleep(pilot_checks.CI_POLL)
            waited += pilot_checks.CI_POLL
            verdict = self.pr_ci(number)
        if verdict["ci"] != "green":
            raise Refused({"ok": False, "reason": "ci-not-green", **verdict})
        if run and run.startswith("build/"):
            problems = pilot_checks.merge_scope_problems(".", run.split("/", 1)[1], self.gh.pull_files(number))
            if problems:
                raise Refused({"ok": False, "reason": "outside-allowed-files", "pr": number, "problems": problems})
        done = self.gh.merge_pull(number, method)
        out = {"ok": True, "pr": number, "merged": bool(done.get("merged")), "sha": done.get("sha", "")}
        if out["merged"]:
            head = (pull.get("head") or {}).get("ref")
            if head and head != (pull.get("base") or {}).get("ref") and ((pull.get("head") or {}).get("repo") or {}).get("full_name") == self.gh.repo:
                try:  # the PR's branch is spent (best effort)
                    self.gh.delete_branch(head)
                    out["deleted"] = head
                except Exception:
                    pass
        if out["merged"]:  # the merged change's branches are spent: the build run's change, or the changes whose folder this PR removed (best effort)
            try:
                ids = {run.split("/", 1)[1]} if run and run.startswith("build/") else {m.group(1) for f in self.gh.pull_files(number) for m in [re.match(r"changes/(CHG-\d+)/", f)] if m}
                pruned = [self.prune(apply=True, only=c, spare=run) for c in sorted(ids)]  # the build run is still open: its `run end` saves its branch again
                if any(p["branches"] for p in pruned):
                    out["pruned"] = [b for p in pruned for b in p["deleted"]]
                    if any(p["failed"] for p in pruned):
                        out["prune_failed"] = [b for p in pruned for b in p["failed"]]
            except Exception:
                pass
        if out["merged"]:  # what this merge unblocks: the parked runs to wake (best effort, the merge stands)
            try:
                out["wake"] = self.run_wake()["wake"]
            except Exception as err:  # the merge stands; the merging session tells the human to resume the parked runs
                out["wake"], out["wake_error"] = [], (err.payload.get("reason") if isinstance(err, Refused) else str(err)[:200])
        return out

    # ---- the run: state, steps, the session on it -------------------------------------------------------------
    def _wf(self, workflow):
        if workflow not in self.wfs:
            raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(self.wfs)})
        return self.wfs[workflow]

    def _run_event(self, number, record, action):
        event = {"kind": "run", "run": number, "workflow": record["workflow"], "step": record["step"], "state": record["state"],
                 "loops": record["loops"], "action": action, "by": self._me(), "at": now_iso()}
        if record.get("target"):
            event["target"] = record["target"]
        if record.get("question"):
            event["question"] = record["question"]["text"]  # the open question the run waits on, shown by the dashboard
            if record["question"].get("card"):
                event["card"] = record["question"]["card"]
        gate = Machine.gate_card(record, (self.wfs.get(record["workflow"]) or {}).get("steps"))  # a run on a workflow no longer shipped still ends and parks
        if gate:
            event["card"] = gate
        if record.get("branch"):
            event["branch"] = record["branch"]  # where the run's work in progress is parked
        if (record.get("data") or {}).get("escalated"):
            event["escalated"] = record["data"]["escalated"]  # a check, judge or validator out of loops: the run waits for a human
        if record.get("result"):
            event["result"] = record["result"]  # a finished run's outcome (a prototype's accepted or rejected), shown by the dashboard
        if record.get("wait"):
            event["reason"] = record["wait"]["reason"]  # a coded wait condition not met yet
        if record["state"] == "waiting-human":
            event["wait_id"] = self.wait_id(record)  # which wait it is: `run reply` refuses a reply written for another
        if record.get("awaiting"):
            event["awaiting"] = record["awaiting"]  # what the human is asked at a human step: {kind: gate|input|discussion|question, step}
        session = record.get("session")
        if session:  # who is on the run, for the cockpit: never more than these fields
            event["session"] = {k: session.get(k) for k in ("kind", "who", "url", "started")}
            if session.get("answered_by"):
                event["session"]["answered_by"] = session["answered_by"].get("who")
        return event

    # ---- the session on a run, and the work saved after each step ------------------------------------------------
    def _enter(self, record, step):
        """A run that lands on a human step waits for the human there: `waiting-human` and what it awaits (gate, input, discussion).
        A step a `blocked` result opens is the question's wait, set by the caller."""
        kind = HUMAN_WAITS.get(step["kind"])
        if kind and record["state"] == "running":
            record["state"], record["awaiting"] = "waiting-human", {"kind": kind, "step": step["id"]}
        return kind

    @staticmethod
    def awaiting(record):
        """What a `waiting-human` run waits for: {kind: question|gate|input|discussion|escalation, step}; None when it does not."""
        if record["state"] != "waiting-human":
            return None
        if record.get("question"):
            return {"kind": "question", "step": record["step"]}
        if record.get("awaiting"):
            return dict(record["awaiting"])
        return {"kind": "escalation", "step": record["step"]}

    @staticmethod
    def wait_id(record):
        """Changes at every advance, answer or end of a step: a reply written for one wait cannot be applied to a later wait at the same step."""
        return str(len(record.get("history") or []))

    def _new_session(self, session_id=None, session_url=None, who=None):
        """`who`, the login the human typed in the cockpit (it launched the session), wins over what the environment or the token says."""
        info = session_info(self.environ, session_id, session_url)
        who = (who or "").strip().lstrip("@")
        if who and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", who):
            raise Refused({"ok": False, "reason": "bad-who", "hint": f"--who {who!r} is not a GitHub login"})
        now = now_iso()
        return {**info, "who": who or info["who"] or self._me(),
                "started": now, "token": secrets.token_hex(8)}

    def _touch(self, record, fresh=None):
        """`fresh` replaces the session block (a run start or resume); a run recorded before sessions existed adopts the caller's."""
        if fresh is not None or not record.get("session"):
            record["session"] = fresh or self._new_session()

    def _condition_problems(self, condition, number, record):
        """The problems of a coded condition (none: it holds, or the id is unknown). It reads the working tree, the project's config and
        the ticket of run `number`."""
        return [p for p in self._condition_raw(condition, record)[0] if not p.get("info")]

    def _condition_raw(self, condition, record):
        """(what a coded condition returns, the Ctx it ran in): a gate that opens leaves `ctx.gate_opened` (why)."""
        fn = pilot_checks.CONDITIONS.get(condition)
        target = (record.get("target") or [""])[0]
        ctx = pilot_checks.Ctx({"ticket": target, "change": target.split("/")[0]}, ".", record.get("data"), self, record)
        return (list(fn(ctx)) if fn else []), ctx

    def _wait_condition(self, step, number, record):
        """The problems of a wait step's coded condition (none: met, or the step has no condition). Origin is fetched first: a condition reads `refs/remotes/origin`,
        and a session's clone may predate the merge it waits for."""
        fetch_coordination_refs()
        return self._condition_problems(step.get("condition"), number, record)

    def _pass_waits(self, number, record, steps, target):
        """From `target`, pass every wait step whose coded condition is met (recorded in the history) and skip every step whose `only_if`
        condition does not hold; stop at a wait step that is not met. Returns (target, problems): problems is [] when the run goes on."""
        while target is not None and target < len(steps):
            step = steps[target]
            if step["kind"] == "wait" and step.get("condition"):
                problems = self._wait_condition(step, number, record)
                if problems:
                    return target, problems
                entry = {"result": "ok", "auto": step["condition"]}
            elif step.get("only_if"):
                raw, ctx = self._condition_raw(step["only_if"], record)
                if any(not p.get("info") for p in raw):
                    entry = {"result": "skip", "auto": step["only_if"]}
                else:
                    opened = getattr(ctx, "gate_opened", None)
                    if opened:  # the gate opens: remember why, for its card
                        record.setdefault("data", {}).setdefault("gate_why", {})[step["id"]] = {"mode": opened["mode"], "reasons": list(opened["reasons"])}
                    break
            else:
                break
            record["history"].append({"step": step["id"], "at": now_iso(), **entry})
            target = step_following(record, steps, target)
        return target, []

    def _hold(self, record, step, problems):
        """The run waits for a coded condition: its state, the reason (the first problem's code) and since when."""
        reason = problems[0]["code"]
        since = (record.get("wait") or {}).get("since") if (record.get("wait") or {}).get("condition") == step["condition"] else None
        record["state"] = "waiting"
        keep = {"run": record["wait"]["run"]} if (record.get("wait") or {}).get("run") else {}  # a needs park keeps the run it belongs to
        record["wait"] = {"condition": step["condition"], "reason": reason, "since": since or now_iso(), "checked": now_iso(), **keep}
        return {"kind": "condition", "step": step["id"], "condition": step["condition"], "reason": reason}

    @staticmethod
    def step_view(step):
        """What a runner needs to run one step: no prose, only the fields that decide what to do."""
        keep = ("id", "n", "kind", "title", "actor", "agents", "task", "ask", "check", "judge", "questions", "open_if", "loop_to",
                "alt_of", "on_fail", "on_reject", "condition", "only_if", "jump_only", "in", "out")
        return {**{k: step[k] for k in keep if k in step}, **({"may_ask": True} if step.get("ask") else {})}

    @classmethod
    def step_out(cls, record, step):
        """`step_view` plus the human's answers the step must receive: those to a question it asked, or that were routed to it."""
        view = cls.step_view(step)
        answers = [a for a in record.get("answers", []) if step["id"] in (a["step"], a.get("to"))]
        if answers:
            view["answers"] = answers
        return view

    @staticmethod
    def _step_index(record, steps, step_id=None):
        """The index of the run's recorded step (or `step_id`) in the workflow, `step-removed` when an update took it away."""
        want = step_id or record["step"]
        for i, x in enumerate(steps):
            if x["id"] == want:
                return i
        raise Refused({"ok": False, "reason": "step-removed", "step": want, "workflow": record["workflow"],
                       "hint": "the workflow no longer has this step: `pilot.py run end` this run, then start it again"})

    @staticmethod
    def changes_card(record):
        """What the run changed, for the human who validates it, by code: the files of the run's last saved commit against the default branch
        (`.pilot/` left out), at most CARD_FILES, each with its status and, for a wiki or architecture entry, its title. None where the commit is not in this clone."""
        commit = record.get("commit")
        if not commit or git("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            return None
        base = next((m for m in (git_out("merge-base", commit, ref) for ref in ("origin/main", "main", "origin/master", "master")) if m), None)
        if not base:
            return None
        listed = git_out("diff", "--name-status", "--no-renames", "-z", base, commit).split("\0")
        rows = [(listed[i], listed[i + 1]) for i in range(0, len(listed) - 1, 2) if not listed[i + 1].startswith(".pilot/")]
        files = []
        for status, path in rows[:CARD_FILES]:
            entry = {"path": path, "status": status[:1]}
            if status[:1] != "D" and path.endswith(".md") and path.split("/")[0] in ("wiki", "architecture"):
                front, _body = pilot_checks.split_front(git_out("show", f"{commit}:{path}"))
                title = pilot_checks.front_value(front, "title")
                if title:
                    entry["title"] = str(title)[:CARD_ITEM_MAX]
            files.append(entry)
        return {"total": len(rows), "files": files, "branch": record.get("branch")} if rows else None

    @staticmethod
    def gate_documents(record, step):
        """The documents a human validates at a gate, read by code from the run's last saved commit (else the working tree), verbatim: the change and its deltas
        where the step takes a WIKI, the plan where it takes a PLAN. [{path, text, truncated}] bounded by CARD_DOC_MAX and CARD_DOCS."""
        kinds = {kind for kind, _what in step.get("in") or []}
        if not kinds & {"WIKI", "PLAN"}:
            return []
        commit = record.get("commit")
        if commit and git("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            commit = None
        if commit:
            names = git_out("ls-tree", "-r", "--name-only", commit, "--", "changes").splitlines()
        else:
            names = sorted(os.path.relpath(os.path.join(d, f), ".").replace(os.sep, "/") for d, _s, fs in os.walk("changes") for f in fs)
        target = (record.get("target") or [""])[0]
        if re.fullmatch(r"CHG-\d+", target):
            ids = [target]
        else:  # a run that works no target (need) writes a change main does not have yet
            on_main = set()
            for ref in ("origin/main", "main", "origin/master", "master"):
                if git("rev-parse", "--verify", "-q", ref).returncode == 0:
                    base = (git_out("merge-base", commit, ref) if commit else "") or ref  # what main had when the run began
                    on_main = set(git_out("ls-tree", "-r", "--name-only", base, "--", "changes").splitlines())
                    break
            ids = sorted({n.split("/")[1] for n in names if n not in on_main and re.fullmatch(r"changes/CHG-\d+/.*", n)})
        out = []
        for cid in ids:
            folder = f"changes/{cid}"
            wanted = (["change.md"] + sorted(n[len(folder) + 1:] for n in names if n.startswith(f"{folder}/specs/") and n.endswith(".md")) if "WIKI" in kinds else []) + (
                ["plan.md"] if "PLAN" in kinds else [])
            for name in wanted:
                path = f"{folder}/{name}"
                if path not in names or len(out) >= CARD_DOCS:
                    continue
                if commit:
                    text = git("show", f"{commit}:{path}").stdout
                else:
                    with open(path, encoding="utf-8") as handle:
                        text = handle.read()
                out.append({"path": path, "text": text[:CARD_DOC_MAX], "truncated": len(text) > CARD_DOC_MAX})
        return out

    @staticmethod
    def gate_display(card):
        """The gate as the human reads it, in markdown, to print verbatim: the title, why a human decides, the documents to validate in full, the assumptions."""
        if card.get("kind") != "gate":
            return None
        out = [f"## {card.get('title') or 'Gate'}"]
        if card.get("why"):
            out += ["", "**Why a human decides**"] + [f"- {t}" for t in card["why"]]
        for doc in card.get("documents") or []:
            out += ["", f"### {doc['path']}" + (" (truncated)" if doc.get("truncated") else ""), "", "````markdown", doc["text"].rstrip("\n"), "````"]
        if card.get("assumptions"):
            out += ["", "**Assumptions**"] + [f"- {a}" for a in card["assumptions"]]
        return "\n".join(out)

    @staticmethod
    def gate_card(record, steps):
        """What a human decides at a gate or after an escalation, bounded for the snapshot: assembled by code from the run, never written by an agent
        except the dossier (checked by `pilot_lib.checks.parse_dossier`). None when the run waits for no gate or escalation."""
        awaiting = Machine.awaiting(record)
        if not awaiting or awaiting["kind"] not in ("gate", "escalation"):
            return None
        cut = lambda s: str(s or "")[:CARD_ITEM_MAX]
        data = record.get("data") or {}
        if awaiting["kind"] == "escalation":
            escalated = data.get("escalated") or {}
            return {"kind": "escalation", "from": escalated.get("from"), "failures": escalated.get("failures"),
                    "problems": [cut(p) for p in (escalated.get("problems") or [])[:CARD_ITEMS]]}
        step = next((x for x in steps or [] if x["id"] == record.get("step")), None)
        if step is None:  # the workflow is no longer shipped, or the step is gone: no hollow card
            return None
        card = {"kind": "gate", "step": record.get("step"), "title": step.get("title"),
                "choices": [{"result": "ok", "label": "validate", "note": False}] + [
                    {"result": "reject:" + r["label"], "label": r["label"], "to": r.get("to"), "note": bool(r.get("note"))} for r in step.get("on_reject") or []],
                "needs": [cut(": ".join(map(str, n))) for n in (step.get("in") or [])[:CARD_ITEMS]],
                "assumptions": [cut(a) for a in (record.get("assumptions") or [])[:CARD_ITEMS]]}
        documents = Machine.gate_documents(record, step)
        if documents:
            card["documents"] = documents  # what the human validates, verbatim: never a session's account of it
        why = (data.get("gate_why") or {}).get(record.get("step"))
        if why:
            card["why"] = [cut(t) for t in pilot_checks.gate_reason_texts(why.get("mode"), why.get("reasons") or [])[:CARD_ITEMS]]  # why a human decides here, from the gate's condition
        overrides = sum(1 for h in record.get("history") or [] if h.get("override"))
        if overrides:
            card["overrides"] = overrides
        escalated = data.get("escalated")
        if escalated:  # a check, judge or validator out of loops with `then: gate`: the human decides at the gate, with what failed
            card["escalated"] = {"from": escalated.get("from"), "failures": escalated.get("failures"),
                                 "problems": [cut(p) for p in (escalated.get("problems") or [])[:CARD_ITEMS]]}
        if data.get("pr") is not None:
            card["pr"] = data["pr"]
        changes = Machine.changes_card(record)
        if changes:
            card["changes"] = changes
        if data.get("dossier"):
            sections, _problems = pilot_checks.parse_dossier(data["dossier"])
            card["dossier"] = sections if sections else {"unchecked": str(data["dossier"])[:pilot_checks.DOSSIER_SECTION_MAX * 2]}
        return card

    @staticmethod
    def _run_row(number, record, steps=None):
        """A run in progress as the cockpit needs it (compact, never the private session `token`); None for a finished run."""
        if record.get("state") in (None, "done"):
            return None
        cut = lambda s: str(s or "")[:RUN_TEXT_MAX]
        row = {"run": number, "workflow": record.get("workflow"), "step": record.get("step"), "state": record["state"]}
        if record.get("target"):
            row["target"] = record["target"]  # the entries the run works on: the cockpit shows it on their cards
        history = record.get("history") or []
        if history and history[-1].get("at"):
            row["at"] = history[-1]["at"]  # when the run last moved: "waiting since"
        asked = (record.get("question") or {}).get("text")
        awaiting = Machine.awaiting(record)
        if awaiting:
            row["awaiting"] = {"kind": awaiting["kind"], "step": awaiting["step"], "wait_id": Machine.wait_id(record)}
            if asked:
                row["awaiting"]["text"] = cut(asked)
        if asked:
            row["question"] = cut(asked)
            if record["question"].get("card"):
                row["card"] = record["question"]["card"]  # the checked card (bounded by the parser): what the cockpit will render as buttons
        gate = Machine.gate_card(record, steps)
        if gate:
            row["card"] = gate  # the gate's or escalation's dossier, assembled by code (bounded): what the cockpit shows the human
        escalated = (record.get("data") or {}).get("escalated")
        if escalated:
            row["escalated"] = {k: escalated[k] for k in ("from", "failures") if k in escalated}
        session = record.get("session")
        if session:
            row["session"] = {k: session.get(k) for k in ("kind", "who", "url", "started")}
        if record.get("branch"):
            row["branch"] = cut(record["branch"])
        if record.get("loops"):
            row["loops"] = record["loops"]
        if record.get("wait"):
            row["reason"] = cut(record["wait"].get("reason"))
        if record.get("parent"):
            row["parent"] = record["parent"]
        if record.get("waits_on"):
            row["waits_on"] = {k: cut(v) for k, v in record["waits_on"].items()}
        return row

    def run_show(self, number):
        _cid, record = self._run_comment(number)
        step = next((s for s in self._wf(record["workflow"])["steps"] if s["id"] == record["step"]), None)
        overrides = [{"step": h["step"], "reason": h["override"]["reason"], "codes": h["override"]["codes"], "at": h["at"]}
                     for h in record.get("history", []) if h.get("override")]
        gate = Machine.gate_card(record, self._wf(record["workflow"])["steps"])
        return {"ok": True, "run": number, "overrides": overrides, **record, **({"card": gate, "display": Machine.gate_display(gate)} if gate else {}),
                "current": self.step_out(record, step) if step else None}

    def run_note(self, number, assumption=None, data=None):
        """Record an assumption (with its default, shown at the gate) or a value the later steps need (e.g. the executant).
        A `dossier` string noted at build's `report` step is checked (`bad-dossier` twice, then kept and shown unchecked)."""
        if data is not None and not isinstance(data, dict):
            raise Refused({"ok": False, "reason": "bad-data", "hint": "`--data` is a JSON object"})
        if "gate" in (data or {}):
            raise Refused({"ok": False, "reason": "gate-fixed-at-start", "hint": "`run start build --data '{\"gate\": ...}'` is the only way: a run does not waive its own gate"})
        cid, record = self._run_comment(number)
        if isinstance((data or {}).get("dossier"), str) and record.get("step") == "report":
            _sections, problems = pilot_checks.parse_dossier(data["dossier"])
            tries = (record.get("dossier_refused") or 0) + 1
            if problems and tries <= pilot_checks.DOSSIER_RETRIES:  # the third malformed dossier is kept, shown unchecked: no agent loops on the format
                record["dossier_refused"] = tries
                self._run_write(number, cid, record)
                raise Refused({"ok": False, "reason": "bad-dossier", "problems": problems, "attempt": tries,
                               "hint": "write the dossier under the headings of `pilot-task-write-dossier.md`: " + ", ".join(pilot_checks.DOSSIER_SECTIONS)})
            record.pop("dossier_refused", None)
        for a in ([assumption] if isinstance(assumption, str) else assumption or []):
            record["assumptions"].append(a)
        record["data"].update(data or {})
        self._touch(record)
        checkpoint = self._run_write(number, cid, record)
        return {"ok": True, "run": number, "assumptions": len(record["assumptions"]), "data": record["data"], "checkpoint": checkpoint}

    OUTCOME_CODES = 8

    def run_outcome(self, number, ident, ok, codes):
        """Record on run `number` the outcome of check or judge `ident` when it is the CURRENT step's (`ok`, the first problem `codes`):
        `run advance` then refuses `ok` after a failure (`check-failed`) and `fail` takes the codes as problems. Returns the record or None."""
        cid, record = self._run_comment(number)
        step = next((x for x in self._wf(record["workflow"])["steps"] if x["id"] == record["step"]), None)
        if not step or ident not in (step.get("check"), step.get("judge")) or record["state"] == "done":
            return None
        record["outcome"] = {"step": step["id"], "id": ident, "ok": bool(ok), "codes": [str(c)[:60] for c in codes][:self.OUTCOME_CODES]}
        self._write_file(number, record)
        return record["outcome"]

    def run_advance(self, number, result, note=None, question=None, problems=None, override=None):
        """The next step after the current one, decided by the workflow's data: ok, skip, loop (a human revised: back to the
        step that audits), fail (a check, judge or validator: back to the producer, twice at most, then the gate or a wait),
        reject:<label> (a gate sends the work back where its label says) or blocked (the agent step's `ask` is open: the run
        waits for `run answer`; only a step that carries `ask`; its `question` is a `QUESTION [yes-no|choice|open]` card checked by code,
        refused `bad-question` twice per step, the next malformed one kept as an open question). A human-optional step opened only by `blocked` is skipped here.
        `problems` (with `fail`: the failing check's, judge's or validator's, `code: message`) are kept, truncated, in the escalation
        when the loops are spent; `failures` there is the retries spent (`loops`) plus the failure that escalated.
        `override` (a non-empty reason, with `ok`) is a human advancing past a recorded failing outcome of a check or judge; it is kept in the history with who and when."""
        cid, record = self._run_comment(number)
        wf = self._wf(record["workflow"])
        steps = wf["steps"]
        index = self._step_index(record, steps)
        cur = steps[index]
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if record.get("question"):
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"],
                           "hint": "`pilot.py run answer` records the human's answer first"})
        refused = record.get("question_refused")  # cleared only by a non-blocked advance from the step: a run that ends keeps it, and is over
        if result != "blocked" and refused and refused.pop(cur["id"], None) is not None and not refused:
            record.pop("question_refused")  # the step was left without a question: its count of refused cards starts over
        if result == "blocked":
            if not cur.get("ask"):
                raise Refused({"ok": False, "reason": "no-ask-here", "step": cur["id"],
                               "hint": "this step cannot ask: record an assumption with `run note --assumption` and go on"})
            if not (question or "").strip():
                raise Refused({"ok": False, "reason": "question-required", "step": cur["id"]})
            question = pilot_checks.question_from(question)
            card, card_problems = pilot_checks.parse_question(question)
            refused = record.setdefault("question_refused", {})
            if card_problems:
                tries = refused.get(cur["id"], 0) + 1
                if tries <= pilot_checks.QUESTION_RETRIES:  # a third malformed card goes through as an open question: no agent loops on the format
                    refused[cur["id"]] = tries
                    self._run_write(number, cid, record)
                    raise Refused({"ok": False, "reason": "bad-question", "step": cur["id"], "problems": card_problems, "attempt": tries,
                                   "hint": "write the card as `pilot-link-agent-contract.md` says: QUESTION [yes-no|choice|open], its options, a RECOMMENDATION; in doubt, open. "
                                           + ("The next card that fails is kept as an open question." if tries == pilot_checks.QUESTION_RETRIES else "")})
                card = pilot_checks.open_card(question)
            refused.pop(cur["id"], None)
            if not refused:
                record.pop("question_refused")
        if result == "skip" and cur["kind"] != "human-optional":  # the engine skips an `only_if` step itself; only an optional step is the runner's to skip
            raise Refused({"ok": False, "reason": "skip-not-allowed", "step": cur["id"], "kind": cur["kind"],
                           "hint": "only a `human-optional` step is skipped by hand; run the step, or its `only_if` skips it"})
        outcome = record.pop("outcome", None)  # what `check`/`judge --run` last recorded: it concerns one step only
        if outcome and outcome.get("step") != cur["id"]:
            outcome = None
        if outcome and not outcome["ok"]:
            if result == "ok" and cur["kind"] in ("check", "judge") and not (override or "").strip():
                raise Refused({"ok": False, "reason": "check-failed", "step": cur["id"], "codes": outcome["codes"],
                               "hint": "the last `--run` outcome of this step failed: `--result fail`, run it again once corrected, or a human's `--override \"<reason>\"`"})
            if result == "fail" and not problems:
                problems = outcome["codes"]
        record["history"].append({"step": cur["id"], "result": result, "at": now_iso(), **({"note": note} if note else {})})
        if (override or "").strip():
            if result != "ok" or not (outcome and not outcome["ok"]):
                raise Refused({"ok": False, "reason": "override-not-needed", "step": cur["id"],
                               "hint": "`--override` goes with `--result ok` after a recorded failing check or judge outcome"})
            record["history"][-1]["override"] = {"reason": override.strip(), "codes": outcome["codes"], "by": self._me()}
        escalated = record["data"].pop("escalated", None)  # a human decided: the failures stay in the history only
        if escalated:
            record["history"][-1]["escalated"] = escalated

        def jump(step_id):
            i = next(i for i, s in enumerate(steps) if s["id"] == step_id)
            if record["data"].get("executant") == "human" and i + 1 < len(steps) and steps[i + 1].get("alt_of") == step_id:
                return i + 1  # a jump back to the AI alternative lands on the human one when the human is the executant
            return i

        held = None
        if result == "ok" and cur["kind"] == "wait" and cur.get("condition"):  # a coded wait: the engine evaluates it, never the runner
            problems = self._wait_condition(cur, number, record)
            if problems:
                record["history"].pop()
                record["state"] = "waiting"
                held = self._hold(record, cur, problems)
                return self._advance_out(number, cid, record, steps, cur, result, index, held)
        record.pop("wait", None)
        record.pop("awaiting", None)
        record["state"] = "running"
        target = None
        if result in ("ok", "skip"):
            target = step_following(record, steps, index)
            if cur["kind"] == "end":
                record["state"] = "done"
                target = None
        elif result == "blocked":
            record["question"] = {"step": cur["id"], "text": question.strip(), "card": card, "at": now_iso()}
            record["state"] = "waiting-human"
            target = jump(cur["ask"])
        elif result == "loop":
            if not cur.get("loop_to"):
                raise Refused({"ok": False, "reason": "no-loop", "step": cur["id"]})
            target = jump(cur["loop_to"])
        elif result == "fail":
            kept = trim_problems(problems)
            rule = cur.get("on_fail")
            if not rule:
                raise Refused({"ok": False, "reason": "no-on-fail", "step": cur["id"]})
            count = record["loops"].get(cur["id"], 0)
            if count < rule.get("max", 2):
                record["loops"][cur["id"]] = count + 1
                target = jump(rule["to"])
            elif rule.get("then") == "gate":
                target = next((i for i in range(index + 1, len(steps)) if steps[i]["kind"] == "human-gate"), None)
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, **({"problems": kept} if kept else {})}
                if target is None:
                    record["state"] = "waiting-human"
            else:
                record["state"] = "waiting-human"
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, **({"problems": kept} if kept else {})}
        elif result.startswith("reject:"):
            label = result.split(":", 1)[1]
            rule = next((r for r in cur.get("on_reject", []) if r["label"] == label), None)
            if not rule:
                raise Refused({"ok": False, "reason": "unknown-reject", "step": cur["id"],
                               "expected": [r["label"] for r in cur.get("on_reject", [])]})
            if rule.get("note") and not (note or "").strip():
                raise Refused({"ok": False, "reason": "note-required", "step": cur["id"], "label": label,
                               "hint": "`--note` carries the human's remark to the step it returns to"})
            target = jump(rule["to"])
            if (note or "").strip():  # the human's remark goes with the work, to the step it returns to
                kept = [a for a in record.get("answers", []) if (a.get("to"), a.get("from")) != (rule["to"], cur["id"])]  # the latest remark replaces the earlier one for the same return
                record["answers"] = kept + [{"step": rule["to"], "to": rule["to"], "from": cur["id"], "text": note.strip(), "at": now_iso()}]
        else:
            raise Refused({"ok": False, "reason": "unknown-result", "expected": ["ok", "skip", "loop", "fail", "blocked", "reject:<label>"]})
        if record["state"] == "running" and target is not None:
            target, problems = self._pass_waits(number, record, steps, target)
            if problems:
                held = self._hold(record, steps[target], problems)
        if target is not None and target >= len(steps):
            record["state"], target = "done", None
        if target is not None:
            record["step"] = steps[target]["id"]
            self._enter(record, steps[target])
            if record.get("question"):
                record["awaiting"] = {"kind": "question", "step": record["step"]}
        return self._advance_out(number, cid, record, steps, cur, result, target, held)

    def _advance_out(self, number, cid, record, steps, cur, result, target, held=None):
        """Write the run after an advance (session, checkpoint) and build the call's answer."""
        if held is not None:  # `target` is the index of the wait step the run holds at
            target = next(i for i, s in enumerate(steps) if s["id"] == held["step"])
            record["step"] = held["step"]
        self._touch(record)
        checkpoint = self._run_write(number, cid, record, cur["id"])
        out = {"ok": True, "run": number, "from": cur["id"], "state": record["state"], "loops": record["loops"],
               "checkpoint": checkpoint, "event": self._run_event(number, record, "advance:" + result)}
        if held is not None:
            out["waiting"] = held
        elif record["state"] == "running" and target is not None:
            out["step"] = self.step_out(record, steps[target])
        elif (record.get("awaiting") or {}).get("kind") in HUMAN_WAITS.values() and target is not None:  # a human step: the run waits there
            out["step"] = self.step_out(record, steps[target])
            out["waiting"] = dict(record["awaiting"])
        if record["state"] == "waiting-human" and not (record.get("awaiting") or {}).get("kind") in HUMAN_WAITS.values():
            if record.get("question"):
                out["question"] = record["question"]
                out["step"] = self.step_view(steps[target])
                out["waiting"] = {"kind": "question", "step": record["step"], "from": cur["id"], "text": record["question"]["text"]}
            else:
                out["escalated"] = record["data"].get("escalated")
                out["waiting"] = {"kind": "escalation", "from": cur["id"], **(record["data"].get("escalated") or {})}
        return out

    def run_answer(self, number, text):
        """The human's answer to the open question: kept in the run's `answers`, the question cleared and its signal removed,
        the run `answered` at the step the ask step loops to (the one that asked), which receives the answers. The answerer does
        not own the run: only `answered_by` is recorded; the live session that asked goes on (its next advance makes the run
        `running` again), else `run resume` does."""
        cid, record = self._run_comment(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        question = record.get("question")
        if not question:
            raise Refused({"ok": False, "reason": "no-question", "run": number})
        if not (text or "").strip():
            raise Refused({"ok": False, "reason": "text-required"})
        steps = self._wf(record["workflow"])["steps"]
        ask = steps[self._step_index(record, steps)]
        target = steps[self._step_index(record, steps, ask.get("loop_to") or question["step"])]
        record["answers"] = record.get("answers", []) + [{"step": question["step"], "to": target["id"], "question": question["text"],
                                                           "answer": text.strip(), "at": now_iso()}]
        record["history"].append({"step": ask["id"], "result": "answer", "at": now_iso()})
        del record["question"]
        record.pop("awaiting", None)
        if target.get("alt_of"):
            record["data"]["executant"] = "human"  # the AI executant asked: the human takes over
        record["state"], record["step"] = "answered", target["id"]
        session = record.get("session")
        if not session:  # a run recorded before sessions existed
            session = record["session"] = {"kind": "unknown", "who": None, "id": None, "url": None, "started": None,
                                           "state": "waiting"}
        session["answered_by"] = {"who": self._me(), "at": now_iso()}
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "state": "answered", "step": self.step_out(record, target),
                "event": self._run_event(number, record, "answer")}

    def run_relay(self, number):
        """Where a child run's open question goes first: its parent run (the change's build, for a ticket), with what the change already knows
        (the plan's technical decisions, the answers recorded in the parent and in its other children), so the parent answers from it or asks the human.
        The reply is a plain `run answer` on the child. `parent` and `session` are null when there is no parent to relay to."""
        _cid, record = self._run_comment(number)
        question = record.get("question")
        if not question:
            raise Refused({"ok": False, "reason": "no-question", "run": number})
        parent = record.get("parent")
        out = {"ok": True, "run": number, "question": question, "parent": None, "session": None, "known": []}
        if not parent:
            return out
        try:
            parent_record = self._run_comment(parent)[1]
        except Refused:
            return out
        out["parent"], out["session"] = parent, parent_record.get("session")
        change = parent.split("/", 1)[1] if "/" in parent else ""
        plan = self._plan_of(change) if pilot_checks.CHG_ID.fullmatch(change) else None
        for b in pilot_checks.spec_blocks(plan, "Technical Decisions") if plan else []:
            out["known"].append({"source": f"plan {b['id']}", "text": f"{b['name']}: {pilot_checks.bullet_value(b, 'why') or ''}".strip()})
        for item in self.list_runs():
            rec = item["record"]
            if item["run"] == number or not (item["run"] == parent or rec.get("parent") == parent):
                continue
            for a in rec.get("answers", []):
                out["known"].append({"source": f"answer in {item['run']}", "question": a["question"], "text": a["answer"]})
        return out

    def run_reply(self, number, step, wait_id, choice, text=None):
        """A human's decision, recorded in one call (from the cockpit's prefilled link): `step` and `wait_id` (`Machine.wait_id`) are those of the wait
        the human saw, refused `stale-reply` when the run has moved since, even back to the same step. A question: `choice` is an option's label of its card, `other` (with `text`) or,
        for an open question, `answer` (with `text`): it goes through `run answer`. A gate: `choice` is a `result` of its card (`ok`, `reject:<label>`;
        `text` is the remark, required where the card says so): it goes through `run advance`. Any other wait is decided in a session."""
        _cid, record = self._run_comment(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        awaiting = self.awaiting(record)
        if not awaiting:
            raise Refused({"ok": False, "reason": "not-waiting", "run": number, "state": record["state"]})
        if awaiting["step"] != step or self.wait_id(record) != str(wait_id):
            raise Refused({"ok": False, "reason": "stale-reply", "run": number, "step": step, "awaiting": awaiting,
                           "hint": "the run is not where the reply was written: show `run resume`'s `ask_human` and ask again"})
        text = (text or "").strip()
        if awaiting["kind"] == "question":
            card = record["question"].get("card") or {"kind": "open"}
            if card["kind"] == "open":
                expected = ["answer"]
            else:
                expected = [o["label"] for o in card["options"]] + ["other"]
            if choice not in expected:
                raise Refused({"ok": False, "reason": "bad-choice", "run": number, "expected": expected})
            if not text and choice in ("answer", "other"):
                raise Refused({"ok": False, "reason": "text-required", "run": number})
            answer = text if choice in ("answer", "other") else choice + (f" — {text}" if text else "")
            return self.run_answer(number, answer)
        if awaiting["kind"] == "gate":
            card = self.gate_card(record, self._wf(record["workflow"])["steps"])
            choices = {c["result"]: c for c in (card or {}).get("choices", [])}
            if choice not in choices:
                raise Refused({"ok": False, "reason": "bad-choice", "run": number, "expected": list(choices)})
            if choices[choice]["note"] and not text:
                raise Refused({"ok": False, "reason": "note-required", "run": number, "choice": choice})
            return self.run_advance(number, choice, note=text or None)
        raise Refused({"ok": False, "reason": "reply-unsupported", "run": number, "kind": awaiting["kind"],
                       "hint": "an escalation, an input or a discussion is decided in a session: `run resume`"})

    def run_restore(self, number):
        """Bring the parked work back onto the current branch (fetch, then fast-forward or merge) without losing local changes:
        refused when the working tree holds changes that differ from the parked ones."""
        _cid, record = self._run_comment(number)
        branch = record.get("branch")
        if not branch:
            raise Refused({"ok": False, "reason": "no-branch", "run": number, "hint": "nothing was parked: `pilot.py run park` first"})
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

    def proto_pack(self, run, html_path, out_dir, brief=None, height=None):
        """Check a prototype's mockup and write the cockpit documents for it: proto-<name>.json (the metadata, `protos/p<name>`) and
        protoHtml-<name>-<k>.json (the parts, `protoHtml/<name>-<k>`)."""
        _cid, record = self._run_comment(run)
        if record.get("workflow") != "proto":
            raise Refused({"ok": False, "reason": "not-a-proto-run", "run": run})
        name = run.split("/", 1)[1]
        with open(html_path, encoding="utf-8") as handle:
            html = handle.read()
        size = len(html.encode("utf-8"))
        problems = []
        if not html.strip():
            problems.append("the mockup is empty")
        if size > PROTO_MAX_BYTES:
            problems.append(f"the mockup is {size} bytes, the limit is {PROTO_MAX_BYTES}")
        scan = re.sub(r'xmlns(?::\w+)?\s*=\s*"[^"]*"', "", html)  # an XML namespace is not a resource
        for pattern, label in PROTO_FORBIDDEN:
            if pattern.search(scan):
                problems.append("it contains " + label)
        if problems:
            raise Refused({"ok": False, "reason": "invalid-mockup", "run": run, "problems": problems})
        parts, current, used = [], [], 0
        for char in html:
            width = len(char.encode("utf-8"))
            if used + width > PROTO_PART_BYTES:
                parts.append("".join(current))
                current, used = [], 0
            current.append(char)
            used += width
        parts.append("".join(current))
        os.makedirs(out_dir, exist_ok=True)
        files = []
        meta = {"kind": "proto", "n": name, "repo": getattr(self.gh, "repo", None), "title": str((record.get("data") or {}).get("title") or name),
                "brief": (brief or "").strip()[:600], "parts": len(parts), "bytes": size, "at": now_iso()}
        if height:
            meta["height"] = max(200, min(900, int(height)))
        docs = [(f"proto-{name}.json", meta)]
        docs += [(f"protoHtml-{name}-{k}.json", {"n": name, "k": k, "html": text}) for k, text in enumerate(parts)]
        for fname, doc in docs:
            path = os.path.join(out_dir, fname)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
            files.append(path)
        return {"ok": True, "run": run, "parts": len(parts), "bytes": size, "files": files}

    def pr_open(self, branch, title, body, base="main"):
        """Open the PR of `branch`; one already open for that branch (a rework replays the chain) is returned as it is, `existing: true`.
        The run records, force-added on the work branch, never belong to the PR: a commit on `branch` untracks them first."""
        self._untrack_records(branch)
        for pull in self.gh.open_pulls():
            if (pull.get("head") or {}).get("ref") == branch:
                return {"ok": True, "pr": pull["number"], "url": pull.get("html_url", ""), "head": (pull.get("head") or {}).get("sha", ""),
                        "existing": True}
        made = self.gh.create_pull(title, body, branch, base)
        return {"ok": True, "pr": made["number"], "url": made.get("html_url", ""), "head": (made.get("head") or {}).get("sha", "")}

    def _untrack_records(self, branch):
        """Commit on the local `branch` (pushed when it has an upstream remote) the removal of `.pilot/runs/` from its tree; nothing when it holds none."""
        tip = git_out("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
        if not tip or not git_out("ls-tree", "-r", "--name-only", tip, "--", self.RUN_DIR):
            return
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            git("read-tree", tip, env=env, check=True)
            git("rm", "-r", "-q", "--cached", "--", self.RUN_DIR, env=env, check=True)
            tree = git_out("write-tree", env=env)
        commit = git_out("commit-tree", tree, "-p", tip, "-m", "chore(pilot): untrack the run records", env=git_identity(), check=True)
        if git("remote", "get-url", "origin").returncode == 0:  # pushed first: a failed push leaves the local branch as it was, and a retry pushes again
            pushed = git("push", "-q", "origin", f"{commit}:refs/heads/{branch}")
            if pushed.returncode:
                raise Refused({"ok": False, "reason": "push-failed", "branch": branch, "detail": pushed.stderr.strip()[-300:]})
        git("update-ref", f"refs/heads/{branch}", commit, check=True)
        if git_out("symbolic-ref", "-q", "--short", "HEAD") == branch:  # the checked-out branch: its index follows, the files stay
            git("rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", self.RUN_DIR)

    def pr_ci(self, number):
        """The CI's verdict on a PR now: `pending`, `green` or `red` (`pilot_lib.checks.ci_verdict`)."""
        pull = self.gh.get_pull(number)
        return {"ok": True, "pr": number, **pilot_checks.ci_verdict(pull, self.gh.check_runs(pull["head"]["sha"]))}
