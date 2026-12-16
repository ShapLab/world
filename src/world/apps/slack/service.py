"""The simulated Slack workspace.

Return values follow the Slack Web API's JSON (``{"ok": true, ...}``), so
they serve both the Composio-shaped tools and the real Web API paths under
``/slack/api/<method>``. Errors raise ``SlackError`` with Slack's own error
codes (``channel_not_found``, ``not_in_channel``...).

Visibility follows Slack: anyone can read public channels; private channels
and DMs only by members. Posting needs membership.
"""

from __future__ import annotations

import base64
import hashlib
import re
import sqlite3
from datetime import datetime

from world.core.world import World


class SlackError(Exception):
    def __init__(self, code: str, status: int = 200):
        super().__init__(code)
        self.code, self.status = code, status


def _hid(prefix: str, key: str, n: int = 10) -> str:
    digest = hashlib.sha1(key.encode()).digest()
    return prefix + base64.b32encode(digest).decode()[:n]


MENTION = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")
CHANNEL_REF = re.compile(r"<#([CGD][A-Z0-9]+)(?:\|[^>]*)?>")


class Slack:
    def __init__(self, world: World):
        self.world = world
        self.team_id = _hid("T", world.meta["name"], 8)

    # ---- users -------------------------------------------------------------

    def ensure_user(self, login: str, real_name: str, email: str | None = None, title: str = "",
                    is_bot: bool = False) -> str:
        uid = _hid("U", login)
        with self.world.tx() as c:
            c.execute("INSERT OR IGNORE INTO slack_users (id, login, name, real_name, email, title, is_bot)"
                      " VALUES (?,?,?,?,?,?,?)", (uid, login, login, real_name, email, title, int(is_bot)))
        return uid

    def user_row(self, ref: str) -> sqlite3.Row:
        """A user by Slack ID, login, @login, handle or email."""
        ref = ref.strip().lstrip("@")
        m = MENTION.fullmatch(f"<@{ref}>") if ref[:1] in "UW" else None
        row = self.world.query_one(
            "SELECT * FROM slack_users WHERE id=? OR login=? OR name=? OR lower(email)=lower(?)",
            (m.group(1) if m else ref, ref, ref, ref))
        if row is None:
            raise SlackError("user_not_found")
        return row

    def uid(self, login: str) -> str:
        return self.user_row(login)["id"]

    def users(self) -> list[sqlite3.Row]:
        return self.world.query("SELECT * FROM slack_users ORDER BY is_bot, real_name")

    def user_json(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "team_id": self.team_id, "name": row["name"], "deleted": False,
            "real_name": row["real_name"], "tz": row["tz"], "is_bot": bool(row["is_bot"]),
            "is_admin": False, "is_app_user": False,
            "profile": {"real_name": row["real_name"], "display_name": row["name"],
                        "real_name_normalized": row["real_name"], "email": row["email"],
                        "title": row["title"] or "", "team": self.team_id},
        }

    # ---- channels ----------------------------------------------------------

    def create_channel(self, actor: str, name: str, *, private: bool = False, topic: str = "",
                       purpose: str = "", members: list[str] | None = None) -> dict:
        name = re.sub(r"[^a-z0-9_-]", "-", name.strip().lstrip("#").lower())[:80]
        if self.world.query_one("SELECT 1 FROM slack_channels WHERE name=?", (name,)):
            raise SlackError("name_taken")
        cid = _hid("G" if private else "C", name)
        creator = self.uid(actor)
        with self.world.tx() as c:
            c.execute("INSERT INTO slack_channels (id, name, kind, topic, purpose, creator, created)"
                      " VALUES (?,?,?,?,?,?,?)", (cid, name, "private" if private else "public", topic,
                                                  purpose, creator, self._now_s()))
            for uid in {creator, *(self.uid(m) for m in members or [])}:
                c.execute("INSERT OR IGNORE INTO slack_members VALUES (?,?)", (cid, uid))
        if not private:
            self.world.emit("slack", "SLACK_CHANNEL_CREATED", {"created": self._now_s(), "creator": creator,
                                                              "id": cid, "name": name}, actor, {"channel": cid})
        return self.channel_json(self.channel_row(cid), actor)

    def channel_row(self, ref: str) -> sqlite3.Row:
        ref = ref.strip()
        m = CHANNEL_REF.fullmatch(ref)
        ref = m.group(1) if m else ref.lstrip("#")
        row = self.world.query_one("SELECT * FROM slack_channels WHERE id=? OR name=?", (ref, ref))
        if row is None:
            raise SlackError("channel_not_found")
        return row

    def members(self, cid: str) -> list[str]:
        return [r["user_id"] for r in self.world.query(
            "SELECT user_id FROM slack_members WHERE channel_id=? ORDER BY user_id", (cid,))]

    def member_logins(self, cid: str) -> list[str]:
        return [r["login"] for r in self.world.query(
            "SELECT u.login FROM slack_members m JOIN slack_users u ON u.id=m.user_id WHERE m.channel_id=?",
            (cid,))]

    def is_member(self, cid: str, actor: str) -> bool:
        return self.world.query_one("SELECT 1 FROM slack_members WHERE channel_id=? AND user_id=?",
                                    (cid, self.uid(actor))) is not None

    def readable(self, actor: str, ref: str) -> sqlite3.Row:
        row = self.channel_row(ref)
        if row["kind"] != "public" and not self.is_member(row["id"], actor):
            raise SlackError("channel_not_found")  # Slack hides what you can't see
        return row

    def channel_json(self, row: sqlite3.Row, actor: str | None = None) -> dict:
        members = self.members(row["id"])
        me = self.uid(actor) if actor else None
        if row["kind"] == "im":
            other = next((u for u in members if u != me), members[0] if members else None)
            return {"id": row["id"], "created": row["created"], "is_im": True, "is_org_shared": False,
                    "user": other, "is_user_deleted": False, "priority": 0}
        return {
            "id": row["id"], "name": row["name"], "is_channel": row["kind"] == "public",
            "is_group": row["kind"] == "private", "is_im": False, "is_mpim": False,
            "is_private": row["kind"] == "private", "created": row["created"], "creator": row["creator"],
            "is_archived": bool(row["is_archived"]), "is_general": row["name"] == "general",
            "name_normalized": row["name"], "is_member": me in members if me else False,
            "num_members": len(members), "context_team_id": self.team_id,
            "topic": {"value": row["topic"], "creator": row["creator"], "last_set": row["created"]},
            "purpose": {"value": row["purpose"], "creator": row["creator"], "last_set": row["created"]},
        }

    def list_channels(self, actor: str, types: str = "public_channel", exclude_archived: bool = False,
                      member_only: bool = False) -> list[dict]:
        kinds = {"public_channel": "public", "private_channel": "private", "im": "im"}
        wanted = {kinds[t.strip()] for t in (types or "public_channel").split(",") if t.strip() in kinds}
        me = self.uid(actor)
        out = []
        for row in self.world.query("SELECT * FROM slack_channels ORDER BY kind, name, id"):
            if row["kind"] not in wanted or (exclude_archived and row["is_archived"]):
                continue
            member = me in self.members(row["id"])
            if (row["kind"] != "public" or member_only) and not member:
                continue
            out.append(self.channel_json(row, actor))
        return out

    def join(self, actor: str, channel: str) -> dict:
        row = self.channel_row(channel)
        if row["kind"] != "public" and not self.is_member(row["id"], actor):
            raise SlackError("method_not_supported_for_channel_type")
        with self.world.tx() as c:
            c.execute("INSERT OR IGNORE INTO slack_members VALUES (?,?)", (row["id"], self.uid(actor)))
        return self.channel_json(row, actor)

    def invite(self, actor: str, channel: str, users: list[str]) -> dict:
        row = self.readable(actor, channel)
        if not self.is_member(row["id"], actor):
            raise SlackError("not_in_channel")
        with self.world.tx() as c:
            for u in users:
                c.execute("INSERT OR IGNORE INTO slack_members VALUES (?,?)", (row["id"], self.user_row(u)["id"]))
        return self.channel_json(row, actor)

    def open_dm(self, actor: str, users: list[str]) -> dict:
        ids = sorted({self.uid(actor), *(self.user_row(u)["id"] for u in users)})
        if len(ids) != 2:
            raise SlackError("not_supported")  # group DMs are not simulated yet
        cid = _hid("D", ",".join(ids))
        existing = self.world.query_one("SELECT * FROM slack_channels WHERE id=?", (cid,))
        if not existing:
            with self.world.tx() as c:
                c.execute("INSERT INTO slack_channels (id, name, kind, creator, created) VALUES (?,?,?,?,?)",
                          (cid, None, "im", ids[0], self._now_s()))
                for u in ids:
                    c.execute("INSERT OR IGNORE INTO slack_members VALUES (?,?)", (cid, u))
        return {"no_op": bool(existing), "already_open": bool(existing),
                "channel": self.channel_json(self.channel_row(cid), actor)}

    def set_topic(self, actor: str, channel: str, topic: str) -> dict:
        row = self.readable(actor, channel)
        with self.world.tx() as c:
            c.execute("UPDATE slack_channels SET topic=? WHERE id=?", (topic, row["id"]))
        return self.channel_json(self.channel_row(row["id"]), actor)

    # ---- messages ----------------------------------------------------------

    def _now_s(self) -> int:
        return int(self.world.now().timestamp())

    def _new_ts(self, c: sqlite3.Connection, cid: str) -> str:
        sec = self._now_s()
        last = c.execute("SELECT ts FROM slack_messages WHERE channel_id=? AND ts >= ? ORDER BY ts DESC LIMIT 1",
                         (cid, f"{sec}.000000")).fetchone()
        micro = int(last["ts"].split(".")[1]) + 1 if last else 0
        return f"{sec}.{micro:06d}"

    def message_row(self, cid: str, ts: str) -> sqlite3.Row:
        row = self.world.query_one("SELECT * FROM slack_messages WHERE channel_id=? AND ts=? AND deleted=0",
                                   (cid, ts))
        if row is None:
            raise SlackError("message_not_found")
        return row

    def message_json(self, row: sqlite3.Row) -> dict:
        user = self.world.query_one("SELECT * FROM slack_users WHERE id=?", (row["user_id"],))
        out = {"type": "message", "user": row["user_id"], "text": row["text"], "ts": row["ts"],
               "team": self.team_id}
        if user and user["is_bot"]:
            out["bot_id"] = _hid("B", user["login"])
        if row["thread_ts"]:
            out["thread_ts"] = row["thread_ts"]
        if row["thread_ts"] == row["ts"]:  # a thread parent
            replies = self.world.query(
                "SELECT user_id, ts FROM slack_messages WHERE channel_id=? AND thread_ts=? AND ts!=? AND deleted=0"
                " ORDER BY ts", (row["channel_id"], row["ts"], row["ts"]))
            if replies:
                out.update(reply_count=len(replies), latest_reply=replies[-1]["ts"],
                           reply_users=list(dict.fromkeys(r["user_id"] for r in replies)),
                           reply_users_count=len({r["user_id"] for r in replies}))
        if row["edited_ts"]:
            out["edited"] = {"user": row["user_id"], "ts": row["edited_ts"]}
        reactions: dict[str, list[str]] = {}
        for r in self.world.query("SELECT name, user_id FROM slack_reactions WHERE channel_id=? AND ts=?"
                                  " ORDER BY rowid", (row["channel_id"], row["ts"])):
            reactions.setdefault(r["name"], []).append(r["user_id"])
        if reactions:
            out["reactions"] = [{"name": n, "users": u, "count": len(u)} for n, u in reactions.items()]
        return out

    def post_message(self, actor: str, channel: str, text: str, thread_ts: str | None = None,
                     reply_broadcast: bool = False) -> dict:
        if not (text or "").strip():
            raise SlackError("no_text")
        if len(text) > 40_000:
            raise SlackError("msg_too_long")
        row = self.channel_row(channel)
        if row["kind"] != "public" and not self.is_member(row["id"], actor):
            raise SlackError("channel_not_found")
        if row["is_archived"]:
            raise SlackError("is_archived")
        if not self.is_member(row["id"], actor):
            raise SlackError("not_in_channel")
        cid, user = row["id"], self.uid(actor)
        with self.world.tx() as c:
            if thread_ts:
                parent = c.execute("SELECT * FROM slack_messages WHERE channel_id=? AND ts=? AND deleted=0",
                                   (cid, thread_ts)).fetchone()
                if parent is None:
                    raise SlackError("thread_not_found")
                thread_ts = parent["thread_ts"] or parent["ts"]  # replying to a reply joins its thread
                c.execute("UPDATE slack_messages SET thread_ts=ts WHERE channel_id=? AND ts=?", (cid, thread_ts))
            ts = self._new_ts(c, cid)
            c.execute("INSERT INTO slack_messages (channel_id, ts, user_id, text, thread_ts) VALUES (?,?,?,?,?)",
                      (cid, ts, user, text, thread_ts))
        msg = self.message_json(self.message_row(cid, ts))
        kind = {"public": "channel", "private": "group", "im": "im"}[row["kind"]]
        payload = {"channel": cid, "channel_type": kind, "text": text, "ts": ts, "user": user,
                   "team_id": self.team_id, "event_ts": ts, "type": "message"}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        if "bot_id" in msg:
            payload["bot_id"] = msg["bot_id"]
        slug = "SLACK_DIRECT_MESSAGE_RECEIVED" if row["kind"] == "im" else "SLACK_CHANNEL_MESSAGE_RECEIVED"
        self.world.emit("slack", slug, payload, actor,
                        {"channel": cid, "ts": ts, "audience": self.member_logins(cid)})
        return {"ok": True, "channel": cid, "ts": ts, "message": msg}

    def update_message(self, actor: str, channel: str, ts: str, text: str) -> dict:
        row = self.readable(actor, channel)
        msg = self.message_row(row["id"], ts)
        if msg["user_id"] != self.uid(actor):
            raise SlackError("cant_update_message")
        with self.world.tx() as c:
            c.execute("UPDATE slack_messages SET text=?, edited_ts=? WHERE channel_id=? AND ts=?",
                      (text, f"{self._now_s()}.000000", row["id"], ts))
        return {"ok": True, "channel": row["id"], "ts": ts, "text": text,
                "message": self.message_json(self.message_row(row["id"], ts))}

    def delete_message(self, actor: str, channel: str, ts: str) -> dict:
        row = self.readable(actor, channel)
        msg = self.message_row(row["id"], ts)
        if msg["user_id"] != self.uid(actor):
            raise SlackError("cant_delete_message")
        with self.world.tx() as c:
            c.execute("UPDATE slack_messages SET deleted=1 WHERE channel_id=? AND ts=?", (row["id"], ts))
        return {"ok": True, "channel": row["id"], "ts": ts}

    def history(self, actor: str, channel: str, *, limit: int = 100, oldest: str | None = None,
                latest: str | None = None, inclusive: bool = False, cursor: str | None = None) -> dict:
        row = self.readable(actor, channel)
        sql = "SELECT * FROM slack_messages WHERE channel_id=? AND deleted=0 AND (thread_ts IS NULL OR thread_ts=ts)"
        params: list = [row["id"]]
        if oldest:
            sql += f" AND CAST(ts AS REAL) {'>=' if inclusive else '>'} ?"
            params.append(float(oldest))
        if latest:
            sql += f" AND CAST(ts AS REAL) {'<=' if inclusive else '<'} ?"
            params.append(float(latest))
        rows = self.world.query(sql + " ORDER BY CAST(ts AS REAL) DESC", tuple(params))
        return self._paged(rows, limit, cursor, "messages")

    def replies(self, actor: str, channel: str, ts: str, *, limit: int = 1000, cursor: str | None = None) -> dict:
        row = self.readable(actor, channel)
        parent = self.message_row(row["id"], ts)
        root = parent["thread_ts"] or parent["ts"]
        rows = self.world.query(
            "SELECT * FROM slack_messages WHERE channel_id=? AND deleted=0 AND (ts=? OR thread_ts=?)"
            " ORDER BY CAST(ts AS REAL)", (row["id"], root, root))
        return self._paged(rows, limit, cursor, "messages")

    def _paged(self, rows, limit: int, cursor: str | None, key: str) -> dict:
        start = _offset_cursor(cursor)
        page = rows[start : start + limit]
        more = start + limit < len(rows)
        nxt = base64.b64encode(f"offset:{start + limit}".encode()).decode() if more else ""
        return {"ok": True, key: [self.message_json(r) for r in page], "has_more": more,
                "response_metadata": {"next_cursor": nxt}}

    # ---- reactions ---------------------------------------------------------

    def react(self, actor: str, channel: str, ts: str, name: str, add: bool = True) -> dict:
        row = self.readable(actor, channel)
        msg = self.message_row(row["id"], ts)
        name = name.strip(":")
        uid = self.uid(actor)
        with self.world.tx() as c:
            exists = c.execute("SELECT 1 FROM slack_reactions WHERE channel_id=? AND ts=? AND name=? AND user_id=?",
                               (row["id"], ts, name, uid)).fetchone()
            if add and exists:
                raise SlackError("already_reacted")
            if not add and not exists:
                raise SlackError("no_reaction")
            if add:
                c.execute("INSERT INTO slack_reactions VALUES (?,?,?,?)", (row["id"], ts, name, uid))
            else:
                c.execute("DELETE FROM slack_reactions WHERE channel_id=? AND ts=? AND name=? AND user_id=?",
                          (row["id"], ts, name, uid))
        self.world.emit("slack", "SLACK_MESSAGE_REACTION_ADDED" if add else "SLACK_MESSAGE_REACTION_REMOVED", {
            "event_ts": f"{self._now_s()}.000000", "message_channel": row["id"], "message_ts": ts,
            "message_user": msg["user_id"], "reaction": name, "team_id": self.team_id, "user": uid,
        }, actor, {"channel": row["id"], "ts": ts, "audience": self.member_logins(row["id"])})
        return {"ok": True}

    def reactions(self, actor: str, channel: str, ts: str) -> dict:
        row = self.readable(actor, channel)
        return {"ok": True, "type": "message", "channel": row["id"],
                "message": self.message_json(self.message_row(row["id"], ts))}

    # ---- search ------------------------------------------------------------

    def search(self, actor: str, query: str, *, count: int = 20, page: int = 1, sort: str = "score",
               sort_dir: str = "desc") -> dict:
        """Supports words (all must match), "quoted phrases", in:#channel, from:@user,
        before:/after:/on:YYYY-MM-DD and is:thread."""
        terms, filters = _parse_query(query)
        me = self.uid(actor)
        sql = ("SELECT m.*, ch.name AS channel_name, ch.kind FROM slack_messages m"
               " JOIN slack_channels ch ON ch.id=m.channel_id WHERE m.deleted=0"
               " AND (ch.kind='public' OR EXISTS (SELECT 1 FROM slack_members x WHERE x.channel_id=ch.id"
               " AND x.user_id=?))")
        params: list = [me]
        for k, v in filters:
            if k == "in":
                sql += " AND m.channel_id=?"
                params.append(self.channel_row(v)["id"] if not v.startswith("@") else
                              self.dm_id(actor, v))  # don't open a DM just by searching it
            elif k == "from":
                sql += " AND m.user_id=?"
                params.append(self.user_row(v)["id"])
            elif k in ("before", "after", "on"):
                day = self._search_day(k, v)
                if k == "before":
                    sql += " AND CAST(m.ts AS REAL) < ?"
                    params.append(day)
                elif k == "after":
                    sql += " AND CAST(m.ts AS REAL) >= ?"
                    params.append(day + 86400)
                else:
                    sql += " AND CAST(m.ts AS REAL) >= ? AND CAST(m.ts AS REAL) < ?"
                    params += [day, day + 86400]
            elif k == "is" and v == "thread":
                sql += " AND m.thread_ts IS NOT NULL"
        for t in terms:
            sql += " AND lower(m.text) LIKE ?"
            params.append(f"%{t.lower()}%")
        rows = self.world.query(sql, tuple(params))
        if sort == "timestamp" or not terms:
            rows = sorted(rows, key=lambda r: float(r["ts"]), reverse=sort_dir != "asc")
        else:
            rows = sorted(rows, key=lambda r: (sum(r["text"].lower().count(t.lower()) for t in terms),
                                               float(r["ts"])), reverse=sort_dir != "asc")
        total = len(rows)
        page_rows = rows[(page - 1) * count : page * count]
        matches = []
        for r in page_rows:
            user = self.world.query_one("SELECT name FROM slack_users WHERE id=?", (r["user_id"],))
            matches.append({**self.message_json(r), "username": user["name"] if user else None,
                            "channel": {"id": r["channel_id"], "name": r["channel_name"],
                                        "is_private": r["kind"] != "public", "is_im": r["kind"] == "im"},
                            "permalink": self.permalink(r["channel_id"], r["ts"])})
        pages = max(1, -(-total // count))
        return {"ok": True, "query": query, "messages": {
            "total": total, "matches": matches,
            "paging": {"count": count, "total": total, "page": page, "pages": pages},
            "pagination": {"total_count": total, "page": page, "per_page": count, "page_count": pages}}}

    def _search_day(self, key: str, value: str) -> int:
        """Midnight UTC of a search date: YYYY-MM-DD, today or yesterday (world clock)."""
        today = int(self.world.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        if value.lower() == "today":
            return today
        if value.lower() == "yesterday":
            return today - 86400
        try:
            return int(datetime.fromisoformat(value + "T00:00:00+00:00").timestamp())
        except ValueError:
            raise SlackError(f"sim_gap: {key}:{value} is not supported; use YYYY-MM-DD, today or yesterday")

    def dm_id(self, actor: str, user: str) -> str:
        """ID of the DM between actor and user, whether or not it has been opened."""
        return _hid("D", ",".join(sorted({self.uid(actor), self.user_row(user)["id"]})))

    def permalink(self, cid: str, ts: str) -> str:
        from world.apps.github.serialize import base_url

        return f"{base_url()}/ui/#/slack/{cid}/{ts}"

    # ---- helpers for builders and the UI -------------------------------------

    def link_mentions(self, text: str) -> str:
        """Turn @login / @handle into Slack's <@U…> form, as Slack's composer does."""
        def sub(m):
            try:
                return f"<@{self.user_row(m.group(1))['id']}>"
            except SlackError:
                return m.group(0)
        return re.sub(r"(?<![<\w])@([a-z0-9][a-z0-9._-]*[a-z0-9])", sub, text)

    def auth_test(self, actor: str) -> dict:
        u = self.user_row(actor)
        from world.apps.github.serialize import base_url

        out = {"ok": True, "url": f"{base_url()}/ui/#/slack", "team": self.world.meta["name"],
               "user": u["name"], "team_id": self.team_id, "user_id": u["id"]}
        if u["is_bot"]:
            out["bot_id"] = _hid("B", u["login"])
        return out


def _offset_cursor(cursor: str | None) -> int:
    """Decode an ``offset:N`` cursor; anything else is Slack's invalid_cursor."""
    if not cursor:
        return 0
    try:
        kind, n = base64.b64decode(cursor, validate=True).decode().split(":")
        if kind != "offset" or int(n) < 0:
            raise ValueError(cursor)
        return int(n)
    except ValueError:  # binascii.Error and UnicodeDecodeError are ValueErrors
        raise SlackError("invalid_cursor") from None


def int_cursor(cursor: str | None) -> int:
    """Cursors of the list tools are plain offsets."""
    if not cursor:
        return 0
    if not cursor.isdigit():
        raise SlackError("invalid_cursor")
    return int(cursor)


def _parse_query(q: str) -> tuple[list[str], list[tuple[str, str]]]:
    terms, filters = [], []
    for m in re.finditer(r'"([^"]+)"|(\S+)', q):
        tok = m.group(1) or m.group(2)
        if m.group(2) and ":" in tok and tok.split(":", 1)[0] in ("in", "from", "before", "after", "on", "is"):
            k, v = tok.split(":", 1)
            filters.append((k, v.lstrip("#") if k == "in" and v.startswith("#") else v))
        else:
            terms.append(tok)
    return terms, filters
