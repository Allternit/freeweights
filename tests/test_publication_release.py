"""Exercise the release path in an isolated synthetic repository with no network."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publication_release as release
from build_catalog import append_publications


class Release(unittest.TestCase):
    def test_no_changes_to_prior_entries(self):
        original = {"A/B": "signed"}
        pins = [{"id": "C/D"}]
        release.check_delta(original, dict(original, **{"C/D": "new"}), pins)
        for changed in [{"A/B": "other", "C/D": "new"}, {"C/D": "new"}, original]:
            with self.assertRaises(ValueError):
                release.check_delta(original, changed, pins)

    def test_additions_preserve_rows_and_reject_collisions(self):
        cat = {"sections": [{"id": "text", "count": 1}], "models": [{"id": "Lab/A__B", "kind":"model", "section":"text"}]}
        row = dict(id="Lab/New", section="text", kind="model", manifest_url="url",
                   license_class="permissive", redistribution="yes", relation={"type": "base"})
        before = copy.deepcopy(cat)
        result = append_publications(cat, [row], [row["id"]])
        self.assertEqual(cat, before)
        self.assertEqual(result["sections"][0]["count"], 2)
        for patch in [dict(id="lab/A__B"), dict(id="Lab__A/B"), dict(requires_terms=True),
                      dict(license_class="gated"), dict(base_model="Some/Parent")]:
            bad = dict(row, **patch)
            with self.assertRaises(ValueError):
                append_publications(cat, [bad], [bad["id"]])

    def test_disposable_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.exercise(Path(tmp))

    def test_hold_between_assembly_and_signing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.exercise(Path(tmp), hold=True)

    def exercise(self, tmp, hold=False):
        repo = tmp / "fixture"
        for directory in ("scripts", "spec", "policy"):
            shutil.copytree(ROOT / directory, repo / directory, ignore=shutil.ignore_patterns("__pycache__"))
        for directory in ("catalog/rows", "catalog/overlay", "catalog/_review", "catalog/_audit/batches",
                          "ledger", "manifests"):
            (repo / directory).mkdir(parents=True)
        def put(rel, data):
            (repo / rel).write_text(json.dumps(data))
        sections = json.loads((repo / "spec/catalog-schema.json").read_text())["x-sections"]
        put("catalog/catalog.json", {"models": [], "sections": [dict(s, count=0) for s in sections]})
        put("catalog/watchlist.json", {"labs": ["ExampleLab"]})
        put("catalog/_audit/batches/batch1-waves.json", {"family_sections": {}})
        (repo / "catalog/_audit/licenses.csv").write_text("repo,pinned_commit\n")
        for name in ("_review/content-decisions", "overlay/history", "overlay/device-recommended.src",
                     "overlay/device-stream.src"):
            put("catalog/" + name + ".json", {})
        key = tmp / "fixture.key"
        pub = repo / "spec/keys/freeweights-v0.pub"
        pub.unlink()
        env = dict(PATH=os.environ["PATH"], HOME=str(tmp), PYTHONPATH=str(tmp) + os.pathsep + str(repo / "scripts"),
                   PYTHONDONTWRITEBYTECODE="1", FREEWEIGHTS_PRIVATE_BLOCKLIST=str(tmp / "empty.json"))
        (tmp / "empty.json").write_text('{"schema_version":0,"entries":[]}')
        def invoke(*cmd, fail=False):
            proc = subprocess.run(cmd, env=env, cwd=repo, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode != 0, fail, proc.stdout + proc.stderr)
            return proc.stdout + proc.stderr if fail else proc.stdout
        invoke("minisign", "-G", "-W", "-p", pub, "-s", key)
        invoke(sys.executable, "scripts/registry_chain.py", "snapshot", "--key", key)
        # The fixture needs a real clean baseline. All Git operations stay under TemporaryDirectory.
        invoke("git", "init", "-q")
        invoke("git", "add", ".")
        invoke("git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
               "commit", "-q", "-m", "synthetic baseline")
        sha = "a" * 40
        rid = "ExampleLab/Model"
        details = dict(id=rid, sha=sha, createdAt="2026-01-01T00:00:00Z", lastModified="2026-12-10T00:00:00Z",
                       downloads=20000, likes=120, private=False, gated=False, pipeline_tag="text-generation",
                       tags=["license:apache-2.0"], cardData={"license":"apache-2.0"},
                       siblings=[dict(rfilename="README.md", size=2000),
                                 dict(rfilename="model.safetensors", size=5000, lfs={"sha256":"b"*64,"size":5000})])
        (tmp / "metadata.json").write_text(json.dumps(details))
        # Fixture HTTP transport supplies every response locally and forbids unexpected requests.
        (tmp / "sitecustomize.py").write_text("""
