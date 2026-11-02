"""Version three entry ideas with the user's QQQ/SPX versus stock thresholds."""
import json
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store

SPECS=[
    ({'type':'fixed_window_drop','minutes':10,'percent':.28},
     {'type':'instrument_drop','window':'fixed','minutes':10,'index_percent':.28,'stock_percent':1.5},
     '固定10分钟跌幅：QQQ/SPX≥0.28%，个股≥1.50%'),
    ({'type':'fixed_window_drop','minutes':30,'percent':.5},
     {'type':'instrument_drop','window':'fixed','minutes':30,'index_percent':.5,'stock_percent':2.5},
     '固定30分钟跌幅：QQQ/SPX≥0.50%，个股≥2.50%'),
    ({'type':'percent_drop','minutes':1,'percent':.1},
     {'type':'instrument_drop','window':'single','minutes':1,'index_percent':.1,'stock_percent':.5},
     '1分钟阴线实体跌幅：QQQ/SPX≥0.10%，个股≥0.50%')]


def description(rule):
    n=rule['minutes'];index=rule['index_percent'];stock=rule['stock_percent']
    text=(
        f'适用范围：QQQ、SPX的标的价格跌幅阈值为{index:.2f}%；NVDA、TSLA、AAPL、META、MU、GOOGL为{stock:.2f}%。'
        '本条不适用于SPY，SPY不产生本条信号；未知或缺失标的报错，不默认套用个股阈值。'
        '逐标的使用自身1分钟OHLC，SPX为指数点位，QQQ及个股为自身股价，不互相代替。'
        '只用America/New_York正常交易时段09:30起的一分钟线，包含提前收盘；时间戳代表分钟开始。'
        '阳线C>O，阴线C<O，十字星C=O不算阴线；不使用盘前盘后数据，不填补缺失分钟。\n\n')
    if n==1:
        text+=(
            '每根新分钟B开始前，只检查紧邻且完整收盘的单根1分钟线A。'
            'O=A开盘价，C=A收盘价，跌幅百分数D=(O-C)/O×100，要求O>0。'
            '只比较单根阴线实体，不比较最高到最低振幅，不比较前收盘价，也不要求额外阳线确认。'
            'A与B必须同一交易日且时间戳恰好相隔1分钟，缺线、跨日或没有下一根B则不触发。\n\n')
    else:
        text+=(
            f'以当日09:30为起点，划分互不重叠的{n}分钟固定区间，左闭右开，不是最近{n}根的滚动窗口。'
            f'第一组为09:30–{("09:40" if n==10 else "10:00")}；组内必须恰有{n}根完整连续的一分钟线。'
            '只在该固定区间结束时检查一次，缺少任一根或提前收盘时不足整组的尾段均跳过。'
            'O=该组第一分钟开盘价，C=该组最后一分钟收盘价，D=(O-C)/O×100，要求O>0。'
            '这是整组首开到末收的净跌幅，不是最高到最低跌幅，不是逐根跌幅绝对值之和；中间允许阳线。'
            '组内一度达标但末收反弹后不达标，不触发；观察组和下一根入场线B必须同日。\n\n')
    text+=(
        f'触发条件：QQQ/SPX要求D≥{index:.2f}，六只个股要求D≥{stock:.2f}，均含等于；'
        '绝对差≤1e-10个百分点视为浮点相等。单位是百分比，不是美元或指数点数。'
        '仅在观察线完整收盘后确认，不使用B的任何价格确认，不另加均线、成交量或反弹条件。'
        '确认后下一根B开始买入Call；历史研究使用B开盘价。没有同日正常时段下一根则不买，不跨日补单。'
        '普通研究每个买卖组合每次1张且持仓不重叠，持仓时忽略新信号，不加仓、不排队补买；平仓后允许新信号。'
        '卖出沿用配对的公共卖出方法，未触发则按该方法超时或当日收盘退出；本次不修改卖出方法。\n\n'
        '研究收益模型为synthetic_atm_hv20_v1：合成平值当日到期Call，K=入场标的开盘价且持仓内固定；'
        '前21个完整交易日收盘价的20个对数收益样本标准差×sqrt(252)估算HV20，排除当日及未来，持仓内固定，不足预热跳过。'
        '零利率零股息、ACT/365剩余时间、BSM完整重定价、乘数100；当日正常或提前收盘到期。'
        '净盈亏=(退出模型报价−入场模型报价)×100−$2往返费，净收益率除以入场模型报价×100，净盈亏>0才算盈利。'
        '不是历史上市期权实价或实际选约，不含真实点差滑点。研究不额外叠加Paper总体止盈止损。\n\n'
        '本地回放及新Paper会话使用其各自冻结的仓位、持仓互斥、时段和止盈止损配置；'
        'Paper使用实际上市合约、实时有效报价及真实成交，不能保证在下一分钟精确开盘价成交。'
        '本次修改不启动交易，不替换已运行会话的冻结规则；新组合须重新完成对应历史研究后才可选用。')
    return text


def apply():
    items=store.ideas();changes=[]
    for old,rule,name in SPECS:
        matches=[x for x in items if x['kind']=='buy' and x.get('implementation') in (old,rule)]
        if len(matches)!=1:raise ValueError('需要唯一的原始或已迁移想法：'+name)
        item=matches[0];text=description(rule)
        if item['implementation']==rule and item['name']==name and item['description']==text and store.ready(item):continue
        changes.append((item,rule,name,text))
    if changes:
        folder=store.HOME/'backups'/('instrument-entries-'+store.now().replace(':','').replace('.',''))
        folder.mkdir(parents=True,exist_ok=False)
        (folder/'ideas-before.json').write_text(json.dumps(items,ensure_ascii=False,indent=2)+'\n')
        for item,rule,name,text in changes:
            store.save('buy',name,text,item['id'],expected_updated_at=item['updated_at'])
            store.register(item['id'],rule)
    return [x['id'] for x in store.ideas() if x.get('implementation') in [s[1] for s in SPECS]]


if __name__=='__main__':print(json.dumps(apply(),ensure_ascii=False))
