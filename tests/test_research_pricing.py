import pandas as pd
import numpy as np
import pytest
import engine
from research_pricing import prepare_sessions, trade_pricer

def frame():
    frames=[]
    for n,date in enumerate(pd.bdate_range('2026-01-01',periods=23)):
        idx=pd.date_range(str(date.date())+' 09:30',periods=4,freq='min',tz='America/New_York')
        spot=100+n%3
        frames.append(pd.DataFrame(dict(open=[spot]*4,close=[spot,spot+.1,spot+.2,spot+.3],high=spot+1,low=spot-1,volume=100),index=idx))
    return pd.concat(frames)

def test_warmup_and_future_exclusion():
    bars=frame(); p=prepare_sessions(bars)
    assert len(p)==2
    changed=bars.copy();changed.loc[p[0][0].index[0]:,'close']*=2
    assert prepare_sessions(changed)[0][1]==p[0][1]
    assert pd.Timestamp(p[0][1]['through_date']).date()<p[0][0].index[0].date()

def test_expiry_fees_and_no_overlap(monkeypatch):
    bars=frame()
    monkeypatch.setattr(engine,'entry_signals',lambda d,r:np.ones(len(d),dtype=bool))
    buy={'implementation':{'type':'rsi11_below','threshold':10}}
    sell={'id':'s','name':'two','version':1,'implementation':{'type':'fixed','minutes':2}}
    summary,trades=engine.backtest(bars,buy,[sell])
    assert trades
    for a,b in zip(trades,trades[1:]):assert pd.Timestamp(b["entry_time"])>=pd.Timestamp(a["exit_time"])
    for t in trades:
        assert t['net_profit']==pytest.approx((t['option_exit']-t['option_entry'])*100-2)
        assert t['net_return']==pytest.approx(t['net_profit']/t['entry_contract_value'])
    assert summary[0]['win_rate']==sum(t['net_profit']>0 for t in trades)/len(trades)
    day,hv=prepare_sessions(bars)[0];p=trade_pricer(day,0,hv,'SPX')
    assert p(3)==pytest.approx(max(day.close.iloc[-1]-day.open.iloc[0],0))

def test_option_threshold_relative_to_entry():
    day=frame().iloc[:4]
    class Price:
        entry_quote=10
        def __call__(self,i):return [12.5,12.6,11,10][i]
    result=engine.exit_trade(day,0,{'type':'option_target_10'},Price())
    assert result[0]==1 and result[3]=='option_target'


def test_fixed_holding_is_not_overridden_by_execution_protection(monkeypatch):
    bars=frame();monkeypatch.setattr(engine,'entry_signals',lambda d,r:np.array([True,False,False,False]))
    buy={'implementation':{'type':'rsi11_below','threshold':10}}
    sell={'id':'s','name':'hold3','version':1,'implementation':{'type':'fixed','minutes':3}}
    summary,trades=engine.backtest(bars,buy,[sell])
    assert trades and all(t['minutes']==3 and t['exit_reason']=='fixed' for t in trades)
    assert all(0<=t['max_adverse_price_return']<=1 for t in trades)
    assert summary[0]['max_adverse_price_return']==max(t['max_adverse_price_return'] for t in trades)
