from datetime import datetime
from bridge.grades.schedule import automatic_due, next_slot

def t(s): return datetime.fromisoformat('2026-12-05T'+s+'+03:00').timestamp()

def test_calendar():
    for h in ('09','10','16','17'): assert automatic_due(t(h+':00:00'))
    for s in ('08:59:59','17:05:00','18:00:00','00:00:00'): assert not automatic_due(t(s))
    assert not automatic_due(t('12:01:00'),t('12:00:00'))
    assert automatic_due(t('12:01:00'),t('11:00:00'))
    assert next_slot(t('16:00:00')) == t('17:00:00')
    assert next_slot(t('17:00:00')) == t('09:00:00')+86400
