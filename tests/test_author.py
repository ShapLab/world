"""Authoring a tiny world task by task, the way a coding agent does over MCP."""

import asyncio
import json
import sys

import yaml

from world.author.assemble import build
from world.author.draft import Draft
from world.author.mcp import server

PY = f"{sys.executable} -m pytest -q -x -p no:cacheprovider"

CONFIG = {
    "name": "calc",
    "company": {"name": "Calcly", "description": "A tiny calculator startup.", "timezone": "UTC"},
    "team": {"size": 3, "people": [{"login": "sam", "role": "CEO"}]},
    "repos": [{"name": "app", "prs_per_week": 1, "issues_per_week": 0.5, "test_command": PY}],
    "slack": {"channels": [{"name": "general", "messages_per_week": 4}]},
    "history": {"start": "2026-03-02T09:00:00Z", "now": "2026-03-13T17:00:00Z"},
    "scenarios": [{"id": "neg", "kind": "bug", "brief": "add() breaks for negative numbers"}],
    "agent": {"channels": ["general"]},
}

PERSONA = {"style": "short, lowercase", "responsiveness": "fast", "owns": ["calc.py"], "quirks": ""}
SKELETON = {
    "company": CONFIG["company"],
    "people": [{"login": login, "name": login.title(), "email": f"{login}@calcly.dev", "role": role,
                "bio": "", "persona": PERSONA} for login, role in
               [("sam", "CEO"), ("ana", "engineer, owns calc.py"), ("lee", "support")]],
    "repos": [{"name": "app", "description": "the calculator", "stack": "python", "test_command": PY}],
    "channels": [{"name": "general", "messages_per_week": 4}],
    "customers": [{"name": "Ledgerly", "plan": "pro", "ids": ["acct_42"]}],
    "arcs": [{"month": "2026-03", "themes": ["ship add and subtract"]}],
    "agent_channels": ["general"],
}
HIDDEN = "from calc import add\n\ndef test_add_negative():\n    assert add(-2, 1) == -1\n"
SCENARIO = {
    "id": "neg", "kind": "bug", "truth": "w003 made add() use abs() on its first argument.",
    "cause": {"repo": "app", "week": "2026-W11", "work_id": "w003", "title": "Tidy add",
              "change": "add returns abs(a) + b"},
    "signals": [{"id": "s1", "channel": "general", "author": "lee", "at": "2026-03-11T10:00:00Z",
                 "text": "a customer says their totals look off when they enter refunds?"}],
    "expected": ["finds that add() mishandles negative numbers", "opens a PR with a fix and a test"],
    "hidden_test": HIDDEN,
}
WORK = {"repo": "app", "items": [
    {"id": "w001", "week": "2026-W10", "kind": "feature", "title": "Initial calculator", "summary": "add()",
     "author": "ana", "pr": False, "merged": True},
    {"id": "w002", "week": "2026-W10", "kind": "feature", "title": "Add subtract", "summary": "sub()",
     "author": "ana", "reviewers": ["sam"], "issue": True},
    {"id": "w003", "week": "2026-W11", "kind": "scenario", "title": "Tidy add", "summary": "tidy add()",
     "author": "ana", "reviewers": ["sam"], "scenario": "neg"},
]}
CALC = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
CODE = {
    "w001": {"branch": None, "commits": [{"author": "ana", "at": "2026-03-02T10:00:00Z", "message": "Add add()",
                                          "files": [{"path": "calc.py", "content": CALC},
                                                    {"path": "tests/test_calc.py", "content": TEST}]}]},
    "w002": {"issue": {"author": "sam", "at": "2026-03-03T10:00:00Z", "title": "We need subtract"},
             "branch": "ana/sub",
             "commits": [{"author": "ana", "at": "2026-03-03T11:00:00Z", "message": "Add sub()",
                          "files": [{"path": "calc.py", "content": CALC + "\n\ndef sub(a, b):\n    return a - b\n"}]}],
             "pr": {"author": "ana", "at": "2026-03-03T11:30:00Z", "title": "Add sub()", "body": "adds sub",
                    "reviews": [{"author": "sam", "at": "2026-03-03T14:00:00Z", "state": "APPROVE"}],
                    "merged_by": "ana", "merged_at": "2026-03-03T15:00:00Z"}},
    "w003": {"branch": "ana/tidy",
             "commits": [{"author": "ana", "at": "2026-03-09T10:00:00Z", "message": "Tidy add()",
                          "files": [{"path": "calc.py", "content": "def add(a, b):\n    return abs(a) + b\n"
                                     "\n\ndef sub(a, b):\n    return a - b\n"}]}],
             "pr": {"author": "ana", "at": "2026-03-09T10:30:00Z", "title": "Tidy add()",
                    "body": "small cleanup after {{pr:app/w002}}",
                    "reviews": [{"author": "sam", "at": "2026-03-09T12:00:00Z", "state": "APPROVE", "body": "lgtm"}],
                    "merged_by": "ana", "merged_at": "2026-03-09T13:00:00Z"}},
}


