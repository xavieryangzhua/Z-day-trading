"""Trading workspace. Broker execution is enabled only through the paper service."""
import json
from datetime import datetime, timezone

import pandas as pd
import streamlit as st
import store
import ui_data

STATUS_LABELS = {'starting': '启动中', 'running': '运行中', 'stopping': '停止新增中',
                 'stopped': '已停止', 'failed': '失败', 'needs_review': '待核对',
                 'reserved': '待提交', 'entry_pending': '买入待成交', 'exit_submitting': '卖出提交中', 'exit_pending': '卖出待成交',
                 'open': '持仓中', 'closed': '已平仓', 'cancelled': '已撤单', 'rejected': '已拒绝'}
EVENT_LABELS = {'buy': '模拟买入', 'sell': '模拟平仓', 'feed_error': '行情异常',
                'created': '账户建立', 'paused': '已暂停'}


def display_time(value):
    if not value:
        return '—'
    try:
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is not None:
            return stamp.astimezone(ui_data.NY).strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        pass
    return str(value)


@st.cache_resource
def probe_executor():
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix='paper-probe')


def paper_connection():
    import paper_control
    future = st.session_state.get('paper_probe_future')
    pending = future is not None and not future.done()
    if future is not None and future.done():
        try:
            st.session_state['paper_probe'] = future.result()
        except Exception as exc:
            st.session_state['paper_probe'] = {'connected': False, 'message': str(exc)}
        del st.session_state['paper_probe_future']
        st.rerun()
    if st.button('检查 Paper 连接', disabled=pending):
        st.session_state['paper_probe_future'] = probe_executor().submit(paper_control.probe)
        st.rerun()
    if pending:
        st.info('正在检查连接，状态区继续刷新…')
    probe = st.session_state.get('paper_probe')
    if probe:
        if probe['connected']:
            st.success(probe['message'])
        else:
            st.error(probe['message'])
        st.caption('连接检查快照 · ' + probe.get('time', '时间未提供'))
        if probe.get('portfolio'):
            st.dataframe(pd.DataFrame(probe['portfolio']).rename(columns={
                'symbol': '标的', 'contract': '合约', 'quantity': '数量',
                'market_price': '估值报价', 'unrealized_pnl': '未实现盈亏 ($)'}), hide_index=True, width='stretch')
    st.caption('本机 IB Gateway Paper · 端口4002 · 点击检查只读取连接与账户快照')


def select_local_account(key):
    accounts = ui_data.local_accounts()
    if not accounts:
        st.info('暂无本地模拟账户。打开此页面不会创建账户或启动脚本。')
        return None
    return st.selectbox('本地模拟账户', accounts, format_func=lambda p: p.stem, key=key)


def render_results():
    from zoneinfo import ZoneInfo
    source = st.radio('结果来源', ['IBKR Paper', '历史回放', 'Live 实盘'], horizontal=True)
    if source == '历史回放':
        import replay_ui
        replay_ui.render_results()
        return
    day = st.date_input('交易日（纽约时间）', value=datetime.now(ZoneInfo('America/New_York')).date())
    st.button('刷新结果')
    st.caption('各账户独立展示；历史研究回测位于「数据库」。此页按需读取，不自动刷新。')
    if source == 'Live 实盘':
        st.info('Live 实盘历史 · 仅显示本程序独立实盘账本中的记录，不混入Paper或历史回放；查看不会连接券商或启动交易。')
    import paper_store
    render_profit_history(paper_store, day, source='live' if source == 'Live 实盘' else 'paper')


