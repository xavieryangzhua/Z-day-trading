"""Verified underlying data and frozen current combinations for hindsight replay."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import engine
import equities
import store
from option_pricing import historical_volatility

NY = ZoneInfo('America/New_York')
SYMBOLS = ('QQQ', *equities.SYMBOLS, 'SPX')
EARLY_CLOSES = {*equities.EARLY_CLOSES, '2026-11-27', '2026-12-24'}
# Bounded calendar surrounding the existing source and its 60-day warmup.
# https://www.nyse.com/trade/hours-calendars
# https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx
HOLIDAYS = set('2025-09-01 2025-11-27 2025-12-25 2026-01-01 2026-01-19 2026-02-16 '
               '2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25'.split())


def session_dates(start, end):
    if start < date(2025, 8, 1) or end > date(2026, 12, 31):
        raise ValueError('当前已核对交易日历支持2025-08-01至2026-12-31；更早日期需扩展并核验日历。')
    return [(start+timedelta(days=n)).isoformat() for n in range((end-start).days+1)
            if (start+timedelta(days=n)).weekday() < 5 and (start+timedelta(days=n)).isoformat() not in HOLIDAYS]


def completed_session(day, now=None):
    now=(now or datetime.now(NY)).astimezone(NY)
    if not session_dates(day,day) or day>now.date():return False
    if day<now.date():return True
    close=now.replace(hour=13 if day.isoformat() in EARLY_CLOSES else 16,minute=0,second=0,microsecond=0)
    return now>=close


def supplement_dir():
    return store.ROOT / 'data/replay'


def digest_file(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def manifests():
    base_path = equities.DATA_DIR / 'sources.json'
    base = json.loads(base_path.read_text()) if base_path.exists() else []
    extra = supplement_dir() / 'sources.json'
    return {s['symbol']: s for s in base}, json.loads(extra.read_text()) if extra.exists() else {}


def available_dates(symbols=SYMBOLS):
    base, extra = manifests()
    sets = [set(base.get(s, {}).get('rows_by_day', {})) | set(extra.get(s, {})) for s in symbols]
    return sorted(set.intersection(*sets)) if sets else []


def range_dates(start, end, symbols=SYMBOLS):
    if start > end or (end-start).days > 366:
        raise ValueError('日期范围须为顺序的一年以内。')
    return session_dates(start, end)


def candidates(symbols):
    items = json.loads((store.HOME / 'ideas.json').read_text())
    if any(not i['realize'] or not store.ready(i) for i in items):
        raise ValueError('有未实现或过期想法，请先完成研究回测。')
    buys = {i['id']: i for i in items if i['kind'] == 'buy'}
    sells = [i for i in items if i['kind'] == 'sell']; sellmap = {i['id']: i for i in sells}
    code_hash = store.digest(equities.code_snapshot())
    hashes = {s: digest_file(equities.DATA_DIR / f'{s}_1min.csv') for s in symbols}
    db = sqlite3.connect((store.HOME/'research.sqlite3').resolve().as_uri()+'?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    try:
        runs = db.execute('''SELECT id,created_at,symbol,idea_id,signature,engine_hash,source_hash,status,summary,source
            FROM stock_runs WHERE id IN (SELECT max(id) FROM stock_runs GROUP BY symbol,idea_id)''').fetchall()
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='excluded_combinations'").fetchone()
        excluded = {tuple(r) for r in db.execute('SELECT symbol,buy_id,sell_id FROM excluded_combinations')} if exists else set()
    finally:
        db.close()
    output = []
    for r in runs:
        if r['symbol'] not in symbols or r['idea_id'] not in buys:
            continue
        buy = buys[r['idea_id']]
        if r['engine_hash'] != code_hash or r['signature'] != store.signature(buy, sells) or r['source_hash'] != hashes[r['symbol']] or r['status'] != 'complete':
            continue
        for s in json.loads(r['summary']):
            if (r['symbol'], buy['id'], s['sell_id']) in excluded or not s['trades'] or s['mean_return'] is None or s['mean_return'] < 0 or s['win_rate'] < .45:
                continue
            output.append(dict(id=f"{r['symbol']}:{buy['id']}:{s['sell_id']}", symbol=r['symbol'], buy=buy, sell=sellmap[s['sell_id']],
                mean_return=s['mean_return'], win_rate=s['win_rate'], trades=s['trades'], run_id=r['id'],
                research_created=r['created_at'], research_data_end=json.loads(r['source']).get('end'),
                signature=r['signature'], source_hash=r['source_hash'], engine_hash=r['engine_hash']))
    if not output:
        raise ValueError('没有当前有效且通过原本地脚本筛选的组合。')
    return sorted(output, key=lambda c: (-c['mean_return'], -c['win_rate'], c['id']))


def compact_combos(combos):
    return {'buys': {c['buy']['id']: c['buy'] for c in combos}, 'sells': {c['sell']['id']: c['sell'] for c in combos},
            'combinations': [{**{k: v for k, v in c.items() if k not in ('buy', 'sell')},
                              'buy_id': c['buy']['id'], 'sell_id': c['sell']['id']} for c in combos]}


def validate_bars(bars, symbol):
    if bars.empty or bars.index.has_duplicates or not bars.index.is_monotonic_increasing:
        raise ValueError(f'{symbol}: 行情为空、重复或乱序。')
    cols = ['open', 'high', 'low', 'close'] + ([] if symbol == 'SPX' else ['volume'])
    if not np.isfinite(bars[cols]).all().all() or (bars[['open','high','low','close']] <= 0).any().any():
        raise ValueError(f'{symbol}: 非法行情数值。')
    if ((bars.low > bars[['open','close']].min(axis=1)) | (bars.high < bars[['open','close']].max(axis=1)) | (bars.low > bars.high)).any():
        raise ValueError(f'{symbol}: 非法OHLC。')
    if symbol != 'SPX' and (bars.volume < 0).any():
        raise ValueError(f'{symbol}: 非法成交量。')
    for d, day in bars.groupby(bars.index.date):
        expected = pd.date_range(f'{d} 09:30', periods=210 if str(d) in EARLY_CLOSES else 390, freq='min', tz=NY)
        if not session_dates(d, d) or not day.index.equals(expected):
            raise ValueError(f'{symbol} {d}: 不是完整交易日，禁止补值或提前冒充收盘。')


def read_csv(path):
    frame = pd.read_csv(path)
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.pop('timestamp'), utc=True)).tz_convert(NY)
    return frame[['open', 'high', 'low', 'close', 'volume']]


def indicators(bars, symbol):
    bars = bars.copy(); bars.attrs['symbol'] = symbol
    if symbol == 'SPX':
        bars['volume'] = np.nan
    dates = bars.index.date
    typical = (bars.high + bars.low + bars.close) / 3
    bars['vwap'] = (typical*bars.volume).groupby(dates).cumsum() / bars.volume.groupby(dates).cumsum().replace(0, np.nan)
    bars['ema20'] = bars.close.ewm(span=20, adjust=False, min_periods=20).mean()
    bars['ema5'] = bars.close.ewm(span=5, adjust=False, min_periods=5).mean()
    bars['sma50'] = bars.close.rolling(50, min_periods=50).mean()
    engine.add_web_indicators(bars); engine.add_regime_indicators(bars)
    return bars


def load(symbol, dates):
    base, extra = manifests(); source = base[symbol]
    file = equities.DATA_DIR / source['file']
    if digest_file(file) != source['sha256']:
        raise ValueError(f'{symbol}: 基础行情哈希不匹配。')
    frames = [read_csv(file)]
    provenance = [{'path': str(file), 'sha256': source['sha256']}]
    for d, entry in sorted(extra.get(symbol, {}).items()):
        if d > max(dates):
            continue
        file = supplement_dir() / entry['file']
        if digest_file(file) != entry['sha256']:
            raise ValueError(f'{symbol} {d}: 补充行情哈希不匹配。')
        frames.append(read_csv(file)); provenance.append({'path': str(file), 'sha256': entry['sha256']})
    bars = pd.concat(frames).sort_index()
    bars = bars[bars.index.date <= date.fromisoformat(max(dates))]
    validate_bars(bars, symbol)
    present = set(str(x) for x in bars.index.date)
    missing = set(dates) - present
    if missing:
        raise ValueError(f'{symbol}: 缺少 {", ".join(sorted(missing))}，未生成回放结果。')
    missing_warmup = set(session_dates(bars.index[0].date(), date.fromisoformat(max(dates)))) - present
    if missing_warmup:
        raise ValueError(f'{symbol}: 指标/HV预热期间缺少交易日 {", ".join(sorted(missing_warmup))}，禁止跳过缺口计算。')
    closes = bars.close.groupby(bars.index.date).last()
    closes.index = pd.DatetimeIndex(closes.index)
    hv = {d: historical_volatility(closes, pd.Timestamp(d)) for d in dates}
    bars = indicators(bars, symbol)
    days = {str(d): group for d, group in bars.groupby(bars.index.date) if str(d) in dates}
    return days, hv, provenance


def download_missing(symbols, dates, progress=lambda message: None):
    """Optional, explicit job setting: localhost Paper history, readonly=True, no orders."""
    import asyncio
    asyncio.set_event_loop(asyncio.new_event_loop())
    from ib_insync import IB, Index, Stock, util
    from paper_logic import paper_account
    base, extra = manifests()
    latest = date.fromisoformat(max(dates))
    if not all(completed_session(date.fromisoformat(d)) for d in dates):
        raise ValueError('只能补齐已经结束的纽约交易日。')
    folder = supplement_dir(); folder.mkdir(parents=True, exist_ok=True)
    ib = IB()
    ib.RequestTimeout = 55  # Outlive the historical request's own 45-second timeout.
    try:
        ib.connect('127.0.0.1', 4002, clientId=319, readonly=True, timeout=8)
        paper_account(ib.managedAccounts())
        for symbol in symbols:
            known = set(base[symbol]['rows_by_day']) | set(extra.get(symbol, {}))
            # Include every intervening session needed for prior-day HV and indicators.
            earliest = date.fromisoformat(min(dates)) - timedelta(days=60)
            end = datetime.combine(latest+timedelta(days=1), datetime.min.time(), NY)
            contract = Index('SPX', 'CBOE', 'USD') if symbol == 'SPX' else Stock(symbol, 'SMART', 'USD', primaryExchange='ARCA' if symbol=='SPY' else 'NASDAQ')
            ib.qualifyContracts(contract)
            cursor = end
            while cursor.date() > earliest:
                start = max(earliest, cursor.date()-timedelta(days=7))
                needed = set(session_dates(start, cursor.date()-timedelta(days=1))) - known
                if needed:
                    progress(f'只读下载 {symbol} · 截至 {cursor.date()}')
                    raw = ib.reqHistoricalData(contract, endDateTime=min(cursor,datetime.now(NY)), durationStr='1 W', barSizeSetting='1 min', whatToShow='TRADES', useRTH=True, formatDate=2, timeout=45)
                    if not raw:
                        raise ValueError(f'{symbol}: IBKR没有返回分钟数据，请检查Gateway与行情权限。')
                    frame = util.df(raw).rename(columns={'date': 'timestamp'})
                    frame.index = pd.DatetimeIndex(pd.to_datetime(frame['timestamp'], utc=True)).tz_convert(NY)
                    for d, day in frame.groupby(frame.index.date):
                        if d < earliest or d > latest or d.isoformat() in known:
                            continue
                        clean = day[['open', 'high', 'low', 'close', 'volume']]
                        validate_bars(clean, symbol)
                        file = folder / f'{symbol}_{d}.csv'
                        output = clean.copy(); output.insert(0, 'timestamp', clean.index.tz_convert('UTC').astype(str))
                        tmp = file.with_suffix('.tmp'); output.to_csv(tmp, index=False); tmp.replace(file)
                        extra.setdefault(symbol, {})[d.isoformat()] = {'file': file.name, 'sha256': digest_file(file),
                            'rows': len(day), 'conId': contract.conId, 'retrieved_at': datetime.now(timezone.utc).isoformat(),
                            'source': 'IBKR TRADES / Paper gateway readonly / RTH 1min'}
                        known.add(d.isoformat())
                    manifest_tmp = folder/'sources.tmp'
                    manifest_tmp.write_text(json.dumps(extra, ensure_ascii=False, indent=2)); manifest_tmp.replace(folder/'sources.json')
                    ib.sleep(1)
                cursor -= timedelta(days=7)
    finally:
        ib.disconnect()
