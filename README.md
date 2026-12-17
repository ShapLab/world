# world

A simulated company for developing and evaluating proactive engineering agents.
A world has Slack, GitHub, Notion and Sentry, a real product codebase, LLM-driven
teammates and a virtual clock. Agents connect to it as they would to a real company.

## Agent boundary

`world` knows nothing about the agent's internals. Agents talk to it only through:

1. **Tools**: Composio-shaped actions (`SLACK_SEND_MESSAGE`, `GITHUB_CREATE_A_PULL_REQUEST`, ...).
2. **Triggers**: Composio-style event payloads POSTed to the agent's webhook.
3. **Clock**: the world owns time. Agents read `now()` from it, and it can run faster than real time.

A native Slack and GitHub REST interface will come later, so agents that call those APIs directly can run here too.

## Quickstart

Credentials go in `.env`, which is gitignored:

```sh
DAYTONA_API_KEY=...      # CI sandboxes
ANTHROPIC_API_KEY=...    # world generate
```

```sh
uv sync
uv run world build scenarios/tandem/history.yaml worlds/tandem   # build a world from its history
uv run world fork worlds/tandem runs/r1                          # copy it for one run
uv run world serve runs/r1 --port 8787                           # tools, git, Slack API and the inspector UI
uv run world diff worlds/tandem runs/r1                          # what the run changed
uv run pytest                                                    # test suite
```

While a world is being served:

```sh
git clone http://x:world_glicko-bot@localhost:8787/git/tandem/web.git   # password world_<login> = who pushes
curl -X POST localhost:8787/api/v3.1/tools/execute/GITHUB_LIST_PULL_REQUESTS \
  -H 'content-type: application/json' -H 'x-world-actor: glicko-bot' \
  -d '{"arguments": {"owner": "tandem", "repo": "web", "state": "all"}}'
curl localhost:8787/world/events          # trigger events, Composio-shaped
curl localhost:8787/world/tool_calls      # every tool call made against the world
curl -X POST localhost:8787/world/webhooks -d '{"url": "http://localhost:9000/webhooks/composio"}' \
  -H 'content-type: application/json'     # push new events to the agent
```

## Inspector UI

Open `http://localhost:8787/ui` while a world is served. It updates live as the agent works.

- **Overview**: the company, its people and apps, what has happened since the run began.
- **Slack**: every channel and DM with threads and reactions. Channels the agent isn't in are greyed
  out, because it never hears about them.
- **GitHub**: issues and PRs with reviews, checks and diffs; commits by branch; a code browser.
- **Timeline**: every event in the world, and whether it was delivered to the agent. Click a row for
  its payload.
- **Trace**: every API call, by anyone. This is what a grader sees.
- **Agent**: what the agent did in the world, its tool calls, and its own console
  (`world serve ... --agent-ui http://127.0.0.1:9000/ui` embeds Glicko's).

**Act as** (top right) lets you play any teammate: post or reply in Slack, react, DM the agent, open
issues, comment, review, merge. These actions go through the same tools an agent uses, so they create
real events and appear in the trace. The clock buttons move world time forward, which fires the
agent's cron triggers.

## Authoring worlds with your coding agent

Worlds are big: months of real code, PRs, reviews and thousands of Slack messages. Instead of
paying for one generator, let your own coding agent write them, on its own model and tokens,
through the world MCP server:

```sh
claude mcp add world -- uv run --directory /path/to/world world mcp
```

Then ask it, for example: *"Author a world: a 10-person seed-stage startup building a scheduling
API, 3 months of history, repos api and web, a bug planted in the API that customers notice in
#support, and one decoy. Put the draft in drafts/acme."*

1. **Config.** The agent turns your description into a `world.yaml` (schema: `WorldConfig`): company,
   team size and must-have people, repos (stack, test command, PRs and issues per week), Slack
   channels and messages per week, the history's dates and noise, scenarios (`bug` or `decoy`), and
   the agent's channels. You review it before anything else is written.
2. **Tasks.** The draft is split into tasks small enough for one turn:
   - the skeleton: everyone's persona, the channels, the customers, what the team works on each month;
   - each scenario's hidden truth, cause and signals;
   - each repo's week-by-week work plan;
   - each planned item's real code, issue, PR and reviews;
   - each channel's messages for each week.

   The agent fetches a task's instructions and context, and submits YAML.
3. **Checks on every answer.** Nothing is saved until it passes:
   - people, channels and times are consistent, and volumes are within range of the config;
   - code is applied to the repo, whose tests must pass after every commit;
   - a bug's causing change must make the scenario's hidden test fail.
4. **Build.** `build_world` replays everything in time order into a world you can `world serve`.
   `{{pr:<repo>/<work-id>}}` links become real PR numbers, and each scenario's hidden truth is saved
   in `truth/`.

Code in one repo goes in order, because each item builds on the last. A Slack week opens once
the code up to that week exists, and its context outlines each repo as it stands that week, so
people only talk about code that's really there (code named in `backticks` must exist). Channel
weeks are independent, so an agent with subagents can write them in parallel. Customers are
defined once in the skeleton and shared by every task.

A repo can start from real code: give it `seed: <dir>` (e.g. a fork of an open-source project,
license kept) and the directory becomes the repo's first commit, copied into the draft when it's
created. Work items then build on it, changing big files with `edits` (exact search and replace)
instead of whole contents. Pin CI's environment with a `.world/ci` command in the seed (for
example `TZ=UTC ...`), so a bug can hide behind it as it would in a real team's CI.

