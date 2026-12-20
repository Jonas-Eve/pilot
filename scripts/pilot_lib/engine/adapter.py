"""The execution-environment adapter: who a session is, from the environment."""
import os


# How this process identifies itself. Replace or extend it for another runner (CI, another agent host): one more function in
# SESSION_ADAPTERS. Nothing outside this module may read a session's `kind`: the run machinery never branches on the mode
# (`lint_pilot.py` checks it); the session block it fills is informational and decides nothing.
def _adapter_github_actions(env):
    if env.get("GITHUB_ACTIONS") != "true":
        return None
    rid, repo = env.get("GITHUB_RUN_ID") or None, env.get("GITHUB_REPOSITORY")
    server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    return {"kind": "ci", "id": rid, "url": f"{server}/{repo}/actions/runs/{rid}" if rid and repo else None,
            "who": env.get("GITHUB_ACTOR") or None}


def _adapter_claude_code_remote(env):
    remote = env.get("CLAUDE_CODE_REMOTE_SESSION_ID") or ""
    if remote.startswith("cse_") and len(remote) > 4:
        return {"kind": "session", "id": remote, "url": "https://claude.ai/code/session_" + remote[4:], "who": None}
    return None


def _adapter_claude_code_local(env):
    if env.get("CLAUDE_CODE_SESSION_ID"):
        return {"kind": "session", "id": env["CLAUDE_CODE_SESSION_ID"], "url": None, "who": None}  # a local CLI session has no web URL
    return None


SESSION_ADAPTERS = (_adapter_github_actions, _adapter_claude_code_remote, _adapter_claude_code_local)  # the first that answers wins


def session_info(environ=None, session_id=None, session_url=None):
    """Who is running this call, from the environment alone: {kind: ci|session|unknown, id, url, who} (`who` is only known to
    some adapters; the caller completes it with the GitHub login). Explicit `session_id`/`session_url` win over the environment.
    Never reads an email, an account or an organization."""
    env = os.environ if environ is None else environ
    info = next((got for got in (adapter(env) for adapter in SESSION_ADAPTERS) if got), None) \
        or {"kind": "unknown", "id": None, "url": None, "who": None}
    if session_id or session_url:
        info["kind"] = "session" if info["kind"] == "unknown" else info["kind"]
        info["id"], info["url"] = session_id or info["id"], session_url or info["url"]
    return info
