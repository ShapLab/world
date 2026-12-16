import os
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from world.core.world import World
from world.generator.build import build
from world.generator.plan import HistoryPlan

ROOT = Path(__file__).resolve().parents[1]
TANDEM = ROOT / "scenarios" / "tandem" / "history.yaml"


@pytest.fixture(scope="session")
def tandem_base(tmp_path_factory) -> World:
    """The Tandem world, built once per test session (CI off for speed)."""
    return build(HistoryPlan.load(TANDEM), tmp_path_factory.mktemp("base") / "tandem", ci_mode="off",
                 log=lambda _: None)


@pytest.fixture
def tandem(tandem_base, tmp_path) -> World:
    """A fresh fork of the Tandem world for one test."""
    return tandem_base.fork(tmp_path / "run")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tandem):
    """Serve a fork over HTTP with local CI. Yields (base_url, app)."""
    from world.api.server import create_app

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    os.environ["WORLD_BASE_URL"] = base
    app = create_app(tandem, ci_mode="local", deliver=False)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield base, app
    srv.should_exit = True
    t.join(timeout=5)
