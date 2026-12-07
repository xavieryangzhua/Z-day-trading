"""Verify each current trade and publish pricing coverage, without broker access."""
import sys,json,math
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store,engine,equities
from research_pricing import prepare_sessions, PARAMETERS

def main():
    active={x['id'] for x in store.ideas() if x['kind']=='buy'}
    report={}
    for symbol in ('SPY','QQQ','SPX',*equities.SYMBOLS):
        bars,_=engine.load_data() if symbol=='SPY' else equities.load_stock(symbol)
        sessions=prepare_sessions(bars)
        code=store.digest(engine.code_snapshot() if symbol=='SPY' else equities.code_snapshot())
        with store.connect() as db:
            if symbol=='SPY': rows=db.execute('SELECT idea_id,engine_hash,parameters,summary,trades FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY idea_id)').fetchall()
            else: rows=db.execute('SELECT idea_id,engine_hash,parameters,summary,trades FROM stock_runs WHERE symbol=? AND id IN (SELECT max(id) FROM stock_runs GROUP BY symbol,idea_id)',(symbol,)).fetchall()
        count=combos=0
        for row in rows:
            if row['idea_id'] not in active:continue
            assert row['engine_hash']==code
            assert json.loads(row['parameters'])['pricing_model']==PARAMETERS['pricing_model']
            trades=json.loads(row['trades']); summary=json.loads(row['summary']); combos+=len(summary)
            bysell={x['sell_id']:[] for x in summary}
            for t in trades:
                assert t['pricing_model']==PARAMETERS['pricing_model'] and t['option_entry']>0
                assert t['volatility_source']['through_date'][:10]<t['entry_time'][:10]
                assert t['exit_time']<=t['expiry']
                assert math.isclose(t['net_profit'],(t['option_exit']-t['option_entry'])*100-2,abs_tol=1e-8)
                assert math.isclose(t['net_return'],t['net_profit']/(t['option_entry']*100),abs_tol=1e-10)
                bysell[t['sell_id']].append(t)
            for s in summary:
                sample=bysell[s['sell_id']]
                assert len(sample)==s['trades']
                if sample:
                    assert math.isclose(s['mean_return'],sum(t['net_return'] for t in sample)/len(sample),abs_tol=1e-10)
                    assert s['win_rate']==sum(t['net_profit']>0 for t in sample)/len(sample)
            count+=len(trades)
        report[symbol]=dict(combinations=combos,trade_observations=count,usable_sessions=len(sessions),
            start=sessions[0][0].index[0].isoformat(),end=sessions[-1][0].index[-1].isoformat())
        print(symbol,report[symbol],flush=True)
    (store.HOME/'pricing-audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
