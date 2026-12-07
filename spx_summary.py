"""Unvalidated, transparent directional rules for display only; no execution imports."""
from math import isfinite


def finite(x):
    return isinstance(x,(int,float)) and isfinite(x)


def displayed_flow(data, now):
    """Available-strike subtotals per side, with explicit membership and coverage.

    Distance is continuous in 5-point units. This user-selected weighting is a
    descriptive value, not a directional signal or a count of actual contracts.
    """
    rows=data.get('rows',[])
    result=dict(total=len(rows),spot=None,low=None,high=None,reason='',sides={})
    for side in 'CP':
        result['sides'][side]=dict(net=None,weighted=None,unknown=None,coverage=None,used=0,
                                   traded=None,traded_used=0,contributors=(),traded_contributors=())
    when=data.get('when')
    if (data.get('status')!='running' or when is None or
            not 0<=(now-when).total_seconds()<=10 or data.get('message')):
        result['reason']='等待正在更新的行情；暂停、停止或过期时不显示净量。'
        return result
    strikes=[k for k,_ in rows if finite(k)]
    if strikes:result.update(low=min(strikes),high=max(strikes))
    spot,age=data.get('spot'),data.get('spot_age')
    if finite(spot) and spot>0 and finite(age) and 0<=age<=5:
        result['spot']=spot
    else:
        result['reason']='现价缺失或超过5秒，加权值暂不可用。'
    for side in 'CP':
        buy=sell=unknown=weighted=0.
        item=result['sides'][side]
        # Native option volume deltas include all executions, independently of RT77
        # classification. Do not substitute buy+sell or fill an absent strike with 0.
        valid=[]
        traded_members=[]
        members=[]
        for strike,legs in rows:
            leg=legs.get(side,{})
            v=leg.get('flow')
            if finite(strike) and finite(v) and v>=0:
                valid.append(v)
                traded_members.append((strike,leg.get('con_id')))
        item['traded_used']=len(valid)
        item['traded_contributors']=tuple(sorted(traded_members))
        if valid:item['traded']=sum(valid)
        for strike,legs in rows:
            estimate=legs.get(side,{}).get('aggressor')
            if (not finite(strike) or not estimate or
                    any(not finite(estimate.get(k)) or estimate[k]<0 for k in ('buy','sell','unknown'))):
                continue
            item['used']+=1
            members.append((strike,legs[side].get('con_id')))
            buy+=estimate['buy'];sell+=estimate['sell'];unknown+=estimate['unknown']
            if result['spot'] is not None:
                weight=max(.1,1+.1*(strike-spot)/5)
                weighted+=(estimate['buy']-estimate['sell'])*weight
        item['contributors']=tuple(sorted(members))
        # Keep no-data distinct from a real zero; the UI labels partial subtotals.
        if item['used']:
            total=buy+sell+unknown
            item.update(net=buy-sell,unknown=unknown,
                        coverage=(buy+sell)/total if total else None,
                        weighted=weighted if result['spot'] is not None else None)
    return result