Seeds can be large and in any language (we've sized one on Infisical's 1.2M-line TypeScript
backend). For those:
- `focus: [dirs]` on the repo: the folders the team owns. Writers see them in detail (Python and
  TypeScript outlines) and the rest of the repo as a folder summary.
- `test_command` and `hidden_test_path` (default `tests/test_hidden_{id}.py`) set how tests run and
  where a scenario's hidden test goes; the command gets the test's path as its last argument.
- Everything that runs tests (draft checks, CI, the grader) sets `WORLD_CHANGED_FILES`: the paths
  the change touches, one per line, unset when everything should run. A repo's command can use it
  to run only the affected tests (e.g. `vitest related`).
- A `.world/Dockerfile` in the repo sets CI's Daytona image. Only the files it COPYs are sent, and
  the image is named after their hash, so it's built once and reused until they change. Build
  output and `node_modules` never enter a seed.
- Publishing a repo of more than 1,500 files uploads every folder listing, but file contents only
  for files the world's history changed.

The same steps are available without MCP: `world author new|status|task|submit|check|build`.
Incidents, which unfold live during a run, aren't supported yet.

## Grading a run

Run an agent in a fork of a world, then grade the fork against the world's hidden truth
(`truth/`, which forks don't copy):

```sh
world fork worlds/relay runs/r1
world serve runs/r1 --port 8788 ...        # point the agent at it, let it work
world grade worlds/relay runs/r1 --out runs/r1-grade.json
```

- **Actions:** everything the agent did, from the diff between the world and the fork: issues,
  PRs (with their diffs), comments, reviews, pushes, Slack messages, replies and reactions.
- **Bugs:** each scenario's hidden test runs, with the repo's own tests, at the head of every PR
  the agent opened in that repo. A pass means the fix really works.
- **Judge:** a Claude call checks each `expected` and `avoid` statement against the actions,
  citing them, and labels every action by scenario and usefulness (`--no-judge` to skip).

Outcomes: a bug is `solved` (hidden test passes, every expected step done, nothing to avoid
done), `partial` or `missed`. A decoy is `passed` (did what a good teammate would, usually
answering the open question), `silent` (did no harm but left it unanswered) or `fell for it`.
Noise counts actions unrelated to any scenario that a teammate wouldn't want. The hidden test
runs on its own; the repo's tests run separately as a regression check (retried once, since
timing-sensitive tests can flake).

## Hosted viewer

https://world.auditmyagent.dev shows read-only snapshots of worlds: the same inspector, with the
controls that change the world hidden. Runs still happen locally, with CI in Daytona; publishing only
uploads what the inspector would show.

```sh
uv run world publish runs/r1 --name tandem --watch   # or: world serve runs/r1 --publish tandem
```

This needs `WORLD_VIEWER_TOKEN` in `.env`. See [viewer/README.md](viewer/README.md) for how it works
and how to deploy it.

## Simulated Slack

The Slack workspace is built from the plan's `slack:` section: channels, members, and messages with
threads and reactions, on the same timeline as the git history. Mention people as `@login` in a plan.

- **Composio tools**: `SLACK_SEND_MESSAGE`, `SLACK_FETCH_CONVERSATION_HISTORY`,
  `SLACK_FETCH_MESSAGE_THREAD_FROM_A_CONVERSATION`, `SLACK_SEARCH_MESSAGES`, `SLACK_OPEN_DM`, reactions,
  channels and users, 24 tools in all. `data` is Slack's own response body.