def render_local():
    mode = st.radio('本地模式', ['历史回放', '实时脚本账户监控'], horizontal=True)
    if mode == '历史回放':
        import replay_ui
        replay_ui.render_setup()
        return
    st.caption('本地模拟 · 读取真实标的行情，使用合成期权估值 · 不向 IBKR 提交订单')
    path = select_local_account('monitor_local_account')
    if path:
        auto = st.toggle('每10秒刷新状态', value=False)
        @st.fragment(run_every='10s' if auto else None)
        def monitor():
            st.button('刷新本地状态')
            state, events = ui_data.local_snapshot(path)
            if not state:
                st.info('账户中尚无状态记录。')
                return
            positions = state.get('positions', {})
            marks = state.get('last_marks', {})
            complete = all(s in marks for s in positions)
            equity = state['cash'] + sum(marks[s]['value'] * p['quantity'] for s, p in positions.items() if s in marks)
            a, b, c, d = st.columns(4)
            a.metric('现金', f"${state['cash']:,.2f}")
            b.metric('最近估值权益', f'${equity:,.2f}' if complete else '估值不完整')
            c.metric('已实现净盈亏', f"${state.get('realized', 0):+,.2f}")
            d.metric('持仓标的数', len(positions))
            st.caption(f"账户：{path.name} · 已平仓 {state.get('closed', 0)} 笔 · 已保存快照，不代表脚本当前在线")
            st.caption('脚本运行状态未核验；以下估值以各持仓保存时间为准，过期报价不当作实时权益。')
            rows = []
            for symbol, p in positions.items():
                mark = marks.get(symbol, {})
                rows.append({'标的': symbol, '数量': p['quantity'], '入场时间（纽约）': display_time(p.get('entry_time')),
                    '入场权利金 ($/张)': p.get('cost'), '最近估值 ($/张)': mark.get('value'),
                    '估值时间（纽约）': display_time(mark.get('time')), '买入想法': p.get('combo', {}).get('buy', {}).get('name'),
                    '卖出方法': p.get('combo', {}).get('sell', {}).get('name')})
            if rows:
                st.dataframe(pd.DataFrame(rows), hide_index=True, width='stretch')
            else:
                st.info('保存的账户快照中没有持仓。')
            st.subheader('最近事件')
            if events:
                st.dataframe(pd.DataFrame([{'时间（纽约）': display_time(e['time']), '事件': EVENT_LABELS.get(e['kind'], e['kind']),
                    '标的': e['payload'].get('symbol', '—'), '净盈亏 ($)': e['payload'].get('profit'),
                    '说明': e['payload'].get('reason') or e['payload'].get('error', '')} for e in events]), hide_index=True, width='stretch',
                    column_config={'净盈亏 ($)': st.column_config.NumberColumn(format='%.2f')})
                st.caption('最多显示最近30条事件；旧脚本的完整记录仍保存在原账户数据库中。')
        monitor()
    with st.expander('本地脚本与运行说明'):
        st.write('`scripts/run_local_sim.py`：本地实时行情模拟。`start_local_sim.command`：本机启动入口。')
        st.write('本页面只读展示已有账户，不会启动、停止或重置脚本。详细规则见项目 LOCAL_SIM.md。')


def database_rows():
    folder = store.ROOT / 'data/external/ibkr'
    rows = []
    for manifest in sorted(folder.glob('*/sources.json')):
        for source in json.loads(manifest.read_text()):
            rows.append({'标的': source['symbol'], '开始': source['first_bar'][:10],
                         '结束': source['last_bar'][:10], '交易日': source['days'],
                         '分钟K线': source['rows'], '来源': 'IBKR'})
    return rows


def render(page):
    st.title(page)
    if page == '行情数据':
        rows = database_rows()
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width='stretch')
        else:
            st.info('暂无行情数据库。')
        st.caption('1分钟正常交易时段数据；历史研究结果在「结果」「排名」和「个股排名」。')
    elif page == 'Live 交易':
        from live_ui import render as render_live
        render_live()
    elif page == '模拟交易结果':
        render_results()
    elif page == '本地 script 交易':
        render_local()
    else:
        from importlib.util import find_spec
        if any(find_spec(name) is None for name in ('paper_control', 'paper_store', 'paper_worker')):
            st.info('Paper交易程序仅在本地运行，请在本机网页查看和操作。')
            return
        render_paper()


@st.cache_data(ttl=30)
def eligible():
    import paper_store
    return paper_store.candidates()


