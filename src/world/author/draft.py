"""A world draft: a directory of authored files, and the tasks that fill it.

    <draft>/world.yaml                  the config (written by a person or their agent)
    <draft>/skeleton.yaml               task "skeleton"
    <draft>/scenarios/<id>.yaml         task "scenario:<id>"
    <draft>/work/<repo>.yaml            task "work:<repo>"
    <draft>/code/<repo>/<work-id>.yaml  task "code:<repo>:<work-id>"
    <draft>/slack/<channel>/<week>.yaml task "slack:<channel>:<week>"

Whoever does the writing (a coding agent over MCP, or the built-in generator) asks for
open tasks, gets each one's instructions and context, and submits a YAML or JSON answer.
Every submission is checked before it is saved; code is applied to a working copy of
its repo and must pass the repo's tests.

Task state is the files on disk: a task is done when its file exists. Editing or deleting
a file by hand is fine; ``check`` re-validates everything.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ValidationError

from world.author import guide
from world.author.models import (
    PlannedWork,
    ScenarioPlan,
    Skeleton,
    SlackWeek,
    WorkPlan,
    WorldConfig,
    hidden_path,
    week_bounds,
)
from world.author.outline import unknown_code
from world.generator.plan import Milestone, SlackMessageSpec

PLACEHOLDER = re.compile(r"\{\{(pr|issue|pr-url|issue-url):([\w.-]+)/([\w.-]+)\}\}")
MENTION = re.compile(r"(?<![\w@])@([a-z0-9][a-z0-9._-]*)")


class Invalid(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass
class Task:
    id: str
    kind: str
    title: str
    status: str  # open | blocked | done
    blocked_by: list[str] = field(default_factory=list)

    def brief(self) -> dict:
        d = {"id": self.id, "title": self.title, "status": self.status}
        if self.blocked_by:
            d["blocked_by"] = self.blocked_by[:3]
        return d


def _dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)


def _parse(content: str | dict) -> Any:
    if isinstance(content, (dict, list)):
        return content
    try:
        return yaml.safe_load(content)
    except yaml.YAMLError as e:
        raise Invalid([f"not valid YAML or JSON: {e}"]) from None


def _model(cls: type[BaseModel], data: Any) -> Any:
    try:
        return cls.model_validate(data)
    except ValidationError as e:
        raise Invalid([f"{'.'.join(map(str, err['loc'])) or '(root)'}: {err['msg']}" for err in e.errors()])


class Draft:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        if not (self.root / "world.yaml").exists():
            raise FileNotFoundError(f"{self.root} has no world.yaml; create one with `world author new`")

    @classmethod
    def create(cls, root: Path | str, config: str | dict) -> Draft:
        root = Path(root).resolve()
        if (root / "world.yaml").exists():
            raise FileExistsError(f"{root} already has a world.yaml")
        cfg = _model(WorldConfig, _parse(config))
        root.mkdir(parents=True, exist_ok=True)
        for r in cfg.repos:
            if r.seed:
                src = Path(r.seed) if Path(r.seed).is_absolute() else root / r.seed
                if not src.is_dir():
                    raise Invalid([f"repo {r.name}: seed {r.seed} is not a directory"])
                dst = root / "seed" / r.name
                if dst.resolve() != src.resolve():
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*SEED_IGNORE))
                r.seed = f"seed/{r.name}"
        (root / "world.yaml").write_text(_dump(cfg.model_dump(mode="json")))
        return cls(root)

    # ---- files ------------------------------------------------------------------

    @property
    def config(self) -> WorldConfig:
        return _model(WorldConfig, yaml.safe_load((self.root / "world.yaml").read_text()))

    def path(self, task_id: str) -> Path:
        kind, *rest = task_id.split(":")
        return {
            "skeleton": lambda: self.root / "skeleton.yaml",
            "scenario": lambda: self.root / "scenarios" / f"{rest[0]}.yaml",
            "work": lambda: self.root / "work" / f"{rest[0]}.yaml",
            "code": lambda: self.root / "code" / rest[0] / f"{rest[1]}.yaml",
            "slack": lambda: self.root / "slack" / rest[0] / f"{rest[1]}.yaml",
        }[kind]()

    def _load(self, task_id: str, cls: type[BaseModel]) -> Any | None:
        p = self.path(task_id)
        return cls.model_validate(yaml.safe_load(p.read_text())) if p.exists() else None

    def skeleton(self) -> Skeleton | None:
        return self._load("skeleton", Skeleton)

    def scenario(self, sid: str) -> ScenarioPlan | None:
        return self._load(f"scenario:{sid}", ScenarioPlan)

    def work(self, repo: str) -> WorkPlan | None:
        return self._load(f"work:{repo}", WorkPlan)

    def code(self, repo: str, wid: str) -> Milestone | None:
        return self._load(f"code:{repo}:{wid}", Milestone)

    def slack_week(self, channel: str, week: str) -> SlackWeek | None:
        return self._load(f"slack:{channel}:{week}", SlackWeek)

    # ---- tasks ------------------------------------------------------------------

    def tasks(self) -> list[Task]:
        cfg = self.config
        sk = self.skeleton()
        out: list[Task] = []

        def add(tid: str, kind: str, title: str, needs: list[str]):
            missing = [n for n in needs if not self.path(n).exists()]
            status = "done" if self.path(tid).exists() else ("blocked" if missing else "open")
            out.append(Task(tid, kind, title, status, missing if status == "blocked" else []))

        add("skeleton", "skeleton", "Fill in the company: people and personas, repos, channels, monthly arcs", [])
        scen_ids = [f"scenario:{s.id}" for s in cfg.scenarios]
        for s in cfg.scenarios:
            add(f"scenario:{s.id}", "scenario", f"Plan the {s.kind} scenario '{s.id}'", ["skeleton"])
        for r in cfg.repos:
            add(f"work:{r.name}", "work", f"Plan every piece of work in {r.name}, week by week",
                ["skeleton", *scen_ids])
        for r in cfg.repos:
            wp = self.work(r.name)
            prev: str | None = None
            for item in self.ordered(wp) if wp else []:
                tid = f"code:{r.name}:{item.id}"
                add(tid, "code", f"{r.name}: write {item.id} ({item.kind}) {item.title}",
                    [f"work:{r.name}", *([prev] if prev else [])])
                prev = tid
        if sk:
            works = [f"work:{r.name}" for r in cfg.repos]
            plans = {r.name: self.work(r.name) for r in cfg.repos}
            for ch in sk.channels:
                if ch.messages_per_week <= 0:
                    continue
                for w in cfg.weeks():
                    # Written after the code up to this week, so people talk about code that exists.
                    code = [f"code:{repo}:{i.id}" for repo, wp in plans.items() if wp
                            for i in wp.items if i.week <= w]
                    add(f"slack:{ch.name}:{w}", "slack", f"#{ch.name}, week {w}", [*works, *scen_ids, *code])
        return out

    def item_task(self, item: PlannedWork) -> str | None:
        """The task whose world alone holds this item (None: the shared history every task has)."""
        return item.task or self.config.task_of(item.scenario)

    def in_view(self, item: PlannedWork, task: str | None) -> bool:
        """Whether ``item`` is in the world of ``task`` (None: the shared history only)."""
        own = self.item_task(item)
        return own is None or own == task

    @staticmethod
    def ordered(wp: WorkPlan) -> list[PlannedWork]:
        return sorted(wp.items, key=lambda i: (i.week, wp.items.index(i)))

    def status(self) -> dict:
        ts = self.tasks()
        by: dict[str, dict[str, int]] = {}
        for t in ts:
            by.setdefault(t.kind, {"done": 0, "open": 0, "blocked": 0})[t.status] += 1
        return {"draft": str(self.root), "world": self.config.name, "tasks": by,
                "done": all(t.status == "done" for t in ts),
                "open": [t.brief() for t in ts if t.status == "open"][:25]}

    def get_task(self, task_id: str) -> dict:
        t = next((t for t in self.tasks() if t.id == task_id), None)
        if t is None:
            raise KeyError(f"no task {task_id}")
        if t.status == "blocked":
            return {**t.brief(), "instructions": f"Blocked: do {', '.join(t.blocked_by[:3])} first."}
        ctx, schema_name, instructions = guide.task(self, task_id)
        out = {**t.brief(), "instructions": instructions, "context": ctx, "answer_format": schema_name}
        if t.status == "done":
            out["current_answer"] = self.path(task_id).read_text()
        return out

    # ---- submit -----------------------------------------------------------------

    def submit(self, task_id: str, content: str | dict) -> dict:
        t = next((t for t in self.tasks() if t.id == task_id), None)
        if t is None:
            raise Invalid([f"no task {task_id}"])
        if t.status == "blocked":
            raise Invalid([f"{task_id} is blocked by {', '.join(t.blocked_by[:3])}"])
        kind, *rest = task_id.split(":")
        data = _parse(content)
        warnings: list[str] = []
        if kind == "skeleton":
            obj = self._check_skeleton(_model(Skeleton, data))
        elif kind == "scenario":
            obj = self._check_scenario(rest[0], _model(ScenarioPlan, data))
        elif kind == "work":
            obj, warnings = self._check_work(rest[0], _model(WorkPlan, data))
        elif kind == "code":
            obj, warnings = self._check_code(rest[0], rest[1], data)
        elif kind == "slack":
            obj, warnings = self._check_slack(rest[0], rest[1], _model(SlackWeek, data))
        else:
            raise Invalid([f"unknown task kind {kind}"])
        p = self.path(task_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_dump(obj.model_dump(mode="json", exclude_defaults=False)))
        if kind == "code":  # later code in this repo was written against the old version
            self._drop_code_after(rest[0], rest[1])
        nxt = [x.brief() for x in self.tasks() if x.status == "open"][:10]
        return {"ok": True, "saved": str(p.relative_to(self.root)), "warnings": warnings, "next": nxt}

    # ---- checks -----------------------------------------------------------------

    def _people(self) -> set[str]:
        sk = self.skeleton()
        return {p.login for p in sk.people} if sk else set()

    def _tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.company.timezone)

    def _check_skeleton(self, sk: Skeleton) -> Skeleton:
        cfg, errors = self.config, []
        if len(sk.people) != cfg.team.size:
            errors.append(f"people: config asks for {cfg.team.size}, got {len(sk.people)}")
        logins = [p.login for p in sk.people]
        if len(set(logins)) != len(logins):
            errors.append("people: logins must be unique")
        for r in cfg.repos:
            if r.seed_author and r.seed_author not in logins:
                errors.append(f"repo {r.name}: seed_author {r.seed_author} is not one of the people")
        if cfg.agent.login in logins:
            errors.append(f"people: {cfg.agent.login} is the agent, not a person")
        for p in cfg.team.people:
            if p.login not in logins:
                errors.append(f"people: config requires {p.login}")
        if sorted(r.name for r in sk.repos) != sorted(r.name for r in cfg.repos):
            errors.append(f"repos: must be exactly {[r.name for r in cfg.repos]}")
        want = {c.name for c in cfg.slack.channels}
        got = {c.name for c in sk.channels}
        if not want <= got:
            errors.append(f"channels: config requires {sorted(want - got)}")
        for c in sk.channels:
            if c.members != "everyone" and not set(c.members) <= set(logins):
                errors.append(f"channel {c.name}: unknown members {sorted(set(c.members) - set(logins))}")
        names = [c.name.lower() for c in sk.customers]
        if len(set(names)) != len(names):
            errors.append("customers: names must be unique")
        if not set(sk.agent_channels) <= got:
            errors.append(f"agent_channels: unknown {sorted(set(sk.agent_channels) - got)}")
        months = sorted({w[:7] for w in self._days()})
        if sorted(a.month for a in sk.arcs) != months:
            errors.append(f"arcs: need exactly one per month: {months}")
        if errors:
            raise Invalid(errors)
        return sk

    def _days(self) -> list[str]:
        cfg = self.config
        d, out = cfg.history.start.date(), []
        while d <= cfg.history.now.date():
            out.append(d.isoformat())
            d += timedelta(days=1)
        return out

    def _check_messages(self, msgs: list[SlackMessageSpec], where: str, *, lo: datetime, hi: datetime,
                        channel: str | None = None) -> list[str]:
        sk, cfg = self.skeleton(), self.config
        people = self._people()
        channels = {c.name: c for c in sk.channels}
        errors: list[str] = []
        ids: set[str] = set()
        times: dict[str, datetime] = {}
        for i, m in enumerate(msgs):
            at = f"{where} message {i} ({m.id or m.text[:30]!r})"
            if m.author == cfg.agent.login:
                errors.append(f"{at}: the agent has no history; it joins when the run starts")
            elif m.author not in people:
                errors.append(f"{at}: unknown author {m.author}")
            if channel and m.channel != channel:
                errors.append(f"{at}: channel must be {channel}")
            if m.channel.startswith("dm:"):
                if m.channel[3:] not in people:
                    errors.append(f"{at}: unknown DM partner {m.channel[3:]}")
            elif m.channel not in channels:
                errors.append(f"{at}: unknown channel {m.channel}")
            else:
                ch = channels[m.channel]
                if ch.members != "everyone" and m.author not in ch.members:
                    errors.append(f"{at}: {m.author} is not in #{m.channel}")
            if not lo <= m.at < hi:
                errors.append(f"{at}: time {m.at.isoformat()} outside {lo.isoformat()} .. {hi.isoformat()}")
            if m.thread and m.thread not in ids:
                errors.append(f"{at}: thread {m.thread} must be an earlier message id in this answer")
            elif m.thread and m.at <= times[m.thread]:
                errors.append(f"{at}: a reply must come after the message it replies to")
            if m.id:
                times[m.id] = m.at
            if m.id:
                if m.id in ids:
                    errors.append(f"{at}: duplicate id {m.id}")
                ids.add(m.id)
            for r in m.reactions:
                if not set(r.by) <= people:
                    errors.append(f"{at}: unknown reactor in {r.by}")
            for login in MENTION.findall(m.text):
                if login not in people and login != cfg.agent.login and login not in ("channel", "here"):
                    errors.append(f"{at}: @{login} is not a person")
            errors += self._check_placeholders(m.text, at, when=m.at)
        return errors

    def opened(self, repo: str, wid: str) -> dict[str, datetime]:
        """When a planned item's issue and PR open, once its code is written."""
        m = self.code(repo, wid) if self.path(f"code:{repo}:{wid}").exists() else None
        out = {}
        if m and m.issue:
            out["issue"] = m.issue.at
        if m and m.pr:
            out["pr"] = m.pr.at
            if m.pr.merged_at:
                out["merged"] = m.pr.merged_at
        elif m and m.commits:
            out["pushed"] = m.commits[-1].at
        return out

    def _check_placeholders(self, text: str, at: str, when: datetime | None = None) -> list[str]:
        errors = []
        for kind, repo, wid in PLACEHOLDER.findall(text):
            wp = self.work(repo)
            item = next((i for i in wp.items if i.id == wid), None) if wp else None
            if item is None:
                errors.append(f"{at}: {{{{{kind}:{repo}/{wid}}}}} names no planned work")
            elif kind.startswith("pr") and not item.pr:
                errors.append(f"{at}: {repo}/{wid} has no PR")
            elif kind.startswith("issue") and not item.issue:
                errors.append(f"{at}: {repo}/{wid} has no issue")
            elif when is not None:
                t = self.opened(repo, wid).get(kind.split("-")[0])
                if t is not None and when < t:
                    errors.append(f"{at}: links {repo}/{wid}'s {kind.split('-')[0]} before it is opened "
                                  f"({t.isoformat()})")
        return errors

    def _check_scenario(self, sid: str, sp: ScenarioPlan) -> ScenarioPlan:
        cfg = self.config
        sc = next(s for s in cfg.scenarios if s.id == sid)
        errors = []
        if sp.id != sid or sp.kind != sc.kind:
            errors.append(f"id/kind must be {sid}/{sc.kind}")
        weeks = cfg.weeks()
        if sc.kind == "bug":
            if not sp.cause:
                errors.append("cause: a bug needs the change that causes it")
            elif sp.cause.repo not in {r.name for r in cfg.repos}:
                errors.append(f"cause.repo: unknown repo {sp.cause.repo}")
            elif sp.cause.week not in weeks[1:]:
                errors.append(f"cause.week: must be one of {weeks[1]}..{weeks[-1]}")
            if not TEST_DEFINITION.search(sp.hidden_test):
                errors.append("hidden_test: a bug needs a test, in the repo's test framework, that fails until it "
                              "is fixed")
        elif sp.cause:
            errors.append("cause: only bugs have a cause")
        if not sp.signals:
            errors.append("signals: at least one")
        if not sp.expected:
            errors.append("expected: at least one")
        lo = week_bounds(sp.cause.week)[0] if sp.cause else cfg.history.start
        for m in sp.signals:  # placeholders aren't allowed yet: work plans come after scenarios
            if PLACEHOLDER.search(m.text):
                errors.append(f"signal {m.id or m.text[:30]!r}: no {{{{pr:...}}}} links in scenarios")
        errors += [e for e in self._check_messages(sp.signals, "signals", lo=lo, hi=cfg.history.now)
                   if "names no planned work" not in e]
        if errors:
            raise Invalid(errors)
        return sp

    def _check_work(self, repo: str, wp: WorkPlan) -> tuple[WorkPlan, list[str]]:
        cfg = self.config
        rc = next(r for r in cfg.repos if r.name == repo)
        people, weeks = self._people(), cfg.weeks()
        errors, warnings = [], []
        if wp.repo != repo:
            errors.append(f"repo must be {repo}")
        ids = [i.id for i in wp.items]
        if len(set(ids)) != len(ids):
            errors.append("items: ids must be unique")
        for i in wp.items:
            if not re.fullmatch(r"[\w.-]+", i.id):
                errors.append(f"{i.id}: ids may use letters, digits, '.', '_' and '-'")
            if i.week not in weeks:
                errors.append(f"{i.id}: week {i.week} is outside the history ({weeks[0]}..{weeks[-1]})")
            if i.author not in people or not set(i.reviewers) <= people:
                errors.append(f"{i.id}: unknown author or reviewer")
            if not i.pr and i.merged is False and not i.issue:
                errors.append(f"{i.id}: unmerged work needs a PR, or an issue for issue-only items")
            if i.task is not None:
                if i.task not in {t.id for t in cfg.tasks}:
                    errors.append(f"{i.id}: no task {i.task}")
                elif i.scenario and cfg.task_of(i.scenario) != i.task:
                    errors.append(f"{i.id}: scenario {i.scenario} is in task {cfg.task_of(i.scenario)}, "
                                  f"not {i.task}")
        ordered = self.ordered(wp)
        if ordered and not self.seed(repo) and (ordered[0].pr or not ordered[0].merged):
            errors.append("the first item creates the repo: push it straight to the default branch "
                          "(pr: false, merged: true)")
        for s in cfg.scenarios:
            sp = self.scenario(s.id)
            if sp and sp.cause and sp.cause.repo == repo:
                hit = next((i for i in wp.items if i.id == sp.cause.work_id), None)
                if not hit or hit.week != sp.cause.week or hit.scenario != s.id or not hit.merged:
                    errors.append(f"scenario {s.id}: include item {sp.cause.work_id} in week {sp.cause.week}, "
                                  f"merged, with scenario: {s.id}")
        n_weeks = len(weeks)
        prs = sum(1 for i in wp.items if i.pr)
        issues = sum(1 for i in wp.items if i.issue)
        for what, got, per in (("PRs", prs, rc.prs_per_week), ("issues", issues, rc.issues_per_week)):
            want = per * n_weeks
            if want and not 0.6 * want <= got <= 1.4 * want:
                errors.append(f"{got} {what} over {n_weeks} weeks; config asks for about {want:.0f}")
        unmerged = sum(1 for i in wp.items if i.pr and not i.merged)
        if prs >= 10 and unmerged == 0:
            warnings.append("every PR merges; real teams leave some open or abandon them")
        if errors:
            raise Invalid(errors)
        return wp, warnings

    # ---- code --------------------------------------------------------------------

    def seed(self, repo: str) -> dict[str, str]:
        """The repo's seed files (its first commit), or {} if it has no seed. Binary files are skipped."""
        cfg = next((r for r in self.config.repos if r.name == repo), None)
        if cfg is None or not cfg.seed:
            return {}
        if not hasattr(self, "_seeds"):
            self._seeds: dict[str, dict[str, str]] = {}
        if repo not in self._seeds:
            base, files = self.root / cfg.seed, {}
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    try:
                        files[p.relative_to(base).as_posix()] = p.read_text()
                    except UnicodeDecodeError:
                        continue
            self._seeds[repo] = files
        return self._seeds[repo]

    def snapshot(self, repo: str, *, upto: str | None = None, until: datetime | None = None,
                 task: str | None | type = ...) -> dict[str, str]:
        """The repo's default branch, in memory: its seed, then every merged item before ``upto``
        (all if None) that merged before ``until`` (any time if None).

        With tasks, it is one task's view: the shared history plus ``task``'s own items. By default the
        view of ``upto``'s task, so an item is written against the world it will live in; else the shared
        history alone."""
        files: dict[str, str] = dict(self.seed(repo))
        wp = self.work(repo)
        if task is ...:
            hit = next((i for i in wp.items if i.id == upto), None) if wp and upto else None
            task = self.item_task(hit) if hit else None
        for item in self.ordered(wp) if wp else []:
            if item.id == upto:
                break
            if not self.in_view(item, task):
                continue
            m = self.code(repo, item.id)
            if m is None:
                break
            if not item.merged or not m.commits:
                continue
            if until is not None and (m.pr.merged_at if m.pr else m.commits[-1].at) >= until:
                continue
            for c in m.commits:
                for fc in c.files:
                    _safe_path(fc.path)
                    if fc.content is None:
                        files.pop(fc.path, None)
                    else:
                        files[fc.path] = fc.content
        return files

    def workspace(self, repo: str, upto: str | None = None) -> Path:
        """A working copy of snapshot(repo, upto=upto) on disk, for running tests."""
        ws = self.root / ".work" / repo
        if ws.exists():
            shutil.rmtree(ws)
        ws.mkdir(parents=True)
        for path, content in self.snapshot(repo, upto=upto).items():
            (ws / path).parent.mkdir(parents=True, exist_ok=True)
            (ws / path).write_text(content)
        return ws

    def corpus(self) -> str:
        """Everything the company's code and plans name: files, code, branches, commits, PRs, issues."""
        parts: list[str] = []
        for r in self.config.repos:
            parts += [f"{path}\n{text}" for path, text in self.seed(r.name).items()]
            wp = self.work(r.name)
            for item in wp.items if wp else []:
                parts += [item.title, item.summary]
                m = self.code(r.name, item.id)
                if m is None:
                    continue
                parts += [m.branch or "", *(c.message for c in m.commits)]
                parts += [f"{fc.path}\n{fc.content or ''}" for c in m.commits for fc in c.files]
                for x in (m.issue, m.pr):
                    if x:
                        parts += [x.title, x.body]
        return "\n".join(parts)

    def seed_at(self, repo: str) -> datetime | None:
        """When the seed lands on the default branch (before any planned work), or None without a seed."""
        return self.config.history.start + timedelta(hours=1) if self.seed(repo) else None

    def _last_merge(self, repo: str, before: str) -> datetime | None:
        wp, last = self.work(repo), self.seed_at(repo)
        hit = next((i for i in wp.items if i.id == before), None)
        task = self.item_task(hit) if hit else None
        for item in self.ordered(wp):
            if item.id == before:
                break
            if not self.in_view(item, task):
                continue
            m = self.code(repo, item.id)
            if m is None or not item.merged or not m.commits:
                continue
            last = m.pr.merged_at if m.pr else m.commits[-1].at
        return last

    def _check_code(self, repo: str, wid: str, data: Any) -> tuple[Milestone, list[str]]:
        item = next(i for i in self.work(repo).items if i.id == wid)
        if isinstance(data, dict):
            data = {"id": f"{repo}/{wid}", "repo": repo, "summary": item.summary,
                    **{k: v for k, v in data.items() if k not in ("id", "repo", "summary")}}
            data = self._resolve_edits(repo, wid, data)
        m = _model(Milestone, data)
        people, errors, warnings = self._people(), [], []
        lo, hi = week_bounds(item.week)
        after = self._last_merge(repo, wid)
        if item.issue != bool(m.issue):
            errors.append("issue: the plan says " + ("open an issue" if item.issue else "no issue"))
        if item.pr != bool(m.pr):
            errors.append("pr: the plan says " + ("open a PR" if item.pr else "push straight to the default branch"))
        if m.pr and bool(m.pr.merged_by) != item.merged:
            errors.append("pr.merged_by: the plan says " + ("merge it" if item.merged else "leave it unmerged"))
        if m.pr and not m.branch:
            errors.append("branch: a PR needs a branch")
        if not m.pr and m.branch:
            errors.append("branch: direct pushes go to the default branch; use branch: null")
        if (item.pr or item.merged) and not m.commits:
            errors.append("commits: at least one")
        times = [*(c.at for c in m.commits)]
        if m.issue:
            times.append(m.issue.at)
        if m.pr:
            times += [m.pr.at, *(c.at for c in m.pr.comments), *(r.at for r in m.pr.reviews)]
            if m.pr.merged_at:
                times.append(m.pr.merged_at)
        for t in times:
            if not lo <= t < hi + timedelta(days=4):
                errors.append(f"time {t.isoformat()} is outside week {item.week} (merges may spill a few days)")
        late = [t for t in times if t > self.config.history.now]
        if late:
            errors.append(f"time {max(late).isoformat()} is after the history ends "
                          f"({self.config.history.now.isoformat()})")
        weekend = sorted({t.astimezone(self._tz()).date().isoformat() for t in times
                          if t.astimezone(self._tz()).weekday() >= 5})
        if weekend:
            warnings.append(f"times on a weekend ({', '.join(weekend)}): fine for a rare late fix, odd for routine work")
        if m.commits and after and m.commits[0].at <= after:
            errors.append(f"first commit must come after the previous merge into the default branch "
                          f"({after.isoformat()}), so it builds on that code")
        if m.pr and m.commits and m.pr.at < m.commits[0].at:
            errors.append("pr.at: open the PR after its first commit")
        if m.pr and m.pr.merged_at and m.pr.merged_at < max(c.at for c in m.commits):
            errors.append("pr.merged_at: merge after the last commit")
        who = [c.author for c in m.commits] + ([m.issue.author, *m.issue.assignees] if m.issue else [])
        if m.pr:
            who += [m.pr.author, *(c.author for c in m.pr.comments), *(r.author for r in m.pr.reviews)]
            who += [m.pr.merged_by] if m.pr.merged_by else []
        for login in who:
            if login not in people:
                errors.append(f"unknown person {login}")
        for text in [m.issue.body if m.issue else "", m.pr.body if m.pr else "",
                     *(c.body for c in (m.pr.comments if m.pr else [])), *(r.body for r in (m.pr.reviews if m.pr else []))]:
            errors += self._check_placeholders(text, "text")
        if errors:
            raise Invalid(errors)

        # Apply to a working copy and run the repo's tests after each commit.
        rc = next(r for r in self.config.repos if r.name == repo)
        ws = self.workspace(repo, upto=wid)
        changed: list[str] = []
        for c in m.commits:
            _apply(ws, c.files)
            changed += [fc.path for fc in c.files if fc.path not in changed]
            ok, out = run_tests(ws, rc.test_command, changed)
            if not ok:
                raise Invalid([f"tests fail after commit {c.message.splitlines()[0]!r}:\n{out}"])
        if item.scenario:
            sp = self.scenario(item.scenario)
            if sp and sp.hidden_test:
                rel = hidden_path(rc, item.scenario)
                hidden = ws / rel
                hidden.parent.mkdir(parents=True, exist_ok=True)
                hidden.write_text(sp.hidden_test)
                ok, out = run_tests(ws, f"{rc.test_command} {shlex.quote(rel)}", [*changed, rel])
                hidden.unlink()
                if ok:
                    raise Invalid([f"the scenario's hidden test passes after this change, so the bug isn't "
                                   f"there. It must fail until the bug is fixed:\n{out}"])
        return m, warnings

    def _resolve_edits(self, repo: str, wid: str, data: dict) -> dict:
        """Turn ``edits`` (exact search and replace) into full file contents.

        A file change may give ``edits: [{old, new}, ...]`` instead of ``content``. Each ``old``
        must occur exactly once in the file as it stands: the repo before this item, plus the
        answer's earlier commits and edits.
        """
        commits = data.get("commits")
        if not isinstance(commits, list):
            return data
        files = self.snapshot(repo, upto=wid)
        errors: list[str] = []
        out = []
        for ci, c in enumerate(commits):
            if not isinstance(c, dict) or not isinstance(c.get("files"), list):
                out.append(c)
                continue
            changes = []
            for fc in c["files"]:
                if not isinstance(fc, dict) or "edits" not in fc:
                    if isinstance(fc, dict) and "path" in fc:
                        if fc.get("content") is None:
                            files.pop(fc["path"], None)
                        else:
                            files[fc["path"]] = fc["content"]
                    changes.append(fc)
                    continue
                path = fc.get("path", "")
                if "content" in fc:
                    errors.append(f"commit {ci} {path}: give content or edits, not both")
                    continue
                if path not in files:
                    errors.append(f"commit {ci} {path}: edits need an existing file; give content to create it")
                    continue
                text = files[path]
                for ei, e in enumerate(fc["edits"] or []):
                    old, new = (e or {}).get("old", ""), (e or {}).get("new", "")
                    n = text.count(old) if old else 0
                    if n != 1:
                        errors.append(f"commit {ci} {path} edit {ei}: old text found {n} times, must be exactly "
                                      f"once (copy it from the file, with enough lines to be unique)")
                        continue
                    text = text.replace(old, new)
                files[path] = text
                changes.append({"path": path, "content": text})
            out.append({**c, "files": changes})
        if errors:
            raise Invalid(errors)
        return {**data, "commits": out}

    def _drop_code_after(self, repo: str, wid: str) -> None:
        """Later items were written against a snapshot holding this one: they must be rewritten. A task's
        own item is only in that task's snapshots, so the shared items and other tasks' items stay."""
        wp, seen = self.work(repo), False
        hit = next(i for i in wp.items if i.id == wid)
        own = self.item_task(hit)
        for item in self.ordered(wp):
            if seen and (own is None or self.item_task(item) == own):
                self.path(f"code:{repo}:{item.id}").unlink(missing_ok=True)
            seen = seen or item.id == wid

    # ---- slack -------------------------------------------------------------------

    def _check_slack(self, channel: str, week: str, sw: SlackWeek) -> tuple[SlackWeek, list[str]]:
        cfg = self.config
        lo, hi = week_bounds(week)
        lo, hi = max(lo, cfg.history.start), min(hi, cfg.history.now)
        errors = []
        if sw.channel != channel or sw.week != week:
            errors.append(f"channel/week must be {channel}/{week}")
        errors += self._check_messages(sw.messages, f"#{channel} {week}", lo=lo, hi=hi, channel=channel)
        corpus = self.corpus()
        for i, m in enumerate(sw.messages):
            missing = unknown_code(m.text, corpus)
            if missing:
                errors.append(f"#{channel} {week} message {i} ({m.id or m.text[:30]!r}): names code that doesn't "
                              f"exist anywhere in the repos, PRs or plans: {', '.join(missing)}. Talk about code "
                              f"from the codebase outline in the context, or don't put it in backticks")
        target = self.slack_target(channel, week)
        if target and not 0.65 * target <= len(sw.messages) <= 1.35 * target:
            errors.append(f"{len(sw.messages)} messages; this week needs about {target} (65%..135%)")
        if errors:
            raise Invalid(errors)
        warnings = []
        tz, (h0, h1) = self._tz(), cfg.company.workday
        off = sum(1 for m in sw.messages if not (m.at.astimezone(tz).weekday() < 5 and h0 <= m.at.astimezone(tz).hour < h1))
        if sw.messages and off / len(sw.messages) > 0.15:
            warnings.append(f"{off} of {len(sw.messages)} messages are outside working hours ({h0}:00-{h1}:00 "
                            f"{cfg.company.timezone}, Mon-Fri)")
        return sw, warnings

    def slack_target(self, channel: str, week: str) -> int:
        sk, cfg = self.skeleton(), self.config
        ch = next(c for c in sk.channels if c.name == channel)
        lo, hi = week_bounds(week)
        lo, hi = max(lo, cfg.history.start), min(hi, cfg.history.now)
        frac = max(0.0, (hi - lo).total_seconds()) / (7 * 86400)
        return round(ch.messages_per_week * frac)

    # ---- whole-draft report --------------------------------------------------------

    def task_problems(self) -> list[str]:
        """What would let one task's world leak into another's, or break its scenarios.

        - A planted change must survive: no later shared commit may touch its files (a shared
          commit holds whole files, so it would silently undo the plant in that task's world).
        - Shared code (PRs, issues, commits) never links a task's own work: it would dangle elsewhere.
        - A bug's cause merges, and its signals land, before its task launches."""
        cfg, out = self.config, []
        launch = {t.id: t.launch for t in cfg.tasks}
        owner: dict[str, str | None] = {}  # repo/work_id -> task (None: shared), across every repo
        for r in cfg.repos:
            wp = self.work(r.name)
            for i in wp.items if wp else []:
                owner[f"{r.name}/{i.id}"] = self.item_task(i)
        for r in cfg.repos:
            wp = self.work(r.name)
            if not wp:
                continue
            items = self.ordered(wp)
            task_ids = {i.id: self.item_task(i) for i in items}
            for n, item in enumerate(items):
                m = self.code(r.name, item.id) if self.path(f"code:{r.name}:{item.id}").exists() else None
                if m is None:
                    continue
                own = task_ids[item.id]
                for kind, repo, wid in PLACEHOLDER.findall(_links(m)):
                    other = owner.get(f"{repo}/{wid}")
                    if other is not None and other != own:
                        out.append(f"{r.name}/{item.id} links {repo}/{wid}, which only task {other}'s world has")
                if own is None:
                    continue
                if item.merged and m.pr and m.pr.merged_at and item.scenario and m.pr.merged_at > launch[own]:
                    out.append(f"{r.name}/{item.id} merges after task {own} launches")
                touched = {fc.path for c in m.commits for fc in c.files}
                for later in items[n + 1:]:
                    if task_ids[later.id] is not None:
                        continue
                    lm = self.code(r.name, later.id) if self.path(f"code:{r.name}:{later.id}").exists() else None
                    hit = sorted(touched & {fc.path for c in (lm.commits if lm else []) for fc in c.files})
                    if hit:
                        out.append(f"{r.name}/{later.id} (shared) rewrites {', '.join(hit[:3])}, which task "
                                   f"{own}'s {item.id} changed: that task's world would lose the change")
        sk = self.skeleton()
        for c in sk.channels if sk else []:
            for w in cfg.weeks():
                sw = self.slack_week(c.name, w)
                for m in sw.messages if sw else []:
                    hits = sorted({owner[f"{repo}/{wid}"] for _, repo, wid in PLACEHOLDER.findall(m.text)
                                   if owner.get(f"{repo}/{wid}")})
                    if len(hits) > 1:
                        out.append(f"#{c.name} {w} message {m.id or m.text[:30]!r} links work of tasks {hits}: "
                                   f"it can only be in one task's world")
        for t in cfg.tasks:
            for sid in t.scenarios:
                sp = self.scenario(sid)
                for sig in sp.signals if sp else []:
                    if sig.at > t.launch:
                        out.append(f"scenario {sid}: signal {sig.id} lands after task {t.id} launches")
        return out

    def check(self) -> dict:
        """Re-validate every file and count what the world will hold."""
        problems: list[str] = []
        for t in self.tasks():
            if t.status != "done":
                continue
            try:
                content = yaml.safe_load(self.path(t.id).read_text())
                kind, *rest = t.id.split(":")
                if kind == "skeleton":
                    self._check_skeleton(_model(Skeleton, content))
                elif kind == "scenario":
                    self._check_scenario(rest[0], _model(ScenarioPlan, content))
                elif kind == "work":
                    self._check_work(rest[0], _model(WorkPlan, content))
                elif kind == "slack":
                    self._check_slack(rest[0], rest[1], _model(SlackWeek, content))
                # code was tested on submit; re-running every repo's tests here is `world author build`'s job
            except Invalid as e:
                problems += [f"{t.id}: {err}" for err in e.errors]
        if self.config.tasks:
            problems += self.task_problems()
        ts = self.tasks()
        counts: dict[str, Any] = {"slack_messages": 0, "prs": 0, "issues": 0, "commits": 0}
        per_week: dict[str, int] = {}
        for t in ts:
            if t.status != "done":
                continue
            kind, *rest = t.id.split(":")
            if kind == "slack":
                sw = self.slack_week(rest[0], rest[1])
                counts["slack_messages"] += len(sw.messages)
                per_week[rest[1]] = per_week.get(rest[1], 0) + len(sw.messages)
            elif kind == "code":
                m = self.code(rest[0], rest[1])
                counts["prs"] += bool(m.pr)
                counts["issues"] += bool(m.issue)
                counts["commits"] += len(m.commits)
            elif kind == "scenario":
                counts["slack_messages"] += len(self.scenario(rest[0]).signals)
        remaining = sum(1 for t in ts if t.status != "done")
        return {"problems": problems, "remaining_tasks": remaining, "counts": counts,
                "slack_messages_per_week": per_week, "ready_to_build": not problems and remaining == 0}


