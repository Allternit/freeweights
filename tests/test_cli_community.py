import unittest
from unittest.mock import patch
from freeweights_cli import cli


class Community(unittest.TestCase):
    def invoke(self, *args):
        with patch.object(cli, "need_token", return_value="fixture") as token, \
             patch.object(cli, "call_json", return_value=[]) as request:
            rc = cli.main(["community", *args])
            return rc, request.call_args, token.called

    def test_public_requests_are_anonymous(self):
        for argv, path in [
            (["overview", "sample"], "/api/users/sample/overview"),
            (["members", "sample"], "/api/organizations/sample/members"),
            (["likers", "org/data", "--dataset", "--offset", "100"], "/api/datasets/org/data/likers?offset=100"),
        ]:
            rc, request, token = self.invoke(*argv)
            self.assertEqual(rc, 0)
            self.assertFalse(token)
            self.assertEqual(request.args, ("GET", path, None, None))

    def test_explicit_writes(self):
        rc, request, token = self.invoke("unfollow", "--org", "sample")
        self.assertEqual(rc, 0)
        self.assertTrue(token)
        self.assertEqual(request.args, ("DELETE", "/api/fw/v1/follows", "fixture",
                                        {"target": {"type": "org", "name": "sample"}}))
        self.assertEqual(self.invoke("like", "org/data")[1].args, ("POST", "/api/models/org/data/like", "fixture", None))

    def test_invalid_requests_do_not_read_credentials(self):
        for argv in [("like", "org/.."), ("follow", "../name"), ("follow", "sample", "--offset", "1")]:
            self.assertEqual(self.invoke(*argv), (1, None, False))
