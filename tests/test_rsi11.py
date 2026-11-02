import numpy as np
import pandas as pd
import pytest
import engine


def frame(values):
    return pd.DataFrame({'close':values},index=pd.date_range('2026-10-30 09:30',periods=len(values),freq='min',tz='America/New_York'))


@pytest.mark.parametrize('values,expected', [(list(range(20)),100.),(list(range(20,0,-1)),0.),([5]*20,50.)])
def test_rsi11_seed_and_extreme_cases(values,expected):
    b=frame(values);engine.add_web_indicators(b)
    assert b.rsi11.iloc[:11].isna().all()
    assert b.rsi11.iloc[11:].eq(expected).all()
    assert b.rsi14.iloc[:14].isna().all()


def test_wilder_recurrence_and_scale_invariance():
    prices=[100,102,101,104,102,103,100,104,102,103,100,102,101]
    b=frame(prices);engine.add_web_indicators(b)
    changes=np.diff(prices)
    g=np.maximum(changes[:11],0).mean();l=np.maximum(-changes[:11],0).mean()
    assert b.rsi11.iloc[11]==pytest.approx(100*g/(g+l))
    g=(10*g+max(changes[11],0))/11;l=(10*l+max(-changes[11],0))/11
    assert b.rsi11.iloc[12]==pytest.approx(100*g/(g+l))
    scaled=frame(np.array(prices)*70);engine.add_web_indicators(scaled)
    np.testing.assert_allclose(b.rsi11,scaled.rsi11,equal_nan=True)


@pytest.mark.parametrize('threshold',[3,7,10,14,20])
def test_threshold_strict_and_only_closed_bar(threshold):
    b=frame([100]*4);b['rsi11']=[np.nan,threshold,threshold-.001,100]
    r={'type':'rsi11_below','threshold':threshold}
    assert engine.entry_signals(b,r).tolist()==[False,False,False,True]
    b.loc[b.index[-1],'rsi11']=0
    assert engine.entry_signals(b,r).tolist()==[False,False,False,True]


def test_reclaim_uses_rsi11_and_next_bar():
    b=frame([100,102,101]);b['open']=[100,100,100];b['high']=[101,103,102]
    b['rsi11']=[29,30,0];b['rsi14']=[90,90,90]
    assert engine.entry_signals(b,{'type':'rsi11_reclaim'}).tolist()==[False,False,True]
