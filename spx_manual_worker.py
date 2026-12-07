"""Explicit manual limit orders, independently monitored outside Streamlit."""
import asyncio
import fcntl
import math
import sys
from datetime import datetime, timezone
from decimal import Decimal
from time import monotonic

import live_profile
import spx_manual_store as book
from paper_calendar import NY, session
from paper_logic import quote
from spx_bracket import validate_exits, build_bracket, VERSION as BRACKET_VERSION
from spx_order_display import OrderDisplay, identity as display_identity


def contract_guard(contract, today):
    if (contract.secType != 'OPT' or contract.symbol != 'SPX' or contract.tradingClass != 'SPXW'
            or contract.currency != 'USD' or contract.multiplier != '100'
            or contract.right not in ('C','P') or contract.lastTradeDateOrContractMonth != today.strftime('%Y%m%d')):
        raise ValueError('仅支持今天到期的标准美元 SPXW Call / Put。')


def order_guard(payload, contract, increments, held, has_order, when):
    contract_guard(contract, when.date())
    span = session(when.date())
    if not span or not span[0] <= when < span[1]:
        raise ValueError('手动订单在纽约现金交易时段可提交。')
    if payload.get('action') not in ('BUY','SELL'):
        raise ValueError('未知买卖方向。')
    quantity = payload.get('quantity')
    if type(quantity) is not int or quantity < 1:
        raise ValueError('张数须为正整数。')
    price = payload.get('limit')
    if type(price) not in (int,float) or not math.isfinite(price) or price <= 0:
        raise ValueError('请输入有效限价。')
    applicable = [increment for edge,increment in increments if price >= edge]
    if not applicable or Decimal(str(price)) % Decimal(str(applicable[-1])):
        raise ValueError('限价不符合该合约的最小报价步长。')
    if payload.get('con_id') != contract.conId:
        raise ValueError('选中合约已改变，请重新预览订单。')
    if (payload.get('expiry'),payload.get('strike'),payload.get('right')) != (
            contract.lastTradeDateOrContractMonth,contract.strike,contract.right):
        raise ValueError('订单的到期日、行权价或 Call/Put 与券商合约不一致。')
    if has_order:
        raise ValueError('该合约已有挂单，请等待成交或撤单确认。')
    if payload['action'] == 'SELL' and (held <= 0 or quantity > held):
        raise ValueError(f'可卖持仓为 {max(held,0):g} 张，请重新选择卖出数量。')
    if payload['action'] == 'BUY' and held < 0:
        raise ValueError('该合约存在空头持仓，请先在 IBKR 核对。')
    validate_exits(payload,increments)


def strategy_conflict(account):
    import ui_data
    current, trades, _, _ = ui_data.live_dashboard()
    if not current or current['config'].get('account') != account:
        return False
    return ((current['status'] not in ('stopped','failed') and 'SPX' in current['config'].get('symbols',[]))
            or any(trade['symbol']=='SPX' for trade in trades))