def render_paper():
    import paper_store as book
    import paper_control
    if st.session_state.get('paper_notice'):
        st.warning(st.session_state.pop('paper_notice'))
    session = ui_data.paper_session()
    import paper_recovery_ui
    st.fragment(run_every='2s')(paper_recovery_ui.render)()
    paper_market_status()
    cfg = session['config'] if session else {}
    running = bool(session and session['status'] not in ('stopped', 'failed'))
    import paper_profile,replay_preferences
    default_profile=paper_profile.is_profile(cfg) if running else bool(replay_preferences.path().exists() or (store.HOME/'paper-defaults.json').exists())
    mode=st.radio('Paper配置方案',['同步本地script参数','原单张方案'],index=0 if default_profile else 1,horizontal=True,disabled=running)
    if mode=='同步本地script参数':
        import paper_profile_ui
        paper_profile_ui.render(session,running)
        return
    st.caption('IBKR Paper · 仅模拟账户 · 当日到期Call · 每次1张')
    st.button('刷新状态')
    st.fragment(run_every='3s' if running else None)(paper_status)(running,show_log=False)
    st.fragment(run_every='10s' if running else None)(paper_run_log)(running)
    st.fragment(run_every='2s' if st.session_state.get('paper_probe_future') is not None else None)(paper_connection)()
    if not st.toggle('查看交易参数' if running else '配置新会话', key='paper_config_open'):
        return
    if running:
        combos = cfg.get('combos', [])
    else:
        try:
            with st.spinner('读取有效研究组合…'):
                combos = eligible()
        except Exception as exc:
            st.error(f'无法读取组合：{exc}')
            return
    with st.expander('交易参数 · 新会话生效',expanded=not running):
        if running:st.info('当前会话保持原参数。停止新增并等已有持仓平仓后，可用新参数启动。')
        with st.form('paper_settings'):
            symbols=st.multiselect('交易标的',list(book.SYMBOLS),default=cfg.get('symbols',['SPX']),disabled=running)
            mode=st.radio('买入方式',['策略自动触发','仅手动买入'],index=0 if cfg.get('auto_trade',True) else 1,horizontal=True,disabled=running)
            strike=st.selectbox('合约选择',['OTM_BUDGET','ATM'],index=0 if cfg.get('strike','OTM_BUDGET')=='OTM_BUDGET' else 1,format_func=lambda x:'价外Call · 按权利金预算（仅SPX）' if x=='OTM_BUDGET' else '最接近平值Call',disabled=running)
            a,b=st.columns(2)
            lower=a.number_input('最低权利金（美元/张）',min_value=1.,max_value=400.,value=float(cfg.get('min_premium',300)),step=10.,disabled=running)
            upper=b.number_input('最高权利金（美元/张，不含手续费）',min_value=1.,max_value=400.,value=float(cfg.get('max_premium',400)),step=10.,disabled=running)
            entry=a.selectbox('买入订单',['LMT','MKT'],index=0 if cfg.get('entry_type','LMT')=='LMT' else 1,disabled=running)
            exit_type=b.selectbox('卖出订单',['MKT','LMT'],index=0 if cfg.get('exit_type','MKT')=='MKT' else 1,disabled=running)
            entry_offset=a.number_input('买入限价偏移（美元/单位）',0.,1.,float(cfg.get('entry_offset',0)),.01,disabled=running)
            exit_offset=b.number_input('卖出限价偏移（美元/单位）',0.,1.,float(cfg.get('exit_offset',0)),.01,disabled=running)
            tif=a.selectbox('买入有效期',['DAY','IOC'],index=0 if cfg.get('tif','DAY')=='DAY' else 1,disabled=running)
            tp_on=b.checkbox('成交后挂止盈单',value=cfg.get('take_profit',.25) is not None,disabled=running)
            tp=b.number_input('止盈涨幅（%）',1.,500.,float((cfg.get('take_profit') or .25)*100),1.,disabled=running)
            sl_on=a.checkbox('启用软件止损',value=cfg.get('stop_loss',.25) is not None,disabled=running)
            sl_mode=a.selectbox('止损模式',['fixed','historical'],index=1 if cfg.get('stop_loss_mode')=='historical' else 0,format_func=lambda x:'固定比例' if x=='fixed' else '该组合历史最大单笔浮亏（报价）',disabled=running)
            sl=a.number_input('固定止损跌幅（%）',1.,99.,float((cfg.get('stop_loss') or .25)*100),1.,disabled=running)
            st.caption('历史模式使用启动前已完成回测的最大单笔期权报价跌幅，未扣手续费，来自合成平值模型；价外合约尚未校准。每张按自己的组合冻结阈值。0%、100%或缺失值没有可用阈值，会明确跳过，不替换成固定止损。')
            min_return=a.number_input('组合最低平均净收益率（%）',10.,1000.,float(cfg.get('filter_return',10)),1.,disabled=running)
            min_trades=b.number_input('组合最少回测笔数',0,100000,int(cfg.get('filter_trades',0)),10,disabled=running)
            st.caption('预算模式仅限SPX、零偏移限价买入；优先选接近最高预算的价外合约。止盈按实际成交权利金涨幅，未扣手续费。每次1张，不重复持仓。')
            submitted=st.form_submit_button('启动 IBKR Paper',disabled=running,type='primary')
            if submitted:
                chosen=[c for c in combos if c['symbol'] in symbols and c['mean_return']>min_return/100 and c['trades']>=min_trades]
                if sl_on and sl_mode=='historical':
                    allowed=[];skipped=0
                    for combo in chosen:
                        try:book.effective_stop({'stop_loss_mode':'historical'},combo);allowed.append(combo)
                        except ValueError:skipped+=1
                    chosen=allowed
                    if skipped:st.session_state['paper_notice']=f'{skipped}个组合缺少可执行的历史报价浮亏阈值，本次不纳入Paper；研究排名保留。'
                    if not chosen:
                        st.error('所选组合均没有可执行的历史报价浮亏阈值，请选择固定止损或其他组合。');st.stop()
                config=dict(symbols=symbols,quantity=1,port=4002,expiry='0DTE',strike=strike,min_premium=lower,target_premium=upper,max_premium=upper,
                    auto_trade=mode=='策略自动触发',entry_type=entry,exit_type=exit_type,entry_offset=entry_offset,exit_offset=exit_offset,tif=tif,
                    take_profit=tp/100 if tp_on else None,stop_loss=sl/100 if sl_on else None,stop_loss_mode=sl_mode if sl_on else 'fixed',combos=chosen,filter_return=min_return,filter_trades=min_trades)
                try:paper_control.start(config);st.rerun()
                except Exception as exc:st.error(str(exc))
    with st.expander('组合与执行说明'):
        selected=cfg.get('combos',[]) if running else [c for c in combos if c['symbol'] in symbols]
        st.dataframe(pd.DataFrame([{'标的':c['symbol'],'买入':c['buy']['name'],'卖出':c['sell']['name'],'平均净收益率 (%)':round(c['mean_return']*100,2),'胜率 (%)':round(c['win_rate']*100,2),'笔数':c['trades'],'历史报价最大浮亏 (%)':round(c['historical_stop_loss']*100,2) if c.get('historical_stop_loss') is not None else None} for c in selected]),hide_index=True,width='stretch')
        st.caption('排名来自合成平值期权回测，不能直接代表价外期权收益。软件止损、策略退出依赖后台在线；未成交买单15秒后撤销，收盘前1分钟请求退出。')


