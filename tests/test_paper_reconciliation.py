from datetime import datetime,timedelta,timezone
import copy,json

import pytest

import paper_store as book
import paper_profile as profile
import ui_data
from test_paper_profile import settings
from test_replay import combo


def fixture(monkeypatch,tmp_path):
    monkeypatch.setattr(book.store,'HOME',tmp_path)
    sid=book.new_session(profile.build(settings(),[combo()]));tid=book.reserve(sid,'QQQ','old',combo())
    book.save_trade(tid,'cancelled',dict(combo=combo(),conId=1,contract='QQQ CALL',requested_quantity=1,
        orders=[dict(role='entry',id=252,permId=0,status='Cancelled',type='LMT',limit=2.64,fills=[])]))
    book.status(sid,'stopped','old')
    now=datetime.now(timezone.utc)
    report=dict(readonly=True,account='DU***915',checked_at=now.isoformat(),conId=1,position=0,
        executions=[dict(execId='buy.01',clientId=207,orderId=252,permId=1,orderRef=f'zday:{tid}:entry',side='BOT',shares=1.,price=2.63,time=(now-timedelta(seconds=60)).isoformat(),commission=1.),
                    dict(execId='sell.01',clientId=0,orderId=0,permId=2,orderRef='',side='SLD',shares=1.,price=2.14,time=(now-timedelta(seconds=30)).isoformat(),commission=1.1)])
    return sid,tid,report


def test_verified_manual_roundtrip_repairs_book_without_trading_and_is_idempotent(monkeypatch,tmp_path):
    sid,tid,report=fixture(monkeypatch,tmp_path)
    assert book.reconcile_cancelled_roundtrip(tid,report)
    row=book.history()[0];p=row['payload']
    assert row['state']=='closed' and p['remaining_quantity']==0
    assert p['gross_profit']==pytest.approx(-49) and p['net_profit']==pytest.approx(-51.1)
    assert p['orders'][0]['status']=='Cancelled' and len(p['orders'][0]['fills'])==1
    assert not book.reconcile_cancelled_roundtrip(tid,report)
    assert ui_data.paper_account_totals(book.session(sid))['equity']==pytest.approx(2948.9)
    assert len(ui_data.paper_fill_page(book.session(sid)))==2
    backup=tmp_path/'backups'/('paper-late-fill-'+tid)/'original-trade.json'
    original=json.loads(backup.read_text());assert original['state']=='cancelled'
    assert not json.loads(original['payload'])['orders'][0]['fills']
    assert book.session(sid)['status']=='stopped'


def test_unknown_commissions_remain_pending_and_are_not_fabricated(monkeypatch,tmp_path):
    sid,tid,report=fixture(monkeypatch,tmp_path)
    for e in report['executions']:e['commission']=None
    book.reconcile_cancelled_roundtrip(tid,report)
    p=book.history()[0]['payload']
    assert p['net_profit'] is None and p['commission'] is None
    totals=ui_data.paper_account_totals(book.session(sid))
    assert totals['equity']==pytest.approx(2949) and totals['estimated_fills']==2


@pytest.mark.parametrize('change',['conId','position','buy_ref','sell_owner','shares','stale'])
def test_unmatched_receipts_cannot_overwrite_a_trade(monkeypatch,tmp_path,change):
    sid,tid,report=fixture(monkeypatch,tmp_path)
    if change=='conId':report['conId']=2
    if change=='position':report['position']=1
    if change=='buy_ref':report['executions'][0]['orderRef']='other'
    if change=='sell_owner':report['executions'][1]['orderRef']='other-strategy'
    if change=='shares':report['executions'][1]['shares']=2
    if change=='stale':report['checked_at']=(datetime.now(timezone.utc)-timedelta(minutes=3)).isoformat()
    with pytest.raises(ValueError):book.reconcile_cancelled_roundtrip(tid,report)
    assert book.history()[0]['state']=='cancelled'


def test_offline_repair_is_blocked_while_any_strategy_is_running(monkeypatch,tmp_path):
    sid,tid,report=fixture(monkeypatch,tmp_path)
    book.status(sid,'running','test')
    with pytest.raises(ValueError,match='活动策略'):book.reconcile_cancelled_roundtrip(tid,report)
