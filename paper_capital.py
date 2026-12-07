"""Confirmed, continuous strategy capital. No broker calls or balance resets."""
import json
import math
import re
import sqlite3
from decimal import Decimal, InvalidOperation

import store
from paper_paths import database_path


def principal(value=3000.):
    try:
        valid=(type(value) in (int,float) and math.isfinite(value) and value>=2000 and
               Decimal(str(value)) == Decimal(str(value)).quantize(Decimal('.01')))
    except (InvalidOperation,OverflowError):
        valid=False
    if not valid:
        raise ValueError('策略初始本金须为至少2000美元的有限金额，最多两位小数。')
    return float(value)


def balance(series, before, seed=3000.):
    if not isinstance(series, str) or not re.fullmatch(r'[0-9a-f]{32}', series):
        raise ValueError('连续资金账户标识无效。')
    path = database_path()
    records = []
    seed=principal(seed)
    total = Decimal(str(seed))
    if path.exists():
        with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            for row in db.execute('SELECT id,status,config FROM sessions ORDER BY created,id'):
                cfg = json.loads(row['config'])
                if cfg.get('capital_series') != series:continue
                if cfg.get('capital_seed',3000.) != seed:
                    raise ValueError('连续账户已经启动，首次本金已锁定；不能通过改参数重置本金或累计盈亏。')
                if cfg['trade_date'] >= before:continue
                if row['status'] != 'stopped':
                    raise ValueError(f"连续资金前序会话 {row['id']} 尚未正常结束，需核对。")
                if cfg.get('initial_cash') != float(total):
                    raise ValueError('连续资金历史起始额度出现断层，需核对，不自动重置。')
                settlements = []
                for t in db.execute('SELECT id,state,payload FROM trades WHERE session_id=? ORDER BY id', (row['id'],)):
                    p = json.loads(t['payload'])
                    fills = [f for o in p.get('orders', []) for f in o.get('fills', [])]
                    if t['state'] in ('cancelled', 'rejected') and not fills:
                        settlements.append([t['id'], t['state'], 0.]);continue
                    value = p.get('net_profit')
                    if (t['state'] != 'closed' or p.get('remaining_quantity') != 0 or
                        p.get('fees_confirmed') is not True or not fills or
                        type(value) not in (int, float) or not math.isfinite(value)):
                        raise ValueError(f"交易 {t['id']} 尚未完整平仓结算或手续费未确认，暂停跨日交易。")
                    bought = sum(Decimal(str(f['shares'])) for o in p['orders'] if o['role']=='entry' for f in o['fills'])
                    sold = sum(Decimal(str(f['shares'])) for o in p['orders'] if o['role']!='entry' for f in o['fills'])
                    if bought <= 0 or bought != sold or any(f.get('commission') is None for f in fills):
                        raise ValueError('跨日成交张数或手续费不完整。')
                    actual = sum((Decimal(str(f['shares']))*Decimal(str(f['price']))*100*
                        (-1 if o['role']=='entry' else 1)-Decimal(str(f['commission']))
                        for o in p['orders'] for f in o['fills']), Decimal(0))
                    if not actual.is_finite() or abs(actual-Decimal(str(value)))>Decimal('0.000001'):
                        raise ValueError('跨日净盈亏与实际成交及手续费不一致。')
                    total += Decimal(str(value))
                    settlements.append([t['id'], t['state'], value, fills])
                records.append([row['id'], settlements])
    return dict(initial_cash=float(total), capital_series=series, capital_seed=seed,
                capital_prior_sessions=[r[0] for r in records], capital_basis_hash=store.digest(records))


def validate(config):
    actual = balance(config['capital_series'], config['trade_date'], config.get('capital_seed',3000.))
    if any(config.get(k,3000. if k=='capital_seed' else None) != v for k, v in actual.items()):
        raise ValueError('连续资金与已确认历史结算不一致，禁止重置或使用旧余额。')
    if actual['initial_cash'] < 2000:
        raise ValueError('连续策略净值低于$2000，保持停开仓，不自动重置资金。')
