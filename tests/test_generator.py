"""The generator pipeline with a stubbed model: outline -> code -> tests -> retry -> plan -> build."""

from world.generator import llm
from world.generator.build import build
from world.generator.plan import FileChange, HistoryPlan

from .conftest import TANDEM


def stub_ask_from(plan: HistoryPlan, n: int):
    """Answer like Claude would, using the hand-written Tandem plan as ground truth."""
    ms = plan.milestones[:n]
    j = lambda m: m.model_dump(mode="json")  # noqa: E731
    outline = llm.Outline(
        company=j(plan.company), people=[j(p) for p in plan.people],
        repos=[{"name": r.name, "description": r.description} for r in plan.repos],
        start=j(plan)["start"], now=j(plan)["now"], stack="Python 3.11, stdlib only, pytest", notes=plan.notes,
        milestones=[
            llm.MilestoneOutline(
                id=m.id, repo=m.repo, summary=m.summary,
                issue={k: v for k, v in j(m.issue).items() if k != "assignees"} if m.issue else None,
                branch=m.branch or "",
                commits=[llm.CommitStub(author=c.author, at=j(c)["at"], message=c.message, intent="")
                         for c in m.commits],
                pr={**{k: v for k, v in j(m.pr).items() if k not in ("delete_branch", "merge_method")},
                    "merged_by": m.pr.merged_by or "", "merged_at": j(m.pr)["merged_at"] or ""} if m.pr else None,
                planted_problem="",
            ) for m in ms
        ],
    )
    calls = {"code": 0}

    def ask(schema, system, prompt):
        if schema is llm.Outline:
            return outline
        assert schema is llm.MilestoneCode
        calls["code"] += 1
        m = next(m for m in ms if f'"id": "{m.id}"' in prompt)
        commits = [llm.CommitCode(message=c.message, files=c.files) for c in m.commits]
        if calls["code"] == 2:  # break the first try of the 2nd milestone; the retry must fix it
            assert "Your last attempt failed" not in prompt
            commits[0].files.append(FileChange(path="tests/test_broken.py", content="def test_x():\n    assert 0\n"))
        if calls["code"] == 3:
            assert "Your last attempt failed the tests" in prompt and "test_broken" in prompt
        return llm.MilestoneCode(commits=commits)

    return ask, calls


def test_generate_retries_then_builds(tmp_path):
    source = HistoryPlan.load(TANDEM)
    ask, calls = stub_ask_from(source, 2)
    plan = llm.generate("Tandem", 2, ask=ask, log=lambda _: None)
    assert calls["code"] == 3  # scaffold, accounts (fails), accounts (retry)
    assert [m.id for m in plan.milestones] == ["scaffold", "accounts"]
    assert not any(f.path == "tests/test_broken.py" for m in plan.milestones for c in m.commits for f in c.files)

    # Round-trips through YAML and builds with CI green.
    plan.dump(tmp_path / "plan.yaml")
    again = HistoryPlan.load(tmp_path / "plan.yaml")
    assert again == plan
    world = build(again, tmp_path / "world", ci_mode="local", log=lambda _: None)
    concl = [r["conclusion"] for r in world.query("SELECT conclusion FROM gh_check_runs")]
    assert concl and set(concl) == {"success"}


def test_tandem_plan_roundtrips(tmp_path):
    plan = HistoryPlan.load(TANDEM)
    plan.dump(tmp_path / "p.yaml")
    assert HistoryPlan.load(tmp_path / "p.yaml") == plan
