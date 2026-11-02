#!/usr/bin/env python3
"""Run with IB Gateway Paper market data; never submit an order."""
import argparse
import asyncio
import fcntl
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
import numpy as np
import store
import engine
from local_sim import Portfolio, SYMBOLS, candidates, strategy_exit
from paper_logic import prepared
from option_pricing import historical_volatility

NY = ZoneInfo('America/New_York')


def session_hours(detail, date):
    zone = ZoneInfo({'US/Eastern': 'America/New_York', 'EST': 'America/New_York'}.get(detail.timeZoneId, detail.timeZoneId))
    spans = []
    for item in detail.liquidHours.split(';'):
        if not item.startswith(date.strftime('%Y%m%d')) or 'CLOSED' in item:
            continue
        for segment in item.split(','):
            start, end = segment.split('-')
            opening = pd.Timestamp(datetime.strptime(start, '%Y%m%d:%H%M').replace(tzinfo=zone)).tz_convert(NY)
            closing = pd.Timestamp(datetime.strptime(end, '%Y%m%d:%H%M').replace(tzinfo=zone)).tz_convert(NY)
            # This research model uses the underlying's 09:30–16:00 cash session.
            spans.append((max(opening, opening.normalize()+pd.Timedelta(hours=9, minutes=30)),
                          min(closing, closing.normalize()+pd.Timedelta(hours=16))))
    return spans


class Feed:
    def __init__(self, ib, symbols, book=None):
        self.ib = ib
        self.book = book
        self.symbols = symbols
        self.feeds = {}
        self.date = datetime.now(NY).date()
        self.blocked = set()
        self.global_block = False
        self.ib.errorEvent += self.error

    def error(self, req_id, code, message, contract):
        if code in (354, 10089, 10090, 10167, 10168):
            if contract:
                self.blocked.add(contract.symbol)
            else:
                self.global_block = True
        if code not in (2104, 2106, 2108, 2158):
            print(f'IBKR {code}: {message}', flush=True)

    def setup(self):
        from ib_insync import Stock, Index
        self.ib.reqMarketDataType(1)
        for symbol in self.symbols:
            print(f'订阅 {symbol} 实时行情并加载3周指标预热数据…', flush=True)
            contract = Index('SPX', 'CBOE', 'USD') if symbol == 'SPX' else Stock(symbol, 'SMART', 'USD', primaryExchange='ARCA' if symbol == 'SPY' else 'NASDAQ')
            qualified = self.ib.qualifyContracts(contract)
            if not qualified:
                continue
            details = self.ib.reqContractDetails(contract)
            if not details:
                continue
            from ib_insync import util
            daily = self.ib.reqHistoricalData(contract, endDateTime='', durationStr='3 M',
                barSizeSetting='1 day', whatToShow='TRADES', useRTH=True, formatDate=1, timeout=60)
            if not daily:
                print(f'{symbol}: 缺少波动率预热日线，跳过', flush=True)
                continue
            daily_frame=util.df(daily)
            closes=pd.Series(daily_frame['close'].to_numpy(dtype=float),index=pd.DatetimeIndex(pd.to_datetime(daily_frame['date'])))
            hv=historical_volatility(closes,pd.Timestamp.now(tz=NY))
            print(f'{symbol}: HV20={hv["volatility"]:.4%}, 使用截至{hv["through_date"]}的完整日线（非IV）',flush=True)
            bars = self.ib.reqHistoricalData(contract, endDateTime='', durationStr='3 W',
                                            barSizeSetting='1 min', whatToShow='TRADES', useRTH=True,
                                            formatDate=2, keepUpToDate=True, timeout=60)
            if not bars:
                print(f'{symbol}: 无分钟数据，跳过', flush=True)
                continue
            ticker = self.ib.reqMktData(contract)
            feed = dict(contract=contract, bars=bars, ticker=ticker, last=None,
                        hours=session_hours(details[0], self.date), hv=hv, version=0, processed=None)
            # tickType 4 is a real-time last-price tick. Bid/ask updates do not refresh it.
            def update(t, f=feed, sym=symbol):
                for tick in t.ticks:
                    if tick.tickType == 4 and math.isfinite(tick.price) and tick.price > 0 and t.marketDataType == 1:
                        f['last'] = (float(tick.price), pd.Timestamp(tick.time).tz_convert(NY))
                        stamp = f['last'][1]
                        if (self.book and not self.global_block and sym not in self.blocked
                                and 0 <= (pd.Timestamp.now(tz=NY)-stamp).total_seconds() <= 15
                                and any(start <= stamp < end for start, end in f['hours'])):
                            self.book.tick(sym, f['last'][0], stamp)
            ticker.updateEvent += update
            def bar_update(*args, f=feed):
                f['version'] += 1
            bars.updateEvent += bar_update
            self.feeds[symbol] = feed

    def fresh(self, symbol, now):
        f = self.feeds[symbol]
        if self.global_block or symbol in self.blocked or f['ticker'].marketDataType != 1 or not f['last']:
            return None
        price, stamp = f['last']
        return (price, stamp) if 0 <= (now-stamp).total_seconds() <= 15 else None

    def raw(self, symbol):
        from ib_insync import util
        df = util.df(self.feeds[symbol]['bars'])
        df.index = pd.DatetimeIndex(pd.to_datetime(df.pop('date'), utc=True)).tz_convert(NY)
        df = df[['open', 'high', 'low', 'close', 'volume']].astype(float)
        df = df.between_time('09:30', '15:59').copy()
        if df.index.has_duplicates or not df.index.is_monotonic_increasing:
            raise ValueError(f'{symbol}: 分钟行情重复或乱序')
        if not np.isfinite(df[['open', 'high', 'low', 'close']]).all().all():
            raise ValueError(f'{symbol}: OHLC存在无效数值')
        if symbol == 'SPX':
            df['volume'] = np.nan
        return df