def paper_market_status():
    checked=ui_data.paper_market_check()
    if not checked:return
    stamp=checked['checked_at']
    when=display_time(stamp)+'（纽约时间）'
    if checked.get('history_ok') is True and checked.get('live_quote_ok') is True:
        st.info('只读行情检查快照：通过 · '+when)
        st.caption('检查对象QQQ：历史分钟线与实时买卖报价均正常。此为检查时快照，不代表其他标的或期权已核验；本次检查只读，不操作订单。')
    else:
        st.warning('上次只读行情检查未通过 · '+when)
    st.caption('下方会话日志保留当时状态；重新登录不会自动恢复已失败的会话。启动时会重新核验行情、合约与资金。')


def paper_position_controls(session,trade,healthy,synced,repository=None):
    import paper_store
    book=repository or paper_store
    p=trade['payload'];tid=trade['id'];symbol=trade['symbol'];c=session['config']
    web_controls=c.get('web_controls',1)>=2
    editable=synced and c.get('web_controls',0)>=4
    can_close=healthy and trade['state']=='open'
    actions=[('主动平仓剩余持仓' if synced else '主动平仓 1张（按配置卖出）' if web_controls else '主动平仓并停止旧会话','close')]
    if editable:actions=[('手动止盈本笔','take_profit'),('手动止损本笔','stop_loss'),*actions]
    for col,(label,intent) in zip(st.columns(len(actions)),actions):
        key='close_'+tid if intent=='close' else intent+'_'+tid
        if col.button(label,key=key,disabled=not can_close):
            try:
                if web_controls:book.enqueue(session['id'],'close',dict(symbol=symbol,trade_id=tid,intent=intent))
                else:book.control(session['id'],'flatten')
                st.success('本笔卖出请求已发送；成交以IBKR回报为准。')
            except ValueError as exc:st.error(str(exc))
    if not editable:
        if synced:st.caption('此历史会话不支持临时风控；平仓后启动新会话即可使用。')
        return
    st.caption('手动止盈／止损均立即请求卖出本笔全部剩余张数，仅记录的原因不同；不会卖出其他持仓。')
    settings=p.get('execution_settings',{})
    if p.get('risk_update_pending'):st.info('本笔风控修改正在处理；后台确认前继续按旧规则保护。')
    with st.expander('修改本笔自动止盈／止损'):
        st.caption('勾选要修改的项目；未勾选的保留。百分比按买入均价，美元按整笔含费净盈亏。修改不改变组合卖出、收盘退出或默认参数；本笔明确设置止损会覆盖固定持有豁免。')
        with st.form('paper_risk_'+tid):
            risk={}
            for col,key,title in zip(st.columns(2),('take_profit','stop_loss'),('止盈','止损')):
                selected=col.checkbox('修改本笔'+title,key=tid+'_'+key+'_selected')
                enabled=col.checkbox('启用本笔'+title,value=settings.get(key) is not None,key=tid+'_'+key+'_enabled')
                mode=col.selectbox(title+'单位',['percent','dollars'],index=1 if settings.get(key+'_mode')=='dollars' else 0,
                    format_func=lambda x:'期权报价涨跌幅（%）' if x=='percent' else '整笔净盈亏（美元）',key=tid+'_'+key+'_mode')
                value=col.number_input(title+'阈值（正数）',min_value=.01,value=float(settings.get(key) or (25 if key=='take_profit' else 20)),step=1.,key=tid+'_'+key+'_value')
                if selected:risk[key]={'mode':mode,'value':value} if enabled else None
            if st.form_submit_button('应用到本笔持仓',disabled=not can_close or bool(p.get('risk_update_pending'))):
                try:
                    book.enqueue(session['id'],'set_risk',dict(symbol=symbol,trade_id=tid,risk=risk))
                    st.success('修改请求已发送；处理结果显示“已生效”后才执行新设置。')
                except ValueError as exc:st.error(str(exc))


