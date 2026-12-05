// Read-only SGO adapter for Workers. Windows uses bridge/grades/client.py.
import {createHash} from 'node:crypto';
import {encrypt,decrypt} from './core.mjs';
const md5 = value => createHash('md5').update(value).digest('hex');
export class SchoolError extends Error {constructor(code='unavailable'){super(code);this.code=code;}}
const iso = value => String(value).split('T')[0];
const clean = value => value.replace(/<br\s*\/?>/gi,' ').replace(/<[^>]*>/g,' ').replace(/&nbsp;/g,' ').replace(/&amp;/g,'&').replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&#(\d+);/g,(_,n)=>String.fromCodePoint(+n)).replace(/\s+/g,' ').trim();
export function tableRows(html){return [...html.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)].map(r=>[...r[1].matchAll(/<t[dh]\b[^>]*>([\s\S]*?)<\/t[dh]>/gi)].map(c=>clean(c[1]))).filter(r=>r.length);}
const count = marks => {const out={};for(const m of marks)out[m]=(out[m]||0)+1;return JSON.stringify(Object.entries(out).sort());};
const aliases={'английский язык':'Иностранный язык (английский)','физическая культура':'Физкультура'};
function subject(raw,names){if(names.includes(raw))return raw;const alias=aliases[String(raw).toLowerCase()];if(alias&&names.includes(alias))return alias;const matches=names.filter(n=>n.toLowerCase().startsWith(String(raw).toLowerCase()));return matches.length===1?matches[0]:null;}
function cp1251(value){const out=[];for(const ch of value){const n=ch.codePointAt(0);if(n<128)out.push(n);else if(n>=0x410&&n<=0x44f)out.push(n-0x350);else if(n===0x401)out.push(0xa8);else if(n===0x451)out.push(0xb8);else throw new SchoolError('manual_login');}return Uint8Array.from(out);}
export class GradeSchool {
 constructor(env,c){this.env=env;this.config=c;this.base=(c.url||'https://sgo.spb-school.gazprom.ru').replace(/\/$/,'');const u=new URL(this.base);if(u.protocol!=='https:'||u.pathname!=='/'||u.search||u.hash)throw new SchoolError();this.cookies={};this.session={};}
 async fetch(path,{method='GET',data,json}={}){
  const headers={Referer:this.base+'/',Cookie:Object.entries(this.cookies).map(([k,v])=>k+'='+v).join('; ')};
  if(this.session.at)headers.at=String(this.session.at);
  let body;if(data){body=new URLSearchParams(Object.entries(data).map(([k,v])=>[k,String(v)]));}if(json){headers['Content-Type']='application/json';body=JSON.stringify(json);}
  let r;try{r=await fetch(this.base+'/webapi/'+path,{method,headers,body,redirect:'manual',signal:AbortSignal.timeout(25000)});}catch{throw new SchoolError();}
  for(const cookie of r.headers.getSetCookie()){const pair=cookie.split(';')[0],at=pair.indexOf('=');if(at>0)this.cookies[pair.slice(0,at)]=pair.slice(at+1);}
  if([401,403].includes(r.status)&&path!=='login')throw new SchoolError('session_expired');
  if([409,429].includes(r.status)&&path.startsWith('reports/'))throw new SchoolError('report_limit');
  if(!r.ok)throw new SchoolError(path==='login'?'manual_login':'unavailable');
  return r;
 }
 async get(path,params){const suffix=params?'?'+new URLSearchParams(Object.entries(params).map(([k,v])=>[k,String(v)])):'';try{return await(await this.fetch(path+suffix)).json();}catch(e){if(e instanceof SchoolError)throw e;throw new SchoolError('incomplete_report');}}
 async identify(){const data=await this.get('student/diary/init');const students=Array.isArray(data.students)?data.students:Object.values(data.students||{});if(students.length!==1||!students[0].studentId)throw new SchoolError('manual_login');if(this.session.student&&String(this.session.student)!==String(students[0].studentId))throw new SchoolError('manual_login');this.session.student=students[0].studentId;this.session.year=(await this.get('years/current')).id;}
 async authorize(saved){
  this.stage='session';
  if(saved){this.session=await decrypt(saved,this.env.CREDENTIAL_KEY);this.cookies=this.session.cookies||{};try{await this.identify();return;}catch(e){if(e.code!=='session_expired')throw e;this.session={student:this.session.student};this.cookies={};}}
  if(!this.env.GRADE_LOGIN||!this.env.GRADE_PASSWORD||!this.config.school)throw new SchoolError('manual_login');
  await this.get('logindata');let school=this.config.school;
  if(!/^\d+$/.test(String(school))){const schools=await this.get('schools/search',{name:school});if(!Array.isArray(schools)||schools.length!==1)throw new SchoolError('manual_login');school=schools[0].id;}
  const meta=await(await this.fetch('auth/getdata',{method:'POST'})).json();if(!meta.salt)throw new SchoolError('incomplete_report');
  const pw2=md5(meta.salt+md5(cp1251(this.env.GRADE_PASSWORD)));delete meta.salt;
  const result=await(await this.fetch('login',{method:'POST',data:{...meta,loginType:1,scid:school,un:this.env.GRADE_LOGIN,pw:pw2.slice(0,this.env.GRADE_PASSWORD.length),pw2}})).json();
  if(!result.at||String(result.entryPoint||'').includes('choose'))throw new SchoolError('manual_login');this.session.at=result.at;await this.identify();
 }
 async saved(){return encrypt({...this.session,cookies:this.cookies},this.env.CREDENTIAL_KEY);}
 async report(name,overrides={}){
  this.stage='report_'+name;
  const meta=await this.get('reports/'+name),context=await this.get('context');
  const selectedData=meta.filterSources.map(f=>{const value=overrides[f.filterId]??f.defaultValue;return {filterId:f.filterId,filterValue:value===null||value===undefined?'':String(value),filterText:(f.items||[]).find(i=>String(i.value)===String(value))?.title||''};});
  await this.get('earlyaccess',{accessKey:'irtechsignalr'});
  let response;try{response=await fetch(this.base+'/webapi/signalr/queueHub?at='+encodeURIComponent(this.session.at),{headers:{Upgrade:'websocket',Origin:this.base,Cookie:Object.entries(this.cookies).map(([k,v])=>k+'='+v).join('; ')},signal:AbortSignal.timeout(20000)});}catch{throw new SchoolError();}
  const ws=response.webSocket;if(!ws)throw new SchoolError();ws.accept();
  let pending='',resolveFrame,rejectFrame,frames=[];
  const listener=event=>{pending+=String(event.data);while(pending.includes('\x1e')){const index=pending.indexOf('\x1e'),raw=pending.slice(0,index);pending=pending.slice(index+1);if(raw){let frame;try{frame=JSON.parse(raw);}catch{continue;}if(resolveFrame){const resolve=resolveFrame;resolveFrame=null;resolve(frame);}else frames.push(frame);}}};
  ws.addEventListener('message',listener);
  const next=()=>frames.length?Promise.resolve(frames.shift()):new Promise((resolve,reject)=>{resolveFrame=resolve;rejectFrame=reject;});
  const timer=setTimeout(()=>{if(rejectFrame)rejectFrame(new SchoolError());ws.close();},90000);
  ws.addEventListener('close',()=>rejectFrame?.(new SchoolError()));ws.addEventListener('error',()=>rejectFrame?.(new SchoolError()));
  try{
   ws.send('{"protocol":"json","version":1}\x1e');const hello=await next();if(hello.error)throw new SchoolError();
   const payload={selectedData,params:[{name:'SCHOOLYEARID',value:String(this.session.year)},{name:'SERVERTIMEZONE',value:3},{name:'FULLSCHOOLNAME',value:context.organizationName||''},{name:'DATEFORMAT',value:context.dateFormat||''}]};
   const queued=await(await this.fetch('reports/'+name+'/queue',{method:'POST',json:payload})).json();
   ws.send(JSON.stringify({type:1,invocationId:'0',target:'startTaskAsync',arguments:[queued.taskId,queued.queueKey]})+'\x1e');
   for(let i=0;i<200;i++){const frame=await next();if(frame.target==='complete'){const id=frame.arguments?.[0]?.data;if(!id||!String(id).replace(/-/g,'').match(/^[a-z0-9]+$/i))throw new SchoolError();return await(await this.fetch('files/'+id)).text();}}
   throw new SchoolError();
  }finally{clearTimeout(timer);ws.removeEventListener('message',listener);try{ws.close();}catch{}}
 }
 async snapshot(){
  const meta=await this.get('reports/studentgrades'),filters=Object.fromEntries(meta.filterSources.map(f=>[f.filterId,f]));
  const term=filters.TERMID?.items?.find(i=>String(i.value)===String(filters.TERMID.defaultValue));
  const start=this.config.start||iso(filters.period?.range?.start),end=this.config.end||iso(filters.period?.range?.end),today=new Date(Date.now()+10800000).toISOString().slice(0,10);
  if(!/^\d{4}-\d{2}-\d{2}$/.test(start)||!/^\d{4}-\d{2}-\d{2}$/.test(end)||start>today||end<today||(!this.config.start&&!term?.title?.toLowerCase().includes('полугод')))throw new SchoolError('incomplete_report');
  const totalRows=tableRows(await this.report('studenttotalmarks')),subjects=new Map();
  for(const r of totalRows)if(r.length>=3&&/^\d+$/.test(r[0]))subjects.set(r[1],{name:r[1],marks:[],finals:r.slice(2),official_weighted:null});
  if(!subjects.size)throw new SchoolError('incomplete_report');
  const names=[...subjects.keys()],officialRows=tableRows(await this.report('studenttotal')),counts=new Map(names.map(n=>[n,[]])),present=new Set();
  for(const r of officialRows){const name=r[0].split('/')[0];if(!subjects.has(name)||r.length<3)continue;const s=subjects.get(name),value=r.at(-2);if(value&&!/^[1-5](?:[.,]\d+)?$/.test(value))throw new SchoolError('incomplete_report');s.official_weighted=present.has(name)?null:(value?value.replace(',','.'):null);present.add(name);counts.get(name).push(...r.slice(1,-2).flatMap(c=>c.match(/(?<!\d)[1-5](?!\d)/g)||[]));}
  if(present.size!==subjects.size)throw new SchoolError('incomplete_report');
  const types=Object.fromEntries((await this.get('grade/assignment/types',{all:false})).map(t=>[t.id,t.name])),seen=new Set();
  for(let current=start;current<=today;){const date=new Date(current+'T00:00:00Z');date.setUTCDate(date.getUTCDate()+6);const stop=[date.toISOString().slice(0,10),end,today].sort()[0];
   this.stage='diary';
   const data=await this.get('student/diary',{studentId:this.session.student,yearId:this.session.year,weekStart:current,weekEnd:stop});
   if(!Array.isArray(data.weekDays)||iso(data.weekStart)>current||iso(data.weekEnd)<stop)throw new SchoolError('incomplete_report');
   for(const day of data.weekDays){if(!Array.isArray(day.lessons)||iso(day.date)<current||iso(day.date)>stop)throw new SchoolError('incomplete_report');for(const lesson of day.lessons){const name=subject(lesson.subjectName,names);for(const a of lesson.assignments||[]){const value=typeof a.mark==='object'?a.mark?.mark:a.mark;if(!/^[1-5]$/.test(String(value)))continue;const id=typeof a.mark==='object'?a.mark.id:null,key='a:'+a.id;if(!name||!a.id||seen.has(key))throw new SchoolError('incomplete_report');seen.add(key);if(a.weight!==undefined&&a.weight!==null&&(!(Number(a.weight)>0)||Number(a.weight)>10000))throw new SchoolError('incomplete_report');subjects.get(name).marks.push({key,id:id||null,assignment_id:a.id,value:String(value),weight:a.weight===undefined||a.weight===null?null:String(a.weight),lesson_date:iso(day.date),set_date:null,type:types[a.typeId]||''});}}}
   const nextDate=new Date(stop+'T00:00:00Z');nextDate.setUTCDate(nextDate.getUTCDate()+1);current=nextDate.toISOString().slice(0,10);
  }
  for(const s of subjects.values()){if(count(s.marks.map(m=>m.value))!==count(counts.get(s.name)))throw new SchoolError('incomplete_report');s.marks.sort((a,b)=>a.lesson_date.localeCompare(b.lesson_date)||a.key.localeCompare(b.key));}
  this.stage='complete';
  return {period:start+'/'+end,subjects:[...subjects.values()].sort((a,b)=>a.name.localeCompare(b.name,'ru')),warnings:['Дата выставления недоступна в облачном web API; дата урока сохранена.'],complete:true};
 }
}
