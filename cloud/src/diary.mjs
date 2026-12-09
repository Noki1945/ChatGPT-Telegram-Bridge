import {encrypt,decrypt,split} from './core.mjs';
import {issueSession,formSession,formProof} from './connections.mjs';
import {GradeSchool,SchoolError} from './grade_school.mjs';
import {gradeStats,gradeChanges,gradeReport} from './grades.mjs';
import {automaticDue,nextSlot} from './grade_schedule.mjs';
import {RequestError,secureHeaders} from './security.mjs';
import {DIARY_PORTAL} from './diary_portal.mjs';
const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args),now=()=>Math.floor(Date.now()/1000);
const json=(body,status=200)=>new Response(JSON.stringify(body),{status,headers:{...secureHeaders(),'Content-Type':'application/json'}});
const messages={manual_login:'Не удалось войти. Проверьте логин и пароль. Автоматические попытки остановлены.',session_expired:'Сессия истекла. Подключите дневник заново.',report_limit:'Дневник ограничил запросы. Следующая попытка позже.',incomplete_report:'Получены неполные данные. Предыдущие оценки сохранены.',unavailable:'Дневник временно недоступен. Предыдущие оценки сохранены.'};
const queue=env=>env.DIARY_JOBS||env.JOBS;
export async function diaryConnection(env,user){return q(env,'SELECT * FROM diary_connections WHERE user_id=?',user).first();}
export async function diaryLink(env,user,origin,channel='desktop_diary'){const token=await issueSession(env,user,channel);return origin+'/diary/connect#session='+token+'&proof='+await formProof(env,token);}
async function siteConfig(env){
 const c=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade'").first())?.value||'{}');
 if(!c.url||!c.school)throw new RequestError(503,'Владелец сервера ещё не настроил адрес дневника и школу.');
 const u=new URL(c.url);if(u.protocol!=='https:'||u.username||u.password||u.pathname!=='/'||u.search||u.hash)throw new RequestError(503,'Адрес дневника настроен неправильно.');
 return {url:u.origin,school:c.school};
}
async function attempt(env,scope,message='Слишком много попыток входа. Повторите через час.'){
 const t=now();await q(env,'INSERT INTO diary_attempts(scope,count,reset) VALUES(?,1,?) ON CONFLICT(scope) DO UPDATE SET count=CASE WHEN reset<=? THEN 1 ELSE count+1 END,reset=CASE WHEN reset<=? THEN excluded.reset ELSE reset END',scope,t+3600,t,t).run();
 const row=await q(env,'SELECT count FROM diary_attempts WHERE scope=?',scope).first();if(row.count>5)throw new RequestError(429,message);
}
async function loginScope(env,login){
 const key=await crypto.subtle.importKey('raw',new TextEncoder().encode(env.CREDENTIAL_KEY),{name:'HMAC',hash:'SHA-256'},false,['sign']);
 return 'login:'+Array.from(new Uint8Array(await crypto.subtle.sign('HMAC',key,new TextEncoder().encode(login.toLowerCase()))),n=>n.toString(16).padStart(2,'0')).join('');
}
export async function diaryView(env,user){
 const row=await diaryConnection(env,user);if(!row){const owner=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='user_id'").first())?.value||'null'),site=await siteConfig(env).catch(()=>null);return {connected:false,notifications:true,ai_brief:true,site_url:site?.url||null,import_available:user===owner&&!!env.GRADE_LOGIN&&!!env.GRADE_PASSWORD,schedule:'09:00–17:00 МСК, каждый час'};}
 const s=await q(env,'SELECT * FROM diary_state WHERE user_id=?',user).first(),options=JSON.parse(row.settings);
 const h=await q(env,'SELECT revision,report,created FROM diary_history WHERE user_id=? ORDER BY revision DESC LIMIT 5',user).all();
 return {connected:true,site_url:options.site_url||null,notifications:!!s.notifications,ai_brief:options.ai_brief!==false,enabled:options.enabled!==false,checked:s.checked,checking:s.lease_until>now()||!!s.queued,blocked:!!s.blocked,error:messages[s.error]||null,revision:s.revision,history:h.results,schedule:'09:00–17:00 МСК, каждый час',next_check:nextSlot(now())};
}
export async function diaryMenu(env,m,origin){
 const user=m.from.id,token=await issueSession(env,user,'telegram_diary'),view=await diaryView(env,user);
 return {text:view.connected?'Мой дневник':'Подключите свой дневник. Логин и пароль вводятся в защищённой форме.',reply_markup:{inline_keyboard:[[{text:view.connected?'Открыть дневник':'Подключить дневник',web_app:{url:origin+'/diary/connect#session='+token+'&proof='+await formProof(env,token)}}],...(view.connected?[[{text:'Изменения',callback_data:'ui:changes'},{text:'Ниже 4,5',callback_data:'ui:below'}],[{text:'Проверить сейчас',callback_data:'ui:check'},{text:'Все оценки',callback_data:'ui:allgrades'}]]:[]),[{text:'Назад',callback_data:'ui:settings'}]]}};
}
async function sessionReply(env,user,channel,body){const session=await issueSession(env,user,channel);return json({...body,session,proof:await formProof(env,session)});}
async function rotate(env,digest,session){
 const changed=await q(env,'UPDATE connection_sessions SET used=1 WHERE token_hash=? AND used=0 AND expires>=?',digest,now()).run();
 if(!changed.meta.changes)throw new RequestError(409,'Форма уже использована. Откройте её заново.');
 return issueSession(env,session.user_id,session.channel);
}
export async function diaryEndpoint(request,env,{schoolFactory=(env,c)=>new GradeSchool(env,c)}={}){
 const path=new URL(request.url).pathname;
 if(path==='/diary/connect'&&request.method==='GET')return new Response(DIARY_PORTAL,{headers:{...secureHeaders(),'Content-Type':'text/html; charset=utf-8','Content-Security-Policy':"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'"}});
 const {p,session,digest}=await formSession(request,env,{channels:['telegram_diary','desktop_diary'],requireProof:true}),user=session.user_id;
 if(Object.hasOwn(p,'user_id')||Object.hasOwn(p,'url')||Object.hasOwn(p,'school'))throw new RequestError(400,'Недопустимые поля запроса.');
 if(path==='/diary/status')return json(await diaryView(env,user));
 if(path==='/diary/connect'){
  let login=p.login,password=p.password,saved=null;
  if(p.use_existing===true){
   const owner=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='user_id'").first())?.value||'null');
   if(user!==owner||!env.GRADE_LOGIN||!env.GRADE_PASSWORD)throw new RequestError(403,'Импорт недоступен.');
   login=env.GRADE_LOGIN;password=env.GRADE_PASSWORD;saved=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_session'").first())?.value||'null');
  }
  if(typeof login!=='string'||!login.trim()||login.length>128||typeof password!=='string'||!password||password.length>256||p.consent!==true)throw new RequestError(400,'Введите логин, пароль и согласие на обработку.');
  const c=await siteConfig(env);login=login.trim();await attempt(env,'user:'+user);await attempt(env,await loginScope(env,login));
  const lock=await q(env,'UPDATE connection_sessions SET used=2 WHERE token_hash=? AND used=0 AND expires>=?',digest,now()).run();if(!lock.meta.changes)throw new RequestError(409,'Вход уже выполняется.');
  try{
   const client=schoolFactory({...env,GRADE_LOGIN:login,GRADE_PASSWORD:password},c);await client.authorize(saved);
   const generation=crypto.randomUUID(),secret=await encrypt({user_id:user,login,password,...c},env.CREDENTIAL_KEY),sessionSaved=await encrypt({user_id:user,generation,payload:await client.saved()},env.CREDENTIAL_KEY);
   const options=JSON.stringify({enabled:true,ai_brief:p.ai_brief!==false,five_weight:'10',site_url:c.url}),t=now();
   await env.DB.batch([q(env,'DELETE FROM diary_outbox WHERE user_id=?',user),q(env,'DELETE FROM diary_history WHERE user_id=?',user),q(env,'DELETE FROM diary_state WHERE user_id=?',user),q(env,'INSERT OR REPLACE INTO diary_connections VALUES(?,?,?,?,?,?,?)',user,secret,sessionSaved,options,t,t,generation),q(env,'INSERT INTO diary_state(user_id,notifications) VALUES(?,?)',user,p.notifications===false?0:1),q(env,'UPDATE connection_sessions SET used=1 WHERE token_hash=? AND used=2',digest)]);
   let queued=false;try{queued=await enqueueDiary(env,user,true);}catch{/* Saved login remains valid; manual retry is available. */}
   return sessionReply(env,user,session.channel,{ok:true,queued,...await diaryView(env,user)});
  }catch(e){await q(env,'UPDATE connection_sessions SET used=0 WHERE token_hash=? AND used=2',digest).run();if(e instanceof RequestError)throw e;throw new RequestError(400,messages[e.code]||messages.unavailable);}
 }
 const row=await diaryConnection(env,user);if(!row)throw new RequestError(404,'Дневник ещё не подключён.');
 if(!['/diary/settings','/diary/check','/diary/disconnect'].includes(path))throw new RequestError(404,'Не найдено.');
 if(path==='/diary/disconnect'&&p.confirm!=='DELETE_MY_DIARY')throw new RequestError(400,'Подтвердите удаление своего дневника.');
 if(path==='/diary/settings'&&(!['boolean'].includes(typeof p.notifications)||typeof p.ai_brief!=='boolean'||typeof p.enabled!=='boolean'))throw new RequestError(400,'Некорректные настройки.');
 const next=await rotate(env,digest,session);
 if(path==='/diary/disconnect'){
  await env.DB.batch([q(env,'DELETE FROM diary_outbox WHERE user_id=?',user),q(env,'DELETE FROM diary_history WHERE user_id=?',user),q(env,'DELETE FROM diary_state WHERE user_id=?',user),q(env,'DELETE FROM diary_connections WHERE user_id=?',user)]);
 }else if(path==='/diary/settings'){
  const options={...JSON.parse(row.settings),enabled:p.enabled,ai_brief:p.ai_brief};await env.DB.batch([q(env,'UPDATE diary_connections SET settings=?,updated=? WHERE user_id=? AND generation=?',JSON.stringify(options),now(),user,row.generation),q(env,'UPDATE diary_state SET notifications=? WHERE user_id=?',p.notifications?1:0,user),...(p.notifications?[]:[q(env,"UPDATE diary_outbox SET state='suppressed' WHERE user_id=? AND state='pending'",user)])]);
 }else await enqueueDiary(env,user,true);
 return json({ok:true,session:next,proof:await formProof(env,next),...await diaryView(env,user)});
}
export async function enqueueDiary(env,user,manual=false){
 const row=await diaryConnection(env,user);if(!row)return false;
 if(!manual&&JSON.parse(row.settings).enabled===false)return false;
 const state=await q(env,'SELECT queued,lease_until,blocked,last_attempt,retry_after FROM diary_state WHERE user_id=?',user).first();
 if(!state||state.queued||state.blocked||state.lease_until>=now()||state.retry_after>now()||state.last_attempt>=(manual?now()-60:Math.floor(now()/3600)*3600))return false;
 if(manual)await attempt(env,'check:'+user,'Ручная проверка доступна до 5 раз в час. Автоматические проверки сохраняются.');
 const requestToken=crypto.randomUUID(),changed=await q(env,'UPDATE diary_state SET queued=1,last_attempt=?,request_token=? WHERE user_id=? AND queued=0 AND lease_until<? AND blocked=0 AND retry_after<=? AND last_attempt<?',now(),requestToken,user,now(),now(),manual?now()-60:Math.floor(now()/3600)*3600).run();
 if(!changed.meta.changes)return false;
 try{await queue(env).send({diary_check:user,generation:row.generation,check_token:requestToken});}catch{await q(env,'UPDATE diary_state SET queued=0 WHERE user_id=? AND request_token=?',user,requestToken).run();throw new RequestError(503,'Не удалось поставить проверку в очередь.');}return true;
}
export async function diaryScheduled(env){
 await q(env,'UPDATE diary_state SET queued=0,request_token=NULL WHERE queued=1 AND last_attempt<? AND lease_until<?',now()-900,now()).run();
 const pending=await q(env,"SELECT DISTINCT user_id FROM diary_outbox WHERE state='pending'").all();for(const row of pending.results)await queue(env).send({diary_delivery:row.user_id});
 if(!automaticDue(now()))return;
 const rows=await q(env,"SELECT user_id FROM diary_connections WHERE json_extract(settings,'$.enabled')<>0 ORDER BY user_id").all();
 for(const row of rows.results)await enqueueDiary(env,row.user_id);
 await q(env,'DELETE FROM diary_attempts WHERE reset<?',now()).run();
}
function averages(snapshot){return JSON.stringify((snapshot?.subjects||[]).map(s=>[s.name,gradeStats(s).weighted||s.official_weighted,s.finals]));}
export async function diaryCheck(env,user,generation,{schoolFactory=(env,c)=>new GradeSchool(env,c),checkToken=null}={}){
 const row=await diaryConnection(env,user);if(!row||row.generation!==generation)return;
 const lease=crypto.randomUUID(),claim=await q(env,'UPDATE diary_state SET lease=?,lease_until=?,queued=0 WHERE user_id=? AND lease_until<? AND blocked=0 AND (? IS NULL OR (queued=1 AND request_token=?))',lease,now()+600,user,now(),checkToken,checkToken).run();if(!claim.meta.changes)return;
 const valid='EXISTS(SELECT 1 FROM diary_state WHERE user_id=? AND lease=? AND lease_until>?) AND EXISTS(SELECT 1 FROM diary_connections WHERE user_id=? AND generation=?)',args=()=>[user,lease,now(),user,generation];
 try{
  const credentials=await decrypt(row.secret,env.CREDENTIAL_KEY);if(credentials.user_id!==user)throw new SchoolError('manual_login');
  let saved=null;if(row.session){const scoped=await decrypt(row.session,env.CREDENTIAL_KEY);if(scoped.user_id!==user||scoped.generation!==generation)throw new SchoolError('manual_login');saved=scoped.payload;}
  const client=schoolFactory({...env,GRADE_LOGIN:credentials.login,GRADE_PASSWORD:credentials.password},{url:credentials.url,school:credentials.school});await client.authorize(saved);const snapshot=await client.snapshot();
  if(snapshot?.complete!==true||!Array.isArray(snapshot.subjects)||!snapshot.subjects.length||JSON.stringify(snapshot).length>500000)throw new SchoolError('incomplete_report');
  const state=await q(env,'SELECT * FROM diary_state WHERE user_id=?',user).first();if(!state||state.lease!==lease)return;
  const previous=state.snapshot?JSON.parse(state.snapshot):null,delta=gradeChanges(previous,snapshot),revision=state.revision+(delta.length?1:0),names=new Set(delta.map(d=>d.subject)),selected=previous?{...snapshot,subjects:snapshot.subjects.filter(s=>names.has(s.name))}:snapshot;
  const report=gradeReport(selected,delta,false,'10',previous),notify=delta.length&&(!previous||averages(previous)!==averages(snapshot)),t=now(),session=await encrypt({user_id:user,generation,payload:await client.saved()},env.CREDENTIAL_KEY);
  const queries=[q(env,`UPDATE diary_state SET snapshot=?,revision=?,checked=?,error=NULL WHERE user_id=? AND ${valid}`,JSON.stringify(snapshot),revision,t,user,...args()),q(env,`UPDATE diary_connections SET session=? WHERE user_id=? AND ${valid}`,session,user,...args())];
  if(delta.length)queries.push(q(env,`INSERT OR IGNORE INTO diary_history SELECT ?,?,?,?,?,? WHERE ${valid}`,user,revision,JSON.stringify(snapshot),JSON.stringify(delta),report,t,...args()));
  if(notify&&state.notifications)split(report,3800).forEach((text,i)=>queries.push(q(env,`INSERT OR IGNORE INTO diary_outbox(id,user_id,revision,text,created) SELECT ?,?,?,?,? WHERE ${valid}`,user+':'+generation+':'+revision+':'+i,user,revision,text,t,...args())));
  queries.push(q(env,`DELETE FROM diary_history WHERE user_id=? AND revision<? AND ${valid}`,user,revision-49,...args()),q(env,'UPDATE diary_state SET lease=NULL,lease_until=0 WHERE user_id=? AND lease=?',user,lease));await env.DB.batch(queries);
  if(state.revision===0){
   const owner=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='user_id'").first())?.value||'null');
   if(user===owner){const oldRow=await q(env,"SELECT value FROM settings WHERE key='grade'").first(),old=JSON.parse(oldRow?.value||'{}');
    const success='EXISTS(SELECT 1 FROM diary_connections c JOIN diary_state s ON s.user_id=c.user_id WHERE c.user_id=? AND c.generation=? AND s.checked>=?)';
    await env.DB.batch([q(env,`UPDATE settings SET value=? WHERE key='grade' AND value=? AND ${success}`,JSON.stringify({...old,enabled:false,config_revision:(old.config_revision||0)+1}),oldRow.value,user,generation,t),q(env,`INSERT OR REPLACE INTO settings SELECT 'diary_owner_migrated','true' WHERE ${success} AND json_extract((SELECT value FROM settings WHERE key='grade'),'$.enabled')=0`,user,generation,t)]);
   }
  }
  if(notify)await queue(env).send({diary_delivery:user});
 }catch(e){
  const code=Object.hasOwn(messages,e.code)?e.code:'unavailable';await q(env,'UPDATE diary_state SET error=?,blocked=?,retry_after=?,lease=NULL,lease_until=0 WHERE user_id=? AND lease=?',code,['manual_login','session_expired'].includes(code)?1:0,code==='report_limit'?now()+1800:0,user,lease).run();
  if(['manual_login','session_expired'].includes(code)){
   await q(env,"INSERT OR IGNORE INTO diary_outbox(id,user_id,revision,text,created) SELECT ?,?,0,?,? WHERE EXISTS(SELECT 1 FROM diary_connections WHERE user_id=? AND generation=?) AND EXISTS(SELECT 1 FROM diary_state WHERE user_id=? AND notifications=1 AND blocked=1)",'auth:'+user+':'+generation+':'+code,user,'Дневник: нужен повторный вход. Откройте /diary. Автоматические попытки входа остановлены.',now(),user,generation,user).run();await queue(env).send({diary_delivery:user});
  }
 }
}
export async function diaryDeliver(env,user,telegram,localSummary=null){
 const connection=await diaryConnection(env,user);if(!connection)return;
 const state=await q(env,'SELECT notifications FROM diary_state WHERE user_id=?',user).first();if(!state?.notifications)return;
 await q(env,"UPDATE diary_outbox SET state='uncertain' WHERE user_id=? AND state='sending' AND created<?",user,now()-600).run();
 const rows=await q(env,"SELECT * FROM diary_outbox WHERE user_id=? AND state='pending' ORDER BY created,id LIMIT 30",user).all();
 for(const row of rows.results){
  let text=row.text;
  if(localSummary&&row.revision>0&&JSON.parse(connection.settings).ai_brief!==false&&!row.ai_attempted&&new TextEncoder().encode(text).length<3000){
   const claim=await q(env,"UPDATE diary_outbox SET ai_attempted=1 WHERE id=? AND user_id=? AND state='pending' AND ai_attempted=0",row.id,user).run();
   if(claim.meta.changes)try{const candidate=await localSummary(text);if(typeof candidate==='string'&&candidate.replace(/\s+/g,' ').trim()===text.replace(/\s+/g,' ').trim())text=candidate;}catch{}
  }
  const claimed=await q(env,"UPDATE diary_outbox SET state='sending',attempts=attempts+1 WHERE id=? AND user_id=? AND state='pending' AND EXISTS(SELECT 1 FROM diary_state WHERE user_id=? AND notifications=1) AND EXISTS(SELECT 1 FROM diary_connections WHERE user_id=? AND generation=?)",row.id,user,user,user,connection.generation).run();if(!claimed.meta.changes)continue;
  try{const sent=await telegram(env,'sendMessage',{chat_id:user,text});await q(env,"UPDATE diary_outbox SET state='sent',message_id=? WHERE id=? AND user_id=?",sent.message_id,row.id,user).run();}
  catch{await q(env,"UPDATE diary_outbox SET state='uncertain' WHERE id=? AND user_id=?",row.id,user).run();}
 }
}
export async function diaryCommand(env,m,name){
 const user=m.from.id;if(m.chat.type!=='private'||m.chat.id!==user)return 'Дневник доступен в личном чате с ботом.';
 const row=await diaryConnection(env,user);if(!row)return 'Подключите свой дневник: /diary.';
 const view=await diaryView(env,user),state=await q(env,'SELECT snapshot FROM diary_state WHERE user_id=?',user).first(),snapshot=state.snapshot?JSON.parse(state.snapshot):null;
 name=({g1:'gc',g2:'g',g3:'ga',g4:'gu',g5:'gh',g6:'gn',g7:'gs'})[name]||name;
 if(name==='gu'){try{return await enqueueDiary(env,user,true)?'Проверка добавлена в очередь.':'Проверка уже выполняется, недавно запрашивалась или дневник попросил подождать. Если нужен вход — /diary.';}catch(e){if(e instanceof RequestError)return e.message;throw e;}}
 if(name==='gn'){await env.DB.batch([q(env,'UPDATE diary_state SET notifications=? WHERE user_id=?',view.notifications?0:1,user),...(view.notifications?[q(env,"UPDATE diary_outbox SET state='suppressed' WHERE user_id=? AND state='pending'",user)]:[])]);return 'Уведомления: '+(view.notifications?'выкл.':'вкл.');}
 if(name==='gs')return 'Мой дневник\nАвтоматически: '+view.schedule+'\nУведомления: '+(view.notifications?'вкл.':'выкл.')+'\nПоследняя проверка: '+(view.checked?new Date(view.checked*1000).toLocaleString('ru-RU',{timeZone:'Europe/Moscow'})+' МСК':'ещё не было')+(view.error?'\n'+view.error:'');
 if(name==='gm')return '/g1 изменения · /g2 ниже 4,5 · /g3 все\n/g4 проверить · /g5 история · /g6 уведомления · /g7 состояние';
 if(!snapshot)return view.error||'Оценки ещё загружаются. /g7 — состояние.';
 if(['g','ga'].includes(name))return gradeReport(snapshot,[],name==='ga');
 if(name==='gc')return view.history[0]?.report||'Изменений ещё нет.';
 return view.history.map(h=>h.report).join('\n\n')||'Изменений ещё нет.';
}
