from datetime import datetime,timedelta

import pytest

from paper_calendar import NY
from spx_flow_motion import FlowMotion, MotionTrend

NOW=datetime(2026,11,12,13,tzinfo=NY)


def data(t,entered=(300,500,20),expired=(0,0,0),epoch='a'):
    a=dict(buy=entered[0]-expired[0],sell=entered[1]-expired[1],unknown=entered[2]-expired[2],
           motion=dict(epoch=epoch,entered=entered,expired=expired))
    return dict(status='running',when=NOW+timedelta(seconds=t),expiry='20261112',
                rows=[(7600,{'C':dict(con_id=1,aggressor=a),'P':dict(con_id=2,aggressor=a)})])


def put(h,d,seconds=10):return h.update(d,d['when'],seconds)


def test_old_sells_expiring_raise_net_with_no_new_buys():
    h=FlowMotion()
    for t in range(0,10,2):put(h,data(t))
    r=put(h,data(10,expired=(0,400,0)))
    c=r['sides']['C']
    assert r['seconds']==10
    assert c['incoming']==[0,0,0] and c['outgoing']==[0,400,0]
    assert (c['new_net'],c['expiry_net'],c['delta'])==(0,400,400)
    assert put(h,data(10,expired=(0,400,0)))==r


def test_new_and_expired_contributions_reconcile_with_unknown_separate():
    h=FlowMotion()
    put(h,data(0),2)
    c=put(h,data(2,entered=(330,510,27),expired=(15,5,3)),2)['sides']['C']
    assert c['incoming']==[30,10,7] and c['outgoing']==[15,5,3]
    assert (c['new_net'],c['expiry_net'],c['delta'])==(20,-10,10)


@pytest.mark.parametrize('failure',['epoch','missing','con_id','corrupt'])
def test_uncomparable_contracts_are_excluded_not_called_new_trades(failure):
    h=FlowMotion()
    put(h,data(0),2)
    d=data(2)
    leg=d['rows'][0][1]['C']
    if failure=='epoch':leg['aggressor']['motion']['epoch']='new'
    if failure=='missing':leg['aggressor']=None
    if failure=='con_id':leg['con_id']=9
    if failure=='corrupt':leg['aggressor']['buy']+=1
    r=put(h,d,2)
    assert r['sides']['C']['used']==0 and r['sides']['C']['incoming'] is None


def test_gap_or_pause_resets_interval_and_missing_intermediate_excludes_leg():
    h=FlowMotion()
    put(h,data(0))
    assert put(h,data(10))['reason']
    h.update(dict(status='paused'),NOW+timedelta(seconds=11))
    assert put(h,data(12))['reason']
    h=FlowMotion()
    for t in range(0,12,2):
        d=data(t)
        if t==4:d['rows'][0][1]['C']['aggressor']=None
        r=put(h,d)
    assert r['sides']['C']['used']==0 and r['sides']['P']['used']==1


def test_counters_require_exact_events_and_do_not_guess_from_net():
    h=FlowMotion()
    for t in (0,2):
        d=data(t)
        for leg in d['rows'][0][1].values():leg['aggressor'].pop('motion',None)
        r=put(h,d,2)
    assert r['sides']['C']['used']==0


def test_ui_shows_both_contributions_without_broker_calls():
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_string('''
from datetime import datetime,timedelta
from paper_calendar import NY
from spx_heatmap_ui import flow_motion_panel,motion_history
now=datetime(2026,11,12,13,tzinfo=NY)
motion_history(99997).frames.clear()
for t in range(0,12,2):
    stamp=now+timedelta(seconds=t)
    a=dict(buy=300,sell=100 if t==10 else 500,unknown=0,
           motion=dict(epoch='a',entered=(300,500,0),expired=(0,400 if t==10 else 0,0)))
    d=dict(status='running',when=stamp,rows=[(7600,{'C':dict(aggressor=a)})])
    motion_history(99997).update(d,stamp)
flow_motion_panel(d,stamp,99997)
''').run(timeout=30)
    assert not app.exception
    html=''.join(m.value for m in app.markdown)
    assert '新增估买' in html and '移出估卖' in html and '+400' in html
    assert len(app.get('vega_lite_chart'))==2


def test_trend_keeps_intervals_separate_and_deduplicates_refreshes():
    h=MotionTrend();engine=FlowMotion()
    for t in range(0,42,2):
        d=data(t,entered=(300+2*t,500+t,20))
        h.observe(engine,d,d['when'])
    n=len(h.points)
    h.observe(engine,d,d['when'])
    assert len(h.points)==n
    for seconds in (2,10,30):
        rows=h.view(d['when'],seconds=seconds)
        last=rows[-3:]
        assert [p['value'] for p in last]==[seconds,0,seconds]
        assert all(p['interval']==seconds for p in last)
        assert last[0]['new_buy']==2*seconds and last[0]['new_sell']==seconds
    assert h.view(d['when'],side='P')[-3:]==h.view(d['when'],side='C')[-3:]


