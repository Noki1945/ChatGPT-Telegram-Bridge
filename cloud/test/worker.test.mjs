import test from 'node:test';
import assert from 'node:assert/strict';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';

test('D1 + webhook + queue + inference + reply + deduplication',async()=>{
 const requests=[];
 const bundle=await build({entryPoints:[fileURLToPath(new URL('../src/worker.mjs',import.meta.url))],bundle:true,write:false,format:'esm'});
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:bundle.outputFiles[0].text,
  compatibilityDate:'2026-11-30',d1Databases:['DB'],queueProducers:{JOBS:'testqueue'},
  queueConsumers:{testqueue:{maxBatchSize:1,maxRetries:0,maxConcurrency:1}},
  bindings:{DESKTOP_SECRET:'test-desktop',ADMIN_SECRET:'test-admin',WEBHOOK_SECRET:'test-webhook',TELEGRAM_TOKEN:'test-token',CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32)))},
  outboundService:async request=>{
   const url=new URL(request.url);const body=request.method==='POST'?await request.json().catch(()=>({})):null;requests.push({url:url.pathname,body});
   if(url.pathname.endsWith('/models'))return Response.json({models:[{slug:'test-model',visibility:'list',supported_reasoning_levels:[{effort:'low'}]}]});
   if(url.pathname.endsWith('/responses'))return new Response('data: '+JSON.stringify({type:'response.output_text.delta',delta:'ok'})+'\n\ndata: '+JSON.stringify({type:'response.completed',response:{usage:{total_tokens:3},output:[{type:'message',content:[{type:'output_text',text:'ok'}]}]}})+'\n\n');
   if(url.pathname.endsWith('/sendMessage'))return Response.json({ok:true,result:{message_id:123}});
   if(url.pathname.endsWith('/sendPhoto'))return Response.json({ok:true,result:{message_id:124}});
   return Response.json({error:'unexpected mock request'}, {status:400});
  }}));
 try{
  const db=await mf.getD1Database('DB');
  for(const sql of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';').filter(s=>s.trim()))await db.prepare(sql).run();
  const payload={config:{user_id:7,group_id:-10,group_all:true,account:'test-account',model:'test-model',web:true},
    credentials:{client_id:'test-issued',access_token:'test-access',refresh_token:'test-refresh',expires_at:Date.now()/1000+3600,scopes:['chatgpt.tokens.use.direct']}};
  let r=await mf.dispatchFetch('https://test/admin/bootstrap',{method:'POST',headers:{Authorization:'Bearer test-admin','Content-Type':'application/json'},body:JSON.stringify(payload)});
  assert.equal(r.status,200);
  assert.equal((await (await mf.dispatchFetch('https://test/health')).json()).configured,true);
  r=await mf.dispatchFetch('https://test/admin/bootstrap',{method:'POST',body:'{}'});assert.equal(r.status,401);
  const update={update_id:1,message:{message_id:10,from:{id:8},chat:{id:-10,type:'supergroup'},text:'hello'}};
  r=await mf.dispatchFetch('https://test/telegram',{method:'POST',body:JSON.stringify(update)});assert.equal(r.status,401);
  const post=()=>mf.dispatchFetch('https://test/telegram',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'test-webhook','Content-Type':'application/json'},body:JSON.stringify(update)});
  assert.equal((await post()).status,200);
  let row;
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM inbox WHERE id=1').first();if(row?.status==='done'||row?.status==='failed')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.status,'done');
  const inference=requests.find(r=>r.url.endsWith('/responses')).body;
  assert.deepEqual(inference.reasoning,{effort:'low'});assert.deepEqual(inference.tools,[{type:'web_search'}]);assert.equal(inference.store,false);
  assert.equal(requests.find(r=>r.url.endsWith('/sendMessage')).body.chat_id,-10);
  await post();await new Promise(r=>setTimeout(r,100));
  assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,1);
  const credentials=await db.prepare('SELECT value FROM credentials').first();assert(!credentials.value.includes('test-refresh'));
  const publicHealth=JSON.stringify(await (await mf.dispatchFetch('https://test/health')).json());assert(!publicHealth.includes('test-account'));
  const admin=p=>mf.dispatchFetch('https://test/admin/quota',{method:'POST',headers:{Authorization:'Bearer test-admin'},body:JSON.stringify(p)});
  assert.equal((await admin({daily_messages:2,unlimited_users:[]})).status,200);
  const desktop=(path,p={})=>mf.dispatchFetch('https://test/desktop/'+path,{method:'POST',headers:{Authorization:'Bearer test-desktop'},body:JSON.stringify(p)});
  assert.equal((await desktop('heartbeat')).status,200);
  update.update_id=2;update.message.message_id=11;await post();
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM desktop_jobs WHERE id=2').first();if(row)break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.state,'ready');assert(!row.spec.includes('test-access'));
  const claim=await desktop('claim',{id:2});assert.equal(claim.status,200);assert.equal((await claim.json()).access,'test-access');
  assert.equal((await desktop('claim',{id:2})).status,409);
  assert.equal((await desktop('result',{id:2,result:{text:'desktop response\n```diagram\n{"nodes":[{"id":"A","label":"PC"}],"edges":[]}\n```',usage:{total_tokens:3}}})).status,200);
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM inbox WHERE id=2').first();if(row.status==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.status,'done');assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,1);
  assert.equal(requests.filter(r=>r.url.endsWith('/sendPhoto')).length,1);
  await db.prepare("UPDATE settings SET value='0' WHERE key='desktop_last'").run();
  update.update_id=3;await post();
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM inbox WHERE id=3').first();if(row.status==='failed')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.status,'failed');assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,1);
  update.update_id=4;update.message.from.id=7;update.message.chat={id:7,type:'private'};await post();
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM inbox WHERE id=4').first();if(row.status==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.status,'done');assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,2);
  assert.equal((await desktop('result',{id:2,result:{text:'late'}})).status,409);
  update.update_id=5;update.message.from.id=9;update.message.chat={id:-10,type:'supergroup'};await post();
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM inbox WHERE id=5').first();if(row.status==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.status,'done');assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,3);
  update.update_id=6;update.message.from.id=8;update.message.text='/q';await post();
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM inbox WHERE id=6').first();if(row.status==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.status,'done');assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,3);
  assert.match(requests.filter(r=>r.url.endsWith('/sendMessage')).at(-1).body.text,/2\/2/);
  const api=(path,body)=>mf.dispatchFetch('https://test/admin/'+path,{method:body===undefined?'GET':'POST',headers:{Authorization:'Bearer test-admin'},body:body===undefined?undefined:JSON.stringify(body)});
  assert.equal((await api('models',{})).status,200);
  let catalog;
  for(let i=0;i<100;i++){catalog=await (await api('models')).json();if(catalog.state==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(catalog.models[0].slug,'test-model');
  const settings={model:'invalid',global_prompt:'shared',effort:'low',web:true,apply_dialogs:true};
  assert.equal((await api('settings',settings)).status,400);
  assert.equal((await api('settings',{...settings,model:'test-model'})).status,200);
  const saved=await (await api('settings')).json();assert.equal(saved.model,'test-model');
  const dialogues=await (await api('dialogs')).json();assert(dialogues.dialogs.length>0);assert(dialogues.dialogs.every(d=>d.model==='test-model'&&d.effort===''));
  let state=await (await api('status')).json();assert.equal(state.cloud_ready,true);assert.equal(state.route,'cloud');
  await desktop('heartbeat');state=await (await api('status')).json();assert.equal(state.route,'desktop');assert(state.heartbeat_age_ms<15000);
  assert.equal((await mf.dispatchFetch('https://test/admin/status')).status,401);
  await db.prepare("UPDATE settings SET value=? WHERE key='desktop_last'").bind(JSON.stringify(Date.now()-16000)).run();
  state=await (await api('status')).json();assert.equal(state.route,'cloud');assert.equal(state.cloud_ready,true);
 }finally{await mf.dispose();}
});
