"""Shared-settings projection and human-readable, credential-free monitor status."""
from .schedule import automatic_due, next_slot
import time
from datetime import datetime, timezone, timedelta

SHARED = ('enabled', 'mode', 'interval', 'schedule', 'five_weight', 'ai_brief', 'school', 'url', 'start', 'end')


def sync_settings(vault, state):
    settings = vault.get('grade:settings', {})
    settings.update({key: state[key] for key in SHARED if key in state})
    settings['config_revision'] = state.get('config_revision', 0)
    vault.set('grade:settings', settings)
    return settings


def status_text(state, settings=None, now=None):
    settings = settings or {}; now = time.time() if now is None else now
    interval = int(state.get('interval', settings.get('interval', 900)))
    checked = state.get('checked')
    stale = not checked or (automatic_due(now) and now-checked > max(7200, 2*interval))
    def stamp(value):
        return datetime.fromtimestamp(value, timezone(timedelta(hours=3))).strftime('%d.%m %H:%M МСК') if value else 'ещё не было'
    enabled = state.get('enabled', settings.get('enabled', False))
    executor = {'desktop': 'компьютер', 'cloud': 'облако', 'offline': 'компьютер не на связи'}.get(state.get('active_executor', 'desktop'), 'не подтверждён')
    errors = {'manual_login': 'Нужен ручной вход в дневник.', 'incomplete_report': 'Неполный отчёт: прежние оценки сохранены.',
        'session_expired': 'Сессия истекла.', 'unavailable': 'Дневник или соединение недоступны.', 'owner_changed': 'Владелец изменён; требуется настройка.'}
    next_check = max(state.get('next_check') or 0, state.get('reports_after') or 0)
    if next_check < now and not automatic_due(now): next_check = next_slot(now)
    lines = [f"Мониторинг: {'вкл' if enabled else 'выкл'} | обработчик: {executor}",
        'Последняя успешная: '+stamp(checked), 'Последняя попытка: '+stamp(state.get('last_attempt')),
        'Следующая: '+(stamp(next_check) if next_check else 'после запуска')]
    lines.append('Автоматически: 09:00–17:00 МСК каждый час. В остальное время — /g4.')
    if state.get('quota_alerts_configured') is False: lines.append('Квоты Cloudflare: нужен ключ Analytics Read для предупреждений.')
    if state.get('checking'): lines.append('Сейчас выполняется проверка.')
    elif enabled and next_check and now > next_check+120: lines.append('Проверка задерживается.')
    if enabled and stale: lines.append('⚠ Данные устарели.' if checked else '⚠ Оценки ещё не получены.')
    if (state.get('reports_after') or 0) > now: lines.append('Пауза: дневник ограничил запросы отчётов.')
    if state.get('error'): lines.append(errors.get(state['error'], 'Проверка не завершена.'))
    diagnostic = state.get('diagnostic') or {}
    stages = {'session': 'авторизация', 'diary': 'чтение дневника', 'report_studenttotal': 'сводный отчёт', 'report_studenttotalmarks': 'итоговые отметки'}
    if state.get('error') and diagnostic.get('stage') in stages: lines.append('Этап: '+stages[diagnostic['stage']])
    lines.append(f"Уведомления: {'вкл' if state.get('notifications', True) else 'выкл'} | ожидают: {state.get('pending', 0)}")
    return '\n'.join(lines)
