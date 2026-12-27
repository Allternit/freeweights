"""Screen a bounded journal window for manual provenance review. No trust grants or signing."""
import argparse
import collections
import json
import os
import re
import subprocess
import sys

import publication_release as release
from discovery_journal import iso

daily = release.daily
publisher = release.publisher


def shortlist(pages, known, watch):
    latest = {}
    for page in pages:
        for rid, sha, modified, downloads, likes, variant, _ in json.loads(page["payload"]):
            key = rid.lower()
            if (key in known or key.split("/")[0] in watch or not daily.ID.fullmatch(rid)
                    or ".." in rid or not daily.SHA.fullmatch(sha) or daily.blocklist.match(rid)):
                continue
            rank = (modified, page["seq"])
            if key not in latest or rank > latest[key][0]:
                latest[key] = (rank, rid, sha, downloads, likes, variant)
    return [dict(id=rid, sha=sha, modified=iso(rank[0]), priority=1)
            for rank, rid, sha, dl, likes, variant in sorted(latest.values(), reverse=True)
            if not variant and (dl >= 1000 or likes >= 200)]


def review(wrangler, pages, limit):
    publisher.health(wrangler)
    rows = publisher.query_rows(wrangler, f"SELECT seq,payload FROM discovery_pages ORDER BY seq DESC LIMIT {pages}")
    known, pins = daily.baseline()
    watch = daily.inclusion.watch_list()
    shortlist_rows = shortlist(rows, set(known) | set(pins), watch)
    state = {"queue": {r["id"].lower(): r for r in shortlist_rows[:limit]}}
    client = daily.discover.Client()
    daily.hydrate(client, state, watch, limit)
    outputs = daily.classify_queue(state, known, pins, watch, daily.read(daily.CAT/"_review/content-decisions.json"))
    qualified = []
    for row in outputs["additions"]:
        rid = row["repo"]
        if (row["verdict"] != "permissive" or row["link_only"] or row["gated"]
                or row["relation"]["type"] != "base"):
            continue
        record = state["queue"][rid.lower()]["record"]
        hashes = sorted(daily.discover.weight_hashes(record))
        if not hashes or any(not re.fullmatch("[a-f0-9]{64}", h) for h in hashes):
            continue
        fp = release.digest(",".join(hashes).encode())
        if not publisher.matches(record, {"fingerprint": fp}):
            continue
        pin = dict(id=rid, sha=row["pinned_commit"], license=row["license_id"].lower(),
                   task=row["pipeline_tag"], fingerprint=fp)
        try:
            release.current_heads([pin], client)
        except ValueError:
            continue
        keys = ["id:" + release.digest(rid.lower().encode()), "set:" + fp] + ["hash:" + h for h in hashes]
        if len(keys) > 130:
            continue
        values = ",".join("'" + k + "'" for k in keys)
        if publisher.query_rows(wrangler, f"SELECT 1 FROM publication_policy WHERE key IN ({values}) UNION ALL "
                                f"SELECT 1 FROM publication_holds WHERE key IN ({values}) LIMIT 1"):
            continue
        # Execute the same metadata and card policy as the Worker, with no signing credentials.
        result = subprocess.run(["node", "publication/screen.mjs"], cwd=daily.ROOT,
                                input=json.dumps(pin), text=True, capture_output=True,
                                check=True, timeout=40, env={k: os.environ[k] for k in ("PATH",) if k in os.environ})
        problem = json.loads(result.stdout)
        if problem:
            outputs["review"].append(dict(reason=problem))
            continue
        qualified.append(pin)
    publisher.health(wrangler)
    return dict(status="manual provenance review only", missing_policy=release.missing_policy(),
                pages=len(rows), newest=rows[0]["seq"] if rows else None, activity=len(shortlist_rows),
                inspected=len(state["queue"]), candidates=qualified,
                review_reasons=dict(collections.Counter(r["reason"] for r in outputs["review"])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloud-journal", required=True)
    parser.add_argument("--pages", type=int, default=40)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if not (1 <= args.pages <= 100 and 1 <= args.limit <= 100):
        parser.error("use budgets from 1 to 100")
    if sys.stdout.isatty():
        parser.error("redirect to a private review file")
    print(json.dumps(review(args.cloud_journal, args.pages, args.limit), indent=2))
