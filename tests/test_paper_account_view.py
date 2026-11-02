from datetime import datetime,timedelta,timezone

import pytest
from streamlit.testing.v1 import AppTest

import paper_profile as profile
import paper_store as book
import ui_data
from test_paper_profile import settings
from test_replay import combo


def setup(monkeypatch,tmp_path):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    config=profile.build(settings(),[combo()]);config['web_controls']=4
    sid=book.new_session(config);book.status(sid,'running','test only')
    return book.session(sid)


def order(role,qty,price,fee,exec_id='a',time=None):
    return dict(role=role,fills=[dict(shares=qty,price=price,commission=fee,execId=exec_id,
        time=(time or datetime.now(timezone.utc)).isoformat())])


def save(session,orders,state='open',stamp='one',bid=1.5,quote_time=None):
    tid=book.reserve(session['id'],'QQQ',stamp,combo())
    payload=dict(combo=combo(),contract='TEST CALL',orders=orders,bid=bid,reason='软件止损',
        quote_time=(quote_time or datetime.now(timezone.utc)).isoformat())
    book.save_trade(tid,state,payload)
    return tid,payload


def test_strategy_equity_includes_partial_realized_cost_basis_and_paid_fees(monkeypatch,tmp_path):
    session=setup(monkeypatch,tmp_path)
    tid,payload=save(session,[order('entry',3,2,3),order('tp',1,2.5,1,'b')])
    totals=ui_data.paper_account_totals(session)
    assert totals['cash']==2646 and totals['market_value']==300 and totals['equity']==2946
    assert totals['realized_net']==48 and totals['fees']==4 and totals['fill_count']==2
    assert not totals['estimated_fills']
    payload['orders'].append(order('exit',2,1.5,4,'c'))
    book.save_trade(tid,'closed',payload)
    totals=ui_data.paper_account_totals(session)
    assert totals['equity']==totals['cash']==2942 and totals['market_value']==0
    assert totals['realized_net']==-58


def test_no_fills_start_at_initial_cash_and_pending_orders_do_not_spend_cash(monkeypatch,tmp_path):
    session=setup(monkeypatch,tmp_path)
    save(session,[dict(role='entry',fills=[])],state='entry_pending')
    totals=ui_data.paper_account_totals(session)
    assert totals['equity']==totals['cash']==3000 and totals['fill_count']==0
    assert not ui_data.paper_fill_page(session)


@pytest.mark.parametrize('seconds',[-1,16])
def test_bad_quote_does_not_turn_position_into_zero_value(monkeypatch,tmp_path,seconds):
    session=setup(monkeypatch,tmp_path);now=datetime.now(timezone.utc)
    save(session,[order('entry',3,2,3)],quote_time=now-timedelta(seconds=seconds))
    totals=ui_data.paper_account_totals(session,now)
    assert totals['cash']==2397 and totals['missing_marks']==1
    assert totals['equity'] is None and totals['market_value'] is None


def test_fee_estimates_update_to_actual_without_counting_old_sessions(monkeypatch,tmp_path):
    session=setup(monkeypatch,tmp_path)
    tid,payload=save(session,[order('entry',1,2,None),order('exit',1,3,None,'b')],state='closed')
    totals=ui_data.paper_account_totals(session)
    assert totals['equity']==3098 and totals['realized_net']==98 and totals['estimated_fills']==2
    payload['orders'][0]['fills'][0]['commission']=.5
    payload['orders'][1]['fills'][0]['commission']=.6
    book.save_trade(tid,'closed',payload)
    assert ui_data.paper_account_totals(session)['equity']==pytest.approx(3098.9)
    book.status(session['id'],'stopped','test')
    new=book.new_session(session['config']);fresh=book.session(new)
    assert ui_data.paper_account_totals(fresh)['equity']==3000
    assert not ui_data.paper_fill_page(fresh)


def test_fill_pagination_is_bounded_and_readonly(monkeypatch,tmp_path):
    session=setup(monkeypatch,tmp_path)
    now=datetime.now(timezone.utc)
    fills=[order('entry',1,1,None,str(i),now+timedelta(seconds=i))['fills'][0] for i in range(105)]
    save(session,[dict(role='entry',fills=fills)])
    before=(tmp_path/'paper.sqlite3').read_bytes()
    assert ui_data.paper_account_totals(session)['fill_count']==105
    first=ui_data.paper_fill_page(session);second=ui_data.paper_fill_page(session,2)
    assert len(first)==len(second)==50 and len(ui_data.paper_fill_page(session,3))==5
    assert first[0]['exec_id']=='104' and second[0]['exec_id']=='54'
    assert not {f['exec_id'] for f in first}&{f['exec_id'] for f in second}
    assert 'payload' not in first[0] and 'combo' not in first[0]
    assert (tmp_path/'paper.sqlite3').read_bytes()==before


def test_account_metrics_and_fill_list_render_without_queuing_orders(monkeypatch,tmp_path):
    session=setup(monkeypatch,tmp_path)
    save(session,[order('entry',3,2,3),order('tp',1,2.5,1,'b')])
    calls=[]
    monkeypatch.setattr(book,'enqueue',lambda *a,**k:calls.append(a))
    app=AppTest.from_string('import trading_ui\ntrading_ui.paper_status()').run()
    assert not app.exception and not calls
    metrics={m.label:m.value for m in app.metric}
    assert metrics['策略总净值（估算）']=='$2,946.00'
    assert metrics['策略现金']=='$2,646.00' and metrics['持仓市值（买一）']=='$300.00'
    frame=next(d.value for d in app.dataframe if '成交时间（纽约，IBKR回报）' in d.value.columns)
    assert len(frame)==2 and set(frame['方向'])=={'买入','卖出（止盈）'}
    assert frame['成交金额 ($)'].sum()==850


def test_oversold_record_is_visible_and_never_displayed_as_profit(monkeypatch,tmp_path):
    session=setup(monkeypatch,tmp_path)
    save(session,[order('entry',1,2,1),order('tp',1,2.7,1,'b'),order('exit',1,2.8,1,'c')],state='needs_review')
    book.status(session['id'],'needs_review','退出成交需要核对')
    totals=ui_data.paper_account_totals(session)
    assert totals['invalid_positions']==1 and totals['equity'] is None and totals['realized_net'] is None
    app=AppTest.from_string('import trading_ui\ntrading_ui.paper_status()').run()
    assert not app.exception
    assert any('超额卖出' in e.value for e in app.error)
    metrics={m.label:m.value for m in app.metric}
    assert metrics['策略总净值（估算）']=='暂不可估值'


def test_stopped_profile_keeps_account_and_fills_visible_once(monkeypatch,tmp_path):
    import paper_profile_ui,paper_control
    session=setup(monkeypatch,tmp_path)
    save(session,[order('entry',1,2,1),order('exit',1,2.5,1,'b')],state='closed')
    book.status(session['id'],'stopped','test')
    profile.save_defaults(settings())
    monkeypatch.setattr(paper_profile_ui,'candidates',lambda:[combo()])
    calls=[];monkeypatch.setattr(paper_control,'start',lambda c:calls.append(c))
    app=AppTest.from_string("import trading_ui\ntrading_ui.render('Paper 交易')").run()
    assert not app.exception and not calls
    metrics=[m for m in app.metric if m.label=='策略总净值（估算）']
    assert len(metrics)==1 and metrics[0].value=='$3,048.00'
    assert len([d for d in app.dataframe if '成交时间（纽约，IBKR回报）' in d.value.columns])==1
