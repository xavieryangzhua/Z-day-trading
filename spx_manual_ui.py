"""User-confirmed manual SPX tickets and broker position/order views."""
import uuid
from datetime import datetime, timezone

import streamlit as st

import live_profile
import spx_manual_store as book
from spx_bracket import validate_exits, VERSION as BRACKET_VERSION
from paper_calendar import NY, session


def select_contract(contract, action='BUY'):
    selected = {key:contract[key] for key in ('con_id','expiry','strike','right')}
    selected.update(action=action,ticket_id=uuid.uuid4().hex)
    st.session_state['hm_selected'] = selected
    st.session_state.pop('hm_preview',None)
    snapshot,_ = book.read()
    if book.fresh(snapshot):
        try:
            book.enqueue('watch',dict(con_id=selected['con_id'],account=snapshot['account'],port=snapshot['port']))
        except (ValueError,OSError) as exc:
            st.session_state['hm_notice'] = str(exc)


@st.fragment(run_every=2)
def connection(settings):
    snapshot,_ = book.read()
    port,account=settings.get('port'),settings.get('account','')
    try:
        live_profile.endpoint(port,account)
    except ValueError:
        st.info('在 Live 页保存实盘连接方式与账户后，这里即可连接手动交易。')
        return
    good = book.fresh(snapshot) and (snapshot.get('account'),snapshot.get('port'))==(account,port)
    a,b = st.columns([3,1])
    funding=(' · 保证金可用资金 / 允许 USD 融资' if snapshot.get('funding_mode')=='account_funds'
             else ' · 仅 USD 现金') if good else ''
    a.caption(f'手动交易 · Live {account} · 本机 {port} · '+('已连接' if good else '待连接')+funding,
              help='点击行内按钮选约，预览后确认发送。手动仓位由你选择平仓时机。保证金资金按实时汇率折算 USD。')
    if b.button('连接账户 / 重新核对',key='hm_connect',disabled=good):
        try:
            st.session_state.pop('hm_requested',None)
            book.start(port,account)
            st.info('正在核对账户与持仓…')
        except (ValueError,OSError) as exc:
            st.error(str(exc))


def quote_valid(quotes):
    try:
        age = (datetime.now(timezone.utc)-datetime.fromisoformat(quotes['time'])).total_seconds()
        return 0 <= age <= 15 and quotes['bid'] is not None and quotes['ask'] is not None
    except (KeyError,TypeError,ValueError):
        return False


