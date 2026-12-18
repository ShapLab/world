"""Compile a finished draft into a HistoryPlan, and build it into a world."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import yaml

from world.author.draft import PLACEHOLDER, Draft, Invalid
from world.author.models import hidden_path
from world.generator.plan import (
    CommitSpec,
    Company,
    FileChange,
    HistoryPlan,
    Milestone,
    Person,
    RepoSpec,
    SlackChannelSpec,
    SlackMessageSpec,
    SlackSpec,
)


def owners(d: Draft) -> dict[str, str]:
    """``repo/work_id`` -> task, for every item only one task's world holds."""
    out = {}
    for r in d.config.repos:
        wp = d.work(r.name)
        for item in wp.items if wp else []:
            t = d.item_task(item)
            if t:
                out[f"{r.name}/{item.id}"] = t
    return out


def message_task(text: str, own: dict[str, str]) -> str | None:
    """The task a background message belongs to: the one whose own work it links, if any."""
    hits = {own[f"{repo}/{wid}"] for _, repo, wid in PLACEHOLDER.findall(text) if f"{repo}/{wid}" in own}
    if len(hits) > 1:
        raise Invalid([f"a message links work of tasks {sorted(hits)}: {text[:60]!r}"])
    return next(iter(hits), None)


def to_plan(d: Draft, task: str | None = None) -> HistoryPlan:
    """The plan for one task's world (``task``), or, without tasks, the one world."""
    report = d.check()
    if not report["ready_to_build"]:
        raise Invalid(report["problems"] or [f"{report['remaining_tasks']} tasks are not done yet"])
    cfg, sk = d.config, d.skeleton()
    if cfg.tasks and task is None:
        raise Invalid([f"this world has tasks; build one of {[t.id for t in cfg.tasks]}"])
    if task is not None and not cfg.tasks:
        raise Invalid(["this world has no tasks"])
    tc = cfg.task(task) if task else None
    scenarios = [s for s in cfg.scenarios if tc is None or s.id in tc.scenarios]
    now = tc.launch if tc else cfg.history.now
    own = owners(d)
    people = [Person(login=p.login, name=p.name, email=p.email, role=p.role,
                     bio=f"{p.bio} Writes: {p.persona.style}. Owns: {', '.join(p.persona.owns)}. "
                         f"{p.persona.quirks}".strip()) for p in sk.people]
    logins = [p.login for p in sk.people]

    channels = []
    for c in sk.channels:
        listed = logins if c.members == "everyone" else list(c.members)
        if c.name in sk.agent_channels:
            members = "everyone" if c.members == "everyone" else [*listed, cfg.agent.login]
        else:
            members = listed
        channels.append(SlackChannelSpec(name=c.name, topic=c.topic, purpose=c.purpose, private=c.private,
                                         members=members))

    messages: list[SlackMessageSpec] = []

    def take(msgs: list[SlackMessageSpec], ns: str, *, shared: bool) -> None:
        dropped: set[str] = set()
        for m in msgs:
            # A background message that links one task's own work is in that task's world only;
            # so are the replies to it.
            mine = message_task(m.text, own) if shared and own else None
            if m.at >= now or (m.thread in dropped) or (mine is not None and mine != task):
                if m.id:
                    dropped.add(m.id)
                continue
            messages.append(m.model_copy(update={"id": f"{ns}/{m.id}" if m.id else None,
                                                 "thread": f"{ns}/{m.thread}" if m.thread else None}))

    for s in scenarios:
        take(d.scenario(s.id).signals, f"scenario/{s.id}", shared=False)
    for c in sk.channels:
        for w in cfg.weeks():
            sw = d.slack_week(c.name, w)
            if sw:
                take(sw.messages, f"{c.name}/{w}", shared=True)
    messages.sort(key=lambda m: m.at)

    milestones: list[Milestone] = []
    for r in cfg.repos:
        seed = d.seed(r.name)
        if seed:
            commit = CommitSpec(author=r.seed_author or logins[0], at=d.seed_at(r.name),
                                message=r.seed_message,
                                files=[FileChange(path=p, content=t) for p, t in seed.items()])
            milestones.append(Milestone(id=f"{r.name}/seed", repo=r.name, summary=r.seed_message,
                                        commits=[commit]))
        for item in d.ordered(d.work(r.name)):
            if d.in_view(item, task):
                milestones.append(d.code(r.name, item.id))

    notes = "\n".join(f"{s.id} ({s.kind}): {d.scenario(s.id).truth}" for s in scenarios)
    return HistoryPlan(
        company=Company(name=cfg.company.name, org=cfg.company.org, description=cfg.company.description),
        agent_login=cfg.agent.login, people=people,
        repos=[RepoSpec(name=r.name, description=r.description) for r in sk.repos],
        start=cfg.history.start, now=now, until=now if tc else None, milestones=milestones,
        slack=SlackSpec(channels=channels, messages=messages), notes=notes)


def build(d: Draft, out: Path | str, *, ci_mode: str = "local", log: Callable[[str], None] = print,
          task: str | None = None):
    """Build the draft into a world at ``out`` (one task's world, if it has tasks). The scenarios'
    hidden truth goes in out/truth/: that task's scenarios only."""
    from world.generator.build import build as build_plan

    plan = to_plan(d, task)
    world = build_plan(plan, out, ci_mode=ci_mode, log=log)
    truth = Path(out) / "truth"
    truth.mkdir(exist_ok=True)
    tc = d.config.task(task) if task else None
    if tc:
        (truth / "task.yaml").write_text(yaml.safe_dump(tc.model_dump(mode="json"), sort_keys=False))
    for s in d.config.scenarios:
        if tc and s.id not in tc.scenarios:
            continue
        sp = d.scenario(s.id)
        data = sp.model_dump(mode="json")
        if sp.cause:
            rc = next(r for r in d.config.repos if r.name == sp.cause.repo)
            data["test_command"] = rc.test_command
            data["hidden_test_path"] = hidden_path(rc, s.id)
        (truth / f"{s.id}.yaml").write_text(yaml.safe_dump(data, sort_keys=False,
                                                            allow_unicode=True, width=100))
    return world
