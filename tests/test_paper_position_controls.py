"""Position marks and per-trade controls, using isolated stores and fake broker fills."""
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS

import pytest
from streamlit.testing.v1 import AppTest

import paper_profile as profile
import paper_store as book
from paper_logic import position_pnl,fresh_snapshot
from test_paper_profile import settings,worker,position,trade,fill
from test_replay import combo


def orders():
    return [dict(role='entry',fills=[dict(shares=3,price=2.,commission=3.)]),
            dict(role='tp',fills=[dict(shares=1,price=2.5,commission=1.)])]


def test_bid_marks_separate_realized_remaining_and_estimated_fees():
    mark=position_pnl(orders(),1.5)
    assert mark['remaining_quantity']==2 and mark['entry_price']==2
    assert mark['realized_gross']==50 and mark['realized_net']==48
    assert mark['unrealized_gross']==-100 and mark['total_profit_estimate']==-56
    assert mark['fees_confirmed']
    data=orders();data[0]['fills'][0]['commission']=None
    assert not position_pnl(data,1.5)['fees_confirmed']
    assert position_pnl(data,None)['total_profit_estimate'] is None
    assert position_pnl(data,None)['realized_net']==48
    closed=[*data,dict(role='exit',fills=[dict(shares=2,price=1.5,commission=4.)])]
    assert position_pnl(closed)['total_profit_estimate']==-58


def test_expired_snapshot_does_not_look_live():
    now=datetime.now(timezone.utc)
    assert fresh_snapshot(100.,now.isoformat(),now)==100
    for stamp in ((now-timedelta(seconds=16)).isoformat(),(now+timedelta(seconds=1)).isoformat(),None,'bad'):
        assert fresh_snapshot(100.,stamp,now) is None


def test_persist_samples_underlying_and_uses_partial_cost_basis(monkeypatch,tmp_path):
    from paper_worker import Worker
    sid,tid=setup_session(monkeypatch,tmp_path)
    w=worker(monkeypatch);p=position(3);p.update(id=tid,state='open')
    p['entry']=trade(3,2.,fee=3.);p['tp']=trade(1,2.5,'SLD',done=False,fee=1.)
    p['ticker'].bid=1.5;p['ticker'].ask=1.6
    for i,t in enumerate((p['entry'],p['tp'])):
        t.order=NS(orderId=i,permId=i,orderType='LMT',lmtPrice=2.)
    now=datetime.now(timezone.utc)
    w.feeds={'QQQ':{'ticker':NS(bid=599.,ask=601.,marketDataType=1,time=now)}}
    Worker.persist(w,p)
    payload=book.history()[0]['payload']
    assert payload['underlying_price']==600 and payload['remaining_quantity']==2
    assert payload['realized_net']==48 and payload['unrealized_gross']==-100
    assert 'net_profit' not in payload  # Partial proceeds must not be called final whole-trade profit.
    p['ticker'].time-=timedelta(seconds=16)
    w.feeds['QQQ']['ticker'].time-=timedelta(seconds=16)
    Worker.persist(w,p)
    payload=book.history()[0]['payload']
    assert payload['underlying_price'] is None and payload['total_profit_estimate'] is None


def setup_session(monkeypatch,tmp_path):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    cfg=profile.build(settings(),[combo()]);cfg['web_controls']=4
    sid=book.new_session(cfg);book.status(sid,'running','test only')
    tid=book.reserve(sid,'QQQ',datetime.now(timezone.utc).isoformat(),combo())
    book.save_trade(tid,'open',{})
    return sid,tid


def test_risk_requests_validate_scope_values_and_pending_close(monkeypatch,tmp_path):
    sid,tid=setup_session(monkeypatch,tmp_path)
    valid=dict(symbol='QQQ',trade_id=tid,risk={'stop_loss':{'mode':'percent','value':10}})
    for changes in ({'trade_id':'wrong'},{'symbol':'SPX'},{'risk':{}},{'risk':{'stop_loss':{'mode':'percent','value':float('nan')}}},{'risk':{'quantity':1}}):
        with pytest.raises(ValueError):book.enqueue(sid,'set_risk',{**valid,**changes})
    cid=book.enqueue(sid,'set_risk',valid)
    with pytest.raises(ValueError):book.enqueue(sid,'set_risk',valid)
    assert book.enqueue(sid,'close',dict(symbol='QQQ',trade_id=tid,intent='stop_loss'))
    book.finish_command(cid,'rejected','test')
    with pytest.raises(ValueError):book.enqueue(sid,'set_risk',valid)
    with book.connect() as db:db.execute('UPDATE sessions SET config=? WHERE id=?',(__import__('json').dumps({**profile.build(settings(),[combo()]),'web_controls':3}),sid))
    with pytest.raises(ValueError,match='不支持临时风控'):book.enqueue(sid,'set_risk',valid)


