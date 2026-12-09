import asyncio
import json
import logging
import re
import time

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter, TelegramUnauthorizedError, TelegramConflictError
from aiogram.types import ReplyParameters, InlineKeyboardMarkup
from .bot_menu import page as menu_page, callback_message, model_markup

from .inference import context_window, InferenceError
from .media import Media
from .commands import parse_command, reasoning_levels, resolve_effort

log = logging.getLogger('bridge')
HELP = '/0 — новый диалог\n/номер или /название — открыть диалог\n/название | вопрос — открыть и спросить\nОбычный текст — продолжить текущий\n/l список · /n имя — переименовать\n/m модели · /t усилие · /w кратко\n/g оценки · /s стоп · /h помощь\n/settings — настройки с кнопками\n/account — аккаунт нейросети · /diary — дневник'


def authorized(msg, user, group, group_all=False):
    sender, chat = msg.get('from', {}), msg.get('chat', {})
    if not sender.get('id') or sender.get('is_bot') or msg.get('sender_chat'):
        return False
    return (sender['id'] == user and chat.get('type') == 'private' and chat.get('id') == user) or (
        chat.get('type') in ('group', 'supergroup') and group is not None and chat.get('id') == group
        and (group_all or sender['id'] == user))


def split_text(text, limit=3900):
    # Telegram counts UTF-16 units; keep surrogate pairs intact.
    chunks, current, size = [], [], 0
    for char in text:
        units = len(char.encode('utf-16-le')) // 2
        if size + units > limit:
            chunks.append(''.join(current))
            current, size = [], 0
        current.append(char)
        size += units
    if current:
        chunks.append(''.join(current))
    return chunks


