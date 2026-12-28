"""Owner downloads use a separate request and publish only verified bytes."""
import hashlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from freeweights_cli import cli


class PrivateFiles(unittest.TestCase):
    def fetch(self, directory, content=b"ok", commit="a"*40):
        path = Path(directory) / "out"
        args = SimpleNamespace(repo_id="rp_A", path="README.md", output=str(path))
        entry = dict(path=args.path, size=2, sha256=hashlib.sha256(b"ok").hexdigest())
        head = dict(id=args.repo_id, commit="a"*40, files=[entry])
        link = dict(entry, commit=commit, href="https://test.r2.cloudflarestorage.com/private?signature=fixture")
        response = io.BytesIO(content)
        response.status = 200
        response.headers = {}
        with patch.object(cli, "need_token", return_value="fixture"), \
             patch.object(cli, "call_json", side_effect=[head, link]), \
             patch.object(cli.urllib.request, "urlopen", return_value=response) as storage, \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            result = cli.cmd_private_files(args)
            self.assertNotIn("signature", err.getvalue())
            if storage.called:
                self.assertFalse(storage.call_args.args[0].has_header("Authorization"))
            return result, storage.called

    def test_owner_download_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.fetch(folder), (0, True))
            self.assertEqual(self.fetch(folder), (1, False))
            path = Path(folder) / "out"
            self.assertEqual(path.read_bytes(), b"ok")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_changed_head_and_wrong_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.fetch(folder, commit="b"*40), (1, False))
            self.assertEqual(self.fetch(folder, content=b"no"), (1, True))
            self.assertEqual(list(Path(folder).iterdir()), [])
