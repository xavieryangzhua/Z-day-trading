"""Exact received/expired RT77 event accounting; no inference from net differences."""
from collections import deque
from datetime import timedelta
from threading import Lock

from paper_calendar import NY
from spx_summary import finite


def frame(data, now):
    when=data.get('when')
    if (data.get('status')!='running' or data.get('message') or when is None
            or not 0<=(now-when).total_seconds()<=10):
        return None
    sides={s:{} for s in 'CP'}
    for strike,legs in data.get('rows',[]):
        for side in 'CP':
            leg=legs.get(side,{})
            a=leg.get('aggressor') or {}
            m=a.get('motion') or {}
            entered,expired=m.get('entered',()),m.get('expired',())
            if (not m.get('epoch') or len(entered)!=3 or len(expired)!=3
                    or any(not finite(v) or v<0 for v in (*entered,*expired))
                    or any(not finite(a.get(k)) or a[k]<0 for k in ('buy','sell','unknown'))):
                continue
            # Epoch separates counter corrections, stale feeds and new subscriptions.
            key=(data.get('expiry'),strike,leg.get('con_id'),m['epoch'])
            sides[side][key]=dict(entered=tuple(entered),expired=tuple(expired),
                                 net=a['buy']-a['sell'])
    return dict(when=when,sides=sides,total=len(data.get('rows',[])))


class FlowMotion:
    def __init__(self):
        self.lock=Lock()
        self.frames=deque(maxlen=100)

    def update(self,data,now,seconds=10):
        if seconds not in (2,10,30):raise ValueError('Unsupported interval')
        current=frame(data,now)
        with self.lock:
            if current is None:
                self.frames.clear()
                return dict(reason='行情暂停、断流或过期，等待重新采集。',sides={})
            q=self.frames
            when=current['when']
            if q and (when-q[-1]['when']).total_seconds()>5:
                q.clear()
            if q and when<q[-1]['when']:
                return dict(reason='等待最新快照。',sides={})
            if not q or when>q[-1]['when']:
                q.append(current)
            while len(q)>1 and q[1]['when']<when-timedelta(seconds=35):q.popleft()
            before=next((p for p in reversed(q) if p['when']<=when-timedelta(seconds=seconds)),None)
            if before is None:
                return dict(reason=f'变化来源正在积累：需要连续 {seconds} 秒快照。',sides={})
            span=[p for p in q if p['when']>=before['when']]
            results={}
            for side in 'CP':
                keys=set.intersection(*(set(p['sides'][side]) for p in span))
                incoming=[0.,0.,0.]; outgoing=[0.,0.,0.]; delta=0.; used=0;members=[]
                for key in keys:
                    first=before['sides'][side][key];last=current['sides'][side][key]
                    inc=[b-a for a,b in zip(first['entered'],last['entered'])]
                    out=[b-a for a,b in zip(first['expired'],last['expired'])]
                    change=last['net']-first['net']
                    if min(*inc,*out)<0 or abs(change-(inc[0]-inc[1]+out[1]-out[0]))>1e-6:
                        continue
                    used+=1;delta+=change
                    members.append(key)
                    incoming=[a+b for a,b in zip(incoming,inc)]
                    outgoing=[a+b for a,b in zip(outgoing,out)]
                results[side]=dict(used=used,total=current['total'],
                                  contributors=tuple(sorted(members,key=repr)),
                                  incoming=incoming if used else None,outgoing=outgoing if used else None,
                                  new_net=incoming[0]-incoming[1] if used else None,
                                  expiry_net=outgoing[1]-outgoing[0] if used else None,
                                  delta=delta if used else None)
            return dict(reason='',sides=results,seconds=(when-before['when']).total_seconds())


