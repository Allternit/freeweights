"""Verify a restored release offline against an independent trusted registry checkpoint."""
import argparse
import hashlib
import json
from pathlib import Path
import re

import verify_ledger as ledger


def require(value, message):
    if not value:
        raise ValueError(message)


def check(root, trusted_key, checkpoint):
    folder = root / "ledger"
    require(re.fullmatch("[a-f0-9]{64}", checkpoint), "expected known registry head hash")
    events, error = ledger.check_chain(str(folder/"registry.jsonl"), str(folder/"registry-head.json"),
                                      str(trusted_key), "registry")
    require(not error, error)
    require(events[-1]["entry_hash"] == checkpoint, "wrong release checkpoint")
    snap, error = ledger.check_snapshot(str(folder/"snapshot.json"), events, str(trusted_key))
    require(not error, error)
    require(snap["seq"] == max(e["seq"] for e in events if e["type"] == "snapshot"), "stale snapshot")
    signed = dict(snap["entries"])
    rows = json.loads((root/"catalog/catalog.json").read_bytes())["models"]
    ids = [row["id"] for row in rows if row.get("manifest_url")]
    require(len(signed) == snap["count"] == len(ids) and set(ids) == set(signed), "catalog mismatch")
    files = root/"manifests"
    names = {rid.replace("/", "__")+".json" for rid in ids}
    require(len(names) == len(ids) and names == {p.name for p in files.glob("*.json")}, "unexpected manifest set")
    require({n+".minisig" for n in names} == {p.name for p in files.glob("*.json.minisig")}, "signature set mismatch")
    for rid in ids:
        path = files/(rid.replace("/", "__")+".json")
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == signed[rid] and json.loads(raw)["id"] == rid,
                "incorrect manifest " + rid)
        require(ledger.minisign_ok(str(path), str(trusted_key)) is None, "invalid manifest signature " + rid)
    return dict(seq=snap["seq"], signed=len(ids), catalog=len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--trusted-key", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.root, args.trusted_key, args.checkpoint)))
