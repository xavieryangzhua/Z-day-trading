"""Funded RSI11 ladder research; synthetic quotes only, no broker connection.

Each threshold fires once per cycle. Each lot exits after 5/10/30 complete minutes;
these are separate accounts, without universal take-profit or stop-loss.
A $3000 account pays actual model premium and $1 fee on each side. Model budget
is $200/contract for SPY/QQQ and $400 otherwise; synthetic OTM strike is solved
at entry when ATM exceeds budget, else use cheaper ATM. No invented IV or fills.
"""
import json
import math
from pathlib import Path
import pandas as pd
import numpy as np
import store
import engine
import equities
from research_pricing import prepare_sessions
from option_pricing import european_call,YEAR_SECONDS

PARAMETERS=dict(initial_cash=3000.,thresholds=[20,14,10,7,3],take_profit=None,stop_loss=None,holding_windows=[5,10,30],
                fee_per_side=1.,quote_clock='minute_close',strike='synthetic_budget_otm_or_cheaper_atm',
                contract_budget={'SPY':200.,'QQQ':200.,'other':400.},reset='flat_and_completed_RSI_at_least_20',
                no_overnight=True,mark='liquidation_value_net_of_exit_fees',fresh_account_per_symbol=True)


def snapshot():
    return {**engine.code_snapshot(),'equities.py':(store.ROOT/'equities.py').read_text(),
            'layered_research.py':Path(__file__).read_text()}


def choose_contract(spot,years,sigma,budget):
    strike=spot
    if european_call(spot,strike,years,sigma)*100>budget:
        lo=spot;hi=spot*2
        while european_call(spot,hi,years,sigma)*100>budget:hi*=2
        for _ in range(60):
            mid=(lo+hi)/2
            if european_call(spot,mid,years,sigma)*100>budget:lo=mid
            else:hi=mid
        strike=hi
    premium=european_call(spot,strike,years,sigma)*100
    return strike,premium


def backtest(bars,hold_minutes=5):
    if hold_minutes not in (5,10,30):raise ValueError("分批研究仅持有5/10/30分钟")
    symbol=bars.attrs.get('symbol','SPY');initial=PARAMETERS['initial_cash'];cash=initial
    peak=cash;maxdd=0.;maxddpct=0.;curve=[];trades=[];skipped=0
    budget=PARAMETERS['contract_budget'].get(symbol,400.)
    def mark_equity(value,time):
        nonlocal peak,maxdd,maxddpct
        peak=max(peak,value);maxdd=max(maxdd,peak-value)
        maxddpct=max(maxddpct,(peak-value)/peak)
        curve.append(dict(time=time.isoformat(),equity=value))
    for day,hv in prepare_sessions(bars):
        positions=[];used=set();expiry=day.index[-1]+pd.Timedelta(minutes=1)
        o=day.open.to_numpy();c=day.close.to_numpy();r=day.rsi11.to_numpy()
        for i,stamp in enumerate(day.index):
            # Signals are confirmed using completed bars, execution is next open.
            if i>=2:
                if not positions and r[i-1]>=20:used.clear()
                crossed=[v for v in PARAMETERS['thresholds'] if v not in used and r[i-2]>=v and r[i-1]<v]
                for threshold in crossed:
                    used.add(threshold)  # Missed/underfunded signal is not backfilled.
                    years=(expiry-stamp).total_seconds()/YEAR_SECONDS
                    k,premium=choose_contract(float(o[i]),years,hv['volatility'],budget)
                    if premium<=0 or cash+1e-8<premium+2+len(positions):
                        skipped+=1;continue
                    cash-=premium+1
                    positions.append(dict(threshold=threshold,strike=k,premium=premium,entry_time=stamp.isoformat(),
                        entry_underlying=float(o[i]),volatility=hv['volatility'],volatility_source=hv,
                        min_pnl=-2.,entry_index=i))
            end=stamp+pd.Timedelta(minutes=1);remaining=(expiry-end).total_seconds()/YEAR_SECONDS
            still=[]
            for p in positions:
                value=european_call(float(c[i]),p['strike'],remaining,p['volatility'])*100
                net=value-p['premium']-2
                p['min_pnl']=min(p['min_pnl'],net)
                reason=f'fixed_{hold_minutes}' if i-p['entry_index']+1>=hold_minutes else 'session_close' if i==len(day)-1 else None
                if reason:
                    cash+=value-1
                    trades.append({**p,'exit_time':end.isoformat(),'exit_underlying':float(c[i]),
                        'option_exit_value':value,'net_profit':net,'net_return':net/p['premium'],
                        'max_adverse_return':max(0.,-p['min_pnl'])/p['premium'],'reason':reason})
                else:
                    p['value']=value;still.append(p)
            positions=still
            mark_equity(cash+sum(p['value']-1 for p in positions),end)
    profits=[t for t in trades if t['net_profit']>0];losses=[t for t in trades if t['net_profit']<0]
    summary=dict(trades=len(trades),profitable_trades=len(profits),
        mean_return=float(np.mean([t['net_return'] for t in trades])) if trades else None,
        win_rate=len(profits)/len(trades) if trades else None,account_net_profit=cash-initial,hold_minutes=hold_minutes,
        final_equity=cash,account_return=cash/initial-1,max_drawdown_dollars=maxdd,max_drawdown_return=maxddpct,
        max_adverse_return=max((t['max_adverse_return'] for t in trades),default=None),
        mean_adverse_return=float(np.mean([t['max_adverse_return'] for t in trades])) if trades else None,
        winners_max_adverse_return=max((t['max_adverse_return'] for t in profits),default=None),
        mean_win_return=float(np.mean([t['net_return'] for t in profits])) if profits else None,
        mean_loss_return=float(np.mean([t['net_return'] for t in losses])) if losses else None,skipped_cash=skipped)
    return summary,trades,curve


