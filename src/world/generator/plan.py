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
    milestones: list[Milestone]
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
