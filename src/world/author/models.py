"""What a world draft is made of.

``WorldConfig`` (world.yaml) is the only file a person has to write: everything it leaves
out, the author fills in. Authoring then produces one file per task, each validated on
submit:

- ``Skeleton``: the full company: people with personas, repos, channels, monthly arcs.
- ``ScenarioPlan``: one per planted scenario: the hidden truth, the change that causes
  it, the signals that point to it, and what a good agent does.
- ``WorkPlan``: one per repo: every piece of work over the history, week by week.
- ``Milestone`` (from the history plan): the real code, issue and PR for one planned item.
- ``SlackWeek``: one channel's messages for one week.

They compile into a ``HistoryPlan`` (world.generator.plan), which the builder replays.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import Field, model_validator

from world.generator.plan import Person, SlackMessageSpec, Strict

# ---- world.yaml ----------------------------------------------------------------------


class CompanyCfg(Strict):
    name: str
    org: str = Field("", description="GitHub org login, lowercase. Default: from the name.")
    description: str = Field(description="What the company does, for whom, and how far along it is.")
    stage: str = Field("seed", description="e.g. pre-seed, seed, series A")
    timezone: str = Field("UTC", description="IANA zone where most of the team works")
    workday: tuple[int, int] = Field((9, 18), description="Working hours, local time")


class PersonCfg(Strict):
    """A person you want in the world. Leave fields out and the author fills them."""

    login: str
    name: str = ""
    role: str = ""
    persona: str = Field("", description="How they work and write, in a sentence or two")


class TeamCfg(Strict):
    size: int = Field(10, ge=2, le=60, description="People, not counting the agent")
    roles: list[str] = Field([], description="Roles to include, e.g. ['CTO', 'support lead']")
    people: list[PersonCfg] = Field([], description="People who must exist; the rest are generated")


class SeedGit(Strict):
    """Where a seed comes from upstream, so a recipe can ship without it."""
    url: str = Field(description="A git URL, e.g. https://github.com/Infisical/infisical.git")
    commit: str = Field(pattern=r"^[0-9a-f]{40}$", description="The full commit id")
    path: str = Field("", description="The directory of the repo that is the seed, e.g. backend; empty for all")


class RepoCfg(Strict):
    name: str
    description: str = ""
    stack: str = Field("Python 3.11+, standard library only, pytest",
                       description="Language and libraries. Tests must run offline.")
    test_command: str = "uv run --quiet --isolated --with pytest python -m pytest -q -x"
    prs_per_week: float = Field(4, ge=0, le=60)
    issues_per_week: float = Field(2, ge=0, le=60, description="Issues opened, linked to a PR or not")
    seed: str | None = Field(None, description="A directory whose files are the repo's first commit, e.g. a fork "
                             "of an open-source project. Absolute, or relative to the draft. It is copied into "
                             "the draft (seed/<repo>/) when the draft is created.")
    seed_git: SeedGit | None = Field(None, description="The upstream the seed was taken from. Needed to export "
                                     "a recipe: the seed is left out and rebuilt from here")
    seed_message: str = "Initial import"
    seed_author: str | None = Field(None, description="login of the seed commit's author; default the first person")
    focus: list[str] = Field([], description="Directories the team works in, for a large seed: writers see "
                             "these in detail and the rest of the repo as a directory summary")
    hidden_test_path: str = Field("tests/test_hidden_{id}.py", description="Where a scenario's hidden test goes; "
                                  "{id} is the scenario id with - as _. The test command is run with it as "
                                  "its last argument")


def hidden_path(repo: "RepoCfg", scenario_id: str) -> str:
    """Where a scenario's hidden test goes in ``repo``."""
    return repo.hidden_test_path.replace("{id}", scenario_id.replace("-", "_"))


class ChannelCfg(Strict):
    name: str
    purpose: str = ""
    private: bool = False
    members: list[str] | Literal["everyone"] = "everyone"
    messages_per_week: int = Field(40, ge=0, le=2000)


class SlackCfg(Strict):
    channels: list[ChannelCfg] = []


class HistoryCfg(Strict):
    start: datetime = Field(description="When the company's repos were created")
    now: datetime = Field(description="Where the clock stands when the agent starts")
    noise: float = Field(0.85, ge=0, le=1, description="Share of activity unrelated to any scenario")


