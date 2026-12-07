"""Shared native Streamlit fields; reading never writes saved defaults."""
import streamlit as st
from daily_limits import DEFAULT


def render(settings, namespace):
    value=settings.get('daily_limits') or DEFAULT
    st.subheader('每日盈亏停手与例外买入')
    enabled=st.checkbox('启用每日盈亏停手',value=value['enabled'],key=namespace+'_daily_enabled')
    a,b=st.columns(2)
    profit=a.number_input('每日盈利达到（美元）',min_value=.01,value=float(value['profit']),step=10.,key=namespace+'_daily_profit')
    loss=b.number_input('每日亏损达到（美元，正数）',min_value=.01,value=float(value['loss']),step=10.,key=namespace+'_daily_loss')
    exception=st.checkbox('触线后允许高机会例外买入（任一条件达到）',value=value['exception_enabled'],key=namespace+'_daily_exception')
    a,b=st.columns(2)
    win=a.number_input('例外历史胜率 ≥（%）',min_value=0.,max_value=100.,value=float(value['win_rate']),step=1.,key=namespace+'_daily_win')
    mean=b.number_input('例外历史平均单笔收益率 ≥（%）',min_value=0.,value=float(value['mean_return']),step=5.,key=namespace+'_daily_return')
    st.caption('按纽约交易日、本环境策略成交的已实现净盈亏（含部分平仓、扣手续费）合计；Paper与Live分开，同日重启不清零。未知佣金暂按每张每边$1估算。触线后当天保持停手，下一交易日重置；已有持仓继续按原规则退出，普通未成交买单请求撤余单。')
    st.caption('例外使用组合研究中的历史统计，不代表本次交易的预测胜率；平均单笔收益率不是账户收益率。例外仍须满足原信号、仓位、资金及权益底线。保存后用于新会话，正在运行的会话和自动计划保持原快照。')
    return dict(enabled=enabled,profit=profit,loss=loss,exception_enabled=exception,win_rate=win,mean_return=mean)
