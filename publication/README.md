# Automatic publisher links

This Cloudflare Worker consumes the private discovery journal. It writes only to publication tables in the discovery database. No model download, inference, signing key, subscription, account data, or local scheduler is involved. The public pages display publisher links separately from the signed catalog. Applications and the CLI continue using the reviewed release.

Each minute the Worker enqueues up to four journal pages and reviews one due lab revision. It checks that the public source still points to that SHA and reads its pinned README. The automatic set is limited to watchlisted labs and individually reviewed revisions with a supported task, a permissive license tag, and Safetensors weights with hashes. Ambiguous ancestry, gated files, flagged content, insufficient metadata and known IDs stay out. IDs and weight sets are compared against the release baseline. A newer publisher commit replaces a link only after passing the same checks. Signed pins remain fixed. Links expire after 72 hours without a successful check. Existing links are rechecked after 24 hours. The regular release process remains responsible for review, promotion and signing.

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

Replace YYYYMMDD with the release date. The selector reads the current checked jobs from D1, excludes held and expired candidates, retrieves pinned metadata and applies the catalog classifier again. It requires a watchlisted publisher or an individually reviewed revision, a permissive base model, matching license and task, and the same Safetensors weight hashes. Existing catalog and batch IDs stay out. Revisions of signed entries remain in the separate discovery review queue.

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

## Recurring private review

Run the metadata review on an authorized release runner with read access to the discovery journal. It needs the catalog checkout and both current takedown lists. Keep the private list outside the checkout. The default is `~/.config/freeweights/blocklist-private.json`. Set `FREEWEIGHTS_PRIVATE_BLOCKLIST` to use the authoritative copy elsewhere. Never create an empty placeholder to clear a failed review.

An example daily cron entry follows. Substitute the runner's absolute paths. Enable only after checking a manual run and arranging failure alerts. The review process needs no signing credential.

```cron
15 6 * * * cd /srv/freeweights && /usr/bin/python3.11 scripts/publication_review.py --cloud-journal /usr/local/bin/wrangler --state-dir /var/lib/freeweights/review
```

Read the private `review.json` for the UTC batch, check time, eligible pins and excluded IDs. The directory must be accessible only by the runner account. An exclusive lock prevents overlapping writers. A new attempt replaces the prior report with a running state. Investigate an error exit, a stuck run or a report older than the schedule. An empty selection is a successful check. Missing policy yields a provisional count and no digest. Never feed a digest directly to the signer.

The reviewer stops if the publisher is paused, more than four journal pages behind, ahead of the collector or the last collector tick is over 15 minutes old. Check clock skew and the two Worker schedules before retrying. Both review and signing compare upstream default heads to the pinned metadata and recheck D1 holds. A changed upstream head invalidates the selection. Refresh discovery and repeat review. For an accepted review, regenerate the standalone receipt using the release procedure above and compare its digest with the reviewed selection. The report itself is not a verification receipt.

For recovery, retain the previous catalog, signed registry, manifests, signatures and client indexes together. Stop publication on a mismatch. Restore only an approved release that complies with current holds. Verify search returns the exact signed commit before refreshing publication policy. A lost or suspect signing key requires suspending releases and coordinating trust changes across clients. This command cannot rotate a trust root.

## Review one release outside the watchlist

The default `policy/reviewed-publications.json` is an empty array. After a human verifies publisher identity, provenance, terms and safety, add one object with `id` set to the exact upstream repository and `sha` set to its full lowercase commit. Only one commit per repository is allowed. This authorizes metadata checks for the named revision. It grants no publisher-wide trust or signing approval.

Regenerate and review the policy seed and apply it through the approved rollout. A matching queued job becomes due again. For a repository absent from the queue, the next matching discovery event enqueues it. The Worker still requires 1,000 downloads or 200 likes outside the watchlist, the permitted license, a substantial card and hashed Safetensors weights. All normal holds, duplicate checks and classifier rules apply. A new commit requires fresh review. Remove the entry and refresh policy to revoke it. Use a publication hold for immediate withdrawal.

## Check the local publication files

