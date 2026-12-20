"""What every command needs: refusing, git, trimming a list of problems."""
import os
import subprocess


class Refused(Exception):
    """A precondition failed: the JSON payload explains, exit status 1."""

    def __init__(self, payload):
        super().__init__(payload.get("reason", "refused"))
        self.payload = payload


def git(*args, env=None, check=False):
    """One git call in the working directory; `check` raises a Refused naming the failed command."""
    done = subprocess.run(["git", *args], capture_output=True, text=True, env={**os.environ, **(env or {})})
    if check and done.returncode:
        raise Refused({"ok": False, "reason": "git-failed", "command": "git " + " ".join(args[:2]), "error": done.stderr.strip()[-300:]})
    return done


def fetch_coordination_refs():
    """Bring the branches a run reads from origin (change, ticket and claim branches), whatever the clone's own refspec: a session opened on `change/<ID>` has a single-branch
    clone, where a plain `git fetch origin` never brings the ticket branches that say a dependency is merged."""
    if git("remote", "get-url", "origin").returncode == 0:
        git("fetch", "-q", "origin")
        git("fetch", "-q", "origin", *(f"+refs/heads/{b}/*:refs/remotes/origin/{b}/*" for b in ("change", "ticket", "pilot-claim")))


def git_out(*args, env=None, check=False):
    return git(*args, env=env, check=check).stdout.strip()


def git_identity():
    """An author for a commit PILOT makes, only when the project has none configured."""
    if git_out("config", "user.email"):
        return {}
    return {"GIT_AUTHOR_NAME": "pilot", "GIT_AUTHOR_EMAIL": "pilot@localhost", "GIT_COMMITTER_NAME": "pilot", "GIT_COMMITTER_EMAIL": "pilot@localhost"}


def step_following(record, steps, i):
    """The index of the step after `i` (an alternative the executant does not take is skipped; so is a human-optional step that only a
    `blocked` result opens, and a step with `jump_only`, which only a `reject` jump reaches)."""
    def following(i):
        j = i + 1
        if j + 1 < len(steps) and steps[j + 1].get("alt_of") == steps[j]["id"]:  # entering alternatives: one runs
            return j + 1 if record["data"].get("executant") == "human" else j
        if j < len(steps) and steps[j].get("alt_of") == steps[i]["id"]:  # leaving the first alternative: skip the other
            return j + 1
        return j
    target = following(i)
    while target < len(steps) and (steps[target].get("jump_only") or steps[target]["kind"] == "human-optional" and steps[target].get("open_if") == "blocked"):
        target = following(target)
    return target


def trim_problems(problems, most=5, width=120):
    """The last problems an escalation shows the human: at most `most`, each cut to `width` characters."""
    return [p if len(p) <= width else p[:width - 1] + "…" for p in (str(x).strip() for x in (problems or [])) if p][:most]
