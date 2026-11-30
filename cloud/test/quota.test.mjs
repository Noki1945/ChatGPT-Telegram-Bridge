import test from 'node:test';
import assert from 'node:assert/strict';
import {dayKey,messageLimit,validQuota} from '../src/quota.mjs';
test('Moscow daily rollover and automatic newcomers with owner exemption',()=>{
  assert.equal(dayKey(Date.parse('2026-11-29T20:59:59Z')),'2026-11-29');
  assert.equal(dayKey(Date.parse('2026-11-29T21:00:00Z')),'2026-11-30');
  const c={user_id:1,daily_messages:20,unlimited_users:[2]};
  assert.equal(messageLimit(c,1),null);assert.equal(messageLimit(c,2),null);
  for(let user=3;user<30;user++)assert.equal(messageLimit(c,user),20);
  assert.equal(messageLimit({user_id:1},99),20);
  assert(validQuota(c));assert(!validQuota({...c,daily_messages:0}));
});
