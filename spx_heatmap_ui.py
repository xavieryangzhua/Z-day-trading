"""SPX intraday heatmap page; rendering reads a shared snapshot only."""
from datetime import datetime, timedelta
from html import escape

import streamlit as st
import altair as alt
import streamlit.components.v2 as components
import live_profile
import spx_manual_ui

from spx_heatmap import Feed, NY
from spx_gamma import profile as gamma_profile
from paper_calendar import session
from spx_summary import summarize, SignalHold, displayed_flow
from spx_flow_history import FlowHistory
from spx_flow_motion import FlowMotion, MotionTrend

MODES = {'未平仓量 + 近 1 分钟成交': 'flow', '今日累计成交': 'volume', '未平仓量（OI）': 'oi', 'Gamma 敞口估算': 'gross'}


@st.cache_resource
def feed(port):
    # Flow events v4: old read-only collector paused before enabling event counters.
    collector = Feed(port)
    return collector


@st.cache_resource
def flow_history(port):
    # Separate cache: UI history must not replace/restart the running IB collector.
    return FlowHistory()


@st.cache_resource
def motion_history(port):
    return FlowMotion()


@st.cache_resource
def motion_trend_history(port):
    return MotionTrend()


@st.cache_resource
def cumulative_trend_history(port):
    # Isolated from old tabs still recording snapshots without event counters.
    return MotionTrend()


def motion_trend_panel(history,now,seconds,cumulative=None):
    minutes=st.segmented_control('新增净量趋势 · Call / Put',[5,15,30],default=15,
        format_func=lambda n:f'{n} 分钟',key='hm_motion_minutes') or 15
    rows=[]
    for code,name in [('C','Call'),('P','Put')]:
        for row in MotionTrend.view(history,now,seconds,minutes,code):
            if row['series']=='新增净量':
                rows.append(dict(row,side=name,segment=f'{code}-{row["segment"]}'))
    left,right=st.columns(2)
    with left:
        st.caption(f'新增净量 · 最近约 {seconds} 秒')
        motion_line_chart(rows,now,seconds,minutes)
    with right:
        st.caption('累计净量 · 当前范围内分段从零累计')
        motion_line_chart(MotionTrend.cumulative_view(cumulative if cumulative is not None else history,now,minutes),
                          now,seconds,minutes,cumulative=True)
    st.caption('每2秒刷新 · 左：短时新增估买 − 估卖；右：成交计数差额累计，不累加重叠窗口。'
               '累计从所选范围内首个有效点起算；换档、缺数据或断流后断线并重新从零起算，部分数据虚线。'
               '新图从启用后记录，不回填旧历史；净量不是资金流入或指数方向。')


def motion_line_chart(rows,now,seconds,minutes,cumulative=False):
    if not rows:
        st.caption('等待有效成交计数，从启用后记录。' if cumulative else
                   f'Call / Put 新增净量等待可比较数据；每点观察此前约 {seconds} 秒。')
        return
    start=(now-timedelta(minutes=minutes)).astimezone(NY).replace(tzinfo=None).isoformat()
    end=now.astimezone(NY).replace(tzinfo=None).isoformat()
    x=alt.X('time:T',title='纽约时间',scale=alt.Scale(domain=[start,end]),
            axis=alt.Axis(format='%H:%M',tickCount=6,grid=False))
    base=alt.Chart(alt.Data(values=rows)).encode(x=x,
        y=alt.Y('value:Q',title='分段累计净量（张）' if cumulative else f'近{seconds}秒新增净量（张）',scale=alt.Scale(zero=True)),
        color=alt.Color('side:N',title=None,scale=alt.Scale(
            domain=['Call','Put'],range=['#087f8c','#8556a3']),
            legend=alt.Legend(orient='top',direction='horizontal')))
    tooltip=[alt.Tooltip('time:T',title='纽约时间',format='%H:%M:%S'),
        alt.Tooltip('side:N',title='类型'),alt.Tooltip('value:Q',title='新增净量',format='+,.0f'),
        alt.Tooltip('interval:Q',title='实际间隔（秒）',format='.1f'),alt.Tooltip('scope:N',title='可比较档位'),
        alt.Tooltip('new_buy:Q',title='新增估买',format=',.0f'),alt.Tooltip('new_sell:Q',title='新增估卖',format=',.0f'),
        alt.Tooltip('old_buy:Q',title='移出估买',format=',.0f'),alt.Tooltip('old_sell:Q',title='移出估卖',format=',.0f'),
        alt.Tooltip('new_unknown:Q',title='新增未判',format=',.0f'),alt.Tooltip('old_unknown:Q',title='移出未判',format=',.0f')]
    if cumulative:
        tooltip=[alt.Tooltip('time:T',title='纽约时间',format='%H:%M:%S'),
            alt.Tooltip('side:N',title='类型'),alt.Tooltip('value:Q',title='累计净量（张）',format='+,.0f'),
            alt.Tooltip('started:T',title='本段起点',format='%H:%M:%S'),alt.Tooltip('scope:N',title='统计档位'),
            alt.Tooltip('new_buy:Q',title='本段累计估买',format=',.0f'),
            alt.Tooltip('new_sell:Q',title='本段累计估卖',format=',.0f'),
            alt.Tooltip('new_unknown:Q',title='本段累计未判',format=',.0f')]
    line=base.mark_line(strokeWidth=2).encode(detail='segment:N',order='time:T',
        strokeDash=alt.StrokeDash('quality:N',scale=alt.Scale(domain=['完整','部分数据'],range=[[1,0],[5,3]]),legend=None))
    dots=base.mark_circle(size=16,opacity=.45).encode(tooltip=tooltip)
    zero=alt.Chart(alt.Data(values=[{'value':0}])).mark_rule(color='#77838e',strokeDash=[3,3]).encode(y='value:Q')
    st.altair_chart(alt.layer(zero,line,dots).properties(height=160).configure_view(stroke=None),
                   width='stretch',key='hm_cumulative_trend_chart' if cumulative else 'hm_motion_trend_chart')


