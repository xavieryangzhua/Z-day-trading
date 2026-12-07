"""Durable manual SPX order intents and read-only UI snapshots."""
import json
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

import live_profile
import store

CLIENT_ID = 8463
OPEN_STATES = ('pending', 'sending', 'working', 'unknown')


def now():
    return datetime.now(timezone.utc).isoformat()


def database_path():
    return store.HOME / 'spx-manual.sqlite3'


def connect():
    db = sqlite3.connect(database_path(), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def initialize():
    database_path().parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS snapshot(id INTEGER PRIMARY KEY, updated TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS commands(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
            created TEXT NOT NULL, updated TEXT NOT NULL, state TEXT NOT NULL,
            result TEXT NOT NULL, broker TEXT NOT NULL DEFAULT '{}');
        ''')


def read():
    if not database_path().exists():
        return {}, []
    with sqlite3.connect(database_path().as_uri()+'?mode=ro', uri=True, timeout=3) as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT updated,payload FROM snapshot WHERE id=1').fetchone()
        snapshot = {**json.loads(row['payload']), 'updated': row['updated']} if row else {}
        rows = db.execute("SELECT * FROM commands WHERE kind!='watch' ORDER BY created DESC LIMIT 50").fetchall()
        commands = [{**dict(row), 'payload': json.loads(row['payload']), 'broker': json.loads(row['broker'])} for row in rows]
    return snapshot, commands


def fresh(snapshot):
    try:
        age = (datetime.now(timezone.utc)-datetime.fromisoformat(snapshot['updated'])).total_seconds()
        return snapshot.get('connected', False) and 0 <= age <= 10
    except (KeyError, ValueError):
        return False


def publish(payload):
    with connect() as db:
        db.execute('INSERT OR REPLACE INTO snapshot VALUES(1,?,?)', (now(), json.dumps(payload, allow_nan=False)))


def enqueue(kind, payload, command_id=None):
    if kind not in ('watch', 'order', 'cancel'):
        raise ValueError('未知手动操作。')
    command_id = command_id or uuid.uuid4().hex
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT id FROM commands WHERE id=?', (command_id,)).fetchone()
        if old:
            return command_id
        row = db.execute('SELECT updated,payload FROM snapshot WHERE id=1').fetchone()
        snapshot = {**json.loads(row['payload']), 'updated':row['updated']} if row else {}
        if not fresh(snapshot):
            raise ValueError('手动交易连接未就绪，请先连接或重新核对。')
        if (payload.get('account'), payload.get('port')) != (snapshot['account'], snapshot['port']):
            raise ValueError('订单账户或端口与当前连接不符。')
        if kind == 'order':
            if payload.get('parent_command') or payload.get('role'):
                raise ValueError('附属单只能与买入主单一起生成。')
            from spx_bracket import validate_exits, VERSION
            validate_exits(payload)
            if payload.get('exits') and snapshot.get('bracket_version',0)<VERSION:
                raise ValueError('当前手动后台不支持关联单，请更新连接后重新预览。')
            if payload.get('action')=='BUY' and payload.get('funding_mode','usd_cash')!=snapshot.get('funding_mode','usd_cash'):
                raise ValueError('资金口径已改变，请重新预览订单。')
            for other in db.execute("SELECT payload FROM commands WHERE kind='order' AND state IN ('pending','sending','working','unknown')"):
                previous = json.loads(other['payload'])
                if previous['account'] == payload['account'] and previous['con_id'] == payload['con_id']:
                    raise ValueError('该合约已有待处理或未确认订单，请先核对成交或撤单。')
        if kind == 'watch':
            db.execute("UPDATE commands SET state='done' WHERE kind='watch' AND state='pending'")
        db.execute('INSERT INTO commands(id,kind,payload,created,updated,state,result) VALUES(?,?,?,?,?,?,?)',
                   (command_id,kind,json.dumps(payload),now(),now(),'pending','等待后台处理'))
    return command_id


def pending():
    with connect() as db:
        return [{**dict(row), 'payload':json.loads(row['payload'])} for row in
                db.execute("SELECT * FROM commands WHERE state='pending' ORDER BY created")]


def finish(command_id, state, result, broker=None):
    with connect() as db:
        if broker is None:
            db.execute('UPDATE commands SET state=?,result=?,updated=? WHERE id=?', (state,result,now(),command_id))
        else:
            db.execute('UPDATE commands SET state=?,result=?,updated=?,broker=? WHERE id=?',
                       (state,result,now(),json.dumps(broker),command_id))


def prepare_bracket(command_id, legs):
    """Durably reserve ALL legs before any one of them can reach IBKR."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT state FROM commands WHERE id=?',(command_id,)).fetchone()
        if row is None or row['state']!='pending':
            raise ValueError('关联单已处理，禁止重复发送。')
        for cid,payload,order in legs:
            broker=json.dumps(dict(order_id=order.orderId,status='AwaitingSubmission'))
            if cid==command_id:
                db.execute("UPDATE commands SET state='sending',result=?,updated=?,broker=? WHERE id=?",
                           ('关联单已记录，等待券商回报。',now(),broker,cid))
            else:
                db.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)',
                           (cid,'order',json.dumps(payload),now(),now(),'sending','等待关联单发送。',broker))


def unresolved():
    with connect() as db:
        return [{**dict(row), 'payload':json.loads(row['payload']), 'broker':json.loads(row['broker'])}
                for row in db.execute("SELECT * FROM commands WHERE kind='order' AND state IN ('sending','working','unknown')")]


def tracked_orders():
    cutoff = (datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
    with connect() as db:
        return [{**dict(row), 'payload':json.loads(row['payload']), 'broker':json.loads(row['broker'])}
                for row in db.execute("""SELECT * FROM commands WHERE kind='order'
                    AND (state IN ('sending','working','unknown') OR
                         (created>=? AND state IN ('filled','cancelled','rejected')))""", (cutoff,))]


def start(port, account):
    live_profile.endpoint(port, account)
    initialize()
    snapshot, _ = read()
    if fresh(snapshot):
        if (snapshot['port'],snapshot['account']) != (port,account):
            raise ValueError('手动后台已连接其他账户，请先在原连接核对挂单。')
        return
    with (store.HOME/'spx-manual.log').open('a') as log:
        subprocess.Popen([sys.executable, '-u', str(Path(__file__).with_name('spx_manual_worker.py')),
                          str(port), account], cwd=store.ROOT, stdout=log, stderr=log, start_new_session=True)
