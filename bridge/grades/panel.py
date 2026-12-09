"""Private setup inside both existing Windows control panels."""
from PySide6.QtCore import QObject, Signal, QTimer
from .status import SHARED, sync_settings, status_text
from PySide6.QtWidgets import QWidget, QVBoxLayout, QFormLayout, QLabel, QLineEdit, QCheckBox, QPushButton, QComboBox, QSpinBox
from .client import SchoolClient, DEFAULT_URL


class Events(QObject):
    done = Signal(object, str)


class GradePanel(QWidget):
    def __init__(self, runtime):
        super().__init__(); self.runtime = runtime; self.vault = runtime.vault
        self.events = Events(); self.events.done.connect(self.finished)
        self.dirty = False; self.pending = False; self.saving = False; self.force_load = False
        self.expected_revision = None if self.vault.get('cloud:connection') else 0
        layout = QVBoxLayout(self); heading = QLabel('Grade Monitor'); heading.setObjectName('title'); layout.addWidget(heading)
        note = QLabel('Только чтение вашего ученического аккаунта. Отчёты приходят только владельцу в личный чат бота. Пароль и сессия сохраняются через защиту Windows; в историю ChatGPT не передаются.')
        note.setWordWrap(True); layout.addWidget(note)
        self.overview = QLabel('Загружаю состояние мониторинга…'); self.overview.setWordWrap(True); self.overview.setObjectName('statusCard'); layout.addWidget(self.overview)
        form = QFormLayout(); layout.addLayout(form); saved = self.vault.get('grade:settings', {})
        self.url = QLineEdit(saved.get('url',DEFAULT_URL)); form.addRow('HTTPS-адрес дневника',self.url)
        self.school = QLineEdit(str(saved.get('school', ''))); form.addRow('Школа: точное название или ID', self.school)
        self.login = QLineEdit(); self.login.setPlaceholderText('Оставьте пустым, чтобы сохранить текущий вход'); form.addRow('Логин дневника', self.login)
        self.password = QLineEdit(); self.password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow('Пароль дневника', self.password)
        self.enabled = QCheckBox('Включить мониторинг'); self.enabled.setChecked(saved.get('enabled', False)); form.addRow(self.enabled)
        self.ai = QCheckBox('Краткая сводка локальной моделью; иначе готовый отчёт'); self.ai.setChecked(saved.get('ai_brief', False)); form.addRow(self.ai)
        self.interval = QSpinBox(); self.interval.setRange(3600, 3600); self.interval.setValue(3600); form.addRow('09:00–17:00 МСК каждый час; иначе по запросу', self.interval)
        self.weight = QLineEdit(str(saved.get('five_weight', '10'))); form.addRow('Вес будущей пятёрки', self.weight)
        self.mode = QComboBox(); self.mode.addItem('Компьютер основной, облако — резерв', 'auto'); self.mode.addItem('Только компьютер', 'desktop'); self.mode.addItem('Только облако', 'cloud'); form.addRow('Режим мониторинга', self.mode)
        self.mode.setCurrentIndex(max(0, self.mode.findData(saved.get('mode', 'auto'))))
        self.browser = QCheckBox('При недоступности API открыть ручной вход Playwright (необязательно)'); self.browser.setChecked(saved.get('browser_fallback', False)); form.addRow(self.browser)
        self.status = QLabel('Ожидание настройки'); self.status.setWordWrap(True); layout.addWidget(self.status)
        for title, callback in [('Открыть личный дневник', self.personal), ('Сохранить настройки', self.save), ('Проверить API без отправки отчёта', self.probe),
            ('Загрузить общие настройки заново', self.reload), ('Скачать Chromium для ручного входа (необязательно)', self.install_browser), ('Ручной вход через браузер', self.manual_login), ('Проверить сейчас', self.check), ('Обновить состояние', self.refresh)]:
            button = QPushButton(title); button.clicked.connect(callback); layout.addWidget(button)
        hint = QLabel('/g ниже 4,5 · /ga все оценки · /gc изменения · /gu проверка · /gh история · /gn уведомления · /gs состояние\nОблачные Secrets настраиваются отдельно по docs/GRADE_MONITOR.md. Без них облако не сможет войти в дневник. Playwright — только необязательный ручной вход на ПК; в Cloudflare браузер не запускается.')
        hint.setWordWrap(True); layout.addWidget(hint); layout.addStretch()
        self.controls = [self.url,self.school,self.login,self.password,self.enabled,self.ai,self.interval,self.weight,self.mode,self.browser]
        for control in self.controls:
            signal = control.textChanged if isinstance(control,QLineEdit) else control.toggled if isinstance(control,QCheckBox) else control.valueChanged if isinstance(control,QSpinBox) else control.currentIndexChanged
            signal.connect(self.mark_dirty)
        self.timer = QTimer(self); self.timer.timeout.connect(lambda: self.refresh() if self.isVisible() else None); self.timer.start(15000)
        QTimer.singleShot(0,self.refresh)

    def mark_dirty(self, *args):
        self.dirty = True

    def personal(self):
        if not self.vault.get('cloud:connection'):
            self.status.setText('Для личного мини-приложения подключите облачный резерв. Прежняя настройка владельца доступна ниже.');return
        self.dispatch(self.runtime.grade_monitor.remote('personal'),'personal')

    def apply_settings(self, settings):
        for control in self.controls: control.blockSignals(True)
        try:
            self.school.setText(str(settings.get('school','')))
            self.url.setText(settings.get('url',DEFAULT_URL))
            self.enabled.setChecked(settings.get('enabled',False)); self.ai.setChecked(settings.get('ai_brief',False))
            self.interval.setValue(int(settings.get('interval',900))); self.weight.setText(str(settings.get('five_weight','10')))
            self.mode.setCurrentIndex(max(0,self.mode.findData(settings.get('mode','auto'))))
            self.expected_revision = settings.get('config_revision',0)
        finally:
            for control in self.controls: control.blockSignals(False)

    def reload(self):
        self.force_load = True; self.refresh()

    def dispatch(self, coroutine, name):
        self.runtime.submit(coroutine).add_done_callback(lambda future: self.events.done.emit(future, name))

    def save(self):
        from .core import decimal
        try:
            if self.saving: return
            if self.vault.get('cloud:connection') and self.expected_revision is None:
                self.status.setText('Сначала дождитесь загрузки общих настроек или нажмите «Загрузить общие настройки заново».'); return
            if not 0 < decimal(self.weight.text()) <= 10000: raise ValueError()
            school = self.school.text().strip()
            if not school: raise ValueError()
            import httpx
            school_url = httpx.URL(self.url.text().strip())
            if school_url.scheme != 'https' or not school_url.host or school_url.username or school_url.password or school_url.path not in ('','/') or school_url.query or school_url.fragment: raise ValueError()
            owner = self.runtime.store.get('user_id')
            pinned = self.vault.get('grade:owner')
            if pinned and pinned != owner: raise ValueError()
            if self.enabled.isChecked():
                if not owner: raise ValueError()
                self.vault.set('grade:owner', owner)
            credentials = self.vault.get('grade:credentials', {})
            if self.login.text().strip(): credentials['login'] = self.login.text().strip()
            if self.password.text(): credentials['password'] = self.password.text()
            if self.login.text().strip() or self.password.text():
                self.vault.set('grade:credentials', credentials)
                self.vault.set('grade:session', {}); self.vault.set('grade:blocked', False)
            self.password.clear(); self.login.clear()
            saved = dict(self.vault.get('grade:settings', {}), url=str(school_url).rstrip('/'), school=school, enabled=self.enabled.isChecked(), interval=self.interval.value(), five_weight=self.weight.text(), browser_fallback=self.browser.isChecked(), ai_brief=self.ai.isChecked(), mode=self.mode.currentData())
            if self.vault.get('cloud:connection'):
                self.vault.set('grade:settings',dict(self.vault.get('grade:settings',{}),browser_fallback=self.browser.isChecked()))
                self.saving = True
                for control in self.controls: control.setEnabled(False)
                self.dispatch(self.runtime.grade_monitor.remote('configure', dict(saved, expected_revision=self.expected_revision)), 'saved')
            else:
                self.vault.set('grade:settings', saved); self.dirty = False
                self.status.setText('Сохранено локально. Вход можно проверить отдельной кнопкой.')
            self.runtime.grade_monitor.wake.set()
        except Exception:
            self.status.setText('Не сохранено. Проверьте школу и положительный вес пятёрки.')

    def probe(self):
        async def run():
            async with SchoolClient(self.vault, self.runtime.grade_monitor.settings()) as client:
                await client.probe()
            self.vault.set('grade:api_verified', True)
            return 'Вход и чтение API проверены. Отчёт в Telegram не отправлялся.'
        self.dispatch(run(), 'probe')

    def check(self):
        if self.vault.get('cloud:connection'):
            self.dispatch(self.runtime.grade_monitor.remote('check'), 'check'); return
        self.runtime.grade_monitor.force = True; self.runtime.grade_monitor.wake.set()
        self.status.setText('Проверка запрошена; после завершения обновите состояние.')

    def manual_login(self):
        from .browser_login import manual_browser_login
        self.dispatch(manual_browser_login(self.vault, self.vault.get('grade:settings', {})), 'browser')

    def install_browser(self):
        import asyncio, subprocess, sys
        self.status.setText('Скачиваю необязательный Chromium. Это может занять несколько минут; основной бот продолжает работу.')
        async def install():
            args = [sys.executable, '--install-grade-browser'] if getattr(sys, 'frozen', False) else [sys.executable, '-m', 'playwright', 'install', 'chromium']
            result = await asyncio.to_thread(subprocess.run, args, capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=600)
            if result.returncode: raise ValueError()
            return 'Chromium установлен. Теперь можно нажать «Ручной вход через браузер».'
        self.dispatch(install(), 'browser-install')

    def refresh(self):
        if self.pending or self.saving: return
        self.pending = True
        async def state():
            if self.vault.get('cloud:connection'):
                value = await self.runtime.grade_monitor.remote('state',{'since':self.runtime.grade_monitor.store.status()['revision']})
                self.runtime.grade_monitor.mirror(value)
                return value
            return dict(self.runtime.grade_monitor.store.status(),**self.runtime.grade_monitor.settings(),reports_after=self.vault.get('grade:reports_after',0),active_executor='desktop' if self.runtime.grade_monitor.running else 'offline')
        self.dispatch(state(), 'state')

    def finished(self, future, name):
        try:
            value = future.result()
            if name == 'state':
                self.pending = False
                self.overview.setText(status_text(value,self.runtime.grade_monitor.settings()))
                if value.get('personal_diary',{}).get('connected'):
                    self.overview.setText('Используется ваш личный дневник. Управление и история доступны кнопкой «Открыть личный дневник». Прежний мониторинг владельца отключён, чтобы не было дублирующих проверок.')
                if not self.dirty or self.force_load:
                    self.apply_settings(value); self.dirty = False; self.force_load = False
                elif value.get('config_revision',0) != self.expected_revision:
                    self.status.setText('Общие настройки изменились в облаке. Ваш черновик сохранён в окне; загрузите новые настройки перед сохранением.')
            elif name == 'saved':
                sync_settings(self.vault,value['settings']); self.apply_settings(value['settings']); self.dirty = False
                self.status.setText('Общие настройки подтверждены облаком и будут получены компьютером автоматически.')
            elif name == 'personal':
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                from urllib.parse import urlsplit
                expected=urlsplit(self.vault.get('cloud:connection')['url']);actual=urlsplit(value['url'])
                if actual.scheme!='https' or actual.netloc!=expected.netloc or actual.path!='/diary/connect':raise ValueError('Unexpected diary address')
                QDesktopServices.openUrl(QUrl(value['url']));self.status.setText('Личный дневник открыт в браузере.')
            else: self.status.setText(value if isinstance(value,str) else 'Запрос принят.')
        except Exception as error:
            if name == 'state':
                self.pending = False; self.overview.setText('Состояние не подтверждено: нет связи с облаком. Последний успешный снимок сохранён.'); return
            import httpx
            if isinstance(error,httpx.HTTPStatusError) and error.response.status_code == 409:
                self.status.setText('Не сохранено: настройки уже изменены другим обработчиком. Черновик остался в окне. Нажмите «Загрузить общие настройки заново».')
            else: self.status.setText('Запрос не подтверждён. Общие настройки не перезаписаны; проверьте соединение и повторите.')
        finally:
            if name == 'saved':
                self.saving = False
                for control in self.controls: control.setEnabled(True)
