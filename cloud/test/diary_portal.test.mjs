import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {DIARY_PORTAL} from '../src/diary_portal.mjs';
test('diary portal inline script parses and keeps sensitive data out of browser storage',()=>{
 const scripts=[...DIARY_PORTAL.matchAll(/<script>([\s\S]*?)<\/script>/g)];assert.equal(scripts.length,1);new vm.Script(scripts[0][1]);
 assert(DIARY_PORTAL.includes('X-Form-Proof'));assert(DIARY_PORTAL.includes('type="password"'));assert(DIARY_PORTAL.includes('consent'));
 assert(!/localStorage|sessionStorage|innerHTML|document\.write/.test(scripts[0][1]));
 assert(DIARY_PORTAL.includes('DELETE_MY_DIARY'));
});