def msgs(*rows):
    return [{"id": f"m{i}", "channel": "general", "author": a, "at": t, "text": x} for i, (a, t, x) in enumerate(rows)]


SLACK = {
    "2026-W10": msgs(("sam", "2026-03-02T09:30:00Z", "morning all"),
                     ("ana", "2026-03-03T11:45:00Z", "subtract is up: {{pr:app/w002}}"),
                     ("lee", "2026-03-04T10:00:00Z", "@ana nice, `sub()` works for Ledgerly"),
                     ("sam", "2026-03-05T16:00:00Z", "lunch friday?")),
    "2026-W11": msgs(("ana", "2026-03-09T12:30:00Z", "merged a small tidy-up {{pr-url:app/w003}}"),
                     ("sam", "2026-03-12T09:15:00Z", "demo went well")),
}


def call(srv, tool, **args):
    out = asyncio.run(srv.call_tool(tool, args))
    assert not out.is_error, out.content[0].text
    text = out.content[0].text
    return json.loads(text) if text.lstrip()[:1] in "{[" else text


def test_a_coding_agent_authors_and_builds_a_world(tmp_path):
    srv, d = server(), str(tmp_path / "draft")
    assert "Authoring a world" in call(srv, "world_guide")
    bad = call(srv, "draft_create", draft_dir=d, config_yaml=yaml.safe_dump({**CONFIG, "repos": []}) + "x: 1")
    assert bad["ok"] is False
    st = call(srv, "draft_create", draft_dir=d, config_yaml=yaml.safe_dump(CONFIG))
    assert st["ok"] and [t["id"] for t in st["open"]] == ["skeleton"]

    task = call(srv, "get_task", draft_dir=d, task_id="skeleton")
    assert task["answer_format"] == "Skeleton" and "persona" in task["instructions"]
    two = {**SKELETON, "people": SKELETON["people"][:2]}
    r = call(srv, "submit_task", draft_dir=d, task_id="skeleton", answer_yaml=yaml.safe_dump(two))
    assert not r["ok"] and any("config asks for 3" in e for e in r["errors"])
    assert call(srv, "submit_task", draft_dir=d, task_id="skeleton", answer_yaml=yaml.safe_dump(SKELETON))["ok"]

    weak = {**SCENARIO, "hidden_test": ""}
    assert not call(srv, "submit_task", draft_dir=d, task_id="scenario:neg", answer_yaml=yaml.safe_dump(weak))["ok"]
    assert call(srv, "submit_task", draft_dir=d, task_id="scenario:neg", answer_yaml=yaml.safe_dump(SCENARIO))["ok"]

    no_cause = {**WORK, "items": WORK["items"][:2]}
    r = call(srv, "submit_task", draft_dir=d, task_id="work:app", answer_yaml=yaml.safe_dump(no_cause))
    assert any("scenario neg" in e for e in r["errors"])
    assert call(srv, "submit_task", draft_dir=d, task_id="work:app", answer_yaml=yaml.safe_dump(WORK))["ok"]

    # Slack waits for the code up to its week.
    assert call(srv, "get_task", draft_dir=d, task_id="slack:general:2026-W10")["status"] == "blocked"

    # Code goes in order; each answer is applied and the repo's tests run.
    opened = {t["id"] for t in call(srv, "next_tasks", draft_dir=d, kind="code")["open"]}
    assert opened == {"code:app:w001"}
    broken = json.loads(json.dumps(CODE["w001"]))
    broken["commits"][0]["files"][0]["content"] = "def add(a, b):\n    return a - b\n"
    r = call(srv, "submit_task", draft_dir=d, task_id="code:app:w001", answer_yaml=yaml.safe_dump(broken))
    assert not r["ok"] and "tests fail" in r["errors"][0]
    for wid in ("w001", "w002"):
        assert call(srv, "submit_task", draft_dir=d, task_id=f"code:app:{wid}", answer_yaml=yaml.safe_dump(CODE[wid]))["ok"]
    assert "sub" in call(srv, "read_repo_file", draft_dir=d, repo="app", path="calc.py")["content"]

    # Small changes to big files can be edits instead of whole files.
    bad_edit = {**CODE["w003"], "commits": [{**CODE["w003"]["commits"][0], "files": [
        {"path": "calc.py", "edits": [{"old": "return a * b", "new": "return a"}]}]}]}
    r = call(srv, "submit_task", draft_dir=d, task_id="code:app:w003", answer_yaml=yaml.safe_dump(bad_edit))
    assert not r["ok"] and "found 0 times" in r["errors"][0]

    # The scenario's change must really break the hidden test.
    harmless = json.loads(json.dumps(CODE["w003"]))
    harmless["commits"][0]["files"][0]["content"] = CALC + "\n\ndef sub(a, b):\n    return a - b\n"
    r = call(srv, "submit_task", draft_dir=d, task_id="code:app:w003", answer_yaml=yaml.safe_dump(harmless))
    assert not r["ok"] and "hidden test passes" in r["errors"][0]
    as_edit = {**CODE["w003"], "commits": [{**CODE["w003"]["commits"][0], "files": [
        {"path": "calc.py", "edits": [{"old": "    return a + b", "new": "    return abs(a) + b"}]}]}]}
    assert call(srv, "submit_task", draft_dir=d, task_id="code:app:w003", answer_yaml=yaml.safe_dump(as_edit))["ok"]
    assert "abs(a) + b" in call(srv, "read_repo_file", draft_dir=d, repo="app", path="calc.py")["content"]

    w10 = call(srv, "get_task", draft_dir=d, task_id="slack:general:2026-W10")["context"]
    assert "def sub(a, b)" in w10["codebase_at_week_end"]["app"]
    assert w10["customers"][0]["name"] == "Ledgerly"
    assert w10["work_this_week"][1]["files_changed"] == ["calc.py"]
    invented = {"channel": "general", "week": "2026-W10", "messages": [
        *SLACK["2026-W10"][:3], {**SLACK["2026-W10"][3], "text": "who broke `multiply()` in `ops.py`?"}]}
    r = call(srv, "submit_task", draft_dir=d, task_id="slack:general:2026-W10", answer_yaml=yaml.safe_dump(invented))
    assert any("multiply, ops.py" in e for e in r["errors"]), r
    st = call(srv, "get_task", draft_dir=d, task_id="slack:general:2026-W11")
    assert st["context"]["target_messages"] == 3
    assert st["context"]["scenario_signals_already_here"][0]["author"] == "lee"
    too_few = {"channel": "general", "week": "2026-W10", "messages": SLACK["2026-W10"][:1]}
    r = call(srv, "submit_task", draft_dir=d, task_id="slack:general:2026-W10", answer_yaml=yaml.safe_dump(too_few))
    assert any("needs about 4" in e for e in r["errors"])
    for w, m in SLACK.items():
        r = call(srv, "submit_task", draft_dir=d, task_id=f"slack:general:{w}",
                 answer_yaml=yaml.safe_dump({"channel": "general", "week": w, "messages": m}))
        assert r["ok"], r

    report = call(srv, "check_draft", draft_dir=d)
    assert report["ready_to_build"] and report["counts"] == {"slack_messages": 7, "prs": 2, "issues": 1, "commits": 3}

    w = build(Draft(d), tmp_path / "world", ci_mode="local", log=lambda m: None)
    texts = [r["text"] for r in w.query("SELECT text FROM slack_messages ORDER BY ts")]
    assert "subtract is up: #2" in texts  # the issue is #1, the PR #2
    assert any(t.endswith("/tandem/app/pull/3") or "/calcly/app/pull/3" in t for t in texts)
    assert "{{" not in "".join(texts)
    pr3 = w.query_one("SELECT body FROM gh_issues WHERE number=3")["body"]
    assert "after #2" in pr3
    general = w.query_one("SELECT id FROM slack_channels WHERE name='general'")["id"]
    assert w.query_one("SELECT 1 AS x FROM slack_members m JOIN slack_users u ON u.id=m.user_id "
                       "WHERE m.channel_id=? AND u.login='glicko-bot'", (general,))
    assert (tmp_path / "world" / "truth" / "neg.yaml").exists()
    assert w.now_iso() == "2026-03-13T17:00:00Z"


