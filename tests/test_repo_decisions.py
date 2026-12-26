"""Exercise the Worker SQL against the actual account migrations."""
from pathlib import Path
import sqlite3
import unittest

ROOT = Path(__file__).resolve().parents[1] / "worker"


def query(route, prefix, index=1):
    text = (ROOT / "src/routes" / (route + ".ts")).read_text()
    return prefix + text.split("prepare(`" + prefix)[index].split("`", 1)[0]


class Decisions(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for file in sorted((ROOT / "migrations-accounts").glob("*.sql")):
            self.db.executescript(file.read_text())
        self.db.executescript("""
          INSERT INTO users(id,handle) VALUES('u','fixtureowner'),('other','fixtureother');
          INSERT INTO repos(id,kind,namespace,name,owner_user_id)
            VALUES('rp_A','model','fixtureowner','Test','u');
        """)

    def test_purge_survives_name_reuse_and_excludes_takedowns(self):
        self.db.execute("UPDATE repos SET status='removed', removed_reason='owner', private=1")
        self.db.execute("DELETE FROM repos WHERE id='rp_A'")
        self.db.execute("""INSERT INTO repos(id,kind,namespace,name,owner_user_id)
            VALUES('rp_B','model','fixtureowner','Test','u')""")
        self.db.execute("UPDATE repos SET status='removed',removed_reason='dmca'")
        self.assertEqual(self.db.execute("SELECT repo_id,private FROM repo_purges").fetchall(), [("rp_A",1)])
        sql = (ROOT / "src/storage/purge.ts").read_text().split("prepare(`")[1].split("`")[0]
        due = self.db.execute("SELECT retry_at FROM repo_purges").fetchone()[0]
        self.assertIsNone(self.db.execute(sql, (due - 1,)).fetchone())
        self.assertEqual(self.db.execute(sql, (due,)).fetchone(), ("rp_A", 1))
        self.assertIsNone(self.db.execute(sql, (due,)).fetchone())

    def test_private_head_requires_active_owner(self):
        sql = query("private-files", "SELECT r.head_commit AS oid")
        oid = "a" * 40
        key = f"repos/rp_A/trees/{oid}.json"
        self.db.execute("INSERT INTO commits(oid,repo_id,title,tree_key) VALUES(?,'rp_A','fixture',?)", (oid, key))
        self.db.execute("UPDATE repos SET head_commit=?,status='live',private=1", (oid,))

        def lookup(owner="u"):
            return self.db.execute(sql, ("rp_A", owner)).fetchone()

        self.assertEqual(lookup(), (oid, key))
        self.assertIsNone(lookup("other"))
        self.db.execute("UPDATE users SET status='suspended'")
        self.assertIsNone(lookup())
        self.db.execute("UPDATE users SET status='active'")
        for change in ["status='removed'", "status='live',private=0", "private=1,head_commit=NULL"]:
            self.db.execute("UPDATE repos SET " + change)
            self.assertIsNone(lookup())

    def test_create_at_limit(self):
        sql = query("repos", "INSERT INTO audit_log (actor_user_id")
        args = ("u", "rp_A", "{}", "2020-01-01", "fixtureowner")
        self.db.executescript("""
          UPDATE users SET rules_accepted_at='2026-01-01';
          UPDATE limits SET value=1 WHERE key='uploads_open';
          INSERT INTO limits(key,value) VALUES('repos_per_user',1),('repo_creates_per_day',1);
        """)
        self.db.execute(sql, args)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(sql, args)
        self.db.execute("DELETE FROM audit_log")
        self.db.execute("UPDATE limits SET value=0 WHERE key='repos_per_user'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(sql, args)

    def test_guard(self):
        sql = query("repos", "INSERT INTO audit_log (actor_user_id", 2)
        args = ("u", "rp_A", "model", "fixtureowner", "Test", "repo.delete", None)
        self.db.execute(sql, args)
        for change in ["name='test'", "name='Test',status='removed'", "status='live',owner_user_id='other'"]:
            self.db.execute("UPDATE repos SET " + change)
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql, args)
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_log").fetchone()[0], 1)

    def test_receipt_after_restore_is_owner_only(self):
        sql = query("appeals", "SELECT p.id")
        removal = "INSERT INTO audit_log(action,target_type,target_id) VALUES('repo.remove','repo','rp_A')"
        self.db.execute(removal)
        self.db.execute("""INSERT INTO reports(id,reporter_user_id,target_type,target_id,reason_class,status)
                          VALUES('rpt_A','u','repo','appeal:rp_A:1','other','actioned')""")
        self.assertIsNone(self.db.execute(sql, ("rp_A", "other")).fetchone())
        self.assertEqual(self.db.execute(sql, ("rp_A", "u")).fetchone()[:2], ("rpt_A", "actioned"))
        self.db.execute(removal)
        self.assertIsNone(self.db.execute(sql, ("rp_A", "u")).fetchone())
