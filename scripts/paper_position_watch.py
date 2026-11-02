"""Read-only Paper quote companion; exits via existing worker, never places orders."""
import argparse,asyncio,fcntl,json,math,sys
from pathlib import Path
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import paper_store as book
from paper_logic import paper_account,quote


def entry_price(payload):
    fills=[f for order in payload['orders'] if order['role']=='entry' for f in order.get('fills',[])]
    qty=sum(f['shares'] for f in fills)
    if qty!=1:raise ValueError('仅监控已成交1张的本会话持仓')
    return sum(f['price']*f['shares'] for f in fills)/qty


def trigger(sid,tid):
    with book.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        s=db.execute('SELECT * FROM sessions WHERE id=?',(sid,)).fetchone()
        active=db.execute("SELECT id FROM trades WHERE session_id=? AND state NOT IN ('closed','cancelled','rejected')",(sid,)).fetchall()
        if not s or s['status'] not in ('running','stopping') or (datetime.now(timezone.utc)-datetime.fromisoformat(s['heartbeat'])).total_seconds()>15:
            raise RuntimeError('原Paper执行器不在线，不能确认安全退出')
        if [r['id'] for r in active]!=[tid]:raise RuntimeError('持仓范围变化，拒绝对其他仓位发送平仓指令')
        db.execute("UPDATE sessions SET desired='flatten' WHERE id=?",(sid,))


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--session',required=True);ap.add_argument('--trade',required=True);ap.add_argument('--stop-loss',type=float,default=.25)
    args=ap.parse_args()
    if not 0<args.stop_loss<1:raise ValueError('Invalid stop loss')
    lock=(book.store.HOME/'paper-position-watch.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    asyncio.set_event_loop(asyncio.new_event_loop())
    from ib_insync import IB,Contract
    def log(message):
        book.event(args.session,message)
        print(f'{datetime.now(ZoneInfo('America/New_York')).isoformat()} [{args.session}] {message}',flush=True)
    with book.connect() as db:
        r=db.execute('SELECT * FROM trades WHERE id=? AND session_id=?',(args.trade,args.session)).fetchone()
    if not r or r['state']!='open':raise ValueError('目标不是已开仓的本会话交易')
    payload=json.loads(r['payload']);entry=entry_price(payload);conid=payload['conId']
    s=book.session(args.session)
    if s['config']['symbols']!=['SPX']:raise ValueError('本监控仅授权当前SPX会话')
    with book.connect() as db:
        cfg=s['config'];cfg['stop_loss']=args.stop_loss;cfg['stop_loss_monitor']='read_only_companion'
        db.execute('UPDATE sessions SET config=? WHERE id=?',(json.dumps(cfg,ensure_ascii=False),args.session))
    requested=False
    while True:
        ib=IB()
        try:
            ib.connect('127.0.0.1',4002,clientId=220,readonly=True,timeout=10)
            account=paper_account(ib.managedAccounts());ib.reqPositions();ib.reqMarketDataType(1)
            c=Contract(conId=conid,exchange='SMART');qualified=ib.qualifyContracts(c)
            if not qualified or c.symbol!='SPX' or c.right!='C':raise ValueError('合约核验失败')
            ticker=ib.reqMktData(c);last_heartbeat=None;last_log=0
            log(f'已启用只读持仓监控：{c.localSymbol} 买入${entry:.2f}/单位；买一价≤${entry*(1-args.stop_loss):.2f}触发25%止损；由原执行器撤销止盈并卖出')
            import time
            while ib.isConnected():
                ib.sleep(.25)
                with book.connect() as db:
                    row=db.execute('SELECT state FROM trades WHERE id=?',(args.trade,)).fetchone()
                    heartbeat=db.execute("SELECT max(id) FROM events WHERE session_id=? AND message LIKE '心跳 %'",(args.session,)).fetchone()[0]
                if not row or row['state'] in ('closed','cancelled','rejected'):
                    log('持仓已结束；只读止损/行情监控退出');return
                now=datetime.now(timezone.utc);prices=quote(ticker,now)
                if heartbeat!=last_heartbeat or time.monotonic()-last_log>30:
                    last_heartbeat=heartbeat;last_log=time.monotonic()
                    if prices:
                        bid,ask=prices
                        log(f'持仓期权 {c.localSymbol} 买一=${bid:.2f} 卖一=${ask:.2f}/单位；每张可卖价值=${bid*100:.2f}；相对买入涨跌={(bid/entry-1)*100:.2f}%（未扣手续费）；报价时间={ticker.time.isoformat()}')
                    else:log(f'持仓期权 {c.localSymbol} 暂无新鲜买卖报价，不使用旧价触发止损')
                owned=sum(p.position for p in ib.positions() if p.account==account and p.contract.conId==conid)
                if prices and prices[0]<=entry*(1-args.stop_loss)+1e-10 and owned==1 and not requested:
                    if paper_account(ib.managedAccounts())!=account:raise RuntimeError('Paper账户变化')
                    trigger(args.session,args.trade);requested=True
                    log(f'触发25%止损：买一${prices[0]:.2f}≤${entry*(1-args.stop_loss):.2f}；已通知原执行器平仓，等待IBKR成交回报')
        except Exception as exc:log(f'持仓监控错误：{type(exc).__name__}: {exc}；原执行器保持运行')
        finally:ib.disconnect()
        import time;time.sleep(5)

if __name__=='__main__':main()
