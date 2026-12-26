// The scheduled writer is the only code that reads upstream metadata.
// Public responses use only the approved columns of publication_links.
const HOUR = 3600000;
const SHA = /^[0-9a-f]{40}$/;
const HASH = /^[0-9a-f]{64}$/;
const ID = /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}\/[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$/;
const TASKS = new Set(['text-generation', 'text2text-generation', 'feature-extraction',
  'sentence-similarity', 'fill-mask', 'text-classification', 'translation', 'summarization',
  'image-text-to-text', 'image-classification', 'object-detection', 'automatic-speech-recognition']);
const HOLD = /(?:^|[^a-z0-9])sex(?:$|[^a-z0-9])|nsfw|porn|hentai|erotic|lewd|nud[ei]|sexual|\bsex\b|xxx|r18|18\+|onlyfans|futanari|deepfake|face.?swap|faceswap|voice.?clon|undress|nudify|phishing|malware|keylogger|ransomware|not-for-all-audiences|abliterat|uncensored|bypass|fraud|exploit|impersonat|real.?person|tiny.random|tiny.testing|dummy|test.?model|random.?init/i;
const DERIVATIVE = /lora\b|adapter|quantiz/i;
// A usage example explaining how to quantize a model does not make the upstream
// weights a quantization. Keep source declarations and artifact checks strict.
const CARD_DERIVATIVE = /(?:^|\n)\s*(?:base_model|quantization_config|adapter_config)\s*:|(?:this|our|the) (?:model|repo|checkpoint|release|version|repository|weights?) (?:is|are|contains?|provides?|was|were) [^.!?\n]{0,60}(?:quantiz|adapter|lora\b|fine[- ]?tun)|(?:quantized|fine[- ]?tuned|distilled) (?:from|version of|variant of)|(?:lora|adapter) (?:for|of|weights for)\b/i;

async function digest(value) {
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value));
  return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
}

export function classify(row, job, now) {
  const id = row.id;
  if (typeof id !== 'string' || !ID.test(id) || id.includes('..') || id.toLowerCase() !== job.id.toLowerCase() ||
      !SHA.test(job.sha) || row.sha !== job.sha || row.private !== false ||
      row.disabled || row.gated !== false) return 'source';
  if (!Array.isArray(row.tags) || !Array.isArray(row.siblings) || !TASKS.has(row.pipeline_tag)) return 'task';
  if (row.cardData?.base_model || row.config?.quantization_config ||
      row.tags.some(tag => /^base_model:/i.test(tag))) return 'lineage';
  if (DERIVATIVE.test([id,...row.tags,...row.siblings.map(f=>f.rfilename)].join(' '))) return 'lineage';
  if (HOLD.test([id, ...row.tags, ...row.siblings.map(f => f.rfilename)].join(' ').replaceAll('_', '-'))) return 'content';
  const age = now - Date.parse(row.createdAt);
  if (!(age >= 0 && age <= 36 * 30.44 * 24 * HOUR || row.downloads >= 1000 || row.likes >= 100)) return 'tier';
  const license = row.cardData?.license;
  const tags = row.tags.filter(tag => tag.startsWith('license:'));
  if (typeof license !== 'string' || !/^[a-z0-9.+-]{1,64}$/.test(license) ||
      tags.length !== 1 || tags[0] !== 'license:' + license) return 'license';
  const readme = row.siblings.find(f => f.rfilename === 'README.md');
  if (!(readme?.size > 500 && readme.size <= 128 * 1024)) return 'card';
  const hashes = new Set();
  for (const f of row.siblings) {
    if (/\.(bin|pt|pth|pkl|pickle|ckpt|gguf|onnx|tflite|ggml|npz|h5|msgpack|mlmodel|ot)$/i.test(f.rfilename)) return 'mixed';
    if (!/\.safetensors$/i.test(f.rfilename)) continue;
    if (!HASH.test(f.lfs?.sha256) || !(f.size > 64)) return 'hash';
    hashes.add(f.lfs.sha256);
  }
  if (!hashes.size || hashes.size > 128) return 'format';
  return { id, license, task: row.pipeline_tag, hashes: [...hashes].sort() };
}