import io, pathlib, urllib.request, sys
def no_network(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError('unexpected network')
sys.addaudithook(no_network)
def local(req, **kwargs):
    url = req.full_url
    if '/api/models/ExampleLab/Model/revision/' in url or url.endswith('/api/models/ExampleLab/Model?blobs=true'):
        data = pathlib.Path(__file__).with_name('metadata.json').read_bytes()
    elif url.endswith(('/ledger/registry-head.json', '/ledger/registry-head.json.minisig')):
        data = (pathlib.Path('ledger') / url.rsplit('/', 1)[1]).read_bytes()
    elif url.endswith('/README.md'):
        data = b'x'*2000
    elif url.endswith('/model.safetensors') and req.has_header('Range'):
        data = (48).to_bytes(8,'little') + b'{' + b' '*55
    else:
        raise AssertionError(url)
    r = io.BytesIO(data)
    r.status, r.getheaders = 200, lambda: []
    return r
urllib.request.urlopen = local
""")
        link = dict(id=rid, sha=sha, task="text-generation", modified=1000, license="apache-2.0",
                    fingerprint=hashlib.sha256(("b"*64).encode()).hexdigest())
        reader = tmp / "journal"
        reader.write_text("""#!/bin/sh
case "$*" in
  *last_tick*) echo '[{"success":true,"results":[{"ready":1,"lag":0,"last_tick":'$(date +%s)'000}]}]'; exit 0 ;;
esac
""" + "echo '" + json.dumps([dict(success=True, results=[link])]) + "'\n")
        reader.chmod(0o700)
        cmd = [sys.executable, "scripts/publication_release.py", "daily-20261215", "--cloud-journal", str(reader)]
        pins = json.loads(invoke(*cmd))
        self.assertEqual([r["id"] for r in pins], [rid])
        self.assertIn("selection has changed", invoke(*cmd, "--approve", "0"*64, "--key", key, fail=True))
        self.assertEqual(invoke("git", "status", "--porcelain"), "")
        if hold:
            # The D1 link read follows assembly, immediately before signing.
            reader.write_text(reader.read_text().replace("#!/bin/sh\n", """#!/bin/sh
if test -f manifests/ExampleLab__Model.json && echo "$*" | grep -q publication_links; then
    echo '[{"success":true,"results":[]}]'
    exit 0
fi
"""))
            before = (repo / "ledger/registry.jsonl").read_bytes()
            result = invoke(*cmd, "--approve", release.approval(pins), "--key", key, fail=True)
            self.assertIn("publisher hold", result)
            self.assertFalse((repo / "manifests/ExampleLab__Model.json.minisig").exists())
            self.assertEqual(before, (repo / "ledger/registry.jsonl").read_bytes())
            return
        invoke(*cmd, "--approve", release.approval(pins), "--key", key)
        receipt = tmp / "receipt.json"
        receipt.write_text(json.dumps(pins))
        verify = [sys.executable, "scripts/publication_release.py", "--verify", str(receipt)]
        self.assertIn("Verified 1", invoke(*verify))
        self.assertTrue((repo / "catalog/overlay/device.json").exists())
        pins[0]["fingerprint"] = "f"*64
        receipt.write_text(json.dumps(pins))
        self.assertIn("weight mismatch", invoke(*verify, fail=True))
        signature = repo / "manifests/ExampleLab__Model.json.minisig"
        signature.write_text("broken")
        self.assertIn("invalid signature", invoke(*verify, fail=True))
