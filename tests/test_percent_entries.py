import numpy as np
import pandas as pd
import pytest
import engine


def bars(opens, closes, index=None):
    return pd.DataFrame({'open':opens, 'close':closes}, index=index if index is not None else
                        pd.date_range('2026-10-30 09:30', periods=len(opens), freq='min', tz='America/New_York'))


def rule(minutes):
    return {'type':'percent_drop', 'minutes':minutes, 'percent':.1 if minutes==1 else .2}


def test_one_minute_inclusive_and_scale_invariant():
    b=bars([100,100,100,100], [99.9,99.91,100.2,90])
    expected=[False,True,False,False]
    for scale in (1,2,7,70):
        assert engine.entry_signals(b*scale,rule(1)).tolist()==expected


def test_three_minutes_rolls_and_allows_green_middle():
    b=bars([100,99.8,100,100,100], [99.8,100,99.8,99.59,100])
    assert engine.entry_signals(b,rule(3)).tolist()==[False,False,False,True,True]
    changed=b.copy();changed.iloc[3]=[500,1]
    assert engine.entry_signals(changed,rule(3))[3] == engine.entry_signals(b,rule(3))[3]


def test_no_gaps_no_cross_day_no_next_bar_lookahead():
    b=bars([100]*4,[99]*4)
    idx=b.index.tolist();idx[2]+=pd.Timedelta(minutes=1);idx[3]+=pd.Timedelta(minutes=1)
    b.index=pd.DatetimeIndex(idx)
    assert not engine.entry_signals(b,rule(3)).any()
    b=bars([100,100],[99,99],pd.DatetimeIndex(['2026-10-29 15:59','2026-10-30 09:30']).tz_localize('America/New_York'))
    assert not engine.entry_signals(b,rule(1)).any()
    assert not engine.entry_signals(bars([100],[99]),rule(1)).any()


def test_invalid_percent_rule_rejected():
    with pytest.raises(ValueError):
        engine.validate_rule('buy',{'type':'percent_drop','minutes':0,'percent':.1})


NEW_RULE = {'type':'three_minute_drop_by_symbol','index_percent':.4,'stock_percent':.8}


@pytest.mark.parametrize('symbol,threshold', [(s,.4) for s in ('SPY','QQQ','SPX')] +
                         [(s,.8) for s in ('NVDA','TSLA','AAPL','META','MU','GOOGL')])
def test_differentiated_strict_thresholds_and_causality(symbol, threshold):
    engine.validate_rule('buy', NEW_RULE)
    for delta, expected in ((-.001,False),(0,False),(.001,True)):
        b = bars([100,99,100,100], [99,100,100-threshold-delta,1])
        b.attrs['symbol'] = symbol
        for scale in (1,7,70):
            assert engine.entry_signals(b*scale, NEW_RULE).tolist() == [False,False,False,expected]
        b.iloc[3] = [900,900]
        assert bool(engine.entry_signals(b, NEW_RULE)[3]) is expected


def test_differentiated_symbol_identity_gaps_and_rolling():
    b = bars([100,100,100,100,100], [100,100,99.5,99.4,100])
    b['symbol'] = 'SPY'  # SPY research data stores identity in a column.
    assert engine.entry_signals(b, NEW_RULE).tolist() == [False,False,False,True,True]
    b = b.drop(columns='symbol')
    with pytest.raises(ValueError, match='明确'):
        engine.entry_signals(b, NEW_RULE)
    b.attrs['symbol'] = 'META'
    assert not engine.entry_signals(b, NEW_RULE).any()
    b.close = 98
    b.index = b.index[:3].append(b.index[3:]+pd.Timedelta(minutes=1))
    assert not engine.entry_signals(b, NEW_RULE).any()
    b.index = pd.DatetimeIndex(['2026-10-29 15:57','2026-10-29 15:58','2026-10-29 15:59',
                               '2026-10-30 09:30','2026-10-30 09:31']).tz_localize('America/New_York')
    assert not engine.entry_signals(b, NEW_RULE).any()
    with pytest.raises(ValueError):
        engine.validate_rule('buy', {**NEW_RULE, 'stock_percent': .2})


def test_archive_buy_preserves_history_and_backup(tmp_path, monkeypatch):
    import json
    import store
    monkeypatch.setattr(store, 'HOME', tmp_path)
    store.initialize()
    item = store.save('buy', 'remove me', 'description')
    with store.connect() as db:
        db.execute('INSERT INTO runs(id,created_at,idea_id,signature,snapshot,source,parameters,engine_hash,summary,trades) '
                   'VALUES(1,?,?,?,?,?,?,?,?,?)', ('now',item['id'],'sig','{}','{}','{}','hash','[]','[]'))
    backup = store.archive_buy(item['id'])
    assert any(x['id'] == item['id'] for x in json.loads((backup/'ideas.json').read_text()))
    assert all(x['id'] != item['id'] for x in store.ideas())
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM ideas WHERE id=?',(item['id'],)).fetchone()[0] == 0
        assert db.execute('SELECT idea_id FROM runs WHERE id=1').fetchone()[0] == item['id']
    assert store.archive_buy(item['id']) is None


def test_threshold_migration_replaces_only_three_minute_idea(tmp_path, monkeypatch):
    import store
    from updates.three_minute_thresholds import apply, NAME
    monkeypatch.setattr(store, 'HOME', tmp_path)
    store.initialize()
    old = store.save('buy', '最近3分钟累计跌幅≥0.2%', '旧定义\n普通组合当前执行与收益口径：模型说明')
    store.register(old['id'], rule(3))
    one = store.save('buy', '一分钟', '保留一分钟定义')
    store.register(one['id'], rule(1))
    before_one = next(x for x in store.ideas() if x['id'] == one['id'])
    new_id = apply()
    assert apply() == new_id
    items = store.ideas()
    assert all(x['id'] != old['id'] for x in items)
    assert next(x for x in items if x['id'] == one['id']) == before_one
    new = next(x for x in items if x['id'] == new_id)
    assert new['name'] == NAME and new['implementation'] == NEW_RULE
    assert store.ready(new) and not new['realize']
    assert '严格大于' in new['description'] and '模型说明' in new['description']
