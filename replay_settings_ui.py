"""Small native controls; edits are session-local until a replay is submitted."""
import pandas as pd
import streamlit as st

import replay_parameters as parameters
import ui_data

MODE_LABELS = {'tiered':'按历史收益／胜率分档', 'fixed':'固定张数', 'all_in':'可用现金满仓', 'cash_percent':'可用现金比例'}


def quantity_controls(prefix, value=None, inherit=False):
    value = value or {}
    options = (['inherit'] if inherit else []) + list(MODE_LABELS)
    mode = st.selectbox('买入数量模式', options, index=options.index(value.get('mode', options[0])),
        format_func=lambda k: '继承下一层设置' if k == 'inherit' else MODE_LABELS[k], key=prefix+'_mode')
    if mode == 'inherit':
        return None
    result = {'mode':mode}
    if mode == 'tiered':
        defaults = {**parameters.DEFAULT_QUANTITY, **value}
        for tier, title in (('all_in','满仓档'), ('tier','中间档')):
            st.write(title)
            a,b,c = st.columns(3)
            result[tier+'_return'] = a.number_input('历史平均收益率严格大于（%）', min_value=0.,
                value=float(defaults[tier+'_return']), step=5., key=prefix+'_'+tier+'_return')
            result[tier+'_win'] = b.number_input('历史胜率严格大于（%）', min_value=0., max_value=100.,
                value=float(defaults[tier+'_win']), step=5., key=prefix+'_'+tier+'_win')
            result[tier+'_operator'] = c.selectbox('两个条件如何组合', ['any','all'],
                index=['any','all'].index(defaults[tier+'_operator']),
                format_func=lambda k: '任一满足（或）' if k == 'any' else '同时满足（且）', key=prefix+'_'+tier+'_operator')
        a,b = st.columns(2)
        result['tier_quantity'] = a.number_input('中间档买入（张）', min_value=1, value=defaults['tier_quantity'], step=1, key=prefix+'_tier_quantity')
        result['base_quantity'] = b.number_input('其他情况买入（张）', min_value=1, value=defaults['base_quantity'], step=1, key=prefix+'_base_quantity')
        st.write('其余档（默认1张）')
        result['base_filter'] = st.checkbox('启用其余档买入门槛', value=defaults['base_filter'], key=prefix+'_base_filter')
        if result['base_filter']:
            a,b,c = st.columns(3)
            return_on = a.checkbox('其余档使用收益率条件', value=defaults['base_return'] is not None, key=prefix+'_base_return_on')
            win_on = b.checkbox('其余档使用胜率条件', value=defaults['base_win'] is not None, key=prefix+'_base_win_on')
            base_return = a.number_input('其余档历史平均收益率严格大于（%）', min_value=0.,
                value=float(defaults['base_return'] if defaults['base_return'] is not None else 40.), step=5.,
                disabled=not return_on, key=prefix+'_base_return')
            base_win = b.number_input('其余档历史胜率严格大于（%）', min_value=0., max_value=100.,
                value=float(defaults['base_win'] if defaults['base_win'] is not None else 50.), step=5.,
                disabled=not win_on, key=prefix+'_base_win')
            result.update(base_return=base_return if return_on else None, base_win=base_win if win_on else None)
            result['base_operator'] = c.selectbox('其余档条件如何组合', ['any','all'],
                index=['any','all'].index(defaults['base_operator']),
                format_func=lambda k: '任一满足（或）' if k == 'any' else '同时满足（且）', key=prefix+'_base_operator')
            if not return_on and not win_on:
                st.warning('请至少启用其余档的收益率或胜率条件。')
        st.caption('依次检查满仓档、中间档、其余档；启用其余档门槛后，仍不满足则跳过买入。收益率指组合历史平均单笔净收益率；不代表账户收益。')
    elif mode == 'fixed':
        result['quantity'] = st.number_input('每笔买入（张）', min_value=1, value=int(value.get('quantity',1)), step=1, key=prefix+'_quantity')
    elif mode == 'cash_percent':
        result['cash_percent'] = st.number_input('每笔使用可用现金（%）', min_value=.01, max_value=100.,
            value=float(value.get('cash_percent',25.)), step=5., key=prefix+'_cash_percent')
    return result


def risk_controls(prefix, title, values, field):
    actions = ['继承下一层设置','自定义','关闭']
    current = values.get(field)
    action = st.selectbox(title, actions, index=0 if field not in values else (2 if current is None else 1), key=prefix+'_'+field+'_action')
    if action == actions[0]:
        return {}
    if action == '关闭':
        return {field:None}
    a,b = st.columns(2)
    current = current or {'mode':'percent','value':25. if field == 'take_profit' else 20.}
    mode = a.selectbox(title+'单位', ['percent','dollars'], index=['percent','dollars'].index(current['mode']),
        format_func=lambda k: '期权报价涨跌幅（%）' if k == 'percent' else '整笔净盈亏（美元，含费）', key=prefix+'_'+field+'_unit')
    number = b.number_input(title+'阈值（正数）', min_value=.01, value=float(current['value']), step=1., key=prefix+'_'+field+'_value')
    return {field:{'mode':mode,'value':number}}


