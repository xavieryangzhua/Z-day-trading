"""Restore independent research exits; execution protection remains separate."""
import sys,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import store

COMMON='''
普通组合当前执行与收益口径：只研究Call，标的使用自身正常时段1分钟OHLC（America/New_York，含提前收盘）。阳线C>O、阴线C<O；仅用已完成K线确认，下一根同日分钟开始入场，没有下一根则不买。普通组合每次1张，不重叠；各指标按自身公式预热。
历史回测仅按配对的卖出规则退出，不统一叠加25%止盈或25%止损。固定持有10/30分钟的方法按指定分钟结束退出；若该日不足指定分钟则当日最后一根结束退出。其他规则未触发时按各自描述超时或收盘退出。卖出规则本身定义的期权目标、止损仍生效；研究不借用Paper保护提前退出，不隔夜。
收益模型synthetic_atm_hv20_v1：入场合成平值0DTE Call，K=入场标的开盘价；前21个完整交易日20个对数收益样本标准差×sqrt(252)估算历史波动率，排除当日及未来，持仓内固定，不足预热跳过；零利率零股息，ACT/365，正常或提前收盘到期。BSM完整重定价、乘数100；净损益=(退出模型报价−入场模型报价)×100−$2往返费，净收益率除以入场报价×100。不是历史上市期权实价，不含点差滑点。
风险统计包含全部盈利、亏损、持平交易的持仓分钟收盘估值。净最大单笔浮亏按含$2变现手续费的最差损益/入场价值计算；另存不含手续费的最大单笔期权报价跌幅，后者才可用于Paper历史止损模式。净亏损可能因手续费超过100%。历史最大回撤($)按每次1张累计净损益加持仓净变现盈亏，从此前峰值的最大美元下降；不是$3000账户回撤百分比，也不代表分钟内极值。盈利单最大浮亏单列作为辅助，不能替代全样本风险。
Paper是独立执行层：每张实际成交价为基准，可选固定25%报价止损，或启动前冻结的该组合历史最大单笔报价跌幅；统一止盈由Paper参数决定。原卖出信号与Paper保护先触发先退出，报价/成交可能越过阈值。历史阈值取此前已完成、规则和来源一致的回测；不得用交易之后的结果倒推止损。0%、100%或缺失的报价浮亏不作为可执行历史止损，不静默替换参数。修改想法不自动替换已有会话规则。
'''


def main():
    folder=store.HOME/'backups'/('before-independent-exits-'+store.now().replace(':','-'))
    folder.mkdir(parents=True)
    items=store.ideas();(folder/'ideas.json').write_text(json.dumps(items,ensure_ascii=False,indent=2))
    with store.connect() as db:
        ledger=[dict(r) for r in db.execute('SELECT * FROM excluded_combinations')]
        (folder/'exclusions.json').write_text(json.dumps(ledger,ensure_ascii=False))
        db.execute('DELETE FROM excluded_combinations')
    for x in items:
        if x['implementation']['type']=='rsi11_ladder':continue
        desc=x['description'].split('\n统一执行与风险口径')[0]
        desc=desc.replace('交由统一保护或当日收盘退出','按当日收盘退出')
        desc=desc.replace('独立配置的期权止盈止损可能提前退出，不将它们混入本卖出规则的独立回测。','Paper独立配置的期权止盈止损可能提前退出，不将它们混入历史研究。')
        store.save(x['kind'],x['name'],desc+'\n'+COMMON,idea_id=x['id'])
        store.register(x['id'],x['implementation'])
    print('Independent exits restored; layered +25%/-40% unchanged; backup',folder,flush=True)

if __name__=='__main__':main()
