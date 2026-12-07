from spx_aggressor import Aggressor


def raw(price,size,total,wall=1000):
    return f'{price};{size};{wall*1000};{total};1;true'


def ready():
    a=Aggressor();a.trade(raw(2,1,100),0,1000)
    a.quote('bid',2,60);a.quote('ask',2.1,60)
    return a


def test_exact_quotes_missing_volume_and_duplicate():
    a=ready()
    a.trade(raw(2.1,3,110,1060),60,1060)
    a.trade(raw(2.1,3,110,1060),60,1060)
    a.trade(raw(2,2,112,1061),61,1061)
    r=a.read(61)
    assert (r['buy'],r['sell'],r['unknown'])==(3,2,7)
    assert r['coverage']==5/12 and r['buy_share']==3/5
    expired=a.read(121)
    assert all(expired[k]==0 for k in ('buy','sell','unknown'))
    assert expired['coverage'] is expired['buy_share'] is None
    assert expired['motion']['entered']==expired['motion']['expired']==(3,2,7)


def test_unclassifiable_quotes_and_stale_trades():
    for price in [2.05,2.2,1.9]:
        a=ready();a.trade(raw(price,2,102,1060),60,1060)
        assert a.read(60)['unknown']==2
    a=ready();a.trade(raw(2.1,2,102,1064),64,1064)
    assert a.read(64)['unknown']==2  # stale quotes
    a=ready();a.quote('bid',2.1,60);a.trade(raw(2.1,2,102,1060),60,1060)
    assert a.read(60)['unknown']==2  # locked market
    a=ready();a.trade(raw(2.1,2,102,1050),60,1060)
    assert a.read(60)['unknown']==2  # late prints cannot restart warmup


def test_baseline_warmup_and_counter_reset():
    a=Aggressor()
    assert a.read(100) is None
    a.trade(raw(2,1,100),0,1000)
    assert a.read(59) is None
    a.trade(raw(2,1,3,1061),61,1061)
    assert a.read(61) is None
    a.trade('bad data',62,1062)
    assert a.read(62) is None


def test_table_labels_estimate_and_unknown():
    from spx_heatmap_ui import table_html
    data=dict(oi=100,flow=10,aggressor=dict(buy=3,sell=2,unknown=5,coverage=.5,buy_share=.6))
    html=table_html([(7500,{'C':data,'P':data})],'flow',7500,None,'20261112')
    assert '估买 3' in html and '估卖 2' in html
    assert '未判 5' in html and '分类覆盖 50.0%' in html and '买占已判 60.0%' in html


def test_raw_callback_order_classifies_each_print_without_double_count(monkeypatch):
    from types import SimpleNamespace as Obj
    from unittest.mock import Mock
    import spx_aggressor as module
    clock=[0.]
    monkeypatch.setattr(module,'monotonic',lambda:clock[0])
    monkeypatch.setattr(module,'time',lambda:1000+clock[0])
    ticker=Obj(contract=Obj(conId=123),marketDataType=1,bid=2.,ask=2.1)
    def price(req,kind,value,size):
        setattr(ticker,'bid' if kind==1 else 'ask',value)
    wrapper=Obj(reqId2Ticker={1:ticker},priceSizeTick=price,tickSize=Mock(),tickString=Mock())
    original=wrapper.tickString
    a=Aggressor();module.install(Obj(wrapper=wrapper),{123:a})
    wrapper.tickString(1,77,raw(2,1,100))
    clock[0]=60
    wrapper.priceSizeTick(1,1,2.,10)
    wrapper.priceSizeTick(1,2,2.1,10)
    wrapper.tickString(1,77,raw(2.1,3,103,1060))
    # A later quote in the same network packet must not change the first print's side.
    wrapper.priceSizeTick(1,1,2.1,10)
    wrapper.priceSizeTick(1,2,2.2,10)
    wrapper.tickString(1,77,raw(2.1,2,105,1060))
    wrapper.tickString(1,48,raw(2.1,2,105,1060))  # second feed is ignored
    assert a.read(60)['buy']==3 and a.read(60)['sell']==2
    assert original.call_count==4
    ticker.marketDataType=3
    wrapper.tickString(1,77,raw(2.1,2,107,1060))
    assert a.read(60) is None


def test_late_duplicates_and_out_of_order_reports_do_not_restart_window():
    a=ready()
    a.trade(raw(2.1,2,102,1060),60,1060)
    a.trade(raw(2.1,2,102,1060),70,1070)  # stale duplicate
    a.trade(raw(2,1,100,1000),71,1071)  # older cumulative snapshot
    a.trade(raw(2,3,105,1055),72,1072)  # cumulative increment, late timestamp
    r=a.read(72)
    assert a.started==0
    assert r['buy']==2 and r['unknown']==3
    assert a.status(72)=='已就绪'
    assert Aggressor().status(100)=='等待成交明细（未收到 RT77）'
    assert ready().status(20)=='买卖预热：还需 40 秒'


def test_motion_counts_once_and_expiry_does_not_become_a_new_trade():
    a=ready()
    a.trade(raw(2,4,104,1060),60,1060)
    a.trade(raw(2.1,3,110,1061),61,1061)
    a.trade(raw(2.1,3,110,1061),61,1061)
    before=a.read(119)['motion']
    after=a.read(120)['motion']
    assert before['entered']==after['entered']==(3,4,3)
    assert before['expired']==(0,0,0)
    assert after['expired']==(0,4,0)
    assert a.read(120)['motion']==after  # Repeated reads cannot expire twice.
    assert a.read(121)['motion']['expired']==(3,4,3)
    a.reset()
    assert a.epoch!=before['epoch'] and a.entered==a.expired==[0,0,0]