def flow_motion_panel(data, now, port):
    title,control=st.columns([2,1])
    title.caption('新增成交净量 · Call / Put 对比',help=(
        '按收到的RT77成交增量逐笔分类计数；新增是本机新收到，不代表买入开仓。'
        '移出是成交超过60秒离开统计窗口，不是撤单、卖出或平仓。'
        '新增贡献=新增估买−新增估卖；移出贡献=移出估卖−移出估买。'
        '两者相加=同一组可比较合约的原始净量变化；不解释距离权重变化。'
        '只统计观察期间连续有效、计数未重置的合约，缺失或换档不当成成交。'))
    seconds=control.segmented_control('变化观察窗口',[2,10,30],default=10,
        format_func=lambda n:f'{n} 秒',key='hm_motion_seconds',label_visibility='collapsed') or 10
    history=motion_trend_history(port)
    result=MotionTrend.observe(history,motion_history(port),data,now)[seconds]
    cumulative=cumulative_trend_history(port)
    MotionTrend.observe(cumulative,motion_history(port),data,now)
    if result['reason']:
        st.caption(result['reason'])
        motion_trend_panel(history,now,seconds,cumulative)
        return
    motion_trend_panel(history,now,seconds,cumulative)
    with st.expander('变化来源明细 · 新增估买/估卖与旧成交移出',expanded=False):
        flow_motion_details(result)


def flow_motion_details(result):
    headers=['类型','新增估买','新增估卖','新增净量','移出估买','移出估卖','移出贡献','净量变化','可比较档位']
    body=[];notes=[]
    for side,name in [('C','Call'),('P','Put')]:
        item=result['sides'][side]
        inc,out=item['incoming'],item['outgoing']
        scope=('完整' if item['used']==item['total'] and item['used'] else '部分数据' if item['used'] else '等待计数')
        cells=[name,fmt(inc[0]) if inc else '—',fmt(inc[1]) if inc else '—',
               fmt(item['new_net']),fmt(out[0]) if out else '—',fmt(out[1]) if out else '—',
               fmt(item['expiry_net']),fmt(item['delta']),f'{scope} {item["used"]}/{item["total"]}']
        rendered=[]
        for i,value in enumerate(cells):
            num={3:item['new_net'],6:item['expiry_net'],7:item['delta']}.get(i)
            if num is not None:
                color='#087f45' if num>0 else '#c42b35' if num<0 else '#52606d'
                value=f'<span style="color:{color};font-weight:600">{num:+,.0f}</span>'
            rendered.append(f'<td>{value}</td>')
        body.append('<tr>'+''.join(rendered)+'</tr>')
        if inc:
            notes.append(f'{name} 新增未判 {inc[2]:,.0f} / 移出未判 {out[2]:,.0f} 张')
    st.markdown('<div class="spx-flow-strip"><table class="spx-motion-table"><thead><tr>'+
        ''.join(f'<th>{h}</th>' for h in headers)+'</tr></thead><tbody>'+''.join(body)+
        '</tbody></table></div>',unsafe_allow_html=True)
    st.caption(f'实际间隔 {result["seconds"]:.1f} 秒 · 原始张数：新增净量 + 移出贡献 = 可比较档位净量变化。'
               '移出旧估卖会推高净量，但不代表新增买入。')
    if notes:st.caption('；'.join(notes)+'。换档、缺数据、重置的合约不参与比较；不按零处理。')


def flow_history_panel(data, now, port):
    history = flow_history(port)
    # Use current methods with the compatible cached object, preserving net history
    # across this display-only upgrade without touching the IB collector.
    FlowHistory.observe(history, data, now)
    a, b = st.columns([1, 2])
    minutes = a.segmented_control('趋势范围', [5, 15, 30], default=15,
                                 format_func=lambda x: f'{x} 分钟', key='hm_flow_minutes') or 15
    mode = b.segmented_control('趋势口径', ['原始净量', '距离加权值'], default='原始净量',
                               key='hm_flow_history_metric') or '原始净量'
    left, right = st.columns(2)
    with left:
        st.caption('估买 − 估卖 · '+mode)
        lines, markers = FlowHistory.view(history, now, minutes, 'net' if mode == '原始净量' else 'weighted')
        flow_trend_chart(lines, markers, now, minutes, mode, 'hm_flow_history_chart')
    with right:
        st.caption('总成交量 · 显示档位合计 · 近60秒')
        lines, markers = FlowHistory.view(history, now, minutes, 'traded')
        flow_trend_chart(lines, markers, now, minutes, '总成交量', 'hm_volume_history_chart')
    st.caption('每2秒采样 · 每点为当时近60秒数值，非累计量 · 部分数据按已有档位小计（虚线）；参与档位变化时断线，金色竖线标记换档。'
               '总成交量包含无法判断主动方向的成交；净量正负不是指数方向。页面开启时记录，最多保留30分钟；程序重启后清空。')


