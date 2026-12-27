import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync, readdirSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { createHash } from 'node:crypto';

// Use production handlers and migrations. Stand in for the external identity
// provider, generated catalog, D1 driver and object storage, without a server.
const hooks = registerHooks({resolve(name, context, next) {
  const replacements = {
    '../auth': 'export const authenticate=async (_,env)=>env.viewer;export const withClaim=async a=>a;',
    '../catalog': 'export const ROWS=new Map();',
    '../data.generated': 'export const THEME_SCRIPT="";',
    './data.generated': 'export const PAGE_SECURITY_HEADERS={};',
  };
  if (replacements[name]) return {shortCircuit:true,url:'data:text/javascript,'+encodeURIComponent(replacements[name])};
  return next(name.startsWith('.') && !/\.[mt]s$|\.mjs$/.test(name) ? name+'.ts' : name,context);
}});
const repos = await import('../src/routes/repos.ts');
const {preuploadRoute,commitRoute} = await import('../src/routes/commit.ts');
const {scanClaimRoute,scanResultRoute} = await import('../src/routes/scan.ts');
const {privateFilesRoute} = await import('../src/routes/private-files.ts');
const {communityInfoRoute} = await import('../src/routes/community-read.ts');
const {hmacHex,signingMessage,sha256Hex} = await import('../src/auth/hmac.ts');
const {retryPurge} = await import('../src/storage/purge.ts');
test.after(()=>hooks.deregister());
globalThis.FixedLengthStream = class extends TransformStream {
  constructor(size) {
    let total=0;
    super({
      transform(chunk,controller) { total+=chunk.byteLength; controller.enqueue(chunk); },
      flush() { assert.equal(total,size); },
    });
  }
};

function database(t) {
  const sql = new DatabaseSync(':memory:');
  t.after(()=>sql.close());
  const root = new URL('../migrations-accounts/', import.meta.url);
  for (const name of readdirSync(root).filter(n=>n.endsWith('.sql')).sort()) sql.exec(readFileSync(new URL(name,root),'utf8'));
  sql.exec("INSERT INTO users(id,handle,rules_accepted_at) VALUES('a','fixtureOwner','2026-01-01'),('b','fixtureOther','2026-01-01')");
  for (const [k,v] of Object.entries({uploads_open:1,site_cap_bytes:10000,user_cap_bytes:5000,file_max_bytes:1000,
    repos_per_user:4,repo_creates_per_day:4,commits_per_hour:10,files_per_commit:10})) {
    sql.prepare('INSERT OR REPLACE INTO limits(key,value) VALUES(?,?)').run(k,v);
  }
  const stmt=(q,args=[])=>({
    bind:(...a)=>stmt(q,a),
    first:async()=>sql.prepare(q).get(...args) ?? null,
    all:async()=>({results:sql.prepare(q).all(...args)}),
    run:()=>/^\s*SELECT/i.test(q) ? {results:sql.prepare(q).all(...args)} : {meta:sql.prepare(q).run(...args)}
  });
  const batch=async items=>{
    sql.exec('BEGIN');
    try { const result=items.map(s=>s.run()); sql.exec('COMMIT'); return result; }
    catch(e) { sql.exec('ROLLBACK'); throw e; }
  };
  return {prepare:stmt,batch,sql};
}

function bucket() {
  const objects=new Map();
  return {
    objects,
    async get(k) {
      if (!objects.has(k)) return null;
      return Object.assign(new Response(objects.get(k)),{size:objects.get(k).length});
    },
    async head(k) { return objects.has(k) ? {size:objects.get(k).length} : null; },
    async list({prefix,limit}) {
      const keys=[...objects.keys()].filter(k=>k.startsWith(prefix));
      return {objects:keys.slice(0,limit).map(key=>({key})),truncated:keys.length>limit};
    },
    async put(k,source,opts) {
      const bytes=Buffer.from(await new Response(source).arrayBuffer());
      if (opts?.sha256) assert.equal(createHash('sha256').update(bytes).digest('hex'),opts.sha256);
      objects.set(k,bytes);
    },
    async delete(keys) { for (const k of [keys].flat()) objects.delete(k); },
  };
}

