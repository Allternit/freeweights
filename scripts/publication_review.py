"""One metadata-only run for a private release scheduler. No signing or staging."""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path

import publication_release as release

daily = release.daily
publisher = release.publisher


def revision_queue(wrangler):
    """Report upstream observations separately from the additions receipt."""
    signed = release.snapshot()
    changes = []
    for row in publisher.query_rows(wrangler, """
        SELECT id,sha,modified FROM publication_revisions
        WHERE 'listed:'||lower(id) IN (SELECT key FROM publication_policy)
        ORDER BY modified DESC,id"""):
        rid = row["id"]
        if rid not in signed or daily.blocklist.match(rid):
            continue
        data = release.path_for(rid).read_bytes()
        release.require(release.digest(data) == signed[rid], "stale signed manifest")
        model = json.loads(data)
        previous = model["upstream"]["commit"]
        release.require(model["id"] == rid and daily.SHA.fullmatch(row["sha"]), "invalid observation")
        if previous != row["sha"]:
            changes.append(dict(row, previous=previous))
    return changes


def review(wrangler, revisions=False):
    batch = dt.datetime.now(daily.UTC).strftime("daily-%Y%m%d")
    release.check_live_baseline()
    publisher.health(wrangler)
    links = publisher.active(wrangler)
    client = daily.discover.Client()
    rows = publisher.select(links, client, batch)
    pins = release.receipt(rows, links)
    release.current_heads(pins, client)
    observed = revision_queue(wrangler) if revisions else None
    release.fresh(pins, wrangler)
    selected = {p["id"] for p in pins}
    missing = release.missing_policy()
    return dict(batch=batch, checked=len(links), pins=pins, revisions=observed,
                excluded=[link["id"] for link in links if link["id"] not in selected],
                missing_policy=missing,
                digest=release.approval(pins) if pins and not missing else None,
                status="policy missing" if missing else "review" if pins else "empty")


def run(home, wrangler, revisions=False):
    if home == daily.ROOT or daily.ROOT in home.parents:
        raise ValueError("keep review output outside the release checkout")
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    if home.stat().st_mode & 0o077:
        raise ValueError("use a private review directory")
    with (home / "review.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def save(report):
            report["at"] = daily.stamp(dt.datetime.now(daily.UTC))
            daily.atomic(home / "review.json", json.dumps(report, indent=2) + "\n")

        save(dict(status="running"))
        try:
            report = review(wrangler, revisions)
            save(report)
        except Exception as exc:
            save(dict(status="failed", error=type(exc).__name__))
            raise
        print(report["status"], len(report["pins"]), "candidates")
        return 1 if report["missing_policy"] else 0


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--cloud-journal", required=True, metavar="WRANGLER")
    parser.add_argument("--revisions", action="store_true", help="include private publisher observations after schema rollout")
    args = parser.parse_args()
    raise SystemExit(run(args.state_dir.resolve(), args.cloud_journal, args.revisions))
