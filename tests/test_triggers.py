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
