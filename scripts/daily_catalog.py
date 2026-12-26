#!/usr/bin/env python3
"""Replay Cloudflare discovery pages and prepare pinned Freeweights catalog batches. Never fetch weights."""
import argparse
import csv
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re

import blocklist
import classify
import discover
import formats
import inclusion
import licenses
from select_listall import entry_license, section_of, VARIANT

ROOT = Path(__file__).resolve().parents[1]
CAT = ROOT / "catalog"
BATCH = CAT / "_audit/batches"
FEED = discover.API + "/models"
ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}")
SHA = re.compile("[0-9a-f]{40}")
UTC = dt.timezone.utc


def read(path):
    return json.loads(path.read_text())


def atomic(path, data):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(data)
    os.replace(temp, path)


def stamp(t):
    return t.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def date(s):
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("UTC offset missing")
    return t


def baseline():
    rows = read(CAT / "catalog.json")["models"]
    known = {r["id"].lower(): r for r in rows}
    pins = {}
    for file in sorted(BATCH.glob("*.jsonl")):
        for line in file.read_text().splitlines():
            if line.strip():
                e = json.loads(line)
                pins[e["repo"].lower()] = e["pinned_commit"]
    with (CAT / "_audit/licenses.csv").open() as f:
        for row in csv.DictReader(f):
            if row["pinned_commit"]:
                pins[row["repo"].lower()] = row["pinned_commit"]
    for rid, history in read(CAT / "overlay/history.json").items():
        if history:
            pins.setdefault(rid.lower(), history[0]["commit"])  # Display history can lag the audited pin.
    return known, pins


def revision_evidence(rec, previous):
    """Compare pinned file paths and LFS hashes. Never infer a docs-only edit from missing data."""
    unknown = dict(weights="unknown")
    path = ROOT / "manifests" / (rec["id"].replace("/", "__") + ".json")
    if not previous or not path.is_file():
        return unknown
    manifest = read(path)
    if (manifest.get("id", rec["id"]) != rec["id"] or manifest["upstream"]["commit"] != previous
            or manifest["upstream"].get("repo", rec["id"]) != rec["id"]):
        return unknown
    extensions = formats.WEIGHT_EXT + formats.PICKLE_EXT
    before, after = {}, {}
    for file in manifest["files"]:
        name = file["path"]
        if name.lower().endswith(extensions):
            if name in before or not file.get("lfs"):
                return unknown
            before[name] = file.get("sha256")
    for file in rec.get("siblings") or []:
        name = file["rfilename"]
        if name.lower().endswith(extensions):
            if name in after:
                return unknown
            after[name] = (file.get("lfs") or {}).get("sha256")
    if not before or not after or any(not re.fullmatch("[0-9a-f]{64}", value or "")
                                      for value in (*before.values(), *after.values())):
        return unknown
    changes = [dict(path=name, before=before.get(name), after=after.get(name))
               for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)]
    return dict(weights="changed" if changes else "same weight hashes", weight_files=changes)


def weight_change(rec, previous):
    return revision_evidence(rec, previous)["weights"]


def remember(state, rows, watch, known, pins, forced, hot=None):
    for raw in rows:
        rid = raw.get("id", "")
        if not ID.fullmatch(rid) or ".." in rid or not SHA.fullmatch(raw.get("sha") or ""):
            continue
        key = rid.lower()
        rec = discover.normalize(raw, "model", watch)
        old = state["queue"].get(key)
        if old and date(old["modified"]) > date(rec["last_modified"]):
            continue
        if raw.get("disabled") or raw.get("private") or pins.get(key) == rec["sha"] or blocklist.match(rid):
            state["queue"].pop(key, None)
            continue
        rel = classify.relation_of(rec)
        variant = rel["type"] in VARIANT or rec["variant"]
        has_base = any(pid.lower() in known for pid in rel["parents"])
        if not (old or key in known or rid in forced or rec["tier_hint"] or (variant and has_base) or raw.get("journal_variant") or hot and key in hot):
            continue
        item = old if old and old["sha"] == rec["sha"] and old["id"] == rid else {}
        item.update(id=rid, sha=rec["sha"], modified=rec["last_modified"],
                    priority=0 if rid in forced else 1 if rec["watchlist"] else 2 if key in known
                    else 3 if rec["tier_hint"] else 5 if hot and key in hot else 4)
        if hot and key in hot:
            item["trend"] = hot[key]
        if "record" in item:
            item["record"].update(downloads=rec["downloads"], likes=rec["likes"])
        state["queue"][key] = item


def pending(item):
    return "record" not in item and not item.get("unavailable") and not item.get("excluded")


