from datetime import date
import json
import zipfile

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import engine
import replay_data as source
import replay_engine as replay
import replay_store as book
import store


def test_setup_without_historical_data(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path / 'storage')
    monkeypatch.setattr(source.equities, 'DATA_DIR', tmp_path / 'missing-data')
    monkeypatch.setattr(source, 'supplement_dir', lambda: tmp_path / 'missing-replay')
    assert source.available_dates() == []
    app = AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert not app.exception
    assert not store.HOME.exists()


def config(**changes):
    return dict(dates=['2026-10-12'], symbols=['QQQ'], threshold_mode='percent',
                take_profit=None, stop_loss=None, strategy_exit=True, **changes)


def combo(symbol='QQQ', name='b', mean=.1, minutes=3):
    return dict(id=f'{symbol}:{name}:s', symbol=symbol, mean_return=mean, win_rate=.5,
                buy=dict(id=name, name=name, implementation={'type': 'rsi11_below', 'threshold': 20}),
                sell=dict(id='s', name='fixed', implementation={'type': 'fixed', 'minutes': minutes}))


def frame(day='2026-10-12', early=False):
    idx = pd.date_range(day+' 09:30', periods=210 if early else 390, freq='min', tz=source.NY)
    return pd.DataFrame(dict(open=100., high=101., low=99., close=100., volume=100., rsi11=50.), index=idx)


def simulate(monkeypatch, cfg, combos, frames, signals, price=None):
    monkeypatch.setattr(engine, 'entry_signals', lambda day, rule: np.array([i in signals for i in range(len(day))]))
    if price is not None:
        monkeypatch.setattr(replay, 'european_call', price)
    data = {s: {d: frames[d].copy() for d in cfg['dates']} for s in cfg['symbols']}
    hv = {s: {d: dict(volatility=.2, through_date=str(date.fromisoformat(d)-pd.Timedelta(days=1))) for d in cfg['dates']} for s in cfg['symbols']}
    events = []; trades = []; daily = []
    runner = replay.Replay(cfg, combos, events.append, trades.append, daily.append)
    result = runner.run(data, hv)
    return result, events, trades, daily


def test_protection_whole_position_net_dollars_and_gross_percent():
    cfg = config(); cfg.update(threshold_mode='dollars', take_profit=30, stop_loss=30)
    assert replay.protection(cfg, 100, 112, 3) == ('take_profit', 30)
    assert replay.protection(cfg, 100, 92, 3) == ('stop_loss', -30)
    assert replay.protection(cfg, 100, 112, 1)[0] is None
    cfg.update(threshold_mode='percent', take_profit=25, stop_loss=25)
    assert replay.protection(cfg, 100, 125, 3) == ('take_profit', 25)
    assert replay.protection(cfg, 100, 75, 1) == ('stop_loss', -25)


@pytest.mark.parametrize('mode', ['percent', 'dollars'])
def test_stop_exemption_matches_fixed_rules_only_and_preserves_take_profit(mode):
    cfg = config(); cfg.update(threshold_mode=mode, stop_loss=20, take_profit=25,
                                stop_loss_exempt_fixed_minutes=[10,30])
    for minutes in (10,30):
        rule = dict(type='fixed', minutes=minutes)
        assert replay.protection(cfg,100,40,1,rule)[0] is None
        assert replay.protection(cfg,100,140,1,rule)[0] == 'take_profit'
    assert replay.protection(cfg,100,40,1,dict(type='fixed',minutes=15))[0] == 'stop_loss'
    assert replay.protection(cfg,100,40,1,dict(type='option_bracket_10'))[0] == 'stop_loss'
    cfg['strategy_exit'] = False
    assert replay.protection(cfg,100,40,1,dict(type='fixed',minutes=10))[0] == 'stop_loss'
    cfg.pop('stop_loss_exempt_fixed_minutes')
    cfg['strategy_exit'] = True
    assert replay.protection(cfg,100,40,1,dict(type='fixed',minutes=10))[0] == 'stop_loss'


