"""What changed between a world and a fork of it: the raw material for grading."""

from __future__ import annotations

from world.apps.github.git import Repo
from world.core.world import World

# Tables whose new rows describe what happened during a run.
TRACKED = ["gh_issues", "gh_pulls", "gh_comments", "gh_reviews", "gh_review_comments",
           "gh_check_runs", "gh_issue_labels", "events", "tool_calls", "slack_messages", "slack_reactions"]


# Tables without an id column, keyed so an edited row shows as changed, not removed and added.
KEYS = {"slack_messages": ("channel_id", "ts")}


def diff(base: World, run: World) -> dict:
    out: dict = {"tables": {}, "refs": {}}
    for table in TRACKED:
        cols = [r["name"] for r in run.query(f"PRAGMA table_info({table})")]
        key = "id" if "id" in cols else KEYS.get(table)
        base_rows = {_k(r, key, cols): dict(r) for r in base.query(f"SELECT * FROM {table}")}
        run_rows = {_k(r, key, cols): dict(r) for r in run.query(f"SELECT * FROM {table}")}
        added = [run_rows[k] for k in run_rows if k not in base_rows]
        changed = [
            {"before": base_rows[k], "after": run_rows[k]}
            for k in run_rows if k in base_rows and base_rows[k] != run_rows[k]
        ]
        removed = [base_rows[k] for k in base_rows if k not in run_rows]
        if added or changed or removed:
            out["tables"][table] = {"added": added, "changed": changed, "removed": removed}
    for repo_dir in sorted(run.git_dir().glob("*/*.git")):
        name = f"{repo_dir.parent.name}/{repo_dir.stem}"
        before = Repo(base.git_dir() / repo_dir.parent.name / repo_dir.name).refs()
        after = Repo(repo_dir).refs()
        changes = {
            ref: {"before": before.get(ref), "after": after.get(ref)}
            for ref in sorted(set(before) | set(after)) if before.get(ref) != after.get(ref)
        }
        if changes:
            out["refs"][name] = changes
    return out


def _k(row, key, cols):
    if isinstance(key, tuple):
        return tuple(row[c] for c in key)
    return row[key] if key else tuple(row[c] for c in cols)


def summarize(d: dict) -> str:
    lines = []
    for table, ch in d["tables"].items():
        lines.append(f"{table}: +{len(ch['added'])} ~{len(ch['changed'])} -{len(ch['removed'])}")
    for repo, refs in d["refs"].items():
        for ref, c in refs.items():
            b = (c["before"] or "-")[:8]
            a = (c["after"] or "-")[:8]
            lines.append(f"{repo} {ref}: {b} -> {a}")
    return "\n".join(lines) or "no changes"