@st.fragment(run_every=2)
def ticket():
    selected = st.session_state.get('hm_selected')
    if not selected:
        return
    snapshot,_ = book.read()
    healthy = book.fresh(snapshot)
    quote = snapshot.get('quotes',{}).get(str(selected['con_id']),{}) if healthy else {}
    valid = quote_valid(quote)
    held = next((position['quantity'] for position in snapshot.get('positions',[])
                 if position['con_id']==selected['con_id']),0) if healthy else 0
    action = selected['action']
    side = 'Call' if selected['right']=='C' else 'Put'
    direction = '买入' if action=='BUY' else '卖出'
    title = f'{selected["expiry"]} · SPXW {selected["strike"]:g} {side}'
    with st.container(border=True):
        a,b = st.columns([4,1])
        a.subheader(direction+' · '+title)
        if b.button('关闭订单区',key='hm_close_ticket'):
            st.session_state.pop('hm_selected',None)
            st.session_state.pop('hm_preview',None)
            st.rerun(scope='app')
        if not healthy:
            st.info('连接手动账户后可查看盘口并预览订单。')
            return
        if str(selected['con_id']) not in snapshot.get('quotes',{}):
            # One request per selection/connection; a failed watch can be retried explicitly.
            key=(selected['ticket_id'],snapshot['account'],snapshot['port'])
            retry = st.button('重新读取选中盘口',key='hm_watch_retry')
            if st.session_state.get('hm_requested') != key or retry:
                try:
                    book.enqueue('watch',dict(con_id=selected['con_id'],account=snapshot['account'],port=snapshot['port']))
                    st.session_state['hm_requested']=key
                except (ValueError,OSError) as exc:
                    st.error(str(exc))
            st.info('正在读取选中合约的实时买卖价…')
            return
        a,b,c,d=st.columns(4)
        a.metric('买一 / 单位',f'{quote["bid"]:.2f}' if valid else '—')
        b.metric('卖一 / 单位',f'{quote["ask"]:.2f}' if valid else '—')
        c.metric('账户持仓',f'{held:g} 张')
        funding=snapshot.get('funding_mode','usd_cash')
        label='账户可用资金（USD折算）' if funding=='account_funds' else 'USD 可用现金'
        d.metric(label,f'$ {snapshot["cash"]:,.2f}' if snapshot.get('cash') is not None else '—')
        if funding=='account_funds':
            st.caption('按账户 AvailableFunds 核验资金，EUR 按实时汇率折算；不以 USD 现金余额限制买入。挂单和费用另行预留，订单仍需券商预检。手动单不套用自动策略的本金额度。')
        if snapshot.get('funding_error'):
            st.caption(snapshot['funding_error'])
        when = datetime.now(NY)
        span = session(when.date())
        market_open = bool(span and span[0] <= when < span[1])
        blocked = not valid or not market_open or snapshot.get('conflict',False) or (action=='SELL' and held<=0)
        if not market_open:
            st.caption('当前可选约和查看盘口。订单在纽约现金交易时段可提交。')
        if snapshot.get('conflict'):
            st.warning('该账户的 SPX 正由策略会话管理。结束并核对该会话后可使用手动订单。')
        if not valid:
            st.caption('等待新鲜实时盘口。')
        order_exists=any(order['con_id']==selected['con_id'] for order in snapshot.get('orders',[]))
        blocked = blocked or order_exists
        if order_exists:
            st.caption('该合约已有挂单，可在上方“当前挂单 / 撤单”查看或撤销剩余。')
        with st.form('hm_ticket_'+selected['ticket_id']):
            a,b = st.columns(2)
            count=a.number_input(direction+'张数',min_value=1,value=1,step=1,
                                 max_value=max(1,int(held)) if action=='SELL' else None)
            initial=quote.get('ask' if action=='BUY' else 'bid') or .05
            price_key='hm_limit_'+selected['ticket_id']
            if price_key not in st.session_state:
                st.session_state[price_key]=float(initial)
            limit=b.number_input('限价（美元 / 单位，1 张 = 100 单位）',min_value=.01,
                                 key=price_key,step=.05,format='%.2f')
            st.caption('DAY 限价单。买单按填写限价控制最高支付价，卖单按填写限价控制最低接受价。')
            exits={}
            if action=='BUY':
                with st.expander('买入附属单 · 限价止盈 / 止损限价',expanded=True):
                    tp_enabled=st.checkbox('附加限价卖出止盈',value=False)
                    tp=st.number_input('止盈卖出限价（美元 / 单位）',min_value=0.,value=0.,step=.05,format='%.2f')
                    sl_enabled=st.checkbox('附加止损限价卖出',value=False)
                    trigger=st.number_input('止损触发价（美元 / 单位）',min_value=0.,value=0.,step=.05,format='%.2f')
                    sl=st.number_input('止损卖出限价（美元 / 单位）',min_value=0.,value=0.,step=.05,format='%.2f')
                    st.caption('勾选后填写价格，未勾选项不发送。每张附属卖单张数与本次买入相同；均为 DAY。止损按期权买卖价触发，不是 SPX 指数点位。')
                    st.warning('止损限价单触发后只按限价或更好价格卖出；跳空跌过限价可能无法成交。买入主单未全部成交时，附属单可能仍未激活。')
                    if tp_enabled:exits['take_profit']=float(tp)
                    if sl_enabled:exits.update(stop_trigger=float(trigger),stop_limit=float(sl))
                    if snapshot.get('bracket_version',0)<BRACKET_VERSION:
                        st.caption('当前手动后台尚不支持关联单；可填写预览，更新连接后才能确认发送。')
            preview=st.form_submit_button('预览'+direction+'订单',disabled=not valid or snapshot.get('conflict',False))
        if preview:
            new_plan=dict(**{key:selected[key] for key in ('con_id','expiry','strike','right','action')},
                quantity=int(count),limit=float(limit),account=snapshot['account'],port=snapshot['port'],
                token=uuid.uuid4().hex,created=datetime.now(timezone.utc).isoformat(),ticket_id=selected['ticket_id'],funding_mode=funding)
            if exits:new_plan['exits']=exits
            st.session_state.pop('hm_preview',None)
            try:
                validate_exits(new_plan,quote.get('increments'))
                st.session_state['hm_preview']=new_plan
            except ValueError as exc:
                st.error(str(exc))
        plan=st.session_state.get('hm_preview')
        if plan and plan['ticket_id']==selected['ticket_id']:
            amount=plan['quantity']*plan['limit']*100
            st.write(f'**{plan["account"]} · {direction} {plan["quantity"]} 张 · 限价 $ {plan["limit"]:.2f}**')
            st.caption(f'{title} · 权利金合计 $ {amount:,.2f}，佣金另计。')
            attached=plan.get('exits',{})
            if attached:
                if 'take_profit' in attached:
                    st.write(f'附属止盈：SELL LMT · {plan["quantity"]} 张 · $ {attached["take_profit"]:.2f}')
                if 'stop_trigger' in attached:
                    st.write(f'附属止损：SELL STP LMT · {plan["quantity"]} 张 · 触发 $ {attached["stop_trigger"]:.2f} / 限价 $ {attached["stop_limit"]:.2f}')
                st.caption('买入与附属单一起发送。两张退出单使用 OCA 数量联动；券商确认激活前不视为已保护，止损限价不保证成交。')
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(plan['created'])).total_seconds()
            funding_changed=action=='BUY' and plan.get('funding_mode','usd_cash')!=funding
            if funding_changed:st.caption('资金口径已改变，请重新预览订单。')
            if age>60:
                st.caption('订单预览已过期，请重新预览。')
            unsupported=bool(attached) and snapshot.get('bracket_version',0)<BRACKET_VERSION
            label='确认发送买入及关联止盈止损单' if attached else '确认发送'+direction+'限价单'
            if st.button(label,key='hm_confirm_'+plan['token'],type='primary',
                         disabled=blocked or age>60 or funding_changed or unsupported or (action=='SELL' and plan['quantity']>held)):
                try:
                    book.enqueue('order',plan,plan['token'])
                    st.session_state.pop('hm_preview',None)
                    st.success('订单已排队。成交以“订单与成交”中的券商回报为准。')
                except (ValueError,OSError) as exc:
                    st.error(str(exc))