@pytest.mark.parametrize('minutes', [10,30])
def test_exempt_trade_survives_open_close_losses_until_fixed_exit(monkeypatch, minutes):
    cfg = config(); cfg.update(stop_loss=20, take_profit=25, stop_loss_exempt_fixed_minutes=[10,30])
    bars = frame()
    bars.loc[bars.index[1]:,'close'] = 99.
    bars.loc[bars.index[2]:,'open'] = 99.
    _, events, trades, _ = simulate(monkeypatch,cfg,[combo(minutes=minutes)],{'2026-10-12':bars},{1},
        lambda spot,*args: 1. if spot==100 else .5)
    assert len(trades) == 1
    t=trades[0]
    assert t['exit_reason'] == '固定持有时间' and t['net_profit'] == -52
    assert pd.Timestamp(t['exit_time'])-pd.Timestamp(t['entry_time']) == pd.Timedelta(minutes=minutes)
    assert t['stop_loss_exempt'] and t['effective_stop_loss'] is None
    assert next(e for e in events if e['kind']=='entry')['stop_loss_exempt']


def test_exempt_fixed_trade_still_flattens_before_close(monkeypatch):
    cfg = config(); cfg.update(symbols=['SPX'], stop_loss=20, stop_loss_exempt_fixed_minutes=[30])
    _,_,trades,_ = simulate(monkeypatch,cfg,[combo('SPX',minutes=30)],{'2026-10-12':frame()},{385},lambda *args:1.)
    assert trades[0]['entry_time'].endswith('15:55:00-04:00')
    assert trades[0]['exit_time'].endswith('15:59:00-04:00')
    assert trades[0]['exit_reason']=='session_end_before_close'


def test_symbol_caps_override_all_in_without_affecting_other_symbols(monkeypatch):
    cfg = config(); cfg.update(symbols=['QQQ','MU','META'], symbol_quantity_caps={'MU':1,'META':1})
    _,events,trades,_ = simulate(monkeypatch,cfg,[combo(s,mean=.9) for s in cfg['symbols']],
        {'2026-10-12':frame()},{1},lambda *args:1.)
    sizes={t['symbol']:t['quantity'] for t in trades}
    assert sizes == {'META':1,'MU':1,'QQQ':27}
    assert sum(t['fee'] for t in trades)==58
    for t in trades:
        if t['symbol'] in ('MU','META'):
            assert t['quantity_cap']==1 and t['uncapped_quantity']>1
    assert all(e['cash']>=0 for e in events if e['kind']=='entry')


@pytest.mark.parametrize('overrides', [
    {'symbol_quantity_caps':{'MU':0}}, {'symbol_quantity_caps':{'MU':1.5}},
    {'symbol_quantity_caps':{'META':True}}, {'symbol_quantity_caps':{'unknown':1}},
    {'stop_loss_exempt_fixed_minutes':[10,10]}, {'stop_loss_exempt_fixed_minutes':[True]},
    {'stop_loss_exempt_fixed_minutes':[20]}, {'stop_loss_exempt_fixed_minutes':'10'},
])
def test_invalid_execution_overrides_rejected(overrides):
    cfg = config(); cfg.update(overrides)
    with pytest.raises(ValueError):
        replay.validate(cfg)


def test_carry_cash_priority_fees_and_paper_fixed_exit(monkeypatch):
    cfg = config(); cfg['dates'] += ['2026-10-14']
    frames = {d: frame(d) for d in cfg['dates']}
    result, events, trades, daily = simulate(monkeypatch, cfg,
        [combo(name='low'), combo(name='high', mean=.6)], frames, {1, 2}, lambda *args: 1.)
    assert len(trades) == 2
    assert all(t['quantity'] == 3 and t['combo_id'] == 'QQQ:high:s' for t in trades)
    assert trades[0]['entry_time'].endswith('09:31:00-04:00')
    assert trades[0]['exit_time'].endswith('09:34:00-04:00')
    assert trades[0]['exit_reason'] == '固定持有时间'
    assert result['fees'] == 12 and result['final_equity'] == 2988
    assert daily[1]['opening_equity'] == daily[0]['closing_equity'] == 2994
    assert sum(t['net_profit'] for t in trades) == result['net_profit']
    assert any(e.get('reason') == 'same_symbol_position' for e in events)
    assert any(e.get('lower_priority_combo_ids') == ['QQQ:low:s'] for e in events)


