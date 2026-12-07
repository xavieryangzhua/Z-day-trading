"""Shared broker execution loop; the default worker accepts Paper only."""
import asyncio
import fcntl
import json
import math
import sys
import traceback
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

asyncio.set_event_loop(asyncio.new_event_loop())
from ib_insync import IB, Stock, Index, Option, LimitOrder, MarketOrder, ExecutionFilter, util
import pandas as pd
import numpy as np
import paper_store as book
from paper_logic import paper_account, quote, tick_price, prepared, winner, exit_reason, sale_trades, sale_order_settled, position_pnl

NY=ZoneInfo('America/New_York')


def error_message(exc):
    if isinstance(exc,TimeoutError):
        detail=str(exc).strip()
        return 'IBKR请求超时（TimeoutError）'+('：'+detail if detail else '，请查看最近的启动步骤并稍后重试。')
    return str(exc).strip() or type(exc).__name__


def cash_session_span(span, timezone_id):
    """Convert exchange-local IB hours BEFORE applying New York cash-session limits."""
    zone=ZoneInfo({'US/Eastern':'America/New_York','EST':'America/New_York'}.get(timezone_id,timezone_id))
    start,end=span.split('-')
    opening=datetime.strptime(start,'%Y%m%d:%H%M').replace(tzinfo=zone).astimezone(NY)
    closing=datetime.strptime(end,'%Y%m%d:%H%M').replace(tzinfo=zone).astimezone(NY)
    opening=max(opening,opening.replace(hour=9,minute=30,second=0,microsecond=0))
    closing=min(closing,closing.replace(hour=16,minute=0,second=0,microsecond=0))
    if closing<=opening:raise ValueError('无有效的纽约正常交易时段')
    return opening,closing


def underlying_spot(symbol, feed, now):
    if symbol=='SPX':
        last=feed['observation']['last']
        data_type=feed['ticker'].marketDataType
        if data_type!=1:
            raise ValueError(f'SPX缺少新鲜实时指数值：行情类型={data_type}，须为实时类型1')
        if not last:
            raise ValueError('SPX缺少新鲜实时指数值：尚未收到实时Last指数更新')
        age=(now-last[1]).total_seconds()
        if not 0<=age<=15:
            raise ValueError(f'SPX缺少新鲜实时指数值：Last年龄={age:.3f}秒，允许0–15秒；'
                             f'报价时间={last[1].isoformat()}，检查时间={now.isoformat()}')
        return last[0]
    q=quote(feed['ticker'],now)
    if q is None:raise ValueError('标的缺少新鲜实时买卖报价')
    return sum(q)/2


def entry_average(entry):
    fills=getattr(entry,'fills',[])
    quantity=sum(f.execution.shares for f in fills)
    return sum(f.execution.shares*f.execution.price for f in fills)/quantity if quantity else entry.orderStatus.avgFillPrice


def option_log(position, now):
    if position is None:return '无期权持仓'
    ticker=position['ticker'];prices=quote(ticker,now)
    name=position['contract'].localSymbol
    if prices is None:return f'期权={name} 暂无新鲜买卖报价'
    bid,ask=prices;entry=position.get('entry')
    avg=entry_average(entry) if entry and entry.filled() else None
    gain=f'{(bid/avg-1)*100:+.2f}%' if avg and avg>0 else '等待买入成交'
    bought=entry.filled() if entry else 0
    sold=sum(t.filled() for t in sale_trades(position) if t)
    remaining=bought-sold
    profit=f'${(bid-avg)*100*remaining:+.2f}' if avg and remaining else '等待成交或已平仓'
    return f'期权={name} 买一=${bid:.2f} 卖一=${ask:.2f}/单位 每张可卖价值=${bid*100:.2f} 剩余{remaining:g}张 浮动盈亏={profit} 相对买入涨跌={gain}（未扣手续费） 报价时间={ticker.time.isoformat()}'