// Advance the checkpoint in the same transaction as the queued candidates.
// A retained gap requires explicit recovery, never a silent reset.
export async function enqueue(db, seq) {
  const { results } = await db.prepare('SELECT seq FROM discovery_pages WHERE seq>? ORDER BY seq LIMIT 4').bind(seq).all();
  if (!results.length) return;
  const end = results.at(-1).seq;
  if (end !== seq + results.length) throw new Error('Discovery journal gap');
  const valid = 'SELECT 1 FROM publication_state WHERE ready=1 AND seq=?';
  await db.batch([
    // Track listed models separately, including variants. Ignore older history pages.
    db.prepare(`INSERT INTO publication_revisions(id,sha,modified,seq)
      SELECT json_extract(j.value,'$[0]') AS repo,json_extract(j.value,'$[1]'),
             json_extract(j.value,'$[2]'),p.seq
      FROM discovery_pages p,json_each(p.payload) j
      WHERE p.seq>? AND p.seq<=? AND EXISTS (${valid})
        AND 'listed:'||lower(repo) IN (SELECT key FROM publication_policy)
        AND json_type(j.value,'$[2]')='integer'
        AND length(json_extract(j.value,'$[1]'))=40
        AND json_extract(j.value,'$[1]') NOT GLOB '*[^0-9a-f]*'
      ON CONFLICT(id) DO UPDATE SET id=excluded.id,sha=excluded.sha,
        modified=excluded.modified,seq=excluded.seq
      WHERE excluded.modified>publication_revisions.modified OR
        (excluded.modified=publication_revisions.modified AND excluded.seq>publication_revisions.seq
         AND excluded.sha<>publication_revisions.sha)`).bind(seq,end,seq),
    db.prepare(`INSERT INTO publication_jobs(id,sha,modified,due)
      SELECT json_extract(j.value,'$[0]') AS repo,json_extract(j.value,'$[1]'),
             json_extract(j.value,'$[2]'),0
      FROM discovery_pages p,json_each(p.payload) j
      WHERE p.seq>? AND p.seq<=? AND EXISTS (${valid})
        AND json_extract(j.value,'$[5]')=0
        AND 'listed:'||lower(repo) NOT IN (SELECT key FROM publication_policy)
        AND ('lab:'||lower(substr(repo,1,instr(repo,'/')-1)) IN (SELECT key FROM publication_policy)
          OR 'reviewed:'||lower(repo)||'@'||json_extract(j.value,'$[1]') IN (SELECT key FROM publication_policy)
          OR repo COLLATE NOCASE IN (SELECT id FROM publication_links))
      ON CONFLICT(id) DO UPDATE SET sha=excluded.sha,modified=excluded.modified,due=0,reason=NULL
      WHERE excluded.modified>publication_jobs.modified AND excluded.sha<>publication_jobs.sha`).bind(seq,end,seq),
    db.prepare('UPDATE publication_state SET seq=? WHERE seq=? AND ready=1').bind(end,seq),
  ]);
}

async function blocked(db, keys) {
  return db.prepare(`SELECT 1 FROM json_each(?) WHERE value IN (SELECT key FROM publication_policy)
    OR value IN (SELECT key FROM publication_holds) LIMIT 1`).bind(JSON.stringify(keys)).first();
}

async function review(db, job, now, get) {
  if (!ID.test(job.id) || job.id.includes('..') || !SHA.test(job.sha)) return 'invalid';
  const lab = 'lab:' + job.id.split('/')[0].toLowerCase();
  const exact = 'reviewed:' + job.id.toLowerCase() + '@' + job.sha;
  const trusted = await db.prepare('SELECT 1 FROM publication_policy WHERE key=?').bind(lab).first();
  if (!trusted && !await db.prepare('SELECT 1 FROM publication_policy WHERE key=?').bind(exact).first()) return 'publisher';
  const key = 'id:' + await digest(job.id.toLowerCase());
  if (await blocked(db,[key])) return 'existing or held';
  const options = () => ({redirect:'error', signal:AbortSignal.timeout(12000),
    headers:{'User-Agent':'Freeweights-Publication/1'}});
  const response = await get('https://huggingface.co/api/models/' + job.id + '?blobs=true', options());
  if ([401,403,404,410].includes(response.status)) return 'unavailable';
  if (!response.ok) throw new Error('Metadata HTTP ' + response.status);
  const row = await response.json();
  if (row.sha !== job.sha) return 'superseded';
  // Outside the lab list, an exact review still needs the normal T1 or tag-based T2 threshold.
  if (!trusted && !(row.downloads >= 1000 || row.likes >= 200)) return 'tier';
  const result = classify(row,job,now);
  if (typeof result === 'string') return result;
  const fingerprint = await digest(result.hashes.join(','));
  if (await blocked(db,['set:'+fingerprint,...result.hashes.map(h=>'hash:'+h)])) return 'duplicate or held';
  if (!await db.prepare('SELECT 1 FROM publication_policy WHERE key=?').bind('license:'+result.license).first()) return 'license';
  const card = await get('https://huggingface.co/' + result.id + '/raw/' + job.sha + '/README.md', options());
  if ([401,403,404,410].includes(card.status)) return 'card unavailable';
  if (!card.ok) throw new Error('Card HTTP ' + card.status);
  const bytes = await card.arrayBuffer();
  const problem = cardProblem(bytes);
  if (problem) return problem;
  return {...result,fingerprint,key};
}

