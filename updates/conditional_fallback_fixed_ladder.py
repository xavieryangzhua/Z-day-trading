"""Explicit migration: conditional fallback only; funded ladder fixed holding variants."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store
from updates.independent_exits import COMMON


def main():
    items=store.ideas()
    folder=store.HOME/'backups'/('before-conditional-fixed-'+store.now().replace(':','-'))
    folder.mkdir(parents=True)
    (folder/'ideas.json').write_text(json.dumps(items,ensure_ascii=False,indent=2))
    with store.connect() as db:
        ledger=[dict(r) for r in db.execute('SELECT * FROM excluded_combinations')]
        (folder/'exclusions.json').write_text(json.dumps(ledger,ensure_ascii=False))
        # Evidence from the prior exit definitions is not applied to changed rules.
        db.execute('DELETE FROM excluded_combinations')
    fallback='''
条件失败的研究兜底：先完成上述指定根检查，不在检查窗口内提前套用保护。指定条件成功优先按原条件退出；失败则从指定根收盘开始，每根分钟收盘检查合成期权报价Q/入场报价Q0−1：>=0.25止盈，<=−0.25止损；阈值含等号，使用1e-12容差。这是期权报价涨跌，不是标的涨跌，费用不计入触发比例。首次达到即退出，按该分钟实际模型报价计收益，不保证恰好±25%。不足指定根数，或条件及兜底均未触发，按当日最后一根结束退出，不隔夜。此兜底仅适用于本条件卖出方法，固定持有5/10/30分钟不叠加；Paper的止盈止损仍由其独立可调参数执行。
'''
    for x in items:
        r=x['implementation']
        if x['kind']=='sell' and r['type'] in ('entry_two_green','entry_gain_pct'):
            if r['type']=='entry_two_green':
                text='只检查买入所在第1根和紧接第2根完整分钟线；阳线C>O，十字星不是阳线。仅当两根均为阳线时，在第2根结束退出，不要求期权已经盈利。两根中任一不是阳线则条件失败，未来再出现两根阳线不触发。'
            else:
                n=r['minutes'];threshold=r['threshold']*100
                text=f'买入所在分钟为第1根，下一分钟开盘入场的具体时点由买入策略确定，S0=入场根标的O且>0。只在第{n}根完整分钟结束检查一次，r=(C{n}−S0)/S0，严格要求r>{threshold:g}%（1e-12比例容差）。成功按指定根结束退出，否则条件失败；不使用未来根重查。前三根按首开到第三根收盘累计变化，不相加每根百分比，不要求三根均为阳线。'
            text+='所有标的使用各自正常交易时段1分钟线，时区America/New_York；SPX为点位，其他为股价。条件只使用已完成分钟线，不使用分钟内高低价，无额外指标预热；买入及波动率预热仍执行。每个普通组合1张，持仓期间忽略新买入信号。'
            store.save('sell',x['name'],text+fallback+'\n'+COMMON,idea_id=x['id'])
            store.register(x['id'],{**r,'fallback_take_profit':.25,'fallback_stop_loss':.25})
        elif r['type']=='rsi11_ladder':
            text=x['description']
            start=text.index('每张单独以自身入场模型权利金计算：')
            end=text.index('每张入场付$1',start)
            text=text[:start]+'''分别测试每张固定持有5、10、30分钟，三种时长使用独立$3000账户，不共享现金。买入所在分钟为第1根，每张按自己的入场时点计数，在第N根分钟结束按当时模型报价卖出。无统一止盈止损，不因中途±25%或−40%而提前退出；当天剩余不足N根则当日最后一根结束平仓。卖出的张不影响其他张的独立时钟。\n'''+text[end:]
            text=text.replace('Wilder RSI11预热与普通RSI11相同。','Wilder RSI11按连续正常时段收盘价计算、跨日保留指标状态：首11个收盘变动的正负部分分别简单平均AG/AL，随后(10×旧均值+本根正负变动)/11；RSI=100−100/(1+AG/AL)，AL=0且AG>0取100，两者0取50，预热不足不触发。')
            store.save('buy','RSI11分档买入·固定持有5/10/30分钟',text,idea_id=x['id'])
            store.register(x['id'],r)
    print('Migrated conditional exits and fixed ladder; backup',folder,flush=True)


if __name__=='__main__':main()
