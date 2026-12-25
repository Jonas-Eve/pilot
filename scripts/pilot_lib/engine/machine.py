"""The run machine: the claims, the run record, its views, its life, its advance and its pull requests are mixins, one module each; `Machine` holds what is none of them."""
import fnmatch
import glob
import json
import os
import re
import sys
import time
from pilot_lib import checks as pilot_checks
from .constants import MODULES, PROTO_FORBIDDEN, PROTO_MAX_BYTES, PROTO_PART_BYTES, STATE_PATH, WIKI_DIR
from .shell import Refused, git, git_out
from .workflows import load_workflows, wf_cfg, workflow_patterns, workflow_steps
from .gh import GhError
from .config import CONFIG_KEYS, STATE_KEYS, now_iso, project_hash, read_language, read_modules, read_state, state_modules
from . import shell
from .claims import ClaimsMixin
from .records import RecordsMixin
from .views import ViewsMixin
from .lifecycle import LifecycleMixin
from .advance import AdvanceMixin
from .pullrequests import PullRequestsMixin


class Machine(ClaimsMixin, RecordsMixin, ViewsMixin, LifecycleMixin, AdvanceMixin, PullRequestsMixin):
    def __init__(self, gh=None, workflows=None, state_path=STATE_PATH, environ=None):
        self.gh = gh  # the GitHub client, only for pull requests and the account: None where no remote is needed
        self.state_path = state_path
        self.environ = environ  # None: the process environment (`session_info`)
        self.wfs = workflows if workflows is not None else load_workflows()
        self._race = False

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

    def _wf(self, workflow):
        if workflow not in self.wfs:
            raise Refused({"ok": False, "reason": "unknown-workflow", "expected": sorted(self.wfs)})
        return self.wfs[workflow]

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
            check("test-command", True, "`commands.test` is not configured (does not fail): the tickets then trust the agent's `tests_ok` instead of running the tests, and the build's whole-suite step stops until it is set; "
                  'set it: `python3 .pilot/pilot.py config set commands.test "<command>"`')
        undeclared = pilot_checks.undeclared_apps(".")
        if undeclared:
            check("apps-undeclared", True, f"{len(undeclared)} folders look like apps but the overview does not list them (does not fail): `/pilot-tech` writes its `Apps` "
                  "(path included); with it, the guidelines get a folder per app and `appCommands.<app>.<key>` applies")
            checks[-1]["paths"] = sorted(undeclared)[:10]
        held = [i["run"] for i in self.list_runs() if self.unpushed(i["record"])]
        if held:
            check("run-not-pushed", True, f"{len(held)} runs started here whose branch no write has pushed yet (does not fail): their work exists only in this clone until the next run command: " + ", ".join(held[:10]))
        failed = [c for c in checks if not c["ok"]]
        notes = [{"name": c["name"], "detail": c["detail"]} for c in checks if c["ok"] and "(does not fail" in c["detail"]]
        return {"ok": not failed, "login": login, "failed": failed, "notes": notes, "checks": checks}

    def change_row(self, cid):
        """One open change as the run events and the backfill carry it: its summary, and its tickets with their git state."""
        row = pilot_checks.change_summary(".", cid)
        plan_path = os.path.join("changes", cid, "plan.md")
        tickets = pilot_checks.plan_tickets(pilot_checks.read_spec(plan_path)) if row["has_plan"] else []
        done, claimed = pilot_checks.git_ticket_states(".", cid, tickets)
        row["tickets"] = [{"id": t["id"], "t": t["title"], "kind": t["kind"], "depends_on": t["depends_on"], "state": "merged" if t["id"] in done else "claimed" if t["id"] in claimed else "open"} for t in tickets]
        return row

    def detail_doc(self, cid):
        """The content of one open change as the cockpit's page of it shows it (`events/<id>`, kind `change-detail`): kept out of the change row, which rides on every event."""
        return {"kind": "change-detail", "id": cid, "at": now_iso(), "detail": pilot_checks.change_detail(".", cid)}

    def project_doc(self):
        """The project's configuration as the cockpit reads it (`project/<id>`): what its tabs, workflows and gate are. Rewritten when this changes, never else."""
        state = read_state()
        doc = {"kind": "project", "repo": getattr(self.gh, "repo", None), "at": now_iso(), "pilotVersion": state.get("pilotVersion"), "language": read_language()}
        modules = state_modules()
        if modules is not None:
            doc["modules"] = modules
        doc["gate"] = {"mode": pilot_checks.gate_mode(state), "critical_paths": pilot_checks.critical_paths_of(state)}
        doc["workflows"] = sorted(self.wfs)
        doc["workflowSteps"] = workflow_steps(self.wfs)
        doc["workflowPatterns"] = workflow_patterns(self.wfs)
        return doc

    BACKFILL_BATCH_OPS = 50
    BACKFILL_BATCH_BYTES = 90_000  # the session copies each batch into one database write

    def backfill(self, out_dir):
        """What `/pilot-dashboard` writes at deploy so the cockpit shows what existed before its first event: the `project` document, one `sync` event per run in
        progress (its row, `lastAt` its own last activity: its last history entry, else its session's start) and one per open change (its row, `touched` included, and its `change-detail` document). Batches of database writes `backfill-<n>.json` (`{ops}`, new
        documents only; no `change-detail` for the change of a live run, `keep`). Every `events` and `project` document with an id below `stamp` is then redundant, but the newest
        `change-detail` of each change of `keep`: the skill prunes the others."""
        shell.fetch_coordination_refs()
        at, stamp = now_iso(), int(time.time() * 1000)
        project = self.project_doc()
        docs = [(f"project/{stamp}-{project_hash(project)[:8]}", project)]
        runs = self.run_list()["runs"]
        for row in runs:
            docs.append((f"events/{stamp}-{row['run'].replace('/', '__')}", {**row, "kind": "run", "action": "sync", "at": at, "lastAt": row.get("at") or (row.get("session") or {}).get("started") or at, "by": self._me()}))  # `at` orders the events, `lastAt` is the run's own last activity
        changes = pilot_checks.change_dirs(".")
        held = set()  # a live run's change: its own checkout holds the content, this one may hold an older one
        for item in self.list_runs():
            cid = re.match(r"CHG-\d+", str((item["record"].get("target") or [""])[0]))
            cid = cid.group(0) if cid else item["record"].get("change")
            if cid and item["record"].get("state") != "done":
                held.add(cid)
        for cid in changes:
            docs.append((f"events/{stamp}-change__{cid}", {"kind": "change", "action": "sync", "at": at, "change": self.change_row(cid)}))
            if cid not in held:
                docs.append((f"events/{stamp}-detail__{cid}", self.detail_doc(cid)))
        os.makedirs(out_dir, exist_ok=True)
        batches, ops, used = [], [], 0
        for path, data in docs:
            cost = len(json.dumps(data, ensure_ascii=False).encode())
            if ops and (len(ops) >= self.BACKFILL_BATCH_OPS or used + cost > self.BACKFILL_BATCH_BYTES):
                batches.append(ops)
                ops, used = [], 0
            ops.append({"op": "set", "path": path, "data": data})
            used += cost
        batches.append(ops)
        files = []
        for n, batch in enumerate(batches, 1):
            file = os.path.join(out_dir, f"backfill-{n}.json")
            with open(file, "w", encoding="utf-8") as handle:
                json.dump({"ops": batch}, handle, ensure_ascii=False, separators=(",", ":"))
            files.append(file)
        return {"ok": True, "at": at, "stamp": stamp, "project": docs[0][0], "runs": len(runs), "changes": len(changes), "keep": sorted(held), "batches": files}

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

    PRUNE_PATTERNS = ("change/{c}", "ticket/{c}/*", "pilot-claim/build/{c}", "pilot-claim/ticket/{c}/*", "pilot-run/build/{c}", "pilot-run/ticket/{c}/*")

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
