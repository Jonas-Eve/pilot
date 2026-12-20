"""The GitHub client."""
import json
import subprocess


class GhError(Exception):
    pass


class GhClient:
    """The GitHub REST calls PILOT still makes: the pull requests, their CI and the account. Everything else is files and git branches."""

    def __init__(self, repo):
        self.repo = repo
        self._me = None

    def _run(self, path, params=None, method="GET", body=None):
        cmd = ["gh", "api", "-X", method, path]
        if body is not None:
            cmd += ["--input", "-"]
        for key, value in (params or {}).items():
            cmd += ["-f", f"{key}={value}"]
        proc = subprocess.run(
            cmd, input=json.dumps(body) if body is not None else None,
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise GhError((proc.stderr or proc.stdout).strip())
        return proc.stdout

    def _pages(self, path, params=None, per_page=100, max_pages=50):
        """All items of a list endpoint. Pages are requested by number: `gh --paginate` follows
        links that use numeric repository ids, which Claude Code sessions' proxy refuses."""
        out = []
        for page in range(1, max_pages + 1):
            data = json.loads(self._run(path, {**(params or {}), "per_page": per_page, "page": page}))
            out.extend(data)
            if len(data) < per_page:
                break
        return out

    def open_pulls(self):
        return self._pages(f"repos/{self.repo}/pulls", {"state": "open"})

    def pull_files(self, number):
        """The paths a PR changes (the first 300)."""
        return [f["filename"] for f in self._pages(f"repos/{self.repo}/pulls/{number}/files", max_pages=3)]

    def repo_info(self):
        return json.loads(self._run(f"repos/{self.repo}"))

    def me(self):
        if self._me is None:
            self._me = json.loads(self._run("user"))["login"]
        return self._me

    def create_pull(self, title, body, head, base):
        return json.loads(self._run(f"repos/{self.repo}/pulls", method="POST", body={"title": title, "body": body, "head": head, "base": base}))

    def get_pull(self, number):
        return json.loads(self._run(f"repos/{self.repo}/pulls/{number}"))

    def check_runs(self, sha):
        """The check runs of a commit (the CI): [{name, status, conclusion}]."""
        items = json.loads(self._run(f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100")).get("check_runs", [])
        return [{"name": c["name"], "status": c["status"], "conclusion": c.get("conclusion")} for c in items]

    def merge_pull(self, number, method):
        return json.loads(self._run(f"repos/{self.repo}/pulls/{number}/merge", method="PUT", body={"merge_method": method}))

    def delete_branch(self, ref):
        self._run(f"repos/{self.repo}/git/refs/heads/{ref}", method="DELETE")
