"""Ship a draft as a recipe: everything the authors wrote, without the upstream code it builds on.

A recipe is the draft minus its seeds, with every code change stored as hunks against the files
before it instead of whole files. Whoever imports it fetches each seed from its upstream
(``seed_git`` in world.yaml), lays the authors' own seed files over it, and replays the hunks in
plan order. The result is byte for byte the draft that was exported, so builds match too.

    recipe/
      world.yaml skeleton.yaml scenarios/ work/ slack/
      code/<repo>/<id>.yaml        files carry ``hunks`` (or ``content`` for files new to the repo)
      seed-overlay/<repo>/...      files the authors added to or changed in the upstream seed
      seed-overlay/<repo>.removed  upstream files the seed leaves out, one per line
"""

from __future__ import annotations

import difflib
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

from world.author.draft import SEED_IGNORE, Draft, Invalid, _safe_path
from world.author.models import RepoCfg, SeedGit

CONTEXT = 3
PARTS = ("world.yaml", "skeleton.yaml", "scenarios", "work", "slack")


def _dump(data) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)


# ---- seeds ----------------------------------------------------------------------------------


def _escapes(p: Path, root: Path) -> bool:
    """Whether ``p`` is a symlink that leads outside ``root``. A recipe and its upstream may come from
    anyone, and copying through such a link would put the importer's own files into the world."""
    if not p.is_symlink():
        return False
    try:
        return not p.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):  # a symlink loop
        return True


def _inside(root: Path, *patterns: str):
    """A ``copytree`` ignore: ``patterns``, plus every symlink that leads outside ``root``."""
    skip = shutil.ignore_patterns(*patterns)

    def ignore(d: str, names: list[str]) -> set[str]:
        return set(skip(d, names)) | {n for n in names if _escapes(Path(d) / n, root)}
    return ignore


def fetch_seed(spec: SeedGit, dst: Path) -> None:
    """Upstream's ``spec.path`` at ``spec.commit`` into ``dst``, skipping what a seed skips."""
    with tempfile.TemporaryDirectory(prefix="world-seed-") as tmp:
        repo = Path(tmp) / "repo"
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)  # noqa: E731
        if spec.path:
            _safe_path(spec.path)
        repo.mkdir()
        git("init", "-q")
        git("remote", "add", "origin", spec.url)
        if spec.path:
            git("sparse-checkout", "set", spec.path)
        git("fetch", "-q", "--depth", "1", "origin", spec.commit)
        git("checkout", "-q", "FETCH_HEAD")
        src = repo / spec.path if spec.path else repo
        if not src.is_dir() or not src.resolve().is_relative_to(repo.resolve()):
            raise Invalid([f"{spec.url} at {spec.commit} has no directory {spec.path}"])
        shutil.copytree(src, dst, ignore=_inside(repo, *SEED_IGNORE))


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and not _escapes(p, root)}


def _copy_part(src: Path, dst: Path, root: Path) -> None:
    if _escapes(src, root):
        raise Invalid([f"{src.name} links outside {root}"])
    if src.is_dir():
        shutil.copytree(src, dst, ignore=_inside(root))
    elif src.exists():
        shutil.copy2(src, dst)


def _overlay(rc: RepoCfg, seed: Path, out: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="world-upstream-") as tmp:
        up = Path(tmp) / "seed"
        fetch_seed(rc.seed_git, up)
        theirs, ours = _files(up), _files(seed)
    for path, data in ours.items():
        if theirs.get(path) != data:
            (out / rc.name / path).parent.mkdir(parents=True, exist_ok=True)
            (out / rc.name / path).write_bytes(data)
    removed = sorted(set(theirs) - set(ours))
    if removed:
        (out / f"{rc.name}.removed").write_text("".join(f"{p}\n" for p in removed))


def _apply_overlay(name: str, overlay: Path, seed: Path) -> None:
    removed = overlay / f"{name}.removed"
    for line in removed.read_text().splitlines() if removed.exists() else []:
        _safe_path(line)
        (seed / line).unlink(missing_ok=True)
    src = overlay / name
    for path, data in _files(src).items() if src.is_dir() else []:
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_bytes(data)


# ---- code -----------------------------------------------------------------------------------


def hunks(before: str, after: str) -> list[dict]:
    """``after`` as changes to ``before``: each hunk replaces ``old`` (with context) at line ``at``."""
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    out = []
    for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(CONTEXT):
        i1, i2, j1, j2 = group[0][1], group[-1][2], group[0][3], group[-1][4]
        out.append({"at": i1, "old": "".join(a[i1:i2]), "new": "".join(b[j1:j2])})
    return out