def flow_trend_chart(lines, markers, now, minutes, mode, key):
    volume = mode == '总成交量'
    if not lines:
        st.caption('趋势等待有效成交量窗口（约60秒）。' if volume else
                   '趋势等待有效买卖估算；从本次采集开始积累，最多保留30分钟，不回填历史。')
        return
    start = (now-timedelta(minutes=minutes)).astimezone(NY).replace(tzinfo=None).isoformat()
    end = now.astimezone(NY).replace(tzinfo=None).isoformat()
    x = alt.X('time:T', title='纽约时间', scale=alt.Scale(domain=[start, end]),
              axis=alt.Axis(format='%H:%M', tickCount=6, grid=False))
    y = alt.Y('value:Q', title='近60秒总成交 · 张' if volume else ('近60秒净量 · 张' if mode == '原始净量' else '近60秒加权值'),
              scale=alt.Scale(zero=True))
    color = alt.Color('side:N', title=None, scale=alt.Scale(
        domain=['Call', 'Put'], range=['#087f8c', '#8556a3']),
        legend=alt.Legend(orient='top', direction='horizontal'))
    tooltip = [alt.Tooltip('time:T', title='纽约时间', format='%H:%M:%S'),
               alt.Tooltip('side:N', title='类型'),
               alt.Tooltip('value:Q', title=mode, format=',.0f' if volume else '+,.1f'),
               alt.Tooltip('scope:N', title='统计档位'),
               alt.Tooltip('spot:Q', title='当时SPX', format=',.2f'),
               alt.Tooltip('low:Q', title='最低行权价'),
               alt.Tooltip('high:Q', title='最高行权价')]
    if not volume:
        tooltip += [alt.Tooltip('coverage:Q', title='分类覆盖', format='.1%'),
                    alt.Tooltip('unknown:Q', title='未判 · 张', format=',.0f')]
    base = alt.Chart(alt.Data(values=lines)).encode(x=x, y=y, color=color)
    curve = base.mark_line(strokeWidth=2).encode(detail='segment:N', order='time:T',
        strokeDash=alt.StrokeDash('quality:N', scale=alt.Scale(
            domain=['完整','部分数据'], range=[[1,0],[5,3]]), legend=None))
    dots = base.mark_circle(size=18, opacity=.45).encode(tooltip=tooltip)
    zero = alt.Chart(alt.Data(values=[{'value': 0}])).mark_rule(
        color='#77838e', strokeDash=[3, 3]).encode(y='value:Q')
    layers = [zero, curve, dots]
    if markers:
        layers.append(alt.Chart(alt.Data(values=markers)).mark_rule(
            color='#b08036', strokeDash=[4, 4]).encode(x=x, tooltip=[
                alt.Tooltip('time:T', title='纽约时间', format='%H:%M:%S'),
                alt.Tooltip('event:N', title='事件'),
                alt.Tooltip('low:Q', title='新范围下限'),
                alt.Tooltip('high:Q', title='新范围上限')]))
    chart = alt.layer(*layers).properties(height=170).configure_view(stroke=None)
    st.altair_chart(chart, width='stretch', key=key)


def fmt(v, decimals=0):
    return '—' if v is None else f'{v:,.{decimals}f}'


def change_label(current, previous):
    if current is None or previous is None:
        return '—'
    if previous == 0:
        return '0.0%' if current == 0 else '从 0 增加'
    change = (current-previous)/previous*100
    return '0.0%' if abs(change) < .05 else f'{change:+.1f}%'


HEATMAP = components.component('spx_order_heatmap',
    html='<div class="heatmap-root"></div>',
    js="""export default function(component) {
        const root = component.parentElement.querySelector('.heatmap-root');
        const previous = root.querySelector('.spxwrap');
        const scrollTop = previous?.scrollTop || 0;
        const scrollLeft = previous?.scrollLeft || 0;
        root.innerHTML = component.data;
        const scroller = root.querySelector('.spxwrap');
        scroller.scrollTop = scrollTop;
        scroller.scrollLeft = scrollLeft;
        root.querySelectorAll('button[data-con-id]').forEach(button => {
            button.onclick = () => component.setTriggerValue('selected', {
                con_id: Number(button.dataset.conId), strike: Number(button.dataset.strike),
                right: button.dataset.right, expiry: button.dataset.expiry
            });
        });
        return () => { root.querySelectorAll('button').forEach(button => button.onclick = null); };
    }""")


def change_class(current, previous):
    if current is None or previous is None or current == previous:
        return 'unchanged'
    return 'increase' if current > previous else 'decrease'


