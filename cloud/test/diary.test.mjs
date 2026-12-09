import test from 'node:test';
import assert from 'node:assert/strict';
import {createHmac} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {issueSession,formProof} from '../src/connections.mjs';
import {diaryEndpoint,diaryCheck,diaryDeliver,diaryCommand,diaryConnection,diaryView,enqueueDiary} from '../src/diary.mjs';
import {SchoolError} from '../src/grade_school.mjs';
import {encrypt,decrypt} from '../src/core.mjs';
const key=btoa(String.fromCharCode(...new Uint8Array(32).fill(17))),bot='diary-test-bot';
function identity(user){const p=new URLSearchParams({auth_date:String(Math.floor(Date.now()/1000)),user:JSON.stringify({id:user})}),text=[...p.entries()].sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>k+'='+v).join('\n'),secret=createHmac('sha256','WebAppData').update(bot).digest();p.set('hash',createHmac('sha256',secret).update(text).digest('hex'));return p.toString();}
const snapshot=name=>({complete:true,period:'2026-09-01/2027-01-15',warnings:[],subjects:[{name,official_weighted:'4',finals:[],marks:[{key:'a:1',value:'4',weight:'10',lesson_date:'2026-12-01'}]}]});
async function setup(){
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:'export default{fetch(){return new Response("ok")}}',d1Databases:['DB']})),DB=await mf.getD1Database('DB');
 for(const sql of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';').filter(s=>s.trim()))await DB.prepare(sql).run();
 await DB.prepare("INSERT INTO settings VALUES('grade',?)").bind(JSON.stringify({url:'https://school.example',school:1,enabled:true})).run();await DB.prepare("INSERT INTO settings VALUES('user_id','7')").run();
 const jobs=[],env={DB,CREDENTIAL_KEY:key,TELEGRAM_TOKEN:bot,JOBS:{send:async x=>jobs.push(x)},FORM_LIMITER:{limit:async()=>({success:true})}},data=new Map(),calls=[];
 const schoolFactory=(scoped,c)=>({authorize:async saved=>{calls.push(scoped.GRADE_LOGIN);assert.equal(c.url,'https://school.example');if(scoped.GRADE_PASSWORD!=='correct-test-password')throw new SchoolError('manual_login');if(saved)assert((await decrypt(saved,key)).login===scoped.GRADE_LOGIN);},saved:()=>encrypt({login:scoped.GRADE_LOGIN,at:'test-school-session'},key),snapshot:async()=>structuredClone(data.get(scoped.GRADE_LOGIN)||snapshot(scoped.GRADE_LOGIN))});
 const ticket=async user=>{const token=await issueSession(env,user,'telegram_diary');return {token,proof:await formProof(env,token),user};};
 const call=(t,path,p={},signed=t.user)=>diaryEndpoint(new Request('https://test'+path,{method:'POST',headers:{Origin:'https://test','Content-Type':'application/json',Authorization:'Bearer '+t.token,'X-Form-Proof':t.proof},body:JSON.stringify({init_data:identity(signed),...p})}),env,{schoolFactory});
 const connect=async(user,login='user'+user)=>{const t=await ticket(user),r=await call(t,'/diary/connect',{login,password:'correct-test-password',consent:true});assert.equal(r.status,200);return r.json();};
 return {mf,env,DB,jobs,data,calls,schoolFactory,ticket,call,connect};
}
test('personal diaries isolate credentials, reports, leases, delivery and deletion',async()=>{
 const x=await setup();try{
  const {env,DB,call,ticket,connect,schoolFactory}=x;
  const t=await ticket(8);await assert.rejects(call(t,'/diary/status',{},9),e=>e.status===403);await assert.rejects(call(t,'/diary/status',{user_id:9}),e=>e.status===400);
  const a=await connect(8),b=await connect(9);assert(a.notifications&&a.ai_brief&&b.notifications);assert(!JSON.stringify(a).includes('correct-test-password'));
  const r8=await diaryConnection(env,8),r9=await diaryConnection(env,9);assert(!r8.secret.includes('correct-test-password'));assert(!r8.secret.includes('user8'));assert.equal((await decrypt(r8.secret,key)).user_id,8);
  await Promise.all([diaryCheck(env,8,r8.generation,{schoolFactory}),diaryCheck(env,9,r9.generation,{schoolFactory})]);
  assert((await diaryView(env,8)).history[0].report.includes('user8'));assert(!JSON.stringify(await diaryView(env,8)).includes('user9'));
  const sent=[];const send=async(e,method,body)=>{sent.push(body);return {message_id:sent.length};};
  await diaryDeliver(env,8,send,async text=>text+'\nФальшивое число: 999');await diaryDeliver(env,8,send);await diaryDeliver(env,9,send,async text=>text);
  assert.equal(sent.length,2);assert.equal(sent[0].chat_id,8);assert(!sent[0].text.includes('999'));assert(sent[1].text.includes('user9'));
  assert(!await enqueueDiary(env,8,true));
  // An unchanged average is recorded but does not create another notification.
  x.data.set('user8',snapshot('user8'));x.data.get('user8').subjects[0].marks.push({key:'a:2',value:'4',weight:'10',lesson_date:'2026-12-02'});
  await diaryCheck(env,8,r8.generation,{schoolFactory});assert.equal((await diaryView(env,8)).revision,2);await diaryDeliver(env,8,send);assert.equal(sent.length,2);
  const remove=await ticket(8);await assert.rejects(call(remove,'/diary/disconnect',{confirm:'no'}),e=>e.status===400);await call(remove,'/diary/disconnect',{confirm:'DELETE_MY_DIARY'});
  assert.equal(await diaryConnection(env,8),null);assert(await diaryConnection(env,9));assert.equal((await DB.prepare('SELECT COUNT(*) n FROM diary_history WHERE user_id=8').first()).n,0);assert((await diaryView(env,9)).history.length);
  await assert.rejects(call(remove,'/diary/status'),e=>e.status===401);
 }finally{await x.mf.dispose();}
});
test('expired or forged forms fail before any school request, with durable login throttling',async()=>{
 const x=await setup();try{
  const t=await x.ticket(8);let queried=0;
  await assert.rejects(diaryEndpoint(new Request('https://test/diary/status',{method:'POST',headers:{Origin:'https://test','Content-Type':'application/json',Authorization:'Bearer '+'a'.repeat(43)},body:'{}'}),{...x.env,DB:{prepare(){queried++;throw Error('must not query');}}}),e=>e.status===401);assert.equal(queried,0);
  for(let i=0;i<5;i++)await assert.rejects(x.call(t,'/diary/connect',{login:'bad-user',password:'wrong',consent:true}),e=>e.status===400);
  await assert.rejects(x.call(t,'/diary/connect',{login:'bad-user',password:'wrong',consent:true}),e=>e.status===429);assert.equal(x.calls.length,5);
  const ai=await issueSession(x.env,9,'telegram');await assert.rejects(x.call({token:ai,proof:await formProof(x.env,ai),user:9},'/diary/status'),e=>e.status===401);
  const expired=await x.ticket(10);await x.DB.prepare('UPDATE connection_sessions SET expires=0 WHERE user_id=10').run();await assert.rejects(x.call(expired,'/diary/status'),e=>e.status===401);
 }finally{await x.mf.dispose();}
});
test('late checks and pending model formatting cannot resurrect deleted or replaced accounts',async()=>{
 const x=await setup();try{
  await x.connect(8);const old=await diaryConnection(x.env,8);let finish,entered;const started=new Promise(resolve=>entered=resolve),gate=new Promise(resolve=>finish=resolve);
  const slow=(env,c)=>{const client=x.schoolFactory(env,c);client.snapshot=async()=>{entered();await gate;return snapshot('OLD_PRIVATE_SUBJECT');};return client;};
  const running=diaryCheck(x.env,8,old.generation,{schoolFactory:slow});await started;
  await x.connect(8,'replacement');finish();await running;assert.equal((await diaryView(x.env,8)).revision,0);assert(!(await diaryView(x.env,8)).history.length);
  const row=await diaryConnection(x.env,8);await diaryCheck(x.env,8,row.generation,{schoolFactory:x.schoolFactory});
  let releaseModel,modelEntered;const modelStarted=new Promise(resolve=>modelEntered=resolve),modelGate=new Promise(resolve=>releaseModel=resolve),sent=[];
  const delivery=diaryDeliver(x.env,8,async(e,m,b)=>{sent.push(b);return {message_id:1};},async text=>{modelEntered();await modelGate;return text;});await modelStarted;
  await x.call(await x.ticket(8),'/diary/disconnect',{confirm:'DELETE_MY_DIARY'});releaseModel();await delivery;assert.equal(sent.length,0);
 }finally{await x.mf.dispose();}
});
test('incomplete school reports preserve previous grades and notification settings are scoped',async()=>{
 const x=await setup();try{
  await x.connect(8);await x.connect(9);const row=await diaryConnection(x.env,8);await diaryCheck(x.env,8,row.generation,{schoolFactory:x.schoolFactory});
  const off=await x.ticket(8);const body=await(await x.call(off,'/diary/settings',{enabled:true,notifications:false,ai_brief:false})).json();assert(!body.notifications);assert((await diaryView(x.env,9)).notifications);
  const reply=await diaryCommand(x.env,{from:{id:8},chat:{id:8,type:'private'}},'g6');assert(reply.includes('вкл.'));
  const sent=[];await diaryDeliver(x.env,8,async(e,m,b)=>{sent.push(b);return {message_id:1};});assert.equal(sent.length,0);
  x.data.set('user8',{complete:false,subjects:[]});await diaryCheck(x.env,8,row.generation,{schoolFactory:x.schoolFactory});const view=await diaryView(x.env,8);assert.equal(view.revision,1);assert(view.error.includes('неполные'));assert(view.history[0].report.includes('user8'));
 }finally{await x.mf.dispose();}
});
test('only the owner can import the existing setup and duplicate queue messages do not recheck school',async()=>{
 const x=await setup();try{
  x.env.GRADE_LOGIN='owner-test-login';x.env.GRADE_PASSWORD='correct-test-password';
  await assert.rejects(x.call(await x.ticket(8),'/diary/connect',{use_existing:true,consent:true}),e=>e.status===403);
  assert.equal((await diaryView(x.env,8)).import_available,false);assert.equal((await diaryView(x.env,7)).import_available,true);
  await x.DB.prepare('UPDATE grade_state SET snapshot=? WHERE id=1').bind('legacy-owner-snapshot').run();
  const result=await(await x.call(await x.ticket(7),'/diary/connect',{use_existing:true,consent:true})).json();assert(result.connected);
  assert.equal(JSON.parse((await x.DB.prepare("SELECT value FROM settings WHERE key='grade'").first()).value).enabled,true);
  assert.equal((await x.DB.prepare('SELECT snapshot FROM grade_state WHERE id=1').first()).snapshot,'legacy-owner-snapshot');
  const job=x.jobs.find(j=>j.diary_check===7);assert(job.check_token);
  const before=x.calls.length;await diaryCheck(x.env,7,job.generation,{schoolFactory:x.schoolFactory,checkToken:job.check_token});
  const checked=x.calls.length;assert.equal(checked,before+1);
  assert.equal(JSON.parse((await x.DB.prepare("SELECT value FROM settings WHERE key='grade'").first()).value).enabled,false);
  await diaryCheck(x.env,7,job.generation,{schoolFactory:x.schoolFactory,checkToken:job.check_token});assert.equal(x.calls.length,checked);
 }finally{await x.mf.dispose();}
});
