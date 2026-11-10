"""Isolated SQLite execution ledger; caller supplies validator and path.

No broker calls and no database creation during read-only page rendering.
"""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
import store
import paper_store


class SessionStore:
    store = store
    candidates = staticmethod(paper_store.candidates)
    effective_stop = staticmethod(paper_store.effective_stop)
    profit_text = staticmethod(paper_store.profit_text)

    def __init__(self, path, validator):
        self.path = path
        self.validate = validator

    def connect(self):
        db = sqlite3.connect(self.path(), timeout=20)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        return db

    def initialize(self):
        self.path().parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS sessions(
              id TEXT PRIMARY KEY, created TEXT, heartbeat TEXT, status TEXT, desired TEXT,
              config TEXT, message TEXT);
            CREATE TABLE IF NOT EXISTS trades(
              id TEXT PRIMARY KEY, session_id TEXT, symbol TEXT, signal_time TEXT,
              combo_id TEXT, state TEXT, payload TEXT,
              UNIQUE(session_id,symbol,signal_time));
            CREATE TABLE IF NOT EXISTS events(
              id INTEGER PRIMARY KEY, session_id TEXT, time TEXT, message TEXT);
            CREATE INDEX IF NOT EXISTS events_session_id ON events(session_id,id);
            CREATE INDEX IF NOT EXISTS trades_session_state ON trades(session_id,state);''')

    def new_session(self,config):
        self.validate(config);self.initialize()
        from paper_profile import pack
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            pending=db.execute("SELECT id FROM sessions WHERE status NOT IN ('stopped','failed')").fetchone()
            unresolved=db.execute("SELECT id FROM trades WHERE state NOT IN ('closed','cancelled','rejected')").fetchone()
            if pending or unresolved:raise ValueError('已有运行中或待核对的实盘会话；请先停止并核对持仓。')
            sid=uuid.uuid4().hex[:16]
            db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?)',(sid,datetime.now(timezone.utc).isoformat(),datetime.now(timezone.utc).isoformat(),'starting','run',json.dumps(pack(config),ensure_ascii=False),'正在连接Live'))
        return sid

    def session(self,sid=None):
        self.initialize()
        with self.connect() as db:
            r=db.execute('SELECT * FROM sessions WHERE id=?',(sid,)).fetchone() if sid else db.execute('SELECT * FROM sessions ORDER BY created DESC LIMIT 1').fetchone()
        if r:
            from paper_profile import unpack
            d=dict(r);d['config']=unpack(json.loads(d['config']));return d

    def desired(self,sid):
        with self.connect() as db:
            row=db.execute('SELECT desired FROM sessions WHERE id=?',(sid,)).fetchone()
        if not row:raise ValueError('Live会话不存在。')
        return row['desired']

    def status(self,sid,state,message):
        with self.connect() as db:db.execute('UPDATE sessions SET heartbeat=?,status=?,message=? WHERE id=?',(datetime.now(timezone.utc).isoformat(),state,message,sid))

    def control(self,sid,desired):
        if desired not in ('stop','flatten'):raise ValueError('Invalid control')
        with self.connect() as db:db.execute('UPDATE sessions SET desired=? WHERE id=?',(desired,sid))

    def event(self,sid,message):
        with self.connect() as db:db.execute('INSERT INTO events(session_id,time,message) VALUES(?,?,?)',(sid,datetime.now(timezone.utc).isoformat(),str(message)))

    def reserve(self,sid,symbol,stamp,combo):
        tid=uuid.uuid4().hex[:16]
        with self.connect() as db:
            db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)',(tid,sid,symbol,stamp,combo['id'],'reserved',json.dumps({'combo':combo},ensure_ascii=False)))
        return tid

    def save_trade(self,tid,state,payload):
        with self.connect() as db:db.execute('UPDATE trades SET state=?,payload=? WHERE id=?',(state,json.dumps(payload,ensure_ascii=False),tid))

    def dashboard(self):
        s=self.session()
        if not s:return None,[],[]
        with self.connect() as db:
            trades=[{**dict(r),'payload':json.loads(r['payload'])} for r in db.execute('SELECT * FROM trades WHERE session_id=? ORDER BY signal_time DESC',(s['id'],))]
            events=[dict(r) for r in db.execute('SELECT time,message FROM events WHERE session_id=? ORDER BY id DESC LIMIT 30',(s['id'],))]
        return s,trades,events

    def command_table(self,db):
        db.execute('''CREATE TABLE IF NOT EXISTS commands(
          id TEXT PRIMARY KEY, session_id TEXT, kind TEXT, payload TEXT,
          state TEXT, created TEXT, updated TEXT, result TEXT)''')

    def enqueue(self,sid,kind,payload):
        if kind not in ('buy','close','set_risk'):raise ValueError('不支持的网页操作')
        with self.connect() as db:
            self.command_table(db);db.commit();db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM sessions WHERE id=?',(sid,)).fetchone()
            if not row or row['status'] not in (('running','stopping') if kind!='buy' else ('running',)) or (datetime.now(timezone.utc)-datetime.fromisoformat(row['heartbeat'])).total_seconds()>90:
                raise ValueError('Live进程未连接或心跳过期，不能下单')
            config=json.loads(row['config']);symbol=payload.get('symbol')
            if symbol not in config['symbols']:raise ValueError('标的不在当前会话中')
            if kind=='buy':
                if row['desired']!='run':raise ValueError('会话已停止新增')
                if payload.get('combo_id') not in {c['id'] for c in config['combos'] if c['symbol']==symbol}:raise ValueError('请选择有效买卖组合')
                multiple=(symbol=='SPX' and config.get('execution_profile')=='local_script_v1'
                          and config.get('allow_spx_multiple_entries',False))
                if not multiple and db.execute("SELECT 1 FROM trades WHERE session_id=? AND symbol=? AND state NOT IN ('closed','cancelled','rejected')",(sid,symbol)).fetchone():raise ValueError('已有持仓或挂单，不重复买入')
                if multiple:
                    minute=datetime.now(timezone.utc).replace(second=0,microsecond=0)
                    stamps=db.execute('SELECT signal_time FROM trades WHERE session_id=? AND symbol=?',(sid,symbol))
                    if any(datetime.fromisoformat(r['signal_time']).astimezone(timezone.utc).replace(second=0,microsecond=0)==minute for r in stamps):
                        raise ValueError('本分钟已经有SPX交易记录，每分钟最多一笔')
            else:
                trade=db.execute('SELECT state FROM trades WHERE id=? AND session_id=? AND symbol=?',(payload.get('trade_id'),sid,symbol)).fetchone()
                if not trade or trade['state'] not in ('open','exit_pending'):raise ValueError('没有可主动平仓的本会话持仓')
                if kind=='set_risk':
                    from paper_profile import is_profile
                    from paper_logic import validate_risk_update
                    if not is_profile(config) or config.get('web_controls',0)<4:raise ValueError('此会话不支持临时风控，请在平仓后启动新版本会话')
                    if trade['state']!='open' or row['desired']=='flatten':raise ValueError('该笔正在退出，不能修改风控')
                    validate_risk_update(payload.get('risk'))
                elif payload.get('intent','close') not in ('close','take_profit','stop_loss'):raise ValueError('未知平仓操作')
            for r in db.execute("SELECT kind,payload FROM commands WHERE session_id=? AND state IN ('pending','processing')",(sid,)):
                previous=json.loads(r['payload'])
                same_target=(previous.get('symbol')==symbol if kind=='buy'
                             else previous.get('trade_id')==payload.get('trade_id'))
                if (r['kind']==kind or kind=='set_risk' and r['kind']=='close') and same_target:
                    raise ValueError('该标的或该笔交易已有操作在处理中，请勿重复点击')
            cid=uuid.uuid4().hex[:16]
            db.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)',(cid,sid,kind,json.dumps(payload),'pending',datetime.now(timezone.utc).isoformat(),datetime.now(timezone.utc).isoformat(),'等待后台处理'))
        return cid

    def claim_commands(self,sid):
        with self.connect() as db:
            self.command_table(db);db.commit();db.execute('BEGIN IMMEDIATE')
            rows=db.execute("SELECT * FROM commands WHERE session_id=? AND state='pending' ORDER BY created",(sid,)).fetchall()
            for r in rows:db.execute("UPDATE commands SET state='processing',updated=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),r['id']))
        return [{**dict(r),'payload':json.loads(r['payload'])} for r in rows]

    def finish_command(self,cid,state,result):
        with self.connect() as db:db.execute('UPDATE commands SET state=?,updated=?,result=? WHERE id=?',(state,datetime.now(timezone.utc).isoformat(),result,cid))

    def commands(self,sid):
        with self.connect() as db:
            self.command_table(db)
            return [dict(r) for r in db.execute('SELECT id,kind,state,created,result FROM commands WHERE session_id=? ORDER BY created DESC LIMIT 10',(sid,))]

    def history(self):
        """All sessions in this isolated ledger; never mix with synthetic simulation or research."""
        self.initialize()
        with self.connect() as db:
            return [{**dict(r),'payload':json.loads(r['payload'])} for r in db.execute(
                'SELECT * FROM trades ORDER BY signal_time DESC')]