def table_html(rows, key, spot, prior, expiry, paused=False):
    """Only numeric contract fields and controlled labels enter this HTML."""
    marker = spot if spot is not None else prior
    closest = min((k for k,_ in rows), key=lambda k: abs(k-marker)) if marker and rows else None
    fields = {'flow': ('oi', 'flow'), 'volume': ('volume', 'flow'),
              'oi': ('oi', 'volume'), 'gross': ('gross', 'oi')}[key]
    labels = {'oi': 'OI · 张', 'flow': '近 1 分钟 · 张', 'volume': '今日成交 · 张',
              'gross': 'Gamma · 百万美元 / 1%'}
    shaded = fields if key == 'flow' else (key,)
    peaks = {field: max((leg[field] for _, legs in rows for leg in legs.values()
                         if leg[field] is not None), default=0) for field in shaded}
    headers = ''.join(''.join(f'<th>{right} {labels[field]}</th>' for field in fields)+'<th>选约</th>'
                      for right in ('Call', 'Put'))

    def cells(side, right, strike):
        color = '16,125,126' if right == 'C' else '141,83,157'
        result = []
        for field in fields:
            value = side.get(field)
            label = fmt(value, 2 if field == 'gross' else 0)
            tint = 0
            if field in peaks and value and peaks[field]:
                tint = .07 + .40*(value/peaks[field])**.5
            change = ''
            if key == 'flow':
                previous = side.get(field+'_previous')
                change = f' <span class="change {change_class(value,previous)}">{change_label(value,previous)}</span>'
                if field == 'flow':
                    estimate=side.get('aggressor')
                    if estimate is None:
                        status='行情已暂停' if paused else side.get('aggressor_status','等待新版行情采集器 / 重新开启行情')
                        change += f'<div class="estimate">{escape(status)}</div>'
                    else:
                        coverage=fmt(estimate['coverage']*100,1)+'%' if estimate['coverage'] is not None else '—'
                        share=fmt(estimate['buy_share']*100,1)+'%' if estimate['buy_share'] is not None else '—'
                        change += (f'<div class="estimate"><span class="increase">估买 {fmt(estimate["buy"])}</span> · '
                                   f'<span class="decrease">估卖 {fmt(estimate["sell"])}</span> · 未判 {fmt(estimate["unknown"])}</div>'
                                   f'<div class="estimate">分类覆盖 {coverage} · 买占已判 {share}</div>')
            result.append(f'<td style="background:rgba({color},{tint:.3f})"><b>{label}</b>{change}</td>')
        con_id = int(side.get('con_id',0))
        disabled = '' if con_id and expiry.isdigit() and len(expiry)==8 else 'disabled'
        name = 'Call' if right=='C' else 'Put'
        result.append(f'<td><button {disabled} data-con-id="{con_id}" data-strike="{float(strike)}" '
                      f'data-right="{right}" data-expiry="{expiry if expiry.isdigit() else ""}">买 {name}</button></td>')
        return ''.join(result)

    body = []
    for strike, legs in rows:
        tag = ('现价最近' if spot is not None else '昨收最近') if strike == closest else ''
        offset = f'{strike-spot:+.1f}' if spot is not None else '—'
        body.append(f'<tr class="{"near" if tag else ""}"><th>{strike:g} <small>{tag}</small></th>'
                    f'<td>{offset}</td>{cells(legs.get("C", {}),"C",strike)}{cells(legs.get("P", {}),"P",strike)}</tr>')
    return ("""<style>.spxwrap{overflow:auto;max-height:520px;font-family:inherit;color:#20262d}
    .spxmap{width:100%;min-width:760px;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:.8rem}
    .spxmap th,.spxmap td{padding:.2rem .4rem;border-bottom:1px solid #e6ebee;text-align:right}
    .spxmap thead th{position:sticky;top:0;z-index:2;background:#f4f7f7;color:#435158;font-weight:600}.spxmap th:first-child{text-align:left}
    .spxmap .near th{border-left:3px solid #bd7922;background:#fff2d9}.spxmap small{color:#835311}
    .change{font-weight:650;font-size:.72rem;margin-left:4px}.increase{color:#087f45}.decrease{color:#c42b35}
    .unchanged{color:#52606d}.spxmap button{border:1px solid #c9d3d9;background:white;color:#263942;
    border-radius:6px;padding:5px 8px;min-height:32px;cursor:pointer;white-space:nowrap}.spxmap button:hover{border-color:#167568}
    .spxmap button:disabled{opacity:.4;cursor:default}
    .estimate{font-size:.72rem;color:#485660;white-space:nowrap;margin-top:1px}
    </style><div class="spxwrap" role="region" aria-label="SPX 行情表" tabindex="0"><table class="spxmap"><thead><tr><th>行权价</th><th>距现价 · 点</th>"""
            +headers+'</tr></thead><tbody>'+''.join(body)+'</tbody></table></div>')


def show_table(rows, key, spot, prior, expiry, paused=False):
    result = HEATMAP(data=table_html(rows,key,spot,prior,expiry,paused),key='hm_order_table',
                     on_selected_change=lambda:None)
    if result.selected:
        selection = result.selected
        valid = any(selection == dict(con_id=side.get('con_id'),strike=strike,right=right,expiry=expiry)
                    for strike,legs in rows for right,side in legs.items())
        if valid:
            spx_manual_ui.select_contract(selection)
            st.rerun(scope='app')


