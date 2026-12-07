"""Read-only SPXW 0DTE collector, including received/expired RT77 event counters."""
import asyncio
from collections import deque
from datetime import datetime
from math import isfinite
from threading import Event, Lock, Thread
from time import monotonic

from paper_calendar import NY, session
from spx_aggressor import Aggressor, install

HOST, PORT, CLIENT_ID = '127.0.0.1', 4002, 8462
WINGS = 8  # Up to 35 lines including the index; leave room for the trading worker.
WINDOW, FRESH, IDLE = 60, 45, 45


def number(value):
    return value if value is not None and isfinite(value) and value >= 0 else None


def strike_window(strikes, anchor):
    center = min(range(len(strikes)), key=lambda i: abs(strikes[i] - anchor))
    return strikes[max(0, center-WINGS):center+WINGS+1]


class Window:
    """Keep two minutes of continuous observations for one contract."""
    def __init__(self, counter=True):
        self.samples = deque()
        self.counter = counter

    def ago(self, now, seconds):
        for timestamp, value in reversed(self.samples):
            if timestamp <= now-seconds:
                return value
        return None

    def read(self, now, volume):
        q = self.samples
        if volume is None or (q and ((self.counter and volume < q[-1][1]) or now-q[-1][0] > 5)):
            q.clear()
        if volume is None:
            return None
        q.append((now, volume))
        while len(q) > 1 and q[1][0] <= now-2*WINDOW:
            q.popleft()
        previous = self.ago(now, WINDOW)
        return volume-previous if previous is not None else None


class Leg:
    def __init__(self, ticker):
        self.t = ticker
        self.aggressor = Aggressor()
        self.window = Window()
        self.oi_window = Window(counter=False)
        self.volume = self.gamma = self.oi = self.last_model = None
        self.last_packet = self.gamma_at = float('-inf')
        ticker.updateEvent += self.update

    def update(self, t):
        now = monotonic()
        if t.marketDataType != 1:
            self.aggressor.reset()
            self.volume = self.gamma = self.oi = None
            self.last_model = t.modelGreeks
            self.window.samples.clear()
            self.oi_window.samples.clear()
            self.last_packet = float('-inf')
            return
        self.last_packet = now
        # tick 8 is this exact option's day volume (never underlying-wide volume).
        oi_tick = 27 if t.contract.right == 'C' else 28
        for tick in t.ticks:
            if tick.tickType == 8:
                self.volume = number(tick.size)
            elif tick.tickType == oi_tick:
                self.oi = number(tick.size)
        if t.modelGreeks is not self.last_model:
            self.last_model = t.modelGreeks
            self.gamma = number(self.last_model.gamma) if self.last_model else None
            self.gamma_at = now

    def read(self, now, spot):
        live = self.t.marketDataType == 1 and now-self.last_packet <= FRESH
        if not live:
            self.aggressor.reset()
        vol = self.volume if live else None
        oi = self.oi if live else None
        gamma = self.gamma if live and now-self.gamma_at <= FRESH else None
        iv = number(getattr(self.last_model,'impliedVol',None)) if gamma is not None else None
        # Dollar delta notional change for a 1% index move, in millions of USD.
        gross = (gamma * oi * 100 * spot**2 * .01 / 1e6
                 if gamma is not None and oi is not None and spot is not None else None)
        flow = self.window.read(now, vol)
        one_minute_ago = self.window.ago(now, WINDOW)
        two_minutes_ago = self.window.ago(now, 2*WINDOW)
        previous_flow = (one_minute_ago-two_minutes_ago
                         if two_minutes_ago is not None and one_minute_ago is not None else None)
        self.oi_window.read(now, oi)
        return dict(volume=vol, flow=flow, oi=oi, gross=gross,
                    iv=iv if iv and iv>0 else None,
                    aggressor=self.aggressor.read(now) if live else None,
                    aggressor_status=self.aggressor.status(now) if live else '行情未更新，等待重连 / 新鲜数据',
                    con_id=self.t.contract.conId,
                    oi_previous=self.oi_window.ago(now, WINDOW), flow_previous=previous_flow)


