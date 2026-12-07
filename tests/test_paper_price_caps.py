"""Per-contract premium boundaries and budgeted SPX selection; fake broker only."""
import asyncio
from datetime import datetime,timezone
from types import SimpleNamespace as NS

import pytest
from ib_insync import LimitOrder,Option
from streamlit.testing.v1 import AppTest

import paper_profile as profile
import paper_store as book
from paper_worker import Worker
from test_paper_profile import settings,worker,position
from test_replay import combo


@pytest.mark.parametrize('price,allowed',[(3.95,True),(3.99,True),(4.,False),(4.01,False),(40.,False),(0,False),(float('nan'),False)])
def test_spx_price_is_per_contract_and_strict(price,allowed):
    cfg=profile.build(settings(),[])
    assert profile.premium_allowed(cfg,'SPX',price) is allowed


def test_other_symbols_have_independent_optional_caps_and_defaults_survive(monkeypatch,tmp_path):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    s=settings();s['option_price_caps']={'QQQ':200.,'MU':600.,'SPX':350.}
    profile.save_defaults(s);saved=profile.defaults()
    assert saved['option_price_caps']==s['option_price_caps']
    cfg=profile.build(saved,[])
    assert profile.premium_allowed(cfg,'QQQ',1.99)
    assert not profile.premium_allowed(cfg,'QQQ',2.)
    assert profile.premium_allowed(cfg,'MU',5.99)
    assert not profile.premium_allowed(cfg,'MU',6.)
    assert profile.premium_allowed(cfg,'META',10.)
    assert not profile.premium_allowed(cfg,'SPX',3.5)
    for caps in ({'SPX':401},{'SPX':0},{'QQQ':True},{'QQQ':float('inf')},{'UNKNOWN':100}):
        with pytest.raises(ValueError):profile.build({**s,'option_price_caps':caps},[])


def test_final_order_guard_blocks_exact_400_even_for_one_share(monkeypatch):
    w=worker(monkeypatch);p=position(1);p['symbol']='SPX';p['contract'].symbol='SPX';p['entry_limit']=4.1
    w.active={'SPX':p}
    with pytest.raises(ValueError,match='严格小于'):w.place(p['contract'],LimitOrder('BUY',1,4.))
    assert not w.orders
    w.place(p['contract'],LimitOrder('BUY',1,3.95))
    assert len(w.orders)==1


def spx_feed(w):
    now=datetime.now(timezone.utc)
    return dict(observation={'last':(100.,now)},ticker=NS(marketDataType=1),
                chain=NS(strikes=[100.,101.,102.,103.,104.],tradingClass='SPXW'))


@pytest.mark.parametrize('symbol',['SPX','MU','META','QQQ'])
def test_spx_selects_nearest_budget_otm_after_tick_rounding_and_releases_unused_quotes(monkeypatch,symbol):
    w=worker(monkeypatch);feed=spx_feed(w);cancelled=[]
    w.config['execution_settings']['option_price_caps'][symbol]=400.
    feed['chain'].tradingClass='SPXW' if symbol=='SPX' else symbol
    feed['ticker']=NS(bid=100.,ask=100.,marketDataType=1,time=datetime.now(timezone.utc))
    prices={101.:4.,102.:3.99,103.:3.95,104.:3.}
    async def details(c):
        c.conId=int(c.strike);c.localSymbol=str(c.strike)
        return [NS(contract=c,validExchanges='',marketRuleIds='',minTick=.05)]
    loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
    w.ib.reqContractDetailsAsync=details;w.ib.run=loop.run_until_complete
    w.ib.reqMktData=lambda c:NS(bid=prices[c.strike]-.05,ask=prices[c.strike],marketDataType=1,time=datetime.now(timezone.utc))
    w.ib.cancelMktData=lambda c:cancelled.append(c.strike)
    try:c,t,tick,rules=w.budgeted_spx_contract(feed,symbol)
    finally:loop.close();asyncio.set_event_loop(asyncio.new_event_loop())
    assert c.strike==103. and c._zday_budget_otm and t.ask==3.95
    assert sorted(cancelled)==[101.,102.,104.] and not w.orders


