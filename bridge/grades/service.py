"""One monitor alongside the existing bot, with a persistent delivery outbox."""
import asyncio
import json
import os
import time
import httpx
from .client import SchoolClient, GradeError, ManualLogin, SessionExpired
from .core import PROMPT, changes, model_payload, report, verified_summary
from .storage import GradeStore
from .schedule import automatic_due
from ..storage import data_dir
from ..commands import reasoning_levels
from ..cloud_agent import CloudAgent
from .status import sync_settings, status_text

ALIASES = {'g1': 'gc', 'g2': 'g', 'g3': 'ga', 'g4': 'gu', 'g5': 'gh', 'g6': 'gn', 'g7': 'gs'}
COMMANDS = {'g', 'ga', 'gc', 'gu', 'gh', 'gn', 'gs', 'gm', *ALIASES}
HELP = 'Оценки — меню:\n/g1 — Что изменилось\n/g2 — Ниже 4,5\n/g3 — Все оценки\n/g4 — Проверить сейчас\n/g5 — История\n/g6 — Уведомления вкл/выкл\n/g7 — Состояние\n/gm — Это меню'


def select_model(catalog):
    # Real catalogue only. Price metadata wins over a name-based fallback preference.
    choices = [m for m in catalog if any(e in reasoning_levels(m) for e in ('none', 'minimal', 'low'))]
    preferred = next((m for m in choices if m['slug'] == 'gpt-6-luna'), None)
    if preferred: return preferred['slug']
    cheap = [m for m in choices if any(x in m['slug'] for x in ('luna', 'nano', 'mini'))]
    if not cheap: return None  # Do not silently use a large model or paid API.
    cheap.sort(key=lambda m: (m.get('pricing', {}).get('output', float('inf')), m['slug']))
    return cheap[0]['slug']