def paper_other_reviews(session):
    rows=ui_data.paper_other_reviews(session['id'])
    if not rows:return
    st.error('历史会话还有待核对的持仓记录，当前新会话净值不包含这些旧仓；不要重复启动。')
    st.dataframe(pd.DataFrame([{'标的':r['symbol'],'期权合约':r['contract'],'账本剩余张数':r['remaining'],
        '券商快照张数':r['broker_position'],'核账时间（纽约）':display_time(r['checked_at'])} for r in rows]),hide_index=True,width='stretch')
    st.caption('以上为只读核账快照，未自动接管、卖出或撤单。')


def paper_account_summary(session,totals):
    money=lambda value:f'${value:,.2f}' if value is not None else '暂不可估值'
    if totals['initial_cash'] is not None:
        a,b,c,d=st.columns(4)
        equity=totals['equity'];initial=totals['initial_cash']
        a.metric('策略总净值（估算）',money(equity),f'{equity/initial-1:+.2%}' if equity is not None and initial else None)
        b.metric('策略现金',money(totals['cash']))
        c.metric('持仓市值（买一）',money(totals['market_value']))
        d.metric('已实现净盈亏'+('（估算）' if totals['estimated_fills'] else ''),money(totals['realized_net']))
        st.caption(f'初始本金{initial:,.0f}美元 · 总净值＝策略现金＋持仓买一市值，计入本会话全部成交及已发生手续费；未预扣未来卖出费。现金含挂单预留资金，不等于可新增额度。')
    else:
        a,b=st.columns(2)
        a.metric('本会话已实现净盈亏',money(totals['realized_net']))
        b.metric('本会话持仓市值',money(totals['market_value']))
        st.caption('原单张方案未设置独立本金，仅汇总本会话盈亏和持仓市值。')
    if totals['estimated_fills']:st.caption(f"{totals['estimated_fills']}条成交等待佣金确认，暂按每边每张1美元估算；佣金回报后自动更新。")
    if totals['missing_marks']:st.warning(f"{totals['missing_marks']}笔持仓缺少15秒内的有效买一报价，暂不合计总净值，未按零估值。")
    if totals['invalid_positions']:st.error('成交记录中的卖出张数超过买入，暂停显示总净值，请核对订单。')


