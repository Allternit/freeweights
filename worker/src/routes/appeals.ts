import { authenticate } from '../auth';
import { authErr, authJson } from '../http';
import type { Handler } from '../router';
import { newId, readJson } from './repo-access';

// One appeal per immutable removal event. A report is a review request, never a restore.
export const appealRoute: Handler = async ({ req, env, ctx, url }, match) => {
  const c = await authenticate(req, env, url.origin, ctx);
  if (c instanceof Response) return c;
  const post = req.method === 'POST';
  if (!c.scopes.includes('freeweights.write') && (post || !c.scopes.includes('freeweights.read'))) {
    return authErr(403, 'insufficient_scope', 'Use an account key with the appropriate Freeweights scope.');
  }
  const db = env.ACC!;
  const repo = match[1];
  const missing = () => authErr(404, 'not_found', 'No eligible removal or appeal found.');
  // Only the latest removal can be queried. After restoration, expose the owner's
  // existing receipt without opening a new appeal or disclosing internal review notes.
  if (!post) {
    const receipt = await db.prepare(`SELECT p.id,p.status,p.created_at,p.updated_at FROM reports p
      JOIN repos r ON r.id=?1 JOIN users u ON u.id=r.owner_user_id
      WHERE r.source='community' AND r.owner_user_id=?2 AND u.status<>'deleted'
        AND (r.status<>'removed' OR r.removed_reason NOT IN ('csam','owner','account_deleted'))
        AND p.reporter_user_id=?2 AND p.target_type='repo'
        AND p.target_id='appeal:'||r.id||':'||(SELECT MAX(a.id) FROM audit_log a
          WHERE a.target_type='repo' AND a.action='repo.remove' AND a.target_id=r.id)`)
      .bind(repo, c.userId).first();
    return receipt ? authJson(receipt) : missing();
  }
  const event = await db.prepare(`SELECT a.id, a.created_at FROM audit_log a
    JOIN repos r ON r.id=a.target_id JOIN users u ON u.id=r.owner_user_id
    WHERE a.target_type='repo' AND a.action='repo.remove' AND a.target_id=?1
    AND r.source='community' AND r.owner_user_id=?2 AND u.status<>'deleted'
    AND r.status='removed' AND r.removed_reason NOT IN ('csam','owner','account_deleted')
    ORDER BY a.id DESC LIMIT 1`).bind(repo, c.userId).first<{id:number;created_at:string}>();
  if (!event) return missing();
  const target = `appeal:${repo}:${event.id}`;
  const lookup = () => db.prepare(`SELECT id,status,created_at,updated_at FROM reports
    WHERE reporter_user_id=?1 AND target_type='repo' AND target_id=?2`)
    .bind(c.userId, target).first<{id:string;status:string;created_at:string;updated_at:string}>();
  const current = await lookup();
  if (current) return authJson(current);
  const b = await readJson<{body?:unknown}>(req, 32 * 1024);
  if (typeof b?.body !== 'string' || !b.body.trim() || b.body.length > 5000) {
    return authErr(400, 'bad_request', 'Explain the appeal in 1 to 5000 characters.');
  }
  // Recheck ownership, age and decision in the same SQLite statement as the insert.
  await db.prepare(`INSERT INTO reports(id,reporter_user_id,target_type,target_id,reason_class,body)
    SELECT ?1,?2,'repo',?3,'other',?4 FROM repos r JOIN users u ON u.id=r.owner_user_id
    JOIN audit_log a ON a.target_id=r.id AND a.id=?5
    WHERE r.id=?6 AND r.owner_user_id=?2 AND u.status<>'deleted' AND r.source='community'
    AND r.status='removed' AND r.removed_reason NOT IN ('csam','owner','account_deleted')
    AND a.action='repo.remove' AND a.target_type='repo'
    AND julianday('now')-julianday(a.created_at) BETWEEN 0 AND 30
    AND NOT EXISTS (SELECT 1 FROM audit_log WHERE target_type='repo' AND target_id=r.id
                    AND action IN ('repo.remove','repo.restore') AND id>a.id)
    AND NOT EXISTS (SELECT 1 FROM reports WHERE reporter_user_id=?2 AND target_type='repo' AND target_id=?3)`)
    .bind(newId('rpt_'),c.userId,target,b.body.trim(),event.id,repo).run();
  const saved = await lookup();
  return saved ? authJson(saved) : authErr(409, 'appeal_unavailable', 'The decision changed or the 30-day appeal window has closed.');
};
