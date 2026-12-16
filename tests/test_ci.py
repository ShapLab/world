import os

import pytest

from world.apps.github.ci import CI
from world.config import load_dotenv
from world.core.tools import Toolbox

load_dotenv()
MODES = ["local", pytest.param("daytona", marks=pytest.mark.skipif(
    not os.environ.get("DAYTONA_API_KEY"), reason="needs DAYTONA_API_KEY"))]


@pytest.mark.parametrize("mode", MODES)
def test_ci_reports_pass_and_fail(tandem, mode):
    box = Toolbox(tandem)
    ci = CI(mode, background=False).attach(box.github)
    gh = box.github
    repo = gh.repo_row("tandem", "web")
    main = gh.resolve(repo, "main")

    def pr_with(branch, path, content):
        gh.create_ref(repo, "glicko-bot", f"refs/heads/{branch}", main)
        gh.put_file(repo, "glicko-bot", path=path, content=content.encode(), message=f"{branch}", branch=branch)
        pr = gh.open_pull(repo, "glicko-bot", head=branch, base="main", title=branch)
        ci.wait()
        [run] = gh.list_check_runs(repo, pr["head"]["sha"])
        return run

    good = pr_with("good", "tests/test_extra.py", "def test_ok():\n    assert 1 + 1 == 2\n")
    assert good["conclusion"] == "success", good["output"]
    assert "27 passed" in good["output"]["summary"]

    bad = pr_with("bad", "tests/test_extra.py", "def test_nope():\n    assert 1 + 1 == 3\n")
    assert bad["conclusion"] == "failure"
    assert "1 failed" in bad["output"]["summary"]
    assert "assert (1 + 1) == 3" in bad["output"]["text"]


def test_custom_ci_command(tandem):
    box = Toolbox(tandem)
    gh = box.github
    ci = CI("local").attach(gh)
    repo = gh.repo_row("tandem", "web")
    gh.put_file(repo, "sam", path=".world/ci", content=b"echo custom-ci-ran && exit 3", message="custom ci")
    [run] = gh.list_check_runs(repo, "main")
    assert run["conclusion"] == "failure" and "custom-ci-ran" in run["output"]["text"]
    ci.wait()
