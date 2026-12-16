-- Published worlds. Each points at its latest index: a blob mapping request keys to blob hashes.
CREATE TABLE worlds (
  name TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  index_hash TEXT NOT NULL,
  world_now TEXT,
  stats TEXT,
  published_at TEXT NOT NULL
);

-- Every publish, so a run's history of snapshots is kept.
CREATE TABLE snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  index_hash TEXT NOT NULL,
  world_now TEXT,
  published_at TEXT NOT NULL
);
CREATE INDEX snapshots_by_name ON snapshots (name, id);

-- Blobs stored in R2 under blobs/<sha256>. Content-addressed, so each is uploaded once.
CREATE TABLE blobs (
  hash TEXT PRIMARY KEY,
  size INTEGER NOT NULL,
  created_at TEXT NOT NULL
);
