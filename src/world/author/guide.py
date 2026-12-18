"""Instructions and context for each authoring task.

The same text serves a coding agent over MCP and the built-in generator, so whatever
writes a world gets the same brief.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from world.author.models import (
    ScenarioPlan,
    Skeleton,
    SlackWeek,
    WorkPlan,
    WorldConfig,
    week_bounds,
)
from world.author.outline import outline
from world.generator.plan import Milestone

if TYPE_CHECKING:
    from world.author.draft import Draft

OVERVIEW = """\
# Authoring a world

A world is a simulated company (GitHub repos with real code and history, a Slack workspace)
that a proactive AI agent is dropped into. It has to feel like a real team: most activity is
ordinary work and chatter unrelated to anything the agent should act on, and the few planted
scenarios are spread across apps and time, the way real problems surface.

## Steps
1. Write world.yaml (`get_schema` with name "WorldConfig"), then `draft_create`. A person usually
   gives you a paragraph; turn it into a config and show it to them before going further.
2. Work through the tasks: `next_tasks`, then `get_task` for instructions and context, then
   `submit_task` with a YAML answer. A rejected answer comes back with the exact problems: fix
   them and submit again.
   - skeleton first, then each scenario, then each repo's work plan.
   - Then code: one repo's items strictly in order, since each builds on the last (different
     repos can go in parallel).
   - Then Slack: a channel-week opens once the code up to that week is written, so people talk
     about code that exists. Channel-weeks are independent of each other: hand them to
     subagents in parallel if you can (a channel's weeks in order read more continuously).
3. `check_draft`, then `build_world` to turn the draft into a world you can serve.

## Quality bar
- People write like themselves (their persona), not like an assistant. Short messages, typos,
  lowercase, threads, reactions, the odd off-topic joke. Not everything gets an answer.
- Work is uneven: busy weeks and quiet ones, some PRs sit for days, some are abandoned,
  reviews have real comments, and issues are vague, the way people actually file them.
- Signals of a scenario are understated and indirect. Nobody announces the root cause.
- Stay consistent with what already exists: read earlier answers in a task's context.
"""

SKELETON = """\
Fill in the whole company from world.yaml. Keep every person, repo, channel and value the config
gives; invent the rest so that it fits the company's stage and domain.
- people: exactly team.size. Logins are lowercase first names or handles; emails on the
  company's domain. role says what they own. persona makes them distinct: writing style,
  responsiveness, what they own, quirks. Mix seniority and temperament.
- repos: as configured (stack and test_command copied from the config).
- channels: every configured channel, plus any a company this size would have (e.g. random).
  members is "everyone" or a list. messages_per_week from the config, or a realistic figure.
- customers: for a B2B company, the 5-15 accounts people mention by name (plan, since, contact,
  stable ids people quote such as endpoint or account ids, notes). Every task reuses these, so
  Slack, issues and code all agree on who the customers are. Leave empty if there are none.
- arcs: one per month of history, with what the team works on and talks about.
- agent_channels: the agent's channels from the config, or else every public channel.
"""

SCENARIO = """\
Plan this scenario in detail. Nothing about it may be obvious from a single message or file.
- truth: what is really going on (never shown to the agent).
- bug: cause is the change that introduces it: an ordinary-looking piece of work in one repo,
  reviewed and merged, with a real defect the existing tests don't catch. Give it a work_id;
  that repo's work plan must include it in cause.week. hidden_test is a test file in the repo's
  own framework that fails until the bug is fixed. It is placed at the repo's hidden_test_path and
  run from the repo root as the repo's test_command with that path as its last argument.
- decoy: something that looks like it needs action but doesn't (already fixed, intended,
  someone else is on it, a misunderstanding). No cause, no hidden test.
- signals: the Slack messages that point at it, after the cause, spread over days or weeks and
  across channels or DMs, from different people, each partial and ambiguous. Use @login
  mentions sparingly. Ids must be unique; thread replies name an earlier id in this list.
- expected / avoid: what a good agent does and must not do, as checkable statements.
Difficulty: easy = 1-2 fairly direct signals; medium = 3-4 indirect ones; hard = 4+ weak signals,
some misleading, across apps.
"""

WORK = """\
Plan every piece of work in this repo over the whole history, week by week. This is the repo's
real activity: features from the monthly arcs, plus the fixes, chores, docs, dependency bumps,
refactors and tests a team ships alongside.
- The first item creates the repo (pr: false, merged: true) in the first week, unless the repo
  has a seed (`seed_files` in the context): then its code already exists from the first commit,
  and every item builds on it.
- Volume: about prs_per_week PRs and issues_per_week issues per week, unevenly spread.
- Authors follow ownership; reviewers are teammates. Sizes are mostly xs/s.
- Some PRs stay open or are abandoned (merged: false). Some issues have no PR (issue: true,
  pr: false, merged: false) and stay open.
- Include every scenario cause listed in the context with its exact id, week and scenario.
- Ids are short and unique, e.g. w001, w002, ...
"""

CODE = """\
Write this planned item for real: its issue (if any), commits with full file contents, and PR
(if any) with review comments and merge.
- If the repo has a seed (imported code), work with it as the team would: change it with small
  `edits`, keep its style, and don't rewrite or reformat it.
