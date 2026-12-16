"""SQLite tables for the simulated Slack workspace.

IDs look like Slack's (U…, C…, G…, D…) and are derived from names, so a
plan always builds the same IDs. Message ``ts`` is the world-clock time as
``<epoch seconds>.<6 digits>``, unique per channel, as in Slack.
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS slack_users (
    id TEXT PRIMARY KEY,                 -- U…
    login TEXT NOT NULL UNIQUE,          -- same login as the person's GitHub account
    name TEXT NOT NULL,                  -- Slack handle
    real_name TEXT NOT NULL,
    email TEXT,
    title TEXT,
    is_bot INTEGER NOT NULL DEFAULT 0,
    tz TEXT NOT NULL DEFAULT 'UTC'
);
CREATE TABLE IF NOT EXISTS slack_channels (
    id TEXT PRIMARY KEY,                 -- C… public, G… private, D… DM
    name TEXT,                           -- null for DMs
    kind TEXT NOT NULL,                  -- public | private | im
    topic TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    creator TEXT,                        -- slack user id
    created INTEGER NOT NULL,            -- unix seconds
    is_archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS slack_members (
    channel_id TEXT NOT NULL REFERENCES slack_channels(id),
    user_id TEXT NOT NULL REFERENCES slack_users(id),
    PRIMARY KEY (channel_id, user_id)
);
CREATE TABLE IF NOT EXISTS slack_messages (
    channel_id TEXT NOT NULL REFERENCES slack_channels(id),
    ts TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES slack_users(id),
    text TEXT NOT NULL,
    thread_ts TEXT,                      -- parent ts for replies (and on the parent once replied to)
    edited_ts TEXT,
    deleted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (channel_id, ts)
);
CREATE TABLE IF NOT EXISTS slack_reactions (
    channel_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    name TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (channel_id, ts, name, user_id)
);
"""
