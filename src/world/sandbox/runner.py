"""Run a command against a snapshot of a repo, locally or in a Daytona sandbox.

The world uses this for CI. Code always arrives as a tarball (``git archive``
of one commit), so both backends see exactly the committed tree.

A repo that needs more than Daytona's default image (Node, system packages,
preinstalled dependencies) commits a ``.world/Dockerfile``. Its build context is
the repo, but only the files the Dockerfile COPYs or ADDs are sent, and the
image is named after their hash: it is built the first time and reused until
the Dockerfile or one of those files changes. Locally the Dockerfile is ignored:
the machine is the image.
"""

from __future__ import annotations

import fnmatch
import hashlib
import io
import json
import os
import shlex
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

WORKDIR = "/root/src"
DOCKERFILE = ".world/Dockerfile"
IMAGE_BUILD_TIMEOUT_S = 1800
SANDBOX_TTL_S = 1800  # Daytona deletes the sandbox after this even if we never do


@dataclass
class Result:
    ok: bool
    exit_code: int | None
    output: str


class LocalRunner:
    name = "local"

    def run(self, tarball: bytes, command: str, timeout: float, env: dict[str, str] | None = None) -> Result:
        with tempfile.TemporaryDirectory(prefix="world-run-") as tmp:
            with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:*") as tf:
                tf.extractall(tmp, filter="data")
            try:
                p = subprocess.run(command, shell=True, cwd=tmp, capture_output=True, text=True,
                                   timeout=timeout, env={**os.environ, **(env or {})})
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
        self._ready: set[str] = set()

    def image_for(self, tarball: bytes) -> str | None:
        """The image to run this tree in: built from its .world/Dockerfile, else the default."""
        ctx = image_context(tarball)
        if ctx is None:
            return self.image
        name, archive = ctx
        if name in self._ready:
            return name
        from daytona.v2.errors import NotFoundError

        images = self.client.v2.images
        try:
            image = images.get(name, wait="ready", timeout=IMAGE_BUILD_TIMEOUT_S)  # waits if mid-build
        except NotFoundError:
            built = images.build_from_context(archive, dockerfile=DOCKERFILE, name=name, timeout=0)
            image = images.get(built.id, wait="ready", timeout=IMAGE_BUILD_TIMEOUT_S)
        if image.status != "ready":
            raise RuntimeError(f"CI image {name} from {DOCKERFILE} did not build (status {image.status})")
        self._ready.add(name)
        return name

    def run(self, tarball: bytes, command: str, timeout: float, env: dict[str, str] | None = None) -> Result:
        sandbox = self.client.v2.create(
            self.image_for(tarball),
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
            r = sandbox.exec(command, cwd=WORKDIR, env=env or None, timeout=timeout)
            return Result(r.exit_code == 0, r.exit_code, r.output or "")
        finally:
            sandbox.delete()


def make_runner(mode: str):
    if mode == "local":
        return LocalRunner()
    if mode == "daytona":
        return DaytonaRunner(labels={"purpose": "ci"})
    raise ValueError(f"unknown sandbox mode {mode!r}")


CHANGED_FILES_MAX = 2000  # past this, "everything changed": run the whole suite


def changed_env(git_dir: Path, sha: str, base: str | None) -> dict[str, str]:
    """``WORLD_CHANGED_FILES``: the paths ``sha`` changes since ``base`` (a commit, or None for
    its first parent), one per line, for test commands that run only what a change affects.
    Unset when there's nothing to compare with (a root commit) or too much changed."""

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", f"--git-dir={git_dir}", *args], capture_output=True, text=True)

    if base is None:
        parent = git("rev-parse", "-q", "--verify", f"{sha}^")
        if parent.returncode != 0:
            return {}
        base = parent.stdout.strip()
    else:
        mb = git("merge-base", base, sha)
        if mb.returncode != 0:
            return {}
        base = mb.stdout.strip()
    diff = git("diff", "--name-only", "--no-renames", base, sha)
    files = [f for f in diff.stdout.splitlines() if f]
    if diff.returncode != 0 or len(files) > CHANGED_FILES_MAX:
        return {}
    return {"WORLD_CHANGED_FILES": "\n".join(files)}


def git_archive(git_dir: Path, sha: str) -> bytes:
    return subprocess.run(["git", f"--git-dir={git_dir}", "archive", "--format=tar", sha],
                          capture_output=True, check=True).stdout


def image_context(tarball: bytes) -> tuple[str, bytes] | None:
    """For a tree with a .world/Dockerfile: (image name, build context archive), else None.

    The context holds the Dockerfile and the files its COPY and ADD lines name, so the
    name (a hash of exactly those bytes) changes only when they do.
    """
    with tarfile.open(fileobj=io.BytesIO(tarball)) as tf:
        members = {m.name.removeprefix("./"): m for m in tf.getmembers()}
        if DOCKERFILE not in members:
            return None
        dockerfile = tf.extractfile(members[DOCKERFILE]).read()
        wanted = copied_paths(dockerfile.decode())
        picked = sorted(n for n, m in members.items()
                        if m.isfile() and (n == DOCKERFILE or any(_under(n, w) for w in wanted)))
        missing = [w for w in wanted if not any(_under(n, w) for n in picked)]
        if missing:
            raise ValueError(f"{DOCKERFILE} copies files the repo doesn't have: {', '.join(missing)}")
        h, out = hashlib.sha256(), io.BytesIO()
        with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as ctx:
            for n in picked:
                data = tf.extractfile(members[n]).read()
                h.update(n.encode() + b"\0" + data + b"\0")
                info = tarfile.TarInfo(n)
                info.size, info.mode, info.mtime = len(data), members[n].mode, 0
                ctx.addfile(info, io.BytesIO(data))
    return f"world-ci-{h.hexdigest()[:16]}", out.getvalue()


def copied_paths(dockerfile: str) -> list[str]:
    """Repo paths a Dockerfile's COPY/ADD lines read (not --from= stages, not URLs)."""
    text = dockerfile.replace("\\\n", " ")
    paths: list[str] = []
    for line in text.splitlines():
        words = line.strip().split(None, 1)
        if len(words) < 2 or words[0].upper() not in ("COPY", "ADD"):
            continue
        flags, rest = [], words[1].strip()
        while rest.startswith("--"):  # --chown=, --chmod=, --link, --from=... come before the sources
            flag, *more = rest.split(None, 1)
            flags.append(flag)
            rest = more[0].strip() if more else ""
        if any(f.startswith("--from") for f in flags):
            continue
        args = json.loads(rest) if rest.startswith("[") else shlex.split(rest)
        sources = args[:-1]
        for src in sources:
            if "://" in src or src.startswith("<<"):  # URLs and heredocs aren't repo files
                continue
            src = src.removeprefix("./").rstrip("/")
            paths.append("" if src in ("", ".") else src)
    return list(dict.fromkeys(paths))


def _under(name: str, path: str) -> bool:
    """Whether repo file ``name`` is ``path``, inside it, or inside what its wildcards match
    (Docker's matching: ``*``, ``?`` and ``[...]`` never cross a ``/``)."""
    if path == "":
        return True
    if not any(c in path for c in "*?["):
        return name == path or name.startswith(path + "/")
    pattern, parts = path.split("/"), name.split("/")
    return len(parts) >= len(pattern) and all(fnmatch.fnmatchcase(p, q) for p, q in zip(parts, pattern))
