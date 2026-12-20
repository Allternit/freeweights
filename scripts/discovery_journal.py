"""Read only the private discovery journal through authenticated Wrangler. No signing keys."""
import datetime as dt
import json
import os
import subprocess


def fetch_pages(wrangler, after, limit):
    # Bound both the command response and the number of rows read by primary key.
    query = ("SELECT seq,captured,feed,payload FROM discovery_pages "
             f"WHERE seq > {int(after)} ORDER BY seq LIMIT {int(limit)}")
    return query_rows(wrangler, query)


def query_rows(wrangler, query):
    proc = subprocess.run([wrangler, "d1", "execute", "freeweights-discovery", "--remote",
                           "--json", "--command", query], timeout=90, check=True,
                          env={**os.environ, "WRANGLER_SEND_METRICS": "false"},
                          stdout=subprocess.PIPE, text=True)
    result = json.loads(proc.stdout)
    if len(result) != 1 or not result[0].get("success"):
        raise RuntimeError("D1 journal query failed")
    return result[0]["results"]


def iso(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def replay(state, accept, wrangler, budget, fetch=fetch_pages):
    seq = state.get("journal_seq", 0)
    while budget > 0:
        count = min(budget, 100)
        pages = fetch(wrangler, seq, count)
        for page in pages:
            if page["seq"] != seq + 1:
                raise RuntimeError(f"Missing journal page {seq + 1}. Recover by scanning the gap before resuming.")
            seq += 1
            rows = []
            for rid, sha, modified, downloads, likes, variant, score in json.loads(page["payload"]):
                rows.append(dict(id=rid, sha=sha, lastModified=iso(modified), downloads=downloads,
                                 likes=likes, trendingScore=score, journal_variant=bool(variant)))
            scores = None
            if page["feed"] == "trending" and rows:
                day = iso(page["captured"])[:10]
                if state.get("journal_day") != day:
                    state["journal_prev"] = state.get("journal_top", [])
                    state["journal_day"] = day
                    state["journal_top"] = []
                    for item in state["queue"].values():
                        item.pop("trend", None)
                prev = set(state["journal_prev"])
                scores = {r["id"].lower(): 1 + (r["id"].lower() in prev)
                          for r in rows if r["trendingScore"] > 0}
                state["journal_top"].extend(scores)
            accept(rows, scores)
            state["journal_seq"] = seq
            state["journal_capture"] = iso(page["captured"])
        budget -= len(pages)
        if len(pages) < count:
            break
