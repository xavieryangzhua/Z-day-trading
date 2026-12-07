from datetime import datetime, timedelta

from paper_calendar import NY
from spx_flow_history import FlowHistory


NOW = datetime(2026, 11, 12, 13, tzinfo=NY)


def frame(seconds=0, **changes):
    d = dict(status='running', when=NOW+timedelta(seconds=seconds),
             expiry='20261112', spot=7630, spot_age=0,
             rows=[(7630, {'C': {'con_id': 1, 'aggressor': dict(buy=30, sell=10, unknown=10)},
                           'P': {'con_id': 2, 'aggressor': dict(buy=5, sell=15, unknown=0)}})])
    return {**d, **changes}


def add(h, seconds=0, **changes):
    d = frame(seconds, **changes)
    h.observe(d, d['when'])


def side(lines, name='Call'):
    return [p for p in lines if p['side'] == name]


def test_samples_are_rolling_values_not_cumulative_and_shared_refreshes_deduplicate():
    h = FlowHistory()
    for t in [0, 0, 1, 2, 2, 0, 4]:
        add(h, t)
    lines, _ = h.view(NOW+timedelta(seconds=4))
    assert [p['value'] for p in side(lines)] == [20, 20, 20]
    assert [p['value'] for p in side(lines, 'Put')] == [-10, -10, -10]
    assert side(lines)[0]['coverage'] == .8
    assert len({p['segment'] for p in side(lines)}) == 1
    assert side(lines)[0]['time'] == '2026-11-12T13:00:00'


def test_missing_side_breaks_only_that_curve_and_never_fills_zero():
    h = FlowHistory()
    add(h)
    d = frame(2)
    d['rows'][0][1]['C']['aggressor'] = None
    h.observe(d, d['when'])
    add(h, 4)
    lines, _ = h.view(NOW+timedelta(seconds=4))
    assert len(side(lines)) == 2
    assert len({p['segment'] for p in side(lines)}) == 2
    assert len(side(lines, 'Put')) == 3
    assert len({p['segment'] for p in side(lines, 'Put')}) == 1


def test_stale_spot_only_breaks_weighted_curve():
    h = FlowHistory()
    add(h)
    add(h, 2, spot_age=6)
    add(h, 4)
    raw, _ = h.view(NOW+timedelta(seconds=4))
    weighted, _ = h.view(NOW+timedelta(seconds=4), metric='weighted')
    assert len({p['segment'] for p in side(raw)}) == 1
    assert len({p['segment'] for p in side(weighted)}) == 2
    assert len(side(weighted)) == 2


def test_pause_and_unsampled_outage_break_lines_without_fake_points():
    for failure in [{'status': 'paused'}, {'status': 'stopped'}, {'message': '断流'}]:
        h = FlowHistory()
        add(h)
        add(h, 1, **failure)
        add(h, 2)
        add(h, 10)
        lines, _ = h.view(NOW+timedelta(seconds=10))
        assert len(side(lines)) == 3
        assert len({p['segment'] for p in side(lines)}) == 3


def test_stale_and_future_frames_are_not_recorded():
    h = FlowHistory()
    add(h)
    h.observe(frame(), NOW+timedelta(seconds=11))
    h.observe(frame(20), NOW+timedelta(seconds=12))
    add(h, 14)
    lines, _ = h.view(NOW+timedelta(seconds=14))
    assert len(side(lines)) == 2
    assert len({p['segment'] for p in side(lines)}) == 2


def test_window_change_marks_event_and_splits_even_during_warmup():
    h = FlowHistory()
    add(h)
    d = frame(2)
    d['rows'][0] = (7635, d['rows'][0][1])
    d['rows'][0][1]['C']['con_id'] = 3
    d['rows'][0][1]['C']['aggressor'] = None
    h.observe(d, d['when'])
    d['when'] += timedelta(seconds=2)
    d['rows'][0][1]['C']['aggressor'] = dict(buy=30, sell=10, unknown=10)
    h.observe(d, d['when'])
    lines, marks = h.view(d['when'])
    assert len(marks) == 1 and marks[0]['low'] == 7635
    assert len({p['segment'] for p in side(lines, 'Put')}) == 2
    assert len({p['segment'] for p in side(lines)}) == 2
    weighted, _ = h.view(d['when'], metric='weighted')
    assert side(weighted)[-1]['value'] == 22


