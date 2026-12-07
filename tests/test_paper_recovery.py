import copy,json,fcntl
from datetime import datetime,timezone,timedelta
import pytest
from streamlit.testing.v1 import AppTest
import paper_recovery as recovery
import paper_profile as profile
import paper_store as book
import store
from test_paper_profile import settings
from test_replay import combo


def fixtures():
    buy=dict(execId='buy',shares=1.,price=4.,commission=.8,time=datetime.now(timezone.utc).isoformat())
    row=dict(id='t',state='open',payload=dict(conId=123,requested_quantity=1,orders=[
        dict(role='entry',permId=10,fills=[buy]),dict(role='tp',permId=11,fills=[])]))
    sell=dict(conId=123,execId='sell',permId=11,orderRef='zday:t:tp',side='SLD',time=buy['time'],shares=1.,price=5.,commission=None)
    report=dict(checked_at=buy['time'],readonly=True,positions=[],orders=[],executions=[sell])
    return row,report


def test_receipt_merge_preserves_known_fees_and_is_idempotent():
    row,report=fixtures();before=copy.deepcopy(row)
    updates,profit,estimated=recovery.reconcile([row],report)
    assert row==before and profit==98.2 and estimated
    state,p,tid=updates[0]
    assert state=='closed' and p['net_profit'] is None and p['remaining_quantity']==0
    assert p['orders'][0]['fills'][0]['commission']==.8
    updates2,profit2,_=recovery.reconcile([dict(id=tid,state=state,payload=p)],report)
    assert profit2==profit and len(updates2[0][1]['orders'][1]['fills'])==1
    report['executions'][0]['commission']=.7
    _,profit3,estimated3=recovery.reconcile([dict(id=tid,state=state,payload=p)],report)
    assert profit3==98.5 and not estimated3


@pytest.mark.parametrize('mutation',[
    lambda r:r.update(positions=[1]),lambda r:r.update(orders=[1]),lambda r:r.update(readonly=False),
    lambda r:r.update(checked_at=(datetime.now(timezone.utc)-timedelta(minutes=3)).isoformat()),
    lambda r:r['executions'][0].update(conId=456),lambda r:r['executions'][0].update(orderRef='manual'),
    lambda r:r['executions'][0].update(shares=2.),lambda r:r['executions'][0].update(shares=-1.),
    lambda r:r['executions'][0].update(permId=99),lambda r:r.update(executions=[]),
])
def test_recovery_rejects_unverified_or_unbalanced_receipts(mutation):
    row,report=fixtures();mutation(report)
    with pytest.raises(ValueError):recovery.reconcile([row],report)


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(store,'HOME',tmp_path)
    cfg=profile.build(settings(),[combo()]);cfg['execution_code']=profile.code_snapshot();cfg['execution_code_hash']=store.digest(cfg['execution_code'])
    sid=book.new_session(cfg);book.status(sid,'needs_review','test')
    # Calendar is separately tested; freeze inside today's allowed session for eligibility.
    monkeypatch.setattr(recovery,'market_session',lambda day:(datetime.now(profile.NY)-timedelta(hours=1),datetime.now(profile.NY)+timedelta(hours=1)))
    report=fixtures()[1];report['executions']=[]
    monkeypatch.setattr(recovery,'probe',lambda cfg:report)
    return sid


def test_manual_resume_keeps_session_and_capital_and_rejects_second_click(env,monkeypatch):
    sid=env;before=book.session(sid)['config'];calls=[]
    monkeypatch.setattr(recovery.subprocess,'Popen',lambda *a,**k:calls.append(a))
    assert '已发起恢复' in recovery.resume(sid)
    assert book.session(sid)['config']==before and book.session(sid)['status']=='starting'
    assert len(calls)==1
    with pytest.raises(ValueError):recovery.resume(sid)
    assert len(calls)==1


def test_live_process_lock_blocks_before_probe(env,monkeypatch):
    monkeypatch.setattr(recovery,'probe',lambda cfg:pytest.fail('must not connect'))
    with (store.HOME/'paper-worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ValueError,match='仍在运行'):recovery.resume(env)


def test_failed_probe_keeps_ledger_and_status(env,monkeypatch):
    before=book.session(env)
    def fail(cfg):raise ValueError('行情冲突')
    monkeypatch.setattr(recovery,'probe',fail)
    with pytest.raises(ValueError,match='行情冲突'):recovery.resume(env)
    assert book.session(env)==before


def test_changed_code_and_previous_day_rejected(env,monkeypatch):
    s=book.session(env);s['config']['execution_code_hash']='changed'
    with pytest.raises(ValueError,match='代码已改变'):recovery.eligible(s)
    s=book.session(env);s['config']['trade_date']='2020-01-01'
    with pytest.raises(ValueError,match='当天'):recovery.eligible(s)


def test_spawn_failure_remains_review(env,monkeypatch):
    def fail(*a,**k):raise OSError('spawn')
    monkeypatch.setattr(recovery.subprocess,'Popen',fail)
    with pytest.raises(OSError):recovery.resume(env)
    assert book.session(env)['status']=='needs_review'


def test_recovery_ui_read_only_and_button_state(env,monkeypatch):
    import paper_recovery_ui
    calls=[]
    monkeypatch.setattr(paper_recovery_ui,'request',lambda sid:calls.append(sid) or dict(ok=False,message='测试：行情尚未恢复'))
    app=AppTest.from_string('import paper_recovery_ui\npaper_recovery_ui.render()').run()
    assert not app.exception and not calls and not app.button[0].disabled
    app.button[0].click().run();app.run()
    assert not app.exception and calls==[env]
    book.status(env,'running','normal')
    app.run();assert app.button[0].disabled
