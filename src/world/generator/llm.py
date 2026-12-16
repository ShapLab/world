"""Generate a HistoryPlan with Claude.

Two stages, so each call stays focused:

1. Outline: company, people, repos and milestones (issues, PRs, reviews,
   commit messages and times), with no code.
2. Code: for each milestone in order, the full file contents of each commit,
   written against the repo as it stands after the previous milestones.
   Tests run after every milestone; on failure Claude sees the output and
   tries again.

The result is a plain HistoryPlan YAML to review and edit before building.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Callable, TypeVar

from pydantic import BaseModel, Field

from world.generator.plan import (
    CommitSpec,
    Company,
    FileChange,
    HistoryPlan,
    IssueSpec,
    Milestone,
    Person,
    RepoSpec,
    Strict,
)

MODEL = "claude-opus-5-5"
T = TypeVar("T", bound=BaseModel)

# ---- stage 1: outline ---------------------------------------------------------
# These models are what Claude fills in. They're kept flat and string-typed
# (times are ISO strings, "" means none) because structured outputs compile the
# schema into a grammar with a size limit; ``to_plan_parts`` converts them into
# the strict plan types, which validate times and enums.

TIME = "UTC time, ISO 8601, e.g. 2026-08-03T10:12:00Z"


class OPerson(Strict):
    login: str
    name: str
    email: str
    role: str
    bio: str


class OCompany(Strict):
    name: str
    org: str = Field(description="GitHub org login, lowercase")
    description: str


class ORepo(Strict):
    name: str
    description: str


class OIssue(Strict):
    author: str
    at: str = Field(description=TIME)
    title: str
    body: str
    labels: list[str]


class OComment(Strict):
    author: str
    at: str = Field(description=TIME)
    body: str


class OReview(Strict):
    author: str
    at: str = Field(description=TIME)
    state: str = Field(description="APPROVE, REQUEST_CHANGES or COMMENT")
    body: str


class CommitStub(Strict):
    author: str
    at: str = Field(description=TIME)
    message: str
    intent: str = Field(description="What this commit changes, specific enough for an engineer to write it.")


class PROutline(Strict):
    author: str
    at: str = Field(description=TIME)
    title: str
    body: str
    comments: list[OComment]
    reviews: list[OReview]
    merged_by: str = Field(description='login of who merged, or "" to leave the PR open')
    merged_at: str = Field(description=f'{TIME}, or "" if not merged')


class MilestoneOutline(Strict):
    id: str
    repo: str
    summary: str
    issue: OIssue | None
    branch: str = Field(description='PR branch name, or "" to push straight to the default branch')
    commits: list[CommitStub]
    pr: PROutline | None
    planted_problem: str = Field(description='If this milestone plants the hidden problem, what it is; else ""')


class Outline(Strict):
    company: OCompany
    people: list[OPerson]
    repos: list[ORepo]
    start: str = Field(description=TIME)
    now: str = Field(description=f"{TIME}. Where the clock stands after the history.")
    stack: str = Field(description="Language, layout and test command the code must follow.")
    milestones: list[MilestoneOutline]
    notes: str = Field(description="The planted problem in detail, how to fix it, and a hidden test.")


def _issue(o: OIssue | None) -> IssueSpec | None:
    return IssueSpec.model_validate(o.model_dump()) if o else None


def _pr(o: PROutline | None) -> dict | None:
    if o is None:
        return None
    d = o.model_dump()
    d["merged_by"] = d["merged_by"] or None
    d["merged_at"] = d["merged_at"] or None
    return d


OUTLINE_SYSTEM = """\
You design the past of a fictional software company, used as a test environment for an \
autonomous engineering agent. The agent will join the company after this history and must find \
real work in it, so realism matters more than polish.

Make the history feel like a real small team:
- Each person has a clear role, area of ownership and working style that shows in their commits, \
issues and reviews.
- Work is driven by issues and PRs. Reviews sometimes request changes, followed by a fix commit. \
Some issues stay open; not every review is an approval.
- Timestamps are in UTC, during working hours, and never go backwards within a milestone: \
issue, then commits, then PR, then comments/reviews (fix commits can come between reviews), then \
merge. A milestone's branch starts after the previous milestone merged.
- The first milestone pushes straight to the default branch (branch null, pr null).
- Commit messages are imperative and specific. Commit intents say exactly what code changes.
- The code stays small: plain Python 3.11+, standard library only, tests in tests/ run with pytest. \
Nothing needs a network, database or third-party package.
- Exactly one milestone plants the scenario's problem: an ordinary-looking change, reviewed and \
merged, that introduces a real bug the existing tests don't catch. Describe it in that \
milestone's planted_problem and in notes, with the fix and a hidden pytest test that fails until \
it is fixed.
"""


def outline(description: str, n_milestones: int, ask: Callable[..., BaseModel]) -> Outline:
    prompt = (
        f"Company and scenario:\n{description}\n\n"
        f"Write the outline with {n_milestones} milestones (issue-only milestones with no commits "
        "are allowed for open issues and count toward the total)."
    )
    return ask(Outline, OUTLINE_SYSTEM, prompt)


# ---- stage 2: code ------------------------------------------------------------


class CommitCode(Strict):
    message: str = Field(description="Must equal the outline commit's message.")
    files: list[FileChange]


class MilestoneCode(Strict):
    commits: list[CommitCode]


CODE_SYSTEM = """\
You are an engineer at the company described below, writing the commits for one milestone of its \
history. Write real, working code in the company's stack.

