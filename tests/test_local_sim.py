import json
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from local_sim import Portfolio, quantity, contract_value, strategy_exit
from scripts.run_local_sim import Feed, session_hours


def combo(symbol='SPY', mean=.1, win=.5, rule=None):
    return dict(id=f'{symbol}:buy:sell', symbol=symbol, mean_return=mean, win_rate=win,
                buy={'name': '测试买入'},
                sell={'name': '测试卖出', 'implementation': rule or {'type': 'fixed', 'minutes': 3}})


def test_strict_thresholds_or_precedence_and_affordability():
    assert quantity(3000, 200, .81, .1) == 14
    assert quantity(3000, 400, .1, .81) == 7
    assert quantity(3000, 200, .8, .8) == 3
    assert quantity(3000, 200, .51, .2) == 3
    assert quantity(3000, 200, .1, .61) == 3
    assert quantity(3000, 200, .5, .6) == 1
    assert quantity(401, 400, 1, 1) == 0
    assert quantity(804, 400, .6, .7) == 2


def pricing(t):
    return dict(expiry=t.normalize()+pd.Timedelta(hours=16),hv=dict(volatility=.2,through_date='2026-10-29'))


def test_shared_cash_no_duplicate_and_restart(tmp_path):
    path = tmp_path/'sim.sqlite3'
    c = combo(mean=.9)
    t = pd.Timestamp('2026-10-30 10:00', tz='America/New_York')
    p = Portfolio(path, [c], ['SPY', 'SPX'])
    assert p.enter(c, 600, t, t, pricing(t))
    cost=p.state['positions']['SPY']['cost']
    assert p.state['cash']==pytest.approx(3000-quantity(3000,cost,.9,.5)*(cost+2))
    assert not p.enter(c, 600, t, t, pricing(t))
    assert not p.enter(combo('SPX'), 6000, t, t, pricing(t))
    resumed = Portfolio(path, symbols=['SPY', 'SPX'])
    assert resumed.state['positions'] == p.state['positions']
    assert resumed.state['cash'] == p.state['cash']


def test_take_profit_includes_fees_and_caps_loss_at_premium(tmp_path):
    c = combo(); t = pd.Timestamp('2026-10-30 10:00', tz='America/New_York')
    p = Portfolio(tmp_path/'sim.sqlite3', [c], ['SPY'])
    p.enter(c, 600, t, t, pricing(t))
    from option_pricing import implied_volatility
    cost=p.state['positions']['SPY']['cost']
    assert not p.tick('SPY',600,t)
    assert p.tick('SPY',610,t+pd.Timedelta(minutes=1))
    assert p.state['cash']>3000
    assert p.state['closed']==p.state['wins']==1
    previous=p.state['cash']
    p.enter(c,600,t,t,pricing(t))
    position=p.state['positions']['SPY']
    expiry=pd.Timestamp(position['expiry'])
    assert contract_value(position,500,expiry)==0
    with pytest.raises(ValueError):contract_value(position,500,expiry+pd.Timedelta(seconds=1))
    assert not p.tick('SPY',500,expiry+pd.Timedelta(seconds=1))
    p.close('SPY',500,expiry,'test')
    assert p.state['cash']==pytest.approx(previous-cost-2)


def test_minute_exit_and_gaps():
    t = pd.Timestamp('2026-10-30 10:00', tz='America/New_York')
    p = dict(boundary=str(t), entry_time=str(t), cost=400, spot=10,
             symbol='SPX',strike=10,expiry=str(pricing(t)['expiry']),volatility=.2,
             combo=combo(rule={'type': 'fixed', 'minutes': 3}))
    idx = pd.date_range(t, periods=3, freq='min')
    closed = pd.DataFrame({'open': [10]*3, 'close': [10]*3}, index=idx)
    assert strategy_exit(p, closed.iloc[:2], t+pd.Timedelta(minutes=2)) is None
    assert strategy_exit(p, closed, t+pd.Timedelta(minutes=3))
    assert strategy_exit(p, closed.drop(idx[1]), t+pd.Timedelta(minutes=3)) is None


def test_early_close_and_stale_delayed_quotes():
    detail = NS(timeZoneId='US/Eastern', liquidHours='20261127:0930-20261127:1300;20261128:CLOSED')
    now = pd.Timestamp('2026-11-27 12:00', tz='America/New_York')
    assert session_hours(detail, now.date())[0][1].hour == 13
    feed = Feed.__new__(Feed)
    feed.global_block = False; feed.blocked = set()
    feed.feeds = {'SPY': {'ticker': NS(marketDataType=1), 'last': (600, now)}}
    assert feed.fresh('SPY', now) == (600, now)
    assert feed.fresh('SPY', now+pd.Timedelta(seconds=16)) is None
    feed.feeds['SPY']['ticker'].marketDataType = 3
    assert feed.fresh('SPY', now) is None
