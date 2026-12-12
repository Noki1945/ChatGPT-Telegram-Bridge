import {encrypt,decrypt,b64} from './core.mjs';
import {FREE_MODELS,capabilities,chatMessages,wantsSearch,responseText} from './provider_capabilities.mjs';
import {schoolQuery,searchTool} from './education.mjs';
import {boundedJSON as requestJSON,RequestError,rateLimit} from './security.mjs';
export const PROVIDERS={openai:'https://api.openai.com/v1',deepseek:'https://api.deepseek.com',groq:'https://api.groq.com/openai/v1',openrouter:'https://openrouter.ai/api/v1'};
export const FREE_MODEL=FREE_MODELS[0].slug;
export const SLOW_LOCAL='gpt-oss:20b-ocr';
export const isSlowLocal=model=>['qwen3.5:9b',SLOW_LOCAL,SLOW_LOCAL+'-medium',SLOW_LOCAL+'-high','qwen3.5:27b-fast','qwen3.5:9b-thinking','qwen3:14b-fast','qwen3:14b-thinking','qwen3.5:27b-thinking'].includes(model);
export const LOCAL_MODELS=[
 ['qwen3.5:9b-text','Быстрый текст — Qwen 9B','Qwen 9B','Без рассуждения, текст'],
 ['qwen3.5:9b-fast','Быстрое фото — Qwen 9B','Qwen 9B','Без рассуждения, фото'],
 [SLOW_LOCAL,'GPT-OSS 20B — низкое усилие','GPT-OSS 20B','Низкое усилие'],
 [SLOW_LOCAL+'-medium','GPT-OSS 20B — среднее усилие','GPT-OSS 20B','Среднее усилие'],
 [SLOW_LOCAL+'-high','GPT-OSS 20B — высокое усилие','GPT-OSS 20B','Высокое усилие'],
 ['qwen3.5:27b-fast','Qwen 27B — без рассуждения · основная','Qwen 27B','Без рассуждения'],
 ['qwen3.5:27b-thinking','Qwen 27B — с рассуждением','Qwen 27B','С рассуждением'],
 ['qwen3.5:9b-thinking','Qwen 9B — с рассуждением','Qwen 9B','С рассуждением']
].map(([slug,display_name,family,mode],i)=>({slug,display_name,family,mode,capabilities:{text:true,vision:i!==0&&slug!=='qwen3:4b-instruct',web:true,files:true},supported_reasoning_levels:slug.startsWith('gpt-oss')?['low','medium','high']:['low'],default_reasoning_level:slug.endsWith('-high')?'high':slug.endsWith('-medium')?'medium':'low'}));
export const LOCAL_MODEL=LOCAL_MODELS.find(m=>m.slug==='qwen3.5:27b-fast');
const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args),now=()=>Math.floor(Date.now()/1000),enc=new TextEncoder();
const hex=bytes=>Array.from(new Uint8Array(bytes),x=>x.toString(16).padStart(2,'0')).join('');
const hash=async text=>hex(await crypto.subtle.digest('SHA-256',enc.encode(text)));
async function hmac(key,text){const k=await crypto.subtle.importKey('raw',typeof key==='string'?enc.encode(key):key,{name:'HMAC',hash:'SHA-256'},false,['sign']);return new Uint8Array(await crypto.subtle.sign('HMAC',k,enc.encode(text)));}
const equal=(a,b)=>{if(typeof a!=='string'||typeof b!=='string'||a.length!==b.length)return false;let d=0;for(let i=0;i<a.length;i++)d|=a.charCodeAt(i)^b.charCodeAt(i);return !d;};
export async function telegramIdentity(data,token){
 const p=new URLSearchParams(data),signature=p.get('hash');if(!signature||new Set(p.keys()).size!==[...p.keys()].length)return null;
 const date=Number(p.get('auth_date'));if(!Number.isFinite(date)||now()-date>600||date>now()+60)return null;
 p.delete('hash');const text=[...p.entries()].sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>k+'='+v).join('\n');
 if(!equal(signature,hex(await hmac(await hmac('WebAppData',token),text))))return null;
 try{const user=JSON.parse(p.get('user'));return Number.isSafeInteger(user.id)&&user.id>0?user.id:null;}catch{return null;}
}
export async function connection(env,user){return q(env,'SELECT * FROM user_connections WHERE user_id=?',user).first();}
export async function member(env,user,c){return user===c.user_id||!!await connection(env,user)||!!await q(env,'SELECT 1 FROM diary_connections WHERE user_id=?',user).first()||!!(c.group_id&&await q(env,'SELECT 1 FROM users WHERE chat=? AND user_id=?',c.group_id,user).first());}
export async function scopedConfig(env,c,m){
 if(!m?.from?.id||!m.chat||m.from.is_bot||m.sender_chat)return null;
 const user=m.from.id;
 const setup=/^\/(?:start|account|settings|providers|chatgpt|apikey|free|endpoint|diary|diarylogin|gm|g[1-7]?|ga|gc|gu|gh|gn|gs)(?:@\w+)?\s*$/.test(m.text||'');
 if(m.chat.type==='private'&&(m.chat.id!==user||(!setup&&!await member(env,user,c))))return null;
 const own=await connection(env,user);
 const protectedAccess=!!(await q(env,"SELECT 1 FROM settings WHERE key='shared_access'").first());
 let live=own?.provider==='deepseek_web'?null:own;
 if(['shared','local'].includes(own?.provider)){
  const policy=JSON.parse((await q(env,'SELECT value FROM settings WHERE key=?',own.provider==='local'?'local_access':'shared_access').first())?.value||'null');
  if(!policy||own.grant_epoch!==policy.epoch)live=null;
 }
 const isOwner=user===c.user_id;
 if(own?.provider==='default'&&isOwner)live=null;
 return {...c,request_user:user,connection:live,web:live?!!JSON.parse(live.options||'{}').web:c.web,model:live&&live.provider!=='shared'?live.model:c.model,account:live?'user:'+user+':'+(live.provider==='local'?'local':live.provider==='shared'||live.provider==='default'?'chatgpt':'api:'+live.provider):isOwner||(!protectedAccess&&m.chat.type!=='private')?'user:'+user+':chatgpt':'unconnected:'+user,block_generation:(c.provider_only&&!live)||(!isOwner&&!live&&(protectedAccess||m.chat.type==='private'||own?.provider==='deepseek_web'))};
}
export async function issueSession(env,user,channel='telegram'){
 const token=b64(crypto.getRandomValues(new Uint8Array(32))).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
 await q(env,'DELETE FROM connection_sessions WHERE expires<?',now()).run();
 await q(env,'INSERT INTO connection_sessions VALUES(?,?,?,?,0)',await hash(token),user,channel,now()+600).run();return token;
}
export async function formProof(env,token){return b64(await hmac(env.CREDENTIAL_KEY,'diary-form:'+token)).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');}
export async function formSession(request,env,{channels=null,requireProof=false}={}){
 const url=new URL(request.url);
 if(request.method!=='POST'||request.headers.get('Origin')!==url.origin)throw new RequestError(403,'Откройте форму из бота.');
 const token=request.headers.get('Authorization')?.replace(/^Bearer /,'');
 if(!/^[A-Za-z0-9_-]{43}$/.test(token||''))throw new RequestError(401,'Ссылка истекла. Откройте форму заново.');
 if(requireProof&&!equal(request.headers.get('X-Form-Proof')||'',await formProof(env,token)))throw new RequestError(401,'Откройте дневник из бота.');
 const p=await requestJSON(request,20000),digest=await hash(token),session=await q(env,'SELECT * FROM connection_sessions WHERE token_hash=?',digest).first();
 if(!session||session.used||session.expires<now()||(channels&&!channels.includes(session.channel)))throw new RequestError(401,'Ссылка истекла. Откройте форму заново.');
 if(session.channel.startsWith('telegram')&&await telegramIdentity(p.init_data||'',env.TELEGRAM_TOKEN)!==session.user_id)throw new RequestError(403,'Откройте форму внутри Telegram.');
 await rateLimit(env,'form-user:'+session.user_id,{binding:'FORM_LIMITER',limit:30});
 return {p,session,digest};
}
export async function sharedPassword(env,password,key='shared_access'){
 if(typeof password!=='string'||(password!=='1234'&&password.length<12)||password.length>256)throw Error('Use 12 to 256 characters (1234 is allowed for temporary tests)');
 const salt=crypto.randomUUID(),policy={salt,epoch:crypto.randomUUID(),hash:hex(await hmac(env.CREDENTIAL_KEY,salt+':'+password))};
 if(!['shared_access','local_access'].includes(key))throw Error('Invalid access policy');
 await q(env,'INSERT OR REPLACE INTO settings VALUES(?,?)',key,JSON.stringify(policy)).run();return true;
}
async function verifyPassword(env,user,password,key='shared_access'){
 const attempt=await q(env,'SELECT * FROM connection_attempts WHERE user_id=?',user).first();
 if(attempt&&attempt.reset>now()&&attempt.count>=5)throw Error('Too many attempts; retry in one hour');
 await q(env,'INSERT INTO connection_attempts VALUES(?,1,?) ON CONFLICT(user_id) DO UPDATE SET count=CASE WHEN reset<? THEN 1 ELSE count+1 END,reset=CASE WHEN reset<? THEN excluded.reset ELSE reset END',user,now()+3600,now(),now()).run();
 const policy=JSON.parse((await q(env,'SELECT value FROM settings WHERE key=?',key).first())?.value||'null');
 if(!policy||typeof password!=='string'||password.length>256||!equal(policy.hash,hex(await hmac(env.CREDENTIAL_KEY,policy.salt+':'+password))))throw Error('Invalid bot access password');
 return policy.epoch;
}
export async function apiCatalog(provider,key){
 if(!PROVIDERS[provider]||typeof key!=='string'||key.length<8||key.length>4096||/[\r\n]/.test(key))throw Error('Invalid provider or API key');
 if(provider==='openrouter'){
  const check=await fetch(PROVIDERS[provider]+'/key',{headers:{Authorization:'Bearer '+key},redirect:'error',signal:AbortSignal.timeout(20000)});
  if(!check.ok)throw Error('API key check failed (HTTP '+check.status+')');await boundedJSON(check);
 }
 const r=await fetch(PROVIDERS[provider]+'/models',{headers:{Authorization:'Bearer '+key},redirect:'error',signal:AbortSignal.timeout(20000)});
 if(!r.ok)throw Error('API key check failed (HTTP '+r.status+')');
 const raw=await boundedJSON(r,2000000),models=(raw.data||[]).filter(m=>typeof m.id==='string'&&m.id.length<200).slice(0,500).map(m=>({slug:m.id,display_name:m.id,capabilities:capabilities(provider,m.id,m),free:provider==='openrouter'&&(m.id.endsWith(':free')||m.pricing?.prompt==='0'&&m.pricing?.completion==='0')}));
 if(provider==='openrouter'){
  if(!models.some(m=>m.slug==='openrouter/free'))models.unshift({slug:'openrouter/free',display_name:'Бесплатно: автоматический выбор модели',free:true,capabilities:{text:true,vision:false,web:false,files:true}});
  models.sort((a,b)=>Number(b.free)-Number(a.free));
 }
 if(!models.length)throw Error('Provider returned no models');return models;
}
export async function boundedJSON(response,limit=1000000){
 const reader=response.body.getReader();let size=0,parts=[];try{while(true){const {value,done}=await reader.read();if(done)break;size+=value.byteLength;if(size>limit)throw Error('Response too large');parts.push(value);}}finally{await reader.cancel().catch(()=>{});}
 const bytes=new Uint8Array(size);let offset=0;for(const part of parts){bytes.set(part,offset);offset+=part.length;}return JSON.parse(new TextDecoder().decode(bytes));
}
export async function apiInference(env,row,history,instruction,job,delegate,context={}){
 if(row.provider==='deepseek_web')throw Error('Web provider removed');
 if(row.provider==='local'){
  const selected=LOCAL_MODELS.find(m=>m.slug===row.model)||(['qwen3:4b-instruct','qwen3.5:9b'].includes(row.model)?{capabilities:{text:true,vision:row.model==='qwen3.5:9b',web:true,files:true}}:null);
  if(!selected)throw Error('Local model is not configured');
  const web=JSON.parse(row.options||'{}').web!==false;
  const recent=history.map((m,i)=>i===history.length-1||typeof m.content==='string'?m:{...m,content:m.content.map(p=>['input_image','input_image_ref'].includes(p.type)?{type:'input_text',text:'[Фото в предыдущем сообщении]'}:p)});
  const messages=await chatMessages(env,recent,{...selected.capabilities,web,local_refs:isSlowLocal(row.model)},instruction);
  const content=messages.at(-1)?.content;
  const text=typeof content==='string'?content:content.filter(p=>p.type==='text').map(p=>p.text).join('\n');
  const spec={kind:'local',model:row.model,effort:context.effort||selected.default_reasoning_level||'low',messages,dialog_scope:context.dialog_id?String(row.user_id)+':'+context.dialog_id:null,
   search_required:web&&(wantsSearch(history)||schoolQuery(text)),search_domains:searchTool(text).filters?.allowed_domains||[]};
  const result=delegate?await delegate(spec,job):null;
  if(!result)throw Error('Local model requires desktop');return result;
 }
 const metadata=JSON.parse(row.catalog||'[]').find(m=>m.slug===row.model),cap=metadata?.capabilities||capabilities(row.provider,row.model),web=!!JSON.parse(row.options||'{}').web;
 const search=web&&wantsSearch(history);
 if(search&&!cap.web)throw Error('Selected model does not support web search');
 const messages=await chatMessages(env,history,{...cap,web:web&&cap.web},instruction);
 if(row.provider==='workers_ai'){
  if(!env.AI||!FREE_MODELS.some(m=>m.slug===row.model))throw Error('Free model is not configured');const start=Date.now(),out=await env.AI.run(row.model,{messages,...(row.model.includes('qwen3.8')?{max_completion_tokens:512,reasoning_effort:'low'}:{max_tokens:512})});
  const answer=out.response||out.choices?.[0]?.message?.content;
  if(typeof answer!=='string'||!answer.trim())throw Error('Free model unavailable');return {text:answer,usage:out.usage,executor:'cloud-free',timing:{inference_ms:Date.now()-start}};
 }
 const credential=await decrypt(row.secret,env.CREDENTIAL_KEY);if(credential.user_id!==row.user_id)throw Error('Connection owner mismatch');
 const format=row.provider==='openai'?'responses':'chat',body=format==='responses'?{model:row.model,store:false,stream:false,max_output_tokens:1024,input:messages.map(m=>({role:m.role,content:typeof m.content==='string'?m.content:m.content.map(p=>p.type==='text'?{type:'input_text',text:p.text}:{type:'input_image',image_url:p.image_url.url})}))}:{model:row.model,messages,stream:false,...(row.provider==='groq'?{max_completion_tokens:1024}:{max_tokens:1024})};
 if(web&&cap.web){body.tools=[{type:row.provider==='openai'?'web_search':'browser_search'}];body.tool_choice=search?'required':'auto';}
 const spec={kind:'api',format,provider:row.provider,api_key:credential.key,body};
 if(delegate){const result=await delegate(spec,job);if(result)return result;}
 const start=Date.now(),r=await fetch(PROVIDERS[row.provider]+(format==='responses'?'/responses':'/chat/completions'),{method:'POST',headers:{Authorization:'Bearer '+credential.key,'Content-Type':'application/json'},redirect:'error',body:JSON.stringify(body),signal:AbortSignal.timeout(120000)});
 if(!r.ok)throw Error('Model API HTTP '+r.status);const out=await boundedJSON(r),text=format==='responses'?responseText(out):out.choices?.[0]?.message?.content;
 const webUsed=format==='responses'?out.output?.some(x=>x.type==='web_search_call'):search&&!!body.tools;
 if(search&&!webUsed)throw Error('Web search was not confirmed');
 if(typeof text!=='string'||!text.trim())throw Error('Model returned no text');return {text,usage:out.usage,web_used:!!webUsed,executor:'cloud-api',timing:{inference_ms:Date.now()-start}};
}
export async function connectionMenu(env,m,c,origin,kind='account'){
 const token=await issueSession(env,m.from.id);
 const link=(provider,advanced=false)=>({url:origin+'/connect?provider='+provider+(advanced?'&advanced=1':'')+'#session='+token});
 if(['start','account','chatgpt'].includes(kind)){
  if(c.provider_only&&!c.connection)return {text:'Выберите подключение нейросети.',reply_markup:{inline_keyboard:[[{text:'Подключить нейросеть',callback_data:'ui:providers'}]]}};
 const connected=!c.block_generation&&(!!c.connection||m.from.id===c.user_id);
  return {text:connected?'Можно отправить вопрос.':'ChatGPT\nДля доступа введите пароль.',reply_markup:{inline_keyboard:[
   ...(connected?[[...(c.connection?.provider==='local'?[{text:'Мой чат',callback_data:'ui:chats'},{text:'Очистить',callback_data:'ui:reset'}]:[{text:'Новый чат',callback_data:'ui:new'},{text:'Мои чаты',callback_data:'ui:chats'}])]]:[[{text:'Ввести пароль',web_app:link('shared')}]]),
   ...(c.connection?.provider==='local'?[[{text:'Загрузить модель в память ПК',callback_data:'ui:warm'}]]:[]),
   [{text:'Настройки',callback_data:'ui:settings'}]]}};
 }
 return {text:'Подключение',reply_markup:{inline_keyboard:[
  [{text:'ChatGPT',web_app:link('shared',true)}],
  [{text:'Свой API-ключ',web_app:link('openai',true)}],
  [{text:'Бесплатные модели',web_app:link('workers_ai',true)}],[{text:'Модели на компьютере',web_app:link('local',true)}],
  [{text:'Назад',callback_data:'ui:settings'}]]}};
}
const headers={'Content-Type':'application/json','Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'};
const json=(body,status=200)=>new Response(JSON.stringify(body),{status,headers});
export async function connectionEndpoint(request,env,c){
 const url=new URL(request.url);
 if(url.pathname==='/connect/telegram-sdk.js'&&request.method==='GET'){
  try{
   const sdk=await fetch('https://telegram.org/js/telegram-web-app.js',{signal:AbortSignal.timeout(5000),cf:{cacheEverything:true,cacheTtl:3600}});
   if(!sdk.ok)return new Response('',{status:502});
   return new Response(sdk.body,{headers:{'Content-Type':'application/javascript; charset=utf-8','Cache-Control':'public, max-age=3600','X-Content-Type-Options':'nosniff'}});
  }catch{return new Response('',{status:502});}
 }
 if(url.pathname==='/connect'&&request.method==='GET')return new Response(PORTAL.replace("__LOCAL_MODELS__",JSON.stringify(LOCAL_MODELS)).replace("__FREE_MODELS__",JSON.stringify(FREE_MODELS.map(m=>({...m,capabilities:capabilities("workers_ai",m.slug)})))),{headers:{...headers,'Content-Type':'text/html; charset=utf-8','Content-Security-Policy':"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'"}});
 if(url.pathname==='/admin/connection'&&request.method==='POST'){
  if(request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET||!env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
  const p=await request.json();
  if(p.action==='owner_provider'){
   if(typeof c==='function')c=await c();
   if(!Number.isSafeInteger(c.user_id)||c.user_id<=0)return json({error:'Owner is not configured'},409);
   let provider=p.provider,model=p.model||'',catalog=[],secret='',epoch=null;
   if(provider==='chatgpt'){
    if(p.credentials){
     const record=p.credentials;
     if(!record.refresh_token||!record.client_id||record.client_id==='dynamic_agent_client')return json({error:'Invalid ChatGPT credentials'},400);
     await q(env,'INSERT OR REPLACE INTO credentials VALUES(1,?)',await encrypt(record,env.CREDENTIAL_KEY)).run();
     await q(env,"INSERT OR REPLACE INTO settings VALUES('provider_only','false')").run();
     if(typeof p.model==='string'&&p.model)await q(env,"INSERT OR REPLACE INTO settings VALUES('model',?)",JSON.stringify(p.model)).run();
    }
    if(!await q(env,'SELECT id FROM credentials WHERE id=1').first())return json({error:'ChatGPT is not connected'},409);
    if(p.password)await sharedPassword(env,p.password);
    await q(env,'DELETE FROM user_connections WHERE user_id=?',c.user_id).run();
    return json({ok:true,provider:'chatgpt'});
   }
   if(provider==='local'){
    if(!LOCAL_MODELS.some(m=>m.slug===model))return json({error:'Unknown local model'},400);
    let policy=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='local_access'").first())?.value||'null');
    if(p.password){await sharedPassword(env,p.password,'local_access');policy=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='local_access'").first()).value);}
    if(!policy)return json({error:'Set local access password'},400);
    epoch=policy.epoch;catalog=LOCAL_MODELS;
   }else if(provider==='workers_ai'){
    if(!env.AI||!FREE_MODELS.some(m=>m.slug===model))return json({error:'Unknown free model'},400);
    catalog=FREE_MODELS;
   }else{
    if(!Object.hasOwn(PROVIDERS,provider))return json({error:'Unknown provider'},400);
    catalog=await apiCatalog(provider,p.key);
    if(!catalog.some(m=>m.slug===model))return json({error:'Choose returned model'},400);
    secret=await encrypt({user_id:c.user_id,key:p.key},env.CREDENTIAL_KEY);
   }
   await q(env,'INSERT OR REPLACE INTO user_connections VALUES(?,?,?,?,?,?,?,?,?)',c.user_id,crypto.randomUUID(),provider,model,JSON.stringify(catalog),secret,epoch,now(),JSON.stringify({web:p.web!==false})).run();
   return json({ok:true,provider,model});
  }
  if(p.action==='status')return json({local_model:LOCAL_MODEL,shared_access_configured:!!(await q(env,"SELECT 1 FROM settings WHERE key='shared_access'").first()),free_binding:!!env.AI,free_models:FREE_MODELS});
  if(p.action==='test_free'){
   if(!env.AI)return json({error:'Free model unavailable'},503);
   const model=FREE_MODELS.some(m=>m.slug===p.model)?p.model:FREE_MODEL;
   const content=typeof p.image==='string'&&/^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(p.image)&&p.image.length<16000?[{type:'text',text:'Name the main color in this image. Reply briefly.'},{type:'image_url',image_url:{url:p.image}}]:'Reply with OK.';
   const result=await env.AI.run(model,{messages:[{role:'user',content}],...(model.includes('qwen3.8')?{max_completion_tokens:256,reasoning_effort:'low'}:{max_tokens:32})});
   const answer=result.response||result.choices?.[0]?.message?.content;
   return json({ok:typeof answer==='string'&&answer.trim().length>0,usage:result.usage||null,shape:Object.keys(result)});
  }
  if(p.action==='test_file'){
   if(!env.AI?.toMarkdown||typeof p.data!=='string'||p.data.length>16000)return json({ok:false},400);
   const bytes=Uint8Array.from(atob(p.data),x=>x.charCodeAt(0)),result=await env.AI.toMarkdown([{name:'test.pdf',blob:new Blob([bytes],{type:'application/pdf'})}]);
   return json({ok:!!result?.[0]?.data?.trim()});
  }
  if(p.action==='local_password'){await sharedPassword(env,p.password,'local_access');return json({ok:true});}
  if(p.action==='password'){await sharedPassword(env,p.password);return json({ok:true});}
  if(typeof c==='function')c=await c();
  return json({url:url.origin+'/connect?advanced=1&provider=shared#session='+await issueSession(env,c.user_id,'desktop')});
 }
 if(request.method!=='POST'||request.headers.get('Origin')!==url.origin||!request.headers.get('Content-Type')?.startsWith('application/json'))return json({error:'Forbidden'},403);
 let auth;try{auth=await formSession(request,env,{channels:['telegram','desktop']});}catch(e){return json({error:e.message},e.status||400);}
 const {p,session,digest}=auth;if(typeof c==='function')c=await c();
 try{
  if(url.pathname==='/connect/models')return json({models:await apiCatalog(p.provider,p.key)});
  if(url.pathname!=='/connect/apply')return json({error:'Not found'},404);
  if(p.provider==='off'){
   await env.DB.batch([q(env,'DELETE FROM user_connections WHERE user_id=? AND EXISTS(SELECT 1 FROM connection_sessions WHERE token_hash=? AND used=0 AND expires>=?)',session.user_id,digest,now()),q(env,'UPDATE connection_sessions SET used=1 WHERE token_hash=? AND used=0',digest)]);
   return json({ok:true,provider:session.user_id===c.user_id?'original_chatgpt':'disconnected',model:''});
  }
  let catalog=[],secret='',epoch=null,model=p.model||'',provider=p.provider;
  if(provider==='shared'){epoch=await verifyPassword(env,session.user_id,p.password);model=c.model||'';}
  else if(provider==='deepseek_web'){throw Error('Web provider removed');}
  else if(provider==='local'){
   const live=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='local_ai_ready'").first())?.value||'false');
   const last=Number(JSON.parse((await q(env,"SELECT value FROM settings WHERE key='desktop_last'").first())?.value||'0'));
   if(!live||Date.now()-last>=15000)throw Error('Local model requires desktop');
   epoch=await verifyPassword(env,session.user_id,p.password,'local_access');
   model=p.model||LOCAL_MODEL.slug;if(!LOCAL_MODELS.some(m=>m.slug===model))throw Error('Local model is not configured');catalog=LOCAL_MODELS;
  }
  else if(provider==='workers_ai'){if(!env.AI)throw Error('Free model is not configured');model=p.model||FREE_MODEL;if(!FREE_MODELS.some(m=>m.slug===model))throw Error('Choose a model returned by the provider');catalog=FREE_MODELS.map(m=>({...m,capabilities:capabilities(provider,m.slug)}));}
  else if(provider==='default'&&session.user_id===c.user_id){provider='default';}
  else{catalog=await apiCatalog(provider,p.key);if(!catalog.some(m=>m.slug===model))throw Error('Choose a model returned by the provider');secret=await encrypt({user_id:session.user_id,key:p.key},env.CREDENTIAL_KEY);}
  const id=crypto.randomUUID(),valid='EXISTS(SELECT 1 FROM connection_sessions WHERE token_hash=? AND used=0 AND expires>=?)';
  const changes=await env.DB.batch([q(env,`INSERT OR REPLACE INTO user_connections SELECT ?,?,?,?,?,?,?,?,? WHERE ${valid}`,session.user_id,id,provider,model,JSON.stringify(catalog),secret,epoch,now(),JSON.stringify({web:['shared','local'].includes(provider)?p.web!==false:!!p.web}),digest,now()),q(env,'UPDATE connection_sessions SET used=1 WHERE token_hash=? AND used=0',digest)]);
  if(!changes[0].meta.changes)return json({error:'Link already used'},409);
  if(provider==='local')await q(env,"UPDATE dialogs SET model=?,effort='low' WHERE account=?",model,'user:'+session.user_id+':local').run();
  return json({ok:true,provider,model});
 }catch(e){const safe=['Local model requires desktop','Local model is not configured','Web provider removed','DeepSeek Web requires desktop','Too many attempts; retry in one hour','Invalid bot access password','Invalid provider or API key','Free model is not configured','Choose a model returned by the provider','Provider returned no models'];return json({error:safe.includes(e.message)||/^API key check failed \(HTTP \d+\)$/.test(e.message)?e.message:'Connection failed; key was not logged'},400);}
}
const PORTAL=`<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Подключение модели</title><style>body{font:16px system-ui;background:#10151f;color:#e6edf8;max-width:540px;margin:auto;padding:24px}input,select,button{box-sizing:border-box;width:100%;padding:12px;margin:7px 0;border:1px solid #42536d;border-radius:9px;background:#1a2638;color:inherit}button{background:#315bb8}small{color:#b4c3da}#result{white-space:pre-wrap}body{padding:20px 16px 32px;background:#0d111a;line-height:1.5}h1{font-size:25px;margin:4px 0 14px}label{display:block;margin-top:14px;font-weight:600}input,select{min-height:48px;background:#172131;border-color:#344259;border-radius:12px;font-size:16px}button{min-height:48px;font-size:16px;font-weight:600;border:0;border-radius:12px}#save{background:#5279f5;margin-top:20px}button:disabled{opacity:.55}#intro,small,#caps{font-size:13px;color:#aebbd0}#result{padding:12px;border-radius:12px;background:#172131;font-size:14px}label[hidden],[hidden]{display:none!important}input:focus,select:focus{outline:2px solid #7899ff;outline-offset:2px}</style><script async src="/connect/telegram-sdk.js" onload="window.Telegram?.WebApp?.ready()"></script><h1 id="title">Подключение</h1><p id="intro">Ключ и пароль передаются по HTTPS вашему серверу бота, а не сообщением в Telegram.</p><label id="providerlabel">Подключение<select id="provider"><option value="openai">OpenAI API — отдельный от подписки тариф</option><option value="deepseek">DeepSeek API</option><option value="groq">Groq — есть бесплатный тариф, нужен свой ключ</option><option value="openrouter">OpenRouter — есть free-модели, нужен свой ключ</option><option value="shared">ChatGPT</option><option value="local">Модели на компьютере</option><option value="workers_ai">Бесплатная тестовая модель Cloudflare</option><option value="off">Отключить личное подключение</option><option value="default">Владельцу: вернуть исходный ChatGPT</option></select></label><label id="keylabel">API-ключ<input id="key" type="password" autocomplete="off"></label><label id="passlabel" hidden>Пароль доступа<input id="password" type="password" autocomplete="off"></label><button id="check">Проверить ключ и получить модели</button><label id="modellabel">Модель<select id="model"></select></label><small id="details">Фото поддерживаются только подходящей моделью. PDF и DOCX преобразуются в текст через Cloudflare; сканы могут читаться с ошибками. Таблицы отправляются текстом. Бесплатная модель имеет общую ограниченную квоту и может ошибаться. Выбор нового подключения создаёт отдельную историю. Доступ к чужим диалогам и дневнику не выдаётся.</small><button id="save">Подключить</button><p id="result" role="status">Загрузка формы… Если экран не обновился, заново откройте /account в боте.</p><noscript>Для этой формы нужен JavaScript.</noscript><script>
const $=id=>document.getElementById(id),rawHash=location.hash.slice(1),question=rawHash.indexOf('?'),ownHash=question<0?rawHash:rawHash.slice(0,question),launchParams=new URLSearchParams(question<0?rawHash:rawHash.slice(question+1)),token=new URLSearchParams(ownHash).get('session')||ownHash.split('&')[0],signedInit=launchParams.get('tgWebAppData')||new URLSearchParams(location.search).get('tgWebAppData')||'',selected=new URLSearchParams(location.search).get('provider')||'shared',basic=selected==='shared'&&new URLSearchParams(location.search).get('advanced')!=='1';
function showLoadError(){if($('result'))$('result').textContent='Не удалось загрузить форму. Закройте её и откройте /account заново.';}
window.addEventListener('error',showLoadError);window.addEventListener('unhandledrejection',showLoadError);
function ready(){try{if(window.Telegram?.WebApp)window.Telegram.WebApp.ready();else if(window.TelegramWebviewProxy)window.TelegramWebviewProxy.postEvent('web_app_ready',JSON.stringify(''));else if(window.external&&'notify' in window.external)window.external.notify(JSON.stringify({eventType:'web_app_ready',eventData:''}));else if(window.parent&&window.parent!==window)window.parent.postMessage(JSON.stringify({eventType:'web_app_ready',eventData:''}),'*');}catch{}}
ready();if([...$('provider').options].some(o=>o.value===selected))$('provider').value=selected;
if(basic){$('providerlabel').hidden=true;$('title').textContent='ChatGPT';$('intro').hidden=true;$('details').hidden=true;}

async function call(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({...body,init_data:signedInit||window.Telegram?.WebApp?.initData||''})});const out=await r.json();if(!r.ok)throw Error(out.error||'Ошибка подключения');return out;}
$('provider').onchange=()=>{const p=$('provider').value,api=['openai','deepseek','groq','openrouter'].includes(p);$('keylabel').hidden=$('check').hidden=$('modellabel').hidden=!api;$('passlabel').hidden=!['shared','local'].includes(p);$('model').replaceChildren();$('key').value=$('password').value='';};
$('check').onclick=async()=>{try{$('check').disabled=true;$('result').textContent='Проверка…';const out=await call('/connect/models',{provider:$('provider').value,key:$('key').value});const visible=out.models.filter(m=>$('provider').value!=='openrouter'||!$('freeonly').checked||m.free);if(!visible.length)throw Error('Подходящие бесплатные модели не найдены. Платные автоматически не выбираются.');$('model').replaceChildren(...visible.map(m=>{const o=document.createElement('option');o.value=m.slug;o.textContent=m.display_name;o.dataset.capabilities=JSON.stringify(m.capabilities||{});return o;}));$('result').textContent='Ключ принят. Выберите модель и нажмите «Подключить».';}catch(e){$('result').textContent=e.message;}finally{$('check').disabled=false;}};
$('save').onclick=async()=>{try{$('save').disabled=true;const out=await call('/connect/apply',{provider:$('provider').value,key:$('key').value,model:$('model').value,password:$('password').value,web:$('web').checked});$('key').value=$('password').value='';$('result').textContent='Подключено. Можно писать боту.';}catch(e){$('result').textContent=e.message;$('save').disabled=false;}};$('provider').onchange();
const freeOnlyLabel=document.createElement('label'),freeOnly=document.createElement('input'),keyLink=document.createElement('a');freeOnly.id='freeonly';freeOnly.type='checkbox';freeOnly.checked=true;freeOnly.style.width='auto';freeOnlyLabel.append(freeOnly,document.createTextNode(' Показывать только free-модели OpenRouter'));keyLink.textContent='Где получить свой API-ключ';keyLink.target='_blank';keyLink.rel='noopener noreferrer';keyLink.style.color='#9fc0ff';$('check').before(freeOnlyLabel,keyLink);
const localModels=__LOCAL_MODELS__,freeModels=__FREE_MODELS__,webLabel=document.createElement('label'),web=document.createElement('input'),caps=document.createElement('p');web.id='web';web.type='checkbox';web.style.width='auto';let webPreference=null;web.onchange=()=>webPreference=web.checked;web.style.minHeight='0';web.style.margin='0';webLabel.style.display='flex';webLabel.style.alignItems='center';webLabel.style.gap='10px';webLabel.append(web,document.createTextNode('Поиск в интернете'));$('save').before(caps,webLabel);caps.hidden=webLabel.hidden=basic;
const familyLabel=document.createElement('label'),family=document.createElement('select'),modeLabel=document.createElement('label'),modeChoice=document.createElement('select');family.id='localfamily';modeChoice.id='localmode';familyLabel.append(document.createTextNode('Модель на компьютере'),family);modeLabel.append(document.createTextNode('Режим ответа'),modeChoice);$('modellabel').before(familyLabel,modeLabel);familyLabel.hidden=modeLabel.hidden=true;caps.id='caps';
function localOptions(items,label){return items.map(m=>{const o=document.createElement('option');o.value=m.slug;o.textContent=label(m);return o;});}
function selectLocalMode(){const variants=localModels.filter(m=>m.family===family.value);modeChoice.replaceChildren(...localOptions(variants,m=>m.mode));syncLocalMode();}
function syncLocalMode(){$('model').value=modeChoice.value;refreshCaps();}
family.onchange=selectLocalMode;modeChoice.onchange=syncLocalMode;
function localPicker(){const active=$('provider').value==='local';familyLabel.hidden=modeLabel.hidden=!active;if(!active)return;$('modellabel').hidden=true;const names=[...new Set(localModels.map(m=>m.family))];family.replaceChildren(...names.map(name=>{const o=document.createElement('option');o.value=name;o.textContent=name==='Qwen 27B'?'Qwen 27B · основная':name;return o;}));family.value='Qwen 27B';selectLocalMode();}
function refreshCaps(){const p=$('provider').value;freeOnlyLabel.hidden=p!=='openrouter';const links={openai:'https://platform.openai.com/api-keys',deepseek:'https://platform.deepseek.com/api_keys',groq:'https://console.groq.com/keys',openrouter:'https://openrouter.ai/settings/keys'};keyLink.hidden=!links[p];if(links[p])keyLink.href=links[p];const option=$('model').selectedOptions[0],cap=JSON.parse(option?.dataset.capabilities||'{}');const supported=p==='shared'||cap.web===true;web.disabled=!supported;web.checked=supported?(webPreference??true):false;caps.textContent=p==='shared'?'ChatGPT владельца: возможности существующего подключения. Ограничения подписки сохраняются.':p==='default'?'Возврат к исходному подключению владельца.':('Фото: '+(cap.vision?'да':'не подтверждено')+' · Поиск: '+(supported?'да':'нет')+' · Таблицы: текстом.'+(p==='workers_ai'?' Общая квота: 10 000 нейронов в сутки; сброс в 03:00 МСК.':''));}
const oldChange=$('provider').onchange;$('provider').onchange=()=>{webPreference=null;oldChange();if($('provider').value==='local'){$('modellabel').hidden=false;$('model').replaceChildren(...localModels.map(m=>{const o=document.createElement('option');o.value=m.slug;o.textContent=m.display_name;o.dataset.capabilities=JSON.stringify(m.capabilities);return o;}));}if($('provider').value==='workers_ai'){$('modellabel').hidden=false;$('model').replaceChildren(...freeModels.map(m=>{const o=document.createElement('option');o.value=m.slug;o.textContent=m.display_name;o.dataset.capabilities=JSON.stringify(m.capabilities);return o;}));}localPicker();refreshCaps();};$('model').onchange=refreshCaps;$('check').addEventListener('click',()=>setTimeout(refreshCaps,0));const oldCheck=$('check').onclick;$('check').onclick=async()=>{await oldCheck();refreshCaps();};$('provider').onchange();
$('intro').textContent='Выберите подключение, модель и режим. Введите пароль доступа или свой API-ключ.';$('details').textContent='Локальные модели работают, пока включены компьютер и приложение. Фото и файлы зависят от выбранной модели.';$('result').textContent=basic?'':'Выберите подключение и нажмите «Подключить».';ready();
</script></html>`;
