"""Explicit full recalculation after pruning; preserve deleted symbol/pair exclusions."""
import sys,time,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store,engine,equities


def progress(state,detail):
    p=store.HOME/'rebuild_20261030.json'
    p.write_text(json.dumps({'state':state,'detail':detail,'updated_at':store.now()},ensure_ascii=False,indent=2))
    print(state,detail,flush=True)


def main():
    # Avoid competing with the already running first calculation pass.
    prior=store.HOME/'backtest_existing_20261030.log'
    while 'EXISTING_SYMBOLS_COMPLETE' not in prior.read_text():
        if 'Traceback' in prior.read_text():raise RuntimeError('Earlier backtest failed; inspect log')
        time.sleep(3)
    progress('running','SPY complete recalculation using final rule implementation')
    with store.locked():
        items=store._read()
        for x in items:
            if x['kind']=='buy':x['realize']=False
        store._write(items)
    result=engine.run_pending()
    if result['errors']:raise RuntimeError(str(result['errors']))
    for symbol in ('QQQ','NVDA','TSLA','AAPL','META','MU','GOOGL','SPX'):
        path=equities.DATA_DIR/f'{symbol}_1min.csv'
        manifest=equities.DATA_DIR/'sources.json'
        while not path.exists() or not any(x['symbol']==symbol for x in json.loads(manifest.read_text())):
            progress('waiting_data',symbol)
            download=(store.HOME/'download_new_symbols.log').read_text()
            if 'Traceback' in download:raise RuntimeError('Download failed: '+download[-1200:])
            time.sleep(15)
        progress('running',symbol)
        equities.run_stocks((symbol,))
    progress('complete','SPY QQQ NVDA TSLA AAPL META MU GOOGL SPX')

if __name__=='__main__':
    try:main()
    except Exception as e:progress('failed',str(e));raise
