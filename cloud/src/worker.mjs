import {quotaCheck,quotaDeliver} from './usage_quotas.mjs';
import {HELP,allowed,command,normalize,split,levels,effort,instructions,cite,context,b64,encrypt,decrypt} from './core.mjs';
import {dayKey,messageLimit,validQuota} from './quota.mjs';
import {extractDiagram} from './diagram.mjs';
import {recordUser,attribute,creator,historyCommand,indexLegacy} from './history.mjs';
import {schoolQuery,searchTool} from './education.mjs';
import {formatAnswer} from './answer_style.mjs';
import {gradeEndpoint,gradeCommand,gradeCheck,gradeDeliver,gradeModelProbe,GRADE_COMMANDS,GRADE_HELP} from './grades.mjs';
class PublicError extends Error {}
const API='https://api.openai.com/v1';
const json=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json','Cache-Control':'no-store'}});
const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args);
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function config(env){const {results}=await q(env,'SELECT key,value FROM settings').all();return Object.fromEntries(results.map(r=>[r.key,JSON.parse(r.value)]));}
async function setting(env,key,value){await q(env,'INSERT OR REPLACE INTO settings VALUES(?,?)',key,JSON.stringify(value)).run();}
async function recoverStale(env){
  // Consumers cannot run longer than 15 minutes. Never replay an uncertain request.
  await q(env,"UPDATE inbox SET status='interrupted',cancelled=1 WHERE status='running' AND COALESCE((SELECT started_ms FROM job_metrics WHERE job=inbox.id),unixepoch(created)*1000)<(unixepoch('now')-1200)*1000").run();
  await q(env,"DELETE FROM desktop_jobs WHERE id IN (SELECT id FROM inbox WHERE status='interrupted')").run();
}
async function telegram(env,method,params){
  for(let attempt=0;attempt<3;attempt++){
    const r=await fetch(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/${method}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(params)});
    const body=await r.json();if(body.ok)return body.result;
    if(body.error_code===429&&body.parameters?.retry_after<=60&&attempt<2){await sleep(body.parameters.retry_after*1000);continue;}
    throw new PublicError(`Telegram HTTP ${body.error_code||r.status}`);
  }
}
async function send(env,msg,text,did){
  const table=text.includes('```'),formatted=table?text.replace(/```[a-z]*\n?/g,''):text;
  for(const part of split(formatted)){
    const clean=part;
    const p={chat_id:msg.chat.id,text:clean,reply_parameters:{message_id:msg.message_id,allow_sending_without_reply:true}};
    if(table&&clean)p.entities=[{type:'pre',offset:0,length:clean.length}];
    if(msg.message_thread_id)p.message_thread_id=msg.message_thread_id;
    const out=await telegram(env,'sendMessage',p);
    if(did)await q(env,'INSERT OR REPLACE INTO links VALUES(?,?,?)',msg.chat.id,out.message_id,did).run();
  }
}
async function token(env){
  const row=await q(env,'SELECT value FROM credentials WHERE id=1').first();
  if(!row)throw new PublicError('Вход ChatGPT не настроен.');
  let record=await decrypt(row.value,env.CREDENTIAL_KEY);
  if(!record.scopes?.includes('chatgpt.tokens.use.direct'))throw new PublicError('Не разрешено использование подписки.');
  if(record.expires_at<Date.now()/1000+90){
    // Queue concurrency is 1. Only the cloud owns this renewable session after migration.
    if(record.earliest_refresh_at>Date.now()/1000&&record.expires_at>Date.now()/1000)return record.access_token;
    const r=await fetch('https://auth.openai.com/api/accounts/oauth/token',{method:'POST',body:new URLSearchParams({grant_type:'refresh_token',client_id:record.client_id,refresh_token:record.refresh_token,resource:API})});
    if(!r.ok)throw new PublicError(`Обновление ChatGPT HTTP ${r.status}. Нужен повторный вход при истечении сессии.`);
    const updated=await r.json();record={...record,...updated,expires_at:Date.now()/1000+updated.expires_in};
    if(updated.scope)record.scopes=updated.scope.split(' ');
    if(!record.scopes.includes('chatgpt.tokens.use.direct'))throw new PublicError('Разрешение подписки отозвано.');
    await q(env,'UPDATE credentials SET value=? WHERE id=1',await encrypt(record,env.CREDENTIAL_KEY)).run();
  }
  return record.access_token;
}
let catalogCache;
async function models(env,force=false){
  if(!force&&catalogCache&&Date.now()-catalogCache.time<60000)return catalogCache.models;
  if(!force){const c=await config(env);if(c.model_catalog?.length&&Date.now()-Number(c.catalog_at||0)<300000)return c.model_catalog;}
  const r=await fetch(API+'/models',{headers:{Authorization:'Bearer '+await token(env)}});
  if(!r.ok)throw new PublicError(`Каталог моделей HTTP ${r.status}`);
  const data=await r.json();const result=(data.models||[]).filter(m=>m.visibility==='list');
  catalogCache={time:Date.now(),models:result};return result;
}
function openAIError(code,status){
  if(code==='subscription_sharing_usage_limit_exceeded')return 'Достигнут лимит приложения или подписки: https://chatgpt.com/settings/usage';
  if(code==='subscription_sharing_unsupported_capability')return 'Модель или функция не поддерживается этим подключением.';
  return `OpenAI: ${code||'request_failed'}${status?' (HTTP '+status+')':''}. Запрос автоматически не повторялся.`;
}
async function infer(env,c,d,history,job){
  const model=(await models(env)).find(m=>m.slug===d.model);if(!model)throw new PublicError('Выберите доступную модель через /m.');
  const body={model:d.model,input:history,store:false,stream:true,instructions:instructions(c,d)};
  const value=effort(model,d.effort||c.effort||'low');if(value)body.reasoning={effort:value};
  const latest=history.at(-1)?.content;
  const query=typeof latest==='string'?latest:(latest||[]).filter(p=>p.type==='input_text').map(p=>p.text).join('\n');
  if(c.web){body.tools=[searchTool(query)];if(schoolQuery(query))body.tool_choice='required';}
  const access=await token(env);
  const delegated=c.probe_cloud?null:await desktopInference(env,body,access,job);
  if(delegated){if(schoolQuery(query)&&c.web&&!delegated.web_used)throw new PublicError('Поиск не подтверждён инструментом. Я не буду утверждать, что проверил учебные сайты.');return delegated;}
  const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),720000);
  let lastCheck=0,buffer='',text='',complete=false,finalText='',usage,firstToken=null,webUsed=false;const started=Date.now();
  try{
    const r=await fetch(API+'/responses',{method:'POST',signal:controller.signal,headers:{Authorization:'Bearer '+access,'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!r.ok){const error=await r.json().catch(()=>({}));throw new PublicError(openAIError(error.error?.code,r.status));}
    const reader=r.body.getReader(),decoder=new TextDecoder();
    while(true){
      const part=await reader.read();if(part.done)break;buffer+=decoder.decode(part.value,{stream:true});
      if(Date.now()-lastCheck>1000){lastCheck=Date.now();const row=await q(env,'SELECT cancelled FROM inbox WHERE id=?',job).first();if(row?.cancelled){controller.abort();throw new PublicError('Остановлено.');}}
      buffer=buffer.replace(/\r\n/g,'\n');
      let index;
      while((index=buffer.indexOf('\n\n'))>=0){
        const block=buffer.slice(0,index);buffer=buffer.slice(index+2);
        const raw=block.split('\n').filter(l=>l.startsWith('data:')).map(l=>l.slice(5).trimStart()).join('\n');
        if(!raw||raw==='[DONE]')continue;const event=JSON.parse(raw);
        if(event.type?.includes('web_search_call')||event.item?.type==='web_search_call')webUsed=true;
        if(event.type==='response.output_text.delta'){if(firstToken===null&&event.delta)firstToken=Date.now()-started;text+=event.delta;}
        if(['response.failed','response.incomplete','error'].includes(event.type))throw new PublicError(openAIError(event.response?.error?.code||event.error?.code||event.type));
        if(event.type==='response.completed'){
          complete=true;
          usage=event.response?.usage;
          if(event.response?.output?.some(o=>o.type==='web_search_call'))webUsed=true;
          finalText=(event.response?.output||[]).flatMap(o=>o.content||[]).filter(x=>x.type==='output_text').map(x=>cite(x.text||'',x.annotations)).join('\n');
        }
      }
    }
    if(!complete)throw new PublicError('Поток прерван до завершения. Повторите запрос вручную.');
    if(!(finalText||text).trim())throw new PublicError('Модель не вернула текст.');
    if(schoolQuery(query)&&c.web&&!webUsed)throw new PublicError('Поиск не подтверждён инструментом. Я не буду утверждать, что проверил учебные сайты.');
    return {text:finalText||text,usage,web_used:webUsed,timing:{first_token_ms:firstToken,inference_ms:Date.now()-started}};
  }finally{clearTimeout(timer);controller.abort();}
}
async function desktopInference(env,body,access,job){
  const alive=async()=>Date.now()-Number(JSON.parse((await q(env,"SELECT value FROM settings WHERE key='desktop_last'").first())?.value||'0'))<15000;
  if(!env.DESKTOP_SECRET||!await alive())return null;
  await q(env,"INSERT INTO desktop_jobs(id,state,spec) VALUES(?,'ready',?)",job,await encrypt({body,access,queued_ms:Date.now()},env.CREDENTIAL_KEY)).run();
  try{
    const deadline=Date.now()+720000;
    while(Date.now()<deadline){
      const row=await q(env,'SELECT state,result FROM desktop_jobs WHERE id=?',job).first();
      if(row.state==='done'){
        const result=JSON.parse(row.result);
        if(result.error)throw new PublicError('Запрос на компьютере прерван. Повторите его вручную.');
        return {...result,executor:'desktop'};
      }
      if((await q(env,'SELECT cancelled FROM inbox WHERE id=?',job).first())?.cancelled)throw new PublicError('Остановлено.');
      if(!await alive()){
        // Atomically revoke an unclaimed job before starting cloud inference.
        const removed=await q(env,"DELETE FROM desktop_jobs WHERE id=? AND state='ready'",job).run();
        if(removed.meta.changes)return null;
        throw new PublicError('Компьютер отключился во время ответа. Новые запросы примет облако; этот запрос повторите вручную.');
      }
      await sleep(250);
    }
    throw new PublicError('Истекло время обработки на компьютере. Повторите запрос вручную.');
  }finally{await q(env,'DELETE FROM desktop_jobs WHERE id=?',job).run();}
}
async function dialog(env,id,chat,account){
  const d=await q(env,'SELECT * FROM dialogs WHERE id=? AND chat=? AND account=?',id,chat,account).first();
  if(!d)throw new PublicError('Диалог не найден в этом чате.');return d;
}
async function select(env,id,chat,account){await dialog(env,id,chat,account);await q(env,'INSERT OR REPLACE INTO active VALUES(?,?,?)',chat,account,id).run();return id;}
async function create(env,chat,c,user){const r=await q(env,'INSERT INTO dialogs(chat,account,title,model) VALUES(?,?,?,?)',chat,c.account,'Новый диалог',c.model||'').run();await creator(env,r.meta.last_row_id,chat,user);return select(env,r.meta.last_row_id,chat,c.account);}
async function append(env,id,role,content,m,job){const r=await q(env,'INSERT INTO messages(dialog,role,content) VALUES(?,?,?)',id,role,JSON.stringify(content)).run();if(m)await attribute(env,r.meta.last_row_id,id,m.chat.id,m.from.id,job);}
async function download(env,file){
  if(file.file_size>512*1024)throw new PublicError('В режиме бесплатного резерва вложение должно быть не больше 512 КБ. Сожмите фото или сократите документ.');
  const info=await telegram(env,'getFile',{file_id:file.file_id});
  if(info.file_size>512*1024)throw new PublicError('Вложение больше 512 КБ.');
  const r=await fetch(`https://api.telegram.org/file/bot${env.TELEGRAM_TOKEN}/${info.file_path}`);
  if(!r.ok)throw new PublicError('Не удалось скачать вложение.');
  const reader=r.body.getReader();let chunks=[],size=0;
  while(true){const p=await reader.read();if(p.done)break;size+=p.value.length;if(size>512*1024){await reader.cancel();throw new PublicError('Вложение больше 512 КБ.');}chunks.push(p.value);}
  const out=new Uint8Array(size);let offset=0;for(const a of chunks){out.set(a,offset);offset+=a.length;}return out;
}
async function media(env,m){
  if(m.voice)throw new PublicError('Распознавание голоса требует локального Windows-приложения; в бесплатной облачной версии оно недоступно. Отправьте текст.');
  const f=m.photo?.at(-1)||m.document;if(!f)return [];
  const name=(f.file_name||'photo.jpg').toLowerCase();
  const ext=name.split('.').at(-1);if(!['jpg','jpeg','png','webp','pdf','txt'].includes(ext))throw new PublicError('Облако поддерживает фото, PDF и TXT. Для DOCX используйте локальную версию или сохраните документ как PDF.');
  const raw=await download(env,f);
  if(ext==='txt'){const text=new TextDecoder().decode(raw);if(text.length>120000)throw new PublicError('Слишком большой текст.');return [{type:'input_text',text:'Документ (данные пользователя):\n'+text}];}
  if(ext==='pdf'){
    if(new TextDecoder().decode(raw.slice(0,5))!=='%PDF-')throw new PublicError('Некорректный PDF.');
    return [{type:'input_file',filename:'document.pdf',file_data:'data:application/pdf;base64,'+b64(raw)}];
  }
  const mime=ext==='jpg'||ext==='jpeg'?'image/jpeg':`image/${ext}`;
  return [{type:'input_image',image_url:`data:${mime};base64,${b64(raw)}`}];
}
async function process(env,messages,c,job){
  if(!messages.every(m=>allowed(m,c)))return;
  const m=messages[0],chat=m.chat.id,account=c.account;
  let text=messages.map(m=>m.text||m.caption||'').filter(Boolean).join('\n').trim();
  const cmd=command(text);
  if(cmd&&GRADE_COMMANDS.includes(cmd[0]))return send(env,m,await gradeCommand(env,m,c,cmd));
  if(cmd&&['h','start'].includes(cmd[0])){
    const interrupted=await q(env,"SELECT COUNT(*) AS n FROM inbox WHERE chat=? AND status='interrupted'",chat).first();
    return send(env,m,HELP+(interrupted.n?'\n\nЕсть прерванные запросы: '+interrupted.n+'. Они не повторялись автоматически. Если ответа не было, повторите нужный запрос вручную.':''));
  }
  if(cmd?.[0]==='q'){
    const limit=messageLimit(c,m.from.id),day=dayKey();
    const used=(await q(env,'SELECT COUNT(*) AS used FROM daily_requests WHERE user=? AND day=?',m.from.id,day).first()).used;
    return send(env,m,limit===null?'У вас нет внутреннего дневного лимита. Ограничения подписки сохраняются.':`Сегодня: ${used}/${limit} сообщений. Сброс — в 00:00 МСК.`);
  }
  if(cmd?.[0]==='l'){
    if(cmd[1].trim())return send(env,m,await historyCommand(env,chat,account,cmd[1]));
    const {results}=await q(env,'SELECT id,title FROM dialogs WHERE chat=? AND account=? ORDER BY id DESC LIMIT 40',chat,account).all();
    return send(env,m,results.map(d=>`/${d.title} (#${d.id})`).join('\n')||'Диалогов пока нет.');
  }
  const explicit=cmd&&(cmd[0]==='title'||/^\d+$/.test(cmd[0]));let did;
  if(explicit){
    if(cmd[0]==='title'){
      const [title,prompt]=cmd[1];text=prompt;
      const {results}=await q(env,'SELECT id,title FROM dialogs WHERE chat=? AND account=?',chat,account).all();
      const matches=results.filter(d=>normalize(d.title)===normalize(title));
      if(matches.length!==1)throw new PublicError(matches.length?'Одинаковые названия: '+matches.map(d=>'/'+d.id).join(', '):'Название не найдено. /l — список.');
      did=matches[0].id;
    }else{did=Number(cmd[0]);text=cmd[1];if(!did)did=await create(env,chat,c,m.from.id);}
    await select(env,did,chat,account);
  }else{
    const linked=m.reply_to_message?await q(env,'SELECT dialog FROM links WHERE chat=? AND message=?',chat,m.reply_to_message.message_id).first():null;
    did=linked?.dialog||(await q(env,'SELECT dialog FROM active WHERE chat=? AND account=?',chat,account).first())?.dialog||await create(env,chat,c,m.from.id);
  }
  let d=await dialog(env,did,chat,account);
  if(cmd?.[0]==='n'){
    const title=cmd[1].trim().replace(/\s+/gu,' ').slice(0,70);
    if(!title||title.startsWith('/')||title.includes('|'))throw new PublicError('/n название — без / и |');
    await q(env,'UPDATE dialogs SET title=? WHERE id=?',title,did).run();return send(env,m,`#${did} Название: ${title}`);
  }
  if(cmd&&['m','t','w'].includes(cmd[0])){
    if(cmd[0]==='w'){await q(env,'UPDATE dialogs SET watch=? WHERE id=?',d.watch?0:1,did).run();return send(env,m,'Краткие ответы: '+(d.watch?'выкл.':'вкл.'));}
    const catalog=await models(env),arg=cmd[1].trim();
    if(cmd[0]==='m'){
      if(!arg)return send(env,m,catalog.map((x,i)=>`/m ${i+1} — ${x.display_name||x.slug}`).join('\n'));
      const chosen=catalog[Number(arg)-1];if(!chosen)throw new PublicError('Выберите номер из /m.');
      await q(env,"UPDATE dialogs SET model=?,effort='' WHERE id=?",chosen.slug,did).run();return send(env,m,'Модель выбрана.');
    }
    const model=catalog.find(x=>x.slug===d.model),xs=levels(model);
    if(!arg)return send(env,m,'Усилие: '+(effort(model,d.effort||c.effort||'low')||'настройка модели')+'\n'+xs.map(x=>'/t '+x).join('\n'));
    const chosen=/^\d+$/.test(arg)?xs[Number(arg)-1]:arg;if(!xs.includes(chosen))throw new PublicError('Выберите усилие из /t.');
    await q(env,'UPDATE dialogs SET effort=? WHERE id=?',chosen,did).run();return send(env,m,'Усилие выбрано.');
  }
  let parts=[];for(const msg of messages)parts.push(...await media(env,msg));
  if(parts.length&&!text&&c.wait_caption){await q(env,'INSERT OR REPLACE INTO pending_media VALUES(?,?,?,?)',chat,m.from.id,did,JSON.stringify(parts)).run();return send(env,m,`#${did} Жду вопрос к вложению.`);}
  if(text&&!explicit&&!m.reply_to_message){
    const pending=await q(env,'SELECT * FROM pending_media WHERE chat=? AND sender=?',chat,m.from.id).first();
    if(pending){did=pending.dialog;d=await dialog(env,did,chat,account);parts=[...JSON.parse(pending.content),...parts];await q(env,'DELETE FROM pending_media WHERE chat=? AND sender=?',chat,m.from.id).run();}
  }
  if(!text&&!parts.length)return send(env,m,`#${did} ${d.title}`,did);
  if(text)parts.unshift({type:'input_text',text});else parts.unshift({type:'input_text',text:'Проанализируй вложение.'});
  if(new TextEncoder().encode(JSON.stringify(parts)).length>900000)throw new PublicError('Слишком большой альбом. Отправьте изображения отдельно или сожмите их.');
  const {results}=await q(env,'SELECT role,content FROM messages WHERE dialog=? ORDER BY id DESC LIMIT 80',did).all();
  const history=results.reverse().map(r=>({role:r.role,content:JSON.parse(r.content)}));
  const budget=c.context_bytes||24000;
  if(new TextEncoder().encode(parts.map(p=>p.text||'').join('')).length>budget)throw new PublicError('Слишком много текста. Сократите документ.');
  if(!history.length&&d.title==='Новый диалог')await q(env,'UPDATE dialogs SET title=? WHERE id=?',(text||'Вложение').replace(/\s+/gu,' ').slice(0,70),did).run();
  if(schoolQuery(text)&&!c.web)throw new PublicError('Для поиска номера задания включите интернет в общих настройках. Без поиска я не буду утверждать, что проверил сайты.');
  const day=dayKey(),limit=messageLimit(c,m.from.id);
  const used=(await q(env,'SELECT COUNT(*) AS used FROM daily_requests WHERE user=? AND day=?',m.from.id,day).first()).used;
  if(limit!==null&&used>=limit)throw new PublicError(`Дневной лимит исчерпан: ${used}/${limit} сообщений. Сброс — в 00:00 МСК.`);
  // Count one accepted inference request, including a failed or cancelled attempt.
  await q(env,'INSERT OR IGNORE INTO daily_requests VALUES(?,?,?)',job,m.from.id,day).run();
  await append(env,did,'user',parts,m,job);await q(env,'INSERT OR REPLACE INTO links VALUES(?,?,?)',chat,m.message_id,did).run();
  const result=await infer(env,c,await dialog(env,did,chat,account),[...context(history,budget),{role:'user',content:parts}],job);
  const total=result.usage?.total_tokens;
  if(Number.isSafeInteger(total)&&total>=0)await q(env,'INSERT OR IGNORE INTO usage VALUES(?,?,?,?,0)',job,m.from.id,day,total).run();
  const answer=formatAnswer(result.text,text)||'Ответ не содержит текста. Уточните вопрос.';
  await append(env,did,'assistant',answer,m,job);
  const rendered=extractDiagram(answer);await send(env,m,`#${did}\n${rendered.text}`,did);
  if(rendered.png){
    const form=new FormData();form.set('chat_id',String(m.chat.id));form.set('photo',new Blob([rendered.png],{type:'image/png'}),'diagram.png');form.set('caption',`#${did} Схема`);
    if(m.message_thread_id)form.set('message_thread_id',String(m.message_thread_id));
    form.set('reply_parameters',JSON.stringify({message_id:m.message_id,allow_sending_without_reply:true}));
    const response=await fetch(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/sendPhoto`,{method:'POST',body:form});
    const out=await response.json();if(!out.ok)throw new PublicError('Текст отправлен, но Telegram не принял PNG-схему.');
    await q(env,'INSERT OR REPLACE INTO links VALUES(?,?,?)',m.chat.id,out.result.message_id,did).run();
  }
  await q(env,'UPDATE job_metrics SET finished_ms=?,first_token_ms=?,inference_ms=?,executor=? WHERE job=?',Date.now(),result.timing?.first_token_ms??null,result.timing?.inference_ms??null,result.executor||'cloud',job).run();
}
async function bootstrap(env,payload){
  if((await config(env)).ready)throw new PublicError('Already initialized');
  const c=payload.config,record=payload.credentials;
  if(!Number.isSafeInteger(c?.user_id)||c.user_id<=0||!c.account||!record?.refresh_token||!record.client_id||record.client_id==='dynamic_agent_client')throw new PublicError('Invalid setup');
  // The VM/server owns a new host ID; never copy the desktop host identity.
  c.host_id='urn:uuid:'+crypto.randomUUID();
  const tables={dialogs:['id','chat','account','title','created','model','effort','watch'],messages:['id','dialog','role','content','created'],active:['chat','account','dialog'],links:['chat','message','dialog']};
  for(const [table,columns] of Object.entries(tables)){
    const rows=payload[table]||[];
    for(let i=0;i<rows.length;i+=50)await env.DB.batch(rows.slice(i,i+50).map(r=>q(env,`INSERT OR IGNORE INTO ${table}(${columns.join(',')}) VALUES(${columns.map(()=>'?').join(',')})`,...columns.map(k=>r[k]??null))));
  }
  for(const [key,value] of Object.entries(c))await setting(env,key,value);
  await q(env,'INSERT OR REPLACE INTO credentials VALUES(1,?)',await encrypt(record,env.CREDENTIAL_KEY)).run();
  await setting(env,'ready',true);return {ok:true};
}
export default {
  async scheduled(controller,env,ctx){ctx.waitUntil(Promise.allSettled([quotaCheck(env),gradeCheck(env).then(()=>env.JOBS.send({grade_delivery:true}))]));},
  async fetch(request,env){
    const url=new URL(request.url);
    if(url.pathname.startsWith('/grades/')){
      try{const result=await gradeEndpoint(request,env);return json(result.body,result.status||200);}
      catch{return json({error:'Grade request failed'},400);}
    }
    if(url.pathname==='/health'&&request.method==='GET')return json({ok:true,mode:'cloud-webhook',configured:!!(await config(env)).ready});
    if(url.pathname==='/admin/status'&&request.method==='GET'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      const c=await config(env),credentials=await q(env,'SELECT id FROM credentials WHERE id=1').first();
      const ready=!!(c.ready&&credentials&&env.TELEGRAM_TOKEN&&env.WEBHOOK_SECRET&&env.CREDENTIAL_KEY&&env.JOBS);
      const age=c.desktop_last?Math.max(0,Date.now()-Number(c.desktop_last)):null;
      const desktop=ready&&age!==null&&age<15000;
      const running=await q(env,"SELECT COUNT(*) AS n FROM inbox WHERE status='running'").first();
      const claimed=await q(env,"SELECT COUNT(*) AS n FROM desktop_jobs WHERE state IN ('ready','claimed')").first();
      const pending=await q(env,"SELECT COUNT(*) AS n FROM inbox WHERE status='pending'").first();
      return json({cloud_ready:ready,route:ready?(desktop?'desktop':'cloud'):'unavailable',heartbeat_age_ms:age,
        running:running.n,desktop_jobs:claimed.n,pending:pending.n,model:c.model||'',effort:c.effort||'low',web:!!c.web});
    }
    if(url.pathname.startsWith('/desktop/')){
      if(!env.DESKTOP_SECRET||request.method!=='POST'||request.headers.get('Authorization')!=='Bearer '+env.DESKTOP_SECRET)return json({error:'Unauthorized'},401);
      const c=await config(env);if(!c.ready)return json({error:'Not ready'},503);
      if(url.pathname==='/desktop/heartbeat'){
        await recoverStale(env);
        await setting(env,'desktop_last',Date.now());
        const row=await q(env,"SELECT id FROM desktop_jobs WHERE state='ready' ORDER BY id LIMIT 1").first();
        const cancelled=await q(env,"SELECT id FROM inbox WHERE cancelled=1 AND status='running'").all();
        return json({job:row?.id??null,cancelled:cancelled.results.map(r=>r.id)});
      }
      if(url.pathname==='/desktop/next'){
        // Long polling separates job dispatch from the five-second liveness heartbeat.
        const deadline=Date.now()+20000;
        while(Date.now()<deadline){
          const row=await q(env,"SELECT id FROM desktop_jobs WHERE state='ready' ORDER BY id LIMIT 1").first();
          if(row)return json({job:row.id});
          await sleep(500);
        }
        return json({job:null});
      }
      const p=await request.json();
      if(url.pathname==='/desktop/claim'){
        const changed=await q(env,"UPDATE desktop_jobs SET state='claimed' WHERE id=? AND state='ready'",p.id).run();
        if(!changed.meta.changes)return json({error:'No job'},409);
        const row=await q(env,'SELECT spec FROM desktop_jobs WHERE id=?',p.id).first();
        const spec=await decrypt(row.spec,env.CREDENTIAL_KEY);
        await q(env,'UPDATE job_metrics SET dispatch_ms=? WHERE job=?',Math.max(0,Date.now()-(spec.queued_ms||Date.now())),p.id).run();
        return json(spec);
      }
      if(url.pathname==='/desktop/result'){
        if(typeof p.result?.text!=='string'&&!p.result?.error)return json({error:'Invalid result'},400);
        const changed=await q(env,"UPDATE desktop_jobs SET state='done',result=? WHERE id=? AND state='claimed'",JSON.stringify(p.result),p.id).run();
        return json({ok:!!changed.meta.changes},changed.meta.changes?200:409);
      }
      return json({error:'Not found'},404);
    }
    if(url.pathname==='/admin/quota'&&request.method==='POST'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      const p=await request.json();if(!validQuota(p))return json({error:'Invalid quota'},400);
      await setting(env,'daily_messages',p.daily_messages);await setting(env,'unlimited_users',p.unlimited_users);return json({ok:true});
    }
    if(url.pathname==='/admin/prompt'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      if(request.method==='POST'){
        const p=await request.json();
        if(typeof p.global_prompt!=='string'||p.global_prompt.length>20000)return json({error:'Invalid prompt'},400);
        await setting(env,'global_prompt',p.global_prompt);return json({ok:true});
      }
      return json({error:'Method not allowed'},405);
    }
    if(url.pathname==='/admin/settings'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      const keys=['daily_messages','unlimited_users','global_prompt','effort','web','model'];
      if(request.method==='GET'){
        const c=await config(env);return json(Object.fromEntries(keys.filter(k=>k in c).map(k=>[k,c[k]])));
      }
      if(request.method==='POST'){
        const p=await request.json();
        if(typeof p.global_prompt!=='string'||p.global_prompt.length>20000||!['low','medium','high','xhigh','max','ultra'].includes(p.effort)||typeof p.web!=='boolean')return json({error:'Invalid settings'},400);
        if(p.model!==undefined){
          const catalog=(await config(env)).model_catalog||[];
          if(!catalog.some(m=>m.slug===p.model))return json({error:'Refresh model catalog first'},400);
          await setting(env,'model',p.model);
          if(p.apply_dialogs===true)await q(env,"UPDATE dialogs SET model=?,effort='' WHERE account=?",p.model,(await config(env)).account).run();
        }
        for(const k of ['global_prompt','effort','web'])await setting(env,k,p[k]);return json({ok:true});
      }
    }
    if(url.pathname==='/admin/models'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      if(request.method==='POST'){
        await setting(env,'catalog_state','pending');await env.JOBS.send({catalog:true});return json({ok:true});
      }
      const c=await config(env);return json({state:c.catalog_state||'empty',models:c.model_catalog||[]});
    }
    if(url.pathname==='/admin/history-index'&&request.method==='POST'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      await env.JOBS.send({history_index:true});return json({ok:true});
    }
    if(url.pathname==='/admin/import-creators'&&request.method==='POST'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      const p=await request.json(),c=await config(env);if(!Array.isArray(p.events)||p.events.length>200)return json({error:'Invalid import'},400);
      let count=0;
      for(const e of p.events){
        if(!Number.isSafeInteger(e.user_id)||e.user_id<=0||!Number.isSafeInteger(e.seen))continue;
        if(!await q(env,'SELECT id FROM dialogs WHERE id=? AND chat=? AND account=?',e.dialog,e.chat,c.account).first())continue;
        await recordUser(env,{chat:{id:e.chat},from:{id:e.user_id,username:e.username||null}},e.seen);
        await creator(env,e.dialog,e.chat,e.user_id);count++;
      }
      return json({ok:true,count});
    }
    if(url.pathname==='/admin/latency'&&request.method==='GET'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      const rows=await q(env,'SELECT executor,finished_ms-received_ms AS total_ms,started_ms-received_ms AS queue_ms,dispatch_ms,inference_ms,first_token_ms FROM job_metrics WHERE finished_ms IS NOT NULL ORDER BY received_ms DESC LIMIT 50').all();
      return json({samples:rows.results});
    }
    if(url.pathname==='/admin/dialogs'&&request.method==='GET'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      const c=await config(env),rows=await q(env,'SELECT id,title,model,effort,chat FROM dialogs WHERE account=? ORDER BY id DESC LIMIT 200',c.account).all();return json({dialogs:rows.results});
    }
    if(url.pathname==='/admin/probe'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      if(request.method==='GET')return json({result:(await config(env)).probe_result||null});
      if(request.method==='POST'){
        const p=await request.json().catch(()=>({}));
        if(p.text!==undefined&&(typeof p.text!=='string'||p.text.length>2000))return json({error:'Invalid probe'},400);
        const id=-Date.now();await setting(env,'probe_result',{state:'pending'});
        await q(env,'INSERT INTO job_metrics(job,received_ms) VALUES(?,?)',id,Date.now()).run();
        await q(env,"INSERT INTO inbox(id,chat,payload,status) VALUES(?,0,'{}','running')",id).run();
        await env.JOBS.send({id,probe:true,text:p.text,cloud:p.cloud===true});return json({ok:true});
      }
    }
    if(url.pathname==='/admin/bootstrap'&&request.method==='POST'){
      if(!env.ADMIN_SECRET||request.headers.get('Authorization')!=='Bearer '+env.ADMIN_SECRET)return json({error:'Unauthorized'},401);
      if(Number(request.headers.get('Content-Length')||0)>32*1024*1024)return json({error:'Too large'},413);
      try{return json(await bootstrap(env,await request.json()));}catch{return json({error:'Setup failed; no secrets logged'},400);}
    }
    if(url.pathname!=='/telegram'||request.method!=='POST')return json({error:'Not found'},404);
    if(request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.WEBHOOK_SECRET)return json({error:'Unauthorized'},401);
    const c=await config(env);if(!c.ready)return json({error:'Not ready'},503);
    const update=await request.json(),m=update.message;
    if(m&&m.chat.id===c.group_id&&Number.isSafeInteger(m.migrate_to_chat_id)&&m.migrate_to_chat_id<0){
      await setting(env,'group_id',m.migrate_to_chat_id);return json({ok:true});
    }
    if(m&&/^\/connect(?:@\w+)?\s*$/i.test(m.text||'')&&m.from?.id===c.user_id&&!m.from.is_bot&&!m.sender_chat&&['group','supergroup'].includes(m.chat.type)){
      await setting(env,'group_id',m.chat.id);
      await send(env,m,'Группа подключена. Теперь отправьте /h или обычный вопрос.');return json({ok:true});
    }
    if(!m||!allowed(m,c)||!['text','caption','photo','document','voice'].some(k=>m[k]))return json({ok:true});
    await recoverStale(env);
    await recordUser(env,m,update.update_id);
    const cmd=command(m.text||'');
    if(cmd?.[0]==='s'){
      await q(env,"UPDATE inbox SET cancelled=1 WHERE chat=? AND status='running'",m.chat.id).run();await send(env,m,'Остановлено.');return json({ok:true});
    }
    await q(env,'INSERT OR IGNORE INTO inbox(id,chat,payload) VALUES(?,?,?)',update.update_id,m.chat.id,JSON.stringify(m)).run();
    await q(env,'INSERT OR IGNORE INTO job_metrics(job,received_ms) VALUES(?,?)',update.update_id,Date.now()).run();
    const row=await q(env,'SELECT status FROM inbox WHERE id=?',update.update_id).first();
    if(row.status==='pending'&&['l','q','h','start'].includes(cmd?.[0])){
      const claimed=await q(env,"UPDATE inbox SET status='running' WHERE id=? AND status='pending'",update.update_id).run();
      if(claimed.meta.changes){
        try{await process(env,[m],c,update.update_id);await q(env,"UPDATE inbox SET status='done' WHERE id=?",update.update_id).run();}
        catch(error){await q(env,"UPDATE inbox SET status='failed' WHERE id=?",update.update_id).run();await send(env,m,error instanceof PublicError?error.message:'Не удалось показать сведения. Повторите команду.');}
      }
      return json({ok:true});
    }
    if(row.status==='pending')await env.JOBS.send({id:update.update_id},{delaySeconds:m.media_group_id?2:0});
    return json({ok:true});
  },
  async queue(batch,env){
    for(const item of batch.messages){
      if(item.body.grade_probe){await gradeModelProbe(env,models,token);item.ack();continue;}
      if(item.body.grade){try{await gradeCheck(env,!!item.body.force);}catch{}item.ack();continue;}
      if(item.body.quota_delivery){try{await quotaDeliver(env,telegram);}catch{}item.ack();continue;}
      if(item.body.grade_delivery){try{await gradeDeliver(env,telegram,models,token);}catch{}item.ack();continue;}
      if(item.body.history_index){await setting(env,'history_indexed',await indexLegacy(env));item.ack();continue;}
      if(item.body.catalog){
        try{await setting(env,'model_catalog',(await models(env,true)).map(m=>({slug:m.slug,display_name:m.display_name,supported_reasoning_levels:m.supported_reasoning_levels,default_reasoning_level:m.default_reasoning_level})));await setting(env,'catalog_at',Date.now());await setting(env,'catalog_state','done');}
        catch{await setting(env,'catalog_state','failed');}
        item.ack();continue;
      }
      if(item.body.probe){
        try{
          await q(env,'UPDATE job_metrics SET started_ms=? WHERE job=?',Date.now(),item.body.id).run();
          const c={...await config(env),probe_cloud:item.body.cloud},answer=await infer(env,c,{model:c.model,effort:'low',watch:1},[{role:'user',content:item.body.text||'Ответь одним словом: работает'}],item.body.id);
          await q(env,'UPDATE job_metrics SET finished_ms=?,first_token_ms=?,inference_ms=?,executor=? WHERE job=?',Date.now(),answer.timing?.first_token_ms??null,answer.timing?.inference_ms??null,answer.executor||'cloud',item.body.id).run();
          await setting(env,'probe_result',{state:'done',executor:answer.executor||'cloud',text:answer.text,usage:answer.usage,web_used:!!answer.web_used,timing:answer.timing});
        }catch(error){await setting(env,'probe_result',{state:'failed',error:error instanceof PublicError?error.message:'Cloud processing failed'});}
        await q(env,'DELETE FROM inbox WHERE id=?',item.body.id).run();item.ack();continue;
      }
      let rows=[];
      try{
        const first=await q(env,'SELECT * FROM inbox WHERE id=?',item.body.id).first();
        if(!first||first.status!=='pending'){item.ack();continue;}
        const m=JSON.parse(first.payload);rows=[first];
        if(m.media_group_id){const pending=await q(env,"SELECT * FROM inbox WHERE chat=? AND status='pending' ORDER BY id",m.chat.id).all();rows=pending.results.filter(r=>{const x=JSON.parse(r.payload);return x.media_group_id===m.media_group_id&&x.from.id===m.from.id;});}
        for(const r of rows)await q(env,"UPDATE inbox SET status='running' WHERE id=? AND status='pending'",r.id).run();
        await q(env,'UPDATE job_metrics SET started_ms=? WHERE job=?',Date.now(),first.id).run();
        await process(env,rows.map(r=>JSON.parse(r.payload)),await config(env),first.id);
        for(const r of rows)await q(env,"UPDATE inbox SET status='done' WHERE id=?",r.id).run();
        item.ack();
      }catch(error){
        // Once generation may have begun, do not automatically replay it.
        for(const r of rows)await q(env,"UPDATE inbox SET status='failed' WHERE id=?",r.id).run();
        if(rows.length){try{await send(env,JSON.parse(rows[0].payload),error instanceof PublicError?error.message:'Ошибка облачной обработки. Повторите запрос вручную.');}catch{}item.ack();}
        else item.retry({delaySeconds:10});
      }
    }
  }
};
