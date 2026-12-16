"""Run a command against a snapshot of a repo, locally or in a Daytona sandbox.

The world uses this for CI. Code always arrives as a tarball (``git archive``
of one commit), so both backends see exactly the committed tree.
"""

from __future__ import annotations

import io
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

WORKDIR = "/root/src"
SANDBOX_TTL_S = 1800  # Daytona deletes the sandbox after this even if we never do


@dataclass
class Result:
    ok: bool
    exit_code: int | None
    output: str


class LocalRunner:
    name = "local"

    def run(self, tarball: bytes, command: str, timeout: float) -> Result:
        with tempfile.TemporaryDirectory(prefix="world-run-") as tmp:
            with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:*") as tf:
                tf.extractall(tmp, filter="data")
            try:
                p = subprocess.run(command, shell=True, cwd=tmp, capture_output=True, text=True,
                                   timeout=timeout)
            except subprocess.TimeoutExpired as e:
                return Result(False, None, f"timed out after {timeout:.0f}s\n{e.stdout or ''}")
            return Result(p.returncode == 0, p.returncode, p.stdout + p.stderr)


class DaytonaRunner:
    """One fresh sandbox per run, deleted afterwards. Reads DAYTONA_API_KEY from the environment."""

    name = "daytona"

    def __init__(self, image: str | None = None, labels: dict[str, str] | None = None):
        from daytona import Daytona

        self.client = Daytona()
        self.image = image
        self.labels = {"app": "world", **(labels or {})}

    def run(self, tarball: bytes, command: str, timeout: float) -> Result:
        sandbox = self.client.v2.create(
            self.image,
            labels=self.labels,
            lifecycle_policy={"timeout_seconds": SANDBOX_TTL_S, "on_timeout": "delete"},
            wait_seconds=120,
        )
        try:
            if sandbox.state != "started":
                sandbox.wait()
            sandbox.fs.write_bytes("/root/src.tar", tarball)
            prep = sandbox.exec(f"mkdir -p {WORKDIR} && tar -xf /root/src.tar -C {WORKDIR}", timeout=120)
            if prep.exit_code != 0:
                return Result(False, prep.exit_code, f"could not unpack the repo:\n{prep.output}")
            r = sandbox.exec(command, cwd=WORKDIR, timeout=timeout)
            return Result(r.exit_code == 0, r.exit_code, r.output or "")
        finally:
            sandbox.delete()


def make_runner(mode: str):
    if mode == "local":
        return LocalRunner()
    if mode == "daytona":
        return DaytonaRunner(labels={"purpose": "ci"})
    raise ValueError(f"unknown sandbox mode {mode!r}")


def git_archive(git_dir: Path, sha: str) -> bytes:
    return subprocess.run(["git", f"--git-dir={git_dir}", "archive", "--format=tar", sha],
                          capture_output=True, check=True).stdout
