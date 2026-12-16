"""Settings from the environment, with an optional .env file (never committed)."""

from __future__ import annotations

import os
from pathlib import Path


def load_dotenv(path: Path | None = None) -> None:
    """Set variables from .env (cwd, then the repo root) unless already set."""
    candidates = [path] if path else [Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"]
    for p in candidates:
        if p and p.is_file():
            for line in p.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))
            return


def default_ci_mode() -> str:
    """Daytona when a key is configured, else local."""
    return os.environ.get("WORLD_CI") or ("daytona" if os.environ.get("DAYTONA_API_KEY") else "local")
