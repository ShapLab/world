"""JSON endpoints behind the world inspector (``/ui``).

Reads go straight to the services. Anything a person does from the UI
(post in Slack, open an issue, review a PR...) goes through the same
Composio-shaped tools an agent uses, acting as that person, so it is
recorded in the trace and produces the same events.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from world.apps.github.service import GitHubError
from world.apps.slack.service import MENTION, SlackError


class Act(BaseModel):
    actor: str
    tool: str
    arguments: dict[str, Any] = {}


class Advance(BaseModel):
    seconds: float


def _summary(ev: dict) -> str:
    p, slug = ev["payload"], ev["trigger_slug"]
    s = ev["scope"]
    if slug.startswith("SLACK_") and "text" in p:
        return p["text"]
    if slug == "SLACK_MESSAGE_REACTION_ADDED":
        return f":{p['reaction']}:"
    if slug == "SLACK_CHANNEL_CREATED":
        return f"#{p['name']}"
    if slug == "GITHUB_ISSUE_ADDED_EVENT":
        return f"#{p.get('number')} {p.get('title')}"
    if slug == "GITHUB_PULL_REQUEST_EVENT":
        return f"{p.get('action')} #{p.get('number')} {p.get('title', '')}"
    if slug == "GITHUB_COMMIT_EVENT":
        return f"{p.get('branch')}: {(p.get('message') or '').splitlines()[0][:120] if p.get('message') else ''}"
    if slug == "GITHUB_CHECK_RUN_STATUS_CHANGED_TRIGGER":
        return f"{p.get('name')} {p.get('conclusion') or p.get('status')} on {str(p.get('head_sha'))[:8]}"
    if slug == "GITHUB_ISSUE_COMMENT_CREATED_TRIGGER":
        return f"#{p.get('issue_number')}: {p.get('body', '')[:160]}"
    if slug == "GITHUB_PULL_REQUEST_REVIEW_SUBMITTED_TRIGGER":
        return f"#{p.get('pull_number')} {p.get('state')}: {p.get('body', '')[:120]}"
    return json.dumps({k: s[k] for k in list(s)[:3]})


def router(box) -> APIRouter:
    r = APIRouter(prefix="/ui/api")
    world, gh, slack = box.world, box.github, box.slack

    def names() -> dict[str, dict]:
        return {u["id"]: {"login": u["login"], "name": u["real_name"], "is_bot": bool(u["is_bot"])}
                for u in slack.users()}

    def people() -> list[dict]:
        out = []
        for u in slack.users():
            out.append({"login": u["login"], "name": u["real_name"], "title": u["title"], "slack_id": u["id"],
                        "is_bot": bool(u["is_bot"]), "is_agent": u["login"] == world.agent_login})
        known = {p["login"] for p in out}
        for u in world.query("SELECT * FROM gh_users ORDER BY login"):
            if u["login"] not in known:
                out.append({"login": u["login"], "name": u["name"] or u["login"], "title": "", "slack_id": None,
                            "is_bot": u["type"] == "Bot", "is_agent": u["login"] == world.agent_login})
        return out

    # ---- overview ------------------------------------------------------------

    @r.get("/overview")
    def overview():
        repos = []
        for repo in gh.repos():
            counts = world.query_one(
                "SELECT SUM(is_pull=0 AND state='open') AS issues, SUM(is_pull=1 AND state='open') AS pulls"
                " FROM gh_issues WHERE repo_id=?", (repo["id"],))
            repos.append({"full_name": gh.full_name(repo), "description": repo["description"],
                          "default_branch": repo["default_branch"], "open_issues": counts["issues"] or 0,
                          "open_pulls": counts["pulls"] or 0})
        agent = world.agent_login
        stats = world.query_one(
            "SELECT (SELECT COUNT(*) FROM events) AS events,"
            " (SELECT COUNT(*) FROM events WHERE delivered_at IS NULL) AS pending,"
            " (SELECT COUNT(*) FROM tool_calls) AS calls,"
            " (SELECT COUNT(*) FROM tool_calls WHERE actor=?) AS agent_calls,"
            " (SELECT COUNT(*) FROM tool_calls WHERE actor=? AND successful=0) AS agent_errors", (agent, agent))
        return {
            "name": world.meta["name"], "now": world.now_iso(), "agent": agent, "root": str(world.root),
            "people": people(), "repos": repos, "stats": dict(stats),
            "webhooks": [dict(w) for w in world.query("SELECT url, user_id FROM webhook_subscriptions")],
            "agent_ui": os.environ.get("WORLD_AGENT_UI") or None,
            "channels": len(slack.list_channels(agent, "public_channel,private_channel")),
        }

    @r.post("/clock/advance")
    def advance(a: Advance):
        world.advance(timedelta(seconds=a.seconds))
        return {"now": world.now_iso()}

    # ---- timeline and trace ----------------------------------------------------

    @r.get("/timeline")
    def timeline(since: int = 0, limit: int = 300, source: str | None = None, history: bool = True):
        sql = "SELECT * FROM events WHERE id > ?"
        params: list = [since]
        if source:
            sql += " AND source=?"
            params.append(source)
        hist = world.history_last_event
        if not history:
            sql += " AND id > ?"
            params.append(hist)
        rows = world.query(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))
        agent = world.agent_login
        logins = {k: v["login"] for k, v in names().items()}
        out = []
        for row in rows:
            ev = {**dict(row), "scope": json.loads(row["scope"]), "payload": json.loads(row["payload"])}
            aud = ev["scope"].get("audience")
            out.append({"id": ev["id"], "ts": ev["ts"], "source": ev["source"], "slug": ev["trigger_slug"],
                        "actor": ev["actor"], "scope": ev["scope"], "summary": MENTION.sub(lambda m: "@" + logins.get(m.group(1), m.group(1)), _summary(ev)),
                        "delivered_at": ev["delivered_at"], "history": ev["id"] <= hist,
                        "agent_hears": aud is None or agent in aud, "payload": ev["payload"]})
        return {"events": out}

    @r.get("/trace")
    def trace(since: int = 0, actor: str | None = None, limit: int = 500):
        sql, params = "SELECT * FROM tool_calls WHERE id > ?", [since]
        if actor:
            sql += " AND actor=?"
            params.append(actor)
        rows = world.query(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))
        return {"calls": [{**dict(x), "arguments": json.loads(x["arguments"])} for x in rows]}

    # ---- acting as a person --------------------------------------------------------

    @r.post("/act")
    def act(a: Act):
        if a.tool not in box.tools:
            raise HTTPException(404, f"unknown tool {a.tool}")
        args = dict(a.arguments)
        if a.tool == "SLACK_SEND_MESSAGE" and args.get("markdown_text"):
            args["markdown_text"] = slack.link_mentions(args["markdown_text"])
        return box.execute(a.tool, args, a.actor)

    # ---- slack -----------------------------------------------------------------------

    @r.get("/slack/channels")
    def channels():
        who = names()
        out = []
        for row in world.query("SELECT * FROM slack_channels ORDER BY kind, name"):
            stats = world.query_one("SELECT COUNT(*) AS n, MAX(CAST(ts AS REAL)) AS last FROM slack_messages"
                                    " WHERE channel_id=? AND deleted=0", (row["id"],))
            members = [who[u]["login"] for u in slack.members(row["id"]) if u in who]
            label = row["name"] or " & ".join(members)
            out.append({"id": row["id"], "name": label, "kind": row["kind"], "topic": row["topic"],
                        "members": members, "agent_member": world.agent_login in members,
                        "messages": stats["n"], "last": stats["last"]})
        return {"channels": out}

    @r.get("/slack/channels/{cid}")
    def channel(cid: str):
        row = slack.channel_row(cid)
        who = names()
        msgs = world.query("SELECT * FROM slack_messages WHERE channel_id=? AND deleted=0 ORDER BY CAST(ts AS REAL)",
                           (row["id"],))
        by_ts: dict[str, dict] = {}
        top: list[dict] = []
        for m in msgs:
            j = slack.message_json(m)
            j["author"] = who.get(m["user_id"], {"login": m["user_id"], "name": m["user_id"], "is_bot": False})
            j["html"] = MENTION.sub(lambda x: "@" + who.get(x.group(1), {"login": x.group(1)})["login"], m["text"])
            for rx in j.get("reactions", []):
                rx["logins"] = [who.get(u, {"login": u})["login"] for u in rx["users"]]
            j["replies"] = []
            by_ts[m["ts"]] = j
            if m["thread_ts"] and m["thread_ts"] != m["ts"] and m["thread_ts"] in by_ts:
                by_ts[m["thread_ts"]]["replies"].append(j)
            else:
                top.append(j)
        members = [who[u]["login"] for u in slack.members(row["id"]) if u in who]
        return {"id": row["id"], "name": row["name"] or " & ".join(members), "kind": row["kind"],
                "topic": row["topic"], "members": members, "messages": top}

    @r.get("/slack/dm")
    def dm(actor: str, other: str):
        return slack.open_dm(actor, [other])["channel"]

    # ---- github ------------------------------------------------------------------------

    def repo(owner: str, name: str):
        try:
            return gh.repo_row(owner, name)
        except GitHubError as e:
            raise HTTPException(404, str(e))

    @r.get("/github/{owner}/{name}/items")
    def items(owner: str, name: str, state: str = "all", kind: str = "all"):
        rp = repo(owner, name)
        out = []
        for i in gh.list_issues(rp, state=state, sort="updated"):
            is_pull = "pull_request" in i
            if kind == "issues" and is_pull or kind == "pulls" and not is_pull:
                continue
            item = {"number": i["number"], "title": i["title"], "state": i["state"],
                    "author": (i.get("user") or {}).get("login"), "created_at": i["created_at"],
                    "updated_at": i["updated_at"], "comments": i.get("comments", 0), "is_pull": is_pull,
                    "labels": [lab["name"] for lab in i.get("labels", [])]}
            if is_pull:
                pr = gh.pull_json(rp, i["number"])
                item.update(merged=pr["merged"], head=pr["head"]["ref"], draft=pr.get("draft", False))
                checks = gh.list_check_runs(rp, pr["head"]["sha"]) if pr["head"]["sha"] else []
                item["checks"] = [c["conclusion"] or c["status"] for c in checks]
            out.append(item)
        return {"items": out}

    @r.get("/github/{owner}/{name}/items/{number}")
    def item(owner: str, name: str, number: int):
        rp = repo(owner, name)
        try:
            issue = gh.issue_json(rp, number)
        except GitHubError as e:
            raise HTTPException(404, str(e))
        out: dict[str, Any] = {"issue": issue, "comments": gh.list_comments(rp, number)}
        if "pull_request" in issue:
            pr = gh.pull_json(rp, number)
            out["pull"] = pr
            out["reviews"] = gh.list_reviews(rp, number)
            out["commits"] = gh.pull_commits(rp, number)
            out["checks"] = gh.list_check_runs(rp, pr["head"]["sha"]) if pr["head"]["sha"] else []
            # What the PR changes: from before its first commit to its last (still right after a merge).
            out["files"] = []
            if out["commits"]:
                first, last = out["commits"][0], out["commits"][-1]
                base = first["parents"][0]["sha"] if first.get("parents") else pr["base"]["ref"]
                try:
                    out["files"] = gh.compare(rp, f"{base}...{last['sha']}")["files"]
                except GitHubError:
                    pass
        return out

    @r.get("/github/{owner}/{name}/commits")
    def commits(owner: str, name: str, ref: str | None = None, page: int = 1):
        rp = repo(owner, name)
        return {"branches": gh.branches_json(rp), "default_branch": rp["default_branch"],
                "commits": gh.list_commits(rp, sha=ref, page=page, per_page=50)}

    @r.get("/github/{owner}/{name}/commit/{sha}")
    def commit(owner: str, name: str, sha: str):
        rp = repo(owner, name)
        c = gh.get_commit(rp, sha)
        c["checks"] = gh.list_check_runs(rp, c["sha"])
        return c

    @r.get("/github/{owner}/{name}/tree")
    def tree(owner: str, name: str, ref: str | None = None, path: str = ""):
        import base64

        rp = repo(owner, name)
        try:
            got = gh.get_content(rp, path, ref)
        except GitHubError as e:
            raise HTTPException(404, str(e))
        if isinstance(got, list):
            return {"type": "dir", "path": path, "entries": [{"name": e["name"], "path": e["path"],
                                                              "type": e["type"]} for e in got]}
        text = base64.b64decode(got["content"]).decode(errors="replace")
        return {"type": "file", "path": path, "content": text}

    # ---- errors -----------------------------------------------------------------------

    @r.get("/tools")
    def tools():
        return {"tools": sorted(box.tools)}

    _ = SlackError  # re-exported for callers that catch it
    return r
