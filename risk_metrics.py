"""Minute-close risk statistics for non-overlapping, one-contract research trades.

All marks include estimated liquidation fees. Absolute drawdown follows cumulative
net P&L, not a funded/compounded account. Losing trades are never discarded.
"""
import numpy as np


class TradeRisk:
    def __init__(self):
        self.realized=0.
        self.peak=0.
        self.drawdown=0.
        self.adverse=[]
        self.winner_adverse=[]
        self.returns=[]
        self.profits=[]
        self.trade_drawdowns=[]

    def add(self, entry_value, liquidation_values, net_profit):
        values=np.asarray(liquidation_values,dtype=float)
        if not np.isfinite(entry_value) or entry_value<=0 or not len(values) or not np.isfinite(values).all():
            raise ValueError('Positive entry value and finite liquidation path required')
        # At entry, an immediate liquidation also incurs the round-trip fee.
        pnl=np.r_[0.,values-entry_value]
        if not np.isclose(pnl[-1],net_profit,rtol=0,atol=1e-7):
            raise ValueError('Liquidation path must end at actual net profit')
        levels=self.realized+pnl
        peaks=np.maximum.accumulate(np.r_[self.peak,levels])[1:]
        self.drawdown=max(self.drawdown,float(np.max(peaks-levels)))
        self.peak=max(self.peak,float(levels.max()))
        # Each trade starts from its entry capital; thereafter use its own
        # running peak liquidation value (including round-trip fees).
        trade_values=np.r_[entry_value,values]
        trade_peaks=np.maximum.accumulate(trade_values)
        trade_drawdown=float(np.max((trade_peaks-trade_values)/trade_peaks))
        self.trade_drawdowns.append(trade_drawdown)
        adverse=max(0.,-float(pnl.min()))/entry_value
        self.adverse.append(adverse)
        if net_profit>0:self.winner_adverse.append(adverse)
        self.returns.append(net_profit/entry_value)
        self.profits.append(net_profit)
        self.realized+=net_profit
        return dict(max_adverse_return=adverse,max_trade_drawdown_return=trade_drawdown)

    def summary(self):
        wins=[r for r,p in zip(self.returns,self.profits) if p>0]
        losses=[r for r,p in zip(self.returns,self.profits) if p<0]
        return dict(max_drawdown_dollars=self.drawdown if self.returns else None,
                    max_trade_drawdown_return=max(self.trade_drawdowns) if self.trade_drawdowns else None,
                    mean_trade_drawdown_return=float(np.mean(self.trade_drawdowns)) if self.trade_drawdowns else None,
                    max_adverse_return=max(self.adverse) if self.adverse else None,
                    mean_adverse_return=float(np.mean(self.adverse)) if self.adverse else None,
                    winners_max_adverse_return=max(self.winner_adverse) if self.winner_adverse else None,
                    mean_win_return=float(np.mean(wins)) if wins else None,
                    mean_loss_return=float(np.mean(losses)) if losses else None)


def display(summary):
    fields={'历史最大单笔回撤':'max_trade_drawdown_return','平均单笔最大回撤':'mean_trade_drawdown_return',
            '最大单笔浮亏':'max_adverse_return','平均单笔浮亏':'mean_adverse_return',
            '盈利单最大浮亏':'winners_max_adverse_return','盈利单平均收益':'mean_win_return',
            '亏损单平均收益':'mean_loss_return'}
    result={label:summary.get(key)*100 if summary.get(key) is not None else None for label,key in fields.items()}
    result['累计净损益最大回撤 ($)']=summary.get('max_drawdown_dollars')
    return result