def paper_recent_fills(session,totals,ledger_path=None):
    with st.expander(f"已成交记录 · 本会话共{totals['fill_count']}条",expanded=True):
        if not totals['fill_count']:
            st.caption('尚无实际成交；未成交挂单不列入此表。')
            return
        pages=max(1,(totals['fill_count']+49)//50);key='paper_fill_page_'+session['id']
        if key in st.session_state and st.session_state[key]>pages:st.session_state[key]=pages
        page=st.number_input('成交记录页码',1,pages,1,key=key)
        fills=ui_data.paper_fill_page(session,page,ledger_path=ledger_path)
        def direction(f):
            if f.get('reconciliation_purpose')=='manual_short_cover':return '买入（回补空头）'
            if f.get('order_type')=='成交已核验；最终委托条件未核验':return '卖出（核账补记）'
            return '买入' if f['role']=='entry' else '卖出（止盈）' if f['role']=='tp' else '卖出'
        rows=[{'成交时间（纽约，IBKR回报）':display_time(f['time']),'标的':f['symbol'],'期权合约':f['contract'],
               '方向':direction(f),
               '张数':f['quantity'],'成交价 / 单位 ($)':f['price'],'成交金额 ($)':f['amount'],
               '手续费 ($)':f['fee'],'费用状态':'估算' if f['fee_estimated'] else '已确认',
               '卖出原因':f['reason'] if f['role']!='entry' else '—'} for f in fills]
        st.caption('仅实际成交回报，包含部分成交；最新在前，每页最多50条。'+('Live历史记录在本页选择会话查看。' if ledger_path else '完整交易历史也可在「模拟交易结果」查看。'))
        st.dataframe(pd.DataFrame(rows),hide_index=True,width='stretch',height=min(320,36+35*len(rows)),
            column_config={'张数':st.column_config.NumberColumn(format='%d'),
                           '成交价 / 单位 ($)':st.column_config.NumberColumn(format='$%.4f'),
                           '成交金额 ($)':st.column_config.NumberColumn(format='$%.2f'),
                           '手续费 ($)':st.column_config.NumberColumn(format='$%.4f')})


def paper_status(refreshing=False,account_view=True,show_log=True):
    import paper_store as book
    session,trades,events,commands=ui_data.paper_dashboard()
    if not session:st.info('尚未启动Paper交易。');return
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(session['heartbeat'])).total_seconds()
    status=session['status'];healthy=status in ('running','stopping') and age<=90
    if refreshing and status in ('failed','stopped'):
        st.rerun(scope='app')  # Re-enable configuration when a polled worker finishes.
    if status in ('failed','needs_review') or (status in ('running','starting','stopping') and age>90):
        message=session.get('message') or ('后台已退出但旧记录未保存异常说明；请查看运行日志。' if status=='failed' else '后台心跳过期或持仓需要核对，请查看运行日志。')
        if any('different ip address' in e['message'].lower() for e in events):
            message='IBKR行情会话冲突：另一IP上的交易会话占用了行情。请退出手机／其他设备的IBKR交易及行情会话，保留本机Paper Gateway；必要时重新登录本机Paper Gateway。'
        prefix=('上次会话失败 · '+display_time(session['heartbeat'])+'（纽约时间）：') if status=='failed' else '需要检查：'
        st.error(prefix+message)
        if status=='needs_review':
            st.error('自动后台已停止：软件止损、定时退出和网页平仓按钮当前不可执行；券商原有挂单仍可能成交。请在 IBKR Paper 端核对实际持仓与挂单，不要直接重启策略。')
            checked=ui_data.paper_broker_review(session)
            if checked:
                st.caption('券商实际持仓只读核对快照 · '+display_time(checked['checked_at'])+'（纽约时间）；非持续刷新，之后的成交可能改变仓位。下方策略账本尚未完成核对，不代表券商当前仓位。')
                positions=checked.get('positions',[])
                shorts=[p for p in positions if p['quantity']<0]
                if shorts:st.error('券商快照发现空头：'+'；'.join(f"{p['contract']} {p['quantity']:g}张" for p in shorts))
                st.dataframe(pd.DataFrame([{'标的':p['symbol'],'期权合约':p['contract'],'券商张数':p['quantity']} for p in positions]),hide_index=True,width='stretch')
    else:st.write(f"{'🟢' if healthy else '⚪'} {STATUS_LABELS.get(status, status)} · {session['message']}")
    c=session['config']
    if c.get('recovery_incomplete'):
        st.warning('本次故障会话的原始参数无法恢复，未使用默认值替代；历史日志保留。本会话不可续跑，请另建新会话。')
        return
    if account_view:paper_other_reviews(session)
    totals=ui_data.paper_account_totals(session) if account_view else None
    if account_view:paper_account_summary(session,totals)
    import paper_profile
    synced=paper_profile.is_profile(c)
    web_controls=c.get('web_controls',1)>=2
    if not web_controls and status not in ('stopped','failed'):
        st.info('现有持仓由旧会话继续管理。可主动平仓并停止；平仓后启动新会话，即可使用手动买入。')
    selection='价外预算 $'+str(c.get('max_premium')) if c.get('strike')=='OTM_BUDGET' else '平值Call'
    if synced and 'option_price_caps' in c['execution_settings']:selection='平值优先；SPX超预算选价外'
    st.caption(f"{'自动信号＋手动操作' if c.get('auto_trade',True) else '仅手动买入'} · {', '.join(c['symbols'])} · {selection} · 心跳 {age:.0f}秒前")
    if not synced:st.caption('止盈 '+(str(round(c['take_profit']*100,2))+'%' if c.get('take_profit') is not None else '关闭'))
    if synced:
        import daily_limits
        st.caption(daily_limits.description(daily_limits.policy(c['execution_settings'])))
        from replay_settings_ui import quantity_label
        capital_label=f"连续资金 · 本会话起始${c['initial_cash']:,.2f}" if c.get('capital_series') else f"独立${c['initial_cash']:,.2f}策略额度"
        st.caption('本地script同步方案 · '+capital_label+' · '+quantity_label(c['execution_settings']['quantity_policy']))
        st.caption('止盈止损及其单位按每笔冻结设置执行；固定持有豁免、专属覆盖与本地script一致。')
    else:st.caption('止损模式：'+('按组合历史报价最大单笔浮亏' if c.get('stop_loss_mode')=='historical' else '固定 '+(f"{c['stop_loss']*100:g}%" if c.get('stop_loss') is not None else '关闭')))
    if status in ('starting','running','stopping'):
        a,b=st.columns(2)
        if a.button('停止新增，继续管理持仓',key='paper_stop'):book.control(session['id'],'stop');st.rerun()
        if b.button('全部平仓并停止',key='paper_flatten'):book.control(session['id'],'flatten');st.rerun()
    if account_view:paper_recent_fills(session,totals)
    active=[t for t in trades if t['state'] not in ('closed','cancelled','rejected')]
    for t in active:
        p=t['payload'];symbol=t['symbol']
        with st.container(border=True):
            st.write(f"**{symbol} · {p.get('contract','等待选约')} · {STATUS_LABELS.get(t['state'], t['state'])}**")
            st.caption('交易编号：'+t['id'])
            st.caption(p['combo']['buy']['name']+' → '+p['combo']['sell']['name'])
            recorded_remaining=sum((1 if o['role']=='entry' else -1)*f['shares'] for o in p.get('orders',[]) for f in o.get('fills',[]))
            if recorded_remaining<0:
                st.error(f'成交记录出现超额卖出：净张数 {recorded_remaining:g}。需在 IBKR Paper 核对空头；暂停显示本笔盈亏。')
                continue
            from paper_logic import fresh_snapshot,position_pnl
            now=datetime.now(timezone.utc)
            bid=fresh_snapshot(p.get('bid'),p.get('quote_time'),now)
            spot=fresh_snapshot(p.get('underlying_price'),p.get('underlying_quote_time'),now)
            mark=position_pnl(p.get('orders',[]),bid,c.get('fee_estimate_per_side',1.))
            a,b,d,e=st.columns(4)
            a.metric('标的当前价',f'{spot:.2f}' if spot is not None else '暂无新鲜报价')
            b.metric('买入均价 / 单位',f"${mark['entry_price']:.2f}" if mark['entry_price'] is not None else '等待成交')
            d.metric('期权买一 / 单位',f'${bid:.2f}' if bid is not None else '暂无新鲜报价')
            e.metric('剩余持仓（张）',f"{mark['remaining_quantity']:g}")
            a,b,d=st.columns(3)
            a.metric('浮动盈亏（未扣手续费）',f"${mark['unrealized_gross']:+.2f}" if mark['unrealized_gross'] is not None else '—')
            b.metric('整笔净盈亏估算',f"${mark['total_profit_estimate']:+.2f}" if mark['total_profit_estimate'] is not None else '—')
            d.metric('已实现净盈亏'+('（估算）' if not mark['fees_confirmed'] else ''),f"${mark['realized_net']:+.2f}")
            st.caption('整笔估算含已实现部分、剩余持仓按买一估值及费用；佣金未回报及未来卖出费暂按每边每张1美元估算，最终以成交和实际佣金为准。')
            st.caption('标的价格：'+('实时指数值' if symbol=='SPX' else '实时买卖中间价')+' · 标的报价时间：'+display_time(p.get('underlying_quote_time'))+' · 期权报价时间：'+display_time(p.get('quote_time'))+'（纽约时间）')
            if synced and p.get('execution_settings'):
                settings=p['execution_settings']
                def risk_text(key):
                    if key=='stop_loss' and p.get('stop_loss_exempt'):return '固定持有豁免'
                    value=settings.get(key)
                    return '关闭' if value is None else f"{value:g}"+('%' if settings.get(key+'_mode')=='percent' else '美元（整笔净额）')
                st.caption('本笔自动止盈：'+risk_text('take_profit')+' · 自动止损：'+risk_text('stop_loss'))
            if p.get('stop_loss_pct') is not None:st.caption(f"本张止损：{p['stop_loss_pct']*100:.2f}%（{p.get('stop_loss_mode','fixed')}）")
            st.caption('提交买入时标的：'+str(p.get('underlying_at_submit','旧记录未采集')))
            paper_position_controls(session,t,healthy,synced)
    with st.expander('手动买入（按冻结仓位规则）' if synced else '手动买入 1张'):
        choices={x['id']:x for x in c['combos']}
        selected=st.selectbox('买入标的和卖出规则',list(choices),format_func=lambda k:choices[k]['symbol']+' · '+choices[k]['buy']['name']+' → '+choices[k]['sell']['name'],key='manual_combo_'+session['id'])
        st.caption('手动买入不等待买入信号；仍使用本会话的仓位、资金、时段、止盈止损与所选组合卖出规则。')
        if st.button('立即提交 Paper 买入（按仓位规则）' if synced else '立即提交 Paper 买入 1张',type='primary',disabled=not web_controls or not healthy or session['desired']!='run' or not choices):
            try:book.enqueue(session['id'],'buy',dict(symbol=choices[selected]['symbol'],combo_id=selected));st.success('请求已发送；以IBKR成交回报为准。')
            except ValueError as exc:st.error(str(exc))
    if commands:
        frame=pd.DataFrame(commands)[['created','kind','state','result']]
        frame['kind']=frame['kind'].replace({'buy':'买入','close':'平仓','set_risk':'修改本笔风控'})
        frame['state']=frame['state'].replace({'pending':'待处理','processing':'处理中','submitted':'已请求','applied':'已生效','rejected':'未执行'})
        st.dataframe(frame.rename(columns={'created':'时间','kind':'操作','state':'状态','result':'处理结果'}),hide_index=True,width='stretch')
    if not trades:
        st.info('当前会话没有待处理订单或持仓。历史成交请到「模拟交易结果」查看。')
    if show_log:paper_log_events(events,refreshing)


