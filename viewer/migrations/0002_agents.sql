-- The agent working in a world can publish its own console next to it (shown at /w/<name>/agent/).
CREATE TABLE agents (
  name TEXT PRIMARY KEY,
  agent TEXT NOT NULL,
  index_hash TEXT NOT NULL,
  world_now TEXT,
  published_at TEXT NOT NULL
);
