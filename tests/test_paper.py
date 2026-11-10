import asyncio
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace as NS
import numpy as np
import pandas as pd
import pytest
import paper_store as book
from paper_logic import paper_account,quote,tick_price,prepared,winner,exit_reason


def config():
    return dict(quantity=1,port=4002,expiry='0DTE',strike='ATM',symbols=['SPY'],entry_type='LMT',exit_type='MKT',entry_offset=0,exit_offset=0,tif='DAY',take_profit=.3,stop_loss=None,combos=[{'id':'a'}])


def test_account_and_configuration_guards():
    assert paper_account(['DU123'])=='DU123'
    for a in ([],['U123'],['DU123','U321'],['DU123','DU321']):
        with pytest.raises(ValueError):paper_account(a)
    for key,value in [('port',4001),('quantity',2),('expiry','weekly'),('strike','OTM'),('symbols',['XYZ']),('stop_loss',1),('entry_type','STP')]:
        c=config();c[key]=value
        with pytest.raises(ValueError):book.validate(c)


def test_stale_delayed_crossed_quotes():
    now=datetime.now(timezone.utc)
    t=NS(bid=2.,ask=2.1,marketDataType=1,time=now)
    assert quote(t,now)==(2.,2.1)
    t.marketDataType=3;assert quote(t,now) is None
    t.marketDataType=1;t.time=now-timedelta(seconds=16);assert quote(t,now) is None
    t.time=now;t.bid=3;assert quote(t,now) is None
    t.bid=float('nan');assert quote(t,now) is None
    assert tick_price(2.601,.05)==2.65
    assert tick_price(2.601,.05,False)==2.6


def test_single_session_and_idempotent_signal(tmp_path,monkeypatch):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    sid=book.new_session(config())
    with pytest.raises(ValueError):book.new_session(config())
    tid=book.reserve(sid,'SPY','2026-10-26T14:00:00Z',{'id':'a'})
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):book.reserve(sid,'SPY','2026-10-26T14:00:00Z',{'id':'b'})
    book.status(sid,'failed','x')
    with pytest.raises(ValueError):book.new_session(config())
    book.save_trade(tid,'closed',{})
    assert book.new_session(config())!=sid


@pytest.mark.parametrize('symbol', ['QQQ', 'META', 'SPX'])
def test_entry_no_unclosed_bar_dependency(symbol):
    import engine,store
    idx=pd.date_range('2026-10-26 09:30',periods=180,freq='min',tz='America/New_York')
    rng=np.random.default_rng(4);close=600+np.cumsum(rng.normal(0,.8,len(idx)))
    raw=pd.DataFrame({'open':close-.2,'high':close+.3,'low':close-.5,'close':close,'volume':1000},index=idx)
    boundary=idx[-1]
    day=prepared(raw,boundary)
    day.attrs['symbol']=symbol  # The worker sets identity before evaluating instrument-specific rules.
    changed=day.copy();changed.loc[boundary,['open','high','low','close']]=[900,1000,1,800]
    for idea in store.ideas():
        if idea['kind']=='buy' and store.ready(idea):
            rule=idea['implementation']
            if rule['type']=='rsi11_ladder':
                with pytest.raises(ValueError,match='layered_research'):engine.entry_signals(day,rule)
                continue
            assert engine.entry_signals(day,rule)[-1]==engine.entry_signals(changed,rule)[-1],idea['name']
    raw.loc[boundary]=[1,1,1,1,999999]
    pd.testing.assert_frame_equal(day,prepared(raw,boundary))


def test_exits_start_at_entry_and_minute_close():
    idx=pd.date_range('2026-10-26 10:00',periods=4,freq='min',tz='America/New_York')
    bars=pd.DataFrame({'open':[10,10,10,10],'close':[11,11,9,11]},index=idx)
    assert exit_reason(bars.iloc[:2],idx[1],{'type':'two_green'},None) is None
    assert exit_reason(bars.iloc[:2],idx[0],{'type':'two_green'},None)
    assert exit_reason(bars.iloc[:2],idx[0],{'type':'fixed','minutes':3},None) is None
    assert exit_reason(bars.iloc[:3],idx[0],{'type':'fixed','minutes':3},None)
    assert exit_reason(bars.iloc[:1],idx[0],{'type':'option_target_10'},.25) is None
    assert exit_reason(bars.iloc[:1],idx[0],{'type':'option_target_10'},.251)


def test_cancel_take_profit_fill_race_does_not_double_sell():
    from paper_worker import Worker
    p={'exit':None,'tp':NS(isDone=lambda:False,order=object(),filled=lambda:1)}
    worker=Worker.__new__(Worker)
    def cancel(order):p['tp'].isDone=lambda:True
    worker.ib=NS(cancelOrder=cancel)
    worker.position=lambda p:pytest.fail('must not place another sell after TP fills')
    worker.request_exit(p,'策略退出')


