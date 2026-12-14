# Daily catalog discovery and revision review

Run from the repository root with Python 3.11 on macOS. The job reads public Hugging Face JSON metadata. It uses no token, signing key or model download. The local review directory may contain rejected names. Keep it private.

## Install and inspect

```sh
python3.11 scripts/install_daily_catalog.py
python3.11 scripts/install_daily_catalog.py --apply
state="$HOME/Library/Application Support/Freeweights/daily"
cat "$state/status.json"
launchctl print "gui/$(id -u)/com.allternit.freeweights-catalog"
```

The per-user job runs at login and hourly while the Mac is awake and signed in. It stages a rolling list of candidates. It never signs, pushes, builds or deploys. Reinstall from a reviewed checkout after a release, policy update, or change to the importer. The runtime uses a private snapshot of scripts, policies, batch pins, catalog and public manifests so a temporary checkout can be removed safely. The private blocklist remains at its usual path.

For a manual run without installation use `python3.11 scripts/daily_catalog.py --state-dir work/daily`. The first scan defaults to 15 November 2026 UTC. Override with `--since 2026-12-01T00:00:00Z` on a new state directory. Do not run two readers against the same state. To unload the schedule and keep the evidence use `python3.11 scripts/install_daily_catalog.py --remove --apply`.

## Interpret a run

The reader walks lastModified in descending order with an overlap of two hours. It keeps the next page cursor and original start time until the scan crosses the previous watermark. While catching up it also checks recent releases. The daily trending sample uses the first 1,000 results with positive scores. Watch-list publishers, tracked IDs, eligible variants and tier candidates receive priority. A per-run page and detail budget limits traffic. Older candidates get a share of each run.

- `REVIEW.md` summarizes the newest 40 candidates and confirmed weight hash changes.
- `status.json` records the last attempt, coverage watermark, catch-up flag, pending metadata, unavailable entries and counts. A completed listing window does not mean all detail requests finished.
- `additions.jsonl` holds candidate batch inputs. A link-only verdict stays link only. Signed candidates still need the normal header, hash, duplicate, provenance and signature checks.
- `revisions.jsonl` pairs an older pin with a proposed entry. Weight comparison covers available LFS weight SHA-256 sets. Unknown means the evidence is insufficient. A matching set can still hide a changed config, filename or license.
- `review.jsonl` contains review reasons, including missing parents, held content and recent exclusions. A batch never overrides a human audit.
- `state.json` retains pending records and cursor progress. Treat upstream names and metadata as untrusted. Read the local logs if the status has an error, has gone stale, or the pending count keeps rising. Check API availability, the interpreter path, disk space and rate limits. Preserve the previous watermark when retrying. Unavailable details may need a fresh scan.

## Stage an addition

Review the exact publisher, revision, model purpose, files, lineage, terms and classification. Use a clean release worktree and a fresh date-based batch name. Supply the exact 40-character SHA in place of the example placeholder.

```sh
python3.11 scripts/stage_daily_catalog.py daily-20261213 'org/model@FULL_SHA' --state-dir "$state"
```

Repeat with `--apply` after checking the preview. The command re-evaluates policy and writes one new file under `catalog/_audit/batches/`, consumed by `build_catalog.py`. It refuses stale selections, duplicates, existing batch names and revision replacements. For a revision, review the old pin and update its original batch or manual audit record in a dedicated change. Check the license again even if the weight hashes match.

Use the normal release process for manifest generation, signing, validation, catalog and device overlays, static pages, API data, registry and cache refresh. Verify the published commit, signature and source availability in each client. Retain the previous signed release for rollback. Reinstall the reader from the new baseline.

## Cloudflare option

[Scheduled discovery](../discovery/README.md) separates persistent feed collection from review. Use the cloud journal reader after the Worker is verified. The scheduled Worker records public metadata only. Publication, policy classification and signature verification stay with the release process.
