"""The history plan: a reviewable YAML description of a company's past.

A plan is written by hand or by the LLM generator, then built into a world
deterministically by ``world.generator.build``. Building the same plan twice
gives the same git history (same SHAs).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class Strict(BaseModel):
    model_config = {"extra": "forbid"}


class Person(Strict):
    login: str
    name: str
    email: str
    role: str = Field(description="Job title and what they own, e.g. 'CTO, owns infra and auth'.")
    bio: str = Field("", description="How they work and communicate; used later by persona simulation.")


class RepoSpec(Strict):
    name: str
    description: str = ""
    default_branch: str = "main"


class FileChange(Strict):
    path: str
    content: str | None = Field(description="Full new file content, or null to delete the file.")


class CommitSpec(Strict):
    author: str = Field(description="login of a person")
    at: datetime
    message: str
    files: list[FileChange]


class IssueSpec(Strict):
    author: str
    at: datetime
    title: str
    body: str = ""
    labels: list[str] = []
    assignees: list[str] = []


class CommentSpec(Strict):
    author: str
    at: datetime
    body: str


class ReviewSpec(Strict):
    author: str
    at: datetime
    state: Literal["APPROVE", "REQUEST_CHANGES", "COMMENT"]
    body: str = ""


class PRSpec(Strict):
    author: str
    at: datetime
    title: str
    body: str = ""
    comments: list[CommentSpec] = []
    reviews: list[ReviewSpec] = []
    merged_by: str | None = Field(None, description="login; null leaves the PR open")
    merged_at: datetime | None = None
    merge_method: Literal["merge", "squash", "rebase"] = "merge"
    delete_branch: bool = True

    @model_validator(mode="after")
    def _merge_pair(self):
        if (self.merged_by is None) != (self.merged_at is None):
            raise ValueError("merged_by and merged_at go together")
        return self


class Milestone(Strict):
    id: str
    repo: str
    summary: str = Field(description="What this milestone builds, in a sentence or two.")
    issue: IssueSpec | None = None
    branch: str | None = Field(None, description="Branch for the PR; null pushes straight to the default branch.")
    commits: list[CommitSpec]
    pr: PRSpec | None = None

    @model_validator(mode="after")
    def _shape(self):
        if self.pr and not self.branch:
            raise ValueError(f"milestone {self.id}: a PR needs a branch")
        if self.branch and not self.pr:
            raise ValueError(f"milestone {self.id}: a branch without a PR is never seen; add a pr")
        return self


class SlackChannelSpec(Strict):
    name: str
    topic: str = ""
    purpose: str = ""
    private: bool = False
    members: list[str] | Literal["everyone"] = Field(
        "everyone", description="logins; 'everyone' is every person plus the agent")


class ReactionSpec(Strict):
    name: str = Field(description="emoji name, e.g. eyes")
    by: list[str]


class SlackMessageSpec(Strict):
    id: str | None = Field(None, description="Reference for replies and reactions; any unique string")
    channel: str = Field(description="channel name, or dm:<login> for a DM between the author and that person")
    author: str
    at: datetime
    text: str = Field(description="Slack mrkdwn. @login mentions are linked to the person.")
    thread: str | None = Field(None, description="id of the message this replies to")
    reactions: list[ReactionSpec] = []


class SlackSpec(Strict):
    channels: list[SlackChannelSpec] = []
    messages: list[SlackMessageSpec] = []


class Company(Strict):
    name: str
    org: str = Field(description="GitHub org login")
    description: str = ""


class HistoryPlan(Strict):
    company: Company
    agent_login: str = "glicko-bot"
    people: list[Person]
    repos: list[RepoSpec]
    start: datetime = Field(description="When the org and repos were created")
    now: datetime = Field(description="Where the clock stands once history is built")
    until: datetime | None = Field(None, description="Leave out every action from here on: a PR whose merge "
                                   "falls after it stays open")
    milestones: list[Milestone]
    slack: SlackSpec | None = None
    notes: str = Field("", description="Author notes, e.g. planted problems. Never loaded into the world.")

    @model_validator(mode="after")
    def _refs(self):
        logins = {p.login for p in self.people}
        repos = {r.name for r in self.repos}
        for m in self.milestones:
            if m.repo not in repos:
                raise ValueError(f"milestone {m.id}: unknown repo {m.repo}")
            who = [c.author for c in m.commits]
            if m.issue:
                who += [m.issue.author, *m.issue.assignees]
            if m.pr:
                who += [m.pr.author, *(c.author for c in m.pr.comments), *(r.author for r in m.pr.reviews)]
                who += [m.pr.merged_by] if m.pr.merged_by else []
            for login in who:
                if login not in logins:
                    raise ValueError(f"milestone {m.id}: unknown person {login}")
        if self.slack:
            everyone = logins | {self.agent_login}
            names = {c.name for c in self.slack.channels}
            ids: set[str] = set()
            for c in self.slack.channels:
                if c.members != "everyone" and not set(c.members) <= everyone:
                    raise ValueError(f"slack channel {c.name}: unknown member in {c.members}")
            for msg in self.slack.messages:
                where = f"slack message {msg.id or msg.text[:30]!r}"
                if msg.author not in everyone:
                    raise ValueError(f"{where}: unknown author {msg.author}")
                if msg.channel.startswith("dm:"):
                    if msg.channel[3:] not in everyone:
                        raise ValueError(f"{where}: unknown DM partner")
                elif msg.channel not in names:
                    raise ValueError(f"{where}: unknown channel {msg.channel}")
                if msg.thread and msg.thread not in ids:
                    raise ValueError(f"{where}: thread {msg.thread} must be an earlier message id")
                for r in msg.reactions:
                    if not set(r.by) <= everyone:
                        raise ValueError(f"{where}: unknown reactor in {r.by}")
                if msg.id:
                    if msg.id in ids:
                        raise ValueError(f"duplicate slack message id {msg.id}")
                    ids.add(msg.id)
        return self

    @classmethod
    def load(cls, path: Path | str) -> "HistoryPlan":
        return cls.model_validate(yaml.safe_load(Path(path).read_text()))

    def dump(self, path: Path | str) -> None:
        data = self.model_dump(mode="json", exclude_defaults=False)
        Path(path).write_text(yaml.dump(data, Dumper=_LiteralDumper, sort_keys=False, allow_unicode=True,
                                        width=100))


class _LiteralDumper(yaml.SafeDumper):
    pass


def _str(dumper, s: str):
    style = "|" if "\n" in s else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", s, style=style)


_LiteralDumper.add_representer(str, _str)
