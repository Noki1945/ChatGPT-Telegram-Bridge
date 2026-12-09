const q=(env,sql,...args)=>env.DB.prepare(sql).bind(...args);
import {split} from './core.mjs';
import {visibleNumber,physicalNumber} from './local_dialogs.mjs';
export async function recordUser(env,m,event){
  if(!m?.from?.id||!m.chat?.id)return;
  const name=(m.from.username||'').toLowerCase()||null;
  const seen=Number.isFinite(m.date)?m.date*1000:event;
  if(name)await q(env,'UPDATE users SET username=NULL WHERE chat=? AND username=? AND user_id<>? AND seen<=?',m.chat.id,name,m.from.id,seen).run();
  await q(env,`INSERT INTO users VALUES(?,?,?,?,?) ON CONFLICT(chat,user_id) DO UPDATE SET username=excluded.username,display_name=excluded.display_name,seen=excluded.seen WHERE excluded.seen>=users.seen`,m.chat.id,m.from.id,name,[m.from.first_name,m.from.last_name].filter(Boolean).join(' '),seen).run();
}
export async function attribute(env,message,dialog,chat,user,request){
  await q(env,'INSERT OR IGNORE INTO message_authors VALUES(?,?,?,?)',message,chat,user,request).run();
}
export async function creator(env,dialog,chat,user){await q(env,'INSERT OR IGNORE INTO dialog_creators VALUES(?,?,?)',chat,dialog,user).run();}
export async function historyCommand(env,chat,account,arg,local=false){
  const match=arg.trim().match(/^(@[A-Za-z0-9_]{1,32}|[1-9]\d*)(?:\s+([1-9]\d*))?(?:\s+([1-9]\d*))?(?:\s+([1-9]\d*))?$/);
  if(!match)return 'Список: /l\nСозданные участником диалоги: /l @username\nПросмотр диалога: /l @username ID\nСледующая страница: /l @username ID 2\nВместо @username можно указать числовой User ID.';
  const selector=match[1],user=selector.startsWith('@')?
    await q(env,'SELECT user_id FROM users WHERE chat=? AND username=?',chat,selector.slice(1).toLowerCase()).first():
    await q(env,'SELECT user_id FROM users WHERE chat=? AND user_id=?',chat,Number(selector)).first();
  if(!user)return 'Не видел этого username в текущем чате. Участнику нужно написать боту в этой группе; также можно использовать числовой User ID. Отображаемое имя не обязательно совпадает с username.';
  if(!match[2]){
    const rows=await q(env,`SELECT d.id,d.title FROM dialogs d JOIN dialog_creators p ON p.dialog=d.id AND p.chat=d.chat WHERE d.chat=? AND d.account=? AND p.user_id=? ORDER BY d.id DESC LIMIT 40`,chat,account,user.user_id).all();
    const numbered=await Promise.all(rows.results.map(async d=>{const n=await visibleNumber(env,d.id,chat,account,local);return `#${n} ${d.title}\n/l ${selector} ${n}`;}));
    return numbered.join('\n\n')||'Не найдены диалоги этого участника в текущем чате. Создатель части старых диалогов неизвестен.';
  }
  const page=Number(match[3]||1);if(!Number.isSafeInteger(page)||page>10000)return 'Слишком большой номер страницы.';
  const physical=local?await physicalNumber(env,Number(match[2]),chat,account):Number(match[2]);
  if(physical===null)return 'Диалог не найден.';
  const rows=await q(env,`SELECT m.role,m.created,a.user_id,u.username,CASE WHEN json_type(m.content)='text' THEN json_extract(m.content,'$') ELSE (SELECT group_concat(CASE json_extract(j.value,'$.type') WHEN 'input_text' THEN json_extract(j.value,'$.text') WHEN 'input_image' THEN '[Изображение]' ELSE '[Файл]' END,char(10)) FROM json_each(m.content) j) END AS plain FROM messages m JOIN dialogs d ON d.id=m.dialog JOIN dialog_creators p ON p.dialog=d.id AND p.chat=d.chat LEFT JOIN message_authors a ON a.message=m.id LEFT JOIN users u ON u.chat=a.chat AND u.user_id=a.user_id WHERE d.chat=? AND d.account=? AND d.id=? AND p.user_id=? ORDER BY m.id LIMIT 7 OFFSET ?`,chat,account,physical,user.user_id,(page-1)*6).all();
  if(!rows.results.length)return 'История не найдена: диалог пуст, создатель неизвестен или этот диалог не относится к указанному участнику в текущем чате.';
  const more=rows.results.length>6;
  const body=rows.results.slice(0,6).map(r=>`${r.role==='user'?(r.username?'@'+r.username:r.user_id?'User ID '+r.user_id:'Участник (автор неизвестен)'):'Бот'} · ${r.created}\n${(r.plain||'').replace(/```diagram[\s\S]*?```/g,'[PNG-схема]')}`).join('\n\n');
  const chunks=split(body,6000),part=Number(match[4]||1);
  if(!Number.isSafeInteger(part)||part>chunks.length)return 'Такой части страницы нет.';
  return `#${match[2]} · создатель ${selector} · страница ${page}, часть ${part}/${chunks.length}\nВнутри группового диалога могут писать и другие участники. Просмотр не меняет текущий диалог.\n\n`+chunks[part-1]+
    (part<chunks.length?`\n\nДалее: /l ${selector} ${match[2]} ${page} ${part+1}`:more?`\n\nДалее: /l ${selector} ${match[2]} ${page+1}`:'');
}
export async function indexLegacy(env){
  // Index only provable identities. Ambiguous duplicate text and attachment merges stay unassigned.
  let cursor=0,indexed=0;const frequencies=new Map();
  while(true){
    const rows=await q(env,'SELECT * FROM inbox WHERE id>? ORDER BY id LIMIT 40',cursor).all();
    if(!rows.results.length)break;
    for(const row of rows.results){
      cursor=row.id;const m=JSON.parse(row.payload);if(!m.from?.id||!m.chat?.id)continue;
      await recordUser(env,m,row.id);
      const link=await q(env,'SELECT dialog FROM links WHERE chat=? AND message=?',m.chat.id,m.message_id).first();if(!link)continue;
      if(/^\/0(?:@\w+)?(?:\s|$)/.test(m.text||''))await creator(env,link.dialog,m.chat.id,m.from.id);
      if(!m.text||m.text.startsWith('/')||m.photo||m.document||m.voice)continue;
      if(!frequencies.has(m.chat.id)){
        const all=await q(env,'SELECT payload FROM inbox WHERE chat=?',m.chat.id).all(),counts=new Map();
        for(const r of all.results){const text=JSON.parse(r.payload).text;if(typeof text==='string')counts.set(text.trim(),(counts.get(text.trim())||0)+1);}
        frequencies.set(m.chat.id,counts);
      }
      if(frequencies.get(m.chat.id).get(m.text.trim())!==1)continue;
      const candidates=await q(env,"SELECT id FROM messages WHERE dialog=? AND role='user' AND json_array_length(content)=1 AND json_extract(content,'$[0].type')='input_text' AND json_extract(content,'$[0].text')=?",link.dialog,m.text.trim()).all();
      if(candidates.results.length!==1)continue;
      const id=candidates.results[0].id;await attribute(env,id,link.dialog,m.chat.id,m.from.id,row.id);indexed++;
      const next=await q(env,'SELECT id,role FROM messages WHERE dialog=? AND id>? ORDER BY id LIMIT 1',link.dialog,id).first();
      if(row.status==='done'&&next?.role==='assistant')await attribute(env,next.id,link.dialog,m.chat.id,m.from.id,row.id);
    }
  }
  return indexed;
}
