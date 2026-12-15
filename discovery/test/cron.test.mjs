import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import { tick, compact, listing } from '../index.mjs';

const now = Date.parse('2026-12-13T00:00:00Z');
const model = {id:'Lab/Model', sha:'a'.repeat(40), lastModified:new Date(now).toISOString(), likes:23};
const reply = (rows=[model], cursor=null) => Response.json(rows, {headers:cursor
  ? {link:'<https://huggingface.co/api/models?cursor=' + cursor + '>; rel="next"'} : {}});
function database() {
  const sql = new DatabaseSync(':memory:');
  sql.exec(readFileSync(new URL('../schema.sql', import.meta.url), 'utf8'));
  return {
    sql, prepare(q) {
      const s = sql.prepare(q);
      return { first:()=>s.get(), bind:(...v)=>()=>({meta:s.run(...v)}) };
    },
    batch(statements) {
      sql.exec('BEGIN');
      try {
        const result = statements.map(s=>s());
        sql.exec('COMMIT');
        return result;
      } catch(e) { sql.exec('ROLLBACK'); throw e; }
    },
    state:()=>JSON.parse(sql.prepare('SELECT progress FROM discovery_state').get().progress),
    pages:()=>sql.prepare('SELECT * FROM discovery_pages ORDER BY seq').all(),
  };
}

test('stores only revision metadata, no files, descriptions, private or invalid IDs', () => {
  const rows = [{...model, description:'private text', siblings:[{}]}, {...model,private:true},
    {...model, id:'../../secret'}, {...model,sha:'main'}];
  assert.deepEqual(JSON.parse(compact(rows, 0)), [[model.id,model.sha,now,0,23,0,0]]);
  assert.throws(()=>compact([],0));
  assert.equal(new URL(listing('recent')).searchParams.get('sort'),'lastModified');
});
test('recent, trending and historical cursors are independent', async () => {
  const db=database();
  assert.equal(await tick(db,now,()=>reply()),'trending');
  assert.equal(await tick(db,now+60000,()=>reply([model],'part2')),'recent');
  assert.equal(db.state().recent.cursor,'part2');
  await tick(db,now+120000,url=>{
    assert.equal(new URL(url).searchParams.get('cursor'),'part2');
    return reply();
  });
  assert.equal(db.state().recent.since,now+60000);
  assert.equal(await tick(db,now+180000,()=>reply()),'history');
  assert.equal(await tick(db,now+240000,()=>reply()),'idle');
  assert.equal(db.pages().length,4);
});
test('concurrent deliveries and late events never duplicate or rewind',async()=>{
  const db=database();
  await Promise.all([tick(db,now,()=>reply()),tick(db,now,()=>reply())]);
  assert.equal(await tick(db,now-60000,()=>reply()),'duplicate');
  assert.equal(db.pages().length,1);
});
test('failed response, foreign cursor and SQL failure preserve the checkpoint', async()=>{
  const db=database();
  await assert.rejects(tick(db,now,()=>reply([])));
  await assert.rejects(tick(db,now,()=>Response.json([model],{headers:{link:'<https://example.org/?cursor=x>; rel="next"'}})));
  db.sql.exec("CREATE TRIGGER abort_page BEFORE UPDATE ON discovery_state BEGIN SELECT RAISE(ABORT,'stop'); END");
  await assert.rejects(tick(db,now,()=>reply()));
  assert.deepEqual(db.state(),{});
  assert.equal(db.pages().length,0);
});
test('429 backs off and retries without losing the cursor',async()=>{
  const db=database();
  await tick(db,now,()=>reply([model],'next'));
  await tick(db,now+60000,()=>new Response('',{status:429,headers:{'retry-after':'120'}}));
  assert.equal(await tick(db,now+120000,()=>reply()),'idle');
  assert.equal(db.state().trending.cursor,'next');
  await tick(db,now+180000,()=>reply());
  assert.equal(db.state().lastError,undefined);
});
test('ring retention deletes the overwritten page only',async()=>{
  const db=database();
  await tick(db,now,()=>reply());
  db.sql.exec('UPDATE discovery_state SET version=12000');
  await tick(db,now+60000,()=>reply());
  assert.deepEqual(db.pages().map(x=>x.seq),[12001]);
});
