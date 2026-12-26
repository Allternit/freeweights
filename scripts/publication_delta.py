"""Prepare private D1 policy additions for a verified signed batch. Never writes to D1."""
import argparse
from pathlib import Path

from check_publication_bundle import read, verify_bundle
from publication_release import digest, require


def statements(pins):
    keys = set()
    ids = []
    for pin in pins:
        rid = pin["id"].lower()
        keys.update(("listed:" + rid, "id:" + digest(rid.encode()), "set:" + pin["fingerprint"]))
        ids.append((pin["id"], pin["sha"]))
    require(len(keys) == 3 * len(pins), "duplicate IDs or weight sets")
    def quote(value):
        return "'" + value.replace("'", "''") + "'"
    values = ",".join("(" + quote(key) + ")" for key in sorted(keys))
    pairs = ",".join("(" + quote(rid) + "," + quote(sha) + ")" for rid, sha in ids)
    return (f"INSERT OR IGNORE INTO publication_policy(key) VALUES {values};\n"
            f"DELETE FROM publication_links WHERE (id,sha) IN (VALUES {pairs});\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("digest")
    args = parser.parse_args()
    pins = read(args.receipt)
    verify_bundle(args.root.resolve(), pins, args.digest)
    print(statements(pins), end="")