class MotionTrend:
    """Keep each interval independently; switching 2/10/30s never mixes series."""
    def __init__(self):
        self.lock=Lock()
        self.points=deque(maxlen=2000)
        self.day=self.last=None
        self.interrupted=False

    def observe(self,engine,data,now):
        with self.lock:
            day=now.astimezone(NY).date()
            if day!=self.day:
                self.points.clear()
                self.day,self.last,self.interrupted=day,None,False
            while self.points and self.points[0]['when']<now-timedelta(minutes=30):
                self.points.popleft()
            results={n:FlowMotion.update(engine,data,now,n) for n in (2,10,30)}
            current=frame(data,now)
            if current is None:
                self.interrupted=True
                return results
            when=current['when']
            if self.last is not None and (when-self.last).total_seconds()<1.5:
                return results
            window=(data.get('expiry'),tuple(sorted(
                ((k,legs.get('C',{}).get('con_id'),legs.get('P',{}).get('con_id'))
                 for k,legs in data.get('rows',[])),key=repr)))
            self.points.append(dict(when=when,results=results,window=window,counters=current,
                gap=self.interrupted or (self.last is not None and (when-self.last).total_seconds()>5)))
            self.last,self.interrupted=when,False
            return results

    def view(self,now,seconds=10,minutes=15,side='C'):
        if seconds not in (2,10,30) or minutes not in (5,15,30) or side not in 'CP' or len(side)!=1:
            raise ValueError('Unsupported motion trend view')
        with self.lock:
            points=[p for p in self.points if now-timedelta(minutes=minutes)<=p['when']<=now]
        rows=[];previous=None;connected=False;segment=0
        for p in points:
            result=p['results'][seconds]
            item=result['sides'].get(side)
            if not item or not item['used']:
                connected=False
                continue
            key=(p['window'],item['contributors'])
            if p['gap'] or not connected or key!=previous:segment+=1
            quality='完整' if item['used']==item['total'] else '部分数据'
            stamp=p['when'].astimezone(NY).replace(tzinfo=None).isoformat()
            inc,out=item['incoming'],item['outgoing']
            for name,field in [('新增净量','new_net'),('旧成交移出贡献','expiry_net'),('净量变化合计','delta')]:
                rows.append(dict(time=stamp,series=name,value=item[field],segment=f'{name}-{segment}',
                    quality=quality,scope=f'{quality} · {item["used"]}/{item["total"]} 档',
                    interval=result['seconds'],new_buy=inc[0],new_sell=inc[1],
                    old_buy=out[0],old_sell=out[1],new_unknown=inc[2],old_unknown=out[2]))
            previous,connected=key,True
        return rows

    def cumulative_view(self,now,minutes=15):
        """Difference of event counters from each visible segment's baseline.

        Never sum rolling 2/10/30-second observations. Old cached points have no
        counters and cannot be reconstructed from those overlapping windows.
        """
        if minutes not in (5,15,30):raise ValueError('Unsupported history range')
        with self.lock:
            points=[p for p in self.points if now-timedelta(minutes=minutes)<=p['when']<=now]
        rows=[]
        for side,name in [('C','Call'),('P','Put')]:
            baseline=previous=None;previous_key=None;segment=0;started=None
            for p in points:
                current=p.get('counters')
                legs=current['sides'][side] if current else {}
                if not legs:
                    baseline=previous=None
                    continue
                key=(p['window'],tuple(sorted(legs,key=repr)))
                totals=tuple(sum(v['entered'][i] for v in legs.values()) for i in range(3))
                reset=(baseline is None or p['gap'] or key!=previous_key or
                       any(legs[k]['entered'][i]<previous[k]['entered'][i]
                           for k in legs for i in range(3)))
                stamp=p['when'].astimezone(NY).replace(tzinfo=None).isoformat()
                if reset:
                    baseline=totals;segment+=1;started=stamp
                inc=[v-b for v,b in zip(totals,baseline)]
                quality='完整' if len(legs)==current['total'] else '部分数据'
                rows.append(dict(time=stamp,side=name,value=inc[0]-inc[1],
                    segment=f'{side}-cumulative-{segment}',quality=quality,
                    scope=f'{quality} · {len(legs)}/{current["total"]} 档',
                    started=started,new_buy=inc[0],new_sell=inc[1],new_unknown=inc[2]))
                previous,previous_key=legs,key
        return rows
