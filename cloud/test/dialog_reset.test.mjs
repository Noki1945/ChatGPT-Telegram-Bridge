import test from 'node:test';
import assert from 'node:assert/strict';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {readFile} from 'node:fs/promises';
import {resetDialogs} from '../src/dialog_reset.mjs';

test('global reset is atomic, refuses busy work, restarts IDs, preserves quotas and deduplication',async()=>{
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:'export default {fetch(){return new Response("ok")}}',d1Databases:['DB']}));
 try{
  const DB=await mf.getD1Database('DB');for(const sql of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';').filter(s=>s.trim()))await DB.prepare(sql).run();
  for(const u of [7,8])await DB.prepare("INSERT INTO dialogs(chat,account,title) VALUES(?,?,'old')").bind(u,'user:'+u).run();
  await DB.prepare("INSERT INTO messages(id,dialog,role,content) VALUES(1,1,'user','private history')").run();
  await DB.prepare("INSERT INTO inbox(id,chat,payload,status) VALUES(99,7,'private request','running')").run();
  await DB.prepare("INSERT INTO daily_requests VALUES(99,7,'2026-12-06')").run();
  assert.equal((await resetDialogs({DB},'wrong')).status,400);
  assert.equal((await resetDialogs({DB},'RESET_ALL_DIALOGS')).status,409);
  assert.equal((await DB.prepare('SELECT COUNT(*) n FROM dialogs').first()).n,2);
  await DB.prepare("UPDATE inbox SET status='done'").run();
  const result=await resetDialogs({DB},'RESET_ALL_DIALOGS');assert.equal(result.ok,true);assert.equal(result.deleted,2);
  assert.equal((await DB.prepare('SELECT COUNT(*) n FROM messages').first()).n,0);
  assert.equal((await DB.prepare('SELECT COUNT(*) n FROM daily_requests').first()).n,1);
  assert.equal((await DB.prepare('SELECT payload FROM inbox WHERE id=99').first()).payload,'{}');
  const next=await DB.prepare("INSERT INTO dialogs(chat,account,title) VALUES(7,'user:7','new')").run();assert.equal(next.meta.last_row_id,1);
 }finally{await mf.dispose();}
});
