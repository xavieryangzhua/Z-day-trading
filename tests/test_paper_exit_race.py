"""Replay terminal-status/execDetails races with real ib_insync Trade objects; no broker."""
from datetime import datetime,timedelta,timezone

from ib_insync import IB,LimitOrder,OrderStatus,Trade,TradeLogEntry
import pytest

from paper_logic import sale_order_settled
from test_paper_profile import worker,position,fill


def native_tp(p,status='Submitted',filled=0,quantity=1):
    now=datetime.now(timezone.utc)
    p['contract'].secType='OPT'
    tp=Trade(p['contract'],LimitOrder('SELL',quantity,2.72,orderId=221,clientId=207),
             OrderStatus(status=status,filled=filled,remaining=quantity-filled),
             log=[TradeLogEntry(now,status,'')])
    p['tp']=tp
    return tp


def test_actual_wrapper_10148_is_not_a_broker_cancellation(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='open';tp=native_tp(p,'PendingCancel')
    ib=IB();ib.wrapper.clientId=207;ib.wrapper.trades[(207,221)]=tp
    ib.wrapper.error(221,10148,'Order cannot be cancelled, state: PendingCancel','')
    assert tp.isDone() and tp.orderStatus.status=='Cancelled'  # The library's actual bug.
    assert not sale_order_settled(tp)
    w.request_exit(p,'止盈')
    assert not w.orders and p['exit'] is None
    # Later true broker Filled callback precedes the execution detail.
    tp.orderStatus.status='Filled';tp.orderStatus.filled=1;tp.orderStatus.remaining=0
    tp.log.append(TradeLogEntry(datetime.now(timezone.utc),'Filled',''))
    w.request_exit(p,'止盈')
    assert not w.orders and not sale_order_settled(tp)
    tp.fills.append(fill(1,2.72,'SLD'))
    w.request_exit(p,'止盈')
    assert sale_order_settled(tp) and not w.orders
    now=datetime.now(timezone.utc)
    assert w.manage(p,{'closing':now+timedelta(hours=1)},now,'run')
    assert p['state']=='closed'


def test_true_partial_cancel_refreshes_before_selling_only_unsold_size(monkeypatch):
    w=worker(monkeypatch);p=position(3);p['state']='open'
    w.active={'QQQ':p}
    tp=native_tp(p,'Cancelled',filled=1,quantity=3);tp.fills.append(fill(1,2.72,'SLD'))
    calls=[]
    w.ib.reqExecutions=lambda f:calls.append('executions')
    w.ib.reqPositions=lambda:calls.append('positions')
    w.ib.reqAllOpenOrders=lambda:calls.append('orders')
    w.request_exit(p,'网页手动止损')
    assert calls==['executions','positions','orders']
    assert len(w.orders)==1 and w.orders[0].totalQuantity==2


def test_execution_arriving_during_refresh_prevents_second_sale(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='open';tp=native_tp(p,'Cancelled')
    def refreshed(f):
        tp.fills.append(fill(1,2.72,'SLD'));tp.orderStatus.filled=1
    w.ib.reqExecutions=refreshed
    w.request_exit(p,'网页手动止盈')
    assert not w.orders


def test_software_take_profit_does_not_cancel_working_native_tp(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='open';native_tp(p)
    p['ticker'].bid=1.5;p['ticker'].ask=1.51
    cancellations=[];w.ib.cancelOrder=lambda order:cancellations.append(order)
    now=datetime.now(timezone.utc)
    w.manage(p,{'closing':now+timedelta(hours=1)},now,'run')
    assert not w.orders and not cancellations


def test_pending_cancel_is_requested_once_and_never_creates_second_exit(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='open';tp=native_tp(p)
    cancellations=[]
    def cancel(order):
        cancellations.append(order);tp.orderStatus.status='PendingCancel'
    w.ib.cancelOrder=cancel
    w.request_exit(p,'网页手动止损');w.request_exit(p,'网页手动止损')
    assert len(cancellations)==1 and not w.orders


def test_filled_position_is_not_closed_while_another_sell_is_pending(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='exit_pending'
    tp=native_tp(p,'Filled',filled=1);tp.fills.append(fill(1,2.72,'SLD'))
    p['exit']=Trade(p['contract'],LimitOrder('SELL',1,2.77),OrderStatus(status='PreSubmitted'))
    now=datetime.now(timezone.utc)
    assert not w.manage(p,{'closing':now+timedelta(hours=1)},now,'run')
    assert p['state']!='closed' and not w.orders


def test_oversell_is_saved_for_review_instead_of_leaving_a_closed_record(monkeypatch):
    import paper_store as book
    from paper_worker import Worker
    w=worker(monkeypatch);p=position(1);p['state']='closed'
    p['entry']=Trade(p['contract'],LimitOrder('BUY',1,2.09,orderId=220),OrderStatus(status='Filled'),fills=[fill(1,2.09)])
    tp=native_tp(p,'Filled',filled=1);tp.fills.append(fill(1,2.72,'SLD'))
    p['exit']=Trade(p['contract'],LimitOrder('SELL',1,2.77,orderId=235),OrderStatus(status='Filled'),fills=[fill(1,2.77,'SLD')])
    saved=[];monkeypatch.setattr(book,'save_trade',lambda *args:saved.append(args))
    Worker.persist(w,p)
    assert p['state']=='needs_review' and w.reconciliation_required
    assert saved[0][1]=='needs_review' and saved[0][2]['remaining_quantity']==-1
    assert saved[0][2]['net_profit'] is None and len(saved[0][2]['orders'])==3


def test_unconfirmed_synthetic_cancellation_times_out_without_sending_sell(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['state']='open';tp=native_tp(p,'Cancelled')
    tp.log.append(TradeLogEntry(datetime.now(timezone.utc),'Cancelled','Error 10148',10148))
    p['sale_confirmation_since']=datetime.now(timezone.utc)-timedelta(seconds=16)
    with pytest.raises(RuntimeError,match='禁止补发卖单'):w.request_exit(p,'网页手动止损')
    assert not w.orders and w.reconciliation_required
