"""HTTP server for one world.

  /api/v3/tools, /api/v3.1/tools ...   Composio-compatible tool listing and execution
  /git/<owner>/<repo>.git/...          git smart-HTTP (clone, fetch, push)
  /slack/api/<method>                  Slack's Web API (token xoxb-world-<login>)
  /ui                                  the world inspector (web UI)
  /world/...                           clock, events, tool-call trace, webhooks

Who is acting: ``connected_account_id`` of the form ``ca_world_<login>``, or
the ``x-world-actor`` header, else the world's agent login.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from world.apps.github import githttp
from world.apps.github.ci import CI
from world.apps.slack import webapi as slack_webapi
from world.core.tools import Toolbox
from world.core.world import World
from world.triggers.delivery import Deliverer, subscribe
from world.ui import api as ui_api

UI_DIR = __import__("pathlib").Path(ui_api.__file__).parent / "static"


class ExecuteBody(BaseModel):
    arguments: dict | None = None
    user_id: str | None = None
    entity_id: str | None = None
    connected_account_id: str | None = None
    version: str | None = None
    text: str | None = None


class Subscribe(BaseModel):
    url: str
    user_id: str = "default"


def create_app(world: World, ci_mode: str = "local", deliver: bool = True) -> FastAPI:
    deliverer = Deliverer(world) if deliver else None

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if deliverer:
            deliverer.start()
        yield
        if deliverer:
            deliverer.stop()

    app = FastAPI(title=f"world: {world.meta['name']}", lifespan=lifespan)
    box = Toolbox(world)
    ci = CI(ci_mode, background=True).attach(box.github)
    app.state.world, app.state.toolbox, app.state.ci = world, box, ci

    def actor_for(req: Request, body: ExecuteBody | None = None) -> str:
        if body and body.connected_account_id and body.connected_account_id.startswith("ca_world_"):
            return body.connected_account_id.removeprefix("ca_world_")
        return req.headers.get("x-world-actor") or world.agent_login

    # ---- Composio-compatible ------------------------------------------------

    for prefix in ("/api/v3", "/api/v3.1"):

        @app.get(f"{prefix}/tools")
        def list_tools(toolkit_slug: str | None = None, tool_slugs: str | None = None):
            tools = box.tools.values()
            if toolkit_slug:
                tools = [t for t in tools if t.slug.startswith(toolkit_slug.upper() + "_")]
            if tool_slugs:
                wanted = {s.strip() for s in tool_slugs.split(",")}
                tools = [t for t in tools if t.slug in wanted]
            items = [t.schema() for t in tools]
            return {"items": items, "total_items": len(items), "next_cursor": None}

        @app.get(f"{prefix}/tools/{{slug}}")
        def get_tool(slug: str):
            t = box.tools.get(slug)
            if not t:
                raise HTTPException(404, f"Tool {slug} not found")
            return t.schema()

        @app.post(f"{prefix}/tools/execute/{{slug}}")
        def execute(slug: str, body: ExecuteBody, request: Request):
            if body.text and not body.arguments:
                return {"data": {}, "successful": False, "log_id": None,
                        "error": "world does not support natural-language execution; pass arguments"}
            return box.execute(slug, body.arguments or {}, actor_for(request, body))

    app.include_router(slack_webapi.router(box))
    app.include_router(ui_api.router(box))
    app.mount("/ui/static", StaticFiles(directory=UI_DIR), name="ui-static")

    @app.get("/", include_in_schema=False)
    @app.get("/ui", include_in_schema=False)
    @app.get("/ui/", include_in_schema=False)
    def ui_index():
        return FileResponse(UI_DIR / "index.html", headers={"cache-control": "no-cache"})

    @app.get("/github/{path:path}", include_in_schema=False)
    def github_web(path: str):
        """html_url links (…/github/owner/repo/pull/7) open in the inspector."""
        return RedirectResponse(f"/ui/#/github/{path}")

    # ---- git ----------------------------------------------------------------

    @app.api_route("/git/{owner}/{name}/{subpath:path}", methods=["GET", "POST"])
    async def git_http(owner: str, name: str, subpath: str, request: Request):
        body = await request.body()
        status, headers, out = await run_in_threadpool(
            githttp.handle, box.github, owner, name, subpath, request.method, request.url.query,
            {k.lower(): v for k, v in request.headers.items()}, body,
        )
        return Response(out, status_code=status, headers=headers)

    # ---- world control ------------------------------------------------------

    @app.get("/world")
    def info():
        return {**world.meta, "now": world.now_iso(),
                "repos": [box.github.full_name(r) for r in box.github.repos()]}

    @app.get("/world/clock")
    def clock():
        return {"now": world.now_iso()}

    class Advance(BaseModel):
        seconds: float

    @app.post("/world/clock/advance")
    def advance(a: Advance):
        return {"now": world.advance(timedelta(seconds=a.seconds)).isoformat()}

    @app.get("/world/events")
    def events(since: int = 0):
        return {"events": world.events(since)}

    @app.get("/world/tool_calls")
    def tool_calls(since: int = 0):
        rows = world.query("SELECT * FROM tool_calls WHERE id > ? ORDER BY id", (since,))
        return {"tool_calls": [dict(r) for r in rows]}

    @app.post("/world/webhooks")
    def add_webhook(s: Subscribe):
        subscribe(world, s.url, s.user_id)
        return {"ok": True}

    return app
