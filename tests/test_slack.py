import json

import httpx

from world.core.tools import Toolbox
from world.triggers.delivery import deliver_pending, subscribe


def run(box, slug, args, actor="glicko-bot"):
    r = box.execute(slug, args, actor)
    assert r["successful"], r["error"]
    return r["data"]


def test_agent_sees_only_what_a_member_would(tandem):
    box = Toolbox(tandem)
    names = [c["name"] for c in run(box, "SLACK_LIST_CONVERSATIONS", {"types": "public_channel"})["channels"]]
    assert names == ["engineering", "general", "support"]  # not #random
    # Public channels are readable anyway, but posting needs membership.
    assert run(box, "SLACK_FETCH_CONVERSATION_HISTORY", {"channel": "random"})["messages"]
    r = box.execute("SLACK_SEND_MESSAGE", {"channel": "random", "markdown_text": "hi"}, "glicko-bot")
    assert not r["successful"] and r["error"] == "not_in_channel"


def test_history_threads_and_mentions(tandem):
    box = Toolbox(tandem)
    hist = run(box, "SLACK_FETCH_CONVERSATION_HISTORY", {"channel": "support"})["messages"]
    assert [m["text"][:10] for m in hist] == ["Second rep", "Brightline"]  # newest first, no replies
    parent = hist[1]
    assert parent["reply_count"] == 1 and parent["reactions"] == [
        {"name": "eyes", "users": [box.slack.uid("sam")], "count": 1}]
    thread = run(box, "SLACK_FETCH_MESSAGE_THREAD_FROM_A_CONVERSATION",
                 {"channel": "support", "ts": parent["ts"]})["messages"]
    assert [m["user"] for m in thread] == [box.slack.uid("neha"), box.slack.uid("marco")]
    welcome = run(box, "SLACK_SEARCH_MESSAGES", {"query": "new engineering agent"})["messages"]["matches"][0]
    assert f"<@{box.slack.uid('glicko-bot')}>" in welcome["text"]


def test_search_modifiers(tandem):
    box = Toolbox(tandem)
    m = run(box, "SLACK_SEARCH_MESSAGES", {"query": "activation in:#general from:@neha after:2026-09-10",
                                              "sort": "timestamp"})
    assert [x["text"][:30] for x in m["messages"]["matches"]] == [
        "Weekly metrics: 44 new teams, ", "Weekly metrics: 38 new teams, "]
    assert run(box, "SLACK_SEARCH_MESSAGES", {"query": "ramen"})["messages"]["total"] == 1  # public #random


def test_events_are_scoped_to_conversations_the_agent_is_in(tandem):
    box = Toolbox(tandem)
    got = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda req: got.append(json.loads(req.content)) or httpx.Response(200)))
    subscribe(tandem, "http://agent.local/hook")
    run(box, "SLACK_SEND_MESSAGE", {"channel": "random", "markdown_text": "lunch?"}, "marco")
    sent = run(box, "SLACK_SEND_MESSAGE", {"channel": "support", "markdown_text": "third invite report"}, "neha")
    run(box, "SLACK_ADD_REACTION_TO_AN_ITEM", {"channel": "support", "timestamp": sent["ts"], "name": "eyes"},
        "sam")
    dm = run(box, "SLACK_OPEN_DM", {"users": box.slack.uid("glicko-bot")}, "priya")["channel"]["id"]
    run(box, "SLACK_SEND_MESSAGE", {"channel": dm, "markdown_text": "can you look at #2?"}, "priya")
    deliver_pending(tandem, client)
    assert [(e["metadata"]["trigger_slug"], e["metadata"]["world_actor"]) for e in got] == [
        ("SLACK_CHANNEL_MESSAGE_RECEIVED", "neha"),
        ("SLACK_MESSAGE_REACTION_ADDED", "sam"),
        ("SLACK_DIRECT_MESSAGE_RECEIVED", "priya"),
    ]
    msg = got[0]["data"]
    assert msg["channel_type"] == "channel" and msg["user"] == box.slack.uid("neha") and msg["ts"] == sent["ts"]