def risk_commands(monkeypatch):
    calls=[]
    monkeypatch.setattr(book,'finish_command',lambda *a:calls.append(a))
    return calls


def test_replace_partial_tp_keeps_fills_and_sells_only_remaining(monkeypatch):
    calls=risk_commands(monkeypatch);w=worker(monkeypatch);p=position(3)
    p['state']='open';p['tp']=trade(1,1.25,'SLD',done=False);w.active={'QQQ':p}
    now=datetime.now(timezone.utc)
    w.queue_risk_update(p,{'take_profit':{'mode':'percent','value':50}},'cmd',now)
    assert not w.orders and not calls
    w.apply_pending_risk(p,now)  # Cancellation requested, not yet acknowledged as applied.
    assert not w.orders and not calls
    w.apply_pending_risk(p,now)
    assert w.orders[-1].totalQuantity==2 and w.orders[-1].lmtPrice==1.5
    assert len(p['tp_history'])==1 and profile.fill_summary(p['tp_history'][0])['cash']==125
    assert p['stop_loss_exempt'] and p['execution_settings']['stop_loss']==20
    assert p['execution_settings']['sources']['take_profit']=='manual:cmd'
    assert calls[-1][1]=='applied' and len(p['risk_updates'])==1
    assert w.ledger()['cash']==2821  # $300 buy + estimated $3 + $125 partial sale - $1.
    w.request_exit(p,'manual')
    assert w.orders[-1].action=='SELL' and w.orders[-1].totalQuantity==2


def test_dollar_tp_after_partial_sale_and_explicit_stop_overrides_exemption(monkeypatch):
    risk_commands(monkeypatch);w=worker(monkeypatch);p=position(3);p['state']='open'
    p['tp']=trade(1,1.25,'SLD',done=False);w.active={'QQQ':p};now=datetime.now(timezone.utc)
    w.queue_risk_update(p,{'take_profit':{'mode':'dollars','value':50},'stop_loss':{'mode':'percent','value':10}},'cmd',now)
    w.apply_pending_risk(p,now);w.apply_pending_risk(p,now)
    # ($50 target + $300 entry + $3 entry fee + $1 sold fee + $2 exit estimate - $125 sold) / 2 / 100.
    assert w.orders[-1].lmtPrice==1.16
    assert not p['stop_loss_exempt'] and p['stop_loss_pct']==.1
    p['ticker'].bid=.8
    w.manage(p,{'closing':now+timedelta(hours=1)},now,'run')
    assert w.orders[-1].orderType=='MKT' and w.orders[-1].totalQuantity==2
    assert p['reason']=='软件止损'


def test_disable_tp_preserves_partial_fills_and_commissions(monkeypatch):
    risk_commands(monkeypatch);w=worker(monkeypatch);p=position(3);p['state']='open'
    p['tp']=trade(1,1.25,'SLD',done=False);w.active={'QQQ':p};now=datetime.now(timezone.utc)
    w.queue_risk_update(p,{'take_profit':None},'cmd',now)
    w.apply_pending_risk(p,now);w.apply_pending_risk(p,now)
    assert p['tp'] is None and p['execution_settings']['take_profit'] is None and not w.orders
    assert p['stop_loss_exempt'] and w.ledger()['cash']==2821


