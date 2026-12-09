// Cheap checks run before D1 or network calls. Edge rate limits are per PoP;
// database-backed authentication counters provide the durable second layer.
const buckets=new Map();
export class RequestError extends Error{constructor(status,message){super(message);this.status=status;}}
export async function boundedJSON(request,limit=20000){
 if(!request.headers.get('Content-Type')?.toLowerCase().startsWith('application/json'))throw new RequestError(415,'Требуется JSON.');
 if(Number(request.headers.get('Content-Length')||0)>limit)throw new RequestError(413,'Слишком большой запрос.');
 const reader=request.body?.getReader();if(!reader)throw new RequestError(400,'Пустой запрос.');
 let size=0;const chunks=[];
 try{while(true){const {value,done}=await reader.read();if(done)break;size+=value.byteLength;if(size>limit)throw new RequestError(413,'Слишком большой запрос.');chunks.push(value);}}
 finally{await reader.cancel().catch(()=>{});}
 const raw=new Uint8Array(size);let offset=0;for(const chunk of chunks){raw.set(chunk,offset);offset+=chunk.length;}
 let data;try{data=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(raw));}catch{throw new RequestError(400,'Некорректный JSON.');}
 if(!data||typeof data!=='object'||Array.isArray(data))throw new RequestError(400,'Требуется объект.');return data;
}
export async function rateLimit(env,key,{binding='PUBLIC_LIMITER',limit=30,period=60}={}){
 if(env[binding]){try{if(!(await env[binding].limit({key})).success)throw new RequestError(429,'Слишком много запросов. Повторите позже.');return;}catch(e){if(e instanceof RequestError)throw e;throw new RequestError(503,'Защита запросов временно недоступна.');}}
 const now=Math.floor(Date.now()/1000),bucket=buckets.get(key);if(bucket&&bucket.until>now){if(++bucket.count>limit)throw new RequestError(429,'Слишком много запросов. Повторите позже.');return;}
 if(buckets.size>=4096){for(const [k,v] of buckets){if(v.until<=now)buckets.delete(k);}if(buckets.size>=4096)throw new RequestError(503,'Сервер занят.');}
 buckets.set(key,{count:1,until:now+period});
}
export function requester(request){return request.headers.get('CF-Connecting-IP')||'local';}
export function secureHeaders(){return {'Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff','Strict-Transport-Security':'max-age=31536000','Permissions-Policy':'camera=(), microphone=(), geolocation=()'};}
