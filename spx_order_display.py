"""Presentation-only order lifecycle; never cancels or changes broker orders."""
from datetime import datetime, timezone


def identity(row):
    if row.get('perm_id', 0) > 0:
        return ('perm', row['perm_id'])
    return ('local', row.get('client_id'), row.get('order_id'),
            row.get('command_id'), row.get('con_id'))


class OrderDisplay:
    def __init__(self):
        self.active = {}
        self.recent = {}

    def update(self, orders, statuses, now):
        current = {identity(row): dict(row) for row in orders}
        for key, row in self.active.items():
            if key not in current:
                status = statuses.get(key)
                # Absence in a successful open-order response is not proof of cancellation.
                if status not in ('Cancelled', 'ApiCancelled', 'Filled'):
                    status = '不再挂单（券商列表已核对）'
                self.recent[key] = dict(row, status=status, display_finished=True,
                    finished_at=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    finished_seconds=now)
        for key in current:
            self.recent.pop(key, None)
        self.active = current
        self.recent = dict(sorted(self.recent.items(),
            key=lambda pair: pair[1]['finished_seconds'], reverse=True)[:20])
        history = list(self.recent.values())
        return list(current.values()) + [row for row in history
            if now-row['finished_seconds'] < 10], history
