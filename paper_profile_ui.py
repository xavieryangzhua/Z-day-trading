"""Today's Paper setup, sharing local-script controls without historical dates."""
from datetime import datetime
import copy
import json

import pandas as pd
import streamlit as st

import paper_profile as profile
import paper_store as book
import replay_parameters
import replay_preferences
import replay_settings_ui
from replay_data import NY, SYMBOLS


@st.cache_data(ttl=30,show_spinner=False)
def candidates():
    return book.candidates(profile.PROFILE)


def price_cap_fields(settings,namespace='paper_today',title='每张期权的买入价格上限'):
    caps={}
    with st.expander(title,expanded=True):
        st.caption('美元/张＝期权报价×100，不含手续费；买入卖一价与按最小跳动取整后的买入限价都必须严格小于上限。SPX最高400，恰好400不买；其他标的填0表示不另设价格上限。')
        columns=st.columns(4);saved=profile.price_caps(settings)
        for i,s in enumerate(SYMBOLS):
            value=columns[i%4].number_input(s+' 权利金上限（美元/张，严格小于）',min_value=1. if s=='SPX' else 0.,
                max_value=400. if s=='SPX' else 100000.,value=float(saved.get(s,0)),step=10.,key=namespace+'_price_cap_'+s)
            if value:caps[s]=value
        st.caption('SPX平值合约超预算时，在有限范围内选择最近且价格合规的价外Call；启用预算内价外选约时，QQQ和个股也检查同一到期日最近24个价外Call。找不到合规合约就不买。')
    return caps