def apply_hunks(before: str, hs: list[dict], where: str) -> str:
    lines = before.splitlines(keepends=True)
    for h in sorted(hs, key=lambda h: h["at"], reverse=True):
        old = h["old"].splitlines(keepends=True)
        if lines[h["at"]:h["at"] + len(old)] != old:
            raise Invalid([f"{where}: a hunk at line {h['at'] + 1} does not match"])
        lines[h["at"]:h["at"] + len(old)] = h["new"].splitlines(keepends=True)
    return "".join(lines)


def _code_items(d: Draft):
    for rc in d.config.repos:
        wp = d.work(rc.name)
        for item in d.ordered(wp) if wp else []:
            p = d.path(f"code:{rc.name}:{item.id}")
            if p.exists():
                yield rc.name, item.id, p


def _replay(files: dict[str, str], m: dict, convert) -> None:
    """Walk a milestone's commits over ``files``, letting ``convert`` rewrite each file change."""
    for c in m.get("commits") or []:
        for fc in c.get("files") or []:
            convert(fc, files)
            if fc.get("content") is None and "hunks" not in fc:
                files.pop(fc["path"], None)


# ---- export / import --------------------------------------------------------------------------


def export(d: Draft, out: Path | str) -> Path:
    """Write ``d`` as a recipe at ``out``. Every seeded repo needs ``seed_git``."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise Invalid([f"{out} is not empty"])
    out.mkdir(parents=True, exist_ok=True)
    for rc in d.config.repos:
        if rc.seed and not rc.seed_git:
            raise Invalid([f"repo {rc.name}: set seed_git (upstream url, commit, path) to export without the seed"])
    for part in PARTS:
        src = d.root / part
        if src.is_dir():
            shutil.copytree(src, out / part)
        elif src.exists():
            shutil.copy2(src, out / part)
    for rc in d.config.repos:
        if rc.seed:
            _overlay(rc, d.root / rc.seed, out / "seed-overlay")

    def to_hunks(fc: dict, files: dict[str, str]) -> None:
        if fc.get("content") is None:
            return
        before, after = files.get(fc["path"]), fc["content"]
        files[fc["path"]] = after
        if before is not None:
            fc.pop("content")
            fc["hunks"] = hunks(before, after)

    for repo, wid, p in _code_items(d):
        m = yaml.safe_load(p.read_text())
        files = dict(d.snapshot(repo, upto=wid))
        _replay(files, m, to_hunks)
        (out / "code" / repo).mkdir(parents=True, exist_ok=True)
        (out / "code" / repo / f"{wid}.yaml").write_text(_dump(m))
    return out


def import_recipe(recipe: Path | str, out: Path | str) -> Draft:
    """Rebuild the draft a recipe was exported from, fetching each seed from its upstream."""
    recipe, out = Path(recipe), Path(out)
    if out.exists() and any(out.iterdir()):
        raise Invalid([f"{out} is not empty"])
    out.mkdir(parents=True, exist_ok=True)
    for part in PARTS:
        _copy_part(recipe / part, out / part, recipe)
    d = Draft(out)
    for rc in d.config.repos:
        if rc.seed:
            # A recipe may come from anyone: keep its seed inside the draft, where export put it.
            if rc.seed != f"seed/{rc.name}" or "/" in rc.name or rc.name in ("", ".", ".."):
                raise Invalid([f"repo {rc.name}: seed must be seed/<repo>, got {rc.seed}"])
            if not rc.seed_git:
                raise Invalid([f"repo {rc.name}: the recipe has no seed_git"])
            fetch_seed(rc.seed_git, out / rc.seed)
            _apply_overlay(rc.name, recipe / "seed-overlay", out / rc.seed)
    d = Draft(out)  # fresh seed cache

    def from_hunks(fc: dict, files: dict[str, str]) -> None:
        if "hunks" in fc:
            path = fc["path"]
            if path not in files:
                raise Invalid([f"{path}: hunks for a file the repo does not have"])
            fc["content"] = apply_hunks(files[path], fc.pop("hunks"), path)
        if fc.get("content") is not None:
            files[fc["path"]] = fc["content"]

    for rc in d.config.repos:
        wp = d.work(rc.name)
        for item in d.ordered(wp) if wp else []:
            src = recipe / "code" / rc.name / f"{item.id}.yaml"
            if not src.exists():
                continue
            m = yaml.safe_load(src.read_text())
            files = dict(d.snapshot(rc.name, upto=item.id))
            _replay(files, m, from_hunks)
            d.path(f"code:{rc.name}:{item.id}").parent.mkdir(parents=True, exist_ok=True)
            d.path(f"code:{rc.name}:{item.id}").write_text(_dump(m))
    return d
