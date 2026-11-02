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
