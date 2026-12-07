"""Paper execution policy in historical HV20 replay; no broker or production jobs."""
import copy
import json

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import paper_profile
import replay_engine as replay
import replay_parameters as parameters
import replay_preferences as prefs
import store
from test_replay import config, combo, frame, simulate


def synced(**changes):
    cfg=config()
    cfg.update(symbols=['SPX'],paper_rules_version=1,allow_spx_multiple_entries=True,
               option_price_caps={'SPX':400.},spx_strike_step=5.,quantity_policy={'mode':'fixed','quantity':1})
    cfg.update(changes)
    return cfg


def test_spx_opens_one_lot_per_new_minute_and_exits_each_independently(monkeypatch):
    cfg=synced();before=copy.deepcopy(cfg)
    result,events,trades,_=simulate(monkeypatch,cfg,[combo('SPX'),combo('SPX',name='better',mean=.6)],
        {'2026-10-12':frame()},{270,271,272},lambda *args:3.)
    assert cfg==before and len(trades)==3
    assert [t['trade_id'] for t in trades]==[1,2,3]
    assert len({t['entry_time'] for t in trades})==3
    assert max(len(e['positions']) for e in events if e['kind']=='valuation')==3
    assert all(t['combo_id']=='SPX:better:s' for t in trades)
    assert all(pd.Timestamp(t['exit_time'])-pd.Timestamp(t['entry_time'])==pd.Timedelta(minutes=3) for t in trades)
    assert result['fees']==6 and result['final_equity']==2994
    assert sum(t['net_profit'] for t in trades)==result['net_profit']


def test_legacy_and_non_spx_still_reject_second_lot(monkeypatch):
    for cfg,symbol,signals in [(config(),'QQQ',{1,2}),
                               (synced(allow_spx_multiple_entries=False),'SPX',{270,271})]:
        _,events,trades,_=simulate(monkeypatch,cfg,[combo(symbol)],{'2026-10-12':frame()},signals,lambda *args:3.)
        assert len(trades)==1 and any(e.get('reason')=='same_symbol_position' for e in events)


@pytest.mark.parametrize('price', [4.,4.01])
def test_strict_spx_cap_rejects_equal_400_or_higher_even_across_24_otm_strikes(monkeypatch,price):
    _,events,trades,_=simulate(monkeypatch,synced(),[combo('SPX')],{'2026-10-12':frame()},{270},lambda *args:price)
    assert not trades
    assert any(e.get('reason')=='option_price_cap' and e['option_price_cap']==400 for e in events)


def test_otm_trade_records_true_underlying_separately_from_strike(monkeypatch):
    def model(spot,strike,*args):
        return 5. if strike<=100 else 4. if strike==105 else 3.5
    result,events,trades,_=simulate(monkeypatch,synced(),[combo('SPX')],{'2026-10-12':frame()},{270},model)
    t=trades[0]
    assert (t['entry_underlying'],t['strike'],t['entry_value'])==(100,110,350)
    assert t['selection']=='model_budget_otm' and t['option_price_cap']==400
    assert t['exit_underlying']==100 and t['spx_strike_step']==5
    assert result['net_profit']==-2
    entry=next(e for e in events if e['kind']=='entry')
    assert entry['strike']==110 and entry['underlying']==100


def test_non_spx_cap_skips_instead_of_switching_to_otm(monkeypatch):
    cfg=synced(symbols=['QQQ'],option_price_caps={'SPX':400.,'QQQ':200.})
    attempted=[]
    def model(spot,strike,*args):attempted.append(strike);return 2.
    _,events,trades,_=simulate(monkeypatch,cfg,[combo()],{'2026-10-12':frame()},{1},model)
    assert not trades and set(attempted)=={100.}
    assert any(e.get('reason')=='option_price_cap' for e in events)


def test_multi_spx_stops_on_net_equity_floor_not_cash_floor(monkeypatch):
    cfg=synced()
    _,events,trades,_=simulate(monkeypatch,cfg,[combo('SPX',minutes=30)],{'2026-10-12':frame()},
        set(range(270,280)),lambda *args:3.5)
    entries=[e for e in events if e['kind']=='entry']
    assert len(entries)==8 and min(e['cash'] for e in entries)<2000
    assert all(e['equity']>=2000 for e in entries)
    assert any(e.get('reason')=='insufficient_cash' for e in events)
    assert len(trades)==8 and sum(t['fee'] for t in trades)==16
    bars=frame();bars.loc[bars.index[275]:,'open']=99.;bars.loc[bars.index[275]:,'close']=99.
    _,events,_,_=simulate(monkeypatch,cfg,[combo('SPX',minutes=30)],{'2026-10-12':bars},
        set(range(270,280)),lambda spot,*args:3.5 if spot==100 else .01)
    assert any(e.get('reason')=='equity_below_2000' for e in events)
    assert len([e for e in events if e['kind']=='entry'])==5


