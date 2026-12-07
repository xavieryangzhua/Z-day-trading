"""Shared lightweight editable band table for Paper and historical replay."""
import copy
import pandas as pd
import streamlit as st
import return_risk


def render(config,namespace):
    saved=copy.deepcopy(config.get('return_risk') or return_risk.defaults())
    with st.expander('按历史平均收益率分档止盈止损',expanded=saved['enabled']):
        enabled=st.checkbox('启用收益率分档止盈止损',value=saved['enabled'],key=namespace+'_return_risk_enabled')
        st.caption('用组合历史平均单笔收益率选档；区间为“下限 < 收益率 ≤ 上限”。止盈止损按买入后期权报价涨跌百分比执行，并非标的涨跌幅，也不是账户收益。')
        edited=st.data_editor(pd.DataFrame(saved['bands']),hide_index=True,num_rows='dynamic',width='stretch',
            key=namespace+'_return_risk_table',column_config={
                'lower':st.column_config.NumberColumn('历史收益率下限（不含，%）',required=True),
                'upper':st.column_config.NumberColumn('历史收益率上限（含，%）',required=True),
                'take_profit':st.column_config.NumberColumn('止盈涨幅（%）',min_value=.01),
                'stop_loss':st.column_config.NumberColumn('止损跌幅（正数，%）',min_value=.01)})
        extend=st.checkbox('超过最后区间后继续逐档递增',value=saved['extend'],key=namespace+'_return_risk_extend')
        a,b=st.columns(2)
        width=a.number_input('延伸每档收益率宽度（百分点）',min_value=.01,value=float(saved['width']),key=namespace+'_return_risk_width')
        increment=b.number_input('每档止盈／止损增加（百分点）',min_value=0.,value=float(saved['increment']),key=namespace+'_return_risk_increment')
        st.caption('逐项优先级：具体组合 → 买入想法 → 标的 → 收益率分档 → 总体。专属开关关闭时跳过前三层。分档中留空的止盈／止损继承总体；未匹配区间也用总体。分档止损不受固定持有止损豁免影响。原组合卖出规则及收盘退出仍有效。')
        values=dict(enabled=enabled,bands=[{k:None if pd.isna(v) else float(v) for k,v in r.items()} for r in edited.to_dict('records')],extend=extend,width=width,increment=increment)
        try:return_risk.validate(values)
        except ValueError as exc:
            st.error(str(exc));return values,True
    return values,False
