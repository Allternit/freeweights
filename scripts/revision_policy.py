"""Print an additive policy update only after checking one live signed replacement."""
import argparse
import contextlib
import json
from pathlib import Path
import re
import sys

from check_publication_bundle import verify_bundle
import release_revision as revision
from publication_release import daily, digest, require

release = revision.release


def statements(pin, previous_set):
    rid = pin["id"].lower()
    fingerprint = pin["fingerprint"]
    require(daily.ID.fullmatch(rid) and ".." not in rid and daily.SHA.fullmatch(pin["sha"])
            and all(re.fullmatch("[a-f0-9]{64}", value) for value in (fingerprint, previous_set)),
            "invalid policy inputs")
    # Keep the previous set protected. Never remove an observation, hold or publisher grant.
    required = ["listed:" + rid, "id:" + digest(rid.encode()), "set:" + previous_set]
    keys = ",".join("'" + k + "'" for k in required)
    return (f"INSERT OR IGNORE INTO publication_policy(key) SELECT 'set:{fingerprint}' "
            f"WHERE (SELECT count(*) FROM publication_policy WHERE key IN ({keys}))=3;\n"
            f"SELECT count(*) AS expected_four_keys FROM publication_policy "
            f"WHERE key IN ({keys},'set:{fingerprint}');\n" if previous_set != fingerprint
            else f"SELECT count(*) AS expected_three_keys FROM publication_policy WHERE key IN ({keys});\n")


def check_previous(root, pin, bundle):
    ledger = root / "ledger"
    require(digest((ledger / "registry-head.json").read_bytes()) == bundle["registry"], "wrong previous head")
    events, error = release.verify_ledger.check_chain(str(ledger/"registry.jsonl"),
                                                     str(ledger/"registry-head.json"), release.PUB, "registry")
    require(not error and events, error or "empty registry")
    previous, error = release.verify_ledger.check_snapshot(str(ledger/"snapshot.json"), events, release.PUB)
    require(not error, error)
    require(previous["seq"] == release.registry_chain.last_of(events, "snapshot")["seq"], "stale prior snapshot")
    current = release.registry_chain.read_chain()
    require(current[:-1] == events and current[-1]["type"] == "snapshot", "expected one new snapshot")
    rid = pin["id"]
    before = dict(previous["entries"])
    require(len(before) == len(previous["entries"]) == previous["count"], "invalid prior snapshot")
    path = release.path_for(rid)
    revision.check_listing(before, release.snapshot().items(), rid, digest(path.read_bytes()))
    data = (root / "manifests" / path.name).read_bytes()
    require(digest(data) == before[rid], "prior manifest mismatch")
    old = json.loads(data)
    require(old["id"] == rid and old["upstream"]["commit"] == bundle["previous"], "wrong prior commit")
    hashes = sorted(daily.formats.weight_sha_set(old["files"]))
    require(hashes and not daily.blocklist.match(rid, [f["sha256"] for f in old["files"]]), "prior hold")
    return hashes


def prepare(args):
    data = revision.PENDING.read_bytes()
    require(digest(data) == args.signing_digest, "revision approval mismatch")
    bundle = json.loads(data)
    pin = bundle["pin"]
    require(bundle["purpose"] == "freeweights-revision-v1" and
            daily.read(revision.PENDING.parent/"pins.json") == [pin], "wrong revision receipt")
    require(not release.missing_policy(), "both policies required")
    verify_bundle(revision.ROOT, [pin], args.receipt_digest)
    path = release.path_for(pin["id"])
    require(path.read_bytes() == revision.build.mm.canonical(bundle["manifest"]).encode(),
            "released manifest differs from approval")
    prior = check_previous(args.previous, pin, bundle)
    with contextlib.redirect_stdout(sys.stderr):
        release.verify([pin], live=True)
    release.current_heads([pin], daily.discover.Client())
    previous_set = digest(",".join(prior).encode())
    revision.review.check_holds(args.cloud_journal, pin["id"], prior, previous_set)
    revision.review.check_holds(args.cloud_journal, pin["id"],
        sorted(daily.formats.weight_sha_set(bundle["manifest"]["files"])), pin["fingerprint"])
    release.check_live_baseline()
    return statements(pin, previous_set)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous", type=Path, help="verified previous release root")
    p.add_argument("signing_digest")
    p.add_argument("receipt_digest")
    p.add_argument("--cloud-journal", required=True)
    print(prepare(p.parse_args()), end="")