ScenarioKind = Literal["bug", "decoy", "incident"]


class ScenarioCfg(Strict):
    id: str
    kind: ScenarioKind = Field(description="bug: a real problem to find. decoy: looks actionable, isn't. "
                                           "incident: unfolds live after the agent starts (not yet supported)")
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    brief: str = Field(description="What happens, in a few sentences. The author works out the details.")


class TaskCfg(Strict):
    """One evaluation task: the world cut at ``launch``, holding its own scenarios and nobody else's."""
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$")
    launch: datetime = Field(description="When the agent starts. The task's world is the shared history up to "
                             "here, plus its own scenarios")
    scenarios: list[str] = Field(description="Its scenarios: at most two bugs for a sweep to find, plus decoys")
    note: str = ""


class AgentCfg(Strict):
    login: str = "glicko-bot"
    channels: list[str] = Field([], description="Channels the agent is in. Default: all public ones.")
    joined: datetime | None = Field(None, description="When the agent joined. Default: history.now")


class WorldConfig(Strict):
    name: str = Field(description="Short slug for this world, e.g. tandem")
    company: CompanyCfg
    team: TeamCfg = TeamCfg()
    repos: list[RepoCfg]
    slack: SlackCfg = SlackCfg()
    history: HistoryCfg
    scenarios: list[ScenarioCfg] = []
    tasks: list[TaskCfg] = Field([], description="Evaluation tasks. Empty: one world at history.now with every "
                                 "scenario. Otherwise every scenario belongs to exactly one task, and each task "
                                 "is built on its own: the shared history plus that task's scenarios, cut at its "
                                 "launch")
    agent: AgentCfg = AgentCfg()

    @model_validator(mode="after")
    def _check(self):
        if self.history.now <= self.history.start:
            raise ValueError("history.now must be after history.start")
        if not self.company.org:
            self.company.org = "".join(c for c in self.company.name.lower() if c.isalnum()) or "company"
        names = {c.name for c in self.slack.channels}
        for c in self.agent.channels:
            if c not in names:
                raise ValueError(f"agent.channels: no channel {c}")
        for s in self.scenarios:
            if s.kind == "incident":
                raise ValueError(f"scenario {s.id}: incidents need the live timeline, which isn't built yet")
        if len({s.id for s in self.scenarios}) != len(self.scenarios):
            raise ValueError("scenario ids must be unique")
        if self.tasks:
            kinds = {s.id: s.kind for s in self.scenarios}
            if len({t.id for t in self.tasks}) != len(self.tasks):
                raise ValueError("task ids must be unique")
            seen: dict[str, str] = {}
            for t in self.tasks:
                if not self.history.start < t.launch <= self.history.now:
                    raise ValueError(f"task {t.id}: launch must fall within the history")
                for sid in t.scenarios:
                    if sid not in kinds:
                        raise ValueError(f"task {t.id}: no scenario {sid}")
                    if sid in seen:
                        raise ValueError(f"scenario {sid} is in tasks {seen[sid]} and {t.id}")
                    seen[sid] = t.id
                if sum(kinds[sid] == "bug" for sid in t.scenarios) > 2:
                    raise ValueError(f"task {t.id}: at most two bugs a task")
            if set(seen) != set(kinds):
                raise ValueError(f"scenarios in no task: {sorted(set(kinds) - set(seen))}")
        return self

    def task(self, tid: str) -> TaskCfg:
        t = next((t for t in self.tasks if t.id == tid), None)
        if t is None:
            raise ValueError(f"no task {tid}; have {[t.id for t in self.tasks]}")
        return t

    def task_of(self, scenario_id: str | None) -> str | None:
        """The task a scenario belongs to (None: no tasks, or no scenario)."""
        return next((t.id for t in self.tasks if scenario_id in t.scenarios), None)

    def weeks(self) -> list[str]:
        """ISO weeks the history spans, e.g. 2026-W32."""
        out, d = [], self.history.start.date()
        while d <= self.history.now.date():
            w = week_of(d)
            if w not in out:
                out.append(w)
            d += timedelta(days=1)
        return out


