import type { Handler } from '../router';
import { authenticate } from '../auth';
import { authErr, authJson } from '../http';
import { privateReader, readScope } from '../storage/private';
import { parseTree } from '../storage/scan-state';
import { r2Presign } from '../storage/presign';
import { blobKey, readJson, treeKey } from './repo-access';

// Separate from public Hub-compatible routes, which ignore credentials. Only the
// current served head is eligible. Never accept a caller-supplied bucket or key.
export const privateFilesRoute: Handler = async ({ req, env, ctx, url }, m) => {
  const auth = await authenticate(req, env, url.origin, ctx);
  if (auth instanceof Response) return auth;
  const id = m[1];
  const missing = () => authErr(404, 'not_found', 'No accessible repository or file.');
  if (!readScope(auth, id)) return missing();
  const db = env.ACC!;
  const lookup = () => db.prepare(`SELECT r.head_commit AS oid, c.tree_key
    FROM repos r JOIN users u ON u.id=r.owner_user_id
    JOIN commits c ON c.repo_id=r.id AND c.oid=r.head_commit
    WHERE r.id=?1 AND r.source='community' AND r.private=1 AND r.owner_user_id=?2
      AND u.status='active' AND r.status IN ('live','scanning','held') AND c.ref='refs/heads/main'`)
    .bind(id, auth.userId).first<{oid:string;tree_key:string}>();
  const head = await lookup();
  if (!head || head.tree_key !== treeKey(id, head.oid)) return missing();
  const reader = privateReader(env);
  if (!reader || !env.PRIVATE) return authErr(503, 'storage_unavailable', 'Private storage is unavailable.');
  const object = await env.PRIVATE.get(head.tree_key);
  if (!object) return missing();
  const tree = await object.json<{commit:string;files:unknown}>();
  const files = tree?.commit === head.oid ? parseTree(tree) : null;
  if (!files || files.some(f => !Number.isSafeInteger(f.size) || f.size < 0)) return missing();
  if (req.method === 'GET') return authJson({ id, commit: head.oid, files });
  const body = await readJson<{commit?:unknown;path?:unknown}>(req, 8192);
  if (!body || body.commit !== head.oid || typeof body.path !== 'string') return missing();
  const file = files.find(f => f.path === body.path);
  if (!file) return missing();
  const key = blobKey(id, file.sha256);
  const blob = await env.PRIVATE.head(key);
  if (!blob || blob.size !== file.size) return missing();
  const blocked = await db.prepare('SELECT 1 FROM blocked_hashes WHERE sha256=?').bind(file.sha256).first();
  if (blocked || (await lookup())?.oid !== head.oid) return missing();
  const href = await r2Presign(reader, { method: 'GET', bucket: 'private', key, expiresS: 300 });
  // Send the capability in a private JSON response so clients make a separate
  // request without forwarding account credentials to storage.
  return authJson({ commit: head.oid, ...file, href, expires_in: 300 });
};
