from datetime import date,datetime,timedelta
from types import SimpleNamespace as NS
import copy
import pandas as pd
import pytest
import option_expiry as expiry

CFG={'option_expiry':{'min_days':1,'max_days':7}}


def chain(dates,cls='SPXW'):
    return NS(exchange='SMART',tradingClass=cls,multiplier='100',expirations=set(dates))


def test_nearest_listed_expiry_and_strict_window():
    day=date(2026,11,4)
    c=chain(['20261104','20261106','20261111','20261112'])
    assert expiry.select_chain([c],'SPX',day,CFG)==('20261106',c)
    assert expiry.allowed(CFG,day,'20261111')
    assert not expiry.allowed(CFG,day,'20261112')
    assert not expiry.allowed(CFG,day,'20261104')
    assert expiry.select_chain([chain(['20261105'],'SPX')],'SPX',day,CFG)==(None,None)
    assert expiry.select_chain([chain(['20261112'])],'SPX',day,CFG)==(None,None)
    assert expiry.allowed({},day,'20261104')  # old frozen sessions stay 0DTE


def test_model_expiry_holiday_weekend_and_early_close():
    assert expiry.model_expiry(CFG,date(2026,11,6)).date()==date(2026,11,9)
    assert expiry.model_expiry(CFG,date(2026,11,25))==pd.Timestamp('2026-11-27 13:00',tz='America/New_York')
    assert expiry.model_expiry({'option_expiry':{'min_days':1,'max_days':1}},date(2026,11,6)) is None


@pytest.mark.parametrize('value',[{'min_days':1,'max_days':8},{'min_days':2,'max_days':1},{'min_days':True,'max_days':7}])
def test_invalid_range(value):
    with pytest.raises(ValueError):expiry.policy({'option_expiry':value})


def test_paper_new_range_and_legacy_profiles():
    import paper_profile,paper_store
    from test_paper_profile import settings
    from test_replay import combo
    values=settings();cfg=paper_profile.build(values,[combo()]);assert cfg['expiry']=='0DTE'
    paper_store.validate(cfg)
    values.update(CFG);cfg=paper_profile.build(values,[combo()]);assert cfg['expiry']=='RANGE'
    paper_store.validate(cfg)
    cfg['expiry']='0DTE'
    with pytest.raises(ValueError):paper_store.validate(cfg)


def test_paper_guard_rejects_today_outside_window_and_wrong_selected_expiry():
    from paper_worker import Worker,NY
    w=Worker.__new__(Worker);w.account='DU123';w.date=datetime.now(NY).date()
    w.config={'execution_profile':'local_script_v1','execution_settings':CFG,'symbols':['SPX']}
    w.ib=NS(isConnected=lambda:True,managedAccounts=lambda:['DU123'])
    target=(w.date+timedelta(days=2)).strftime('%Y%m%d')
    w.feeds={'SPX':{'expiry':target}}
    c=NS(secType='OPT',right='C',multiplier='100',symbol='SPX',tradingClass='SPXW',lastTradeDateOrContractMonth=target)
    w.guard(c)
    for days in (0,1,8):
        c.lastTradeDateOrContractMonth=(w.date+timedelta(days=days)).strftime('%Y%m%d')
        with pytest.raises(ValueError):w.guard(c)


def test_replay_future_expiry_keeps_intraday_exit(monkeypatch):
    from test_replay import config,combo,frame,simulate
    calls=[]
    def model(spot,strike,years,*args):calls.append(years);return 1.
    cfg=config(**CFG);cfg['symbols']=['SPX']
    result,events,trades,_=simulate(monkeypatch,cfg,[combo('SPX',minutes=30)],{'2026-10-12':frame()},{380},model)
    assert trades
    assert pd.Timestamp(trades[0]['expiry']).date()==date(2026,10,13)
    assert pd.Timestamp(trades[0]['exit_time']).date()==date(2026,10,12)
    assert pd.Timestamp(trades[0]['exit_time']).hour==15
    assert min(calls)>0


def test_default_prefers_today_then_nearest_listed_within_seven_days():
    cfg={'option_expiry':dict(expiry.DEFAULT)}
    day=date(2026,11,4)
    c=chain(['20261104','20261105','20261111'])
    assert expiry.select_chain([c],'SPX',day,cfg)==('20261104',c)
    c.expirations.remove('20261104')
    assert expiry.select_chain([c],'SPX',day,cfg)==('20261105',c)
    c.expirations={'20261111'}
    assert expiry.select_chain([c],'SPX',day,cfg)==('20261111',c)
    c.expirations={'20261112'}
    assert expiry.select_chain([c],'SPX',day,cfg)==(None,None)
    assert expiry.model_expiry(cfg,day).date()==day


def test_ui_keeps_zero_day_priority():
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_string("import option_expiry\noption_expiry.render({},'test')").run()
    assert not app.exception
    assert app.number_input[0].value==0 and app.number_input[1].value==7
