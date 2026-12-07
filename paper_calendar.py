"""NYSE cash-session clock for the desktop supervisor; unknown years fail closed.

Source: ICE, 2025-12-23, 2026/2027/2028 holiday and early closing calendar.
Broker liquidHours remains the worker's final session check.
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
HOLIDAYS = set('''2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25
2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31
2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24
2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19
2028-07-04 2028-09-04 2028-11-23 2028-12-25'''.split())
EARLY = {'2026-11-27', '2026-12-24', '2027-11-26', '2028-07-03', '2028-11-24'}


def session(day):
    if not 2026 <= day.year <= 2028:
        raise ValueError('自动交易日历只核验到2028年底，请更新日历后再启用。')
    if day.weekday() >= 5 or day.isoformat() in HOLIDAYS:
        return None
    return (datetime.combine(day, time(9, 30), NY),
            datetime.combine(day, time(13 if day.isoformat() in EARLY else 16), NY))


def phase(now):
    now = now.astimezone(NY)
    span = session(now.date())
    if not span:
        return 'holiday', None
    opening, closing = span
    if now < opening - timedelta(minutes=15):return 'waiting', span
    if now < opening - timedelta(minutes=5):return 'gateway', span
    if now < opening + timedelta(minutes=5):return 'start', span
    if now < closing - timedelta(minutes=1):return 'trading', span
    return 'closing', span
