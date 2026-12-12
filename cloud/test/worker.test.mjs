import test from 'node:test';
import assert from 'node:assert/strict';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
import {sharedPassword,LOCAL_MODEL} from '../src/connections.mjs';
import {encrypt} from '../src/core.mjs';

test('D1 + webhook + queue + inference + reply + deduplication',async()=>{
 const requests=[];
 const bundle=await build({entryPoints:[fileURLToPath(new URL('../src/worker.mjs',import.meta.url))],bundle:true,write:false,format:'esm',external:['node:crypto']});
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:bundle.outputFiles[0].text,
  compatibilityDate:'2026-11-30',compatibilityFlags:['nodejs_compat'],d1Databases:['DB'],queueProducers:{JOBS:'testqueue'},
  queueConsumers:{testqueue:{maxBatchSize:1,maxRetries:0,maxConcurrency:1}},
  bindings:{DESKTOP_SECRET:'test-desktop',ADMIN_SECRET:'test-admin',WEBHOOK_SECRET:'test-webhook',TELEGRAM_TOKEN:'test-token',CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32)))},
  outboundService:async request=>{
   const url=new URL(request.url);const body=request.method==='POST'?await request.json().catch(()=>({})):null;requests.push({url:url.pathname,body});
   if(url.pathname.endsWith('/models'))return Response.json({models:[{slug:'test-model',visibility:'list',supported_reasoning_levels:[{effort:'low'}]}]});
   if(url.pathname.endsWith('/responses'))return new Response((body.tool_choice==='required'&&!JSON.stringify(body.input).includes('99999999')?'data: {"type":"response.output_item.done","item":{"type":"web_search_call"}}\n\n':'')+'data: '+JSON.stringify({type:'response.output_text.delta',delta:'ok'})+'\n\ndata: '+JSON.stringify({type:'response.completed',response:{usage:{total_tokens:3},output:[{type:'message',content:[{type:'output_text',text:'ok'}]}]}})+'\n\n');
   if(url.pathname.endsWith('/sendMessage'))return Response.json({ok:true,result:{message_id:123}});
   if(url.pathname.endsWith('/getWebhookInfo'))return Response.json({ok:true,result:{url:'https://test/telegram'}});
   if(['/answerCallbackQuery','/setMyCommands','/setChatMenuButton','/setWebhook'].some(x=>url.pathname.endsWith(x)))return Response.json({ok:true,result:true});
   if(url.pathname.endsWith('/sendPhoto'))return Response.json({ok:true,result:{message_id:124}});
   if(url.pathname.endsWith('/getFile'))return Response.json({ok:true,result:{file_path:'photos/test.jpg',file_size:1024*1024}});
   if(url.pathname.endsWith('/photos/test.jpg'))return new Response(new Uint8Array(1024*1024));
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
  // Operational routes must not load unrelated private grade/cache data.
  await db.prepare("INSERT INTO settings VALUES('grade_unrelated_private_cache','not-json')").run();
  assert.equal((await desktop('heartbeat')).status,200);
  assert.equal((await (await mf.dispatchFetch('https://test/health')).json()).configured,true);
  assert.equal((await (await mf.dispatchFetch('https://test/admin/status',{headers:{Authorization:'Bearer test-admin'}})).json()).route,'desktop');
  await db.prepare("DELETE FROM settings WHERE key='grade_unrelated_private_cache'").run();
  update.update_id=2;update.message.message_id=11;await post();
  for(let i=0;i<100;i++){row=await db.prepare('SELECT * FROM desktop_jobs WHERE id=2').first();if(row)break;await new Promise(r=>setTimeout(r,50));}
  assert.equal(row.state,'ready');assert(!row.spec.includes('test-access'));
  assert.equal((await (await desktop('next')).json()).job,2);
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
  assert.equal((await mf.dispatchFetch('https://test/admin/prompt',{method:'POST',body:JSON.stringify({global_prompt:'blocked'})})).status,401);
  assert.equal((await api('prompt',{global_prompt:'x'.repeat(20001)})).status,400);
  assert.equal((await api('prompt',{global_prompt:'New shared prompt'})).status,200);
  const promptSaved=await (await api('settings')).json();assert.equal(promptSaved.global_prompt,'New shared prompt');assert.equal(promptSaved.model,saved.model);assert.equal(promptSaved.effort,saved.effort);assert.equal(promptSaved.web,saved.web);
  const dialogues=await (await api('dialogs')).json();assert(dialogues.dialogs.length>0);assert(dialogues.dialogs.every(d=>d.model==='test-model'&&d.effort===''));
  let state=await (await api('status')).json();assert.equal(state.cloud_ready,true);assert.equal(state.route,'cloud');
  await desktop('heartbeat');state=await (await api('status')).json();assert.equal(state.route,'desktop');assert(state.heartbeat_age_ms<15000);
  assert.equal((await mf.dispatchFetch('https://test/admin/status')).status,401);
  await db.prepare("UPDATE settings SET value=? WHERE key='desktop_last'").bind(JSON.stringify(Date.now()-16000)).run();
  state=await (await api('status')).json();assert.equal(state.route,'cloud');assert.equal(state.cloud_ready,true);
  const commandPost=async(id,user,username,text,chat=-10)=>{
   const requestStart=requests.length;
   update.update_id=id;update.message={message_id:id+1000,from:{id:user,username},chat:{id:chat,type:chat<0?'supergroup':'private'},text};await post();
   let result;for(let i=0;i<150;i++){result=await db.prepare('SELECT status FROM inbox WHERE id=?').bind(id).first();if(['done','failed'].includes(result?.status))break;await new Promise(r=>setTimeout(r,30));}
   return {status:result?.status,text:requests.slice(requestStart).filter(r=>r.url.endsWith('/sendMessage')).map(r=>r.body.text).join('\n')};
  };
  assert.equal((await commandPost(100,8,'eight','/0')).status,'done');
  assert.equal((await commandPost(101,9,'nine','/0')).status,'done');
  const activeBefore=await db.prepare('SELECT dialog FROM active WHERE chat=-10').first();
  let filtered=await commandPost(102,8,'eight','/l @EIGHT');assert.match(filtered.text,/#1 /);assert(!filtered.text.includes('#4 '));
  assert.equal((await db.prepare('SELECT dialog FROM active WHERE chat=-10').first()).dialog,activeBefore.dialog);
  filtered=await commandPost(103,8,'eight','/l @eight 1');assert.match(filtered.text,/hello/);
  filtered=await commandPost(104,8,'eight','/l @nine 1');assert(!filtered.text.includes('hello'));
  filtered=await commandPost(105,7,'owner','/l @eight',7);assert.match(filtered.text,/Не видел/);assert(!filtered.text.includes('hello'));
  await commandPost(106,8,'renamed','/q');await commandPost(107,9,'eight','/q');
  await db.prepare("UPDATE dialogs SET title='ONLY_EIGHT_PRIVATE' WHERE id=1").run();
  filtered=await commandPost(108,9,'eight','/l @eight');assert.match(filtered.text,/#1 /);assert(!filtered.text.includes('ONLY_EIGHT_PRIVATE'));
  filtered=await commandPost(109,8,'renamed','/l @renamed');assert.match(filtered.text,/#1 /);
  await db.prepare("UPDATE messages SET content=? WHERE id=(SELECT MAX(id) FROM messages WHERE dialog=1 AND role='assistant')").bind(JSON.stringify('LONG_START '+ 'x'.repeat(16000)+' LONG_END')).run();
  filtered=await commandPost(110,8,'renamed','/l @renamed 1');assert.match(filtered.text,/часть 1\//);assert.match(filtered.text,/Далее: \/l @renamed 1 1 2/);
  filtered=await commandPost(111,8,'renamed','/l @renamed 1 1 3');assert.match(filtered.text,/LONG_END/);
  filtered=await commandPost(200,7,'owner','ЕГЭ информатика номер 12345',7);assert.equal(filtered.status,'done');
  const exam=requests.filter(r=>r.url.endsWith('/responses')).at(-1).body;assert.equal(exam.tool_choice,'required');assert.equal(exam.tools[0].filters.allowed_domains.length,10);
  filtered=await commandPost(201,7,'owner','99999999',7);assert.equal(filtered.status,'failed');assert.match(filtered.text,/Поиск не подтверждён/);
  const metrics=await (await api('latency')).json();assert(metrics.samples.some(s=>s.executor==='cloud'&&s.inference_ms>=0&&s.total_ms>=0));
  await db.prepare("INSERT INTO inbox(id,chat,payload,status,created) VALUES(300,-10,'{}','running',datetime('now','-25 minutes')),(301,-10,'{}','running',datetime('now','-25 minutes'))").run();
  await db.prepare('INSERT INTO job_metrics(job,started_ms) VALUES(301,?)').bind(Date.now()).run();
  await desktop('heartbeat');
  assert.equal((await db.prepare('SELECT status FROM inbox WHERE id=300').first()).status,'interrupted');
  assert.equal((await db.prepare('SELECT status FROM inbox WHERE id=301').first()).status,'running');
  update.update_id=400;update.message={message_id:1400,from:{id:8},chat:{id:-20,type:'supergroup'},text:'/connect'};await post();
  assert.equal(JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='group_id'").first()).value),-10);
  update.update_id=401;update.message.from.id=7;await post();
  assert.equal(JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='group_id'").first()).value),-20);
  update.update_id=402;update.message={message_id:1402,from:{id:7},chat:{id:-20,type:'group'},migrate_to_chat_id:-30};await post();
  assert.equal(JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='group_id'").first()).value),-30);
  const callsBeforeMenu=requests.filter(r=>r.url.endsWith('/responses')).length;
  assert.equal((await commandPost(700,7,'owner','/settings',7)).status,'done');
  assert(requests.filter(r=>r.url.endsWith('/sendMessage')).at(-1).body.reply_markup.inline_keyboard.length>0);
  const callback=async(id,user,chat,data)=>mf.dispatchFetch('https://test/telegram',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'test-webhook','Content-Type':'application/json'},body:JSON.stringify({update_id:id,callback_query:{id:'cb'+id,from:{id:user},data,message:{message_id:1700,chat:{id:chat,type:chat<0?'supergroup':'private'}}}})});
  await callback(701,7,7,'ui:account');
  assert.equal((await db.prepare('SELECT status FROM inbox WHERE id=701').first()).status,'done');
  assert.match(requests.filter(r=>r.url.endsWith('/sendMessage')).at(-1).body.text,/Можно отправить вопрос/);
  await callback(702,8,7,'ui:account');await callback(703,7,-10,'ui:account');await callback(704,7,7,'ui:unknown');
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM inbox WHERE id IN (702,703,704)').first()).n,0);
  assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,callsBeforeMenu);
  assert.equal((await api('bot-menu',{})).status,200);
  const menuCalls=requests.filter(r=>r.url.endsWith('/setMyCommands'));
  assert.equal(menuCalls.length,2);assert(menuCalls.every(r=>r.body.commands.some(x=>x.command==='account')));
  assert.deepEqual(requests.find(r=>r.url.endsWith('/setWebhook')).body.allowed_updates,['message','callback_query']);
  await sharedPassword({DB:db,CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32)))},'private-demo-test-password');
  await admin({daily_messages:20,unlimited_users:[]});
  const policy=JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='shared_access'").first()).value);
  for(const user of [8,9])await db.prepare("INSERT INTO user_connections VALUES(?,?,'shared','test-model','[]','',?,1,'{}')").bind(user,'private-'+user,policy.epoch).run();
  await db.prepare("UPDATE settings SET value='0' WHERE key='desktop_last'").run();
  assert.equal((await commandPost(800,8,'eight','/0',8)).status,'done');
  const a=await db.prepare("SELECT id FROM dialogs WHERE chat=8 AND account='user:8:chatgpt' ORDER BY id DESC LIMIT 1").first();assert(a);
  assert.equal((await commandPost(801,8,'eight','private user question',8)).status,'done');
  const denied=await commandPost(802,9,'nine','/'+a.id,9);assert.equal(denied.status,'failed');assert.match(denied.text,/не найден/);
  assert(!(await commandPost(803,9,'nine','/l',9)).text.includes('private user question'));
  assert(!(await commandPost(804,7,'owner','/l',7)).text.includes('private user question'));
  assert.match((await commandPost(805,8,'eight','/g7',8)).text,/Подключите свой дневник/);
  await sharedPassword({DB:db,CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32)))},'changed-demo-test-password');
  const afterRevoke=requests.filter(r=>r.url.endsWith('/responses')).length;
  assert.match((await commandPost(806,8,'eight','new question',8)).text,/Для доступа введите пароль/);
  assert.equal(requests.filter(r=>r.url.endsWith('/responses')).length,afterRevoke);
  const beforeReset=(await db.prepare('SELECT COUNT(*) n FROM dialogs').first()).n;
  assert.equal((await mf.dispatchFetch('https://test/admin/dialogs/reset',{method:'POST',body:JSON.stringify({confirm:'RESET_ALL_DIALOGS'})})).status,401);
  assert.equal((await api('dialogs/reset',{confirm:'wrong'})).status,400);
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM dialogs').first()).n,beforeReset);
  // This fixture deliberately leaves interrupted desktop jobs from its recovery checks.
  assert.equal((await api('dialogs/reset',{confirm:'RESET_ALL_DIALOGS'})).status,409);
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM dialogs').first()).n,beforeReset);
  await db.prepare("UPDATE inbox SET status='failed' WHERE status IN ('pending','running')").run();
  await db.prepare("UPDATE desktop_jobs SET state='interrupted' WHERE state IN ('ready','claimed')").run();
  const reset=await api('dialogs/reset',{confirm:'RESET_ALL_DIALOGS'});assert.equal(reset.status,200);
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM dialogs').first()).n,0);
  const restarted=await db.prepare("INSERT INTO dialogs(chat,account,title) VALUES(7,'owner','new')").run();assert.equal(restarted.meta.last_row_id,1);
  await sharedPassword({DB:db,CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32)))},'1234','local_access');
  const localPolicy=JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='local_access'").first()).value);
  for(const user of [8,9])await db.prepare("INSERT OR REPLACE INTO user_connections VALUES(?,?,'local','qwen3.5:9b','[]','',?,1,'{}')").bind(user,'local-'+user,localPolicy.epoch).run();
  assert.match((await commandPost(900,8,'eight','/0',8)).text,/#1 /);
  assert.match((await commandPost(901,9,'nine','/0',9)).text,/#1 /);
  const localA=await db.prepare("SELECT id FROM dialogs WHERE account='user:8:local'").first(),localB=await db.prepare("SELECT id FROM dialogs WHERE account='user:9:local'").first();assert.notEqual(localA.id,localB.id);
  assert.match((await commandPost(902,8,'eight','/l',8)).text,/\/1 —/);
  await db.prepare("INSERT INTO messages(dialog,role,content) VALUES(?,'user','\"only eight\"')").bind(localA.id).run();
  await db.prepare("INSERT INTO messages(dialog,role,content) VALUES(?,'user','\"only nine\"')").bind(localB.id).run();
  assert.equal((await commandPost(903,8,'eight','/rc '+localB.id,8)).status,'failed');
  assert.match((await commandPost(904,8,'eight','/r',8)).text,/Очистить чат #1/);
  assert.match((await commandPost(905,8,'eight','/rc '+localA.id,8)).text,/Чат #1 очищен/);
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM messages WHERE dialog=?').bind(localB.id).first()).n,1);
  const mediaSpec={kind:'local',model:'qwen3.5:9b',messages:[{role:'user',content:[{type:'image_ref',file_id:'file-allowed',mime:'image/jpeg'}]}]};
  await db.prepare("INSERT INTO desktop_jobs VALUES(950,'claimed',?,NULL)").bind(await encrypt(mediaSpec,btoa(String.fromCharCode(...new Uint8Array(32))))).run();
  assert.equal((await desktop('media',{id:950,file_id:'another-file'})).status,403);
  const downloaded=await desktop('media',{id:950,file_id:'file-allowed'});assert.equal(downloaded.status,200);assert.equal((await downloaded.arrayBuffer()).byteLength,1024*1024);
  await db.prepare('DELETE FROM desktop_jobs WHERE id=950').run();
  assert.equal((await desktop('media',{id:950,file_id:'file-allowed'})).status,409);
  await desktop('heartbeat',{local_ai_ready:true,local_ai_cooling:true,gpu_temperature:88});
  await desktop('heartbeat',{local_ai_ready:true,local_ai_cooling:true,gpu_temperature:87});
  assert.equal(requests.filter(r=>r.url.endsWith('/sendMessage')&&r.body.text.startsWith('Защита ПК:')).length,1);
  assert.equal((await (await api('status')).json()).local_ai_cooling,true);
  assert.equal((await (await desktop('heartbeat',{local_ai_ready:true,local_ai_cooling:false})).json()).local_ai_cooling,true); // restart cannot clear a hot latch without a sensor
  await desktop('heartbeat',{local_ai_ready:true,local_ai_cooling:false,gpu_temperature:69});
  assert.equal((await (await api('status')).json()).local_ai_cooling,false);
  assert.match((await commandPost(906,8,'eight','/0',8)).text,/один чат #1/);
  assert.match((await commandPost(907,8,'eight','/1',8)).text,/#1 /);
  const modeList=(await commandPost(908,8,'eight','/m',8)).text;
  assert.match(modeList,/\/m 1 — Быстрый текст/);assert.match(modeList,/\/m 2 — Быстрое фото/);assert.match(modeList,/\/m 3 — GPT-OSS 20B — низкое/);
  assert.match(modeList,/\/m 4 — GPT-OSS 20B — среднее/);assert.match(modeList,/\/m 5 — GPT-OSS 20B — высокое/);assert.match(modeList,/\/m 6 — Qwen 27B/);
  await commandPost(909,8,'eight','/m 2',8);
  assert.equal((await db.prepare('SELECT model FROM dialogs WHERE id=?').bind(localA.id).first()).model,'qwen3.5:9b-fast');
  await commandPost(910,8,'eight','/m 3',8);
  assert.equal((await db.prepare('SELECT model FROM dialogs WHERE id=?').bind(localA.id).first()).model,'gpt-oss:20b-ocr');
  assert.equal((await db.prepare("SELECT COUNT(*) n FROM dialogs WHERE account='user:8:local'").first()).n,1);
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM messages WHERE dialog=?').bind(localB.id).first()).n,1);
  const adminDialogs=await (await api('dialogs')).json();assert(adminDialogs.dialogs.some(d=>d.server_name==='@eight/1'));
  const localHistory=await (await mf.dispatchFetch('https://test/admin/dialogs/history?id='+localB.id,{headers:{Authorization:'Bearer test-admin'}})).json();assert(localHistory.text.includes('only nine'));
  assert.equal((await mf.dispatchFetch('https://test/admin/dialogs/history?id='+localB.id)).status,401);
  await admin({daily_messages:100,unlimited_users:[]});await desktop('heartbeat',{local_ai_ready:true});
  for(const id of [1001,1002]){
   const message={message_id:id,from:{id:8,username:'eight'},chat:{id:8,type:'private'},media_group_id:'album-test',photo:[{file_id:'small-'+id,file_size:100},{file_id:'large-'+id,file_size:2*1024*1024}],...(id===1001?{caption:'Реши кратко'}:{})};
   await mf.dispatchFetch('https://test/telegram',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'test-webhook','Content-Type':'application/json'},body:JSON.stringify({update_id:id,message})});
  }
  for(const id of [1001,1002]){
   let job;
   for(let i=0;i<160;i++){job=await db.prepare('SELECT state FROM desktop_jobs WHERE id=?').bind(id).first();if(job?.state==='ready')break;await new Promise(r=>setTimeout(r,50));}
   assert.equal(job?.state,'ready');
   const claimed=await (await desktop('claim',{id})).json();
   const content=claimed.messages.at(-1).content;assert(content.some(p=>p.type==='image_ref'&&p.file_id==='large-'+id));assert(!JSON.stringify(claimed).includes('data:image'));
   await desktop('result',{id,result:id===1001?{error:true,code:'local_image_unreadable'}:{text:'second photo answer'}});
  }
  for(let i=0;i<100;i++){if((await db.prepare('SELECT status FROM inbox WHERE id=1002').first()).status==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal((await db.prepare('SELECT status FROM inbox WHERE id=1001').first()).status,'failed');
  assert.equal((await db.prepare('SELECT status FROM inbox WHERE id=1002').first()).status,'done');
  assert(requests.some(r=>r.url.endsWith('/sendMessage')&&r.body.text.includes('Фото 2/2')&&r.body.text.includes('second photo answer')));
  const historyBeforeWarm=(await db.prepare('SELECT COUNT(*) n FROM messages').first()).n;
  await mf.dispatchFetch('https://test/telegram',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'test-webhook','Content-Type':'application/json'},body:JSON.stringify({update_id:2001,message:{message_id:2001,chat:{id:8,type:'private'},from:{id:8},text:'/warm'}})});
  for(let i=0;i<100;i++){if((await db.prepare('SELECT state FROM desktop_jobs WHERE id=2001').first())?.state==='ready')break;await new Promise(r=>setTimeout(r,50));}
  const warm=await (await desktop('claim',{id:2001})).json();assert.equal(warm.kind,'local_warm');
  const selectedWarm=await db.prepare("SELECT d.model FROM active a JOIN dialogs d ON d.id=a.dialog WHERE a.chat=8 AND a.account='user:8:local'").first();assert.equal(warm.model,selectedWarm.model);
  await desktop('result',{id:2001,result:{text:'Модель готова'}});
  for(let i=0;i<100;i++){if((await db.prepare('SELECT status FROM inbox WHERE id=2001').first())?.status==='done')break;await new Promise(r=>setTimeout(r,50));}
  assert.equal((await db.prepare('SELECT COUNT(*) n FROM messages').first()).n,historyBeforeWarm);
  assert.equal((await mf.dispatchFetch('https://test/desktop/offline',{method:'POST'})).status,401);
  assert.equal((await desktop('offline',{})).status,200);
  assert.equal(JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='desktop_last'").first()).value),0);
  assert.equal(JSON.parse((await db.prepare("SELECT value FROM settings WHERE key='local_ai_ready'").first()).value),false);
 }finally{await mf.dispose();}
});
