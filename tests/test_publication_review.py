import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publication_review as review
import review_revision as revision

daily = review.daily
publisher = review.publisher


class Review(unittest.TestCase):
    def test_health(self):
        good = dict(ready=1, lag=0, last_tick=1000000, success=1000000)
        with patch.object(publisher.time, "time", return_value=1000), patch.object(publisher, "query_rows") as query:
            query.return_value = [good]
            publisher.health("reader")
            for invalid in [dict(ready=0), dict(lag=5), dict(lag=-1), dict(last_tick=0, success=0),
                            dict(last_tick=1100000, success=1100000), dict(success=None),
                            dict(success=999999), dict(error=429), dict(retry_at=1100000)]:
                query.return_value = [dict(good, **invalid)]
                with self.assertRaises(ValueError):
                    publisher.health("reader")

    def test_stale_release_checkout(self):
        with patch.object(review.release.verify_ledger, "fetch", return_value=b"another signed release"):
            with self.assertRaisesRegex(ValueError, "published registry differs"):
                review.release.check_live_baseline()

    @patch.object(review.release, "check_live_baseline")
    def test_missing_policy_and_failed_refresh_remove_digest(self, _baseline):
        with tempfile.TemporaryDirectory() as tmp, patch.object(publisher, "health"), \
                patch.object(publisher, "active", return_value=[]), patch.object(publisher, "select", return_value=[]), \
                patch.object(daily.blocklist, "private_path", return_value=tmp + "/absent"):
            home = Path(tmp)
            report = home / "review.json"
            report.write_text('{"digest":"stale"}')
            self.assertEqual(review.run(home, "reader"), 1)
            self.assertIsNone(daily.read(report)["digest"])
            with patch.object(review, "review", side_effect=RuntimeError("private detail")):
                with self.assertRaises(RuntimeError):
                    review.run(home, "reader")
            self.assertEqual(daily.read(report)["status"], "failed")
            self.assertNotIn("private detail", report.read_text())
            self.assertNotIn("digest", daily.read(report))

    def test_weight_rename_and_missing_hash(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(daily, "ROOT", Path(tmp)):
            folder = Path(tmp) / "manifests"
            folder.mkdir()
            f = dict(path="old.safetensors", sha256="b"*64, lfs=True)
            (folder / "Org__Model.json").write_text(json.dumps(dict(upstream=dict(commit="a"*40), files=[f])))
            new = dict(rfilename="new.safetensors", lfs=dict(sha256="b"*64))
            record = dict(id="Org/Model", siblings=[new])
            evidence = daily.revision_evidence(record, "a"*40)
            self.assertEqual(evidence["weights"], "changed")
            self.assertEqual(len(evidence["weight_files"]), 2)
            new["lfs"]["sha256"] = "bad"
            self.assertEqual(daily.weight_change(record, "a"*40), "unknown")

    def test_single_source_patch_keeps_original(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(daily, "ROOT", Path(tmp)):
            batch = Path(tmp) / "batch.jsonl"
            old = dict(repo="Org/Model", kind="model", verdict="permissive", relation=dict(type="base"),
                       wave="first", pinned_commit="a"*40, gated=False, link_only=False, license_id="mit")
            proposal = dict(old, pinned_commit="b"*40, wave="daily")
            evidence = dict(previous="a"*40, weights="changed", fingerprint="c"*64)
            body = json.dumps(old) + "\n"
            batch.write_text(body)
            def preview(row):
                return revision.replacement(old["repo"], old, row, evidence, batch)
            diff = preview(proposal)
            self.assertIn("b"*40, diff)
            self.assertIn("c"*64, diff)
            self.assertEqual(batch.read_text(), body)
            for change in [dict(license_id="other"), dict(gated=True), dict(repo="Other/Model")]:
                with self.assertRaises(ValueError):
                    preview(dict(proposal, **change))
            batch.write_text(body * 2)
            with self.assertRaises(ValueError):
                preview(proposal)

    def test_observations_compare_to_signed_bytes(self):
        rid = "Org/Model"
        row = dict(id=rid, sha="b"*40, modified=123)
        with tempfile.TemporaryDirectory() as tmp, patch.object(publisher, "query_rows", return_value=[row]), \
                patch.object(daily.blocklist, "match", return_value=None):
            path = Path(tmp)/"model.json"
            path.write_text(json.dumps(dict(id=rid, upstream=dict(commit="a"*40))))
            signed = {rid: review.release.digest(path.read_bytes())}
            with patch.object(review.release, "snapshot", return_value=signed), \
                    patch.object(review.release, "path_for", return_value=path):
                self.assertEqual(review.revision_queue("reader"), [dict(row, previous="a"*40)])
                row["sha"] = "a"*40
                self.assertEqual(review.revision_queue("reader"), [])
                path.write_text("{}")
                with self.assertRaisesRegex(ValueError, "stale signed manifest"):
                    review.revision_queue("reader")

    def test_revision_hold_blocks_patch(self):
        with patch.object(publisher, "health"), patch.object(publisher, "query_rows", return_value=[{}]) as query:
            with self.assertRaisesRegex(ValueError, "publisher hold"):
                revision.check_holds("reader", "Org/Model", ["a"*64], "b"*64)
            sql = query.call_args.args[1]
            self.assertIn("hash:" + "a"*64, sql)
            self.assertIn("set:" + "b"*64, sql)
            self.assertNotIn("Org/Model", sql)

    def test_revision_receipt_binds_source_and_paths(self):
        evidence = dict(previous="a"*40, prior_manifest="b"*64, fingerprint="c"*64,
                        weight_files=[dict(path="weights.safetensors")],
                        proposed=dict(pinned_commit="d"*40,license_id="mit",signals={"likes":10}))
        digest = revision.revision_digest(evidence)
        evidence["proposed"]["signals"]["likes"] += 1
        self.assertEqual(digest,revision.revision_digest(evidence))
        for change in (dict(previous="f"*40),dict(prior_manifest="e"*64),dict(weight_files=[])):
            self.assertNotEqual(digest,revision.revision_digest(dict(evidence,**change)))
        evidence["proposed"]["audit"] = {"method": "inherited"}
        self.assertNotEqual(digest, revision.revision_digest(evidence))
        del evidence["proposed"]["audit"]
        evidence["proposed"]["license_id"] = "other"
        self.assertNotEqual(digest,revision.revision_digest(evidence))


class Replay(unittest.TestCase):
    def test_history_is_ordered_by_modification_then_page(self):
        import replay_revisions as replay
        row = dict(id="Lab/Test", modified=10, sha="a"*40, seq=1)
        marker = dict(id=None, seq=1)
        with patch.object(publisher, "query_rows", side_effect=[
                [marker, row], [marker, dict(row, modified=9, seq=2, sha="b"*40)],
                [marker, dict(row, seq=3, sha="c"*40)]]):
            self.assertEqual(replay.collect("reader", 1, 3, 1), [dict(row, seq=3, sha="c"*40)])
        for bad in [[dict(id=None, seq=0)], [marker, row, dict(row, sha="d"*40)]]:
            with patch.object(publisher, "query_rows", return_value=bad), self.assertRaises(ValueError):
                replay.collect("reader", 1, 1)