def flow_totals_panel(data, now):
    totals=displayed_flow(data,now)
    def signed(value,decimals=0):
        if value is None:return '—'
        color='#087f45' if value>0 else '#c42b35' if value<0 else '#52606d'
        return f'<span style="color:{color};font-weight:600">{value:+,.{decimals}f}</span>'
    st.caption('显示范围汇总 · 近60秒总成交与估买 − 估卖',help=(
        f'行权价 {fmt(totals["low"])}–{fmt(totals["high"])}；基准现价 {fmt(totals["spot"],2)}。仅此窗口，不是全市场。\n\n'
        '总成交量 = 已有数据档位各合约近60秒成交量之和（来自IBKR累计成交量差），含未能分类的成交，不是今日累计量。'
        '成交与买卖估算分别统计；缺档时显示部分数据小计，不补零、不放大到17档，全部缺失才留空。'
        '与RT77买卖估算是不同数据流，不强求总成交量等于估买+估卖+未判。\n\n'
        '原始净量 = Σ（估买 − 估卖）。加权值 = Σ（各档净量 × 权重）。'
        '权重 = max(0.1, 1 + 0.1 ×（行权价 − 现价）÷ 5)。按点差连续计算：现价1倍，上方5点1.1倍，下方5点0.9倍；Call、Put相同。\n\n'
        '加权值不是实际成交张数。正负分别表示对应口径下估买／估卖较多，不直接表示指数涨跌。'
        '未判量仅包括已参与档位的未判成交，不包含缺失档位；分类比例也仅针对参与档位。部分数据不是全窗口总量。\n\n'
        '每2秒更新；现价变动或窗口换档也会改变加权值。此项仅展示，不参与规则评分或下单。'))
    headers=''
    body=''
    def subtotal_label(used):
        if 0<used<totals['total']:
            return f'<small style="display:block;color:#986000;white-space:nowrap" title="已有档位小计">部分数据 · {used}/{totals["total"]} 档</small>'
        return ''
    for side,name in [('C','Call'),('P','Put')]:
        item=totals['sides'][side]
        vol_label=subtotal_label(item['traded_used'])
        net_label=subtotal_label(item['used'])
        headers+=(f'<th>{name} 总成交 · 张{vol_label}</th><th>{name} 净量 · 张{net_label}</th>'
                  f'<th>{name} 加权值{net_label}</th><th>{name} 未判 · 张{net_label}</th>')
        body+=(f'<td><strong>{fmt(item["traded"])}</strong></td><td>{signed(item["net"])}</td>'
               f'<td>{signed(item["weighted"],1)}</td><td>{fmt(item["unknown"])}</td>')
    st.markdown('<div class="spx-flow-strip"><table class="spx-flow-totals"><thead><tr>'+headers+
                '</tr></thead><tbody><tr>'+body+'</tr></tbody></table></div>',
                unsafe_allow_html=True)
    labels=[]
    for side,name in [('C','Call'),('P','Put')]:
        item=totals['sides'][side]
        coverage=f'{item["coverage"]:.0%}' if item['coverage'] is not None else '—'
        labels.append(f'{name} 成交 {item["traded_used"]}/{totals["total"]} 档 · 估算 {item["used"]}/{totals["total"]} 档 · 分类 {coverage}')
    st.caption('；'.join(labels))
    missing=[]
    for side,name in [('C','Call'),('P','Put')]:
        item=totals['sides'][side]
        for label,field,count in [('成交','traded_contributors','traded_used'),('估算','contributors','used')]:
            if 0<item[count]<totals['total']:
                included={k for k,_ in item[field]}
                strikes='、'.join(f'{k:g}' for k,_ in data.get('rows',[]) if k not in included)
                missing.append(f'{name} {label}缺失：{strikes}')
    if missing:st.caption('；'.join(missing)+'。缺失档位未计入小计。')
    if totals['reason']:st.caption(totals['reason'])


