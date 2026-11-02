"""Local synthetic Call portfolio. No broker orders; all money is virtual."""
import hashlib
import json
import math
import sqlite3
from pathlib import Path

import pandas as pd
import engine
import equities
import store
from option_pricing import CallContract

SYMBOLS = ('SPY', 'QQQ', 'SPX', *equities.SYMBOLS)
MODEL = dict(initial_cash=3000., pricing_model='synthetic_atm_hv20_v1', fee=2., take_profit=.5, rate=0., dividend_yield=0.)


def quantity(cash, cost, mean_return, win_rate):
    affordable = max(0, math.floor((cash + 1e-8) / (cost + MODEL['fee'])))
    if mean_return > .8 or win_rate > .8:
        return affordable
    return min(affordable, 3 if mean_return > .5 or win_rate > .6 else 1)


def contract_value(position, spot, timestamp):
    contract = CallContract(position['symbol'], position['strike'], pd.Timestamp(position['expiry']),
                            'european' if position['symbol']=='SPX' else 'american')
    return contract.mark(spot,pd.Timestamp(timestamp),position['volatility'])['contract_value']


def candidates(symbols):
    """Freeze only current, retained, supported research results, with provenance."""
    items = store.ideas()
    buys = {x['id']: x for x in items if x['kind'] == 'buy'}
    sells = [x for x in items if x['kind'] == 'sell']
    sellmap = {x['id']: x for x in sells}
    if any(not x['realize'] or not store.ready(x) for x in items):
        raise ValueError('有未实现或过期想法，请先完成回测。')
    hashes = {s: hashlib.sha256((equities.DATA_DIR / f'{s}_1min.csv').read_bytes()).hexdigest() for s in symbols}
    codes = {'SPY': store.digest(engine.code_snapshot()),
             'other': store.digest(equities.code_snapshot())}
    output = []
    with store.connect() as db:
        for symbol in symbols:
            if symbol == 'SPY':
                rows = db.execute('SELECT id,idea_id,signature,engine_hash,source,summary FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY idea_id)').fetchall()
            else:
                rows = db.execute('SELECT id,idea_id,signature,engine_hash,source,source_hash,status,summary FROM stock_runs WHERE symbol=? AND id IN (SELECT max(id) FROM stock_runs GROUP BY symbol,idea_id)', (symbol,)).fetchall()
            for row in rows:
                buy = buys.get(row['idea_id'])
                if not buy or row['signature'] != store.signature(buy, sells):
                    continue
                if row['engine_hash'] != codes['SPY' if symbol == 'SPY' else 'other']:
                    continue
                source = json.loads(row['source'])
                source_hash = source['actual_sha256'] if symbol == 'SPY' else row['source_hash']
                if source_hash != hashes[symbol] or (symbol != 'SPY' and row['status'] != 'complete'):
                    continue
                removed = store.excluded(symbol, buy['id'])
                for result in json.loads(row['summary']):
                    if (result['sell_id'] in removed or not result['trades'] or
                            result['mean_return'] < 0 or result['win_rate'] < .45):
                        continue
                    output.append(dict(id=f"{symbol}:{buy['id']}:{result['sell_id']}", symbol=symbol,
                                       buy=buy, sell=sellmap[result['sell_id']],
                                       mean_return=result['mean_return'], win_rate=result['win_rate'],
                                       trades=result['trades'], run_id=row['id'], signature=row['signature'],
                                       source=source, engine_hash=row['engine_hash']))
    return sorted(output, key=lambda c: (-c['mean_return'], -c['win_rate'], c['id']))


