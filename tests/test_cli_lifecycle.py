import io
import json
import tempfile
from pathlib import Path
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch
from freeweights_cli import cli


def listing(name="demo", supported=True):
    rows = [{"name": "owner/" + name, "type": "dataset", "id": "rp_A", "status": "live"}] if name else []
    return {"repos": rows, "supports_expected_repo_id": supported}


class Lifecycle(unittest.TestCase):
    def invoke(self, argv, replies):
        with patch.object(cli, "read_token", return_value="fixture-secret"), \
                patch.object(cli, "call_json", side_effect=replies) as request, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli.main(["repo", *argv])
            self.assertNotIn("fixture-secret", out.getvalue() + err.getvalue())
            return code, request.call_args_list, out.getvalue()

    def test_scoped_login_preserves_prior_key(self):
        with tempfile.TemporaryDirectory() as root, patch.object(cli, "TOKEN_PATH", root + "/token"), \
                patch.object(cli, "call_json") as api, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cli.write_token("alt_prior")
            api.return_value = {"allternit": {"scopes": ["freeweights.read"]}}
            args = ["login", "--require-write", "--token", "alt_fixture"]
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(Path(cli.TOKEN_PATH).read_text().strip(), "alt_prior")
            api.return_value = {"allternit": {"scopes": ["freeweights.write"]}}
            self.assertEqual(cli.main(args), 0)
            self.assertEqual(Path(cli.TOKEN_PATH).read_text().strip(), "alt_fixture")
            self.assertEqual(Path(cli.TOKEN_PATH).stat().st_mode & 0o777, 0o600)

    def test_readiness_never_writes(self):
        limits = {"open": True, "site": {"full": False}, "scanning_delayed": False,
                  "limits": {"repos_per_user": 2, "user_cap_bytes": 6}}
        user = {"allternit": {"scopes": ["freeweights.write"]}}
        account = {"status": "active", "rules_accepted_at": "2026-01-01",
                   "usage": {"repos": 1, "public_bytes": 1, "private_bytes": 2, "quarantine_bytes": 2}}
        replies = [limits, {"ok": True}, user, account, listing()]
        code, calls, output = self.invoke(["check"], replies)
        self.assertTrue(json.loads(output)["checks_passed"])
        self.assertEqual(code, 0)
        self.assertTrue(all(c.args[0] == "GET" for c in calls))
        account["usage"]["quarantine_bytes"] += 1
        self.assertEqual(self.invoke(["check"], replies)[0], 1)
        self.assertEqual(self.invoke(["check"], [limits, {"ok": True}, cli.ApiError(403, "fixture-secret")])[0], 1)

    def test_rename_and_delete_verify_identity(self):
        code, calls, _ = self.invoke(["rename", "owner/demo", "after", "--id", "rp_A"],
                                     [listing(), {}, listing("after")])
        self.assertEqual(code, 0)
        self.assertEqual(calls[1].args[3], {"fromRepo": "owner/demo", "toRepo": "owner/after",
                                           "expectedRepoId": "rp_A", "type": "dataset"})
        args = ["delete", "owner/demo", "--id", "rp_A"]
        receipt = {"deletedRepoId": "rp_A"}
        self.assertEqual(self.invoke(args, [listing(), receipt, listing(None)])[0], 0)
        self.assertEqual(self.invoke(args, [listing(), {}, listing(None)])[0], 1)
        self.assertEqual(self.invoke(args, [listing(), receipt, listing()])[0], 1)

    def test_unsupported_or_replaced_repo_never_mutates(self):
        for before in [listing(supported=False), listing("other"), listing(None)]:
            code, calls, _ = self.invoke(["delete", "owner/demo", "--id", "rp_A"], [before])
            self.assertEqual(code, 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].args[0], "GET")