def initialize():
    with store.connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS layered_runs(id INTEGER PRIMARY KEY,created_at TEXT,symbol TEXT,
            idea_id TEXT,signature TEXT,code_hash TEXT,source_hash TEXT,parameters TEXT,source TEXT,
            summary TEXT,trades TEXT,equity TEXT,snapshot TEXT)''')
        if 'variant' not in {r[1] for r in db.execute('PRAGMA table_info(layered_runs)')}:
            db.execute("ALTER TABLE layered_runs ADD COLUMN variant TEXT DEFAULT 'legacy_tp25_sl40'")


def run():
    initialize()
    item=next(x for x in store.ideas() if (x.get('implementation') or {}).get('type')=='rsi11_ladder')
    code=snapshot();h=store.digest(code)
    for symbol in ('SPY','SPX','QQQ',*equities.SYMBOLS):
        bars,source=engine.load_data() if symbol=='SPY' else equities.load_stock(symbol)
        bars.attrs['symbol']=symbol
        signature=store.digest(item)
        for minutes in PARAMETERS['holding_windows']:
            summary,trades,curve=backtest(bars,minutes)
            with store.connect() as db:
                db.execute('INSERT INTO layered_runs(created_at,symbol,idea_id,signature,code_hash,source_hash,parameters,source,summary,trades,equity,snapshot,variant) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (store.now(),symbol,item['id'],signature,h,source['actual_sha256'],json.dumps({**PARAMETERS,'hold_minutes':minutes}),
                     json.dumps(source),json.dumps(summary),json.dumps(trades),json.dumps(curve),json.dumps({'idea':item,'code':code},ensure_ascii=False),f'fixed_{minutes}'))
            print('分批固定持有',symbol,minutes,'分钟',summary,flush=True)
    with store.locked():
        items=store._read()
        for x in items:
            if x['id']==item['id']:
                if any(x.get(k)!=item.get(k) for k in ('version','description','implementation')):
                    raise ValueError('分档想法在回测时发生修改，旧结果不标为已实现')
                x['realize']=True;x['updated_at']=store.now()
        store._write(items)


def rows(symbols=None):
    initialize();items=store.ideas()
    item=next((x for x in items if (x.get('implementation') or {}).get('type')=='rsi11_ladder'),None)
    if not item or not item['realize']:return []
    codehash=store.digest(snapshot());output=[]
    with store.connect() as db:
        runs=db.execute('SELECT * FROM layered_runs WHERE id IN (SELECT max(id) FROM layered_runs GROUP BY symbol,variant)').fetchall()
    for r in runs:
        if symbols and r['symbol'] not in symbols:continue
        if r['code_hash']!=codehash or not r['variant'].startswith('fixed_'):continue
        import hashlib
        if r['symbol']=='SPY':
            meta=json.loads((store.ROOT/'data/source.json').read_text())
            source_file=store.ROOT/'data'/meta['file']
        else:source_file=equities.DATA_DIR/f"{r['symbol']}_1min.csv"
        if not source_file.exists() or hashlib.sha256(source_file.read_bytes()).hexdigest()!=r['source_hash']:continue
        # Signature ignores mutable realization flags/timestamps.
        snap=json.loads(r['snapshot'])['idea']
        if any(snap.get(k)!=item.get(k) for k in ('id','version','description','implementation')):continue
        s=json.loads(r['summary'])
        output.append({'标的':r['symbol'],'持有分钟':s['hold_minutes'],'卖出方法':f"持有{s['hold_minutes']}分钟",'笔数':s['trades'],'胜率':s['win_rate']*100 if s['win_rate'] is not None else None,
            '平均单张净收益率':s['mean_return']*100 if s['mean_return'] is not None else None,
            '账户净收益率':s['account_return']*100,'最终权益 ($)':s['final_equity'],
            '账户最大回撤':s['max_drawdown_return']*100,'最大回撤 ($)':s['max_drawdown_dollars'],
            '最大单张浮亏':s['max_adverse_return']*100 if s['max_adverse_return'] is not None else None,
            '资金不足跳过':s['skipped_cash']})
    return output

if __name__=='__main__':run()
