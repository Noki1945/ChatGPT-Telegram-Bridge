"""Controls for the shared cloud/desktop installation; no stale local history UI."""
import httpx
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
    QLabel, QPushButton, QLineEdit, QTextEdit, QComboBox, QCheckBox, QFormLayout,
    QMessageBox, QSystemTrayIcon, QMenu)
from .gui import Events, icon
from .runtime import Runtime


class CloudWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.events = Events()
        self.events.status.connect(lambda status: self.status.setText(status.get('telegram', '')))
        self.events.finished.connect(self.finished)
        self.runtime = Runtime(lambda **kw: self.events.status.emit(kw))
        self.quitting = False
        self.setWindowTitle('ChatGPT Telegram Bridge — облачный резерв')
        self.setWindowIcon(icon())
        self.resize(740, 730)
        root = QWidget(); layout = QVBoxLayout(root); self.setCentralWidget(root)
        label = QLabel('Компьютер — основной обработчик. Облако принимает новые запросы после 15 с без связи.\n'
                       'История и команды /0, /название, /l, /m, /t находятся в Telegram и в облачной базе.\n'
                       'Уже начатый ответ после потери компьютера повторяется только вручную.')
        label.setWordWrap(True); layout.addWidget(label)
        self.status = QLabel('Подключение…'); layout.addWidget(self.status)
        for text, callback in [('Подключить компьютер', self.start), ('Перейти на облако', self.runtime.stop)]:
            button = QPushButton(text); button.clicked.connect(callback); layout.addWidget(button)
        form = QFormLayout(); layout.addLayout(form)
        self.budget = QLineEdit('20')
        self.members = QLineEdit(); self.members.setPlaceholderText('Необязательно: User ID через запятую')
        form.addRow('Сообщений каждому участнику в сутки', self.budget)
        form.addRow('Дополнительные пользователи без лимита', self.members)
        layout.addWidget(QLabel('Владелец — без внутреннего лимита. Новым участникам автоматически по 20 сообщений.\n'
                                'Команды не расходуют сообщения. Сброс счётчика — каждый день в 00:00 МСК.'))
        button = QPushButton('Сохранить дневные лимиты'); button.clicked.connect(self.save_quota); layout.addWidget(button)
        self.prompt = QTextEdit(); self.prompt.setMaximumHeight(180); form.addRow('Инструкция для каждого диалога', self.prompt)
        self.effort = QComboBox(); self.effort.addItems(['low','medium','high','xhigh','max','ultra']); form.addRow('Усилие по умолчанию', self.effort)
        self.web = QCheckBox('Разрешить поиск в интернете'); layout.addWidget(self.web)
        button = QPushButton('Сохранить общую инструкцию'); button.clicked.connect(self.save_settings); layout.addWidget(button)
        layout.addWidget(QLabel('Запрос, принятый к генерации, считается даже при отмене или ошибке.\n'
                                'Общие ограничения подписки ChatGPT продолжают действовать.'))
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(); menu.addAction('Открыть', self.showNormal); menu.addAction('Выход', self.quit)
        self.tray.setContextMenu(menu); self.tray.show()
        self.tray.activated.connect(lambda reason: self.showNormal() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.dispatch(self.request('/admin/settings'), 'load')
        QTimer.singleShot(500, self.start)

    async def request(self, path, payload=None):
        connection = self.runtime.vault.get('cloud:connection')
        admin = self.runtime.vault.get('cloud:admin_secret')
        async with httpx.AsyncClient(timeout=20) as client:
            args = {'headers': {'Authorization': 'Bearer ' + admin}}
            url = connection['url'].rstrip('/') + path
            response = await (client.get(url, **args) if payload is None else client.post(url, json=payload, **args))
            response.raise_for_status()
            return response.json()

    def dispatch(self, coroutine, name):
        self.runtime.submit(coroutine).add_done_callback(lambda future: self.events.finished.emit(future, name))

    def finished(self, future, name):
        try:
            value = future.result()
            if name == 'load':
                self.budget.setText(str(value.get('daily_messages', 20)))
                self.members.setText(', '.join(str(x) for x in value.get('unlimited_users', [])))
                self.prompt.setPlainText(value.get('global_prompt', ''))
                self.effort.setCurrentText(value.get('effort', 'low'))
                self.web.setChecked(value.get('web', False))
            elif name != 'agent':
                QMessageBox.information(self, 'Сохранено', 'Настройки сохранены на сервере.')
        except Exception:
            if name != 'agent':
                QMessageBox.warning(self, 'Облако', 'Не удалось выполнить запрос к серверу. Проверьте интернет и настройки подключения.')

    def start(self):
        try:
            future = self.runtime.start()
            future.add_done_callback(lambda future: self.events.finished.emit(future, 'agent'))
        except ValueError:
            pass

    def save_quota(self):
        try:
            budget = int(self.budget.text().strip())
            members = [int(x.strip()) for x in self.members.text().split(',') if x.strip()]
            if not 0 < budget <= 10000 or any(x <= 0 for x in members):
                raise ValueError()
        except ValueError:
            QMessageBox.warning(self, 'Лимиты', 'Укажите лимит от 1 до 10000 и положительные User ID либо оставьте список пустым.')
            return
        self.dispatch(self.request('/admin/quota', {'daily_messages': budget, 'unlimited_users': members}), 'save')

    def save_settings(self):
        self.dispatch(self.request('/admin/settings', {'global_prompt': self.prompt.toPlainText(), 'effort': self.effort.currentText(), 'web': self.web.isChecked()}), 'save')

    def closeEvent(self, event):
        if not self.quitting:
            self.hide(); event.ignore()
        else:
            self.runtime.close(); event.accept(); QApplication.quit()

    def quit(self):
        self.quitting = True
        self.close()