def summarize(data, now):
    r=dict(candidate=None,call_score=None,put_score=None,reasons=[],risks=[],
           win_rate=None,coverage=None,move=None,activity=None,flow=None,strikes=())
    if data.get('status')!='running':
        r['reasons'].append('行情未开启：暂停 / 停止时不提供方向建议。');return r
    when=data.get('when')
    if when is None or not 0<=(now-when).total_seconds()<=10 or data.get('message'):
        r['reasons'].append('行情连接或快照未就绪。');return r
    spot,previous=data.get('spot'),data.get('spot_previous')
    if not data.get('cash') or not finite(spot) or spot<=0:
        r['reasons'].append('等待常规时段的新鲜 SPX 现价。');return r
    if not finite(data.get('spot_age')) or not 0<=data['spot_age']<=5:
        r['reasons'].append('等待5秒内更新的指数价与新版采集器。');return r
    near=sorted(data.get('rows',[]),key=lambda row:abs(row[0]-spot))[:5]
    r['strikes']=tuple(sorted(k for k,_ in near))
    if len(near)<5:
        r['reasons'].append('现价附近不足5档，暂不评分。');return r
    counts={side:[0.,0.,0.] for side in 'CP'}
    volume=previous_volume=0.
    for _,sides in near:
        for side in 'CP':
            leg=sides.get(side,{})
            a=leg.get('aggressor')
            if not a or any(not finite(a.get(k)) or a[k]<0 for k in ('buy','sell','unknown')):
                r['reasons'].append('近现价5档的双侧买卖估算尚未完整预热。');return r
            for i,k in enumerate(('buy','sell','unknown')):counts[side][i]+=a[k]
            if not finite(leg.get('flow')) or not finite(leg.get('flow_previous')) or min(leg['flow'],leg['flow_previous'])<0:
                r['reasons'].append('等待完整的前后两个一分钟成交窗口（约2分钟）。');return r
            volume+=leg['flow'];previous_volume+=leg['flow_previous']
    coverage=[]
    for side,(buy,sell,unknown) in counts.items():
        total=buy+sell+unknown
        coverage.append((buy+sell)/total if total else 0.)
        if buy+sell<50:
            r['reasons'].append(f'{"Call" if side=="C" else "Put"} 已判成交不足50张。')
    r['coverage']=min(coverage)
    if min(coverage)<.6:r['reasons'].append('Call或Put分类覆盖率不足60%。')
    if not finite(previous) or previous<=0:
        r['reasons'].append('等待连续一分钟的指数价格历史。')
    if previous_volume<50:r['reasons'].append('前一分钟总成交不足50张，避免小基数放大量比。')
    if r['reasons']:return r
    cb,cs,_=counts['C'];pb,ps,_=counts['P']
    flow=((cb-cs)/(cb+cs)-(pb-ps)/(pb+ps))/2
    move=(spot/previous-1)*100
    activity=volume/previous_volume
    r.update(flow=flow,move=move,activity=activity)
    flow_points=40*min(abs(flow)/.4,1.)
    price_points=40*min(abs(move)/.06,1.)
    aligned=flow*move>0
    activity_points=20*max(0.,min((activity-1)/.5,1.)) if aligned else 0.
    r['call_score']=round((flow_points if flow>0 else 0)+(price_points if move>0 else 0)+(activity_points if aligned and flow>0 else 0))
    r['put_score']=round((flow_points if flow<0 else 0)+(price_points if move<0 else 0)+(activity_points if aligned and flow<0 else 0))
    r['reasons']=[f'SPX近1分钟 {move:+.3f}%；近5档总成交为前一分钟 {activity:.2f} 倍。',
                  f'买卖估算方向差 {flow:+.2f}（正值偏Call，负值偏Put）；双侧最低分类覆盖 {min(coverage):.0%}。']
    if not aligned:r['risks'].append('价格与买卖估算不一致，保持观望。')
    if abs(flow)<.15:r['risks'].append('买卖估算方向差不足0.15。')
    if abs(move)<.02:r['risks'].append('指数一分钟涨跌不足0.02%，方向不明确。')
    if activity<1.1:r['risks'].append('总成交未达到前一分钟的1.10倍。')
    if max(r['call_score'],r['put_score'])<65:r['risks'].append('领先方向的规则评分不足65分。')
    if not r['risks']:
        r['candidate']='Call' if flow>0 else 'Put'
    return r


class SignalHold:
    """Require 15 seconds of fresh consecutive snapshots; repeats cannot advance time."""
    def __init__(self):self.reset()
    def reset(self):self.key=self.since=self.last=None
    def update(self,candidate,strikes,stamp):
        if candidate is None or stamp is None:
            self.reset();return False,0
        key=(candidate,tuple(strikes))
        if self.key!=key or self.last is None or stamp-self.last>5 or stamp<self.last:
            self.key,self.since=key,stamp
        self.last=stamp
        elapsed=max(0,stamp-self.since)
        return elapsed>=15,int(elapsed)
