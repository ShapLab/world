import httpx


def test_inspector_endpoints(server):
    base, _ = server
    get = lambda p: httpx.get(base + "/ui/api" + p).raise_for_status().json()  # noqa: E731

    o = get("/overview")
    assert o["name"] == "Tandem" and o["agent"] == "glicko-bot"
    assert {p["login"] for p in o["people"]} >= {"sam", "priya", "marco", "neha", "glicko-bot"}
    assert o["repos"][0]["full_name"] == "tandem/web" and o["repos"][0]["open_issues"] >= 1

    chans = {c["name"]: c for c in get("/slack/channels")["channels"]}
    assert not chans["random"]["agent_member"] and chans["support"]["agent_member"]
    support = get(f"/slack/channels/{chans['support']['id']}")
    brightline = support["messages"][0]
    assert brightline["author"]["login"] == "neha" and brightline["replies"][0]["author"]["login"] == "marco"
    welcome = get(f"/slack/channels/{chans['engineering']['id']}")["messages"][-1]
    assert "@glicko-bot" in welcome["html"]  # <@U…> rendered back to a login

    items = get("/github/tandem/web/items")["items"]
    pr7 = next(i for i in items if i["number"] == 7)
    assert pr7["is_pull"] and pr7["merged"]
    detail = get("/github/tandem/web/items/7")
    assert detail["pull"]["merged"] and any(f["filename"] == "tandem/web.py" for f in detail["files"])
    assert detail["reviews"] and detail["commits"]

    commits = get("/github/tandem/web/commits")
    assert commits["default_branch"] == "main" and len(commits["commits"]) > 5
    sha = commits["commits"][0]["sha"]
    assert get(f"/github/tandem/web/commit/{sha}")["sha"] == sha
    assert get("/github/tandem/web/tree")["type"] == "dir"
    assert "login_redirect" in get("/github/tandem/web/tree?path=tandem/web.py")["content"]

    assert get("/timeline?limit=5")["events"]
    assert get("/timeline?history=false")["events"] == []  # nothing has happened since the build


def test_act_as_a_person_goes_through_the_tools(server, tandem):
    base, _ = server
    r = httpx.post(base + "/ui/api/act", json={"actor": "neha", "tool": "SLACK_SEND_MESSAGE", "arguments": {
        "channel": "support", "markdown_text": "@glicko-bot can you look at the invite reports?"}}).json()
    assert r["successful"]
    assert r["data"]["message"]["text"].startswith("<@U")  # @login linked like Slack's composer
    live = httpx.get(base + "/ui/api/timeline?history=false").json()["events"]
    assert [(e["slug"], e["actor"], e["agent_hears"]) for e in live] == [
        ("SLACK_CHANNEL_MESSAGE_RECEIVED", "neha", True)]
    assert httpx.get(base + "/ui/api/trace?actor=neha").json()["calls"][0]["slug"] == "SLACK_SEND_MESSAGE"


def test_pages_and_links(server):
    base, _ = server
    page = httpx.get(base + "/ui")
    assert page.status_code == 200 and "app.js" in page.text
    assert httpx.get(base + "/ui/static/app.js").status_code == 200
    r = httpx.get(base + "/github/tandem/web/pull/7", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/ui/#/github/tandem/web/pull/7"