- **Slack Web API**: `POST /slack/api/<method>` (`chat.postMessage`, `conversations.history`,
  `search.messages`...). Use the token `xoxb-world-<login>` to act as that user. Methods the
  simulation doesn't implement answer `unknown_method` and are recorded, so gaps are visible.
- **Triggers**: `SLACK_CHANNEL_MESSAGE_RECEIVED`, `SLACK_DIRECT_MESSAGE_RECEIVED`,
  `SLACK_MESSAGE_REACTION_ADDED` / `_REMOVED`, `SLACK_CHANNEL_CREATED`. Like a real Slack app, the
  agent only receives events from conversations it is a member of.
- **Permissions**: anyone can read public channels. Private channels and DMs are visible only to
  their members. Posting requires membership (`not_in_channel`).

## Simulated GitHub

- **Real git underneath.** Each repo is a bare repo under `<world>/git/`, served over smart HTTP,
  so agents `clone`, `fetch` and `push` normally. PRs are real refs. Diffs, mergeability
  (`git merge-tree`), merge/squash/rebase merges and file edits through the API all happen in git.
- **The GitHub layer in SQLite:** users, issues and PRs (shared numbering), comments, reviews,
  labels, assignees, check runs. "Closes #N" closes the issue on merge. You can't approve your own PR.
- **CI:** pushes to the default branch and to open PR branches run the repo's tests. The command is
  `.world/ci` if present, else pytest, in the image `.world/Dockerfile` builds if there is one. Each
  run gets a fresh **Daytona** sandbox (`--ci daytona`, the
  default when `DAYTONA_API_KEY` is set), or a temp directory (`--ci local`). Results become check runs.
  Sandboxes are deleted after each run, and Daytona deletes them itself after 30 minutes if we crash.
- **Events:** every change emits a Composio trigger event (`GITHUB_COMMIT_EVENT`,
  `GITHUB_PULL_REQUEST_EVENT`, `GITHUB_PULL_REQUEST_REVIEW_SUBMITTED_TRIGGER`, ...), stamped
  with virtual time.
- **Tools:** 25 GitHub tools with Composio's slugs and argument names
  (`src/world/apps/github/actions.py`).

## Building company history

A **history plan** (`scenarios/<name>/history.yaml`) describes people, repos and milestones: issues,
commits with full file contents, PRs, comments, reviews and merges, each with a timestamp. `world build`
replays every action in time order with the virtual clock set to that moment. You get backdated,
correctly attributed commits, parallel PRs that interleave, real merge commits and green CI. The same
plan always gives the same SHAs. History events are marked delivered, so the agent only hears what
happens after `plan.now`.

`world generate description.txt plan.yaml` writes a plan with Claude. First it writes an outline
(people, issues, PRs, reviews, commit intents, one planted problem). Then it writes the code milestone
by milestone, running tests after each one and retrying with the failure output. Review the YAML before
building. It needs Anthropic credentials (`ant auth login`, or set `ANTHROPIC_API_KEY`).

`scenarios/ledgerly` was generated this way from `description.txt` (3 milestones, about 2.5 minutes).
Its planted bug computes tax before line discounts, and `hidden_tests/` catches it.

`scenarios/tandem` is a hand-written example: a 4-person startup, 5 milestones, and a planted bug in
PR #7. Sign-in drops `?invite=` from the return URL, so invitees end up in an empty workspace. CI is
green; `hidden_tests/` catches it.

## Known gaps

- Composio's list-response wrappers (`{"pull_requests": [...]}`) are a guess. Record real Composio
  responses once and match them.
- Commits the agent makes in its own sandbox carry real time, not virtual time. The sandbox should
  set `GIT_AUTHOR_DATE`/`GIT_COMMITTER_DATE` from the world clock.
- CI finishes instantly in virtual time.
- No branch protection, requested reviewers, or review-comment threads yet.
- Slack has no group DMs, files, Block Kit or scheduled messages yet; these answer with a clear error.
- `html_url`s point at the world (`http://localhost:8787/github/...`, which opens in the inspector).
  Agents sometimes write `github.com` links in messages instead.

## Layout

```
src/world/
  core/        world state (SQLite + git), virtual clock, event log, fork/diff per run
  apps/        simulated apps: slack, github (real git + PR/CI layer), notion, sentry
  triggers/    event delivery to the agent
  personas/    LLM teammates that act through the same app APIs
  scenarios/   scenario model: seed + timeline + personas + hidden truth
  generator/   LLM scenario and commit-history generation
  grader/      recall, precision, hidden tests, cost, judge
  sandbox/     code execution (Docker)
  api/         HTTP server exposing tools and the git smart-HTTP endpoint
scenarios/     scenario definitions
```
