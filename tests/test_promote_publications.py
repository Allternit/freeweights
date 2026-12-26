import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import daily_catalog as daily
import promote_publications as promotion


class Promotion(unittest.TestCase):
    def setUp(self):
        self.model = dict(id="Qwen/PublicationTest", sha="a"*40, createdAt="2024-01-01T00:00:00Z",
                          lastModified="2026-12-10T00:00:00Z", downloads=20000, likes=120,
                          tags=["license:apache-2.0"], private=False, gated=False,
                          pipeline_tag="text-generation", siblings=[dict(rfilename="README.md", size=2000),
                                                                   dict(rfilename="model.safetensors")])
        self.model["siblings"][1].update(size=5000, lfs={"sha256": "b"*64})
        self.link = dict(id=self.model["id"], sha=self.model["sha"], license="apache-2.0",
                         task="text-generation", modified=1000,
                         fingerprint=hashlib.sha256(("b"*64).encode()).hexdigest())

    def test_real_classifier_and_weight_evidence(self):
        def select(link):
            return promotion.select([link], daily.discover.Client(opener=lambda url, headers: (200, {}, json.dumps(self.model))), "daily-20261215")
        with patch.object(daily, "baseline", return_value=({}, {})):
            self.assertEqual(select(self.link)[0]["repo"], self.model["id"])
            for change in [dict(fingerprint="c"*64), dict(license="mit"), dict(sha="d"*40),
                           dict(task="other"), dict(id="Outside/Model")]:
                self.assertEqual(select(dict(self.link, **change)), [])
        with patch.object(daily, "baseline", return_value=({}, {self.link["id"].lower(): "f"*40})):
            self.assertEqual(select(self.link), [])

    def test_holds_and_stale_checks(self):
        db = sqlite3.connect(":memory:")
        db.executescript((daily.ROOT/"publication/schema.sql").read_text())
        db.executescript("""UPDATE publication_state SET ready=1;
          INSERT INTO publication_jobs VALUES('Lab/M','pin',1,1,'checked');
          INSERT INTO publication_links VALUES('Lab/M','pin','mit','task',1,10,'fp','["abc"]','id:x');""")
        def eligible(since=1):
            return db.execute(promotion.ACTIVE.format(since=since, now=20)).fetchall()
        self.assertTrue(eligible())
        self.assertFalse(eligible(11))
        for key in ["id:x", "set:fp", "hash:abc"]:
            db.execute("INSERT INTO publication_holds VALUES(?)", (key,))
            self.assertFalse(eligible())
            db.execute("DELETE FROM publication_holds")
        db.execute("UPDATE publication_jobs SET sha='changed'")
        self.assertFalse(eligible())

    def test_hold_during_staging_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(daily, "BATCH", Path(tmp)), \
                patch.object(daily.discover.Client, "_urlopen", return_value=(200, {}, json.dumps(self.model))), \
                patch.object(promotion, "active") as active:
            (Path(tmp)/"batch1-waves.json").write_text('{"family_sections":{}}')
            name = "daily-20261215"
            dest = Path(tmp)/(name+".jsonl")
            active.side_effect = [[self.link], []]
            with self.assertRaises(ValueError):
                promotion.promote(name, "", True)
            self.assertFalse(dest.exists())
            active.side_effect = None
            active.return_value = [self.link]
            promotion.promote(name, "")
            self.assertFalse(dest.exists())
            promotion.promote(name, "", True)
            self.assertEqual(json.loads(dest.read_text())["repo"], self.link["id"])
            self.assertEqual(promotion.promote(name, "", True), [])
            dest.write_text("")
            with self.assertRaises(FileExistsError):
                promotion.promote(name, "", True)

    def test_reviewed_release_is_bound_to_one_commit(self):
        self.model["id"] = "Independent/Model"
        link = dict(self.link, id=self.model["id"])
        def select():
            client = daily.discover.Client(opener=lambda url, headers: (200, {}, json.dumps(self.model)))
            return promotion.select([link], client, "daily-20261225")
        with patch.object(daily, "baseline", return_value=({}, {})), patch.object(promotion, "reviewed_publications") as approvals:
            approvals.return_value = {"independent/model": "c"*40}
            self.assertEqual(select(), [])
            approvals.return_value = {"independent/model": link["sha"]}
            self.assertEqual(select()[0]["repo"], self.model["id"])
            self.model["gated"] = True
            self.assertEqual(select(), [])


    def test_pickle_companion_invalidates_a_weight_fingerprint(self):
        self.model["siblings"].append(dict(rfilename="payload.PKL", lfs=dict(sha256="b"*64)))
        self.assertFalse(promotion.matches(self.model, self.link))
