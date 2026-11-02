import copy

import pytest
from streamlit.testing.v1 import AppTest

import local_sim
import replay_parameters as params
import replay_engine as replay
import store
from test_replay import config, combo, frame, simulate


def test_legacy_quantity_equivalence_and_config_immutability():
    for cash in (0,101,102,3000):
        for cost in (100,421):
            for mean in (.1,.5,.50001,.8,.80001):
                for win in (.4,.6,.60001,.8,.80001):
                    assert params.quantity(cash,cost,mean,win,params.DEFAULT_QUANTITY) == local_sim.quantity(cash,cost,mean,win)
    cfg = config(); before = copy.deepcopy(cfg)
    settings = params.resolve(cfg,combo())
    settings['quantity_policy']['base_quantity'] = 9
    assert cfg == before and params.DEFAULT_QUANTITY['base_quantity'] == 1


def test_quantity_strict_conditions_operators_cash_budget_and_affordability():
    policy = {**params.DEFAULT_QUANTITY,'all_in_operator':'all','tier_operator':'all'}
    assert params.quantity(3000,100,.9,.8,policy) == 3  # Equal 80% is excluded.
    assert params.quantity(3000,100,.9,.9,policy) == 29
    assert params.quantity(3000,100,.5,.7,policy) == 1
    assert params.quantity(3000,100,.6,.7,policy) == 3
    assert params.quantity(3000,100,0,0,{'mode':'cash_percent','cash_percent':10}) == 2
    assert params.quantity(100,100,0,0,{'mode':'all_in'}) == 0  # Fee must fit.
    assert params.quantity(250,100,0,0,{'mode':'fixed','quantity':10}) == 2
    assert params.quantity(3000,100,0,0,{'mode':'cash_percent','cash_percent':1}) == 0


def test_base_tier_optional_strict_return_win_and_priority():
    policy = {**params.DEFAULT_QUANTITY,'base_filter':True,'base_return':40.,'base_win':None}
    params.validate_quantity(policy)
    assert params.quantity(3000,100,.4,.5,policy) == 0
    assert params.quantity(3000,100,.40001,.5,policy) == 1
    assert params.quantity(3000,100,.3,.5,policy) == 0
    policy.update(base_win=55.,base_operator='any',base_quantity=2)
    assert params.quantity(3000,100,.3,.56,policy) == 2
    policy['base_operator'] = 'all'
    assert params.quantity(3000,100,.3,.56,policy) == 0
    assert params.quantity(3000,100,.41,.56,policy) == 2
    # Its gate applies only after the higher two tiers fail.
    policy.update(base_return=100.,base_win=100.)
    assert params.quantity(3000,100,.6,.5,policy) == 3
    assert params.quantity(3000,100,.9,.5,policy) == 29
    policy.update(base_return=None,base_win=55.)
    assert params.quantity(3000,100,.3,.56,policy) == 2
    policy['base_filter'] = False
    assert params.quantity(3000,100,.1,.1,policy) == 2
    legacy = {k:v for k,v in params.DEFAULT_QUANTITY.items() if not k.startswith('base_') or k=='base_quantity'}
    params.validate_quantity(legacy)
    assert params.quantity(3000,100,.1,.1,legacy) == 1


@pytest.mark.parametrize('patch', [
    {'base_filter':'yes'}, {'base_return':-1}, {'base_win':101}, {'base_operator':'maybe'},
    {'base_filter':True,'base_return':None,'base_win':None}, {'base_return':float('nan')},
])
def test_invalid_base_tier_rejected(patch):
    with pytest.raises(ValueError):
        params.validate_quantity({**params.DEFAULT_QUANTITY,**patch})


def test_failed_base_gate_logs_skip_without_spending_cash(monkeypatch):
    cfg = config(quantity_policy={**params.DEFAULT_QUANTITY,'base_filter':True,'base_return':40.,'base_win':None})
    result,events,trades,_ = simulate(monkeypatch,cfg,[combo(mean=.4)],{'2026-10-12':frame()},{1},lambda *args:1.)
    assert not trades and result['final_equity']==3000 and result['fees']==0
    skipped = next(e for e in events if e['kind']=='skip')
    assert skipped['reason']=='quantity_rule_not_met' and skipped['history_mean']==.4
    assert skipped['execution_settings']['quantity_policy']['base_return']==40


