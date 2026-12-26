"""Check a signed release against local Worker and website outputs. No writes or network."""
import argparse
import json
from pathlib import Path
import re

from publication_release import PUB, missing_policy, path_for, approval, check_catalog, check_manifest, digest, require, verify_ledger


def read(path):
    return json.loads(path.read_bytes())


def verify_bundle(root, pins, expected):
    require(pins and approval(pins) == expected, "receipt differs from reviewed batch")
    ids = {pin["id"] for pin in pins}
    require(len(ids) == len(pins), "duplicate reviewed ID")
    site = root / "site"
    dist = site / "dist"
    objects = site / "r2"
    ledger = root / "ledger"
    pub = PUB
    require(Path(pub).read_bytes() == (root/"spec/keys/freeweights-v0.pub").read_bytes(), "unexpected release key")
    require(not missing_policy(), "both takedown lists required")
    require((Path(pub).parents[2]/"policy/blocklist.json").read_bytes() ==
            (root/"policy/blocklist.json").read_bytes(), "release takedown policy differs")
    chain, error = verify_ledger.check_chain(str(ledger/"registry.jsonl"), str(ledger/"registry-head.json"), pub, "registry")
    require(not error, error)
    snapshot, error = verify_ledger.check_snapshot(str(ledger/"snapshot.json"), chain, pub)
    require(not error, error)
    require(snapshot["seq"] == max(e["seq"] for e in chain if e["type"] == "snapshot"), "stale registry")
    signed = dict(snapshot["entries"])
    require(len(signed) == snapshot["count"], "duplicate registry entry")
    for name in ("registry.jsonl", "registry-head.json", "registry-head.json.minisig", "snapshot.json", "snapshot.json.minisig"):
        require((ledger/name).read_bytes() == (dist/"ledger"/name).read_bytes(), "stale website ledger " + name)
    # Parse only serialized constants. Never execute generated Worker source.
    constants = {}
    with (root/"worker/src/data.generated.ts").open() as source:
        for line in source:
            match = re.match(r"export const (CATALOG_JSON|HOSTED)(?:: [^=]+)? = (.*);$", line)
            if match:
                constants[match[1]] = json.loads(match[2])
    catalog = json.loads(constants["CATALOG_JSON"])
    check_catalog(pins, catalog)
    hosted = constants["HOSTED"]
    require(set(hosted) == set(signed), "Worker and signed registry IDs disagree")
    search = dist / "data/search"
    hits = {}
    for part in read(search/"index.json")["shards"]:
        require(re.fullmatch(r"s[0-9]+\.json", part["f"]), "unexpected search shard")
        records = read(search/part["f"])
        require(len(records) == part["n"], "incomplete search shard")
        for entry in records:
            if entry[0] in ids:
                require(entry[0] not in hits, "duplicate search entry")
                hits[entry[0]] = entry[8]
    require(set(hits) == ids, "reviewed IDs missing from static search")
    for pin in pins:
        rid = pin["id"]
        path_for(rid)  # Validate the ID before joining distribution paths.
        require(hosted.get(rid) == pin["sha"], "stale Worker revision " + rid)
        file = objects / "manifests" / (rid + ".json")
        require(digest(file.read_bytes()) == signed[rid], "stale manifest " + rid)
        require(verify_ledger.minisign_ok(str(file), pub) is None, "invalid signature " + rid)
        manifest = read(file)
        check_manifest(pin, manifest)
        cards = read(dist/"data/catalog"/f"p{int(hits[rid])}.json")
        matches = [c for c in cards if c["id"] == rid]
        require(len(matches) == 1, "wrong search card " + rid)
        card = matches[0]
        url = f"/{pin['section']}/{rid}/"
        require(card["url"] == url and card["commit"] == pin["sha"] and card["sig"]
                and card["files"] == len(manifest["files"]), "stale card " + rid)
        html = (objects/url.strip("/")/"index.html").read_text()
        require(rid in html and pin["sha"] in html, "stale detail page " + rid)
    return dict(reviewed=len(ids), catalog=len(catalog["models"]), signed=len(signed), registry_seq=snapshot["seq"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("digest")
    args = parser.parse_args()
    print(json.dumps(verify_bundle(args.root.resolve(), read(args.receipt), args.digest)))