def test_tp_cancel_fill_race_does_not_replace_or_oversell(monkeypatch):
    calls=risk_commands(monkeypatch);w=worker(monkeypatch);p=position(3);p['state']='open'
    p['tp']=trade(1,1.25,'SLD',done=False);w.active={'QQQ':p};now=datetime.now(timezone.utc)
    def race(order):
        order.trade.fills.append(fill(2,1.25,'SLD'));order.trade.done=True
    w.ib.cancelOrder=race
    w.queue_risk_update(p,{'take_profit':None},'cmd',now)
    w.apply_pending_risk(p,now);w.apply_pending_risk(p,now)
    assert not w.orders and calls[-1][1]=='rejected'
    assert w.manage(p,{'closing':now+timedelta(hours=1)},now,'run')
    assert p['state']=='closed'


def test_manual_close_supersedes_pending_risk_without_duplicate_sell(monkeypatch):
    calls=risk_commands(monkeypatch);w=worker(monkeypatch);p=position(3);p['state']='open';w.active={'QQQ':p}
    w.queue_risk_update(p,{'stop_loss':None},'cmd',datetime.now(timezone.utc))
    w.request_exit(p,'网页手动止损');w.request_exit(p,'网页手动止损')
    assert calls[-1][1]=='rejected' and len(w.orders)==1 and w.orders[0].totalQuantity==3
    assert p['reason']=='网页手动止损'


@pytest.mark.parametrize('intent,reason',[('take_profit','网页手动止盈'),('stop_loss','网页手动止损')])
def test_worker_preserves_manual_exit_reason_and_refuses_duplicate(monkeypatch,tmp_path,intent,reason):
    sid,tid=setup_session(monkeypatch,tmp_path)
    w=worker(monkeypatch);p=position(3);p.update(id=tid,state='open')
    w.sid=sid;w.active={'QQQ':p};w.feeds={'QQQ':{}};w.last={}
    book.enqueue(sid,'close',dict(symbol='QQQ',trade_id=tid,intent=intent))
    w.web_commands(datetime.now(timezone.utc),'run')
    assert len(w.orders)==1 and p['reason']==reason and book.commands(sid)[0]['state']=='submitted'
    book.enqueue(sid,'close',dict(symbol='QQQ',trade_id=tid,intent=intent))
    w.web_commands(datetime.now(timezone.utc),'run')
    assert len(w.orders)==1 and book.commands(sid)[0]['state']=='rejected'


def live_ui(monkeypatch,tmp_path):
    sid,tid=setup_session(monkeypatch,tmp_path)
    now=datetime.now(timezone.utc).isoformat()
    payload=dict(combo=combo(),contract='TEST CALL',orders=orders(),bid=1.5,quote_time=now,
        underlying_price=600.,underlying_quote_time=now,
        execution_settings=__import__('replay_parameters').resolve(settings(),combo()),stop_loss_exempt=False)
    book.save_trade(tid,'open',payload)
    app=AppTest.from_string('import trading_ui\ntrading_ui.paper_status()').run()
    assert not app.exception
    return sid,tid,app


def test_ui_shows_open_pnl_and_queues_selected_risk_only(monkeypatch,tmp_path):
    sid,tid,app=live_ui(monkeypatch,tmp_path)
    metrics={m.label:m.value for m in app.metric}
    assert metrics['标的当前价']=='600.00' and metrics['剩余持仓（张）']=='2'
    assert metrics['浮动盈亏（未扣手续费）']=='$-100.00'
    assert metrics['整笔净盈亏估算']=='$-56.00'
    next(w for w in app.checkbox if w.key==tid+'_stop_loss_selected').set_value(True)
    next(w for w in app.number_input if w.key==tid+'_stop_loss_value').set_value(10.)
    next(b for b in app.button if b.label=='应用到本笔持仓').click().run()
    assert not app.exception
    cmd=book.claim_commands(sid)[0]
    assert cmd['kind']=='set_risk' and cmd['payload']['risk']=={'stop_loss':{'mode':'percent','value':10.}}


@pytest.mark.parametrize('label,intent',[('手动止盈本笔','take_profit'),('手动止损本笔','stop_loss')])
def test_ui_manual_exit_queues_only_its_trade(monkeypatch,tmp_path,label,intent):
    sid,tid,app=live_ui(monkeypatch,tmp_path)
    next(b for b in app.button if b.label==label).click().run()
    assert not app.exception
    cmd=book.claim_commands(sid)[0]
    assert cmd['kind']=='close' and cmd['payload']==dict(symbol='QQQ',trade_id=tid,intent=intent)
