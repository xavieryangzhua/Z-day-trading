"""Native shared execution controls for broker environments (no dates)."""
import streamlit as st
import replay_settings_ui
from replay_data import SYMBOLS


def render(settings, namespace):
    from paper_profile_ui import price_cap_fields
    morning=st.multiselect('上午交易标的',list(SYMBOLS[:-1]),default=[s for s in settings.get('symbols',SYMBOLS) if s!='SPX'],key=namespace+'_symbols')
    spx=st.checkbox('14:00后交易SPX',value='SPX' in settings.get('symbols',SYMBOLS),key=namespace+'_spx')
    selected=[*morning,*(['SPX'] if spx else [])]
    multiple=st.checkbox('SPX允许多笔持仓（每个完整分钟最多新增一笔）',value=settings.get('allow_spx_multiple_entries',True),key=namespace+'_spx_multiple')
    import daily_limits_ui
    daily=daily_limits_ui.render(settings,namespace)
    st.subheader('总体止盈止损')
    units=['期权报价涨跌幅（%）','整笔净盈亏（美元，手续费未确认时估算）']
    unit=st.radio('止盈止损口径',units,index=0 if settings.get('threshold_mode','percent')=='percent' else 1,horizontal=True,key=namespace+'_unit')
    a,b=st.columns(2)
    tp_on=a.checkbox('启用止盈',value=settings.get('take_profit') is not None,key=namespace+'_tp_on')
    tp=a.number_input('盈利达到（所选单位）',min_value=.01,value=float(settings.get('take_profit') or 25.),step=1.,key=namespace+'_tp')
    sl_on=b.checkbox('启用止损',value=settings.get('stop_loss') is not None,key=namespace+'_sl_on')
    sl=b.number_input('亏损达到（正数，所选单位）',min_value=.01,value=float(settings.get('stop_loss') or 20.),step=1.,key=namespace+'_sl')
    strategy=st.checkbox('保留组合原卖出规则，先触发者生效',value=settings.get('strategy_exit',True),key=namespace+'_strategy')
    exempt=st.multiselect('不执行总体止损的固定持有方法',[3,5,10,15,30],default=settings.get('stop_loss_exempt_fixed_minutes',[]),format_func=lambda n:f'固定持有{n}分钟',key=namespace+'_exempt')
    caps={}
    with st.expander('每个标的的单笔张数上限',expanded=True):
        st.caption('0表示不加额外上限；最终仍受当前策略可用现金额度约束。')
        columns=st.columns(4)
        for i,s in enumerate(SYMBOLS):
            value=columns[i%4].number_input(s+' 每笔上限（张）',min_value=0,value=settings.get('symbol_quantity_caps',{}).get(s,0),step=1,key=namespace+'_cap_'+s)
            if value:caps[s]=int(value)
    import option_expiry
    expiry_settings,invalid_expiry=option_expiry.render(settings,namespace)
    price_caps=price_cap_fields(settings,namespace)
    quantity,use_specific,overrides,pending=replay_settings_ui.render(selected,settings,namespace='paper_execution' if namespace=='paper_today' else namespace+'_execution')
    import return_risk_ui
    return_bands,invalid_bands=return_risk_ui.render(settings,namespace)
    pending=pending or invalid_bands or invalid_expiry
    values=dict(daily_limits=daily,budget_otm_all_symbols=True,allow_spx_multiple_entries=multiple,option_expiry=expiry_settings,symbols=selected,threshold_mode='percent' if unit==units[0] else 'dollars',
        take_profit=tp if tp_on else None,stop_loss=sl if sl_on else None,strategy_exit=strategy,
        stop_loss_exempt_fixed_minutes=exempt,symbol_quantity_caps=caps,quantity_policy=quantity,
        option_price_caps=price_caps,return_risk=return_bands,
        use_specific_exits=use_specific,execution_overrides=overrides)
    return values,pending or not selected
