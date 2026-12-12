"""Phone navigation; short commands stay available for watches."""
import re
COMMANDS = [
    ('settings', 'Настройки'), ('account', 'Подключение'), ('diary', 'Дневник'),
    ('l', 'Мои диалоги'), ('g', 'Оценки'), ('h', 'Короткие команды'), ('s', 'Остановить ответ'),
]
PAGES = {
    'settings': ('Настройки', [
        [('Подключение', 'providers'), ('Дневник', 'diary')],
        [('Модель', 'models'), ('Усилие', 'effort')], [('Лимиты', 'quota'), ('Короткие команды', 'help')]]),
    'account': ('ChatGPT', [
        [('Подключить', 'chatgpt')], [('Настройки', 'settings')]]),
    'providers': ('Подключение', [
        [('ChatGPT', 'chatgpt')], [('Свой API-ключ', 'apikey')],
        [('Бесплатная модель', 'free')], [('Назад', 'account')]]),
    'chatgpt': ('Вход в ChatGPT\nПодключение через приложение на компьютере уже работает. Защищённый вход из Telegram будет добавлен отдельно. Сейчас откройте приложение и раздел аккаунтов. Пароль ChatGPT боту не нужен.', [[('Назад', 'account')]]),
    'apikey': ('API-ключ\nПланируется защищённая форма для ключа и выбора сервиса. В этой версии ввод через Telegram ещё не подключён. Не отправляйте ключ обычным сообщением.', [[('Назад', 'providers')]]),
    'endpoint': ('Адрес модели\nПланируется подключение своего совместимого API по адресу сервера, при необходимости с ключом. В этой версии сохранение и проверка адреса ещё не подключены.', [[('Назад', 'providers')]]),
    'free': ('Бесплатная модель\nВыбор сервиса и проверка его возможностей будут добавлены после интерфейса. Бесплатные квоты ограничены; поиск, изображения и файлы зависят от модели.', [[('Назад', 'providers')]]),
    'website': ('Подключение через сайты отключено. Используйте ChatGPT, свой API-ключ или бесплатные модели через /account.', [[('Назад', 'providers')]]),
    'diary': ('Дневник', [
        [('Изменения', 'changes'), ('Ниже 4,5', 'below')], [('Все оценки', 'allgrades'), ('Проверить сейчас', 'check')],
        [('История', 'history'), ('Состояние', 'grade_status')], [('Вход в дневник', 'diary_login')], [('Назад', 'settings')]]),
    'diary_login': ('Вход в дневник\nСейчас вход настраивается в приложении на ПК, вкладка «Оценки». Защищённая форма из Telegram будет добавлена отдельно. Логин и пароль не отправляйте обычным сообщением.', [[('Назад', 'diary')]]),
    'effort': ('Усилие', [
        [('Низкое', 'low'), ('Среднее', 'medium'), ('Высокое', 'high')], [('Назад', 'settings')]]),
}
ACTIONS = dict(settings='/settings', account='/account', providers='/providers', diary='/diary',new='/0',chats='/l',reset='/r',warm='/warm',
    chatgpt='/chatgpt', apikey='/apikey', endpoint='/endpoint', free='/free', website='/website',
    diary_login='/diarylogin', effort='/effort', models='/m', quota='/q', help='/h',
    changes='/g1', below='/g2', allgrades='/g3', check='/g4', history='/g5', grade_status='/g7',
    low='/t low', medium='/t medium', high='/t high')
PAGE_COMMANDS = {**{name: name for name in PAGES if name != 'diary_login'}, 'diarylogin': 'diary_login'}


def page(name):
    key = PAGE_COMMANDS.get(name)
    if not key: return None
    text, rows = PAGES[key]
    return text, {'inline_keyboard': [[{'text': label, 'callback_data': 'ui:'+action} for label, action in row] for row in rows]}


def callback_message(query):
    message = query.get('message', {}); sender = query.get('from', {})
    if message.get('chat', {}).get('type') != 'private' or message['chat'].get('id') != sender.get('id') or sender.get('is_bot'): return None
    data = query.get('data', '')
    command = ACTIONS.get(data[3:]) if data.startswith('ui:') else None
    if re.fullmatch(r'ui:model:[1-9][0-9]{0,2}', data): command = '/m '+data.rsplit(':',1)[1]
    if not command: return None
    return {'chat': message['chat'], 'message_id': message['message_id'], 'from': sender, 'text': command}


def model_markup(models):
    return {'inline_keyboard': [[{'text': str(m.get('display_name') or m['slug'])[:50], 'callback_data': f'ui:model:{i+1}'}] for i,m in enumerate(models[:40])] + [[{'text':'Настройки','callback_data':'ui:settings'}]]}
