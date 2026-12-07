from datetime import datetime,timedelta

import pytest

from paper_calendar import NY
from spx_summary import displayed_flow


NOW=datetime(2026,11,12,13,tzinfo=NY)


def snapshot():
    rows=[]
    for strike,c,p in [(7625,10,30),(7630,20,20),(7635,30,10)]:
        rows.append((strike,{'C':{'aggressor':dict(buy=c,sell=0,unknown=10)},
                             'P':{'aggressor':dict(buy=0,sell=p,unknown=20)}}))
    return dict(status='running',when=NOW,spot=7630,spot_age=0,rows=rows)


def test_all_displayed_sides_use_same_distance_weight():
    r=displayed_flow(snapshot(),NOW)
    c,p=r['sides']['C'],r['sides']['P']
    assert c['net']==60 and c['weighted']==pytest.approx(62)
    assert p['net']==-60 and p['weighted']==pytest.approx(-58)
    assert c['unknown']==30 and c['coverage']==pytest.approx(2/3)
    assert p['unknown']==60 and p['coverage']==.5
    assert (r['low'],r['high'],r['total'])==(7625,7635,3)


def test_weight_continuous_and_floored_without_flipping_sell_sign():
    d=snapshot();d['spot']=7632.5
    assert displayed_flow(d,NOW)['sides']['C']['weighted']==pytest.approx(59)
    d['rows']=[(7500,{'C':{'aggressor':dict(buy=0,sell=100,unknown=0)}})]
    assert displayed_flow(d,NOW)['sides']['C']['weighted']==pytest.approx(-10)


def test_partial_side_and_unknown_are_not_filled_as_zero():
    d=snapshot();d['rows'][1][1]['C']['aggressor']=None
    r=displayed_flow(d,NOW)
    c=r['sides']['C']
    assert c['net']==40 and c['used']==2
    assert c['weighted']==pytest.approx(42) and c['unknown']==20
    assert c['coverage']==pytest.approx(2/3)
    assert c['contributors']==((7625,None),(7635,None))
    assert r['sides']['P']['net']==-60
    d=snapshot()
    for _,sides in d['rows']:
        sides['C']['aggressor']=dict(buy=0,sell=0,unknown=10)
    c=displayed_flow(d,NOW)['sides']['C']
    assert c['net']==c['weighted']==0 and c['coverage']==0 and c['unknown']==30


@pytest.mark.parametrize('update',[
    dict(status='paused'),dict(status='stopped'),dict(when=NOW-timedelta(seconds=11)),
    dict(when=NOW+timedelta(seconds=1)),dict(message='连接未就绪'),
])
def test_stale_or_inactive_snapshot_hides_both_totals(update):
    r=displayed_flow({**snapshot(),**update},NOW)
    assert r['sides']['C']['net'] is None and r['sides']['P']['weighted'] is None


@pytest.mark.parametrize('update',[dict(spot=None),dict(spot_age=6),dict(spot=float('nan'))])
def test_raw_net_survives_stale_spot_but_weighted_does_not(update):
    c=displayed_flow({**snapshot(),**update},NOW)['sides']['C']
    assert c['net']==60 and c['weighted'] is None


def test_invalid_count_and_empty_window_stay_missing():
    for bad in [-1,float('nan'),None]:
        d=snapshot();d['rows'][0][1]['C']['aggressor']['buy']=bad
        assert displayed_flow(d,NOW)['sides']['C']['net']==50
    assert displayed_flow({**snapshot(), 'rows':[]},NOW)['sides']['C']['net'] is None


def test_total_volume_uses_native_flow_independently_of_aggressor():
    d=snapshot()
    for i,(_,sides) in enumerate(d['rows']):
        sides['C']['flow']=100+i
        sides['P']['flow']=10+i
        sides['P']['aggressor']=None
    r=displayed_flow(d,NOW)
    assert r['sides']['C']['traded']==303
    assert r['sides']['P']['traded']==33
    assert r['sides']['P']['net'] is None
    assert r['sides']['P']['traded_used']==3
    assert displayed_flow({**d,'spot_age':6},NOW)['sides']['C']['traded']==303
    for change in [dict(status='paused'),dict(message='offline'),dict(when=NOW-timedelta(seconds=11))]:
        assert displayed_flow({**d,**change},NOW)['sides']['C']['traded'] is None


@pytest.mark.parametrize('bad',[None,-1,float('nan')])
def test_total_volume_subtotal_omits_invalid_strike_and_accepts_true_zero(bad):
    d=snapshot()
    for _,sides in d['rows']:
        sides['C']['flow']=0
        sides['P']['flow']=2
    d['rows'][0][1]['P']['flow']=bad
    r=displayed_flow(d,NOW)
    assert r['sides']['C']['traded']==0
    assert r['sides']['P']['traded']==4
    assert r['sides']['P']['traded_used']==2


def test_no_available_strikes_still_means_missing_not_zero():
    d=snapshot()
    for _,sides in d['rows']:
        sides['C']['aggressor']=None
    c=displayed_flow(d,NOW)['sides']['C']
    assert c['used']==c['traded_used']==0
    assert c['net'] is c['weighted'] is c['unknown'] is c['coverage'] is c['traded'] is None
