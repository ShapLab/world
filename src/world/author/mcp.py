"""World authoring over MCP: let a coding agent write worlds with its own model and tokens.

    claude mcp add world -- uv run --directory /path/to/world world mcp

The agent turns a description into world.yaml, then works through the draft's tasks.
This server never calls a model: it hands out instructions and context, checks every
answer (code must pass the repo's tests), and builds the result.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from world.author import guide
from world.author.draft import Draft, Invalid


def _draft(draft_dir: str) -> Draft:
    return Draft(Path(draft_dir).expanduser())


def _fail(e: Exception) -> dict:
    errors = e.errors if isinstance(e, Invalid) else [str(e)]
    return {"ok": False, "errors": errors, "hint": "Fix these and submit again."}


def server() -> MCPServer:
    mcp = MCPServer("world", instructions=guide.OVERVIEW)

    @mcp.tool()
    def world_guide() -> str:
        """How to author a world: steps, task order and the quality bar. Read this first."""
        return guide.OVERVIEW

    @mcp.tool()
    def get_schema(name: str) -> dict:
        """JSON schema of a world file: WorldConfig, Skeleton, ScenarioPlan, WorkPlan, Milestone or SlackWeek."""
        if name not in guide.SCHEMAS:
            return {"ok": False, "errors": [f"unknown schema; one of {sorted(guide.SCHEMAS)}"]}
        return guide.SCHEMAS[name].model_json_schema()

    @mcp.tool()
    def draft_create(draft_dir: str, config_yaml: str) -> dict:
        """Start a world draft in draft_dir from a world.yaml (YAML or JSON matching WorldConfig)."""
        try:
            d = Draft.create(Path(draft_dir).expanduser(), config_yaml)
        except (Invalid, FileExistsError) as e:
            return _fail(e)
        return {"ok": True, **d.status()}

    @mcp.tool()
    def draft_status(draft_dir: str) -> dict:
        """Progress of a draft: tasks done, open and blocked by kind, and the first open tasks."""
        try:
            return _draft(draft_dir).status()
        except Exception as e:
            return _fail(e)

    @mcp.tool()
    def next_tasks(draft_dir: str, kind: str = "", limit: int = 20) -> dict:
        """Open tasks, optionally of one kind (skeleton, scenario, work, code, slack).
        Tasks in this list don't depend on each other except code tasks of the same repo."""
        d = _draft(draft_dir)
        ts = [t.brief() for t in d.tasks() if t.status == "open" and (not kind or t.kind == kind)]
        return {"open": ts[:limit], "total_open": len(ts)}

    @mcp.tool()
    def get_task(draft_dir: str, task_id: str) -> dict:
        """A task's instructions, context and answer schema. Answer it with submit_task."""
        try:
            return _draft(draft_dir).get_task(task_id)
        except Exception as e:
            return _fail(e)

    @mcp.tool()
    def submit_task(draft_dir: str, task_id: str, answer_yaml: str) -> dict:
        """Submit a task's answer as YAML (or JSON). It is checked, and for code the repo's tests
        are run after each commit. On failure nothing is saved and the errors say what to fix."""
        try:
            return _draft(draft_dir).submit(task_id, answer_yaml)
        except Exception as e:
            return _fail(e)

    @mcp.tool()
    def read_repo_file(draft_dir: str, repo: str, path: str = "", before_task: str = "") -> dict:
        """A file of a repo's default branch as the draft has it, optionally as it stands just before
        a code task (e.g. code:web:w012). A path ending in / (or "") lists the files under it."""
        d = _draft(draft_dir)
        upto = before_task.split(":")[-1] if before_task else None
        files = d.snapshot(repo, upto=upto)
        if not path or path.endswith("/"):
            return {"files": sorted(f for f in files if f.startswith(path))}
        if path not in files:
            return {"ok": False, "errors": [f"no file {path}"]}
        return {"path": path, "content": files[path]}

    @mcp.tool()
    def check_draft(draft_dir: str) -> dict:
        """Re-check every file in the draft and count what the world will hold."""
        return _draft(draft_dir).check()

    @mcp.tool()
    def build_world(draft_dir: str, out_dir: str, ci: str = "local", task: str | None = None) -> dict[str, Any]:
        """Build a finished draft into a world directory, ready for `world serve`. ci: local or off.
        task: for a world with tasks, the task whose world to build."""
        from world.author.assemble import build

        lines: list[str] = []
        try:
            w = build(_draft(draft_dir), Path(out_dir).expanduser(), ci_mode=ci, log=lines.append, task=task)
        except Exception as e:
            return {**_fail(e), "log_tail": lines[-20:]}
        n = w.query_one("SELECT (SELECT COUNT(*) FROM events) AS events, (SELECT COUNT(*) FROM slack_messages) AS msgs")
        return {"ok": True, "world": str(w.root), "events": n["events"], "slack_messages": n["msgs"],
                "now": w.now_iso(), "serve": f"world serve {w.root}"}

    return mcp


def main() -> None:
    server().run("stdio")
