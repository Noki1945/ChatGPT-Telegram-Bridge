from urllib.parse import urlsplit

TERMS_URL = 'https://cdn.deepseek.com/policies/en-US/deepseek-terms-of-use.html'
AUTOMATION_REASON = ('DeepSeek Web: автоматизация извлечения ответов не включена. '
    'Условия сервиса ограничивают роботов и передачу аккаунта другим людям. '
    'Используйте официальный DeepSeek API либо бесплатные модели Workers AI.')


class BrowserError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def require_remote_permission(service, authorization=None):
    # Records the owner's report, not independently verified vendor approval.
    if (service != 'deepseek' or not isinstance(authorization,dict)
            or authorization.get('source') != 'owner_reported_service_permission'
            or not {'send_messages','read_answers'}.issubset(set(authorization.get('scope',[])))):
        raise BrowserError('service_restricted', AUTOMATION_REASON)


def local_origin(url):
    try:
        value = urlsplit(url)
        if (value.scheme != 'http' or value.hostname != '127.0.0.1'
                or not value.port or value.username or value.password or value.query or value.fragment):
            raise ValueError()
        return f'http://127.0.0.1:{value.port}'
    except ValueError:
        raise BrowserError('invalid_origin', 'Прототип работает только с собственной локальной тестовой страницей.') from None
