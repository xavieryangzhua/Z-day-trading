import pandas as pd
import pytest
import engine
import layered_research as layered
from paper_logic import exit_reason


def frame(n):
    return pd.DataFrame({'open':[100.]*n,'close':[99.]*n,'rsi11':[25.,19.]+[19.]*(n-2)},index=pd.date_range('2026-01-02 09:30',periods=n,freq='min',tz='America/New_York'))


class Quote:
    entry_quote=4.
    def __init__(self,values):self.values=values
    def __call__(self,i):return self.values[i]


@pytest.mark.parametrize('rule,check',[(dict(type='entry_gain_pct',minutes=1,threshold=.0005),0),(dict(type='entry_gain_pct',minutes=3,threshold=.001),2),(dict(type='entry_two_green'),1)])
@pytest.mark.parametrize('quote,reason',[(5.,'fallback_take_profit'),(3.,'fallback_stop_loss')])
def test_condition_failure_activates_fallback_only_after_designated_check(rule,check,quote,reason):
    d=frame(6);protected={**rule,'fallback_take_profit':.25,'fallback_stop_loss':.25}
    quotes=[quote]*check+[4.,quote,4.,4.,4.,4.]
    result=engine.exit_trade(d,0,protected,Quote(quotes))
    assert result[0]==check+1 and result[3]==reason
    # Paper's independent protection is configured by execution, not this research field.
    assert exit_reason(d,d.index[0],protected,None) is None
    assert engine.exit_trade(d,0,rule,Quote(quotes))[3]=='session_close'


def test_condition_success_precedes_fallback_and_short_session_closes():
    d=frame(4);d['close']=101.
    r=dict(type='entry_two_green',fallback_take_profit=.25,fallback_stop_loss=.25)
    assert engine.exit_trade(d,0,r,Quote([3.]*4))[3]=='entry_two_green'
    assert engine.exit_trade(d.iloc[:1],0,r,Quote([3.]))[3]=='session_close'


@pytest.mark.parametrize('rule',[dict(type='fixed',minutes=5,fallback_take_profit=.25,fallback_stop_loss=.25),dict(type='entry_two_green',fallback_take_profit=.25)])
def test_invalid_fallback_does_not_leak_into_fixed_holds(rule):
    with pytest.raises(ValueError):engine.validate_rule('sell',rule)


@pytest.mark.parametrize('minutes',[5,10,30])
def test_ladder_full_holding_period_and_end_of_day(monkeypatch,minutes):
    d=frame(minutes+4);d['close']=[100.,100.]+([98.,102.]*len(d))[:len(d)-2]
    monkeypatch.setattr(layered,'prepare_sessions',lambda bars:[(bars,{'volatility':.2})])
    monkeypatch.setattr(layered,'choose_contract',lambda *args:(100.,400.))
    monkeypatch.setattr(layered,'european_call',lambda spot,*args:spot-100+4)
    s,ts,_=layered.backtest(d,minutes)
    assert len(ts)==1 and ts[0]['reason']==f'fixed_{minutes}'
    assert pd.Timestamp(ts[0]['exit_time'])-pd.Timestamp(ts[0]['entry_time'])==pd.Timedelta(minutes=minutes)
    assert s['hold_minutes']==minutes
    _,short,_=layered.backtest(d.iloc[:3],minutes)
    assert short[0]['reason']=='session_close'


def test_layered_table_retains_legacy_but_shows_all_current_variants(tmp_path,monkeypatch):
    import json
    import hashlib
    import store
    import equities
    monkeypatch.setattr(store,'HOME',tmp_path/'storage')
    store.initialize()
    item=store.save('buy','分档测试','分档测试规则')
    store.register(item['id'],{'type':'rsi11_ladder'})
    with store.locked():
        items=store._read()
        for x in items:
            if x['id']==item['id']:x['realize']=True;item=x.copy()
        store._write(items)
    monkeypatch.setattr(equities,'DATA_DIR',tmp_path)
    source=tmp_path/'NVDA_1min.csv';source.write_text('test source bytes')
    layered.initialize()
    with store.connect() as db:
        for variant in ('legacy_tp25_sl40','fixed_5','fixed_10','fixed_30'):
            minutes=5 if variant.startswith('legacy') else int(variant.split('_')[1])
            summary=dict(hold_minutes=minutes,trades=1,win_rate=1.,mean_return=.1,account_return=.01,final_equity=3030.,max_drawdown_return=.05,max_drawdown_dollars=150.,max_adverse_return=.2,skipped_cash=0)
            db.execute('INSERT INTO layered_runs(symbol,variant,code_hash,source_hash,summary,snapshot) VALUES(?,?,?,?,?,?)',('NVDA',variant,store.digest(layered.snapshot()),hashlib.sha256(source.read_bytes()).hexdigest(),json.dumps(summary),json.dumps({'idea':item})))
    rows=layered.rows(['NVDA'])
    assert sorted(x['持有分钟'] for x in rows)==[5,10,30]
    with store.connect() as db:assert db.execute('SELECT count(*) FROM layered_runs').fetchone()[0]==4
