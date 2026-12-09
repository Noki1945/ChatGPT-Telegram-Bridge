import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {capabilities,chatMessages,wantsSearch,FREE_MODELS} from '../src/provider_capabilities.mjs';
import {connectionEndpoint} from '../src/connections.mjs';
test('model capabilities, image conversion and bounded document conversion',async()=>{
 assert(capabilities('groq','qwen/qwen3.8-27b').vision);
 assert(capabilities('groq','openai/gpt-oss-20b').web);
 assert(!capabilities('groq','openai/gpt-oss-20b').vision);
 assert(!capabilities('workers_ai',FREE_MODELS[0].slug).web);
 const photo=[{role:'user',content:[{type:'input_text',text:'What is this?'},{type:'input_image',image_url:'data:image/png;base64,YQ=='}]}];
 await assert.rejects(chatMessages({},photo,{vision:false},'instruction'),/does not support images/);
 const converted=await chatMessages({},photo,{vision:true},'instruction');assert.equal(converted[1].content[1].image_url.url,photo[0].content[1].image_url);
 const file=[{role:'user',content:[{type:'input_file',filename:'document.pdf',file_data:'data:application/pdf;base64,YQ=='}]}];
 const env={AI:{toMarkdown:async files=>{assert.equal(files[0].name,'document.pdf');return [{format:'markdown',data:'table | value'}];}}};
 assert.match((await chatMessages(env,file,{},'instruction'))[1].content,/table \| value/);
 await assert.rejects(chatMessages({},file,{},'instruction'),/unavailable/);
 assert(wantsSearch([{content:'Найди последние новости'}]));assert(!wantsSearch([{content:'Сколько будет 2+2?'}]));
});
test('connection form script parses and contains capability controls without secrets',async()=>{
 const r=await connectionEndpoint(new Request('https://test/connect'),{},{}),html=await r.text();
 const scripts=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];assert.equal(scripts.length,1);new vm.Script(scripts[0][1]);
 assert(!html.includes('__FREE_MODELS__'));assert(html.includes('web.disabled'));assert(html.includes('init_data'));
});
test('Mini App renders and submits without the remote Telegram SDK, for both launch fragment formats',async()=>{
 const html=await(await connectionEndpoint(new Request('https://test/connect'),{},{})).text(),code=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
 assert(html.includes('async src="/connect/telegram-sdk.js"'));
 class Element{
  constructor(value=''){this.value=value;this.options=[];this.dataset={};this.style={};this.hidden=false;}
  get selectedOptions(){return this.options.filter(x=>x.value===this.value).slice(0,1);}
  append(...nodes){this.nodes=nodes;}
  before(){}
  addEventListener(){}
  replaceChildren(...nodes){this.options=nodes;this.value=nodes[0]?.value||'';}
 }
 for(const [separator,provider] of [['&','workers_ai'],['?','workers_ai'],['&','shared'],['&','local']]){
  const nodes=Object.fromEntries(['title','intro','details','providerlabel','provider','keylabel','key','passlabel','password','check','modellabel','model','save','result'].map(id=>[id,new Element()]));
  nodes.provider.options=['workers_ai','shared','openai','local'].map(value=>new Element(value));nodes.provider.value='openai';
  let ready=0,posted;
  const window={addEventListener(){},TelegramWebviewProxy:{postEvent(name){assert.equal(name,'web_app_ready');ready++;}}};
  const context={document:{getElementById:id=>nodes[id],createElement:()=>new Element(),createTextNode:text=>text},window,
   location:{hash:'#session='+'a'.repeat(43)+separator+'tgWebAppData='+encodeURIComponent('signed-test-data'),search:'?provider='+provider,pathname:'/connect'},URLSearchParams,setTimeout,
   fetch:async(url,request)=>{posted=JSON.parse(request.body);assert.equal(url,'/connect/apply');assert.equal(request.headers.Authorization,'Bearer '+'a'.repeat(43));return Response.json({ok:true,provider:'shared'});}};
  // Register dynamic controls exactly as a DOM does when their IDs are assigned.
  context.document.createElement=()=>new Proxy(new Element(),{set(target,key,value){target[key]=value;if(key==='id')nodes[value]=target;return true;}});
  vm.runInNewContext(code,context);
  assert.equal(nodes.provider.value,provider);assert(ready>0);
  if(provider==='shared'){
   assert.equal(nodes.providerlabel.hidden,true);assert.equal(nodes.passlabel.hidden,false);
   assert.equal(nodes.keylabel.hidden,true);assert.equal(nodes.web.checked,true);assert.equal(nodes.result.textContent,'');
   nodes.web.checked=false;nodes.web.onchange();nodes.model.onchange();assert.equal(nodes.web.checked,false);
  }else if(provider==='local'){
   assert.equal(nodes.localfamily.options.length,3);assert.equal(nodes.localfamily.value,'Qwen 27B');
   assert.equal(nodes.model.value,'qwen3.5:27b-fast');assert.equal(nodes.localmode.options.length,2);assert.equal(nodes.modellabel.hidden,true);
   nodes.localfamily.value='GPT-OSS 20B';nodes.localfamily.onchange();assert.equal(nodes.localmode.options.length,3);
   nodes.localmode.value='gpt-oss:20b-ocr-high';nodes.localmode.onchange();assert.equal(nodes.model.value,'gpt-oss:20b-ocr-high');
   nodes.localfamily.value='Qwen 27B';nodes.localfamily.onchange();assert.equal(nodes.localmode.options.length,2);
   assert.equal(nodes.model.value,'qwen3.5:27b-fast');assert.equal(nodes.web.checked,true);
  }else{assert.equal(nodes.model.options.length,2);assert.match(nodes.result.textContent,/Выберите подключение/);assert.equal(nodes.web.checked,false);}
  nodes.provider.value='shared';nodes.provider.onchange();assert.equal(nodes.passlabel.hidden,false);nodes.password.value='test-password';
  await nodes.save.onclick();assert.equal(posted.init_data,'signed-test-data');assert.equal(posted.password,'test-password');assert.match(nodes.result.textContent,/Подключено/);
  assert.equal(posted.provider,'shared');assert.equal(posted.web,true);
 }
});