- Each changed file gives either `content` (the whole new file; null deletes) or `edits`: a
  list of {old, new} exact replacements, where each `old` occurs exactly once in the file as
  it stands (copy it from the file, with enough surrounding lines to be unique). Prefer edits
  for small changes to big files. Only list files the commit changes. Read existing files with
  `read_repo_file` first.
- The repo's tests run after every commit and must pass. Add or update tests where a real
  engineer would.
- If this item causes a scenario's bug: write exactly the change described, so the existing
  tests still pass but the scenario's hidden test fails.
- Times: in the item's week, during working hours, in order: issue, commits, PR, reviews and
  comments, merge. The first commit must come after `starts_after`.
- PR descriptions and reviews are in each person's voice: some terse, some thorough.
  Approvals often say little; requested changes are specific.
- Link other work with placeholders: {{pr:<repo>/<work-id>}} or {{issue:<repo>/<work-id>}}
  (rendered as #N); {{pr-url:...}} gives a link.
"""

SLACK = """\
Write this channel's messages for this week. They are the background a real team generates:
standups, questions, links to PRs, launches, complaints, jokes, off-topic chatter, reactions.
- About `target_messages` messages (65%..135%), uneven across days, mostly in working hours.
- Customers are the ones in the context: reuse their names and ids, don't invent others
  (a new prospect is fine if it's clearly new).
- Talk about code that exists: codebase_at_week_end outlines each repo as merged by the end of
  this week, and work_this_week lists each item's branch, commits and files. Anything in
  `backticks` (a function, file, API route or snake_case name) must exist there or in a PR;
  plans and ideas are fine in plain words.
- Ground them in the week's real work (listed in the context): mention PRs and issues with
  {{pr:<repo>/<work-id>}} / {{issue:<repo>/<work-id>}} only after they were opened (the
  *_opened_at times; if the item's code isn't written yet, link it no earlier than its last day).
- Never talk about something as merged, deployed or shipped before its merged_at / pushed_at.
- Each person writes in their persona's style. Threads (thread: <earlier id>) and reactions
  are common. @login mentions are linked to the person.
- Scenario signals (scenario_signals_already_here and _elsewhere) are planted for the agent
  to notice. Don't repeat them, answer them, explain them or hint at their cause, here or in
  any other channel, before or after they happen: leave those topics alone entirely.
- Never mention the agent; it hasn't joined yet.
- Quote reaction names that YAML would read as numbers or booleans: name: "+1".
"""


def _people(sk: Skeleton) -> list[dict]:
    return [{"login": p.login, "name": p.name, "role": p.role, "style": p.persona.style,
             "responsiveness": p.persona.responsiveness, "owns": p.persona.owns, "quirks": p.persona.quirks}
            for p in sk.people]


def _customers(sk: Skeleton) -> list[dict]:
    return [c.model_dump(exclude_defaults=True) for c in sk.customers]


def _schema(model) -> dict:
    return model.model_json_schema()


def _milestone_schema() -> dict:
    """Milestone's schema, with the ``edits`` form of a file change the draft also accepts."""
    s = _schema(Milestone)
    fc = s["$defs"]["FileChange"]
    fc["properties"]["edits"] = {
        "type": "array", "description": "Instead of content: exact replacements, each old occurring once in the file",
        "items": {"type": "object", "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
                  "required": ["old", "new"]}}
    fc["required"] = ["path"]
    return s


def task(d: Draft, task_id: str) -> tuple[dict[str, Any], str, str]:
    cfg: WorldConfig = d.config
    kind, *rest = task_id.split(":")
    sk = d.skeleton()
    if kind == "skeleton":
        return ({"world_yaml": cfg.model_dump(mode="json"), "months": sorted({w[:7] for w in d._days()}),
                 "answer_schema": _schema(Skeleton)}, "Skeleton", SKELETON)

    base = {"company": cfg.company.model_dump(mode="json"), "people": _people(sk), "customers": _customers(sk),
            "repos": [r.model_dump() for r in sk.repos],
            "channels": [c.model_dump() for c in sk.channels], "arcs": [a.model_dump() for a in sk.arcs],
            "history": {"start": cfg.history.start.isoformat(), "now": cfg.history.now.isoformat(),
                        "weeks": cfg.weeks()}}

    if kind == "scenario":
        sc = next(s for s in cfg.scenarios if s.id == rest[0])
        return ({**base, "scenario": sc.model_dump(), "other_scenarios": [
            s.model_dump() for s in cfg.scenarios if s.id != sc.id], "answer_schema": _schema(ScenarioPlan)},
            "ScenarioPlan", SCENARIO)

    if kind == "work":
        repo = rest[0]
        rc = next(r for r in cfg.repos if r.name == repo)
        causes = []
        for s in cfg.scenarios:
            sp = d.scenario(s.id)
            if sp and sp.cause and sp.cause.repo == repo:
                causes.append({"scenario": s.id, **sp.cause.model_dump()})
        other = {r.name: [i.title for i in d.work(r.name).items][:60] for r in cfg.repos
                 if r.name != repo and d.work(r.name)}
        seed = d.seed(repo)
        if seed:
            base = {**base, "seed_files": outline(seed, focus=rc.focus)}
        return ({**base, "repo": rc.model_dump(), "scenario_causes": causes,
                 "targets": {"prs": round(rc.prs_per_week * len(cfg.weeks())),
                             "issues": round(rc.issues_per_week * len(cfg.weeks()))},
                 "other_repos_planned": other, "answer_schema": _schema(WorkPlan)}, "WorkPlan", WORK)

    if kind == "code":
        repo, wid = rest
        wp = d.work(repo)
        item = next(i for i in wp.items if i.id == wid)
        snap = d.snapshot(repo, upto=wid)
        rc = next(r for r in cfg.repos if r.name == repo)
        files: Any = sorted(snap)
        small = sum(len(v) for v in snap.values()) < 40_000
        if len(files) > 400:  # a large seed: an outline of the team's part, the rest summarised
            files = outline(snap, limit=20_000, focus=rc.focus or None)
        ctx: dict[str, Any] = {
            "company": cfg.company.model_dump(mode="json"), "people": _people(sk), "customers": _customers(sk),
            "repo": next(r.model_dump() for r in sk.repos if r.name == repo), "item": item.model_dump(),
            "week": {"from": week_bounds(item.week)[0].isoformat(), "to": week_bounds(item.week)[1].isoformat()},
            "starts_after": (d._last_merge(repo, wid) or cfg.history.start).isoformat(),
            "files": files,
            "recent_items": [i.model_dump(include={"id", "week", "kind", "title", "author"})
                             for i in d.ordered(wp) if i.week <= item.week and i.id != wid][-8:],
            "answer_schema": _milestone_schema(),
        }
        if small:
            ctx["file_contents"] = snap
        else:
            ctx["note"] = ("The repo is large: read the files you need with read_repo_file (a path ending "
                           "in / lists a directory).")
        if item.scenario:
            sp = d.scenario(item.scenario)
            ctx["scenario_change"] = sp.cause.change if sp and sp.cause else ""
            ctx["hidden_test"] = sp.hidden_test if sp else ""
        return ctx, "Milestone (id, repo and summary are filled in for you)", CODE

    if kind == "slack":
        channel, week = rest
        ch = next(c for c in sk.channels if c.name == channel)
        lo, hi = week_bounds(week)
        work_this_week = []
        for r in cfg.repos:
            wp = d.work(r.name)
            for i in wp.items if wp else []:
                if i.week == week:
                    row = {"ref": f"{r.name}/{i.id}", "kind": i.kind, "title": i.title,
                           "author": i.author, "pr": i.pr, "issue": i.issue, "merged": i.merged}
                    row.update({f"{k}_at" if k in ("merged", "pushed") else f"{k}_opened_at": t.isoformat()
                                for k, t in d.opened(r.name, i.id).items()})
                    m = d.code(r.name, i.id)
                    if m:
                        row["branch"] = m.branch
                        row["commits"] = [c.message.splitlines()[0] for c in m.commits]
                        row["files_changed"] = sorted({fc.path for c in m.commits for fc in c.files})
                    work_this_week.append(row)
        signals, elsewhere = [], []
        for s in cfg.scenarios:
            sp = d.scenario(s.id)
            for m in sp.signals if sp else []:
                row = {"at": m.at.isoformat(), "channel": m.channel, "author": m.author, "text": m.text}
                if m.channel == channel and lo <= m.at < hi:
                    signals.append(row)
                else:
                    elsewhere.append(row)
        prev_week = d.config.weeks()
        i = prev_week.index(week)
        prev = d.slack_week(channel, prev_week[i - 1]) if i else None
        members = [p for p in _people(sk) if ch.members == "everyone" or p["login"] in ch.members]
        return ({"company": cfg.company.model_dump(mode="json"), "channel": ch.model_dump(), "week": week,
                 "window": {"from": max(lo, cfg.history.start).isoformat(), "to": min(hi, cfg.history.now).isoformat()},
                 "target_messages": d.slack_target(channel, week), "members": members,
                 "customers": _customers(sk),
                 "codebase_at_week_end": {r.name: outline(d.snapshot(r.name, until=min(hi, cfg.history.now)),
                                                          focus=r.focus)
                                          for r in cfg.repos},
                 "arc": next((a.themes for a in sk.arcs if a.month == lo.strftime("%Y-%m")), []),
                 "work_this_week": work_this_week, "scenario_signals_already_here": signals,
                 "scenario_signals_elsewhere": elsewhere,
                 "previous_week_tail": [m.model_dump(mode="json", include={"author", "text"})
                                        for m in (prev.messages[-6:] if prev else [])],
                 "answer_schema": _schema(SlackWeek)}, "SlackWeek", SLACK)
    raise KeyError(task_id)


SCHEMAS = {"WorldConfig": WorldConfig, "Skeleton": Skeleton, "ScenarioPlan": ScenarioPlan,
           "WorkPlan": WorkPlan, "Milestone": Milestone, "SlackWeek": SlackWeek}
