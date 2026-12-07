"""Rebuild single-contract risk reports and the independent funded RSI ladder."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store,engine,equities,layered_research
from scripts.rebuild_after_prune import progress


def main():
    progress('running','独立卖出规则与回撤统计：SPY')
    result=engine.run_pending()
    if result['errors']:raise RuntimeError(str(result['errors']))
    for symbol in ('SPX','QQQ',*equities.SYMBOLS):
        progress('running','独立卖出规则与回撤统计：'+symbol)
        equities.run_stocks((symbol,))
    progress('running','RSI分档：固定持有5/10/30分钟，27个独立账户')
    layered_research.run()
    progress('complete','9个标的普通组合回撤、RSI分档账户回测已完成')

if __name__=='__main__':
    try:main()
    except Exception as exc:
        progress('failed',str(exc));raise
