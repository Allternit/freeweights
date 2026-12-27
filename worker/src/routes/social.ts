import type { Ctx, Handler } from '../router';
import { authErr, authJson, seg } from '../http';
import { caller, kindOf, newId, readJson } from './repo-access';
import { d1 } from '../pause';
import { ROWS } from '../catalog';
import { takenDownIds } from '../db';

const missing = () => authErr(404, 'not_found', 'No public profile or repository.');
const unavailable = () => authErr(503, 'accounts_not_configured', 'Accounts are unavailable.');
const active = "status='active'";
const userFields = "u.handle AS user,u.name AS fullname,u.avatar_url AS avatarUrl,'user' AS type";
const visible = `r.private=0 AND r.gated='off' AND r.status IN ('live','scanning','held')
  AND (r.source='catalog' OR (r.head_commit IS NOT NULL AND (
    EXISTS (SELECT 1 FROM users WHERE id=r.owner_user_id AND status='active') OR
    EXISTS (SELECT 1 FROM orgs WHERE id=r.owner_org_id AND status='active'))))`;

function page(url: URL) {
  const offset = Number(url.searchParams.get('offset') ?? 0);
  return Number.isSafeInteger(offset) && offset >= 0 ? offset : null;
}
function list(url: URL, offset: number, rows: unknown[], more = rows.length > 100) {
  const next = new URL(url.pathname, url.origin);
  if (url.searchParams.has('user')) next.searchParams.set('user', url.searchParams.get('user')!);
  next.searchParams.set('offset', String(offset + 100));
  return authJson(rows.slice(0, 100), 200, more ? {link: `<${next}>; rel="next"`} : {});
}
async function actor(c: Ctx) {
  const a = await caller(c.req, c.env, c.url, c.ctx);
  if (a instanceof Response) return a;
  if (!a.scopes.includes('freeweights.write') && !(c.req.method === 'GET' && a.scopes.includes('freeweights.read'))) {
    return authErr(403, 'insufficient_scope', 'An account-wide credential is required.');
  }
  const user = await c.env.ACC!.prepare("SELECT id,handle FROM users WHERE id=? AND status='active'")
    .bind(a.userId).first<{id:string;handle:string}>();
  return user ?? authErr(403, 'forbidden', 'An active Freeweights profile is required.');
}

const following = `SELECT 'user' AS type,u.handle AS name FROM follows f JOIN users u ON u.id=f.followee_user_id
  WHERE f.follower_id=?1 AND u.status='active'
  UNION ALL SELECT 'org',o.slug FROM follows f JOIN orgs o ON o.id=f.followee_org_id
  WHERE f.follower_id=?1 AND o.status='active'`;

export const followsRoute: Handler = c => d1(async () => {
  const a = await actor(c);
  if (a instanceof Response) return a;
  const db = c.env.ACC!;
  if (c.req.method === 'GET') {
    const offset = page(c.url);
    if (offset === null) return authErr(400, 'bad_request', 'Invalid offset.');
    const who = await db.prepare("SELECT id FROM users WHERE handle=? AND status='active'")
      .bind(c.url.searchParams.get('user') ?? a.handle).first<{id:string}>();
    if (!who) return missing();
    return list(c.url, offset, (await db.prepare(following + ' ORDER BY name COLLATE NOCASE LIMIT 101 OFFSET ?2')
      .bind(who.id, offset).all()).results);
  }
  const target = (await readJson<{target?:{type?:unknown;name?:unknown}}>(c.req, 4096))?.target;
  if (!target || (target.type !== 'user' && target.type !== 'org') || typeof target.name !== 'string') {
    return authErr(400, 'bad_request', 'Supply target type and name.');
  }
  const org = target.type === 'org';
  const column = org ? 'followee_org_id' : 'followee_user_id';
  const lookup = `SELECT id FROM ${org ? 'orgs WHERE slug' : 'users WHERE handle'}=?2 AND ${active}`;
  const subject = await db.prepare(lookup.replace('?2', '?')).bind(target.name).first<{id:string}>();
  if (!subject) return missing();
  if (!org && subject.id === a.id) return authErr(400, 'bad_request', 'Cannot follow yourself.');
  const add = c.req.method === 'POST';
  const guard = `id=?3 AND EXISTS (SELECT 1 FROM users WHERE id=?1 AND ${active})`;
  const sql = add ? `INSERT OR IGNORE INTO follows(follower_id,${column}) SELECT ?1,id FROM (${lookup}) WHERE ${guard}`
    : `DELETE FROM follows WHERE follower_id=?1 AND ${column} IN (SELECT id FROM (${lookup}) WHERE ${guard})`;
  const [, result] = await db.batch<{linked:number}>([
    db.prepare(sql).bind(a.id, target.name, subject.id),
    db.prepare(`SELECT EXISTS(SELECT 1 FROM follows WHERE follower_id=?1 AND ${column}=?2) AS linked`).bind(a.id,subject.id),
  ]);
  if (Boolean(result.results[0]?.linked) !== add) return missing();
  return authJson({following:add});
});