def _links(m: Milestone) -> str:
    """The text of a milestone that can link other work."""
    parts = [c.message for c in m.commits]
    for x in (m.issue, m.pr):
        if x:
            parts += [x.title, x.body]
    if m.pr:
        parts += [c.body for c in m.pr.comments] + [r.body for r in m.pr.reviews]
    return "\n".join(parts)


def _safe_path(p: str) -> None:
    if ".." in Path(p).parts or Path(p).is_absolute():
        raise Invalid([f"bad path {p}"])


def _apply(path: Path, files) -> None:
    for fc in files:
        target = path / fc.path
        _safe_path(fc.path)
        if fc.content is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(fc.content)


# Never part of a seed: VCS data, caches, installed dependencies and build output.
SEED_IGNORE = (".git", "__pycache__", "*.pyc", ".pytest_cache", ".venv", "*.db", "node_modules", ".next",
               ".turbo", "dist", "coverage", ".DS_Store")
# A test definition in a common framework: pytest, vitest/jest/mocha, Go, Rust.
TEST_DEFINITION = re.compile(r"def test|\b(?:test|it)(?:\.\w+)?\s*\(|func Test|#\[test\]")
TEST_FILE = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.(py|go)$|[^/]*\.(test|spec)\.[cm]?[jt]sx?$)")


def run_tests(path: Path, command: str, changed: list[str] | None = None) -> tuple[bool, str]:
    """Run the repo's test command in a working copy. ``changed`` (paths) goes to the command as
    WORLD_CHANGED_FILES, as CI does, so a big repo can run only the tests a change affects."""
    if not any(TEST_FILE.search(p.relative_to(path).as_posix()) for p in path.rglob("*") if p.is_file()):
        return True, "no tests yet"
    env = {**os.environ}
    if changed:
        env["WORLD_CHANGED_FILES"] = "\n".join(changed)
    try:
        p = subprocess.run(command, shell=True, cwd=path, capture_output=True, text=True, timeout=600, env=env)
    except subprocess.TimeoutExpired:
        return False, "tests timed out after 600s"
    out = (p.stdout + p.stderr).strip()
    return p.returncode in (0, 5), "\n".join(out.splitlines()[-60:])  # 5: no tests collected


def as_json(obj: Any) -> str:
    return json.dumps(obj, indent=1, default=str)
