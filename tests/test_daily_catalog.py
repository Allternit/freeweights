import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import daily_catalog as daily


def raw(rid="NewLab/Model", sha="a", modified="2026-12-10T00:00:00Z"):
    return dict(id=rid, sha=sha * 40, createdAt="2024-01-01T00:00:00Z", lastModified=modified,
                downloads=20000, tags=["license:apache-2.0"], likes=120, gated=False,
                siblings=[dict(rfilename="README.md", size=2000), dict(rfilename="model.safetensors")])


class Fake:
    def __init__(self, *pages):
        self.pages = iter(pages)

    def get(self, url):
        assert url.startswith("https://huggingface.co/api/models")
        return next(self.pages)


class Daily(unittest.TestCase):
    def test_resume_by_modification_even_for_old_repos(self):
        cutoff = daily.date("2026-12-01T00:00:00Z")
        nxt = daily.FEED + "?cursor=b"
        client = Fake(([raw()], {"link": '<' + nxt + '>; rel="next"'}),
                      ([raw("Old/Old", modified="2026-11-01T00:00:00Z")], {}))
        found = []
        self.assertEqual(daily.scan(client, None, cutoff, 1, found.extend), nxt)
        self.assertIsNone(daily.scan(client, nxt, cutoff, 1, found.extend))
        self.assertEqual(len(found), 1)

    def test_bad_pages_fail_closed(self):
        for url in ("http://huggingface.co/api/models", daily.FEED + "/other", "https://other.org/api/models"):
            with self.assertRaises(ValueError):
                daily.page(Fake(), url)
        with self.assertRaises(ValueError):
            daily.page(Fake(([], {})), daily.FEED)

    def test_duplicate_out_of_order_takedown_and_invalid_pin(self):
        state = {"queue": {}}
        latest = raw(sha="b")
        daily.remember(state, [latest, latest, raw(modified="2026-12-08T00:00:00Z"),
                               raw("../dir"), raw("Org/Bad", "z")], set(), {}, {}, set())
        self.assertEqual(list(state["queue"]), ["newlab/model"])
        self.assertEqual(state["queue"]["newlab/model"]["sha"], "b" * 40)
        with patch.object(daily.blocklist, "match", return_value="removed"):
            daily.remember(state, [latest], set(), {}, {}, set())
        self.assertFalse(state["queue"])

    def test_revision_mismatch_never_staged(self):
        state = {"queue": {}}
        daily.remember(state, [raw()], set(), {}, {}, set())
        daily.hydrate(Fake((raw(sha="d"), {})), state, set(), 1)
        self.assertTrue(state["queue"]["newlab/model"]["unavailable"])

    def test_gates_and_separate_revisions(self):
        known = {"old/model": dict(id="Old/Model", section="alt.freeweights.text", kind="model")}
        pins = {"old/model": "e" * 40}
        records = [raw(), raw("Old/Model"), raw("Lab/nsfw"), dict(raw("Lab/Gated"), gated=True),
                   dict(raw("Lab/Pickle"), siblings=[dict(rfilename="pytorch_model.bin")])]
        state = {"queue": {}}
        daily.remember(state, records, set(), known, pins, set())
        for n, item in enumerate(state["queue"].values()):
            item["sha"] = ("%040x" % n)
            r = next(r for r in records if r["id"] == item["id"])
            r["sha"] = item["sha"]
            item["record"] = daily.discover.normalize(r, "model", set())
        out = daily.classify_queue(state, known, pins, set(), {})
        self.assertEqual({e["repo"]: e["link_only"] for e in out["additions"]},
                         {"NewLab/Model": False, "Lab/Gated": True})
        self.assertEqual([e["previous"] for e in out["revisions"]], ["e" * 40])
        self.assertEqual({e["reason"] for e in out["review"]}, {"format", "content"})

    def test_failed_fetch_preserves_previous_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"state.json").write_text("{}")
            (p/"additions.jsonl").write_text("previous")
            with patch.object(daily, "refresh", side_effect=RuntimeError("network")):
                with self.assertRaises(RuntimeError):
                    daily.run(daily.argparse.Namespace(state_dir=p, pages=1, details=1))
            self.assertEqual((p/"state.json").read_text(), "{}")
            self.assertEqual((p/"additions.jsonl").read_text(), "previous")
            self.assertIn("error", json.loads((p/"status.json").read_text()))

    def test_reviewed_batch_cannot_overwrite_another_or_accept_a_stale_sha(self):
        import stage_daily_catalog as stage
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"status.json").write_text("{}")
            (p/"lock").touch()
            (p/"state.json").write_text("{}")
            row = dict(repo="NewLab/Model", pinned_commit="d"*40)
            key = row["repo"] + "@" + row["pinned_commit"]
            with patch.object(daily, "BATCH", p), patch.object(daily, "baseline", return_value=({}, {})), \
                    patch.object(daily, "classify_queue", return_value={"additions":[row]}):
                name = "daily-20261213"
                with self.assertRaises(ValueError):
                    stage.stage(p, name, [key+"e"], True)
                with self.assertRaises(ValueError):
                    stage.stage(p, "../daily-20261213", [key], True)
                stage.stage(p, name, [key])
                self.assertFalse((p/(name+".jsonl")).exists())
                stage.stage(p, name, [key], True)
                with self.assertRaises(FileExistsError):
                    stage.stage(p, name, [key], True)

    def test_weights_are_distinct_from_metadata_edits(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(daily, "ROOT", Path(tmp)):
            m = Path(tmp)/"manifests"
            m.mkdir()
            r = raw()
            f = r["siblings"][1]
            f["lfs"] = {"sha256": "b"*64}
            before = dict(upstream={"commit": "a"*40}, files=[
                dict(path=f["rfilename"], sha256="b"*64, lfs=True)])
            (m/"NewLab__Model.json").write_text(json.dumps(before))
            self.assertEqual(daily.weight_change(r, "a"*40), "same weight hashes")
            f["lfs"]["sha256"] = "c"*64
            self.assertEqual(daily.weight_change(r, "a"*40), "changed")
            self.assertEqual(daily.weight_change(r, "d"*40), "unknown")

    def test_exclusions_are_not_pending(self):
        self.assertFalse(daily.pending({"excluded": "content"}))
        self.assertFalse(daily.pending({"unavailable": True}))
        self.assertFalse(daily.pending({"record": {}}))
        self.assertTrue(daily.pending({"attempts": 1}))

    def test_expired_cursor_restarts_without_advancing_cutoff(self):
        from unittest.mock import Mock
        client = Mock()
        client.get.side_effect = [RuntimeError("HTTP 410 for expired cursor"), ([raw()], {})]
        found = []
        self.assertIsNone(daily.resume(client, daily.FEED + "?cursor=expired",
                                       daily.date("2026-12-01T00:00:00Z"), 1, found.extend))
        self.assertEqual(found, [raw()])

    def test_reader_skips_existing_pin_before_detail_request(self):
        state = {"queue": {}}
        daily.remember(state, [raw()], set(), {}, {"newlab/model": "a" * 40}, set())
        daily.hydrate(Fake(), state, set(), 10)
        self.assertEqual(state["queue"], {})

    def test_completed_scan_persists_report_and_watermark(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            args = daily.argparse.Namespace(state_dir=p, pages=1, details=1, since="2026-11-15T00:00:00Z")
            def snapshot(client, state, now, pages, details, journal=None):
                state.update(since=daily.stamp(now), cursor=None, queue={
                    "newlab/model": {"modified":"2026-12-10T00:00:00Z", "record": {}}})
                return dict(additions=[dict(repo="NewLab/Model", pinned_commit="a"*40, link_only=False)],
                            revisions=[], review=[])
            with patch.object(daily, "refresh", side_effect=snapshot):
                daily.run(args)
            self.assertIn("NewLab/Model", (p/"REVIEW.md").read_text())
            summary = daily.read(p/"status.json")
            self.assertEqual(summary["pending"], 0)
            self.assertEqual(summary["complete_through"], daily.read(p/"state.json")["since"])