def test_actual_hv20_formula_selects_bounded_otm_without_historical_chain_claims():
    runner=replay.Replay(synced(),[])
    selected=runner.entry_contract('SPX',7500.,2/(365.25*24),.2)
    assert selected is not None
    strike,cost,selection=selected
    assert 7500<strike<=7620 and 0<cost<400 and selection=='model_budget_otm'


@pytest.mark.parametrize('patch', [
    {'option_price_caps':{'SPX':401}}, {'option_price_caps':{'QQQ':0}},
    {'option_price_caps':{'UNKNOWN':10}}, {'allow_spx_multiple_entries':1},
    {'paper_rules_version':True}, {'paper_rules_version':1.0},
    {'spx_strike_step':0}, {'spx_strike_step':float('nan')},
])
def test_invalid_synced_settings_rejected(patch):
    with pytest.raises(ValueError):replay.validate(synced(**patch))


def test_paper_and_replay_share_strict_premium_boundaries():
    settings={'option_price_caps':{'SPX':350.,'MU':600.}}
    for symbol in ('SPX','MU','QQQ'):
        for price in (0,3.49,3.5,4.,5.99,6.,float('nan')):
            assert paper_profile.premium_allowed({'execution_settings':settings},symbol,price)==parameters.premium_allowed(settings,symbol,price)


def test_ui_imports_paper_controls_without_dates_or_broker_side_effects(monkeypatch,tmp_path):
    import replay_control
    monkeypatch.setattr(store,'HOME',tmp_path)
    calls=[];monkeypatch.setattr(replay_control,'start',lambda cfg:calls.append(cfg))
    paper=dict(symbols=['SPX'],threshold_mode='percent',take_profit=12.,stop_loss=18.,
               quantity_policy={'mode':'fixed','quantity':2},symbol_quantity_caps={'SPX':1},
               option_price_caps={'SPX':350.},funding_mode='account_funds')
    source=tmp_path/'paper-defaults.json';source.write_text(json.dumps(paper))
    before=source.read_bytes()
    app=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert not app.exception and not calls and source.read_bytes()==before and not prefs.path().exists()
    assert next(x for x in app.number_input if x.key=='replay_price_cap_SPX').value==350.
    assert next(x for x in app.number_input if x.key=='replay_global_quantity_quantity').value==2
    assert next(x for x in app.checkbox if x.key=='replay_spx_multiple').value
    next(x for x in app.button if x.label=='保存当前参数为默认值').click().run()
    assert not app.exception and not calls
    saved=prefs.load()
    assert saved['paper_rules_version']==1 and saved['allow_spx_multiple_entries']
    assert saved['option_price_caps']=={'SPX':350.} and saved['spx_strike_step']==5
    assert saved['take_profit']==12 and 'funding_mode' not in saved
    paper['option_price_caps']['SPX']=300.;source.write_text(json.dumps(paper))
    next(x for x in app.button if x.label=='从Paper默认参数同步仓位和止盈止损').click().run()
    assert not app.exception and not calls
    assert next(x for x in app.number_input if x.key=='replay_price_cap_SPX').value==300.