def test_sell_requires_owned_long_position():
    from paper_worker import Worker
    worker=Worker.__new__(Worker);worker.position=lambda p:0
    with pytest.raises(RuntimeError):worker.request_exit({'tp':None,'exit':None,'symbol':'SPY'},'退出')


def test_trading_page_controls_without_starting_orders(monkeypatch,tmp_path):
    from streamlit.testing.v1 import AppTest
    import trading_ui,live_profile
    monkeypatch.setattr(live_profile,'runtime_dir',lambda:tmp_path/'live')
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    monkeypatch.setattr(trading_ui,'eligible',lambda:[])
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    app.toggle[0].set_value(True).run()
    assert not app.exception
    assert list(app.multiselect[0].value)==['SPX']
    assert any(x.label=='启动 IBKR Paper' for x in app.button)
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Live 交易')").run()
    assert not app.exception and next(b for b in app.button if b.label=='启动真实 Live 交易').disabled


def test_broker_permission_errors_block_execution():
    from paper_worker import Worker
    w=Worker.__new__(Worker);w.blocker=None;w.log=lambda message:None
    w.on_error(-1,321,'The API interface is currently in Read-Only mode.',None)
    assert 'Read-Only' in w.blocker
    w.blocker=None
    w.on_error(8,10089,'Additional subscription required',None)
    assert '实时行情' in w.blocker


def test_spx_live_last_and_contract_guards():
    from paper_worker import underlying_spot,Worker
    now=datetime.now(timezone.utc)
    feed={'ticker':NS(marketDataType=1),'observation':{'last':(7500,now)}}
    assert underlying_spot('SPX',feed,now)==7500
    with pytest.raises(ValueError):underlying_spot('SPX',feed,now+timedelta(seconds=16))
    feed['ticker'].marketDataType=3
    with pytest.raises(ValueError):underlying_spot('SPX',feed,now)
    w=Worker.__new__(Worker);w.account='DU123';w.date=datetime.now(__import__('zoneinfo').ZoneInfo('America/New_York')).date()
    w.config={'symbols':['SPX']};w.ib=NS(isConnected=lambda:True,managedAccounts=lambda:['DU123'])
    c=NS(secType='OPT',right='C',multiplier='100',symbol='SPX',tradingClass='SPXW',lastTradeDateOrContractMonth=w.date.strftime('%Y%m%d'))
    w.guard(c)
    c.tradingClass='SPX'
    with pytest.raises(ValueError):w.guard(c)
    conf=config();conf['symbols']=['SPX'];book.validate(conf)


def test_budget_selection_and_price_cap():
    from paper_worker import Worker
    w=Worker.__new__(Worker)
    w.config={**config(), 'symbols':['SPX'],'strike':'OTM_BUDGET','min_premium':300,'target_premium':400,'max_premium':400,'take_profit':.25}
    book.validate(w.config)
    now=datetime.now(timezone.utc)
    def item(strike,ask):
        return dict(contract=NS(strike=strike),ticker=NS(bid=ask-.1,ask=ask,time=now,marketDataType=1),detail=NS(validExchanges='',marketRuleIds='',minTick=.05))
    feed={'ticker':NS(marketDataType=1),'observation':{'last':(7500,now)},'options':{7495:item(7495,3.95),7520:item(7520,4.1),7530:item(7530,3.8),7540:item(7540,3.2)}}
    c,t,_,_=w.budget_contract('SPX',feed,now)
    assert c.strike==7530 and t.ask==3.8
    with pytest.raises(ValueError):w.budget_contract('SPX',feed,now+timedelta(seconds=16))
    w.guard=lambda c:None;w.feeds={'SPX':feed}
    from ib_insync import LimitOrder,MarketOrder
    with pytest.raises(ValueError):w.place(NS(symbol='SPX',strike=7530),LimitOrder('BUY',1,4.05))
    with pytest.raises(ValueError):w.place(NS(symbol='SPX',strike=7530),MarketOrder('BUY',1))
    bad={**w.config,'max_premium':450}
    with pytest.raises(ValueError):book.validate(bad)


@pytest.mark.parametrize('span,zone,expected_open,expected_close',[
 ('20261030:0830-20261030:1515','US/Central','09:30','16:00'),
 ('20261127:0830-20261127:1215','US/Central','09:30','13:15'),
 ('20261127:0830-20261127:1200','US/Central','09:30','13:00'),
 ('20260309:0830-20260309:1515','US/Central','09:30','16:00'),
 ('20261030:0930-20261030:1600','US/Eastern','09:30','16:00')])
