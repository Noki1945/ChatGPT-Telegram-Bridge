"""Cloudflare REST provisioning; no Node, shell, private config or CLI on user PCs."""
import base64,json,re,secrets,asyncio
import httpx
from .setup_service import SetupError,cloud_payload
from .prompts import DEFAULT_PROMPT

class CloudProvision:
    def __init__(self,setup):self.setup=setup

    async def deploy(self,account,token,name,subdomain=''):
        s=self.setup
        if s.vault.get('cloud:connection'):raise SetupError('Облако уже подключено. Используйте проверку, чтобы не заменить работающий сервер.')
        if not re.fullmatch(r'[a-fA-F0-9]{32}',account):raise SetupError('Account ID Cloudflare должен содержать 32 шестнадцатеричных символа.')
        if not re.fullmatch(r'[a-z][a-z0-9-]{2,45}',name):raise SetupError('Имя Worker: 3–46 латинских букв, цифр и дефисов.')
        if not token.strip():raise SetupError('Введите Cloudflare API Token с правами Workers Scripts, D1 и Queues: Edit.')
        owner=s.store.get('user_id');bot=s.vault.get('telegram')
        if not isinstance(owner,int) or owner<=0 or not bot:raise SetupError('Сначала завершите шаг Telegram.')
        payload=cloud_payload()
        if not (payload/'worker.mjs').is_file():raise SetupError('В сборке нет облачного модуля. Используйте полный ZIP релиза 3.2.')
        key='setup:cloud:'+account+':'+name
        plan=s.vault.get(key) or {'instance':secrets.token_hex(16)}
        s.vault.set(key,plan)
        async with s.client() as client:
            async def api(method,path,**kwargs):
                response=await client.request(method,'https://api.cloudflare.com/client/v4/accounts/'+account+path,headers={'Authorization':'Bearer '+token.strip()},**kwargs)
                try:data=response.json()
                except ValueError:raise SetupError('Cloudflare вернул неполный ответ. Повторите настройку.') from None
                if not response.is_success or data.get('success') is False:
                    codes=','.join(str(e.get('code','')) for e in data.get('errors',[]) if isinstance(e.get('code'),int))
                    raise SetupError('Cloudflare: HTTP '+str(response.status_code)+((' · код '+codes) if codes else '')+'. Проверьте права API Token, доступность Workers/Queues и квоты аккаунта.')
                return data.get('result')
            async def checkpoint():s.vault.set(key,plan)
            s.progress('Проверяю аккаунт и Workers subdomain…')
            try:domain=await api('GET','/workers/subdomain')
            except SetupError:
                if not re.fullmatch(r'[a-z][a-z0-9-]{2,45}',subdomain):raise
                domain=await api('PUT','/workers/subdomain',json={'subdomain':subdomain})
            domain=(domain or {}).get('subdomain')
            if not domain:
                if not re.fullmatch(r'[a-z][a-z0-9-]{2,45}',subdomain):raise SetupError('У аккаунта нет workers.dev subdomain. Укажите его на шаге облака или завершите регистрацию Workers в Cloudflare.')
                domain=(await api('PUT','/workers/subdomain',json={'subdomain':subdomain}))['subdomain']
            if not re.fullmatch(r'[a-z0-9-]+',domain):raise SetupError('Cloudflare вернул неверный subdomain.')
            # Never overwrite another application with the same user-entered name.
            response=await client.get('https://api.cloudflare.com/client/v4/accounts/'+account+'/workers/scripts/'+name+'/settings',headers={'Authorization':'Bearer '+token.strip()})
            if response.status_code!=404:
                if not response.is_success:raise SetupError('Не удалось проверить, свободно ли имя Worker.')
                bindings=response.json().get('result',{}).get('bindings',[])
                if not any(b.get('name')=='APP_INSTANCE' and b.get('text')==plan['instance'] for b in bindings):raise SetupError('Worker с таким именем уже существует. Выберите другое имя — существующий сервер не изменён.')
            s.progress('Создаю базу D1…')
            if not plan.get('db'):
                rows=await api('GET','/d1/database',params={'name':name+'-data'})
                if any(row.get('name')==name+'-data' for row in rows):raise SetupError('База с таким именем уже существует. Выберите другое имя Worker.')
                plan['db']=(await api('POST','/d1/database',json={'name':name+'-data'}))['uuid'];await checkpoint()
            s.progress('Применяю структуру базы…')
            if not plan.get('schema32'):
                for statement in (payload/'schema.sql').read_text(encoding='utf-8').split(';'):
                    if statement.strip():
                        result=await api('POST','/d1/database/'+plan['db']+'/query',json={'sql':statement,'params':[]})
                        if any(row.get('success') is False for row in result):raise SetupError('D1 не приняла структуру базы.')
                plan['schema32']=True;await checkpoint()
            queues=[]
            for suffix in ('jobs','diary'):
                queue_name=name+'-'+suffix;field='queue_'+suffix
                if not plan.get(field):
                    listed=await api('GET','/queues',params={'name':queue_name})
                    if any(row.get('queue_name')==queue_name for row in listed):raise SetupError('Очередь с таким именем уже существует. Выберите другое имя Worker.')
                    plan[field]=(await api('POST','/queues',json={'queue_name':queue_name}))['queue_id'];await checkpoint()
                queues.append((queue_name,plan[field]))
            values={}
            for secret in ('admin_secret','desktop_secret','webhook_secret','credential_key'):
                value=s.vault.get('cloud:'+secret)
                if not value:
                    value=base64.b64encode(secrets.token_bytes(32)).decode() if secret=='credential_key' else secrets.token_urlsafe(32)
                    s.vault.set('cloud:'+secret,value)
                values[secret.upper()]=value
            values['TELEGRAM_TOKEN']=bot
            bindings=[{'type':'d1','name':'DB','id':plan['db']},{'type':'ai','name':'AI'},
                {'type':'plain_text','name':'APP_INSTANCE','text':plan['instance']},
                *[{'type':'secret_text','name':k,'text':v} for k,v in values.items()],
                *[{'type':'queue','name':binding,'queue_name':queues[i][0]} for i,binding in enumerate(('JOBS','DIARY_JOBS'))]]
            for i,limiter in enumerate(('PUBLIC_LIMITER','FORM_LIMITER','BOT_LIMITER')):
                bindings.append({'type':'ratelimit','name':limiter,'namespace_id':str(int(plan['instance'][:10],16)+i+1),'simple':{'limit':120 if i!=1 else 30,'period':60}})
            s.progress('Загружаю Worker и защищённые настройки…')
            metadata={'main_module':'worker.mjs','compatibility_date':'2026-11-30','compatibility_flags':['nodejs_compat'],'bindings':bindings}
            await api('PUT','/workers/scripts/'+name,files={'metadata':(None,json.dumps(metadata),'application/json'),'worker.mjs':('worker.mjs',(payload/'worker.mjs').read_bytes(),'application/javascript+module')})
            for queue_name,queue_id in queues:
                existing=await api('GET','/queues/'+queue_id+'/consumers')
                if not any(c.get('script_name')==name for c in existing):
                    if existing:raise SetupError('У очереди уже есть другой обработчик. Он не изменён.')
                    await api('POST','/queues/'+queue_id+'/consumers',json={'type':'worker','script_name':name,'settings':{'batch_size':1,'max_wait_time_ms':0,'max_concurrency':1,'max_retries':2}})
            await api('PUT','/workers/scripts/'+name+'/schedules',json=[{'cron':'0 * * * *'}])
            await api('POST','/workers/scripts/'+name+'/subdomain',json={'enabled':True,'previews_enabled':False})
        url='https://'+name+'.'+domain+'.workers.dev'
        s.progress('Инициализирую облако…')
        account_id=s.runtime.auth.active();credentials=s.vault.get('account:'+account_id) if account_id else None
        config={'user_id':owner,'account':account_id or 'connections','model':s.store.get('model',''),'effort':'low','web':True,'group_id':s.store.get('group_id'),'group_all':bool(s.store.get('group_id')),'global_prompt':s.store.get('global_prompt',DEFAULT_PROMPT)}
        if not credentials:config['provider_only']=True
        async with s.client() as client:
            auth={'Authorization':'Bearer '+values['ADMIN_SECRET']}
            response=None
            for _ in range(15):
                try:
                    response=await client.get(url+'/admin/status',headers=auth)
                    if response.is_success:break
                except httpx.HTTPError:pass
                await asyncio.sleep(1)
            if response is None or not response.is_success:raise SetupError('Worker опубликован, но ещё не доступен. Подождите минуту и повторите — созданные ресурсы сохраняются.')
            if not response.json().get('cloud_ready'):
                response=await client.post(url+'/admin/bootstrap',headers=auth,json={'config':config,'credentials':credentials})
                if not response.is_success:raise SetupError('Облако опубликовано, но не инициализировано. Проверьте вход ChatGPT или выберите API/локальную модель.')
        # Preserve a checkpoint before bot activation; retries must not clone resources.
        connection={'url':url,'desktop_secret':values['DESKTOP_SECRET']}
        s.vault.set('cloud:pending_connection',connection)
        provider=s.vault.get('setup:provider')
        # Use the pending URL for setup calls, but do not switch the running executor yet.
        if provider:
            async with s.client() as client:
                response=await client.post(url+'/admin/connection',headers={'Authorization':'Bearer '+values['ADMIN_SECRET']},json={'action':'owner_provider',**provider})
                if not response.is_success or not response.json().get('ok'):raise SetupError('Облако создано; выбранная нейросеть не подключилась. Проверьте ключ и повторите настройку.')
            if provider.get('password') and provider['provider'] in ('local','chatgpt'):
                s.vault.set('cloud:local_access_code' if provider['provider']=='local' else 'cloud:shared_access_code',provider['password'])
        s.progress('Привязываю Telegram-бота…')
        await s.telegram('setWebhook',url=url+'/telegram',secret_token=values['WEBHOOK_SECRET'],allowed_updates=['message','callback_query'],max_connections=1,drop_pending_updates=False)
        s.vault.set('cloud:connection',connection)
        await s.worker('/admin/bot-menu',{})
        return 'Облако и бот подключены: '+url+'. Перезапустите приложение для переключения интерфейса.'

