import type { Env } from '../types';

// The immediate delete is best effort. Revisit the old ID once outstanding PUT
// URLs expire, including after the owner has reused the name with a fresh ID.
export async function retryPurge(env: Env, nowMs: number): Promise<void> {
  const db = env.ACC!;
  const now = Math.floor(nowMs / 1000);
  const job = await db.prepare(`UPDATE repo_purges SET retry_at=?1+300 WHERE repo_id=(
    SELECT repo_id FROM repo_purges WHERE retry_at<=?1 ORDER BY retry_at LIMIT 1
  ) RETURNING repo_id, private`).bind(now).first<{repo_id:string; private:number}>();
  if (!job || !/^rp_[A-Za-z0-9]+$/.test(job.repo_id)) return;
  const repo = await db.prepare('SELECT source,status,removed_reason,private FROM repos WHERE id=?')
    .bind(job.repo_id).first<{source:string;status:string;removed_reason:string;private:number}>();
  if (repo && (repo.source !== 'community' || repo.status !== 'removed' ||
      !['owner', 'account_deleted'].includes(repo.removed_reason) || repo.private !== job.private)) return;
  const prefix = `repos/${job.repo_id}/`;
  const target = job.private ? env.PRIVATE : env.FW;
  if (!target || !env.QUARANTINE || (job.private && target === env.FW)) return;
  let pending = false;
  for (const bucket of [env.QUARANTINE, target]) {
    const page = await bucket.list({prefix, limit: 500});
    if (page.objects.length) {
      await bucket.delete(page.objects.map(o => o.key));
      pending = true;
    }
    if (page.truncated) pending = true;
  }
  // Require an empty listing from both buckets on a subsequent pass.
  if (!pending) await db.prepare('DELETE FROM repo_purges WHERE repo_id=? AND retry_at=?')
    .bind(job.repo_id, now + 300).run();
}
