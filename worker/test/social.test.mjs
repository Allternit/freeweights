import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { registerHooks } from 'node:module';
import { readFileSync, readdirSync } from 'node:fs';

// Substitute only the signed identity and the public catalog. Run real route SQL.
const fixtures = {
  '../pages/repo': 'export const removeRepoPage=()=>{};',
  '../pages/community-index': 'export const renderCommunityIndex=()=>{};',
  '../auth': 'export const authenticate=async (req,env)=>env.viewer || new Response(null,{status:401});export const withClaim=()=>{};',
  './data.generated': 'export const PAGE_SECURITY_HEADERS={};',
  '../catalog': "export const ROWS=new Map([['Lab/Model',{kind:'model'}]]);",
  '../db': 'export const takenDownIds=async env=>env.removed;',
};
const hook = registerHooks({resolve(specifier,context,next) {
  if (fixtures[specifier]) return {shortCircuit:true,url:'data:text/javascript,'+encodeURIComponent(fixtures[specifier])};
  if (specifier.startsWith('.') && !specifier.endsWith('.ts')) return next(specifier+'.ts',context);
  return next(specifier,context);
}});
const {profileRoute,followsRoute,likesRoute} = await import('../src/routes/social.ts');
const {accountRoute} = await import('../src/routes/account.ts');
hook.deregister();

let sql, env;
beforeEach(t => {
  sql = new DatabaseSync(':memory:');
  t.after(()=>sql.close());
  const root = new URL('../migrations-accounts/',import.meta.url);
  for (const file of readdirSync(root).filter(f=>f.endsWith('.sql')).sort()) sql.exec(readFileSync(new URL(file,root),'utf8'));
  sql.exec(`INSERT INTO users(id,handle) VALUES ('a','fixtureOne'),('b','fixtureTwo');
    INSERT INTO orgs(id,slug) VALUES ('o','fixtureGroup');
    INSERT INTO org_members(org_id,user_id,role) VALUES ('o','b','admin');
    INSERT INTO repos(id,kind,namespace,name,owner_user_id,status,head_commit,private)
      VALUES ('rp_a','model','fixtureTwo','visible','b','live','head',0),
      ('rp_b','model','fixtureTwo','hidden','b','live','head',1),
      ('rp_c','model','fixtureTwo','pending','b','scanning',NULL,0);`);
  const stmt=(q,args=[])=>({
    bind:(...a)=>stmt(q,a),
    first:()=>sql.prepare(q).get(...args),
    all:()=>({results:sql.prepare(q).all(...args)}),
    run:()=>/^SELECT/.test(q) ? {results:sql.prepare(q).all(...args)} : sql.prepare(q).run(...args)
  });
  env={ACC:{prepare:stmt,batch:items=>items.map(i=>i.run())},removed:new Set(),viewer:{userId:'a',scopes:['freeweights.write']}};
});
async function call(fn, match, method='GET', body, query='') {
  const url=new URL('https://test.invalid/api/'+query);
  const req=new Request(url,{method,body:JSON.stringify(body)});
  return fn({req,url,env,ctx:{}},['',...match]);
}
const follow=(name,type='user',method='POST')=>call(followsRoute,[],method,{target:{type,name}});
const profile=(section='overview',handle='fixtureTwo',kind='users')=>call(profileRoute,[kind,handle,section]);
const like=(name,method='POST',owner='fixtureTwo')=>call(likesRoute,['models',owner,name],method);

test('profiles omit IDs, private and pending models, and member roles',async()=>{
  env.viewer=null;
  const data=await (await profile()).json();
  assert.equal(data.numModels,1);
  assert.equal(data.numFollowers,0);
  assert.equal(data.id,undefined);
  const org=await (await profile('overview','fixtureGroup','organizations')).json();
  assert.equal(org.numMembers,1);
  assert.equal((await (await profile('members','fixtureGroup','organizations')).json())[0].role,undefined);
  assert.equal((await follow('fixtureTwo')).status,401);
});
test('follow operations are idempotent, bound to IDs, and scoped to active accounts',async()=>{
  assert.equal((await follow('fixtureOne')).status,400);
  await follow('fixtureTwo'); await follow('fixtureTwo');
  await follow('fixtureGroup','org');
  assert.equal((await (await profile()).json()).numFollowers,1);
  assert.equal((await (await profile('overview','fixtureOne')).json()).numFollowing,2);
  sql.exec("UPDATE users SET handle='renamed' WHERE id='b'");
  assert.deepEqual(await (await call(followsRoute,[])).json(),[{type:'org',name:'fixtureGroup'},{type:'user',name:'renamed'}]);
  await follow('renamed','user','DELETE');
  assert.equal((await (await profile('followers','renamed')).json()).length,0);
  env.viewer.scopes=['freeweights.repo:rp_a'];
  assert.equal((await follow('renamed')).status,403);
  assert.equal((await like('visible')).status,403);
  sql.exec("UPDATE users SET status='suspended' WHERE id='b'");
  assert.equal((await profile('overview','renamed')).status,404);
});
test('likes exclude unpublished and disabled content, respect moves and takedowns',async()=>{
  for (const name of ['hidden','pending']) assert.equal((await like(name)).status,404);
  await like('visible'); await like('visible');
  assert.equal(sql.prepare("SELECT likes FROM repos WHERE id='rp_a'").get().likes,1);
  assert.equal((await (await like('visible','GET')).json())[0].user,'fixtureOne');
  sql.exec("UPDATE repos SET name='moved' WHERE id='rp_a'");
  const likes=async()=> (await profile('likes','fixtureOne')).json();
  assert.equal((await likes())[0].repo.name,'fixtureTwo/moved');
  await like('moved','DELETE');
  await like('Model','POST','Lab');
  assert.equal((await likes())[0].repo.name,'Lab/Model');
  env.removed.add('Lab/Model');
  assert.deepEqual(await likes(),[]);
  assert.equal((await like('Model','GET','Lab')).status,404);
});

test('deleting a profile removes both directions of follows and its likes',async()=>{
  await follow('fixtureTwo');
  await like('visible');
  sql.exec("INSERT INTO follows(follower_id,followee_user_id) VALUES('b','a')");
  assert.equal((await call(accountRoute,[],'DELETE')).status,200);
  assert.equal(sql.prepare('SELECT COUNT(*) n FROM follows').get().n,0);
  assert.equal(sql.prepare('SELECT COUNT(*) n FROM likes').get().n,0);
  assert.equal(sql.prepare("SELECT likes FROM repos WHERE id='rp_a'").get().likes,0);
  assert.equal((await profile('overview','fixtureOne')).status,404);
});

test('pagination excludes private fields and preserves the next offset',async()=>{
  sql.exec(`WITH RECURSIVE seq(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM seq WHERE n<101)
    INSERT INTO users(id,handle) SELECT 'u'||n,'testFollower'||n FROM seq;
    INSERT INTO follows(follower_id,followee_user_id) SELECT id,'b' FROM users WHERE id LIKE 'u%';`);
  const result=await profile('followers');
  assert.match(result.headers.get('link'),/offset=100/);
  assert.equal((await result.json()).length,100);
  const last=await call(profileRoute,['users','fixtureTwo','followers'],'GET',undefined,'?offset=100');
  assert.equal((await last.json()).length,1);
  assert.equal(last.headers.get('link'),null);
});
