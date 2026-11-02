from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS

import pytest

import paper_store as book
from paper_worker import Worker,entry_average
from test_paper_profile import worker,position,trade,fill


def cancelled(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['entry']=trade(done=True);p['entry'].orderStatus.status='Cancelled'
    p['created']-=timedelta(seconds=20);p['state']='entry_pending';w.active={'QQQ':p}
    w.ib.reqPositions=lambda:None;w.ib.reqMktData=lambda contract:p['ticker']
    return w,p


def test_cancel_then_late_fill_is_kept_and_restores_original_exit_rules(monkeypatch):
    w,p=cancelled(monkeypatch);now=datetime.now(timezone.utc)
    feed={'closing':now+timedelta(hours=1)}
    assert w.manage(p,feed,now,'run')
    w.retain_finished(p,now);w.retain_finished(p,now);del w.active['QQQ']
    assert len(w.completed)==1 and p['state']=='cancelled'
    p['entry'].fills=[fill(1,2.63)]
    p['entry'].orderStatus.avgFillPrice=0  # Status can remain Cancelled even after execution arrives.
    assert entry_average(p['entry'])==2.63
    w.reconcile_late_entries(now+timedelta(seconds=4))
    assert w.active['QQQ'] is p and not w.completed and p['late_entry_fill']
    assert w.ledger()['cash']==2736  # The recovered position is counted once.
    p['ticker'].bid=2.63;p['ticker'].ask=2.64
    w.manage(p,feed,now+timedelta(seconds=4),'run')
    assert p['state']=='open' and len(w.orders)==1
    assert w.orders[0].action=='SELL' and w.orders[0].totalQuantity==1 and w.orders[0].lmtPrice==3.29


def test_flatten_after_late_fill_sells_owned_size_without_new_tp(monkeypatch):
    w,p=cancelled(monkeypatch);now=datetime.now(timezone.utc)
    p['state']='cancelled';w.retain_finished(p,now);w.active={}
    p['entry'].fills=[fill(1,1.)]
    w.reconcile_late_entries(now+timedelta(seconds=4))
    w.manage(p,{'closing':now+timedelta(hours=1)},now+timedelta(seconds=4),'flatten')
    assert len(w.orders)==1 and w.orders[0].action=='SELL' and w.orders[0].orderType=='MKT'
    assert p['reason']=='用户平仓并停止'


def test_late_fill_with_another_position_needs_review_never_merges_or_sells(monkeypatch):
    w,p=cancelled(monkeypatch);p['state']='cancelled';w.retain_finished(p,datetime.now(timezone.utc))
    w.active={'QQQ':position(1)};p['entry'].fills=[fill(1,1.)]
    with pytest.raises(RuntimeError,match='同标的已有另一笔'):w.reconcile_late_entries(datetime.now(timezone.utc))
    assert p['state']=='needs_review' and w.reconciliation_required and not w.orders


def test_stop_waits_for_cancel_settlement_then_reconciles_executions(monkeypatch):
    w,p=cancelled(monkeypatch);now=datetime.now(timezone.utc)
    p['state']='cancelled';w.retain_finished(p,now);w.active={}
    calls=[];monkeypatch.setattr(book,'status',lambda *a:calls.append(a))
    w.ib.reqExecutions=lambda f:p['entry'].fills.append(fill(1,1.))
    assert not w.verify_can_stop(now+timedelta(seconds=5))
    assert calls[-1][1]=='stopping' and not p['entry'].fills
    assert not w.verify_can_stop(now+timedelta(seconds=31))
    assert 'QQQ' in w.active and not w.orders


def test_stop_cannot_claim_flat_with_broker_position_or_order(monkeypatch):
    w=worker(monkeypatch);w.ib.reqExecutions=lambda f:None;w.ib.reqPositions=lambda:None
    w.ib.positions=lambda:[NS(account=w.account,contract=NS(localSymbol='QQQ CALL'),position=1)]
    w.ib.openTrades=lambda:[]
    with pytest.raises(RuntimeError,match='QQQ CALL'):w.verify_can_stop(datetime.now(timezone.utc))
    assert w.reconciliation_required and not w.orders
    w.ib.positions=lambda:[]
    w.ib.openTrades=lambda:[NS(isDone=lambda:False,contract=NS(localSymbol='QQQ CALL'),order=NS(account=w.account,action='BUY',totalQuantity=1))]
    with pytest.raises(RuntimeError,match='BUY挂单'):w.verify_can_stop(datetime.now(timezone.utc))
    w.ib.openTrades=lambda:[]
    assert w.verify_can_stop(datetime.now(timezone.utc))


def test_startup_guard_names_existing_contract_and_does_not_trade(monkeypatch):
    w=worker(monkeypatch)
    w.ib.positions=lambda:[NS(account=w.account,position=1,contract=NS(localSymbol='QQQ 695 Call'))]
    w.ib.openTrades=lambda:[]
    with pytest.raises(RuntimeError,match='QQQ 695 Call 持仓1张'):w.check_start_account()
    assert not w.orders


def test_extra_entry_fill_after_partial_position_is_managed_requires_review(monkeypatch):
    w=worker(monkeypatch);p=position(3);p['entry']=trade(1,1.);w.active={'QQQ':p}
    now=datetime.now(timezone.utc);feed={'closing':now+timedelta(hours=1)}
    w.manage(p,feed,now,'run')
    assert p['managed_quantity']==1 and len(w.orders)==1
    p['entry'].fills.append(fill(1,1.))
    with pytest.raises(RuntimeError,match='又有新增成交'):w.manage(p,feed,now,'run')
    assert p['state']=='needs_review' and w.reconciliation_required and len(w.orders)==1


def test_finished_trade_with_new_exposure_cannot_be_reported_flat(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='closed';w.completed=[p]
    with pytest.raises(RuntimeError,match='已结束订单'):w.reconcile_late_entries(datetime.now(timezone.utc))
    assert p['state']=='needs_review' and w.reconciliation_required and not w.orders


@pytest.mark.parametrize('code,message',[(162,'Historical Market Data Service error message:Trading TWS session is connected from a different IP address'),(10197,'No market data during competing session')])
def test_competing_session_is_reported_directly(monkeypatch,code,message):
    w=worker(monkeypatch);w.blocker=None
    w.on_error(1,code,message,None)
    assert 'IBKR行情会话冲突' in w.blocker and '手机' in w.blocker


def test_other_historical_errors_are_not_misclassified_as_ip_conflict(monkeypatch):
    w=worker(monkeypatch);w.blocker=None
    w.on_error(1,162,'Historical Market Data Service error message:HMDS query returned no data',None)
    assert w.blocker is None
