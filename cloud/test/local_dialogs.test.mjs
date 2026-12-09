import test from 'node:test';
import assert from 'node:assert/strict';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {readFile} from 'node:fs/promises';
import {visibleNumber,physicalNumber,resetCurrent,localHistory} from '../src/local_dialogs.mjs';
import {context} from '../src/core.mjs';
import {apiInference,LOCAL_MODEL,LOCAL_MODELS} from '../src/connections.mjs';
import {migratePersonal} from '../src/personal_migration.mjs';

test('follow-up retains photo answer and only last photo before text budget is applied',()=>{
 const photo={type:'input_image',image_url:'data:image/jpeg;base64,'+'A'.repeat(50000)};
 const old=[{role:'user',content:[{type:'input_text',text:'Реши'},photo]},{role:'assistant',content:'9 — А\n10 — Б'}];
 assert.equal(context(old,24000).length,0); // previous failure
 const next=[{type:'input_text',text:'Только ответы'}],r=localHistory(old,next);
 assert.equal(context(r.history,24000).length,2);
 assert.equal(r.current.at(-1),photo);
 assert.equal(next.length,1);assert.equal(old[0].content[1],photo); // never mutate stored history
 const newPhoto={type:'input_image',image_url:'new'};
 assert.deepEqual(localHistory(old,[newPhoto]).current,[newPhoto]);
 assert.equal(localHistory([],next).current.length,1); // no photo from another dialog/user
 assert.equal(localHistory(old,next,false).current.length,1); // 4B remains text only
});

test('local numbers are independent per user; reset cannot touch another account',async()=>{
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:'export default {fetch(){return new Response("ok")}}',d1Databases:['DB']}));
 try{
  const DB=await mf.getD1Database('DB');for(const sql of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';').filter(s=>s.trim()))await DB.prepare(sql).run();
  const make=async(user,account)=>{const r=await DB.prepare("INSERT INTO dialogs(chat,account,title) VALUES(?,?,'new')").bind(user,account).run();return r.meta.last_row_id;};
  const a=await make(7,'user:7:a'),b=await make(8,'user:8:b'),a2=await make(7,'user:7:a');
  assert.equal(await visibleNumber({DB},a,7,'user:7:a',true),1);assert.equal(await visibleNumber({DB},b,8,'user:8:b',true),1);assert.equal(await visibleNumber({DB},a2,7,'user:7:a',true),2);
  assert.equal(await physicalNumber({DB},1,7,'user:7:a'),a);assert.equal(await physicalNumber({DB},1,8,'user:8:b'),b);assert.equal(await physicalNumber({DB},2,8,'user:8:b'),null);
  await DB.prepare("INSERT INTO messages(dialog,role,content) VALUES(?,'user','\"private\"')").bind(b).run();
  await resetCurrent({DB},b,8,'user:7:a');assert.equal((await DB.prepare('SELECT COUNT(*) n FROM messages').first()).n,1);
  await resetCurrent({DB},b,8,'user:8:b');assert.equal((await DB.prepare('SELECT COUNT(*) n FROM messages').first()).n,0);assert.equal(await visibleNumber({DB},b,8,'user:8:b',true),1);
  const old=await make(8,'user:8:old-key');await DB.prepare("INSERT INTO user_connections VALUES(8,'old-key','shared','model','[]','','epoch',1,'{}')").run();
  await DB.prepare("INSERT INTO messages(dialog,role,content) VALUES(?,'user','\"keep me\"')").bind(old).run();
  const migration=await migratePersonal({DB},{user_id:7,account:'legacy'},'MIGRATE_PERSONAL_DIALOGS');assert.equal(migration.ok,true);
  assert.equal((await DB.prepare('SELECT account FROM dialogs WHERE id=?').bind(old).first()).account,'user:8:chatgpt');
  assert.equal((await DB.prepare('SELECT COUNT(*) n FROM messages WHERE dialog=?').bind(old).first()).n,1);
  assert.equal(await visibleNumber({DB},old,8,'user:8:chatgpt',true),1);
 }finally{await mf.dispose();}
});

test('local inference is desktop only, supports 9B photos, and sends real search requirements',async()=>{
 const row={provider:'local',model:LOCAL_MODEL.slug,options:'{"web":true}'};
 let called=0;
 const result=await apiInference({},row,[{role:'user',content:'найди Python'}],'brief',1,async spec=>{called++;assert.equal(spec.kind,'local');assert.equal(spec.search_required,true);assert(!spec.api_key);return {text:'local'};});
 assert.equal(result.text,'local');assert.equal(called,1);
 await assert.rejects(apiInference({},row,[{role:'user',content:'hello'}],'brief',2,async()=>null),/requires desktop/);
 const photo=[{role:'user',content:[{type:'input_image',image_url:'data:image/png;base64,AAAA'}]}];
 await apiInference({},row,photo,'brief',3,async spec=>{assert.equal(spec.messages.at(-1).content[0].image_url.url,'data:image/png;base64,AAAA');assert.equal(spec.search_required,false);return {text:'photo'};});
 assert.deepEqual(LOCAL_MODELS.map(m=>m.capabilities.vision),[false,true,true,true,true,true,true,true]);
 assert.deepEqual([...new Set(LOCAL_MODELS.map(m=>m.family))],['Qwen 9B','GPT-OSS 20B','Qwen 27B']);
 for(const effort of ['medium','high']){
  await apiInference({},{...row,model:'gpt-oss:20b-ocr-'+effort},[{role:'user',content:'2+2'}],'brief',3,async spec=>{assert.equal(spec.effort,effort);return {text:'4'};});
 }
 await apiInference({},{...row,model:'gpt-oss:20b-ocr-high'},[{role:'user',content:'2+2'}],'brief',3,async spec=>{assert.equal(spec.effort,'medium');return {text:'4'};},{effort:'medium'});
 await apiInference({},{...row,user_id:8,model:'qwen3.5:9b-fast'},photo,'brief',3,async spec=>{assert.equal(spec.model,'qwen3.5:9b-fast');assert.equal(spec.dialog_scope,'8:15');return {text:'fast photo'};},{dialog_id:15});
 await assert.rejects(apiInference({},{...row,model:'qwen3:4b-instruct'},photo,'brief',4,async()=>assert.fail()),/does not support images/);
});
