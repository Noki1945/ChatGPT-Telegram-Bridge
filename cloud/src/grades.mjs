import {automaticDue,nextSlot} from './grade_schedule.mjs';
import {split,encrypt,decrypt} from './core.mjs';
import {GradeSchool,SchoolError} from './grade_school.mjs';
const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args);
const now=()=>Date.now()/1000;
const settings=async env=>JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade'").first())?.value||'{}');
const put=async(env,key,value)=>q(env,'INSERT OR REPLACE INTO settings VALUES(?,?)',key,JSON.stringify(value)).run();
const ALIASES={g1:'gc',g2:'g',g3:'ga',g4:'gu',g5:'gh',g6:'gn',g7:'gs'};
export const GRADE_HELP='Оценки — меню:\n/g1 — Что изменилось\n/g2 — Ниже 4,5\n/g3 — Все оценки\n/g4 — Проверить сейчас\n/g5 — История\n/g6 — Уведомления вкл/выкл\n/g7 — Состояние\n/gm — Это меню';
export const GRADE_COMMANDS=['g','ga','gc','gu','gh','gn','gs','gm',...Object.keys(ALIASES)];
const scale=1000000n;
function fixed(v){const s=String(v).replace(',','.');if(!/^\d+(?:\.\d{1,6})?$/.test(s))throw new SchoolError('incomplete_report');const [a,b='']=s.split('.');return BigInt(a)*scale+BigInt(b.padEnd(6,'0'));}
function rounded(n,d){if(!d)return null;return String((n*100n+d/2n)/d/100n)+'.'+String((n*100n+d/2n)/d%100n).padStart(2,'0');}
export function gradeStats(s,weight='10'){
 const marks=s.marks.filter(m=>/^[1-5]$/.test(String(m.value))),known=marks.length>0&&marks.every(m=>m.weight!==null&&m.weight!==undefined);
 let points=0n,w=0n;for(const m of marks)if(known){const v=fixed(m.weight);if(v<=0n)throw new SchoolError('incomplete_report');w+=v;points+=BigInt(m.value)*v;}
 const future=fixed(weight);if(future<=0n)throw new SchoolError('incomplete_report');const missing=45n*w-10n*points,needed=known?Number(missing<=0n?0n:(missing+5n*future-1n)/(5n*future)):null;
 const weighted=known?rounded(points,w):null,official=s.official_weighted;
 const discrepancy=known&&official!==null&&official!==undefined?((points*scale-w*fixed(official))<0n?-(points*scale-w*fixed(official)):(points*scale-w*fixed(official)))*200n>w*scale:false;
 return {weighted,needed,known_weights:known,mean:marks.length?rounded(marks.reduce((a,m)=>a+BigInt(m.value),0n),BigInt(marks.length)):null,
  below:known?10n*points<45n*w:official!==null&&official!==undefined&&fixed(official)<4500000n,discrepancy};
}
function signature(m){const {set_date,id,...data}=m;return JSON.stringify(Object.entries(data).sort());}
export function gradeChanges(previous,current){
 if(!previous||previous.period!==current.period)return [{kind:'baseline',subject:'',before:null,after:null}];
 const a=new Map(previous.subjects.flatMap(s=>s.marks.map(m=>[m.key,{name:s.name,mark:m}]))),b=new Map(current.subjects.flatMap(s=>s.marks.map(m=>[m.key,{name:s.name,mark:m}]))),out=[];
 for(const key of [...new Set([...a.keys(),...b.keys()])].sort()){const x=a.get(key),y=b.get(key);if(x&&y&&x.name===y.name&&signature(x.mark)===signature(y.mark))continue;out.push({kind:!x?'new':!y?'deleted':'corrected',subject:(y||x).name,before:x?.mark||null,after:y?.mark||null});}
 for(const s of current.subjects){const old=previous.subjects.find(x=>x.name===s.name);if(old&&(old.official_weighted!==s.official_weighted||JSON.stringify(old.finals)!==JSON.stringify(s.finals)))out.push({kind:'summary',subject:s.name,before:null,after:null});}
 return out;
}
const fmt=x=>x===null?'н/д':String(x).replace('.',',');
function gradeModel(catalog){
 const eligible=catalog.map(m=>({...m,efforts:(m.supported_reasoning_levels||[]).map(l=>typeof l==='string'?l:l.effort||l.reasoning_effort)})).filter(m=>['none','minimal','low'].some(e=>m.efforts.includes(e)));
 const selected=eligible.find(m=>m.slug==='gpt-6-luna')||eligible.filter(m=>/luna|nano|mini/.test(m.slug)).sort((a,b)=>(a.pricing?.output??Infinity)-(b.pricing?.output??Infinity)||a.slug.localeCompare(b.slug))[0];
 return selected?{slug:selected.slug,effort:['none','minimal','low'].find(e=>selected.efforts.includes(e))}:null;
}
export async function gradeModelProbe(env,models,token){
 try{
  if(!(await settings(env)).ai_brief){await put(env,'grade_selected_model',{state:'template',reason:'hard_output_limit_unsupported'});return;}
  const selected=gradeModel(await models(env,true));if(!selected)throw new SchoolError('model_unavailable');
  const {response:r,answer:response,text}=await modelResponse(env,token,{model:selected.slug,reasoning:{effort:selected.effort},store:false,stream:true,instructions:'Ответь только словом готово.',input:[{role:'user',content:'Проверка краткой сводки.'}]});
  await put(env,'grade_selected_model',{...selected,state:r.ok&&text?'verified':'failed',http:r.status,code:response.error?.code,param:response.error?.param,output_limit:'instruction_only'});
 }catch{await put(env,'grade_selected_model',{state:'failed'});}
}
async function modelResponse(env,token,body){
 const response=await fetch('https://api.openai.com/v1/responses',{method:'POST',headers:{Authorization:'Bearer '+await token(env),'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(60000)});
 if(!response.ok)return {response,answer:await response.json(),text:''};
 const reader=response.body.getReader(),decoder=new TextDecoder();let raw='',size=0;
 try{while(true){const {value,done}=await reader.read();if(done)break;size+=value.length;if(size>256000)throw new SchoolError();raw+=decoder.decode(value,{stream:true});}}finally{await reader.cancel();}
 let answer={},text='';for(const block of raw.split(/\r?\n\r?\n/)){const data=block.split(/\r?\n/).filter(l=>l.startsWith('data:')).map(l=>l.slice(5).trimStart()).join('\n');if(!data||data==='[DONE]')continue;const event=JSON.parse(data);if(event.type==='response.completed')answer=event.response;}
 if(answer.status==='completed'||answer.output)text=(answer.output||[]).flatMap(o=>o.content||[]).filter(p=>p.type==='output_text').map(p=>p.text).join('');
 return {response,answer,text};
}
export function gradeMark(mark){const digits='₀₁₂₃₄₅₆₇₈₉';return String(mark.value)+String(mark.weight??'?').replace(/[0-9]/g,n=>digits[Number(n)]).replace(/[.,]/g,'‚');}
export function gradeReport(snapshot,delta=[],all=false,weight='10',previous=null){
 const lines=[];if(delta.some(d=>d.kind==='baseline'))lines.push('Стартовый отчёт');
 const running=new Map((previous?.subjects||[]).map(s=>[s.name,{...s,marks:[...s.marks]}]));
 if(delta.some(d=>d.kind!=='baseline')){lines.push('Изменения:');for(const d of delta.filter(x=>x.kind!=='baseline')){let text=d.kind==='summary'?'изменён средний балл или итог':!d.before?'+'+gradeMark(d.after):!d.after?'удалена '+gradeMark(d.before):gradeMark(d.before)+' → '+gradeMark(d.after);if(d.kind==='new'&&running.has(d.subject)){const old=running.get(d.subject),next={...old,marks:[...old.marks,d.after]};text+=' | ср. '+fmt(gradeStats(old,weight).weighted)+' → '+fmt(gradeStats(next,weight).weighted);running.set(d.subject,next);}lines.push(d.subject+': '+text);}}
 lines.push(all?'Все оценки:':'Ниже 4,5:');let selected=0;
 for(const s of snapshot.subjects){const st=gradeStats(s,weight);if(!all&&!st.below)continue;selected++;const needed=st.needed===null?'?':st.needed,future=gradeMark({value:5,weight});let text=s.name+': '+fmt(st.weighted||s.official_weighted)+' | до 4,5: '+needed+' × '+future;if(all){const marks=s.marks.map(gradeMark).join(' ')||'нет оценок';text=s.name+': '+marks+'\nср. '+fmt(st.weighted||s.official_weighted)+' | до 4,5: '+needed+' × '+future+' | обычный ср. '+fmt(st.mean);const finals=s.finals?.filter(Boolean);if(finals?.length)text+=' | итоги: '+finals.join(', ');}if(!st.known_weights&&s.marks.length)text+=' | веса не подтверждены';if(st.discrepancy)text+=' | в дневнике '+fmt(s.official_weighted)+' — расхождение';lines.push(text);}
 if(!selected)lines.push('Нет.');if(all&&snapshot.warnings?.length)lines.push(snapshot.warnings.join('; '));return lines.join('\n');
}
export async function gradeState(env,limit=3){
 const state=await q(env,'SELECT * FROM grade_state WHERE id=1').first(),c=await settings(env);
 const history=(await q(env,'SELECT * FROM grade_history ORDER BY revision DESC LIMIT ?',limit).all()).results.map(h=>({...h,snapshot:JSON.parse(h.snapshot),changes:JSON.parse(h.changes),averages:JSON.parse(h.averages)}));
 const model=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_selected_model'").first())?.value||'null');
 const diagnostic=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_diagnostic'").first())?.value||'null');
 const desktopLast=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_desktop_last'").first())?.value||'0');
 const lease=await q(env,'SELECT token,expires FROM grade_lease WHERE id=1').first();
 const attempt=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_last_attempt'").first())?.value||'null');
 const active=c.mode==='cloud'?'cloud':c.mode==='desktop'?(Date.now()-desktopLast<90000?'desktop':'offline'):(Date.now()-desktopLast<90000?'desktop':'cloud');
 const cooldown=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_reports_after'").first())?.value||'0');
 return {...state,next_check:automaticDue(now(),attempt)?Math.floor(now()/3600)*3600:nextSlot(now()),quota_alerts_configured:!!(env.CLOUDFLARE_ANALYTICS_TOKEN&&env.CLOUDFLARE_ACCOUNT_ID),snapshot:state.snapshot?JSON.parse(state.snapshot):null,...c,reports_after:Math.max(c.reports_after||0,cooldown),config_revision:c.config_revision||0,last_attempt:attempt,active_executor:active,checking:!!(lease.token&&lease.expires>now()),history,model,diagnostic,pending:(await q(env,"SELECT COUNT(*) AS n FROM grade_outbox WHERE status IN ('pending','uncertain','sending')").first()).n};
}
async function claim(env,force=false){
 const state=await gradeState(env,0);if(!state.enabled||(!force&&(state.next_check>now()||!automaticDue(now(),state.last_attempt)))||state.reports_after>now())return null;
 const token=crypto.randomUUID(),r=await q(env,'UPDATE grade_lease SET token=?,expires=? WHERE id=1 AND expires<?',token,now()+600,now()).run();
 if(!r.meta.changes)return null;await put(env,'grade_last_attempt',now());return {token,snapshot:state.snapshot};
}
export async function gradeCommit(env,token,snapshot,schoolSession=null){
 if(!snapshot||snapshot.complete!==true||!Array.isArray(snapshot.subjects)||!snapshot.subjects.length||JSON.stringify(snapshot).length>500000)throw new SchoolError('incomplete_report');
 const state=await gradeState(env),lease=await q(env,'SELECT * FROM grade_lease WHERE id=1').first();if(lease.token!==token||lease.expires<=now())throw new SchoolError('lease_lost');
 // Preserve known publication dates when the cloud API cannot supply them.
 const dates=new Map(state.snapshot?.subjects.flatMap(s=>s.marks.map(m=>[m.key,m]))||[]);
 for(const s of snapshot.subjects)for(const m of s.marks){const old=dates.get(m.key);if(!m.set_date&&old?.value===m.value&&old?.lesson_date===m.lesson_date)m.set_date=old.set_date;}
 const delta=gradeChanges(state.snapshot,snapshot),revision=state.revision+(delta.length?1:0),text=gradeReport(snapshot,delta,false,state.five_weight||'10',state.snapshot),checked=now();
 // Align to the Cron grid; finish-time+900 would accidentally skip every other tick.
 const interval=Math.max(900,Number(state.interval)||900),nextCheck=nextSlot(lease.expires-600);
 const valid='EXISTS(SELECT 1 FROM grade_lease WHERE id=1 AND token=?)',queries=[q(env,`UPDATE grade_state SET snapshot=?,revision=?,checked=?,next_check=?,error=NULL WHERE id=1 AND revision=? AND ${valid}`,JSON.stringify(snapshot),revision,checked,nextCheck,state.revision,token)];
 if(delta.length){queries.push(q(env,`INSERT OR IGNORE INTO grade_history SELECT ?,?,?,?,?,? WHERE ${valid}`,revision,JSON.stringify(snapshot),JSON.stringify(delta),text,JSON.stringify(Object.fromEntries(snapshot.subjects.map(s=>[s.name,gradeStats(s,state.five_weight||'10')]))),checked,token));if(state.notifications)split(text,3800).forEach((part,index)=>queries.push(q(env,`INSERT OR IGNORE INTO grade_outbox(id,revision,part,text) SELECT ?,?,?,? WHERE ${valid}`,revision+':'+index,revision,index,part,token)));}
 if(schoolSession){queries.push(q(env,`INSERT OR REPLACE INTO settings SELECT ?,? WHERE ${valid}`,'grade_session',JSON.stringify(await encrypt(schoolSession,env.CREDENTIAL_KEY)),token));queries.push(q(env,`INSERT OR REPLACE INTO settings SELECT ?,? WHERE ${valid}`,'grade_blocked','false',token));}
 queries.push(q(env,'UPDATE grade_lease SET token=NULL,expires=0 WHERE token=?',token));await env.DB.batch(queries);
 if(delta.length)await env.JOBS.send({grade_delivery:true});
 return gradeState(env);
}
async function fail(env,token,error){
 if(!['manual_login','session_expired','incomplete_report','unavailable'].includes(error))error='unavailable';
 const queries=[];
 if(error==='manual_login')queries.push(q(env,"INSERT INTO grade_outbox(id,revision,part,text) SELECT ?,0,0,? WHERE EXISTS(SELECT 1 FROM grade_lease WHERE token=?) AND EXISTS(SELECT 1 FROM grade_state WHERE error IS NULL OR error<>?)",'auth:'+crypto.randomUUID(),'Grade Monitor: нужен ручной вход в дневник. Откройте раздел «Оценки» в приложении. Попытки авторизации остановлены.',token,error));
 queries.push(q(env,'UPDATE grade_state SET error=?,next_check=? WHERE id=1 AND EXISTS(SELECT 1 FROM grade_lease WHERE token=?)',error,nextSlot(now()),token),q(env,'UPDATE grade_lease SET token=NULL,expires=0 WHERE token=?',token));await env.DB.batch(queries);
 if(error==='manual_login')await env.JOBS.send({grade_delivery:true});
}
export async function gradeEndpoint(request,env,host){
 const auth=request.headers.get('Authorization'),admin=!!env.ADMIN_SECRET&&auth==='Bearer '+env.ADMIN_SECRET,desktop=!!env.DESKTOP_SECRET&&auth==='Bearer '+env.DESKTOP_SECRET;
 if(!admin&&!desktop)return {status:401,body:{error:'Unauthorized'}};
 if(request.method!=='POST')return {status:405,body:{error:'POST required'}};
 const action=new URL(request.url).pathname.split('/').at(-1),p=await request.json(),gradeRow=await q(env,"SELECT value FROM settings WHERE key='grade'").first();let c=JSON.parse(gradeRow?.value||'{}');
 if(action==='state'){
  if(desktop&&p.monitor)await put(env,'grade_desktop_last',Date.now());
  const revision=(await q(env,'SELECT revision FROM grade_state WHERE id=1').first()).revision;
  const result=await gradeState(env,p.since===revision?0:3);
  if(p.since===revision)delete result.snapshot;
  result.force=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_force'").first())?.value||'false');
  return {body:result};
 }
 if(action==='configure'){
  if(p.expected_revision!==undefined&&p.expected_revision!==(c.config_revision||0))return {status:409,body:{error:'Settings changed; reload before saving',current:c}};
  if(!['auto','desktop','cloud'].includes(p.mode)||typeof p.enabled!=='boolean'||!(Number(p.interval)>=900&&Number(p.interval)<=86400)||!(Number(p.five_weight)>0&&Number(p.five_weight)<=10000))return {status:400,body:{error:'Invalid settings'}};
  if(p.url!==undefined){try{const u=new URL(p.url);if(u.protocol!=='https:'||u.pathname!=='/'||u.search||u.hash||u.username||u.password)throw Error();}catch{return {status:400,body:{error:'HTTPS diary URL required'}};}}
  c={...c,enabled:p.enabled,mode:p.mode,interval:3600,schedule:"moscow_hourly",five_weight:String(p.five_weight),school:p.school,url:p.url||c.url||'https://sgo.spb-school.gazprom.ru',ai_brief:p.ai_brief===undefined?!!c.ai_brief:!!p.ai_brief};
  const owner=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='user_id'").first())?.value||'null');
  if(!Number.isSafeInteger(owner)||owner<=0)return {status:400,body:{error:'Positive owner User ID required'}};
  if(c.owner&&c.owner!==owner)return {status:409,body:{error:'Grade owner changed; reset explicitly'}};
  c.owner=owner;
  if(admin&&p.reports_after!==undefined)c.reports_after=Number(p.reports_after)||0;
  if(admin&&p.resume===true)await put(env,'grade_blocked',false);
  c.config_revision=(c.config_revision||0)+1;
  const updated=gradeRow?await q(env,"UPDATE settings SET value=? WHERE key='grade' AND value=?",JSON.stringify(c),gradeRow.value).run():await q(env,"INSERT OR IGNORE INTO settings VALUES('grade',?)",JSON.stringify(c)).run();
  if(!updated.meta.changes)return {status:409,body:{error:'Settings changed; reload before saving'}};
  return {body:{ok:true,settings:c,config_revision:c.config_revision}};
 }
 if(action==='model-probe'&&admin){await env.JOBS.send({grade_probe:true});return {body:{queued:true}};}
 if(action==='check'){await put(env,'grade_force',true);await env.JOBS.send({grade:true,force:true});return {body:{queued:true}};}
 if(action==='claim'){
  if(!desktop||c.mode==='cloud')return {body:{token:null}};await put(env,'grade_desktop_last',Date.now());
  const force=p.force||(await q(env,"SELECT value FROM settings WHERE key='grade_force'").first())?.value==='true';
  const lease=await claim(env,force);if(lease){await put(env,'grade_force',false);const saved=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_session'").first())?.value||'null');if(saved)lease.school_session=await decrypt(saved,env.CREDENTIAL_KEY);}return {body:lease||{token:null}};
 }
 if(action==='commit'){
  const result=await gradeCommit(env,p.token,p.snapshot,p.school_session);
  return {body:result};
 }
 if(action==='fail'){if(p.reports_after>now()&&p.reports_after<now()+7200)await put(env,'grade_reports_after',p.reports_after);await fail(env,p.token,p.error);return {body:{ok:true}};}
 return {status:404,body:{error:'Not found'}};
}
export function gradeStatusText(state,time=now()){
 const stamp=v=>v?new Date(v*1000).toLocaleString('ru-RU',{timeZone:'Europe/Moscow'})+' МСК':'ещё не было';
 const executor={desktop:'компьютер',cloud:'облако',offline:'компьютер не на связи'}[state.active_executor]||'не подтверждён';
 let next=Math.max(state.next_check||0,state.reports_after||0);if(next<time&&!automaticDue(time))next=nextSlot(time);const stale=!state.checked||(automaticDue(time)&&time-state.checked>7200);
 const lines=[`Мониторинг: ${state.enabled?'вкл':'выкл'} | обработчик: ${executor}`,'Последняя успешная: '+stamp(state.checked),'Последняя попытка: '+stamp(state.last_attempt),'Следующая: '+(next?stamp(next):'после запуска')];
 if(state.checking)lines.push('Сейчас выполняется проверка.');else if(state.enabled&&next&&time>next+120)lines.push('Проверка задерживается.');
 lines.push('Автоматически: 09:00–17:00 МСК каждый час. В остальное время — /g4.');
 if(state.quota_alerts_configured===false)lines.push('Квоты Cloudflare: нужен ключ Analytics Read для предупреждений.');
 if(state.enabled&&stale)lines.push(state.checked?'⚠ Данные устарели.':'⚠ Оценки ещё не получены.');
 if(state.reports_after>time)lines.push('Пауза: дневник ограничил запросы отчётов.');
 const errors={manual_login:'Нужен ручной вход в дневник.',incomplete_report:'Неполный отчёт: прежние оценки сохранены.',session_expired:'Сессия истекла.',unavailable:'Дневник или соединение недоступны.'};
 if(state.error)lines.push(errors[state.error]||'Проверка не завершена.');
 lines.push(`Уведомления: ${state.notifications?'вкл':'выкл'} | ожидают: ${state.pending||0}`);return lines.join('\n');
}
export async function gradeCommand(env,m,c,cmd){
 if(m.chat.type!=='private'||m.chat.id!==c.user_id||m.from?.id!==c.user_id||m.sender_chat)return 'Оценки доступны только владельцу в личном чате бота.';
 const state=await gradeState(env);let name=cmd[0];
 if(state.owner&&state.owner!==c.user_id)return 'Владелец Grade Monitor не совпадает с владельцем бота. Требуется настройка в приложении.';
 if(name==='gm')return GRADE_HELP;
 if(name==='g'&&/^[1-7]$/.test(cmd[1].trim()))name='g'+cmd[1].trim();
 else if(name==='g'&&!cmd[1].trim())name='gc';
 name=ALIASES[name]||name;
 if(name==='gn'){const arg=cmd[1].trim(),value=['on','off'].includes(arg)?arg==='on':!state.notifications;await q(env,'UPDATE grade_state SET notifications=? WHERE id=1',value?1:0).run();if(!value)await q(env,"UPDATE grade_outbox SET status='muted' WHERE status='pending'").run();return 'Уведомления '+(value?'включены.':'выключены. Мониторинг и история сохраняются.');}
 if(name==='gu'){await put(env,'grade_force',true);await env.JOBS.send({grade:true,force:true});return 'Проверка запрошена. /gs — состояние; отчёт придёт при изменениях.';}
 if(name==='gs')return gradeStatusText(state);
 if(!state.snapshot)return 'Данные ещё не загружены. /gu — проверить, /gs — состояние.';
 if(['g','ga'].includes(name))return gradeReport(state.snapshot,[],name==='ga',state.five_weight||'10');
 if(name==='gc'){const delta=(state.history[0]?.changes||[]).filter(d=>d.kind!=='baseline');return (delta.length?'':'Изменений оценок пока нет.\n')+gradeReport(state.snapshot,delta,false,state.five_weight||'10');}
 return state.history.slice(0,name==='gc'?1:5).map(h=>gradeReport(h.snapshot,h.changes,false,state.five_weight||'10')).join('\n\n')||'Изменений ещё нет.';
}
export async function gradeCheck(env,force=false){
 const c=await settings(env);if(!c.enabled||c.mode==='desktop')return;
 const desktopLast=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_desktop_last'").first())?.value||'0');
 if(c.mode!=='cloud'&&Date.now()-desktopLast<90000){if(force)await put(env,'grade_force',true);return;}
 if((await q(env,"SELECT value FROM settings WHERE key='grade_blocked'").first())?.value==='true')return;
 const lease=await claim(env,force);if(!lease)return;
 if(force)await put(env,'grade_force',false);
 let client;
 try{
  const saved=JSON.parse((await q(env,"SELECT value FROM settings WHERE key='grade_session'").first())?.value||'null');
  client=new GradeSchool(env,c);await client.authorize(saved);const snapshot=await client.snapshot();await gradeCommit(env,lease.token,snapshot,{...client.session,cookies:client.cookies});
 }catch(e){await put(env,'grade_diagnostic',{stage:client?.stage||'init',code:e.code||'unavailable'});if(e.code==='manual_login')await put(env,'grade_blocked',true);if(e.code==='report_limit')await put(env,'grade_reports_after',now()+1800);await fail(env,lease.token,e.code||'unavailable');}
}
export async function gradeDeliver(env,telegram,models,token){
 const c=await settings(env),host=Object.fromEntries((await q(env,'SELECT key,value FROM settings WHERE key IN (?,?)','user_id','ready').all()).results.map(r=>[r.key,JSON.parse(r.value)]));if(!c.enabled||!host.ready||!Number.isSafeInteger(host.user_id)||host.user_id<=0||(c.owner&&c.owner!==host.user_id))return;
 await q(env,"UPDATE grade_outbox SET status='uncertain' WHERE status='sending' AND next_attempt<?",now()).run();
 const pending=(await q(env,"SELECT * FROM grade_outbox WHERE status='pending' AND next_attempt<=? ORDER BY revision,part",now()).all()).results;
 const attempted=new Set();
 for(const item of pending){
  // Mark an independent model attempt BEFORE calling OpenAI. Never repeat after crash.
  if(c.ai_brief&&item.revision>0&&!attempted.has(item.revision)){
   attempted.add(item.revision);const key='grade_model:'+item.revision;
   const first=await q(env,'INSERT OR IGNORE INTO settings VALUES(?,?)',key,'true').run();
   if(first.meta.changes){try{
    const selected=gradeModel(await models(env));
    if(selected){const h=await q(env,'SELECT snapshot,changes,report FROM grade_history WHERE revision=?',item.revision).first(),s=JSON.parse(h.snapshot);
     const payload={changes:JSON.parse(h.changes).map(d=>({kind:d.kind,subject:d.subject,before:d.before?.value,after:d.after?.value})),subjects:s.subjects.map(x=>({name:x.name,...gradeStats(x,c.five_weight||'10')})),report:h.report};
     const body={model:selected.slug,reasoning:{effort:selected.effort},store:false,stream:true,instructions:'Ты формируешь максимально краткую сводку школьной успеваемости. Не более 500 выходных токенов. Используй только предоставленные расчёты. Без приветствий, советов и пояснений. Верни report без изменения фактов и чисел; изменённые оценки с коэффициентом нижним индексом, затем предметы ниже 4,5: только средний и количество пятёрок веса 10.',input:[{role:'user',content:JSON.stringify(payload)}]};
     // Formatting is advisory; the durable Python-compatible template remains authoritative.
     const {response,answer,text:candidate}=await modelResponse(env,token,body);
     if(response.ok&&candidate.replace(/\s+/g,' ').trim()===h.report.replace(/\s+/g,' ').trim()&&split(h.report,3800).length===1){item.text=candidate;await q(env,'UPDATE grade_outbox SET text=? WHERE id=? AND status=?',candidate,item.id,'pending').run();}
     await put(env,'grade_selected_model',{...selected,state:response.ok&&candidate?'verified':'failed',http:response.status,code:answer.error?.code,param:answer.error?.param,output_limit:'instruction_only'});
    }
   }catch{/* quota, unsupported model or auth: use the already stored template */}}
  }
  const claimed=await q(env,"UPDATE grade_outbox SET status='sending',attempts=attempts+1,next_attempt=? WHERE id=? AND status='pending'",now()+120,item.id).run();if(!claimed.meta.changes)continue;
  try{const sent=await telegram(env,'sendMessage',{chat_id:host.user_id,text:item.text});await q(env,"UPDATE grade_outbox SET status='sent',message_id=? WHERE id=?",sent.message_id,item.id).run();}
  catch(e){await q(env,"UPDATE grade_outbox SET status=?,next_attempt=? WHERE id=?",String(e.message).startsWith('Telegram HTTP ')?'pending':'uncertain',now()+60,item.id).run();break;}
 }
}
