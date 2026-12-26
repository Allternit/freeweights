import {compact} from '../../discovery/index.mjs';
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {publish,classify,listings,serve,enqueue} from '../index.mjs';

const now = Date.now();
const sha='a'.repeat(40);
const id='Lab/Example';
const job={id,sha};
const model={...job,private:false,gated:false,createdAt:new Date(now).toISOString(),
  pipeline_tag:'text-generation',cardData:{license:'mit'},tags:['license:mit'],
  siblings:[{rfilename:'README.md',size:600},{rfilename:'model.safetensors',size:1024,lfs:{sha256:'b'.repeat(64)}}]};
const reply=async url=>url.endsWith('README.md')?new Response('a'.repeat(600)):Response.json(model);
function setup(){
  const sql=new DatabaseSync(':memory:');
  for(const file of ['../../discovery/schema.sql','../schema.sql']) sql.exec(readFileSync(new URL(file,import.meta.url),'utf8'));
  sql.exec("INSERT INTO publication_policy VALUES('lab:lab'),('license:mit');UPDATE publication_state SET ready=1");
  const add=(seq,rid=id,pin=sha)=>sql.prepare("INSERT INTO discovery_pages VALUES(?,?,'recent',?)")
    .run(seq,now,JSON.stringify([[rid,pin,now+seq,0,0,0,0]]));
  add(1);
  return {sql,add,prepare(q){
    const s=sql.prepare(q);
    const bind=(...v)=>({bind,first:()=>s.get(...v),all:()=>({results:s.all(...v)}),run:()=>s.run(...v)});
    return bind();
  },batch(ops){
    sql.exec('BEGIN');
    try {for(const op of ops) op.run();sql.exec('COMMIT');}
    catch(e){sql.exec('ROLLBACK');throw e;}
  }};
}

test('requires a trusted publisher, exact pin, data-only weights, license and substantial card',async()=>{
  for(const patch of [{private:true},{gated:true},{sha:'d'.repeat(40)},{cardData:{}},{tags:['nsfw']},
    {cardData:{base_model:'Other/Model'}},{siblings:[{rfilename:'README.md',size:500}]},
    {siblings:[...model.siblings,{rfilename:'unsafe.pkl'}]}])
    assert.equal(typeof classify({...model,...patch},job,now),'string');
  const db=setup();
  db.add(2,'Unknown/Model');
  await publish(db,now,reply);
  assert.equal(db.sql.prepare('SELECT count(*) AS n FROM publication_jobs').get().n,1);
  assert.equal((await listings(db,now))[0].id,id);
  assert.equal((await listings(db,now+73*3600000)).length,0);
  db.sql.exec("INSERT INTO publication_holds VALUES('hash:"+'b'.repeat(64)+"')");
  assert.equal((await listings(db,now)).length,0);
});

test('a change, missing page or duplicate cannot replace a release',async()=>{
  const db=setup();
  await publish(db,now,reply);
  db.add(2,'Lab/Copy');
  await publish(db,now+1,async url=>url.endsWith('README.md')?reply(url):Response.json({...model,id:'Lab/Copy'}));
  assert.equal((await listings(db,now)).length,1);
  db.add(3,id,'c'.repeat(40));
  await publish(db,now+2,reply);
  assert.equal((await listings(db,now)).length,0);
  db.add(5);
  await assert.rejects(enqueue(db,3),/gap/);
});

test('only publisher links are public and a failed database leaves the catalog available',async()=>{
  const db=setup();
  await publish(db,now,reply);
  const request=path=>new Request('https://freeweights.allternit.com'+path);
  const page=await serve(request('/releases/'),db);
  const text=await page.text();
  assert.ok(text.includes('https://huggingface.co/'+id+'/tree/'+sha));
  assert.ok(!text.includes('b'.repeat(64)));
  assert.equal((await serve(request('/alt.freeweights/'),null,()=>new Response('origin',{headers:{'content-type':'text/html'}}))).status,200);
  assert.equal((await serve(request('/releases/'),null)).status,503);
});

test('a blocked ID never triggers a metadata request and a pause hides existing rows',async()=>{
  const db=setup();
  const {createHash}=await import('node:crypto');
  const key='id:'+createHash('sha256').update(id.toLowerCase()).digest('hex');
  db.sql.prepare('INSERT INTO publication_policy VALUES(?)').run(key);
  await publish(db,now,()=>assert.fail('blocked ID fetched'));
  assert.equal((await listings(db,now)).length,0);
  const live=setup();
  await publish(live,now,reply);
  live.sql.exec('UPDATE publication_state SET ready=0');
  assert.equal((await listings(live,now)).length,0);
});

