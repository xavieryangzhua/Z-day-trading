"""Offline broker doubles only. These tests must never connect to IBKR."""
import copy
import json
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace as NS

import pytest
from streamlit.testing.v1 import AppTest

import store
import paper_store
import paper_profile
import live_profile
import live_control
import shared_parameters
import replay_preferences
from live_worker import LiveWorker
from paper_profile_worker import ProfileWorker
from paper_worker import Worker
from test_paper_profile import settings,worker,position,trade
from test_replay import combo,config as replay_config


@pytest.fixture
def isolated(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path/'settings')
    monkeypatch.setattr(live_profile,'runtime_dir',lambda:tmp_path/'live')
    paper_profile.save_defaults({**settings(),'initial_cash':5000.,'funding_mode':'account_funds'})
    shared_parameters.initialize_from_paper()
    # Network access is a test failure, including read-only accidental probes.
    from ib_insync import IB
    monkeypatch.setattr(IB,'connect',lambda *a,**k:pytest.fail('Unexpected IBKR connection'))
    return tmp_path


def live_config():
    values={**live_profile.defaults(),'port':4001,'account':'U1234567'}
    return live_profile.build(values,[combo()], 'LIVE U1234567')


def test_defaults_shared_rules_but_separate_capital_and_dates(isolated):
    paper=paper_profile.defaults();live=live_profile.defaults()
    assert paper['initial_cash']==5000 and live['initial_cash']==3000
    assert live['port'] is None and live['funding_mode']=='usd_cash'
    cfg={**replay_config(),**{k:paper[k] for k in shared_parameters.FIELDS if k in paper}}
    cfg['quantity_policy']={**cfg['quantity_policy'],'base_return':1.}
    replay_preferences.save(cfg,'单日',shared_parameters.revision())
    assert paper_profile.defaults()['quantity_policy']['base_return']==1
    assert live_profile.defaults()['quantity_policy']['base_return']==1
    assert paper_profile.defaults()['initial_cash']==5000
    assert replay_preferences.load()['dates']==cfg['dates']
    values=live_profile.defaults();values.update(initial_cash=4500,take_profit=35.)
    live_profile.save_defaults(values,shared_parameters.revision())
    assert live_profile.defaults()['initial_cash']==4500
    assert paper_profile.defaults()['initial_cash']==5000
    assert replay_preferences.load()['take_profit']==35
    assert 'initial_cash' not in shared_parameters.read()['rules']
    assert 'port' not in shared_parameters.read()['rules']


def test_stale_shared_save_does_not_overwrite_newer_rules(isolated):
    old=shared_parameters.revision();values=live_profile.defaults()
    shared_parameters.save({**values,'take_profit':45},'test',old)
    with pytest.raises(ValueError,match='另一页面'):live_profile.save_defaults(values,old)
    assert paper_profile.defaults()['take_profit']==45


@pytest.mark.parametrize('patch',[
    {'environment':'paper'},{'port':4002},{'port':7497},{'host':'192.168.0.2'},
    {'account':'DU1234567'},{'live_confirmation':''},{'client_id':207},
    {'funding_mode':'unlimited'},{'capital_series':'fake'},{'entry_type':'MKT'},
    {'exit_type':'LMT'},{'entry_offset':.1},{'equity_floor':1000},
])
def test_live_rejects_unsafe_or_cross_environment_config(isolated,patch):
    cfg=live_config();cfg.update(patch)
    with pytest.raises(ValueError):live_profile.validate(cfg)


def test_paper_still_rejects_live_and_live_rejects_paper(isolated):
    cfg=live_config();live_profile.validate(cfg)
    with pytest.raises(ValueError):paper_store.validate(cfg)
    with pytest.raises(ValueError):live_profile.validate(paper_profile.build(settings(),[combo()]))
    assert Worker.book is paper_store and LiveWorker.book is not paper_store
    for method in ('enter','manage','choose_combo','entry_window','place'):
        assert getattr(LiveWorker,method) is getattr(ProfileWorker,method)


