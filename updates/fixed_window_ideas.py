"""Save the ten user-confirmed ideas as explicit, unrealized specifications."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store

MARKET='标的分别为SPY、QQQ、NVDA、TSLA、AAPL、META，逐标的研究，只买Call。使用美东正常交易时段一分钟OHLC；时间戳代表分钟开始。阴线定义为close<open，十字线不算阴线。窗口不跨交易日，不使用盘前盘后数据，不填补缺失分钟；缺少任一要求的分钟则该次不触发。'
EXEC='只使用已经收盘的K线。信号确认后在下一分钟开始买入；研究成交价采用下一分钟open。只有当日正常交易时段仍有下一根K线才可执行，收盘才确认的信号跳过。同一买卖组合持仓期间忽略新信号，不加仓、不排队补买；不同标的独立。每次1张Call。沿用已有公共卖出策略，按各自规则在分钟结束卖出，未触发则当日收盘退出。'
MODEL='研究收益沿用合成Call模型：初始权利金$2/股（$200/张），delta=0.5，每持有一分钟权利金减少$0.01/股，乘数100，期权报价最低为0，往返手续费$2/张；净收益率=(卖出价值-200-2)/200。这是模型估算，不是真实历史期权成交收益。新增想法保存为realize=false，尚未实现或回测，不自动启用Paper或Live。'


def specs():
    yield '20根一分钟K线至少15根阴线', '\n\n'.join([MARKET,
        '每根一分钟K线收盘后，检查截至该根的最近20根已完成分钟线（滚动窗口，不是固定20分钟分组）。恰好20根中满足close<open的数量>=15即触发；15、16至20根均满足。每天前19根不检查。',EXEC,MODEL])
    for minutes,percent in [(30,.45),(30,.50),(10,.28),(10,.35),(30,.40),(30,.30),(10,.50)]:
        yield f'固定{minutes}分钟跌幅≥{percent:.2f}%', '\n\n'.join([MARKET,
            f'以当日09:30为起点划分互不重叠的{minutes}分钟固定时段；不是最近{minutes}根的滚动窗口。区间左闭右开，使用区间内恰好{minutes}根已完成的一分钟K线。10分钟示例为15:00–15:10（15:00至15:09的K线），下一组15:10–15:20；30分钟示例为15:00–15:30（15:00至15:29的K线）。每个完整分组仅在结束时检查一次，半日市不足完整长度的尾组跳过。',
            f'令O为该组第一根open，C为该组最后一根close，跌幅百分数D=(O-C)/O×100。当O>0且D>={percent:.2f}时触发，含等于；阈值{percent:.2f}%不是${percent:.2f}，不是组内最高到最低跌幅，也不要求组内每根均为阴线。组内途中达到后又反弹、最终不满足则不触发。',EXEC,MODEL])
    yield '连续5根完整五分钟阴线', '\n\n'.join([MARKET,
        '从09:30开始，以09:30–09:35、09:35–09:40等固定区间合成五分钟K线。每根必须包含连续5根一分钟线；open为第一分钟open，close为第五分钟close，high为五根最高high，low为五根最低low。只有完整五分钟区间结束后才判断阴阳。',
        '在每个五分钟边界检查最近5根连续、完整且同日的五分钟K线，五根均close<open时触发。阳线或十字线中断连续条件，缺失分钟使涉及该根的五根窗口无效。最早确认时间09:55，触发后09:55这一分钟开始买入，不再等待整根新五分钟K线完成。持仓互斥规则外，连续第6根、第7根仍为阴线时，每个新五分钟边界均可形成新信号。',EXEC,MODEL])
    yield 'SPX首次下探百点整数位±2点买Call', '\n\n'.join([
        '仅使用SPX指数作为信号标的，仅买SPX Call；不使用SPY或QQQ替代。整数位L为100的正整数倍，例如7600、7500、7400；区域为[L-2,L+2]，含边界。正常交易时段按美东09:30起算，每日独立重置此前最低价。',
        '遵循既有分钟开始买入约定：每根SPX一分钟线t收盘后判断，不用未来K线。要求当日至t之前至少已有1根完整分钟线，且这些线的最低low严格大于L+2；t的价格区间与[L-2,L+2]相交，即low_t<=L+2且high_t>=L-2。满足表示本日从上方首次到达该区域；此前已触及区域上沿或更低则不再触发该整数位。若整根K线跳空落在L-2以下、没有覆盖区域，则不触发。若一根K线覆盖多个此前未触达的百点位，取最高的符合条件整数位，仅生成一个信号。',
        '该分钟结束确认后，下一分钟开始买入1张当日到期、最接近平值的SPX Call，不在触碰的分钟中途追溯成交。不重叠持仓；持仓期间的首次触碰忽略，之后不补买同一个已触及的整数位。没有当日到期合约或已到交易时段结束则跳过。',
        '卖出方法沿用已有想法体系，但SPX合约的到期系列、实际交易时段、报价、手续费及结算需单独核实后实现；不得将SPY合约或其数据用于该策略。当前缺少SPX指数一分钟数据和SPX期权历史报价，因此此条realize=false，未实现、未回测、未加入自动交易。实际期权收益不能由指数分钟线直接认定。'])


def apply():
    store.initialize()
    names=[]
    for name,description in specs():
        old=next((x for x in store.ideas() if x['name']==name and x['kind']=='buy'),None)
        if old and old['description']!=description:raise ValueError(f'Existing description differs: {name}')
        if not old:store.save('buy',name,description)
        names.append(name)
    print('\n'.join(names))

if __name__=='__main__':apply()
