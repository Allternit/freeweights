"""Recheck and stage a single reviewed source revision. No build, signing or deployment."""
import argparse
import fcntl
import subprocess

import review_revision as review


def stage(args):
    daily, release = review.daily, review.release
    with (daily.BATCH/"batch1-waves.json").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def clean():
            release.require(not subprocess.check_output(["git","status","--porcelain"], cwd=daily.ROOT),
                            "use a clean disposable checkout")
        clean()
        evidence, patch = review.preview(args.repo, args.previous, args.sha, daily.discover.Client(), args.cloud_journal)
        release.require(evidence["approval_digest"] == args.approve, "revision review changed")
        release.check_live_baseline()
        release.require(not release.missing_policy(), "both current takedown policies required")
        clean()
        subprocess.run(["git","apply","--check","-"],cwd=daily.ROOT,input=patch.encode(),check=True)
        subprocess.run(["git","apply","-"],cwd=daily.ROOT,input=patch.encode(),check=True)
        print("Updated one source batch. The signed catalog and manifests remain unchanged.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("repo")
    p.add_argument("previous")
    p.add_argument("sha")
    p.add_argument("--cloud-journal", required=True)
    p.add_argument("--approve", required=True)
    stage(p.parse_args())
