"""Explicit same-day Paper recovery. Never auto-adopts positions or changes orders."""
import asyncio
import copy
import fcntl
import json
import math
import subprocess
import sys
from datetime import datetime, timezone, timedelta

import paper_store as book
import paper_profile as profile
from paper_calendar import session as market_session
from paper_logic import position_pnl, quote, paper_account


def eligible(session):
    if not session or not profile.is_profile(session['config']):
        raise ValueError('手动恢复仅支持同步本地script参数的Paper会话。')
    cfg=session['config'];now=datetime.now(profile.NY)
    if cfg['trade_date']!=now.date().isoformat():raise ValueError('只能恢复纽约当天的异常会话，不能重启旧日期。')
    span=market_session(now.date())
    if not span or now>=span[1]-timedelta(minutes=1):raise ValueError('已到收盘清仓时间，不能恢复交易。')
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(session['heartbeat'])).total_seconds()
    if session['status'] not in ('failed','needs_review') and not (session['status'] in ('running','starting','stopping') and age>120):
        raise ValueError('会话仍在运行或已正常结束，无需恢复。')
    if cfg.get('execution_code_hash')!=book.store.digest(profile.code_snapshot()):
        raise ValueError('执行代码已改变，不能直接恢复旧快照；需核对版本。')
    book.validate(cfg)


def probe(config):
    """A separate readonly API client; no place/cancel/order-binding calls."""
    from ib_insync import IB, ExecutionFilter, Stock, Index
    asyncio.set_event_loop(asyncio.new_event_loop())
    ib=IB();errors=[];ticker=None;contract=None
    ib.errorEvent+=lambda req,code,msg,c:errors.append((code,msg))
    try:
        ib.connect('127.0.0.1',4002,clientId=222,readonly=True,timeout=8)
        ib.RequestTimeout=20;account=paper_account(ib.managedAccounts())
        if any(p.account==account and p.position for p in ib.reqPositions()):
            raise ValueError('券商仍有持仓，请先在IBKR Paper核对；不会自动接管或平仓。')
        if any(t.order.account==account for t in ib.reqAllOpenOrders()):
            raise ValueError('券商仍有挂单，请先核对；不会自动撤单或重复启动。')
        fills=ib.reqExecutions(ExecutionFilter(acctCode=account))
        symbol='SPX' if datetime.now(profile.NY).hour>=14 or config['symbols']==['SPX'] else next((s for s in config['symbols'] if s!='SPX'),'SPX')
        contract=Index('SPX','CBOE','USD') if symbol=='SPX' else Stock(symbol,'SMART','USD')
        ib.qualifyContracts(contract);ib.reqMarketDataType(1);ticker=ib.reqMktData(contract)
        for _ in range(60):
            ib.sleep(.5)
            if any(code in (10197,1100,1101) for code,msg in errors):raise ValueError('IBKR行情会话仍冲突或断线，请处理登录后再试。')
            now=datetime.now(timezone.utc)
            valid=quote(ticker,now) if symbol!='SPX' else (ticker.marketDataType==1 and ticker.time and 0<=(now-ticker.time).total_seconds()<=15 and math.isfinite(ticker.last) and ticker.last>0)
            if valid:break
        else:raise ValueError('尚未收到新鲜实时行情，未恢复交易。')
        if any(p.account==account and p.position for p in ib.reqPositions()) or any(t.order.account==account for t in ib.reqAllOpenOrders()):
            raise ValueError('核对期间券商持仓或挂单发生变化，未恢复。')
        result=[]
        for f in fills:
            e=f.execution;r=f.commissionReport
            result.append(dict(conId=f.contract.conId,execId=e.execId,permId=e.permId,orderRef=e.orderRef,
                side=e.side,time=e.time.isoformat(),shares=e.shares,price=e.price,
                commission=r.commission if r.execId and math.isfinite(r.commission) and abs(r.commission)<1e10 and r.currency=='USD' else None))
        return dict(checked_at=datetime.now(timezone.utc).isoformat(),executions=result,positions=[],orders=[],readonly=True)
    finally:
        if ticker is not None:ib.cancelMktData(contract)
        ib.disconnect()


