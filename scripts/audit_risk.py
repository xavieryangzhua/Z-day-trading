"""Read-only audit of current risk summaries, trades, and funded ladder equity."""
import sys,json,math
import pandas as pd
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store,engine,equities,layered_research


def main():
    items=store.ideas();buys={x['id']:x for x in items if x['kind']=='buy' and x['implementation']['type']!='rsi11_ladder'}
    sells=[x for x in items if x['kind']=='sell'];sell_rules={x['id']:x['implementation'] for x in sells};code={'SPY':store.digest(engine.code_snapshot()),'other':store.digest(equities.code_snapshot())}
    report={};count=0
    with store.connect() as db:
        for symbol in ('SPY','SPX','QQQ',*equities.SYMBOLS):
            if symbol=='SPY':rows=db.execute('SELECT * FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY idea_id)').fetchall()
            else:rows=db.execute('SELECT * FROM stock_runs WHERE symbol=? AND id IN (SELECT max(id) FROM stock_runs GROUP BY symbol,idea_id)',(symbol,)).fetchall()
            ideas=combos=0
            for r in rows:
                b=buys.get(r['idea_id'])
                if not b or (b['implementation']['type']=='spx_first_round_touch' and symbol!='SPX'):continue
                assert r['engine_hash']==code['SPY' if symbol=='SPY' else 'other'],(symbol,b['name'])
                assert r['signature']==store.signature(b,sells)
                ideas+=1;trades=json.loads(r['trades']);summaries=json.loads(r['summary'])
                groups={s['sell_id']:[] for s in summaries}
                for t in trades:
                    rule=sell_rules[t['sell_id']]
                    minutes=(pd.Timestamp(t['exit_time'])-pd.Timestamp(t['entry_time'])).total_seconds()/60
                    if rule['type']=='fixed':
                        assert t['exit_reason'] in ('fixed','session_close')
                        assert minutes<=rule['minutes']
                        if t['exit_reason']=='fixed':assert minutes==rule['minutes']
                    if t['exit_reason'].startswith('fallback_'):
                        assert rule.get('fallback_take_profit')==rule.get('fallback_stop_loss')==.25
                        assert minutes >= (2 if rule['type']=='entry_two_green' else rule['minutes'])
                        gain=t['option_exit']/t['option_entry']-1
                        if t['exit_reason']=='fallback_take_profit':assert gain>=.25-1e-10
                        else:assert gain<=-.25+1e-10
                    assert t['max_adverse_return']+1e-8>=max(0.,-t['net_return'])
                    assert math.isclose(t['net_profit'],(t['option_exit']-t['option_entry'])*100-2,abs_tol=1e-7)
                    assert t['volatility_source']['through_date']<t['entry_time'][:10]
                    assert t['exit_reason'] not in ('global_stop_loss','global_take_profit')
                    assert 0<=t['max_adverse_price_return']<=1
                    assert t['max_adverse_price_return']<=t['max_adverse_return']+1e-8

                    groups[t['sell_id']].append(t);count+=1
                for s in summaries:
                    ts=groups[s['sell_id']];assert len(ts)==s['trades'];combos+=1
                    if not ts:continue
                    assert math.isclose(s['max_adverse_price_return'],max(t['max_adverse_price_return'] for t in ts),abs_tol=1e-10)
                    mae=[t['max_adverse_return'] for t in ts];wins=[t for t in ts if t['net_profit']>0];loss=[t for t in ts if t['net_profit']<0]
                    assert math.isclose(s['max_adverse_return'],max(mae),abs_tol=1e-10)
                    assert math.isclose(s['mean_adverse_return'],float(np.mean(mae)),abs_tol=1e-10)
                    assert math.isclose(s['win_rate'],len(wins)/len(ts),abs_tol=1e-10)
                    if wins:
                        assert math.isclose(s['winners_max_adverse_return'],max(t['max_adverse_return'] for t in wins),abs_tol=1e-10)
                        assert math.isclose(s['mean_win_return'],float(np.mean([t['net_return'] for t in wins])),abs_tol=1e-10)
                    if loss:assert s['max_drawdown_dollars']+1e-7>=max(-t['net_profit'] for t in loss)
            assert ideas==(58 if symbol=='SPX' else 57),(symbol,ideas)
            report[symbol]=dict(ideas=ideas,combinations=combos)
        ladder=db.execute("SELECT * FROM layered_runs WHERE variant IN ('fixed_5','fixed_10','fixed_30') AND id IN (SELECT max(id) FROM layered_runs GROUP BY symbol,variant)").fetchall()
        assert len(ladder)==27
        for r in ladder:
            assert r['code_hash']==store.digest(layered_research.snapshot())
            s=json.loads(r['summary']);ts=json.loads(r['trades']);curve=json.loads(r['equity']);assert curve
            assert math.isclose(s['final_equity'],3000+sum(t['net_profit'] for t in ts),abs_tol=1e-6)
            values=np.r_[3000.,[p['equity'] for p in curve]];peaks=np.maximum.accumulate(values)
            assert math.isclose(s['max_drawdown_dollars'],float(np.max(peaks-values)),abs_tol=1e-7)
            assert math.isclose(s['max_drawdown_return'],float(np.max((peaks-values)/peaks)),abs_tol=1e-10)
            for t in ts:
                assert t['reason'] in (f"fixed_{s['hold_minutes']}",'session_close')
                minutes=(pd.Timestamp(t['exit_time'])-pd.Timestamp(t['entry_time'])).total_seconds()/60
                assert minutes<=s['hold_minutes']
                if t['reason']!='session_close':assert minutes==s['hold_minutes']
            params=json.loads(r['parameters'])
            assert params['take_profit'] is params['stop_loss'] is None
            assert params['hold_minutes']==s['hold_minutes']
    print(json.dumps(dict(combinations=report,trade_records_checked=count,layered_accounts=len(ladder),verified=True),ensure_ascii=False,indent=2))

if __name__=='__main__':main()
