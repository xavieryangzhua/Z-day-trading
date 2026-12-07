"""Expiry policy shared by Paper and explicitly synthetic historical replay."""
from datetime import date, datetime, timedelta, time

DEFAULT = {'min_days': 0, 'max_days': 7}


def policy(settings):
    value=settings.get('option_expiry',{'min_days':0,'max_days':0})
    if (not isinstance(value,dict) or set(value)!={'min_days','max_days'} or
        any(type(value[k]) is not int for k in value) or
        not 0<=value['min_days']<=value['max_days']<=7):
        raise ValueError('到期范围须为0至7个自然日，最短天数不得大于最长天数。')
    return dict(value)


def allowed(settings, day, expiry):
    try:
        target=datetime.strptime(expiry,'%Y%m%d').date()
    except (ValueError,TypeError):return False
    p=policy(settings)
    return p['min_days']<=(target-day).days<=p['max_days']


def select_chain(chains, symbol, day, settings):
    trading_class='SPXW' if symbol=='SPX' else symbol
    choices=[(expiry,c) for c in chains if c.exchange=='SMART' and
             c.tradingClass==trading_class and c.multiplier=='100'
             for expiry in c.expirations if allowed(settings,day,expiry)]
    return min(choices,key=lambda x:x[0]) if choices else (None,None)


def model_expiry(settings, day):
    # No historical listed chains: assume an expiry on each eligible cash session.
    from replay_data import session_dates,EARLY_CLOSES,NY
    p=policy(settings)
    dates=session_dates(day+timedelta(days=p['min_days']),day+timedelta(days=p['max_days']))
    if not dates:return None
    target=date.fromisoformat(dates[0])
    return datetime.combine(target,time(13 if dates[0] in EARLY_CLOSES else 16),NY)


def render(settings, namespace):
    import streamlit as st
    current=policy(settings) if 'option_expiry' in settings else dict(DEFAULT)
    with st.expander('期权到期日',expanded=True):
        a,b=st.columns(2)
        lo=a.number_input('最短到期天数（自然日）',min_value=0,max_value=7,value=current['min_days'],step=1,key=namespace+'_expiry_min')
        hi=b.number_input('最长到期天数（自然日）',min_value=0,max_value=7,value=current['max_days'],step=1,key=namespace+'_expiry_max')
        st.caption('最短填0表示优先当日到期；没有当日到期时，选范围内最近挂牌到期日，最长默认7个自然日。无合规合约不买。不因到期日较远而隔夜持仓，仍于交易当天收盘前清仓。SPX只用PM到期SPXW，单张严格低于$400。')
        if lo>hi:st.error('最短天数不能大于最长天数。')
        return {'min_days':lo,'max_days':hi},lo>hi
