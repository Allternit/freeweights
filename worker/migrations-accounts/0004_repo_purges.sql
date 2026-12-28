-- Keep cleanup independent of the repo row, which can disappear on name reuse.
-- Wait for outstanding upload URLs (one hour) and scanner claims to expire.
CREATE TABLE IF NOT EXISTS repo_purges (
  repo_id TEXT PRIMARY KEY,
  private INTEGER NOT NULL CHECK(private IN (0,1)),
  retry_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS repo_purges_due ON repo_purges(retry_at);
CREATE TRIGGER IF NOT EXISTS enqueue_repo_purge
AFTER UPDATE OF status, removed_reason ON repos
WHEN NEW.source='community' AND NEW.status='removed'
  AND NEW.removed_reason IN ('owner','account_deleted')
BEGIN
  INSERT OR IGNORE INTO repo_purges(repo_id,private,retry_at)
    VALUES(NEW.id,NEW.private,unixepoch()+7200);
END;
