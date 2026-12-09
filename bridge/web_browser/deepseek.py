"""Desktop-only official DeepSeek Web adapter. No private HTTP API or stealth."""
import asyncio
import re
import sqlite3
import time
from urllib.parse import urlsplit

from .engine import configure_bundled_engine
from .policy import BrowserError, require_remote_permission

ORIGIN = 'https://chat.deepseek.com'
PERMISSION = {'source':'owner_reported_service_permission','scope':['send_messages','read_answers']}


def official_chat(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'chat.deepseek.com' or not re.fullmatch(r'/a/chat/s/[A-Za-z0-9-]+', parsed.path) or parsed.query or parsed.fragment:
        raise BrowserError('invalid_chat', 'Некорректный адрес диалога DeepSeek.')
    return url


class DeepSeekStore:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS threads(namespace TEXT,user INTEGER,dialog TEXT,url TEXT,
          PRIMARY KEY(namespace,user,dialog));
        CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,state TEXT);
        UPDATE operations SET state='uncertain' WHERE state='submitted';''')

    def url(self, namespace, user, dialog):
        row=self.db.execute('SELECT url FROM threads WHERE namespace=? AND user=? AND dialog=?',(namespace,user,dialog)).fetchone()
        return official_chat(row[0]) if row else None

    def bind(self, namespace, user, dialog, url):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO threads VALUES(?,?,?,?)',(namespace,user,dialog,official_chat(url)))

    def begin(self, identity):
        with self.db:
            if self.db.execute('SELECT 1 FROM operations WHERE id=?',(identity,)).fetchone():
                raise BrowserError('duplicate', 'Этот запрос уже отправлялся. Автоматического повтора нет.')
            self.db.execute("INSERT INTO operations VALUES(?,'submitted')",(identity,))

    def finish(self, identity, state):
        with self.db:self.db.execute('UPDATE operations SET state=? WHERE id=?',(state,identity))

    def close(self):self.db.close()


class DeepSeekWeb:
    def __init__(self, root, headless=True, notify=None):
        root.mkdir(parents=True,exist_ok=True)
        self.profile=root/'embedded-profile'
        self.store=DeepSeekStore(root/'web-dialogs.db')
        self.context=self.playwright=None
        self.start_lock=asyncio.Lock()
        self.slots=asyncio.Semaphore(2)
        self.locks={}
        self.pending=0
        self.headless=headless
        self.notify=notify or (lambda message:None)

    async def start(self):
        async with self.start_lock:
            if self.context and self.context.browser and self.context.browser.is_connected():return
            if self.playwright:
                await self.playwright.stop();self.playwright=None;self.context=None
            require_remote_permission('deepseek',PERMISSION)
            configure_bundled_engine()
            from playwright.async_api import async_playwright
            self.playwright=await async_playwright().start()
            try:
                self.context=await self.playwright.chromium.launch_persistent_context(
                    str(self.profile),channel='chromium',headless=self.headless,
                    viewport={'width':1100,'height':760},reduced_motion='reduce',accept_downloads=False)
                for page in self.context.pages:await page.close()
            except Exception:
                await self.playwright.stop();self.playwright=None
                raise BrowserError('profile_busy','Закройте ручное окно DeepSeek и попробуйте снова.') from None

    async def close(self):
        if self.context:await self.context.close();self.context=None
        if self.playwright:await self.playwright.stop();self.playwright=None
        self.store.close()

    async def probe(self):
        await self.start()
        async with self.slots:
            page=await self.context.new_page()
            try:
                await page.goto(ORIGIN+'/',wait_until='domcontentloaded',timeout=45000)
                await page.locator('textarea').wait_for(state='visible',timeout=20000)
                if urlsplit(page.url).path.startswith('/sign'):
                    raise BrowserError('manual_login','Нужен ручной вход в DeepSeek.')
                await self.check_error(page)
                return {'authenticated':True}
            finally:await page.close()

    async def generate(self, spec):
        user=spec.get('user_id');dialog=str(spec.get('dialog_id',''));namespace=spec.get('connection_id')
        if not isinstance(user,int) or user<=0 or not isinstance(namespace,str) or not namespace or not dialog:
            raise BrowserError('identity','Некорректное назначение диалога.')
        prompt=spec.get('prompt','');instruction=spec.get('instruction','')
        if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>32000:
            raise BrowserError('input_limit','Пустой или слишком большой запрос для DeepSeek Web.')
        if self.pending>=10:raise BrowserError('queue_full','Очередь DeepSeek заполнена. Попробуйте позже.')
        self.pending+=1
        key=(namespace,user,dialog)
        lock=self.locks.setdefault(key,asyncio.Lock())
        started=time.perf_counter();page=None;submitted=False
        identity=str(spec['job_id'])
        try:
            async with lock,self.slots,asyncio.timeout(240):
                await self.start()
                page=await self.context.new_page()
                url=self.store.url(*key)
                await page.goto(url or ORIGIN+'/',wait_until='domcontentloaded',timeout=45000)
                editor=page.locator('textarea')
                await editor.wait_for(state='visible',timeout=30000)
                if url:
                    await page.locator('.ds-assistant-message-main-content').first.wait_for(state='visible',timeout=30000)
                await self.check_error(page)
                if not url and urlsplit(page.url).path not in ('','/'):
                    raise BrowserError('site_changed','DeepSeek открыл прежний диалог вместо нового. Запрос не отправлен.')
                await self.toggle(page,'Умный поиск|Search',bool(spec.get('search')))
                await self.toggle(page,'Глубокое мышление|DeepThink',bool(spec.get('thinking')))
                text=(('Общие инструкции для этого диалога:\n'+instruction+'\n\nЗапрос пользователя:\n') if instruction else '')+prompt
                await editor.fill(text)
                send=page.locator('[role="button"].ds-button--primary')
                try:
                    await page.wait_for_function("""()=>{const e=document.querySelector('[role="button"].ds-button--primary');return e&&!e.classList.contains('ds-button--disabled')&&e.querySelector('svg path')?.getAttribute('d')?.startsWith('M8.3125');}""",timeout=5000)
                except Exception:
                    raise BrowserError('busy','DeepSeek ещё обрабатывает предыдущий запрос. Дождитесь ответа или создайте /0.') from None
                # Virtualised chat history may unmount old messages; counts are
                # not a safe cursor. Track the last rendered message key instead.
                old_keys=await page.locator('[data-virtual-list-item-key]:has(.ds-assistant-message-main-content)').evaluate_all("es=>es.map(e=>e.getAttribute('data-virtual-list-item-key'))")
                self.store.begin(identity);submitted=True
                # Click the verified site send control, not keyboard preferences
                # which can differ between accounts. No undocumented HTTP API.
                await send.click()
                for _ in range(120):
                    await self.check_error(page)
                    if re.fullmatch(r'https://chat\.deepseek\.com/a/chat/s/[A-Za-z0-9-]+',page.url):break
                    await asyncio.sleep(.25)
                else:raise BrowserError('incomplete','DeepSeek не подтвердил отправку. Запрос автоматически не повторялся.')
                self.store.bind(*key,page.url)
                answer=await self.wait_answer(page,old_keys)
                self.store.finish(identity,'done')
                return {'text':answer,'web_used':False,'web_enabled':bool(spec.get('search')),
                    'timing':{'first_token_ms':None,'inference_ms':round((time.perf_counter()-started)*1000)}}
        except BaseException:
            if submitted:self.store.finish(identity,'uncertain')
            raise
        finally:
            if page:await page.close()
            self.pending-=1
            if not lock.locked() and not getattr(lock,'_waiters',None):self.locks.pop(key,None)

    async def check_error(self,page):
        # Inspect only visible page messages. Never log the page or authentication data.
        messages=page.locator('[role="alert"],.ds-toast,.ds-notification,.ds-message--error')
        text='\n'.join(await messages.all_inner_texts())
        if urlsplit(page.url).path.startswith(('/sign','/login')):
            raise BrowserError('manual_login','Нужен повторный ручной вход в DeepSeek на компьютере.')
        challenges=page.locator('iframe[src*="captcha"],iframe[src*="challenge"]')
        for frame in await challenges.all():
            # The site also mounts an invisible passive challenge frame during
            # ordinary requests. Its mere presence is not a manual CAPTCHA.
            box=await frame.bounding_box()
            if await frame.is_visible() and box and box['width']>=150 and box['height']>=50:
                # Give the site's own automatic connection check time to finish.
                # Never click or solve the challenge, or send another request.
                if not self.headless:self.notify('DeepSeek: пройдите ручную проверку в открытом окне браузера.')
                try:await frame.wait_for(state='hidden',timeout=180000 if not self.headless else 10000)
                except Exception:
                    raise BrowserError('captcha','DeepSeek запросил ручную проверку в браузере.') from None
        for pattern,code,message in (
            (r'Please log in|Log in to DeepSeek|Войти в DeepSeek','manual_login','Нужен повторный ручной вход в DeepSeek на компьютере.'),
            (r'Verify you are human|验证码|Проверка безопасности|CAPTCHA','captcha','DeepSeek запросил ручную проверку в браузере.'),
            (r'Too many requests|Rate limit|Слишком много запросов|达到.*上限','rate_limited','Достигнут лимит DeepSeek. Повторите позже.'),
            (r'Network error|Server is busy|服务器繁忙|Ошибка сети','offline','DeepSeek временно недоступен. Повторите вручную.')):
            if re.search(pattern,text,re.I):raise BrowserError(code,message)

    @staticmethod
    async def toggle(page, name, enabled):
        control=page.locator('.ds-toggle-button').filter(has_text=re.compile('^(?:'+name+')$',re.I))
        if await control.count()!=1:raise BrowserError('site_changed','Не найдены переключатели DeepSeek. Требуется обновление адаптера.')
        state=await control.evaluate('''e=>({pressed:e.getAttribute('aria-pressed'),checked:e.getAttribute('aria-checked'),class:e.className})''')
        active=state['pressed']=='true' or state['checked']=='true' or 'ds-toggle-button--selected' in state['class']
        if active!=enabled:await control.click()
        if (await control.get_attribute('aria-pressed'))!=str(enabled).lower():
            raise BrowserError('site_changed','DeepSeek не подтвердил переключение режима.')

    async def wait_answer(self,page,old_keys):
        # Completion must be proved by site controls, never by text inactivity alone.
        for _ in range(900):
            await self.check_error(page)
            answers=page.locator('.ds-assistant-message-main-content')
            if await answers.count():
                answer=answers.last
                state=await answer.evaluate('''e=>{const w=e.closest('[data-virtual-list-item-key]');return {key:w?.getAttribute('data-virtual-list-item-key'),actions:w?.querySelectorAll('[role=button]').length||0};}''')
                if state['key'] and state['key'] not in old_keys and state['actions']>=4:
                    text=await self.markdown(answer)
                    if text.strip():return text[:128000]
            await asyncio.sleep(.25)
        raise BrowserError('incomplete','DeepSeek не подтвердил завершение ответа. Запрос автоматически не повторялся.')

    @staticmethod
    async def markdown(answer):
        # Read DOM text/links only. Do not use the system clipboard shared with the user.
        return await answer.evaluate(r'''root=>{
          function walk(e){
            if(e.nodeType===Node.TEXT_NODE)return e.textContent;
            if(e.nodeType!==Node.ELEMENT_NODE)return '';
            const tag=e.tagName,inner=()=>[...e.childNodes].map(walk).join('');
            if(tag==='BR')return '\n';
            if(tag==='PRE')return '\n```\n'+e.innerText.trim()+'\n```\n';
            if(tag==='TABLE'){
              const rows=[...e.rows].map(r=>[...r.cells].map(c=>c.innerText.replace(/\n/g,' ').replace(/\|/g,'\\|')));
              if(!rows.length)return '';
              return '\n'+rows.map((r,i)=>'| '+r.join(' | ')+' |'+(i===0?'\n| '+r.map(()=>'---').join(' | ')+' |':'')).join('\n')+'\n';
            }
            if(tag==='A'){const href=e.getAttribute('href')||'';return /^https?:\/\//.test(href)?'['+inner()+']('+href+')':inner();}
            if(tag==='LI')return '\n• '+inner();
            if(['P','DIV','H1','H2','H3','BLOCKQUOTE'].includes(tag))return '\n'+inner()+'\n';
            return inner();
          }
          return walk(root).replace(/\n{3,}/g,'\n\n').trim();
        }''')
