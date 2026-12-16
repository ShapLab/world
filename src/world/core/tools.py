"""Toolkit-agnostic tool execution with Composio's response envelope.

Every call is recorded in ``tool_calls`` so a run's trace can be graded
without any help from the agent.
"""

from __future__ import annotations

import json
import uuid

from pydantic import ValidationError

from world.core.world import World



def registry() -> dict:
    from world.apps.github.actions import TOOLS as GITHUB

    return {**GITHUB}


class Toolbox:
    """Executes tools for one world. Holds the per-app services."""

    def __init__(self, world: World):
        from world.apps.github.service import GitHub

        self.world = world
        self.github = GitHub(world)
        self.tools = registry()

    def service_for(self, slug: str):
        toolkit = slug.split("_", 1)[0]
        return {"GITHUB": self.github}[toolkit]

    def execute(self, slug: str, arguments: dict, actor: str) -> dict:
        from world.apps.github.service import GitHubError

        log_id = f"log_{uuid.uuid4().hex[:12]}"
        tool = self.tools.get(slug)
        data, error = {}, None
        if tool is None:
            error = f"Tool {slug} not found"
        else:
            try:
                args = tool.args.model_validate(arguments or {})
                data = tool.run(self.service_for(slug), actor, args)
            except ValidationError as e:
                error = f"Invalid arguments: {e.errors(include_url=False)}"
            except GitHubError as e:
                error = f"{e.status} {e}"
        with self.world.tx() as c:
            c.execute(
                "INSERT INTO tool_calls (log_id, ts, actor, slug, arguments, successful, error)"
                " VALUES (?,?,?,?,?,?,?)",
                (log_id, self.world.now_iso(), actor, slug, json.dumps(arguments or {}),
                 int(error is None), error),
            )
        return {"data": data if error is None else {}, "error": error, "successful": error is None,
                "session_info": None, "log_id": log_id}
