"""Replace active RSI14 ideas with explicitly specified RSI11 rules and fresh IDs."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store

COMMON = '''使用所选标的自己正常交易时段的1分钟收盘价计算Wilder RSI11；SPX使用指数行情，股票/ETF使用自己的股价。时区America/New_York，遵循正常/提前收盘日，不使用盘前盘后数据。
RSI的周期是11，不是14。Δ=C_t−C_(t−1)，G=max(Δ,0)，L=max(−Δ,0)。首11个有效价格变动分别取简单平均AG、AL，即至少12根收盘价后才有首个RSI11；之后AG=(10×AG_prev+G)/11，AL=(10×AL_prev+L)/11。AL>0时RSI=100−100/(1+AG/AL)；AL=0且AG>0取100；AG=AL=0取50。历史数据按标的连续计算、跨正常交易日保留指标状态，开盘第一根变动以前一正常交易日最后收盘为基准。不得混入其他标的，不以RSI14数值代替RSI11；预热不足或非有限值时跳过。
'''

EXECUTION = '''
只买入Call。确认后紧接的同日下一分钟开始入场；历史回测成交价为该根开盘价，实时模拟仅在最初12秒内用新鲜标的行情入场，迟到不补买。信号只用已结束K线，无当日下一根则不入场。每个买卖组合回测不重叠持仓，已有持仓忽略信号；平仓后新的合格信号允许再次入场。实时账户同一标的最多一个持仓，仓位按其独立规则计算。
配对现有公共卖出方法，不新增或修改卖出条件；回测在卖出规则指定的分钟结束检查，未退出则按规则超时或当日收盘退出，不隔夜。
历史研究仍用合成Call：初始每张$200、delta=0.5、乘数100、每分钟损耗$1、往返手续费$2、权利金最低0；净收益率=(卖出价值−200−2)/200，盈利指扣费后净损益>0。不是历史真实期权报价。实时模拟SPX/个股每张$400、SPY/QQQ每张$200，另有50%净收益止盈；当前运行账户冻结的规则不会因想法库更新而自动更换。
'''


def main():
    with store.locked():
        items=store._read()
        old=[x for x in items if x['kind']=='buy' and (x.get('implementation') or {}).get('type') in
             ('rsi14_below3','rsi14_below10','rsi_reclaim')]
        archive=store.HOME/'backups'/'rsi14-replaced-ideas.json'
        if old:
            if archive.exists():
                raise ValueError('RSI14归档已存在，拒绝覆盖；请检查重复执行。')
            archive.write_text(json.dumps(old,ensure_ascii=False,indent=2))
            ids={x['id'] for x in old}
            store._write([x for x in items if x['id'] not in ids])
            with store.connect() as db:
                db.executemany('DELETE FROM ideas WHERE id=?',[(i,) for i in ids])
    specs=[]
    for threshold in (3,7,10,14,20):
        text=(f'每根当日分钟t完整收盘后检查RSI11_t<{threshold}，严格小于；等于{threshold}不触发。'
              f'这里的{threshold}是RSI数值阈值，计算周期始终为11。'
              '不要求阳线、阴线、突破前高或反弹确认；每分钟独立检查，不仅首次下穿才触发。'
              '已有持仓时不加仓；平仓后若下一次检查仍合格，可以再买入。')
        specs.append((f'RSI11严格小于{threshold}直接买入', COMMON+text+EXECUTION,
                      {'type':'rsi11_below','threshold':threshold}))
    text=('同日相邻已结束分钟线A、B要求RSI11_A<30且RSI11_B≥30，同时B为阳线（C_B>O_B）且C_B>H_A。'
          'B收盘确认后下一分钟开始买入。仅跌到30以下不买，等于30不算A满足。'
          'B不满足确认则跳过，之后必须再次出现相邻低于30再回到30及以上的有效确认；不跨日形成A/B。')
    specs.append(('RSI11超卖后重新站上30',COMMON+text+EXECUTION,{'type':'rsi11_reclaim'}))
    for name,description,rule in specs:
        existing=next((x for x in store.ideas() if x['name']==name),None)
        item=store.save('buy',name,description,existing['id'] if existing else None)
        store.register(item['id'],rule)
        print(name,flush=True)
    # Engine changed: recompute, do not copy old hashes or inherit RSI14 exclusions.
    with store.locked():
        items=store._read()
        for x in items:
            if x['kind']=='buy':x['realize']=False
        store._write(items)


if __name__=='__main__':main()
