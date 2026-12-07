"""Daily realized-P&L entry gate; exits and other risk checks remain independent."""
import json
import math
from datetime import datetime
from zoneinfo import ZoneInfo

DEFAULT = dict(enabled=True, profit=100., loss=100., exception_enabled=True,
               win_rate=90., mean_return=100.)


def validate(value):
    if value is None:return
    if not isinstance(value,dict) or set(value)!=set(DEFAULT):
        raise ValueError('每日停手参数不完整。')
    for key in ('enabled','exception_enabled'):
        if type(value[key]) is not bool:raise ValueError('每日停手开关无效。')
    for key in ('profit','loss','win_rate','mean_return'):
        n=value[key]
        if type(n) not in (int,float) or not math.isfinite(n) or n<0 or (key in ('profit','loss') and n==0):
            raise ValueError('每日盈亏限额须为正数，例外门槛须为非负有限数。')
    if value['win_rate']>100:raise ValueError('例外胜率须在0至100%之间。')


def policy(settings):
    # Frozen legacy sessions keep their original behavior.
    value=settings.get('daily_limits')
    validate(value)
    return value if value is not None else {**DEFAULT,'enabled':False}


def trigger(rules, realized, previous=None):
    if not math.isfinite(realized):raise ValueError('每日已实现净盈亏无效，禁止新增。')
    if not rules['enabled']:return None
    if previous:return previous
    if realized>=rules['profit']-1e-8:return 'profit'
    if realized<=-rules['loss']+1e-8:return 'loss'
    return None


def exceptional(rules, combo):
    if not rules['exception_enabled']:return False
    for key in ('win_rate','mean_return'):
        value=combo.get(key)
        if type(value) in (int,float) and math.isfinite(value) and (key!='win_rate' or 0<=value<=1):
            if value>=rules[key]/100:return True
    return False


def allowed(rules, reason, combo):
    return not rules['enabled'] or not reason or exceptional(rules,combo)


def restore(repository, sid, day):
    """Same environment, NY date, all strategy sessions; never broker-wide P&L.

    Read receipts once on startup. The current session is restored separately by
    the worker, so no fills are counted twice. Paper and Live use separate DBs.
    """
    from paper_logic import position_pnl
    with repository.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS daily_entry_limits(day TEXT PRIMARY KEY, reason TEXT, realized REAL)')
        row=db.execute('SELECT reason FROM daily_entry_limits WHERE day=?',(day,)).fetchone()
        rows=db.execute('SELECT t.state,t.payload,t.signal_time FROM trades t WHERE t.session_id!=? AND t.signal_time>=?',
                        (sid,day)).fetchall()
    total=0.;estimated=False
    for item in rows:
        if datetime.fromisoformat(item['signal_time']).astimezone(ZoneInfo('America/New_York')).date().isoformat()!=day:continue
        mark=position_pnl(json.loads(item['payload']).get('orders',[]))
        if item['state'] not in ('closed','cancelled','rejected') or mark['remaining_quantity']:
            raise ValueError('当日其他策略会话尚有未结持仓，禁止重置每日限额。')
        total+=mark['realized_net'];estimated |= not mark['fees_confirmed']
    return total,estimated,row['reason'] if row else None


def persist_trigger(repository, day, reason, realized):
    with repository.connect() as db:
        db.execute('INSERT OR IGNORE INTO daily_entry_limits VALUES(?,?,?)',(day,reason,realized))


def description(rules):
    if not rules['enabled']:return '每日盈亏停手：关闭'
    exception=(f"；例外：历史胜率≥{rules['win_rate']:g}% 或平均单笔收益率≥{rules['mean_return']:g}%"
               if rules['exception_enabled'] else '；不允许例外买入')
    return f"每日已实现净盈亏达到 +${rules['profit']:g} / -${rules['loss']:g} 后暂停普通买入"+exception
