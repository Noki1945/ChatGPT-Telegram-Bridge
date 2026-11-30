import test from 'node:test';
import assert from 'node:assert/strict';
import {formatAnswer,sourcesRequested} from '../src/answer_style.mjs';
test('ordinary calculations do not acquire source URLs',()=>{
 const text='N = 8,53·10²⁸. ([misis.ru](https://misis.ru/file.pdf?utm_source=openai))\n\nИсточники:\nhttps://example.org/ref';
 const out=formatAnswer(text,'Реши задачу');assert(out.includes('8,53'));assert(!out.includes('http'));assert(!out.includes('misis.ru'));assert(!out.includes('Источники:'));
 const escaped=formatAnswer(String.raw`N = 8,53. ([misis.ru]\(https\://misis.ru/file.pdf?utm_source=openai))`,'Реши задачу');assert(!escaped.includes('http'));assert(!escaped.includes('misis.ru'));
});
test('explicit source requests keep links; code examples are preserved',()=>{
 assert(sourcesRequested('Дай ссылку на источник'));assert(!sourcesRequested('Ответь без ссылок'));
 assert(!sourcesRequested('Мне не нужны ссылки'));assert(!sourcesRequested('Перестань добавлять ссылки'));
 assert.equal(formatAnswer('Источник: https://example.org','Покажи источники'),'Источник: https://example.org');
 assert.equal(formatAnswer('```python\nurl = "https://example.org"\n```','Напиши код'),'```python\nurl = "https://example.org"\n```');
});
