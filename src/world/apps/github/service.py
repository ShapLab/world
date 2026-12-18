"""The simulated GitHub: domain operations over a World.

Everyone who acts on GitHub goes through this class: the agent (via the
Composio-shaped actions), the history builder, and simulated teammates.
Every mutation stamps the virtual clock and emits Composio-shaped trigger
events, so an agent can't tell persona activity from its own.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Callable

from world.apps.github import serialize as S
from world.apps.github.git import GitError, Identity, Repo
from world.core.world import World, parse_iso

CLOSING_RE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)


class GitHubError(Exception):
    """An error the API reports back to the caller (message mirrors GitHub's)."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class NotFound(GitHubError):
    def __init__(self, message: str = "Not Found"):
        super().__init__(message, 404)


PushHook = Callable[..., None]  # (gh, repo_row, ref, sha, before=None): before is the ref's old sha, if any


class GitHub:
    def __init__(self, world: World):
        self.world = world
        self.push_hooks: list[PushHook] = []

    # ---- users -----------------------------------------------------------

    def ensure_user(self, login: str, name: str | None = None, email: str | None = None,
                    type: str = "User") -> sqlite3.Row:
        with self.world.tx() as c:
            c.execute(
                "INSERT INTO gh_users (login, name, email, type) VALUES (?,?,?,?)"
                " ON CONFLICT(login) DO UPDATE SET name=coalesce(excluded.name, name),"
                " email=coalesce(excluded.email, email), type=excluded.type",
                (login, name or login, email or f"{login}@users.noreply.world", type),
            )
        return self.user_row(login)

    def user_row(self, login: str) -> sqlite3.Row | None:
        return self.world.query_one("SELECT * FROM gh_users WHERE lower(login)=lower(?)", (login,))

    def user_json(self, login: str | None) -> dict | None:
        if login is None:
            return None
        return S.user(self.user_row(login), login)

    def user_by_email(self, email: str) -> sqlite3.Row | None:
        return self.world.query_one("SELECT * FROM gh_users WHERE lower(email)=lower(?)", (email,))

    def identity(self, login: str) -> Identity:
        u = self.user_row(login)
        if u is None:
            raise GitHubError(f"unknown user {login}")
        return Identity(u["name"], u["email"], self.world.now())

    # ---- repos -----------------------------------------------------------

    def create_repo(self, owner: str, name: str, description: str = "",
                    default_branch: str = "main") -> sqlite3.Row:
        path = self.world.git_dir() / owner / f"{name}.git"
        Repo.init_bare(path, default_branch)
        with self.world.tx() as c:
            c.execute(
                "INSERT INTO gh_repos (owner, name, description, default_branch, created_at)"
                " VALUES (?,?,?,?,?)",
                (owner, name, description, default_branch, self.world.now_iso()),
            )
        return self.repo_row(owner, name)

    def repo_row(self, owner: str, name: str) -> sqlite3.Row:
        if "/" in owner and not name:
            owner, name = owner.split("/", 1)
        r = self.world.query_one(
            "SELECT * FROM gh_repos WHERE lower(owner)=lower(?) AND lower(name)=lower(?)",
            (owner, name.removesuffix(".git")),
        )
        if r is None:
            raise NotFound()
        return r

    def repos(self) -> list[sqlite3.Row]:
        return self.world.query("SELECT * FROM gh_repos ORDER BY id")

    def git(self, repo: sqlite3.Row) -> Repo:
        return Repo(self.world.git_dir() / repo["owner"] / f"{repo['name']}.git")

    @staticmethod
    def full_name(repo: sqlite3.Row) -> str:
        return f"{repo['owner']}/{repo['name']}"

    def resolve(self, repo: sqlite3.Row, ref: str | None) -> str:
        sha = self.git(repo).rev_parse(ref or repo["default_branch"])
        if not sha:
            raise NotFound(f"No commit found for the ref {ref}")
        return sha

    def ensure_label(self, repo: sqlite3.Row, name: str, color: str = "ededed",
                     description: str | None = None) -> None:
        with self.world.tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO gh_labels (repo_id, name, color, description) VALUES (?,?,?,?)",
                (repo["id"], name, color, description),
            )

    # ---- events ----------------------------------------------------------

    def _emit(self, slug: str, payload: dict, actor: str | None, repo: sqlite3.Row, **scope) -> None:
        self.world.emit(
            "github", slug, payload, actor,
            {"owner": repo["owner"], "repo": repo["name"], **scope},
        )

    # ---- issues ----------------------------------------------------------

    def _issue_row(self, repo: sqlite3.Row, number: int) -> sqlite3.Row:
        r = self.world.query_one(
            "SELECT * FROM gh_issues WHERE repo_id=? AND number=?", (repo["id"], number)
        )
        if r is None:
            raise NotFound()
        return r

    def issue_json(self, repo: sqlite3.Row, number: int) -> dict:
        i = self._issue_row(repo, number)
        full = self.full_name(repo)
        labels = self.world.query(
            "SELECT l.name, coalesce(g.color,'ededed') AS color, g.description FROM gh_issue_labels l"
            " LEFT JOIN gh_labels g ON g.repo_id=? AND g.name=l.name WHERE l.issue_id=? ORDER BY l.name",
            (repo["id"], i["id"]),
        )
        assignees = [r["login"] for r in self.world.query(
            "SELECT login FROM gh_issue_assignees WHERE issue_id=? ORDER BY login", (i["id"],))]
        n_comments = self.world.query_one(
            "SELECT count(*) AS n FROM gh_comments WHERE issue_id=?", (i["id"],))["n"]
        kind = "pull" if i["is_pull"] else "issues"
        out = {
            "id": i["id"],
            "node_id": S.node_id("Issue", i["id"]),
            "number": i["number"],
            "title": i["title"],
            "body": i["body"],
            "state": i["state"],
            "state_reason": i["state_reason"],
            "user": self.user_json(i["user_login"]),
            "labels": [S.label(l["name"], l["color"], l["description"]) for l in labels],
            "assignee": self.user_json(assignees[0]) if assignees else None,
            "assignees": [self.user_json(a) for a in assignees],
            "comments": n_comments,
            "created_at": i["created_at"],
            "updated_at": i["updated_at"],
            "closed_at": i["closed_at"],
            "closed_by": self.user_json(i["closed_by"]),
            "html_url": S.web(f"{full}/{kind}/{i['number']}"),
            "url": S.api(f"repos/{full}/issues/{i['number']}"),
            "repository_url": S.api(f"repos/{full}"),
        }
        if i["is_pull"]:
            out["pull_request"] = {
                "url": S.api(f"repos/{full}/pulls/{i['number']}"),
                "html_url": S.web(f"{full}/pull/{i['number']}"),
            }
        return out

    def list_issues(self, repo: sqlite3.Row, *, state: str = "open", labels: list[str] | None = None,
                    creator: str | None = None, assignee: str | None = None, since: str | None = None,
                    sort: str = "created", direction: str = "desc", include_pulls: bool = True
                    ) -> list[dict]:
        sql = "SELECT i.number FROM gh_issues i WHERE i.repo_id=?"
        params: list = [repo["id"]]
        if state != "all":
            sql += " AND i.state=?"
            params.append(state)
        if not include_pulls:
            sql += " AND i.is_pull=0"
        if creator:
            sql += " AND lower(i.user_login)=lower(?)"
            params.append(creator)
        if since:
            sql += " AND i.updated_at>=?"
            params.append(since)
        if assignee == "none":
            sql += " AND NOT EXISTS (SELECT 1 FROM gh_issue_assignees a WHERE a.issue_id=i.id)"
        elif assignee and assignee != "*":
            sql += " AND EXISTS (SELECT 1 FROM gh_issue_assignees a WHERE a.issue_id=i.id AND lower(a.login)=lower(?))"
            params.append(assignee)
        for lab in labels or []:
            sql += " AND EXISTS (SELECT 1 FROM gh_issue_labels l WHERE l.issue_id=i.id AND l.name=?)"
            params.append(lab)
        col = {"created": "i.created_at", "updated": "i.updated_at"}.get(sort, "i.created_at")
        sql += f" ORDER BY {col} {'ASC' if direction == 'asc' else 'DESC'}, i.number DESC"
        return [self.issue_json(repo, r["number"]) for r in self.world.query(sql, tuple(params))]

    def _next_number(self, c: sqlite3.Connection, repo: sqlite3.Row) -> int:
        n = c.execute("SELECT next_number FROM gh_repos WHERE id=?", (repo["id"],)).fetchone()[0]
        c.execute("UPDATE gh_repos SET next_number=? WHERE id=?", (n + 1, repo["id"]))
        return n

    def create_issue(self, repo: sqlite3.Row, actor: str, title: str, body: str | None = None,
                     labels: list[str] | None = None, assignees: list[str] | None = None) -> dict:
        if not title:
            raise GitHubError("Validation Failed: title is required")
        now = self.world.now_iso()
        with self.world.tx() as c:
            number = self._next_number(c, repo)
            cur = c.execute(
                "INSERT INTO gh_issues (repo_id, number, title, body, user_login, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (repo["id"], number, title, body, actor, now, now),
            )
            self._set_labels(c, repo, cur.lastrowid, labels or [], replace=False)
            self._set_assignees(c, cur.lastrowid, assignees or [])
        issue = self.issue_json(repo, number)
        self._emit("GITHUB_ISSUE_ADDED_EVENT", {
            "action": "opened", "createdAt": now, "createdBy": actor,
            "description": body or "", "issue_id": issue["id"], "number": number,
            "title": title, "url": issue["html_url"],
        }, actor, repo, issue_number=number)
        return issue

    def _set_labels(self, c, repo, issue_id: int, labels: list[str], replace: bool) -> None:
        if replace:
            c.execute("DELETE FROM gh_issue_labels WHERE issue_id=?", (issue_id,))
        for name in labels:
            c.execute("INSERT OR IGNORE INTO gh_labels (repo_id, name) VALUES (?,?)", (repo["id"], name))
            c.execute("INSERT OR IGNORE INTO gh_issue_labels (issue_id, name) VALUES (?,?)", (issue_id, name))

    def _set_assignees(self, c, issue_id: int, logins: list[str]) -> None:
        for login in logins:
            c.execute("INSERT OR IGNORE INTO gh_issue_assignees (issue_id, login) VALUES (?,?)", (issue_id, login))

    def update_issue(self, repo: sqlite3.Row, number: int, actor: str, *, title: str | None = None,
                     body: str | None = None, state: str | None = None, state_reason: str | None = None,
                     labels: list[str] | None = None, assignees: list[str] | None = None) -> dict:
        i = self._issue_row(repo, number)
        now = self.world.now_iso()
        with self.world.tx() as c:
            if title is not None:
                c.execute("UPDATE gh_issues SET title=? WHERE id=?", (title, i["id"]))
            if body is not None:
                c.execute("UPDATE gh_issues SET body=? WHERE id=?", (body, i["id"]))
            if labels is not None:
                self._set_labels(c, repo, i["id"], labels, replace=True)
            if assignees is not None:
                c.execute("DELETE FROM gh_issue_assignees WHERE issue_id=?", (i["id"],))
                self._set_assignees(c, i["id"], assignees)
            if state and state != i["state"]:
                if state == "closed":
                    c.execute(
                        "UPDATE gh_issues SET state='closed', state_reason=?, closed_at=?, closed_by=? WHERE id=?",
                        (state_reason or "completed", now, actor, i["id"]),
                    )
                else:
                    c.execute(
                        "UPDATE gh_issues SET state='open', state_reason='reopened', closed_at=NULL,"
                        " closed_by=NULL WHERE id=?", (i["id"],),
                    )
            c.execute("UPDATE gh_issues SET updated_at=? WHERE id=?", (now, i["id"]))
        out = self.issue_json(repo, number)
        if state and state != i["state"]:
            self._emit("GITHUB_ISSUE_STATE_CHANGED_TRIGGER", {
                "action": "closed" if state == "closed" else "reopened",
                "number": number, "title": out["title"], "state": out["state"],
                "state_reason": out["state_reason"], "url": out["html_url"], "changedBy": actor,
            }, actor, repo, issue_number=number)
        return out

    def add_labels(self, repo: sqlite3.Row, number: int, actor: str, labels: list[str]) -> list[dict]:
        i = self._issue_row(repo, number)
        with self.world.tx() as c:
            self._set_labels(c, repo, i["id"], labels, replace=False)
            c.execute("UPDATE gh_issues SET updated_at=? WHERE id=?", (self.world.now_iso(), i["id"]))
        out = self.issue_json(repo, number)
        for name in labels:
            self._emit("GITHUB_LABEL_ADDED_EVENT", {
                "action": "labeled", "label": name, "number": number, "title": out["title"],
                "url": out["html_url"], "labeledBy": actor,
            }, actor, repo, issue_number=number)
        return out["labels"]

    def comment_json(self, repo: sqlite3.Row, row: sqlite3.Row, number: int) -> dict:
        full = self.full_name(repo)
        kind = "pull" if self._issue_row(repo, number)["is_pull"] else "issues"
        return {
            "id": row["id"],
            "node_id": S.node_id("IssueComment", row["id"]),
            "body": row["body"],
            "user": self.user_json(row["user_login"]),
            "author_association": "MEMBER",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "html_url": S.web(f"{full}/{kind}/{number}#issuecomment-{row['id']}"),
            "issue_url": S.api(f"repos/{full}/issues/{number}"),
            "url": S.api(f"repos/{full}/issues/comments/{row['id']}"),
        }

    def create_comment(self, repo: sqlite3.Row, number: int, actor: str, body: str) -> dict:
        if not body:
            raise GitHubError("Validation Failed: body is required")
        i = self._issue_row(repo, number)
        now = self.world.now_iso()
        with self.world.tx() as c:
            cur = c.execute(
                "INSERT INTO gh_comments (issue_id, user_login, body, created_at, updated_at) VALUES (?,?,?,?,?)",
                (i["id"], actor, body, now, now),
            )
            c.execute("UPDATE gh_issues SET updated_at=? WHERE id=?", (now, i["id"]))
        row = self.world.query_one("SELECT * FROM gh_comments WHERE id=?", (cur.lastrowid,))
        out = self.comment_json(repo, row, number)
        self._emit("GITHUB_ISSUE_COMMENT_CREATED_TRIGGER", {
            "author_association": "MEMBER", "body": body, "comment_id": row["id"],
            "created_at": now, "updated_at": now, "html_url": out["html_url"],
            "issue_number": number, "issue_url": out["issue_url"], "node_id": out["node_id"],
            "owner": repo["owner"], "repo": repo["name"], "url": out["url"], "user": out["user"],
        }, actor, repo, issue_number=number)
        return out

    def list_comments(self, repo: sqlite3.Row, number: int, since: str | None = None) -> list[dict]:
        i = self._issue_row(repo, number)
        sql, params = "SELECT * FROM gh_comments WHERE issue_id=?", [i["id"]]
        if since:
            sql += " AND updated_at>=?"
            params.append(since)
        return [self.comment_json(repo, r, number) for r in self.world.query(sql + " ORDER BY id", tuple(params))]

    # ---- pull requests ---------------------------------------------------

    def _pull_row(self, repo: sqlite3.Row, number: int) -> sqlite3.Row:
        r = self.world.query_one(
            "SELECT p.*, i.title, i.body, i.state, i.user_login, i.created_at, i.updated_at, i.closed_at"
            " FROM gh_pulls p JOIN gh_issues i ON i.id=p.issue_id WHERE p.repo_id=? AND p.number=?",
            (repo["id"], number),
        )
        if r is None:
            raise NotFound()
        return r

    def pull_json(self, repo: sqlite3.Row, number: int) -> dict:
        p = self._pull_row(repo, number)
        g = self.git(repo)
        full = self.full_name(repo)
        base_tip = g.rev_parse(p["base_ref"]) or p["base_sha"]
        mergeable, conflicts = None, []
        if p["state"] == "open":
            tree, conflicts = g.merge_tree(base_tip, p["head_sha"])
            mergeable = tree is not None
        merge_base = g.merge_base(base_tip, p["head_sha"]) or base_tip
        files = g.diff_files(merge_base, p["head_sha"])
        n_commits = len(g.log(f"{merge_base}..{p['head_sha']}"))
        issue = self.issue_json(repo, number)
        repo_json = S.repo(repo)
        reviewers = [r["user_login"] for r in self.world.query(
            "SELECT DISTINCT user_login FROM gh_reviews WHERE pull_issue_id=?", (p["issue_id"],))]
        return {
            "id": p["issue_id"],
            "node_id": S.node_id("PullRequest", p["issue_id"]),
            "number": number,
            "state": p["state"],
            "title": p["title"],
            "body": p["body"],
            "user": issue["user"],
            "labels": issue["labels"],
            "assignees": issue["assignees"],
            "draft": bool(p["draft"]),
            "merged": bool(p["merged"]),
            "mergeable": mergeable,
            "mergeable_state": "clean" if mergeable else ("dirty" if mergeable is False else "unknown"),
            "conflicting_files": conflicts,
            "merged_at": p["merged_at"],
            "merged_by": self.user_json(p["merged_by"]),
            "merge_commit_sha": p["merge_commit_sha"],
            "head": {"ref": p["head_ref"], "sha": p["head_sha"], "label": f"{repo['owner']}:{p['head_ref']}",
                     "repo": repo_json},
            "base": {"ref": p["base_ref"], "sha": base_tip, "label": f"{repo['owner']}:{p['base_ref']}",
                     "repo": repo_json},
            "commits": n_commits,
            "additions": sum(f["additions"] for f in files),
            "deletions": sum(f["deletions"] for f in files),
            "changed_files": len(files),
            "comments": issue["comments"],
            "review_comments": self.world.query_one(
                "SELECT count(*) AS n FROM gh_review_comments rc JOIN gh_reviews r ON r.id=rc.review_id"
                " WHERE r.pull_issue_id=?", (p["issue_id"],))["n"],
            "requested_reviewers": [],
            "reviewed_by": [self.user_json(r) for r in reviewers],
            "created_at": p["created_at"],
            "updated_at": p["updated_at"],
            "closed_at": p["closed_at"],
            "html_url": S.web(f"{full}/pull/{number}"),
            "url": S.api(f"repos/{full}/pulls/{number}"),
            "diff_url": S.web(f"{full}/pull/{number}.diff"),
        }

    def list_pulls(self, repo: sqlite3.Row, *, state: str = "open", base: str | None = None,
                   head: str | None = None, sort: str = "created", direction: str = "desc") -> list[dict]:
        sql = "SELECT p.number FROM gh_pulls p JOIN gh_issues i ON i.id=p.issue_id WHERE p.repo_id=?"
        params: list = [repo["id"]]
        if state != "all":
            sql += " AND i.state=?"
            params.append(state)
        if base:
            sql += " AND p.base_ref=?"
            params.append(base)
        if head:
            sql += " AND p.head_ref=?"
            params.append(head.split(":", 1)[-1])
        col = {"updated": "i.updated_at"}.get(sort, "i.created_at")
        sql += f" ORDER BY {col} {'ASC' if direction == 'asc' else 'DESC'}, p.number DESC"
        return [self.pull_json(repo, r["number"]) for r in self.world.query(sql, tuple(params))]

    def open_pull(self, repo: sqlite3.Row, actor: str, *, head: str, base: str, title: str | None = None,
                  body: str | None = None, draft: bool = False, issue: int | None = None) -> dict:
        head = head.split(":", 1)[-1]
        g = self.git(repo)
        head_sha, base_sha = g.rev_parse(head), g.rev_parse(base)
        if not base_sha:
            raise GitHubError(f"Validation Failed: base branch '{base}' does not exist")
        if not head_sha:
            raise GitHubError(f"Validation Failed: head branch '{head}' does not exist")
        if head == base:
            raise GitHubError("Validation Failed: head and base must be different branches")
        if g.is_ancestor(head_sha, base_sha):
            raise GitHubError(f"Validation Failed: No commits between {base} and {head}")
        existing = self.world.query_one(
            "SELECT p.number FROM gh_pulls p JOIN gh_issues i ON i.id=p.issue_id"
            " WHERE p.repo_id=? AND p.head_ref=? AND p.base_ref=? AND i.state='open'",
            (repo["id"], head, base),
        )
        if existing:
            raise GitHubError(f"Validation Failed: A pull request already exists for {repo['owner']}:{head}.")
        now = self.world.now_iso()
        with self.world.tx() as c:
            if issue is not None:
                # Convert an existing issue into a PR, as GitHub's `issue` param does.
                row = self._issue_row(repo, issue)
                c.execute("UPDATE gh_issues SET is_pull=1, updated_at=? WHERE id=?", (now, row["id"]))
                issue_id, number = row["id"], issue
            else:
                if not title:
                    raise GitHubError("Validation Failed: title or issue is required")
                number = self._next_number(c, repo)
                issue_id = c.execute(
                    "INSERT INTO gh_issues (repo_id, number, title, body, user_login, is_pull, created_at,"
                    " updated_at) VALUES (?,?,?,?,?,1,?,?)",
                    (repo["id"], number, title, body, actor, now, now),
                ).lastrowid
            c.execute(
                "INSERT INTO gh_pulls (issue_id, repo_id, number, base_ref, head_ref, head_sha, base_sha, draft)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (issue_id, repo["id"], number, base, head, head_sha, base_sha, int(draft)),
            )
        pr = self.pull_json(repo, number)
        self._emit_pr("opened", repo, pr, actor)
        self._emit("GITHUB_PULL_REQUEST_CREATED", self._pr_payload("opened", pr, actor), actor, repo,
                   pull_number=number)
        for hook in self.push_hooks:  # CI runs on newly opened PRs too
            hook(self, repo, f"refs/heads/{head}", head_sha)
        return pr

    def _pr_payload(self, action: str, pr: dict, actor: str) -> dict:
        return {
            "action": action, "createdAt": pr["created_at"], "createdBy": pr["user"]["login"],
            "description": pr["body"] or "", "number": pr["number"], "title": pr["title"],
            "url": pr["html_url"], "merged": pr["merged"], "head": pr["head"]["ref"],
            "base": pr["base"]["ref"], "sender": actor,
        }

    def _emit_pr(self, action: str, repo: sqlite3.Row, pr: dict, actor: str) -> None:
        self._emit("GITHUB_PULL_REQUEST_EVENT", self._pr_payload(action, pr, actor), actor, repo,
                   pull_number=pr["number"])

    def update_pull(self, repo: sqlite3.Row, number: int, actor: str, *, title: str | None = None,
                    body: str | None = None, state: str | None = None) -> dict:
        p = self._pull_row(repo, number)
        if p["merged"] and state == "open":
            raise GitHubError("Validation Failed: cannot reopen a merged pull request")
        self.update_issue(repo, number, actor, title=title, body=body, state=state)
        pr = self.pull_json(repo, number)
        if state and state != p["state"]:
            self._emit_pr("closed" if state == "closed" else "reopened", repo, pr, actor)
        return pr

    def create_review(self, repo: sqlite3.Row, number: int, actor: str, *, event: str | None,
                      body: str | None = None, comments: list[dict] | None = None,
                      commit_id: str | None = None) -> dict:
        p = self._pull_row(repo, number)
        state = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED",
                 "COMMENT": "COMMENTED", None: "COMMENTED"}.get(event)
        if state is None:
            raise GitHubError(f"Validation Failed: unknown review event {event}")
        if state != "APPROVED" and state != "COMMENTED" and not body:
            raise GitHubError("Validation Failed: body is required when requesting changes")
        if actor.lower() == p["user_login"].lower() and state != "COMMENTED":
            raise GitHubError("Can not approve or request changes on your own pull request")
        now = self.world.now_iso()
        with self.world.tx() as c:
            rid = c.execute(
                "INSERT INTO gh_reviews (pull_issue_id, user_login, state, body, commit_id, submitted_at)"
                " VALUES (?,?,?,?,?,?)",
                (p["issue_id"], actor, state, body, commit_id or p["head_sha"], now),
            ).lastrowid
            for cm in comments or []:
                c.execute(
                    "INSERT INTO gh_review_comments (review_id, path, line, body, created_at) VALUES (?,?,?,?,?)",
                    (rid, cm["path"], cm.get("line") or cm.get("position"), cm["body"], now),
                )
            c.execute("UPDATE gh_issues SET updated_at=? WHERE id=?", (now, p["issue_id"]))
        review = self.review_json(repo, number, rid)
        self._emit("GITHUB_PULL_REQUEST_REVIEW_SUBMITTED_TRIGGER", {
            "author_association": "MEMBER", "body": body or "", "commit_id": review["commit_id"],
            "event_type": "pull_request_review", "html_url": review["html_url"],
            "node_id": review["node_id"], "owner": repo["owner"], "pull_number": number,
            "pull_request_url": review["pull_request_url"], "repo": repo["name"], "review_id": rid,
            "reviewer": review["user"], "state": state, "submitted_at": now,
        }, actor, repo, pull_number=number)
        return review

    def review_json(self, repo: sqlite3.Row, number: int, review_id: int) -> dict:
        r = self.world.query_one("SELECT * FROM gh_reviews WHERE id=?", (review_id,))
        full = self.full_name(repo)
        comments = self.world.query("SELECT * FROM gh_review_comments WHERE review_id=? ORDER BY id", (review_id,))
        return {
            "id": r["id"],
            "node_id": S.node_id("PullRequestReview", r["id"]),
            "user": self.user_json(r["user_login"]),
            "body": r["body"],
            "state": r["state"],
            "commit_id": r["commit_id"],
            "submitted_at": r["submitted_at"],
            "author_association": "MEMBER",
            "comments": [{"id": c["id"], "path": c["path"], "line": c["line"], "body": c["body"]} for c in comments],
            "html_url": S.web(f"{full}/pull/{number}#pullrequestreview-{r['id']}"),
            "pull_request_url": S.api(f"repos/{full}/pulls/{number}"),
        }

    def list_reviews(self, repo: sqlite3.Row, number: int) -> list[dict]:
        p = self._pull_row(repo, number)
        ids = self.world.query("SELECT id FROM gh_reviews WHERE pull_issue_id=? ORDER BY id", (p["issue_id"],))
        return [self.review_json(repo, number, r["id"]) for r in ids]

    def pull_commits(self, repo: sqlite3.Row, number: int) -> list[dict]:
        p = self._pull_row(repo, number)
        g = self.git(repo)
        base_tip = g.rev_parse(p["base_ref"]) or p["base_sha"]
        # after a merge the head is reachable from base; use the stored base_sha then
        start = p["base_sha"] if p["merged"] else (g.merge_base(base_tip, p["head_sha"]) or base_tip)
        commits = list(reversed(g.log(f"{start}..{p['head_sha']}")))
        return [self.commit_json(repo, c) for c in commits]

    def merge_pull(self, repo: sqlite3.Row, number: int, actor: str, *, merge_method: str = "merge",
                   commit_title: str | None = None, commit_message: str | None = None,
                   sha: str | None = None) -> dict:
        p = self._pull_row(repo, number)
        if p["merged"]:
            raise GitHubError("Pull Request is not mergeable: already merged", 405)
        if p["state"] != "open":
            raise GitHubError("Pull Request is not mergeable: closed", 405)
        if p["draft"]:
            raise GitHubError("Pull Request is still a draft", 405)
        if sha and sha != p["head_sha"]:
            raise GitHubError("Head branch was modified. Review and try the merge again.", 409)
        g = self.git(repo)
        base_tip = g.rev_parse(p["base_ref"])
        tree, conflicts = g.merge_tree(base_tip, p["head_sha"])
        if tree is None:
            raise GitHubError(f"Pull Request is not mergeable: conflicts in {', '.join(conflicts)}", 405)
        me = self.identity(actor)
        if merge_method == "merge":
            title = commit_title or f"Merge pull request #{number} from {repo['owner']}/{p['head_ref']}"
            msg = f"{title}\n\n{commit_message if commit_message is not None else p['title']}\n"
            new = g.commit_tree(tree, [base_tip, p["head_sha"]], msg, me)
        elif merge_method == "squash":
            title = commit_title or f"{p['title']} (#{number})"
            body = commit_message
            if body is None:
                body = "\n\n".join(f"* {c['message']}" for c in reversed(g.log(f"{base_tip}..{p['head_sha']}")))
            new = g.commit_tree(tree, [base_tip], f"{title}\n\n{body}\n", me)
        elif merge_method == "rebase":
            # Replay each commit onto base, keeping original authors.
            new = base_tip
            for c in reversed(g.log(f"{g.merge_base(base_tip, p['head_sha'])}..{p['head_sha']}")):
                if len(c["parents"]) > 1:
                    raise GitHubError("This branch can't be rebased (contains merge commits)", 405)
                if new == c["parents"][0]:
                    t = c["tree"]
                else:  # cherry-pick: three-way merge against the commit's own parent
                    t, _ = g.merge_tree(new, c["sha"], merge_base=c["parents"][0])
                if t is None:
                    raise GitHubError("This branch can't be rebased", 405)
                a = c["author"]
                author = Identity(a["name"], a["email"], parse_iso(a["date"]))
                new = g.commit_tree(t, [new], c["message"] + "\n", author, me)
        else:
            raise GitHubError(f"Validation Failed: merge_method {merge_method}")
        g.update_ref(f"refs/heads/{p['base_ref']}", new, base_tip)
        now = self.world.now_iso()
        with self.world.tx() as c:
            c.execute(
                "UPDATE gh_pulls SET merged=1, merged_at=?, merged_by=?, merge_commit_sha=?, base_sha=?"
                " WHERE issue_id=?", (now, actor, new, base_tip, p["issue_id"]),
            )
            c.execute(
                "UPDATE gh_issues SET state='closed', state_reason=NULL, closed_at=?, closed_by=?,"
                " updated_at=? WHERE id=?", (now, actor, now, p["issue_id"]),
            )
        pr = self.pull_json(repo, number)
        self._emit_pr("closed", repo, pr, actor)
        self._after_push(repo, f"refs/heads/{p['base_ref']}", base_tip, new, actor)
        # "Closes #12" in the PR body closes the issue, when merged into the default branch.
        if p["base_ref"] == repo["default_branch"]:
            for m in CLOSING_RE.finditer(f"{p['title']}\n{p['body'] or ''}"):
                n = int(m.group(1))
                try:
                    target = self._issue_row(repo, n)
                except NotFound:
                    continue
                if not target["is_pull"] and target["state"] == "open":
                    self.update_issue(repo, n, actor, state="closed", state_reason="completed")
        return {"sha": new, "merged": True, "message": "Pull Request successfully merged"}

    # ---- commits & content -----------------------------------------------

    def commit_json(self, repo: sqlite3.Row, c: dict, with_files: bool = False) -> dict:
        full = self.full_name(repo)
        au = self.user_by_email(c["author"]["email"])
        cu = self.user_by_email(c["committer"]["email"])
        files = None
        if with_files:
            parent = c["parents"][0] if c["parents"] else "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
            files = self.git(repo).diff_files(parent, c["sha"], limit=300)
        return S.commit(c, full, S.user(au) if au else None, S.user(cu) if cu else None, files)

    def get_commit(self, repo: sqlite3.Row, ref: str) -> dict:
        c = self.git(repo).commit_info(ref)
        if c is None:
            raise NotFound(f"No commit found for SHA: {ref}")
        return self.commit_json(repo, c, with_files=True)

    def list_commits(self, repo: sqlite3.Row, *, sha: str | None = None, path: str | None = None,
                     author: str | None = None, since: str | None = None, until: str | None = None,
                     page: int = 1, per_page: int = 30) -> list[dict]:
        start = self.resolve(repo, sha)
        if author:  # GitHub accepts a login or an email
            u = self.user_row(author)
            author = u["email"] if u else author
        commits = self.git(repo).log(start, path=path, since=since, until=until, author=author,
                                     skip=(page - 1) * per_page, limit=per_page)
        return [self.commit_json(repo, c) for c in commits]

    def compare(self, repo: sqlite3.Row, basehead: str) -> dict:
        if "..." in basehead:
            base, head = basehead.split("...", 1)
        elif ".." in basehead:
            base, head = basehead.split("..", 1)
        else:
            raise GitHubError("basehead must look like BASE...HEAD")
        g = self.git(repo)
        b, h = self.resolve(repo, base.split(":")[-1]), self.resolve(repo, head.split(":")[-1])
        mb = g.merge_base(b, h)
        ahead = g.log(f"{b}..{h}")
        behind = g.log(f"{h}..{b}")
        status = ("identical" if b == h else "ahead" if not behind else "behind" if not ahead else "diverged")
        full = self.full_name(repo)
        return {
            "status": status,
            "ahead_by": len(ahead),
            "behind_by": len(behind),
            "total_commits": len(ahead),
            "merge_base_commit": self.commit_json(repo, g.commit_info(mb)) if mb else None,
            "base_commit": self.commit_json(repo, g.commit_info(b)),
            "commits": [self.commit_json(repo, c) for c in reversed(ahead)],
            "files": g.diff_files(mb or b, h, limit=300),
            "html_url": S.web(f"{full}/compare/{base}...{head}"),
        }

    def get_content(self, repo: sqlite3.Row, path: str, ref: str | None = None) -> dict | list[dict]:
        import base64

        path = path.strip("/")
        sha = self.resolve(repo, ref)
        g = self.git(repo)
        full = self.full_name(repo)
        kind = g.object_type(sha, path)
        if kind is None:
            raise NotFound()
        reflabel = ref or repo["default_branch"]
        if kind == "tree":
            return [
                {**e, "html_url": S.web(f"{full}/{'tree' if e['type'] == 'dir' else 'blob'}/{reflabel}/{e['path']}"),
                 "url": S.api(f"repos/{full}/contents/{e['path']}?ref={reflabel}")}
                for e in g.ls_tree(sha, path)
            ]
        data = g.show_file(sha, path) or b""
        return {
            "type": "file",
            "encoding": "base64",
            "name": path.rsplit("/", 1)[-1],
            "path": path,
            "sha": g.blob_sha(sha, path),
            "size": len(data),
            "content": base64.encodebytes(data).decode(),
            "html_url": S.web(f"{full}/blob/{reflabel}/{path}"),
            "url": S.api(f"repos/{full}/contents/{path}?ref={reflabel}"),
        }

    def put_file(self, repo: sqlite3.Row, actor: str, *, path: str, content: bytes, message: str,
                 branch: str | None = None, sha: str | None = None) -> dict:
        g = self.git(repo)
        branch = branch if branch and g.rev_parse(branch) else repo["default_branch"]
        parent = g.rev_parse(branch)
        current = g.blob_sha(parent, path) if parent else None
        if sha and current and sha != current:
            raise GitHubError(f"{path} does not match {sha}", 409)
        tree = g.write_files(parent, {path: content})
        new = g.commit_tree(tree, [parent] if parent else [], message + "\n", self.identity(actor))
        g.update_ref(f"refs/heads/{branch}", new, parent or "0" * 40)
        self._after_push(repo, f"refs/heads/{branch}", parent, new, actor)
        return {
            "content": {"name": path.rsplit("/", 1)[-1], "path": path, "sha": g.blob_sha(new, path)},
            "commit": self.commit_json(repo, g.commit_info(new)),
        }

    def create_ref(self, repo: sqlite3.Row, actor: str, ref: str, sha: str) -> dict:
        if not ref.startswith("refs/"):
            raise GitHubError("Reference name must start with 'refs/'")
        g = self.git(repo)
        if g.rev_parse(ref):
            raise GitHubError("Reference already exists")
        if not g.rev_parse(sha):
            raise GitHubError("Object does not exist")
        g.update_ref(ref, sha, "0" * 40)
        self._after_push(repo, ref, None, sha, actor)
        return {"ref": ref, "object": {"sha": sha, "type": "commit"},
                "url": S.api(f"repos/{self.full_name(repo)}/git/{ref}")}

    def branches_json(self, repo: sqlite3.Row) -> list[dict]:
        return [
            {"name": name, "commit": {"sha": sha, "url": S.api(f"repos/{self.full_name(repo)}/commits/{sha}")},
             "protected": name == repo["default_branch"]}
            for name, sha in sorted(self.git(repo).branches().items())
        ]

    # ---- pushes ----------------------------------------------------------

    def _after_push(self, repo: sqlite3.Row, ref: str, old: str | None, new: str | None, pusher: str) -> None:
        """Bookkeeping after any ref update: events, PR syncs, CI."""
        if not ref.startswith("refs/heads/"):
            return
        branch = ref.removeprefix("refs/heads/")
        g = self.git(repo)
        full = self.full_name(repo)
        if new is None:
            return
        if old is None:
            self._emit("GITHUB_BRANCH_CREATED_TRIGGER", {
                "branch": branch, "sha": new, "url": S.web(f"{full}/tree/{branch}"), "createdBy": pusher,
            }, pusher, repo, branch=branch)
        if old:
            new_commits = list(reversed(g.log(f"{old}..{new}")))
        else:  # a new branch: only commits no other branch already has
            others = [sha for name, sha in g.branches().items() if name != branch]
            new_commits = list(reversed(g.log(new, exclude=others)))
        for c in new_commits:
            au = self.user_by_email(c["author"]["email"])
            self._emit("GITHUB_COMMIT_EVENT", {
                "author": au["login"] if au else c["author"]["name"], "id": c["sha"],
                "message": c["message"], "timestamp": c["author"]["date"],
                "url": S.web(f"{full}/commit/{c['sha']}"), "branch": branch,
            }, pusher, repo, branch=branch)
        # Sync open PRs whose head is this branch.
        prs = self.world.query(
            "SELECT p.number, p.head_sha FROM gh_pulls p JOIN gh_issues i ON i.id=p.issue_id"
            " WHERE p.repo_id=? AND p.head_ref=? AND i.state='open'", (repo["id"], branch),
        )
        for pr in prs:
            if pr["head_sha"] == new:
                continue
            with self.world.tx() as c:
                c.execute("UPDATE gh_pulls SET head_sha=? WHERE repo_id=? AND number=?",
                          (new, repo["id"], pr["number"]))
                c.execute("UPDATE gh_issues SET updated_at=? WHERE repo_id=? AND number=?",
                          (self.world.now_iso(), repo["id"], pr["number"]))
            pj = self.pull_json(repo, pr["number"])
            self._emit_pr("synchronize", repo, pj, pusher)
            self._emit("GITHUB_PULL_REQUEST_COMMIT_ADDED_TRIGGER", {
                "number": pr["number"], "title": pj["title"], "head_sha": new, "url": pj["html_url"],
                "commits": [c["sha"] for c in new_commits],
            }, pusher, repo, pull_number=pr["number"])
        for hook in self.push_hooks:
            hook(self, repo, ref, new, before=old)

    def record_push(self, repo: sqlite3.Row, before: dict[str, str], after: dict[str, str], pusher: str) -> None:
        """Called by the git HTTP server after receive-pack, with refs before and after."""
        for ref in sorted(set(before) | set(after)):
            old, new = before.get(ref), after.get(ref)
            if old != new:
                self._after_push(repo, ref, old, new, pusher)

    # ---- checks ----------------------------------------------------------

    def check_run_json(self, repo: sqlite3.Row, row: sqlite3.Row) -> dict:
        full = self.full_name(repo)
        return {
            "id": row["id"],
            "node_id": S.node_id("CheckRun", row["id"]),
            "name": row["name"],
            "head_sha": row["head_sha"],
            "status": row["status"],
            "conclusion": row["conclusion"],
            "started_at": row["started_at"],
            "completed_at": row["completed_at"],
            "output": {"title": row["output_title"], "summary": row["output_summary"], "text": row["output_text"]},
            "app": {"slug": "world-ci", "name": "World CI"},
            "html_url": S.web(f"{full}/runs/{row['id']}"),
            "details_url": S.web(f"{full}/runs/{row['id']}"),
        }

    def start_check_run(self, repo: sqlite3.Row, head_sha: str, name: str) -> int:
        with self.world.tx() as c:
            return c.execute(
                "INSERT INTO gh_check_runs (repo_id, head_sha, name, status, started_at) VALUES (?,?,?,?,?)",
                (repo["id"], head_sha, name, "in_progress", self.world.now_iso()),
            ).lastrowid

    def complete_check_run(self, repo: sqlite3.Row, run_id: int, conclusion: str, title: str,
                           summary: str, text: str = "") -> dict:
        with self.world.tx() as c:
            c.execute(
                "UPDATE gh_check_runs SET status='completed', conclusion=?, completed_at=?, output_title=?,"
                " output_summary=?, output_text=? WHERE id=?",
                (conclusion, self.world.now_iso(), title, summary, text, run_id),
            )
        row = self.world.query_one("SELECT * FROM gh_check_runs WHERE id=?", (run_id,))
        out = self.check_run_json(repo, row)
        self._emit("GITHUB_CHECK_RUN_STATUS_CHANGED_TRIGGER", {
            "changed_fields": ["status", "conclusion", "completed_at"],
            **{k: out[k] for k in ("id", "name", "head_sha", "status", "conclusion", "started_at",
                                   "completed_at", "html_url", "details_url", "node_id", "app")},
            "output": out["output"],
        }, None, repo, head_sha=row["head_sha"])
        return out

    def list_check_runs(self, repo: sqlite3.Row, ref: str, check_name: str | None = None,
                        status: str | None = None) -> list[dict]:
        sha = self.resolve(repo, ref)
        sql, params = "SELECT * FROM gh_check_runs WHERE repo_id=? AND head_sha=?", [repo["id"], sha]
        if check_name:
            sql += " AND name=?"
            params.append(check_name)
        if status:
            sql += " AND status=?"
            params.append(status)
        return [self.check_run_json(repo, r) for r in self.world.query(sql + " ORDER BY id DESC", tuple(params))]


__all__ = ["GitHub", "GitHubError", "NotFound", "GitError"]