def summary_panel(data, border=True):
    now=datetime.now(NY)
    result=summarize(data,now)
    snapshot,commands=spx_manual_ui.book.read()
    settings=live_profile.defaults()
    account_ready=(spx_manual_ui.book.fresh(snapshot) and
                   (snapshot.get('account'),snapshot.get('port'))==(settings.get('account'),settings.get('port')))
    blockers=[]
    if not account_ready:
        blockers.append('手动账户状态未核对，暂不提示新增买入。')
    elif snapshot.get('positions') or snapshot.get('orders') or any(
            c['kind']=='order' and c['state'] in ('pending','sending','working','unknown')
            and c['payload'].get('account')==snapshot.get('account') for c in commands):
        blockers.append('已有 SPX 持仓或待处理订单：先管理原仓位 / 挂单。')
    if snapshot.get('conflict'):
        blockers.append('SPX 正由自动策略管理，摘要不提示另开手动仓位。')
    tracker=st.session_state.setdefault('hm_summary_hold',SignalHold())
    candidate=None if blockers else result['candidate']
    ready,elapsed=tracker.update(candidate,result['strikes'],data['when'].timestamp() if data.get('when') else None)
    suggestion=f'偏向买 {candidate}' if ready else '观望'
    with st.container(border=border):
        st.subheader('交易参考摘要 · 实验规则')
        a,b,c,d=st.columns([1.3,1,1,1])
        a.metric('参考倾向',suggestion)
        b.metric('Call 规则评分',f'{result["call_score"]} / 100' if result['call_score'] is not None else '—')
        c.metric('Put 规则评分',f'{result["put_score"]} / 100' if result['put_score'] is not None else '—')
        d.metric('历史胜率','尚未验证')
        st.caption('实验评分 ≠ 盈利概率 · 胜率未验证 · 不自动下单')
        main_reason=(blockers+result['risks']+result['reasons'])
        if candidate and not ready:
            st.caption(f'{candidate} 条件确认中：{min(elapsed,15)} / 15 秒；暂时观望。')
        elif ready:
            st.caption('方向与放量已连续满足规则；条件失效即回到观望。')
        elif main_reason:
            st.caption(main_reason[0])
        with st.expander('评分规则、失效条件与胜率口径'):
            st.caption('评分表示当前数据符合规则的程度，不是盈利概率或已验证的交易优势；不自动下单，也不替你选择合约、张数或止损。')
            if candidate and not ready:
                st.info(f'{candidate} 条件暂时满足，持续确认 {min(elapsed,15)} / 15 秒；未确认前保持观望。')
            elif ready:
                st.info(f'价格、近现价买卖估算与成交活跃度连续满足规则。仅供参考；方向条件不满足即退回观望。')
            for reason in blockers+result['reasons']+result['risks']:
                st.caption(reason)
            if result['strikes']:
                st.caption('摘要观察行权价：'+' / '.join(f'{k:g}' for k in result['strikes'])+'；大百分比但小成交量不单独加分。')
            when=data.get('when')
            if when and data.get('rows') and data.get('status')=='running' and 0<=(now-when).total_seconds()<=10:
                span=session(when.date())
                years=(span[1]-when).total_seconds()/(365*24*3600) if span else 0
                gamma=gamma_profile(data['rows'],data.get('spot'),years)
                note={'正 Gamma':'模型正 Gamma：留意突破后回撤；不因此直接看多。',
                      '负 Gamma':'模型负 Gamma：涨跌都可能加速；不因此直接看空。',
                      '近中性':'模型接近中性：不把中性位当作回归目标。',
                      '不可用':'Gamma 输入未完整，暂不评价波动环境。'}[gamma['state']]
                st.caption(note+' Gamma 和 OI 不作为方向评分；持仓假设及覆盖范围见下方。')
            st.write('近现价5个行权价，Call和Put分别至少50张已判成交且分类覆盖率至少60%；前一分钟总成交至少50张。两个一分钟窗口、指数一分钟历史须完整。')
            st.write('买卖方向差 = [Call的(估买−估卖)/(估买＋估卖) − Put的同一比值] / 2。这只是成交估算的启发式映射，不识别开平仓、组合腿或参与者身份，不是实际资金流。')
            st.write('方向分40：方向差绝对值达到0.40得满分；价格分40：SPX一分钟涨跌达到0.06%得满分；同向放量分20：成交量达到前一分钟1.50倍得满分。各项线性计分并封顶，涨与偏Call加给Call，跌与偏Put加给Put；不同向不加放量分。')
            st.write('偏向买入须同时满足：价格与估算同向、方向差至少0.15、指数变动至少0.02%、量比至少1.10、领先方向至少65分，并持续15秒。条件不满足、数据过期、换档、暂停或已有持仓/挂单即回到观望。连续刷新不是独立样本。')
            st.write('以上阈值为初始人工规则，未经回测优化。尚无按此规则、指定合约、入场/退出及费用计算的样本外成交结果，因此不填写胜率，也不套用其他策略的历史胜率。')


def gamma_panel(data, paused=False):
    st.subheader('Gamma 中性位估算 · 局部 0DTE')
    when=data['when']
    span=session(when.date())
    years=(span[1]-when).total_seconds()/(365*24*3600) if span else 0
    result=gamma_profile(data['rows'],data['spot'],years)
    if paused:
        st.info('以下为暂停时的模型结果，不是当前实时状态。')
    level=result['level'];spot=data['spot']
    a,b,c=st.columns(3)
    missing_label=('等待数据' if result['net'] is None else ('无唯一零点' if result['state']=='近中性' else '区间无零点'))
    a.metric('中性位（估算）',fmt(level,1) if level is not None else missing_label)
    relation='暂不可比较' if level is None else ('接近中性位' if abs(spot-level)<.05 else f'{"上方" if spot>level else "下方"} {abs(spot-level):.1f} 点')
    b.metric('现价位置',relation)
    c.metric('Gamma 状态',result['state'])
    st.caption(f'局部0DTE · Call正/Put负假设 · 数据完整 {result["used"]}/{result["total"]} 档')
    if result['reason']:
        st.caption(result['reason'])
    elif result['low'] is not None:
        st.caption(f'扫描 {result["low"]:g}–{result["high"]:g} · 净 Gamma {fmt(result["net"],3)} 百万美元 / 1%')
    with st.expander('Gamma 模型假设与限制'):
        st.caption('持仓假设：Call OI 记正、Put OI 记负；不是已知做市商净仓位。仅当前订阅行权价，非全市场 Gamma；仅供参考，不触发下单。')
        if result['low'] is not None:
            st.caption(f'扫描 {result["low"]:g}–{result["high"]:g}；双侧 OI / IV 完整 {result["used"]}/{result["total"]} 档。'
                       f'现价净 Gamma：{fmt(result["net"],3)} 百万美元 / 指数变动1%。')
        if result['reason']:
            st.caption(result['reason'])
        if len(result['roots'])>1:
            st.caption('全部过零点：'+'、'.join(fmt(x,1) for x in result['roots']))
        st.write('按最新有效 IBKR 模型 IV 固定波动率，用 Black–Scholes 在不同指数价格重算各合约 Gamma，再乘 OI、100乘数、指数价格²和1%。Call 加、Put 减。到期时间按当日现金时段收盘；简化取利率和分红率为0。')
        st.write('扫描仅限当前订阅行权价最小值至最大值；任何一档缺少双侧 OI / 新鲜 IV 都暂不输出状态。OI 通常为上日清算值，不含完整盘中新仓。换窗、IV 和时间变化都会移动估算结果；正负状态由现价净 Gamma 算出，不由现价在线上或线下硬套。中性位不是目标价或必然支撑阻力。')


