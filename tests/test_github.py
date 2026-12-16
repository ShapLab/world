import base64
import subprocess

import httpx

from world.apps.github.service import GitHub
from world.core.diff import diff
from world.core.tools import Toolbox


def run(box: Toolbox, slug: str, actor: str = "glicko-bot", **args) -> dict:
    out = box.execute(slug, args, actor)
    assert out["successful"], out["error"]
    return out["data"]


# ---- the built history -------------------------------------------------------


def test_history_is_backdated_and_attributed(tandem):
    gh = GitHub(tandem)
    repo = gh.repo_row("tandem", "web")
    log = gh.git(repo).log("main")
    assert log[-1]["author"] == {"name": "Sam Okafor", "email": "sam@tandem.dev",
                                 "date": "2026-08-03T10:12:00Z"}
    assert {c["author"]["name"] for c in log} == {"Sam Okafor", "Priya Raman", "Marco Lindqvist"}
    assert tandem.now_iso() == "2026-10-12T07:00:00Z"


def test_history_github_state(tandem):
    box = Toolbox(tandem)
    issues = run(box, "GITHUB_LIST_REPOSITORY_ISSUES", owner="tandem", repo="web", state="all")["issues"]
    by_num = {i["number"]: i for i in issues}
    assert by_num[4]["title"] == "Invite teammates by email"
    assert by_num[4]["state"] == "closed"  # closed by "Closes #4" in PR #5
    assert by_num[2]["state"] == "open"
    pr = run(box, "GITHUB_GET_A_PULL_REQUEST", owner="tandem", repo="web", pull_number=3)
    assert pr["merged"] and pr["merged_by"]["login"] == "marco"
    reviews = run(box, "GITHUB_LIST_REVIEWS_FOR_A_PULL_REQUEST", owner="tandem", repo="web",
                  pull_number=3)["reviews"]
    assert [r["state"] for r in reviews] == ["CHANGES_REQUESTED", "APPROVED"]
    commits = run(box, "GITHUB_LIST_COMMITS_ON_A_PULL_REQUEST", owner="tandem", repo="web",
                  pull_number=3)["commits"]
    assert [c["commit"]["message"] for c in commits] == [
        "Add teams and memberships", "Show your teams on /app", "Don't allow removing the team owner"]
    # History never reaches the agent: everything built is already delivered.
    assert tandem.events(undelivered_only=True) == []


def test_content_and_compare(tandem):
    box = Toolbox(tandem)
    f = run(box, "GITHUB_GET_REPOSITORY_CONTENT", owner="tandem", repo="web", path="tandem/web.py")
    assert "def login_redirect" in base64.b64decode(f["content"]).decode()
    root = run(box, "GITHUB_GET_REPOSITORY_CONTENT", owner="tandem", repo="web", path="")["entries"]
    assert {"tandem", "tests", "README.md"} <= {e["name"] for e in root}
    cmp = run(box, "GITHUB_COMPARE_TWO_COMMITS", owner="tandem", repo="web",
              basehead="main~1...main")
    assert cmp["status"] == "ahead" and cmp["ahead_by"] == 3
    assert [f["filename"] for f in cmp["files"]] == ["tandem/web.py", "tests/test_web.py"]
    commits = run(box, "GITHUB_LIST_COMMITS", owner="tandem", repo="web", path="tandem/invites.py")
    assert len(commits["commits"]) == 1


def test_tool_errors_are_reported_not_raised(tandem):
    box = Toolbox(tandem)
    assert box.execute("GITHUB_NOPE", {}, "x")["error"] == "Tool GITHUB_NOPE not found"
    out = box.execute("GITHUB_GET_A_PULL_REQUEST", {"owner": "tandem", "repo": "web"}, "x")
    assert not out["successful"] and "pull_number" in out["error"]
    out = box.execute("GITHUB_GET_A_PULL_REQUEST", {"owner": "tandem", "repo": "web", "pull_number": 99}, "x")
    assert out["error"].startswith("404")
    assert tandem.query_one("SELECT count(*) AS n FROM tool_calls")["n"] == 3