def test_trend_splits_same_count_contract_changes_and_outage():
    h=MotionTrend();engine=FlowMotion()
    for t in range(0,14,2):
        d=data(t)
        if t>=6:
            d['rows'][0][1]['C']['con_id']=9
        h.observe(engine,d,d['when'])
    rows=h.view(d['when'],seconds=2)
    call_segments={p['segment'] for p in rows if p['series']=='新增净量'}
    assert len(call_segments)==2
    h.observe(engine,{'status':'paused'},NOW+timedelta(seconds=13))
    for t in (14,16):
        d=data(t);h.observe(engine,d,d['when'])
    rows=h.view(d['when'],seconds=2)
    assert len({p['segment'] for p in rows if p['series']=='新增净量'})==3
    assert not any(p['time']=='2026-11-12T13:00:14' for p in rows)


def test_trend_partial_scope_and_real_zero_are_visible():
    h=MotionTrend();engine=FlowMotion()
    for t in (0,2):
        d=data(t)
        d['rows'].append((7605,{'C':{'con_id':3,'aggressor':None}}))
        h.observe(engine,d,d['when'])
    rows=h.view(d['when'],seconds=2)
    assert len(rows)==3 and all(p['value']==0 for p in rows)
    assert all(p['scope']=='部分数据 · 1/2 档' for p in rows)


def test_trend_bounded_retention_and_new_york_day_reset():
    h=MotionTrend();engine=FlowMotion()
    for t in range(0,1901,4):
        d=data(t);h.observe(engine,d,d['when'])
    assert h.points[0]['when']>=d['when']-timedelta(minutes=30)
    short=h.view(d['when'],minutes=5)
    long=h.view(d['when'],minutes=30)
    assert len(long)>len(short)>0
    h.observe(engine,{'status':'stopped'},NOW+timedelta(days=1))
    assert not h.points


def test_cumulative_counts_each_event_once_not_rolling_windows_or_expiration():
    h=MotionTrend();engine=FlowMotion()
    for t in range(0,42,2):
        d=data(t,entered=(300+3*t,500+t,20+t),expired=(0,5*t,0))
        # Put has a distinct net-sell stream.
        d['rows'][0][1]['P']['aggressor']=data(t,entered=(300,500+t,20))['rows'][0][1]['P']['aggressor']
        h.observe(engine,d,d['when'])
        h.observe(engine,d,d['when'])
    rows=h.cumulative_view(d['when'])
    call=[r for r in rows if r['side']=='Call'];put=[r for r in rows if r['side']=='Put']
    assert len(call)==21 and call[0]['value']==0
    assert call[-1]['value']==80 and put[-1]['value']==-40
    assert (call[-1]['new_buy'],call[-1]['new_sell'],call[-1]['new_unknown'])==(120,40,40)
    for n in (2,10,30):h.view(d['when'],seconds=n)
    assert h.cumulative_view(d['when'])==rows


@pytest.mark.parametrize('change',['epoch','missing','window','decrease','pause'])
def test_cumulative_breaks_and_rebases_when_comparability_is_lost(change):
    h=MotionTrend();engine=FlowMotion()
    for t in range(0,12,2):
        d=data(t,entered=(300+t,500,20))
        if t==4 and change=='pause':
            h.observe(engine,dict(status='paused'),d['when']);continue
        if t==4 and change=='missing':d['rows'][0][1]['C']['aggressor']=None
        if t>=4 and change=='epoch':d['rows'][0][1]['C']['aggressor']['motion']['epoch']='b'
        if t>=4 and change=='window':d['rows'][0][1]['C']['con_id']=99
        if t>=4 and change=='decrease':
            d['rows'][0][1]['C']['aggressor']=data(t,entered=(100+t,500,20))['rows'][0][1]['C']['aggressor']
        h.observe(engine,d,d['when'])
    rows=[r for r in h.cumulative_view(d['when']) if r['side']=='Call']
    assert len({r['segment'] for r in rows})==2
    assert rows[-1]['value']==(4 if change in ('pause','missing') else 6)


def test_cumulative_range_baseline_partial_and_old_history_not_reconstructed():
    h=MotionTrend();engine=FlowMotion()
    for t in range(0,402,2):
        d=data(t,entered=(300+t,500,20))
        d['rows'].append((7605,{'C':{'con_id':3,'aggressor':None}}))
        h.observe(engine,d,d['when'])
    short=[r for r in h.cumulative_view(d['when'],minutes=5) if r['side']=='Call']
    assert short[0]['value']==0 and short[-1]['value']==300
    assert short[-1]['scope']=='部分数据 · 1/2 档'
    long=[r for r in h.cumulative_view(d['when'],minutes=15) if r['side']=='Call']
    assert long[-1]['value']==400
    for p in h.points:p.pop('counters')
    assert h.cumulative_view(d['when'])==[]
