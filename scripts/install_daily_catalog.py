#!/usr/bin/env python3
"""Install a user LaunchAgent with an isolated snapshot of the metadata reader and policy."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.allternit.freeweights-catalog"
HOME = Path.home() / "Library/Application Support/Freeweights"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
FILES = [
    "catalog/_audit/batches/*.jsonl", "catalog/_audit/batches/batch1-waves.json",
    "catalog/_audit/licenses.csv", "catalog/_review/content-decisions.json",
    "catalog/catalog.json", "catalog/overlay/history.json", "catalog/watchlist.json",
    "policy/blocklist.json", "policy/licenses.json", "spec/catalog-schema.json",
    "manifests/*.json",
] + ["scripts/" + name + ".py" for name in (
    "daily_catalog", "discovery_journal", "classify", "discover", "blocklist", "inclusion", "licenses",
    "formats", "select_batch", "select_listall",
)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true", help="unload and remove only the schedule")
    parser.add_argument("--apply", action="store_true", help="apply the displayed local schedule")
    args = parser.parse_args()
    domain = f"gui/{os.getuid()}"
    state = HOME / "daily"
    runtime = HOME / "reader"
    print("Remove" if args.remove else "Install", PLIST)
    print("Hourly public metadata poll, including at login. Output:", state)
    if not args.apply:
        return
    os.umask(0o077)
    if PLIST.exists():
        active = subprocess.run(["launchctl", "print", domain + "/" + LABEL],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not active.returncode:
            subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], check=True)
    if args.remove:
        PLIST.unlink(missing_ok=True)
        return
    state.mkdir(exist_ok=True, parents=True)
    PLIST.parent.mkdir(exist_ok=True, parents=True)
    import tempfile
    with tempfile.TemporaryDirectory(dir=HOME) as tmp:
        snapshot = Path(tmp) / "reader"
        for pattern in FILES:
            paths = list(ROOT.glob(pattern))
            if not paths:
                raise FileNotFoundError(pattern)
            for src in paths:
                dest = snapshot / src.relative_to(ROOT)
                dest.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(src, dest)
        if runtime.exists():
            runtime.rename(Path(tmp) / "previous")
        snapshot.rename(runtime)
    job = dict(Label=LABEL, RunAtLoad=True, StartInterval=3600, ProcessType="Background",
               ProgramArguments=[sys.executable, "-B", str(runtime / "scripts/daily_catalog.py"),
                                 "--state-dir", str(state), "--pages", "40", "--details", "300"],
               StandardOutPath=str(state / "runs.log"), StandardErrorPath=str(state / "errors.log"))
    PLIST.write_bytes(plistlib.dumps(job))
    subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=True)


if __name__ == "__main__":
    main()
