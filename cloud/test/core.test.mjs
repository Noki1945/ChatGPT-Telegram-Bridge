import test from 'node:test';
import assert from 'node:assert/strict';
import {allowed,command,split,normalize,effort,context,encrypt,decrypt,cite} from '../src/core.mjs';
test('group and private chat authorization remain scoped',()=>{
 const c={user_id:7,group_id:-10,group_all:true};
 assert(allowed({from:{id:8},chat:{id:-10,type:'supergroup'}},c));
 assert(!allowed({from:{id:8},chat:{id:8,type:'private'}},c));
 assert(!allowed({from:{id:8},chat:{id:-11,type:'group'}},c));
 assert(!allowed({from:{id:8,is_bot:true},chat:{id:-10,type:'group'}},c));
 assert(!allowed({from:{id:7},sender_chat:{id:-10},chat:{id:-10,type:'group'}},c));
});
test('named dialogue and numeric commands',()=>{
 assert.deepEqual(command('/Поездка | вопрос'),['title',['Поездка','вопрос']]);
 assert.deepEqual(command('/0 test'),['0','test']);
 assert.deepEqual(command('/t low'),['t','low']);
 assert.equal(normalize(' МОЙ   Проект '),'мой проект');assert.equal(command('ordinary'),null);
});
test('UTF16 split, supported effort, context, citations',()=>{
 const s='🙂я'.repeat(5000);const parts=split(s);assert.equal(parts.join(''),s);assert(parts.every(p=>p.length<=3900));
 assert.equal(effort({supported_reasoning_levels:[{effort:'low'}]}),'low');
 assert.equal(effort({}),'');
 const h=[{role:'user',content:'old'.repeat(200)},{role:'assistant',content:'reply'},{role:'user',content:'new'}];
 assert.deepEqual(context(h,100),h.slice(-1));
 assert.equal(cite('Fact [1]',[{type:'url_citation',url:'https://example.org',start_index:5,end_index:8}]),'Fact  (https://example.org)');
});
test('encrypted rotating credentials are authenticated, not plaintext',async()=>{
 const key=btoa(String.fromCharCode(...new Uint8Array(32)));
 const record={access_token:'test-access',refresh_token:'test-refresh'};
 const protectedValue=await encrypt(record,key);assert(!protectedValue.includes('test-refresh'));
 assert.deepEqual(await decrypt(protectedValue,key),record);
 await assert.rejects(decrypt(protectedValue,btoa(String.fromCharCode(...new Uint8Array(32).fill(1)))));
});
