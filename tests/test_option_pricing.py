from datetime import datetime,timedelta,timezone
import math
import numpy as np
import pandas as pd
import pytest
from option_pricing import (CallContract,call_price,european_call,european_greeks,
                            historical_volatility,implied_volatility)


def test_known_bsm_and_iv_roundtrip():
    assert european_call(100,100,1,.2,.05)==pytest.approx(10.450583572,abs=1e-8)
    assert implied_volatility(10.450583572,100,100,1,.05)==pytest.approx(.2,abs=1e-8)
    with pytest.raises(ValueError):implied_volatility(150,100,100,1)


def test_greeks_numerical_derivatives_and_scaling():
    s,k,t,v=7500,7500,180/(365*1440),.2
    p=european_call(s,k,t,v);g=european_greeks(s,k,t,v);h=.01
    plus=european_call(s+h,k,t,v);minus=european_call(s-h,k,t,v)
    assert g['delta']==pytest.approx((plus-minus)/(2*h),abs=1e-6)
    assert g['gamma']==pytest.approx((plus-2*p+minus)/(h*h),abs=1e-6)
    small=european_greeks(s/10,k/10,t,v)
    assert small['delta']==pytest.approx(g['delta'])
    assert small['gamma']==pytest.approx(10*g['gamma'])
    assert european_call(s/10,k/10,t,v)==pytest.approx(p/10)
    step=.01/(365*1440)
    theta=(european_call(s,k,t-step,v)-p)/.01
    assert theta==pytest.approx(g['theta_per_minute'],rel=1e-4)


def test_expiry_intrinsic_and_no_path_gamma_profit():
    now=datetime(2026,10,22,17,tzinfo=timezone.utc)
    c=CallContract('SPX',7500,now+timedelta(hours=3),'european')
    assert c.mark(7510,c.expiry,.2)['contract_value']==1000
    with pytest.raises(ValueError):c.mark(7510,c.expiry+timedelta(seconds=1),.2)
    first=c.mark(7500,now,.2)['contract_value']
    c.mark(7520,now+timedelta(minutes=1),.2)
    returned=c.mark(7500,now+timedelta(minutes=2),.2)['contract_value']
    assert returned<first
    assert c.mark(100,now,.2)['contract_value']==0


def test_american_exercise_and_convergence():
    euro=call_price(100,100,1,.2,.05,0,'european')
    assert call_price(100,100,1,.2,.05,0,'american')==euro
    a=call_price(120,100,1,.2,.02,.15,'american',steps=1000)
    b=call_price(120,100,1,.2,.02,.15,'american',steps=2000)
    assert a>=20 and a>=call_price(120,100,1,.2,.02,.15,'european')
    assert abs(a-b)<.02


def test_hv_never_uses_current_or_future_closes():
    idx=pd.date_range('2026-01-01',periods=24,freq='B')
    values=pd.Series(100*np.exp(np.sin(np.arange(24))*.02),index=idx)
    result=historical_volatility(values,idx[21])
    altered=values.copy();altered.iloc[21:]=1e9
    assert historical_volatility(altered,idx[21])==result
    assert result['through_date']==str(idx[20])
    with pytest.raises(ValueError):historical_volatility(values,idx[15])


def test_invalid_inputs_and_multiplier():
    for spot in (0,float('nan'),float('inf')):
        with pytest.raises(ValueError):european_call(spot,100,1,.2)
    with pytest.raises(ValueError):call_price(100,100,1,.2,exercise='unknown')
    now=datetime.now(timezone.utc)
    c=CallContract('SPY',700,now+timedelta(hours=1),'american')
    m=c.mark(700,now,.2)
    assert m['contract_value']==pytest.approx(m['option_quote']*100)