def test_schedule_existing_positions_survive_switch_and_flatten(monkeypatch):
    cfg = config(); cfg.update(symbols=['QQQ','SPX'], strategy_exit=False)
    result, events, trades, _ = simulate(monkeypatch, cfg, [combo(), combo('SPX')],
        {'2026-10-12': frame()}, {269, 270, 389}, lambda *args: 1.)
    assert len(trades) == 2
    assert trades[0]['entry_time'].endswith('13:59:00-04:00')
    assert trades[1]['entry_time'].endswith('14:00:00-04:00')
    assert all(t['exit_time'].endswith('15:59:00-04:00') for t in trades)
    assert all(t['exit_reason'] == 'session_end_before_close' for t in trades)
    assert any(e.get('symbol') == 'SPX' and e.get('reason') == 'outside_entry_window' for e in events)
    close = pd.Timestamp('2025-11-28 13:00', tz=source.NY)
    assert not replay.window_allows('SPX', close-pd.Timedelta(minutes=10), close)


def test_equity_floor_blocks_new_entries_across_days(monkeypatch):
    cfg = config(); cfg.update(dates=['2026-10-12','2026-10-13'], stop_loss=25)
    frames = {d: frame(d) for d in cfg['dates']}
    frames['2026-10-12'].loc[frames['2026-10-12'].index[1:], 'close'] = 99.
    result, events, trades, daily = simulate(monkeypatch, cfg, [combo(mean=.9)], frames, {1, 10},
        lambda spot, *args: 1. if spot == 100 else .5)
    assert len(trades) == 1 and trades[0]['quantity'] == 29
    assert trades[0]['exit_reason'] == 'stop_loss'
    assert result['final_equity'] == 1492
    assert daily[1]['trades'] == 0 and daily[1]['net_profit'] == 0
    assert any(e.get('reason') == 'equity_below_2000' for e in events)


def test_protection_wins_over_later_strategy_and_real_mark_fill(monkeypatch):
    cfg = config(); cfg.update(take_profit=25)
    bars = frame(); bars.loc[bars.index[1], 'close'] = 101
    _, _, trades, _ = simulate(monkeypatch, cfg, [combo(minutes=30)], {'2026-10-12':bars}, {1},
        lambda spot, *args: 1. if spot == 100 else 1.6)
    assert trades[0]['exit_reason'] == 'take_profit'
    assert trades[0]['exit_value'] == 160
    assert trades[0]['net_profit'] == 58


def test_calendar_missing_session_not_silently_dropped_and_early_close():
    assert source.range_dates(date(2026,10,26),date(2026,10,30)) == [f'2026-10-{d}' for d in range(26,31)]
    assert source.range_dates(date(2025,11,24),date(2025,11,28)) == ['2025-11-24','2025-11-25','2025-11-26','2025-11-28']
    source.validate_bars(frame('2025-11-28', early=True), 'QQQ')
    with pytest.raises(ValueError, match='完整交易日'):
        source.validate_bars(frame().iloc[:-1], 'QQQ')
    with pytest.raises(ValueError, match='已经结束'):
        bad = config(); bad['dates'] = ['2025-11-27']; replay.validate(bad)


@pytest.mark.parametrize('day,clock,complete',[
    ('2026-11-02','2026-11-02 15:59:59',False),
    ('2026-11-02','2026-11-02 16:00:00',True),
    ('2026-11-03','2026-11-02 16:04:00',False),
    ('2026-11-27','2026-11-27 12:59:59',False),
    ('2026-11-27','2026-11-27 13:00:00',True),
    ('2026-11-26','2026-11-26 17:00:00',False),
])
def test_same_day_replay_only_after_cash_close(monkeypatch,day,clock,complete):
    now=pd.Timestamp(clock,tz=source.NY).to_pydatetime()
    check=source.completed_session
    assert check(date.fromisoformat(day),now)==complete
    monkeypatch.setattr(replay,'completed_session',lambda d:check(d,now))
    cfg=config();cfg['dates']=[day]
    if complete:assert replay.validate(cfg)==cfg
    else:
        with pytest.raises(ValueError,match='已经结束'):replay.validate(cfg)