def quantity_label(policy):
    mode = policy['mode']
    if mode == 'fixed': return f"固定{policy['quantity']}张"
    if mode == 'cash_percent': return f"现金{policy['cash_percent']:g}%"
    if mode == 'all_in': return '可用现金满仓'
    def tier(k):
        op = '或' if policy[k+'_operator'] == 'any' else '且'
        return f"收益>{policy[k+'_return']:g}%{op}胜率>{policy[k+'_win']:g}%"
    base = f"其余{policy['base_quantity']}张"
    if policy.get('base_filter',False):
        conditions = []
        for key,label in (('base_return','收益'),('base_win','胜率')):
            if policy.get(key) is not None: conditions.append(f"{label}>{policy[key]:g}%")
        op = '且' if policy.get('base_operator','any') == 'all' else '或'
        base = f"其余满足{op.join(conditions)}→{policy['base_quantity']}张；未达门槛不买"
    return f"{tier('all_in')}→满仓；{tier('tier')}→{policy['tier_quantity']}张；{base}"


def risk_label(values, key):
    if key not in values: return '继承'
    if values[key] is None: return '关闭'
    risk = values[key]
    return f"{risk['value']:g}" + ('%' if risk['mode']=='percent' else '美元/整笔')


def render(symbols, defaults=None, namespace="replay"):
    root = namespace
    defaults = defaults or {}
    pending = False
    with st.expander('总体买入数量规则', expanded=False):
        policy = quantity_controls(root+'_global_quantity', defaults.get('quantity_policy',parameters.DEFAULT_QUANTITY))
        st.caption('所有数量都按可用现金减量，并预留每张2美元往返费；标的张数上限最后生效。')
    st.caption('总体仓位：'+quantity_label(policy))
    use_specific = st.checkbox('使用标的／想法／组合的专属止盈止损', value=defaults.get('use_specific_exits',True), key=root+'_use_specific_exits')
    import copy
    overrides = st.session_state.setdefault(root+'_execution_overrides',
        {s:copy.deepcopy(defaults.get('execution_overrides',{}).get(s,{})) for s in parameters.SCOPES})
    with st.expander('标的、想法与具体组合的专属参数', expanded=False):
        st.caption('止盈止损逐项优先级：具体买卖组合 → 买入想法 → 标的 → 已启用的收益率分档 → 总体。仓位不使用收益率风控分档。留在「继承」即使用下一层，关闭表示明确不使用该保护。关闭上方专属止盈止损开关后，仓位覆盖仍生效。')
        st.caption('此处只配置执行参数；买卖组合仍须通过现有研究筛选才会入场。买入想法设置应用于所有标的；具体组合精确到标的＋买入想法＋卖出方法。')
        items = ui_data.ideas()
        buys = {i['id']:i['name'] for i in items if i['kind']=='buy' and (i.get('implementation') or {}).get('type')!='rsi11_ladder'}
        sells = {i['id']:i['name'] for i in items if i['kind']=='sell'}
        scope = st.selectbox('设置范围', list(parameters.SCOPES), format_func=lambda k: {'symbols':'标的','buys':'买入想法','combinations':'具体买卖组合'}[k], key=root+'_override_scope')
        symbol = st.selectbox('设置标的', list(symbols), key=root+'_override_symbol') if scope != 'buys' and symbols else None
        buy = st.selectbox('设置买入想法', list(buys), format_func=buys.get, key=root+'_override_buy') if scope != 'symbols' and buys else None
        sell = st.selectbox('设置卖出方法', list(sells), format_func=sells.get, key=root+'_override_sell') if scope == 'combinations' and sells else None
        target = symbol if scope == 'symbols' else buy if scope == 'buys' else f'{symbol}:{buy}:{sell}' if symbol and buy and sell else None
        if target:
            saved = overrides[scope].get(target, {})
            prefix = f'{root}_specific_{scope}_{target}_'+str(st.session_state.get(root+'_override_revision',0))
            values = {}
            selected_policy = quantity_controls(prefix, saved.get('quantity_policy'), inherit=True)
            if selected_policy is not None: values['quantity_policy'] = selected_policy
            values.update(risk_controls(prefix,'专属止盈',saved,'take_profit'))
            values.update(risk_controls(prefix,'专属止损',saved,'stop_loss'))
            a,b = st.columns(2)
            if a.button('保存这项专属设置'):
                if values: overrides[scope][target] = values
                else: overrides[scope].pop(target,None)
                st.success('已保存到当前配置；开始回放时会写入本轮参数快照。')
            if b.button('这项目标恢复全部继承'):
                overrides[scope].pop(target,None)
                st.session_state[root+'_override_revision'] = st.session_state.get(root+'_override_revision',0)+1
                st.rerun()
            if values != overrides[scope].get(target,{}):
                pending = True
                st.warning('此处修改尚未保存，请点击「保存这项专属设置」后再开始回放。')
        display = []
        for kind, entries in overrides.items():
            for key, settings in entries.items():
                if kind == 'symbols': label = key
                elif kind == 'buys': label = buys.get(key,key)
                else:
                    parts = key.split(':',2)
                    label = ' · '.join([parts[0],buys.get(parts[1],parts[1]),sells.get(parts[2],parts[2])])
                display.append({'范围':{'symbols':'标的','buys':'买入想法','combinations':'具体组合'}[kind], '目标':label,
                    '买入数量':quantity_label(settings['quantity_policy']) if 'quantity_policy' in settings else '继承',
                    '止盈':risk_label(settings,'take_profit'),'止损':risk_label(settings,'stop_loss')})
        if display: st.dataframe(pd.DataFrame(display), hide_index=True, width='stretch')
        else: st.caption('尚无专属设置，全部继承总体。')
        st.caption('固定持有止损豁免仅作用于继承的总体止损；明确设置的专属止损优先。原卖出规则与收盘清仓仍按回放配置执行。')
    return policy, use_specific, {scope:dict(entries) for scope,entries in overrides.items()}, pending