class Worker:
    # Paper remains the default. Live subclasses inject a separate ledger and
    # broker identity; no process-wide module or database path is switched.
    book = book
    environment_label = 'Paper'

    def connect_broker(self):
        self.ib.connect('127.0.0.1',4002,clientId=207,readonly=False,timeout=15)

    def resolve_account(self):
        return paper_account(self.ib.managedAccounts())

    def __init__(self,sid):
        self.sid=sid;self.config=self.book.session(sid)['config'];self.book.validate(self.config)
        self.ib=IB();self.active={};self.feeds={};self.last={};self.started=datetime.now(timezone.utc)
        self.date=self.started.astimezone(NY).date();self.account=None;self.blocker=None

    def log(self,message):
        self.book.event(self.sid,message)
        print(f'{datetime.now(NY).isoformat()} [{self.sid}] {message}',flush=True)

    def guard(self,contract):
        if not self.ib.isConnected():raise RuntimeError('IB Gateway 已断开；停止新增订单')
        if self.resolve_account()!=self.account:raise RuntimeError('交易账户已改变')
        if contract.secType!='OPT' or contract.right!='C' or contract.multiplier!='100':raise ValueError('仅允许标准100股Call')
        if contract.symbol not in self.config['symbols']:raise ValueError('未授权标的')
        if contract.symbol=='SPX' and contract.tradingClass!='SPXW':raise ValueError('SPX仅支持已验证的PM到期SPXW合约')
        from option_expiry import allowed
        settings=self.config.get('execution_settings',{}) if self.config.get('execution_profile')=='local_script_v1' else {}
        if not allowed(settings,self.date,contract.lastTradeDateOrContractMonth[:8]):raise ValueError('合约到期日不在授权范围内')
        feed=self.feeds.get(contract.symbol,{}) if hasattr(self,'feeds') else {}
        if feed.get('expiry') and contract.lastTradeDateOrContractMonth[:8]!=feed['expiry']:raise ValueError('合约到期日与本会话选定日期不符')
        if datetime.now(NY).date()!=self.date:raise ValueError('会话已跨日，禁止新订单')

    def place(self,contract,order):
        self.guard(contract)
        if contract.symbol=='SPX' and order.action=='BUY' and (order.orderType!='LMT' or
                not 0<Decimal(str(order.lmtPrice))*100<400):
            raise ValueError('SPX须限价买入，单张权利金严格小于400美元。')
        if order.totalQuantity!=1:raise ValueError('每次仅1张')
        if order.action=='BUY' and self.config.get('strike')=='OTM_BUDGET':
            if order.orderType!='LMT' or not 0<order.lmtPrice*100<=self.config['max_premium']+1e-8:raise ValueError('买单超过每张预算')
            if contract.strike<=underlying_spot(contract.symbol,self.feeds[contract.symbol],datetime.now(timezone.utc)):raise ValueError('合约已非价外，跳过')
        order.account=self.account;order.outsideRth=False
        return self.ib.placeOrder(contract,order)

    def busy(self,symbol):
        return any(p.contract.symbol==symbol and p.position!=0 for p in self.ib.positions()) or any(
            t.contract.symbol==symbol and not t.isDone() for t in self.ib.openTrades())

    def multiple_entries(self,symbol):
        return (symbol=='SPX' and self.config.get('execution_profile')=='local_script_v1'
                and self.config.get('allow_spx_multiple_entries',False))

    def symbol_positions(self,symbol):
        return [p for p in self.active.values() if p['symbol']==symbol]

    def active_key(self,p):
        return p['id'] if self.multiple_entries(p['symbol']) else p['symbol']

    def entry_blocked(self,symbol):
        return (not self.multiple_entries(symbol) and bool(self.symbol_positions(symbol))) or self.busy(symbol)

    def active_trade(self,symbol,trade_id):
        return next((p for p in self.symbol_positions(symbol) if p['id']==trade_id),None)

    def startup_progress(self,message):
        self.book.status(self.sid,'starting',message)
        self.log(message)

    def historical_bars(self,stock):
        # IB's historical request cancels itself at 60s. Its synchronous wrapper
        # must outlive that deadline, rather than interrupting it at the general 20s.
        previous=self.ib.RequestTimeout
        self.ib.RequestTimeout=70
        try:
            return self.ib.reqHistoricalData(stock,endDateTime='',durationStr='3 W',barSizeSetting='1 min',
                whatToShow='TRADES',useRTH=True,formatDate=2,keepUpToDate=True,timeout=60)
        except TimeoutError as exc:
            raise TimeoutError(f'{stock.symbol} 历史分钟行情请求超时（外层70秒）') from exc
        finally:self.ib.RequestTimeout=previous

    def setup(self):
        self.startup_progress(f'正在连接IB Gateway {self.environment_label}并核对账户')
        self.ib.errorEvent += self.on_error
        self.connect_broker()
        self.account=self.resolve_account()
        if self.blocker:raise RuntimeError(self.blocker)
        self.ib.reqAllOpenOrders();self.ib.reqPositions();self.ib.reqMarketDataType(1)
        if hasattr(self,'check_start_account'):self.check_start_account()
        valid={c['id']:c for c in self.book.candidates(self.config.get('execution_profile'))}
        for c in self.config['combos']:
            if c['id'] not in valid or c!=valid[c['id']]:raise ValueError('回测组合已变化，请重新配置')
        for symbol in self.config['symbols']:
            if not any(c['symbol']==symbol for c in self.config['combos']):continue
            self.startup_progress(f'{symbol} 正在核对交易时段及到期范围')
            stock=Index('SPX','CBOE','USD') if symbol=='SPX' else Stock(symbol,'SMART','USD',primaryExchange='ARCA' if symbol=='SPY' else 'NASDAQ')
            self.ib.qualifyContracts(stock)
            details=self.ib.reqContractDetails(stock)
            if not details:raise RuntimeError(f'{symbol} 无合约资料')
            detail=details[0]
            hours=[x for x in detail.liquidHours.split(';') if x.startswith(self.date.strftime('%Y%m%d')) and 'CLOSED' not in x]
            if not hours:
                self.log(f'{symbol} 今日非交易日');continue
            opening,closing=cash_session_span(hours[0].split(',')[-1],detail.timeZoneId)
            trading_class='SPXW' if symbol=='SPX' else symbol
            chains=self.ib.reqSecDefOptParams(symbol,'',stock.secType,stock.conId)
            from option_expiry import select_chain
            settings=self.config.get('execution_settings',{}) if self.config.get('execution_profile')=='local_script_v1' else {}
            expiry,chain=select_chain(chains,symbol,self.date,settings)
            if chain is None:
                self.log(f'{symbol} 跳过：指定到期范围内没有标准Call');continue
            self.startup_progress(f'{symbol} 正在订阅历史分钟行情（最多60秒），准备期间不下单')
            bars=self.historical_bars(stock)
            if self.blocker:raise RuntimeError(self.blocker)
            if not bars:
                self.log(f'{symbol} 跳过：60秒内未取得历史分钟行情（超时或返回空数据），不使用缺失数据交易');continue
            ticker=self.ib.reqMktData(stock)
            observation={'last':None}
            def update(t, obs=observation):
                for tick in t.ticks:
                    if tick.tickType==4 and t.marketDataType==1 and math.isfinite(tick.price) and tick.price>0:
                        obs['last']=(tick.price,tick.time)
            ticker.updateEvent += update
            self.ib.sleep(.5)
            if self.blocker:raise RuntimeError(self.blocker)
            self.feeds[symbol]={'stock':stock,'bars':bars,'ticker':ticker,'chain':chain,'expiry':expiry,'opening':opening,'closing':closing,'observation':observation}
            if self.config.get('strike')=='OTM_BUDGET':
                self.ib.sleep(1)
                self.refresh_options(symbol,self.feeds[symbol])
            self.log(f'{symbol} 分钟行情已订阅；纽约交易时段 {opening.isoformat()} 至 {closing.isoformat()}；选定到期日 {expiry}；等候当日信号')
        if not self.feeds:raise RuntimeError('没有符合到期范围的可交易标的，请查看事件记录')

    def on_error(self,reqId,code,message,contract):
        if code==10197 or 'different ip address' in message.lower():
            self.blocker='IBKR行情会话冲突：交易会话从另一IP连接。请退出手机／其他设备上的IBKR交易及行情会话，保留当前账户的 Gateway；必要时重新登录当前账户的 Gateway，再只读检查行情。'
        if code==321 and 'Read-Only' in message:
            self.blocker='Gateway 开启了 Read-Only API；请在对应账户的API设置中检查交易权限后重新启动。'
        if code in (10089,10090,354):
            self.blocker='IBKR 缺少 API 实时行情权限；请检查 Market Data Connections 及对应账户的股票/期权行情权限，完成后重新启动。'
        if code not in (2104,2106,2158,2108):self.log(f'IBKR {code}: {message}')

    def raw(self,feed):
        df=util.df(feed['bars'])
        df.index=pd.DatetimeIndex(pd.to_datetime(df.pop('date'),utc=True)).tz_convert(NY)
        if df.index.has_duplicates or not df.index.is_monotonic_increasing:raise ValueError('分钟行情重复或乱序')
        df=df[['open','high','low','close','volume']].astype(float).between_time('09:30','15:59')
        if feed['stock'].symbol=='SPX':df['volume']=np.nan
        return df

    def refresh_options(self,symbol,feed):
        try:spot=underlying_spot(symbol,feed,datetime.now(timezone.utc))
        except ValueError:return
        strikes=sorted(k for k in feed['chain'].strikes if spot<k<=spot+150)[:24]
        cache=feed.setdefault('options',{})
        for k in list(cache):
            if k not in strikes:
                self.ib.cancelMktData(cache.pop(k)['contract'])
        missing=[k for k in strikes if k not in cache]
        contracts=[Option(symbol,feed.get('expiry',self.date.strftime('%Y%m%d')),k,'C','SMART',multiplier='100',currency='USD',tradingClass=feed['chain'].tradingClass) for k in missing]
        if contracts:
            details=self.ib.run(asyncio.gather(*(self.ib.reqContractDetailsAsync(c) for c in contracts)))
            for k,ds in zip(missing,details):
                if not ds:continue
                d=ds[0];c=d.contract;c.exchange='SMART';self.guard(c)
                cache[k]={'contract':c,'ticker':self.ib.reqMktData(c),'detail':d}
        feed['options_refreshed']=datetime.now(timezone.utc)

    def budget_contract(self,symbol,feed,now):
        spot=underlying_spot(symbol,feed,now)
        available=[]
        for k,p in feed.get('options',{}).items():
            q=quote(p['ticker'],now)
            if k>spot and q and self.config['min_premium']<=q[1]*100<self.config['max_premium']:
                available.append((abs(q[1]*100-self.config['target_premium']),k,p))
        if not available:raise ValueError('没有新鲜报价且买价在$300–$400/张的价外Call，本信号跳过')
        _,_,p=min(available,key=lambda x:(x[0],x[1]));d=p['detail']
        rules=[];exchanges=d.validExchanges.split(',');ids=d.marketRuleIds.split(',')
        if 'SMART' in exchanges and len(ids)>exchanges.index('SMART'):
            rid=ids[exchanges.index('SMART')]
            if rid:rules=self.ib.reqMarketRule(int(rid)) or []
        if not rules and d.minTick<=0:raise ValueError('缺少最小价格步长')
        limit=self.rounded(dict(tick=d.minTick,rules=rules),p['ticker'].ask,True)
        if Decimal(str(limit))*100>=Decimal(str(self.config['max_premium'])):
            raise ValueError('买入限价取整后不满足单张预算严格上限，跳过。')
        return p['contract'],p['ticker'],d.minTick,rules

    def release_quote(self,contract):
        if self.config.get('strike')!='OTM_BUDGET':self.ib.cancelMktData(contract)

    def option_ticker(self,contract):
        return self.ib.reqMktData(contract)

    def maintain_market_data(self,now,desired):
        pass

    def cancel_market_data_tasks(self):
        for feed in self.feeds.values():
            task=feed.get('spx_prepare_task')
            if task is not None and not task.done():task.cancel()

    def contract(self,symbol,feed,now):
        # Synchronous IB requests pump quote callbacks. A caller's earlier clock
        # can therefore precede the newest tick; sample after those requests.
        now=datetime.now(timezone.utc)
        if self.config.get('strike')=='OTM_BUDGET':return self.budget_contract(symbol,feed,now)
        spot=underlying_spot(symbol,feed,now)
        strikes=sorted(feed['chain'].strikes,key=lambda s:(abs(s-spot),s))
        # The chain's strike set spans expiries. Qualify nearest listed contracts for today.
        for strike in strikes[:8]:
            c=Option(symbol,feed.get('expiry',self.date.strftime('%Y%m%d')),strike,'C','SMART',multiplier='100',currency='USD',tradingClass=feed['chain'].tradingClass)
            details=self.ib.reqContractDetails(c)
            if not details:continue
            d=details[0];c=d.contract;c.exchange='SMART';self.guard(c)
            ticker=self.option_ticker(c)
            deadline=datetime.now(timezone.utc)+timedelta(seconds=4)
            while datetime.now(timezone.utc)<deadline and quote(ticker,datetime.now(timezone.utc)) is None:self.ib.sleep(.1)
            q=quote(ticker,datetime.now(timezone.utc))
            if q is None:
                self.release_quote(c);raise ValueError('ATM Call缺少新鲜实时买卖报价；不换远价合约')
            rules=[]
            exchanges=d.validExchanges.split(',');ids=d.marketRuleIds.split(',')
            if 'SMART' in exchanges and len(ids)>exchanges.index('SMART'):
                rid=ids[exchanges.index('SMART')]
                if rid:rules=self.ib.reqMarketRule(int(rid)) or []
            if not rules and d.minTick<=0:raise ValueError('缺少最小价格步长')
            return c,ticker,d.minTick,rules
        raise ValueError('找不到可验证的当日ATM合约')

    @staticmethod
    def rounded(p,price,up):
        increments=[r.increment for r in p['rules'] if price>=r.lowEdge]
        return tick_price(price,increments[-1] if increments else p['tick'],up)

    def enter(self,symbol,combo,boundary,feed,manual=False):
        try:
            stop_loss_pct=self.book.effective_stop(self.config,combo)
            c,ticker,tick,rules=self.contract(symbol,feed,datetime.now(timezone.utc))
            if not manual and (datetime.now(timezone.utc)-boundary.to_pydatetime()).total_seconds()>12:
                self.release_quote(c);raise ValueError('信号超过12秒，跳过迟到入场')
            self.ib.reqAllOpenOrders()
            if self.busy(symbol):self.release_quote(c);return
            prices=quote(ticker,datetime.now(timezone.utc))
            if prices is None:raise ValueError('期权报价已过期')
            if symbol=='SPX' and (self.config['entry_type']!='LMT' or
                    Decimal(str(self.rounded(dict(tick=tick,rules=rules),prices[1]+self.config['entry_offset'],True)))*100>=400):
                raise ValueError('SPX买入限价必须满足单张权利金严格小于400美元。')
            if self.config.get('strike')=='OTM_BUDGET' and (c.strike<=underlying_spot(symbol,feed,datetime.now(timezone.utc)) or not self.config['min_premium']<=prices[1]*100<=self.config['max_premium']):raise ValueError('报价或价外条件变化，跳过')
            underlying_at_submit=underlying_spot(symbol,feed,datetime.now(timezone.utc))
            underlying_observed_at=datetime.now(timezone.utc).isoformat()
            tid=self.book.reserve(self.sid,symbol,boundary.isoformat(),combo)
            p={'id':tid,'symbol':symbol,'combo':combo,'contract':c,'ticker':ticker,'tick':tick,'rules':rules,
               'boundary':boundary,'entry':None,'tp':None,'exit':None,'created':datetime.now(timezone.utc),
               'reason':'','state':'reserved','last_exit_bar':None,'manual':manual,
               'underlying_at_submit':underlying_at_submit,'underlying_observed_at':underlying_observed_at,'stop_loss_pct':stop_loss_pct}
            self.active[symbol]=p
            ask=prices[1]
            order=MarketOrder('BUY',1) if self.config['entry_type']=='MKT' else LimitOrder('BUY',1,self.rounded(p,ask+self.config['entry_offset'],True))
            if self.config.get('strike')=='OTM_BUDGET':
                order.lmtPrice=min(order.lmtPrice,self.rounded(p,self.config['max_premium']/100,False))
            order.tif=self.config['tif'];order.orderRef=f'zday:{tid}:entry'
            # Persist intent before transmission. Any crash leaves the reservation unresolved.
            self.persist(p)
            p['entry']=self.place(c,order);p['state']='entry_pending';self.persist(p)
            self.log(f'{symbol} 触发 {combo["buy"]["name"]} / {combo["sell"]["name"]}，提交时标的={underlying_at_submit:.2f}，提交1张 {c.localSymbol}，限价${order.lmtPrice:.2f}/单位（${order.lmtPrice*100:.2f}/张），orderId={p["entry"].order.orderId}')
        except ValueError as exc:self.log(f'{symbol} 入场跳过：{exc}')

    def persist(self,p):
        now=datetime.now(timezone.utc)
        payload={'combo':p['combo'],'contract':p['contract'].localSymbol,'conId':p['contract'].conId,
                 'entry_minute':p['boundary'].isoformat(),'reason':p['reason'],'orders':[], 'manual':p.get('manual',False),
                 'underlying_at_submit':p.get('underlying_at_submit'),'underlying_observed_at':p.get('underlying_observed_at'),
                 'underlying_at_fill_report':p.get('underlying_at_fill_report'),
                 'stop_loss_pct':p.get('stop_loss_pct'),'stop_loss_mode':self.config.get('stop_loss_mode','fixed')}
        for key in ('quantity','requested_quantity','execution_settings','strategy_balance_at_entry','quantity_cap','uncapped_quantity','stop_loss_exempt','risk_updates','late_entry_fill','managed_quantity','option_price_cap','budget_otm','entry_observations'):
            if key in p:payload[key]=p[key]
        pending=p.get('risk_update_pending')
        if pending:payload['risk_update_pending']={k:v for k,v in pending.items() if k in ('command_id','risk','requested_at')}
        payload['snapshot_time']=now.isoformat()
        payload['underlying_price']=None;payload['underlying_quote_time']=None
        feed=getattr(self,'feeds',{}).get(p['symbol'])
        if feed:
            try:
                payload['underlying_price']=underlying_spot(p['symbol'],feed,now)
                stamp=feed['observation']['last'][1] if p['symbol']=='SPX' else feed['ticker'].time
                payload['underlying_quote_time']=stamp.isoformat()
            except ValueError:pass
        gross=0;fees=0;complete=True;buy=0;sold=0
        order_trades=[('entry',p['entry']),*[('tp',t) for t in p.get('tp_history',[])],('tp',p['tp']),('exit',p['exit'])]
        for role,trade in order_trades:
            if trade is None:continue
            fills=[]
            for f in trade.fills:
                e=f.execution;report=f.commissionReport
                known=bool(report.execId) and math.isfinite(report.commission) and abs(report.commission)<1e10
                complete &= known
                if known:fees+=report.commission
                amount=e.price*e.shares*100
                if e.side=='BOT':gross-=amount;buy+=amount
                else:gross+=amount;sold+=e.shares
                fills.append({'execId':e.execId,'time':e.time.isoformat(),'shares':e.shares,'price':e.price,'commission':report.commission if known else None})
            payload['orders'].append({'role':role,'id':trade.order.orderId,'permId':trade.order.permId,
                'why_held':getattr(trade.orderStatus,'whyHeld',''),
                'status_log':[{'time':v.time.isoformat(),'status':v.status,'message':v.message,'error_code':v.errorCode} for v in trade.log],
                'status':trade.orderStatus.status,'type':trade.order.orderType,'limit':trade.order.lmtPrice if trade.order.orderType=='LMT' else None,'fills':fills})
        if p['state']=='closed' and sold and buy:
            payload['gross_profit']=gross;payload['commission']=fees if complete else None
            payload['net_profit']=gross-fees if complete else None
            payload['net_return']=(gross-fees)/buy if complete else None
        market=quote(p['ticker'],now)
        bought=sum(f['shares'] for o in payload['orders'] if o['role']=='entry' for f in o['fills'])
        if sold>bought:
            self.reconciliation_required=True;p['state']='needs_review'
            payload.update(reconciliation_required=True,filled_quantity=bought,remaining_quantity=bought-sold,
                entry_price=buy/bought/100 if bought else None,gross_profit=None,net_profit=None,net_return=None,
                realized_gross=None,realized_net=None,unrealized_gross=None,total_profit_estimate=None,
                fees_confirmed=complete)
        else:payload.update(position_pnl(payload['orders'],market[0] if market else None,self.config.get('fee_estimate_per_side',1.)))
        entry=p.get('entry')
        if entry and entry.filled():
            avg=entry_average(entry)
            payload['entry_price']=avg
            payload['quote_time']=p['ticker'].time.isoformat() if p['ticker'].time else None
            payload['bid']=market[0] if market else None
            payload['ask']=market[1] if market else None
            payload['unrealized_return']=market[0]/avg-1 if market and avg>0 and payload['remaining_quantity'] else None
        self.book.save_trade(p['id'],p['state'],payload)
        if p['state']=='closed' and payload.get('net_profit') is not None:
            result=(payload['net_profit'],payload['commission'])
            if p.get('_logged_profit')!=result:
                self.log(f"{p['symbol']} 平仓结算：买入${buy:.2f}；卖出${buy+gross:.2f}；手续费${fees:.2f}；净盈亏${payload['net_profit']:+.2f}；净收益率{payload['net_return']:+.2%}；{p['reason']}")
                p['_logged_profit']=result


    def position(self,p):
        return sum(x.position for x in self.ib.positions() if x.account==self.account and x.contract.conId==p['contract'].conId)

    def confirmed_sale_remaining(self,p):
        if p.get('entry') is None:raise RuntimeError('缺少入场成交记录，不能提交卖出。')
        def settled():
            if all(sale_order_settled(t) for t in sale_trades(p) if t):
                p.pop('sale_confirmation_since',None);return True
            now=datetime.now(timezone.utc)
            since=p.setdefault('sale_confirmation_since',now)
            if (now-since).total_seconds()>15:
                self.reconciliation_required=True
                raise RuntimeError('退出单15秒内未取得券商终态及完整成交确认；禁止补发卖单，请核对持仓与挂单。')
            return False
        if not settled():return None
        self.ib.reqExecutions(ExecutionFilter(acctCode=self.account))
        self.ib.reqPositions()
        self.ib.reqAllOpenOrders()
        if not settled():return None
        remaining=p['entry'].filled()-sum(t.filled() for t in sale_trades(p) if t)
        if remaining<0 or self.position(p)!=remaining:
            raise RuntimeError('退出前最新成交与券商剩余持仓不一致，停止并核对。')
        return remaining

    def retain_finished(self,p,now):
        if not any(item is p for item in self.completed):self.completed.append(p)
        if p['state'] in ('cancelled','rejected'):p.setdefault('cancelled_at',now)

    def reconcile_late_entries(self,now):
        """Keep watching our cancelled orders: cancellation is not proof of no fill."""
        for p in list(self.completed):
            if p['state'] not in ('cancelled','rejected','closed'):continue
            bought=p['entry'].filled() if p.get('entry') else 0
            sold=sum(t.filled() for t in sale_trades(p) if t)
            remaining=bought-sold
            if remaining==0:continue
            self.reconciliation_required=True
            if p['state']=='closed' or remaining<0 or bought>p.get('requested_quantity',self.config.get('quantity',1)):
                p['state']='needs_review'
                self.persist(p)
                raise RuntimeError(f'{p["symbol"]} 已结束订单又收到改变持仓的成交，停止自动执行并核对券商仓位。')
            if self.symbol_positions(p['symbol']) and not self.multiple_entries(p['symbol']):
                p['state']='needs_review';self.persist(p)
                raise RuntimeError(f'{p["symbol"]} 撤单后收到迟到成交，但同标的已有另一笔交易；停止新增并核对实际持仓。')
            self.ib.reqPositions()
            if self.position(p)!=remaining:
                p['state']='needs_review';self.persist(p)
                raise RuntimeError(f'{p["symbol"]} 迟到成交与实际持仓尚未核对一致，需人工检查。')
            p['ticker']=self.option_ticker(p['contract'])
            p['state']='entry_pending';p['reason']='';p['last_exit_bar']=None
            p['late_entry_fill']=True
            self.active[self.active_key(p)]=p
            self.completed=[item for item in self.completed if item is not p]
            self.persist(p)
            self.log(f'{p["symbol"]} 撤单后收到迟到买入成交{remaining:g}张，已核对真实持仓，恢复本会话原退出规则；停止/清仓指令仍有效。')
            self.reconciliation_required=False

    def verify_can_stop(self,now):
        cancelled=[p['cancelled_at'] for p in self.completed if p.get('cancelled_at')]
        if cancelled and (now-max(cancelled)).total_seconds()<30:
            self.book.status(self.sid,'stopping','停止新增；等待撤单后的迟到成交核对（最多30秒观察期）')
            return False
        self.ib.reqAllOpenOrders()
        self.ib.reqExecutions(ExecutionFilter(acctCode=self.account))
        self.ib.reqPositions()
        self.reconcile_late_entries(now)
        if self.active:return False
        positions=[p for p in self.ib.positions() if p.account==self.account and p.position]
        orders=[t for t in self.ib.openTrades() if t.order.account==self.account and not t.isDone()]
        if positions or orders:
            self.reconciliation_required=True
            detail='；'.join([f'{p.contract.localSymbol} 持仓{p.position:g}' for p in positions]+
                            [f'{t.contract.localSymbol} {t.order.action}挂单{t.order.totalQuantity:g}' for t in orders])
            raise RuntimeError('停止前券商核账发现仍有持仓或挂单，不能标记已清空：'+detail)
        return True

    def request_exit(self,p,reason):
        if p['exit'] is not None:return
        tp=p['tp']
        if tp and not tp.isDone():
            if not p.get('tp_cancel_requested'):
                p['tp_cancel_requested']=True;self.ib.cancelOrder(tp.order)
            if not tp.isDone():return
        if tp and tp.filled():return
        remaining=self.confirmed_sale_remaining(p)
        if remaining is None or remaining==0:return
        if self.position(p)!=1:
            raise RuntimeError(f'{p["symbol"]} 实际持仓与本程序不一致，请核对；停止自动执行')
        q=quote(p['ticker'],datetime.now(timezone.utc))
        if self.config['exit_type']=='LMT' and q is None:return
        order=MarketOrder('SELL',1) if self.config['exit_type']=='MKT' else LimitOrder('SELL',1,self.rounded(p,max(p['tick'],q[0]-self.config['exit_offset']),False))
        order.tif='DAY';order.orderRef=f'zday:{p["id"]}:exit'
        p['reason']=reason;p['state']='exit_submitting';self.persist(p)
        p['exit']=self.place(p['contract'],order);p['state']='exit_pending';self.persist(p)
        self.log(f'{p["symbol"]} 请求卖出：{reason}')

    def manage(self,p,feed,now,desired):
        entry=p['entry']
        if entry is None:raise RuntimeError('存在未确认发送状态的订单；需要核对')
        if not entry.filled():
            if entry.orderStatus.status=='Inactive':
                p['state']='rejected';self.persist(p);return True
            if not entry.isDone() and ((now-p['created']).total_seconds()>15 or desired!='run'):
                self.ib.cancelOrder(entry.order)
            if entry.isDone():p['state']='cancelled';self.persist(p);return True
            self.persist(p);return False
        if entry.filled()!=1:raise RuntimeError('异常成交张数')
        for role in ('tp','exit'):
            t=p[role]
            if t and t.filled():
                if any(not sale_order_settled(s) for s in sale_trades(p) if s):
                    self.persist(p);return False
                if t.filled()!=1 or self.position(p)!=0:raise RuntimeError('卖出成交与持仓未一致；需核对')
                p['state']='closed';p['reason']=p['reason'] or '原生限价止盈';self.ib.sleep(.3);self.persist(p)
                # Keep references for delayed commission reports.
                self.completed.append(p)
                self.release_quote(p['contract']);self.log(f'{p["symbol"]} 已平仓');return True
        if p['state']=='entry_pending':
            p['state']='open'
            try:p['underlying_at_fill_report']=underlying_spot(p['symbol'],feed,now)
            except ValueError:p['underlying_at_fill_report']=None
            self.log(f'{p["symbol"]} 买入成交：权利金${entry_average(entry):.2f}/单位（${entry_average(entry)*100:.2f}/张）；提交时标的={p.get("underlying_at_submit")}；收到成交回报时标的={p.get("underlying_at_fill_report")}')
            stop=p.get('stop_loss_pct',self.config.get('stop_loss'))
            self.log(f"{p['symbol']} 本张止损：{f'{stop*100:.2f}%' if stop is not None else '关闭'}；模式={self.config.get('stop_loss_mode','fixed')}；历史来源={p['combo'].get('risk_source') if self.config.get('stop_loss_mode')=='historical' else '固定设置'}")
            if self.config['take_profit'] is not None and desired!='flatten' and now<feed['closing']-timedelta(minutes=1):
                if self.position(p)!=1:raise RuntimeError('买入成交与实际持仓不一致，停止并核对')
                price=self.rounded(p,entry_average(entry)*(1+self.config['take_profit']),True)
                order=LimitOrder('SELL',1,price,tif='DAY',orderRef=f'zday:{p["id"]}:tp')
                p['tp']=self.place(p['contract'],order)
                self.log(f'{p["symbol"]} 挂止盈卖单：${price:.2f}/单位，目标+{self.config["take_profit"]*100:.0f}%，orderId={p["tp"].order.orderId}')
        if p['exit'] and (p['exit'].isDone() or p['exit'].orderStatus.status=='Inactive') and not p['exit'].filled():
            raise RuntimeError(f'{p["symbol"]} 卖出订单被取消或拒绝，请核对持仓')
        if p['tp'] and (p['tp'].isDone() or p['tp'].orderStatus.status=='Inactive') and not p['tp'].filled() and not p['reason']:
            self.log(f'{p["symbol"]} 止盈单失效，按配置立即退出');p['reason']='止盈单失效'
        q=quote(p['ticker'],now)
        gain=q[0]/entry_average(entry)-1 if q else None
        reason=p['reason']
        if desired=='flatten':reason='用户平仓并停止'
        if now>=feed['closing']-timedelta(minutes=1):reason='正常时段结束前1分钟退出'
        stop=p['stop_loss_pct'] if 'stop_loss_pct' in p else self.book.effective_stop(self.config,p.get('combo',{}))
        if stop is not None and gain is not None and gain<=-stop:reason=f'软件止损：买一涨跌{gain*100:.2f}%达到-{stop*100:.2f}%（{self.config.get("stop_loss_mode","fixed")}）'
        raw=self.raw(feed);boundary=pd.Timestamp(now).tz_convert(NY).floor('min');closed=raw[raw.index<boundary]
        if len(closed) and p['last_exit_bar']!=closed.index[-1]:
            p['last_exit_bar']=closed.index[-1]
            reason=reason or exit_reason(closed,p['boundary'],p['combo']['sell']['implementation'],gain)
        if reason:
            p['reason']=reason;self.request_exit(p,reason)
        self.persist(p);return False

    def web_commands(self,now,desired):
        for cmd in self.book.claim_commands(self.sid):
            try:
                payload=cmd['payload'];symbol=payload['symbol']
                if symbol not in self.feeds:raise ValueError('该标的行情不可用')
                feed=self.feeds[symbol]
                if cmd['kind']=='buy':
                    if desired!='run':raise ValueError('会话已停止新增')
                    if (now-datetime.fromisoformat(cmd['created'])).total_seconds()>15:raise ValueError('网页买入请求已超过15秒，请重新检查后操作')
                    if not feed['opening']<now<feed['closing']-timedelta(minutes=1):raise ValueError('不在允许开仓时段')
                    self.ib.reqAllOpenOrders()
                    if self.entry_blocked(symbol):raise ValueError('已有不允许重复买入的持仓或挂单')
                    combo=next(c for c in self.config['combos'] if c['id']==payload['combo_id'] and c['symbol']==symbol)
                    boundary=pd.Timestamp(now).tz_convert(NY).floor('min')
                    if self.multiple_entries(symbol) and self.last.get(symbol)==boundary:
                        raise ValueError('本分钟已经检查或提交过该标的，每分钟最多一笔')
                    self.last[symbol]=boundary
                    previous_ids={p['id'] for p in self.active.values()}
                    self.enter(symbol,combo,boundary,feed,manual=True)
                    if not any(p['id'] not in previous_ids for p in self.symbol_positions(symbol)):
                        raise ValueError('本次未提交买单，详见运行日志')
                    message='网页买入请求已交给订单执行器，成交以IBKR回报为准'
                elif cmd['kind']=='close':
                    p=self.active_trade(symbol,payload['trade_id'])
                    if not p or p['id']!=payload['trade_id']:raise ValueError('本会话未持有该订单，未发送卖单')
                    if p['state']!='open' or p.get('exit') is not None:raise ValueError('该笔已在退出或不可平仓，未重复发送卖单')
                    intent=payload.get('intent','close')
                    if intent not in ('close','take_profit','stop_loss'):raise ValueError('未知平仓操作')
                    p['reason']={'close':'网页主动平仓','take_profit':'网页手动止盈','stop_loss':'网页手动止损'}[intent]
                    self.last[symbol]=pd.Timestamp(now).tz_convert(NY).floor('min')
                    self.request_exit(p,p['reason'])
                    message='已请求主动平仓；撤销旧止盈单确认后卖出，成交以IBKR回报为准'
                elif cmd['kind']=='set_risk':
                    if not hasattr(self,'queue_risk_update'):raise ValueError('此会话不支持修改本笔风控')
                    if (now-datetime.fromisoformat(cmd['created'])).total_seconds()>15:raise ValueError('风控修改请求已超过15秒，请检查当前持仓后重新设置')
                    p=self.active_trade(symbol,payload['trade_id'])
                    if not p or p['id']!=payload['trade_id']:raise ValueError('本会话未持有该笔交易')
                    self.queue_risk_update(p,payload['risk'],cmd['id'],now)
                    continue  # Acknowledged only after cancellation/replacement completes.
                else:raise ValueError('未知网页操作')
                self.book.finish_command(cmd['id'],'submitted',message);self.log(message)
            except Exception as exc:
                self.book.finish_command(cmd['id'],'rejected',str(exc));self.log(f'网页操作未完成：{exc}')

    def monitoring_feeds(self,now,desired):
        entries={symbol:feed for symbol,feed in self.feeds.items()
                 if desired=='run' and feed['opening']<=now<feed['closing']-timedelta(minutes=1)
                 and (not hasattr(self,'entry_window') or self.entry_window(symbol,now,feed))}
        monitored={symbol:feed for symbol,feed in self.feeds.items() if symbol in entries or self.symbol_positions(symbol)}
        return entries,monitored

    def refresh_entry_controls(self):
        pass

    def entry_control_status(self):
        return ''

    def run(self):
        self.completed=[];self.setup();self.book.status(self.sid,'running',f'{self.environment_label} 已连接；等待实时信号')
        heartbeat=0
        import time
        sizing='按冻结仓位规则' if self.config.get('execution_profile')=='local_script_v1' else '每次1张'
        self.log(f'启动：{self.environment_label}；{self.config["symbols"]}；{sizing}；选约={self.config["strike"]}；每张预算={self.config.get("max_premium")}；止盈={self.config["take_profit"]}；止损模式={self.config.get("stop_loss_mode","fixed")}；固定止损参数={self.config["stop_loss"]}')
        while True:
            self.ib.sleep(.5)
            if self.blocker:raise RuntimeError(self.blocker)
            if not self.ib.isConnected():raise RuntimeError('Gateway断开；停止自动执行，需核对现有订单')
            now=datetime.now(timezone.utc);desired=self.book.desired(self.sid)
            self.reconcile_late_entries(now)
            self.refresh_entry_controls()
            self.web_commands(now,desired)
            for key,p in list(self.active.items()):
                if self.manage(p,self.feeds[p['symbol']],now,desired):
                    self.retain_finished(p,now);del self.active[key]
                self.refresh_entry_controls()
            for p in self.completed:self.persist(p)
            now=datetime.now(timezone.utc)
            self.maintain_market_data(now,desired)
            entry_feeds,monitored=self.monitoring_feeds(now,desired)
            if self.config.get('strike')=='OTM_BUDGET' and desired=='run':
                for symbol,feed in entry_feeds.items():
                    if not self.symbol_positions(symbol) and now.second>15 and (now-feed.get('options_refreshed',self.started)).total_seconds()>30:
                        self.refresh_options(symbol,feed)
            if time.monotonic()-heartbeat>=30:
                heartbeat=time.monotonic()
                for symbol,feed in monitored.items():
                    try:spot=underlying_spot(symbol,feed,now);fresh=True
                    except ValueError:spot=None;fresh=False
                    positions=self.symbol_positions(symbol)
                    quotes=' | '.join(f'交易{p["id"]} '+option_log(p,now) for p in positions) if positions else option_log(None,now)
                    self.log(f'心跳 {symbol}={spot} 实时有效={fresh} 持仓/挂单={len(self.active)} 已结束记录（含未成交撤单）={len(self.completed)} | {quotes}')
            if (desired!='run' or all(now>=f['closing']-timedelta(minutes=1) for f in self.feeds.values())) and not self.active:
                if not self.verify_can_stop(now):continue
                self.book.status(self.sid,'stopped','已停止；本会话无持仓');self.log('已停止；本会话无持仓');self.log('本会话汇总：'+self.book.profit_text([t for t in self.book.history() if t['session_id']==self.sid]));return
            if desired=='run' and self.config.get('auto_trade',True):
                pending_entries=[]
                for symbol,feed in entry_feeds.items():
                    if (self.symbol_positions(symbol) and not self.multiple_entries(symbol)) or not feed['opening']<now<feed['closing']-timedelta(minutes=1):continue
                    if hasattr(self,'entry_window') and not self.entry_window(symbol,now,feed):continue
                    boundary=pd.Timestamp(now).tz_convert(NY).floor('min')
                    if self.last.get(symbol)==boundary:continue
                    # Do not replay signals that existed before startup or arrive too late.
                    if boundary.to_pydatetime()<self.started or (now-boundary.to_pydatetime()).total_seconds()>8:continue
                    raw=self.raw(feed)
                    if raw.empty or raw.index[-1]<boundary:continue # wait for next bar to confirm the prior close
                    today=raw[(raw.index.date==boundary.date()) & (raw.index<boundary)]
                    expected=pd.date_range(feed['opening'],boundary-pd.Timedelta(minutes=1),freq='min')
                    self.last[symbol]=boundary
                    if not today.index.equals(expected):self.log(f'{symbol} 当日分钟线缺口，本分钟跳过');continue
                    if self.busy(symbol):continue
                    day=prepared(raw,boundary);day.attrs['symbol']=symbol
                    choices=[c for c in self.config['combos'] if c['symbol']==symbol]
                    combo=self.choose_combo(day,choices) if hasattr(self,'choose_combo') else winner(day,choices)
                    if not combo:self.log(f'{symbol} {boundary.isoformat()} 完整分钟检查通过；无可执行买入信号')
                    if combo:
                        self.log(f'{symbol} 信号：{combo["buy"]["name"]} / {combo["sell"]["name"]}')
                        if self.config.get('execution_profile')=='local_script_v1':pending_entries.append((symbol,combo,boundary,feed))
                        else:self.enter(symbol,combo,boundary,feed)
                for symbol,combo,boundary,feed in sorted(pending_entries,key=lambda x:(-x[1]['mean_return'],-x[1]['win_rate'],x[1]['id'])):
                    self.enter(symbol,combo,boundary,feed)
            old_positions=sorted({p['symbol'] for p in self.active.values() if p['symbol'] not in entry_feeds})
            message='新增信号监测 '+(', '.join(entry_feeds) or '无（当前不新增）')
            message+=self.entry_control_status()
            if old_positions:message+='；旧仓继续管理 '+', '.join(old_positions)
            self.book.status(self.sid,'running' if desired=='run' else 'stopping',message+f'；本会话持仓/挂单 {len(self.active)}')


