from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from spx_order_display import OrderDisplay, identity
from spx_manual_worker import ManualWorker
import spx_manual_store as book


def row(perm=1,status='Submitted'):
    return dict(perm_id=perm,command_id='',order_id=0,con_id=1,status=status)


def test_cancelled_retained_ten_seconds_history_remains():
    display=OrderDisplay();order=row()
    display.update([order],{},100)
    shown,history=display.update([],{identity(order):'Cancelled'},101)
    assert shown[0]['status']=='Cancelled' and shown[0]['display_finished']
    assert display.update([],{},110)[0]
    shown,history=display.update([],{},111)
    assert shown==[] and len(history)==1
    assert history[0]['finished_seconds']==101


def test_absent_order_is_not_claimed_cancelled_and_reappearance_restores():
    display=OrderDisplay();order=row()
    display.update([order],{},100)
    shown,_=display.update([],{identity(order):'Submitted'},101)
    assert shown[0]['status']=='不再挂单（券商列表已核对）'
    shown,history=display.update([order],{},120)
    assert shown==[order] and not history


@pytest.mark.parametrize('status',['Submitted','PreSubmitted','PendingCancel','PendingSubmit'])
def test_no_time_limit_for_still_active_or_pending_orders(status):
    display=OrderDisplay();order=row(status=status)
    display.update([order],{},100)
    assert display.update([order],{},10000)==([order],[])


def test_external_orders_use_successful_response_not_stale_open_trades():
    w=ManualWorker.__new__(ManualWorker);w.account='U1'
    stale=Obj(order=Obj(account='U1',clientId=4),isDone=lambda:False)
    own=Obj(order=Obj(account='U1',clientId=book.CLIENT_ID))
    w.ib=Mock();w.ib.openTrades.return_value=[stale,own]
    w.display_orders=[]
    assert w.display_open_orders()==[own]
    w.display_orders=[stale]
    assert w.display_open_orders()==[stale,own]
    # A timed-out read must not replace a previously successful result with [].
    w.identity=Mock();w.ib.reqAllOpenOrders.side_effect=TimeoutError
    with pytest.raises(TimeoutError):w.sync()
    assert w.display_orders==[stale]