@st.fragment(run_every=2)
def active_orders():
    snapshot,commands=book.read()
    healthy=book.fresh(snapshot)
    orders=snapshot.get('orders',[])
    if healthy and not snapshot.get('order_display_version'):
        st.caption('挂单自动收起更新待手动后台重新连接后生效；外部订单旧状态请以 IBKR 为准。')
    for alert in snapshot.get('bracket_alerts',[]):
        st.warning(alert)
    if orders:
        active_count=sum(not o.get('display_finished') for o in orders)
        st.subheader(f'当前挂单 / 撤单（{active_count}）')
    if not healthy:
        st.caption('当前挂单 / 撤单：待核对账户；连接未就绪时不能撤单。')
    elif not orders:
        st.caption('当前挂单 / 撤单：0 · 无活动 SPX 挂单；历史回报见下方“订单与成交”。')
    if orders:
        st.caption('撤单只取消未成交部分，已成交部分仍是持仓。提交后须等待券商确认，期间仍可能成交。')
    pending={command['payload'].get('order_command') for command in commands
             if command['kind']=='cancel' and command['state']=='pending'}
    for row_index,order in enumerate(orders):
        with st.container(border=True):
            a,b=st.columns([3,1])
            side='Call' if order['right']=='C' else 'Put'
            direction='买入' if order['action']=='BUY' else '卖出'
            limit=f'$ {order["limit"]:.2f}' if order.get('limit') is not None else '—'
            a.write(f'**{order["strike"]:g} {side} · {direction} {order["quantity"]:g} 张 · 限价 {limit}**')
            finished=order.get('display_finished',False)
            if finished:
                a.caption(f'{order["status"]} · 10 秒后自动收起；成交与持仓以最新券商回报为准。')
            else:
                a.caption(f'{order["status"]} · 已成交 {order["filled"]:g} 张 / 剩余 {order["remaining"]:g} 张')
            if order.get('parent_id'):
                a.caption(f'附属{order.get("role", "卖单")} · {order.get("order_type", "")} · 主单 #{order["parent_id"]}；激活状态以 IBKR 为准。')
                if order.get('stop_trigger') is not None:
                    a.caption(f'止损触发价 $ {order["stop_trigger"]:.2f} · 卖出限价 {limit}；触发后可能不成交。')
                st.caption('撤销附属卖单不会平仓，可能取消该侧保护；请同时核对另一张退出单。')
            elif order['action']=='BUY' and order['filled']>0 and order['remaining']>0:
                st.warning('买入仅部分成交：附属卖单可能仍在等待主单全部成交，请核对 IBKR 激活状态。')
            waiting=order['status']=='PendingCancel' or order['command_id'] in pending
            allowed=(healthy and not finished and order['owned'] and order.get('perm_id',0)>0
                     and order['status'] in ('Submitted','PreSubmitted') and order['remaining']>0 and not waiting)
            label='已结束挂单' if finished else '撤单处理中…' if waiting else f'撤单（剩余 {order["remaining"]:g} 张）'
            # External orders can all have empty orderRef and API orderId=0.
            # permId identifies the broker order; the row suffix also handles
            # incomplete/duplicate broker snapshots without crashing the page.
            button_key=f'hm_cancel_{order["command_id"]}_{order.get("order_id", "")}_{order.get("perm_id", 0)}_{row_index}'
            if b.button(label,key=button_key,disabled=not allowed):
                try:
                    book.enqueue('cancel',dict(order_command=order['command_id'],account=snapshot['account'],port=snapshot['port']))
                    st.rerun(scope='fragment')
                except (ValueError,OSError) as exc:
                    st.error(str(exc))
            if finished:
                pass
            elif not order['owned']:
                st.caption('此订单由 IBKR 或其他策略提交，请到原下单入口撤单。')
            elif waiting:
                st.info('已申请撤单，等待券商确认；尚未确认撤销。')
            elif healthy and not allowed:
                st.caption('等待券商确认订单状态后可撤单。')


