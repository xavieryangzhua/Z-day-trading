"""Historical mean-return bands; all displayed thresholds are percentage points."""
import math
from decimal import Decimal, ROUND_CEILING


def defaults():
    return dict(enabled=True,bands=[dict(lower=1. if i==0 else float(i*10),upper=float((i+1)*10),
        take_profit=float(25+i*5),stop_loss=float(20+i*5)) for i in range(10)],
        extend=True,width=10.,increment=5.)


def number(v):
    return type(v) in (int,float) and math.isfinite(v)


def validate(settings):
    if settings is None:return
    if not isinstance(settings,dict) or set(settings)!={'enabled','bands','extend','width','increment'}:raise ValueError('收益率分档配置格式无效。')
    if type(settings['enabled']) is not bool or type(settings['extend']) is not bool:raise ValueError('收益率分档开关无效。')
    if not number(settings['width']) or settings['width']<=0 or not number(settings['increment']) or settings['increment']<0:raise ValueError('延伸区间宽度须为正数，止盈止损递增值须为非负数。')
    bands=settings['bands']
    if not isinstance(bands,list) or not 1<=len(bands)<=100:raise ValueError('请填写1至100个收益率区间。')
    previous=None
    for b in bands:
        if not isinstance(b,dict) or set(b)!={'lower','upper','take_profit','stop_loss'}:raise ValueError('收益率区间字段无效。')
        if not number(b['lower']) or not number(b['upper']) or b['lower']>=b['upper']:raise ValueError('区间下限必须小于上限。')
        if previous is not None and b['lower']<previous:raise ValueError('收益率区间须按从小到大排列，不能重叠。')
        previous=b['upper']
        for k in ('take_profit','stop_loss'):
            if b[k] is not None and (not number(b[k]) or b[k]<=0):raise ValueError('分档止盈止损须为正百分比，留空表示继承总体。')


def resolve(settings,mean_return):
    if not settings or not settings.get('enabled'):return None
    if not number(mean_return):raise ValueError('组合历史平均收益率无效。')
    value=Decimal(str(mean_return))*100
    for b in settings['bands']:
        if Decimal(str(b['lower']))<value<=Decimal(str(b['upper'])):return dict(b)
    last=settings['bands'][-1]
    if settings['extend'] and value>Decimal(str(last['upper'])):
        width=Decimal(str(settings['width']));upper=Decimal(str(last['upper']))
        n=int(((value-upper)/width).to_integral_value(rounding=ROUND_CEILING))
        return dict(lower=float(upper+(n-1)*width),upper=float(upper+n*width),
            **{k:None if last[k] is None else float(Decimal(str(last[k]))+n*Decimal(str(settings['increment']))) for k in ('take_profit','stop_loss')})
    return None
