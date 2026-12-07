"""SPX prewarm is async and signal selection does not wait for IB metadata."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from test_paper_profile import worker


@pytest.fixture
def warmed(monkeypatch):
    w=worker(monkeypatch)
    now=datetime.now(timezone.utc)
    feed=dict(spx_prequote=True,ticker=NS(marketDataType=1),observation={'last':(100.,now)},
              chain=NS(strikes=[100.,101.,102.,103.,104.],tradingClass='SPXW'),
              opening=now-timedelta(hours=1),closing=now+timedelta(hours=1))
    w.feeds={'SPX':feed};w.details_calls=[];w.rule_calls=[];w.subscriptions=[];w.cancelled=[]
    w.prices={100.:10.,101.:4.,102.:3.99,103.:3.95,104.:3.}
    async def details(c):
        w.details_calls.append(c.strike)
        c.conId=int(c.strike);c.localSymbol=f'SPXW TEST {c.strike}'
        return [NS(contract=c,validExchanges='SMART',marketRuleIds='99',minTick=.01)]
    async def rules(rid):
        w.rule_calls.append(rid)
        return [NS(lowEdge=0.,increment=.05)]
    def subscribe(c):
        w.subscriptions.append(c.strike)
        price=w.prices.get(c.strike,3.)
        return NS(bid=price-.05,ask=price,marketDataType=1,time=datetime.now(timezone.utc))
    w.ib.reqContractDetailsAsync=details;w.ib.reqMarketRuleAsync=rules
    w.ib.reqMktData=subscribe;w.ib.cancelMktData=lambda c:w.cancelled.append(c.strike)
    loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
    yield w,feed,loop
    w.cancel_market_data_tasks()
    loop.run_until_complete(asyncio.sleep(0))
    loop.close();asyncio.set_event_loop(asyncio.new_event_loop())


def test_signal_selection_uses_preloaded_rules_and_latest_quotes_without_ib_waits(warmed):
    w,feed,loop=warmed;loop.run_until_complete(w.prepare_spx_quotes(feed))
    assert len(w.subscriptions)==5 and w.rule_calls==[99]
    w.ib.reqContractDetails=lambda *a:pytest.fail('No synchronous details on signal')
    w.ib.reqMarketRule=lambda *a:pytest.fail('No synchronous market rule on signal')
    w.ib.run=lambda *a:pytest.fail('No nested event-loop wait on signal')
    w.ib.sleep=lambda *a:pytest.fail('No quote wait on signal')
    c,ticker,tick,rules=w.contract('SPX',feed,datetime.now(timezone.utc))
    assert c.strike==103 and c._zday_budget_otm and ticker.ask==3.95
    # 3.99 rounds to 4.00 under the cached market rule and must be rejected.
    assert w.rounded(dict(tick=tick,rules=rules),3.99,True)==4.
    # Tick changed since preparation: choose the NEXT valid contract, not stale 3.95.
    ticker.ask=4.;ticker.bid=3.95
    c,*_=w.contract('SPX',feed,datetime.now(timezone.utc))
    assert c.strike==104 and not w.orders


def test_atm_remains_first_choice_when_it_is_within_cap(warmed):
    w,feed,loop=warmed;w.prices[100.]=3.9
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    c,*_=w.contract('SPX',feed,datetime.now(timezone.utc))
    assert c.strike==100 and not c._zday_budget_otm


def test_cold_or_stale_cache_skips_without_synchronous_fallback(warmed):
    w,feed,loop=warmed
    w.ib.sleep=lambda *a:pytest.fail('Must not wait for quotes in signal path')
    with pytest.raises(ValueError,match='预热'):w.contract('SPX',feed,datetime.now(timezone.utc))
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    for r in feed['spx_quotes'].values():r['ticker'].time-=timedelta(seconds=16)
    with pytest.raises(ValueError,match='报价已过期'):w.contract('SPX',feed,datetime.now(timezone.utc))
    assert not w.orders


def test_prewarm_yields_to_position_management_and_does_not_spawn_duplicate_tasks(warmed):
    w,feed,loop=warmed;original=w.ib.reqContractDetailsAsync
    async def scenario():
        gate=asyncio.Event()
        async def delayed(c):
            await gate.wait()
            return await original(c)
        w.ib.reqContractDetailsAsync=delayed
        now=datetime.now(timezone.utc)
        w.maintain_market_data(now,'run')
        task=feed['spx_prepare_task']
        await asyncio.sleep(0)
        assert not task.done() and not feed.get('spx_quotes')
        # Management can execute while the metadata queries are outstanding.
        managed=[];w.manage=lambda *args:managed.append('checked')
        w.manage({},feed,now,'run')
        w.maintain_market_data(now+timedelta(seconds=1),'run')
        assert managed==['checked'] and feed['spx_prepare_task'] is task
        gate.set();await task
        assert len(feed['spx_quotes'])==5 and not w.orders
    loop.run_until_complete(scenario())


def test_cache_is_bounded_reuses_metadata_and_preserves_active_subscription(warmed):
    w,feed,loop=warmed;feed['chain'].strikes=list(range(80,141))
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    assert len(feed['spx_quotes'])<=32
    count=(len(w.details_calls),len(w.subscriptions))
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    assert count==(len(w.details_calls),len(w.subscriptions)) and w.rule_calls==[99]
    record=feed['spx_quotes'][98]
    w.active={'lot':dict(id='lot',symbol='SPX',contract=record['contract'],ticker=record['ticker'],state='open')}
    feed['observation']['last']=(110.,datetime.now(timezone.utc))
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    assert len(feed['spx_quotes'])<=32 and 98 not in feed['spx_quotes']
    assert 98 not in w.cancelled and 97 in w.cancelled
    assert w.option_ticker(record['contract']) is record['ticker']


def test_failed_details_are_retried_without_suppressing_other_ready_contracts(warmed):
    w,feed,loop=warmed;original=w.ib.reqContractDetailsAsync
    async def failed(c):
        if c.strike==103:raise TimeoutError('fake broker request timeout')
        return await original(c)
    w.ib.reqContractDetailsAsync=failed
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    assert 103 not in feed['spx_quotes'] and len(feed['spx_quotes'])==4
    w.ib.reqContractDetailsAsync=original
    loop.run_until_complete(w.prepare_spx_quotes(feed))
    assert 103 in feed['spx_quotes'] and not w.orders


def test_cached_subscription_is_not_cancelled_after_an_unfilled_entry(warmed):
    w,feed,loop=warmed;loop.run_until_complete(w.prepare_spx_quotes(feed))
    record=feed['spx_quotes'][103]
    w.release_quote(record['contract'])
    assert not w.cancelled
    assert w.option_ticker(record['contract']) is record['ticker']


def stock_feed(w,feed,symbol='QQQ'):
    feed['ticker']=NS(bid=99.99,ask=100.01,marketDataType=1,time=datetime.now(timezone.utc))
    feed['chain'].tradingClass=symbol
    w.feeds={symbol:feed}
    w.config['execution_settings']['budget_otm_all_symbols']=True
    w.config['execution_settings']['option_price_caps']={symbol:400.}
    return feed


def test_qqq_prewarm_selects_and_submits_without_metadata_or_quote_waits(warmed):
    import pandas as pd
    from test_replay import combo
    w,feed,loop=warmed;stock_feed(w,feed)
    loop.run_until_complete(w.prepare_spx_quotes(feed,'QQQ'))
    w.ib.reqContractDetails=lambda *a:pytest.fail('Signal must not fetch metadata')
    w.ib.reqMarketRule=lambda *a:pytest.fail('Signal must not fetch price increments')
    w.ib.run=lambda *a:pytest.fail('Signal must not await option lookup')
    w.ib.sleep=lambda *a:pytest.fail('Signal must not wait for the candidate batch')
    w.book=NS(reserve=lambda *a:'prewarmed-test')
    w.config['execution_settings']['quantity_policy']={'mode':'all_in'}
    boundary=pd.Timestamp(datetime.now(timezone.utc)-timedelta(seconds=6))
    w.enter('QQQ',combo(),boundary,feed)
    assert len(w.orders)==1 and w.orders[0].orderType=='LMT'
    assert w.orders[0].lmtPrice==3.95
    assert w.active['QQQ']['budget_otm'] is True
    assert any('选约' in log and '入场耗时' in log for log in w.logs)


def test_qqq_cache_respects_disabled_otm_and_expired_signal(warmed):
    import pandas as pd
    from test_replay import combo
    w,feed,loop=warmed;stock_feed(w,feed)
    loop.run_until_complete(w.prepare_spx_quotes(feed,'QQQ'))
    w.config['execution_settings']['budget_otm_all_symbols']=False
    with pytest.raises(ValueError,match='未启用价外'):w.contract('QQQ',feed,datetime.now(timezone.utc))
    w.config['execution_settings']['budget_otm_all_symbols']=True
    w.enter('QQQ',combo(),pd.Timestamp(datetime.now(timezone.utc)-timedelta(seconds=13)),feed)
    assert not w.orders and any('超过12秒' in log for log in w.logs)


def test_multiple_stock_caches_share_subscription_limit_and_release_on_stop(warmed):
    import copy
    w,feed,loop=warmed;stock_feed(w,feed)
    feed['chain'].strikes=list(range(80,141))
    w.feeds={s:copy.deepcopy(feed) for s in ('QQQ','NVDA','AAPL','MU','META','TSLA','GOOGL')}
    w.maintain_market_data(datetime.now(timezone.utc),'run')
    loop.run_until_complete(asyncio.gather(*(f['spx_prepare_task'] for f in w.feeds.values())))
    assert sum(len(f['spx_quotes']) for f in w.feeds.values())<=48
    assert all(len(f['spx_quotes'])>0 for f in w.feeds.values())
    assert w.rule_calls==[99]  # Concurrent symbols share one request per rule ID.
    w.maintain_market_data(datetime.now(timezone.utc),'stop')
    assert all(not f['spx_quotes'] for f in w.feeds.values())
    assert not w.orders


def test_current_window_keeps_quotes_until_actual_cutoff(warmed):
    w,feed,loop=warmed;stock_feed(w,feed)
    now=datetime.now(timezone.utc)
    w.entry_window=lambda symbol,when,f:when<now+timedelta(seconds=30)
    w.maintain_market_data(now,'run')
    assert 'spx_prepare_task' in feed
    loop.run_until_complete(feed['spx_prepare_task'])
    assert feed['spx_quotes']


def test_shared_quote_budget_keeps_lower_atm_when_stock_falls(warmed):
    w,feed,loop=warmed;stock_feed(w,feed)
    feed['chain'].strikes=list(range(80,141))
    w.prices[98]=3.5
    loop.run_until_complete(w.prepare_spx_quotes(feed,'QQQ',24))
    assert len(feed['spx_quotes'])==24
    assert all(k in feed['spx_quotes'] for k in (97,98,99,100,101,102,103))
    feed['ticker'].bid=97.99;feed['ticker'].ask=98.01
    w.ib.sleep=lambda *args:pytest.fail('Falling price must not require signal-time wait')
    c,*_=w.contract('QQQ',feed,datetime.now(timezone.utc))
    assert c.strike==98 and not c._zday_budget_otm


def test_atm_move_refreshes_during_signal_seconds_without_blocking(warmed):
    w,feed,loop=warmed;stock_feed(w,feed)
    feed['chain'].strikes=list(range(80,141))
    loop.run_until_complete(w.prepare_spx_quotes(feed,'QQQ',24))
    now=datetime.now(timezone.utc).replace(second=6)
    feed['ticker'].time=now
    feed['spx_prepare_at']=now-timedelta(seconds=6)
    feed['ticker'].bid=95.99;feed['ticker'].ask=96.01
    w.maintain_market_data(now,'run')
    task=feed['spx_prepare_task']
    assert not task.done()
    # The task reads the real current clock; restore a fresh timestamp for it.
    feed['ticker'].time=datetime.now(timezone.utc)
    loop.run_until_complete(task)
    assert feed['spx_prepared_anchor']==96 and 96 in feed['spx_quotes']
    assert not w.orders
