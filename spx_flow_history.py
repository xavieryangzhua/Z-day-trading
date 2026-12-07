"""Bounded, display-only history of rolling flow snapshots (never cumulative)."""
from collections import deque
from datetime import timedelta
from threading import Lock

from paper_calendar import NY
from spx_summary import displayed_flow


class FlowHistory:
    """Shared per feed port; repeated browser refreshes cannot add duplicate samples."""
    def __init__(self):
        self.lock = Lock()
        self.points = deque(maxlen=2000)
        self.day = self.last = self.window = None
        self.interrupted = False

    def observe(self, data, now):
        with self.lock:
            day = now.astimezone(NY).date()
            if day != self.day:
                self.points.clear()
                self.day, self.last, self.window = day, None, None
                self.interrupted = False
            cutoff = now - timedelta(minutes=30)
            while self.points and self.points[0]['when'] < cutoff:
                self.points.popleft()
            when = data.get('when')
            if (data.get('status') != 'running' or data.get('message') or
                    when is None or not 0 <= (now-when).total_seconds() <= 10 or
                    when.astimezone(NY).date() != day):
                self.interrupted = True
                return
            # Bound sampling to at most one point per ~2 seconds across all viewers.
            if self.last is not None and (when-self.last).total_seconds() < 1.5:
                return
            totals = displayed_flow(data, now)
            window = (data.get('expiry'), tuple(sorted(
                (k, legs.get('C', {}).get('con_id'), legs.get('P', {}).get('con_id'))
                for k, legs in data.get('rows', []))))
            changed = self.window is not None and window != self.window
            self.points.append(dict(
                when=when, spot=totals['spot'], sides=totals['sides'], total=totals['total'],
                low=totals['low'], high=totals['high'], changed=changed,
                gap=self.interrupted or changed or (
                    self.last is not None and (when-self.last).total_seconds() > 5)))
            self.last, self.window, self.interrupted = when, window, False

    def view(self, now, minutes=15, metric='net'):
        if minutes not in (5, 15, 30) or metric not in ('net', 'weighted', 'traded'):
            raise ValueError('Unsupported history view')
        with self.lock:
            points = [p for p in self.points
                      if now-timedelta(minutes=minutes) <= p['when'] <= now]
        lines, markers = [], []
        for side, name in [('C', 'Call'), ('P', 'Put')]:
            segment, connected = 0, False
            previous_members = None
            for p in points:
                item = p['sides'][side]
                # Existing in-memory net history predates total-volume capture.
                value = item.get(metric)
                if value is None:
                    connected = False
                    continue
                member_key = 'traded_contributors' if metric == 'traded' else 'contributors'
                members = item.get(member_key, ('legacy',))
                used = item.get('traded_used' if metric == 'traded' else 'used', 0)
                total = p.get('total', used)  # Legacy non-null values required all strikes.
                quality = '部分数据' if used < total else '完整'
                if p['gap'] or not connected or members != previous_members:
                    segment += 1
                # Naive New York timestamps intentionally keep the chart axis in NY
                # even when the viewer's browser is in a different timezone.
                stamp = p['when'].astimezone(NY).replace(tzinfo=None).isoformat()
                lines.append(dict(time=stamp, side=name, value=value,
                                  segment=f'{side}-{segment}', spot=p['spot'],
                                  coverage=item['coverage'], unknown=item['unknown'],
                                  low=p['low'], high=p['high'], quality=quality,
                                  scope=f'{quality} · {used}/{total} 档'))
                connected = True
                previous_members = members
        for p in points:
            if p['changed']:
                markers.append(dict(
                    time=p['when'].astimezone(NY).replace(tzinfo=None).isoformat(),
                    event='订阅范围换档', low=p['low'], high=p['high']))
        return lines, markers