def test_threads_edits_and_permissions(tandem):
    box = Toolbox(tandem)
    root = run(box, "SLACK_SEND_MESSAGE", {"channel": "engineering", "markdown_text": "looking at invites"})
    reply = run(box, "SLACK_SEND_MESSAGE", {"channel": "engineering", "markdown_text": "found it",
                                            "thread_ts": root["ts"]})
    nested = run(box, "SLACK_SEND_MESSAGE", {"channel": "engineering", "markdown_text": "PR up",
                                             "thread_ts": reply["ts"]})  # replying to a reply joins the thread
    assert nested["message"]["thread_ts"] == root["ts"]
    assert root["ts"] < reply["ts"] < nested["ts"]  # same world second, still unique and ordered
    r = box.execute("SLACK_UPDATES_A_SLACK_MESSAGE", {"channel": "engineering", "ts": root["ts"],
                                                       "markdown_text": "x"}, "sam")
    assert r["error"] == "cant_update_message"
    run(box, "SLACK_UPDATES_A_SLACK_MESSAGE", {"channel": "engineering", "ts": root["ts"],
                                               "markdown_text": "looking at invite redirects"})
    top = run(box, "SLACK_FETCH_CONVERSATION_HISTORY", {"channel": "engineering", "limit": 1})["messages"][0]
    assert top["text"] == "looking at invite redirects" and top["reply_count"] == 2 and "edited" in top
    assert box.execute("SLACK_SEND_MESSAGE", {"channel": "nope", "text": "x"}, "sam")["error"] == "channel_not_found"


def test_web_api_paths(server, tandem):
    base, _ = server
    auth = {"Authorization": "Bearer xoxb-world-glicko-bot"}
    me = httpx.post(f"{base}/slack/api/auth.test", headers=auth).json()
    assert me["ok"] and me["user"] == "glicko-bot" and "bot_id" in me
    posted = httpx.post(f"{base}/slack/api/chat.postMessage", headers=auth,
                        data={"channel": "engineering", "text": "hello from the SDK"}).json()
    assert posted["ok"] and posted["message"]["text"] == "hello from the SDK"
    hist = httpx.post(f"{base}/slack/api/conversations.history", headers=auth,
                      json={"channel": posted["channel"], "limit": 1}).json()
    assert hist["messages"][0]["ts"] == posted["ts"]
    assert httpx.post(f"{base}/slack/api/chat.postMessage", headers=auth,
                      data={"channel": "random", "text": "x"}).json() == {"ok": False, "error": "not_in_channel"}
    assert httpx.post(f"{base}/slack/api/files.upload", headers=auth).json()["error"] == "unknown_method"
    slugs = [r["slug"] for r in tandem.query("SELECT slug FROM tool_calls ORDER BY id")]
    assert slugs == ["slack.web:auth.test", "slack.web:chat.postMessage", "slack.web:conversations.history",
                     "slack.web:chat.postMessage", "slack.web:files.upload"]


def test_composio_tool_listing_includes_slack(server):
    base, _ = server
    items = httpx.get(f"{base}/api/v3.1/tools", params={"toolkit_slug": "slack"}).json()["items"]
    slugs = {t["slug"] for t in items}
    assert {"SLACK_SEND_MESSAGE", "SLACK_FETCH_CONVERSATION_HISTORY", "SLACK_SEARCH_MESSAGES"} <= slugs
    assert all(t["toolkit"]["slug"] == "slack" for t in items)


def test_bad_input_is_a_slack_error_not_a_crash(tandem):
    box = Toolbox(tandem)
    for slug, args in [("SLACK_FETCH_CONVERSATION_HISTORY", {"channel": "support", "cursor": "100"}),
                       ("SLACK_FETCH_CONVERSATION_HISTORY", {"channel": "support", "cursor": "next"}),
                       ("SLACK_LIST_ALL_CHANNELS", {"cursor": "b2Zmc2V0OjE="}),
                       ("SLACK_LIST_ALL_USERS", {"cursor": "abc"})]:
        r = box.execute(slug, args, "glicko-bot")
        assert r["error"] == "invalid_cursor", (slug, args, r)
    r = box.execute("SLACK_SEARCH_MESSAGES", {"query": "invite after:last-week"}, "glicko-bot")
    assert not r["successful"] and r["error"].startswith("sim_gap:")
    run(box, "SLACK_SEARCH_MESSAGES", {"query": "invite on:today after:yesterday"})  # Slack's relative dates work


def test_searching_a_dm_does_not_open_it(tandem):
    box = Toolbox(tandem)
    before = len(run(box, "SLACK_LIST_CONVERSATIONS", {"types": "im"})["channels"])
    assert run(box, "SLACK_SEARCH_MESSAGES", {"query": "in:@marco anything"})["messages"]["total"] == 0
    assert len(run(box, "SLACK_LIST_CONVERSATIONS", {"types": "im"})["channels"]) == before
