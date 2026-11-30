"""Desktop-first control panel for the shared installation."""
import asyncio
import httpx
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QLineEdit, QTextEdit, QComboBox, QCheckBox,
    QFormLayout, QMessageBox, QSystemTrayIcon, QMenu, QTabWidget, QScrollArea,
    QTableWidget, QTableWidgetItem)
from .gui import Events, icon, Window
from .runtime import Runtime, autostart
from .commands import reasoning_levels, resolve_effort


class CloudWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.events = Events()
        self.events.status.connect(lambda status: self.status.setText(status.get('telegram', '')))
        self.events.finished.connect(self.finished)
        self.runtime = Runtime(lambda **kw: self.events.status.emit(kw))
        self.store = self.runtime.store
        self.quitting = False
        self.models = []
        self.settings_loaded = False
        self.selected_model = self.store.get('model', '')
        self.selected_effort = 'low'
        self.setWindowTitle('ChatGPT Telegram Bridge — управление серверами')
        self.setWindowIcon(icon()); self.resize(1060, 780)
        self.servers = QTabWidget(); self.setCentralWidget(self.servers)
        self.tabs = QTabWidget(); self.servers.addTab(self.tabs, 'Сервер на компьютере')
        home = self.page('Сервер на компьютере')
        title = QLabel('Основной сервер — этот компьютер'); title.setObjectName('title'); home.addWidget(title)
        self.label(home, 'Приложение принимает задачи и выполняет запросы на компьютере. При потере связи более чем на 15 секунд новые задачи выполняет облачный резерв. После возвращения компьютера приоритет автоматически возвращается ему.')
        self.status = QLabel('Подключение компьютера…'); home.addWidget(self.status)
        row = QHBoxLayout(); home.addLayout(row)
        self.button(row, 'Запустить на компьютере', self.start)
        self.button(row, 'Остановить компьютер', self.stop)
        home.addWidget(QLabel('Модель для новых диалогов'))
        self.model = QComboBox(); self.model.currentIndexChanged.connect(self.refresh_efforts); home.addWidget(self.model)
        self.button(home, 'Обновить доступные модели', self.load_models)
        home.addWidget(QLabel('Усилие модели по умолчанию'))
        self.effort = QComboBox(); home.addWidget(self.effort)
        self.apply_dialogs = QCheckBox('Применить выбранную модель также ко всем существующим диалогам'); home.addWidget(self.apply_dialogs)
        self.label(home, 'Без этой отметки существующие диалоги сохранят свои модели. В отдельном чате модель можно изменить командой /m. Одна выбранная модель используется и компьютером, и резервом.')
        self.button(home, 'Сохранить модель и настройки', self.save_settings)
        self.notice = QLabel(''); self.notice.setWordWrap(True); home.addWidget(self.notice); home.addStretch()

        dialogs = self.page('Диалоги')
        self.label(dialogs, 'Актуальные диалоги из общей базы. /номер или /название открывает диалог в соответствующем чате Telegram; /m меняет его модель.')
        self.button(dialogs, 'Обновить диалоги', self.load_dialogs)
        self.table = QTableWidget(0, 4); self.table.setHorizontalHeaderLabels(['ID', 'Название', 'Модель', 'Усилие'])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers); self.table.horizontalHeader().setStretchLastSection(True)
        dialogs.addWidget(self.table)

        settings = self.page('Настройки')
        settings.addWidget(QLabel('Общая инструкция для каждого диалога'))
        self.prompt = QTextEdit(); self.prompt.setMinimumHeight(180); settings.addWidget(self.prompt)
        self.web = QCheckBox('Разрешить поиск в интернете'); settings.addWidget(self.web)
        self.button(settings, 'Сохранить общую инструкцию и модель', self.save_settings)
        form = QFormLayout(); settings.addLayout(form)
        self.budget = QLineEdit('20'); self.members = QLineEdit(); self.members.setPlaceholderText('Необязательно: User ID через запятую')
        form.addRow('Сообщений участнику в сутки', self.budget); form.addRow('Дополнительные пользователи без лимита', self.members)
        self.label(settings, 'Владелец освобождён от лимита. Новые участники получают лимит автоматически. Сброс — в 00:00 МСК. Команды не считаются; принятый к генерации запрос учитывается даже при ошибке или отмене.')
        self.button(settings, 'Сохранить дневные лимиты', self.save_quota)
        self.startup = QCheckBox('Запускать приложение при входе в Windows'); self.startup.setChecked(self.store.get('startup', False)); settings.addWidget(self.startup)
        self.startup.toggled.connect(self.set_startup); settings.addStretch()

        reserve = self.page('Облачный резерв')
        self.label(reserve, 'Приоритет компьютера включён постоянно. Проверка связи — каждые 5 секунд; после трёх пропусков новые запросы выполняются в облаке. Telegram и история используют общий облачный маршрутизатор, поэтому доступ к Cloudflare нужен и компьютеру.')
        self.label(reserve, 'Закрытие окна сворачивает приложение в трей. «Выход» завершает обработчик компьютера; резерв продолжает работу. Уже начатая генерация при потере компьютера автоматически не повторяется.')
        self.label(reserve, 'В режиме резерва поддерживаются текст, интернет, фото/PDF/TXT до 512 КБ. Голосовые и DOCX пока не поддерживаются. Общие лимиты подписки ChatGPT сохраняются.')
        self.button(reserve, 'Оставить обработку только облаку', self.stop)
        self.button(reserve, 'Вернуть приоритет компьютеру', self.start); reserve.addStretch()
        cloud_page = self.tabs.widget(3); self.tabs.removeTab(3); self.servers.addTab(cloud_page, 'Облачный сервер')
        cloud_content = cloud_page.widget().layout()
        self.label(cloud_content, 'Модель, усилие, интернет, общие инструкции и пользователи без лимита едины для обоих серверов.')
        self.cloud_model = QComboBox(); self.cloud_model.setModel(self.model.model()); cloud_content.addWidget(self.cloud_model)
        self.cloud_model.currentIndexChanged.connect(lambda i: self.model.setCurrentIndex(i))
        self.model.currentIndexChanged.connect(lambda i: self.cloud_model.setCurrentIndex(i))
        self.cloud_effort = QComboBox(); self.cloud_effort.setModel(self.effort.model()); cloud_content.addWidget(self.cloud_effort)
        self.cloud_effort.currentIndexChanged.connect(lambda i: self.effort.setCurrentIndex(i))
        self.effort.currentIndexChanged.connect(lambda i: self.cloud_effort.setCurrentIndex(i))
        self.button(cloud_content, 'Сохранить общую модель и усилие', self.save_settings)
        self.button(cloud_content, 'Общие инструкции, интернет и пользователи', self.open_shared_settings)
        self.store.set('theme', 0)
        Window.apply_theme(self)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(); menu.addAction('Открыть настройки сервера', self.showNormal); menu.addAction('Выход', self.quit)
        self.tray.setContextMenu(menu); self.tray.show()
        self.tray.activated.connect(lambda reason: self.showNormal() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.dispatch(self.request('/admin/settings'), 'load')
        self.load_models(); self.load_dialogs()
        QTimer.singleShot(500, self.start)

    def page(self, title):
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        widget = QWidget(); layout = QVBoxLayout(widget); layout.setContentsMargins(24, 22, 24, 22); layout.setSpacing(14)
        scroll.setWidget(widget); self.tabs.addTab(scroll, title)
        return layout

    @staticmethod
    def label(layout, text):
        label = QLabel(text); label.setWordWrap(True); layout.addWidget(label)

    @staticmethod
    def button(layout, title, callback):
        button = QPushButton(title); button.clicked.connect(callback); layout.addWidget(button)

    async def request(self, path, payload=None):
        connection = self.runtime.vault.get('cloud:connection')
        async with httpx.AsyncClient(timeout=20) as client:
            args = {'headers': {'Authorization': 'Bearer ' + self.runtime.vault.get('cloud:admin_secret')}}
            url = connection['url'].rstrip('/') + path
            response = await (client.get(url, **args) if payload is None else client.post(url, json=payload, **args))
            response.raise_for_status(); return response.json()

    def dispatch(self, coroutine, name):
        self.runtime.submit(coroutine).add_done_callback(lambda future: self.events.finished.emit(future, name))

    def load_models(self):
        self.notice.setText('Загружаю модели вашей подписки… Если идёт ответ, обновление дождётся его завершения.')
        async def load():
            await self.request('/admin/models', {})
            for _ in range(420):
                value = await self.request('/admin/models')
                if value['state'] == 'done': return value['models']
                if value['state'] == 'failed': raise ValueError('Catalog failed')
                await asyncio.sleep(2)
            raise ValueError('Catalog timeout')
        self.dispatch(load(), 'models')

    def load_dialogs(self):
        self.dispatch(self.request('/admin/dialogs'), 'dialogs')

    def refresh_efforts(self, *_):
        selected = self.effort.currentData() or self.selected_effort
        model = next((m for m in self.models if m['slug'] == self.model.currentData()), {})
        self.effort.clear()
        values = reasoning_levels(model)
        for value in values: self.effort.addItem(value, value)
        if not values: self.effort.addItem('По умолчанию', 'low')
        self.effort.setCurrentIndex(max(0, self.effort.findData(resolve_effort(model, selected))))

    def finished(self, future, name):
        try:
            value = future.result()
            if name == 'load':
                self.budget.setText(str(value.get('daily_messages', 20)))
                self.members.setText(', '.join(str(x) for x in value.get('unlimited_users', [])))
                self.prompt.setPlainText(value.get('global_prompt', '')); self.web.setChecked(value.get('web', False))
                self.selected_model = value.get('model', self.selected_model); self.selected_effort = value.get('effort', 'low')
                self.model.setCurrentIndex(max(0, self.model.findData(self.selected_model))); self.refresh_efforts()
                self.cloud_model.setCurrentIndex(self.model.currentIndex())
                self.effort.setCurrentIndex(max(0, self.effort.findData(self.selected_effort)))
                self.settings_loaded = True
            elif name == 'models':
                self.models = value; self.model.blockSignals(True); self.model.clear()
                for model in value: self.model.addItem(model.get('display_name') or model['slug'], model['slug'])
                self.model.setCurrentIndex(max(0, self.model.findData(self.selected_model))); self.model.blockSignals(False)
                self.cloud_model.setCurrentIndex(self.model.currentIndex())
                self.refresh_efforts(); self.notice.setText('Каталог моделей обновлён. Изменения применяются после сохранения.')
            elif name == 'dialogs':
                rows = value['dialogs']; self.table.setRowCount(len(rows))
                for i, row in enumerate(rows):
                    for j, key in enumerate(['id','title','model','effort']): self.table.setItem(i,j,QTableWidgetItem(str(row.get(key) or '—')))
                self.table.resizeColumnsToContents()
            elif name != 'agent':
                self.notice.setText('Настройки сохранены для компьютера и облачного резерва.'); self.load_dialogs()
                QMessageBox.information(self, 'Сохранено', 'Настройки сохранены для компьютера и резерва.')
        except Exception:
            if name != 'agent':
                self.notice.setText('Не удалось выполнить запрос. Проверьте связь с облаком и повторите обновление.')

    def start(self):
        try:
            self.runtime.start().add_done_callback(lambda future: self.events.finished.emit(future, 'agent'))
            self.status.setText('Подключаю основной сервер на компьютере…')
        except ValueError: pass

    def stop(self):
        self.runtime.stop(); self.status.setText('Обработчик компьютера остановлен. Через 15 секунд новые запросы принимает облако.')

    def save_quota(self):
        try:
            budget = int(self.budget.text()); members = [int(x.strip()) for x in self.members.text().split(',') if x.strip()]
            if not 0 < budget <= 10000 or any(x <= 0 for x in members): raise ValueError()
        except ValueError:
            QMessageBox.warning(self, 'Лимиты', 'Укажите лимит от 1 до 10000 и положительные User ID.'); return
        self.dispatch(self.request('/admin/quota', {'daily_messages': budget, 'unlimited_users': members}), 'save')

    def save_settings(self):
        if not self.model.currentData() or not self.settings_loaded:
            self.notice.setText('Дождитесь загрузки настроек и каталога моделей.'); return
        self.selected_model = self.model.currentData()
        self.dispatch(self.request('/admin/settings', {'model': self.selected_model, 'apply_dialogs': self.apply_dialogs.isChecked(),
            'global_prompt': self.prompt.toPlainText(), 'effort': self.effort.currentData() or 'low', 'web': self.web.isChecked()}), 'save')

    def set_startup(self, enabled):
        try: autostart(enabled); self.store.set('startup', enabled)
        except OSError: QMessageBox.warning(self, 'Автозапуск', 'Не удалось изменить автозапуск.')

    def open_shared_settings(self):
        self.servers.setCurrentIndex(0); self.tabs.setCurrentIndex(2)

    def closeEvent(self, event):
        if not self.quitting: self.hide(); event.ignore()
        else: self.runtime.close(); event.accept(); QApplication.quit()

    def quit(self):
        self.quitting = True; self.close()
