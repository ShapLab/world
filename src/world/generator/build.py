"""Build a world from a HistoryPlan.

Every action in the plan (open issue, commit, open PR, comment, review,
merge) is put on one timeline and replayed in time order against the
GitHub service, with the virtual clock set to each action's time. So
parallel PRs interleave the way they would have in reality, CI runs on
every PR push, and the events the build produces look like real ones.
History events are marked delivered: the agent only hears about what
happens after ``plan.now``.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from world.apps.github.ci import CI
from world.apps.github.service import GitHub
from world.apps.slack.service import Slack
from world.core.world import World, iso
from world.generator.plan import HistoryPlan, Milestone


class BuildError(RuntimeError):
    pass


PLACEHOLDER = re.compile(r"\{\{(pr|issue|pr-url|issue-url):([\w.-]+/[\w.-]+)\}\}")


@dataclass(order=True)
class Action:
    at: datetime
    seq: int
    label: str = field(compare=False)
    run: Callable[[], None] = field(compare=False)


def build(plan: HistoryPlan, out: Path | str, *, ci_mode: str = "local",
          log: Callable[[str], None] = print) -> World:
    world = World.create(out, name=plan.company.name, start=plan.start, agent_login=plan.agent_login)
    gh = GitHub(world)
    ci = CI(ci_mode, background=False).attach(gh)

    for p in plan.people:
        gh.ensure_user(p.login, p.name, p.email)
    gh.ensure_user(plan.agent_login, plan.agent_login, f"{plan.agent_login}@bots.world", type="Bot")
    for r in plan.repos:
        gh.create_repo(plan.company.org, r.name, r.description, r.default_branch)
    slack = Slack(world)
    for p in plan.people:
        slack.ensure_user(p.login, p.name, p.email, p.role.split(".")[0])
    slack.ensure_user(plan.agent_login, plan.agent_login, f"{plan.agent_login}@bots.world", "Bot", is_bot=True)
    if plan.slack:
        everyone = [p.login for p in plan.people] + [plan.agent_login]
        creator = plan.people[0].login
        for ch in plan.slack.channels:
            slack.create_channel(creator, ch.name, private=ch.private, topic=ch.topic, purpose=ch.purpose,
                                 members=everyone if ch.members == "everyone" else ch.members)

    with tempfile.TemporaryDirectory(prefix="world-build-") as tmp:
        b = _Builder(plan, gh, Path(tmp), log)
        actions: list[Action] = []
        for m in plan.milestones:
            actions += b.actions_for(m, len(actions))
        if plan.slack:
            actions += _slack_actions(plan, slack, len(actions), b.resolve)
        actions.sort()
        if plan.until is not None:
            actions = [a for a in actions if a.at < plan.until]
        for a in actions:
            if a.at < world.now():
                raise BuildError(f"{a.label} at {iso(a.at)} is before the plan start")
            world.set_time(a.at)
            log(f"{iso(a.at)}  {a.label}")
            a.run()

    ci.wait()
    if plan.now < world.now():
        raise BuildError(f"plan.now {iso(plan.now)} is before the last action {world.now_iso()}")
    world.set_time(plan.now)
    with world.tx() as c:
        c.execute("UPDATE events SET delivered_at = ts WHERE delivered_at IS NULL")
        c.execute("DELETE FROM tool_calls")
    last = world.query_one("SELECT COALESCE(MAX(id), 0) AS n FROM events")["n"]
    world.update_meta(history_last_event=last)
    return world


class _Builder:
    def __init__(self, plan: HistoryPlan, gh: GitHub, tmp: Path, log):
        self.plan, self.gh, self.tmp, self.log = plan, gh, tmp, log
        self.people = {p.login: p for p in plan.people}
        self.clones: dict[str, Path] = {}
        self.issue_numbers: dict[str, int] = {}
        self.pr_numbers: dict[str, int] = {}

    def resolve(self, text: str) -> str:
        """{{pr:<repo>/<work-id>}} and friends: links to other work, by milestone id (<repo>/<work-id>)."""
        from world.apps.github.serialize import web

        def sub(m: re.Match) -> str:
            kind, mid = m.group(1), m.group(2)
            numbers = self.pr_numbers if kind.startswith("pr") else self.issue_numbers
            if mid not in numbers:
                raise BuildError(f"{m.group(0)} is referenced before that {kind.split('-')[0]} exists")
            n = numbers[mid]
            if kind.endswith("-url"):
                repo = mid.split("/")[0]
                return web(f"{self.plan.company.org}/{repo}/{'pull' if kind.startswith('pr') else 'issues'}/{n}")
            return f"#{n}"

        return PLACEHOLDER.sub(sub, text)

    # ---- git working copies ------------------------------------------------

    def clone(self, repo_name: str) -> Path:
        if repo_name not in self.clones:
            repo = self.gh.repo_row(self.plan.company.org, repo_name)
            path = self.tmp / repo_name
            subprocess.run(["git", "clone", "-q", str(self.gh.git(repo).path), str(path)], check=True,
                           capture_output=True)
            self.clones[repo_name] = path
        return self.clones[repo_name]

    def sh(self, cwd: Path, *args: str, env: dict | None = None) -> str:
        p = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **(env or {})},
                           capture_output=True, text=True)
        if p.returncode != 0:
            raise BuildError(f"git {' '.join(args)}: {p.stderr.strip()}")
        return p.stdout

    # ---- actions -----------------------------------------------------------

    def actions_for(self, m: Milestone, seq0: int) -> list[Action]:
        out: list[Action] = []

        def add(at, label, fn):
            out.append(Action(at, seq0 + len(out), f"[{m.id}] {label}", fn))

        repo = self.gh.repo_row(self.plan.company.org, m.repo)
        branch = m.branch or repo["default_branch"]

        if m.issue:
            iss = m.issue
            add(iss.at, f"issue: {iss.title}", lambda: self.issue_numbers.__setitem__(
                m.id, self.gh.create_issue(repo, iss.author, iss.title, self.resolve(iss.body), iss.labels,
                                           iss.assignees)["number"]))

        for i, c in enumerate(m.commits):
            add(c.at, f"commit {branch}: {c.message.splitlines()[0]}",
                lambda c=c, first=(i == 0): self.commit(repo, branch, c, new_branch=first and m.branch))

        if m.pr:
            pr = m.pr
            add(pr.at, f"PR: {pr.title}", lambda: self.open_pr(m, repo))
            for cm in pr.comments:
                add(cm.at, f"comment by {cm.author}",
                    lambda cm=cm: self.gh.create_comment(repo, self.pr_numbers[m.id], cm.author, self.resolve(cm.body)))
            for rv in pr.reviews:
                add(rv.at, f"review {rv.state} by {rv.author}",
                    lambda rv=rv: self.gh.create_review(repo, self.pr_numbers[m.id], rv.author,
                                                        event=rv.state, body=self.resolve(rv.body)))
            if pr.merged_by:
                add(pr.merged_at, f"merge by {pr.merged_by}", lambda: self.merge(m, repo))
        return out

    def commit(self, repo, branch: str, c, new_branch) -> None:
        path = self.clone(repo["name"])
        default = repo["default_branch"]
        self.sh(path, "fetch", "-q", "origin")
        remote_has = self.sh(path, "ls-remote", "--heads", "origin", branch).strip()
        if new_branch and not remote_has:
            base = f"origin/{default}" if self.sh(path, "ls-remote", "--heads", "origin", default).strip() else None
            if base:
                self.sh(path, "checkout", "-q", "-B", branch, base)
            else:
                self.sh(path, "checkout", "-q", "--orphan", branch)
        elif remote_has:
            self.sh(path, "checkout", "-q", "-B", branch, f"origin/{branch}")
        else:  # first commit on the default branch of an empty repo
            self.sh(path, "checkout", "-q", "--orphan", branch)
        for f in c.files:
            target = path / f.path
            if f.content is None:
                if target.exists():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f.content)
        self.sh(path, "add", "-A")
        person = self.people[c.author]
        env = {"GIT_AUTHOR_NAME": person.name, "GIT_AUTHOR_EMAIL": person.email,
               "GIT_AUTHOR_DATE": iso(c.at), "GIT_COMMITTER_NAME": person.name,
               "GIT_COMMITTER_EMAIL": person.email, "GIT_COMMITTER_DATE": iso(c.at)}
        self.sh(path, "commit", "-q", "--allow-empty", "-m", c.message, env=env)
        bare = self.gh.git(repo)
        before = bare.refs()
        self.sh(path, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        self.gh.record_push(repo, before, bare.refs(), c.author)

    def open_pr(self, m: Milestone, repo) -> None:
        pr = m.pr
        body = self.resolve(pr.body)
        if m.id in self.issue_numbers and f"#{self.issue_numbers[m.id]}" not in body:
            body = f"{body}\n\nCloses #{self.issue_numbers[m.id]}".strip()
        self.pr_numbers[m.id] = self.gh.open_pull(
            repo, pr.author, head=m.branch, base=repo["default_branch"], title=pr.title, body=body)["number"]

    def merge(self, m: Milestone, repo) -> None:
        self.gh.merge_pull(repo, self.pr_numbers[m.id], m.pr.merged_by, merge_method=m.pr.merge_method)
        if m.pr.delete_branch:
            self.gh.git(repo).delete_ref(f"refs/heads/{m.branch}")


def _slack_actions(plan: HistoryPlan, slack: Slack, seq0: int, resolve=lambda t: t) -> list[Action]:
    posted: dict[str, tuple[str, str]] = {}  # plan id -> (channel id, ts)
    out: list[Action] = []

    def post(msg):
        channel = msg.channel
        if channel.startswith("dm:"):
            channel = slack.open_dm(msg.author, [channel[3:]])["channel"]["id"]
        thread = posted[msg.thread][1] if msg.thread else None
        res = slack.post_message(msg.author, channel, slack.link_mentions(resolve(msg.text)), thread)
        if msg.id:
            posted[msg.id] = (res["channel"], res["ts"])
        for r in msg.reactions:
            for who in r.by:
                slack.react(who, res["channel"], res["ts"], r.name)

    for msg in plan.slack.messages:
        where = msg.channel if msg.channel.startswith("dm:") else f"#{msg.channel}"
        out.append(Action(msg.at, seq0 + len(out), f"[slack] {where} {msg.author}: {msg.text[:50]!r}",
                          lambda msg=msg: post(msg)))
    return out