def board(data, key, paused=False):
    if data.get('message'):
        st.info(data['message'])
    elif not paused and (datetime.now(NY)-data['when']).total_seconds() > 10:
        st.warning('采集器未及时更新，已隐藏上一帧。')
    else:
        rows, spot, prior = data['rows'], data['spot'], data['prior']
        when = data['when']
        phase = '常规时段' if data['cash'] else '盘前'
        st.caption(f'{when:%Y-%m-%d} 到期 · {phase} · 最后采集 {when:%H:%M:%S} 纽约 · '
                   f'{len(rows)} 个行权价 / {data["lines"]} 条订阅')
        if spot is None:
            st.info(f'{"盘前" if not data["cash"] else "暂未收到新鲜 SPX 指数价"}：'
                    f'昨收 {fmt(prior,2)} 仅作参考，现价距离和美元 Gamma 暂不显示。')
        by_strike = []
        for k, sides in rows:
            c = sides.get('C', {}).get(key)
            p = sides.get('P', {}).get(key)
            if c is not None and p is not None:
                by_strike.append((c+p,k))
        hot = max(by_strike, default=(0,None))
        st.caption(f'**SPX {fmt(spot,2)}** · 当前视图最热 {fmt(hot[1]) if hot[0]>0 else "—"} · 双侧完整 {len(by_strike)}/{len(rows)} 档')
        show_table(rows,key,spot,prior,data['expiry'],paused)
        with st.expander('行情表读法与估算口径'):
            if key == 'oi':
                st.caption('未平仓量（张）按交易日清算，盘中通常显示上一交易日的持仓。旁列为今日累计成交量。')
            if key=='flow' and len(by_strike)<len(rows):
                st.caption('连续采集满 1 分钟后显示成交量。预热期间可先看已收到的 OI。')
            if key == 'flow':
                st.caption('OI 与 1 分钟前比较，盘中通常不变。成交量比较最近 60 秒与此前 60 秒，每 2 秒刷新；需连续采集满 2 分钟。')
                st.caption('变化 =（当前值 − 对比值）÷ 对比值。基数为零时显示“从 0 增加”，两者均为零显示 0%。— 表示数据不足。两项张数分别着色。百分比增加为绿色，减少为红色。')
                st.caption('主动买卖估算：成交价等于新鲜卖一→估买（绿），等于买一→估卖（红）；其他及缺失成交量归未判。需采集满60秒，每2秒刷新。分类覆盖=已判/RT成交量；买占已判不含未判，低覆盖时不能代表全部成交。')
                st.caption('这是 IBKR RTTradeVolume 与接收时盘口的估算，非交易所买卖标记；其成交口径与上方总量不同，不能相加对齐。不区分开平仓或多腿策略，不能直接推断 SPX 涨跌。')
            else:
                st.caption('颜色越深，当前窗口内数值越大；Call 与 Put 共用色阶。— 表示不可用，0 表示已收到零值。')
    for note in data.get('notes', []):
        if not paused:
            st.warning(note)
    if data.get('error') and not paused:
        with st.expander('连接错误详情'):
            st.code(data['error'],language=None)


@st.fragment(run_every=2)
def live_board(key, port):
    collector = feed(port)
    data = collector.snapshot()
    status = data['status']
    a,b,c,status_box = st.columns([1,1,1,3])
    changed = False
    if a.button('继续行情' if status=='paused' else '开启行情',key='hm_feed_start',
                disabled=status=='running',use_container_width=True):
        collector.start()
        changed = True
    if b.button('暂停行情',key='hm_feed_pause',disabled=status!='running',use_container_width=True):
        collector.pause()
        changed = True
    if c.button('停止行情',key='hm_feed_stop',disabled=status=='stopped',use_container_width=True):
        collector.stop()
        changed = True
    if changed:
        st.rerun()
    label = {'running':'已开启','paused':'已暂停','stopped':'已停止'}[status]
    status_box.caption(f'行情：{label} · 本机 {port} · 每2秒刷新')
    left,right=st.columns(2,border=True)
    with left:
        summary_panel(data,border=False)
    with right:
        if data.get('rows') and data.get('when') and (status=='paused' or 0<=(datetime.now(NY)-data['when']).total_seconds()<=10):
            gamma_panel(data,paused=status=='paused')
        else:
            st.subheader('Gamma 中性位估算 · 局部 0DTE')
            st.caption('等待新鲜行情，收到完整数据后显示估算结果。')
    with st.container(border=True):
        now = datetime.now(NY)
        flow_totals_panel(data,now)
        flow_motion_panel(data,now,port)
        flow_history_panel(data,now,port)
    if status=='stopped':
        st.info('行情已停止。点击「开启行情」连接 Gateway 并开始采集。')
    elif status=='paused':
        st.info('行情已暂停，不再重连。下方为暂停前的最后一帧，不是实时数据；继续后重新累计 1 分钟。')
        if data.get('rows'):
            board(data,key,paused=True)
    else:
        board(data, key)


