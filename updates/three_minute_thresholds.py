"""Replace the broad 0.2% entry with explicit instrument-specific strict thresholds."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store

NAME = '最近3分钟累计跌幅：QQQ/SPY/SPX>0.4%，个股>0.8%'
RULE = {'type': 'three_minute_drop_by_symbol', 'index_percent': .4, 'stock_percent': .8}


def apply():
    items = store.ideas()
    existing = next((x for x in items if x['name'] == NAME), None)
    old = [x for x in items if x['kind'] == 'buy' and
           x.get('implementation') == {'type': 'percent_drop', 'minutes': 3, 'percent': .2}]
    if existing:
        if not store.ready(existing) or existing['implementation'] != RULE:
            raise ValueError('同名想法已被修改，请人工核对。')
    else:
        if len(old) != 1:
            raise ValueError('需要唯一的旧3分钟0.2%想法作为替换来源。')
        description = (
            '使用所选标的自身常规交易时段的1分钟OHLC，按America/New_York识别交易日，包含提前收盘。'
            'QQQ、SPY、SPX的阈值为0.4%；个股NVDA、TSLA、AAPL、META、MU、GOOGL为0.8%。'
            '未知标的报错，不默认套用个股阈值；SPX使用指数点位，不以SPY代替。\n'
            '每根新分钟B开始前，观察紧邻的3根已完整结束的连续分钟线A、M、Z。'
            '累计跌幅D=(A开盘价-Z收盘价)/A开盘价×100，A开盘价必须大于0。'
            '仅D严格大于该标的阈值触发；等于不触发，绝对差≤1e-10个百分点视为浮点相等。'
            '按每分钟滚动窗口检查，不按固定3分钟块对齐；不是最高到最低振幅，'
            '不是三根跌幅绝对值之和，中间允许阳线，无需三根全阴。阳线C>O，阴线C<O。\n'
            'A、M、Z、B必须同一交易日且时间戳逐分钟连续，缺线、跨日或不足3根完整线不触发。'
            '不使用B的任何价格作确认；不需要其他均线、成交量或阳线确认。'
            '信号确认后在下一根B开盘买入Call；当天没有下一根则不买入，不隔夜补单。'
            '普通研究每个买卖组合每次1张且不重叠持仓，平仓后允许新信号。'
            '账户回放每标的最多一笔持仓，跨组合冲突、仓位、交易时段和止盈止损由该回放的冻结配置决定。'
            '此修改不启动交易，也不替换已存在会话的冻结规则。\n'
            '卖出沿用配对公共卖出方法，不增添新的退出条件；未触发时按各自超时或收盘约定退出。\n\n'
            + old[0]['description'].split('普通组合当前执行与收益口径：', 1)[1]
        )
        existing = store.save('buy', NAME, description)
        store.register(existing['id'], RULE)
    for item in old:
        print('Archived:', item['id'], store.archive_buy(item['id']), flush=True)
    print('New idea:', existing['id'], NAME, flush=True)
    return existing['id']


if __name__ == '__main__':
    apply()
