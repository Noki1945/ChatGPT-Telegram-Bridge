"""Desktop-first control panel for the shared installation."""
import asyncio
import httpx
from PySide6.QtCore import QTimer, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap, QIcon
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QLineEdit, QTextEdit, QComboBox, QCheckBox,
    QFormLayout, QMessageBox, QSystemTrayIcon, QMenu, QTabWidget, QScrollArea,
    QTableWidget, QTableWidgetItem)
from .gui import Events, icon, Window
from .runtime import Runtime, autostart
from .commands import reasoning_levels, resolve_effort
from .prompts import DEFAULT_PROMPT
from .help_view import hosting_help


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
        self.status_pending = False
        self.selected_model = self.store.get('model', '')
        self.selected_effort = 'low'
        self.setWindowTitle('ChatGPT Telegram Bridge — управление серверами')
        self.setWindowIcon(icon()); self.resize(1120, 860)
        root = QWidget(); root_layout = QVBoxLayout(root); root_layout.setContentsMargins(22, 20, 22, 16); root_layout.setSpacing(16); self.setCentralWidget(root)
        heading = QLabel('ChatGPT Telegram Bridge'); heading.setObjectName('title'); root_layout.addWidget(heading)
        subtitle = QLabel('Компьютер в приоритете · автоматический резерв · общие настройки'); subtitle.setObjectName('muted'); root_layout.addWidget(subtitle)
        cards = QHBoxLayout(); cards.setSpacing(12); root_layout.addLayout(cards)
        self.route_card = self.card(cards, 'ОБРАБОТКА', 'Проверяю серверы…')
        self.heartbeat_card = self.card(cards, 'СВЯЗЬ С КОМПЬЮТЕРОМ', 'Нет подтверждения')
        self.cloud_card = self.card(cards, 'ОБЛАЧНЫЙ РЕЗЕРВ', 'Проверяю готовность…')
        self.servers = QTabWidget(); self.servers.setIconSize(QSize(14,14)); root_layout.addWidget(self.servers, 1)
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
        self.button(home, 'Изменить промпт для всех чатов', self.open_shared_settings)
        self.notice = QLabel(''); self.notice.setWordWrap(True); home.addWidget(self.notice); home.addStretch()
        self.latency = QLabel('Замеры появятся после нового ответа.'); self.latency.setWordWrap(True); home.addWidget(self.latency)
        self.button(home, 'Показать задержку последних ответов', lambda: self.dispatch(self.request('/admin/latency'), 'latency'))

        dialogs = self.page('Диалоги')
        self.label(dialogs, 'Актуальные диалоги из общей базы. /номер или /название открывает диалог в соответствующем чате Telegram; /m меняет его модель.')
        self.label(dialogs, 'В Telegram: /l @username — только диалоги, созданные участником; /l @username ID — просмотр истории; /l @username ID 2 — следующая страница. Просмотр не меняет текущий диалог. Часть старых создателей может быть неизвестна.')
        self.button(dialogs, 'Обновить диалоги', self.load_dialogs)
        self.table = QTableWidget(0, 4); self.table.setHorizontalHeaderLabels(['ID', 'Название', 'Модель', 'Усилие'])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers); self.table.horizontalHeader().setStretchLastSection(True)
        dialogs.addWidget(self.table)

        settings = self.page('Настройки')
        settings.addWidget(QLabel('Общая инструкция для каждого диалога'))
        self.prompt = QTextEdit(); self.prompt.setAcceptRichText(False); self.prompt.setMinimumHeight(230); self.prompt.setEnabled(False); settings.addWidget(self.prompt)
        self.label(settings, 'Редактируйте стиль и правила ответов здесь. Сохранённый текст действует со следующего запроса во всех новых и существующих диалогах, на компьютере и в облаке. Истории чатов не объединяются; уже начатый ответ не меняется. Команды, поиск учебных заданий и ограничения инструментов добавляются приложением отдельно.')
        self.prompt_save = QPushButton('Сохранить промпт для всех чатов'); self.prompt_save.setEnabled(False); self.prompt_save.clicked.connect(self.save_prompt); settings.addWidget(self.prompt_save)
        self.button(settings, 'Подставить стандартный промпт (затем сохраните)', lambda: self.prompt.setPlainText(DEFAULT_PROMPT))
        self.prompt_notice = QLabel('Загружаю текущий промпт…'); self.prompt_notice.setWordWrap(True); settings.addWidget(self.prompt_notice)
        self.prompt.textChanged.connect(lambda: self.prompt_notice.setText('Есть изменения. Нажмите «Сохранить промпт для всех чатов».'))
        self.prompt.setToolTip('Эта инструкция добавляется к каждому запросу на обоих серверах. История разных диалогов остаётся раздельной.')
        self.web = QCheckBox('Разрешить поиск в интернете'); settings.addWidget(self.web)
        self.button(settings, 'Сохранить общую инструкцию и модель', self.save_settings)
        form = QFormLayout(); settings.addLayout(form)
        self.budget = QLineEdit('20'); self.members = QLineEdit(); self.members.setPlaceholderText('Необязательно: User ID через запятую')
        form.addRow('Сообщений участнику в сутки', self.budget); form.addRow('Дополнительные пользователи без лимита', self.members)
        self.members.setToolTip('Числовые Telegram User ID через запятую. Владелец уже освобождён от лимита, добавлять его сюда не нужно.')
        self.budget.setToolTip('Общий для всех диалогов лимит каждого участника. Счётчик сохраняется при переключении серверов.')
        self.label(settings, 'Владелец освобождён от лимита. Новые участники получают лимит автоматически. Сброс — в 00:00 МСК. Команды не считаются; принятый к генерации запрос учитывается даже при ошибке или отмене.')
        self.button(settings, 'Сохранить дневные лимиты', self.save_quota)
        self.startup = QCheckBox('Запускать приложение при входе в Windows'); self.startup.setChecked(self.store.get('startup', False)); settings.addWidget(self.startup)
        self.startup.toggled.connect(self.set_startup); settings.addStretch()
        self.label(settings, 'ВОЗМОЖНОСТИ ОБОИХ СЕРВЕРОВ\n• Интернет: поиск и чтение доступных публичных страниц, если переключатель включён.\n• Входящие: фото, PDF и TXT до 512 КБ на файл.\n• Ответы: текст, моноширинные таблицы, простые PNG-схемы по прямой просьбе.\n• Художественная генерация изображений, голосовые, DOCX и отправка произвольных файлов пока не подключены.')
        self.label(settings, 'ПОИСК УЧЕБНЫХ ЗАДАНИЙ\nПо номеру бот сначала ищет на выбранных учебных сайтах. По умолчанию — ЕГЭ по информатике. Маленький номер может обозначать тип задания: тогда понадобится уточнить вариант или прислать условие. Недоступный сайт не означает отсутствие задания.')
        self.label(settings, 'Приоритетные источники: Решу ЕГЭ · ФИПИ · Поляков · КЕГЭ · Учи.ру · ЯКласс · Фоксфорд · ИнтернетУрок · РЭШ · Незнайка. Правило добавляется к каждому запросу обоих серверов; требуется включённый интернет.')

        reserve = self.page('Облачный резерв')
        self.label(reserve, 'Рекомендуем Cloudflare Workers Free как резерв для небольшой группы: бот сможет отвечать при выключенном компьютере. Нужен собственный аккаунт и отдельная установка; бесплатные квоты ограничены. GitHub сам по себе сервер не запускает.')
        self.button(reserve, 'Как установить Cloudflare и оценить бесплатные квоты', lambda: hosting_help(self))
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
        from .grades.panel import GradePanel
        self.grade_panel = GradePanel(self.runtime)
        self.grade_tab = QScrollArea(); self.grade_tab.setWidgetResizable(True); self.grade_tab.setWidget(self.grade_panel)
        self.tabs.addTab(self.grade_tab, 'Оценки')
        self.model.setToolTip('Модель для новых диалогов. Чтобы изменить существующие, отметьте флажок применения ко всем диалогам перед сохранением.')
        self.effort.setToolTip('Доступные уровни берутся из каталога выбранной модели. low — минимальное усилие для GPT-6.1 Sol.')
        self.store.set('theme', 0)
        Window.apply_theme(self)
        self.setStyleSheet(self.styleSheet()+'''
        QTabWidget::pane { border: 1px solid #29394e; border-radius: 12px; background: #10151f; }
        QTabBar::tab { background: #151e2d; color: #aab9cc; padding: 12px 20px; margin-right: 5px; border: 1px solid #28384d; border-radius: 8px; }
        QTabBar::tab:selected { background: #223a60; color: #f2f7ff; border-color: #4e83cf; }
        QTabBar::tab:hover { background: #24334a; }
        QScrollArea { border: none; }
        QLabel#statusCard { background: #182333; border: 1px solid #2c405b; border-radius: 12px; padding: 14px 18px; min-height: 44px; }
        QHeaderView::section { background: #22334d; color: #dce8fa; border: none; padding: 9px; }
        QTableWidget { gridline-color: #2b3b50; alternate-background-color: #172132; }
        QCheckBox::indicator { width: 18px; height: 18px; border: 1px solid #627690; border-radius: 4px; background: #182333; }
        QCheckBox::indicator:checked { background: #568ef0; border-color: #93bbff; }
        QStatusBar { color: #aebed3; }
        ''')
        self.table.setAlternatingRowColors(True)
        self.unknown_status()
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(); menu.addAction('Открыть настройки сервера', self.showNormal); menu.addAction('Выход', self.quit)
        self.tray.setContextMenu(menu); self.tray.show()
        self.tray.activated.connect(lambda reason: self.showNormal() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.dispatch(self.request('/admin/settings'), 'load')
        self.load_models(); self.load_dialogs()
        self.health_timer = QTimer(self); self.health_timer.timeout.connect(self.poll_status); self.health_timer.start(5000)
        self.poll_status()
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

    @staticmethod
    def card(layout, title, value):
        label = QLabel(title+'\n'+value); label.setObjectName('statusCard'); label.setWordWrap(True); layout.addWidget(label, 1); return label

    @staticmethod
    def dot(color):
        pix = QPixmap(14,14); pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix); painter.setRenderHint(QPainter.RenderHint.Antialiasing); painter.setPen(QColor(color)); painter.setBrush(QColor(color)); painter.drawEllipse(2,2,10,10); painter.end()
        return QIcon(pix)

    def poll_status(self):
        if self.status_pending or self.quitting: return
        self.status_pending = True; self.dispatch(self.request('/admin/status'), 'status')

    def unknown_status(self):
        for index, title in enumerate(['Компьютер','Облако']):
            self.servers.setTabIcon(index,self.dot('#8390a4')); self.servers.setTabText(index,title+' · нет подтверждения')
            self.servers.setTabToolTip(index,'Состояние не подтверждено. Проверка повторяется каждые 5 секунд.')
        self.route_card.setText('ОБРАБОТКА\nСостояние не подтверждено')
        self.heartbeat_card.setText('СВЯЗЬ С КОМПЬЮТЕРОМ\nОжидаю данные сервера')
        self.cloud_card.setText('ОБЛАЧНЫЙ РЕЗЕРВ\nСвязь не подтверждена')

    def render_status(self, value):
        route = value['route']; ready = value['cloud_ready']; age = value['heartbeat_age_ms']
        desktop = route == 'desktop'; cloud = route == 'cloud'
        pc_title = 'Компьютер · активен' if desktop else 'Компьютер · неактивен'
        cloud_title = 'Облако · активно' if cloud else 'Облако · резерв готов' if ready else 'Облако · не готово'
        for index,title,color in [(0,pc_title,'#42d992' if desktop else '#8390a4'),(1,cloud_title,'#42d992' if cloud else '#f4c55c' if ready else '#f0737b')]:
            self.servers.setTabText(index,title); self.servers.setTabIcon(index,self.dot(color))
        self.servers.setTabToolTip(0,'Зелёный: выбран для новых запросов. Последний heartbeat моложе 15 секунд.' if desktop else 'Нет свежего heartbeat; новые запросы направляются в резерв.')
        self.servers.setTabToolTip(1,'Зелёный — активный обработчик; жёлтый — доступен и настроен, но компьютер имеет приоритет. Готовность не измеряет остаток подписки.')
        active = 'Компьютер' if desktop else 'Облачный сервер' if cloud else 'Нет готового сервера'
        self.route_card.setText('НОВЫЕ ЗАПРОСЫ\n'+active+f" · в очереди: {value['pending']}")
        self.heartbeat_card.setText('ПОСЛЕДНИЙ СИГНАЛ\n'+(f'{age/1000:.0f} с назад · порог 15 с' if age is not None else 'Компьютер ещё не подключался'))
        self.cloud_card.setText('ОБЛАЧНЫЙ СЕРВЕР\n'+('Обрабатывает запросы' if cloud else 'Готов к переключению' if ready else 'Не настроен'))
        self.statusBar().showMessage(f"Настройки общие · {value['model']} · {value['effort']} · интернет: {'включён' if value['web'] else 'выключен'} · задач в обработке: {value['running']}")

    async def request(self, path, payload=None):
        connection = self.runtime.vault.get('cloud:connection')
        async with httpx.AsyncClient(timeout=4 if path == '/admin/status' else 20) as client:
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
            if name == 'status':
                self.status_pending = False; self.render_status(value)
            elif name == 'latency':
                samples = value['samples']
                if not samples: self.latency.setText('Пока нет замеров завершённых ответов.'); return
                latest = samples[0]
                self.latency.setText('Последний ответ: '+('компьютер' if latest['executor']=='desktop' else 'облако')+
                    f" · всего {latest['total_ms']/1000:.1f} с · очередь {(latest['queue_ms'] or 0)/1000:.1f} с · передача компьютеру {(latest['dispatch_ms'] or 0)/1000:.1f} с · генерация {(latest['inference_ms'] or 0)/1000:.1f} с. Замеров: {len(samples)}. Поиск в интернете и сложность задачи влияют на время.")
            elif name == 'load':
                self.budget.setText(str(value.get('daily_messages', 20)))
                self.members.setText(', '.join(str(x) for x in value.get('unlimited_users', [])))
                self.prompt.setPlainText(value.get('global_prompt', '')); self.web.setChecked(value.get('web', False))
                self.selected_model = value.get('model', self.selected_model); self.selected_effort = value.get('effort', 'low')
                self.model.setCurrentIndex(max(0, self.model.findData(self.selected_model))); self.refresh_efforts()
                self.cloud_model.setCurrentIndex(self.model.currentIndex())
                self.effort.setCurrentIndex(max(0, self.effort.findData(self.selected_effort)))
                self.settings_loaded = True
                self.prompt.setEnabled(True); self.prompt_save.setEnabled(True)
                self.prompt_notice.setText('Промпт загружен. Изменения применяются после сохранения.')
            elif name == 'prompt':
                self.prompt_save.setEnabled(True)
                self.prompt_notice.setText('Сохранено для всех чатов и обоих серверов. Применится к следующему запросу.')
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
            if name == 'status':
                self.status_pending = False; self.unknown_status()
                self.statusBar().showMessage('Нет подтверждения состояния серверов. Проверка повторяется каждые 5 секунд.')
            elif name != 'agent':
                self.notice.setText('Не удалось выполнить запрос. Проверьте связь с облаком и повторите обновление.')
                if name == 'prompt':
                    self.prompt_save.setEnabled(True)
                    self.prompt_notice.setText('Не сохранено: нет подтверждения сервера. Текст остался в редакторе; повторите сохранение.')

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

    def save_prompt(self):
        value = self.prompt.toPlainText()
        if len(value.encode('utf-16-le')) // 2 > 20000:
            self.prompt_notice.setText('Промпт слишком длинный: максимум 20 000 символов UTF-16.'); return
        self.prompt_save.setEnabled(False)
        self.prompt_notice.setText('Сохраняю…')
        self.dispatch(self.request('/admin/prompt', {'global_prompt': value}), 'prompt')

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