def render(session,running):
    from trading_ui import paper_status,paper_run_log,paper_connection,paper_account_summary,paper_recent_fills,paper_other_reviews,display_time
    st.caption(f'今日纽约交易日：{datetime.now(NY).date()} · 同步本地script执行规则 · IBKR Paper真实报价与模拟成交')
    st.caption('独立策略额度3,000美元，权益低于2,000美元不再新增；09:30–14:00 QQQ及个股，14:00–16:00仅SPX；收盘前1分钟清仓。')
    st.caption('持仓估值每3秒刷新，运行日志独立每10秒刷新；可手动止盈／止损，或临时修改本笔自动阈值。后台约每0.5秒循环检查软件风控（并非固定响应时限），持仓心跳每30秒记入日志。')
    st.button('刷新状态')
    if running:
        st.fragment(run_every='3s')(paper_status)(True,show_log=False)
        st.fragment(run_every='10s')(paper_run_log)(True)
    elif session:
        import ui_data
        st.caption('最近Paper会话 · '+display_time(session['created'])+'（纽约时间）')
        paper_other_reviews(session)
        totals=ui_data.paper_account_totals(session)
        paper_account_summary(session,totals)
        paper_recent_fills(session,totals)
        with st.expander('上次Paper会话（历史快照）',expanded=session['status'] in ('failed','needs_review')):
            paper_status(False,account_view=False)
    st.fragment(run_every='2s' if st.session_state.get('paper_probe_future') is not None else None)(paper_connection)()
    if running:
        st.info('当前会话使用启动时冻结的参数；停止新增并平仓后才能切换配置。')
        if 'SPX' in session['config']['symbols'] and 'option_price_caps' not in session['config']['execution_settings']:
            st.warning('当前旧会话尚未启用每张价格上限，SPX仍按原平值方式选约。新的严格小于400美元限制和参数需在新会话中生效。')
        with st.expander('当前会话参数'):st.json(session['config']['execution_settings'])
        next_settings=profile.defaults() or copy.deepcopy(session['config']['execution_settings'])
        next_caps=price_cap_fields(next_settings,'paper_next','下一会话：每张期权买入价格上限')
        if st.button('保存下一会话价格上限'):
            try:
                next_settings['option_price_caps']=next_caps
                profile.save_defaults(next_settings)
                st.success('下一会话的价格上限已保存；当前会话和已有订单未修改，也未重启交易。')
            except ValueError as exc:st.error(str(exc))
        return
    previous=session['config'] if session else {}
    retry=bool(session and session['status']=='failed' and profile.is_profile(previous) and
               previous.get('trade_date')==datetime.now(NY).date().isoformat() and
               st.session_state.get('paper_retry_skip')!=session['id'])
    settings=copy.deepcopy(previous['execution_settings']) if retry else profile.defaults()
    if retry:settings['funding_mode']=previous.get('funding_mode','usd_cash')
    if not settings:
        st.info('请先在本地script交易保存默认参数。');return
    if st.button('从本地script默认参数重新同步'):
        resynced=replay_preferences.load()
        resynced['option_price_caps']=profile.price_caps(settings)
        resynced['funding_mode']=settings.get('funding_mode','usd_cash')
        profile.save_defaults(resynced)
        if session:st.session_state['paper_retry_skip']=session['id']
        for key in list(st.session_state):
            if key.startswith('paper_execution_') or key.startswith('paper_today_'):del st.session_state[key]
        st.rerun()
    st.caption(('已保留今天上次失败会话的参数，可核对后重新启动。' if retry else '已载入本地script同步参数，可直接修改后保存为Paper默认参数。')+'日期始终使用今天；没有历史回放日期或行情补齐选项。RSI分批加仓未接入。')
    morning=st.multiselect('上午交易标的',list(SYMBOLS[:-1]),default=[s for s in settings.get('symbols',SYMBOLS) if s!='SPX'],key='paper_today_symbols')
    spx=st.checkbox('14:00后交易SPX',value='SPX' in settings.get('symbols',SYMBOLS),key='paper_today_spx')
    selected=[*morning,*(['SPX'] if spx else [])]
    funding=st.selectbox('Paper账户资金口径',['usd_cash','account_funds'],
        index=1 if settings.get('funding_mode')=='account_funds' else 0,
        format_func=lambda k:'仅使用已确认的USD现金' if k=='usd_cash' else '账户可用资金（可涉及Paper模拟USD融资）',key='paper_today_funding')
    st.caption('两种口径都只给本策略分配3,000美元；EUR账户可用资金需用新鲜EUR/USD报价换算，不使用固定汇率。')
    funding_check=book.store.HOME/f'paper-funding-check-{datetime.now(NY).date()}.json'
    if funding_check.exists():
        checked=json.loads(funding_check.read_text())
        if funding=='usd_cash' and not checked.get('usd_cash_verified'):
            st.warning('今日只读预检未确认USD现金，仅返回'+ '/'.join(checked.get('base_currencies',[]))+
                       '账户现金。当前资金口径会在无法核验USD时阻止新增；如使用Paper账户可用资金，请切换上方口径。预检时间：'+checked['checked_at'])
    st.subheader('总体止盈止损')
    units=['期权报价涨跌幅（%）','整笔净盈亏（美元，手续费未确认时估算）']
    unit=st.radio('止盈止损口径',units,index=0 if settings.get('threshold_mode','percent')=='percent' else 1,horizontal=True,key='paper_today_unit')
    a,b=st.columns(2)
    tp_on=a.checkbox('启用止盈',value=settings.get('take_profit') is not None,key='paper_today_tp_on')
    tp=a.number_input('盈利达到（所选单位）',min_value=.01,value=float(settings.get('take_profit') or 25.),step=1.,key='paper_today_tp')
    sl_on=b.checkbox('启用止损',value=settings.get('stop_loss') is not None,key='paper_today_sl_on')
    sl=b.number_input('亏损达到（正数，所选单位）',min_value=.01,value=float(settings.get('stop_loss') or 20.),step=1.,key='paper_today_sl')
    strategy=st.checkbox('保留组合原卖出规则，先触发者生效',value=settings.get('strategy_exit',True),key='paper_today_strategy')
    exempt=st.multiselect('不执行总体止损的固定持有方法',[3,5,10,15,30],default=settings.get('stop_loss_exempt_fixed_minutes',[]),format_func=lambda n:f'固定持有{n}分钟',key='paper_today_exempt')
    caps={}
    with st.expander('每个标的的单笔张数上限',expanded=True):
        st.caption('0表示不加额外上限；最终仍受3,000美元策略现金额度约束。')
        columns=st.columns(4)
        for i,s in enumerate(SYMBOLS):
            value=columns[i%4].number_input(s+' 每笔上限（张）',min_value=0,value=settings.get('symbol_quantity_caps',{}).get(s,0),step=1,key='paper_today_cap_'+s)
            if value:caps[s]=int(value)
    price_caps=price_cap_fields(settings)
    quantity,use_specific,overrides,pending=replay_settings_ui.render(selected,settings,namespace='paper_execution')
    values=dict(symbols=selected,funding_mode=funding,threshold_mode='percent' if unit==units[0] else 'dollars',
        take_profit=tp if tp_on else None,stop_loss=sl if sl_on else None,strategy_exit=strategy,
        stop_loss_exempt_fixed_minutes=exempt,symbol_quantity_caps=caps,quantity_policy=quantity,
        option_price_caps=price_caps,
        use_specific_exits=use_specific,execution_overrides=overrides)
    if st.button('保存为Paper默认参数',disabled=pending):
        try:
            profile.validate(profile.build(values,[]))
            profile.save_defaults(values);st.success('Paper默认参数已保存，尚未启动。')
        except ValueError as exc:st.error(str(exc))
    st.caption('标准100乘数、当天上市到期Call；SPX平值超预算可选预算内价外，其他标的保持平值。若当天无0DTE则跳过。买入：买一/卖一有效时按卖一零偏移限价；卖出：止盈限价，其余退出市价。')
    check=book.store.HOME/f'paper-contract-check-{datetime.now(NY).date()}.json'
    if check.exists():
        unavailable=[r['symbol'] for r in json.loads(check.read_text()) if r['symbol'] in selected and not r['today_0dte_available']]
        if unavailable:st.info('今日只读合约预检快照：'+ '、'.join(unavailable)+'没有符合规则的0DTE合约，将跳过；启动时再次核对。')
    st.caption('按限价和每张往返2美元估算费预留额度；资金和美元风控在佣金回报前用估算值，最终盈亏使用IBKR实际成交及佣金。部分买入成交会撤销余单，按已成交张数管理；不会使用整个Paper账户余额满仓。')
    st.caption('打开本页不启动。点击下方按钮后，独立后台只监测今日实时信号；不会补追启动之前的买点。')
    try:
        choices=[c for c in candidates() if c['symbol'] in selected]
    except (ValueError,OSError) as exc:
        st.error('无法读取当前组合：'+str(exc));return
    with st.expander('本次组合清单摘要'):
        st.dataframe(pd.DataFrame([{'标的':s,'可用组合数':sum(c['symbol']==s for c in choices)} for s in selected]),hide_index=True,width='stretch')
        st.caption('与本地回放相同的保留组合及排序；分档门槛在信号触发后决定是否买入及张数。')
    if st.button('启动 IBKR Paper',type='primary',disabled=pending or not choices):
        try:
            import paper_control
            config=profile.build(values,choices)
            paper_control.start(config);st.rerun()
        except (ValueError,OSError) as exc:st.error(str(exc))