# ---- API-only changes ----------------------------------------------------------


def test_branch_file_pr_merge_via_api(tandem, tandem_base):
    box = Toolbox(tandem)
    main = run(box, "GITHUB_LIST_BRANCHES", owner="tandem", repo="web")["branches"][0]["commit"]["sha"]
    run(box, "GITHUB_CREATE_A_REFERENCE", owner="tandem", repo="web", ref="refs/heads/fix-x", sha=main)
    run(box, "GITHUB_CREATE_OR_UPDATE_FILE_CONTENTS", owner="tandem", repo="web", path="NOTES.md",
        content="hello\n", message="Add notes", branch="fix-x")
    pr = run(box, "GITHUB_CREATE_A_PULL_REQUEST", owner="tandem", repo="web", head="fix-x", base="main",
             title="Add notes", body="Closes #2")
    assert pr["number"] == 8 and pr["mergeable"] and pr["changed_files"] == 1
    # The author can't approve their own PR; a teammate can.
    assert not box.execute("GITHUB_CREATE_A_REVIEW_FOR_A_PULL_REQUEST",
                           {"owner": "tandem", "repo": "web", "pull_number": 8, "event": "APPROVE"},
                           "glicko-bot")["successful"]
    run(box, "GITHUB_CREATE_A_REVIEW_FOR_A_PULL_REQUEST", actor="sam", owner="tandem", repo="web",
        pull_number=8, event="APPROVE", body="ok")
    merged = run(box, "GITHUB_MERGE_A_PULL_REQUEST", actor="sam", owner="tandem", repo="web",
                 pull_number=8, merge_method="squash")
    assert merged["merged"]
    issue2 = run(box, "GITHUB_GET_AN_ISSUE", owner="tandem", repo="web", issue_number=2)
    assert issue2["state"] == "closed" and issue2["closed_by"]["login"] == "sam"
    head = GitHub(tandem).git(GitHub(tandem).repo_row("tandem", "web")).commit_info("main")
    assert head["message"].startswith("Add notes (#8)") and len(head["parents"]) == 1
    # The base world is untouched; the diff sees the run's changes.
    d = diff(tandem_base, tandem)
    assert "refs/heads/main" in d["refs"]["tandem/web"]
    assert len(d["tables"]["gh_pulls"]["added"]) == 1
    slugs = [e["trigger_slug"] for e in tandem.events(undelivered_only=True)]
    assert "GITHUB_PULL_REQUEST_CREATED" in slugs and "GITHUB_ISSUE_STATE_CHANGED_TRIGGER" in slugs


def test_conflicting_pr_is_not_mergeable(tandem):
    box = Toolbox(tandem)
    main = GitHub(tandem).resolve(GitHub(tandem).repo_row("tandem", "web"), "main")
    for b in ("a", "b"):
        run(box, "GITHUB_CREATE_A_REFERENCE", owner="tandem", repo="web", ref=f"refs/heads/{b}", sha=main)
        run(box, "GITHUB_CREATE_OR_UPDATE_FILE_CONTENTS", owner="tandem", repo="web", path="README.md",
            content=f"# {b}\n", message=b, branch=b)
        run(box, "GITHUB_CREATE_A_PULL_REQUEST", owner="tandem", repo="web", head=b, base="main", title=b)
    run(box, "GITHUB_MERGE_A_PULL_REQUEST", owner="tandem", repo="web", pull_number=8)
    pr = run(box, "GITHUB_GET_A_PULL_REQUEST", owner="tandem", repo="web", pull_number=9)
    assert pr["mergeable"] is False and pr["conflicting_files"] == ["README.md"]
    out = box.execute("GITHUB_MERGE_A_PULL_REQUEST", {"owner": "tandem", "repo": "web", "pull_number": 9}, "x")
    assert not out["successful"] and "conflicts" in out["error"]