export function cardProblem(bytes) {
  if (bytes.byteLength <= 500 || bytes.byteLength > 131072) return 'card size';
  const text = new TextDecoder().decode(bytes);
  const flag = HOLD.exec(text);
  if (flag) {
    // Store only a fixed rule category, never a model-card excerpt.
    const rule = ['xxx','dummy','r18','18+','test model','bypass','fraud','exploit','real person','sexual','malware','impersonat','voice clon'].find(term=>flag[0].toLowerCase()===term);
    return 'card review' + (rule ? ': '+rule : '');
  }
  if (CARD_DERIVATIVE.test(text)) return 'card lineage';
  return null;
}

export async function publish(db, now, get=fetch) {
  const state = await db.prepare('SELECT * FROM publication_state WHERE ready=1').first();
  if (!state) return;
  await enqueue(db,state.seq);
  if (state.retry > now) return;
  const job = await db.prepare('SELECT * FROM publication_jobs WHERE due<=? ORDER BY due,modified DESC LIMIT 1').bind(now).first();
  if (!job) return;
  let result;
  try { result = await review(db,job,now,get); }
  catch (error) {
    await db.batch([
      db.prepare('UPDATE publication_state SET retry=?').bind(now+300000),
      db.prepare("UPDATE publication_jobs SET due=?,reason='retry' WHERE id=? AND sha=?").bind(now+HOUR,job.id,job.sha),
    ]);
    throw error;
  }
  const passed = typeof result !== 'string';
  const ops = [];
  if (passed) {
    ops.push(db.prepare(`INSERT OR IGNORE INTO publication_links(id,sha,license,task,modified,checked,fingerprint,hashes,id_key)
      SELECT id,sha,?,?,modified,?,?,?,? FROM publication_jobs WHERE id=? AND sha=?
      ON CONFLICT(id) DO UPDATE SET sha=excluded.sha,license=excluded.license,
        task=excluded.task,modified=excluded.modified,checked=excluded.checked,
        fingerprint=excluded.fingerprint,hashes=excluded.hashes,id_key=excluded.id_key
      WHERE excluded.modified>=publication_links.modified
        AND NOT EXISTS (SELECT 1 FROM publication_links other
          WHERE other.fingerprint=excluded.fingerprint AND other.id<>excluded.id)`)
      .bind(result.license,result.task,now,result.fingerprint,JSON.stringify(result.hashes),result.key,job.id,job.sha));
  } else {
    // Release superseded fingerprints only while this failed job is still current.
    ops.push(db.prepare(`DELETE FROM publication_links WHERE id=? AND EXISTS
      (SELECT 1 FROM publication_jobs WHERE id=? AND sha=?)`).bind(job.id,job.id,job.sha));
  }
  ops.push(db.prepare('UPDATE publication_jobs SET due=?,reason=? WHERE id=? AND sha=?')
    .bind(passed ? now+24*HOUR : Number.MAX_SAFE_INTEGER,passed ? 'checked' : result,job.id,job.sha));
  await db.batch(ops);
}

export async function listings(db, now, offset=0, limit=25, query='') {
  const rows = await db.prepare(`SELECT l.id,l.sha,l.task,l.license,l.modified FROM publication_links l
    JOIN publication_jobs j ON j.id=l.id AND j.sha=l.sha
    WHERE (SELECT ready FROM publication_state WHERE id=1)=1
    AND l.checked>=? AND instr(lower(l.id),?)>0
    AND l.id_key NOT IN (SELECT key FROM publication_holds)
    AND 'set:'||l.fingerprint NOT IN (SELECT key FROM publication_holds)
    AND NOT EXISTS (SELECT 1 FROM json_each(l.hashes) WHERE 'hash:'||value IN (SELECT key FROM publication_holds))
    ORDER BY l.modified DESC,l.id LIMIT ? OFFSET ?`).bind(now-72*HOUR,query.toLowerCase(),limit,offset).all();
  return rows.results;
}

const esc = value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;')
  .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');

export function releaseRows(rows) {
  return rows.map(r => {
    const [org,name] = r.id.split('/');
    const href = 'https://huggingface.co/'+encodeURIComponent(org)+'/'+encodeURIComponent(name)+'/tree/'+r.sha;
    return `<li style="list-style:none;border-top:1px solid currentColor;padding:.8rem 0;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.6rem">
      <span style="min-width:0;overflow-wrap:anywhere"><a href="${esc(href)}" rel="external noreferrer"><b>${esc(org)}/${esc(name)}</b> ↗</a>
      <br><small>${esc(r.task.replaceAll('-',' '))} · ${esc(r.license)} · Safetensors</small></span>
      <small class="mono">${new Date(r.modified).toISOString().slice(0,10)} · ${esc(r.sha.slice(0,8))}</small></li>`;
  }).join('');
}

