import test from 'node:test';
import assert from 'node:assert/strict';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {build} from 'esbuild';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {scopedConfig} from '../src/connections.mjs';

test('new installation can use personal providers without subscription credentials; admin setup stays authenticated',async()=>{
 const bundle=await build({entryPoints:[fileURLToPath(new URL('../src/worker.mjs',import.meta.url))],bundle:true,write:false,format:'esm',external:['node:crypto']});
 const mf=new Miniflare(convertV4MiniflareOptions({modules:true,script:bundle.outputFiles[0].text,compatibilityDate:'2026-11-30',compatibilityFlags:['nodejs_compat'],d1Databases:['DB'],queueProducers:{JOBS:'setup-jobs'},bindings:{ADMIN_SECRET:'test-admin',DESKTOP_SECRET:'test-desktop',WEBHOOK_SECRET:'test-webhook',TELEGRAM_TOKEN:'test-token',CREDENTIAL_KEY:btoa(String.fromCharCode(...new Uint8Array(32))),AI:'available'}}));
 try{
  const DB=await mf.getD1Database('DB');for(const statement of (await readFile(new URL('../schema.sql',import.meta.url),'utf8')).split(';'))if(statement.trim())await DB.prepare(statement).run();
  const post=(path,payload,authenticated=true)=>mf.dispatchFetch('https://test'+path,{method:'POST',headers:{'Content-Type':'application/json',...(authenticated?{Authorization:'Bearer test-admin'}:{})},body:JSON.stringify(payload)});
  const config={user_id:7,account:'connections',provider_only:true,web:true};
  assert.equal((await post('/admin/bootstrap',{config})).status,200);
  const status=await (await mf.dispatchFetch('https://test/admin/status',{headers:{Authorization:'Bearer test-admin'}})).json();assert.equal(status.cloud_ready,true);
  assert.equal((await DB.prepare('SELECT COUNT(*) n FROM credentials').first()).n,0);
  const before=await scopedConfig({DB},config,{chat:{id:7,type:'private'},from:{id:7}});assert.equal(before.block_generation,true);
  assert.equal((await post('/admin/connection',{action:'owner_provider',provider:'workers_ai',model:'@cf/meta/llama-4-scout-17b-16e-instruct'},false)).status,401);
  assert.equal((await post('/admin/connection',{action:'owner_provider',provider:'workers_ai',model:'@cf/meta/llama-4-scout-17b-16e-instruct'})).status,200);
  const after=await scopedConfig({DB},config,{chat:{id:7,type:'private'},from:{id:7}});assert.equal(after.connection.provider,'workers_ai');assert.equal(after.block_generation,false);
  const owner=await DB.prepare('SELECT * FROM user_connections WHERE user_id=7').first();assert.equal(owner.user_id,7);
  assert.equal((await post('/admin/connection',{action:'owner_provider',provider:'local',model:'qwen3.5:27b-fast',password:'long-test-password'})).status,200);
  assert.equal((await scopedConfig({DB},config,{chat:{id:7,type:'private'},from:{id:7}})).connection.provider,'local');
  assert.equal((await post('/admin/connection',{action:'owner_provider',provider:'chatgpt'})).status,409);
  assert.equal((await post('/admin/setup',{user_id:7,group_id:-10},false)).status,401);
  assert.equal((await post('/admin/setup',{user_id:0,group_id:-10})).status,400);
  assert.equal((await post('/admin/setup',{user_id:7,group_id:-10})).status,200);
  assert.equal(JSON.parse((await DB.prepare("SELECT value FROM settings WHERE key='group_id'").first()).value),-10);
  assert.equal((await post('/admin/connection',{action:'owner_provider',provider:'chatgpt',credentials:{client_id:'test-issued',refresh_token:'test-refresh'},model:'test-model'})).status,200);
  assert.equal(JSON.parse((await DB.prepare("SELECT value FROM settings WHERE key='provider_only'").first()).value),false);
 }finally{await mf.dispose();}
});
