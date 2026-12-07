"""Persistent Paper-only plans, orders, fills and controls (separate from research)."""
import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
import store
from paper_paths import database_path
import equities
import engine

SYMBOLS = ('SPY','QQQ','SPX',*equities.SYMBOLS)


def now():
    return datetime.now(timezone.utc).isoformat()


def connect():
    db=sqlite3.connect(database_path(),timeout=20)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    return db


def initialize():
    store.HOME.mkdir(parents=True,exist_ok=True)
    with connect() as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS sessions(
          id TEXT PRIMARY KEY, created TEXT, heartbeat TEXT, status TEXT, desired TEXT,
          config TEXT, message TEXT);
        CREATE TABLE IF NOT EXISTS trades(
          id TEXT PRIMARY KEY, session_id TEXT, symbol TEXT, signal_time TEXT,
          combo_id TEXT, state TEXT, payload TEXT,
          UNIQUE(session_id,symbol,signal_time));
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY, session_id TEXT, time TEXT, message TEXT);''')


def candidates(profile=None):
    if profile == 'local_script_v1':
        import replay_data
        return replay_data.candidates(replay_data.SYMBOLS)
    items=store.ideas();buys={i['id']:i for i in items if i['kind']=='buy'}
    sells=[i for i in items if i['kind']=='sell'];sellmap={s['id']:s for s in sells}
    if any(not i['realize'] or not store.ready(i) for i in items):return []
    with store.connect() as db:
        spy=db.execute('SELECT r.id,r.created_at,r.idea_id,r.signature,r.engine_hash,r.source,r.summary FROM runs r JOIN (SELECT idea_id,max(id) id FROM runs GROUP BY idea_id) x ON r.id=x.id').fetchall()
        stocks=db.execute('SELECT id,created_at,symbol,idea_id,signature,engine_hash,source_hash,status,summary,source FROM stock_runs r WHERE id=(SELECT max(id) FROM stock_runs t WHERE t.symbol=r.symbol AND t.idea_id=r.idea_id)').fetchall()
    import hashlib
    metadata=json.loads((store.ROOT/'data/source.json').read_text())
    spyhash=hashlib.sha256((store.ROOT/'data'/metadata['file']).read_bytes()).hexdigest()
    spycode=store.digest(engine.code_snapshot())
    stockcode=store.digest(equities.code_snapshot())
    hashes={s:hashlib.sha256((equities.DATA_DIR/f'{s}_1min.csv').read_bytes()).hexdigest() for s in SYMBOLS if s!='SPY'}
    output=[]
    for symbol,rows in [('SPY',spy),('stocks',stocks)]:
        for r in rows:
            sym='SPY' if symbol=='SPY' else r['symbol']
            if sym not in SYMBOLS:continue
            buy=buys.get(r['idea_id'])
            if not buy or r['signature']!=store.signature(buy,sells):continue
            if symbol=='SPY':
                if r['engine_hash']!=spycode or json.loads(r['source'])['actual_sha256']!=spyhash:continue
            elif r['engine_hash']!=stockcode or r['source_hash']!=hashes[sym] or r['status']!='complete':continue
            removed=store.excluded(sym,buy['id'])
            for summary in json.loads(r['summary']):
                if summary['sell_id'] in removed:continue
                if summary['mean_return'] is None or summary['mean_return']<=.10:continue
                sell=sellmap[summary['sell_id']]
                output.append({'id':f"{sym}:{buy['id']}:{sell['id']}", 'symbol':sym,
                               'buy':buy,'sell':sell,'mean_return':summary['mean_return'],
                               'win_rate':summary['win_rate'],'trades':summary['trades'],
                               'signature':r['signature'],
                               'historical_stop_loss':summary.get('max_adverse_price_return'),
                               'risk_source':dict(run_id=r['id'],created_at=r['created_at'],engine_hash=r['engine_hash'],signature=r['signature'],symbol=sym,data_end=json.loads(r['source']).get('end'))})
    return sorted(output,key=lambda c:(-c['mean_return'],c['id']))


def effective_stop(config, combo):
    mode=config.get('stop_loss_mode','fixed')
    if mode=='fixed':return config.get('stop_loss')
    if mode!='historical':raise ValueError('未知止损模式')
    value=combo.get('historical_stop_loss')
    if not isinstance(value,(int,float)) or not math.isfinite(value) or not 1e-12<value<1:
        raise ValueError('该组合没有可用历史报价浮亏阈值（必须大于0且小于100%），未执行买入')
    source=combo.get('risk_source',{})
    try:stamp=datetime.fromisoformat(source['created_at'])
    except (KeyError,ValueError,TypeError):raise ValueError('历史止损缺少回测来源时间')
    if stamp.tzinfo is None or stamp>datetime.now(timezone.utc):raise ValueError('历史回测时间无效或晚于当前时间')
    try:end=datetime.fromisoformat(source['data_end'])
    except (KeyError,ValueError,TypeError):raise ValueError('历史止损缺少行情截止时间')
    if end.tzinfo is None or end>stamp:raise ValueError('行情截止时间无效或晚于回测完成时间')
    if not source.get('run_id') or source.get('signature')!=combo.get('signature'):
        raise ValueError('历史止损来源与组合版本不一致')
    return float(value)


def validate(config):
    if config.get('environment','paper')!='paper':raise ValueError('Paper账本拒绝Live配置。')
    from paper_profile import is_profile,validate as validate_profile
    if is_profile(config):validate_profile(config)
    if config.get('quantity')!=1:raise ValueError('本次授权仅每次1张。')
    if config.get('port')!=4002:raise ValueError('仅允许本机4002 Paper端口。')
    if (config.get('expiry')!='0DTE' and not (is_profile(config) and config.get('expiry')=='RANGE')) or config.get('strike') not in ('ATM','OTM_BUDGET'):raise ValueError('仅当日到期、最接近平值Call。')
    if not config.get('symbols') or not set(config['symbols'])<=set(SYMBOLS):raise ValueError('请选择标的。')
    if config.get('entry_type') not in ('LMT','MKT') or config.get('exit_type') not in ('LMT','MKT'):raise ValueError('不支持的订单类型。')
    if config.get('tif') not in ('DAY','IOC'):raise ValueError('只允许DAY/IOC订单。')
    for key in ('entry_offset','exit_offset'):
        if not 0<=config.get(key,-1)<=1:raise ValueError('价格偏移必须为0至1美元。')
    for key in ('take_profit','stop_loss'):
        value=config.get(key)
        if value is not None and not 0<value<10:raise ValueError('止盈/止损比例无效。')
    if config.get('stop_loss') is not None and config['stop_loss']>=1:raise ValueError('止损必须小于100%。')
    if config.get('strike')=='OTM_BUDGET':
        if config.get('symbols')!=['SPX'] or config.get('entry_type')!='LMT' or config.get('entry_offset')!=0:raise ValueError('价外预算模式只允许SPX及零偏移限价买单')
        if not 0<config.get('min_premium',0)<=config.get('target_premium',0)<=config.get('max_premium',0)<=400:raise ValueError('每张预算范围无效或超过400美元')
    if not config.get('combos'):raise ValueError('没有符合筛选条件的组合。')
    if config.get('stop_loss_mode','fixed') not in ('fixed','historical'):raise ValueError('未知止损模式')
    if config.get('stop_loss_mode')=='historical':
        for combo in config['combos']:effective_stop(config,combo)


def new_session(config):
    initialize();validate(config)
    from paper_profile import pack
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        pending=db.execute("SELECT id FROM sessions WHERE status NOT IN ('stopped','failed')").fetchone()
        unresolved=db.execute("SELECT id FROM trades WHERE state NOT IN ('closed','cancelled','rejected')").fetchone()
        if pending or unresolved:raise ValueError('已有运行中或待核对的模拟会话；请先停止并核对持仓。')
        sid=uuid.uuid4().hex[:16]
        db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?)',(sid,now(),now(),'starting','run',json.dumps(pack(config),ensure_ascii=False),'正在连接Paper'))
    return sid


def session(sid=None):
    initialize()
    with connect() as db:
        r=db.execute('SELECT * FROM sessions WHERE id=?',(sid,)).fetchone() if sid else db.execute('SELECT * FROM sessions ORDER BY created DESC LIMIT 1').fetchone()
    if r:
        from paper_profile import unpack
        d=dict(r);d['config']=unpack(json.loads(d['config']));return d


def desired(sid):
    with connect() as db:
        row=db.execute('SELECT desired FROM sessions WHERE id=?',(sid,)).fetchone()
    if not row:raise ValueError('Paper会话不存在。')
    return row['desired']


def status(sid,state,message):
    with connect() as db:db.execute('UPDATE sessions SET heartbeat=?,status=?,message=? WHERE id=?',(now(),state,message,sid))


def control(sid,desired):
    if desired not in ('stop','flatten'):raise ValueError('Invalid control')
    with connect() as db:db.execute('UPDATE sessions SET desired=? WHERE id=?',(desired,sid))


def event(sid,message):
    with connect() as db:db.execute('INSERT INTO events(session_id,time,message) VALUES(?,?,?)',(sid,now(),str(message)))


def reserve(sid,symbol,stamp,combo):
    tid=uuid.uuid4().hex[:16]
    with connect() as db:
        db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)',(tid,sid,symbol,stamp,combo['id'],'reserved',json.dumps({'combo':combo},ensure_ascii=False)))
    return tid


def save_trade(tid,state,payload):
    with connect() as db:db.execute('UPDATE trades SET state=?,payload=? WHERE id=?',(state,json.dumps(payload,ensure_ascii=False),tid))


def reconcile_cancelled_roundtrip(tid,report):
    """Book matched IB receipts for a cancelled order and a user-confirmed manual exit.

    No broker calls, orders, adoption or balance resets. Preserve the old row and receipts.
    """
    import re
    from datetime import timedelta
    from paper_logic import position_pnl
    checked=datetime.fromisoformat(report['checked_at'])
    if checked.tzinfo is None or not timedelta(0)<=datetime.now(timezone.utc)-checked<=timedelta(minutes=2):
        raise ValueError('需要两分钟内的只读券商核账快照')
    executions=report.get('executions',[])
    if report.get('readonly') is not True or not report.get('account','').startswith('DU') or report.get('position')!=0 or not executions:
        raise ValueError('仅核对已确认Paper空仓的完整买卖回报')
    for e in executions:
        if (not isinstance(e.get('execId'),str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}',e['execId']) or
            type(e.get('shares')) not in (int,float) or not math.isfinite(e['shares']) or e['shares']<=0 or int(e['shares'])!=e['shares'] or
            type(e.get('price')) not in (int,float) or not math.isfinite(e['price']) or e['price']<=0 or
            datetime.fromisoformat(e['time']).tzinfo is None):raise ValueError('成交回报格式无效')
    ids=[e['execId'] for e in executions]
    if len(set(ids))!=len(ids):raise ValueError('成交回报重复')
    buys=[e for e in executions if e['side']=='BOT'];sales=[e for e in executions if e['side']=='SLD']
    if (len(buys)+len(sales)!=len(executions) or not buys or not sales or
        any(e['clientId']!=207 or e['orderRef']!=f'zday:{tid}:entry' for e in buys) or
        any(e['clientId']!=0 or e['orderRef'] for e in sales) or
        sum(e['shares'] for e in buys)!=sum(e['shares'] for e in sales) or
        min(datetime.fromisoformat(e['time']) for e in sales)<max(datetime.fromisoformat(e['time']) for e in buys)):
        raise ValueError('买入归属、人工卖出或平仓张数不匹配，不能自动补账')
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM sessions WHERE status IN ('starting','running','stopping')").fetchone():raise ValueError('仍有活动策略，不能离线核账')
        row=db.execute('SELECT * FROM trades WHERE id=?',(tid,)).fetchone()
        if not row:raise ValueError('原始交易不存在')
        p=json.loads(row['payload'])
        if row['state']=='closed' and sorted(p.get('reconciled_exec_ids',[]))==sorted(ids):return False
        entry=next((o for o in p.get('orders',[]) if o['role']=='entry'),None)
        if (row['state'] not in ('cancelled','rejected','needs_review') or not entry or p.get('conId')!=report['conId'] or
            any(e['orderId']!=entry['id'] for e in buys) or
            sum(e['shares'] for e in buys)>p.get('requested_quantity',1) or
            any(o['role']!='entry' and o.get('fills') for o in p['orders'])):
            raise ValueError('原记录与回报不匹配，不能覆盖')
        if not {f['execId'] for f in entry.get('fills',[])}<=set(ids):raise ValueError('回报未包含原有成交，不能删改历史')
        backup=store.HOME/'backups'/('paper-late-fill-'+tid)
        backup.mkdir(parents=True,exist_ok=True)
        original=backup/'original-trade.json'
        if not original.exists():original.write_text(json.dumps(dict(row),ensure_ascii=False,indent=2)+'\n')
        (backup/'verified-roundtrip.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
        def receipt(e):
            fee=e.get('commission')
            if type(fee) not in (int,float) or not math.isfinite(fee) or abs(fee)>=1e10:fee=None
            return dict(execId=e['execId'],time=e['time'],shares=e['shares'],price=e['price'],commission=fee)
        entry['fills']=[receipt(e) for e in buys];entry['permId']=buys[0]['permId']
        # Preserve the originally observed Cancelled status. Actual fills are separate facts.
        exits=[]
        for perm_id in dict.fromkeys(e['permId'] for e in sales):
            selected=[e for e in sales if e['permId']==perm_id]
            exits.append(dict(role='exit',id=selected[0]['orderId'],permId=perm_id,status='ExecutionConfirmed',
                type='人工平仓回报',limit=None,fills=[receipt(e) for e in selected]))
        p['orders']=[entry,*exits]
        mark=position_pnl(p['orders']);p.update(mark)
        fees=sum(f['commission'] or 0 for o in p['orders'] for f in o['fills'])
        p.update(snapshot_time=report['checked_at'],bid=None,ask=None,quote_time=None,
            late_entry_fill=True,reconciliation_required=False,broker_position_at_check=0,
            reconciled_exec_ids=ids,quantity=mark['filled_quantity'],gross_profit=mark['realized_gross'],
            commission=fees if mark['fees_confirmed'] else None,
            net_profit=mark['realized_net'] if mark['fees_confirmed'] else None,
            net_return=mark['realized_net']/sum(e['price']*e['shares']*100 for e in buys) if mark['fees_confirmed'] else None,
            reason='用户在IBKR手动平仓（核账补记；撤单后迟到成交）')
        p.setdefault('reconciliation_reports',[]).append(dict(checked_at=report['checked_at'],source='IBKR只读成交回报；用户确认人工平仓',execIds=ids,broker_position=0))
        db.execute('UPDATE trades SET state=?,payload=? WHERE id=?',('closed',json.dumps(p,ensure_ascii=False),tid))
        message=f"{row['symbol']} 撤单后迟到买入及用户人工平仓已按真实回报补记，券商已空仓；未发送任何订单。"
        db.execute('INSERT INTO events(session_id,time,message) VALUES(?,?,?)',(row['session_id'],now(),message))
    return True


def dashboard():
    s=session()
    if not s:return None,[],[]
    with connect() as db:
        trades=[{**dict(r),'payload':json.loads(r['payload'])} for r in db.execute('SELECT * FROM trades WHERE session_id=? ORDER BY signal_time DESC',(s['id'],))]
        events=[dict(r) for r in db.execute('SELECT time,message FROM events WHERE session_id=? ORDER BY id DESC LIMIT 30',(s['id'],))]
    return s,trades,events


def command_table(db):
    db.execute('''CREATE TABLE IF NOT EXISTS commands(
      id TEXT PRIMARY KEY, session_id TEXT, kind TEXT, payload TEXT,
      state TEXT, created TEXT, updated TEXT, result TEXT)''')


def enqueue(sid,kind,payload):
    if kind not in ('buy','close','set_risk'):raise ValueError('不支持的网页操作')
    with connect() as db:
        command_table(db);db.commit();db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT * FROM sessions WHERE id=?',(sid,)).fetchone()
        if not row or row['status'] not in (('running','stopping') if kind!='buy' else ('running',)) or (datetime.now(timezone.utc)-datetime.fromisoformat(row['heartbeat'])).total_seconds()>90:
            raise ValueError('Paper进程未连接或心跳过期，不能下单')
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
        db.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)',(cid,sid,kind,json.dumps(payload),'pending',now(),now(),'等待后台处理'))
    return cid


def claim_commands(sid):
    with connect() as db:
        command_table(db);db.commit();db.execute('BEGIN IMMEDIATE')
        rows=db.execute("SELECT * FROM commands WHERE session_id=? AND state='pending' ORDER BY created",(sid,)).fetchall()
        for r in rows:db.execute("UPDATE commands SET state='processing',updated=? WHERE id=?",(now(),r['id']))
    return [{**dict(r),'payload':json.loads(r['payload'])} for r in rows]


def finish_command(cid,state,result):
    with connect() as db:db.execute('UPDATE commands SET state=?,updated=?,result=? WHERE id=?',(state,now(),result,cid))


def commands(sid):
    with connect() as db:
        command_table(db)
        return [dict(r) for r in db.execute('SELECT id,kind,state,created,result FROM commands WHERE session_id=? ORDER BY created DESC LIMIT 10',(sid,))]


def history():
    """All local Paper sessions; never mix with synthetic simulation or research."""
    initialize()
    with connect() as db:
        return [{**dict(r),'payload':json.loads(r['payload'])} for r in db.execute(
            'SELECT * FROM trades ORDER BY signal_time DESC')]


def profit_summary(trades):
    closed=[t for t in trades if t['state']=='closed']
    settled=[t['payload']['net_profit'] for t in closed if t['payload'].get('net_profit') is not None]
    wins=[v for v in settled if v>0];losses=[v for v in settled if v<0]
    return dict(net=sum(settled),profit=sum(wins),loss=sum(losses),wins=len(wins),losses=len(losses),
                flat=sum(v==0 for v in settled),closed=len(closed),pending=len(closed)-len(settled),
                fees=sum(t['payload'].get('commission') or 0 for t in closed),
                cancelled=sum(t['state']=='cancelled' for t in trades),
                win_rate=len(wins)/len(settled) if settled else None)


def profit_text(trades):
    s=profit_summary(trades)
    return (f"已实现净盈亏 ${s['net']:+.2f}；盈利{s['wins']}笔合计${s['profit']:.2f}；"
            f"亏损{s['losses']}笔合计${abs(s['loss']):.2f}；持平{s['flat']}笔；"
            f"已收手续费${s['fees']:.2f}；已平仓{s['closed']}笔；"
            f"待手续费确认{s['pending']}笔；撤单{s['cancelled']}笔（不计胜率）")
