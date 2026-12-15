#!/usr/bin/env python3
"""Add reviewed repo@sha selections to a fresh batch. No network, signing or builds."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

import daily_catalog as daily


def stage(home, name, selections, apply=False):
    if not re.fullmatch(r"daily-[0-9]{8}(-[0-9]+)?", name):
        raise ValueError("use daily-YYYYMMDD or daily-YYYYMMDD-N")
    with (home / "lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        status = daily.read(home / "status.json")
        if "error" in status:
            raise ValueError("Resolve the failed refresh before staging")
        state = daily.read(home / "state.json")
        known, pins = daily.baseline()
        decisions = daily.read(daily.CAT / "_review/content-decisions.json")
        outputs = daily.classify_queue(state, known, pins, daily.inclusion.watch_list(), decisions)
        eligible = {e["repo"] + "@" + e["pinned_commit"]: e for e in outputs["additions"]}
        missing = set(selections) - eligible.keys()
        if missing:
            raise ValueError("Not eligible or already staged: " + ", ".join(sorted(missing)))
        rows = [dict(eligible[key], wave=name) for key in sorted(set(selections))]
        if not rows:
            raise ValueError("empty batch")
        dest = daily.BATCH / (name + ".jsonl")
        body = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)
        if apply:
            # Keep the atomic link on the checkout's filesystem and refuse to replace any batch.
            with tempfile.NamedTemporaryFile(dir=dest.parent, mode="w") as f:
                f.write(body)
                f.flush()
                os.link(f.name, dest)
        return body


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("selections", nargs="+", help="exact repo@sha from additions.jsonl")
    parser.add_argument("--state-dir", type=Path, default=daily.ROOT / "work/daily")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(stage(args.state_dir, args.name, args.selections, args.apply), end="")
