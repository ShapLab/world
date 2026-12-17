"""Compile a finished draft into a HistoryPlan, and build it into a world."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import yaml

from world.author.draft import Draft, Invalid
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


def to_plan(d: Draft) -> HistoryPlan:
    report = d.check()
    if not report["ready_to_build"]:
        raise Invalid(report["problems"] or [f"{report['remaining_tasks']} tasks are not done yet"])
    cfg, sk = d.config, d.skeleton()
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

    def take(msgs: list[SlackMessageSpec], ns: str) -> None:
        for m in msgs:
            messages.append(m.model_copy(update={"id": f"{ns}/{m.id}" if m.id else None,
                                                 "thread": f"{ns}/{m.thread}" if m.thread else None}))

    for s in cfg.scenarios:
        take(d.scenario(s.id).signals, f"scenario/{s.id}")
    for c in sk.channels:
        for w in cfg.weeks():
            sw = d.slack_week(c.name, w)
            if sw:
                take(sw.messages, f"{c.name}/{w}")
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
            milestones.append(d.code(r.name, item.id))

    notes = "\n".join(f"{s.id} ({s.kind}): {d.scenario(s.id).truth}" for s in cfg.scenarios)
    return HistoryPlan(
        company=Company(name=cfg.company.name, org=cfg.company.org, description=cfg.company.description),
        agent_login=cfg.agent.login, people=people,
        repos=[RepoSpec(name=r.name, description=r.description) for r in sk.repos],
        start=cfg.history.start, now=cfg.history.now, milestones=milestones,
        slack=SlackSpec(channels=channels, messages=messages), notes=notes)


def build(d: Draft, out: Path | str, *, ci_mode: str = "local", log: Callable[[str], None] = print):
    """Build the draft into a world at ``out``. The scenarios' hidden truth goes in out/truth/."""
    from world.generator.build import build as build_plan

    plan = to_plan(d)
    world = build_plan(plan, out, ci_mode=ci_mode, log=log)
    truth = Path(out) / "truth"
    truth.mkdir(exist_ok=True)
    for s in d.config.scenarios:
        sp = d.scenario(s.id)
        data = sp.model_dump(mode="json")
        if sp.cause:
            rc = next(r for r in d.config.repos if r.name == sp.cause.repo)
            data["test_command"] = rc.test_command
            data["hidden_test_path"] = hidden_path(rc, s.id)
        (truth / f"{s.id}.yaml").write_text(yaml.safe_dump(data, sort_keys=False,
                                                            allow_unicode=True, width=100))
    return world
