"""Large and non-Python seeds: CI images, changed files, outlines, publishing and test discovery."""

import io
import json
import subprocess
import tarfile

from world.apps.github.ci import CI
from world.author.draft import run_tests
from world.author.outline import outline
from world.core.tools import Toolbox
from world.publish import UNPUBLISHED, collect
from world.sandbox.runner import changed_env, copied_paths, image_context


def _tar(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tf:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return out.getvalue()


def test_copied_paths_reads_copy_and_add_sources():
    df = ("FROM node:24\nCOPY package.json package-lock.json /deps/\nADD [\"./tools/\", \"/opt/tools\"]\n"
          "COPY --from=build /out /out\nCOPY --chown=1:1 \\\n    scripts/setup.sh /s.sh\nRUN npm ci\n")
    assert copied_paths(df) == ["package.json", "package-lock.json", "tools", "scripts/setup.sh"]
    assert copied_paths("FROM x\nCOPY . /src\n") == [""]


def test_ci_image_is_named_by_what_the_dockerfile_copies():
    repo = {".world/Dockerfile": "FROM node:24\nCOPY package-lock.json /deps/\n",
            "package-lock.json": "{\"v\": 1}", "src/app.ts": "export const a = 1\n"}
    name, ctx = image_context(_tar(repo))
    with tarfile.open(fileobj=io.BytesIO(ctx)) as tf:
        assert sorted(tf.getnames()) == [".world/Dockerfile", "package-lock.json"]  # not src/
    assert image_context(_tar({**repo, "src/app.ts": "export const a = 2\n"}))[0] == name
    assert image_context(_tar({**repo, "package-lock.json": "{\"v\": 2}"}))[0] != name
    assert image_context(_tar({"src/app.ts": "x"})) is None


def test_ci_tells_the_command_what_changed(tandem):
    gh = Toolbox(tandem).github
    ci = CI("local").attach(gh)
    repo = gh.repo_row("tandem", "web")
    ci_cmd = b'printf "%s" "${WORLD_CHANGED_FILES-ALL}" | tr "\\n" "," ; exit 1'
    gh.put_file(repo, "sam", path=".world/ci", content=ci_cmd, message="ci prints changes")
    [run] = gh.list_check_runs(repo, "main")
    assert run["output"]["text"].strip() == ".world/ci"

    main = gh.resolve(repo, "main")
    gh.create_ref(repo, "sam", "refs/heads/two", main)
    gh.put_file(repo, "sam", path="a.txt", content=b"a", message="a", branch="two")
    gh.put_file(repo, "sam", path="b.txt", content=b"b", message="b", branch="two")
    pr = gh.open_pull(repo, "sam", head="two", base="main", title="two")
    ci.wait()
    [run] = gh.list_check_runs(repo, pr["head"]["sha"])
    assert run["output"]["text"].strip() == "a.txt,b.txt"  # the whole branch, not just the last commit


def test_ci_on_main_sees_every_commit_a_merge_brings_in(tandem):
    gh = Toolbox(tandem).github
    ci = CI("local").attach(gh)
    repo = gh.repo_row("tandem", "web")
    ci_cmd = b'printf "%s" "${WORLD_CHANGED_FILES-ALL}" | tr "\\n" "," ; exit 1'
    gh.put_file(repo, "sam", path=".world/ci", content=ci_cmd, message="ci prints changes")
    gh.create_ref(repo, "sam", "refs/heads/two", gh.resolve(repo, "main"))
    gh.put_file(repo, "sam", path="a.txt", content=b"a", message="a", branch="two")
    gh.put_file(repo, "sam", path="b.txt", content=b"b", message="b", branch="two")
    pr = gh.open_pull(repo, "sam", head="two", base="main", title="two")
    gh.put_file(repo, "sam", path="c.txt", content=b"c", message="c")  # main moves, so the rebase makes new commits
    gh.merge_pull(repo, pr["number"], "sam", merge_method="rebase")
    ci.wait()
    [run] = gh.list_check_runs(repo, "main")
    assert run["output"]["text"].strip() == "a.txt,b.txt"  # both rebased commits, not just the tip


def test_changed_env_is_empty_for_a_root_commit(tmp_path):
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True,  # noqa: E731
                                    text=True).stdout.strip()
    git("init", "-q")
    (tmp_path / "x").write_text("1")
    git("add", "."), git("-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "root")
    root = git("rev-parse", "HEAD")
    assert changed_env(tmp_path / ".git", root, None) == {}
    (tmp_path / "y").write_text("2")
    git("add", "."), git("-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "two")
    assert changed_env(tmp_path / ".git", git("rev-parse", "HEAD"), None) == {"WORLD_CHANGED_FILES": "y"}


def test_outline_reads_typescript_and_summarises_outside_the_focus():
    files = {
        "src/kms/keys.ts": "export class KeyStore {}\nexport async function rotateKey(id: string, at: Date) {}\n"
                           "export const wrap = (key: Buffer) => key\nexport type KeyId = string\nfunction hidden() {}\n",
        "src/kms/keys.test.ts": "describe('k', () => {\n  it('a', () => {})\n  test.each([1])('b', () => {})\n})\n",
        "src/billing/plans.ts": "export const plans = []\n",
        "src/billing/invoices.ts": "export const invoices = []\n",
    }
    o = outline(files, focus=["src/kms"])
    assert "  class KeyStore" in o and "  function rotateKey(id: string, at: Date)" in o
    assert "  const wrap(key: Buffer)" in o and "  type KeyId" in o and "hidden" not in o
    assert "src/kms/keys.test.ts: 2 tests" in o
    assert "src/billing/plans.ts" not in o and "src/billing/: 2 files" in o


def test_run_tests_finds_tests_next_to_the_code(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("export const a = 1\n")
    assert run_tests(tmp_path, "exit 1") == (True, "no tests yet")
    (tmp_path / "src" / "a.test.ts").write_text("it('a', () => {})\n")
    ok, out = run_tests(tmp_path, 'echo "changed=$WORLD_CHANGED_FILES"; exit 1', ["src/a.ts", "src/a.test.ts"])
    assert not ok and "changed=src/a.ts\nsrc/a.test.ts" in out


def test_a_large_repo_publishes_only_the_files_its_history_changed(tandem, monkeypatch):
    import world.publish as publish

    full = collect(tandem)
    trees = {k for k in full if k.startswith("/github/tandem/web/tree?path=") and k != "/github/tandem/web/tree?path="}
    files = {k for k in trees if json.loads(full[k])["type"] == "file"}
    monkeypatch.setattr(publish, "PUBLISH_ALL_FILES_UP_TO", 1)
    small = collect(tandem)
    assert set(small) == set(full)  # every page still answers
    stubs = {k for k in files if small[k] == UNPUBLISHED}
    kept = files - stubs
    assert stubs and kept and all(small[k] == full[k] for k in kept)


def test_commit_file_lists_stop_at_githubs_limit(tandem):
    gh = Toolbox(tandem).github
    repo = gh.repo_row("tandem", "web")
    g = gh.git(repo)
    head = gh.resolve(repo, "main")
    root = g.git("rev-list", "--max-parents=0", head).strip()
    assert len(g.diff_files("4b825dc642cb6eb9a060e54bf8d69288fbee4904", root, limit=2)) == 2



def test_hidden_tests_can_be_in_any_framework():
    from world.author.draft import TEST_DEFINITION

    for text in ("def test_x():\n    pass", "test(\"a\", () => {})", "  it.each([1])(\"b\", () => {})",
                 "func TestX(t *testing.T) {}", "#[test]\nfn x() {}"):
        assert TEST_DEFINITION.search(text), text
    assert not TEST_DEFINITION.search("export const latest = 1\n")


def test_code_task_schema_shows_edits():
    from world.author.guide import _milestone_schema

    fc = _milestone_schema()["$defs"]["FileChange"]
    assert "edits" in fc["properties"] and fc["required"] == ["path"]
