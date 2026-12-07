"""User-priced native IB brackets. No broker connection or submission here."""
import math
from decimal import Decimal

VERSION = 2


def validate_exits(payload, increments=None):
    exits=payload.get('exits')
    if exits is None:return
    if (payload.get('action')!='BUY' or not isinstance(exits,dict) or not exits or
            set(exits)-{'take_profit','stop_trigger','stop_limit'}):
        raise ValueError('附属止盈止损仅支持买入时设置。')
    if ('stop_trigger' in exits)!=('stop_limit' in exits):
        raise ValueError('止损须同时填写触发价和卖出限价。')
    for name,price in exits.items():
        if type(price) not in (int,float) or not math.isfinite(price) or price<=0:
            raise ValueError('止盈止损价格须为正数。')
        if increments is not None:
            applicable=[step for edge,step in increments if price>=edge]
            if not applicable or Decimal(str(price))%Decimal(str(applicable[-1])):
                raise ValueError('止盈止损价格不符合该合约的最小报价步长。')
    if exits.get('take_profit',math.inf)<=payload['limit']:
        raise ValueError('止盈卖出限价须高于买入限价。')
    if 'stop_trigger' in exits and not 0<exits['stop_limit']<=exits['stop_trigger']<payload['limit']:
        raise ValueError('须满足：止损卖出限价 ≤ 止损触发价 < 买入限价。')


def build_bracket(payload, command_id, next_id):
    from ib_insync import LimitOrder, StopLimitOrder
    validate_exits(payload)
    if not payload.get('exits'):raise ValueError('未设置附属单。')
    common=dict(account=payload['account'],tif='DAY',outsideRth=False,transmit=False)
    parent=LimitOrder('BUY',payload['quantity'],payload['limit'],orderId=next_id(),
                      orderRef='zhm:'+command_id,**common)
    legs=[(command_id,payload,parent)]
    exits=payload['exits']
    child_common=dict(parentId=parent.orderId,ocaGroup='zhm:'+command_id,ocaType=2,**common)
    for role in ('take_profit','stop_limit'):
        if role not in exits:continue
        cid=command_id+('~tp' if role=='take_profit' else '~sl')
        args=dict(orderId=next_id(),orderRef='zhm:'+cid,**child_common)
        if role=='take_profit':
            order=LimitOrder('SELL',payload['quantity'],exits[role],**args)
        else:
            order=StopLimitOrder('SELL',payload['quantity'],exits[role],exits['stop_trigger'],
                                 triggerMethod=4,**args)  # explicit bid/ask trigger
        child={k:v for k,v in payload.items() if k!='exits'}
        child.update(action='SELL',limit=exits[role],parent_command=command_id,role=role)
        if role=='stop_limit':child['stop_trigger']=exits['stop_trigger']
        legs.append((cid,child,order))
    legs[-1][2].transmit=True
    return legs
