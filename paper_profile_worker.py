"""Variable-size Paper adapter; real quotes/fills within the configured strategy allocation."""
import copy
import math
import asyncio
from time import monotonic
from datetime import datetime, timedelta, timezone

import pandas as pd
from ib_insync import LimitOrder, MarketOrder, Forex, Option

import engine
import daily_limits
import paper_store as book
import paper_profile as profile
import replay_parameters as parameters
from paper_logic import quote, exit_reason, sale_trades, sale_order_settled, validate_risk_update
from paper_worker import Worker, NY, underlying_spot
from replay_engine import rank, stop_loss_exempt


def settled_session_profit(sid, repository=None):
    """Restore flat receipts; unknown fees retain the normal $1/side estimate."""
    import json
    from decimal import Decimal
    from paper_logic import position_pnl
    total=Decimal(0);estimated=False
    repository=repository or book
    with repository.connect() as db:
        rows=db.execute('SELECT state,payload FROM trades WHERE session_id=?',(sid,)).fetchall()
    for row in rows:
        p=json.loads(row['payload']);orders=p.get('orders',[])
        fills=[f for o in orders for f in o.get('fills',[])]
        if row['state'] in ('cancelled','rejected') and not fills:continue
        mark=position_pnl(orders)
        if (row['state']!='closed' or not fills or
                mark['remaining_quantity']!=0 or mark['filled_quantity']<=0 or
                not math.isfinite(mark['realized_net']) or
                (mark['fees_confirmed'] and (not isinstance(p.get('net_profit'),(int,float)) or
                 not math.isfinite(p['net_profit']) or abs(mark['realized_net']-p['net_profit'])>1e-6))):
            raise ValueError('原会话仍有未结算交易，禁止恢复或重置资金。')
        total+=Decimal(str(mark['realized_net']));estimated |= not mark['fees_confirmed']
    return dict(profit=float(total),fees_estimated=estimated)


