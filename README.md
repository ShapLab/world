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
uv run world serve runs/r1 --port 8787                           # tools + git over HTTP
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

## Simulated GitHub

- **Real git underneath.** Each repo is a bare repo under `<world>/git/`, served over smart HTTP,
  so agents `clone`, `fetch` and `push` normally. PRs are real refs. Diffs, mergeability
  (`git merge-tree`), merge/squash/rebase merges and file edits through the API all happen in git.
- **The GitHub layer in SQLite:** users, issues and PRs (shared numbering), comments, reviews,
  labels, assignees, check runs. "Closes #N" closes the issue on merge. You can't approve your own PR.
- **CI:** pushes to the default branch and to open PR branches run the repo's tests. The command is
  `.world/ci` if present, else pytest. Each run gets a fresh **Daytona** sandbox (`--ci daytona`, the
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
