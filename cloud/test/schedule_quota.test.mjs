import test from 'node:test';
import assert from 'node:assert/strict';
import {automaticDue,nextSlot} from '../src/grade_schedule.mjs';
import {LIMITS,quotaLevel,quotaCheck,quotaDeliver} from '../src/usage_quotas.mjs';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
const t=s=>Date.parse('2026-12-05T'+s+'+03:00')/1000;
test('Moscow slots, nightly pause, one attempt per hour and 17:00 inclusive',()=>{
 for(const h of ['09','10','16','17'])assert(automaticDue(t(h+':00:00')));
 for(const s of ['08:59:59','17:05:00','18:00:00','00:00:00'])assert(!automaticDue(t(s)));
 assert(!automaticDue(t('12:01:00'),t('12:00:00')));assert(automaticDue(t('12:01:00'),t('11:00:00')));
 assert.equal(nextSlot(t('16:00:00')),t('17:00:00'));assert.equal(nextSlot(t('17:00:00')),t('09:00:00')+86400);
});
test('quota thresholds include 11%, all resources, and jumps below critical',()=>{
 for(const k of Object.keys(LIMITS))for(const [used,level] of [[.49,0],[.5,50],[.88,50],[.89,10],[1,10]])assert.equal(quotaLevel({...Object.fromEntries(Object.keys(LIMITS).map(k=>[k,0])),[k]:LIMITS[k]*used}),level);
});
test('daily alert deduplication, owner-only delivery and new-day reset',async()=>{
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:'export default {fetch(){return new Response("ok")}}',d1Databases:['DB']}));const oldFetch=globalThis.fetch,oldNow=Date.now;
 try{const DB=await mf.getD1Database('DB');await DB.prepare('CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT)').run();await DB.prepare("INSERT INTO settings VALUES('user_id','7')").run();
 let used=50000,clock=Date.parse('2026-12-05T12:00:00Z');Date.now=()=>clock;
 globalThis.fetch=async()=>Response.json({data:{viewer:{accounts:[{workersInvocationsAdaptive:[{sum:{requests:used}}],d1AnalyticsAdaptiveGroups:[],queueMessageOperationsAdaptiveGroups:[]}]}}});
 const messages=[],jobs=[],env={DB,CLOUDFLARE_ANALYTICS_TOKEN:'test',CLOUDFLARE_ACCOUNT_ID:'test',JOBS:{send:async x=>jobs.push(x)}};
 const deliver=()=>quotaDeliver(env,async(e,method,p)=>messages.push(p));
 // quotaDeliver calendar uses Date constructor; use current UTC day for this test.
 clock=oldNow();await quotaCheck(env);await quotaCheck(env);await deliver();await deliver();assert.equal(messages.length,1);assert.equal(messages[0].chat_id,7);
 used=89000;await quotaCheck(env);await deliver();assert.equal(messages.length,2);await quotaCheck(env);await deliver();assert.equal(messages.length,2);
 clock+=86400000;await quotaCheck(env);assert.equal((await DB.prepare("SELECT count(*) n FROM settings WHERE key LIKE 'quota_alert:%'").first()).n,4);
 }finally{globalThis.fetch=oldFetch;Date.now=oldNow;await mf.dispose();}
});
