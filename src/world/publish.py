"""Publish a read-only snapshot of a world to the hosted viewer (``viewer/``).

The viewer serves the same inspector UI, but it can't run a world: it has no git, no
SQLite file and no tools. Instead, ``collect`` asks this world's own inspector API for
every response the UI can request, and ``publish`` uploads them. Each response is
stored once under its sha256 in R2, so re-publishing a running world only uploads what
changed. An index (request key -> hash) is stored the same way, and D1 points each world
name at its latest index.

A request key is the API path plus its query parameters, sorted and not URL-encoded:
``/timeline?history=false&limit=25``. The viewer builds keys the same way.
"""

from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from world.core.tools import Toolbox
from world.core.world import World
from world.ui import api as ui_api


def _say(msg: str) -> None:
    print(msg, flush=True)  # --watch usually logs to a file

# Query variants the inspector (ui/static/app.js) asks for. Keep in step with it.
TIMELINE_SOURCES = ("", "github", "slack")


def key(path: str, params: dict[str, Any] | None = None) -> str:
    items = sorted((k, str(v)) for k, v in (params or {}).items() if v is not None)
    return path + ("?" + "&".join(f"{k}={v}" for k, v in items) if items else "")


def signature(world: World) -> tuple:
    """Changes whenever anything the viewer shows could have changed."""
    row = world.query_one("SELECT (SELECT COALESCE(MAX(id), 0) FROM events) AS ev,"
                          " (SELECT COUNT(*) FROM events WHERE delivered_at IS NULL) AS pending,"
                          " (SELECT COUNT(*) FROM tool_calls) AS calls")
    return (row["ev"], row["pending"], row["calls"], world.now_iso())


# A repo with more files than this (a large seed) publishes every directory listing, but file
# contents only for files its history changed. Smaller repos publish everything.
PUBLISH_ALL_FILES_UP_TO = 1500
UNPUBLISHED = json.dumps({"type": "file", "path": "", "content": (
    "This file isn't published: in a repo this large, the viewer has only the files the world's "
    "history changed.")}, separators=(",", ":")).encode()


def collect(world: World) -> dict[str, bytes]:
    """Every inspector API response for this world, by request key."""
    app = FastAPI()
    app.include_router(ui_api.router(Toolbox(world)))
    out: dict[str, bytes] = {}

    with TestClient(app) as c:
        def get(path: str, params: dict[str, Any] | None = None, *, required: bool = True) -> Any:
            r = c.get("/ui/api" + path, params={k: v for k, v in (params or {}).items() if v is not None})
            if r.status_code == 404 and not required:
                return None
            r.raise_for_status()
            data = r.json()
            if path == "/overview":  # nothing about the machine it was published from
                data.update(root=data["name"], agent_ui=None)
            out[key(path, params)] = json.dumps(data, separators=(",", ":")).encode()
            return data

        o = get("/overview")
        get("/timeline", {"limit": 25})
        for limit in (25, 200):
            get("/timeline", {"limit": limit, "history": "false"})
        for source in TIMELINE_SOURCES:
            for history in ("true", "false"):
                get("/timeline", {"limit": 500, "source": source or None, "history": history})
        get("/trace", {"limit": 500})
        for p in o["people"]:
            get("/trace", {"limit": 500, "actor": p["login"]})
        get("/trace", {"limit": 100, "actor": o["agent"]})

        for ch in get("/slack/channels")["channels"]:
            get(f"/slack/channels/{ch['id']}")

        for repo in o["repos"]:
            R = f"/github/{repo['full_name']}"
            shas: set[str] = set()
            touched: set[str] = set()  # files the world's history changed (after the first commit)
            for state in ("open", "closed"):
                get(f"{R}/items", {"state": state})
            for item in get(f"{R}/items", {"state": "all"})["items"]:
                d = get(f"{R}/items/{item['number']}")
                shas.update(x["sha"] for x in d.get("commits", []))
                touched.update(f["filename"] for f in d.get("files") or [])
            first = get(f"{R}/commits")
            shas.update(x["sha"] for x in first["commits"])
            for b in first["branches"]:
                shas.update(x["sha"] for x in get(f"{R}/commits", {"ref": b["name"]})["commits"])
            for sha in sorted(shas):
                commit = get(f"{R}/commit/{sha}", required=False)
                if commit and commit.get("parents"):
                    touched.update(f["filename"] for f in commit.get("files") or [])
            dirs, files = [""], []
            while dirs:
                path = dirs.pop()
                t = get(f"{R}/tree", {"path": path})
                for e in t.get("entries", []):
                    (dirs if e["type"] == "dir" else files).append(e["path"])
            big = len(files) > PUBLISH_ALL_FILES_UP_TO
            for path in files:
                if big and path not in touched:
                    out[key(f"{R}/tree", {"path": path})] = UNPUBLISHED
                else:
                    get(f"{R}/tree", {"path": path})
    return out


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def publish(world: World, url: str, token: str, name: str, *, client: httpx.Client | None = None,
            log: Callable[[str], None] = _say) -> dict:
    """Upload a snapshot of ``world`` to the viewer at ``url`` as ``name``."""
    started = time.monotonic()
    bodies = collect(world)
    index = {k: _sha(b) for k, b in bodies.items()}
    blobs = {h: b for k, b in bodies.items() for h in [index[k]]}
    index_bytes = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
    blobs[_sha(index_bytes)] = index_bytes

    http = client or httpx.Client(timeout=60)
    auth = {"authorization": f"Bearer {token}"}
    base = url.rstrip("/") + "/api/publish"
    missing: list[str] = []
    hashes = sorted(blobs)
    for i in range(0, len(hashes), 500):
        r = http.post(f"{base}/missing", json={"hashes": hashes[i:i + 500]}, headers=auth)
        r.raise_for_status()
        missing += r.json()["missing"]

    def put(h: str) -> None:
        http.put(f"{base}/blob/{h}", content=blobs[h], headers={**auth, "content-type": "application/json"}
                 ).raise_for_status()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(put, missing))
    o = json.loads(bodies["/overview"])
    r = http.post(f"{base}/commit", headers=auth, json={
        "name": name, "title": o["name"], "index": _sha(index_bytes), "world_now": o["now"],
        "stats": o["stats"]})
    r.raise_for_status()
    result = {**r.json(), "responses": len(bodies), "uploaded": len(missing),
              "bytes": sum(len(blobs[h]) for h in missing), "seconds": round(time.monotonic() - started, 1)}
    log(f"published {name}: {result['responses']} responses, uploaded {result['uploaded']} "
        f"({result['bytes'] // 1024} KiB) in {result['seconds']}s -> {result.get('url', url)}")
    return result


def watch(world: World, url: str, token: str, name: str, every: float = 5.0,
          log: Callable[[str], None] = _say, stop: Callable[[], bool] = lambda: False) -> None:
    """Publish now, then again whenever the world changes."""
    last = None
    while not stop():
        sig = signature(world)
        if sig != last:
            try:
                publish(world, url, token, name, log=log)
                last = sig
            except Exception as e:  # keep watching: the next change retries
                log(f"publish failed: {e}")
        time.sleep(every)
