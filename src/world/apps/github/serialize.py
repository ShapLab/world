"""GitHub REST-shaped JSON for world objects (the fields agents actually read)."""

from __future__ import annotations

import base64
import os
import sqlite3
from typing import Any


def base_url() -> str:
    return os.environ.get("WORLD_BASE_URL", "http://localhost:8787").rstrip("/")


def web(path: str) -> str:
    return f"{base_url()}/github/{path.lstrip('/')}"


def api(path: str) -> str:
    return f"{base_url()}/github/api/{path.lstrip('/')}"


def node_id(kind: str, id_: Any) -> str:
    return base64.b64encode(f"{kind}:{id_}".encode()).decode().rstrip("=")


def user(row: sqlite3.Row | dict | None, login: str | None = None) -> dict | None:
    if row is None and login is None:
        return None
    if row is None:
        return {"login": login, "id": 0, "node_id": node_id("User", login), "type": "User",
                "html_url": web(login)}
    return {
        "login": row["login"],
        "id": row["id"],
        "node_id": node_id(row["type"], row["id"]),
        "type": row["type"],
        "name": row["name"],
        "html_url": web(row["login"]),
    }


def repo(row: sqlite3.Row) -> dict:
    full = f"{row['owner']}/{row['name']}"
    return {
        "id": row["id"],
        "node_id": node_id("Repository", row["id"]),
        "name": row["name"],
        "full_name": full,
        "owner": {"login": row["owner"], "type": "Organization", "html_url": web(row["owner"])},
        "private": bool(row["private"]),
        "description": row["description"],
        "default_branch": row["default_branch"],
        "html_url": web(full),
        "url": api(f"repos/{full}"),
        "clone_url": f"{base_url()}/git/{full}.git",
        "created_at": row["created_at"],
    }


def label(name: str, color: str = "ededed", description: str | None = None) -> dict:
    return {"name": name, "color": color, "description": description, "node_id": node_id("Label", name)}


def commit(c: dict, full_name: str, author_user: dict | None = None,
           committer_user: dict | None = None, files: list[dict] | None = None) -> dict:
    out = {
        "sha": c["sha"],
        "node_id": node_id("Commit", c["sha"]),
        "commit": {
            "author": c["author"],
            "committer": c["committer"],
            "message": c["message"],
            "tree": {"sha": c["tree"]},
        },
        "author": author_user,
        "committer": committer_user,
        "parents": [{"sha": p, "html_url": web(f"{full_name}/commit/{p}")} for p in c["parents"]],
        "html_url": web(f"{full_name}/commit/{c['sha']}"),
        "url": api(f"repos/{full_name}/commits/{c['sha']}"),
    }
    if files is not None:
        out["files"] = files
        out["stats"] = {
            "additions": sum(f["additions"] for f in files),
            "deletions": sum(f["deletions"] for f in files),
            "total": sum(f["changes"] for f in files),
        }
    return out
