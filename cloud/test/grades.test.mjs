import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {gradeStats,gradeChanges,gradeReport,gradeDeliver,gradeStatusText} from '../src/grades.mjs';
import {encrypt} from '../src/core.mjs';
const snapshot=()=>({period:'2026-09-01/2027-01-10',complete:true,warnings:[],subjects:[{name:'Математика',official_weighted:'4',finals:[],marks:[1,2].map(n=>({key:'m:'+n,id:n,assignment_id:100+n,value:'4',weight:'1',lesson_date:'2026-12-01',set_date:null,type:'Работа'}))}]});

test('status exposes stale data, active executor, next attempt and report cooldown',()=>{
 const state={enabled:true,checked:100,last_attempt:200,next_check:1000,interval:900,active_executor:'cloud'};
 assert.match(gradeStatusText(state,36000),/Данные устарели/);assert.match(gradeStatusText(state,36000),/задерживается/);
 assert.match(gradeStatusText({...state,checked:35990,checking:true,reports_after:37000},36000),/Сейчас выполняется/);
});

test('exact cloud arithmetic, missing coefficients, strict 4.5 and metadata-only enrichment',()=>{
 const s=snapshot();assert.equal(gradeStats(s.subjects[0],'1').needed,2);s.subjects[0].marks[1].value='5';assert.equal(gradeStats(s.subjects[0]).below,false);
 s.subjects[0].marks[0].value='3';s.subjects[0].marks[0].weight='1.3';assert.equal(gradeStats(s.subjects[0],'1').needed,3);
 s.subjects[0].marks[0].weight=null;assert.equal(gradeStats(s.subjects[0],'1').needed,null);
 const a=snapshot(),b=structuredClone(a);b.subjects[0].marks[0].set_date='2026-12-02';assert.deepEqual(gradeChanges(a,b),[]);
 b.subjects[0].marks[0].id=null;assert.deepEqual(gradeChanges(a,b),[]);
 b.subjects[0].marks.pop();assert.equal(gradeChanges(a,b)[0].kind,'deleted');assert(gradeReport(a).includes('1 × 5₁₀'));assert(!gradeReport(a).includes('4₁ 4₁'));
});

