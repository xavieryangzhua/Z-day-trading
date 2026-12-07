"""Replace fixed-dollar exits with new IDs; preserve historical results/exclusions."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store


def main():
    specs=[(1,.0005,'买入当根阳线涨幅大于0.05%'),(3,.001,'买入后前三根累计涨幅大于0.1%')]
    with store.locked():
        items=store._read()
        old=[x for x in items if x['kind']=='sell' and (x.get('implementation') or {}).get('type')=='entry_gain']
        if old:
            folder=store.HOME/'backups'/('before-percent-exits-'+store.now().replace(':','-'))
            folder.mkdir(parents=True)
            (folder/'ideas.json').write_text(json.dumps(items,ensure_ascii=False,indent=2))
            ids={x['id'] for x in old}
            store._write([x for x in items if x['id'] not in ids])
            with store.connect() as db:db.executemany('DELETE FROM ideas WHERE id=?',[(i,) for i in ids])
    for minutes,threshold,name in specs:
        description=f'''适用SPY、QQQ、SPX及其他个股各自的正常交易时段1分钟K线，时区America/New_York，包含提前收盘日。SPX使用指数点位，其他标的使用股价，所有涨幅都为比例，不是美元价差或期权权利金涨幅。
1. 买入所在分钟记第1根，在该分钟开始买入Call。S0为该根标的开盘价O1，必须大于0。
2. 只在买入后的第{minutes}根完整分钟线收盘检查一次；买入所在根计入。涨幅r=(C{minutes}−O1)/O1。严格要求r>{threshold}（即{threshold*100:g}%），恰好相等不触发；实现使用1e-12比例容差消除浮点误差。
3. 满足条件则回测按第{minutes}根标的收盘价退出，时间为该分钟结束。不使用盘中高低价。''' + ('当根必须为阳线C1>O1，该要求由正涨幅阈值保证。' if minutes==1 else '前三根计算首开至第三根收盘的累计涨幅，不相加每根百分比，不要求三根都为阳线，也不要求第三根为阳线；前两根不检查本条件。') + '''
4. 指定根收盘不满足则本条件当日不再检查，持有至当日最后一根收盘退出；临近收盘不足指定根数时也在当日最后一根收盘退出，不隔夜、不跨日补根。
5. 每个买卖组合回测不重叠持仓，持仓期间忽略新的买入信号；平仓后允许新的信号。只读已完成K线，无未来数据。本规则无需额外指标预热，买入策略及期权模型的预热仍执行。
6. 回测收益仍采用synthetic_atm_hv20_v1：入场合成平值Call、K=S0、乘数100、当日收盘到期；前21个完整交易日收盘的20个对数收益估算年化历史波动率（样本标准差×sqrt(252)），排除当日，持仓内固定；不足预热跳过。零利率零股息，BSM完整重定价，初始权利金随模型变化；净损益=(退出报价−入场报价)×100−2美元，净收益率=净损益/(入场报价×100)，胜率为净损益>0笔数/总笔数。非真实期权报价，不包含点差和滑点。
7. Paper/本地模拟使用已结束标的K线判定本规则；实际期权成交价由各自执行层决定，不能保证等于历史分钟收盘价。独立配置的期权止盈止损可能提前退出，不将它们混入本卖出规则的独立回测。已运行会话使用冻结规则，不自动替换持仓规则。'''
        existing=next((x for x in store.ideas() if x['name']==name and x['kind']=='sell'),None)
        x=store.save('sell',name,description,idea_id=existing['id'] if existing else None)
        store.register(x['id'],dict(type='entry_gain_pct',minutes=minutes,threshold=threshold))
        print(x['id'],name,flush=True)

if __name__=='__main__':main()
