import pandas as pd
import pytest
import engine
from paper_logic import exit_reason

@pytest.mark.parametrize('scale',[100,700,7000])
@pytest.mark.parametrize('minutes,threshold',[(1,.0005),(3,.001)])
def test_percent_exit_scale_boundary_and_designated_bar(scale,minutes,threshold):
    frame=pd.DataFrame({'open':[float(scale)]*5,'close':[float(scale)]*5},index=pd.date_range('2026-10-30 09:30',periods=5,freq='min',tz='America/New_York'))
    rule=dict(type='entry_gain_pct',minutes=minutes,threshold=threshold)
    frame.iloc[minutes-1,1]=scale*(1+threshold)
    assert engine.exit_trade(frame,0,rule)[3]=='session_close'
    assert exit_reason(frame.iloc[:minutes],frame.index[0],rule,None) is None
    frame.iloc[minutes-1,1]=scale*(1+threshold+.00001)
    assert engine.exit_trade(frame,0,rule)[0]==minutes-1
    assert exit_reason(frame.iloc[:minutes],frame.index[0],rule,None)
    assert exit_reason(frame.iloc[:minutes-1],frame.index[0],rule,None) is None
    frame.iloc[minutes-1,1]=scale
    frame.iloc[minutes,1]=scale*1.02
    assert engine.exit_trade(frame,0,rule)[3]=='session_close'
    assert exit_reason(frame,frame.index[0],rule,None) is None

def test_three_bar_cumulative_not_third_candle_body_and_no_overnight():
    frame=pd.DataFrame({'open':[100.,101.,102.,100.],'close':[100.05,100.08,100.11,100.]},index=pd.date_range('2026-10-30 15:56',periods=4,freq='min',tz='America/New_York'))
    rule=dict(type='entry_gain_pct',minutes=3,threshold=.001)
    assert engine.exit_trade(frame,0,rule)[0]==2
    assert engine.exit_trade(frame.iloc[:2],0,rule)[3]=='session_close'
    assert exit_reason(frame.iloc[:3],frame.index[0],rule,None)
