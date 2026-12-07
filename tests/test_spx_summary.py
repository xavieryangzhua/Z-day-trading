from datetime import datetime,timedelta
from copy import deepcopy
from paper_calendar import NY
from spx_summary import summarize,SignalHold

NOW=datetime(2026,11,12,13,tzinfo=NY)


def fixture(direction=1):
    a=dict(buy=80,sell=20,unknown=10)
    b=dict(buy=20,sell=80,unknown=10)
    if direction<0:a,b=b,a
    rows=[(k,{'C':dict(aggressor=deepcopy(a),flow=150,flow_previous=100),
              'P':dict(aggressor=deepcopy(b),flow=150,flow_previous=100)})
          for k in (7620,7625,7630,7635,7640)]
    return dict(status='running',when=NOW,cash=True,spot=7630,
                spot_previous=7630/(1+direction*.0006),spot_age=0,rows=rows)


def test_symmetric_call_put_scores_are_not_win_rates():
    for sign,side in [(1,'Call'),(-1,'Put')]:
        r=summarize(fixture(sign),NOW)
        assert r['candidate']==side
        assert r[side.lower()+'_score']==100
        assert r['win_rate'] is None
        assert r['coverage']>0.9


def test_disagreement_no_activity_or_low_coverage_means_watch():
    d=fixture();d['spot_previous']=d['spot']*1.001
    assert summarize(d,NOW)['candidate'] is None
    d=fixture()
    for _,legs in d['rows']:
        for leg in legs.values():leg['flow']=100
    assert summarize(d,NOW)['candidate'] is None
    d=fixture()
    d['rows'][0][1]['C']['aggressor']['unknown']=2000
    r=summarize(d,NOW)
    assert r['candidate'] is None and r['call_score'] is None


def test_missing_stale_paused_and_small_bases_do_not_score():
    for update in [dict(status='paused'),dict(status='stopped'),dict(spot=None),
                   dict(spot_age=6),dict(spot_previous=None),dict(when=NOW-timedelta(seconds=11))]:
        r=summarize({**fixture(),**update},NOW)
        assert r['candidate'] is None and r['call_score'] is None
    d=fixture()
    for _,legs in d['rows']:
        for leg in legs.values():leg['flow_previous']=1
    assert summarize(d,NOW)['call_score'] is None
    d=fixture();d['rows'][0][1]['P']['aggressor']=None
    assert summarize(d,NOW)['call_score'] is None


def test_far_strike_spike_does_not_dominate_near_atm_summary():
    d=fixture()
    d['rows'].append((8000,{'C':dict(aggressor=dict(buy=0,sell=1000000,unknown=0)),
                            'P':dict(aggressor=dict(buy=1000000,sell=0,unknown=0))}))
    assert summarize(d,NOW)['candidate']=='Call'


def test_hold_requires_elapsed_fresh_time_and_resets_on_every_invalid_case():
    h=SignalHold()
    for t in range(16):ready,elapsed=h.update('Call',(1,2),t)
    assert ready and elapsed==15
    assert h.update(None,(),16)==(False,0)
    for _ in range(20):assert h.update('Call',(1,2),17)==(False,0)
    assert h.update('Call',(1,2),30)==(False,0)  # missing interval
    assert h.update('Put',(1,2),31)==(False,0)
    assert h.update('Put',(2,3),32)==(False,0)
    assert h.update('Put',(2,3),31)==(False,0)  # backwards snapshot


def test_ui_unknown_win_rate_and_no_order_actions(monkeypatch):
    from streamlit.testing.v1 import AppTest
    import spx_heatmap_ui as ui
    monkeypatch.setattr(ui.spx_manual_ui.book,'read',lambda:({},[]))
    app=AppTest.from_string("from spx_heatmap_ui import summary_panel\nsummary_panel({'status':'stopped'})").run()
    assert not app.exception
    assert app.metric[0].value=='观望'
    assert app.metric[3].value=='尚未验证'
    assert not app.button


def test_ui_confirmed_tendency_is_suppressed_by_existing_position(monkeypatch):
    from datetime import timezone
    from streamlit.testing.v1 import AppTest
    from unittest.mock import Mock
    import spx_heatmap_ui as ui
    d=fixture();d['when']=datetime.now(NY)
    snapshot=dict(connected=True,updated=datetime.now(timezone.utc).isoformat(),
                  account='U1234567',port=4001,positions=[],orders=[])
    monkeypatch.setattr(ui.spx_manual_ui.book,'read',lambda:(snapshot,[]))
    enqueue=Mock();monkeypatch.setattr(ui.spx_manual_ui.book,'enqueue',enqueue)
    monkeypatch.setattr(ui.live_profile,'defaults',lambda:dict(account='U1234567',port=4001))
    monkeypatch.setattr(ui,'summary_test_data',d,raising=False)
    h=SignalHold();stamp=d['when'].timestamp()
    for second in range(16):h.update('Call',(7620,7625,7630,7635,7640),stamp-16+second)
    app=AppTest.from_string('import spx_heatmap_ui as ui\nui.summary_panel(ui.summary_test_data)')
    app.session_state['hm_summary_hold']=h
    app.run()
    assert not app.exception and app.metric[0].value=='偏向买 Call'
    assert app.metric[3].value=='尚未验证'
    snapshot['positions']=[{'quantity':1}]
    app.run()
    assert app.metric[0].value=='观望'
    enqueue.assert_not_called()
