# Automatic publisher links

This Cloudflare Worker consumes the private discovery journal. It writes only to publication tables in the discovery database. No model download, inference, signing key, subscription, account data, or local scheduler is involved. The public pages display publisher links separately from the signed catalog. Applications and the CLI continue using the reviewed release.

Each minute the Worker enqueues up to four journal pages and reviews one due lab revision. It checks that the public source still points to that SHA and reads its pinned README. The first automatic set is limited to watchlisted labs with a supported task, a permissive license tag, and Safetensors weights with hashes. Ambiguous ancestry, gated files, flagged content, insufficient metadata and known IDs stay out. IDs and weight sets are compared against the release baseline. A newer publisher commit replaces a link only after passing the same checks. Signed pins remain fixed. Links expire after 72 hours without a successful check. Existing links are rechecked after 24 hours. The regular release process remains responsible for review, promotion and signing.

## Rollout

Use an approved release checkout with the full catalog, manifests and both applicable takedown lists. Run the isolated publication tests with Node 24+. Start with no public routes. Copy wrangler.toml to wrangler.local.toml and use the existing freeweights-discovery D1 ID. Keep generated SQL private and never commit the runtime configuration. Run from publication on the release runner.

```sh
umask 077
python3.11 policy.py > policy.sql.private
wrangler d1 execute freeweights-discovery --remote --config wrangler.local.toml --file schema.sql
wrangler d1 execute freeweights-discovery --remote --config wrangler.local.toml --file policy.sql.private
wrangler deploy --config wrangler.local.toml --no-bundle --dry-run
wrangler deploy --config wrangler.local.toml --no-bundle
```

Check publication_state.seq against discovery_state.version, group publication_jobs by reason, and inspect publication_links before enabling the public routes. Check CPU time, upstream throttling and D1 quotas. A sequence gap stops ingestion until journal coverage is restored. Verify existing zone routes first. Do not replace the broad site Worker or static bypasses. After approval add the following top-level routes to the runtime configuration, preview, and deploy. Verify existing home and catalog content, /releases/ search and pagination, the pinned upstream URLs and the signed API.

```toml
routes = [
  { pattern = "freeweights.allternit.com/", zone_name = "allternit.com" },
  { pattern = "freeweights.allternit.com/alt.freeweights/", zone_name = "allternit.com" },
  { pattern = "freeweights.allternit.com/releases/*", zone_name = "allternit.com" }
]
```

## Operations

On each catalog or policy change, regenerate the private seed and reapply it before exposing the new baseline. Seeding clears existing links for revalidation. For a takedown insert a permanent key into publication_holds immediately, then update the normal blocklists. The key is `id:` followed by SHA-256 of the lowercase UTF-8 repository ID, or `hash:` followed by the lowercase weight digest. Held rows are filtered on read. In an emergency set publication_state.ready to 0 to suppress all links and pause processing. To roll back, remove only the publisher routes and its cron through the authorized deployment process. Preserve the discovery Worker and journal.


## Select a release batch

On the authorized release runner, use the full release checkout and both applicable takedown lists. Preview from the repository root with read access to the discovery database.

```sh
python3.11 scripts/promote_publications.py daily-YYYYMMDD --cloud-journal "$(command -v wrangler)"
```

Replace YYYYMMDD with the release date. The selector reads the current checked jobs from D1, excludes held and expired candidates, retrieves pinned metadata and applies the catalog classifier again. It requires a trusted publisher, a permissive base model, matching license and task, and the same Safetensors weight hashes. Existing catalog and batch IDs stay out. Revisions of signed entries remain in the separate discovery review queue.

After reviewing the preview, repeat with `--apply` to create a new JSONL input in `catalog/_audit/batches/`. The second run selects afresh. Check its output and the diff before release. A hold or changed link during staging cancels the write. No eligible rows means no file. An existing file is never overwritten. Use a numeric suffix such as `daily-YYYYMMDD-2` for another batch.

This command has no schedule or signing key. A staged batch is a proposal. Recheck holds before release and discard any withdrawn entries. The regular release still needs format checks, manifest signatures, registry validation and catalog publication before clients can search and download the new entries. Refresh the publication seed after rollout.

## Prepare and verify an approved signed release

Use `scripts/publication_release.py` instead of staging a batch manually when you want the runner to prepare the signed catalog. Use a fresh, disposable checkout of the reviewed release branch on the signing host. Keep both applicable takedown lists current. Keep the receipt, credentials and signing key outside the repository. The public Worker never receives the key.

The preview reads D1 and public metadata. It emits a JSON receipt to standard output and the review digest to standard error. An empty list means no eligible additions.

```sh
umask 077
receipt="${PRIVATE_RELEASE_DIR:?}/publisher-pins.json"
journal="$(command -v wrangler)"
batch="daily-$(date -u +%Y%m%d)"
python3.11 scripts/publication_release.py "$batch" --cloud-journal "$journal" > "$receipt"
```

Review the IDs, revisions, license declarations, tasks, sections and weight fingerprints. Obtain explicit approval for the digest, build, upstream file reads and signing before using the next command. Never pipe the preview digest into approval. The runner selects again and rejects a changed selection. It reads format headers and hashes small non-LFS files. The disposable checkout must start clean with no build cache or pending manifests.

```sh
python3.11 scripts/publication_release.py "$batch" --cloud-journal "$journal" \
  --approve "${REVIEWED_DIGEST:?}" --key "${RELEASE_SIGNING_KEY:?}"
python3.11 scripts/publication_release.py --verify "$receipt"
```

The runner adds only new independent models. It compares all existing catalog rows and manifest hashes with the baseline, checks D1 again, signs new manifests, appends the registry snapshot, verifies signatures and regenerates the device overlay. Device eligibility still depends on supported formats. The runner leaves the result local and does not schedule work, upload, commit or deploy. If any step fails, isolate the failed checkout and restart from a fresh baseline. Partial files must never be published.

Before approved publication, review the diff, check for new holds, and regenerate the site and Worker catalog data through the normal release process. Once the signed objects and updated catalog are public, run the following from the same release checkout.

```sh
python3.11 scripts/publication_release.py --verify "$receipt" --live
```

This checks each exact ID in the public catalog and model search. It compares the served manifest and signature bytes with the locally verified registry entry. A failure means the release is incomplete. Check origin data and caches before promoting the new policy baseline. Revisions of already signed models still use separate review.
