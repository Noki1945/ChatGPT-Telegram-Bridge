import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {COMMON_POLICY} from '../src/policy.mjs';
import {providerInstructions,instructions} from '../src/core.mjs';
import {wantsSearch} from '../src/provider_capabilities.mjs';
test('all provider instructions keep the shared policy and editable owner rules',async()=>{
 const source=await readFile(new URL('../../bridge/policy.py',import.meta.url),'utf8');assert.equal(source.match(/COMMON_POLICY = """([\s\S]*?)"""/)[1],COMMON_POLICY);
 for(const provider of ['shared','local','workers_ai','openai','groq','deepseek']){
  const c={connection:{provider},global_prompt:'OWNER_RULE_TEST',web:true};const text=providerInstructions(c,{model:'test',watch:true});assert(text.includes(COMMON_POLICY));assert(text.includes('OWNER_RULE_TEST'));
 }
 assert(instructions({global_prompt:'OWNER_RULE_TEST'},{watch:true}).includes(COMMON_POLICY));
 for(const text of ['Проверь достоверность этой информации','Сколько стоит сейчас видеокарта?','Расписание поездов на завтра','Какая последняя версия Python?','найди официальный источник'])assert(wantsSearch([{content:text}]),text);
 for(const text of ['Сколько будет 2+2?','Реши x²-5x+6=0','Переформатируй предыдущий ответ'])assert(!wantsSearch([{content:text}]),text);
});
