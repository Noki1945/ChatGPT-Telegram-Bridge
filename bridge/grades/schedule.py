"""Hourly Moscow school checks; explicit requests bypass the calendar."""
from datetime import datetime, timezone, timedelta
MSK = timezone(timedelta(hours=3))

def next_slot(now):
    day = datetime.fromtimestamp(now, MSK).replace(minute=0, second=0, microsecond=0)
    for offset in range(2):
        for hour in range(9, 18):
            slot = (day + timedelta(days=offset)).replace(hour=hour).timestamp()
            if slot > now: return slot

def automatic_due(now, last_attempt=None):
    local = datetime.fromtimestamp(now, MSK)
    slot = local.replace(minute=0, second=0, microsecond=0).timestamp()
    return 9 <= local.hour <= 17 and local.minute < 5 and (last_attempt or 0) < slot
