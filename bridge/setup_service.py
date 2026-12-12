"""Resumable desktop onboarding. Secrets stay in DPAPI; logs contain no payloads."""
import asyncio,base64,hashlib,json,re,secrets,shutil,stat,sys,tempfile,zipfile
from pathlib import Path
import httpx
from .network import internet_proxy
from .prompts import DEFAULT_PROMPT

class SetupError(ValueError):pass

API_PROVIDERS={'openai':'https://api.openai.com/v1','deepseek':'https://api.deepseek.com','groq':'https://api.groq.com/openai/v1','openrouter':'https://openrouter.ai/api/v1'}
MODEL_NAMES=('qwen3.5:9b','qwen3.5:27b','gpt-oss:20b')

def cloud_payload():
    return Path(sys._MEIPASS)/'setup_cloud' if getattr(sys,'frozen',False) else Path(__file__).resolve().parent.parent/'build/cloud-payload'

def safe_zip_members(archive,target):
    total=0;members=[];target=Path(target).resolve()
    for entry in archive.infolist():
        name=entry.filename.replace('\\','/')
        dest=(target/name).resolve()
        if not dest.is_relative_to(target) or ':' in name or stat.S_ISLNK(entry.external_attr>>16):raise SetupError('Небезопасный путь в архиве движка.')
        total+=entry.file_size
        if total>12*1024**3:raise SetupError('Архив движка превышает допустимый размер.')
        members.append((entry,dest))
    return members

