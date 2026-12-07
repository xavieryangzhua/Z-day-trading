"""Recompute current rules, SPX first after SPY realization; never relabel old runs."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store
import engine
import equities
from scripts.rebuild_after_prune import progress


def main(label='百分比买入规则'):
    progress('running', f'{label}：SPY回测')
    result=engine.run_pending()
    if result['errors']:
        raise RuntimeError(str(result['errors']))
    for symbol in ('SPX','QQQ',*equities.SYMBOLS):
        progress('running', f'{label}：{symbol}回测')
        equities.run_stocks((symbol,))
        if symbol=='SPX' and label=='百分比买入规则':
            (store.HOME/'percent-spx-ready.json').write_text(json.dumps({'ready_at':store.now()}))
    progress('complete',f'{label}：9个标的回测完成')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--label',default='百分比买入规则')
    args=parser.parse_args()
    try:
        main(args.label)
    except Exception as exc:
        progress('failed',str(exc))
        raise
