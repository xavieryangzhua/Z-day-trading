"""Explicit full research rerun for percentage drawdowns; no broker connections."""
import json,sys,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store,engine,equities


def run(symbol):
    if symbol=='SPY':
        with store.locked():
            items=store._read()
            for x in items:
                if x['kind']=='buy' and x.get('implementation',{}).get('type') not in ('rsi11_ladder','spx_first_round_touch'):x['realize']=False
            store._write(items)
        result=engine.run_pending()
        if result['errors']:raise RuntimeError(str(result['errors']))
    else:equities.run_stocks((symbol,))
    return symbol


def main():
    path=store.HOME/'drawdown-rebuild.json';done=[]
    def status(state,**extra):
        tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(dict(state=state,completed=done,updated_at=store.now(),**extra),ensure_ascii=False,indent=2));tmp.replace(path)
    status('running')
    try:
        with ProcessPoolExecutor(max_workers=2) as pool:
            futures={pool.submit(run,s):s for s in ('SPY','QQQ','NVDA','TSLA','AAPL','META','MU','GOOGL','SPX')}
            for future in as_completed(futures):
                done.append(future.result());status('running');print('COMPLETE',done[-1],flush=True)
        status('complete');print('ALL_COMPLETE',flush=True)
    except Exception as exc:status('failed',error=str(exc));raise


if __name__=='__main__':main()
