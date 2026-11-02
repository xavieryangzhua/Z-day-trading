import numpy as np
import pandas as pd
import pytest
import engine,store


def frame(n=61):
    idx=pd.date_range('2026-10-05 09:30',periods=n,freq='min',tz='America/New_York')
    return pd.DataFrame({'open':100.,'high':101.,'low':98.,'close':100.,'volume':1.},index=idx)


@pytest.mark.parametrize('minutes,percent',[(10,.28),(10,.35),(10,.5),(30,.3),(30,.4),(30,.45),(30,.5)])
def test_fixed_boundary_percent_and_equal(minutes,percent):
    d=frame();d.iloc[minutes-1,d.columns.get_loc('close')]=100-percent
    rule={'type':'fixed_window_drop','minutes':minutes,'percent':percent}
    signals=engine.entry_signals(d,rule)
    assert list(np.flatnonzero(signals))==[minutes]
    d.iloc[minutes-1,d.columns.get_loc('close')]=100-percent+.00001
    assert not engine.entry_signals(d,rule).any()


def test_not_rolling_and_no_intrawindow_trigger():
    d=frame();d.loc[d.index[3],'close']=98
    assert not engine.entry_signals(d,{'type':'fixed_window_drop','minutes':10,'percent':.5}).any()
    d.loc[d.index[9],'close']=99
    assert not engine.entry_signals(d.drop(d.index[2]),{'type':'fixed_window_drop','minutes':10,'percent':.5}).any()
    assert not engine.entry_signals(d.iloc[:10],{'type':'fixed_window_drop','minutes':10,'percent':.5}).any()


def test_five_minute_red5_complete_and_reset():
    d=frame(31)
    for i in (4,9,14,19,24,29):d.loc[d.index[i],'close']=99
    assert list(np.flatnonzero(engine.entry_signals(d,{'type':'five_minute_red5'})))==[25,30]
    d.loc[d.index[14],'close']=100
    assert not engine.entry_signals(d,{'type':'five_minute_red5'}).any()


def test_spx_first_touch_and_scope():
    d=frame(5);d[['open','high','low','close']]=[[7610,7611,7605,7606],[7606,7607,7602,7603],[7603,7604,7599,7600],[7600,7604,7599,7603],[7603,7604,7601,7602]]
    assert list(np.flatnonzero(engine.entry_signals(d,{'type':'spx_first_round_touch'})))==[2]
    d.iloc[0,d.columns.get_loc('low')]=7602
    assert not engine.entry_signals(d,{'type':'spx_first_round_touch'}).any()
    with pytest.raises(ValueError,match='SPX'):
        engine.backtest(d,{'implementation':{'type':'spx_first_round_touch'}},[])


def test_exclusions_are_per_symbol_and_pair(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'HOME',tmp_path)
    assert store.excluded('SPY','buy')==set()
    with store.connect() as db:db.execute('INSERT INTO excluded_combinations VALUES(?,?,?,?,?,?)',('SPY','buy','sell','now','bad','{}'))
    assert store.excluded('SPY','buy')=={'sell'}
    assert store.excluded('QQQ','buy')==set()
    assert store.excluded('SPY','other')==set()


def test_spx_gap_skips_untouched_level_but_can_touch_lower_one():
    d=frame(3);d[['open','high','low','close']]=[[7610,7611,7605,7606],[7510,7511,7500,7501],[7501,7505,7499,7503]]
    assert list(np.flatnonzero(engine.entry_signals(d,{'type':'spx_first_round_touch'})))==[2]


def test_fixed_windows_ignore_next_bar_prices():
    d=frame(11);d.loc[d.index[9],'close']=99
    rule={'type':'fixed_window_drop','minutes':10,'percent':.5}
    assert engine.entry_signals(d,rule)[10]
    d.loc[d.index[10],['open','high','low','close']]=[999,1000,1,1]
    assert engine.entry_signals(d,rule)[10]


def test_spx_loader_keeps_index_prices_without_inventing_volume(tmp_path):
    import hashlib,json,equities
    d=frame(390);d['volume']=-1.;d=d.rename_axis('timestamp').reset_index()
    p=tmp_path/'SPX_1min.csv';d.to_csv(p,index=False)
    (tmp_path/'sources.json').write_text(json.dumps([{'symbol':'SPX','asset_type':'index','whatToShow':'TRADES','sha256':hashlib.sha256(p.read_bytes()).hexdigest()}]))
    bars,source=equities.load_stock('SPX',tmp_path)
    assert bars.attrs['symbol']=='SPX'
    assert bars.volume.isna().all() and bars.vwap.isna().all()
    assert len(bars)==390