export const profileRoute: Handler = (c,m) => d1(async () => {
  const db = c.env.ACC;
  if (!db) return unavailable();
  const org = m[1] === 'organizations';
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,41}$/.test(m[2])) return missing();
  const offset = page(c.url);
  if (offset === null) return authErr(400, 'bad_request', 'Invalid offset.');
  const who = await db.prepare(org
    ? "SELECT id,slug AS name,name AS fullname,avatar_url AS avatarUrl,description AS details,verified FROM orgs WHERE slug=? AND status='active'"
    : "SELECT id,handle AS user,name AS fullname,avatar_url AS avatarUrl,bio AS details,created_at AS createdAt FROM users WHERE handle=? AND status='active'")
    .bind(seg(m[2])).first<{id:string;verified?:number}>();
  if (!who) return missing();
  const {id,verified,...fields} = who;
  const followers = `FROM follows f JOIN users u ON u.id=f.follower_id WHERE f.${org ? 'followee_org_id' : 'followee_user_id'}=?1 AND u.status='active'`;
  const members = "FROM org_members o JOIN users u ON u.id=o.user_id WHERE o.org_id=?1 AND u.status='active'";
  if (m[3] === 'overview') {
    const counts = await db.prepare(`SELECT COUNT(*) FILTER(WHERE r.kind='model') AS numModels,
      COUNT(*) FILTER(WHERE r.kind='dataset') AS numDatasets, COUNT(*) FILTER(WHERE r.kind='app') AS numSpaces,
      (SELECT COUNT(*) ${followers}) AS numFollowers,
      ${org ? `(SELECT COUNT(*) ${members}) AS numMembers` : `(SELECT COUNT(*) FROM (${following})) AS numFollowing`}
      FROM repos r WHERE r.${org ? 'owner_org_id' : 'owner_user_id'}=?1 AND ${visible}`).bind(id).first();
    return authJson({...fields, ...counts, ...(org ? {type:'org', isVerified:verified === 1} : {type:'user'})});
  }
  if (m[3] === 'likes') {
    const rows = await db.prepare(`SELECT l.created_at AS createdAt,r.source,r.namespace||'/'||r.name AS name,r.kind AS type
      FROM likes l JOIN repos r ON r.id=l.repo_id WHERE l.user_id=?1 AND ${visible}
      ORDER BY l.created_at DESC,r.id LIMIT 101 OFFSET ?2`).bind(id,offset).all<{createdAt:string;source:string;name:string;type:string}>();
    const removed = await takenDownIds(c.env);
    const shown = rows.results.slice(0,100).filter(r => r.source !== 'catalog' || (ROWS.has(r.name) && !removed.has(r.name)))
      .map(({createdAt,name,type}) => ({createdAt,repo:{name,type}}));
    return list(c.url,offset,shown,rows.results.length > 100);
  }
  const source = m[3] === 'members' ? members : m[3] === 'followers' ? followers :
    "FROM follows f JOIN users u ON u.id=f.followee_user_id WHERE f.follower_id=?1 AND u.status='active'";
  return list(c.url,offset,(await db.prepare(`SELECT ${userFields} ${source} ORDER BY u.handle LIMIT 101 OFFSET ?2`).bind(id,offset).all()).results);
});

export const likesRoute: Handler = (c,m) => d1(async () => {
  const read = ['GET','HEAD'].includes(c.req.method);
  const a = read ? null : await actor(c);
  if (a instanceof Response) return a;
  const db = c.env.ACC;
  if (!db) return unavailable();
  const kind = kindOf(m[1]);
  if (![m[2],m[3]].every(v => /^[A-Za-z0-9_.-]+$/.test(v))) return missing();
  const ns = m[2], name = m[3], key = ns + '/' + name;
  if (!kind || ns.includes('/') || name.includes('/')) return missing();
  const catalog = ROWS.get(key);
  const indexed = catalog && (catalog.kind === 'dataset' ? 'dataset' : 'model') === kind;
  if (indexed && (await takenDownIds(c.env)).has(key)) return missing();
  if (indexed && c.req.method === 'POST') {
    await db.prepare(`INSERT INTO repos(id,kind,source,namespace,name,status)
      VALUES(?,?,'catalog',?,?,'live') ON CONFLICT(kind,namespace,name) DO NOTHING`)
      .bind(newId('rp_'),kind,ns,name).run();
  }
  const repo = await db.prepare(`SELECT r.id,r.source FROM repos r WHERE r.kind=? AND r.namespace=? AND r.name=? AND ${visible}`)
    .bind(kind,ns,name).first<{id:string;source:string}>();
  if (!repo && indexed && read) return authJson([]);
  if (!repo && indexed && c.req.method === 'DELETE') return authJson({liked:false});
  if (!repo || (repo.source === 'catalog') !== !!indexed) return missing();
  if (!a) {
    const offset = page(c.url);
    if (offset === null) return authErr(400, 'bad_request', 'Invalid offset.');
    return list(c.url,offset,(await db.prepare(`SELECT ${userFields} FROM likes l JOIN users u ON u.id=l.user_id
      WHERE l.repo_id=? AND u.status='active' ORDER BY u.handle LIMIT 101 OFFSET ?`).bind(repo.id,offset).all()).results);
  }
  const add = c.req.method === 'POST';
  const [, , state] = await db.batch<{liked:number}>([
    add ? db.prepare(`INSERT OR IGNORE INTO likes(user_id,repo_id) SELECT ?1,r.id FROM repos r
      WHERE r.id=?2 AND ${visible} AND EXISTS (SELECT 1 FROM users WHERE id=?1 AND status='active')`).bind(a.id,repo.id)
      : db.prepare('DELETE FROM likes WHERE user_id=? AND repo_id=?').bind(a.id,repo.id),
    db.prepare('UPDATE repos SET likes=(SELECT COUNT(*) FROM likes WHERE repo_id=?1) WHERE id=?1').bind(repo.id),
    db.prepare('SELECT EXISTS(SELECT 1 FROM likes WHERE user_id=? AND repo_id=?) AS liked').bind(a.id,repo.id),
  ]);
  if (Boolean(state.results[0]?.liked) !== add) return missing();
  return authJson({liked:add});
});
