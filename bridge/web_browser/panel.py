from PySide6.QtCore import QObject,Signal
from PySide6.QtWidgets import QWidget,QVBoxLayout,QLabel,QPushButton,QCheckBox


class Events(QObject):
    done=Signal(object,str)


class BrowserPanel(QWidget):
    def __init__(self,runtime):
        super().__init__();self.runtime=runtime
        self.events=Events();self.events.done.connect(self.finished)
        layout=QVBoxLayout(self)
        title=QLabel('DeepSeek Web — встроенный браузер');title.setObjectName('title');layout.addWidget(title)
        text=QLabel('Chromium входит в полную браузерную сборку. Chrome, Firefox и расширения не нужны. '
            'Самопроверка работает только с локальной тестовой страницей: 5 пользователей, максимум 2 вкладки, '
            'поток ответа и восстановление профиля. Это не подтверждение совместимости с сайтом DeepSeek. '
            'Владелец сообщил о разрешении DeepSeek; условия и объём разрешения независимо не проверены. '
            'DeepSeek Web выполняется только на компьютере; облако доставляет запросы и ответы. '
            'После ручного входа проверьте подключение и включите его кнопкой ниже.')
        text.setWordWrap(True);layout.addWidget(text)
        self.status=QLabel('Движок запускается только по необходимости.');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.check=QPushButton('Проверить движок и очередь на локальной странице');self.check.clicked.connect(self.test);layout.addWidget(self.check)
        self.login=QPushButton('Открыть отдельное окно DeepSeek для ручного входа');self.login.clicked.connect(self.manual);layout.addWidget(self.login)
        self.visible=QCheckBox('Показывать браузер для ручных проверок DeepSeek (hCaptcha)')
        self.visible.setChecked(bool(runtime.vault.get('deepseek:web_visible')))
        layout.addWidget(self.visible)
        self.enable=QPushButton('Проверить вход и включить DeepSeek Web для бота');self.enable.clicked.connect(self.activate);layout.addWidget(self.enable)
        note=QLabel('Ручной вход не использует пароли и cookies из обычных браузеров. '
            'Если Google блокирует вход, окно не обходит эту проверку. '
            'Профиль хранится отдельно от дистрибутива под текущим пользователем Windows.')
        note.setWordWrap(True);layout.addWidget(note);layout.addStretch()

    def dispatch(self,coroutine,name):
        self.check.setEnabled(False);self.login.setEnabled(False);self.enable.setEnabled(False)
        self.runtime.submit(coroutine).add_done_callback(lambda future:self.events.done.emit(future,name))

    def test(self):
        from .prototype import self_test
        self.status.setText('Запускаю автономный тест. Данные аккаунтов не используются.')
        self.dispatch(self_test(),'test')

    def manual(self):
        from .manual import open_manual_session
        async def manual():
            agent=self.runtime.cloud_agent
            if agent.jobs:raise ValueError('Дождитесь завершения запросов.')
            if agent.web_client is not None:
                await agent.web_client.close();agent.web_client=None
            return await open_manual_session()
        self.status.setText('Войдите вручную в открывшемся окне и закройте его. Состояние входа ещё не проверено.')
        self.dispatch(manual(),'manual')

    def activate(self):
        show=self.visible.isChecked()
        async def enable():
            from ..storage import data_dir
            from .deepseek import DeepSeekWeb
            agent=self.runtime.cloud_agent
            if agent.jobs:raise ValueError('Дождитесь завершения запросов.')
            if agent.web_client is not None:
                await agent.web_client.close();agent.web_client=None
            agent.web_client=DeepSeekWeb(data_dir()/'deepseek-web',headless=not show,notify=lambda text:self.events.done.emit(None,'challenge'))
            await agent.web_client.probe()
            self.runtime.vault.set('deepseek:web_visible',show)
            self.runtime.vault.set('deepseek:web_enabled',True)
            return {'enabled':True}
        self.status.setText('Проверяю сохранённый вход. Закройте отдельное окно DeepSeek.')
        self.dispatch(enable(),'enable')

    def finished(self,future,name):
        if name=='challenge':
            self.status.setText('DeepSeek запросил hCaptcha. Пройдите проверку вручную в окне браузера; запрос не будет отправлен повторно.')
            return
        self.check.setEnabled(True);self.login.setEnabled(True);self.enable.setEnabled(True)
        try:
            result=future.result()
            if name=='enable':
                self.status.setText('Вход подтверждён, DeepSeek Web включён. Запустите сервер на компьютере; в Telegram выберите /account → DeepSeek Web, затем /0.')
                return
            self.status.setText(('Локальная проверка прошла: '+str(result['users'])+' пользователей, максимум '+
                str(result['max_pages'])+' вкладки, профиль восстановлен, '+str(result['seconds'])+' с. '
                'Сайт DeepSeek не тестировался.') if name=='test' else
                'Окно закрыто, профиль сохранён. Авторизация и автоматические запросы к DeepSeek ещё не проверены.')
        except Exception:
            self.status.setText('Проверка не завершена. Нужна сборка со встроенным движком; '
                'проверьте также, не занят ли его профиль другим окном. Приватные данные в ошибке не выводятся.')