@pytest.mark.parametrize('accounts', [['DU1234567'],['U7654321'],['U1234567','DU123'],[],['U1234567','U7654321']])
def test_live_rejects_wrong_actual_broker_account(accounts):
    with pytest.raises(RuntimeError):live_profile.account_identity(accounts,'U1234567')


def test_isolated_ledger_commands_and_unresolved_block(isolated):
    paper_sid=paper_store.new_session(paper_profile.build(settings(),[combo()]))
    repo=live_profile.repository();cfg=live_config();sid=repo.new_session(cfg)
    assert paper_store.session()['id']==paper_sid and repo.session()['id']==sid
    tid=repo.reserve(sid,'QQQ',datetime.now(timezone.utc).isoformat(),combo())
    repo.save_trade(tid,'open',{'combo':combo()});repo.status(sid,'running','test')
    cid=repo.enqueue(sid,'set_risk',dict(symbol='QQQ',trade_id=tid,risk={'stop_loss':{'mode':'percent','value':15}}))
    assert repo.claim_commands(sid)[0]['id']==cid
    repo.finish_command(cid,'applied','test');repo.control(sid,'stop')
    assert paper_store.desired(paper_sid)=='run' and paper_store.history()==[]
    with pytest.raises(ValueError):repo.new_session(cfg)
    repo.status(sid,'failed','test')
    with pytest.raises(ValueError):repo.new_session(cfg)  # unresolved trade still blocks
    assert repo.commands(sid)[0]['state']=='applied'


def good_probe():
    return dict(connected=True,readonly=True,time=datetime.now(timezone.utc).isoformat(),
                account='U1234567',port=4001,flat=True,usd_cash=3000.)