def render():
    st.markdown("""<style>
    [data-testid="stMainBlockContainer"]:has(.st-key-spx_dashboard){padding-top:2rem;padding-bottom:1rem}
    .st-key-spx_dashboard [data-testid="stVerticalBlock"]{gap:.4rem}
    .st-key-spx_dashboard [data-testid="stHorizontalBlock"]{gap:.7rem}
    .st-key-spx_dashboard h1{font-size:1.5rem;padding:.2rem 0}
    .st-key-spx_dashboard h3{font-size:1rem;padding:.15rem 0}
    .st-key-spx_dashboard [data-testid="stMetricValue"]{font-size:1.25rem}
    .st-key-spx_dashboard [data-testid="stMetricLabel"] p{font-size:.78rem}
    /* Streamlit offsets its default paragraph margin by -1rem on the wrapper.
       Reset both together so compact captions still occupy their full height. */
    .st-key-spx_dashboard [data-testid="stCaptionContainer"],
    .st-key-spx_dashboard [data-testid="stMarkdownContainer"]{margin-bottom:0}
    .st-key-spx_dashboard [data-testid="stCaptionContainer"]{color:#52606d;font-size:.8125rem;line-height:1.45}
    .st-key-spx_dashboard [data-testid="stCaptionContainer"] p{color:inherit;font-size:inherit;line-height:inherit;margin:0}
    .st-key-spx_dashboard [data-testid="stMarkdownContainer"] p{margin-bottom:.3rem}
    .st-key-spx_dashboard [data-testid="stMarkdownContainer"] p:last-child{margin-bottom:0}
    .st-key-spx_dashboard [data-testid="stExpander"] summary{padding:.4rem .6rem;min-height:32px}
    .st-key-spx_dashboard [data-testid="stVerticalBlockBorderWrapper"]{padding:.5rem}
    .st-key-spx_dashboard .spx-flow-strip{overflow-x:auto}
    .st-key-spx_dashboard .spx-flow-totals{width:100%;min-width:800px;margin:0;font-size:.8125rem;font-variant-numeric:tabular-nums;table-layout:fixed}
    .st-key-spx_dashboard .spx-flow-totals th,.st-key-spx_dashboard .spx-flow-totals td{padding:.2rem .35rem;text-align:right;border-bottom:1px solid #e6ebee}
    .st-key-spx_dashboard .spx-flow-totals td{font-size:1rem}
    .st-key-spx_dashboard .spx-flow-totals th:nth-child(5),.st-key-spx_dashboard .spx-flow-totals td:nth-child(5){border-left:2px solid #e6ebee}
    .st-key-spx_dashboard .spx-motion-table{width:100%;min-width:800px;margin:0;font-size:.75rem;font-variant-numeric:tabular-nums}
    .st-key-spx_dashboard .spx-motion-table th,.st-key-spx_dashboard .spx-motion-table td{padding:.2rem .3rem;text-align:right;border-bottom:1px solid #e6ebee;white-space:nowrap}
    @media(max-width:800px){.st-key-spx_dashboard [data-testid="stHorizontalBlock"]{flex-wrap:wrap}}
    </style>""",unsafe_allow_html=True)
    with st.container(key='spx_dashboard'):
        render_dashboard()


def render_dashboard():
    title,filters=st.columns([2,5])
    title.title('SPX 0DTE 热力图')
    mode = filters.segmented_control('热力指标',list(MODES),default=next(iter(MODES)),
                                selection_mode='single',key='spxw_metric',label_visibility='collapsed')
    settings = live_profile.defaults()
    port = settings.get('port') or 4002
    spx_manual_ui.connection(settings)
    spx_manual_ui.active_orders()
    spx_manual_ui.ticket()
    live_board(MODES.get(mode,'flow'), port)
    spx_manual_ui.positions_and_orders()
    with st.expander('数据口径与刷新'):
        st.markdown('''**成交量**是合约累计成交张数。近 1 分钟按两次累计值之差计算；
从连接时开始观察，不回填，不区分买卖主动方，也不能由 Call / Put 成交量推断看多或看空。

**主动买卖估算**另订阅 RTTradeVolume（375 / tick 77），只统计近60秒新收到的累计量增量。
末笔成交价恰好等于接收时卖一记估买、等于买一记估卖；盘口两侧须在2秒内更新且买一小于卖一，成交时间须在3秒内。
价差内、价差外、锁定盘口、过期盘口和累计增量中未收到明细的量均记未判，不按末笔方向分配整批增量。
重复或更旧的累计回报不重复计数；迟到的新增量记未判，不重置预热；新的累计量更正回退、延迟行情或断流才重新预热。覆盖率仅针对这一数据流，不是全市场完整率。
IBKR 不提供期权实时逐笔接口，盘口与成交存在时序误差；本估算没有开平仓和组合腿身份，不是可靠的净资金流或买卖建议。

**Gamma 敞口估算**按 Call / Put 分开，以百万美元计：
模型 Gamma × 最近公布的 OI × 100 × SPX 现价² × 1% ÷ 1,000,000。
它表示指数变动 1% 时对应的 Delta 名义金额变化规模，不代表做市商净仓位或目标价。
OI 通常来自上一交易日清算，不包含今天盘中新开的仓位。

**行情连接**使用已保存的 Live 端口，未配置时使用 Paper 4002。手动交易需连接账户并逐笔确认。每 2 秒刷新，最多订阅现价附近上下各 8 档；
指数移过约两档时移动窗口。开盘前可用昨收选档。断流或延迟数据不参与计算，
首次打开默认停止，点击「开启行情」才连接。暂停释放订阅并保留最后一帧，停止释放订阅并清空当前行情；两者都不再自动重连。趋势历史仍按30分钟保留，但不继续画新点。
离开页面约 45 秒后自动暂停；继续采集需再次预热。行情控制不影响手动交易服务、已有持仓或挂单。''')
