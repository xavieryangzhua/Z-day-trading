"""Explicit mapping for the October 30 user-approved specifications."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store
from updates.fixed_window_ideas import specs


def apply():
    rules=[{'type':'red_count','window':20,'count':15}]
    rules += [{'type':'fixed_window_drop','minutes':m,'percent':p} for m,p in [(30,.45),(30,.50),(10,.28),(10,.35),(30,.40),(30,.30),(10,.50)]]
    rules += [{'type':'five_minute_red5'},{'type':'spx_first_round_touch'}]
    for (name,description),rule in zip(specs(),rules):
        item=next(x for x in store.ideas() if x['name']==name)
        # Remove stale 'not implemented' wording when implementation is registered.
        description=description.replace('新增想法保存为realize=false，尚未实现或回测，不自动启用Paper或Live。','实现由显式规则登记；只有成功写入回测结果后才标记realize=true，不自动启用Paper或Live。')
        if rule['type']=='spx_first_round_touch':
            description=description[:description.index('卖出方法沿用已有想法体系')]+('卖出方法沿用已有公共规则。历史回测使用SPX指数分钟线和合成Call模型：初始$2/股、乘数100、delta=0.5、每分钟损耗$0.01/股、权利金最低为0、往返费$2/张；净收益率=(卖出价值-200-2)/200。SPX一指数点在该模型中对应期权报价变化$0.50/股，不是SPY价格单位。此模型不包含真实SPX期权到期系列、历史权利金、波动率、点差、实际手续费和结算效应；真实期权历史报价未取得，不能将模型收益称为实际SPX期权收益。实际SPX自动交易仍未启用。')
        if item['description']!=description:item=store.save('buy',name,description,item['id'])
        if not store.ready(item):store.register(item['id'],rule)
    # Full rerun after engine changes; never relabel old snapshots with a new hash.
    with store.locked():
        items=store._read()
        for x in items:
            if x['kind']=='buy':x['realize']=False
        store._write(items)

if __name__=='__main__':apply()