@st.fragment(run_every=2)
def positions_and_orders():
    snapshot,commands=book.read()
    healthy=book.fresh(snapshot)
    if st.session_state.pop('hm_notice',None):
        st.info('选约后请在订单区核对连接和报价。')
    if not snapshot:
        st.caption('连接手动账户后显示 SPXW 持仓、挂单和成交。')
        return
    st.subheader('SPXW 账户持仓')
    if not healthy:
        st.warning(snapshot.get('message','手动连接未更新。请重新核对连接。'))
    if snapshot.get('conflict'):
        st.info('策略会话正在管理此账户的 SPX，手动订单暂不可提交。')
    positions=snapshot.get('positions',[])
    if healthy and not positions:
        st.caption('当前账户没有 SPXW 持仓。')
    for position in positions:
        with st.container(border=True):
            side='Call' if position['right']=='C' else 'Put'
            st.write(f'**{position["expiry"]} · {position["strike"]:g} {side} · {position["quantity"]:g} 张**')
            a,b,c,d=st.columns([1,1,1,1])
            a.metric('持仓均价 / 单位',f'$ {position["average"]:.2f}')
            b.metric('当前买一',f'$ {position["bid"]:.2f}' if healthy and position.get('bid') is not None else '—')
            c.metric('按买一估算浮盈亏',f'$ {position["pnl"]:,.2f}' if healthy and position.get('pnl') is not None else '—')
            if d.button('卖出 / 选择张数',key='hm_sell_'+str(position['con_id']),disabled=not healthy
                        or snapshot.get('conflict',False) or position['quantity']<=0
                        or position['expiry']!=datetime.now(NY).strftime('%Y%m%d')):
                select_contract(position,'SELL')
                st.rerun(scope='app')
    if positions:
        st.caption('均价采用券商持仓成本。浮盈亏按当前买一估算，卖出佣金另计。')
    with st.expander('订单与成交 · 最近20条回报'):
        if snapshot.get('recent_orders'):
            st.caption('本次连接最近结束的挂单；“不再挂单”仅表示已不在券商活动列表，不等于已确认撤销。')
            st.dataframe([{'核对时间':o['finished_at'],'合约':f'{o["strike"]:g} {o["right"]}',
                           '方向':o['action'],'张数':o['quantity'],'状态':o['status']}
                          for o in snapshot['recent_orders']],hide_index=True,width='stretch')
        if commands:
            rows=[]
            for command in commands[:20]:
                payload=command['payload']
                rows.append({'时间':command['created'],'操作':command['kind'],'用途':{'take_profit':'止盈','stop_limit':'止损限价'}.get(payload.get('role'),'主单'),
                             '合约':f'{payload.get("strike","")} {payload.get("right","")}',
                             '方向':payload.get('action',''),'张数':payload.get('quantity'),
                             '限价':payload.get('limit'),'止损触发价':payload.get('stop_trigger'),'状态':command['state'],'券商回报':command['result'],
                             '成交均价':command['broker'].get('average')})
            st.dataframe(rows,hide_index=True,width='stretch',height=240)
        else:
            st.caption('暂无订单回报。')
    for error in snapshot.get('errors',[]):
        st.caption(error)
