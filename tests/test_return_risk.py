import copy
import pytest
import return_risk as bands
import replay_parameters as parameters
import paper_profile as profile
import replay_preferences,store
from replay_engine import stop_loss_exempt
from test_paper_profile import settings
from test_replay import combo


def config():
    cfg=settings();cfg['return_risk']={**bands.defaults(),'enabled':True};return cfg


@pytest.mark.parametrize('mean,tp,sl',[(.01,25,20),(.01001,25,20),(.10,25,20),(.10001,30,25),(.20,30,25),(.20001,35,30),(.30,35,30),(1.,70,65),(1.0001,75,70),(1.1,75,70),(1.2,80,75)])
def test_percent_boundaries_and_extension(mean,tp,sl):
    cfg=config();c=combo();c['mean_return']=mean
    result=parameters.resolve(cfg,c)
    assert result['take_profit']==tp and result['stop_loss']==sl
    assert result['sources']['stop_loss'].startswith('return_band:')==(mean>.01)


def test_priority_independent_fields_and_fixed_hold_exemption():
    cfg=config();c=combo(minutes=30);c['mean_return']=.15
    result=parameters.resolve(cfg,c)
    assert result['take_profit']==30 and result['stop_loss']==25
    assert not stop_loss_exempt(result,c['sell']['implementation'])
    cfg['use_specific_exits']=True
    cfg['execution_overrides']['symbols'][c['symbol']]={'take_profit':dict(mode='dollars',value=50)}
    cfg['execution_overrides']['buys'][c['buy']['id']]={'stop_loss':dict(mode='percent',value=12)}
    cfg['execution_overrides']['combinations'][c['id']]={'take_profit':None}
    result=parameters.resolve(cfg,c)
    assert result['take_profit'] is None and result['stop_loss']==12
    cfg['use_specific_exits']=False
    result=parameters.resolve(cfg,c)
    assert result['take_profit']==30 and result['stop_loss']==25


def test_blank_gap_disabled_and_nonmatching_fall_back():
    cfg=config();cfg.update(threshold_mode='dollars',take_profit=99,stop_loss=88)
    cfg['return_risk']['bands']=[dict(lower=1.,upper=10.,take_profit=None,stop_loss=20.),dict(lower=20.,upper=30.,take_profit=35.,stop_loss=30.)]
    cfg['return_risk']['extend']=False
    c=combo(minutes=30);c['mean_return']=.05
    r=parameters.resolve(cfg,c)
    assert r['take_profit']==99 and r['take_profit_mode']=='dollars'
    assert r['stop_loss']==20 and r['stop_loss_mode']=='percent' and not stop_loss_exempt(r,c['sell']['implementation'])
    for mean in (.15,.4):
        c['mean_return']=mean;r=parameters.resolve(cfg,c)
        assert r['stop_loss']==88 and stop_loss_exempt(r,c['sell']['implementation'])
    cfg['return_risk']['enabled']=False;c['mean_return']=.05
    assert parameters.resolve(cfg,c)['stop_loss']==88


@pytest.mark.parametrize('mutate',[
 lambda s:s['bands'][1].update(lower=9),lambda s:s['bands'][0].update(upper=0),
 lambda s:s['bands'][0].update(stop_loss=-2),lambda s:s['bands'][0].update(take_profit=float('nan')),
 lambda s:s.update(width=0),lambda s:s.update(increment=-1),lambda s:s.update(enabled=1),lambda s:s.update(bands=[]),
])
def test_invalid_bands_rejected(mutate):
    cfg=config();mutate(cfg['return_risk'])
    with pytest.raises(ValueError):parameters.validate(cfg)


def test_paper_risk_uses_band_and_defaults_roundtrip(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    cfg=config();c=combo(minutes=30);c['mean_return']=.15
    profile.save_defaults(cfg);assert profile.defaults()['return_risk']==cfg['return_risk']
    built=profile.build(profile.defaults(),[c]);profile.validate(built)
    result=parameters.resolve(built['execution_settings'],c)
    rule=c['sell']['implementation']
    assert profile.risk_reason(result,100,130,1,0,rule)=='止盈'
    assert profile.risk_reason(result,100,75,1,0,rule)=='软件止损'
    assert profile.risk_reason(result,100,76,1,0,rule) is None
    assert 'return_risk' in replay_preferences.FIELDS
    synced=replay_preferences.from_paper({})
    assert synced['return_risk']==cfg['return_risk']


def test_ui_enable_save_and_disable(monkeypatch,tmp_path):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(store,'HOME',tmp_path)
    profile.save_defaults(settings())
    app=AppTest.from_string("""
import streamlit as st
import paper_profile,return_risk_ui
cfg=paper_profile.defaults()
value,invalid=return_risk_ui.render(cfg,'test')
if st.button('save',disabled=invalid):
    paper_profile.save_defaults({**cfg,'return_risk':value})
""").run()
    assert not app.exception and app.checkbox(key='test_return_risk_enabled').value
    app.button[0].click().run()
    assert not app.exception and profile.defaults()['return_risk']['enabled']
    app.checkbox(key='test_return_risk_enabled').uncheck().run()
    app.button[0].click().run()
    assert not app.exception and not profile.defaults()['return_risk']['enabled']
