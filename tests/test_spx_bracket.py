from datetime import datetime,timedelta,timezone
from itertools import count
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

import spx_manual_store as book
import spx_manual_worker as worker
from spx_bracket import build_bracket,validate_exits,VERSION
from paper_calendar import NY


def payload(**updates):
    p=dict(con_id=123,action='BUY',quantity=2,limit=2.5,account='U1234567',port=4001,
           expiry='20261112',right='C',strike=7500.,
           exits=dict(take_profit=3.,stop_trigger=2.,stop_limit=1.9))
    return {**p,**updates}


@pytest.fixture
def ledger(tmp_path,monkeypatch):
    monkeypatch.setattr(book,'database_path',lambda:tmp_path/'brackets.sqlite3')
    book.initialize()
    book.publish(dict(connected=True,account='U1234567',port=4001,bracket_version=VERSION))


def test_bracket_native_parent_oca_and_last_child_transmit():
    legs=build_bracket(payload(),'b',count(20).__next__)
    p,tp,sl=[leg[2] for leg in legs]
    assert [o.transmit for o in (p,tp,sl)]==[False,False,True]
    assert [o.orderType for o in (p,tp,sl)]==['LMT','LMT','STP LMT']
    assert [o.action for o in (p,tp,sl)]==['BUY','SELL','SELL']
    assert tp.parentId==sl.parentId==p.orderId==20
    assert tp.ocaType==sl.ocaType==2 and tp.ocaGroup==sl.ocaGroup=='zhm:b'
    assert sl.lmtPrice==1.9 and sl.auxPrice==2 and sl.triggerMethod==4
    assert all(o.totalQuantity==2 and o.tif=='DAY' and not o.outsideRth for o in (p,tp,sl))
    assert len({o.orderRef for o in (p,tp,sl)})==3
    assert legs[1][1]['parent_command']=='b' and 'exits' not in legs[1][1]


@pytest.mark.parametrize('exits',[dict(take_profit=3.),dict(stop_trigger=2.,stop_limit=1.9)])
def test_single_attached_exit_transmits_only_after_parent(exits):
    legs=build_bracket(payload(exits=exits),'one',count(10).__next__)
    assert len(legs)==2 and not legs[0][2].transmit and legs[1][2].transmit


@pytest.mark.parametrize('exits',[
    {},dict(take_profit=2.5),dict(take_profit=float('nan')),dict(take_profit=True),
    dict(stop_trigger=2.),dict(stop_limit=2.),dict(stop_trigger=2.,stop_limit=2.1),
    dict(stop_trigger=2.5,stop_limit=2.),dict(stop_trigger=2.,stop_limit=0.),
    dict(take_profit=3.05),dict(trailing=2.),
])
def test_exit_validation_rejects_invalid_prices_relations_and_ticks(exits):
    with pytest.raises(ValueError):validate_exits(payload(exits=exits),[(0,.05),(3,.1)])


def test_sell_cannot_attach_new_sell_exits():
    with pytest.raises(ValueError):validate_exits(payload(action='SELL'))


def test_old_worker_rejects_bracket_without_silently_sending_plain_buy(ledger):
    book.publish(dict(connected=True,account='U1234567',port=4001))
    with pytest.raises(ValueError,match='后台'):book.enqueue('order',payload())
    assert not book.pending()


def test_all_leg_intents_are_atomic_and_reserve_contract(ledger):
    book.enqueue('order',payload(),'atomic')
    legs=build_bracket(payload(),'atomic',count(1).__next__)
    book.prepare_bracket('atomic',legs)
    rows=book.unresolved()
    assert len(rows)==3 and all(r['state']=='sending' for r in rows)
    with pytest.raises(ValueError,match='重复'):book.prepare_bracket('atomic',legs)
    book.finish('atomic','filled','done')
    with pytest.raises(ValueError,match='待处理'):book.enqueue('order',payload(action='SELL',exits=None))


def mock_worker(monkeypatch):
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    w.account='U1234567';w.port=4001;w.errors=[]
    w.ib=Mock();w.ib.client.getReqId.side_effect=count(1).__next__
    w.ib.whatIfOrder.return_value=Obj(warningText='')
    w.identity=Mock();w.sync=Mock();w.check_funds=Mock()
    w.watch=Mock(return_value=dict(contract=Obj(conId=123),increments=[(0,.05)],order_types={'LMT','STPLMT'}))
    w.position_size=Mock(return_value=0);w.open_orders=Mock(return_value=[])
    w.fresh_quote=Mock(return_value=(2.45,2.5))
    w.trade_record=Mock(return_value=dict(status='PendingSubmit',filled=0,remaining=2))
    monkeypatch.setattr(worker,'strategy_conflict',lambda account:False)
    monkeypatch.setattr(worker,'order_guard',lambda *args:None)
    return w


