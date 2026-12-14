CREATE TABLE IF NOT EXISTS discovery_state (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  version INTEGER NOT NULL DEFAULT 0,
  last_tick INTEGER NOT NULL DEFAULT 0,
  progress TEXT NOT NULL DEFAULT '{}'
);
INSERT OR IGNORE INTO discovery_state(id) VALUES (1);
CREATE TABLE IF NOT EXISTS discovery_pages (
  seq INTEGER PRIMARY KEY,
  captured INTEGER NOT NULL,
  feed TEXT NOT NULL CHECK(feed IN ('recent','history','trending')),
  payload TEXT NOT NULL CHECK(json_valid(payload) AND length(CAST(payload AS BLOB)) <= 24576)
);
