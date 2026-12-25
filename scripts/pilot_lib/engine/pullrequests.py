"""The pull requests of a run: open, CI verdict, merge."""
import os
import re
import tempfile
from pilot_lib import checks as pilot_checks
from .shell import Refused, git, git_identity, git_out


class PullRequestsMixin:
    def pr_merge(self, number, method="squash", run=None):
        """Merge a PR whose CI is green (the only way a PR is merged: the workflow's, after its final gate when there is one). A build run's PR is refused
        (`outside-allowed-files`) when it changes a file outside the `allowed_paths` of its plan's tickets (and the change's own files, and test files).
        A `change/CHG-nnn` PR is merged only as `--run build/CHG-nnn` (`run-required`)."""
        pull = self.gh.get_pull(number)
        if pull.get("merged"):  # merged by hand meanwhile: nothing to merge, the run goes on
            return {"ok": True, "pr": number, "merged": True, "already": True, "sha": pull.get("merge_commit_sha") or ""}
        branch = (pull.get("head") or {}).get("ref") or ""
        if re.fullmatch(r"change/CHG-\d+", branch) and run != "build/" + branch.split("/", 1)[1]:
            raise Refused({"ok": False, "reason": "run-required", "pr": number, "run": "build/" + branch.split("/", 1)[1]})  # else the scope check and the adjustments are skipped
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
        if run and run.startswith("build/"):
            self.keep_adjustments(run)  # the tickets' run branches, where theirs are read, are pruned below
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

    def pr_ci(self, number):
        """The CI's verdict on a PR now: `pending`, `green` or `red` (`pilot_lib.checks.ci_verdict`)."""
        pull = self.gh.get_pull(number)
        return {"ok": True, "pr": number, **pilot_checks.ci_verdict(pull, self.gh.check_runs(pull["head"]["sha"]))}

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