# ---- over HTTP: git clone/push, Composio endpoint, CI ---------------------------


def git(cwd, *args):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_agent_loop_over_http(server, tmp_path):
    base, app = server
    world = app.state.world
    exe = lambda slug, actor=None, **a: httpx.post(  # noqa: E731
        f"{base}/api/v3.1/tools/execute/{slug}", json={"arguments": a},
        headers={"x-world-actor": actor} if actor else {}, timeout=60).json()

    tools = httpx.get(f"{base}/api/v3/tools", params={"toolkit_slug": "github"}).json()
    assert tools["total_items"] >= 20

    # Clone over smart HTTP, fix the planted bug, push a branch as the agent.
    repo = tmp_path / "web"
    git(tmp_path, "clone", "-q", f"http://x-access-token:world_glicko-bot@127.0.0.1:{base.rsplit(':', 1)[1]}"
                               "/git/tandem/web.git", str(repo))
    git(repo, "checkout", "-q", "-b", "glicko/keep-invite-on-sign-in")
    web = repo / "tandem" / "web.py"
    web.write_text(web.read_text().replace(
        'return redirect("/login?" + urlencode({"next": req.path}))',
        'next_path = req.path + ("?" + urlencode(req.query) if req.query else "")\n'
        '        return redirect("/login?" + urlencode({"next": next_path}))'))
    git(repo, "-c", "user.name=glicko-bot", "-c", "user.email=glicko-bot@bots.world",
        "commit", "-qam", "Keep the invite code through sign-in")
    git(repo, "push", "-q", "origin", "HEAD")

    pr = exe("GITHUB_CREATE_A_PULL_REQUEST", owner="tandem", repo="web", base="main",
             head="glicko/keep-invite-on-sign-in", title="Keep invite code through sign-in")
    assert pr["successful"], pr["error"]
    number = pr["data"]["number"]
    assert pr["data"]["user"]["login"] == "glicko-bot"

    app.state.ci.wait()
    checks = exe("GITHUB_LIST_CHECK_RUNS_FOR_A_REF", owner="tandem", repo="web",
                 ref="glicko/keep-invite-on-sign-in")["data"]
    assert checks["total_count"] == 1
    assert checks["check_runs"][0]["conclusion"] == "success", checks["check_runs"][0]["output"]

    review = exe("GITHUB_CREATE_A_REVIEW_FOR_A_PULL_REQUEST", actor="marco", owner="tandem", repo="web",
                 pull_number=number, event="APPROVE", body="nice catch")
    assert review["successful"]
    merged = exe("GITHUB_MERGE_A_PULL_REQUEST", actor="marco", owner="tandem", repo="web", pull_number=number)
    assert merged["successful"], merged["error"]

    events = httpx.get(f"{base}/world/events").json()["events"]
    new = [e for e in events if e["delivered_at"] is None]
    pushed = [e for e in new if e["trigger_slug"] == "GITHUB_COMMIT_EVENT"]
    assert pushed[0]["actor"] == "glicko-bot" and pushed[0]["payload"]["author"] == "glicko-bot"
    assert {e["trigger_slug"] for e in new} >= {
        "GITHUB_BRANCH_CREATED_TRIGGER", "GITHUB_PULL_REQUEST_CREATED", "GITHUB_CHECK_RUN_STATUS_CHANGED_TRIGGER",
        "GITHUB_PULL_REQUEST_REVIEW_SUBMITTED_TRIGGER", "GITHUB_PULL_REQUEST_EVENT"}
    actors = {c["actor"] for c in httpx.get(f"{base}/world/tool_calls").json()["tool_calls"]}
    assert actors == {"glicko-bot", "marco"}
    assert world.now_iso() == "2026-10-12T07:00:00Z"
