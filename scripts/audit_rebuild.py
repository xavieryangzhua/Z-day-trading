"""Verify current snapshots, source hashes and the per-symbol deletion ledger."""
import sys,json,hashlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store,engine,equities


def main():
    items=store.ideas();buys=[x for x in items if x['kind']=='buy'];sells=[x for x in items if x['kind']=='sell']
    assert all(store.ready(x) and x['realize'] for x in items),'Unrealized ideas remain'
    report={}
    for symbol in ('SPY','QQQ',*equities.SYMBOLS,'SPX'):
        code=store.digest(engine.code_snapshot()) if symbol=='SPY' else store.digest(equities.code_snapshot())
        path=equities.DATA_DIR/f'{symbol}_1min.csv';source_hash=hashlib.sha256(path.read_bytes()).hexdigest()
        combos=[]
        with store.connect() as db:
            for buy in buys:
                if buy['implementation']['type']=='spx_first_round_touch' and symbol!='SPX':continue
                if symbol=='SPY':
                    r=db.execute('SELECT signature,engine_hash,source,summary FROM runs WHERE idea_id=? ORDER BY id DESC LIMIT 1',(buy['id'],)).fetchone()
                    assert r and json.loads(r['source'])['actual_sha256']==source_hash
                else:
                    r=db.execute('SELECT signature,engine_hash,source_hash,status,summary FROM stock_runs WHERE symbol=? AND idea_id=? ORDER BY id DESC LIMIT 1',(symbol,buy['id'])).fetchone()
                    assert r and r['source_hash']==source_hash
                assert r['engine_hash']==code,(symbol,buy['name'],'stale code')
                assert r['signature']==store.signature(buy,sells),(symbol,buy['name'],'stale rules')
                removed=store.excluded(symbol,buy['id'])
                summary=[x for x in json.loads(r['summary']) if x['sell_id'] not in removed]
                assert {x['sell_id'] for x in summary}=={x['id'] for x in sells if x['id'] not in removed},(symbol,buy['name'],'missing/reappearing pair')
                for x in summary:
                    combos.append({'buy':buy['name'],**x,'status':r['status'] if symbol!='SPY' else 'complete'})
        meaningful=[c for c in combos if c['trades']>=30 and c['status']=='complete']
        best=max(meaningful,key=lambda x:x['mean_return']) if meaningful else None
        report[symbol]={'combinations':len(combos),'with_trades':sum(c['trades']>0 for c in combos),
                        'unsupported':sum(c['status']=='unsupported_data' for c in combos),
                        'positive':sum(c['mean_return'] is not None and c['mean_return']>0 for c in combos),
                        'best_at_least_30_trades':best}
    with store.connect() as db:removed=db.execute('SELECT count(*) FROM excluded_combinations').fetchone()[0]
    result={'verified_at':store.now(),'removed_old_combinations':removed,'symbols':report}
    (store.HOME/'rebuild_20261030_summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