def test_base_tier_ui_submits_global_and_scoped_thresholds(tmp_path,monkeypatch):
    import replay_control
    monkeypatch.setattr(store,'HOME',tmp_path)
    calls=[]
    monkeypatch.setattr(replay_control,'start',lambda cfg:calls.append(copy.deepcopy(cfg)) or 'test')
    app=AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    next(w for w in app.checkbox if w.label=='启用其余档买入门槛').check().run()
    assert not app.exception
    assert next(w for w in app.number_input if w.label=='其余档历史平均收益率严格大于（%）').value==40.
    next(w for w in app.button if w.label=='开始历史回放').click().run()
    assert not app.exception
    assert calls[-1]['quantity_policy']['base_filter'] is True
    assert calls[-1]['quantity_policy']['base_return']==40. and calls[-1]['quantity_policy']['base_win'] is None
    next(w for w in app.checkbox if w.label=='其余档使用胜率条件').check().run()
    next(w for w in app.number_input if w.label=='其余档历史胜率严格大于（%）').set_value(55.).run()
    next(w for w in app.selectbox if w.label=='其余档条件如何组合').set_value('all').run()
    next(w for w in app.button if w.label=='开始历史回放').click().run()
    policy=calls[-1]['quantity_policy']
    assert policy['base_win']==55 and policy['base_operator']=='all'
    next(w for w in app.checkbox if w.label=='启用其余档买入门槛').uncheck().run()
    next(w for w in app.button if w.label=='开始历史回放').click().run()
    assert not calls[-1]['quantity_policy']['base_filter']


def test_fieldwise_priority_disable_and_global_exit_toggle():
    c = combo(); cfg = config()
    cfg.update(take_profit=25,stop_loss=20,stop_loss_exempt_fixed_minutes=[10,30],
        execution_overrides={
            'symbols':{'QQQ':{'quantity_policy':{'mode':'fixed','quantity':2},'take_profit':{'mode':'percent','value':15},'stop_loss':{'mode':'dollars','value':30}}},
            'buys':{'b':{'quantity_policy':{'mode':'cash_percent','cash_percent':10},'stop_loss':None}},
            'combinations':{c['id']:{'take_profit':{'mode':'dollars','value':60}}}})
    settings = params.resolve(cfg,c)
    assert settings['quantity_policy'] == {'mode':'cash_percent','cash_percent':10}
    assert (settings['take_profit'],settings['take_profit_mode'],settings['stop_loss']) == (60,'dollars',None)
    assert settings['sources'] == {'quantity_policy':'buys:b','take_profit':'combinations:QQQ:b:s','stop_loss':'buys:b'}
    assert settings['stop_loss_exempt_fixed_minutes'] == []
    cfg['use_specific_exits'] = False
    settings = params.resolve(cfg,c)
    assert settings['quantity_policy']['mode'] == 'cash_percent'
    assert settings['take_profit'] == 25 and settings['stop_loss'] == 20
    assert settings['sources']['stop_loss'] == 'global'
    assert settings['stop_loss_exempt_fixed_minutes'] == [10,30]
    # A different idea/combination still inherits its symbol setting.
    cfg['use_specific_exits'] = True
    settings = params.resolve(cfg,combo(name='other'))
    assert settings['quantity_policy']['quantity'] == 2 and settings['stop_loss_mode'] == 'dollars'


def test_combination_take_profit_uses_filled_quantity_and_mixed_units(monkeypatch):
    cfg = config(); c = combo(minutes=10)
    cfg.update(take_profit=50, stop_loss=20, stop_loss_exempt_fixed_minutes=[10], execution_overrides={
        'symbols':{'QQQ':{'quantity_policy':{'mode':'fixed','quantity':2}}},
        'combinations':{c['id']:{'take_profit':{'mode':'dollars','value':20}}}})
    bars = frame(); bars.loc[bars.index[1]:,'close'] = 101
    _,events,trades,_ = simulate(monkeypatch,cfg,[c],{'2026-10-12':bars},{1},lambda spot,*args:1. if spot==100 else 1.15)
    t = trades[0]
    assert t['quantity'] == 2 and t['exit_reason'] == 'take_profit'
    assert t['net_profit'] == pytest.approx(26) and t['observed_threshold_metric'] == pytest.approx(26)
    settings = t['execution_settings']
    assert settings['stop_loss'] == 20 and settings['stop_loss_mode'] == 'percent'
    assert t['stop_loss_exempt'] and t['effective_stop_loss'] is None
    assert next(e for e in events if e['kind']=='entry')['execution_settings'] == settings


