"""Read-only UI projections. Never initialize databases or import a worker."""
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import streamlit as st
import store
from paper_paths import database_path

NY = ZoneInfo('America/New_York')


def file_version(path):
    path = Path(path)
    try:
        s = path.stat()
        return (str(path.resolve()), s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    except FileNotFoundError:
        return (str(path.resolve()), None)


def db_version(path):
    return tuple(file_version(str(path) + suffix) for suffix in ('', '-wal', '-journal'))


@contextmanager
def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        yield db
    finally:
        db.close()


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


@st.cache_data(show_spinner=False, max_entries=64)
def file_hash(version):
    if version[1] is None:
        return None
    with open(version[0], 'rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def ideas():
    path = store.HOME / 'ideas.json'
    # Writers replace this file atomically. Do not take the backtest's long-lived lock.
    return json.loads(path.read_text()) if path.exists() else []


@st.cache_data(show_spinner=False, max_entries=8)
def research_summaries(version):
    path = version[0][0]
    if version[0][1] is None:
        return [], [], [], set()
    with readonly(path) as db:
        spy = [dict(r) for r in db.execute('''SELECT id,idea_id,signature,engine_hash,source,summary
            FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY idea_id)''')] if has_table(db, 'runs') else []
        stocks = [dict(r) for r in db.execute('''SELECT id,symbol,idea_id,signature,engine_hash,source_hash,status,source,summary
            FROM stock_runs WHERE id IN (SELECT max(id) FROM stock_runs GROUP BY symbol,idea_id)''')] if has_table(db, 'stock_runs') else []
        layered = [dict(r) for r in db.execute('''SELECT id,symbol,variant,code_hash,source_hash,summary,
            json_extract(snapshot,'$.idea') AS idea FROM layered_runs
            WHERE id IN (SELECT max(id) FROM layered_runs GROUP BY symbol,variant)''')] if has_table(db, 'layered_runs') else []
        excluded = {tuple(r) for r in db.execute('SELECT symbol,buy_id,sell_id FROM excluded_combinations')} if has_table(db, 'excluded_combinations') else set()
    for r in spy + stocks + layered:
        r['summary'] = json.loads(r['summary'])
        if 'source' in r:
            r['source'] = json.loads(r['source'])
        if 'idea' in r:
            r['idea'] = json.loads(r['idea'])
    return spy, stocks, layered, excluded


def research_data():
    return research_summaries(db_version(store.HOME / 'research.sqlite3'))


def latest(idea_id):
    spy, _, _, excluded = research_data()
    run = next((r for r in spy if r['idea_id'] == idea_id), None)
    if run:
        run['summary'] = [s for s in run['summary'] if ('SPY', idea_id, s['sell_id']) not in excluded]
    return run


def previous_description(run_id):
    with readonly(store.HOME / 'research.sqlite3') as db:
        row = db.execute("SELECT json_extract(snapshot,'$.buy.description') FROM runs WHERE id=?", (run_id,)).fetchone()
    return row[0] if row else ''


def profit_counts(run):
    # win_rate was computed from integer winning counts by the research engine.
    return {s['sell_id']: s.get('profitable_trades', round(s['win_rate'] * s['trades']) if s.get('win_rate') is not None else 0)
            for s in run['summary']}


def ranking_rows(items, symbols):
    import equities
    from risk_metrics import display
    buys = {x['id']: x for x in items if x['kind'] == 'buy'}
    sells = [x for x in items if x['kind'] == 'sell']
    if not all(x['realize'] and store.ready(x) for x in sells):
        return []
    names = {s['id']: s['name'] for s in sells}
    code_hash = store.digest(equities.code_snapshot())
    hashes = {s: file_hash(file_version(equities.DATA_DIR / f'{s}_1min.csv')) for s in symbols}
    _, runs, _, excluded = research_data()
    output = []
    for r in runs:
        buy = buys.get(r['idea_id'])
        if r['symbol'] not in symbols or not buy or not buy['realize'] or not store.ready(buy):
            continue
        if r['signature'] != store.signature(buy, sells) or r['engine_hash'] != code_hash or r['source_hash'] != hashes[r['symbol']]:
            continue
        for s in r['summary']:
            if (r['symbol'], buy['id'], s['sell_id']) in excluded:
                continue
            output.append({'股票': r['symbol'], '买入想法': buy['name'], '卖出方法': names[s['sell_id']],
                '平均净收益率': s['mean_return'] * 100 if s['mean_return'] is not None else None,
                '胜率': s['win_rate'] * 100 if s['win_rate'] is not None else None,
                '盈利笔数': s.get('profitable_trades', round((s.get('win_rate') or 0) * s['trades'])),
                '笔数': s['trades'], **display(s),
                '状态': '缺少成交量（不适用）' if r['status'] == 'unsupported_data' else '预热不足' if r['status'] == 'insufficient_data' else '无信号' if s['trades'] == 0 else '已回测'})
    return output


def layered_rows():
    import equities
    import layered_research
    item = next((x for x in ideas() if (x.get('implementation') or {}).get('type') == 'rsi11_ladder'), None)
    if not item or not item['realize']:
        return []
    code_hash = store.digest(layered_research.snapshot())
    _, _, runs, _ = research_data()
    output = []
    for r in runs:
        if r['code_hash'] != code_hash or not r['variant'].startswith('fixed_'):
            continue
        if any(r['idea'].get(k) != item.get(k) for k in ('id', 'version', 'description', 'implementation')):
            continue
        source = store.ROOT / 'data' / json.loads((store.ROOT / 'data/source.json').read_text())['file'] if r['symbol'] == 'SPY' else equities.DATA_DIR / f"{r['symbol']}_1min.csv"
        if file_hash(file_version(source)) != r['source_hash']:
            continue
        s = r['summary']
        output.append({'标的': r['symbol'], '持有分钟': s['hold_minutes'], '卖出方法': f"持有{s['hold_minutes']}分钟",
            '笔数': s['trades'], '胜率': s['win_rate'] * 100 if s['win_rate'] is not None else None,
            '平均单张净收益率': s['mean_return'] * 100 if s['mean_return'] is not None else None,
            '账户净收益率': s['account_return'] * 100, '最终权益 ($)': s['final_equity'],
            '账户最大回撤': s['max_drawdown_return'] * 100, '最大回撤 ($)': s['max_drawdown_dollars'],
            '最大单张浮亏': s['max_adverse_return'] * 100 if s['max_adverse_return'] is not None else None,
            '资金不足跳过': s['skipped_cash']})
    return output


def decode_trade(row):
    return {**dict(row), 'payload': json.loads(row['payload'])}


def paper_recovery_status():
    path=database_path()
    if not path.exists():return None
    with readonly(path) as db:
        if not has_table(db,'sessions'):return None
        row=db.execute("SELECT id,status,heartbeat,json_extract(config,'$.execution_profile') AS profile FROM sessions ORDER BY created DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def paper_session():
    path = database_path()
    if not path.exists():
        return None
    with readonly(path) as db:
        row = db.execute('SELECT * FROM sessions ORDER BY created DESC LIMIT 1').fetchone() if has_table(db, 'sessions') else None
    if row:
        from paper_profile import unpack
        return {**dict(row), 'config': unpack(json.loads(row['config']))}
    return None


def paper_market_check():
    path=store.HOME/f'paper-market-check-{datetime.now(NY).date()}.json'
    try:
        result=json.loads(path.read_text())
        if not isinstance(result,dict) or result.get('readonly') is not True:return None
        if datetime.fromisoformat(result['checked_at']).tzinfo is None:return None
        return result
    except (OSError,ValueError,TypeError,KeyError):
        return None


def paper_broker_review(session):
    path=store.HOME/f'paper-exit-check-{datetime.now(NY).date()}.json'
    try:
        result=json.loads(path.read_text())
        if result.get('readonly') is not True or result.get('session_id')!=session['id']:return None
        if datetime.fromisoformat(result['checked_at'])<datetime.fromisoformat(session['heartbeat']):return None
        return result
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return None


def paper_dashboard():
    session = paper_session()
    if not session:
        return None, [], [], []
    with readonly(database_path()) as db:
        # All unresolved positions; completed order history belongs on the results page.
        trades = [decode_trade(r) for r in db.execute("SELECT * FROM trades WHERE session_id=? AND state NOT IN ('closed','cancelled','rejected') ORDER BY signal_time DESC", (session['id'],))]
        events = [dict(r) for r in db.execute('SELECT time,message FROM events WHERE session_id=? ORDER BY id DESC LIMIT 30', (session['id'],))]
        commands = [dict(r) for r in db.execute('SELECT id,kind,state,created,result FROM commands WHERE session_id=? ORDER BY created DESC LIMIT 10', (session['id'],))] if has_table(db, 'commands') else []
    return session, trades, events, commands


def paper_events(session_id):
    with readonly(database_path()) as db:
        return [dict(r) for r in db.execute('SELECT time,message FROM events WHERE session_id=? ORDER BY id DESC LIMIT 30',(session_id,))]


def paper_other_reviews(session_id):
    with readonly(database_path()) as db:
        return [dict(r) for r in db.execute("""
          SELECT id,symbol,state,json_extract(payload,'$.contract') AS contract,
                 json_extract(payload,'$.remaining_quantity') AS remaining,
                 json_extract(payload,'$.broker_position_at_check') AS broker_position,
                 json_extract(payload,'$.snapshot_time') AS checked_at
          FROM trades WHERE session_id!=? AND state NOT IN ('closed','cancelled','rejected')
          ORDER BY signal_time DESC LIMIT 20
        """,(session_id,))]


_PAPER_FILLS = """
WITH fill_values AS (
 SELECT t.id AS trade_id,t.symbol,t.state,
        json_extract(t.payload,'$.contract') AS contract,
        json_extract(t.payload,'$.reason') AS reason,
        json_extract(o.value,'$.role') AS role,
        json_extract(o.value,'$.type') AS order_type,
        json_extract(o.value,'$.reconciliation_purpose') AS reconciliation_purpose,
        json_extract(f.value,'$.execId') AS exec_id,
        json_extract(f.value,'$.time') AS time,
        json_extract(f.value,'$.shares') AS quantity,
        json_extract(f.value,'$.price') AS price,
        CASE WHEN json_type(f.value,'$.commission') IN ('integer','real')
                  AND abs(json_extract(f.value,'$.commission'))<1e10
             THEN json_extract(f.value,'$.commission') END AS commission
 FROM trades t,json_each(t.payload,'$.orders') o,json_each(o.value,'$.fills') f
 WHERE t.session_id=:sid
), fills AS (
 SELECT *,quantity*price*100 AS amount,
        coalesce(commission,quantity*:fee) AS fee,
        commission IS NULL AS fee_estimated
 FROM fill_values
)
"""


def paper_account_totals(session, now=None, ledger_path=None):
    """Aggregate this strategy's actual fills; never fetch trade documents into the page."""
    now=now or datetime.now(timezone.utc)
    c=session['config'];initial=c.get('initial_cash');fee=c.get('fee_estimate_per_side',1.)
    sql=_PAPER_FILLS+""", per_trade AS (
 SELECT trade_id,
        sum(CASE WHEN role='entry' THEN quantity ELSE 0 END) AS bought,
        sum(CASE WHEN role!='entry' THEN quantity ELSE 0 END) AS sold,
        sum(CASE WHEN role='entry' THEN amount ELSE 0 END) AS cost,
        sum(CASE WHEN role!='entry' THEN amount ELSE 0 END) AS proceeds,
        sum(CASE WHEN role='entry' THEN fee ELSE 0 END) AS buy_fee,
        sum(CASE WHEN role!='entry' THEN fee ELSE 0 END) AS sell_fee,
        sum(fee_estimated) AS estimates,count(*) AS fill_count
 FROM fills GROUP BY trade_id
), marks AS (
 SELECT p.*,bought-sold AS remaining,
        json_extract(t.payload,'$.bid') AS bid,
        (julianday(:now)-julianday(json_extract(t.payload,'$.quote_time')))*86400 AS quote_age
 FROM per_trade p JOIN trades t ON t.id=p.trade_id
)
 SELECT coalesce(sum(proceeds-cost-buy_fee-sell_fee),0) AS cash_change,
        coalesce(sum(proceeds-cost*sold/nullif(bought,0)-buy_fee*sold/nullif(bought,0)-sell_fee),0) AS realized_net,
        coalesce(sum(CASE WHEN remaining>0 AND bid>0 AND quote_age BETWEEN 0 AND 15
                          THEN remaining*bid*100 ELSE 0 END),0) AS market_value,
        coalesce(sum(CASE WHEN remaining>0 AND (bid IS NULL OR bid<=0 OR quote_age IS NULL OR quote_age<0 OR quote_age>15)
                          THEN 1 ELSE 0 END),0) AS missing_marks,
        coalesce(sum(CASE WHEN remaining<0 THEN 1 ELSE 0 END),0) AS invalid_positions,
        coalesce(sum(buy_fee+sell_fee),0) AS fees,
        coalesce(sum(estimates),0) AS estimated_fills,
        coalesce(sum(fill_count),0) AS fill_count
 FROM marks
 """
    with readonly(ledger_path or database_path()) as db:
        totals=dict(db.execute(sql,dict(sid=session['id'],fee=fee,now=now.isoformat())).fetchone())
    totals['initial_cash']=initial
    totals['cash']=initial+totals['cash_change'] if initial is not None else None
    if totals['missing_marks'] or totals['invalid_positions']:totals['market_value']=None
    if totals['invalid_positions']:totals['realized_net']=None
    totals['equity']=totals['cash']+totals['market_value'] if totals['cash'] is not None and totals['market_value'] is not None else None
    return totals


def paper_fill_page(session, page=1, limit=50, ledger_path=None):
    if type(page) is not int or page<1 or type(limit) is not int or not 1<=limit<=100:raise ValueError('无效成交页码或页大小')
    sql=_PAPER_FILLS+"""
 SELECT trade_id,symbol,contract,reason,role,order_type,reconciliation_purpose,exec_id,time,quantity,price,amount,fee,fee_estimated
 FROM fills ORDER BY julianday(time) DESC,exec_id DESC,trade_id DESC,role DESC LIMIT :limit OFFSET :offset
 """
    with readonly(ledger_path or database_path()) as db:
        return [dict(r) for r in db.execute(sql,dict(sid=session['id'],fee=session['config'].get('fee_estimate_per_side',1.),limit=limit,offset=(page-1)*limit))]


def day_bounds(day):
    start = datetime.combine(day, time.min, NY)
    end = datetime.combine(day + timedelta(days=1), time.min, NY)
    return start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat()


def paper_history(day):
    return broker_history(day, database_path())


def live_history(day):
    from live_profile import database_path as live_path
    return broker_history(day, live_path())


def broker_history(day, path):
    """Read one environment's ledger only; never initialize a missing database."""
    if not path.exists():
        return []
    start, end = day_bounds(day)
    with readonly(path) as db:
        if not has_table(db, 'trades'):
            return []
        # Broker signals retain their original offset (-04/-05); lexical UTC
        # comparisons would put records near midnight on the wrong trading day.
        return [decode_trade(r) for r in db.execute('SELECT * FROM trades WHERE julianday(signal_time)>=julianday(?) AND julianday(signal_time)<julianday(?) ORDER BY julianday(signal_time) DESC', (start, end))]


def local_accounts():
    # Inspect schema instead of importing Portfolio (which can initialize/write accounts).
    output = []
    for path in sorted(store.HOME.glob('*.sqlite3')):
        if path.name in ('research.sqlite3', 'paper.sqlite3'):
            continue
        try:
            with readonly(path) as db:
                if has_table(db, 'account') and has_table(db, 'events'):
                    output.append(path)
        except sqlite3.DatabaseError:
            continue
    return sorted(output, key=lambda p: (p.name != 'local-sim-hv20.sqlite3', p.name))


def local_snapshot(path):
    with readonly(path) as db:
        # Exclude the potentially large frozen strategy catalog at the SQL boundary.
        row = db.execute("SELECT json_remove(payload,'$.combos') FROM account WHERE id=1").fetchone()
        events = [decode_trade(r) for r in db.execute('SELECT time,kind,payload FROM events ORDER BY id DESC LIMIT 30')]
    return json.loads(row[0]) if row else None, events


def local_history(path, day, limit=100, offset=0):
    start, end = day_bounds(day)
    with readonly(path) as db:
        total = db.execute("SELECT count(*) FROM events WHERE kind='sell' AND time>=? AND time<?", (start, end)).fetchone()[0]
        summary = dict(db.execute("""SELECT count(*) AS closed,
            coalesce(sum(json_extract(payload,'$.profit')),0) AS net,
            coalesce(sum(json_extract(payload,'$.profit')>0),0) AS wins
            FROM events WHERE kind='sell' AND time>=? AND time<?""", (start, end)).fetchone())
        rows = [decode_trade(r) for r in db.execute("SELECT time,kind,payload FROM events WHERE kind='sell' AND time>=? AND time<? ORDER BY id DESC LIMIT ? OFFSET ?", (start, end, limit, offset))]
    return summary, rows, total


def live_sessions():
    from live_profile import database_path as live_path
    path=live_path()
    if not path.exists():return []
    with readonly(path) as db:
        if not has_table(db,'sessions'):return []
        return [dict(r) for r in db.execute('SELECT id,created,status FROM sessions ORDER BY created DESC LIMIT 50')]


def live_dashboard(sid=None):
    from live_profile import database_path as live_path
    path=live_path()
    if not path.exists():return None,[],[],[]
    with readonly(path) as db:
        if not has_table(db,'sessions'):return None,[],[],[]
        # UI needs settings and totals, not the embedded execution source/catalog.
        sql="SELECT id,created,heartbeat,status,desired,message,json_remove(config,'$.execution_code','$.combos','$.buy_catalog','$.sell_catalog') AS config FROM sessions "
        row=db.execute(sql+('WHERE id=?' if sid else 'ORDER BY created DESC LIMIT 1'),(sid,) if sid else ()).fetchone()
        if not row:return None,[],[],[]
        session={**dict(row),'config':json.loads(row['config'])};sid=session['id']
        trades=[decode_trade(r) for r in db.execute("SELECT * FROM trades WHERE session_id=? AND state NOT IN ('closed','cancelled','rejected') ORDER BY signal_time DESC",(sid,))]
        events=[dict(r) for r in db.execute('SELECT time,message FROM events WHERE session_id=? ORDER BY id DESC LIMIT 50',(sid,))]
        commands=[dict(r) for r in db.execute('SELECT kind,state,updated,result FROM commands WHERE session_id=? ORDER BY created DESC LIMIT 10',(sid,))] if has_table(db,'commands') else []
    return session,trades,events,commands
