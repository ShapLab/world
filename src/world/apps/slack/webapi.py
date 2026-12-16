"""Slack's real Web API paths: ``POST /slack/api/<method>``.

Point a Slack client at ``<world>/slack/api/`` (slack_sdk: ``WebClient(base_url=...)``,
Bolt: ``slackApiUrl``) and use a world token in place of the bot token:
``xoxb-world-<login>`` acts as that user. Calls are recorded in the trace as
``slack.web:<method>``. Methods outside this list answer ``unknown_method``
and are recorded too, so gaps in the simulation are visible.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Callable

from fastapi import APIRouter, Request

from world.apps.slack.service import Slack, SlackError


def _b(v: Any) -> bool:
    return str(v).lower() in ("1", "true", "yes")


def _list(v: Any) -> list[str]:
    if isinstance(v, list):
        return v
    return [x for x in str(v or "").split(",") if x.strip()]


METHODS: dict[str, Callable[[Slack, str, dict], dict]] = {
    "auth.test": lambda s, a, p: s.auth_test(a),
    "api.test": lambda s, a, p: {"ok": True, "args": p},
    "chat.postMessage": lambda s, a, p: s.post_message(a, p["channel"], p.get("text") or p.get("markdown_text") or "",
                                                       p.get("thread_ts"), _b(p.get("reply_broadcast"))),
    "chat.update": lambda s, a, p: s.update_message(a, p["channel"], p["ts"], p.get("text") or ""),
    "chat.delete": lambda s, a, p: s.delete_message(a, p["channel"], p["ts"]),
    "chat.getPermalink": lambda s, a, p: {"ok": True, "channel": p["channel"],
                                          "permalink": s.permalink(s.readable(a, p["channel"])["id"],
                                                                   p["message_ts"])},
    "conversations.history": lambda s, a, p: s.history(a, p["channel"], limit=int(p.get("limit", 100)),
                                                       oldest=p.get("oldest"), latest=p.get("latest"),
                                                       inclusive=_b(p.get("inclusive")), cursor=p.get("cursor")),
    "conversations.replies": lambda s, a, p: s.replies(a, p["channel"], p["ts"], limit=int(p.get("limit", 1000)),
                                                       cursor=p.get("cursor")),
    "conversations.list": lambda s, a, p: {"ok": True, "channels": s.list_channels(
        a, ",".join(_list(p.get("types") or "public_channel")), _b(p.get("exclude_archived"))),
        "response_metadata": {"next_cursor": ""}},
    "users.conversations": lambda s, a, p: {"ok": True, "channels": s.list_channels(
        a, ",".join(_list(p.get("types") or "public_channel")), _b(p.get("exclude_archived")), member_only=True),
        "response_metadata": {"next_cursor": ""}},
    "conversations.info": lambda s, a, p: {"ok": True, "channel": s.channel_json(s.readable(a, p["channel"]), a)},
    "conversations.members": lambda s, a, p: {"ok": True, "members": s.members(s.readable(a, p["channel"])["id"]),
                                              "response_metadata": {"next_cursor": ""}},
    "conversations.join": lambda s, a, p: {"ok": True, "channel": s.join(a, p["channel"])},
    "conversations.invite": lambda s, a, p: {"ok": True, "channel": s.invite(a, p["channel"], _list(p["users"]))},
    "conversations.open": lambda s, a, p: {"ok": True, **s.open_dm(a, _list(p["users"]))},
    "conversations.setTopic": lambda s, a, p: {"ok": True, "channel": s.set_topic(a, p["channel"], p["topic"])},
    "conversations.create": lambda s, a, p: {"ok": True, "channel": s.create_channel(
        a, p["name"], private=_b(p.get("is_private")))},
    "users.list": lambda s, a, p: {"ok": True, "members": [s.user_json(u) for u in s.users()],
                                   "response_metadata": {"next_cursor": ""}},
    "users.info": lambda s, a, p: {"ok": True, "user": s.user_json(s.user_row(p["user"]))},
    "users.lookupByEmail": lambda s, a, p: {"ok": True, "user": s.user_json(s.user_row(p["email"]))},
    "reactions.add": lambda s, a, p: s.react(a, p["channel"], p["timestamp"], p["name"], add=True),
    "reactions.remove": lambda s, a, p: s.react(a, p["channel"], p["timestamp"], p["name"], add=False),
    "reactions.get": lambda s, a, p: s.reactions(a, p["channel"], p["timestamp"]),
    "search.messages": lambda s, a, p: s.search(a, p["query"], count=int(p.get("count", 20)),
                                                page=int(p.get("page", 1)), sort=p.get("sort", "score"),
                                                sort_dir=p.get("sort_dir", "desc")),
}


def actor_from_token(auth: str | None, default: str) -> str:
    token = (auth or "").removeprefix("Bearer ").strip()
    for prefix in ("xoxb-world-", "xoxp-world-"):
        if token.startswith(prefix):
            return token.removeprefix(prefix)
    return default


def router(box) -> APIRouter:
    r = APIRouter()
    slack: Slack = box.slack

    @r.api_route("/slack/api/{method}", methods=["GET", "POST"])
    async def call(method: str, request: Request):
        params: dict = dict(request.query_params)
        if request.method == "POST":
            ctype = request.headers.get("content-type", "")
            if "json" in ctype:
                params.update(await request.json() or {})
            else:
                params.update(dict(await request.form()))
        params.pop("token", None)
        actor = actor_from_token(request.headers.get("authorization"), box.world.agent_login)
        fn = METHODS.get(method)
        error = None
        try:
            if fn is None:
                raise SlackError("unknown_method")
            out = fn(slack, actor, params)
        except SlackError as e:
            error, out = e.code, {"ok": False, "error": e.code}
        except KeyError as e:
            error = "invalid_arguments"
            out = {"ok": False, "error": error, "response_metadata": {"messages": [f"missing {e.args[0]}"]}}
        box.record(f"log_{uuid.uuid4().hex[:12]}", actor, f"slack.web:{method}",
                   json.loads(json.dumps(params, default=str)), error)
        return out

    return r
