const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args);
export function localHistory(history,current,vision=true,large=true){
 // Image bytes must not consume the text history budget. Reattach only the
 // newest photo from this dialog for follow-up questions, never global state.
 let photo=null;
 const clean=history.map(m=>typeof m.content==='string'?m:{...m,content:m.content.map(p=>{
  if(!['input_image','input_image_ref'].includes(p.type))return p;
  if(m.role==='user')photo=p;
  return {type:'input_text',text:'[Предыдущее фото; его содержание обсуждается в ответе ниже]'};
 })});
 const hasImage=current.some(p=>['input_image','input_image_ref'].includes(p.type));
 return {history:clean,current:!hasImage&&photo&&vision&&(large||photo.type!=='input_image_ref')?[...current,photo]:current};
}
export async function visibleNumber(env,dialog,chat,account,local){
 if(!local)return dialog;
 const row=await q(env,'SELECT number FROM dialog_numbers WHERE dialog=? AND chat=? AND account=?',dialog,chat,account).first();
 if(row)return row.number;
 const owned=await q(env,'SELECT id FROM dialogs WHERE id=? AND chat=? AND account=?',dialog,chat,account).first();
 if(!owned)throw Error('Dialog not owned');
 await q(env,'INSERT OR IGNORE INTO dialog_numbers SELECT ?,?,?,COALESCE(MAX(number),0)+1 FROM dialog_numbers WHERE chat=? AND account=?',dialog,chat,account,chat,account).run();
 return (await q(env,'SELECT number FROM dialog_numbers WHERE dialog=? AND chat=? AND account=?',dialog,chat,account).first()).number;
}
export async function physicalNumber(env,number,chat,account){
 return (await q(env,'SELECT dialog FROM dialog_numbers WHERE number=? AND chat=? AND account=?',number,chat,account).first())?.dialog??null;
}
export async function resetCurrent(env,dialog,chat,account){
 const owned='EXISTS(SELECT 1 FROM dialogs WHERE id=? AND chat=? AND account=?)';
 await env.DB.batch([
  q(env,'DELETE FROM message_authors WHERE message IN (SELECT id FROM messages WHERE dialog=?) AND '+owned,dialog,dialog,chat,account),
  ...['messages','links','pending_media'].map(table=>q(env,'DELETE FROM '+table+' WHERE dialog=? AND '+owned,dialog,dialog,chat,account)),
  q(env,"UPDATE dialogs SET title='Новый диалог' WHERE id=? AND chat=? AND account=?",dialog,chat,account),
 ]);
}
