from math import exp,sqrt
import pytest
from spx_gamma import profile


def leg(oi,iv=.2):return dict(oi=oi,iv=iv)
def rows():return [(100,{'C':leg(100),'P':leg(0)}),(110,{'C':leg(0),'P':leg(100)})]


def test_analytic_zero_and_sign_not_assumed_from_above_below():
    t=1/365
    r=profile(rows(),100,t)
    assert r['level']==pytest.approx(sqrt(100*110)*exp(-.5*.2**2*t),abs=1e-6)
    assert r['state']=='正 Gamma'  # here BELOW flip is positive, not negative
    assert profile(rows(),110,t)['state']=='负 Gamma'


def test_missing_inputs_do_not_become_zero_or_direction():
    data=rows();data[0][1]['C']['iv']=None
    r=profile(data,105,1/365)
    assert r['level'] is None and r['net'] is None and r['state']=='不可用'
    assert r['used']==1
    assert profile(rows(),None,1/365)['state']=='不可用'
    assert profile(rows(),105,0)['state']=='不可用'


def test_no_root_and_balanced_book():
    data=[(100,{'C':leg(200),'P':leg(100)}),(110,{'C':leg(200),'P':leg(100)})]
    r=profile(data,105,1/365)
    assert r['state']=='正 Gamma' and r['level'] is None and '无过零点' in r['reason']
    data=[(100,{'C':leg(100),'P':leg(100)}),(110,{'C':leg(100),'P':leg(100)})]
    r=profile(data,105,1/365)
    assert r['state']=='近中性' and r['level'] is None and '没有唯一' in r['reason']


def test_multiple_roots_returns_nearest_and_all():
    data=[(100,{'C':leg(100),'P':leg(0)}),(105,{'C':leg(0),'P':leg(100)}),(110,{'C':leg(100),'P':leg(0)})]
    r=profile(data,109,1/365)
    assert len(r['roots'])==2
    assert r['level']==max(r['roots'])


def test_gamma_panel_displays_model_assumptions_without_order_buttons():
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_string('''
from datetime import datetime
from paper_calendar import NY
from spx_heatmap_ui import gamma_panel
rows=[(7600,{'C':{'oi':100,'iv':.2},'P':{'oi':0,'iv':.2}}),
      (7650,{'C':{'oi':0,'iv':.2},'P':{'oi':100,'iv':.2}})]
gamma_panel(dict(when=datetime(2026,11,12,12,tzinfo=NY),rows=rows,spot=7630))
''').run()
    assert not app.exception and not app.button
    assert app.metric[0].value!='—'
    assert '上方' in app.metric[1].value
    assert '负 Gamma' in app.metric[2].value


@pytest.mark.parametrize('put_oi,call_iv,label,state',[
    (50,'.2','区间无零点','正 Gamma'),
    (100,'.2','无唯一零点','近中性'),
    (50,'None','等待数据','不可用'),
])
def test_gamma_panel_explains_missing_level(put_oi,call_iv,label,state):
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_string(f'''
from datetime import datetime
from paper_calendar import NY
from spx_heatmap_ui import gamma_panel
rows=[(k,{{'C':{{'oi':100,'iv':{call_iv}}},'P':{{'oi':{put_oi},'iv':.2}}}}) for k in (7600,7650)]
gamma_panel(dict(when=datetime(2026,11,12,12,tzinfo=NY),rows=rows,spot=7630))
''').run()
    assert not app.exception and not app.button
    assert [m.value for m in app.metric]==[label,'暂不可比较',state]
