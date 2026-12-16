"""Git smart-HTTP for world repos, by running ``git http-backend`` as CGI.

    git clone http://localhost:8787/git/acme/web.git

Any credentials are accepted; the Basic-auth username (or the token, when
it looks like ``world_<login>``) names who pushed. After a push the service
gets the before/after refs and emits events, syncs PRs and starts CI.
"""

from __future__ import annotations

import base64
import os
import subprocess

from world.apps.github.git import Repo
from world.apps.github.service import GitHub, NotFound

GIT_EXEC = subprocess.run(["git", "--exec-path"], capture_output=True, text=True).stdout.strip()
HTTP_BACKEND = os.path.join(GIT_EXEC, "git-http-backend")


def pusher_from_auth(header: str | None, default: str) -> str:
    if not header or not header.lower().startswith("basic "):
        return default
    try:
        user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return default
    for cand in (pw, user):
        if cand.startswith("world_"):
            return cand.removeprefix("world_")
    if user and user not in ("x-access-token", "git", "oauth2", "token"):
        return user
    return default


def handle(gh: GitHub, owner: str, name: str, subpath: str, method: str, query: str,
           headers: dict[str, str], body: bytes) -> tuple[int, dict[str, str], bytes]:
    try:
        repo = gh.repo_row(owner, name.removesuffix(".git"))
    except NotFound:
        return 404, {"Content-Type": "text/plain"}, b"repository not found\n"
    g: Repo = gh.git(repo)
    is_push = subpath == "git-receive-pack" and method == "POST"
    pusher = pusher_from_auth(headers.get("authorization"), gh.world.agent_login)
    env = {
        **os.environ,
        "GIT_PROJECT_ROOT": str(g.path.parent),
        "GIT_HTTP_EXPORT_ALL": "1",
        "PATH_INFO": f"/{g.path.name}/{subpath}",
        "REQUEST_METHOD": method,
        "QUERY_STRING": query,
        "CONTENT_TYPE": headers.get("content-type", ""),
        "REMOTE_USER": pusher,
        "REMOTE_ADDR": "127.0.0.1",
    }
    if headers.get("content-encoding"):
        env["HTTP_CONTENT_ENCODING"] = headers["content-encoding"]
    if headers.get("git-protocol"):
        env["GIT_PROTOCOL"] = headers["git-protocol"]
    env["CONTENT_LENGTH"] = str(len(body))

    if is_push:
        # Hold the world lock across the push so refs can't move under us.
        with gh.world.tx():
            before = g.refs()
            status, hdrs, out = _cgi(env, body)
            after = g.refs()
        if before != after:
            identity = gh.user_row(pusher)
            gh.record_push(repo, before, after, identity["login"] if identity else pusher)
        return status, hdrs, out
    return _cgi(env, body)


def _cgi(env: dict[str, str], body: bytes) -> tuple[int, dict[str, str], bytes]:
    p = subprocess.run([HTTP_BACKEND], input=body, env=env, capture_output=True)
    raw = p.stdout
    sep = raw.find(b"\r\n\r\n")
    head, out = (raw[:sep], raw[sep + 4 :]) if sep >= 0 else (raw, b"")
    status, hdrs = 200, {}
    for line in head.decode(errors="replace").split("\r\n"):
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        if k.lower() == "status":
            status = int(v.strip().split()[0])
        else:
            hdrs[k.strip()] = v.strip()
    return status, hdrs, out
