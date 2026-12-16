"""Push world events to the agent's webhook in Composio's V3 envelope.

Every undelivered event goes to every subscribed URL. Filtering by trigger
instance (which repo, which issue) is left to the agent for now; the event's
``scope`` is included in ``metadata`` so it can route.
"""

from __future__ import annotations

import json
import threading
import time

import httpx

from world.core.world import World

SUBSCRIPTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS webhook_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL DEFAULT 'default'
);
"""


def envelope(event: dict, user_id: str) -> dict:
    return {
        "id": f"msg_world_{event['id']}",
        "type": "composio.trigger.message",
        "metadata": {
            "log_id": f"log_world_{event['id']}",
            "trigger_slug": event["trigger_slug"],
            "trigger_id": f"ti_world_{event['trigger_slug'].lower()}",
            "connected_account_id": f"ca_world_{event['source']}",
            "auth_config_id": f"ac_world_{event['source']}",
            "user_id": user_id,
            "world_scope": event["scope"],
            "world_actor": event["actor"],
        },
        "data": event["payload"],
        "timestamp": event["ts"],
    }


def subscribe(world: World, url: str, user_id: str = "default") -> None:
    world._conn.executescript(SUBSCRIPTIONS_SCHEMA)
    with world.tx() as c:
        c.execute("INSERT OR IGNORE INTO webhook_subscriptions (url, user_id) VALUES (?,?)", (url, user_id))


def deliver_pending(world: World, client: httpx.Client | None = None) -> int:
    world._conn.executescript(SUBSCRIPTIONS_SCHEMA)
    subs = world.query("SELECT * FROM webhook_subscriptions")
    if not subs:
        return 0
    client = client or httpx.Client(timeout=10)
    sent = 0
    for ev in world.events(undelivered_only=True):
        for s in subs:
            body = json.dumps(envelope(ev, s["user_id"]))
            try:
                client.post(s["url"], content=body, headers={
                    "content-type": "application/json",
                    "webhook-id": f"msg_world_{ev['id']}",
                    "webhook-timestamp": str(int(time.time())),
                })
            except httpx.HTTPError:
                return sent  # agent not reachable; retry next tick, keep order
        world.mark_delivered(ev["id"])
        sent += 1
    return sent


class Deliverer(threading.Thread):
    def __init__(self, world: World, interval: float = 0.5):
        super().__init__(daemon=True)
        self.world, self.interval = world, interval
        self._stop = threading.Event()

    def run(self) -> None:
        with httpx.Client(timeout=10) as client:
            while not self._stop.is_set():
                deliver_pending(self.world, client)
                self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()