@pytest.mark.parametrize('changes',[{'readonly':False},{'account':'DU1234567'},{'port':4002},
    {'flat':False},{'usd_cash':0},{'usd_cash':None},{'usd_cash':float('nan')},{'usd_cash':float('inf')},
    {'time':(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat()}])
def test_launch_requires_recent_matching_readonly_probe(isolated,changes,monkeypatch):
    monkeypatch.setattr(live_control.subprocess,'Popen',lambda *a,**k:pytest.fail('Unexpected launch'))
    with pytest.raises(ValueError):live_control.start(live_config(),{**good_probe(),**changes})
    assert not live_profile.database_path().exists()


def test_explicit_launch_only_live_process_and_frozen_snapshot(isolated,monkeypatch):
    cfg=live_config();calls=[]
    from execution_store import SessionStore
    monkeypatch.setattr(SessionStore,'candidates',staticmethod(lambda *a:[combo()]))
    monkeypatch.setattr(live_control.subprocess,'Popen',lambda *a,**k:calls.append((a,k)))
    sid=live_control.start(cfg,good_probe())
    saved=live_profile.repository().session(sid)['config']
    assert saved['execution_code_hash']==store.digest(live_profile.code_snapshot())
    assert 'live_worker.py' in calls[0][0][0][-2]
    assert saved['initial_cash']==3000 and saved['port']==4001
    shared_parameters.save({**live_profile.defaults(),'take_profit':77},'test')
    assert live_profile.repository().session(sid)['config']['execution_settings']['take_profit']==25


def test_live_guard_matches_connected_endpoint_and_account(isolated):
    w=object.__new__(LiveWorker);w.config=live_config();w.account='U1234567'
    w.date=datetime.now(paper_profile.NY).date();w.feeds={}
    w.ib=NS(isConnected=lambda:True,managedAccounts=lambda:['U1234567'],
        client=NS(host='127.0.0.1',port=4001,clientId=307))
    c=NS(secType='OPT',right='C',multiplier='100',symbol='QQQ',currency='USD',lastTradeDateOrContractMonth=w.date.strftime('%Y%m%d'))
    w.guard(c)
    w.ib.client.port=4002
    with pytest.raises(RuntimeError):w.guard(c)
    w.ib.client.port=4001;w.ib.managedAccounts=lambda:['DU1234567']
    with pytest.raises(RuntimeError):w.guard(c)


@pytest.mark.parametrize('tag',['CashBalance','$LEDGER-CashBalance','$LEDGER-TotalCashBalance'])
def test_live_cash_and_equity_use_strategy_budget_and_real_cash(isolated,monkeypatch,tag):
    w=worker(monkeypatch);w.__class__=LiveWorker
    w.account='U1234567';w.config=live_config()
    w.ib.accountValues=lambda:[NS(account='U1234567',currency='USD',tag=tag,value='1000000')]
    w.account_funds_usd=lambda:2500.
    assert w.ledger()['equity']==3000
    assert w.ledger()['available_cash']==2500
    w.ib.accountValues=lambda:[NS(account='U1234567',currency='USD',tag=tag,value='150')]
    assert w.ledger()['available_cash']==150
    w.config['funding_mode']='account_funds'
    assert w.ledger()['available_cash']==2500
    w.account_funds_usd=lambda:100000.
    assert w.ledger()['available_cash']==3000


def test_live_margin_mode_saved_independently_and_requires_matching_probe(isolated):
    paper_before=(store.HOME/'paper-defaults.json').read_bytes()
    values={**live_profile.defaults(),'port':4001,'account':'U1234567','initial_cash':3000.,'funding_mode':'account_funds'}
    live_profile.save_defaults(values,shared_parameters.revision())
    saved=live_profile.defaults()
    assert saved['initial_cash']==3000 and saved['funding_mode']=='account_funds'
    cfg=live_profile.build(saved,[combo()],'LIVE U1234567')
    live_profile.validate(cfg)
    assert cfg['funding_mode']=='account_funds'
    assert (store.HOME/'paper-defaults.json').read_bytes()==paper_before
    assert 'funding_mode' not in shared_parameters.read()['rules']
    assert live_control.probe_problem(good_probe(),4001,'U1234567','account_funds')
    margin={**good_probe(),'funding_mode':'account_funds','usd_cash':-2500.,'available_funds_usd':8000.}
    assert live_control.probe_problem(margin,4001,'U1234567','account_funds')==''
    for funds in (None,0,-1,float('nan'),float('inf')):
        assert live_control.probe_problem({**margin,'available_funds_usd':funds},4001,'U1234567','account_funds')


def test_live_margin_converts_eur_available_funds_and_rejects_stale_fx(isolated,monkeypatch):
    from live_worker import available_funds_usd
    w=worker(monkeypatch);w.__class__=LiveWorker;w.account='U1234567'
    w.config={**live_config(),'funding_mode':'account_funds'}
    w.ib.accountValues=lambda:[NS(account=w.account,currency='USD',tag='CashBalance',value='500')]
    rows=[NS(account=w.account,currency='EUR',tag='AvailableFunds',value='10000'),
          NS(account='U0000000',currency='USD',tag='AvailableFunds',value='1')]
    w.ib.accountSummary=lambda account:rows
    w.funding_quote=NS(bid=1.08,ask=1.09,time=datetime.now(timezone.utc),marketDataType=1)
    assert w.account_funds_usd()==10800
    assert w.ledger()['available_cash']==3000
    rows[0].value='1000'
    assert w.ledger()['available_cash']==1080
    w.funding_quote.time-=timedelta(seconds=20)
    with pytest.raises(ValueError,match='汇率'):w.ledger()
    rows[0].currency='USD'
    assert available_funds_usd(w.ib,w.account)[0]==1000
    rows[0].currency='BASE'
    with pytest.raises(ValueError,match='假定'):available_funds_usd(w.ib,w.account)


def test_probe_recognizes_gateway_ledger_cash_and_distinguishes_missing(isolated,monkeypatch):
    import live_worker
    values=[NS(account='U1234567',currency='USD',tag='$LEDGER-CashBalance',value='544.2555'),
            NS(account='U1234567',currency='USD',tag='$LEDGER-TotalCashBalance',value='544.2555'),
            NS(account='U1234567',currency='EUR',tag='CashBalance',value='9000'),
            NS(account='U9999999',currency='USD',tag='CashBalance',value='1')]
    ib=NS(connect=lambda *a,**kw:None,disconnect=lambda:None,managedAccounts=lambda:['U1234567'],
          reqAllOpenOrders=lambda:None,reqPositions=lambda:None,positions=lambda:[],openTrades=lambda:[],
          accountValues=lambda:values)
    monkeypatch.setattr(live_worker,'IB',lambda:ib)
    result=live_worker.probe(4001,'U1234567')
    assert result['flat'] is True and result['usd_cash']==544.2555
    assert live_control.probe_problem(result,4001,'U1234567')==''
    values[:]=values[2:]
    result=live_worker.probe(4001,'U1234567')
    assert result['usd_cash'] is None
    assert '尚未读到' in live_control.probe_problem(result,4001,'U1234567')


def test_probe_reports_exact_blocker():
    assert '过期' in live_control.probe_problem({**good_probe(),'time':(datetime.now(timezone.utc)-timedelta(seconds=61)).isoformat()},4001,'U1234567')
    assert '持仓或挂单' in live_control.probe_problem({**good_probe(),'flat':False},4001,'U1234567')
    assert '余额不大于0' in live_control.probe_problem({**good_probe(),'usd_cash':0},4001,'U1234567')
    assert '端口或账户' in live_control.probe_problem(good_probe(),7496,'U1234567')


def test_live_ui_open_and_save_never_connect_or_create_ledger(isolated,monkeypatch):
    monkeypatch.setattr(live_control,'start',lambda *a,**k:pytest.fail('Unexpected launch'))
    monkeypatch.setattr(live_control,'probe',lambda *a,**k:pytest.fail('Unexpected probe'))
    before=shared_parameters.path().read_bytes()
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Live 交易')").run()
    assert not app.exception and shared_parameters.path().read_bytes()==before
    assert not live_profile.database_path().exists()
    assert next(b for b in app.button if b.label=='启动真实 Live 交易').disabled
    next(w for w in app.number_input if w.key=='live_setup_cash').set_value(4000)
    next(b for b in app.button if b.label=='保存共享交易规则与Live设置').click().run()
    assert not app.exception and not live_profile.database_path().exists()
    assert live_profile.defaults()['initial_cash']==4000
    assert paper_profile.defaults()['initial_cash']==5000


def test_live_page_observes_other_pages_shared_saves(isolated):
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Live 交易')").run()
    next(w for w in app.number_input if w.key=='live_setup_rules_tp').set_value(70).run()
    paper_profile.save_defaults({**paper_profile.defaults(),'take_profit':35})
    app.run()
    assert not app.exception
    assert next(w for w in app.number_input if w.key=='live_setup_rules_tp').value==35


def test_running_live_ui_reads_only_live_ledger_and_queues_close(isolated,monkeypatch):
    import ui_data
    from test_paper_profile import fill
    from paper_profile_worker import profile as execution_profile
    from paper_worker import Worker
    cfg=live_config();repo=live_profile.repository();sid=repo.new_session(cfg)
    paper_sid=paper_store.new_session(paper_profile.build(settings(),[combo()]))
    tid=repo.reserve(sid,'QQQ',datetime.now(timezone.utc).isoformat(),combo())
    now=datetime.now(timezone.utc).isoformat()
    payload=dict(combo=combo(),contract='QQQ CALL',execution_settings=settings(),quote_time=now,bid=1.1,
        underlying_price=650.,underlying_quote_time=now,orders=[dict(role='entry',type='LMT',fills=[
            dict(execId='live-fill',shares=1,price=1.,time=now,commission=1.)])])
    repo.save_trade(tid,'open',payload);repo.status(sid,'running','test')
    summary=ui_data.paper_account_totals(ui_data.live_dashboard(sid)[0],ledger_path=live_profile.database_path())
    assert summary['equity']==3009 and summary['fill_count']==1
    app=AppTest.from_string("import live_ui\nlive_ui.render()").run()
    assert not app.exception
    next(b for b in app.button if b.label=='手动止损本笔').click().run()
    assert not app.exception
    assert repo.commands(sid)[0]['kind']=='close'
    assert paper_store.commands(paper_sid)==[]
    assert paper_store.history()==[]


def test_invalid_worker_config_records_failure_without_connecting(isolated):
    from paper_worker import run_session
    repo=live_profile.repository();sid=repo.new_session(live_config())
    with repo.connect() as db:
        cfg=json.loads(db.execute('SELECT config FROM sessions WHERE id=?',(sid,)).fetchone()[0])
        cfg['port']=4002
        db.execute('UPDATE sessions SET config=? WHERE id=?',(json.dumps(cfg),sid))
    run_session(sid,repo,LiveWorker,live_profile.runtime_dir()/'live-worker.lock')
    assert repo.session(sid)['status']=='failed'


def test_live_results_missing_ledger_is_read_only(isolated):
    app=AppTest.from_string("import trading_ui\ntrading_ui.render_results()").run()
    next(w for w in app.radio if w.label=='结果来源').set_value('Live 实盘').run()
    assert not app.exception
    assert any('暂无' in w.value and 'Live 实盘' in w.value for w in app.info)
    assert not live_profile.database_path().exists()


def test_live_history_isolated_from_paper_and_uses_new_york_day(isolated):
    from datetime import date
    import ui_data
    repo=live_profile.repository();sid=repo.new_session(live_config())
    paper_sid=paper_store.new_session(paper_profile.build(settings(),[combo()]))
    payload=dict(contract='QQQ LIVE CALL',combo=combo(),commission=2.,net_profit=98.,orders=[
        dict(role='entry',fills=[dict(shares=2,price=1.)]),
        dict(role='exit',fills=[dict(shares=2,price=1.5)])])
    # 01:00 UTC belongs to the prior New York trading date.
    tid=repo.reserve(sid,'QQQ','2026-11-07T01:00:00+00:00',combo())
    repo.save_trade(tid,'closed',payload)
    other=paper_store.reserve(paper_sid,'QQQ','2026-11-06T15:00:00+00:00',combo())
    paper_store.save_trade(other,'closed',{**payload,'contract':'PAPER ONLY'})
    assert [r['id'] for r in ui_data.live_history(date(2026,11,6))]==[tid]
    assert ui_data.live_history(date(2026,11,7))==[]
    assert [r['id'] for r in ui_data.paper_history(date(2026,11,6))]==[other]
    app=AppTest.from_string("import trading_ui\ntrading_ui.render_results()").run()
    next(w for w in app.radio if w.label=='结果来源').set_value('Live 实盘')
    app.date_input[0].set_value(date(2026,11,6)).run()
    assert not app.exception
    table=app.dataframe[0].value
    assert table['期权合约'].tolist()==['QQQ LIVE CALL']
    assert table['买入张数'].tolist()==[2]
    assert table['净盈亏 ($)'].tolist()==[98.]
    next(w for w in app.checkbox if w.label=='查看单笔订单回报').check().run()
    assert not app.exception and app.json


def test_currency_ledger_cash_is_scoped_and_unknown_is_not_zero():
    from live_worker import usd_cash
    def row(tag,value,account='U123',currency='USD'):
        return NS(account=account,currency=currency,tag=tag,value=value)
    rows=[row('CashBalance',700,'U456'),row('CashBalance',800,currency='BASE'),
          row('AvailableFunds',600),row('CashBalance',float('nan'))]
    assert usd_cash(rows,'U123') is None
    rows.append(row('$LEDGER-CashBalance','42.10'))
    assert usd_cash(rows,'U123')==42.10
    assert usd_cash([*rows,row('$LEDGER-TotalCashBalance','0')],'U123')==0
