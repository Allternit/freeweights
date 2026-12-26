"""Emit a reviewable patch for one existing signed batch pin. No file mutations."""
import argparse
import csv
import difflib
import json
import sys

import daily_catalog as daily
import publication_release as release


def replacement(rid, old, proposed, evidence, batch):
    if (old["repo"] != rid or old["pinned_commit"] != evidence["previous"]
            or proposed["repo"] != rid or proposed["pinned_commit"] == old["pinned_commit"]
            or evidence["weights"] == "unknown"):
        raise ValueError("missing weight evidence or stale revision")
    for row in (old, proposed):
        if (row["kind"] != "model" or row["verdict"] != "permissive" or row["link_only"]
                or row["gated"] or row["relation"]["type"] != "base"):
            raise ValueError("dedicated policy review required")
    if any(old.get(k) != proposed.get(k) for k in
           ("section", "relation", "license_id", "pipeline_tag", "license_governed_by", "upstream_url")):
        raise ValueError("policy or lineage changed")
    result = dict(proposed, wave=old["wave"], publisher_fingerprint=evidence["fingerprint"])
    lines = batch.read_text().splitlines(keepends=True)
    updated = list(lines)
    matches = [i for i, line in enumerate(lines) if line.strip() and json.loads(line) == old]
    if len(matches) != 1:
        raise ValueError("source changed during review")
    updated[matches[0]] = json.dumps(result, sort_keys=True) + "\n"
    rel = batch.relative_to(daily.ROOT).as_posix()
    return "".join(difflib.unified_diff(lines, updated, "a/" + rel, "b/" + rel, n=3))


def check_holds(wrangler, rid, hashes, fingerprint):
    release.publisher.health(wrangler)
    keys = ["id:" + release.digest(rid.lower().encode()), "set:" + fingerprint]
    keys.extend("hash:" + h for h in hashes)
    for i in range(0, len(keys), 100):
        values = ",".join("'" + key.replace("'", "''") + "'" for key in keys[i:i+100])
        if release.publisher.query_rows(wrangler,
                f"SELECT 1 FROM publication_holds WHERE key IN ({values}) LIMIT 1"):
            raise ValueError("publisher hold")


def revision_digest(evidence):
    """Bind both revisions, paths and policy fields while excluding volatile popularity."""
    row = evidence["proposed"]
    facts = {k:v for k,v in row.items() if k not in ("signals", "audit")}
    facts["audit_method"] = (row.get("audit") or {}).get("method")
    return release.digest(json.dumps(dict(previous=evidence["previous"], prior_manifest=evidence["prior_manifest"],
        proposed=facts, fingerprint=evidence["fingerprint"], weight_files=evidence["weight_files"]),
        sort_keys=True, separators=(",", ":")).encode())


def source_batch(rid):
    key = rid.lower()
    sources = [(file, row) for file in daily.BATCH.glob("*.jsonl")
               for line in file.read_text().splitlines() if line.strip()
               for row in [json.loads(line)] if row["repo"].lower() == key]
    if len(sources) != 1:
        raise ValueError("expected exactly one source batch")
    return sources[0]


def preview(rid, previous, sha, client, wrangler):
    release.require(not release.missing_policy(), "both takedown lists required")
    release.check_live_baseline()
    path = release.path_for(rid)
    if not daily.SHA.fullmatch(previous) or not daily.SHA.fullmatch(sha) or previous == sha:
        raise ValueError("expected distinct full commit IDs")
    known, pins = daily.baseline()
    key = rid.lower()
    if (pins.get(key) != previous or known.get(key, {}).get("id") != rid
            or not known[key].get("manifest_url") or daily.blocklist.match(rid)):
        raise ValueError("not a current signed catalog ID")
    with (daily.CAT / "_audit/licenses.csv").open() as source:
        if any(row["repo"].lower() == key for row in csv.DictReader(source)):
            raise ValueError("manual audit takes precedence")
    batch, old = source_batch(rid)
    data = path.read_bytes()
    if (release.snapshot().get(rid) != release.digest(data)
            or release.verify_ledger.minisign_ok(str(path), release.PUB) is not None):
        raise ValueError("baseline signature mismatch")
    raw, _ = client.get(f"{daily.FEED}/{rid}?blobs=true")
    if (raw.get("id") != rid or raw.get("sha") != sha or raw.get("private") is not False
            or raw.get("gated") is not False or raw.get("disabled")
            or (raw.get("cardData") or {}).get("license") != old["license_id"].lower()):
        raise ValueError("publisher changed, unavailable or license mismatch")
    watch = daily.inclusion.watch_list()
    record = daily.discover.normalize(raw, "model", watch)
    state = {"queue": {key: dict(id=rid, sha=sha, record=record)}}
    decisions = daily.read(daily.CAT / "_review/content-decisions.json")
    revisions = daily.classify_queue(state, known, pins, watch, decisions)["revisions"]
    if len(revisions) != 1:
        raise ValueError("revision failed catalog policy")
    evidence = revisions[0]
    hashes = sorted({f["lfs"]["sha256"] for f in record["siblings"]
                     if f["rfilename"].lower().endswith(".safetensors") and (f.get("lfs") or {}).get("sha256")})
    evidence["fingerprint"] = release.digest(",".join(hashes).encode())
    if not release.publisher.matches(record, evidence):
        raise ValueError("expected hashed Safetensors weights")
    # A grant for a previous release never carries to a different publisher commit.
    if (key.split("/")[0] not in watch and release.publisher.reviewed_publications().get(key) != sha):
        raise ValueError("publisher revision requires exact review")
    if len(hashes) > 128:
        raise ValueError("too many weight files for publisher review")
    previous_files = json.loads(data)["files"]
    previous_hashes = daily.formats.weight_sha_set(previous_files)
    if daily.blocklist.match(rid, [f["sha256"] for f in previous_files]):
        raise ValueError("previous release requires takedown review")
    if set(hashes) != previous_hashes:
        other = release.publisher.query_rows(wrangler,
            "SELECT 1 FROM publication_policy WHERE key='set:" + evidence["fingerprint"] + "' LIMIT 1")
        if other:
            raise ValueError("duplicate or held weight set")
    check_holds(wrangler, rid, hashes, evidence["fingerprint"])
    if previous_hashes:
        check_holds(wrangler, rid, sorted(previous_hashes),
                    release.digest(",".join(sorted(previous_hashes)).encode()))
    evidence["prior_manifest"] = release.digest(data)
    evidence["approval_digest"] = revision_digest(evidence)
    return evidence, replacement(rid, old, evidence["proposed"], evidence, batch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("previous")
    parser.add_argument("sha")
    parser.add_argument("--cloud-journal", required=True, metavar="WRANGLER")
    args = parser.parse_args()
    evidence, patch = preview(args.repo, args.previous, args.sha, daily.discover.Client(), args.cloud_journal)
    print(json.dumps(evidence, indent=2), file=sys.stderr)
    print(patch, end="")
