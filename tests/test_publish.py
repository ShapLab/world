import hashlib
import json

import httpx

from world.core.tools import Toolbox

from world.publish import collect, key, publish


def test_collect_has_every_response_the_inspector_asks_for(tandem):
    got = collect(tandem)
    o = json.loads(got["/overview"])
    assert o["root"] == "Tandem" and o["agent_ui"] is None  # nothing about the publishing machine
    for k in ("/timeline?limit=25", "/timeline?history=false&limit=25", "/timeline?history=false&limit=200",
              "/timeline?history=true&limit=500&source=slack", "/trace?limit=500",
              "/trace?actor=glicko-bot&limit=100", "/slack/channels",
              "/github/tandem/web/items?state=all", "/github/tandem/web/items/7", "/github/tandem/web/commits",
              "/github/tandem/web/tree?path=", "/github/tandem/web/tree?path=tandem/web.py"):
        assert k in got, k
    for ch in json.loads(got["/slack/channels"])["channels"]:
        assert f"/slack/channels/{ch['id']}" in got
    commits = json.loads(got["/github/tandem/web/commits"])
    assert all(f"/github/tandem/web/commit/{c['sha']}" in got for c in commits["commits"])
    assert all(f"/github/tandem/web/commits?ref={b['name']}" in got for b in commits["branches"])
    assert key("/timeline", {"limit": 25, "history": "false", "source": None}) == "/timeline?history=false&limit=25"


def test_publish_uploads_only_missing_blobs(tandem):
    stored: dict[str, bytes] = {}
    commits = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer t"
        if req.url.path == "/api/publish/missing":
            return httpx.Response(200, json={"missing": [h for h in json.loads(req.content)["hashes"] if h not in stored]})
        if req.url.path.startswith("/api/publish/blob/"):
            h = req.url.path.rsplit("/", 1)[1]
            assert hashlib.sha256(req.content).hexdigest() == h
            stored[h] = req.content
            return httpx.Response(200, json={"ok": True})
        commits.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "url": "https://v/w/tandem/"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    first = publish(tandem, "https://v", "t", "tandem", client=client, log=lambda m: None)
    assert first["uploaded"] == len(stored) > 50
    index = json.loads(stored[commits[0]["index"]])
    assert set(index.values()) <= set(stored) and commits[0]["title"] == "Tandem"

    again = publish(tandem, "https://v", "t", "tandem", client=client, log=lambda m: None)
    assert again["uploaded"] == 0  # nothing changed

    # One Slack message changes a handful of responses, not the whole snapshot.
    Toolbox(tandem).execute("SLACK_SEND_MESSAGE", {"channel": "general", "text": "hi"}, "sam")
    third = publish(tandem, "https://v", "t", "tandem", client=client, log=lambda m: None)
    assert 0 < third["uploaded"] < first["uploaded"] / 4
