import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { registerHooks } from 'node:module';

const hooks = registerHooks({resolve(specifier, context, next) {
  if (specifier === '../data.generated') return {shortCircuit:true,url:'data:text/javascript,export const THEME_SCRIPT=""'};
  if (['./scan-state','../pages/repo','../pages/community-index','./repo'].includes(specifier)) {
    return next(specifier + '.ts', context);
  }
  return next(specifier, context);
}});
const { reconcilePages, servedBucket } = await import('../src/storage/promote.ts');
hooks.deregister();

const old = { id:'1', kind:'model', namespace:'Lab', name:'Old' };
const path = name => 'alt.freeweights.community/' + name + '/index.html';
const index = 'alt.freeweights.community/index.html';

function setup() {
  const db = new DatabaseSync(':memory:');
  db.exec(`CREATE TABLE repos(id,namespace,name COLLATE NOCASE,kind,license_id,bytes,updated_at,source,status,head_commit,private);
    INSERT INTO repos VALUES ('1','Lab','New','model','mit',30,'2026-12-12','community','live','a',0);
    CREATE TABLE commits(oid,repo_id,tree_key);
    INSERT INTO commits VALUES ('a','1','tree');`);
  const pages = new Map([[path('Lab/Old'),'stale']]);
  const env = {
    ACC:{prepare:sql => ({bind:(...args) => ({
      first:async () => db.prepare(sql).get(...args),
      all:async () => ({results:db.prepare(sql).all(...args)})
    })})},
    FW:{delete:async key => pages.delete(key), put:async (key,value) => pages.set(key,value),
        get:async key => key === 'tree' ? {json:async () => [{path:'a.txt',size:30,sha256:'a'.repeat(64)}]} : null}
  };
  return {env, db, pages};
}

test('rename replaces the old path, download links and index using the served head', async () => {
  const {env, pages, db} = setup();
  for (const name of ['New','old']) {
    db.prepare('UPDATE repos SET name=?').run(name);
    pages.set(path('Lab/Old'),'stale');
    await reconcilePages(env,old);
    assert.ok(!pages.has(path('Lab/Old')));
    assert.ok(pages.get(path('Lab/'+name)).includes('/Lab/'+name+'/resolve/main/a.txt'));
    assert.ok(pages.get(index).includes('Lab/'+name));
  }
});

test('deleted, private and unscanned repositories have no public listing', async () => {
  for (const change of ["status='removed'",'private=1','head_commit=NULL']) {
    const {env, db, pages} = setup();
    db.exec('UPDATE repos SET '+change);
    await reconcilePages(env,old);
    assert.ok(!pages.has(path('Lab/Old')));
    assert.ok(!pages.has(path('Lab/New')));
    assert.match(pages.get(index),/Nothing here yet/);
  }
});

test('a reused path belongs to its new owner', async () => {
  const {env, db, pages} = setup();
  db.exec(`INSERT INTO repos VALUES ('2','Lab','Old','model','mit',30,'2026-12-12','community','live','b',0);
           INSERT INTO commits VALUES ('b','2','tree');`);
  await reconcilePages(env,old);
  assert.match(pages.get(path('Lab/Old')),/Lab\/Old\/resolve/);
  assert.match(pages.get(path('Lab/New')),/Lab\/New\/resolve/);
});

test('missing tree reports failure while cleanup and index still run', async () => {
  const {env, db, pages} = setup();
  db.exec("UPDATE commits SET repo_id='unrelated'");
  await assert.rejects(reconcilePages(env,old),/Missing served/);
  assert.ok(!pages.has(path('Lab/Old')));
  assert.ok(!pages.has(path('Lab/New')));
  assert.ok(pages.has(index));
});

test('a private repository only selects its own bucket and cannot use the public fallback', async () => {
  const { env } = setup();
  assert.equal(servedBucket(env, 0), env.FW);
  assert.throws(() => servedBucket(env, 1));
  assert.throws(() => servedBucket({ ...env, PRIVATE: env.FW }, 1));
  const bucket = {};
  assert.equal(servedBucket({ ...env, PRIVATE: bucket }, 1), bucket);
});
