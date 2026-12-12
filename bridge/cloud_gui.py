"""Desktop-first control panel for the shared installation."""
import asyncio
import httpx
from PySide6.QtCore import QTimer, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap, QIcon
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QLineEdit, QTextEdit, QComboBox, QCheckBox,
    QFormLayout, QMessageBox, QSystemTrayIcon, QMenu, QTabWidget, QScrollArea,
    QTableWidget, QTableWidgetItem, QDialog, QDialogButtonBox, QToolButton)
from .gui import Events, icon, Window
from .runtime import Runtime, autostart
from .commands import reasoning_levels, resolve_effort
from .prompts import DEFAULT_PROMPT
from .help_view import hosting_help
from .network import internet_proxy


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
        root = QWidget(); root_layout = QVBoxLayout(root); root_layout.setContentsMargins(16, 12, 16, 12); root_layout.setSpacing(9); self.setCentralWidget(root)
        heading_row=QHBoxLayout();root_layout.addLayout(heading_row)
        heading = QLabel('Telegram AI'); heading.setObjectName('title'); heading_row.addWidget(heading,1)
        from .setup_wizard import open_setup
        setup_button=QPushButton('Мастер настройки');setup_button.clicked.connect(lambda:open_setup(self));heading_row.addWidget(setup_button)
        subtitle = QLabel('Компьютер в приоритете · автоматический резерв · общие настройки'); subtitle.setObjectName('muted'); root_layout.addWidget(subtitle)
        cards = QHBoxLayout(); cards.setSpacing(12); root_layout.addLayout(cards)
        self.route_card = self.card(cards, 'ОБРАБОТКА', 'Проверяю серверы…')
        self.heartbeat_card = self.card(cards, 'СВЯЗЬ С КОМПЬЮТЕРОМ', 'Нет подтверждения')
        self.cloud_card = self.card(cards, 'ОБЛАЧНЫЙ РЕЗЕРВ', 'Проверяю готовность…')
        self.servers = QTabWidget(); self.servers.setIconSize(QSize(14,14)); root_layout.addWidget(self.servers, 1)
        self.tabs = QTabWidget(); self.servers.addTab(self.tabs, 'Сервер на компьютере')
        home = self.page('Сервер на компьютере')
        title = QLabel('Основной сервер — этот компьютер'); title.setObjectName('title'); home.addWidget(title)
        self.label(home, 'ПК — основной сервер. Нет связи 15 секунд — новые запросы принимает облако.')
        self.status = QLabel('Подключение компьютера…'); home.addWidget(self.status)
        row = QHBoxLayout(); home.addLayout(row)
        self.button(row, 'Запустить на компьютере', self.start)
        self.button(row, 'В облако и закрыть приложение', self.quit)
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
        self.button(home, 'Моё подключение API / бесплатная модель', self.open_connection)
        self.button(home, 'Пароль доступа к моему ChatGPT', self.access_password)
        self.button(home,'Пароль доступа к локальной модели',lambda:self.access_password(local=True))

        dialogs = self.page('Диалоги')
        self.reset_button=self.button(dialogs,'Удалить всю историю чатов бота',self.reset_dialogs)
        self.label(dialogs, 'Актуальные диалоги из общей базы. /номер или /название открывает диалог в соответствующем чате Telegram; /m меняет его модель.')
        self.label(dialogs, 'В Telegram: /l @username — только диалоги, созданные участником; /l @username ID — просмотр истории; /l @username ID 2 — следующая страница. Просмотр не меняет текущий диалог. Часть старых создателей может быть неизвестна.')
        self.button(dialogs, 'Обновить диалоги', self.load_dialogs)
        self.table = QTableWidget(0, 5); self.table.setHorizontalHeaderLabels(['№', 'Имя на сервере', 'Название', 'Модель', 'Усилие'])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers); self.table.horizontalHeader().setStretchLastSection(True)
        dialogs.addWidget(self.table)
        self.button(dialogs,'Показать историю выбранного чата',self.view_history)

        settings = self.page('Настройки')
        main_settings=settings;settings=self.fold(main_settings,'Общая инструкция для нейросетей')
        settings.addWidget(QLabel('Общая инструкция для каждого диалога'))
        self.prompt = QTextEdit(); self.prompt.setAcceptRichText(False); self.prompt.setMinimumHeight(230); self.prompt.setEnabled(False); settings.addWidget(self.prompt)
        self.label(settings, 'Редактируйте стиль и правила ответов здесь. Сохранённый текст действует со следующего запроса во всех новых и существующих диалогах, на компьютере и в облаке. Истории чатов не объединяются; уже начатый ответ не меняется. Команды, поиск учебных заданий и ограничения инструментов добавляются приложением отдельно.')
        self.prompt_save = QPushButton('Сохранить промпт для всех чатов'); self.prompt_save.setEnabled(False); self.prompt_save.clicked.connect(self.save_prompt); settings.addWidget(self.prompt_save)
        self.button(settings, 'Подставить стандартный промпт (затем сохраните)', lambda: self.prompt.setPlainText(DEFAULT_PROMPT))
        self.prompt_notice = QLabel('Загружаю текущий промпт…'); self.prompt_notice.setWordWrap(True); settings.addWidget(self.prompt_notice)
        self.prompt.textChanged.connect(lambda: self.prompt_notice.setText('Есть изменения. Нажмите «Сохранить промпт для всех чатов».'))
        self.prompt.setToolTip('Эта инструкция добавляется к каждому запросу на обоих серверах. История разных диалогов остаётся раздельной.')
        settings=main_settings
        self.web = QCheckBox('Разрешить поиск в интернете'); settings.addWidget(self.web)
        self.button(settings, 'Сохранить общую инструкцию и модель', self.save_settings)
        settings=self.fold(main_settings,'Лимиты участников')
        form = QFormLayout(); settings.addLayout(form)
        self.budget = QLineEdit('20'); self.members = QLineEdit(); self.members.setPlaceholderText('Необязательно: User ID через запятую')
        form.addRow('Сообщений участнику в сутки', self.budget); form.addRow('Дополнительные пользователи без лимита', self.members)
        self.members.setToolTip('Числовые Telegram User ID через запятую. Владелец уже освобождён от лимита, добавлять его сюда не нужно.')
        self.budget.setToolTip('Общий для всех диалогов лимит каждого участника. Счётчик сохраняется при переключении серверов.')
        self.label(settings, 'Владелец освобождён от лимита. Новые участники получают лимит автоматически. Сброс — в 00:00 МСК. Команды не считаются; принятый к генерации запрос учитывается даже при ошибке или отмене.')
        self.button(settings, 'Сохранить дневные лимиты', self.save_quota)
        settings=main_settings
        self.label(settings,'Сброс общей истории всех пользователей этого бота. Настройки, подключения, дневник и счётчики лимитов сохраняются. Сообщения в самом Telegram не удаляются.')
        self.label(settings,'Бесплатные варианты: Cloudflare Workers AI — уже доступен без отдельного ключа; Groq и OpenRouter — с собственным API-ключом. В Telegram откройте /account. У каждого сервиса свои квоты; бесплатность поиска и фото зависит от модели.')
        from .help_view import free_api_help
        self.button(settings,'Бесплатные API: где получить ключ и как подключить',lambda:free_api_help(self))
        # Runtime controls stay visible; detailed capability explanations are folded below.
        self.startup = QCheckBox('Запускать приложение при входе в Windows'); self.startup.setChecked(self.store.get('startup', False)); settings.addWidget(self.startup)
        self.startup.toggled.connect(self.set_startup)
        self.local_ai_startup=QCheckBox('Запускать локальный сервер модели вместе с приложением')
        self.local_ai_startup.setChecked(self.store.get('local_ai_enabled',False))
        self.local_ai_startup.toggled.connect(lambda enabled:self.store.set('local_ai_enabled',enabled))
        settings.addWidget(self.local_ai_startup)
        self.local_fast=QCheckBox('Быстрый режим — держать локальную модель в памяти')
        self.local_fast.setChecked(self.store.get('local_ai_fast_mode',True))
        def set_fast(enabled):
            self.store.set('local_ai_fast_mode',enabled)
            self.runtime.local_ai.fast_mode=enabled
        self.local_fast.toggled.connect(set_fast)
        settings.addWidget(self.local_fast)
        self.label(settings,'При запуске приложения веса моделей не загружаются. Кнопка загрузки заранее готовит выбранную модель; быстрый режим сохраняет её в RAM и видеопамяти между ответами. При смене модели или обработке фото возможна повторная загрузка. Защита от перегрева действует и в простое. Запуск локального сервера меняется после перезапуска приложения; крестик освобождает его ресурсы.')
        from .help_view import document_help
        self.button(settings,'Локальная Qwen: запуск, чаты, память и поиск',lambda:document_help(self,'LOCAL_AI.md','Локальная Qwen — инструкция'))
        settings=self.fold(main_settings,'Возможности и справка')
        self.label(settings, 'ВОЗМОЖНОСТИ ОБОИХ СЕРВЕРОВ\n• Интернет: поиск и чтение доступных публичных страниц, если переключатель включён.\n• Входящие: фото, PDF и TXT до 512 КБ на файл.\n• Ответы: текст, моноширинные таблицы, простые PNG-схемы по прямой просьбе.\n• Художественная генерация изображений, голосовые, DOCX и отправка произвольных файлов пока не подключены.')
        self.label(settings, 'ПОИСК УЧЕБНЫХ ЗАДАНИЙ\nПо номеру бот сначала ищет на выбранных учебных сайтах. По умолчанию — ЕГЭ по информатике. Маленький номер может обозначать тип задания: тогда понадобится уточнить вариант или прислать условие. Недоступный сайт не означает отсутствие задания.')
        self.label(settings, 'Приоритетные источники: Решу ЕГЭ · ФИПИ · Поляков · КЕГЭ · Учи.ру · ЯКласс · Фоксфорд · ИнтернетУрок · РЭШ · Незнайка. Правило добавляется к каждому запросу обоих серверов; требуется включённый интернет.')

        reserve = self.page('Облачный резерв')
        self.label(reserve, 'Рекомендуем Cloudflare Workers Free как резерв для небольшой группы: бот сможет отвечать при выключенном компьютере. Нужен собственный аккаунт и отдельная установка; бесплатные квоты ограничены. GitHub сам по себе сервер не запускает.')
        self.button(reserve, 'Как установить Cloudflare и оценить бесплатные квоты', lambda: hosting_help(self))
        self.label(reserve, 'Приоритет компьютера включён постоянно. Проверка связи — каждые 5 секунд; после трёх пропусков новые запросы выполняются в облаке. Telegram и история используют общий облачный маршрутизатор, поэтому доступ к Cloudflare нужен и компьютеру.')
        self.label(reserve, 'Крестик и переход в облако полностью закрывают приложение и принадлежащий ему сервер модели. Облачные подключения продолжают работать; локальные модели без ПК недоступны. Начатый ответ может прерваться и автоматически не повторяется.')
        self.label(reserve, 'В режиме резерва поддерживаются текст, интернет, фото/PDF/TXT до 512 КБ. Голосовые и DOCX пока не поддерживаются. Общие лимиты подписки ChatGPT сохраняются.')
        self.button(reserve, 'Перейти в облако и закрыть приложение', self.quit)
        self.button(reserve, 'Вернуть приоритет компьютеру', self.start); reserve.addStretch()
        cloud_page = self.tabs.widget(3); self.tabs.removeTab(3); self.servers.addTab(cloud_page, 'Облачный сервер')
        cloud_content = cloud_page.widget().layout()
        self.label(cloud_content, 'Модель, усилие, интернет, общие инструкции и пользователи без лимита едины для обоих серверов.')
        self.button(cloud_content, 'Общие инструкции, интернет и пользователи', self.open_shared_settings)
        from .grades.panel import GradePanel
        self.grade_panel = GradePanel(self.runtime)
        from .local_chat_panel import LocalChatPanel
        self.local_chat=LocalChatPanel(self.runtime,lambda:self.prompt.toPlainText() or DEFAULT_PROMPT)
        self.tabs.addTab(self.local_chat,'Локальный чат')
        self.local_chat.warmed.connect(lambda:self.local_fast.setChecked(True))
        self.local_chat.unloaded.connect(lambda:self.local_fast.setChecked(False))
        warm_home=self.button(home,'Загрузить локальную модель в память…',self.open_local_warm)
        home.removeWidget(warm_home);home.insertWidget(2,warm_home)
        unload_home=self.button(home,'Выгрузить модель из памяти',self.open_local_unload)
        home.removeWidget(unload_home);home.insertWidget(3,unload_home)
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
        QWidget { font-size: 13px; }
        QLabel#title { font-size: 23px; padding-bottom: 2px; }
        QPushButton { padding: 8px 12px; }
        QTabBar::tab { padding: 8px 14px; }
        QLabel#statusCard { padding: 9px 12px; min-height: 30px; }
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
        widget = QWidget(); layout = QVBoxLayout(widget); layout.setContentsMargins(16, 14, 16, 14); layout.setSpacing(9)
        scroll.setWidget(widget); self.tabs.addTab(scroll, title)
        return layout

    @staticmethod
    def fold(layout,title):
        toggle=QToolButton();toggle.setText('▸ '+title);toggle.setCheckable(True);toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        body=QWidget();content=QVBoxLayout(body);content.setContentsMargins(8,6,8,8);body.hide()
        toggle.toggled.connect(lambda opened:(body.setVisible(opened),toggle.setText(('▾ ' if opened else '▸ ')+title)))
        layout.addWidget(toggle);layout.addWidget(body);return content

    @staticmethod
    def label(layout, text):
        label = QLabel(text); label.setWordWrap(True); layout.addWidget(label)

    @staticmethod
    def button(layout, title, callback):
        button = QPushButton(title); button.clicked.connect(callback); layout.addWidget(button)
        return button

    @staticmethod
    def card(layout, title, value):
        label = QLabel(title+'\n'+value); label.setObjectName('statusCard'); label.setWordWrap(True); layout.addWidget(label, 1); return label

    @staticmethod
    def dot(color):
        pix = QPixmap(14,14); pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix); painter.setRenderHint(QPainter.RenderHint.Antialiasing); painter.setPen(QColor(color)); painter.setBrush(QColor(color)); painter.drawEllipse(2,2,10,10); painter.end()
        return QIcon(pix)

    def poll_status(self):
        if self.status_pending or self.quitting or not self.isVisible(): return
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
        if value.get('local_ai_cooling'):self.statusBar().showMessage('ОХЛАЖДЕНИЕ GPU · локальная модель приостановлена · остальные подключения доступны')

    async def request(self, path, payload=None):
        connection = self.runtime.vault.get('cloud:connection')
        async with httpx.AsyncClient(timeout=4 if path == '/admin/status' else 20,proxy=internet_proxy(),trust_env=False) as client:
            args = {'headers': {'Authorization': 'Bearer ' + self.runtime.vault.get('cloud:admin_secret')}}
            url = connection['url'].rstrip('/') + path
            response = await (client.get(url, **args) if payload is None else client.post(url, json=payload, **args))
            if path=='/admin/dialogs/reset' and response.status_code==409:
                raise ValueError('Есть незавершённые запросы. Дождитесь их окончания и повторите сброс.')
            response.raise_for_status(); return response.json()

    def reset_dialogs(self):
        answer=QMessageBox.question(self,'Сброс диалогов','Удалить всю общую историю диалогов всех пользователей этого бота и начать номера с 1?\n\nЭто действие нельзя отменить. Сообщения в Telegram, подключения, дневник и лимиты сохранятся.',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if answer!=QMessageBox.StandardButton.Yes:return
        self.reset_button.setEnabled(False)
        self.dispatch(self.request('/admin/dialogs/reset',{'confirm':'RESET_ALL_DIALOGS'}),'reset_dialogs')

    def open_connection(self):
        self.dispatch(self.request('/admin/connection', {'action':'open'}), 'connection_link')

    def access_password(self,local=False):
        from PySide6.QtWidgets import QInputDialog
        vault_key='cloud:local_access_code' if local else 'cloud:shared_access_code'
        saved=self.runtime.vault.get(vault_key,'')
        if saved:
            box=QMessageBox(self); box.setWindowTitle('Пароль доступа к боту')
            box.setText('Текущий отдельный пароль:\n'+saved+'\n\nОн даёт доступ '+('к локальной модели' if local else 'к запросам ChatGPT')+', но не к администрированию. Для смены и отзыва прежних разрешений нажмите «Да».')
            box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse|Qt.TextInteractionFlag.TextSelectableByKeyboard)
            box.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Close)
            if box.exec()!=QMessageBox.StandardButton.Yes:return
        password,ok=QInputDialog.getText(self,'Новый пароль','От 12 символов; 1234 допускается для тестов. Это пароль бота:',QLineEdit.EchoMode.Password)
        if not ok:return
        if password!='1234' and not 12<=len(password)<=256:
            QMessageBox.warning(self,'Пароль','Нужно от 12 до 256 символов.');return
        async def save():
            result=await self.request('/admin/connection',{'action':'local_password' if local else 'password','password':password})
            self.runtime.vault.set(vault_key,password)
            return result
        self.dispatch(save(),'access_password')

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

    def view_history(self):
        row=self.table.currentRow()
        if row<0 or not self.table.item(row,0):
            QMessageBox.information(self,'История','Выберите чат в таблице.');return
        identity=self.table.item(row,0).data(Qt.ItemDataRole.UserRole)
        if identity:self.dispatch(self.request('/admin/dialogs/history?id='+str(identity)),'history')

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
            elif name == 'connection_link':
                import webbrowser
                webbrowser.open(value['url'])
            elif name == 'reset_dialogs':
                self.reset_button.setEnabled(True);self.load_dialogs()
                QMessageBox.information(self,'История сброшена','Все диалоги удалены. Следующий новый диалог получит номер 1.')
            elif name == 'access_password':
                QMessageBox.information(self,'Пароль сохранён','Новый пароль сохранён. Прежние разрешения этого подключения отозваны; участникам нужно ввести новый пароль в форме.')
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
            elif name == 'history':
                box=QDialog(self);box.setWindowTitle(value['name']+' · последние 40 сообщений');box.resize(850,650)
                layout=QVBoxLayout(box);text=QTextEdit();text.setReadOnly(True);text.setPlainText(value['text']);layout.addWidget(text)
                buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);buttons.rejected.connect(box.reject);layout.addWidget(buttons);box.exec()
            elif name == 'dialogs':
                rows = value['dialogs']; self.table.setRowCount(len(rows))
                for i, row in enumerate(rows):
                    for j,key in enumerate(['number','server_name','title','model','effort']):self.table.setItem(i,j,QTableWidgetItem(str(row.get(key) or '—')))
                    self.table.item(i,0).setData(Qt.ItemDataRole.UserRole,row['id'])
                    self.table.item(i,1).setToolTip('Telegram ID: '+str(row.get('user_id') or 'владелец'))
                self.table.resizeColumnsToContents()
            elif name != 'agent':
                self.notice.setText('Настройки сохранены для компьютера и облачного резерва.'); self.load_dialogs()
                QMessageBox.information(self, 'Сохранено', 'Настройки сохранены для компьютера и резерва.')
        except Exception as exc:
            if name=='reset_dialogs':
                self.reset_button.setEnabled(True)
                QMessageBox.warning(self,'Сброс не выполнен',str(exc) if isinstance(exc,ValueError) else 'Не удалось подтвердить сброс. Проверьте связь и обновите список диалогов.')
                return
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

    def open_local_warm(self):
        self.servers.setCurrentIndex(0);self.tabs.setCurrentWidget(self.local_chat)
        if self.local_chat.models.count():self.local_chat.warm_model()
        else:
            self.local_chat.warm_when_loaded=True;self.local_chat.load_models()

    def stop(self):
        self.runtime.stop(); self.status.setText('Обработчик компьютера остановлен. Через 15 секунд новые запросы принимает облако.')

    def open_local_unload(self):
        self.servers.setCurrentIndex(0);self.tabs.setCurrentWidget(self.local_chat)
        self.local_chat.unload_model()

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
        self.runtime.close(); self.tray.hide(); event.accept(); QApplication.quit()

    def quit(self):
        self.quitting = True; self.close()