class GradeMonitor:
    def __init__(self, vault, owner, auth=None, inference=None):
        self.vault, self.owner, self.auth, self.inference = vault, owner, auth, inference
        self.store = GradeStore(data_dir() / 'grades.db')
        self.guard = asyncio.Lock()
        self.wake = asyncio.Event()
        self.force = False
        self.last_error = None
        self.running = False

    def settings(self):
        settings = self.vault.get('grade:settings', {})
        if self.vault.get('cloud:connection'):
            settings['_shared_cloud'] = True
            return settings
        if os.environ.get('GRADE_INTERVAL'): settings['interval'] = max(900, int(os.environ['GRADE_INTERVAL']))
        if os.environ.get('GRADE_FIVE_WEIGHT'): settings['five_weight'] = os.environ['GRADE_FIVE_WEIGHT']
        return settings

    async def remote(self, action, payload=None):
        connection = self.vault.get('cloud:connection')
        async with httpx.AsyncClient(timeout=30, base_url=connection['url'], headers={
            'Authorization': 'Bearer '+connection['desktop_secret']}) as client:
            response = await client.post('/grades/'+action, json=payload or {})
            response.raise_for_status()
            return response.json()

    async def summarize(self, snapshot, delta, text):
        if not self.inference or not self.auth or not self.settings().get('ai_brief', False):
            return text
        try:
            catalog = await self.inference.models(cached=True)
            selected = select_model(catalog)
            if not selected: return text
            supported = reasoning_levels(next(m for m in catalog if m['slug'] == selected))
            effort = next(e for e in ('none', 'minimal', 'low') if e in supported)
            access = await self.auth.token()
            result = await CloudAgent.generate({'access': access, 'body': {
                'model': selected, 'reasoning': {'effort': effort},
                'instructions': PROMPT+' Пиши не более 500 выходных токенов.', 'input': [{'role': 'user', 'content': json.dumps(model_payload(snapshot, delta, text), ensure_ascii=False)}],
                'store': False, 'stream': True}})
            return verified_summary(result['text'], text)
        except Exception:
            return text  # Incomplete response, quota or auth failure must not lose the report.

    async def check(self, force=False):
        if self.guard.locked(): return {'busy': True}
        async with self.guard:
            settings = self.settings()
            connection = self.vault.get('cloud:connection')
            if not settings.get('enabled'):
                return {'disabled': True}
            pinned_owner = self.vault.get('grade:owner')
            if pinned_owner and pinned_owner != self.owner:
                return {'error': 'owner_changed'}
            if connection:
                lease = await self.remote('claim', {'force': force})
                token = lease.get('token')
                if not token: return {'busy': True}
                if lease.get('school_session'):
                    self.vault.set('grade:session', lease['school_session'])
            else:
                if not force and not automatic_due(time.time(), self.store.status().get("last_attempt")): return {"scheduled": True}
                token = self.store.claim(force)
                if not token: return {'busy': True}
            try:
                async with asyncio.timeout(480):
                    async with SchoolClient(self.vault, settings) as client:
                        try:
                            snapshot = await client.snapshot()
                        except GradeError as error:
                            if type(error) is GradeError and settings.get('browser_fallback') and not self.vault.get('grade:blocked') and not self.vault.get('grade:reports_after', 0) > time.time():
                                from .browser_login import manual_browser_login
                                await manual_browser_login(self.vault, settings)
                                async with SchoolClient(self.vault, settings) as retry:
                                    snapshot = await retry.snapshot()
                            else: raise
                if connection:
                    result = await self.remote('commit', {'token': token, 'snapshot': snapshot,
                        'school_session': self.vault.get('grade:session'),
                        'report': report(snapshot, changes(lease.get('snapshot'), snapshot), previous=lease.get('snapshot'), five_weight=settings.get('five_weight', '10'))})
                    if result.get('snapshot'):
                        self.mirror(result)
                else:
                    previous = self.store.status()['snapshot']; delta = changes(previous, snapshot)
                    formatted = None
                    if delta:
                        # One independent request per change batch; never the chat history.
                        formatted = await self.summarize(snapshot, delta, report(snapshot, delta, previous=previous))
                    result = self.store.commit(token, snapshot, int(settings.get('interval', 900)), settings.get('five_weight', '10'), formatted)
                self.last_error = None
                return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                code = exc.code if isinstance(exc, GradeError) else 'unavailable'
                if isinstance(exc, SessionExpired):
                    self.vault.set('grade:session', {})
                if isinstance(exc, ManualLogin):
                    self.vault.set('grade:blocked', True)
                if connection:
                    await self.remote('fail', {'token': token, 'error': code, 'reports_after': self.vault.get('grade:reports_after', 0)})
                else:
                    self.store.fail(token, code)
                self.last_error = code
                return {'error': code}

    def mirror(self, result):
        # A local read cache only: D1 is authoritative when connected.
        sync_settings(self.vault, result)
        self.vault.set('grade:status', {k: result[k] for k in ('enabled','mode','interval','quota_alerts_configured','checked','last_attempt','next_check','reports_after','active_executor','checking','error','diagnostic','pending','notifications') if k in result})
        with self.store.lock, self.store.db:
            if 'snapshot' in result:
                self.store.db.execute('UPDATE grade_state SET snapshot=?,revision=?,checked=?,error=?,notifications=? WHERE id=1',
                    (json.dumps(result.get('snapshot')), result.get('revision', 0), result.get('checked'), result.get('error'), int(result.get('notifications', True))))
            else:
                self.store.db.execute('UPDATE grade_state SET checked=?,error=?,notifications=? WHERE id=1',
                    (result.get('checked'), result.get('error'), int(result.get('notifications', True))))
            if 'next_check' in result:
                self.store.db.execute('UPDATE grade_state SET next_check=? WHERE id=1', (result['next_check'],))
            for h in result.get('history', []):
                self.store.db.execute('INSERT OR REPLACE INTO grade_history VALUES(?,?,?,?,?,?)',
                    (h['revision'], json.dumps(h['snapshot']), json.dumps(h['changes']), h['report'], json.dumps(h['averages']), h['created']))

    async def deliver(self):
        if type(self.owner) is not int or self.owner <= 0 or self.vault.get('cloud:connection'): return
        token = self.vault.get('telegram')
        if not token: return
        async with httpx.AsyncClient(timeout=25) as client:
            for item in self.store.pending():
                self.store.delivery(item['id'], 'sending')
                try:
                    r = await client.post('https://api.telegram.org/bot'+token+'/sendMessage',
                        json={'chat_id': self.owner, 'text': item['text']})
                    body = r.json()
                    if body.get('ok'):
                        self.store.delivery(item['id'], 'sent', body['result']['message_id'])
                    elif r.status_code == 429:
                        self.store.delivery(item['id'], 'pending')
                        break
                    else:
                        self.store.delivery(item['id'], 'pending')
                        break
                except httpx.ConnectError:
                    self.store.delivery(item['id'], 'pending'); break
                except Exception:
                    # Telegram has no idempotency key. Read timeout may mean delivered.
                    self.store.delivery(item['id'], 'uncertain'); break

    async def run(self):
        self.running = True
        try: await self.run_loop()
        finally: self.running = False

    async def run_loop(self):
        try: await self.register_menu()
        except Exception: pass
        while True:
            try:
                if self.vault.get('cloud:connection'):
                    ready = bool(self.vault.get('grade:credentials') or self.vault.get('grade:session') or os.environ.get('GRADE_LOGIN')) and not self.vault.get('grade:blocked', False)
                    state = await self.remote('state', {'monitor': ready, 'since': self.store.status()['revision']})
                    self.mirror(state)
                    if ready and state.get('enabled') and state.get('mode', 'auto') != 'cloud':
                        await self.check(self.force or state.get('force', False))
                elif self.settings().get('enabled'):
                    await self.check(self.force)
                    await self.deliver()
            except asyncio.CancelledError: raise
            except Exception:
                self.last_error = 'unavailable'
            self.force = False; self.wake.clear()
            try: await asyncio.wait_for(self.wake.wait(), timeout=60)
            except TimeoutError: pass

    async def register_menu(self):
        if type(self.owner) is not int or self.owner <= 0 or self.vault.get('grade:menu') == 'numbered-v1': return
        token = self.vault.get('telegram')
        if not token: return
        scope = {'type': 'chat', 'chat_id': self.owner}
        async with httpx.AsyncClient(timeout=15) as client:
            base = 'https://api.telegram.org/bot'+token+'/'
            old = (await client.post(base+'getMyCommands', json={'scope': scope})).json()
            commands = {c['command']: c for c in old.get('result', [])}
            for command, label in [('g1','1. Что изменилось'),('g2','2. Ниже 4,5'),('g3','3. Все оценки'),
                ('g4','4. Проверить сейчас'),('g5','5. История'),('g6','6. Уведомления'),('g7','7. Состояние'),
                ('gm','Меню оценок'),('h','Справка'),('l','Диалоги'),('m','Модели'),('s','Остановить ответ')]:
                commands[command] = {'command': command, 'description': label}
            result = (await client.post(base+'setMyCommands', json={'scope': scope, 'commands': list(commands.values())})).json()
            if result.get('ok'): self.vault.set('grade:menu', 'numbered-v1')

    async def command(self, name, argument='', force_event=None):
        if name == 'gm': return HELP
        if name == 'g' and argument.strip() in '1234567' and len(argument.strip()) == 1:
            name, argument = 'g'+argument.strip(), ''
        elif name == 'g' and not argument.strip():
            name = 'gc'
        name = ALIASES.get(name, name)
        state = self.store.status(); snapshot = state['snapshot']
        if name == 'gu':
            self.force = True; self.wake.set()
            return 'Проверка запрошена. Отчёт придёт при изменениях; /gs — состояние.'
        if name == 'gn':
            value = self.store.notifications(None if argument.strip() not in ('on', 'off') else argument.strip() == 'on')
            return 'Уведомления '+('включены.' if value else 'выключены. Мониторинг и история сохраняются.')
        if name == 'gs':
            if self.vault.get('cloud:connection'):
                state.update(self.vault.get('grade:status', {}))
            else:
                state.update(reports_after=self.vault.get('grade:reports_after',0),active_executor='desktop' if self.running else 'offline')
            state['error'] = state.get('error') or self.last_error
            return status_text(state, self.settings())
        if not snapshot: return 'Данные ещё не загружены. /gu — проверить, /gs — состояние.'
        if name in ('g', 'ga'): return report(snapshot, all_subjects=name == 'ga', five_weight=self.settings().get('five_weight', '10'))
        history = self.store.history(1 if name == 'gc' else 5)
        if name == 'gc':
            delta = json.loads(history[0]['changes']) if history else []
            delta = [d for d in delta if d['kind'] != 'baseline']
            return ('' if delta else 'Изменений оценок пока нет.\n')+report(snapshot, delta, five_weight=self.settings().get('five_weight', '10'))
        return '\n\n'.join(report(json.loads(h['snapshot']), json.loads(h['changes']), five_weight=self.settings().get('five_weight', '10')) for h in history) or 'Изменений ещё нет.'
