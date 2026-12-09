import test from 'node:test';
import assert from 'node:assert/strict';
import {boundedJSON,rateLimit} from '../src/security.mjs';
test('body limits enforce streamed bytes even without Content-Length, invalid JSON and types',async()=>{
 const make=body=>new Request('https://test',{method:'POST',headers:{'Content-Type':'application/json'},body});
 assert.deepEqual(await boundedJSON(make('{"ok":true}'),20),{ok:true});
 await assert.rejects(boundedJSON(make('"'+'я'.repeat(30)+'"'),40),e=>e.status===413);
 await assert.rejects(boundedJSON(make('[]')),e=>e.status===400);
 await assert.rejects(boundedJSON(make('{bad')),e=>e.status===400);
 await assert.rejects(boundedJSON(new Request('https://test',{method:'POST',body:'{}'})),e=>e.status===415);
});
test('edge rate limits reject bursts and failure is closed; local fallback is bounded',async()=>{
 let calls=0;const env={PUBLIC_LIMITER:{limit:async()=>({success:++calls<=2})}};
 await rateLimit(env,'ip');await rateLimit(env,'ip');await assert.rejects(rateLimit(env,'ip'),e=>e.status===429);
 await assert.rejects(rateLimit({PUBLIC_LIMITER:{limit:async()=>{throw Error('edge unavailable');}}},'ip'),e=>e.status===503);
 await rateLimit({},'unique-test',{limit:1});await assert.rejects(rateLimit({},'unique-test',{limit:1}),e=>e.status===429);
});