test('shared D1 lease, fencing, durable history, owner-only commands and no change deduplication',async()=>{
 const bundle=await build({entryPoints:[fileURLToPath(new URL('../src/worker.mjs',import.meta.url))],bundle:true,write:false,format:'esm',external:['node:crypto']});
 const sent=[],modelCalls=[];
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:bundle.outputFiles[0].text,compatibilityDate:'2026-11-30',compatibilityFlags:['nodejs_compat'],d1Databases:['DB'],queueProducers:{JOBS:'grade-test'},queueConsumers:{'grade-test':{maxBatchSize:1,maxConcurrency:1,maxRetries:0}},bindings:{DESKTOP_SECRET:'desktop',ADMIN_SECRET:'admin',TELEGRAM_TOKEN:'test-token',WEBHOOK_SECRET:'webhook',CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32).fill(1)))},outboundService:async request=>{
  if(request.url.includes('api.telegram.org')){const body=await request.json();sent.push(body);return Response.json({ok:true,result:{message_id:sent.length}});}
  if(request.url.endsWith('/models'))return Response.json({models:[{slug:'gpt-6-luna',visibility:'list',supported_reasoning_levels:[{effort:'low'}]}]});
  if(request.url.endsWith('/responses')){modelCalls.push(await request.json());return Response.json({error:{code:'subscription_sharing_usage_limit_exceeded'}},{status:429});}
  return Response.json({error:'unavailable'},{status:503});
 }}));
 try{
  const db=await mf.getD1Database('DB');for(const sql of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';').filter(s=>s.trim()))await db.prepare(sql).run();
  await db.prepare('INSERT INTO credentials VALUES(1,?)').bind(await encrypt({client_id:'test-client',access_token:'test-access',refresh_token:'test-refresh',expires_at:Date.now()/1000+3600,scopes:['chatgpt.tokens.use.direct']},btoa(String.fromCharCode(...new Uint8Array(32).fill(1))))).run();
  for(const [k,v] of Object.entries({user_id:7,group_id:-10,group_all:true,account:'account',ready:true,grade:{enabled:true,mode:'auto',interval:900,five_weight:'1',school:1,ai_brief:true}}))await db.prepare('INSERT OR REPLACE INTO settings VALUES(?,?)').bind(k,JSON.stringify(v)).run();
  const api=(action,body={},secret='desktop')=>mf.dispatchFetch('https://test/grades/'+action,{method:'POST',headers:{Authorization:'Bearer '+secret},body:JSON.stringify(body)});
  assert.equal((await api('state',{},'wrong')).status,401);
  const config={enabled:true,mode:'auto',interval:900,five_weight:'10',school:1,ai_brief:true};
  let saved=await(await api('configure',{...config,expected_revision:0})).json();assert.equal(saved.config_revision,1);
  assert.equal((await api('configure',{...config,interval:1800,expected_revision:0})).status,409);
  assert.equal((await(await api('state')).json()).interval,3600);
  const race=await Promise.all([api('configure',{...config,expected_revision:1}),api('configure',{...config,expected_revision:1})]);
  assert.deepEqual(race.map(r=>r.status).sort(),[200,409]);
  assert.equal((await(await api('state')).json()).config_revision,2);
  const lease=await(await api('claim',{force:true})).json();assert(lease.token);assert.equal((await(await api('claim',{force:true})).json()).token,null);
  let state=await(await api('commit',{token:lease.token,snapshot:snapshot()})).json();assert.equal(state.revision,1);assert.equal(state.history.length,1);assert.equal(state.next_check%900,0);
  assert.equal((await api('commit',{token:lease.token,snapshot:snapshot()})).status,400);
  const next=await(await api('claim',{force:true})).json();state=await(await api('commit',{token:next.token,snapshot:snapshot()})).json();assert.equal(state.revision,1);
  const stale=await(await api('claim',{force:true})).json();await db.prepare('UPDATE grade_lease SET expires=0').run();const fresh=await(await api('claim',{force:true})).json();assert(fresh.token&&fresh.token!==stale.token);assert.equal((await api('commit',{token:stale.token,snapshot:snapshot()})).status,400);
  await api('fail',{token:fresh.token,error:'incomplete_report'});state=await(await api('state')).json();assert.equal(state.revision,1);assert.equal(state.error,'incomplete_report');assert.equal(state.snapshot.subjects[0].marks.length,2);
  const post=async(id,user,chat,text)=>mf.dispatchFetch('https://test/telegram',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'webhook'},body:JSON.stringify({update_id:id,message:{message_id:id,chat:{id:chat,type:chat<0?'supergroup':'private'},from:{id:user},text}})});
  await post(900,8,-10,'/ga');await post(901,7,7,'/ga');await post(902,7,7,'/gm');await post(903,7,7,'/g2');
  for(let i=0;i<100&&!sent.some(x=>x.text?.startsWith('Все оценки:'));i++)await new Promise(r=>setTimeout(r,20));
  assert(sent.some(x=>x.chat_id===-10&&x.text.includes('только владельцу')));
  assert(sent.some(x=>x.chat_id===7&&x.text.startsWith('Все оценки:')));
  for(let i=0;i<100&&!sent.some(x=>x.text?.startsWith('Ниже 4,5:'));i++)await new Promise(r=>setTimeout(r,20));
  assert(sent.some(x=>x.chat_id===7&&x.text.includes('/g7')));
  assert(sent.some(x=>x.chat_id===7&&x.text.startsWith('Ниже 4,5:')&&!x.text.includes('4₁ 4₁')));
  assert(!sent.some(x=>x.chat_id===-10&&x.text.includes('Математика')));
  assert((await db.prepare('SELECT COUNT(*) AS n FROM grade_history').first()).n===1);
  assert.equal(modelCalls.length,1);const body=modelCalls[0];assert.equal(body.model,'gpt-6-luna');assert.equal(body.reasoning.effort,'low');assert.equal(body.max_output_tokens,undefined);assert.equal(body.stream,true);assert.equal(body.tools,undefined);assert(!JSON.stringify(body).includes('assignment_id'));
  await db.prepare("INSERT INTO grade_outbox(id,revision,part,text) VALUES('uncertain',999,0,'test')").run();
  let attempts=0;const fail=async()=>{attempts++;throw new Error('network timeout');};
  await gradeDeliver({DB:db},fail,async()=>[],async()=>'test');await gradeDeliver({DB:db},fail,async()=>[],async()=>'test');
  assert.equal(attempts,1);assert.equal((await db.prepare("SELECT status FROM grade_outbox WHERE id='uncertain'").first()).status,'uncertain');
 }finally{await mf.dispose();}
});