class ManualWorker:
    def __init__(self, port, account):
        from ib_insync import IB
        live_profile.endpoint(port,account)
        self.port, self.account = port, account
        settings=live_profile.defaults()
        if (settings.get('port'),settings.get('account'))!=(port,account):
            raise ValueError('手动账户与已保存的 Live 连接不一致，请重新核对。')
        self.funding_mode=settings.get('funding_mode','usd_cash')
        if self.funding_mode not in live_profile.FUNDING_MODES:
            raise ValueError('手动交易资金口径无效。')
        self.funding_quote=None
        self.ib = IB()
        self.ib.RequestTimeout = 10
        self.quotes = {}
        self.selected = None
        self.errors = []
        self.sync_at = 0
        self.display_orders = []
        self.order_display = OrderDisplay()

    def identity(self):
        live_profile.endpoint(self.port,self.account)
        if not self.ib.isConnected() or (self.ib.client.host,self.ib.client.port,self.ib.client.clientId) != (
                '127.0.0.1',self.port,book.CLIENT_ID):
            raise ValueError('交易连接已改变，请重新连接。')
        live_profile.account_identity(self.ib.managedAccounts(),self.account)

    def connect(self):
        self.ib.connect('127.0.0.1',self.port,clientId=book.CLIENT_ID,readonly=False,timeout=8)
        self.identity()
        self.ib.reqMarketDataType(1)
        self.ib.errorEvent += self.error
        # Pending orders from an earlier process are never replayed.
        for command in book.pending():
            book.finish(command['id'],'rejected','后台重新连接，请重新预览并确认操作。')
        self.completed=self.ib.reqCompletedOrders(apiOnly=True)
        self.sync()
        self.reconcile()

    def error(self, request_id, code, message, contract):
        if code not in (2104,2106,2107,2108,2158):
            self.errors = (self.errors+[f'IB {code}: {message}'])[-3:]

    def sync(self):
        self.identity()
        self.ib.reqPositions()
        # Other clients' trades in openTrades() are not kept synchronized.
        # Only the completed response is authoritative for external display rows.
        orders = self.ib.reqAllOpenOrders()
        self.ib.reqExecutions()
        self.display_orders = orders
        self.sync_at = monotonic()

    def watch(self, con_id):
        if con_id in self.quotes:
            return self.quotes[con_id]
        from ib_insync import Contract
        details = self.ib.reqContractDetails(Contract(conId=int(con_id),exchange='SMART'))
        if len(details) != 1:
            raise ValueError('无法唯一确认选中合约。')
        detail = details[0]
        contract = detail.contract
        contract_guard(contract,datetime.now(NY).date())
        contract.exchange = 'SMART'
        rules = []
        exchanges, ids = detail.validExchanges.split(','), detail.marketRuleIds.split(',')
        if 'SMART' in exchanges and len(ids) > exchanges.index('SMART'):
            rule_id = ids[exchanges.index('SMART')]
            if rule_id:
                rules = self.ib.reqMarketRule(int(rule_id)) or []
        increments = sorted((rule.lowEdge,rule.increment) for rule in rules)
        if not increments and detail.minTick > 0:
            increments = [(0.,detail.minTick)]
        if not increments:
            raise ValueError('券商未返回有效报价步长。')
        ticker = self.ib.reqMktData(contract)
        item = dict(contract=contract,ticker=ticker,increments=increments,last_used=monotonic(),
                    order_types={name.replace(' ','') for name in detail.orderTypes.split(',')})
        self.quotes[con_id] = item
        return item

    def position_size(self, con_id):
        return sum(position.position for position in self.ib.positions(self.account)
                   if position.contract.conId == con_id)

    def open_orders(self):
        return [trade for trade in self.ib.openTrades() if trade.order.account == self.account]

    def display_open_orders(self):
        external = [trade for trade in self.display_orders
                    if trade.order.account==self.account and trade.order.clientId!=book.CLIENT_ID
                    and not trade.isDone()]
        return external + [trade for trade in self.open_orders() if trade.order.clientId==book.CLIENT_ID]

    def fresh_quote(self, item):
        ticker = item['ticker']
        current = datetime.now(timezone.utc)
        prices = quote(ticker,current)
        if prices is not None:
            return prices
        # A zero bid is valid for cheap OTM options; users can still offer a limit.
        if (ticker.marketDataType==1 and ticker.time is not None
                and 0 <= (current-ticker.time).total_seconds() <= 15
                and ticker.bid==0 and math.isfinite(ticker.ask) and ticker.ask>0):
            return 0.,ticker.ask
        return None

    def funds(self):
        if getattr(self,'funding_mode','usd_cash')=='account_funds':
            from broker_funding import available_funds_usd
            funds,self.funding_quote=available_funds_usd(self.ib,self.account,getattr(self,'funding_quote',None))
            return funds
        values = self.ib.accountValues(self.account)
        cash_tags = ('CashBalance','TotalCashBalance','$LEDGER-CashBalance','$LEDGER-TotalCashBalance')
        cash = [float(value.value) for value in values if value.tag in cash_tags and value.currency=='USD']
        available = [float(value.value) for value in values if value.tag=='AvailableFunds' and value.currency=='USD']
        candidates = cash+available
        if not cash or not all(math.isfinite(value) for value in candidates):
            raise ValueError('尚未收到可核验的 USD 现金。')
        return max(0.,min(candidates))

    def check_funds(self, amount):
        reserved = 0.
        for trade in self.open_orders():
            if trade.order.action != 'BUY':
                continue
            multiplier = float(trade.contract.multiplier or 1)
            price = trade.order.lmtPrice
            if trade.order.orderType != 'LMT' or not math.isfinite(price) or price<=0:
                raise ValueError('账户有无法估算占用资金的买入挂单，请先在 IBKR 核对。')
            reserved += trade.orderStatus.remaining*(price*multiplier+2)
        if amount > self.funds()-reserved:
            label='账户可用资金（USD 折算）' if getattr(self,'funding_mode','usd_cash')=='account_funds' else 'USD 现金'
            raise ValueError(f'所选张数和限价超过当前可用{label}（含挂单预留及估算费用）。')

    def send(self, command):
        from ib_insync import LimitOrder
        payload = command['payload']
        self.identity()
        if payload['action']=='BUY' and payload.get('funding_mode','usd_cash')!=getattr(self,'funding_mode','usd_cash'):
            raise ValueError('资金口径与订单预览不一致，请重新预览后确认。')
        if strategy_conflict(self.account):
            raise ValueError('此账户 SPX 正由策略会话管理，请先结束并核对该会话。')
        item = self.watch(payload['con_id'])
        self.sync()
        contract = item['contract']
        if (payload.get('exits') or {}).get('stop_trigger') is not None and 'STPLMT' not in item.get('order_types',set()):
            raise ValueError('券商合约资料尚未确认支持止损限价单，整组订单未发送。')
        order_guard(payload,contract,item['increments'],self.position_size(contract.conId),
                    any(t.contract.conId==contract.conId for t in self.open_orders()),datetime.now(NY))
        if self.fresh_quote(item) is None:
            raise ValueError('报价已过期，请刷新盘口后重试。')
        order = LimitOrder(payload['action'],payload['quantity'],payload['limit'],account=self.account,
                           tif='DAY',outsideRth=False,orderRef='zhm:'+command['id'])
        if payload['action']=='BUY':
            self.check_funds(payload['quantity']*(payload['limit']*100+2))
            estimate = self.ib.whatIfOrder(contract,order)
            if estimate.warningText:
                raise ValueError('券商订单预检：'+estimate.warningText)
        # Persist intent before the one and only placeOrder call.
        self.identity()
        if strategy_conflict(self.account):
            raise ValueError('该账户已启动 SPX 策略会话，请重新核对。')
        age = (datetime.now(timezone.utc)-datetime.fromisoformat(command['created'])).total_seconds()
        if age > 15 or self.fresh_quote(item) is None:
            raise ValueError('订单预览处理超时或行情已过期，请重新确认。')
        order_guard(payload,contract,item['increments'],self.position_size(contract.conId),
                    any(t.contract.conId==contract.conId for t in self.open_orders()),datetime.now(NY))
        if payload['action']=='BUY':
            self.check_funds(payload['quantity']*(payload['limit']*100+2))
        if payload.get('exits'):
            self.send_bracket(command,contract)
            return
        book.finish(command['id'],'sending','已记录下单意图，等待券商回报。')
        try:
            trade = self.ib.placeOrder(contract,order)
            book.finish(command['id'],'working','已发送，等待券商确认。',self.trade_record(trade))
        except Exception:
            book.finish(command['id'],'unknown','发送结果未确认，请核对 IBKR。此订单不会自动重发。')
            raise

    def send_bracket(self, command, contract):
        legs=build_bracket(command['payload'],command['id'],self.ib.client.getReqId)
        book.prepare_bracket(command['id'],legs)
        try:
            for cid,payload,order in legs:
                trade=self.ib.placeOrder(contract,order)
                book.finish(cid,'working','关联单已提交，激活/成交以券商回报为准。',self.trade_record(trade))
        except Exception:
            # Do not transmit a staged remainder or retry any leg on reconnect.
            # Best-effort rollback is restricted to this newly authorized bracket.
            for cid,payload,order in legs:
                try:self.ib.cancelOrder(order)
                except Exception:pass
                book.finish(cid,'unknown','关联单发送中断，已尝试撤销本组；须核对 IBKR，禁止自动重发。',
                            dict(order_id=order.orderId,status='Unconfirmed'))
            raise

    def cancel(self, payload):
        matches = [trade for trade in self.open_orders() if trade.order.orderRef=='zhm:'+payload['order_command']
                   and trade.order.clientId==book.CLIENT_ID]
        if len(matches)!=1:
            raise ValueError('该订单已结束或无法确认归属，请刷新后核对。')
        trade = matches[0]
        if trade.order.permId<=0 or trade.orderStatus.status not in ('Submitted','PreSubmitted'):
            raise ValueError('等待券商确认当前订单状态后再撤单。')
        self.ib.cancelOrder(trade.order)

    def commands(self):
        for command in book.pending():
            try:
                age = (datetime.now(timezone.utc)-datetime.fromisoformat(command['created'])).total_seconds()
                if age>15:
                    raise ValueError('操作已超过 15 秒，请重新确认。')
                payload = command['payload']
                if (payload.get('account'),payload.get('port')) != (self.account,self.port):
                    raise ValueError('操作账户与已连接账户不一致。')
                if command['kind']=='watch':
                    self.watch(payload['con_id'])
                    self.selected = payload['con_id']
                    book.finish(command['id'],'done','报价已订阅。')
                elif command['kind']=='order':
                    self.send(command)
                elif command['kind']=='cancel':
                    self.identity()
                    self.cancel(payload)
                    book.finish(command['id'],'done','撤单请求已发送，等待原订单的券商终态。')
            except Exception as exc:
                # A transport failure after placeOrder remains unknown.
                if not any(row['id']==command['id'] for row in book.unresolved()):
                    book.finish(command['id'],'rejected',str(exc))
                self.errors = (self.errors+[str(exc)])[-3:]

    def trade_record(self, trade):
        fills = {fill.execution.execId:fill for fill in self.ib.fills()
                 if fill.execution.acctNumber==self.account
                 and fill.execution.orderRef==trade.order.orderRef
                 and fill.execution.permId==trade.order.permId}
        quantity = sum(fill.execution.shares for fill in fills.values())
        average = sum(fill.execution.shares*fill.execution.price for fill in fills.values())/quantity if quantity else None
        return dict(order_id=trade.order.orderId,perm_id=trade.order.permId,status=trade.orderStatus.status,
                    filled=quantity,remaining=max(0,trade.order.totalQuantity-quantity),average=average)

    def reconcile(self):
        trades = {trade.order.orderRef:trade for trade in [*getattr(self,'completed',[]),*self.ib.trades()]
                  if trade.order.account==self.account}
        for command in book.tracked_orders():
            if command['payload']['account']!=self.account:
                continue
            reference = 'zhm:'+command['id']
            trade = trades.get(reference)
            if trade is None:
                if command['state'] in ('filled','cancelled','rejected'):
                    continue
                # Executions may be the only evidence for a filled order after restart.
                fills = [fill for fill in self.ib.fills() if fill.execution.acctNumber==self.account
                         and fill.execution.orderRef==reference]
                unique = {fill.execution.execId:fill for fill in fills}.values()
                quantity = sum(fill.execution.shares for fill in unique)
                if quantity >= command['payload']['quantity']:
                    average = sum(fill.execution.shares*fill.execution.price for fill in unique)/quantity
                    book.finish(command['id'],'filled','券商成交已核对。',dict(filled=quantity,remaining=0,average=average,status='Filled'))
                else:
                    book.finish(command['id'],'unknown','券商回报尚未完整确认，请在 IBKR 核对挂单与成交。')
                continue
            record = self.trade_record(trade)
            status = record['status']
            state = 'working'
            if record['remaining']==0:
                state = 'filled'
            elif status in ('Cancelled','ApiCancelled'):
                state = 'cancelled'
            elif status=='Inactive':
                state = 'rejected'
            elif status=='Filled':
                state = 'unknown'
            book.finish(command['id'],state,f'{status} · 已成交 {record["filled"]:g} 张，剩余 {record["remaining"]:g} 张',record)

    def snapshot(self):
        positions = []
        held_ids = set()
        for position in self.ib.positions(self.account):
            contract = position.contract
            if contract.symbol!='SPX' or contract.tradingClass!='SPXW' or not position.position:
                continue
            held_ids.add(contract.conId)
            bid = ask = None
            if contract.lastTradeDateOrContractMonth == datetime.now(NY).strftime('%Y%m%d'):
                try:
                    item = self.watch(contract.conId)
                    prices = self.fresh_quote(item)
                    if prices:
                        bid,ask = prices
                except Exception as exc:
                    self.errors = (self.errors+[str(exc)])[-3:]
            positions.append(dict(con_id=contract.conId,expiry=contract.lastTradeDateOrContractMonth,
                                  strike=contract.strike,right=contract.right,quantity=position.position,
                                  average=position.avgCost/100,bid=bid,ask=ask,
                                  pnl=(bid*100-position.avgCost)*position.position if bid is not None else None))
        quotes = {}
        for con_id,item in list(self.quotes.items()):
            if con_id==self.selected or con_id in held_ids:
                item['last_used']=monotonic()
            elif monotonic()-item['last_used']>120:
                self.ib.cancelMktData(item['contract'])
                del self.quotes[con_id]
                continue
            prices = self.fresh_quote(item)
            contract = item['contract']
            quotes[str(con_id)] = dict(bid=prices[0] if prices else None,ask=prices[1] if prices else None,
                                      time=item['ticker'].time.isoformat() if prices else None,
                                      expiry=contract.lastTradeDateOrContractMonth,strike=contract.strike,
                                      right=contract.right,increments=item['increments'])
        display_trades = self.display_open_orders()
        orders = [dict(con_id=trade.contract.conId,right=trade.contract.right,strike=trade.contract.strike,
                       client_id=trade.order.clientId,
                       action=trade.order.action,quantity=trade.order.totalQuantity,limit=trade.order.lmtPrice
                       if math.isfinite(trade.order.lmtPrice) and trade.order.orderType in ('LMT','STP LMT') else None,
                       order_type=trade.order.orderType,parent_id=trade.order.parentId,
                       stop_trigger=trade.order.auxPrice if trade.order.orderType=='STP LMT' else None,
                       role=('止盈' if trade.order.orderRef.endswith('~tp') else '止损限价' if trade.order.orderRef.endswith('~sl') else '主单'),
                       owned=trade.order.clientId==book.CLIENT_ID and trade.order.orderRef.startswith('zhm:'),
                       command_id=trade.order.orderRef.removeprefix('zhm:'),**self.trade_record(trade))
                  for trade in display_trades if trade.contract.symbol=='SPX']
        statuses = {display_identity(dict(perm_id=t.order.permId,client_id=t.order.clientId,
                    order_id=t.order.orderId,command_id=t.order.orderRef.removeprefix('zhm:'),
                    con_id=t.contract.conId)):t.orderStatus.status
                    for t in self.ib.trades() if t.order.account==self.account}
        orders, recent_orders = self.order_display.update(orders,statuses,datetime.now(timezone.utc).timestamp())
        try:
            cash = self.funds()
            funding_error=''
        except (ValueError,TypeError,TimeoutError) as exc:
            cash = None
            funding_error=str(exc) or '账户可用资金读取超时。'
        book.publish(dict(connected=True,port=self.port,account=self.account,positions=positions,quotes=quotes,
                          orders=orders,recent_orders=recent_orders,order_display_version=1,
                          cash=cash,funding_mode=self.funding_mode,funding_error=funding_error,
                          conflict=strategy_conflict(self.account),errors=self.errors,bracket_version=BRACKET_VERSION,
                          bracket_alerts=self.bracket_alerts()))

    def bracket_alerts(self):
        tracked={row['id']:row for row in book.tracked_orders() if row['payload']['account']==self.account}
        alerts=[]
        for cid,parent in tracked.items():
            exits=parent['payload'].get('exits')
            if not exits:continue
            ids=[cid+suffix for key,suffix in [('take_profit','~tp'),('stop_limit','~sl')] if key in exits]
            children=[tracked.get(key) for key in ids]
            bought=parent['broker'].get('filled',0)
            sold=sum(child['broker'].get('filled',0) for child in children if child)
            still_buying=parent['state'] in ('sending','working','unknown')
            if not still_buying and bought<=sold:continue
            title=f'{parent["payload"]["strike"]:g} {parent["payload"]["right"]}'
            if bought>0 and parent['state']!='filled' and sold<bought:
                alerts.append(f'{title} 买入未全部成交；附属退出单可能尚未激活，请核对已成交持仓。')
            if any(child is None or child['state'] in ('rejected','cancelled','unknown') for child in children):
                alerts.append(f'{title} 附属退出单缺失、结束或未确认；不能视为已受完整保护，请核对 IBKR。')
        return alerts

    def run(self):
        try:
            self.connect()
            while self.ib.isConnected():
                self.ib.sleep(.5)
                self.commands()
                if monotonic()-self.sync_at>10:
                    self.sync()
                self.reconcile()
                self.snapshot()
        finally:
            self.ib.disconnect()
            book.publish(dict(connected=False,port=self.port,account=self.account,
                              message='手动交易连接已结束，请核对 IBKR 后重新连接。'))


def main():
    asyncio.set_event_loop(asyncio.new_event_loop())
    port,account=int(sys.argv[1]),sys.argv[2]
    live_profile.endpoint(port,account)
    book.initialize()
    with book.database_path().with_suffix('.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            ManualWorker(port,account).run()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            message = str(exc) or f'券商账户同步失败（{type(exc).__name__}），请重新连接核对。'
            book.publish(dict(connected=False,port=port,account=account,message=message))


if __name__=='__main__':
    main()
