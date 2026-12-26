"""The replacement gate allows one existing ID, never an addition or an unrelated change."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_revision as revision


class Replacement(unittest.TestCase):
    def test_single_change(self):
        old = {"a":"1", "b":"2"}
        revision.check_listing(old, [("b","2"),("a","3")], "a", "3")
        for changed in [[("a","3")], [("a","3"),("b","4")], [("a","3"),("b","2"),("b","2")],
                        [("a","1"),("b","2")], [("a","3"),("b","2"),("c","4")]]:
            with self.assertRaises(ValueError):
                revision.check_listing(old, changed, "a", "3")

    def test_catalog_policy_and_history(self):
        pin = dict(id="Lab/Model",task="text-generation",section="text",license="mit")
        original = dict(id=pin["id"], tasks=[pin["task"]], kind="model", section="text", added_at="original",
                        license_id="MIT", license_class="permissive", redistribution="yes",
                        relation=dict(type="base"), formats=["safetensors"], total_size=1,
                        manifest_url=revision.release.SITE+"/manifests/Lab/Model.json")
        catalog = dict(models=[original,dict(id="Other/Repo")], sections=[dict(count=2)])
        baseline = copy.deepcopy(catalog)
        def replace():
            return revision.replacement_catalog(catalog,pin,dict(files=[dict(size=123)]),["safetensors"],42)
        _, row, result = replace()
        self.assertEqual(catalog, baseline)
        self.assertEqual(row, dict(original, total_size=123, params=42))
        self.assertEqual(result["models"][1], baseline["models"][1])
        self.assertEqual(result["sections"], baseline["sections"])
        for change in (dict(license_id="other"),dict(abliterated=True),dict(requires_terms=True),
                       dict(formats=["pickle"]),dict(relation=dict(type="adapter"))):
            catalog["models"][0] = dict(original,**change)
            with self.assertRaises(ValueError):
                replace()

    def test_changed_path_with_same_hash(self):
        old = dict(path="old.safetensors", sha256="a")
        new = dict(old, path="new.safetensors")
        with self.assertRaisesRegex(ValueError, "weight paths"):
            revision.reviewed_changes([old], [new], {"weight_files": []})

    def test_every_file_is_reviewed(self):
        old = dict(path="config.json", sha256="a")
        new = dict(old, sha256="b")
        self.assertEqual(revision.file_diff([old],[new]),[dict(path="config.json",before=old,after=new)])
        for bad in [[new,new], [dict(new,path="../config.json")], [dict(new,path="/absolute")]]:
            with self.assertRaises(ValueError):
                revision.file_diff([old],bad)


class Policy(unittest.TestCase):
    def test_additive_update(self):
        import sqlite3
        from revision_policy import statements, digest
        pin = dict(id="Lab/One", sha="a"*40, fingerprint="b"*64)
        old = "c"*64
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE publication_policy(key TEXT PRIMARY KEY)")
        sql = statements(pin, old)
        db.executescript(sql)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM publication_policy").fetchone()[0], 0)
        baseline = {"listed:lab/one", "id:"+digest(b"lab/one"), "set:"+old, "hash:blocked"}
        db.executemany("INSERT INTO publication_policy VALUES(?)", [(k,) for k in baseline])
        db.executescript(sql)
        db.executescript(sql)
        db.executescript(statements(pin, pin["fingerprint"]))
        self.assertEqual({r[0] for r in db.execute("SELECT key FROM publication_policy")},
                         baseline | {"set:"+pin["fingerprint"]})
        with self.assertRaises(ValueError):
            statements(dict(pin, id="bad'value"), old)
