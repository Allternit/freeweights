"""fw --mirror: mirrors come before the manifest's own sources, pinned commit before main."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from freeweights_cli import cli


class MirrorOrder(unittest.TestCase):
    def tearDown(self):
        cli.MIRRORS.clear()

    def test_mirror_first_commit_then_main(self):
        cli.MIRRORS.extend(["https://hub.example"])
        m = {"id": "org/model", "upstream": {"commit": "a" * 40},
             "sources": [{"type": "source", "priority": 2, "url": "https://huggingface.co/org/model/resolve/x/"},
                         {"type": "hosted", "priority": 1, "url": "https://freeweights.example/org/model/resolve/x/"}]}
        urls = [s["url"] for s in cli.sources_of(m)]
        self.assertEqual(urls[:2], ["https://hub.example/org/model/resolve/" + "a" * 40 + "/",
                                    "https://hub.example/org/model/resolve/main/"])
        self.assertEqual(urls[2:], ["https://freeweights.example/org/model/resolve/x/",
                                    "https://huggingface.co/org/model/resolve/x/"])

    def test_dataset_namespace(self):
        cli.MIRRORS.append("https://hub.example")
        m = dict(id="org/data", section="alt.freeweights.datasets", sources=[])
        self.assertEqual(cli.sources_of(m)[0]["url"], "https://hub.example/datasets/org/data/resolve/main/")

    def test_no_mirror_keeps_manifest_order(self):
        m = {"id": "o/m", "sources": [{"priority": 2, "url": "b/"}, {"priority": 1, "url": "a/"}]}
        self.assertEqual([s["url"] for s in cli.sources_of(m)], ["a/", "b/"])


class HubMetadata(unittest.TestCase):
    def test_direct_dataset(self):
        from unittest.mock import patch
        manifest = dict(id="lab/data", section="alt.freeweights.datasets", upstream=dict(commit="a"*40),
                        files=[dict(path="part one", size=5, sha256="b"*64)])
        with patch.object(cli.urllib.request, "build_opener") as build:
            opener = build.return_value
            response = opener.open.return_value.__enter__.return_value
            response.status = 200
            response.headers = {"x-repo-commit":"a"*40, "content-length":"5", "etag":'"'+"b"*64+'"'}
            cli.check_mirror(manifest, "https://hub.example", "part one")
            req = opener.open.call_args.args[0]
            self.assertEqual(req.get_method(), "HEAD")
            self.assertEqual(req.full_url, "https://hub.example/datasets/lab/data/resolve/"+"a"*40+"/part%20one")
            self.assertFalse(req.has_header("Authorization"))
            response.headers["etag"] = "invalid"
            with self.assertRaises(ValueError):
                cli.check_mirror(manifest, "https://hub.example", "part one")
            for url in ["http://hub.example", "https://user@hub.example", "https://hub.example?token=x"]:
                with self.assertRaises(ValueError):
                    cli.check_mirror(manifest, url, "part one")

    def test_interrupted_unknown_length_keeps_prefix(self):
        from unittest.mock import patch
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli.urllib.request, "urlopen") as fetch:
            response = fetch.return_value.__enter__.return_value
            response.status, response.headers = 200, {}
            response.read.side_effect = [b"ab", b""]
            part = Path(tmp) / "weights.part"
            with self.assertRaises(OSError):
                cli.download("https://hub.example/file", part, 4)
            self.assertEqual(part.read_bytes(), b"ab")
            response.status, response.headers = 206, {"Content-Range": "bytes 2-3/4"}
            response.read.side_effect = [b"cd", b""]
            cli.download("https://hub.example/file", part, 4)
            self.assertEqual(part.read_bytes(), b"abcd")


if __name__ == "__main__":
    unittest.main()
