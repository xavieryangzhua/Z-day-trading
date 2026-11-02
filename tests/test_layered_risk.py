import pandas as pd
import numpy as np
import pytest
import engine
import layered_research as layered
from paper_logic import exit_reason


def test_first_two_green_only_and_independent_global_exits():
    d=pd.DataFrame(dict(open=[100.,100.,100.,100.],close=[99.,101.,102.,103.]),index=pd.date_range('2026-01-01 09:30',periods=4,freq='min',tz='America/New_York'))
    rule={'type':'entry_two_green'}
    assert engine.exit_trade(d,0,rule)[3]=='session_close'
    assert exit_reason(d,d.index[0],rule,None) is None
    class Price:
        entry_quote=4
        def __call__(self,i):return [3.9,2.8,4,4][i]
    assert engine.exit_trade(d,0,rule,Price(),rails=(.25,.25))[3]=='global_stop_loss'
    d.loc[d.index[0],'close']=101
    assert engine.exit_trade(d,0,rule)[0]==1
    assert exit_reason(d,d.index[0],rule,None)


def test_rsi_confirmation_waits_no_lookahead_and_expires():
    d=pd.DataFrame(dict(open=[100.]*10,close=[100.,99.,100.2,100.,100.,100.,100.,100.,100.,100.],high=[100.1]*10,rsi11=[15.,8.,9.,11.,12.,12.,12.,12.,12.,12.]),index=pd.date_range('2026-01-01 09:30',periods=10,freq='min',tz='America/New_York'))
    r={'type':'rsi11_confirm'}
    assert np.flatnonzero(engine.entry_signals(d,r)).tolist()==[3]
    d.loc[d.index[3]:,'close']=10000
    assert engine.entry_signals(d,r)[3]
    d['close']=100.;d.loc[d.index[8],'close']=101.
    assert not engine.entry_signals(d,r).any()


def test_ladder_fixed_hold_uses_each_lot_clock_without_protection(monkeypatch):
    d=pd.DataFrame(dict(open=[100.,100.,100.,98.,99.,100.,100.,100.],close=[100.,100.,100.,98.2,100.,100.,98.2,99.],rsi11=[25.,19.,13.,13.,25.,25.,25.,25.]),index=pd.date_range('2026-01-01 09:30',periods=8,freq='min',tz='America/New_York'))
    monkeypatch.setattr(layered,'prepare_sessions',lambda bars:[(d,{'volatility':.2})])
    monkeypatch.setattr(layered,'choose_contract',lambda spot,*args:(100.,(spot-100+4)*100))
    monkeypatch.setattr(layered,'european_call',lambda spot,*args:spot-100+4)
    s,trades,curve=layered.backtest(d)
    assert len(trades)==2
    assert [t['reason'] for t in trades]==['fixed_5','fixed_5']
    assert trades[0]['net_profit']==pytest.approx(-182.)
    assert trades[1]['net_profit']==pytest.approx(98.)
    assert all(pd.Timestamp(t['exit_time'])-pd.Timestamp(t['entry_time'])==pd.Timedelta(minutes=5) for t in trades)
    assert trades[0]['exit_time']<trades[1]['exit_time']
    assert s['final_equity']==pytest.approx(3000+sum(t['net_profit'] for t in trades))
    assert s['max_drawdown_dollars']>0
    assert all(x['equity']>=0 for x in curve)


def test_budget_contract_does_not_create_iv_and_respects_budget():
    from option_pricing import european_call
    k,cost=layered.choose_contract(7000,.001,.25,400)
    assert k>7000 and cost==pytest.approx(400)
    assert cost==pytest.approx(european_call(7000,k,.001,.25)*100)


def test_percentage_ema_distance_scales_and_touch_variant_is_distinct():
    n=15;e=np.arange(n)*.01+100
    d=pd.DataFrame(dict(open=e+.03,close=e+.02,low=e-.1,high=e+.04,ema20=e),index=pd.date_range('2026-01-01 09:30',periods=n,freq='min',tz='America/New_York'))
    near=dict(type='ema20_ten_rising_touch',distance=.05,distance_percent=.0001,touch_reclaim=False)
    touch={**near,'touch_reclaim':True}
    assert not engine.entry_signals(d,near).any()
    assert engine.entry_signals(d,touch)[-1]
    assert np.array_equal(engine.entry_signals(d,touch),engine.entry_signals(d*70,touch))
    d['low']=d.ema20-.005
    assert engine.entry_signals(d,near)[-1]
    assert np.array_equal(engine.entry_signals(d,near),engine.entry_signals(d*70,near))


def test_ladder_thresholds_once_until_reset_and_reserves_exit_fees(monkeypatch):
    d=pd.DataFrame(dict(open=[100.]*9,close=[100.,100.,98.,100.,100.,100.,98.,100.,100.],rsi11=[25.,1.,15.,1.,15.,1.,25.,1.,25.]),index=pd.date_range('2026-01-01 09:30',periods=9,freq='min',tz='America/New_York'))
    monkeypatch.setattr(layered,'prepare_sessions',lambda bars:[(d,{'volatility':.2})])
    monkeypatch.setattr(layered,'choose_contract',lambda *args:(100.,400.))
    monkeypatch.setattr(layered,'european_call',lambda spot,*args:spot-100+4)
    s,trades,curve=layered.backtest(d)
    assert len(trades)==9  # five first cycle, only four affordable in next cycle.
    assert len({t['threshold'] for t in trades[:5]})==5
    assert s['skipped_cash']==1
    assert s['final_equity']==pytest.approx(1982.)
    assert min(p['equity'] for p in curve)>=0
