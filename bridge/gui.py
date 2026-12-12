import asyncio
import concurrent.futures
import logging
import sys
import webbrowser

from PySide6.QtCore import Qt, Signal, QObject, QTimer, QLockFile, QStandardPaths
from PySide6.QtGui import QAction, QIcon, QColor, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QLabel, QPushButton, QListWidget, QStackedWidget, QFormLayout, QLineEdit, QComboBox,
    QCheckBox, QSpinBox, QTextEdit, QFileDialog, QMessageBox, QSystemTrayIcon, QMenu, QSplitter, QScrollArea, QInputDialog)

from .runtime import Runtime, autostart
from .storage import data_dir


class Events(QObject):
    status = Signal(dict)
    finished = Signal(object, str)


def icon():
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor('#4779ed'))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 17, 17)
    p.setPen(QColor('white'))
    font = p.font()
    font.setPixelSize(35)
    font.setBold(True)
    p.setFont(font)
    p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, 'B')
    p.end()
    return QIcon(pix)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.events = Events()
        self.events.status.connect(self.status)
        self.events.finished.connect(self.finished)
        self.runtime = Runtime(lambda **kw: self.events.status.emit(kw))
        self.store = self.runtime.store
        self.setWindowTitle('ChatGPT Telegram Bridge')
        self.setWindowIcon(icon())
        self.resize(1060, 750)
        self.setMinimumSize(820, 620)
        self.quitting = False
        self.pending = {}
        self.models = []
        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(18, 18, 18, 18)
        self.nav = QListWidget()
        self.nav.addItems(['Главная', 'Диалоги', 'Настройки', 'Журнал событий', 'Оценки'])
        self.nav.setFixedWidth(190)
        layout.addWidget(self.nav)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(root)
        self.home()
        self.dialogs_page()
        self.settings_page()
        self.logs = QTextEdit()
        self.logs.setReadOnly(True)
        self.pages.addWidget(self.logs)
        from .grades.panel import GradePanel
        self.grade_panel = GradePanel(self.runtime)
        self.grade_tab = QScrollArea(); self.grade_tab.setWidgetResizable(True); self.grade_tab.setWidget(self.grade_panel); self.pages.addWidget(self.grade_tab)
        from .local_chat_panel import LocalChatPanel
        self.local_chat=LocalChatPanel(self.runtime)
        self.pages.addWidget(self.local_chat);self.nav.addItem('Локальный чат')
        from .setup_wizard import open_setup
        home_layout=self.pages.widget(0).widget().layout()
        setup_button=self.button(home_layout,'Мастер настройки — бот, нейросети, облако',lambda:open_setup(self))
        home_layout.removeWidget(setup_button);home_layout.insertWidget(2,setup_button)
        warm_button=self.button(home_layout,'Загрузить локальную модель в память',lambda:(self.nav.setCurrentRow(5),self.local_chat.warm_model()))
        home_layout.removeWidget(warm_button);home_layout.insertWidget(2,warm_button)
        unload_button=self.button(home_layout,'Выгрузить модель из памяти',lambda:(self.nav.setCurrentRow(5),self.local_chat.unload_model()))
        home_layout.removeWidget(unload_button);home_layout.insertWidget(3,unload_button)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip('ChatGPT Telegram Bridge')
        menu = QMenu()
        menu.addAction('Открыть', self.showNormal)
        menu.addAction('Остановить бота', self.runtime.stop)
        menu.addAction('Выход', self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.showNormal() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)
        self.apply_theme()
        self.refresh()
        if self.runtime.auth.active():
            QTimer.singleShot(200, self.load_models)
        if self.store.get('auto_bot', False) or '--start-bot' in sys.argv:
            QTimer.singleShot(500, self.start_bot)
        if not self.vault_configured() and '--smoke-test' not in sys.argv:QTimer.singleShot(600,lambda:open_setup(self))

    def vault_configured(self):return bool(self.runtime.vault.get('telegram'))

    def page(self, title, subtitle):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 12, 12, 12)
        label = QLabel(title)
        label.setObjectName('title')
        layout.addWidget(label)
        sub = QLabel(subtitle)
        sub.setWordWrap(True)
        sub.setObjectName('muted')
        layout.addWidget(sub)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(widget)
        self.pages.addWidget(scroll)
        return layout

    def button(self, layout, text, callback):
        button = QPushButton(text)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def home(self):
        layout = self.page('Ваш ChatGPT — в Telegram', 'Личный мост для телефона и часов. Компьютер должен быть включён и подключён к интернету.')
        self.labels = {}
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(10)
        for key, title in [('telegram', 'Telegram'), ('chatgpt', 'ChatGPT'), ('generation', 'Сейчас'), ('summary', 'Диалоги'), ('last', 'Последний запрос')]:
            self.labels[key] = QLabel('Не подключён' if key in ('telegram', 'chatgpt') else '—')
            self.labels[key].setWordWrap(True)
            form.addRow(title, self.labels[key])
        layout.addLayout(form)
        self.accounts = QComboBox()
        self.accounts.currentIndexChanged.connect(self.change_account)
        layout.addWidget(self.accounts)
        self.reload_accounts()
        self.button(layout, 'Continue with ChatGPT', self.login)
        row = QHBoxLayout()
        self.button(row, 'Добавить аккаунт', lambda: self.login(new=True))
        self.button(row, 'Управление лимитом ↗', lambda: webbrowser.open('https://chatgpt.com/settings/usage'))
        self.button(row, 'Выйти', self.logout)
        layout.addLayout(row)
        self.model_picker = QComboBox()
        self.model_picker.currentIndexChanged.connect(self.choose_model)
        layout.addWidget(QLabel('Модель для новых диалогов'))
        layout.addWidget(self.model_picker)
        layout.addWidget(QLabel('Усилие по умолчанию'))
        self.effort_picker = QComboBox()
        self.effort_picker.currentIndexChanged.connect(self.choose_effort)
        layout.addWidget(self.effort_picker)
        self.button(layout, 'Обновить список моделей', self.load_models)
        row = QHBoxLayout()
        self.button(row, 'Запустить бота', self.start_bot)
        self.button(row, 'Остановить', self.runtime.stop)
        layout.addLayout(row)
        self.button(layout, 'Проверить ChatGPT тестовым запросом', self.test_inference)
        self.button(layout, 'Проверить доступ к интернету', self.test_web)
        layout.addStretch()
        note = QLabel('История хранится локально и не синхронизируется с ChatGPT.\nЗапросы используют общий лимит вашей подписки.')
        note.setObjectName('muted')
        layout.addWidget(note)

    def dialogs_page(self):
        layout = self.page('Диалоги', 'Отдельный контекст для каждого диалога. Выберите запись для просмотра истории.')
        splitter = QSplitter()
        self.dialog_list = QListWidget()
        self.dialog_list.currentRowChanged.connect(self.show_dialog)
        self.history = QTextEdit()
        self.history.setReadOnly(True)
        splitter.addWidget(self.dialog_list)
        splitter.addWidget(self.history)
        layout.addWidget(splitter, 1)
        row = QHBoxLayout()
        self.button(row, 'Обновить', self.reload_dialogs)
        self.button(row, 'Переименовать', self.rename_dialog)
        self.button(row, 'Экспорт JSON / Markdown', self.export_dialog)
        self.button(row, 'Удалить', self.delete_dialog)
        layout.addLayout(row)
        self.dialog_rows = []
        self.reload_dialogs()

    def settings_page(self):
        layout = self.page('Настройки', 'Личный чат доступен только владельцу. В указанной группе можно разрешить запросы всех участников за счёт вашей подписки.')
        form = QFormLayout()
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText('Новый токен BotFather; пусто — сохранить текущий')
        form.addRow('Токен бота', self.token)
        self.user = QLineEdit(str(self.store.get('user_id', '') or ''))
        form.addRow('Ваш Telegram User ID', self.user)
        self.group = QLineEdit(str(self.store.get('group_id', '') or ''))
        self.group.setPlaceholderText('Например, -100…; пусто — только личный чат')
        form.addRow('ID закрытой группы', self.group)
        self.theme = QComboBox()
        self.theme.addItems(['Тёмная', 'Светлая'])
        self.theme.setCurrentIndex(self.store.get('theme', 0))
        form.addRow('Тема', self.theme)
        self.context = QSpinBox()
        self.context.setRange(4000, 120000)
        self.context.setSingleStep(4000)
        self.context.setValue(self.store.get('context_bytes', 24000))
        form.addRow('Бюджет текста, байт', self.context)
        self.checks = {}
        for key, label in [('group_all', 'Отвечать всем участникам указанной группы'), ('wait_caption', 'Ждать вопрос к фото без подписи'), ('web', 'Запрашивать веб-поиск (если разрешён моделью)'),
                           ('voice', 'Локальное распознавание голоса'), ('startup', 'Автозапуск Windows'),
                           ('auto_bot', 'Запускать бота при открытии приложения')]:
            check = QCheckBox(label)
            check.setChecked(self.store.get(key, key == 'close_tray'))
            self.checks[key] = check
            form.addRow(check)
        self.whisper = QComboBox()
        self.whisper.addItems(['tiny', 'base', 'small'])
        self.whisper.setCurrentText(self.store.get('whisper_model', 'base'))
        form.addRow('Модель речи (CPU)', self.whisper)
        from .prompts import DEFAULT_PROMPT
        self.global_prompt = QTextEdit()
        self.global_prompt.setAcceptRichText(False)
        self.global_prompt.setPlainText(self.store.get('global_prompt', DEFAULT_PROMPT))
        self.global_prompt.setMinimumHeight(150)
        form.addRow('Общие инструкции\nдля всех диалогов', self.global_prompt)
        layout.addLayout(form)
        self.button(layout, 'Сохранить только промпт для всех чатов', self.save_prompt)
        self.button(layout, 'Подставить стандартный промпт (затем сохраните)', lambda: self.global_prompt.setPlainText(DEFAULT_PROMPT))
        prompt_note = QLabel('Промпт действует со следующего запроса во всех новых и существующих диалогах. Можно сохранять без остановки бота. Истории чатов остаются раздельными; команды и ограничения инструментов добавляются отдельно.')
        prompt_note.setWordWrap(True); layout.addWidget(prompt_note)
        from .help_view import hosting_help
        self.button(layout, 'Cloudflare: резерв при выключенном компьютере — инструкция', lambda: hosting_help(self))
        self.button(layout, 'Сохранить настройки', self.save_settings)
        self.button(layout, 'Удалить все диалоги и начать нумерацию с 1', self.reset_dialogs)
        self.button(layout, 'Разрешить использование подписки повторно', lambda: self.login(consent=True))
        note = QLabel('Голос: при первом использовании скачивается локальная модель.\nДля группы: BotFather → /setprivacy → Disable, затем добавьте бота заново.\nПосле изменения аккаунта или параметров остановите и запустите бота.')
        note.setWordWrap(True)
        note.setObjectName('muted')
        layout.addWidget(note)
        layout.addStretch()

    def safe(self, function):
        try:
            return function()
        except Exception as exc:
            self.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)

    def save_prompt(self):
        value = self.global_prompt.toPlainText()
        if len(value.encode('utf-16-le')) // 2 > 20000:
            self.error('Промпт слишком длинный: максимум 20 000 символов UTF-16.'); return
        self.store.set('global_prompt', value)
        QMessageBox.information(self, 'Промпт', 'Сохранено для всех диалогов. Применится к следующему запросу.')

    def save_settings(self):
        def save():
            if self.runtime.bot.running:
                raise ValueError('Остановите бота перед изменением настроек.')
            uid = int(self.user.text())
            gid = int(self.group.text()) if self.group.text().strip() else None
            if uid <= 0 or (gid is not None and gid >= 0):
                raise ValueError('User ID должен быть положительным, ID группы — отрицательным.')
            if self.token.text().strip():
                from aiogram.utils.token import validate_token
                validate_token(self.token.text().strip())
                self.runtime.vault.set('telegram', self.token.text().strip())
                self.token.clear()
            autostart(self.checks['startup'].isChecked())
            self.store.set('user_id', uid)
            self.store.set('group_id', gid)
            for key, check in self.checks.items():
                self.store.set(key, check.isChecked())
            self.store.set('theme', self.theme.currentIndex())
            self.store.set('whisper_model', self.whisper.currentText())
            self.store.set('context_bytes', self.context.value())
            self.store.set('global_prompt', self.global_prompt.toPlainText().strip())
            self.apply_theme()
            QMessageBox.information(self, 'Настройки', 'Сохранено.')
        self.safe(save)

    def dispatch(self, coroutine, name):
        future = self.runtime.submit(coroutine)
        future.add_done_callback(lambda f: self.events.finished.emit(f, name))

    def finished(self, future, name):
        try:
            result = future.result()
            if name == 'login':
                self.reload_accounts()
                self.labels['chatgpt'].setText('Вход выполнен · проверяем модели')
                self.load_models()
            elif name == 'models':
                self.models = result
                self.model_picker.blockSignals(True)
                self.model_picker.clear()
                self.model_picker.addItem('Выберите модель', '')
                for model in result:
                    self.model_picker.addItem(model.get('display_name', model['slug']), model['slug'])
                index = self.model_picker.findData(self.store.get('model', ''))
                self.model_picker.setCurrentIndex(max(index, 0))
                self.model_picker.blockSignals(False)
                self.labels['chatgpt'].setText(f'Подключён · моделей: {len(result)}')
                self.refresh_efforts()
            elif name == 'test':
                QMessageBox.information(self, 'Проверка ChatGPT', result)
            elif name == 'logout':
                self.labels['chatgpt'].setText('Выполнен выход')
                if not result:
                    self.error('Локальный выход выполнен, удалённый отзыв не подтверждён. Отключите приложение в ChatGPT Settings.')
        except concurrent.futures.CancelledError:
            pass
        except Exception as exc:
            logging.getLogger('bridge').warning('Operation %s failed: %s', name, type(exc).__name__)
            from .auth import AuthError
            from .inference import InferenceError
            self.error(str(exc) if isinstance(exc, (ValueError, AuthError, InferenceError)) else f'Не удалось выполнить действие: {type(exc).__name__}')

    def login(self, checked=False, new=False, consent=False):
        if self.runtime.bot.running:
            self.error('Остановите бота перед входом или сменой аккаунта.')
            return
        self.labels['chatgpt'].setText('Ожидается вход в системном браузере…')
        self.dispatch(self.runtime.auth.sign_in(None if new else self.runtime.auth.active() or None, consent), 'login')

    def logout(self):
        if self.runtime.bot.running:
            self.error('Сначала остановите бота.')
            return
        self.dispatch(self.runtime.auth.sign_out(), 'logout')

    def reload_accounts(self):
        self.accounts.blockSignals(True)
        self.accounts.clear()
        for p in self.runtime.auth.profiles():
            self.accounts.addItem(p['label'], p['id'])
        self.accounts.setCurrentIndex(self.accounts.findData(self.runtime.auth.active()))
        self.accounts.blockSignals(False)

    def change_account(self, index):
        if index < 0:
            return
        if self.runtime.bot.running:
            self.reload_accounts()
            self.error('Остановите бота перед сменой аккаунта.')
            return
        self.store.set('account', self.accounts.itemData(index))
        self.store.set('model', '')
        self.model_picker.clear()
        self.reload_dialogs()
        self.load_models()

    def load_models(self):
        self.dispatch(self.runtime.inference.models(), 'models')

    def choose_model(self, index):
        if index >= 0:
            self.store.set('model', self.model_picker.itemData(index) or '')
            self.refresh_efforts()

    def refresh_efforts(self):
        from .commands import reasoning_levels, resolve_effort
        model = next((m for m in self.models if m['slug'] == self.store.get('model')), {})
        selected = resolve_effort(model, self.store.get('effort', 'low'))
        self.effort_picker.blockSignals(True)
        self.effort_picker.clear()
        self.effort_picker.addItem('Настройка модели', '')
        for value in reasoning_levels(model):
            self.effort_picker.addItem({'low': 'Низкое (low)', 'medium': 'Среднее (medium)', 'high': 'Высокое (high)'}.get(value, value), value)
        self.effort_picker.setCurrentIndex(max(0, self.effort_picker.findData(selected)))
        self.effort_picker.blockSignals(False)

    def choose_effort(self, index):
        if index >= 0:
            self.store.set('effort', self.effort_picker.itemData(index) or '')

    def start_bot(self):
        def start():
            self.labels['telegram'].setText('Подключение…')
            future = self.runtime.start()
            future.add_done_callback(lambda f: self.events.finished.emit(f, 'bot'))
        self.safe(start)

    def test_inference(self):
        async def run():
            model = self.store.get('model', '')
            if not model:
                raise ValueError('Обновите список и выберите модель.')
            answer = ''
            from .commands import resolve_effort
            models = await self.runtime.inference.models(cached=True)
            metadata = next((m for m in models if m['slug'] == model), {})
            effort = resolve_effort(metadata, self.store.get('effort', 'low'))
            async for part in self.runtime.inference.generate(model, [{'role': 'user', 'content': 'Ответь одним словом: работает'}], effort=effort):
                answer += part
            return answer
        self.dispatch(run(), 'test')

    def reset_dialogs(self):
        answer=QMessageBox.question(self,'Сброс диалогов','Удалить историю всех локальных диалогов и начать номера с 1? Это действие нельзя отменить. Настройки, подключения и дневник сохранятся.',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if answer!=QMessageBox.StandardButton.Yes:return
        try:
            if self.runtime.bot.running:raise ValueError('Сначала остановите бота и дождитесь завершения запросов.')
            self.store.reset_dialogs();self.reload_dialogs()
            QMessageBox.information(self,'История сброшена','Следующий новый диалог получит номер 1.')
        except ValueError as exc:self.error(str(exc))

    def reload_dialogs(self):
        self.dialog_rows = self.store.rows('SELECT * FROM dialogs WHERE account=? ORDER BY id DESC', (self.runtime.auth.active(),))
        self.dialog_list.clear()
        for d in self.dialog_rows:
            self.dialog_list.addItem(f"#{d['id']}  {d['title']}")

    def test_web(self):
        async def run():
            model = self.store.get('model', '')
            if not model:
                raise ValueError('Сначала выберите модель.')
            models = await self.runtime.inference.models(cached=True)
            from .commands import resolve_effort
            effort = resolve_effort(next((m for m in models if m['slug'] == model), {}), self.store.get('effort', 'low'))
            answer = ''
            async for part in self.runtime.inference.generate(model, [{'role': 'user', 'content': 'Используй web_search: открой https://www.python.org/ и кратко назови заголовок страницы со ссылкой на источник.'}], effort=effort, web=True):
                answer += part
            status = 'Вызов веб-поиска подтверждён.' if self.runtime.inference.last_web_used else 'Запрос завершён, но сервер не подтвердил вызов web_search.'
            return status + '\n\n' + answer
        self.dispatch(run(), 'test')

    def selected_dialog(self):
        row = self.dialog_list.currentRow()
        return self.dialog_rows[row]['id'] if 0 <= row < len(self.dialog_rows) else None

    def show_dialog(self, row):
        did = self.selected_dialog()
        if did:
            lines = []
            for m in self.store.history(did):
                content = m['content'] if isinstance(m['content'], str) else '\n'.join(p.get('text', '[Вложение]') for p in m['content'])
                lines.append(m['role'].upper() + '\n' + content)
            self.history.setPlainText('\n\n'.join(lines))
        else:
            self.history.clear()

    def export_dialog(self):
        did = self.selected_dialog()
        if did:
            path, _ = QFileDialog.getSaveFileName(self, 'Экспорт диалога', f'dialog-{did}.json', 'JSON (*.json);;Markdown (*.md)')
            if path:
                self.safe(lambda: self.store.export(did, path))

    def rename_dialog(self):
        did = self.selected_dialog()
        if not did:
            return
        title, ok = QInputDialog.getText(self, 'Название диалога', 'Открытие в Telegram: /название', text=self.store.dialog(did)['title'])
        title = ' '.join(title.split())[:70]
        if ok and title and not title.startswith('/') and '|' not in title:
            self.store.execute('UPDATE dialogs SET title=? WHERE id=?', (title, did))
            self.reload_dialogs()

    def delete_dialog(self):
        did = self.selected_dialog()
        if self.runtime.bot.running:
            self.error('Остановите бота перед удалением.')
            return
        if did and QMessageBox.question(self, 'Удаление', f'Удалить диалог #{did} и всю его историю?') == QMessageBox.StandardButton.Yes:
            self.store.delete(did)
            self.reload_dialogs()

    def status(self, values):
        for key, value in values.items():
            if key in self.labels:
                self.labels[key].setText(value)

    def refresh(self):
        rows = self.store.rows('SELECT COUNT(*) AS n FROM dialogs')
        active = self.store.rows('SELECT dialog FROM active WHERE account=?', (self.runtime.auth.active(),))
        self.labels['summary'].setText(f"Сохранено: {rows[0]['n']} · активные: " + (', '.join('#' + str(r['dialog']) for r in active) or '—'))
        queue = self.store.rows("SELECT status,COUNT(*) n FROM inbox WHERE status IN ('pending','interrupted') GROUP BY status")
        if queue:
            self.labels['summary'].setText(self.labels['summary'].text() + '\n' + ' · '.join(
                ('В очереди' if r['status'] == 'pending' else 'Прерваны, повторите вручную') + f": {r['n']}" for r in queue))
        self.labels['last'].setText(self.store.get('last_request', '—'))
        if self.pages.currentIndex() == 3:
            path = data_dir() / 'events.log'
            if path.exists():
                self.logs.setPlainText(path.read_text(encoding='utf-8')[-30000:])

    def error(self, text):
        QMessageBox.warning(self, 'ChatGPT Telegram Bridge', text)

    def apply_theme(self):
        light = self.store.get('theme', 0) == 1
        bg, card, fg, muted, edge = ('#f4f6fa', '#ffffff', '#162238', '#607087', '#dbe1eb') if light else ('#10151f', '#1a2231', '#e6edf8', '#98a9c2', '#2d3a51')
        self.setStyleSheet(f'''
        QWidget {{ font-family: 'Segoe UI'; font-size: 14px; color: {fg}; background: {bg}; }}
        QLabel#title {{ font-size: 27px; font-weight: 600; padding-bottom: 8px; }}
        QLabel#muted {{ color: {muted}; padding: 4px 0 12px; }}
        QPushButton {{ background: {card}; border: 1px solid {edge}; border-radius: 8px; padding: 10px 14px; }}
        QPushButton:hover {{ border-color: #638df4; }}
        QLineEdit, QComboBox, QSpinBox, QTextEdit, QListWidget {{ background: {card}; border: 1px solid {edge}; border-radius: 8px; padding: 7px; }}
        QListWidget::item {{ padding: 12px 6px; border-radius: 6px; }}
        QListWidget::item:selected {{ background: #345aa3; color: white; }}
        QCheckBox {{ padding: 3px; }}
        ''')

    def closeEvent(self, event):
        self.runtime.close()
        self.tray.hide()
        event.accept()
        QApplication.quit()

    def quit(self):
        self.quitting = True
        self.close()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName('ChatGPT Telegram Bridge')
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(data_dir() / 'instance.lock'))
    if not lock.tryLock(100):
        QMessageBox.information(None, 'ChatGPT Telegram Bridge', 'Приложение уже запущено. Проверьте системный трей.')
        return 0
    from .secrets import Vault
    if Vault(data_dir() / 'secrets.dpapi').get('cloud:connection'):
        from .cloud_gui import CloudWindow
        window = CloudWindow()
    else:
        window = Window()
    if '--minimized' not in sys.argv:
        window.show()
    if '--grades-settings' in sys.argv:
        if hasattr(window, 'servers'):
            window.servers.setCurrentIndex(0); window.tabs.setCurrentWidget(window.grade_tab)
        else: window.nav.setCurrentRow(4)
    if '--setup' in sys.argv:
        from .setup_wizard import open_setup
        QTimer.singleShot(200,lambda:open_setup(window))
    if '--smoke-test' in sys.argv:
        QTimer.singleShot(1500, window.quit)
    return app.exec()
