-- Additive tables in freeweights-discovery. The collector owns discovery_pages.
CREATE TABLE IF NOT EXISTS publication_policy (key TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS publication_state (
 id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER NOT NULL DEFAULT 0,
 ready INTEGER NOT NULL DEFAULT 0, retry INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO publication_state(id) VALUES(1);
CREATE TABLE IF NOT EXISTS publication_jobs (
 id TEXT PRIMARY KEY COLLATE NOCASE, sha TEXT NOT NULL, modified INTEGER NOT NULL,
 due INTEGER NOT NULL, reason TEXT
);
CREATE INDEX IF NOT EXISTS publication_due ON publication_jobs(due,modified);
CREATE TABLE IF NOT EXISTS publication_links (
 id TEXT PRIMARY KEY COLLATE NOCASE, sha TEXT NOT NULL, license TEXT NOT NULL,
 task TEXT NOT NULL, modified INTEGER NOT NULL, checked INTEGER NOT NULL,
 fingerprint TEXT NOT NULL UNIQUE, hashes TEXT NOT NULL, id_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS publication_new ON publication_links(modified DESC,id);
CREATE TABLE IF NOT EXISTS publication_holds (key TEXT PRIMARY KEY) WITHOUT ROWID;

-- Latest upstream observation only. Never used to resolve public downloads.
CREATE TABLE IF NOT EXISTS publication_revisions (
 id TEXT PRIMARY KEY COLLATE NOCASE, sha TEXT NOT NULL, modified INTEGER NOT NULL,
 seq INTEGER NOT NULL
) WITHOUT ROWID;
