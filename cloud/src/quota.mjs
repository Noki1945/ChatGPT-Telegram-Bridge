// Calendar days start at 00:00 Europe/Moscow (UTC+3).
export function dayKey(now=Date.now()) {return new Date(now+3*3600000).toISOString().slice(0,10);}
export function messageLimit(config,user) {
  if(Number(user)===Number(config.user_id)||(config.unlimited_users||[]).includes(Number(user)))return null;
  return config.daily_messages??20;
}
export function validQuota(value) {
  return Number.isSafeInteger(value.daily_messages)&&value.daily_messages>0&&value.daily_messages<=10000&&
    Array.isArray(value.unlimited_users)&&value.unlimited_users.every(id=>Number.isSafeInteger(id)&&id>0);
}
