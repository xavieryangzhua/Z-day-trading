from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
import copy

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from ib_insync import LimitOrder

import paper_profile as profile
import paper_store as book
import replay_parameters as params
import replay_preferences
import store
from paper_profile_worker import ProfileWorker
from test_replay import combo


def settings():
    return dict(symbols=['QQQ','NVDA','SPX'],threshold_mode='percent',take_profit=25.,stop_loss=20.,
        strategy_exit=True,stop_loss_exempt_fixed_minutes=[10,30],symbol_quantity_caps={'NVDA':1},
        quantity_policy={**params.DEFAULT_QUANTITY,'all_in_return':100.,'tier_return':80.,'tier_win':70.,
                         'base_filter':True,'base_return':40.,'base_win':60.},use_specific_exits=False,
        execution_overrides={'symbols':{},'buys':{},'combinations':{}})


def fill(qty,price,side='BOT',fee=None):
    return NS(execution=NS(shares=qty,price=price,side=side,execId='test',time=datetime.now(timezone.utc)),
              commissionReport=NS(execId='test' if fee is not None else '',commission=fee if fee is not None else float('nan')))


def trade(qty=0,price=1.,side='BOT',done=True,fee=None):
    from ib_insync import TradeLogEntry
    t=NS(fills=[fill(qty,price,side,fee)] if qty else [],done=done,order=NS(totalQuantity=qty),orderStatus=NS(status='Filled' if done else 'Submitted',avgFillPrice=price,filled=qty),log=[])
    t.filled=lambda:sum(f.execution.shares for f in t.fills)
    def is_done():
        # Fake broker cancellation acknowledgements used by these unit tests.
        if t.done and t.orderStatus.status=='Submitted':t.orderStatus.status='Cancelled'
        t.orderStatus.filled=t.filled()
        if t.done and (not t.log or t.log[-1].status!=t.orderStatus.status):
            t.log.append(TradeLogEntry(datetime.now(timezone.utc),t.orderStatus.status,''))
        return t.done
    t.isDone=is_done
    t.order.trade=t
    return t


def worker(monkeypatch,tmp_path=None):
    now=datetime.now(timezone.utc)
    w=object.__new__(ProfileWorker)
    w.config=profile.build(settings(),[combo(),combo('NVDA'),combo('SPX')])
    w.sid='session';w.account='DU123';w.date=now.astimezone(profile.NY).date()
    w.active={};w.completed=[];w.feeds={};w.logs=[];w.log=w.logs.append;w.persist=lambda p:None
    orders=[]
    def placed(c,o):
        orders.append(o);t=trade(done=False);t.order=o;o.trade=t;return t
    w.ib=NS(accountValues=lambda:[NS(account='DU123',currency='USD',tag='CashBalance',value='1000000')],
        accountSummary=lambda a:[],reqAllOpenOrders=lambda:None,reqPositions=lambda:None,reqExecutions=lambda f:[],placeOrder=placed,
        cancelOrder=lambda o:setattr(o.trade,'done',True),cancelMktData=lambda c:None,sleep=lambda n:None)
    w.orders=orders;w.guard=lambda c:None;w.busy=lambda s:False
    w.entry_window=lambda *a:True
    from paper_logic import sale_trades
    w.position=lambda p:profile.fill_summary(p['entry'])['quantity']-sum(profile.fill_summary(t)['quantity'] for t in sale_trades(p))
    w.raw=lambda feed:pd.DataFrame(index=pd.DatetimeIndex([],tz=profile.NY))
    if tmp_path is not None:
        monkeypatch.setattr(store,'HOME',tmp_path)
        w.sid=book.new_session(w.config)
    return w


def position(qty=3,done=True):
    now=datetime.now(timezone.utc)
    return dict(symbol='QQQ',contract=NS(conId=1,symbol='QQQ',localSymbol='TEST CALL'),ticker=NS(bid=1.,ask=1.,marketDataType=1,time=now),
        requested_quantity=qty,quantity=qty,entry_limit=1.,entry=trade(qty,done=done),tp=None,exit=None,state='entry_pending',
        created=now,reason='',boundary=pd.Timestamp(now).floor('min'),last_exit_bar=None,
        execution_settings=params.resolve(settings(),combo(minutes=30)),combo=combo(minutes=30),
        stop_loss_exempt=True,tick=.01,rules=[],id='test')


