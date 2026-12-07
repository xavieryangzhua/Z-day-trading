import copy
import json
from datetime import datetime,timedelta,timezone

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import daily_limits as limits
import paper_profile as profile
import paper_store as book
import replay_parameters as parameters
import store
from test_paper_profile import worker,position,trade,settings
from test_replay import combo,config,frame,simulate


def configured(monkeypatch,tmp_path=None):
    w=worker(monkeypatch,tmp_path)
    w.config['execution_settings']['daily_limits']=copy.deepcopy(limits.DEFAULT)
    return w


@pytest.mark.parametrize('pnl,expected',[(99.99,None),(100.,'profit'),(-99.99,None),(-100.,'loss')])
def test_inclusive_limits_and_sticky_trigger(pnl,expected):
    assert limits.trigger(limits.DEFAULT,pnl)==expected
    assert limits.trigger(limits.DEFAULT,0.,'profit')=='profit'
    assert limits.trigger({**limits.DEFAULT,'enabled':False},1000.,'profit') is None


@pytest.mark.parametrize('mean,win,expected',[(.99,.899,False),(1.,.1,True),(.1,.9,True),(float('nan'),float('inf'),False)])
def test_or_exception_at_exact_boundary(mean,win,expected):
    assert limits.allowed(limits.DEFAULT,'loss',dict(mean_return=mean,win_rate=win))==expected
    assert not limits.allowed({**limits.DEFAULT,'exception_enabled':False},'profit',dict(mean_return=10.,win_rate=1.))


@pytest.mark.parametrize('change',[{'profit':0},{'loss':-1},{'win_rate':101},{'mean_return':float('nan')},{'enabled':1},{'profit':True}])
def test_invalid_settings_rejected(change):
    with pytest.raises(ValueError):parameters.validate({'daily_limits':{**limits.DEFAULT,**change}})


def test_partial_realized_fees_and_unrealized_excluded(monkeypatch):
    w=configured(monkeypatch);p=position(3)
    p['entry']=trade(3,1.,fee=3.)
    p['tp']=trade(1,2.02,'SLD',fee=1.)
    p['ticker'].bid=20.
    w.active={'QQQ':p};w.refresh_entry_controls()
    assert w.daily_realized==pytest.approx(100.) and w.daily_reason=='profit'
    p['tp']=trade(1,1.5,'SLD',fee=1.)
    w.refresh_entry_controls()
    assert w.daily_realized==pytest.approx(48.) and w.daily_reason=='profit'


def test_daily_gate_before_contract_and_after_broker_wait(monkeypatch,tmp_path):
    w=configured(monkeypatch,tmp_path);w.settled_before_restart=100.
    w.config['execution_settings']['quantity_policy']={'mode':'fixed','quantity':1}
    now=datetime.now(timezone.utc);feed={'opening':now-timedelta(hours=1),'closing':now+timedelta(hours=1)}
    w.contract=lambda *a:pytest.fail('ordinary opportunity must be gated before contract lookup')
    w.enter('QQQ',combo(),pd.Timestamp(now).floor('min'),feed,manual=True)
    assert not w.orders and '停手线' in w.logs[-1]
    w.settled_before_restart=0.;w.daily_reason=None
    from types import SimpleNamespace as NS
    w.contract=lambda *a:(NS(conId=1,symbol='QQQ',localSymbol='CALL'),NS(bid=1.,ask=1.,marketDataType=1,time=now),.01,[])
    monkeypatch.setattr('paper_profile_worker.underlying_spot',lambda *a:100.)
    w.ib.reqAllOpenOrders=lambda:setattr(w,'settled_before_restart',100.)
    w.enter('QQQ',combo(),pd.Timestamp(now).floor('min'),feed,manual=True)
    assert not w.orders and '停手线' in w.logs[-1]
    w.enter('QQQ',combo(mean=1.),pd.Timestamp(now).floor('min'),feed,manual=True)
    assert len(w.orders)==1


def test_choose_eligible_candidate_before_rank(monkeypatch):
    w=configured(monkeypatch);w.daily_reason='profit'
    a=combo(mean=.8);b=combo(name='highwin',mean=.5);b['win_rate']=.9
    monkeypatch.setattr('paper_profile_worker.engine.entry_signals',lambda *a:[True])
    assert w.choose_combo(None,[a,b])==b


def test_pending_ordinary_entry_cancelled_once_but_exception_kept(monkeypatch):
    w=configured(monkeypatch);w.daily_reason='loss';p=position(1,done=False)
    p['entry'].fills=[];calls=[];w.ib.cancelOrder=lambda order:calls.append(order)
    now=datetime.now(timezone.utc)
    w.manage(p,{},now,'run');w.manage(p,{},now,'run')
    assert len(calls)==1
    p=position(1,done=False);p['entry'].fills=[];p['combo']['win_rate']=.9
    w.manage(p,{},now,'run')
    assert len(calls)==1


def test_restart_and_next_day_do_not_reset_or_double_count(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path);book.initialize()
    payload=dict(orders=[dict(role='entry',fills=[dict(shares=1,price=1.,commission=1.)]),
                         dict(role='tp',fills=[dict(shares=1,price=2.02,commission=1.)])])
    with book.connect() as db:
        db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)',('t','old','QQQ','2026-11-23T10:00:00-05:00','c','closed',json.dumps(payload)))
    pnl,estimated,reason=limits.restore(book,'new','2026-11-23')
    assert pnl==pytest.approx(100.) and not estimated and reason is None
    limits.persist_trigger(book,'2026-11-23','profit',100.)
    assert limits.restore(book,'new','2026-11-23')[2]=='profit'
    assert limits.restore(book,'old','2026-11-23')[0]==0.
    assert limits.restore(book,'new','2026-11-24')==(0.,False,None)


def test_replay_stops_entries_resets_next_day_and_keeps_exit(monkeypatch):
    cfg=config(daily_limits=copy.deepcopy(limits.DEFAULT))
    cfg['daily_limits']['loss']=1.;cfg['dates']=['2026-10-12','2026-10-13']
    bars={d:frame(d) for d in cfg['dates']}
    _,events,trades,days=simulate(monkeypatch,cfg,[combo()],bars,{1,10},lambda *a:1.)
    assert len(trades)==2 and all(d['trades']==1 for d in days)
    assert len([e for e in events if e['kind']=='daily_limit'])==2
    assert any(e.get('reason')=='daily_limit' for e in events)
    _,_,trades,_=simulate(monkeypatch,cfg,[combo(mean=1.)],bars,{1,10},lambda *a:1.)
    assert len(trades)==4


def test_ui_values_roundtrip_without_start(monkeypatch,tmp_path):
    import paper_profile_ui,paper_control
    monkeypatch.setattr(store,'HOME',tmp_path)
    profile.save_defaults(settings())
    monkeypatch.setattr(paper_profile_ui,'candidates',lambda:[combo()])
    monkeypatch.setattr(paper_control,'start',lambda *a:pytest.fail('saving must not start'))
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')",default_timeout=30).run()
    assert not app.exception
    assert app.number_input(key='paper_today_daily_profit').value==100.
    app.number_input(key='paper_today_daily_profit').set_value(150.)
    app.number_input(key='paper_today_daily_win').set_value(95.)
    next(b for b in app.button if b.label=='保存为Paper默认参数').click().run()
    assert not app.exception
    assert profile.defaults()['daily_limits']=={**limits.DEFAULT,'profit':150.,'win_rate':95.}
    assert not limits.policy(settings())['enabled']
