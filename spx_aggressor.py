"""Conservative quote-side estimates from IB RTTradeVolume, not exchange aggressor flags."""
from collections import deque
from math import isfinite
from time import monotonic, time
from uuid import uuid4


class Aggressor:
    def __init__(self):
        self.quotes = {}
        self.reset()

    def reset(self):
        self.quotes.clear()
        self.events = deque()
        self.baseline = self.started = None
        self.last_time = None
        self.received = None
        self.skipped = 0
        self.epoch = uuid4().hex
        self.entered = [0., 0., 0.]
        self.expired = [0., 0., 0.]

    def quote(self, side, price, now):
        self.quotes[side] = (price, now)

    def trade(self, raw, now, wall):
        try:
            price, size, stamp, total, _, _ = raw.split(';')
            price, size, stamp, total = map(float, (price, size, stamp, total))
            stamp /= 1000
            if not all(isfinite(v) for v in (price,size,stamp,total)) or size<=0 or price<=0 or total<0:
                return
        except (ValueError,TypeError):
            return
        self.received=now
        age=wall-stamp
        if self.baseline is not None and total==self.baseline:
            return
        if self.baseline is not None and total<self.baseline and stamp<=self.last_time:
            self.skipped+=1  # late older cumulative snapshot; preserve the live window
            return
        if self.baseline is None or total<self.baseline:
            self.reset()
            self.baseline,self.started,self.last_time,self.received=total,now,stamp,now
            return
        delta=total-self.baseline
        ordered=stamp>=self.last_time
        self.baseline,self.last_time=total,max(stamp,self.last_time)
        buy=sell=0.
        bid,bid_at=self.quotes.get('bid',(float('nan'),float('-inf')))
        ask,ask_at=self.quotes.get('ask',(float('nan'),float('-inf')))
        valid=(0<=age<=3 and ordered and size<=delta and isfinite(bid) and isfinite(ask) and 0<bid<ask
               and 0<=now-bid_at<=2 and 0<=now-ask_at<=2)
        # Exact touch only: outside-spread prints may reflect stale/misaligned quotes.
        if valid and abs(price-ask)<1e-7:
            buy=size
        elif valid and abs(price-bid)<1e-7:
            sell=size
        self.events.append((now,buy,sell,delta-buy-sell))
        for i,value in enumerate((buy,sell,delta-buy-sell)):
            self.entered[i] += value
        self.trim(now)

    def status(self, now):
        if self.started is None:
            return '等待成交明细（未收到 RT77）'
        remaining=max(0,60-int(now-self.started))
        if remaining:
            return f'买卖预热：还需 {remaining} 秒'
        return '近60秒无新增 RT 成交' if not self.events else '已就绪'

    def trim(self, now):
        while self.events and self.events[0][0]<=now-60:
            event = self.events.popleft()
            for i,value in enumerate(event[1:]):
                self.expired[i] += value

    def read(self, now):
        self.trim(now)
        if self.started is None or now-self.started<60:
            return None
        buy=sum(x[1] for x in self.events)
        sell=sum(x[2] for x in self.events)
        unknown=sum(x[3] for x in self.events)
        total=buy+sell+unknown
        return dict(buy=buy,sell=sell,unknown=unknown,
                    motion=dict(epoch=self.epoch, entered=tuple(self.entered), expired=tuple(self.expired)),
                    coverage=(buy+sell)/total if total else None,
                    buy_share=buy/(buy+sell) if buy+sell else None)


def install(ib, trackers):
    """Capture quote/trade callback order before ticker updateEvent batches packets."""
    wrapper=ib.wrapper
    old_price,old_size,old_string=wrapper.priceSizeTick,wrapper.tickSize,wrapper.tickString

    def tracker(req_id):
        ticker=wrapper.reqId2Ticker.get(req_id)
        if ticker is None:
            return None,None
        item=trackers.get(ticker.contract.conId)
        if item is not None and ticker.marketDataType!=1:
            item.reset()
            return ticker,None
        return ticker,item

    def price(req_id, kind, value, size):
        old_price(req_id,kind,value,size)
        _,item=tracker(req_id)
        if item is not None and kind in (1,2):
            item.quote('bid' if kind==1 else 'ask',value,monotonic())

    def size(req_id, kind, value):
        old_size(req_id,kind,value)
        ticker,item=tracker(req_id)
        if item is not None and kind in (0,3):
            item.quote('bid' if kind==0 else 'ask',ticker.bid if kind==0 else ticker.ask,monotonic())

    def string(req_id, kind, value):
        _,item=tracker(req_id)
        if item is not None and kind==77:
            item.trade(value,monotonic(),time())
        old_string(req_id,kind,value)

    wrapper.priceSizeTick,wrapper.tickSize,wrapper.tickString=price,size,string
