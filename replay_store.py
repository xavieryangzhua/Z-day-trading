"""Separate, append-only historical replay jobs; never touches live/Paper accounts."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
import zipfile

import store


def now():
    return datetime.now(timezone.utc).isoformat()


def path():
    return store.HOME / 'replays.sqlite3'


@contextmanager
def connect(write=False):
    if write:
        store.HOME.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path(), timeout=5)
        db.execute('PRAGMA journal_mode=WAL')
    else:
        db = sqlite3.connect(path().resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
        db.execute('PRAGMA query_only=ON')
    db.row_factory = sqlite3.Row
    try:
        yield db
        if write:
            db.commit()
    except Exception:
        if write:
            db.rollback()
        raise
    finally:
        db.close()


def initialize(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY,created TEXT,updated TEXT,status TEXT,config TEXT,
        snapshot TEXT,progress TEXT,error TEXT,summary TEXT,cancel_requested INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY,job_id TEXT,time TEXT,kind TEXT,symbol TEXT,combo_id TEXT,payload TEXT);
        CREATE INDEX IF NOT EXISTS replay_event_lookup ON events(job_id,id);
        CREATE TABLE IF NOT EXISTS trades(
        id INTEGER PRIMARY KEY,job_id TEXT,day TEXT,combo_id TEXT,payload TEXT);
        CREATE INDEX IF NOT EXISTS replay_trade_lookup ON trades(job_id,day,id);
        CREATE TABLE IF NOT EXISTS days(
        job_id TEXT,day TEXT,payload TEXT,PRIMARY KEY(job_id,day));''')


def create(config, code_hash):
    with connect(True) as db:
        initialize(db)
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone():
            raise ValueError('已有历史回放任务，请等它结束或取消后再运行。')
        job_id = uuid.uuid4().hex[:16]
        db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,0)',
                   (job_id, now(), now(), 'queued', json.dumps(config, ensure_ascii=False),
                    json.dumps({'code_hash': code_hash}), '等待后台加载', '', '{}'))
    return job_id


def update(job_id, **fields):
    allowed = {'status', 'snapshot', 'progress', 'error', 'summary', 'cancel_requested'}
    if not fields or not set(fields) <= allowed:
        raise ValueError('Invalid replay update')
    values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in fields.items()}
    values['updated'] = now()
    with connect(True) as db:
        db.execute('UPDATE jobs SET ' + ','.join(k+'=?' for k in values) + ' WHERE id=?', (*values.values(), job_id))


def job(job_id, details=False):
    if not path().exists():
        return None
    with connect() as db:
        columns = '*' if details else 'id,created,updated,status,config,progress,error,summary,cancel_requested'
        r = db.execute(f'SELECT {columns} FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not r:
        return None
    result = dict(r)
    for k in ('config', 'snapshot', 'summary'):
        if k in result:
            result[k] = json.loads(result[k])
    return result


def jobs():
    if not path().exists():
        return []
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT id,created,updated,status,progress,error,json_extract(config,'$.label') AS label FROM jobs ORDER BY created DESC LIMIT 100")]


def cancel(job_id):
    with connect(True) as db:
        db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND status IN ('queued','running')", (job_id,))


def cancelled(job_id):
    with connect() as db:
        r = db.execute('SELECT cancel_requested FROM jobs WHERE id=?', (job_id,)).fetchone()
    return bool(r and r[0])


def append(job_id, events, trades=(), daily=None):
    with connect(True) as db:
        db.executemany('INSERT INTO events(job_id,time,kind,symbol,combo_id,payload) VALUES(?,?,?,?,?,?)',
                      [(job_id, e['time'], e['kind'], e.get('symbol'), e.get('combo_id'), json.dumps(e, ensure_ascii=False)) for e in events])
        db.executemany('INSERT INTO trades(job_id,day,combo_id,payload) VALUES(?,?,?,?)',
                      [(job_id, t['day'], t['combo_id'], json.dumps(t, ensure_ascii=False)) for t in trades])
        if daily:
            db.execute('INSERT INTO days VALUES(?,?,?)', (job_id, daily['day'], json.dumps(daily, ensure_ascii=False)))


def daily_rows(job_id):
    with connect() as db:
        return [json.loads(r[0]) for r in db.execute('SELECT payload FROM days WHERE job_id=? ORDER BY day', (job_id,))]


def rows(job_id, table, page=1, day=None, size=100, symbol=None):
    if table not in ('events', 'trades') or page < 1 or not 1 <= size <= 200:
        raise ValueError('Invalid replay page')
    clause = 'job_id=?'; args = [job_id]
    if day:
        clause += " AND " + ('day=?' if table == 'trades' else 'substr(time,1,10)=?')
        args.append(day)
    if symbol:
        clause += " AND " + ("json_extract(payload,'$.symbol')=?" if table == 'trades' else 'symbol=?')
        args.append(symbol)
    with connect() as db:
        total = db.execute(f'SELECT count(*) FROM {table} WHERE {clause}', args).fetchone()[0]
        records = db.execute(f'SELECT payload FROM {table} WHERE {clause} ORDER BY id LIMIT ? OFFSET ?', (*args, size, (page-1)*size))
        return [json.loads(r[0]) for r in records], total


def combo_totals(job_id, day=None, symbol=None):
    clause = 'job_id=?'; args = [job_id]
    if day:
        clause += ' AND day=?'; args.append(day)
    if symbol:
        clause += " AND json_extract(payload,'$.symbol')=?"; args.append(symbol)
    with connect() as db:
        return [dict(r) for r in db.execute(f'''SELECT combo_id,count(*) AS trades,
            max(json_extract(payload,'$.symbol')) AS symbol,
            max(json_extract(payload,'$.buy_name')) AS buy_name,
            max(json_extract(payload,'$.sell_name')) AS sell_name,
            sum(json_extract(payload,'$.net_profit')) AS net_profit,
            sum(json_extract(payload,'$.net_profit')>0) AS wins,
            sum(json_extract(payload,'$.quantity')) AS contracts
            FROM trades WHERE {clause} GROUP BY combo_id ORDER BY net_profit DESC''', args)]


def symbol_totals(job_id, day=None):
    """Aggregate closed trades in SQLite; include selected symbols with no fills.

    net_profit already includes round-trip fees. Fees are informational, never
    deducted a second time. Partial runs exclude still-open positions.
    """
    record = job(job_id)
    if not record:
        return []
    clause = 'job_id=?'; args = [job_id]
    if day:
        clause += ' AND day=?'; args.append(day)
    with connect() as db:
        rows = db.execute(f'''WITH closed AS (
            SELECT json_extract(payload,'$.symbol') AS symbol,
                   json_extract(payload,'$.net_profit') AS pnl,
                   json_extract(payload,'$.quantity') AS quantity,
                   coalesce(json_extract(payload,'$.fee'),0) AS fee
            FROM trades WHERE {clause})
            SELECT symbol,count(*) AS trades,sum(pnl) AS net_profit,
                   sum(CASE WHEN pnl>0 THEN pnl ELSE 0 END) AS profit_total,
                   sum(CASE WHEN pnl<0 THEN pnl ELSE 0 END) AS loss_total,
                   sum(pnl>0) AS wins,sum(pnl<0) AS losses,sum(pnl=0) AS flat,
                   sum(quantity) AS contracts,sum(fee) AS fees
            FROM closed GROUP BY symbol''', args).fetchall()
    totals = {r['symbol']: dict(r) for r in rows}
    for symbol in record['config']['symbols']:
        totals.setdefault(symbol, dict(symbol=symbol, trades=0, net_profit=0., profit_total=0.,
            loss_total=0., wins=0, losses=0, flat=0, contracts=0, fees=0.))
    for row in totals.values():
        row['win_rate_pct'] = row['wins']/row['trades']*100 if row['trades'] else None
    return sorted(totals.values(), key=lambda r: (r['net_profit'], r['symbol']))


def export_zip(job_id):
    """Explicit user export only; stream full logs into a compressed file."""
    record = job(job_id, details=True)
    if not record or record['status'] in ('queued', 'running'):
        raise ValueError('请等待任务完成后导出。')
    folder = store.HOME / 'replay-exports'; folder.mkdir(exist_ok=True)
    target = folder / f'{job_id}.zip'
    temporary = target.with_suffix('.tmp')
    with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('run.json', json.dumps(record, ensure_ascii=False, indent=2))
        z.writestr('daily.json', json.dumps(daily_rows(job_id), ensure_ascii=False, indent=2))
        z.writestr('combinations.json', json.dumps(combo_totals(job_id), ensure_ascii=False, indent=2))
        z.writestr('symbols.json', json.dumps(symbol_totals(job_id), ensure_ascii=False, indent=2))
        z.writestr('symbols_by_day.json', json.dumps(
            {d: symbol_totals(job_id, d) for d in record['config']['dates']}, ensure_ascii=False, indent=2))
        with connect() as db:
            for table in ('events', 'trades'):
                with z.open(table+'.jsonl', 'w') as out:
                    for r in db.execute(f'SELECT payload FROM {table} WHERE job_id=? ORDER BY id', (job_id,)):
                        out.write((r[0]+'\n').encode('utf-8'))
    temporary.replace(target)
    return target