def paper_log_events(events,refreshing):
    st.write('**运行日志 · '+('每10秒刷新' if refreshing else '已保存快照')+'**')
    if events:st.code('\n'.join(f"{e['time']}  {e['message']}" for e in reversed(events)),language=None)


def paper_run_log(refreshing=False):
    session=ui_data.paper_session()
    if session:paper_log_events(ui_data.paper_events(session['id']),refreshing)


def render_profit_history(book, selected, source='paper'):
    from zoneinfo import ZoneInfo
    if source not in ('paper','live'):raise ValueError('未知交易记录来源。')
    rows = ui_data.live_history(selected) if source == 'live' else ui_data.paper_history(selected)
    if not rows:
        st.info('该交易日暂无 '+('Live 实盘' if source == 'live' else 'Paper')+' 记录。')
        return
    summary = book.profit_summary(rows)
    a,b,c=st.columns(3)
    a.metric('已实现净盈亏',f"${summary['net']:+.2f}")
    b.metric(f"盈利 {summary['wins']} 笔",f"${summary['profit']:.2f}")
    c.metric(f"亏损 {summary['losses']} 笔",f"-${abs(summary['loss']):.2f}")
    rate=f"{summary['win_rate']:.1%}" if summary['win_rate'] is not None else '—'
    st.caption(f"已平仓 {summary['closed']} 笔 · 胜率 {rate} · 手续费 ${summary['fees']:.2f} · 持平 {summary['flat']} 笔 · 撤单 {summary['cancelled']} 笔。净盈亏已扣手续费，不包含未平仓浮盈亏。")
    if summary['pending']:st.warning(f"{summary['pending']}笔等待手续费确认，暂不计入净盈亏与胜率。")
    page_number = st.number_input('明细页码', 1, max(1, (len(rows)+99)//100), 1, key=f'{source}_history_page_{selected}')
    st.caption(f'共 {len(rows)} 条 · 每页最多100条 · 上方统计包含所选交易日全部记录。买入张数按已记录的实际成交回报累计；部分成交只计已成交张数，未成交撤单为0。')
    display=[]
    for t in rows[(page_number-1)*100:page_number*100]:
        p=t['payload'];orders=p.get('orders',[])
        def amount(roles):
            fills=[f for o in orders if o['role'] in roles for f in o.get('fills',[])]
            return round(sum(f['price']*f['shares']*100 for f in fills),2) if fills else None
        combo=p.get('combo',{})
        display.append({'信号时间（纽约）':datetime.fromisoformat(t['signal_time']).astimezone(ZoneInfo('America/New_York')).strftime('%H:%M:%S'),
            '标的':t['symbol'],'期权合约':p.get('contract','—'),
            '买入张数':sum(f['shares'] for o in orders if o['role']=='entry' for f in o.get('fills',[])),
            '状态':{'closed':'已平仓','cancelled':'已撤单','open':'持仓中'}.get(t['state'],t['state']),
            '买入金额 ($)':amount(('entry',)),'卖出金额 ($)':amount(('tp','exit')),
            '手续费 ($)':round(p['commission'],2) if p.get('commission') is not None else None,
            '净盈亏 ($)':round(p['net_profit'],2) if p.get('net_profit') is not None else None,
            '买入想法':combo.get('buy',{}).get('name',''),'卖出原因':p.get('reason','')})
    st.dataframe(pd.DataFrame(display),hide_index=True,width='stretch',
        column_config={'买入张数':st.column_config.NumberColumn(format='%d')})
    if st.checkbox('查看单笔订单回报', key=source+'_order_detail'):
        lookup = {t['id']: t for t in rows}
        selected_id = st.selectbox('订单记录', list(lookup), format_func=lambda key: lookup[key]['signal_time'] + ' · ' + lookup[key]['symbol'])
        st.json(lookup[selected_id]['payload'].get('orders', []))
        if lookup[selected_id]['payload'].get('risk_updates'):
            st.write('本笔临时风控修改记录')
            st.json(lookup[selected_id]['payload']['risk_updates'])
