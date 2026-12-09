import test from 'node:test';
import assert from 'node:assert/strict';
import {createHmac} from 'node:crypto';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {readFile} from 'node:fs/promises';
import {issueSession,telegramIdentity,connectionEndpoint,connectionMenu,sharedPassword,scopedConfig,apiInference,FREE_MODEL} from '../src/connections.mjs';

test('removed website provider is rejected without using browser, API or credentials',async()=>{
 let called=0;
 await assert.rejects(apiInference({},{provider:'deepseek_web'},[{role:'user',content:'hello'}],'brief',91,async()=>{called++;}),/Web provider removed/);
 assert.equal(called,0);
});
const bot='test-bot-token',key=btoa(String.fromCharCode(...new Uint8Array(32).fill(4))),config={user_id:7,group_id:-10,account:'owner-account',model:'owner-model',group_all:true};
function identity(user,date=Math.floor(Date.now()/1000)){
 const p=new URLSearchParams({auth_date:String(date),query_id:'test-query',user:JSON.stringify({id:user})}),check=[...p.entries()].sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>k+'='+v).join('\n');
 const secret=createHmac('sha256','WebAppData').update(bot).digest();p.set('hash',createHmac('sha256',secret).update(check).digest('hex'));return p.toString();
}
test('Telegram identity rejects tampering, stale auth and duplicate fields',async()=>{
 assert.equal(await telegramIdentity(identity(8),bot),8);
 assert.equal(await telegramIdentity(identity(8).replace('%3A8','%3A9'),bot),null);
 assert.equal(await telegramIdentity(identity(8,1),bot),null);
 assert.equal(await telegramIdentity(identity(8)+'&auth_date=1',bot),null);
});
test('connections: one-time forms, encrypted keys, per-user scope, shared password revocation and safe free model',async()=>{
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:'export default {fetch(){return new Response("ok")}}',d1Databases:['DB']}));
 const oldFetch=globalThis.fetch;
 try{
  const DB=await mf.getD1Database('DB');for(const sql of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';').filter(s=>s.trim()))await DB.prepare(sql).run();
  for(const u of [8,9])await DB.prepare('INSERT INTO users VALUES(?,?,?,?,?)').bind(-10,u,'test','test',1).run();
  const env={DB,CREDENTIAL_KEY:key,TELEGRAM_TOKEN:bot,ADMIN_SECRET:'admin',AI:{run:async(model,body)=>{assert.equal(model,FREE_MODEL);assert.equal(body.max_tokens,512);return {response:'free answer'};}}};
  globalThis.fetch=async(url,options)=>{assert.equal(url,'https://api.groq.com/openai/v1/models');assert.equal(options.redirect,'error');return Response.json({data:[{id:'test-model'}]});};
  const apply=(token,user,body,path='/connect/apply')=>connectionEndpoint(new Request('https://test'+path,{method:'POST',headers:{Origin:'https://test','Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({init_data:identity(user),...body})}),env,config);
  let t=await issueSession(env,8);
  assert.equal((await apply(t,9,{provider:'workers_ai'})).status,403);
  let response=await apply(t,8,{provider:'groq',key:'private-test-api-key',model:'test-model'});assert.equal(response.status,200);assert(!JSON.stringify(await response.json()).includes('private-test-api-key'));
  assert.equal((await apply(t,8,{provider:'workers_ai'})).status,401);
  const row=await DB.prepare('SELECT * FROM user_connections WHERE user_id=8').first();assert(!row.secret.includes('private-test-api-key'));
  const msg=u=>({from:{id:u},chat:{id:u,type:'private'}});
  let scoped=await scopedConfig(env,config,msg(8));assert.equal(scoped.connection.provider,'groq');assert.notEqual(scoped.account,config.account);assert.equal(scoped.model,'test-model');
  let called=0;const result=await apiInference(env,row,[{role:'user',content:'hello'}],'instruction',1,async spec=>{called++;assert.equal(spec.api_key,'private-test-api-key');assert.equal(spec.kind,'api');return {text:'PC answer'};});assert.equal(result.text,'PC answer');assert.equal(called,1);
  await sharedPassword(env,'separate-test-password');
  assert.equal((await scopedConfig(env,config,msg(9))).block_generation,true);
  t=await issueSession(env,9);assert.equal((await apply(t,9,{provider:'shared',password:'wrong'})).status,400);assert.equal((await apply(t,9,{provider:'shared',password:'separate-test-password'})).status,200);
  scoped=await scopedConfig(env,config,msg(9));assert.equal(scoped.connection.provider,'shared');assert.notEqual(scoped.account,config.account);assert.notEqual(scoped.account,(await scopedConfig(env,config,msg(8))).account);
  assert.equal(JSON.parse(scoped.connection.options).web,true);
  await sharedPassword(env,'new-separate-test-password');assert.equal((await scopedConfig(env,config,msg(9))).block_generation,true);
  t=await issueSession(env,9);const fail=[];for(let i=0;i<6;i++)fail.push(await (await apply(t,9,{provider:'shared',password:'wrong'})).json());assert(fail.at(-1).error.includes('Too many'));
  t=await issueSession(env,8);response=await apply(t,8,{provider:'workers_ai'});assert.equal(response.status,200);const free=await DB.prepare('SELECT * FROM user_connections WHERE user_id=8').first();assert.equal((await apiInference(env,free,[{role:'user',content:'hello'}],'instruction',1)).text,'free answer');
  assert.equal(await scopedConfig(env,config,msg(999)),null);
  const joining=await scopedConfig(env,config,{...msg(999),text:'/start'});assert(joining.block_generation);assert.equal(joining.connection,null);
  const welcome=await connectionMenu(env,msg(999),joining,'https://test','start');
  assert.match(welcome.text,/Введите пароль|введите пароль/);
  assert.equal(welcome.reply_markup.inline_keyboard.length,2);
  assert(welcome.reply_markup.inline_keyboard[0][0].web_app.url.includes('provider=shared'));
  assert(!welcome.reply_markup.inline_keyboard[0][0].web_app.url.includes('advanced=1'));
  t=await issueSession(env,8);assert.equal((await apply(t,8,{provider:'deepseek_web'})).status,400);
  await DB.prepare("INSERT OR REPLACE INTO settings VALUES('desktop_web_ready','true')").run();
  await DB.prepare("INSERT OR REPLACE INTO settings VALUES('desktop_last',?)").bind(JSON.stringify(Date.now())).run();
  assert.equal((await apply(t,8,{provider:'deepseek_web',web:true})).status,400);
  const freeStill=await DB.prepare('SELECT * FROM user_connections WHERE user_id=8').first();assert.equal(freeStill.provider,'workers_ai');
  await sharedPassword(env,'1234','local_access');
  await DB.prepare("INSERT OR REPLACE INTO settings VALUES('local_ai_ready','true')").run();
  t=await issueSession(env,8);assert.equal((await apply(t,8,{provider:'local',password:'wrong'})).status,400);
  assert.equal((await apply(t,8,{provider:'local',password:'1234'})).status,200);
  const local=(await scopedConfig(env,config,msg(8)));assert.equal(local.connection.provider,'local');assert.equal(local.account,'user:8:local');assert.equal(local.web,true);
  await sharedPassword(env,'another-chatgpt-password');assert.equal((await scopedConfig(env,config,msg(8))).connection.provider,'local');
  t=await issueSession(env,8);assert.equal((await apply(t,8,{provider:'local',password:'1234',model:'qwen3.5:9b-text'})).status,200);assert.equal((await scopedConfig(env,config,msg(8))).account,local.account);
  const owner=await scopedConfig(env,config,msg(7));assert.equal(owner.account,'user:7:chatgpt');assert.equal(owner.block_generation,false);
  const page=await connectionEndpoint(new Request('https://test/connect'),env,config);assert.equal(page.headers.get('Cache-Control'),'no-store');assert(page.headers.get('Content-Security-Policy'));assert(!page.headers.has('Access-Control-Allow-Origin'));
 }finally{globalThis.fetch=oldFetch;await mf.dispose();}
});
