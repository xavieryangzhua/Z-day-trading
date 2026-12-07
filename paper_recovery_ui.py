"""Small asynchronous UI for explicit, checked same-session recovery."""
import json
import subprocess
import sys
from datetime import datetime,timezone
import streamlit as st
import store
import ui_data


def request(sid):
    result=subprocess.run([sys.executable,str(store.ROOT/'paper_recovery.py'),sid],cwd=store.ROOT,
                          capture_output=True,text=True,timeout=180)
    for line in reversed(result.stdout.splitlines()):
        try:return json.loads(line)
        except ValueError:continue
    return dict(ok=False,message='恢复检查未完成，请查看当前状态和日志；未确认恢复成功。')


@st.cache_resource
def executor():
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=1,thread_name_prefix='paper-recovery')


def render():
    session=ui_data.paper_recovery_status()
    if not session or session['profile']!='local_script_v1':return
    sid=session['id'];key='paper_recovery_future_'+sid;result_key='paper_recovery_result_'+sid
    future=st.session_state.get(key)
    if future is not None and future.done():
        try:st.session_state[result_key]=future.result()
        except Exception as exc:st.session_state[result_key]=dict(ok=False,message='恢复检查异常，请核对状态后重试：'+str(exc))
        del st.session_state[key]
        st.rerun(scope='app')
    pending=future is not None
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(session['heartbeat'])).total_seconds()
    abnormal=session['status'] in ('failed','needs_review') or (session['status'] in ('running','starting','stopping') and age>120)
    with st.expander('异常后手动恢复',expanded=abnormal or pending):
        st.caption('先退出其他IBKR行情会话并重新登录本机Paper Gateway。仅恢复当天原会话；保持原参数、本金及累计盈亏，不追旧信号。未知手续费按原规则估算，跨日结算仍须确认。')
        st.caption('自动核对：后台已退出、券商空仓且无挂单、成交可完整配平、实时行情正常。不会替你撤单、平仓或接管遗留持仓。')
        if st.button('核对并手动恢复 Paper',key='paper_resume_'+sid,disabled=pending or not abnormal):
            st.session_state.pop(result_key,None)
            st.session_state[key]=executor().submit(request,sid)
            st.rerun(scope='app')
        if pending:st.info('正在核对连接、行情和成交；请勿重复点击，页面会自动显示结果。')
        elif not abnormal:st.caption('当前会话无需恢复；失败、需核对或心跳过期时可点击。')
        result=st.session_state.get(result_key)
        if result:(st.success if result['ok'] else st.error)(result['message'])