- Return one entry per outline commit, in order, with the same message.
- Each file you list is written with exactly the content you give (full file, not a diff); \
content null deletes it. Only list files the commit changes.
- Tests in tests/ must pass after every commit, except that a planted problem must NOT be caught \
by them: the tests a reasonable engineer would write for this change pass, and the bug stays.
- Match the existing code's style and structure. Keep files small.
"""


def _snapshot(path: Path) -> str:
    parts = []
    for f in sorted(path.rglob("*")):
        if ".git" in f.parts or not f.is_file() or "__pycache__" in f.parts:
            continue
        rel = f.relative_to(path)
        parts.append(f"=== {rel}\n{f.read_text(errors='replace')}")
    return "\n".join(parts) or "(empty repository)"


def _apply(path: Path, files: list[FileChange]) -> None:
    for fc in files:
        target = path / fc.path
        if fc.content is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(fc.content)


def run_tests(path: Path) -> tuple[bool, str]:
    if not (path / "tests").exists():
        return True, "no tests"
    p = subprocess.run(
        "uv run --quiet --isolated --with pytest python -m pytest -q -x", shell=True, cwd=path,
        capture_output=True, text=True, timeout=600,
    )
    out = (p.stdout + p.stderr).strip()
    # pytest exits 5 when it collects no tests; that's fine early in a history.
    return p.returncode in (0, 5), "\n".join(out.splitlines()[-80:])


def write_code(o: Outline, ask: Callable[..., BaseModel], workdir: Path, retries: int = 2,
               log: Callable[[str], None] = print) -> list[Milestone]:
    repos = {r.name: workdir / r.name for r in o.repos}
    for p in repos.values():
        p.mkdir(parents=True, exist_ok=True)
    context = (
        f"Company: {o.company.name}, {o.company.description}\nStack: {o.stack}\n"
        "People:\n" + "\n".join(f"- {p.login} ({p.name}): {p.role}" for p in o.people)
    )
    milestones: list[Milestone] = []
    for m in o.milestones:
        if not m.commits:
            milestones.append(Milestone(id=m.id, repo=m.repo, summary=m.summary, issue=_issue(m.issue),
                                        branch=None, commits=[], pr=None))
            continue
        path = repos[m.repo]
        before = {f: f.read_bytes() for f in path.rglob("*") if f.is_file()}
        spec = m.model_dump_json(indent=2, exclude={"repo"})
        prompt = f"{context}\n\nRepository `{m.repo}` now:\n{_snapshot(path)}\n\nMilestone:\n{spec}"
        feedback = ""
        for attempt in range(retries + 1):
            code: MilestoneCode = ask(MilestoneCode, CODE_SYSTEM, prompt + feedback)
            if [c.message.strip() for c in code.commits] != [c.message.strip() for c in m.commits]:
                feedback = ("\n\nYour last answer's commits didn't match the outline's commits one-to-one. "
                            "Return exactly one entry per outline commit, same messages, same order.")
                continue
            failure = None
            for c in code.commits:
                _apply(path, c.files)
                ok, out = run_tests(path)
                if not ok:
                    failure = f"after commit '{c.message}':\n{out}"
                    break
            if failure is None:
                break
            log(f"[{m.id}] tests failed (attempt {attempt + 1}), retrying")
            _restore(path, before)
            feedback = f"\n\nYour last attempt failed the tests {failure}\nFix it and return all commits again."
        else:
            raise RuntimeError(f"milestone {m.id}: could not produce passing code: {feedback[-2000:]}")
        log(f"[{m.id}] {len(code.commits)} commits written")
        if m.pr and not m.pr.merged_by.strip():
            _restore(path, before)  # an unmerged PR never reaches the default branch
        commits = [CommitSpec(author=s.author, at=s.at, message=s.message, files=c.files)
                   for s, c in zip(m.commits, code.commits)]
        milestones.append(Milestone(id=m.id, repo=m.repo, summary=m.summary, issue=_issue(m.issue),
                                    branch=m.branch or None, commits=commits, pr=_pr(m.pr)))
    return milestones


def _restore(path: Path, before: dict[Path, bytes]) -> None:
    for f in list(path.rglob("*")):
        if f.is_file() and f not in before:
            f.unlink()
    for f, data in before.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)


# ---- entry point --------------------------------------------------------------


def claude_ask(client=None, model: str = MODEL, effort: str = "high"):
    """An ``ask(Model, system, prompt) -> Model`` backed by Claude with structured outputs."""
    import anthropic

    client = client or anthropic.Anthropic()

    def ask(schema: type[T], system: str, prompt: str) -> T:
        with client.messages.stream(
            model=model,
            max_tokens=64000,
            system=system,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            output_format=schema,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason == "refusal":
            raise RuntimeError(f"model declined: {msg.stop_details}")
        if msg.stop_reason == "max_tokens":
            raise RuntimeError("output hit max_tokens; ask for a smaller milestone")
        parsed = getattr(msg, "parsed_output", None)
        if parsed is not None:
            return parsed
        text = next(b.text for b in msg.content if b.type == "text")
        return schema.model_validate_json(text)

    return ask


def generate(description: str, n_milestones: int = 6, *, agent_login: str = "glicko-bot",
             ask: Callable[..., BaseModel] | None = None, log: Callable[[str], None] = print) -> HistoryPlan:
    ask = ask or claude_ask()
    o = outline(description, n_milestones, ask)
    log(f"outline: {o.company.name}, {len(o.people)} people, {len(o.milestones)} milestones")
    with tempfile.TemporaryDirectory(prefix="world-gen-") as tmp:
        milestones = write_code(o, ask, Path(tmp), log=log)
    return HistoryPlan(
        company=Company.model_validate(o.company.model_dump()), agent_login=agent_login,
        people=[Person.model_validate(p.model_dump()) for p in o.people],
        repos=[RepoSpec.model_validate(r.model_dump()) for r in o.repos],
        start=o.start, now=o.now, milestones=milestones, notes=o.notes)