def test_no_budget_candidate_never_submits_or_leaks_subscriptions(monkeypatch):
    w=worker(monkeypatch);feed=spx_feed(w);cancelled=[]
    async def details(c):return [NS(contract=c,validExchanges='',marketRuleIds='',minTick=.05)]
    loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
    w.ib.reqContractDetailsAsync=details;w.ib.run=loop.run_until_complete
    w.ib.reqMktData=lambda c:NS(bid=4.,ask=4.1,marketDataType=1,time=datetime.now(timezone.utc))
    w.ib.cancelMktData=lambda c:cancelled.append(c.strike)
    try:
        with pytest.raises(ValueError,match='严格小于'):w.budgeted_spx_contract(feed)
    finally:loop.close();asyncio.set_event_loop(asyncio.new_event_loop())
    assert sorted(cancelled)==[101.,102.,103.,104.] and not w.orders


def test_atm_over_budget_falls_back_only_for_spx(monkeypatch):
    w=worker(monkeypatch);now=datetime.now(timezone.utc);cancelled=[];fallback=[]
    c=NS(conId=1,symbol='SPX');ticker=NS(bid=10.,ask=10.1,marketDataType=1,time=now)
    monkeypatch.setattr(Worker,'contract',lambda *a:(c,ticker,.05,[]))
    w.release_quote=cancelled.append;w.budgeted_spx_contract=lambda f:fallback.append(f) or 'chosen'
    assert w.contract('SPX',{},now)=='chosen' and len(fallback)==1 and cancelled==[c]
    w.config['execution_settings']['option_price_caps']['QQQ']=200.
    with pytest.raises(ValueError,match='严格小于'):w.contract('QQQ',{},now)
    assert len(fallback)==1


def test_ui_price_caps_are_editable_and_saving_does_not_start(monkeypatch,tmp_path):
    import paper_profile_ui,paper_control
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    profile.save_defaults(settings())
    monkeypatch.setattr(paper_profile_ui,'candidates',lambda:[combo()])
    starts=[];monkeypatch.setattr(paper_control,'start',lambda c:starts.append(c))
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception and not starts
    assert next(x for x in app.number_input if x.key=='paper_today_price_cap_SPX').value==400.
    next(x for x in app.number_input if x.key=='paper_today_price_cap_QQQ').set_value(200.)
    next(x for x in app.button if x.label=='保存为Paper默认参数').click().run()
    assert not app.exception and not starts
    assert profile.defaults()['option_price_caps']=={'SPX':400.,'QQQ':200.}


def test_running_session_can_save_next_caps_without_changing_frozen_orders(monkeypatch,tmp_path):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    profile.save_defaults(settings())
    cfg=profile.build(settings(),[combo()]);cfg['execution_settings'].pop('option_price_caps')
    sid=book.new_session(cfg);book.status(sid,'running','test only')
    original=book.session(sid)['config']
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception
    assert any('尚未启用' in x.value for x in app.warning)
    next(x for x in app.number_input if x.key=='paper_next_price_cap_QQQ').set_value(200.)
    next(x for x in app.button if x.label=='保存下一会话价格上限').click().run()
    assert not app.exception and profile.defaults()['option_price_caps']['QQQ']==200.
    assert book.session(sid)['config']==original and book.session(sid)['desired']=='run'


def test_new_stock_profile_uses_budget_fallback(monkeypatch):
    w=worker(monkeypatch);w.config['execution_settings'].update(budget_otm_all_symbols=True,option_price_caps={'META':500.,'SPX':400.})
    now=datetime.now(timezone.utc)
    ticker=NS(bid=9.,ask=9.8,marketDataType=1,time=now)
    monkeypatch.setattr(Worker,'contract',lambda *a:(NS(conId=12),ticker,.05,[]))
    w.release_quote=lambda c:None
    seen=[];w.budgeted_spx_contract=lambda feed,symbol:seen.append(symbol) or 'chosen'
    assert w.contract('META',{},now)=='chosen' and seen==['META']
