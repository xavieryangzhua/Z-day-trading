"""Explicit migration: preserve historical snapshots; re-register pricing descriptions."""
import sys, json, sqlite3, shutil, re
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store, engine
MODEL='收益模型（synthetic_atm_hv20_v1）：每笔1张合成平值当日到期Call，K等于入场标的开盘价并在持仓中固定；不假定存在该上市行权价或当日到期合约。到期为该正常交易日最后一分钟结束（包含提前收盘）。使用此前21个完整交易日收盘价的20个对数收益，样本标准差×sqrt(252)估计年化历史波动率，排除当日和未来数据，持仓内固定；不足21天跳过。该数值不是隐含波动率。按ACT/365剩余时间用BSM完整重定价；SPX为欧式，其他标的美式Call在本研究零股息、零利率假设下等价BSM。乘数100，入场报价Q0由模型计算，不固定200或400美元；到期价值为max(C−K,0)。净损益=(Q−Q0)×100−2美元往返费；净收益率=净损益/(Q0×100)，胜率=净损益严格大于0的笔数/总笔数。无点差滑点、无真实期权报价；只用于模型研究。本次只更新历史数据库，本地模拟账户仍停止且未迁移。'

def main():
    folder=store.HOME/'backups'/('before-hv20-'+store.now().replace(':','-'))
    folder.mkdir(parents=True)
    with store.locked():
        with store.connect() as src,sqlite3.connect(folder/'research.sqlite3') as dst:src.backup(dst)
        shutil.copy2(store.HOME/'ideas.json',folder/'ideas.json')
        with store.connect() as db:
            old=[dict(r) for r in db.execute('SELECT * FROM excluded_combinations')]
            (folder/'exclusions.json').write_text(json.dumps(old,ensure_ascii=False))
            db.execute('DELETE FROM excluded_combinations')
    for x in store.ideas():
        engine.validate_rule(x['kind'],x['implementation'])
        d=x['description']
        d=re.sub(r'收益模型：[^\n]+','',d)
        d=re.sub(r'研究收益沿用合成Call模型：[^\n]+','',d)
        d=re.sub(r'历史研究仍用合成Call：[^\n]+','',d)
        d=re.sub(r'历史回测沿用每张\$200[^\n]+','',d)
        d=re.sub(r'历史回测使用SPX指数分钟线和合成Call模型：[^\n]+','',d)
        d=d.replace('Q>2.50美元（相对初始2美元涨幅严格超过25%）','Q>1.25×Q0（相对入场模型报价涨幅严格超过25%）').replace('报价恰好2.50','报价恰好1.25×Q0')
        d=d.replace('Q≤1.70美元（相对初始报价跌幅达到或超过15%）','Q≤0.85×Q0（相对入场报价跌幅达到或超过15%）').replace('恰好在1.70成交','恰好在0.85×Q0成交')
        store.save(x['kind'],x['name'],d.strip()+'\n\n'+MODEL,idea_id=x['id'])
        store.register(x['id'],x['implementation'])
    print('Migrated',len(store.ideas()),'ideas; backup',folder,flush=True)

if __name__=='__main__':main()
