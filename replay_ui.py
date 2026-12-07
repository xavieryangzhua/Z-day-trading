"""Lightweight configuration/results UI; the simulation runs in a subprocess."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

import replay_data
import replay_store as book

STATUS = {'queued': '等待启动', 'running': '回放中', 'completed': '已完成', 'failed': '失败', 'cancelled': '已取消'}
REASONS = {'no_model_expiry':'指定范围内没有模型到期交易日', 'take_profit': '止盈', 'stop_loss': '止损', 'session_end_before_close': '收盘前1分钟清仓',
    'same_symbol_position': '同标的已有持仓', 'no_same_minute_reentry': '本分钟已平仓，不重复入场',
    'daily_limit': '当日已触及盈亏停手线，且不符合例外门槛',
    'outside_entry_window': '非该标的入场时段', 'equity_below_2000': '账户权益低于2,000 美元',
    'insufficient_cash': '现金不足1张', 'quantity_rule_not_met': '买入数量门槛未满足或分配预算不足1张',
    'fees_cross_equity_floor': '扣费后权益将低于2,000 美元',
    'option_price_cap':'模型期权价格不满足单张上限，SPX最近24个模型价外行权价内也无合规价格'}


def job_label(record):
    return ' · '.join([record['created'][:16], STATUS[record['status']], record.get('label') or record['id']])


def recent_week():
    today = datetime.now(replay_data.NY).date()
    monday = today-timedelta(days=today.weekday())
    if today.weekday() < 5:
        monday -= timedelta(days=7)
    return monday


def status_panel(job_id, polling=False):
    record = book.job(job_id)
    if not record:
        return
    if polling and record['status'] not in ('queued', 'running'):
        st.rerun()
    st.write(f"**{STATUS[record['status']]} · {record['progress']}**")
    st.caption(f"回放编号 {job_id} · 更新于 {record['updated']}")
    if record['error']:
        st.warning(record['error'])
    if record['status'] in ('queued', 'running'):
        if record['cancel_requested']:
            st.info('已请求取消，后台将在当前数据请求或分钟处理结束后退出。')
        elif st.button('取消历史回放', key='cancel_'+job_id):
            book.cancel(job_id)
            st.rerun()
        age = (datetime.now(timezone.utc)-datetime.fromisoformat(record['updated'])).total_seconds()
        if age > 120:
            st.warning('后台较长时间没有更新。新建回放时会核对进程锁，保留中断任务的日志。')
    elif record['summary']:
        summary = record['summary']
        a, b, c = st.columns(3)
        a.metric('期末权益', f"${summary['final_equity']:,.2f}")
        b.metric('累计净盈亏', f"${summary['net_profit']:+,.2f}")
        c.metric('已平仓笔数', summary['trades'])
        st.caption('完整每日结果、组合与日志已保存到「模拟交易结果 → 历史回放」。')


def render_setup():
    import replay_preferences
    import shared_parameters
    shared_revision=shared_parameters.refresh_widgets('replay',('replay_',))
    try:
        defaults = replay_preferences.load()
        if not defaults.get('paper_rules_version'):
            defaults=replay_preferences.from_paper(defaults)
    except (ValueError, OSError) as exc:
        st.warning('无法读取已保存的默认参数：'+str(exc))
        defaults = {}
    defaults=st.session_state.get('replay_paper_import',defaults) if shared_revision is None else defaults
    if shared_revision is not None:st.caption('交易规则与Paper、Live共享；保存后供三者的新会话使用，日期和模型参数独立。')
    if shared_revision is None and st.button('从Paper默认参数同步仓位和止盈止损'):
        try:
            imported=replay_preferences.from_paper(defaults)
            for key in list(st.session_state):
                if key.startswith('replay_'):del st.session_state[key]
            st.session_state['replay_paper_import']=imported
            st.rerun()
        except (ValueError,OSError) as exc:st.error('无法同步Paper参数：'+str(exc))
    st.caption('历史回放 · HV20合成期权模型 · 使用当前组合清单的事后模拟，非样本外检验')
    st.caption('同步Paper执行规则；RSI分批买入未接入本回放，SPX按新的完整分钟信号新增，其他标的仍最多一笔持仓。')
    st.info('每轮独立 3,000 美元，所选日期共享资金；账户权益低于 2,000 美元 停止新增，已有持仓继续管理。')
    st.caption('纽约时间09:30–14:00开QQQ及个股仓位；14:00后仅开SPX。切换不强平已有仓位，收盘前1分钟全部退出。半日市沿用14:00切换点，因此不新开SPX。')
    available = replay_data.available_dates()
    if available:
        st.caption(f'当前共同分钟数据覆盖：{available[0]} — {available[-1]}；HV20另需此前21个完整交易日预热。')
    modes = list(replay_preferences.DATE_MODES)
    mode = st.selectbox('回放日期', modes, index=modes.index(defaults.get('date_mode',modes[0])))
    week = recent_week()
    today=datetime.now(replay_data.NY).date()
    bounds = dict(min_value=date(2025, 10, 23), max_value=today if replay_data.completed_session(today) else today-timedelta(days=1))
    if mode == '最近完整交易周':
        start, end = week, week+timedelta(days=4)
        dates = replay_data.range_dates(start, end)
        st.write(f'{start} — {end}')
    elif mode == '单日':
        d = st.date_input('日期', value=date.fromisoformat(defaults['dates'][0]) if defaults.get('dates') else date.fromisoformat(available[-1]) if available else week, **bounds)
        dates = [d.isoformat()]
    elif mode == '选择某周':
        d = st.date_input('选择该周任意一天', value=date.fromisoformat(defaults['dates'][0]) if defaults.get('dates') else week, **bounds)
        start = d-timedelta(days=d.weekday())
        dates = replay_data.range_dates(start, start+timedelta(days=4))
    elif mode == '日期范围':
        selected = st.date_input('起止日期', value=tuple(date.fromisoformat(defaults['dates'][i]) for i in (0,-1)) if defaults.get('dates') else (week, week+timedelta(days=4)), **bounds)
        try:
            dates = replay_data.range_dates(*selected) if len(selected) == 2 else []
        except ValueError as exc:
            st.error(str(exc))
            dates = []
    else:
        dates = sorted(st.multiselect('选择已有数据的交易日（可不连续）', available, default=[d for d in defaults.get('dates',available[-5:]) if d in available]))
    missing = sorted(set(dates)-set(available))
    if missing:
        st.warning('尚未覆盖：'+', '.join(missing)+'。可在下方选择只读补齐行情；下载失败会停止，不填充数据。')
    st.caption('已选日期：'+('、'.join(dates) if dates else '尚未选择'))
    label = st.text_input('回放名称（可选）', max_chars=80)
    morning = st.multiselect('前半段标的', list(replay_data.SYMBOLS[:-1]), default=[s for s in defaults.get('symbols',replay_data.SYMBOLS) if s != 'SPX'])
    spx = st.checkbox('14:00后交易SPX', value='SPX' in defaults.get('symbols',replay_data.SYMBOLS))
    multiple=st.checkbox('SPX允许多笔持仓（每个完整分钟最多新增一笔）',value=defaults.get('allow_spx_multiple_entries',True),key='replay_spx_multiple')
    st.subheader('总体止盈止损')
    unit = st.radio('止盈止损口径', ['期权报价涨跌幅（%）', '整笔净盈亏（美元，含手续费）'], horizontal=True, index=1 if defaults.get('threshold_mode')=='dollars' else 0)
    a, b = st.columns(2)
    tp_on = a.checkbox('启用止盈', value=defaults.get('take_profit',25.) is not None)
    tp = a.number_input('盈利达到（所选单位）', min_value=.01, value=float(defaults.get('take_profit') or 25.), step=1.)
    sl_on = b.checkbox('启用止损', value=defaults.get('stop_loss',20.) is not None)
    sl = b.number_input('亏损达到（正数，所选单位）', min_value=.01, value=float(defaults.get('stop_loss') or 20.), step=1.)
    strategy = st.checkbox('保留组合原卖出规则，与上述止盈止损先触发者生效', value=defaults.get('strategy_exit',True))
    exempt_minutes = st.multiselect('不执行止损的固定持有方法', [3, 5, 10, 15, 30], default=defaults.get('stop_loss_exempt_fixed_minutes',[10,30]),
        format_func=lambda n: f'固定持有{n}分钟')
    st.caption('所选固定持有方法只豁免止损，止盈、定时退出和收盘清仓仍生效；不包含“10分钟内期权上涨”等条件卖出。关闭原卖出规则时，豁免不生效。')
    with st.expander('每个标的的单笔张数上限', expanded=True):
        st.caption('0＝不加额外上限，使用下方仓位参数；1＝每笔最多1张。上限只减量，不强制加仓，现金不足1张仍跳过。')
        caps = {}
        columns = st.columns(4)
        for i, symbol in enumerate(replay_data.SYMBOLS):
            cap = columns[i % 4].number_input(f'{symbol} 每笔上限（张）', min_value=0,
                value=defaults.get('symbol_quantity_caps',{'MU':1,'META':1}).get(symbol,0), step=1, key=f'replay_cap_{symbol}')
            if cap:
                caps[symbol] = int(cap)
    import replay_parameters
    with st.expander('每张期权的买入价格上限',expanded=True):
        st.caption('美元/张，不含手续费，严格小于上限；SPX最高400美元，等于400也不能买。其他标的填0表示不另设上限，超上限则检查同到期预算内价外Call。')
        price_caps={};saved_caps=replay_parameters.option_price_caps(defaults)
        columns=st.columns(4)
        for i,symbol in enumerate(replay_data.SYMBOLS):
            value=columns[i%4].number_input(symbol+' 模型权利金上限（美元/张）',
                min_value=1. if symbol=='SPX' else 0.,max_value=400. if symbol=='SPX' else 100000.,
                value=float(saved_caps.get(symbol,0)),step=10.,key='replay_price_cap_'+symbol)
            if value:price_caps[symbol]=value
        strike_step=st.number_input('SPX模型行权价间隔（点）',min_value=.5,max_value=100.,
            value=float(defaults.get('spx_strike_step',5.)),step=.5,key='replay_spx_strike_step')
        st.caption('SPX按模型间隔取最近平值行权价；超预算时向外检查最多24个价外Call。QQQ与个股价外搜索使用1点模型间隔。间隔是回放假设，不是真实历史挂牌期权链；模型不模拟真实价格跳动、盘口或成交延迟。')
    download = st.checkbox('缺失时从本机IBKR Paper Gateway只读补齐行情（端口4002）', value=defaults.get('allow_download',False))
    from replay_settings_ui import render as render_parameters
    quantity_policy, use_specific, overrides, pending = render_parameters([*morning, *(['SPX'] if spx else [])],defaults)
    import return_risk_ui
    return_bands,invalid_bands=return_risk_ui.render(defaults,'replay')
    pending=pending or invalid_bands
    st.caption('每张往返费 2 美元；美元阈值按整笔全部张数计算。分钟开盘/收盘观测，跳价时按实际模型估值退出，不保证恰好止损在设定金额。')
    import option_expiry
    expiry_settings,invalid_expiry=option_expiry.render(defaults,'replay')
    pending=pending or invalid_expiry
    st.caption('非0DTE回放假设未来每个交易日均有到期合约，取范围内最近交易日收盘作为模型到期时间；不是历史挂牌期权链；最短0天时模型会假设当日有合约，不能还原真实个股无当日到期而顺延的情况。研究排名仍基于0DTE，不能视为该到期范围的历史验证。')
    import daily_limits_ui
    daily=daily_limits_ui.render(defaults,'replay')
    config = dict(daily_limits=daily,budget_otm_all_symbols=True,option_expiry=expiry_settings,label=label, dates=dates, symbols=[*morning, *(['SPX'] if spx else [])],
        threshold_mode='percent' if unit.startswith('期权') else 'dollars',
        take_profit=tp if tp_on else None, stop_loss=sl if sl_on else None,
        strategy_exit=strategy, allow_download=download,
        paper_rules_version=1,allow_spx_multiple_entries=multiple,option_price_caps=price_caps,spx_strike_step=strike_step,
        stop_loss_exempt_fixed_minutes=sorted(exempt_minutes), symbol_quantity_caps=caps,
        quantity_policy=quantity_policy, use_specific_exits=use_specific, execution_overrides=overrides,return_risk=return_bands)
    if st.button('保存当前参数为默认值',disabled=pending):
        try:
            replay_preferences.save(config,mode,shared_revision)
            st.session_state.pop('replay_paper_import',None)
            st.success('已保存默认参数；以后重新打开页面会自动载入。没有启动回放。')
        except (ValueError,OSError) as exc:
            st.error(str(exc))
    if defaults:
        st.caption('已载入本机保存的默认参数；修改后可再次保存。最近完整交易周会随日期自动更新，回放名称不保存为默认值。')
    submitted = st.button('开始历史回放', type='primary', disabled=pending,
        help='请先保存或恢复当前专属设置。' if pending else None)
    if submitted:
        try:
            from replay_control import start as start_job
            st.session_state['last_replay_job'] = start_job(config)
            st.success('历史回放已交给独立后台，关闭网页不会停止；不会向IBKR提交订单。')
        except (ValueError, OSError) as exc:
            st.error(str(exc))
    records = book.jobs()
    if records:
        ids = [r['id'] for r in records]
        last = st.session_state.get('last_replay_job', ids[0])
        selected_id = st.selectbox('回放任务', ids, index=ids.index(last) if last in ids else 0,
            format_func=lambda x: next(job_label(r) for r in records if r['id']==x))
        record = book.job(selected_id)
        polling = record['status'] in ('queued','running')
        st.fragment(run_every='2s' if polling else None)(status_panel)(selected_id, polling)
    with st.expander('回放口径与账户限制'):
        st.write('买入信号只使用已完成K线，下一分钟开盘模拟成交；止盈止损在可观测的分钟开盘和收盘检查，不推测分钟内高低点的先后。每笔使用入场前的HV20并冻结，SPX按模型间隔平值优先、超预算选价外，QQQ及个股超预算按1点模型间隔查找价外Call。新配置按到期范围保留剩余时间价值；未验证真实挂牌合约、到期日供应、价格步长、点差或成交；不模拟Paper的0.5秒检查、12秒超时和异步预热。')
        st.write('组合筛选、隐藏清单和仓位分档使用当前研究结果，可能包含回放日之后的信息。本回放是事后模拟，不能解释为当时可获得的样本外策略表现。')
        st.write('2,000 美元按现金加持仓模型估值后的账户权益判断；买入还需现金足够且预留费用后权益不低于该线。允许平仓回款继续交易，不借款。该限制是用户指定的模拟政策，并非完整复刻IBKR的保证金、可贷权益、PDT或清算规则。')


def render_results():
    records = book.jobs()
    if not records:
        st.info('暂无历史回放。请到「本地 script 交易 → 历史回放」设置并运行。')
        return
    ids = [r['id'] for r in records]
    selected = st.selectbox('选择回放', ids, format_func=lambda x: next(job_label(r) for r in records if r['id']==x))
    record = book.job(selected)
    st.button('刷新回放结果')
    st.caption('HV20合成期权 · 当前组合清单事后回放 · 非样本外检验 · 每轮独立3,000 美元账户')
    if record['config'].get('label'):
        st.write(record['config']['label'])
    st.caption('实际回放日期：'+'、'.join(record['config']['dates']))
    cfg = record['config']
    if cfg.get('paper_rules_version'):
        st.caption('Paper规则同步回放 · SPX多笔持仓'+('开启' if cfg.get('allow_spx_multiple_entries') else '关闭')+
                   f' · SPX模型行权价间隔{cfg.get("spx_strike_step",5.):g}点；不是真实历史期权链。')
        st.caption('单张模型权利金严格上限：'+'、'.join(f'{s}<${v:g}' for s,v in cfg.get('option_price_caps',{'SPX':400.}).items()))
    else:
        st.caption('旧版回放：沿用本轮原配置，未自动添加SPX多笔或价格上限。')
    exempt = cfg.get('stop_loss_exempt_fixed_minutes', []) if cfg.get('strategy_exit', True) else []
    caps = cfg.get('symbol_quantity_caps', {})
    st.caption('止损豁免：'+('固定持有'+ '／'.join(map(str, exempt))+'分钟（止盈仍生效）' if exempt else '无')+
               '；单笔张数上限：'+('、'.join(f'{s}≤{n}张' for s,n in caps.items() if s in cfg['symbols']) or '全部沿用原分档'))
    if 'quantity_policy' in cfg or cfg.get('execution_overrides'):
        from replay_settings_ui import quantity_label
        from replay_parameters import DEFAULT_QUANTITY
        count = sum(len(entries) for entries in cfg.get('execution_overrides',{}).values())
        st.caption('总体仓位：'+quantity_label(cfg.get('quantity_policy',DEFAULT_QUANTITY)))
        st.caption(f'专属设置 {count} 项；专属止盈止损'+('已启用' if cfg.get('use_specific_exits',True) else '未启用')+
                   '。逐项优先级：具体组合 → 买入想法 → 标的 → 总体；实际入场参数及来源见逐笔交易的完整字段。')
    status_panel(selected)
    if record['status'] != 'completed':
        st.info('以下仅为已保存的部分记录；任务未完成时不能当作完整区间结果。')
    with st.expander('本次参数'):
        st.json(record['config'])
    days = book.daily_rows(selected)
    if days:
        st.subheader('每日盈亏')
        table = pd.DataFrame(days).drop(columns=['used_combinations'])
        table = table.rename(columns={'day':'交易日','opening_equity':'日初权益 ($)','closing_equity':'日末权益 ($)',
            'net_profit':'净盈亏 ($)','return_pct':'当日收益率 (%)','wins':'盈利笔数','losses':'亏损笔数','flat':'持平笔数',
            'profit_total':'盈利合计 ($)','loss_total':'亏损合计 ($)','trades':'平仓笔数','contracts':'张数','fees':'费用 ($)',
            'skipped_signals':'跳过信号','max_drawdown':'日内最大回撤 ($)','max_drawdown_pct':'日内最大回撤 (%)'})
        st.dataframe(table, hide_index=True, width='stretch', column_config={c: st.column_config.NumberColumn(format='%.2f') for c in table if '($)' in c or '(%)' in c})
        st.caption('净盈亏包含费用；日初资金接续上一个所选交易日。最大回撤来自分钟开盘/收盘权益观测。')
    st.subheader('各标的盈亏')
    symbol_day = st.selectbox('标的汇总日期', ['整个回放', *record['config']['dates']], key=f'replay_symbol_day_{selected}')
    totals = book.symbol_totals(selected, None if symbol_day == '整个回放' else symbol_day)
    if totals:
        columns = ['symbol','net_profit','profit_total','loss_total','trades','win_rate_pct','wins','losses','flat','contracts','fees']
        table = pd.DataFrame(totals)[columns].rename(columns={'symbol':'标的','net_profit':'净盈亏 ($)',
            'profit_total':'盈利合计 ($)','loss_total':'亏损合计 ($)','trades':'平仓笔数','win_rate_pct':'胜率 (%)',
            'wins':'盈利笔数','losses':'亏损笔数','flat':'持平笔数','contracts':'张数','fees':'费用 ($)'})
        st.dataframe(table, hide_index=True, width='stretch', column_config={
            c: st.column_config.NumberColumn(format='%.2f') for c in table if '($)' in c or '(%)' in c})
    st.caption('按净盈亏从低到高排列；盈利合计只累计盈利交易，亏损合计只累计亏损交易，两者相加为净盈亏。已包含费用，费用列不再重复扣除。仅统计已平仓交易；所有标的共享同一个账户，未成交标的显示0。')
    kind = st.radio('查看明细', ['逐笔交易', '使用组合', '完整日志'], horizontal=True)
    filters = st.columns(2)
    selected_symbol = filters[0].selectbox('明细标的', ['全部', *cfg['symbols']], key=f'replay_detail_symbol_{selected}')
    selected_day = filters[1].selectbox('明细日期', ['全部', *cfg['dates']], key=f'replay_detail_day_{selected}')
    symbol = None if selected_symbol == '全部' else selected_symbol
    day = None if selected_day == '全部' else selected_day
    st.caption('以下明细按所选标的和日期筛选；上方账户结果与标的汇总不受影响。')
    if kind == '使用组合':
        rows = book.combo_totals(selected, day=day, symbol=symbol)
        if rows:
            table = pd.DataFrame(rows)[['symbol','buy_name','sell_name','net_profit','trades','wins','contracts','combo_id']].rename(columns={'symbol':'标的','buy_name':'买入想法','sell_name':'卖出方法',
                'combo_id':'组合ID','trades':'平仓笔数','net_profit':'净盈亏 ($)','wins':'盈利笔数','contracts':'张数'})
            table = table.sort_values('净盈亏 ($)')
            st.dataframe(table, hide_index=True, width='stretch', column_config={'净盈亏 ($)': st.column_config.NumberColumn(format='%.2f')})
            st.caption('按净盈亏从低到高排列；仅汇总当前筛选范围内已平仓的交易。')
        else:
            st.info('当前标的和日期没有已平仓组合。')
    else:
        table_name = 'trades' if kind == '逐笔交易' else 'events'
        # The first request only returns up to 100 rows; never load the entire log into Streamlit.
        rows, count = book.rows(selected, table_name, day=day, symbol=symbol)
        page = st.number_input('明细页', 1, max(1, (count+99)//100), 1, key=f'replay_page_{selected}_{table_name}_{selected_day}_{selected_symbol}')
        if page > 1:
            rows, count = book.rows(selected, table_name, page, day=day, symbol=symbol)
        st.caption(f'共 {count} 条 · 每页100条')
        if table_name == 'events':
            st.caption('日志包含匹配组合、优先级与跳过原因；选择单个标的时仅显示该标的事件。账户整体估值和日终日志请选「全部」。')
        if rows:
            if table_name == 'trades':
                display = [{k: r.get(k) for k in ('trade_id','symbol','quantity','entry_time','exit_time','entry_underlying','strike','selection','option_price_cap','entry_value','exit_value','fee','net_profit','buy_name','sell_name','exit_reason')} for r in rows]
                table = pd.DataFrame(display).rename(columns={'trade_id':'交易编号','symbol':'标的','entry_time':'买入时间（纽约）',
                    'exit_time':'卖出时间（纽约）','quantity':'买入张数','entry_value':'买入模型价值 ($/张)','exit_value':'卖出模型价值 ($/张)',
                    'entry_underlying':'买入时标的价','strike':'模型行权价','selection':'模型选约方式','option_price_cap':'单张严格上限 ($)',
                    'fee':'费用 ($)','net_profit':'净盈亏 ($)','buy_name':'买入想法','sell_name':'卖出方法','exit_reason':'退出原因'})
                table['模型选约方式']=table['模型选约方式'].replace({'model_atm':'模型平值','model_budget_otm':'模型预算价外'})
                table['退出原因'] = table['退出原因'].map(lambda x: REASONS.get(x,x))
            else:
                table = pd.DataFrame([{'时间（纽约）':r['time'],'事件':r['kind'],'标的':r.get('symbol','—'),
                    '组合ID':r.get('combo_id','—'),'原因':REASONS.get(r.get('reason'),r.get('reason','')),
                    '权益 ($)':r.get('equity'),'现金 ($)':r.get('cash')} for r in rows])
            st.dataframe(table, hide_index=True, width='stretch')
            if st.checkbox('查看本页完整字段'):
                st.json(rows)
        else:
            st.info('当前标的和日期没有明细记录。')
    if record['status'] not in ('queued','running'):
        st.caption('完整ZIP始终导出整轮回放，不受明细筛选影响。')
        if st.button('生成完整日志下载文件（ZIP）'):
            st.session_state['replay_export_'+selected] = str(book.export_zip(selected))
        exported = st.session_state.get('replay_export_'+selected)
        if exported and Path(exported).exists():
            with open(exported, 'rb') as f:
                st.download_button('下载完整记录', f, file_name=selected+'.zip', mime='application/zip')
            st.caption('包含参数、代码/规则/数据哈希快照、每日结果、标的及组合统计、全部逐笔交易与JSONL事件日志。旧导出文件可点击生成按钮更新。')
