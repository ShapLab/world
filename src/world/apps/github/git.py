"""Thin wrapper over a bare git repository, using the git CLI.

All writes made by the world (merges, API file edits) take their timestamps
from the virtual clock, so history stays consistent with simulated time.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from world.core.world import iso

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SEP = "\x1f"
REC = "\x1e"


class GitError(RuntimeError):
    pass


@dataclass
class Identity:
    name: str
    email: str
    when: datetime

    def env(self, prefix: str) -> dict[str, str]:
        return {
            f"GIT_{prefix}_NAME": self.name,
            f"GIT_{prefix}_EMAIL": self.email,
            f"GIT_{prefix}_DATE": iso(self.when),
        }


def identity_env(author: Identity, committer: Identity | None = None) -> dict[str, str]:
    return {**author.env("AUTHOR"), **(committer or author).env("COMMITTER")}


class Repo:
    def __init__(self, path: Path):
        self.path = Path(path)

    @classmethod
    def init_bare(cls, path: Path, default_branch: str = "main") -> "Repo":
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "init", "--bare", "-q", "-b", default_branch, str(path)], check=True
        )
        r = cls(path)
        r.git("config", "http.receivepack", "true")
        r.git("config", "uploadpack.allowAnySHA1InWant", "true")
        return r

    # ---- plumbing --------------------------------------------------------

    def git(
        self,
        *args: str,
        env: dict[str, str] | None = None,
        input: str | bytes | None = None,
        check: bool = True,
    ) -> str:
        full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
        p = subprocess.run(
            ["git", f"--git-dir={self.path}", *args],
            env=full_env,
            input=input.encode() if isinstance(input, str) else input,
            capture_output=True,
        )
        if check and p.returncode != 0:
            raise GitError(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()}")
        return p.stdout.decode(errors="replace")

    def rev_parse(self, rev: str) -> str | None:
        out = self.git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", check=False)
        return out.strip() or None

    def refs(self) -> dict[str, str]:
        out = self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags")
        return dict(line.split(" ", 1) for line in out.splitlines() if line)

    def branches(self) -> dict[str, str]:
        return {
            ref.removeprefix("refs/heads/"): sha
            for ref, sha in self.refs().items()
            if ref.startswith("refs/heads/")
        }

    def update_ref(self, ref: str, new: str, old: str | None = None) -> None:
        args = ["update-ref", ref, new]
        if old is not None:
            args.append(old)
        self.git(*args)

    def delete_ref(self, ref: str) -> None:
        self.git("update-ref", "-d", ref)

    def merge_base(self, a: str, b: str) -> str | None:
        out = self.git("merge-base", a, b, check=False)
        return out.strip() or None

    def is_ancestor(self, a: str, b: str) -> bool:
        p = subprocess.run(
            ["git", f"--git-dir={self.path}", "merge-base", "--is-ancestor", a, b],
            capture_output=True,
        )
        return p.returncode == 0

    # ---- reading ---------------------------------------------------------

    def show_file(self, rev: str, path: str) -> bytes | None:
        p = subprocess.run(
            ["git", f"--git-dir={self.path}", "show", f"{rev}:{path}"], capture_output=True
        )
        return p.stdout if p.returncode == 0 else None

    def object_type(self, rev: str, path: str) -> str | None:
        spec = f"{rev}:{path}" if path else f"{rev}^{{tree}}"
        out = self.git("cat-file", "-t", spec, check=False).strip()
        return out or None

    def blob_sha(self, rev: str, path: str) -> str | None:
        out = self.git("rev-parse", "--verify", "--quiet", f"{rev}:{path}", check=False).strip()
        return out or None

    def ls_tree(self, rev: str, path: str = "") -> list[dict]:
        spec = f"{rev}:{path}" if path else rev
        out = self.git("ls-tree", "-l", spec)
        entries = []
        for line in out.splitlines():
            meta, name = line.split("\t", 1)
            mode, typ, sha, size = meta.split()
            entries.append(
                {
                    "name": name,
                    "path": f"{path}/{name}" if path else name,
                    "type": "dir" if typ == "tree" else "file",
                    "sha": sha,
                    "size": 0 if size == "-" else int(size),
                }
            )
        return entries

    def log(
        self,
        rev_range: str,
        *,
        path: str | None = None,
        since: str | None = None,
        until: str | None = None,
        author: str | None = None,
        skip: int = 0,
        limit: int | None = None,
        exclude: list[str] | None = None,
    ) -> list[dict]:
        fmt = SEP.join(["%H", "%P", "%an", "%ae", "%aI", "%cn", "%ce", "%cI", "%T", "%B"]) + REC
        args = ["log", f"--format={fmt}", f"--skip={skip}"]
        if limit is not None:
            args.append(f"--max-count={limit}")
        if since:
            args.append(f"--since={since}")
        if until:
            args.append(f"--until={until}")
        if author:
            args.append(f"--author={author}")
        args.append(rev_range)
        if exclude:
            args += ["--not", *exclude]
        if path:
            args += ["--", path]
        out = self.git(*args, check=False)
        commits = []
        for rec in out.split(REC):
            rec = rec.strip("\n")
            if not rec:
                continue
            sha, parents, an, ae, ad, cn, ce, cd, tree, msg = rec.split(SEP, 9)
            commits.append(
                {
                    "sha": sha,
                    "parents": parents.split() if parents else [],
                    "author": {"name": an, "email": ae, "date": ad},
                    "committer": {"name": cn, "email": ce, "date": cd},
                    "tree": tree,
                    "message": msg.rstrip("\n"),
                }
            )
        return commits

    def commit_info(self, rev: str) -> dict | None:
        sha = self.rev_parse(rev)
        if not sha:
            return None
        return self.log(sha, limit=1)[0]

    def diff_files(self, base: str, head: str, limit: int = 3000) -> list[dict]:
        """Per-file changes between two commits, shaped for GitHub's `files` arrays. Like GitHub,
        only the first ``limit`` files (3000 for a PR, 300 for a commit or a compare)."""
        numstat = self.git("diff", "--numstat", "-M", base, head)
        status = self.git("diff", "--name-status", "-M", base, head)
        stats: dict[str, tuple[int, int]] = {}
        for line in numstat.splitlines():
            add, rem, name = line.split("\t", 2)
            if "\t" in name:  # rename: "old\tnew" appears as "{old => new}" in some modes
                name = name.split("\t")[-1]
            stats[name] = (0 if add == "-" else int(add), 0 if rem == "-" else int(rem))
        files = []
        for line in status.splitlines()[:limit]:
            parts = line.split("\t")
            code, paths = parts[0], parts[1:]
            filename = paths[-1]
            add, rem = stats.get(filename, (0, 0))
            st = {"A": "added", "D": "removed", "M": "modified", "R": "renamed"}.get(
                code[0], "changed"
            )
            patch = self.git("diff", "-M", base, head, "--", *paths)
            # GitHub's patch omits the "diff --git" header lines.
            hunk_start = patch.find("\n@@")
            entry = {
                "filename": filename,
                "status": st,
                "additions": add,
                "deletions": rem,
                "changes": add + rem,
                "patch": patch[hunk_start + 1 :] if hunk_start >= 0 else "",
            }
            if st == "renamed":
                entry["previous_filename"] = paths[0]
            files.append(entry)
        return files

    # ---- writing ---------------------------------------------------------

    def merge_tree(
        self, base: str, head: str, merge_base: str | None = None
    ) -> tuple[str | None, list[str]]:
        """Three-way merge without a worktree. Returns (tree, conflicted_paths)."""
        args = ["git", f"--git-dir={self.path}", "merge-tree", "--write-tree", "--name-only"]
        if merge_base:
            args.append(f"--merge-base={merge_base}")
        p = subprocess.run([*args, base, head], capture_output=True)
        lines = p.stdout.decode().splitlines()
        if p.returncode == 0:
            return lines[0], []
        if p.returncode == 1:
            # first line is the tree, then conflicted file names until a blank line
            conflicted = []
            for line in lines[1:]:
                if not line:
                    break
                conflicted.append(line)
            return None, conflicted
        raise GitError(p.stderr.decode())

    def commit_tree(
        self, tree: str, parents: list[str], message: str, author: Identity, committer: Identity | None = None
    ) -> str:
        args = ["commit-tree", tree]
        for p in parents:
            args += ["-p", p]
        return self.git(*args, input=message, env=identity_env(author, committer)).strip()

    def write_files(
        self, parent: str | None, changes: dict[str, bytes | None]
    ) -> str:
        """Return a tree that is ``parent``'s tree with ``changes`` applied (None deletes)."""
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            if parent:
                self.git("read-tree", parent, env=env)
            else:
                self.git("read-tree", "--empty", env=env)
            for path, content in changes.items():
                if content is None:
                    self.git("update-index", "--force-remove", path, env=env)
                    continue
                blob = self.git("hash-object", "-w", "--stdin", input=content).strip()
                self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            return self.git("write-tree", env=env).strip()
