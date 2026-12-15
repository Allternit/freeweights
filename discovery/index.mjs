// Private change journal only. No fetch handler, tokens, inference or release bindings.
const API = 'https://huggingface.co/api/models';
const MINUTE = 60_000;
const DAY = 1440 * MINUTE;
const HISTORY = Date.parse('2026-11-15T00:00:00Z');
const KEEP = 12000;
const SIZE = 80;

export function listing(feed, cursor) {
  const url = new URL(API);
  url.searchParams.set('sort', feed === 'trending' ? 'trendingScore' : 'lastModified');
  url.searchParams.set('direction', '-1');
  url.searchParams.set('limit', String(SIZE));
  for (const field of ['sha', 'lastModified', 'downloads', 'likes', 'tags', 'disabled', 'trendingScore']) {
    url.searchParams.append('expand', field);
  }
  if (cursor) url.searchParams.set('cursor', cursor);
  return url.href;
}

function nextCursor(link) {
  if (!link) return null;
  const match = link.match(/<([^>]+)>\s*;\s*rel="?next\b/i);
  if (!match) throw new Error('Malformed feed pagination');
  const url = new URL(match[1]);
  const cursor = url.searchParams.get('cursor');
  if (url.origin + url.pathname !== API || !cursor || cursor.length > 4096) {
    throw new Error('Invalid feed cursor');
  }
  // Never follow arbitrary links or copy parameters from an upstream response.
  return cursor;
}

export function compact(rows, cutoff) {
  const data = [];
  if (!Array.isArray(rows) || !rows.length || rows.length > SIZE) throw new Error('Invalid listing');
  for (const r of rows) {
    const time = Date.parse(r.lastModified);
    if (!Number.isFinite(time)) throw new Error('Missing modification date');
    if (time < cutoff || r.private || r.disabled || !/^[\w.-]{1,96}\/[\w.-]{1,96}$/.test(r.id)
        || r.id.includes('..') || !/^[a-f0-9]{40}$/.test(r.sha)) continue;
    const variant = (r.tags || []).some(tag => /^base_model:(quantized|adapter):/.test(tag));
    data.push([r.id, r.sha, time, r.downloads || 0, r.likes || 0, +variant, r.trendingScore || 0]);
  }
  const payload = JSON.stringify(data);
  if (new TextEncoder().encode(payload).length > 24576) throw new Error('Listing exceeds storage bound');
  return payload;
}

export async function tick(db, now, get = fetch) {
  const state = await db.prepare('SELECT * FROM discovery_state WHERE id=1').first();
  if (!state) throw new Error('Missing discovery schema');
  if (Math.floor(state.last_tick / MINUTE) >= Math.floor(now / MINUTE)) return 'duplicate';
  const p = JSON.parse(state.progress);
  const today = Math.floor(now / DAY);
  p.recent ??= { since: now - DAY, due: 0 };
  p.history ??= { since: HISTORY };
  if (p.trending?.day !== today) p.trending = { day: today, count: 0, since: 0 };
  // Keep current releases moving during catch-up. Sample the top 1000 once per UTC day.
  const feed = !p.trending.done && state.version % 4 === 0 ? 'trending'
    : now >= p.recent.due ? 'recent'
    : !p.history.done ? 'history'
    : !p.trending.done ? 'trending' : null;
  if (!feed || now < (p.retryAt || 0)) return 'idle';
  const lane = p[feed];
  lane.started ??= now;
  const res = await get(listing(feed, lane.cursor), {
    redirect: 'error', signal: AbortSignal.timeout(20000),
    headers: { Accept: 'application/json', 'User-Agent': 'Freeweights-Discovery/1' },
  });
  let payload = '[]';
  if (res.status === 429 || res.status >= 500) {
    const delay = Number(res.headers.get('retry-after')) || 300;
    p.retryAt = now + Math.min(3600, Math.max(60, delay)) * 1000;
    p.lastError = res.status;
  } else if ((res.status === 400 || res.status === 410) && lane.cursor) {
    // No watermark moves when the provider invalidates its cursor.
    delete lane.cursor;
    if (feed === 'trending') lane.count = 0;
    p.lastError = res.status;
  } else {
    if (!res.ok) throw new Error('Listing HTTP ' + res.status);
    const rows = await res.json();
    const next = nextCursor(res.headers.get('link'));
    if (next && next === lane.cursor) throw new Error('Repeated cursor');
    const cutoff = lane.since - 10 * MINUTE;
    payload = compact(feed === 'trending' ? rows.slice(0, 1000 - lane.count) : rows, cutoff);
    if (feed === 'trending') lane.count += Math.min(rows.length, 1000 - lane.count);
    const done = !next || (feed === 'trending' ? lane.count >= 1000
      : rows.every(row => Date.parse(row.lastModified) < cutoff));
    if (done) {
      if (feed === 'recent') p.recent = { since: lane.started, due: now + 15 * MINUTE };
      else p[feed] = { done: true, day: today };
    } else {
      lane.cursor = next;
    }
    delete p.retryAt;
    delete p.lastError;
    p.lastSuccess = now;
  }
  // Atomic compare-and-set. Concurrent ticks cannot advance a stale cursor or append a stale page.
  const seq = state.version + 1;
  const result = await db.batch([
    db.prepare('INSERT INTO discovery_pages(seq,captured,feed,payload) SELECT ?,?,?,? FROM discovery_state WHERE id=1 AND version=?')
      .bind(seq, now, feed, payload, state.version),
    db.prepare('UPDATE discovery_state SET version=?,last_tick=?,progress=? WHERE id=1 AND version=?')
      .bind(seq, now, JSON.stringify(p), state.version),
    db.prepare('DELETE FROM discovery_pages WHERE seq=?').bind(seq - KEEP),
  ]);
  return result[1].meta.changes ? feed : 'duplicate';
}

export default {
  async scheduled(event, env) {
    await tick(env.JOURNAL, event.scheduledTime);
  },
};