def test_sync_preserves_explicit_dates_and_local_download_choice(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    paper=dict(symbols=['SPX'],threshold_mode='percent',quantity_policy={'mode':'fixed','quantity':1})
    (tmp_path/'paper-defaults.json').write_text(json.dumps(paper))
    existing=dict(date_mode='选择多个交易日',dates=['2026-10-05','2026-10-09'],allow_download=True,spx_strike_step=10.)
    before=copy.deepcopy(existing);imported=prefs.from_paper(existing)
    assert existing==before
    assert all(imported[k]==v for k,v in existing.items())
    assert imported['symbols']==['SPX'] and imported['option_price_caps']=={'SPX':400.}


def test_sync_clears_local_overrides_absent_from_paper(monkeypatch,tmp_path):
    import return_risk
    monkeypatch.setattr(store,'HOME',tmp_path)
    paper=dict(symbols=['SPX'],threshold_mode='percent',quantity_policy={'mode':'fixed','quantity':1})
    (tmp_path/'paper-defaults.json').write_text(json.dumps(paper))
    existing=dict(return_risk=return_risk.defaults(),symbol_quantity_caps={'SPX':1},
                  execution_overrides={'symbols':{'SPX':{'stop_loss':None}}},allow_download=False)
    before=copy.deepcopy(existing)
    imported=prefs.from_paper(existing)
    assert existing==before
    assert all(k not in imported for k in ('return_risk','symbol_quantity_caps','execution_overrides'))
    assert imported['allow_download'] is False


def test_worker_persists_synced_lots_logs_and_pricing_assumptions(monkeypatch,tmp_path):
    import numpy as np
    import engine
    import replay_data
    import replay_store as book
    from scripts import run_replay as worker
    monkeypatch.setattr(store,'HOME',tmp_path)
    monkeypatch.setattr(worker,'code_snapshot',lambda:{'test':'synced-model'})
    monkeypatch.setattr(replay_data,'candidates',lambda symbols:[combo('SPX')])
    monkeypatch.setattr(replay_data,'load',lambda *args:({'2026-10-12':frame()},
        {'2026-10-12':dict(volatility=.2,through_date='2026-10-09')},[{'sha256':'test'}]))
    monkeypatch.setattr(engine,'entry_signals',lambda *args:np.array([i in (270,271) for i in range(390)]))
    monkeypatch.setattr(replay,'european_call',lambda *args:3.)
    job=book.create(synced(),store.digest({'test':'synced-model'}))
    worker.run(job)
    record=book.job(job,details=True)
    assert record['status']=='completed' and record['summary']['trades']==2
    assert record['snapshot']['allow_spx_multiple_entries']
    assert 'model strike grid' in record['snapshot']['pricing']
    trades,total=book.rows(job,'trades')
    assert total==2 and {r['trade_id'] for r in trades}=={1,2}
    assert all(r['option_price_cap']==400 and r['selection']=='model_atm' for r in trades)
    app=AppTest.from_string('import replay_ui\nreplay_ui.render_results()').run()
    assert not app.exception
    assert '模型行权价' in app.dataframe[-1].value.columns


def test_explicit_sync_preserves_paper_capital_but_replaces_local_caps_and_multiple(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    local=synced(allow_spx_multiple_entries=False,option_price_caps={'SPX':350.,'MU':600.})
    prefs.save(local)
    paper_profile.save_defaults({**local,'initial_cash':5000.,'funding_mode':'account_funds','option_price_caps':{'SPX':400.},'allow_spx_multiple_entries':True})
    settings=paper_profile.sync_local_defaults()
    assert settings['initial_cash']==5000 and settings['funding_mode']=='account_funds'
    assert settings['option_price_caps']=={'SPX':350.,'MU':600.}
    assert settings['allow_spx_multiple_entries'] is False
    assert paper_profile.build(settings,[])['allow_spx_multiple_entries'] is False
    assert prefs.from_paper({})['allow_spx_multiple_entries'] is False


def test_saved_replay_settings_replace_stale_paper_import(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    cfg=synced();cfg['dates']=['2026-10-12']
    prefs.save(cfg)
    app=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    app.session_state['replay_paper_import']={**prefs.load(),'take_profit':88.}
    app.run()
    next(x for x in app.number_input if x.label=='盈利达到（所选单位）').set_value(37.)
    next(x for x in app.button if x.label=='保存当前参数为默认值').click().run()
    assert not app.exception
    assert prefs.load()['take_profit']==37.
    assert 'replay_paper_import' not in app.session_state
    # A fresh page visit must use the saved value, not the earlier imported one.
    fresh=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert next(x for x in fresh.number_input if x.label=='盈利达到（所选单位）').value==37.


def test_new_non_spx_model_chooses_nearest_budget_otm(monkeypatch):
    cfg=synced(symbols=['META'],budget_otm_all_symbols=True,option_price_caps={'META':500.,'SPX':400.})
    runner=replay.Replay(cfg,[])
    monkeypatch.setattr(replay,'european_call',lambda spot,strike,*a:5. if strike<=101 else 4.9)
    strike,cost,selection=runner.entry_contract('META',100.,.01,.2)
    assert strike==102. and cost==pytest.approx(490.) and selection=='model_budget_otm'
