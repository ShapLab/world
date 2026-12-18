"""World CI: runs a repo's tests on pushes and records GitHub check runs.

A repo chooses its command with a ``.world/ci`` file (one shell command).
Without one, CI installs pytest and runs it. The command gets ``WORLD_CHANGED_FILES``:
the paths the push changes (on the default branch) or the branch changes (on a PR),
one per line, so a big repo can run only the tests they affect. It is unset when
everything should run. A ``.world/Dockerfile`` sets the Daytona image (see
``world.sandbox.runner``).

Modes:
  daytona  a fresh Daytona sandbox per run (isolated; needs DAYTONA_API_KEY)
  local    a temp directory on this machine (fast, no isolation)
  off      record nothing
"""

from __future__ import annotations

import io
import tarfile
import threading

from world.apps.github.service import GitHub
from world.sandbox.runner import changed_env, git_archive, make_runner

DEFAULT_COMMANDS = {
    "local": "uv run --quiet --isolated --with pytest python -m pytest -q",
    "daytona": "pip install -q pytest >/dev/null 2>&1; python -m pytest -q",
}
CHECK_NAME = "test"
TIMEOUT_S = 600


class CI:
    def __init__(self, mode: str = "local", background: bool = False, runner=None):
        if mode not in ("local", "daytona", "off"):
            raise ValueError(f"CI mode must be local, daytona or off, not {mode!r}")
        self.mode = mode
        self.background = background
        self.runner = runner or (make_runner(mode) if mode != "off" else None)
        self._threads: list[threading.Thread] = []

    def attach(self, gh: GitHub) -> "CI":
        gh.push_hooks.append(self.on_push)
        return self

    def wait(self) -> None:
        for t in list(self._threads):
            t.join()
        self._threads.clear()

    def on_push(self, gh: GitHub, repo, ref: str, sha: str, before: str | None = None) -> None:
        if self.mode == "off" or not ref.startswith("refs/heads/"):
            return
        branch = ref.removeprefix("refs/heads/")
        has_pr = gh.world.query_one(
            "SELECT 1 FROM gh_pulls p JOIN gh_issues i ON i.id=p.issue_id"
            " WHERE p.repo_id=? AND p.head_ref=? AND i.state='open'", (repo["id"], branch),
        )
        if branch != repo["default_branch"] and not has_pr:
            return
        if gh.world.query_one(
            "SELECT 1 FROM gh_check_runs WHERE repo_id=? AND head_sha=? AND name=?", (repo["id"], sha, CHECK_NAME)
        ):
            return  # already tested this commit
        run_id = gh.start_check_run(repo, sha, CHECK_NAME)
        if self.background:
            t = threading.Thread(target=self._run, args=(gh, repo, sha, run_id, branch, before), daemon=True)
            self._threads.append(t)
            t.start()
        else:
            self._run(gh, repo, sha, run_id, branch, before)

    def _run(self, gh: GitHub, repo, sha: str, run_id: int, branch: str | None = None,
             before: str | None = None) -> None:
        git_dir = gh.git(repo).path
        tarball = git_archive(git_dir, sha)
        cmd = _custom_command(tarball) or DEFAULT_COMMANDS[self.mode]
        if branch in (None, repo["default_branch"]):
            base = before  # everything the push brought in (a rebase merge is several commits)
        else:
            base = f"refs/heads/{repo['default_branch']}"
        try:
            env = changed_env(git_dir, sha, base)
            result = self.runner.run(tarball, cmd, TIMEOUT_S, env=env)
            ok, out = result.ok, result.output
        except Exception as e:  # sandbox infra failure: report it, don't crash the world
            ok, out = False, f"CI infrastructure error ({self.mode}): {type(e).__name__}: {e}"
        tail = "\n".join(out.strip().splitlines()[-60:])
        summary = tail.splitlines()[-1] if tail else ""
        gh.complete_check_run(
            repo, run_id, "success" if ok else "failure",
            "Tests passed" if ok else "Tests failed", summary, tail,
        )


def _custom_command(tarball: bytes) -> str | None:
    with tarfile.open(fileobj=io.BytesIO(tarball)) as tf:
        try:
            f = tf.extractfile(".world/ci")
        except KeyError:
            return None
        return f.read().decode().strip() if f else None
