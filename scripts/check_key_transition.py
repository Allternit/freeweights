"""Offline preflight for a planned two-signature key transition. Never imports or signs keys."""
import argparse
import base64
import json
from pathlib import Path
import subprocess
import tempfile


def public(path):
    lines = path.read_text().splitlines()
    if len(lines) != 2 or not lines[0].startswith("untrusted comment:"):
        raise ValueError("expected a minisign public key")
    raw = base64.b64decode(lines[1], validate=True)
    if len(raw) != 42 or raw[:2] != b"Ed":
        raise ValueError("invalid minisign public key")
    return raw


def verify(path, current, successor, sequence):
    old, new = public(current), public(successor)
    if old[2:10] == new[2:10] or old[10:] == new[10:]:
        raise ValueError("expected a distinct successor key")
    data = path.read_bytes()
    if len(data) > 16384:
        raise ValueError("oversized transition")
    doc = json.loads(data)
    if data != (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode():
        raise ValueError("noncanonical transition")
    if not isinstance(doc, dict) or set(doc) != {"sequence","previous","next","starts","retires"}:
        raise ValueError("unexpected transition fields")
    if any(type(doc[k]) is not int or doc[k] < 0 for k in ("sequence","starts","retires")):
        raise ValueError("invalid sequence or time")
    if doc["sequence"] != sequence or sequence < 1 or doc["retires"] - doc["starts"] != 90*86400:
        raise ValueError("wrong transition sequence or overlap")
    if doc["previous"] != base64.b64encode(old).decode() or doc["next"] != base64.b64encode(new).decode():
        raise ValueError("transition key mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp)/"keys.json"
        copy.write_bytes(data)
        for label in ("previous", "next"):
            subprocess.run(["minisign","-V","-q","-m",str(copy),"-P",doc[label],
                            "-x",str(path)+"."+label+".minisig"], check=True)
    return doc["sequence"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("document", type=Path)
    p.add_argument("--current", type=Path, required=True)
    p.add_argument("--successor", type=Path, required=True)
    p.add_argument("--sequence", type=int, required=True)
    args = p.parse_args()
    print("Verified transition", verify(args.document, args.current, args.successor, args.sequence))
