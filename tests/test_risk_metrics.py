import pytest
from risk_metrics import TradeRisk


def test_intratrade_drawdown_counts_winners_losers_and_recovered_peaks():
    r=TradeRisk()
    assert r.add(100,[80,140,120],20)['max_adverse_return']==pytest.approx(.2)
    r.add(100,[110,50,60],-40)
    r.add(100,[150,130],30)
    s=r.summary()
    # Global peak 40 during trade1, trough -30 during trade2.
    assert s['max_drawdown_dollars']==pytest.approx(70)
    assert s['max_adverse_return']==pytest.approx(.5)
    assert s['mean_adverse_return']==pytest.approx(.7/3)
    assert s['winners_max_adverse_return']==pytest.approx(.2)
    assert s['mean_win_return']==pytest.approx(.25)
    assert s['mean_loss_return']==pytest.approx(-.4)


def test_empty_zero_and_fee_loss_are_not_winners():
    r=TradeRisk();assert all(v is None for v in r.summary().values())
    r.add(100,[98,98],-2)
    r.add(100,[100],0)
    assert r.summary()['winners_max_adverse_return'] is None
    assert r.summary()['max_drawdown_dollars']==2
    with pytest.raises(ValueError):r.add(100,[50],10)


def test_trade_peak_drawdown_differs_from_entry_loss():
    r=TradeRisk()
    first=r.add(100,[98,200,150],50)
    assert first['max_trade_drawdown_return']==pytest.approx(.25)
    assert first['max_adverse_return']==pytest.approx(.02)
    second=r.add(100,[98,120,60],-40)
    assert second['max_trade_drawdown_return']==pytest.approx(.5)
    r.add(100,[100],0)
    s=r.summary()
    assert s['max_trade_drawdown_return']==pytest.approx(.5)
    assert s['mean_trade_drawdown_return']==pytest.approx((.25+.5+0)/3)


def test_fee_loss_and_negative_liquidation_values_keep_positive_peak():
    r=TradeRisk();r.add(1,[-1],-2)
    assert r.summary()['max_trade_drawdown_return']==2
    from risk_metrics import display
    shown=display(r.summary())
    assert shown['历史最大单笔回撤']==200
    assert shown['平均单笔最大回撤']==200
    assert shown['累计净损益最大回撤 ($)']==2
