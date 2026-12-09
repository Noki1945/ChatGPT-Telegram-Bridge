const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args);
export async function migratePersonal(env,c,confirmation){
 if(confirmation!=='MIGRATE_PERSONAL_DIALOGS')return {error:'Confirmation required',status:400};
 const rows=await q(env,'SELECT user_id,id,provider FROM user_connections').all();
 const pairs=[{old:c.account,next:'user:'+c.user_id+':chatgpt',chat:c.user_id}];
 for(const r of rows.results){
  if(r.provider==='deepseek_web')continue;
  const family=r.provider==='local'?'local':['shared','default'].includes(r.provider)?'chatgpt':'api:'+r.provider;
  pairs.push({old:'user:'+r.user_id+':'+r.id,next:'user:'+r.user_id+':'+family,chat:null});
 }
 const idle="NOT EXISTS(SELECT 1 FROM inbox WHERE status IN ('pending','running')) AND NOT EXISTS(SELECT 1 FROM desktop_jobs WHERE state IN ('ready','claimed'))";
 const statements=[q(env,'SELECT ('+idle+') AS allowed')];
 for(const pair of pairs){
  if(!pair.old||pair.old===pair.next)continue;
  const condition='account=?'+(pair.chat===null?'':' AND chat=?'),args=pair.chat===null?[pair.old]:[pair.old,pair.chat];
  statements.push(q(env,'DELETE FROM dialog_numbers WHERE '+condition+' AND '+idle,...args));
  statements.push(q(env,'UPDATE dialogs SET account=? WHERE '+condition+' AND '+idle,pair.next,...args));
  statements.push(q(env,'INSERT OR REPLACE INTO active SELECT chat,?,dialog FROM active WHERE '+condition+' AND '+idle,pair.next,...args));
  statements.push(q(env,'DELETE FROM active WHERE '+condition+' AND '+idle,...args));
 }
 statements.push(q(env,`INSERT OR IGNORE INTO dialog_numbers SELECT d.id,d.chat,d.account,COALESCE((SELECT MAX(n.number) FROM dialog_numbers n WHERE n.chat=d.chat AND n.account=d.account),0)+ROW_NUMBER() OVER(PARTITION BY d.chat,d.account ORDER BY d.id) FROM dialogs d WHERE d.account LIKE 'user:%' AND NOT EXISTS(SELECT 1 FROM dialog_numbers n WHERE n.dialog=d.id) AND ${idle}`));
 const result=await env.DB.batch(statements);
 if(!result[0].results[0].allowed)return {error:'Requests are active; wait for completion',status:409};
 return {ok:true,numbered:result.at(-1).meta.changes};
}