After an authorized release build, use the same signed checkout and the reviewed receipt. Set `release` to the checkout root, `receipt` to the JSON pin array, and `digest` to the approved review digest. Keep the reviewed takedown lists available. The checks read the generated Worker data, public search shards and cards, detail pages, R2 manifests, signatures and ledger. They do not publish files or run the Worker.

```sh
umask 077
python3.11 scripts/check_publication_bundle.py "$release" "$receipt" "$digest"
python3.11 scripts/publication_delta.py "$release" "$receipt" "$digest" > "$private_dir/catalog-delta.sql.private"
```

For additions only, compare the generated policy keys with the difference between the current D1 policy and a complete fresh seed. If the difference contains anything else, stop and review it. This narrow update adds listed IDs, ID hashes and weight fingerprints, then retires publisher links for the exact ID and commit pairs. It preserves holds, other jobs, newer links and the discovery cursor. Apply only after approval and successful live verification of the signed release. Recheck the active jobs and policy immediately before the update. An interrupted update can be repeated for the same verified receipt. Do not run the full reseed and the narrow update together.

## When production is ahead of main

Use the signed release commit that matches the public registry head. The preview, recurring review and signer compare the local head and signature with the public copies. A mismatch or unavailable registry stops approval. Check the deployed version and any pending release PR before retrying. Never use a clean but older main branch to create another snapshot at the same sequence. Repeat the comparison after a cache refresh if a rollout is still propagating.

## Existing catalog revisions

Apply the additive publication/schema.sql before upgrading the publisher Worker. The new publication_revisions table records the latest observed commit for each listed repository in the same transaction as the journal cursor. It begins with new observations after rollout. For older changes, use the retained journal and the daily catalog procedure. Rolling back the Worker leaves the table unused. Do not reset the shared cursor.

Add --revisions to the private review command after rollout. The revisions field in review.json compares those observations to the registry snapshot and local manifest bytes. A null field means collection was skipped. An empty array means no differing signed pins were observed. The status and approval digest cover additions only. Check the revisions field even when additions are empty. These observations still need current upstream, license, duplicate, hold and file checks under docs/daily-catalog.md. They never replace signed entries or appear in public publisher links.

## Offline recovery and planned rotation

Restore the release ledger, catalog and manifests into an isolated directory. Supply a trusted public key from outside that directory and the registry entry hash from an independently retained release receipt. Run `python3.11 scripts/check_recovery.py "$restored" --trusted-key "$trusted" --checkpoint "$entry_hash"`. This checks the signed chain, latest snapshot, catalog membership, manifest hashes and each signature. It cannot recover a lost secret or authorize rollback. Reconcile current holds, later removals, search and distribution before any restore.

For a planned transition, keep the current key and the independently checked successor on separate protected systems. The proposed keys.json document uses sorted indented JSON with two spaces and a final newline. It contains integer sequence, starts and retires (UTC Unix seconds, 90 days apart), and previous and next (base64 minisign public key lines). Each custodian signs the identical document offline. Store the signatures beside it with .previous.minisig and .next.minisig suffixes. Use the expected next sequence from the operator record.

```sh
python3.11 scripts/check_key_transition.py keys.json --current "$trusted" --successor "$successor" --sequence "$expected"
```

This checks the proposed files only. Keep publication paused for a compromised or missing key. Do not trust a replacement delivered by the compromised channel. Require an independently authenticated client update, revocation and recovery drill before retiring a key. Existing clients still pin the original key.

## Independent publisher shortlist

On the private runner, use `umask 077` and redirect `python3.11 scripts/publisher_candidates.py --cloud-journal "$wrangler"` to a private file. The defaults screen up to 20 repositories in the latest 40 pages. The report is provisional if either takedown list is unavailable. Verify identity, upstream authorship, license, training status and custom code before considering an exact commit exception. The tool cannot grant trust, stage or sign a release.

## Replacing signed weights

Use the [single-revision procedure](../docs/daily-catalog.md#prepare-and-sign-one-replacement) for an existing ID. Each release needs a fresh review against the live baseline, approval for preparation and a separate signing digest for the complete file changes. Publication has its own approval. Keep scheduled discovery read-only with respect to signing keys. A fresh tick only qualifies when discovery recorded a successful page on that tick and cleared its error and retry state.