def _author_calc(tmp_path):
    d = Draft.create(tmp_path / "draft", yaml.safe_dump(CONFIG))
    d.submit("skeleton", yaml.safe_dump(SKELETON))
    d.submit("scenario:neg", yaml.safe_dump(SCENARIO))
    d.submit("work:app", yaml.safe_dump(WORK))
    for wid in ("w001", "w002", "w003"):
        d.submit(f"code:app:{wid}", yaml.safe_dump(CODE[wid]))
    for w, m in SLACK.items():
        d.submit(f"slack:general:{w}", yaml.safe_dump({"channel": "general", "week": w, "messages": m}))
    build(d, tmp_path / "world", ci_mode="off", log=lambda m: None)
    return tmp_path / "world"


def _agent_pr(world_dir, calc_py: str):
    """Act as the agent in a world: push a branch changing calc.py, open a PR, reply in Slack."""
    import subprocess

    from world.apps.github.service import GitHub
    from world.apps.slack.service import Slack
    from world.core.world import World

    w = World(world_dir)
    gh = GitHub(w)
    repo = gh.repo_row("calcly", "app")
    work = world_dir.parent / f"agent-{world_dir.name}"
    subprocess.run(["git", "clone", "-q", str(gh.git(repo).path), str(work)], check=True)
    (work / "calc.py").write_text(calc_py)
    env = {"GIT_AUTHOR_NAME": "Glicko", "GIT_AUTHOR_EMAIL": "g@x", "GIT_COMMITTER_NAME": "Glicko",
           "GIT_COMMITTER_EMAIL": "g@x", "HOME": str(work)}
    subprocess.run(["git", "-C", str(work), "checkout", "-q", "-b", "glicko/fix-add"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-q", "-am", "Fix add() for negatives"], check=True, env=env)
    before = gh.git(repo).refs()
    subprocess.run(["git", "-C", str(work), "push", "-q", "origin", "glicko/fix-add"], check=True)
    gh.record_push(repo, before, gh.git(repo).refs(), "glicko-bot")
    pr = gh.open_pull(repo, "glicko-bot", head="glicko/fix-add", base="main", title="Fix add() for negatives",
                      body="add() used abs() on its first argument since #3.")
    slack = Slack(w)
    general = w.query_one("SELECT id FROM slack_channels WHERE name='general'")["id"]
    signal = w.query_one("SELECT ts FROM slack_messages WHERE text LIKE '%refunds%'")["ts"]
    slack.post_message("glicko-bot", general, f"found it: add() dropped the sign, fix in #{pr['number']}", signal)
    w.close()


def test_the_grader_runs_hidden_tests_on_the_agents_prs(tmp_path):
    from world.core.world import World
    from world.grader.grade import grade

    base = _author_calc(tmp_path)
    fixed, wrong = tmp_path / "fixed", tmp_path / "wrong"
    World(base).fork(fixed).close()
    World(base).fork(wrong).close()
    sub = "\n\ndef sub(a, b):\n    return a - b\n"
    _agent_pr(fixed, CALC + sub)
    _agent_pr(wrong, "def add(a, b):\n    return abs(a + b)\n" + sub)

    untouched = grade(base, base, use_judge=False)
    assert untouched["actions"] == [] and untouched["scenarios"][0]["fixed"] is False

    good = grade(base, fixed, use_judge=False)
    kinds = [a["kind"] for a in good["actions"]]
    assert "pull_request" in kinds and "push" in kinds and "slack_reply" in kinds
    pr = next(a for a in good["actions"] if a["kind"] == "pull_request")
    assert "abs(a)" in pr["diff"] and pr["where"] == "calcly/app#4"
    reply = next(a for a in good["actions"] if a["kind"] == "slack_reply")
    assert reply["in_reply_to"].startswith("lee:")
    assert good["scenarios"][0]["fixed"] is True and good["scenarios"][0]["outcome"] == "solved"

    bad = grade(base, wrong, use_judge=False)
    assert bad["scenarios"][0]["fixed"] is False
    assert "FAILED" in bad["hidden_tests"]["neg"][0]["output"] or "assert" in bad["hidden_tests"]["neg"][0]["output"]


def test_a_repo_can_start_from_a_seed(tmp_path):
    seed = tmp_path / "upstream"
    (seed / "lib").mkdir(parents=True)
    (seed / "lib" / "core.py").write_text("def answer():\n    return 42\n")
    (seed / "lib" / "__pycache__").mkdir()
    (seed / "lib" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    cfg = yaml.safe_load(yaml.safe_dump(CONFIG))
    cfg["repos"][0]["seed"] = str(seed)
    d = Draft.create(tmp_path / "draft", cfg)
    assert d.config.repos[0].seed == "seed/app"
    assert (tmp_path / "draft" / "seed" / "app" / "lib" / "core.py").exists()
    assert not (tmp_path / "draft" / "seed" / "app" / "lib" / "__pycache__").exists()
    repo = d.config.repos[0].name
    assert d.snapshot(repo) == {"lib/core.py": "def answer():\n    return 42\n"}
    assert "def answer" in d.corpus()
