import { test } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';

// Only the inline theme script normally comes from the generated catalog bundle.
const hooks = registerHooks({resolve(specifier, context, next) {
  if (specifier === '../data.generated') return {shortCircuit:true,url:'data:text/javascript,export const THEME_SCRIPT=""'};
  if (specifier === './repo') return next('./repo.ts', context);
  return next(specifier, context);
}});
const { ensureCommunityIndex, COMMUNITY_INDEX_KEY } = await import('../src/pages/community-index.ts');
hooks.deregister();

test('bootstrap creates the empty upload page once and protects a concurrent publish', async () => {
  const writes = [];
  const env = {
    FW: {head: async key => {assert.equal(key, COMMUNITY_INDEX_KEY); return writes[0];},
      put: async (...args) => writes.push(args)},
    ACC: {prepare: () => ({bind: () => ({all: async () => ({results:[]})})})}
  };
  await ensureCommunityIndex(env);
  await ensureCommunityIndex(env);
  assert.equal(writes.length,1);
  const [key,html,options] = writes[0];
  assert.equal(key,'alt.freeweights.community/index.html');
  assert.match(html,/Nothing here yet/);
  assert.match(html,/href="\/new\/"/);
  assert.deepEqual(options.onlyIf,{etagDoesNotMatch:'*'});
});

test('recovery includes served public heads only', async () => {
  const { DatabaseSync } = await import('node:sqlite');
  const db = new DatabaseSync(':memory:');
  db.exec(`CREATE TABLE repos(namespace,name,kind,license_id,bytes,updated_at,source,status,head_commit,private);
    INSERT INTO repos VALUES
      ('Lab','Published','dataset','mit',30,'2026-12-12','community','live','a',0),
      ('Lab','Secret','model','mit',30,'2026-12-12','community','live','b',1),
      ('Lab','Withdrawn','model','mit',30,'2026-12-12','community','removed','c',0),
      ('Lab','Pending','model','mit',30,'2026-12-12','community','scanning',NULL,0);`);
  let html;
  await ensureCommunityIndex({
    FW:{head:async()=>null,put:async(_,body)=>{html=body;}},
    ACC:{prepare:q=>({bind:n=>({all:async()=>({results:db.prepare(q).all({'1':n})})})})}
  });
  assert.ok(html.includes('/alt.freeweights.community/datasets/Lab/Published/'));
  assert.doesNotMatch(html,/Secret|Withdrawn|Pending/);
  db.close();
});
