"""Composio-shaped Slack tools.

Slugs and argument names follow Composio's Slack toolkit. ``data`` is the
Slack Web API response body, as Composio returns for Slack. Channels can be
given by ID or name, users by ID, handle or email, as Composio allows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from world.apps.slack.service import Slack, SlackError


class Args(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


@dataclass
class Tool:
    slug: str
    name: str
    description: str
    args: type[Args]
    run: Callable[[Slack, str, Any], Any]

    def schema(self) -> dict:
        return {"slug": self.slug, "name": self.name, "description": self.description,
                "toolkit": {"slug": "slack", "name": "Slack"}, "input_parameters": self.args.model_json_schema()}


TOOLS: dict[str, Tool] = {}


def tool(slug: str, name: str, description: str, args: type[Args]):
    def deco(fn):
        TOOLS[slug] = Tool(slug, name, description, args, fn)
        return fn
    return deco


CHANNEL = Field(description="Channel ID (C…, G…, D…) or name without '#'.")
TS = Field(description="Message timestamp, e.g. '1765432100.000100'.")


def _csv(v):
    return ",".join(v) if isinstance(v, list) else v


# ---- messages ----------------------------------------------------------------


class SendMessage(Args):
    channel: str = CHANNEL
    markdown_text: str | None = Field(None, description="Message text in Markdown. Mention people as <@USERID>.")
    text: str | None = Field(None, description="Plain text (use markdown_text instead).")
    thread_ts: str | None = Field(None, description="Reply in the thread of this parent message.")
    reply_broadcast: bool = Field(False, description="Also show a thread reply in the channel.")
    blocks: Any = Field(None, description="Block Kit blocks (not supported by this simulation).")


@tool("SLACK_SEND_MESSAGE", "Send message",
      "Posts a message to a Slack channel, DM, or private group. Provide markdown_text (preferred) or text. "
      "Pass thread_ts to reply in a thread. Fails with not_in_channel or channel_not_found without access.",
      SendMessage)
def send_message(s: Slack, actor: str, a: SendMessage):
    if a.blocks and not (a.markdown_text or a.text):
        raise SlackError("sim_gap: blocks are not supported; use markdown_text")
    return s.post_message(actor, a.channel, a.markdown_text or a.text or "", a.thread_ts, a.reply_broadcast)


TOOLS["SLACK_CHAT_POST_MESSAGE"] = Tool("SLACK_CHAT_POST_MESSAGE", "Send message",
                                        "Alias of SLACK_SEND_MESSAGE (chat.postMessage).", SendMessage, send_message)


class UpdateMessage(Args):
    channel: str = CHANNEL
    ts: str = TS
    markdown_text: str | None = None
    text: str | None = None


@tool("SLACK_UPDATES_A_SLACK_MESSAGE", "Update a Slack message",
      "Edits a message you posted, identified by channel and ts.", UpdateMessage)
def update_message(s, actor, a: UpdateMessage):
    return s.update_message(actor, a.channel, a.ts, a.markdown_text or a.text or "")


class ChannelTs(Args):
    channel: str = CHANNEL
    ts: str = Field(validation_alias=AliasChoices("ts", "timestamp"), description="Message timestamp.")


@tool("SLACK_DELETES_A_MESSAGE_FROM_A_CHAT", "Delete a message from a chat",
      "Deletes a message you posted, identified by channel and ts.", ChannelTs)
def delete_message(s, actor, a: ChannelTs):
    return s.delete_message(actor, a.channel, a.ts)


class History(Args):
    channel: str = CHANNEL
    limit: int = Field(100, ge=1, le=1000)
    oldest: str | None = Field(None, description="Only messages after this ts.")
    latest: str | None = Field(None, description="Only messages before this ts.")
    inclusive: bool = False
    cursor: str | None = None


@tool("SLACK_FETCH_CONVERSATION_HISTORY", "Fetch conversation history",
      "Fetches messages from a conversation, newest first. Only the main timeline: thread replies are NOT "
      "returned; parents carry thread_ts, reply_count and latest_reply. Use "
      "SLACK_FETCH_MESSAGE_THREAD_FROM_A_CONVERSATION to read a thread.", History)
def history(s, actor, a: History):
    return s.history(actor, a.channel, limit=a.limit, oldest=a.oldest, latest=a.latest, inclusive=a.inclusive,
                     cursor=a.cursor)


class Replies(Args):
    channel: str = CHANNEL
    ts: str = Field(description="ts of the thread's parent message.")
    limit: int = Field(1000, ge=1, le=1000)
    cursor: str | None = None


@tool("SLACK_FETCH_MESSAGE_THREAD_FROM_A_CONVERSATION", "Retrieve conversation replies",
      "Retrieves a thread: the parent message followed by its replies, oldest first.", Replies)
def replies(s, actor, a: Replies):
    return s.replies(actor, a.channel, a.ts, limit=a.limit, cursor=a.cursor)


class Search(Args):
    query: str = Field(description="Search text. Modifiers: in:#channel, from:@user, before:/after:/on:YYYY-MM-DD, "
                                   "\"exact phrase\".")
    count: int = Field(20, ge=1, le=100)
    page: int = Field(1, ge=1)
    sort: str = Field("score", description="score or timestamp")
    sort_dir: str = Field("desc", description="asc or desc")


@tool("SLACK_SEARCH_MESSAGES", "Search messages",
      "Workspace-wide message search. Matches are under messages.matches.", Search)
def search(s, actor, a: Search):
    return s.search(actor, a.query, count=a.count, page=a.page, sort=a.sort, sort_dir=a.sort_dir)


# ---- reactions ---------------------------------------------------------------


class React(Args):
    channel: str = CHANNEL
    timestamp: str = Field(validation_alias=AliasChoices("timestamp", "ts"), description="Message ts.")
    name: str = Field(description="Emoji name without colons, e.g. 'eyes'.")


@tool("SLACK_ADD_REACTION_TO_AN_ITEM", "Add reaction to message",
      "Adds an emoji reaction to a message identified by channel and timestamp.", React)
def add_reaction(s, actor, a: React):
    try:
        return s.react(actor, a.channel, a.timestamp, a.name, add=True)
    except SlackError as e:
        if e.code == "already_reacted":
            return {"ok": True}
        raise


@tool("SLACK_REMOVE_REACTION_FROM_ITEM", "Remove reaction from item",
      "Removes your emoji reaction from a message.", React)
def remove_reaction(s, actor, a: React):
    return s.react(actor, a.channel, a.timestamp, a.name, add=False)


class ReactionsGet(Args):
    channel: str = CHANNEL
    timestamp: str = Field(validation_alias=AliasChoices("timestamp", "ts"))


@tool("SLACK_FETCH_ITEM_REACTIONS", "Fetch item reactions", "Fetches reactions for a message.", ReactionsGet)
def get_reactions(s, actor, a: ReactionsGet):
    return s.reactions(actor, a.channel, a.timestamp)


# ---- channels ----------------------------------------------------------------


class ListChannels(Args):
    types: str = Field("public_channel", description="Comma-separated: public_channel, private_channel, im.")
    exclude_archived: bool = False
    limit: int = Field(100, ge=1, le=1000)
    cursor: str | None = None

    _csv = field_validator("types", mode="before")(_csv)


def _channels_page(items: list, limit: int, cursor: str | None) -> dict:
    start = int(cursor) if cursor else 0
    more = start + limit < len(items)
    return {"ok": True, "channels": items[start : start + limit],
            "response_metadata": {"next_cursor": str(start + limit) if more else ""}}


@tool("SLACK_LIST_ALL_CHANNELS", "List all channels",
      "Lists conversations available to you, filtered by type. Private channels and DMs only if you're a member.",
      ListChannels)
def list_channels(s, actor, a: ListChannels):
    return _channels_page(s.list_channels(actor, a.types, a.exclude_archived), a.limit, a.cursor)


@tool("SLACK_LIST_CONVERSATIONS", "List conversations",
      "Lists conversations you are a member of, filtered by type.", ListChannels)
def list_conversations(s, actor, a: ListChannels):
    return _channels_page(s.list_channels(actor, a.types, a.exclude_archived, member_only=True), a.limit, a.cursor)


class FindChannels(Args):
    query: str = Field(description="Text to find in channel name, topic or purpose.")
    exact_match: bool = False


@tool("SLACK_FIND_CHANNELS", "Find channels",
      "Finds channels by name, topic or purpose, with partial or exact matching.", FindChannels)
def find_channels(s, actor, a: FindChannels):
    q = a.query.lstrip("#").lower()
    found = [c for c in s.list_channels(actor, "public_channel,private_channel")
             if (c["name"] == q if a.exact_match else
                 q in c["name"] or q in c["topic"]["value"].lower() or q in c["purpose"]["value"].lower())]
    return {"ok": True, "channels": found}


class ChannelArg(Args):
    channel: str = CHANNEL


@tool("SLACK_RETRIEVE_CONVERSATION_INFORMATION", "Retrieve conversation information",
      "Gets a conversation's metadata: name, topic, purpose, membership.", ChannelArg)
def conversation_info(s, actor, a: ChannelArg):
    return {"ok": True, "channel": s.channel_json(s.readable(actor, a.channel), actor)}


@tool("SLACK_RETRIEVE_CONVERSATION_MEMBERS_LIST", "Retrieve conversation members",
      "Lists the user IDs in a conversation.", ChannelArg)
def conversation_members(s, actor, a: ChannelArg):
    return {"ok": True, "members": s.members(s.readable(actor, a.channel)["id"]),
            "response_metadata": {"next_cursor": ""}}


@tool("SLACK_JOIN_AN_EXISTING_CONVERSATION", "Join conversation", "Joins a public channel.", ChannelArg)
def join(s, actor, a: ChannelArg):
    return {"ok": True, "channel": s.join(actor, a.channel)}


class Invite(Args):
    channel: str = CHANNEL
    users: str = Field(description="Comma-separated user IDs.")

    _csv = field_validator("users", mode="before")(_csv)


@tool("SLACK_INVITE_USERS_TO_A_SLACK_CHANNEL", "Invite users to a channel",
      "Invites users to a channel you're in.", Invite)
def invite(s, actor, a: Invite):
    return {"ok": True, "channel": s.invite(actor, a.channel, [u for u in a.users.split(",") if u.strip()])}


class CreateChannel(Args):
    name: str
    is_private: bool = False


@tool("SLACK_CREATE_CHANNEL", "Create channel", "Creates a public or private channel.", CreateChannel)
def create_channel(s, actor, a: CreateChannel):
    return {"ok": True, "channel": s.create_channel(actor, a.name, private=a.is_private)}


class Topic(Args):
    channel: str = CHANNEL
    topic: str


@tool("SLACK_SET_THE_TOPIC_OF_A_CONVERSATION", "Set conversation topic", "Sets a channel's topic.", Topic)
def set_topic(s, actor, a: Topic):
    return {"ok": True, "channel": s.set_topic(actor, a.channel, a.topic)}


class OpenDM(Args):
    users: str | None = Field(None, validation_alias=AliasChoices("users", "user_ids"),
                              description="Comma-separated user IDs (one for a DM).")
    channel: str | None = None

    _csv = field_validator("users", mode="before")(_csv)


@tool("SLACK_OPEN_DM", "Open DM", "Opens or resumes a direct message with a user. Returns the conversation ID.",
      OpenDM)
def open_dm(s, actor, a: OpenDM):
    if a.channel:
        return {"ok": True, "channel": s.channel_json(s.readable(actor, a.channel), actor)}
    if not a.users:
        raise SlackError("users_list_not_supplied")
    return {"ok": True, **s.open_dm(actor, [u for u in a.users.split(",") if u.strip()])}


# ---- users ---------------------------------------------------------------------


class ListUsers(Args):
    limit: int = Field(200, ge=1, le=1000)
    cursor: str | None = None


@tool("SLACK_LIST_ALL_USERS", "List all users", "Lists the workspace's users with profile details.", ListUsers)
def list_users(s, actor, a: ListUsers):
    users = [s.user_json(u) for u in s.users()]
    start = int(a.cursor) if a.cursor else 0
    more = start + a.limit < len(users)
    return {"ok": True, "members": users[start : start + a.limit],
            "response_metadata": {"next_cursor": str(start + a.limit) if more else ""}}


class FindUsers(Args):
    search_query: str = Field(validation_alias=AliasChoices("search_query", "query", "name", "email"),
                              description="ID, email, name or handle, partial matches allowed.")


@tool("SLACK_FIND_USERS", "Find users", "Finds users by ID, email, name, display name or title.", FindUsers)
def find_users(s, actor, a: FindUsers):
    q = a.search_query.lstrip("@").lower()
    hits = [s.user_json(u) for u in s.users()
            if q in " ".join(str(u[k] or "") for k in ("id", "login", "name", "real_name", "email", "title")).lower()]
    return {"ok": True, "members": hits}


class UserArg(Args):
    user: str = Field(description="User ID.")


@tool("SLACK_RETRIEVE_DETAILED_USER_INFORMATION", "Retrieve detailed user information",
      "Gets a user's profile.", UserArg)
def user_info(s, actor, a: UserArg):
    return {"ok": True, "user": s.user_json(s.user_row(a.user))}


class EmailArg(Args):
    email: str


@tool("SLACK_LOOKUP_USERS_BY_EMAIL", "Lookup users by email", "Finds a user by email address.", EmailArg)
def by_email(s, actor, a: EmailArg):
    return {"ok": True, "user": s.user_json(s.user_row(a.email))}


class NoArgs(Args):
    pass


@tool("SLACK_TEST_AUTH", "Test authentication", "Tells you who you are in this workspace.", NoArgs)
def test_auth(s, actor, a):
    return s.auth_test(actor)