@pytest.mark.parametrize('failure',[1,2,3])
def test_transport_failure_at_each_leg_is_unknown_never_replayed(ledger,monkeypatch,failure):
    book.enqueue('order',payload(),'lost')
    w=mock_worker(monkeypatch)
    w.ib.placeOrder.side_effect=[Mock()]*(failure-1)+[ConnectionError('lost')]
    w.commands();w.commands()
    assert w.ib.placeOrder.call_count==failure
    assert w.ib.cancelOrder.call_count==3
    assert len(book.unresolved())==3
    assert all(row['state']=='unknown' for row in book.unresolved())


def test_broker_preflight_failure_sends_no_leg(ledger,monkeypatch):
    book.enqueue('order',payload(),'bad')
    w=mock_worker(monkeypatch);w.ib.whatIfOrder.return_value=Obj(warningText='margin')
    w.commands()
    w.ib.placeOrder.assert_not_called()
    assert len(book.read()[1])==1 and book.read()[1][0]['state']=='rejected'


def test_contract_without_confirmed_stop_limit_support_sends_nothing(ledger,monkeypatch):
    book.enqueue('order',payload(),'unsupported')
    w=mock_worker(monkeypatch);w.watch.return_value['order_types']={'LMT'}
    w.commands()
    w.ib.placeOrder.assert_not_called()
    assert book.read()[1][0]['state']=='rejected'


def test_success_tracks_each_leg_and_does_not_repeat(ledger,monkeypatch):
    book.enqueue('order',payload(),'ok');w=mock_worker(monkeypatch)
    w.commands();w.commands()
    assert w.ib.placeOrder.call_count==3 and len(book.unresolved())==3
    assert not w.bracket_alerts()
    book.finish('ok','working','partial',dict(filled=1,remaining=1))
    assert any('未全部成交' in a for a in w.bracket_alerts())
    book.finish('ok~sl','rejected','IB rejected',dict(filled=0))
    assert any('不能视为' in a for a in w.bracket_alerts())
    book.finish('ok','filled','filled',dict(filled=2))
    book.finish('ok~tp','filled','filled',dict(filled=2))
    book.finish('ok~sl','cancelled','oca',dict(filled=0))
    assert not w.bracket_alerts()


def test_oca_resized_child_uses_actual_broker_quantity_and_can_cancel(ledger):
    book.enqueue('order',payload(),'resize')
    book.prepare_bracket('resize',build_bracket(payload(),'resize',count(1).__next__))
    w=worker.ManualWorker.__new__(worker.ManualWorker);w.account='U1234567';w.ib=Mock()
    order=Obj(orderRef='zhm:resize~sl',account=w.account,totalQuantity=1,permId=42,orderId=3,clientId=book.CLIENT_ID)
    execution=Obj(execId='one',acctNumber=w.account,orderRef=order.orderRef,permId=42,shares=1,price=1.95)
    trade=Obj(order=order,orderStatus=Obj(status='Filled'))
    w.ib.trades.return_value=[trade];w.ib.fills.return_value=[Obj(execution=execution)]
    w.reconcile()
    child=next(r for r in book.read()[1] if r['id']=='resize~sl')
    assert child['state']=='filled' and child['broker']['filled']==1 and child['broker']['remaining']==0
    trade.orderStatus.status='PreSubmitted';w.open_orders=lambda:[trade]
    w.cancel(dict(order_command='resize~sl'))
    w.ib.cancelOrder.assert_called_once_with(order)


def test_bracket_preview_is_explicit_and_only_confirmation_queues(ledger,monkeypatch):
    import spx_manual_ui as ui
    monkeypatch.setattr(ui,'session',lambda day:(datetime.now(NY)-timedelta(hours=1),datetime.now(NY)+timedelta(hours=1)))
    book.publish(dict(connected=True,account='U1234567',port=4001,bracket_version=VERSION,
        quotes={'123':dict(bid=2.45,ask=2.5,time=datetime.now(timezone.utc).isoformat(),increments=[(0,.05),(3,.1)])},
        positions=[],orders=[],cash=5000,conflict=False))
    app=AppTest.from_string('''
import streamlit as st
import spx_manual_ui as ui
st.session_state.setdefault('hm_selected',dict(con_id=123,expiry='20261112',strike=7500.,right='C',action='BUY',ticket_id='bracket'))
ui.ticket()
''').run()
    assert not app.exception
    app.checkbox[0].check();app.checkbox[1].check()
    app.number_input[2].set_value(3.);app.number_input[3].set_value(2.);app.number_input[4].set_value(1.9)
    next(b for b in app.button if b.label=='预览买入订单').click().run()
    assert not app.exception and not book.pending()
    next(b for b in app.button if b.label=='确认发送买入及关联止盈止损单').click().run()
    assert not app.exception
    assert len(book.pending())==1
    assert book.pending()[0]['payload']['exits']==payload()['exits']