def matching(day, combos):
    cache = {}
    for combo in combos:  # Already ranked. One winning strategy per underlying.
        key = combo['buy']['id']
        if key not in cache:
            cache[key] = bool(engine.entry_signals(day, combo['buy']['implementation'])[-1])
        if cache[key]:
            return combo
    return None


def cycle(book, feed):
    now = pd.Timestamp.now(tz=NY)
    offers = []
    for symbol, f in feed.feeds.items():
        boundary = now.floor('min')
        age = (now-boundary).total_seconds()
        spans = f['hours']
        active = next(((start, end) for start, end in spans if start <= now < end), None)
        p = book.state['positions'].get(symbol)
        if p and now>=pd.Timestamp(p['expiry']):
            # Expiry is fixed at entry. Never value an expired contract using a later spot.
            expiry=pd.Timestamp(p['expiry'])
            raw=feed.raw(symbol)
            target=expiry-pd.Timedelta(minutes=1)
            if target in raw.index:
                book.close(symbol,float(raw.loc[target,'close']),expiry,
                           '合成到期结算：使用到期分钟收盘；日志时间为取得结算数据的时间')
            continue
        q = feed.fresh(symbol, now)
        if q is None:
            continue
        spot, stamp = q
        if active is None:
            continue
        # Completed-minute exits precede new entries. Retry while IB finishes publishing the bar.
        marker = (str(boundary), f['version'])
        if age <= 12 and f['processed'] != marker:
            f['processed'] = marker
            raw = feed.raw(symbol)
            closed = raw[(raw.index < boundary) & (raw.index.date == now.date())]
            if not closed.empty and closed.index[-1] == boundary-pd.Timedelta(minutes=1):
                p = book.state['positions'].get(symbol)
                if p:
                    reason = strategy_exit(p, closed, boundary)
                    if reason:
                        book.close(symbol, float(closed.close.iloc[-1]), boundary, reason)
                # Require a tick from this minute and a complete session prefix for new signals.
                expected = pd.date_range(active[0], boundary-pd.Timedelta(minutes=1), freq='min')
                already = book.state['last_boundary'].get(symbol) == str(boundary)
                if not already and stamp >= boundary and closed.index.equals(expected):
                    book.state['last_boundary'][symbol] = str(boundary)
                    book.save()
                    if symbol not in book.state['positions']:
                        day = prepared(raw, boundary)
                        day.attrs['symbol'] = symbol
                        combo = matching(day, [c for c in book.state['combos'] if c['symbol'] == symbol])
                        if combo:
                            offers.append((combo, spot, stamp, boundary))
        book.tick(symbol, spot, stamp)
    for combo, spot, stamp, boundary in sorted(offers, key=lambda x: (-x[0]['mean_return'], -x[0]['win_rate'], x[0]['id'])):
        # Compute-heavy signals may consume the entry window; do not backdate an entry.
        now = pd.Timestamp.now(tz=NY)
        current = feed.fresh(combo['symbol'], now)
        if current and 0 <= (now-boundary).total_seconds() <= 12 and current[1] >= boundary:
            f=feed.feeds[combo['symbol']]
            expiry=next(end for start,end in f['hours'] if start<=now<end)
            book.enter(combo, current[0], now, boundary, dict(expiry=expiry,hv=f['hv']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--symbols', nargs='+', choices=SYMBOLS, default=list(SYMBOLS))
    parser.add_argument('--state', type=Path, default=store.HOME/'local-sim-hv20.sqlite3')
    parser.add_argument('--client-id', type=int, default=309)
    parser.add_argument('--check', action='store_true', help='检查候选组合和实时行情，不创建账户或模拟成交')
    parser.add_argument('--status', action='store_true', help='读取本地账户，不连接IBKR')
    args = parser.parse_args()
    if args.status:
        if not args.state.exists():
            parser.error('账户尚未创建。')
        import sqlite3
        with sqlite3.connect(f'file:{args.state}?mode=ro', uri=True) as db:
            state = json.loads(db.execute('SELECT payload FROM account WHERE id=1').fetchone()[0])
        print(json.dumps({k: v for k, v in state.items() if k != 'combos'}, ensure_ascii=False, indent=2))
        return
    args.state.parent.mkdir(parents=True, exist_ok=True)
    lock = args.state.with_suffix('.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error('此模拟账户已经在运行，不能重复启动。')
    combos = candidates(args.symbols) if args.check or not args.state.exists() else None
    print('本地虚拟账户；IB连接只读；不下单。', flush=True)
    book = None if args.check else Portfolio(args.state, combos, args.symbols)
    active_combos = combos if args.check else book.state['combos']
    print('有效组合：' + json.dumps({s: sum(c['symbol'] == s for c in active_combos) for s in args.symbols}), flush=True)
    asyncio.set_event_loop(asyncio.new_event_loop())
    from ib_insync import IB
    while True:
        ib = IB()
        try:
            ib.connect('127.0.0.1', 4002, clientId=args.client_id, readonly=True, timeout=15)
            feed = Feed(ib, args.symbols, book)
            feed.setup()
            if not feed.feeds:
                raise RuntimeError('没有可用行情订阅')
            if args.check:
                ib.sleep(10)
                now = pd.Timestamp.now(tz=NY)
                report = {s: {'fresh_realtime_last': feed.fresh(s, now) is not None,
                              'market_data_type': f['ticker'].marketDataType, 'minute_bars': len(f['bars']),
                              'blocked': feed.global_block or s in feed.blocked,
                              'hv20':f['hv'], 'session_hours':[(str(a),str(b)) for a,b in f['hours']]} for s, f in feed.feeds.items()}
                print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
                if not all(s in report and report[s]['fresh_realtime_last'] for s in args.symbols):
                    raise RuntimeError('部分标的没有新鲜实时成交价；休市时也可能出现此结果。')
                return
            heartbeat = 0
            while ib.isConnected() and datetime.now(NY).date() == feed.date:
                ib.sleep(.2)
                cycle(book, feed)
                if time.monotonic()-heartbeat >= 30:
                    heartbeat = time.monotonic()
                    book.save()
                    report = book.summary()
                    now = pd.Timestamp.now(tz=NY)
                    report['fresh_symbols'] = [s for s in feed.feeds if feed.fresh(s, now)]
                    report['underlying_quotes'] = {
                        s: dict(price=f['last'][0] if f['last'] else None,
                                time=str(f['last'][1]) if f['last'] else None,
                                fresh=feed.fresh(s, now) is not None)
                        for s, f in feed.feeds.items()}
                    print(json.dumps(report, ensure_ascii=False), flush=True)
        except KeyboardInterrupt:
            if book:
                book.save('paused', book.summary())
            print('已保存。未平仓的模拟持仓将在下次启动后继续管理。', flush=True)
            return
        except Exception as exc:
            print(f'暂停处理行情：{type(exc).__name__}: {exc}', flush=True)
            if args.check:
                raise
            if book:
                book.save('feed_error', {'error': str(exc)})
        finally:
            ib.disconnect()
        print('15秒后重新连接；期间不生成成交。', flush=True)
        try:
            time.sleep(15)
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
