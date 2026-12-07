"""Local 0DTE zero-gamma scenario: assumed +Call OI / -Put OI, never dealer inventory."""
from math import exp, isfinite, log, pi, sqrt


def valid(value, positive=False):
    return isinstance(value,(int,float)) and isfinite(value) and (value>0 if positive else value>=0)


def profile(rows, spot, years):
    result=dict(used=0,total=len(rows),roots=[],level=None,net=None,state='不可用',reason='',low=None,high=None)
    if not valid(spot,True) or not valid(years,True) or len(rows)<2:
        result['reason']='等待新鲜指数价、有效到期时间与至少两档期权数据。'
        return result
    strikes=sorted(k for k,_ in rows if valid(k,True))
    if len(strikes)<2:
        result['reason']='行权价范围不足。'
        return result
    result.update(low=strikes[0],high=strikes[-1])
    basket=[]
    for strike,sides in rows:
        if not valid(strike,True):
            continue
        pair=[]
        for right,sign in [('C',1),('P',-1)]:
            side=sides.get(right,{})
            oi,iv=side.get('oi'),side.get('iv')
            if not valid(oi) or (oi>0 and not valid(iv,True)):
                break
            if oi>0:
                pair.append((strike,iv*sqrt(years),oi*sign))
        else:
            result['used']+=1
            basket.extend(pair)
    # Missing one side must never masquerade as a directional inventory imbalance.
    if result['used']!=len(rows):
        result['reason']=f'等待双侧 OI / 新鲜 IV：完整 {result["used"]}/{len(rows)} 档。'
        return result
    if not basket:
        result['reason']='窗口内有效 OI 为零。'
        return result

    def exposure(s):
        values=[]
        for k,width,signed_oi in basket:
            d1=log(s/k)/width+width/2
            gamma=exp(-.5*d1*d1)/(sqrt(2*pi)*s*width)
            values.append(gamma*signed_oi*100*s*s*.01/1e6)
        return sum(values),sum(abs(x) for x in values)

    net,gross=exposure(spot)
    result['net']=net
    result['state']='近中性' if abs(net)<=max(1e-10,gross*1e-6) else ('正 Gamma' if net>0 else '负 Gamma')
    low,high=strikes[0],strikes[-1]
    grid=[low+(high-low)*i/400 for i in range(401)]
    values=[exposure(s) for s in grid]
    if all(abs(n)<=max(1e-10,g*1e-6) for n,g in values):
        result['reason']='扫描区间内净 Gamma 接近零，没有唯一中性位。'
        return result
    roots=[]
    for i,((left,_),(right,_)) in enumerate(zip(values,values[1:])):
        if left==0:
            root=grid[i]
        elif left*right<0:
            a,b=grid[i],grid[i+1]
            for _ in range(35):
                m=(a+b)/2
                fm,_=exposure(m)
                if left*fm<=0:
                    b=m
                else:
                    a,left=m,fm
            root=(a+b)/2
        else:
            continue
        if not roots or abs(root-roots[-1])>.01:
            roots.append(root)
    if values[-1][0]==0 and (not roots or high-roots[-1]>.01):
        roots.append(high)
    result['roots']=roots
    if roots:
        result['level']=min(roots,key=lambda x:abs(x-spot))
        result['reason']='多个过零点，显示离现价最近者。' if len(roots)>1 else ''
    else:
        result['reason']='扫描区间内无过零点；不外推中性位。'
    return result