@pytest.mark.parametrize('stamp,expected',[
    ('2026-11-02 13:59:59',['QQQ','MU']),
    ('2026-11-02 14:00:00',['SPX']),
    ('2026-11-02 15:58:59',['SPX']),
    ('2026-11-02 15:59:00',[])])
def test_monitoring_follows_entry_window_without_idle_stock_heartbeats(monkeypatch,stamp,expected):
    w=worker(monkeypatch)
    w.entry_window=ProfileWorker.entry_window.__get__(w)
    now=pd.Timestamp(stamp,tz=profile.NY).to_pydatetime()
    feed=dict(opening=now.replace(hour=9,minute=30,second=0),closing=now.replace(hour=16,minute=0,second=0))
    w.feeds={s:feed for s in ('QQQ','MU','SPX')}
    entries,monitored=w.monitoring_feeds(now,'run')
    assert list(entries)==list(monitored)==expected
    w.active={'MU':{'symbol':'MU'}}
    entries,monitored=w.monitoring_feeds(now,'run')
    assert list(entries)==expected and 'MU' in monitored
    entries,monitored=w.monitoring_feeds(now,'stop')
    assert not entries and list(monitored)==['MU']


def test_profile_build_validation_and_no_replay_date():
    cfg=profile.build(settings(),[combo()]);book.validate(cfg)
    assert 'dates' not in cfg and cfg['execution_settings']['quantity_policy']['base_return']==40
    assert cfg['initial_cash']==3000 and cfg['equity_floor']==2000 and cfg['take_profit']==.25
    for change in ({'port':4001},{'trade_date':'2026-01-01'},{'initial_cash':1000000},{'entry_type':'MKT'}, {'fee_estimate_per_side':0}):
        with pytest.raises(ValueError):book.validate({**cfg,**change})
    cfg['execution_settings']['symbol_quantity_caps']={'QQQ':0}
    with pytest.raises(ValueError):book.validate(cfg)


def test_fill_ledger_estimated_and_actual_fees():
    assert profile.fill_summary(trade(3,2.))=={'quantity':3,'cash':600.,'fees':3.,'fees_confirmed':False}
    assert profile.fill_summary(trade(3,2.,fee=5.))['fees']==5
    with pytest.raises(RuntimeError):profile.fill_summary(trade(.5))


def test_packed_session_preserves_frozen_documents_and_light_controls(monkeypatch,tmp_path):
    import json,ui_data
    monkeypatch.setattr(store,'HOME',tmp_path)
    cfg=profile.build(settings(),[combo(),combo('NVDA')]);before=copy.deepcopy(cfg)
    packed=profile.pack(cfg)
    assert cfg==before and 'buy' not in packed['combos'][0]
    assert profile.unpack(packed)==cfg
    sid=book.new_session(cfg)
    assert book.session(sid)['config']==cfg and ui_data.paper_session()['config']==cfg
    assert book.desired(sid)=='run'
    book.control(sid,'stop');assert book.desired(sid)=='stop'
    with book.connect() as db:
        raw=json.loads(db.execute('SELECT config FROM sessions WHERE id=?',(sid,)).fetchone()[0])
    assert set(raw['buy_catalog'])=={'b'}


def test_start_freezes_execution_code_and_worker_rejects_changed_code(monkeypatch,tmp_path):
    import paper_control
    monkeypatch.setattr(store,'HOME',tmp_path)
    cfg=profile.build(settings(),[combo()])
    monkeypatch.setattr(book,'candidates',lambda mode=None:cfg['combos'])
    monkeypatch.setattr(profile,'code_snapshot',lambda:{'test':'one'})
    launches=[]
    monkeypatch.setattr(paper_control.subprocess,'Popen',lambda *a,**k:launches.append(a))
    sid=paper_control.start(cfg)
    stored=book.session(sid)['config']
    assert len(launches)==1 and stored['execution_code']=={'test':'one'} and stored['web_controls']==4
    w=object.__new__(ProfileWorker);w.config=stored
    monkeypatch.setattr(profile,'code_snapshot',lambda:{'test':'two'})
    with pytest.raises(ValueError,match='代码已改变'):w.setup()


