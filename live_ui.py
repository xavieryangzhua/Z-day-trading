"""Live configuration and read-only monitoring; orders only via explicit controls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pandas as pd
import streamlit as st
import live_profile as profile
import shared_parameters
import ui_data


@st.cache_resource
def probe_pool():
    return ThreadPoolExecutor(max_workers=1,thread_name_prefix='live-readonly-probe')


def probe_status():
    future=st.session_state.get('live_probe_future')
    if future is not None:
        if not future.done():st.info('正在只读核对实盘账户，不下单。');return
        try:st.session_state['live_probe_result']=future.result()
        except Exception as exc:st.session_state['live_probe_result']={'connected':False,'message':str(exc)}
        del st.session_state['live_probe_future']
        st.rerun(scope='app')
    result=st.session_state.get('live_probe_result')
    if result:
        (st.success if result.get('connected') else st.error)(result.get('message','检查结束'))
        if result.get('connected'):
            cash=result.get('usd_cash')
            cash_label=f'${cash:,.2f}' if cash is not None else '未读取到'
            st.caption(f"检查时间 {result['time']} · USD现金 {cash_label} · 空仓且无挂单：{'是' if result['flat'] else '否'}；检查有效期60秒，启动时再次核对。")
            if result.get('funding_mode')=='account_funds':
                funds=result.get('available_funds_usd')
                st.caption(f'保证金账户可用资金（折算美元）：${funds:,.2f}；策略仍受设置的独立额度约束。' if funds is not None else '账户可用资金未核验。')
            import live_control
            problem=live_control.probe_problem(result,st.session_state.get('live_setup_port'),st.session_state.get('live_setup_account','').strip(),st.session_state.get('live_setup_funding','usd_cash'))
            if problem:st.warning(problem)


def status_panel(sid, polling=False):
    import daily_limits
    from trading_ui import paper_account_summary,paper_recent_fills,paper_position_controls,STATUS_LABELS,display_time
    from paper_logic import fresh_snapshot,position_pnl
    session,trades,_,commands=ui_data.live_dashboard(sid)
    if not session:return
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(session['heartbeat'])).total_seconds()
    healthy=session['status'] in ('running','stopping') and 0<=age<=90
    if polling and session['status'] in ('failed','stopped','needs_review'):st.rerun(scope='app')
    st.write(STATUS_LABELS.get(session['status'],session['status'])+' · '+session['message'])
    st.caption(f"Live会话 {sid} · 心跳{age:.0f}秒前 · 账户 {session['config']['account']}")
    st.caption(daily_limits.description(daily_limits.policy(session['config']['execution_settings'])))
    if session['status']=='needs_review' or (session['status'] in ('running','starting','stopping') and age>90):
        st.error('后台异常或持仓待核对；软件止损和网页平仓可能无法执行。请在IBKR实盘核对实际持仓和挂单，不能直接重启或重置账本。')
    elif session['status']=='failed':st.error(session['message'])
    totals=ui_data.paper_account_totals(session,ledger_path=profile.database_path())
    paper_account_summary(session,totals)
    book=profile.repository()
    if session['status'] in ('starting','running','stopping'):
        a,b=st.columns(2)
        if a.button('Live停止新增，继续管理持仓',key='live_stop_'+sid):book.control(sid,'stop');st.rerun(scope='app')
        if b.button('Live全部平仓并停止',key='live_flatten_'+sid,disabled=not healthy):book.control(sid,'flatten');st.rerun(scope='app')
    paper_recent_fills(session,totals,ledger_path=profile.database_path())
    if not trades:st.caption('本会话没有待处理订单或持仓。')
    for trade in trades:
        p=trade['payload']
        with st.container(border=True):
            st.write(f"{trade['symbol']} · {p.get('contract','等待选约')} · {STATUS_LABELS.get(trade['state'],trade['state'])}")
            combo=p.get('combo',{})
            st.caption(combo.get('buy',{}).get('name','')+' → '+combo.get('sell',{}).get('name',''))
            now=datetime.now(timezone.utc)
            bid=fresh_snapshot(p.get('bid'),p.get('quote_time'),now)
            spot=fresh_snapshot(p.get('underlying_price'),p.get('underlying_quote_time'),now)
            mark=position_pnl(p.get('orders',[]),bid,1.)
            money=lambda n:f'${n:,.2f}' if n is not None else '暂无新鲜报价'
            a,b,c,d=st.columns(4)
            a.metric('标的当前价',money(spot));b.metric('期权买一 / 单位',money(bid))
            c.metric('剩余张数',mark['remaining_quantity']);d.metric('整笔净盈亏估算',money(mark['total_profit_estimate']))
            st.caption('期权报价时间（纽约）：'+display_time(p.get('quote_time'))+'；未确认佣金每边每张暂估$1。')
            with st.expander('本笔执行参数'):st.json(p.get('execution_settings',{}))
            paper_position_controls(session,trade,healthy,True,repository=book)
    if commands:st.dataframe(pd.DataFrame(commands),hide_index=True,width='stretch')


def log_panel(sid):
    _,_,events,_=ui_data.live_dashboard(sid)
    st.subheader('Live运行日志')
    st.code('\n'.join(r['time']+'  '+r['message'] for r in reversed(events)) or '暂无日志',language=None)
    st.caption('显示最近50条；完整事件保存在独立实盘账本，后台文本日志位于 '+str(profile.runtime_dir()/'live-worker.log'))


def render():
    if st.session_state.pop('live_started',False):
        st.session_state.pop('live_confirmation',None);st.session_state.pop('live_history',None)
    st.info('LIVE 实盘 · 启动后会提交真实订单。配置和保存参数不会启动交易。')
    st.caption('与Paper复用信号、选约、仓位和逐笔退出；本地回放使用HV20合成模型，成交表现不等同实盘。')
    st.caption('09:30–14:00 QQQ及个股，14:00后SPX；只用完整分钟信号，收盘前1分钟清仓。持仓面板3秒刷新，日志10秒刷新；后台独立运行。')
    records=ui_data.live_sessions()
    latest=records[0] if records else None
    busy=bool(latest and latest['status'] not in ('stopped','failed'))
    if records:
        sid=st.selectbox('Live会话记录',[r['id'] for r in records],format_func=lambda key:next(
            r['created'][:19]+' · '+r['status'] for r in records if r['id']==key),key='live_history')
        polling=bool(sid==latest['id'] and latest['status'] in ('starting','running','stopping'))
        st.fragment(run_every='3s' if polling else None)(status_panel)(sid,polling)
        st.fragment(run_every='10s' if polling else None)(log_panel)(sid)
        with st.expander('会话参数快照'):st.json(ui_data.live_dashboard(sid)[0]['config']['execution_settings'])
    revision=shared_parameters.refresh_widgets('live',('live_setup_',))
    settings=profile.defaults()
    if not settings.get('symbols'):st.info('首次配置：请选择交易标的，并核对仓位与止盈止损。')
    st.subheader('下一实盘会话设置' if busy else '实盘配置')
    st.caption('交易规则在Paper、本地script和Live间共享；保存只影响后续新会话。实盘本金、连接和账户独立，当前会话不热更新。')
    cash=st.number_input('Live策略初始本金（美元）',min_value=2000.,value=float(settings.get('initial_cash',3000.)),step=100.,format='%.2f',key='live_setup_cash')
    st.caption('每个独立新会话按此额度计算仓位和盈亏；策略净值低于$2,000停止新增。实际买入同时受券商可用资金约束。')
    funding=st.selectbox('Live资金口径',profile.FUNDING_MODES,index=profile.FUNDING_MODES.index(settings.get('funding_mode','usd_cash')),
        format_func=lambda v:{'usd_cash':'仅使用 USD 现金','account_funds':'保证金账户可用资金（允许 USD 融资）'}[v],key='live_setup_funding')
    if funding=='account_funds':
        st.caption('按策略额度与 IBKR AvailableFunds 中较小者计算仓位；EUR 可用资金按实时 EUR/USD 折算，不再受 USD 现金余额限制。不自动换汇；可能产生美元借款及利息，订单仍须通过券商保证金检查。')
    else:
        st.caption('仅使用可核验 USD 现金，不自动换汇或融资。')
    ports=[None,*profile.PORTS]
    port=st.selectbox('Live连接方式',ports,index=ports.index(settings.get('port')),
        format_func=lambda p:{None:'尚未配置',4001:'本机IB Gateway · Live 4001',7496:'本机TWS · Live 7496'}[p],key='live_setup_port')
    account=st.text_input('指定实盘账户（U开头，不是DU）',value=settings.get('account',''),key='live_setup_account').strip()
    from strategy_settings_ui import render as strategy_fields
    rules,pending=strategy_fields(settings,'live_setup_rules')
    values={**rules,'initial_cash':cash,'port':port,'account':account,'funding_mode':funding}
    if st.button('保存共享交易规则与Live设置',disabled=pending):
        try:
            profile.save_defaults(values,revision)
            st.success('已保存。Paper、本地script和Live的新会话共用交易规则；没有启动实盘。')
        except (ValueError,OSError) as exc:st.error(str(exc))
    st.caption('买入按新鲜卖一限价，不保证成交；超预算可选同到期价外Call。止盈限价，其他退出市价；软件风控依赖电脑、Gateway及网络持续在线。')
    st.caption('研究排名及分档指标仍来自历史0DTE模型，未因允许其他到期日而自动重算。')
    if busy:
        st.info('已有运行中或待核对的Live会话，不能启动第二个。');return
    try:profile.endpoint(port,account);configured=True
    except ValueError:configured=False
    if st.button('只读检查Live连接',disabled=not configured or st.session_state.get('live_probe_future') is not None):
        import live_control
        st.session_state['live_probe_future']=probe_pool().submit(live_control.probe,port,account,funding)
        st.rerun()
    st.fragment(run_every='2s' if st.session_state.get('live_probe_future') is not None or st.session_state.get('live_probe_result') else None)(probe_status)()
    confirmation=st.text_input('启动确认：输入 LIVE 加空格及上述账户，例如 LIVE U1234567',key='live_confirmation')
    import live_control
    ready=configured and confirmation=='LIVE '+account and not live_control.probe_problem(st.session_state.get('live_probe_result'),port,account,funding)
    if st.button('启动真实 Live 交易',type='primary',disabled=pending or not ready):
        try:
            import live_control
            from paper_profile_ui import candidates
            choices=[c for c in candidates() if c['symbol'] in rules['symbols']]
            live_control.start(profile.build(values,choices,confirmation),st.session_state['live_probe_result'])
            st.session_state.pop('live_probe_result',None);st.session_state['live_started']=True
            st.rerun()
        except (ValueError,OSError) as exc:st.error(str(exc))
    if not configured:st.caption('尚未配置实盘连接，因此启动按钮保持禁用。')