class SetupService:
    def __init__(self,runtime,progress=lambda text:None):
        self.runtime=runtime;self.store=runtime.store;self.vault=runtime.vault;self.progress=progress
        self.challenge=secrets.token_urlsafe(12);self.engine_task=None
        if not hasattr(runtime,'setup_install_lock'):runtime.setup_install_lock=asyncio.Lock()

    def client(self,**kwargs):
        return httpx.AsyncClient(proxy=internet_proxy(),trust_env=False,timeout=30,**kwargs)

    async def telegram(self,method,token=None,**payload):
        token=token or self.vault.get('telegram','')
        if not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}',token):raise SetupError('Проверьте токен, полученный у BotFather.')
        async with self.client() as client:
            response=await client.post('https://api.telegram.org/bot'+token+'/'+method,json=payload)
            data=response.json()
        if not response.is_success or not data.get('ok'):raise SetupError('Telegram не принял запрос '+method+'. Проверьте токен и подключение.')
        return data.get('result')

    async def save_bot(self,token,owner,group=None):
        if not isinstance(owner,int) or owner<=0:raise SetupError('Укажите свой положительный Telegram User ID или найдите его кнопкой ниже.')
        if group is not None and (not isinstance(group,int) or group>=0):raise SetupError('ID группы должен быть отрицательным числом.')
        if self.vault.get('cloud:connection') and self.vault.get('telegram')!=token:
            raise SetupError('Для другого бота создайте отдельную установку: текущее облако уже связано с вашим ботом.')
        bot=await self.telegram('getMe',token)
        if self.vault.get('cloud:connection'):
            result=await self.worker('/admin/setup',{'user_id':owner,'group_id':group})
            if not result.get('ok'):raise SetupError('Обновите облако до 3.2 перед изменением владельца или группы.')
        self.vault.set('telegram',token);self.store.set('user_id',owner)
        self.store.set('group_id',group);self.store.set('group_all',group is not None)
        self.store.set('setup_bot_username',bot['username'])
        return 'Бот @'+bot['username']+' проверен. Владелец: '+str(owner)

    async def bot_link(self,token,group=False):
        bot=await self.telegram('getMe',token)
        self.store.set('setup_bot_username',bot['username'])
        return 'https://t.me/'+bot['username']+('?startgroup=' if group else '?start=')+self.challenge

    async def detect_group(self,token,owner):
        info=await self.telegram('getWebhookInfo',token)
        if info.get('url') or self.runtime.bot.running:raise SetupError('При работающем боте укажите ID группы вручную; текущая маршрутизация не изменяется.')
        updates=await self.telegram('getUpdates',token,timeout=0,limit=100,allowed_updates=['message'])
        for update in reversed(updates):
            message=update.get('message',{});chat=message.get('chat',{});text=message.get('text','')
            if chat.get('type') in ('group','supergroup') and message.get('from',{}).get('id')==owner and text.startswith('/start') and text.endswith(' '+self.challenge):return chat['id']
        raise SetupError('Добавьте бота в группу кнопкой выше, отправьте /start '+self.challenge+' и повторите поиск.')

    async def detect_owner(self,token):
        if self.runtime.bot.running:raise SetupError('Остановите автономного бота перед поиском ID или введите ID вручную.')
        info=await self.telegram('getWebhookInfo',token)
        if info.get('url'):raise SetupError('У бота уже настроено облако. Введите свой ID вручную; существующий webhook не изменён.')
        updates=await self.telegram('getUpdates',token,timeout=0,limit=100,allowed_updates=['message'])
        for update in reversed(updates):
            message=update.get('message',{});sender=message.get('from',{});chat=message.get('chat',{})
            if chat.get('type')=='private' and chat.get('id')==sender.get('id') and message.get('text')=='/start '+self.challenge:
                return sender['id']
        raise SetupError('Откройте бота кнопкой, нажмите «Начать», затем повторите поиск ID.')

    async def catalog(self,provider,key):
        if provider not in API_PROVIDERS or not key.strip():raise SetupError('Выберите сервис и введите его API-ключ.')
        async with self.client() as client:
            if provider=='openrouter':
                check=await client.get(API_PROVIDERS[provider]+'/key',headers={'Authorization':'Bearer '+key.strip()})
                if not check.is_success:raise SetupError('OpenRouter не принял API-ключ: HTTP '+str(check.status_code))
            response=await client.get(API_PROVIDERS[provider]+'/models',headers={'Authorization':'Bearer '+key.strip()})
        if not response.is_success:raise SetupError('Сервис не принял ключ: HTTP '+str(response.status_code))
        rows=response.json().get('data',[])
        models=sorted({row['id'] for row in rows if isinstance(row.get('id'),str)})
        if provider=='openrouter' and 'openrouter/free' not in models:models.insert(0,'openrouter/free')
        if not models:raise SetupError('Сервис не вернул список моделей.')
        return models

    async def worker(self,path,payload):
        connection=self.vault.get('cloud:connection')
        if not connection:raise SetupError('Сначала подключите облако на следующем шаге.')
        url=connection['url'].rstrip('/')
        if not re.fullmatch(r'https://[a-z0-9-]+\.[a-z0-9-]+\.workers\.dev',url):raise SetupError('Неверный адрес облака.')
        async with self.client() as client:
            response=await client.request('GET' if path=='/admin/status' else 'POST',url+path,json=payload,headers={'Authorization':'Bearer '+self.vault.get('cloud:admin_secret','')})
        if not response.is_success:raise SetupError('Облако не приняло настройку: HTTP '+str(response.status_code))
        return response.json()

    async def save_provider(self,provider,model='',key='',password=''):
        if provider=='chatgpt' and not self.runtime.auth.active():raise SetupError('Сначала нажмите вход в ChatGPT и завершите авторизацию.')
        if provider in API_PROVIDERS:
            if model not in await self.catalog(provider,key):raise SetupError('Выберите модель из полученного списка.')
        elif provider not in ('chatgpt','local','workers_ai'):raise SetupError('Неизвестное подключение.')
        if password and password!='1234' and not 12<=len(password)<=256:raise SetupError('Пароль доступа: от 12 до 256 символов.')
        value={'provider':provider,'model':model,'key':key.strip(),'password':password}
        self.vault.set('setup:provider',value)
        if self.vault.get('cloud:connection'):await self.apply_provider(value)
        return 'Подключение сохранено.'

    async def apply_provider(self,value):
        provider=value['provider']
        if provider=='chatgpt':
            record=self.vault.get('account:'+self.runtime.auth.active())
            if not record:raise SetupError('Сначала выполните вход в ChatGPT.')
            value={**value,'credentials':record,'model':self.store.get('model','')}
        result=await self.worker('/admin/connection',{'action':'owner_provider',**value})
        if not result.get('ok'):raise SetupError('Для настройки подключения обновите облачный Worker до 3.2.')
        password=value.get('password')
        if password and provider in ('local','chatgpt'):
            self.vault.set('cloud:local_access_code' if provider=='local' else 'cloud:shared_access_code',password)

    async def sign_in(self):
        if self.runtime.bot.running:raise SetupError('Остановите автономного бота перед сменой аккаунта ChatGPT.')
        await self.runtime.auth.sign_in()
        models=await self.runtime.inference.models()
        if models and not self.store.get('model'):self.store.set('model',models[0]['slug'])
        if self.vault.get('cloud:connection'):await self.apply_provider({'provider':'chatgpt','password':''})
        return 'ChatGPT подключён. Пароль вводится только на официальном сайте.'

    async def install_engine(self):
        async with self.runtime.setup_install_lock:return await self._install_engine()

    async def _install_engine(self):
        root=self.runtime.local_ai.root;root.mkdir(parents=True,exist_ok=True)
        executable=root/'ollama/ollama.exe'
        if executable.is_file():return 'Движок уже установлен.'
        self.progress('Получаю официальный пакет Ollama…')
        async with self.client() as client:
            release=await client.get('https://api.github.com/repos/ollama/ollama/releases/tags/v0.40.21');release.raise_for_status()
        asset=next((a for a in release.json().get('assets',[]) if a['name']=='ollama-windows-amd64.zip'),None)
        if not asset or not str(asset.get('digest','')).startswith('sha256:'):raise SetupError('У официального пакета нет SHA-256. Установка не выполнена.')
        if not 0<asset['size']<8*1024**3 or shutil.disk_usage(root).free<asset['size']*3:raise SetupError('Для движка недостаточно места на диске.')
        archive=root/'ollama-download.zip.part'
        downloaded=archive.stat().st_size if archive.exists() else 0
        if downloaded>asset['size']:archive.unlink();downloaded=0
        def prefix_hash():
            digest=hashlib.sha256()
            if archive.exists():
                with archive.open('rb') as stream:
                    while block:=stream.read(1024*1024):digest.update(block)
            return digest
        digest=await asyncio.to_thread(prefix_hash);last=-1
        async with self.client(follow_redirects=True) as client:
            async with client.stream('GET',asset['browser_download_url'],headers={'Range':'bytes='+str(downloaded)+'-'} if downloaded else {}) as response:
                if response.status_code==416 and downloaded==asset['size']:pass
                else:
                    response.raise_for_status()
                    if response.status_code==206:
                        if not response.headers.get('Content-Range','').startswith('bytes '+str(downloaded)+'-'):raise SetupError('Сервер вернул неверный диапазон загрузки.')
                    else:downloaded=0;digest=hashlib.sha256()
                    with archive.open('ab' if response.status_code==206 else 'wb') as output:
                        async for block in response.aiter_bytes(1024*1024):
                            downloaded+=len(block)
                            if downloaded>asset['size']:raise SetupError('Размер скачивания не совпал с официальным пакетом.')
                            output.write(block);digest.update(block)
                            percent=downloaded*100//asset['size']
                            if percent!=last:self.progress('Ollama: скачано '+str(percent)+'%');last=percent
        if downloaded!=asset['size'] or digest.hexdigest()!=asset['digest'][7:]:
            archive.unlink(missing_ok=True)
            raise SetupError('Контрольная сумма движка не совпала. Повторите скачивание.')
        self.progress('Проверка SHA-256 пройдена. Распаковываю движок…')
        def extract():
            with tempfile.TemporaryDirectory(prefix='ollama-stage-',dir=root) as folder:
                with zipfile.ZipFile(archive) as zipped:
                    for entry,destination in safe_zip_members(zipped,folder):
                        if entry.is_dir():destination.mkdir(parents=True,exist_ok=True)
                        else:
                            destination.parent.mkdir(parents=True,exist_ok=True)
                            with zipped.open(entry) as src,destination.open('wb') as dst:shutil.copyfileobj(src,dst)
                if not (Path(folder)/'ollama.exe').is_file():raise SetupError('В пакете отсутствует движок.')
                (Path(folder)).rename(root/'ollama')
        task=asyncio.create_task(asyncio.to_thread(extract))
        try:await asyncio.shield(task)
        except asyncio.CancelledError:
            await task;raise
        archive.unlink()
        return 'Движок установлен без автозапуска Windows.'

    async def ensure_engine(self):
        service=self.runtime.local_ai
        if not (service.root/'ollama/ollama.exe').is_file():raise SetupError('Сначала установите движок.')
        if service.process is None and (self.engine_task is None or self.engine_task.done()):self.engine_task=asyncio.create_task(service.run())
        for _ in range(60):
            if service.process is not None:
                async with httpx.AsyncClient(trust_env=False,timeout=2) as client:
                    try:
                        if (await client.get(service.url+'/api/version')).is_success:return
                    except httpx.HTTPError:pass
            if self.engine_task and self.engine_task.done():raise SetupError('Порт 11434 занят другим сервером или движок не запустился. Закройте отдельный Ollama и повторите.')
            await asyncio.sleep(.5)
        raise SetupError('Не удалось запустить локальный движок.')

    async def install_model(self,name):
        if name not in MODEL_NAMES:raise SetupError('Выберите одну из поддерживаемых моделей.')
        if not (self.runtime.local_ai.root/'ollama/ollama.exe').is_file():await self.install_engine()
        await self.ensure_engine()
        if shutil.disk_usage(self.runtime.local_ai.root).free<8*1024**3:raise SetupError('Недостаточно места на диске для модели.')
        self.progress('Скачиваю '+name+'. Веса не загружаются в видеопамять…')
        async with httpx.AsyncClient(trust_env=False,timeout=httpx.Timeout(None,connect=3)) as client:
            async with client.stream('POST',self.runtime.local_ai.url+'/api/pull',json={'model':name,'stream':True}) as response:
                response.raise_for_status();complete=False;last=''
                async for line in response.aiter_lines():
                    if not line:continue
                    event=json.loads(line)
                    if event.get('error'):raise SetupError('Движок не смог скачать модель. Проверьте сеть и свободное место; повторный запуск продолжит загрузку.')
                    status=event.get('status','')
                    if event.get('total'):status+=' '+str(100*event.get('completed',0)//event['total'])+'%'
                    if status!=last:self.progress(name+': '+status);last=status
                    if event.get('status')=='success':complete=True
                if not complete:raise SetupError('Скачивание прервалось. Повторите — готовые части сохраняются.')
        self.store.set('local_ai_enabled',True)
        return name+' установлена. Загрузить её в память можно отдельной кнопкой.'
