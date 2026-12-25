"""The run record: one file saved on the run's branch, its session, and the work saved after each step."""
import json
import os
import re
import secrets
import tempfile
from pilot_lib import checks as pilot_checks
from .shell import Refused, git, git_identity, git_out
from .config import now_iso
from .adapter import session_info


class RecordsMixin:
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
        local = None
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                local = json.load(handle)
        if local is not None and (not fresh or self.unpushed(local)):  # a run held since its start is only here: origin has the branch of an earlier run
            return local
        branch = self.run_branch(run)
        if git("remote", "get-url", "origin").returncode == 0:
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            shown = git("show", f"{ref}:{path.replace(os.sep, '/')}")
            if shown.returncode == 0:
                return json.loads(shown.stdout)
        if local is not None and not fresh:
            return local
        if quiet:
            return None
        raise Refused({"ok": False, "reason": "no-run", "run": run})

    @staticmethod
    def unpushed(record):
        """A run started with a cockpit whose branch no write has pushed yet (its claim was not confirmed by a first write): `lease` says what origin held."""
        return record.get("lease") is not None and not (record.get("parked") or {}).get("pushed")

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

    def _run_write(self, run, cid, record, step=None, claim=(), hold=False):
        """Save the record and the working tree after a change: the file, then one commit on `pilot-run/<run>` (pushed), the file again with where it went.
        Never fails the call, except a claim lost to another run or a push another session won (`session-race`). Returns what `checkpoint` of a step answered."""
        self.check_tree(run, record)
        self._race = False
        if record["workflow"] == "build" and record.get("step") == "corrections" and record.get("state") != "done":
            problems = pilot_checks.restore_change(".", record["target"][0].split("/")[0])  # the wiki update removed the folder the correction tickets go in
            if problems:
                raise Refused({"ok": False, "reason": problems[0]["code"], "problems": problems})
        if record["workflow"] in ("need", "tech"):  # kept in the record: once the docs PR merges the folder, origin/main has it and it is no longer new
            record["change"] = self._new_change(record) or record.get("change")
        self._write_file(run, record)
        try:
            saved = self._save_work(run, record, step or record["step"], always_push=True, claim=claim, hold=hold)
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

    def _save_work(self, run, record, step, always_push=True, claim=(), hold=False):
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
        if fresh is None and self.unpushed(record):
            fresh = {"lease": record["lease"]}  # the first push after a held start: it replaces what an earlier run left on the branch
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
        elif hold:  # the claim is not won yet (a start) or was lost (an end): nothing goes to origin
            if fresh and "lease" not in record:
                record["lease"] = fresh["lease"]
        elif not always_push and not committed and (record.get("parked") or {}).get("pushed") and record.get("commit") == tip:
            pushed = True
        else:
            specs = [f"{tip}:refs/heads/{branch}"] + [f"{tip}:refs/heads/{ref}" for ref in refs]
            lease = [f"--force-with-lease=refs/heads/{ref}:" for ref in refs]
            if fresh:  # the first save of a run that won its claim replaces what an earlier run left on its branch
                lease.append(f"--force-with-lease=refs/heads/{branch}:{fresh['lease']}")
            done = git("push", "--atomic", *lease, "-u", "origin", *specs) if refs or (fresh and fresh.get("lease")) else git("push", "-u", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
            pushed, error = done.returncode == 0, (done.stderr.strip()[-300:] if done.returncode else None)
            if refs and not pushed:
                raise Refused({"ok": False, "reason": "lost-race", "claim": refs, "detail": error})
            if refs:
                for ref in refs:
                    git("update-ref", f"refs/heads/{ref}", tip)
            if pushed:
                record.pop("lease", None)
        record.update({"branch": branch, "commit": tip, "parked": {"at": now_iso(), "step": record["step"], "pushed": pushed}})
        return {"branch": branch, "commit": tip, "committed": committed, "pushed": pushed, "error": error}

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

    def _touch(self, record, fresh=None):
        """`fresh` replaces the session block (a run start or resume); a run recorded before sessions existed adopts the caller's."""
        if fresh is not None or not record.get("session"):
            record["session"] = fresh or self._new_session()

    def _new_session(self, session_id=None, session_url=None, who=None):
        """`who`, the login the human typed in the cockpit (it launched the session), wins over what the environment or the token says."""
        info = session_info(self.environ, session_id, session_url)
        who = (who or "").strip().lstrip("@")
        if who and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", who):
            raise Refused({"ok": False, "reason": "bad-who", "hint": f"--who {who!r} is not a GitHub login"})
        now = now_iso()
        return {**info, "who": who or info["who"] or self._me(),
                "started": now, "token": secrets.token_hex(8)}