def test_allocation_ignores_million_dollar_paper_balance_and_reserves_pending(monkeypatch):
    w=worker(monkeypatch);p=position(3,done=False);p['entry']=trade(done=False)
    w.active={'QQQ':p}
    ledger=w.ledger()
    assert ledger['equity']==3000 and ledger['available_cash']==2694
    p['entry'].fills=[fill(1,1.)]
    ledger=w.ledger()
    assert ledger['available_cash']==2694 and ledger['equity']==2999
    p['entry'].done=True
    assert w.ledger()['available_cash']==2898  # Remaining entry quantity was cancelled.
    p['ticker'].time-=timedelta(minutes=1)
    with pytest.raises(ValueError,match='新鲜'):w.ledger()


def test_allocation_reconciles_partial_sales_and_confirmed_fees(monkeypatch):
    w=worker(monkeypatch);p=position(3);p['entry']=trade(3,1.,fee=3.)
    p['tp']=trade(1,1.1,'SLD',fee=1.,done=False);p['ticker'].bid=.9
    w.active={'QQQ':p}
    assert w.ledger()['cash']==2806
    assert w.ledger()['equity']==2986
    assert w.ledger()['available_cash']==2804


def test_risk_per_field_units_exemption_and_realized_partial_profit():
    c=combo(minutes=30);cfg=settings()
    resolved=params.resolve(cfg,c)
    assert profile.risk_reason(resolved,100,50,1,2,c['sell']['implementation']) is None
    cfg['use_specific_exits']=True
    cfg['execution_overrides']['combinations'][c['id']]={'stop_loss':{'mode':'dollars','value':30}}
    resolved=params.resolve(cfg,c)
    assert profile.risk_reason(resolved,100,80,2,4,c['sell']['implementation'])=='软件止损'
    assert profile.risk_reason(resolved,100,80,2,4,c['sell']['implementation'],realized_net=30) is None
    assert profile.risk_reason(resolved,100,125,2,4,c['sell']['implementation'])=='止盈'
    assert resolved['sources']['stop_loss'].startswith('combinations:')


def test_real_entry_uses_limit_cash_and_symbol_caps(monkeypatch,tmp_path):
    w=worker(monkeypatch,tmp_path);now=datetime.now(timezone.utc)
    w.config['execution_settings']['quantity_policy']={'mode':'all_in'}
    w.contract=lambda s,f,n:(NS(conId=1 if s=='QQQ' else 2,symbol=s,localSymbol=s+' CALL'),NS(bid=1.,ask=1.,marketDataType=1,time=now),.01,[])
    monkeypatch.setattr('paper_profile_worker.underlying_spot',lambda *a:100.)
    feed={'opening':now-timedelta(hours=1),'closing':now+timedelta(hours=1)}
    w.enter('QQQ',combo(),pd.Timestamp(now).floor('min'),feed,manual=True)
    assert w.orders[0].totalQuantity==29 and w.orders[0].orderType=='LMT'
    assert w.orders[0].lmtPrice==1
    w.enter('NVDA',combo('NVDA'),pd.Timestamp(now).floor('min'),feed,manual=True)
    assert len(w.orders)==1  # Pending QQQ order reserves the allocation.
    w.active['QQQ']['entry'].done=True
    w.enter('NVDA',combo('NVDA'),pd.Timestamp(now).floor('min'),feed,manual=True)
    assert w.orders[-1].totalQuantity==1


def test_equity_floor_and_base_gate_never_submit(monkeypatch,tmp_path):
    w=worker(monkeypatch,tmp_path);now=datetime.now(timezone.utc)
    w.contract=lambda *a:pytest.fail('no contract request below equity floor')
    p=position(15);p['entry']=trade(15,1.,fee=15.);p['exit']=trade(15,.2,'SLD',fee=15.)
    w.completed=[p]
    w.enter('QQQ',combo(),pd.Timestamp(now).floor('min'),{'opening':now-timedelta(hours=1),'closing':now+timedelta(hours=1)},manual=True)
    assert not w.orders and '低于$2000' in w.logs[-1]


def test_partial_entry_cancels_remainder_and_manages_actual_fill(monkeypatch):
    w=worker(monkeypatch);p=position(3,done=False);p['entry'].fills=[fill(1,1.)]
    p['execution_settings']['take_profit']=None
    now=datetime.now(timezone.utc);feed={'closing':now+timedelta(hours=1)}
    assert w.manage(p,feed,now,'run') is False
    assert p['entry'].done and not w.orders
    w.manage(p,feed,now,'run')
    assert p['state']=='open' and p['quantity']==1 and not w.orders


