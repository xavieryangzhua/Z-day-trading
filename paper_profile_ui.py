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
        st.caption('SPX平值合约超预算时，在有限范围内选择最近且价格合规的价外Call；QQQ和个股超预算也检查同一到期日最近24个价外Call。找不到合规合约就不买。')
    return caps


def capital_field(settings,namespace='paper_today'):
    value=st.number_input('策略初始本金（美元）',min_value=2000.,
        value=float(settings.get('initial_cash',3000.)),step=100.,format='%.2f',key=namespace+'_initial_cash')
    st.caption('独立新会话使用此本金，不修改IBKR账户余额。Mac连续账户仅在首次启动前可改本金，之后承接累计净盈亏；总净值低于2,000美元停止新增。')
    return value


def render(session,running):
    import shared_parameters
    next_revision=shared_parameters.refresh_widgets('paper_next',('paper_next_',))
    from trading_ui import paper_status,paper_run_log,paper_connection,paper_account_summary,paper_recent_fills,paper_other_reviews,display_time
    st.caption(f'今日纽约交易日：{datetime.now(NY).date()} · 同步本地script执行规则 · IBKR Paper真实报价与模拟成交')
    continuous=bool(session and session['config'].get('capital_series'))
    if continuous:
        st.caption(f"连续资金账户：首次本金{session['config'].get('capital_seed',3000.):,.2f}美元，本会话起始权益{session['config']['initial_cash']:,.2f}美元；承接已确认净盈亏，低于2,000美元保持停开仓。")
    else:
        st.caption('策略初始本金可在下方设置，权益低于2,000美元不再新增；已有会话的本金保持启动时的值。')
    st.caption('09:30–14:00 QQQ及个股，14:00–16:00仅SPX；收盘前1分钟清仓，半日市提前结束。')
    from paper_schedule import path as schedule_path,status as schedule_status
    if schedule_path('.json').exists():
        scheduled=schedule_status()
        with st.expander('Mac每日自动交易',expanded=False):
            st.write('后续自动启动：'+('已启用' if scheduled['enabled'] else '已暂停'))
            st.write(scheduled['message'])
            st.caption(f"当前自动计划首次本金：${scheduled['capital_seed']:,.2f}。在下方保存默认参数后，需在Mac程序点击「启用 / 更新默认参数」才会更新计划；连续账户启动后首次本金锁定。")
            st.caption('纽约09:15打开Gateway，09:25准备策略，09:30起交易；09:35后不补启动。参数使用Mac程序启用时的Paper默认快照。连续账户不重置本金；旧手动会话不计入连续资金。')
            st.caption('在Mac的Z-Day Paper程序中启用、暂停或更新参数。关闭窗口不停止后台；Gateway需重认证时请手动完成。')
    if (session['config'].get('allow_spx_multiple_entries',False) if running else profile.defaults().get('allow_spx_multiple_entries',True)):
        st.caption('SPX允许多笔持仓：新的完整分钟有有效信号时可再买，每分钟最多一笔；各笔独立止盈止损。沿用每笔数量规则、可用资金预留和总净值2,000美元底线，其他标的仍最多一笔。')
    else:
        st.info('SPX当前设置为最多一笔持仓；本地script修改并保存后可同步到Paper，新会话才生效。')
    if not running or session['config'].get('spx_prequote',False):
        st.caption('SPX选约预热由独立后台异步执行，最多缓存32份候选报价；信号出现后从缓存选约并复核最新价格。分钟边界12秒入场窗口保持，报价过期或预热未完成则跳过。')
    else:
        st.info('当前旧会话尚未启用SPX选约预热；停止并核对持仓后，启动新会话才生效。')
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
        next_capital=capital_field(next_settings,'paper_next')
        if st.button('保存下一会话本金'):
            try:
                profile.save_defaults({**next_settings,'initial_cash':next_capital},next_revision)
                st.success('下一会话本金已保存，当前会话未改变。Mac自动计划需另外更新；已启动的连续账户本金不可重设。')
            except ValueError as exc:st.error(str(exc))
        next_caps=price_cap_fields(next_settings,'paper_next','下一会话：每张期权买入价格上限')
        if st.button('保存下一会话价格上限'):
            try:
                next_settings['option_price_caps']=next_caps
                profile.save_defaults(next_settings,next_revision)
                st.success('下一会话的价格上限已保存；当前会话和已有订单未修改，也未重启交易。')
            except ValueError as exc:st.error(str(exc))
        return
    import shared_parameters
    shared_revision=shared_parameters.refresh_widgets('paper',('paper_execution_','paper_today_'))
    settings=profile.defaults()
    if not settings:
        st.info('请先在本地script交易保存默认参数。');return
    if shared_revision is None and st.button('从本地script默认参数重新同步'):
        try:
            profile.sync_local_defaults()
        except (ValueError,OSError) as exc:
            st.error('无法同步：'+str(exc));return
        for key in list(st.session_state):
            if key.startswith('paper_execution_') or key.startswith('paper_today_'):del st.session_state[key]
        st.rerun()
    st.caption('交易规则与本地script、Live共享；保存后供新会话使用，本金和账户资金口径独立。'+'日期始终使用今天；没有历史回放日期或行情补齐选项。RSI分批加仓未接入。')
    initial_cash=capital_field(settings)
    funding=st.selectbox('Paper账户资金口径',['usd_cash','account_funds'],
        index=1 if settings.get('funding_mode')=='account_funds' else 0,
        format_func=lambda k:'仅使用已确认的USD现金' if k=='usd_cash' else '账户可用资金（可涉及Paper模拟USD融资）',key='paper_today_funding')
    from strategy_settings_ui import render as strategy_fields
    values,pending=strategy_fields(settings,'paper_today')
    values.update(initial_cash=initial_cash,funding_mode=funding)
    selected=values['symbols'];expiry_settings=values['option_expiry']
    if st.button('保存为Paper默认参数',disabled=pending):
        try:
            profile.validate(profile.build(values,[]))
            profile.save_defaults(values,shared_revision);st.success('共享交易规则及Paper本金已保存，尚未启动。Mac自动计划需在程序中点击「启用 / 更新默认参数」；已启动连续账户的首次本金不可重设。')
        except ValueError as exc:st.error(str(exc))
    st.caption('标准100乘数、所选自然日范围内最近挂牌到期Call；SPX平值超预算可选预算内价外，QQQ及个股同样支持预算内价外Call。若范围内无合规到期日则跳过；不因报价太贵自动延长到期日。买入：买一/卖一有效时按卖一零偏移限价；卖出：止盈限价，其余退出市价。')
    st.caption('研究排名与仓位分档所用历史收益仍来自0DTE模型，尚非所选到期范围的历史验证。')
    check=book.store.HOME/f'paper-contract-check-{datetime.now(NY).date()}.json'
    if check.exists() and expiry_settings=={'min_days':0,'max_days':0}:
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