class Portfolio:
    def __init__(self, path, combos=None, symbols=None):
        code_hash = store.digest({n: (store.ROOT/n).read_text() for n in
                                 ('engine.py', 'paper_logic.py', 'local_sim.py', 'scripts/run_local_sim.py', 'option_pricing.py', 'research_pricing.py')})
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS account(id INTEGER PRIMARY KEY, payload TEXT);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, time TEXT, kind TEXT, payload TEXT);''')
        row = self.db.execute('SELECT payload FROM account WHERE id=1').fetchone()
        if row:
            self.state = json.loads(row[0])
            if symbols is not None and list(symbols) != self.state['symbols']:
                raise ValueError('已有账户的标的不可改变；请使用另一个 --state 文件建立独立账户。')
        else:
            if not combos:
                raise ValueError('没有有效组合，未创建账户。')
            self.state = dict(cash=3000., positions={}, combos=combos, symbols=list(symbols),
                              model=MODEL, last_boundary={}, realized=0., closed=0, wins=0,
                              code_hash=code_hash,
                              created=store.now(), last_marks={}, mode='live-underlying-synthetic-option')
            self.save('created', {'initial_cash': 3000., 'combos': len(combos)})
        if self.state['model'] != MODEL:
            raise ValueError('模型参数已变化，不能覆盖既有账户。')
        if self.state['code_hash'] != code_hash:
            raise ValueError('模拟程序代码已变化；需保留原版本续跑，或使用新的 --state 文件。')

    def save(self, kind=None, payload=None):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO account VALUES(1,?)', (json.dumps(self.state, ensure_ascii=False),))
            if kind:
                self.db.execute('INSERT INTO events(time,kind,payload) VALUES(?,?,?)',
                                (store.now(), kind, json.dumps(payload, ensure_ascii=False)))
        if kind:
            display = {k: v for k, v in payload.items() if k not in ('combo', 'marks')}
            if isinstance(payload.get('combo'), dict):
                display['buy_idea'] = payload['combo']['buy']['name']
                display['sell_method'] = payload['combo']['sell']['name']
            print(f'{store.now()} {kind}: {json.dumps(display, ensure_ascii=False)}', flush=True)

    def enter(self, combo, spot, timestamp, boundary, pricing):
        symbol = combo['symbol']
        if symbol in self.state['positions']:
            return False
        if not math.isfinite(spot) or spot <= 0:
            return False
        expiry=pd.Timestamp(pricing['expiry'])
        if pd.Timestamp(timestamp)>=expiry:
            return False
        if pd.Timestamp(pricing['hv']['through_date']).date()>=pd.Timestamp(timestamp).date():
            raise ValueError('波动率不能使用入场当日或未来数据')
        valuation=dict(symbol=symbol,strike=spot,expiry=expiry.isoformat(),
                       volatility=pricing['hv']['volatility'],volatility_source=pricing['hv'])
        cost = contract_value(valuation,spot,timestamp)
        if not math.isfinite(cost) or cost<=0:return False
        count = quantity(self.state['cash'], cost, combo['mean_return'], combo['win_rate'])
        if not count:
            return False
        position = dict(symbol=symbol, combo=combo, spot=spot, entry_time=str(timestamp),
                        boundary=str(boundary), cost=cost, quantity=count,
                        **{k:v for k,v in valuation.items() if k!="symbol"})
        self.state['cash'] -= count * (cost + MODEL['fee'])
        self.state['positions'][symbol] = position
        self.state['last_marks'][symbol] = dict(value=cost, underlying_price=spot, time=str(timestamp))
        self.save('buy', dict(symbol=symbol, quantity=count, premium=cost, cash=self.state['cash'],
                              combo_id=combo['id'], buy_idea=combo['buy']['name'],
                              sell_method=combo['sell']['name'],
                              historical_mean_percent=round(combo['mean_return']*100, 2),
                              historical_win_percent=round(combo['win_rate']*100, 2),
                              spot=spot, time=str(timestamp), strike=spot, expiry=expiry.isoformat(),
                              volatility=valuation["volatility"], pricing_model=MODEL["pricing_model"]))
        return True

    def close(self, symbol, spot, timestamp, reason):
        p = self.state['positions'][symbol]
        value = contract_value(p, spot, timestamp)
        self.state['positions'].pop(symbol)
        profit = (value - p['cost'] - MODEL['fee']) * p['quantity']
        self.state['cash'] += value * p['quantity']
        self.state['realized'] += profit
        self.state['closed'] += 1
        self.state['wins'] += int(profit > 0)
        self.state['last_marks'].pop(symbol, None)
        self.save('sell', dict(**p, exit_time=str(timestamp), exit_spot=spot, exit_value=value,
                              profit=profit, net_return=profit/(p['cost']*p['quantity']),
                              reason=reason, cash=self.state['cash']))

    def tick(self, symbol, spot, timestamp):
        p = self.state['positions'].get(symbol)
        if (p is None or not math.isfinite(spot) or spot <= 0 or
                pd.Timestamp(timestamp) < pd.Timestamp(p['entry_time']) or
                pd.Timestamp(timestamp) > pd.Timestamp(p['expiry'])):
            return False
        value = contract_value(p, spot, timestamp)
        self.state['last_marks'][symbol] = dict(value=value, underlying_price=spot, time=str(timestamp))
        if (value - p['cost'] - MODEL['fee']) / p['cost'] >= .5 - 1e-10:
            self.close(symbol, spot, timestamp, '净收益达到50%（实时标的模拟估值）')
            return True
        return False

    def summary(self):
        equity = self.state['cash'] + sum(self.state['last_marks'][s]['value'] * p['quantity']
                                         for s, p in self.state['positions'].items())
        return dict(cash=round(self.state['cash'], 2), equity_last_observed=round(equity, 2),
                    net_return=round((equity/3000-1)*100, 3), positions=len(self.state['positions']),
                    closed=self.state['closed'], realized=round(self.state['realized'], 2),
                    wins=self.state['wins'], marks=self.state['last_marks'],
                    holdings=[dict(symbol=s, quantity=p['quantity'],
                                   buy_idea=p['combo']['buy']['name'],
                                   sell_method=p['combo']['sell']['name'])
                              for s,p in self.state['positions'].items()])


def strategy_exit(position, closed, timestamp):
    """Evaluate only completed minute bars; prices come from that minute's close."""
    from paper_logic import exit_reason
    since = pd.Timestamp(position['boundary']).tz_convert(closed.index.tz)
    bars = closed[closed.index >= since]
    if bars.empty:
        return None
    # Never count separated candles as consecutive after a data gap.
    expected = pd.date_range(since, bars.index[-1], freq='min')
    if not bars.index.equals(expected):
        return None
    value = contract_value(position, float(bars.close.iloc[-1]), timestamp)
    gross_return = (value-position['cost'])/position['cost']
    return exit_reason(bars, since, position['combo']['sell']['implementation'], gross_return)