def run_session(sid, repository, worker_type, lock_path):
    repository.initialize()
    with lock_path.open('w') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            repository.status(sid,'failed','同一环境已有交易进程正在运行');return
        try:
            worker=worker_type(sid)
        except Exception as exc:
            repository.event(sid,error_message(exc));repository.status(sid,'failed',error_message(exc))
            return
        try:worker.run()
        except Exception as exc:
            if hasattr(worker,'finish_risk_update'):
                for p in worker.active.values():worker.finish_risk_update(p,'rejected','后台异常停止，临时风控未确认生效；请核对持仓和订单。')
            message=error_message(exc)
            repository.event(sid,message);repository.status(sid,'needs_review' if worker.active or getattr(worker,'reconciliation_required',False) else 'failed',message)
            traceback.print_exc()
        finally:
            worker.cancel_market_data_tasks()
            if worker.ib.isConnected():
                # Do not leave an unfilled entry active after the execution loop stops.
                for p in worker.active.values():
                    entry=p.get('entry')
                    if entry and not entry.isDone() and not entry.filled():
                        worker.ib.cancelOrder(entry.order)
                worker.ib.sleep(1)
                for p in worker.active.values():worker.persist(p)
                worker.ib.disconnect()


def main(sid):
    from paper_profile import is_profile
    from paper_profile_worker import ProfileWorker
    worker_type=ProfileWorker if is_profile(book.session(sid)['config']) else Worker
    run_session(sid,book,worker_type,book.store.HOME/'paper-worker.lock')


if __name__=='__main__':main(sys.argv[1])
