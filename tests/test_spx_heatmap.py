from types import SimpleNamespace as Obj

from eventkit import Event

import spx_heatmap as hm


def test_day_volume_is_not_imputed_as_recent_flow():
    w = hm.Window()
    for t in range(60):
        assert w.read(t, 1400+t) is None
    assert w.read(60, 1460) == 60
    assert w.read(61, 1460) == 59
    assert w.read(62, 3) is None  # IB corrected/reset the counter
    for t in range(63, 122):
        assert w.read(t, 3) is None
    assert w.read(122, 3) == 0
    assert w.read(135, 57) is None  # missed collection, cannot bridge the gap
    assert w.read(136, None) is None


def test_put_uses_its_own_oi_and_volume_and_rejects_stale_delayed_data(monkeypatch):
    clock = [10.]
    monkeypatch.setattr(hm,'monotonic',lambda:clock[0])
    def tick(kind, size):
        return Obj(tickType=kind,size=size)
    t = Obj(updateEvent=Event(),contract=Obj(right='P',conId=1),marketDataType=1,
            modelGreeks=Obj(gamma=.01),ticks=[tick(8,150),tick(27,900),tick(28,100),tick(30,999)])
    leg = hm.Leg(t)
    leg.update(t)
    assert leg.read(10,5000) == dict(volume=150,flow=None,oi=100,gross=25,con_id=1,
                                   oi_previous=None,flow_previous=None,aggressor=None,iv=None,aggressor_status="等待成交明细（未收到 RT77）")
    assert leg.read(11,None)['gross'] is None
    assert all(v is None for k,v in leg.read(60,5000).items() if k not in ('con_id','aggressor_status'))
    clock[0]=61
    t.ticks=[tick(8,155)]
    leg.update(t)
    assert leg.read(61,5000)['gross'] is None  # new volume is not a new Greek
    t.marketDataType=3
    leg.update(t)
    assert all(v is None for k,v in leg.read(62,5000).items() if k not in ('con_id','aggressor_status'))


def test_subscription_window_uses_only_listed_strikes():
    strikes = [5000 + 5*i for i in range(80) if i != 40]
    result = hm.strike_window(strikes,5201)
    assert result[len(result)//2] == 5205 and 5200 not in result
    assert len(result)*2+1 == 35


def test_adjacent_volume_windows_and_oi_decrease(monkeypatch):
    clock = [0.]
    monkeypatch.setattr(hm, 'monotonic', lambda: clock[0])
    ticker = Obj(updateEvent=Event(), contract=Obj(right='C',conId=1), marketDataType=1,
                 modelGreeks=None, ticks=[])
    leg = hm.Leg(ticker)
    for second in range(121):
        clock[0] = second
        # First minute trades 60 contracts; next minute trades 120.
        volume = 1000+min(second,60)+max(0,second-60)*2
        ticker.ticks = [Obj(tickType=8,size=volume),
                        Obj(tickType=27,size=1000 if second<120 else 900)]
        leg.update(ticker)
        row = leg.read(second, None)
        if second == 60:
            assert row['flow'] == 60 and row['flow_previous'] is None
            assert row['oi_previous'] == 1000
    assert row['flow'] == 120 and row['flow_previous'] == 60
    assert row['oi'] == 900 and row['oi_previous'] == 1000
    # A cumulative-volume reset invalidates both adjacent intervals.
    ticker.ticks = [Obj(tickType=8,size=10)]
    clock[0] = 121
    leg.update(ticker)
    reset = leg.read(121,None)
    assert reset['flow'] is None and reset['flow_previous'] is None


def test_change_labels_zero_missing_and_signed():
    from spx_heatmap_ui import change_label
    assert change_label(300,200) == '+50.0%'
    assert change_label(100,200) == '-50.0%'
    assert change_label(0,200) == '-100.0%'
    assert change_label(900,1000) == '-10.0%'
    assert change_label(0,0) == '0.0%'
    assert change_label(20,0) == '从 0 增加'
    assert change_label(None,100) == '—'
    assert change_label(100,None) == '—'


def test_minute_comparison_rolls_forward_each_second():
    from spx_heatmap_ui import change_label
    window=hm.Window()
    observed=[]
    for second in range(123):
        volume=1000+min(second,60)+2*max(0,second-60)
        recent=window.read(second,volume)
        if second>=120:
            previous=window.ago(second,60)-window.ago(second,120)
            observed.append((recent,previous,change_label(recent,previous)))
    assert observed==[(120,60,'+100.0%'),(120,61,'+96.7%'),(120,62,'+93.5%')]


def test_feed_requires_start_and_pause_stop_ignore_late_packets(monkeypatch):
    from threading import Event
    entered,release = Event(),Event()
    def collect(publish,active,port):
        publish({'rows':[(7500,{})]})
        entered.set()
        assert release.wait(2)
        publish({'message':'late error'})
    monkeypatch.setattr(hm,'collect',collect)
    feed=hm.Feed()
    assert feed.snapshot()=={'status':'stopped'}
    assert feed.thread is None
    feed.start()
    assert entered.wait(2)
    thread=feed.thread
    feed.pause()
    assert feed.snapshot()=={'status':'paused','rows':[(7500,{})]}
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    assert 'message' not in feed.snapshot()
    feed.stop()
    assert feed.snapshot()=={'status':'stopped'}


def test_restart_waits_for_old_collector_and_stopping_cancels_retry(monkeypatch):
    from threading import Event
    entered,release,restarted = Event(),Event(),Event()
    calls=[]
    def collect(publish,active,port):
        calls.append(port)
        if len(calls)==1:
            entered.set()
            assert release.wait(2)
            publish({'message':'obsolete'})
        else:
            restarted.set()
            raise ConnectionError('test disconnected')
    monkeypatch.setattr(hm,'collect',collect)
    feed=hm.Feed(4001)
    feed.start()
    assert entered.wait(2)
    feed.pause()
    feed.start()
    assert calls==[4001]
    release.set()
    assert restarted.wait(2)
    thread=feed.thread
    feed.stop()
    thread.join(2)
    assert not thread.is_alive() and len(calls)==2
    assert feed.snapshot()=={'status':'stopped'}


def test_heatmap_controls_without_connecting(monkeypatch):
    from streamlit.testing.v1 import AppTest
    import spx_heatmap_ui as ui
    feed=hm.Feed()
    monkeypatch.setattr(feed,'_launch',lambda:None)
    monkeypatch.setattr(ui,'feed',lambda port:feed)
    app=AppTest.from_string("import spx_heatmap_ui as ui\nui.live_board('flow',4002)").run()
    assert not app.exception and feed.status=='stopped'
    next(b for b in app.button if b.label=='开启行情').click().run()
    assert not app.exception and feed.status=='running'
    next(b for b in app.button if b.label=='暂停行情').click().run()
    assert not app.exception and feed.status=='paused'
    assert all('连接失败' not in item.value for item in app.info)
    next(b for b in app.button if b.label=='停止行情').click().run()
    assert not app.exception and feed.snapshot()=={'status':'stopped'}
