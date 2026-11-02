import numpy as np
import pandas as pd
import pytest

import engine,store
from updates.instrument_entry_thresholds import SPECS,apply


def bars(n,symbol):
    d=pd.DataFrame({'open':100.,'high':101.,'low':95.,'close':100.,'volume':1.},
        index=pd.date_range('2026-10-05 09:30',periods=n+1,freq='min',tz='America/New_York'))
    d.attrs['symbol']=symbol
    return d


@pytest.mark.parametrize('spec',SPECS)
@pytest.mark.parametrize('symbol',['QQQ','SPX','NVDA','TSLA','AAPL','META','MU','GOOGL'])
def test_inclusive_threshold_and_causality_at_every_instrument(spec,symbol):
    rule=spec[1];n=rule['minutes'];threshold=rule['index_percent'] if symbol in ('QQQ','SPX') else rule['stock_percent']
    for delta,expected in [(-.00001,False),(0,True),(.00001,True)]:
        d=bars(n,symbol);d.iloc[n-1,d.columns.get_loc('close')]=100-threshold-delta
        assert bool(engine.entry_signals(d,rule)[n]) is expected
        d.iloc[n]=[999,1000,1,1,1]
        assert bool(engine.entry_signals(d,rule)[n]) is expected
        assert np.flatnonzero(engine.entry_signals(d,rule)).tolist()==([n] if expected else [])


@pytest.mark.parametrize('spec',SPECS)
def test_scope_gap_and_no_next_candle(spec):
    rule=spec[1];n=rule['minutes'];d=bars(n,'SPY');d.close=90
    assert not engine.entry_signals(d,rule).any()
    d.attrs['symbol']='META'
    assert not engine.entry_signals(d.iloc[:n],rule).any()
    d.index=d.index[:1].append(d.index[1:]+pd.Timedelta(minutes=1))
    assert not engine.entry_signals(d,rule).any()
    d.attrs['symbol']='UNKNOWN'
    with pytest.raises(ValueError,match='明确'):engine.entry_signals(d,rule)


def test_migration_preserves_ids_other_ideas_and_history(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path);store.initialize()
    original=[]
    for old,rule,name in SPECS:
        item=store.save('buy',name+'旧','原描述');store.register(item['id'],old);original.append(item['id'])
    other=store.save('buy','其他想法','保持原样');before=store.ideas()
    ids=apply();after=store.ideas()
    assert set(ids)==set(original) and len(after)==len(before)
    assert next(x for x in after if x['id']==other['id'])==other
    assert apply()==ids
    for item in after:
        if item['id'] in ids:
            assert store.ready(item) and not item['realize'] and item['version']==2
            assert '1e-10' in item['description'] and 'SPY不产生' in item['description']


@pytest.mark.parametrize('spec',SPECS)
def test_nonpositive_open_and_cross_day_never_trigger(spec):
    rule=spec[1];n=rule['minutes'];d=bars(n,'QQQ')
    d.iloc[0,d.columns.get_loc('open')]=0
    d.iloc[n-1,d.columns.get_loc('close')]=-1
    assert not engine.entry_signals(d,rule).any()
    d=bars(n,'QQQ');d.close=90
    d.index=d.index[:n].append(pd.DatetimeIndex(['2026-10-06 09:30'],tz='America/New_York'))
    assert not engine.entry_signals(d,rule).any()
