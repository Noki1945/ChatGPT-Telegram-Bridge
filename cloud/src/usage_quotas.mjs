/** Account-wide free-tier quotas. No ChatGPT token accounting. */
export const LIMITS={workers:100000,reads:5000000,writes:100000,queues:10000};
export function quotaLevel(usage){const remaining=Math.min(...Object.entries(LIMITS).map(([k,limit])=>100*(1-usage[k]/limit)));return remaining<=11?10:remaining<=50?50:0;}
export async function readUsage(env,time=Date.now()){
 if(!env.CLOUDFLARE_ANALYTICS_TOKEN||!env.CLOUDFLARE_ACCOUNT_ID)return null;
 const day=new Date(time).toISOString().slice(0,10),start=day+'T00:00:00Z';
 const query=`query($a:string!,$start:Time!,$day:Date!){viewer{accounts(filter:{accountTag:$a}){
 workersInvocationsAdaptive(limit:10000,filter:{datetime_geq:$start}){sum{requests}}
 d1AnalyticsAdaptiveGroups(limit:10000,filter:{date_geq:$day,date_leq:$day}){sum{rowsRead rowsWritten}}
 queueMessageOperationsAdaptiveGroups(limit:10000,filter:{datetime_geq:$start}){sum{billableOperations}}
 }}}`;
 const response=await fetch('https://api.cloudflare.com/client/v4/graphql',{method:'POST',headers:{Authorization:'Bearer '+env.CLOUDFLARE_ANALYTICS_TOKEN,'Content-Type':'application/json'},body:JSON.stringify({query,variables:{a:env.CLOUDFLARE_ACCOUNT_ID,start,day}}),signal:AbortSignal.timeout(20000)});
 if(!response.ok)throw Error('Analytics unavailable');const body=await response.json();if(body.errors?.length)throw Error('Analytics permissions or query failed');
 const a=body.data?.viewer?.accounts?.[0];if(!a)throw Error('Analytics account unavailable');
 const sum=(rows,key)=>rows.reduce((n,r)=>n+Number(r.sum[key]||0),0);
 const usage={workers:sum(a.workersInvocationsAdaptive,'requests'),reads:sum(a.d1AnalyticsAdaptiveGroups,'rowsRead'),writes:sum(a.d1AnalyticsAdaptiveGroups,'rowsWritten'),queues:sum(a.queueMessageOperationsAdaptiveGroups,'billableOperations')};
 if(Object.values(usage).some(v=>!Number.isFinite(v)||v<0))throw Error('Invalid analytics');return {day,usage};
}
export async function quotaCheck(env){
 const result=await readUsage(env);if(!result)return {configured:false};
 const {day,usage}=result,level=quotaLevel(usage),db=env.DB;
 await db.prepare("INSERT OR REPLACE INTO settings VALUES('quota_usage',?)").bind(JSON.stringify({...result,checked:Date.now()/1000})).run();
 if(!level)return {level};
 const labels={workers:'Workers',reads:'D1: чтение',writes:'D1: запись',queues:'Queues'};
 const text='Cloudflare: осталось '+(level===10?'около 10% (11% или меньше)':'50% или меньше')+' хотя бы одной суточной квоты.\n'+Object.entries(LIMITS).map(([k,limit])=>labels[k]+': '+Math.max(0,100*(1-usage[k]/limit)).toFixed(1)+'% осталось').join('\n')+'\nСброс квот — в 03:00 МСК. Статистика может поступать с задержкой.';
 const key='quota_alert:'+day+':'+level;
 const inserted=await db.prepare('INSERT OR IGNORE INTO settings VALUES(?,?)').bind(key,JSON.stringify({status:'pending',text})).run();
 if(level===10)await db.prepare('INSERT OR IGNORE INTO settings VALUES(?,?)').bind('quota_alert:'+day+':50',JSON.stringify({status:'covered'})).run();
 const pending=await db.prepare('SELECT value FROM settings WHERE key=?').bind(key).first();
 if(JSON.parse(pending.value).status==='pending')await env.JOBS.send({quota_delivery:true});
 return {level};
}
export async function quotaDeliver(env,telegram){
 const owner=JSON.parse((await env.DB.prepare("SELECT value FROM settings WHERE key='user_id'").first())?.value||'null');if(!Number.isSafeInteger(owner)||owner<=0)return;
 const day=new Date().toISOString().slice(0,10);
 const rows=(await env.DB.prepare('SELECT key,value FROM settings WHERE key LIKE ?').bind('quota_alert:'+day+':%').all()).results;
 for(const row of rows){const item=JSON.parse(row.value);if(item.status!=='pending')continue;
 const changed=await env.DB.prepare('UPDATE settings SET value=? WHERE key=? AND value=?').bind(JSON.stringify({...item,status:'sending'}),row.key,row.value).run();if(!changed.meta.changes)continue;
 try{await telegram(env,'sendMessage',{chat_id:owner,text:item.text});await env.DB.prepare('UPDATE settings SET value=? WHERE key=?').bind(JSON.stringify({...item,status:'sent'}),row.key).run();}
 catch{await env.DB.prepare('UPDATE settings SET value=? WHERE key=?').bind(JSON.stringify({...item,status:'uncertain'}),row.key).run();}
 }
}