def test_exchange_time_converted_before_cash_clip(span,zone,expected_open,expected_close):
    from paper_worker import cash_session_span,NY
    opening,closing=cash_session_span(span,zone)
    assert opening.strftime('%H:%M')==expected_open
    assert closing.strftime('%H:%M')==expected_close
    assert str(opening.tzinfo)==str(closing.tzinfo)=='America/New_York'
    boundary=pd.Timestamp(opening).tz_convert(NY)+pd.Timedelta(minutes=5)
    expected=pd.date_range(opening,boundary-pd.Timedelta(minutes=1),freq='min')
    assert len(expected)==5 and expected[0].hour==9 and expected[0].minute==30


def test_web_command_queue_deduplicates_and_rejects_wrong_session(tmp_path,monkeypatch):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    c=config();c['combos']=[{'id':'a','symbol':'SPY'}]
    sid=book.new_session(c);book.status(sid,'running','test')
    cid=book.enqueue(sid,'buy',{'symbol':'SPY','combo_id':'a'})
    with pytest.raises(ValueError):book.enqueue(sid,'buy',{'symbol':'SPY','combo_id':'a'})
    with pytest.raises(ValueError):book.enqueue(sid,'buy',{'symbol':'SPX','combo_id':'a'})
    claimed=book.claim_commands(sid);assert len(claimed)==1 and claimed[0]['id']==cid
    assert not book.claim_commands(sid)
    book.finish_command(cid,'rejected','test')
    tid=book.reserve(sid,'SPY','time',{'id':'a'})
    with pytest.raises(ValueError):book.enqueue(sid,'buy',{'symbol':'SPY','combo_id':'a'})
    with pytest.raises(ValueError):book.enqueue(sid,'close',{'symbol':'SPY','trade_id':'wrong'})
    book.save_trade(tid,'open',{})
    assert book.enqueue(sid,'close',{'symbol':'SPY','trade_id':tid})
    book.control(sid,'stop')
    with pytest.raises(ValueError):book.enqueue(sid,'buy',{'symbol':'SPY','combo_id':'a'})


def test_web_manual_buy_needs_running_session_and_not_old_request(tmp_path,monkeypatch):
    from paper_worker import Worker
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    c=config();c['combos']=[{'id':'a','symbol':'SPY'}]
    sid=book.new_session(c)
    with pytest.raises(ValueError):book.enqueue(sid,'buy',{'symbol':'SPY','combo_id':'a'})
    book.status(sid,'running','test');cid=book.enqueue(sid,'buy',{'symbol':'SPY','combo_id':'a'})
    with book.connect() as db:db.execute('UPDATE commands SET created=? WHERE id=?',((datetime.now(timezone.utc)-timedelta(seconds=20)).isoformat(),cid))
    w=Worker.__new__(Worker);w.sid=sid;w.feeds={'SPY':{}};w.log=lambda text:None
    w.web_commands(datetime.now(timezone.utc),'run')
    assert book.commands(sid)[0]['state']=='rejected'


def test_web_buttons_queue_requests_without_broker_orders(tmp_path,monkeypatch):
    from streamlit.testing.v1 import AppTest
    import trading_ui
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    c=config();c['web_controls']=2;c['combos']=[{'id':'a','symbol':'SPY','buy':{'name':'买入'},'sell':{'name':'卖出'},'mean_return':.2,'win_rate':.6,'trades':50}]
    sid=book.new_session(c);book.status(sid,'running','test')
    monkeypatch.setattr(trading_ui,'eligible',lambda:c['combos'])
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception
    next(b for b in app.button if b.label=='立即提交 Paper 买入 1张').click().run()
    assert not app.exception
    assert book.commands(sid)[0]['kind']=='buy'
    assert book.commands(sid)[0]['state']=='pending'
    tid=book.reserve(sid,'SPY','2026-10-30T15:00',c['combos'][0])
    book.save_trade(tid,'open',{'combo':c['combos'][0],'contract':'TEST CALL','orders':[]})
    app.run()
    next(b for b in app.button if b.label=='主动平仓 1张（按配置卖出）').click().run()
    assert not app.exception
    assert book.commands(sid)[0]['kind']=='close'


def test_option_heartbeat_uses_fresh_bid_ask_and_contract_value():
    from paper_worker import option_log
    now=datetime.now(timezone.utc)
    t=NS(bid=3.,ask=3.1,time=now,marketDataType=1)
    p={'ticker':t,'contract':NS(localSymbol='SPXW CALL'),'entry':NS(filled=lambda:1,orderStatus=NS(avgFillPrice=4.))}
    msg=option_log(p,now)
    assert '买一=$3.00' in msg and '卖一=$3.10' in msg and '$300.00' in msg and '-25.00%' in msg
    assert '暂无新鲜' in option_log(p,now+timedelta(seconds=16))
    assert option_log(None,now)=='无期权持仓'


