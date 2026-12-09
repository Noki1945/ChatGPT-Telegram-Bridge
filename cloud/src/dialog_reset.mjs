// Admin-only caller; D1 batch is one transaction. Never race active generation.
export async function resetDialogs(env,confirmation){
 if(confirmation!=='RESET_ALL_DIALOGS')return {error:'Confirmation required',status:400};
 const idle="NOT EXISTS(SELECT 1 FROM inbox WHERE status IN ('pending','running')) AND NOT EXISTS(SELECT 1 FROM desktop_jobs WHERE state IN ('ready','claimed'))";
 const tables=['message_authors','dialog_creators','dialog_numbers','links','active','pending_media','albums','messages','dialogs','desktop_jobs'];
 const result=await env.DB.batch([
  env.DB.prepare('SELECT ('+idle+') AS allowed'),
  ...tables.map(table=>env.DB.prepare('DELETE FROM '+table+' WHERE '+idle)),
  // Retain update IDs for Telegram deduplication, but erase old request bodies.
  env.DB.prepare("UPDATE inbox SET payload='{}' WHERE "+idle),
  env.DB.prepare("DELETE FROM sqlite_sequence WHERE name='dialogs' AND "+idle),
 ]);
 if(!result[0].results[0].allowed)return {error:'Requests are active; wait for completion',status:409};
 return {ok:true,deleted:result[1+tables.indexOf('dialogs')].meta.changes,next_dialog:1};
}
