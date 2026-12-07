"""Archive absolute-move entry ideas and explicitly register two percentage entries."""
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store

REMOVED_TYPES = {'red_body', 'three_bar_drop', 'three_bar_drop_2', 'red_rebound_1',
                 'green2_touch', 'large_green_pullback', 'ema20_rise_range_touch', 'ema20_angle_touch'}


def apply():
    folder = store.HOME/'backups'/datetime.now(timezone.utc).strftime('percent-entries-%Y%m%dT%H%M%SZ')
    folder.mkdir(parents=True, exist_ok=False)
    with store.locked():
        with store.connect() as src, sqlite3.connect(folder/'research.sqlite3') as dst:
            src.backup(dst)
        shutil.copy2(store.HOME/'ideas.json', folder/'ideas.json')
        paper = store.HOME/'local-sim.sqlite3'
        if paper.exists():
            with sqlite3.connect(paper) as src, sqlite3.connect(folder/'local-sim.sqlite3') as dst:
                src.backup(dst)
        items = store._read()
        removed = [x for x in items if x['kind']=='buy' and x.get('implementation',{}).get('type') in REMOVED_TYPES]
        ids = {x['id'] for x in removed}
        (folder/'removed-ideas.json').write_text(json.dumps(removed, ensure_ascii=False, indent=2))
        store._write([x for x in items if x['id'] not in ids])
        with store.connect() as db:
            db.executemany('DELETE FROM ideas WHERE id=?', [(i,) for i in ids])
    print('Archived', len(removed), 'ideas:', [x['name'] for x in removed], flush=True)
    for minutes, percent in ((1, .1), (3, .2)):
        name = '1分钟阴线实体跌幅≥0.1%' if minutes==1 else '最近3分钟累计跌幅≥0.2%'
        description = (
            '适用于所选标的自己的常规交易时段1分钟OHLC，按America/New_York时区识别交易日；'
            'SPX使用指数点位，股票/ETF使用股价，均计算无量纲百分比，不将SPY价格代入其他标的。\n'
            f'每一根新分钟线B开始前，只观察紧邻且已经完整结束的{minutes}根1分钟线。'
            '第一根记A，最后一根记Z；若只有1根则A=Z。'
            '跌幅百分比D=(A开盘价-Z收盘价)/A开盘价×100；分母必须大于0。'
            f'当D≥{percent}%时触发（包括等于，数值容差1e-10个百分点）。'
            + ('仅单根开盘到收盘的阴线实体，不是最高最低振幅或前收盘差。\n' if minutes==1 else
               '这是最近3根连续分钟线的滚动累计净跌幅，不是各根跌幅绝对值之和；中间允许阳线，无需3根全阴。每分钟滚动检查，不按固定3分钟块对齐。\n')
            + '观察窗口和B必须属于同一交易日，时间戳必须逐分钟连续，缺线或跨日不触发。'
            '信号不使用B的任何价格确认，不需要均线、成交量或额外阳线。下一根B开始买入Call；'
            '历史回测使用B开盘价；实时模拟只在B最初12秒内以新鲜标的行情入场，迟到不追补。'
            '没有当日下一根则不买入。每个买卖组合回测期间不重叠持仓，平仓后允许新的信号；'
            '实时账户每个标的最多一个持仓，跨组合冲突使用账户的明确排序和仓位规则。\n'
            '卖出仍由所选公共卖出方法决定，未满足时按该卖出方法的收盘/超时约定处理；'
            '不修改均线距离或卖出规则。历史回测沿用每张$200、delta=0.5、100乘数、每分钟损耗$1、'
            '往返费$2、权利金不低于0的合成Call模型；净收益率=(卖出价值-200-2)/200，盈利指净损益>0。'
            '实时本地模拟SPX/个股每张$400，SPY/QQQ每张$200，另有50%净收益止盈。'
            '百分比买入阈值解决标的点位尺度差异，不使固定delta模拟价格成为真实期权报价。')
        old = next((x for x in store.ideas() if x['name']==name), None)
        item = store.save('buy', name, description, old['id'] if old else None)
        store.register(item['id'], {'type':'percent_drop', 'minutes':minutes, 'percent':percent})
    with store.locked():
        items = store._read()
        for x in items:
            if x['kind']=='buy': x['realize']=False
        store._write(items)
    print('Backup:', folder, flush=True)


if __name__ == '__main__':
    apply()
