"""Variable-size Paper adapter; real quotes/fills within a USD3000 strategy allocation."""
import copy
import math
import asyncio
from datetime import datetime, timedelta, timezone

import pandas as pd
from ib_insync import LimitOrder, MarketOrder, Forex, Option

import engine
import paper_store as book
import paper_profile as profile
import replay_parameters as parameters
from paper_logic import quote, exit_reason, sale_trades, sale_order_settled, validate_risk_update
from paper_worker import Worker, NY, underlying_spot
from replay_engine import rank, stop_loss_exempt


class ProfileWorker(Worker):
    def contract(self,symbol,feed,now):
        # Refresh the clock after funding/account requests before checking the underlying.
        c,ticker,tick,rules=super().contract(symbol,feed,datetime.now(timezone.utc))
        prices=quote(ticker,datetime.now(timezone.utc))
        if prices:
            p=dict(tick=tick,rules=rules)
            limit=self.rounded(p,prices[1]+self.config['entry_offset'],True)
            if profile.premium_allowed(self.config,symbol,prices[1]) and profile.premium_allowed(self.config,symbol,limit):
                c._zday_budget_otm=False
                return c,ticker,tick,rules
        self.release_quote(c)
        if symbol!='SPX':
            profile.check_premium(self.config,symbol,limit if prices else float('nan'))
            raise ValueError('平值期权报价已过期。')
        self.log('SPX 平值Call超过单张预算或有效价格条件，检查预算内价外Call。')
        return self.budgeted_spx_contract(feed)

    def budgeted_spx_contract(self,feed):
        spot=underlying_spot('SPX',feed,datetime.now(timezone.utc))
        strikes=sorted(k for k in feed['chain'].strikes if k>spot)[:24]
        contracts=[Option('SPX',self.date.strftime('%Y%m%d'),k,'C','SMART',multiplier='100',currency='USD',
                          tradingClass=feed['chain'].tradingClass) for k in strikes]
        watched=[];chosen=None
        try:
            details=self.ib.run(asyncio.gather(*(self.ib.reqContractDetailsAsync(c) for c in contracts)))
            for records in details:
                if not records:continue
                d=records[0];c=d.contract;c.exchange='SMART';self.guard(c)
                watched.append((c,self.ib.reqMktData(c),d))
            deadline=datetime.now(timezone.utc)+timedelta(seconds=4)
            while datetime.now(timezone.utc)<deadline:
                if all(quote(t,datetime.now(timezone.utc)) for _,t,_ in watched):break
                self.ib.sleep(.1)
            # Ascending strikes: nearest available out-of-the-money call that meets the budget.
            for c,ticker,d in watched:
                prices=quote(ticker,datetime.now(timezone.utc))
                if prices is None or not profile.premium_allowed(self.config,'SPX',prices[1]):continue
                rules=[];exchanges=d.validExchanges.split(',');ids=d.marketRuleIds.split(',')
                if 'SMART' in exchanges and len(ids)>exchanges.index('SMART'):
                    rid=ids[exchanges.index('SMART')]
                    if rid:rules=self.ib.reqMarketRule(int(rid)) or []
                if not rules and d.minTick<=0:continue
                limit=self.rounded(dict(tick=d.minTick,rules=rules),prices[1],True)
                if not profile.premium_allowed(self.config,'SPX',limit):continue
                # The underlying may have moved while contracts/quotes were requested.
                if c.strike<=underlying_spot('SPX',feed,datetime.now(timezone.utc)):continue
                chosen=c
                c._zday_budget_otm=True
                self.log(f'SPX 选择预算内价外Call {c.localSymbol}；卖一${prices[1]*100:.2f}/张，取整限价${limit*100:.2f}/张。')
                return c,ticker,d.minTick,rules
            cap=profile.price_caps(self.config['execution_settings'])['SPX']
            raise ValueError(f'最近24个价外行权价内，没有新鲜报价且取整买入限价严格小于${cap:g}/张的SPX Call，跳过。')
        finally:
            for c,_,_ in watched:
                if c is not chosen:self.ib.cancelMktData(c)

    def setup(self):
        if self.config.get('execution_code_hash')!=book.store.digest(profile.code_snapshot()):
            raise ValueError('Paper执行代码已改变，请重新提交今日配置。')
        self.ib.RequestTimeout=20
        super().setup()
        from replay_data import EARLY_CLOSES
        if self.date.isoformat() in EARLY_CLOSES:
            for feed in self.feeds.values():feed['closing']=min(feed['closing'],feed['closing'].replace(hour=13,minute=0,second=0,microsecond=0))
        self.check_start_account()
        self.log('同步本地script参数：独立$3000额度；权益<$2000停止新增；14:00切换SPX；真实合约/报价/佣金。')
        self.ledger()

    def check_start_account(self):
        positions=[p for p in self.ib.positions() if p.account==self.account and p.position]
        orders=[t for t in self.ib.openTrades() if t.order.account==self.account and not t.isDone()]
        if positions or orders:
            detail='；'.join([f'{p.contract.localSymbol} 持仓{p.position:g}张' for p in positions]+
                            [f'{t.contract.localSymbol} {t.order.action}挂单{t.order.totalQuantity:g}张' for t in orders])
            raise RuntimeError('Paper账户尚有持仓或挂单，未启动新策略、未接管旧仓：'+detail)

    def entry_window(self,symbol,now,feed):
        return profile.window_allows(symbol,pd.Timestamp(now).tz_convert(NY),pd.Timestamp(feed['closing']))

    def choose_combo(self,day,choices):
        matches=[c for c in choices if engine.entry_signals(day,c['buy']['implementation'])[-1]]
        return min(matches,key=rank) if matches else None

    def ledger(self):
        cash=self.config['initial_cash'];reserve=0.;market=0.;estimated=False
        for p in [*getattr(self,'completed',[]),*self.active.values()]:
            entry=profile.fill_summary(p.get('entry'));sold=0
            cash-=entry['cash']+entry['fees'];estimated |= not entry['fees_confirmed']
            for trade in sale_trades(p):
                s=profile.fill_summary(trade);cash+=s['cash']-s['fees'];sold+=s['quantity'];estimated |= not s['fees_confirmed']
            remaining=entry['quantity']-sold
            if remaining<0:raise RuntimeError('累计卖出超过买入，需核对。')
            if remaining:
                q=quote(p['ticker'],datetime.now(timezone.utc))
                if q is None:raise ValueError('已有持仓缺少新鲜买一报价，暂停新增。')
                market+=q[0]*100*remaining;reserve+=remaining*self.config['fee_estimate_per_side']
            order=p.get('entry')
            if order is None or not order.isDone():
                unfilled=max(0,p['requested_quantity']-entry['quantity'])
                reserve+=unfilled*(p['entry_limit']*100+2*self.config['fee_estimate_per_side'])
        # USD cash is an additional ceiling; margin buying power is never used for sizing.
        values=[float(v.value) for v in self.ib.accountValues() if v.account==self.account and v.currency=='USD'
                and v.tag in ('CashBalance','TotalCashBalance') and math.isfinite(float(v.value))]
        if not values:
            values=[float(v.value) for v in self.ib.accountSummary(self.account) if v.currency=='USD' and v.tag in ('TotalCashValue','CashBalance','TotalCashBalance') and math.isfinite(float(v.value))]
        if self.config.get('funding_mode','usd_cash')=='account_funds':
            values=[self.account_funds_usd()]
        if not values:raise ValueError('无法确认Paper账户可用美元现金，暂停新增。')
        return dict(cash=cash,available_cash=max(0.,min(cash-reserve,min(values)-reserve)),
                    equity=cash+market,fees_estimated=estimated,reserved=reserve)

    def account_funds_usd(self):
        rows=[v for v in self.ib.accountSummary(self.account) if v.tag=='AvailableFunds' and len(v.currency)==3 and math.isfinite(float(v.value))]
        if not rows:raise ValueError('无法读取Paper账户可用资金。')
        row=rows[0];funds=float(row.value)
        if row.currency=='USD':return funds
        if row.currency!='EUR':raise ValueError('当前账户资金换算仅核验USD/EUR，请核对账户币种。')
        if not hasattr(self,'funding_quote'):
            c=Forex('EURUSD');self.ib.qualifyContracts(c)
            self.funding_quote=self.ib.reqMktData(c)
            deadline=datetime.now(timezone.utc)+timedelta(seconds=4)
            while quote(self.funding_quote,datetime.now(timezone.utc)) is None and datetime.now(timezone.utc)<deadline:self.ib.sleep(.1)
        q=quote(self.funding_quote,datetime.now(timezone.utc))
        if q is None:raise ValueError('EUR/USD实时汇率不可用，暂停新增；不会猜测汇率。')
        return max(0.,funds*q[0])

    def place(self,contract,order):
        self.guard(contract)
        qty=order.totalQuantity
        if type(qty) not in (int,float) or qty<1 or int(qty)!=qty:raise ValueError('订单张数须为正整数。')
        p=self.active.get(contract.symbol)
        if not p or p['contract'].conId!=contract.conId:raise ValueError('订单必须属于本会话已记录的持仓意图。')
        if order.action=='BUY':
            profile.check_premium(self.config,contract.symbol,order.lmtPrice)
            if p.get('budget_otm') and contract.strike<=underlying_spot(contract.symbol,self.feeds[contract.symbol],datetime.now(timezone.utc)):
                raise ValueError('提交前预算合约已不再价外，跳过。')
            if qty!=p['requested_quantity'] or order.orderType!='LMT' or order.lmtPrice>p['entry_limit']+1e-10:
                raise ValueError('买单与冻结仓位或限价不一致。')
        elif order.action=='SELL':
            owned=profile.fill_summary(p['entry'])['quantity']-sum(profile.fill_summary(t)['quantity'] for t in sale_trades(p))
            if qty>owned or self.position(p)!=owned:raise RuntimeError('卖出张数与实际持仓不一致。')
        else:raise ValueError('仅支持买入或卖出Call。')
        order.account=self.account;order.outsideRth=False
        return self.ib.placeOrder(contract,order)

    def enter(self,symbol,combo,boundary,feed,manual=False):
        c=None;reserved=False
        try:
            now=datetime.now(timezone.utc)
            if now.astimezone(NY).date()!=self.date or not feed['opening']<=now<feed['closing'] or not self.entry_window(symbol,now,feed):
                raise ValueError('非当前标的入场时段。')
            if symbol in self.active or self.busy(symbol):return
            settings=parameters.resolve(self.config['execution_settings'],combo)
            state=self.ledger()
            if state['equity']<self.config['equity_floor']:raise ValueError('策略权益低于$2000，禁止新增。')
            c,ticker,tick,rules=self.contract(symbol,feed,now)
            if not manual and (datetime.now(timezone.utc)-boundary.to_pydatetime()).total_seconds()>12:raise ValueError('信号超过12秒，跳过迟到入场。')
            prices=quote(ticker,datetime.now(timezone.utc))
            if prices is None:raise ValueError('期权报价已过期。')
            p=dict(contract=c,ticker=ticker,tick=tick,rules=rules)
            limit=self.rounded(p,prices[1]+self.config['entry_offset'],True)
            profile.check_premium(self.config,symbol,prices[1])
            profile.check_premium(self.config,symbol,limit)
            # Refresh the allocation after contract lookup, before any reservation or order.
            state=self.ledger()
            raw=parameters.quantity(state['available_cash'],limit*100,combo['mean_return'],combo['win_rate'],settings['quantity_policy'])
            cap=self.config['execution_settings'].get('symbol_quantity_caps',{}).get(symbol)
            count=min(raw,cap) if cap is not None else raw
            if count<1:raise ValueError('买入数量门槛未满足，或额度不足1张。')
            if state['equity']-2*count<self.config['equity_floor']:raise ValueError('预留费用后权益将低于$2000。')
            self.ib.reqAllOpenOrders()
            if self.busy(symbol):raise ValueError('同标的已有持仓或挂单。')
            final_prices=quote(ticker,datetime.now(timezone.utc))
            if final_prices is None:raise ValueError('提交前期权报价已过期。')
            profile.check_premium(self.config,symbol,final_prices[1])
            if not manual and (datetime.now(timezone.utc)-boundary.to_pydatetime()).total_seconds()>12:raise ValueError('提交前信号已超过12秒。')
            spot=underlying_spot(symbol,feed,datetime.now(timezone.utc))
            tid=book.reserve(self.sid,symbol,boundary.isoformat(),combo)
            p.update(id=tid,symbol=symbol,combo=combo,boundary=boundary,entry=None,tp=None,exit=None,
                created=datetime.now(timezone.utc),reason='',state='reserved',last_exit_bar=None,manual=manual,
                underlying_at_submit=spot,underlying_observed_at=datetime.now(timezone.utc).isoformat(),
                requested_quantity=count,quantity=count,entry_limit=limit,execution_settings=settings,
                strategy_balance_at_entry=state,quantity_cap=cap,uncapped_quantity=raw,
                option_price_cap=profile.price_caps(self.config['execution_settings']).get(symbol),
                budget_otm=bool(getattr(c,'_zday_budget_otm',False)),
                stop_loss_exempt=stop_loss_exempt(settings,combo['sell']['implementation']))
            p['stop_loss_pct']=None if p['stop_loss_exempt'] or settings.get('stop_loss') is None or settings['stop_loss_mode']!='percent' else settings['stop_loss']/100
            self.active[symbol]=p;reserved=True
            order=LimitOrder('BUY',count,limit,tif=self.config['tif'],orderRef=f'zday:{tid}:entry')
            self.persist(p)
            p['entry']=self.place(c,order);p['state']='entry_pending';self.persist(p)
            self.log(f'{symbol} 提交{count}张 {c.localSymbol}，买入限价{limit:.2f}；策略权益${state["equity"]:.2f}；参数来源{settings["sources"]}')
        except ValueError as exc:
            if reserved:raise RuntimeError('意图已记录但买单未确认，需要核对。') from exc
            if c is not None:self.release_quote(c)
            self.log(f'{symbol} 入场跳过：{exc}')

    def queue_risk_update(self,p,risk,command_id,now):
        validate_risk_update(risk)
        if p['state']!='open' or p.get('exit') is not None or p['reason'] or p.get('risk_update_pending'):
            raise ValueError('本笔已在退出或处理风控修改，不能重复修改。')
        p['risk_update_pending']=dict(risk=copy.deepcopy(risk),command_id=command_id,requested_at=now.isoformat())
        self.log(f'{p["symbol"]} 收到本笔风控修改：{risk}；等待后台确认，旧规则继续保护。')
        self.persist(p)

    def finish_risk_update(self,p,state,message):
        pending=p.pop('risk_update_pending',None)
        if pending:book.finish_command(pending['command_id'],state,message);self.log(f'{p["symbol"]} {message}')

    def apply_pending_risk(self,p,now):
        pending=p.get('risk_update_pending')
        if not pending:return
        if p.get('exit') is not None or p['reason']:
            self.finish_risk_update(p,'rejected','本笔已触发退出，临时风控未生效。');return
        risk=pending['risk'];tp=p['tp']
        if 'take_profit' in risk and tp and not tp.isDone():
            if not pending.get('cancel_requested'):
                self.ib.cancelOrder(tp.order);pending['cancel_requested']=True
            return  # Never replace or declare success until the old order is done.
        if 'take_profit' in risk and self.confirmed_sale_remaining(p) is None:return
        bought=profile.fill_summary(p['entry'])
        sales=[profile.fill_summary(t) for t in sale_trades(p)]
        remaining=bought['quantity']-sum(s['quantity'] for s in sales)
        if remaining<=0:
            self.finish_risk_update(p,'rejected','持仓已经成交平仓，临时风控未生效。');return
        if self.position(p)!=remaining:raise RuntimeError('临时风控修改时实际持仓与记录不一致。')
        before=copy.deepcopy(p['execution_settings']);settings=copy.deepcopy(before)
        for key,value in risk.items():
            settings[key]=value['value'] if value is not None else None
            if value is not None:settings[key+'_mode']=value['mode']
            settings['sources'][key]='manual:'+pending['command_id']
        if 'stop_loss' in risk:settings['stop_loss_exempt_fixed_minutes']=[]
        p['execution_settings']=settings
        p['stop_loss_exempt']=stop_loss_exempt(settings,p['combo']['sell']['implementation'])
        p['stop_loss_pct']=None if p['stop_loss_exempt'] or settings.get('stop_loss') is None or settings['stop_loss_mode']!='percent' else settings['stop_loss']/100
        if 'take_profit' in risk:
            if tp:p.setdefault('tp_history',[]).append(tp)
            p['tp']=None
            target=settings.get('take_profit')
            if target is not None:
                avg=bought['cash']/bought['quantity']/100
                price=avg*(1+target/100) if settings['take_profit_mode']=='percent' else (
                    target+bought['cash']+bought['fees']+sum(s['fees']-s['cash'] for s in sales)+remaining)/remaining/100
                if price>0:
                    order=LimitOrder('SELL',remaining,self.rounded(p,price,True),tif='DAY',orderRef=f'zday:{p["id"]}:tp')
                    p['tp']=self.place(p['contract'],order)
                else:p['reason']='临时止盈目标已满足，退出剩余持仓'
        p.setdefault('risk_updates',[]).append(dict(time=now.isoformat(),command_id=pending['command_id'],risk=copy.deepcopy(risk),before=before,after=copy.deepcopy(settings)))
        self.persist(p)
        self.finish_risk_update(p,'applied','本笔临时风控已生效；不修改其他持仓或默认参数。')
        self.persist(p)

    def request_exit(self,p,reason):
        if p['exit'] is not None:return
        self.finish_risk_update(p,'rejected','本笔已请求退出，临时风控未生效。')
        p['reason']=reason
        tp=p['tp']
        if tp and not tp.isDone():
            if not p.get('tp_cancel_requested'):
                p['tp_cancel_requested']=True;self.ib.cancelOrder(tp.order)
            if not tp.isDone():return
        owned=self.confirmed_sale_remaining(p)
        if owned is None or owned==0:return
        if owned<0 or self.position(p)!=owned:raise RuntimeError('实际持仓与本程序剩余张数不一致。')
        q=quote(p['ticker'],datetime.now(timezone.utc))
        if self.config['exit_type']=='LMT' and q is None:return
        order=MarketOrder('SELL',owned) if self.config['exit_type']=='MKT' else LimitOrder('SELL',owned,self.rounded(p,max(p['tick'],q[0]-self.config['exit_offset']),False))
        order.tif='DAY';order.orderRef=f'zday:{p["id"]}:exit'
        p['state']='exit_submitting';self.persist(p)
        p['exit']=self.place(p['contract'],order);p['state']='exit_pending';self.persist(p)
        self.log(f'{p["symbol"]} 请求卖出剩余{owned}张：{reason}')

    def manage(self,p,feed,now,desired):
        entry=p['entry']
        if entry is None:raise RuntimeError('买单发送状态未确认，需要核对。')
        bought=profile.fill_summary(entry)
        if not entry.isDone():
            if bought['quantity'] or (now-p['created']).total_seconds()>15 or desired!='run':self.ib.cancelOrder(entry.order)
            self.persist(p);return False
        if not bought['quantity']:
            p['state']='rejected' if entry.orderStatus.status=='Inactive' else 'cancelled'
            self.persist(p);self.release_quote(p['contract']);return True
        if bought['quantity']>p['requested_quantity']:raise RuntimeError('买入成交张数超过计划。')
        if p.get('managed_quantity') is not None and bought['quantity']!=p['managed_quantity']:
            self.reconciliation_required=True;p['state']='needs_review';self.persist(p)
            raise RuntimeError(f'{p["symbol"]} 部分买单撤销后又有新增成交，需核对额外张数与现有退出单；未继续新增。')
        p['quantity']=bought['quantity']
        sold=sum(profile.fill_summary(t)['quantity'] for t in sale_trades(p))
        remaining=bought['quantity']-sold
        if remaining<0:raise RuntimeError('卖出成交超过持仓。')
        if remaining==0:
            self.finish_risk_update(p,'rejected','持仓已经成交平仓，临时风控未生效。')
            # Never declare closed while a second sell could still execute.
            for sale in sale_trades(p):
                if sale and not sale_order_settled(sale):
                    self.persist(p);return False
            if self.position(p)!=0:raise RuntimeError('平仓成交与实际持仓未一致。')
            p['state']='closed';p['reason']=p['reason'] or '限价止盈'
            self.ib.sleep(.3);self.persist(p);self.completed.append(p);self.release_quote(p['contract']);return True
        self.apply_pending_risk(p,now)
        settings=p['execution_settings'];avg=bought['cash']/bought['quantity']/100
        if p['state']=='entry_pending':
            if self.position(p)!=bought['quantity']:raise RuntimeError('买入回报与实际持仓未一致。')
            p['state']='open';p['managed_quantity']=bought['quantity']
            target=settings.get('take_profit')
            if target is not None and desired!='flatten' and now<feed['closing']-timedelta(minutes=1):
                price=avg*(1+target/100) if settings['take_profit_mode']=='percent' else avg+(target+bought['fees']+bought['quantity'])/(bought['quantity']*100)
                order=LimitOrder('SELL',bought['quantity'],self.rounded(p,price,True),tif='DAY',orderRef=f'zday:{p["id"]}:tp')
                p['tp']=self.place(p['contract'],order)
            self.log(f'{p["symbol"]} 实际买入{bought["quantity"]}张，均价{avg:.2f}；止损豁免={p["stop_loss_exempt"]}；参数={settings}')
        if p['exit'] and p['exit'].isDone():raise RuntimeError('卖出订单结束但仍有剩余持仓，需要核对。')
        reason=p['reason']
        if p['tp'] and p['tp'].isDone() and not reason and not p.get('risk_update_pending'):reason='止盈单取消或失效，退出剩余持仓'
        q=quote(p['ticker'],now)
        gain=q[0]/avg-1 if q else None
        if not reason and q:
            fees=bought['fees']*remaining/bought['quantity']+remaining
            sales=[profile.fill_summary(t) for t in sale_trades(p)]
            realized=sum(s['cash']-s['fees'] for s in sales)-avg*100*sold-bought['fees']*sold/bought['quantity']
            reason=profile.risk_reason(settings,avg*100,q[0]*100,remaining,fees,p['combo']['sell']['implementation'],realized)
            # A working native TP already owns this target. Do not race it with a market exit.
            if reason=='止盈' and p['tp'] and not sale_order_settled(p['tp']):reason=None
        raw=self.raw(feed);boundary=pd.Timestamp(now).tz_convert(NY).floor('min');closed=raw[raw.index<boundary]
        if settings.get('strategy_exit',True) and len(closed) and p['last_exit_bar']!=closed.index[-1]:
            p['last_exit_bar']=closed.index[-1]
            reason=reason or exit_reason(closed,p['boundary'],p['combo']['sell']['implementation'],gain)
        if desired=='flatten':reason='用户平仓并停止'
        if now>=feed['closing']-timedelta(minutes=1):reason='正常时段结束前1分钟退出'
        if reason:self.request_exit(p,reason)
        self.persist(p);return False
