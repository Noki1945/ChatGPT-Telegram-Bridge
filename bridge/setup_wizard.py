"""In-app onboarding: explicit user actions, resumable services, no shell needed."""
import concurrent.futures,secrets,webbrowser
from PySide6.QtCore import Signal,Qt
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QListWidget,QStackedWidget,QWidget,QLabel,QPushButton,QLineEdit,QFormLayout,QComboBox,QPlainTextEdit,QApplication,QScrollArea,QFrame)
from .setup_service import SetupService,SetupError,API_PROVIDERS,MODEL_NAMES
from .cloud_provision import CloudProvision
from .auth import AuthError
from .local_chat_panel import PROFILES

class SetupWizard(QDialog):
    completed=Signal(str,object)
    progress=Signal(str)
    def __init__(self,runtime,parent=None):
        super().__init__(parent);self.runtime=runtime;self.service=SetupService(runtime,self.progress.emit);self.future=None;self.actions=[]
        self.setWindowTitle('Настройка Telegram AI');self.resize(850,670);self.setMinimumSize(700,540)
        self.setStyleSheet('QWidget{font-family:"Segoe UI";font-size:13px;background:#111827;color:#e5edf8} QLabel{color:#d7e1ef;background:transparent} QLineEdit,QComboBox,QPlainTextEdit{background:#1c2739;color:#edf3ff;border:1px solid #3b4c65;border-radius:7px;padding:7px} QPushButton{background:#294a78;color:white;border:0;border-radius:7px;padding:9px} QPushButton:disabled{background:#263243;color:#8492a7} QListWidget{background:#172033;color:#cbd5e1;border:0;border-radius:8px} QListWidget::item{padding:12px} QListWidget::item:selected{background:#315689;color:white}')
        outer=QVBoxLayout(self);title=QLabel('Настроим приложение по шагам');title.setStyleSheet('font-size:23px;font-weight:600');outer.addWidget(title)
        body=QHBoxLayout();outer.addLayout(body,1)
        self.nav=QListWidget();self.nav.addItems(['1  Telegram-бот','2  Нейросеть','3  Модели на ПК','4  Облако','5  Проверка']);self.nav.setFixedWidth(180);self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);body.addWidget(self.nav)
        self.pages=QStackedWidget();body.addWidget(self.pages,1)
        self.bot_page();self.ai_page();self.local_page();self.cloud_page();self.check_page()
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex);self.nav.setCurrentRow(0)
        self.log=QPlainTextEdit();self.log.setReadOnly(True);self.log.setMaximumHeight(72);self.log.document().setMaximumBlockCount(100);outer.addWidget(self.log)
        row=QHBoxLayout();outer.addLayout(row)
        self.cancel=QPushButton('Остановить действие');self.cancel.clicked.connect(self.cancel_action);self.cancel.setEnabled(False);row.addWidget(self.cancel)
        row.addStretch();previous=QPushButton('Назад');previous.clicked.connect(lambda:self.nav.setCurrentRow(max(0,self.nav.currentRow()-1)));row.addWidget(previous)
        following=QPushButton('Далее');following.clicked.connect(lambda:self.nav.setCurrentRow(min(4,self.nav.currentRow()+1)));row.addWidget(following)
        close=QPushButton('Готово');close.clicked.connect(self.close);row.addWidget(close)
        self.completed.connect(self.on_completed,Qt.ConnectionType.QueuedConnection);self.progress.connect(self.log.appendPlainText)

    def page(self,title,description):
        widget=QWidget();layout=QVBoxLayout(widget)
        heading=QLabel(title);heading.setStyleSheet('font-size:20px;font-weight:600');layout.addWidget(heading)
        note=QLabel(description);note.setWordWrap(True);note.setOpenExternalLinks(True);layout.addWidget(note)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);scroll.setFrameShape(QFrame.Shape.NoFrame);scroll.setWidget(widget)
        self.pages.addWidget(scroll);return layout

    def button(self,layout,text,callback):
        button=QPushButton(text);button.clicked.connect(callback);layout.addWidget(button);self.actions.append(button);return button

    def secret(self,placeholder):
        field=QLineEdit();field.setEchoMode(QLineEdit.EchoMode.Password);field.setPlaceholderText(placeholder);return field

    def bot_page(self):
        layout=self.page('Создайте своего бота','BotFather выдаёт токен только владельцу аккаунта Telegram. Откройте его, отправьте /newbot, выберите имя и username с окончанием bot. Затем вставьте токен сюда. Пароль Telegram приложению не нужен.')
        self.button(layout,'Открыть BotFather',lambda:webbrowser.open('https://t.me/BotFather'))
        form=QFormLayout();layout.addLayout(form)
        self.token=self.secret('Токен BotFather; пусто — использовать уже сохранённый');form.addRow('Токен бота',self.token)
        self.owner=QLineEdit(str(self.runtime.store.get('user_id','') or ''));form.addRow('Ваш Telegram ID',self.owner)
        self.group=QLineEdit(str(self.runtime.store.get('group_id','') or ''));self.group.setPlaceholderText('Необязательно, отрицательное число -100…');form.addRow('ID группы',self.group)
        self.button(layout,'Открыть моего бота для определения ID',self.open_bot)
        self.button(layout,'Я нажал «Начать» — найти мой ID',lambda:self.run('owner',self.service.detect_owner(self.bot_token())))
        group_row=QHBoxLayout();layout.addLayout(group_row)
        self.button(group_row,'Добавить в группу',lambda:self.run('group_link',self.service.bot_link(self.bot_token(),group=True)))
        self.button(group_row,'Найти ID группы',self.find_group)
        self.button(layout,'Проверить и сохранить бота',self.save_bot)
        self.bot_status=QLabel('Бот уже сохранён.' if self.runtime.vault.get('telegram') else 'Токен пока не сохранён.');self.bot_status.setWordWrap(True);layout.addWidget(self.bot_status);layout.addStretch()

    def bot_token(self):return self.token.text().strip() or self.runtime.vault.get('telegram','')
    def open_bot(self):self.run('bot_link',self.service.bot_link(self.bot_token()))
    def find_group(self):
        try:owner=int(self.owner.text())
        except ValueError:self.log.appendPlainText('Сначала найдите свой Telegram ID.');return
        self.run('group',self.service.detect_group(self.bot_token(),owner))
    def save_bot(self):
        try:
            owner=int(self.owner.text().strip());group=int(self.group.text().strip()) if self.group.text().strip() else None
        except ValueError:self.log.appendPlainText('Найдите свой ID кнопками выше или введите число.');return
        self.run('bot',self.service.save_bot(self.bot_token(),owner,group))

    def ai_page(self):
        layout=self.page('Подключите нейросеть','ChatGPT: защищённый вход откроется на официальном сайте. API: выберите сервис и вставьте свой ключ. Локальные модели работают на вашем ПК. У каждого участника бота сохраняются собственные подключения и диалоги.')
        self.button(layout,'Войти в ChatGPT через браузер',lambda:self.run('login',self.service.sign_in()))
        form=QFormLayout();layout.addLayout(form)
        self.provider=QComboBox()
        for text,value in [('ChatGPT','chatgpt'),('Модели на компьютере','local'),('Cloudflare — бесплатная тестовая модель','workers_ai'),('OpenAI API','openai'),('DeepSeek API','deepseek'),('Groq — свой ключ, есть бесплатные квоты','groq'),('OpenRouter — свой ключ, есть free-модели','openrouter')]:self.provider.addItem(text,value)
        form.addRow('Подключение',self.provider)
        self.api_key=self.secret('API-ключ выбранного сервиса');form.addRow('Ключ',self.api_key)
        self.ai_model=QComboBox();form.addRow('Модель',self.ai_model)
        self.access=self.secret('Необязательно: пароль доступа для участников, от 12 символов');form.addRow('Пароль бота',self.access)
        self.catalog_button=self.button(layout,'Проверить ключ и получить модели',self.fetch_catalog)
        self.button(layout,'Сохранить подключение',self.save_provider)
        self.provider.currentIndexChanged.connect(self.provider_changed);self.provider_changed()
        note=QLabel('API оплачивается отдельно от подписки ChatGPT. Бесплатные квоты ограничены. Новое облако можно настроить без подписки ChatGPT — с собственным API или локальной моделью.');note.setWordWrap(True);layout.addWidget(note);layout.addStretch()

    def provider_changed(self):
        provider=self.provider.currentData();api=provider in API_PROVIDERS
        self.api_key.setEnabled(api);self.catalog_button.setVisible(api);self.ai_model.clear()
        if provider=='local':
            for label,mode,_ in PROFILES:self.ai_model.addItem(label,mode)
        elif provider=='workers_ai':self.ai_model.addItem('Llama 4 Scout — общая бесплатная квота','@cf/meta/llama-4-scout-17b-16e-instruct')
        elif provider=='chatgpt':self.ai_model.addItem('Из аккаунта ChatGPT',self.runtime.store.get('model',''))
    def fetch_catalog(self):self.run('catalog',self.service.catalog(self.provider.currentData(),self.api_key.text()))
    def save_provider(self):
        password=self.access.text()
        if self.provider.currentData()=='local' and not password:password=self.runtime.vault.get('cloud:local_access_code') or secrets.token_urlsafe(18)
        self.run('provider',self.service.save_provider(self.provider.currentData(),self.ai_model.currentData() or '',self.api_key.text(),password))

    def local_page(self):
        layout=self.page('Скачайте локальные модели','Установка выполняется прямо отсюда: официальный portable-движок проверяется по SHA-256, затем скачиваются выбранные веса. Терминал и отдельный Ollama в автозапуске не нужны. Для поддерживаемой защиты температуры нужна NVIDIA с nvidia-smi. 27B требует значительно больше RAM и диска, чем 9B.')
        self.button(layout,'Установить движок Ollama',lambda:self.run('engine',self.service.install_engine()))
        self.download_model=QComboBox()
        for label,model in [('Qwen 9B — начать с неё',MODEL_NAMES[0]),('Qwen 27B — основная, больше требования к памяти',MODEL_NAMES[1]),('GPT-OSS 20B — дополнительные режимы',MODEL_NAMES[2])]:self.download_model.addItem(label,model)
        layout.addWidget(self.download_model)
        self.button(layout,'Установить выбранную модель — движок и веса',lambda:self.run('model',self.service.install_model(self.download_model.currentData())))
        note=QLabel('Прогресс отображается ниже. Загрузка весов не запускает генерацию и не занимает VRAM. После установки используйте кнопки «Загрузить» / «Выгрузить» в локальном чате.');note.setWordWrap(True);layout.addWidget(note);layout.addStretch()

    def cloud_page(self):
        layout=self.page('Разверните свой облачный резерв','Один раз войдите в Cloudflare и создайте API Token: Account → Workers Scripts: Edit, D1: Edit, Queues: Edit для своего аккаунта. Account ID находится на странице аккаунта. Мастер создаст отдельный Worker, базу и две очереди, загрузит код и привяжет Telegram-бота. Node.js и команды на вашем ПК не нужны.')
        links=QHBoxLayout();layout.addLayout(links)
        self.button(links,'Открыть Cloudflare',lambda:webbrowser.open('https://dash.cloudflare.com/'))
        token_link=self.button(links,'Создать API Token',lambda:webbrowser.open('https://dash.cloudflare.com/profile/api-tokens'))
        form=QFormLayout();layout.addLayout(form)
        self.cf_account=QLineEdit();form.addRow('Account ID',self.cf_account)
        self.cf_token=self.secret('Cloudflare API Token — только для этого действия');form.addRow('API Token',self.cf_token)
        name=self.runtime.store.get('setup_worker_name')
        if not name:name='tg-bridge-'+secrets.token_hex(4);self.runtime.store.set('setup_worker_name',name)
        self.cf_name=QLineEdit(name);form.addRow('Имя Worker',self.cf_name)
        self.cf_subdomain=QLineEdit();self.cf_subdomain.setPlaceholderText('Только если у аккаунта ещё нет workers.dev subdomain');form.addRow('Subdomain',self.cf_subdomain)
        existing=self.runtime.vault.get('cloud:connection')
        if existing:
            token_link.hide()
            for field in (self.cf_account,self.cf_token,self.cf_name,self.cf_subdomain):field.hide();form.labelForField(field).hide()
        self.cloud_status=QLabel('Уже подключено: '+existing['url'] if existing else 'Созданные ресурсы сохраняются при сбое; повторите действие для продолжения. Webhook существующего бота будет заменён при привязке.');self.cloud_status.setWordWrap(True);layout.addWidget(self.cloud_status)
        deploy=self.button(layout,'Создать облако и привязать бота',self.deploy_cloud);deploy.setVisible(not bool(existing))
        self.button(layout,'Проверить существующее облако',lambda:self.run('cloud_check',self.service.worker('/admin/status',{})))
        layout.addStretch()
    def deploy_cloud(self):self.run('cloud',CloudProvision(self.service).deploy(self.cf_account.text().strip(),self.cf_token.text(),self.cf_name.text().strip(),self.cf_subdomain.text().strip()))

    def check_page(self):
        layout=self.page('Проверьте результат','Все шаги можно открыть повторно. Приложение не удаляет существующую историю и не меняет настройки других серверов. Локальные модели не исполняются в Cloudflare; без ПК доступны только облачные подключения.')
        self.button(layout,'Показать состояние подключений',self.check_status)
        self.button(layout,'Применить и перезапустить приложение',self.restart)
        self.summary=QLabel();self.summary.setWordWrap(True);layout.addWidget(self.summary);self.check_status();layout.addStretch()
    def check_status(self):
        v=self.runtime.vault;s=self.runtime.store
        self.summary.setText('\n'.join(['Telegram: '+('сохранён' if v.get('telegram') else 'не настроен'),'Ваш ID: '+str(s.get('user_id','не указан')),'ChatGPT: '+('вход выполнен' if self.runtime.auth.active() else 'не подключён'),'Движок на ПК: '+('установлен' if (self.runtime.local_ai.root/'ollama/ollama.exe').is_file() else 'не установлен'),'Облако: '+('подключено' if v.get('cloud:connection') else 'не подключено')]))

    def run(self,kind,coroutine):
        if self.future:coroutine.close();return
        for button in self.actions:button.setEnabled(False)
        self.cancel.setEnabled(True);self.log.appendPlainText('Выполняю действие…')
        future=self.runtime.submit(coroutine);self.future=future
        def done(f):
            try:value=f.result()
            except concurrent.futures.CancelledError:value={'error':'Действие остановлено. Готовые ресурсы и части моделей сохранены.'}
            except Exception as exc:value={'error':str(exc) if isinstance(exc,(SetupError,AuthError)) else 'Действие не завершено. Проверьте подключение и повторите. Технические данные и секреты не выводятся.'}
            self.completed.emit(kind,value)
        future.add_done_callback(done)

    def on_completed(self,kind,value):
        self.future=None;self.cancel.setEnabled(False)
        for button in self.actions:button.setEnabled(True)
        if isinstance(value,dict) and value.get('error'):self.log.appendPlainText(value['error']);return
        if kind=='bot_link':webbrowser.open(value);self.log.appendPlainText('Нажмите «Начать» в боте, затем вернитесь и нажмите поиск ID.');return
        if kind=='group_link':webbrowser.open(value);self.log.appendPlainText('Добавьте бота в группу. Для всех сообщений настройте BotFather → /setprivacy → Disable. Затем нажмите поиск ID группы.');return
        if kind=='group':self.group.setText(str(value));self.log.appendPlainText('ID группы найден. Сохраните настройки бота.');return
        if kind=='owner':self.owner.setText(str(value));self.log.appendPlainText('ID найден. Нажмите «Проверить и сохранить бота».');return
        if kind=='catalog':
            self.ai_model.clear()
            for model in value:self.ai_model.addItem(model,model)
            self.log.appendPlainText('Ключ проверен. Выберите модель.');return
        if kind=='cloud_check':self.log.appendPlainText('Облако готово.' if value.get('cloud_ready') else 'Облако ещё не готово.');return
        if kind=='cloud':self.cf_token.clear()
        if kind=='bot':self.token.clear();self.bot_status.setText(value)
        self.log.appendPlainText(str(value));self.check_status()

    def cancel_action(self):
        if self.future:self.future.cancel()
    def restart(self):
        if self.future:return
        self.runtime.close();QApplication.exit(73)
    def closeEvent(self,event):
        self.cancel_action();event.accept()

def open_setup(window):
    dialog=getattr(window,'setup_dialog',None)
    if dialog and dialog.isVisible():dialog.raise_();dialog.activateWindow();return
    window.setup_dialog=SetupWizard(window.runtime,window);window.setup_dialog.show()
