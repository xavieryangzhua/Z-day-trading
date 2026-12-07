"""Explicit research migration. Preserve old snapshots, reset incomparable exclusions."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store

COMMON='''
统一执行与风险口径（本版覆盖旧描述中的不同约定）：只研究Call，标的使用自身正常时段1分钟OHLC，America/New_York，包含提前收盘；阳线C>O、阴线C<O，十字星不计。信号只使用已完成K线，下一根同日分钟开始入场，无下一根则不买。每个普通买卖组合每次1张、持仓不重叠，信号窗口不跨日，指标按各原规则预热。
普通组合在每根持仓分钟结束时，同时检查原卖出信号与期权相对入场模型报价的保护：涨幅>=25%止盈、跌幅>=25%止损，优先最早触发者；同根保护优先于原信号。特殊卖出规则若更早触发（例如15%止损）仍优先。报价由BSM完整重定价，K=入场标的O，前21个完整交易日20个对数收益样本标准差×sqrt(252)作为固定历史波动率，排除当日；不足预热跳过。零利率零股息，合成平值0DTE，乘数100，动态入场权利金；净损益=(退出模型报价−入场报价)×100−2美元，净收益率除以入场模型权利金×100。模型价穿过止损线时按该分钟收盘模型报价退出，不假定恰好成交在阈值；分钟内路径未知。正常时段最后一根结束仍未退出则平仓，不隔夜。
风险统计：每笔从入场到退出的每根分钟收盘估值都包含；按立即变现扣2美元往返费计算相对入场成本的最大浮亏。包括所有盈利、亏损和持平交易。历史最大回撤为每次1张、不复利的累计净损益加持仓浮动净损益，从此前最高值的最大美元下降；不是$3000资金账户回撤百分比。单独统计盈利交易最大浮亏、平均盈利收益率及平均亏损收益率。分钟内更深波动未知。真实Paper使用报价与实际成交，本研究不是历史期权实价。
'''


def main():
    before=store.ideas()
    folder=store.HOME/'backups'/('before-risk-ladder-'+store.now().replace(':','-'))
    folder.mkdir(parents=True)
    (folder/'ideas.json').write_text(json.dumps(before,ensure_ascii=False,indent=2))
    with store.connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS excluded_combinations(symbol TEXT,buy_id TEXT,sell_id TEXT,created TEXT,reason TEXT,evidence TEXT,PRIMARY KEY(symbol,buy_id,sell_id))')
        ledger=[dict(r) for r in db.execute('SELECT * FROM excluded_combinations')]
        (folder/'exclusions.json').write_text(json.dumps(ledger,ensure_ascii=False))
        # Global TP/SL changes every strategy; prior rejection evidence is archived,
        # not treated as evidence about the new full strategy.
        db.execute('DELETE FROM excluded_combinations')
    replace_types={'two_green','ema_pullback','trend_pullback','ema20_ten_rising_touch','adx_ten_touch','trend_vwap','fib_confluence'}
    old=[x for x in before if x['implementation']['type'] in replace_types]
    with store.locked():
        items=store._read();ids={x['id'] for x in old}
        store._write([x for x in items if x['id'] not in ids])
        with store.connect() as db:db.executemany('DELETE FROM ideas WHERE id=?',[(i,) for i in ids])
    specs=[]
    for x in old:
        r=x['implementation'].copy();kind=r['type']
        if kind=='two_green':
            specs.append(('sell','买入后最开始两根阳线', '只检查买入所在第1根及紧接第2根。若C1>O1且C2>O2，在第2根结束卖出；不要求期权已盈利。第一或第二根不是阳线则该条件本次不再检查，后续任意两根阳线不触发，交由统一保护或当日收盘退出。',{'type':'entry_two_green'}));continue
        r['distance_percent']=.0001
        intro='均线距离统一为比例，0.01%=0.0001；不再使用固定美元距离。EMA按各标的正常时段收盘价连续计算、跨日保留状态，span为5或20，adjust=False，至少对应周期根数才有效；当日信号观察根数不跨日。'
        if kind in ('ema20_ten_rising_touch','adx_ten_touch'):
            touch=r['distance']==.1;r['touch_reclaim']=touch
            name=('ADX强上涨·' if kind=='adx_ten_touch' else '')+'EMA20前10分钟上升·'+('触线收回' if touch else '回调距离<0.01%')
            text='回调根为B，要求严格在B之前的连续10次EMA20变化均>0，需要当日至少11根历史K线。B为阴线且C_B>=EMA20_B。'
            text+=('要求L_B<=EMA20_B<=H_B，允许下影线穿过EMA。' if touch else '要求abs(L_B−EMA20_B)/EMA20_B<0.0001，恰好等于不满足。')
            text+='B完整收盘确认，下一分钟开始买入。'
            if kind=='adx_ten_touch':text+='额外要求B收盘的Wilder ADX14>25，且+DI14>−DI14；TR及方向变动按连续正常分钟线计算，ADX预热不足跳过。'
        elif kind=='ema_pullback':
            name=f'EMA{r["period"]}前5根在上·回调距离<0.01%'
            text=f'对EMA{r["period"]}：B之前5根各自C>各自EMA；B为阴线、C_B>=EMA_B且abs(L_B−EMA_B)/EMA_B<0.0001。B收盘确认后下一分钟买入，不等待额外阳线。'
        elif kind=='trend_pullback':
            name=f'顺势EMA{r["period"]}回调<0.01%·突破确认'
            text=f'EMA20当前值>5根前值；回调根B之前5根均C>EMA20且C>EMA{r["period"]}。B为阴线，abs(L_B−EMA{r["period"]}_B)/EMA{r["period"]}_B<=0.0001，C_B>=两条均线。下一根确认K线T要求阳线、C_T>H_B、C_T>两条均线，EMA20_T>5根前EMA20。T收盘后再下一分钟买入。'
        elif kind=='trend_vwap':
            name='VWAP上升·回调距离≤0.01%确认'
            text='VWAP逐日累计((H+L+C)/3×volume)/累计volume；累计量0无效，SPX无量不适用。B之前5根C>各自VWAP，VWAP_B>5根前值。B阴线，C_B>=VWAP_B且abs(L_B−VWAP_B)/VWAP_B<=0.0001。下一根T为阳线且C_T>H_B、C_T>VWAP_T、VWAP_T>5根前值。T收盘后下一分钟买入。'
        else:
            name='斐波那契61.8%与EMA20重合≤0.01%回调'
            text='当日完成至少20根后，突破根A的C_A>前20根最高H且EMA20_A>5根前值。冻结F=前20根最低L、H=H_A、R=H−0.618×(H−F)。观察随后最多10根T；若L_T<F或H_T>H先取消，取消优先。首根L_T<=R且C_T>R、abs(R−EMA20_T)/EMA20_T<=0.0001且C_T>=EMA20_T确认，下一分钟买入。无确认或超时不入场，所有锚点均在信号时已知。'
        specs.append(('buy',name,intro+text,r))
    specs.append(('buy','RSI11跌破10后5分钟内首次反弹确认', 'Wilder RSI11：首11个收盘变动的正负部分分别简单平均，后续(10×旧均值+新值)/11；AL>0时RSI=100−100/(1+AG/AL)，AL=0且AG>0取100，二者0取50；跨正常交易日连续计算且预热不足跳过。只在同日第一次出现上一根RSI>=10、本根RSI<10时启动等待，跌破根不买。接下来的第1至第5根完整K线中，首根同时满足阳线、C>上一根H、RSI11>上一根RSI11时确认，下一分钟开始买入。等于前高或RSI不升不触发；5根内没有确认就取消，之后需重新出现>=10跌至<10的事件。等待不跨日，已持仓不重复买。',{'type':'rsi11_confirm'}))
    # Append new common rule to all remaining ordinary ideas and explicitly re-register.
    for x in store.ideas():
        store.save(x['kind'],x['name'],x['description']+'\n'+COMMON,idea_id=x['id'])
        store.register(x['id'],x['implementation'])
    for kind,name,text,rule in specs:
        x=store.save(kind,name,text+'\n'+COMMON);store.register(x['id'],rule)
    text='''独立分批策略，不与公共卖出方法交叉配对。每个标的独立模拟初始现金$3000。Wilder RSI11预热与普通RSI11相同。只用同日相邻已完成分钟线：RSI由>=某档降至<该档，下根开盘买1张Call；档位20、14、10、7、3，每档每轮最多1张，一根同时跨越多档则每档各产生一张，资金不足跳过且不补买。已卖出的档位本轮不重买。只有全部持仓已清空且已完成RSI>=20才重置档位，进入下一轮；每日收盘强制清空并结束该日，不跨日持仓或等待。
每张单独以自身入场模型权利金计算：每根分钟收盘上涨>=25%卖该张；下跌>=40%卖该张，其他张继续持有。收盘价超过阈值按实际模型收盘价退出，不保证恰好±阈值。每张入场付$1、退出付$1，现金不足权利金+$1不买，不借款。
模型为合成0DTE Call，BSM、零利率零股息、乘数100、当日正常/提前收盘到期。此前21个完整日20个对数收益的样本标准差×sqrt(252)作为历史波动率，持仓内固定，排除当日及未来，不足跳过。SPY/QQQ每张模型权利金上限$200，其余$400；先算平值，若平值低于预算就买较便宜的合成平值，否则求解价外合成行权价使模型价格接近且不超过预算。行权价不假定为真实上市行权价，也不伪造IV、实价或成交。
净损益=卖出模型价值−买入价值−$2，单张收益率除以该张买入价值。资金曲线为现金+全部未平仓期权分钟收盘模型价值−预计退出手续费；历史账户最大回撤=max((此前最高权益−当前权益)/此前最高权益)，同时记录美元值，包含所有盈利、亏损和持平交易的持仓过程。单张最大浮亏从该张净变现损益/入场价值计算；胜率按每张扣费后净损益>0。此处是已限定现金和可变张数的账户回测，与普通每次1张组合美元回撤口径不同。'''
    x=store.save('buy','RSI11分档买入·每张+25%/-40%',text);store.register(x['id'],{'type':'rsi11_ladder'})
    print('Migrated',len(store.ideas()),'ideas; backup',folder,flush=True)

if __name__=='__main__':main()