def test_cancel_partial_take_profit_only_sells_remaining_and_handles_fill_race(monkeypatch):
    w=worker(monkeypatch);p=position(3);p['state']='open';p['tp']=trade(1,1.25,'SLD',done=False)
    w.active={'QQQ':p}
    w.request_exit(p,'test')
    assert w.orders[-1].action=='SELL' and w.orders[-1].totalQuantity==2
    w=worker(monkeypatch);p=position(3);p['tp']=trade(1,1.25,'SLD',done=False);w.active={'QQQ':p}
    def race(o):
        o.trade.fills.append(fill(2,1.25,'SLD'));o.trade.done=True
    w.ib.cancelOrder=race
    w.request_exit(p,'test')
    assert not w.orders


def test_missing_usd_cash_blocks_orders(monkeypatch):
    w=worker(monkeypatch);w.ib.accountValues=lambda:[]
    with pytest.raises(ValueError,match='美元现金'):w.ledger()


def test_margin_paper_account_funding_converts_live_eur_and_keeps_strategy_cap(monkeypatch):
    w=worker(monkeypatch);w.config['funding_mode']='account_funds'
    w.ib.accountValues=lambda:[]
    w.ib.accountSummary=lambda a:[NS(tag='AvailableFunds',currency='EUR',value='1000000')]
    w.funding_quote=NS(bid=1.08,ask=1.09,time=datetime.now(timezone.utc),marketDataType=1)
    assert w.account_funds_usd()==1080000
    assert w.ledger()['available_cash']==3000
    w.funding_quote.time-=timedelta(minutes=1)
    with pytest.raises(ValueError,match='汇率'):w.ledger()


def test_today_paper_ui_loads_defaults_without_dates_or_auto_start(monkeypatch,tmp_path):
    import paper_control,paper_profile_ui
    monkeypatch.setattr(store,'HOME',tmp_path)
    cfg={**settings(),'dates':['2026-10-26']}
    replay_preferences.save(cfg)
    monkeypatch.setattr(paper_profile_ui,'candidates',lambda:[combo()])
    calls=[];monkeypatch.setattr(paper_control,'start',lambda c:calls.append(copy.deepcopy(c)) or 'test')
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception and not calls and not app.date_input
    assert next(w for w in app.number_input if w.key=='paper_execution_global_quantity_base_return').value==40.
    assert app.number_input(key='paper_today_initial_cash').value==3000.
    app.number_input(key='paper_today_initial_cash').set_value(5000.25).run()
    next(b for b in app.button if b.label=='保存为Paper默认参数').click().run()
    assert not app.exception and not calls
    assert profile.defaults()['quantity_policy']['base_return']==40.
    assert profile.defaults()['initial_cash']==5000.25
    assert 'initial_cash' not in replay_preferences.load()
    next(b for b in app.button if b.label=='从本地script默认参数重新同步').click().run()
    assert not app.exception and not calls
    assert app.number_input(key='paper_today_initial_cash').value==5000.25
    next(b for b in app.button if b.label=='启动 IBKR Paper').click().run()
    assert not app.exception and calls
    assert profile.is_profile(calls[0]) and 'dates' not in calls[0]
    assert calls[0]['trade_date']==datetime.now(profile.NY).date().isoformat()
    assert calls[0]['initial_cash']==5000.25


@pytest.mark.parametrize('value',[1999.99,True,None,'5000',float('nan'),float('inf'),3000.001,1e100,10**1000])
def test_invalid_principal_cannot_save_or_build(monkeypatch,tmp_path,value):
    monkeypatch.setattr(store,'HOME',tmp_path)
    profile.save_defaults(settings())
    before=(tmp_path/'paper-defaults.json').read_bytes()
    with pytest.raises(ValueError):profile.save_defaults({**settings(),'initial_cash':value})
    with pytest.raises(ValueError):profile.build({**settings(),'initial_cash':value},[])
    assert (tmp_path/'paper-defaults.json').read_bytes()==before


