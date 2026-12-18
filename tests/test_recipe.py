"""A recipe carries what the authors wrote, not the upstream code, and imports back to the same draft."""

import subprocess

import pytest

import yaml

from tests.test_author import CONFIG
from tests.test_tasks import _draft
from world.author.draft import Draft, Invalid
from world.author.models import SeedGit
from world.author.recipe import apply_hunks, export, fetch_seed, hunks, import_recipe


def _same_draft(a: Draft, b: Draft) -> None:
    for t in a.tasks():
        pa, pb = a.path(t.id), b.path(t.id)
        assert pb.exists() == pa.exists(), t.id
        if pa.exists():
            assert yaml.safe_load(pb.read_text()) == yaml.safe_load(pa.read_text()), t.id
    for r in a.config.repos:
        for task in [None, *(t.id for t in a.config.tasks)]:
            assert b.snapshot(r.name, task=task) == a.snapshot(r.name, task=task)


def test_hunks_round_trip():
    before = "a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n"
    after = "a\nB\nc\nd\ne\nf\ng\nh\ni\nj\nk"
    hs = hunks(before, after)
    assert all(len(h["old"]) < len(before) for h in hs)
    assert apply_hunks(before, hs, "x") == after
    assert apply_hunks("", hunks("", "new\n"), "x") == "new\n"


def test_a_recipe_holds_hunks_and_imports_to_the_same_draft(tmp_path):
    d = _draft(tmp_path)
    recipe = export(d, tmp_path / "recipe")
    w003 = yaml.safe_load((recipe / "code" / "app" / "w003.yaml").read_text())
    change = w003["commits"][0]["files"][0]
    assert "content" not in change and "return abs(a) + b" in change["hunks"][0]["new"]
    back = import_recipe(recipe, tmp_path / "back")
    _same_draft(d, back)
    assert back.check()["ready_to_build"]


def test_a_seed_comes_back_from_its_upstream_with_the_authors_files(tmp_path):
    up = tmp_path / "upstream"
    (up / "backend" / "lib").mkdir(parents=True)
    (up / "backend" / "lib" / "core.py").write_text("def answer():\n    return 42\n")
    (up / "backend" / "lib" / "old.py").write_text("x = 1\n")
    (up / "frontend").mkdir()
    (up / "frontend" / "app.js").write_text("// not the seed\n")
    git = lambda *a: subprocess.run(["git", "-C", str(up), *a], check=True, capture_output=True)  # noqa: E731
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=u", "-c", "user.email=u@x", "commit", "-qm", "upstream")
    commit = git("rev-parse", "HEAD").stdout.decode().strip()

    cfg = yaml.safe_load(yaml.safe_dump(CONFIG))
    cfg["repos"][0]["seed"] = str(up / "backend")
    cfg["repos"][0]["seed_git"] = {"url": str(up), "commit": commit, "path": "backend"}
    d = Draft.create(tmp_path / "draft", cfg)
    seed = tmp_path / "draft" / "seed" / "app"
    (seed / "lib" / "old.py").unlink()  # the authors dropped a file,
    (seed / "lib" / "core.py").write_text("def answer():\n    return 43\n")  # changed one,
    (seed / "README.md").write_text("# Calcly\n")  # and added one.

    recipe = export(d, tmp_path / "recipe")
    overlay = recipe / "seed-overlay"
    assert sorted(p.relative_to(overlay).as_posix() for p in overlay.rglob("*") if p.is_file()) == [
        "app.removed", "app/README.md", "app/lib/core.py"]
    assert not (recipe / "seed").exists()

    back = import_recipe(recipe, tmp_path / "back")
    assert back.snapshot("app") == d.snapshot("app") == {
        "README.md": "# Calcly\n", "lib/core.py": "def answer():\n    return 43\n"}


def test_a_recipe_cannot_put_its_seed_outside_the_draft(tmp_path):
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    cfg = {**CONFIG, "repos": [{**CONFIG["repos"][0], "seed": str(tmp_path / "elsewhere"),
                                "seed_git": {"url": "https://example.invalid/x.git", "commit": "0" * 40}}]}
    (recipe / "world.yaml").write_text(yaml.safe_dump(cfg))
    with pytest.raises(Invalid):
        import_recipe(recipe, tmp_path / "back")
    assert not (tmp_path / "elsewhere").exists()


def test_symlinks_out_of_an_upstream_or_a_recipe_are_not_followed(tmp_path):
    outside = tmp_path / "importer-only.txt"
    outside.write_text("the importer's own file\n")
    up = tmp_path / "upstream"
    (up / "backend").mkdir(parents=True)
    (up / "backend" / "core.py").write_text("x = 1\n")
    (up / "backend" / "same.py").symlink_to("core.py")  # stays inside: copied as a file
    (up / "backend" / "leak.txt").symlink_to(outside)
    (up / "elsewhere").symlink_to(tmp_path)
    git = lambda *a: subprocess.run(["git", "-C", str(up), *a], check=True, capture_output=True)  # noqa: E731
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=u", "-c", "user.email=u@x", "commit", "-qm", "upstream")
    commit = git("rev-parse", "HEAD").stdout.decode().strip()

    fetch_seed(SeedGit(url=str(up), commit=commit, path="backend"), tmp_path / "seed")
    assert sorted(p.name for p in (tmp_path / "seed").iterdir()) == ["core.py", "same.py"]
    assert (tmp_path / "seed" / "same.py").read_text() == "x = 1\n"
    with pytest.raises(Invalid):
        fetch_seed(SeedGit(url=str(up), commit=commit, path="elsewhere"), tmp_path / "seed2")

    recipe = tmp_path / "recipe"
    recipe.mkdir()
    (recipe / "world.yaml").symlink_to(outside)
    with pytest.raises(Invalid):
        import_recipe(recipe, tmp_path / "back")