test('a temporary upstream failure backs off and retries without dropping the candidate',async()=>{
  const db=setup();
  await assert.rejects(publish(db,now,async()=>new Response(null,{status:429})),/429/);
  await publish(db,now+60000,()=>assert.fail('retry too early'));
  assert.equal((await listings(db,now)).length,0);
  await publish(db,now+3600001,reply);
  assert.equal((await listings(db,now+3600001)).length,1);
});

test('public search escapes input, checks pinned card and denies writes',async()=>{
  const db=setup();
  await publish(db,now,url=>url.endsWith('README.md')?new Response('deepfake '+'a'.repeat(600)):reply(url));
  assert.equal((await listings(db,now)).length,0);
  const path='https://freeweights.allternit.com/releases/?q=%22%3E%3Cscript%3E';
  const res=await serve(new Request(path),db);
  assert.ok(!(await res.text()).includes('<script>'));
  assert.equal((await serve(new Request(path,{method:'POST'}),db)).status,405);
});

test('actual discovery records retain a trending original and exclude its adapter',async()=>{
  const db=setup();
  const base={id,sha,lastModified:new Date(now).toISOString(),trendingScore:100};
  const payload=compact([base,{...base,id:'Lab/Variant',trendingScore:0,tags:['base_model:adapter:Lab/Example']}],0);
  db.sql.prepare('UPDATE discovery_pages SET payload=?').run(payload);
  await enqueue(db,0);
  assert.deepEqual(db.sql.prepare('SELECT id FROM publication_jobs').all().map(r=>r.id),[id]);
});

test('usage instructions differ from declared derivatives and do not mask content holds',async()=>{
  for(const [excerpt,expected] of [['How to quantize for inference',1],['This repository contains a LoRA adapter',0],['How to quantize. Deepfake',0]]){
    const db=setup();
    await publish(db,now,url=>url.endsWith('README.md')?new Response(excerpt+' '+'a'.repeat(600)):reply(url));
    assert.equal((await listings(db,now)).length,expected);
  }
});

test('a rechecked publisher revision replaces all old evidence together',async()=>{
  const db=setup();
  await publish(db,now,reply);
  const pin='c'.repeat(40);
  db.add(2,id,pin);
  const revised=structuredClone(model);
  revised.sha=pin;
  revised.siblings[1].lfs.sha256='d'.repeat(64);
  await publish(db,now+2,url=>url.endsWith('README.md')?reply(url):Response.json(revised));
  assert.equal((await listings(db,now+2))[0].sha,pin);
  db.sql.exec("INSERT INTO publication_holds VALUES('hash:"+'d'.repeat(64)+"')");
  assert.deepEqual(await listings(db,now+2),[]);
});

test('one reviewed revision grants no publisher-wide access and releases stale fingerprints', async () => {
  const db=setup();
  const outside='Other/Model';
  db.sql.prepare('INSERT INTO publication_policy VALUES(?)').run('reviewed:other/model@'+sha);
  db.add(2,outside);
  db.add(3,'Other/Unapproved');
  const get=async url=>url.endsWith('README.md')?reply(url):Response.json({...model,id:outside,downloads:1000});
  await publish(db,now,get);
  assert.deepEqual((await listings(db,now)).map(r=>r.id),[outside]);
  assert.equal(db.sql.prepare("SELECT COUNT(*) n FROM publication_jobs WHERE id='Other/Unapproved'").get().n,0);
  db.add(4,outside,'c'.repeat(40));
  await publish(db,now+1,async()=>{throw new Error('unreviewed revision fetched');});
  assert.equal(db.sql.prepare('SELECT COUNT(*) n FROM publication_links').get().n,0);
});

test('listed revisions stay private, ignore old history and roll back with the cursor',async()=>{
  const db=setup();
  db.sql.exec("INSERT INTO publication_policy VALUES('listed:lab/example')");
  const next='c'.repeat(40);
  db.add(2,id,next);
  db.add(3);
  db.sql.prepare("UPDATE discovery_pages SET payload=? WHERE seq=3")
    .run(JSON.stringify([[id,sha,now,0,0,1,0]]));
  await publish(db,now,()=>assert.fail('listed model entered addition review'));
  const current=()=>db.sql.prepare('SELECT sha FROM publication_revisions WHERE id=?').get(id).sha;
  assert.equal(current(),next);
  assert.deepEqual(await listings(db,now),[]);
  db.add(4,id,sha);
  db.sql.exec("CREATE TRIGGER fail_cursor BEFORE UPDATE OF seq ON publication_state BEGIN SELECT RAISE(ABORT,'cursor'); END");
  await assert.rejects(enqueue(db,3),/cursor/);
  assert.equal(current(),next);
  db.sql.exec('DROP TRIGGER fail_cursor');
  await enqueue(db,3);
  assert.equal(current(),sha);
});
