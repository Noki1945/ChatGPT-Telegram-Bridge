"""One bundled Chromium, bounded pages; only the owned localhost fixture."""
import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .policy import BrowserError, local_origin


def configure_bundled_engine():
    if getattr(sys, 'frozen', False):
        path = Path(sys._MEIPASS)/'browser-engine'
        if path.is_dir(): os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(path)


class LocalBrowser:
    def __init__(self, origin, profile):
        self.origin = local_origin(origin)
        self.profile = Path(profile)
        self.context = self.playwright = None
        self.pages = 0
        self.peak_pages = 0
        self.blocked_requests = 0

    async def __aenter__(self):
        configure_bundled_engine()
        from playwright.async_api import async_playwright
        self.playwright = await async_playwright().start()
        try:
            # Chromium's new headless mode shares one binary with manual headed
            # mode; do not bundle a second headless-shell engine.
            self.context = await self.playwright.chromium.launch_persistent_context(
                str(self.profile),channel='chromium',headless=True,
                viewport={'width':960,'height':720},reduced_motion='reduce',
                accept_downloads=False,service_workers='block')
            async def route(request):
                parsed = urlsplit(request.request.url)
                origin = f'{parsed.scheme}://{parsed.netloc}'
                if origin != self.origin or request.request.resource_type in ('media','font'):
                    self.blocked_requests += 1
                    await request.abort()
                else: await request.continue_()
            await self.context.route('**/*',route)
            for page in self.context.pages: await page.close()
            return self
        except Exception:
            await self.close()
            raise BrowserError('browser_start', 'Не удалось открыть комплектный Chromium. Проверьте наличие движка и блокировку профиля.') from None

    async def page(self, path):
        if not path.startswith('/chat/') or '?' in path or '#' in path or '..' in path or '\\' in path:
            raise BrowserError('invalid_path','Некорректный путь тестового диалога.')
        page = await self.context.new_page()
        self.pages += 1
        self.peak_pages = max(self.peak_pages,self.pages)
        try:
            await page.goto(self.origin+path,wait_until='domcontentloaded',timeout=10000)
            return page
        except BaseException:
            await self.release(page)
            raise

    async def release(self, page):
        try: await page.close()
        finally: self.pages -= 1

    async def close(self):
        try:
            if self.context: await self.context.close()
        finally:
            if self.playwright: await self.playwright.stop()
            self.context = self.playwright = None

    async def __aexit__(self,*args): await self.close()


class FixtureQueue:
    def __init__(self, browser, store, concurrency=2, capacity=10):
        if not 1 <= concurrency <= 2 or capacity < concurrency:
            raise ValueError('Invalid queue limits')
        self.browser,self.store = browser,store
        self.slots = asyncio.Semaphore(concurrency)
        self.capacity = capacity
        self.waiting = 0
        self.dialog_locks = {}

    async def generate(self, identity, profile, user, number, prompt, search=False, thinking=False, timeout=10):
        if self.waiting >= self.capacity:
            raise BrowserError('queue_full','Очередь заполнена. Повторите позже.')
        self.store.enqueue(identity,profile,user,number,prompt)
        self.waiting += 1
        dialog_key = (profile,user,number)
        lock,count = self.dialog_locks.get(dialog_key,(asyncio.Lock(),0))
        self.dialog_locks[dialog_key] = (lock,count+1)
        page = None; submitted = False
        try:
            # A waiting request for the same chat must not occupy a browser slot.
            async with lock, self.slots, asyncio.timeout(timeout):
                chat = self.store.chat(profile,user,number)
                page = await self.browser.page(chat['path'])
                await page.get_by_role('textbox',name='Message').fill(prompt)
                await page.get_by_role('checkbox',name='Search').set_checked(search)
                await page.get_by_role('checkbox',name='Thinking').set_checked(thinking)
                self.store.state(identity,'running')
                # After dispatch the outcome is uncertain if cancellation/network
                # interrupts us. Never replay a potentially submitted question.
                submitted = True
                await page.get_by_role('button',name='Send',exact=True).click()
                while True:
                    state = await page.get_by_test_id('answer').get_attribute('data-state')
                    if state == 'done': break
                    if state in ('manual_login','captcha','rate_limited','offline'):
                        raise BrowserError(state,'Тестовый провайдер остановлен: '+state)
                    await asyncio.sleep(.025)
                text = await page.get_by_test_id('answer').inner_text()
                if not text.strip() or len(text.encode()) > 128000:
                    raise BrowserError('invalid_answer','Неполный или слишком большой ответ.')
                result={'text':text,'search':search,'thinking':thinking}
                self.store.state(identity,'done',result)
                return result
        except BaseException:
            self.store.state(identity,'uncertain' if submitted else 'failed_before_send')
            raise
        finally:
            try:
                if page: await self.browser.release(page)
            finally:
                self.waiting -= 1
                _,count = self.dialog_locks[dialog_key]
                if count == 1: del self.dialog_locks[dialog_key]
                else: self.dialog_locks[dialog_key] = (lock,count-1)
