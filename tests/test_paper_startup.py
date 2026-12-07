"""Startup timeout and failed-page regressions; never connect to a broker."""
from types import SimpleNamespace as NS

import pytest
from streamlit.testing.v1 import AppTest

import paper_store as book
import paper_profile as profile
from paper_worker import Worker,error_message
from test_paper_profile import settings
from test_replay import combo


@pytest.mark.parametrize('result',[['bar'],[]])
def test_historical_deadline_outlives_ib_cancellation_and_restores_default(result):
    w=object.__new__(Worker);w.ib=NS(RequestTimeout=20)
    def request(stock,**kwargs):
        assert w.ib.RequestTimeout>kwargs['timeout']==60
        assert kwargs['keepUpToDate'] and kwargs['durationStr']=='3 W'
        return result
    w.ib.reqHistoricalData=request
    assert w.historical_bars(NS(symbol='META'))==result
    assert w.ib.RequestTimeout==20


def test_timeout_keeps_symbol_context_and_restores_request_deadline():
    w=object.__new__(Worker);w.ib=NS(RequestTimeout=20)
    def request(*a,**k):raise TimeoutError()
    w.ib.reqHistoricalData=request
    with pytest.raises(TimeoutError) as info:w.historical_bars(NS(symbol='META'))
    assert w.ib.RequestTimeout==20
    assert 'META' in error_message(info.value) and '70秒' in error_message(info.value)
    assert error_message(TimeoutError()).strip() and 'TimeoutError' in error_message(TimeoutError())
    assert error_message(ValueError())=='ValueError'


def test_startup_steps_refresh_status_without_changing_user_stop(monkeypatch,tmp_path):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    sid=book.new_session(profile.build(settings(),[combo()]))
    book.control(sid,'stop')
    w=object.__new__(Worker);w.sid=sid;w.log=lambda m:None
    w.startup_progress('META 正在订阅历史分钟行情')
    session=book.session(sid)
    assert session['status']=='starting' and session['desired']=='stop'
    assert 'META' in session['message']


def test_failed_session_has_visible_error_and_reenabled_configuration(monkeypatch,tmp_path):
    import paper_profile_ui,paper_control
    import json
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    profile.save_defaults(settings())
    changed=settings();changed['quantity_policy']['base_return']=0.
    sid=book.new_session(profile.build(changed,[combo()]));book.status(sid,'failed','')
    now=datetime.now(timezone.utc)
    check=tmp_path/f"paper-market-check-{now.astimezone(ZoneInfo('America/New_York')).date()}.json"
    check.write_text(json.dumps(dict(readonly=True,checked_at=now.isoformat(),history_ok=True,live_quote_ok=True)))
    before=check.read_bytes()
    monkeypatch.setattr(paper_profile_ui,'candidates',lambda:[combo()])
    starts=[];monkeypatch.setattr(paper_control,'start',lambda c:starts.append(c))
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception and not starts
    assert any('后台已退出' in e.value for e in app.error)
    assert any('上次会话失败' in e.value for e in app.error)
    assert any('只读行情检查快照：通过' in e.value for e in app.info)
    assert check.read_bytes()==before and book.session(sid)['status']=='failed'
    assert not next(b for b in app.button if b.label=='启动 IBKR Paper').disabled
    assert next(w for w in app.number_input if w.key=='paper_execution_global_quantity_base_return').value==40.
    assert book.session(sid)['config']['execution_settings']['quantity_policy']['base_return']==0.
    assert profile.defaults()['quantity_policy']['base_return']==40.


def test_poll_terminal_state_requests_full_page_rerun(monkeypatch):
    import streamlit as st,trading_ui
    class Rerun(Exception):pass
    calls=[]
    def rerun(**kwargs):calls.append(kwargs);raise Rerun()
    monkeypatch.setattr(st,'rerun',rerun)
    from datetime import datetime,timezone
    monkeypatch.setattr(trading_ui.ui_data,'paper_dashboard',lambda:(dict(status='failed',heartbeat=datetime.now(timezone.utc).isoformat()),[],[],[]))
    with pytest.raises(Rerun):trading_ui.paper_status(True)
    assert calls==[dict(scope='app')]
