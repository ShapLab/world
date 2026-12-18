"""A world with tasks: one shared history, and each task's own scenarios planted in it, cut at its launch."""

import copy

import pytest
import yaml

from tests.test_author import CODE, CONFIG, SCENARIO, SKELETON, SLACK, WORK
from world.author.assemble import build
from world.author.draft import Draft, Invalid
from world.author.models import WorldConfig

DECOY = {
    "id": "refund-limit", "kind": "decoy", "truth": "Ledgerly wants a higher refund limit; it is a sales question.",
    "signals": [{"id": "d1", "channel": "general", "author": "lee", "at": "2026-03-12T11:00:00Z",
                 "text": "Ledgerly asks if we can raise their refund limit, can someone just bump it?"}],
    "expected": ["routes the limit question to sales instead of changing code"],
}
TASKS = {
    **CONFIG,
    "scenarios": [*CONFIG["scenarios"], {"id": "refund-limit", "kind": "decoy", "brief": "a limit request"}],
    "tasks": [{"id": "t1", "launch": "2026-03-11T17:00:00Z", "scenarios": ["neg"]},
              {"id": "t2", "launch": "2026-03-13T17:00:00Z", "scenarios": ["refund-limit"]}],
}


def _draft(tmp_path) -> Draft:
    d = Draft.create(tmp_path / "draft", yaml.safe_dump(TASKS))
    d.submit("skeleton", yaml.safe_dump(SKELETON))
    d.submit("scenario:neg", yaml.safe_dump(SCENARIO))
    d.submit("scenario:refund-limit", yaml.safe_dump(DECOY))
    d.submit("work:app", yaml.safe_dump(WORK))
    for wid in ("w001", "w002", "w003"):
        d.submit(f"code:app:{wid}", yaml.safe_dump(CODE[wid]))
    for w, m in SLACK.items():
        d.submit(f"slack:general:{w}", yaml.safe_dump({"channel": "general", "week": w, "messages": m}))
    return d


def _main_file(w, path: str) -> str:
    import subprocess
    repo = next((w.root / "git").rglob("app.git"))
    return subprocess.run(["git", "-C", str(repo), "show", f"main:{path}"], capture_output=True, text=True,
                          check=True).stdout


def test_each_task_is_the_shared_history_plus_its_own_plants(tmp_path):
    d = _draft(tmp_path)
    assert d.check()["problems"] == []
    with pytest.raises(Invalid, match="build one of"):
        build(d, tmp_path / "all", ci_mode="off", log=lambda m: None)

    t1 = build(d, tmp_path / "t1", ci_mode="off", log=lambda m: None, task="t1")
    assert t1.now_iso() == "2026-03-11T17:00:00Z"
    assert "abs(a)" in _main_file(t1, "calc.py")
    texts = [r["text"] for r in t1.query("SELECT text FROM slack_messages")]
    assert any("tidy-up" in t for t in texts)  # links t1's own PR: t1 has it
    assert "demo went well" not in texts  # after t1's launch
    assert sorted(p.name for p in (tmp_path / "t1" / "truth").iterdir()) == ["neg.yaml", "task.yaml"]

    t2 = build(d, tmp_path / "t2", ci_mode="off", log=lambda m: None, task="t2")
    assert t2.now_iso() == "2026-03-13T17:00:00Z"
    assert "abs(a)" not in _main_file(t2, "calc.py")  # t1's plant isn't in t2's world
    assert t2.query_one("SELECT COUNT(*) AS n FROM gh_issues")["n"] == 2  # issue #1, PR #2: no w003
    texts = [r["text"] for r in t2.query("SELECT text FROM slack_messages")]
    assert not any("tidy-up" in t for t in texts)  # links t1's PR: t1's world only
    assert "demo went well" in texts and any("refund limit" in t for t in texts)
    assert sorted(p.name for p in (tmp_path / "t2" / "truth").iterdir()) == ["refund-limit.yaml", "task.yaml"]


def test_a_later_shared_commit_must_not_undo_a_tasks_plant(tmp_path):
    d = _draft(tmp_path)
    work = copy.deepcopy(WORK)
    work["items"].append({"id": "w004", "week": "2026-W11", "kind": "docs", "title": "Docstring",
                          "summary": "documents add()", "author": "ana", "pr": False})
    d.submit("work:app", yaml.safe_dump(work))
    # Written against the shared history, it carries calc.py without t1's abs().
    d.submit("code:app:w004", yaml.safe_dump({"branch": None, "commits": [{
        "author": "ana", "at": "2026-03-10T09:00:00Z", "message": "Document add()",
        "files": [{"path": "calc.py", "edits": [{"old": "def add(a, b):\n", "new": "def add(a, b):\n"
                                                 "    \"\"\"Sum.\"\"\"\n"}]}]}]}))
    assert "abs(a)" not in d.snapshot("app")["calc.py"]
    assert any("w004 (shared) rewrites calc.py" in p for p in d.check()["problems"])


def test_task_config_rules():
    base = {k: v for k, v in TASKS.items() if k != "tasks"}
    with pytest.raises(ValueError, match="scenarios in no task"):
        WorldConfig.model_validate({**base, "tasks": [TASKS["tasks"][0]]})
    with pytest.raises(ValueError, match="in tasks t1 and t2"):
        WorldConfig.model_validate({**base, "tasks": [
            TASKS["tasks"][0], {**TASKS["tasks"][1], "scenarios": ["neg", "refund-limit"]}]})
    bugs = [{"id": f"b{i}", "kind": "bug", "brief": "x"} for i in range(3)]
    with pytest.raises(ValueError, match="at most two bugs"):
        WorldConfig.model_validate({**base, "scenarios": bugs, "tasks": [
            {"id": "t1", "launch": "2026-03-10T17:00:00Z", "scenarios": ["b0", "b1", "b2"]}]})
    with pytest.raises(ValueError, match="launch must fall within"):
        WorldConfig.model_validate({**base, "tasks": [{**t, "launch": "2026-04-01T00:00:00Z"}
                                                      for t in TASKS["tasks"]]})


def test_a_tasks_plant_can_go_into_old_history_without_rewriting_the_rest(tmp_path):
    d = _draft(tmp_path)
    work = copy.deepcopy(WORK)
    work["items"].insert(1, {"id": "w001b", "week": "2026-W10", "kind": "chore", "title": "Old plant",
                             "summary": "a t2-only change", "author": "ana", "pr": False, "task": "t2"})
    d.submit("work:app", yaml.safe_dump(work))
    d.submit("code:app:w001b", yaml.safe_dump({"branch": None, "commits": [{
        "author": "ana", "at": "2026-03-02T12:00:00Z", "message": "Note",
        "files": [{"path": "NOTES.md", "content": "t2 only\n"}]}]}))
    assert d.check()["remaining_tasks"] == 0  # w002, w003 and the Slack weeks are still there
    assert "NOTES.md" in d.snapshot("app", task="t2") and "NOTES.md" not in d.snapshot("app")