def test_configured_principal_drives_ledger_and_frozen_session(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    w=worker(monkeypatch)
    w.config=profile.build({**settings(),'initial_cash':5000.25},[combo()])
    book.validate(w.config)
    sid=book.new_session(w.config)
    assert w.ledger()['available_cash']==5000.25
    profile.save_defaults({**settings(),'initial_cash':7000.})
    assert book.session(sid)['config']['initial_cash']==5000.25
    with pytest.raises(ValueError):book.validate({**w.config,'initial_cash':7000.})
    book.validate(profile.build({**settings(),'initial_cash':2000.},[combo()]))


def test_restart_settlement_preserves_cash_and_rejects_unfinished(monkeypatch,tmp_path):
    import json
    from paper_profile_worker import settled_session_profit
    monkeypatch.setattr(store,'HOME',tmp_path);book.initialize()
    payload=dict(net_profit=96.,orders=[dict(role='entry',fills=[dict(shares=1,price=4.,commission=2.)]),dict(role='tp',fills=[dict(shares=1,price=5.,commission=2.)])])
    with book.connect() as db:
        db.execute('INSERT INTO trades VALUES(?,?,?,?,?,?,?)',('t','s','QQQ','now','c','closed',json.dumps(payload)))
    assert settled_session_profit('s')==dict(profit=96.,fees_estimated=False)
    w=worker(monkeypatch);w.settled_before_restart=96.
    assert w.ledger()['cash']==3096.
    with book.connect() as db:db.execute("UPDATE trades SET state='open'")
    with pytest.raises(ValueError):settled_session_profit('s')
    payload['orders'][1]['fills'][0]['commission']=None
    with book.connect() as db:db.execute("UPDATE trades SET state='closed',payload=?",(json.dumps(payload),))
    assert settled_session_profit('s')==dict(profit=97.,fees_estimated=True)


def test_entry_cancel_sent_once_while_waiting_for_broker(monkeypatch):
    w=worker(monkeypatch);p=position(1,done=False)
    p['entry'].fills=[];p['created']=datetime.now(timezone.utc)-timedelta(seconds=20)
    calls=[];w.ib.cancelOrder=lambda order:calls.append(order)
    now=datetime.now(timezone.utc)
    for _ in range(5):assert w.manage(p,{},now,'run') is False
    assert len(calls)==1 and p['entry_cancel_requested']
    p['entry'].orderStatus.status='PendingCancel'
    assert w.manage(p,{},now,'run') is False and len(calls)==1


@pytest.mark.parametrize('final_ask,expected_quantity',[(2.,14),(1.,29),(4.,None)])
def test_entry_refreshes_final_limit_and_allocation_without_exceeding_cap(monkeypatch,tmp_path,final_ask,expected_quantity):
    w=worker(monkeypatch,tmp_path);now=datetime.now(timezone.utc)
    w.config['execution_settings']['quantity_policy']={'mode':'all_in'}
    w.config['execution_settings']['option_price_caps']={'QQQ':400.}
    ticker=NS(bid=1.,ask=1.,marketDataType=1,time=now)
    w.contract=lambda *a:(NS(conId=1,symbol='QQQ',localSymbol='QQQ CALL'),ticker,.01,[])
    w.ib.reqAllOpenOrders=lambda:setattr(ticker,'ask',final_ask)
    monkeypatch.setattr('paper_profile_worker.underlying_spot',lambda *a:100.)
    w.enter('QQQ',combo(),pd.Timestamp(now).floor('min'),
            {'opening':now-timedelta(hours=1),'closing':now+timedelta(hours=1)},manual=True)
    if expected_quantity is None:
        assert not w.orders
    else:
        assert w.orders[0].lmtPrice==final_ask
        assert w.orders[0].totalQuantity==expected_quantity
        assert w.active['QQQ']['entry_limit']==final_ask


def test_pending_diagnostics_throttled_but_status_changes_logged(monkeypatch):
    w=worker(monkeypatch);p=position(1,done=False);p['entry'].fills=[]
    now=datetime.now(timezone.utc)
    for _ in range(5):w.manage(p,{},now,'run')
    assert len(p['entry_observations'])==1
    p['entry'].orderStatus.status='PreSubmitted'
    p['entry'].orderStatus.whyHeld='test hold'
    w.manage(p,{},now,'run')
    assert p['entry_observations'][-1]['why_held']=='test hold'
    assert len(p['entry_observations'])==2
    w.manage(p,{},now+timedelta(seconds=5),'run')
    assert len(p['entry_observations'])==3