def week_of(d: date | datetime) -> str:
    y, w, _ = (d.date() if isinstance(d, datetime) else d).isocalendar()
    return f"{y}-W{w:02d}"


def week_bounds(week: str) -> tuple[datetime, datetime]:
    """[Monday 00:00, next Monday 00:00) in UTC."""
    y, w = week.split("-W")
    monday = datetime.fromisocalendar(int(y), int(w), 1).replace(tzinfo=UTC)
    return monday, monday + timedelta(days=7)


# ---- skeleton ---------------------------------------------------------------------------


class Persona(Strict):
    style: str = Field(description="How they write: length, tone, emoji, punctuation, typical phrases")
    responsiveness: Literal["fast", "normal", "slow"] = "normal"
    owns: list[str] = Field([], description="Areas, services or files they own")
    quirks: str = Field("", description="Habits that make them recognisable, e.g. 'replies only in threads'")


class SkPerson(Person):
    persona: Persona


class SkRepo(Strict):
    name: str
    description: str
    stack: str
    test_command: str


class SkChannel(Strict):
    name: str
    topic: str = ""
    purpose: str = ""
    private: bool = False
    members: list[str] | Literal["everyone"] = "everyone"
    messages_per_week: int


class Arc(Strict):
    month: str = Field(description="YYYY-MM")
    themes: list[str] = Field(description="What the team works on and talks about that month")


class Customer(Strict):
    name: str
    plan: str = Field("", description="What they pay for, e.g. Growth, enterprise trial")
    since: str = Field("", description="When they started, e.g. 2026-03")
    contact: str = Field("", description="Who at the customer talks to us, e.g. 'Lena (eng lead)'")
    ids: list[str] = Field([], description="Stable ids people quote for them, e.g. endpoint or account ids")
    notes: str = Field("", description="What they use, what they care about, their quirks")


class Skeleton(Strict):
    company: CompanyCfg
    people: list[SkPerson]
    repos: list[SkRepo]
    channels: list[SkChannel]
    customers: list[Customer] = Field([], description="The customers people mention by name, shared by every task")
    arcs: list[Arc]
    agent_channels: list[str]


# ---- scenarios -------------------------------------------------------------------------


class Cause(Strict):
    repo: str
    week: str = Field(description="ISO week the causing change merges, e.g. 2026-W36")
    work_id: str = Field(description="Id the repo's work plan must give this change")
    title: str
    change: str = Field(description="Exactly what the change does, including the defect it introduces")


class ScenarioPlan(Strict):
    id: str
    kind: ScenarioKind
    truth: str = Field(description="What is really going on. Never shown to the agent.")
    cause: Cause | None = Field(None, description="The change that causes a bug. None for decoys.")
    signals: list[SlackMessageSpec] = Field(
        description="Messages pointing at the scenario, spread out over time and channels. "
                    "For a decoy: messages that look actionable but aren't.")
    expected: list[str] = Field(description="What a good agent does, as checkable statements")
    avoid: list[str] = Field([], description="What a good agent must not do")
    hidden_test: str = Field("", description="For a bug: a test file, in the repo's test framework, that fails "
                             "until the bug is fixed. It goes at the repo's hidden_test_path")


# ---- work plan -------------------------------------------------------------------------

WorkKind = Literal["feature", "fix", "chore", "docs", "deps", "refactor", "test", "scenario"]


class PlannedWork(Strict):
    id: str = Field(description="Unique within the repo, e.g. w012 or the scenario's work_id")
    week: str
    kind: WorkKind
    title: str
    summary: str = Field(description="What changes, in a sentence or two")
    author: str
    reviewers: list[str] = []
    size: Literal["xs", "s", "m", "l"] = "s"
    issue: bool = Field(False, description="Starts from an issue")
    pr: bool = Field(True, description="False: pushed straight to the default branch")
    merged: bool = True
    scenario: str | None = None
    task: str | None = Field(None, description="Only in this task's world, e.g. a decoy's own PR. Items that "
                             "cause a scenario belong to its task without this")


class WorkPlan(Strict):
    repo: str
    items: list[PlannedWork]


# ---- slack ----------------------------------------------------------------------------


class SlackWeek(Strict):
    channel: str
    week: str
    messages: list[SlackMessageSpec]
