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

## Layout

```
src/world/
  core/        world state, snapshot/fork/diff per run
  apps/        simulated apps: slack, github (real git + PR/CI layer), notion, sentry
  clock/       virtual time
  triggers/    event delivery to the agent
  personas/    LLM teammates that act through the same app APIs
  scenarios/   scenario model: seed + timeline + personas + hidden truth
  generator/   LLM scenario and commit-history generation
  grader/      recall, precision, hidden tests, cost, judge
  sandbox/     code execution (Docker)
  api/         HTTP server exposing tools and the git smart-HTTP endpoint
scenarios/     scenario definitions
```