class BridgeBot:
    def __init__(self, store, vault, auth, inference, notify=lambda **kw: None):
        self.store, self.vault, self.auth, self.inference = store, vault, auth, inference
        self.notify = notify
        self.media = Media(store)
        self.running = False
        self.active_task = None
        self.active_chat = None
        self.bot = None
        self.limit_paused = False
        self.grade_monitor = None

    def allowed(self, msg):
        return authorized(msg, self.store.get('user_id'), self.store.get('group_id'), self.store.get('group_all', False))

    async def send(self, chat, text, reply=None, did=None, markup=None):
        for chunk in split_text(text):
            for attempt in range(3):
                try:
                    sent = await self.bot.send_message(chat, chunk, reply_markup=InlineKeyboardMarkup.model_validate(markup) if markup else None, reply_parameters=(
                        ReplyParameters(message_id=reply, allow_sending_without_reply=True) if reply else None))
                    if did:
                        self.store.link(chat, sent.message_id, did)
                    break
                except TelegramRetryAfter as exc:
                    if attempt == 2 or exc.retry_after > 60:
                        raise
                    await asyncio.sleep(exc.retry_after)

    async def run(self):
        token = self.vault.get('telegram')
        if not token or not self.store.get('user_id'):
            raise ValueError('Введите токен бота и разрешённый User ID в настройках.')
        self.bot = Bot(token=token)
        self.running = True
        self.limit_paused = False
        worker = None
        try:
            info = await self.bot.get_me()
            webhook = await self.bot.get_webhook_info()
            if webhook.url:
                raise ValueError('У бота настроен webhook. Удалите его перед long polling или создайте отдельного бота.')
            self.notify(telegram='@' + (info.username or 'bot'))
            worker = asyncio.create_task(self.worker())
            backoff = 1
            while self.running:
                try:
                    updates = await self.bot.get_updates(offset=self.store.get('offset', 0), timeout=25,
                                                        allowed_updates=['message','callback_query'])
                    for update in updates:
                        payload = update.model_dump(mode='json', by_alias=True, exclude_none=True)
                        msg = payload.get('message')
                        if query := payload.get('callback_query'):
                            candidate = callback_message(query)
                            permitted = candidate and self.allowed(candidate)
                            try: await self.bot.answer_callback_query(query['id'],text=None if permitted else 'Откройте личный чат и /settings.')
                            except Exception: pass
                            msg = candidate if permitted else None
                        if msg and self.allowed(msg):
                            if not any(msg.get(k) for k in ('text', 'caption', 'photo', 'document', 'voice')):
                                self.store.set('offset', update.update_id + 1)
                                continue
                            command = (msg.get('text') or '').split('@')[0].split()[0:1]
                            if command == ['/s']:
                                if self.active_task and self.active_chat == msg['chat']['id']:
                                    self.active_task.cancel()
                                await self.send(msg['chat']['id'], 'Остановлено.', msg['message_id'])
                            else:
                                msg['_account'] = self.auth.active()
                                self.store.enqueue(update.update_id, msg)
                        self.store.set('offset', update.update_id + 1)
                    backoff = 1
                except (TelegramUnauthorizedError, TelegramConflictError):
                    raise ValueError('Токен Telegram недействителен или бот запущен в другом приложении.') from None
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning('Polling: %s; retry in %s s', type(exc).__name__, backoff)
                    self.notify(telegram='Переподключение…')
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
        finally:
            self.running = False
            if self.active_task:
                self.active_task.cancel()
                await asyncio.gather(self.active_task, return_exceptions=True)
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            await self.bot.session.close()
            self.notify(telegram='Остановлен', generation='Ожидание')

    async def worker(self):
        while True:
            rows = self.store.rows("SELECT * FROM inbox WHERE status='pending' ORDER BY id LIMIT 1")
            if not rows:
                await asyncio.sleep(.3)
                continue
            first = rows[0]
            msg = json.loads(first['payload'])
            if msg.get('media_group_id'):
                await asyncio.sleep(1.5)
                rows = [r for r in self.store.rows("SELECT * FROM inbox WHERE status='pending' ORDER BY id")
                        if (p := json.loads(r['payload'])).get('media_group_id') == msg['media_group_id']
                        and p['chat']['id'] == msg['chat']['id'] and p.get('from', {}).get('id') == msg.get('from', {}).get('id')]
            messages = [json.loads(r['payload']) for r in rows]
            ids = [r['id'] for r in rows]
            for uid in ids:
                self.store.execute("UPDATE inbox SET status='running' WHERE id=?", (uid,))
            self.active_chat = msg['chat']['id']
            self.active_task = asyncio.create_task(self.handle(messages))
            status = 'done'
            try:
                await self.active_task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    status = 'interrupted'
                    raise
                status = 'cancelled'
            except Exception as exc:
                status = 'failed'
                log.warning('Request failed: %s%s', type(exc).__name__,
                            f' code={exc.code} status={exc.status} request_id={exc.request_id}' if isinstance(exc, InferenceError) else '')
                # Network library exception strings can contain a bot token URL.
                message = str(exc) if isinstance(exc, (ValueError, InferenceError)) else 'Не удалось обработать запрос. Проверьте подключение и вход в ChatGPT.'
                try:
                    await self.send(msg['chat']['id'], message, msg['message_id'])
                except Exception:
                    log.warning('Could not deliver failure notification')
            finally:
                for uid in ids:
                    self.store.execute('UPDATE inbox SET status=? WHERE id=?', (status, uid))
                self.active_task = None
                self.notify(generation='Ожидание')

    async def handle(self, messages):
        if not all(self.allowed(m) for m in messages):
            return
        msg = messages[0]
        chat, mid, account = msg['chat']['id'], msg['message_id'], self.auth.active()
        if any(m.get('_account', account) != account for m in messages):
            raise ValueError('Запрос сохранён для другого аккаунта. Переключите аккаунт и отправьте его повторно.')
        text = '\n'.join(m.get('text') or m.get('caption') or '' for m in messages).strip()
        command = parse_command(text)
        menu = menu_page('settings' if command and command[0] == 'start' else command[0] if command else '')
        if menu:
            if msg['chat'].get('type') != 'private' or msg.get('from', {}).get('id') != self.store.get('user_id'):
                await self.send(chat, 'Личные настройки открываются в личном чате с ботом. Подключения нескольких пользователей пока не включены.', mid)
            else:
                await self.send(chat, menu[0], mid, markup=menu[1])
            return
        if command and command[0] == 'q':
            await self.send(chat, 'В автономном режиме общего счётчика облачных квот нет. Ограничения подключённой нейросети сохраняются.', mid)
            return
        from .grades.service import COMMANDS, HELP as GRADE_HELP
        if command and command[0] in COMMANDS:
            if chat != self.store.get('user_id') or msg.get('from', {}).get('id') != self.store.get('user_id') or msg['chat'].get('type') != 'private':
                await self.send(chat, 'Оценки доступны только владельцу в личном чате бота.', mid)
            elif self.grade_monitor:
                await self.send(chat, await self.grade_monitor.command(*command), mid)
            else:
                await self.send(chat, 'Grade Monitor ещё не настроен в приложении.', mid)
            return
        if command and command[0] in ('h', 'start'):
            await self.send(chat, HELP+'\n\n'+GRADE_HELP+' (только личный чат владельца)', mid)
            return
        if command and command[0] == 'l':
            dialogs = self.store.rows('SELECT id,title FROM dialogs WHERE chat=? AND account=? ORDER BY id DESC LIMIT 40', (chat, account))
            await self.send(chat, '\n'.join(f"/{d['title']}  (#{d['id']})" for d in dialogs) or 'Диалогов пока нет.', mid)
            return
        if not account:
            raise ValueError('Сначала войдите в ChatGPT в приложении Windows.')
        explicit = command and (command[0].isdigit() or command[0] == 'title')
        linked = self.store.linked(chat, msg.get('reply_to_message', {}).get('message_id', 0))
        if explicit:
            if command[0] == 'title':
                title, text = command[1]
                did = self.store.find_title(title, chat, account)
            else:
                did = int(command[0])
                if did == 0:
                    did = self.store.create(chat, account)
                text = command[1]
            self.store.select(did, chat, account)
        elif linked:
            self.store.dialog(linked, chat, account)
            did = linked
        else:
            did = self.store.current(chat, account)
        dialog = self.store.dialog(did, chat, account)
        if command and command[0] == 'n':
            title = ' '.join(command[1].split())[:70]
            if not title or title.startswith('/') or '|' in title:
                raise ValueError('Напишите /n название (без / и | в названии).')
            self.store.execute('UPDATE dialogs SET title=? WHERE id=?', (title, did))
            await self.send(chat, f'#{did} Название: {title}', mid)
            return
        if command and command[0] in ('m', 't', 'w'):
            name, arg = command[0], command[1].strip()
            if name == 'w':
                self.store.execute('UPDATE dialogs SET watch=? WHERE id=?', (not dialog['watch'], did))
                await self.send(chat, 'Краткие ответы: ' + ('вкл.' if not dialog['watch'] else 'выкл.'), mid)
            else:
                models = await self.inference.models()
                if name == 'm':
                    if not arg:
                        await self.send(chat, '\n'.join(f"/m {i+1} — {m.get('display_name', m['slug'])}" for i, m in enumerate(models)), mid, markup=model_markup(models) if msg['chat'].get('type') == 'private' else None)
                    else:
                        if not arg.isdigit() or not 1 <= int(arg) <= len(models):
                            raise ValueError('Выберите номер из /m.')
                        self.store.execute("UPDATE dialogs SET model=?,effort='' WHERE id=?", (models[int(arg)-1]['slug'], did))
                        await self.send(chat, 'Модель выбрана.', mid)
                else:
                    model = next((m for m in models if m['slug'] == dialog['model']), {})
                    efforts = reasoning_levels(model)
                    if not arg:
                        current = resolve_effort(model, dialog['effort'] or self.store.get('effort', 'low'))
                        await self.send(chat, f'Усилие: {current or "по умолчанию"}\n' + ('\n'.join(f'/t {e}' for e in efforts) or 'Каталог не сообщает варианты.'), mid)
                    else:
                        selected = efforts[int(arg)-1] if arg.isdigit() and 1 <= int(arg) <= len(efforts) else arg
                        if selected not in efforts:
                            raise ValueError('Выберите поддерживаемое усилие из /t.')
                        self.store.execute('UPDATE dialogs SET effort=? WHERE id=?', (selected, did))
                        await self.send(chat, 'Глубина выбрана.', mid)
            return
        if command and not explicit:
            await self.send(chat, HELP, mid)
            return
        parts = []
        for m in messages:
            parts.extend(await self.media.parts(self.bot, m))
        pending_key = f'pending_media:{chat}:{account}' + (f":{msg['from']['id']}" if msg['chat']['type'] != 'private' else '')
        if parts and not text and not msg.get('voice') and self.store.get('wait_caption', False):
            self.store.set(pending_key, {'did': did, 'parts': parts})
            await self.send(chat, f'#{did} Жду вопрос к вложению.', mid)
            return
        pending = self.store.get(pending_key)
        if pending and text and not explicit and not linked:
            did = pending['did']
            dialog = self.store.dialog(did, chat, account)
            parts = pending['parts'] + parts
            self.store.set(pending_key, None)
        if not text and not parts:
            await self.send(chat, f'#{did} {dialog["title"]}', mid, did)
            return
        if self.limit_paused:
            raise ValueError('Запросы приостановлены из-за лимита. Проверьте Usage и перезапустите бота.')
        if not dialog['model']:
            raise ValueError('Выберите модель в приложении или командой /m.')
        if text:
            parts.insert(0, {'type': 'input_text', 'text': text})
        elif not msg.get('voice'):
            parts.insert(0, {'type': 'input_text', 'text': 'Проанализируй вложение.'})
        history = self.store.history(did)
        current = {'role': 'user', 'content': parts}
        budget = self.store.get('context_bytes', 24000)
        # Inline media is bounded separately and the latest input is never silently truncated.
        prior = context_window(history, budget)
        if sum(len(p.get('text', '').encode()) for p in parts) > budget:
            raise ValueError('Слишком много текста для выбранного бюджета контекста. Сократите документ или увеличьте бюджет в настройках.')
        if not history and dialog['title'] == 'Новый диалог':
            title = text or next((p.get('text', '') for p in parts if p.get('text')), 'Вложение')
            self.store.execute('UPDATE dialogs SET title=? WHERE id=?', (' '.join(title.split())[:70], did))
        self.store.append(did, 'user', parts)
        self.store.link(chat, mid, did)
        self.store.set('last_request', time.strftime('%d.%m.%Y %H:%M:%S'))
        self.notify(generation=f'Генерация · #{did}')
        answer = ''
        try:
            models = await self.inference.models(cached=True)
            selected_model = next((m for m in models if m['slug'] == dialog['model']), {})
            effort = resolve_effort(selected_model, dialog['effort'] or self.store.get('effort', 'low'))
            async for delta in self.inference.generate(dialog['model'], prior + [current], bool(dialog['watch']), effort, self.store.get('web', False)):
                answer += delta
                self.notify(generation=f'Генерация · #{did} · {len(answer)} символов')
        except InferenceError as exc:
            if exc.code == 'subscription_sharing_usage_limit_exceeded':
                self.limit_paused = True
            raise
        if not answer.strip():
            raise ValueError('Модель завершила запрос без текстового ответа.')
        self.store.append(did, 'assistant', answer)
        await self.send(chat, f'#{did}\n{answer}', mid, did)
