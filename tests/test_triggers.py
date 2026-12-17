import json

import httpx

from world.core.tools import Toolbox
from world.triggers.delivery import deliver_pending, subscribe


def test_events_are_delivered_once_in_composio_envelope(tandem):
    got = []
    up = {"ok": False}

    def handler(req: httpx.Request):
        if not up["ok"]:
            raise httpx.ConnectError("agent down")
        got.append(json.loads(req.content))
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    subscribe(tandem, "http://agent.local/webhooks/composio", user_id="u1")
    assert deliver_pending(tandem, client) == 0  # nothing new: history is pre-delivered

    Toolbox(tandem).execute("GITHUB_CREATE_AN_ISSUE", {"owner": "tandem", "repo": "web",
                                                       "title": "Invites look broken"}, "neha")
    assert deliver_pending(tandem, client) == 0  # agent down: kept for later
    up["ok"] = True
    assert deliver_pending(tandem, client) == 1
    assert deliver_pending(tandem, client) == 0

    [env] = got
    assert env["type"] == "composio.trigger.message"
    assert env["metadata"]["trigger_slug"] == "GITHUB_ISSUE_ADDED_EVENT"
    assert env["metadata"]["user_id"] == "u1"
    assert env["metadata"]["world_scope"] == {"owner": "tandem", "repo": "web", "issue_number": 8}
    assert env["data"]["createdBy"] == "neha" and env["data"]["number"] == 8
    assert env["timestamp"] == "2026-10-12T07:00:00Z"


def test_delivery_poll_does_not_end_an_open_transaction(tandem):
    """A poll during a push used to COMMIT the push's transaction out from under it (HTTP 500)."""
    import threading

    from world.triggers.delivery import deliver_pending

    with tandem.tx() as c:
        t = threading.Thread(target=deliver_pending, args=(tandem,))
        t.start()
        t.join(0.3)
        c.execute("UPDATE clock SET now = now")
        assert tandem._conn.in_transaction
    t.join(5)


def test_subscribe_over_http(server, tandem):
    base, _ = server
    r = httpx.post(base + "/world/webhooks", json={"url": "http://agent.local/hook"})
    assert r.status_code == 200, r.text
    assert [s["url"] for s in tandem.query("SELECT url FROM webhook_subscriptions")] == ["http://agent.local/hook"]


def test_one_unreachable_subscriber_neither_blocks_nor_duplicates_the_others(tandem):
    """A stale URL (e.g. carried over by `world fork`) used to stop delivery to everyone after it
    and re-send the first event to everyone before it on every tick."""
    got = []
    dead = {"http://old.local/hook"}

    def handler(req: httpx.Request):
        if str(req.url) in dead:
            raise httpx.ConnectError("gone")
        got.append((str(req.url), json.loads(req.content)["id"]))
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    subscribe(tandem, "http://live.local/hook")
    subscribe(tandem, "http://old.local/hook")
    subscribe(tandem, "http://other.local/hook")
    tb = Toolbox(tandem)
    for title in ("one", "two"):
        tb.execute("GITHUB_CREATE_AN_ISSUE", {"owner": "tandem", "repo": "web", "title": title}, "neha")
    for _ in range(3):
        deliver_pending(tandem, client)

    ids = sorted({i for _, i in got})
    assert len(ids) == 2
    assert sorted(got) == sorted((u, i) for u in ("http://live.local/hook", "http://other.local/hook") for i in ids)
    assert len(tandem.events(undelivered_only=True)) == 2  # still owed to the dead URL

    dead.clear()
    assert deliver_pending(tandem, client) == 2
    assert [i for u, i in got if u == "http://old.local/hook"] == ids  # in order, once each
    assert len(got) == 6
