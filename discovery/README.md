# Freeweights scheduled discovery

This standalone JavaScript Worker polls public Hugging Face metadata. It has a cron trigger and a dedicated D1 binding. It has no HTTP handler, model weights, API tokens, inference calls, account database, release key or permission to deploy the site.

## Contract

Each minute the scheduler does at most one listing request. It checks recently modified repositories, the daily top 1,000 trending records and historical changes back to 15 November 2026. Once current, recent scans start 15 minutes after the previous window completes. Crawling a large window takes multiple ticks. History fills unused slots. The cursor and page write advance together. Repeated ticks are idempotent. Rate limits back off, expired cursors retry and failures preserve the previous checkpoint.

D1 stores a private ring of 12,000 pages, each capped at 24 KiB and 80 items. Each item holds the publisher/repository ID, SHA, modification time in milliseconds, downloads, likes, a variant flag and trending score. The journal records untrusted discovery inputs. It contains unreviewed IDs and must stay private. It is separate from public catalog files. Only the normal release process can promote a model.

One trigger means up to 1,440 scheduled executions a day. Each tick reads one state row and a non-idle tick inserts one page, updates one state row and deletes at most one old page. A full ring contains at most 281.25 MiB of JSON plus database overhead. Check account-wide capacity, database size, CPU and failures before rollout. The free Workers CPU budget is 10 ms per tick. No paid upgrade is part of this setup. See [Workers limits](https://developers.cloudflare.com/workers/platform/limits/) and [D1 limits](https://developers.cloudflare.com/d1/platform/limits/).

## Preview and rollout

Review the dedicated database, the free plan, available cron slots and the Worker name before creating anything. Keep the Mac reader running until verification. Use the authorized account and a local Wrangler installation with metrics disabled. From this directory after approval:

```sh
export WRANGLER_SEND_METRICS=false
wrangler d1 create freeweights-discovery
cp wrangler.toml wrangler.local.toml
# Set database_id in wrangler.local.toml to the newly returned ID.
wrangler d1 execute freeweights-discovery --config wrangler.local.toml --remote --file=schema.sql
wrangler deploy --config wrangler.local.toml --no-bundle
```

Verify that no public route was created. Check two distinct successful ticks and replay the journal before unloading the Mac poller. The cron schedule may take time to propagate.

```sh
wrangler d1 execute freeweights-discovery --config wrangler.local.toml --remote --command "SELECT version,last_tick,json_extract(progress,'$.lastSuccess') AS success,json_extract(progress,'$.lastError') AS error FROM discovery_state"
wrangler d1 execute freeweights-discovery --config wrangler.local.toml --remote --command "SELECT seq,feed,json_array_length(payload) AS items FROM discovery_pages ORDER BY seq DESC LIMIT 5"
```

## Release review

From the repository root use the same private state directory on each review. The cloud journal can be consumed from any approved machine with the correct Cloudflare access and state. The example uses the Mac reader's existing review directory. Stop its timer only after cloud verification.

```sh
state="$HOME/Library/Application Support/Freeweights/daily"
python3.11 scripts/daily_catalog.py --cloud-journal "$(command -v wrangler)" --state-dir "$state" --pages 500 --details 220
```

This command reads D1 pages in sequence, reuses the existing private backlog and requests pinned metadata for policy and weight-hash checks. It skips Hugging Face listing requests. Read REVIEW.md and status.json. Continue until journal_seq reaches the cloud version. Review at least weekly during catch-up. At maximum throughput the ring covers a little over eight days. If a gap is reported, recover the missing dates with the direct reader before advancing to the earliest retained page. Never silently reset a cursor.

See [the release guide](../docs/daily-catalog.md) for approval and staging. To roll back, re-enable the Mac reader from a reviewed checkout, then disable the cloud schedule with approval. Retain the journal until coverage is reconciled.