def test_retention_view_ranges_and_new_york_day_reset():
    h = FlowHistory()
    for t in range(0, 1901, 2):
        add(h, t)
    now = NOW+timedelta(seconds=1900)
    assert h.points[0]['when'] == NOW+timedelta(seconds=100)
    assert len(side(h.view(now, 5)[0])) == 151
    assert len(side(h.view(now, 15)[0])) == 451
    assert len(side(h.view(now, 30)[0])) == 901
    h.observe({'status': 'stopped'}, NOW+timedelta(days=1))
    assert not h.points


def test_volume_history_preserves_old_net_samples_and_gaps_missing_volume():
    h=FlowHistory()
    add(h)
    # Old cached points have no total-volume keys; they must not be backfilled.
    for item in h.points[0]['sides'].values():
        item.pop('traded',None)
    for t in (2,4,6):
        d=frame(t)
        d['rows'][0][1]['C']['flow']=None if t==4 else 150
        d['rows'][0][1]['P']['flow']=20
        h.observe(d,d['when'])
    volume,_=h.view(NOW+timedelta(seconds=6),metric='traded')
    assert [p['value'] for p in side(volume)]==[150,150]
    assert len({p['segment'] for p in side(volume)})==2
    assert [p['value'] for p in side(volume,'Put')]==[20,20,20]
    assert len(side(h.view(NOW+timedelta(seconds=6))[0]))==4


def test_partial_membership_changes_split_each_metric_independently():
    h=FlowHistory()
    for t,missing in [(0,0),(2,0),(4,1),(6,None)]:
        d=frame(t)
        d['rows']=[(7630+i*5,{'C':{'con_id':i+10,'flow':100+i,
                                  'aggressor':None if missing==i else dict(buy=10+i,sell=0,unknown=2)},
                             'P':{'con_id':i+20,'flow':20,
                                  'aggressor':dict(buy=3,sell=0,unknown=1)}}) for i in range(3)]
        h.observe(d,d['when'])
    lines,_=h.view(NOW+timedelta(seconds=6))
    call=side(lines)
    assert [p['value'] for p in call]==[23,23,22,33]
    assert [p['scope'] for p in call]==['部分数据 · 2/3 档']*3+['完整 · 3/3 档']
    assert call[0]['segment']==call[1]['segment']
    assert len({p['segment'] for p in call})==3
    assert len({p['segment'] for p in side(lines,'Put')})==1
    volume,_=h.view(NOW+timedelta(seconds=6),metric='traded')
    assert len({p['segment'] for p in side(volume)})==1
    assert all(p['value']==303 for p in side(volume))


def test_partial_table_labels_are_visible_without_opening_help():
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_string('''
from datetime import datetime
from paper_calendar import NY
from spx_heatmap_ui import flow_totals_panel
now=datetime(2026,11,12,13,tzinfo=NY)
data=dict(status='running',when=now,spot=7630,spot_age=0,
    rows=[(7630,{'C':dict(flow=100,aggressor=dict(buy=20,sell=5,unknown=2))}),
          (7635,{'C':dict(flow=100,aggressor=None)})])
flow_totals_panel(data,now)
''').run(timeout=30)
    assert not app.exception
    assert any('部分数据 · 1/2 档' in m.value and '已有档位小计' in m.value for m in app.markdown)
    assert any('Call 估算缺失：7635' in c.value for c in app.caption)


def test_chart_renders_populated_and_empty_without_broker_access():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string('''
from datetime import datetime, timedelta
from paper_calendar import NY
from spx_heatmap_ui import flow_history_panel, flow_history
now = datetime(2026, 11, 12, 13, tzinfo=NY)
flow_history(99999).points.clear()
flow_history(99999).last = None
for t in range(0, 6, 2):
    stamp = now + timedelta(seconds=t)
    data = dict(status='running', when=stamp, spot=7630, spot_age=0,
                rows=[(7630+t, {'C': {'flow': 100, 'aggressor': dict(buy=20, sell=5, unknown=3)},
                               'P': {'flow': 30, 'aggressor': dict(buy=3, sell=10, unknown=2)}})])
    flow_history(99999).observe(data, stamp)
flow_history_panel(data, stamp, 99999)
''').run(timeout=30)
    assert not app.exception
    assert len(app.get('vega_lite_chart')) == 2
    empty = AppTest.from_string('''
from datetime import datetime
from paper_calendar import NY
from spx_heatmap_ui import flow_history_panel
flow_history_panel({'status': 'stopped'}, datetime(2026, 11, 12, 13, tzinfo=NY), 99998)
''').run(timeout=30)
    assert not empty.exception
    assert not empty.get('vega_lite_chart')
    assert any('趋势等待有效买卖估算' in c.value for c in empty.caption)