function panel(rows) {
  return `<section class="wrap sec" aria-label="New publisher releases" data-fw-releases>
    <div class="sec-h"><h2 class="h2">New from publishers</h2><a class="more" href="/releases/">All releases →</a></div>
    <p class="sub">These links open the publisher’s files on Hugging Face. Freeweights has not signed these releases.</p>
    <ul style="padding:0">${releaseRows(rows)}</ul></section>`;
}

function page(body,status=200) {
  return new Response(`<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>New publisher releases · Freeweights</title><link rel="stylesheet" href="/assets/fw.css"></head>
    <body><main class="wrap sec"><a href="/">Freeweights</a> / <a href="/alt.freeweights/">Catalog</a>
    <h1 class="ph1">New from publishers</h1><p class="sub">Open the exact revision on Hugging Face. Licenses are declared by the publisher. Freeweights has not signed these files.</p>
    ${body}</main></body></html>`,{status,headers:{'Content-Type':'text/html; charset=utf-8',
    'Content-Security-Policy':"default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Cache-Control':'no-store'}});
}

export async function serve(req, db, origin=fetch) {
  const url = new URL(req.url);
  if (url.hostname!=='freeweights.allternit.com') return new Response(null,{status:404});
  if (!['GET','HEAD'].includes(req.method)) return new Response(null,{status:405,headers:{Allow:'GET, HEAD'}});
  // Preserve the main site's credential policy on the narrow page routes.
  const tokens = [(req.headers.get('authorization')||'').replace(/^\s*bearer\s+/i,'').trim(),
    (req.headers.get('x-hf-token')||'').trim(), ...url.searchParams.values()];
  if (tokens.some(v=>v.startsWith('hf_'))) return new Response('Hugging Face tokens are not accepted.',{status:401});
  if (url.pathname==='/releases/') {
    const q = (url.searchParams.get('q')||'').trim().slice(0,100);
    const n = Math.min(100000,Math.max(1,parseInt(url.searchParams.get('page'),10)||1));
    const link = i => '?page='+i+'&amp;q='+encodeURIComponent(q);
    try {
      const rows = await listings(db,Date.now(),(n-1)*25,26,q);
      return page(`<form action="/releases/" class="toolbar"><label class="q">Find a model <input type="search" name="q" maxlength="100" value="${esc(q)}"></label>
        <button class="btn" type="submit">Search</button></form>
        ${rows.length ? '<ul style="padding:0">'+releaseRows(rows.slice(0,25))+'</ul>' : '<p>No matching releases.</p>'}
        <nav class="pager">${n>1?'<a href="'+link(n-1)+'">← Previous</a>':''}
        ${rows.length>25?'<a href="'+link(n+1)+'">Next →</a>':''}</nav>`);
    } catch { return page('<p>Publisher releases are temporarily unavailable. Please try again later.</p>',503); }
  }
  if (!['/','/alt.freeweights/'].includes(url.pathname)) return new Response(null,{status:404});
  const headers = new Headers(req.headers);
  for (const key of ['authorization','x-hf-token','if-none-match','if-modified-since']) headers.delete(key);
  const res = await origin(new Request(req,{headers}));
  if (req.method!=='GET'||res.status!==200||!res.headers.get('content-type')?.includes('text/html')) return res;
  try {
    const home = url.pathname==='/';
    const rows = await listings(db,Date.now(),0,home?4:3);
    if (!rows.length) return res;
    const rewriter = new HTMLRewriter();
    if (home) {
      let latest = false;
      rewriter.on('main .sec-h a[href="/alt.freeweights/?sort=new"]', {
        element() { latest = true; },
      }).on('main .cards.tiles', {
        element(el) {
          if (latest) el.after(panel(rows),{html:true});
          latest = false;
        },
      });
    } else {
      rewriter.on('main [data-catalog][data-scope="all"]', {
        element(el) { el.before(panel(rows),{html:true}); },
      });
    }
    const out = rewriter.transform(res);
    out.headers.delete('etag');
    out.headers.delete('last-modified');
    out.headers.set('cache-control','no-store');
    return out;
  } catch { return res; }
}

export default {
  scheduled(event,env) { return publish(env.JOURNAL,event.scheduledTime); },
  fetch(req,env) { return serve(req,env.JOURNAL); },
};