def test_store_pages_snapshot_export_and_duplicate_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    assert book.jobs() == [] and not list(tmp_path.iterdir())
    sid = book.create(config(), 'hash')
    with pytest.raises(ValueError, match='已有'):
        book.create(config(), 'hash')
    book.append(sid, [dict(time='2026-10-12T09:30:00-04:00',kind='test',n=i) for i in range(205)],
                [dict(day='2026-10-12',combo_id='c',symbol='QQQ',net_profit=10,quantity=3)],
                dict(day='2026-10-12',net_profit=10))
    records, count = book.rows(sid, 'events', page=3)
    assert count == 205 and len(records) == 5 and records[0]['n'] == 200
    assert 'snapshot' not in book.job(sid)
    assert book.job(sid, True)['snapshot']['code_hash'] == 'hash'
    assert book.combo_totals(sid)[0]['net_profit'] == 10
    book.cancel(sid); assert book.cancelled(sid)
    book.update(sid, status='completed')
    with zipfile.ZipFile(book.export_zip(sid)) as z:
        assert len(z.read('events.jsonl').splitlines()) == 205
        assert json.loads(z.read('daily.json'))[0]['net_profit'] == 10
        assert json.loads(z.read('run.json'))['config']['dates'] == ['2026-10-12']


def test_ui_starts_only_on_submit_and_passes_parameters(tmp_path, monkeypatch):
    import replay_control
    monkeypatch.setattr(store, 'HOME', tmp_path)
    calls = []
    monkeypatch.setattr(replay_control, 'start', lambda cfg: calls.append(cfg) or 'test')
    app = AppTest.from_string('import replay_ui\nreplay_ui.render_setup()').run()
    assert not app.exception and not calls and not list(tmp_path.iterdir())
    next(w for w in app.selectbox if w.label == '回放日期').set_value('单日').run()
    app.date_input[0].set_value(date(2026,10,12)).run()
    app.radio[0].set_value('整笔净盈亏（美元，含手续费）')
    app.number_input[0].set_value(45.)
    app.number_input[1].set_value(20.)
    next(b for b in app.button if b.label == '开始历史回放').click().run()
    assert not app.exception and len(calls) == 1
    assert calls[0]['dates'] == ['2026-10-12'] and calls[0]['threshold_mode'] == 'dollars'
    assert calls[0]['take_profit'] == 45 and calls[0]['stop_loss'] == 20
    assert calls[0]['allow_download'] is False
    assert calls[0]['stop_loss_exempt_fixed_minutes'] == [10,30]
    assert calls[0]['symbol_quantity_caps'] == {'MU':1,'META':1}
    next(w for w in app.multiselect if w.label == '不执行止损的固定持有方法').set_value([5,15])
    next(w for w in app.number_input if w.label == 'MU 每笔上限（张）').set_value(2)
    next(w for w in app.number_input if w.label == 'META 每笔上限（张）').set_value(0)
    next(w for w in app.number_input if w.label == 'AAPL 每笔上限（张）').set_value(1)
    next(b for b in app.button if b.label == '开始历史回放').click().run()
    assert not app.exception
    assert calls[1]['stop_loss_exempt_fixed_minutes']==[5,15]
    assert calls[1]['symbol_quantity_caps']=={'MU':2,'AAPL':1}