def test_explicit_stop_wins_over_fixed_exemption_at_open_and_close(monkeypatch):
    cfg = config(); c = combo(minutes=30)
    cfg.update(stop_loss=20, stop_loss_exempt_fixed_minutes=[30], execution_overrides={
        'buys':{'b':{'stop_loss':{'mode':'percent','value':10}}}})
    for phase in ('open','close'):
        bars = frame(); bars.loc[bars.index[2],phase] = 99
        _,_,trades,_ = simulate(monkeypatch,cfg,[c],{'2026-10-12':bars},{1},lambda spot,*args:1. if spot==100 else .8)
        assert trades[0]['exit_reason'] == 'stop_loss'
        assert not trades[0]['stop_loss_exempt'] and trades[0]['effective_stop_loss'] == 10
        assert trades[0]['exit_time'].endswith(('09:32:00-04:00' if phase=='open' else '09:33:00-04:00'))


def test_custom_quantity_still_respects_symbol_ceiling(monkeypatch):
    cfg = config(); cfg.update(symbol_quantity_caps={'QQQ':1}, quantity_policy={'mode':'fixed','quantity':5})
    _,_,trades,_ = simulate(monkeypatch,cfg,[combo()],{'2026-10-12':frame()},{1},lambda *args:1.)
    assert trades[0]['quantity'] == 1 and trades[0]['uncapped_quantity'] == 5


@pytest.mark.parametrize('changes', [
    {'quantity_policy':{'mode':'fixed','quantity':True}},
    {'quantity_policy':{'mode':'cash_percent','cash_percent':101}},
    {'quantity_policy':{'mode':'cash_percent','cash_percent':float('nan')}},
    {'quantity_policy':{'mode':'tiered'}},
    {'quantity_policy':{**params.DEFAULT_QUANTITY,'all_in_win':101}},
    {'quantity_policy':{'mode':'all_in','unknown':1}},
    {'use_specific_exits':'yes'},
    {'execution_overrides':{'unknown':{}}},
    {'execution_overrides':{'symbols':{'SPY':{}}}},
    {'execution_overrides':{'buys':{'b':{'stop_loss':{'mode':'percent','value':-1}}}}},
    {'execution_overrides':{'buys':{'b':{'stop_loss':{'mode':'percent','value':True}}}}},
    {'execution_overrides':{'buys':{'b':{'stop_loss':5}}}},
])
def test_invalid_settings_fail_before_start(changes):
    cfg = config(); cfg.update(changes)
    with pytest.raises(ValueError): replay.validate(cfg)


def test_ui_edits_save_inherit_and_only_submit_starts(tmp_path,monkeypatch):
    import replay_control
    monkeypatch.setattr(store,'HOME',tmp_path)
    store.initialize()
    calls = []
    monkeypatch.setattr(replay_control,'start',lambda cfg:calls.append(copy.deepcopy(cfg)) or 'test')
    app = AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    def select(label,value):
        next(w for w in app.selectbox if w.label==label).set_value(value).run()
    def number(label,value):
        next(w for w in app.number_input if w.label==label).set_value(value).run()
    def button(label):
        next(w for w in app.button if w.label==label).click().run()
    assert not app.exception and not calls
    select('设置标的','META')
    # There is one overall selector and one scoped selector with the same label.
    [w for w in app.selectbox if w.label=='买入数量模式'][-1].set_value('fixed').run()
    number('每笔买入（张）',2)
    select('专属止盈','自定义')
    select('专属止盈单位','dollars')
    number('专属止盈阈值（正数）',40.)
    assert next(w for w in app.button if w.label=='开始历史回放').disabled
    button('保存这项专属设置')
    assert not app.exception and not calls
    assert not next(w for w in app.button if w.label=='开始历史回放').disabled
    button('开始历史回放')
    assert len(calls)==1
    assert calls[0]['execution_overrides']['symbols']['META'] == {
        'quantity_policy':{'mode':'fixed','quantity':2},'take_profit':{'mode':'dollars','value':40.}}
    assert 'stop_loss' not in calls[0]['execution_overrides']['symbols']['META']
    next(w for w in app.checkbox if w.label=='使用标的／想法／组合的专属止盈止损').uncheck().run()
    button('开始历史回放')
    assert len(calls)==2 and not calls[-1]['use_specific_exits']
    button('这项目标恢复全部继承')
    assert not app.exception
    button('开始历史回放')
    assert calls[-1]['execution_overrides']['symbols'] == {}
