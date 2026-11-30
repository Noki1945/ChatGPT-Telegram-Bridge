import test from 'node:test';
import assert from 'node:assert/strict';
import {EDUCATION_SITES,EDUCATION_PROMPT,schoolQuery,searchTool} from '../src/education.mjs';
test('ten educational sources, mandatory numbered exercise detection and scoped search',()=>{
 assert.equal(EDUCATION_SITES.length,10);assert.equal(new Set(EDUCATION_SITES.map(x=>x[1])).size,10);
 for(const [,host,url] of EDUCATION_SITES)assert(new URL(url).hostname===host||new URL(url).hostname.endsWith('.'+host));
 for(const text of ['12345','№12345','номер 27','ЕГЭ по информатике 123'])assert(schoolQuery(text));
 assert(!schoolQuery('Привет'));assert(!schoolQuery('Сколько будет 2 плюс 2?'));
 assert.equal(searchTool('12345').filters.allowed_domains.length,10);assert.equal(searchTool('Новости').filters,undefined);
 assert.equal(searchTool('ЕГЭ информатика, поищи на других сайтах').filters,undefined);
 assert.equal(searchTool('ЕГЭ информатика: проверь https://example.org/problem').filters,undefined);
 assert.match(EDUCATION_PROMPT,/недоступные сайты/);assert.match(EDUCATION_PROMPT,/не выдумывай/);
});