def test_symbol_totals_reconcile_fees_dates_zero_fills_and_ui(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    cfg = config(); cfg.update(symbols=['QQQ','MU','SPX'], dates=['2026-10-12','2026-10-13'])
    sid = book.create(cfg, 'hash')
    trades = [dict(day=d, symbol=s, combo_id='c', net_profit=p, quantity=q, fee=2*q)
              for d,s,p,q in [('2026-10-12','QQQ',20,2), ('2026-10-12','QQQ',-7,1),
                              ('2026-10-12','MU',-5,1), ('2026-10-13','QQQ',0,1),
                              ('2026-10-13','MU',3,1)]]
    book.append(sid, [], trades)
    book.update(sid, status='completed')
    other = book.create(cfg, 'hash')
    book.append(other, [], [dict(day='2026-10-12', symbol='MU', combo_id='c', net_profit=-999, quantity=1, fee=2)])
    book.update(other, status='completed')
    before = book.path().read_bytes()
    rows = book.symbol_totals(sid)
    assert [r['symbol'] for r in rows] == ['MU','SPX','QQQ']
    assert sum(r['net_profit'] for r in rows) == 11
    assert sum(r['fees'] for r in rows) == 12  # Already included in net_profit.
    assert all(r['profit_total']+r['loss_total'] == r['net_profit'] for r in rows)
    qqq = rows[-1]
    assert (qqq['wins'],qqq['losses'],qqq['flat'],qqq['contracts']) == (1,1,1,4)
    assert qqq['win_rate_pct'] == pytest.approx(100/3)
    assert rows[1]['trades'] == 0 and rows[1]['win_rate_pct'] is None
    assert sum(r['net_profit'] for r in book.symbol_totals(sid, '2026-10-12')) == 8
    assert sum(r['net_profit'] for r in book.symbol_totals(sid, '2026-10-13')) == 3
    assert book.path().read_bytes() == before
    with zipfile.ZipFile(book.export_zip(sid)) as z:
        assert sum(r['net_profit'] for r in json.loads(z.read('symbols.json'))) == 11
        assert sum(r['net_profit'] for r in json.loads(z.read('symbols_by_day.json'))['2026-10-13']) == 3
    app = AppTest.from_string('import replay_ui\nreplay_ui.render_results()').run()
    next(s for s in app.selectbox if s.label == '选择回放').set_value(sid).run()
    assert not app.exception
    assert app.dataframe[0].value['净盈亏 ($)'].sum() == 11
    next(s for s in app.selectbox if s.label == '标的汇总日期').set_value('2026-10-13').run()
    assert not app.exception
    assert app.dataframe[0].value['净盈亏 ($)'].sum() == 3


def test_detail_filters_combine_symbol_date_paging_and_ui(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'HOME', tmp_path)
    cfg = config(); cfg.update(symbols=['QQQ','META'], dates=['2026-10-12','2026-10-13'])
    sid = book.create(cfg, 'hash')
    trades = [dict(day=d, symbol=s, combo_id=s+':c', net_profit=p, quantity=1,
                   buy_name='buy', sell_name='sell') for d,s,p in
              [('2026-10-12','META',-10), ('2026-10-13','META',3), ('2026-10-12','QQQ',20)]]
    events = [dict(time='2026-10-12T09:30:00-04:00',kind='signal',symbol='META',n=i) for i in range(101)]
    events += [dict(time='2026-10-13T09:30:00-04:00',kind='signal',symbol='META'),
               dict(time='2026-10-12T09:30:00-04:00',kind='signal',symbol='QQQ'),
               dict(time='2026-10-12T09:30:00-04:00',kind='valuation')]
    book.append(sid, events, trades); book.update(sid, status='completed')
    other = book.create(cfg, 'hash')
    book.append(other, events, trades); book.update(other, status='completed')
    before = book.path().read_bytes()
    result, count = book.rows(sid, 'events', page=2, day='2026-10-12', symbol='META')
    assert count == 101 and len(result) == 1 and result[0]['n'] == 100
    assert book.rows(sid, 'events', symbol='META')[1] == 102
    assert book.rows(sid, 'events')[1] == 104  # Account-wide events remain available.
    result, count = book.rows(sid, 'trades', day='2026-10-12', symbol='META')
    assert count == 1 and result[0]['net_profit'] == -10
    assert book.rows(sid, 'trades', symbol="META' OR 1=1 --")[1] == 0
    assert book.combo_totals(sid, symbol='META')[0]['net_profit'] == -7
    assert book.combo_totals(sid, day='2026-10-12', symbol='META')[0]['trades'] == 1
    assert book.combo_totals(sid, day='2026-10-12', symbol='META')[0]['net_profit'] == -10
    assert book.combo_totals(sid, symbol='MU') == []
    assert book.path().read_bytes() == before
    app = AppTest.from_string('import replay_ui\nreplay_ui.render_results()').run()
    next(s for s in app.selectbox if s.label == '选择回放').set_value(sid).run()
    next(s for s in app.selectbox if s.label == '明细标的').set_value('META').run()
    next(s for s in app.selectbox if s.label == '明细日期').set_value('2026-10-12').run()
    assert not app.exception
    assert app.dataframe[-1].value['标的'].tolist() == ['META']
    assert app.dataframe[-1].value['净盈亏 ($)'].sum() == -10
    next(r for r in app.radio if r.label == '查看明细').set_value('使用组合').run()
    assert not app.exception and app.dataframe[-1].value['净盈亏 ($)'].sum() == -10
    next(r for r in app.radio if r.label == '查看明细').set_value('完整日志').run()
    next(n for n in app.number_input if n.label == '明细页').set_value(2).run()
    assert not app.exception and len(app.dataframe[-1].value) == 1
    next(s for s in app.selectbox if s.label == '明细标的').set_value('QQQ').run()
    assert not app.exception
    assert next(n for n in app.number_input if n.label == '明细页').value == 1
    assert app.dataframe[-1].value['标的'].tolist() == ['QQQ']


def test_replay_cancellation_keeps_partial_logs(monkeypatch):
    cfg = config(); bars = frame(); events = []
    runner = replay.Replay(cfg, [combo()], emit=events.append, cancelled=lambda: len(events)>8)
    monkeypatch.setattr(engine, 'entry_signals', lambda *args: np.zeros(390, dtype=bool))
    with pytest.raises(replay.Cancelled):
        runner.run({'QQQ':{'2026-10-12':bars}}, {'QQQ':{'2026-10-12':dict(volatility=.2, through_date='2026-10-09')}})
    assert events[-1]['kind'] == 'cancelled'
    assert not runner.daily


def test_current_buy_rules_are_causal_on_real_data():
    if not (store.HOME/'ideas.json').exists() or not source.equities.DATA_DIR.exists():
        pytest.skip('Optional local historical-data audit')
    combos = source.candidates(['QQQ','SPX'])
    for symbol in ('QQQ','SPX'):
        days, _, _ = source.load(symbol, ['2026-10-12'])
        day = days['2026-10-12']
        rules = {c['buy']['id']: c['buy']['implementation'] for c in combos if c['symbol'] == symbol}
        for key, rule in rules.items():
            full = engine.entry_signals(day, rule)
            for boundary in (1, 30, 90, 269, 270, 330, 389):
                prefix = day.iloc[:boundary+1].copy()
                # The current bar is unobserved at its open. Its future price
                # and indicators must not affect the signal that opens a trade.
                prefix.iloc[-1] = 1e6
                assert bool(engine.entry_signals(prefix, rule)[-1]) == bool(full[boundary]), (symbol, key, boundary)


def test_worker_saves_results_and_retains_failures(tmp_path, monkeypatch):
    from scripts import run_replay as worker
    monkeypatch.setattr(store, 'HOME', tmp_path)
    monkeypatch.setattr(worker, 'code_snapshot', lambda: {'test':'version'})
    monkeypatch.setattr(source, 'candidates', lambda symbols: [combo()])
    monkeypatch.setattr(source, 'load', lambda *args: ({'2026-10-12':frame()},
        {'2026-10-12':dict(volatility=.2, through_date='2026-10-09')}, [{'sha256':'test'}]))
    monkeypatch.setattr(engine, 'entry_signals', lambda *args: np.array([i==1 for i in range(390)]))
    sid = book.create(config(), store.digest({'test':'version'}))
    worker.run(sid)
    assert book.job(sid)['status'] == 'completed'
    assert book.job(sid)['summary']['trades'] == 1
    assert len(book.daily_rows(sid)) == 1
    assert book.rows(sid, 'events')[1] > 780
    sid2 = book.create(config(), 'wrong-version')
    worker.run(sid2)
    assert book.job(sid2)['status'] == 'failed'
    assert book.job(sid2)['summary'] == {} and book.daily_rows(sid2) == []
    sid3 = book.create(config(), store.digest({'test':'version'}))
    book.cancel(sid3); worker.run(sid3)
    assert book.job(sid3)['status'] == 'cancelled'
