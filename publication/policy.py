"""Emit private D1 seed SQL from a reviewed catalog checkout. No network."""
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import blocklist
import formats
from promote_publications import reviewed_publications


def load(path):
    return json.loads((ROOT / path).read_text())


def fingerprint(hashes):
    return hashlib.sha256(",".join(sorted(set(hashes))).encode()).hexdigest()


def policy():
    keys = {"lab:" + lab.lower() for lab in load("catalog/watchlist.json")["labs"]}
    keys.update("reviewed:" + rid + "@" + sha for rid, sha in reviewed_publications().items())
    keys.update("listed:" + r["id"].lower() for r in load("catalog/catalog.json")["models"])
    ids, hashes = blocklist.index()
    ids.update(r["id"] for r in load("catalog/catalog.json")["models"])
    ids.update(r["id"] for r in load("catalog/refused.json"))
    ids.update(load("catalog/_review/content-decisions.json"))
    for cluster in load("catalog/_review/queue.json")["clusters"]:
        ids.update(cluster["examples"])
    with (ROOT / "catalog/_audit/licenses.csv").open() as f:
        ids.update(row["repo"] for row in csv.DictReader(f))
    # Hash ids before including them in the private deployment artifact.
    keys.update("id:" + hashlib.sha256(i.lower().encode()).hexdigest() for i in ids)
    keys.update("hash:" + h.lower() for h in hashes)
    for file in (ROOT / "manifests").glob("*.json"):
        weights = formats.weight_sha_set(load(file)["files"])
        if weights:
            keys.add("set:" + fingerprint(weights))
    for lic, rule in load("policy/licenses.json")["licenses"].items():
        if rule.get("tag") and rule.get("verdict") == "permissive":
            keys.add("license:" + lic.lower())
    if not any(k.startswith("set:") for k in keys):
        raise ValueError("No manifest fingerprints")
    return sorted(keys)


if __name__ == "__main__":
    rows = policy()
    print("UPDATE publication_state SET ready=0;")
    print("DELETE FROM publication_policy;")
    for pos in range(0, len(rows), 150):
        values = ",".join("('" + key.replace("'", "''") + "')" for key in rows[pos:pos+150])
        print("INSERT INTO publication_policy(key) VALUES " + values + ";")
    print("UPDATE publication_jobs SET due=0 WHERE id IN (SELECT id FROM publication_links);")
    print("DELETE FROM publication_links;")
    # Reopen matching jobs when a specific pin is approved after an earlier rejection.
    print("UPDATE publication_jobs SET due=0,reason=NULL WHERE 'reviewed:'||lower(id)||'@'||sha IN (SELECT key FROM publication_policy);")
    print(f"UPDATE publication_state SET ready=1 WHERE (SELECT count(*) FROM publication_policy)={len(rows)};")
