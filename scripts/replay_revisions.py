"""Review listed commits in retained discovery pages without moving the production cursor."""
import argparse
import json
import os
from pathlib import Path

from publication_review import daily, publisher, release


def collect(wrangler, first, last, batch=100):
    release.require(1 <= first <= last and 1 <= batch <= 240, "invalid replay bounds")
    latest = {}
    for start in range(first, last+1, batch):
        end = min(last, start+batch-1)
        # The marker row counts every journal page, even pages with no signed models.
        rows = publisher.query_rows(wrangler, f"""
            SELECT NULL AS id,NULL AS sha,NULL AS modified,COUNT(*) AS seq
              FROM discovery_pages WHERE seq BETWEEN {start} AND {end}
            UNION ALL
            SELECT json_extract(j.value,'$[0]'),json_extract(j.value,'$[1]'),
                   json_extract(j.value,'$[2]'),p.seq
              FROM discovery_pages p,json_each(p.payload) j
             WHERE p.seq BETWEEN {start} AND {end}
               AND 'listed:'||lower(json_extract(j.value,'$[0]')) IN (SELECT key FROM publication_policy)
               AND json_type(j.value,'$[2]')='integer'
               AND length(json_extract(j.value,'$[1]'))=40
               AND json_extract(j.value,'$[1]') NOT GLOB '*[^0-9a-f]*'""")
        release.require(rows and rows[0]["id"] is None and rows[0]["seq"] == end-start+1,
                        "incomplete discovery journal")
        for row in rows[1:]:
            key = row["id"].lower()
            rank = (row["modified"], row["seq"])
            if key not in latest or rank > latest[key][0]:
                latest[key] = rank, row
            elif latest[key][0] == rank and latest[key][1]["sha"] != row["sha"]:
                raise ValueError("conflicting observations on the same page")
    return [row for _, row in sorted(latest.values(), key=lambda item: item[0], reverse=True)]


def review(wrangler, first, last):
    release.check_live_baseline()
    publisher.health(wrangler)
    signed = release.snapshot()
    ids = {rid.lower(): rid for rid in signed}
    release.require(len(ids) == len(signed), "ambiguous signed IDs")
    changes = []
    matched = 0
    for row in collect(wrangler, first, last):
        rid = ids.get(row["id"].lower())
        if not rid or daily.blocklist.match(rid):
            continue
        raw = release.path_for(rid).read_bytes()
        release.require(release.digest(raw) == signed[rid], "stale manifest")
        manifest = json.loads(raw)
        previous = manifest["upstream"]["commit"]
        release.require(manifest["id"] == rid and daily.SHA.fullmatch(previous)
                        and daily.SHA.fullmatch(row["sha"]), "invalid commit")
        matched += 1
        if previous != row["sha"]:
            changes.append(dict(row, id=rid, previous=previous))
    publisher.health(wrangler)
    release.check_live_baseline()
    return dict(first=first, last=last, matched=matched, revisions=changes,
                missing_policy=release.missing_policy(), status="observations only")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", type=int, required=True)
    parser.add_argument("--last", type=int, required=True)
    parser.add_argument("--cloud-journal", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    path = args.output.resolve()
    release.require(daily.ROOT not in path.parents and not path.parent.stat().st_mode & 0o077,
                    "use a private external directory")
    result = review(args.cloud_journal, args.first, args.last)
    with path.open("x") as dest:
        json.dump(result, dest, indent=2)
    print(result["matched"], "matched signed IDs,", len(result["revisions"]), "differing observations")
