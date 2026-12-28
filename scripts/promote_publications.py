"""Select current publisher pins for the normal signed release process. Metadata only."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time

import daily_catalog as daily
from discovery_journal import iso, query_rows

# Require a successful check for this exact job, even during the public grace period.
ACTIVE = """
SELECT l.id,l.sha,l.license,l.task,l.fingerprint,l.modified FROM publication_links l
JOIN publication_jobs j ON j.id=l.id AND j.sha=l.sha
WHERE (SELECT ready FROM publication_state WHERE id=1)=1
AND j.reason='checked' AND l.checked BETWEEN {since} AND {now}
AND l.id_key NOT IN (SELECT key FROM publication_holds)
AND 'set:'||l.fingerprint NOT IN (SELECT key FROM publication_holds)
AND NOT EXISTS (SELECT 1 FROM json_each(l.hashes) WHERE 'hash:'||value IN (SELECT key FROM publication_holds))
ORDER BY l.id
"""


def health(wrangler):
    # A collector tick is one minute. The publisher consumes up to four pages per tick.
    rows = query_rows(wrangler, """SELECT ready,version-seq AS lag,last_tick,
        json_extract(progress,'$.lastSuccess') AS success,
        json_extract(progress,'$.lastError') AS error,
        json_extract(progress,'$.retryAt') AS retry_at
        FROM publication_state JOIN discovery_state USING(id) WHERE id=1""")
    if (len(rows) != 1 or rows[0]["ready"] != 1 or not 0 <= rows[0]["lag"] <= 4
            or rows[0].get("error") is not None or rows[0].get("retry_at") is not None
            or type(rows[0].get("success")) is not int or rows[0]["success"] != rows[0]["last_tick"]
            or not -60000 <= time.time()*1000 - rows[0]["last_tick"] <= 15*60000):
        raise ValueError("publication disabled, stale or behind discovery")


def active(wrangler):
    now = int(time.time() * 1000)
    return query_rows(wrangler, ACTIVE.format(now=now, since=now-24*3600000))


def matches(record, link):
    hashes = set()
    for f in record["siblings"]:
        path = f["rfilename"].lower()
        if path.endswith(daily.formats.WEIGHT_EXT + daily.formats.PICKLE_EXT):
            digest = (f.get("lfs") or {}).get("sha256", "")
            if not path.endswith(".safetensors") or not re.fullmatch("[0-9a-f]{64}", digest):
                return False
            hashes.add(digest)
    return bool(hashes) and hashlib.sha256(",".join(sorted(hashes)).encode()).hexdigest() == link["fingerprint"]


def reviewed_publications():
    """Exact upstream exceptions to lab membership, never to safety or license policy."""
    entries = daily.read(daily.ROOT / "policy/reviewed-publications.json")
    if not isinstance(entries, list):
        raise ValueError("expected a reviewed publication list")
    approved = {}
    for entry in entries:
        rid, sha = entry["id"], entry["sha"]
        if (not daily.ID.fullmatch(rid) or ".." in rid or not daily.SHA.fullmatch(sha)
                or rid.lower() in approved):
            raise ValueError("invalid or duplicate reviewed publication")
        approved[rid.lower()] = sha
    return approved


def select(links, client, name):
    known, pins = daily.baseline()
    watch = daily.inclusion.watch_list()
    reviewed = reviewed_publications()
    state = {"queue": {}}
    evidence = {}
    for link in links:
        rid, sha = link["id"], link["sha"]
        key = rid.lower()
        if (key in known or key in pins
                or (key.split("/")[0] not in watch and reviewed.get(key) != sha)
                or not daily.ID.fullmatch(rid) or ".." in rid or not daily.SHA.fullmatch(sha)
                or daily.blocklist.match(rid)):
            continue
        evidence[rid] = link
        state["queue"][key] = dict(id=rid, sha=sha, priority=0, modified=iso(link["modified"]))
    if not evidence:
        return []
    daily.hydrate(client, state, watch, len(evidence))
    decisions = daily.read(daily.CAT / "_review/content-decisions.json")
    outputs = daily.classify_queue(state, known, pins, watch, decisions)
    rows = []
    for row in outputs["additions"]:
        rid = row["repo"]
        link = evidence[rid]
        record = state["queue"][rid.lower()]["record"]
        if (row["pinned_commit"] == link["sha"] and row["pipeline_tag"] == link["task"]
                and row["license_id"].lower() == link["license"] and row["verdict"] == "permissive"
                and not row["link_only"] and not row["gated"] and row["relation"]["type"] == "base"
                and matches(record, link)):
            rows.append(dict(row, wave=name))
    return rows


def promote(name, wrangler, apply=False):
    if not re.fullmatch(r"daily-[0-9]{8}(-[0-9]+)?", name):
        raise ValueError("expected daily-YYYYMMDD or daily-YYYYMMDD-N")
    with (daily.BATCH / "batch1-waves.json").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stage(name, wrangler, apply)


def stage(name, wrangler, apply):
    links = active(wrangler)
    rows = select(links, daily.discover.Client(), name)
    if apply and rows:
        # Recheck after network calls. A hold or new pin invalidates this snapshot.
        current = active(wrangler)
        by_id = {l["id"]: l for l in links}
        if any(by_id[r["repo"]] not in current for r in rows):
            raise ValueError("publication changed during selection")
        with tempfile.NamedTemporaryFile(dir=daily.BATCH, mode="w") as f:
            for row in rows:
                f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            os.link(f.name, daily.BATCH / (name + ".jsonl"))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--cloud-journal", required=True, metavar="WRANGLER")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    for row in promote(args.name, args.cloud_journal, args.apply):
        print(row["repo"] + "@" + row["pinned_commit"])
