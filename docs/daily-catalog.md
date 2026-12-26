# Daily catalog review

The [Cloudflare Worker](../discovery/README.md) is the only scheduled collector. It records public Hugging Face metadata in a private D1 journal. No inference calls or weight downloads are involved. If collection stops, investigate the Worker and D1. There is no laptop fallback.

## Interpret a run

Use the manual release procedure in the Worker guide to set `state` and replay the journal on an authorized release runner. Keep the review directory private. The importer requires D1 and fetches only pinned revision details for policy and weight checks. It never scans listings. Use one reviewer process per state directory.

- `REVIEW.md` summarizes the newest 40 candidates and confirmed weight file changes.
- `status.json` records the last attempt, journal sequence and capture time, pending metadata, unavailable entries and counts. A completed listing window does not mean all detail requests finished.
- `additions.jsonl` holds candidate batch inputs. A link-only verdict stays link only. Signed candidates still need the normal header, hash, duplicate, provenance and signature checks.
- `revisions.jsonl` pairs an older pin with a proposed entry. The weight_files array shows old and new SHA-256 values by path. A rename appears as a removal and an addition. Missing or invalid LFS evidence yields unknown. Matching weights leave configuration, tokenizer, code and license changes to review.
- `review.jsonl` contains review reasons, including missing parents, held content and recent exclusions. A batch never overrides a human audit.
- `state.json` retains pending records and cursor progress. Treat upstream names and metadata as untrusted. Read the release logs if the status has an error, has gone stale, or the pending count keeps rising. Check API availability, the interpreter path, disk space and rate limits. Preserve the previous watermark when retrying. Unavailable details may need a fresh scan.

## Stage an addition

Review the exact publisher, revision, model purpose, files, lineage, terms and classification. Use a clean release worktree and a fresh date-based batch name. Supply the exact 40-character SHA in place of the example placeholder.

```sh
python3.11 scripts/stage_daily_catalog.py daily-20261213 'org/model@FULL_SHA' --state-dir "$state"
```

Repeat with `--apply` after checking the preview. The command re-evaluates policy and writes one new file under `catalog/_audit/batches/`, consumed by `build_catalog.py`. It refuses stale selections, duplicates, existing batch names and revision replacements. For a revision, review the old pin and update its original batch or manual audit record in a dedicated change. Check the license again even if the weight hashes match.

Use the normal release process for manifest generation, signing, validation, catalog and device overlays, static pages, API data, registry and cache refresh. Verify the published commit, signature and source availability in each client. Retain the previous signed release for rollback.

## Review an existing signed model

Use the full old and proposed commits from the revision queue. Run from the checkout root with current takedown lists. The command reads upstream metadata, verifies the prior signature against the registry, checks the live registry, current publisher head and active publication holds, and repeats classification. It writes a proposed patch to standard output and the evidence to standard error.

```sh
umask 077
python3.11 scripts/review_revision.py "$repo" "$old_sha" "$new_sha" --cloud-journal "$wrangler" > "$private_dir/revision.patch"
git apply --check "$private_dir/revision.patch"
```

Review both outputs. The patch replaces exactly one original batch row and retains its wave. It leaves the working tree and signed release untouched. Only permissive base models with hashed Safetensors weights and stable policy fields qualify. Ambiguous sources, manual audits, changed lineage and incomplete weight evidence require separate investigation. Never append the same ID to an additions batch. Recheck holds, file safety and duplicates before approving any replacement. Regenerate history and verify the published search commit after release.

### Stage a reviewed replacement

After explicit approval of the revision evidence, use a clean disposable checkout on the live registry. Run `python3.11 scripts/stage_revision.py "$repo" "$old_sha" "$new_sha" --cloud-journal "$wrangler" --approve "$approval_digest"`. Use the revision digest from review_revision.py. It binds the original manifest, both commits, policy fields, weight fingerprint and changed paths. The tool rechecks holds on old and new weights, refuses an existing replacement fingerprint, requires fresh publisher approval outside the watchlist and applies the regenerated patch to one original batch. It leaves the index, signed files and deployed catalog unchanged. Recheck header safety and obtain separate release approval before building and signing. Never send this digest to the additions signer.

### Prepare and sign one replacement

Start with a fresh, clean disposable checkout matching the live signed registry, both current takedown lists and a private working directory. Leave the source batch untouched. If you ran stage_revision.py, start again in a separate checkout. Repeat review_revision.py after a tool update. A failed discovery page, pending retry or stale successful page blocks preparation and signing.

Obtain approval for the exact source digest, file reads and local preparation. This step fetches pinned metadata, reads non-LFS files and checks weight headers. It writes a private cache and an unsigned bundle.

```sh
umask 077
prepare_revision() {
  python3.11 scripts/release_revision.py "$repo" "$old_sha" "$new_sha" \
    --cloud-journal "$wrangler" --approve "$approval_digest" "$@"
}
prepare_revision
```

Review .pending/revision.json against the printed signing digest. Inspect every file addition, removal, hash and size change, license evidence, download origin, catalog row, original batch patch and registry baseline. Obtain independent signing approval for those exact bytes. Keep the key and approvals on the authorized runner.

```sh
prepare_revision --sign "$signing_digest" --key "$key_path"
python3.11 scripts/publication_release.py --verify .pending/pins.json
```

The signer checks the current publisher head, both sets of holds, signatures and the one-ID registry change. A failure after local writes can leave partial output. Discard that disposable checkout and repeat review on a clean baseline. Never publish a failed run or commit the private cache or bundle.

After separate Git approval, record the signed revision and regenerate the history overlay with scripts/history_index.py from the complete release history. With build approval, generate Worker and site outputs and run scripts/check_publication_bundle.py with the output root, .pending/pins.json and the printed verification receipt digest. The additions-only publication_delta.py cannot refresh revision policy. Review old and new policy keys, cache invalidation and rollback separately. Obtain production approval before any writes. Verify the live receipt, search, commits/main, prior history and pinned file downloads on each client.

### Recover missed revision observations

Use a verified checkout matching production. Choose the retained sequence interval in discovery_pages. For example, run the following with a private directory outside the repository and a new output name.

```sh
python3.11 scripts/replay_revisions.py --first "$first" --last "$last" \
  --cloud-journal "$wrangler" --output "$private_dir/replay.json"
```

The reader checks for missing pages and ranks observations by upstream modification time, then sequence. It leaves the live cursor and revision table untouched. A different commit can be an old history entry or a metadata change. Verify the current upstream head and repeat the full single-model review. A replay report grants no permission to read files or sign.

### Refresh duplicate detection after a replacement

Keep the previous signed checkout intact. In the released checkout, after verifying production and generating the distribution files, preview the narrow policy change privately.

```sh
umask 077
python3.11 scripts/revision_policy.py "$previous_root" "$signing_digest" "$receipt_digest" \
  --cloud-journal "$wrangler" > "$private_dir/revision-policy.sql"
```

The tool checks the previous signed snapshot, the single manifest change, approved bundle, current publisher, holds, Worker and site outputs, live registry and search. Review SQL separately before applying it. It preserves the old set key and adds the new set only if the previous set and both model identifiers remain present. Check for four keys after a weight change or three for unchanged weights. Stop and reconcile any mismatch. A later full policy reseed derives its keys from the current snapshot. Review retired fingerprints separately before such a reseed.