class ProfileWorker(Worker):
    def known_positions(self):
        return list({id(p):p for p in [*self.active.values(),*getattr(self,'completed',[])]}.values())

    @staticmethod
    def remaining(p):
        return profile.fill_summary(p.get('entry'))['quantity']-sum(
            profile.fill_summary(t)['quantity'] for t in sale_trades(p))

    def position(self,p):
        if not self.multiple_entries(p['symbol']):return super().position(p)
        same=[item for item in self.known_positions() if item['contract'].conId==p['contract'].conId]
        quantities=[self.remaining(item) for item in same]
        if any(q<0 for q in quantities) or super().position(p)!=sum(quantities):
            raise RuntimeError('SPX同合约合计持仓与逐笔成交不一致，停止并核对。')
        return self.remaining(p)

    def busy(self,symbol):
        if not self.multiple_entries(symbol):return super().busy(symbol)
        known=[p for p in self.known_positions() if p['symbol']==symbol]
        # IB reports one net position per conId; compare it with ALL our lots.
        expected={}
        for p in known:
            count=self.remaining(p)
            if count<0:raise RuntimeError('SPX某笔卖出超过买入，停止并核对。')
            cid=p['contract'].conId;expected[cid]=expected.get(cid,0)+count
        actual={}
        for p in self.ib.positions():
            if p.account==self.account and p.contract.symbol==symbol and p.position:
                cid=p.contract.conId;actual[cid]=actual.get(cid,0)+p.position
        if {cid:q for cid,q in expected.items() if q}!=actual:
            raise RuntimeError('SPX账户持仓与本会话逐笔记录不一致，禁止新增。')
        owned={id(t) for p in known for t in [p.get('entry'),*sale_trades(p)] if t is not None}
        if any(t.contract.symbol==symbol and not t.isDone() and id(t) not in owned for t in self.ib.openTrades()):
            raise RuntimeError('SPX存在非本会话管理的挂单，禁止新增。')
        return False

    def release_quote(self,contract):
        if any(p['contract'].conId==contract.conId and p['state'] not in ('closed','cancelled','rejected')
               for p in self.active.values()):
            return  # Another lot may share the same IB ticker/subscription.
        if any(r['contract'].conId==contract.conId for feed in self.feeds.values()
               for r in feed.get('spx_quotes',{}).values()):return
        super().release_quote(contract)

    def option_ticker(self,contract):
        existing=next((p for p in self.active.values() if p['contract'].conId==contract.conId
                       and p['state'] not in ('closed','cancelled','rejected')),None)
        if existing is not None:return existing['ticker']
        cached=next((r for feed in self.feeds.values() for r in feed.get('spx_quotes',{}).values()
                     if r['contract'].conId==contract.conId),None)
        return cached['ticker'] if cached is not None else super().option_ticker(contract)

    def maintain_market_data(self,now,desired):
        enabled={s:f for s,f in self.feeds.items() if f.get('spx_prequote')}
        watching={s:f for s,f in enabled.items() if desired=='run'
                  and f['opening']<=now<f['closing']-timedelta(minutes=1)
                  and (self.entry_window(s,now,f) or self.entry_window(s,now+timedelta(minutes=1),f))}
        # Share at most 48 candidate lines across eligible symbols; held contracts
        # retain their own subscriptions. Do not grow to 32 lines per stock.
        limit=min(32,48//max(1,len(watching)))
        for symbol,feed in enabled.items():
            task=feed.get('spx_prepare_task')
            if symbol not in watching:
                if task is not None and not task.done():task.cancel()
                for strike in list(feed.get('spx_quotes',{})):
                    self.release_quote(feed['spx_quotes'].pop(strike)['contract'])
                feed.pop('spx_prepare_at',None)
                continue
            # Trim before asynchronous work, including when another symbol enters.
            cached=feed.get('spx_quotes',{})
            feed['spx_quote_limit']=limit
            if len(cached)>limit:
                for strike in list(cached)[limit:]:self.release_quote(cached.pop(strike)['contract'])
            if task is not None and not task.done():continue
            previous=feed.get('spx_prepare_at')
            try:
                spot=underlying_spot(symbol,feed,now)
                nearest=min(feed['chain'].strikes,key=lambda k:(abs(k-spot),k))
            except (ValueError,KeyError):continue
            moved=feed.get('spx_prepared_anchor')!=nearest
            if previous is not None:
                age=(now-previous).total_seconds()
                # Price moves can change ATM during the first seconds of a
                # minute. Refresh asynchronously then, without waiting in enter().
                if age<5 or (not moved and (age<30 or not 15<=now.second<=50)):continue
            feed['spx_prepare_at']=now
            feed['spx_prepare_task']=asyncio.ensure_future(self.prepare_spx_quotes(feed,symbol,limit))

    def cancel_market_data_tasks(self):
        super().cancel_market_data_tasks()
        for task in getattr(self,'option_rule_tasks',{}).values():
            if not task.done():task.cancel()

    async def prepare_spx_quotes(self,feed,symbol='SPX',quote_limit=32):
        """Bounded async metadata prefetch; manage() keeps running during awaits."""
        try:
            spot=underlying_spot(symbol,feed,datetime.now(timezone.utc))
            atm=sorted(feed['chain'].strikes,key=lambda k:(abs(k-spot),k))[:8]
            otm=sorted(k for k in feed['chain'].strikes if k>spot)[:24]
            wanted=set(atm+otm)  # At most 32 cached option subscriptions.
            details=feed.setdefault('spx_details',{})
            quotes=feed.setdefault('spx_quotes',{})
            missing=sorted(wanted-set(details))
            contracts=[Option(symbol,feed.get('expiry',self.date.strftime('%Y%m%d')),k,'C','SMART',multiplier='100',currency='USD',
                              tradingClass=feed['chain'].tradingClass) for k in missing]
            if not hasattr(self,'option_metadata_slots'):self.option_metadata_slots=asyncio.Semaphore(6)
            async def fetch(c):
                async with self.option_metadata_slots:
                    return await asyncio.wait_for(self.ib.reqContractDetailsAsync(c),3.)
            results=await asyncio.gather(*(fetch(c) for c in contracts),return_exceptions=True)
            for k,records in zip(missing,results):
                if isinstance(records,BaseException):continue  # Retry a failed request next refresh.
                if not records:details[k]=None;continue
                d=records[0];d.contract.exchange='SMART';self.guard(d.contract)
                if d.contract.strike!=k:continue
                details[k]=d
            # Keep both sides of ATM before allocating the remaining slots to
            # OTM. A falling underlying must not leave the new ATM unsubscribed.
            # Metadata still covers the complete 8 ATM / 24 OTM search range.
            listed_atm=[k for k in atm if details.get(k) is not None]
            priority=list(dict.fromkeys(listed_atm+otm))
            quote_limit=min(quote_limit,feed.get('spx_quote_limit',quote_limit))
            wanted=set([k for k in priority if details.get(k) is not None][:quote_limit])
            if not hasattr(self,'option_rule_cache'):self.option_rule_cache={};self.option_rule_tasks={}
            rule_cache=self.option_rule_cache
            feed['spx_rules']=rule_cache
            def rule_id(d):
                exchanges=d.validExchanges.split(',');ids=d.marketRuleIds.split(',')
                if 'SMART' in exchanges and len(ids)>exchanges.index('SMART'):
                    return ids[exchanges.index('SMART')] or None
                return None
            needed={rule_id(details[k]) for k in wanted if details.get(k) is not None}
            needed=sorted(r for r in needed if r is not None and r not in rule_cache)
            async def fetch_rule(rid):
                task=self.option_rule_tasks.get(rid)
                if task is None or task.done():
                    if rid in rule_cache:return rule_cache[rid]
                    task=asyncio.ensure_future(asyncio.wait_for(self.ib.reqMarketRuleAsync(int(rid)),2.))
                    self.option_rule_tasks[rid]=task
                return await task
            rules=await asyncio.gather(*(fetch_rule(r) for r in needed),return_exceptions=True)
            for rid,result in zip(needed,rules):
                if not isinstance(result,BaseException) and result:rule_cache[rid]=result
            # Eligibility can change while rule requests are in flight.
            wanted=set([k for k in priority if details.get(k) is not None]
                       [:min(quote_limit,feed.get('spx_quote_limit',quote_limit))])
            for k in list(quotes):
                if k not in wanted:
                    removed=quotes.pop(k);self.release_quote(removed['contract'])
            for k in priority:
                if k not in wanted:continue
                if k in quotes or details.get(k) is None:continue
                d=details[k];rid=rule_id(d)
                if rid and rid not in rule_cache:continue
                rules=rule_cache.get(rid,[])
                if not rules and d.minTick<=0:continue
                quotes[k]=dict(contract=d.contract,ticker=self.option_ticker(d.contract),tick=d.minTick,rules=rules)
            feed['spx_prepared_at']=datetime.now(timezone.utc)
            feed['spx_prepared_anchor']=atm[0]
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log(symbol+'候选行情预热未完成：'+str(exc)+'；未启动任何订单。')

    def cached_spx_contract(self,feed,symbol='SPX'):
        spot=underlying_spot(symbol,feed,datetime.now(timezone.utc))
        quotes=feed.get('spx_quotes',{});details=feed.get('spx_details',{})
        atm=None;atm_strike=None
        for strike in sorted(feed['chain'].strikes,key=lambda k:(abs(k-spot),k))[:8]:
            if strike not in details:raise ValueError(f'{symbol}平值合约尚在预热，本信号跳过，不现场等待选约。')
            if details[strike] is None:continue
            atm_strike=strike;atm=quotes.get(strike);break
        if atm is None:
            detail=f'（行权价{atm_strike:g}）' if atm_strike is not None else ''
            raise ValueError(f'{symbol}平值报价或价格步长尚未预热完成{detail}，本信号跳过；尚未检查买入数量门槛。')
        def eligible(record):
            prices=quote(record['ticker'],datetime.now(timezone.utc))
            if prices is None:return None
            limit=self.rounded(record,prices[1]+self.config['entry_offset'],True)
            return (prices,limit) if profile.premium_allowed(self.config,symbol,prices[1]) and profile.premium_allowed(self.config,symbol,limit) else None
        selected=atm;budget_otm=False;price=eligible(atm)
        if not price:
            if quote(atm['ticker'],datetime.now(timezone.utc)) is None:
                raise ValueError(f'{symbol}预热平值期权报价已过期，本信号跳过。')
            if symbol!='SPX' and not self.config['execution_settings'].get('budget_otm_all_symbols',False):
                raise ValueError(f'{symbol}平值Call超预算，未启用价外选约。')
            selected=None
            for strike in sorted(k for k in feed['chain'].strikes if k>spot)[:24]:
                record=quotes.get(strike)
                if record is not None:
                    price=eligible(record)
                    if price:selected=record;budget_otm=True;break
        if selected is None:
            raise ValueError(f'{symbol}当前预热窗口内无新鲜且严格符合单张预算的Call，本信号跳过。')
        c=selected['contract'];self.guard(c);c._zday_budget_otm=budget_otm
        self.log(f'{symbol} 预热缓存选约 {c.localSymbol}；卖一${price[0][1]*100:.2f}/张，取整限价${price[1]*100:.2f}/张。')
        return c,selected['ticker'],selected['tick'],selected['rules']

    def contract(self,symbol,feed,now):
        if feed.get('spx_prequote'):return self.cached_spx_contract(feed,symbol)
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
        if prices is None:raise ValueError('平值期权报价已过期。')
        if symbol!='SPX' and not self.config['execution_settings'].get('budget_otm_all_symbols',False):
            profile.check_premium(self.config,symbol,limit)
        self.log(f'{symbol} 平值Call超过单张预算，检查同一到期日预算内价外Call。')
        return self.budgeted_spx_contract(feed) if symbol=='SPX' else self.budgeted_spx_contract(feed,symbol)

    def budgeted_spx_contract(self,feed,symbol='SPX'):
        spot=underlying_spot(symbol,feed,datetime.now(timezone.utc))
        strikes=sorted(k for k in feed['chain'].strikes if k>spot)[:24]
        contracts=[Option(symbol,feed.get('expiry',self.date.strftime('%Y%m%d')),k,'C','SMART',multiplier='100',currency='USD',
                          tradingClass=feed['chain'].tradingClass) for k in strikes]
        watched=[];chosen=None
        try:
            details=self.ib.run(asyncio.gather(*(asyncio.wait_for(self.ib.reqContractDetailsAsync(c),3.) for c in contracts),return_exceptions=True))
            for records in details:
                if isinstance(records,BaseException) or not records:continue
                d=records[0];c=d.contract;c.exchange='SMART';self.guard(c)
                watched.append((c,self.option_ticker(c),d))
            deadline=datetime.now(timezone.utc)+timedelta(seconds=4)
            while datetime.now(timezone.utc)<deadline:
                if all(quote(t,datetime.now(timezone.utc)) for _,t,_ in watched):break
                self.ib.sleep(.1)
            # Ascending strikes: nearest available out-of-the-money call that meets the budget.
            for c,ticker,d in watched:
                prices=quote(ticker,datetime.now(timezone.utc))
                if prices is None or not profile.premium_allowed(self.config,symbol,prices[1]):continue
                rules=[];exchanges=d.validExchanges.split(',');ids=d.marketRuleIds.split(',')
                if 'SMART' in exchanges and len(ids)>exchanges.index('SMART'):
                    rid=ids[exchanges.index('SMART')]
                    if rid:rules=self.ib.reqMarketRule(int(rid)) or []
                if not rules and d.minTick<=0:continue
                limit=self.rounded(dict(tick=d.minTick,rules=rules),prices[1],True)
                if not profile.premium_allowed(self.config,symbol,limit):continue
                # The underlying may have moved while contracts/quotes were requested.
                if c.strike<=underlying_spot(symbol,feed,datetime.now(timezone.utc)):continue
                chosen=c
                c._zday_budget_otm=True
                self.log(f'{symbol} 选择预算内价外Call {c.localSymbol}；卖一${prices[1]*100:.2f}/张，取整限价${limit*100:.2f}/张。')
                return c,ticker,d.minTick,rules
            cap=profile.price_caps(self.config['execution_settings'])[symbol]
            raise ValueError(f'最近24个价外行权价内，没有新鲜报价且取整买入限价严格小于${cap:g}/张的{symbol} Call，跳过。')
        finally:
            for c,_,_ in watched:
                if c is not chosen:self.release_quote(c)

    def execution_snapshot(self):
        return profile.code_snapshot()

    def setup(self):
        if self.config.get('execution_code_hash')!=self.book.store.digest(self.execution_snapshot()):
            raise ValueError('执行代码已改变，请重新提交今日配置。')
        self.ib.RequestTimeout=20
        super().setup()
        from replay_data import EARLY_CLOSES
        if self.date.isoformat() in EARLY_CLOSES:
            for feed in self.feeds.values():feed['closing']=min(feed['closing'],feed['closing'].replace(hour=13,minute=0,second=0,microsecond=0))
        if self.config.get('scheduled_close'):
            closing=datetime.fromisoformat(self.config['scheduled_close'])
            for feed in self.feeds.values():feed['closing']=min(feed['closing'],closing)
        self.check_start_account()
        settled=settled_session_profit(self.sid,self.book)
        self.settled_before_restart=settled['profit'];self.settled_fees_estimated=settled['fees_estimated']
        if daily_limits.policy(self.config['execution_settings'])['enabled']:
            self.daily_prior_profit,self.daily_prior_estimated,self.daily_reason=daily_limits.restore(self.book,self.sid,self.date.isoformat())
            self.daily_store_ready=True
            self.refresh_entry_controls()
        if self.settled_before_restart:
            self.log(f'恢复同一会话：承接此前净盈亏${self.settled_before_restart:+.2f}，手续费含估算={self.settled_fees_estimated}，不重置本金。')
        if self.config.get('option_prequote',False):
            for feed in self.feeds.values():feed['spx_prequote']=True
            self.log('全部交易标的启用异步选约预热：候选报价合计最多48份、单标的最多32份；入场不等待合约查询，分钟边界12秒限制保持。')
        elif 'SPX' in self.feeds and self.config.get('spx_prequote',False):
            self.feeds['SPX']['spx_prequote']=True
            self.log('SPX启用异步选约预热：缓存最多32份候选报价，入场时不等待合约查询；分钟边界12秒限制保持。')
        self.log(f'同步本地script参数：本会话起始额度${self.config["initial_cash"]:.2f}；权益<$2000停止新增；14:00切换SPX；真实合约/报价/佣金。')
        self.ledger()

    def check_start_account(self):
        positions=[p for p in self.ib.positions() if p.account==self.account and p.position]
        orders=[t for t in self.ib.openTrades() if t.order.account==self.account and not t.isDone()]
        if positions or orders:
            detail='；'.join([f'{p.contract.localSymbol} 持仓{p.position:g}张' for p in positions]+
                            [f'{t.contract.localSymbol} {t.order.action}挂单{t.order.totalQuantity:g}张' for t in orders])
            raise RuntimeError('账户尚有持仓或挂单，未启动新策略、未接管旧仓：'+detail)

    def entry_window(self,symbol,now,feed):
        return profile.window_allows(symbol,pd.Timestamp(now).tz_convert(NY),pd.Timestamp(feed['closing']))

    def choose_combo(self,day,choices):
        self.refresh_entry_controls()
        signals=[c for c in choices if engine.entry_signals(day,c['buy']['implementation'])[-1]]
        matches=[c for c in signals if self.daily_entry_allowed(c)]
        if signals and not matches:
            self.log('每日停手：本分钟已有买入信号，但均未达到例外门槛，继续等待。')
        return min(matches,key=rank) if matches else None

    def refresh_entry_controls(self):
        rules=daily_limits.policy(self.config['execution_settings'])
        if not rules['enabled']:return
        realized=getattr(self,'daily_prior_profit',0.)+getattr(self,'settled_before_restart',0.)
        estimated=getattr(self,'daily_prior_estimated',False) or getattr(self,'settled_fees_estimated',False)
        for p in self.known_positions():
            bought=profile.fill_summary(p.get('entry'))
            sales=[profile.fill_summary(t) for t in sale_trades(p)]
            sold=sum(s['quantity'] for s in sales)
            if sold>bought['quantity']:raise ValueError('当日卖出超过买入，禁止新增。')
            if bought['quantity']:
                realized+=sum(s['cash']-s['fees'] for s in sales)-(bought['cash']+bought['fees'])*sold/bought['quantity']
            estimated |= not bought['fees_confirmed'] or any(not s['fees_confirmed'] for s in sales)
        previous=getattr(self,'daily_reason',None)
        reason=daily_limits.trigger(rules,realized,previous)
        if reason and not previous:
            if getattr(self,'daily_store_ready',False):
                daily_limits.persist_trigger(self.book,self.date.isoformat(),reason,realized)
            self.log(f'每日停手触发：已实现净盈亏${realized:+.2f}；暂停普通买入，继续持仓管理和例外机会监测。')
        self.daily_reason=reason;self.daily_realized=realized;self.daily_fees_estimated=estimated

    def daily_entry_allowed(self,combo):
        return daily_limits.allowed(daily_limits.policy(self.config['execution_settings']),getattr(self,'daily_reason',None),combo)

    def check_daily_entry(self,combo):
        self.refresh_entry_controls()
        if not self.daily_entry_allowed(combo):
            raise ValueError('当日已触及盈亏停手线，本组合未达到例外胜率或平均收益率门槛。')

    def entry_control_status(self):
        if not daily_limits.policy(self.config['execution_settings'])['enabled']:return ''
        state='已触线，暂停普通买入' if getattr(self,'daily_reason',None) else '未触线'
        fees='（手续费含估算）' if getattr(self,'daily_fees_estimated',False) else ''
        return f'；每日已实现净盈亏${getattr(self,"daily_realized",0.):+.2f}{fees} · {state}'

    def ledger(self):
        cash=self.config['initial_cash']+getattr(self,'settled_before_restart',0.);reserve=0.;market=0.;estimated=getattr(self,'settled_fees_estimated',False)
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
                and v.tag in ('CashBalance','TotalCashBalance','$LEDGER-CashBalance','$LEDGER-TotalCashBalance')
                and math.isfinite(float(v.value))]
        if not values:
            values=[float(v.value) for v in self.ib.accountSummary(self.account) if v.currency=='USD' and v.tag in ('TotalCashValue','CashBalance','TotalCashBalance') and math.isfinite(float(v.value))]
        if self.config.get('funding_mode','usd_cash')=='account_funds':
            values=[self.account_funds_usd()]
        if not values:raise ValueError('无法确认账户可用美元现金，暂停新增。')
        return dict(cash=cash,available_cash=max(0.,min(cash-reserve,min(values)-reserve)),
                    equity=cash+market,fees_estimated=estimated,reserved=reserve)

    def account_funds_usd(self):
        rows=[v for v in self.ib.accountSummary(self.account) if v.tag=='AvailableFunds' and len(v.currency)==3 and math.isfinite(float(v.value))]
        if not rows:raise ValueError('无法读取账户可用资金。')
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
        reference=getattr(order,'orderRef','')
        parts=reference.split(':')
        p=self.active_trade(contract.symbol,parts[1]) if len(parts)==3 and parts[0]=='zday' else self.active.get(contract.symbol)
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
        timings={};started=monotonic()
        def stage(name):
            timings[name]=monotonic()
        def elapsed():
            previous=started;parts=[]
            for name,stamp in timings.items():
                parts.append(f'{name}{stamp-previous:.3f}s');previous=stamp
            return '，'.join(parts+[f'合计{monotonic()-started:.3f}s'])
        try:
            now=datetime.now(timezone.utc)
            if now.astimezone(NY).date()!=self.date or not feed['opening']<=now<feed['closing'] or not self.entry_window(symbol,now,feed):
                raise ValueError('非当前标的入场时段。')
            if self.entry_blocked(symbol):return
            self.check_daily_entry(combo)
            settings=parameters.resolve(self.config['execution_settings'],combo)
            state=self.ledger()
            stage('首次资金核对')
            if state['equity']<self.config['equity_floor']:raise ValueError('策略权益低于$2000，禁止新增。')
            c,ticker,tick,rules=self.contract(symbol,feed,now)
            stage('选约')
            age=(datetime.now(timezone.utc)-boundary.to_pydatetime()).total_seconds()
            if not manual and age>12:raise ValueError(f'信号距分钟边界已过{age:.3f}秒，超过12秒，跳过迟到入场。')
            prices=quote(ticker,datetime.now(timezone.utc))
            if prices is None:raise ValueError('期权报价已过期。')
            p=dict(contract=c,ticker=ticker,tick=tick,rules=rules)
            limit=self.rounded(p,prices[1]+self.config['entry_offset'],True)
            profile.check_premium(self.config,symbol,prices[1])
            profile.check_premium(self.config,symbol,limit)
            # Refresh the allocation after contract lookup, before any reservation or order.
            state=self.ledger()
            stage('资金复核')
            raw=parameters.quantity(state['available_cash'],limit*100,combo['mean_return'],combo['win_rate'],settings['quantity_policy'])
            cap=self.config['execution_settings'].get('symbol_quantity_caps',{}).get(symbol)
            count=min(raw,cap) if cap is not None else raw
            if count<1:raise ValueError('买入数量门槛未满足，或额度不足1张。')
            if state['equity']-2*count<self.config['equity_floor']:raise ValueError('预留费用后权益将低于$2000。')
            self.ib.reqAllOpenOrders()
            stage('挂单复核')
            if self.busy(symbol):raise ValueError('同标的已有持仓或挂单。')
            final_prices=quote(ticker,datetime.now(timezone.utc))
            if final_prices is None:raise ValueError('提交前期权报价已过期。')
            profile.check_premium(self.config,symbol,final_prices[1])
            # Freeze the order from the final quote, not the pre-reconciliation quote.
            limit=self.rounded(p,final_prices[1]+self.config['entry_offset'],True)
            profile.check_premium(self.config,symbol,limit)
            raw=parameters.quantity(state['available_cash'],limit*100,combo['mean_return'],combo['win_rate'],settings['quantity_policy'])
            count=min(raw,cap) if cap is not None else raw
            if count<1:raise ValueError('最新卖一价下额度不足或买入门槛未满足。')
            if state['equity']-2*count<self.config['equity_floor']:raise ValueError('预留费用后权益将低于$2000。')
            if not manual and (datetime.now(timezone.utc)-boundary.to_pydatetime()).total_seconds()>12:raise ValueError('提交前信号已超过12秒。')
            self.check_daily_entry(combo)
            spot=underlying_spot(symbol,feed,datetime.now(timezone.utc))
            tid=self.book.reserve(self.sid,symbol,boundary.isoformat(),combo)
            p.update(id=tid,symbol=symbol,combo=combo,boundary=boundary,entry=None,tp=None,exit=None,
                created=datetime.now(timezone.utc),reason='',state='reserved',last_exit_bar=None,manual=manual,
                underlying_at_submit=spot,underlying_observed_at=datetime.now(timezone.utc).isoformat(),
                requested_quantity=count,quantity=count,entry_limit=limit,execution_settings=settings,
                strategy_balance_at_entry=state,quantity_cap=cap,uncapped_quantity=raw,
                option_price_cap=profile.price_caps(self.config['execution_settings']).get(symbol),
                budget_otm=bool(getattr(c,'_zday_budget_otm',False)),
                stop_loss_exempt=stop_loss_exempt(settings,combo['sell']['implementation']))
            p['stop_loss_pct']=None if p['stop_loss_exempt'] or settings.get('stop_loss') is None or settings['stop_loss_mode']!='percent' else settings['stop_loss']/100
            self.active[self.active_key(p)]=p;reserved=True
            order=LimitOrder('BUY',count,limit,tif=self.config['tif'],orderRef=f'zday:{tid}:entry')
            self.persist(p)
            p['entry']=self.place(c,order);p['state']='entry_pending';self.persist(p)
            self.log(f'{symbol} 提交{count}张 {c.localSymbol}，买入限价{limit:.2f}；策略权益${state["equity"]:.2f}；参数来源{settings["sources"]}；入场耗时：{elapsed()}')
        except ValueError as exc:
            if reserved:raise RuntimeError('意图已记录但买单未确认，需要核对。') from exc
            if c is not None:self.release_quote(c)
            self.log(f'{symbol} 入场跳过：{exc}；入场耗时：{elapsed()}')

    def queue_risk_update(self,p,risk,command_id,now):
        validate_risk_update(risk)
        if p['state']!='open' or p.get('exit') is not None or p['reason'] or p.get('risk_update_pending'):
            raise ValueError('本笔已在退出或处理风控修改，不能重复修改。')
        p['risk_update_pending']=dict(risk=copy.deepcopy(risk),command_id=command_id,requested_at=now.isoformat())
        self.log(f'{p["symbol"]} 收到本笔风控修改：{risk}；等待后台确认，旧规则继续保护。')
        self.persist(p)

    def finish_risk_update(self,p,state,message):
        pending=p.pop('risk_update_pending',None)
        if pending:self.book.finish_command(pending['command_id'],state,message);self.log(f'{p["symbol"]} {message}')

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
        status=entry.orderStatus.status
        previous=p.get('_entry_observation')
        if previous is None or previous[0]!=status or (not entry.isDone() and (now-previous[1]).total_seconds()>=5):
            q=quote(p['ticker'],now)
            stamp=getattr(p['ticker'],'time',None)
            record=dict(time=now.isoformat(),status=status,filled=bought['quantity'],
                limit=p['entry_limit'],bid=q[0] if q else None,ask=q[1] if q else None,
                quote_time=stamp.isoformat() if stamp else None,
                why_held=getattr(entry.orderStatus,'whyHeld',''))
            p.setdefault('entry_observations',[]).append(record)
            p['entry_observations']=p['entry_observations'][-60:]
            p['_entry_observation']=(status,now)
            self.log(f'{p["symbol"]} 买单状态={status} 已成交={bought["quantity"]} 限价={p["entry_limit"]:.2f} '
                     f'买一/卖一={q} 报价时间={record["quote_time"]} 挂起原因={record["why_held"] or "未提供"}')
        if not entry.isDone():
            if bought['quantity'] or (now-p['created']).total_seconds()>15 or desired!='run' or not self.daily_entry_allowed(p['combo']):
                if not p.get('entry_cancel_requested') and entry.orderStatus.status!='PendingCancel':
                    self.ib.cancelOrder(entry.order)
                    p['entry_cancel_requested']=True
                    self.log(f'{p["symbol"]} 买单请求撤余单一次；已成交{bought["quantity"]}张，限价{p["entry_limit"]:.2f}，等待券商确认。')
            self.persist(p);return False
        if entry.orderStatus.status in ('Cancelled','ApiCancelled') and not sale_order_settled(entry):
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
