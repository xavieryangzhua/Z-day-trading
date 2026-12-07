"""Lightweight application shell. Only the selected workspace is rendered."""
import sqlite3
import streamlit as st

st.set_page_config(page_title='Z-day-trading', page_icon='↗', layout='wide')
st.markdown('''<style>
.stApp, [data-testid="stSidebar"] {background-color: #FFFFFF;}
[data-testid="stSidebar"] {border-right: 1px solid #E5E7EB;}
.block-container {max-width: 1440px; padding-top: 2rem; padding-bottom: 3rem;}
h1 {font-size: 1.8rem !important;}
h3 {font-size: 1.15rem !important;}
[data-testid="stHeader"] {background: #FFFFFF;}
[data-testid="stForm"] {max-width: 900px;}
[data-testid="stAppDeployButton"] {display: none;}
</style>''', unsafe_allow_html=True)


def research(name):
    def render():
        import research_ui
        research_ui.render(name)
    return render


def trading(name):
    def render():
        import trading_ui
        trading_ui.render(name)
    return render


def heatmap():
    import spx_heatmap_ui
    spx_heatmap_ui.render()


with st.sidebar:
    st.caption('Z-day-trading · 研究与交易工作台')

page = st.navigation({
    '数据库': [
        st.Page(research('结果'), title='结果', url_path='results', default=True),
        st.Page(research('排名'), title='排名', url_path='ranking'),
        st.Page(research('个股排名'), title='个股排名', url_path='stocks'),
        st.Page(research('想法库'), title='想法库', url_path='ideas'),
        st.Page(research('想法'), title='想法', url_path='edit-idea'),
        st.Page(trading('行情数据'), title='行情数据', url_path='market-data'),
    ],
    '交易': [
        st.Page(heatmap, title='SPX 0DTE 热力图', url_path='spx-heatmap'),
        st.Page(trading('模拟交易结果'), title='模拟交易结果', url_path='simulation-results'),
        st.Page(trading('Paper 交易'), title='Paper 交易', url_path='paper'),
        st.Page(trading('Live 交易'), title='Live 交易', url_path='live'),
        st.Page(trading('本地 script 交易'), title='本地 script 交易', url_path='local-scripts'),
    ],
})
try:
    page.run()
except sqlite3.OperationalError as exc:
    if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
        st.warning('数据正在更新，请稍后刷新。后台交易独立运行。')
    else:
        st.error(f'无法读取当前页面数据：{exc}')
