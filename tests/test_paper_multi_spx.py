"""Multiple SPX lots: fake broker positions, real sizing, controls and SQLite."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pandas as pd
import pytest
from ib_insync import LimitOrder

import paper_store as book
from paper_profile_worker import ProfileWorker
from test_paper_profile import worker, position, trade, fill
from test_replay import combo


def lot(tid, qty=1, cid=10):
    p=position(qty)
    p.update(id=tid,symbol='SPX',state='open',combo=combo('SPX'))
    p['contract']=NS(conId=cid,symbol='SPX',localSymbol=f'SPXW TEST {cid}')
    p['ticker'].bid=3.;p['ticker'].ask=3.1
    p['entry']=trade(qty,3.,fee=float(qty))
    p['entry_limit']=3.
    return p


def multi_worker(monkeypatch,tmp_path=None):
    w=worker(monkeypatch,tmp_path)
    del w.position,w.busy
    w.config['execution_settings']['quantity_policy']={'mode':'fixed','quantity':1}
    w.ib.openTrades=lambda:[]
    w.actual={}
    w.ib.positions=lambda:[NS(account=w.account,contract=NS(conId=cid,symbol='SPX'),position=q)
                           for cid,q in w.actual.items() if q]
    w.cancelled_quotes=[]
    w.ib.cancelMktData=lambda c:w.cancelled_quotes.append(c.conId)
    return w


def test_second_spx_entry_keeps_first_lot_and_reserves_both_pending_orders(monkeypatch,tmp_path):
    w=multi_worker(monkeypatch,tmp_path)
    first=lot('first',qty=2);w.active={'first':first};w.actual={10:2}
    now=datetime.now(timezone.utc);boundary=pd.Timestamp(now).floor('min')
    feed=dict(opening=now-timedelta(hours=1),closing=now+timedelta(hours=1))
    w.contract=lambda *args:(first['contract'],first['ticker'],.05,[])
    monkeypatch.setattr('paper_profile_worker.underlying_spot',lambda *args:7500.)
    w.enter('SPX',combo('SPX'),boundary,feed,manual=True)
    assert len(w.active)==2 and w.active['first'] is first
    assert len(w.orders)==1 and w.orders[0].totalQuantity==1
    pending=next(p for p in w.active.values() if p is not first)
    assert pending['id'] in w.active and pending['entry'] is not first['entry']
    w.enter('SPX',combo('SPX'),boundary+pd.Timedelta(minutes=1),feed,manual=True)
    assert len(w.active)==3 and len(w.orders)==2
    # Cash is below $2,000 after reserving two new lots, yet equity is still ~3,000.
    state=w.ledger()
    assert state['available_cash']<2000<state['equity']
    assert state['reserved']==pytest.approx(2+2*(310+2))
    assert len(book.dashboard()[1])==2


def test_equity_floor_stops_new_spx_despite_large_broker_cash(monkeypatch):
    w=multi_worker(monkeypatch);p=lot('first',qty=6)
    p['ticker'].bid=1.;p['ticker'].ask=1.1
    w.active={'first':p};w.actual={10:6}
    assert w.ledger()['equity']<2000
    w.contract=lambda *args:pytest.fail('No selection below equity floor')
    now=datetime.now(timezone.utc)
    w.enter('SPX',combo('SPX'),pd.Timestamp(now),dict(opening=now-timedelta(hours=1),closing=now+timedelta(hours=1)),manual=True)
    assert not w.orders and '低于$2000' in w.logs[-1]


def test_same_contract_close_sells_only_selected_lot_and_preserves_other_tp(monkeypatch):
    w=multi_worker(monkeypatch);a=lot('a',1);b=lot('b',2)
    w.active={'a':a,'b':b};w.actual={10:3}
    b['tp']=trade(done=False);b['tp'].order.totalQuantity=2
    w.request_exit(a,'网页手动止盈')
    assert len(w.orders)==1 and w.orders[0].totalQuantity==1
    assert w.orders[0].orderRef=='zday:a:exit'
    assert b['exit'] is None and not b['tp'].isDone()
    a['exit'].fills=[fill(1,3.2,'SLD')];a['exit'].done=True;w.actual={10:2}
    assert w.position(a)==0 and w.position(b)==2
    w.request_exit(a,'网页手动止盈')
    assert len(w.orders)==1


def test_tp_fill_during_reconciliation_never_sells_sibling_lot(monkeypatch):
    from test_paper_exit_race import native_tp
    w=multi_worker(monkeypatch);a=lot('a');b=lot('b')
    w.active={'a':a,'b':b};w.actual={10:2}
    tp=native_tp(a,'Cancelled')
    def race(_):
        tp.fills.append(fill(1,3.2,'SLD'));tp.orderStatus.filled=1;w.actual={10:1}
    w.ib.reqExecutions=race
    w.request_exit(a,'网页手动止损')
    assert not w.orders and b['exit'] is None and w.position(b)==1


def test_external_spx_position_or_order_blocks_new_entries(monkeypatch):
    w=multi_worker(monkeypatch);p=lot('a');w.active={'a':p};w.actual={10:1}
    assert not w.entry_blocked('SPX')
    w.actual={10:2}
    with pytest.raises(RuntimeError,match='持仓与本会话'):w.entry_blocked('SPX')
    w.actual={10:1}
    w.ib.openTrades=lambda:[NS(contract=p['contract'],isDone=lambda:False)]
    with pytest.raises(RuntimeError,match='非本会话'):w.entry_blocked('SPX')
    p['entry'].contract=p['contract'];w.ib.openTrades=lambda:[p['entry']]
    assert not w.entry_blocked('SPX')


def test_shared_quotes_survive_closing_one_lot_and_release_when_all_done(monkeypatch):
    w=multi_worker(monkeypatch);a=lot('a');b=lot('b');b['ticker']=a['ticker']
    w.active={'a':a,'b':b}
    w.ib.reqMktData=lambda c:pytest.fail('Must reuse the shared subscription')
    assert w.option_ticker(a['contract']) is a['ticker']
    a['state']='closed';w.release_quote(a['contract'])
    assert not w.cancelled_quotes
    b['state']='closed';w.release_quote(b['contract'])
    assert w.cancelled_quotes==[10]


def test_late_entry_recovers_own_id_beside_existing_same_contract(monkeypatch):
    w=multi_worker(monkeypatch);a=lot('a');b=lot('b')
    a['state']='cancelled';a['entry'].fills=[]
    w.active={'b':b};w.completed=[a];w.actual={10:1}
    a['entry'].fills=[fill(1,3.)];w.actual={10:2}
    w.reconcile_late_entries(datetime.now(timezone.utc))
    assert set(w.active)=={'a','b'} and not w.completed
    assert a['ticker'] is b['ticker'] and a['late_entry_fill']
    assert w.position(a)==w.position(b)==1


def test_old_sessions_and_other_symbols_still_allow_only_one_lot(monkeypatch):
    w=multi_worker(monkeypatch);w.active={'QQQ':position(1)}
    assert w.entry_blocked('QQQ')
    w.config.pop('allow_spx_multiple_entries')
    w.active={'SPX':lot('old')}
    assert w.entry_blocked('SPX')


def test_queued_controls_target_independent_spx_lots_and_prevent_same_minute_buy(monkeypatch,tmp_path):
    w=multi_worker(monkeypatch,tmp_path);book.status(w.sid,'running','test')
    now=datetime.now(timezone.utc);minute=now.replace(second=0,microsecond=0)
    first_id=book.reserve(w.sid,'SPX',(minute-timedelta(minutes=1)).isoformat(),combo('SPX'))
    second_id=book.reserve(w.sid,'SPX',minute.isoformat(),combo('SPX'))
    a=lot(first_id);b=lot(second_id);w.active={first_id:a,second_id:b};w.actual={10:2}
    for p in (a,b):book.save_trade(p['id'],'open',{})
    w.feeds={'SPX':{}};w.last={}
    with pytest.raises(ValueError,match='每分钟最多一笔'):
        book.enqueue(w.sid,'buy',dict(symbol='SPX',combo_id=combo('SPX')['id']))
    book.enqueue(w.sid,'close',dict(symbol='SPX',trade_id=second_id,intent='take_profit'))
    book.enqueue(w.sid,'close',dict(symbol='SPX',trade_id=first_id,intent='stop_loss'))
    with pytest.raises(ValueError,match='操作在处理'):
        book.enqueue(w.sid,'close',dict(symbol='SPX',trade_id=first_id))
    w.web_commands(now,'run')
    assert len(w.orders)==2
    assert [o.orderRef for o in w.orders]==[f'zday:{second_id}:exit',f'zday:{first_id}:exit']
    assert a['reason']=='网页手动止损' and b['reason']=='网页手动止盈'


def test_an_order_cannot_sell_more_than_its_lot_even_when_aggregate_is_larger(monkeypatch):
    w=multi_worker(monkeypatch);a=lot('a');b=lot('b',3)
    w.active={'a':a,'b':b};w.actual={10:4}
    with pytest.raises(RuntimeError,match='卖出张数'):
        w.place(a['contract'],LimitOrder('SELL',2,3.,orderRef='zday:a:exit'))
    assert not w.orders