def hydrate(client, state, watch, limit):
    todo = [i for i in state["queue"].values() if pending(i)]
    # Reserve part of every run for older work even during a burst from a major lab.
    todo.sort(key=lambda i: (i.get("attempts", 0), i["modified"], i["id"]))
    reserve = min(len(todo), limit // 5)
    todo[reserve:] = sorted(todo[reserve:], key=lambda i: (i.get("attempts", 0), i["priority"],
                                                           -date(i["modified"]).timestamp(), i["id"]))
    for item in todo[:limit]:
        try:
            raw, _ = client.get(f"{FEED}/{item['id']}/revision/{item['sha']}?blobs=true")
        except RuntimeError as e:
            if not str(e).startswith(("HTTP 401 ", "HTTP 403 ", "HTTP 404 ", "HTTP 410 ")):
                raise
            item["attempts"] = item.get("attempts", 0) + 1
            item["unavailable"] = item["attempts"] >= 3
            continue
        if (raw.get("sha") != item["sha"] or raw.get("id") != item["id"]
                or raw.get("disabled") or raw.get("private")):
            item["unavailable"] = True
            continue
        rec = discover.normalize(raw, "model", watch)
        # Keep only facts required by the policy, never upstream descriptions or executable files.
        if blocklist.match(rec["id"], discover.weight_hashes(rec)):
            item["unavailable"] = True
            continue
        item["record"] = rec


def entry(rec, v, section):
    lid = entry_license(v, rec)
    verdict = v["verdict"]
    rule = (licenses.entry(lid) or {}).get("verdict")
    if rule in licenses.LINK_ONLY:
        verdict = licenses.stricter(rule, verdict)
    return dict(repo=rec["id"], kind="model", wave="daily", section=section,
                upstream_url="https://huggingface.co/" + rec["id"], pinned_commit=rec["sha"],
                license_id=lid, verdict=verdict, audit=v["audit"], tier=v["tier"],
                relation=v["relation"], license_governed_by=v.get("license_governed_by"),
                gated=bool(rec["gated"]), link_only=not licenses.hosted(verdict),
                link_reason=licenses.link_reason(verdict), link_note=None, license_file="",
                queue_key=v.get("queue_key"), signals=v["signals"],
                pipeline_tag=rec["pipeline_tag"], library_name=rec["library_name"])


def classify_queue(state, known, pins, watch, decisions):
    recs = {}
    for item in state["queue"].values():
        if "record" in item:
            r = item["record"]
            if (not ID.fullmatch(r["id"]) or ".." in r["id"] or not SHA.fullmatch(r["sha"])
                    or r["id"] != item["id"] or r["sha"] != item["sha"] or r.get("disabled")):
                raise ValueError("Invalid cached candidate")
            r["trending_runs"] = item.get("trend", 0)
            recs[r["id"]] = r
    discover.drop_blocked(recs)
    for r in recs.values():
        for k in ("same_as", "canonical"):
            r.pop(k, None)
    discover.link_same_as(recs)
    ids = {}
    classes = classify.load_catalog(CAT / "catalog.json", ids)
    engine = classify.Classifier(list(recs.values()), classify.load_reviewed(CAT / "_audit/licenses.csv"),
                                 classes, watch=watch, decisions=decisions, catalog_licenses=ids)
    families = {k.lower(): v for k, v in read(BATCH / "batch1-waves.json")["family_sections"].items()}
    sections = {s["id"] for s in read(ROOT / "spec/catalog-schema.json")["x-sections"]}
    listed = {r["id"]: r["section"] for r in known.values()}
    lower = {k: r["id"] for k, r in known.items()}
    outputs = {"additions": [], "revisions": [], "review": []}
    for rid, rec in sorted(recs.items()):
        v = engine.classify(rid)
        key = rid.lower()
        if pins.get(key) == rec["sha"]:
            continue
        reason = None
        if key in pins and key not in known:
            reason = "prior audit or batch, absent from catalog"
        elif not v["listable"]:
            reason = v["gate"] or "below tier"
        elif any(parent.lower() not in known and parent in recs for parent in classify.relation_of(rec)["parents"]):
            reason = "parent pending"
        elif rec.get("same_as") and not rec.get("canonical"):
            reason = "duplicate"
        elif inclusion.card_bytes(rec) is None:
            reason = "card size unknown"
        elif v["relation"]["type"] in VARIANT and (v["relation"]["parent"] or "").lower() not in known:
            reason = "parent pending"
        elif key in known and known[key].get("kind") != "model":
            reason = "dataset name collision"
        if reason:
            outputs["review"].append(dict(repo=rid, sha=rec["sha"], reason=reason,
                                          verdict=v["verdict"], details=v["reasons"]))
            continue
        section, parent = section_of(rec, v, families, sections, listed, lower)
        if parent:
            v["relation"]["parent"] = parent
        e = entry(rec, v, section)
        if key in known or key in pins:
            previous = pins.get(key)
            outputs["revisions"].append(dict(previous=previous, proposed=e,
                                             **revision_evidence(rec, previous)))
        else:
            outputs["additions"].append(e)
    return outputs


def refresh(client, state, now, pages, details, journal):
    known, pins = baseline()
    watch = inclusion.watch_list()
    decisions = read(CAT / "_review/content-decisions.json")
    forced = {k for k, v in decisions.items() if v.get("decision") == "list"}
    def accept(rows, hot=None):
        remember(state, rows, watch, known, pins, forced, hot)

    from discovery_journal import replay
    replay(state, accept, journal, pages)
    for key, item in list(state["queue"].items()):
        if item.get("excluded") and date(item["modified"]) < now - dt.timedelta(days=45):
            del state["queue"][key]
        elif pins.get(key) == item["sha"] or blocklist.match(item["id"]):
            del state["queue"][key]
    hydrate(client, state, watch, details)
    return classify_queue(state, known, pins, watch, decisions)


def report(state, outputs, summary):
    lines = ["# Freeweights release review", "", f"Metadata scan started {summary['at']}.",
             "These entries are local candidates. No release or model transfer is implied.", "",
             f"**{summary['additions']} additions** · **{summary['revisions']} revised pins** · "
             f"**{summary['weight_changes']} with changed weight files**", "",
             f"Pending metadata checks: {summary['pending']}. Unavailable: {summary['unavailable']}.",
             f"Cloud journal through page {summary['journal_seq']} at {summary['journal_capture']}.",
             "", "## Newest candidates", "", "| Repository | Last changed | Listing | Pin |",
             "|---|---|---|---|"]
    modified = lambda row: state["queue"][row["repo"].lower()]["modified"]
    for row in sorted(outputs["additions"], key=modified, reverse=True)[:40]:
        repo = row["repo"]
        kind = "Publisher link" if row["link_only"] else "Signature required"
        lines.append(f"| [{repo}](https://huggingface.co/{repo}) | {modified(row)[:10]} | {kind} | "
                     f"`{row['pinned_commit'][:12]}` |")
    lines.extend(["", "## Changed weight files", "", "| Repository | Old pin | Proposed pin |",
                  "|---|---|---|"])
    for revision in outputs["revisions"]:
        if revision["weights"] == "changed":
            row = revision["proposed"]
            lines.append(f"| {row['repo']} | `{revision['previous'][:12]}` | `{row['pinned_commit'][:12]}` |")
    lines.extend(["", "See additions.jsonl, revisions.jsonl and review.jsonl for the complete queues.",
                  "Check status.json for errors before staging a release.", ""])
    return "\n".join(lines)


def run(args):
    if not getattr(args, "cloud_journal", None):
        raise ValueError("Cloudflare journal required")
    home = args.state_dir.resolve()
    home.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(UTC)
    with (home / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = home / "state.json"
        state = read(path) if path.exists() else dict(queue={})
        client = discover.Client()
        try:
            outputs = refresh(client, state, now, args.pages, args.details, args.cloud_journal)
            # A metadata snapshot is local evidence, never an instruction to publish.
            for row in outputs["review"]:
                if row["reason"] in ("format", "hygiene", "content", "license") and row["verdict"] in ("refused", "out"):
                    item = state["queue"][row["repo"].lower()]
                    item.pop("record", None)
                    item["excluded"] = row["reason"]
            atomic(home / "status.json", json.dumps(dict(at=stamp(now), error="writing new snapshot")))
            for name, rows in outputs.items():
                atomic(home / (name + ".jsonl"), "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
            summary = {name: len(rows) for name, rows in outputs.items()}
            items = state["queue"].values()
            summary["weight_changes"] = sum(r["weights"] == "changed" for r in outputs["revisions"])
            summary["excluded"] = sum(bool(i.get("excluded")) for i in items)
            summary.update(at=stamp(now), journal_seq=state.get("journal_seq", 0),
                           journal_capture=state.get("journal_capture"), calls=client.calls,
                           pending=sum(pending(i) for i in items),
                           unavailable=sum(bool(i.get("unavailable")) for i in items))
            atomic(home / "REVIEW.md", report(state, outputs, summary))
            atomic(path, json.dumps(state))
        except Exception as exc:
            atomic(home / "status.json", json.dumps(dict(at=stamp(now), error=str(exc))))
            raise
        atomic(home / "status.json", json.dumps(summary, indent=2) + "\n")
        print(json.dumps(summary))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=ROOT / "work/daily")
    parser.add_argument("--pages", type=int, default=80)
    parser.add_argument("--details", type=int, default=220)
    parser.add_argument("--cloud-journal", required=True, metavar="WRANGLER", help="read D1 pages via Wrangler")
    args = parser.parse_args()
    if min(args.pages, args.details) < 1:
        parser.error("positive budgets required")
    run(args)
