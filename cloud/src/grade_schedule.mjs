// Moscow is UTC+3. Five-minute dispatch grace; no late startup checks.
export function nextSlot(time){const day=Math.floor((time+10800)/86400)*86400-10800;for(let d=0;d<2;d++)for(let h=9;h<=17;h++){const slot=day+d*86400+h*3600;if(slot>time)return slot;}}
export function automaticDue(time,last=0){const local=new Date((time+10800)*1000),slot=Math.floor(time/3600)*3600;return local.getUTCHours()>=9&&local.getUTCHours()<=17&&local.getUTCMinutes()<5&&(last||0)<slot;}