def reconcile(rows, report):
    """Pure validation and merge: each fill must belong to a known strategy order."""
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(report['checked_at'])).total_seconds()
    if not report.get('readonly') or report['positions'] or report['orders'] or not 0<=age<=120:
        raise ValueError('需要两分钟内的空仓、无挂单只读核对。')
    executions=report['executions'];seen=set();result=[];profit=0.;estimated=False
    for row in rows:
        p=copy.deepcopy(row['payload']);tid=row['id'];orders=p.get('orders',[])
        related=[e for e in executions if e['orderRef'].startswith('zday:'+tid+':')]
        for e in related:
            if not any(o.get('permId')==e['permId'] for o in orders):raise ValueError('发现未知订单成交，需要人工核对。')
        for o in orders:
            original={f['execId']:f for f in o.get('fills',[])}
            matched=[e for e in executions if o.get('permId') and e['permId']==o['permId']]
            for e in matched:
                if (e['conId']!=p.get('conId') or e['side']!=('BOT' if o['role']=='entry' else 'SLD') or
                    e['orderRef']!=f"zday:{tid}:{o['role']}" or type(e['shares']) not in (int,float) or
                    not math.isfinite(e['shares']) or e['shares']<=0 or int(e['shares'])!=e['shares'] or
                    type(e['price']) not in (int,float) or not math.isfinite(e['price']) or e['price']<=0):
                    raise ValueError('成交合约、归属、方向或数量不匹配。')
                old=original.get(e['execId'])
                if old and (old['shares']!=e['shares'] or old['price']!=e['price']):raise ValueError('券商成交与历史记录不一致。')
                original[e['execId']]=dict(execId=e['execId'],time=old['time'] if old else e['time'],shares=e['shares'],price=e['price'],commission=e['commission'] if e['commission'] is not None else old.get('commission') if old else None)
            o['fills']=list(original.values())
            if matched:o['status']='ExecutionConfirmed'
        fills=[f for o in orders for f in o.get('fills',[])]
        for f in fills:
            if f['execId'] in seen:raise ValueError('成交编号重复，不能重复记账。')
            seen.add(f['execId'])
        mark=position_pnl(orders)
        if mark['remaining_quantity']!=0:raise ValueError('策略成交尚未配平，可能在其他客户端人工平仓；需要人工核账。')
        if not fills:
            if row['state'] not in ('cancelled','rejected'):raise ValueError('订单最终状态不明，需要人工核对。')
            result.append((row['state'],p,tid));continue
        if mark['filled_quantity']<=0 or mark['filled_quantity']>p.get('requested_quantity',p.get('quantity',0)) or not math.isfinite(mark['realized_net']):raise ValueError('成交数量或盈亏无效。')
        cost=sum(f['price']*f['shares']*100 for o in orders if o['role']=='entry' for f in o['fills'])
        p.update(mark);p.update(net_profit=mark['realized_net'] if mark['fees_confirmed'] else None,
            net_return=mark['realized_net']/cost if mark['fees_confirmed'] else None,
            gross_profit=mark['realized_gross'],commission=sum(f['commission'] for f in fills) if mark['fees_confirmed'] else None,
            bid=None,ask=None,quote_time=None,snapshot_time=report['checked_at'],reconciliation_required=False)
        p.setdefault('recovery_reports',[]).append(dict(checked_at=report['checked_at'],execIds=[f['execId'] for f in fills]))
        if row['state']!='closed':p['reason']='原券商订单成交（手动恢复前核账补记）'
        profit+=mark['realized_net'];estimated |= not mark['fees_confirmed'];result.append(('closed',p,tid))
    return result,profit,estimated


def resume(sid):
    book.initialize()
    with (book.store.HOME/'paper-worker.lock').open('a') as worker_lock:
        try:fcntl.flock(worker_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('交易进程仍在运行，不能重复重启；如需切换配置请先正常停止。')
        session=book.session(sid);eligible(session)
        report=probe(session['config'])
        eligible(book.session(sid))
        with book.connect() as db:
            rows=[{**dict(r),'payload':json.loads(r['payload'])} for r in db.execute('SELECT * FROM trades WHERE session_id=?',(sid,))]
        updates,profit,estimated=reconcile(rows,report)
        if session['config']['initial_cash']+profit<2000:raise ValueError('策略权益低于$2,000，不能通过重启恢复开仓额度。')
        backup=book.store.HOME/'backups'/('manual-recovery-'+sid+'-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f'))
        backup.mkdir(parents=True)
        (backup/'before.json').write_text(json.dumps(dict(session=session,trades=rows,report=report),ensure_ascii=False,indent=2))
        with book.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT status,heartbeat,config FROM sessions WHERE id=?',(sid,)).fetchone()
            if current['status']!=session['status'] or current['heartbeat']!=session['heartbeat']:raise ValueError('会话状态变化，请刷新后重试。')
            if db.execute("SELECT 1 FROM sessions WHERE id<>? AND status NOT IN ('stopped','failed')",(sid,)).fetchone():raise ValueError('其他会话运行中或待核对。')
            for state,p,tid in updates:db.execute('UPDATE trades SET state=?,payload=? WHERE id=?',(state,json.dumps(p,ensure_ascii=False),tid))
            book.command_table(db)
            db.execute("UPDATE commands SET state='rejected',updated=?,result=? WHERE session_id=? AND state IN ('pending','processing')",(book.now(),'手动恢复时取消旧网页指令，避免追单',sid))
            db.execute("UPDATE sessions SET status='starting',desired='run',heartbeat=?,message=? WHERE id=?",(book.now(),'手动恢复核对通过，正在启动原会话',sid))
        book.event(sid,f'用户手动恢复：已核对空仓无挂单，承接此前净盈亏${profit:+.2f}，费用含估算={estimated}；保留本金和原参数，不追旧信号。')
    try:
        with (book.store.HOME/'paper-worker.log').open('a') as log:
            subprocess.Popen(['/usr/bin/caffeinate','-i','-s',sys.executable,'-u',str(book.store.ROOT/'paper_worker.py'),sid],cwd=book.store.ROOT,stdout=log,stderr=log,start_new_session=True)
    except Exception as exc:
        book.status(sid,'needs_review','恢复进程启动失败：'+str(exc));raise
    return '核对通过，已发起恢复；请等待状态变为“运行中”。原参数、本金和累计盈亏保留。'


if __name__=='__main__':
    try:print(json.dumps(dict(ok=True,message=resume(sys.argv[1])),ensure_ascii=False))
    except Exception as exc:print(json.dumps(dict(ok=False,message=str(exc)),ensure_ascii=False));sys.exit(1)