def collect(publish, active, port=PORT):
    now_ny = datetime.now(NY)
    span = session(now_ny.date())
    if not span or now_ny >= span[1]:
        publish(dict(message='今日现金交易时段已结束或为休市日，没有可监看的当日到期合约。'))
        return
    from ib_insync import IB, Index, Option
    ib = IB()
    trackers = {}
    install(ib, trackers)
    ib.RequestTimeout = 12
    expiry = now_ny.strftime('%Y%m%d')
    notes = deque(maxlen=3)
    dead = []

    def on_error(req, code, msg, contract):
        if code in (1100, 1101, 1102, 1300, 2103):
            dead.append(code)
        elif code in (101, 354, 10089, 10090, 10167, 10168, 10186, 10197, 10225):
            note = f'IB {code}: {msg}'
            if note not in notes:
                notes.append(note)

    ib.errorEvent += on_error
    try:
        # Low-level handshake only: no account/order/position synchronization.
        ib.client.connect(HOST, port, CLIENT_ID, timeout=6)
        if not active():
            return
        ib.reqMarketDataType(1)
        index = Index('SPX', 'CBOE', 'USD')
        if not ib.qualifyContracts(index):
            raise ValueError('未找到 CBOE SPX 指数。')
        if not active():
            return
        idx = ib.reqMktData(index)
        last = [None, float('-inf')]

        def index_update(t):
            if t.marketDataType != 1:
                last[:] = [None, float('-inf')]
            else:
                for tick in t.ticks:
                    if tick.tickType == 4 and number(tick.price) and tick.price > 0:
                        last[:] = [tick.price, monotonic()]

        idx.updateEvent += index_update
        details = ib.reqContractDetails(Option('SPX', expiry, exchange='SMART', currency='USD',
                                              multiplier='100', tradingClass='SPXW'))
        if not active():
            return
        contracts = {}
        for detail in details:
            c = detail.contract
            if (c.symbol, c.tradingClass, c.lastTradeDateOrContractMonth, c.multiplier,
                c.currency, c.exchange) == ('SPX', 'SPXW', expiry, '100', 'USD', 'SMART') and c.right in ('C','P'):
                contracts[c.strike, c.right] = c
        strikes = sorted({k for k, r in contracts})
        if not strikes:
            raise ValueError('未收到今日挂牌的 SPXW 合约；不会改用其他到期日。')
        legs = {}
        current = []
        spot_window = Window(counter=False)
        while active():
            ib.sleep(1)
            if not active():
                break
            when, clock = datetime.now(NY), monotonic()
            if when >= span[1]:
                publish(dict(message='今日到期合约已收盘。'))
                break
            if not ib.isConnected() or dead:
                raise ConnectionError('行情连接中断；重连后重新累计，满1分钟显示成交量、满2分钟显示成交变化。')
            cash = when >= span[0]
            spot = last[0] if cash and idx.marketDataType == 1 and clock-last[1] <= FRESH else None
            spot_window.read(clock,spot if clock-last[1]<=5 else None)
            prior = number(idx.close) if idx.marketDataType == 1 else None
            anchor = spot or (current[len(current)//2] if current else prior)
            if not anchor:
                publish(dict(message='等候 SPX 现价或昨收以选择行权价。请检查指数行情权限。',
                             notes=list(notes)))
                continue
            # Two-strike hysteresis avoids constantly resetting the outer legs.
            selected = strike_window(strikes, anchor)
            if not current or abs(strikes.index(selected[len(selected)//2]) -
                                  strikes.index(current[len(current)//2])) >= 2:
                current = selected
                wanted = {(k,r) for k in current for r in 'CP' if (k,r) in contracts}
                for key in sorted(legs.keys()-wanted):
                    contract = legs.pop(key).t.contract
                    trackers.pop(contract.conId, None)
                    ib.cancelMktData(contract)
                for key in sorted(wanted-legs.keys()):
                    legs[key] = Leg(ib.reqMktData(contracts[key], '101,375'))
                    trackers[contracts[key].conId] = legs[key].aggressor
            rows = [(k, {r:legs[k,r].read(clock,spot) for r in 'CP' if (k,r) in legs})
                    for k in reversed(current)]
            publish(dict(expiry=expiry, when=when, cash=cash, spot=spot, prior=prior,
                         spot_previous=spot_window.ago(clock,WINDOW),
                         spot_age=clock-last[1] if spot is not None else None,
                         rows=rows, notes=list(notes), lines=1+len(legs)))
    finally:
        ib.disconnect()


class Feed:
    """Explicitly controlled shared feed; pausing disconnects and retains one frame."""
    def __init__(self, port=PORT):
        if port not in (4001,4002,7496,7497):
            raise ValueError('不支持的本机行情端口。')
        self.port = port
        self.lock = Lock()
        self.thread = None
        self.seen = 0
        self.data = {}
        self.latest = {}
        self.status = 'stopped'
        self.generation = 0
        self.cancel = Event()

    def _launch(self):
        # Caller holds the lock. Never overlap two clients with the same ID.
        self.cancel = Event()
        self.thread = Thread(target=self.run, args=(self.generation,self.cancel),
                             name='spxw-readonly', daemon=True)
        self.thread.start()

    def start(self):
        with self.lock:
            if self.status == 'running':
                return
            self.status = 'running'
            self.generation += 1
            self.seen = monotonic()
            self.data = dict(message='正在连接本机 Gateway，读取今日 SPXW 合约…')
            if self.thread is None:
                self._launch()

    def pause(self):
        with self.lock:
            if self.status != 'running':
                return
            self.status = 'paused'
            self.generation += 1
            self.cancel.set()
            self.data = self.latest

    def stop(self):
        with self.lock:
            self.status = 'stopped'
            self.generation += 1
            self.cancel.set()
            self.data = self.latest = {}

    def snapshot(self):
        with self.lock:
            self.seen = monotonic()
            return dict(self.data, status=self.status)

    def active(self, generation):
        with self.lock:
            return (self.status == 'running' and generation == self.generation
                    and monotonic()-self.seen < IDLE)

    def publish(self, data, generation):
        with self.lock:
            if self.status == 'running' and generation == self.generation:
                self.data = data
                if 'rows' in data:
                    self.latest = data

    def run(self, generation, cancel):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while self.active(generation):
                try:
                    collect(lambda data:self.publish(data,generation),
                            lambda:self.active(generation), self.port)
                except Exception as exc:
                    self.publish(dict(message='行情连接失败，请检查 Gateway 和行情端口。开启状态下每 30 秒重试；可暂停或停止。',
                                      error=str(exc) or type(exc).__name__),generation)
                if not self.active(generation):
                    break
                cancel.wait(30)
        finally:
            loop.close()
            with self.lock:
                self.thread = None
                if self.status == 'running':
                    if monotonic()-self.seen >= IDLE:
                        self.status = 'paused'
                        self.data = self.latest
                    elif generation != self.generation:
                        self._launch()