for (const hidden of [false,true]) test((hidden?'private':'public')+' README through scan, rename, delete and delayed cleanup',async t=>{
  const env={ACC:database(t),FW:bucket(),QUARANTINE:bucket(),PRIVATE:bucket(),PRIVATE_REPOS:'1',
    R2_ACCOUNT_ID:'fixture',R2_ACCESS_KEY_ID:'writer',R2_SECRET_ACCESS_KEY:'writer-fixture',
    PRIVATE_READ_KEY_ID:'reader',PRIVATE_READ_SECRET:'read-fixture',SCANNER_SECRET:'scanner-fixture',
    viewer:{userId:'a',scopes:['freeweights.write'],claim:{perks:{private_storage_bytes:500},addon_bytes:{private:0}}}};
  const tasks=[];
  const ctx={waitUntil:p=>tasks.push(p)};
  async function call(handler,path,match=[],body,expected=200,method=body===undefined?'GET':'POST') {
    const url=new URL(path,'https://fixture.invalid');
    const headers={};
    const text=typeof body==='string'?body:JSON.stringify(body);
    if (path.startsWith('/api/fw/v1/scan/')) {
      const ts=String(Math.floor(Date.now()/1000));
      headers['x-fw-timestamp']=ts;
      headers['x-fw-signature']='v1='+await hmacHex(env.SCANNER_SECRET,signingMessage(ts,method,path,await sha256Hex(text)));
    }
    const response=await handler({req:new Request(url,{method,headers,body:text}),url,env,ctx},['',...match]);
    await Promise.all(tasks.splice(0));
    const data=await response.json();
    assert.equal(response.status,expected,path+' '+JSON.stringify(data));
    return data;
  }
  const create=()=>call(repos.createRepoRoute,'/api/repos/create',[],{name:'demo',private:hidden});
  const {id}=await create();
  const info=name=>call(communityInfoRoute,'/api/models/fixtureOwner/'+name,['models','fixtureOwner',name],undefined,hidden?404:200);
  const route='/api/models/fixtureOwner/demo/';
  const query=hidden?'?private_repo='+id:'';
  const target=['models','fixtureOwner','demo','main'];
  const content=Buffer.from('Hello fixture');
  const sample=content.toString('base64');
  const files=[{path:'README.md',size:content.length,sample}];
  if (hidden) await call(preuploadRoute,route+'preupload/main',target,{files},404);
  await call(preuploadRoute,route+'preupload/main'+query,target,{files});
  const lines=[{key:'header',value:{summary:'Example'}},{key:'file',value:{path:'README.md',content:sample,encoding:'base64'}}];
  const {commitOid}=await call(commitRoute,route+'commit/main'+query,target,lines.map(v=>JSON.stringify(v)).join('\n')+'\n');
  assert.equal((await info('demo')).sha ?? null,null);
  const privatePath='/api/fw/v1/repos/'+id+'/files';
  await call(privateFilesRoute,privatePath,[id],undefined,404);
  const {jobs}=await call(scanClaimRoute,'/api/fw/v1/scan/claim',[],{scanner_version:'fixture',max:1});
  assert.equal(jobs.length,1);
  const job=jobs[0];
  assert.equal(job.repo_id,id);
  assert.equal(job.sha256,await sha256Hex(content));
  const result={attempt:job.attempt,scanner_version:'fixture',status:'clean',findings:[]};
  await call(scanResultRoute,'/api/fw/v1/scan/'+job.id+'/result',[job.id],result);
  const status=async()=> (await call(repos.listMyReposRoute,'/api/fw/v1/repos')).repos;
  const [live]=await status();
  assert.equal(live.head_commit,commitOid);
  assert.equal(live.status,'live');
  if (hidden) {
    assert.equal(live.page_url,null);
    assert.equal([...env.FW.objects.keys()].some(k=>k.includes(id)||k.includes('demo')),false);
    const request={commit:commitOid,path:'README.md'};
    const link=await call(privateFilesRoute,privatePath,[id],request);
    assert.equal(link.expires_in,300);
    assert.match(link.href,/freeweights-private/);
    env.viewer.userId='b';
    await call(privateFilesRoute,privatePath,[id],request,404);
    env.viewer.userId='a';
  } else {
    assert.equal((await info('demo')).sha,commitOid);
    assert.ok(live.page_url);
  }
  const move={fromRepo:'fixtureOwner/demo',toRepo:'fixtureOwner/next'};
  await call(repos.moveRepoRoute,'/api/repos/move',[],{...move,expectedRepoId:'rp_stale'},409);
  await call(repos.moveRepoRoute,'/api/repos/move',[],{...move,expectedRepoId:id});
  assert.equal((await status())[0].name,'fixtureOwner/next');
  assert.equal([...env.FW.objects.keys()].some(k=>k.endsWith('/demo/index.html')),false);
  assert.equal([...env.FW.objects.keys()].some(k=>k.endsWith('/next/index.html')),!hidden);
  await call(repos.deleteRepoRoute,'/api/repos/delete',[],{name:'next',expectedRepoId:'rp_stale'},409,'DELETE');
  assert.equal((await status())[0].id,id);
  await call(repos.deleteRepoRoute,'/api/repos/delete',[],{name:'next',expectedRepoId:id},200,'DELETE');
  assert.deepEqual(await status(),[]);
  assert.equal(env.ACC.sql.prepare('SELECT bytes FROM site_usage').get().bytes,0);
  const key='repos/'+id+'/blobs/'+job.sha256;
  await env.QUARANTINE.put(key,content);
  await retryPurge(env,Date.now()+7300000);
  assert.equal(await env.QUARANTINE.head(key),null);
  await retryPurge(env,Date.now()+7700000);
  assert.equal(env.ACC.sql.prepare('SELECT COUNT(*) AS n FROM repo_purges').get().n,0);
});
