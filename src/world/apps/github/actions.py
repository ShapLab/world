"""Composio-shaped GitHub tools.

Slugs and argument names match Composio's GitHub toolkit, so an agent that
talks to Composio can talk to the world by changing its base URL.

Response shapes: Composio returns ``{"data": ..., "error": ..., "successful": ...}``.
Objects in ``data`` follow GitHub's REST JSON. Lists are wrapped as
``{"<resource>": [...]}`` because ``data`` must be an object. Calibrate these
wrappers against recorded real Composio responses before relying on them.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from world.apps.github.service import GitHub


class Args(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RepoArgs(Args):
    owner: str = Field(description="The account owner of the repository (not case sensitive).")
    repo: str = Field(description="The name of the repository, without the .git extension.")


class Paged(RepoArgs):
    page: int = Field(1, ge=1, description="Page number of the results.")
    per_page: int = Field(30, ge=1, le=100, description="Results per page (max 100).")


def _page(items: list, a: Paged) -> list:
    start = (a.page - 1) * a.per_page
    return items[start : start + a.per_page]


@dataclass
class Tool:
    slug: str
    name: str
    description: str
    args: type[Args]
    run: Callable[[GitHub, str, Any], Any]

    def schema(self) -> dict:
        return {
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "toolkit": {"slug": "github", "name": "GitHub"},
            "input_parameters": self.args.model_json_schema(),
        }


TOOLS: dict[str, Tool] = {}


def tool(slug: str, name: str, description: str, args: type[Args]):
    def deco(fn):
        TOOLS[slug] = Tool(slug, name, description, args, fn)
        return fn

    return deco


def _repo(gh: GitHub, a: RepoArgs):
    owner, name = a.owner, a.repo
    if "/" in owner:  # Composio accepts "owner/repo" in owner
        owner, name = owner.split("/", 1)
    return gh.repo_row(owner, name)


# ---- repos & code ---------------------------------------------------------


@tool("GITHUB_GET_A_REPOSITORY", "Get a repository", "Retrieves a repository's details.", RepoArgs)
def get_repo(gh, actor, a: RepoArgs):
    from world.apps.github.serialize import repo

    return repo(_repo(gh, a))


class ListBranches(Paged):
    protected: bool | None = None


@tool("GITHUB_LIST_BRANCHES", "List branches", "Lists branches for a repository.", ListBranches)
def list_branches(gh, actor, a: ListBranches):
    items = gh.branches_json(_repo(gh, a))
    if a.protected is not None:
        items = [b for b in items if b["protected"] == a.protected]
    return {"branches": _page(items, a)}


class GetContent(RepoArgs):
    path: str = Field(description="Path to a file or directory. Empty string lists the root.")
    ref: str | None = Field(None, description="Branch, tag or commit SHA. Defaults to the default branch.")


@tool("GITHUB_GET_REPOSITORY_CONTENT", "Get repository content",
      "Retrieves a file's Base64-encoded content or lists a directory.", GetContent)
def get_content(gh, actor, a: GetContent):
    out = gh.get_content(_repo(gh, a), a.path, a.ref)
    return {"entries": out} if isinstance(out, list) else out


class PutFile(RepoArgs):
    path: str
    content: str = Field(description="New file content, plain text or Base64.")
    message: str
    branch: str | None = None
    sha: str | None = Field(None, description="Blob SHA of the file being replaced.")


def _decode_content(s: str) -> bytes:
    try:
        raw = base64.b64decode(s, validate=True)
        raw.decode("utf-8")
        if base64.b64encode(raw).decode() == s.replace("\n", ""):
            return raw
    except (binascii.Error, UnicodeDecodeError, ValueError):
        pass
    return s.encode()


@tool("GITHUB_CREATE_OR_UPDATE_FILE_CONTENTS", "Create or update file contents",
      "Creates or updates a file with a commit.", PutFile)
def put_file(gh, actor, a: PutFile):
    return gh.put_file(_repo(gh, a), actor, path=a.path.lstrip("/"), content=_decode_content(a.content),
                       message=a.message, branch=a.branch, sha=a.sha)


class CreateRef(RepoArgs):
    ref: str = Field(description="Fully qualified ref, e.g. refs/heads/my-branch.")
    sha: str


@tool("GITHUB_CREATE_A_REFERENCE", "Create a reference", "Creates a git reference (e.g. a branch).", CreateRef)
def create_ref(gh, actor, a: CreateRef):
    return gh.create_ref(_repo(gh, a), actor, a.ref, a.sha)


class ListCommits(Paged):
    sha: str | None = Field(None, description="Branch name or commit SHA to start listing from.")
    path: str | None = None
    author: str | None = Field(None, description="GitHub login or email.")
    since: str | None = None
    until: str | None = None
    committer: str | None = None


@tool("GITHUB_LIST_COMMITS", "List commits", "Lists commits, newest first.", ListCommits)
def list_commits(gh, actor, a: ListCommits):
    return {"commits": gh.list_commits(_repo(gh, a), sha=a.sha, path=a.path, author=a.author,
                                       since=a.since, until=a.until, page=a.page, per_page=a.per_page)}


class GetCommit(Paged):
    ref: str


@tool("GITHUB_GET_A_COMMIT", "Get a commit", "Retrieves a commit with its file changes.", GetCommit)
def get_commit(gh, actor, a: GetCommit):
    return gh.get_commit(_repo(gh, a), a.ref)


class Compare(Paged):
    basehead: str = Field(description="BASE...HEAD, branch names or SHAs.")


@tool("GITHUB_COMPARE_TWO_COMMITS", "Compare two commits", "Compares two commits or branches.", Compare)
def compare(gh, actor, a: Compare):
    return gh.compare(_repo(gh, a), a.basehead)


# ---- issues ---------------------------------------------------------------


class CreateIssue(RepoArgs):
    title: str
    body: str | None = None
    labels: list[str] | None = None
    assignees: list[str] | None = None
    assignee: str | None = None


@tool("GITHUB_CREATE_AN_ISSUE", "Create an issue", "Creates an issue.", CreateIssue)
def create_issue(gh, actor, a: CreateIssue):
    assignees = (a.assignees or []) + ([a.assignee] if a.assignee else [])
    return gh.create_issue(_repo(gh, a), actor, a.title, a.body, a.labels, assignees)


class IssueNumber(RepoArgs):
    issue_number: int


@tool("GITHUB_GET_AN_ISSUE", "Get an issue", "Retrieves an issue (or a pull request as an issue).", IssueNumber)
def get_issue(gh, actor, a: IssueNumber):
    return gh.issue_json(_repo(gh, a), a.issue_number)


class ListIssues(Paged):
    state: Literal["open", "closed", "all"] = "open"
    labels: str | None = Field(None, description="Comma-separated label names.")
    creator: str | None = None
    assignee: str | None = None
    since: str | None = None
    sort: Literal["created", "updated", "comments"] = "created"
    direction: Literal["asc", "desc"] = "desc"


@tool("GITHUB_LIST_REPOSITORY_ISSUES", "List repository issues",
      "Lists issues; pull requests are included, as on GitHub.", ListIssues)
def list_issues(gh, actor, a: ListIssues):
    labels = [l.strip() for l in a.labels.split(",")] if a.labels else None
    items = gh.list_issues(_repo(gh, a), state=a.state, labels=labels, creator=a.creator,
                           assignee=a.assignee, since=a.since, sort=a.sort, direction=a.direction)
    return {"issues": _page(items, a)}


class UpdateIssue(IssueNumber):
    title: str | None = None
    body: str | None = None
    state: Literal["open", "closed"] | None = None
    state_reason: Literal["completed", "not_planned", "reopened"] | None = None
    labels: list[str] | None = None
    assignees: list[str] | None = None


@tool("GITHUB_UPDATE_AN_ISSUE", "Update an issue", "Updates an issue's fields or state.", UpdateIssue)
def update_issue(gh, actor, a: UpdateIssue):
    return gh.update_issue(_repo(gh, a), a.issue_number, actor, title=a.title, body=a.body, state=a.state,
                           state_reason=a.state_reason, labels=a.labels, assignees=a.assignees)


class AddLabels(IssueNumber):
    labels: list[str]


@tool("GITHUB_ADD_LABELS_TO_AN_ISSUE", "Add labels to an issue", "Adds labels to an issue or PR.", AddLabels)
def add_labels(gh, actor, a: AddLabels):
    return {"labels": gh.add_labels(_repo(gh, a), a.issue_number, actor, a.labels)}


class CreateComment(IssueNumber):
    body: str


@tool("GITHUB_CREATE_AN_ISSUE_COMMENT", "Create an issue comment",
      "Comments on an issue or pull request.", CreateComment)
def create_comment(gh, actor, a: CreateComment):
    return gh.create_comment(_repo(gh, a), a.issue_number, actor, a.body)


class ListComments(Paged):
    issue_number: int
    since: str | None = None


@tool("GITHUB_LIST_ISSUE_COMMENTS", "List issue comments", "Lists comments on an issue or PR.", ListComments)
def list_comments(gh, actor, a: ListComments):
    return {"comments": _page(gh.list_comments(_repo(gh, a), a.issue_number, a.since), a)}


# ---- pull requests --------------------------------------------------------


class CreatePR(RepoArgs):
    base: str
    head: str
    title: str | None = None
    body: str | None = None
    draft: bool = False
    issue: int | None = None


@tool("GITHUB_CREATE_A_PULL_REQUEST", "Create a pull request",
      "Creates a pull request; head and base branches must exist.", CreatePR)
def create_pr(gh, actor, a: CreatePR):
    return gh.open_pull(_repo(gh, a), actor, head=a.head, base=a.base, title=a.title, body=a.body,
                        draft=a.draft, issue=a.issue)


class PullNumber(RepoArgs):
    pull_number: int


@tool("GITHUB_GET_A_PULL_REQUEST", "Get a pull request", "Retrieves a pull request.", PullNumber)
def get_pr(gh, actor, a: PullNumber):
    return gh.pull_json(_repo(gh, a), a.pull_number)


class ListPRs(Paged):
    state: Literal["open", "closed", "all"] = "open"
    base: str | None = None
    head: str | None = None
    sort: str = "created"
    direction: Literal["asc", "desc"] = "desc"


@tool("GITHUB_LIST_PULL_REQUESTS", "List pull requests", "Lists pull requests.", ListPRs)
def list_prs(gh, actor, a: ListPRs):
    items = gh.list_pulls(_repo(gh, a), state=a.state, base=a.base, head=a.head, sort=a.sort,
                          direction=a.direction)
    return {"pull_requests": _page(items, a)}


class PagedPull(Paged):
    pull_number: int


@tool("GITHUB_LIST_PULL_REQUESTS_FILES", "List pull requests files", "Lists files changed by a PR.", PagedPull)
def list_pr_files(gh, actor, a: PagedPull):
    repo = _repo(gh, a)
    pr = gh.pull_json(repo, a.pull_number)
    g = gh.git(repo)
    base = g.merge_base(pr["base"]["sha"], pr["head"]["sha"]) or pr["base"]["sha"]
    return {"files": _page(g.diff_files(base, pr["head"]["sha"]), a)}


@tool("GITHUB_LIST_COMMITS_ON_A_PULL_REQUEST", "List commits on a pull request",
      "Lists a PR's commits, oldest first.", PagedPull)
def list_pr_commits(gh, actor, a: PagedPull):
    return {"commits": _page(gh.pull_commits(_repo(gh, a), a.pull_number), a)}


class ReviewComment(BaseModel):
    path: str
    body: str
    line: int | None = None
    position: int | None = None


class CreateReview(PullNumber):
    event: Literal["APPROVE", "REQUEST_CHANGES", "COMMENT"] | None = None
    body: str | None = None
    comments: list[ReviewComment] | None = None
    commit_id: str | None = None


@tool("GITHUB_CREATE_A_REVIEW_FOR_A_PULL_REQUEST", "Create a review for a pull request",
      "Submits a review: approve, request changes, or comment.", CreateReview)
def create_review(gh, actor, a: CreateReview):
    return gh.create_review(_repo(gh, a), a.pull_number, actor, event=a.event, body=a.body,
                            comments=[c.model_dump() for c in a.comments or []], commit_id=a.commit_id)


@tool("GITHUB_LIST_REVIEWS_FOR_A_PULL_REQUEST", "List reviews for a pull request",
      "Lists reviews on a PR.", PagedPull)
def list_reviews(gh, actor, a: PagedPull):
    return {"reviews": _page(gh.list_reviews(_repo(gh, a), a.pull_number), a)}


class MergePR(PullNumber):
    merge_method: Literal["merge", "squash", "rebase"] = "merge"
    commit_title: str | None = None
    commit_message: str | None = None
    sha: str | None = None


@tool("GITHUB_MERGE_A_PULL_REQUEST", "Merge a pull request", "Merges a pull request.", MergePR)
def merge_pr(gh, actor, a: MergePR):
    return gh.merge_pull(_repo(gh, a), a.pull_number, actor, merge_method=a.merge_method,
                         commit_title=a.commit_title, commit_message=a.commit_message, sha=a.sha)


class UpdatePR(PullNumber):
    title: str | None = None
    body: str | None = None
    state: Literal["open", "closed"] | None = None


@tool("GITHUB_UPDATE_A_PULL_REQUEST", "Update a pull request", "Updates a PR's title, body or state.", UpdatePR)
def update_pr(gh, actor, a: UpdatePR):
    return gh.update_pull(_repo(gh, a), a.pull_number, actor, title=a.title, body=a.body, state=a.state)


# ---- checks ---------------------------------------------------------------


class ListChecks(Paged):
    ref: str
    check_name: str | None = None
    status: Literal["queued", "in_progress", "completed"] | None = None
    filter: str | None = None
    app_id: int | None = None


@tool("GITHUB_LIST_CHECK_RUNS_FOR_A_REF", "List check runs for a Git reference",
      "Lists CI check runs for a commit SHA, branch or tag.", ListChecks)
def list_checks(gh, actor, a: ListChecks):
    runs = gh.list_check_runs(_repo(gh, a), a.ref, a.check_name, a.status)
    return {"total_count": len(runs), "check_runs": _page(runs, a)}
