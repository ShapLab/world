"""SQLite tables for the GitHub layer. Git objects themselves live in bare repos."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS gh_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL UNIQUE,
    name TEXT,
    email TEXT,
    type TEXT NOT NULL DEFAULT 'User'      -- User | Bot
);
CREATE TABLE IF NOT EXISTS gh_repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    default_branch TEXT NOT NULL DEFAULT 'main',
    private INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    next_number INTEGER NOT NULL DEFAULT 1, -- issues and PRs share numbering
    UNIQUE (owner, name)
);
-- Every PR is also an issue, as on GitHub.
CREATE TABLE IF NOT EXISTS gh_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id INTEGER NOT NULL REFERENCES gh_repos(id),
    number INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT,
    state TEXT NOT NULL DEFAULT 'open',
    state_reason TEXT,
    user_login TEXT NOT NULL,
    is_pull INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT,
    closed_by TEXT,
    UNIQUE (repo_id, number)
);
CREATE TABLE IF NOT EXISTS gh_pulls (
    issue_id INTEGER PRIMARY KEY REFERENCES gh_issues(id),
    repo_id INTEGER NOT NULL REFERENCES gh_repos(id),
    number INTEGER NOT NULL,
    base_ref TEXT NOT NULL,
    head_ref TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    base_sha TEXT NOT NULL,                -- base tip when the PR was opened/last synced
    draft INTEGER NOT NULL DEFAULT 0,
    merged INTEGER NOT NULL DEFAULT 0,
    merged_at TEXT,
    merged_by TEXT,
    merge_commit_sha TEXT,
    UNIQUE (repo_id, number)
);
CREATE TABLE IF NOT EXISTS gh_labels (
    repo_id INTEGER NOT NULL REFERENCES gh_repos(id),
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT 'ededed',
    description TEXT,
    PRIMARY KEY (repo_id, name)
);
CREATE TABLE IF NOT EXISTS gh_issue_labels (
    issue_id INTEGER NOT NULL REFERENCES gh_issues(id),
    name TEXT NOT NULL,
    PRIMARY KEY (issue_id, name)
);
CREATE TABLE IF NOT EXISTS gh_issue_assignees (
    issue_id INTEGER NOT NULL REFERENCES gh_issues(id),
    login TEXT NOT NULL,
    PRIMARY KEY (issue_id, login)
);
CREATE TABLE IF NOT EXISTS gh_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id INTEGER NOT NULL REFERENCES gh_issues(id),
    user_login TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gh_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pull_issue_id INTEGER NOT NULL REFERENCES gh_pulls(issue_id),
    user_login TEXT NOT NULL,
    state TEXT NOT NULL,                   -- APPROVED | CHANGES_REQUESTED | COMMENTED
    body TEXT,
    commit_id TEXT NOT NULL,
    submitted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gh_review_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id INTEGER NOT NULL REFERENCES gh_reviews(id),
    path TEXT NOT NULL,
    line INTEGER,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gh_check_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id INTEGER NOT NULL REFERENCES gh_repos(id),
    head_sha TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,                  -- queued | in_progress | completed
    conclusion TEXT,                       -- success | failure | ...
    started_at TEXT,
    completed_at TEXT,
    output_title TEXT,
    output_summary TEXT,
    output_text TEXT
);
"""