def test_live_bid_25_percent_stop_requests_existing_exit_only():
    from paper_worker import Worker
    w=Worker.__new__(Worker);w.config={'stop_loss':.25}
    now=datetime.now(timezone.utc);boundary=pd.Timestamp(now).floor('min')
    p={'entry':NS(filled=lambda:1),'tp':None,'exit':None,'state':'open','ticker':NS(bid=3.,ask=3.1,time=now,marketDataType=1),'reason':'','symbol':'SPX','boundary':boundary,'last_exit_bar':None,'combo':{'sell':{'implementation':{'type':'fixed','minutes':30}}}}
    p['entry'].orderStatus=NS(avgFillPrice=4.)
    w.raw=lambda feed:pd.DataFrame(index=pd.DatetimeIndex([],tz='America/New_York'))
    calls=[];w.request_exit=lambda pos,reason:calls.append(reason);w.persist=lambda p:None
    assert w.manage(p,{'closing':now+timedelta(hours=1)},now,'run') is False
    assert len(calls)==1 and '软件止损' in calls[0] and '25' in calls[0]


def test_companion_can_only_flatten_its_single_current_trade(tmp_path,monkeypatch):
    from scripts.paper_position_watch import trigger
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    sid=book.new_session(config());book.status(sid,'running','test')
    tid=book.reserve(sid,'SPY','now',{'id':'a'});book.save_trade(tid,'open',{})
    with pytest.raises(RuntimeError):trigger(sid,'wrong')
    trigger(sid,tid)
    assert book.session(sid)['desired']=='flatten'


def test_profit_summary_excludes_pending_fees_open_and_cancelled():
    def row(state,net,fee=3):return dict(state=state,payload=dict(net_profit=net,commission=fee))
    rows=[row('closed',97),row('closed',-43),row('closed',0),row('closed',None,None),row('open',999),row('cancelled',None,None)]
    s=book.profit_summary(rows)
    assert (s['net'],s['profit'],s['loss'],s['wins'],s['losses'],s['flat'])==(54,97,-43,1,1,1)
    assert (s['closed'],s['pending'],s['fees'],s['cancelled'])==(4,1,9,1)
    assert s['win_rate']==pytest.approx(1/3)
    assert book.profit_summary([])['win_rate'] is None


def test_historical_stop_uses_frozen_gross_mae_and_checks_provenance():
    c=config();c['stop_loss_mode']='historical';c['stop_loss']=.25
    combo=dict(id='a',historical_stop_loss=.37,signature='sig',risk_source=dict(run_id=1,signature='sig',created_at='2026-01-01T00:00:00+00:00',data_end='2025-12-31T16:00:00-05:00'))
    c['combos']=[combo]
    book.validate(c)
    assert book.effective_stop(c,combo)==.37
    assert book.effective_stop({**c,'stop_loss_mode':'fixed'},combo)==.25
    for bad in (None,0,1e-15,1,1.2,float('nan')):
        with pytest.raises(ValueError):book.effective_stop(c,{**combo,'historical_stop_loss':bad})
    for source in ({},dict(run_id=1,signature='wrong',created_at='2026-01-01T00:00:00+00:00'),dict(run_id=1,signature='sig',created_at='2099-01-01T00:00:00+00:00')):
        with pytest.raises(ValueError):book.effective_stop(c,{**combo,'risk_source':source})


def test_historical_stop_does_not_use_global_fixed_threshold(monkeypatch):
    from paper_worker import Worker
    now=datetime.now(timezone.utc)
    entry=NS(filled=lambda:1,orderStatus=NS(avgFillPrice=4))
    p=dict(entry=entry,tp=None,exit=None,state='open',symbol='SPX',ticker=NS(bid=2.8,ask=2.9,marketDataType=1,time=now),
           reason='',boundary=pd.Timestamp(now).floor('min'),last_exit_bar=None,stop_loss_pct=.4,combo={'sell':{'implementation':{'type':'fixed','minutes':30}}})
    w=object.__new__(Worker);w.config={'stop_loss_mode':'historical','stop_loss':.25};w.persist=lambda p:None
    w.raw=lambda f:pd.DataFrame(dict(open=[100.],close=[100.]),index=[p['boundary']])
    calls=[];w.request_exit=lambda p,reason:calls.append(reason)
    feed={'closing':now+timedelta(hours=1)}
    assert w.manage(p,feed,now,'run') is False
    assert not calls  # -30% does not trigger this lot's frozen -40% threshold.
    p['ticker'].bid=2.39
    w.manage(p,feed,now,'run')
    assert len(calls)==1 and '-40.00%' in calls[0]
