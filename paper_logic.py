"""Pure Paper execution rules. Research returns are never used as fills."""
import math
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import numpy as np
import pandas as pd
import engine


def sale_trades(position):
    return [*position.get('tp_history',[]),position.get('tp'),position.get('exit')]


def sale_order_settled(trade):
    """Require a broker terminal status, not ib_insync's synthetic error cancellation."""
    if trade is None:return True
    if not trade.isDone():return False
    status=trade.orderStatus.status
    fills=sum(f.execution.shares for f in trade.fills)
    if fills!=trade.orderStatus.filled:return False  # Execution details can lag status.
    if status=='Filled':return fills==trade.order.totalQuantity
    if status not in ('Cancelled','ApiCancelled'):return False
    # Wrapper.error(10148) marks a live PendingCancel trade Cancelled locally.
    # Only an actual orderStatus callback has an empty message and no errorCode.
    for record in reversed(trade.log):
        if record.errorCode:return False
        if record.status==status and not record.message:return True
    return False


def position_pnl(orders, bid=None, fee_per_side=1.):
    """Value actual fills at the remaining position's bid, with explicit fee estimates."""
    bought=sold=cost=proceeds=buy_fees=sell_fees=0.;confirmed=True
    for order in orders:
        for fill in order.get('fills',[]):
            qty=fill['shares'];amount=fill['price']*qty*100
            fee=fill.get('commission')
            known=fee is not None and math.isfinite(fee) and abs(fee)<1e10
            confirmed &= known
            fee=fee if known else qty*fee_per_side
            if order['role']=='entry':bought+=qty;cost+=amount;buy_fees+=fee
            else:sold+=qty;proceeds+=amount;sell_fees+=fee
    remaining=bought-sold
    if remaining<0:raise ValueError('卖出成交超过买入张数，需核对。')
    avg=cost/bought/100 if bought else None
    realized=proceeds-cost*sold/bought if bought else 0.
    realized_net=realized-buy_fees*sold/bought-sell_fees if bought else 0.
    unrealized=(bid-avg)*100*remaining if remaining and bid is not None else (0. if not remaining else None)
    net_estimate=(realized+unrealized-buy_fees-sell_fees-remaining*fee_per_side) if unrealized is not None else None
    return dict(filled_quantity=bought,remaining_quantity=remaining,entry_price=avg,
        realized_gross=realized,realized_net=realized_net,fees_confirmed=confirmed,
        unrealized_gross=unrealized,total_profit_estimate=net_estimate)


def fresh_snapshot(value, stamp, now):
    from datetime import datetime
    if value is None or not stamp:return None
    try:
        age=(now-datetime.fromisoformat(stamp)).total_seconds()
        return value if math.isfinite(value) and value>0 and 0<=age<=15 else None
    except (ValueError,TypeError):return None


def validate_risk_update(risk):
    if not isinstance(risk,dict) or not risk or not set(risk)<= {'take_profit','stop_loss'}:
        raise ValueError('请选择本笔要修改的止盈或止损。')
    for value in risk.values():
        if value is None:continue
        if (not isinstance(value,dict) or set(value)!={'mode','value'} or
            value['mode'] not in ('percent','dollars') or type(value['value']) not in (int,float) or
            not math.isfinite(value['value']) or value['value']<=0):
            raise ValueError('止盈止损须为正数，并指定百分比或整笔净盈亏美元；关闭请明确选择。')


def paper_account(accounts):
    if len(accounts)!=1 or not accounts[0].startswith('DU'):
        raise ValueError('必须连接唯一的 IBKR DU 模拟账户；禁止实盘。')
    return accounts[0]


def tick_price(price, tick, up=True):
    if not math.isfinite(price) or price<=0 or tick<=0:raise ValueError('Invalid order price')
    p,t=Decimal(str(price)),Decimal(str(tick))
    return float((p/t).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*t)


def quote(ticker, now):
    if ticker.marketDataType!=1 or ticker.time is None:return None
    if not 0<=(now-ticker.time).total_seconds()<=15:return None
    if not all(math.isfinite(x) and x>0 for x in (ticker.bid,ticker.ask)):return None
    if ticker.bid>ticker.ask:return None
    return ticker.bid,ticker.ask


def prepared(raw, boundary):
    bars=raw[raw.index<boundary].copy()
    if bars.empty:return bars
    # Placeholder only provides the next bar's timestamp; all signals must use closed bars.
    bars.loc[boundary]=[bars.close.iloc[-1]]*4+[0]
    dates=bars.index.date
    typical=(bars.high+bars.low+bars.close)/3
    bars['vwap']=(typical*bars.volume).groupby(dates).cumsum()/bars.volume.groupby(dates).cumsum().replace(0,np.nan)
    bars['ema20']=bars.close.ewm(span=20,adjust=False,min_periods=20).mean()
    bars['ema5']=bars.close.ewm(span=5,adjust=False,min_periods=5).mean()
    bars['sma50']=bars.close.rolling(50,min_periods=50).mean()
    engine.add_web_indicators(bars);engine.add_regime_indicators(bars)
    return bars[bars.index.date==boundary.date()]


def winner(day, combos):
    matches=[c for c in combos if bool(engine.entry_signals(day,c['buy']['implementation'])[-1])]
    return min(matches,key=lambda c:(-c['mean_return'],c['id'])) if matches else None


def exit_reason(closed, entry_minute, rule, option_return):
    bars=closed[closed.index>=entry_minute]
    if bars.empty:return None
    elapsed=int((bars.index[-1]-entry_minute).total_seconds()/60)+1
    kind=rule['type']
    if kind=='fixed' and elapsed>=rule['minutes']:return '固定持有时间'
    if kind=='entry_two_green':
        target=entry_minute+pd.Timedelta(minutes=1)
        if entry_minute in bars.index and target in bars.index and (bars.loc[[entry_minute,target],'close']>bars.loc[[entry_minute,target],'open']).all():return '买入后最开始两根阳线'
    if kind=='two_green' and len(bars)>=2 and (bars.close.iloc[-2:]>bars.open.iloc[-2:]).all():return '连续两根阳线'
    if kind=='entry_gain_pct':
        target=entry_minute+pd.Timedelta(minutes=rule['minutes']-1)
        if entry_minute in bars.index and target in bars.index:
            base=float(bars.loc[entry_minute,'open'])
            if base>0 and float(bars.loc[target,'close'])/base-1>rule['threshold']+1e-12:
                return f"第{rule['minutes']}根收盘累计上涨>{rule['threshold']*100:g}%（标的）"
    if kind=='entry_gain':
        target=entry_minute+pd.Timedelta(minutes=rule['minutes']-1)
        if target in bars.index and bars.loc[target,'close']-bars.open.iloc[0]>.25:return '指定分钟累计上涨>$0.25'
    if kind in ('option_target_10','option_bracket_10'):
        if option_return is not None and option_return>.25:return '期权上涨>25%'
        if kind=='option_bracket_10' and option_return is not None and option_return<=-.15:return '期权下跌15%'
        if elapsed>=10:return '10分钟到期退出'
    return None
