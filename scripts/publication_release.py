"""Release-runner checks for publisher additions. Preview is metadata-only."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlencode

import daily_catalog as daily
import make_manifest as manifest
import promote_publications as publisher
import registry_chain
import verify_ledger

ROOT = daily.ROOT
SITE = "https://freeweights.allternit.com"
PUB = str(ROOT / "spec/keys/freeweights-v0.pub")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot():
    paths = registry_chain.paths()
    events, error = verify_ledger.check_chain(paths["chain"], paths["head"], PUB, "registry")
    require(error is None, error)
    snap, error = verify_ledger.check_snapshot(paths["snap"], events, PUB)
    require(error is None, error)
    require(registry_chain.last_of(events, "snapshot")["seq"] == snap["seq"], "stale snapshot")
    require(len(dict(snap["entries"])) == snap["count"], "duplicate snapshot ID")
    return dict(snap["entries"])


def check_live_baseline(root=ROOT):
    """Never fork a registry when a deployed release is ahead of the source branch."""
    head = root / "ledger/registry-head.json"
    public_key = root / "spec/keys/freeweights-v0.pub"
    require(verify_ledger.minisign_ok(str(head), str(public_key)) is None,
            "invalid local registry head signature")
    for name in ("registry-head.json", "registry-head.json.minisig"):
        require(verify_ledger.fetch(f"{SITE}/ledger/{name}") == (root / "ledger" / name).read_bytes(),
                "published registry differs from checkout; use the verified live release baseline")


def receipt(rows, links):
    # Ignore moving metrics and audit time. Bind the review to every release decision.
    by_id = {link["id"]: link for link in links}
    pins = []
    for row in rows:
        rid = row["repo"]
        link = by_id[rid]
        require(row["pinned_commit"] == link["sha"] and row["license_id"].lower() == link["license"]
                and row["pipeline_tag"] == link["task"], "source changed: " + rid)
        pins.append(dict(id=rid, sha=link["sha"], license=link["license"], task=link["task"],
                         fingerprint=link["fingerprint"], section=row["section"]))
    return sorted(pins, key=lambda x: x["id"])


def approval(pins):
    return digest(json.dumps(pins, sort_keys=True, separators=(",", ":")).encode())


def check_manifest(pin, model):
    rid = pin["id"]
    upstream = model["upstream"]
    require(model["id"] == upstream["repo"] == rid and upstream["host"] == "huggingface.co"
            and upstream["commit"] == pin["sha"], "unexpected upstream: " + rid)
    require(model["section"] == pin["section"] and model["license"]["id"].lower() == pin["license"]
            and model["license"]["redistribution"] == "yes", "manifest policy changed: " + rid)
    files = model["files"]
    weights = [f for f in files if f["path"].lower().endswith(daily.formats.WEIGHT_EXT + daily.formats.PICKLE_EXT)]
    require(weights and all(f["lfs"] and f["path"].lower().endswith(".safetensors") for f in weights),
            "unexpected weight format: " + rid)
    hashes = sorted({f["sha256"] for f in weights})
    require(digest(",".join(hashes).encode()) == pin["fingerprint"], "weight mismatch: " + rid)
    require(not daily.blocklist.match(rid, [f["sha256"] for f in files]), "takedown")


def check_catalog(pins, catalog):
    rows = {row["id"]: row for row in catalog["models"]}
    for pin in pins:
        rid = pin["id"]
        row = rows.get(rid)
        require(row and row.get("manifest_url") == f"{SITE}/manifests/{rid}.json"
                and row["kind"] == "model" and row["section"] == pin["section"]
                and row["license_id"].lower() == pin["license"] and row["redistribution"] == "yes"
                and pin["task"] in row["tasks"], "missing or incompatible catalog row: " + rid)


def path_for(rid):
    require(daily.ID.fullmatch(rid) and ".." not in rid, "invalid ID")
    return ROOT / "manifests" / (rid.replace("/", "__") + ".json")


def verify(pins, live=False):
    signed = snapshot()
    check_catalog(pins, daily.read(daily.CAT / "catalog.json"))
    if live:
        check_catalog(pins, json.loads(verify_ledger.fetch(SITE + "/api/catalog")))
    for pin in pins:
        rid = pin["id"]
        path = path_for(rid)
        data = path.read_bytes()
        require(signed.get(rid) == digest(data), "manifest outside signed snapshot: " + rid)
        require(verify_ledger.minisign_ok(str(path), PUB) is None, "invalid signature: " + rid)
        check_manifest(pin, json.loads(data))
        if live:
            query = urlencode({"search": rid, "limit": 100, "sort": "rank"})
            hits = json.loads(verify_ledger.fetch(SITE + "/api/models?" + query))
            require(any(hit["id"] == rid and hit.get("sha") == pin["sha"] for hit in hits),
                    "absent or stale in search: " + rid)
            url = f"{SITE}/manifests/{rid}.json"
            require(verify_ledger.fetch(url) == data and
                    verify_ledger.fetch(url + ".minisig") == Path(str(path) + ".minisig").read_bytes(),
                    "published manifest or signature differs: " + rid)
    print("Verified", len(pins), "pins", "including live search" if live else "locally")


def check_delta(before, after, pins):
    additions = {p["id"] for p in pins}
    require(len(additions) == len(pins) and not additions.intersection(before),
            "only unique new IDs can be promoted")
    require(set(after) == set(before) | additions and all(after[k] == v for k, v in before.items()),
            "release changed an unrelated entry")


def missing_policy():
    missing = []
    public = Path(daily.blocklist.PATH)
    private = Path(daily.blocklist.private_path())
    require(public.resolve() != private.resolve(), "distinct takedown lists required")
    for label, path in (("public", public), ("private", private)):
        if not path.is_file():
            missing.append(label)
            continue
        data = daily.read(path)
        require(isinstance(data.get("entries"), list) and data.get("schema_version") == 0,
                "invalid " + label + " takedown list")
    return missing


def current_heads(pins, client):
    """Pinned metadata remains readable after a publisher moves its default branch."""
    for pin in pins:
        rid = pin["id"]
        raw, _ = client.get(f"{daily.FEED}/{rid}?blobs=true")
        require(raw.get("id") == rid and raw.get("sha") == pin["sha"]
                and raw.get("private") is False and raw.get("gated") is False and not raw.get("disabled")
                and raw.get("pipeline_tag") == pin["task"]
                and (raw.get("cardData") or {}).get("license") == pin["license"]
                and publisher.matches(raw, pin)
                and not daily.blocklist.match(rid, daily.discover.weight_hashes(raw)),
                "publisher head changed or unavailable: " + rid)


def fresh(pins, wrangler):
    publisher.health(wrangler)
    current = {link["id"]: link for link in publisher.active(wrangler)}
    for pin in pins:
        link = current.get(pin["id"])
        require(link and all(link[k] == pin[k] for k in ("sha", "license", "task", "fingerprint")),
                "publisher hold, expiry or revision change: " + pin["id"])


def run(*cmd):
    subprocess.run(cmd, cwd=ROOT, check=True)


def release(args, rows, pins):
    # Never operate on the developer's normal checkout. Require a clean, disposable release tree.
    require(not missing_policy(), "both takedown lists required for signing")
    require(args.key and args.key.is_file(), "explicit release key required")
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT), "dirty release tree")
    require(not (ROOT / "work/build-cache").exists() and not (ROOT / ".pending").exists(),
            "use a fresh release checkout without cached or pending outputs")
    check_live_baseline()
    old = snapshot()
    require(sorted(old.items()) == registry_chain.listing_from_dir(), "unexpected baseline manifests")
    baseline = daily.read(daily.CAT / "catalog.json")["models"]
    require({r["id"] for r in baseline if r.get("manifest_url")} == set(old),
            "baseline catalog and registry disagree")
    ids = [p["id"] for p in pins]
    require(not set(ids).intersection(r["id"] for r in baseline), "not an addition")
    require(len({str(path_for(i)).lower() for i in ids}) == len(ids)
            and all(not path_for(i).exists() and not Path(str(path_for(i)) + ".minisig").exists() for i in ids),
            "manifest filename collision")
    fresh(pins, args.cloud_journal)
    fingerprints = {p["id"]: p["fingerprint"] for p in pins}
    with (daily.BATCH / (args.name + ".jsonl")).open("x") as batch:
        for row in rows:
            batch.write(json.dumps(dict(row, publisher_fingerprint=fingerprints[row["repo"]]), sort_keys=True) + "\n")
    # Populate only the approved new cache entries. No signing during either build pass.
    run(sys.executable, "scripts/build_catalog.py", "--prefetch-only", "--no-sign", "--only", *ids)
    run(sys.executable, "scripts/build_catalog.py", "--offline", "--no-sign",
        "--append-publications", "--only", *ids)
    catalog = daily.read(daily.CAT / "catalog.json")
    check_catalog(pins, catalog)
    check_delta({r["id"]: r for r in baseline}, {r["id"]: r for r in catalog["models"]}, pins)
    listing = registry_chain.listing_from_dir()
    require(len(dict(listing)) == len(listing), "duplicate manifest ID")
    check_delta(old, dict(listing), pins)
    current_heads(pins, daily.discover.Client())
    fresh(pins, args.cloud_journal)
    check_live_baseline()
    require(not missing_policy(), "takedown list disappeared before signing")
    for pin in pins:
        check_manifest(pin, daily.read(path_for(pin["id"])))
    for pin in pins:
        path = str(path_for(pin["id"]))
        manifest.sign(path, pin["id"], pin["sha"], str(args.key))
        require(verify_ledger.minisign_ok(path, PUB) is None, "unexpected signing key")
    registry_chain.snapshot(key=str(args.key))
    verify(pins)
    run("node", "scripts/build_device_overlay.mjs")
    fresh(pins, args.cloud_journal)
    print("Local release prepared. Publication requires separate approval.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="check a reviewed JSON receipt against the signed release")
    parser.add_argument("--live", action="store_true", help="also check public catalog, search and signature bytes")
    parser.add_argument("name", nargs="?", help="daily-YYYYMMDD or daily-YYYYMMDD-N")
    parser.add_argument("--cloud-journal", metavar="WRANGLER")
    parser.add_argument("--approve", help="reviewed pin digest, authorizes local build and signing")
    parser.add_argument("--key", type=Path)
    args = parser.parse_args()
    if args.verify:
        require(not (args.approve or args.key or args.name), "verification is read-only")
        pins = daily.read(args.verify)
        require(isinstance(pins, list) and pins, "expected a nonempty receipt")
        verify(pins, args.live)
        return
    require(args.name and args.cloud_journal and not args.live, "supply batch name and --cloud-journal")
    require(re.fullmatch(r"daily-[0-9]{8}(-[0-9]+)?", args.name), "invalid batch name")
    with (daily.BATCH / "batch1-waves.json").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        links = publisher.active(args.cloud_journal)
        rows = publisher.select(links, daily.discover.Client(), args.name)
        pins = receipt(rows, links)
        if not pins and not args.approve:
            print("[]")
            return
        require(pins, "approved selection no longer available")
        print(json.dumps(pins, indent=2))
        missing = missing_policy()
        if missing:
            print("Provisional preview only. Missing takedown policy:", *missing, file=sys.stderr)
        else:
            check_live_baseline()
            current_heads(pins, daily.discover.Client())
            fresh(pins, args.cloud_journal)
            print("Review digest:", approval(pins), file=sys.stderr)
        if args.approve:
            require(args.approve == approval(pins), "reviewed selection has changed")
            release(args, rows, pins)


if __name__ == "__main__":
    main()
