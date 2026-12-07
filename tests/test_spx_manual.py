"""Manual order regression checks. Broker calls are exclusively test doubles."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

import spx_manual_store as book
import spx_manual_worker as worker
from paper_calendar import NY

NOW = datetime(2026,11,12,10,30,tzinfo=NY)


def test_funding_import_preserves_connected_event_loop():
    import subprocess
    import sys
    result=subprocess.run([sys.executable,'-c',
        'import asyncio; loop=asyncio.new_event_loop(); asyncio.set_event_loop(loop); '
        'import broker_funding; assert asyncio.get_event_loop() is loop'],
        capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def contract(right='C'):
    return Obj(conId=123,symbol='SPX',secType='OPT',tradingClass='SPXW',currency='USD',
               multiplier='100',right=right,strike=7500.,lastTradeDateOrContractMonth='20261112')


def intent(action='BUY',right='C'):
    return dict(con_id=123,action=action,quantity=2,limit=2.5,account='U1234567',port=4001,
                expiry='20261112',right=right,strike=7500.)


@pytest.fixture
def ledger(tmp_path,monkeypatch):
    monkeypatch.setattr(book,'database_path',lambda:tmp_path/'orders.sqlite3')
    book.initialize()
    book.publish(dict(connected=True,account='U1234567',port=4001))
    return tmp_path


@pytest.mark.parametrize('right',['C','P'])
def test_exact_call_and_put_and_partial_exit(right):
    worker.order_guard(intent(right=right),contract(right),[(0,.05),(3,.1)],0,False,NOW)
    worker.order_guard(intent('SELL',right),contract(right),[(0,.05),(3,.1)],3,False,NOW)
    with pytest.raises(ValueError,match='可卖持仓'):
        worker.order_guard(intent('SELL',right),contract(right),[(0,.05)],1,False,NOW)


@pytest.mark.parametrize('changes',[
    {'quantity':0},{'quantity':1.5},{'quantity':True},{'limit':2.53},{'limit':float('nan')},
    {'limit':3.05},{'con_id':999},{'right':'P'},{'expiry':'20261113'},{'action':'SHORT'},
])
def test_order_validation(changes):
    with pytest.raises(ValueError):
        worker.order_guard({**intent(),**changes},contract(),[(0,.05),(3,.1)],2,False,NOW)


def test_session_and_order_conflicts():
    for when in [NOW.replace(hour=8),NOW.replace(hour=16),NOW+timedelta(days=1)]:
        with pytest.raises(ValueError):
            worker.order_guard(intent(),contract(),[(0,.05)],0,False,when)
    with pytest.raises(ValueError,match='挂单'):
        worker.order_guard(intent(),contract(),[(0,.05)],0,True,NOW)


def test_durable_deduplication_and_unknown_reservation(ledger):
    book.enqueue('order',intent(),'one')
    assert book.enqueue('order',intent(),'one')=='one'
    assert len(book.pending())==1
    with pytest.raises(ValueError,match='待处理'):
        book.enqueue('order',intent(),'two')
    book.finish('one','unknown','lost acknowledgement')
    with pytest.raises(ValueError,match='待处理'):
        book.enqueue('order',intent('SELL'),'two')
    book.finish('one','filled','done')
    assert book.enqueue('order',intent('SELL'),'two')=='two'


def test_stale_or_wrong_account_cannot_enqueue(ledger):
    with pytest.raises(ValueError,match='账户'):
        book.enqueue('order',{**intent(),'account':'U7654321'})
    with book.connect() as db:
        old=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()
        db.execute('UPDATE snapshot SET updated=?',(old,))
    with pytest.raises(ValueError,match='未就绪'):
        book.enqueue('order',intent())


def test_missing_ledger_read_is_side_effect_free(tmp_path,monkeypatch):
    path=tmp_path/'absent.sqlite3'
    monkeypatch.setattr(book,'database_path',lambda:path)
    assert book.read()==({},[])
    assert not path.exists()


def test_send_transport_failure_is_not_retried(ledger,monkeypatch):
    command_id=book.enqueue('order',intent(),'transport')
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    w.account='U1234567';w.port=4001;w.errors=[]
    w.ib=Mock();w.ib.placeOrder.side_effect=ConnectionError('lost transport')
    w.ib.whatIfOrder.return_value=Obj(warningText='')
    w.identity=Mock();w.sync=Mock();w.check_funds=Mock()
    w.watch=Mock(return_value=dict(contract=contract(),increments=[(0,.05)]))
    w.position_size=Mock(return_value=0);w.open_orders=Mock(return_value=[])
    w.fresh_quote=Mock(return_value=(2.45,2.5))
    monkeypatch.setattr(worker,'strategy_conflict',lambda account:False)
    monkeypatch.setattr(worker,'order_guard',lambda *args:None)
    w.commands();w.commands()
    assert w.ib.placeOrder.call_count==1
    assert book.unresolved()[0]['state']=='unknown'


def test_ui_preview_never_places_order_and_final_click_enqueues_once(ledger,monkeypatch):
    import spx_manual_ui as ui
    monkeypatch.setattr(ui,'session',lambda day:(datetime.now(NY)-timedelta(hours=1),datetime.now(NY)+timedelta(hours=1)))
    quote=dict(bid=2.45,ask=2.5,time=datetime.now(timezone.utc).isoformat())
    book.publish(dict(connected=True,account='U1234567',port=4001,quotes={'123':quote},
                      positions=[],orders=[],cash=5000,conflict=False))
    app=AppTest.from_string('''
import streamlit as st
import spx_manual_ui as ui
if 'hm_selected' not in st.session_state:
 st.session_state['hm_selected']=dict(con_id=123,expiry='20261112',strike=7500.,right='P',action='BUY',ticket_id='test')
ui.ticket()
''').run()
    assert not app.exception and not book.pending()
    app.number_input[0].set_value(2)
    app.number_input[1].set_value(2.4)
    next(b for b in app.button if b.label=='预览买入订单').click().run()
    assert not app.exception and not book.pending()
    quote['ask']=2.8
    book.publish(dict(connected=True,account='U1234567',port=4001,quotes={'123':quote},
                      positions=[],orders=[],cash=5000,conflict=False))
    app.run()
    assert app.number_input[1].value==2.4
    next(b for b in app.button if b.label=='确认发送买入限价单').click().run()
    assert not app.exception
    pending=book.pending()
    assert len(pending)==1 and pending[0]['payload']['right']=='P' and pending[0]['payload']['quantity']==2
    assert pending[0]['payload']['limit']==2.4
    app.run()
    assert len(book.pending())==1


def test_table_percent_colors_and_contract_buttons():
    from spx_heatmap_ui import table_html
    rows=[(7500,{'C':dict(con_id=123,oi=1200,oi_previous=1000,flow=100,flow_previous=200),
                 'P':dict(con_id=456,oi=0,oi_previous=0,flow=1,flow_previous=0)})]
    html=table_html(rows,'flow',7501,None,'20261112')
    assert 'change increase">+20.0%' in html
    assert 'change decrease">-50.0%' in html
    assert 'change unchanged">0.0%' in html
    assert 'data-con-id="123"' in html and 'data-right="P"' in html
    assert '买 Call' in html and '买 Put' in html


def test_funds_accept_current_gateway_ledger_tags():
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    w.account='U1234567';w.ib=Mock()
    w.ib.accountValues.return_value=[
        Obj(tag='$LEDGER-CashBalance',currency='USD',value='1234.56'),
        Obj(tag='$LEDGER-TotalCashBalance',currency='USD',value='1234.56'),
        Obj(tag='AvailableFunds',currency='EUR',value='900'),
    ]
    assert w.funds()==1234.56


def test_margin_manual_buy_uses_eur_funds_and_reserves_pending_buys():
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    w.account='U1234567';w.funding_mode='account_funds';w.ib=Mock()
    w.ib.accountValues.return_value=[Obj(tag='CashBalance',currency='USD',value='500')]
    w.ib.accountSummary.return_value=[
        Obj(account=w.account,tag='AvailableFunds',currency='EUR',value='2000'),
        Obj(account='U9999999',tag='AvailableFunds',currency='USD',value='1')]
    w.funding_quote=Obj(bid=1.08,ask=1.09,time=datetime.now(timezone.utc),marketDataType=1)
    w.open_orders=lambda:[]
    assert w.funds()==2160
    w.check_funds(2*(5.6*100+2))  # Screenshot: $1124 passes despite $500 cash.
    pending=Obj(order=Obj(action='BUY',orderType='LMT',lmtPrice=6.),
                contract=Obj(multiplier='100'),orderStatus=Obj(remaining=2))
    w.open_orders=lambda:[pending]
    with pytest.raises(ValueError,match='账户可用资金'):w.check_funds(1124)
    w.open_orders=lambda:[]
    w.funding_quote.time-=timedelta(seconds=20)
    with pytest.raises(ValueError,match='汇率'):w.check_funds(1124)
    w.funding_mode='usd_cash'
    with pytest.raises(ValueError,match='USD 现金'):w.check_funds(1124)


def test_changed_funding_mode_requires_new_preview(ledger):
    book.publish(dict(connected=True,account='U1234567',port=4001,funding_mode='account_funds'))
    with pytest.raises(ValueError,match='资金口径'):book.enqueue('order',intent())
    assert book.enqueue('order',{**intent(),'funding_mode':'account_funds'})


def test_recheck_funds_after_broker_preview_can_block_send(ledger,monkeypatch):
    book.publish(dict(connected=True,account='U1234567',port=4001,funding_mode='account_funds'))
    book.enqueue('order',{**intent(),'funding_mode':'account_funds'},'funding-recheck')
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    w.account='U1234567';w.port=4001;w.funding_mode='account_funds';w.errors=[]
    w.ib=Mock();w.ib.whatIfOrder.return_value=Obj(warningText='')
    w.identity=Mock();w.sync=Mock()
    w.check_funds=Mock(side_effect=[None,ValueError('可用资金变化')])
    w.watch=Mock(return_value=dict(contract=contract(),increments=[(0,.05)]))
    w.position_size=Mock(return_value=0);w.open_orders=Mock(return_value=[])
    w.fresh_quote=Mock(return_value=(2.45,2.5))
    monkeypatch.setattr(worker,'strategy_conflict',lambda account:False)
    monkeypatch.setattr(worker,'order_guard',lambda *args:None)
    w.commands()
    w.ib.whatIfOrder.assert_called_once()
    w.ib.placeOrder.assert_not_called()
    assert book.read()[1][0]['state']=='rejected'


def test_cancel_waits_for_broker_and_does_not_synthesize_completion():
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    trade=Obj(order=Obj(orderRef='zhm:one',clientId=book.CLIENT_ID,permId=42),
              orderStatus=Obj(status='PendingSubmit'))
    w.open_orders=lambda:[trade]
    w.ib=Mock()
    with pytest.raises(ValueError,match='等待券商'):
        w.cancel(dict(order_command='one'))
    w.ib.cancelOrder.assert_not_called()
    trade.orderStatus.status='Submitted'
    w.cancel(dict(order_command='one'))
    w.ib.cancelOrder.assert_called_once_with(trade.order)


def test_recovery_reconciles_partial_fill_and_cancel(ledger):
    book.enqueue('order',intent(),'partial')
    book.finish('partial','unknown','lost response')
    w=worker.ManualWorker.__new__(worker.ManualWorker)
    w.account='U1234567';w.ib=Mock()
    execution=Obj(execId='fill1',acctNumber=w.account,orderRef='zhm:partial',permId=99,shares=1,price=2.45)
    w.ib.fills.return_value=[Obj(execution=execution),Obj(execution=execution)]
    trade=Obj(order=Obj(orderRef='zhm:partial',account=w.account,totalQuantity=2,permId=99,orderId=7),
              orderStatus=Obj(status='Cancelled'))
    w.ib.trades.return_value=[trade]
    w.reconcile()
    _,commands=book.read()
    assert commands[0]['state']=='cancelled'
    assert commands[0]['broker']['filled']==1
    assert commands[0]['broker']['remaining']==1
    assert commands[0]['broker']['average']==2.45
    late=Obj(execId='fill2',acctNumber=w.account,orderRef='zhm:partial',permId=99,shares=1,price=2.5)
    w.ib.fills.return_value.append(Obj(execution=late))
    w.reconcile()
    _,commands=book.read()
    assert commands[0]['state']=='filled'
    assert commands[0]['broker']['filled']==2
    assert commands[0]['broker']['remaining']==0


def test_active_orders_partial_cancel_queues_only_selected_order(ledger,monkeypatch):
    import spx_manual_ui as ui
    order=dict(con_id=123,strike=7500,right='C',action='BUY',quantity=3,limit=2.5,
               status='Submitted',filled=1,remaining=2,owned=True,command_id='one',perm_id=321,order_id=5)
    book.publish(dict(connected=True,account='U1234567',port=4001,orders=[order]))
    app=AppTest.from_string('import spx_manual_ui as ui\nui.active_orders()').run()
    button=next(b for b in app.button if b.label=='撤单（剩余 2 张）')
    assert not button.disabled
    monkeypatch.setattr(ui.st,'rerun',lambda **kwargs:None)
    button.click().run()
    assert not app.exception
    pending=book.pending()
    assert len(pending)==1 and pending[0]['kind']=='cancel'
    assert pending[0]['payload']==dict(order_command='one',account='U1234567',port=4001)
    app.run()
    assert next(b for b in app.button if b.label=='撤单处理中…').disabled
    assert len(book.pending())==1


@pytest.mark.parametrize('owned,status,connected',[
    (False,'Submitted',True),(True,'PendingCancel',True),
    (True,'PendingSubmit',True),(True,'Submitted',False)])
def test_active_orders_disables_unsafe_cancel(ledger,owned,status,connected):
    order=dict(con_id=123,strike=7500,right='P',action='SELL',quantity=2,limit=2.5,
               status=status,filled=0,remaining=2,owned=owned,command_id='two',perm_id=321,order_id=5)
    book.publish(dict(connected=connected,account='U1234567',port=4001,orders=[order]))
    app=AppTest.from_string('import spx_manual_ui as ui\nui.active_orders()').run()
    assert not app.exception
    assert app.button[0].disabled
    assert not book.pending()


@pytest.mark.parametrize('perm_ids',[(101,102),(0,0),(101,101)])
def test_external_orders_with_shared_api_ids_render_without_cancel_access(ledger,perm_ids):
    order=dict(con_id=123,strike=7500,right='P',action='SELL',quantity=2,limit=2.5,
               status='Submitted',filled=0,remaining=2,owned=False,command_id='',order_id=0)
    orders=[dict(order,perm_id=p) for p in perm_ids]
    book.publish(dict(connected=True,account='U1234567',port=4001,orders=orders))
    app=AppTest.from_string('import spx_manual_ui as ui\nui.active_orders()').run()
    assert not app.exception
    assert len(app.button)==2 and all(b.disabled for b in app.button)
    assert len({b.key for b in app.button})==2
    assert not book.pending()
